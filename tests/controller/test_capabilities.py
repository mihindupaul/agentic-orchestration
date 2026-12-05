"""The capability model: declared with decorators, read back by reflection, and used by the controller itself."""

import dataclasses
import inspect

import pytest

from controller import InvalidRequest
from controller.capabilities import (
    Cell,
    Instance,
    Param,
    Result,
    commands,
    device_type,
    operation,
    operations,
    operations_in,
    reflect,
)
from controller.cells import DEFAULT
from controller.cells.simulator01 import operations as simulator01_operations

from test_controller import with_ctl  # the same live stack as the controller tests


def test_every_operation_and_device_is_declared_and_fits_the_deck():
    model = reflect(DEFAULT)
    functions = {
        n
        for n, fn in vars(simulator01_operations).items()
        if inspect.iscoroutinefunction(fn)
        and fn.__module__ == simulator01_operations.__name__
    }
    assert (
        set(model.operations) == functions
    )  # every operation the cell's operations.py defines
    assert {n: d.kind for n, d in model.devices.items()} == {
        "arm": "scara_arm",
        "balance": "balance",
        "scanner": "code_reader",
        "heater": "heater",
    }
    balance = model.devices[
        "balance"
    ]  # published with its driver and how it is reached
    assert balance.implementation == "plr_simulator_drivers.balance.WorkcellBalance"
    assert balance.ports == {"port": "balance"}
    assert {d.station for d in model.devices.values() if d.role == "instrument"} == {
        "scanner",
        "balance",
        "heater",
    }
    heat = model.operations["heat"]
    assert heat.uses == "heater" and (
        heat.params[0].minimum,
        heat.params[0].maximum,
    ) == (25, 100)
    for (
        op
    ) in model.operations.values():  # each example answers with the results it declares
        assert set(op.example) == {r.name for r in op.results}, op.name
    assert (
        DEFAULT.operation("heat") is simulator01_operations.heat
    )  # what the controller runs
    # the hardware the operations occupy: the controller's locks, one per device
    assert {op.uses for op in model.operations.values()} - {None} == set(model.devices)


def test_the_model_is_data_for_code():
    data = reflect(DEFAULT).as_dict()
    assert {b["bay"] for b in data["deck"]["bays"]} == set(range(1, 9))
    assert data["deck"]["stations"]["heater"]["xy"] == [-340.0, 330.0]
    heat = next(o for o in data["operations"] if o["name"] == "heat")
    assert heat["params"][0] == {
        "name": "celsius",
        "type": "number",
        "minimum": 25,
        "maximum": 100,
        "unit": "C",
        "description": "",
        "limits": "celsius",  # taken from the heater instance of the cell
    }


def test_an_undeclared_operation_is_an_error_not_a_gap():
    import types

    sloppy = types.ModuleType("sloppy_operations")
    exec("async def shake(workcell):\n    return {}", sloppy.__dict__)
    sloppy.shake.__module__ = "sloppy_operations"
    with pytest.raises(TypeError, match="sloppy_operations.shake has no @operation"):
        operations_in(sloppy)
    twice = dataclasses.replace(DEFAULT, operations=DEFAULT.operations * 2)
    with pytest.raises(ValueError, match="declares 'home' twice"):
        operations(twice)


def test_a_declaration_must_match_the_method():
    with pytest.raises(ValueError, match="do not match"):

        @operation(uses="heater", description="x", params=[Param("kelvin", "number")])
        async def heat(workcell, celsius): ...

    with pytest.raises(ValueError, match="role must be"):
        device_type("shaker", role="mixer")


def with_device(name: str, **changes) -> Cell:
    """The default cell with device `name` declared differently."""
    changed = dataclasses.replace(DEFAULT.instance(name), **changes)
    devices = tuple(changed if d.name == name else d for d in DEFAULT.devices)
    return dataclasses.replace(DEFAULT, devices=devices)


def test_a_cell_declares_its_devices_and_their_settings():
    """What a cell declares is checked when it is reflected: stations on the deck, a kind for every device, and
    the settings its operations take their limits from."""
    from controller.kinds import Heater
    from plr_simulator_drivers import WorkcellHeater

    hotter = reflect(with_device("heater", settings={"celsius": (25, 150)}))
    assert (
        hotter.operations["heat"].params[0].maximum == 150
    )  # this cell's heater, not the operation
    with pytest.raises(ValueError, match="declares no 'celsius' setting"):
        reflect(with_device("heater", settings={}))
    with pytest.raises(ValueError, match="stands at 'fridge'"):
        reflect(with_device("heater", station="fridge"))
    with pytest.raises(ValueError, match="an instrument has a station"):
        reflect(with_device("heater", station=None))
    with pytest.raises(TypeError, match="no @device_type"):
        reflect(with_device("heater", kind=object))
    heater = DEFAULT.instance("heater")
    assert heater.kind is Heater and heater.driver is WorkcellHeater
    assert DEFAULT.admin == "admin"
    assert isinstance(DEFAULT.instance("arm"), Instance)


def test_a_driver_is_any_plain_class_with_the_commands_of_its_kind():
    """A driver need not subclass the kind or know the controller: it has the kind's commands and setup / stop,
    and takes its ports as constructor arguments. One that leaves a command out, or takes no such port argument,
    is refused when the cell is reflected."""
    from controller.kinds import Arm, Balance
    from plr_simulator_drivers import WorkcellArm

    assert commands(Arm)[:3] == ["setup", "stop", "enable"]
    assert not issubclass(WorkcellArm, Arm)

    class HalfBalance:  # a driver with no read_weight
        def __init__(self, port: int): ...

        async def setup(self): ...

        async def stop(self): ...

        async def zero(self): ...

        async def tare(self): ...

    with pytest.raises(
        ValueError, match="does not implement read_weight of the balance kind"
    ):
        reflect(with_device("balance", driver=HalfBalance))

    class StubBalance(
        Balance
    ):  # subclassing the kind does not stand in for the commands
        def __init__(self, port: int): ...

    with pytest.raises(ValueError, match="does not implement setup, stop, zero"):
        reflect(with_device("balance", driver=StubBalance))
    with pytest.raises(ValueError, match="takes no dashboard"):
        reflect(with_device("arm", ports={"dashboard": "arm_dashboard"}))
    with pytest.raises(ValueError, match="the cell has no port bench"):
        reflect(with_device("balance", ports={"port": "bench"}))

    arm = DEFAULT.instance("arm").connect_to("127.0.0.1", DEFAULT.ports)
    assert set(arm.connections) == {"dashboard", "motion"}
    assert (arm.dashboard.host, arm.dashboard.port) == (
        "127.0.0.1",
        DEFAULT.ports["arm_dashboard"],
    )
    assert arm.name == "arm" and not arm.motion.is_open


def test_one_of_pylabrobots_own_drivers_can_be_declared_for_a_device():
    """The kinds use PyLabRobot's method names, so a PyLabRobot driver fits a kind as it is: here its generic
    serial code reader as this cell's scanner (declared only; there is no such reader on the simulator)."""
    pytest.importorskip("pylabrobot")
    from pylabrobot.generic.line_barcode_scanner import SerialBarcodeScanner

    model = reflect(with_device("scanner", driver=SerialBarcodeScanner))
    assert model.devices["scanner"].kind == "code_reader"
    assert model.devices["scanner"].implementation.endswith(
        "line_barcode_scanner.serial.SerialBarcodeScanner"
    )


def test_driver_errors_reach_the_controller_as_its_own_errors():
    """The drivers raise their own exceptions; the cell says what they mean, and the controller's fault latch
    works on the meaning."""
    from controller import ArmFault, DeviceError, DeviceTimeout
    from controller.errors import DRIVER_ERRORS, translated
    from plr_simulator_drivers import ArmError, NoReply, SimulatorDeviceError

    mapping = DEFAULT.errors + DRIVER_ERRORS
    assert isinstance(translated(ArmError("collided", "11"), mapping), ArmFault)
    error = translated(SimulatorDeviceError("heater: ERR,RANGE", "RANGE"), mapping)
    assert type(error) is DeviceError and error.code == "RANGE"
    assert isinstance(translated(NoReply("no reply"), mapping), DeviceTimeout)
    assert isinstance(translated(ConnectionResetError(), mapping), DeviceTimeout)
    other = KeyError("x")
    assert translated(other, mapping) is other  # not a driver's: left alone
    # on the live stack: test_controller.py::test_arm_fault_latches_until_cleared


def test_a_result_and_a_param_describe_themselves():
    assert Param("celsius", "number", minimum=25, maximum=100, unit="C").describe() == (
        "celsius: number, 25-100 C"
    )
    assert Result("grams", "number", unit="g").unit == "g"


def test_the_arm_is_found_by_its_role_and_a_cell_has_exactly_one():
    from controller.devices import Devices

    renamed = dataclasses.replace(DEFAULT.instance("arm"), name="mover")
    devices = tuple(renamed if d.name == "arm" else d for d in DEFAULT.devices)
    cell = dataclasses.replace(DEFAULT, devices=devices, operations=())
    assert cell.arm.name == "mover"
    dev = Devices("127.0.0.1", cell=cell)
    assert dev.arm is dev.mover

    no_arm = tuple(d for d in DEFAULT.devices if d.name != "arm")
    with pytest.raises(ValueError, match="declares 0 arms"):
        reflect(dataclasses.replace(DEFAULT, devices=no_arm, operations=()))
    with pytest.raises(ValueError, match="declares 2 arms"):
        reflect(dataclasses.replace(DEFAULT, devices=(*DEFAULT.devices, renamed)))


def test_a_cell_without_a_rack_map_says_so_instead_of_answering():
    """`rack_map` is the one operation name the controller relies on (`RACK_MAP`); a cell that declares none
    answers rack_inventory (which asks `Controller.rack_map`) with an error, not a crash."""
    import asyncio

    from controller import Controller, OperationError
    from controller.capabilities import RACK_MAP
    from simulator import Simulator, Timing
    from test_controller import FREE

    ops = tuple(f for f in DEFAULT.operations if f.__operation__.name != RACK_MAP)
    cell = dataclasses.replace(DEFAULT, operations=ops)

    async def main():
        sim = Simulator(timing=Timing(time_scale=5000.0))
        ports = await sim.start(ports=FREE)
        ctl = await Controller("127.0.0.1", ports, cell=cell).start()
        try:
            with pytest.raises(
                OperationError, match="declares no 'rack_map' operation"
            ):
                await ctl.rack_map(3)  # what the MCP endpoint's rack_inventory asks
        finally:
            await ctl.stop()
            await sim.stop()

    asyncio.run(main())
