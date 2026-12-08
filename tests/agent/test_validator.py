"""The validator: a spec against the cell (its published capability model) and the deck. Plain code and the demo
cell, no API, no Orca."""

import json

import pytest

pytest.importorskip("pydantic")
pytest.importorskip("pydantic_ai")  # importing the agent package loads the planner
from agent.inventory import DemoInventory  # noqa: E402
from controller.labware import SBS96  # noqa: E402

ALL_WELLS = SBS96.wells()  # a full rack, as the demo cell's racks are
from agent.planner.spec import WorkflowSpec  # noqa: E402
from agent.planner.validator import validate  # noqa: E402, F401
from deck import check, described  # noqa: E402


def spec(*processes) -> WorkflowSpec:
    """spec((id, source bay, rows, destination bay), ...), every process scanning."""
    return WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "t",
            "processes": [
                {
                    "id": pid,
                    "source": {"bay": sb, "rows": rows},
                    "steps": [{"op": "scan"}],
                    "destination": {"bay": db},
                }
                for pid, sb, rows, db in processes
            ],
        }
    )


def test_a_plan_that_fits_the_deck_lists_the_vials_each_process_moves():
    report = check(spec(("a", 3, "CE", 8), ("b", 3, "DF", 8)), None)
    assert report.ok and not report.warnings
    assert (
        len(report.vials["a"]) == 24
        and report.vials["a"][:2] == ["C1", "C2"]
        and "E12" in report.vials["a"]
    )


def test_a_bay_nobody_described_is_an_error():
    """The cell cannot see its racks: every bay a plan uses has to be described by the person."""
    report = check(
        spec(("a", 5, "A", 8), ("b", 3, "A", 6))
    )  # the demo deck says nothing of bays 5 and 6
    assert report.errors == [
        "nobody has said what stands in bay(s) 5, 6: the cell cannot see its racks, so the person has to say "
        "(the rack type, and which wells hold vials)"
    ]


def test_an_empty_row_is_an_error_and_gaps_in_a_row_are_skipped_with_a_warning():
    deck = {3: [w for w in ALL_WELLS if w[0] != "B" and w not in ("C3", "C7")], 8: []}
    report = check(spec(("a", 3, "BC", 8)), deck)
    assert report.errors == ["a: row B of bay 3 holds no vials"]
    assert report.warnings == [
        "a: 2 empty well(s) in row C of bay 3 will be skipped (C3, C7)"
    ]
    assert "C3" not in report.vials["a"] and len(report.vials["a"]) == 10


def test_taken_destination_wells_are_an_error_unless_the_vial_goes_back_to_its_own_well():
    deck = {3: list(ALL_WELLS), 8: ["A1", "A2"]}
    assert check(spec(("a", 3, "A", 8)), deck).errors == [
        "a: 2 destination well(s) in bay 8 hold a vial the plan does not move away (A1, A2)"
    ]
    assert check(spec(("a", 3, "A", 3)), deck).ok  # back to the well it came from


def test_two_processes_may_not_share_vials_or_destination_wells():
    deck = {3: list(ALL_WELLS), 4: list(ALL_WELLS), 8: []}
    shared_source = check(spec(("a", 3, "AB", 8), ("b", 3, "B", 8)), deck)
    assert any(
        "b and a both take the vials in bay 3 B1, B2" in e for e in shared_source.errors
    )
    shared_destination = check(spec(("a", 3, "A", 8), ("b", 4, "A", 8)), deck)
    assert shared_destination.errors == [
        "b and a both put vials into bay 8 A1, A2, A3, A4, A5, A6 and 6 more"
    ]


def test_submit_workflow_returns_deck_errors_for_the_ai_to_fix():
    from pydantic_ai import ModelRetry

    from agent.planner.tools import PlanBox, make_tools

    from agent.inventory import DemoInventory

    box = PlanBox()
    submit = {t.name: t.function for t in make_tools(DemoInventory(), box)}[
        "submit_workflow"
    ]
    with pytest.raises(ModelRetry, match="hold a vial the plan does not move away"):
        submit(described(spec(("a", 3, "C", 8)), {3: None, 8: ["C1"]}))
    assert box.spec is None


def test_column_and_well_sources_are_checked_against_the_deck():
    deck = {3: [w for w in ALL_WELLS if w not in ("E1", "F1", "G1", "H1")], 8: []}
    plan = WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "t",
            "processes": [
                {
                    "id": "col",
                    "source": {"bay": 3, "columns": [1]},
                    "steps": [],
                    "destination": {"bay": 8},
                },
                {
                    "id": "pick",
                    "source": {"bay": 3, "wells": ["A6", "B6", "C6", "D6"]},
                    "steps": [],
                    "destination": {"bay": 8},
                },
            ],
        }
    )
    report = check(plan, deck)
    assert report.ok and report.vials == {
        "col": ["A1", "B1", "C1", "D1"],
        "pick": ["A6", "B6", "C6", "D6"],
    }
    assert report.warnings == [
        "col: 4 empty well(s) in column 1 of bay 3 will be skipped (E1, F1, G1, H1)"
    ]


# ------------------------------------------------------------------------- destination wells and transit wells
def plan(*processes, transit=()) -> WorkflowSpec:
    """plan((id, source, destination), ..., transit=[(bay, well)]): plain moves."""
    return WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "t",
            "transit": [{"bay": b, "well": w} for b, w in transit],
            "processes": [
                {"id": pid, "source": src, "steps": [], "destination": dst}
                for pid, src, dst in processes
            ],
        }
    )


def test_destination_rows_columns_and_wells_pair_with_the_source():
    rows, cols, wells = plan(
        ("r", {"bay": 3, "rows": "AB"}, {"bay": 3, "rows": "GH"}),
        ("c", {"bay": 3, "columns": [1]}, {"bay": 8, "columns": [12]}),
        ("w", {"bay": 4, "wells": ["A1", "B1"]}, {"bay": 4, "wells": ["H12", "H11"]}),
    ).processes
    assert rows.pairs(SBS96)[:2] == [("A1", "G1"), ("A2", "G2")] and rows.pairs(SBS96)[
        12
    ] == ("B1", "H1")
    assert cols.pairs(SBS96)[0] == ("A1", "A12") and cols.pairs(SBS96)[7] == (
        "H1",
        "H12",
    )
    assert wells.pairs(SBS96) == [("A1", "H12"), ("B1", "H11")]
    assert rows.destination.describe() == "bay 3 rows GH"


@pytest.mark.parametrize(
    "src, dst, message",
    [
        ({"rows": "AB"}, {"rows": "H"}, "one row per source row"),
        ({"rows": "A"}, {"columns": [1]}, "need a source given as columns"),
        ({"wells": ["A1", "A2"]}, {"wells": ["B1"]}, "one well per source well"),
    ],
)
def test_a_destination_that_does_not_fit_its_source_is_rejected(src, dst, message):
    with pytest.raises(ValueError, match=message):
        plan(("p", {"bay": 3, **src}, {"bay": 3, **dst}))


@pytest.mark.parametrize(
    "src, dst, message",
    [
        (
            {"bay": 3, "wells": ["A1", "A2"]},
            {"bay": 8, "wells": ["B1", "B1"]},
            "same destination well",
        ),
        ({"bay": 3, "columns": [13]}, {"bay": 8}, "has no 13"),
        ({"bay": 3, "wells": ["I1"]}, {"bay": 8}, "has no I1"),
        ({"bay": 3, "rows": "A"}, {"bay": 9}, "the cell has no bay 9 (bays 1, 2"),
        ({"bay": 3, "rows": "AB"}, {"bay": 8, "rows": "HZ"}, "has no Z"),
    ],
)
def test_what_does_not_fit_the_cell_is_an_error_naming_its_limits(src, dst, message):
    report = check(plan(("p", src, dst)), None)
    assert not report.ok and message in report.text()


def test_another_rack_and_another_cell_change_what_is_accepted():
    """No agent code knows the cell or the deck: a 6 x 8 rack said to stand in bay 3 has no row G, and a cell
    declaring a heater up to 60 C refuses 80 C."""
    import copy

    from agent.inventory import DemoInventory
    from agent.planner.validator import validate
    from controller.cell import DemoCell

    class HotterLimit(DemoInventory):
        def capabilities(self):
            model = copy.deepcopy(DemoCell().capabilities())
            heat = next(o for o in model["operations"] if o["name"] == "heat")
            heat["params"][0]["maximum"] = 60
            return model

    rows_g = plan(("p", {"bay": 3, "rows": "G"}, {"bay": 8}))
    assert check(rows_g).ok
    small = described(rows_g, {3: None, 8: []}, kind="sbs48")
    assert (
        "bay 3 holds a sbs48 rack (rows ABCDEF, columns 1-8), which has no G"
        in check(small).text()
    )
    hot = described(
        WorkflowSpec.model_validate(
            {
                "name": "t",
                "summary": "t",
                "processes": [
                    {
                        "id": "p",
                        "source": {"bay": 2, "rows": "A"},
                        "steps": [{"op": "heat", "celsius": 80, "hold_s": 0}],
                        "destination": {"bay": 8},
                    }
                ],
            }
        )
    )
    assert validate(hot, DemoInventory()).ok
    assert "celsius 80 is above 60 C" in validate(hot, HotterLimit()).text()


def test_a_destination_well_may_hold_a_vial_the_plan_moves_away():
    deck = {3: ["A1", "B1"]}
    chain = plan(
        ("p", {"bay": 3, "wells": ["A1", "B1"]}, {"bay": 3, "wells": ["B1", "C1"]})
    )
    report = check(chain, deck)
    assert (
        report.ok
        and not report.routes
        and report.moves == {"p": [("A1", "B1"), ("B1", "C1")]}
    )


def test_a_swap_needs_one_free_transit_well_per_cycle():
    deck = {3: [f"{r}{c}" for r in "AH" for c in range(1, 13)]}
    swap = (
        ("a_to_h", {"bay": 3, "rows": "A"}, {"bay": 3, "rows": "H"}),
        ("h_to_a", {"bay": 3, "rows": "H"}, {"bay": 3, "rows": "A"}),
    )
    report = check(plan(*swap), deck)
    assert len(report.errors) == 1
    assert report.errors[0].startswith(
        "12 set(s) of moves form a cycle (bay 3 A1 -> bay 3 H1 -> back;"
    )
    assert "add 12 more to transit" in report.errors[0]

    transit = [(3, f"E{c}") for c in range(1, 13)]
    report = check(plan(*swap, transit=transit), deck)
    assert report.ok and len(report.routes) == 12
    assert (
        report.routes[(3, "A1")] == (3, "E1") and (3, "H1") not in report.routes
    )  # one vial per cycle waits


def test_a_transit_well_must_be_free_and_unused_by_the_plan():
    deck = {3: ["A1", "H1", "D4"], 5: []}
    swap = (
        ("x", {"bay": 3, "wells": ["A1"]}, {"bay": 3, "wells": ["H1"]}),
        ("y", {"bay": 3, "wells": ["H1"]}, {"bay": 3, "wells": ["A1"]}),
    )
    assert (
        "transit well bay 3 D4 holds a vial"
        in check(plan(*swap, transit=[(3, "D4")]), deck).text()
    )
    assert (
        "is a source or destination"
        in check(plan(*swap, transit=[(3, "A1")]), deck).text()
    )
    assert (
        "nobody has said what stands in bay(s) 6"
        in check(plan(*swap, transit=[(6, "A1")]), deck).text()
    )
    assert check(plan(*swap, transit=[(3, "E1")]), deck).ok


# ------------------------------------------------------------------------- routes: destinations decided per vial
def routed(
    dst_bay=8, default=None, steps=({"op": "weigh"},), wells=("C1", "C2")
) -> WorkflowSpec:
    """Weigh the wells of bay 3; grams > 2 -> bay `dst_bay`, otherwise `default` (back to bay 3)."""
    return WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "t",
            "processes": [
                {
                    "id": "p",
                    "source": {"bay": 3, "wells": list(wells)},
                    "steps": list(steps),
                    "routes": [
                        {"when": {"value": "grams", "gt": 2}, "then": {"bay": dst_bay}}
                    ],
                    "destination": default or {"bay": 3},
                }
            ],
        }
    )


def test_a_route_decides_where_a_vial_goes_and_falls_back_to_the_destination():
    from agent.planner.spec import decide_route

    process = routed().processes[0]
    assert decide_route(process, {"grams": 2.3})[0].bay == 8
    assert decide_route(process, {"grams": 1.9}) == (process.destination, None)
    assert decide_route(process, {}) == (
        process.destination,
        None,
    )  # never measured: no route holds


def test_a_route_must_test_something_the_process_measures_and_fit_the_source():
    report = check(routed(steps=[{"op": "scan"}]), None)
    assert "route 0 tests grams, which no earlier step of the process measures" in (
        report.text()
    )
    with pytest.raises(
        ValueError, match="route 0: destination rows need a source given as rows"
    ):
        WorkflowSpec.model_validate(
            {
                "name": "t",
                "summary": "t",
                "processes": [
                    {
                        "id": "p",
                        "source": {"bay": 3, "wells": ["C1"]},
                        "steps": [{"op": "weigh"}],
                        "routes": [
                            {
                                "when": {"value": "grams", "gt": 2},
                                "then": {"bay": 8, "rows": "H"},
                            }
                        ],
                        "destination": {"bay": 3},
                    }
                ],
            }
        )


def test_back_to_its_own_well_is_fine_and_every_route_well_must_be_free():
    deck = {3: ["C1", "C2"], 8: []}
    report = check(routed(), deck)
    assert report.ok and report.candidates[(3, "C1")] == [(8, "C1"), (3, "C1")]
    taken = check(routed(), {3: ["C1", "C2"], 8: ["C2"]})
    assert taken.errors == [
        "p: 1 well(s) a vial may be sent to hold a vial (bay 8 C2); a vial with routes needs "
        "free wells"
    ]


def test_a_route_well_may_not_be_used_by_another_vial_of_the_plan():
    deck = {3: ["C1", "C2", "D1"], 8: []}
    plan = routed()
    other = {
        "id": "q",
        "source": {"bay": 3, "wells": ["D1"]},
        "steps": [],
        "destination": {"bay": 8, "wells": ["C1"]},
    }
    clash = WorkflowSpec.model_validate(
        {**plan.model_dump(), "processes": [plan.processes[0].model_dump(), other]}
    )
    assert (
        "p: 1 well(s) a vial may be sent to are used by other vials of the plan (bay 8 C1)"
        in check(clash, deck).errors
    )


# ------------------------------------------------------------------------------- rack types
def _setup(process: dict, racks=()) -> WorkflowSpec:
    return WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "t",
            "processes": [{"id": "p", **process}],
            "racks": list(racks),
        }
    )


def test_the_plan_follows_the_rack_type_the_person_said():
    """Bay 4 is said to hold a 24-position rack (rows A-D, 8 mL vials): row E does not exist there, and its vials go
    to the code reader (17 mm) and into another 24-position rack, but not into a 96-position one (8.5 mm wells)."""
    said = [
        {"bay": 4, "rack_type": "sbs24", "wells": ["A1", "B1", "C1", "D1"]},
        {"bay": 5, "rack_type": "sbs24", "wells": []},
        {"bay": 8, "rack_type": "sbs96", "wells": []},
    ]
    scan = [{"op": "scan"}]
    ok = check(
        _setup(
            {
                "source": {"bay": 4, "columns": [1]},
                "steps": scan,
                "destination": {"bay": 5},
            },
            said,
        ),
        {},
    )
    assert ok.ok and ok.vials["p"] == ["A1", "B1", "C1", "D1"]
    no_e = check(
        _setup(
            {
                "source": {"bay": 4, "rows": "E"},
                "steps": scan,
                "destination": {"bay": 5},
            },
            said,
        ),
        {},
    )
    assert (
        "bay 4 holds a sbs24 rack (rows ABCD, columns 1-6), which has no E"
        in no_e.text()
    )
    wide = check(
        _setup(
            {
                "source": {"bay": 4, "columns": [1]},
                "steps": scan,
                "destination": {"bay": 8},
            },
            said,
        ),
        {},
    )
    assert (
        "a sample vial 8 mL (16.6 mm, from bay 4) does not fit bay 8's sbs96 rack"
        in wide.text()
    )


def test_a_vial_too_wide_for_a_station_a_step_uses_is_an_error():
    """20 mL vials (27.5 mm) can be weighed (30 mm pan) but not scanned or heated (17 mm wells)."""
    said = [
        {"bay": 6, "rack_type": "sbs12", "wells": ["A1", "B1"]},
        {"bay": 5, "rack_type": "sbs12", "wells": []},
    ]
    weigh = _setup(
        {
            "source": {"bay": 6, "columns": [1]},
            "steps": [{"op": "weigh"}],
            "destination": {"bay": 5},
        },
        said,
    )
    assert check(weigh, {}).ok
    heat = _setup(
        {
            "source": {"bay": 6, "columns": [1]},
            "steps": [{"op": "scan"}, {"op": "heat", "celsius": 40, "hold_s": 0}],
            "destination": {"bay": 5},
        },
        said,
    )
    text = check(heat, {}).text()
    assert (
        "step 0 (scan): a scintillation vial 20 mL (27.5 mm, from bay 6) does not fit the scanner"
        in text
    )
    assert "step 1 (heat)" in text and "takes up to 17 mm" in text


def test_what_the_person_said_must_make_sense_and_vials_not_described_are_trusted():
    """A rack type the cell does not know, a well the rack does not have, or a bay described twice is an error.
    A bay whose vials were not described: every well the plan names is taken to hold one (the run finds out)."""
    move = {
        "source": {"bay": 4, "columns": [1]},
        "steps": [{"op": "scan"}],
        "destination": {"bay": 5},
    }
    empty5 = {"bay": 5, "rack_type": "sbs24", "wells": []}
    unknown = check(_setup(move, [{"bay": 4, "rack_type": "sbs8"}, empty5]), {})
    assert "bay 4: sbs8 is not a rack type the cell knows" in unknown.text()
    bad = check(
        _setup(move, [{"bay": 4, "rack_type": "sbs24", "wells": ["A9"]}, empty5]), {}
    )
    assert "bay 4: a sbs24 rack has no well A9" in bad.text()
    twice = check(_setup(move, [{"bay": 4, "rack_type": "sbs24"}, empty5, empty5]), {})
    assert "bay 5 is described twice" in twice.text()
    trusted = check(_setup(move, [{"bay": 4, "rack_type": "sbs24"}, empty5]), {})
    assert trusted.ok and trusted.vials["p"] == [
        "A1",
        "B1",
        "C1",
        "D1",
    ]  # the whole of column 1
