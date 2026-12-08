# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository. Personal
notes go in `CLAUDE.local.md` (git ignores it).

## The project
Agentic lab automation, with an imaginary sample-handling workcell designed from scratch for education as the
worked example: a device simulator, a controller, an Orca driver plug-in (so Cheshire Labs Orca orchestrates the
cell unmodified) and an AI planning agent that turns a request in plain words into an Orca workflow. A public,
educational project: code, commits and docs are read by others, so keep them clear and self-explanatory.

## Architecture
@docs/architecture.md

## Where things live
One `pyproject.toml`, packages under `src/`; non-Python parts get their own top-level folder.

| Path | What | Read before changing it |
|---|---|---|
| `src/simulator/` | the device simulator (stdlib plus small free, open-source libraries: the `simulator` extra) | `docs/assumptions.md` |
| `src/plr_simulator_drivers/` | PyLabRobot-style drivers for the simulator's devices (arm, balance, heater, code reader, admin channel); PyLabRobot and stdlib only, never imports the controller | `docs/plr-drivers.md` |
| `src/controller/` | the cells it can run (`cells/simulator01/`: deck, devices (kind + driver), ports, operations, what driver errors mean), the kinds of device (`kinds.py`), rack types (`labware.py`), operations, the service (`make ctl`), its MCP endpoint (`mcp_server.py`), the device shell (`make cli`) | its `README.md` |
| `src/agent/` | the planning agent: `planner/` (`spec.py`, `agent_loop.py`, `tools.py`, `validator.py`: making and checking a plan, no Qt), `ui.py` and the window's parts (`chat_view.py`, `rack_panels.py`, `plan_view.py`, `settings_dialog.py`, `workers.py`) | its `README.md` |
| `src/agent/scheduler/` | the scheduler: the compiler (`compiler.py`: spec -> Orca workflow), Orca's driver plug-in for the cell (`cell.py`, `core.py`), Orca embedded in-process (`embedded.py`) | `docs/orca-integration.md` |
| `ros2/` | the simulator's ROS 2 host and RViz view; `docker/` (default) and `vm/` | `docs/simulator-vm.md` |
| `examples/agent_requests/` | example requests as text files (`# expect: plan` or `no plan`) | its `README.md` |
| `tests/` | one folder per package, the real stack in-process | the testing pattern below |

Controller service details: `run(op, **args)` for the cell's operations (`cells/simulator01/operations.py`: `home
pick place scan weigh tare heat temperature heater_off`); `set_rack(bay, rack_type)` says which rack stands in a bay. A second request for busy hardware -> `ControllerBusy`; arm fault, timeout or lost vial latch a fault
until `clear_fault`; a bad op/address/args -> `InvalidRequest`; an empty well -> `GripperEmpty` (not a fault).

## Commands
- uv owns the environment: `pyproject.toml` declares it (the extras `simulator controller orca agent ui` are the
  project's parts, the `dev` group holds pytest and ruff), `uv.lock` pins every version (committed),
  `.python-version` picks Python 3.12. No install step and no `pip`: `uv run --all-extras <cmd>` syncs `.venv`
  and runs in it (the Makefile's targets do this); `uv sync --all-extras` syncs up front. Add or change a
  dependency with `uv add` (`--optional <extra>` or `--group dev`), never by hand-editing versions, and commit
  `uv.lock` with it; `uv lock --upgrade-package <name>` moves one package.
- `make test` (`uv run --all-extras python -m pytest -q`); tests that need Orca, the SDK or PySide6 skip when
  those are missing. One test: `uv run --all-extras python -m pytest
  tests/controller/test_controller.py::test_arm_fault_latches_until_cleared -q` (`pythonpath = ["src"]` is set in
  `pyproject.toml`).
- Simulator: `make sim-up` (container + RViz) or `make sim` (headless); `make sim-reset` restores the demo deck
  (a rack of every format: `DEMO_DECK` in `simulator/simulator.py`) without a restart. `make sim-rack BAY=4 RACK=sbs24 COUNT=10` puts a rack in a bay. `SIM_HOST=<address>` points the targets at
  another simulator (a VM).
- `make ctl` runs the controller service: the JSON API (`CTL_PORT`, default 8700) and the MCP endpoint where the
  agent learns the cell (`MCP_PORT`, default 8710, `/mcp/`; `curl :8710/describe` to look); `make agent-ui` opens
  the agent's window; `make cli` is the device shell (not while `make ctl` runs: one owner of the hardware).
- The agent's model (`anthropic:...` or `google:...`, through Pydantic AI) and an API key per provider are set in
  the window under ⚙ and kept with Qt's `QSettings` (outside the repo); exported `ANTHROPIC_API_KEY` /
  `GEMINI_API_KEY` are the fallback. Tests give the window a `QSettings` file of their own.
- After changing Python code, run `ruff format` with its default settings on the files you changed, not the
  whole tree (`uv run ruff format <files>`). No linter is configured.

## Testing pattern
Tests run the real stack in-process, no mocks: `Simulator(timing=Timing(time_scale=5000)).start(ports=FREE)`
with every port 0 (ephemeral), then `Controller("127.0.0.1", ports).start()` on the returned ports (see `with_ctl`
in `tests/controller/test_controller.py`). Set up state and faults through `sim.admin({...})`:
- `load_rack` / `remove_rack` (`{"slot", "barcode", "rack_type": "sbs24", "count": 10 or "fill": [wells], "cap"}`;
  rack types in `simulator/racks.py`, listed by `rack_types`), `state`, `vial`, `events`,
  `faults`, `rack_map` (ground truth for tests only), `reset`. There is no `layout`/`well_xy`: clients take positions from the controller's deck. Sim
  tests use the world model directly (`sim.world.well_xy`, `sim.layout.station_xy`).
- `inject` a `fault` from `KNOWN_FAULTS` in `simulator/faults.py` (`scanner_noread`, `heater_timeout`,
  `heater_overshoot`, `balance_unstable`, `gripper_miss`, `gripper_slip`, `arm_collision`) with a `count`.
  Faults are one-shots consumed by the devices; `clear_faults` resets them.
- Agent tests replace the model with a scripted Pydantic AI `FunctionModel` (`Scripted` in
  `tests/agent/test_planner.py`): never make billed API calls in tests. Window tests run headless
  (`QT_QPA_PLATFORM=offscreen`).

## Rules
- The workcell is a completely imaginary design made up for education, never a model of a real instrument (no
  "realistic", "based on", "approximate"). Call it the "workcell". Do not name, compare it to or attribute its
  layout or behaviour to any commercial product or manufacturer, and never add third-party screenshots, footage
  or proprietary material. One exception, being explored: the Opentrons Flex may be named as a second, real
  platform for the agent, driven through PyLabRobot's own driver and simulated with Opentrons' open-source
  software. Name no other commercial instrument or manufacturer.
- Deployment boundary (`docs/simulator-vm.md`): the simulator and RViz run in the container or VM; everything else
  (controller, Orca, the agent) runs on the host and reaches the simulator only over TCP. Host-side code never
  imports `simulator` and takes the simulator address as configuration (default 127.0.0.1).
- Hardware stays simple: no bay, well or station knowledge in device protocols or the simulator's client ports.
  Positions come only from the controller's deck (`controller/cells/simulator01/deck.py`). The controller never imports simulator internals and may
  use the admin port only in the device shell (placing racks and injecting faults by hand); nothing reports the deck.
- Changing the physical layout means changing both `simulator/config.py` (the physical truth) and
  `controller/cells/simulator01/deck.py` (the controller's copy); `tests/controller/test_deck.py` fails until
  they agree.
- Do not modify Orca. Integration goes through `use_device_factory` and a driver provider; keep Orca-facing logic
  in `agent/scheduler/core.py` and the drivers in `cell.py` thin.
- The agent plans only: the model outputs a `WorkflowSpec` (data, never code), plain code validates and compiles
  it, a person approves it, and no model is called while a plan runs.
- Which rack stands in a bay and which wells hold vials comes from the person, never from the cell (a deck cannot
  see its vials): the request or the window's dialogs (`ask_rack_setup`, `ask_vial_selection`) put it in the plan
  (`spec.racks`), the validator plans against it, and before a run the agent tells the controller
  (`set_rack` -> `Workcell.set_rack`). A deck that differs fails the run where the arm finds out (an empty grip, a
  collision); nothing checks it beforehand.
- The agent carries no description of the cell: what the cell is, its limits and its deck come from the
  controller's MCP endpoint (`describe_cell`; `describe_configuration` for a person verifying the configuration). Cell facts are declared in the controller, never
  in the agent, its spec schema or its prompt (the validator checks a spec against the published model): a cell's
  deck, devices, ports and settings in its folder (`controller/cells/<cell>/`), kinds of device in
  `controller/kinds.py`, rack types in `controller/labware.py`, the simulator's device drivers in `src/plr_simulator_drivers/`, and its operations in
  `controller/cells/<cell>/operations.py`, an `@operation` on each.
- Python >= 3.10. The simulator uses the standard library plus small free, open-source libraries where they make the
  code cleaner and smaller (the `simulator` extra: `python-stdnum` for the vials' check digits, `python-barcode` for
  their Code 128 labels in the 3D view); add a new one to the extra, the container's Dockerfile and the VM setup. The controller's operations and JSON API stay stdlib; its MCP
  endpoint uses FastAPI, uvicorn and the official MCP SDK (`mcp`). Device drivers follow PyLabRobot's
  device-driver guide (`docs/plr-drivers.md`): one plain class per device with the commands of one of our kinds
  (`controller/kinds.py`, PyLabRobot's method names and units), all I/O through `pylabrobot.io`, a module
  logger, their own exceptions (a cell maps them to the controller's errors, `Cell.errors`); no PLR
  frontend/backend classes (deprecated), never a driver for a real instrument in this repo, though a cell may
  declare one of PyLabRobot's own drivers. `plr_simulator_drivers` never imports the controller. PyLabRobot is pinned
  to the commit Orca's driver layer pins (`pyproject.toml`). MCP publishes operations, not device methods.
  Time-dependent tests use `Timing(time_scale=5000)`.
- Every geometry or protocol guess is listed in `docs/assumptions.md`; add yours there.
- Secrets stay out of the repository (keys live in the user's Qt settings); never print or commit an API key.

## Git
Work happens on `development`: commit there (or on a branch from it); `main` only moves when development is
merged into it. Normal commits only; no force-push or history rewrites. Ideas not yet planned: "Possible
improvements" in `README.md`.
