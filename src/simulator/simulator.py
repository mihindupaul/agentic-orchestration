from __future__ import annotations

import asyncio
from dataclasses import asdict

from .arm import Arm
from .clock import Clock
from .config import HeaterSpec, Layout, Timing
from .devices import Balance, Heater, Scanner
from .faults import KNOWN_FAULTS, Faults
from .kinematics import ik
from .racks import DEFAULT_FORMAT, RACK_FORMATS
from .servers import (
    ArmProtocol,
    serve_admin,
    serve_arm,
    serve_feedback,
    serve_instrument,
)
from .world import World

DEFAULT_PORTS = {
    "arm_dashboard": 29999,
    "arm_motion": 30003,
    "arm_feedback": 30004,
    "balance": 5001,
    "scanner": 5002,
    "heater": 5003,
    "admin": 9000,
}

# Demo setup: a rack of every format, so a plan can be tried on any of them. A full 96-position rack in bay 3
# (outer column, clearly visible from the front), an empty one in bay 8 (diagonally opposite, so moves between them
# are easy to follow) and a second full one in bay 2 whose vials have red caps, so they are easy to tell apart from
# bay 3's blue ones; then 50 mL tubes in bay 1 and 24-, 54-, 12- and 48-position racks in bays 4 to 7. Racks are loaded
# in this order, so the vials of bays 3, 8 and 2 keep the weights they had before the others were added.
DEMO_SOURCE_SLOT, DEMO_EMPTY_SLOT, DEMO_RED_SLOT = 3, 8, 2
DEMO_DECK = (  # (bay, rack type, vials (None: full), cap colour)
    (DEMO_SOURCE_SLOT, "sbs96", None, "blue"),
    (DEMO_EMPTY_SLOT, "sbs96", 0, "blue"),
    (DEMO_RED_SLOT, "sbs96", None, "red"),
    (1, "sbs6", 4, "blue"),
    (4, "sbs24", 10, "blue"),
    (5, "sbs54", 30, "blue"),
    (6, "sbs12", 7, "blue"),
    (7, "sbs48", 20, "blue"),
)


def load_demo_racks(world) -> None:
    for bay, kind, count, cap in DEMO_DECK:
        world.load_rack(bay, f"RACK{bay:03d}", rack_type=kind, count=count, cap=cap)


class Simulator:
    def __init__(
        self,
        layout: Layout | None = None,
        timing: Timing | None = None,
        seed: int = 1,
        heater: HeaterSpec | None = None,
    ):
        self.layout = layout or Layout()
        self.timing = timing or Timing()
        self.heater_spec = heater or HeaterSpec()
        self.clock = Clock(self.timing.time_scale)
        self.faults = Faults()
        self.world = World(self.layout, self.clock, seed)
        self.arm = Arm(self.world, self.clock, self.layout, self.timing, self.faults)
        self.balance = Balance(
            self.world, self.clock, self.timing, self.faults, seed + 1
        )
        self.scanner = Scanner(
            self.world, self.clock, self.timing, self.faults, self.arm
        )
        self.heater = Heater(
            self.world, self.clock, self.heater_spec, self.faults, self.arm
        )
        self._servers: list = []
        self.ports: dict = {}

    async def start(self, host: str = "127.0.0.1", ports: dict | None = None) -> dict:
        """Start all servers. Pass port 0 for any entry to get a free port (used by tests)."""
        self.ports = {**DEFAULT_PORTS, **(ports or {})}
        self.arm.start()
        proto = ArmProtocol(self.arm)
        specs = [
            ("arm_dashboard", serve_arm(proto, host, self.ports["arm_dashboard"])),
            ("arm_motion", serve_arm(proto, host, self.ports["arm_motion"])),
            ("arm_feedback", serve_feedback(self, host, self.ports["arm_feedback"])),
            (
                "balance",
                serve_instrument(self.balance.handle, host, self.ports["balance"]),
            ),
            (
                "scanner",
                serve_instrument(self.scanner.handle, host, self.ports["scanner"]),
            ),
            (
                "heater",
                serve_instrument(self.heater.handle, host, self.ports["heater"]),
            ),
            ("admin", serve_admin(self, host, self.ports["admin"])),
        ]
        for name, coro in specs:
            server = await coro
            self._servers.append(server)
            self.ports[name] = server.sockets[0].getsockname()[1]
        return self.ports

    async def stop(self) -> None:
        """Stop listening and stop the arm. Clients still connected are not waited for long: a client that never
        disconnects (a test that failed half way) must not keep the simulator from stopping."""
        for s in self._servers:
            s.close()
        for s in self._servers:
            try:
                await asyncio.wait_for(s.wait_closed(), 1.0)
            except asyncio.TimeoutError:
                pass
        await self.arm.stop()

    # ------------------------------------------------------------- inspection
    def arm_feedback(self) -> dict:
        j = ik(self.layout, self.arm.pose[0], self.arm.pose[1]) or (0.0, 0.0)
        return {
            "t": round(self.clock.now(), 3),
            "mode": self.arm.mode,
            "error_id": self.arm.error_id,
            "error": self.arm.error_msg,
            "pose": [round(v, 3) for v in self.arm.pose],
            "joints": [
                round(j[0], 3),
                round(j[1], 3),
                round(self.arm.pose[2], 3),
                round(self.arm.pose[3], 3),
            ],
            "gripper_closed": self.arm.gripper_closed,
            "holding": self.world.held is not None,
            "queue": self.arm.queue_len,
        }

    def heater_state(self) -> dict:
        h = self.heater
        state = h.state
        return {"celsius": round(h.celsius, 2), "target": h.target, "state": state}

    def state(self) -> dict:
        return {
            "arm": self.arm_feedback(),
            "world": self.world.snapshot(),
            "balance": {"tare_g": self.balance.tare_g},
            "heater": self.heater_state(),
            "scanner": {"busy": self.scanner.busy},
            "faults": self.faults.pending(),
        }

    def reset(self) -> None:
        """Back to how the simulator starts with demo racks, without restarting it: connections stay open.
        The demo deck (DEMO_DECK: a rack of every format); nothing in the gripper or an instrument;
        heater off at ambient; arm at home, disabled, no error; no injected faults; balance untared."""
        self.arm.reset()
        self.world.clear()
        load_demo_racks(self.world)
        self.heater.reset()
        self.balance.tare_g = 0.0
        self.faults.clear()
        self.world.log("reset")

    # ------------------------------------------------------------------ admin
    def admin(self, req: dict) -> dict:
        """Simulator-only back door: what an operator does by hand (load racks), fault injection, and
        ground truth for tests. It never tells a client where things are: that is the controller's deck."""
        cmd = req.get("cmd")
        if cmd == "state":
            return {"ok": True, "state": self.state()}
        if cmd == "load_rack":
            try:
                self.world.load_rack(
                    int(req["slot"]),
                    str(req["barcode"]),
                    fill=req.get("fill", 1.0),
                    content_g=req.get("content_g"),
                    cap=str(req.get("cap", "blue")),
                    rack_type=str(req.get("rack_type", DEFAULT_FORMAT)),
                    count=req.get("count"),
                )
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}
            return {"ok": True}
        if cmd == "rack_types":
            return {
                "ok": True,
                "rack_types": {n: asdict(f) for n, f in RACK_FORMATS.items()},
            }
        if cmd == "remove_rack":
            self.world.remove_rack(int(req["slot"]))
            return {"ok": True}
        if cmd == "inject":
            self.faults.inject(req["fault"], req.get("count", 1))
            return {"ok": True, "pending": self.faults.pending()}
        if cmd == "reset":
            self.reset()
            return {"ok": True}
        if cmd == "clear_faults":
            self.faults.clear()
            return {"ok": True}
        if cmd == "faults":
            return {"ok": True, "faults": KNOWN_FAULTS}
        if cmd == "rack_map":
            from .world import well_name

            rack = self.world.racks[int(req["slot"])]
            return {
                "ok": True,
                "present": rack.present,
                "barcode": rack.barcode,
                "rack_type": rack.format.name if rack.present else None,
                "occupied": sorted(well_name(r, c) for (r, c) in rack.wells),
            }
        if cmd == "vial":
            from .world import well_name

            wanted = str(req["well"]).upper()
            rack = self.world.racks[int(req["slot"])]
            for (r, c), v in rack.wells.items():
                if well_name(r, c) == wanted:
                    return {
                        "ok": True,
                        "vial": {
                            "barcode": v.barcode,
                            "gross_g": v.gross_g,
                            "peak_c": v.peak_c,
                        },
                    }
            return {"ok": False, "error": "no vial in that well"}
        if cmd == "events":
            return {"ok": True, "events": self.world.events[int(req.get("since", 0)) :]}
        return {"ok": False, "error": f"unknown admin command {cmd!r}"}


async def run_forever(sim: Simulator, host: str, ports: dict | None = None) -> None:
    ports = await sim.start(host, ports)
    print(
        "simulator listening:",
        ", ".join(f"{k}={v}" for k, v in ports.items()),
        flush=True,
    )
    await asyncio.Event().wait()
