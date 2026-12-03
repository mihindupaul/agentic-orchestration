"""Where the agent's plain code learns the cell: what it can do (its capability model) and which wells hold vials.

The planner never assumes what the cell is or what is on the deck; it asks. Two sources answer the same questions:

  ControllerInventory  the live answer, from the workcell controller service (`make ctl`), which in turn asks the
                       simulator. This is what the agent uses for real.
  DemoInventory        a fixed answer (the controller's `DemoCell`: full racks in bays 2 and 3, bay 8 empty), for
                       trying the agent without the controller running, and for tests.
"""

from __future__ import annotations

import asyncio
from typing import Protocol


class Inventory(Protocol):
    def capabilities(self) -> dict:
        """The cell's capability model, as the controller publishes it (controller/capabilities.py)."""
        ...

    def rack(self, bay: int) -> dict:
        """{"bay": n, "present": bool, "occupied": ["A1", ...]}"""
        ...


class DemoInventory:
    """The demo deck, fixed: the controller's `DemoCell` (full racks in bays 2 and 3, an empty rack in bay 8),
    or the `racks` given ({bay: [wells]}). The demo MCP endpoint serves the same `DemoCell`."""

    def __init__(self, racks: dict | None = None):
        from controller.cell import DemoCell

        self.cell = DemoCell(racks)

    def capabilities(self) -> dict:
        return self.cell.capabilities()

    def rack(self, bay: int) -> dict:
        r = self.cell.rack(bay)
        return {"bay": r["bay"], "present": r["present"], "occupied": r["occupied"]}


class ControllerInventory:
    """Asks the workcell controller service, which asks the simulator (rack maps are a simulator feature)."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8700):
        self.host, self.port = host, port

    def capabilities(self) -> dict:
        return asyncio.run(self._call("capabilities"))["capabilities"]

    def rack(self, bay: int) -> dict:
        reply = asyncio.run(self._call("rack_map", bay=bay))
        return {
            "bay": reply["bay"],
            "present": reply["present"],
            "occupied": reply["occupied"],
        }

    async def _call(self, cmd: str, **kw) -> dict:
        from controller.api import ControllerClient

        client = ControllerClient(self.host, self.port)
        await client.open()
        try:
            return await client.call(cmd, **kw)
        finally:
            await client.close()
