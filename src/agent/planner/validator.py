"""The validator: a WorkflowSpec against the cell and the deck as they are now. Plain code, no model.

The schema (spec.py) only guarantees that a spec is well formed: known steps, one comparison per rule, a
destination that fits its source. What the cell can do is not written in the agent; the validator reads the cell's
capability model (through the inventory) and checks the spec against it first:

  - every bay is a bay of the cell, and every row, column and well exists in the rack standing in its bay (the
    rack type the person said stands there);
  - every step is built on an operation the cell offers, and a step's field named like one of that operation's
    parameters (heat: celsius) is within the declared limits, in rules too;
  - a rule or route tests a value an earlier step of its process measures (a result its operation declares, or
    read), with a comparison that fits the value's declared type; no two vials go into the same well;
  - each vial fits where the plan sends it: the well of every station a step uses, and the destination racks
    (the vial is the source rack type's, its width against the widest each station or rack takes).

The deck is what the person said (`spec.racks`: each bay's rack type and, when they said it, which wells hold
vials, from the request or the window's rack panels): the cell cannot see its racks. Every bay a plan uses has to be
described. Where the vials were not described, every well the plan names is taken to hold one; a deck that differs
from what was said shows when the arm gets there (an empty grip, a collision) and fails the run there.

Then the deck, as described, what would go wrong on the hardware:

  errors (the plan cannot run)                     warnings (it can, but a person should know)
  - a source or destination bay has no rack        - some wells of a source row are empty: those are
  - a source row holds no vial at all                skipped
  - a destination well holds a vial the plan
    does not move away
  - two processes take the same vials, or put
    vials into the same destination wells
  - moves that form a cycle (a swap) without a
    free transit well for each cycle
  - a well a route may send a vial to is taken,
    or used by another vial of the plan

A destination well may hold a vial now if the plan moves that vial out: a chain (A1 -> B1 while B1 -> C1)
runs because Orca does not put a vial into a well until the vial there has been picked. A cycle (A1 -> H1
while H1 -> A1) cannot: one vial of it has to wait somewhere else first. The agent names those places
(`spec.transit`, wells the person said are free); the validator checks them and assigns one to each
cycle.

A process with routes decides each vial's destination while it runs, so every well a vial may end in (each
route's and the default) has to be free now and used by no other vial of the plan, unless it is the vial's own
well. That keeps vials with routes out of chains and swaps, whose order is fixed before the run.

`submit_workflow` runs it, so the model gets the errors back and can fix the plan before it is accepted. The
result also lists the moves of each process, which the compiler builds threads for: only wells that hold a
vial, so an empty well never stalls a run.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from controller.capabilities import Capabilities
from controller.errors import InvalidRequest

from ..inventory import Inventory
from .spec import DERIVED, Condition, WorkflowSpec

Place = tuple  # (bay, well)


@dataclass
class Report:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    vials: dict[str, list[str]] = field(
        default_factory=dict
    )  # process id -> the source wells it will move
    moves: dict[str, list[tuple]] = field(
        default_factory=dict
    )  # process id -> (source well, destination well)
    routes: dict[Place, Place] = field(
        default_factory=dict
    )  # source place -> the transit place it waits in
    candidates: dict[Place, list] = field(
        default_factory=dict
    )  # source place -> every place a route may send it
    racks: dict = field(
        default_factory=dict
    )  # bay -> the rack standing there (the cell's)

    @property
    def ok(self) -> bool:
        return not self.errors

    def text(self) -> str:
        lines = [f"error: {e}" for e in self.errors] + [
            f"warning: {w}" for w in self.warnings
        ]
        return "\n".join(lines) or "no problems found"


def validate(spec: WorkflowSpec, inventory: Inventory) -> Report:
    cell = Capabilities.from_dict(inventory.capabilities())
    types = cell.rack_types()
    report = Report(racks=cell.racks())  # the declared racks, until the person says
    said = {r.bay: r for r in spec.racks}
    _check_said(spec, report, types)
    if not report.ok:
        return report  # the checks below need a known rack in every bay
    for bay, r in said.items():
        report.racks[bay] = types[r.rack_type]

    def rack(bay: int) -> dict:
        """What the person said stands in `bay`: "occupied" is None when they did not say which wells hold vials."""
        r = said.get(bay)
        return {"present": r is not None, "occupied": None if r is None else r.wells}

    _check_cell(spec, cell, report)
    if not report.ok:
        return report  # the deck checks below need bays and wells that exist
    _check_fit(spec, cell, report)
    racks = report.racks

    taken_from: dict[
        Place, str
    ] = {}  # (bay, well) -> the process that takes the vial standing there
    placed_into: dict[
        Place, str
    ] = {}  # (bay, well) -> the process that puts a vial there
    clashes: dict[
        tuple, list
    ] = {}  # (what, bay, process, other process) -> the wells they share
    goes_to: dict[
        Place, Place
    ] = {}  # every move of the plan: source place -> destination place
    checked = []  # (process, its moves) for the destination check below

    for p in spec.processes:
        src, dst = p.source, p.destination
        if not rack(src.bay)["present"]:
            report.errors.append(
                f"{p.id}: bay {src.bay} has no rack to take vials from"
            )
            continue
        if not rack(dst.bay)["present"]:
            report.errors.append(f"{p.id}: bay {dst.bay} has no rack to put vials into")
            continue
        stated = rack(src.bay)["occupied"]
        # Vials nobody described: every well the process names is taken to hold one (an empty one shows as an
        # empty grip when the arm gets there).
        occupied = set(stated) if stated is not None else set(racks[src.bay].wells())

        vials = []
        for group, group_wells in src.groups(
            racks[src.bay]
        ):  # a row, a column, or the chosen wells
            here = [w for w in group_wells if w in occupied]
            if not here:
                report.errors.append(f"{p.id}: {group} of bay {src.bay} holds no vials")
            elif len(here) < len(group_wells):
                empty = [w for w in group_wells if w not in occupied]
                report.warnings.append(
                    f"{p.id}: {len(empty)} empty well(s) in {group} of bay {src.bay} "
                    f"will be skipped ({_short(empty)})"
                )
            vials += [w for w in here if w not in vials]
        report.vials[p.id] = vials
        moves = [
            (s, d) for s, d in p.pairs(racks[src.bay]) if s in vials
        ]  # an empty source well moves nothing
        report.moves[p.id] = moves
        checked.append((p, moves))

        for well, target in moves:
            if (src.bay, well) in taken_from:
                clashes.setdefault(
                    ("take the vials in", src.bay, p.id, taken_from[(src.bay, well)]),
                    [],
                ).append(well)
            taken_from.setdefault((src.bay, well), p.id)
            if (dst.bay, target) in placed_into:
                clashes.setdefault(
                    ("put vials into", dst.bay, p.id, placed_into[(dst.bay, target)]),
                    [],
                ).append(target)
            placed_into.setdefault((dst.bay, target), p.id)
            goes_to[(src.bay, well)] = (dst.bay, target)

    # A destination well must be free now, or hold a vial the plan moves out (or the very vial going there).
    for p, moves in checked:
        if p.routes:
            continue  # checked with its routes below
        dst_taken = set(rack(p.destination.bay)["occupied"] or ())
        blocked = [
            d
            for s, d in moves
            if d in dst_taken and (p.destination.bay, d) not in goes_to
        ]
        if blocked:
            report.errors.append(
                f"{p.id}: {len(blocked)} destination well(s) in bay {p.destination.bay} hold a "
                f"vial the plan does not move away ({_short(blocked)})"
            )

    for (what, bay, one, other), wells in clashes.items():
        report.errors.append(f"{one} and {other} both {what} bay {bay} {_short(wells)}")

    _check_routes(checked, report, rack, goes_to)
    _check_transit(spec, report, rack, goes_to)
    return report


def _check_cell(spec: WorkflowSpec, cell: Capabilities, report: Report) -> None:
    """The spec against what the cell declares: bays, racks, operations, parameters and measured values."""
    racks, errors = report.racks, report.errors
    bays = ", ".join(map(str, sorted(racks)))

    def has_bay(where: str, bay: int) -> bool:
        if bay not in racks:
            errors.append(f"{where}: the cell has no bay {bay} (bays {bays})")
        return bay in racks

    def wells_fit(where: str, bay: int, rows=None, columns=None, wells=()) -> None:
        rack = racks[bay]
        bad = [r for r in rows or "" if r not in rack.row_letters]
        bad += [str(c) for c in columns or () if c not in rack.columns]
        for w in wells or ():
            try:
                rack.parse(w)
            except ValueError:
                bad.append(w)
        if bad:
            errors.append(
                f"{where}: bay {bay} holds a {rack.name} rack (rows {rack.row_letters}, columns 1-{rack.cols}), "
                f"which has no {', '.join(bad)}"
            )

    instruments = {n for n, d in cell.devices.items() if d.role == "instrument"}
    for p in spec.processes:
        src = p.source
        ok = has_bay(p.id, src.bay)
        if ok:
            wells_fit(p.id, src.bay, src.rows, src.columns, src.wells)
        for name, dst in [("destination", p.destination)] + [
            (f"route {i}", r.then) for i, r in enumerate(p.routes)
        ]:
            if has_bay(f"{p.id} {name}", dst.bay) and ok:
                wells_fit(
                    f"{p.id} {name}",
                    dst.bay,
                    dst.rows,
                    dst.columns,
                    dst.wells if isinstance(dst.wells, list) else (),
                )
                if report.ok:
                    targets = [w for _, w in p.pairs(racks[src.bay], dst)]
                    wells_fit(f"{p.id} {name}", dst.bay, wells=sorted(set(targets)))
                    if len(set(targets)) < len(targets):
                        errors.append(
                            f"{p.id} {name}: two vials would go into the same destination well"
                        )

        measured: dict = {}  # value -> its type, from the steps so far
        for i, step in enumerate(p.steps):
            where = f"{p.id}: step {i} ({step.op})"
            op = cell.operations.get(step.op)
            if op is None or op.uses not in instruments:
                errors.append(f"{where}: no instrument of this cell offers {step.op}")
                continue
            for rule in step.rules:
                _check_condition(where + ": a rule", rule.when, measured, errors)
            for values in [step] + [
                r.then for r in step.rules if r.then != "skip"
            ]:  # the step as written, and as each rule changes it
                for param in op.params:
                    value = getattr(values, param.name, None)
                    if value is None:
                        continue
                    try:
                        param.check(step.op, value)
                    except InvalidRequest as exc:
                        errors.append(f"{where}: {exc}")
            measured.update({r.name: r.type for r in op.results})
            measured.update(
                {v: kind for v, (base, kind) in DERIVED.items() if base in measured}
            )
        for i, route in enumerate(p.routes):
            _check_condition(f"{p.id}: route {i}", route.when, measured, errors)

    for t in spec.transit:
        if has_bay(f"transit well {t.describe()}", t.bay):
            wells_fit(f"transit well {t.describe()}", t.bay, wells=[t.well])


def bays_used(spec: WorkflowSpec, with_stated: bool = True) -> list:
    """Every bay the spec names: sources, destinations, routes, transit wells and (`with_stated`) stated racks."""
    bays = []
    for p in spec.processes:
        bays += [p.source.bay, p.destination.bay] + [r.then.bay for r in p.routes]
    bays += [t.bay for t in spec.transit]
    if with_stated:
        bays += [r.bay for r in spec.racks]
    return list(dict.fromkeys(bays))


def _check_said(spec: WorkflowSpec, report: Report, types: dict) -> None:
    """Every bay the plan uses has a rack the person described (its type, and maybe which wells hold vials), and
    what they said makes sense: a rack type the cell knows, wells that rack has, one entry per bay."""
    errors, seen = report.errors, set()
    for said in spec.racks:
        where = f"bay {said.bay}"
        if said.bay in seen:
            errors.append(f"{where} is described twice in racks")
        seen.add(said.bay)
        if said.bay not in report.racks:
            errors.append(f"racks names {where}, which the cell does not have")
            continue
        if said.rack_type not in types:
            errors.append(
                f"{where}: {said.rack_type} is not a rack type the cell knows ({', '.join(types)})"
            )
            continue
        bad = []
        for w in said.wells or ():
            try:
                types[said.rack_type].parse(w)
            except ValueError:
                bad.append(w)
        if bad:
            errors.append(
                f"{where}: a {said.rack_type} rack has no well {', '.join(bad)}"
            )
    unsaid = [
        b
        for b in bays_used(spec, with_stated=False)
        if b in report.racks and b not in seen
    ]
    if unsaid:
        errors.append(
            f"nobody has said what stands in bay(s) {', '.join(map(str, unsaid))}: the cell cannot see its racks, "
            "so the person has to say (the rack type, and which wells hold vials)"
        )


def _check_fit(spec: WorkflowSpec, cell: Capabilities, report: Report) -> None:
    """Each process's vial (its source rack type's) fits every station its steps use and every rack it may end in."""
    stations = cell.deck.get("stations", {})
    for p in spec.processes:
        vial = report.racks[p.source.bay].vial
        what = f"a {vial.name} ({vial.diameter:g} mm, from bay {p.source.bay})"
        for i, step in enumerate(p.steps):
            op = cell.operations.get(step.op)
            device = cell.devices.get(op.uses) if op else None
            station = device.station if device else None
            widest = stations.get(station, {}).get("max_vial_diameter")
            if widest is not None and vial.diameter > widest:
                report.errors.append(
                    f"{p.id}: step {i} ({step.op}): {what} does not fit the {station}, which takes up to "
                    f"{widest:g} mm"
                )
        for dst in [p.destination] + [r.then for r in p.routes]:
            rack = report.racks[dst.bay]
            if vial.diameter > rack.max_vial_diameter:
                report.errors.append(
                    f"{p.id}: {what} does not fit bay {dst.bay}'s {rack.name} rack, whose wells take up to "
                    f"{rack.max_vial_diameter:g} mm"
                )


def _check_condition(where: str, when: Condition, measured: dict, errors: list) -> None:
    """A rule or route tests a value its process measures before it, with a comparison that fits its type."""
    if when.value not in measured:
        known = ", ".join(sorted(measured)) or "nothing yet"
        errors.append(
            f"{where} tests {when.value}, which no earlier step of the process measures (measured: {known})"
        )
        return
    misfit = when.fits(measured[when.value])
    if misfit:
        errors.append(f"{where}: {misfit}")


def _check_routes(
    checked: list, report: Report, rack, goes_to: dict[Place, Place]
) -> None:
    """Every place a vial with routes may end in: a rack there, free now, and nobody else's."""
    for p, moves in checked:
        if not p.routes:
            continue
        for dst in p.candidates():
            if not rack(dst.bay)["present"]:
                report.errors.append(
                    f"{p.id}: a route goes to bay {dst.bay}, which has no rack"
                )
        if not report.ok:
            return
        for well, _ in moves:
            source = (p.source.bay, well)
            report.candidates[source] = [
                p.target(report.racks[p.source.bay], well, dst)
                for dst in p.candidates()
            ]
    arriving = {
        dst: src for src, dst in goes_to.items()
    }  # place -> the vial whose default move ends there
    claimed: dict[
        Place, Place
    ] = {}  # place -> the vial (source place) that may end there
    for p, moves in checked:
        if not p.routes:
            continue
        taken, shared = [], []
        for well, _ in moves:
            source = (p.source.bay, well)
            for place in dict.fromkeys(report.candidates[source]):
                if place == source:
                    continue  # back to its own well: free once it has left
                someone_else = (
                    place in goes_to  # another vial's source
                    or arriving.get(place, source)
                    != source  # another vial's destination
                    or claimed.get(place, source) != source
                )  # another routed vial's option
                if place[1] in (rack(place[0])["occupied"] or ()):
                    taken.append(place)
                elif someone_else:
                    shared.append(place)
                claimed.setdefault(place, source)
        if taken:
            report.errors.append(
                f"{p.id}: {len(taken)} well(s) a vial may be sent to hold a vial "
                f"({_short([f'bay {b} {w}' for b, w in taken])}); a vial with routes needs free wells"
            )
        if shared:
            report.errors.append(
                f"{p.id}: {len(shared)} well(s) a vial may be sent to are used by other vials of the "
                f"plan ({_short([f'bay {b} {w}' for b, w in shared])})"
            )


def cycles(goes_to: dict[Place, Place]) -> list[list[Place]]:
    """The moves that form cycles: [[A1, H1], ...] for A1 -> H1 and H1 -> A1. Every place has at most one move
    out and one in, so following the moves from a place either ends at a free well (a chain) or comes back."""
    found, seen = [], set()
    for start in goes_to:
        if start in seen:
            continue
        path, here = [], start
        while here in goes_to and here not in seen and here not in path:
            path.append(here)
            here = goes_to[here]
        if here in path:  # came back: the part from `here` on is a cycle
            loop = path[path.index(here) :]
            if len(loop) > 1:  # a vial put back into its own well is no cycle
                found.append(loop)
        seen.update(path)
    return found


def _check_transit(
    spec: WorkflowSpec, report: Report, rack, goes_to: dict[Place, Place]
) -> None:
    used = (
        set(goes_to)
        | set(goes_to.values())
        | {place for options in report.candidates.values() for place in options}
    )
    free = []
    for t in spec.transit:
        place = (t.bay, t.well)
        if not rack(t.bay)["present"]:
            report.errors.append(
                f"transit well {t.describe()}: bay {t.bay} has no rack"
            )
        elif place in used:
            report.errors.append(
                f"transit well {t.describe()} is a source or destination of the plan; pick a well "
                f"the plan does not use"
            )
        elif t.well in (rack(t.bay)["occupied"] or ()):
            report.errors.append(
                f"transit well {t.describe()} holds a vial; pick a free well"
            )
        elif place in free:
            report.errors.append(f"transit well {t.describe()} is listed twice")
        else:
            free.append(place)

    loops = cycles(goes_to)
    if len(loops) > len(spec.transit):
        shown = "; ".join(
            " -> ".join(f"bay {b} {w}" for b, w in loop) + " -> back"
            for loop in loops[:3]
        )
        more = f" and {len(loops) - 3} more" if len(loops) > 3 else ""
        report.errors.append(
            f"{len(loops)} set(s) of moves form a cycle ({shown}{more}): each needs a free "
            f"transit well where one vial waits; add {len(loops) - len(spec.transit)} more to "
            f"transit, wells the person said are free that the plan does not use"
        )
        return
    if report.ok:
        for loop, place in zip(loops, free):
            report.routes[loop[0]] = place
        unused = len(free) - len(loops)
        if unused > 0:
            report.warnings.append(
                f"{unused} transit well(s) not needed: no cycle uses them"
            )


def _short(wells: list[str], show: int = 6) -> str:
    return ", ".join(wells[:show]) + (
        f" and {len(wells) - show} more" if len(wells) > show else ""
    )
