"""A balance module on one accept-then-complete line port: Z (tare), SI (now), S (when stable), STATUS."""

from __future__ import annotations

from ...capabilities import hardware
from ...errors import DeviceError
from ..kinds import Balance
from ..protocols import TaggedConn


@hardware(protocol=TaggedConn, timeout_s=60.0)
class BalanceClient(Balance):
    async def status(self) -> str:
        return await self.line.ask("STATUS")

    async def tare(self) -> None:
        r = await self.line.ask("Z")
        if not r.startswith("OK"):
            raise DeviceError(f"balance: tare answered {r!r}", "tare")

    async def weigh(self) -> float:
        r = await self.line.ask("S")
        parts = r.split(",")
        if parts[0] != "S" or len(parts) < 3:
            raise DeviceError(f"balance: {r}", parts[-1] if parts else "")
        return float(parts[1])
