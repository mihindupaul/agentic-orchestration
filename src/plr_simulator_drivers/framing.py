"""The simulator's two wire framings, over PyLabRobot's TCP transport (`pylabrobot.io.Socket`).

  LineConn       one request in flight at a time, one line back (the arm's dashboard and motion ports)
  TaggedConn     accept-then-complete: `<id>,<command>` is answered `<id>,ACK` at once and `<id>,<reply>` when
                 the command finishes; several requests can be in flight (the instruments)
Both have the same three methods: `open`, `ask(text, timeout_s)` (the reply to one command) and `close`.

Every connection runs on PyLabRobot's TCP transport, `pylabrobot.io.Socket`, as PyLabRobot asks of a device
driver: its I/O logging and capture (`pylabrobot.io.capture`) see every byte. These classes add the framing and
this package's errors (`errors.py`). Every connection can also take a
`trace(device, line_sent, reply)` callback; the shell uses it to print exactly what crosses the wire.
"""

from __future__ import annotations

import asyncio
import logging

from pylabrobot.io.socket import Socket

from .errors import ConnectionLost, NoReply, SimulatorDeviceError

logger = logging.getLogger(__name__)


def num(v: float) -> str:
    """Short number for a command line: 199.5 rather than 199.500, 100 rather than 100.000."""
    text = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


class _Transport:
    """The `pylabrobot.io.Socket` under a connection, with this package's errors: a connection that fails is
    closed, so a late reply can never be taken for the answer to the next request."""

    def __init__(self, host: str, port: int, timeout_s: float, name: str, trace):
        self.host, self.port, self.timeout_s, self.name, self.trace = (
            host,
            port,
            timeout_s,
            name,
            trace,
        )
        self.io = Socket(
            human_readable_device_name=name,
            host=host,
            port=port,
            read_timeout=timeout_s,
        )
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    async def _connect(self) -> None:
        try:
            await asyncio.wait_for(self.io.setup(), 10.0)
        except (OSError, asyncio.TimeoutError) as exc:
            logger.error(
                "%s: cannot connect to %s:%s (%s)", self.name, self.host, self.port, exc
            )
            raise SimulatorDeviceError(
                f"{self.name}: cannot connect to {self.host}:{self.port} ({exc})",
                "connect",
            )
        self._open = True
        logger.info("%s: connected to %s:%s", self.name, self.host, self.port)

    async def _disconnect(self) -> None:
        was_open, self._open = self._open, False
        await self.io.stop()
        if was_open:
            logger.info("%s: disconnected", self.name)

    def _traced(self, text: str, reply: str) -> str:
        if self.trace:
            self.trace(self.name, text, reply)
        return reply


class LineConn(_Transport):
    """One TCP connection, one request in flight at a time, line-terminated replies."""

    def __init__(
        self,
        host: str,
        port: int,
        timeout_s: float = 30.0,
        name: str = "device",
        trace=None,
    ):
        super().__init__(host, port, timeout_s, name, trace)
        self._lock = asyncio.Lock()

    async def open(self) -> None:
        await self._connect()

    async def ask(self, text: str, timeout_s: float | None = None) -> str:
        if not self._open:
            raise SimulatorDeviceError(f"{self.name}: not connected", "not_connected")
        async with self._lock:
            try:
                await self.io.write((text + "\n").encode())
                line = await self.io.readline(timeout=timeout_s or self.timeout_s)
            except TimeoutError:  # before OSError: TimeoutError is one
                await self.close()  # a late reply would desynchronise the stream
                logger.warning("%s: no reply to %r", self.name, text)
                raise NoReply(f"{self.name}: no reply to {text!r}")
            except (ConnectionError, OSError, RuntimeError) as exc:
                await self.close()
                logger.warning(
                    "%s: connection lost during %r (%s)", self.name, text, exc
                )
                raise ConnectionLost(
                    f"{self.name}: connection lost during {text!r} ({exc})"
                )
        if not line:
            await self.close()
            logger.warning("%s: connection closed during %r", self.name, text)
            raise ConnectionLost(f"{self.name}: connection closed during {text!r}")
        return self._traced(text, line.decode().strip())

    async def close(self) -> None:
        await self._disconnect()


class TaggedConn(_Transport):
    """One TCP connection to an instrument (balance, scanner, heater), accept-then-complete: a request goes
    out as `<id>,<command>`, the instrument answers `<id>,ACK` at once and `<id>,<reply>` when the command
    finishes. Several requests can be in flight on the connection; a reader task hands each line to the
    request with its id, so a slow command (a heat) never holds up a quick one (a temperature reading)."""

    IDLE_S = 1e7  # how long the reader waits for a line before it simply waits again

    def __init__(
        self,
        host: str,
        port: int,
        timeout_s: float = 30.0,
        name: str = "device",
        trace=None,
        ack_s: float = 5.0,
    ):
        super().__init__(host, port, timeout_s, name, trace)
        self.ack_s = ack_s  # an instrument that does not even acknowledge in this time is not there
        self._reader = None
        self._closing = (
            False  # set by close(): the reader's end is then not a lost connection
        )
        self._n = 0
        self._waiting: dict = {}  # id -> [ack future, completion future]

    async def open(self) -> None:
        await self._connect()
        self._closing = False
        self._reader = asyncio.ensure_future(self._read())

    async def _read(self) -> None:
        try:
            while True:
                try:
                    line = await self.io.readline(timeout=self.IDLE_S)
                except TimeoutError:
                    continue
                if not line:
                    break
                rid, _, reply = line.decode(errors="ignore").strip().partition(",")
                futures = self._waiting.get(rid)
                if futures is None:
                    continue  # a late line for a request that was given up on
                ack, done = futures
                if not ack.done():
                    ack.set_result(True)
                if reply != "ACK" and not done.done():
                    done.set_result(reply)
        except (ConnectionError, OSError, RuntimeError):
            pass
        finally:
            if self._open and not self._closing:
                logger.warning("%s: connection lost", self.name)
            self._open = False  # no more replies can come: no longer open
            for futures in self._waiting.values():  # wake whoever still waits
                for f in futures:
                    if not f.done():
                        f.set_exception(ConnectionLost(f"{self.name}: connection lost"))
                        break

    async def ask(self, text: str, timeout_s: float | None = None) -> str:
        """Send `text` and return the instrument's completion reply (without the id)."""
        if not self._open:
            raise SimulatorDeviceError(f"{self.name}: not connected", "not_connected")
        self._n += 1
        rid = str(self._n)
        loop = asyncio.get_running_loop()
        ack, done = loop.create_future(), loop.create_future()
        self._waiting[rid] = [ack, done]
        try:
            await self.io.write(f"{rid},{text}\n".encode())
            try:
                await asyncio.wait_for(ack, self.ack_s)
            except asyncio.TimeoutError:
                logger.warning("%s: %r was not acknowledged", self.name, text)
                raise NoReply(f"{self.name}: {text!r} was not acknowledged")
            try:
                reply = await asyncio.wait_for(done, timeout_s or self.timeout_s)
            except asyncio.TimeoutError:
                logger.warning("%s: %r did not complete", self.name, text)
                raise NoReply(f"{self.name}: {text!r} did not complete")
        except (ConnectionError, OSError, RuntimeError) as exc:
            raise ConnectionLost(
                f"{self.name}: connection lost during {text!r} ({exc})"
            )
        finally:
            del self._waiting[rid]
        return self._traced(text, reply)

    async def close(self) -> None:
        self._closing = True
        if self._reader is not None:  # first: the reader holds the socket's read lock
            self._reader.cancel()
            try:
                await self._reader
            except (asyncio.CancelledError, Exception):
                pass
            self._reader = None
        await self._disconnect()
