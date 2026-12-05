"""Rack formats: the six SBS-footprint vial racks, their geometry, and what the simulator does with them."""

import asyncio

import pytest

from simulator.world import vial_code  # noqa: E402
from simulator import Simulator, Timing
from simulator.racks import FOOTPRINT, RACK_FORMATS, RackFormat, VialType, rack_format

from test_sim import FREE, Raw, well

# (format, rows x cols, A1 and the last well from the footprint's top-left corner, mm)
CORNERS = {
    "sbs96": ((8, 12), (14.38, 11.24), (113.38, 74.24)),
    "sbs54": ((6, 9), (9.88, 8.99), (117.88, 76.49)),
    "sbs48": ((6, 8), (14.88, 7.74), (112.88, 77.74)),
    "sbs24": ((4, 6), (15.13, 13.49), (112.63, 71.99)),
    "sbs12": ((3, 4), (21.88, 14.74), (105.88, 70.74)),
    "sbs6": ((2, 3), (23.88, 22.74), (103.88, 62.74)),
}


@pytest.mark.parametrize("name", sorted(CORNERS))
def test_corner_wells_of_every_format(name):
    fmt = rack_format(name)
    (rows, cols), first, last = CORNERS[name]
    assert (fmt.rows, fmt.cols, fmt.footprint) == (rows, cols, FOOTPRINT)
    assert fmt.parse("A1") == (0, 0)
    end = fmt.well(rows - 1, cols - 1)
    assert fmt.parse(end) == (rows - 1, cols - 1)
    assert tuple(round(v, 2) for v in fmt.corner_xy(0, 0)) == first
    assert tuple(round(v, 2) for v in fmt.corner_xy(rows - 1, cols - 1)) == last
    assert fmt.problems() == []  # its vials fit its wells and the footprint
    assert fmt.vial.diameter <= fmt.max_vial_diameter


def test_the_catalog_is_the_six_formats_and_96_keeps_the_standard_offsets():
    assert sorted(RACK_FORMATS, key=lambda n: RACK_FORMATS[n].size) == [
        "sbs6",
        "sbs12",
        "sbs24",
        "sbs48",
        "sbs54",
        "sbs96",
    ]
    sbs96 = rack_format("SBS96")
    assert (round(sbs96.x0, 2), round(sbs96.y0, 2)) == (14.38, 11.24)
    with pytest.raises(ValueError, match="unknown rack type 'sbs8'"):
        rack_format("sbs8")


@pytest.mark.parametrize("bad", ["I1", "A13", "A0", "11", "", "AA1", "A1x"])
def test_invalid_well_ids_are_rejected(bad):
    with pytest.raises(ValueError):
        rack_format("sbs96").parse(bad)
    assert rack_format("sbs6").parse("B3") == (1, 2)
    with pytest.raises(ValueError, match="outside a 2 x 3 rack"):
        rack_format("sbs6").parse("C1")


def test_a_format_that_overflows_the_footprint_is_reported():
    """The 2 x 4 rack the spec asked for, at 35 mm pitch with 30 mm vials, does not fit 127.76 mm."""
    tube = VialType("tube", 30.0, 115.0, (12.0, 14.0), (0.0, 25.0))
    eight = RackFormat("sbs8", 2, 4, 35.0, 35.0, 30.0, tube, rack_height=60.0)
    assert eight.problems() == ["sbs8: its columns run outside the 127.76 mm footprint"]
    wide = RackFormat("wide", 2, 3, 40.0, 40.0, 25.0, tube, rack_height=60.0)
    assert "wider than its wells take" in wide.problems()[0]


def run(job):
    async def main():
        sim = Simulator(timing=Timing(time_scale=2000.0))
        ports = await sim.start(ports=FREE)
        orch = await Raw().connect(ports)
        try:
            await orch.arm_ok("EnableRobot()")
            return await job(sim, orch)
        finally:
            await orch.close()
            await sim.stop()

    return asyncio.run(main())


def test_racks_are_loaded_by_type_and_count_and_the_rack_map_says_which():
    async def job(sim, orch):
        assert (
            await orch.adm(
                cmd="load_rack", slot=4, barcode="R4", rack_type="sbs24", count=10
            )
        )["ok"]
        r = await orch.adm(cmd="rack_map", slot=4)
        assert r["rack_type"] == "sbs24" and len(r["occupied"]) == 10
        assert {"A1", "D1", "A2", "B3"} <= set(r["occupied"])  # column by column
        vial = sim.world.racks[4].wells[(0, 0)]
        assert vial.kind.name == "sample vial 8 mL" and 9.0 <= vial.empty_g <= 10.0
        bad = await orch.adm(
            cmd="load_rack", slot=4, barcode="R4", rack_type="sbs24", count=25
        )
        assert not bad["ok"] and "0..24" in bad["error"]
        assert not (
            await orch.adm(cmd="load_rack", slot=4, barcode="R", rack_type="x")
        )["ok"]
        types = (await orch.adm(cmd="rack_types"))["rack_types"]
        assert types["sbs12"]["vial"]["diameter"] == 27.5 and len(types) == 6
        empty = await orch.adm(cmd="rack_map", slot=5)
        assert not empty["present"] and empty["rack_type"] is None

    run(job)


async def _fails_with(sim, orch, reason: str) -> None:
    await asyncio.sleep(0.3)
    assert (await orch.arm("RobotMode()"))[1] == "11"
    assert sim.arm.error_msg == reason


def test_a_vial_is_gripped_at_its_own_height_and_set_down_where_it_fits():
    """An 8 mL vial (61 mm, 16.6 mm wide) from a 24-position rack: gripped 25 mm below its top, carried high
    enough to clear the deck, and set down in the code reader, whose well takes up to 17 mm."""

    async def job(sim, orch):
        await orch.adm(
            cmd="load_rack", slot=4, barcode="R4", rack_type="sbs24", count=1
        )
        src, scn = well(sim, 4), sim.layout.station_xy("scanner")
        await orch.goto(*src, 150)
        await orch.goto(*src, 61 - 25)
        await orch.arm_ok("ToolDO(1,1)")
        await orch.sync()
        assert sim.world.held is not None and sim.world.held_hang() == 36.0
        await orch.goto(*src, 150)
        await orch.goto(*scn, 150)
        await orch.goto(*scn, 36.0)  # its bottom on the deck
        await orch.arm_ok("ToolDO(1,0)")
        await orch.sync()
        assert (
            sim.world.in_well["scanner"].vid == "R4-A1"
        )  # the vial loaded in bay 4 A1
        assert await orch.scanner.ask("TRIG") == "OK," + vial_code(
            sim.world.seed, "R4", "A1"
        )

    run(job)


def test_a_vial_too_wide_for_a_station_strikes_its_rim():
    """A 20 mL vial (27.5 mm) does not go into the heater's 17 mm well."""

    async def job(sim, orch):
        await orch.adm(
            cmd="load_rack", slot=4, barcode="R4", rack_type="sbs12", count=1
        )
        src, heater = well(sim, 4), sim.layout.station_xy("heater")
        await orch.goto(*src, 150)
        await orch.goto(*src, 61 - 25)
        await orch.arm_ok("ToolDO(1,1)")
        await orch.goto(*src, 150)
        await orch.goto(*heater, 150)
        await orch.goto(*heater, 36.0)
        await _fails_with(sim, orch, "vial_too_wide_for_heater")

    run(job)


def test_travel_height_follows_the_tallest_thing_on_the_deck_and_the_vial_carried():
    """With 50 mL tubes (115 mm) on the deck, an empty gripper must travel above 140 mm, and one carrying such a
    tube (90 mm below the tip) above 230 mm."""

    async def job(sim, orch):
        await orch.adm(cmd="load_rack", slot=4, barcode="R4", rack_type="sbs6", count=2)
        src, dst = well(sim, 4, 0, 0), well(sim, 4, 0, 1)
        assert sim.world.tallest_top() == 115.0
        x, y, _, _ = sim.arm.pose
        await orch.goto(x, y, 150)  # up first: home's 100 mm is below 115 + 25 now
        await orch.goto(*src, 150)
        await orch.goto(*src, 115 - 25)
        await orch.arm_ok("ToolDO(1,1)")
        await orch.goto(*src, 240)
        await orch.goto(*dst, 240)  # clears the other tube with the carried one
        await orch.sync()
        assert (await orch.arm("RobotMode()"))[1] == "5"
        await orch.goto(*dst, 200)
        await orch.goto(*src, 200)  # too low: the carried tube hits the deck's tallest
        await _fails_with(sim, orch, "low_lateral_move")

    run(job)
