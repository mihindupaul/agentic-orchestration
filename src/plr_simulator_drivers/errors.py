"""What the simulator's drivers raise. Each is a plain exception of this package; the two transport ones are also
Python's own `TimeoutError` and `ConnectionError`, as PyLabRobot's transports raise them, so a caller that knows
nothing of this package still understands them."""


class SimulatorDeviceError(Exception):
    """A device answered, and the answer was an error: `code` is the device's own (e.g. "RANGE", "TIMEOUT")."""

    def __init__(self, message: str, code: str = ""):
        super().__init__(message)
        self.code = code


class ArmError(SimulatorDeviceError):
    """The arm stopped in an error or collision state; it stays there until its error is cleared."""


class NoReply(TimeoutError):
    """A command was sent and no answer came back in time. Whether it was carried out is unknown."""


class ConnectionLost(ConnectionError):
    """The connection to a device closed while a command was waiting for its answer."""
