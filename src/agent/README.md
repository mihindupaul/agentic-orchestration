# The planning agent

A person describes vial work in plain words; the agent turns it into a **workflow spec** that plain code checks,
compiles into an Orca workflow and runs after a person approves it. The model plans; it never runs anything,
and it is not called while a plan runs.

```
request ──> planner ──> WorkflowSpec ──> validator ──> approval ──> compiler ──> Orca ──> controller ──> cell
            (AI + tools)      (data)       (the deck)    (a person)   (plain code)
```

Built step by step:

| Step | Part | State |
|---|---|---|
| 1 | Planner: system prompt + tools + Pydantic AI's agent loop -> `WorkflowSpec` | done |
| 2 | Compiler: `WorkflowSpec` -> Orca workflow built at runtime, with per-vial rules | done |
| 3 | Validator: the spec against the live deck, errors the AI can fix | done |
| 4 | Approval and execution on the simulator (the window's Run step) | done |
| 5 | Qt window: chat with the AI, the confirmed plan, run, status, stop | done |
| 6 | Evals: the example requests run as a set, to measure prompt and model changes | next |

| File | What it does |
|---|---|
| `planner/` | everything that makes and checks a plan, without Qt: the spec, the agent loop, its tools, the validator |
| `planner/spec.py` | the `WorkflowSpec`: the only shape a plan can take (processes, steps from a fixed menu, rules) |
| `inventory.py` | where the deck state comes from: the live controller, or a fixed demo deck |
| `planner/tools.py` | the agent's own tools: `submit_workflow`, `mark_plan_ready`, `ask_rack_setup` (asks the person what stands in some bays, all in one panel in the window with a tab per bay), `ask_vial_selection` (lets the person pick, in the same grid, which vials to work on, where they go, or where they wait during a swap) (the cell's, `describe_cell` and `describe_configuration`, come from the controller over MCP; what stands on the deck comes from the person) |
| `planner/prompts/system_prompt.md` | the system prompt |
| `planner/agent_loop.py` | the model call (Pydantic AI: Claude or Gemini), the checks on its result, the conversation |
| `planner/validator.py` | the spec against the cell's capability model (bays, wells of the racks in them, operations, parameter limits, measured values) and the deck: racks present, vials there, destination wells free or emptied, no sharing, transit wells for swaps |
| `ui.py` | the window (PySide6) |
| `chat_view.py` | how the window shows the conversation: your messages and the AI's replies as chat bubbles, tool calls and failures as lines, a confirmed plan green with Details and Run this |
| `plan_view.py` | how the window shows a plan: its structure (Details), the job size and the deck check |
| `settings_dialog.py` | the window's settings behind ⚙ (model, API keys, controller, demo deck) and the controller check for the status pill |
| `workers.py` | the window's background threads: a planning turn, building Orca's driver layer, running a plan |
| `rack_panels.py` | the window's rack panels, shown as cards in the conversation: one for what stands in the bays (a tab per bay), one to pick wells (which vials, where they go, where they wait) |
| `scheduler/compiler.py` | spec -> Orca topology and workflow, one thread per vial; evaluates the rules; runs it |
| `scheduler/` | Orca's driver plug-in for the workcell (`cell.py`, `core.py`) and Orca embedded in this process (`embedded.py`: no daemon, no orca-client); see [`docs/orca-integration.md`](../../docs/orca-integration.md) |
| `examples.py` | loads the example requests in [`examples/agent_requests/`](../../examples/agent_requests/) |

## How an agent like this works

**The model never acts; it asks.** The AI only ever answers with text or with a request to call a tool. Our
code decides whether to run it, runs it, and sends the result back. Everything that can move hardware stays
in our code.

**Three things shape what the AI does**, and all three are sent with every request:

- the **system prompt** (`planner/prompts/system_prompt.md`): the job, how to write a spec, how to plan, and when *not*
  to submit. It describes the job and the reasons, not a script of every case, and nothing about this cell.
- the **tools**: each one is a name, a description and an input schema. The AI chooses a tool by its
  description, so the description says what the tool is for and when to use it. What the AI needs to know comes
  from the cell itself: the controller's MCP endpoint publishes `describe_cell` (and
  `describe_configuration`, the whole configuration, which the AI reports when asked to describe the
  workcell), and
  Pydantic AI's MCP client (`MCPToolset`) offers them to the AI next to the agent's own tools (`planner/tools.py`): how
  it hands in its result (`submit_workflow`) and how it says the result is final (`mark_plan_ready`). With the
  demo deck, the window serves the same MCP endpoint itself, over a fixed deck.
- the **request**: the person's words, as the first user message.

**Pydantic AI runs the agent loop** (`Agent.iter` in `planner/agent_loop.py`): send the request, run the tools the AI asks
for, send the results back, repeat until it answers without a tool call. The same loop, tools and message format
work for every provider, so switching between Claude and Gemini is a setting, not a code change. The person's
words and the AI's replies are kept as plain text, so a conversation can even carry on with another model.

**The output is data with a schema.** `submit_workflow`'s input schema is the `WorkflowSpec` Pydantic model,
so the same class describes the spec to the AI, checks what it sends, and is what the compiler reads. A
spec that does not fit is rejected with the exact field errors, and the AI corrects it.

**The cell and the deck are checked in plain code.** The schema only gives the shape of a plan; nothing in it
knows this cell. `submit_workflow` runs the validator, which reads the cell's capability model first: a bay the
cell does not have, a well the rack in that bay does not have, a step no instrument offers, a value outside an
operation's declared limits (heat at 150 C), or a rule testing a value no earlier step measures come back to the AI
as errors naming the cell's limits. Then the deck: a missing rack, an empty row, a destination well already taken
or two processes sharing wells. Empty
wells inside a row are warnings: those wells are skipped, and the compiler builds threads only for wells that
hold a vial. The deck is checked once more just before a run, since it may have changed since planning.

**Logic is data too.** "Do not heat vials under 10 g" or "heat codes starting with 10 to 80 C" become *rules*
on a step: one test on a value an earlier step measured (`grams < 10`, `code starts with "10"`), and an
outcome from a fixed list (skip the step, or run it with changed values). The spec checks that a rule only
tests something measured before it. While the plan runs, each vial's thread waits until its earlier steps
have finished (an event the previous action emits), then decides in plain code, before the vial moves: a vial
that skips the heat never goes to the heater. The same goes for where a vial ends up: *routes* on a process ("over
1 g to bay 8, otherwise back to its own well") are decided once its steps are done, and the vial is parked in the
chosen well; the thread may end in any of them (Orca takes a list of end candidates). Growing what the agent can
express means adding a test or an outcome in code, once, for every plan after it.

**Vials go where the person says.** A destination is a bay (the source bay too) and the same wells, other rows,
other columns or chosen wells, paired with the source in order. A destination well may hold a vial now if the
plan moves that vial away: Orca does not put a vial into a well until the one there has been picked, and a vial
whose destination is still full waits, before its first step, until that vial has left (otherwise the two could
block each other at an instrument). A swap ("row A with row H") is a cycle no waiting can solve: one vial of each
cycle has to stand somewhere else first. The AI picks those **transit wells** from wells the person said are empty (and
used by nothing else in the plan) and lists them in the spec; the validator checks them and gives one to each
cycle, and that vial parks there (`orca.park`) before its steps. Without enough transit wells the spec comes back
to the AI with the cycles named.

**The compiler is plain code** (`scheduler/compiler.py`): the spec's bays and wells become the Orca topology, each vial a
thread from its source well to its destination well, each step an action at its instrument. A heat step waits
for the heater's own completion (stable at the target), then holds. The heater stays at the last target between
vials (it does not cool back down) and is switched off when the run ends.

**A plan runs only once the AI marks it ready.** An accepted spec is not yet a plan to run: the AI calls
`mark_plan_ready` when the spec does what the person asked and nothing is left for them to decide. Only then
does the window offer **Run this**. An accepted spec that is not marked ready means the AI wants an answer
first: it asks in the conversation, and the next message answers; a new submission clears the mark.

**The AI may ask instead of planning.** When something is missing (no temperature given) or the cell cannot
do what was asked, the AI replies without a spec. The reply shows in the window's conversation, and the next
message continues the same conversation: the AI sees every earlier turn and plans again.

**The AI stays on its job.** A message that is not about planning for the workcell (a general question, small
talk) gets no tool calls and no answer, just a short light-hearted line of its own pointing back to
planning (example 15).

**Check how the reply ended before trusting it** (`planner/agent_loop.py`): a reply that was declined (`content_filter`),
cut off (`length`), still calling tools at the request limit, or a tool's retries used up are errors, not plans.

**Asking about the deck.** Which rack stands in a bay, and which wells hold vials, is something the person knows
and the request may leave unclear ("the vials in bay 4": which rack? how many?). The cell cannot see its racks, so the person's
word is the deck: plain code insists on it, and `submit_workflow` refuses a spec until every bay it uses has been
described, in the request or in a rack panel. For the bays the request does not describe, the AI calls `ask_rack_setup` once, and
the window shows one card in the conversation, under the AI's question, with a tab per bay: a drop-down of the rack types the cell publishes
(largest first; none chosen unless the person named one), a grid of that rack's wells to click (a pressed well holds
a vial), and Select all, Select none and Invert. A tab is ticked once its bay has a rack type, and Answer waits for every
bay, so the person answers them all at once (Skip leaves the question to the AI's reply). The
planner's thread waits while the card is open (it runs on the window's thread; a blocking Qt connection hands the
answer back). Plain code then puts the answer into the spec (`racks`), so the AI cannot drop or change
it, and the person's answer shows in the conversation and in the plan's Details. The plan is checked against what the person
said; before a run the agent tells the controller which rack stands in each bay (`set_rack`), and a deck that
differs fails the run where the arm finds out (an empty grip, a collision), for an operator to look at. The same grid answers a second, different question: `ask_vial_selection` lets the person pick which of a bay's
vials to work on when the request leaves the choice open. Then the rack type is fixed and only wells said to hold a vial can be picked (nothing said about the bay yet: the
person picks the rack type and any wells), and the answer is a choice the AI uses as source wells, never the rack's contents; the panel's
banner and the conversation line say which question it was. The same tool asks where vials go when the request
does not say ("swap 3 vials of bay 3 with bay 2": where in bay 2?): the person picks exactly as many wells as there
are vials, in order, and sees which vial goes to which well as they click. It also asks for transit wells, free
wells where vials wait when moves form a cycle (swapping full racks needs a third bay): wells holding a vial or used
by the plan are grey. This
is the kind of thing a general-purpose AI client cannot do for you: the question, the panel and the check are
built for this cell's job.

## Settings and why

- The model is `provider:model`, chosen under ⚙: `anthropic:claude-sonnet-5-5` by default, other Claude models, or
  Gemini (`google:...`). The picker offers a few (`MODELS` in `planner/agent_loop.py`) and takes any other name of the two
  providers. Sonnet costs half as much per token as Opus 5.5, and planning against a fixed menu of steps is well
  within its reach. Comparing models on the same examples is the point of having more than one.
- Thinking `high` (`SETTINGS` in `planner/agent_loop.py`): one provider-neutral setting that Pydantic AI maps for each model
  (adaptive thinking on Claude, a thinking budget on Gemini).
- No forced tool choice: the system prompt says when to submit, and when not to.
- Tool retries: a spec the deck refuses goes back to the AI to fix, up to 5 times in one run (`planner/tools.py`).

## Try it

```
make sim-up   # or the VM: ros2/vm/deploy.sh
make ctl      # the controller service (SIM_HOST=192.168.64.4 for the VM)

make agent-ui # the window (or uv run --all-extras python -m agent.ui); the model and your API key go under ⚙
```

**The window** has two steps, one page each, with a step bar on top (**1 Describe › 2 Run**):

1. **Describe**: a chat with the AI. Type what you want in the message box at the bottom and **Send** (Enter;
   Shift+Enter for a new line), or **pick from this list**: an example is sent at once, as a new conversation.
   The conversation shows your messages, the AI's replies and each tool call it makes, in order (planning is the
   only time the AI is involved; the Run step's feed is Orca's alone). When the AI asks something, answer with
   the next message.
   A confirmed plan shows in green: the AI's words, the job size and the deck check, with **Details** (the
   plan's structure as a tree in a popup: processes, steps, rules, routes, transit wells) and **Run this**,
   which goes to the Run step with that plan (an earlier one too, after refining). Not right? Another message
   ("make it 50 C") refines it in the same conversation. **New conversation** starts again; it and the examples
   work while the AI is still planning too (that answer is dropped when it comes).
2. **Run**: **Run on the cell** asks for approval, checks the deck once more and runs; Orca's phase, every vial's
   status (code, grams, temperature, the rule or route that decided) and a feed of what Orca does. After a
   completed run, **Run again** runs the same plan once more (a swap swaps back); the deck is checked first, so a
   plan that no longer fits is refused with the reason. **Stop** uses Orca's operator stop and switches the heater
   off; a vial in an instrument or the gripper at that moment stays there.

The **⚙** at the top right sets the **AI model**, an **API key** for each provider (Anthropic, Google), the
controller's host and port, and **Demo deck** (plan without the controller; such a plan can be reviewed but not
run). The model and keys are kept with Qt's `QSettings`: for this user on this computer, in plain text in the
system's settings store (on macOS a preferences file in `~/Library/Preferences`), never in the repository.
Clearing a key field forgets that key. Without a saved key the window uses the provider's environment variable
(`ANTHROPIC_API_KEY`; `GEMINI_API_KEY` or `GOOGLE_API_KEY`), and with neither, Send says which key is missing and
where to put it. The pill next to the gear shows every few seconds whether the controller answers: green
connected, amber with a fault latched, red not connected, grey demo deck.

**Example requests** live in [`examples/agent_requests/`](../../examples/agent_requests/), one per feature:
**pick from this list** in the window sends one. A request is a paragraph (`.txt`) or a structured document
(`.md`: headings, a table of the deck, numbered steps), shown formatted in the conversation. Each says whether a
plan should come back (`expect: plan` or `expect: no plan`). Edit them or add your own.

Planning calls the API and costs a little; running a plan does not. The tests (`tests/agent/`) replace the API
with a stand-in and cost nothing.
