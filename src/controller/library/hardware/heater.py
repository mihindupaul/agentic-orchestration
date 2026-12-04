"""A heated-well module on one accept-then-complete line port: HEAT,<celsius> (completes when stable), SET, OFF,
TEMP, STATUS. Its temperature range is the instance's (a cell declares it), not the module's."""

from __future__ import annotations

from ...capabilities import hardware
from ...errors import DeviceError
from ..kinds import Heater
from ..protocols import TaggedConn, num


@hardware(protocol=TaggedConn)
class HeaterClient(Heater):
    async def status(self) -> str:
        return await self.line.ask("STATUS")

    async def heat(self, celsius: float, timeout_s: float = 600.0) -> float:
        """Heat toward `celsius` and wait for the heater's completion: it replies once the well is stable at
        the target. Returns the temperature then. The heater gives up first (ERR,TIMEOUT); `timeout_s` only
        catches a heater that never answers."""
        r = await self.line.ask(f"HEAT,{num(celsius)}", timeout_s=timeout_s)
        if r.startswith("OK,REACHED,"):
            return float(r.split(",")[2])
        raise DeviceError(f"heater: {r}", r.split(",")[-1])

    async def off(self) -> None:
        r = await self.line.ask("OFF")
        if r != "OK,OFF":
            raise DeviceError(f"heater: {r}", r.split(",")[-1])

    async def temperature(self) -> tuple:
        r = await self.line.ask("TEMP")
        parts = r.split(",")
        if parts[0] != "T" or len(parts) != 4:
            raise DeviceError(f"heater: unexpected reply {r!r}", "bad_reply")
        state = parts[3]
        return float(parts[1]), None if state == "OFF" else float(parts[2]), state
