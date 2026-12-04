"""One pass prepared for tracking: its geometry, rotator, and pointing plan."""

import asyncio
from dataclasses import dataclass

from skyfield.api import EarthSatellite

from stams.catalog.models import Satellite
from stams.config import Settings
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
    """

    p: Pass
    observer: Observer
    sat: EarthSatellite
    control: RotatorControl | None
    plan: PathPlan | None
    pass_id: int = 0

    def aos_command(self) -> AzEl:
        """Return the antenna-frame position where the pass rises.

        Raises:
            ValueError: The track has no rotator.
        """
        if self.plan is None:
            raise ValueError("a pass without a rotator has no AOS command")
        return self.plan.commanded(self.p.aos_azimuth_deg, 0)


async def prepare_track(
    observer: Observer | None,
    station: Station,
    settings: Settings,
    satellite: Satellite,
    p: Pass,
) -> Track:
    """Pick the satellite's rotator and plan its pointing for one pass.

    The pass is sampled in a worker thread so a long pass does not block the event loop.

    Args:
        observer: The station observer, or None while the location is unset.
        station: Devices and role selection.
        settings: Settings in force for the track.
        satellite: The satellite making the pass.
        p: The pass.

    Returns:
        The prepared track.

    Raises:
        LocationUnset: The station location is not set.
        KeyError: The satellite has no elements.
    """
    if observer is None:
        raise LocationUnset
    if satellite.elements is None:
        raise KeyError(f"no elements for satellite {satellite.norad_id}")
    sat = satellite_from_elements(satellite.elements)
    name = station.rotator_for(satellite)
    if name is None:
        return Track(p, observer, sat, None, None)
    supervisor = station.supervisor(name)
    control = RotatorControl(supervisor, supervisor.config, settings.tracker)
    points = await asyncio.to_thread(pass_points, observer, sat, p, step_s=1)
    plan = plan_path(
        [look.azimuth_deg for look in points],
        [look.elevation_deg for look in points],
        control.caps,
        settings.tracker.flip_elevation_deg,
    )
    return Track(p, observer, sat, control, plan)
