"""The cell's Orca drivers against the real simulator and controller, without building an Orca system.

The driver layer is built the way the window builds it: once, from the controller's declaration. Orca calls an arm
driver with requests that carry a teachpoint, and an instrument driver with an operation name. These tests make
the same calls directly, so they run in a second instead of the ~40 s an Orca build takes.
Skipped unless Orca is installed (the orca extra)."""

import asyncio
import copy
from types import SimpleNamespace

import pytest

pytest.importorskip("orca.driver_management.device_factory_context")  # Orca 3
from cheshire_drivers.driver_errors import (  # noqa: E402
    DriverError,
    DriverRefusedError,
    DriverRejectedError,
)

from agent.scheduler.cell import DriverLayer, rack_positions  # noqa: E402
from agent.scheduler.core import ControllerConfig  # noqa: E402
from controller import Controller  # noqa: E402
from controller.api import serve  # noqa: E402
from controller.cell import capabilities  # noqa: E402
from controller.deck import Deck  # noqa: E402
from controller.labware import SBS96  # noqa: E402
from simulator import Simulator, Timing
from simulator.world import vial_code  # noqa: E402  # noqa: E402

DECLARED = capabilities()  # what the controller publishes
RACKS = {bay: SBS96 for bay in range(1, 9)}  # the racks a plan has standing in the bays

FREE = {
    k: 0
    for k in (
        "arm_dashboard",
        "arm_motion",
        "arm_feedback",
        "balance",
        "scanner",
        "heater",
        "admin",
    )
}


def at(position_id: str):
    """What Orca hands an arm driver: a request whose teachpoint names the position."""
    return SimpleNamespace(teachpoint=SimpleNamespace(position_id=position_id))


def with_cell(fn):
    """Simulator + controller service on free ports, vials in bay 3 C1 and C2, an empty rack in bay 8."""

    async def main():
        sim = Simulator(timing=Timing(time_scale=5000.0))
        ports = await sim.start(ports=FREE)
        sim.admin(
            {"cmd": "load_rack", "slot": 3, "barcode": "RK-3", "fill": ["C1", "C2"]}
        )
        sim.admin({"cmd": "load_rack", "slot": 8, "barcode": "RK-8", "fill": []})
        ctl = await Controller("127.0.0.1", ports).start()
        server = await serve(ctl, "127.0.0.1", 0)
        cfg = ControllerConfig(ctl_port=server.sockets[0].getsockname()[1])
        layer = await DriverLayer.connect(cfg)  # from the controller's declaration
        drivers = {"arm": layer.arm_driver, **layer.drivers}
        for d in drivers.values():
            await d.initialize()
        try:
            return await fn(sim, ctl, drivers)
        finally:
            for d in drivers.values():
                await d.disconnect()
            server.close()
            await ctl.stop()
            await sim.stop()

    return asyncio.run(main())


def test_the_layer_is_built_from_the_declaration_alone_and_the_same_every_time():
    one, two = DriverLayer(DECLARED), DriverLayer(copy.deepcopy(DECLARED))
    assert one.summary() == two.summary() == "arm + balance, scanner, heater"
    assert one.instruments == two.instruments
    assert one.instruments["heater"].operations == ("heat", "temperature", "heater_off")
    assert one.instrument_for("scan") == "scanner"
    with pytest.raises(ValueError, match="no instrument of this cell offers 'shake'"):
        one.instrument_for("shake")
    taught = {p.position_id: p.coordinates for p in one.station_teachpoints()}
    assert set(taught) == {"scanner", "balance", "heater"}
    assert (taught["heater"].x, taught["heater"].y) == (-340.0, 330.0)


def test_a_declaration_without_a_usable_arm_builds_no_layer():
    armless = copy.deepcopy(DECLARED)
    armless["devices"] = [d for d in armless["devices"] if d["role"] != "arm"]
    with pytest.raises(ValueError, match="0 arms"):
        DriverLayer(armless)
    no_pick = copy.deepcopy(DECLARED)
    no_pick["operations"] = [o for o in no_pick["operations"] if o["name"] != "pick"]
    with pytest.raises(ValueError, match="does not declare pick"):
        DriverLayer(no_pick)


def test_orca_positions_map_to_controller_addresses():
    arm = DriverLayer(DECLARED).arm_driver
    assert arm.address("bay3_C1") == "3 C1"
    assert (
        arm.address("scanner") == "scanner" and arm.address("heater/slot") == "heater"
    )
    with pytest.raises(DriverRejectedError):
        arm.address("fridge")


def test_a_plan_adds_only_its_wells_with_its_rack_in_the_layers_bays():
    layer = DriverLayer(DECLARED)
    wells = {(3, f"{r}{c}") for r in "CD" for c in range(1, 13)} | {(8, "D12")}
    pads, points = rack_positions(layer, RACKS, wells)
    assert len(pads) == 25 and "bay3_C1" in pads and "bay3_E1" not in pads
    taught = {p.position_id: (p.coordinates.x, p.coordinates.y) for p in points}
    assert taught["bay3_C1"] == Deck.default().well_xy(
        3, "C1"
    )  # where the controller puts it too
    with pytest.raises(ValueError, match="no bay 9"):
        rack_positions(layer, RACKS, {(9, "A1")})


def test_a_vial_goes_through_every_instrument_and_ends_in_bay_8():
    async def go(sim, ctl, d):
        arm = d["arm"]
        await arm.pick_at_coords(at("bay3_C1"))
        await arm.place_at_coords(at("scanner"))
        assert (await d["scanner"].run("scan"))["code"] == vial_code(
            sim.world.seed, "RK-3", "C1"
        )
        await arm.pick_at_coords(at("scanner"))
        await arm.place_at_coords(at("balance"))
        assert (await d["balance"].run("weigh"))["grams"] > 0
        await arm.pick_at_coords(at("balance"))
        await arm.place_at_coords(at("heater"))
        await d["heater"].run(
            "heat", {"celsius": 40}
        )  # returns once the heater has reached it
        await d["heater"].run("heater_off")
        await arm.pick_at_coords(at("heater"))
        await arm.place_at_coords(at("bay8_C1"))
        assert sim.admin({"cmd": "rack_map", "slot": 8})["occupied"] == ["C1"]
        assert (
            sim.admin({"cmd": "vial", "slot": 8, "well": "C1"})["vial"]["peak_c"]
            >= 39.5
        )

    with_cell(go)


def test_the_heater_can_be_read_while_the_arm_moves():
    """The controller locks per piece of hardware: this is what lets Orca overlap the workflows."""

    async def go(sim, ctl, d):
        move = asyncio.create_task(d["arm"].pick_at_coords(at("bay3_C2")))
        while "arm" not in ctl.status()["busy_hardware"]:
            await asyncio.sleep(0)
        assert (await d["heater"].run("temperature"))["state"] == "OFF"
        await move

    with_cell(go)


def test_outcomes_become_the_driver_errors_orca_acts_on():
    async def go(sim, ctl, d):
        with pytest.raises(DriverRejectedError, match="does not offer 'weigh'"):
            await d["scanner"].run("weigh")  # the scanner does not weigh
        with pytest.raises(DriverRejectedError, match="above 100 C"):
            await d["heater"].run(
                "heat", {"celsius": 150}
            )  # outside the declared range
        assert sim.heater.target is None  # ... refused before the controller was asked
        with pytest.raises(DriverError) as failed:
            await d["arm"].pick_at_coords(
                at("bay3_H12")
            )  # no vial there: the cell needs a look
        assert failed.type is DriverError
        with pytest.raises(DriverRejectedError):
            await d["arm"].place_at_coords(at("scanner"))  # nothing in the gripper
        with pytest.raises(DriverRejectedError):
            await d["arm"].move_to_coords(
                None
            )  # an arm control this cell does not offer
        await d["arm"].pick_at_coords(at("bay3_C1"))
        sim.admin({"cmd": "inject", "fault": "arm_collision"})
        with pytest.raises(DriverError) as failed:
            await d["arm"].place_at_coords(at("bay8_C1"))  # arm fault
        assert failed.type is DriverError
        with pytest.raises(DriverRefusedError):  # the fault latches until cleared
            await d["arm"].home()

    with_cell(go)


def test_resources_are_built_on_orcas_simulators_and_run_by_the_layers_drivers():
    """Orca refuses a driver object handed to a resource in code, so the resources are built with its own
    simulators; the layer's drivers, which run them live, are bound after the build. An instrument rejects an
    operation it does not offer before anything is sent."""
    from cheshire_drivers.sims import BaseSimDriver, SimDriver, SimTransporterDriver

    layer = DriverLayer(DECLARED)
    instruments, arm = layer.resources()
    assert isinstance(arm.driver, SimTransporterDriver) and isinstance(
        arm.driver, BaseSimDriver
    )
    assert all(isinstance(i.driver, SimDriver) for i in instruments.values())
    live = layer.live_drivers()
    assert (
        set(live) == {layer.arm_name, *instruments}
        and live[layer.arm_name] is layer.arm_driver
    )
    with pytest.raises(DriverRejectedError):
        live["balance"].checked("heat", {"celsius": 50})
