# Architecture

A request in plain words becomes vials moving on the workcell. Each part does one job and knows only its
neighbours:

```
 host (Mac or Linux)                                                   container or VM
 ─────────────────────────────────────────────────────────────────    ────────────────────────
 agent/planner    request -> AI (plans only) -> WorkflowSpec (data)
                    -> validator (the cell's model, the deck) -> a person approves
 agent/scheduler  compiler -> Orca workflow; Orca schedules one thread per
                    vial over the arm and the instruments; drivers call the controller
 controller   one owner of the hardware;  ── TCP ───────────────────>  simulator (devices)
                declared deck: names -> coordinates                    ros2: RViz view, noVNC
```

**Simulator** (`simulator`, stdlib plus small open-source libraries): a world model (racks, vials, the gripper, the balance pan, station
wells), a queued-motion SCARA arm with inverse kinematics, balance, scanner and heater servers, one TCP port per
device, fault injection and deterministic time scaling. Devices stay simple: the arm takes x, y, z moves and
gripper open/close; the instruments read or heat whatever stands in them. No device knows about bays, wells or
stations. An admin port (sim only) loads racks, reports state and injects faults.

**Controller** (`controller`), in layers:
- `deck.py` + `cells/simulator01/`: bay/well addresses and station names -> arm coordinates and heights, the
  deck declared in code by the cell's folder (one folder per cell, a simulator or real hardware). On real
  hardware these would be taught positions. `simulator/config.py` is the physical truth; a test keeps the two
  in step. `labware.py` holds the rack types (six SBS-footprint formats, each with its grid and vial; the
  simulator's `racks.py` is their physical truth). Which rack stands in a bay is `Workcell` state, set only
  through `set_rack` with what the plan says (a deck cannot see its vials; one that differs fails the run where the
  arm finds out).
- `operations.py`: labware moves from arm commands, for any cell: `pick("3 A1")`, `place("scanner")`, `go`.
- `cells/<cell>/operations.py`: the cell's operations (`home pick place scan weigh tare heat temperature
  heater_off` for simulator01), each an `@operation` function over the labware moves and the cell's
  devices (`heat` returns when the heater reports the target reached).
- `controller.py`: the service, for any cell, and the one owner of the hardware: it runs the cell's operations, one operation per piece of hardware at a time
  (a second request is refused, not queued) and a fault latch (arm fault, lost reply or lost vial: everything is
  refused until `clear_fault`). It makes no decisions about samples.
- `api.py`: newline-delimited JSON on :8700, e.g. `{"cmd": "pick", "where": "3 A1"}` -> `{"ok": true, ...}`.
- `capabilities.py`: the declarations and their reflection. `kinds.py` holds the kinds of device and their
  commands (`@device_type`, `@command`: arm, balance, heater, code reader, with PyLabRobot's method names),
  and `labware.py` the rack types; a cell (`cells/<cell>/`) declares its
  deck, its device instances (kind, driver, station, ports, settings such as the heater's range), what its drivers'
  errors mean to the controller, and its operations,
  each with an `@operation` (parameters, results, an example). `reflect(cell)` reads them back into one capability model. The controller's locks and request checks come from it.
- `cell.py` + `mcp_server.py`: the cell describes itself. An MCP endpoint (FastAPI, official MCP SDK) on :8710
  in the same process publishes `describe_cell` (the model in words: bays and rack geometry, instruments, their
  operations and limits), `describe_configuration` (everything declared and how the devices
  are reached, for a person verifying the configuration through the agent), and the model as data
  (`/capabilities`); the planning agent takes its knowledge of the cell from there.
- `cli.py`: an interactive shell straight to the devices, for learning and debugging.

**Drivers** (`plr_simulator_drivers`): the simulator's devices driven in PyLabRobot's driver pattern, one plain class
per device (`WorkcellArm`, `WorkcellBalance`, `WorkcellHeater`, `WorkcellCodeReader`) on `pylabrobot.io`, with their
own exceptions. The package knows nothing of the controller; a cell names a driver for each device, and could as well
name one of PyLabRobot's own (`docs/plr-drivers.md`). The controller translates a driver's exceptions into its own
errors, as the cell declares, so its fault latch does not depend on whose driver it is.

**Rack jobs are workflows, not controller code.** Which vials, in what order, how many scan retries, what to do
with a vial that will not read: an Orca workflow composes these from the controller's operations.

**Planning agent** (`agent`: the planning in `agent/planner`, the window at the top of the package): an AI
model (Claude by default, or Gemini), through Pydantic AI's agent loop, looks at the cell and the deck with the tools the controller publishes over MCP (it carries no description of the
cell itself) and hands in a `WorkflowSpec`: processes built from a fixed menu of steps
(scan, weigh, heat), per-vial rules, destination wells, transit wells for swaps and routes decided mid-flight. The model never writes code. Plain code
does everything that has to be right: the validator checks the spec against the cell's published capability
model (bays, racks, operations and their limits, measured values; none of them written in the agent) and the
live deck (each bay's reported rack type, vials that fit each station and rack, and what the person stated about
the deck, asked in a rack dialog when the request is unclear), a person approves it,
and the compiler builds the Orca topology and workflow and runs it. Per-vial decisions are made in plain code
inside each vial's thread while it runs; no model is called during a run. A PySide6 window (Describe > Run) is
the way in.

**Scheduler** (`agent/scheduler`, inside the agent): the compiler and Orca's driver plug-in. The compiler
(`compiler.py`) turns an approved `WorkflowSpec` into an Orca topology and workflow, one thread per vial, and runs
it; it reads the spec but never changes it. The driver plug-in is the cell as Orca resources. Its
driver layer is built once, when the connection to the controller is made, from the controller's declaration
alone (no plan, no model): the arm as an Orca transporter (`CellArm`), one Orca device per declared instrument
with a driver that offers exactly its declared operations, and station teachpoints from the declared positions.
A plan only adds its rack wells as plate pads (the rack is labware, `controller/labware.py`); every vial is labware with a thread of its own, so a vial can
sit in the heater while the arm serves others. `core.py` (Orca-free) maps each controller outcome for Orca:
branchable results as data, busy/fault -> refused, bad request -> rejected, lost vial or arm fault -> failed,
lost reply -> unknown. `embedded.py` embeds Orca's runtime in the agent's process (no daemon, no orca-client). Orca itself is not modified.

**Visualisation** (`ros2/`): a ROS 2 node hosts the simulator and publishes the arm, racks, vials and instrument
activity to RViz, viewed in the browser over noVNC. It runs in a container by default, or in a VM. The host side
reaches the simulator only over the device ports, as it would reach real hardware.

More detail: `src/agent/README.md` (the agent), `docs/orca-integration.md` (Orca and lessons learned),
`src/controller/README.md` (devices, the shell, faults), `docs/simulator-vm.md` (hosting the simulator),
`docs/assumptions.md` (every geometry or protocol guess).
