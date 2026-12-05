"""The planning agent without the API: the spec, the tools, and the planner's wiring.

`Scripted` stands in for the model: a Pydantic AI `FunctionModel` that plays a fixed script of tool calls,
which the real agent loop runs against the *real* tool functions (so their results and errors are real), then a
final reply. That checks everything on our side of the API: what the planner sends, how the tools answer, what
comes back out. The cell's tools (describe_cell, rack_inventory) come over real MCP from the controller's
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
from agent.planner import SETTINGS, SYSTEM_PROMPT  # noqa: E402
from agent.tools import PlanBox, make_tools  # noqa: E402
from agent.validator import validate  # noqa: E402
from controller.labware import SBS96  # noqa: E402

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
    return "\n".join(validate(checked, DemoInventory()).errors)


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
    assert set(tools_of()) == {"submit_workflow", "mark_plan_ready"}  # its own tools
    import agent.tools

    assert not hasattr(agent.tools, "CELL")


def test_the_cell_tools_come_from_the_controller_over_mcp():
    _, script = plan(
        "what is in bays 3, 8 and 5?",
        [
            [("describe_cell", {})],
            [
                ("rack_inventory", {"bay": 3}),
                ("rack_inventory", {"bay": 8}),
                ("rack_inventory", {"bay": 5}),
                ("rack_inventory", {"bay": 9}),
            ],
        ],
    )
    answers = {}
    for name, content, _error in script.results:
        answers.setdefault(name, []).append(content)
    assert "heater" in json.loads(answers["describe_cell"][0])["instruments"]
    bay3, bay8, bay5, bay9 = answers["rack_inventory"]
    assert (
        json.loads(bay3)["count"] == 96 and json.loads(bay3)["vials_per_row"]["C"] == 12
    )
    assert json.loads(bay8)["count"] == 0 and json.loads(bay5)["present"] is False
    assert "no bay 9" in bay9  # the controller's error reaches the model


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
    assert (
        len(config["operations"]) == 10 and config["connection"]["connected"] is False
    )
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
            [("rack_inventory", {"bay": 3}), ("rack_inventory", {"bay": 8})],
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
        "rack_inventory",
        "describe_configuration",
        "submit_workflow",
        "mark_plan_ready",
    }
    assert script.info.model_settings["max_tokens"] == 16000
    # the stand-in cannot think, so Pydantic AI leaves thinking out of what it gets: check the setting itself
    assert SETTINGS["thinking"] == "high"

    assert [error for _, _, error in script.results] == [
        False,
        False,
        False,
        True,
        False,
        False,
    ]  # only the bad spec
    assert result.spec == WorkflowSpec.model_validate(GOOD_SPEC) and result.ready
    assert result.reply.startswith("Rows C and E")
    assert [name for name, _ in result.tool_calls] == [
        "describe_cell",
        "rack_inventory",
        "rack_inventory",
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
        [[("rack_inventory", {"bay": 3})]],
        on_tool_call=lambda name, args: seen.append((name, args)),
    )
    assert seen == [("rack_inventory", {"bay": 3})]


def test_no_spec_when_the_ai_explains_instead_of_submitting():
    result, _ = plan(
        "shake row A",
        [[("rack_inventory", {"bay": 3})]],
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

    from agent.planner import MODEL, MODELS, make_model, provider_of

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
    from agent.spec import decide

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
    assert len(examples) >= 10 and len({e.name for e in examples}) == len(examples)
    assert any(e.expect_plan for e in examples) and any(
        not e.expect_plan for e in examples
    )
    assert all(
        e.request and "#" not in e.request for e in examples
    )  # notes are never sent
    assert find("3").name == find("03_rules").name == "03_rules_weight_and_code"


def test_an_example_file_needs_an_expect_line(tmp_path):
    from agent.examples import find

    (tmp_path / "x.txt").write_text("# a note\nScan row A of bay 3.\n")
    with pytest.raises(ValueError, match="expect"):
        find(str(tmp_path / "x.txt"))


def test_an_answer_continues_the_conversation():
    """The AI asks for a temperature; the person's answer is sent with the earlier turns, and the AI plans."""
    first, _ = plan(
        "Heat row E of bay 3, then bay 8.",
        [[("rack_inventory", {"bay": 3})]],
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
            [("submit_workflow", heat_e)],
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
    from agent.spec import Source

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
            [("rack_inventory", {"bay": 3}), ("rack_inventory", {"bay": 8})],
            [("submit_workflow", swap)],
            [("submit_workflow", with_transit)],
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
        errors[2][1]
        and "form a cycle" in str(errors[2][0])
        and "add 12 more to transit" in str(errors[2][0])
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
        [[("submit_workflow", spec)], [("mark_plan_ready", {"note": "sort row C"})]],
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

    from agent.planner import OLLAMA_URL, make_model, needs_key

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

    from agent.planner import local_models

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
