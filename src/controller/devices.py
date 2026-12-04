"""The devices a cell declares, connected: one hardware module of the library per device.

Each module (`library/hardware/`) implements a kind of device (`library/kinds.py`) in the protocol it speaks
(`library/protocols.py`). Only wire protocols are used, never simulator internals, so a module talks to real
hardware that speaks the same dialect, and a cell with other hardware declares other modules.
"""

from __future__ import annotations


class Devices:
    """One client per device the cell declares, under the name the cell gives it (`dev.heater`, `dev.arm` ...).
    `admin` exists only when the cell has a simulator admin channel and its port is given."""

    def __init__(self, host: str, ports: dict | None = None, trace=None, cell=None):
        from .cells import DEFAULT

        self.cell = cell or DEFAULT
        p = {**self.cell.ports, **(ports or {})}
        self.clients = {i.name: i.connect_to(host, p, trace) for i in self.cell.devices}
        for name, client in self.clients.items():
            setattr(self, name, client)
        self.admin = None
        if self.cell.admin and p.get(self.cell.admin) is not None:
            from .library.hardware.sim_admin import SimAdmin

            self.admin = SimAdmin(host, p[self.cell.admin])  # never traced

    def lines(self) -> dict:
        """Every connection by name (an instrument by its own name, the arm by its ports' names), for sending a
        command exactly as typed."""
        out = {}
        for client in self.clients.values():
            out.update(client.connections)
        if self.admin is not None:
            out["admin"] = self.admin.conn
        return out

    async def connect(self) -> "Devices":
        for client in self.clients.values():
            await client.connect()
        if self.admin is not None:
            await self.admin.connect()
        return self

    async def close(self) -> None:
        for client in self.clients.values():
            await client.close()
        if self.admin is not None:
            await self.admin.close()
