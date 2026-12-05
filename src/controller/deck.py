"""The deck: where every bay, well and station is, in arm coordinates.

This is where labware addresses ("bay 3, well A1", "scanner") become physical coordinates. The devices
know nothing about bays or wells: the arm only takes x, y, z. A deck is declared in code, like the devices and
operations (each cell declares its own: `cells/<cell>/deck.py`); on a real cell its numbers would be taught or
calibrated.
"""

from __future__ import annotations

from dataclasses import dataclass

from .labware import RackType


@dataclass(frozen=True)
class Target:
    """A resolved place on the deck: a name for people, coordinates for the arm."""

    name: str  # "bay 3 A1", "scanner", "home", "point"
    kind: str  # "well", "station", "home" or "point"
    xy: tuple
    work_z: float  # height to go down to here
    docks: bool = False  # True for wells where the vial stays in the gripper while the device works


@dataclass(frozen=True)
class Bay:
    """A fixed place on the deck for a rack: where it is and which way it faces. The rack standing there is
    labware (`labware.py`); every bay holds the same one until a plan names its racks."""

    centre: tuple
    col_dir: tuple  # unit vector from column 1 toward the last column
    row_dir: tuple  # unit vector from row A toward the last row
    rack: RackType

    def well_xy(self, well: str) -> tuple:
        return self.rack.well_xy(self.centre, self.col_dir, self.row_dir, well)


@dataclass(frozen=True)
class Station:
    xy: tuple
    use: str = "set_down"  # "set_down": the vial is released there; "dock": it stays in the gripper


class Deck:
    """Millimetres, origin at the arm base, +X operator's left, +Y toward the operator, Z up from the deck."""

    def __init__(
        self,
        *,
        name: str,
        safe_z: float,
        grip_z: float,
        dock_z: float,
        home: tuple,
        bays: dict,
        stations: dict,
    ):
        self.name = name
        self.safe_z, self.grip_z, self.dock_z = (
            float(safe_z),
            float(grip_z),
            float(dock_z),
        )
        self.home = tuple(float(v) for v in home)
        self.bays = {int(n): b for n, b in bays.items()}  # number -> Bay
        self.stations = {name: tuple(s.xy) for name, s in stations.items()}
        self.docking = {name for name, s in stations.items() if s.use == "dock"}

    @classmethod
    def default(cls) -> "Deck":
        """The deck of the cell this controller runs (`cells.DEFAULT`)."""
        from .cells import DEFAULT

        return DEFAULT.deck

    # ----------------------------------------------------------- addressing
    def bay(self, number: int) -> Bay:
        if number not in self.bays:
            raise ValueError(
                f"no bay {number} on this deck (bays {min(self.bays)}-{max(self.bays)})"
            )
        return self.bays[number]

    def well_xy(self, bay: int, well: str) -> tuple:
        return self.bay(bay).well_xy(well)

    def wells(self, bay: int) -> list:
        """Every well of the rack in a bay, column by column (the order a rack is usually worked through)."""
        return self.bay(bay).rack.wells()

    def check_well(self, bay: int, well: str) -> str:
        self.bay(bay).rack.parse(well)
        return well.strip().upper()

    def well(self, bay: int, well: str) -> Target:
        well = self.check_well(bay, well)
        return Target(f"bay {bay} {well}", "well", self.well_xy(bay, well), self.grip_z)

    def station(self, name: str) -> Target:
        if name not in self.stations:
            raise ValueError(f"no station {name!r} (have {', '.join(self.stations)})")
        docks = name in self.docking
        return Target(
            name,
            "station",
            self.stations[name],
            self.dock_z if docks else self.grip_z,
            docks,
        )

    def resolve(self, words) -> Target:
        """Turn what a person types into a target: 'scanner' | 'home' | '3 A1' | 'bay 3 A1' | 'x y'."""
        words = words.split() if isinstance(words, str) else list(words)
        if words and words[0].lower() == "bay":
            words = words[1:]
        if not words:
            raise ValueError("where to? e.g. scanner, home, 3 A1, or x y")
        first = words[0].lower()
        if first in self.stations:
            return self.station(first)
        if first == "home":
            return Target("home", "home", self.home[:2], self.home[2])
        if len(words) >= 2 and first.isdigit() and words[1][:1].isalpha():
            return self.well(int(first), words[1])
        if len(words) >= 2:
            return Target(
                "point", "point", (float(words[0]), float(words[1])), self.grip_z
            )
        raise ValueError(f"unknown place {' '.join(words)!r}")
