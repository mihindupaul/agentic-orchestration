"""Labware: the racks that stand in the bays and the vials they hold, defined once, and the known rack types.

A bay is the cell's (a fixed place on the deck, `deck.Bay`); the rack standing in it is labware: one of the SBS-
footprint formats (`RACK_TYPES`: 96, 54, 48, 24, 12 and 6 positions), each with its own grid, its own vial and
heights. Everything that needs a rack's layout uses this one definition: the controller to turn "3 A1" into
coordinates and heights, the capability model it publishes, and, through that model, the planning agent and the
scheduler (`RackType.from_dict` rebuilds one from the published data). Well centres are measured from the
footprint's top-left corner (A1's side): x = offset_x + col * pitch_x, y = offset_y + row * pitch_y, the grid
centred unless a type gives its offsets. The simulator keeps its own catalog (it is the physical truth,
`simulator/racks.py`); `tests/controller/test_deck.py` keeps the two in step.

Stdlib only.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

LETTERS = "ABCDEFGHIJKLMNOP"
_WELL = re.compile(r"^([A-P])(\d{1,2})$")


FOOTPRINT = (127.76, 85.48)  # ANSI/SLAS 1-2004 outer base, mm


@dataclass(frozen=True)
class VialType:
    name: str
    diameter: float  # outer diameter, mm
    length: float  # bottom to top of the cap, mm


@dataclass(frozen=True)
class RackType:
    name: str
    rows: int
    cols: int
    pitch_x: float  # mm between neighbouring columns
    pitch_y: float  # mm between neighbouring rows
    max_vial_diameter: float  # the widest vial its wells take
    vial: VialType  # the vial it holds
    rack_height: float  # the rack's own height
    offset_x: float | None = (
        None  # A1's centre from the footprint's left edge; None: centred
    )
    offset_y: float | None = (
        None  # A1's centre from the footprint's top edge; None: centred
    )
    footprint: tuple = field(default=FOOTPRINT)
    seat_z: float = 0.0  # where a vial's bottom stands, above the deck
    has_open_bottom_2d_scan: bool = True
    locking_mechanism: str = "none"  # none | slide_lock | twist_lock
    material: str = "polypropylene"  # aluminum | polypropylene | polycarbonate

    @property
    def x0(self) -> float:
        if self.offset_x is not None:
            return self.offset_x
        return (self.footprint[0] - (self.cols - 1) * self.pitch_x) / 2

    @property
    def y0(self) -> float:
        if self.offset_y is not None:
            return self.offset_y
        return (self.footprint[1] - (self.rows - 1) * self.pitch_y) / 2

    @property
    def vial_top(self) -> float:
        """The top of a vial standing in the rack (its total assembly height), above the deck."""
        return self.seat_z + self.vial.length

    @property
    def size(self) -> int:
        return self.rows * self.cols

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

    def corner_xy(self, well: str) -> tuple:
        """A well's centre from the footprint's top-left corner (A1's side), mm."""
        row, col = self.parse(well)
        return self.x0 + col * self.pitch_x, self.y0 + row * self.pitch_y

    def well_xy(self, centre, col_dir, row_dir, well: str) -> tuple:
        """Where `well` is when this rack stands centred at `centre`, its columns running along `col_dir` and its
        rows along `row_dir` (unit vectors on the deck)."""
        x, y = self.corner_xy(well)
        along, across = x - self.footprint[0] / 2, y - self.footprint[1] / 2
        return (
            round(centre[0] + along * col_dir[0] + across * row_dir[0], 3),
            round(centre[1] + along * col_dir[1] + across * row_dir[1], 3),
        )

    def problems(self) -> list:
        """Why this rack cannot hold its vials inside the footprint (empty when it can)."""
        out, r = [], self.vial.diameter / 2
        if self.vial.diameter > self.max_vial_diameter:
            out.append(f"{self.name}: its vial is wider than its wells take")
        x1, y1 = self.corner_xy(self.well(self.rows - 1, self.cols - 1))
        if self.x0 - r < 0 or x1 + r > self.footprint[0]:
            out.append(
                f"{self.name}: its columns run outside the {self.footprint[0]} mm footprint"
            )
        if self.y0 - r < 0 or y1 + r > self.footprint[1]:
            out.append(
                f"{self.name}: its rows run outside the {self.footprint[1]} mm footprint"
            )
        return out

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k != "name"} | {
            "footprint": list(self.footprint)
        }

    @classmethod
    def from_dict(cls, name: str, data: dict) -> "RackType":
        """A rack type as the capability model publishes it (`as_dict`)."""
        fields = dict(data)
        fields["vial"] = VialType(**fields["vial"])
        fields["footprint"] = tuple(fields.get("footprint", FOOTPRINT))
        return cls(name, **fields)


# The known rack types: the SBS-footprint vial racks (sizes, vials and heights in docs/assumptions.md). A cell's deck
# says which one stands in each bay by default (`cells/<cell>/deck.py`); what stands there now is the Workcell's.
RACK_TYPES = {
    r.name: r
    for r in (
        RackType(
            "sbs96", 8, 12, 9.0, 9.0, 8.5, VialType("cryovial 1.4 mL", 8.0, 45.0), 24.0
        ),
        RackType(
            "sbs54",
            6,
            9,
            13.5,
            13.5,
            12.0,
            VialType("HPLC vial 2 mL, 12 x 32 mm", 11.6, 32.0),
            20.0,
        ),
        RackType(
            "sbs48",
            6,
            8,
            14.0,
            14.0,
            12.5,
            VialType("microcentrifuge tube 2 mL", 12.0, 48.0),
            30.0,
        ),
        RackType(
            "sbs24",
            4,
            6,
            19.5,
            19.5,
            17.0,
            VialType("sample vial 8 mL", 16.6, 61.0),
            40.0,
        ),
        RackType(
            "sbs12",
            3,
            4,
            28.0,
            28.0,
            28.0,
            VialType("scintillation vial 20 mL", 27.5, 61.0),
            40.0,
        ),
        RackType(
            "sbs6",
            2,
            3,
            40.0,
            40.0,
            30.0,
            VialType("centrifuge tube 50 mL", 29.0, 115.0),
            60.0,
        ),
    )
}
SBS96 = RACK_TYPES["sbs96"]


def rack_type(name: str) -> RackType:
    try:
        return RACK_TYPES[str(name).lower()]
    except KeyError:
        raise ValueError(
            f"unknown rack type {name!r} (known: {', '.join(RACK_TYPES)})"
        ) from None
