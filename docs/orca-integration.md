# Orca integration

Verified against Orca 2.3.0 with cheshire-drivers 1.2.0 (Python 3.12). Orca is not modified.

## Install
Orca wants its own environment: cheshire-drivers installs a fork of PyLabRobot under the name `pylabrobot`.
```
make orca-install      # .venv-orca: Orca from GitHub at v2.3.0, plus this project in editable mode
```
Orca's README marks v2.3.0 as withdrawn while a fixed release is prepared; move the pin in the Makefile when
it lands. Orca and cheshire-drivers are source-available under SSPL-1.0. This repo only depends on them and
does not include their code.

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
data. `SimInstrumentDriver` is the in-memory stand-in Orca uses in `PURE_SIM` runs: each operation answers with
the example result the controller declares for it.

## Running Orca in-process
The planning agent's compiler (`src/agent/compiler.py`) builds an Orca topology and workflow from each plan on
the driver layer: the layer's arm and instruments (used, never created), the rack wells the plan uses, and one
thread per vial. A step runs at the instrument that offers its operation; a plan that needs an operation no
instrument offers does not compile. `runtime.py` embeds Orca
in the agent's process: it starts a `SystemRuntime` on the built system and submits the workflow live. The
drivers are ordinary objects in that process, so no Orca daemon or device gateway is involved (the Orca CLI's
live mode expects devices to connect to its daemon over Orca's own WebSocket protocol).

Every vial thread starts with `MANUAL_PLACE`: in a live run it waits until its vial is registered at its well.
`runtime.py` does that registration itself when a thread asks for it (the same step as Orca's "I placed it"
remedy).

Orca builds a route between every pair of positions the arm can reach, so build time grows with the square of the
positions; the compiler teaches only the wells a plan uses (`rack_positions()` in `cell.py`). The tests in
`tests/agent/test_scheduler_cell.py` call the drivers directly, the way Orca does, so they need no build.

## Lessons
1. A custom `Device` subclass with its own `KIND` is the natural fit; posing as a liquid handler is not needed.
2. A thread that starts with `REUSE_EXISTING` cannot be a workflow entry; use `MANUAL_PLACE`.
3. Register a manually placed rack only once its thread is `AWAITING_MANUAL_PLACE`; registering earlier
   records a second rack and the thread waits forever.
4. In `PURE_SIM` a manual place fills the slot without calling the device's placed hook.
5. This release does not call drivers' `_shutdown` when the runtime stops, so `runtime.py` closes them; an open
   connection otherwise keeps the controller waiting.
6. Labware types must be in Orca's catalog. There is no 96-vial rack, so the rack is declared as a deep-well
   96 plate (same SBS footprint and grid).
7. Device run-mode overrides only push toward simulation; a live device in a simulated run is not possible.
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
14. Labware type categories are checked: a tube type needs a tube template, and none of the catalog's tube
    types builds in this release, so vials are declared with a plate type.
15. The Orca CLI and daemon run live workflows only on devices that connected to the daemon over Orca's own
    WebSocket protocol (a device agent with a heartbeat); devices whose drivers were built in-process count as
    "not connected". Submitting through the runtime directly, as `runtime.py` does, needs no gateway. The daemon
    also keeps the topology it loaded at start: restart it after changing the topology.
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
