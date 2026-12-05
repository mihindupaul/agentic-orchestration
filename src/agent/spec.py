"""The workflow spec: the structured process the planning agent must produce.

The agent never writes code. It describes *what* should happen as data, using only the building blocks
defined here. Later steps check the spec against the live cell (validator), turn it into an Orca workflow
(compiler) and run it after a person approves it.

    {
      "version": 1,
      "name": "rows_C_to_F",
      "processes": [
        {"id": "scan_weigh",
         "source": {"bay": 3, "rows": "CE"},
         "steps": [{"op": "scan", "tries": 3}, {"op": "weigh"}],
         "destination": {"bay": 8}},                        # the same wells of bay 8
        {"id": "heat",
         "source": {"bay": 3, "rows": "DF"},
         "steps": [{"op": "scan"}, {"op": "weigh"},
                   {"op": "heat", "celsius": 40, "hold_s": 20, "rules": [
                       {"when": {"value": "grams", "lt": 10}, "then": "skip"},
                       {"when": {"value": "code", "starts_with": "10"}, "then": {"celsius": 80}}]}],
         "destination": {"bay": 8, "rows": "GH"}}          # row D to row G, row F to row H
      ]
    }

Every process runs at the same time as the others; Orca shares the arm and the instruments between them.
The same Pydantic models serve three purposes: they become the tool's input schema that the model sees,
they validate what the model sends, and they are the input to the validator and compiler.
"""

from __future__ import annotations

import operator
import re
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

# What belongs to the cell (its bays, the racks in them, what each operation takes and returns, and the limits)
# is not written here: the spec only has the shape of a plan. The validator checks a spec against the cell's
# published capability model, so a different deck or instrument needs no change in this file. What is the
# agent's own stays here: the step menu (each step is built on the controller operation of the same name), how
# many times a scan is tried, how long a heat is held, rules and routes.


class _Strict(BaseModel):
    # Unknown fields are an error, not silently ignored: a typo in a spec must not pass unnoticed.
    model_config = ConfigDict(extra="forbid")


# ----------------------------------------------------------------------------------------- conditions
# Per-vial logic is data too: a step can carry rules ("skip the heat if the vial weighs under 10 g", "heat to
# 80 C if the code starts with 10"). A rule tests one value an earlier step measured for the same vial, with
# one comparison from a fixed list; the compiler evaluates it while the vial is processed. The model never
# writes code.

# Values a step adds on top of its operation's declared results: read, whether the scan's code came back.
DERIVED = {"read": ("code", "boolean")}  # value -> (the result it comes from, its type)
NUMBER_TESTS, TEXT_TESTS = ("lt", "le", "gt", "ge"), ("starts_with", "ends_with")
COMPARE = {
    "lt": operator.lt,
    "le": operator.le,
    "gt": operator.gt,
    "ge": operator.ge,
    "eq": operator.eq,
    "starts_with": lambda code, text: str(code).startswith(text),
    "ends_with": lambda code, text: str(code).endswith(text),
}


class Condition(_Strict):
    """A test on a value an earlier step measured for this vial. Give exactly one comparison."""

    value: str = Field(
        description="A value an earlier step measured: one of the results its operation returns (describe_cell "
        "lists them, e.g. the scan's code or the weigh's grams), or read (true/false: the scan's code came back)."
    )
    lt: float | None = Field(None, description="value < this (a number)")
    le: float | None = Field(None, description="value <= this (a number)")
    gt: float | None = Field(None, description="value > this (a number)")
    ge: float | None = Field(None, description="value >= this (a number)")
    eq: bool | float | str | None = Field(
        None, description="value == this (any value; read takes true/false)"
    )
    starts_with: str | None = Field(None, description="text starts with this")
    ends_with: str | None = Field(None, description="text ends with this")

    @model_validator(mode="after")
    def _one_comparison(self) -> "Condition":
        given = self.comparisons()
        if len(given) != 1:
            raise ValueError(
                f"give exactly one comparison, got {len(given)} ({', '.join(given) or 'none'})"
            )
        return self

    def fits(self, kind: str) -> str | None:
        """Why this comparison does not fit a value of type `kind` (number, text or boolean), or None."""
        ((test, target),) = self.comparisons().items()
        if test in NUMBER_TESTS and kind != "number":
            return f"{test} compares numbers; {self.value} is {kind}"
        if test in TEXT_TESTS and kind != "text":
            return f"{test} compares text; {self.value} is {kind}"
        if test == "eq":
            want = {"text": str, "boolean": bool}.get(kind, float)
            if isinstance(target, bool) != (want is bool) or (
                want is str and not isinstance(target, str)
            ):
                return f"eq on {self.value} needs a {kind}"
        return None

    def comparisons(self) -> dict:
        return {
            test: getattr(self, test)
            for test in (*NUMBER_TESTS, "eq", *TEXT_TESTS)
            if getattr(self, test) is not None
        }

    def holds(self, measured: dict) -> bool:
        """True if the vial's measured value passes the test. A value never measured (a code that did not
        read) passes no test, except read == false."""
        ((test, target),) = self.comparisons().items()
        value = measured.get(self.value)
        if value is None:
            return False
        return COMPARE[test](value, target)

    def describe(self) -> str:
        ((test, target),) = self.comparisons().items()
        symbol = {"lt": "<", "le": "<=", "gt": ">", "ge": ">=", "eq": "=="}.get(
            test, test.replace("_", " ")
        )
        return f"{self.value} {symbol} {target!r}"


CELL_LIMITS = "within the operation's limits that describe_cell lists"


class ScanChange(_Strict):
    tries: int = Field(ge=1, le=10)


class HeatChange(_Strict):
    celsius: float | None = Field(None, description=CELL_LIMITS)
    hold_s: float | None = Field(None, ge=0, le=3600)

    @model_validator(mode="after")
    def _changes_something(self) -> "HeatChange":
        if self.celsius is None and self.hold_s is None:
            raise ValueError("a heat change needs celsius or hold_s")
        return self


class ScanRule(_Strict):
    when: Condition
    then: Literal["skip"] | ScanChange


class WeighRule(_Strict):
    when: Condition
    then: Literal["skip"]


class HeatRule(_Strict):
    when: Condition
    then: Literal["skip"] | HeatChange = Field(
        description='"skip", or the values to heat with instead'
    )


RULES_HELP = (
    "Checked in order for each vial; the first rule whose condition holds decides: skip this step, or "
    "run it with the changed values. If none holds, the step runs as written."
)


# ----------------------------------------------------------------------------------------- steps
# The step menu. The agent can only combine these. Each step is built on the controller operation of the same
# name (`op`), runs at the instrument that offers it, and records the results the operation declares. A step's
# field named like a parameter of its operation (heat: celsius) is checked against the declared parameter.


class Scan(_Strict):
    """Read the vial's code (the scan operation, at the instrument that offers it); retried while it does not read."""

    op: Literal["scan"]
    tries: int = Field(
        3,
        ge=1,
        le=10,
        description="Attempts before the vial is recorded as unreadable.",
    )
    rules: list[ScanRule] = Field(default_factory=list, description=RULES_HELP)


class Weigh(_Strict):
    """Weigh the vial (the weigh operation, at the instrument that offers it)."""

    op: Literal["weigh"]
    rules: list[WeighRule] = Field(default_factory=list, description=RULES_HELP)


class Heat(_Strict):
    """Heat the vial (the heat operation, at the instrument that offers it), then hold it at temperature."""

    op: Literal["heat"]
    celsius: float = Field(description=f"Target temperature in C, {CELL_LIMITS}.")
    hold_s: float = Field(
        ge=0, le=3600, description="Seconds to hold at temperature once stable."
    )
    rules: list[HeatRule] = Field(default_factory=list, description=RULES_HELP)


Step = Annotated[Union[Scan, Weigh, Heat], Field(discriminator="op")]


def decide(step, measured: dict):
    """What to do with `step` for a vial: (the step to run, or None to skip it; the rule that decided, or None)."""
    for rule in step.rules:
        if rule.when.holds(measured):
            if rule.then == "skip":
                return None, rule
            return step.model_copy(update=rule.then.model_dump(exclude_none=True)), rule
    return step, None


# ----------------------------------------------------------------------------------------- places

WELL_PATTERN = re.compile(
    r"^[A-Z][0-9]{1,2}$"
)  # the shape of a well name; the rack decides which exist
BAY = "Rack bay: one of the bays describe_cell lists."


class Source(_Strict):
    """Where the vials come from, in one rack bay: whole rows, whole columns, or chosen wells. Give exactly one."""

    bay: int = Field(description=BAY)
    rows: str | None = Field(
        None,
        pattern="^[A-Z]+$",
        description='Whole rows: row letters, e.g. "CE" for rows C and E.',
    )
    columns: list[int] | None = Field(
        None,
        description="Whole columns: column numbers, e.g. [1, 12].",
    )
    wells: list[str] | None = Field(
        None,
        description='Chosen wells, e.g. ["A6", "B6", "C6", "D6"] for the first four '
        "vials of column 6.",
    )

    @model_validator(mode="after")
    def _one_kind_of_source(self) -> "Source":
        given = [k for k in ("rows", "columns", "wells") if getattr(self, k)]
        if len(given) != 1:
            raise ValueError(
                f"give exactly one of rows, columns or wells, got {len(given)} ({', '.join(given) or 'none'})"
            )
        if self.rows and len(set(self.rows)) < len(self.rows):
            raise ValueError("rows: each row once")
        if self.columns and (
            any(c < 1 for c in self.columns)
            or len(set(self.columns)) < len(self.columns)
        ):
            raise ValueError("columns: numbers from 1, each once")
        if self.wells:
            self.wells = [w.upper() for w in self.wells]
            bad = [w for w in self.wells if not WELL_PATTERN.match(w)]
            if bad or len(set(self.wells)) < len(self.wells):
                raise ValueError(
                    f"wells are names like A1, each once (not: {', '.join(bad) or 'a repeat'})"
                )
        return self

    def positions(self, rack) -> list[str]:
        """Every well this source takes from `rack` (the rack standing in its bay), in order: row by row (C1..C12,
        E1..E12), column by column (A1..H1, A12..H12), or as listed."""
        if self.rows:
            return [f"{row}{col}" for row in self.rows for col in rack.columns]
        if self.columns:
            return [f"{row}{col}" for col in self.columns for row in rack.row_letters]
        return list(self.wells)

    def groups(self, rack) -> list[tuple[str, list[str]]]:
        """The wells in the groups a person named: ("row C", [...]), ("column 6", [...]) or ("wells", [...])."""
        if self.rows:
            return [(f"row {r}", [f"{r}{c}" for c in rack.columns]) for r in self.rows]
        if self.columns:
            return [
                (f"column {c}", [f"{r}{c}" for r in rack.row_letters])
                for c in self.columns
            ]
        return [("wells " + ", ".join(self.wells), list(self.wells))]

    def describe(self) -> str:
        if self.rows:
            return f"rows {self.rows}"
        if self.columns:
            return "columns " + ", ".join(map(str, self.columns))
        return "wells " + ", ".join(self.wells)


class Destination(_Strict):
    """Where the vials end up: a rack bay (the same one is allowed) and which wells. Give at most one of rows,
    columns or wells; with none, each vial goes to the same well position it came from."""

    bay: int = Field(description=f"{BAY} May be the source bay.")
    rows: str | None = Field(
        None,
        pattern="^[A-Z]+$",
        description=(
            "For a source given as rows: one row letter per source row, in order; each vial keeps its column. "
            'Source rows "A" with destination rows "H" moves A1 to H1, A2 to H2, ...'
        ),
    )
    columns: list[int] | None = Field(
        None,
        description=(
            "For a source given as columns: one column number per source column, in order; each vial keeps its row."
        ),
    )
    wells: Literal["same"] | list[str] | None = Field(
        None,
        description=(
            'For a source given as wells: one destination well per source well, paired in order. "same" (or '
            "leaving all three out) keeps every vial's well position."
        ),
    )

    @model_validator(mode="after")
    def _at_most_one_kind(self) -> "Destination":
        if self.wells == "same":
            self.wells = None
        given = [k for k in ("rows", "columns", "wells") if getattr(self, k)]
        if len(given) > 1:
            raise ValueError(
                f"give at most one of rows, columns or wells, got {', '.join(given)}"
            )
        if self.columns and any(c < 1 for c in self.columns):
            raise ValueError("columns: numbers from 1")
        if self.wells:
            self.wells = [w.upper() for w in self.wells]
            bad = [w for w in self.wells if not WELL_PATTERN.match(w)]
            if bad:
                raise ValueError(f"wells are names like A1 (not: {', '.join(bad)})")
        return self

    def describe(self) -> str:
        if self.rows:
            return f"bay {self.bay} rows {self.rows}"
        if self.columns:
            return f"bay {self.bay} columns " + ", ".join(map(str, self.columns))
        if self.wells:
            return f"bay {self.bay} wells " + ", ".join(self.wells)
        return f"bay {self.bay}, same wells"


class TransitWell(_Strict):
    """A free well where a vial waits while the vial in its destination moves out (a swap)."""

    bay: int = Field(description=BAY)
    well: str = Field(
        pattern=WELL_PATTERN.pattern, description='A free well, e.g. "E1".'
    )

    def describe(self) -> str:
        return f"bay {self.bay} {self.well}"


# ----------------------------------------------------------------------------------------- the spec


class RouteRule(_Strict):
    when: Condition
    then: Destination = Field(
        description="Where the vial goes when the condition holds. Back to where it came "
        'from: the source bay, same wells ({"bay": <source bay>}).'
    )


class Process(_Strict):
    """One job: take the source vials through the steps, in order, then to the destination."""

    id: str = Field(
        pattern="^[a-z][a-z0-9_]*$", description='Short name, e.g. "scan_weigh".'
    )
    source: Source
    steps: list[Step] = Field(
        default_factory=list,
        description=(
            "What happens to each vial, in order. Empty: the vial goes straight from its source well to the same "
            "well of the destination rack, a plain rack-to-rack move."
        ),
    )
    destination: Destination = Field(
        description="Where the vials go; with routes, where a vial goes when no route "
        "holds."
    )
    routes: list[RouteRule] = Field(
        default_factory=list,
        description=(
            "Per-vial destinations, decided once the vial's steps are done: checked in order, the first rule whose "
            "condition holds decides where the vial goes; if none holds, it goes to `destination`. A rule tests a "
            "value one of the process's steps measures."
        ),
    )

    @model_validator(mode="after")
    def _destinations_fit_source(self) -> "Process":
        for name, dst in [("destination", self.destination)] + [
            (f"route {i}", r.then) for i, r in enumerate(self.routes)
        ]:
            for kind, unit in (
                ("rows", "row"),
                ("columns", "column"),
                ("wells", "well"),
            ):
                if getattr(dst, kind) is None:
                    continue
                if getattr(self.source, kind) is None:
                    raise ValueError(
                        f"{name}: destination {kind} need a source given as {kind}: one destination "
                        f"{unit} per source {unit}"
                    )
                if len(getattr(dst, kind)) != len(getattr(self.source, kind)):
                    raise ValueError(
                        f"{name}: destination {kind} must name one {unit} per source {unit}: "
                        f"{len(getattr(self.source, kind))} source, {len(getattr(dst, kind))} destination"
                    )
        return self

    def pairs(
        self, rack, destination: Destination | None = None
    ) -> list[tuple[str, str]]:
        """(source well, destination well) for every well the source takes from `rack` (the rack in the source
        bay), in the source's order, for `destination` (default: the process's own)."""
        src, dst = self.source, destination or self.destination
        if dst.rows:
            to_row = dict(zip(src.rows, dst.rows))
            return [(w, to_row[w[0]] + w[1:]) for w in src.positions(rack)]
        if dst.columns:
            to_col = dict(zip(src.columns, dst.columns))
            return [(w, f"{w[0]}{to_col[int(w[1:])]}") for w in src.positions(rack)]
        if dst.wells:
            return list(zip(src.wells, dst.wells))
        return [(w, w) for w in src.positions(rack)]

    def candidates(self) -> list[Destination]:
        """Every destination a vial of this process may end in: the routes' and the default one."""
        return [r.then for r in self.routes] + [self.destination]

    def target(self, rack, well: str, destination: Destination) -> tuple[int, str]:
        """(bay, well) where the vial from source `well` ends when it goes to `destination`."""
        return destination.bay, dict(self.pairs(rack, destination))[well]


def decide_route(process: Process, measured: dict):
    """Where a vial goes: (the destination, the route rule that chose it, or None for the default)."""
    for rule in process.routes:
        if rule.when.holds(measured):
            return rule.then, rule
    return process.destination, None


class RackSetup(_Strict):
    """What the person said stands in a bay: its rack type and, when they said it, which wells hold vials. The cell
    cannot see its racks, so this is the deck the plan relies on."""

    bay: int = Field(description=BAY)
    rack_type: str = Field(
        description="One of the rack types the cell publishes (describe_cell), e.g. sbs24."
    )
    wells: list[str] | None = Field(
        None,
        description="The wells that hold vials, as the person said; null when they did not say.",
    )


class WorkflowSpec(_Strict):
    """A whole plan: one or more processes that run at the same time."""

    version: Literal[1] = 1
    name: str = Field(
        pattern="^[a-z][a-z0-9_]*$", description='Short name, e.g. "rows_c_to_f".'
    )
    summary: str = Field(
        description="One or two sentences, for the person approving the plan."
    )
    processes: list[Process] = Field(min_length=1)
    transit: list[TransitWell] = Field(
        default_factory=list,
        description=(
            "Only when moves form a cycle (a swap: A1 to H1 while H1 to A1): one free well per cycle (one the "
            "person said is empty) that no vial of the plan is taken from or put into. One vial of each cycle waits there "
            "until its destination is free. Leave empty otherwise."
        ),
    )
    racks: list[RackSetup] = Field(
        default_factory=list,
        description=(
            "The rack type (and vials, when said) the person stated for a bay the plan uses, in the request or by "
            "answering ask_rack_setup; one entry per bay. Leave out bays the person said nothing about."
        ),
    )
