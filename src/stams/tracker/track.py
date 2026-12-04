"""One pass prepared for tracking: its geometry, rotator, pointing plan, and radios."""

import asyncio
from dataclasses import dataclass, replace

from skyfield.api import EarthSatellite

from stams.catalog.models import Satellite, Transponder
from stams.config import Settings
from stams.doppler.engine import Calibration, DopplerController
from stams.doppler.frames import Passband
from stams.doppler.radios import RadioControl
from stams.drivers.radio import Role
from stams.drivers.rotator import AzEl
from stams.predict.observer import LocationUnset, Observer
from stams.predict.passes import Pass, pass_points
from stams.predict.propagate import satellite_from_elements
from stams.station.station import Station
from stams.tracker.path import PathPlan, plan_path
from stams.tracker.rotor import RotatorControl


@dataclass(frozen=True)
class Track:
    """A pass ready to track.

    Attributes:
        p: The pass.
        observer: The station observer.
        sat: The propagated satellite.
        control: The satellite's rotator, or None when no rotator serves it.
        plan: The pointing plan, or None without a rotator.
        pass_id: Pass history record id, 0 until the track starts.
        transponder: The transponder worked during the pass, or None.
        radios: Control of the radios selected for the transponder, or None when the
            pass tunes no radios.
        doppler: Doppler correction for the transponder, None exactly when ``radios`` is.
    """

    p: Pass
    observer: Observer
    sat: EarthSatellite
    control: RotatorControl | None
    plan: PathPlan | None
    pass_id: int = 0
    transponder: Transponder | None = None
    radios: RadioControl | None = None
    doppler: DopplerController | None = None

    def aos_command(self) -> AzEl:
        """Return the antenna-frame position where the pass rises.

        Raises:
            ValueError: The track has no rotator.
        """
        if self.plan is None:
            raise ValueError("a pass without a rotator has no AOS command")
        return self.plan.commanded(self.p.aos_azimuth_deg, 0)

    def devices(self) -> dict[str, str]:
        """Name the pass's devices by role, followers keyed ``follower:<name>``."""
        devices: dict[str, str] = {}
        if self.control is not None:
            devices[Role.ROTATOR.value] = self.control.name
        radios = self.radios
        if radios is not None:
            if radios.uplink is not None:
                devices[Role.UPLINK.value] = radios.uplink
            if radios.downlink is not None:
                devices[Role.DOWNLINK.value] = radios.downlink
            devices.update({f"follower:{name}": name for name in radios.followers})
        return devices


def _pick_transponder(satellite: Satellite, uuid: str | None) -> Transponder | None:
    if uuid is None:
        return satellite.default_transponder
    for transponder in satellite.transponders:
        if transponder.uuid == uuid:
            return transponder
    raise KeyError(f"no transponder {uuid} for satellite {satellite.norad_id}")


def _doppler_for(
    station: Station, settings: Settings, satellite: Satellite, transponder: Transponder
) -> tuple[RadioControl, DopplerController]:
    """Select the transponder's radios and build its Doppler controller.

    Calibration comes from the transponder's override where it sets a side, else
    from the satellite; the retune threshold comes from the override.
    """
    radios = RadioControl(station, station.selection_for(satellite, transponder), transponder)
    config = satellite.config
    override = next((o for o in config.transponders if o.uuid == transponder.uuid), None)
    down_hz, up_hz, threshold = config.cal_down_hz, config.cal_up_hz, None
    if override is not None:
        down_hz = override.cal_down_hz if override.cal_down_hz is not None else down_hz
        up_hz = override.cal_up_hz if override.cal_up_hz is not None else up_hz
        threshold = override.retune_threshold_hz
    doppler = DopplerController(
        Passband.from_transponder(transponder),
        settings.doppler,
        down_mode=radios.down_mode,
        up_mode=radios.up_mode,
        calibration=Calibration(down_hz=down_hz, up_hz=up_hz),
        retune_threshold_hz=threshold,
    )
    return radios, doppler


async def _plan_rotator(
    name: str, observer: Observer, station: Station, settings: Settings, track: Track
) -> Track:
    """Plan the pointing of one rotator over the pass, sampled in a worker thread."""
    supervisor = station.supervisor(name)
    control = RotatorControl(supervisor, supervisor.config, settings.tracker)
    points = await asyncio.to_thread(pass_points, observer, track.sat, track.p, step_s=1)
    plan = plan_path(
        [look.azimuth_deg for look in points],
        [look.elevation_deg for look in points],
        control.caps,
        settings.tracker.flip_elevation_deg,
    )
    return replace(track, control=control, plan=plan)


async def prepare_track(  # noqa: PLR0913 - transponder and radios are keyword-only
    observer: Observer | None,
    station: Station,
    settings: Settings,
    satellite: Satellite,
    p: Pass,
    *,
    transponder_uuid: str | None = None,
    with_radios: bool = True,
) -> Track:
    """Pick the satellite's rotator, radios, and transponder for one pass.

    The pass is sampled in a worker thread so a long pass does not block the event
    loop. The named transponder is used, else the satellite's default one. Without
    a transponder the pass is left to the rotator alone. A transponder without a
    downlink frequency is still the track's transponder, so its uuid is recorded in
    pass history, but no radio is selected or tuned for it.

    Args:
        observer: The station observer, or None while the location is unset.
        station: Devices and role selection.
        settings: Settings in force for the track.
        satellite: The satellite making the pass.
        p: The pass.
        transponder_uuid: Transponder to work, or None for the satellite's default.
        with_radios: False to skip radio selection and Doppler set-up, for a track that
            only points the rotator.

    Returns:
        The prepared track.

    Raises:
        LocationUnset: The station location is not set.
        KeyError: The satellite has no elements, or no transponder has that uuid.
    """
    if observer is None:
        raise LocationUnset
    if satellite.elements is None:
        raise KeyError(f"no elements for satellite {satellite.norad_id}")
    transponder = _pick_transponder(satellite, transponder_uuid)
    sat = satellite_from_elements(satellite.elements)
    track = Track(p, observer, sat, None, None, transponder=transponder)
    if with_radios and transponder is not None and transponder.downlink_center_hz is not None:
        radios, doppler = _doppler_for(station, settings, satellite, transponder)
        track = replace(track, radios=radios, doppler=doppler)
    name = station.rotator_for(satellite)
    if name is None:
        return track
    return await _plan_rotator(name, observer, station, settings, track)
