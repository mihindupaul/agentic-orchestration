"""The planning agent: a request in plain words in, a checked WorkflowSpec out.

This is the only module that talks to an AI model (an LLM). It uses Pydantic AI, which gives one agent loop, one
tool format and one message format over many providers, so the same planner works with Claude (Anthropic, the
default), Gemini (Google) or an open model running on this computer with Ollama. The model is given three things:

  system prompt   prompts/system_prompt.md: the job, how to write a spec, how to plan, when not to submit
  tools           from the controller's MCP endpoint: describe_cell, describe_configuration (the cell describes
                  itself); the agent's own (tools.py): submit_workflow, mark_plan_ready, ask_rack_setup,
                  ask_vial_selection (what stands on the deck comes from the person)
  the request     the person's words, as the first user message; later answers continue the conversation

The agent knows nothing about the cell until it asks: at the start of a run Pydantic AI's MCP client
(`MCPToolset`) lists the tools the controller publishes and offers them to the model beside the agent's own, and
the model's calls to them go to the controller over MCP.

Pydantic AI's agent run is the agent loop. It sends the request; when the model answers with tool calls, it runs
the Python functions and sends their results back; it repeats until the model answers without a tool call (or the
request limit is reached). The spec comes out of the loop through `submit_workflow`, which leaves it in a PlanBox;
the model's final text is kept for the person (what it planned, why it did not, or a question).

A conversation continues by planning again with the earlier turns as `history`: the person's words and the AI's
replies, as plain text. The model sees the whole exchange and plans afresh (checking the deck again with its tools),
so an answer to its question, or a change to a plan it made ("make it 50 C"), works the same way. Plain text also
means a conversation can carry on with another model.
"""

from __future__ import annotations

import asyncio
import json
import os
import urllib.request
from dataclasses import dataclass, field
from importlib import resources
from typing import Callable

import pydantic_ai
from pydantic_ai import (
    Agent,
    AgentRetries,
    ModelRequest,
    ModelResponse,
    ModelRetry,
    ModelSettings,
    TextPart,
    UnexpectedModelBehavior,
    UsageLimitExceeded,
    UsageLimits,
    UserPromptPart,
)
from pydantic_ai.mcp import MCPToolset
from pydantic_ai.models import Model

from ..inventory import Inventory
from .spec import WorkflowSpec
from .tools import PlanBox, make_tools, promises_a_dialog
from .validator import Report

# no console banner from the library in the window's terminal
pydantic_ai.BANNER_ENABLED = False

# "provider:model". Sonnet costs half as much per token as Opus, and planning against a fixed menu of steps is well
# within its reach. The picker in the window offers these and the models a local Ollama has; any other
# "anthropic:...", "google:..." or "ollama:..." name works too.
MODEL = "anthropic:claude-sonnet-5-5"
MODELS = [
    MODEL,
    "anthropic:claude-opus-5-5",
    "anthropic:claude-haiku-5-5",
    "google:gemini-3.8-flash",
    "google:gemini-4-carbon",
]
# where each provider's key comes from when none is saved in the window; a local Ollama needs no key
KEY_ENV = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "google": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "ollama": (),
}
PROVIDER_NAMES = {"anthropic": "Anthropic", "google": "Google", "ollama": "Ollama"}
# Ollama's OpenAI-compatible API on this computer (Ollama's default port)
OLLAMA_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")
# the controller's MCP endpoint (make ctl serves it), where the agent learns the cell
MCP_URL = os.environ.get("CONTROLLER_MCP_URL", "http://127.0.0.1:8710/mcp/")

# The model thinks before it answers (adaptive thinking on Claude, a thinking budget on Gemini, reasoning on local
# models that have it); "high" is the effort, stated here so the setting is visible. Provider-neutral: Pydantic AI
# maps it for each model and leaves it out for a model that cannot think.
SETTINGS = ModelSettings(max_tokens=16000, thinking="high")

SYSTEM_PROMPT = (
    resources.files("agent.planner").joinpath("prompts/system_prompt.md").read_text()
)


class PlanningError(RuntimeError):
    """The agent could not finish: the request was declined, the loop was cut off, or the model is not usable."""


@dataclass
class PlanResult:
    # None: the AI did not submit (it explains why in `reply`)
    spec: WorkflowSpec | None
    # the AI marked the spec ready to run; False: it still wants the person's input
    ready: bool
    # the validator's findings for the accepted spec (warnings, vials to move)
    report: Report | None
    # the AI's final words to the person
    reply: str
    # (tool name, input) in the order the AI made them
    tool_calls: list = field(default_factory=list)
    # how many specs reached submit_workflow (past the schema; rejected by the deck included)
    submissions: int = 0
    # every turn so far, as text: pass it as the next `history`
    conversation: list = field(default_factory=list)
    # what the person answered in the window's dialogs so far ({"racks": {bay: RackSetup}, "selections": {bay:
    # wells}, "places": {(role, bay): wells}}): it belongs to the conversation, so pass it as the next `answers`
    answers: dict = field(default_factory=dict)


def provider_of(model: str) -> str:
    """'anthropic:claude-sonnet-5-5' -> 'anthropic'. Only the providers this project installs are accepted."""
    provider, _, name = model.partition(":")
    if provider not in KEY_ENV or not name:
        raise PlanningError(
            f"unknown model {model!r}: use anthropic:<model>, google:<model> or ollama:<model>"
        )
    return provider


def needs_key(model: str) -> bool:
    """A cloud model needs its provider's API key; a local Ollama model does not."""
    return bool(KEY_ENV[provider_of(model)])


def make_model(
    model: str | Model, api_key: str | None = None, ollama_url: str | None = None
) -> Model:
    """The Pydantic AI model for 'provider:model' (everything after the first colon is the model's name, so
    'ollama:gemma4:26b' is Ollama's gemma4:26b). `api_key`: the provider's key (None: the provider reads its
    environment variable). `ollama_url`: where Ollama answers. A ready Model (a test's stand-in) is used as it is."""
    if isinstance(model, Model):
        return model
    provider, name = provider_of(model), model.partition(":")[2]
    if provider == "anthropic":
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider

        return AnthropicModel(name, provider=AnthropicProvider(api_key=api_key))
    if provider == "google":
        from pydantic_ai.models.google import GoogleModel
        from pydantic_ai.providers.google import GoogleProvider

        return GoogleModel(name, provider=GoogleProvider(api_key=api_key))
    from pydantic_ai.models.ollama import OllamaModel
    from pydantic_ai.providers.ollama import OllamaProvider

    return OllamaModel(name, provider=OllamaProvider(base_url=ollama_url or OLLAMA_URL))


def local_models(ollama_url: str | None = None, timeout: float = 0.5) -> list[str]:
    """The models a local Ollama has pulled, as 'ollama:<name>'; empty when Ollama is not running."""
    root = (ollama_url or OLLAMA_URL).rstrip("/").removesuffix("/v1")
    try:
        with urllib.request.urlopen(f"{root}/api/tags", timeout=timeout) as reply:
            return [f"ollama:{m['name']}" for m in json.load(reply).get("models", [])]
    except (OSError, ValueError):
        return []


def _messages(history: list) -> list:
    """Our plain-text turns as Pydantic AI messages."""
    return [
        ModelRequest(parts=[UserPromptPart(turn["content"])])
        if turn["role"] == "user"
        else ModelResponse(parts=[TextPart(turn["content"])])
        for turn in history
    ]


def plan_workflow(
    request: str,
    inventory: Inventory,
    *,
    history: list | None = None,
    model: str | Model = MODEL,
    api_key: str | None = None,
    ollama_url: str | None = None,
    mcp_url: str | None = None,
    max_iterations: int = 12,
    on_tool_call: Callable[[str, dict], None] | None = None,
    ask_rack: Callable[[dict], dict | None] | None = None,
    answers: dict | None = None,
) -> PlanResult:
    """Ask the AI to plan `request` against the deck `inventory` reports. `history` is the `conversation` of an
    earlier result, to answer the AI's question or change its plan: `request` is then the person's next words.

    `model` is 'provider:model' (or a ready Pydantic AI Model); `api_key` is that provider's key, `ollama_url` where a
    local Ollama answers. `mcp_url` is the controller's MCP endpoint, where the cell's own tools come from (default
    MCP_URL). `max_iterations` limits the round trips to the model. `on_tool_call(name, args)` is called
    for every tool call as it happens, e.g. to show it in the window. `ask_rack` asks the person about a bay's rack
    and vials when the AI is unsure (`tools.RackAsker`; the window shows a card in the conversation); None: the AI asks in its reply.
    `answers` is the `answers` of an earlier result: what the person said in the dialogs earlier in the conversation
    still holds, and the AI is reminded of it."""
    box = PlanBox()
    earlier = answers or {}
    box.rack_answers.update(earlier.get("racks", {}))
    box.selections.update(earlier.get("selections", {}))
    box.places.update(earlier.get("places", {}))
    said = _said(
        box
    )  # the dialogs' answers, for the AI (the conversation keeps only the turns' text)
    prompt = f"{said}\n\n{request}" if said else request
    controller_tools = MCPToolset(
        mcp_url or MCP_URL
    )  # the cell's own tools, from the controller
    agent = Agent(
        make_model(model, api_key, ollama_url),
        system_prompt=SYSTEM_PROMPT,
        tools=make_tools(
            inventory,
            box,
            ask_rack,
            words="\n".join(
                [t["content"] for t in history or [] if t["role"] == "user"] + [request]
            ),
        ),
        toolsets=[controller_tools],
        model_settings=SETTINGS,
        retries=AgentRetries(
            tools=1, output=2
        ),  # tools: the default; output: room for the nudge below
    )

    @agent.output_validator
    def ask_now(reply: str) -> str:
        """With a dialog at hand, a reply that only promises one is sent back: the dialog has to happen now."""
        if ask_rack is not None and not box.ready and promises_a_dialog(reply):
            raise ModelRetry(
                "you said you would ask the person in a dialog: do it now, with ask_rack_setup or "
                "ask_vial_selection (source, destination or transit wells), before you reply; your reply is only "
                "for what no dialog can answer"
            )
        return reply

    calls: list = []

    async def _loop():
        async with agent.iter(
            prompt,
            message_history=_messages(history or []),
            usage_limits=UsageLimits(request_limit=max_iterations),
        ) as agent_run:
            async for node in agent_run:
                if Agent.is_call_tools_node(node):
                    for part in node.model_response.tool_calls:
                        args = part.args_as_dict()
                        calls.append((part.tool_name, args))
                        if on_tool_call:
                            on_tool_call(part.tool_name, args)
        return agent_run.result

    async def run():
        try:
            await (
                controller_tools.__aenter__()
            )  # connect first, so a missing controller is named as such
        except Exception as exc:  # noqa: BLE001 - whatever the transport raises, the cause is the same
            raise PlanningError(
                f"no workcell controller answers at {mcp_url or MCP_URL} (start it with make ctl): {exc}"
            ) from exc
        try:
            return await _loop()
        finally:
            await controller_tools.__aexit__(None, None, None)

    try:
        result = asyncio.run(run())
    except UsageLimitExceeded as exc:
        raise PlanningError(
            f"the agent was still calling tools after {max_iterations} round trips"
        ) from exc
    except (
        UnexpectedModelBehavior
    ) as exc:  # e.g. a tool's retries used up, or a reply that does not parse
        raise PlanningError(f"the model did not finish: {exc}") from exc

    # Check why the last reply ended before trusting it.
    final = result.all_messages()[-1]
    finish = getattr(final, "finish_reason", None)
    if finish == "content_filter":
        raise PlanningError("the request was declined")
    if finish == "length":
        raise PlanningError("the reply was cut off at max_tokens")

    reply = (result.output or "").strip()
    conversation = [
        *(history or []),
        {"role": "user", "content": request},
        {"role": "assistant", "content": reply or "(no reply)"},
    ]
    return PlanResult(
        spec=box.spec,
        ready=box.ready and box.spec is not None,
        report=box.report,
        reply=reply,
        tool_calls=calls,
        submissions=len(box.attempts),
        conversation=conversation,
        answers={
            "racks": dict(box.rack_answers),
            "selections": dict(box.selections),
            "places": dict(box.places),
        },
    )


def _said(box: PlanBox) -> str:
    """What the person answered in the window's dialogs earlier in this conversation, as a note to the AI."""
    lines = [
        f"- bay {bay} holds a {r.rack_type} rack"
        + (
            f" with vials in {', '.join(r.wells)}"
            if r.wells
            else " with no vials"
            if r.wells == []
            else ""
        )
        for bay, r in sorted(box.rack_answers.items())
    ]
    lines += [
        f"- in bay {bay}, work on the vials in {', '.join(wells) or 'none'} (a choice, not the rack's contents)"
        for bay, wells in sorted(box.selections.items())
    ]
    lines += [
        (
            f"- in bay {bay}, put the vials into {', '.join(wells)}, in this order (destination wells)"
            if role == "destination"
            else f"- in bay {bay}, vials may wait in {', '.join(wells)} (transit wells)"
        )
        for (role, bay), wells in sorted(box.places.items())
    ]
    if not lines:
        return ""
    return (
        "(What I answered in the dialogs earlier, still true; do not ask again:\n"
        + "\n".join(lines)
        + ")"
    )
