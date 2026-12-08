"""The planning agent without the API: the spec, the tools, and the planner's wiring.

`Scripted` stands in for the model: a Pydantic AI `FunctionModel` that plays a fixed script of tool calls,
which the real agent loop runs against the *real* tool functions (so their results and errors are real), then a
final reply. That checks everything on our side of the API: what the planner sends, how the tools answer, what
comes back out. The cell's tools (describe_cell, describe_configuration) come over real MCP from the controller's
endpoint, serving the demo deck (`DemoCell`) in a thread of its own."""

import json

import pytest

pytest.importorskip("pydantic_ai")
from pydantic import ValidationError  # noqa: E402
from pydantic_ai import ModelResponse, ModelRetry, TextPart, ToolCallPart  # noqa: E402
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402

pytest.importorskip("mcp")
from controller.cell import DemoCell  # noqa: E402
from controller.mcp_server import Background  # noqa: E402

from agent import DemoInventory, PlanningError, WorkflowSpec, plan_workflow  # noqa: E402
from agent.planner.agent_loop import SETTINGS, SYSTEM_PROMPT  # noqa: E402
from agent.planner.tools import BayGuess, PlanBox, make_tools  # noqa: E402
from agent.planner.validator import validate  # noqa: E402
from controller.labware import SBS96  # noqa: E402
from deck import described  # noqa: E402


def per_bay(answer):
    """A stand-in person who answers the window's questions one bay at a time with `answer(question)`: a question
    about several bays ("setup") gets an answer for each of them."""

    def person(question):
        if question["purpose"] != "setup":
            return answer(question)
        replies = {
            b["bay"]: answer({**question, **b, "purpose": "setup"})
            for b in question["bays"]
        }
        return None if None in replies.values() else replies

    return person


def setup(tools, *bays, question="What stands there?", rack_type=None):
    """Call ask_rack_setup about `bays` as the AI would."""
    return tools["ask_rack_setup"](
        question, [BayGuess(bay=b, rack_type=rack_type) for b in bays]
    )


GOOD_SPEC = {
    "version": 1,
    "name": "rows_c_to_f",
    "summary": "C and E scanned and weighed; D and F heated to 40 C.",
    "processes": [
        {
            "id": "scan_weigh",
            "source": {"bay": 3, "rows": "CE"},
            "steps": [{"op": "scan", "tries": 3}, {"op": "weigh"}],
            "destination": {"bay": 8, "wells": "same"},
        },
        {
            "id": "heat",
            "source": {"bay": 3, "rows": "DF"},
            "steps": [{"op": "heat", "celsius": 40, "hold_s": 20}],
            "destination": {"bay": 8, "wells": "same"},
        },
    ],
    # what the person said stands there: a full 96-position rack in bay 3, an empty one in bay 8
    "racks": [
        {"bay": 3, "rack_type": "sbs96", "wells": SBS96.wells()},
        {"bay": 8, "rack_type": "sbs96", "wells": []},
    ],
}


@pytest.fixture(scope="module", autouse=True)
def demo_mcp():
    """The controller's MCP endpoint over the demo deck, for every planner test in this module."""
    global MCP_URL
    with Background(DemoCell()) as MCP_URL:
        yield MCP_URL


MCP_URL = None


# ------------------------------------------------------------------------------------------- the stand-in
class Scripted:
    """The model, scripted: each request gets the next turn of tool calls ((tool, input) pairs), then `reply`.
    Records what the agent loop sent (`requests`) and every tool result it sent back (`results`)."""

    def __init__(self, turns, reply="Planned.", finish="stop"):
        self.turns, self.reply, self.finish = turns, reply, finish
        self.requests, self.results, self.info = [], [], None
        self.model = FunctionModel(self._respond)

    def _respond(self, messages, info: AgentInfo) -> ModelResponse:
        if self.requests:  # what the tools answered to the previous turn
            for part in messages[-1].parts:
                if part.part_kind == "tool-return":
                    self.results.append(
                        (part.tool_name, str(part.content), part.outcome != "success")
                    )
        self.requests.append(messages)
        self.info = info
        turn = len(self.requests) - 1
        if turn < len(self.turns):
            return ModelResponse(
                parts=[ToolCallPart(name, args) for name, args in self.turns[turn]]
            )
        return ModelResponse(parts=[TextPart(self.reply)], finish_reason=self.finish)


def plan(request, turns=(), reply="Planned.", finish="stop", **kw):
    """Plan with a scripted model; returns (result, script)."""
    script = Scripted(list(turns), reply, finish)
    kw.setdefault("mcp_url", MCP_URL)
    return plan_workflow(request, DemoInventory(), model=script.model, **kw), script


def tools_of(box=None):
    """The tools by name, each as its plain function (what the agent loop calls)."""
    return {t.name: t.function for t in make_tools(DemoInventory(), box or PlanBox())}


# ------------------------------------------------------------------------------------------- the spec
def spec_errors(data: dict) -> str:
    """What stops `data`: the schema's errors (the shape of a plan), else the validator's against the demo cell
    (what this cell can do). Empty when nothing does."""
    try:
        checked = WorkflowSpec.model_validate(data)
    except ValidationError as exc:
        return str(exc)
    return "\n".join(validate(described(checked), DemoInventory()).errors)


def test_the_example_spec_is_valid_and_lists_its_wells():
    spec = WorkflowSpec.model_validate(GOOD_SPEC)
    assert (
        spec.processes[0].source.positions(SBS96)[:2] == ["C1", "C2"]
        and len(spec.processes[0].source.positions(SBS96)) == 24
    )
    assert spec_errors(GOOD_SPEC) == ""


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s["processes"][0]["steps"].append({"op": "shake"}),  # no such step
        lambda s: s["processes"][0]["destination"].update(
            wells="mirror"
        ),  # only "same" exists
        lambda s: s.update(colour="blue"),  # unknown field: an error, not ignored
    ],
)
def test_the_spec_refuses_what_is_not_a_plan(change):
    bad = json.loads(json.dumps(GOOD_SPEC))
    change(bad)
    with pytest.raises(ValidationError):
        WorkflowSpec.model_validate(bad)


@pytest.mark.parametrize(
    "change, error",
    [
        (
            lambda s: s["processes"][1]["steps"][0].update(celsius=150),
            "celsius 150 is above 100 C",
        ),  # the heater's declared limit
        (
            lambda s: s["processes"][0]["source"].update(rows="CZ"),
            "has no Z",
        ),  # the rack in bay 3 has rows A-H
        (
            lambda s: s["processes"][0].update(source={"bay": 9, "rows": "C"}),
            "no bay 9",
        ),
    ],
)
def test_what_the_cell_cannot_do_is_refused_by_the_validator_not_the_schema(
    change, error
):
    bad = json.loads(json.dumps(GOOD_SPEC))
    change(bad)
    WorkflowSpec.model_validate(bad)  # a well-formed plan ...
    assert error in spec_errors(bad)  # ... that this cell cannot run


# ------------------------------------------------------------------------------------------- the tools
def test_the_agent_carries_no_description_of_the_cell():
    assert set(tools_of()) == {
        "submit_workflow",
        "mark_plan_ready",
        "ask_rack_setup",
        "ask_vial_selection",
    }  # its own tools
    import agent.planner.tools

    assert not hasattr(agent.planner.tools, "CELL")


def test_the_cell_tools_come_from_the_controller_over_mcp():
    """What the cell is comes over MCP; what stands on its deck does not (the cell cannot see it): no rack tool."""
    _, script = plan("what can the cell do?", [[("describe_cell", {})]])
    (name, content, error), *_ = script.results
    assert name == "describe_cell" and not error
    cell = json.loads(content)
    assert (
        "heater" in cell["instruments"]
        and "the person says" in cell["rack_bays"]["which_rack"]
    )
    assert "rack_inventory" not in {t.name for t in script.info.function_tools}


def test_describe_the_workcell_reads_the_whole_configuration_and_plans_nothing():
    """'describe the workcell' is a person checking the configuration: the prompt sends the model to
    describe_configuration, which comes over MCP with every device and operation in full."""
    assert "describe_configuration" in SYSTEM_PROMPT
    result, script = plan("describe the workcell", [[("describe_configuration", {})]])
    (name, content, error), *_ = script.results
    config = json.loads(content)
    assert name == "describe_configuration" and not error
    assert {d["name"]: d["kind"] for d in config["devices"]} == {
        "arm": "scara_arm",
        "balance": "balance",
        "scanner": "code_reader",
        "heater": "heater",
    }
    assert len(config["operations"]) == 9 and config["connection"]["connected"] is False
    assert result.spec is None and not result.ready


def test_submit_workflow_shows_the_model_the_spec_schema():
    submit = {t.name: t for t in make_tools(DemoInventory(), PlanBox())}[
        "submit_workflow"
    ]
    schema = submit.function_schema.json_schema
    assert {"name", "summary", "processes"} <= set(
        schema["properties"]
    )  # the spec itself, not wrapped
    celsius = schema["$defs"]["Heat"]["properties"]["celsius"]
    assert (
        "maximum" not in celsius and "describe_cell" in celsius["description"]
    )  # the limits are the cell's
    assert submit.description.startswith("Hand in the finished workflow spec")


def test_a_rejected_spec_names_the_field_to_fix():
    bad = json.loads(json.dumps(GOOD_SPEC))
    bad["processes"][1]["steps"][0]["celsius"] = 150
    result, script = plan(
        "...", [[("submit_workflow", bad)], [("submit_workflow", GOOD_SPEC)]]
    )
    (name, text, error), (_, accepted, ok_error) = script.results
    assert name == "submit_workflow" and error and "celsius 150 is above 100 C" in text
    assert not ok_error and accepted.startswith(
        "accepted (scan_weigh: 24 vials, heat: 24 vials)"
    )
    assert result.spec.name == "rows_c_to_f" and result.report.ok
    assert (
        result.submissions == 2
    )  # the bad one reached the function: the validator stopped it, with the cell's limit


# ------------------------------------------------------------------------------------------- the planner
def test_the_planner_sends_the_prompt_tools_and_settings_and_returns_the_spec():
    bad = json.loads(json.dumps(GOOD_SPEC))
    bad["processes"][1]["steps"][0]["celsius"] = 150
    result, script = plan(
        "scan and weigh C and E, heat D and F, all to bay 8",
        [
            [("describe_cell", {})],
            [("submit_workflow", bad)],  # rejected: the model gets the field error ...
            [("submit_workflow", GOOD_SPEC)],  # ... and submits a corrected spec
            [
                (
                    "mark_plan_ready",
                    {"note": "C/E scanned and weighed, D/F heated, all into bay 8."},
                )
            ],
        ],
        reply="Rows C and E will be scanned and weighed, D and F heated.",
    )
    first = script.requests[0]
    parts = {p.part_kind: p.content for p in first[0].parts}
    assert parts["system-prompt"] == SYSTEM_PROMPT
    assert parts["user-prompt"] == "scan and weigh C and E, heat D and F, all to bay 8"
    assert {t.name for t in script.info.function_tools} == {
        "describe_cell",
        "describe_configuration",
        "submit_workflow",
        "mark_plan_ready",
        "ask_rack_setup",
        "ask_vial_selection",
    }
    assert script.info.model_settings["max_tokens"] == 16000
    # the stand-in cannot think, so Pydantic AI leaves thinking out of what it gets: check the setting itself
    assert SETTINGS["thinking"] == "high"

    assert [error for _, _, error in script.results] == [
        False,
        True,
        False,
        False,
    ]  # only the bad spec
    assert result.spec == WorkflowSpec.model_validate(GOOD_SPEC) and result.ready
    assert result.reply.startswith("Rows C and E")
    assert [name for name, _ in result.tool_calls] == [
        "describe_cell",
        "submit_workflow",
        "submit_workflow",
        "mark_plan_ready",
    ]


def test_no_controller_to_describe_the_cell_is_a_planning_error():
    import socket

    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        closed = s.getsockname()[1]
    with pytest.raises(PlanningError, match="no workcell controller answers"):
        plan("anything", mcp_url=f"http://127.0.0.1:{closed}/mcp/")


def test_the_tool_calls_are_reported_as_they_happen():
    seen = []
    plan(
        "...",
        [[("describe_cell", {})]],
        on_tool_call=lambda name, args: seen.append((name, args)),
    )
    assert seen == [("describe_cell", {})]


def test_no_spec_when_the_ai_explains_instead_of_submitting():
    result, _ = plan(
        "shake row A",
        [[("describe_cell", {})]],
        reply="The cell has no shaker; nearest plan: ...",
    )
    assert result.spec is None and "no shaker" in result.reply


@pytest.mark.parametrize(
    "finish, message", [("content_filter", "declined"), ("length", "cut off")]
)
def test_a_reply_that_did_not_end_normally_is_an_error(finish, message):
    with pytest.raises(PlanningError, match=message):
        plan("anything", finish=finish)


def test_a_model_that_keeps_calling_tools_is_stopped():
    with pytest.raises(PlanningError, match="still calling tools after 3 round trips"):
        plan("anything", [[("describe_cell", {})]] * 10, max_iterations=3)


def test_a_model_name_picks_its_provider_and_uses_the_key_it_is_given():
    from pydantic_ai.models.anthropic import AnthropicModel
    from pydantic_ai.models.google import GoogleModel

    from agent.planner.agent_loop import MODEL, MODELS, make_model, provider_of

    claude = make_model(MODEL, "sk-ant-test")
    gemini = make_model("google:gemini-3.8-flash", "AIza-test")
    assert (
        isinstance(claude, AnthropicModel) and claude.model_name == "claude-sonnet-5-5"
    )
    assert claude.client.api_key == "sk-ant-test"
    assert isinstance(gemini, GoogleModel) and gemini.model_name == "gemini-3.8-flash"
    assert {provider_of(m) for m in MODELS} == {"anthropic", "google"}
    for wrong in ("openai:gpt-5", "claude-sonnet-5-5", "anthropic:", "ollama:"):
        with pytest.raises(PlanningError, match="unknown model"):
            provider_of(wrong)


# ------------------------------------------------------------------------------------------- rules
RULED_HEAT = {
    "op": "heat",
    "celsius": 40,
    "hold_s": 20,
    "rules": [
        {"when": {"value": "grams", "lt": 10}, "then": "skip"},
        {"when": {"value": "code", "starts_with": "10"}, "then": {"celsius": 80}},
    ],
}


def ruled_spec(steps):
    return {
        "name": "r",
        "summary": "r",
        "processes": [
            {
                "id": "p",
                "source": {"bay": 3, "rows": "C"},
                "steps": steps,
                "destination": {"bay": 8},
            }
        ],
    }


def test_rules_decide_per_vial_and_the_first_match_wins():
    from agent.planner.spec import decide

    heat = (
        WorkflowSpec.model_validate(
            ruled_spec([{"op": "scan"}, {"op": "weigh"}, RULED_HEAT])
        )
        .processes[0]
        .steps[2]
    )
    assert (
        decide(heat, {"grams": 8.2, "code": "10-A"})[0] is None
    )  # light: skipped, rule 1 first
    assert (
        decide(heat, {"grams": 12.0, "code": "10-A"})[0].celsius == 80
    )  # code 10...: hotter
    assert decide(heat, {"grams": 12.0, "code": "RK-A"}) == (
        heat,
        None,
    )  # neither: as written
    assert (
        decide(heat, {"grams": 12.0, "code": None})[0].celsius == 40
    )  # no code read: no match


@pytest.mark.parametrize(
    "steps, error",
    [
        (
            [{"op": "scan"}, RULED_HEAT],
            "tests grams, which no earlier step of the process measures",
        ),  # grams, but no weigh before
        (
            [{"op": "weigh"}, {"op": "scan"}, RULED_HEAT],
            None,
        ),  # order of earlier steps is free
        (
            [
                {"op": "scan"},
                {"op": "weigh"},
                {
                    **RULED_HEAT,
                    "rules": [
                        {"when": {"value": "grams", "lt": 10, "gt": 1}, "then": "skip"}
                    ],
                },
            ],
            "exactly one comparison",
        ),
        (
            [
                {"op": "scan"},
                {"op": "weigh"},
                {
                    **RULED_HEAT,
                    "rules": [
                        {"when": {"value": "grams", "starts_with": "1"}, "then": "skip"}
                    ],
                },
            ],
            "starts_with compares text; grams is number",
        ),
        (
            [
                {"op": "scan"},
                {"op": "weigh"},
                {
                    **RULED_HEAT,
                    "rules": [
                        {"when": {"value": "grams", "lt": 10}, "then": {"celsius": 150}}
                    ],
                },
            ],
            "celsius 150 is above 100 C",
        ),
        (
            [
                {
                    "op": "weigh",
                    "rules": [{"when": {"value": "read", "eq": False}, "then": "skip"}],
                }
            ],
            "tests read, which no earlier step of the process measures",
        ),
    ],
)
def test_the_spec_checks_rules(steps, error):
    errors = spec_errors(ruled_spec(steps))
    assert errors == "" if error is None else error in errors


# ------------------------------------------------------------------------------------------- example requests
def test_every_example_request_file_is_well_formed():
    from agent.examples import all_examples, find

    examples = all_examples()
    assert len(examples) >= 5 and len({e.name for e in examples}) == len(examples)
    assert any(e.expect_plan for e in examples) and any(
        not e.expect_plan for e in examples
    )
    assert any(e.markdown for e in examples) and any(not e.markdown for e in examples)
    for e in examples:  # notes are never sent
        assert e.request and not any(n and n in e.request for n in e.notes.splitlines())
        assert e.markdown or "#" not in e.request
    assert find("3").name == find("03_rules").name == "03_rules_per_vial"


def test_an_example_file_needs_an_expect_line(tmp_path):
    from agent.examples import find

    (tmp_path / "x.txt").write_text("# a note\nScan row A of bay 3.\n")
    with pytest.raises(ValueError, match="expect"):
        find(str(tmp_path / "x.txt"))
    (tmp_path / "y.md").write_text("---\na note\n---\n# Scan\n\nRow A of bay 3.\n")
    with pytest.raises(ValueError, match="expect"):
        find(str(tmp_path / "y.md"))


def test_a_markdown_example_is_sent_as_written(tmp_path):
    """A document request keeps its headings and lines; its front matter (notes, expect) is not sent."""
    from agent.examples import find

    (tmp_path / "z.md").write_text(
        "---\nfor people only\nexpect: plan\n---\n# Scan\n\n- Bay 3: a full 96-position rack.\n"
    )
    e = find(str(tmp_path / "z.md"))
    assert e.markdown and e.expect_plan and e.notes == "for people only"
    assert e.request == "# Scan\n\n- Bay 3: a full 96-position rack."


def test_an_answer_continues_the_conversation():
    """The AI asks for a temperature; the person's answer is sent with the earlier turns, and the AI plans."""
    first, _ = plan(
        "Heat row E of bay 3, then bay 8.",
        [[("describe_cell", {})]],
        reply="Which temperature, 25 to 100 C?",
    )
    assert first.spec is None and first.conversation == [
        {"role": "user", "content": "Heat row E of bay 3, then bay 8."},
        {"role": "assistant", "content": "Which temperature, 25 to 100 C?"},
    ]

    heat_e = {
        "version": 1,
        "name": "heat_e",
        "summary": "Row E to 50 C.",
        "processes": [
            {
                "id": "heat",
                "source": {"bay": 3, "rows": "E"},
                "steps": [{"op": "heat", "celsius": 50, "hold_s": 10}],
                "destination": {"bay": 8},
            }
        ],
    }
    second, script = plan(
        "50 C, hold 10 s",
        [
            [("submit_workflow", described(heat_e))],
            [("mark_plan_ready", {"note": "Row E to 50 C."})],
        ],
        reply="Row E will be heated to 50 C.",
        history=first.conversation,
    )
    sent = [
        (m.kind, p.content)
        for m in script.requests[0]
        for p in m.parts
        if p.part_kind in ("user-prompt", "text")
    ]
    assert sent == [
        ("request", "Heat row E of bay 3, then bay 8."),
        ("response", "Which temperature, 25 to 100 C?"),
        ("request", "50 C, hold 10 s"),
    ]
    assert (
        second.spec.processes[0].steps[0].celsius == 50
        and second.ready
        and len(second.conversation) == 4
    )


# ------------------------------------------------------------------------------------------- ready to run
def test_mark_plan_ready_needs_an_accepted_spec_and_a_new_submission_clears_it():
    box = PlanBox()
    tools = tools_of(box)
    good = WorkflowSpec.model_validate(GOOD_SPEC)
    with pytest.raises(ModelRetry, match="submit_workflow first"):
        tools["mark_plan_ready"]("too early")
    tools["submit_workflow"](good)
    assert not box.ready
    assert "ready for approval" in tools["mark_plan_ready"]("48 vials into bay 8.")
    assert box.ready and box.ready_note == "48 vials into bay 8."
    tools["submit_workflow"](good)  # a new spec ...
    assert not box.ready  # ... must be marked again


def test_an_accepted_spec_that_is_not_marked_ready_is_not_ready():
    result, _ = plan(
        "...",
        [[("submit_workflow", GOOD_SPEC)]],
        reply="Planned, but should the heated rows go to bay 8 or bay 7?",
    )
    assert result.spec is not None and not result.ready


# ------------------------------------------------------------------------------------------- sources
def source(**kw):
    from agent.planner.spec import Source

    return Source(bay=3, **kw)


def test_a_source_is_rows_columns_or_chosen_wells():
    assert (
        source(columns=[1, 12]).positions(SBS96)[:3] == ["A1", "B1", "C1"]
        and len(source(columns=[1, 12]).positions(SBS96)) == 16
    )
    assert source(wells=["a6", "B6"]).positions(SBS96) == [
        "A6",
        "B6",
    ]  # normalised to upper case
    assert (
        source(rows="C").describe() == "rows C"
        and source(columns=[6]).describe() == "columns 6"
    )
    assert source(columns=[6]).groups(SBS96)[0] == (
        "column 6",
        [f"{r}6" for r in "ABCDEFGH"],
    )


@pytest.mark.parametrize(
    "kw, error",
    [
        ({}, "exactly one"),
        ({"rows": "C", "columns": [1]}, "exactly one"),
        ({"columns": [0]}, "numbers from 1"),
        ({"columns": [2, 2]}, "each once"),
        ({"wells": ["1A"]}, "names like A1"),
        ({"wells": ["A1", "A1"]}, "each once"),
    ],
)
def test_a_source_refuses_what_is_not_a_set_of_wells(kw, error):
    with pytest.raises(ValidationError, match=error):
        source(**kw)


def test_a_swap_is_rejected_until_the_ai_adds_transit_wells():
    """Swap rows A and H of bay 3: the first submission has no transit wells and comes back with the cycle error;
    the second names twelve free wells (bay 8 row A) and is accepted."""
    swap = {
        "name": "swap_a_h",
        "summary": "Swap rows A and H of bay 3.",
        "processes": [
            {
                "id": "a_to_h",
                "source": {"bay": 3, "rows": "A"},
                "steps": [],
                "destination": {"bay": 3, "rows": "H"},
            },
            {
                "id": "h_to_a",
                "source": {"bay": 3, "rows": "H"},
                "steps": [],
                "destination": {"bay": 3, "rows": "A"},
            },
        ],
    }
    with_transit = {
        **swap,
        "transit": [{"bay": 8, "well": f"A{c}"} for c in range(1, 13)],
    }
    result, script = plan(
        "swap the first row of vials with the last row in bay 3",
        [
            [("submit_workflow", described(swap))],
            [("submit_workflow", described(with_transit))],
            [
                (
                    "mark_plan_ready",
                    {"note": "Rows A and H of bay 3 swap places, via bay 8 row A."},
                )
            ],
        ],
    )
    errors = [(text, err) for _, text, err in script.results]
    assert (
        errors[0][1]
        and "form a cycle" in str(errors[0][0])
        and "add 12 more to transit" in str(errors[0][0])
    )
    assert result.ready and len(result.report.routes) == 12
    assert result.report.moves["a_to_h"][0] == ("A1", "H1")


def test_a_spec_with_routes_is_accepted():
    spec = {
        "name": "sort_c",
        "summary": "Weigh row C; over 1 g to bay 8, the rest back.",
        "processes": [
            {
                "id": "sort",
                "source": {"bay": 3, "rows": "C"},
                "steps": [{"op": "weigh"}],
                "routes": [{"when": {"value": "grams", "gt": 1}, "then": {"bay": 8}}],
                "destination": {"bay": 3},
            }
        ],
    }
    result, _ = plan(
        "weigh row C; heavier than 1 g to bay 8, otherwise back",
        [
            [("submit_workflow", described(spec))],
            [("mark_plan_ready", {"note": "sort row C"})],
        ],
    )
    assert result.ready and result.spec.processes[0].routes[0].then.bay == 8
    assert len(result.report.candidates) == 12


def test_the_system_prompt_keeps_the_ai_to_workcell_planning():
    assert (
        "## Only workcell planning" in SYSTEM_PROMPT
        and "light-hearted line" in SYSTEM_PROMPT
    )


def test_an_ollama_model_runs_locally_without_a_key():
    from pydantic_ai.models.ollama import OllamaModel

    from agent.planner.agent_loop import OLLAMA_URL, make_model, needs_key

    local = make_model("ollama:gemma4:26b")  # the name keeps its own colon
    assert isinstance(local, OllamaModel) and local.model_name == "gemma4:26b"
    assert local.base_url.rstrip("/") == OLLAMA_URL.rstrip("/")
    assert make_model(
        "ollama:qwen3", ollama_url="http://192.168.64.1:11434/v1"
    ).base_url.startswith("http://192.168.64.1")
    assert not needs_key("ollama:gemma4:26b") and needs_key(
        "anthropic:claude-sonnet-5-5"
    )


def test_local_models_lists_what_ollama_has_and_nothing_when_it_is_not_running():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from agent.planner.agent_loop import local_models

    class Ollama(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps(
                {"models": [{"name": "gemma4:26b"}, {"name": "qwen3:8b"}]}
            ).encode()
            self.send_response(200 if self.path == "/api/tags" else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Ollama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/v1"
        assert local_models(url) == ["ollama:gemma4:26b", "ollama:qwen3:8b"]
    finally:
        server.shutdown()
        server.server_close()
    assert local_models(url) == []  # not running: nothing, quickly, no error


# ------------------------------------------------------------------------------- asking about a rack
def test_the_ai_asks_about_an_unclear_rack_and_the_answer_goes_into_the_spec():
    """In the window, what stands in each bay comes from the person: a spec submitted before anyone has said is
    refused (the cell cannot see its racks). The AI asks about each bay, the person answers in the dialog (here a
    stand-in), and the answers are in the accepted spec although the AI's spec left them out."""
    asked = []
    no_deck = {k: v for k, v in GOOD_SPEC.items() if k != "racks"}

    def person(question):
        asked.append(question)
        return {  # the demo deck: bay 3 full, bay 8 empty; both answered in one dialog
            b["bay"]: {
                "rack_type": "sbs96",
                "wells": SBS96.wells() if b["bay"] == 3 else [],
            }
            for b in question["bays"]
        }

    ask = (
        "ask_rack_setup",
        {"question": "What is in bays 3 and 8?", "bays": [{"bay": 3}, {"bay": 8}]},
    )

    result, script = plan(
        "scan rows C to F of bay 3 and put them in bay 8",
        [
            [
                ("submit_workflow", no_deck)
            ],  # too early: nobody has said what is in bays 3 and 8
            [ask],  # one call, one dialog, both bays
            [("submit_workflow", no_deck)],
        ],
        ask_rack=person,
    )
    refused = script.results[0]
    assert refused[0] == "submit_workflow" and refused[2]
    assert (
        "nobody has said what stands in bay(s) 3, 8: call ask_rack_setup" in refused[1]
    )
    (question,) = asked  # asked once
    assert question["bays"] == [
        {"bay": 3, "rack_type": None, "wells": None},
        {"bay": 8, "rack_type": None, "wells": None},
    ]
    assert set(question["rack_types"]) >= {
        "sbs96",
        "sbs24",
        "sbs6",
    }  # the cell's catalog, for the drop-down
    answered = json.loads(script.results[1][1])["answers"]
    assert answered["3"]["count"] == 96 and answered["8"]["count"] == 0
    stated = result.spec.racks
    assert [(r.bay, r.rack_type, len(r.wells)) for r in stated] == [
        (3, "sbs96", 96),
        (8, "sbs96", 0),
    ]


def test_two_questions_in_one_reply_are_asked_one_after_the_other():
    """The AI may ask about two bays in one reply (two tool calls). Pydantic AI runs a reply's tool calls side by
    side unless a tool is sequential; the window shows one question at a time, so the person is asked one after
    the other, never twice at once."""
    import threading
    import time

    lock, asked, open_now, most = threading.Lock(), [], [0], [0]

    def person(question):
        with lock:
            asked.append(question["bays"][0]["bay"])
            open_now[0] += 1
            most[0] = max(most[0], open_now[0])
        time.sleep(
            0.2
        )  # the person takes a moment; a second question now would overlap
        with lock:
            open_now[0] -= 1
        return None

    def ask(bay):
        return (
            "ask_rack_setup",
            {"question": f"What is in bay {bay}?", "bays": [{"bay": bay}]},
        )

    plan("scan bay 3 and bay 8", [[ask(3), ask(8)]], ask_rack=person)
    assert sorted(asked) == [3, 8] and most[0] == 1


def test_without_a_dialog_or_an_answer_the_ai_is_told_to_ask_in_its_reply():
    tools = tools_of()
    assert "ask the person in your reply" in setup(tools, 4)
    box = PlanBox()
    closed = {
        t.name: t.function
        for t in make_tools(DemoInventory(), box, ask_rack=lambda q: None)
    }
    assert "closed the dialog without answering" in setup(closed, 4)
    assert box.rack_answers == {}


def test_what_the_person_says_is_the_deck():
    """The person says bay 3 holds a 24-position rack (rows A-D): a plan using its rows E and F is refused, whatever
    really stands there (nothing reports it; the run would find out)."""
    box = PlanBox()
    tools = {
        t.name: t.function
        for t in make_tools(
            DemoInventory(),
            box,
            ask_rack=per_bay(
                lambda q: (
                    {"rack_type": "sbs24", "wells": ["A1"]}
                    if q["bay"] == 3
                    else {"rack_type": "sbs96", "wells": []}
                )
            ),
        )
    }
    setup(tools, 3, 8)
    no_deck = {k: v for k, v in GOOD_SPEC.items() if k != "racks"}
    with pytest.raises(ModelRetry, match="bay 3 holds a sbs24 rack .*which has no E"):
        tools["submit_workflow"](WorkflowSpec.model_validate(no_deck))
    assert box.spec is None


def test_a_choice_of_vials_comes_back_as_a_choice_and_never_becomes_the_racks_contents():
    """ask_vial_selection offers only wells the person said hold a vial; with nothing said about the bay, any well
    and the rack type too. Its answer goes back to the AI as source wells: only the rack type is recorded."""
    seen = []

    def person(question):
        seen.append(question)
        if question["purpose"] == "setup":
            return {"rack_type": "sbs96", "wells": ["A1", "B1", "C1"]}
        return {
            "rack_type": "sbs96",
            "wells": ["B1", "H12"],
        }  # H12 holds no vial: dropped

    box = PlanBox()
    tools = {
        t.name: t.function
        for t in make_tools(DemoInventory(), box, ask_rack=per_bay(person))
    }
    setup(tools, 3)
    chosen = json.loads(tools["ask_vial_selection"](3, "Which vials to weigh?", ["B1"]))
    question = seen[-1]
    assert question["purpose"] == "select" and question["available"] == [
        "A1",
        "B1",
        "C1",
    ]
    assert question["rack_type"] == "sbs96" and question["wells"] == ["B1"]
    assert chosen["chosen"] == ["B1"] and "not what the rack holds" in chosen["note"]
    assert box.rack_answers[3].wells == [
        "A1",
        "B1",
        "C1",
    ]  # the setup, unchanged by the choice

    other = PlanBox()
    unsaid = {
        t.name: t.function
        for t in make_tools(
            DemoInventory(),
            other,
            ask_rack=lambda q: (
                seen.append(q) or {"wells": ["A1"], "rack_type": "sbs24"}
            ),
        )
    }
    picked = json.loads(unsaid["ask_vial_selection"](4, "Which?"))
    assert (
        seen[-1]["available"] is None and seen[-1]["rack_type"] is None
    )  # nothing said: any well, any type
    assert picked["chosen"] == ["A1"]
    assert (
        other.rack_answers[4].rack_type == "sbs24"
        and other.rack_answers[4].wells is None
    )


def test_picking_the_vials_to_work_on_is_enough_said_about_a_bay():
    """A bay whose vials the person picked needs no second question about the whole rack: the plan is accepted.
    A bay nobody said anything about is still asked about."""
    box = PlanBox()
    tools = {
        t.name: t.function
        for t in make_tools(
            DemoInventory(),
            box,
            ask_rack=lambda q: {"rack_type": "sbs96", "wells": ["C1", "C2"]},
        )
    }
    same_bay = WorkflowSpec.model_validate(
        {
            "name": "t",
            "summary": "t",
            "processes": [
                {
                    "id": "p",
                    "source": {"bay": 3, "wells": ["C1", "C2"]},
                    "steps": [{"op": "weigh"}],
                    "destination": {"bay": 3, "wells": "same"},
                }
            ],
        }
    )
    with pytest.raises(ModelRetry, match=r"bay\(s\) 3: call ask_rack_setup"):
        tools["submit_workflow"](same_bay)
    tools["ask_vial_selection"](3, "Which vials to weigh?")
    assert tools["submit_workflow"](same_bay).startswith("accepted")
    # a choice is not the rack's contents: only the rack type is recorded, which wells hold vials is not said
    assert [(r.bay, r.rack_type, r.wells) for r in box.spec.racks] == [
        (3, "sbs96", None)
    ]
    other = same_bay.model_copy(deep=True)
    other.processes[0].destination.bay = 8
    with pytest.raises(ModelRetry, match=r"bay\(s\) 8:"):
        tools["submit_workflow"](other)


def test_dialog_answers_hold_for_the_rest_of_the_conversation():
    """A vial choice made in one turn still counts in the next (the person answered the temperature there): the
    plan is accepted without asking again, and the AI is reminded of the answer."""
    asked = []

    def person(question):
        asked.append(question["purpose"])
        return {"rack_type": "sbs96", "wells": ["C1", "C2"]}

    first, _ = plan(
        "heat 2 vials in bay 3",
        [[("ask_vial_selection", {"bay": 3, "question": "Which 2 vials?"})]],
        reply="Which temperature and hold time?",
        ask_rack=person,
    )
    assert first.answers["selections"] == {3: ["C1", "C2"]} and asked == ["select"]
    spec = {
        "name": "heat_two",
        "summary": "C1 and C2 heated to 40 C for 10 s, back to their wells.",
        "processes": [
            {
                "id": "heat",
                "source": {"bay": 3, "wells": ["C1", "C2"]},
                "steps": [{"op": "heat", "celsius": 40, "hold_s": 10}],
                "destination": {"bay": 3, "wells": "same"},
            }
        ],
    }
    second, script = plan(
        "40 C for 10 s",
        [[("submit_workflow", described(spec))]],
        history=first.conversation,
        answers=first.answers,
        ask_rack=person,
    )
    assert second.spec is not None and asked == ["select"]  # no second dialog
    sent = [
        p.content for p in script.requests[0][-1].parts if p.part_kind == "user-prompt"
    ][0]
    assert "in bay 3, work on the vials in C1, C2" in sent and sent.endswith(
        "40 C for 10 s"
    )
    assert second.conversation[-2] == {
        "role": "user",
        "content": "40 C for 10 s",
    }  # the note is not shown


def test_a_bay_already_answered_about_is_never_asked_about_again():
    """After the person picked vials in a bay, asking what stands there (or which vials, again) shows no dialog:
    the AI gets the earlier answer back."""
    shown = []
    box = PlanBox()
    tools = {
        t.name: t.function
        for t in make_tools(
            DemoInventory(),
            box,
            ask_rack=lambda q: (
                shown.append(q["purpose"])
                or (
                    {
                        b["bay"]: {"rack_type": "sbs96", "wells": ["C1"]}
                        for b in q["bays"]
                    }
                    if q["purpose"] == "setup"
                    else {"rack_type": "sbs96", "wells": ["C1"]}
                )
            ),
        )
    }
    tools["ask_vial_selection"](3, "Which vial?")
    again = json.loads(setup(tools, 3))["earlier"]["3"]  # no dialog: the earlier answer
    assert (
        again["chosen"] == ["C1"] and "do not ask about this bay again" in again["note"]
    )
    assert json.loads(tools["ask_vial_selection"](3, "Which vial, once more?"))[
        "chosen"
    ] == ["C1"]
    both = json.loads(setup(tools, 3, 8))  # bay 3 answered already: only bay 8 is asked
    assert list(both["answers"]) == ["8"] and list(both["earlier"]) == ["3"]
    assert "already said what stands" in setup(tools, 8)
    assert shown == ["select", "setup"]  # one dialog for each question that needed one


def test_the_ais_rack_type_guess_reaches_the_dialog_only_if_the_person_named_it():
    """The AI suggests sbs24 for bay 3: the dialog gets it only when the person's words name it ("24-position",
    "sbs24"); otherwise it opens with no rack type chosen."""
    from agent.planner.tools import named_in

    seen = []
    catalog = DemoInventory().capabilities()["deck"]["rack_types"]

    def tools(said):
        return {
            t.name: t.function
            for t in make_tools(
                DemoInventory(),
                PlanBox(),
                ask_rack=lambda q: seen.append(q) or None,
                words=said,
            )
        }

    setup(tools("heat the vials in bay 3"), 3, rack_type="sbs24")
    assert seen[-1]["bays"][0]["rack_type"] is None  # never named: undefined
    setup(tools("bay 3 has a 24-position rack"), 3, rack_type="sbs24")
    assert seen[-1]["bays"][0]["rack_type"] == "sbs24"
    assert named_in("sbs24", "an SBS24 rack", catalog) and named_in(
        "sbs96", "a 96 well plate", catalog
    )
    assert not named_in(
        "sbs24", "24 vials in bay 4", catalog
    )  # a count of vials is not a rack type


def test_the_person_picks_where_vials_go_and_where_they_wait():
    """Destinations: as many wells as vials, in the order picked, any well (in a swap they are emptied first).
    Transit: free wells only, none the plan uses. Asked once each; the answers last for the conversation."""
    seen = []

    def person(q):
        seen.append(q)
        if q["purpose"] == "setup":
            return {
                b["bay"]: {"rack_type": "sbs96", "wells": ["A1", "B1"]}
                for b in q["bays"]
            }
        if q.get("role") == "destination":
            return {"rack_type": "sbs96", "wells": ["H3", "A12", "C1"]}
        return {
            "rack_type": "sbs96",
            "wells": ["A1", "E5", "C2"],
        }  # A1 holds a vial, C2 is used: dropped

    box = PlanBox()
    tools = {
        t.name: t.function for t in make_tools(DemoInventory(), box, ask_rack=person)
    }
    with pytest.raises(ModelRetry, match="how many wells"):
        tools["ask_vial_selection"](2, "Where do they go?", role="destination")
    went = json.loads(
        tools["ask_vial_selection"](
            2,
            "Where in bay 2 do the 3 vials go?",
            role="destination",
            count=3,
            paired_with=["3 A1", "3 B1", "3 C1"],
        )
    )
    q = seen[-1]
    assert q["role"] == "destination" and q["count"] == 3 and q["taken"] == []
    assert q["paired_with"] == ["3 A1", "3 B1", "3 C1"] and q["available"] is None
    assert went["chosen"] == ["H3", "A12", "C1"]  # the order picked, not column order
    assert "destination `wells`" in went["note"]
    assert (
        box.rack_answers[2].rack_type == "sbs96" and box.rack_answers[2].wells is None
    )

    setup(tools, 5)  # bay 5: A1 and B1 hold vials
    waits = json.loads(
        tools["ask_vial_selection"](
            5, "Where may vials wait?", role="transit", count=2, exclude=["c2"]
        )
    )
    assert seen[-1]["taken"] == ["A1", "B1", "C2"]
    assert waits["chosen"] == ["E5"] and "`transit`" in waits["note"]
    asked = len(seen)
    again = json.loads(
        tools["ask_vial_selection"](2, "Where?", role="destination", count=3)
    )
    assert (
        again["chosen"] == ["H3", "A12", "C1"] and len(seen) == asked
    )  # no second dialog

    first, _ = plan(
        "swap 3 vials of bay 3 with bay 2",
        [
            [
                (
                    "ask_vial_selection",
                    {"bay": 2, "question": "Where?", "role": "destination", "count": 3},
                )
            ]
        ],
        reply="Which vials of bay 2 go to bay 3?",
        ask_rack=person,
    )
    assert first.answers["places"] == {("destination", 2): ["H3", "A12", "C1"]}
    _, script = plan(
        "A1 to C1",
        [[]],
        reply="ok",
        history=first.conversation,
        answers=first.answers,
        ask_rack=person,
    )
    sent = [
        p.content for p in script.requests[0][-1].parts if p.part_kind == "user-prompt"
    ][0]
    assert "in bay 2, put the vials into H3, A12, C1, in this order" in sent


def test_destination_wells_holding_a_vial_that_stays_cannot_be_picked():
    """A full rack: only the wells whose vials the plan moves out (picked as sources, or named as freed) are
    offered as destinations."""
    seen = []

    def person(q):
        seen.append(q)
        if q["purpose"] == "setup":
            return {
                b["bay"]: {"rack_type": "sbs24", "wells": SBS24_ALL} for b in q["bays"]
            }
        return {"rack_type": "sbs24", "wells": ["A1", "B1"]}

    box = PlanBox()
    tools = {
        t.name: t.function for t in make_tools(DemoInventory(), box, ask_rack=person)
    }
    setup(tools, 2)
    tools["ask_vial_selection"](2, "Which 2?", role="source", count=2)
    tools["ask_vial_selection"](2, "Where?", role="destination", count=3, freed=["c1"])
    taken = set(seen[-1]["taken"])
    assert {"A1", "B1", "C1"}.isdisjoint(taken) and taken == set(SBS24_ALL) - {
        "A1",
        "B1",
        "C1",
    }


SBS24_ALL = [f"{r}{c}" for c in range(1, 7) for r in "ABCD"]


def test_a_reply_that_promises_a_dialog_is_sent_back_to_ask_now():
    """With a dialog at hand, "I'll show you the grid" is not an answer: the AI is told to call the tool, and does."""
    from agent.planner.tools import promises_a_dialog

    assert promises_a_dialog("I'll show you the bay 2 grid so you can click both sets.")
    assert promises_a_dialog("Let me ask you what stands there.")
    assert promises_a_dialog("I will let you pick the 3 wells.")
    assert not promises_a_dialog("Which temperature should the heater reach?")
    answers = iter(
        [
            ModelResponse(
                parts=[
                    TextPart("I'll show you the bay 3 grid so you can pick the vials.")
                ]
            ),
            ModelResponse(
                parts=[
                    ToolCallPart(
                        "ask_vial_selection",
                        {"bay": 3, "question": "Which 3?", "count": 3},
                    )
                ]
            ),
            ModelResponse(parts=[TextPart("Which way round should they swap?")]),
        ]
    )
    sent = []

    def model(messages, info):
        sent.append(messages[-1])
        return next(answers)

    asked = []
    result = plan_workflow(
        "swap 3 vials in bay 3",
        DemoInventory(),
        model=FunctionModel(model),
        mcp_url=MCP_URL,
        ask_rack=lambda q: (
            asked.append(q) or {"rack_type": "sbs96", "wells": ["A1", "B1", "C1"]}
        ),
    )
    assert "do it now" in str(sent[1].parts[0].content)  # the nudge
    assert asked and asked[0]["count"] == 3
    assert result.reply == "Which way round should they swap?"


def test_no_transit_dialog_for_a_bay_said_to_be_full():
    shown = []

    def person(q):
        shown.append(q["purpose"])
        return {b["bay"]: {"rack_type": "sbs24", "wells": SBS24_ALL} for b in q["bays"]}

    tools = {
        t.name: t.function
        for t in make_tools(DemoInventory(), PlanBox(), ask_rack=person)
    }
    setup(tools, 8)
    said = tools["ask_vial_selection"](
        8, "Where may a vial wait?", role="transit", count=1
    )
    assert "ask for transit wells in another bay" in said and shown == ["setup"]
