# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Cross-platform .conf file settings helper (never uses Windows Registry)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import QSettings

CONFIG_FILENAME = "railarc-buddy.conf"


def default_config_path() -> Path:
    """Return the platform-standard path to railarc-buddy.conf.

    Can be overridden via the RAILARC_BUDDY_CONFIG environment variable.
    - Windows: %APPDATA%\\railarc-buddy\\railarc-buddy.conf
    - Linux:   $XDG_CONFIG_HOME/railarc-buddy/railarc-buddy.conf (or ~/.config/...)
    - macOS:   ~/Library/Application Support/railarc-buddy/railarc-buddy.conf
    """
    override = os.environ.get("RAILARC_BUDDY_CONFIG", "").strip()
    if override:
        return Path(override).expanduser()

    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))

    return base / "railarc-buddy" / CONFIG_FILENAME


def default_cache_dir() -> Path:
    """Return the platform-standard cache directory for RailARC Buddy.

    Can be overridden via the RAILARC_BUDDY_CACHE environment variable.
    - Windows: %LOCALAPPDATA%\\railarc-buddy\\cache
    - Linux:   $XDG_CACHE_HOME/railarc-buddy (or ~/.cache/railarc-buddy)
    - macOS:   ~/Library/Caches/railarc-buddy
    """
    override = os.environ.get("RAILARC_BUDDY_CACHE", "").strip()
    if override:
        return Path(override).expanduser()

    if sys.platform == "win32":
        base = Path(
            os.environ.get("LOCALAPPDATA")
            or os.environ.get("APPDATA")
            or (Path.home() / "AppData" / "Local")
        )
        return base / "railarc-buddy" / "cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "railarc-buddy"
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    return base / "railarc-buddy"


def open_settings(config_path: Path | None = None) -> QSettings:
    """Open INI-format QSettings backed by a .conf file on all platforms."""
    path = config_path if config_path is not None else default_config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return QSettings(str(path), QSettings.Format.IniFormat)
