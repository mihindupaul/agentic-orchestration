"""simulator01's deck: where its bays and stations are, declared in code like its devices (`devices.py`).

The controller turns an address ("3 A1", "heater") into arm coordinates with it; it publishes the bays and the
stations in its capability model. Millimetres, origin at the arm base, +X operator's left, +Y toward the operator,
Z up from the deck. On a real cell these numbers are taught or calibrated, then kept here. The simulator's
`config.py` is the physical truth for this simulated cell; `tests/controller/test_deck.py` fails until the two
agree.

Each bay is declared with a 96-position rack (`labware.SBS96`), the rack assumed when nothing says otherwise. What
stands in a bay is the plan's to say (the controller's `set_rack`): the deck cannot see its vials.
Heights follow the vial: a vial is gripped `grip_depth` below its own top, and travel clears the tallest thing on the
deck by `clearance_margin`, up to the arm's `max_z`.
"""

from __future__ import annotations

from ...deck import Bay, Deck, Station
from ...labware import SBS96

ALONG_X = (-1, 0)  # column 1 -> 12 runs toward -X
ACROSS_Y = (0, 1)  # row A -> H runs toward +Y


def _bay(x: float, y: float) -> Bay:
    return Bay((x, y), ALONG_X, ACROSS_Y, rack=SBS96)


DECK = Deck(
    name="simulator01",
    safe_z=100.0,  # the lowest travel height
    grip_z=20.0,  # down to here for a point given as x y
    dock_z=10.0,  # down to here in a docking station
    grip_depth=25.0,  # the fingers close this far below a vial's top
    clearance_margin=25.0,  # travel keeps the lowest point this far above the tallest thing on the deck
    max_z=300.0,  # the highest the arm reaches
    home=(0.0, 300.0, 100.0, 0.0),
    # two columns of bays to the operator's right, numbered in reading order from the back-left
    bays={
        1: _bay(315.0, 160.0),
        2: _bay(150.0, 160.0),
        3: _bay(315.0, 270.0),
        4: _bay(150.0, 270.0),
        5: _bay(315.0, 380.0),
        6: _bay(150.0, 380.0),
        7: _bay(315.0, 490.0),
        8: _bay(150.0, 490.0),
    },
    # the instruments' wells; every one is a set-down well: the vial is released, the arm is free meanwhile.
    # Each takes vials up to its own width (mm).
    stations={
        "scanner": Station((-170.0, 230.0), max_vial_diameter=17.0),
        "heater": Station((-340.0, 330.0), max_vial_diameter=17.0),
        "balance": Station((-170.0, 520.0), max_vial_diameter=30.0),
    },
)
