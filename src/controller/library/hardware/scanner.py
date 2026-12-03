"""A 2D-code reader well on one accept-then-complete line port: TRIG, STATUS."""

from __future__ import annotations

from ...capabilities import device_type
from ...devices import InstrumentConn
from ...errors import DeviceError


@device_type("code_reader", role="instrument")
class ScannerClient:
    def __init__(self, host: str, port: int, timeout_s: float = 30.0, trace=None):
        self.conn = InstrumentConn(host, port, timeout_s, "scanner", trace)

    async def connect(self) -> None:
        await self.conn.open()

    async def close(self) -> None:
        await self.conn.close()

    async def status(self) -> str:
        return await self.conn.ask("STATUS")

    async def trigger(self) -> str | None:
        """Return the decoded string, or None for a no-read."""
        r = await self.conn.ask("TRIG")
        if r == "NOREAD":
            return None
        if r.startswith("OK,"):
            return r[3:]
        raise DeviceError(f"scanner: {r}", r.split(",")[-1])
