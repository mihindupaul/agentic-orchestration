"""Labware moves: what a person means ("pick the vial in bay 3, A1") turned into arm commands, for any cell.

The devices are deliberately simple: the arm moves to x, y, z and opens or closes its gripper, the
instruments read or heat whatever is in front of them. Everything that needs to know the deck lives
here, on the controller side: where bays and stations are (`Deck`), which rack stands in each bay now
(`racks`, set through `set_rack` with what the plan says), which height to work at for the vial in hand, how high to travel over
what stands on the deck, and the sequence of moves that makes a pick or a place safe. What a cell's instruments do is the cell's own
(`cells/<cell>/operations.py`); `Workcell.run` calls those.

    cell = await Workcell.connect("192.168.64.4")
    await cell.enable()
    await cell.pick("3 A1")
    await cell.place("scanner")       # sets the vial down in the scanner's well
    code = (await cell.run("scan"))["code"]
"""

from __future__ import annotations

from .deck import Deck, Target
from .devices import Devices
from .errors import GripperEmpty, InvalidRequest, OperationError, VialLost
from .labware import RACK_TYPES, RackType, VialType, rack_type

# the top of the tallest rack the cell knows, with its vials: what a bay nobody has stated may hold
TALLEST_RACK_TOP = max(max(r.rack_height, r.vial_top) for r in RACK_TYPES.values())


def where_words(where) -> list:
    """A place as the words `Deck.resolve` reads: '3 A1', ['3', 'A1'], {'bay': 3, 'well': 'A1'} or
    {'station': 'scanner'}."""
    if isinstance(where, dict):
        if "station" in where:
            return [str(where["station"])]
        if "bay" in where and "well" in where:
            return [str(where["bay"]), str(where["well"])]
        raise InvalidRequest(f"cannot read a place from {where!r}")
    if isinstance(where, (list, tuple)):
        return [str(w) for w in where]
    if isinstance(where, str) and where.strip():
        return where.split()
    raise InvalidRequest('missing \'where\', e.g. "3 A1" or "scanner"')


class Workcell:
    def __init__(self, devices: Devices, deck: Deck):
        self.dev, self.deck = devices, deck
        self.arm = devices.arm
        self.at: Target | None = None  # last place the arm was sent to
        self.xy: tuple | None = (
            None  # last commanded position; None when unknown (after an error)
        )
        self.z: float | None = None
        # What stands where now. `racks` is the one place that says which rack is in each bay (None: no rack);
        # it starts as the deck declares and changes only through `set_rack`: the person running a plan says what
        # stands where (the deck cannot see its vials), and a deck that differs shows when the arm gets there. `held` is the vial in the gripper, `in_station` what was set down in each station.
        self.racks: dict = {n: b.rack for n, b in deck.bays.items()}
        # The bays whose rack someone has stated (set_rack). The others keep the deck's declared rack for their
        # addresses, but nobody has said what stands there, so travel clears the tallest rack the cell knows.
        self.stated: set = set()
        self.held: VialType | None = None
        self.in_station: dict = {}

    @classmethod
    async def connect(
        cls, host: str, ports: dict | None = None, deck: Deck | None = None, trace=None
    ) -> "Workcell":
        return cls(await Devices(host, ports, trace).connect(), deck or Deck.default())

    async def close(self) -> None:
        await self.dev.close()

    def target(self, where) -> Target:
        return (
            where if isinstance(where, Target) else self.deck.resolve(where, self.racks)
        )

    # ------------------------------------------------------------ the deck now
    def set_rack(self, bay: int, rack: str | RackType | None) -> None:
        """Say which rack stands in `bay` now (a rack type, its name, or None for no rack)."""
        self.deck.bay(bay)
        self.racks[bay] = (
            rack if rack is None or isinstance(rack, RackType) else rack_type(rack)
        )
        self.stated.add(bay)

    def tallest_top(self) -> float:
        """The top of the tallest thing that may stand on the deck: every rack with its vials (whether or not a
        well is filled), and the vials set down in the stations. A bay nobody has stated may hold any rack the
        cell knows (the deck cannot see), so it counts as the tallest of them: a plan that leaves out a bay of
        tall tubes makes the arm travel higher, not hit them."""
        tops = [0.0]
        for bay, rack in self.racks.items():
            if bay not in self.stated:
                tops.append(TALLEST_RACK_TOP)
            elif rack is not None:
                tops.append(max(rack.rack_height, rack.vial_top))
        tops += [v.length for v in self.in_station.values()]
        return max(tops)

    def hang(self, vial: VialType | None = None) -> float:
        """How far a vial (default: the one held) reaches below the gripper tip when gripped."""
        vial = vial or self.held
        return 0.0 if vial is None else vial.length - self.deck.grip_depth

    def travel_z(self, vial: VialType | None = None) -> float:
        """The height to travel at: the carried vial (default: the one held) clears the tallest thing on the
        deck. InvalidRequest when that is above what the arm reaches."""
        vial = vial or self.held
        z = max(
            self.deck.safe_z,
            self.tallest_top() + self.deck.clearance_margin + self.hang(vial),
        )
        if z > self.deck.max_z:
            what = f"a {vial.name}" if vial else "the gripper"
            raise InvalidRequest(
                f"carrying {what} over the deck needs {z:g} mm of height; the arm reaches {self.deck.max_z:g}"
            )
        return z

    def work_z(self, t: Target, vial: VialType | None) -> float:
        """How low to go at `t` for `vial`: a rack well's from its rack; a station's so the vial stands on the deck
        (its top `grip_depth` above the tip)."""
        if t.kind == "station" and not t.docks and vial is not None:
            return vial.length - self.deck.grip_depth
        return t.work_z

    def forget_position(self) -> None:
        """Call after a failed command: the arm may have stopped anywhere, so lift before the next move."""
        self.xy = self.z = None

    async def _read_pose(self) -> None:
        x, y, z, _r = await self.arm.pose()
        self.xy, self.z = (x, y), z

    # ------------------------------------------------------------------ arm
    async def enable(self) -> None:
        await self.arm.enable()
        await self._read_pose()

    async def home_from_anywhere(self) -> Target:
        """Go home from wherever the arm stands, without trusting what is said about the deck: rise to the highest
        the arm reaches, travel there, then come down. For the start, before anyone has said what stands where,
        and after a fault, when the arm may have stopped anywhere."""
        await self._read_pose()
        top = self.deck.max_z
        await self.arm.move(*self.xy, top)
        await self.arm.move(*self.deck.home[:2], top)
        await self.arm.sync()
        self.xy, self.z = tuple(self.deck.home[:2]), top
        return await self.go("home")

    async def go(self, where) -> Target:
        """Lift where we are, travel at the height that clears the deck, wait until there."""
        t = self.target(where)
        safe = self.travel_z()
        if self.xy is None:
            await self._read_pose()
        if t.xy != self.xy or self.z != safe:
            if self.z != safe:
                await self.arm.move(*self.xy, safe)
            await self.arm.move(*t.xy, safe)
            await self.arm.sync()
        self.at, self.xy, self.z = t, t.xy, safe
        return t

    async def _to_z(self, z: float) -> None:
        if self.xy is None:
            await self._read_pose()
        if z != self.z:
            await self.arm.move(*self.xy, z)
            await self.arm.sync()
            self.z = z

    async def down(self) -> None:
        """Lower to the working height of the current place for the vial in hand, or the one standing there."""
        if self.at is None:
            raise OperationError("move somewhere first")
        await self._to_z(self.work_z(self.at, self.held or self._vial_at(self.at)))

    async def up(self) -> None:
        await self._to_z(self.travel_z())

    def _vial_at(self, t: Target) -> VialType | None:
        """The vial that stands at `t`: a rack well's is its rack's, a station's the one set down there (the
        default rack's vial when the controller did not set it down itself)."""
        if t.rack is not None:
            return t.rack.vial
        if t.kind == "station":
            return self.in_station.get(
                t.name, self.deck.bays[min(self.deck.bays)].rack.vial
            )
        return None

    def _check_fits(self, t: Target, vial: VialType) -> None:
        """InvalidRequest when `vial` does not fit the well at `t`."""
        if t.kind == "station":
            widest = self.deck.station_limits.get(t.name, 0.0)
            if vial.diameter > widest:
                raise InvalidRequest(
                    f"a {vial.name} ({vial.diameter:g} mm) does not fit the {t.name}, which takes up to {widest:g} mm"
                )
        elif t.rack is not None and vial.diameter > t.rack.max_vial_diameter:
            raise InvalidRequest(
                f"a {vial.name} ({vial.diameter:g} mm) does not fit {t.name}, a {t.rack.name} well "
                f"(up to {t.rack.max_vial_diameter:g} mm)"
            )

    async def grip(self) -> bool:
        """Close the gripper; True when it holds a vial."""
        await self.arm.grip(True)
        await self.arm.sync()
        return await self.arm.holding()

    async def release(self) -> None:
        await self.arm.grip(False)
        await self.arm.sync()

    async def holding(self) -> bool:
        return await self.arm.holding()

    # ---------------------------------------------------------------- vials
    async def pick(self, where) -> Target:
        """Take a vial: from a rack well or the balance pan (open, lower, grip, check, lift), or lift the
        vial that is docked in a scanner or heater well."""
        t = self.target(where)
        if t.docks:
            if self.at != t:
                await self.go(t)
            await self.up()
            if not await self.arm.holding():
                raise VialLost(
                    f"no vial in the gripper after lifting out of the {t.name}"
                )
            return t
        if await self.arm.holding():
            raise OperationError("already holding a vial")
        vial = self._vial_at(t)
        self.travel_z(vial)  # refused before moving if the arm cannot carry it
        await self.go(t)
        await self.arm.grip(False)
        await self._to_z(self.work_z(t, vial))
        held = await self.grip()
        if held:
            self.held = vial
            self.in_station.pop(t.name, None)
        await self.up()
        if not held:
            raise GripperEmpty(f"no vial picked at {t.name}")
        if not await self.arm.holding():
            self.held = None
            raise VialLost(f"vial slipped out while lifting from {t.name}")
        return t

    async def place(self, where) -> Target:
        """Put the held vial into a rack well or onto the balance and let go; in a scanner or heater well,
        lower it in and keep holding it so the device can work on it."""
        t = self.target(where)
        if not await self.arm.holding():
            raise OperationError("not holding a vial")
        vial = self.held or self._vial_at(t)
        self._check_fits(t, vial)  # refused before moving
        await self.go(t)
        await self._to_z(self.work_z(t, vial))
        if t.docks:
            return t
        await self.release()
        self.held = None
        if t.kind == "station":
            self.in_station[t.name] = vial
        await self.up()
        return t

    # ---------------------------------------------------------- the cell's operations
    async def run(self, name: str, **args) -> dict:
        """Run the cell's operation `name` (`cells/<cell>/operations.py`) straight on the devices, without the
        controller's locks, fault latch or argument checks: for the shell and tests. The service is `Controller`."""
        return await self.dev.cell.operation(name)(self, **args)
