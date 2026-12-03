"""What the workcell is and what it can do, for a planner that has never seen it.

The controller publishes this description (over MCP, see `mcp_server.py`, and as the JSON API's `describe`
command), so a planning agent learns the cell from the cell instead of carrying its own copy. The rack bays
and their geometry come from the deck file; the instruments, the steps they serve and their limits are written
here for now. A later step declares them where the operations are defined, and this module reads them from
there.
"""

from __future__ import annotations

from .deck import Deck, well_name


def describe(deck: Deck) -> dict:
    bays = sorted(deck.bays)
    shapes = {(deck.bays[b].rows, deck.bays[b].cols) for b in bays}
    if len(shapes) != 1:
        raise ValueError("the description assumes one rack size for every bay")
    ((rows, cols),) = shapes
    return {
        "rack_bays": {
            "bays": bays,
            "rows": "".join(well_name(r, 0)[0] for r in range(rows)),
            "columns": f"1-{cols}",
            "wells_per_rack": rows * cols,
        },
        "instruments": {
            "code_reader": "reads the 2D code of one vial (step: scan)",
            "balance": "weighs one vial (step: weigh)",
            "heater": "heats one vial to 25-100 C and holds it (step: heat)",
        },
        "arm": "moves one vial at a time between rack wells and instruments; the scheduler does the moves",
        "parallel": "processes run at the same time; while a vial heats, the arm and the other instruments "
        "serve other vials. Each instrument holds one vial at a time.",
        "steps": {
            "scan": {
                "tries": "1-10, default 3",
                "measures": "code (text, missing if unread), read (true/false)",
            },
            "weigh": {"measures": "grams"},
            "heat": {
                "celsius": "25-100",
                "hold_s": "0-3600 seconds at temperature",
                "measures": "celsius",
            },
        },
    }


class DemoCell:
    """The simulator's demo deck, fixed (full racks in bays 2 and 3, an empty rack in bay 8), with no hardware
    behind it: what the MCP endpoint serves for trying the planning agent without `make ctl`, and for tests."""

    def __init__(self, racks: dict | None = None, deck: Deck | None = None):
        self.deck = deck or Deck.load()
        self.racks = racks if racks is not None else {2: None, 3: None, 8: []}

    def describe(self) -> dict:
        return describe(self.deck)

    async def rack_map(self, bay: int) -> dict:
        return self.rack(bay)

    def rack(self, bay: int) -> dict:
        self.deck.bay(bay)  # ValueError for a bay the deck does not have
        if bay not in self.racks:
            return {"bay": bay, "present": False, "barcode": None, "occupied": []}
        wells = self.racks[bay]
        if wells is None:  # a full rack
            wells = self.deck.wells(bay)
        return {
            "bay": bay,
            "present": True,
            "barcode": f"DEMO-{bay}",
            "occupied": sorted(wells),
        }
