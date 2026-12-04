"""Errors a driver raises when the device refuses a command."""


class CommandRejected(ValueError):  # noqa: N818 - names the outcome, not a failure of the link
    """The device answered, but refused the command: out of coverage, range, or mode.

    The device stays connected. Link faults are reported as I/O errors instead.

    Attributes:
        field: Request field the device refused, such as ``body.hz``, or ``None`` when the
            refusal is not about one field.
    """

    def __init__(self, message: str, field: str | None = None) -> None:
        """Create the error.

        Args:
            message: Why the device refused.
            field: Request field the device refused, if one applies.
        """
        super().__init__(message)
        self.field = field


class CommandUnsupported(CommandRejected):
    """The device lacks an optional command, such as a subtone or a recorder.

    Raised by the supervisor when a driver raises ``NotImplementedError``. It is a refusal,
    so the device stays connected.
    """
