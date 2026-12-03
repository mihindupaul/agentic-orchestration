"""simulator01: the imaginary workcell as the simulator (src/simulator) presents it.

deck.py      bays, stations, heights, home
devices.py   the devices (library device types), their stations, ports and settings
labware.py   the demo deck
"""

from ...capabilities import Cell
from .deck import DECK
from .devices import DEVICES, PORTS
from .labware import DEMO_RACKS

CELL = Cell(
    name="simulator01",
    description="the imaginary sample-handling workcell, simulated (src/simulator)",
    deck=DECK,
    devices=DEVICES,
    ports=PORTS,
    admin="admin",
    demo_racks=DEMO_RACKS,
)
