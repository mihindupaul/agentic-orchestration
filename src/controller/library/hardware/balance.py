"""A balance on one accept-then-complete line port: Z (tare), SI (now), S (when stable), STATUS."""

from __future__ import annotations

from ...capabilities import device_type
from ...devices import InstrumentConn
from ...errors import DeviceError


@device_type("balance", role="instrument")
class BalanceClient:
    def __init__(self, host: str, port: int, timeout_s: float = 60.0, trace=None):
        self.conn = InstrumentConn(host, port, timeout_s, "balance", trace)

    async def connect(self) -> None:
        await self.conn.open()

    async def close(self) -> None:
        await self.conn.close()

    async def tare(self) -> None:
        r = await self.conn.ask("Z")
        if not r.startswith("OK"):
            raise DeviceError(f"balance: tare answered {r!r}", "tare")

    async def status(self) -> str:
        return await self.conn.ask("STATUS")

    async def weigh_stable(self) -> float:
        r = await self.conn.ask("S")
        parts = r.split(",")
        if parts[0] != "S" or len(parts) < 3:
            raise DeviceError(f"balance: {r}", parts[-1] if parts else "")
        return float(parts[1])
