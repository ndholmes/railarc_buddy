"""Tests for lossless railarc.org XMP reading, writing, merging, and undo restoration."""

from __future__ import annotations

import os
import struct
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import pytest
from PIL import ExifTags, Image

from railarc_buddy.exif_service import extract_exif_info
from railarc_buddy.models import EquipmentEntry, PhotoMetadata
from railarc_buddy.xmp_service import (
    RAILARC_NS,
    XMP_APP1_HEADER,
    _parse_jpeg_segments,
    read_railarc_xmp,
    read_railarc_xmp_xml,
    read_raw_xmp_xml,
    restore_xmp_segment,
    write_railarc_xmp,
)


def _make_jpeg_with_exif(path: Path) -> None:
    img = Image.new("RGB", (96, 64), color=(50, 110, 170))
    exif = Image.Exif()
    exif[271] = "Nikon"
    exif[272] = "Z6 II"
    exif.get_ifd(ExifTags.IFD.Exif)[36867] = "2021:10:07 14:23:05"
    gps_ifd = exif.get_ifd(ExifTags.IFD.GPSInfo)
    gps_ifd[1] = "N"
    gps_ifd[2] = (41.0, 15.0, 23.4)
    gps_ifd[3] = "W"
    gps_ifd[4] = (95.0, 56.0, 4.2)
    img.save(path, format="JPEG", exif=exif.tobytes())


def _inject_custom_xmp(path: Path, xmp_xml: bytes) -> None:
    data = path.read_bytes()
    segments, tail = _parse_jpeg_segments(data)
    payload = XMP_APP1_HEADER + xmp_xml
    segments.insert(0, (0xFFE1, payload))
    out = [b"\xff\xd8"]
    for marker, seg_payload in segments:
        out.append(struct.pack(">HH", marker, len(seg_payload) + 2))
        out.append(seg_payload)
    out.append(tail)
    path.write_bytes(b"".join(out))


def test_write_and_read_railarc_xmp_lossless_round_trip(tmp_path: Path) -> None:
    jpg = tmp_path / "roster.jpg"
    _make_jpeg_with_exif(jpg)

    original_bytes = jpg.read_bytes()
    _, original_tail = _parse_jpeg_segments(original_bytes)
    original_mtime = jpg.stat().st_mtime_ns

    assert read_railarc_xmp(jpg) is None

    meta = PhotoMetadata(
        reporting_mark="DRGW",
        equipment_number="5371",
        city="Pueblo",
        state="CO",
        country="US",
        photo_date=date(1987, 8, 1),
        date_precision="month",
        other_equipment=[
            EquipmentEntry("SP", "8241"),
            EquipmentEntry("TTX", "154209"),
        ],
        notes="Grande Gold paint\nWestbound manifest",
        contributor_name="Nathan Holmes",
        contributor_user_id="1042",
        license="CC-BY-NC-SA-4.0",
    )

    orig_xmp = write_railarc_xmp(jpg, meta)
    assert orig_xmp is None

    # Image scan data (SOS..EOI) must be byte-for-byte untouched (zero re-compression)
    _, after_tail = _parse_jpeg_segments(jpg.read_bytes())
    assert after_tail == original_tail

    # File mtime preserved
    assert jpg.stat().st_mtime_ns == original_mtime

    # Existing EXIF date, GPS, and camera model remain completely intact
    exif = extract_exif_info(jpg)
    assert exif.photo_date == date(2021, 10, 7)
    assert exif.camera_model == "Nikon Z6 II"
    assert exif.has_gps
    assert exif.latitude == pytest.approx(41.2565, abs=1e-3)

    # RailARC XMP reads back identically
    loaded = read_railarc_xmp(jpg)
    assert loaded == meta

    # Pretty-printed RailARC XML and raw XMP helpers work
    railarc_xml = read_railarc_xmp_xml(jpg)
    assert railarc_xml is not None
    assert "DRGW" in railarc_xml
    assert 'EquipmentNumber="5371"' in railarc_xml
    assert 'License="CC-BY-NC-SA-4.0"' in railarc_xml
    assert "Nathan Holmes" in railarc_xml
    assert "154209" in railarc_xml
    assert "Grande Gold paint" in railarc_xml
    raw_xml = read_raw_xmp_xml(jpg)
    assert raw_xml is not None
    assert "xpacket" in raw_xml

    # Undo restoration removes the added XMP segment and restores exact original bytes
    restore_xmp_segment(jpg, orig_xmp)
    assert read_railarc_xmp(jpg) is None
    assert jpg.read_bytes() == original_bytes


def test_merge_preserves_existing_lightroom_xmp_and_updates_idempotently(tmp_path: Path) -> None:
    jpg = tmp_path / "lightroom.jpg"
    _make_jpeg_with_exif(jpg)

    existing_xmp = (
        b'<x:xmpmeta xmlns:x="adobe:ns:meta/">'
        b'<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
        b'<rdf:Description rdf:about="" xmlns:xmp="http://ns.adobe.com/xap/1.0/" '
        b'xmlns:dc="http://purl.org/dc/elements/1.1/" xmp:Rating="5">'
        b"<dc:creator><rdf:Seq><rdf:li>Existing Author</rdf:li></rdf:Seq></dc:creator>"
        b"</rdf:Description>"
        b"</rdf:RDF>"
        b"</x:xmpmeta>"
    )
    _inject_custom_xmp(jpg, existing_xmp)
    assert read_railarc_xmp(jpg) is None

    meta1 = PhotoMetadata(
        reporting_mark="BNSF",
        equipment_number="1234",
        city="Omaha",
        state="NE",
        country="US",
        photo_date=date(2021, 10, 7),
        date_precision="day",
        other_equipment=[EquipmentEntry("UP", "844")],
        contributor_name="Nathan Holmes",
        contributor_user_id="1042",
    )
    orig_payload = write_railarc_xmp(jpg, meta1)
    assert orig_payload is not None

    # Update a second time with unknown date and different secondary cars
    meta2 = PhotoMetadata(
        reporting_mark="BNSF",
        equipment_number="1234",
        city="Omaha",
        state="NE",
        country="US",
        photo_date=None,
        date_precision="unknown",
        other_equipment=[],
        contributor_name="Nathan Holmes",
        contributor_user_id="1042",
    )
    write_railarc_xmp(jpg, meta2)

    loaded = read_railarc_xmp(jpg)
    assert loaded == meta2

    # Confirm Lightroom xmp:Rating="5" and dc:creator survived the merge untouched
    segments, _ = _parse_jpeg_segments(jpg.read_bytes())
    xmp_payloads = [p for m, p in segments if m == 0xFFE1 and p.startswith(XMP_APP1_HEADER)]
    assert len(xmp_payloads) == 1
    xml_text = xmp_payloads[0][len(XMP_APP1_HEADER) :].decode("utf-8")
    assert 'Rating="5"' in xml_text
    assert "Existing Author" in xml_text
    assert RAILARC_NS in xml_text
    # Old secondary car UP 844 must not linger after update
    assert "844" not in xml_text

    # Restoring original payload brings back Lightroom XMP without RailARC
    restore_xmp_segment(jpg, orig_payload)
    assert read_railarc_xmp(jpg) is None
    segments_restored, _ = _parse_jpeg_segments(jpg.read_bytes())
    restored_xmp = [p for m, p in segments_restored if m == 0xFFE1 and p.startswith(XMP_APP1_HEADER)]
    assert restored_xmp == [orig_payload]
