# Device drivers in PyLabRobot's pattern

The simulator's devices are driven by `src/plr_simulator_drivers`, a package of
[PyLabRobot](https://github.com/PyLabRobot/pylabrobot) (PLR) style drivers that knows nothing of the controller. A
cell in the controller names a driver for each of its devices: one of these, or one of PyLabRobot's own. This page
records which PyLabRobot that is, what its driver guide asks, and how the controller uses the drivers.

## Which PyLabRobot
Orca does not use PyLabRobot itself, but its driver layer (`cheshire-drivers` 2.1.1) pins a Cheshire Labs fork of it
at commit `c674fa1` (version string 0.2.2). The controller pins the same commit (`pyproject.toml`, the
`controller` extra), so the controller and Orca share one PyLabRobot in uv's environment. When Orca's drivers move to
another PyLabRobot, the controller's pin moves with them.

The guide is `docs/contributor_guide/device-driver-guide.md` in the fork at that commit (the same text as upstream).

## The package
```
src/plr_simulator_drivers/
  arm.py          WorkcellArm(host, dashboard_port=29999, motion_port=30003)
  balance.py      WorkcellBalance(host, port=5001)
  heater.py       WorkcellHeater(host, port=5003)
  code_reader.py  WorkcellCodeReader(host, port=5002)
  admin.py        SimAdmin(host, port=9000): the simulator's admin channel (placing racks, faults; the device shell's back door)
  framing.py      LineConn, TaggedConn: the simulator's framings on pylabrobot.io.Socket
  errors.py       SimulatorDeviceError(code), ArmError, NoReply (a TimeoutError), ConnectionLost (a ConnectionError)
```
It depends on PyLabRobot and the standard library only, so any program can drive the simulator with it:
```python
balance = WorkcellBalance("192.168.64.4")
await balance.setup()
grams = await balance.read_weight()        # once stable
await balance.stop()
```

## What the guide asks, and how the drivers meet it
| The guide | The drivers |
|---|---|
| "One file, one plain class" whose public methods are the device's operations; the old frontend/backend split and capability machinery are deprecated | One class per device and file, re-exported from `__init__.py`; no PLR frontend or backend class, no base class at all |
| Use `pylabrobot.io` for all device communication | Every connection is a `pylabrobot.io.Socket` (`framing.py`); the framing classes add only the message format and the package's errors |
| Async `setup()` / `stop()` | Open and close the connections |
| Leave the device as you found it at each lifecycle boundary | `stop()` only disconnects: a heater keeps heating |
| Log with `logging.getLogger(__name__)`, `%`-style arguments, no `print` | A module logger in every driver and in `framing.py`; `Socket` adds its own I/O log |
| Prefer string `Literal[...]` over enums | `read_weight(timeout: Literal["stable", 0])` |
| No non-idempotent public commands | `grip(close)` sets a state; `tare`, `set_temperature`, `stop_temperature_control` are safe to repeat |
| PLR's default units, no unit in the name | Grams, Celsius, millimetres; `set_temperature(temperature)` |
| Test through a mocked or captured transport | `tests/plr_simulator_drivers/` drives the simulator with the drivers alone, and records a balance reading with `pylabrobot.io.capture` |
| Warn in `setup()` when a driver is not verified on hardware | Not applicable: the simulator is the hardware these drivers are for, and the tests run them against it |

The guide's other points (a hello-world notebook, `docs/_static/devices.json`, API docs) are for drivers contributed
to PyLabRobot itself; these stay in this project.

## How a cell uses a driver
The controller's kinds of device (`controller/kinds.py`: `Arm`, `Balance`, `Heater`, `CodeReader`) say what
a cell's operations may ask of a device. A cell declares each device as a kind plus a driver
(`cells/simulator01/devices.py`):
```python
Instance("heater", Heater, WorkcellHeater, "heats the vial standing in its well; ...",
         station="heater", ports={"port": "heater"}, settings={"celsius": (25, 100)})
```
- The driver does not subclass the kind. When the cell is reflected, the controller checks that the driver has every
  command of the kind and `setup` / `stop`, and that it takes the port arguments the cell gives it.
- `ports` maps the driver's constructor arguments to the cell's ports (`{"port": "heater"}`, or the arm's
  `{"dashboard_port": ..., "motion_port": ...}`). The controller also passes `host`, the device's `name` and the
  shell's `trace` to a driver that takes them.
- The kinds use PyLabRobot's method names, so a PyLabRobot driver whose methods match a kind can be declared as it
  is: its generic serial code reader (`pylabrobot.generic.line_barcode_scanner.SerialBarcodeScanner`) has
  `scan_barcode() -> Barcode | None`, `setup` and `stop`, and fits `CodeReader`
  (`tests/controller/test_capabilities.py` declares it). A driver whose names differ needs a small adapter class.

The commands, kind by kind:
- **Balance**: `zero`, `tare`, `read_weight(timeout="stable" | 0)` in grams, as PLR's scale drivers. The workcell's
  balance has one zero command, so `zero` and `tare` are the same command on it.
- **Heater**: `set_temperature`, `request_current_temperature`, `stop_temperature_control` and
  `supports_active_cooling`, as PLR's temperature controller drivers. `set_temperature` returns once the heater reports
  itself stable at the target, with the temperature reached; nothing polls. `request_temperature_state` adds what the
  `temperature` operation reports (target, and OFF / HEATING / STABLE).
- **Code reader**: `scan_barcode()` returns a PLR `Barcode` (the code, symbology "Code 128 (Subset B and C)", on the front of the vial), or
  `None` when no code reads, as PLR's barcode scanner drivers do. The `scan` operation passes a no-read on as
  `code: null`; the workflow decides what to do about it.
- **Arm**: PLR's arm drivers work on PLR resources (approach, pick up, drop). Here pick and place belong to the
  controller's deck (`controller/operations.py`), and the arm only moves to x, y, z and grips, so its commands are its
  own.

## Errors
A driver raises its own exceptions. What they mean to the controller is the cell's to say:
```python
ERRORS = ((ArmError, ArmFault), (SimulatorDeviceError, DeviceError))      # cells/simulator01/devices.py
```
For every driver, Python's `TimeoutError` and `ConnectionError` (what PyLabRobot's transports raise; `NoReply` and
`ConnectionLost` are those) mean `DeviceTimeout`. The controller's devices layer (`controller/devices.py`, `Driven`)
translates on every driver call, so the cell's operations and the fault latch see only the controller's errors,
whoever wrote the driver.

## The transport and accept-then-complete
The instruments are accept-then-complete: `<id>,HEAT,40` is answered `<id>,ACK` at once and `<id>,OK,REACHED,40.0`
when the heater is stable, and several requests can be in flight on one connection. `pylabrobot.io.Socket` moves the
bytes; `TaggedConn` (`framing.py`) runs a reader on it that hands each line to the request with its id, so a quick
reading never waits behind a slow heat. `LineConn` carries the arm's one-request-at-a-time ports the same way.

## Adding a device
To the simulator: the device in `src/simulator`, a driver for its protocol in `src/plr_simulator_drivers`, and the
device declared in a cell with its kind (a new kind in `controller/kinds.py` if none fits). For real
hardware: a cell of its own that declares PyLabRobot's driver for it, where one fits a kind.

## What MCP publishes
Unchanged by any of this: the controller's operations, with units, limits and results, never device methods. Each
device's kind, driver (`implementation`) and ports are published for a person checking the configuration.
