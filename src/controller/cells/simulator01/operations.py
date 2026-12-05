"""simulator01's operations: what a client (Orca, the planner, the API) may ask this cell to do.

Each is declared where it is implemented, with `@operation`: which of the cell's devices it occupies, what it
does, its parameters (a range can come from a device's settings, `devices.py`), its results and an example result.
The function gets the cell's `Workcell` (`controller/operations.py`: the devices and the deck) and the request's
checked arguments. The controller (`controller/controller.py`) reads these declarations back: its locks, its
request checks, the planner's `describe_cell` and the capability model all come from here.
"""

from __future__ import annotations

from ...capabilities import Param, Result, operation
from ...errors import DeviceError, InvalidRequest, OperationError
from ...operations import where_words

WHERE = Param(
    "where",
    "place",
    description='a rack well ("3 A1", or {"bay": 3, "well": "A1"}) or a station ("scanner")',
)


@operation(
    uses="arm",
    description="Move the arm to its home position, clear of everything.",
    results=[Result("at", "text")],
    example={"at": "home"},
)
async def home(workcell) -> dict:
    await workcell.go("home")
    return {"at": "home"}


@operation(
    uses="arm",
    description="Pick the vial at a rack well or out of a station. An empty well is GripperEmpty, "
    "not a fault.",
    params=[WHERE],
    results=[Result("at", "text")],
    example={"at": "bay 3 A1"},
)
async def pick(workcell, where) -> dict:
    return {"at": (await workcell.pick(where_words(where))).name}


@operation(
    uses="arm",
    description="Put the held vial into a rack well, or set it down in a station and let go.",
    params=[WHERE],
    results=[
        Result("at", "text"),
        Result("holding", "boolean", description="still held (a docking station)"),
    ],
    example={"at": "bay 8 A1", "holding": False},
)
async def place(workcell, where) -> dict:
    t = await workcell.place(where_words(where))
    return {"at": t.name, "holding": t.docks}


@operation(
    uses="scanner",
    description="Read the 2D code of the vial in the scanner. A no-read is a result (code null), "
    "not an error.",
    results=[Result("code", "text", description="null when the code did not read")],
    example={"code": "RACK003-A1"},
)
async def scan(workcell) -> dict:
    barcode = await workcell.dev.scanner.scan_barcode()  # None: no code read
    return {"code": barcode.data if barcode else None}


@operation(
    uses="balance",
    description="Weigh the vial on the balance, once the reading is stable.",
    results=[Result("grams", "number", unit="g")],
    example={"grams": 1.8},
)
async def weigh(workcell) -> dict:
    return {"grams": await workcell.dev.balance.read_weight(timeout="stable")}


@operation(
    uses="balance",
    description="Zero the balance with what is on it now.",
    example={},
)
async def tare(workcell) -> dict:
    await workcell.dev.balance.tare()
    return {}


@operation(
    uses="heater",
    description="Heat the vial in the heater well; completes when the heater is stable at the target. "
    "How long to hold it there is the workflow's choice.",
    params=[
        Param("celsius", "number", unit="C", limits="celsius")
    ],  # the heater's range
    results=[
        Result("target", "number", unit="C"),
        Result("celsius", "number", unit="C", description="when it was reached"),
    ],
    example={"target": 40.0, "celsius": 40.0},
)
async def heat(workcell, celsius: float) -> dict:
    try:
        # returns on the heater's completion, with the temperature reached
        current = await workcell.dev.heater.set_temperature(celsius)
    except (
        DeviceError
    ) as exc:  # the simulator heater's error codes, as the controller means them
        if exc.code == "RANGE":
            raise InvalidRequest(f"heat: {celsius:g} C is outside the heater's range")
        if exc.code == "NO_VIAL":
            raise OperationError("heat: no vial in the heater")
        if (
            exc.code == "TIMEOUT"
        ):  # a heater problem, not a bad request: someone has to look
            raise DeviceError(f"heat: the heater did not reach {celsius:g} C", exc.code)
        if exc.code == "ABORTED":
            raise DeviceError(f"heat: stopped before reaching {celsius:g} C", exc.code)
        raise
    return {"target": float(celsius), "celsius": current}


@operation(
    uses="heater",
    description="Read the heater: temperature, target and state (OFF, HEATING or STABLE).",
    results=[
        Result("celsius", "number", unit="C"),
        Result("target", "number", unit="C", description="null when off"),
        Result("state", "text"),
        Result("stable", "boolean"),
    ],
    example={"celsius": 22.0, "target": None, "state": "OFF", "stable": False},
)
async def temperature(workcell) -> dict:
    current, target, state = await workcell.dev.heater.request_temperature_state()
    return {
        "celsius": current,
        "target": target,
        "state": state,
        "stable": state == "STABLE",
    }


@operation(
    uses="heater",
    description="Switch the heater off; it cools back toward room temperature.",
    example={},
)
async def heater_off(workcell) -> dict:
    await workcell.dev.heater.stop_temperature_control()
    return {}


@operation(
    uses=None,
    description="Which wells of a bay hold vials. Only the simulator can answer; real hardware would "
    "need a rack scan, so callers must cope with this being unavailable.",
    params=[Param("bay", "integer", description="a bay of the deck")],
    results=[
        Result("bay", "integer"),
        Result("present", "boolean", description="a rack stands in the bay"),
        Result("barcode", "text"),
        Result("occupied", "list", description="well names, e.g. A1"),
    ],
    example={"bay": 3, "present": True, "barcode": "RACK003", "occupied": ["A1"]},
)
async def rack_map(workcell, bay: int) -> dict:
    admin = workcell.dev.admin
    if admin is None:
        raise OperationError("no tube map available on this hardware")
    workcell.deck.bay(int(bay))
    r = await admin.call(cmd="rack_map", slot=int(bay))
    return {
        "bay": int(bay),
        "present": r["present"],
        "barcode": r["barcode"],
        "occupied": r["occupied"],
    }
