"""Stable business failures shared by the invoker and infrastructure codecs. 规范位置：app.simulation.errors。"""


class CommandDecodeError(ValueError):
    """A persisted command has an unsupported type/version or invalid payload."""


class CommandRejected(ValueError):
    """A valid command cannot take effect in the current world."""


class RunNotFound(LookupError):
    """The requested run does not exist."""


class RunRunningDeleteForbidden(LookupError):
    """A RUNNING run cannot be deleted; pause or stop it first."""
