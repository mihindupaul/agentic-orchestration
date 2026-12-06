"""Racks of every format through the controller: which rack stands where (what the plan says, `set_rack`: the deck
cannot see it), heights from the vial, travel over what stands on the deck, and vials that do not fit refused
before the arm moves; a deck that differs from what was said shows when the arm gets there."""

import asyncio
import copy

import pytest

from controller import ArmFault, Controller, GripperEmpty, InvalidRequest
from controller.labware import RACK_TYPES
from simulator.world import vial_code  # noqa: E402
from simulator import Simulator, Timing

from test_controller import FREE


def with_racks(racks: dict, fn):
    """Run `fn(sim, ctl)` with `racks` ({bay: (rack type, vials)}) standing on the deck, and the controller told so
    (`set_rack`), as a plan does before it runs."""

    async def main():
        sim = Simulator(timing=Timing(time_scale=5000.0))
        ports = await sim.start(ports=FREE)
        for bay, (kind, count) in racks.items():
            sim.admin(
                {
                    "cmd": "load_rack",
                    "slot": bay,
                    "barcode": f"R{bay}",
                    "rack_type": kind,
                    "count": count,
                }
            )
        ctl = await Controller("127.0.0.1", ports).start()
        for bay, (kind, _) in racks.items():
            ctl.set_rack(bay, kind)
        ctl.set_rack(2, None)  # and that bay 2 is empty
        try:
            return await fn(sim, ctl)
        finally:
            await ctl.stop()
            await sim.stop()

    return asyncio.run(main())


def test_the_controller_works_each_bays_rack_as_told_and_its_vials_at_their_own_height():
    """An 8 mL vial from a 24-position rack: picked at its well, read in the code reader, put back."""

    async def go(sim, ctl):
        wc = ctl.cell
        assert wc.racks[4] is RACK_TYPES["sbs24"] and wc.racks[2] is None  # as told
        assert ctl.status()["racks"][4] == "sbs24"
        assert (await ctl.run("pick", where="4 D1"))["at"] == "bay 4 D1"
        assert wc.held is RACK_TYPES["sbs24"].vial and sim.world.held.vid == "R4-D1"
        await ctl.run("place", where="scanner")
        assert sim.world.in_well["scanner"].vid == "R4-D1"
        assert await ctl.run("scan") == {"code": vial_code(sim.world.seed, "R4", "D1")}
        await ctl.run("pick", where="scanner")
        await ctl.run("place", where="4 D1")
        assert sim.world.racks[4].wells[(3, 0)].vid == "R4-D1"
        with pytest.raises(InvalidRequest, match="outside a 4 x 6 rack"):
            await ctl.run("pick", where="4 E1")
        with pytest.raises(InvalidRequest, match="bay 2 has no rack"):
            await ctl.run("pick", where="2 A1")
        assert not ctl.fault

    with_racks({4: ("sbs24", 4)}, go)


def test_a_vial_too_wide_for_a_station_is_refused_before_the_arm_moves():
    """A 20 mL vial (27.5 mm) fits the balance (30 mm) but not the heater (17 mm)."""

    async def go(sim, ctl):
        await ctl.run("pick", where="6 A1")
        moves = len([e for e in sim.world.events if e["event"] == "arm_error"])
        with pytest.raises(
            InvalidRequest, match="does not fit the heater, which takes up to 17 mm"
        ):
            await ctl.run("place", where="heater")
        assert (
            not ctl.fault and sim.world.held is not None
        )  # still in hand, nothing hit
        assert len([e for e in sim.world.events if e["event"] == "arm_error"]) == moves
        await ctl.run("place", where="balance")
        assert 19.0 <= (await ctl.run("weigh"))["grams"] <= 31.0

    with_racks({6: ("sbs12", 1)}, go)


def test_travel_clears_the_tallest_rack_and_the_carried_vial():
    """With 50 mL tubes on the deck the arm travels above 140 mm, and carrying one above 230 mm; the simulator
    faults any lower move, so a clean run is the proof."""

    async def go(sim, ctl):
        wc = ctl.cell
        assert wc.travel_z() == 115 + 25  # the tubes' tops plus the margin
        await ctl.run("pick", where="1 A1")
        assert wc.travel_z() == 115 + 25 + (
            115 - 25
        )  # plus the carried tube below the tip
        await ctl.run("place", where="1 B3")
        await ctl.run("home")
        assert sim.world.racks[1].wells.get((1, 2)) is not None and not ctl.fault

    with_racks({1: ("sbs6", 1)}, go)


def test_a_bay_nobody_stated_is_travelled_over_as_if_it_held_the_tallest_rack():
    """A plan that describes only the bays it uses (example 04: bay 7) while 50 mL tubes stand in bay 1: the
    controller cannot see them, so a bay nobody stated counts as the tallest rack the cell knows and the arm
    travels above the tubes. Once every bay is stated, travel comes down to what the deck holds."""

    async def go(sim, ctl):
        wc = ctl.cell
        sim.admin(
            {
                "cmd": "load_rack",
                "slot": 1,
                "barcode": "R1",
                "rack_type": "sbs6",
                "count": 4,
            }
        )
        assert (
            1 not in wc.stated and wc.travel_z() == 115 + 25
        )  # bay 1 never stated: the tallest rack
        await ctl.run("pick", where="3 A1")
        await ctl.run("place", where="3 C1")
        await ctl.run("home")
        assert not ctl.fault and not [
            e for e in sim.world.events if e["event"] == "arm_error"
        ]
        for bay in (1, 4, 5, 6, 7, 8):
            ctl.set_rack(
                bay, None
            )  # every bay stated: only bay 3's cryovials stand on the deck
        assert wc.travel_z() == wc.deck.safe_z

    with_racks({3: ("sbs96", 2)}, go)


def test_a_vial_the_arm_cannot_carry_over_the_deck_is_refused():
    async def go(sim, ctl):
        ctl.cell.deck = copy.copy(ctl.cell.deck)
        ctl.cell.deck.max_z = 200.0  # an arm that reaches less high
        with pytest.raises(
            InvalidRequest, match="needs 230 mm of height; the arm reaches 200"
        ):
            await ctl.run("pick", where="1 A1")
        assert sim.world.held is None and not ctl.fault

    with_racks({1: ("sbs6", 1)}, go)


def test_a_deck_that_differs_from_what_was_said_fails_when_the_arm_gets_there():
    """Nothing is checked before a move (the deck cannot see its vials): a deck that differs from what was said
    fails as the arm gets there. A well said to hold a vial that is empty: an empty grip, an error but no fault.
    A rack of another type than said: the arm comes down on solid rack, an arm fault, latched until cleared."""

    async def go(sim, ctl):
        with pytest.raises(GripperEmpty):
            await ctl.run("pick", where="4 D6")  # a 24-position well, empty
        assert not ctl.fault
        ctl.set_rack(4, "sbs96")  # wrong: a 24-position rack stands there
        with pytest.raises(ArmFault):
            await ctl.run("pick", where="4 B2")  # no well of the 24-position rack there
        assert ctl.fault and sim.arm.error_msg == "rack_strike"
        await ctl.clear_fault()
        ctl.set_rack(4, "sbs24")
        assert (await ctl.run("pick", where="4 A1"))["at"] == "bay 4 A1"

    with_racks({4: ("sbs24", 4)}, go)


def test_set_rack_refuses_an_unknown_rack_or_bay_and_waits_for_the_hardware():
    async def go(sim, ctl):
        with pytest.raises(InvalidRequest, match="unknown rack type 'sbs8'"):
            ctl.set_rack(4, "sbs8")
        with pytest.raises(InvalidRequest, match="no bay 9"):
            ctl.set_rack(9, "sbs24")
        from controller.api import handle

        assert await handle(
            ctl, {"cmd": "set_rack", "bay": 5, "rack_type": "sbs12"}
        ) == {
            "bay": 5,
            "rack_type": "sbs12",
        }
        assert ctl.racks()[5] == "sbs12"

    with_racks({4: ("sbs24", 1)}, go)


def test_the_controller_starts_safely_on_a_deck_nobody_has_described():
    """Tall 50 mL tubes stand in bay 1 and nobody has said so: the controller starts (and recovers from a fault)
    by rising to the arm's full height before it travels home, so it hits nothing whatever the deck holds."""

    async def main():
        sim = Simulator(timing=Timing(time_scale=5000.0))
        ports = await sim.start(ports=FREE)
        sim.admin(
            {
                "cmd": "load_rack",
                "slot": 1,
                "barcode": "R1",
                "rack_type": "sbs6",
                "count": 6,
            }
        )
        x, y = sim.world.well_xy(sim.world.racks[1], 0, 2)
        sim.arm.pose = [x, y, 150.0, 0.0]  # left above bay 1 by an earlier run
        ctl = await Controller("127.0.0.1", ports).start()
        try:
            assert not ctl.fault and ctl.status()["at"] == "home" and sim.arm.mode == 5
        finally:
            await ctl.stop()
            await sim.stop()

    asyncio.run(main())
