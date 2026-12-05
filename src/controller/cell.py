"""What the workcell is and what it can do, for a planner that has never seen it.

The controller publishes this description to the planning agent (over MCP, see `mcp_server.py`), so the agent
learns the cell from the cell instead of carrying its own copy. Nothing here is written by hand: it is the
capability model (`capabilities.reflect`: a cell's deck and devices, and the operations as the controller declares
them) put in words a model reads easily. `capabilities()` is the same model as data, for code.

`configuration()` is the whole of it for a person checking the cell after it has been configured: every device with
the driver that drives it, its ports and settings, every operation with its parameters, limits,
results and an example, and the deck. The planner reads `describe()`; a person asks for this.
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
            "which_rack": "the cell cannot see what stands in its bays: the person says which rack type stands in a "
            "bay and which wells hold vials",
            "rack_types": {
                rack.name: {
                    "rows": rack.row_letters,
                    "columns": f"1-{rack.cols}",
                    "wells": rack.size,
                    "vial": f"{rack.vial.name}, {rack.vial.diameter:g} x {rack.vial.length:g} mm",
                }
                for rack in model.rack_types().values()
            },
        },
        "stations_take_vials_up_to_mm": {
            name: s["max_vial_diameter"] for name, s in model.deck["stations"].items()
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


def configuration(cell: Cell | None = None, connection: dict | None = None) -> dict:
    """Everything `cell` declares, as the controller reads it back, for verification: the cell, its deck, its
    devices and how each is driven and reached, and every operation in full. `connection`: how the controller
    reaches the devices right now (host, port numbers, state), or None when nothing is connected."""
    cell = _cell(cell)
    model = reflect(cell)
    racks = model.racks()

    def param(p) -> dict:
        out = {"name": p.name, "type": p.type}
        if p.minimum is not None or p.maximum is not None:
            out["range"] = [p.minimum, p.maximum]
        if p.limits:
            out["range_from"] = f"the device's {p.limits!r} setting"
        if p.unit:
            out["unit"] = p.unit
        if p.description:
            out["description"] = p.description
        return out

    def result(r) -> dict:
        out = {"name": r.name, "type": r.type}
        if r.unit:
            out["unit"] = r.unit
        if r.description:
            out["description"] = r.description
        return out

    deck = model.deck
    connection = connection or {
        "connected": False,
        "note": "a declaration only: no hardware behind it",
    }
    numbers = {
        **cell.ports,
        **connection.get("ports", {}),
    }  # live port numbers, else the declared ones

    def ports(d) -> dict:
        return {
            port: {"cell_port": name, "number": numbers.get(name)}
            for port, name in d.ports.items()
        }

    return {
        "cell": {"name": cell.name, "description": cell.description},
        "connection": {k: v for k, v in connection.items() if k != "ports"},
        "deck": {
            "name": deck["name"],
            "bays": [
                {
                    "bay": b["bay"],
                    "rack": b["rack"],
                    "rows": racks[b["bay"]].row_letters,
                    "columns": f"1-{racks[b['bay']].cols}",
                    "wells": racks[b["bay"]].rows * racks[b["bay"]].cols,
                    "centre_mm": b["centre"],
                }
                for b in deck["bays"]
            ],
            "rack_types": deck["rack_types"],
            "stations": deck["stations"],
            "heights_mm": deck["heights"],
            "home": deck["home"],
        },
        "devices": [
            {
                "name": d.name,
                "role": d.role,
                "kind": d.kind,
                "does": d.description,
                "station": d.station,
                "implementation": d.implementation,
                "ports": ports(d),
                "settings": d.settings,
                "operations": [
                    o.name for o in model.operations.values() if o.uses == d.name
                ],
            }
            for d in model.devices.values()
        ],
        "operations": [
            {
                "name": o.name,
                "device": o.uses or "none (a lookup; occupies no device)",
                "description": o.description,
                "parameters": [param(p) for p in o.params],
                "results": [result(r) for r in o.results],
                "example_result": o.example,
            }
            for o in model.operations.values()
        ],
        "admin_channel": (
            {"cell_port": cell.admin, "number": numbers.get(cell.admin)}
            if cell.admin
            else None
        ),
    }


class DemoCell:
    """A cell's declaration with no hardware behind it: what the MCP endpoint serves for trying the planning agent
    without `make ctl`, and for tests."""

    def __init__(self, cell: Cell | None = None):
        self.cell = _cell(cell)
        self.deck = self.cell.deck

    def describe(self) -> dict:
        return describe(self.cell)

    def capabilities(self) -> dict:
        return capabilities(self.cell)

    def configuration(self) -> dict:
        return configuration(
            self.cell,
            {
                "connected": False,
                "note": "the declaration alone, no hardware behind it",
            },
        )
