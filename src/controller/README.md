# The workcell controller

The devices are deliberately simple: every device listens on its own TCP port and speaks a short text protocol, and
none of them knows about bays, wells or stations. The arm only takes coordinates. Everything that knows the cell
lives here, on the Mac: the cell's declaration in [`cells/simulator01/`](cells/simulator01) (its deck: where each
bay, well and station is,
and the safe, grip and dock heights), and the labware operations built on it.

```
 Mac                                                         simulator (container or VM)
 "pick 3 A1"
      |
 operations.py   pick = move, open, lower, grip, check, lift
 deck.py         bay 3 A1 -> (364.5, 238.5)      --TCP-->  arm: MovL(364.5,238.5,20,0)  ToolDO(1,1)
                 scanner  -> (-170, 230)                   scanner: TRIG
```

| File | What it does |
|---|---|
| `deck.py` | bay, well and station names -> coordinates and heights (`Deck`, `Bay`, `Station`) |
| `labware.py` | `RackType`: a rack's grid, well names and positions, its vial and heights, defined once; the known rack types (`RACK_TYPES`: 96, 54, 48, 24, 12 and 6 positions on the SBS footprint) |
| `kinds.py` | the kinds of device and their commands (`@device_type`, `@command`: arm, balance, heater, code reader, with PyLabRobot's method names); the drivers are a package of their own, `src/plr_simulator_drivers` (`docs/plr-drivers.md`) |
| `cells/` | one folder per cell, a simulator or real hardware; `cells/simulator01/` is the only one for now: its deck, devices (ports, settings), operations (`@operation`) and demo deck |
| `devices.py` | the cell's devices connected, one driver each, its exceptions translated into the controller's errors (`Driven`) (optional `trace` callback: every line sent and its reply) |
| `operations.py` | `Workcell`: the labware moves of any cell (pick, place, go by name), and `run()` for a cell's operation without the service. It keeps what stands where now: the rack in each bay (`racks`, changed only by `set_rack`, with what the plan says), the vial in hand and in each station. Heights follow the vial: it is gripped 25 mm below its top, travel clears the tallest thing on the deck by 25 mm with the carried vial (a bay nobody has stated counts as the tallest rack type, since the deck cannot see), and a vial too wide for a well or too tall to carry is refused before the arm moves |
| `controller.py` | the service, for any cell: one owner of the hardware, one operation at a time, a fault latch; it runs the cell's operations |
| `api.py`, `__main__.py` | the service's JSON-lines API (`make ctl`, port 8700) and its one-shot client |
| `capabilities.py` | the declarations (`@device_type`, `@command`, `@operation`, `Instance`, `Cell`) and `reflect()`: the capability model read back from them |
| `cell.py` | the capability model in words for a planner (`describe_cell`), and the demo deck (`DemoCell`) |
| `mcp_server.py` | the MCP endpoint (`make ctl`, port 8710): the cell describes itself to the planning agent |
| `cli.py` | an interactive shell straight to the devices, showing every wire line (`make cli`) |

## Two ways in

**The controller service** is what Orca and the planning agent use: one owner of the hardware, so two clients can
never move the arm at the same time.
```
make ctl SIM_HOST=192.168.64.4                       # the service, API on :8700
python -m controller status                          # in another terminal
python -m controller do pick 3 A1
python -m controller do place scanner
python -m controller do scan
```

**The MCP endpoint** is how the planning agent learns the cell. MCP (Model Context Protocol) is a standard way for
an AI application to find and call tools another program offers; `make ctl` serves one at
`http://127.0.0.1:8710/mcp/` (a FastAPI app with the official MCP SDK), in the service's own process. Its tools:
`describe_cell` (bays, rack geometry, instruments, their operations and limits) and `describe_configuration` (everything declared, for a person checking that the
cell is configured correctly: every device with its kind, the driver class that drives it, its
ports with their numbers, station and settings; every operation with its device, parameters, ranges,
units, results and an example; the deck; and how the controller reaches the devices now). Ask the agent to
"describe the workcell" and it reports this in full. The same answers as plain REST, to look at by hand, and the
capability model itself as data:
```
curl 127.0.0.1:8710/describe
curl 127.0.0.1:8710/configuration
curl 127.0.0.1:8710/capabilities          # also: python -m controller do capabilities
```

## Declaring capabilities

What the cell can do is declared where it is implemented, and read back by reflection: nothing is written down a
second time. Four places, each saying one thing:
```python
# kinds.py: a kind of device, what any device of the kind can be asked (PyLabRobot's method names)
@device_type("heater", role="instrument")
class Heater(Device):
    @command
    async def set_temperature(self, temperature: float) -> float: ...

# src/plr_simulator_drivers/heater.py: the simulator's heater driver, a plain PyLabRobot-style class (it knows
# nothing of the controller; one of PyLabRobot's own drivers could stand here)
class WorkcellHeater:
    def __init__(self, host, port=5003, timeout=30.0, name="heater", trace=None): ...
    async def set_temperature(self, temperature):    # completes when the heater reports it reached
        reply = await self.line.ask(f"HEAT,{num(temperature)}") ...

# cells/simulator01/operations.py: an operation of this cell, which device it occupies, its parameters, results
# and an example result; the function runs it on the cell's Workcell
@operation(
    uses="heater",
    description="Heat the vial in the heater well; completes when ...",
    params=[Param("celsius", "number", unit="C", limits="celsius")],  # the range: the heater's
    results=[Result("target", "number", unit="C"), Result("celsius", "number", unit="C")],
    example={"target": 40.0, "celsius": 40.0},
)
async def heat(workcell, celsius):
    current = await workcell.dev.heater.set_temperature(celsius) ...

# cells/simulator01/devices.py: this cell's heater, its kind and driver, where it stands, how to reach it (the
# driver's port argument -> the cell's port), its own range; and what the drivers' errors mean here
Instance("heater", Heater, WorkcellHeater, "heats the vial standing in its well; ...", station="heater",
         ports={"port": "heater"}, settings={"celsius": (25, 100)})
ERRORS = ((ArmError, ArmFault), (SimulatorDeviceError, DeviceError))
```
A cell's folder (`cells/<cell>/__init__.py`) gathers its deck, devices, ports and demo deck into one `CELL`;
`cells.DEFAULT` is the one the controller runs (only `simulator01` for now). Another simulator or real hardware is
another folder, using the same kinds and rack types or adding to them. `capabilities.reflect(cell)` collects everything into one
model. From it come the controller's
locks (which hardware an operation occupies), the checks on every request (heat at 150 C is refused before the
heater is asked), the planner's `describe_cell`, and the `capabilities` the controller publishes. A public async
function in a cell's `operations.py` without `@operation`, a declaration that does not match its function, a device standing at a station the deck does
not have, or a limit no device setting gives is an error, not a silent gap. So is a driver that leaves a command
of its kind out, a port the driver does not take, or a cell without exactly one arm. MCP publishes the
controller's operations, never device methods; each device's kind and driver are published for information.

The controller assumes no device or operation names; the arm is found by its role, whatever the cell calls it. It
cannot see its deck either: which rack stands in a bay is what it is told (`set_rack {bay, rack_type}` on the JSON
API, the agent sends it before a run; `rack 5 sbs24` in the shell), and a deck that differs shows when the arm gets
there (an empty grip is an error, coming down on a rack of another type an arm fault).

**The drivers** live outside the controller, in `src/plr_simulator_drivers` (`docs/plr-drivers.md`): one plain
class per device in PyLabRobot's driver pattern, with the commands of its kind, async `setup()` / `stop()`, every
byte through `pylabrobot.io`, and exceptions of its own. A driver does not subclass the kind; reflection checks it
has the commands. Other hardware is another driver of the same kind (one of PyLabRobot's own, where its methods
match the kind's, or a new one), declared in a cell in place of the old one together with what its errors mean.
The cell's operations call only the kind's commands, so nothing else changes.

**The workcell shell** talks to the devices directly and prints each line it sends with the reply, so you see a
name like `3 A1` turn into coordinates. Stop `make ctl` first: the shell does not go through the service.
```
make cli SIM_HOST=192.168.64.4                       # or: python -m controller.cli --host 192.168.64.4
workcell> enable
workcell> raw arm GetPose()  # any device, any line, exactly as typed
workcell> move scanner
workcell> pick 3 A1          # move, lower, grip, check, raise
workcell> place scanner      # lower into the code reader, keep holding
workcell> scan
workcell> place heater       # set it down in the heated well (the arm is free while it heats)
workcell> heat 60            # returns when the heater reports 60 C reached (stable)
workcell> temp               # HEATING ... then STABLE once it has held 60 C for 3 s
workcell> heater off
```
`help` lists everything: arm power, motion (`move`, `down`, `up`, `grip`, `release`), vials (`pick`, `place`),
instruments (`scan`, `weigh`, `tare`, `heat`, `temp`, `heater off`), raw access, and simulator setup (`load`,
`fault`). `run src/controller/cli_basics.txt` goes through each device on its own; `-c "enable; move home"`
runs a few commands and exits.

## The devices

| Device | Port | Example commands |
|---|---|---|
| Arm dashboard | 29999 | `EnableRobot()`, `RobotMode()`, `GetPose()`, `ToolDI(1)` |
| Arm motion | 30003 | `MovL(x,y,z,r)`, `MovJ(x,y,z,r)`, `ToolDO(1,1)` (close gripper), `Sync()` |
| Arm feedback | 30004 | streams JSON state 10x per second |
| Balance | 5001 | `Z` (tare), `SI` (now), `S` (when stable) |
| Scanner | 5002 | `STATUS`, `TRIG` |
| Heater | 5003 | `STATUS`, `SET,<celsius>` (25-100, completes once set), `HEAT,<celsius>` (completes `OK,REACHED,<current>` once stable at the target, or `ERR,TIMEOUT`), `OFF`, `TEMP` -> `T,<current>,<target>,<OFF\|HEATING\|STABLE>` |
| Admin (sim only) | 9000 | JSON: `{"cmd":"load_rack",...}`, `{"cmd":"state"}`, `{"cmd":"inject","fault":"scanner_noread"}` |

No device can be counted on to finish at once, so the instruments (balance, scanner, heater) are
accept-then-complete: each request carries an id, `7,TRIG`, and is answered `7,ACK` at once and `7,OK,<code>`
(the completion) when the read is done. Several requests can be in flight on one connection and complete in
any order: `1,HEAT,60` then `2,TEMP` gives `1,ACK`, `2,ACK`, `2,T,...`, and later `1,OK,REACHED,60.0`. The
shell's `raw` command adds the id for you and shows the completion. The arm queues its moves and reports
through `Sync()` and the feedback port.

Any of them by hand:
```
nc 127.0.0.1 29999
EnableRobot()
MovL(0,300,100,0)
GetPose()
```

## Faults
Worth trying: a move that is out of reach (`raw arm MovL(900,0,100,0)`), `scan` with no vial in the scanner,
`fault gripper_miss` followed by `pick 3 A1`, or a heater fault before `heat 60`. Faults (`fault <name>` in the
shell) are one-shot, consumed by the next matching command:

| Fault | Effect |
|---|---|
| `scanner_noread` | next scan returns `NOREAD` |
| `balance_unstable` | next stable-weight request times out |
| `gripper_miss` | next gripper close grabs nothing |
| `gripper_slip` | next successful grip drops the vial a moment later |
| `arm_collision` | next move ends in a collision error |
| `heater_timeout` | next `SET`/`HEAT` plateaus 5 C short of the target and never becomes `STABLE` (`HEAT` -> `ERR,TIMEOUT`) |
| `heater_overshoot` | next `SET`/`HEAT` overshoots by 8 C, then settles |
