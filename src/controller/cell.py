"""What the workcell is and what it can do, for a planner that has never seen it.

The controller publishes this description to the planning agent (over MCP, see `mcp_server.py`), so the agent
learns the cell from the cell instead of carrying its own copy. Nothing here is written by hand: it is the
capability model (`capabilities.reflect`: a cell's deck and devices, and the operations as the controller declares
them) put in words a model reads easily. `capabilities()` is the same model as data, for code.
"""

from __future__ import annotations

from .capabilities import Capabilities, Cell, reflect


def _cell(cell: Cell | None) -> Cell:
    from .cells import DEFAULT

    return cell or DEFAULT


def capabilities(cell: Cell | None = None) -> dict:
    """The machine-readable model of `cell` (default: `cells.DEFAULT`): deck, devices, operations with parameters,
    results and examples."""
    return reflect(_cell(cell)).as_dict()


def describe(cell: Cell | None = None) -> dict:
    """The model in words, for a planning agent."""
    return summarise(reflect(_cell(cell)))


def summarise(model: Capabilities) -> dict:
    racks = model.racks()  # bay -> the rack standing there

    def returns(op) -> str:
        if not op.results:
            return ""
        parts = [
            f"{r.name} ({r.type}{', ' + r.unit if r.unit else ''})" for r in op.results
        ]
        return f" Returns: {', '.join(parts)}."

    def ops(name: str) -> dict:
        return {
            op.name: op.description
            + "".join(f" [{p.describe()}]" for p in op.params if p.type != "place")
            + returns(op)
            for op in model.operations.values()
            if op.uses == name
        }

    arm = next(d for d in model.devices.values() if d.role == "arm")
    return {
        "rack_bays": {
            "bays": sorted(racks),
            "racks": {
                rack.name: {
                    "in_bays": sorted(b for b, r in racks.items() if r == rack),
                    "rows": rack.row_letters,
                    "columns": f"1-{rack.cols}",
                    "wells": rack.rows * rack.cols,
                }
                for rack in dict.fromkeys(racks.values())
            },
        },
        "arm": f"{arm.description}; the scheduler does the moves",
        "instruments": {
            d.name: {"does": d.description, "operations": ops(d.name)}
            for d in model.devices.values()
            if d.role == "instrument"
        },
        "parallel": "each device runs one operation at a time, all of them at once: while a vial is in one "
        "instrument, the arm and the other instruments serve other vials",
    }


class DemoCell:
    """A cell's demo deck (`cell.demo_racks`, or the `racks` given: {bay: wells}, None for a full rack), fixed, with
    no hardware behind it: what the MCP endpoint serves for trying the planning agent without `make ctl`, and for
    tests."""

    def __init__(self, racks: dict | None = None, cell: Cell | None = None):
        self.cell = _cell(cell)
        self.deck = self.cell.deck
        self.racks = racks if racks is not None else dict(self.cell.demo_racks)

    def describe(self) -> dict:
        return describe(self.cell)

    def capabilities(self) -> dict:
        return capabilities(self.cell)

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
