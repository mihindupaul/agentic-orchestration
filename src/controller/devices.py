"""The devices a cell declares, connected: one driver per device, as the controller sees it.

Each device has a driver (`cells/<cell>/devices.py` names it): a plain class with the commands of the device's kind
(`kinds.py`) and `setup()` / `stop()`. The simulator's drivers are in `src/plr_simulator_drivers`. Drivers
raise their own exceptions; `Driven` turns them into the controller's errors (`errors.py`), as the cell declares
(`Cell.errors`), so everything above this layer, the cell's operations included, sees only the controller's errors.
"""

from __future__ import annotations

import functools
import inspect

from .errors import DRIVER_ERRORS, translated


class Driven:
    """A driver as the controller uses it: the same methods and attributes, with its exceptions translated into
    the controller's errors. `driver` is the driver itself."""

    def __init__(self, driver, errors: tuple):
        self.driver = driver
        self._errors = errors

    def __getattr__(self, name: str):
        value = getattr(self.driver, name)
        if not inspect.iscoroutinefunction(value):
            return value
        errors = self._errors

        @functools.wraps(value)
        async def call(*args, **kwargs):
            try:
                return await value(*args, **kwargs)
            except Exception as exc:
                ours = translated(exc, errors)
                if ours is exc:
                    raise
                raise ours from exc

        return call


class Devices:
    """One client per device the cell declares, under the name the cell gives it (`dev.heater` ...). `arm` is
    the device with the arm's role, whatever its name. `admin` exists only when the cell has a simulator admin
    channel and its port is given."""

    def __init__(self, host: str, ports: dict | None = None, trace=None, cell=None):
        from .cells import DEFAULT

        self.cell = cell or DEFAULT
        p = {**self.cell.ports, **(ports or {})}
        self.host, self.ports = (
            host,
            p,
        )  # where the devices are reached, port name -> number
        errors = tuple(self.cell.errors) + DRIVER_ERRORS
        self.clients = {
            i.name: Driven(i.connect_to(host, p, trace), errors)
            for i in self.cell.devices
        }
        for name, client in self.clients.items():
            setattr(self, name, client)
        self.arm = self.clients[self.cell.arm.name]
        self.admin = None
        if self.cell.admin_driver and p.get(self.cell.admin) is not None:
            self.admin = Driven(
                self.cell.admin_driver(host, p[self.cell.admin]), errors
            )  # never traced

    def lines(self) -> dict:
        """Every connection by name (an instrument by its own name, the arm by its ports' names), for sending a
        command exactly as typed; a driver that shows none is left out."""
        out = {}
        for client in self.clients.values():
            out.update(getattr(client.driver, "connections", {}))
        if self.admin is not None:
            out["admin"] = self.admin.conn
        return out

    async def connect(self) -> "Devices":
        for client in self.clients.values():
            await client.setup()
        if self.admin is not None:
            await self.admin.setup()
        return self

    async def close(self) -> None:
        for client in self.clients.values():
            await client.stop()  # disconnects only: nothing changes on the hardware because the controller stopped
        if self.admin is not None:
            await self.admin.stop()
