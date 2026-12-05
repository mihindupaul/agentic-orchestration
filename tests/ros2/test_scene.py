"""The RViz scene must agree with the simulator: arm tip at the commanded pose, vials in their wells."""

import asyncio
import math
import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(
    0, os.path.join(os.path.dirname(__file__), "..", "..", "ros2", "workcell_sim_ros")
)

from simulator import Simulator, Timing  # noqa: E402
from simulator.config import Layout  # noqa: E402
from simulator.kinematics import ik  # noqa: E402
from workcell_sim_ros import scene  # noqa: E402


def _rotz(v, a):
    c, s = math.cos(a), math.sin(a)
    return (c * v[0] - s * v[1], s * v[0] + c * v[1], v[2])


def tool_position(urdf: str, values: dict) -> tuple:
    """Forward kinematics through the URDF chain world -> tool (z-axis revolute/prismatic joints only)."""
    joints = {j.find("child").get("link"): j for j in ET.fromstring(urdf).iter("joint")}
    chain, link = [], "tool"
    while link in joints:
        chain.append(joints[link])
        link = joints[link].find("parent").get("link")
    pos, yaw = (0.0, 0.0, 0.0), 0.0
    for j in reversed(chain):
        origin = tuple(float(v) for v in j.find("origin").get("xyz").split())
        o = _rotz(origin, yaw)
        pos = (pos[0] + o[0], pos[1] + o[1], pos[2] + o[2])
        if j.get("type") == "fixed":
            continue
        axis = tuple(float(v) for v in j.find("axis").get("xyz").split())
        q = values[j.get("name")]
        if j.get("type") == "revolute":
            yaw += q * axis[2]
        else:
            pos = (pos[0], pos[1], pos[2] + q * axis[2])
    return pos


def test_urdf_tip_matches_simulator_pose():
    sim = Simulator()
    for x, y, z in [
        (0, 215, 100),
        (-281.7, 17.7, 20),
        (138.2, 164.7, 10),
        (250, 250, 150),
    ]:
        j1, j2 = ik(sim.layout, x, y)
        snap = {"joints": [j1, j2, z, 0.0], "gripper_closed": False, "held": None}
        values = dict(zip(scene.JOINTS, scene.joint_positions(snap)))
        tx, ty, tz = tool_position(scene.urdf(sim.layout), values)
        assert math.isclose(tx * 1000, x, abs_tol=0.05)
        assert math.isclose(ty * 1000, y, abs_tol=0.05)
        assert math.isclose(tz * 1000, z, abs_tol=0.05)


def test_urdf_joint_names_match_published_joints():
    root = ET.fromstring(scene.urdf())
    movable = {
        j.get("name")
        for j in root.iter("joint")
        if j.get("type") != "fixed" and j.find("mimic") is None
    }
    assert movable == set(scene.JOINTS)


def _snapshot(setup=None) -> dict:
    sim = Simulator(timing=Timing(time_scale=5000.0))
    sim.world.load_rack(1, "RACK001", fill=["A1", "B2", "H12"])
    if setup:
        setup(sim)
    return sim, scene.snapshot(sim)


def test_vials_are_drawn_in_their_wells():
    sim, snap = _snapshot()
    bodies = {m["id"]: m for m in scene.dynamic_markers(snap) if m["ns"] == "vial_body"}
    assert len(bodies) == 3
    rack = sim.world.racks[1]
    for row, col in rack.wells:
        x, y = sim.world.well_xy(rack, row, col)
        m = bodies[1000 + row * 12 + col]
        assert math.isclose(m["xyz"][0] * 1000, x, abs_tol=0.01)
        assert math.isclose(m["xyz"][1] * 1000, y, abs_tol=0.01)


def test_held_vial_follows_the_tool_and_heated_vials_are_tinted():
    def pick_heated(sim):
        vial = sim.world.racks[1].wells.pop((0, 0))
        vial.peak_c = 60.0
        sim.world.held = vial

    _, snap = _snapshot(pick_heated)
    markers = scene.dynamic_markers(snap)
    held = [m for m in markers if m["ns"].startswith("held_")]
    assert {m["ns"] for m in held} == {
        "held_body",
        "held_cap",
        "held_label",
        "held_bars",
    }
    assert all(m["frame"] == "tool" for m in held)
    assert next(m for m in held if m["ns"] == "held_body")["rgba"] == scene.VIAL_HEATED
    assert sum(m["ns"] == "vial_body" for m in markers) == 2


def test_heater_label_follows_the_heater_state():
    _, snap = _snapshot()
    label = lambda: next(
        m for m in scene.dynamic_markers(snap) if m["ns"] == "heater_temp"
    )  # noqa: E731
    glow = lambda: [
        m for m in scene.dynamic_markers(snap) if m["ns"] == "activity" and m["id"] == 2
    ]  # noqa: E731
    assert label()["text"] == "Off, 22.0 C" and not glow()
    snap["heater"] = {"celsius": 41.26, "target": 60.0, "state": "HEATING"}
    assert (
        label()["text"] == "41.3 C, target 60 C" and label()["rgba"] == scene.HEATER_RIM
    )
    assert glow()[0]["rgba"] == scene.HEAT_GLOW
    snap["heater"] = {"celsius": 60.0, "target": 60.0, "state": "STABLE"}
    assert glow()[0]["rgba"] == scene.HEAT_STABLE and label()["rgba"] == scene.TEXT


def test_heater_well_is_orange_and_where_the_layout_says():
    rims = [m for m in scene.static_markers() if m["ns"] == "heater" and m["id"] == 0]
    hx, hy = Layout().station_xy("heater")
    assert rims and rims[0]["rgba"] == scene.HEATER_RIM
    assert math.isclose(rims[0]["xyz"][0] * 1000, hx) and math.isclose(
        rims[0]["xyz"][1] * 1000, hy
    )


def test_diff_sends_only_changes():
    _, snap = _snapshot()
    first = scene.dynamic_markers(snap)
    changed, deleted, shown = scene.diff({}, first)
    assert len(changed) == len(first) and not deleted
    snap["racks"][0]["vials"] = snap["racks"][0]["vials"][1:]
    changed, deleted, _ = scene.diff(shown, scene.dynamic_markers(snap))
    assert not changed and {ns for ns, _ in deleted} == {
        "vial_body",
        "vial_cap",
        "vial_label",
        "vial_bars",
    }


def test_a_full_resend_still_deletes_the_vials_that_are_gone():
    """Every few seconds all markers are resent; a vial removed in that same tick (a reset) must still go."""
    _, snap = _snapshot()
    _, _, shown = scene.diff({}, scene.dynamic_markers(snap))
    snap["racks"][0]["vials"] = []
    markers = scene.dynamic_markers(snap)
    changed, deleted, _ = scene.diff(shown, markers, full=True)
    assert len(changed) == len(markers) and {ns for ns, _ in deleted} == {
        "vial_body",
        "vial_cap",
        "vial_label",
        "vial_bars",
    }


def test_snapshot_runs_while_the_simulator_is_live():
    async def main():
        sim = Simulator(timing=Timing(time_scale=5000.0))
        ports = await sim.start(
            ports={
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
        )
        try:
            snap = scene.snapshot(sim)
            assert (
                snap["mode"] == 4
                and len(snap["racks"]) == Layout().n_racks
                and ports["admin"]
            )
        finally:
            await sim.stop()

    asyncio.run(main())


def test_a_vial_set_down_in_any_station_stays_visible_exactly_where_the_gripper_left_it():
    """Code reader, heater and balance: the vial is drawn at the station from the moment it is let go, at the
    height it was released at, so nothing disappears or jumps between the gripper and the station."""
    for station, ns in (
        ("scanner", "scanner_vial_body"),
        ("heater", "heater_vial_body"),
        ("balance", "pan_body"),
    ):

        def set_down(sim, station=station):
            vial = sim.world.racks[1].wells.pop((0, 0))
            # held as a grip at 20 mm takes it: the fingers 25 mm below its 45 mm top
            sim.world.held, sim.world.held_offset = vial, 25.0
            x, y = sim.layout.station_xy(station)
            assert sim.world.release((x, y, 20.0, 0.0)).startswith(
                "placed"
            )  # released at grip height

        sim, snap = _snapshot(set_down)
        body = [m for m in scene.dynamic_markers(snap) if m["ns"] == ns]
        assert len(body) == 1, f"no vial drawn in the {station}"
        x, y = sim.layout.station_xy(station)
        bottom = 20.0 - (scene.VIAL_H - 25.0)  # where the held vial's bottom was
        body_h = scene.VIAL_H - scene.CAP_H
        assert math.isclose(body[0]["xyz"][0] * 1000, x, abs_tol=0.01)
        assert math.isclose(body[0]["xyz"][1] * 1000, y, abs_tol=0.01)
        assert math.isclose(body[0]["xyz"][2] * 1000, bottom + body_h / 2, abs_tol=0.01)


def test_racks_are_labelled_with_their_type_not_their_barcode():
    sim, snap = _snapshot()
    labels = [m for m in scene.dynamic_markers(snap) if m["ns"] == "rack_labels"]
    assert labels and all(m["text"] == "SBS 96 (8x12)" for m in labels)
    assert snap["racks"][0]["barcode"] == "RACK001" or any(
        r["barcode"] == "RACK001" for r in snap["racks"]
    )


def test_station_labels():
    texts = {m["text"] for m in scene.static_markers() if m["ns"] == "station_labels"}
    assert texts == {"Barcode scanner", "Heater", "Balance"}


def test_every_label_is_plain_ascii_because_the_rviz_font_has_no_symbols():
    """RViz draws ° → · and similar characters as gaps, so every text marker must be plain ASCII."""

    def heating(sim):
        sim.heater.target = 60.0

    sim, snap = _snapshot(heating)
    texts = [
        m["text"]
        for m in scene.static_markers() + scene.dynamic_markers(snap)
        if m["type"] == "text"
    ]
    assert texts and all(t.isascii() for t in texts), [
        t for t in texts if not t.isascii()
    ]


def test_caps_are_drawn_in_the_vials_colour_wherever_the_vial_is():
    def setup(sim):
        sim.world.load_rack(2, "RACK002", fill=["A1"], cap="red")
        sim.world.held = sim.world.racks[1].wells.pop(
            (0, 0)
        )  # a blue one in the gripper

    sim, snap = _snapshot(setup)
    caps = {
        (m["ns"], m["id"]): m["rgba"]
        for m in scene.dynamic_markers(snap)
        if m["ns"].endswith("cap")
    }
    assert caps[("vial_cap", 2000)] == scene.CAP_COLORS["red"]
    assert caps[("held_cap", 0)] == scene.CAP
    assert (
        sum(rgba == scene.CAP for (ns, _), rgba in caps.items() if ns == "vial_cap")
        == 2
    )


def test_every_rack_format_is_drawn_with_its_own_grid_vials_and_label():
    """A 24-position rack of 8 mL vials beside the 96-position one: its label, its rack height, and each vial in
    its well, at its own size, inside the same SBS footprint."""

    def setup(sim):
        sim.world.load_rack(4, "RACK004", rack_type="sbs24", count=24)

    sim, snap = _snapshot(setup)
    markers = scene.dynamic_markers(snap)
    labels = {m["id"]: m["text"] for m in markers if m["ns"] == "rack_labels"}
    assert labels[1] == "SBS 96 (8x12)" and labels[4] == "SBS 24 (4x6)"
    rack4 = next(m for m in markers if m["ns"] == "racks" and m["id"] == 4)
    assert math.isclose(rack4["scale"][2] * 1000, 40.0)  # the 24-position rack's height
    rack = sim.world.racks[4]
    bodies = {
        m["id"]: m for m in markers if m["ns"] == "vial_body" and m["id"] // 1000 == 4
    }
    assert len(bodies) == 24
    for (row, col), vial in rack.wells.items():
        body = bodies[4 * 1000 + row * 6 + col]
        x, y = sim.world.well_xy(rack, row, col)
        assert math.isclose(body["xyz"][0] * 1000, x, abs_tol=0.01)
        assert math.isclose(body["xyz"][1] * 1000, y, abs_tol=0.01)
        assert math.isclose(body["scale"][0] * 1000, vial.kind.diameter, abs_tol=0.01)


def test_a_vial_label_faces_outward_so_rviz_lights_it():
    """Each triangle of a label and its bars turns counter-clockwise seen from outside the vial: its normal points
    away from the vial's axis, so RViz lights it from the front (inward, it shades dark and the bars vanish)."""
    for m in scene._code("v_", 0, 10.0, 20.0, 0.0, 45.0, "68458473060", 8.0):
        pts = [tuple(v * 1000 for v in p) for p in m["points"]]
        for i in range(0, len(pts), 3):
            a, b, c = pts[i : i + 3]
            u = [b[k] - a[k] for k in range(3)]
            v = [c[k] - a[k] for k in range(3)]
            normal = (
                u[1] * v[2] - u[2] * v[1],
                u[2] * v[0] - u[0] * v[2],
                u[0] * v[1] - u[1] * v[0],
            )
            out = (
                (a[0] + b[0] + c[0]) / 3 - 10.0,
                (a[1] + b[1] + c[1]) / 3 - 20.0,
            )  # from the axis
            assert normal[0] * out[0] + normal[1] * out[1] > 0, m["ns"]


def test_the_label_prints_the_code_in_pixels_beside_its_bars():
    """The digits are built from the label's own pixel font, on the cylinder: one patch per run of lit pixels in
    a row of each digit, beside the bars (two flat segments each)."""
    import re

    code = "68458473060"
    runs = sum(len(re.findall("#+", line)) for ch in code for line in scene.DIGITS[ch])
    plain = {m["ns"]: m for m in scene._code("v_", 0, 0.0, 0.0, 0.0, 115.0, code, 29.0)}
    patches = len(plain["v_bars"]["points"]) // 6
    size, bars = scene._bars(code)
    assert patches == runs + 2 * len(bars)


def test_a_slice_of_unchanged_markers_is_resent_each_tick():
    """A late RViz catches up from a slice of the unchanged markers sent each tick, never one huge message."""
    _, snap = _snapshot()
    markers = scene.dynamic_markers(snap)
    _, _, shown = scene.diff({}, markers)
    keys = sorted(shown)[:3]
    changed, deleted, _ = scene.diff(shown, markers, resend=keys)
    assert sorted((m["ns"], m["id"]) for m in changed) == keys and not deleted
