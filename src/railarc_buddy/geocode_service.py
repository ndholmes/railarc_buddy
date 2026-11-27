# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Offline reverse geocoding via reverse_geocoder (single-threaded, cached)."""

from __future__ import annotations

import threading
from functools import lru_cache

from railarc_buddy.models import GeocodeResult
from railarc_buddy.regions import abbreviate_region

_LOCK = threading.Lock()


@lru_cache(maxsize=512)
def _lookup_rounded(lat_rounded: float, lon_rounded: float) -> GeocodeResult | None:
    import reverse_geocoder as rg

    # mode=1 runs single-threaded KD-tree lookup in-process, avoiding
    # multiprocessing issues inside PySide6 GUI apps on Windows & Linux.
    with _LOCK:
        results = rg.search((lat_rounded, lon_rounded), mode=1)

    if not results:
        return None

    best = results[0]
    city = str(best.get("name", "") or "").strip()
    raw_admin1 = str(best.get("admin1", "") or "").strip()
    country = str(best.get("cc", "") or "").strip().upper()
    state = abbreviate_region(raw_admin1, country)

    return GeocodeResult(
        city=city,
        state=state,
        country=country,
        raw_admin1=raw_admin1,
    )


def reverse_geocode(latitude: float, longitude: float) -> GeocodeResult | None:
    """Resolve decimal GPS coordinates to city, state/province, and country."""
    # 4 decimal places is ~11 meters, ideal for caching yard shots
    return _lookup_rounded(round(latitude, 4), round(longitude, 4))
