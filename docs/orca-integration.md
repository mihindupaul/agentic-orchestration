# Orca integration

Verified against Orca 3.1.1 with cheshire-drivers 2.1.1 (Python 3.12). Orca is not modified.

## Install
Orca is the `orca` extra of this project (from GitHub at v3.1.1), installed with everything else in one environment:
```
make install           # .venv: uv pip install -e ".[dev,simulator,controller,orca,agent,ui]"
```
cheshire-drivers installs a fork of PyLabRobot under the name `pylabrobot`; the controller extra pins the same
commit (see `docs/plr-drivers.md`), so the two never ask for different versions.
Orca and cheshire-drivers are source-available under SSPL-1.0. This repo only depends on them and does not include
their code.

## How the workcell appears in Orca
`src/agent/scheduler/cell.py` presents the hardware the way Orca expects, built from what the controller
declares rather than written for this cell. The **driver layer** (`DriverLayer`) is built once, when the
connection to the controller is made, from its declaration alone (the `capabilities` command: devices, their
operations with parameters and limits, stations and bays). No plan and no model has a part in it: the same
declaration always gives the same layer, and a plan can only use what it offers.
- `CellArm`: an Orca transporter (`ITransporterDriver`) around the declared arm, which must offer pick, place and
  home. Orca reserves it only while it moves a vial; a pick or place at a taught position becomes a controller
  pick or place (`bay3_C1` -> `3 C1`, `scanner` -> the scanner's station). Station teachpoints come from the
  declared station positions. Arm controls the cell does not offer (raw coordinates, single-axis moves) are
  refused.
- `Instrument`: one Orca device per declared instrument (scanner, balance, heater), each with its own controller
  connection. Its `InstrumentDriver` offers exactly that instrument's declared operations and checks a request
  against the declaration (the controller's own `Param` checks) before the controller is asked.
- Rack wells are Orca positions (plate pads) that each plan adds, and every vial is labware with its own thread.
  Only the bays belong to the cell; the rack standing in a bay is labware (`controller/labware.py`, one rack size
  for now, published in the capability model), so its wells are placed per plan from the validator's report,
  never by the driver layer.
- The controller locks per piece of hardware, and every station is a set-down well, so a vial can sit in the
  heater while the arm and the other instruments serve other vials.

Every driver call goes through the Orca-free `CellCore` (`core.py`) to the controller service, and
the outcome becomes the driver error Orca acts on: busy or faulted -> `DriverRefusedError`; a request that can
never work -> `DriverRejectedError`; a lost vial or arm fault -> `DriverError`; a lost reply ->
`DriverOutcomeUnknownError`. Results a workflow can branch on (no-read, heater not yet stable) come back as
data.

## Running Orca in-process
The planning agent's compiler (`src/agent/compiler.py`) builds an Orca topology and workflow from each plan on
the driver layer: the layer's arm and instruments (used, never created), the rack wells the plan uses, and one
thread per vial. A step runs at the instrument that offers its operation; a plan that needs an operation no
instrument offers does not compile.

Orca 3 is built to run as a service: a daemon over a package folder, with device commands sent to a separate
orca-client process. Its runtime is plain Python objects all the same, and Orca's own test suite builds one in
memory (`tests/memory_activity.py` in the Orca repository). `scheduler/embedded.py` does the same, so the agent
runs Orca in its own process, with no daemon, orca-client or network port:
- setup stores: `PackageSetupStoreFactory` over an empty temporary folder (every setting at its default), with the
  arm's teachpoints served from memory instead of `teachpoints/<arm>.json`;
- activity: incidents and run records in in-memory SQLite, the operation record in a SQLite file in the same
  temporary folder, and every device's mode LIVE;
- the device gateway as a server builds it (`build_device_gateway`), never listening;
- `build_runtime`, then `start`, `submit(mode=LIVE)`, `wait_for_execution` and `shutdown`.

Everything that reaches into Orca's internal modules (`orca.runtime.startup` and the services around it) is in
that one file, so a new Orca release changes one file. Orca refuses a driver object handed to a resource in code
(see lesson 20), so the resources are built with Orca's own simulators in place and the layer's drivers are bound
to the built system before the runtime starts (`DriverLayer.live_drivers()`).

Every vial thread starts with `MANUAL_PLACE`: in a live run it waits until its vial is registered at its well.
`embedded.py` does that registration itself when a thread asks for it (the same step as Orca's "I placed it"
remedy).

Orca builds a route between every pair of positions the arm can reach, so build time grows with the square of the
positions; the compiler teaches only the wells a plan uses (`rack_positions()` in `cell.py`). The tests in
`tests/agent/test_scheduler_cell.py` call the drivers directly, the way Orca does, so they need no build.

## Lessons
1. A custom `Device` subclass with its own `KIND` is the natural fit; posing as a liquid handler is not needed.
2. A thread that starts with `REUSE_EXISTING` cannot be a workflow entry; use `MANUAL_PLACE`.
3. Register a manually placed rack only once its thread is `AWAITING_MANUAL_PLACE`; registering earlier
   records a second rack and the thread waits forever.
4. (Orca 2) In `PURE_SIM` a manual place fills the slot without calling the device's placed hook. Orca 3 has no
   `PURE_SIM`: the run modes are `CHECK_RUN`, `SIM` and `LIVE`.
5. Orca does not call drivers' `_shutdown` when the runtime stops, so `embedded.py` closes them; an open
   connection otherwise keeps the controller waiting.
6. Labware types must be in Orca's catalog. There is no 96-vial rack, so the rack is declared as a deep-well
   96 plate (same SBS footprint and grid).
7. In Orca 3 a device's own mode (SIM or LIVE) combines with the run's, and defaults to SIM: an embedded LIVE run
   needs a device-modes setting that says LIVE, or it runs as SIM.
8. `ctx.param(name, float)` rejects a whole number given for a float variable; read with `float(ctx.param(name))`.
9. A failed action pauses its thread for an operator rather than ending the run, so scripts that wait for a run
   to finish need a timeout.
10. `@orca.action` takes its name from the function, so actions made in a loop are renamed (`__name__`) before
    decorating. An action that needs two racks lists both in `inputs`; the second rack's thread
    `yield orca.join()`s the first one's method.
11. Orca reads a method one step ahead: the code between two `yield`s can run before the step before it has
    finished. A method cannot branch on an action's result; put decisions inside actions.
12. Orca reserves a device for the whole of an action, and every action of a thread needs the thread's
    labware at that action's device (even with `inputs=[]`; otherwise it looks for a route to move it).
    So a wait inside an action blocks every other workflow on that device. Measured with two early hand-written
    workflows (one scanning and weighing, one heating) submitted together: 24.7 s, against 24.4 s one after
    the other: no overlap.
    Real overlap needs the Orca-native model: vials as labware threads, the arm as an Orca transporter,
    and scanner, balance and heater as separate devices, so a vial can sit in the heater while the arm
    serves other vials.
13. A transporter driver must answer `ensure_seeded`, `unseed_position` and `reset_world` (used to keep a
    simulated arm's view of the deck in step); on real hardware they do nothing.
14. Labware type categories are checked: a tube type needs a tube template. Orca 2's catalog tubes did not build,
    so vials are declared with a plate type; Orca 3.1 can make a single tube or vial a thread's own labware
    (not used yet).
15. Orca's daemon sends device commands to an orca-client over a WebSocket. A runtime built in-process needs none:
    Orca checks only drivers marked as held by a device bridge for a connected client, so in-process drivers run
    LIVE as they are.
16. A thread can decide between steps after all: it awaits the event the previous action emits
    (`ctx.wait_for`), then decides in plain code. That is how per-vial rules and routes work (see lesson 11).
17. `orca.park(location)` works in the middle of a thread: the vial moves there and the thread goes on. Swaps
    use it for transit wells, routes to put a vial in the well they chose.
18. A thread's `end` takes a list of candidate positions; a thread that parks at one of them ends there, with no
    extra move.
19. Orca holds a move into an occupied position until the vial there is picked, but two vials with steps can
    still block each other at an instrument (one waits in the scanner for a well whose vial needs the scanner).
    Orca then parks vials on free pads to break the deadlock (logged at INFO as "Deadlock resolution"); waiting
    before the first step until the vial in the destination has left avoids it.
20. Orca 3 refuses a driver object handed to a device in code (a check run would reach the instrument): only a
    gateway-backed driver or a cheshire-drivers simulator (`BaseSimDriver`) gets through the build. The resources are
    built with simulators (the arm with Orca's simulated transporter marked as a `BaseSimDriver`), and the real
    drivers are bound afterwards. The embedded runtime only ever runs LIVE, so the case the rule guards against
    does not arise.
21. Event names may use only letters, digits, `_` and `-` (`vial_bay3_A1-left`, not `vial_bay3_A1/left`); any
    other name pauses the thread with `InvalidEventNameError`.
22. `build_system` needs a setup-store factory, an event bus and an operation-history store; a transporter's
    teachpoints come from the setup store, not from its constructor.
23. An operator abort cancels the threads that have not started, and Orca prints "Entry thread ... failed to
    start" with a `CancelledError` for each: expected, not an error.
