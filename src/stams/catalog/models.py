"""Catalog data models."""

from typing import Literal

from pydantic import AwareDatetime, BaseModel

from stams.config import SatelliteConfig

OMM_EPOCH_FORMAT = "%Y-%m-%dT%H:%M:%S.%f"


class ElementSet(BaseModel):
    """One orbital element set for a catalogued object.

    Field names follow the CCSDS Orbit Mean-Elements Message keywords in lowercase.

    Attributes:
        object_name: Common name of the object.
        norad_id: Catalog number, up to 339999.
        object_id: International designator such as ``1998-067A``.
        epoch: Element epoch as a UTC-aware datetime.
        mean_motion: Revolutions per day.
        eccentricity: Orbital eccentricity.
        inclination: Degrees.
        ra_of_asc_node: Right ascension of the ascending node, degrees.
        arg_of_pericenter: Argument of pericenter, degrees.
        mean_anomaly: Degrees.
        ephemeris_type: Element-set type digit.
        classification_type: Classification letter, usually ``U``.
        element_set_no: Element set number.
        rev_at_epoch: Revolution number at epoch.
        bstar: Drag term in inverse earth radii.
        mean_motion_dot: First derivative of mean motion, as published.
        mean_motion_ddot: Second derivative of mean motion, as published.
        source: Name of the feed the record came from.
        fetched_at: UTC-aware time the record was retrieved.
    """

    object_name: str
    norad_id: int
    object_id: str
    epoch: AwareDatetime
    mean_motion: float
    eccentricity: float
    inclination: float
    ra_of_asc_node: float
    arg_of_pericenter: float
    mean_anomaly: float
    ephemeris_type: int
    classification_type: str
    element_set_no: int
    rev_at_epoch: int
    bstar: float
    mean_motion_dot: float
    mean_motion_ddot: float
    source: str
    fetched_at: AwareDatetime

    def to_omm_dict(self) -> dict[str, str]:
        """Return the element set keyed by OMM field names, with string values.

        The result is the mapping that ``sgp4.omm.initialize`` consumes.
        """
        return {
            "OBJECT_NAME": self.object_name,
            "OBJECT_ID": self.object_id,
            "EPOCH": self.epoch.strftime(OMM_EPOCH_FORMAT),
            "MEAN_MOTION": repr(self.mean_motion),
            "ECCENTRICITY": repr(self.eccentricity),
            "INCLINATION": repr(self.inclination),
            "RA_OF_ASC_NODE": repr(self.ra_of_asc_node),
            "ARG_OF_PERICENTER": repr(self.arg_of_pericenter),
            "MEAN_ANOMALY": repr(self.mean_anomaly),
            "EPHEMERIS_TYPE": str(self.ephemeris_type),
            "CLASSIFICATION_TYPE": self.classification_type,
            "NORAD_CAT_ID": str(self.norad_id),
            "ELEMENT_SET_NO": str(self.element_set_no),
            "REV_AT_EPOCH": str(self.rev_at_epoch),
            "BSTAR": repr(self.bstar),
            "MEAN_MOTION_DOT": repr(self.mean_motion_dot),
            "MEAN_MOTION_DDOT": repr(self.mean_motion_ddot),
        }


class ParseReport(BaseModel):
    """Outcome summary of one parse call.

    Attributes:
        records: Number of element sets parsed successfully.
        skipped: One human-readable line per skipped record.
    """

    records: int
    skipped: list[str]


class Transponder(BaseModel):
    """One transmitter, transceiver, or transponder record for a satellite.

    Attributes:
        uuid: Stable identifier from the originating catalog.
        norad_id: Catalog number of the satellite carrying it.
        description: Human-readable label.
        kind: Whether the record is a transmitter, transceiver, or transponder.
        uplink_low_hz: Lower uplink edge in hertz.
        uplink_high_hz: Upper uplink edge in hertz.
        downlink_low_hz: Lower downlink edge in hertz.
        downlink_high_hz: Upper downlink edge in hertz.
        uplink_mode: Uplink modulation mode.
        downlink_mode: Downlink modulation mode.
        inverting: True when the passband is spectrum-inverted.
        baud: Symbol rate for digital modes.
        subtone_hz: Access tone frequency.
        callsign: Callsign the transmitter identifies with.
        status: Operational status in the originating catalog.
        source: Name of the feed the record came from.
    """

    uuid: str
    norad_id: int
    description: str
    kind: Literal["transmitter", "transceiver", "transponder"]
    uplink_low_hz: int | None
    uplink_high_hz: int | None
    downlink_low_hz: int | None
    downlink_high_hz: int | None
    uplink_mode: str | None
    downlink_mode: str | None
    inverting: bool
    baud: float | None
    subtone_hz: float | None
    callsign: str | None
    status: Literal["active", "inactive", "invalid"]
    source: str

    @property
    def uplink_center_hz(self) -> int | None:
        """Midpoint of the uplink range, the single bound if only one is set, else None."""
        return _center(self.uplink_low_hz, self.uplink_high_hz)

    @property
    def downlink_center_hz(self) -> int | None:
        """Midpoint of the downlink range, the single bound if only one is set, else None."""
        return _center(self.downlink_low_hz, self.downlink_high_hz)


def _center(low: int | None, high: int | None) -> int | None:
    if low is not None and high is not None:
        return (low + high) // 2
    return low if low is not None else high


class SourceStatus(BaseModel):
    """Health of one element or transponder feed.

    Attributes:
        name: Feed name.
        last_ok: UTC time of the last successful fetch.
        last_attempt: UTC time of the last fetch attempt.
        last_error: Error text from the last failed attempt.
        halted: True when the feed has been stopped after repeated failures.
        message: Human-readable status line.
        interval_s: Seconds between fetches, taken from the configured source when the
            status is published and not stored; None when no configured source has the name.
    """

    name: str
    last_ok: AwareDatetime | None
    last_attempt: AwareDatetime | None
    last_error: str | None
    halted: bool
    message: str
    interval_s: int | None = None


class Satellite(BaseModel):
    """One satellite as the rest of the service sees it, with overrides applied.

    Attributes:
        norad_id: Catalog number.
        name: Source-provided object name, or a placeholder when no elements exist.
        elements: Newest element set across sources, if any.
        transponders: Merged transponder records with operator overrides applied.
        config: The operator's configuration for this satellite.
    """

    norad_id: int
    name: str
    elements: ElementSet | None
    transponders: list[Transponder]
    config: SatelliteConfig

    @property
    def trackable(self) -> bool:
        """True when element sets exist and at least one transponder is active."""
        return self.elements is not None and any(t.status == "active" for t in self.transponders)

    @property
    def default_transponder(self) -> Transponder | None:
        """The configured transponder, else the first active one with an uplink, else any active."""
        wanted = self.config.default_transponder
        for transponder in self.transponders:
            if transponder.uuid == wanted:
                return transponder
        active = [t for t in self.transponders if t.status == "active"]
        for transponder in active:
            if transponder.uplink_center_hz is not None:
                return transponder
        return active[0] if active else None
