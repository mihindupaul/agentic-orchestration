"""Rack formats: the SBS-footprint vial racks the simulated workcell knows, and the vial each one holds.

Every rack shares the ANSI/SLAS 1-2004 footprint (127.76 x 85.48 mm); the formats differ in their grid, its pitch
and the vial it takes. Well centres are measured from the footprint's top-left corner (A1's side):

    x = offset_x + col * pitch_x        y = offset_y + row * pitch_y

with the grid centred on the footprint unless a format gives its own offsets. Heights are above the deck: a vial
stands on the deck through the rack's open bottom (`seat_z`), so its top is `seat_z + vial.length`
(`total_assembly_height`). This is the physical truth for the simulator; the controller keeps its own copy of the
catalog (`controller/labware.py`) and `tests/controller/test_deck.py` keeps the two in step. Every number is
listed in `docs/assumptions.md`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

LETTERS = "ABCDEFGHIJKLMNOP"
FOOTPRINT = (127.76, 85.48)  # ANSI/SLAS 1-2004 outer base, mm


@dataclass(frozen=True)
class VialType:
    name: str
    diameter: float  # outer diameter, mm
    length: float  # bottom to top of the cap, mm
    empty_g: tuple  # (low, high): the empty vial's weight
    content_g: tuple  # (low, high): what a filled vial holds


@dataclass(frozen=True)
class RackFormat:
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
    seat_z: float = 0.0  # where a vial's bottom stands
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
        """The top of a vial standing in the rack (its total assembly height)."""
        return self.seat_z + self.vial.length

    @property
    def size(self) -> int:
        return self.rows * self.cols

    def well(self, row: int, col: int) -> str:
        return f"{LETTERS[row]}{col + 1}"

    def parse(self, name: str) -> tuple:
        """'B4' -> (1, 3); ValueError for a name outside this rack's grid."""
        text = str(name).strip().upper()
        if len(text) < 2 or text[0] not in LETTERS or not text[1:].isdigit():
            raise ValueError(f"bad well name {name!r}, expected e.g. A1")
        row, col = LETTERS.index(text[0]), int(text[1:]) - 1
        if not (0 <= row < self.rows and 0 <= col < self.cols):
            raise ValueError(
                f"well {name!r} is outside a {self.rows} x {self.cols} rack "
                f"(A1..{self.well(self.rows - 1, self.cols - 1)})"
            )
        return row, col

    def corner_xy(self, row: int, col: int) -> tuple:
        """A well's centre from the footprint's top-left corner (A1's side), mm."""
        return self.x0 + col * self.pitch_x, self.y0 + row * self.pitch_y

    def centre_xy(self, row: int, col: int) -> tuple:
        """A well's centre from the footprint's centre: (along the columns, across the rows), mm."""
        x, y = self.corner_xy(row, col)
        return x - self.footprint[0] / 2, y - self.footprint[1] / 2

    def problems(self) -> list:
        """Why this format cannot hold its vials inside the footprint (empty when it can)."""
        out = []
        r = self.vial.diameter / 2
        if self.vial.diameter > self.max_vial_diameter:
            out.append(
                f"{self.name}: its vial ({self.vial.diameter} mm) is wider than its wells take "
                f"({self.max_vial_diameter} mm)"
            )
        if self.pitch_x < self.vial.diameter or self.pitch_y < self.vial.diameter:
            out.append(f"{self.name}: neighbouring vials overlap")
        x1, y1 = self.corner_xy(self.rows - 1, self.cols - 1)
        if self.x0 - r < 0 or x1 + r > self.footprint[0]:
            out.append(
                f"{self.name}: its columns run outside the {self.footprint[0]} mm footprint"
            )
        if self.y0 - r < 0 or y1 + r > self.footprint[1]:
            out.append(
                f"{self.name}: its rows run outside the {self.footprint[1]} mm footprint"
            )
        return out


CRYOVIAL = VialType("cryovial 1.4 mL", 8.0, 45.0, (1.70, 1.90), (0.0, 0.5))
HPLC_VIAL = VialType("HPLC vial 2 mL, 12 x 32 mm", 11.6, 32.0, (4.0, 4.4), (0.0, 1.0))
TUBE_2ML = VialType("microcentrifuge tube 2 mL", 12.0, 48.0, (1.0, 1.2), (0.0, 1.0))
DRAM_8ML = VialType("sample vial 8 mL", 16.6, 61.0, (9.0, 10.0), (0.0, 4.0))
SCINT_20ML = VialType("scintillation vial 20 mL", 27.5, 61.0, (19.0, 21.0), (0.0, 10.0))
TUBE_50ML = VialType("centrifuge tube 50 mL", 29.0, 115.0, (12.0, 14.0), (0.0, 25.0))

RACK_FORMATS = {
    f.name: f
    for f in (
        RackFormat("sbs96", 8, 12, 9.0, 9.0, 8.5, CRYOVIAL, rack_height=24.0),
        RackFormat("sbs54", 6, 9, 13.5, 13.5, 12.0, HPLC_VIAL, rack_height=20.0),
        RackFormat("sbs48", 6, 8, 14.0, 14.0, 12.5, TUBE_2ML, rack_height=30.0),
        RackFormat("sbs24", 4, 6, 19.5, 19.5, 17.0, DRAM_8ML, rack_height=40.0),
        RackFormat("sbs12", 3, 4, 28.0, 28.0, 28.0, SCINT_20ML, rack_height=40.0),
        RackFormat("sbs6", 2, 3, 40.0, 40.0, 30.0, TUBE_50ML, rack_height=60.0),
    )
}
DEFAULT_FORMAT = "sbs96"


def rack_format(name: str) -> RackFormat:
    try:
        return RACK_FORMATS[str(name).lower()]
    except KeyError:
        raise ValueError(
            f"unknown rack type {name!r} (known: {', '.join(RACK_FORMATS)})"
        ) from None
