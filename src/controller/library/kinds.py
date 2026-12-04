"""Kinds of device: what the controller may ask of a device of each kind, whoever made it and whatever it speaks.

A kind is a class marked `@device_type`; its `@command` methods are the commands. The controller's operations
(`operations.py`) call only these, so any hardware module that implements a kind can stand in a cell. A module
(`library/hardware/`) subclasses the kind, overrides every command in its own protocol and declares how it is
reached with `@hardware(protocol=..., ports=...)`:

    @hardware(protocol=TaggedConn, ports=("line",))
    class HeaterClient(Heater):
        async def heat(self, celsius): reply = await self.line.ask(f"HEAT,{celsius}") ...

`Hardware` gives every module its connections: one per declared port, of the declared protocol, as an attribute
named after the port (`self.line`, or `self.dashboard` and `self.motion` for an arm on two ports).

Stdlib only.
"""

from __future__ import annotations

from ..capabilities import command, device_type


class Hardware:
    """The base of every hardware module: its connections, built from its `@hardware` declaration."""

    def __init__(self, host: str, ports: dict, name: str, trace=None):
        """`ports`: the module's port -> number; `name`: the device's name in the cell (what a trace shows)."""
        wiring = self.__hardware__
        self.name = name
        self.connections = {}  # by the name a trace shows: the device's for one port, else the port's
        for port in wiring.ports:
            label = name if len(wiring.ports) == 1 else port
            conn = wiring.protocol(host, ports[port], wiring.timeout_s, label, trace)
            setattr(self, port, conn)
            self.connections[label] = conn

    async def connect(self) -> None:
        for conn in self.connections.values():
            await conn.open()

    async def close(self) -> None:
        for conn in self.connections.values():
            await conn.close()

    @command
    async def status(self) -> str:
        """The device's own state, as it reports it (for a person)."""


@device_type("scara_arm", role="arm")
class Arm(Hardware):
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
    async def grip(self, close: bool) -> None: ...

    @command
    async def holding(self) -> bool:
        """The gripper holds something."""

    @command
    async def sync(self) -> None: ...


@device_type("balance", role="instrument")
class Balance(Hardware):
    @command
    async def tare(self) -> None: ...

    @command
    async def weigh(self) -> float:
        """Grams, once the reading is stable."""


@device_type("code_reader", role="instrument")
class CodeReader(Hardware):
    @command
    async def read(self) -> str | None:
        """The decoded code, or None for a no-read."""


@device_type("heater", role="instrument")
class Heater(Hardware):
    @command
    async def heat(self, celsius: float) -> float:
        """Heat to `celsius` and complete once stable there; the temperature then."""

    @command
    async def off(self) -> None: ...

    @command
    async def temperature(self) -> tuple:
        """(current celsius, target or None when off, state OFF | HEATING | STABLE)."""
