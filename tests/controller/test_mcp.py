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
                assert tools == {"describe_cell", "rack_inventory"}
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

    asyncio.run(serving(DemoCell(), check))
