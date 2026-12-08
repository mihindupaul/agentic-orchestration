"""The planning agent: a person describes vial work in plain words, the agent turns it into a workflow
that the cell can run.

The model only ever produces data, a WorkflowSpec. Plain code does everything that has to be right:

    request ──> agent loop (AI + tools) ──> WorkflowSpec ──> validator ──> compiler ──> approval ──> run
                 step 1                         spec.py        step 3       step 2      step 4

  planner/       making and checking a plan (no Qt):
    spec.py        the WorkflowSpec: the only shape a plan can take (processes, steps from a fixed menu, rules)
    agent_loop.py  the model call (Pydantic AI's agent loop: Claude or Gemini) and the checks on its result
    tools.py       the agent's own tools: submit_workflow, mark_plan_ready, ask_rack_setup, ask_vial_selection (the
                   cell's own, describe_cell and describe_configuration, come from the controller's MCP endpoint;
                   what stands on the deck comes from the person)
    prompts/       the system prompt
    validator.py   the spec against the cell's capability model and the deck the person stated
  inventory.py   what the cell is: from the live controller, or its declaration alone (the demo)
  ui.py          the window: Describe > Run (make agent-ui, or uv run --all-extras python -m agent.ui)
  rack_panels.py  the window's rack panels (cards in the conversation): what stands in the bays, and wells to pick
                 (vials, destinations, transit)
  chat_view.py   how the window shows the conversation: chat bubbles, tool calls, a confirmed plan in green
  plan_view.py   how the window shows a plan: its structure (Details) and the job size and deck check
  settings_dialog.py  the window's settings (⚙: model, keys, controller, demo deck) and the controller check
  workers.py     the window's background threads: planning, building Orca's driver layer, running a plan
  scheduler/     the compiler (WorkflowSpec -> Orca topology + workflow; rules are evaluated per vial), Orca's
                 driver plug-in for the workcell, and Orca embedded in this process (needs Orca)

Needs the `agent` extra (anthropic, pydantic) and API credentials; the tests need neither.
"""

# Loaded on first use, so `agent.scheduler.core` (Orca- and SDK-free) imports without the agent extra.
_EXPORTS = {
    "plan_workflow": "planner.agent_loop",
    "PlanResult": "planner.agent_loop",
    "PlanningError": "planner.agent_loop",
    "WorkflowSpec": "planner.spec",
    "ControllerInventory": "inventory",
    "DemoInventory": "inventory",
}
__all__ = list(_EXPORTS)


def __getattr__(name: str):
    if name in _EXPORTS:
        from importlib import import_module

        return getattr(import_module(f".{_EXPORTS[name]}", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
