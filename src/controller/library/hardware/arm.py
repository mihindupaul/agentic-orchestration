"""A SCARA arm module on two line ports (dashboard and motion), DOBOT-style commands.

Implements the `Arm` kind (`library/kinds.py`); a cell declares an arm of this module with its two ports
(`cells/<cell>/devices.py`)."""

from __future__ import annotations

import re

from ...capabilities import hardware
from ...errors import ArmFault, DeviceError
from ..kinds import Arm
from ..protocols import LineConn, num

MODE_DISABLED, MODE_IDLE, MODE_RUNNING, MODE_ERROR, MODE_COLLISION = 4, 5, 7, 9, 11
_ARM_REPLY = re.compile(r"^(-?\d+),\{(.*?)\},")


@hardware(protocol=LineConn, ports=("dashboard", "motion"), timeout_s=60.0)
class ArmClient(Arm):
    """DOBOT-style command set. Motion is queued by the arm; `sync()` waits for it to finish."""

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
        await self._ok(self.dashboard, "EnableRobot()")

    async def disable(self) -> None:
        await self._ok(self.dashboard, "DisableRobot()")

    async def clear_error(self) -> None:
        await self._ok(self.dashboard, "ClearError()")

    async def emergency_stop(self) -> None:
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
            raise ArmFault(f"arm in mode {mode} (error id {await self.error_id()})")
        if code != 0:
            raise DeviceError(f"arm: Sync returned {code}", str(code))
