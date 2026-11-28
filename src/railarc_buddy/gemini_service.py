# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Gemini vision integration for detecting railroad reporting marks & numbers."""

from __future__ import annotations

import atexit
import io
import json
import os
import platform
import re
import statistics
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path

from PIL import Image, ImageOps

from railarc_buddy import __version__
from railarc_buddy.models import (
    DetectionResult,
    EquipmentEntry,
    GeminiTiming,
    GeminiTimingEntry,
)
from railarc_buddy.naming import normalize_equipment_number, normalize_reporting_mark

DEFAULT_GEMINI_MODEL = "gemini-3.8-flash"
DEFAULT_GEMINI_TIMEOUT_MS = 30_000
DEFAULT_GEMINI_THINKING_LEVEL = "low"
DEFAULT_GEMINI_MAX_IMAGE_DIM = 2048
MIN_GEMINI_MAX_IMAGE_DIM = 1024
MAX_GEMINI_MAX_IMAGE_DIM = 2048

GEMINI_THINKING_LEVEL_OPTIONS: tuple[tuple[str, str], ...] = (
    ("low", "Low (Fast — Recommended)"),
    ("medium", "Medium (Balanced)"),
    ("high", "High (Thorough)"),
    ("default", "Model Default (Unconstrained)"),
)

_VALID_THINKING_LEVELS: frozenset[str] = frozenset(code for code, _ in GEMINI_THINKING_LEVEL_OPTIONS)

AVAILABLE_GEMINI_MODELS: tuple[str, ...] = (
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
)

_DEPRECATED_MODEL_PREFIXES: tuple[str, ...] = ("gemini-1.", "gemini-2.")


def normalize_model_name(model: str | None) -> str:
    """Ensure model is at least gemini-3.8-flash, upgrading legacy 1.x/2.x entries."""
    cleaned = (model or "").strip()
    if not cleaned or cleaned.lower().startswith(_DEPRECATED_MODEL_PREFIXES):
        return DEFAULT_GEMINI_MODEL
    return cleaned


def normalize_thinking_level(level: str | None) -> str:
    """Return a valid thinking level key, defaulting to 'low'."""
    cleaned = (level or "").strip().lower()
    if cleaned in _VALID_THINKING_LEVELS:
        return cleaned
    return DEFAULT_GEMINI_THINKING_LEVEL


def normalize_max_image_dimension(value: int | str | None) -> int:
    """Clamp Gemini JPEG upload longest-edge dimension to [1024, 2048] px."""
    if value is None or value == "":
        return DEFAULT_GEMINI_MAX_IMAGE_DIM
    try:
        dim = int(value)
    except (TypeError, ValueError):
        return DEFAULT_GEMINI_MAX_IMAGE_DIM
    return max(MIN_GEMINI_MAX_IMAGE_DIM, min(MAX_GEMINI_MAX_IMAGE_DIM, dim))


_SYSTEM_INSTRUCTION = """\
You are an expert in North American and international railroad equipment roster photography.
Inspect photographs of railroad equipment (locomotive, freight car, passenger car, caboose, or maintenance-of-way car).

Identify the PRIMARY foreground subject vehicle's:
1. reporting_mark: Railroad reporting mark or owner initials stenciled on the equipment (e.g. BNSF, UP, NS, CSXT, TTX, GATX, CN, CP, AMTK, KCS, FURX). Uppercase letters only, no spaces.
2. equipment_number: Road number or equipment number associated with that reporting mark (digits only, e.g. "1234" or "704521", no spaces or punctuation).
3. other_equipment: Array of OTHER clearly legible railroad locomotives or cars visible in the same photo that are NOT the primary subject, each as {"reporting_mark": "...", "equipment_number": "..."}. Return [] if none.
4. confidence: "high", "medium", or "low".
5. notes: Very brief note (max 8 words) only if helpful (e.g. "weathered stencil" or "partially obscured"), otherwise empty string.

If you cannot determine a field, return an empty string (or [] for other_equipment).
"""

_USER_PROMPT = (
    "Identify the primary railroad equipment reporting mark, equipment number, "
    "and any other clearly legible equipment in this photo."
)

_RESPONSE_JSON_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "reporting_mark": {"type": "string"},
        "equipment_number": {"type": "string"},
        "other_equipment": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "reporting_mark": {"type": "string"},
                    "equipment_number": {"type": "string"},
                },
                "required": ["reporting_mark", "equipment_number"],
            },
        },
        "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
        "notes": {"type": "string"},
    },
    "required": [
        "reporting_mark",
        "equipment_number",
        "other_equipment",
        "confidence",
        "notes",
    ],
}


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


def _prepare_jpeg_payload(
    image_path: Path,
    max_dimension: int = 2048,
) -> tuple[bytes, tuple[int, int], tuple[int, int]]:
    """Load, auto-orient, resize if huge, and encode as JPEG bytes with dimensions."""
    with Image.open(image_path) as img:
        orig_size = img.size
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "L"):
            img = img.convert("RGB")
        if max(img.size) > max_dimension:
            img.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
        upload_size = img.size
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=88)
        return buf.getvalue(), orig_size, upload_size


def _prepare_jpeg_bytes(image_path: Path, max_dimension: int = 2048) -> bytes:
    """Load, auto-orient, resize if huge, and encode as JPEG bytes."""
    data, _, _ = _prepare_jpeg_payload(image_path, max_dimension=max_dimension)
    return data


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


_CLIENT_LOCK = threading.Lock()
_SHARED_CLIENT: object | None = None
_SHARED_CLIENT_KEY: tuple[str, int, object] | None = None


def _close_client_safely(client: object | None) -> None:
    if client is None:
        return
    close_fn = getattr(client, "close", None)
    if callable(close_fn):
        try:
            close_fn()
        except Exception:
            pass


def close_shared_client(target: object | None = None) -> None:
    """Close and clear the cached persistent Gemini client (thread-safe).

    If *target* is given, clears the shared slot only if it holds *target* and
    closes *target* (ensuring a cancelled worker never leaves a closed client in
    the shared cache).
    """
    global _SHARED_CLIENT, _SHARED_CLIENT_KEY
    to_close: object | None = None
    with _CLIENT_LOCK:
        if target is None:
            to_close = _SHARED_CLIENT
            _SHARED_CLIENT = None
            _SHARED_CLIENT_KEY = None
        else:
            if _SHARED_CLIENT is target:
                _SHARED_CLIENT = None
                _SHARED_CLIENT_KEY = None
            to_close = target
    _close_client_safely(to_close)


atexit.register(close_shared_client)


def _get_or_create_client(
    api_key: str,
    timeout_ms: int,
    genai_mod,
    types_mod,
) -> tuple[object, bool]:
    """Return a persistent genai.Client for (api_key, timeout_ms), reusing HTTP connections."""
    global _SHARED_CLIENT, _SHARED_CLIENT_KEY
    client_factory = genai_mod.Client
    key = (api_key, timeout_ms, client_factory)

    with _CLIENT_LOCK:
        if _SHARED_CLIENT is not None and _SHARED_CLIENT_KEY == key:
            return _SHARED_CLIENT, True

    http_options = types_mod.HttpOptions(timeout=timeout_ms) if timeout_ms > 0 else None
    new_client = client_factory(api_key=api_key, http_options=http_options)

    old_client: object | None = None
    with _CLIENT_LOCK:
        if _SHARED_CLIENT is not None and _SHARED_CLIENT_KEY == key:
            # Another thread populated an identical client while we were building one
            old_client = new_client
            result_client = _SHARED_CLIENT
            reused = True
        else:
            old_client = _SHARED_CLIENT
            _SHARED_CLIENT = new_client
            _SHARED_CLIENT_KEY = key
            result_client = new_client
            reused = False

    _close_client_safely(old_client)
    return result_client, reused


def detect_reporting_marks(
    image_path: Path,
    api_key: str = "",
    model: str = DEFAULT_GEMINI_MODEL,
    *,
    thinking_level: str = DEFAULT_GEMINI_THINKING_LEVEL,
    max_image_dimension: int = DEFAULT_GEMINI_MAX_IMAGE_DIM,
    timeout_ms: int = DEFAULT_GEMINI_TIMEOUT_MS,
    cancel_event: threading.Event | None = None,
    on_client_created: Callable[[object], None] | None = None,
) -> DetectionResult:
    """Send an image to Gemini and return detected reporting mark & equipment number."""
    t_start = time.perf_counter()

    if cancel_event is not None and cancel_event.is_set():
        raise GeminiCancelledError("Gemini detection cancelled.")

    resolved_key = resolve_api_key(api_key)
    if not resolved_key:
        raise GeminiConfigError(
            "No Gemini API key configured. Set the GEMINI_API_KEY environment "
            "variable or enter a key in Settings."
        )

    t_import0 = time.perf_counter()
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        raise GeminiConfigError(
            "The 'google-genai' package is not installed. "
            "Install it with: pip install google-genai"
        ) from exc
    import_ms = (time.perf_counter() - t_import0) * 1000.0

    resolved_max_dim = normalize_max_image_dimension(max_image_dimension)
    t_prep0 = time.perf_counter()
    image_bytes, orig_size, upload_size = _prepare_jpeg_payload(
        image_path,
        max_dimension=resolved_max_dim,
    )
    prep_ms = (time.perf_counter() - t_prep0) * 1000.0

    if cancel_event is not None and cancel_event.is_set():
        raise GeminiCancelledError("Gemini detection cancelled.")

    resolved_model = normalize_model_name(model)
    resolved_thinking = normalize_thinking_level(thinking_level)
    thinking_cfg = None
    if resolved_thinking != "default":
        level_enum = getattr(types.ThinkingLevel, resolved_thinking.upper(), None)
        if level_enum is not None:
            thinking_cfg = types.ThinkingConfig(thinking_level=level_enum)

    gen_config_kwargs: dict[str, object] = {
        "system_instruction": _SYSTEM_INSTRUCTION,
        "response_mime_type": "application/json",
        "response_json_schema": _RESPONSE_JSON_SCHEMA,
        "temperature": 0.1,
    }
    if thinking_cfg is not None:
        gen_config_kwargs["thinking_config"] = thinking_cfg

    t_client0 = time.perf_counter()
    client, client_reused = _get_or_create_client(resolved_key, timeout_ms, genai, types)
    client_ms = (time.perf_counter() - t_client0) * 1000.0
    if on_client_created is not None:
        on_client_created(client)

    if cancel_event is not None and cancel_event.is_set():
        raise GeminiCancelledError("Gemini detection cancelled.")
    t_api0 = time.perf_counter()
    response = client.models.generate_content(
        model=resolved_model,
        contents=[
            types.Part.from_bytes(data=image_bytes, mime_type="image/jpeg"),
            _USER_PROMPT,
        ],
        config=types.GenerateContentConfig(**gen_config_kwargs),
    )
    api_ms = (time.perf_counter() - t_api0) * 1000.0

    if cancel_event is not None and cancel_event.is_set():
        raise GeminiCancelledError("Gemini detection cancelled.")

    t_parse0 = time.perf_counter()
    text = getattr(response, "text", None) or ""
    if not text.strip():
        raise RuntimeError("Gemini returned an empty response.")

    result = _parse_response_json(text)
    parse_ms = (time.perf_counter() - t_parse0) * 1000.0
    total_ms = (time.perf_counter() - t_start) * 1000.0

    usage = getattr(response, "usage_metadata", None)
    traffic_raw = getattr(usage, "traffic_type", None) if usage is not None else None
    traffic_str = (
        getattr(traffic_raw, "name", None) or str(traffic_raw)
        if traffic_raw is not None
        else ""
    )

    result.timing = GeminiTiming(
        model=resolved_model,
        thinking_level=resolved_thinking,
        import_ms=import_ms,
        prep_ms=prep_ms,
        client_ms=client_ms,
        client_reused=client_reused,
        api_ms=api_ms,
        parse_ms=parse_ms,
        total_ms=total_ms,
        orig_width=orig_size[0],
        orig_height=orig_size[1],
        upload_width=upload_size[0],
        upload_height=upload_size[1],
        upload_bytes=len(image_bytes),
        prompt_tokens=getattr(usage, "prompt_token_count", None) if usage is not None else None,
        thoughts_tokens=getattr(usage, "thoughts_token_count", None) if usage is not None else None,
        output_tokens=(
            getattr(usage, "candidates_token_count", None) if usage is not None else None
        ),
        total_tokens=getattr(usage, "total_token_count", None) if usage is not None else None,
        traffic_type=traffic_str,
    )
    return result


def format_timing_brief(timing: GeminiTiming) -> str:
    """Short inline summary suitable for the right-hand Gemini status line."""
    parts = [f"prep {timing.prep_ms / 1000.0:.2f}s", f"API {timing.api_ms / 1000.0:.2f}s"]
    if timing.thoughts_tokens:
        parts.append(f"think {timing.thoughts_tokens} tok")
    return f"{timing.total_ms / 1000.0:.2f}s ({', '.join(parts)})"


def format_timing_detail(timing: GeminiTiming) -> str:
    """Multi-line breakdown suitable for tooltips and diagnostics."""
    kb = timing.upload_bytes / 1024.0
    model_line = (
        f"Model: {timing.model} (thinking: {timing.thinking_level})"
        if timing.thinking_level
        else f"Model: {timing.model}"
    )
    client_tag = "reused" if timing.client_reused else "new"
    lines = [
        model_line,
        (
            f"Total: {timing.total_ms / 1000.0:.2f}s "
            f"(import {timing.import_ms:.0f}ms, prep {timing.prep_ms:.0f}ms, "
            f"client {timing.client_ms:.0f}ms/{client_tag}, API {timing.api_ms:.0f}ms, "
            f"parse {timing.parse_ms:.0f}ms)"
        ),
        (
            f"Image: {timing.orig_width}x{timing.orig_height} -> "
            f"{timing.upload_width}x{timing.upload_height} ({kb:.0f} KB JPEG)"
        ),
    ]
    tok_parts: list[str] = []
    if timing.prompt_tokens is not None:
        tok_parts.append(f"prompt={timing.prompt_tokens}")
    if timing.thoughts_tokens is not None:
        tok_parts.append(f"thoughts={timing.thoughts_tokens}")
    if timing.output_tokens is not None:
        tok_parts.append(f"out={timing.output_tokens}")
    if timing.total_tokens is not None:
        tok_parts.append(f"total={timing.total_tokens}")
    if tok_parts:
        lines.append("Tokens: " + ", ".join(tok_parts))
    if timing.traffic_type:
        lines.append(f"Traffic: {timing.traffic_type}")
    return "\n".join(lines)


def format_timing_report(
    entries: list[GeminiTimingEntry],
    *,
    configured_model: str = DEFAULT_GEMINI_MODEL,
    configured_thinking_level: str = DEFAULT_GEMINI_THINKING_LEVEL,
) -> str:
    """Build a shareable, key-free plain-text timing report for troubleshooting."""
    lines = [
        f"RailARC Buddy {__version__} — Gemini Timing Report",
        f"OS: {platform.platform()}",
        f"Python: {sys.version.split()[0]}",
        f"Configured model: {configured_model} (thinking: {configured_thinking_level})",
        f"Recorded calls: {len(entries)}",
        "",
    ]

    if not entries:
        lines.append("No Gemini calls recorded in this session yet.")
        lines.append("Run Detect with Gemini (Ctrl+D) on a few photos, then reopen this dialog.")
        return "\n".join(lines)

    ok_entries = [e for e in entries if e.status == "ok"]
    if ok_entries:
        totals = [
            e.timing.total_ms if e.timing is not None else e.wall_ms for e in ok_entries
        ]
        preps = [e.timing.prep_ms for e in ok_entries if e.timing is not None]
        apis = [e.timing.api_ms for e in ok_entries if e.timing is not None]
        thoughts = [
            e.timing.thoughts_tokens
            for e in ok_entries
            if e.timing is not None and e.timing.thoughts_tokens is not None
        ]
        lines.append("Summary (successful calls):")
        lines.append(
            f"  Total:  min={min(totals)/1000:.2f}s  "
            f"median={statistics.median(totals)/1000:.2f}s  "
            f"avg={statistics.mean(totals)/1000:.2f}s  "
            f"max={max(totals)/1000:.2f}s"
        )
        if preps:
            lines.append(
                f"  Prep:   avg={statistics.mean(preps):.0f}ms  max={max(preps):.0f}ms"
            )
        if apis:
            lines.append(
                f"  API:    avg={statistics.mean(apis)/1000:.2f}s  max={max(apis)/1000:.2f}s"
            )
        if thoughts:
            lines.append(
                f"  Think:  avg={statistics.mean(thoughts):.0f} tok  max={max(thoughts)} tok"
            )
        lines.append("")

    lines.append("Per-call log (oldest to newest):")
    for idx, entry in enumerate(entries, start=1):
        t = entry.timing
        if entry.status == "ok" and t is not None:
            kb = t.upload_bytes / 1024.0
            tok = []
            if t.prompt_tokens is not None:
                tok.append(f"in={t.prompt_tokens}")
            if t.thoughts_tokens is not None:
                tok.append(f"think={t.thoughts_tokens}")
            if t.output_tokens is not None:
                tok.append(f"out={t.output_tokens}")
            tok_str = f" tok({','.join(tok)})" if tok else ""
            think_cfg_str = f"/{t.thinking_level}" if t.thinking_level else ""
            client_tag = "reused" if t.client_reused else "new"
            traffic_str = f" traffic={t.traffic_type}" if t.traffic_type else ""
            lines.append(
                f"#{idx:02d} [{entry.timestamp}] {entry.trigger:<8} OK   "
                f"total={t.total_ms/1000:.2f}s (wall={entry.wall_ms/1000:.2f}s) "
                f"import={t.import_ms:.0f}ms prep={t.prep_ms:.0f}ms "
                f"client={t.client_ms:.0f}ms({client_tag}) api={t.api_ms/1000:.2f}s parse={t.parse_ms:.0f}ms | "
                f"{t.orig_width}x{t.orig_height}->{t.upload_width}x{t.upload_height} {kb:.0f}KB"
                f"{tok_str}{traffic_str} | {t.model}{think_cfg_str} | {entry.filename}"
            )
        elif entry.status == "ok":
            lines.append(
                f"#{idx:02d} [{entry.timestamp}] {entry.trigger:<8} OK   "
                f"wall={entry.wall_ms/1000:.2f}s | {entry.model} | {entry.filename}"
            )
        else:
            lines.append(
                f"#{idx:02d} [{entry.timestamp}] {entry.trigger:<8} ERR  "
                f"wall={entry.wall_ms/1000:.2f}s | {entry.model} | {entry.filename} | {entry.error}"
            )

    return "\n".join(lines)
