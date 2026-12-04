"""The capability model: declared with decorators, read back by reflection, and used by the controller itself."""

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
    hardware,
    operation,
    operations,
    reflect,
)
from controller.cells import DEFAULT
from controller.controller import RESOURCE, Controller

from test_controller import with_ctl  # the same live stack as the controller tests


def test_every_operation_and_device_is_declared_and_fits_the_deck():
    model = reflect(DEFAULT)
    methods = {
        n.removeprefix("_op_")
        for n, _ in inspect.getmembers(Controller, inspect.isfunction)
        if n.startswith("_op_")
    }
    assert set(model.operations) == methods
    assert set(model.devices) == {"arm", "scanner", "balance", "heater"}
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
    assert RESOURCE == {name: op.uses for name, op in model.operations.items()}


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
    class Sloppy(Controller):
        async def _op_shake(self) -> dict:
            return {}

    with pytest.raises(TypeError, match="_op_shake has no @operation"):
        operations(Sloppy)


def test_a_declaration_must_match_the_method():
    with pytest.raises(ValueError, match="do not match"):

        @operation(uses="heater", description="x", params=[Param("kelvin", "number")])
        async def _op_heat(self, celsius): ...

    with pytest.raises(ValueError, match="role must be"):
        device_type("shaker", role="mixer")


def test_a_cell_declares_its_devices_and_their_settings():
    """What a cell declares is checked when it is reflected: stations on the deck, a type for every device, and
    the settings its operations take their limits from."""
    import dataclasses

    from controller.library.hardware import HeaterClient

    def with_heater(**changes) -> Cell:
        heater = dataclasses.replace(DEFAULT.instance("heater"), **changes)
        devices = tuple(heater if d.name == "heater" else d for d in DEFAULT.devices)
        return dataclasses.replace(DEFAULT, devices=devices)

    hotter = reflect(with_heater(settings={"celsius": (25, 150)}))
    assert (
        hotter.operations["heat"].params[0].maximum == 150
    )  # this cell's heater, not the operation
    with pytest.raises(ValueError, match="declares no 'celsius' setting"):
        reflect(with_heater(settings={}))
    with pytest.raises(ValueError, match="stands at 'fridge'"):
        reflect(with_heater(station="fridge"))
    with pytest.raises(ValueError, match="an instrument has a station"):
        reflect(with_heater(station=None))
    with pytest.raises(TypeError, match="no @device_type"):
        reflect(with_heater(type=object))
    assert DEFAULT.instance("heater").type is HeaterClient and DEFAULT.admin == "admin"
    assert isinstance(DEFAULT.instance("arm"), Instance)


def test_a_hardware_module_implements_every_command_of_its_kind_in_its_own_protocol():
    """A module is a kind (its commands) plus a protocol (its connections): one that leaves a command out is
    refused when it is declared, and another protocol is one argument of `@hardware`."""
    from controller.library.hardware import HeaterClient
    from controller.library.kinds import Heater
    from controller.library.protocols import LineConn, TaggedConn

    assert commands(Heater) == ["status", "heat", "off", "temperature"]
    with pytest.raises(
        TypeError, match="does not implement off, temperature of the heater kind"
    ):

        @hardware(protocol=TaggedConn)
        class HalfHeater(Heater):
            async def status(self): ...

            async def heat(self, celsius): ...

    @hardware(protocol=LineConn, ports=("line",), timeout_s=5.0)
    class PlainLineHeater(
        HeaterClient
    ):  # the same commands, over a one-at-a-time line protocol
        pass

    heater = Instance(
        "heater", PlainLineHeater, "x", station="heater", ports={"line": "heater"}
    )
    client = heater.connect_to("127.0.0.1", {"heater": 1234})
    assert isinstance(client.line, LineConn) and client.connections == {
        "heater": client.line
    }
    assert (client.line.port, client.line.timeout_s) == (1234, 5.0)
    arm = DEFAULT.instance("arm").connect_to("127.0.0.1", DEFAULT.ports)
    assert set(arm.connections) == {"dashboard", "motion"}

    import dataclasses

    wrong = dataclasses.replace(DEFAULT.instance("heater"), ports={"port": "heater"})
    cell = dataclasses.replace(
        DEFAULT,
        devices=tuple(wrong if d.name == "heater" else d for d in DEFAULT.devices),
    )
    with pytest.raises(ValueError, match="has the ports line"):
        reflect(cell)
    with pytest.raises(TypeError, match="no @hardware"):
        dataclasses.replace(wrong, type=Heater).connect_to("127.0.0.1", {})


def test_requests_are_checked_against_the_declaration_before_any_device_is_asked():
    async def go(sim, ctl):
        await ctl.run("pick", where="1 A1")
        await ctl.run("place", where="heater")
        with pytest.raises(InvalidRequest, match="celsius 150 is above 100 C"):
            await ctl.run("heat", celsius=150)
        with pytest.raises(InvalidRequest, match="must be a number"):
            await ctl.run("heat", celsius="warm")
        with pytest.raises(InvalidRequest, match="unexpected colour"):
            await ctl.run("heat", celsius=40, colour="red")
        assert sim.heater.target is None  # the heater was never asked
        assert not ctl.fault

    with_ctl(go)


def test_a_result_and_a_param_describe_themselves():
    assert Param("celsius", "number", minimum=25, maximum=100, unit="C").describe() == (
        "celsius: number, 25-100 C"
    )
    assert Result("grams", "number", unit="g").unit == "g"
