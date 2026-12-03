"""Parsers for OMM CSV, OMM JSON, and two/three-line element text.

Catalog numbers at or above 100000 appear in the text form as Alpha-5: a leading
letter A to Z, skipping I and O, stands for 10 to 33 ten-thousands.
"""

import csv
import io
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from stams.catalog.models import ElementSet, ParseReport

ALPHA5_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"
ALPHA5_FIRST_VALUE = 10
MAX_CATALOG_NUMBER = 339999
CATALOG_FIELD_LENGTH = 5
FIRST_ALPHA5_NUMBER = 100000
TLE_LINE_LENGTH = 69
_TLE_YEAR_PIVOT = 57
_IMPLIED_DECIMAL = re.compile(r"([+-]?)(\d+)([+-]\d)")


def decode_catalog_number(field: str) -> int:
    """Decode a catalog field, classic or Alpha-5.

    Args:
        field: Catalog field from a TLE line. Surrounding whitespace is ignored, so
            a space-padded classic field such as ``" 7530"`` is accepted. The Alpha-5
            form must be exactly five characters.

    Returns:
        The catalog number.

    Raises:
        ValueError: If the field is empty or longer than five characters, uses a
            letter outside the Alpha-5 alphabet, or has non-digits after the first
            character of an Alpha-5 field.
    """
    text = field.strip()
    if text.isascii() and text.isdigit() and len(text) <= CATALOG_FIELD_LENGTH:
        return int(text)
    digits = text[1:]
    if len(text) != CATALOG_FIELD_LENGTH or not (digits.isascii() and digits.isdigit()):
        msg = f"invalid catalog number field {field!r}: expected 1-5 digits or Alpha-5"
        raise ValueError(msg)
    letter_index = ALPHA5_LETTERS.find(text[0])
    if letter_index < 0:
        msg = f"invalid catalog number field {field!r}: {text[0]!r} is not an Alpha-5 letter"
        raise ValueError(msg)
    return (letter_index + ALPHA5_FIRST_VALUE) * 10000 + int(digits)


def encode_catalog_number(norad_id: int) -> str:
    """Encode a catalog number as a five-character classic or Alpha-5 field.

    Args:
        norad_id: Catalog number from 0 to 339999.

    Returns:
        Zero-padded digits below 100000, otherwise the Alpha-5 form.

    Raises:
        ValueError: If the number is negative or above 339999.
    """
    if not 0 <= norad_id <= MAX_CATALOG_NUMBER:
        msg = f"catalog number {norad_id} outside 0..{MAX_CATALOG_NUMBER}"
        raise ValueError(msg)
    if norad_id < FIRST_ALPHA5_NUMBER:
        return f"{norad_id:05d}"
    leading, rest = divmod(norad_id, 10000)
    return f"{ALPHA5_LETTERS[leading - ALPHA5_FIRST_VALUE]}{rest:04d}"


def parse_omm_csv(
    text: str, source: str, fetched_at: datetime
) -> tuple[list[ElementSet], ParseReport]:
    """Parse OMM CSV text with a header row.

    Args:
        text: CSV document.
        source: Feed name stored on each record.
        fetched_at: UTC-aware retrieval time stored on each record.

    Returns:
        The parsed records and a report listing rows that were skipped.
    """
    rows = csv.DictReader(io.StringIO(text))
    return _collect_omm(rows, "row", source, fetched_at)


def parse_omm_json(
    text: str, source: str, fetched_at: datetime
) -> tuple[list[ElementSet], ParseReport]:
    """Parse an OMM JSON array of objects.

    Args:
        text: JSON document.
        source: Feed name stored on each record.
        fetched_at: UTC-aware retrieval time stored on each record.

    Returns:
        The parsed records and a report listing entries that were skipped.

    Raises:
        ValueError: If the document is not valid JSON or not an array.
    """
    document = json.loads(text)
    if not isinstance(document, list):
        msg = f"OMM JSON from {source} must be an array of objects"
        raise ValueError(msg)
    return _collect_omm(document, "record", source, fetched_at)


def _collect_omm(
    entries: Iterable[object], label: str, source: str, fetched_at: datetime
) -> tuple[list[ElementSet], ParseReport]:
    records: list[ElementSet] = []
    skipped: list[str] = []
    for number, entry in enumerate(entries, start=1):
        try:
            records.append(_element_set_from_omm(entry, source, fetched_at))
        except KeyError as error:
            skipped.append(f"{label} {number}: missing field {error.args[0]}")
        except (TypeError, ValueError) as error:
            skipped.append(f"{label} {number}: {error}")
    return records, ParseReport(records=len(records), skipped=skipped)


def _element_set_from_omm(fields: object, source: str, fetched_at: datetime) -> ElementSet:
    if not isinstance(fields, Mapping):
        msg = f"expected an object with OMM fields, got {type(fields).__name__}"
        raise TypeError(msg)
    return ElementSet(
        object_name=str(fields["OBJECT_NAME"]),
        norad_id=_as_int(fields["NORAD_CAT_ID"]),
        object_id=str(fields["OBJECT_ID"]),
        epoch=_parse_omm_epoch(str(fields["EPOCH"])),
        mean_motion=_as_float(fields["MEAN_MOTION"]),
        eccentricity=_as_float(fields["ECCENTRICITY"]),
        inclination=_as_float(fields["INCLINATION"]),
        ra_of_asc_node=_as_float(fields["RA_OF_ASC_NODE"]),
        arg_of_pericenter=_as_float(fields["ARG_OF_PERICENTER"]),
        mean_anomaly=_as_float(fields["MEAN_ANOMALY"]),
        ephemeris_type=_as_int(fields["EPHEMERIS_TYPE"]),
        classification_type=str(fields["CLASSIFICATION_TYPE"]),
        element_set_no=_as_int(fields["ELEMENT_SET_NO"]),
        rev_at_epoch=_as_int(fields["REV_AT_EPOCH"]),
        bstar=_as_float(fields["BSTAR"]),
        mean_motion_dot=_as_float(fields["MEAN_MOTION_DOT"]),
        mean_motion_ddot=_as_float(fields["MEAN_MOTION_DDOT"]),
        source=source,
        fetched_at=fetched_at,
    )


def _as_float(value: object) -> float:
    if not isinstance(value, str | int | float):
        msg = f"expected a number, got {value!r}"
        raise TypeError(msg)
    return float(value)


def _as_int(value: object) -> int:
    number = _as_float(value)
    if not number.is_integer():
        msg = f"expected an integer, got {value!r}"
        raise ValueError(msg)
    return int(number)


def _parse_omm_epoch(text: str) -> datetime:
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def parse_tle_text(
    text: str, source: str, fetched_at: datetime
) -> tuple[list[ElementSet], ParseReport]:
    """Parse two-line and three-line element text, including Alpha-5 numbers.

    A line that does not start with ``1 `` or ``2 `` is taken as the name of the
    next record. Records with a bad checksum, wrong length, or disagreeing catalog
    numbers are skipped and described in the report.

    Args:
        text: Element text.
        source: Feed name stored on each record.
        fetched_at: UTC-aware retrieval time stored on each record.

    Returns:
        The parsed records and a report listing what was skipped and why.
    """
    splitter = _TleSplitter()
    for number, line in enumerate(text.splitlines(), start=1):
        if line.strip():
            splitter.feed(number, line.rstrip())
    splitter.finish()
    records: list[ElementSet] = []
    skipped = splitter.skipped
    for raw in splitter.raw_records:
        try:
            records.append(_element_set_from_tle(raw, source, fetched_at))
        except ValueError as error:
            skipped.append(f"file line {raw.line_number}: {error}")
    return records, ParseReport(records=len(records), skipped=skipped)


@dataclass
class _RawTle:
    name: str
    line_number: int
    line1: str
    line2: str


@dataclass
class _TleSplitter:
    """Groups lines into name, line 1, line 2 records and notes stray lines."""

    raw_records: list[_RawTle] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    _name: tuple[int, str] | None = None
    _line1: tuple[int, str, str] | None = None

    def feed(self, number: int, line: str) -> None:
        if line.startswith("1 "):
            self._on_line1(number, line)
        elif line.startswith("2 "):
            self._on_line2(number, line)
        else:
            self._flush_pending()
            self._name = (number, line)

    def finish(self) -> None:
        self._flush_pending()

    def _on_line1(self, number: int, line: str) -> None:
        name = self._name[1].strip().removeprefix("0 ").strip() if self._name else ""
        self._name = None
        self._flush_pending()
        self._line1 = (number, line, name)

    def _on_line2(self, number: int, line: str) -> None:
        if self._line1 is None:
            self._flush_pending()
            self.skipped.append(f"file line {number}: TLE line 2 has no line 1 before it")
            return
        line1_number, line1, name = self._line1
        self._line1 = None
        self.raw_records.append(_RawTle(name, line1_number, line1, line))

    def _flush_pending(self) -> None:
        if self._line1 is not None:
            number = self._line1[0]
            self.skipped.append(f"file line {number}: TLE line 1 has no line 2 after it")
            self._line1 = None
        if self._name is not None:
            number, name = self._name
            self.skipped.append(f"file line {number}: name {name!r} has no element lines")
            self._name = None


def _element_set_from_tle(raw: _RawTle, source: str, fetched_at: datetime) -> ElementSet:
    line1, line2 = raw.line1, raw.line2
    for label, line in (("1", line1), ("2", line2)):
        _check_line(label, line)
    catalog = decode_catalog_number(line1[2:7])
    if decode_catalog_number(line2[2:7]) != catalog:
        msg = f"catalog numbers differ: line 1 has {line1[2:7]!r}, line 2 has {line2[2:7]!r}"
        raise ValueError(msg)
    return ElementSet(
        object_name=raw.name or str(catalog),
        norad_id=catalog,
        object_id=_international_designator(line1[9:17]),
        epoch=_tle_epoch(line1[18:32]),
        mean_motion=float(line2[52:63]),
        eccentricity=float("0." + line2[26:33].strip()),
        inclination=float(line2[8:16]),
        ra_of_asc_node=float(line2[17:25]),
        arg_of_pericenter=float(line2[34:42]),
        mean_anomaly=float(line2[43:51]),
        ephemeris_type=int(line1[62]),
        classification_type=line1[7],
        element_set_no=int(line1[64:68]),
        rev_at_epoch=int(line2[63:68]),
        bstar=_implied_decimal(line1[53:61]),
        mean_motion_dot=float(line1[33:43]),
        mean_motion_ddot=_implied_decimal(line1[44:52]),
        source=source,
        fetched_at=fetched_at,
    )


def _check_line(label: str, line: str) -> None:
    if len(line) != TLE_LINE_LENGTH:
        msg = f"TLE line {label} is {len(line)} characters, expected {TLE_LINE_LENGTH}"
        raise ValueError(msg)
    expected = _tle_checksum(line[:-1])
    if not line[-1].isdigit() or int(line[-1]) != expected:
        msg = f"TLE line {label} checksum mismatch: computed {expected}, line ends {line[-1]!r}"
        raise ValueError(msg)


def _tle_checksum(text: str) -> int:
    return sum(int(c) if c.isdigit() else int(c == "-") for c in text) % 10


def _implied_decimal(field_text: str) -> float:
    """Decode fields such as ``10270-3`` meaning 0.10270e-3."""
    match = _IMPLIED_DECIMAL.fullmatch(field_text.strip())
    if match is None:
        msg = f"invalid implied-decimal field {field_text!r}"
        raise ValueError(msg)
    sign, digits, exponent = match.groups()
    value = int(digits) / 10 ** len(digits) * 10 ** int(exponent)
    return -value if sign == "-" else value


def _international_designator(field_text: str) -> str:
    designator = field_text.strip()
    if not designator:
        return ""
    two_digit_year = int(designator[:2])
    century = 1900 if two_digit_year >= _TLE_YEAR_PIVOT else 2000
    return f"{century + two_digit_year}-{designator[2:]}"


def _tle_epoch(field_text: str) -> datetime:
    two_digit_year = int(field_text[:2])
    century = 1900 if two_digit_year >= _TLE_YEAR_PIVOT else 2000
    start_of_year = datetime(century + two_digit_year, 1, 1, tzinfo=UTC)
    return start_of_year + timedelta(days=float(field_text[2:]) - 1)
