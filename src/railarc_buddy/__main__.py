# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Module entry point for `python -m railarc_buddy`."""

from __future__ import annotations

import sys

from railarc_buddy.app import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
