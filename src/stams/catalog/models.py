"""Catalog data models."""

from pydantic import AwareDatetime, BaseModel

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
