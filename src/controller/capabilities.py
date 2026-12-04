"""What the controller can do, declared where it is implemented, and read back by reflection.

What a controller can do is stated where it is implemented, in four places:

  @device_type("heater", role="instrument")        library/kinds.py: a kind of device and its commands, what the
  class Heater(Hardware):                          controller may ask of any heater, whoever made it
      @command
      async def heat(self, celsius) -> float: ...

  @hardware(protocol=TaggedConn, ports=("line",))  library/hardware: a module that implements the kind, every
  class HeaterClient(Heater):                      command overridden in the protocol it speaks (nothing about
      async def heat(self, celsius): ...           any cell)

  @operation(uses="heater", description="...",     controller.py: something a client may ask for, what it needs
             params=[Param("celsius", "number", unit="C", limits="celsius")],    (limits: from the instance)
             results=[Result("celsius", "number", unit="C")], example={"target": 40.0, "celsius": 40.0})
  async def _op_heat(self, celsius): ...

  Cell(deck=..., devices=[Instance("heater", HeaterClient, station="heater", ports={"line": "heater"},
                                    settings={"celsius": (25, 100)}), ...])
                                                   cells/<cell>: this cell's deck and devices, how to reach them

`reflect(cell)` reads them back (Python's introspection: the decorators only attach a description to the class
or the function) and builds one machine-readable model of the cell: the deck, the devices and the operations with
their parameters, results and an example result. Everything else is derived from that model: which hardware an
operation occupies (the controller's locks), the checks on a request's arguments, the description the planning
agent reads over MCP, and, for Orca, the devices and drivers. Adding an operation means writing the method with its
decorator; nothing else has to know.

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


def device_type(kind: str, *, role: str):
    """Class decorator for a kind of device (`library/kinds.py`): what the controller can ask of any device of
    this kind, whoever made it. Its methods marked `@command` are what every hardware module of the kind
    implements."""
    if role not in ("arm", "instrument"):
        raise ValueError(f"device type {kind}: role must be 'arm' or 'instrument'")

    def mark(cls):
        cls.__device_type__ = DeviceType(kind, role)
        return cls

    return mark


def command(fn):
    """Marks a method of a device kind as a command: every hardware module of the kind overrides it in its own
    protocol (`@hardware` refuses a module that does not)."""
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


@dataclass(frozen=True)
class Wiring:
    """How a hardware module is reached: its protocol (a connection class of `library/protocols.py`), one
    connection per port, and how long a reply may take."""

    protocol: type
    ports: tuple
    timeout_s: float


def hardware(*, protocol: type, ports: tuple = ("line",), timeout_s: float = 30.0):
    """Class decorator for a hardware module of the library (`library/hardware/`): a class that implements a
    kind of device, every one of its commands, in the protocol this module speaks."""

    def mark(cls):
        kind = getattr(cls, "__device_type__", None)
        if kind is None:
            raise TypeError(
                f"{cls.__name__} implements no kind of device (@device_type)"
            )
        missing = [
            n for n in commands(cls) if getattr(getattr(cls, n), "__command__", False)
        ]
        if missing:
            raise TypeError(
                f"{cls.__name__} does not implement {', '.join(missing)} of the {kind.kind} kind"
            )
        cls.__hardware__ = Wiring(protocol, tuple(ports), timeout_s)
        return cls

    return mark


@dataclass(frozen=True)
class Instance:
    """One device of a cell: a hardware module of the library, its name in this cell, where it stands, how to
    reach it, and its own settings (limits its operations take, e.g. {"celsius": (25, 100)})."""

    name: str
    type: type  # a hardware module of the library, marked with @hardware
    description: str
    station: str | None = (
        None  # the deck station an instrument stands at; the arm has none
    )
    ports: dict = field(
        default_factory=dict
    )  # the module's port -> the cell's port name
    settings: dict = field(default_factory=dict)

    @property
    def kind(self) -> DeviceType:
        declared = getattr(self.type, "__device_type__", None)
        if declared is None:
            raise TypeError(f"{self.type.__name__} has no @device_type declaration")
        return declared

    @property
    def wiring(self) -> Wiring:
        declared = getattr(self.type, "__hardware__", None)
        if declared is None:
            raise TypeError(f"{self.type.__name__} has no @hardware declaration")
        return declared

    def connect_to(self, host: str, ports: dict, trace=None):
        """The module for this device at `host`, with the cell's `ports` (port name -> number)."""
        numbers = {port: ports[self.ports[port]] for port in self.wiring.ports}
        return self.type(host, numbers, name=self.name, trace=trace)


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
        None  # port name of the simulator's admin channel; None on real hardware
    )
    demo_racks: dict = field(
        default_factory=dict
    )  # bay -> wells (None: full), the demo deck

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
    """Method decorator for a controller operation `_op_<name>`: declares what it does and what it needs."""

    def mark(fn):
        name = fn.__name__.removeprefix("_op_")
        declared = [p.name for p in params]
        taken = [n for n in inspect.signature(fn).parameters if n != "self"]
        if declared != taken:
            raise ValueError(
                f"operation {name}: params {declared} do not match the method's {taken}"
            )
        fn.__operation__ = Operation(
            name, uses, description, tuple(params), tuple(results), dict(example or {})
        )
        return fn

    return mark


# ------------------------------------------------------------------------------------------- reflection
def operations(cls) -> dict:
    """{name: Operation} for every `_op_` method of `cls`; an undeclared one is an error, not a silent gap."""
    found = {}
    for attr, fn in inspect.getmembers(cls, inspect.isfunction):
        if not attr.startswith("_op_"):
            continue
        op = getattr(fn, "__operation__", None)
        if op is None:
            raise TypeError(f"{cls.__name__}.{attr} has no @operation declaration")
        found[op.name] = op
    return found


def devices(cell: Cell) -> dict:
    """{name: Device} for the devices `cell` declares, each checked against its type and the deck."""
    found = {}
    for inst in cell.devices:
        role = inst.kind.role
        if set(inst.ports) != set(inst.wiring.ports):
            raise ValueError(
                f"device {inst.name}: {inst.type.__name__} has the ports {', '.join(inst.wiring.ports)}"
            )
        if (role == "instrument") != (inst.station is not None):
            raise ValueError(
                f"device {inst.name}: an instrument has a station, the arm has none"
            )
        if inst.station is not None and inst.station not in cell.deck.stations:
            raise ValueError(
                f"device {inst.name} stands at {inst.station!r}, which the deck does not have"
            )
        found[inst.name] = Device(inst.name, role, inst.description, inst.station)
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
        """{bay: RackType} for the rack standing in each bay, as the controller's labware definition."""
        from .labware import RackType

        types = {
            name: RackType(name, **geometry)
            for name, geometry in self.deck["rack_types"].items()
        }
        return {b["bay"]: types[b["rack"]] for b in self.deck["bays"]}

    def results_of(self, op: str) -> dict:
        """{name: Result} that operation `op` declares."""
        return {r.name: r for r in self.operations[op].results}

    def offered_by(self, device: str) -> dict:
        """{name: Operation} of the operations that occupy `device`."""
        return {n: o for n, o in self.operations.items() if o.uses == device}


def deck_model(deck) -> dict:
    """The deck as data: the bays (fixed places, each naming the rack that stands there now), the rack types,
    the stations, heights and home."""
    racks = {b.rack.name: b.rack for b in deck.bays.values()}
    return {
        "name": deck.name,
        "heights": {
            "safe_z": deck.safe_z,
            "grip_z": deck.grip_z,
            "dock_z": deck.dock_z,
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
            }
            for name, xy in deck.stations.items()
        },
    }


def reflect(cell: Cell) -> Capabilities:
    """Read the declarations of the controller's operations and of `cell` (its deck and devices), check that they
    fit together, and return the model. Works on the declarations: no hardware is needed to ask what the cell can
    do."""
    from .controller import Controller

    devs = devices(cell)
    ops = {}
    for name, op in operations(Controller).items():
        if op.uses is not None and op.uses not in devs:
            raise ValueError(
                f"operation {op.name} uses {op.uses!r}, which the cell {cell.name} does not declare"
            )
        ops[name] = resolved(op, cell)
    return Capabilities(deck_model(cell.deck), devs, ops)
