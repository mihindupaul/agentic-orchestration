"""The tools the planning agent may use.

A tool is an ordinary Python function. Pydantic AI's `Tool` turns it into a tool definition that is sent to the
model with every request: the function name becomes the tool name, the docstring becomes the description the
model reads to decide when to use it, and the parameters (their types and the docstring's `Args:`, or a Pydantic
model) become the input schema. The model never runs anything itself: it asks for a tool call, the agent loop
validates the arguments against the schema, calls the function, and the return value goes back to the model.
`ModelRetry` sends an error back instead, for the model to correct and call again.

The agent's own tools (planning only, nothing moves). What the cell is and what is on its deck come from the
controller's MCP endpoint instead (`describe_cell`, `rack_inventory`: controller/mcp_server.py), so the agent
carries no description of the cell:
  submit_workflow   hand in the finished spec; it is checked against the schema, then against the deck
                    (validator.py), before it is accepted
  mark_plan_ready   say the accepted spec is the plan to run: nothing left for the person to decide. Only then
                    does the application offer the plan for approval and the run
"""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic_ai import ModelRetry, Tool

from .inventory import Inventory
from .spec import WorkflowSpec
from .validator import Report, validate


@dataclass
class PlanBox:
    """Where submit_workflow leaves the accepted spec, for the code that started the agent."""

    spec: WorkflowSpec | None = None
    report: Report | None = None  # the validator's findings on the accepted spec
    attempts: list = field(default_factory=list)  # every submission, accepted or not
    ready: bool = False  # mark_plan_ready was called for the accepted spec
    ready_note: str = ""  # what the AI said when it marked the plan ready


def make_tools(inventory: Inventory, box: PlanBox) -> list:
    """Build the agent's own tools. They close over `inventory` (where the validator reads the deck) and `box`
    (where the result goes), so the same functions work against the live controller or the demo deck."""

    def submit_workflow(spec: WorkflowSpec) -> str:
        """Hand in the finished workflow spec. Call it once, when the plan is complete and every bay it uses has
        been checked with rack_inventory. The spec is checked against the schema and then against the deck (racks
        present, source wells holding vials, destination wells free or emptied by the plan, no two processes
        sharing wells, a free transit well for every cycle of moves); if it is rejected, fix what the error says
        and submit again. Warnings on acceptance (such as empty wells that will be skipped) belong in your reply
        to the person.
        """
        # The schema check has already happened: a single Pydantic model parameter makes the tool's input schema
        # the WorkflowSpec schema itself, and arguments that do not fit go back to the model with the field errors
        # before this function runs.
        checked = spec
        box.attempts.append(checked)
        report = validate(checked, inventory)  # the deck as it is now
        if not report.ok:
            raise ModelRetry("the cell cannot run this plan:\n" + report.text())
        box.spec, box.report = checked, report
        box.ready, box.ready_note = False, ""  # a new spec has to be marked ready again
        moved = ", ".join(
            f"{pid}: {len(wells)} vials" for pid, wells in report.vials.items()
        )
        if report.routes:
            moved += f"; {len(report.routes)} vial(s) wait in a transit well"
        return f"accepted ({moved})" + (
            "".join(f"\nwarning: {w}" for w in report.warnings)
        )

    def mark_plan_ready(note: str) -> str:
        """Mark the accepted spec as the plan to run. The application offers a plan for approval and the run
        only after this call.

        Call it after submit_workflow has accepted the spec and you have checked it does what the person asked,
        with nothing left for them to decide. Do not call it when you still need an answer from the person (a
        choice between options, a value they must confirm): ask them instead. Submitting a spec again clears it.

        Args:
            note: One sentence for the person approving the plan: what will run.
        """
        if box.spec is None:
            raise ModelRetry("no accepted spec yet: call submit_workflow first")
        box.ready, box.ready_note = True, note
        return f"plan {box.spec.name} is ready for approval"

    # Each tool may be retried a few times in one run: a spec the deck refuses, then a fixed one, then maybe
    # another fix. Beyond that the run stops with an error rather than looping.
    return [
        Tool(submit_workflow, max_retries=5),
        Tool(mark_plan_ready, max_retries=3),
    ]
