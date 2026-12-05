"""The simulator on its own: device protocols and physics, driven with raw wire lines.

Positions come from the simulator's own world model (ground truth); a client would take them from the
controller's deck instead (see tests/controller/test_deck.py)."""

import asyncio
import json
import math
import re

from simulator.world import vial_code  # noqa: E402
from simulator import Simulator, Timing
from simulator.kinematics import fk, ik
from simulator.config import Layout

FREE = {
    k: 0
    for k in (
        "arm_dashboard",
        "arm_motion",
        "arm_feedback",
        "balance",
        "scanner",
        "heater",
        "admin",
    )
}


class Line:
    def __init__(self, reader, writer):
        self.r, self.w = reader, writer

    async def ask(self, text: str) -> str:
        self.w.write((text + "\n").encode())
        await self.w.drain()
        return (await self.r.readline()).decode().strip()


class Instrument(Line):
    """An instrument port: `<id>,<command>` is acknowledged at once and completed later. `ask` checks the ACK
    and returns the completion without its id; one request at a time (see the concurrency test for more)."""

    n = 0

    async def ask(self, text: str) -> str:
        Instrument.n += 1
        rid = str(Instrument.n)
        assert await super().ask(f"{rid},{text}") == f"{rid},ACK"
        got, _, reply = (await self.r.readline()).decode().strip().partition(",")
        assert got == rid
        return reply


class Raw:
    """One raw line connection per device port: just enough to poke the simulator in tests."""

    async def connect(self, ports: dict) -> "Raw":
        self._writers = []
        for name in (
            "arm_dashboard",
            "arm_motion",
            "balance",
            "scanner",
            "heater",
            "admin",
        ):
            r, w = await asyncio.open_connection("127.0.0.1", ports[name])
            self._writers.append(w)
            kind = Instrument if name in ("balance", "scanner", "heater") else Line
            setattr(self, name.removeprefix("arm_"), kind(r, w))
        self.dash = self.dashboard
        return self

    async def close(self) -> None:
        for w in self._writers:
            w.close()
            await w.wait_closed()

    async def arm(self, cmd: str) -> tuple:
        port = (
            self.motion
            if cmd.split("(")[0] in ("MovL", "MovJ", "ToolDO", "Sync")
            else self.dash
        )
        m = re.match(r"(-?\d+),\{(.*?)\},", await port.ask(cmd))
        return int(m.group(1)), m.group(2)

    async def arm_ok(self, cmd: str) -> str:
        code, vals = await self.arm(cmd)
        assert code == 0, (cmd, code)
        return vals

    async def goto(self, x: float, y: float, z: float) -> None:
        await self.arm_ok(f"MovL({x:.3f},{y:.3f},{z:.3f},0)")

    async def sync(self) -> None:
        await self.arm_ok("Sync()")

    async def adm(self, **req) -> dict:
        return json.loads(await self.admin.ask(json.dumps(req)))


def well(sim, slot, row=0, col=0):
    return sim.world.well_xy(sim.world.racks[slot], row, col)


def run(coro_fn):
    async def main():
        sim = Simulator(timing=Timing(time_scale=2000.0))
        ports = await sim.start(ports=FREE)
        orch = await Raw().connect(ports)
        try:
            await orch.arm_ok("EnableRobot()")
            return await coro_fn(sim, orch)
        finally:
            await orch.close()
            await sim.stop()

    return asyncio.run(main())


def test_layout_is_reachable():
    lay, sim = Layout(), Simulator()
    for name in lay.stations:
        assert ik(lay, *lay.station_xy(name)) is not None, name
    assert ik(lay, *lay.home[:2]) is not None
    for slot, rack in sim.world.racks.items():
        for row in (0, 7):
            for col in (0, 11):
                assert ik(lay, *sim.world.well_xy(rack, row, col)) is not None, (
                    slot,
                    row,
                    col,
                )


def test_ik_fk_roundtrip():
    lay = Layout()
    for x, y in [(0, 215), (-138, 165), (100, 300), (-250, 200)]:
        j = ik(lay, x, y)
        assert j is not None
        fx, fy = fk(lay, *j)
        assert math.hypot(fx - x, fy - y) < 1e-6


def test_motion_refused_when_disabled():
    async def job(sim, orch):
        await orch.arm_ok("DisableRobot()")
        code, _ = await orch.arm("MovL(0,215,100,0)")
        assert code == -1

    run(job)


def test_unreachable_and_unknown_command():
    async def job(sim, orch):
        assert (await orch.arm("MovL(0,700,100,0)"))[0] == -2
        raw = await orch.motion.ask("Mov(1,2,3,4)")
        assert raw.startswith("-10000,")

    run(job)


def test_low_lateral_move_collides_and_needs_clear_error():
    async def job(sim, orch):
        await orch.goto(0, 215, 100)
        await orch.goto(0, 215, 30)  # vertical descent is fine
        await orch.sync()
        code, _ = await orch.arm("MovL(100,250,30,0)")
        assert code == 0  # accepted, fails while executing
        await asyncio.sleep(0.3)
        assert (await orch.arm("RobotMode()"))[1] == "11"
        assert (await orch.arm("MovL(0,215,100,0)"))[0] == -1
        await orch.arm_ok("ClearError()")
        assert (await orch.arm("RobotMode()"))[1] == "5"
        assert (await orch.arm("MovL(0,215,100,0)"))[0] == 0

    run(job)


def test_scanner_noread_fault_is_one_shot():
    async def job(sim, orch):
        await orch.adm(cmd="load_rack", slot=1, barcode="R1", fill=["A1"])
        scn, src = sim.layout.station_xy("scanner"), well(sim, 1)
        await orch.goto(*src, 100)
        await orch.goto(*src, 20)
        await orch.arm_ok("ToolDO(1,1)")
        await orch.goto(*src, 100)
        await orch.goto(*scn, 100)
        await orch.goto(*scn, 10)
        await orch.sync()
        await orch.adm(cmd="inject", fault="scanner_noread")
        assert await orch.scanner.ask("TRIG") == "NOREAD"
        assert await orch.scanner.ask("TRIG") == "OK," + vial_code(
            sim.world.seed, "R1", "A1"
        )

    run(job)


def test_scan_without_vial_and_gripper_slip():
    async def job(sim, orch):
        assert await orch.scanner.ask("TRIG") == "ERR,NO_VIAL"
        assert (await orch.heater.ask("SET,60")) == "ERR,NO_VIAL"
        await orch.adm(cmd="load_rack", slot=1, barcode="R1", fill=["A1"])
        src = well(sim, 1)
        await orch.adm(cmd="inject", fault="gripper_slip")
        await orch.goto(*src, 100)
        await orch.goto(*src, 20)
        await orch.arm_ok("ToolDO(1,1)")
        await orch.sync()
        await asyncio.sleep(0.05)
        assert await orch.arm_ok("ToolDI(1)") == "0"
        events = (await orch.adm(cmd="events"))["events"]
        assert any(e["event"] == "vial_dropped" for e in events)

    run(job)


# ------------------------------------------------------------------ heater
async def dock_in_heater(sim, orch):
    await orch.adm(cmd="load_rack", slot=1, barcode="R1", fill=["A1"])
    src, (hx, hy) = well(sim, 1), sim.layout.station_xy("heater")
    await orch.goto(*src, 100)
    await orch.goto(*src, 20)
    await orch.arm_ok("ToolDO(1,1)")
    await orch.goto(*src, 100)
    await orch.goto(hx, hy, 100)
    await orch.goto(hx, hy, 10)
    await orch.sync()


async def temp(orch) -> tuple:
    _t, current, target, state = (await orch.heater.ask("TEMP")).split(",")
    return float(current), float(target), state


async def heat_until(sim, orch, seconds, step=0.5) -> list:
    """Poll TEMP every `step` simulated seconds; return (sim time, current, target, state) readings."""
    readings, end = [], sim.clock.now() + seconds
    while sim.clock.now() < end:
        await sim.clock.sleep(step)
        readings.append((sim.clock.now(), *await temp(orch)))
    return readings


def test_heater_refuses_without_vial_and_out_of_range():
    async def job(sim, orch):
        assert await orch.heater.ask("SET,60") == "ERR,NO_VIAL"
        assert await orch.heater.ask("HEAT,60") == "ERR,NO_VIAL"
        assert await orch.heater.ask("TEMP") == "T,22.0,22.0,OFF"
        await dock_in_heater(sim, orch)
        assert await orch.heater.ask("SET,24") == "ERR,RANGE"
        assert await orch.heater.ask("SET,101") == "ERR,RANGE"
        assert await orch.heater.ask("SET,hot") == "ERR,BAD_VALUE"
        assert await orch.heater.ask("STATUS") == "OK,OFF,VIAL"

    run(job)


def test_heater_ramps_then_becomes_stable_then_cools():
    async def job(sim, orch):
        await dock_in_heater(sim, orch)
        s0 = sim.clock.now()
        assert await orch.heater.ask("SET,60") == "OK,60.0"
        s1 = sim.clock.now()
        await sim.clock.sleep(4)
        t0 = sim.clock.now()
        current, target, state = await temp(orch)
        t1 = sim.clock.now()
        # Far from the target the well heats at the ramp limit, 2 C per simulated second.
        assert 22 + 2 * (t0 - s1) - 0.2 <= current <= 22 + 2 * (t1 - s0) + 0.2
        assert target == 60.0 and state == "HEATING"
        readings = await heat_until(sim, orch, 60)
        t_stable = next(t for t, _c, _t, st in readings if st == "STABLE")
        assert all(
            abs(c - 60) <= 0.5
            for t, c, _t, _s in readings
            if t_stable - 3 <= t < t_stable
        )
        assert not any(
            st == "STABLE" for t, _c, _t, st in readings if t < t_stable - 0.01
        )
        assert max(c for _t, c, _tt, _s in readings) <= 60.05  # no overshoot
        assert (
            sim.state()["heater"]["state"] == "STABLE"
            and sim.state()["heater"]["target"] == 60.0
        )
        assert sim.world.held.peak_c >= 59.5
        assert await orch.heater.ask("OFF") == "OK,OFF"
        await sim.clock.sleep(10)
        current, target, state = await temp(orch)
        assert 22 < current < 50 and target == 22.0 and state == "OFF"

    run(job)


def test_heater_timeout_fault_plateaus_short_of_target():
    async def job(sim, orch):
        await dock_in_heater(sim, orch)
        await orch.adm(cmd="inject", fault="heater_timeout")
        await orch.heater.ask("SET,60")
        readings = await heat_until(sim, orch, 120, step=2)
        assert all(state == "HEATING" for _t, _c, _tt, state in readings)
        assert abs(readings[-1][1] - 55.0) < 0.3
        await orch.heater.ask("SET,60")  # one-shot: the next SET heats normally
        assert (await heat_until(sim, orch, 60, step=2))[-1][3] == "STABLE"

    run(job)


def test_heater_overshoot_fault_peaks_then_settles():
    async def job(sim, orch):
        await dock_in_heater(sim, orch)
        await orch.adm(cmd="inject", fault="heater_overshoot")
        await orch.heater.ask("SET,60")
        readings = await heat_until(sim, orch, 150)
        peak = max(c for _t, c, _tt, _s in readings)
        assert 66.5 <= peak <= 68.5  # about 8 C over, give or take the polling step
        assert readings[-1][3] == "STABLE" and abs(readings[-1][1] - 60) <= 0.5

    run(job)


def test_heat_replies_only_once_the_well_is_stable_at_the_target():
    async def job(sim, orch):
        await dock_in_heater(sim, orch)
        assert await orch.heater.ask("HEAT,101") == "ERR,RANGE"
        t0 = sim.clock.now()
        reply = await orch.heater.ask("HEAT,60")  # the reply is the completion
        assert reply.startswith("OK,REACHED,")
        assert abs(float(reply.split(",")[2]) - 60) <= 0.5
        assert sim.clock.now() - t0 >= (60 - 22) / 2  # at most 2 C per simulated second
        assert (await temp(orch))[2] == "STABLE"

    run(job)


def test_an_instrument_acknowledges_at_once_and_completes_each_request_by_id():
    async def job(sim, orch):
        await dock_in_heater(sim, orch)
        h = orch.heater
        h.w.write(b"41,HEAT,60\n42,TEMP\n")  # two requests in flight on one connection
        await h.w.drain()
        lines = [(await h.r.readline()).decode().strip() for _ in range(4)]
        assert lines[:2] == ["41,ACK", "42,ACK"]  # both accepted at once
        assert lines[2].startswith(
            "42,T,"
        )  # the reading completes while the heat goes on
        assert lines[3].startswith("41,OK,REACHED,")
        assert await Line(h.r, h.w).ask("TEMP") == "ERR,NO_ID"

    run(job)


def test_heat_times_out_on_a_heater_timeout_fault_and_stops_on_off():
    async def job(sim, orch):
        await dock_in_heater(sim, orch)
        await orch.adm(cmd="inject", fault="heater_timeout")
        t0 = sim.clock.now()
        assert await orch.heater.ask("HEAT,60") == "ERR,TIMEOUT"
        assert sim.clock.now() - t0 >= sim.heater_spec.reach_timeout_s
        # an OFF from another connection ends a HEAT that is still waiting
        r, w = await asyncio.open_connection("127.0.0.1", sim.ports["heater"])
        pending = asyncio.ensure_future(orch.heater.ask("HEAT,90"))
        await sim.clock.sleep(5)
        assert await Instrument(r, w).ask("OFF") == "OK,OFF"
        assert await pending == "ERR,ABORTED"
        w.close()

    run(job)


def _rack_corners(lay, cx, cy, phi):
    p = math.radians(phi)
    e_l, e_s = (math.sin(p), math.cos(p)), (math.cos(p), -math.sin(p))
    return [
        (
            cx + a * lay.rack_len / 2 * e_l[0] + b * lay.rack_wid / 2 * e_s[0],
            cy + a * lay.rack_len / 2 * e_l[1] + b * lay.rack_wid / 2 * e_s[1],
        )
        for a in (-1, 1)
        for b in (-1, 1)
    ]


def _on_deck(lay, x, y, margin=0.0):
    half = lay.deck_size / 2
    return (
        abs(x) <= half - margin
        and lay.deck_back_y + margin <= y <= lay.deck_back_y + lay.deck_size - margin
    )


def test_bays_and_wells_fit_the_deck_without_overlap():
    lay = Layout()
    boxes = {}
    for slot, (cx, cy, phi) in lay.rack_bays.items():
        corners = _rack_corners(lay, cx, cy, phi)
        assert all(_on_deck(lay, x, y, margin=5) for x, y in corners), slot
        xs, ys = [c[0] for c in corners], [c[1] for c in corners]
        boxes[slot] = (min(xs), max(xs), min(ys), max(ys))
    for a in boxes:
        for b in boxes:
            if a < b:
                (ax0, ax1, ay0, ay1), (bx0, bx1, by0, by1) = boxes[a], boxes[b]
                assert ax1 <= bx0 or bx1 <= ax0 or ay1 <= by0 or by1 <= ay0, (a, b)
    r = lay.station_well_d / 2
    for name, (sx, sy) in lay.stations.items():
        assert _on_deck(lay, sx, sy, margin=r + 5), name
        for slot, (x0, x1, y0, y1) in boxes.items():
            nx, ny = min(max(sx, x0), x1), min(max(sy, y0), y1)
            assert math.hypot(sx - nx, sy - ny) >= r, (name, slot)


def test_reset_brings_back_the_demo_deck_without_dropping_connections():
    """The admin reset a demo uses between runs: same ports, same connections, a fresh cell."""

    async def job(sim, orch):
        from simulator.world import Vial

        await orch.goto(0, 215, 100)
        await orch.goto(0, 215, 30)
        await orch.sync()
        await orch.arm("MovL(100,250,30,0)")  # collides: arm in error
        await asyncio.sleep(0.3)
        assert (await orch.arm("RobotMode()"))[1] == "11"
        sim.world.held = Vial("x", "x", 1.8)  # a vial in the gripper ...
        sim.world.in_well["heater"] = Vial("y", "y", 1.8)  # ... and one in the heater
        await orch.adm(cmd="load_rack", slot=5, barcode="EXTRA", fill=1.0)
        assert (await orch.heater.ask("SET,80")).startswith("OK")
        await orch.adm(cmd="inject", fault="scanner_noread", count=3)

        assert (await orch.adm(cmd="reset"))["ok"]

        state = (await orch.adm(cmd="state"))["state"]
        assert (
            state["arm"]["mode"] == 4 and state["arm"]["error_id"] == 0
        )  # home, disabled, no error
        assert (
            state["arm"]["pose"][:3] == list(sim.layout.home)[:3]
            and not state["arm"]["holding"]
        )
        assert state["heater"] == {
            "celsius": sim.heater_spec.ambient_c,
            "target": None,
            "state": "OFF",
        }
        assert state["faults"] == {} or not any(state["faults"].values())
        assert sim.world.in_well == {"scanner": None, "heater": None}
        assert len((await orch.adm(cmd="rack_map", slot=3))["occupied"]) == 96
        assert (await orch.adm(cmd="rack_map", slot=8)) == {
            "ok": True,
            "present": True,
            "barcode": "RACK008",
            "rack_type": "sbs96",
            "occupied": [],
        }
        bay5 = await orch.adm(
            cmd="rack_map", slot=5
        )  # a rack of every format: 54 positions here
        assert bay5["rack_type"] == "sbs54" and len(bay5["occupied"]) == 30
        assert {s: r.format.name for s, r in sim.world.racks.items() if r.present} == {
            1: "sbs6",
            2: "sbs96",
            3: "sbs96",
            4: "sbs24",
            5: "sbs54",
            6: "sbs12",
            7: "sbs48",
            8: "sbs96",
        }
        assert (
            len((await orch.adm(cmd="rack_map", slot=2))["occupied"]) == 96
        )  # the red-capped rack
        assert {v.cap for v in sim.world.racks[2].wells.values()} == {"red"}
        assert {v.cap for v in sim.world.racks[3].wells.values()} == {"blue"}
        weights = [
            (await orch.adm(cmd="vial", slot=3, well=w))["vial"]["gross_g"]
            for w in ("A1", "H12")
        ]
        await orch.adm(cmd="reset")  # the same vials every time
        assert weights == [
            (await orch.adm(cmd="vial", slot=3, well=w))["vial"]["gross_g"]
            for w in ("A1", "H12")
        ]
        await orch.arm_ok("EnableRobot()")  # the same connection still works
        assert (await orch.arm("MovL(0,215,100,0)"))[0] == 0

    run(job)
