"""Where the agent's plain code learns the cell: what it can do (its capability model).

The planner never assumes what the cell is; it asks. What stands on the deck (rack types, vials) is not something
the cell can see: the person says it, in the request or in the window's rack dialog, and it travels in the plan
(`spec.racks`). Two sources answer what the cell is:

  ControllerInventory  the live answer, from the workcell controller service (`make ctl`).
  DemoInventory        the controller's declaration with no hardware behind it (`DemoCell`), for trying the agent
                       without the controller running, and for tests.
"""

from __future__ import annotations

import asyncio
from typing import Protocol


class Inventory(Protocol):
    def capabilities(self) -> dict:
        """The cell's capability model, as the controller publishes it (controller/capabilities.py)."""
        ...


class DemoInventory:
    """The controller's declaration, no hardware behind it (`DemoCell`). The demo MCP endpoint serves the same."""

    def __init__(self):
        from controller.cell import DemoCell

        self.cell = DemoCell()

    def capabilities(self) -> dict:
        return self.cell.capabilities()


class ControllerInventory:
    """Asks the workcell controller service."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8700):
        self.host, self.port = host, port

    def capabilities(self) -> dict:
        return asyncio.run(self._call("capabilities"))["capabilities"]

    async def _call(self, cmd: str, **kw) -> dict:
        from controller.api import ControllerClient

        client = ControllerClient(self.host, self.port)
        await client.open()
        try:
            return await client.call(cmd, **kw)
        finally:
            await client.close()
