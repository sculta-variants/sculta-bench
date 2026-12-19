#!/usr/bin/env python3
"""Independent Poppler-based PDF structural oracle.

Checks exported PDFs externally using `pdftotext -bbox-layout` and (by default)
`pdftoppm` rendered pixel verification for:
- `EMPTY_DOCUMENT`
- `MIN_PAGES`
- `PAGE_COUNT_MISMATCH`
- `MISSING_TERM`
- `OVERFLOW`
- `COLLISION`
- `FONT_SIZE_FLOOR`
- `CONTRAST` (rendered halo/glyph WCAG 2.1 verification)
- `EMPTY_PAGE`
"""

from __future__ import annotations

import argparse
import json
import re
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import zlib
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

OVERFLOW_TOLERANCE_PT = 0.5
COLLISION_MIN_AREA_PT2 = 1.0
WCAG_AA_NORMAL_RASTER = 4.0
WCAG_AA_LARGE = 3.0


@dataclass(frozen=True)
class WordBox:
    page: int
    text: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)


@dataclass(frozen=True)
class RgbImage:
    width: int
    height: int
    pixels: bytes

    def pixel_at(self, x: int, y: int) -> tuple[int, int, int]:
        cx = min(max(x, 0), self.width - 1)
        cy = min(max(y, 0), self.height - 1)
        off = (cy * self.width + cx) * 3
        return (self.pixels[off], self.pixels[off + 1], self.pixels[off + 2])


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _intersection_area(a: WordBox, b: WordBox) -> float:
    ix0 = max(a.x0, b.x0)
    iy0 = max(a.y0, b.y0)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def _srgb_to_linear(channel: int) -> float:
    c = max(0.0, min(1.0, channel / 255.0))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    return (
        0.2126 * _srgb_to_linear(rgb[0])
        + 0.7152 * _srgb_to_linear(rgb[1])
        + 0.0722 * _srgb_to_linear(rgb[2])
    )


def contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1 = relative_luminance(fg)
    l2 = relative_luminance(bg)
    bright, dark = (l1, l2) if l1 >= l2 else (l2, l1)
    return (bright + 0.05) / (dark + 0.05)


def decode_ppm(ppm_bytes: bytes) -> RgbImage:
    """Decodes a binary P6 PPM image produced by `pdftoppm`."""
    match = re.match(rb"^P6\s+(\d+)\s+(\d+)\s+(\d+)\s", ppm_bytes)
    if not match:
        raise ValueError("invalid P6 PPM header")
    width = int(match.group(1))
    height = int(match.group(2))
    maxval = int(match.group(3))
    if maxval != 255:
        raise ValueError(f"unsupported PPM maxval {maxval}, expected 255")
    payload = ppm_bytes[match.end() :]
    expected_len = width * height * 3
    if len(payload) < expected_len:
        raise ValueError(
            f"truncated PPM payload: expected {expected_len} bytes, got {len(payload)}"
        )
    return RgbImage(width=width, height=height, pixels=payload[:expected_len])


def decode_png_rgb(png_bytes: bytes) -> RgbImage:
    """Pure-Python PNG decoder supporting 8-bit Grayscale, RGB, Gray+Alpha, and RGBA."""
    if not png_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ValueError("invalid PNG signature")

    pos = 8
    width = height = bit_depth = color_type = 0
    idat_chunks: list[bytes] = []

    while pos + 8 <= len(png_bytes):
        length = struct.unpack(">I", png_bytes[pos : pos + 4])[0]
        ctype = png_bytes[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        if data_end + 4 > len(png_bytes):
            raise ValueError("truncated PNG chunk")
        chunk = png_bytes[data_start:data_end]
        pos = data_end + 4

        if ctype == b"IHDR":
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(
                ">IIBBBBB", chunk
            )
            if bit_depth != 8 or comp != 0 or filt != 0 or interlace != 0:
                raise ValueError("unsupported PNG IHDR format")
        elif ctype == b"IDAT":
            idat_chunks.append(chunk)
        elif ctype == b"IEND":
            break

    bpp_map = {0: 1, 2: 3, 4: 2, 6: 4}
    if color_type not in bpp_map:
        raise ValueError(f"unsupported PNG color type {color_type}")
    bpp = bpp_map[color_type]

    raw = zlib.decompress(b"".join(idat_chunks))
    stride = width * bpp
    prev_row = bytearray(stride)
    rgb = bytearray(width * height * 3)
    src = 0
    dst = 0

    for _y in range(height):
        filt_type = raw[src]
        src += 1
        row = bytearray(raw[src : src + stride])
        src += stride

        if filt_type == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif filt_type == 2:
            for i in range(stride):
                row[i] = (row[i] + prev_row[i]) & 0xFF
        elif filt_type == 3:
            for i in range(stride):
                left = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif filt_type == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev_row[i]
                c = prev_row[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF

        if color_type == 2:
            rgb[dst : dst + width * 3] = row
            dst += width * 3
        elif color_type == 6:
            for x in range(0, stride, 4):
                a = row[x + 3] / 255.0
                inv = 1.0 - a
                rgb[dst] = round(row[x] * a + 255.0 * inv)
                rgb[dst + 1] = round(row[x + 1] * a + 255.0 * inv)
                rgb[dst + 2] = round(row[x + 2] * a + 255.0 * inv)
                dst += 3
        elif color_type == 0:
            for x in range(stride):
                v = row[x]
                rgb[dst : dst + 3] = bytes((v, v, v))
                dst += 3
        elif color_type == 4:
            for x in range(0, stride, 2):
                v = row[x]
                a = row[x + 1] / 255.0
                c_val = round(v * a + 255.0 * (1.0 - a))
                rgb[dst : dst + 3] = bytes((c_val, c_val, c_val))
                dst += 3

        prev_row = row

    return RgbImage(width=width, height=height, pixels=bytes(rgb))


def _has_tall_glyph(word: str) -> bool:
    alnum = [ch for ch in word if ch.isalnum()]
    if len(alnum) < 2:
        return False
    return any(ch.isupper() or ch.isdigit() or ch in "bdfhkltpgjqy" for ch in alnum)


def _line_words_groups(page_elem: ET.Element) -> list[list[WordBox]]:
    """Collects word groups per line element when present, else all words on the page."""
    lines: list[list[WordBox]] = []
    for elem in page_elem.iter():
        if _local_name(elem.tag) == "line":
            group = [
                WordBox(
                    page=0,
                    text=(child.text or "").strip(),
                    x0=float(child.attrib["xMin"]),
                    y0=float(child.attrib["yMin"]),
                    x1=float(child.attrib["xMax"]),
                    y1=float(child.attrib["yMax"]),
                )
                for child in elem
                if _local_name(child.tag) == "word"
            ]
            if group:
                lines.append(group)
    if lines:
        return lines
    flat = [
        WordBox(
            page=0,
            text=(child.text or "").strip(),
            x0=float(child.attrib["xMin"]),
            y0=float(child.attrib["yMin"]),
            x1=float(child.attrib["xMax"]),
            y1=float(child.attrib["yMax"]),
        )
        for child in page_elem.iter()
        if _local_name(child.tag) == "word"
    ]
    return [[w] for w in flat]


def _extract_bbox_data(
    xml_text: str,
    min_pages: int | None = None,
    required_terms: Sequence[str] | None = None,
    min_font_pt: float | None = None,
    *,
    expected_pages: int | None = None,
) -> tuple[dict, list[tuple[float, float, list[WordBox]]]]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"failed to parse pdftotext bbox XML: {exc}") from exc

    errors: list[dict] = []
    warnings: list[dict] = []
    page_count = 0
    word_count = 0
    all_words_text: list[str] = []
    page_records: list[tuple[float, float, list[WordBox]]] = []

    for elem in root.iter():
        if _local_name(elem.tag) != "page":
            continue
        page_count += 1
        page_w = float(elem.attrib.get("width", "0"))
        page_h = float(elem.attrib.get("height", "0"))
        words: list[WordBox] = []

        for child in elem.iter():
            if _local_name(child.tag) != "word":
                continue
            word_count += 1
            text = (child.text or "").strip()
            if text:
                all_words_text.append(text)
            word = WordBox(
                page=page_count,
                text=text,
                x0=float(child.attrib["xMin"]),
                y0=float(child.attrib["yMin"]),
                x1=float(child.attrib["xMax"]),
                y1=float(child.attrib["yMax"]),
            )
            words.append(word)

            overflow = max(
                0.0,
                -word.x0,
                -word.y0,
                word.x1 - page_w,
                word.y1 - page_h,
            )
            if overflow > OVERFLOW_TOLERANCE_PT:
                errors.append(
                    {
                        "code": "OVERFLOW",
                        "severity": "error",
                        "page": page_count,
                        "text": word.text,
                        "bbox": [word.x0, word.y0, word.x1, word.y1],
                        "measured": round(overflow, 3),
                        "limit": OVERFLOW_TOLERANCE_PT,
                        "message": (
                            f"Word `{word.text}` on page {page_count} extends {overflow:.2f}pt "
                            f"outside page bounds ({page_w:.1f}x{page_h:.1f}pt)."
                        ),
                    }
                )

        if min_font_pt is not None and min_font_pt > 0.0:
            floor = 0.70 * min_font_pt
            for line_words in _line_words_groups(elem):
                tall_heights = [w.height for w in line_words if _has_tall_glyph(w.text)]
                if not tall_heights:
                    continue
                max_h = max(tall_heights)
                if max_h + 0.05 < floor:
                    sample_word = line_words[0]
                    errors.append(
                        {
                            "code": "FONT_SIZE_FLOOR",
                            "severity": "error",
                            "page": page_count,
                            "text": sample_word.text,
                            "bbox": [
                                sample_word.x0,
                                sample_word.y0,
                                sample_word.x1,
                                sample_word.y1,
                            ],
                            "measured": round(max_h, 2),
                            "limit": round(floor, 2),
                            "message": (
                                f"Line starting `{sample_word.text}` on page {page_count} renders at "
                                f"{max_h:.2f}pt box height (< {floor:.2f}pt floor for {min_font_pt:.1f}pt)."
                            ),
                        }
                    )

        words_sorted = sorted(words, key=lambda w: w.x0)
        for i, w1 in enumerate(words_sorted):
            for w2 in words_sorted[i + 1 :]:
                if w2.x0 >= w1.x1:
                    break
                min_h = max(1.0, min(w1.height, w2.height))
                same_line = abs(w1.y0 - w2.y0) <= 0.25 * min_h
                if same_line:
                    horiz_overlap = max(0.0, min(w1.x1, w2.x1) - max(w1.x0, w2.x0))
                    if horiz_overlap <= 0.35 * min_h:
                        continue
                else:
                    vert_overlap = max(0.0, min(w1.y1, w2.y1) - max(w1.y0, w2.y0))
                    if vert_overlap <= 0.15 * min_h:
                        continue
                area = _intersection_area(w1, w2)
                if area > COLLISION_MIN_AREA_PT2:
                    errors.append(
                        {
                            "code": "COLLISION",
                            "severity": "error",
                            "page": page_count,
                            "text": f"{w1.text} <-> {w2.text}",
                            "bbox": [
                                max(w1.x0, w2.x0),
                                max(w1.y0, w2.y0),
                                min(w1.x1, w2.x1),
                                min(w1.y1, w2.y1),
                            ],
                            "measured": round(area, 3),
                            "limit": COLLISION_MIN_AREA_PT2,
                            "message": (
                                f"Words `{w1.text}` and `{w2.text}` collide on page {page_count} "
                                f"(overlap {area:.2f}pt^2)."
                            ),
                        }
                    )

        page_records.append((page_w, page_h, words))

    if page_count == 0 or word_count == 0:
        errors.append(
            {
                "code": "EMPTY_DOCUMENT",
                "severity": "error",
                "page": page_count,
                "measured": float(word_count),
                "limit": 1.0,
                "message": f"PDF contains {page_count} pages and {word_count} extracted words.",
            }
        )
    elif min_pages is not None and page_count < min_pages:
        errors.append(
            {
                "code": "MIN_PAGES",
                "severity": "error",
                "page": page_count,
                "measured": float(page_count),
                "limit": float(min_pages),
                "message": f"PDF has {page_count} pages, below required min_pages={min_pages}.",
            }
        )

    if expected_pages is not None and page_count != expected_pages:
        errors.append(
            {
                "code": "PAGE_COUNT_MISMATCH",
                "severity": "error",
                "page": page_count,
                "measured": float(page_count),
                "limit": float(expected_pages),
                "message": f"PDF has {page_count} pages, expected exactly {expected_pages}.",
            }
        )

    if required_terms:
        joined = re.sub(r"\s+", " ", " ".join(all_words_text)).lower()
        for term in required_terms:
            clean_term = term.strip()
            if clean_term and clean_term.lower() not in joined:
                errors.append(
                    {
                        "code": "MISSING_TERM",
                        "severity": "error",
                        "text": clean_term,
                        "message": f"Required term `{clean_term}` is missing from PDF text.",
                    }
                )

    verdict = {
        "ok": len(errors) == 0,
        "pages": page_count,
        "word_count": word_count,
        "errors": errors,
        "warnings": warnings,
    }
    return verdict, page_records


def grade_bbox_xml(
    xml_text: str,
    min_pages: int | None = None,
    required_terms: Sequence[str] | None = None,
    min_font_pt: float | None = None,
    *,
    expected_pages: int | None = None,
) -> dict:
    """Grades `pdftotext -bbox-layout` XHTML output independently of the PDF producer."""
    verdict, _ = _extract_bbox_data(
        xml_text,
        min_pages=min_pages,
        required_terms=required_terms,
        min_font_pt=min_font_pt,
        expected_pages=expected_pages,
    )
    return verdict


def grade_page_pixels(
    img: RgbImage,
    page_num: int,
    page_w_pt: float,
    page_h_pt: float,
    words: Sequence[WordBox],
) -> list[dict]:
    """Independently verifies non-blank raster density and rendered word contrast on `img`."""
    if page_w_pt <= 0.0 or page_h_pt <= 0.0 or img.width <= 0 or img.height <= 0:
        return []

    # Check non-empty page ink against corner pixel background.
    corner = img.pixel_at(2, 2)
    stride_x = max(1, img.width // 160)
    stride_y = max(1, img.height // 120)
    total_samples = 0
    non_bg_samples = 0
    for y in range(0, img.height, stride_y):
        for x in range(0, img.width, stride_x):
            total_samples += 1
            r, g, b = img.pixel_at(x, y)
            if (
                max(abs(r - corner[0]), abs(g - corner[1]), abs(b - corner[2])) > 20
            ):
                non_bg_samples += 1

    errors: list[dict] = []
    if total_samples > 0 and (non_bg_samples / total_samples) < 0.002 and words:
        errors.append(
            {
                "code": "EMPTY_PAGE",
                "severity": "error",
                "page": page_num,
                "measured": round(non_bg_samples / total_samples, 5),
                "limit": 0.002,
                "message": f"Rendered page {page_num} appears blank (<0.2% non-background pixels).",
            }
        )
        return errors

    sx = img.width / page_w_pt
    sy = img.height / page_h_pt
    flagged_positions: set[tuple[int, int]] = set()

    for word in words:
        if word.width < 8.0 or word.height < 7.5:
            continue
        if sum(1 for c in word.text if c.isalnum()) < 2:
            continue

        x0 = max(0, min(img.width - 1, int(word.x0 * sx)))
        y0 = max(0, min(img.height - 1, int(word.y0 * sy)))
        x1 = max(x0 + 1, min(img.width, int(word.x1 * sx) + 1))
        y1 = max(y0 + 1, min(img.height, int(word.y1 * sy) + 1))

        # Sample perimeter halo 2-3px outside word bbox to estimate background RGB.
        hx0 = max(0, x0 - 3)
        hy0 = max(0, y0 - 3)
        hx1 = min(img.width, x1 + 3)
        hy1 = min(img.height, y1 + 3)
        halo: list[tuple[int, int, int]] = []
        for hx in range(hx0, hx1):
            if hy0 < y0:
                halo.append(img.pixel_at(hx, hy0))
            if y1 < hy1:
                halo.append(img.pixel_at(hx, hy1 - 1))
        for hy in range(y0, y1):
            if hx0 < x0:
                halo.append(img.pixel_at(hx0, hy))
            if x1 < hx1:
                halo.append(img.pixel_at(x1 - 1, hy))

        if len(halo) < 4:
            continue

        halo_sorted = sorted(halo, key=relative_luminance)
        bg_rgb = halo_sorted[len(halo_sorted) // 2]

        # Scan interior pixels densely (1x1 up to 16,384 px) to avoid horizontal
        # stride Nyquist aliasing on monospace words, tracking the 2nd highest contrast
        # pixel with early exit once the floor is cleared.
        limit = WCAG_AA_LARGE if word.height >= 14.0 else WCAG_AA_NORMAL_RASTER
        box_w = x1 - x0
        box_h = y1 - y0
        if box_w * box_h <= 16384:
            step_ix = 1
            step_iy = 1
        else:
            step_ix = 2
            step_iy = 2
        best_1 = 1.0
        best_2 = 1.0
        passed = False
        for py in range(y0, y1, step_iy):
            for px in range(x0, x1, step_ix):
                r = contrast_ratio(img.pixel_at(px, py), bg_rgb)
                if r >= best_1:
                    best_2 = best_1
                    best_1 = r
                elif r > best_2:
                    best_2 = r
                if best_2 + 1e-6 >= limit:
                    passed = True
                    break
            if passed:
                break
        if passed:
            continue
        peak_ratio = best_2 if (box_w * box_h) >= 2 else best_1
        if peak_ratio + 1e-6 < limit:
            bucket = (int(word.x0 // 20), int(word.y0 // 12))
            if bucket in flagged_positions:
                continue
            flagged_positions.add(bucket)
            errors.append(
                {
                    "code": "CONTRAST",
                    "severity": "error",
                    "page": page_num,
                    "text": word.text,
                    "bbox": [word.x0, word.y0, word.x1, word.y1],
                    "measured": round(peak_ratio, 2),
                    "limit": limit,
                    "message": (
                        f"Rendered contrast {peak_ratio:.2f}:1 for `{word.text}` on page {page_num} "
                        f"is below raster AA floor {limit:.1f}:1 (bg={bg_rgb})."
                    ),
                }
            )

    return errors


def grade_pdf(
    pdf_path: Path,
    min_pages: int | None = None,
    required_terms: Sequence[str] | None = None,
    min_font_pt: float | None = None,
    check_pixels: bool = True,
    *,
    expected_pages: int | None = None,
) -> dict:
    """Runs `pdftotext -bbox-layout` (and optional `pdftoppm` pixel verification) on `pdf_path`."""
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    proc = subprocess.run(
        ["pdftotext", "-bbox-layout", str(pdf_path), "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"pdftotext failed (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    verdict, page_records = _extract_bbox_data(
        proc.stdout,
        min_pages=min_pages,
        required_terms=required_terms,
        min_font_pt=min_font_pt,
        expected_pages=expected_pages,
    )

    if check_pixels and page_records:
        with tempfile.TemporaryDirectory(prefix="sculta_pdf_oracle_") as tmpdir:
            prefix = Path(tmpdir) / "page"
            ppm_proc = subprocess.run(
                ["pdftoppm", "-r", "96", str(pdf_path), str(prefix)],
                capture_output=True,
                text=True,
                check=False,
            )
            if ppm_proc.returncode != 0:
                raise RuntimeError(
                    f"pdftoppm failed (exit {ppm_proc.returncode}): {ppm_proc.stderr.strip()}"
                )
            ppm_files = sorted(
                Path(tmpdir).glob("page-*.ppm"),
                key=lambda p: int(p.stem.rsplit("-", 1)[-1]),
            )
            for idx, (page_w, page_h, words) in enumerate(page_records):
                if idx >= len(ppm_files):
                    break
                img = decode_ppm(ppm_files[idx].read_bytes())
                px_errors = grade_page_pixels(img, idx + 1, page_w, page_h, words)
                verdict["errors"].extend(px_errors)

        verdict["ok"] = len(verdict["errors"]) == 0

    return verdict


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Independent Poppler PDF structural oracle for Gate 1."
    )
    parser.add_argument("pdf", type=Path, help="Path to PDF file to verify")
    parser.add_argument(
        "--min-pages",
        type=int,
        default=None,
        help="Minimum expected page count",
    )
    parser.add_argument(
        "--expected-pages",
        type=int,
        help="Require exactly this positive number of pages",
    )
    parser.add_argument(
        "--min-font-pt",
        type=float,
        default=None,
        help="Minimum readable font floor in points",
    )
    parser.add_argument(
        "--require-term",
        action="append",
        default=[],
        help="Case-insensitive term that must appear in extracted PDF text (repeatable)",
    )
    parser.add_argument(
        "--no-pixels",
        action="store_true",
        help="Skip rendered `pdftoppm` pixel contrast verification",
    )
    args = parser.parse_args(argv)
    if args.expected_pages is not None and args.expected_pages < 1:
        parser.error("--expected-pages must be a positive integer")

    try:
        verdict = grade_pdf(
            args.pdf,
            min_pages=args.min_pages,
            required_terms=args.require_term,
            min_font_pt=args.min_font_pt,
            check_pixels=not args.no_pixels,
            expected_pages=args.expected_pages,
        )
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2

    print(json.dumps(verdict, indent=2))
    return 0 if verdict["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
