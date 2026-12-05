"""The controller's MCP endpoint, on the real stack: simulator, controller, and the FastAPI app served by uvicorn
on a free port. An MCP client (the official SDK's) lists and calls the tools as a planning agent would."""

import asyncio
import json

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("mcp")
import httpx  # noqa: E402
from mcp.client.client import Client  # noqa: E402

from controller.cell import DemoCell  # noqa: E402
from controller.mcp_server import server_for, url  # noqa: E402

from test_controller import with_ctl  # noqa: E402  (the same live stack as the controller tests)


async def serving(source, fn):
    """Serve `make_app(source)` on a free port while `fn(mcp_url, rest_url)` runs."""
    server, sock = server_for(source, port=0)
    task = asyncio.create_task(server.serve(sockets=[sock]))
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        return await fn(url(sock), url(sock).removesuffix("mcp/"))
    finally:
        server.should_exit = True
        await task


def text(result) -> str:
    return result.content[0].text


def test_the_cell_describes_itself_over_mcp():
    async def go(sim, ctl):
        async def check(mcp_url, rest):
            async with Client(mcp_url) as client:
                tools = {t.name for t in (await client.list_tools()).tools}
                assert tools == {
                    "describe_cell",
                    "rack_inventory",
                    "describe_configuration",
                }
                cell = json.loads(text(await client.call_tool("describe_cell", {})))
                assert cell["rack_bays"]["bays"] == list(range(1, 9))  # from the deck
                assert cell["rack_bays"]["racks"]["sbs96"]["rows"] == "ABCDEFGH"
                assert "25-100 C" in cell["instruments"]["heater"]["operations"]["heat"]
                rack = json.loads(
                    text(await client.call_tool("rack_inventory", {"bay": 1}))
                )
                assert rack["present"] and rack["occupied"] == ["A1", "A2", "B1"]
                assert rack["count"] == 3 and rack["vials_per_row"]["A"] == 2
                missing = await client.call_tool("rack_inventory", {"bay": 9})
                assert missing.is_error and "no bay 9" in text(missing)
            async with httpx.AsyncClient() as http:
                assert (await http.get(rest + "describe")).json() == cell
                model = (await http.get(rest + "capabilities")).json()
                assert model == ctl.capabilities()
                assert (await http.get(rest + "racks/1")).json() == rack
                assert (await http.get(rest + "racks/9")).status_code == 404
                config = (await http.get(rest + "configuration")).json()
            async with Client(mcp_url) as client:
                assert config == json.loads(
                    text(await client.call_tool("describe_configuration", {}))
                )
            check_configuration(config, live=True)

        await serving(ctl, check)
        assert ctl.describe() == (await ctl_describe(ctl))

    async def ctl_describe(ctl):  # the JSON API's `describe` answers the same
        from controller.api import handle

        return (await handle(ctl, {"cmd": "describe"}))["cell"]

    with_ctl(go)


def test_the_demo_cell_serves_the_demo_deck_without_hardware():
    async def check(mcp_url, rest):
        async with Client(mcp_url) as client:
            rack = json.loads(
                text(await client.call_tool("rack_inventory", {"bay": 3}))
            )
            assert rack["count"] == 96 and rack["vials_per_column"]["12"] == 8
            empty = json.loads(
                text(await client.call_tool("rack_inventory", {"bay": 8}))
            )
            assert empty["present"] and empty["count"] == 0
            none = json.loads(
                text(await client.call_tool("rack_inventory", {"bay": 5}))
            )
            assert none["present"] is False
            config = json.loads(
                text(await client.call_tool("describe_configuration", {}))
            )
            check_configuration(config, live=False)

    asyncio.run(serving(DemoCell(), check))


def check_configuration(config: dict, live: bool) -> None:
    """The configuration a person verifies: every device with the code that drives it and how it is reached, every
    operation in full, the deck."""
    assert config["cell"]["name"] == "simulator01"
    assert config["connection"]["connected"] is live
    devices = {d["name"]: d for d in config["devices"]}
    assert set(devices) == {"arm", "balance", "scanner", "heater"}
    heater = devices["heater"]
    assert heater["kind"] == "heater"
    assert heater["implementation"] == "plr_simulator_drivers.heater.WorkcellHeater"
    assert heater["settings"]["celsius"] == [25, 100]
    assert heater["ports"]["port"]["cell_port"] == "heater"
    assert heater["operations"] == ["heat", "temperature", "heater_off"]  # as declared
    arm = devices["arm"]
    assert set(arm["ports"]) == {"dashboard_port", "motion_port"}
    if (
        not live
    ):  # the declared port numbers; live, the ones in use (free ports in tests)
        assert arm["ports"]["dashboard_port"]["number"] == 29999
    ops = {o["name"]: o for o in config["operations"]}
    assert set(ops) == {
        "home", "pick", "place", "scan", "weigh", "tare",
        "heat", "temperature", "heater_off", "rack_map",
    }  # fmt: skip
    celsius = ops["heat"]["parameters"][0]
    assert celsius["range"] == [25, 100] and celsius["unit"] == "C"
    assert "celsius" in celsius["range_from"]
    assert ops["rack_map"]["device"].startswith("none")
    assert ops["weigh"]["results"] == [{"name": "grams", "type": "number", "unit": "g"}]
    assert len(config["deck"]["bays"]) == 8 and config["deck"]["bays"][0]["wells"] == 96
    assert set(config["deck"]["stations"]) == {"scanner", "heater", "balance"}
