"""Errors a driver raises when the device refuses a command."""


class CommandRejected(ValueError):  # noqa: N818 - names the outcome, not a failure of the link
    """The device answered, but refused the command: out of coverage, range, or mode.

    The device stays connected. Link faults are reported as I/O errors instead.
    """
