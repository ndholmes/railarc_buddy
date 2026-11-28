"""Tests for filename formatting, collision resolution, and JPEG scanning."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from railarc_buddy.models import EquipmentEntry, PhotoMetadata
from railarc_buddy.naming import (
    build_base_stem,
    format_date_token,
    format_location,
    format_other_equipment,
    list_jpeg_files,
    normalize_reporting_mark,
    parse_existing_filename,
    parse_inexact_date,
    parse_other_equipment,
    resolve_target_path,
)


def test_format_date_token_no_leading_zero() -> None:
    assert format_date_token(date(2021, 10, 7)) == "[7-Oct-2021]"
    assert format_date_token(date(2026, 1, 15)) == "[15-Jan-2026]"
    assert format_date_token(date(2024, 12, 1)) == "[1-Dec-2024]"
    assert format_date_token(date(1987, 8, 1), "month") == "[Aug-1987]"
    assert format_date_token(date(1987, 1, 1), "year") == "[1987]"
    assert format_date_token(None, "unknown") == "[unknown]"


def test_inexact_date_build_and_parse_round_trip() -> None:
    meta_month = PhotoMetadata(
        reporting_mark="DRGW",
        equipment_number="5371",
        city="Pueblo",
        state="CO",
        country="US",
        photo_date=date(1987, 8, 1),
        date_precision="month",
    )
    assert build_base_stem(meta_month) == "DRGW-5371-Pueblo_CO-[Aug-1987]"

    parsed_month = parse_existing_filename(Path("DRGW-5371-Pueblo_CO-[Aug-1987]-000.jpg"))
    assert parsed_month is not None
    assert parsed_month.photo_date == date(1987, 8, 1)
    assert parsed_month.date_precision == "month"

    meta_year = PhotoMetadata(
        reporting_mark="DRGW",
        equipment_number="5371",
        city="Pueblo",
        state="CO",
        country="US",
        photo_date=date(1987, 1, 1),
        date_precision="year",
    )
    assert build_base_stem(meta_year) == "DRGW-5371-Pueblo_CO-[1987]"

    parsed_year = parse_existing_filename(Path("DRGW-5371-Pueblo_CO-[1987]-002.jpg"))
    assert parsed_year is not None
    assert parsed_year.photo_date == date(1987, 1, 1)
    assert parsed_year.date_precision == "year"

    meta_unknown = PhotoMetadata(
        reporting_mark="DRGW",
        equipment_number="5371",
        city="Pueblo",
        state="CO",
        country="US",
        photo_date=None,
        date_precision="unknown",
    )
    assert build_base_stem(meta_unknown) == "DRGW-5371-Pueblo_CO-[unknown]"

    parsed_unknown = parse_existing_filename(Path("DRGW-5371-Pueblo_CO-[unknown]-000.jpg"))
    assert parsed_unknown is not None
    assert parsed_unknown.photo_date is None
    assert parsed_unknown.date_precision == "unknown"


def test_parse_inexact_date_flexible_inputs() -> None:
    assert parse_inexact_date("Aug-1987", "month") == date(1987, 8, 1)
    assert parse_inexact_date("aug 1987", "month") == date(1987, 8, 1)
    assert parse_inexact_date("August 1987", "month") == date(1987, 8, 1)
    assert parse_inexact_date("Aug1987", "month") == date(1987, 8, 1)
    assert parse_inexact_date("8/1987", "month") == date(1987, 8, 1)
    assert parse_inexact_date("08-1987", "month") == date(1987, 8, 1)
    assert parse_inexact_date("1987-08", "month") == date(1987, 8, 1)
    assert parse_inexact_date("1987 Sept", "month") == date(1987, 9, 1)
    assert parse_inexact_date("not-a-date", "month") is None
    assert parse_inexact_date("13/1987", "month") is None

    assert parse_inexact_date("1987", "year") == date(1987, 1, 1)
    assert parse_inexact_date("87", "year") is None
    assert parse_inexact_date("Aug-1987", "year") is None


def test_exact_target_format_example(tmp_path: Path) -> None:
    src = tmp_path / "IMG_0042.JPEG"
    src.write_bytes(b"fake")

    meta = PhotoMetadata(
        reporting_mark="bnsf",
        equipment_number="1234",
        city="Omaha",
        state="NE",
        country="US",
        photo_date=date(2021, 10, 7),
    )
    target = resolve_target_path(tmp_path, meta, current_path=src)
    assert target is not None
    assert target.name == "BNSF-1234-Omaha_NE-[7-Oct-2021]-000.jpg"


def test_sequence_increments_on_collision(tmp_path: Path) -> None:
    (tmp_path / "BNSF-1234-Omaha_NE-[7-Oct-2021]-000.jpg").write_bytes(b"a")
    (tmp_path / "BNSF-1234-Omaha_NE-[7-Oct-2021]-001.JPG").write_bytes(b"b")
    current = tmp_path / "DSC_9001.JPG"
    current.write_bytes(b"c")

    meta = PhotoMetadata(
        reporting_mark="BNSF",
        equipment_number="1234",
        city="Omaha",
        state="NE",
        country="US",
        photo_date=date(2021, 10, 7),
    )
    target = resolve_target_path(tmp_path, meta, current_path=current)
    assert target is not None
    assert target.name == "BNSF-1234-Omaha_NE-[7-Oct-2021]-002.jpg"


def test_existing_file_keeps_own_sequence_slot(tmp_path: Path) -> None:
    already = tmp_path / "BNSF-1234-Omaha_NE-[7-Oct-2021]-000.JPEG"
    already.write_bytes(b"a")

    meta = PhotoMetadata(
        reporting_mark="BNSF",
        equipment_number="1234",
        city="Omaha",
        state="NE",
        country="US",
        photo_date=date(2021, 10, 7),
    )
    target = resolve_target_path(tmp_path, meta, current_path=already)
    assert target is not None
    # Normalizes .JPEG -> .jpg without bumping -000 to -001
    assert target.name == "BNSF-1234-Omaha_NE-[7-Oct-2021]-000.jpg"


def test_location_formatting_us_canada_and_international() -> None:
    # US & Canada: state/province abbreviation only (no country code)
    assert format_location("Omaha", "NE", "US") == "Omaha_NE"
    assert format_location("Omaha", "Nebraska", "US") == "Omaha_NE"
    assert format_location("Council Bluffs", "IA", "US") == "Council_Bluffs_IA"
    assert format_location("Winnipeg", "MB", "CA") == "Winnipeg_MB"
    assert format_location("Toronto", "Ontario", "CA") == "Toronto_ON"
    assert format_location("Omaha", "NE", "") == "Omaha_NE"

    # All other countries: 2-character ISO 3166 country code only (no state/region)
    assert format_location("Munich", "Bavaria", "DE") == "Munich_DE"
    assert format_location("York", "England", "GB") == "York_GB"
    assert format_location("Monterrey", "Nuevo Leon", "MX") == "Monterrey_MX"
    assert format_location("Sydney", "New South Wales", "AU") == "Sydney_AU"


def test_normalize_reporting_mark_letters_only_max_four_upper() -> None:
    assert normalize_reporting_mark("bnsf") == "BNSF"
    assert normalize_reporting_mark("union") == "UNIO"
    assert normalize_reporting_mark("up 123!") == "UP"
    assert normalize_reporting_mark("cSxT99") == "CSXT"


def test_parse_and_format_other_equipment() -> None:
    entries, invalid = parse_other_equipment("sp 8241, TTX-154209; SP 8241, bnsf 7001")
    assert invalid == []
    assert entries == [
        EquipmentEntry("SP", "8241"),
        EquipmentEntry("TTX", "154209"),
        EquipmentEntry("BNSF", "7001"),
    ]
    assert format_other_equipment(entries) == "SP 8241, TTX 154209, BNSF 7001"

    entries2, invalid2 = parse_other_equipment("UP 844, BADTOKEN, 12345")
    assert entries2 == [EquipmentEntry("UP", "844")]
    assert invalid2 == ["BADTOKEN", "12345"]


def test_build_base_stem_sanitizes_invalid_chars() -> None:
    meta = PhotoMetadata(
        reporting_mark="up / ",
        equipment_number=" 844 ",
        city="Cheyenne?",
        state="WY",
        country="US",
        photo_date=date(2023, 5, 2),
    )
    assert build_base_stem(meta) == "UP-844-Cheyenne_WY-[2-May-2023]"


def test_list_jpeg_files_case_insensitive_and_natural_sort(tmp_path: Path) -> None:
    for name in ("img_10.JPG", "img_2.jpeg", "img_1.jpg", "notes.txt", "raw.cr3", "img_3.JPEG"):
        (tmp_path / name).write_bytes(b"x")

    found = [p.name for p in list_jpeg_files(tmp_path)]
    assert found == ["img_1.jpg", "img_2.jpeg", "img_3.JPEG", "img_10.JPG"]


def test_parse_existing_filename_round_trip() -> None:
    p = Path("BNSF-1234-Council_Bluffs_IA-[7-Oct-2021]-003.jpg")
    parsed = parse_existing_filename(p)
    assert parsed is not None
    assert parsed.reporting_mark == "BNSF"
    assert parsed.equipment_number == "1234"
    assert parsed.city == "Council Bluffs"
    assert parsed.state == "IA"
    assert parsed.country == "US"
    assert parsed.photo_date == date(2021, 10, 7)

    p_ca = Path("CN-2901-Toronto_ON-[14-Feb-2024]-000.jpg")
    parsed_ca = parse_existing_filename(p_ca)
    assert parsed_ca is not None
    assert parsed_ca.city == "Toronto"
    assert parsed_ca.state == "ON"
    assert parsed_ca.country == "CA"

    p_intl = Path("DB-101001-York_GB-[14-Feb-2024]-000.jpg")
    parsed_intl = parse_existing_filename(p_intl)
    assert parsed_intl is not None
    assert parsed_intl.city == "York"
    assert parsed_intl.state == ""
    assert parsed_intl.country == "GB"

    assert parse_existing_filename(Path("IMG_1234.JPG")) is None
