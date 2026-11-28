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
    assert AVAILABLE_GEMINI_MODELS == ("gemini-3.8-flash", "gemini-4-hydrogen")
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


def test_gemini_thinking_level_config_and_schema(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    from PIL import Image
    from google import genai
    from google.genai import types
    from railarc_buddy.gemini_service import (
        DEFAULT_GEMINI_THINKING_LEVEL,
        normalize_thinking_level,
    )

    assert DEFAULT_GEMINI_THINKING_LEVEL == "low"
    assert normalize_thinking_level("") == "low"
    assert normalize_thinking_level("LOW") == "low"
    assert normalize_thinking_level("MEDIUM") == "medium"
    assert normalize_thinking_level("minimal") == "low"
    assert normalize_thinking_level("default") == "default"
    assert normalize_thinking_level("bogus") == "low"

    img = tmp_path / "loco.jpg"
    Image.new("RGB", (640, 480), color=(100, 120, 140)).save(img, format="JPEG")

    captured_configs: list[types.GenerateContentConfig] = []

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            captured_configs.append(config)
            return SimpleNamespace(
                text='{"reporting_mark":"BNSF","equipment_number":"7777","other_equipment":[],"confidence":"high","notes":"clear"}',
                usage_metadata=SimpleNamespace(
                    prompt_token_count=900,
                    thoughts_token_count=16,
                    candidates_token_count=32,
                    total_token_count=948,
                    traffic_type="ON_DEMAND",
                ),
            )

    class _FakeClient:
        def __init__(self, **kwargs) -> None:
            self.models = _FakeModels()

        def close(self) -> None:
            pass

    monkeypatch.setattr(genai, "Client", _FakeClient)

    res_low = detect_reporting_marks(img, api_key="k", thinking_level="low")
    assert res_low.reporting_mark == "BNSF"
    assert res_low.equipment_number == "7777"
    assert res_low.timing is not None
    assert res_low.timing.thinking_level == "low"
    assert res_low.timing.thoughts_tokens == 16
    cfg_low = captured_configs[-1]
    assert cfg_low.system_instruction
    assert cfg_low.response_json_schema is not None
    assert cfg_low.thinking_config is not None
    assert cfg_low.thinking_config.thinking_level == types.ThinkingLevel.LOW

    res_def = detect_reporting_marks(img, api_key="k", thinking_level="default")
    assert res_def.timing is not None
    assert res_def.timing.thinking_level == "default"
    cfg_def = captured_configs[-1]
    assert cfg_def.thinking_config is None


def test_gemini_persistent_client_reused_and_reset(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    from PIL import Image
    from google import genai
    from railarc_buddy.gemini_service import close_shared_client

    img = tmp_path / "loco.jpg"
    Image.new("RGB", (320, 240), color=(80, 90, 100)).save(img, format="JPEG")

    created: list[object] = []
    closed: list[object] = []

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(
                text='{"reporting_mark":"UP","equipment_number":"844","other_equipment":[],"confidence":"high","notes":""}',
                usage_metadata=None,
            )

    class _FakeClient:
        def __init__(self, **kwargs) -> None:
            self.kwargs = kwargs
            self.models = _FakeModels()
            created.append(self)

        def close(self) -> None:
            closed.append(self)

    monkeypatch.setattr(genai, "Client", _FakeClient)
    close_shared_client()
    try:
        # First call creates a client; second call with same key reuses it without closing
        r1 = detect_reporting_marks(img, api_key="key-1")
        r2 = detect_reporting_marks(img, api_key="key-1")
        assert len(created) == 1
        assert closed == []
        assert r1.timing is not None and r1.timing.client_reused is False
        assert r2.timing is not None and r2.timing.client_reused is True

        # Switching API key replaces and closes the old client
        r3 = detect_reporting_marks(img, api_key="key-2")
        assert len(created) == 2
        assert closed == [created[0]]
        assert r3.timing is not None and r3.timing.client_reused is False

        # Explicit shutdown closes the active client and next call creates a new one
        close_shared_client()
        assert closed == [created[0], created[1]]
        r4 = detect_reporting_marks(img, api_key="key-2")
        assert len(created) == 3
        assert r4.timing is not None and r4.timing.client_reused is False
    finally:
        close_shared_client()


def test_gemini_configurable_max_image_dimension(tmp_path, monkeypatch) -> None:
    from types import SimpleNamespace
    from PIL import Image
    from google import genai
    from railarc_buddy.gemini_service import (
        DEFAULT_GEMINI_MAX_IMAGE_DIM,
        close_shared_client,
        normalize_max_image_dimension,
    )

    assert DEFAULT_GEMINI_MAX_IMAGE_DIM == 2048
    assert normalize_max_image_dimension(None) == 2048
    assert normalize_max_image_dimension(512) == 1024
    assert normalize_max_image_dimension(1024) == 1024
    assert normalize_max_image_dimension(1536) == 1536
    assert normalize_max_image_dimension(4096) == 2048

    img = tmp_path / "big.jpg"
    Image.new("RGB", (3000, 2000), color=(90, 110, 130)).save(img, format="JPEG")

    class _FakeModels:
        def generate_content(self, *, model, contents, config):
            return SimpleNamespace(
                text='{"reporting_mark":"BNSF","equipment_number":"1234","other_equipment":[],"confidence":"high","notes":""}',
                usage_metadata=None,
            )

    class _FakeClient:
        def __init__(self, **kwargs) -> None:
            self.models = _FakeModels()

        def close(self) -> None:
            pass

    monkeypatch.setattr(genai, "Client", _FakeClient)
    close_shared_client()
    try:
        r_default = detect_reporting_marks(img, api_key="k")
        assert r_default.timing is not None
        assert r_default.timing.orig_width == 3000
        assert r_default.timing.upload_width == 2048

        r_small = detect_reporting_marks(img, api_key="k", max_image_dimension=1024)
        assert r_small.timing is not None
        assert r_small.timing.orig_width == 3000
        assert r_small.timing.upload_width == 1024
        assert r_small.timing.upload_height == 683
    finally:
        close_shared_client()
