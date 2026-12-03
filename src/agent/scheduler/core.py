"""Everything the Orca driver does, minus the Orca types.

The cell's Orca drivers (cell.py) offer the controller's operations as the controller declares them (its
`capabilities`, read once when the driver layer is built); nothing here lists them. Orca workflows compose them:
which vials, in what order, what to do when a code will not read. Nothing here sequences vials.

Outcomes are split the way a workflow needs them:
  - results it can branch on come back as data: a no-read (`code` is None), a heater that has not
    settled yet (`stable` False), a pick that found no vial (`picked` False). `heat` returns when the
    heater reports the target reached (its completion); how long to hold it there is the workflow's decision;
  - CoreRefused: nothing happened, the station is busy or faulted;
  - CoreRejected: the request can never work as written (no such bay, nothing to place);
  - CoreFailed: something went wrong in the cell (vial lost, arm fault) and an operator is needed;
  - CoreUnknown: the request went out and the answer was lost.
"""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass

from controller.api import ControllerClient
from controller.errors import (
    ArmFault,
    ControllerBusy,
    ControllerFault,
    DeviceError,
    DeviceTimeout,
    GripperEmpty,
    InvalidRequest,
    OperationError,
    ControllerError,
    VialLost,
)


class CoreRefused(RuntimeError):
    """Nothing happened; the station is busy or faulted. Asking again later may work."""


class CoreRejected(RuntimeError):
    """The request can never work as written."""


class CoreFailed(RuntimeError):
    """The action started and the cell needs an operator (vial lost, arm fault, device error)."""

    def __init__(self, message: str, results: dict | None = None):
        super().__init__(message)
        self.results = results or {}


class CoreUnknown(RuntimeError):
    """A request went out and the answer was lost. Check the station before retrying."""


@dataclass
class ControllerConfig:
    ctl_host: str = "127.0.0.1"
    ctl_port: int = 8700

    @classmethod
    def from_env(cls) -> "ControllerConfig":
        """The controller's address from the environment (CONTROLLER_HOST / CONTROLLER_PORT), so a site needs
        no code change."""
        return cls(
            ctl_host=os.environ.get("CONTROLLER_HOST", "127.0.0.1"),
            ctl_port=int(os.environ.get("CONTROLLER_PORT", "8700")),
        )


class CellCore:
    def __init__(self, config: ControllerConfig | None = None):
        self.cfg = config or ControllerConfig()
        self.ctl = ControllerClient(self.cfg.ctl_host, self.cfg.ctl_port)

    @property
    def connected(self) -> bool:
        return self.ctl.is_open

    async def connect(self) -> None:
        if not self.ctl.is_open:
            try:
                await self.ctl.open()
            except OSError as exc:
                raise CoreRefused(
                    f"controller not reachable at {self.cfg.ctl_host}:{self.cfg.ctl_port}: {exc}"
                )

    async def close(self) -> None:
        await self.ctl.close()

    # ------------------------------------------------------------------ actions
    async def capabilities(self) -> dict:
        """What the controller declares it can do (its capability model, as data)."""
        await self.connect()
        try:
            return (await self.ctl.call("capabilities"))["capabilities"]
        except (ConnectionError, OSError, asyncio.IncompleteReadError) as exc:
            raise CoreUnknown(f"capabilities: no answer from the controller: {exc}")

    async def execute(self, action: str, params: dict | None = None) -> dict:
        """Run one controller operation and return its result. The caller has checked the arguments against
        the declaration; the controller checks them again. A place is given as `where`: "3 A1" for a rack
        well, "scanner" for a station."""
        args = dict(params or {})
        await self.connect()
        try:
            out = await self.ctl.call(action, **args)
        except GripperEmpty as exc:
            return {"picked": False, "reason": str(exc)}
        except (ControllerBusy, ControllerFault) as exc:
            raise CoreRefused(str(exc))
        except (VialLost, ArmFault, DeviceError) as exc:
            raise CoreFailed(f"{action}: {type(exc).__name__}: {exc}")
        except (InvalidRequest, OperationError) as exc:
            raise CoreRejected(f"{action}: {exc}")
        except (
            DeviceTimeout,
            ConnectionError,
            OSError,
            asyncio.IncompleteReadError,
        ) as exc:
            raise CoreUnknown(f"{action} was sent but its outcome is unknown: {exc}")
        except ControllerError as exc:
            raise CoreFailed(f"{action}: {exc}")
        out.pop("id", None)
        out.pop("ok", None)
        if action == "pick":
            out["picked"] = True
        return out
