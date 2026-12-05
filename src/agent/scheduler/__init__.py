"""The agent's scheduler: the workcell as Orca resources (Orca driver plug-in), so Orca schedules a compiled
plan over the arm and the instruments the controller declares.

  core.py     Orca-free: the controller's operations, outcomes sorted the way Orca needs them.
  cell.py     the driver layer, built once from the controller's declaration (arm as transporter, one device
              per declared instrument), and the rack-well positions a plan adds; each driver talks through
              core to the workcell controller.
  runtime.py  Orca embedded in this process: runs a built system's workflow live.

The topology and workflow of a job come from the planning agent's compiler (src/agent/compiler.py).

Only core imports without Orca installed; the rest needs Orca and cheshire-drivers (.venv-orca).
"""

from .core import (
    CellCore,
    ControllerConfig,
    CoreFailed,
    CoreRefused,
    CoreRejected,
    CoreUnknown,
)

__all__ = [
    "CellCore",
    "ControllerConfig",
    "CoreRefused",
    "CoreRejected",
    "CoreFailed",
    "CoreUnknown",
]
