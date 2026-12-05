"""Orca embedded in this process: build a system for a plan and run its workflow live, through our drivers to the
controller. No Orca daemon, device gateway server or orca-client process takes part.

Orca 3 is built to run as a service: a daemon over a package folder, with device commands sent to a separate
orca-client process. Its runtime is plain Python objects all the same, and Orca's own test suite builds one in
memory (`tests/memory_activity.py` in the Orca repository); this module does what those tests do, so everything
that reaches into Orca's runtime internals is here, in one place:

  setup stores     `PackageSetupStoreFactory` over an empty temporary folder (every setting at its default), with
                   the arm's teachpoints served from memory (`_Teachpoints`) instead of `teachpoints/<arm>.json`
  activity         incidents and run records in in-memory SQLite, the operation record in a SQLite file in the
                   same temporary folder (Orca keeps it with a blocking engine), every device's mode LIVE
  gateway          `build_device_gateway` as a server builds it, never listening: no device connects to it
  drivers          Orca refuses a driver object handed to a device in code (a check run would reach the
                   instrument). The system is built with Orca's own simulators in place, and our drivers are bound
                   to the built resources afterwards (`_bind`). This runtime only ever runs LIVE.

Every vial thread starts with MANUAL_PLACE: in a live run it waits until its vial is registered at its rack well.
`run_workflow` does that registration itself, standing in for the operator who would confirm the vials in place.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from pathlib import Path

from cheshire_drivers.device_setup import BUILTIN_CLIENT
from orca.events.event_bus import EventBus
from orca.modes.device_modes import DeviceMode
from orca.modes.run_modes import WorkflowRunMode
from orca.runtime.db import create_blocking_sqlite_engine, create_memory_engine, Base
from orca.runtime.execution_phase import ExecutionPhase
from orca.runtime.execution_record_service import ExecutionRecordService
from orca.runtime.incident_service import IncidentService
from orca.runtime.server_events import ServerEvents
from orca.runtime.sqlite_execution_record_store import SqliteExecutionRecordStore
from orca.runtime.sqlite_incident_store import SqliteIncidentStore
from orca.runtime.sqlite_ops_history_store import SqliteOpsHistoryStore
from orca.runtime.startup import (
    ActivityServices,
    PackageSetupStoreFactory,
    build_device_gateway,
    build_runtime,
    connections_over,
    runtime_settings,
)
from orca.runtime.teachpoint_service import TeachpointService
from orca.runtime.unsaved_record import UnsavedRecordReporter
from orca.sdk.package import build_system

log = logging.getLogger("orca")

OPS_HISTORY_TABLES = ("ops_history", "ops_history_labware", "ops_history_device")


class _Teachpoints:
    """The arm's teachpoints, in memory (Orca's `ITeachpointStore`)."""

    def __init__(self, teachpoints: list) -> None:
        self._points = {t.position_id: t for t in teachpoints}

    async def get(self, position_id):
        return self._points.get(position_id)

    async def resolve(self, position_id):
        return self._points.get(position_id)

    async def list(self):
        return list(self._points.values())

    async def add(self, teachpoint) -> None:
        self._points[teachpoint.position_id] = teachpoint

    async def update(self, teachpoint) -> None:
        self._points[teachpoint.position_id] = teachpoint

    async def delete(self, position_id) -> bool:
        return self._points.pop(position_id, None) is not None

    async def create_schema(self) -> None:
        return None

    async def aclose(self) -> None:
        return None


class _Setup(PackageSetupStoreFactory):
    """Orca's setup stores over an empty folder (every setting at its default), the arm's teachpoints in memory."""

    def __init__(self, root: Path, arm: str, teachpoints: list) -> None:
        super().__init__(root, default_client=BUILTIN_CLIENT)
        self._arm = arm
        self._arm_points = TeachpointService(_Teachpoints(teachpoints))

    def teachpoints(self, device_id: str):
        if device_id == self._arm:
            return self._arm_points
        return super().teachpoints(device_id)


class _Live:
    """Every device runs LIVE (Orca's `IDeviceModes`): without it a LIVE run is executed as SIM."""

    async def mode_of(self, device_name: str) -> DeviceMode:
        return DeviceMode.LIVE

    async def set(self, device_name: str, mode: DeviceMode) -> None:
        return None


class Embedded:
    """One plan's Orca system, built and ready to run in this process. `await Embedded.build(...)`, then
    `run_workflow`, then `close()` (run_workflow closes it)."""

    def __init__(self, folder, build, setup, drivers: dict) -> None:
        self._folder, self.build, self._setup, self._drivers = (
            folder,
            build,
            setup,
            drivers,
        )
        self._services: list = []

    @classmethod
    async def build(
        cls,
        name: str,
        topology,
        workflow,
        *,
        arm: str,
        teachpoints: list,
        drivers: dict,
        description: str = "",
    ) -> "Embedded":
        """Build the system for `topology` and `workflow`, with `teachpoints` for the transporter `arm`. `drivers`
        maps each resource's name to the driver that runs it live (bound after the build, see the module docstring).
        This is where Orca computes the arm's routes."""
        folder = tempfile.TemporaryDirectory(
            prefix="orca_embedded_", ignore_cleanup_errors=True
        )
        root = Path(folder.name)
        setup = _Setup(root, arm, teachpoints)
        ops_engine = create_blocking_sqlite_engine(root / "ops.db")
        Base.metadata.create_all(
            ops_engine, tables=[Base.metadata.tables[t] for t in OPS_HISTORY_TABLES]
        )
        built = await build_system(
            name,
            topology,
            setup,
            workflow,
            description=description,
            event_bus=EventBus(),
            ops_history_store=SqliteOpsHistoryStore(ops_engine),
        )
        embedded = cls(folder, built, setup, drivers)
        embedded._bind()
        return embedded

    def _bind(self) -> None:
        """Put our drivers in place of the simulators the system was built with."""
        for resource in [*self.build.system.devices, *self.build.system.transporters]:
            driver = self._drivers.get(resource.name)
            if driver is not None:
                resource._driver = driver

    async def runtime(self):
        """A runtime over the built system, not started."""
        incidents = IncidentService(SqliteIncidentStore(create_memory_engine()))
        unsaved = UnsavedRecordReporter(incidents.record)
        incidents.report_unsaved_to(unsaved)
        records = ExecutionRecordService(
            SqliteExecutionRecordStore(create_memory_engine()), unsaved
        )
        for service in (incidents, records):
            await service.ensure_schema()
            service.start_drain_task()
            self._services.append(service)
        system = self.build.system
        activity = ActivityServices(
            labware=system.labware_service,
            incidents=incidents,
            execution_records=records,
            ops_history=system.ops_history.store,
            device_modes=_Live(),
            unsaved_records=unsaved,
        )
        gateway = build_device_gateway(ServerEvents(), None)
        return build_runtime(
            system,
            setup=self._setup,
            activity=activity,
            connections=connections_over(gateway),
            event_bus=self.build.event_bus,
            settings=runtime_settings(None),
        )

    async def close(self) -> None:
        """Close our drivers' controller connections and Orca's services, and remove the temporary folder."""
        for driver in {id(d): d for d in self._drivers.values()}.values():
            shutdown = getattr(driver, "_shutdown", None)
            if shutdown is not None:
                await shutdown()
        for service in self._services:
            await service.aclose()
        self._services.clear()
        self._folder.cleanup()


async def _place_when_asked(runtime, execution_id: str) -> None:
    """Operator stand-in: whenever a thread waits for its vial, register it where the thread wants it.

    This is the same step as the "I placed it" remedy Orca offers an operator (`orca labware register`)."""
    done: set = set()
    while True:
        for thread in runtime.threads.list(execution_id):
            if thread.status == "AWAITING_MANUAL_PLACE" and thread.id not in done:
                await runtime.labware.register(
                    thread.labware_template_name,
                    location=thread.waiting_for,
                    confirm=True,
                    reason="vial in place",
                )
                log.info(
                    "registered %s at %s",
                    thread.labware_template_name,
                    thread.waiting_for,
                )
                done.add(thread.id)
        await asyncio.sleep(0.1)


async def run_workflow(embedded: Embedded, name: str, on_submitted=None) -> float:
    """Run workflow `name` of an embedded system live, then close it. `on_submitted(runtime, execution_id)` is
    called once it is submitted, e.g. for a window that shows its phase or stops it. Returns the elapsed seconds."""
    runtime = await embedded.runtime()
    await runtime.start()
    t0 = time.monotonic()
    placing = None
    try:
        sub = await runtime.submit(
            embedded.build.system.get_workflow_template(name),
            mode=WorkflowRunMode.LIVE,
        )
        placing = asyncio.create_task(_place_when_asked(runtime, sub.execution_id))
        if on_submitted:
            on_submitted(runtime, sub.execution_id)
        status = await runtime.wait_for_execution(sub)
        if status.status is not ExecutionPhase.COMPLETED:
            raise RuntimeError(f"{name} ended {status.status.value}: {status.error}")
    finally:
        if placing:
            placing.cancel()
        await runtime.shutdown(confirm=True)
        await embedded.close()
    return time.monotonic() - t0
