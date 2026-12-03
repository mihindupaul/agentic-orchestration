"""The controller service: the one owner of the hardware, running one labware operation at a time.

It adds what a shared instrument needs on top of `operations.py`:
  - one operation at a time per piece of hardware (arm, code reader, balance, heater): a request for hardware
    that is busy is refused, not queued, while the others carry on (the heater can be read while the arm
    moves);
  - a fault latch: after an arm fault, a lost reply or a lost vial, every operation is refused until an
    operator has made the cell safe and called `clear_fault`;
  - a log of what was done.
It makes no decisions about samples. Sequencing operations into a rack job, retrying, and deciding what
to do with a tube that would not scan belong to the workflow that calls it (Orca, compiled by the agent).
"""

from __future__ import annotations

import asyncio
import contextlib
import time

from . import cell
from .capabilities import Cell, Param, Result, operation, operations, reflect
from .devices import Devices
from .errors import (
    ArmFault,
    ControllerBusy,
    ControllerFault,
    DeviceError,
    DeviceTimeout,
    InvalidRequest,
    OperationError,
    VialLost,
)
from .operations import Workcell

WHERE = Param(
    "where",
    "place",
    description='a rack well ("3 A1", or {"bay": 3, "well": "A1"}) or a station ("scanner")',
)


def where_words(where) -> list:
    """Accept '3 A1', ['3', 'A1'], {'bay': 3, 'well': 'A1'} or {'station': 'scanner'}."""
    if isinstance(where, dict):
        if "station" in where:
            return [str(where["station"])]
        if "bay" in where and "well" in where:
            return [str(where["bay"]), str(where["well"])]
        raise InvalidRequest(f"cannot read a place from {where!r}")
    if isinstance(where, (list, tuple)):
        return [str(w) for w in where]
    if isinstance(where, str) and where.strip():
        return where.split()
    raise InvalidRequest('missing \'where\', e.g. "3 A1" or "scanner"')


class Controller:
    def __init__(self, host: str, ports: dict | None = None, cell: Cell | None = None):
        """The controller for `cell` (default: `cells.DEFAULT`), its devices at `host`; `ports` overrides the cell's
        port numbers (tests run the simulator on free ports)."""
        from .cells import DEFAULT

        self.declaration = (
            cell or DEFAULT
        )  # the cell, as its folder under cells/ declares it
        self.model = reflect(
            self.declaration
        )  # the operations as its devices take them
        self.deck = self.declaration.deck
        self.dev = Devices(host, ports, cell=self.declaration)
        self.cell = Workcell(
            self.dev, self.deck
        )  # the labware operations on its devices
        self.arm, self.admin = self.dev.arm, self.dev.admin
        self.fault: str | None = None
        self._locks = {name: asyncio.Lock() for name in set(RESOURCE.values()) if name}
        self._events: list = []

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> "Controller":
        await self.dev.connect()
        await self.cell.enable()
        await self.cell.go("home")
        self._log("started")
        return self

    async def stop(self) -> None:
        await self.dev.close()

    def _log(self, msg: str, **kw) -> None:
        self._events.append({"t": time.time(), "msg": msg, **kw})
        del self._events[:-500]

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        busy = sorted(name for name, lock in self._locks.items() if lock.locked())
        return {
            "fault": self.fault,
            "busy": bool(busy),
            "busy_hardware": busy,
            "at": self.cell.at.name if self.cell.at else None,
            "bays": sorted(self.deck.bays),
            "stations": sorted(self.deck.stations),
            "operations": list(OPERATIONS),
        }

    def events(self, n: int = 50) -> list:
        return self._events[-n:]

    def describe(self) -> dict:
        """What the cell is and what it can do, in words for a planner (cell.py): served over MCP."""
        return cell.describe(self.declaration)

    def capabilities(self) -> dict:
        """The same as data: the deck, the devices and the operations as declared (capabilities.py)."""
        return cell.capabilities(self.declaration)

    async def rack_map(self, bay: int) -> dict:
        """Which wells of a bay hold vials (the `rack_map` operation)."""
        return await self.run("rack_map", bay=bay)

    # ------------------------------------------------------------------ operations
    async def run(self, op: str, **args) -> dict:
        """Run one operation and return its result. Raises ControllerBusy / ControllerFault (nothing
        happened), InvalidRequest (can never work as asked) or the operation's own error."""
        if op not in OPERATIONS:
            raise InvalidRequest(
                f"unknown operation {op!r} (have {', '.join(OPERATIONS)})"
            )
        if self.fault:
            raise ControllerFault(f"faulted: {self.fault}; clear_fault first")
        resource = RESOURCE[op]
        lock = self._locks.get(resource)
        if lock is not None and lock.locked():
            raise ControllerBusy(f"the {resource} is busy with another operation")
        fn = getattr(self, f"_op_{op}")
        args = self.model.operations[op].check(
            args
        )  # as declared: names, types, ranges
        async with lock or contextlib.nullcontext():
            try:
                result = await fn(**args)
            except ValueError as exc:  # bad address, bad well name
                raise InvalidRequest(str(exc))
            except (ArmFault, DeviceTimeout, VialLost) as exc:
                self.cell.forget_position()
                self.fault = f"{type(exc).__name__}: {exc}"
                self._log("fault", op=op, error=self.fault)
                raise
            except (OperationError, DeviceError) as exc:
                self.cell.forget_position()
                self._log("failed", op=op, args=args, error=str(exc))
                raise
            self._log(op, args=args, result=result)
            return result

    @operation(
        uses="arm",
        description="Move the arm to its home position, clear of everything.",
        results=[Result("at", "text")],
        example={"at": "home"},
    )
    async def _op_home(self) -> dict:
        await self.cell.go("home")
        return {"at": "home"}

    @operation(
        uses="arm",
        description="Pick the vial at a rack well or out of a station. An empty well is GripperEmpty, "
        "not a fault.",
        params=[WHERE],
        results=[Result("at", "text")],
        example={"at": "bay 3 A1"},
    )
    async def _op_pick(self, where) -> dict:
        return {"at": (await self.cell.pick(where_words(where))).name}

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
    async def _op_place(self, where) -> dict:
        t = await self.cell.place(where_words(where))
        return {"at": t.name, "holding": t.docks}

    @operation(
        uses="scanner",
        description="Read the 2D code of the vial in the scanner. A no-read is a result (code null), "
        "not an error.",
        results=[Result("code", "text", description="null when the code did not read")],
        example={"code": "RACK003-A1"},
    )
    async def _op_scan(self) -> dict:
        return {"code": await self.cell.scan()}

    @operation(
        uses="balance",
        description="Weigh the vial on the balance, once the reading is stable.",
        results=[Result("grams", "number", unit="g")],
        example={"grams": 1.8},
    )
    async def _op_weigh(self) -> dict:
        return {"grams": await self.cell.weigh()}

    @operation(
        uses="balance",
        description="Zero the balance with what is on it now.",
        example={},
    )
    async def _op_tare(self) -> dict:
        await self.cell.tare()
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
    async def _op_heat(self, celsius: float) -> dict:
        try:
            return await self.cell.heat(celsius)
        except DeviceError as exc:
            if exc.code == "RANGE":
                raise InvalidRequest(
                    f"heat: {celsius:g} C is outside the heater's range"
                )
            if exc.code == "NO_VIAL":
                raise OperationError("heat: no vial in the heater")
            if (
                exc.code == "TIMEOUT"
            ):  # a heater problem, not a bad request: someone has to look
                raise DeviceError(
                    f"heat: the heater did not reach {celsius:g} C", exc.code
                )
            if exc.code == "ABORTED":
                raise DeviceError(
                    f"heat: stopped before reaching {celsius:g} C", exc.code
                )
            raise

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
    async def _op_temperature(self) -> dict:
        return await self.cell.temperature()

    @operation(
        uses="heater",
        description="Switch the heater off; it cools back toward room temperature.",
        example={},
    )
    async def _op_heater_off(self) -> dict:
        await self.cell.heater_off()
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
    async def _op_rack_map(self, bay: int) -> dict:
        if self.admin is None:
            raise OperationError("no tube map available on this hardware")
        self.deck.bay(int(bay))
        r = await self.admin.call(cmd="rack_map", slot=int(bay))
        return {
            "bay": int(bay),
            "present": r["present"],
            "barcode": r["barcode"],
            "occupied": r["occupied"],
        }

    # ------------------------------------------------------------------ operator actions
    async def emergency_stop(self) -> None:
        await self.arm.emergency_stop()
        self.fault = "emergency stop"
        self._log("emergency stop")

    async def clear_fault(self) -> None:
        """Operator action: the arm is clear, the gripper is empty and the workcell is safe."""
        await self.arm.clear_error()
        await self.cell.enable()
        await self.cell.go("home")
        self.fault = None
        self._log("fault cleared")


# Read back from the declarations above: the operations, and the hardware each one occupies (None: a lookup that
# needs nothing exclusive), which gives the controller its locks.
DECLARED = operations(Controller)
OPERATIONS = tuple(DECLARED)
RESOURCE = {name: op.uses for name, op in DECLARED.items()}
