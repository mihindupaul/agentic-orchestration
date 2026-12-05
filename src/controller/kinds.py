"""Kinds of device: what the controller may ask of a device of each kind, whoever made it and whatever it speaks.

A kind is a class marked `@device_type`; its `@command` methods are the commands. A cell's operations
(`cells/<cell>/operations.py`) call only these, so any driver with the same methods can stand in a cell. A cell
names the kind and the driver of each device (`cells/<cell>/devices.py`); a driver does not subclass the kind or
know the controller: it is a plain class with these methods and async `setup()` / `stop()`, as PyLabRobot's
device-driver guide asks. The simulator's drivers are in `src/plr_simulator_drivers`; one of PyLabRobot's own
drivers fits wherever it has the methods.

The commands take PyLabRobot's names and units where its drivers have them (`read_weight` in grams,
`set_temperature` in Celsius, `scan_barcode` returning a PLR `Barcode` or None), so PyLabRobot's drivers fit
without an adapter wherever their methods match.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from .capabilities import command, device_type

if TYPE_CHECKING:
    from pylabrobot.resources.barcode import Barcode


class Device:
    """What every device has, whatever its kind: it is set up before use and stopped after. Neither may change
    anything on the device: stopping the controller leaves a heating heater heating."""

    @command
    async def setup(self) -> None: ...

    @command
    async def stop(self) -> None: ...


@device_type("scara_arm", role="arm")
class Arm(Device):
    """Moves to x, y, z (mm, the cell's frame) and opens or closes its gripper. Moves may be queued by the arm:
    `sync` waits for them and raises ArmFault if the arm stopped in an error."""

    @command
    async def enable(self) -> None: ...

    @command
    async def disable(self) -> None: ...

    @command
    async def clear_error(self) -> None: ...

    @command
    async def emergency_stop(self) -> None: ...

    @command
    async def speed(self, percent: int) -> None: ...

    @command
    async def pose(self) -> tuple:
        """(x, y, z, r)."""

    @command
    async def move(self, x: float, y: float, z: float) -> None:
        """A straight move to x, y, z."""

    @command
    async def grip(self, close: bool) -> None:
        """Close (True) or open (False) the gripper: a state, so asking twice is harmless."""

    @command
    async def holding(self) -> bool:
        """The gripper holds something."""

    @command
    async def sync(self) -> None: ...


@device_type("balance", role="instrument")
class Balance(Device):
    """Weighs what is on its pan, in grams."""

    @command
    async def zero(self) -> None:
        """Set the zero point with the pan as it is now."""

    @command
    async def tare(self) -> None:
        """Take what is on the pan now as the tare: later readings are net of it."""

    @command
    async def read_weight(self, timeout: Literal["stable", 0] = "stable") -> float:
        """Grams. `"stable"` waits for a settled reading; 0 reads at once (PyLabRobot's convention)."""


@device_type("heater", role="instrument")
class Heater(Device):
    """Brings what stands in it to a temperature, in Celsius, and holds it there until told otherwise."""

    supports_active_cooling: bool = (
        False  # whether it can move down to a target below the current temperature
    )

    @command
    async def set_temperature(self, temperature: float) -> float:
        """Go to `temperature` and return once the device reports it stable there, with the temperature
        reached."""

    @command
    async def request_current_temperature(self) -> float: ...

    @command
    async def request_temperature_state(self) -> tuple:
        """(current, target or None when off, state: "OFF" | "HEATING" | "STABLE")."""

    @command
    async def stop_temperature_control(self) -> None:
        """Switch temperature control off; it drifts back toward ambient."""


@device_type("code_reader", role="instrument")
class CodeReader(Device):
    """Reads the code on the labware in front of it."""

    @command
    async def scan_barcode(self) -> Barcode | None:
        """The code read (a PyLabRobot `Barcode`), or None when no code could be read: a no-read is a result,
        not an error."""
