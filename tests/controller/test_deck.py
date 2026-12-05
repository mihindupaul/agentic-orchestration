"""simulator01's deck (controller/cells/simulator01/deck.py) must agree with where the simulator really put things.

On real hardware this is calibration: if the deck is off, picks miss. Here the simulator's world
model is the physical truth, so the check can be exact."""

import math

import pytest

from controller.deck import Deck
from controller.labware import RACK_TYPES
from simulator import Simulator
from simulator.racks import RACK_FORMATS


def test_deck_matches_the_simulated_workcell():
    deck, sim = Deck.default(), Simulator()
    assert set(deck.bays) == set(sim.world.racks)
    for n, rack in sim.world.racks.items():
        b = deck.bay(n)
        for well in ("A1", "A12", "H1", "H12", "D7"):
            row, col = b.rack.parse(well)
            assert (
                math.dist(b.well_xy(well), sim.world.well_xy(rack, row, col)) < 0.01
            ), (n, well)
    for name, xy in deck.stations.items():
        assert math.dist(xy, sim.layout.station_xy(name)) < 0.01, name
        assert deck.station_limits[name] == sim.layout.station_max_vial_d[name], name
    lay = sim.layout
    assert (deck.grip_depth, deck.clearance_margin, deck.max_z) == (
        lay.grip_depth,
        lay.clearance_margin,
        lay.z_max,
    )


def test_the_rack_catalogs_agree_and_every_format_lands_on_the_simulators_wells():
    """The controller's rack types (labware.py) are the simulator's formats (racks.py), field by field, and a rack
    of each format standing in a bay puts every corner well where the simulator has it."""
    assert set(RACK_TYPES) == set(RACK_FORMATS)
    deck, sim = Deck.default(), Simulator()
    for name, ours in RACK_TYPES.items():
        theirs = RACK_FORMATS[name]
        for f in (
            "rows",
            "cols",
            "pitch_x",
            "pitch_y",
            "max_vial_diameter",
            "rack_height",
            "seat_z",
        ):
            assert getattr(ours, f) == getattr(theirs, f), (name, f)
        assert (ours.x0, ours.y0, ours.footprint) == (
            theirs.x0,
            theirs.y0,
            theirs.footprint,
        )
        assert (ours.vial.diameter, ours.vial.length) == (
            theirs.vial.diameter,
            theirs.vial.length,
        )
        sim.world.load_rack(4, "R4", rack_type=name, count=0)
        rack = sim.world.racks[4]
        for well in (
            "A1",
            ours.well(ours.rows - 1, ours.cols - 1),
            ours.well(0, ours.cols - 1),
        ):
            row, col = ours.parse(well)
            xy = deck.well_xy(4, well, {4: ours})
            assert math.dist(xy, sim.world.well_xy(rack, row, col)) < 0.01, (name, well)


def test_addresses_resolve_to_targets():
    deck = Deck.default()
    t = deck.resolve("bay 3 a1")
    assert t.name == "bay 3 A1" and t.kind == "well" and t.work_z == deck.grip_z
    # Every station is a set-down well: the vial is released there and the arm is free meanwhile.
    assert not any(deck.station(name).docks for name in deck.stations)
    assert deck.resolve("scanner").work_z == deck.grip_z
    assert deck.resolve("0 300").xy == (0.0, 300.0)
    assert deck.wells(1)[:3] == ["A1", "B1", "C1"] and len(deck.wells(1)) == 96


@pytest.mark.parametrize("words", ["9 A1", "3 Z1", "3 A13", "nowhere"])
def test_bad_addresses_are_refused(words):
    with pytest.raises(ValueError):
        Deck.default().resolve(words)
