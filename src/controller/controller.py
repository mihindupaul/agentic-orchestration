"""The controller service: the one owner of the hardware, running one operation at a time, for any cell.

The operations themselves are the cell's (`cells/<cell>/operations.py`, each declared with `@operation`); this
service runs them and adds what shared hardware needs:
  - one operation at a time per piece of hardware (arm, code reader, balance, heater): a request for hardware
    that is busy is refused, not queued, while the others carry on (the heater can be read while the arm
    moves);
  - a fault latch: after an arm fault, a lost reply or a lost vial, every operation is refused until an
    operator has made the cell safe and called `clear_fault`;
  - a log of what was done.
It makes no decisions about samples. Sequencing operations into a rack job, retrying, and deciding what
to do with a tube that would not scan belong to the workflow that calls it (Orca, compiled by the agent).
"""

from __future__ import annotations

import asyncio
import contextlib
import time

from . import cell
from .capabilities import Cell, reflect
from .devices import Devices
from .errors import (
    ArmFault,
    ControllerBusy,
    ControllerFault,
    DeviceError,
    DeviceTimeout,
    InvalidRequest,
    OperationError,
    VialLost,
)
from .operations import Workcell


class Controller:
    def __init__(self, host: str, ports: dict | None = None, cell: Cell | None = None):
        """The controller for `cell` (default: `cells.DEFAULT`), its devices at `host`; `ports` overrides the cell's
        port numbers (tests run the simulator on free ports)."""
        from .cells import DEFAULT

        self.declaration = (
            cell or DEFAULT
        )  # the cell, as its folder under cells/ declares it
        self.model = reflect(
            self.declaration
        )  # the operations as its devices take them
        self.deck = self.declaration.deck
        self.dev = Devices(host, ports, cell=self.declaration)
        self.cell = Workcell(
            self.dev, self.deck
        )  # the labware operations on its devices
        self.arm, self.admin = self.dev.arm, self.dev.admin
        self.fault: str | None = None
        # one lock per piece of hardware an operation declares it occupies (None: a lookup that needs nothing)
        uses = {op.uses for op in self.model.operations.values()}
        self._locks = {name: asyncio.Lock() for name in uses if name}
        self._events: list = []

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> "Controller":
        await self.dev.connect()
        await self.cell.enable()
        await (
            self.cell.home_from_anywhere()
        )  # nobody has said what stands on the deck yet
        self._log("started")
        return self

    async def stop(self) -> None:
        await self.dev.close()

    def _log(self, msg: str, **kw) -> None:
        self._events.append({"t": time.time(), "msg": msg, **kw})
        del self._events[:-500]

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        busy = sorted(name for name, lock in self._locks.items() if lock.locked())
        return {
            "fault": self.fault,
            "busy": bool(busy),
            "busy_hardware": busy,
            "at": self.cell.at.name if self.cell.at else None,
            "bays": sorted(self.deck.bays),
            "stations": sorted(self.deck.stations),
            "operations": list(self.model.operations),
            "racks": self.racks(),  # what the controller takes to stand in each bay (set_rack)
        }

    def events(self, n: int = 50) -> list:
        return self._events[-n:]

    def describe(self) -> dict:
        """What the cell is and what it can do, in words for a planner (cell.py): served over MCP."""
        return cell.describe(self.declaration)

    def capabilities(self) -> dict:
        """The same as data: the deck, the devices and the operations as declared (capabilities.py)."""
        return cell.capabilities(self.declaration)

    def configuration(self) -> dict:
        """Everything the cell declares and how it is reached now, for a person verifying the configuration
        (cell.py): served over MCP and REST."""
        return cell.configuration(
            self.declaration,
            {
                "connected": True,
                "host": self.dev.host,
                "ports": dict(self.dev.ports),
                "fault": self.fault,
                "arm_at": self.cell.at.name if self.cell.at else None,
            },
        )

    # ------------------------------------------------------------------ the deck
    def set_rack(self, bay: int, rack_type: str | None) -> dict:
        """Say which rack stands in `bay` (a rack type's name, or None for no rack), as the person running a plan
        states it: the controller cannot see its deck, so it takes the plan's word, and a deck that differs shows
        when the arm gets there (an empty grip, a collision). Refused while hardware is busy."""
        if any(lock.locked() for lock in self._locks.values()):
            raise ControllerBusy("the deck cannot change while an operation runs")
        try:
            self.cell.set_rack(int(bay), rack_type)
        except (ValueError, TypeError) as exc:
            raise InvalidRequest(str(exc))
        self._log("set_rack", bay=int(bay), rack_type=rack_type)
        return {"bay": int(bay), "rack_type": rack_type}

    def racks(self) -> dict:
        """The rack the controller takes to stand in each bay now (None: no rack)."""
        return {b: (r.name if r else None) for b, r in sorted(self.cell.racks.items())}

    # ------------------------------------------------------------------ operations
    async def run(self, op: str, **args) -> dict:
        """Run one operation and return its result. Raises ControllerBusy / ControllerFault (nothing
        happened), InvalidRequest (can never work as asked) or the operation's own error."""
        declared = self.model.operations.get(op)
        if declared is None:
            raise InvalidRequest(
                f"unknown operation {op!r} (have {', '.join(self.model.operations)})"
            )
        if self.fault:
            raise ControllerFault(f"faulted: {self.fault}; clear_fault first")
        resource = declared.uses
        lock = self._locks.get(resource)
        if lock is not None and lock.locked():
            raise ControllerBusy(f"the {resource} is busy with another operation")
        fn = self.declaration.operation(op)  # the cell's (cells/<cell>/operations.py)
        args = declared.check(args)  # as declared: names, types, ranges
        async with lock or contextlib.nullcontext():
            try:
                result = await fn(self.cell, **args)
            except ValueError as exc:  # bad address, bad well name
                raise InvalidRequest(str(exc))
            except (ArmFault, DeviceTimeout, VialLost) as exc:
                self.cell.forget_position()
                self.fault = f"{type(exc).__name__}: {exc}"
                self._log("fault", op=op, error=self.fault)
                raise
            except (OperationError, DeviceError) as exc:
                self.cell.forget_position()
                self._log("failed", op=op, args=args, error=str(exc))
                raise
            self._log(op, args=args, result=result)
            return result

    # ------------------------------------------------------------------ operator actions
    async def emergency_stop(self) -> None:
        await self.arm.emergency_stop()
        self.fault = "emergency stop"
        self._log("emergency stop")

    async def clear_fault(self) -> None:
        """Operator action: the arm is clear, the gripper is empty and the workcell is safe."""
        await self.arm.clear_error()
        await self.cell.enable()
        await self.cell.home_from_anywhere()  # the arm may have stopped anywhere
        self.fault = None
        self._log("fault cleared")
