"""Connections to devices, and the set of device clients a cell declares.

The clients themselves are device types of the library (`library/hardware/`): the protocol each kind of device
speaks. Only wire protocols are used, never simulator internals, so the same clients can talk to real instruments
that speak the same dialect. The instruments are accept-then-complete (`InstrumentConn`); the arm queues its moves
and `Sync()` waits for them.

Every client can take a `trace(device, line_sent, reply)` callback; the CLI uses it to print exactly
what crosses the wire."""

from __future__ import annotations

import asyncio

from .errors import DeviceError, DeviceTimeout


def _num(v: float) -> str:
    """Short number for a command line: 199.5 rather than 199.500, 100 rather than 100.000."""
    text = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


class LineConn:
    """One TCP connection, one request in flight at a time, line-terminated replies."""

    def __init__(
        self,
        host: str,
        port: int,
        timeout_s: float = 30.0,
        name: str = "device",
        trace=None,
    ):
        self.host, self.port, self.timeout_s, self.name, self.trace = (
            host,
            port,
            timeout_s,
            name,
            trace,
        )
        self._r = self._w = None
        self._lock = asyncio.Lock()

    async def open(self) -> None:
        try:
            self._r, self._w = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), 10.0
            )
        except (OSError, asyncio.TimeoutError) as exc:
            raise DeviceError(
                f"{self.name}: cannot connect to {self.host}:{self.port} ({exc})",
                "connect",
            )

    @property
    def is_open(self) -> bool:
        return self._w is not None and not self._w.is_closing()

    async def ask(self, text: str, timeout_s: float | None = None) -> str:
        if not self.is_open:
            raise DeviceError(f"{self.name}: not connected", "not_connected")
        async with self._lock:
            try:
                self._w.write((text + "\n").encode())
                await self._w.drain()
                line = await asyncio.wait_for(
                    self._r.readline(), timeout_s or self.timeout_s
                )
            except asyncio.TimeoutError:
                await self.close()  # a late reply would desynchronise the stream
                raise DeviceTimeout(f"{self.name}: no reply to {text!r}")
            except (ConnectionError, OSError) as exc:
                await self.close()
                raise DeviceTimeout(
                    f"{self.name}: connection lost during {text!r} ({exc})"
                )
        if not line:
            await self.close()
            raise DeviceTimeout(f"{self.name}: connection closed during {text!r}")
        reply = line.decode().strip()
        if self.trace:
            self.trace(self.name, text, reply)
        return reply

    async def close(self) -> None:
        if self._w is not None:
            self._w.close()
            try:
                await self._w.wait_closed()
            except (ConnectionError, OSError):
                pass
            self._w = None


class InstrumentConn:
    """One TCP connection to an instrument (balance, scanner, heater), accept-then-complete: a request goes
    out as `<id>,<command>`, the instrument answers `<id>,ACK` at once and `<id>,<reply>` when the command
    finishes. Several requests can be in flight on the connection; a reader task hands each line to the
    request with its id, so a slow command (a heat) never holds up a quick one (a temperature reading)."""

    def __init__(
        self,
        host: str,
        port: int,
        timeout_s: float = 30.0,
        name: str = "device",
        trace=None,
        ack_s: float = 5.0,
    ):
        self.host, self.port, self.timeout_s, self.name, self.trace = (
            host,
            port,
            timeout_s,
            name,
            trace,
        )
        self.ack_s = ack_s  # an instrument that does not even acknowledge in this time is not there
        self._r = self._w = self._reader = None
        self._n = 0
        self._waiting: dict = {}  # id -> [ack future, completion future]

    async def open(self) -> None:
        try:
            self._r, self._w = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port), 10.0
            )
        except (OSError, asyncio.TimeoutError) as exc:
            raise DeviceError(
                f"{self.name}: cannot connect to {self.host}:{self.port} ({exc})",
                "connect",
            )
        self._reader = asyncio.ensure_future(self._read())

    @property
    def is_open(self) -> bool:
        return self._w is not None and not self._w.is_closing()

    async def _read(self) -> None:
        try:
            while line := await self._r.readline():
                rid, _, reply = line.decode(errors="ignore").strip().partition(",")
                futures = self._waiting.get(rid)
                if futures is None:
                    continue  # a late line for a request that was given up on
                ack, done = futures
                if not ack.done():
                    ack.set_result(True)
                if reply != "ACK" and not done.done():
                    done.set_result(reply)
        except (ConnectionError, OSError):
            pass
        finally:
            if self._w is not None:
                self._w.close()  # no more replies can come: no longer open
            for futures in self._waiting.values():  # wake whoever still waits
                for f in futures:
                    if not f.done():
                        f.set_exception(DeviceTimeout(f"{self.name}: connection lost"))
                        break

    async def ask(self, text: str, timeout_s: float | None = None) -> str:
        """Send `text` and return the instrument's completion reply (without the id)."""
        if not self.is_open:
            raise DeviceError(f"{self.name}: not connected", "not_connected")
        self._n += 1
        rid = str(self._n)
        loop = asyncio.get_running_loop()
        ack, done = loop.create_future(), loop.create_future()
        self._waiting[rid] = [ack, done]
        try:
            self._w.write(f"{rid},{text}\n".encode())
            await self._w.drain()
            try:
                await asyncio.wait_for(ack, self.ack_s)
            except asyncio.TimeoutError:
                raise DeviceTimeout(f"{self.name}: {text!r} was not acknowledged")
            try:
                reply = await asyncio.wait_for(done, timeout_s or self.timeout_s)
            except asyncio.TimeoutError:
                raise DeviceTimeout(f"{self.name}: {text!r} did not complete")
        except (ConnectionError, OSError) as exc:
            raise DeviceTimeout(f"{self.name}: connection lost during {text!r} ({exc})")
        finally:
            del self._waiting[rid]
        if self.trace:
            self.trace(self.name, text, reply)
        return reply

    async def close(self) -> None:
        if self._reader is not None:
            self._reader.cancel()
            self._reader = None
        if self._w is not None:
            self._w.close()
            try:
                await self._w.wait_closed()
            except (ConnectionError, OSError):
                pass
            self._w = None


class Devices:
    """One client per device the cell declares, under the name the cell gives it (`dev.heater`, `dev.arm` ...).
    `admin` exists only when the cell has a simulator admin channel and its port is given."""

    def __init__(self, host: str, ports: dict | None = None, trace=None, cell=None):
        from .cells import DEFAULT

        self.cell = cell or DEFAULT
        p = {**self.cell.ports, **(ports or {})}
        self.clients = {i.name: i.connect_to(host, p, trace) for i in self.cell.devices}
        for name, client in self.clients.items():
            setattr(self, name, client)
        self.admin = None
        if self.cell.admin and p.get(self.cell.admin) is not None:
            from .library.hardware.sim_admin import SimAdmin

            self.admin = SimAdmin(host, p[self.cell.admin])  # never traced

    def lines(self) -> dict:
        """Raw line connections by name, for sending a command exactly as typed."""
        out = {}
        for name, client in self.clients.items():
            if hasattr(client, "dash"):  # the arm: two ports
                out.update(dashboard=client.dash, motion=client.motion)
            else:
                out[name] = client.conn
        if self.admin is not None:
            out["admin"] = self.admin.conn
        return out

    async def connect(self) -> "Devices":
        for client in self.clients.values():
            await client.connect()
        if self.admin is not None:
            await self.admin.connect()
        return self

    async def close(self) -> None:
        for client in self.clients.values():
            await client.close()
        if self.admin is not None:
            await self.admin.close()
