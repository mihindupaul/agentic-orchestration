"""The simulated workcell's SCARA arm: one plain driver class on two line ports.

    dashboard  state and settings: EnableRobot(), RobotMode(), GetPose(), ToolDI(1), SpeedFactor(n) ...
    motion     queued moves: MovL(x,y,z,r), ToolDO(1,0|1), Sync()

Every reply is `<code>,{<values>},<command>;`, code 0 when it worked.
"""

from __future__ import annotations

import logging
import re

from .errors import ArmError, SimulatorDeviceError
from .framing import LineConn, num

MODE_DISABLED, MODE_IDLE, MODE_RUNNING, MODE_ERROR, MODE_COLLISION = 4, 5, 7, 9, 11
logger = logging.getLogger(__name__)
_ARM_REPLY = re.compile(r"^(-?\d+),\{(.*?)\},")


class WorkcellArm:
    """The arm. Moves are queued by the arm; `sync()` waits for them to finish."""

    def __init__(
        self,
        host: str,
        dashboard_port: int = 29999,
        motion_port: int = 30003,
        timeout: float = 60.0,
        name: str = "arm",
        trace=None,
    ):
        """`trace(device, line_sent, reply)`, if given, sees every command and its reply."""
        self.name = name
        self.dashboard = LineConn(host, dashboard_port, timeout, "dashboard", trace)
        self.motion = LineConn(host, motion_port, timeout, "motion", trace)
        self.connections = {"dashboard": self.dashboard, "motion": self.motion}

    async def setup(self) -> None:
        await self.dashboard.open()
        await self.motion.open()
        logger.info("%s: set up", self.name)

    async def stop(self) -> None:
        """Disconnect only: the arm is left as it is."""
        await self.dashboard.close()
        await self.motion.close()
        logger.info("%s: stopped", self.name)

    async def _cmd(self, conn: LineConn, text: str) -> tuple:
        raw = await conn.ask(text)
        m = _ARM_REPLY.match(raw)
        if not m:
            raise SimulatorDeviceError(
                f"arm: unparseable reply {raw!r} to {text!r}", "bad_reply"
            )
        return int(m.group(1)), m.group(2)

    async def _ok(self, conn: LineConn, text: str) -> str:
        code, values = await self._cmd(conn, text)
        if code != 0:
            logger.warning("%s: %s returned %s", self.name, text, code)
            raise SimulatorDeviceError(f"arm: {text} returned {code}", str(code))
        return values

    async def enable(self) -> None:
        await self._ok(self.dashboard, "EnableRobot()")
        logger.info("%s: enabled", self.name)

    async def disable(self) -> None:
        await self._ok(self.dashboard, "DisableRobot()")
        logger.info("%s: disabled", self.name)

    async def clear_error(self) -> None:
        await self._ok(self.dashboard, "ClearError()")
        logger.info("%s: error cleared", self.name)

    async def emergency_stop(self) -> None:
        logger.warning("%s: emergency stop", self.name)
        await self._ok(self.dashboard, "EmergencyStop()")

    async def speed(self, percent: int) -> None:
        await self._ok(self.dashboard, f"SpeedFactor({int(percent)})")

    async def status(self) -> str:
        return f"mode {await self.mode()}"

    async def mode(self) -> int:
        return int(await self._ok(self.dashboard, "RobotMode()"))

    async def pose(self) -> tuple:
        return tuple(
            float(v) for v in (await self._ok(self.dashboard, "GetPose()")).split(",")
        )

    async def error_id(self) -> int:
        return int(await self._ok(self.dashboard, "GetErrorID()"))

    async def move(self, x: float, y: float, z: float, r: float = 0.0) -> None:
        await self._ok(self.motion, f"MovL({num(x)},{num(y)},{num(z)},{num(r)})")

    async def grip(self, close: bool) -> None:
        await self._ok(self.motion, f"ToolDO(1,{1 if close else 0})")

    async def holding(self) -> bool:
        return (await self._ok(self.dashboard, "ToolDI(1)")) == "1"

    async def sync(self) -> None:
        """Wait for queued motion and raise ArmFault if the arm ended up in an error state."""
        code, _ = await self._cmd(self.motion, "Sync()")
        mode = await self.mode()
        if mode in (MODE_ERROR, MODE_COLLISION):
            logger.error("%s: stopped in mode %s", self.name, mode)
            raise ArmError(
                f"arm in mode {mode} (error id {await self.error_id()})", str(mode)
            )
        if code != 0:
            raise SimulatorDeviceError(f"arm: Sync returned {code}", str(code))
