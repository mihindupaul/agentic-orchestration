"""A heated well on one accept-then-complete line port: HEAT,<celsius> (completes when stable), SET, OFF, TEMP,
STATUS. Its temperature range is the instance's (a cell declares it), not the type's."""

from __future__ import annotations

from ...capabilities import device_type
from ...devices import InstrumentConn, _num
from ...errors import DeviceError


@device_type("heater", role="instrument")
class HeaterClient:
    """Heated well: HEAT,<celsius> / OFF / TEMP / STATUS."""

    def __init__(self, host: str, port: int, timeout_s: float = 30.0, trace=None):
        self.conn = InstrumentConn(host, port, timeout_s, "heater", trace)

    async def connect(self) -> None:
        await self.conn.open()

    async def close(self) -> None:
        await self.conn.close()

    async def status(self) -> str:
        return await self.conn.ask("STATUS")

    async def heat(self, celsius: float, timeout_s: float = 600.0) -> float:
        """Heat toward `celsius` and wait for the heater's completion: it replies once the well is stable at
        the target. Returns the temperature then. The heater gives up first (ERR,TIMEOUT); `timeout_s` only
        catches a heater that never answers."""
        r = await self.conn.ask(f"HEAT,{_num(celsius)}", timeout_s=timeout_s)
        if r.startswith("OK,REACHED,"):
            return float(r.split(",")[2])
        raise DeviceError(f"heater: {r}", r.split(",")[-1])

    async def off(self) -> None:
        r = await self.conn.ask("OFF")
        if r != "OK,OFF":
            raise DeviceError(f"heater: {r}", r.split(",")[-1])

    async def read(self) -> tuple:
        """(current celsius, target celsius or None when off, state OFF | HEATING | STABLE)."""
        r = await self.conn.ask("TEMP")
        parts = r.split(",")
        if parts[0] != "T" or len(parts) != 4:
            raise DeviceError(f"heater: unexpected reply {r!r}", "bad_reply")
        state = parts[3]
        return float(parts[1]), None if state == "OFF" else float(parts[2]), state
