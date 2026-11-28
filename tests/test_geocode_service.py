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
