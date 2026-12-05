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
    work_z: float  # height to go down to here (a station's depends on the vial: `Workcell` works it out)
    docks: bool = False  # True for wells where the vial stays in the gripper while the device works
    rack: RackType | None = None  # a rack well's: the rack standing in its bay


@dataclass(frozen=True)
class Bay:
    """A fixed place on the deck for a rack: where it is and which way it faces. `rack` is the rack the cell
    declares standing there by default; what stands there now is the `Workcell`'s (`racks`)."""

    centre: tuple
    col_dir: tuple  # unit vector from column 1 toward the last column
    row_dir: tuple  # unit vector from row A toward the last row
    rack: RackType

    def well_xy(self, well: str, rack: RackType | None = None) -> tuple:
        return (rack or self.rack).well_xy(
            self.centre, self.col_dir, self.row_dir, well
        )


@dataclass(frozen=True)
class Station:
    xy: tuple
    use: str = "set_down"  # "set_down": the vial is released there; "dock": it stays in the gripper
    max_vial_diameter: float = 30.0  # the widest vial its well takes, mm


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
        grip_depth: float = 25.0,
        clearance_margin: float = 25.0,
        max_z: float = 300.0,
    ):
        """`grip_depth`: the fingers close this far below a vial's top; `clearance_margin`: travel keeps the
        lowest point (gripper or carried vial) this far above the tallest thing on the deck; `max_z`: the
        highest the arm reaches."""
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
        self.station_limits = {
            name: float(s.max_vial_diameter) for name, s in stations.items()
        }  # name -> the widest vial its well takes
        self.grip_depth, self.clearance_margin, self.max_z = (
            float(grip_depth),
            float(clearance_margin),
            float(max_z),
        )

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

    def rack_in(self, bay: int, racks: dict | None = None) -> RackType:
        """The rack standing in `bay`: from `racks` (bay -> rack, what stands there now), else the declared one.
        ValueError for a bay with no rack."""
        b = self.bay(bay)
        if racks is None or bay not in racks:
            return b.rack
        if racks[bay] is None:
            raise ValueError(f"bay {bay} has no rack")
        return racks[bay]

    def well_xy(self, bay: int, well: str, racks: dict | None = None) -> tuple:
        return self.bay(bay).well_xy(well, self.rack_in(bay, racks))

    def wells(self, bay: int, racks: dict | None = None) -> list:
        """Every well of the rack in a bay, column by column (the order a rack is usually worked through)."""
        return self.rack_in(bay, racks).wells()

    def check_well(self, bay: int, well: str, racks: dict | None = None) -> str:
        self.rack_in(bay, racks).parse(well)
        return well.strip().upper()

    def well(self, bay: int, well: str, racks: dict | None = None) -> Target:
        """A rack well; its work height grips the rack's vial `grip_depth` below its top."""
        rack = self.rack_in(bay, racks)
        well = self.check_well(bay, well, racks)
        return Target(
            f"bay {bay} {well}",
            "well",
            self.well_xy(bay, well, racks),
            rack.vial_top - self.grip_depth,
            rack=rack,
        )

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

    def resolve(self, words, racks: dict | None = None) -> Target:
        """Turn what a person types into a target: 'scanner' | 'home' | '3 A1' | 'bay 3 A1' | 'x y'. `racks`: the
        rack standing in each bay now (bay -> RackType or None); the declared ones where it says nothing."""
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
            return self.well(int(first), words[1], racks)
        if len(words) >= 2:
            return Target(
                "point", "point", (float(words[0]), float(words[1])), self.grip_z
            )
        raise ValueError(f"unknown place {' '.join(words)!r}")
