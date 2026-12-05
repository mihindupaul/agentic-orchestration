"""The workcell as Orca sees it, built from what the controller declares: an arm that moves vials, and one Orca
device per declared instrument.

    CellArm      Orca transporter: moves one vial between positions. Reserved only while it moves.
    Instrument   Orca device, one per instrument the controller declares (scanner, balance, heater ...): offers
                 that instrument's declared operations and nothing else.
    rack wells   Orca positions (plate pads), one per well a plan uses: "bay3_C1" ...

The driver layer (`DriverLayer`) is built once, when the connection to the controller is made, from the
controller's declaration alone (`capabilities`: its devices, their operations with parameters and limits, the
stations and the bays). No plan and no model has a part in it, so the same declaration always gives the same
layer, and a plan can only use what it offers. The compiler adds the rack wells a plan uses (labware, from the
bays the layer knows) and the workflow; it never creates or changes a device or a driver.

Vials are the labware. Each vial has its own Orca thread, and Orca's scheduler moves vials with the arm between
rack wells and instruments. Because every instrument is its own device, a vial heating in the heater keeps only
the heater busy: the arm and the other instruments carry on with other vials.

Every driver call goes through the Orca-free `CellCore` to the workcell controller. Each device has its own
controller connection, and the controller locks per piece of hardware.
"""

from __future__ import annotations

import abc
import inspect
from dataclasses import dataclass

from cheshire_drivers.command_timings import command_timing
from cheshire_drivers.driver_errors import (
    DriverError,
    DriverOutcomeUnknownError,
    DriverRefusedError,
    DriverRejectedError,
)
from cheshire_drivers.interfaces import BaseDriver, ITransporterDriver
from cheshire_drivers.sims import BaseSimDriver, SimDriver, SimTransporterDriver
from cheshire_drivers.teachpoints import AccessConfig, CartesianCoordinates, Teachpoint
from orca.resource_models.devices import Device
from orca.resource_models.plate_pad import PlatePad
from orca.resource_models.transporter import Transporter
from orca.driver_management.device_factory_context import use_device_factory

from controller.capabilities import Capabilities, Operation
from controller.errors import InvalidRequest

from .core import (
    CoreFailed,
    CoreRefused,
    CoreRejected,
    CoreUnknown,
    ControllerConfig,
    CellCore,
)

ARM_OPERATIONS = (
    "pick",
    "place",
    "home",
)  # what Orca's transporter interface needs from the arm


def well_position(bay: int, well: str) -> str:
    return f"bay{bay}_{well.upper()}"


# ------------------------------------------------------------------------------------------- drivers
async def _guard(coro):
    """Run a core call and turn its outcome into the driver error Orca acts on:

    CoreRefused  -> DriverRefusedError         nothing happened, busy or faulted: ask again later
    CoreRejected -> DriverRejectedError        can never work as asked: do not ask again
    CoreFailed   -> DriverError (FAILED)       something went wrong in the cell: someone has to look
    CoreUnknown  -> DriverOutcomeUnknownError  the answer was lost: check before retrying
    """
    try:
        return await coro
    except CoreRefused as exc:
        raise DriverRefusedError(str(exc)) from exc
    except CoreRejected as exc:
        raise DriverRejectedError(str(exc)) from exc
    except CoreUnknown as exc:
        raise DriverOutcomeUnknownError(str(exc)) from exc
    except CoreFailed as exc:
        raise DriverError(str(exc)) from exc


class CellArmDriver(ITransporterDriver):
    """Live arm: an Orca pick or place at a taught position becomes a controller pick or place."""

    def __init__(
        self,
        config: ControllerConfig | None = None,
        name: str = "arm",
        stations: dict | None = None,
    ):
        self.core, self._name, self._ready = CellCore(config), name, False
        self.stations = dict(
            stations or {}
        )  # Orca device name -> the controller's station

    @property
    def name(self) -> str:
        return self._name

    @property
    def is_initialized(self) -> bool:
        return self._ready

    async def initialize(self, request=None) -> None:
        await _guard(self.core.connect())
        self._ready = True

    async def connect(self) -> None:
        await _guard(self.core.connect())

    async def disconnect(self) -> None:
        self._ready = False
        await self.core.close()

    async def _shutdown(self) -> None:
        await self.disconnect()

    def address(self, position_id: str) -> str:
        """Orca position -> controller address: 'bay3_C1' -> '3 C1', 'scanner' -> the scanner's station."""
        name = position_id.split("/", 1)[0]
        if name in self.stations:
            return self.stations[name]
        if name.startswith("bay") and "_" in name:
            bay, well = name[3:].split("_", 1)
            return f"{int(bay)} {well}"
        raise DriverRejectedError(f"the arm has no taught position {position_id!r}")

    @command_timing(typical=5.0, max=60.0)
    async def pick_at_coords(self, request) -> None:
        r = await _guard(
            self.core.execute(
                "pick", {"where": self.address(request.teachpoint.position_id)}
            )
        )
        if not r.get("picked", True):
            raise DriverError(f"no vial at {request.teachpoint.position_id}")

    @command_timing(typical=5.0, max=60.0)
    async def place_at_coords(self, request) -> None:
        await _guard(
            self.core.execute(
                "place", {"where": self.address(request.teachpoint.position_id)}
            )
        )

    # Orca keeps a simulated arm's picture of the deck in step with these. On the cell the deck is what it
    # is (the controller and the simulator know where each vial stands), so there is nothing to do.
    async def ensure_seeded(self, request=None) -> None:
        return None

    async def unseed_position(self, request=None) -> None:
        return None

    async def reset_world(self, request=None) -> None:
        return None

    async def home(self, request=None) -> None:
        await _guard(self.core.execute("home"))

    async def move_to_safe(self, request=None) -> None:
        await self.home()


class InstrumentDriver(BaseDriver):
    """Live driver for one declared instrument: it offers that instrument's declared operations, checks a
    request against the declaration (the controller's own checks, `Operation.check`), then asks the controller."""

    def __init__(
        self, name: str, operations: dict, config: ControllerConfig | None = None
    ):
        self.name, self.operations = name, dict(operations)  # name -> Operation
        self.core, self._ready = CellCore(config), False

    @property
    def is_initialized(self) -> bool:
        return self._ready

    async def initialize(self) -> None:
        await _guard(self.core.connect())
        self._ready = True

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def disconnect(self) -> None:
        self._ready = False
        await self.core.close()

    async def _shutdown(self) -> None:
        await self.disconnect()

    def checked(self, op: str, params: dict | None) -> dict:
        if op not in self.operations:
            raise DriverRejectedError(
                f"the {self.name} does not offer {op!r} (it offers {', '.join(self.operations)})"
            )
        try:
            return self.operations[op].check(dict(params or {}))
        except InvalidRequest as exc:
            raise DriverRejectedError(str(exc)) from exc

    async def run(self, op: str, params: dict | None = None) -> dict:
        args = self.checked(op, params)
        return await _guard(self.core.execute(op, args))


def _refuse_unsupported(cls) -> None:
    """ITransporterDriver has many arm controls this cell does not offer (single-axis moves, free mode,
    raw coordinates). Give each a body that refuses, so the class can be instantiated."""
    for name in sorted(cls.__abstractmethods__):
        base = getattr(ITransporterDriver, name, None)

        def make(n, is_async):
            if is_async:

                async def refuse(self, *a, **k):
                    raise DriverRejectedError(f"{n} is not supported by this arm")
            else:

                def refuse(self, *a, **k):
                    raise DriverRejectedError(f"{n} is not supported by this arm")

            refuse.__name__ = n
            return refuse

        setattr(cls, name, make(name, inspect.iscoroutinefunction(base)))
    abc.update_abstractmethods(cls)


_refuse_unsupported(CellArmDriver)


# ------------------------------------------------------------------------------------------- devices
# Orca refuses a driver object handed to a resource in code (a check run would reach the instrument), so the
# resources are built with Orca's own simulators and our drivers are bound to them after the build
# (`embedded.Embedded`, with `DriverLayer.live_drivers()`).
class _PlaceholderArm(SimTransporterDriver, BaseSimDriver):
    """Orca's simulated transporter, marked as a simulator so the build accepts it (only a `BaseSimDriver` is).
    It runs nothing: the layer's arm driver is bound before the runtime starts."""


class _Simulator:
    """Driver provider bound while the arm is built: the placeholder above."""

    def build_driver(self, device_type: str, name: str, *, deck_modeling: bool = False):
        return _PlaceholderArm(name)


class CellArm(Transporter):
    """The Orca transporter for the layer's arm (its teachpoints come from the run's setup store)."""

    def __init__(self, name: str) -> None:
        with use_device_factory(_Simulator()):
            super().__init__(name)


class Instrument(Device[BaseDriver]):
    """An Orca device for one declared instrument; `run(op, params)` asks its driver for a declared operation."""

    KIND = "instrument"  # advisory for Orca (labels, timeouts); the instrument's own name tells them apart

    def __init__(self, name: str):
        super().__init__(name, SimDriver(name))

    async def run(self, op: str, params: dict | None = None) -> dict:
        return await self.driver.run(op, params)


# ------------------------------------------------------------------------------------------- the layer
@dataclass(frozen=True)
class InstrumentSpec:
    name: str
    station: str
    xy: tuple
    operations: tuple  # names, in the order declared


class DriverLayer:
    """The cell's Orca side, built once from the controller's declaration (see the module docstring).

    `DriverLayer(model, config)` from a capability model (as `CellCore.capabilities()` returns it), or
    `await DriverLayer.connect(config)` to read it from the controller. It holds the arm's driver, one driver per
    instrument, the instruments' stations and the bays; `resources()` wraps the same drivers in fresh Orca objects
    for a run (Orca keeps per-run state in them)."""

    def __init__(self, model: dict, config: ControllerConfig | None = None):
        self.config = config or ControllerConfig()
        self.model = Capabilities.from_dict(model)
        arms = [d for d in self.model.devices.values() if d.role == "arm"]
        if len(arms) != 1:
            raise ValueError(
                f"the controller declares {len(arms)} arms; the cell needs exactly one"
            )
        self.arm_name = arms[0].name
        missing = [
            op
            for op in ARM_OPERATIONS
            if self.model.operations.get(op, None) is None
            or self.model.operations[op].uses != self.arm_name
        ]
        if missing:
            raise ValueError(
                f"the arm does not declare {', '.join(missing)}, which Orca's transporter needs"
            )
        stations = self.model.deck["stations"]
        self.instruments = {
            d.name: InstrumentSpec(
                d.name,
                d.station,
                tuple(stations[d.station]["xy"]),
                tuple(self.model.offered_by(d.name)),
            )
            for d in self.model.devices.values()
            if d.role == "instrument"
        }
        self.bays = {b["bay"]: b for b in self.model.deck["bays"]}
        self.heights = dict(self.model.deck["heights"])
        self.arm_driver = CellArmDriver(
            self.config,
            self.arm_name,
            {n: i.station for n, i in self.instruments.items()},
        )
        self.drivers = {
            n: InstrumentDriver(n, self.model.offered_by(n), self.config)
            for n in self.instruments
        }

    @classmethod
    async def connect(cls, config: ControllerConfig | None = None) -> "DriverLayer":
        """Read the declaration from the controller at `config` and build the layer from it."""
        core = CellCore(config)
        try:
            model = await _guard(core.capabilities())
        finally:
            await core.close()
        return cls(model, config)

    def summary(self) -> str:
        """'arm + scanner, balance, heater', for a person."""
        return f"{self.arm_name} + {', '.join(self.instruments)}"

    def instrument_for(self, op: str) -> str:
        """The instrument that offers `op`; ValueError if none does."""
        for name, spec in self.instruments.items():
            if op in spec.operations:
                return name
        raise ValueError(f"no instrument of this cell offers {op!r}")

    def station_teachpoints(self) -> list:
        return [
            teachpoint(name, spec.xy, self.heights)
            for name, spec in self.instruments.items()
        ]

    def resources(self) -> tuple:
        """Fresh Orca objects for one run: ({name: Instrument}, CellArm). Orca keeps per-run state in them; the
        drivers that run them live are `live_drivers()`."""
        return {n: Instrument(n) for n in self.instruments}, CellArm(self.arm_name)

    def live_drivers(self) -> dict:
        """{resource name: the driver that runs it live}: the arm's and each instrument's, all to the controller."""
        return {self.arm_name: self.arm_driver, **self.drivers}


def teachpoint(position: str, xy: tuple, heights: dict) -> Teachpoint:
    """A position the arm reaches from above: the controller lifts to its safe height and lowers to the grip
    height itself."""
    return Teachpoint(
        position,
        CartesianCoordinates(
            x=xy[0], y=xy[1], z=heights["grip_z"], yaw=0.0, pitch=90.0, roll=0.0
        ),
        orientation="landscape",
        access=AccessConfig(
            name="vertical",
            access_type="vertical",
            vertical_clearance=heights["safe_z"] - heights["grip_z"],
            gripper_offset=0.0,
        ),
    )


# ------------------------------------------------------------------------------------------- layout
# Orca needs a catalog labware type with a working factory. None of its tube entries builds in this
# release, so each vial is declared with the deep-well plate type already used elsewhere; the type only
# matters to Orca's catalog, the arm moves whatever stands in the well.
VIAL_TYPE = "Thermo_Nunc_96_well_plate_1300uL_Rb"


def rack_positions(layer: DriverLayer, racks: dict, wells) -> tuple:
    """Plate pads and teachpoints for the (bay, well) pairs a plan uses, with `racks` (labware, {bay: RackType})
    standing in the layer's bays: ({position name: PlatePad}, [Teachpoint]).

    Orca builds a route between every pair of positions an arm can reach, so build time grows with the square of
    the number of positions: only the wells a plan uses."""
    pads, points = {}, []
    for bay, well in sorted(wells):
        if bay not in layer.bays:
            raise ValueError(f"the cell has no bay {bay}")
        name, b = well_position(bay, well), layer.bays[bay]
        pads[name] = PlatePad(name)
        xy = racks[bay].well_xy(b["centre"], b["col_dir"], b["row_dir"], well)
        points.append(teachpoint(name, xy, layer.heights))
    return pads, points
