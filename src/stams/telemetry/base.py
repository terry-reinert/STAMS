"""The telemetry source protocol and the frame a source delivers."""

from typing import Protocol, runtime_checkable

from pydantic import AwareDatetime, BaseModel

from stams.drivers.health import DeviceHealth


class RawFrame(BaseModel):
    """One frame as a source delivers it.

    Attributes:
        received_at: The decoder's timestamp when it sent one, else the clock at receipt.
        raw: The frame's bytes exactly as the decoder produced them.
    """

    received_at: AwareDatetime
    raw: bytes


@runtime_checkable
class TelemetrySource(Protocol):
    """Decoder plugin: a stream of frames over one connection.

    Contract:

    - no I/O in __init__: the constructor only stores validated settings.
      ``connect()`` opens the link.
    - ``connect()`` and ``close()`` have a timeout. ``read()`` may wait without limit
      because the supervisor cancels it to stop.
    - ``read()`` raises ``ConnectionError`` or ``OSError`` when the link ends; the
      supervisor then reconnects with backoff.
    - ``health()`` is synchronous and returns cached state; it never touches the link.
    - ``settings_model`` is a pydantic model; the UI renders its JSON schema.

    See ``docs/drivers.md``.
    """

    settings_model: type[BaseModel]

    def __init__(self, name: str, settings: BaseModel) -> None:
        """Create the source from validated ``settings_model`` settings."""
        ...

    async def connect(self) -> None:
        """Open the connection to the decoder."""
        ...

    async def close(self) -> None:
        """Close the connection to the decoder."""
        ...

    async def read(self) -> RawFrame:
        """Return the next frame, waiting for one if none has arrived."""
        ...

    def health(self) -> DeviceHealth:
        """Return the cached connection state."""
        ...
