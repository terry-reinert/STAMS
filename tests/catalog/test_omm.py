import csv
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from sgp4 import omm
from sgp4.api import Satrec

from stams.catalog.models import ElementSet
from stams.catalog.omm import (
    decode_catalog_number,
    encode_catalog_number,
    parse_omm_csv,
    parse_omm_json,
    parse_tle_text,
)

FIXTURES = Path(__file__).parent.parent / "fixtures"
FETCHED_AT = datetime(2026, 12, 3, 8, 0, tzinfo=UTC)


def _csv_records() -> list[ElementSet]:
    text = (FIXTURES / "celestrak_amateur_sample.csv").read_text()
    records, report = parse_omm_csv(text, "celestrak", FETCHED_AT)
    assert report.skipped == []
    return records


def _tle_lines() -> list[str]:
    return (FIXTURES / "nasabare_sample.txt").read_text().splitlines()


def _tle_text_with_line(index: int, replacement: str) -> str:
    lines = _tle_lines()
    lines[index] = replacement
    return "\n".join(lines) + "\n"


def test_csv_parses_six_digit_catalog_number() -> None:
    records = _csv_records()
    assert len(records) == 6
    assert 100465 in {r.norad_id for r in records}


def test_csv_epoch_is_utc_aware() -> None:
    iss = next(r for r in _csv_records() if r.norad_id == 25544)
    assert iss.epoch == datetime(2026, 12, 1, 12, 25, 40, 104192, tzinfo=UTC)
    assert iss.epoch.utcoffset() == timedelta(0)


def test_csv_sets_source_and_fetched_at() -> None:
    record = _csv_records()[0]
    assert record.source == "celestrak"
    assert record.fetched_at == FETCHED_AT


def test_json_matches_csv() -> None:
    text = (FIXTURES / "celestrak_amateur_sample.json").read_text()
    records, report = parse_omm_json(text, "celestrak", FETCHED_AT)
    assert report.skipped == []
    assert report.records == 6
    assert records == _csv_records()


def test_csv_skips_row_with_missing_field_and_reports() -> None:
    lines = (FIXTURES / "celestrak_amateur_sample.csv").read_text().splitlines()
    lines[2] = lines[2].replace("12.53607254", "not-a-number")
    records, report = parse_omm_csv("\n".join(lines) + "\n", "celestrak", FETCHED_AT)
    assert len(records) == 5
    assert report.records == 5
    assert len(report.skipped) == 1
    assert "row 2" in report.skipped[0]


def test_json_skips_record_with_missing_key_and_reports() -> None:
    text = '[{"OBJECT_NAME": "X"}]'
    records, report = parse_omm_json(text, "celestrak", FETCHED_AT)
    assert records == []
    assert "record 1" in report.skipped[0]


def test_json_rejects_non_array_document() -> None:
    with pytest.raises(ValueError, match="array"):
        parse_omm_json('{"OBJECT_NAME": "X"}', "celestrak", FETCHED_AT)


def test_tle_alpha5_decodes_to_100465() -> None:
    records, report = parse_tle_text("\n".join(_tle_lines()), "nasabare", FETCHED_AT)
    assert report.skipped == []
    assert report.records == 3
    stams_sat = next(r for r in records if r.norad_id == 100465)
    assert stams_sat.object_name == "STAMS-SAT"
    assert stams_sat.object_id == "2026-045A"


def test_tle_classic_five_digit() -> None:
    records, _ = parse_tle_text("\n".join(_tle_lines()), "nasabare", FETCHED_AT)
    iss = next(r for r in records if r.norad_id == 25544)
    csv_iss = next(r for r in _csv_records() if r.norad_id == 25544)
    assert iss.object_name == "ISS (ZARYA)"
    assert iss.object_id == "1998-067A"
    assert iss.mean_motion == pytest.approx(csv_iss.mean_motion)
    assert iss.eccentricity == pytest.approx(csv_iss.eccentricity)
    assert iss.inclination == pytest.approx(csv_iss.inclination)
    assert iss.bstar == pytest.approx(csv_iss.bstar)
    assert iss.mean_motion_dot == pytest.approx(csv_iss.mean_motion_dot)
    assert iss.rev_at_epoch == csv_iss.rev_at_epoch
    assert iss.element_set_no == csv_iss.element_set_no
    assert abs(iss.epoch - csv_iss.epoch) < timedelta(milliseconds=1)
    assert iss.epoch.tzinfo == UTC


def test_tle_two_line_records_get_placeholder_name() -> None:
    lines = _tle_lines()
    records, report = parse_tle_text("\n".join(lines[1:3]), "nasabare", FETCHED_AT)
    assert report.skipped == []
    assert records[0].norad_id == 25544
    assert records[0].object_name == "25544"


def test_tle_epoch_two_digit_year_pivot() -> None:
    line1 = _tle_lines()[1]
    old_epoch = line1[:18] + "99001.50000000" + line1[32:68]
    old_line = old_epoch + str(_checksum(old_epoch))
    text = _tle_text_with_line(1, old_line)
    records, _ = parse_tle_text(text, "nasabare", FETCHED_AT)
    iss = next(r for r in records if r.norad_id == 25544)
    assert iss.epoch == datetime(1999, 1, 1, 12, 0, tzinfo=UTC)


def _checksum(line: str) -> int:
    return sum(int(c) if c.isdigit() else (c == "-") for c in line) % 10


def test_tle_skips_bad_checksum_line_and_reports() -> None:
    line1 = _tle_lines()[1]
    broken = line1[:-1] + str((int(line1[-1]) + 1) % 10)
    records, report = parse_tle_text(_tle_text_with_line(1, broken), "nasabare", FETCHED_AT)
    assert {r.norad_id for r in records} == {27607, 100465}
    assert report.records == 2
    assert len(report.skipped) == 1
    assert "line 2" in report.skipped[0]
    assert "checksum" in report.skipped[0]


def test_tle_skips_record_with_mismatched_catalog_numbers() -> None:
    line2 = _tle_lines()[2]
    other = line2[:2] + "25545" + line2[7:68]
    mismatched = other + str(_checksum(other))
    records, report = parse_tle_text(_tle_text_with_line(2, mismatched), "nasabare", FETCHED_AT)
    assert 25544 not in {r.norad_id for r in records}
    assert len(report.skipped) == 1
    assert "catalog" in report.skipped[0]


def test_tle_skips_orphan_line_and_continues() -> None:
    text = "this is not a tle\n" + "\n".join(_tle_lines()) + "\n"
    records, report = parse_tle_text(text, "nasabare", FETCHED_AT)
    assert len(records) == 3
    assert len(report.skipped) == 1


def test_tle_empty_text_yields_nothing() -> None:
    records, report = parse_tle_text("\n\n", "nasabare", FETCHED_AT)
    assert records == []
    assert report.records == 0
    assert report.skipped == []


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ("25544", 25544),
        ("00000", 0),
        (" 7530", 7530),
        ("7530", 7530),
        ("1", 1),
        ("A0465", 100465),
        (" A0465 ", 100465),
        ("Z9999", 339999),
    ],
)
def test_decode_catalog_number(field: str, expected: int) -> None:
    assert decode_catalog_number(field) == expected


@pytest.mark.parametrize("field", ["I0001", "O0001", "a0465", "", "123456", "A04x5", "AB465"])
def test_decode_catalog_number_rejects_invalid(field: str) -> None:
    with pytest.raises(ValueError, match="catalog"):
        decode_catalog_number(field)


def test_alpha5_letter_boundaries() -> None:
    assert encode_catalog_number(180000) == "J0000"
    assert encode_catalog_number(170000) == "H0000"
    assert encode_catalog_number(220000) == "N0000"
    assert encode_catalog_number(230000) == "P0000"
    assert encode_catalog_number(99999) == "99999"
    assert encode_catalog_number(100000) == "A0000"
    assert encode_catalog_number(339999) == "Z9999"
    assert encode_catalog_number(0) == "00000"


@pytest.mark.parametrize("norad_id", [-1, 340000])
def test_encode_catalog_number_rejects_out_of_range(norad_id: int) -> None:
    with pytest.raises(ValueError, match="catalog"):
        encode_catalog_number(norad_id)


@given(st.integers(min_value=0, max_value=339999))
def test_alpha5_round_trip(norad_id: int) -> None:
    assert decode_catalog_number(encode_catalog_number(norad_id)) == norad_id


def test_to_omm_dict_initializes_satrec() -> None:
    record = next(r for r in _csv_records() if r.norad_id == 100465)
    fields = record.to_omm_dict()
    assert all(isinstance(v, str) for v in fields.values())
    assert fields["NORAD_CAT_ID"] == "100465"
    assert fields["EPOCH"] == "2026-12-01T18:30:32.399712"
    satrec = Satrec()
    omm.initialize(satrec, fields)
    assert satrec.satnum == 100465


def _make_tle_lines(catalog_field: str) -> tuple[str, str]:
    """Return ISS-like element lines with the catalog field swapped and checksums fixed."""
    base1, base2 = _tle_lines()[1], _tle_lines()[2]
    body1 = base1[:2] + catalog_field + base1[7:68]
    body2 = base2[:2] + catalog_field + base2[7:68]
    return body1 + str(_checksum(body1)), body2 + str(_checksum(body2))


def test_tle_space_padded_catalog_number() -> None:
    line1, line2 = _make_tle_lines(" 7530")
    assert line1.startswith("1  7530U")
    records, report = parse_tle_text(f"AO-7\n{line1}\n{line2}\n", "nasabare", FETCHED_AT)
    assert report.skipped == []
    assert records[0].norad_id == 7530


def test_tle_zero_prefixed_name_is_stripped() -> None:
    lines = _tle_lines()
    text = "\n".join(["0 ISS (ZARYA)", *lines[1:3]])
    records, _ = parse_tle_text(text, "nasabare", FETCHED_AT)
    assert records[0].object_name == "ISS (ZARYA)"


def test_tle_crlf_line_endings() -> None:
    text = "\r\n".join(_tle_lines()) + "\r\n"
    records, report = parse_tle_text(text, "nasabare", FETCHED_AT)
    assert report.skipped == []
    assert [r.norad_id for r in records] == [25544, 27607, 100465]
    assert records[0].object_name == "ISS (ZARYA)"


def test_tle_name_trailing_whitespace_is_trimmed() -> None:
    lines = _tle_lines()
    lines[0] = "ISS (ZARYA)      "
    records, _ = parse_tle_text("\n".join(lines), "nasabare", FETCHED_AT)
    assert records[0].object_name == "ISS (ZARYA)"


def test_tle_line_1_without_line_2_is_skipped_and_reported() -> None:
    lines = _tle_lines()
    del lines[2]
    records, report = parse_tle_text("\n".join(lines), "nasabare", FETCHED_AT)
    assert {r.norad_id for r in records} == {27607, 100465}
    assert len(report.skipped) == 1
    assert "no line 2" in report.skipped[0]


def test_tle_trailing_line_1_at_end_of_text_is_reported() -> None:
    lines = _tle_lines()[:2]
    records, report = parse_tle_text("\n".join(lines), "nasabare", FETCHED_AT)
    assert records == []
    assert len(report.skipped) == 1


_COLUMN_TLE_DEFAULTS = {
    "classification": "U",
    "designator": "98067A",
    "epoch": "25001.50000000",
    "mean_motion_dot": "-.00002182",
    "mean_motion_ddot": "-11606-4",
    "bstar": "-12345-3",
    "element_set_no": "1234",
    "inclination": "144.1234",
    "raan": "359.9876",
    "eccentricity": "0006703",
    "arg_of_pericenter": "270.5555",
    "mean_anomaly": "180.1234",
    "mean_motion": "15.50103472",
    "revolutions": "54321",
}


def _column_tle(**overrides: str) -> tuple[str, str]:
    """Build element lines from fixed-width fields with valid checksums."""
    f = {**_COLUMN_TLE_DEFAULTS, **overrides}
    line1 = (
        f"1 25544{f['classification']} {f['designator']:<8} {f['epoch']:<14} "
        f"{f['mean_motion_dot']:>10} {f['mean_motion_ddot']:>8} {f['bstar']:>8} 0 "
        f"{f['element_set_no']:>4}"
    )
    line2 = (
        f"2 25544 {f['inclination']:>8} {f['raan']:>8} {f['eccentricity']} "
        f"{f['arg_of_pericenter']:>8} {f['mean_anomaly']:>8} {f['mean_motion']:>11}"
        f"{f['revolutions']:>5}"
    )
    return line1 + str(_checksum(line1)), line2 + str(_checksum(line2))


def _parse_column_tle(**fields: str) -> ElementSet:
    line1, line2 = _column_tle(**fields)
    records, report = parse_tle_text(f"{line1}\n{line2}\n", "nasabare", FETCHED_AT)
    assert report.skipped == []
    return records[0]


def test_tle_every_field_is_read_from_its_columns() -> None:
    record = _parse_column_tle(classification="S")
    assert record.classification_type == "S"
    assert record.object_id == "1998-067A"
    assert record.epoch == datetime(2025, 1, 1, 12, 0, tzinfo=UTC)
    assert record.mean_motion_dot == -0.00002182
    assert record.mean_motion_ddot == pytest.approx(-0.11606e-4)
    assert record.bstar == pytest.approx(-0.12345e-3)
    assert record.ephemeris_type == 0
    assert record.element_set_no == 1234
    assert record.inclination == 144.1234
    assert record.ra_of_asc_node == 359.9876
    assert record.eccentricity == 0.0006703
    assert record.arg_of_pericenter == 270.5555
    assert record.mean_anomaly == 180.1234
    assert record.mean_motion == 15.50103472
    assert record.rev_at_epoch == 54321


def test_tle_positive_implied_decimal_fields_stay_positive() -> None:
    record = _parse_column_tle(mean_motion_ddot=" 11606-4", bstar=" 12345-3")
    assert record.mean_motion_ddot == pytest.approx(0.11606e-4)
    assert record.bstar == pytest.approx(0.12345e-3)


@pytest.mark.parametrize(
    ("two_digits", "year"), [("56", 2056), ("57", 1957), ("58", 1958), ("00", 2000)]
)
def test_tle_two_digit_years_pivot_at_57(two_digits: str, year: int) -> None:
    record = _parse_column_tle(designator=f"{two_digits}001A", epoch=f"{two_digits}001.00000000")
    assert record.object_id == f"{year}-001A"
    assert record.epoch == datetime(year, 1, 1, tzinfo=UTC)


def test_tle_blank_international_designator_is_empty() -> None:
    assert _parse_column_tle(designator="").object_id == ""


def test_tle_trailing_spaces_after_checksum_are_ignored() -> None:
    line1, line2 = _column_tle()
    records, report = parse_tle_text(f"{line1}   \n{line2}  \n", "nasabare", FETCHED_AT)
    assert report.skipped == []
    assert records[0].norad_id == 25544


def test_tle_wrong_length_line_is_reported_by_label_and_length() -> None:
    line1, line2 = _column_tle()
    _, report = parse_tle_text(f"{line1}\n{line2[:-1]}\n", "nasabare", FETCHED_AT)
    assert report.skipped == ["file line 1: TLE line 2 is 68 characters, expected 69"]


def test_tle_non_digit_checksum_is_reported() -> None:
    line1, line2 = _column_tle()
    _, report = parse_tle_text(f"{line1[:-1]}X\n{line2}\n", "nasabare", FETCHED_AT)
    expected = _checksum(line1[:-1])
    assert report.skipped == [
        f"file line 1: TLE line 1 checksum mismatch: computed {expected}, line ends 'X'"
    ]


def test_tle_wrong_checksum_on_line_2_is_reported() -> None:
    line1, line2 = _column_tle()
    wrong = (int(line2[-1]) + 1) % 10
    _, report = parse_tle_text(f"{line1}\n{line2[:-1]}{wrong}\n", "nasabare", FETCHED_AT)
    assert report.skipped == [
        f"file line 1: TLE line 2 checksum mismatch: computed {line2[-1]}, line ends '{wrong}'"
    ]


def test_tle_mismatched_catalog_numbers_are_quoted_in_the_report() -> None:
    line1, line2 = _column_tle()
    other = line2[:2] + "25545" + line2[7:68]
    _, report = parse_tle_text(f"{line1}\n{other}{_checksum(other)}\n", "nasabare", FETCHED_AT)
    assert report.skipped == [
        "file line 1: catalog numbers differ: line 1 has '25544', line 2 has '25545'"
    ]


def test_tle_orphan_line_2_is_reported_with_its_line_number() -> None:
    _, line2 = _column_tle()
    _, report = parse_tle_text(f"\n{line2}\n", "nasabare", FETCHED_AT)
    assert report.skipped == ["file line 2: TLE line 2 has no line 1 before it"]


def test_tle_orphan_line_1_is_reported_with_its_line_number() -> None:
    line1, _ = _column_tle()
    _, report = parse_tle_text(f"NAME\n{line1}\n", "nasabare", FETCHED_AT)
    assert report.skipped == ["file line 2: TLE line 1 has no line 2 after it"]


def test_tle_name_before_orphan_line_2_is_reported_once() -> None:
    _, line2 = _column_tle()
    _, report = parse_tle_text(f"NAME\n{line2}\n", "nasabare", FETCHED_AT)
    assert report.skipped == [
        "file line 1: name 'NAME' has no element lines",
        "file line 2: TLE line 2 has no line 1 before it",
    ]


def test_alpha5_unknown_letter_is_named_in_the_error() -> None:
    with pytest.raises(ValueError, match=r"'I' is not an Alpha-5 letter"):
        decode_catalog_number("I0001")


def _csv_row(**overrides: str | float | list[int]) -> dict[str, object]:
    text = (FIXTURES / "celestrak_amateur_sample.csv").read_text()
    row: dict[str, object] = dict(next(csv.DictReader(io.StringIO(text))))
    row.update(overrides)
    return row


def test_json_object_id_is_kept() -> None:
    records, _ = parse_omm_json(json.dumps([_csv_row()]), "amsat", FETCHED_AT)
    assert records[0].object_id == "1998-067A"


def test_json_non_object_entry_is_reported_with_its_type() -> None:
    _, report = parse_omm_json("[1]", "amsat", FETCHED_AT)
    assert report.skipped == ["record 1: expected an object with OMM fields, got int"]


def test_json_non_numeric_value_is_reported() -> None:
    document = json.dumps([_csv_row(MEAN_MOTION=[1])])
    _, report = parse_omm_json(document, "amsat", FETCHED_AT)
    assert report.skipped == ["record 1: expected a number, got [1]"]


def test_json_fractional_integer_field_is_reported() -> None:
    document = json.dumps([_csv_row(NORAD_CAT_ID=25544.5)])
    _, report = parse_omm_json(document, "amsat", FETCHED_AT)
    assert report.skipped == ["record 1: expected an integer, got 25544.5"]


def test_omm_epoch_with_offset_is_converted_to_utc() -> None:
    document = json.dumps([_csv_row(EPOCH="2026-12-01T14:00:00+02:00")])
    records, _ = parse_omm_json(document, "amsat", FETCHED_AT)
    assert records[0].epoch.utcoffset() == timedelta(0)
    assert records[0].epoch.hour == 12


def test_tle_malformed_implied_decimal_field_is_reported() -> None:
    line1, line2 = _column_tle(bstar="ABCDEFGH")
    _, report = parse_tle_text(f"{line1}\n{line2}\n", "nasabare", FETCHED_AT)
    assert report.skipped == ["file line 1: invalid implied-decimal field 'ABCDEFGH'"]
