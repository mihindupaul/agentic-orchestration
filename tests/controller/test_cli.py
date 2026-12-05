"""The workcell CLI (python -m controller.cli) drives a live simulator through the same TCP ports a
viewer would use."""

import asyncio
import os
import threading

from simulator.world import vial_code  # noqa: E402
from simulator import Simulator, Timing
from simulator.simulator import load_demo_racks
from controller.operations import Workcell
from controller.cli import WorkcellShell

BASICS = os.path.join(
    os.path.dirname(__file__), "..", "..", "src", "controller", "cli_basics.txt"
)
PORT_NAMES = (
    "arm_dashboard",
    "arm_motion",
    "arm_feedback",
    "balance",
    "scanner",
    "heater",
    "admin",
)


def _start_sim():
    sim = Simulator(timing=Timing(time_scale=5000.0))
    load_demo_racks(sim.world)
    loop = asyncio.new_event_loop()
    ports = {}
    ready = threading.Event()

    async def boot():
        ports.update(await sim.start(ports={k: 0 for k in PORT_NAMES}))
        ready.set()

    threading.Thread(
        target=lambda: (loop.create_task(boot()), loop.run_forever()), daemon=True
    ).start()
    ready.wait(5)
    return sim, loop, ports


def _shell(ports, trace=lambda *a: None):
    """A CLI shell with its own event loop, connected like a viewer's would be."""
    loop = asyncio.new_event_loop()
    cell = loop.run_until_complete(Workcell.connect("127.0.0.1", ports, trace=trace))
    from simulator.simulator import DEMO_DECK

    for bay, kind, _, _ in DEMO_DECK:  # the person says what stands on the demo deck
        cell.set_rack(bay, kind)
    return WorkcellShell(cell, loop)


def _close(shell):
    shell.loop.run_until_complete(shell.cell.close())
    shell.loop.close()


def _stop_sim(sim, loop):
    async def shutdown():
        await sim.stop()
        tasks = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    asyncio.run_coroutine_threadsafe(shutdown(), loop).result(5)
    loop.call_soon_threadsafe(loop.stop)


def test_basics_script_runs_device_by_device():
    sim, loop, ports = _start_sim()
    wire, said = [], []
    shell = _shell(ports, trace=lambda *a: wire.append(a))
    try:
        shell.say = said.append
        shell.onecmd(f"run {BASICS}")
        replies = {text: reply for _dev, text, reply in wire}
        assert replies["TRIG"] == "ERR,NO_VIAL" and replies["SET,60"] == "ERR,NO_VIAL"
        assert "holding a vial" in said and said[-1] == "arm disabled"
        assert (0, 0) in sim.world.racks[
            3
        ].wells and sim.world.held is None  # vial went back to A1
    finally:
        _close(shell)
        _stop_sim(sim, loop)


def test_scan_one_vial_by_hand():
    sim, loop, ports = _start_sim()
    said = []
    shell = _shell(ports)
    try:
        shell.say = said.append
        for line in (
            "enable",
            "pick 3 A1",
            "move scanner",
            "place scanner",
            "scan",
            "pick scanner",
            "place 3 A1",
        ):
            shell.onecmd(line)
        assert (
            f"code: {vial_code(sim.world.seed, 'RACK003', 'A1')}" in said
            and sim.world.held is None
        )
    finally:
        _close(shell)
        _stop_sim(sim, loop)


def test_errors_are_reported_not_raised():
    sim, loop, ports = _start_sim()
    said = []
    shell = _shell(ports)
    try:
        shell.say = said.append
        shell.onecmd("enable")
        shell.onecmd("pick 9 A1")  # empty rack: reported, shell keeps going
        shell.onecmd("raw arm GetPose()")
        assert sim.world.held is None and said[-1] == "arm enabled"
    finally:
        _close(shell)
        _stop_sim(sim, loop)


def test_heat_temp_and_heater_off():
    sim, loop, ports = _start_sim()
    said = []
    shell = _shell(ports)
    try:
        shell.say = said.append
        for line in (
            "enable",
            "heat 60",
            "pick 3 A1",
            "place heater",
            "heat 120",
            "heat 60",
            "temp",
        ):
            shell.onecmd(line)
        assert said[-2].startswith("reached 60 C (now ")  # heat waits for the heater
        assert said[-1].endswith(", target 60 C, STABLE")
        shell.onecmd("heater off")
        shell.onecmd("temp")
        assert said[-2] == "heater off" and said[-1].endswith("off, OFF")
        shell.onecmd("heater on")  # usage error: reported, not raised
        assert said[-1].endswith("off, OFF")
        assert (
            sim.heater.target is None and sim.world.in_heater.peak_c >= 59.5
        )  # set down in the well
    finally:
        _close(shell)
        _stop_sim(sim, loop)


def test_load_a_rack_of_another_type_and_work_its_vials():
    """`load 5 sbs24 3` puts a 24-position rack with three vials in bay 5 and says so; the shell picks at the
    8 mL vial's own height."""
    sim, loop, ports = _start_sim()
    said = []
    shell = _shell(ports)
    try:
        shell.say = said.append
        shell.onecmd("enable")
        shell.onecmd("load 5 sbs24 3")
        assert said[-1] == "bay 5: sbs24"  # placed in the simulator, and said
        assert shell.cell.racks[5].name == "sbs24"
        shell.onecmd("pick 5 C1")
        assert sim.world.held is not None and sim.world.held.vid == "RACK005-C1"
        shell.onecmd("place 5 D6")
        assert (3, 5) in sim.world.racks[5].wells
        shell.onecmd("unload 5")
        assert shell.cell.racks[5] is None
    finally:
        _close(shell)
        _stop_sim(sim, loop)
