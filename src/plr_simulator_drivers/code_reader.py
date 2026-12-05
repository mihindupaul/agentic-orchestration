"""The simulated workcell's code reader: one plain driver class on its accept-then-complete line protocol.

    TRIG    read the barcode on the label of the vial in the well     -> OK,<code> | NOREAD
    STATUS  the reader's state                                       -> OK,...

A no-read is a result (None), as in PyLabRobot's own barcode-scanner drivers: a code that does not read is
something the workflow decides about, not a failure.
"""

from __future__ import annotations

import logging

from pylabrobot.resources.barcode import Barcode

from .errors import SimulatorDeviceError
from .framing import TaggedConn

logger = logging.getLogger(__name__)


class WorkcellCodeReader:
    """The code reader on one accept-then-complete line (`self.line`)."""

    def __init__(
        self,
        host: str,
        port: int = 5002,
        timeout: float = 30.0,
        name: str = "scanner",
        trace=None,
    ):
        """`trace(device, line_sent, reply)`, if given, sees every command and its reply."""
        self.name = name
        self.line = TaggedConn(host, port, timeout, name, trace)
        self.connections = {name: self.line}

    async def setup(self) -> None:
        await self.line.open()
        logger.info("%s: set up", self.name)

    async def stop(self) -> None:
        """Disconnect only: the device is left as it is."""
        await self.line.close()
        logger.info("%s: stopped", self.name)

    async def scan_barcode(self) -> Barcode | None:
        r = await self.line.ask("TRIG")
        if r == "NOREAD":
            logger.info("%s: no code read", self.name)
            return None
        if r.startswith("OK,"):
            logger.info("%s: read %s", self.name, r[3:])
            return Barcode(
                data=r[3:],
                symbology="Code 128 (Subset B and C)",
                position_on_resource="front",
            )
        logger.error("%s: reading answered %r", self.name, r)
        raise SimulatorDeviceError(f"scanner: {r}", r.split(",")[-1])

    async def status(self) -> str:
        return await self.line.ask("STATUS")
