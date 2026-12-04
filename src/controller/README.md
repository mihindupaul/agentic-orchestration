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
| `labware.py` | `RackType`: a rack's rows, columns, well names and well positions, defined once |
| `cells/` | one folder per cell, a simulator or real hardware; `cells/simulator01/` is the only one for now: its deck, devices (ports, settings) and demo deck |
| `library/` | known hardware and labware, for any cell: `kinds.py` (kinds of device and their commands, `@device_type`, `@command`), `protocols.py` (wire protocols), `hardware/` (modules: a kind implemented in a protocol, `@hardware`), `labware.py` (`SBS96`) |
| `devices.py` | the cell's devices connected, one hardware module each (optional `trace` callback: every line sent and its reply) |
| `operations.py` | `Workcell`: pick, place, scan, weigh, heat ... by name |
| `controller.py` | the service: one owner of the hardware, one operation at a time, a fault latch |
| `api.py`, `__main__.py` | the service's JSON-lines API (`make ctl`, port 8700) and its one-shot client |
| `capabilities.py` | the `@device` and `@operation` decorators, and `reflect()`: the capability model read back from them |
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
`describe_cell` (bays, rack geometry, instruments, their operations and limits) and `rack_inventory(bay)`
(which wells hold vials now). The same answers as plain REST, to look at by hand, and the capability model
itself as data:
```
curl 127.0.0.1:8710/describe
curl 127.0.0.1:8710/capabilities          # also: python -m controller do capabilities
curl 127.0.0.1:8710/racks/3
```

## Declaring capabilities

What the cell can do is declared where it is implemented, and read back by reflection: nothing is written down a
second time. Four places, each saying one thing:
```python
# library/kinds.py: a kind of device and the commands any device of the kind answers, whoever made it
@device_type("heater", role="instrument")
class Heater(Hardware):
    @command
    async def heat(self, celsius) -> float: ...

# library/hardware/heater.py: a module that implements the kind, every command, in the protocol it speaks
@hardware(protocol=TaggedConn, ports=("line",))
class HeaterClient(Heater):
    async def heat(self, celsius):
        reply = await self.line.ask(f"HEAT,{num(celsius)}") ...

# controller.py: an operation, which device it occupies, its parameters, results and an example result
@operation(
    uses="heater",
    description="Heat the vial in the heater well; completes when ...",
    params=[Param("celsius", "number", unit="C", limits="celsius")],  # the range: the heater's
    results=[Result("target", "number", unit="C"), Result("celsius", "number", unit="C")],
    example={"target": 40.0, "celsius": 40.0},
)
async def _op_heat(self, celsius): ...

# cells/simulator01/devices.py: this cell's heater, where it stands, how to reach it, its own range
Instance("heater", HeaterClient, "heats the vial standing in its well; ...", station="heater",
         ports={"line": "heater"}, settings={"celsius": (25, 100)})
```
A cell's folder (`cells/<cell>/__init__.py`) gathers its deck, devices, ports and demo deck into one `CELL`;
`cells.DEFAULT` is the one the controller runs (only `simulator01` for now). Another simulator or real hardware is
another folder, using the same library or adding to it. `capabilities.reflect(cell)` collects everything into one
model. From it come the controller's
locks (which hardware an operation occupies), the checks on every request (heat at 150 C is refused before the
heater is asked), the planner's `describe_cell`, and the `capabilities` the controller publishes. An `_op_` method
without `@operation`, a declaration that does not match its method, a device standing at a station the deck does
not have, or a limit no device setting gives is an error, not a silent gap. So is a hardware module that leaves
a command of its kind out, or a device whose ports are not the module's.

Hardware from another maker, speaking another dialect, is another module of the same kind: it overrides the
kind's commands in its own protocol (an existing one of `library/protocols.py`, or a new class there with `open`,
`ask` and `close`), and a cell declares it in place of the old one. The controller's operations call only the
kind's commands, so nothing else changes.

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
