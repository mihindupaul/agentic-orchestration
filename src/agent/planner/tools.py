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
  ask_rack_setup    when the request does not say what stands in some bays, ask the person about all of them at once:
                    the window shows one card in the conversation, a tab per bay (rack type, a grid of wells to click). The answers are
                    the racks' contents: they go into the spec (`racks`), the deck the plan relies on (the cell
                    cannot see its racks)
  ask_vial_selection  let the person pick wells of a bay in the same grid: which vials to work on (source: only wells
                    known to hold a vial), where vials go (destination: `count` wells in the order picked) or where
                    they wait during a swap (transit: free wells only). Nothing said about the bay: the rack type
                    too. The answer is a choice: it comes back to the AI to use as source, destination or transit
                    wells, and only its rack type goes into `racks`
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field
from pydantic_ai import ModelRetry, Tool

from ..inventory import Inventory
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
    places: dict = field(
        default_factory=dict
    )  # (role, bay) -> the wells the person picked as destinations or transit wells, in order


class BayGuess(BaseModel):
    """A bay to ask about, with the AI's guess from the request's words only."""

    bay: int
    rack_type: str | None = Field(
        None, description="a rack type describe_cell lists, or null"
    )
    wells: list[str] | None = Field(
        None, description="the wells holding vials, or null"
    )


# What the application gives the agent to ask the person about the deck. For "setup" (what stands in some bays: the
# answers are their contents) it is called with {"purpose", "question", "bays": [{"bay", "rack_type", "wells"}],
# "rack_types"} and returns {bay: {"rack_type", "wells"}}; for "select" (which of a bay's vials to work on: a choice)
# with {"purpose", "bay", "question", "rack_type", "wells", "available", "rack_types"} and returns {"rack_type",
# "wells"}. None when the person gave no answer. It may block until they have answered.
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


# A reply that says a dialog will come instead of calling the tool: "I'll show you the grid", "let me ask you".
_PROMISED_DIALOG = re.compile(
    r"\b(i\s*('ll|will)|let me)\s+(then\s+)?(ask|show|open|present|bring up|let you (pick|choose|click|select))\b",
    re.IGNORECASE,
)


def promises_a_dialog(reply: str) -> bool:
    """Whether the AI's reply says it will ask the person something in a dialog (which it can only do by calling
    the tool, during its turn)."""
    return bool(_PROMISED_DIALOG.search(reply))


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
        # What the person answered in the rack panel is what they said: it replaces whatever the spec says about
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
                    "once with all of them first (or ask_vial_selection, when the person is to pick which vials to work on); "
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

    def ask_rack_setup(question: str, bays: list[BayGuess]) -> str:
        """Ask the person what stands in some bays: each bay's rack type and which of its wells hold vials. Call it
        once, with every bay the plan takes vials from or puts vials into whose rack type and vials the request does
        not state exactly (the cell cannot see its racks, so only the person can say). The application shows them
        one dialog with a tab per bay (rack types and a grid of wells to click); their answers are what stands in
        those bays (not a choice of vials to work on: that is ask_vial_selection) and go into the spec's `racks`
        for you. Bays they already described are not asked again: their earlier answers come back.

        Args:
            question: One sentence for the person: what you need to know.
            bays: Every bay to ask about, each with your guess from the request's words only, or nulls.
        """
        wanted = list({b.bay: b for b in bays}.values())  # one entry per bay
        if ask_rack is None:
            names = ", ".join(str(b.bay) for b in wanted)
            return (
                f"no dialog can be shown here: ask the person in your reply which rack type stands in bay(s) {names} "
                "and which wells hold vials"
            )
        catalog = inventory.capabilities()["deck"]["rack_types"]
        earlier = {
            b.bay: json.loads(_answered(b.bay)) for b in wanted if _answered(b.bay)
        }
        ask = [
            b for b in wanted if b.bay not in earlier
        ]  # the person has said their word on the others
        answers = {}
        if ask:
            reply = ask_rack(
                {
                    "purpose": "setup",
                    "question": question,
                    "bays": [
                        {
                            "bay": b.bay,
                            # a guess nobody named is dropped: the person chooses, nothing is chosen for them
                            "rack_type": b.rack_type
                            if named_in(b.rack_type, words, catalog)
                            else None,
                            "wells": b.wells,
                        }
                        for b in ask
                    ],
                    "rack_types": catalog,
                }
            )
            if not reply:
                return json.dumps(
                    {
                        "earlier": earlier,
                        "note": "the person closed the dialog without answering for bay(s) "
                        + ", ".join(str(b.bay) for b in ask)
                        + ": ask in your reply, and do not assume a rack type or vials",
                    }
                )
            for bay, answer in reply.items():
                if answer["rack_type"] not in catalog:
                    raise ModelRetry(
                        f"the dialog answered an unknown rack type {answer['rack_type']!r}"
                    )
                said = RackSetup(
                    bay=bay, rack_type=answer["rack_type"], wells=answer.get("wells")
                )
                box.rack_answers[bay] = said
                answers[bay] = {
                    "rack_type": said.rack_type,
                    "wells": said.wells,
                    "count": len(said.wells or []),
                }
        return json.dumps(
            {
                "answers": answers,
                "earlier": earlier,
                "note": "the person's answers; they are put into the spec's racks when you submit. They say what "
                "stands in the bays, not which vials to work on or where they go: if the request leaves that open "
                "(a number of vials, 'different locations'), ask with ask_vial_selection next, never pick for the "
                "person",
            }
        )

    def ask_vial_selection(
        bay: int,
        question: str,
        wells: list[str] | None = None,
        role: Literal["source", "destination", "transit"] = "source",
        count: int | None = None,
        paired_with: list[str] | None = None,
        exclude: list[str] | None = None,
        freed: list[str] | None = None,
    ) -> str:
        """Let the person pick wells of a bay in its rack's grid, for one of three roles:

        - source: which of the bay's vials to work on, when the request leaves the choice unclear ("weigh some of
          the vials in bay 4", "the light ones"). Only wells holding a vial can be picked. Use the answer as the
          process's source `wells`.
        - destination: where vials end up, when the request does not say (it names no wells, and neither "back"
          nor "the same positions"). The person picks `count` wells in order, the first for the first vial of
          `paired_with`, and so on; only free wells, or wells the plan empties first (a swap), can be picked.
          Use the answer as the destination `wells`, in that order.
        - transit: free wells where vials wait during the run, e.g. a third place when swapping full racks (one
          per cycle). The person picks `count` free wells. Put them in the spec's `transit`.

        Every answer is the person's choice, not what the rack holds: what stands in the bay is ask_rack_setup's
        question.

        Args:
            bay: The bay to pick wells in.
            question: One sentence for the person: which wells, for what.
            wells: Your guess from the request's words only, or null.
            role: "source", "destination" or "transit".
            count: How many wells to pick: for source, the number of vials the request names ("3 vials"), or
                null; for destination and transit, required (the number of vials, or of cycles).
            paired_with: For destination: the vials they receive, in order, as "bay well" ("3 A1"), shown to
                the person next to their picks.
            exclude: For transit: wells of this bay the plan already takes vials from or puts vials into.
            freed: For destination: wells of this bay whose vials the plan moves out first (a swap), unless the
                person picked them in a dialog already.
        """
        placing = role != "source"
        what = {
            "source": "which vials of",
            "destination": "where in",
            "transit": "which free wells of",
        }[role]
        if ask_rack is None:
            return f"no dialog can be shown here: ask the person in your reply {what} bay {bay} to use"
        if placing and (count is None or count < 1):
            raise ModelRetry(
                f"say how many wells the person is to pick ({role}: count)"
            )
        if (
            not placing and bay in box.selections
        ):  # chosen already: the same question again gets the same answer
            return _answered(bay)
        if placing and (role, bay) in box.places:
            return json.dumps(
                {
                    "bay": bay,
                    "role": role,
                    "chosen": box.places[(role, bay)],
                    "note": f"the person already picked these {role} wells: use them, do not ask again",
                }
            )
        said = box.rack_answers.get(bay)
        catalog = inventory.capabilities()["deck"]["rack_types"]
        kind = said.rack_type if said is not None else None
        known = (
            list(said.wells) if said is not None and said.wells is not None else None
        )
        # source: only wells known to hold a vial (nothing said: any well); destination: any well; transit: wells
        # neither holding a vial nor used by the plan
        available = known if not placing else None
        taken = []
        if (
            role == "destination" and known is not None
        ):  # a well holding a vial the plan does not move out
            leaving = set(box.selections.get(bay, ())) | {
                w.upper() for w in freed or ()
            }
            taken = sorted(set(known) - leaving)
        if role == "transit":
            taken = sorted(
                set(known or ())
                | {w.upper() for w in exclude or ()}
                | set(box.selections.get(bay, ()))
                | set(box.places.get(("destination", bay), ()))
            )
        if role == "transit" and kind in catalog:
            size = catalog[kind]["rows"] * catalog[kind]["cols"]
            if size - len(taken) < count:  # no dialog with nothing to pick
                return (
                    f"bay {bay} has {max(size - len(taken), 0)} free well(s) the plan does not use, by what the "
                    f"person said: ask for transit wells in another bay the plan does not use"
                )
        answer = ask_rack(
            {
                "purpose": "select",
                "role": role,
                "bay": bay,
                "question": question,
                "rack_type": kind,
                "wells": wells,
                "available": available,
                "taken": taken,
                "count": count,
                "paired_with": paired_with,
                "rack_types": catalog,
            }
        )
        if not answer:
            return (
                f"the person closed the dialog without choosing {what} bay {bay} to use: ask in your reply, and do "
                "not guess"
            )
        chosen = [
            w
            for w in answer["wells"]
            if (available is None or w in available) and w not in taken
        ]
        if (
            said is None
        ):  # the rack type the person picked is said now; which wells hold vials is not
            box.rack_answers[bay] = RackSetup(
                bay=bay, rack_type=answer["rack_type"], wells=None
            )
        if not placing:
            box.selections[bay] = chosen
            note = (
                "the vials the person chose to work on: use them as the process's source wells (`wells`). This "
                "is a choice, not what the rack holds."
            )
        elif (
            not chosen
        ):  # nothing usable picked: not an answer, so the question may be asked again
            return (
                f"the person picked no usable {role} wells in bay {bay}: ask again (maybe in another bay) or in "
                "your reply"
            )
        else:
            box.places[(role, bay)] = chosen
            note = (
                "the wells the person chose as destinations, in order: use them as the destination `wells` of "
                "the vials they were paired with, in this order."
                if role == "destination"
                else "the free wells the person chose for vials to wait in: put them in the spec's `transit`."
            )
        return json.dumps(
            {
                "bay": bay,
                "role": role,
                "chosen": chosen,
                "count": len(chosen),
                "note": note,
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
    # Sequential: Pydantic AI runs the tool calls of one reply side by side, each in a thread, unless a tool is
    # sequential. These share the box (the spec, the person's answers), and two questions at once would open two
    # cards in the window, so each runs alone, in the order the AI called them.
    return [
        Tool(submit_workflow, max_retries=5, sequential=True),
        Tool(mark_plan_ready, max_retries=3, sequential=True),
        Tool(ask_rack_setup, max_retries=2, sequential=True),
        Tool(ask_vial_selection, max_retries=2, sequential=True),
    ]
