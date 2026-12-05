"""simulator01's devices: the kind of each device, the driver that drives it (`src/plr_simulator_drivers`), where it
stands and how to reach it, and what the drivers' errors mean to the controller.

The ports are the simulator's (src/simulator), on the host the controller is given (127.0.0.1 for the container,
the VM's address for the UTM VM). The heater's temperature range is this heater's: the `heat` operation takes its
limits from here.
"""

from __future__ import annotations

from plr_simulator_drivers import (
    ArmError,
    SimulatorDeviceError,
    WorkcellArm,
    WorkcellBalance,
    WorkcellCodeReader,
    WorkcellHeater,
)

from ...capabilities import Instance
from ...errors import ArmFault, DeviceError
from ...kinds import Arm, Balance, CodeReader, Heater

PORTS = {
    "arm_dashboard": 29999,
    "arm_motion": 30003,
    "balance": 5001,
    "scanner": 5002,
    "heater": 5003,
    "admin": 9000,  # the simulator's admin channel (rack maps); real hardware has none
}

DEVICES = (
    Instance(
        "arm",
        Arm,
        WorkcellArm,
        "moves one vial at a time between rack wells and the instruments' stations",
        ports={"dashboard_port": "arm_dashboard", "motion_port": "arm_motion"},
    ),
    Instance(
        "balance",
        Balance,
        WorkcellBalance,
        "weighs the vial set down on its pan; holds one vial at a time",
        station="balance",
        ports={"port": "balance"},
    ),
    Instance(
        "scanner",
        CodeReader,
        WorkcellCodeReader,
        "reads the 2D code on the bottom of the vial standing in its well; holds one vial at a time",
        station="scanner",
        ports={"port": "scanner"},
    ),
    Instance(
        "heater",
        Heater,
        WorkcellHeater,
        "heats the vial standing in its well; holds one vial at a time, and the arm is free while it heats",
        station="heater",
        ports={"port": "heater"},
        settings={"celsius": (25, 100)},  # the range this heater accepts
    ),
)

# What the drivers' own errors mean here: an arm stopped in an error needs an operator (the controller's fault
# latch); any other answer that is an error is a device error, its code kept. Lost replies and connections are
# the controller's own rule for every driver (`errors.DRIVER_ERRORS`).
ERRORS = ((ArmError, ArmFault), (SimulatorDeviceError, DeviceError))
