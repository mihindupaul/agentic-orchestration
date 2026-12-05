"""The simulator's admin channel: JSON lines for rack loading, fault injection and inspection. Simulator-only:
real hardware has no such port, so a cell declares it only when its hardware is the simulator (it gives the
controller its rack maps).

    {"cmd": "rack_map", "slot": 3}   -> {"ok": true, "present": true, "barcode": "RACK003", "occupied": [...]}
"""

from __future__ import annotations

import json

from .errors import SimulatorDeviceError
from .framing import LineConn


class SimAdmin:
    """Simulator-only control channel (rack loading, fault injection, inspection)."""

    def __init__(self, host: str, port: int = 9000, trace=None):
        self.conn = LineConn(host, port, 10.0, "admin", trace)

    async def setup(self) -> None:
        await self.conn.open()

    async def stop(self) -> None:
        await self.conn.close()

    async def call(self, **req) -> dict:
        resp = json.loads(await self.conn.ask(json.dumps(req)))
        if not resp.get("ok"):
            raise SimulatorDeviceError(f"sim-admin: {resp.get('error')}", "admin")
        return resp
