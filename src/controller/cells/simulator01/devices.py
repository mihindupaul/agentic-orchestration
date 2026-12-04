"""simulator01's devices: which hardware modules of the library it has, where each stands, and how to reach it.

The ports are the simulator's (src/simulator), on the host the controller is given (127.0.0.1 for the container,
the VM's address for the UTM VM). The heater's temperature range is this heater's: the `heat` operation takes its
limits from here.
"""

from __future__ import annotations

from ...capabilities import Instance
from ...library.hardware import ArmClient, BalanceClient, HeaterClient, ScannerClient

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
        ArmClient,
        "moves one vial at a time between rack wells and the instruments' stations",
        ports={"dashboard": "arm_dashboard", "motion": "arm_motion"},
    ),
    Instance(
        "balance",
        BalanceClient,
        "weighs the vial set down on its pan; holds one vial at a time",
        station="balance",
        ports={"line": "balance"},
    ),
    Instance(
        "scanner",
        ScannerClient,
        "reads the 2D code on the bottom of the vial standing in its well; holds one vial at a time",
        station="scanner",
        ports={"line": "scanner"},
    ),
    Instance(
        "heater",
        HeaterClient,
        "heats the vial standing in its well; holds one vial at a time, and the arm is free while it heats",
        station="heater",
        ports={"line": "heater"},
        settings={"celsius": (25, 100)},  # the range this heater accepts
    ),
)
