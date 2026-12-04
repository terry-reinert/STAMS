"""Rotator path planning: choose how a pass maps onto the rotator's travel."""

from dataclasses import dataclass
from enum import StrEnum

from stams.drivers.rotator import AzEl, RotatorCapabilities

FULL_TURN_DEG = 360.0
FLIP_ELEVATION_MAX_DEG = 180.0
_EPS_DEG = 1e-9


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
        wrap_below_deg: Overlap and flip modes: commanded azimuths at or below this
            are sent plus 360. None when the track never crosses 360 degrees.
    """

    mode: PathMode
    crosses_stop: bool
    wrap_below_deg: float | None

    def commanded(self, azimuth_deg: float, elevation_deg: float) -> AzEl:
        """Return the rotator position for a predicted direction, without clamping."""
        elevation = elevation_deg
        azimuth = azimuth_deg % FULL_TURN_DEG
        if self.mode is PathMode.FLIP:
            azimuth = (azimuth_deg + 180) % FULL_TURN_DEG
            elevation = 180 - elevation_deg
        if self.wrap_below_deg is not None and azimuth <= self.wrap_below_deg:
            azimuth += FULL_TURN_DEG
        return AzEl(azimuth_deg=azimuth, elevation_deg=elevation)


def unwrap(azimuths_deg: list[float]) -> list[float]:
    """Return a continuous azimuth track.

    Args:
        azimuths_deg: Azimuths in degrees, each step less than 180 degrees.

    Returns:
        A track whose first value lies in ``[0, 360)`` and whose later values are
        each the representative within 180 degrees of the previous one.
    """
    track: list[float] = []
    for azimuth in azimuths_deg:
        if not track:
            track.append(azimuth % FULL_TURN_DEG)
        else:
            track.append(track[-1] + (azimuth - track[-1] + 180) % FULL_TURN_DEG - 180)
    return track


def _crosses_360(track: list[float]) -> bool:
    return min(track) < 0 or max(track) >= FULL_TURN_DEG - _EPS_DEG


def _wrap_window(azimuths_deg: list[float], track: list[float]) -> float | None:
    """Return the overlap window for a track, or None when it never crosses 360.

    The window is the largest raw azimuth among the samples on the far side of
    north, so roundoff in ``unwrap`` cannot leave a sibling sample outside it.
    """
    if not _crosses_360(track):
        return None
    shift = FULL_TURN_DEG if min(track) < 0 else 0.0
    far_side = [
        azimuth % FULL_TURN_DEG
        for azimuth, value in zip(azimuths_deg, track, strict=True)
        if value + shift >= FULL_TURN_DEG - _EPS_DEG
    ]
    return max(far_side)


def plan_path(
    azimuths_deg: list[float],
    elevations_deg: list[float],
    caps: RotatorCapabilities,
    flip_elevation_deg: float,
) -> PathPlan:
    """Choose the path mode for a pass.

    A pass peaking above ``flip_elevation_deg`` flips when the rotator reaches 180
    degrees of elevation and the unwrapped flipped track fits ``[0, az_max_deg]``.
    A track crossing north uses an overlap when the rotator travels past 360
    degrees, else a flip when that fits, else it is normal and marked as crossing
    the end stop. Overlap and flip plans carry a wrap window for tracks that cross
    360 degrees; a descending flipped track is shifted up a turn first.

    The track must span less than a full turn of azimuth, as a real pass does:
    the window rule cannot tell positions 360 degrees apart.
    """
    track = unwrap(azimuths_deg)
    flipped_azimuths = [(azimuth + 180) % FULL_TURN_DEG for azimuth in azimuths_deg]
    flipped = unwrap(flipped_azimuths)
    if min(flipped) < 0:
        flipped = [value + FULL_TURN_DEG for value in flipped]
    flip_plan = None
    flip_fits = min(flipped) >= 0 and max(flipped) <= caps.az_max_deg
    if caps.el_max_deg >= FLIP_ELEVATION_MAX_DEG and flip_fits:
        flip_plan = PathPlan(PathMode.FLIP, False, _wrap_window(flipped_azimuths, flipped))
    if flip_plan is not None and max(elevations_deg) > flip_elevation_deg:
        return flip_plan
    if _crosses_360(track):
        wrap_below = _wrap_window(azimuths_deg, track)
        if wrap_below is not None and FULL_TURN_DEG + wrap_below <= caps.az_max_deg:
            return PathPlan(PathMode.OVERLAP, False, wrap_below)
        if flip_plan is not None:
            return flip_plan
        return PathPlan(PathMode.NORMAL, True, None)
    return PathPlan(PathMode.NORMAL, False, None)
