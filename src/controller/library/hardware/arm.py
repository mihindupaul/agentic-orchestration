"""The arm's command protocol: a SCARA arm on two TCP ports (dashboard and motion), DOBOT-style commands.

A device type of the library: a cell declares an arm instance of this type with its ports
(`cells/<cell>/devices.py`)."""

from __future__ import annotations

import re

from ...capabilities import device_type
from ...devices import LineConn, _num
from ...errors import ArmFault, DeviceError

MODE_DISABLED, MODE_IDLE, MODE_RUNNING, MODE_ERROR, MODE_COLLISION = 4, 5, 7, 9, 11
_ARM_REPLY = re.compile(r"^(-?\d+),\{(.*?)\},")


@device_type("scara_arm", role="arm")
class ArmClient:
    """DOBOT-style command set. Motion is queued by the arm; `sync()` waits for it to finish."""

    def __init__(
        self,
        host: str,
        dashboard_port: int,
        motion_port: int,
        timeout_s: float = 60.0,
        trace=None,
    ):
        self.dash = LineConn(host, dashboard_port, timeout_s, "dashboard", trace)
        self.motion = LineConn(host, motion_port, timeout_s, "motion", trace)

    async def connect(self) -> None:
        await self.dash.open()
        await self.motion.open()

    async def close(self) -> None:
        await self.dash.close()
        await self.motion.close()

    async def _cmd(self, conn: LineConn, text: str) -> tuple:
        raw = await conn.ask(text)
        m = _ARM_REPLY.match(raw)
        if not m:
            raise DeviceError(
                f"arm: unparseable reply {raw!r} to {text!r}", "bad_reply"
            )
        return int(m.group(1)), m.group(2)

    async def _ok(self, conn: LineConn, text: str) -> str:
        code, values = await self._cmd(conn, text)
        if code != 0:
            raise DeviceError(f"arm: {text} returned {code}", str(code))
        return values

    async def enable(self) -> None:
        await self._ok(self.dash, "EnableRobot()")

    async def disable(self) -> None:
        await self._ok(self.dash, "DisableRobot()")

    async def clear_error(self) -> None:
        await self._ok(self.dash, "ClearError()")

    async def emergency_stop(self) -> None:
        await self._ok(self.dash, "EmergencyStop()")

    async def speed(self, percent: int) -> None:
        await self._ok(self.dash, f"SpeedFactor({int(percent)})")

    async def mode(self) -> int:
        return int(await self._ok(self.dash, "RobotMode()"))

    async def pose(self) -> tuple:
        return tuple(
            float(v) for v in (await self._ok(self.dash, "GetPose()")).split(",")
        )

    async def error_id(self) -> int:
        return int(await self._ok(self.dash, "GetErrorID()"))

    async def move_l(self, x: float, y: float, z: float, r: float = 0.0) -> None:
        await self._ok(self.motion, f"MovL({_num(x)},{_num(y)},{_num(z)},{_num(r)})")

    async def tool(self, close: bool) -> None:
        await self._ok(self.motion, f"ToolDO(1,{1 if close else 0})")

    async def holding(self) -> bool:
        return (await self._ok(self.dash, "ToolDI(1)")) == "1"

    async def sync(self) -> None:
        """Wait for queued motion and raise ArmFault if the arm ended up in an error state."""
        code, _ = await self._cmd(self.motion, "Sync()")
        mode = await self.mode()
        if mode in (MODE_ERROR, MODE_COLLISION):
            raise ArmFault(f"arm in mode {mode} (error id {await self.error_id()})")
        if code != 0:
            raise DeviceError(f"arm: Sync returned {code}", str(code))
