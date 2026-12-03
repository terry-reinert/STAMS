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
