"""Shared physical state: racks, vials, the balance pan, the heater well and whatever the gripper holds."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Optional

from stdnum import luhn

from .config import Layout
from .racks import DEFAULT_FORMAT, LETTERS, RackFormat, VialType, rack_format


def well_name(row: int, col: int) -> str:
    return f"{LETTERS[row]}{col + 1}"


def vial_code(seed: int, rack: str, well: str) -> str:
    """The code printed on a vial: 10 random digits and a Luhn check digit (e.g. 29422283647), as sample tubes
    carry. Random, but decided by the simulator's seed and where the vial was loaded (rack barcode and well), so
    the same deck always gets the same codes, whatever order its racks are loaded in."""
    body = f"{random.Random(f'{seed}:{rack}:{well}').randrange(10**10):010d}"
    return body + luhn.calc_check_digit(body)


@dataclass
class Vial:
    vid: (
        str  # its identity: the rack barcode and well it was loaded in, e.g. RACK003-A1
    )
    barcode: str  # the code printed on it (vial_code), what the code reader reads
    empty_g: float
    content_g: float = 0.0
    peak_c: Optional[float] = (
        None  # hottest the vial has been in the heater well, None if never heated
    )
    code_quality: float = 1.0  # below 0.5 the scanner cannot read it
    cap: str = (
        "blue"  # cap colour, for the 3D view only (see CAP_COLORS in the ROS scene)
    )
    kind: VialType = field(default=None, compare=False)  # its size (diameter, length)

    def __post_init__(self):
        if self.kind is None:
            self.kind = rack_format(DEFAULT_FORMAT).vial

    @property
    def gross_g(self) -> float:
        return self.empty_g + self.content_g


@dataclass
class Rack:
    slot: int
    phi_deg: float
    cx: float
    cy: float
    barcode: str = ""
    present: bool = False
    wells: dict = field(default_factory=dict)  # (row, col) -> Vial
    format: RackFormat = field(default_factory=lambda: rack_format(DEFAULT_FORMAT))

    def axes(self):
        p = math.radians(self.phi_deg)
        e_long = (math.sin(p), math.cos(p))  # long side points radially
        e_short = (math.cos(p), -math.sin(p))
        return e_long, e_short


class World:
    def __init__(self, layout: Layout, clock, seed: int = 1):
        self.layout = layout
        self.clock = clock
        self.seed = seed
        self.rng = random.Random(seed)
        self.racks = {}
        for slot, (cx, cy, phi) in layout.rack_bays.items():
            self.racks[slot] = Rack(slot, phi, cx, cy)
        self.pan: Optional[Vial] = None
        self.pan_since: float = 0.0  # sim time the pan load last changed
        # Vials set down in a station well (the arm is free meanwhile). The balance pan is `pan`.
        self.in_well: dict = {"scanner": None, "heater": None}
        # Where each station's vial's bottom was when the gripper let it go, so a view draws it exactly where
        # the gripper left it.
        self.set_down_bottom: dict = {"scanner": 0.0, "heater": 0.0, "balance": 0.0}
        self.held: Optional[Vial] = None
        self.held_offset: float = (
            0.0  # how far the held vial's top is above the gripper tip
        )
        self.events: list = []

    # ---------------------------------------------------------------- logging
    def log(self, kind: str, **info) -> None:
        self.events.append({"t": round(self.clock.now(), 3), "event": kind, **info})

    # ------------------------------------------------------------------ racks
    def well_xy(self, rack: Rack, row: int, col: int) -> tuple:
        along, across = rack.format.centre_xy(row, col)
        e_l, e_s = rack.axes()
        return (
            rack.cx + along * e_l[0] + across * e_s[0],
            rack.cy + along * e_l[1] + across * e_s[1],
        )

    def load_rack(
        self,
        slot: int,
        barcode: str,
        fill=1.0,
        content_g=None,
        cap: str = "blue",
        rack_type: str = DEFAULT_FORMAT,
        count: int | None = None,
    ) -> None:
        """Operator places a rack of `rack_type` (racks.py) holding its vials. Which wells: `count` vials
        (filled column by column), or `fill`, a fraction of the wells or a list of well names. `cap` is the cap
        colour of its vials."""
        rack = self.racks[slot]
        fmt = rack_format(rack_type)
        order = [(r, c) for c in range(fmt.cols) for r in range(fmt.rows)]
        if count is not None:
            if not 0 <= int(count) <= fmt.size:
                raise ValueError(
                    f"a {fmt.name} rack holds 0..{fmt.size} vials, not {count}"
                )
            coords = order[: int(count)]
        elif isinstance(fill, (list, tuple)):
            coords = sorted({fmt.parse(w) for w in fill}, key=order.index)
        else:
            coords = order[: round(fmt.size * float(fill))]
        rack.barcode, rack.present, rack.wells, rack.format = barcode, True, {}, fmt
        vial = fmt.vial
        for r, c in coords:
            well = well_name(r, c)
            rack.wells[(r, c)] = Vial(
                vid=f"{barcode}-{well}",  # the vial's identity in the events: where it was loaded
                barcode=vial_code(
                    self.seed, barcode, well
                ),  # what the code reader reads
                empty_g=round(self.rng.uniform(*vial.empty_g), 5),
                content_g=round(
                    content_g
                    if content_g is not None
                    else self.rng.uniform(*vial.content_g),
                    5,
                ),
                cap=cap,
                kind=vial,
            )
        self.log(
            "rack_loaded",
            slot=slot,
            barcode=barcode,
            rack_type=fmt.name,
            vials=len(rack.wells),
        )

    def clear(self) -> None:
        """Every rack removed, nothing in the gripper, on the pan or in a station well; the vial weights start
        from the same random sequence again, so a reloaded deck gets the same vials."""
        for slot in self.racks:
            (
                self.racks[slot].present,
                self.racks[slot].barcode,
                self.racks[slot].wells,
            ) = False, "", {}
        self.held = self.pan = None
        self.held_offset = 0.0
        self.in_well = {"scanner": None, "heater": None}
        self.set_down_bottom = {"scanner": 0.0, "heater": 0.0, "balance": 0.0}
        self.rng = random.Random(self.seed)
        self.log("world_cleared")

    def remove_rack(self, slot: int) -> None:
        rack = self.racks[slot]
        rack.present, rack.wells = False, {}
        self.log("rack_removed", slot=slot)

    def locate(self, x: float, y: float):
        """Return ('well', rack, row, col) if (x, y) is within tolerance of a well of a present rack,
        ('rack', rack) if inside a rack footprint but not on a well, else None."""
        tol = self.layout.xy_tol
        for rack in self.racks.values():
            if not rack.present:
                continue
            for r in range(rack.format.rows):
                for c in range(rack.format.cols):
                    wx, wy = self.well_xy(rack, r, c)
                    if math.hypot(x - wx, y - wy) <= tol:
                        return ("well", rack, r, c)
            e_l, e_s = rack.axes()
            dx, dy = x - rack.cx, y - rack.cy
            along = dx * e_l[0] + dy * e_l[1]
            across = dx * e_s[0] + dy * e_s[1]
            if (
                abs(along) <= self.layout.rack_len / 2
                and abs(across) <= self.layout.rack_wid / 2
            ):
                return ("rack", rack)
        return None

    # --------------------------------------------------------------- stations
    def station_at(self, x: float, y: float) -> Optional[str]:
        for name in self.layout.stations:
            sx, sy = self.layout.station_xy(name)
            if math.hypot(x - sx, y - sy) <= self.layout.xy_tol:
                return name
        return None

    def docked(self, pose, station: str) -> bool:
        """True when the gripper holds a vial down inside the named station's well."""
        x, y, z, _ = pose
        if station == "balance":
            return False
        return (
            self.held is not None
            and z <= self.layout.dock_z_max
            and self.station_at(x, y) == station
        )

    # ---------------------------------------------------------- gripper logic
    def held_hang(self) -> float:
        """How far the held vial reaches below the gripper tip (0 with nothing held)."""
        return 0.0 if self.held is None else self.held.kind.length - self.held_offset

    def tallest_top(self) -> float:
        """The top of the tallest thing standing on the deck: a rack, a vial in a rack, a station or its vial."""
        tops = [0.0]
        for rack in self.racks.values():
            if rack.present:
                tops.append(rack.format.rack_height)
                tops += [
                    rack.format.seat_z + v.kind.length for v in rack.wells.values()
                ]
        for vial in (self.pan, *self.in_well.values()):
            if vial is not None:
                tops.append(vial.kind.length)  # station vials stand on the deck
        return max(tops)

    def vial_under(self, x: float, y: float):
        """(where, vial, seat z) for the vial standing at (x, y): the balance pan, a station well or a rack well;
        None when there is none. `where` is "balance", the station's name, or (rack, row, col)."""
        station = self.station_at(x, y)
        if station == "balance":
            return ("balance", self.pan, 0.0) if self.pan is not None else None
        if station in self.in_well:
            vial = self.in_well[station]
            return (station, vial, 0.0) if vial is not None else None
        hit = self.locate(x, y)
        if hit and hit[0] == "well":
            _, rack, r, c = hit
            vial = rack.wells.get((r, c))
            if vial is not None:
                return ((rack, r, c), vial, rack.format.seat_z)
        return None

    def grip(self, pose) -> str:
        """Close the fingers: they take the vial below if the tip is down around it (at most `grip_above_top`
        above its top)."""
        x, y, z, _ = pose
        if self.held is not None:
            return "already_holding"
        found = self.vial_under(x, y)
        if found is None:
            return "closed_empty"
        where, vial, seat = found
        top = seat + vial.kind.length
        if z > top + self.layout.grip_above_top:
            return "closed_empty"
        if where == "balance":
            self.pan, self.pan_since, src = None, self.clock.now(), "balance"
        elif isinstance(where, str):
            self.in_well[where], src = None, where
        else:
            rack, r, c = where
            del rack.wells[(r, c)]
            src = f"rack{rack.slot}:{well_name(r, c)}"
        self.held, self.held_offset = vial, top - z
        self.log("pick", src=src, vial=vial.vid)
        return "gripped"

    def release(self, pose) -> str:
        """Open the fingers. The vial lands upright in a free well, station or pan that takes it when its bottom
        is at most `place_drop_max` above where it stands; otherwise it drops."""
        x, y, z, _ = pose
        v = self.held
        if v is None:
            return "nothing_held"
        bottom = z - self.held_hang()
        upright = bottom <= self.layout.place_drop_max  # seats are all on the deck
        station = self.station_at(x, y)
        fits = v.kind.diameter <= self.layout.station_max_vial_d.get(station, 0.0)
        if upright and fits and station == "balance" and self.pan is None:
            self.pan, self.held, self.set_down_bottom["balance"] = v, None, bottom
            self.pan_since = self.clock.now()
            self.log("place", dst="balance", vial=v.vid)
            return "placed_balance"
        if (
            upright
            and fits
            and station in self.in_well
            and self.in_well[station] is None
        ):
            self.in_well[station], self.held = v, None
            self.set_down_bottom[station] = bottom
            self.log("place", dst=station, vial=v.vid)
            return f"placed_{station}"
        hit = self.locate(x, y)
        if upright and hit and hit[0] == "well":
            _, rack, r, c = hit
            if (
                r,
                c,
            ) not in rack.wells and v.kind.diameter <= rack.format.max_vial_diameter:
                rack.wells[(r, c)] = v
                self.held = None
                self.log("place", dst=f"rack{rack.slot}:{well_name(r, c)}", vial=v.vid)
                return "placed_rack"
        self.held = None
        self.log("vial_dropped", vial=v.vid, at=[round(x, 1), round(y, 1), round(z, 1)])
        return "dropped"

    @property
    def in_heater(self) -> Optional[Vial]:
        return self.in_well["heater"]

    def vial_at(self, station: str, pose) -> Optional[Vial]:
        """The vial in a station well: set down in it, or held down in it by the gripper."""
        if self.in_well.get(station) is not None:
            return self.in_well[station]
        return self.held if self.docked(pose, station) else None

    def lose_held(self, reason: str) -> None:
        if self.held is not None:
            self.log("vial_dropped", vial=self.held.vid, reason=reason)
            self.held = None

    # --------------------------------------------------------------- snapshot
    def snapshot(self) -> dict:
        return {
            "racks": {
                s: {
                    "present": r.present,
                    "barcode": r.barcode,
                    "rack_type": r.format.name,
                    "vials": len(r.wells),
                }
                for s, r in self.racks.items()
            },
            "balance_pan": self.pan.vid if self.pan else None,
            "scanner_well": self.in_well["scanner"].vid
            if self.in_well["scanner"]
            else None,
            "heater_well": self.in_well["heater"].vid
            if self.in_well["heater"]
            else None,
            "held": self.held.vid if self.held else None,
        }
