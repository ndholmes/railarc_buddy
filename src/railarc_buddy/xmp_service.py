# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Nathan Holmes <maverick@drgw.net>
"""Lossless pure-Python reading and writing of custom railarc.org XMP blocks in JPEGs."""

from __future__ import annotations

import os
import re
import struct
import threading
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

from railarc_buddy.models import EquipmentEntry, PhotoMetadata
from railarc_buddy.naming import normalize_equipment_number, normalize_reporting_mark

RAILARC_NS = "https://railarc.org/ns/xmp/1.0/"
RAILARC_SCHEMA_VERSION = "1"

DEFAULT_IMAGE_LICENSE = "All Rights Reserved"

# (XMP stored value, UI display label)
IMAGE_LICENSE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("All Rights Reserved", "All Rights Reserved"),
    ("CC-BY-4.0", "Creative Commons BY (CC BY 4.0)"),
    ("CC-BY-SA-4.0", "Creative Commons BY-SA (CC BY-SA 4.0)"),
    ("CC-BY-NC-SA-4.0", "Creative Commons BY-NC-SA (CC BY-NC-SA 4.0)"),
    ("CC-BY-ND-4.0", "Creative Commons BY-ND (CC BY-ND 4.0)"),
    ("CC-BY-NC-ND-4.0", "Creative Commons BY-NC-ND (CC BY-NC-ND 4.0)"),
)
_LICENSE_LABEL_BY_CODE: dict[str, str] = dict(IMAGE_LICENSE_OPTIONS)
_LICENSE_SHORT_LABELS: dict[str, str] = {
    "All Rights Reserved": "All Rights Reserved",
    "CC-BY-4.0": "CC BY 4.0",
    "CC-BY-SA-4.0": "CC BY-SA 4.0",
    "CC-BY-NC-SA-4.0": "CC BY-NC-SA 4.0",
    "CC-BY-ND-4.0": "CC BY-ND 4.0",
    "CC-BY-NC-ND-4.0": "CC BY-NC-ND 4.0",
}


def is_known_image_license(code: str) -> bool:
    """Return True if `code` is one of the standard RailARC license options."""
    return (code or "").strip() in _LICENSE_LABEL_BY_CODE


def format_image_license_label(code: str) -> str:
    """Return a human-readable display label for a RailARC XMP license value."""
    cleaned = (code or "").strip()
    if not cleaned:
        return ""
    return _LICENSE_LABEL_BY_CODE.get(cleaned, cleaned)


def format_image_license_short(code: str) -> str:
    """Return a concise label for compact UI displays."""
    cleaned = (code or "").strip()
    if not cleaned:
        return "None"
    return _LICENSE_SHORT_LABELS.get(cleaned, cleaned)

XMPMETA_NS = "adobe:ns:meta/"
RDF_NS = "http://www.w3.org/1999/02/22-rdf-syntax-ns#"

XMP_APP1_HEADER = b"http://ns.adobe.com/xap/1.0/\x00"
_EXIF_APP1_HEADER = b"Exif\x00\x00"

_SOI = 0xFFD8
_EOI = 0xFFD9
_SOS = 0xFFDA
_APP0 = 0xFFE0
_APP1 = 0xFFE1
_MAX_APP1_PAYLOAD = 65533  # 0xFFFF - 2 length bytes

_XPACKET_RE = re.compile(rb"<\?xpacket\b[^?]*\?>\s*", re.IGNORECASE)
_XPACKET_HEAD = '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n'
_XPACKET_TAIL = '\n<?xpacket end="w"?>'

# Register standard XMP prefixes so merged files from Lightroom/cameras stay clean
_KNOWN_NAMESPACES: dict[str, str] = {
    "x": XMPMETA_NS,
    "rdf": RDF_NS,
    "railarc": RAILARC_NS,
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "photoshop": "http://ns.adobe.com/photoshop/1.0/",
    "Iptc4xmpCore": "http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/",
    "tiff": "http://ns.adobe.com/tiff/1.0/",
    "exif": "http://ns.adobe.com/exif/1.0/",
    "aux": "http://ns.adobe.com/exif/1.0/aux/",
    "xmpMM": "http://ns.adobe.com/xap/1.0/mm/",
    "stEvt": "http://ns.adobe.com/xap/1.0/sType/ResourceEvent#",
    "crs": "http://ns.adobe.com/camera-raw-settings/1.0/",
}
for _prefix, _uri in _KNOWN_NAMESPACES.items():
    ET.register_namespace(_prefix, _uri)


def _qname(ns: str, local: str) -> str:
    return f"{{{ns}}}{local}"


def _is_standalone_marker(marker: int) -> bool:
    return marker in (0xFF01, _SOI, _EOI) or (0xFFD0 <= marker <= 0xFFD7)


def _parse_jpeg_segments(data: bytes) -> tuple[list[tuple[int, bytes]], bytes]:
    """Parse JPEG header segments up to SOS, preserving SOS..EOI verbatim."""
    if len(data) < 2 or data[:2] != b"\xff\xd8":
        raise ValueError("Not a valid JPEG file (missing SOI marker).")

    segments: list[tuple[int, bytes]] = []
    pos = 2
    n = len(data)

    while pos < n:
        # Skip any fill 0xFF padding bytes before marker
        if data[pos] != 0xFF:
            raise ValueError(f"Invalid JPEG structure at byte offset {pos}.")
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break

        marker = 0xFF00 | data[pos]
        pos += 1

        if marker == _SOS:
            # Everything from SOS marker to EOF is preserved byte-for-byte
            return segments, data[pos - 2 :]

        if marker == _EOI:
            return segments, data[pos - 2 :]

        if _is_standalone_marker(marker):
            segments.append((marker, b""))
            continue

        if pos + 2 > n:
            raise ValueError(f"Truncated JPEG segment length at offset {pos}.")
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            raise ValueError(f"Corrupt JPEG segment length ({seg_len}) at offset {pos}.")
        payload = data[pos + 2 : pos + seg_len]
        segments.append((marker, payload))
        pos += seg_len

    return segments, b""


def _assemble_jpeg(segments: list[tuple[int, bytes]], tail: bytes) -> bytes:
    """Reassemble JPEG segments and verbatim image payload."""
    parts: list[bytes] = [b"\xff\xd8"]
    for marker, payload in segments:
        parts.append(struct.pack(">H", marker))
        if not _is_standalone_marker(marker):
            seg_len = len(payload) + 2
            if seg_len > 0xFFFF:
                raise ValueError(f"JPEG segment exceeds 65535 bytes ({seg_len}).")
            parts.append(struct.pack(">H", seg_len))
            parts.append(payload)
    if tail:
        parts.append(tail)
    return b"".join(parts)


def _extract_xmp_payload_from_file(jpeg_path: Path) -> bytes | None:
    """Fast scan of JPEG header segments to read the raw XMP APP1 payload (if any)."""
    with jpeg_path.open("rb") as fh:
        soi = fh.read(2)
        if soi != b"\xff\xd8":
            return None

        while True:
            byte = fh.read(1)
            if not byte:
                return None
            if byte != b"\xff":
                return None
            while byte == b"\xff":
                byte = fh.read(1)
                if not byte:
                    return None
            marker = 0xFF00 | byte[0]
            if marker in (_SOS, _EOI):
                return None
            if _is_standalone_marker(marker):
                continue

            len_bytes = fh.read(2)
            if len(len_bytes) < 2:
                return None
            seg_len = struct.unpack(">H", len_bytes)[0]
            if seg_len < 2:
                return None
            payload_len = seg_len - 2

            if marker == _APP1 and payload_len >= len(XMP_APP1_HEADER):
                prefix = fh.read(len(XMP_APP1_HEADER))
                if prefix == XMP_APP1_HEADER:
                    rest = fh.read(payload_len - len(XMP_APP1_HEADER))
                    return prefix + rest
                fh.seek(payload_len - len(XMP_APP1_HEADER), os.SEEK_CUR)
            else:
                fh.seek(payload_len, os.SEEK_CUR)


def _format_xmp_date(photo_date: date | None, precision: str) -> str:
    if precision == "unknown" or photo_date is None:
        return ""
    if precision == "year":
        return f"{photo_date.year:04d}"
    if precision == "month":
        return f"{photo_date.year:04d}-{photo_date.month:02d}"
    return f"{photo_date.year:04d}-{photo_date.month:02d}-{photo_date.day:02d}"


def _parse_xmp_date(raw_date: str, raw_precision: str) -> tuple[date | None, str]:
    precision = (raw_precision or "").strip().lower()
    cleaned = (raw_date or "").strip()

    if precision == "unknown":
        return None, "unknown"

    if cleaned:
        parts = cleaned.split("-")
        try:
            if len(parts) == 3:
                d = date(int(parts[0]), int(parts[1]), int(parts[2]))
                return d, precision if precision in {"day", "month", "year"} else "day"
            if len(parts) == 2:
                d = date(int(parts[0]), int(parts[1]), 1)
                return d, precision if precision in {"month", "year"} else "month"
            if len(parts) == 1 and len(parts[0]) == 4:
                d = date(int(parts[0]), 1, 1)
                return d, "year"
        except ValueError:
            pass

    if precision in {"day", "month", "year"}:
        return None, precision
    return None, "day"


def _strip_railarc_from_rdf(rdf_elem: ET.Element) -> None:
    """Remove any existing railarc:* attributes/elements from an <rdf:RDF> tree."""
    railarc_prefix = f"{{{RAILARC_NS}}}"
    desc_tag = _qname(RDF_NS, "Description")
    about_attr = _qname(RDF_NS, "about")

    for desc in list(rdf_elem.findall(desc_tag)):
        for attr_key in list(desc.attrib.keys()):
            if attr_key.startswith(railarc_prefix):
                del desc.attrib[attr_key]
        for child in list(desc):
            if child.tag.startswith(railarc_prefix):
                desc.remove(child)
        # Drop description if it was solely a RailARC block
        remaining_attrs = [k for k in desc.attrib.keys() if k != about_attr]
        if not remaining_attrs and len(desc) == 0 and not (desc.text and desc.text.strip()):
            rdf_elem.remove(desc)


def _build_railarc_description(meta: PhotoMetadata) -> ET.Element:
    """Create the <rdf:Description> element containing RailARC metadata."""
    desc = ET.Element(_qname(RDF_NS, "Description"))
    desc.set(_qname(RDF_NS, "about"), "")
    desc.set(_qname(RAILARC_NS, "SchemaVersion"), RAILARC_SCHEMA_VERSION)

    mark = normalize_reporting_mark(meta.reporting_mark)
    number = normalize_equipment_number(meta.equipment_number)
    if mark:
        desc.set(_qname(RAILARC_NS, "ReportingMark"), mark)
    if number:
        desc.set(_qname(RAILARC_NS, "EquipmentNumber"), number)
    if meta.city.strip():
        desc.set(_qname(RAILARC_NS, "City"), meta.city.strip())
    if meta.state.strip():
        desc.set(_qname(RAILARC_NS, "State"), meta.state.strip())
    if meta.country.strip():
        desc.set(_qname(RAILARC_NS, "Country"), meta.country.strip().upper())

    precision = meta.date_precision if meta.date_precision in {"day", "month", "year", "unknown"} else "day"
    date_str = _format_xmp_date(meta.photo_date, precision)
    if date_str:
        desc.set(_qname(RAILARC_NS, "PhotoDate"), date_str)
    if date_str or precision == "unknown":
        desc.set(_qname(RAILARC_NS, "DatePrecision"), precision)

    if meta.contributor_name.strip():
        desc.set(_qname(RAILARC_NS, "ContributorName"), meta.contributor_name.strip())
    if meta.contributor_user_id.strip():
        desc.set(_qname(RAILARC_NS, "ContributorUserId"), meta.contributor_user_id.strip())
    if meta.license.strip():
        desc.set(_qname(RAILARC_NS, "License"), meta.license.strip())

    # Store Notes as a child element so multi-line text preserves newlines cleanly
    notes_clean = meta.notes.strip()
    if notes_clean:
        notes_el = ET.SubElement(desc, _qname(RAILARC_NS, "Notes"))
        notes_el.text = notes_clean

    # Secondary / other equipment in the image as a standard XMP rdf:Seq of Resource structs
    cleaned_other: list[EquipmentEntry] = []
    seen: set[EquipmentEntry] = set()
    for entry in meta.other_equipment:
        om = normalize_reporting_mark(entry.reporting_mark)
        on = normalize_equipment_number(entry.equipment_number)
        if not om or not on:
            continue
        norm = EquipmentEntry(reporting_mark=om, equipment_number=on)
        if norm not in seen:
            seen.add(norm)
            cleaned_other.append(norm)

    if cleaned_other:
        other_el = ET.SubElement(desc, _qname(RAILARC_NS, "OtherEquipment"))
        seq_el = ET.SubElement(other_el, _qname(RDF_NS, "Seq"))
        for entry in cleaned_other:
            li_el = ET.SubElement(seq_el, _qname(RDF_NS, "li"))
            li_el.set(_qname(RDF_NS, "parseType"), "Resource")
            mark_el = ET.SubElement(li_el, _qname(RAILARC_NS, "ReportingMark"))
            mark_el.text = entry.reporting_mark
            num_el = ET.SubElement(li_el, _qname(RAILARC_NS, "EquipmentNumber"))
            num_el.text = entry.equipment_number

    return desc


def _merge_railarc_into_xmp_xml(existing_xml_bytes: bytes | None, meta: PhotoMetadata) -> bytes:
    """Merge RailARC metadata into existing XMP XML (or create a new XMP packet)."""
    root: ET.Element | None = None
    rdf_elem: ET.Element | None = None

    if existing_xml_bytes:
        stripped = _XPACKET_RE.sub(b"", existing_xml_bytes).strip().rstrip(b"\x00")
        if stripped:
            try:
                parsed = ET.fromstring(stripped)
                if parsed.tag == _qname(XMPMETA_NS, "xmpmeta"):
                    root = parsed
                    rdf_elem = root.find(_qname(RDF_NS, "RDF"))
                elif parsed.tag == _qname(RDF_NS, "RDF"):
                    root = ET.Element(_qname(XMPMETA_NS, "xmpmeta"))
                    root.append(parsed)
                    rdf_elem = parsed
            except ET.ParseError:
                root = None
                rdf_elem = None

    if root is None:
        root = ET.Element(_qname(XMPMETA_NS, "xmpmeta"))
    if rdf_elem is None:
        rdf_elem = ET.SubElement(root, _qname(RDF_NS, "RDF"))

    _strip_railarc_from_rdf(rdf_elem)
    rdf_elem.append(_build_railarc_description(meta))

    ET.indent(root, space="  ")
    xml_body = ET.tostring(root, encoding="unicode")
    packet = f"{_XPACKET_HEAD}{xml_body}{_XPACKET_TAIL}"
    return packet.encode("utf-8")


def _atomic_write_jpeg(
    jpeg_path: Path,
    new_bytes: bytes,
    *,
    preserve_mtime: bool = True,
) -> None:
    st = jpeg_path.stat()
    tmp_path = jpeg_path.with_name(
        f".{jpeg_path.name}.{os.getpid()}.{threading.get_ident()}.xmp.tmp"
    )
    try:
        with tmp_path.open("wb") as fh:
            fh.write(new_bytes)
        if preserve_mtime:
            try:
                os.utime(tmp_path, ns=(st.st_atime_ns, st.st_mtime_ns))
            except OSError:
                pass
        os.replace(tmp_path, jpeg_path)
    finally:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _find_xmp_insert_index(segments: list[tuple[int, bytes]]) -> int:
    """Insert new XMP APP1 right after EXIF APP1 (or APP0 JFIF) per JPEG convention."""
    insert_at = 0
    for idx, (marker, payload) in enumerate(segments):
        if marker == _APP0:
            insert_at = idx + 1
        elif marker == _APP1 and payload.startswith(_EXIF_APP1_HEADER):
            insert_at = idx + 1
    return insert_at


def write_railarc_xmp(
    jpeg_path: Path,
    meta: PhotoMetadata,
    *,
    preserve_mtime: bool = True,
) -> bytes | None:
    """Losslessly embed or update the railarc.org XMP block in a JPEG file.

    Returns the original raw XMP APP1 payload (or None if the file had no XMP
    segment), which can be passed to `restore_xmp_segment()` for Undo.
    """
    original_bytes = jpeg_path.read_bytes()
    segments, tail = _parse_jpeg_segments(original_bytes)

    xmp_idx: int | None = None
    original_xmp_payload: bytes | None = None
    for idx, (marker, payload) in enumerate(segments):
        if marker == _APP1 and payload.startswith(XMP_APP1_HEADER):
            xmp_idx = idx
            original_xmp_payload = payload
            break

    existing_xml = (
        original_xmp_payload[len(XMP_APP1_HEADER) :]
        if original_xmp_payload is not None
        else None
    )
    new_xml = _merge_railarc_into_xmp_xml(existing_xml, meta)
    new_payload = XMP_APP1_HEADER + new_xml
    if len(new_payload) > _MAX_APP1_PAYLOAD:
        raise ValueError(
            f"XMP metadata exceeds JPEG APP1 limit ({len(new_payload)} > {_MAX_APP1_PAYLOAD} bytes)."
        )

    if xmp_idx is not None:
        segments[xmp_idx] = (_APP1, new_payload)
    else:
        insert_idx = _find_xmp_insert_index(segments)
        segments.insert(insert_idx, (_APP1, new_payload))

    new_bytes = _assemble_jpeg(segments, tail)
    _atomic_write_jpeg(jpeg_path, new_bytes, preserve_mtime=preserve_mtime)
    return original_xmp_payload


def restore_xmp_segment(
    jpeg_path: Path,
    original_xmp_payload: bytes | None,
    *,
    preserve_mtime: bool = True,
) -> None:
    """Restore a JPEG's XMP APP1 segment to its pre-edit state (for Undo)."""
    current_bytes = jpeg_path.read_bytes()
    segments, tail = _parse_jpeg_segments(current_bytes)

    xmp_idx: int | None = None
    for idx, (marker, payload) in enumerate(segments):
        if marker == _APP1 and payload.startswith(XMP_APP1_HEADER):
            xmp_idx = idx
            break

    if original_xmp_payload is None:
        if xmp_idx is None:
            return
        segments.pop(xmp_idx)
    else:
        if xmp_idx is not None:
            segments[xmp_idx] = (_APP1, original_xmp_payload)
        else:
            segments.insert(_find_xmp_insert_index(segments), (_APP1, original_xmp_payload))

    new_bytes = _assemble_jpeg(segments, tail)
    _atomic_write_jpeg(jpeg_path, new_bytes, preserve_mtime=preserve_mtime)


def _get_railarc_scalar(desc: ET.Element, local: str) -> str:
    q = _qname(RAILARC_NS, local)
    if q in desc.attrib:
        return desc.attrib[q].strip()
    child = desc.find(q)
    if child is not None and child.text:
        return child.text.strip()
    return ""


def read_railarc_xmp(jpeg_path: Path) -> PhotoMetadata | None:
    """Read custom railarc.org XMP metadata from a JPEG file, if present."""
    try:
        payload = _extract_xmp_payload_from_file(jpeg_path)
    except OSError:
        return None
    if not payload or not payload.startswith(XMP_APP1_HEADER):
        return None

    xml_bytes = _XPACKET_RE.sub(b"", payload[len(XMP_APP1_HEADER) :]).strip().rstrip(b"\x00")
    if not xml_bytes:
        return None

    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None

    rdf_elem = (
        root
        if root.tag == _qname(RDF_NS, "RDF")
        else root.find(f".//{_qname(RDF_NS, 'RDF')}")
    )
    if rdf_elem is None:
        return None

    railarc_prefix = f"{{{RAILARC_NS}}}"
    found_railarc = False

    mark = ""
    number = ""
    city = ""
    state = ""
    country = ""
    raw_date = ""
    raw_precision = ""
    notes = ""
    contributor_name = ""
    contributor_user_id = ""
    image_license = ""
    other_equipment: list[EquipmentEntry] = []
    seen_other: set[EquipmentEntry] = set()

    for desc in rdf_elem.findall(_qname(RDF_NS, "Description")):
        has_ns = any(k.startswith(railarc_prefix) for k in desc.attrib) or any(
            c.tag.startswith(railarc_prefix) for c in desc
        )
        if not has_ns:
            continue
        found_railarc = True

        mark = _get_railarc_scalar(desc, "ReportingMark") or mark
        number = (
            _get_railarc_scalar(desc, "EquipmentNumber")
            or _get_railarc_scalar(desc, "CarNumber")
            or number
        )
        city = _get_railarc_scalar(desc, "City") or city
        state = _get_railarc_scalar(desc, "State") or state
        country = _get_railarc_scalar(desc, "Country") or country
        raw_date = _get_railarc_scalar(desc, "PhotoDate") or raw_date
        raw_precision = _get_railarc_scalar(desc, "DatePrecision") or raw_precision
        notes = _get_railarc_scalar(desc, "Notes") or notes
        contributor_name = _get_railarc_scalar(desc, "ContributorName") or contributor_name
        contributor_user_id = _get_railarc_scalar(desc, "ContributorUserId") or contributor_user_id
        image_license = _get_railarc_scalar(desc, "License") or image_license

        other_el = desc.find(_qname(RAILARC_NS, "OtherEquipment"))
        if other_el is not None:
            for li in other_el.findall(f".//{_qname(RDF_NS, 'li')}"):
                om = normalize_reporting_mark(_get_railarc_scalar(li, "ReportingMark"))
                on = normalize_equipment_number(
                    _get_railarc_scalar(li, "EquipmentNumber")
                    or _get_railarc_scalar(li, "CarNumber")
                )
                if om and on:
                    entry = EquipmentEntry(reporting_mark=om, equipment_number=on)
                    if entry not in seen_other:
                        seen_other.add(entry)
                        other_equipment.append(entry)

    if not found_railarc:
        return None

    parsed_date, precision = _parse_xmp_date(raw_date, raw_precision)
    return PhotoMetadata(
        reporting_mark=normalize_reporting_mark(mark),
        equipment_number=normalize_equipment_number(number),
        city=city,
        state=state,
        country=country.upper(),
        photo_date=parsed_date,
        date_precision=precision,
        other_equipment=other_equipment,
        notes=notes,
        contributor_name=contributor_name,
        contributor_user_id=contributor_user_id,
        license=image_license,
    )


def read_raw_xmp_xml(jpeg_path: Path) -> str | None:
    """Return the full raw XMP APP1 XML packet from a JPEG file, if present."""
    try:
        payload = _extract_xmp_payload_from_file(jpeg_path)
    except OSError:
        return None
    if not payload or not payload.startswith(XMP_APP1_HEADER):
        return None
    raw = payload[len(XMP_APP1_HEADER) :].rstrip(b"\x00").strip()
    if not raw:
        return None
    return raw.decode("utf-8", errors="replace")


def read_railarc_xmp_xml(jpeg_path: Path) -> str | None:
    """Return a pretty-printed XML view of the RailARC XMP block in a JPEG, if present."""
    raw = read_raw_xmp_xml(jpeg_path)
    if not raw:
        return None

    stripped = _XPACKET_RE.sub(b"", raw.encode("utf-8")).strip()
    if not stripped:
        return None

    try:
        root = ET.fromstring(stripped)
    except ET.ParseError:
        return None

    rdf_elem = (
        root
        if root.tag == _qname(RDF_NS, "RDF")
        else root.find(f".//{_qname(RDF_NS, 'RDF')}")
    )
    if rdf_elem is None:
        return None

    railarc_prefix = f"{{{RAILARC_NS}}}"
    desc_tag = _qname(RDF_NS, "Description")
    about_attr = _qname(RDF_NS, "about")

    out_root = ET.Element(_qname(XMPMETA_NS, "xmpmeta"))
    out_rdf = ET.SubElement(out_root, _qname(RDF_NS, "RDF"))
    found = False

    for desc in rdf_elem.findall(desc_tag):
        railarc_attrs = {k: v for k, v in desc.attrib.items() if k.startswith(railarc_prefix)}
        railarc_children = [c for c in desc if c.tag.startswith(railarc_prefix)]
        if not railarc_attrs and not railarc_children:
            continue
        found = True
        out_desc = ET.SubElement(out_rdf, desc_tag)
        out_desc.set(about_attr, desc.attrib.get(about_attr, ""))
        for k, v in railarc_attrs.items():
            out_desc.set(k, v)
        for child in railarc_children:
            out_desc.append(child)

    if not found:
        return None

    ET.indent(out_root, space="  ")
    return ET.tostring(out_root, encoding="unicode")
