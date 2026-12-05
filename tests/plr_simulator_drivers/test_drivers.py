"""The simulator's drivers on their own: PyLabRobot-style plain classes driving the simulator, no controller."""

import asyncio
import json

import pytest

pytest.importorskip("pylabrobot")

from pylabrobot.io.capture import start_capture, stop_capture  # noqa: E402
from pylabrobot.io.socket import Socket  # noqa: E402

from plr_simulator_drivers import (  # noqa: E402
    ArmError,
    ConnectionLost,
    NoReply,
    SimAdmin,
    SimulatorDeviceError,
    WorkcellArm,
    WorkcellBalance,
    WorkcellCodeReader,
    WorkcellHeater,
)
from simulator.world import vial_code  # noqa: E402
from simulator import Simulator, Timing  # noqa: E402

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


def with_sim(fn):
    """Run `fn(sim, ports)` against a fresh simulator on free ports, with a rack in bay 1 holding one vial (A1)."""

    async def main():
        sim = Simulator(timing=Timing(time_scale=5000.0))
        ports = await sim.start(ports=FREE)
        sim.admin({"cmd": "load_rack", "slot": 1, "barcode": "RACK001", "fill": ["A1"]})
        try:
            return await fn(sim, ports)
        finally:
            await sim.stop()

    return asyncio.run(main())


def put_vial_in(sim, station: str):
    """Stand the bay 1 A1 vial in a station well, as the arm would have."""
    world = sim.world
    vial = world.racks[1].wells.pop((0, 0))
    if station == "balance":
        world.pan, world.pan_since = vial, world.clock.now()
    else:
        world.in_well[station] = vial
    return vial


def test_the_package_never_imports_the_controller():
    import subprocess
    import sys

    code = "import sys, plr_simulator_drivers; print(any(m.startswith('controller') for m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.stdout.strip() == "False", out.stderr


def test_each_driver_is_a_plain_class_on_pylabrobot_io(caplog):
    async def go(sim, ports):
        balance = WorkcellBalance("127.0.0.1", ports["balance"])
        arm = WorkcellArm("127.0.0.1", ports["arm_dashboard"], ports["arm_motion"])
        assert isinstance(balance.line.io, Socket) and isinstance(arm.motion.io, Socket)
        for device in (balance, arm):
            await device.setup()
        assert balance.line.is_open and arm.dashboard.is_open
        await arm.enable()
        assert len(await arm.pose()) == 4
        for device in (balance, arm):
            await device.stop()
        assert not balance.line.is_open
        assert "connection lost" not in caplog.text  # a stop is not a lost connection
        with pytest.raises(SimulatorDeviceError, match="not connected"):
            await balance.read_weight()
        # the transport errors are Python's own, as PyLabRobot's transports raise them
        assert issubclass(NoReply, TimeoutError) and issubclass(
            ConnectionLost, ConnectionError
        )

    with_sim(go)


def test_the_balance_reads_grams_stable_or_at_once():
    async def go(sim, ports):
        vial = put_vial_in(sim, "balance")
        balance = WorkcellBalance("127.0.0.1", ports["balance"])
        await balance.setup()
        assert abs(await balance.read_weight() - vial.gross_g) < 2e-4  # "stable"
        assert abs(await balance.read_weight(timeout=0) - vial.gross_g) < 2e-4  # SI
        await balance.tare()
        assert abs(await balance.read_weight()) < 2e-4
        with pytest.raises(ValueError, match="timeout must be"):
            await balance.read_weight(timeout=5)
        sim.admin({"cmd": "inject", "fault": "balance_unstable", "count": 1})
        with pytest.raises(SimulatorDeviceError) as error:
            await balance.read_weight()
        assert error.value.code == "TIMEOUT"
        await balance.stop()

    with_sim(go)


def test_the_heater_completes_on_reaching_and_keeps_heating_after_stop():
    async def go(sim, ports):
        put_vial_in(sim, "heater")
        heater = WorkcellHeater("127.0.0.1", ports["heater"])
        await heater.setup()
        assert abs(await heater.set_temperature(45) - 45) <= 0.5  # on completion
        assert abs(await heater.request_current_temperature() - 45) <= 0.5
        assert (await heater.request_temperature_state())[1:] == (45.0, "STABLE")
        assert heater.supports_active_cooling
        assert abs(await heater.set_temperature(35) - 35) <= 0.5  # down as well
        with pytest.raises(SimulatorDeviceError) as error:
            await heater.set_temperature(150)
        assert error.value.code == "RANGE"

        await heater.stop()  # disconnects only
        assert sim.heater.target == 35
        await heater.setup()
        await heater.stop_temperature_control()
        assert (await heater.request_temperature_state())[2] == "OFF"
        await heater.stop()

    with_sim(go)


def test_a_no_read_is_none_as_in_pylabrobots_scanner_drivers():
    async def go(sim, ports):
        put_vial_in(sim, "scanner")
        reader = WorkcellCodeReader("127.0.0.1", ports["scanner"])
        await reader.setup()
        barcode = await reader.scan_barcode()
        expected = vial_code(
            sim.world.seed, "RACK001", "A1"
        )  # 10 random digits and a check digit
        assert (barcode.data, barcode.symbology, barcode.position_on_resource) == (
            expected,
            "Code 128 (Subset B and C)",
            "front",
        )
        sim.admin({"cmd": "inject", "fault": "scanner_noread", "count": 1})
        assert await reader.scan_barcode() is None
        await reader.stop()

    with_sim(go)


def test_an_arm_that_stops_in_an_error_raises_arm_error():
    async def go(sim, ports):
        arm = WorkcellArm("127.0.0.1", ports["arm_dashboard"], ports["arm_motion"])
        await arm.setup()
        await arm.enable()
        x, y, _z, _r = await arm.pose()
        sim.admin({"cmd": "inject", "fault": "arm_collision", "count": 1})
        await arm.move(x + 10, y, 0)
        with pytest.raises(ArmError):
            await arm.sync()
        await arm.stop()

    with_sim(go)


def test_the_admin_channel_maps_racks():
    async def go(sim, ports):
        admin = SimAdmin("127.0.0.1", ports["admin"])
        await admin.setup()
        r = await admin.call(cmd="rack_map", slot=1)
        assert (r["barcode"], r["occupied"]) == ("RACK001", ["A1"])
        await admin.stop()

    with_sim(go)


def test_pylabrobot_io_capture_records_what_a_driver_sends(tmp_path):
    """The transport is PyLabRobot's, so its I/O capture sees every byte a driver sends and receives."""
    capture = tmp_path / "balance.json"

    async def go(sim, ports):
        put_vial_in(sim, "balance")
        balance = WorkcellBalance("127.0.0.1", ports["balance"])
        await balance.setup()
        start_capture(capture)
        try:
            await balance.read_weight(timeout=0)
        finally:
            stop_capture()
            await balance.stop()

    with_sim(go)
    commands = json.loads(capture.read_text())["commands"]
    assert {c["module"] for c in commands} == {"socket"}
    assert len({c["device_id"] for c in commands}) == 1  # the balance's host:port only
    sent = [bytes.fromhex(c["data"]) for c in commands if c["action"] == "write"]
    got = [bytes.fromhex(c["data"]) for c in commands if c["action"] == "readline"]
    assert len(sent) == 1 and sent[0].endswith(b",SI\n")  # <id>,SI
    assert any(line.endswith(b",ACK\n") for line in got)
    assert any(b",S," in line or b",D," in line for line in got)
