#!/usr/bin/env python3
"""Independent external SVG structural & visual oracle (`usvg` + `resvg`).

Grades exported SVGs completely independently of their producer (`sculta-2d`,
`d2`, Graphviz `dot`, or raw LLM-authored SVGs) using stock `usvg 0.51.0`
path/transform simplification and `resvg 0.51.0` `--query-all` exact bounding
boxes + supersampled PNG rasterization with bench-owned OFL fonts alongside
system fonts. Zero calls to `sculta-2d` and zero reliance on `data-sculta-*`
attributes.

Universal checks:
- `INVALID_SVG` / `EMPTY_DOCUMENT`
- `MISSING_TERM` (token-boundary match over visible text runs)
- `CLIPPING` (viewport, `<clipPath>` / nested `<svg>`, painted stroke expansion, `wire` frames)
- `TEXT_OVERLAP` (distinct texts + repositioned colliding `<tspan>` chunks)
- `TEXT_ON_LINE` (effective mask/fill-rule/dash + `resvg` A/B pixel verification)
- `NODE_OVERLAP` (non-nested peer filled & outlined solid shapes)
- `FONT_SIZE_FLOOR` (per-run vertical em axis height)
- `CONTRAST` (3x supersampled PNG halo vs glyph ink WCAG 2.1, CSS px thresholds)
- `UNCONNECTED` (`figure`/`arch`/`wire` floating connector endpoints > 12px)

Pack-specific checks:
- `arch`: `CROSSING_BUDGET` (per-subpath + vertex crossings), `ZONE_ENCLOSURE`
- `plan`: `EGRESS_BLOCKED` (unified paint-order 2D grid BFS), `DOOR_CLEARANCE`
- `wire`: `TARGET_SIZE` (filled + outlined clipped leaves) + screen-frame `CLIPPING`
- `cad2d`: non-annotation part geometry + dimension legibility/non-overlap

CLI exit codes:
- `0`: clean pass
- `2`: CLI/IO error, invalid numeric flags, missing file/fonts/tools, timeout, or OOM
- `3`: structural defect (including malformed SVG XML)
"""

from __future__ import annotations

import argparse
import copy
import functools
import hashlib
import json
import math
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zlib
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

try:
    from oracles.pdf_oracle import (
        RgbImage,
        contrast_ratio,
        decode_png_rgb,
        relative_luminance,
    )
except ImportError:
    from pdf_oracle import (  # type: ignore[no-redef]
        RgbImage,
        contrast_ratio,
        decode_png_rgb,
        relative_luminance,
    )

VALID_PACKS = ("figure", "arch", "plan", "cad2d", "wire")
BENCH_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BUNDLED_FONTS_DIR = BENCH_ROOT / "fonts"

CLIP_TOLERANCE_PX = 1.5
TEXT_OVERLAP_MIN_AREA_PX2 = 2.0
TEXT_OVERLAP_MIN_RATIO = 0.15
NODE_OVERLAP_FLUSH_TOL_PX = 2.0
CONTAINMENT_TOL_PX = 2.0
CONTAINMENT_MIN_AREA_RATIO = 1.15
UNCONNECTED_MIN_LEN_PX = 14.0
UNCONNECTED_SNAP_PX = 12.0
WCAG_AA_NORMAL_RASTER = 4.0
WCAG_AA_LARGE = 3.0
WCAG_LARGE_NORMAL_PX = 24.0
WCAG_LARGE_BOLD_PX = 14.0 * 96.0 / 72.0  # 18.6667 CSS px (14 pt bold)
VISIBLE_STROKE_MIN_CONTRAST = 1.5
SUBPROCESS_TIMEOUT_SEC = 30.0
PLAN_BFS_MAX_CELLS = 250_000
DEFAULT_CONTRAST_MAX_ZOOM = 3.0
DEFAULT_CONTRAST_MAX_DIM = 6000.0

NON_RENDERING_TAGS = frozenset(
    {
        "defs",
        "clipPath",
        "mask",
        "pattern",
        "marker",
        "symbol",
        "linearGradient",
        "radialGradient",
        "filter",
        "title",
        "desc",
        "metadata",
        "style",
        "script",
    }
)

NAMED_COLORS: dict[str, tuple[int, int, int]] = {
    "aliceblue": (240, 248, 255),
    "antiquewhite": (250, 235, 215),
    "aqua": (0, 255, 255),
    "aquamarine": (127, 255, 212),
    "azure": (240, 255, 255),
    "beige": (245, 245, 220),
    "black": (0, 0, 0),
    "blue": (0, 0, 255),
    "brown": (165, 42, 42),
    "coral": (255, 127, 80),
    "cornflowerblue": (100, 149, 237),
    "crimson": (220, 20, 60),
    "cyan": (0, 255, 255),
    "darkblue": (0, 0, 139),
    "darkcyan": (0, 139, 139),
    "darkgray": (169, 169, 169),
    "darkgreen": (0, 100, 0),
    "darkgrey": (169, 169, 169),
    "darkred": (139, 0, 0),
    "darkslategray": (47, 79, 79),
    "darkslategrey": (47, 79, 79),
    "dimgray": (105, 105, 105),
    "dimgrey": (105, 105, 105),
    "dodgerblue": (30, 144, 255),
    "firebrick": (178, 34, 34),
    "forestgreen": (34, 139, 34),
    "fuchsia": (255, 0, 255),
    "gainsboro": (220, 220, 220),
    "ghostwhite": (248, 248, 255),
    "gold": (255, 215, 0),
    "gray": (128, 128, 128),
    "green": (0, 128, 0),
    "grey": (128, 128, 128),
    "indigo": (75, 0, 130),
    "ivory": (255, 255, 240),
    "khaki": (240, 230, 140),
    "lavender": (230, 230, 250),
    "lightblue": (173, 216, 230),
    "lightgray": (211, 211, 211),
    "lightgreen": (144, 238, 144),
    "lightgrey": (211, 211, 211),
    "lightslategray": (119, 136, 153),
    "lightslategrey": (119, 136, 153),
    "lime": (0, 255, 0),
    "linen": (250, 240, 230),
    "magenta": (255, 0, 255),
    "maroon": (128, 0, 0),
    "midnightblue": (25, 25, 112),
    "navy": (0, 0, 128),
    "olive": (128, 128, 0),
    "orange": (255, 165, 0),
    "orangered": (255, 69, 0),
    "pink": (255, 192, 203),
    "purple": (128, 0, 128),
    "red": (255, 0, 0),
    "royalblue": (65, 105, 225),
    "seagreen": (46, 139, 87),
    "silver": (192, 192, 192),
    "skyblue": (135, 206, 235),
    "slateblue": (106, 90, 205),
    "slategray": (112, 128, 144),
    "slategrey": (112, 128, 144),
    "snow": (255, 250, 250),
    "steelblue": (70, 130, 180),
    "tan": (210, 180, 140),
    "teal": (0, 128, 128),
    "tomato": (255, 99, 71),
    "turquoise": (64, 224, 208),
    "violet": (238, 130, 238),
    "wheat": (245, 222, 179),
    "white": (255, 255, 255),
    "whitesmoke": (245, 245, 245),
    "yellow": (255, 255, 0),
}

Matrix = tuple[float, float, float, float, float, float]
IDENTITY_MATRIX: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


@dataclass(frozen=True)
class BBox:
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def w(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def h(self) -> float:
        return max(0.0, self.y1 - self.y0)

    @property
    def area(self) -> float:
        return self.w * self.h

    @property
    def cx(self) -> float:
        return 0.5 * (self.x0 + self.x1)

    @property
    def cy(self) -> float:
        return 0.5 * (self.y0 + self.y1)

    def as_list(self) -> list[float]:
        return [
            round(self.x0, 2),
            round(self.y0, 2),
            round(self.x1, 2),
            round(self.y1, 2),
        ]

    def contains_point(self, x: float, y: float, tol: float = 0.0) -> bool:
        return (
            self.x0 - tol <= x <= self.x1 + tol and self.y0 - tol <= y <= self.y1 + tol
        )

    def overlaps(self, other: BBox, tol: float = 0.0) -> bool:
        """True if two bboxes touch or overlap, including zero-width/zero-height H/V lines."""
        return not (
            self.x1 + tol < other.x0
            or other.x1 + tol < self.x0
            or self.y1 + tol < other.y0
            or other.y1 + tol < self.y0
        )

    def intersection(self, other: BBox) -> tuple[float, float, float]:
        ix0 = max(self.x0, other.x0)
        iy0 = max(self.y0, other.y0)
        ix1 = min(self.x1, other.x1)
        iy1 = min(self.y1, other.y1)
        if ix1 <= ix0 or iy1 <= iy0:
            return (0.0, 0.0, 0.0)
        iw = ix1 - ix0
        ih = iy1 - iy0
        return (iw, ih, iw * ih)

    def intersect_box(self, other: BBox) -> BBox:
        ix0 = max(self.x0, other.x0)
        iy0 = max(self.y0, other.y0)
        ix1 = min(self.x1, other.x1)
        iy1 = min(self.y1, other.y1)
        if ix1 <= ix0 or iy1 <= iy0:
            return BBox(ix0, iy0, ix0, iy0)
        return BBox(ix0, iy0, ix1, iy1)

    def expanded(self, pad: float) -> BBox:
        return BBox(self.x0 - pad, self.y0 - pad, self.x1 + pad, self.y1 + pad)


def _bbox_contains(outer: BBox, inner: BBox, tol: float = CONTAINMENT_TOL_PX) -> bool:
    return (
        outer.x0 - tol <= inner.x0
        and outer.y0 - tol <= inner.y0
        and outer.x1 + tol >= inner.x1
        and outer.y1 + tol >= inner.y1
    )


def _is_strict_container(
    outer: BBox,
    inner: BBox,
    tol: float = CONTAINMENT_TOL_PX,
    min_area_ratio: float = CONTAINMENT_MIN_AREA_RATIO,
) -> bool:
    return (
        inner.area > 0.0
        and outer.area >= min_area_ratio * inner.area
        and _bbox_contains(outer, inner, tol=tol)
    )


def _bbox_dist(a: BBox, b: BBox) -> float:
    dx = max(0.0, a.x0 - b.x1, b.x0 - a.x1)
    dy = max(0.0, a.y0 - b.y1, b.y0 - a.y1)
    return math.hypot(dx, dy)


def _point_to_bbox_dist(p: tuple[float, float], box: BBox) -> float:
    dx = max(box.x0 - p[0], 0.0, p[0] - box.x1)
    dy = max(box.y0 - p[1], 0.0, p[1] - box.y1)
    return math.hypot(dx, dy)


@dataclass
class Subpath:
    points: list[tuple[float, float]]
    closed: bool
    has_curves: bool = False

    @property
    def segments(self) -> list[tuple[tuple[float, float], tuple[float, float]]]:
        pts = self.points
        if len(pts) < 2:
            return []
        segs = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
        if self.closed and _dist(pts[-1], pts[0]) > 1e-6:
            segs.append((pts[-1], pts[0]))
        return segs

    @property
    def length(self) -> float:
        return sum(_dist(a, b) for a, b in self.segments)

    @property
    def signed_area(self) -> float:
        pts = self.points
        if len(pts) < 3:
            return 0.0
        acc = 0.0
        n = len(pts)
        for i in range(n):
            x0, y0 = pts[i]
            x1, y1 = pts[(i + 1) % n]
            acc += x0 * y1 - x1 * y0
        return 0.5 * acc

    @property
    def bbox(self) -> BBox:
        if not self.points:
            return BBox(0.0, 0.0, 0.0, 0.0)
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return BBox(min(xs), min(ys), max(xs), max(ys))

    @property
    def is_effectively_closed(self) -> bool:
        if len(self.points) < 3:
            return False
        if self.closed:
            return True
        return _dist(self.points[0], self.points[-1]) <= 1.0


@dataclass
class MaskShape:
    subpaths: list[Subpath]
    bbox: BBox
    fill_rgb: tuple[int, int, int]
    fill_opacity: float
    fill_rule: str


@dataclass
class MaskDef:
    mask_type: str  # "luminance" | "alpha"
    shapes: list[MaskShape]
    bounds: BBox | None = None


@dataclass
class PathItem:
    elem_id: str
    order: int
    parent_group_id: int | None
    bbox: BBox
    clip_bbox: BBox | None
    subpaths: list[Subpath]
    has_curves: bool
    fill_raw: str
    fill_rgb: tuple[int, int, int] | None
    fill_is_pattern: bool
    fill_opacity: float
    fill_rule: str
    stroke_raw: str
    stroke_rgb: tuple[int, int, int] | None
    stroke_opacity: float
    stroke_width: float
    is_dashed: bool
    dash_array: list[float]
    dash_offset: float
    opacity: float
    active_masks: list[tuple[MaskDef, Matrix]] = field(default_factory=list)
    has_mask: bool = False
    has_clip: bool = False
    has_filter: bool = False
    is_backdrop: bool = False
    is_label_pill: bool = False
    is_internal_divider: bool = False
    internal_divider_subpaths: set[int] = field(default_factory=set)

    @property
    def has_closed_area(self) -> bool:
        return any(
            sp.is_effectively_closed and abs(sp.signed_area) > 1e-2
            for sp in self.subpaths
        )

    @property
    def has_visible_fill(self) -> bool:
        if self.fill_opacity <= 0.01:
            return False
        if self.fill_raw.strip().lower() in ("", "none", "transparent"):
            return False
        return self.has_closed_area

    @property
    def has_visible_stroke(self) -> bool:
        if self.stroke_opacity <= 0.01 or self.stroke_width <= 0.0:
            return False
        return self.stroke_raw.strip().lower() not in ("", "none", "transparent")

    @property
    def open_subpaths(self) -> list[Subpath]:
        return [
            sp
            for sp in self.subpaths
            if (not sp.is_effectively_closed) and len(sp.points) >= 2
        ]

    @property
    def total_length(self) -> float:
        return sum(sp.length for sp in self.subpaths)


@dataclass
class TextRun:
    run_id: str
    parent_text_id: str
    chunk_index: int
    order: int
    text: str
    bbox: BBox
    clip_bbox: BBox | None
    font_px: float
    is_bold: bool
    fill_rgb: tuple[int, int, int] | None
    fill_opacity: float
    is_visible: bool = True
    contrast_ratio_measured: float | None = None


@dataclass
class TextItem:
    elem_id: str
    order: int
    parent_group_id: int | None
    text: str
    bbox: BBox
    clip_bbox: BBox | None
    min_font_px: float
    effective_font_px: float
    is_bold: bool
    fill_rgb: tuple[int, int, int] | None
    fill_opacity: float
    runs: list[TextRun] = field(default_factory=list)


@dataclass(frozen=True)
class _ConnectorSubpath:
    elem_id: str
    path_item: PathItem
    subpath_index: int
    subpath: Subpath
    points: list[tuple[float, float]]
    bbox: BBox


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _rgb_max_diff(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return max(abs(a[0] - b[0]), abs(a[1] - b[1]), abs(a[2] - b[2]))


def _blend_rgb(
    fg: tuple[int, int, int], bg: tuple[int, int, int], alpha: float
) -> tuple[int, int, int]:
    a = max(0.0, min(1.0, alpha))
    inv = 1.0 - a
    return (
        max(0, min(255, round(fg[0] * a + bg[0] * inv))),
        max(0, min(255, round(fg[1] * a + bg[1] * inv))),
        max(0, min(255, round(fg[2] * a + bg[2] * inv))),
    )


def _decode_png_rgb_fast(png_bytes: bytes) -> RgbImage:
    """Fast pure-stdlib PNG RGB decoder matching `pdf_oracle.decode_png_rgb` bit-for-bit."""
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
                return decode_png_rgb(png_bytes)
        elif ctype == b"IDAT":
            idat_chunks.append(chunk)
        elif ctype == b"IEND":
            break

    if color_type not in (2, 6) or width <= 0 or height <= 0:
        return decode_png_rgb(png_bytes)

    bpp = 4 if color_type == 6 else 3
    raw = zlib.decompress(b"".join(idat_chunks))
    stride = width * bpp
    if len(raw) < height * (stride + 1):
        raise ValueError("truncated PNG scanline data")

    zero_row = bytes(stride)
    full_alpha = b"\xff" * width
    prev_row = bytearray(stride)
    prev_rgb = bytearray(width * 3)
    rgb = bytearray(width * height * 3)
    row_rgb_len = width * 3
    src = 0
    dst = 0

    for _y in range(height):
        filt_type = raw[src]
        src += 1
        row_slice = raw[src : src + stride]
        src += stride

        if filt_type == 2 and row_slice == zero_row:
            rgb[dst : dst + row_rgb_len] = prev_rgb
            dst += row_rgb_len
            continue

        row = bytearray(row_slice)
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
        elif filt_type != 0:
            return decode_png_rgb(png_bytes)

        if color_type == 2:
            prev_rgb[:] = row
            rgb[dst : dst + row_rgb_len] = row
        else:
            if row[3::4] == full_alpha:
                prev_rgb[0::3] = row[0::4]
                prev_rgb[1::3] = row[1::4]
                prev_rgb[2::3] = row[2::4]
            else:
                out_i = 0
                for x in range(0, stride, 4):
                    a = row[x + 3] / 255.0
                    inv = 1.0 - a
                    prev_rgb[out_i] = round(row[x] * a + 255.0 * inv)
                    prev_rgb[out_i + 1] = round(row[x + 1] * a + 255.0 * inv)
                    prev_rgb[out_i + 2] = round(row[x + 2] * a + 255.0 * inv)
                    out_i += 3
            rgb[dst : dst + row_rgb_len] = prev_rgb

        dst += row_rgb_len
        prev_row = row

    return RgbImage(width=width, height=height, pixels=bytes(rgb))


def _parse_float(value: str | None, default: float) -> float:
    if value is None:
        return default
    raw = value.strip()
    if not raw:
        return default
    m = re.match(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)", raw)
    if not m:
        return default
    try:
        v = float(m.group(1))
        return v if math.isfinite(v) else default
    except ValueError:
        return default


def _parse_length_px(value: str | None) -> float | None:
    if value is None:
        return None
    raw = value.strip()
    if not raw:
        return None
    m = re.match(
        r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*(px|pt|mm|cm|in|pc|em|ex|%)?$",
        raw,
        re.IGNORECASE,
    )
    if not m:
        return None
    val = float(m.group(1))
    if not math.isfinite(val):
        return None
    unit = (m.group(2) or "px").lower()
    scale = {
        "px": 1.0,
        "pt": 96.0 / 72.0,
        "pc": 16.0,
        "in": 96.0,
        "cm": 96.0 / 2.54,
        "mm": 96.0 / 25.4,
        "em": 16.0,
        "ex": 8.0,
        "%": 1.0,
    }.get(unit, 1.0)
    return val * scale


def _parse_dasharray(raw: str | None, scale: float) -> list[float]:
    if not raw:
        return []
    cleaned = raw.strip().lower()
    if not cleaned or cleaned == "none":
        return []
    vals: list[float] = []
    for tok in re.split(r"[\s,]+", cleaned):
        if not tok:
            continue
        v = _parse_length_px(tok)
        if v is None or v < 0.0:
            return []
        vals.append(v * scale)
    if not vals or sum(vals) <= 1e-6:
        return []
    if len(vals) % 2 == 1:
        vals = vals + vals
    return vals


def _parse_color(value: str | None) -> tuple[int, int, int] | None:
    if value is None:
        return None
    raw = value.strip().lower()
    if not raw or raw in ("none", "transparent", "inherit", "currentcolor"):
        return None
    if raw.startswith("url("):
        return None
    if raw in NAMED_COLORS:
        return NAMED_COLORS[raw]
    if raw.startswith("#"):
        hx = raw[1:]
        if len(hx) == 3 and all(c in "0123456789abcdef" for c in hx):
            return (int(hx[0] * 2, 16), int(hx[1] * 2, 16), int(hx[2] * 2, 16))
        if len(hx) == 4 and all(c in "0123456789abcdef" for c in hx):
            return (int(hx[0] * 2, 16), int(hx[1] * 2, 16), int(hx[2] * 2, 16))
        if len(hx) in (6, 8) and all(c in "0123456789abcdef" for c in hx):
            return (int(hx[0:2], 16), int(hx[2:4], 16), int(hx[4:6], 16))
        return None
    m = re.match(r"^rgba?\(\s*([^)]+)\s*\)$", raw)
    if m:
        parts = [p.strip() for p in re.split(r"[\s,/]+", m.group(1)) if p.strip()]
        if len(parts) >= 3:
            rgb: list[int] = []
            for p in parts[:3]:
                if p.endswith("%"):
                    v = round(255.0 * float(p[:-1]) / 100.0)
                else:
                    v = round(float(p))
                rgb.append(max(0, min(255, v)))
            return (rgb[0], rgb[1], rgb[2])
    return None


def _mul_matrix(m1: Matrix, m2: Matrix) -> Matrix:
    a1, b1, c1, d1, e1, f1 = m1
    a2, b2, c2, d2, e2, f2 = m2
    return (
        a1 * a2 + c1 * b2,
        b1 * a2 + d1 * b2,
        a1 * c2 + c1 * d2,
        b1 * c2 + d1 * d2,
        a1 * e2 + c1 * f2 + e1,
        b1 * e2 + d1 * f2 + f1,
    )


def _apply_matrix(m: Matrix, x: float, y: float) -> tuple[float, float]:
    a, b, c, d, e, f = m
    return (a * x + c * y + e, b * x + d * y + f)


def _transform_bbox(m: Matrix, box: BBox) -> BBox:
    corners = [
        _apply_matrix(m, box.x0, box.y0),
        _apply_matrix(m, box.x1, box.y0),
        _apply_matrix(m, box.x1, box.y1),
        _apply_matrix(m, box.x0, box.y1),
    ]
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    return BBox(min(xs), min(ys), max(xs), max(ys))


def _matrix_scale(m: Matrix) -> float:
    """Isotropic area-equivalent scale factor for stroke-width scaling."""
    a, b, c, d, _, _ = m
    det = abs(a * d - b * c)
    if det <= 1e-12:
        return max(math.hypot(a, b), math.hypot(c, d), 1.0)
    return math.sqrt(det)


def _matrix_font_height_scale(m: Matrix) -> float:
    """Vertical em-height axis scale (`||(c, d)||` for SVG matrix(a, b, c, d, e, f))."""
    _, _, c, d, _, _ = m
    return math.hypot(c, d)


def _parse_transform(attr: str | None) -> Matrix:
    if not attr:
        return IDENTITY_MATRIX
    cur = IDENTITY_MATRIX
    for match in re.finditer(r"([a-zA-Z]+)\s*\(([^)]*)\)", attr):
        fn = match.group(1).lower()
        nums = [
            float(x)
            for x in re.findall(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?", match.group(2))
        ]
        m: Matrix | None = None
        if fn == "matrix" and len(nums) == 6:
            m = (nums[0], nums[1], nums[2], nums[3], nums[4], nums[5])
        elif fn == "translate" and len(nums) >= 1:
            tx = nums[0]
            ty = nums[1] if len(nums) >= 2 else 0.0
            m = (1.0, 0.0, 0.0, 1.0, tx, ty)
        elif fn == "scale" and len(nums) >= 1:
            sx = nums[0]
            sy = nums[1] if len(nums) >= 2 else sx
            m = (sx, 0.0, 0.0, sy, 0.0, 0.0)
        elif fn == "rotate" and len(nums) >= 1:
            rad = math.radians(nums[0])
            cos_a = math.cos(rad)
            sin_a = math.sin(rad)
            rot = (cos_a, sin_a, -sin_a, cos_a, 0.0, 0.0)
            if len(nums) >= 3:
                cx, cy = nums[1], nums[2]
                m = _mul_matrix(
                    _mul_matrix((1.0, 0.0, 0.0, 1.0, cx, cy), rot),
                    (1.0, 0.0, 0.0, 1.0, -cx, -cy),
                )
            else:
                m = rot
        elif fn == "skewx" and len(nums) >= 1:
            m = (1.0, 0.0, math.tan(math.radians(nums[0])), 1.0, 0.0, 0.0)
        elif fn == "skewy" and len(nums) >= 1:
            m = (1.0, math.tan(math.radians(nums[0])), 0.0, 1.0, 0.0, 0.0)
        if m is not None:
            cur = _mul_matrix(cur, m)
    return cur


def _flatten_cubic(
    p0: tuple[float, float],
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    out: list[tuple[float, float]],
    tol: float = 0.5,
    depth: int = 0,
) -> None:
    if depth >= 7:
        out.append(p3)
        return
    dx = p3[0] - p0[0]
    dy = p3[1] - p0[1]
    denom = dx * dx + dy * dy
    if denom <= 1e-4:
        # Zero- or near-zero-chord cubic: check control-hull distance so loops
        # like `M100 180 C30 10 290 10 100 180 Z` subdivide rather than collapse.
        ctrl_dist = max(_dist(p0, p1), _dist(p0, p2))
        if ctrl_dist <= tol:
            out.append(p3)
            return
    else:
        d2 = abs((p1[0] - p3[0]) * dy - (p1[1] - p3[1]) * dx)
        d3 = abs((p2[0] - p3[0]) * dy - (p2[1] - p3[1]) * dx)
        if (d2 + d3) * (d2 + d3) <= tol * tol * denom:
            out.append(p3)
            return
    p01 = (0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]))
    p12 = (0.5 * (p1[0] + p2[0]), 0.5 * (p1[1] + p2[1]))
    p23 = (0.5 * (p2[0] + p3[0]), 0.5 * (p2[1] + p3[1]))
    p012 = (0.5 * (p01[0] + p12[0]), 0.5 * (p01[1] + p12[1]))
    p123 = (0.5 * (p12[0] + p23[0]), 0.5 * (p12[1] + p23[1]))
    p0123 = (0.5 * (p012[0] + p123[0]), 0.5 * (p012[1] + p123[1]))
    _flatten_cubic(p0, p01, p012, p0123, out, tol, depth + 1)
    _flatten_cubic(p0123, p123, p23, p3, out, tol, depth + 1)


def _flatten_arc(
    p0: tuple[float, float],
    rx: float,
    ry: float,
    phi_deg: float,
    large_arc: int,
    sweep: int,
    p1: tuple[float, float],
    out: list[tuple[float, float]],
) -> None:
    if _dist(p0, p1) < 1e-6:
        return
    rx = abs(rx)
    ry = abs(ry)
    if rx < 1e-6 or ry < 1e-6:
        out.append(p1)
        return
    phi = math.radians(phi_deg)
    cos_p = math.cos(phi)
    sin_p = math.sin(phi)
    dx2 = 0.5 * (p0[0] - p1[0])
    dy2 = 0.5 * (p0[1] - p1[1])
    x1p = cos_p * dx2 + sin_p * dy2
    y1p = -sin_p * dx2 + cos_p * dy2

    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1.0:
        s = math.sqrt(lam)
        rx *= s
        ry *= s

    num = max(0.0, rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p)
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(num / den) if den > 1e-12 else 0.0
    if large_arc == sweep:
        coef = -coef
    cxp = coef * (rx * y1p / ry)
    cyp = coef * (-ry * x1p / rx)
    cx = cos_p * cxp - sin_p * cyp + 0.5 * (p0[0] + p1[0])
    cy = sin_p * cxp + cos_p * cyp + 0.5 * (p0[1] + p1[1])

    def _vec_angle(ux: float, uy: float, vx: float, vy: float) -> float:
        dot = ux * vx + uy * vy
        mag = max(1e-12, math.hypot(ux, uy) * math.hypot(vx, vy))
        ang = math.acos(max(-1.0, min(1.0, dot / mag)))
        if ux * vy - uy * vx < 0:
            ang = -ang
        return ang

    ux, uy = (x1p - cxp) / rx, (y1p - cyp) / ry
    vx, vy = (-x1p - cxp) / rx, (-y1p - cyp) / ry
    theta1 = _vec_angle(1.0, 0.0, ux, uy)
    dtheta = _vec_angle(ux, uy, vx, vy)
    if sweep == 0 and dtheta > 0:
        dtheta -= 2.0 * math.pi
    elif sweep == 1 and dtheta < 0:
        dtheta += 2.0 * math.pi

    steps = max(4, min(64, int(math.ceil(abs(dtheta) / (math.pi / 12.0)))))
    for i in range(1, steps + 1):
        t = theta1 + dtheta * (i / steps)
        ct = math.cos(t)
        st = math.sin(t)
        px = cos_p * rx * ct - sin_p * ry * st + cx
        py = sin_p * rx * ct + cos_p * ry * st + cy
        out.append((px, py))


_NUM_RE = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")


def _parse_path_d(d: str, matrix: Matrix) -> tuple[list[Subpath], bool]:
    """Parses SVG path `d` into transformed flattened `Subpath` list."""
    subpaths: list[Subpath] = []
    has_curves = False
    cur_has_curves = False
    n = len(d)
    pos = 0
    scale = max(1e-3, _matrix_scale(matrix))
    local_tol = 0.5 / scale

    def _skip_ws_comma() -> None:
        nonlocal pos
        while pos < n and d[pos] in " \t\r\n,":
            pos += 1

    def _read_num() -> float | None:
        nonlocal pos
        _skip_ws_comma()
        m = _NUM_RE.match(d, pos)
        if not m:
            return None
        pos = m.end()
        return float(m.group(0))

    def _read_flag() -> int | None:
        nonlocal pos
        _skip_ws_comma()
        if pos < n and d[pos] in "01":
            v = int(d[pos])
            pos += 1
            return v
        return None

    cur_x, cur_y = 0.0, 0.0
    start_x, start_y = 0.0, 0.0
    last_ctrl_x, last_ctrl_y = 0.0, 0.0
    last_cmd = ""
    cmd = ""
    cur_pts: list[tuple[float, float]] = []

    def _flush(closed: bool) -> None:
        nonlocal cur_pts, cur_has_curves
        if cur_pts:
            t_pts = [_apply_matrix(matrix, x, y) for x, y in cur_pts]
            subpaths.append(Subpath(points=t_pts, closed=closed, has_curves=cur_has_curves))
            cur_pts = []
            cur_has_curves = False

    while pos < n:
        _skip_ws_comma()
        if pos >= n:
            break
        ch = d[pos]
        if ch.isalpha():
            cmd = ch
            pos += 1
        elif not cmd:
            break

        if cmd in ("M", "m"):
            x = _read_num()
            y = _read_num()
            if x is None or y is None:
                break
            _flush(closed=False)
            if cmd == "m":
                cur_x += x
                cur_y += y
            else:
                cur_x, cur_y = x, y
            start_x, start_y = cur_x, cur_y
            cur_pts = [(cur_x, cur_y)]
            last_cmd = cmd
            cmd = "l" if cmd == "m" else "L"
        elif cmd in ("L", "l"):
            x = _read_num()
            y = _read_num()
            if x is None or y is None:
                break
            if cmd == "l":
                cur_x += x
                cur_y += y
            else:
                cur_x, cur_y = x, y
            if not cur_pts:
                cur_pts = [(cur_x, cur_y)]
            else:
                cur_pts.append((cur_x, cur_y))
            last_cmd = cmd
        elif cmd in ("H", "h"):
            x = _read_num()
            if x is None:
                break
            cur_x = cur_x + x if cmd == "h" else x
            if not cur_pts:
                cur_pts = [(cur_x, cur_y)]
            else:
                cur_pts.append((cur_x, cur_y))
            last_cmd = cmd
        elif cmd in ("V", "v"):
            y = _read_num()
            if y is None:
                break
            cur_y = cur_y + y if cmd == "v" else y
            if not cur_pts:
                cur_pts = [(cur_x, cur_y)]
            else:
                cur_pts.append((cur_x, cur_y))
            last_cmd = cmd
        elif cmd in ("C", "c"):
            vals = [_read_num() for _ in range(6)]
            if any(v is None for v in vals):
                break
            x1, y1, x2, y2, x, y = vals  # type: ignore[misc]
            has_curves = True
            cur_has_curves = True
            if cmd == "c":
                x1 += cur_x
                y1 += cur_y
                x2 += cur_x
                y2 += cur_y
                x += cur_x
                y += cur_y
            if not cur_pts:
                cur_pts = [(cur_x, cur_y)]
            _flatten_cubic((cur_x, cur_y), (x1, y1), (x2, y2), (x, y), cur_pts, tol=local_tol)
            last_ctrl_x, last_ctrl_y = x2, y2
            cur_x, cur_y = x, y
            last_cmd = cmd
        elif cmd in ("S", "s"):
            vals = [_read_num() for _ in range(4)]
            if any(v is None for v in vals):
                break
            x2, y2, x, y = vals  # type: ignore[misc]
            has_curves = True
            cur_has_curves = True
            if last_cmd in ("C", "c", "S", "s"):
                x1 = 2.0 * cur_x - last_ctrl_x
                y1 = 2.0 * cur_y - last_ctrl_y
            else:
                x1, y1 = cur_x, cur_y
            if cmd == "s":
                x2 += cur_x
                y2 += cur_y
                x += cur_x
                y += cur_y
            if not cur_pts:
                cur_pts = [(cur_x, cur_y)]
            _flatten_cubic((cur_x, cur_y), (x1, y1), (x2, y2), (x, y), cur_pts, tol=local_tol)
            last_ctrl_x, last_ctrl_y = x2, y2
            cur_x, cur_y = x, y
            last_cmd = cmd
        elif cmd in ("Q", "q"):
            vals = [_read_num() for _ in range(4)]
            if any(v is None for v in vals):
                break
            qx, qy, x, y = vals  # type: ignore[misc]
            has_curves = True
            cur_has_curves = True
            if cmd == "q":
                qx += cur_x
                qy += cur_y
                x += cur_x
                y += cur_y
            c1x = cur_x + (2.0 / 3.0) * (qx - cur_x)
            c1y = cur_y + (2.0 / 3.0) * (qy - cur_y)
            c2x = x + (2.0 / 3.0) * (qx - x)
            c2y = y + (2.0 / 3.0) * (qy - y)
            if not cur_pts:
                cur_pts = [(cur_x, cur_y)]
            _flatten_cubic((cur_x, cur_y), (c1x, c1y), (c2x, c2y), (x, y), cur_pts, tol=local_tol)
            last_ctrl_x, last_ctrl_y = qx, qy
            cur_x, cur_y = x, y
            last_cmd = cmd
        elif cmd in ("T", "t"):
            vals = [_read_num() for _ in range(2)]
            if any(v is None for v in vals):
                break
            x, y = vals  # type: ignore[misc]
            has_curves = True
            cur_has_curves = True
            if last_cmd in ("Q", "q", "T", "t"):
                qx = 2.0 * cur_x - last_ctrl_x
                qy = 2.0 * cur_y - last_ctrl_y
            else:
                qx, qy = cur_x, cur_y
            if cmd == "t":
                x += cur_x
                y += cur_y
            c1x = cur_x + (2.0 / 3.0) * (qx - cur_x)
            c1y = cur_y + (2.0 / 3.0) * (qy - cur_y)
            c2x = x + (2.0 / 3.0) * (qx - x)
            c2y = y + (2.0 / 3.0) * (qy - y)
            if not cur_pts:
                cur_pts = [(cur_x, cur_y)]
            _flatten_cubic((cur_x, cur_y), (c1x, c1y), (c2x, c2y), (x, y), cur_pts, tol=local_tol)
            last_ctrl_x, last_ctrl_y = qx, qy
            cur_x, cur_y = x, y
            last_cmd = cmd
        elif cmd in ("A", "a"):
            rx = _read_num()
            ry = _read_num()
            rot = _read_num()
            laf = _read_flag()
            swf = _read_flag()
            x = _read_num()
            y = _read_num()
            if None in (rx, ry, rot, laf, swf, x, y):
                break
            has_curves = True
            cur_has_curves = True
            if cmd == "a":
                x = cur_x + x  # type: ignore[operator]
                y = cur_y + y  # type: ignore[operator]
            if not cur_pts:
                cur_pts = [(cur_x, cur_y)]
            _flatten_arc(
                (cur_x, cur_y),
                rx,  # type: ignore[arg-type]
                ry,  # type: ignore[arg-type]
                rot,  # type: ignore[arg-type]
                laf,  # type: ignore[arg-type]
                swf,  # type: ignore[arg-type]
                (x, y),  # type: ignore[arg-type]
                cur_pts,
            )
            cur_x, cur_y = x, y  # type: ignore[assignment]
            last_cmd = cmd
        elif cmd in ("Z", "z"):
            _flush(closed=True)
            cur_x, cur_y = start_x, start_y
            last_cmd = cmd
            cmd = ""
        else:
            break

    _flush(closed=False)
    return subpaths, has_curves


def _clip_segment_to_bbox(
    p0: tuple[float, float], p1: tuple[float, float], box: BBox
) -> tuple[tuple[float, float], tuple[float, float]] | None:
    """Liang-Barsky segment-rectangle clipping. Returns clipped `(q0, q1)` or `None`."""
    x0, y0 = p0
    dx = p1[0] - x0
    dy = p1[1] - y0
    t0 = 0.0
    t1 = 1.0
    for p, q in (
        (-dx, x0 - box.x0),
        (dx, box.x1 - x0),
        (-dy, y0 - box.y0),
        (dy, box.y1 - y0),
    ):
        if abs(p) < 1e-12:
            if q < 0.0:
                return None
        else:
            r = q / p
            if p < 0.0:
                if r > t1:
                    return None
                if r > t0:
                    t0 = r
            else:
                if r < t0:
                    return None
                if r < t1:
                    t1 = r
    return ((x0 + t0 * dx, y0 + t0 * dy), (x0 + t1 * dx, y0 + t1 * dy))


def _point_to_segment_dist(
    p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
) -> float:
    px, py = p
    ax, ay = a
    bx, by = b
    dx = bx - ax
    dy = by - ay
    len2 = dx * dx + dy * dy
    if len2 <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len2))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _segment_to_bbox_dist(
    a: tuple[float, float], b: tuple[float, float], box: BBox
) -> float:
    """Exact Euclidean distance between line segment `(a, b)` and axis-aligned `box`."""
    if _clip_segment_to_bbox(a, b, box) is not None:
        return 0.0
    corners = (
        (box.x0, box.y0),
        (box.x1, box.y0),
        (box.x1, box.y1),
        (box.x0, box.y1),
    )
    d_corners = min(_point_to_segment_dist(c, a, b) for c in corners)
    d_ends = min(_point_to_bbox_dist(a, box), _point_to_bbox_dist(b, box))
    return min(d_corners, d_ends)


def _point_to_subpath_dist(p: tuple[float, float], sp: Subpath) -> float:
    best = float("inf")
    for a, b in sp.segments:
        d = _point_to_segment_dist(p, a, b)
        if d < best:
            best = d
    return best


def _point_to_path_boundary_dist(p: tuple[float, float], path: PathItem) -> float:
    return min(
        (_point_to_subpath_dist(p, sp) for sp in path.subpaths),
        default=float("inf"),
    )


def _segments_intersect(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> bool:
    """True if closed line segments `(a0, a1)` and `(b0, b1)` intersect or touch."""
    def _orient(
        p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]
    ) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    def _on_seg(
        p: tuple[float, float], q: tuple[float, float], r: tuple[float, float]
    ) -> bool:
        return (
            min(p[0], r[0]) - 1e-9 <= q[0] <= max(p[0], r[0]) + 1e-9
            and min(p[1], r[1]) - 1e-9 <= q[1] <= max(p[1], r[1]) + 1e-9
        )

    o1 = _orient(a0, a1, b0)
    o2 = _orient(a0, a1, b1)
    o3 = _orient(b0, b1, a0)
    o4 = _orient(b0, b1, a1)
    eps = 1e-9
    if ((o1 > eps and o2 < -eps) or (o1 < -eps and o2 > eps)) and (
        (o3 > eps and o4 < -eps) or (o3 < -eps and o4 > eps)
    ):
        return True
    if abs(o1) <= eps and _on_seg(a0, b0, a1):
        return True
    if abs(o2) <= eps and _on_seg(a0, b1, a1):
        return True
    if abs(o3) <= eps and _on_seg(b0, a0, b1):
        return True
    if abs(o4) <= eps and _on_seg(b0, a1, b1):
        return True
    return False


def _segment_to_segment_dist(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> float:
    """Exact minimum Euclidean distance between segments `(a0, a1)` and `(b0, b1)`."""
    if _segments_intersect(a0, a1, b0, b1):
        return 0.0
    return min(
        _point_to_segment_dist(a0, b0, b1),
        _point_to_segment_dist(a1, b0, b1),
        _point_to_segment_dist(b0, a0, a1),
        _point_to_segment_dist(b1, a0, a1),
    )


def _path_to_path_dist(a: PathItem, b: PathItem, max_dist: float) -> float:
    """Exact minimum Euclidean distance between two paths, short-circuiting beyond `max_dist`."""
    if _bbox_dist(a.bbox, b.bbox) > max_dist + 1e-6:
        return float("inf")
    if b.has_closed_area:
        for sp in a.subpaths:
            for pt in sp.points:
                if _point_in_subpaths(pt[0], pt[1], b.subpaths, b.fill_rule):
                    return 0.0
    if a.has_closed_area:
        for sp in b.subpaths:
            for pt in sp.points:
                if _point_in_subpaths(pt[0], pt[1], a.subpaths, a.fill_rule):
                    return 0.0
    best = float("inf")
    for sp_a in a.subpaths:
        for sa0, sa1 in sp_a.segments:
            for sp_b in b.subpaths:
                for sb0, sb1 in sp_b.segments:
                    d = _segment_to_segment_dist(sa0, sa1, sb0, sb1)
                    if d < best:
                        best = d
                        if best <= 1e-6:
                            return 0.0
    return best


def _distinct_polygon_vertices(
    sp: Subpath, eps: float = 0.25
) -> list[tuple[float, float]]:
    pts = _dedup_polyline(sp.points, eps=eps)
    if len(pts) >= 2 and _dist(pts[0], pts[-1]) <= eps:
        pts = pts[:-1]
    return pts


def _point_in_polygon(x: float, y: float, pts: Sequence[tuple[float, float]]) -> bool:
    inside = False
    n = len(pts)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]
        xj, yj = pts[j]
        if ((yi > y) != (yj > y)) and (
            x < (xj - xi) * (y - yi) / ((yj - yi) if abs(yj - yi) > 1e-12 else 1e-12) + xi
        ):
            inside = not inside
        j = i
    return inside


def _winding_number(x: float, y: float, pts: Sequence[tuple[float, float]]) -> int:
    wn = 0
    n = len(pts)
    if n < 3:
        return 0
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        if y0 <= y:
            if y1 > y and ((x1 - x0) * (y - y0) - (x - x0) * (y1 - y0)) > 0:
                wn += 1
        else:
            if y1 <= y and ((x1 - x0) * (y - y0) - (x - x0) * (y1 - y0)) < 0:
                wn -= 1
    return wn


def _point_in_subpaths(
    x: float, y: float, subpaths: Sequence[Subpath], fill_rule: str
) -> bool:
    rule = (fill_rule or "nonzero").strip().lower()
    if rule == "evenodd":
        hits = 0
        for sp in subpaths:
            if sp.is_effectively_closed and _point_in_polygon(x, y, sp.points):
                hits += 1
        return (hits % 2) == 1
    total_wn = 0
    for sp in subpaths:
        if sp.is_effectively_closed:
            total_wn += _winding_number(x, y, sp.points)
    return total_wn != 0


def _dash_painted_segments(
    sp: Subpath, dash_array: Sequence[float], dash_offset: float
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Splits a subpath into only its painted dash sub-segments."""
    segs = sp.segments
    if not dash_array or not segs:
        return segs
    period = sum(dash_array)
    if period <= 1e-6:
        return segs
    offset = dash_offset % period
    # Advance into pattern by offset.
    pat_idx = 0
    rem = offset
    while rem >= dash_array[pat_idx] - 1e-9:
        rem -= dash_array[pat_idx]
        pat_idx = (pat_idx + 1) % len(dash_array)
        if rem < 0.0:
            rem = 0.0
    pat_rem = dash_array[pat_idx] - rem

    painted: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for a, b in segs:
        seg_len = _dist(a, b)
        if seg_len <= 1e-9:
            continue
        ux = (b[0] - a[0]) / seg_len
        uy = (b[1] - a[1]) / seg_len
        pos = 0.0
        while pos < seg_len - 1e-9:
            step = min(seg_len - pos, pat_rem)
            if step > 1e-9 and (pat_idx % 2 == 0):
                p0 = (a[0] + ux * pos, a[1] + uy * pos)
                p1 = (a[0] + ux * (pos + step), a[1] + uy * (pos + step))
                painted.append((p0, p1))
            pos += step
            pat_rem -= step
            if pat_rem <= 1e-9:
                pat_idx = (pat_idx + 1) % len(dash_array)
                pat_rem = dash_array[pat_idx]
    return painted


def _dedup_polyline(pts: Sequence[tuple[float, float]], eps: float = 1e-3) -> list[tuple[float, float]]:
    out: list[tuple[float, float]] = []
    for p in pts:
        if not out or _dist(out[-1], p) > eps:
            out.append(p)
    return out


def _cross2(ax: float, ay: float, bx: float, by: float) -> float:
    return ax * by - ay * bx


def _rays_alternate(
    v: tuple[float, float],
    a_in: tuple[float, float],
    a_out: tuple[float, float],
    b_in: tuple[float, float],
    b_out: tuple[float, float],
) -> bool:
    """True if two polylines passing through shared vertex `v` cross transversally."""
    rays: list[tuple[float, int]] = []
    for pt, owner in ((a_in, 0), (a_out, 0), (b_in, 1), (b_out, 1)):
        dx = pt[0] - v[0]
        dy = pt[1] - v[1]
        if math.hypot(dx, dy) < 1e-6:
            return False
        ang = math.atan2(dy, dx)
        if ang < 0.0:
            ang += 2.0 * math.pi
        rays.append((ang, owner))
    rays.sort(key=lambda item: item[0])
    # Reject coincident/near-collinear overlapping rays (< ~2 deg).
    for i in range(4):
        ang0 = rays[i][0]
        ang1 = rays[(i + 1) % 4][0]
        diff = (ang1 - ang0) % (2.0 * math.pi)
        if diff < 0.035:
            return False
    owners = [r[1] for r in rays]
    return owners in ([0, 1, 0, 1], [1, 0, 1, 0])


def _polyline_crossings(
    pts1: Sequence[tuple[float, float]],
    pts2: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Finds all transversal crossings between two open polylines, including vertex hits."""
    n1 = len(pts1)
    n2 = len(pts2)
    if n1 < 2 or n2 < 2:
        return []
    terms = (pts1[0], pts1[-1], pts2[0], pts2[-1])
    hits: list[tuple[float, float]] = []

    def _record(pt: tuple[float, float]) -> None:
        if any(_dist(pt, term) <= 2.5 for term in terms):
            return
        if any(_dist(pt, prev) <= 3.0 for prev in hits):
            return
        hits.append(pt)

    # 1. Segment-segment interior and vertex-on-interior hits.
    for i in range(n1 - 1):
        a0, a1 = pts1[i], pts1[i + 1]
        r_x = a1[0] - a0[0]
        r_y = a1[1] - a0[1]
        r_len = math.hypot(r_x, r_y)
        if r_len < 1e-6:
            continue
        ax0, ax1 = (a0[0], a1[0]) if a0[0] <= a1[0] else (a1[0], a0[0])
        ay0, ay1 = (a0[1], a1[1]) if a0[1] <= a1[1] else (a1[1], a0[1])

        for j in range(n2 - 1):
            b0, b1 = pts2[j], pts2[j + 1]
            bx0, bx1 = (b0[0], b1[0]) if b0[0] <= b1[0] else (b1[0], b0[0])
            by0, by1 = (b0[1], b1[1]) if b0[1] <= b1[1] else (b1[1], b0[1])
            if ax1 + 1e-3 < bx0 or bx1 + 1e-3 < ax0 or ay1 + 1e-3 < by0 or by1 + 1e-3 < ay0:
                continue
            s_x = b1[0] - b0[0]
            s_y = b1[1] - b0[1]
            s_len = math.hypot(s_x, s_y)
            if s_len < 1e-6:
                continue
            denom = r_x * s_y - r_y * s_x
            if abs(denom) < 0.05 * r_len * s_len:
                continue
            qpx = b0[0] - a0[0]
            qpy = b0[1] - a0[1]
            t = (qpx * s_y - qpy * s_x) / denom
            u = (qpx * r_y - qpy * r_x) / denom
            eps = 1e-4
            if -eps <= t <= 1.0 + eps and -eps <= u <= 1.0 + eps:
                t_c = max(0.0, min(1.0, t))
                u_c = max(0.0, min(1.0, u))
                pt = (a0[0] + t_c * r_x, a0[1] + t_c * r_y)
                t_inner = eps < t < 1.0 - eps
                u_inner = eps < u < 1.0 - eps
                if t_inner and u_inner:
                    _record(pt)
                elif (not t_inner) and u_inner:
                    # Vertex of pts1 lands on interior of B_j.
                    vk = i if t <= 0.5 else i + 1
                    if 0 < vk < n1 - 1:
                        o_in = _cross2(s_x, s_y, pts1[vk - 1][0] - b0[0], pts1[vk - 1][1] - b0[1])
                        o_out = _cross2(s_x, s_y, pts1[vk + 1][0] - b0[0], pts1[vk + 1][1] - b0[1])
                        if o_in * o_out < -(1e-6 * s_len * s_len):
                            _record(pt)
                elif t_inner and (not u_inner):
                    # Vertex of pts2 lands on interior of A_i.
                    vm = j if u <= 0.5 else j + 1
                    if 0 < vm < n2 - 1:
                        o_in = _cross2(r_x, r_y, pts2[vm - 1][0] - a0[0], pts2[vm - 1][1] - a0[1])
                        o_out = _cross2(r_x, r_y, pts2[vm + 1][0] - a0[0], pts2[vm + 1][1] - a0[1])
                        if o_in * o_out < -(1e-6 * r_len * r_len):
                            _record(pt)
                else:
                    # Shared vertex of pts1 and pts2.
                    vk = i if t <= 0.5 else i + 1
                    vm = j if u <= 0.5 else j + 1
                    if 0 < vk < n1 - 1 and 0 < vm < n2 - 1:
                        if _rays_alternate(
                            pt, pts1[vk - 1], pts1[vk + 1], pts2[vm - 1], pts2[vm + 1]
                        ):
                            _record(pt)

    # 2. Explicit internal vertex-to-vertex coincidence check (handles collinear segments arriving at same vertex).
    for vk in range(1, n1 - 1):
        v1 = pts1[vk]
        for vm in range(1, n2 - 1):
            v2 = pts2[vm]
            if _dist(v1, v2) <= 0.5:
                mid = (0.5 * (v1[0] + v2[0]), 0.5 * (v1[1] + v2[1]))
                if _rays_alternate(
                    mid, pts1[vk - 1], pts1[vk + 1], pts2[vm - 1], pts2[vm + 1]
                ):
                    _record(mid)

    return hits


def _parse_style_attr(style: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not style:
        return out
    for part in style.split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k and v:
                out[k] = v
    return out


def _get_attr(elem: ET.Element, name: str, style_map: dict[str, str]) -> str | None:
    if name in style_map:
        return style_map[name]
    return elem.attrib.get(name)


def _extract_url_id(attr: str | None) -> str | None:
    if not attr:
        return None
    m = re.search(r"url\(\s*['\"]?#([^)'\"]+)['\"]?\s*\)", attr)
    return m.group(1) if m else None


def _is_bold_weight(weight: str | None) -> bool:
    if not weight:
        return False
    w = weight.strip().lower()
    if w in ("bold", "bolder"):
        return True
    try:
        return float(w) >= 600.0
    except ValueError:
        return False


def _validate_raw_svg(svg_text: str) -> tuple[bool, str | None]:
    try:
        root = ET.fromstring(svg_text)
    except ET.ParseError as exc:
        return (False, f"Malformed SVG XML: {exc}")
    if _local_name(root.tag) != "svg":
        return (False, f"Root element is <{_local_name(root.tag)}>, expected <svg>.")

    vb_raw = root.attrib.get("viewBox")
    has_positive_vb = False
    if vb_raw is not None:
        parts = [p for p in re.split(r"[\s,]+", vb_raw.strip()) if p]
        if len(parts) != 4:
            return (False, f"Invalid viewBox attribute: `{vb_raw}`.")
        try:
            _, _, vw, vh = (float(p) for p in parts)
        except ValueError:
            return (False, f"Non-numeric viewBox attribute: `{vb_raw}`.")
        if not (math.isfinite(vw) and math.isfinite(vh) and vw > 0.0 and vh > 0.0):
            return (False, f"Non-positive viewBox dimensions ({vw}x{vh}).")
        has_positive_vb = True

    w_raw = root.attrib.get("width")
    h_raw = root.attrib.get("height")
    w_val = _parse_length_px(w_raw) if w_raw is not None else None
    h_val = _parse_length_px(h_raw) if h_raw is not None else None
    if w_raw is not None and (w_val is None or w_val <= 0.0):
        return (False, f"Non-positive or invalid SVG width `{w_raw}`.")
    if h_raw is not None and (h_val is None or h_val <= 0.0):
        return (False, f"Non-positive or invalid SVG height `{h_raw}`.")
    if not has_positive_vb and (w_val is None or h_val is None):
        return (False, "SVG is missing both valid viewBox and explicit width/height.")

    return (True, None)


def _resolve_fonts_dir(fonts_dir: Path | str | None) -> tuple[Path, str]:
    """Resolves bench-owned pinned fonts directory (fail-closed) and returns `(dir, sha256)`."""
    target = Path(fonts_dir) if fonts_dir is not None else DEFAULT_BUNDLED_FONTS_DIR
    if not target.is_dir():
        raise FileNotFoundError(f"Pinned fonts directory not found: {target}")
    font_files = sorted(
        p for p in target.iterdir() if p.is_file() and p.suffix.lower() in (".otf", ".ttf")
    )
    if not font_files:
        raise FileNotFoundError(
            f"Pinned fonts directory contains no .otf/.ttf font files: {target}"
        )
    digest = hashlib.sha256()
    for fp in font_files:
        digest.update(fp.name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(fp.read_bytes())
        digest.update(b"\0")
    return (target, digest.hexdigest())


_RESVG_LIST_FONT_FAMILY_RE = re.compile(r":\s*'([^']+?)(?:\s*\([^)]*\))?'\s*,")


@functools.lru_cache(maxsize=16)
def _discover_font_families(resolved_fonts_str: str, font_set_hash: str) -> tuple[str, ...]:
    """Discovers loaded font family names in `resolved_fonts_str` via `resvg --list-fonts`."""
    del font_set_hash  # Part of cache key so mutations under the same path re-scan.
    families: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        cleaned = name.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            families.append(cleaned)

    if shutil.which("resvg") is not None:
        try:
            with tempfile.TemporaryDirectory(prefix="sculta_font_probe_") as tmpdir:
                tmp = Path(tmpdir)
                probe_svg = tmp / "probe.svg"
                probe_png = tmp / "probe.png"
                probe_svg.write_text(
                    '<svg xmlns="http://www.w3.org/2000/svg" width="1" height="1"/>',
                    encoding="utf-8",
                )
                proc = _run_subprocess(
                    [
                        "resvg",
                        "--skip-system-fonts",
                        "--use-fonts-dir",
                        resolved_fonts_str,
                        "--list-fonts",
                        str(probe_svg),
                        str(probe_png),
                    ]
                )
                if proc.returncode == 0:
                    combined = f"{proc.stdout or ''}\n{proc.stderr or ''}"
                    for line in combined.splitlines():
                        m = _RESVG_LIST_FONT_FAMILY_RE.search(line)
                        if m:
                            _add(m.group(1))
        except (OSError, RuntimeError):
            pass

    if not families:
        target = Path(resolved_fonts_str)
        if target.is_dir():
            names = [
                p.name.lower()
                for p in sorted(target.iterdir())
                if p.is_file() and p.suffix.lower() in (".otf", ".ttf")
            ]
            if any(tok in n for n in names for tok in ("ibm", "plex", "sans")):
                _add("IBM Plex Sans")
            if any(tok in n for n in names for tok in ("jetbrains", "mono")):
                _add("JetBrains Mono")

    return tuple(families)


def _build_font_args(
    resolved_fonts: Path,
    font_set_hash: str,
    *,
    skip_system_fonts: bool = False,
) -> list[str]:
    """Builds deterministic `usvg`/`resvg` font-dir and generic-family fallback flags."""
    families = _discover_font_families(str(resolved_fonts.resolve()), font_set_hash)

    def _is_mono(name: str) -> bool:
        low = name.lower()
        return any(tok in low for tok in ("mono", "code", "courier"))

    if "IBM Plex Sans" in families:
        sans_family = "IBM Plex Sans"
    else:
        sans_family = next(
            (name for name in families if not _is_mono(name)),
            families[0] if families else "IBM Plex Sans",
        )

    if "JetBrains Mono" in families:
        mono_family = "JetBrains Mono"
    else:
        mono_family = next(
            (name for name in families if _is_mono(name)),
            sans_family,
        )

    serif_family = next(
        (
            name
            for name in families
            if "serif" in name.lower() and "sans" not in name.lower()
        ),
        sans_family,
    )

    args: list[str] = []
    if skip_system_fonts:
        args.append("--skip-system-fonts")
    args.extend(
        [
            "--use-fonts-dir",
            str(resolved_fonts),
            "--font-family",
            sans_family,
            "--sans-serif-family",
            sans_family,
            "--serif-family",
            serif_family,
            "--cursive-family",
            sans_family,
            "--fantasy-family",
            sans_family,
            "--monospace-family",
            mono_family,
        ]
    )
    return args


def build_font_args(
    fonts_dir: Path | str | None = None,
    *,
    skip_system_fonts: bool = False,
) -> list[str]:
    """Public wrapper resolving `fonts_dir` and returning `usvg`/`resvg` font args."""
    resolved_fonts, font_set_hash = _resolve_fonts_dir(fonts_dir)
    return _build_font_args(
        resolved_fonts,
        font_set_hash,
        skip_system_fonts=skip_system_fonts,
    )


def _run_subprocess(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=SUBPROCESS_TIMEOUT_SEC,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(
            f"External tool `{cmd[0]}` timed out after {SUBPROCESS_TIMEOUT_SEC:.0f}s."
        ) from exc


def _parse_query_all(stdout: str) -> dict[str, BBox]:
    boxes: dict[str, BBox] = {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(",")
        if len(parts) != 5:
            continue
        elem_id = parts[0].strip()
        try:
            x = float(parts[1])
            y = float(parts[2])
            w = float(parts[3])
            h = float(parts[4])
        except ValueError:
            continue
        if all(math.isfinite(v) for v in (x, y, w, h)):
            boxes[elem_id] = BBox(x, y, x + w, y + h)
    return boxes


def _bbox_from_subpaths(subpaths: Sequence[Subpath]) -> BBox:
    xs: list[float] = []
    ys: list[float] = []
    for sp in subpaths:
        for px, py in sp.points:
            xs.append(px)
            ys.append(py)
    if not xs:
        return BBox(0.0, 0.0, 0.0, 0.0)
    return BBox(min(xs), min(ys), max(xs), max(ys))


def _is_active_paint_ref(val: str | None) -> bool:
    if val is None:
        return False
    norm = val.strip().lower()
    return norm not in ("", "none")


def _extract_clip_paths(root: ET.Element) -> dict[str, BBox]:
    """Extracts `<clipPath id="...">` bounding boxes (including nested transforms)."""
    clips: dict[str, BBox] = {}
    for elem in root.iter():
        if _local_name(elem.tag) != "clipPath":
            continue
        cid = elem.attrib.get("id")
        if not cid:
            continue
        cp_mat = _parse_transform(elem.attrib.get("transform"))
        subpaths: list[Subpath] = []

        def _walk_cp(node: ET.Element, mat: Matrix) -> None:
            smap = _parse_style_attr(node.attrib.get("style"))
            if (_get_attr(node, "display", smap) or "").strip().lower() == "none":
                return
            if (_get_attr(node, "visibility", smap) or "").strip().lower() == "hidden":
                return
            local_mat = _mul_matrix(mat, _parse_transform(node.attrib.get("transform")))
            tag = _local_name(node.tag)
            if tag == "path":
                d = node.attrib.get("d", "")
                if d:
                    sps, _ = _parse_path_d(d, local_mat)
                    subpaths.extend(sps)
                return
            for ch in node:
                _walk_cp(ch, local_mat)

        for child in elem:
            _walk_cp(child, cp_mat)

        if subpaths:
            clips[cid] = _bbox_from_subpaths(subpaths)
    return clips


def _extract_mask_defs(root: ET.Element) -> dict[str, MaskDef]:
    """Extracts `<mask id="...">` definitions respecting mask-type and child transforms.

    Filled mask subpaths are treated as implicitly closed (`closed=True` when `>= 3` points)
    to honor SVG fill semantics for analytic `TEXT_ON_LINE` pre-checks.
    """
    masks: dict[str, MaskDef] = {}
    for elem in root.iter():
        if _local_name(elem.tag) != "mask":
            continue
        mid = elem.attrib.get("id")
        if not mid:
            continue
        ms = _parse_style_attr(elem.attrib.get("style"))
        mask_type = (_get_attr(elem, "mask-type", ms) or "luminance").strip().lower()
        if mask_type not in ("luminance", "alpha"):
            mask_type = "luminance"

        bounds: BBox | None = None
        mx = _parse_length_px(elem.attrib.get("x"))
        my = _parse_length_px(elem.attrib.get("y"))
        mw = _parse_length_px(elem.attrib.get("width"))
        mh = _parse_length_px(elem.attrib.get("height"))
        if None not in (mx, my, mw, mh) and mw > 0.0 and mh > 0.0:  # type: ignore[operator]
            bounds = BBox(mx, my, mx + mw, my + mh)  # type: ignore[arg-type,operator]

        shapes: list[MaskShape] = []

        def _walk_mask(
            node: ET.Element,
            mat: Matrix,
            op: float,
            inh: dict[str, str],
        ) -> None:
            smap = _parse_style_attr(node.attrib.get("style"))
            if (_get_attr(node, "display", smap) or "").strip().lower() == "none":
                return
            if (_get_attr(node, "visibility", smap) or "").strip().lower() == "hidden":
                return
            local_op = op * max(
                0.0, min(1.0, _parse_float(_get_attr(node, "opacity", smap), 1.0))
            )
            if local_op <= 0.01:
                return
            local_mat = _mul_matrix(mat, _parse_transform(node.attrib.get("transform")))
            next_inh = dict(inh)
            for k in ("fill", "fill-opacity", "fill-rule"):
                v = _get_attr(node, k, smap)
                if v is not None:
                    next_inh[k] = v
            tag = _local_name(node.tag)
            if tag == "path":
                d = node.attrib.get("d", "")
                fill_raw = next_inh.get("fill", "#000000")
                fill_rgb = _parse_color(fill_raw)
                fop = local_op * max(
                    0.0, min(1.0, _parse_float(next_inh.get("fill-opacity"), 1.0))
                )
                if d and fill_rgb is not None and fop > 0.01:
                    sps, _ = _parse_path_d(d, local_mat)
                    closed_sps = [
                        Subpath(points=sp.points, closed=True, has_curves=sp.has_curves)
                        for sp in sps
                        if len(sp.points) >= 3
                    ]
                    if closed_sps:
                        shapes.append(
                            MaskShape(
                                subpaths=closed_sps,
                                bbox=_bbox_from_subpaths(closed_sps),
                                fill_rgb=fill_rgb,
                                fill_opacity=fop,
                                fill_rule=(next_inh.get("fill-rule") or "nonzero").strip().lower(),
                            )
                        )
                return
            for ch in node:
                _walk_mask(ch, local_mat, local_op, next_inh)

        base_mat = _parse_transform(elem.attrib.get("transform"))
        for child in elem:
            _walk_mask(child, base_mat, 1.0, {})

        masks[mid] = MaskDef(mask_type=mask_type, shapes=shapes, bounds=bounds)
    return masks


def _eval_mask_visibility(
    mask_def: MaskDef, mask_mat: Matrix, pt: tuple[float, float]
) -> float:
    """Evaluates effective mask transmission `[0, 1]` at viewport point `pt` (0=masked out, 1=visible)."""
    # Invert mask_mat to map viewport point into mask userSpaceOnUse coords.
    a, b, c, d, e, f = mask_mat
    det = a * d - b * c
    if abs(det) <= 1e-12:
        return 1.0
    ix = (d * (pt[0] - e) - c * (pt[1] - f)) / det
    iy = (-b * (pt[0] - e) + a * (pt[1] - f)) / det
    if mask_def.bounds is not None and not mask_def.bounds.contains_point(ix, iy, tol=0.5):
        return 0.0
    vis = 0.0
    for sh in mask_def.shapes:
        if not sh.bbox.contains_point(ix, iy, tol=0.5):
            continue
        if not _point_in_subpaths(ix, iy, sh.subpaths, sh.fill_rule):
            continue
        if mask_def.mask_type == "alpha":
            src = sh.fill_opacity
        else:
            # SVG luminance mask formula (sRGB coefficients): 0.2126 R + 0.7152 G + 0.0722 B
            lum = (
                0.2126 * (sh.fill_rgb[0] / 255.0)
                + 0.7152 * (sh.fill_rgb[1] / 255.0)
                + 0.0722 * (sh.fill_rgb[2] / 255.0)
            )
            src = lum * sh.fill_opacity
        # Standard Porter-Duff source-over compositing inside the mask buffer.
        vis = src + vis * (1.0 - sh.fill_opacity)
    return max(0.0, min(1.0, vis))


def _is_masked_out(path: PathItem, pt: tuple[float, float]) -> bool:
    if not path.active_masks:
        return False
    for mdef, mmat in path.active_masks:
        if _eval_mask_visibility(mdef, mmat, pt) <= 0.15:
            return True
    return False


def _extract_text_chunks_and_runs(
    text_elem: ET.Element,
    elem_matrix: Matrix,
    elem_opacity: float,
    inherited: dict[str, str],
) -> list[dict[str, Any]]:
    """Extracts structured chunks & style runs from a `usvg --preserve-text` `<text>` element."""
    font_scale = _matrix_font_height_scale(elem_matrix)
    chunks_out: list[dict[str, Any]] = []

    def _run_props(node: ET.Element, inh: dict[str, str], op: float) -> tuple[dict[str, str], float]:
        smap = _parse_style_attr(node.attrib.get("style"))
        local_inh = dict(inh)
        for k in ("font-size", "font-weight", "font-family", "fill", "fill-opacity"):
            v = _get_attr(node, k, smap)
            if v is not None:
                local_inh[k] = v
        local_op = op * max(
            0.0, min(1.0, _parse_float(_get_attr(node, "opacity", smap), 1.0))
        )
        return local_inh, local_op

    def _make_run(txt: str, inh: dict[str, str], op: float, elem_node: ET.Element) -> dict[str, Any]:
        fs = _parse_length_px(inh.get("font-size"))
        if fs is None or fs <= 0.0:
            fs = 12.0
        fill_raw = inh.get("fill", "#000000")
        fop = op * max(0.0, min(1.0, _parse_float(inh.get("fill-opacity"), 1.0)))
        if fill_raw.strip().lower() in ("none", "transparent"):
            fop = 0.0
        return {
            "text": txt,
            "font_px": fs * font_scale,
            "is_bold": _is_bold_weight(inh.get("font-weight")),
            "fill_rgb": _parse_color(fill_raw),
            "fill_opacity": fop,
            "node": elem_node,
        }

    # usvg --preserve-text produces <text><tspan x="..." y="..."><tspan style...>run</tspan>...</tspan>...</text>.
    direct_children = [ch for ch in text_elem if _local_name(ch.tag) == "tspan"]
    if direct_children and not (text_elem.text or "").strip():
        for chunk_idx, chunk_node in enumerate(direct_children):
            c_inh, c_op = _run_props(chunk_node, inherited, elem_opacity)
            runs: list[dict[str, Any]] = []

            def _collect_runs(node: ET.Element, inh: dict[str, str], op: float) -> None:
                n_inh, n_op = _run_props(node, inh, op)
                if node.text:
                    runs.append(_make_run(node.text, n_inh, n_op, node))
                for sub in node:
                    _collect_runs(sub, n_inh, n_op)
                    if sub.tail:
                        runs.append(_make_run(sub.tail, n_inh, n_op, node))

            _collect_runs(chunk_node, c_inh, c_op)
            if any(r["text"].strip() for r in runs):
                chunks_out.append(
                    {
                        "chunk_index": chunk_idx,
                        "chunk_node": chunk_node,
                        "runs": runs,
                    }
                )
    else:
        # Fallback for direct text without chunk wrapper.
        runs = []

        def _collect_flat(node: ET.Element, inh: dict[str, str], op: float) -> None:
            n_inh, n_op = _run_props(node, inh, op)
            if node.text:
                runs.append(_make_run(node.text, n_inh, n_op, node))
            for sub in node:
                _collect_flat(sub, n_inh, n_op)
                if sub.tail:
                    runs.append(_make_run(sub.tail, n_inh, n_op, node))

        _collect_flat(text_elem, inherited, elem_opacity)
        if any(r["text"].strip() for r in runs):
            chunks_out.append(
                {
                    "chunk_index": 0,
                    "chunk_node": text_elem,
                    "runs": runs,
                }
            )

    return chunks_out


def _instrument_and_extract(
    simp_root: ET.Element,
) -> tuple[list[dict], list[dict]]:
    """Assigns deterministic `__or_<idx>` IDs in painter's order and extracts metadata."""
    mask_defs = _extract_mask_defs(simp_root)
    clip_defs = _extract_clip_paths(simp_root)
    raw_paths: list[dict] = []
    raw_texts: list[dict] = []
    idx = 0
    order = 0

    def walk(
        elem: ET.Element,
        matrix: Matrix,
        opacity: float,
        inherited: dict[str, str],
        parent_group_id: int | None,
        active_masks: list[tuple[MaskDef, Matrix]],
        active_clip: BBox | None,
        has_mask: bool,
        has_clip: bool,
        has_filter: bool,
    ) -> None:
        nonlocal idx, order
        tag = _local_name(elem.tag)
        if tag in NON_RENDERING_TAGS:
            return

        style_map = _parse_style_attr(elem.attrib.get("style"))
        if (_get_attr(elem, "display", style_map) or "").strip().lower() == "none":
            return
        if (_get_attr(elem, "visibility", style_map) or "").strip().lower() == "hidden":
            return

        elem_opacity = opacity * max(
            0.0, min(1.0, _parse_float(_get_attr(elem, "opacity", style_map), 1.0))
        )
        if elem_opacity <= 0.01:
            return

        elem_matrix = _mul_matrix(matrix, _parse_transform(elem.attrib.get("transform")))

        clip_attr = _get_attr(elem, "clip-path", style_map)
        next_has_clip = has_clip or _is_active_paint_ref(clip_attr)
        next_clip = active_clip
        clip_id = _extract_url_id(clip_attr)
        if clip_id and clip_id in clip_defs:
            t_clip = _transform_bbox(elem_matrix, clip_defs[clip_id])
            next_clip = t_clip if next_clip is None else next_clip.intersect_box(t_clip)

        next_inherited = dict(inherited)
        for key in (
            "fill",
            "fill-opacity",
            "fill-rule",
            "stroke",
            "stroke-opacity",
            "stroke-width",
            "stroke-dasharray",
            "stroke-dashoffset",
            "font-size",
            "font-weight",
            "font-family",
        ):
            val = _get_attr(elem, key, style_map)
            if val is not None:
                next_inherited[key] = val

        mask_attr = _get_attr(elem, "mask", style_map)
        next_has_mask = has_mask or _is_active_paint_ref(mask_attr)
        next_masks = list(active_masks)
        mask_id = _extract_url_id(mask_attr)
        if mask_id and mask_id in mask_defs:
            next_masks.append((mask_defs[mask_id], elem_matrix))

        filter_attr = _get_attr(elem, "filter", style_map)
        next_has_filter = has_filter or _is_active_paint_ref(filter_attr)

        if tag == "path":
            elem_id = f"__or_{idx}"
            idx += 1
            elem.set("id", elem_id)
            d = elem.attrib.get("d", "")
            subpaths, has_curves = _parse_path_d(d, elem_matrix)
            scale = _matrix_scale(elem_matrix)
            fill_raw = next_inherited.get("fill", "#000000")
            fill_op = elem_opacity * max(
                0.0, min(1.0, _parse_float(next_inherited.get("fill-opacity"), 1.0))
            )
            fill_rule = (next_inherited.get("fill-rule") or "nonzero").strip().lower()
            stroke_raw = next_inherited.get("stroke", "none")
            stroke_op = elem_opacity * max(
                0.0, min(1.0, _parse_float(next_inherited.get("stroke-opacity"), 1.0))
            )
            stroke_w = _parse_float(next_inherited.get("stroke-width"), 1.0) * scale
            dash_array = _parse_dasharray(next_inherited.get("stroke-dasharray"), scale)
            dash_offset = _parse_float(next_inherited.get("stroke-dashoffset"), 0.0) * scale
            is_dashed = bool(dash_array)

            raw_paths.append(
                {
                    "elem_id": elem_id,
                    "order": order,
                    "parent_group_id": parent_group_id,
                    "clip_bbox": next_clip,
                    "subpaths": subpaths,
                    "has_curves": has_curves,
                    "fill_raw": fill_raw,
                    "fill_rgb": _parse_color(fill_raw),
                    "fill_is_pattern": fill_raw.strip().lower().startswith("url("),
                    "fill_opacity": fill_op,
                    "fill_rule": fill_rule,
                    "stroke_raw": stroke_raw,
                    "stroke_rgb": _parse_color(stroke_raw),
                    "stroke_opacity": stroke_op,
                    "stroke_width": stroke_w,
                    "is_dashed": is_dashed,
                    "dash_array": dash_array,
                    "dash_offset": dash_offset,
                    "opacity": elem_opacity,
                    "active_masks": next_masks,
                    "has_mask": next_has_mask,
                    "has_clip": next_has_clip,
                    "has_filter": next_has_filter,
                }
            )
            order += 1
            return

        if tag == "text":
            elem_id = f"__or_{idx}"
            idx += 1
            elem.set("id", elem_id)
            text_content = "".join(elem.itertext())
            if text_content.strip():
                chunks = _extract_text_chunks_and_runs(
                    elem, elem_matrix, elem_opacity, next_inherited
                )
                chunk_layout = _text_chunk_layout(elem)
                all_runs = [r for ch in chunks for r in ch["runs"] if r["text"].strip()]
                font_scale = _matrix_font_height_scale(elem_matrix)
                min_fs = min((r["font_px"] for r in all_runs), default=12.0 * font_scale)
                eff_fs = max((r["font_px"] for r in all_runs), default=12.0 * font_scale)
                first_rgb = next((r["fill_rgb"] for r in all_runs if r["fill_rgb"] is not None), None)
                max_fop = max((r["fill_opacity"] for r in all_runs), default=elem_opacity)
                raw_texts.append(
                    {
                        "elem_id": elem_id,
                        "order": order,
                        "parent_group_id": parent_group_id,
                        "clip_bbox": next_clip,
                        "matrix": elem_matrix,
                        "text_elem": elem,
                        "text": text_content,
                        "chunks": chunks,
                        "chunk_layout": chunk_layout,
                        "min_font_px": min_fs,
                        "effective_font_px": eff_fs,
                        "is_bold": any(r["is_bold"] for r in all_runs),
                        "fill_rgb": first_rgb,
                        "fill_opacity": max_fop,
                    }
                )
                order += 1
            return

        next_group_id = id(elem) if tag == "g" else parent_group_id
        for child in elem:
            walk(
                child,
                elem_matrix,
                elem_opacity,
                next_inherited,
                next_group_id,
                next_masks,
                next_clip,
                next_has_mask,
                next_has_clip,
                next_has_filter,
            )

    walk(simp_root, IDENTITY_MATRIX, 1.0, {}, None, [], None, False, False, False)
    return raw_paths, raw_texts


_TEXT_ANCHOR_FRACTION = {"start": 0.0, "middle": 0.5, "end": 1.0}


def _first_length_token(raw: str | None) -> float | None:
    """First numeric token of an SVG coordinate list (`x="10 20"` -> 10.0)."""
    if raw is None:
        return None
    toks = raw.replace(",", " ").split()
    if not toks:
        return None
    try:
        val = float(toks[0])
    except ValueError:
        return None
    return val if math.isfinite(val) else None


def _float_tokens(raw: str | None) -> list[float]:
    out: list[float] = []
    for tok in (raw or "").replace(",", " ").split():
        try:
            val = float(tok)
        except ValueError:
            val = 0.0
        out.append(val if math.isfinite(val) else 0.0)
    return out


def _text_chunk_layout(text_elem: ET.Element) -> list[dict[str, Any]]:
    """Ordered addressable-character layout of every direct `<tspan>` chunk (blank chunks included).

    Characters of the `<text>` element's own leading text and inter-chunk tails are addressable for
    `dx`/`dy` list indexing, so each chunk's `char_start` counts them even though they carry no run.
    """
    layout: list[dict[str, Any]] = []
    cursor = len(text_elem.text or "")
    inherited_anchor = (text_elem.attrib.get("text-anchor") or "").strip()
    for idx, node in enumerate(ch for ch in text_elem if _local_name(ch.tag) == "tspan"):
        n_chars = len("".join(node.itertext()))
        smap = _parse_style_attr(node.attrib.get("style"))
        anchor = (_get_attr(node, "text-anchor", smap) or inherited_anchor or "start").strip().lower()
        layout.append(
            {
                "chunk_index": idx,
                "node": node,
                "char_start": cursor,
                "n_chars": n_chars,
                "abs_x": _first_length_token(node.attrib.get("x")),
                "abs_y": _first_length_token(node.attrib.get("y")),
                "anchor": anchor,
            }
        )
        cursor += n_chars + len(node.tail or "")
    return layout


class TextMeasurementError(RuntimeError):
    """A text cursor could not be measured, so no verdict on the drawing would be trustworthy."""


def _chunk_dx(text_elem: ET.Element, info: dict[str, Any]) -> tuple[float, list[float]]:
    """A chunk's leading `dx` and the `dx` values of its remaining characters."""
    lo, hi = info["char_start"], info["char_start"] + info["n_chars"]
    own = _float_tokens(text_elem.attrib.get("dx"))[lo:hi]
    return (own[0], own[1:]) if own else (0.0, [])


def _advance_is_exact(text_elem: ET.Element, info: dict[str, Any]) -> bool:
    """True when `origin + leading dx + (1 - anchor) * advance` reproduces resvg's cursor.

    resvg folds an inner `dx` into the preceding glyph's advance and clamps that advance at zero, while
    anchoring on the unclamped extent. A negative inner `dx`, or any inner `dx` on reordered or vertical
    text, therefore has no closed form and needs an original-context probe.
    """
    inner = [v for v in _chunk_dx(text_elem, info)[1] if v != 0.0]
    if not inner:
        return True
    if any(v < 0.0 for v in inner):
        return False
    if (text_elem.attrib.get("writing-mode") or "").strip().lower() not in ("", "lr", "lr-tb", "horizontal-tb"):
        return False
    return not any(
        unicodedata.bidirectional(ch) in ("R", "AL", "RLE", "RLO", "RLI")
        for ch in "".join(info["node"].itertext())
    )


def _resolve_text_chunk_origins(
    text_elem: ET.Element,
    layout: list[dict[str, Any]],
    advances: dict[int, float],
    cursors: dict[int, float] | None = None,
) -> dict[int, tuple[float, float]]:
    """Resolves each chunk's local text-cursor origin before its own `dx`/`dy` are applied.

    Each axis is carried independently: an absolute `x`/`y` on the chunk resets that axis; a missing
    axis continues from the preceding chunk's cursor. Y: previous origin plus every relative `dy`
    already consumed. X: an exact original-context cursor (``cursors``, measured by resvg itself) wins;
    otherwise previous origin plus the chunk's leading `dx` (never scaled by the anchor) plus its
    ``advances`` entry (positive inner `dx` included) scaled by ``1 - anchor fraction``. Each list
    offset is consumed exactly once, by the chunk that owns the character.

    Raises `TextMeasurementError` when a chunk continues in X from a cursor that was not measured.
    """
    cursors = cursors or {}
    dy_tokens = _float_tokens(text_elem.attrib.get("dy"))
    cur_x = _first_length_token(text_elem.attrib.get("x")) or 0.0
    cur_y = _first_length_token(text_elem.attrib.get("y")) or 0.0
    origins: dict[int, tuple[float, float]] = {}
    for pos, info in enumerate(layout):
        if info["abs_x"] is not None:
            cur_x = info["abs_x"]
        if info["abs_y"] is not None:
            cur_y = info["abs_y"]
        c_idx = info["chunk_index"]
        origins[c_idx] = (cur_x, cur_y)
        lo, hi = info["char_start"], info["char_start"] + info["n_chars"]
        cur_y += sum(dy_tokens[lo:hi])
        if pos + 1 >= len(layout) or layout[pos + 1]["abs_x"] is not None:
            continue  # nothing continues from this chunk's horizontal cursor
        exact = cursors.get(c_idx)
        if exact is not None and math.isfinite(exact):
            cur_x = exact
            continue
        advance = advances.get(c_idx)
        if advance is None or not math.isfinite(advance) or not _advance_is_exact(text_elem, info):
            snippet = "".join(info["node"].itertext()).strip()[:40]
            raise TextMeasurementError(
                f"Cannot measure the text cursor after chunk {c_idx} (`{snippet}`): "
                + (
                    "its per-character `dx` needs an original-context probe that is unavailable "
                    f"(limit {CURSOR_PROBE_MAX} per drawing)."
                    if advance is not None and math.isfinite(advance)
                    else "resvg returned no advance for it."
                )
            )
        frac = _TEXT_ANCHOR_FRACTION.get(info["anchor"], 0.0)
        # The leading displacement moves the cursor 1:1; only the advance is shifted by the anchor.
        cur_x += _chunk_dx(text_elem, info)[0] + advance * (1.0 - frac)
    return origins


def _styled_run_tspan(parent: ET.Element, run: dict[str, Any], ns: str) -> ET.Element:
    node = ET.SubElement(parent, f"{{{ns}}}tspan")
    for ak, av in run["node"].attrib.items():
        if ak not in ("id", "x", "y", "dx", "dy", "text-anchor", "rotate"):
            node.set(ak, av)
    node.text = run["text"]
    return node


def _chunk_style_runs(chunk_node: ET.Element) -> list[dict[str, Any]]:
    """Every styled run of a chunk in document order, whitespace-only runs included."""
    runs: list[dict[str, Any]] = []

    def _walk(node: ET.Element) -> None:
        if node.text:
            runs.append({"node": node, "text": node.text})
        for sub in node:
            _walk(sub)
            if sub.tail:
                runs.append({"node": node, "text": sub.tail})

    _walk(chunk_node)
    return runs


# Cursor probes: a sentinel chunk pushed this far right is always the rightmost ink.
CURSOR_PROBE_SHIFT_PX = 10000.0
# Original-context probes copy every earlier chunk, so their number per drawing is capped.
CURSOR_PROBE_MAX = 512
# Styled-advance probes hold one chunk each: deduplicated, batched, and bounded separately.
ADVANCE_PROBE_BATCH = 2048
ADVANCE_PROBE_MAX = 32768
_PROBE_STRIP_ATTRS = (
    "id", "transform", "clip-path", "mask", "filter", "opacity", "{http://www.w3.org/XML/1998/namespace}space"
)
_PROBE_POSITION_ATTRS = ("x", "y", "dx", "dy", "rotate", "text-anchor")
# Paint never changes an advance; dropping it keeps hidden runs measurable and widens deduplication.
_PROBE_PAINT_ATTRS = (
    "fill", "fill-opacity", "fill-rule", "stroke", "stroke-width", "stroke-opacity", "stroke-linecap",
    "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset", "paint-order",
    "opacity", "visibility", "text-decoration",
)


def _query_text_probes(root: ET.Element, font_args: list[str], tmp: Path, name: str) -> dict[str, BBox]:
    """Text bboxes by id for a probe document; a failed query raises `TextMeasurementError`.

    A document in which no text renders is a valid empty result, not a failure: callers decide whether
    the missing boxes were needed.
    """
    probe_path = tmp / f"{name}.svg"
    ET.ElementTree(root).write(probe_path, encoding="unicode")
    proc = _run_subprocess(["resvg", "--quiet", "--query-all", *font_args, str(probe_path)])
    if proc.returncode != 0:
        if "no valid ID" in proc.stderr:
            return {}
        raise TextMeasurementError(
            f"resvg text query `{name}` failed (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    return _parse_query_all(proc.stdout)


def _measure_chunk_advances(
    raw_texts: list[dict],
    font_args: list[str],
    tmp: Path,
) -> tuple[dict[tuple[int, int], float], dict[tuple[int, int], float]]:
    """Measures the horizontal cursor after every chunk followed by an X-less (Y-only) chunk.

    Returns ``(advances, cursors)``, both keyed by ``(text index, chunk index)``:

    * ``advances`` - styled advance of EVERY such chunk from a zero-origin, start-anchored copy
      (whitespace kept, leading `dx` dropped, positive inner `dx` kept) followed by the sentinel.
      Identical chunks share one probe; probes are batched.
    * ``cursors`` - exact local cursor X from an original-context probe, for the first
      ``CURSOR_PROBE_MAX`` such chunks: a copy of the `<text>` truncated after the chunk (all earlier
      chunks, `dx`/`dy` lists and anchors intact) followed by the sentinel.

    The sentinel is a start-anchored chunk displaced by ``CURSOR_PROBE_SHIFT_PX``. Its right edge minus
    that of a standalone displaced sentinel is the cursor, even when no glyph bbox edge coincides with
    it. A probe without a usable sentinel is left out of its map; a failed query raises
    `TextMeasurementError`.
    """
    SVG_NS = "http://www.w3.org/2000/svg"
    shift = f"{CURSOR_PROBE_SHIFT_PX:g}"

    def _text_level_attrs(text_elem: ET.Element) -> dict[str, str]:
        skip = _PROBE_STRIP_ATTRS + _PROBE_POSITION_ATTRS + _PROBE_PAINT_ATTRS
        return {ak: av for ak, av in text_elem.attrib.items() if ak not in skip}

    def _add_sentinel(parent: ET.Element, style_node: ET.Element, pos: dict[str, str]) -> None:
        chunk = ET.SubElement(
            parent,
            f"{{{SVG_NS}}}tspan",
            {**pos, "text-anchor": "start", "dx": shift, "rotate": "0"},
        )
        run = _styled_run_tspan(chunk, {"node": style_node, "text": "H"}, SVG_NS)
        for ak in _PROBE_PAINT_ATTRS:
            run.attrib.pop(ak, None)
        run.set("fill", "#000000")
        run.set("visibility", "visible")

    adv_ids: dict[bytes, str] = {}
    adv_pairs: list[tuple[ET.Element, ET.Element]] = []
    ctx_probe = ET.Element(f"{{{SVG_NS}}}svg", {"width": "10", "height": "10"})
    ctx_keys: list[tuple[int, int]] = []
    wanted: list[tuple[tuple[int, int], str]] = []
    for t_idx, rt in enumerate(raw_texts):
        layout = rt.get("chunk_layout") or []
        text_elem: ET.Element = rt["text_elem"]
        for pos, (prev, nxt) in enumerate(zip(layout, layout[1:])):
            if nxt["abs_x"] is not None:
                continue
            key = (t_idx, prev["chunk_index"])
            runs = _chunk_style_runs(prev["node"])
            nxt_runs = [r for r in _chunk_style_runs(nxt["node"]) if r["text"]]
            sen_style = (nxt_runs[0] if nxt_runs else (runs[-1] if runs else {"node": text_elem}))["node"]
            text_attrs = _text_level_attrs(text_elem)

            # (a) Styled advance: zero-origin start-anchored copy of the chunk + sentinel.
            adv = ET.Element(f"{{{SVG_NS}}}text", text_attrs)
            adv.set("xml:space", "preserve")
            inner_dx = _chunk_dx(text_elem, prev)[1]
            if any(v > 0.0 for v in inner_dx):
                adv.set("dx", " ".join(["0", *(f"{max(0.0, v):.9g}" for v in inner_dx)]))
            node = copy.deepcopy(prev["node"])
            node.tail = None
            for sub in node.iter():
                for ak in ("id", *_PROBE_POSITION_ATTRS, *_PROBE_PAINT_ATTRS):
                    sub.attrib.pop(ak, None)
            node.attrib.update({"x": "0", "y": "0", "text-anchor": "start"})
            adv.append(node)
            _add_sentinel(adv, sen_style, {"y": "0"})
            content = ET.tostring(adv)
            uid = adv_ids.get(content)
            if uid is None:
                if len(adv_ids) >= ADVANCE_PROBE_MAX:
                    raise TextMeasurementError(
                        f"More than {ADVANCE_PROBE_MAX} distinct text advances to measure."
                    )
                uid = str(len(adv_ids))
                adv_ids[content] = uid
                adv.set("id", f"__adv_{uid}")
                base = ET.Element(f"{{{SVG_NS}}}text", {"id": f"__sen_{uid}", **text_attrs})
                base.set("xml:space", "preserve")
                _add_sentinel(base, sen_style, {"x": "0", "y": "0"})
                adv_pairs.append((adv, base))
            wanted.append((key, uid))

            # (b) Original-context cursor: truncated copy + sentinel (capped; see _advance_is_exact).
            if len(ctx_keys) >= CURSOR_PROBE_MAX:
                continue
            ctx_keys.append(key)
            ctx = ET.SubElement(
                ctx_probe, f"{{{SVG_NS}}}text", {"id": f"__ctx_{t_idx}_{prev['chunk_index']}"}
            )
            for ak, av in text_elem.attrib.items():
                if ak not in _PROBE_STRIP_ATTRS:
                    ctx.set(ak, av)
            ctx.set("xml:space", "preserve")
            ctx.text = text_elem.text
            for info in layout[: pos + 1]:
                node = copy.deepcopy(info["node"])
                for sub in node.iter():
                    sub.attrib.pop("id", None)
                ctx.append(node)
            nxt_y = nxt["node"].attrib.get("y")
            _add_sentinel(ctx, sen_style, {"y": nxt_y} if nxt_y is not None else {})
    if not wanted:
        return {}, {}

    boxes: dict[str, BBox] = {}
    for start in range(0, len(adv_pairs), ADVANCE_PROBE_BATCH):
        root = ET.Element(f"{{{SVG_NS}}}svg", {"width": "10", "height": "10"})
        for pair in adv_pairs[start : start + ADVANCE_PROBE_BATCH]:
            root.extend(pair)
        boxes.update(_query_text_probes(root, font_args, tmp, f"chunk_advance_query_{start}"))
    if ctx_keys:
        boxes.update(_query_text_probes(ctx_probe, font_args, tmp, "chunk_cursor_query"))

    advances: dict[tuple[int, int], float] = {}
    cursors: dict[tuple[int, int], float] = {}
    half = 0.5 * CURSOR_PROBE_SHIFT_PX
    sentinel_x1: dict[tuple[int, int], float] = {}
    for key, uid in wanted:
        adv_box, sen_box = boxes.get(f"__adv_{uid}"), boxes.get(f"__sen_{uid}")
        if sen_box is None or sen_box.x1 <= half:
            continue
        sentinel_x1[key] = sen_box.x1
        # Without its sentinel the probe's right edge is ordinary ink near the origin.
        if adv_box is not None and adv_box.x1 > half:
            advances[key] = round(adv_box.x1 - sen_box.x1, 3)
    for key in ctx_keys:
        ctx_box = boxes.get(f"__ctx_{key[0]}_{key[1]}")
        if ctx_box is None or key not in sentinel_x1:
            continue
        cur = ctx_box.x1 - sentinel_x1[key]
        # Bounded: the displaced sentinel must be the rightmost ink of the probe.
        if abs(cur) < half and ctx_box.x1 > half:
            # f32 layout at the displaced magnitude carries ~1e-3 px noise.
            cursors[key] = round(cur, 2)
    return advances, cursors


def _build_text_runs(
    raw_texts: list[dict],
    query_boxes: dict[str, BBox],
    vp_w: float,
    vp_h: float,
    font_args: list[str],
    tmp: Path,
) -> list[TextItem]:
    """Builds `TextItem` and per-run `TextRun` bboxes (using `resvg --query-all` when needed)."""
    SVG_NS = "http://www.w3.org/2000/svg"
    aux_svg = ET.Element(f"{{{SVG_NS}}}svg", {"width": str(vp_w), "height": str(vp_h)})
    needs_aux_query = False

    def _mat_attr(m: Matrix) -> str:
        return f"matrix({m[0]} {m[1]} {m[2]} {m[3]} {m[4]} {m[5]})"

    def _isolated_chunk(t_el: ET.Element, chunk_node: ET.Element, text_elem: ET.Element,
                        origin: tuple[float, float] | None) -> None:
        if chunk_node is text_elem:
            for ak in ("x", "y", "text-anchor"):
                if ak in text_elem.attrib:
                    t_el.set(ak, text_elem.attrib[ak])
            for sub in chunk_node:
                t_el.append(copy.deepcopy(sub))
            t_el.text = chunk_node.text
            return
        node = copy.deepcopy(chunk_node)
        if origin is not None:
            # Assign the resolved cursor origin for any axis the chunk does not reset itself.
            if _first_length_token(node.attrib.get("x")) is None:
                node.set("x", f"{origin[0]:.6g}")
            if _first_length_token(node.attrib.get("y")) is None:
                node.set("y", f"{origin[1]:.6g}")
        if "text-anchor" not in node.attrib and "text-anchor" in text_elem.attrib:
            node.set("text-anchor", text_elem.attrib["text-anchor"])
        t_el.append(node)

    advances_by_text: dict[int, dict[int, float]] = {}
    cursors_by_text: dict[int, dict[int, float]] = {}
    for measured, by_text in zip(
        _measure_chunk_advances(raw_texts, font_args, tmp), (advances_by_text, cursors_by_text)
    ):
        for (ti, ci), val in measured.items():
            by_text.setdefault(ti, {})[ci] = val

    for t_idx, rt in enumerate(raw_texts):
        chunks = rt["chunks"]
        non_empty_runs = [r for ch in chunks for r in ch["runs"] if r["text"].strip()]
        if len(chunks) <= 1 and len(non_empty_runs) <= 1:
            continue
        if rt["elem_id"] not in query_boxes:
            continue  # nothing of this text renders, so there is nothing to position
        needs_aux_query = True
        text_elem: ET.Element = rt["text_elem"]
        mat: Matrix = rt["matrix"]
        mat_str = _mat_attr(mat)
        dx_attr = text_elem.attrib.get("dx")
        dy_attr = text_elem.attrib.get("dy")

        # Count characters per chunk so dx/dy lists slice cleanly when present.
        dx_tokens = dx_attr.split() if dx_attr else []
        dy_tokens = dy_attr.split() if dy_attr else []
        layout = rt.get("chunk_layout") or []
        layout_by_idx = {info["chunk_index"]: info for info in layout}
        origins = _resolve_text_chunk_origins(
            text_elem,
            layout,
            advances_by_text.get(t_idx, {}),
            cursors_by_text.get(t_idx, {}),
        )

        for ch in chunks:
            c_idx = ch["chunk_index"]
            chunk_node: ET.Element = ch["chunk_node"]
            chunk_text_len = sum(len(r["text"]) for r in ch["runs"])
            info = layout_by_idx.get(c_idx) if chunk_node is not text_elem else None
            char_cursor = info["char_start"] if info is not None else 0
            if info is not None:
                chunk_text_len = info["n_chars"]
            origin = origins.get(c_idx) if info is not None else None
            chunk_dx = " ".join(dx_tokens[char_cursor : char_cursor + chunk_text_len]) if dx_tokens else None
            chunk_dy = " ".join(dy_tokens[char_cursor : char_cursor + chunk_text_len]) if dy_tokens else None

            # Query 1: exact chunk bbox in viewport coords.
            t_chk = ET.SubElement(
                aux_svg,
                f"{{{SVG_NS}}}text",
                {
                    "id": f"__chk_{t_idx}_{c_idx}",
                    "transform": mat_str,
                    "xml:space": "preserve",
                },
            )
            if chunk_dx:
                t_chk.set("dx", chunk_dx)
            if chunk_dy:
                t_chk.set("dy", chunk_dy)
            _isolated_chunk(t_chk, chunk_node, text_elem, origin)

            # Query 2: if chunk has multiple runs, measure local chunk + prefixes + individual runs.
            runs = ch["runs"]
            non_empty_in_chunk = [r for r in runs if r["text"].strip()]
            if len(non_empty_in_chunk) > 1:
                # Local (untransformed) chunk for exact baseline/left-edge origin.
                t_loc = ET.SubElement(
                    aux_svg,
                    f"{{{SVG_NS}}}text",
                    {"id": f"__loc_{t_idx}_{c_idx}", "xml:space": "preserve"},
                )
                if chunk_dx:
                    t_loc.set("dx", chunk_dx)
                if chunk_dy:
                    t_loc.set("dy", chunk_dy)
                _isolated_chunk(t_loc, chunk_node, text_elem, origin)

                # Prefixes 0..j at (0, 0) start-anchored to measure exact cumulative advances.
                for j in range(len(runs)):
                    pre_len = sum(len(runs[k]["text"]) for k in range(j + 1))
                    t_pre = ET.SubElement(
                        aux_svg,
                        f"{{{SVG_NS}}}text",
                        {"id": f"__pre_{t_idx}_{c_idx}_{j}", "xml:space": "preserve"},
                    )
                    if dx_tokens:
                        p_dx = " ".join(dx_tokens[char_cursor : char_cursor + pre_len])
                        if p_dx:
                            t_pre.set("dx", p_dx)
                    ts_wrap = ET.SubElement(t_pre, f"{{{SVG_NS}}}tspan", {"x": "0", "y": "0"})
                    for k in range(j + 1):
                        rn = copy.deepcopy(runs[k]["node"])
                        # Keep styling attrs only, clear nested children & set exact run text.
                        rn_clean = ET.SubElement(ts_wrap, f"{{{SVG_NS}}}tspan")
                        for ak, av in rn.attrib.items():
                            if ak not in ("id", "x", "y", "dx", "dy", "text-anchor"):
                                rn_clean.set(ak, av)
                        rn_clean.text = runs[k]["text"]

                    # Individual run at (0, 0) for its own vertical bounds.
                    if runs[j]["text"].strip():
                        t_ind = ET.SubElement(
                            aux_svg,
                            f"{{{SVG_NS}}}text",
                            {"id": f"__ind_{t_idx}_{c_idx}_{j}", "xml:space": "preserve"},
                        )
                        ts_ind = ET.SubElement(t_ind, f"{{{SVG_NS}}}tspan", {"x": "0", "y": "0"})
                        rn = runs[j]["node"]
                        for ak, av in rn.attrib.items():
                            if ak not in ("id", "x", "y", "dx", "dy", "text-anchor"):
                                ts_ind.set(ak, av)
                        ts_ind.text = runs[j]["text"]

    aux_boxes: dict[str, BBox] = {}
    if needs_aux_query:
        aux_boxes = _query_text_probes(aux_svg, font_args, tmp, "runs_query")

    texts: list[TextItem] = []
    for t_idx, rt in enumerate(raw_texts):
        full_bbox = query_boxes.get(rt["elem_id"])
        if full_bbox is None or (full_bbox.w <= 0.0 and full_bbox.h <= 0.0):
            continue
        mat: Matrix = rt["matrix"]
        chunks = rt["chunks"]
        built_runs: list[TextRun] = []

        if len(chunks) <= 1 and sum(1 for ch in chunks for r in ch["runs"] if r["text"].strip()) <= 1:
            r = next((r for ch in chunks for r in ch["runs"] if r["text"].strip()), None)
            if r is not None:
                built_runs.append(
                    TextRun(
                        run_id=f"{rt['elem_id']}_r0",
                        parent_text_id=rt["elem_id"],
                        chunk_index=0,
                        order=rt["order"],
                        text=r["text"],
                        bbox=full_bbox,
                        clip_bbox=rt["clip_bbox"],
                        font_px=r["font_px"],
                        is_bold=r["is_bold"],
                        fill_rgb=r["fill_rgb"],
                        fill_opacity=r["fill_opacity"],
                        is_visible=r["fill_opacity"] > 0.01,
                    )
                )
        else:
            r_counter = 0
            for ch in chunks:
                c_idx = ch["chunk_index"]
                chk_bbox = aux_boxes.get(f"__chk_{t_idx}_{c_idx}") or full_bbox
                runs = ch["runs"]
                non_empty_in_chunk = [r for r in runs if r["text"].strip()]
                if len(non_empty_in_chunk) == 1:
                    r = non_empty_in_chunk[0]
                    built_runs.append(
                        TextRun(
                            run_id=f"{rt['elem_id']}_r{r_counter}",
                            parent_text_id=rt["elem_id"],
                            chunk_index=c_idx,
                            order=rt["order"],
                            text=r["text"],
                            bbox=chk_bbox,
                            clip_bbox=rt["clip_bbox"],
                            font_px=r["font_px"],
                            is_bold=r["is_bold"],
                            fill_rgb=r["fill_rgb"],
                            fill_opacity=r["fill_opacity"],
                            is_visible=r["fill_opacity"] > 0.01,
                        )
                    )
                    r_counter += 1
                else:
                    loc_box = aux_boxes.get(f"__loc_{t_idx}_{c_idx}")
                    last_pre = aux_boxes.get(f"__pre_{t_idx}_{c_idx}_{len(runs) - 1}")
                    total_pre_w = last_pre.w if last_pre and last_pre.w > 0.0 else (loc_box.w if loc_box else 1.0)
                    prev_x = 0.0
                    for j, r in enumerate(runs):
                        pre_box = aux_boxes.get(f"__pre_{t_idx}_{c_idx}_{j}")
                        cur_x = pre_box.w if pre_box is not None else prev_x
                        if r["text"].strip():
                            if loc_box is not None and total_pre_w > 1e-6:
                                scale_w = loc_box.w / total_pre_w
                                lx0 = loc_box.x0 + prev_x * scale_w
                                lx1 = loc_box.x0 + max(prev_x + 0.5, cur_x) * scale_w
                                ind_box = aux_boxes.get(f"__ind_{t_idx}_{c_idx}_{j}")
                                if ind_box is not None and ind_box.h > 0.0:
                                    # Keep chunk baseline alignment while reflecting run's own cap/descender height.
                                    ly0 = max(loc_box.y0, loc_box.y1 - max(ind_box.h, 1.0)) if ind_box.h < loc_box.h * 0.85 else loc_box.y0
                                    ly1 = loc_box.y1
                                else:
                                    ly0, ly1 = loc_box.y0, loc_box.y1
                                run_bbox = _transform_bbox(mat, BBox(lx0, ly0, lx1, ly1))
                            else:
                                run_bbox = chk_bbox
                            built_runs.append(
                                TextRun(
                                    run_id=f"{rt['elem_id']}_r{r_counter}",
                                    parent_text_id=rt["elem_id"],
                                    chunk_index=c_idx,
                                    order=rt["order"],
                                    text=r["text"],
                                    bbox=run_bbox,
                                    clip_bbox=rt["clip_bbox"],
                                    font_px=r["font_px"],
                                    is_bold=r["is_bold"],
                                    fill_rgb=r["fill_rgb"],
                                    fill_opacity=r["fill_opacity"],
                                    is_visible=r["fill_opacity"] > 0.01,
                                )
                            )
                            r_counter += 1
                        prev_x = max(prev_x, cur_x)

        texts.append(
            TextItem(
                elem_id=rt["elem_id"],
                order=rt["order"],
                parent_group_id=rt["parent_group_id"],
                text=rt["text"],
                bbox=full_bbox,
                clip_bbox=rt["clip_bbox"],
                min_font_px=rt["min_font_px"],
                effective_font_px=rt["effective_font_px"],
                is_bold=rt["is_bold"],
                fill_rgb=rt["fill_rgb"],
                fill_opacity=rt["fill_opacity"],
                runs=built_runs,
            )
        )

    return texts


def _is_axis_aligned_rect_path(p: PathItem) -> bool:
    """True if path is a filled axis-aligned 4-corner rectangle (not circle/polygon/curve)."""
    if p.has_curves or not p.has_closed_area or p.bbox.area <= 0.0:
        return False
    closed_sps = [sp for sp in p.subpaths if sp.is_effectively_closed]
    if len(closed_sps) != 1:
        return False
    sp = closed_sps[0]
    if abs(sp.signed_area) < 0.98 * p.bbox.area:
        return False
    # Every vertex must lie on the bbox boundary (4-corner axis-aligned rect).
    bx0, by0, bx1, by1 = p.bbox.x0, p.bbox.y0, p.bbox.x1, p.bbox.y1
    tol = 1.0
    for vx, vy in sp.points:
        on_x = abs(vx - bx0) <= tol or abs(vx - bx1) <= tol
        on_y = abs(vy - by0) <= tol or abs(vy - by1) <= tol
        if not (on_x and on_y):
            return False
    return True


def _is_compound_sibling_part(
    part: PathItem,
    prev_paths: Sequence[PathItem],
    texts: Sequence[TextItem],
) -> bool:
    """Detects a curved unlabeled sub-part (cylinder cap or d2 `c4-person` head) in the same `<g>`."""
    if not part.has_curves or part.parent_group_id is None:
        return False
    # Never exempt a shape that carries its own label text inside it.
    if any(part.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0) for t in texts):
        return False
    for prev in reversed(prev_paths):
        if prev.parent_group_id != part.parent_group_id:
            continue
        if prev.fill_rgb != part.fill_rgb or prev.stroke_rgb != part.stroke_rgb:
            continue
        # Case 1: Cylinder elliptical top cap sitting flush across body's top edge.
        if (
            part.bbox.h <= 24.0
            and abs(prev.bbox.x0 - part.bbox.x0) <= 2.5
            and abs(prev.bbox.x1 - part.bbox.x1) <= 2.5
            and prev.bbox.h > part.bbox.h * 1.4
            and abs(part.bbox.cy - prev.bbox.y0) <= 4.0
        ):
            return True
        # Case 2: Compound person glyph head (circle centered above body, small top-edge overlap).
        iw, ih, _ = part.bbox.intersection(prev.bbox)
        if (
            part.bbox.area < prev.bbox.area * 0.65
            and abs(part.bbox.cx - prev.bbox.cx) <= 4.0
            and part.bbox.y0 < prev.bbox.y0
            and 0.0 < ih <= min(10.0, part.bbox.h * 0.35)
            and iw > 0.0
        ):
            return True
    return False


def _classify_elements(
    paths: list[PathItem],
    texts: list[TextItem],
    vp_w: float,
    vp_h: float,
) -> tuple[
    tuple[int, int, int],
    list[PathItem],
    list[PathItem],
    list[PathItem],
    list[PathItem],
    list[PathItem],
]:
    """Classifies backdrops, filled shapes, peer boxes, opaque halos, and open connectors."""
    vp_area = vp_w * vp_h
    vp_box = BBox(0.0, 0.0, vp_w, vp_h)
    canvas_bg_rgb: tuple[int, int, int] = (255, 255, 255)
    found_bg = False

    # 1. Canvas backdrops: filled axis-aligned 4-corner rect covering >=90% viewport area.
    for p in paths:
        if (p.has_visible_fill or p.fill_is_pattern) and _is_axis_aligned_rect_path(p):
            _, _, inter_vp = p.bbox.intersection(vp_box)
            if vp_area > 0.0 and inter_vp >= 0.90 * vp_area:
                p.is_backdrop = True
                if not found_bg and p.fill_rgb is not None and p.fill_opacity >= 0.85:
                    canvas_bg_rgb = p.fill_rgb
                    found_bg = True

    filled_shapes: list[PathItem] = [
        p
        for p in paths
        if (not p.is_backdrop) and p.has_visible_fill and (not p.fill_is_pattern)
    ]
    closed_stroked_boxes: list[PathItem] = [
        p
        for p in paths
        if (not p.is_backdrop)
        and (not p.has_visible_fill)
        and p.has_visible_stroke
        and p.stroke_opacity >= 0.5
        and p.has_closed_area
        and max(p.bbox.w, p.bbox.h) >= 16.0
        and min(p.bbox.w, p.bbox.h) >= 10.0
        and p.bbox.area >= 120.0
    ]
    opaque_backdrops: list[PathItem] = [
        p for p in filled_shapes if p.fill_opacity >= 0.85
    ]

    # Preliminary open stroked paths (length >= 12px).
    open_stroked: list[PathItem] = [
        p
        for p in paths
        if (not p.is_backdrop)
        and p.has_visible_stroke
        and any(sp.length >= 12.0 for sp in p.open_subpaths)
    ]

    # 2. Edge-label pills (D-007 / M2-I2 / R1-04): ONLY stroke-less filled boxes enclosing text
    #    whose exact bbox intersects an earlier connector's painted stroke geometry (no extra pad).
    for p in filled_shapes:
        if p.has_visible_stroke or p.bbox.h > 26.0:
            continue
        wrapped_texts = [
            t
            for t in texts
            if t.order > p.order
            and p.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)
            and p.bbox.intersection(t.bbox)[2] >= 0.70 * max(1e-6, t.bbox.area)
            and p.bbox.h <= max(24.0, t.effective_font_px * 2.5)
            and p.bbox.w <= t.bbox.w + 40.0
        ]
        if not wrapped_texts:
            continue
        on_connector = False
        for c in open_stroked:
            if c.order >= p.order:
                continue
            half_sw = 0.5 * c.stroke_width
            if not c.bbox.overlaps(p.bbox, tol=half_sw):
                continue
            for sp in c.open_subpaths:
                if any(
                    _segment_to_bbox_dist(sa, sb, p.bbox) <= half_sw
                    for sa, sb in sp.segments
                ):
                    on_connector = True
                    break
            if on_connector:
                break
        if on_connector:
            p.is_label_pill = True

    # 3. Solid peer boxes (excluding backdrops, label pills, tiny arrowheads/dots, compound caps/heads).
    peer_boxes: list[PathItem] = []
    for p in filled_shapes:
        if p.is_label_pill:
            continue
        if p.fill_opacity < 0.35:
            continue
        if max(p.bbox.w, p.bbox.h) < 16.0 or p.bbox.area < 120.0:
            continue
        if min(p.bbox.w, p.bbox.h) < 10.0:
            continue
        if _is_compound_sibling_part(p, peer_boxes, texts):
            continue
        peer_boxes.append(p)

    # 4. Flag internal decorative divider/underline subpaths inside a single closed contour.
    # Evaluate per open subpath against closed contours only so an open wall on a mixed path
    # can never supply its own boundary evidence while a divider sharing its outline stays exempt.
    container_candidates = peer_boxes + closed_stroked_boxes
    closed_contours = [
        csp
        for box in container_candidates
        for csp in box.subpaths
        if csp.is_effectively_closed
    ]
    for p in open_stroked:
        # Skip wall-break candidates (stroke matches canvas bg).
        if (
            p.stroke_rgb is not None
            and _rgb_max_diff(p.stroke_rgb, canvas_bg_rgb) <= 20
            and p.stroke_width >= 2.5
        ):
            continue
        open_indexed = [
            (sp_idx, sp)
            for sp_idx, sp in enumerate(p.subpaths)
            if not sp.is_effectively_closed
        ]
        for sp_idx, sp in open_indexed:
            if len(sp.points) != 2:
                continue
            a, b = sp.points[0], sp.points[1]
            is_hv = abs(a[0] - b[0]) <= 1.5 or abs(a[1] - b[1]) <= 1.5
            if not is_hv:
                continue
            for csp in closed_contours:
                if not (
                    csp.bbox.contains_point(a[0], a[1], tol=2.0)
                    and csp.bbox.contains_point(b[0], b[1], tol=2.0)
                ):
                    continue
                da = _point_to_subpath_dist(a, csp)
                db = _point_to_subpath_dist(b, csp)
                if da <= 5.0 and db <= 5.0:
                    nested = [
                        nb_csp
                        for nb_csp in closed_contours
                        if nb_csp is not csp
                        and _is_strict_container(csp.bbox, nb_csp.bbox)
                    ]
                    touches_nested = [
                        nb_csp
                        for nb_csp in nested
                        if _point_to_subpath_dist(a, nb_csp) <= 6.0
                        or _point_to_subpath_dist(b, nb_csp) <= 6.0
                    ]
                    if len(touches_nested) < 2:
                        p.internal_divider_subpaths.add(sp_idx)
                        break
        if len(open_indexed) == 1 and len(p.internal_divider_subpaths) == 1:
            p.is_internal_divider = True

    return (
        canvas_bg_rgb,
        filled_shapes,
        closed_stroked_boxes,
        peer_boxes,
        opaque_backdrops,
        open_stroked,
    )


def _check_pixel_contrast_and_blank(
    img: RgbImage,
    vp_w: float,
    vp_h: float,
    texts: Sequence[TextItem],
) -> tuple[list[dict], float | None, bool]:
    """Checks non-blank PNG density and per-run WCAG 2.1 contrast (CSS px thresholds)."""
    errors: list[dict] = []
    if img.width <= 0 or img.height <= 0 or vp_w <= 0.0 or vp_h <= 0.0:
        return (errors, None, True)

    corner = img.pixel_at(min(2, img.width - 1), min(2, img.height - 1))
    stride_x = max(1, img.width // 240)
    stride_y = max(1, img.height // 180)
    non_bg = 0
    for y in range(0, img.height, stride_y):
        for x in range(0, img.width, stride_x):
            px = img.pixel_at(x, y)
            if _rgb_max_diff(px, corner) > 12:
                non_bg += 1
                if non_bg >= 8:
                    break
        if non_bg >= 8:
            break
    if non_bg < 4:
        return (errors, None, True)

    sx = img.width / vp_w
    sy = img.height / vp_h
    pad_lo = max(2, int(round(2.0 * sx)))
    pad_hi = max(3, int(round(3.5 * sx)))
    min_ratio_seen: float | None = None

    for t in texts:
        for run in t.runs:
            if not run.text.strip():
                continue
            if sum(1 for c in run.text if c.isalnum()) < 1:
                continue

            # Explicit zero-opacity or fill=none run fails contrast immediately and is invisible.
            if run.fill_opacity <= 0.01:
                run.is_visible = False
                run.contrast_ratio_measured = 1.0
                if min_ratio_seen is None or 1.0 < min_ratio_seen:
                    min_ratio_seen = 1.0
                is_large = (run.font_px + 1e-4 >= WCAG_LARGE_NORMAL_PX) or (
                    run.is_bold and run.font_px + 1e-4 >= WCAG_LARGE_BOLD_PX
                )
                limit = WCAG_AA_LARGE if is_large else WCAG_AA_NORMAL_RASTER
                errors.append(
                    {
                        "code": "CONTRAST",
                        "severity": "error",
                        "element_id": t.elem_id,
                        "run_id": run.run_id,
                        "text": run.text.strip(),
                        "bbox": run.bbox.as_list(),
                        "measured": 1.0,
                        "limit": limit,
                        "message": (
                            f"Text run `{run.text.strip()}` has zero fill opacity "
                            f"(contrast 1.00:1 < {limit:.1f}:1)."
                        ),
                    }
                )
                continue

            # Intersect with clip_bbox if present so fully clipped-out runs are flagged invisible.
            eff_box = run.bbox
            if run.clip_bbox is not None:
                eff_box = run.bbox.intersect_box(run.clip_bbox)
                if eff_box.w < 1.0 or eff_box.h < 1.0:
                    run.is_visible = False
                    continue

            if eff_box.w < 3.0 or eff_box.h < 4.0:
                continue

            x0 = max(0, min(img.width - 1, int(math.floor(eff_box.x0 * sx))))
            y0 = max(0, min(img.height - 1, int(math.floor(eff_box.y0 * sy))))
            x1 = max(x0 + 1, min(img.width, int(math.ceil(eff_box.x1 * sx))))
            y1 = max(y0 + 1, min(img.height, int(math.ceil(eff_box.y1 * sy))))

            # Sample perimeter halo outside tight glyph run bbox (top/bottom prioritized for inline spans).
            halo: list[tuple[int, int, int]] = []
            for pad in (pad_lo, pad_hi):
                hx0 = max(0, x0 - pad)
                hy0 = max(0, y0 - pad)
                hx1 = min(img.width, x1 + pad)
                hy1 = min(img.height, y1 + pad)
                step_h = max(1, (hx1 - hx0) // 120)
                step_v = max(1, (y1 - y0) // 60)
                for hx in range(hx0, hx1, step_h):
                    if hy0 < y0:
                        halo.append(img.pixel_at(hx, hy0))
                    if y1 < hy1:
                        halo.append(img.pixel_at(hx, hy1 - 1))
                # Include left/right halo only for standalone runs so adjacent inline glyphs don't skew bg.
                if len(t.runs) == 1:
                    for hy in range(y0, y1, step_v):
                        if hx0 < x0:
                            halo.append(img.pixel_at(hx0, hy))
                        if x1 < hx1:
                            halo.append(img.pixel_at(x1 - 1, hy))
                if len(halo) >= 8:
                    break

            if len(halo) < 4:
                continue

            halo_sorted = sorted(halo, key=relative_luminance)
            bg_rgb = halo_sorted[len(halo_sorted) // 2]

            is_large = (run.font_px + 1e-4 >= WCAG_LARGE_NORMAL_PX) or (
                run.is_bold and run.font_px + 1e-4 >= WCAG_LARGE_BOLD_PX
            )
            limit = WCAG_AA_LARGE if is_large else WCAG_AA_NORMAL_RASTER

            box_w = x1 - x0
            box_h = y1 - y0
            # Keep full resolution on small/medium boxes; bound work on huge banners.
            step = 1 if (box_w * box_h <= 120_000) else max(2, int(math.sqrt((box_w * box_h) / 100_000)))
            best_1 = 1.0
            best_2 = 1.0
            for py in range(y0, y1, step):
                for px in range(x0, x1, step):
                    r = contrast_ratio(img.pixel_at(px, py), bg_rgb)
                    if r >= best_1:
                        best_2 = best_1
                        best_1 = r
                    elif r > best_2:
                        best_2 = r

            peak_ratio = best_2 if (box_w * box_h) >= 2 else best_1
            run.contrast_ratio_measured = peak_ratio
            if peak_ratio < 1.5:
                run.is_visible = False

            if min_ratio_seen is None or peak_ratio < min_ratio_seen:
                min_ratio_seen = peak_ratio

            if peak_ratio + 1e-6 < limit:
                errors.append(
                    {
                        "code": "CONTRAST",
                        "severity": "error",
                        "element_id": t.elem_id,
                        "run_id": run.run_id,
                        "text": run.text.strip(),
                        "bbox": run.bbox.as_list(),
                        "measured": round(peak_ratio, 2),
                        "limit": limit,
                        "message": (
                            f"Rendered contrast {peak_ratio:.2f}:1 for `{run.text.strip()}` "
                            f"is below WCAG AA floor {limit:.1f}:1 (bg={bg_rgb})."
                        ),
                    }
                )

    return (errors, round(min_ratio_seen, 2) if min_ratio_seen is not None else None, False)


def _is_stroke_visible_against_bg(
    p: PathItem, canvas_bg_rgb: tuple[int, int, int]
) -> bool:
    """True if stroke has visible contrast (>= 1.5:1) against canvas background."""
    if not p.has_visible_stroke or p.stroke_width < 0.25:
        return False
    if p.stroke_rgb is None:
        return True
    eff = _blend_rgb(p.stroke_rgb, canvas_bg_rgb, p.stroke_opacity)
    return contrast_ratio(eff, canvas_bg_rgb) >= VISIBLE_STROKE_MIN_CONTRAST


def _render_isolated_text_mask_resvg(
    simp_root: ET.Element,
    vp_w: float,
    vp_h: float,
    ab_zoom: float,
    font_args: list[str],
    tmp: Path,
    tag_idx: int,
    comp_rgb: tuple[int, int, int],
    target_text_ids: set[str],
    expected_w: int,
    expected_h: int,
) -> tuple[RgbImage, set[str]] | None:
    """Renders ONLY `target_text_ids` (with ancestor transforms/clips/masks/opacity) over solid `comp_rgb`."""
    iso_root = copy.deepcopy(simp_root)
    found_ids: set[str] = set()

    def _keep_only_targets(elem: ET.Element) -> bool:
        tag = _local_name(elem.tag)
        if tag in NON_RENDERING_TAGS:
            return False
        if tag == "text":
            eid = elem.attrib.get("id")
            if eid and eid in target_text_ids:
                found_ids.add(eid)
                return True
            elem.set("display", "none")
            return False
        if tag in (
            "path",
            "rect",
            "circle",
            "ellipse",
            "line",
            "polyline",
            "polygon",
            "image",
            "use",
        ):
            elem.set("display", "none")
            return False
        has_target = False
        for ch in elem:
            if _local_name(ch.tag) in NON_RENDERING_TAGS:
                continue
            if _keep_only_targets(ch):
                has_target = True
        if elem is not iso_root and not has_target:
            elem.set("display", "none")
        return has_target

    _keep_only_targets(iso_root)
    if not found_ids:
        return None

    # Full-viewport solid background rect in complementary RGB at index 0.
    bg_x, bg_y, bg_w, bg_h = 0.0, 0.0, vp_w, vp_h
    vb = iso_root.attrib.get("viewBox")
    if vb:
        vb_nums = [float(x) for x in _NUM_RE.findall(vb)]
        if len(vb_nums) == 4 and vb_nums[2] > 0.0 and vb_nums[3] > 0.0:
            bg_x, bg_y, bg_w, bg_h = vb_nums[0], vb_nums[1], vb_nums[2], vb_nums[3]

    ns_prefix = iso_root.tag[: len(iso_root.tag) - len(_local_name(iso_root.tag))]
    bg_rect = ET.Element(
        f"{ns_prefix}rect",
        {
            "x": f"{bg_x:.6g}",
            "y": f"{bg_y:.6g}",
            "width": f"{bg_w:.6g}",
            "height": f"{bg_h:.6g}",
            "fill": f"rgb({comp_rgb[0]},{comp_rgb[1]},{comp_rgb[2]})",
            "stroke": "none",
        },
    )
    iso_root.insert(0, bg_rect)

    iso_svg_path = tmp / f"tol_text_{tag_idx}.svg"
    iso_png_path = tmp / f"tol_text_{tag_idx}.png"
    ET.ElementTree(iso_root).write(iso_svg_path, encoding="unicode")

    proc_iso = _run_subprocess(
        [
            "resvg",
            "--quiet",
            "--zoom",
            f"{ab_zoom:.6g}",
            *font_args,
            str(iso_svg_path),
            str(iso_png_path),
        ]
    )
    if proc_iso.returncode != 0 or not iso_png_path.is_file():
        return None
    try:
        iso_img = _decode_png_rgb_fast(iso_png_path.read_bytes())
    except ValueError:
        return None
    if iso_img.width != expected_w or iso_img.height != expected_h:
        return None
    return (iso_img, found_ids)


def _split_path_d_absolute_subpaths(d_raw: str) -> list[str] | None:
    """Splits an SVG path `d` with absolute `M` subpaths only; returns None if relative `m` appears."""
    if not d_raw or "m" in d_raw:
        return None
    parts = [part.strip() for part in re.split(r"(?=M)", d_raw) if part.strip()]
    if not parts or not all(part.startswith("M") for part in parts):
        return None
    return parts


def _verify_line_visibility_resvg(
    simp_root: ET.Element,
    vp_w: float,
    vp_h: float,
    font_args: list[str],
    tmp: Path,
    candidate_checks: list[
        tuple[TextRun, TextItem, PathItem, bool, frozenset[int] | None, list[Subpath]]
    ],
) -> dict[tuple[str, str], bool]:
    """Pixel-accurate A/B + glyph-occupancy `resvg` check for `TEXT_ON_LINE` (D-011)."""
    results: dict[tuple[str, str], bool] = {}
    if not candidate_checks:
        return results

    # Group candidate connectors per text run so coincident/duplicate connectors hitting
    # the same run are suppressed simultaneously in the control render (R1-03).
    # Track active subpath indices per elem_id so exempt sibling subpaths stay painted in mod_img.
    by_run: dict[
        str,
        tuple[
            TextRun,
            dict[str, tuple[PathItem, bool, frozenset[int] | None, list[Subpath]]],
        ],
    ] = {}
    comp_to_text_ids: dict[tuple[int, int, int], set[str]] = {}
    run_comp_rgb: dict[str, tuple[int, int, int]] = {}
    run_text_id: dict[str, str] = {}
    for run, t, line, analytic_unmasked, active_idx, kept_sps in candidate_checks:
        _, line_map = by_run.setdefault(run.run_id, (run, {}))
        prev = line_map.get(line.elem_id)
        if prev is None:
            line_map[line.elem_id] = (line, analytic_unmasked, active_idx, list(kept_sps))
        else:
            prev_line, prev_unmasked, prev_idx, prev_sps = prev
            merged_idx = (
                None
                if (prev_idx is None or active_idx is None)
                else (prev_idx | active_idx)
            )
            seen_sp_ids = {id(sp) for sp in prev_sps}
            merged_sps = list(prev_sps)
            for sp in kept_sps:
                if id(sp) not in seen_sp_ids:
                    merged_sps.append(sp)
                    seen_sp_ids.add(id(sp))
            line_map[line.elem_id] = (
                prev_line,
                prev_unmasked or analytic_unmasked,
                merged_idx,
                merged_sps,
            )
        fg = run.fill_rgb or (0, 0, 0)
        comp_rgb = (
            0 if fg[0] >= 128 else 255,
            0 if fg[1] >= 128 else 255,
            0 if fg[2] >= 128 else 255,
        )
        run_comp_rgb[run.run_id] = comp_rgb
        run_text_id[run.run_id] = t.elem_id
        comp_to_text_ids.setdefault(comp_rgb, set()).add(t.elem_id)

    # Deduplicate renders across runs that share the exact same set of (elem_id, active_subpaths).
    by_line_set: dict[
        frozenset[tuple[str, frozenset[int] | None]],
        list[
            tuple[
                TextRun,
                list[tuple[PathItem, bool, frozenset[int] | None, list[Subpath]]],
            ]
        ],
    ] = {}
    for run, line_map in by_run.values():
        key_set = frozenset(
            (lid, entry[2]) for lid, entry in line_map.items()
        )
        by_line_set.setdefault(key_set, []).append((run, list(line_map.values())))

    # Build base no-text SVG once.
    base_root = copy.deepcopy(simp_root)
    for elem in base_root.iter():
        if _local_name(elem.tag) == "text":
            elem.set("display", "none")

    base_svg_path = tmp / "tol_base.svg"
    base_png_path = tmp / "tol_base.png"
    ET.ElementTree(base_root).write(base_svg_path, encoding="unicode")
    # Crisp 2x rasterization (capped at 4000px max dimension on oversized canvases).
    ab_zoom = min(2.0, 4000.0 / max(vp_w, vp_h, 1.0))
    ab_zoom = max(1e-3, ab_zoom)

    proc_base = _run_subprocess(
        [
            "resvg",
            "--quiet",
            "--zoom",
            f"{ab_zoom:.6g}",
            *font_args,
            str(base_svg_path),
            str(base_png_path),
        ]
    )
    if proc_base.returncode != 0 or not base_png_path.is_file():
        return results
    try:
        base_img = _decode_png_rgb_fast(base_png_path.read_bytes())
    except ValueError:
        return results
    sx = base_img.width / vp_w
    sy = base_img.height / vp_h

    # Render isolated glyph-occupancy image(s) at the exact same ab_zoom per unique comp_rgb.
    text_only_renders: dict[tuple[int, int, int], tuple[RgbImage, set[str]]] = {}
    for comp_idx, (comp_rgb, target_text_ids) in enumerate(comp_to_text_ids.items()):
        iso = _render_isolated_text_mask_resvg(
            simp_root,
            vp_w,
            vp_h,
            ab_zoom,
            font_args,
            tmp,
            comp_idx,
            comp_rgb,
            target_text_ids,
            base_img.width,
            base_img.height,
        )
        if iso is not None:
            text_only_renders[comp_rgb] = iso

    # Index elements by id in base_root for O(1) toggling.
    id_map: dict[str, ET.Element] = {}
    for elem in base_root.iter():
        eid = elem.attrib.get("id")
        if eid:
            id_map[eid] = elem

    for set_idx, (line_id_set, run_items) in enumerate(by_line_set.items()):
        line_by_id = {
            entry[0].elem_id: entry[0]
            for _, entries in run_items
            for entry in entries
        }
        toggled: list[tuple[ET.Element, str, str | None]] = []
        fallback_filter_lines: dict[str, tuple[float, list[tuple[tuple[float, float], tuple[float, float]]]]] = {}
        for lid, active_idx in sorted(line_id_set, key=lambda kv: kv[0]):
            target_elem = id_map.get(lid)
            if target_elem is None:
                continue
            line_obj = line_by_id.get(lid)
            if active_idx is not None and line_obj is not None:
                d_raw = target_elem.attrib.get("d", "")
                parts = _split_path_d_absolute_subpaths(d_raw)
                if parts is not None and len(parts) == len(line_obj.subpaths):
                    remain = [
                        parts[i]
                        for i in range(len(parts))
                        if i not in active_idx
                    ]
                    if remain:
                        toggled.append((target_elem, "d", d_raw))
                        target_elem.set("d", " ".join(remain))
                        continue
                else:
                    # Could not split path 1-to-1; hide element and filter pixels to active subpaths.
                    segs = [
                        seg
                        for i in active_idx
                        if 0 <= i < len(line_obj.subpaths)
                        for seg in line_obj.subpaths[i].segments
                    ]
                    fallback_filter_lines[lid] = (0.5 * line_obj.stroke_width, segs)
            toggled.append((target_elem, "display", target_elem.attrib.get("display")))
            target_elem.set("display", "none")
        if not toggled:
            continue

        mod_svg_path = tmp / f"tol_mod_{set_idx}.svg"
        mod_png_path = tmp / f"tol_mod_{set_idx}.png"
        ET.ElementTree(base_root).write(mod_svg_path, encoding="unicode")

        for target_elem, attr_name, prev_val in toggled:
            if prev_val is None:
                del target_elem.attrib[attr_name]
            else:
                target_elem.set(attr_name, prev_val)

        proc_mod = _run_subprocess(
            [
                "resvg",
                "--quiet",
                "--zoom",
                f"{ab_zoom:.6g}",
                *font_args,
                str(mod_svg_path),
                str(mod_png_path),
            ]
        )
        if proc_mod.returncode != 0 or not mod_png_path.is_file():
            continue
        try:
            mod_img = _decode_png_rgb_fast(mod_png_path.read_bytes())
        except ValueError:
            continue
        if mod_img.width != base_img.width or mod_img.height != base_img.height:
            continue

        fb_pad = max(1.5 / sx, 1.5 / sy)

        def _near_fallback_active(
            px: int,
            py: int,
            segs: list[tuple[float, tuple[float, float], tuple[float, float]]],
        ) -> bool:
            if not fallback_filter_lines:
                return True
            wx, wy = (px + 0.5) / sx, (py + 0.5) / sy
            return any(
                _point_to_segment_dist((wx, wy), sa, sb) <= half_sw + fb_pad
                for half_sw, sa, sb in segs
            )

        for run, line_entries in run_items:
            # Include active subpaths of all co-rendered lines in this run so a fallback path
            # never suppresses pixels altered by a sibling non-fallback line.
            run_active_segs = (
                [
                    (0.5 * ln.stroke_width, seg_a, seg_b)
                    for ln, _, _, kept in line_entries
                    for sp_k in kept
                    for seg_a, seg_b in sp_k.segments
                ]
                if fallback_filter_lines
                else []
            )
            comp_rgb = run_comp_rgb[run.run_id]
            tid = run_text_id[run.run_id]
            iso_entry = text_only_renders.get(comp_rgb)
            text_only_img = (
                iso_entry[0]
                if (iso_entry is not None and tid in iso_entry[1])
                else None
            )

            if text_only_img is not None:
                x0 = max(0, min(base_img.width - 1, int(math.floor(run.bbox.x0 * sx))))
                y0 = max(0, min(base_img.height - 1, int(math.floor(run.bbox.y0 * sy))))
                x1 = max(x0 + 1, min(base_img.width, int(math.ceil(run.bbox.x1 * sx))))
                y1 = max(y0 + 1, min(base_img.height, int(math.ceil(run.bbox.y1 * sy))))

                overlap_px = 0
                for py in range(y0, y1):
                    for px in range(x0, x1):
                        if _rgb_max_diff(text_only_img.pixel_at(px, py), comp_rgb) < 24:
                            continue
                        p_a = base_img.pixel_at(px, py)
                        p_b = mod_img.pixel_at(px, py)
                        if (
                            _rgb_max_diff(p_a, p_b) >= 12
                            and contrast_ratio(p_a, p_b) >= 1.2
                            and _near_fallback_active(px, py, run_active_segs)
                        ):
                            overlap_px += 1
                            if overlap_px >= 2:
                                break
                    if overlap_px >= 2:
                        break
            else:
                # Fallback to A/B-only connector visibility inside shrunk bbox if isolated text failed.
                shrunk = BBox(
                    run.bbox.x0 + 1.0,
                    run.bbox.y0 + 1.0,
                    run.bbox.x1 - 1.0,
                    run.bbox.y1 - 1.0,
                )
                if shrunk.w <= 0.5 or shrunk.h <= 0.5:
                    for line, _, _, _ in line_entries:
                        results[(run.run_id, line.elem_id)] = False
                    continue
                x0 = max(0, min(base_img.width - 1, int(math.floor(shrunk.x0 * sx))))
                y0 = max(0, min(base_img.height - 1, int(math.floor(shrunk.y0 * sy))))
                x1 = max(x0 + 1, min(base_img.width, int(math.ceil(shrunk.x1 * sx))))
                y1 = max(y0 + 1, min(base_img.height, int(math.ceil(shrunk.y1 * sy))))

                overlap_px = 0
                for py in range(y0, y1):
                    for px in range(x0, x1):
                        p_a = base_img.pixel_at(px, py)
                        p_b = mod_img.pixel_at(px, py)
                        if (
                            _rgb_max_diff(p_a, p_b) >= 12
                            and contrast_ratio(p_a, p_b) >= 1.2
                            and _near_fallback_active(px, py, run_active_segs)
                        ):
                            overlap_px += 1
                            if overlap_px >= 2:
                                break
                    if overlap_px >= 2:
                        break

            if overlap_px < 2:
                for line, _, _, _ in line_entries:
                    results[(run.run_id, line.elem_id)] = False
            elif len(line_entries) == 1:
                results[(run.run_id, line_entries[0][0].elem_id)] = True
            else:
                any_unmasked = any(unmasked for _, unmasked, _, _ in line_entries)
                for line, unmasked, _, _ in line_entries:
                    results[(run.run_id, line.elem_id)] = unmasked if any_unmasked else True

    return results


def _detect_cad_hatch_ids(
    open_stroked: Sequence[PathItem],
) -> set[str]:
    """Identifies CAD section-hatch families (>= 4 parallel, thin, solid, same-color segments)."""
    # Group single-segment thin solid open paths by quantized direction and stroke color.
    groups: dict[tuple[tuple[int, int, int] | None, int], list[tuple[PathItem, float]]] = {}
    for p in open_stroked:
        if p.is_dashed or p.stroke_width >= 1.0 or not p.has_visible_stroke:
            continue
        ops = p.open_subpaths
        if len(ops) != 1 or len(ops[0].segments) != 1:
            continue
        a, b = ops[0].segments[0]
        length = _dist(a, b)
        if length < 8.0:
            continue
        ang = math.atan2(b[1] - a[1], b[0] - a[0]) % math.pi
        ang_bucket = int(round(math.degrees(ang) / 2.0)) % 90
        nx, ny = -(b[1] - a[1]) / length, (b[0] - a[0]) / length
        # Canonicalize normal direction across the bucket so offsets sort cleanly.
        if nx < -1e-6 or (abs(nx) <= 1e-6 and ny < 0.0):
            nx, ny = -nx, -ny
        offset = a[0] * nx + a[1] * ny
        groups.setdefault((p.stroke_rgb, ang_bucket), []).append((p, offset))

    hatch_ids: set[str] = set()
    for items in groups.values():
        if len(items) < 4:
            continue
        # Verify distinct parallel offsets (at least 4 distinct parallel lines).
        offsets = sorted(off for _, off in items)
        distinct = [offsets[0]]
        for off in offsets[1:]:
            if off - distinct[-1] >= 2.0:
                distinct.append(off)
        if len(distinct) >= 4:
            for p, _ in items:
                hatch_ids.add(p.elem_id)
    return hatch_ids


# ---------------------------------------------------------------------------------------------
# Pure-geometry dimension assemblies (PLAN-D10 / PLAN-D11): measured shaft + opposing arrow tips
# or ticks at both ends + witness lines at both ends (+ an aligned label when present).
# ---------------------------------------------------------------------------------------------
DIM_MIN_SHAFT_PX = 12.0
DIM_ENDPOINT_TOL_PX = 1.5
DIM_TERMINATOR_MAX_PX = 24.0
DIM_WITNESS_MAX_COS = 0.2
DIM_ARROW_MIN_ALIGN = 0.94
DIM_TICK_COS_RANGE = (0.42, 0.91)


@dataclass(frozen=True)
class _DimensionAssembly:
    # The shaft is the segment (a, b) of `shaft_id`, never the whole element.
    shaft_id: str
    a: tuple[float, float]
    b: tuple[float, float]
    label_text_id: str | None


def _straight_stroke_segments(
    paths: Sequence[PathItem],
) -> list[tuple[PathItem, tuple[float, float], tuple[float, float]]]:
    """Every visibly stroked, solid (undashed) straight open subpath as a single segment."""
    out: list[tuple[PathItem, tuple[float, float], tuple[float, float]]] = []
    for p in paths:
        if p.is_backdrop or p.is_dashed or not p.has_visible_stroke or p.stroke_opacity < 0.35:
            continue
        for sp in p.open_subpaths:
            pts = _dedup_polyline(sp.points)
            if len(pts) != 2:
                continue
            if _dist(pts[0], pts[1]) < 1.0:
                continue
            out.append((p, pts[0], pts[1]))
    return out


DIM_BARRIER_MIN_STROKE_PX = 1.0
DIM_LABEL_AMBIGUITY_PX = 2.0
DIM_LABEL_AMBIGUITY_FONT_FRAC = 0.25


def _dimension_label_barriers(
    paths: Sequence[PathItem],
    canvas_rgb: tuple[int, int, int] | None,
) -> list[tuple[PathItem, Subpath, tuple[float, float], tuple[float, float]]]:
    """Visible wall/room geometry that can separate a text from a dimension shaft.

    Each segment keeps its own subpath, so a combined `<path>` acts like the separate paths it draws.

    Solid strokes of wall weight (open runs and closed outlines) plus thin opaque filled wall bars.
    Canvas-coloured strokes (wall-break erasers) are openings, never barriers.
    """
    out: list[tuple[PathItem, Subpath, tuple[float, float], tuple[float, float]]] = []
    for p in paths:
        if p.is_backdrop:
            continue
        if (
            p.has_visible_stroke
            and not p.is_dashed
            and p.stroke_opacity >= 0.35
            and p.stroke_width >= DIM_BARRIER_MIN_STROKE_PX
            and not (
                canvas_rgb is not None
                and p.stroke_rgb is not None
                and _rgb_max_diff(p.stroke_rgb, canvas_rgb) <= 25
            )
        ):
            for sp in p.subpaths:
                for a, b in sp.segments:
                    if _dist(a, b) > 1e-6:
                        out.append((p, sp, a, b))
            continue
        if (
            p.has_visible_fill
            and p.fill_opacity >= 0.6
            and not p.is_label_pill
            and not (
                canvas_rgb is not None
                and p.fill_rgb is not None
                and _rgb_max_diff(p.fill_rgb, canvas_rgb) <= 25
            )
        ):
            short, long_ = min(p.bbox.w, p.bbox.h), max(p.bbox.w, p.bbox.h)
            if 0.5 <= short <= 12.0 and long_ >= 4.0 * short and long_ >= 24.0:
                sp = _exterior_closed_subpath(p)
                if sp is not None:
                    for a, b in sp.segments:
                        if _dist(a, b) > 1e-6:
                            out.append((p, sp, a, b))
    return out


def _detect_dimension_assemblies(
    paths: Sequence[PathItem],
    texts: Sequence[TextItem],
    canvas_rgb: tuple[int, int, int] | None = None,
) -> list[_DimensionAssembly]:
    """Detects confident linear dimension assemblies from visible geometry only.

    A text is associated with a shaft only when nothing visible separates them: the connector from
    the text centre to its closest shaft point must not cross wall/room geometry other than the
    dimension's own shaft segment, witnesses and ticks (or an outline tightly wrapping the text).
    Ownership is per segment: other subpaths sharing the shaft's `<path>` stay barriers. When two
    unseparated candidates score within a small margin, the association is ambiguous and no text is
    claimed, so every candidate stays a potential room anchor (fail-closed for egress).
    """
    segs = _straight_stroke_segments(paths)
    if not segs:
        return []
    barriers = _dimension_label_barriers(paths, canvas_rgb)
    small_fills: list[tuple[PathItem, list[tuple[float, float]]]] = []
    for p in paths:
        if p.is_backdrop or not p.has_visible_fill:
            continue
        if max(p.bbox.w, p.bbox.h) > DIM_TERMINATOR_MAX_PX or max(p.bbox.w, p.bbox.h) < 2.0:
            continue
        sp = _exterior_closed_subpath(p)
        if sp is None:
            continue
        verts = _distinct_polygon_vertices(sp)
        if len(verts) >= 3:
            small_fills.append((p, verts))

    # Uniform-grid neighbourhood index so endpoint queries stay near-linear on dense drawings.
    cell_px = 16.0
    seg_grid: dict[tuple[int, int], list[int]] = {}
    fill_grid: dict[tuple[int, int], list[int]] = {}

    def _cells(box: BBox, pad: float) -> list[tuple[int, int]]:
        gx0 = int(math.floor((box.x0 - pad) / cell_px))
        gx1 = int(math.floor((box.x1 + pad) / cell_px))
        gy0 = int(math.floor((box.y0 - pad) / cell_px))
        gy1 = int(math.floor((box.y1 + pad) / cell_px))
        if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) > 4096:
            return []
        return [(gx, gy) for gx in range(gx0, gx1 + 1) for gy in range(gy0, gy1 + 1)]

    for i, (_p, c, d) in enumerate(segs):
        box = BBox(min(c[0], d[0]), min(c[1], d[1]), max(c[0], d[0]), max(c[1], d[1]))
        if abs(c[0] - d[0]) > 1.0 and abs(c[1] - d[1]) > 1.0 and _dist(c, d) > 4.0 * cell_px:
            # Long oblique segment: index cells along its length rather than its whole bbox.
            steps = int(_dist(c, d) / cell_px) + 1
            cells = {
                (
                    int(math.floor((c[0] + (d[0] - c[0]) * k / steps) / cell_px)) + ox_,
                    int(math.floor((c[1] + (d[1] - c[1]) * k / steps) / cell_px)) + oy_,
                )
                for k in range(steps + 1)
                for ox_ in (-1, 0, 1)
                for oy_ in (-1, 0, 1)
            }
        else:
            cells = set(_cells(box, 8.0))
        for key in cells:
            seg_grid.setdefault(key, []).append(i)
    for i, (fp, _verts) in enumerate(small_fills):
        for key in _cells(fp.bbox, 8.0):
            fill_grid.setdefault(key, []).append(i)

    def _near(grid: dict[tuple[int, int], list[int]], pt: tuple[float, float]) -> list[int]:
        return grid.get((int(math.floor(pt[0] / cell_px)), int(math.floor(pt[1] / cell_px))), [])

    assemblies: list[_DimensionAssembly] = []
    for shaft, a, b in segs:
        length = _dist(a, b)
        if length < DIM_MIN_SHAFT_PX:
            continue
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        tol = DIM_ENDPOINT_TOL_PX + 0.5 * shaft.stroke_width
        max_term = min(DIM_TERMINATOR_MAX_PX, 0.45 * length)

        def _arrow_signs(end: tuple[float, float]) -> set[int]:
            signs: set[int] = set()
            for fi in _near(fill_grid, end):
                fp, verts = small_fills[fi]
                if max(fp.bbox.w, fp.bbox.h) > max_term:
                    continue
                if not fp.bbox.contains_point(end[0], end[1], tol=tol):
                    continue
                tip = min(verts, key=lambda v: _dist(v, end))
                if _dist(tip, end) > tol:
                    continue
                cx = sum(v[0] for v in verts) / len(verts)
                cy = sum(v[1] for v in verts) / len(verts)
                ax_, ay_ = tip[0] - cx, tip[1] - cy
                alen = math.hypot(ax_, ay_)
                if alen < 1.0:
                    continue
                along = (ax_ * ux + ay_ * uy) / alen
                if abs(along) < DIM_ARROW_MIN_ALIGN:
                    continue
                # Arrow body must sit on the shaft line.
                perp = abs((cx - end[0]) * uy - (cy - end[1]) * ux)
                if perp > 0.35 * max(fp.bbox.w, fp.bbox.h) + 1.0:
                    continue
                signs.add(1 if along > 0.0 else -1)
            return signs

        # Exactly the segments verified as this dimension's shaft, witnesses and ticks.
        own_segments: set[tuple[str, frozenset[tuple[float, float]]]] = {
            (shaft.elem_id, frozenset((a, b)))
        }

        def _tick_slants(end: tuple[float, float]) -> list[float]:
            slants: list[float] = []
            for si in _near(seg_grid, end):
                p2, c, d = segs[si]
                if p2 is shaft and {c, d} == {a, b}:
                    continue
                tlen = _dist(c, d)
                if not (2.0 <= tlen <= max_term):
                    continue
                mid = (0.5 * (c[0] + d[0]), 0.5 * (c[1] + d[1]))
                if _dist(mid, end) > tol + 1.0:
                    continue
                tx_, ty_ = (d[0] - c[0]) / tlen, (d[1] - c[1]) / tlen
                cosang = abs(tx_ * ux + ty_ * uy)
                if DIM_TICK_COS_RANGE[0] <= cosang <= DIM_TICK_COS_RANGE[1]:
                    own_segments.add((p2.elem_id, frozenset((c, d))))
                    # Signed slant relative to the shaft frame.
                    slants.append((tx_ * ux + ty_ * uy) * (tx_ * -uy + ty_ * ux))
            return slants

        def _has_witness(end: tuple[float, float]) -> bool:
            found = False
            for si in _near(seg_grid, end):
                p2, c, d = segs[si]
                if p2 is shaft and {c, d} == {a, b}:
                    continue
                wlen = _dist(c, d)
                if wlen < 3.0:
                    continue
                wx_, wy_ = (d[0] - c[0]) / wlen, (d[1] - c[1]) / wlen
                if abs(wx_ * ux + wy_ * uy) > DIM_WITNESS_MAX_COS:
                    continue
                if _point_to_segment_dist(end, c, d) <= tol + 0.5 * p2.stroke_width:
                    own_segments.add((p2.elem_id, frozenset((c, d))))
                    found = True
            return found

        sa, sb = _arrow_signs(a), _arrow_signs(b)
        terminated = (-1 in sa and 1 in sb) or (1 in sa and -1 in sb)
        ta, tb = _tick_slants(a), _tick_slants(b)
        if not terminated:
            terminated = any(x * y > 0.0 for x in ta for y in tb)
        if not terminated:
            continue
        if not (_has_witness(a) and _has_witness(b)):
            continue

        def _separated(t: TextItem) -> bool:
            """True when visible wall/room geometry lies between the text and the shaft."""
            p0 = (t.bbox.cx, t.bbox.cy)
            s_cl = max(0.0, min(length, (p0[0] - a[0]) * ux + (p0[1] - a[1]) * uy))
            q0 = (a[0] + ux * s_cl, a[1] + uy * s_cl)
            lo_x, hi_x = min(p0[0], q0[0]) - 1.0, max(p0[0], q0[0]) + 1.0
            lo_y, hi_y = min(p0[1], q0[1]) - 1.0, max(p0[1], q0[1]) + 1.0
            t_area = max(1.0, t.bbox.w * t.bbox.h)
            for p2, sp2, c, d in barriers:
                if max(c[0], d[0]) < lo_x or min(c[0], d[0]) > hi_x:
                    continue
                if max(c[1], d[1]) < lo_y or min(c[1], d[1]) > hi_y:
                    continue
                if (p2.elem_id, frozenset((c, d))) in own_segments:
                    continue
                # An outline tightly wrapping the text (label pill / tag) is part of the label.
                if (
                    sp2.is_effectively_closed
                    and sp2.bbox.contains_point(p0[0], p0[1], tol=0.0)
                    and sp2.bbox.w * sp2.bbox.h <= 6.0 * t_area + 64.0
                ):
                    continue
                if _segments_intersect(p0, q0, c, d):
                    return True
            return False

        # Aligned label: the text nearest the shaft midpoint, projecting inside the span, close
        # to (or on) the shaft, with no visible wall between. At most one per assembly.
        cands: list[tuple[float, float, str]] = []
        mid_s = 0.5 * length
        for t in texts:
            if not t.text.strip():
                continue
            cx, cy = t.bbox.cx, t.bbox.cy
            s_along = (cx - a[0]) * ux + (cy - a[1]) * uy
            if not (0.0 <= s_along <= length):
                continue
            font = max(1.0, t.effective_font_px)
            off = abs(s_along - mid_s)
            if off > max(0.2 * length, 2.0 * font):
                continue
            gap = _segment_to_bbox_dist(a, b, t.bbox)
            if gap > 0.9 * font + 2.0:
                continue
            if _separated(t):
                continue
            cands.append((off + gap, font, t.elem_id))
        cands.sort(key=lambda c: (c[0], c[2]))
        label_id: str | None = None
        if cands:
            best_score, best_font, best_id = cands[0]
            margin = max(DIM_LABEL_AMBIGUITY_PX, DIM_LABEL_AMBIGUITY_FONT_FRAC * best_font)
            if len(cands) == 1 or cands[1][0] - best_score > margin:
                label_id = best_id
        assemblies.append(
            _DimensionAssembly(shaft_id=shaft.elem_id, a=a, b=b, label_text_id=label_id)
        )
    return assemblies


def _check_text_on_line(
    texts: Sequence[TextItem],
    open_stroked: Sequence[PathItem],
    closed_stroked: Sequence[PathItem],
    opaque_backdrops: Sequence[PathItem],
    all_containers: Sequence[PathItem],
    canvas_bg_rgb: tuple[int, int, int],
    pack: str,
    simp_root: ET.Element | None = None,
    vp_w: float = 0.0,
    vp_h: float = 0.0,
    font_args: list[str] | None = None,
    tmp: Path | None = None,
    check_pixels: bool = True,
    dimension_shafts: Sequence[_DimensionAssembly] = (),
) -> list[dict]:
    errors: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    cad_hatch_ids = _detect_cad_hatch_ids(open_stroked) if pack == "cad2d" else set()
    shaft_segments = {(d.shaft_id, frozenset((d.a, d.b))) for d in dimension_shafts}

    # Pre-filter candidate stroked lines by visible contrast (>= 1.5:1).
    # Exempt ONLY dashed curved door-swing arcs on `plan` and multi-line parallel hatch on `cad2d`.
    candidate_open: list[PathItem] = []
    for p in open_stroked:
        if pack == "plan" and p.is_dashed and p.has_curves:
            continue
        if p.elem_id in cad_hatch_ids:
            continue
        if not _is_stroke_visible_against_bg(p, canvas_bg_rgb):
            continue
        candidate_open.append(p)

    candidate_closed: list[PathItem] = []
    for p in closed_stroked:
        if pack == "plan" and p.is_dashed and p.has_curves:
            continue
        if not _is_stroke_visible_against_bg(p, canvas_bg_rgb):
            continue
        candidate_closed.append(p)

    # First pass: analytic geometric intersection + effective mask/pill/dash check.
    # Collect any geometric intersection that either appears unmasked OR uses a mask/pill/dash
    # so pixel A/B verification (when check_pixels=True) can confirm exact rendered visibility.
    analytic_hits: list[
        tuple[TextRun, TextItem, PathItem, bool, frozenset[int] | None, list[Subpath]]
    ] = []

    for t in texts:
        enclosing_closed_bboxes: list[BBox] = []
        enclosing_closed_subpaths: set[tuple[str, int]] = set()
        for c in all_containers:
            c_subpaths = getattr(c, "subpaths", None)
            if isinstance(c_subpaths, (list, tuple)):
                for c_idx, csp in enumerate(c_subpaths):
                    if not csp.is_effectively_closed:
                        continue
                    if (
                        csp.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)
                        and csp.bbox.intersection(t.bbox)[2]
                        >= 0.80 * max(1e-6, t.bbox.area)
                    ):
                        enclosing_closed_bboxes.append(csp.bbox)
                        enclosing_closed_subpaths.add((c.elem_id, c_idx))
            elif (
                c.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)
                and c.bbox.intersection(t.bbox)[2] >= 0.80 * max(1e-6, t.bbox.area)
            ):
                enclosing_closed_bboxes.append(c.bbox)

        for run in t.runs:
            if not run.text.strip():
                continue
            if run.bbox.w <= 3.0 or run.bbox.h <= 3.0:
                continue
            shrunk = BBox(
                run.bbox.x0 + 1.0,
                run.bbox.y0 + 1.0,
                run.bbox.x1 - 1.0,
                run.bbox.y1 - 1.0,
            )
            if shrunk.w <= 0.5 or shrunk.h <= 0.5:
                continue

            def _scan_line(
                line: PathItem,
                subpaths: Sequence[Subpath],
                cand_box: BBox,
                active_idx: frozenset[int] | None = None,
            ) -> None:
                geom_hit = False
                analytic_unmasked = False
                for sp in subpaths:
                    segs = (
                        _dash_painted_segments(sp, line.dash_array, line.dash_offset)
                        if line.is_dashed
                        else sp.segments
                    )
                    for seg_a, seg_b in segs:
                        if _clip_segment_to_bbox(seg_a, seg_b, cand_box) is None:
                            continue
                        geom_hit = True
                        clipped = _clip_segment_to_bbox(seg_a, seg_b, shrunk)
                        if clipped is None:
                            continue
                        q0, q1 = clipped
                        samples = [
                            (
                                q0[0] + frac * (q1[0] - q0[0]),
                                q0[1] + frac * (q1[1] - q0[1]),
                            )
                            for frac in (0.0, 0.25, 0.5, 0.75, 1.0)
                        ]

                        # Check 1: Effective SVG <mask> evaluation at every sample point.
                        if line.active_masks and all(_is_masked_out(line, pt) for pt in samples):
                            continue

                        # Check 2: Painter's-order opaque pill/backdrop covering every sample point
                        #          with true point-in-path parity/winding (handles fill holes!).
                        masked_by_pill = any(
                            line.order < bg.order < t.order
                            and bg.bbox.contains_point(q0[0], q0[1], tol=0.75)
                            and bg.bbox.contains_point(q1[0], q1[1], tol=0.75)
                            and all(
                                _point_in_subpaths(pt[0], pt[1], bg.subpaths, bg.fill_rule)
                                for pt in samples
                            )
                            for bg in opaque_backdrops
                        )
                        if masked_by_pill:
                            continue

                        analytic_unmasked = True
                        break
                    if analytic_unmasked:
                        break

                if geom_hit:
                    analytic_hits.append(
                        (run, t, line, analytic_unmasked, active_idx, list(subpaths))
                    )

            for line in candidate_open:
                half_sw = min(0.5 * line.stroke_width, 20.0) if check_pixels else 0.0
                cand_box = run.bbox.expanded(half_sw) if check_pixels else shrunk
                if not line.bbox.overlaps(cand_box):
                    continue
                # Decorative internal dividers are exempt per subpath, EXCEPT geometric dimension
                # shafts (PLAN-D10): a shaft with opposing terminators and witnesses is annotation
                # ink. Only the shaft subpath loses the exemption, never its sibling subpaths.
                raw_subpaths = getattr(line, "subpaths", None)
                if isinstance(raw_subpaths, (list, tuple)):
                    all_subpaths: Sequence[Subpath] = raw_subpaths
                    open_indexed = [
                        (i, sp)
                        for i, sp in enumerate(all_subpaths)
                        if not sp.is_effectively_closed
                    ]
                else:
                    all_subpaths = line.open_subpaths
                    open_indexed = list(enumerate(all_subpaths))
                raw_div = getattr(line, "internal_divider_subpaths", None)
                div_indices: set[int] | frozenset[int] = (
                    raw_div if isinstance(raw_div, (set, frozenset)) else set()
                )
                active_open = [
                    (sp_idx, sp)
                    for sp_idx, sp in open_indexed
                    if not (
                        (
                            sp_idx in div_indices
                            or (line.is_internal_divider and len(open_indexed) == 1)
                        )
                        and any(
                            cb.contains_point(sp.bbox.cx, sp.bbox.cy, tol=2.0)
                            and cb.contains_point(sp.points[0][0], sp.points[0][1], tol=2.0)
                            and cb.contains_point(sp.points[-1][0], sp.points[-1][1], tol=2.0)
                            for cb in enclosing_closed_bboxes
                        )
                        and (line.elem_id, frozenset(_dedup_polyline(sp.points)))
                        not in shaft_segments
                    )
                ]
                if not active_open:
                    continue
                active_idx_set = frozenset(i for i, _ in active_open)
                active_idx = (
                    active_idx_set if len(active_idx_set) < len(all_subpaths) else None
                )
                _scan_line(line, [sp for _, sp in active_open], cand_box, active_idx)

            for shape in candidate_closed:
                half_sw = min(0.5 * shape.stroke_width, 20.0) if check_pixels else 0.0
                cand_box = run.bbox.expanded(half_sw) if check_pixels else shrunk
                if not shape.bbox.overlaps(cand_box):
                    continue
                closed_indexed = [
                    (i, sp)
                    for i, sp in enumerate(shape.subpaths)
                    if sp.is_effectively_closed
                    and (shape.elem_id, i) not in enclosing_closed_subpaths
                ]
                if not closed_indexed:
                    continue
                closed_idx_set = frozenset(i for i, _ in closed_indexed)
                closed_active_idx = (
                    closed_idx_set if len(closed_idx_set) < len(shape.subpaths) else None
                )
                _scan_line(
                    shape,
                    [sp for _, sp in closed_indexed],
                    cand_box,
                    closed_active_idx,
                )

    # Second pass: when check_pixels=True, verify every geometric intersection via resvg A/B
    # so complex masks, alpha masks, hollow pills, translucent halos, and dash gaps are 100% exact.
    pixel_verdicts: dict[tuple[str, str], bool] = {}
    if check_pixels and analytic_hits and simp_root is not None and tmp is not None:
        pixel_verdicts = _verify_line_visibility_resvg(
            simp_root,
            vp_w,
            vp_h,
            font_args or [],
            tmp,
            analytic_hits,
        )

    for run, t, line, analytic_unmasked, _active_idx, _kept_sps in analytic_hits:
        key = (run.run_id, line.elem_id)
        is_hit = pixel_verdicts[key] if key in pixel_verdicts else analytic_unmasked
        if not is_hit:
            continue
        pair_key = (t.elem_id, line.elem_id)
        if pair_key not in seen_pairs:
            seen_pairs.add(pair_key)
            errors.append(
                {
                    "code": "TEXT_ON_LINE",
                    "severity": "error",
                    "element_id": t.elem_id,
                    "line_id": line.elem_id,
                    "text": run.text.strip(),
                    "bbox": run.bbox.as_list(),
                    "message": (
                        f"Text `{run.text.strip()}` intersects unmasked stroked line "
                        f"`{line.elem_id}`."
                    ),
                }
            )

    return errors


def _extract_connector_subpaths(open_stroked: Sequence[PathItem]) -> list[_ConnectorSubpath]:
    """Normalizes open stroked connectors per subpath (splitting multi-`M` `<path>`s)."""
    out: list[_ConnectorSubpath] = []
    for p in open_stroked:
        if p.is_internal_divider or p.stroke_opacity < 0.5:
            continue
        for sp_idx, sp in enumerate(p.open_subpaths):
            if sp.length < UNCONNECTED_MIN_LEN_PX:
                continue
            pts = _dedup_polyline(sp.points)
            if len(pts) < 2:
                continue
            out.append(
                _ConnectorSubpath(
                    elem_id=p.elem_id,
                    path_item=p,
                    subpath_index=sp_idx,
                    subpath=sp,
                    points=pts,
                    bbox=sp.bbox,
                )
            )
    return out


def _simplify_polygon_vertices(
    verts: Sequence[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Iteratively removes straight 180-degree collinear vertices while preserving corners/notches."""
    pts = list(verts)
    changed = True
    while changed and len(pts) >= 4:
        changed = False
        n = len(pts)
        for i in range(n):
            prev_v = pts[(i - 1) % n]
            curr_v = pts[i]
            next_v = pts[(i + 1) % n]
            e_in_x = curr_v[0] - prev_v[0]
            e_in_y = curr_v[1] - prev_v[1]
            e_out_x = next_v[0] - curr_v[0]
            e_out_y = next_v[1] - curr_v[1]
            l_in = math.hypot(e_in_x, e_in_y)
            l_out = math.hypot(e_out_x, e_out_y)
            if l_in <= 1e-6 or l_out <= 1e-6:
                pts.pop(i)
                changed = True
                break
            cross = e_in_x * e_out_y - e_in_y * e_out_x
            dot = e_in_x * e_out_x + e_in_y * e_out_y
            if abs(cross) <= 1e-4 * l_in * l_out and dot > 0.0:
                pts.pop(i)
                changed = True
                break
    return pts


def _dart_reflex_index(verts: Sequence[tuple[float, float]]) -> int | None:
    """Returns the unique reflex-notch vertex index of a 4-vertex concave dart, or `None`."""
    if len(verts) != 4:
        return None
    poly_area = 0.5 * sum(
        verts[i][0] * verts[(i + 1) % 4][1] - verts[(i + 1) % 4][0] * verts[i][1]
        for i in range(4)
    )
    if abs(poly_area) <= 1e-6:
        return None
    reflex: list[int] = []
    for i in range(4):
        prev_v = verts[(i - 1) % 4]
        curr_v = verts[i]
        next_v = verts[(i + 1) % 4]
        cross_i = (curr_v[0] - prev_v[0]) * (next_v[1] - curr_v[1]) - (
            curr_v[1] - prev_v[1]
        ) * (next_v[0] - curr_v[0])
        if cross_i * poly_area < -1e-6:
            reflex.append(i)
    if len(reflex) != 1:
        return None
    r_idx = reflex[0]
    tip_idx = (r_idx + 2) % 4
    tip = verts[tip_idx]
    b1 = verts[(tip_idx + 1) % 4]
    b2 = verts[(tip_idx - 1) % 4]
    r_pt = verts[r_idx]
    mx = 0.5 * (b1[0] + b2[0])
    my = 0.5 * (b1[1] + b2[1])
    if (tip[0] - r_pt[0]) * (tip[0] - mx) + (tip[1] - r_pt[1]) * (tip[1] - my) <= 0.0:
        return None
    return r_idx


def _normalize_arrowhead_vertices(sp: Subpath) -> list[tuple[float, float]]:
    """Normalizes arrowhead polygon vertices without dropping corners near exact edge subdivisions."""
    return _simplify_polygon_vertices(_distinct_polygon_vertices(sp, eps=1e-6))


def _point_to_polygon_edge_dist(
    pt: tuple[float, float], pts: Sequence[tuple[float, float]]
) -> float:
    if not pts:
        return float("inf")
    n = len(pts)
    return min(
        _point_to_segment_dist(pt, pts[i], pts[(i + 1) % n]) for i in range(n)
    )


def _exterior_closed_subpath(p: PathItem) -> Subpath | None:
    """Returns the exterior filled/closed contour when any other contours lie inside/on it."""
    area_sps = [
        sp
        for sp in p.subpaths
        if (sp.is_effectively_closed or (p.has_visible_fill and len(sp.points) >= 3))
        and abs(sp.signed_area) > 1e-6
    ]
    if not area_sps:
        return None
    if len(area_sps) == 1:
        return area_sps[0]
    outer = max(area_sps, key=lambda sp: abs(sp.signed_area))
    outer_pts = _distinct_polygon_vertices(outer, eps=1e-6)
    if len(outer_pts) < 3:
        return None
    for sp in area_sps:
        if sp is outer:
            continue
        for pt in sp.points:
            if (
                not _point_in_polygon(pt[0], pt[1], outer_pts)
                and _point_to_polygon_edge_dist(pt, outer_pts) > 1e-3
            ):
                return None
    return outer


def _convex_hull_2d(pts: Sequence[tuple[float, float]]) -> list[tuple[float, float]]:
    uniq = sorted({(round(x, 6), round(y, 6)) for x, y in pts})
    if len(uniq) <= 2:
        return uniq

    def _cross(
        o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]
    ) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in uniq:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0.0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(uniq):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0.0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _min_oriented_bbox_area(pts: Sequence[tuple[float, float]]) -> float:
    hull = _convex_hull_2d(pts)
    n = len(hull)
    if n < 3:
        return 0.0
    best = float("inf")
    for i in range(n):
        a = hull[i]
        b = hull[(i + 1) % n]
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        elen = math.hypot(dx, dy)
        if elen <= 1e-9:
            continue
        ux = dx / elen
        uy = dy / elen
        nx = -uy
        ny = ux
        us = [p[0] * ux + p[1] * uy for p in hull]
        ns = [p[0] * nx + p[1] * ny for p in hull]
        area = (max(us) - min(us)) * (max(ns) - min(ns))
        if area < best:
            best = area
    return 0.0 if best == float("inf") else best


def _is_convex_parallelogram(verts: Sequence[tuple[float, float]]) -> bool:
    if len(verts) != 4:
        return False
    poly_area = 0.5 * sum(
        verts[i][0] * verts[(i + 1) % 4][1] - verts[(i + 1) % 4][0] * verts[i][1]
        for i in range(4)
    )
    if abs(poly_area) <= 1e-6:
        return False
    edges: list[tuple[float, float, float]] = []
    for i in range(4):
        prev_v = verts[(i - 1) % 4]
        curr_v = verts[i]
        next_v = verts[(i + 1) % 4]
        cross_i = (curr_v[0] - prev_v[0]) * (next_v[1] - curr_v[1]) - (
            curr_v[1] - prev_v[1]
        ) * (next_v[0] - curr_v[0])
        if cross_i * poly_area <= 1e-6:
            return False
        ex = next_v[0] - curr_v[0]
        ey = next_v[1] - curr_v[1]
        elen = math.hypot(ex, ey)
        if elen <= 1e-6:
            return False
        edges.append((ex, ey, elen))
    for i, j in ((0, 2), (1, 3)):
        ex1, ey1, l1 = edges[i]
        ex2, ey2, l2 = edges[j]
        denom = l1 * l2
        if abs(ex1 * ey2 - ey1 * ex2) / denom > 0.09:
            return False
        if (ex1 * ex2 + ey1 * ey2) / denom > -0.95:
            return False
    return True


def _is_corridor_nonbox_marker(
    p: PathItem,
    texts: Sequence[TextItem],
) -> bool:
    """True for small unlabeled non-parallelogram corridor shapes (< 65% min-OBB fill area)."""
    if p.is_backdrop or p.is_label_pill:
        return False
    if max(p.bbox.w, p.bbox.h) > 28.0 or not (4.0 <= p.bbox.area <= 400.0):
        return False
    if any(p.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0) for t in texts):
        return False
    outer = _exterior_closed_subpath(p)
    if outer is None:
        return False
    hull = _convex_hull_2d(outer.points)
    if len(hull) >= 3:
        hull_area = abs(
            0.5
            * sum(
                hull[i][0] * hull[(i + 1) % len(hull)][1]
                - hull[(i + 1) % len(hull)][0] * hull[i][1]
                for i in range(len(hull))
            )
        )
        if hull_area > 1e-6 and abs(outer.signed_area) < 0.995 * hull_area:
            return True
    norm_verts = _normalize_arrowhead_vertices(outer)
    if _is_convex_parallelogram(norm_verts):
        return False
    obb_area = _min_oriented_bbox_area(outer.points)
    if obb_area <= 1e-6:
        return False
    return abs(outer.signed_area) < 0.65 * obb_area


def _is_arrowhead_polygon(
    p: PathItem,
    texts: Sequence[TextItem],
) -> bool:
    """True if `p` is an unlabeled small triangle or concave-dart arrowhead polygon."""
    if p.is_backdrop or p.is_label_pill:
        return False
    if max(p.bbox.w, p.bbox.h) > 28.0 or not (4.0 <= p.bbox.area <= 400.0):
        return False
    outer = _exterior_closed_subpath(p)
    if outer is None or outer.has_curves:
        return False
    verts = _normalize_arrowhead_vertices(outer)
    if len(verts) == 3:
        is_arrow_poly = True
    elif len(verts) == 4 and _dart_reflex_index(verts) is not None:
        is_arrow_poly = True
    else:
        is_arrow_poly = False
    if not is_arrow_poly:
        return False
    return not any(p.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0) for t in texts)


def _identify_arrowhead_candidates(
    verts: Sequence[tuple[float, float]],
) -> list[tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float] | None]]:
    """Returns intrinsic `(tip, wing1, wing2, reflex_notch)` candidates independent of shaft tangent."""
    if len(verts) == 4:
        r_idx = _dart_reflex_index(verts)
        if r_idx is None:
            return []
        tip_idx = (r_idx + 2) % 4
        tip = verts[tip_idx]
        b1 = verts[(tip_idx + 1) % 4]
        b2 = verts[(tip_idx - 1) % 4]
        r_pt = verts[r_idx]
        l1 = _dist(tip, b1)
        l2 = _dist(tip, b2)
        leg_asym = abs(l1 - l2) / max(l1, l2, 1e-6)
        if leg_asym > 0.25:
            return []
        return [(tip, b1, b2, r_pt)]

    if len(verts) == 3:
        scored: list[
            tuple[float, float, tuple[float, float], tuple[float, float], tuple[float, float]]
        ] = []
        for i in range(3):
            apex = verts[i]
            b1 = verts[(i + 1) % 3]
            b2 = verts[(i + 2) % 3]
            mx = 0.5 * (b1[0] + b2[0])
            my = 0.5 * (b1[1] + b2[1])
            l1 = _dist(apex, b1)
            l2 = _dist(apex, b2)
            l_base = _dist(b1, b2)
            ax = apex[0] - mx
            ay = apex[1] - my
            l_axis = math.hypot(ax, ay)
            if l_base <= 1.0 or l_axis <= 1.0:
                continue
            leg_asym = abs(l1 - l2) / max(l1, l2, 1e-6)
            base_perp = abs(
                ((b2[0] - b1[0]) * ax + (b2[1] - b1[1]) * ay) / (l_base * l_axis)
            )
            scored.append((leg_asym, base_perp, apex, b1, b2))
        if not scored:
            return []
        scored.sort(key=lambda item: (item[0], item[1]))
        if scored[0][0] > 0.15 or scored[0][1] > 0.20:
            return []
        if len(scored) >= 2 and (scored[1][0] - scored[0][0]) >= 0.03:
            return [(scored[0][2], scored[0][3], scored[0][4], None)]
        return [
            (apex, b1, b2, None)
            for leg_asym, base_perp, apex, b1, b2 in scored
            if leg_asym <= 0.15 and base_perp <= 0.20
        ]

    return []


def _forward_arrowhead_tip(
    m: PathItem,
    ep: tuple[float, float],
    ux: float,
    uy: float,
) -> tuple[float, float] | None:
    """Returns the geometric apex of an arrowhead polygon aligned forward along `(ux, uy)`, or `None`."""
    outer = _exterior_closed_subpath(m)
    if outer is None:
        return None
    verts = _normalize_arrowhead_vertices(outer)
    candidates = _identify_arrowhead_candidates(verts)
    if not candidates:
        return None
    nx, ny = -uy, ux
    in_marker = m.has_closed_area and _point_in_subpaths(
        ep[0], ep[1], m.subpaths, m.fill_rule
    )
    for tip, b1, b2, r_pt in candidates:
        mx = 0.5 * (b1[0] + b2[0])
        my = 0.5 * (b1[1] + b2[1])
        ax = tip[0] - mx
        ay = tip[1] - my
        alen = math.hypot(ax, ay)
        bx = b2[0] - b1[0]
        by = b2[1] - b1[1]
        blen = math.hypot(bx, by)
        if alen <= 1.0 or blen <= 1.0:
            continue
        if (ax * ux + ay * uy) / alen < 0.85:
            continue
        if (tip[0] - ep[0]) * ux + (tip[1] - ep[1]) * uy <= 1.0:
            continue
        if abs((bx * ux + by * uy) / blen) > 0.45:
            continue
        dn_b1 = (b1[0] - ep[0]) * nx + (b1[1] - ep[1]) * ny
        dn_b2 = (b2[0] - ep[0]) * nx + (b2[1] - ep[1]) * ny
        if min(dn_b1, dn_b2) >= -0.5 or max(dn_b1, dn_b2) <= 0.5:
            continue
        center_tol = max(2.0, 0.25 * blen)
        if abs((mx - ep[0]) * nx + (my - ep[1]) * ny) > center_tol:
            continue
        if abs((tip[0] - ep[0]) * nx + (tip[1] - ep[1]) * ny) > max(2.0, 0.45 * blen):
            continue
        t_m = (mx - ep[0]) * ux + (my - ep[1]) * uy
        if t_m > 3.0 + 1e-6:
            continue
        back_dist = _point_to_segment_dist(ep, b1, b2)
        if r_pt is not None:
            back_dist = min(
                back_dist,
                _point_to_segment_dist(ep, b1, r_pt),
                _point_to_segment_dist(ep, r_pt, b2),
            )
        if in_marker or back_dist <= 3.0 + 1e-6:
            return tip
    return None


def _check_unconnected(
    open_stroked: Sequence[PathItem],
    filled_shapes: Sequence[PathItem],
    closed_stroked_boxes: Sequence[PathItem],
    peer_boxes: Sequence[PathItem],
    texts: Sequence[TextItem],
    all_paths: Sequence[PathItem] = (),
) -> list[dict]:
    """Checks for floating connector endpoints (> 12 px from any target shape/attached label/junction)."""
    errors: list[dict] = []
    connectors = _extract_connector_subpaths(open_stroked)
    if not connectors:
        return errors

    raw_targets = list(peer_boxes) + list(closed_stroked_boxes)
    # Demote corridor arrowheads (<= 28px, <= 400px^2, within 16px of any connector
    # endpoint) from target_shapes so detached triangles cannot masquerade as nodes.
    target_shapes: list[PathItem] = []
    demoted_markers: list[PathItem] = []
    for s in raw_targets:
        if (_is_corridor_nonbox_marker(s, texts) or _is_arrowhead_polygon(s, texts)) and any(
            _point_to_bbox_dist(ep, s.bbox) <= 16.0
            for cs in connectors
            for ep in (cs.points[0], cs.points[-1])
        ):
            demoted_markers.append(s)
        else:
            target_shapes.append(s)

    target_ids = {s.elem_id for s in target_shapes}
    label_pills = [p for p in filled_shapes if p.is_label_pill]

    # Candidate small terminal arrowhead polygons (dot arrowheads, SVG <marker> shapes, etc.).
    candidate_markers: list[PathItem] = []
    seen_marker_ids: set[str] = set()
    small_closed_stroked = [
        p
        for p in all_paths
        if (not p.is_backdrop)
        and (not p.has_visible_fill)
        and p.has_visible_stroke
        and p.stroke_opacity >= 0.5
        and p.has_closed_area
    ]
    for m in (*filled_shapes, *closed_stroked_boxes, *small_closed_stroked, *demoted_markers):
        if m.elem_id in seen_marker_ids or m.elem_id in target_ids:
            continue
        if not _is_arrowhead_polygon(m, texts):
            continue
        seen_marker_ids.add(m.elem_id)
        candidate_markers.append(m)

    # Outside labels attached (<= 8px, aligned, not edge labels) to a non-backdrop shape (e.g. d2 person).
    attached_label_boxes: list[BBox] = []
    for t in texts:
        if any(pill.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=2.0) for pill in label_pills):
            continue
        # Exclude edge labels centered on a connector's interior.
        on_conn_mid = False
        for cs in connectors:
            if not cs.bbox.overlaps(t.bbox, tol=6.0):
                continue
            d_mid = min(
                (_point_to_segment_dist((t.bbox.cx, t.bbox.cy), sa, sb) for sa, sb in cs.subpath.segments),
                default=float("inf"),
            )
            d_end = min(_dist((t.bbox.cx, t.bbox.cy), cs.points[0]), _dist((t.bbox.cx, t.bbox.cy), cs.points[-1]))
            if d_mid <= 6.0 and d_end > 12.0:
                on_conn_mid = True
                break
        if on_conn_mid:
            continue
        for tgt in target_shapes:
            if _bbox_dist(t.bbox, tgt.bbox) <= 8.0:
                # Must be horizontally or vertically aligned with the target shape.
                x_aligned = not (t.bbox.x1 + 8.0 < tgt.bbox.x0 or tgt.bbox.x1 + 8.0 < t.bbox.x0)
                y_aligned = not (t.bbox.y1 + 8.0 < tgt.bbox.y0 or tgt.bbox.y1 + 8.0 < t.bbox.y0)
                if x_aligned or y_aligned:
                    attached_label_boxes.append(t.bbox)
                    break

    reported_elems: set[str] = set()

    for idx, cs in enumerate(connectors):
        endpoint_pairs = (
            (cs.points[0], cs.points[1]),
            (cs.points[-1], cs.points[-2]),
        )
        worst_dist = 0.0
        unconnected_end: tuple[float, float] | None = None

        for ep, prev_pt in endpoint_pairs:
            best = float("inf")
            for tgt in target_shapes:
                if _point_to_bbox_dist(ep, tgt.bbox) >= best:
                    continue
                d = _point_to_path_boundary_dist(ep, tgt)
                if d < best:
                    best = d
                if best <= 1.0:
                    break

            if best > UNCONNECTED_SNAP_PX and candidate_markers:
                # Terminal arrowhead attachment (Integrity P1-2):
                # 1) Shaft contact <= 3.0px (or ep inside marker),
                # 2) Unique forward apex strictly ahead of all other vertices along outward tangent,
                # 3) Terminal proximity measured strictly from that forward `tip` (<= 12.0px).
                dx = ep[0] - prev_pt[0]
                dy = ep[1] - prev_pt[1]
                seg_len = math.hypot(dx, dy)
                if seg_len > 1e-9:
                    ux = dx / seg_len
                    uy = dy / seg_len
                    for m in candidate_markers:
                        if _point_to_bbox_dist(ep, m.bbox) > 3.0 + 1e-6:
                            continue
                        in_marker = m.has_closed_area and _point_in_subpaths(
                            ep[0], ep[1], m.subpaths, m.fill_rule
                        )
                        if (
                            not in_marker
                            and _point_to_path_boundary_dist(ep, m) > 3.0 + 1e-6
                        ):
                            continue
                        tip = _forward_arrowhead_tip(m, ep, ux, uy)
                        if tip is None:
                            continue
                        marker_best = float("inf")
                        for tgt in target_shapes:
                            if tgt is m or tgt.elem_id == m.elem_id:
                                continue
                            if _point_to_bbox_dist(tip, tgt.bbox) >= marker_best:
                                continue
                            d_mt = _point_to_path_boundary_dist(tip, tgt)
                            if d_mt < marker_best:
                                marker_best = d_mt
                                if marker_best <= UNCONNECTED_SNAP_PX + 1e-6:
                                    break
                        if marker_best <= UNCONNECTED_SNAP_PX + 1e-6:
                            best = min(best, marker_best)
                            break

            if best > UNCONNECTED_SNAP_PX:
                for lbox in attached_label_boxes:
                    d = _point_to_bbox_dist(ep, lbox)
                    if d < best:
                        best = d
                    if best <= UNCONNECTED_SNAP_PX:
                        break

            if best > UNCONNECTED_SNAP_PX:
                # Check junction with ANY other connector subpath (including sibling subpaths in same <path>).
                for o_idx, other in enumerate(connectors):
                    if o_idx == idx:
                        continue
                    if _point_to_bbox_dist(ep, other.bbox) >= best:
                        continue
                    for sa, sb in other.subpath.segments:
                        d = _point_to_segment_dist(ep, sa, sb)
                        if d < best:
                            best = d
                        if best <= UNCONNECTED_SNAP_PX:
                            break
                    if best <= UNCONNECTED_SNAP_PX:
                        break

            if best > UNCONNECTED_SNAP_PX + 1e-6 and best > worst_dist:
                worst_dist = best
                unconnected_end = ep

        if unconnected_end is not None and cs.elem_id not in reported_elems:
            reported_elems.add(cs.elem_id)
            errors.append(
                {
                    "code": "UNCONNECTED",
                    "severity": "error",
                    "element_id": cs.elem_id,
                    "endpoint": [round(unconnected_end[0], 2), round(unconnected_end[1], 2)],
                    "measured": round(worst_dist, 2) if math.isfinite(worst_dist) else None,
                    "limit": UNCONNECTED_SNAP_PX,
                    "message": (
                        f"Connector `{cs.elem_id}` has a floating endpoint at "
                        f"({unconnected_end[0]:.1f}, {unconnected_end[1]:.1f}) "
                        f"(nearest shape {worst_dist:.1f}px > {UNCONNECTED_SNAP_PX:.1f}px)."
                    ),
                }
            )

    return errors


def _count_arch_crossings(open_stroked: Sequence[PathItem]) -> int:
    connectors = _extract_connector_subpaths(open_stroked)
    total_crossings = 0
    for i, c1 in enumerate(connectors):
        for c2 in connectors[i + 1 :]:
            if not c1.bbox.overlaps(c2.bbox, tol=1.0):
                continue
            total_crossings += len(_polyline_crossings(c1.points, c2.points))
    return total_crossings


@dataclass(frozen=True)
class _MergedNode:
    elem_id: str
    order: int
    bbox: BBox
    is_dashed: bool
    is_closed_stroked_only: bool


def _is_drop_shadow_of(
    shadow: PathItem,
    partner: PathItem,
    texts: Sequence[TextItem],
) -> bool:
    """Rule 3 (R1-P1-1): Unstroked earlier offset shadow beneath a matching-size card."""
    if shadow.has_visible_stroke or not shadow.has_visible_fill:
        return False
    if shadow.order >= partner.order:
        return False
    if (
        abs(shadow.bbox.w - partner.bbox.w) > 1.5
        or abs(shadow.bbox.h - partner.bbox.h) > 1.5
    ):
        return False
    offset = max(
        abs(shadow.bbox.x0 - partner.bbox.x0),
        abs(shadow.bbox.y0 - partner.bbox.y0),
    )
    if not (0.0 < offset <= 10.0):
        return False
    # Shadow must not carry a label of its own (between shadow and partner, or exclusive to shadow).
    for t in texts:
        tcx, tcy = t.bbox.cx, t.bbox.cy
        if shadow.bbox.contains_point(tcx, tcy, tol=1.0):
            if shadow.order < t.order < partner.order:
                return False
            if not partner.bbox.contains_point(tcx, tcy, tol=1.0):
                return False
    # Fill must be translucent OR darker/greyer than partner.
    if shadow.fill_opacity < 0.99:
        return True
    if shadow.fill_rgb is None:
        return False
    sat_s = max(shadow.fill_rgb) - min(shadow.fill_rgb)
    if partner.has_visible_fill and partner.fill_rgb is not None:
        lum_s = relative_luminance(shadow.fill_rgb)
        lum_p = relative_luminance(partner.fill_rgb)
        sat_p = max(partner.fill_rgb) - min(partner.fill_rgb)
        return (lum_s < lum_p - 0.02) or (sat_s <= 25 and sat_s < sat_p)
    return partner.has_visible_stroke and sat_s <= 25


def _pair_has_distinct_labels(
    a: PathItem,
    b: PathItem,
    all_candidates: Sequence[PathItem],
    texts: Sequence[TextItem],
) -> bool:
    """True if `a` and `b` carry distinct direct text labels of their own (not nested child labels)."""
    child_boxes = [
        c.bbox
        for c in all_candidates
        if c is not a
        and c is not b
        and (_is_strict_container(a.bbox, c.bbox) or _is_strict_container(b.bbox, c.bbox))
    ]
    direct_texts = [
        t
        for t in texts
        if not any(cb.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0) for cb in child_boxes)
    ]
    if not direct_texts:
        return False

    earlier, later = (a, b) if a.order <= b.order else (b, a)
    for t in direct_texts:
        if earlier.order < t.order < later.order and earlier.bbox.contains_point(
            t.bbox.cx, t.bbox.cy, tol=1.0
        ):
            return True

    ta = [t for t in direct_texts if a.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)]
    tb = [t for t in direct_texts if b.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)]
    ta_ids = {t.elem_id for t in ta}
    tb_ids = {t.elem_id for t in tb}

    # Each box owns at least one exclusive label outside the other box.
    if (ta_ids - tb_ids) and (tb_ids - ta_ids):
        return True

    # Nested pair where outer band has its own label AND inner also has a label.
    if _bbox_contains(a.bbox, b.bbox, tol=2.0) and (ta_ids - tb_ids) and tb_ids:
        return True
    if _bbox_contains(b.bbox, a.bbox, tol=2.0) and (tb_ids - ta_ids) and ta_ids:
        return True

    # Two distinct labels inside an overlapping pair, each centered closer to a different box.
    if _dist((a.bbox.cx, a.bbox.cy), (b.bbox.cx, b.bbox.cy)) > 1.0:
        union_texts: dict[str, TextItem] = {t.elem_id: t for t in ta}
        for t in tb:
            union_texts[t.elem_id] = t
        if len(union_texts) >= 2:
            vals = list(union_texts.values())
            for i_t, t1 in enumerate(vals):
                for t2 in vals[i_t + 1 :]:
                    d1a = _dist((t1.bbox.cx, t1.bbox.cy), (a.bbox.cx, a.bbox.cy))
                    d1b = _dist((t1.bbox.cx, t1.bbox.cy), (b.bbox.cx, b.bbox.cy))
                    d2a = _dist((t2.bbox.cx, t2.bbox.cy), (a.bbox.cx, a.bbox.cy))
                    d2b = _dist((t2.bbox.cx, t2.bbox.cy), (b.bbox.cx, b.bbox.cy))
                    split_owners = (d1a + 0.5 < d1b and d2b + 0.5 < d2a) or (
                        d1b + 0.5 < d1a and d2a + 0.5 < d2b
                    )
                    if split_owners and (
                        abs(t1.bbox.cx - t2.bbox.cx) > 2.0 or t1.bbox.overlaps(t2.bbox)
                    ):
                        return True
    return False


def _premerge_same_node_candidates(
    solid_candidates: Sequence[PathItem],
    closed_stroked_ids: set[str],
    texts: Sequence[TextItem],
) -> list[_MergedNode]:
    """Pre-merges multi-layer single nodes (same-group layers, concentric frames, drop shadows)."""
    # Rule 3: Exclude unstroked earlier drop shadows from solid_candidates.
    shadow_ids: set[str] = set()
    for s in solid_candidates:
        if any(
            p is not s and _is_drop_shadow_of(s, p, texts)
            for p in solid_candidates
        ):
            shadow_ids.add(s.elem_id)

    remaining = [p for p in solid_candidates if p.elem_id not in shadow_ids]
    n = len(remaining)
    if n == 0:
        return []

    parent = list(range(n))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(x: int, y: int) -> None:
        rx, ry = _find(x), _find(y)
        if rx != ry:
            parent[ry] = rx

    for i in range(n):
        a = remaining[i]
        for j in range(i + 1, n):
            b = remaining[j]
            if not a.bbox.overlaps(b.bbox, tol=2.0):
                continue

            should_merge = False

            # Rule 1: Same-group paint layers (d2 page, multiple, double-border layers).
            if (
                a.parent_group_id is not None
                and a.parent_group_id == b.parent_group_id
                and a.has_visible_fill == b.has_visible_fill
                and a.has_visible_stroke == b.has_visible_stroke
                and a.fill_rgb == b.fill_rgb
                and a.stroke_rgb == b.stroke_rgb
            ):
                nests_or_matches = _bbox_contains(a.bbox, b.bbox, tol=2.0) or _bbox_contains(
                    b.bbox, a.bbox, tol=2.0
                )
                stacked_sheet = (
                    abs(a.bbox.w - b.bbox.w) <= 2.0
                    and abs(a.bbox.h - b.bbox.h) <= 2.0
                    and 0.0
                    < max(abs(a.bbox.x0 - b.bbox.x0), abs(a.bbox.y0 - b.bbox.y0))
                    <= 12.0
                )
                if (nests_or_matches or stacked_sheet) and not _pair_has_distinct_labels(
                    a, b, remaining, texts
                ):
                    should_merge = True

            # Rule 2: Concentric double-border frame (d2 theme-300 grid/vpc/containers, raw card).
            if not should_merge and a.bbox.area != b.bbox.area:
                smaller, larger = (a, b) if a.bbox.area < b.bbox.area else (b, a)
                insets = (
                    smaller.bbox.x0 - larger.bbox.x0,
                    smaller.bbox.y0 - larger.bbox.y0,
                    larger.bbox.x1 - smaller.bbox.x1,
                    larger.bbox.y1 - smaller.bbox.y1,
                )
                min_in = min(insets)
                max_in = max(insets)
                if min_in >= 1.0 and (max_in - min_in) <= 2.0:
                    paint_ok = (
                        smaller.has_visible_stroke
                        and larger.has_visible_stroke
                        and smaller.stroke_rgb == larger.stroke_rgb
                    ) or ((not smaller.has_visible_fill) and smaller.has_visible_stroke)
                    if paint_ok and not _pair_has_distinct_labels(
                        larger, smaller, remaining, texts
                    ):
                        should_merge = True

            if should_merge:
                _union(i, j)

    groups: dict[int, list[PathItem]] = {}
    for idx, p in enumerate(remaining):
        groups.setdefault(_find(idx), []).append(p)

    merged: list[_MergedNode] = []
    for members in groups.values():
        rep = max(members, key=lambda p: (p.bbox.area, -p.order))
        ubox = BBox(
            min(p.bbox.x0 for p in members),
            min(p.bbox.y0 for p in members),
            max(p.bbox.x1 for p in members),
            max(p.bbox.y1 for p in members),
        )
        merged.append(
            _MergedNode(
                elem_id=rep.elem_id,
                order=min(p.order for p in members),
                bbox=ubox,
                is_dashed=any(p.is_dashed for p in members),
                is_closed_stroked_only=all(
                    p.elem_id in closed_stroked_ids for p in members
                ),
            )
        )
    merged.sort(key=lambda m: m.order)
    return merged


def _check_node_overlap_and_zones(
    peer_boxes: Sequence[PathItem],
    closed_stroked_boxes: Sequence[PathItem],
    texts: Sequence[TextItem],
    pack: str,
) -> list[dict]:
    """Checks peer overlap & `arch` zone enclosure across BOTH filled and stroke-only shapes."""
    errors: list[dict] = []
    closed_stroked_ids = {p.elem_id for p in closed_stroked_boxes}
    raw_solid = list(peer_boxes) + list(closed_stroked_boxes)
    solid_candidates = _premerge_same_node_candidates(raw_solid, closed_stroked_ids, texts)

    zone_ids: set[str] = set()
    if pack == "arch":
        for cand in solid_candidates:
            if cand.bbox.area < 4000.0:
                continue
            encloses_child = any(
                other is not cand
                and _is_strict_container(cand.bbox, other.bbox, min_area_ratio=1.35)
                for other in solid_candidates
            )
            straddles_later_smaller = (
                cand.bbox.w >= 140.0
                and cand.bbox.h >= 90.0
                and any(
                    other is not cand
                    and other.order > cand.order
                    and cand.bbox.area >= 2.0 * other.bbox.area
                    and cand.bbox.intersection(other.bbox)[2] > 0.0
                    for other in solid_candidates
                )
            )
            if (
                cand.is_dashed
                or cand.is_closed_stroked_only
                or encloses_child
                or straddles_later_smaller
            ):
                zone_ids.add(cand.elem_id)

    for i, a in enumerate(solid_candidates):
        for b in solid_candidates[i + 1 :]:
            iw, ih, inter = a.bbox.intersection(b.bbox)
            if iw <= NODE_OVERLAP_FLUSH_TOL_PX or ih <= NODE_OVERLAP_FLUSH_TOL_PX:
                continue
            smaller, larger = (a, b) if a.bbox.area <= b.bbox.area else (b, a)
            if smaller.bbox.area <= 0.0:
                continue

            # True 4-sided nesting: smaller fully inside larger within 2px AND larger >= 1.15x smaller.
            if _is_strict_container(larger.bbox, smaller.bbox):
                continue

            if (
                pack == "arch"
                and larger.elem_id in zone_ids
                and larger.bbox.area >= 1.5 * smaller.bbox.area
            ):
                overlap_ratio = inter / smaller.bbox.area
                overhang = max(
                    0.0,
                    larger.bbox.x0 - smaller.bbox.x0,
                    larger.bbox.y0 - smaller.bbox.y0,
                    smaller.bbox.x1 - larger.bbox.x1,
                    smaller.bbox.y1 - larger.bbox.y1,
                )
                errors.append(
                    {
                        "code": "ZONE_ENCLOSURE",
                        "severity": "error",
                        "node_id": smaller.elem_id,
                        "zone_id": larger.elem_id,
                        "bbox": smaller.bbox.as_list(),
                        "zone_bbox": larger.bbox.as_list(),
                        "measured": round(overhang, 2),
                        "inside_ratio": round(overlap_ratio, 3),
                        "message": (
                            f"Node `{smaller.elem_id}` straddles zone `{larger.elem_id}` "
                            f"({overhang:.1f}px overhang, {overlap_ratio * 100:.1f}% inside)."
                        ),
                    }
                )
            else:
                errors.append(
                    {
                        "code": "NODE_OVERLAP",
                        "severity": "error",
                        "elements": [a.elem_id, b.elem_id],
                        "bbox": [
                            round(max(a.bbox.x0, b.bbox.x0), 2),
                            round(max(a.bbox.y0, b.bbox.y0), 2),
                            round(min(a.bbox.x1, b.bbox.x1), 2),
                            round(min(a.bbox.y1, b.bbox.y1), 2),
                        ],
                        "measured": round(inter, 2),
                        "message": (
                            f"Solid peer shapes `{a.elem_id}` and `{b.elem_id}` overlap "
                            f"({iw:.1f}x{ih:.1f}px, {inter:.1f}px^2)."
                        ),
                    }
                )

    return errors


def _rasterize_segment(
    grid: list[bytearray],
    gw: int,
    gh: int,
    cell: float,
    ox: float,
    oy: float,
    a: tuple[float, float],
    b: tuple[float, float],
    half_width: float,
    value: int,
) -> None:
    x0 = max(0, int(math.floor((min(a[0], b[0]) - half_width - ox) / cell)))
    x1 = min(gw - 1, int(math.ceil((max(a[0], b[0]) + half_width - ox) / cell)))
    y0 = max(0, int(math.floor((min(a[1], b[1]) - half_width - oy) / cell)))
    y1 = min(gh - 1, int(math.ceil((max(a[1], b[1]) + half_width - oy) / cell)))
    for gy in range(y0, y1 + 1):
        py = oy + (gy + 0.5) * cell
        row = grid[gy]
        for gx in range(x0, x1 + 1):
            px = ox + (gx + 0.5) * cell
            if _point_to_segment_dist((px, py), a, b) <= half_width:
                row[gx] = value


def _rasterize_oriented_box(
    grid: list[bytearray],
    gw: int,
    gh: int,
    cell: float,
    ox: float,
    oy: float,
    a: tuple[float, float],
    b: tuple[float, float],
    perp_hw: float,
    value: int,
) -> None:
    """Rasterizes strictly the oriented rectangle `[a, b]` × `±perp_hw` with zero lengthwise overhang."""
    length = _dist(a, b)
    if length <= 1e-6:
        return
    ux = (b[0] - a[0]) / length
    uy = (b[1] - a[1]) / length
    nx, ny = -uy, ux
    pad = perp_hw + cell
    x0 = max(0, int(math.floor((min(a[0], b[0]) - pad - ox) / cell)))
    x1 = min(gw - 1, int(math.ceil((max(a[0], b[0]) + pad - ox) / cell)))
    y0 = max(0, int(math.floor((min(a[1], b[1]) - pad - oy) / cell)))
    y1 = min(gh - 1, int(math.ceil((max(a[1], b[1]) + pad - oy) / cell)))
    for gy in range(y0, y1 + 1):
        py = oy + (gy + 0.5) * cell
        dy = py - a[1]
        row = grid[gy]
        for gx in range(x0, x1 + 1):
            px = ox + (gx + 0.5) * cell
            dx = px - a[0]
            proj = dx * ux + dy * uy
            if 0.0 <= proj <= length:
                perp = abs(dx * nx + dy * ny)
                if perp <= perp_hw:
                    row[gx] = value


def _rasterize_path_solid(
    grid: list[bytearray],
    gw: int,
    gh: int,
    cell: float,
    ox: float,
    oy: float,
    path: PathItem,
    value: int,
) -> None:
    fx0 = max(0, int(math.floor((path.bbox.x0 - ox) / cell)))
    fx1 = min(gw - 1, int(math.ceil((path.bbox.x1 - ox) / cell)))
    fy0 = max(0, int(math.floor((path.bbox.y0 - oy) / cell)))
    fy1 = min(gh - 1, int(math.ceil((path.bbox.y1 - oy) / cell)))
    has_closed = any(sp.is_effectively_closed for sp in path.subpaths)
    for gy in range(fy0, fy1 + 1):
        py = oy + (gy + 0.5) * cell
        row = grid[gy]
        for gx in range(fx0, fx1 + 1):
            px = ox + (gx + 0.5) * cell
            if has_closed:
                if _point_in_subpaths(px, py, path.subpaths, path.fill_rule):
                    row[gx] = value
            elif path.bbox.contains_point(px, py):
                row[gx] = value
    if path.has_visible_stroke:
        hw = max(1.0, 0.5 * path.stroke_width)
        for sp in path.subpaths:
            for sa, sb in sp.segments:
                _rasterize_segment(grid, gw, gh, cell, ox, oy, sa, sb, hw, value)


def _segments_collinear_overlap(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
    perp_tol: float = 5.0,
) -> float:
    """Returns overlapping length along `a0->a1` if `b0->b1` is parallel and within `perp_tol`."""
    la = _dist(a0, a1)
    lb = _dist(b0, b1)
    if la < 1e-6 or lb < 1e-6:
        return 0.0
    ux, uy = (a1[0] - a0[0]) / la, (a1[1] - a0[1]) / la
    vx, vy = (b1[0] - b0[0]) / lb, (b1[1] - b0[1]) / lb
    if abs(ux * vx + uy * vy) < 0.985:
        return 0.0
    nx, ny = -uy, ux
    pa = abs((b0[0] - a0[0]) * nx + (b0[1] - a0[1]) * ny)
    pb = abs((b1[0] - a0[0]) * nx + (b1[1] - a0[1]) * ny)
    if max(pa, pb) > perp_tol:
        return 0.0
    t0 = (b0[0] - a0[0]) * ux + (b0[1] - a0[1]) * uy
    t1 = (b1[0] - a0[0]) * ux + (b1[1] - a0[1]) * uy
    lo = max(0.0, min(t0, t1))
    hi = min(la, max(t0, t1))
    return max(0.0, hi - lo)


def _trim_break_intervals_by_visibility(
    brk_p: PathItem,
    a: tuple[float, float],
    ux: float,
    uy: float,
    nx: float,
    ny: float,
    clean_ivs: Sequence[tuple[float, float]],
    covered_wall_bands: Sequence[tuple[float, float, float, float]],
    break_rgb: tuple[int, int, int] | None,
    vp_w: float,
    vp_h: float,
    simp_root: ET.Element | None,
    font_args: list[str] | None,
    tmp: Path | None,
    check_pixels: bool,
    render_seq: int,
) -> list[tuple[float, float]]:
    """Trims candidate door-break intervals to visible opaque paint across the full wall band.

    Used when a door break (or any ancestor) carries a mask, clip-path, or filter.
    Per D-010, raster verification via isolated `resvg` render is mandatory; when
    `check_pixels=False` (or `simp_root`/`tmp` is unavailable), fails closed (`[]`).
    """
    if not clean_ivs or break_rgb is None or vp_w <= 0.0 or vp_h <= 0.0:
        return []
    if not (check_pixels and simp_root is not None and tmp is not None):
        return []

    def _station_band(t_k: float) -> tuple[float, float] | None:
        bands = [
            (nmin, nmax)
            for blo, bhi, nmin, nmax in covered_wall_bands
            if blo - 1e-6 <= t_k <= bhi + 1e-6
        ]
        if not bands:
            return None
        req_n_min = min(b[0] for b in bands)
        req_n_max = max(b[1] for b in bands)
        eps = min(0.25, 0.1 * max(0.0, req_n_max - req_n_min))
        lo_n = req_n_min + eps
        hi_n = req_n_max - eps
        if hi_n < lo_n:
            mid = 0.5 * (req_n_min + req_n_max)
            return (mid, mid)
        return (lo_n, hi_n)

    iso_root = copy.deepcopy(simp_root)
    parent_map: dict[ET.Element, ET.Element] = {}
    target: ET.Element | None = None
    for parent in iso_root.iter():
        if parent.attrib.get("id") == brk_p.elem_id:
            target = parent
        for ch in parent:
            parent_map[ch] = parent
    if target is None:
        return []

    ancestors: set[ET.Element] = {target}
    cur = target
    while cur in parent_map:
        cur = parent_map[cur]
        ancestors.add(cur)

    for anc in ancestors:
        for ch in list(anc):
            if _local_name(ch.tag) == "defs":
                continue
            if ch not in ancestors:
                ch.set("display", "none")

    comp_rgb = (
        0 if break_rgb[0] >= 128 else 255,
        0 if break_rgb[1] >= 128 else 255,
        0 if break_rgb[2] >= 128 else 255,
    )
    rect_tag = (
        "{http://www.w3.org/2000/svg}rect"
        if iso_root.tag.startswith("{http://www.w3.org/2000/svg}")
        else "rect"
    )
    bg_rect = ET.Element(
        rect_tag,
        {
            "x": "0",
            "y": "0",
            "width": f"{vp_w:.6g}",
            "height": f"{vp_h:.6g}",
            "fill": f"rgb({comp_rgb[0]},{comp_rgb[1]},{comp_rgb[2]})",
            "stroke": "none",
        },
    )
    iso_root.insert(0, bg_rect)

    safe_id = re.sub(r"[^A-Za-z0-9_-]", "_", brk_p.elem_id)
    iso_svg = tmp / f"plan_brk_{safe_id}_{render_seq}.svg"
    iso_png = tmp / f"plan_brk_{safe_id}_{render_seq}.png"
    ET.ElementTree(iso_root).write(iso_svg, encoding="unicode")

    iso_zoom = min(2.0, 4000.0 / max(vp_w, vp_h, 1.0))
    proc = _run_subprocess(
        [
            "resvg",
            "--quiet",
            "--zoom",
            f"{iso_zoom:.6g}",
            *(font_args or []),
            str(iso_svg),
            str(iso_png),
        ]
    )
    if proc.returncode != 0 or not iso_png.is_file():
        return []
    try:
        iso_img = _decode_png_rgb_fast(iso_png.read_bytes())
    except ValueError:
        return []
    if iso_img.width <= 0 or iso_img.height <= 0:
        return []
    sx = iso_img.width / vp_w
    sy = iso_img.height / vp_h
    denoms = (
        break_rgb[0] - comp_rgb[0],
        break_rgb[1] - comp_rgb[1],
        break_rgb[2] - comp_rgb[2],
    )

    def _px_visible(px: float, py: float) -> bool:
        ix = int(math.floor(px * sx))
        iy = int(math.floor(py * sy))
        if ix < 0 or ix >= iso_img.width or iy < 0 or iy >= iso_img.height:
            return False
        pix = iso_img.pixel_at(ix, iy)
        for c_idx in (0, 1, 2):
            eff_alpha = (pix[c_idx] - comp_rgb[c_idx]) / denoms[c_idx]
            if not (0.80 <= eff_alpha <= 1.05):
                return False
        return True

    t_step = min(0.5, 0.5 / max(sx, sy, 1e-6))
    out_px: list[tuple[float, float]] = []
    for clo, chi in clean_ivs:
        span = chi - clo
        if span < 2.0:
            continue
        steps = max(1, int(math.ceil(span / t_step)))
        dt = span / steps
        run_start: int | None = None
        for k in range(steps):
            t_k = clo + (k + 0.5) * dt
            band = _station_band(t_k)
            if band is None:
                passed = False
            else:
                lo_n, hi_n = band
                bx = a[0] + ux * t_k
                by = a[1] + uy * t_k
                if hi_n <= lo_n:
                    offsets = [lo_n]
                else:
                    px_len = math.hypot(
                        (hi_n - lo_n) * nx * sx, (hi_n - lo_n) * ny * sy
                    )
                    n_steps = max(4, int(math.ceil(px_len * 2.0)))
                    offsets = [
                        lo_n + (j / n_steps) * (hi_n - lo_n)
                        for j in range(n_steps + 1)
                    ]
                passed = all(
                    _px_visible(bx + nx * n_off, by + ny * n_off)
                    for n_off in offsets
                )
            if passed and run_start is None:
                run_start = k
            elif not passed and run_start is not None:
                vlo = clo + run_start * dt
                vhi = clo + k * dt
                if vhi - vlo >= 2.0:
                    out_px.append((vlo, vhi))
                run_start = None
        if run_start is not None:
            vlo = clo + run_start * dt
            vhi = chi
            if vhi - vlo >= 2.0:
                out_px.append((vlo, vhi))
    return out_px


# Complementary bypass sliding-door leaf pairs (PLAN-D07), measured in opening-local coordinates.
SLIDING_MAX_OFFSET_PX = 6.0
SLIDING_MIN_OFFSET_PX = 0.25
SLIDING_JAMB_TOL_FRAC = 0.08
SLIDING_MEET_TOL_FRAC = 0.2
SLIDING_EFFECTIVE_COVER = 0.9
# Fail-closed seal evidence: an unpaired leaf must look like real (broken) door hardware.
SLIDING_SEAL_MIN_OVERLAP_PX = 4.0
SLIDING_SEAL_MIN_OVERLAP_FRAC = 0.25
SLIDING_SEAL_MIN_STROKE_PX = 1.0
SLIDING_SEAL_MIN_STROKE_FRAC = 0.35


def _find_sliding_leaf_pairs(
    door_breaks: Sequence[tuple[PathItem, tuple[float, float], tuple[float, float], float, float]],
    valid_door_breaks: Sequence[
        tuple[PathItem, tuple[float, float], tuple[float, float], float, float]
    ],
    leaf_candidates: Sequence[tuple[PathItem, tuple[float, float], tuple[float, float]]],
    covered_wall_weights: dict[tuple[str, tuple[float, float], tuple[float, float]], float],
) -> tuple[
    set[tuple[str, tuple[float, float], tuple[float, float]]],
    list[tuple[int, tuple[float, float], tuple[float, float], float]],
]:
    """Exact segment keys of complementary bypass sliding leaves over an effective door break.

    A pair qualifies only when, in the break's own (u, n) frame: both leaves are single straight
    segments painted AFTER the break, parallel to it, with similar stroke weight; they sit at small
    OPPOSITE signed normal offsets of similar magnitude; one starts at each jamb; their inner ends
    meet near the middle; and the break's effective (unmasked, wall-covering) intervals span the
    pair's extent. Anything else (lone rail, same-side halves, continuous glazing, masked/partial
    breaks, mismatched weights) is left untouched and keeps blocking.

    Returns (exempt segment keys, seal segments). Fail-closed door inference is separate from
    ordinary wall painting: a seal (order, a, b, width) is synthesised over an EFFECTIVE (unmasked)
    break only when an unpaired candidate genuinely acts as broken door hardware spanning into that
    opening - significant positive projected overlap with the effective span (never a line ending
    before or at a jamb), anchored at a jamb with its inner end reaching the middle (never a
    floating inset threshold) and of door/wall stroke weight (never a hairline trim). That weight is
    judged against the wall the break erases (``covered_wall_weights``, keyed by break segment), never
    against the eraser, whose thickness is an invisible drawing choice. The seal is painted
    after that hardware so an unrecognised leaf never leaks through a raster-resolution-dependent
    sub-cell channel. Any other nearby line is just an ordinary painted obstacle.
    """
    exempt: set[tuple[str, tuple[float, float], tuple[float, float]]] = set()
    seals: list[tuple[int, tuple[float, float], tuple[float, float], float]] = []
    for brk_p, a, b, length, brk_thick in door_breaks:
        if length < 8.0:
            continue
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        nx, ny = -uy, ux
        max_off = max(SLIDING_MAX_OFFSET_PX, 1.5 * brk_thick)
        jamb_tol = max(2.0, SLIDING_JAMB_TOL_FRAC * length)

        # Effective carved intervals of THIS break (after coverage + mask/clip trimming).
        eff: list[tuple[float, float]] = []
        for vb_p, oa, ob, _clen, _thick in valid_door_breaks:
            if vb_p is not brk_p:
                continue
            t0 = (oa[0] - a[0]) * ux + (oa[1] - a[1]) * uy
            t1 = (ob[0] - a[0]) * ux + (ob[1] - a[1]) * uy
            perp = abs((oa[0] - a[0]) * nx + (oa[1] - a[1]) * ny)
            if perp > 0.5:
                continue
            eff.append((min(t0, t1), max(t0, t1)))
        leaves: list[tuple[tuple[str, tuple[float, float], tuple[float, float]], float, float, float, float]] = []
        for item, sa, sb in leaf_candidates:
            if item.order <= brk_p.order or item.is_dashed:
                continue
            ops = item.open_subpaths
            if len(ops) != 1 or len(ops[0].segments) != 1:
                continue
            slen = _dist(sa, sb)
            if slen < 0.3 * length or slen > 0.75 * length:
                continue
            if abs(((sb[0] - sa[0]) * ux + (sb[1] - sa[1]) * uy) / slen) < 0.99:
                continue
            na = (sa[0] - a[0]) * nx + (sa[1] - a[1]) * ny
            nb = (sb[0] - a[0]) * nx + (sb[1] - a[1]) * ny
            if abs(na - nb) > 0.5:
                continue
            n_off = 0.5 * (na + nb)
            if not (SLIDING_MIN_OFFSET_PX <= abs(n_off) <= max_off):
                continue
            ta = (sa[0] - a[0]) * ux + (sa[1] - a[1]) * uy
            tb = (sb[0] - a[0]) * ux + (sb[1] - a[1]) * uy
            if min(ta, tb) > length + 1.0 or max(ta, tb) < -1.0:
                continue
            leaves.append(((item.elem_id, sa, sb), min(ta, tb), max(ta, tb), n_off, item.stroke_width, item.order))
        if not leaves:
            continue

        paired: set[tuple[str, tuple[float, float], tuple[float, float]]] = set()
        for i, (ka, lo_a, hi_a, n_a, w_a, _oa) in enumerate(leaves):
            if not eff:
                break
            for kb, lo_b, hi_b, n_b, w_b, _ob in leaves[i + 1 :]:
                if ka[0] == kb[0]:
                    continue
                if n_a * n_b >= 0.0:
                    continue  # same side: not complementary
                if max(abs(n_a), abs(n_b)) > 2.0 * min(abs(n_a), abs(n_b)) + 0.5:
                    continue
                if max(w_a, w_b) > 1.25 * min(w_a, w_b):
                    continue
                # One leaf from each jamb.
                first, second = ((lo_a, hi_a), (lo_b, hi_b)) if lo_a <= lo_b else ((lo_b, hi_b), (lo_a, hi_a))
                if abs(first[0]) > jamb_tol or abs(second[1] - length) > jamb_tol:
                    continue
                # Inner ends meet near the middle (small gap or overlap).
                meet_tol = SLIDING_MEET_TOL_FRAC * length
                if abs(first[1] - 0.5 * length) > meet_tol or abs(second[0] - 0.5 * length) > meet_tol:
                    continue
                if abs(first[1] - second[0]) > meet_tol:
                    continue
                # The effective unmasked break must span the pair's extent.
                ext_lo, ext_hi = max(0.0, first[0]), min(length, second[1])
                covered = 0.0
                for e_lo, e_hi in eff:
                    covered += max(0.0, min(e_hi, ext_hi) - max(e_lo, ext_lo))
                if covered < SLIDING_EFFECTIVE_COVER * max(1e-6, ext_hi - ext_lo):
                    continue
                paired.add(ka)
                paired.add(kb)
        exempt |= paired
        if not eff:
            continue  # masked / fully covered break: nothing carved, nothing to seal
        meet_tol = SLIDING_MEET_TOL_FRAC * length
        wall_w = covered_wall_weights.get((brk_p.elem_id, a, b), 0.0)
        min_w = max(SLIDING_SEAL_MIN_STROKE_PX, SLIDING_SEAL_MIN_STROKE_FRAC * wall_w)
        min_overlap = max(SLIDING_SEAL_MIN_OVERLAP_PX, SLIDING_SEAL_MIN_OVERLAP_FRAC * length)

        def _broken_hardware(lo: float, hi: float, w: float) -> bool:
            if w < min_w:
                return False
            overlap = sum(max(0.0, min(e_hi, hi) - max(e_lo, lo)) for e_lo, e_hi in eff)
            if overlap < min_overlap:
                return False
            from_a = abs(lo) <= jamb_tol and hi >= 0.5 * length - meet_tol
            from_b = abs(hi - length) <= jamb_tol and lo <= 0.5 * length + meet_tol
            return from_a or from_b

        unpaired = [
            lf
            for lf in leaves
            if lf[0] not in paired and _broken_hardware(lf[1], lf[2], lf[4])
        ]
        if unpaired:
            seal_order = max(lf[5] for lf in unpaired)
            seal_w = brk_thick + 2.0 * max(abs(lf[3]) for lf in unpaired) + 2.0
            seals.append((seal_order, a, b, seal_w))
    return exempt, seals


def _check_plan_egress_and_doors(
    filled_shapes: Sequence[PathItem],
    peer_boxes: Sequence[PathItem],
    closed_stroked_boxes: Sequence[PathItem],
    open_stroked: Sequence[PathItem],
    texts: Sequence[TextItem],
    canvas_bg_rgb: tuple[int, int, int],
    vp_w: float,
    vp_h: float,
    min_door_px: float | None,
    out_plan_non_peer_ids: set[str] | None = None,
    simp_root: ET.Element | None = None,
    font_args: list[str] | None = None,
    tmp: Path | None = None,
    check_pixels: bool = True,
    dimension_label_ids: set[str] | frozenset[str] = frozenset(),
) -> tuple[list[dict], list[float], int]:
    """Unified paint-order 2D grid BFS egress & doorway clearance check for `plan`."""
    errors: list[dict] = []

    # 1. Identify top-level closed room shapes.
    room_candidates = [
        p
        for p in (list(peer_boxes) + list(closed_stroked_boxes))
        if (not p.is_dashed)
        and p.has_visible_stroke
        and p.stroke_opacity >= 0.6
        and p.stroke_width >= 1.0
        and p.bbox.w >= 50.0
        and p.bbox.h >= 50.0
    ]
    rooms: list[PathItem] = []
    for cand in room_candidates:
        is_nested = any(
            other is not cand and _is_strict_container(other.bbox, cand.bbox)
            for other in room_candidates
        )
        if not is_nested:
            rooms.append(cand)
    room_ids = {r.elem_id for r in rooms}

    room_floor_rgbs: list[tuple[int, int, int]] = [canvas_bg_rgb]
    for r in rooms:
        if r.fill_rgb is not None:
            room_floor_rgbs.append(r.fill_rgb)

    # M2-I1: Fixed standalone wall weight floor (>= 1.5px), independent of closed room stroke weights.
    wall_weight_min = 1.5

    # 2. Separate opaque wall-break strokes/rects, swing arcs, and other open solid segments.
    # Each wall break entry: (path_item, a, b, length, break_thickness)
    raw_wall_breaks: list[
        tuple[PathItem, tuple[float, float], tuple[float, float], float, float]
    ] = []
    swing_arcs: list[PathItem] = []
    other_open_solid: list[tuple[PathItem, tuple[float, float], tuple[float, float]]] = []

    for p in open_stroked:
        if p.is_dashed:
            if p.has_curves:
                swing_arcs.append(p)
            continue
        if p.stroke_opacity < 0.6:
            continue
        is_bg_break = (
            p.stroke_opacity >= 0.85
            and p.stroke_width >= 2.0
            and p.stroke_rgb is not None
            and any(_rgb_max_diff(p.stroke_rgb, bg) <= 25 for bg in room_floor_rgbs)
        )
        for sp in p.open_subpaths:
            segs = sp.segments
            if is_bg_break and len(segs) == 1:
                a, b = segs[0]
                length = _dist(a, b)
                if length >= 6.0:
                    raw_wall_breaks.append((p, a, b, length, p.stroke_width))
            else:
                for a, b in segs:
                    if _dist(a, b) >= 6.0:
                        other_open_solid.append((p, a, b))

    # N3: Accept opaque bg-colored filled `<rect>` overlays as candidate door breaks
    # (preserving P3-11: non-floor colored glazing rects are excluded because fill_rgb != floor/bg).
    for fs in filled_shapes:
        if (
            fs.is_label_pill
            or fs.elem_id in room_ids
            or fs.fill_opacity < 0.85
            or fs.fill_rgb is None
            or not _is_axis_aligned_rect_path(fs)
        ):
            continue
        if not any(_rgb_max_diff(fs.fill_rgb, bg) <= 25 for bg in room_floor_rgbs):
            continue
        if fs.has_visible_stroke and (
            fs.stroke_rgb is None
            or not any(_rgb_max_diff(fs.stroke_rgb, bg) <= 25 for bg in room_floor_rgbs)
        ):
            continue
        bw, bh = fs.bbox.w, fs.bbox.h
        short_side = min(bw, bh)
        long_side = max(bw, bh)
        if not (2.0 <= short_side <= 30.0 and long_side >= 6.0):
            continue
        if bw >= bh:
            raw_wall_breaks.append(
                (fs, (fs.bbox.x0, fs.bbox.cy), (fs.bbox.x1, fs.bbox.cy), bw, bh)
            )
            if bw <= 1.25 * bh:
                raw_wall_breaks.append(
                    (fs, (fs.bbox.cx, fs.bbox.y0), (fs.bbox.cx, fs.bbox.y1), bh, bw)
                )
        else:
            raw_wall_breaks.append(
                (fs, (fs.bbox.cx, fs.bbox.y0), (fs.bbox.cx, fs.bbox.y1), bh, bw)
            )
            if bh <= 1.25 * bw:
                raw_wall_breaks.append(
                    (fs, (fs.bbox.x0, fs.bbox.cy), (fs.bbox.x1, fs.bbox.cy), bw, bh)
                )

    # 3. Identify glazing (lines OR thin non-floor filled rects drawn AFTER a wall-break).
    glazing_line_keys: set[tuple[str, tuple[float, float], tuple[float, float]]] = set()
    glazing_rect_ids: set[str] = set()
    door_breaks: list[
        tuple[PathItem, tuple[float, float], tuple[float, float], float, float]
    ] = []

    for brk_p, a, b, length, brk_thick in raw_wall_breaks:
        ux = (b[0] - a[0]) / length
        uy = (b[1] - a[1]) / length
        nx, ny = -uy, ux
        has_glazing = False

        # 3a. Parallel glazing lines drawn strictly AFTER the break (never the underlying wall!).
        for sp_item, sa, sb in other_open_solid:
            if sp_item.order <= brk_p.order:
                continue
            ov = _segments_collinear_overlap(a, b, sa, sb, perp_tol=6.0)
            if ov >= 0.70 * length:
                has_glazing = True
                glazing_line_keys.add((sp_item.elem_id, sa, sb))

        # 3b. Thin non-floor filled glazing rects drawn strictly AFTER the break (P3-11).
        for fs in filled_shapes:
            if fs.order <= brk_p.order or fs.elem_id in room_ids or fs.is_label_pill:
                continue
            if fs.fill_opacity < 0.45 or fs.fill_rgb is None:
                continue
            if any(_rgb_max_diff(fs.fill_rgb, bg) <= 25 for bg in room_floor_rgbs):
                continue
            # Project the 4 bbox corners onto the break axis (u) and normal (n).
            corners = (
                (fs.bbox.x0, fs.bbox.y0),
                (fs.bbox.x1, fs.bbox.y0),
                (fs.bbox.x1, fs.bbox.y1),
                (fs.bbox.x0, fs.bbox.y1),
            )
            projs = [(cx - a[0]) * ux + (cy - a[1]) * uy for cx, cy in corners]
            perps = [(cx - a[0]) * nx + (cy - a[1]) * ny for cx, cy in corners]
            perp_span = max(perps) - min(perps)
            perp_center = 0.5 * (max(perps) + min(perps))
            lo = max(0.0, min(projs))
            hi = min(length, max(projs))
            if (
                perp_span <= max(14.0, brk_thick * 3.5)
                and abs(perp_center) <= 6.0
                and (hi - lo) >= 0.65 * length
            ):
                has_glazing = True
                glazing_rect_ids.add(fs.elem_id)

        if not has_glazing:
            door_breaks.append((brk_p, a, b, length, brk_thick))

    # 4. Identify hinged door leaves (single-end-attached swing segments at a door jamb)
    #    so they are NOT treated as walls.
    swing_arc_endpoints = [
        pt
        for arc in swing_arcs
        for sp in arc.open_subpaths
        if sp.points
        for pt in (sp.points[0], sp.points[-1])
    ]
    door_leaf_keys: set[tuple[str, tuple[float, float], tuple[float, float]]] = set()
    # Collect candidate standalone wall endpoints to check whether the far end of a leaf is free.
    room_outline_segs = [
        (a, b) for r in rooms for sp in r.subpaths for a, b in sp.segments
    ]
    for sp_item, sa, sb in other_open_solid:
        if (sp_item.elem_id, sa, sb) in glazing_line_keys:
            continue
        slen = _dist(sa, sb)
        if slen < 8.0 or len(sp_item.open_subpaths) != 1 or len(sp_item.open_subpaths[0].segments) != 1:
            continue
        sux, suy = (sb[0] - sa[0]) / slen, (sb[1] - sa[1]) / slen
        for _, ba, bb, blen, _ in door_breaks:
            if not (0.60 * blen <= slen <= 1.40 * blen):
                continue
            bux, buy = (bb[0] - ba[0]) / blen, (bb[1] - ba[1]) / blen
            if abs(sux * bux + suy * buy) >= 0.90:
                continue  # Collinear with wall break, not swinging away.
            sa_at_jamb = _dist(sa, ba) <= 5.0 or _dist(sa, bb) <= 5.0
            sb_at_jamb = _dist(sb, ba) <= 5.0 or _dist(sb, bb) <= 5.0
            if sa_at_jamb == sb_at_jamb:
                continue
            free_end = sb if sa_at_jamb else sa
            touches_swing = any(_dist(free_end, ep) <= 8.0 for ep in swing_arc_endpoints)
            touches_other_wall = any(
                _point_to_segment_dist(free_end, wa, wb) <= 4.0 for wa, wb in room_outline_segs
            ) or any(
                o_item is not sp_item
                and _point_to_segment_dist(free_end, oa, ob) <= 4.0
                for o_item, oa, ob in other_open_solid
                if (o_item.elem_id, oa, ob) not in glazing_line_keys
            )
            if touches_swing or not touches_other_wall:
                door_leaf_keys.add((sp_item.elem_id, sa, sb))
                break

    # 5. Unified wall segments: closed room outlines + ALL standalone wall-weight segments
    #    (always combined, never suppressed when closed rooms exist — M2-I1, C01, P2-4!).
    # Each entry: (order, a, b, stroke_width, source_kind)
    wall_segments: list[tuple[int, tuple[float, float], tuple[float, float], float, str]] = []
    for r in rooms:
        for sp in r.subpaths:
            for a, b in sp.segments:
                wall_segments.append((r.order, a, b, r.stroke_width, "room"))

    standalone_walls: list[tuple[int, tuple[float, float], tuple[float, float], float]] = []
    for sp_item, sa, sb in other_open_solid:
        key = (sp_item.elem_id, sa, sb)
        if key in glazing_line_keys or key in door_leaf_keys:
            continue
        if sp_item.stroke_width >= wall_weight_min and _dist(sa, sb) >= 12.0:
            standalone_walls.append((sp_item.order, sa, sb, sp_item.stroke_width))
            wall_segments.append((sp_item.order, sa, sb, sp_item.stroke_width, "standalone"))

    # Thin solid filled wall bars (common in raw SVG plans; exclude rooms & glazing rects).
    filled_wall_bars: list[PathItem] = [
        p
        for p in filled_shapes
        if (not p.is_label_pill)
        and p.elem_id not in room_ids
        and p.elem_id not in glazing_rect_ids
        and p.fill_opacity >= 0.6
        and min(p.bbox.w, p.bbox.h) <= 12.0
        and max(p.bbox.w, p.bbox.h) >= 24.0
        and p.fill_rgb is not None
        and all(_rgb_max_diff(p.fill_rgb, bg) > 25 for bg in room_floor_rgbs)
    ]
    filled_wall_bar_ids = {b.elem_id for b in filled_wall_bars}

    # Fail closed if plan has zero walls/rooms (C01, P2-4).
    if not wall_segments and not filled_wall_bars:
        errors.append(
            {
                "code": "EGRESS_BLOCKED",
                "severity": "error",
                "room": "plan",
                "message": "Plan SVG contains no detectable room or wall geometry to verify egress.",
            }
        )
        return (errors, [], 0)

    env_xs = [pt[0] for _, a, b, _, _ in wall_segments for pt in (a, b)] + [
        v for bar in filled_wall_bars for v in (bar.bbox.x0, bar.bbox.x1)
    ]
    env_ys = [pt[1] for _, a, b, _, _ in wall_segments for pt in (a, b)] + [
        v for bar in filled_wall_bars for v in (bar.bbox.y0, bar.bbox.y1)
    ]
    plan_envelope = BBox(min(env_xs), min(env_ys), max(env_xs), max(env_ys))

    # 6. Validate doorway breaks with full cross-wall opaque coverage BEFORE building fixtures
    #    so valid filled-rect door breaks are never double-counted as blocking fixtures (R1-01 / N3).
    def _merge_1d(ivs: list[tuple[float, float]]) -> list[tuple[float, float]]:
        if not ivs:
            return []
        ivs_sorted = sorted(ivs)
        merged: list[tuple[float, float]] = [ivs_sorted[0]]
        for lo, hi in ivs_sorted[1:]:
            if lo <= merged[-1][1] + 0.5:
                merged[-1] = (merged[-1][0], max(merged[-1][1], hi))
            else:
                merged.append((lo, hi))
        return merged

    def _subtract_1d(
        base: list[tuple[float, float]], cuts: list[tuple[float, float]]
    ) -> list[tuple[float, float]]:
        out = list(base)
        for clo, chi in cuts:
            nxt: list[tuple[float, float]] = []
            for blo, bhi in out:
                if chi <= blo + 1e-6 or clo >= bhi - 1e-6:
                    nxt.append((blo, bhi))
                else:
                    if clo > blo + 1e-6:
                        nxt.append((blo, clo))
                    if chi < bhi - 1e-6:
                        nxt.append((chi, bhi))
            out = nxt
        return out

    valid_door_breaks: list[
        tuple[PathItem, tuple[float, float], tuple[float, float], float, float]
    ] = []
    used_break_ids: set[str] = set()
    masked_out_break_ids: set[str] = set()
    break_render_seq = 0
    # Thinnest wall fully erased by each break: the reference weight for its door hardware.
    covered_wall_weights: dict[tuple[str, tuple[float, float], tuple[float, float]], float] = {}

    for brk_p, a, b, length, brk_thick in door_breaks:
        if brk_p.elem_id in used_break_ids:
            continue
        ux = (b[0] - a[0]) / length
        uy = (b[1] - a[1]) / length
        nx, ny = -uy, ux
        brk_half = 0.5 * brk_thick

        covered_ivs: list[tuple[float, float]] = []
        covered_wall_bands: list[tuple[float, float, float, float]] = []
        covered_weights: list[float] = []
        uncovered_ivs: list[tuple[float, float]] = []

        for w_order, wa, wb, w_sw, _ in wall_segments:
            if w_order >= brk_p.order:
                continue
            wlen = _dist(wa, wb)
            if wlen < 1e-6:
                continue
            vx, vy = (wb[0] - wa[0]) / wlen, (wb[1] - wa[1]) / wlen
            if abs(ux * vx + uy * vy) < 0.985:
                continue
            pa_s = (wa[0] - a[0]) * nx + (wa[1] - a[1]) * ny
            pb_s = (wb[0] - a[0]) * nx + (wb[1] - a[1]) * ny
            perp_offset = max(abs(pa_s), abs(pb_s))
            wall_half = 0.5 * w_sw
            if perp_offset > wall_half + brk_half + 1.0:
                continue
            t0 = (wa[0] - a[0]) * ux + (wa[1] - a[1]) * uy
            t1 = (wb[0] - a[0]) * ux + (wb[1] - a[1]) * uy
            lo = max(0.0, min(t0, t1))
            hi = min(length, max(t0, t1))
            if hi - lo < 1.0:
                continue
            # R1-01: Require full cross-wall opaque coverage across the wall's thickness.
            full_cov = (brk_thick >= w_sw - 0.5) and (
                perp_offset + wall_half <= brk_half + 0.5
            )
            if full_cov:
                covered_ivs.append((lo, hi))
                covered_wall_bands.append(
                    (lo, hi, min(pa_s, pb_s) - wall_half, max(pa_s, pb_s) + wall_half)
                )
                covered_weights.append(w_sw)
            else:
                uncovered_ivs.append((lo, hi))

        for bar in filled_wall_bars:
            if bar.order >= brk_p.order:
                continue
            corners = (
                (bar.bbox.x0, bar.bbox.y0),
                (bar.bbox.x1, bar.bbox.y0),
                (bar.bbox.x1, bar.bbox.y1),
                (bar.bbox.x0, bar.bbox.y1),
            )
            projs = [(cx - a[0]) * ux + (cy - a[1]) * uy for cx, cy in corners]
            perps = [(cx - a[0]) * nx + (cy - a[1]) * ny for cx, cy in corners]
            bar_u_min, bar_u_max = min(projs), max(projs)
            bar_n_min, bar_n_max = min(perps), max(perps)
            bar_thick = bar_n_max - bar_n_min
            if bar_thick > 14.0 or (bar_u_max - bar_u_min) < 12.0:
                continue
            lo = max(0.0, bar_u_min)
            hi = min(length, bar_u_max)
            if hi - lo < 1.0:
                continue
            if max(bar_n_min, -brk_half) > min(bar_n_max, brk_half) + 1.0:
                continue
            full_cov = (brk_thick >= bar_thick - 0.5) and (
                max(abs(bar_n_min), abs(bar_n_max)) <= brk_half + 0.5
            )
            if full_cov:
                covered_ivs.append((lo, hi))
                covered_wall_bands.append((lo, hi, bar_n_min, bar_n_max))
                covered_weights.append(bar_thick)
            else:
                uncovered_ivs.append((lo, hi))

        clean_ivs = _subtract_1d(_merge_1d(covered_ivs), _merge_1d(uncovered_ivs))
        has_eff_mod = (
            brk_p.has_mask
            or brk_p.has_clip
            or brk_p.has_filter
            or bool(brk_p.active_masks)
            or brk_p.clip_bbox is not None
        )
        if clean_ivs and has_eff_mod:
            break_rgb = (
                brk_p.stroke_rgb
                if (brk_p.has_visible_stroke and not brk_p.has_visible_fill)
                else (brk_p.fill_rgb or brk_p.stroke_rgb)
            )
            trimmed_ivs = _trim_break_intervals_by_visibility(
                brk_p,
                a,
                ux,
                uy,
                nx,
                ny,
                clean_ivs,
                covered_wall_bands,
                break_rgb,
                vp_w,
                vp_h,
                simp_root,
                font_args,
                tmp,
                check_pixels,
                break_render_seq,
            )
            break_render_seq += 1
            if not trimmed_ivs:
                masked_out_break_ids.add(brk_p.elem_id)
            clean_ivs = trimmed_ivs

        added_any = False
        for clo, chi in clean_ivs:
            clen = chi - clo
            if clen >= 2.0:
                oa = (a[0] + ux * clo, a[1] + uy * clo)
                ob = (a[0] + ux * chi, a[1] + uy * chi)
                valid_door_breaks.append((brk_p, oa, ob, clen, brk_thick))
                added_any = True
        if added_any:
            used_break_ids.add(brk_p.elem_id)
            covered_wall_weights[(brk_p.elem_id, a, b)] = min(covered_weights)

    # 6b. PLAN-D07: exempt ONLY validated complementary bypass sliding-leaf pairs, before final
    #     wall painting events and standalone-wall gap inference.
    sliding_leaf_keys, sliding_seals = _find_sliding_leaf_pairs(
        door_breaks,
        valid_door_breaks,
        [
            seg
            for seg in other_open_solid
            if (seg[0].elem_id, seg[1], seg[2]) not in glazing_line_keys
            and (seg[0].elem_id, seg[1], seg[2]) not in door_leaf_keys
        ],
        covered_wall_weights,
    )
    if sliding_leaf_keys:
        sliding_walls = {
            (item.order, sa, sb)
            for item, sa, sb in other_open_solid
            if (item.elem_id, sa, sb) in sliding_leaf_keys
        }
        standalone_walls = [w for w in standalone_walls if (w[0], w[1], w[2]) not in sliding_walls]
        wall_segments = [
            w
            for w in wall_segments
            if not (w[4] == "standalone" and (w[0], w[1], w[2]) in sliding_walls)
        ]

    non_peer_break_ids = used_break_ids | masked_out_break_ids
    if out_plan_non_peer_ids is not None:
        out_plan_non_peer_ids.update(non_peer_break_ids)
        out_plan_non_peer_ids.update(filled_wall_bar_ids)

    # 7. Collect ALL fixtures (filled AND stroke-only!) inside or overlapping the plan envelope.
    fixtures: list[PathItem] = []
    for box in list(peer_boxes) + list(closed_stroked_boxes):
        if (
            box.elem_id in room_ids
            or box.elem_id in glazing_rect_ids
            or box.elem_id in filled_wall_bar_ids
            or box.elem_id in non_peer_break_ids
        ):
            continue
        if any(_is_strict_container(box.bbox, r.bbox) for r in rooms):
            continue
        if (
            plan_envelope.intersection(box.bbox)[2] >= 0.25 * max(1e-6, box.bbox.area)
            and box.bbox.area < 0.85 * max(1e-6, plan_envelope.area)
        ):
            fixtures.append(box)

    # 8. Build 2D obstacle grid capped at <= 250_000 cells (P3-10 / D-009).
    cell = max(1.5, min(2.0, max(vp_w, vp_h) / 360.0))
    while True:
        gw = max(16, int(math.ceil(vp_w / cell)) + 3)
        gh = max(16, int(math.ceil(vp_h / cell)) + 3)
        if gw * gh <= PLAN_BFS_MAX_CELLS:
            break
        cell *= math.sqrt((gw * gh) / (PLAN_BFS_MAX_CELLS * 0.95))
    ox = -cell
    oy = -cell
    blocked = [bytearray(gw) for _ in range(gh)]

    # 9. Paint walls, valid full-coverage doorway breaks, and glazing in TRUE SVG PAINTER'S ORDER.
    events: list[tuple[int, int, str, Any]] = []
    for order_val, a, b, sw, _ in wall_segments:
        events.append((order_val, 0, "wall_seg", (a, b, sw)))
    for bar in filled_wall_bars:
        events.append((bar.order, 0, "wall_bar", bar))
    for brk_p, oa, ob, clen, brk_thick in valid_door_breaks:
        events.append((brk_p.order, 1, "door_break", (oa, ob, clen, brk_thick)))
    # Unvalidated leaf-like hardware over a break seals it (fail closed, raster-independent).
    for seal_order, sa_, sb_, seal_w in sliding_seals:
        events.append((seal_order, 2, "wall_seg", (sa_, sb_, seal_w)))

    # Glazing drawn after breaks paints solid obstacles.
    for sp_item, sa, sb in other_open_solid:
        if (sp_item.elem_id, sa, sb) in glazing_line_keys:
            events.append((sp_item.order, 2, "wall_seg", (sa, sb, max(1.5, sp_item.stroke_width))))
    for fs in filled_shapes:
        if fs.elem_id in glazing_rect_ids:
            events.append((fs.order, 2, "wall_bar", fs))

    events.sort(key=lambda ev: (ev[0], ev[1]))

    for _, _, kind, payload in events:
        if kind == "wall_seg":
            a, b, sw = payload
            _rasterize_segment(
                blocked, gw, gh, cell, ox, oy, a, b, max(0.55 * cell, 0.5 * sw), 1
            )
        elif kind == "wall_bar":
            _rasterize_path_solid(blocked, gw, gh, cell, ox, oy, payload, 1)
        elif kind == "door_break":
            a, b, length, brk_thick = payload
            trim = min(1.0, 0.08 * length)
            ux = (b[0] - a[0]) / length
            uy = (b[1] - a[1]) / length
            ca = (a[0] + ux * trim, a[1] + uy * trim)
            cb = (b[0] - ux * trim, b[1] - uy * trim)
            # Never widen the eraser beyond the actual break thickness.
            perp_hw = max(0.55 * cell, 0.5 * brk_thick)
            _rasterize_oriented_box(blocked, gw, gh, cell, ox, oy, ca, cb, perp_hw, 0)

    # Paint ALL fixtures (filled AND stroke-only) AFTER all walls and doorway carvings!
    for fix in fixtures:
        _rasterize_path_solid(blocked, gw, gh, cell, ox, oy, fix, 1)

    # 10. Record all traversable openings: valid carved breaks + physical perimeter gaps (down to 2px!).
    door_widths: list[float] = [round(clen, 2) for _, _, _, clen, _ in valid_door_breaks]

    if standalone_walls:
        all_wall_segs = [(a, b) for _, a, b, _, _ in wall_segments]

        def _is_free_jamb(pt: tuple[float, float], own_a: tuple[float, float], own_b: tuple[float, float]) -> bool:
            for wa, wb in all_wall_segs:
                if (wa == own_a and wb == own_b) or (wa == own_b and wb == own_a):
                    continue
                if _point_to_segment_dist(pt, wa, wb) <= 3.0:
                    return False
            return True

        seen_gaps: list[tuple[tuple[float, float], float]] = []
        for i, (_, a0, a1, _) in enumerate(standalone_walls):
            la = _dist(a0, a1)
            if la < 8.0:
                continue
            ux, uy = (a1[0] - a0[0]) / la, (a1[1] - a0[1]) / la
            nx, ny = -uy, ux
            for _, b0, b1, _ in standalone_walls[i + 1 :]:
                lb = _dist(b0, b1)
                if lb < 8.0:
                    continue
                vx, vy = (b1[0] - b0[0]) / lb, (b1[1] - b0[1]) / lb
                if abs(ux * vx + uy * vy) < 0.99:
                    continue
                perp = abs((b0[0] - a0[0]) * nx + (b0[1] - a0[1]) * ny)
                if perp > 3.5:
                    continue
                pb0 = (b0[0] - a0[0]) * ux + (b0[1] - a0[1]) * uy
                pb1 = (b1[0] - a0[0]) * ux + (b1[1] - a0[1]) * uy
                lo_b, hi_b = min(pb0, pb1), max(pb0, pb1)
                if lo_b > la:
                    gap = lo_b - la
                    jamb_a = a1
                    jamb_b = b0 if pb0 <= pb1 else b1
                elif 0.0 > hi_b:
                    gap = -hi_b
                    jamb_a = a0
                    jamb_b = b0 if pb0 >= pb1 else b1
                else:
                    continue
                if not (2.0 <= gap <= 160.0):
                    continue
                # Both facing endpoints must be free doorway jambs (not closed 90-deg building corners).
                if not (_is_free_jamb(jamb_a, a0, a1) and _is_free_jamb(jamb_b, b0, b1)):
                    continue
                # Verify no other wall segment bridges the gap.
                mid = (0.5 * (jamb_a[0] + jamb_b[0]), 0.5 * (jamb_a[1] + jamb_b[1]))
                bridged = any(
                    _segments_collinear_overlap(jamb_a, jamb_b, wa, wb, perp_tol=4.0) >= 0.5 * gap
                    for wa, wb in all_wall_segs
                )
                if bridged:
                    continue
                if any(_dist(mid, pm) <= 6.0 for pm, _ in seen_gaps):
                    continue
                seen_gaps.append((mid, gap))
                door_widths.append(round(gap, 2))

    # 11. 4-neighbor BFS from all unblocked exterior border cells.
    visited = [bytearray(gw) for _ in range(gh)]
    q: deque[tuple[int, int]] = deque()
    for gx in range(gw):
        for gy in (0, gh - 1):
            if not blocked[gy][gx] and not visited[gy][gx]:
                visited[gy][gx] = 1
                q.append((gx, gy))
    for gy in range(gh):
        for gx in (0, gw - 1):
            if not blocked[gy][gx] and not visited[gy][gx]:
                visited[gy][gx] = 1
                q.append((gx, gy))

    while q:
        cx, cy = q.popleft()
        if cx > 0 and not blocked[cy][cx - 1] and not visited[cy][cx - 1]:
            visited[cy][cx - 1] = 1
            q.append((cx - 1, cy))
        if cx + 1 < gw and not blocked[cy][cx + 1] and not visited[cy][cx + 1]:
            visited[cy][cx + 1] = 1
            q.append((cx + 1, cy))
        if cy > 0 and not blocked[cy - 1][cx] and not visited[cy - 1][cx]:
            visited[cy - 1][cx] = 1
            q.append((cx, cy - 1))
        if cy + 1 < gh and not blocked[cy + 1][cx] and not visited[cy + 1][cx]:
            visited[cy + 1][cx] = 1
            q.append((cx, cy + 1))

    # 12. Unified room anchors across BOTH closed rooms AND standalone wall-enclosed regions (M2-I1, C01, R1-01).
    anchors: list[tuple[str, float, float, list[float]]] = []
    covered_rooms: set[str] = set()
    outside_room_anchors = 0

    for t in texts:
        tx, ty = t.bbox.cx, t.bbox.cy
        if any(f.bbox.contains_point(tx, ty, tol=1.0) for f in fixtures):
            continue
        # PLAN-D11: confident dimension labels are annotations, never room anchors.
        if t.elem_id in dimension_label_ids:
            continue
        host = next((r for r in rooms if r.bbox.contains_point(tx, ty, tol=-1.0)), None)
        if host is not None:
            covered_rooms.add(host.elem_id)
            anchors.append((t.text.strip(), tx, ty, t.bbox.as_list()))
        elif plan_envelope.contains_point(tx, ty, tol=-4.0):
            outside_room_anchors += 1
            anchors.append((t.text.strip(), tx, ty, t.bbox.as_list()))

    for r in rooms:
        if r.elem_id not in covered_rooms:
            anchors.append((f"room:{r.elem_id}", r.bbox.cx, r.bbox.cy, r.bbox.as_list()))

    # R1-01 zero-anchor guard: when walls exist and zero interior room anchors were found,
    # probe enclosed unvisited interior regions (catching sealed unlabeled standalone rooms)
    # and fail closed with EGRESS_BLOCKED if still zero anchors can be verified.
    if not anchors:
        env_gx0 = max(0, int(math.floor((plan_envelope.x0 - ox) / cell)))
        env_gx1 = min(gw - 1, int(math.ceil((plan_envelope.x1 - ox) / cell)))
        env_gy0 = max(0, int(math.floor((plan_envelope.y0 - oy) / cell)))
        env_gy1 = min(gh - 1, int(math.ceil((plan_envelope.y1 - oy) / cell)))
        seen_enc = [bytearray(gw) for _ in range(gh)]
        cell_area = cell * cell
        enc_idx = 0
        for sy in range(env_gy0, env_gy1 + 1):
            for sx in range(env_gx0, env_gx1 + 1):
                if blocked[sy][sx] or visited[sy][sx] or seen_enc[sy][sx]:
                    continue
                comp_q: deque[tuple[int, int]] = deque([(sx, sy)])
                seen_enc[sy][sx] = 1
                cells_cnt = 0
                sum_x = 0.0
                sum_y = 0.0
                min_x = min_y = float("inf")
                max_x = max_y = float("-inf")
                while comp_q:
                    ux_g, uy_g = comp_q.popleft()
                    px = ox + (ux_g + 0.5) * cell
                    py = oy + (uy_g + 0.5) * cell
                    cells_cnt += 1
                    sum_x += px
                    sum_y += py
                    if px < min_x:
                        min_x = px
                    if px > max_x:
                        max_x = px
                    if py < min_y:
                        min_y = py
                    if py > max_y:
                        max_y = py
                    for dgx, dgy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                        ngx, ngy = ux_g + dgx, uy_g + dgy
                        if (
                            env_gx0 <= ngx <= env_gx1
                            and env_gy0 <= ngy <= env_gy1
                            and not blocked[ngy][ngx]
                            and not visited[ngy][ngx]
                            and not seen_enc[ngy][ngx]
                        ):
                            seen_enc[ngy][ngx] = 1
                            comp_q.append((ngx, ngy))
                if cells_cnt * cell_area >= 200.0:
                    cx_e = sum_x / cells_cnt
                    cy_e = sum_y / cells_cnt
                    anchors.append(
                        (
                            f"room:enclosed_{enc_idx}",
                            cx_e,
                            cy_e,
                            [round(min_x, 2), round(min_y, 2), round(max_x, 2), round(max_y, 2)],
                        )
                    )
                    outside_room_anchors += 1
                    enc_idx += 1

        if not anchors:
            errors.append(
                {
                    "code": "EGRESS_BLOCKED",
                    "severity": "error",
                    "room": "plan",
                    "bbox": plan_envelope.as_list(),
                    "message": (
                        "Plan SVG contains walls but zero verifiable interior room anchors."
                    ),
                }
            )

    for label, ax, ay, abox in anchors:
        agx = max(0, min(gw - 1, int((ax - ox) / cell)))
        agy = max(0, min(gh - 1, int((ay - oy) / cell)))
        if not blocked[agy][agx]:
            reachable = bool(visited[agy][agx])
        else:
            # Only search immediate 1-cell ring if anchor center itself landed on a thin line.
            reachable = False
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    nx_g, ny_g = agx + dx, agy + dy
                    if 0 <= nx_g < gw and 0 <= ny_g < gh and not blocked[ny_g][nx_g] and visited[ny_g][nx_g]:
                        reachable = True
                        break
                if reachable:
                    break
        if not reachable:
            errors.append(
                {
                    "code": "EGRESS_BLOCKED",
                    "severity": "error",
                    "room": label,
                    "bbox": abox,
                    "message": (
                        f"Room anchor `{label}` at ({ax:.1f}, {ay:.1f}) has no unblocked "
                        f"egress path to the exterior."
                    ),
                }
            )

    if min_door_px is not None:
        for dw in door_widths:
            if dw + 1e-6 < min_door_px:
                errors.append(
                    {
                        "code": "DOOR_CLEARANCE",
                        "severity": "error",
                        "measured": dw,
                        "limit": min_door_px,
                        "message": (
                            f"Doorway opening width {dw:.1f}px is below minimum "
                            f"clearance {min_door_px:.1f}px."
                        ),
                    }
                )

    room_count = len(rooms) + outside_room_anchors
    return (errors, door_widths, room_count)


def _visible_box(box: BBox, clip_bbox: BBox | None, vp_box: BBox) -> BBox:
    eff = box.intersect_box(vp_box)
    if clip_bbox is not None:
        eff = eff.intersect_box(clip_bbox)
    return eff


def _detect_wire_frames(
    solid_controls: Sequence[PathItem], texts: Sequence[TextItem]
) -> list[PathItem]:
    """Top-level wireframe screen/modal frames: large, not nested in a larger frame, with content."""
    frames: list[PathItem] = []
    for cand in solid_controls:
        if cand.bbox.area < 12_000.0:
            continue
        # Top-level screen/frame (not strictly inside a larger non-backdrop frame).
        if any(
            other is not cand
            and other.bbox.area >= 12_000.0
            and _is_strict_container(other.bbox, cand.bbox)
            for other in solid_controls
        ):
            continue
        has_content = any(
            other is not cand
            and other.bbox.area < 0.5 * cand.bbox.area
            and cand.bbox.intersection(other.bbox)[2] > 0.0
            and (other.order > cand.order or _is_strict_container(cand.bbox, other.bbox))
            for other in solid_controls
        ) or any(
            t.order > cand.order and cand.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)
            for t in texts
        )
        if has_content:
            frames.append(cand)
    return frames


# Target-only role filter thresholds (WIRE-D09 / WIRE-D11). These never alter global pill/frame checks.
CAPTION_PILL_MAX_H_PX = 26.0
CAPTION_GAP_FONT_RATIO = 1.5
CAPTION_FRAME_TOL_PX = 3.0
CAPTION_TYPO_SIZE_TOL_PX = 0.75
CAPTION_TYPO_SIZE_TOL_FRAC = 0.08
CAPTION_BOLD_COMPARABLE_FRAC = 0.85
CAPTION_CONTROL_PAD_RATIO = 2.0
CAPTION_REF_MAX_H_PX = 72.0
HEADING_RULE_MIN_COVER = 0.8
HEADING_FONT_MARGIN_PX = 0.5


def _texts_wrapped_by_pill(p: PathItem, texts: Sequence[TextItem]) -> list[TextItem]:
    """Texts painted on top of a tight backplate (same tightness rule as edge-label pills)."""
    return [
        t
        for t in texts
        if t.order > p.order
        and p.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)
        and p.bbox.intersection(t.bbox)[2] >= 0.70 * max(1e-6, t.bbox.area)
        and p.bbox.h <= max(24.0, t.effective_font_px * 2.5)
        and p.bbox.w <= t.bbox.w + 40.0
    ]


def _frame_touching_point(
    pt: tuple[float, float], frames: Sequence[PathItem], tol: float
) -> PathItem | None:
    hits = [f for f in frames if f.bbox.contains_point(pt[0], pt[1], tol=tol)]
    return min(hits, key=lambda f: f.bbox.area) if hits else None


def _in_frame_control_typography(
    controls: Sequence[PathItem],
    texts: Sequence[TextItem],
    frames: Sequence[PathItem],
) -> list[tuple[float, bool]]:
    """(font px, bold) of the single label of every control-sized box wholly inside a frame."""
    frame_ids = {f.elem_id for f in frames}
    seen: set[str] = set()
    out: list[tuple[float, bool]] = []
    for c in controls:
        if c.elem_id in seen or c.elem_id in frame_ids or c.is_label_pill:
            continue
        seen.add(c.elem_id)
        if c.bbox.h > CAPTION_REF_MAX_H_PX or c.bbox.h < 8.0:
            continue
        host = next(
            (
                f
                for f in frames
                if _bbox_contains(f.bbox, c.bbox, tol=CLIP_TOLERANCE_PX)
                and c.bbox.area < 0.5 * f.bbox.area
            ),
            None,
        )
        if host is None:
            continue
        inner = [
            t
            for t in texts
            if t.order > c.order and c.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)
        ]
        if len(inner) != 1:
            continue
        out.append((max(1.0, inner[0].effective_font_px), bool(inner[0].is_bold)))
    return out


def _caption_looks_like_control(
    pill: PathItem,
    cap: TextItem,
    frames: Sequence[PathItem],
    ref_typo: Sequence[tuple[float, bool]],
) -> bool:
    """True when a geometric caption candidate is visually indistinguishable from a real control.

    Relative typography and placement within the drawing: the caption's label matches (or, when
    bold, is comparable to) the label typography of an in-frame control, or a control-like padded
    backplate sits flush against a frame edge. Such occurrences stay ambiguous and remain checked.
    """
    font = max(1.0, cap.effective_font_px)
    bold = bool(cap.is_bold)
    for r_font, r_bold in ref_typo:
        tol = max(CAPTION_TYPO_SIZE_TOL_PX, CAPTION_TYPO_SIZE_TOL_FRAC * r_font)
        if r_bold == bold and abs(r_font - font) <= tol:
            return True
        if bold and r_bold and font >= CAPTION_BOLD_COMPARABLE_FRAC * r_font:
            return True
    if pill.bbox.h >= CAPTION_CONTROL_PAD_RATIO * font:
        for f in frames:
            fb, pb = f.bbox, pill.bbox
            if pb.y1 < fb.y0 - CAPTION_FRAME_TOL_PX or pb.y0 > fb.y1 + CAPTION_FRAME_TOL_PX:
                continue
            if pb.x1 < fb.x0 - CAPTION_FRAME_TOL_PX or pb.x0 > fb.x1 + CAPTION_FRAME_TOL_PX:
                continue
            # Flush: an edge of the backplate lies on (within tolerance of) a frame edge.
            edges = (
                abs(pb.x0 - fb.x1), abs(pb.x1 - fb.x0), abs(pb.x0 - fb.x0), abs(pb.x1 - fb.x1),
                abs(pb.y0 - fb.y1), abs(pb.y1 - fb.y0), abs(pb.y0 - fb.y0), abs(pb.y1 - fb.y1),
            )
            if min(edges) <= CAPTION_FRAME_TOL_PX:
                return True
    return False


def _identify_connector_caption_pills(
    candidates: Sequence[PathItem],
    texts: Sequence[TextItem],
    open_stroked: Sequence[PathItem],
    frames: Sequence[PathItem],
    controls: Sequence[PathItem] = (),
) -> tuple[set[str], set[str]]:
    """Target-only classification of inter-frame connector caption pills (WIRE-D11).

    Combined geometric evidence, all required:
    * an unoutlined, tight text backplate (no visible stroke, short, wrapping its text);
    * not wholly inside any single frame (it sits between frames or straddles one);
    * an EARLIER open connector whose two ends land in/on two DIFFERENT frames, with a segment
      onto which the backplate's centre projects inside the segment span, at a normal gap from
      the painted stroke edge no larger than a font-scaled distance;
    * caption styling distinct from the drawing's own in-frame controls (see
      `_caption_looks_like_control`): a same-typography or flush, control-padded occurrence is a
      possible real control and is never excluded.

    Returns (pill element ids, caption text element ids). Anything less certain keeps checking active.
    """
    pill_ids: set[str] = set()
    text_ids: set[str] = set()
    if len(frames) < 2:
        return pill_ids, text_ids
    ref_typo = _in_frame_control_typography(controls, texts, frames)
    for p in candidates:
        if p.has_visible_stroke or p.bbox.h > CAPTION_PILL_MAX_H_PX or not p.has_visible_fill:
            continue
        wrapped = _texts_wrapped_by_pill(p, texts)
        if len(wrapped) != 1:
            continue
        cap = wrapped[0]
        if any(_bbox_contains(f.bbox, p.bbox, tol=CLIP_TOLERANCE_PX) for f in frames):
            continue
        if _caption_looks_like_control(p, cap, frames, ref_typo):
            continue
        font_px = max(1.0, cap.effective_font_px)
        max_gap = CAPTION_GAP_FONT_RATIO * font_px
        cx, cy = p.bbox.cx, p.bbox.cy
        matched = False
        for c in open_stroked:
            if c.order >= p.order:
                continue
            half_sw = 0.5 * c.stroke_width
            for sp in c.open_subpaths:
                pts = sp.points
                if len(pts) < 2:
                    continue
                f_a = _frame_touching_point(pts[0], frames, CAPTION_FRAME_TOL_PX)
                f_b = _frame_touching_point(pts[-1], frames, CAPTION_FRAME_TOL_PX)
                if f_a is None or f_b is None or f_a is f_b:
                    continue
                for seg_idx, ((ax, ay), (bx, by)) in enumerate(sp.segments):
                    vx, vy = bx - ax, by - ay
                    seg_len2 = vx * vx + vy * vy
                    if seg_len2 < 1e-6:
                        continue
                    t_proj = ((cx - ax) * vx + (cy - ay) * vy) / seg_len2
                    t_min = -1e-6 if seg_idx > 0 else 1e-6
                    t_max = 1.0 + 1e-6 if seg_idx + 1 < len(sp.segments) else 1.0 - 1e-6
                    if not (t_min <= t_proj <= t_max):
                        continue
                    gap = _segment_to_bbox_dist((ax, ay), (bx, by), p.bbox) - half_sw
                    if gap <= max_gap:
                        matched = True
                        break
                if matched:
                    break
            if matched:
                break
        if matched:
            pill_ids.add(p.elem_id)
            text_ids.add(cap.elem_id)
    return pill_ids, text_ids


def _identify_static_underlined_headings(
    leaf_boxes: Sequence[PathItem],
    texts: Sequence[TextItem],
    open_stroked: Sequence[PathItem],
    frames: Sequence[PathItem],
) -> set[str]:
    """Unscoped-only classification of static underlined headings (WIRE-D09).

    Combined evidence, all required: (1) a SEPARATE straight horizontal rule painted after the box
    along its bottom edge covering most of its width; (2) heading typography - one bold line whose
    font is larger than every sibling control's text; (3) sibling control context - at least one
    other text-bearing leaf in the same frame that has no such rule.
    """

    def _box_texts(box: PathItem) -> list[TextItem]:
        return [
            t
            for t in texts
            if t.order > box.order and box.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0)
        ]

    def _has_bottom_rule(box: PathItem) -> bool:
        tol = max(2.0, box.stroke_width if box.has_visible_stroke else 0.0)
        for r in open_stroked:
            if r.order <= box.order:
                continue
            ops = r.open_subpaths
            if len(ops) != 1 or len(ops[0].points) != 2 or r.is_dashed:
                continue
            (ax, ay), (bx, by) = ops[0].points
            if abs(ay - by) > 1.0:
                continue
            y = 0.5 * (ay + by)
            if abs(y - box.bbox.y1) > tol + 0.5 * r.stroke_width:
                continue
            cover = min(max(ax, bx), box.bbox.x1) - max(min(ax, bx), box.bbox.x0)
            if cover >= HEADING_RULE_MIN_COVER * box.bbox.w and max(abs(bx - ax), 1e-6) <= box.bbox.w + 4.0:
                return True
        return False

    def _frame_of(box: PathItem) -> PathItem | None:
        hits = [f for f in frames if f is not box and _bbox_contains(f.bbox, box.bbox, tol=CLIP_TOLERANCE_PX)]
        return min(hits, key=lambda f: f.bbox.area) if hits else None

    info: dict[str, tuple[list[TextItem], bool, PathItem | None]] = {}
    for box in leaf_boxes:
        bt = _box_texts(box)
        if bt:
            info[box.elem_id] = (bt, _has_bottom_rule(box), _frame_of(box))

    headings: set[str] = set()
    for box in leaf_boxes:
        if box.elem_id not in info:
            continue
        bt, ruled, frame = info[box.elem_id]
        if not ruled or len(bt) != 1:
            continue
        head = bt[0]
        if len(head.runs) > 1 and len({r.chunk_index for r in head.runs}) > 1:
            continue  # multi-line text is not heading typography
        if not head.is_bold:
            continue
        siblings = [
            (b_texts, b_ruled)
            for other in leaf_boxes
            if other is not box and other.elem_id in info
            for (b_texts, b_ruled, b_frame) in [info[other.elem_id]]
            if b_frame is frame
        ]
        controls = [b_texts for b_texts, b_ruled in siblings if not b_ruled]
        if not controls:
            continue
        sib_font = max(t.effective_font_px for b_texts in controls for t in b_texts)
        if head.min_font_px <= sib_font + HEADING_FONT_MARGIN_PX:
            continue
        headings.add(box.elem_id)
    return headings


def _check_wire_targets_and_frames(
    filled_shapes: Sequence[PathItem],
    closed_stroked_boxes: Sequence[PathItem],
    peer_boxes: Sequence[PathItem],
    texts: Sequence[TextItem],
    vp_w: float,
    vp_h: float,
    min_target_px: float | None,
    target_labels: Sequence[str],
    pack: str,
    open_stroked: Sequence[PathItem] = (),
) -> list[dict]:
    """Checks `wire` `TARGET_SIZE` (filled + outlined clipped leaves) and screen-frame `CLIPPING`."""
    errors: list[dict] = []
    vp_box = BBox(0.0, 0.0, vp_w, vp_h)

    solid_controls = [
        p
        for p in (list(peer_boxes) + list(closed_stroked_boxes))
        if not p.is_label_pill
    ]

    # 1. Wire screen-frame containment clipping (P2-9): detect filled OR stroke-only frames
    #    and flag controls or text extending > 1.5px outside their enclosing frame.
    frames: list[PathItem] = _detect_wire_frames(solid_controls, texts) if pack == "wire" else []
    if pack == "wire":
        frame_ids = {f.elem_id for f in frames}
        label_pills = [p for p in filled_shapes if p.is_label_pill]
        for frame in frames:
            for ctrl in solid_controls:
                if ctrl.elem_id in frame_ids or ctrl.bbox.area >= 0.5 * frame.bbox.area:
                    continue
                iw, ih, _ = ctrl.bbox.intersection(frame.bbox)
                if iw <= CLIP_TOLERANCE_PX or ih <= CLIP_TOLERANCE_PX:
                    continue
                overhang = max(
                    0.0,
                    frame.bbox.x0 - ctrl.bbox.x0,
                    frame.bbox.y0 - ctrl.bbox.y0,
                    ctrl.bbox.x1 - frame.bbox.x1,
                    ctrl.bbox.y1 - frame.bbox.y1,
                )
                if overhang > CLIP_TOLERANCE_PX:
                    errors.append(
                        {
                            "code": "CLIPPING",
                            "severity": "error",
                            "element_id": ctrl.elem_id,
                            "frame_id": frame.elem_id,
                            "bbox": ctrl.bbox.as_list(),
                            "frame_bbox": frame.bbox.as_list(),
                            "measured": round(overhang, 2),
                            "limit": CLIP_TOLERANCE_PX,
                            "message": (
                                f"Wireframe control `{ctrl.elem_id}` extends {overhang:.2f}px "
                                f"outside enclosing screen frame `{frame.elem_id}`."
                            ),
                        }
                    )

            for t in texts:
                if t.order <= frame.order:
                    continue
                # Skip edge labels (wrapped by an edge-label pill on an inter-screen connector).
                if any(pill.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=2.0) for pill in label_pills):
                    continue
                iw, ih, _ = t.bbox.intersection(frame.bbox)
                if iw <= CLIP_TOLERANCE_PX or ih <= CLIP_TOLERANCE_PX:
                    continue
                overhang = max(
                    0.0,
                    frame.bbox.x0 - t.bbox.x0,
                    frame.bbox.y0 - t.bbox.y0,
                    t.bbox.x1 - frame.bbox.x1,
                    t.bbox.y1 - frame.bbox.y1,
                )
                if overhang > CLIP_TOLERANCE_PX:
                    # Skip if text is enclosed by a different frame cleanly.
                    in_other_frame = any(
                        of is not frame and _bbox_contains(of.bbox, t.bbox, tol=CLIP_TOLERANCE_PX)
                        for of in frames
                    )
                    if not in_other_frame:
                        errors.append(
                            {
                                "code": "CLIPPING",
                                "severity": "error",
                                "element_id": t.elem_id,
                                "frame_id": frame.elem_id,
                                "text": t.text.strip(),
                                "bbox": t.bbox.as_list(),
                                "frame_bbox": frame.bbox.as_list(),
                                "measured": round(overhang, 2),
                                "limit": CLIP_TOLERANCE_PX,
                                "message": (
                                    f"Wireframe text `{t.text.strip()}` extends {overhang:.2f}px "
                                    f"outside enclosing screen frame `{frame.elem_id}`."
                                ),
                            }
                        )

    # 2. TARGET_SIZE check (filled + outlined leaf discovery, clipped effective dimensions).
    if min_target_px is None and not target_labels:
        return errors

    min_t = min_target_px if min_target_px is not None else 44.0
    # Target-only role filter: confidently identified inter-frame connector captions are excluded
    # from BOTH scoped matching and unscoped leaf selection (never from frame/clipping/peer checks).
    caption_pill_ids, caption_text_ids = _identify_connector_caption_pills(
        [p for p in filled_shapes if not p.is_label_pill],
        texts,
        open_stroked,
        frames,
        list(solid_controls) + list(filled_shapes),
    )
    control_pool = [
        p
        for p in (list(filled_shapes) + list(closed_stroked_boxes))
        if (not p.is_label_pill)
        and p.elem_id not in caption_pill_ids
        and max(p.bbox.w, p.bbox.h) >= 8.0
    ]

    if target_labels:
        for lbl in target_labels:
            clean_lbl = re.sub(r"\s+", " ", lbl).strip()
            if not clean_lbl:
                continue
            matched = [
                t
                for t in texts
                if t.elem_id not in caption_text_ids
                and _term_matches(
                    clean_lbl,
                    re.sub(r"\s+", " ", _visible_text_for_item(t)).strip(),
                )
            ]
            if not matched:
                errors.append(
                    {
                        "code": "TARGET_SIZE",
                        "severity": "error",
                        "target": clean_lbl,
                        "measured": 0.0,
                        "limit": min_t,
                        "message": f"Target label `{clean_lbl}` was not found in wireframe SVG.",
                    }
                )
                continue
            for t in matched:
                enclosing = [
                    s
                    for s in control_pool
                    if s.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=2.0)
                ]
                if not enclosing:
                    vis_t = _visible_box(t.bbox, t.clip_bbox, vp_box)
                    dim = min(vis_t.w, vis_t.h)
                    if dim + 1e-6 < min_t:
                        errors.append(
                            {
                                "code": "TARGET_SIZE",
                                "severity": "error",
                                "target": clean_lbl,
                                "element_id": t.elem_id,
                                "bbox": t.bbox.as_list(),
                                "measured": round(dim, 2),
                                "limit": min_t,
                                "message": (
                                    f"Target `{clean_lbl}` has no enclosing control box and measures "
                                    f"{dim:.1f}px (< {min_t:.1f}px)."
                                ),
                            }
                        )
                    continue
                enclosing.sort(key=lambda s: s.bbox.area)
                ctrl = enclosing[0]
                # P3-6: If smallest enclosing shape is a fill-only inner decorative badge
                # inside a button-sized stroked parent control with no other leaf siblings,
                # select the outer button control.
                if (not ctrl.has_visible_stroke) and len(enclosing) > 1:
                    parent = enclosing[1]
                    if (
                        parent.has_visible_stroke
                        and parent.bbox.h <= 72.0
                        and parent.bbox.area <= 30_000.0
                        and _is_strict_container(parent.bbox, ctrl.bbox)
                    ):
                        other_children = [
                            s
                            for s in solid_controls
                            if s is not parent
                            and s is not ctrl
                            and _is_strict_container(parent.bbox, s.bbox)
                        ]
                        if not other_children:
                            ctrl = parent

                vis_ctrl = _visible_box(ctrl.bbox, ctrl.clip_bbox, vp_box)
                dim = min(vis_ctrl.w, vis_ctrl.h)
                if dim + 1e-6 < min_t:
                    errors.append(
                        {
                            "code": "TARGET_SIZE",
                            "severity": "error",
                            "target": clean_lbl,
                            "element_id": ctrl.elem_id,
                            "bbox": vis_ctrl.as_list(),
                            "measured": round(dim, 2),
                            "limit": min_t,
                            "message": (
                                f"Target `{clean_lbl}` control `{ctrl.elem_id}` measures "
                                f"{vis_ctrl.w:.1f}x{vis_ctrl.h:.1f}px "
                                f"(min {dim:.1f}px < {min_t:.1f}px)."
                            ),
                        }
                    )
    else:
        # Leaf mode across BOTH filled AND stroke-only controls (C09 / P2-3).
        leaf_pool = [p for p in solid_controls if p.elem_id not in caption_pill_ids]
        leaf_boxes = [
            box
            for box in leaf_pool
            if not any(
                other is not box and _is_strict_container(box.bbox, other.bbox)
                for other in solid_controls
            )
        ]
        heading_ids = _identify_static_underlined_headings(leaf_boxes, texts, open_stroked, frames)
        for box in leaf_boxes:
            if box.elem_id in heading_ids:
                continue
            has_text = any(
                box.bbox.contains_point(t.bbox.cx, t.bbox.cy, tol=1.0) for t in texts
            )
            if not has_text:
                continue
            vis_box = _visible_box(box.bbox, box.clip_bbox, vp_box)
            dim = min(vis_box.w, vis_box.h)
            if dim + 1e-6 < min_t:
                errors.append(
                    {
                        "code": "TARGET_SIZE",
                        "severity": "error",
                        "element_id": box.elem_id,
                        "bbox": vis_box.as_list(),
                        "measured": round(dim, 2),
                        "limit": min_t,
                        "message": (
                            f"Interactive control `{box.elem_id}` measures "
                            f"{vis_box.w:.1f}x{vis_box.h:.1f}px "
                            f"(min {dim:.1f}px < {min_t:.1f}px)."
                        ),
                    }
                )

    return errors


def _has_cad2d_part_geometry(
    non_backdrop_paths: Sequence[PathItem],
    texts: Sequence[TextItem],
) -> bool:
    """Distinguishes real CAD part geometry (closed/curved/2D open projections) from isolated annotations."""
    if not non_backdrop_paths:
        return False

    # Identify tiny arrowheads / tick fills (< 14px max dim).
    arrow_paths = [
        p
        for p in non_backdrop_paths
        if p.has_visible_fill and max(p.bbox.w, p.bbox.h) <= 14.0
    ]
    arrow_ids = {p.elem_id for p in arrow_paths}

    # Identify candidate single-segment straight dimension lines (adjacent to numeric text or arrows).
    dim_lines: list[tuple[PathItem, tuple[float, float], tuple[float, float]]] = []
    dim_ids: set[str] = set()
    for p in non_backdrop_paths:
        if p.has_closed_area or p.has_curves or p.elem_id in arrow_ids:
            continue
        ops = p.open_subpaths
        if len(ops) != 1 or len(ops[0].segments) != 1:
            continue
        a, b = ops[0].segments[0]
        if _dist(a, b) < 8.0:
            continue
        near_dim_text = any(
            any(ch.isdigit() for ch in t.text)
            and _point_to_segment_dist((t.bbox.cx, t.bbox.cy), a, b) <= 18.0
            for t in texts
        )
        touches_arrow = any(
            _point_to_bbox_dist(a, ap.bbox) <= 5.0 or _point_to_bbox_dist(b, ap.bbox) <= 5.0
            for ap in arrow_paths
        )
        if near_dim_text or touches_arrow:
            dim_lines.append((p, a, b))
            dim_ids.add(p.elem_id)

    # Identify witness/extension lines perpendicular to a dimension line endpoint.
    witness_ids: set[str] = set()
    for p in non_backdrop_paths:
        if p.has_closed_area or p.has_curves or p.elem_id in arrow_ids or p.elem_id in dim_ids:
            continue
        ops = p.open_subpaths
        if len(ops) != 1 or len(ops[0].segments) != 1:
            continue
        sa, sb = ops[0].segments[0]
        sl = _dist(sa, sb)
        if sl < 4.0:
            continue
        sux, suy = (sb[0] - sa[0]) / sl, (sb[1] - sa[1]) / sl
        for _, da, db in dim_lines:
            dl = _dist(da, db)
            if dl < 1e-6:
                continue
            dux, duy = (db[0] - da[0]) / dl, (db[1] - da[1]) / dl
            if abs(sux * dux + suy * duy) <= 0.15 and (
                _point_to_segment_dist(da, sa, sb) <= 6.0
                or _point_to_segment_dist(db, sa, sb) <= 6.0
            ):
                witness_ids.add(p.elem_id)
                break

    part_paths = [
        p
        for p in non_backdrop_paths
        if p.elem_id not in arrow_ids
        and p.elem_id not in dim_ids
        and p.elem_id not in witness_ids
    ]
    if not part_paths:
        return False

    # 1. Any closed contour (polygon, rect, circle, cubic teardrop loop) with area >= 25.
    if any(p.has_closed_area and p.bbox.area >= 25.0 for p in part_paths):
        return True
    # 2. Any curved open profile/arc with length >= 15.
    if any(p.has_curves and p.total_length >= 15.0 for p in part_paths):
        return True
    # 3. Any multi-segment open path forming a 2D shape (w >= 8 and h >= 8).
    for p in part_paths:
        for sp in p.open_subpaths:
            if len(sp.segments) >= 2 and sp.bbox.w >= 8.0 and sp.bbox.h >= 8.0:
                return True
    # 4. Two or more connected non-annotation straight segments forming a 2D orthographic projection.
    open_segs = [
        (a, b) for p in part_paths for sp in p.open_subpaths for a, b in sp.segments if _dist(a, b) >= 6.0
    ]
    if len(open_segs) >= 2:
        xs = [pt[0] for a, b in open_segs for pt in (a, b)]
        ys = [pt[1] for a, b in open_segs for pt in (a, b)]
        if (max(xs) - min(xs)) >= 10.0 and (max(ys) - min(ys)) >= 10.0:
            for i, (a0, a1) in enumerate(open_segs):
                for b0, b1 in open_segs[i + 1 :]:
                    if min(
                        _dist(a0, b0), _dist(a0, b1), _dist(a1, b0), _dist(a1, b1)
                    ) <= 3.0:
                        return True
    return False


def _visible_text_for_item(t: TextItem) -> str:
    """Joins visible runs within each chunk directly, separating distinct positioned chunks with spaces."""
    by_chunk: dict[int, list[str]] = {}
    for r in t.runs:
        if r.is_visible:
            by_chunk.setdefault(r.chunk_index, []).append(r.text)
    chunk_strs = ["".join(by_chunk[cid]).strip() for cid in sorted(by_chunk)]
    return " ".join(s for s in chunk_strs if s)


def _term_matches(term: str, haystack: str) -> bool:
    """Case-insensitive token-boundary match (`(?<![A-Za-z0-9_.])` / `(?![A-Za-z0-9_.])` on word ends)."""
    clean = re.sub(r"\s+", " ", term).strip()
    if not clean:
        return True
    escaped = re.escape(clean)
    prefix = r"(?<![A-Za-z0-9_.])" if re.match(r"^[A-Za-z0-9_.]", clean) else ""
    suffix = r"(?![A-Za-z0-9_.])" if re.search(r"[A-Za-z0-9_.]$", clean) else ""
    return re.search(prefix + escaped + suffix, haystack, flags=re.IGNORECASE) is not None


def _sanitize_json(obj: Any) -> tuple[Any, bool]:
    """Replaces non-finite floats with `None` so `json.dumps(..., allow_nan=False)` never fails."""
    replaced = False
    if isinstance(obj, float):
        if not math.isfinite(obj):
            return (None, True)
        return (obj, False)
    if isinstance(obj, dict):
        out_d: dict[Any, Any] = {}
        for k, v in obj.items():
            sv, r = _sanitize_json(v)
            out_d[k] = sv
            replaced = replaced or r
        return (out_d, replaced)
    if isinstance(obj, list):
        out_l: list[Any] = []
        for v in obj:
            sv, r = _sanitize_json(v)
            out_l.append(sv)
            replaced = replaced or r
        return (out_l, replaced)
    return (obj, False)


def _validate_numeric_params(
    *,
    min_font_px: float,
    min_elements: int,
    max_crossings: int | None,
    min_target_px: float | None,
    min_door_px: float | None,
    zoom: float | None,
) -> None:
    if isinstance(min_font_px, bool) or not isinstance(min_font_px, (int, float)) or not math.isfinite(min_font_px) or min_font_px < 0.0:
        raise ValueError(f"min_font_px must be a finite non-negative number, got {min_font_px!r}")
    if isinstance(min_elements, bool) or not isinstance(min_elements, int) or min_elements < 0:
        raise ValueError(f"min_elements must be a non-negative integer, got {min_elements!r}")
    if max_crossings is not None and (
        isinstance(max_crossings, bool) or not isinstance(max_crossings, int) or max_crossings < 0
    ):
        raise ValueError(f"max_crossings must be a non-negative integer, got {max_crossings!r}")
    if min_target_px is not None and (
        isinstance(min_target_px, bool)
        or not isinstance(min_target_px, (int, float))
        or not math.isfinite(min_target_px)
        or min_target_px <= 0.0
    ):
        raise ValueError(f"min_target_px must be a finite positive number, got {min_target_px!r}")
    if min_door_px is not None and (
        isinstance(min_door_px, bool)
        or not isinstance(min_door_px, (int, float))
        or not math.isfinite(min_door_px)
        or min_door_px <= 0.0
    ):
        raise ValueError(f"min_door_px must be a finite positive number, got {min_door_px!r}")
    if zoom is not None and (
        isinstance(zoom, bool)
        or not isinstance(zoom, (int, float))
        or not math.isfinite(zoom)
        or zoom <= 0.0
    ):
        raise ValueError(f"zoom must be a finite positive number, got {zoom!r}")


def _make_error_verdict(
    svg_path: Path,
    pack: str,
    code: str,
    message: str,
    vp_w: float = 0.0,
    vp_h: float = 0.0,
    font_set_hash: str | None = None,
    contrast_zoom: float | None = None,
) -> dict:
    return {
        "ok": False,
        "path": str(svg_path),
        "pack": pack,
        "viewport": {"width": round(vp_w, 2), "height": round(vp_h, 2)},
        "metrics": {
            "element_count": 0,
            "text_count": 0,
            "path_count": 0,
            "peer_box_count": 0,
            "connector_count": 0,
            "crossings": 0,
            "door_widths_px": [],
            "room_count": 0,
            "min_font_px_observed": None,
            "min_contrast_ratio": None,
            "canvas_bg_rgb": [255, 255, 255],
            "font_set_hash": font_set_hash,
            "contrast_zoom": round(contrast_zoom, 4) if contrast_zoom is not None else None,
        },
        "errors": [{"code": code, "severity": "error", "message": message}],
        "warnings": [],
    }


def grade_svg(
    svg_path: Path | str,
    *,
    pack: str = "figure",
    required_terms: Sequence[str] = (),
    min_font_px: float = 8.0,
    min_elements: int = 1,
    max_crossings: int | None = None,
    min_target_px: float | None = None,
    target_labels: Sequence[str] = (),
    check_pixels: bool = True,
    check_plan_egress: bool = False,
    min_door_px: float | None = None,
    fonts_dir: Path | str | None = None,
    zoom: float | None = None,
    skip_system_fonts: bool = False,
) -> dict:
    """Independently grades an SVG artifact via `usvg` + `resvg`."""
    if pack not in VALID_PACKS:
        raise ValueError(f"Unsupported pack `{pack}`; expected one of {VALID_PACKS}")

    _validate_numeric_params(
        min_font_px=min_font_px,
        min_elements=min_elements,
        max_crossings=max_crossings,
        min_target_px=min_target_px,
        min_door_px=min_door_px,
        zoom=zoom,
    )

    path = Path(svg_path)
    if not path.is_file():
        raise FileNotFoundError(f"SVG file not found: {path}")

    if shutil.which("usvg") is None:
        raise RuntimeError("Required external tool `usvg` not found in PATH.")
    if shutil.which("resvg") is None:
        raise RuntimeError("Required external tool `resvg` not found in PATH.")

    resolved_fonts, font_set_hash = _resolve_fonts_dir(fonts_dir)

    try:
        raw_text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return _make_error_verdict(
            path, pack, "INVALID_SVG", f"Invalid UTF-8 SVG: {exc}", font_set_hash=font_set_hash
        )

    xml_ok, xml_err = _validate_raw_svg(raw_text)
    if not xml_ok:
        return _make_error_verdict(
            path,
            pack,
            "INVALID_SVG",
            xml_err or "Invalid SVG XML.",
            font_set_hash=font_set_hash,
        )

    font_args = _build_font_args(
        resolved_fonts,
        font_set_hash,
        skip_system_fonts=skip_system_fonts,
    )

    with tempfile.TemporaryDirectory(prefix="sculta_svg_oracle_") as tmpdir:
        tmp = Path(tmpdir)
        in_copy = tmp / "input.svg"
        simp_svg = tmp / "simplified.svg"
        inst_svg = tmp / "instrumented.svg"
        out_png = tmp / "rendered.png"
        in_copy.write_text(raw_text, encoding="utf-8")

        # Stage 1: Simplify via stock `usvg --preserve-text`.
        usvg_proc = _run_subprocess(
            ["usvg", "--preserve-text", "--indent", "0", *font_args, str(in_copy), str(simp_svg)]
        )
        if usvg_proc.returncode != 0 or not simp_svg.is_file():
            return _make_error_verdict(
                path,
                pack,
                "INVALID_SVG",
                f"usvg failed (exit {usvg_proc.returncode}): {usvg_proc.stderr.strip()}",
                font_set_hash=font_set_hash,
            )

        try:
            ET.register_namespace("", "http://www.w3.org/2000/svg")
            simp_root = ET.fromstring(simp_svg.read_text(encoding="utf-8"))
        except ET.ParseError as exc:
            return _make_error_verdict(
                path,
                pack,
                "INVALID_SVG",
                f"Failed to parse usvg output: {exc}",
                font_set_hash=font_set_hash,
            )

        vp_w = _parse_length_px(simp_root.attrib.get("width")) or 0.0
        vp_h = _parse_length_px(simp_root.attrib.get("height")) or 0.0
        if vp_w <= 0.0 or vp_h <= 0.0:
            return _make_error_verdict(
                path,
                pack,
                "INVALID_SVG",
                f"Simplified SVG has non-positive viewport ({vp_w}x{vp_h}).",
                vp_w,
                vp_h,
                font_set_hash=font_set_hash,
            )

        contrast_zoom = (
            float(zoom)
            if zoom is not None
            else min(
                DEFAULT_CONTRAST_MAX_ZOOM,
                DEFAULT_CONTRAST_MAX_DIM / max(vp_w, vp_h, 1.0),
            )
        )

        # Stage 2: Painter's-order instrumentation.
        raw_paths, raw_texts = _instrument_and_extract(simp_root)
        ET.ElementTree(simp_root).write(inst_svg, encoding="unicode")

        # Stage 3: Exact rendered bboxes via `resvg --query-all`.
        query_proc = _run_subprocess(
            ["resvg", "--quiet", "--query-all", *font_args, str(inst_svg)]
        )
        if query_proc.returncode != 0:
            return _make_error_verdict(
                path,
                pack,
                "INVALID_SVG",
                f"resvg --query-all failed (exit {query_proc.returncode}): {query_proc.stderr.strip()}",
                vp_w,
                vp_h,
                font_set_hash=font_set_hash,
                contrast_zoom=contrast_zoom,
            )
        query_boxes = _parse_query_all(query_proc.stdout)

        # Stage 3b: Per-chunk / per-run text bboxes when multi-chunk or multi-style runs exist.
        texts = _build_text_runs(raw_texts, query_boxes, vp_w, vp_h, font_args, tmp)

        # Stage 4: Optional supersampled PNG rasterization via `resvg --zoom`.
        rendered_img: RgbImage | None = None
        if check_pixels:
            png_proc = _run_subprocess(
                [
                    "resvg",
                    "--quiet",
                    "--zoom",
                    f"{contrast_zoom:.6g}",
                    *font_args,
                    str(inst_svg),
                    str(out_png),
                ]
            )
            if png_proc.returncode != 0 or not out_png.is_file():
                return _make_error_verdict(
                    path,
                    pack,
                    "INVALID_SVG",
                    f"resvg rasterization failed (exit {png_proc.returncode}): {png_proc.stderr.strip()}",
                    vp_w,
                    vp_h,
                    font_set_hash=font_set_hash,
                    contrast_zoom=contrast_zoom,
                )
            try:
                rendered_img = _decode_png_rgb_fast(out_png.read_bytes())
            except ValueError as exc:
                return _make_error_verdict(
                    path,
                    pack,
                    "INVALID_SVG",
                    f"Failed to decode resvg PNG: {exc}",
                    vp_w,
                    vp_h,
                    font_set_hash=font_set_hash,
                    contrast_zoom=contrast_zoom,
                )

        # Assemble PathItem objects with exact resvg bboxes.
        paths: list[PathItem] = []
        for rp in raw_paths:
            bbox = query_boxes.get(rp["elem_id"]) or _bbox_from_subpaths(rp["subpaths"])
            paths.append(
                PathItem(
                    elem_id=rp["elem_id"],
                    order=rp["order"],
                    parent_group_id=rp["parent_group_id"],
                    bbox=bbox,
                    clip_bbox=rp["clip_bbox"],
                    subpaths=rp["subpaths"],
                    has_curves=rp["has_curves"],
                    fill_raw=rp["fill_raw"],
                    fill_rgb=rp["fill_rgb"],
                    fill_is_pattern=rp["fill_is_pattern"],
                    fill_opacity=rp["fill_opacity"],
                    fill_rule=rp["fill_rule"],
                    stroke_raw=rp["stroke_raw"],
                    stroke_rgb=rp["stroke_rgb"],
                    stroke_opacity=rp["stroke_opacity"],
                    stroke_width=rp["stroke_width"],
                    is_dashed=rp["is_dashed"],
                    dash_array=rp["dash_array"],
                    dash_offset=rp["dash_offset"],
                    opacity=rp["opacity"],
                    active_masks=rp["active_masks"],
                    has_mask=rp["has_mask"],
                    has_clip=rp["has_clip"],
                    has_filter=rp["has_filter"],
                )
            )

        (
            canvas_bg_rgb,
            filled_shapes,
            closed_stroked_boxes,
            peer_boxes,
            opaque_backdrops,
            open_stroked,
        ) = _classify_elements(paths, texts, vp_w, vp_h)

        non_backdrop_paths = [p for p in paths if not p.is_backdrop]
        element_count = len(non_backdrop_paths) + len(texts)
        dimension_assemblies = _detect_dimension_assemblies(
            non_backdrop_paths, texts, canvas_bg_rgb
        )
        dimension_label_ids = {
            d.label_text_id for d in dimension_assemblies if d.label_text_id is not None
        }

        errors: list[dict] = []
        warnings: list[dict] = []

        # 1. EMPTY_DOCUMENT check.
        if element_count < min_elements:
            errors.append(
                {
                    "code": "EMPTY_DOCUMENT",
                    "severity": "error",
                    "measured": element_count,
                    "limit": min_elements,
                    "message": (
                        f"SVG contains {element_count} visible non-backdrop elements "
                        f"(< required min_elements={min_elements})."
                    ),
                }
            )

        if pack == "cad2d":
            if not _has_cad2d_part_geometry(non_backdrop_paths, texts):
                errors.append(
                    {
                        "code": "EMPTY_DOCUMENT",
                        "severity": "error",
                        "measured": 0,
                        "limit": 1,
                        "message": "CAD 2D SVG contains no non-annotation part geometry.",
                    }
                )

        # 2. CONTRAST & blank PNG check (run before MISSING_TERM so invisible/bg-matched
        #    runs are marked `is_visible=False` and cannot satisfy required_terms — C06).
        min_contrast: float | None = None
        if rendered_img is not None:
            px_errors, min_contrast, is_blank = _check_pixel_contrast_and_blank(
                rendered_img, vp_w, vp_h, texts
            )
            if is_blank:
                if not any(e["code"] == "EMPTY_DOCUMENT" for e in errors):
                    errors.append(
                        {
                            "code": "EMPTY_DOCUMENT",
                            "severity": "error",
                            "message": "Rendered PNG is completely blank/uniform.",
                        }
                    )
            else:
                errors.extend(px_errors)

        # 3. CLIPPING check (viewport + `<clipPath>` / nested `<svg>` + painted stroke expansion).
        vp_box = BBox(0.0, 0.0, vp_w, vp_h)
        for t in texts:
            if t.bbox.w < 0.1 and t.bbox.h < 0.1:
                continue
            eff_bounds = vp_box if t.clip_bbox is None else vp_box.intersect_box(t.clip_bbox)
            overflow = max(
                0.0,
                eff_bounds.x0 - t.bbox.x0,
                eff_bounds.y0 - t.bbox.y0,
                t.bbox.x1 - eff_bounds.x1,
                t.bbox.y1 - eff_bounds.y1,
            )
            if overflow > CLIP_TOLERANCE_PX:
                # Mark runs completely clipped out as invisible for MISSING_TERM.
                for r in t.runs:
                    clipped_r = r.bbox.intersect_box(eff_bounds)
                    if r.bbox.area > 0.0 and clipped_r.area < 0.5 * r.bbox.area:
                        r.is_visible = False
                errors.append(
                    {
                        "code": "CLIPPING",
                        "severity": "error",
                        "element_id": t.elem_id,
                        "text": t.text.strip(),
                        "bbox": t.bbox.as_list(),
                        "measured": round(overflow, 2),
                        "limit": CLIP_TOLERANCE_PX,
                        "message": (
                            f"Text `{t.text.strip()}` extends {overflow:.2f}px outside "
                            f"effective clip/viewport bounds ({eff_bounds.as_list()})."
                        ),
                    }
                )

        for p in non_backdrop_paths:
            if p.bbox.w < 0.1 and p.bbox.h < 0.1:
                continue
            half_sw = 0.5 * p.stroke_width if p.has_visible_stroke else 0.0
            painted = p.bbox.expanded(half_sw)
            eff_bounds = vp_box if p.clip_bbox is None else vp_box.intersect_box(p.clip_bbox)
            overflow = max(
                0.0,
                eff_bounds.x0 - painted.x0,
                eff_bounds.y0 - painted.y0,
                painted.x1 - eff_bounds.x1,
                painted.y1 - eff_bounds.y1,
            )
            if overflow > CLIP_TOLERANCE_PX:
                errors.append(
                    {
                        "code": "CLIPPING",
                        "severity": "error",
                        "element_id": p.elem_id,
                        "bbox": painted.as_list(),
                        "measured": round(overflow, 2),
                        "limit": CLIP_TOLERANCE_PX,
                        "message": (
                            f"Path `{p.elem_id}` painted extent extends {overflow:.2f}px outside "
                            f"effective clip/viewport bounds ({eff_bounds.as_list()})."
                        ),
                    }
                )

        # 4. MISSING_TERM check (token-boundary over visible runs only).
        if required_terms:
            visible_fragments: list[str] = []
            for t in texts:
                vis_str = _visible_text_for_item(t)
                if vis_str:
                    visible_fragments.append(vis_str)
            joined_text = re.sub(r"\s+", " ", " ".join(visible_fragments))
            for term in required_terms:
                clean = re.sub(r"\s+", " ", term).strip()
                if clean and not _term_matches(clean, joined_text):
                    errors.append(
                        {
                            "code": "MISSING_TERM",
                            "severity": "error",
                            "text": clean,
                            "message": f"Required term `{clean}` is missing from visible SVG text.",
                        }
                    )

        # 5. TEXT_OVERLAP check (distinct `<text>` elements + distinct repositioned chunks within one `<text>`).
        for i, a in enumerate(texts):
            if a.bbox.area <= 0.0:
                continue
            for b in texts[i + 1 :]:
                if b.bbox.area <= 0.0:
                    continue
                _, _, inter = a.bbox.intersection(b.bbox)
                if inter < TEXT_OVERLAP_MIN_AREA_PX2:
                    continue
                smaller_area = min(a.bbox.area, b.bbox.area)
                ratio = inter / smaller_area
                if ratio >= TEXT_OVERLAP_MIN_RATIO:
                    errors.append(
                        {
                            "code": "TEXT_OVERLAP",
                            "severity": "error",
                            "elements": [a.elem_id, b.elem_id],
                            "text": f"{a.text.strip()} <-> {b.text.strip()}",
                            "bbox": [
                                round(max(a.bbox.x0, b.bbox.x0), 2),
                                round(max(a.bbox.y0, b.bbox.y0), 2),
                                round(min(a.bbox.x1, b.bbox.x1), 2),
                                round(min(a.bbox.y1, b.bbox.y1), 2),
                            ],
                            "measured": round(inter, 2),
                            "ratio": round(ratio, 3),
                            "message": (
                                f"Text `{a.text.strip()}` and `{b.text.strip()}` overlap "
                                f"({inter:.1f}px^2, {ratio * 100:.1f}% of smaller bbox)."
                            ),
                        }
                    )

        # Intra-`<text>` colliding repositioned `<tspan>` chunks (C06).
        for t in texts:
            if len(t.runs) <= 1:
                continue
            for i, ra in enumerate(t.runs):
                if ra.bbox.area <= 0.0:
                    continue
                for rb in t.runs[i + 1 :]:
                    if rb.chunk_index == ra.chunk_index or rb.bbox.area <= 0.0:
                        continue
                    _, _, inter = ra.bbox.intersection(rb.bbox)
                    if inter < TEXT_OVERLAP_MIN_AREA_PX2:
                        continue
                    smaller_area = min(ra.bbox.area, rb.bbox.area)
                    ratio = inter / smaller_area
                    if ratio >= TEXT_OVERLAP_MIN_RATIO:
                        errors.append(
                            {
                                "code": "TEXT_OVERLAP",
                                "severity": "error",
                                "elements": [ra.run_id, rb.run_id],
                                "text": f"{ra.text.strip()} <-> {rb.text.strip()}",
                                "bbox": [
                                    round(max(ra.bbox.x0, rb.bbox.x0), 2),
                                    round(max(ra.bbox.y0, rb.bbox.y0), 2),
                                    round(min(ra.bbox.x1, rb.bbox.x1), 2),
                                    round(min(ra.bbox.y1, rb.bbox.y1), 2),
                                ],
                                "measured": round(inter, 2),
                                "ratio": round(ratio, 3),
                                "message": (
                                    f"Repositioned spans `{ra.text.strip()}` and `{rb.text.strip()}` "
                                    f"inside `{t.elem_id}` overlap ({inter:.1f}px^2)."
                                ),
                            }
                        )

        # 6. TEXT_ON_LINE check (effective mask/fill-rule/dash + resvg A/B pixel verification).
        errors.extend(
            _check_text_on_line(
                texts,
                open_stroked,
                peer_boxes + closed_stroked_boxes,
                opaque_backdrops,
                peer_boxes + closed_stroked_boxes,
                canvas_bg_rgb,
                pack,
                simp_root=simp_root,
                vp_w=vp_w,
                vp_h=vp_h,
                font_args=font_args,
                tmp=tmp,
                check_pixels=check_pixels,
                dimension_shafts=dimension_assemblies,
            )
        )

        # 7. Plan egress (computed before NODE_OVERLAP so valid filled-rect door breaks and
        #    architectural filled wall bars in `plan` are not flagged as colliding peer cards).
        door_widths: list[float] = []
        room_count = 0
        plan_non_peer_ids: set[str] = set()
        if check_plan_egress or pack == "plan":
            plan_errors, door_widths, room_count = _check_plan_egress_and_doors(
                filled_shapes,
                peer_boxes,
                closed_stroked_boxes,
                open_stroked,
                texts,
                canvas_bg_rgb,
                vp_w,
                vp_h,
                min_door_px,
                out_plan_non_peer_ids=plan_non_peer_ids,
                simp_root=simp_root,
                font_args=font_args,
                tmp=tmp,
                check_pixels=check_pixels,
                dimension_label_ids=dimension_label_ids,
            )
            errors.extend(plan_errors)

        # 8. NODE_OVERLAP & (for `arch`) ZONE_ENCLOSURE check.
        overlap_peer_boxes = (
            [p for p in peer_boxes if p.elem_id not in plan_non_peer_ids]
            if plan_non_peer_ids
            else peer_boxes
        )
        errors.extend(
            _check_node_overlap_and_zones(overlap_peer_boxes, closed_stroked_boxes, texts, pack)
        )

        # 9. FONT_SIZE_FLOOR check (per-run vertical em height).
        min_font_observed: float | None = None
        for t in texts:
            for r in t.runs:
                if not r.text.strip():
                    continue
                if min_font_observed is None or r.font_px < min_font_observed:
                    min_font_observed = r.font_px
                if min_font_px > 0.0 and r.font_px + 1e-6 < min_font_px:
                    errors.append(
                        {
                            "code": "FONT_SIZE_FLOOR",
                            "severity": "error",
                            "element_id": t.elem_id,
                            "run_id": r.run_id,
                            "text": r.text.strip(),
                            "bbox": r.bbox.as_list(),
                            "measured": round(r.font_px, 2),
                            "limit": min_font_px,
                            "message": (
                                f"Text `{r.text.strip()}` resolves to {r.font_px:.2f}px "
                                f"vertical em height (< floor {min_font_px:.2f}px)."
                            ),
                        }
                    )

        # 10. UNCONNECTED check (`figure`, `arch`, `wire`).
        if pack in ("figure", "arch", "wire"):
            errors.extend(
                _check_unconnected(
                    open_stroked,
                    filled_shapes,
                    closed_stroked_boxes,
                    peer_boxes,
                    texts,
                    all_paths=paths,
                )
            )

        # 11. Remaining pack-specific checks (`arch` crossings, `wire` targets/frames).
        crossings = _count_arch_crossings(open_stroked) if pack in ("arch", "figure", "wire") else 0
        if pack == "arch" and max_crossings is not None and crossings > max_crossings:
            errors.append(
                {
                    "code": "CROSSING_BUDGET",
                    "severity": "error",
                    "measured": crossings,
                    "limit": max_crossings,
                    "message": (
                        f"Architecture diagram has {crossings} connector crossings "
                        f"(> max_crossings={max_crossings})."
                    ),
                }
            )

        if pack == "wire" or min_target_px is not None or target_labels:
            errors.extend(
                _check_wire_targets_and_frames(
                    filled_shapes,
                    closed_stroked_boxes,
                    peer_boxes,
                    texts,
                    vp_w,
                    vp_h,
                    min_target_px,
                    target_labels,
                    pack,
                    open_stroked=open_stroked,
                )
            )

    connector_count = len(_extract_connector_subpaths(open_stroked))

    verdict = {
        "ok": len(errors) == 0,
        "path": str(path),
        "pack": pack,
        "viewport": {"width": round(vp_w, 2), "height": round(vp_h, 2)},
        "metrics": {
            "element_count": element_count,
            "text_count": len(texts),
            "path_count": len(non_backdrop_paths),
            "peer_box_count": len(peer_boxes) + len(closed_stroked_boxes),
            "connector_count": connector_count,
            "crossings": crossings,
            "door_widths_px": door_widths,
            "room_count": room_count,
            "min_font_px_observed": round(min_font_observed, 2)
            if min_font_observed is not None
            else None,
            "min_contrast_ratio": min_contrast,
            "canvas_bg_rgb": list(canvas_bg_rgb),
            "font_set_hash": font_set_hash,
            "contrast_zoom": round(contrast_zoom, 4),
        },
        "errors": errors,
        "warnings": warnings,
    }
    sanitized, had_nonfinite = _sanitize_json(verdict)
    if had_nonfinite:
        sanitized["warnings"].append(
            {
                "code": "NONFINITE_METRIC",
                "severity": "warning",
                "message": "Sanitized non-finite numeric measurement(s) to null.",
            }
        )
    return sanitized


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Independent usvg/resvg SVG structural & visual oracle for Gate 2."
    )
    parser.add_argument("svg", type=Path, help="Path to SVG file to verify")
    parser.add_argument(
        "--pack",
        choices=VALID_PACKS,
        default="figure",
        help="Domain pack ruleset (default: figure)",
    )
    parser.add_argument(
        "--required-term",
        action="append",
        default=[],
        help="Case-insensitive token-boundary term required in visible SVG text (repeatable)",
    )
    parser.add_argument(
        "--min-font-px",
        type=float,
        default=8.0,
        help="Minimum readable vertical em font floor in pixels (default: 8.0)",
    )
    parser.add_argument(
        "--min-elements",
        type=int,
        default=1,
        help="Minimum visible non-backdrop element count (default: 1)",
    )
    parser.add_argument(
        "--max-crossings",
        type=int,
        default=None,
        help="Maximum allowed connector crossings (arch pack)",
    )
    parser.add_argument(
        "--min-target-px",
        type=float,
        default=None,
        help="Minimum interactive control dimension in pixels (wire pack)",
    )
    parser.add_argument(
        "--target-label",
        action="append",
        default=[],
        help="Interactive target label to check against --min-target-px (repeatable)",
    )
    parser.add_argument(
        "--check-plan-egress",
        action="store_true",
        help="Force 2D grid BFS egress check regardless of --pack",
    )
    parser.add_argument(
        "--min-door-px",
        type=float,
        default=None,
        help="Minimum doorway opening width in pixels (plan pack)",
    )
    parser.add_argument(
        "--fonts-dir",
        type=Path,
        default=None,
        help="Optional pinned fonts directory passed to usvg/resvg (default: bench fonts/)",
    )
    parser.add_argument(
        "--zoom",
        type=float,
        default=None,
        help="Optional raster zoom factor for contrast PNG (default: min(3, 6000/max(W,H)))",
    )
    parser.add_argument(
        "--no-pixels",
        action="store_true",
        help="Skip resvg PNG rasterization and contrast checks",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON output (always enabled for structured oracle output)",
    )
    args = parser.parse_args(argv)

    if args.min_elements < 0:
        parser.error("--min-elements must be non-negative")
    if args.max_crossings is not None and args.max_crossings < 0:
        parser.error("--max-crossings must be non-negative")
    if not math.isfinite(args.min_font_px) or args.min_font_px < 0.0:
        parser.error("--min-font-px must be a finite non-negative number")
    if args.min_target_px is not None and (
        not math.isfinite(args.min_target_px) or args.min_target_px <= 0.0
    ):
        parser.error("--min-target-px must be a finite positive number")
    if args.min_door_px is not None and (
        not math.isfinite(args.min_door_px) or args.min_door_px <= 0.0
    ):
        parser.error("--min-door-px must be a finite positive number")
    if args.zoom is not None and (not math.isfinite(args.zoom) or args.zoom <= 0.0):
        parser.error("--zoom must be a finite positive number")

    try:
        verdict = grade_svg(
            args.svg,
            pack=args.pack,
            required_terms=args.required_term,
            min_font_px=args.min_font_px,
            min_elements=args.min_elements,
            max_crossings=args.max_crossings,
            min_target_px=args.min_target_px,
            target_labels=args.target_label,
            check_pixels=not args.no_pixels,
            check_plan_egress=args.check_plan_egress,
            min_door_px=args.min_door_px,
            fonts_dir=args.fonts_dir,
            zoom=args.zoom,
        )
    except (FileNotFoundError, OSError, RuntimeError, ValueError, MemoryError, RecursionError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, allow_nan=False), file=sys.stderr)
        return 2

    print(json.dumps(verdict, indent=2, allow_nan=False))
    return 0 if verdict["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
