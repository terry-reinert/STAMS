"""Rotator path planning: choose how a pass maps onto the rotator's travel."""

from dataclasses import dataclass
from enum import StrEnum

from stams.drivers.rotator import AzEl, RotatorCapabilities

FULL_TURN_DEG = 360.0
FLIP_ELEVATION_MAX_DEG = 180.0


class PathMode(StrEnum):
    """How predicted look angles map to commanded rotator positions."""

    NORMAL = "normal"
    OVERLAP = "overlap"
    FLIP = "flip"


@dataclass(frozen=True)
class PathPlan:
    """Mapping from predicted look angles to rotator commands for one pass.

    Attributes:
        mode: Normal pointing, azimuth overlap past north, or an elevation flip.
        crosses_stop: Normal mode only: the track passes through the end stop.
        wrap_below_deg: Overlap mode only: azimuths at or below this are commanded
            plus 360. Zero in other modes.
    """

    mode: PathMode
    crosses_stop: bool
    wrap_below_deg: float

    def commanded(self, azimuth_deg: float, elevation_deg: float) -> AzEl:
        """Return the rotator position for a predicted direction, without clamping."""
        if self.mode is PathMode.FLIP:
            return AzEl(azimuth_deg=(azimuth_deg + 180) % 360, elevation_deg=180 - elevation_deg)
        if self.mode is PathMode.OVERLAP and azimuth_deg <= self.wrap_below_deg:
            return AzEl(azimuth_deg=azimuth_deg + 360, elevation_deg=elevation_deg)
        return AzEl(azimuth_deg=azimuth_deg % 360, elevation_deg=elevation_deg)


def unwrap(azimuths_deg: list[float]) -> list[float]:
    """Return a continuous azimuth track.

    The first value lies in ``[0, 360)``; each later value is the representative
    within 180 degrees of the previous one.
    """
    track: list[float] = []
    for azimuth in azimuths_deg:
        if not track:
            track.append(azimuth % 360)
        else:
            track.append(track[-1] + (azimuth - track[-1] + 180) % 360 - 180)
    return track


def _flip_fits(azimuths_deg: list[float], az_max_deg: float) -> bool:
    flipped = unwrap([(azimuth + 180) % 360 for azimuth in azimuths_deg])
    return min(flipped) >= 0 and max(flipped) <= az_max_deg


def plan_path(
    azimuths_deg: list[float],
    elevations_deg: list[float],
    caps: RotatorCapabilities,
    flip_elevation_deg: float,
) -> PathPlan:
    """Choose the path mode for a pass.

    A pass peaking above ``flip_elevation_deg`` flips when the rotator reaches 180
    degrees of elevation and the flipped track fits its azimuth range. A track
    crossing north uses an overlap when the rotator travels past 360 degrees, else
    a flip when that fits, else it is normal and marked as crossing the end stop.
    """
    track = unwrap(azimuths_deg)
    can_flip = caps.el_max_deg >= FLIP_ELEVATION_MAX_DEG and _flip_fits(
        azimuths_deg, caps.az_max_deg
    )
    if can_flip and max(elevations_deg) > flip_elevation_deg:
        return PathPlan(PathMode.FLIP, crosses_stop=False, wrap_below_deg=0.0)
    if min(track) < 0 or max(track) > FULL_TURN_DEG:
        # the raw sample, not max(track) % 360, so the comparison in commanded is exact
        wrap_below = azimuths_deg[track.index(max(track))] % FULL_TURN_DEG
        if FULL_TURN_DEG + wrap_below <= caps.az_max_deg:
            return PathPlan(PathMode.OVERLAP, crosses_stop=False, wrap_below_deg=wrap_below)
        if can_flip:
            return PathPlan(PathMode.FLIP, crosses_stop=False, wrap_below_deg=0.0)
        return PathPlan(PathMode.NORMAL, crosses_stop=True, wrap_below_deg=0.0)
    return PathPlan(PathMode.NORMAL, crosses_stop=False, wrap_below_deg=0.0)
