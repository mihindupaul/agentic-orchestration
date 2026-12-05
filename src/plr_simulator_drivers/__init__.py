"""PyLabRobot-style drivers for the devices of the workcell simulator (`src/simulator`).

Each driver is one plain class, as PyLabRobot's device-driver guide asks (`docs/plr-drivers.md`): its public methods
are the device's operations, every byte goes through `pylabrobot.io` (`framing.py`), it starts with `setup()` and
stops with `stop()`, and it logs to its module's logger. The package depends on PyLabRobot and the standard library
only; it knows nothing of the controller, so any program can drive the simulator with it:

    balance = WorkcellBalance("192.168.64.4")       # port 5001
    await balance.setup()
    grams = await balance.read_weight()            # once stable

  arm.py          the SCARA arm, on two line ports (dashboard and motion)
  balance.py      the balance
  heater.py       the heated well
  code_reader.py  the code reader
  admin.py        the simulator's admin channel (rack maps, fault injection); real hardware has none
  framing.py      line request/reply and accept-then-complete, on `pylabrobot.io.Socket`
  errors.py       what the drivers raise

The method names follow PyLabRobot's own drivers where it has them (`read_weight`, `set_temperature`,
`scan_barcode`), so a program written against these drivers reads like one written against PyLabRobot's.
"""

from .admin import SimAdmin
from .arm import WorkcellArm
from .balance import WorkcellBalance
from .code_reader import WorkcellCodeReader
from .errors import ArmError, ConnectionLost, NoReply, SimulatorDeviceError
from .heater import WorkcellHeater

__all__ = [
    "ArmError",
    "ConnectionLost",
    "NoReply",
    "SimAdmin",
    "SimulatorDeviceError",
    "WorkcellArm",
    "WorkcellBalance",
    "WorkcellCodeReader",
    "WorkcellHeater",
]
