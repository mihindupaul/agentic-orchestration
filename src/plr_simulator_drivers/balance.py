"""The simulated workcell's balance: one plain driver class on its accept-then-complete line protocol.

    Z       zero the reading with what is on the pan      -> OK,TARED
    S       the reading once stable                      -> S,<grams>,g    (ERR,TIMEOUT if it never settles)
    SI      the reading now                              -> S|D,<grams>,g  (D: still settling)
    STATUS  the balance's state                          -> OK,<LOADED|EMPTY>,<STABLE|SETTLING>

The balance has one zero command, so `zero` and `tare` are the same command here.
"""

from __future__ import annotations

import logging
from typing import Literal

from .errors import SimulatorDeviceError
from .framing import TaggedConn

logger = logging.getLogger(__name__)


class WorkcellBalance:
    """The balance on one accept-then-complete line (`self.line`)."""

    def __init__(
        self,
        host: str,
        port: int = 5001,
        timeout: float = 60.0,
        name: str = "balance",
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

    async def zero(self) -> None:
        await self.tare()

    async def tare(self) -> None:
        r = await self.line.ask("Z")
        if not r.startswith("OK"):
            logger.error("%s: tare answered %r", self.name, r)
            raise SimulatorDeviceError(f"balance: tare answered {r!r}", "tare")
        logger.info("%s: tared", self.name)

    async def read_weight(self, timeout: Literal["stable", 0] = "stable") -> float:
        if timeout not in ("stable", 0):
            raise ValueError(f"balance: timeout must be 'stable' or 0, not {timeout!r}")
        r = await self.line.ask("S" if timeout == "stable" else "SI")
        parts = r.split(",")
        if parts[0] not in ("S", "D") or len(parts) < 3:
            logger.error("%s: weighing answered %r", self.name, r)
            raise SimulatorDeviceError(f"balance: {r}", parts[-1] if parts else "")
        grams = float(parts[1])
        logger.info("%s: read %.4f g (%s)", self.name, grams, timeout)
        return grams

    async def status(self) -> str:
        return await self.line.ask("STATUS")
