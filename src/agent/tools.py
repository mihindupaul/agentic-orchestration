"""The tools the planning agent may use.

A tool is an ordinary Python function. Pydantic AI's `Tool` turns it into a tool definition that is sent to the
model with every request: the function name becomes the tool name, the docstring becomes the description the
model reads to decide when to use it, and the parameters (their types and the docstring's `Args:`, or a Pydantic
model) become the input schema. The model never runs anything itself: it asks for a tool call, the agent loop
validates the arguments against the schema, calls the function, and the return value goes back to the model.
`ModelRetry` sends an error back instead, for the model to correct and call again.

The agent's own tools (planning only, nothing moves). What the cell is and what is on its deck come from the
controller's MCP endpoint instead (`describe_cell`: controller/mcp_server.py), so the agent carries no
description of the cell; what stands on the deck comes from the person:
  submit_workflow   hand in the finished spec; it is checked against the schema, then against the deck
                    (validator.py), before it is accepted
  mark_plan_ready   say the accepted spec is the plan to run: nothing left for the person to decide. Only then
                    does the application offer the plan for approval and the run
  ask_rack_setup    when the request does not say what stands in a bay, ask the person: the window shows a dialog
                    (rack type, a grid of wells to click). The answer is the rack's contents: it goes into the
                    spec (`racks`), the deck the plan relies on (the cell cannot see its racks)
  ask_vial_selection  when the request leaves unclear which of a bay's vials to work on, let the person pick them in
                    the same grid (only wells known to hold a vial can be picked; nothing said about the bay: the
                    rack type too). The answer is a choice: it comes back to the AI to use as the process's source
                    wells, and only its rack type goes into `racks`
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field

from pydantic_ai import ModelRetry, Tool

from .inventory import Inventory
from .spec import RackSetup, WorkflowSpec
from .validator import Report, bays_used, validate


@dataclass
class PlanBox:
    """Where submit_workflow leaves the accepted spec, for the code that started the agent."""

    spec: WorkflowSpec | None = None
    report: Report | None = None  # the validator's findings on the accepted spec
    attempts: list = field(default_factory=list)  # every submission, accepted or not
    ready: bool = False  # mark_plan_ready was called for the accepted spec
    ready_note: str = ""  # what the AI said when it marked the plan ready
    rack_answers: dict = field(
        default_factory=dict
    )  # bay -> RackSetup, what the person answered in the dialog
    selections: dict = field(
        default_factory=dict
    )  # bay -> the vials the person picked to work on


# What the application gives the agent to ask the person about a bay: called with {"purpose", "bay", "question",
# "rack_type", "wells", "rack_types"} and, to choose vials, "available" (the wells holding a vial). `purpose` is
# "setup" (what stands in the bay: the answer is its contents) or "select" (which of its vials to work on: the
# answer is a choice among `available`). It returns {"rack_type", "wells"} as the person chose, or None when they
# gave no answer. It may block until they have answered.
RackAsker = Callable[[dict], dict | None]


def named_in(rack_type: str | None, words: str, catalog: dict) -> bool:
    """Whether the person's `words` name `rack_type`: by its name ("sbs24") or its number of positions ("24-position",
    "24 position", "24-well", "24 well")."""
    if not rack_type or rack_type not in catalog:
        return False
    text = words.lower()
    t = catalog[rack_type]
    n = t["rows"] * t["cols"]
    return rack_type.lower() in text or any(
        f"{n}{sep}{kind}" in text
        for sep in ("-", " ", "")
        for kind in ("position", "well", "place")
    )


def make_tools(
    inventory: Inventory,
    box: PlanBox,
    ask_rack: RackAsker | None = None,
    words: str = "",
) -> list:
    """Build the agent's own tools. They close over `inventory` (where the validator reads the deck), `box`
    (where the result goes) and `ask_rack` (how to ask the person about a bay; None when no one can be asked that
    way), so the same functions work against the live controller or the demo deck, in the window or not. `words` is
    everything the person has said in the conversation: a rack type the AI suggests for a dialog is kept only if
    those words name it, otherwise the dialog opens with none chosen."""

    def submit_workflow(spec: WorkflowSpec) -> str:
        """Hand in the finished workflow spec. Call it once, when the plan is complete and every bay it uses has
        been described by the person (`racks`). The spec is checked against the schema and then against the deck (racks
        present, source wells holding vials, destination wells free or emptied by the plan, no two processes
        sharing wells, a free transit well for every cycle of moves); if it is rejected, fix what the error says
        and submit again. Warnings on acceptance (such as empty wells that will be skipped) belong in your reply
        to the person.
        """
        # The schema check has already happened: a single Pydantic model parameter makes the tool's input schema
        # the WorkflowSpec schema itself, and arguments that do not fit go back to the model with the field errors
        # before this function runs.
        # What the person answered in the rack dialog is what they said: it replaces whatever the spec says about
        # those bays, so a plan cannot drop or change an answer.
        stated = {r.bay: r for r in spec.racks} | box.rack_answers
        checked = spec.model_copy(update={"racks": [stated[b] for b in sorted(stated)]})
        box.attempts.append(checked)
        if ask_rack is not None:
            # The person's word on each bay the plan uses: the cell's report is a check on it (and goes away
            # later), never a stand-in for it. Where a dialog can be shown, a bay the person has said nothing
            # about is asked about before any plan is accepted. Picking the vials to work on in a bay is the
            # person's word on it too: it needs no second question about the whole rack.
            unsaid = [
                b for b in bays_used(checked, with_stated=False) if b not in stated
            ]
            if unsaid:
                raise ModelRetry(
                    f"nobody has said what stands in bay(s) {', '.join(map(str, unsaid))}: call ask_rack_setup "
                    "for each first (or ask_vial_selection, when the person is to pick which vials to work on); "
                    "the cell cannot see its racks. Then submit again"
                )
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

    def ask_rack_setup(
        bay: int,
        question: str,
        rack_type: str | None = None,
        wells: list[str] | None = None,
    ) -> str:
        """Ask the person which rack type stands in a bay and which of its wells hold vials. Call it for every bay
        the plan takes vials from or puts vials into whose rack type and vials the request does not state
        exactly (the cell cannot see its racks, so only the person can say). The
        application shows them a dialog with the rack types and a grid of wells to click; their answer is what
        stands in the bay (not a choice of vials to work on: that is ask_vial_selection) and goes into the spec's
        `racks` for you. Ask once per bay, before submitting.

        Args:
            bay: The bay to ask about.
            question: One sentence for the person: what you need to know.
            rack_type: Your guess from the request's words only (a rack type describe_cell lists), or null.
            wells: Your guess from the request's words only, or null.
        """
        if ask_rack is None:
            return (
                "no dialog can be shown here: ask the person in your reply which rack type stands in bay "
                f"{bay} and which wells hold vials"
            )
        earlier = _answered(bay)
        if earlier:  # the person has said their word on this bay: never ask twice
            return earlier
        catalog = inventory.capabilities()["deck"]["rack_types"]
        if not named_in(rack_type, words, catalog):
            rack_type = (
                None  # nobody named it: the person chooses, nothing is chosen for them
            )
        answer = ask_rack(
            {
                "purpose": "setup",
                "bay": bay,
                "question": question,
                "rack_type": rack_type,
                "wells": wells,
                "rack_types": catalog,
            }
        )
        if not answer:
            return (
                f"the person closed the dialog without answering for bay {bay}: ask in your reply, and do not "
                "assume a rack type or vials"
            )
        if answer["rack_type"] not in catalog:
            raise ModelRetry(
                f"the dialog answered an unknown rack type {answer['rack_type']!r}"
            )
        said = RackSetup(
            bay=bay, rack_type=answer["rack_type"], wells=answer.get("wells")
        )
        box.rack_answers[bay] = said
        return json.dumps(
            {
                "bay": bay,
                "rack_type": said.rack_type,
                "wells": said.wells,
                "count": len(said.wells or []),
                "note": "the person's answer; it is put into the spec's racks when you submit",
            }
        )

    def ask_vial_selection(
        bay: int, question: str, wells: list[str] | None = None
    ) -> str:
        """Let the person pick which of a bay's vials to work on, when the request leaves the choice unclear ("weigh
        some of the vials in bay 4", "the light ones", "a few from each column"). The window shows the bay's rack
        as a grid where only wells holding a vial can be picked. The answer is the person's choice of vials to
        process, not what the rack holds: use it for the process's source wells. What stands in the bay is
        ask_rack_setup's question, not this one.

        Args:
            bay: The bay to choose vials from.
            question: One sentence for the person: which vials, for what.
            wells: Your guess from the request's words only, or null.
        """
        if ask_rack is None:
            return f"no dialog can be shown here: ask the person in your reply which vials of bay {bay} to work on"
        if (
            bay in box.selections
        ):  # chosen already: the same question again gets the same answer
            return _answered(bay)
        said = box.rack_answers.get(bay)
        # Wells known to hold vials: only those can be picked. Nothing said about the bay: the person picks the rack
        # type and the vials, any well.
        kind = said.rack_type if said is not None else None
        available = (
            list(said.wells) if said is not None and said.wells is not None else None
        )
        answer = ask_rack(
            {
                "purpose": "select",
                "bay": bay,
                "question": question,
                "rack_type": kind,
                "wells": wells,
                "available": available,
                "rack_types": inventory.capabilities()["deck"]["rack_types"],
            }
        )
        if not answer:
            return (
                f"the person closed the dialog without choosing vials in bay {bay}: ask in your reply, and do not "
                "guess which vials"
            )
        chosen = [w for w in answer["wells"] if available is None or w in available]
        box.selections[bay] = chosen
        if (
            said is None
        ):  # the rack type the person picked is said now; which other wells hold vials is not
            box.rack_answers[bay] = RackSetup(
                bay=bay, rack_type=answer["rack_type"], wells=None
            )
        return json.dumps(
            {
                "bay": bay,
                "chosen": chosen,
                "count": len(chosen),
                "note": "the vials the person chose to work on: use them as the process's source wells "
                "(`wells`). This is a choice, not what the rack holds.",
            }
        )

    def _answered(bay: int) -> str:
        """The person's earlier answer about `bay`, as the tool's reply ("" when there is none)."""
        if bay in box.selections:
            chosen = box.selections[bay]
            return json.dumps(
                {
                    "bay": bay,
                    "chosen": chosen,
                    "note": "the person already picked the vials to work on in this bay: use them as the source "
                    "wells and do not ask about this bay again. That is all the plan needs from the person about "
                    "this bay; nothing to flag",
                }
            )
        said = box.rack_answers.get(bay)
        if said is not None:
            return json.dumps(
                {
                    "bay": bay,
                    "rack_type": said.rack_type,
                    "wells": said.wells,
                    "note": "the person already said what stands in this bay: do not ask again",
                }
            )
        return ""

    # Each tool may be retried a few times in one run: a spec the deck refuses, then a fixed one, then maybe
    # another fix. Beyond that the run stops with an error rather than looping.
    return [
        Tool(submit_workflow, max_retries=5),
        Tool(mark_plan_ready, max_retries=3),
        Tool(ask_rack_setup, max_retries=2),
        Tool(ask_vial_selection, max_retries=2),
    ]
