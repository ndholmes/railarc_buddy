# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Application bootstrap for RailARC Buddy."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from PySide6.QtWidgets import QApplication

from railarc_buddy.ui.main_window import MainWindow


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="railarc-buddy",
        description="Railroad equipment roster photo renamer.",
    )
    parser.add_argument(
        "directory",
        nargs="?",
        type=Path,
        default=None,
        help="Optional directory of JPEG photos to open on startup.",
    )
    args, qt_args = parser.parse_known_args(argv)

    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("RailARC Buddy")
    app.setOrganizationName("RailARC Buddy")
    app.setStyle("Fusion")

    initial_dir = args.directory.expanduser().resolve() if args.directory else None
    window = MainWindow(initial_dir=initial_dir)
    window.show()
    return app.exec()
