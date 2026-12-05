"""The controller's MCP endpoint: the workcell describes itself to a planning agent.

MCP (Model Context Protocol) is a standard way for an AI application to discover and call tools that another
program offers. Here the controller is the MCP server: it publishes what the cell is and what it can do (not
what stands on its deck: the cell cannot see its vials, so the person says that), and the planning agent (an MCP client) lists these tools at the start of a plan and calls them, the
same way it calls its own. The agent carries no description of the cell; whichever cell it connects to tells it.

The MCP server (the official MCP SDK's `MCPServer`) is mounted in a FastAPI app at `/mcp`, next to plain REST
routes for people and tests:

  MCP tools      describe_cell            the cell: bays, rack geometry, instruments, steps and their limits
                 describe_configuration   everything declared, for a person verifying the cell: every device
                                          with the driver that drives it, its ports and settings,
                                          every operation with its parameters, limits, results and an example
  REST           GET /describe, GET /capabilities (the same as data), GET /configuration,
                 GET /health

`make ctl` serves it on :8710 beside the JSON API (:8700), in the controller's own process, so the tools ask the
controller directly and the hardware keeps a single owner. Orca's drivers stay on the JSON API.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import threading
import time

import uvicorn
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer


def make_mcp(source) -> MCPServer:
    """The MCP tools over `source`: anything with a `deck`, `describe()`, `capabilities()`, `configuration()` and
    i.e. the live `Controller` or a `DemoCell`."""
    server = MCPServer(
        "workcell",
        instructions="The workcell describes itself: call describe_cell before planning. What stands in its bays "
        "(rack types, vials) is not something the cell can see: the person says it. When a person asks what the "
        "workcell is or how it is configured, call describe_configuration and report it in full.",
        log_level="WARNING",
    )

    @server.tool()
    def describe_cell() -> str:
        """Describe the workcell: rack bays and wells, the instruments, the steps a vial can go through and
        their limits, and how processes share the hardware.

        Call this first, before planning.
        """
        return json.dumps(source.describe(), indent=1)

    @server.tool()
    def describe_configuration() -> str:
        """Describe the workcell's whole configuration, for a person checking that it is set up correctly: the
        cell and how the controller reaches it, the deck (bays, racks, stations, heights), every device (its kind,
        the driver that drives it, its ports, station and settings) and every
        operation (the device it uses, its parameters with types, ranges and units, its results and an example).

        Call it when the person asks to describe the workcell, its devices, its configuration or what it can do.
        Planning does not need it: describe_cell is enough there.
        """
        return json.dumps(source.configuration(), separators=(",", ":"))

    return server


def make_app(source) -> FastAPI:
    """The FastAPI app: the MCP endpoint at /mcp and the REST routes."""
    server = make_mcp(source)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with (
            server.session_manager.run()
        ):  # the MCP sessions live as long as the app
            yield

    app = FastAPI(title="workcell controller", lifespan=lifespan)
    app.mount("/mcp", server.streamable_http_app(streamable_http_path="/"))

    @app.get("/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/describe")
    def describe() -> dict:
        return source.describe()

    @app.get("/capabilities")
    def capabilities() -> dict:
        return source.capabilities()

    @app.get("/configuration")
    def configuration() -> dict:
        return source.configuration()

    return app


def server_for(source, host: str = "127.0.0.1", port: int = 8710) -> tuple:
    """A uvicorn server for `make_app(source)` and its bound socket (port 0: a free one). Run it with
    `await server.serve(sockets=[sock])`; set `server.should_exit` to stop it."""
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((host, port))
    config = uvicorn.Config(make_app(source), log_level="warning", lifespan="on")
    return uvicorn.Server(config), sock


def url(sock) -> str:
    """The MCP endpoint's URL for a socket from `server_for`."""
    host, port = sock.getsockname()[:2]
    return f"http://{host}:{port}/mcp/"


class Background:
    """`make_app(source)` served from a thread of its own, with its own event loop: the demo cell behind the
    agent's window when no controller runs, and the agent's tests. `with Background(DemoCell()) as mcp_url:`"""

    def __init__(self, source, host: str = "127.0.0.1", port: int = 0):
        self.server, self.sock = server_for(source, host, port)
        self.url = url(self.sock)
        self._thread = threading.Thread(
            target=lambda: asyncio.run(self.server.serve(sockets=[self.sock])),
            name="workcell-mcp",
            daemon=True,
        )

    def start(self) -> str:
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            if time.monotonic() > deadline or not self._thread.is_alive():
                raise RuntimeError("the MCP endpoint did not start")
            time.sleep(0.01)
        return self.url

    def stop(self) -> None:
        self.server.should_exit = True
        self._thread.join(5)

    def __enter__(self) -> str:
        return self.start()

    def __exit__(self, *exc) -> None:
        self.stop()
