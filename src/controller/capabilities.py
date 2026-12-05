"""What the controller can do, declared where it is implemented, and read back by reflection.

What a controller can do is stated where it is implemented, in four places:

  @device_type("heater", role="instrument")       kinds.py: a kind of device, its @command methods what
  class Heater(Hardware): ...                      any device of the kind can be asked

  class WorkcellHeater: ...                       a driver (src/plr_simulator_drivers, or one of PyLabRobot's):
                                                   a plain class with the kind's commands; it knows no controller

  @operation(uses="heater", description="...",     cells/<cell>/operations.py: something a client may ask this
             params=[Param("celsius", "number", unit="C", limits="celsius")],    cell for, what it needs
             results=[Result("celsius", "number", unit="C")], example={"target": 40.0, "celsius": 40.0})
  async def heat(workcell, celsius): ...                                         (limits: from the instance)

  Cell(deck=..., devices=[Instance("heater", Heater, WorkcellHeater, station="heater",
                                    ports={"port": "heater"}, settings={"celsius": (25, 100)}), ...],
       errors=((SimulatorDeviceError, DeviceError), ...))
                                                   cells/<cell>: this cell's deck and devices, how to reach them

`reflect(cell)` reads them back (Python's introspection: the decorators only attach a description to the class
or the function) and builds one machine-readable model of the cell: the deck, the devices and the operations with
their parameters, results and an example result. Everything else is derived from that model: which hardware an
operation occupies (the controller's locks), the checks on a request's arguments, the description the planning
agent reads over MCP, and, for Orca, the devices and drivers. Adding an operation means writing the function with
its decorator in the cell's `operations.py`; nothing else has to know.

Stdlib only.
"""

from __future__ import annotations

import inspect
from dataclasses import asdict, dataclass, field

from .errors import InvalidRequest

TYPES = (
    "number",
    "integer",
    "text",
    "place",
)  # place: "3 A1", "scanner", {"bay": 3, "well": "A1"}


@dataclass(frozen=True)
class Param:
    name: str
    type: str
    minimum: float | None = None
    maximum: float | None = None
    unit: str = ""
    description: str = ""
    limits: str | None = (
        None  # the setting of the device instance that gives minimum and maximum
    )

    def __post_init__(self):
        if self.type not in TYPES:
            raise ValueError(
                f"param {self.name}: type {self.type!r} is not one of {TYPES}"
            )

    def check(self, op: str, value):
        """The value converted to its type, or InvalidRequest."""
        if self.type in ("number", "integer"):
            try:
                if isinstance(value, bool):
                    raise ValueError
                value = float(value) if self.type == "number" else int(value)
            except (TypeError, ValueError):
                raise InvalidRequest(
                    f"{op}: {self.name} must be a {self.type}, not {value!r}"
                )
            if self.minimum is not None and value < self.minimum:
                raise InvalidRequest(
                    f"{op}: {self.name} {value:g} is below {self.minimum:g} {self.unit}".rstrip()
                )
            if self.maximum is not None and value > self.maximum:
                raise InvalidRequest(
                    f"{op}: {self.name} {value:g} is above {self.maximum:g} {self.unit}".rstrip()
                )
        elif self.type == "text" and not isinstance(value, str):
            raise InvalidRequest(f"{op}: {self.name} must be text, not {value!r}")
        return value

    def describe(self) -> str:
        """'celsius: number, 25-100 C' for a person or a model."""
        span = ""
        if self.minimum is not None or self.maximum is not None:
            span = (
                f", {self.minimum:g}-{self.maximum:g}"
                if None not in (self.minimum, self.maximum)
                else (
                    f", >= {self.minimum:g}"
                    if self.minimum is not None
                    else f", <= {self.maximum:g}"
                )
            )
        return f"{self.name}: {self.type}{span}{' ' + self.unit if self.unit else ''}"


@dataclass(frozen=True)
class Result:
    name: str
    type: str
    unit: str = ""
    description: str = ""


@dataclass(frozen=True)
class Device:
    name: str
    role: str  # "arm" (moves vials) or "instrument" (works on the vial in front of it)
    description: str
    station: str | None = None  # the deck station an instrument stands at
    kind: str = ""  # its kind of device, e.g. "balance"
    implementation: str = ""  # the driver: the class that speaks the device's protocol
    ports: dict = field(
        default_factory=dict
    )  # the driver's port argument -> the cell's port name
    settings: dict = field(default_factory=dict)  # the instance's own settings (ranges)


@dataclass(frozen=True)
class Operation:
    name: str
    uses: (
        str | None
    )  # the device it occupies while it runs; None: occupies nothing (a lookup)
    description: str
    params: tuple = ()
    results: tuple = ()
    example: dict = field(
        default_factory=dict
    )  # a plausible result, e.g. for a simulated run

    def check(self, args: dict) -> dict:
        """The arguments of a request, each converted and checked; InvalidRequest for anything else."""
        known = {p.name: p for p in self.params}
        extra = sorted(set(args) - set(known))
        if extra:
            raise InvalidRequest(
                f"{self.name}: unexpected {', '.join(extra)} (takes {', '.join(known) or 'nothing'})"
            )
        missing = [name for name in known if name not in args]
        if missing:
            raise InvalidRequest(f"{self.name}: missing {', '.join(missing)}")
        return {
            name: known[name].check(self.name, value) for name, value in args.items()
        }


@dataclass(frozen=True)
class DeviceType:
    kind: str  # "heater", "scara_arm" ...
    role: str  # "arm" (moves vials) or "instrument" (works on the vial in front of it)
    cls: type = field(default=None, compare=False)  # the class that is the kind


KINDS: dict = {}  # class -> DeviceType: what @device_type has declared


def device_type(kind: str, *, role: str):
    """Declares a class as a kind of device (`kinds.py`): what the controller can ask of any device of
    this kind, whoever made it. Its methods marked `@command` are what every driver of the kind implements."""
    if role not in ("arm", "instrument"):
        raise ValueError(f"device type {kind}: role must be 'arm' or 'instrument'")

    def mark(cls):
        KINDS[cls] = DeviceType(kind, role, cls)
        return cls

    return mark


def kind_of(cls: type) -> DeviceType | None:
    """The kind `cls` is or implements (the nearest declared class along its bases), or None."""
    for base in getattr(cls, "__mro__", ()):
        if base in KINDS:
            return KINDS[base]
    return None


def command(fn):
    """Marks a method of a device kind as a command: every driver declared for the kind must have it (`devices()`
    refuses a cell whose driver does not)."""
    fn.__command__ = True
    return fn


def commands(cls) -> list:
    """The commands of the kind `cls` is or implements, in declaration order."""
    names = []
    for base in reversed(cls.__mro__):
        for name, value in vars(base).items():
            if getattr(value, "__command__", False) and name not in names:
                names.append(name)
    return names


def missing_commands(driver: type, kind: type) -> list:
    """The commands of `kind` that `driver` does not have. A driver need not subclass the kind: one of
    PyLabRobot's own drivers qualifies by having the methods."""
    out = []
    for name in commands(kind):
        method = getattr(driver, name, None)
        if not callable(method) or getattr(method, "__command__", False):
            out.append(name)  # absent, or the kind's own declaration
    return out


@dataclass(frozen=True)
class Instance:
    """One device of a cell: its name in this cell, its kind (what the cell's operations may ask of it), the driver
    that speaks its protocol, where it stands, how to reach it, and its own settings (limits its operations take,
    e.g. {"celsius": (25, 100)}). The driver is any plain class with the kind's commands and async `setup` / `stop`:
    one of `src/plr_simulator_drivers`, or one of PyLabRobot's own."""

    name: str
    kind: type  # a kind of device (kinds.py, @device_type)
    driver: type  # the class that drives it
    description: str
    station: str | None = (
        None  # the deck station an instrument stands at; the arm has none
    )
    ports: dict = field(
        default_factory=dict
    )  # the driver's port argument -> the cell's port name, e.g. {"port": "heater"}
    settings: dict = field(default_factory=dict)

    @property
    def device_type(self) -> DeviceType:
        declared = KINDS.get(self.kind)
        if declared is None:
            what = getattr(self.kind, "__name__", repr(self.kind))
            raise TypeError(
                f"device {self.name}: {what} has no @device_type declaration"
            )
        return declared

    @property
    def implementation(self) -> str:
        """The driver, e.g. 'plr_simulator_drivers.heater.WorkcellHeater'."""
        return f"{self.driver.__module__}.{self.driver.__qualname__}"

    def connect_to(self, host: str, ports: dict, trace=None):
        """The device's driver for `host`, with the cell's `ports` (port name -> number). Not connected yet:
        `setup()` does that. `host`, the device's `name` and the shell's `trace` are given to a driver that takes
        them."""
        takes = inspect.signature(self.driver).parameters
        args = {arg: ports[cell_port] for arg, cell_port in self.ports.items()}
        if "host" in takes:
            args["host"] = host
        if "name" in takes:
            args["name"] = self.name
        if "trace" in takes and trace is not None:
            args["trace"] = trace
        return self.driver(**args)


@dataclass(frozen=True)
class Cell:
    """A workcell the controller can run: a simulator or real hardware, declared in its own folder under
    `cells/`."""

    name: str
    description: str
    deck: object  # deck.Deck
    devices: tuple  # Instance ...
    ports: dict  # port name -> number (the defaults; a run may give others, e.g. tests on free ports)
    admin: str | None = (
        None  # port name of the simulator's admin channel (the device shell's back door); None on real hardware
    )
    admin_driver: type | None = None  # the admin channel's driver, given (host, port)
    errors: tuple = ()  # (driver exception, controller error) pairs: what a driver's errors mean to the controller
    operations: tuple = ()  # its operation functions (`cells/<cell>/operations.py`, each with @operation)

    def operation(self, name: str):
        """The function that runs operation `name`."""
        for fn in self.operations:
            if fn.__operation__.name == name:
                return fn
        raise KeyError(f"the cell {self.name} has no operation {name!r}")

    @property
    def arm(self) -> Instance:
        """The device with the arm's role, whatever the cell calls it (reflection checks there is exactly one)."""
        return next(i for i in self.devices if i.device_type.role == "arm")

    def instance(self, name: str) -> Instance:
        for inst in self.devices:
            if inst.name == name:
                return inst
        raise KeyError(f"the cell {self.name} has no device {name!r}")


def operation(
    *,
    uses: str | None,
    description: str,
    params=(),
    results=(),
    example: dict | None = None,
):
    """Decorator for an operation of a cell (`cells/<cell>/operations.py`): an async function that takes the cell's
    `Workcell` and the request's arguments, declared with what it does and what it needs. Its name is the
    operation's."""

    def mark(fn):
        name = fn.__name__
        declared = [p.name for p in params]
        taken = list(inspect.signature(fn).parameters)[1:]  # after the workcell
        if declared != taken:
            raise ValueError(
                f"operation {name}: params {declared} do not match the function's {taken}"
            )
        fn.__operation__ = Operation(
            name, uses, description, tuple(params), tuple(results), dict(example or {})
        )
        return fn

    return mark


# ------------------------------------------------------------------------------------------- reflection
def operations_in(module) -> tuple:
    """The operation functions a cell's `operations.py` defines, in order. Every public async function there is an
    operation, so one without `@operation` is an error, not a silent gap."""
    found = []
    for name, fn in vars(module).items():
        if name.startswith("_") or not inspect.iscoroutinefunction(fn):
            continue
        if getattr(fn, "__module__", None) != module.__name__:
            continue  # imported, not defined here
        if getattr(fn, "__operation__", None) is None:
            raise TypeError(f"{module.__name__}.{name} has no @operation declaration")
        found.append(fn)
    return tuple(found)


def operations(cell: Cell) -> dict:
    """{name: Operation} for the operations `cell` declares."""
    found = {}
    for fn in cell.operations:
        op = fn.__operation__
        if op.name in found:
            raise ValueError(f"the cell {cell.name} declares {op.name!r} twice")
        found[op.name] = op
    return found


def devices(cell: Cell) -> dict:
    """{name: Device} for the devices `cell` declares, each checked against its type and the deck."""
    found = {}
    for inst in cell.devices:
        role = inst.device_type.role
        missing = missing_commands(inst.driver, inst.kind)
        if missing:
            raise ValueError(
                f"device {inst.name}: {inst.driver.__name__} does not implement {', '.join(missing)} "
                f"of the {inst.device_type.kind} kind"
            )
        lifecycle = [
            n for n in ("setup", "stop") if not callable(getattr(inst.driver, n, None))
        ]
        if lifecycle:
            raise ValueError(
                f"device {inst.name}: {inst.driver.__name__} has no {', '.join(lifecycle)}"
            )
        takes = inspect.signature(inst.driver).parameters
        unknown = [arg for arg in inst.ports if arg not in takes]
        if unknown:
            raise ValueError(
                f"device {inst.name}: {inst.driver.__name__} takes no {', '.join(unknown)} "
                f"(it takes {', '.join(takes)})"
            )
        unknown_ports = [p for p in inst.ports.values() if p not in cell.ports]
        if unknown_ports:
            raise ValueError(
                f"device {inst.name}: the cell has no port {', '.join(unknown_ports)}"
            )
        if (role == "instrument") != (inst.station is not None):
            raise ValueError(
                f"device {inst.name}: an instrument has a station, the arm has none"
            )
        if inst.station is not None and inst.station not in cell.deck.stations:
            raise ValueError(
                f"device {inst.name} stands at {inst.station!r}, which the deck does not have"
            )
        found[inst.name] = Device(
            inst.name,
            role,
            inst.description,
            inst.station,
            inst.device_type.kind,
            inst.implementation,
            dict(inst.ports),
            {  # as JSON gives them back: ranges as lists
                k: list(v) if isinstance(v, tuple) else v
                for k, v in inst.settings.items()
            },
        )
    return found


def resolved(op: Operation, cell: Cell) -> Operation:
    """`op` with the limits its parameters take from the device instance that runs it."""
    if not any(p.limits for p in op.params):
        return op
    settings = cell.instance(op.uses).settings
    params = []
    for p in op.params:
        if p.limits:
            if p.limits not in settings:
                raise ValueError(
                    f"operation {op.name}: device {op.uses} declares no {p.limits!r} setting"
                )
            low, high = settings[p.limits]
            p = Param(p.name, p.type, low, high, p.unit, p.description, p.limits)
        params.append(p)
    return Operation(
        op.name, op.uses, op.description, tuple(params), op.results, op.example
    )


def _lists(pairs) -> dict:
    """asdict's dict factory: tuples become lists, as they would through JSON."""
    return {k: list(v) if isinstance(v, tuple) else v for k, v in pairs}


@dataclass
class Capabilities:
    """The machine-readable model of the cell: what `reflect` returns."""

    deck: dict
    devices: dict  # name -> Device
    operations: dict  # name -> Operation

    def as_dict(self) -> dict:
        """Plain JSON data: what the controller publishes."""
        return {
            "deck": self.deck,
            "devices": [asdict(d) for d in self.devices.values()],
            "operations": [
                asdict(o, dict_factory=_lists) for o in self.operations.values()
            ],
        }

    def resource(self, op: str) -> str | None:
        return self.operations[op].uses

    @classmethod
    def from_dict(cls, data: dict) -> "Capabilities":
        """The model back from what the controller published (`as_dict`), e.g. in a client of the controller
        that builds its drivers from it. The same classes, so a request is checked with the same code."""
        ops = {}
        for o in data["operations"]:
            ops[o["name"]] = Operation(
                o["name"],
                o["uses"],
                o["description"],
                tuple(Param(**p) for p in o["params"]),
                tuple(Result(**r) for r in o["results"]),
                dict(o["example"]),
            )
        devs = {d["name"]: Device(**d) for d in data["devices"]}
        return cls(data["deck"], devs, ops)

    def racks(self) -> dict:
        """{bay: RackType} for the rack each bay is declared with (what stands there is the plan's: the person says)."""
        types = self.rack_types()
        return {b["bay"]: types[b["rack"]] for b in self.deck["bays"]}

    def rack_types(self) -> dict:
        """{name: RackType} for every rack type the cell knows, as the controller's labware definition."""
        from .labware import RackType

        return {
            name: RackType.from_dict(name, data)
            for name, data in self.deck["rack_types"].items()
        }

    def results_of(self, op: str) -> dict:
        """{name: Result} that operation `op` declares."""
        return {r.name: r for r in self.operations[op].results}

    def offered_by(self, device: str) -> dict:
        """{name: Operation} of the operations that occupy `device`."""
        return {n: o for n, o in self.operations.items() if o.uses == device}


def deck_model(deck) -> dict:
    """The deck as data: the bays (fixed places, each naming the rack it is declared with; what stands there is the
    person's to say, in a plan), every known rack type, the stations with the widest vial each takes, heights and
    home."""
    from .labware import RACK_TYPES

    racks = {**RACK_TYPES, **{b.rack.name: b.rack for b in deck.bays.values()}}
    return {
        "name": deck.name,
        "heights": {
            "safe_z": deck.safe_z,
            "grip_z": deck.grip_z,
            "dock_z": deck.dock_z,
            "grip_depth": deck.grip_depth,
            "clearance_margin": deck.clearance_margin,
            "max_z": deck.max_z,
        },
        "home": list(deck.home),
        "bays": [
            {
                "bay": n,
                "centre": list(b.centre),
                "col_dir": list(b.col_dir),
                "row_dir": list(b.row_dir),
                "rack": b.rack.name,
            }
            for n, b in sorted(deck.bays.items())
        ],
        "rack_types": {name: r.as_dict() for name, r in sorted(racks.items())},
        "stations": {
            name: {
                "xy": list(xy),
                "use": "dock" if name in deck.docking else "set_down",
                "max_vial_diameter": deck.station_limits[name],
            }
            for name, xy in deck.stations.items()
        },
    }


def reflect(cell: Cell) -> Capabilities:
    """Read the declarations of the controller's operations and of `cell` (its deck and devices), check that they
    fit together, and return the model. Works on the declarations: no hardware is needed to ask what the cell can
    do."""
    devs = devices(cell)
    arms = [d.name for d in devs.values() if d.role == "arm"]
    if len(arms) != 1:
        raise ValueError(
            f"the cell {cell.name} declares {len(arms)} arms ({', '.join(arms) or 'none'}); it needs exactly one"
        )
    ops = {}
    for name, op in operations(cell).items():
        if op.uses is not None and op.uses not in devs:
            raise ValueError(
                f"operation {op.name} uses {op.uses!r}, which the cell {cell.name} does not declare"
            )
        ops[name] = resolved(op, cell)
    return Capabilities(deck_model(cell.deck), devs, ops)
