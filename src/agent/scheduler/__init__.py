"""The agent's scheduler: the workcell as Orca resources (Orca driver plug-in), so Orca schedules a compiled
plan over the arm and the instruments the controller declares.

  compiler.py an approved WorkflowSpec -> Orca topology + workflow, one thread per vial; evaluates the rules
              and runs it.
  core.py     Orca-free: the controller's operations, outcomes sorted the way Orca needs them.
  cell.py     the driver layer, built once from the controller's declaration (arm as transporter, one device
              per declared instrument), and the rack-well positions a plan adds; each driver talks through
              core to the workcell controller.
  embedded.py Orca embedded in this process: builds a plan's system and runs its workflow live (no daemon).

Only core imports without Orca installed; the rest (and the compiler) needs Orca and cheshire-drivers (the orca extra).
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
