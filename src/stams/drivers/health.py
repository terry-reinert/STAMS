"""Connection health reported by every device driver."""

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, Field


class DeviceState(StrEnum):
    """Connection state of a device."""

    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    FAULTED = "faulted"


class DeviceHealth(BaseModel):
    """Snapshot of a device's connection state.

    Attributes:
        state: Current connection state.
        message: Human-readable detail, empty when there is nothing to add.
        since: When the device entered ``state``.
        last_value: Most recent reading from the device, if any.
    """

    state: DeviceState
    message: str = ""
    since: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    last_value: str | None = None
