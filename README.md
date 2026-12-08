# Agentic lab automation

An AI agent that plans lab-automation workflows with custom tools, asks the human to clarify before it plans, and
runs the approved plan on a simulated workcell.

[![Watch the demo on YouTube](https://img.youtube.com/vi/zt8w7BbDiQU/maxresdefault.jpg)](https://youtu.be/zt8w7BbDiQU)

▶ [Watch the demo on YouTube](https://youtu.be/zt8w7BbDiQU)

You describe a job in plain words, such as "swap 5 vials of bay 3 with bay 2". The agent asks about whatever the
request leaves open, in panels made for the job, and writes the plan as data. Plain code then checks the plan,
and once you approve it, the cell runs it with no further model calls. The workcell is imaginary, designed from
scratch for education: a SCARA arm, a balance, a barcode scanner, a heated well and eight bays for SBS-footprint
racks in six formats. It comes with a simulator (ROS 2 and RViz), a controller and an Orca driver plug-in.

```
"scan and weigh row C, skip the heat under 2 g"
        │
planning agent ──(spec, checked, approved)──> Orca ──(driver plug-in)──> workcell controller ──TCP──> devices
  src/agent            compiled at runtime            agent/scheduler    src/controller            src/simulator
  (Claude or Gemini)                                                        (Mac)                     (ROS2 + RViz)
        ▲                                                                     │
        └── MCP: the cell describes itself (describe_cell, describe_configuration) ┘
```

The split is deliberate. The devices are kept simple: the arm moves to x, y, z and opens or closes its gripper,
the instruments read or heat whatever is in front of them. No device is assumed to finish at once: an instrument
acknowledges a command straight away and reports its completion later (a heat completes when the heater is stable
at its target), matched to the request by an id. The controller on the Mac owns everything that knows the cell:
the deck, declared in code (where each bay and station is, the rack types and where their wells are), labware
operations such as "pick 3 A1" or "place scanner",
and a small service that owns the hardware and runs one operation per instrument at a time. It also describes the
cell to the planning agent over MCP (Model Context Protocol), so the agent carries no description of the cell of
its own. What stands in each bay is not something a deck can see: the person says it, and the controller is told
before a run. Rack jobs are not in the controller: they are Orca workflows built from its operations.

## Quick start
Needs [Docker](https://docs.docker.com/get-docker/) (running), [uv](https://docs.astral.sh/uv/) and an
[Anthropic API key](https://console.anthropic.com/) (or a
[Gemini API key](https://aistudio.google.com/apikey)).
```
git clone https://github.com/mihindupaul/agentic-orchestration.git && cd agentic-orchestration
make sim-up sim-view                       # simulator + 3D view in your browser (first build: a few minutes)
make ctl                                   # the controller (API :8700, MCP :8710); leave it running, then:
make agent-ui                              # model and API key under ⚙, then pick an example and Run on the cell
```
The window keeps the model and keys on your computer (Qt's settings, outside the repository); a key exported
as `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` works too. There is no install step: the first `make ctl` or
`make agent-ui` has uv build the environment (`.venv`, Python 3.12, every extra, the versions in `uv.lock`);
`uv sync --all-extras` does it up front.
Between demo runs, `make sim-reset` puts the demo deck back (a rack of every format in bays 1-8) in
under a second.
More: `make test` runs the tests; [`src/agent/README.md`](src/agent/README.md) explains the agent;
[`docs/orca-integration.md`](docs/orca-integration.md) how the cell appears in Orca, and lessons learned;
[`ros2/vm/README.md`](ros2/vm/README.md) a full VM instead of Docker.

## How it works
1. **Request.** You type what should happen, in plain words, in the agent's window.
2. **Clarify.** The agent (Claude by default, through [Pydantic AI](https://github.com/pydantic/pydantic-ai))
   learns the cell from the controller (`describe_cell`, over MCP). It asks about anything the request leaves open
   with tools of its own, instead of guessing:
   - `ask_rack_setup`: one panel for every bay it needs, with a tab per bay. Each tab has a rack-type picker and
     a clickable well grid for the wells that hold vials. The cell cannot see its vials, so your answer is what
     the plan relies on.
   - `ask_vial_selection`: a clickable well grid for picking which vials to work on (source), where they go
     (destination, picked in order) or where they wait during a swap (transit wells).
3. **Plan.** The agent hands in a workflow spec with `submit_workflow`. A spec is data, never code: steps from a
   fixed menu (scan, weigh, heat), per-vial rules and routes ("skip the heat for vials under 2 g"), and
   destination wells. Plain code checks it against the cell's model, read live from the controller (bays, rack
   types, stations, limits), and against what you said stands on the deck. A spec that fails the checks goes back
   to the agent with the reasons. `mark_plan_ready` tells the window that nothing is left for you to decide.
4. **Approve.** The window shows the plan, its job size and the deck check. Nothing moves until you approve it.
5. **Run.** A compiler turns the plan into an Orca workflow with one thread per vial. Orca schedules the threads
   over the shared arm and instruments, and the controller drives the simulated devices. The model is not called
   during the run: the compiled plan evaluates the rules against live readings (codes, weights, temperatures). If
   the deck differs from what you said, the run fails where the arm finds out (an empty grip, a collision).

## Demo
<!-- TODO: add the stills and the walkthrough video here. Images go in docs/media/; the video is uploaded through
     the GitHub editor (no .mp4 in the repository). -->

### One flow vs three flows
One prompt to the AI agent, three workflows planned from it, running at the same time on one shared arm. Side by
side on the simulated workcell: a single flow on its own, and the same flow with two more that the AI agent runs
alongside it, with 2.1 times the throughput.

*"Heat the first four vials of column 6 in bay 3 (A6 to D6) to 35 C, hold each for 5 seconds, then put them in the same wells of bay 8. At the same time, scan and weigh the first four vials of column 1 (A1 to D1) and put them in the same wells of bay 8, and move the first four vials of column 12 (A12 to D12) straight to the same wells of bay 8. Run all three together."*

https://github.com/user-attachments/assets/27596fc6-7301-4037-9c60-302a8f8093b3

Both prompts are in [`examples/agent_requests/`](examples/agent_requests/) (`01_single_flow`, `02_3_flows`), so the
comparison can be run again on the simulator.

## The AI planning agent
`src/agent` is an AI agent that turns a request in plain words into a run on the cell. The AI is an LLM, Claude by
default or Gemini, through [Pydantic AI](https://github.com/pydantic/pydantic-ai)'s agent loop (pick the model under ⚙ in the
window). It learns the cell from the cell: the controller's MCP endpoint publishes `describe_cell` (bays, racks,
instruments, the steps and their limits), and the agent's MCP client offers it to the AI next to its own tools.
What stands on the deck (rack types, vials) the cell cannot see, so the person says it, in the request or in the
window's rack panels, which the AI opens in the conversation when the request leaves something open: one panel for every bay it needs
(a tab per bay: rack type and the wells holding vials), and a grid to pick which vials to work on, where they go, or
where they wait during a swap. Asked to "describe the workcell", it reports the cell's
whole configuration from `describe_configuration` (every device with the code that drives it, its protocol,
ports and settings, every operation with its parameters and limits), so a person can check the setup. With that it hands in a
**workflow spec**: data, never code, built from a fixed menu of steps (scan, weigh, heat) and per-vial rules ("skip
the heat for vials under 2 g", "heat codes starting with 10 to 80 C"), with vials going to the wells the person
names, in another rack or the same one ("swap row A with row H"). Plain code does everything that has to be
right: it checks the spec against the cell's published model and what the person said about the deck (a deck that
differs fails the run where the arm finds out), a person approves it, and a compiler builds the Orca workflow (one
thread per vial) that runs through the controller. The AI plans; it is not called while a plan runs. When something
is missing, it asks instead of guessing.

A small PySide6 window ties it together for demos: chat with the AI about what should happen (or pick an
example), answer its questions about the deck in panels, see the confirmed plan with its job size and deck check,
**Run this**, approve, then watch Orca's run
state and every vial's status, and stop the run if needed. Off-topic questions get a light-hearted nudge back to
planning. See
[`src/agent/README.md`](src/agent/README.md) for how it works and why, and
[`examples/agent_requests/`](examples/agent_requests/) for requests to try.

## Built on Orca
The workflow layer is [Orca](https://github.com/Cheshire-Labs/orca) by [Cheshire Labs](https://cheshirelabs.io), a lab
automation scheduler and workflow orchestrator, with its driver layer
[cheshire-drivers](https://github.com/Cheshire-Labs/cheshire-drivers). The plug-in in `src/agent/scheduler` presents
the workcell to Orca as an arm (a transporter) and three instruments (devices). The agent's compiler turns each
plan into an Orca workflow, one thread per vial, and Orca schedules every thread over the shared arm and
instruments, live on the simulator through the controller. See
[`docs/orca-integration.md`](docs/orca-integration.md) for how it fits together and what was learned on the way.

Thanks to Cheshire Labs: Orca's reservation-based scheduling and clear driver interfaces made it possible to
orchestrate this workcell without changing a line of Orca, and its source and examples were the guide for the
plug-in. Orca and cheshire-drivers are source-available under the Server Side Public License (SSPL-1.0); this
repository uses them as dependencies only and includes none of their code.

## Status
Tests cover the simulator (including the instruments' accept-then-complete protocol, the six rack formats and the
vials' barcodes), the declared deck against the simulated cell, labware operations, the controller service (one operation at a time, fault latch, invalid
requests, API), its MCP endpoint (tools and REST, on the live stack), the workcell CLI, the agent (planner,
validator, compiler and window, with the AI scripted) and the 3D view's scene. Status of each part:

| Part | State |
|---|---|
| `simulator` | tested |
| `plr_simulator_drivers` (PyLabRobot-style drivers for the simulator's devices; see `docs/plr-drivers.md`) | tested against the simulator, without the controller |
| `controller` (deck, operations, service, API, MCP endpoint, CLI; see [its README](src/controller/README.md)) | tested against the simulator |
| `agent/scheduler` (Orca drivers, devices, Orca embedded) | drivers tested against the simulator on Orca 3.1.1, Orca embedded in-process (`make test`); compiled plans run live through the controller to the simulator |
| `agent` (planner, validator, compiler, window) | tested without the API (a scripted stand-in) and against the simulator; plans run live on the simulator |
| `ros2/` | scene tested on the Mac; runs in the container (`ros2/docker`) or the UTM VM (`ros2/vm`) |

## Docs
See `docs/architecture.md`, `docs/orca-integration.md`, `docs/plr-drivers.md`, `docs/simulator-vm.md`, `docs/assumptions.md` and
`docs/provenance.md`.

## Possible improvements
Directions this could grow in, kept here as a record of what the project does not do yet. None of them is
planned.

1. **A library of known hardware and labware, and more cells.** The controller already keeps each cell in its own
   folder (`controller/cells/simulator01/`) and the kinds of device and rack types beside them (`controller/kinds.py`, `controller/labware.py`). Next:
   each device type declares the operations it offers, with its native parameter ranges and results, so the
   controller dispatches an operation to whichever instance offers it and a cell could have two heaters or another
   balance just by declaring them; vial types of their own, so a rack type can hold more than one; further cells (another simulator, real
   hardware with taught positions and no admin port) as further folders, chosen with one setting (`--cell`).
2. **Evals.** Run the example requests in `examples/agent_requests/` as a set and score the results (the right
   processes, steps and rules, a question where one is expected), to measure prompt and model changes.
3. **Saved plans.** Save an approved spec and run it again later, from the window, without calling the model.
4. **A time estimate before a run**, from operation timings measured on the simulator, shown with the job size.
5. **Recovery after a stop.** A stopped run leaves a vial in an instrument or the gripper; a recovery step would
   find it and put it back.
6. **Each vial as its own labware in Orca.** Orca 3.1 can make a single tube or vial a thread's own labware; vials
   are still declared to Orca with a plate type (`docs/orca-integration.md`, lesson 14).
7. **A richer rule vocabulary**: comparing a vial with the others (above the row average), or tests that combine
   two values.

## Acknowledgements
Orca builds on the work of the [PyLabRobot](https://github.com/PyLabRobot/pylabrobot) community, and the
simulator's device drivers follow PyLabRobot's driver pattern on its I/O layer. The vials' codes and their labels
in the 3D view use [python-stdnum](https://github.com/arthurdejong/python-stdnum) and
[python-barcode](https://github.com/WhyNotHugo/python-barcode). The agent's
model calls go through [Pydantic AI](https://github.com/pydantic/pydantic-ai). The 3D view uses
[ROS 2](https://docs.ros.org) and RViz, and the browser view uses [noVNC](https://github.com/novnc/noVNC).

## Disclaimer
Independent, educational project. The workcell is an imaginary design made up for this project: it does not
represent any real instrument, and its layout, geometry, protocols, timings and behaviour are all invented (see
`docs/assumptions.md`). Not affiliated with or endorsed by any instrument maker, and it contains no proprietary
software, protocols, designs or media.
Simulation only. The workcell is imaginary and has no safety features. Do not connect it to real hardware, and do not
use it for any safety-critical purpose.
Licensed under the MIT License, see [LICENSE](LICENSE).

DOBOT and other product names are used only to describe compatibility. This is an independent educational project,
not affiliated with or endorsed by Cheshire Labs, DOBOT, Anthropic, Google, Pydantic or any other company named
here.
