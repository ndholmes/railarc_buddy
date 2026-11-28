"""Tests for reverse geocoding, region abbreviation, and Gemini response parsing."""

from __future__ import annotations

import pytest

from railarc_buddy.gemini_service import (
    AVAILABLE_GEMINI_MODELS,
    DEFAULT_GEMINI_MODEL,
    GeminiConfigError,
    _parse_response_json,
    detect_reporting_marks,
    normalize_model_name,
)
from railarc_buddy.geocode_service import reverse_geocode
from railarc_buddy.models import EquipmentEntry
from railarc_buddy.regions import abbreviate_region


def test_abbreviate_region() -> None:
    assert abbreviate_region("Nebraska", "US") == "NE"
    assert abbreviate_region("Ontario", "CA") == "ON"
    assert abbreviate_region("Québec", "CA") == "QC"
    assert abbreviate_region("ne", "US") == "NE"
    assert abbreviate_region("Bavaria", "DE") == "Bavaria"


def test_reverse_geocode_omaha_and_toronto() -> None:
    omaha = reverse_geocode(41.2565, -95.9345)
    assert omaha is not None
    assert omaha.city == "Omaha"
    assert omaha.state == "NE"
    assert omaha.country == "US"

    toronto = reverse_geocode(43.6532, -79.3832)
    assert toronto is not None
    assert toronto.city == "Toronto"
    assert toronto.state == "ON"
    assert toronto.country == "CA"


def test_gemini_parse_response_json() -> None:
    raw = """```json
    {
      "reporting_mark": "bnsf ",
      "equipment_number": "1234",
      "other_equipment": [
        {"reporting_mark": "bnsf", "equipment_number": "1234"},
        {"reporting_mark": "sp", "equipment_number": "8241"},
        {"reporting_mark": "ttx", "equipment_number": "154209"}
      ],
      "confidence": "high",
      "notes": "Clear cab side lettering."
    }
    ```"""
    parsed = _parse_response_json(raw)
    assert parsed.reporting_mark == "BNSF"
    assert parsed.equipment_number == "1234"
    assert parsed.other_equipment == [
        EquipmentEntry("SP", "8241"),
        EquipmentEntry("TTX", "154209"),
    ]
    assert parsed.confidence == "high"
    assert "cab side" in parsed.notes


def test_gemini_missing_key_raises_config_error(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    img = tmp_path / "test.jpg"
    img.write_bytes(b"not-used")

    with pytest.raises(GeminiConfigError):
        detect_reporting_marks(img, api_key="")


def test_gemini_model_defaults_and_legacy_upgrade() -> None:
    assert DEFAULT_GEMINI_MODEL == "gemini-3.8-flash"
    assert AVAILABLE_GEMINI_MODELS[0] == "gemini-3.8-flash"
    assert normalize_model_name("") == "gemini-3.8-flash"
    assert normalize_model_name("gemini-2.5-flash") == "gemini-3.8-flash"
    assert normalize_model_name("gemini-2.0-flash") == "gemini-3.8-flash"
    assert normalize_model_name("gemini-4-hydrogen") == "gemini-4-hydrogen"


def test_gemini_timing_formatting_and_report() -> None:
    from railarc_buddy.gemini_service import (
        format_timing_brief,
        format_timing_detail,
        format_timing_report,
    )
    from railarc_buddy.models import GeminiTiming, GeminiTimingEntry

    t = GeminiTiming(
        model="gemini-3.8-flash",
        import_ms=12.0,
        prep_ms=180.0,
        client_ms=8.0,
        api_ms=7420.0,
        parse_ms=1.5,
        total_ms=7621.5,
        orig_width=6000,
        orig_height=4000,
        upload_width=2048,
        upload_height=1365,
        upload_bytes=312 * 1024,
        prompt_tokens=1150,
        thoughts_tokens=840,
        output_tokens=48,
        total_tokens=2038,
        traffic_type="ON_DEMAND",
    )

    brief = format_timing_brief(t)
    assert "7.62s" in brief
    assert "prep 0.18s" in brief
    assert "API 7.42s" in brief
    assert "think 840 tok" in brief

    detail = format_timing_detail(t)
    assert "6000x4000 -> 2048x1365" in detail
    assert "312 KB" in detail
    assert "thoughts=840" in detail
    assert "ON_DEMAND" in detail

    report = format_timing_report(
        [
            GeminiTimingEntry(
                timestamp="20:15:00",
                filename="IMG_001.jpg",
                trigger="manual",
                model="gemini-3.8-flash",
                status="ok",
                wall_ms=7650.0,
                timing=t,
            )
        ],
        configured_model="gemini-3.8-flash",
    )
    assert "Gemini Timing Report" in report
    assert "IMG_001.jpg" in report
    assert "api=7.42s" in report
    assert "think=840" in report
    assert "Think:  avg=840 tok" in report
