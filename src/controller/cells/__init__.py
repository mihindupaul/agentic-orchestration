"""The workcells this controller can run, one folder each: a simulator or real hardware.

  simulator01/   the imaginary workcell's simulator (src/simulator), the only cell for now

Each folder declares a `CELL` (capabilities.Cell): its deck, its devices (library device types, where they stand,
their ports and settings) and its demo deck. With one cell there is nothing to choose; `DEFAULT` is it. A second
cell (another simulator, or real hardware) is a second folder, and choosing between them one setting.
"""

from .simulator01 import CELL as DEFAULT

__all__ = ["DEFAULT"]
