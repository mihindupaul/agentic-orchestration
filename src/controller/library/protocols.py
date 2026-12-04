"""Wire protocols: how the controller talks to a piece of hardware over TCP, whatever the device is.

A hardware module (`library/hardware/`) names the protocol it speaks in its `@hardware` declaration and gets one
connection of that protocol per port. Two are known:
  LineConn       one request in flight at a time, one line back (the arm's dashboard and motion ports)
  TaggedConn     accept-then-complete: `<id>,<command>` is answered `<id>,ACK` at once and `<id>,<reply>` when
                 the command finishes; several requests can be in flight (the instruments)
A device with another protocol adds a class here with the same three methods: `open`, `ask(text, timeout_s)`
(the reply to one command) and `close`, constructed as `(host, port, timeout_s, name, trace)`.

Every connection can take a `trace(device, line_sent, reply)` callback; the shell uses it to print exactly what
crosses the wire. Stdlib only.
"""

from __future__ import annotations

import asyncio

from ..errors import DeviceError, DeviceTimeout


def num(v: float) -> str:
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


class TaggedConn:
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
