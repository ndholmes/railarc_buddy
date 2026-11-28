# RailARC Buddy

Cross-platform (Windows & Linux) PySide6 desktop application for renaming railroad equipment roster photos.

## Features

- **Hover-Zoom Image Viewer**: Displays the full-frame JPEG on the left with a circular magnifying loupe (or full-pane hover zoom) so you can read small reporting marks and equipment numbers without losing context. Scroll the mouse wheel to adjust magnification (`1.0x`/`1.5x`–`12x`) and click to lock/unlock the zoom position.
- **Railroad Roster Filename Format**: Produces clean, consistent `.jpg` filenames:
  ```
  BNSF-1234-Omaha_NE-[7-Oct-2021]-000.jpg
  ```
  - Accepts `.jpg` and `.jpeg` input files with any capitalization; always outputs lowercase `.jpg`.
  - Supports exact dates (`[7-Oct-2021]`) as well as inexact dates with month and year (`[Aug-1987]`), year only (`[1987]`), or unknown (`[unknown]`).
  - Automatically increments the 3-digit sequence suffix (`-000`, `-001`, `-002`, ...) when collisions occur in the directory.
  - For the US and Canada, uses the 2-letter state or province abbreviation only (e.g., `Omaha_NE`, `Winnipeg_MB`). For all other countries, uses the 2-character ISO 3166 country code (e.g., `York_GB`, `Munich_DE`).
- **EXIF Date & Offline Reverse Geocoding**: Automatically extracts capture date (`DateTimeOriginal` / `DateTimeDigitized` / `DateTime`) and GPS coordinates from EXIF, resolving city/state/country offline via `reverse_geocoder`.
- **Optional CSV GPS Track Fallback**: In **File → Settings**, point to a headerless CSV track log (`unix_timestamp, latitude, longitude, ...`) so photos without EXIF GPS automatically interpolate their coordinates from the photo's EXIF timestamp (honoring EXIF `OffsetTimeOriginal` or a configurable camera timezone, with a configurable max gap limit).
- **Gemini Reporting Mark Detection**: Click **Detect with Gemini** (`Ctrl+D`) to send the current photo to Gemini and populate the reporting mark, equipment number, and readable secondary equipment automatically, or enable **Auto-detect unrenamed photos with Gemini** to run detection automatically (with 1-ahead background prefetching) as you step through unrenamed photos.
- **Lossless RailARC XMP Metadata**: On rename (configurable in **File → Settings**), losslessly embeds a custom `https://railarc.org/ns/xmp/1.0/` XMP block into the JPEG (primary equipment, secondary/other equipment, location, date + precision, notes, contributor name, contributor user ID, and image license) without re-compressing pixels or disturbing existing EXIF/XMP tags.
- **Fast Batch Workflow**: **Lock current location** toggle (preserves City/State/Country with a red locked warning while still displaying what EXIF/CSV GPS resolves to), carry-over toggles for Location and Date, live filename preview, auto-advance after rename, and **Undo Last Rename** (`Ctrl+Z`).

## Setup

### Windows (PowerShell)

```powershell
# Using the existing virtual environment
.\pn.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
```

### Linux

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Running

```bash
# Launch empty and choose a folder (or drag-and-drop a folder onto the viewer)
railarc-buddy

# Or open a specific folder directly
python -m railarc_buddy /path/to/roster/photos
```

### Enabling Gemini Detection

Set `GEMINI_API_KEY` in your environment before launching, or enter it under **File → Settings**:

```powershell
$env:GEMINI_API_KEY = "your-api-key"
railarc-buddy
```

### Settings File Location

RailARC Buddy stores its settings in an INI-format `.conf` file on all platforms (never in the Windows Registry):

- **Windows:** `%APPDATA%\railarc-buddy\railarc-buddy.conf`
- **Linux:** `~/.config/railarc-buddy/railarc-buddy.conf` (respects `$XDG_CONFIG_HOME`)
- **Override:** Set `RAILARC_BUDDY_CONFIG` to any custom file path.

## Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Ctrl+O` | Open photo directory |
| `Ctrl+D` | Detect reporting mark & number with Gemini |
| `Enter` / `Ctrl+Enter` | Rename current photo |
| `Alt+Left` / `PgUp` | Previous photo |
| `Alt+Right` / `PgDown` | Next photo |
| `Ctrl+Z` | Undo last rename |
| `Ctrl+T` | Toggle bottom thumbnail strip |
| `Ctrl+I` | Inspect RailARC XMP metadata (current or any JPEG) |
| `Ctrl+,` | Open Settings |
| Mouse Wheel (over photo) | Adjust zoom level (`1.5x`–`12x`) |
| Left Click (over photo) | Lock / unlock zoom position |
| Double Click (over photo) | Reset zoom level |

## Running Tests

```bash
pytest
```

## Author & License

Copyright © 2026 **Nathan Holmes** (`maverick@drgw.net`)

This project is open source and licensed under the **GNU General Public License v3.0 (GPL-3.0-or-later)**. See [LICENSE](LICENSE) for the full license text.
