"""Labware: the racks that stand in the bays, defined once, and the known rack types (`SBS96`).

A bay is the cell's (a fixed place on the deck, `deck.Bay`); the rack standing in it is labware, with its own
grid of wells. Everything that needs a rack's layout uses this one definition: the controller to turn "3 A1" into
coordinates, the capability model it publishes, and, through that model, the planning agent and the scheduler.
The simulator keeps its own (it is the physical truth); `tests/controller/test_deck.py` keeps the two in step.

Stdlib only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

LETTERS = "ABCDEFGHIJKLMNOP"
_WELL = re.compile(r"^([A-P])(\d{1,2})$")


@dataclass(frozen=True)
class RackType:
    name: str
    rows: int
    cols: int
    pitch: float  # mm between neighbouring wells

    @property
    def row_letters(self) -> str:
        return LETTERS[: self.rows]

    @property
    def columns(self) -> range:
        return range(1, self.cols + 1)

    def well(self, row: int, col: int) -> str:
        """(row 0, col 0) -> 'A1'."""
        return f"{LETTERS[row]}{col + 1}"

    def wells(self) -> list[str]:
        """Every well, column by column (the order a rack is usually worked through)."""
        return [self.well(r, c) for c in range(self.cols) for r in range(self.rows)]

    def parse(self, name: str) -> tuple:
        """'A1' -> (row 0, col 0); ValueError for a name that is not a well of this rack."""
        m = _WELL.match(str(name).strip().upper())
        if not m:
            raise ValueError(f"bad well name {name!r}, expected e.g. A1")
        row, col = LETTERS.index(m.group(1)), int(m.group(2)) - 1
        if not (0 <= row < self.rows and 0 <= col < self.cols):
            raise ValueError(
                f"well {name!r} is outside a {self.rows} x {self.cols} rack "
                f"(A1..{self.well(self.rows - 1, self.cols - 1)})"
            )
        return row, col

    def well_xy(self, centre, col_dir, row_dir, well: str) -> tuple:
        """Where `well` is when this rack stands centred at `centre`, its columns running along `col_dir` and its
        rows along `row_dir` (unit vectors on the deck)."""
        row, col = self.parse(well)
        along = (col - (self.cols - 1) / 2) * self.pitch
        across = (row - (self.rows - 1) / 2) * self.pitch
        return (
            round(centre[0] + along * col_dir[0] + across * row_dir[0], 3),
            round(centre[1] + along * col_dir[1] + across * row_dir[1], 3),
        )

    def as_dict(self) -> dict:
        return {"rows": self.rows, "cols": self.cols, "pitch": self.pitch}


# Known rack types. A cell's deck says which one stands in each bay (`cells/<cell>/deck.py`).
SBS96 = RackType("sbs96", rows=8, cols=12, pitch=9.0)  # SBS footprint, 96 wells
