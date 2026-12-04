"""A 2D-code reader module on one accept-then-complete line port: TRIG, STATUS."""

from __future__ import annotations

from ...capabilities import hardware
from ...errors import DeviceError
from ..kinds import CodeReader
from ..protocols import TaggedConn


@hardware(protocol=TaggedConn)
class ScannerClient(CodeReader):
    async def status(self) -> str:
        return await self.line.ask("STATUS")

    async def read(self) -> str | None:
        """Return the decoded string, or None for a no-read."""
        r = await self.line.ask("TRIG")
        if r == "NOREAD":
            return None
        if r.startswith("OK,"):
            return r[3:]
        raise DeviceError(f"scanner: {r}", r.split(",")[-1])
