"""Rotator driver for a Hamlib rotctld daemon."""

from collections.abc import Awaitable, Callable

from pydantic import BaseModel, Field, ValidationInfo, field_validator

from stams.drivers.errors import CommandRejected
from stams.drivers.hamlib_client import HamlibClient
from stams.drivers.health import DeviceHealth, DeviceState
from stams.drivers.rotator import AzEl, RotatorCapabilities


class HamlibRotSettings(BaseModel):
    """Settings for :class:`HamlibRotator`.

    Attributes:
        host: Host running rotctld.
        port: rotctld TCP port.
        timeout_s: Timeout for each connect, read, and write.
        az_min_deg: Lowest azimuth the rotator accepts.
        az_max_deg: Highest azimuth the rotator accepts.
        el_min_deg: Lowest elevation the rotator accepts.
        el_max_deg: Highest elevation the rotator accepts.
        home_az_deg: Azimuth driven to by ``park`` when the daemon has no park command,
            within the azimuth limits. It is in the device frame, without calibration offsets.
        home_el_deg: Elevation driven to by ``park`` when the daemon has no park command,
            within the elevation limits. It is in the device frame, without calibration offsets.
        park_to_home: Whether ``park`` skips the daemon's park command and always drives to
            ``home_az_deg``/``home_el_deg``, so the tracker follows the park to that home.
    """

    host: str = "127.0.0.1"
    port: int = Field(default=4533, ge=1, le=65535)
    timeout_s: float = Field(default=2.0, gt=0)
    az_min_deg: float = 0
    az_max_deg: float = 450
    el_min_deg: float = 0
    el_max_deg: float = 180
    home_az_deg: float = 0
    home_el_deg: float = 0
    park_to_home: bool = False

    @field_validator("home_az_deg", "home_el_deg")
    @classmethod
    def _home_within_limits(cls, value: float, info: ValidationInfo) -> float:
        axis = "az" if info.field_name == "home_az_deg" else "el"
        low = info.data.get(f"{axis}_min_deg")
        high = info.data.get(f"{axis}_max_deg")
        if low is not None and high is not None and not low <= value <= high:
            raise ValueError(
                f"{info.field_name} {value} is outside {axis}_min_deg {low} to "
                f"{axis}_max_deg {high}"
            )
        return value


class HamlibRotator:
    """Az/el rotator reached through a Hamlib rotctld daemon."""

    settings_model = HamlibRotSettings

    def __init__(self, name: str, settings: BaseModel) -> None:
        """Create the driver; the daemon is not contacted until :meth:`connect`.

        Args:
            name: Device name from the station configuration.
            settings: A :class:`HamlibRotSettings` instance.

        Raises:
            TypeError: If ``settings`` is not a :class:`HamlibRotSettings`.
        """
        if not isinstance(settings, HamlibRotSettings):
            raise TypeError(f"{name}: expected HamlibRotSettings, got {type(settings).__name__}")
        self.name = name
        self.capabilities = RotatorCapabilities(
            az_min_deg=settings.az_min_deg,
            az_max_deg=settings.az_max_deg,
            el_min_deg=settings.el_min_deg,
            el_max_deg=settings.el_max_deg,
            resolution_deg=0.1,
            has_park=True,
        )
        self._park_to_home = settings.park_to_home
        self._home = AzEl(azimuth_deg=settings.home_az_deg, elevation_deg=settings.home_el_deg)
        self._client = HamlibClient(name, settings.host, settings.port, settings.timeout_s)
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    def _fault(self, error: Exception) -> None:
        self._health = DeviceHealth(state=DeviceState.FAULTED, message=str(error))

    async def _guarded[T](self, call: Callable[[], Awaitable[T]]) -> T:
        try:
            return await call()
        except OSError as error:
            self._fault(error)
            raise

    async def _read_position(self) -> AzEl:
        reply = await self._client.request("p")
        try:
            position = AzEl(
                azimuth_deg=float(reply["Azimuth"]), elevation_deg=float(reply["Elevation"])
            )
        except (KeyError, ValueError) as error:
            raise OSError(f"{self.name}: malformed position reply {reply!r}") from error
        value = f"az={position.azimuth_deg:.1f} el={position.elevation_deg:.1f}"
        self._health = self._health.model_copy(update={"last_value": value})
        return position

    async def connect(self) -> None:
        """Open the daemon connection and read the position once to verify the link."""
        self._health = DeviceHealth(state=DeviceState.CONNECTING)
        try:
            await self._client.connect()
            await self._read_position()
        except OSError as error:
            await self._client.close()
            self._fault(error)
            raise
        self._health = DeviceHealth(state=DeviceState.CONNECTED, last_value=self._health.last_value)

    async def close(self) -> None:
        """Close the daemon connection."""
        await self._client.close()
        self._health = DeviceHealth(state=DeviceState.DISCONNECTED)

    async def get_position(self) -> AzEl:
        """Return the pointing direction reported by the daemon."""
        return await self._guarded(self._read_position)

    async def set_position(self, target: AzEl) -> None:
        """Start moving toward ``target``.

        Raises:
            CommandRejected: If ``target`` is outside the configured limits; nothing is sent.
        """
        caps = self.capabilities
        az = round(target.azimuth_deg, 1)
        el = round(target.elevation_deg, 1)
        if not (
            caps.az_min_deg <= az <= caps.az_max_deg and caps.el_min_deg <= el <= caps.el_max_deg
        ):
            raise CommandRejected(
                f"{self.name}: az={az:.1f} el={el:.1f} is "
                f"outside az {caps.az_min_deg:g}..{caps.az_max_deg:g} "
                f"el {caps.el_min_deg:g}..{caps.el_max_deg:g}"
            )
        command = f"P {az:.1f} {el:.1f}"
        await self._guarded(lambda: self._client.request(command))

    async def stop(self) -> None:
        """Halt movement where the rotator currently points."""
        await self._guarded(lambda: self._client.request("S"))

    async def park(self) -> AzEl | None:
        """Send the daemon's park command, or move to the home position without one.

        With ``park_to_home`` set, the daemon's park command is not sent and the rotator is
        sent to ``home_az_deg``/``home_el_deg``. Otherwise a backend with no park function
        answers ``K`` as unsupported and the rotator is sent there instead.

        Returns:
            The home position after a move, or None after the daemon's park command,
            whose home the daemon does not report.
        """
        if self._park_to_home:
            await self.set_position(self._home)
            return self._home
        try:
            await self._guarded(lambda: self._client.request("K"))
        except NotImplementedError:
            await self.set_position(self._home)
            return self._home
        return None

    def health(self) -> DeviceHealth:
        """Return the cached connection health."""
        return self._health
