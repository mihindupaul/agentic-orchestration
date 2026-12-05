"""The simulated workcell's heated well: one plain driver class on its accept-then-complete line protocol.

    HEAT,<celsius>  heat and complete once stable there  -> OK,REACHED,<celsius>  (ERR,TIMEOUT / ERR,ABORTED /
                                                            ERR,RANGE / ERR,NO_VIAL)
    TEMP            the temperature now                   -> T,<current>,<target>,<OFF|HEATING|STABLE>
    OFF             switch off; cools toward ambient      -> OK,OFF
    STATUS          the heater's state                    -> OK,<OFF|HEATING|STABLE>,<VIAL|EMPTY>

`set_temperature` returns on the heater's own completion: nothing polls.
"""

from __future__ import annotations

import logging

from .errors import SimulatorDeviceError
from .framing import TaggedConn, num

logger = logging.getLogger(__name__)


class WorkcellHeater:
    """The heater on one accept-then-complete line (`self.line`)."""

    REACH_S = 600.0  # the heater gives up first (ERR,TIMEOUT); this only catches one that never answers
    supports_active_cooling = (
        True  # it moves toward any target in its range, down as well as up
    )

    def __init__(
        self,
        host: str,
        port: int = 5003,
        timeout: float = 30.0,
        name: str = "heater",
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
        """Disconnect only: the device is left as it is (a heat carries on)."""
        await self.line.close()
        logger.info("%s: stopped", self.name)

    async def set_temperature(self, temperature: float) -> float:
        logger.info("%s: setting temperature to %.1f C", self.name, temperature)
        r = await self.line.ask(f"HEAT,{num(temperature)}", timeout_s=self.REACH_S)
        if r.startswith("OK,REACHED,"):
            reached = float(r.split(",")[2])
            logger.info("%s: stable at %.1f C", self.name, reached)
            return reached
        logger.warning("%s: heating to %.1f C answered %r", self.name, temperature, r)
        raise SimulatorDeviceError(f"heater: {r}", r.split(",")[-1])

    async def request_current_temperature(self) -> float:
        return (await self.request_temperature_state())[0]

    async def request_temperature_state(self) -> tuple:
        r = await self.line.ask("TEMP")
        parts = r.split(",")
        if parts[0] != "T" or len(parts) != 4:
            logger.error("%s: unexpected reply %r", self.name, r)
            raise SimulatorDeviceError(f"heater: unexpected reply {r!r}", "bad_reply")
        state = parts[3]
        return float(parts[1]), None if state == "OFF" else float(parts[2]), state

    async def stop_temperature_control(self) -> None:
        r = await self.line.ask("OFF")
        if r != "OK,OFF":
            logger.error("%s: switching off answered %r", self.name, r)
            raise SimulatorDeviceError(f"heater: {r}", r.split(",")[-1])
        logger.info("%s: temperature control off", self.name)

    async def status(self) -> str:
        return await self.line.ask("STATUS")
