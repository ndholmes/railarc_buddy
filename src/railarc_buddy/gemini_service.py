# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Gemini vision integration for detecting railroad reporting marks & numbers."""

from __future__ import annotations

import io
import json
import os
import re
import threading
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageOps

from railarc_buddy.models import DetectionResult, EquipmentEntry
from railarc_buddy.naming import normalize_equipment_number, normalize_reporting_mark

DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_TIMEOUT_MS = 30_000

AVAILABLE_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-4-argon",
    "gemini-4-neon",
    "gemini-4-carbon",
)

_DEPRECATED_MODEL_PREFIXES: tuple[str, ...] = ("gemini-1.", "gemini-2.")


def normalize_model_name(model: str | None) -> str:
    """Ensure model is at least gemini-3.8-flash, upgrading legacy 1.x/2.x entries."""
    cleaned = (model or "").strip()
    if not cleaned or cleaned.lower().startswith(_DEPRECATED_MODEL_PREFIXES):
        return DEFAULT_GEMINI_MODEL
    return cleaned

_PROMPT = """\
You are an expert in North American and international railroad equipment roster photography.
Inspect this photograph of railroad equipment (locomotive, freight car, passenger car, caboose, or maintenance-of-way car).

Identify the PRIMARY subject vehicle's:
1. reporting_mark: The railroad reporting mark or owner initials stenciled on the equipment (for example: BNSF, UP, NS, CSXT, TTX, GATX, CN, CP, AMTK, KCS, FURX). Use uppercase letters only, no spaces. If there are multiple vehicles in the background, focus only on the main foreground roster subject.
2. equipment_number: The road number or equipment number associated with that reporting mark (digits only, e.g. "1234" or "704521", without spaces or punctuation).
3. other_equipment: Optional array of OTHER clearly readable railroad locomotives or cars visible in the same photo that are NOT the primary subject, each as {"reporting_mark": "string", "equipment_number": "string"}. Only include equipment whose mark and number are both clearly legible; return [] if none.
4. confidence: "high", "medium", or "low".
5. notes: Brief 1-sentence note explaining what you read or any ambiguity (e.g., weathered stencil, partially obscured).

Return ONLY valid JSON matching this schema:
{
  "reporting_mark": "string",
  "equipment_number": "string",
  "other_equipment": [
    {"reporting_mark": "string", "equipment_number": "string"}
  ],
  "confidence": "high" | "medium" | "low",
  "notes": "string"
}
If you cannot determine a field, return an empty string for it (or [] for other_equipment).
"""


class GeminiConfigError(RuntimeError):
    """Raised when Gemini API credentials or SDK are not available."""


class GeminiCancelledError(RuntimeError):
    """Raised when an in-flight Gemini request is cancelled."""


def resolve_api_key(override_key: str = "") -> str:
    """Resolve Gemini API key from explicit override or environment variables."""
    if override_key and override_key.strip():
        return override_key.strip()
    return (
        os.environ.get("GEMINI_API_KEY", "").strip()
        or os.environ.get("GOOGLE_API_KEY", "").strip()
    )


def _prepare_jpeg_bytes(image_path: Path, max_dimension: int = 2048) -> bytes:
    """Load, auto-orient, resize if huge, and encode as JPEG bytes."""
    with Image.open(image_path) as img:
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        if max(img.size) > max_dimension:
            img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue()


def _parse_response_json(raw_text: str) -> DetectionResult:
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)

    data = json.loads(cleaned)
    mark = normalize_reporting_mark(str(data.get("reporting_mark", "") or ""))

    num_raw = str(data.get("equipment_number") or data.get("car_number") or "")
    number = normalize_equipment_number(num_raw)

    other_equipment: list[EquipmentEntry] = []
    seen_other: set[EquipmentEntry] = set()
    primary = (
        EquipmentEntry(reporting_mark=mark, equipment_number=number)
        if (mark and number)
        else None
    )
    raw_other = data.get("other_equipment")
    if isinstance(raw_other, list):
        for item in raw_other:
            if not isinstance(item, dict):
                continue
            om = normalize_reporting_mark(str(item.get("reporting_mark", "") or ""))
            on = normalize_equipment_number(
                str(item.get("equipment_number") or item.get("car_number") or "")
            )
            if not om or not on:
                continue
            entry = EquipmentEntry(reporting_mark=om, equipment_number=on)
            if entry != primary and entry not in seen_other:
                seen_other.add(entry)
                other_equipment.append(entry)

    confidence = str(data.get("confidence", "medium") or "medium").lower()
    if confidence not in {"high", "medium", "low"}:
        confidence = "medium"

    notes = str(data.get("notes", "") or "").strip()
    return DetectionResult(
        reporting_mark=mark,
        equipment_number=number,
        confidence=confidence,
        notes=notes,
        other_equipment=other_equipment,
    )


def detect_reporting_marks(
    image_path: Path,
    api_key: str = "",
    model: str = DEFAULT_GEMINI_MODEL,
    *,
    timeout_ms: int = DEFAULT_GEMINI_TIMEOUT_MS,
    cancel_event: threading.Event | None = None,
    on_client_created: Callable[[object], None] | None = None,
) -> DetectionResult:
    """Send an image to Gemini and return detected reporting mark & equipment number."""
    if cancel_event is not None and cancel_event.is_set():
        raise GeminiCancelledError("Gemini detection cancelled.")

    resolved_key = resolve_api_key(api_key)
    if not resolved_key:
        raise GeminiConfigError(
            "No Gemini API key configured. Set the GEMINI_API_KEY environment "
            "variable or enter a key in Settings."
        )

    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise GeminiConfigError(
            "The 'google-genai' package is not installed. "
            "Install it with: pip install google-genai"
        ) from exc

    image_bytes = _prepare_jpeg_bytes(image_path)
    if cancel_event is not None and cancel_event.is_set():
        raise GeminiCancelledError("Gemini detection cancelled.")

    http_options = types.HttpOptions(timeout=timeout_ms) if timeout_ms > 0 else None
    client = genai.Client(api_key=resolved_key, http_options=http_options)
    if on_client_created is not None:
        on_client_created(client)

    try:
        if cancel_event is not None and cancel_event.is_set():
            raise GeminiCancelledError("Gemini detection cancelled.")
        response = client.models.generate_content(
            model=normalize_model_name(model),
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
                _PROMPT,
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
    finally:
        try:
            client.close()
        except Exception:
            pass

    if cancel_event is not None and cancel_event.is_set():
        raise GeminiCancelledError("Gemini detection cancelled.")

    text = getattr(response, "text", None) or ""
    if not text.strip():
        raise RuntimeError("Gemini returned an empty response.")

    return _parse_response_json(text)
