"""simulator01: the imaginary workcell as the simulator (src/simulator) presents it.

deck.py      bays, stations, heights, home
devices.py     the devices: kind, driver, station, ports, settings; what driver errors mean
operations.py  the operations a client may ask for, each declared with @operation
labware.py     the demo deck
"""

from plr_simulator_drivers import SimAdmin

from ...capabilities import Cell, operations_in
from . import operations
from .deck import DECK
from .devices import DEVICES, ERRORS, PORTS
from .labware import DEMO_RACKS

CELL = Cell(
    name="simulator01",
    description="the imaginary sample-handling workcell, simulated (src/simulator)",
    deck=DECK,
    devices=DEVICES,
    ports=PORTS,
    admin="admin",
    admin_driver=SimAdmin,
    errors=ERRORS,
    operations=operations_in(operations),
    demo_racks=DEMO_RACKS,
)
