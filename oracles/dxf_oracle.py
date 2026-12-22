#!/usr/bin/env python3
"""Independent `ezdxf`-based structural oracle for Gate 2 DXF artifacts.

Strict No Self-Grading: uses stock `ezdxf` + Python 3.13 stdlib only, with zero
calls to `sculta-2d` and zero `data-sculta-*` shortcuts.

Checks:
- `INVALID_DXF` (corrupt/unparseable DXF or non-finite modelspace geometry)
- `EMPTY_DXF`
- `DXF_VERSION` (`>= AC1024`, i.e., R2010+)
- `DXF_AUDIT_ERROR` / `DXF_AUDIT_FIX` (initial and save-and-reopen roundtrip)
- `INSUNITS_MISMATCH`
- `EXTENTS_MISMATCH` (`$EXTMIN`/`$EXTMAX` finite, ordered, enclosing bbox within 1.0,
  and bounded by two-sided D-008 span cap)
- `OPEN_CONTOUR` (non-degenerate, non-self-intersecting closed `LWPOLYLINE`/`POLYLINE`
  with bulges, `CIRCLE`, full `ELLIPSE`, closed `SPLINE`, `INSERT` block geometry, or
  stitched `LINE`/`ARC`/open-curve cycles, with zero dangling degree-1 profile endpoints)
- `DIMENSION_INTEGRITY` (visible `DIMENSION`, non-empty `*D*` anonymous block, strict
  finite positive scalar measurement, optional expected measurements within tolerance)
- `MISSING_TERM` (case-insensitive whitespace-normalized token-boundary search across
  visible `TEXT`, `MTEXT`, and valid `DIMENSION` overrides + formatted measurements)

Exit codes:
- `0`: clean pass
- `2`: CLI/IO error, invalid numeric flags, missing file, or missing `ezdxf`
- `3`: structural DXF error (including corrupt/unparseable existing file)
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import tempfile
from collections import Counter, defaultdict, deque
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

MIN_DXF_VERSION_CODE = 1024  # AC1024 == R2010
EXTENTS_TOLERANCE = 1.0
EXTENTS_MAX_SPAN_FLOOR = 1000.0
EXTENTS_MAX_SPAN_MULTIPLIER = 20.0
CONTOUR_CLOSE_TOLERANCE = 1e-3
DEFAULT_MEASUREMENT_TOL = 0.15
ZERO_LEN_EPS = 1e-9
EXACT_TURN_EPS = 1e-12
FULL_TURN_DEG_RESIDUAL = 1.0
FULL_TURN_RAD_RESIDUAL = 0.1
MIN_CONTOUR_AREA = 1e-6
MIN_CONTOUR_AREA_RATIO = 1e-6
MAX_INSERT_DEPTH = 8
MAX_AUDIT_SAMPLES = 5

UNIT_TO_INSUNITS: dict[str, int] = {
    "unitless": 0,
    "in": 1,
    "m": 6,
    "mm": 4,
}

ANNOTATION_LAYER_TOKENS: frozenset[str] = frozenset(
    {
        "CENTER",
        "CENTERLINE",
        "CENTERLINES",
        "CENTRE",
        "CENTRELINE",
        "CENTRELINES",
        "DIM",
        "DIMS",
        "DIMENSION",
        "DIMENSIONS",
        "HATCH",
        "HATCHING",
        "DEFPOINTS",
        "TEXT",
        "TEXTS",
        "ANNO",
        "ANNOTATION",
        "ANNOTATIONS",
        "TITLE",
        "TITLEBLOCK",
        "BORDER",
        "BORDERS",
        "SHEET",
        "FRAME",
        "PROJ",
        "PROJECTION",
        "PROJECTIONS",
        "HIDDEN",
        "AXIS",
        "AXES",
        "NOTES",
        "NOTE",
        "CALLOUT",
        "CALLOUTS",
        "LEADER",
        "LEADERS",
        "CONST",
        "CONSTRUCTION",
        "AUX",
        "REF",
        "REFERENCE",
        "GRID",
    }
)

ANNOTATION_LINETYPE_KEYWORDS: tuple[str, ...] = (
    "DASH",
    "CENTER",
    "CENTRE",
    "DOT",
    "PHANTOM",
    "HIDDEN",
    "DIVIDE",
)

_AC_VERSION_RE = re.compile(r"^AC(\d{4})$", re.IGNORECASE)
_LAYER_TOKEN_SPLIT_RE = re.compile(r"[-_\s./:]+")
_TERM_BOUNDARY_CHAR_RE = re.compile(r"[A-Za-z0-9_.]")


def _import_ezdxf() -> tuple[Any, Any, Any]:
    try:
        import ezdxf
        from ezdxf import bbox as ezdxf_bbox
        from ezdxf import path as ezdxf_path
    except ImportError as exc:
        raise RuntimeError(
            "ezdxf is required for dxf_oracle.py but could not be imported. "
            "Run inside the Nix devShell (`nix develop`) or install `ezdxf==1.4.4`."
        ) from exc
    return ezdxf, ezdxf_bbox, ezdxf_path


def _make_error(code: str, message: str, **extra: Any) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    err.update(extra)
    return err


def _parse_ac_code(version: str | None) -> int | None:
    if not isinstance(version, str):
        return None
    match = _AC_VERSION_RE.match(version.strip())
    if not match:
        return None
    return int(match.group(1))


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _term_matches_corpus(term: str, corpus_norm: str) -> bool:
    term_norm = _normalize_text(term)
    if not term_norm:
        return True
    prefix = r"(?<![A-Za-z0-9_.])" if _TERM_BOUNDARY_CHAR_RE.match(term_norm[0]) else ""
    suffix = r"(?![A-Za-z0-9_.])" if _TERM_BOUNDARY_CHAR_RE.match(term_norm[-1]) else ""
    pattern = f"{prefix}{re.escape(term_norm)}{suffix}"
    return re.search(pattern, corpus_norm) is not None


def _extract_xy(vec: Any) -> tuple[float, float] | None:
    if vec is None:
        return None
    try:
        x = float(vec[0])
        y = float(vec[1])
    except (TypeError, ValueError, IndexError):
        try:
            x = float(vec.x)
            y = float(vec.y)
        except (AttributeError, TypeError, ValueError):
            return None
    return (x, y)


def _sanitize_xy(xy: tuple[float, float] | None) -> list[float] | None:
    if xy is None:
        return None
    if not all(math.isfinite(v) for v in xy):
        return None
    return [float(xy[0]), float(xy[1])]


def _sanitize_json_value(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, (str, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _sanitize_json_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_sanitize_json_value(v) for v in value]
    try:
        fval = float(value)
        return fval if math.isfinite(fval) else None
    except (TypeError, ValueError):
        return str(value)


def _measurement_to_scalar(raw: Any) -> float | None:
    """Accept only finite scalar int/float measurements (reject Vec3/tuples/bools)."""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    val = float(raw)
    if not math.isfinite(val):
        return None
    return val


def _format_measurement_variants(value: float) -> list[str]:
    return [f"{value:.1f}", f"{value:.2f}", f"{value:g}"]


def _is_entity_hidden(
    doc: Any,
    ent: Any,
    effective_layer: str | None = None,
) -> bool:
    try:
        if int(ent.dxf.get("invisible", 0)) == 1:
            return True
    except (AttributeError, TypeError, ValueError):
        pass

    layer_name = (
        effective_layer
        if effective_layer is not None
        else str(ent.dxf.get("layer", "0") if hasattr(ent, "dxf") else "0")
    )
    try:
        if layer_name in doc.layers:
            layer = doc.layers.get(layer_name)
            if layer.is_off() or layer.is_frozen():
                return True
    except Exception:
        pass
    return False


def _resolve_entity_linetype(
    doc: Any,
    ent: Any,
    effective_layer: str,
    parent_linetype: str = "CONTINUOUS",
) -> str:
    raw_lt = str(ent.dxf.get("linetype", "BYLAYER") if hasattr(ent, "dxf") else "BYLAYER").strip()
    upper_lt = raw_lt.upper()
    if upper_lt == "BYBLOCK":
        return parent_linetype.upper()
    if upper_lt == "BYLAYER" or not upper_lt:
        try:
            if effective_layer in doc.layers:
                layer_lt = str(doc.layers.get(effective_layer).dxf.get("linetype", "CONTINUOUS"))
                return layer_lt.strip().upper()
        except Exception:
            pass
        return "CONTINUOUS"
    return upper_lt


def _is_annotation_layer_or_linetype(layer_name: str, linetype_name: str) -> bool:
    upper_layer = layer_name.strip().upper()
    if upper_layer in ANNOTATION_LAYER_TOKENS:
        return True
    tokens = [tok for tok in _LAYER_TOKEN_SPLIT_RE.split(upper_layer) if tok]
    if any(tok in ANNOTATION_LAYER_TOKENS for tok in tokens):
        return True

    upper_lt = linetype_name.strip().upper()
    if any(kw in upper_lt for kw in ANNOTATION_LINETYPE_KEYWORDS):
        return True
    return False


def _iter_scalar_components(val: Any) -> Iterator[float]:
    if val is None or isinstance(val, (bool, str, bytes)):
        return
    if isinstance(val, (int, float)):
        yield float(val)
        return
    if hasattr(val, "x") and hasattr(val, "y"):
        yield float(val.x)
        yield float(val.y)
        if hasattr(val, "z"):
            yield float(val.z)
        return
    if isinstance(val, Iterable):
        for item in val:
            yield from _iter_scalar_components(item)


def _check_entity_finiteness(ent: Any) -> str | None:
    """Return the first offending attribute/field name if any coordinate/scalar is non-finite."""
    dtype = ent.dxftype()
    dxf = ent.dxf

    def check_attr(attr_name: str) -> str | None:
        if not dxf.hasattr(attr_name):
            return None
        try:
            val = dxf.get(attr_name)
        except Exception:
            return attr_name
        try:
            for comp in _iter_scalar_components(val):
                if not math.isfinite(comp):
                    return attr_name
        except (TypeError, ValueError):
            return attr_name
        return None

    # Common attributes across geometric entities
    common_attrs = ("extrusion", "thickness", "elevation")
    for attr in common_attrs:
        bad = check_attr(attr)
        if bad is not None:
            return bad

    if dtype == "LINE":
        for attr in ("start", "end"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "CIRCLE":
        for attr in ("center", "radius"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "ARC":
        for attr in ("center", "radius", "start_angle", "end_angle"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "ELLIPSE":
        for attr in ("center", "major_axis", "ratio", "start_param", "end_param"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "SPLINE":
        for attr in ("start_tangent", "end_tangent"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
        for seq_name in ("control_points", "fit_points", "knots", "weights"):
            seq = getattr(ent, seq_name, None)
            if seq is not None:
                try:
                    for comp in _iter_scalar_components(seq):
                        if not math.isfinite(comp):
                            return seq_name
                except (TypeError, ValueError):
                    return seq_name
    elif dtype == "LWPOLYLINE":
        for attr in ("const_width",):
            bad = check_attr(attr)
            if bad is not None:
                return bad
        try:
            for pt in ent.get_points("xyseb"):
                for comp in pt:
                    if not math.isfinite(float(comp)):
                        return "points"
        except (TypeError, ValueError):
            return "points"
    elif dtype == "POLYLINE":
        try:
            for vtx in ent.vertices:
                for attr in ("location", "bulge", "start_width", "end_width"):
                    if vtx.dxf.hasattr(attr):
                        for comp in _iter_scalar_components(vtx.dxf.get(attr)):
                            if not math.isfinite(comp):
                                return f"vertex.{attr}"
        except Exception:
            return "vertices"
    elif dtype == "TEXT":
        for attr in ("insert", "align_point", "height", "rotation", "width", "oblique"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "MTEXT":
        for attr in (
            "insert",
            "char_height",
            "width",
            "rotation",
            "text_direction",
            "line_spacing_factor",
        ):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "DIMENSION":
        for attr in (
            "defpoint",
            "defpoint2",
            "defpoint3",
            "defpoint4",
            "defpoint5",
            "text_midpoint",
            "insert",
            "angle",
            "oblique_angle",
            "text_rotation",
            "actual_measurement",
        ):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "INSERT":
        for attr in (
            "insert",
            "xscale",
            "yscale",
            "zscale",
            "rotation",
            "row_spacing",
            "column_spacing",
        ):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "POINT":
        for attr in ("location", "angle"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype in ("SOLID", "TRACE", "3DFACE"):
        for attr in ("vtx0", "vtx1", "vtx2", "vtx3"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype in ("RAY", "XLINE"):
        for attr in ("start", "unit_vector"):
            bad = check_attr(attr)
            if bad is not None:
                return bad
    elif dtype == "HATCH":
        try:
            for path_obj in getattr(ent, "paths", ()):
                if hasattr(path_obj, "vertices"):
                    for comp in _iter_scalar_components(path_obj.vertices):
                        if not math.isfinite(comp):
                            return "paths.vertices"
                if hasattr(path_obj, "edges"):
                    for edge in path_obj.edges:
                        for attr in (
                            "start",
                            "end",
                            "center",
                            "radius",
                            "start_angle",
                            "end_angle",
                            "major_axis",
                            "ratio",
                            "control_points",
                            "fit_points",
                        ):
                            val = getattr(edge, attr, None)
                            if val is not None:
                                for comp in _iter_scalar_components(val):
                                    if not math.isfinite(comp):
                                        return f"paths.edge.{attr}"
        except Exception:
            return "paths"

    return None


def _sweep_nonfinite_geometry(doc: Any, entities: Sequence[Any]) -> list[dict[str, Any]]:
    """Sweep modelspace entities (and referenced INSERT blocks) for NaN/Inf coordinates."""
    found: list[dict[str, Any]] = []
    checked_blocks: set[str] = set()

    def scan_entity(ent: Any, depth: int, block_stack: frozenset[str]) -> None:
        bad_field = _check_entity_finiteness(ent)
        handle = str(ent.dxf.get("handle", "")) if hasattr(ent, "dxf") else ""
        if bad_field is not None:
            found.append(
                _make_error(
                    "INVALID_DXF",
                    (
                        f"Entity {ent.dxftype()} (handle {handle!r}) has non-finite "
                        f"geometry in field {bad_field!r}."
                    ),
                    entity_type=ent.dxftype(),
                    handle=handle,
                    field=bad_field,
                )
            )
            return

        if ent.dxftype() == "INSERT" and depth < MAX_INSERT_DEPTH:
            blk_name = str(ent.dxf.get("name", ""))
            if blk_name and blk_name in doc.blocks and blk_name not in block_stack:
                if blk_name not in checked_blocks:
                    checked_blocks.add(blk_name)
                    next_stack = block_stack | {blk_name}
                    for sub_ent in doc.blocks.get(blk_name):
                        scan_entity(sub_ent, depth + 1, next_stack)
        elif ent.dxftype() == "DIMENSION" and depth < MAX_INSERT_DEPTH:
            geom_name = ent.dxf.get("geometry", None)
            if (
                isinstance(geom_name, str)
                and geom_name
                and geom_name in doc.blocks
                and geom_name not in block_stack
                and geom_name not in checked_blocks
            ):
                checked_blocks.add(geom_name)
                next_stack = block_stack | {geom_name}
                for sub_ent in doc.blocks.get(geom_name):
                    scan_entity(sub_ent, depth + 1, next_stack)

    for ent in entities:
        scan_entity(ent, 0, frozenset())

    return found


def _iter_expanded_visible_entities(
    doc: Any,
    entities: Sequence[Any],
    *,
    max_depth: int = MAX_INSERT_DEPTH,
) -> Iterator[tuple[Any, str, str]]:
    """Yield `(entity, effective_layer, effective_linetype)` for visible entities, expanding INSERTs."""

    def walk(
        seq: Iterable[Any],
        depth: int,
        parent_layer: str,
        parent_linetype: str,
        block_stack: frozenset[str],
    ) -> Iterator[tuple[Any, str, str]]:
        for ent in seq:
            raw_layer = str(ent.dxf.get("layer", "0") if hasattr(ent, "dxf") else "0")
            eff_layer = parent_layer if (depth > 0 and raw_layer == "0") else raw_layer
            if _is_entity_hidden(doc, ent, effective_layer=eff_layer):
                continue
            eff_lt = _resolve_entity_linetype(doc, ent, eff_layer, parent_linetype=parent_linetype)

            if ent.dxftype() == "INSERT":
                if depth >= max_depth:
                    continue
                blk_name = str(ent.dxf.get("name", ""))
                if not blk_name or blk_name not in doc.blocks or blk_name in block_stack:
                    continue
                if _check_entity_finiteness(ent) is not None:
                    continue
                try:
                    virt = list(ent.virtual_entities())
                except Exception:
                    continue
                yield from walk(
                    virt,
                    depth + 1,
                    eff_layer,
                    eff_lt,
                    block_stack | {blk_name},
                )
            else:
                yield (ent, eff_layer, eff_lt)

    yield from walk(entities, 0, "0", "CONTINUOUS", frozenset())


def _adaptive_flattening_dist(scale: float) -> float:
    if not math.isfinite(scale) or scale <= 0.0:
        return 1e-3
    return max(1e-5, scale / 500.0)


def _points_scale(points: Sequence[tuple[float, float]]) -> float:
    if len(points) < 2:
        return 1.0
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return max(math.hypot(max(xs) - min(xs), max(ys) - min(ys)), 1e-3)


def _normalize_ring_points(
    points: Sequence[tuple[float, float]],
    tol: float = CONTOUR_CLOSE_TOLERANCE,
) -> list[tuple[float, float]]:
    """Collapse consecutive duplicates and strip redundant closing vertex."""
    cleaned: list[tuple[float, float]] = []
    for px, py in points:
        if not (math.isfinite(px) and math.isfinite(py)):
            return []
        if not cleaned or math.hypot(px - cleaned[-1][0], py - cleaned[-1][1]) > ZERO_LEN_EPS:
            cleaned.append((px, py))
    while len(cleaned) > 1 and math.hypot(
        cleaned[-1][0] - cleaned[0][0], cleaned[-1][1] - cleaned[0][1]
    ) <= tol:
        cleaned.pop()
    return cleaned


def _orient2d(
    a: tuple[float, float],
    b: tuple[float, float],
    c: tuple[float, float],
) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def _point_in_seg_aabb(
    p: tuple[float, float],
    s1: tuple[float, float],
    s2: tuple[float, float],
    eps: float,
) -> bool:
    return (
        min(s1[0], s2[0]) - eps <= p[0] <= max(s1[0], s2[0]) + eps
        and min(s1[1], s2[1]) - eps <= p[1] <= max(s1[1], s2[1]) + eps
    )


def _segments_intersect(
    a1: tuple[float, float],
    a2: tuple[float, float],
    b1: tuple[float, float],
    b2: tuple[float, float],
) -> bool:
    """Return True if segments (a1, a2) and (b1, b2) cross, touch, or overlap."""
    len_a = math.hypot(a2[0] - a1[0], a2[1] - a1[1])
    len_b = math.hypot(b2[0] - b1[0], b2[1] - b1[1])
    if len_a <= ZERO_LEN_EPS or len_b <= ZERO_LEN_EPS:
        return False

    d1 = _orient2d(a1, a2, b1) / len_a
    d2 = _orient2d(a1, a2, b2) / len_a
    d3 = _orient2d(b1, b2, a1) / len_b
    d4 = _orient2d(b1, b2, a2) / len_b

    tol_d = 1e-9
    if ((d1 > tol_d and d2 < -tol_d) or (d1 < -tol_d and d2 > tol_d)) and (
        (d3 > tol_d and d4 < -tol_d) or (d3 < -tol_d and d4 > tol_d)
    ):
        return True

    if abs(d1) <= tol_d and _point_in_seg_aabb(b1, a1, a2, tol_d):
        return True
    if abs(d2) <= tol_d and _point_in_seg_aabb(b2, a1, a2, tol_d):
        return True
    if abs(d3) <= tol_d and _point_in_seg_aabb(a1, b1, b2, tol_d):
        return True
    if abs(d4) <= tol_d and _point_in_seg_aabb(a2, b1, b2, tol_d):
        return True
    return False


def _ring_has_self_intersection(ring: Sequence[tuple[float, float]]) -> bool:
    """Sweep-line non-adjacent segment self-intersection test for a closed polygon ring."""
    n = len(ring)
    if n < 4:
        return False

    segs: list[tuple[float, float, float, float, int, tuple[float, float], tuple[float, float]]] = []
    for i in range(n):
        p1 = ring[i]
        p2 = ring[(i + 1) % n]
        segs.append(
            (
                min(p1[0], p2[0]),
                max(p1[0], p2[0]),
                min(p1[1], p2[1]),
                max(p1[1], p2[1]),
                i,
                p1,
                p2,
            )
        )
    segs.sort(key=lambda item: item[0])

    eps = 1e-9
    for idx_a in range(n):
        _, a_max_x, a_min_y, a_max_y, i, a1, a2 = segs[idx_a]
        for idx_b in range(idx_a + 1, n):
            b_min_x, _, b_min_y, b_max_y, j, b1, b2 = segs[idx_b]
            if b_min_x > a_max_x + eps:
                break
            diff = (i - j) % n
            if diff == 0 or diff == 1 or diff == n - 1:
                continue
            if a_max_y < b_min_y - eps or b_max_y < a_min_y - eps:
                continue
            if _segments_intersect(a1, a2, b1, b2):
                return True
    return False


def _is_valid_closed_ring(
    points: Sequence[tuple[float, float]],
    tol: float = CONTOUR_CLOSE_TOLERANCE,
) -> bool:
    """Validate that a closed polygon ring encloses non-degenerate area and does not self-intersect."""
    ring = _normalize_ring_points(points, tol=tol)
    if len(ring) < 3:
        return False

    area2 = 0.0
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        area2 += x1 * y2 - x2 * y1
    abs_area = 0.5 * abs(area2)

    xs = [p[0] for p in ring]
    ys = [p[1] for p in ring]
    dx = max(xs) - min(xs)
    dy = max(ys) - min(ys)
    bbox_area = dx * dy
    max_span = max(dx, dy)
    area_floor = max(
        MIN_CONTOUR_AREA,
        MIN_CONTOUR_AREA_RATIO * bbox_area,
        MIN_CONTOUR_AREA_RATIO * (max_span * max_span),
    )
    if abs_area <= area_floor:
        return False

    if _ring_has_self_intersection(ring):
        return False

    return True


def _sample_polyline_fractions(
    pts: Sequence[tuple[float, float]],
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Sample 25%, 50%, 75% arc-length points along an oriented polyline for curve deduplication."""
    if len(pts) == 2:
        p0, p1 = pts[0], pts[1]
        return (
            (p0[0] + 0.25 * (p1[0] - p0[0]), p0[1] + 0.25 * (p1[1] - p0[1])),
            (p0[0] + 0.50 * (p1[0] - p0[0]), p0[1] + 0.50 * (p1[1] - p0[1])),
            (p0[0] + 0.75 * (p1[0] - p0[0]), p0[1] + 0.75 * (p1[1] - p0[1])),
        )

    cum: list[float] = [0.0]
    for i in range(1, len(pts)):
        seg_len = math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1])
        cum.append(cum[-1] + seg_len)
    total = cum[-1]
    if total <= ZERO_LEN_EPS:
        return (pts[0], pts[len(pts) // 2], pts[-1])

    def at_frac(frac: float) -> tuple[float, float]:
        target = frac * total
        for i in range(1, len(cum)):
            if cum[i] >= target:
                seg = cum[i] - cum[i - 1]
                t = 0.0 if seg <= ZERO_LEN_EPS else (target - cum[i - 1]) / seg
                x0, y0 = pts[i - 1]
                x1, y1 = pts[i]
                return (x0 + t * (x1 - x0), y0 + t * (y1 - y0))
        return pts[-1]

    return (at_frac(0.25), at_frac(0.50), at_frac(0.75))


def _curve_signatures_match(
    sig_a: tuple[tuple[float, float], tuple[float, float], tuple[float, float]],
    sig_b: tuple[tuple[float, float], tuple[float, float], tuple[float, float]],
    tol: float,
) -> bool:
    fwd = all(math.hypot(a[0] - b[0], a[1] - b[1]) <= tol for a, b in zip(sig_a, sig_b))
    if fwd:
        return True
    rev = all(math.hypot(a[0] - b[0], a[1] - b[1]) <= tol for a, b in zip(sig_a, reversed(sig_b)))
    return rev


def _flatten_entity_2d(ent: Any, ezdxf_path: Any, scale_hint: float | None = None) -> list[tuple[float, float]]:
    """Flatten an ezdxf curve/polyline entity to 2D points using adaptive sagitta tolerance."""
    if scale_hint is None:
        dtype = ent.dxftype()
        if dtype == "ARC":
            scale_hint = abs(float(ent.dxf.radius)) * 2.0
        elif dtype == "ELLIPSE":
            ma = ent.dxf.major_axis
            scale_hint = math.hypot(float(ma.x), float(ma.y)) * 2.0
        elif dtype == "LWPOLYLINE":
            raw_pts = [(float(p[0]), float(p[1])) for p in ent.get_points("xy")]
            scale_hint = _points_scale(raw_pts)
        elif dtype == "POLYLINE":
            raw_pts = [(float(p[0]), float(p[1])) for p in ent.points()]
            scale_hint = _points_scale(raw_pts)
        elif dtype == "SPLINE":
            raw_pts = [
                (float(p[0]), float(p[1]))
                for p in (list(ent.control_points) or list(ent.fit_points))
            ]
            scale_hint = _points_scale(raw_pts)
        else:
            scale_hint = 1.0

    dist = _adaptive_flattening_dist(scale_hint)
    if ent.dxftype() == "SPLINE":
        pts = [(float(v.x), float(v.y)) for v in ent.flattening(dist)]
    else:
        path_obj = ezdxf_path.make_path(ent)
        pts = [(float(v.x), float(v.y)) for v in path_obj.flattening(dist)]
    return pts


def _arc_endpoint_gap(
    ent: Any,
    cx: float,
    cy: float,
    radius: float,
    sa: float,
    ea: float,
) -> float | None:
    """Return max physical endpoint separation from raw angles and ezdxf endpoints."""
    rad_sa = math.radians(sa)
    rad_ea = math.radians(ea)
    sx_raw = cx + radius * math.cos(rad_sa)
    sy_raw = cy + radius * math.sin(rad_sa)
    ex_raw = cx + radius * math.cos(rad_ea)
    ey_raw = cy + radius * math.sin(rad_ea)
    if not all(math.isfinite(v) for v in (sx_raw, sy_raw, ex_raw, ey_raw)):
        return None
    raw_gap = math.hypot(ex_raw - sx_raw, ey_raw - sy_raw)
    try:
        sp_vec = ent.start_point
        ep_vec = ent.end_point
        ez_gap = math.hypot(float(ep_vec.x) - float(sp_vec.x), float(ep_vec.y) - float(sp_vec.y))
    except Exception:
        return None
    if not math.isfinite(ez_gap):
        return None
    return max(raw_gap, ez_gap)


def _ellipse_endpoint_gap(
    ent: Any,
    cx: float,
    cy: float,
    mx: float,
    my: float,
    ratio: float,
    sp: float,
    ep: float,
) -> float | None:
    """Return max physical endpoint separation from raw params and ezdxf endpoints."""
    nx = -my * ratio
    ny = mx * ratio
    sx_raw = cx + mx * math.cos(sp) + nx * math.sin(sp)
    sy_raw = cy + my * math.cos(sp) + ny * math.sin(sp)
    ex_raw = cx + mx * math.cos(ep) + nx * math.sin(ep)
    ey_raw = cy + my * math.cos(ep) + ny * math.sin(ep)
    if not all(math.isfinite(v) for v in (sx_raw, sy_raw, ex_raw, ey_raw)):
        return None
    raw_gap = math.hypot(ex_raw - sx_raw, ey_raw - sy_raw)
    try:
        sp_vec = ent.start_point
        ep_vec = ent.end_point
        ez_gap = math.hypot(float(ep_vec.x) - float(sp_vec.x), float(ep_vec.y) - float(sp_vec.y))
    except Exception:
        return None
    if not math.isfinite(ez_gap):
        return None
    return max(raw_gap, ez_gap)


def _analyze_contours(
    doc: Any,
    entities: Sequence[Any],
    ezdxf_path: Any,
    tol: float = CONTOUR_CLOSE_TOLERANCE,
) -> tuple[int, int]:
    """Analyze visible profile-layer geometry for valid closed contours and dangling endpoints.

    Returns `(closed_contour_count, dangling_endpoint_count)`.
    """
    closed_count = 0

    # Spatial grid node clustering for open LINE / ARC / open-curve endpoints
    nodes: list[tuple[float, float]] = []
    buckets: dict[tuple[int, int], list[int]] = defaultdict(list)

    def intern_node(x: float, y: float) -> int:
        cx = math.floor(x / tol)
        cy = math.floor(y / tol)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for idx in buckets.get((cx + dx, cy + dy), ()):
                    nx, ny = nodes[idx]
                    if math.hypot(x - nx, y - ny) <= tol:
                        return idx
        idx = len(nodes)
        nodes.append((x, y))
        buckets[(cx, cy)].append(idx)
        return idx

    # Deduplicated stitched edges:
    # edge_id -> (u, v, oriented_pts_from_u_to_v)
    edges: list[tuple[int, int, list[tuple[float, float]]]] = []
    # (min_u, max_v) -> list of (kind, curve_sig)
    seen_pair_edges: dict[
        tuple[int, int],
        list[tuple[str, tuple[tuple[float, float], tuple[float, float], tuple[float, float]]]],
    ] = defaultdict(list)

    def add_open_edge(kind: str, pts: Sequence[tuple[float, float]]) -> None:
        if len(pts) < 2:
            return
        sx, sy = pts[0]
        ex, ey = pts[-1]
        if not all(math.isfinite(v) for v in (sx, sy, ex, ey)):
            return
        if len(pts) == 2 and math.hypot(ex - sx, ey - sy) <= ZERO_LEN_EPS:
            return
        u = intern_node(sx, sy)
        v = intern_node(ex, ey)
        if u == v:
            return
        pair_key = (u, v) if u < v else (v, u)
        sig = _sample_polyline_fractions(pts)
        for existing_kind, existing_sig in seen_pair_edges[pair_key]:
            if kind == "LINE" and existing_kind == "LINE":
                return
            if _curve_signatures_match(sig, existing_sig, tol):
                return
        seen_pair_edges[pair_key].append((kind, sig))
        edges.append((u, v, list(pts)))

    for ent, eff_layer, eff_lt in _iter_expanded_visible_entities(doc, entities):
        if _is_annotation_layer_or_linetype(eff_layer, eff_lt):
            continue
        if _check_entity_finiteness(ent) is not None:
            continue

        dtype = ent.dxftype()
        if dtype == "CIRCLE":
            try:
                radius = float(ent.dxf.radius)
            except (AttributeError, TypeError, ValueError):
                continue
            if math.isfinite(radius) and radius > 0.0:
                area = math.pi * radius * radius
                diameter = 2.0 * radius
                if area > max(MIN_CONTOUR_AREA, MIN_CONTOUR_AREA_RATIO * diameter * diameter):
                    closed_count += 1

        elif dtype == "ELLIPSE":
            try:
                center = ent.dxf.center
                cx, cy = float(center.x), float(center.y)
                ma = ent.dxf.major_axis
                mx, my = float(ma.x), float(ma.y)
                a = math.hypot(mx, my)
                ratio = abs(float(ent.dxf.ratio))
                sp = float(ent.dxf.start_param)
                ep = float(ent.dxf.end_param)
            except (AttributeError, TypeError, ValueError):
                continue
            if not (
                math.isfinite(cx)
                and math.isfinite(cy)
                and math.isfinite(a)
                and math.isfinite(ratio)
                and math.isfinite(sp)
                and math.isfinite(ep)
                and a > 0.0
                and ratio > 0.0
            ):
                continue
            b = a * ratio
            raw_delta = ep - sp
            abs_delta = abs(raw_delta)
            if abs_delta <= ZERO_LEN_EPS:
                continue

            # R1-02 / R2-02: Require either an exact nonzero integral turn OR a normalized
            # CCW sweep approaching a full turn strictly from below (never a tiny positive
            # wrapped remainder after a full turn), plus physical gap <= tol.
            rem = raw_delta % math.tau
            is_exact_integral_turn = abs_delta >= math.tau - EXACT_TURN_EPS and (
                rem <= EXACT_TURN_EPS or rem >= math.tau - EXACT_TURN_EPS
            )
            is_near_full_from_below = (
                (math.tau - FULL_TURN_RAD_RESIDUAL) <= rem < math.tau
            )
            is_candidate_full_turn = is_exact_integral_turn or is_near_full_from_below
            if is_candidate_full_turn:
                gap = _ellipse_endpoint_gap(ent, cx, cy, mx, my, ratio, sp, ep)
                if gap is not None and gap <= tol:
                    area = math.pi * a * b
                    span = 2.0 * max(a, b)
                    if area > max(MIN_CONTOUR_AREA, MIN_CONTOUR_AREA_RATIO * span * span):
                        closed_count += 1
                    continue

            try:
                pts = _flatten_entity_2d(ent, ezdxf_path, scale_hint=2.0 * max(a, b))
            except Exception:
                continue
            if len(pts) < 2:
                continue
            add_open_edge("CURVE", pts)

        elif dtype == "SPLINE":
            try:
                pts = _flatten_entity_2d(ent, ezdxf_path)
            except Exception:
                continue
            if len(pts) < 2:
                continue
            endpoints_closed = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= tol
            if bool(getattr(ent, "closed", False)) or endpoints_closed:
                if _is_valid_closed_ring(pts, tol=tol):
                    closed_count += 1
            else:
                add_open_edge("CURVE", pts)

        elif dtype in ("LWPOLYLINE", "POLYLINE"):
            if dtype == "POLYLINE" and (
                getattr(ent, "is_poly_face_mesh", False)
                or getattr(ent, "is_polygon_mesh", False)
            ):
                continue
            try:
                pts = _flatten_entity_2d(ent, ezdxf_path)
            except Exception:
                continue
            if len(pts) < 2:
                continue
            is_closed_flag = bool(ent.is_closed)
            endpoints_closed = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= tol
            if is_closed_flag or endpoints_closed:
                if _is_valid_closed_ring(pts, tol=tol):
                    closed_count += 1
            else:
                add_open_edge("CURVE", pts)

        elif dtype == "LINE":
            try:
                sx, sy = float(ent.dxf.start.x), float(ent.dxf.start.y)
                ex, ey = float(ent.dxf.end.x), float(ent.dxf.end.y)
            except (AttributeError, TypeError, ValueError):
                continue
            if not all(math.isfinite(v) for v in (sx, sy, ex, ey)):
                continue
            if math.hypot(ex - sx, ey - sy) <= ZERO_LEN_EPS:
                continue
            add_open_edge("LINE", [(sx, sy), (ex, ey)])

        elif dtype == "ARC":
            try:
                center = ent.dxf.center
                cx, cy = float(center.x), float(center.y)
                radius = float(ent.dxf.radius)
                sa = float(ent.dxf.start_angle)
                ea = float(ent.dxf.end_angle)
            except (AttributeError, TypeError, ValueError):
                continue
            if not (
                math.isfinite(cx)
                and math.isfinite(cy)
                and math.isfinite(radius)
                and radius > 0.0
                and math.isfinite(sa)
                and math.isfinite(ea)
            ):
                continue

            # C11 / R1-02: Distinguish full turns from zero sweep and require near-zero
            # residual sweep AND physical endpoint separation <= tol (never angle-only).
            if math.isclose(sa, ea, abs_tol=ZERO_LEN_EPS):
                continue

            # C11 / R1-02 / R2-02: Distinguish exact nonzero integral turns from zero sweep
            # and from tiny positive wrapped remainders; require near-full sweeps to approach
            # 360 deg strictly from below AND physical endpoint separation <= tol.
            raw_delta = ea - sa
            abs_delta = abs(raw_delta)
            rem = raw_delta % 360.0
            is_exact_integral_turn = abs_delta >= 360.0 - EXACT_TURN_EPS and (
                rem <= EXACT_TURN_EPS or rem >= 360.0 - EXACT_TURN_EPS
            )
            is_near_full_from_below = (
                (360.0 - FULL_TURN_DEG_RESIDUAL) <= rem < 360.0
            )
            is_candidate_full_turn = is_exact_integral_turn or is_near_full_from_below

            if is_candidate_full_turn:
                gap = _arc_endpoint_gap(ent, cx, cy, radius, sa, ea)
                if gap is not None and gap <= tol:
                    area = math.pi * radius * radius
                    diameter = 2.0 * radius
                    if area > max(MIN_CONTOUR_AREA, MIN_CONTOUR_AREA_RATIO * diameter * diameter):
                        closed_count += 1
                    continue

            try:
                pts = _flatten_entity_2d(ent, ezdxf_path, scale_hint=2.0 * radius)
            except Exception:
                continue
            if len(pts) < 2:
                continue
            add_open_edge("ARC", pts)

    if not edges:
        return closed_count, 0

    # Build adjacency from deduplicated stitched edges and count dangling degree-1 endpoints.
    node_edges: dict[int, list[int]] = defaultdict(list)
    for eid, (u, v, _) in enumerate(edges):
        node_edges[u].append(eid)
        node_edges[v].append(eid)

    dangling_endpoint_count = sum(1 for inc in node_edges.values() if len(inc) == 1)

    # 2-core peeling: iteratively remove degree-1 nodes to isolate cycle-bearing subgraph.
    active_edges: set[int] = set(range(len(edges)))
    deg: dict[int, int] = {node: len(inc) for node, inc in node_edges.items()}
    queue: deque[int] = deque(node for node, d in deg.items() if d <= 1)
    while queue:
        node = queue.popleft()
        if deg.get(node, 0) <= 0:
            continue
        for eid in node_edges[node]:
            if eid not in active_edges:
                continue
            active_edges.remove(eid)
            u, v, _ = edges[eid]
            other = v if u == node else u
            deg[node] -= 1
            deg[other] -= 1
            if deg[other] == 1:
                queue.append(other)

    if not active_edges:
        return closed_count, dangling_endpoint_count

    # Group parallel edges between the same (min_u, max_v) in the 2-core.
    pair_to_eids: dict[tuple[int, int], list[int]] = defaultdict(list)
    for eid in sorted(active_edges):
        u, v, _ = edges[eid]
        key = (u, v) if u < v else (v, u)
        pair_to_eids[key].append(eid)

    def oriented_pts(eid: int, src: int, dst: int) -> list[tuple[float, float]]:
        eu, ev, pts = edges[eid]
        if eu == src and ev == dst:
            return pts
        return list(reversed(pts))

    # 1. Validate 2-edge cycles formed by distinct parallel edges (e.g., two semicircles, arc + chord).
    simple_edges: list[tuple[int, int, int]] = []  # (u, v, rep_eid)
    for (u, v), eids in pair_to_eids.items():
        rep = eids[0]
        simple_edges.append((u, v, rep))
        if len(eids) > 1:
            base_pts = oriented_pts(rep, u, v)
            for other_eid in eids[1:]:
                back_pts = oriented_pts(other_eid, v, u)
                ring_pts = list(base_pts) + list(back_pts[1:])
                if _is_valid_closed_ring(ring_pts, tol=tol):
                    closed_count += 1

    # 2. Extract fundamental cycles (length >= 3) on the simple 2-core graph via BFS spanning tree.
    simple_adj: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for u, v, rep_eid in simple_edges:
        simple_adj[u].append((v, rep_eid))
        simple_adj[v].append((u, rep_eid))

    visited: set[int] = set()
    for root in sorted(simple_adj):
        if root in visited:
            continue
        parent: dict[int, tuple[int, int] | None] = {root: None}
        depth_map: dict[int, int] = {root: 0}
        tree_eids: set[int] = set()
        bfs_q: deque[int] = deque([root])
        visited.add(root)
        comp_nodes: list[int] = []

        while bfs_q:
            cur = bfs_q.popleft()
            comp_nodes.append(cur)
            for nxt, eid in simple_adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    parent[nxt] = (cur, eid)
                    depth_map[nxt] = depth_map[cur] + 1
                    tree_eids.add(eid)
                    bfs_q.append(nxt)

        seen_non_tree: set[int] = set()
        for u in comp_nodes:
            for v, eid in simple_adj[u]:
                if eid in tree_eids or eid in seen_non_tree:
                    continue
                seen_non_tree.add(eid)

                # Reconstruct unique tree path from u to v via LCA.
                path_u: list[tuple[int, int, int]] = []  # (from_node, to_node, eid)
                path_v: list[tuple[int, int, int]] = []
                cu, cv = u, v
                while depth_map[cu] > depth_map[cv]:
                    p_info = parent[cu]
                    assert p_info is not None
                    p_node, p_eid = p_info
                    path_u.append((cu, p_node, p_eid))
                    cu = p_node
                while depth_map[cv] > depth_map[cu]:
                    p_info = parent[cv]
                    assert p_info is not None
                    p_node, p_eid = p_info
                    path_v.append((p_node, cv, p_eid))
                    cv = p_node
                while cu != cv:
                    pu_info = parent[cu]
                    pv_info = parent[cv]
                    assert pu_info is not None and pv_info is not None
                    pu_node, pu_eid = pu_info
                    pv_node, pv_eid = pv_info
                    path_u.append((cu, pu_node, pu_eid))
                    path_v.append((pv_node, cv, pv_eid))
                    cu = pu_node
                    cv = pv_node

                cycle_steps = path_u + list(reversed(path_v)) + [(v, u, eid)]
                ring_pts: list[tuple[float, float]] = []
                for src, dst, step_eid in cycle_steps:
                    seg_pts = oriented_pts(step_eid, src, dst)
                    if not ring_pts:
                        ring_pts.extend(seg_pts)
                    else:
                        ring_pts.extend(seg_pts[1:])
                if _is_valid_closed_ring(ring_pts, tol=tol):
                    closed_count += 1

    return closed_count, dangling_endpoint_count


def _fallback_entity_bbox(entities: Sequence[Any]) -> tuple[float, float, float, float] | None:
    """Best-effort bbox fallback if `ezdxf.bbox.extents` raises."""
    xs: list[float] = []
    ys: list[float] = []

    def add_pt(x: float, y: float) -> None:
        if math.isfinite(x) and math.isfinite(y):
            xs.append(x)
            ys.append(y)

    for ent in entities:
        dtype = ent.dxftype()
        try:
            if dtype == "LINE":
                add_pt(float(ent.dxf.start.x), float(ent.dxf.start.y))
                add_pt(float(ent.dxf.end.x), float(ent.dxf.end.y))
            elif dtype in ("CIRCLE", "ARC"):
                cx, cy = float(ent.dxf.center.x), float(ent.dxf.center.y)
                r = float(ent.dxf.radius)
                add_pt(cx - r, cy - r)
                add_pt(cx + r, cy + r)
            elif dtype == "LWPOLYLINE":
                for px, py in ent.get_points("xy"):
                    add_pt(float(px), float(py))
            elif dtype == "POLYLINE":
                for p in ent.points():
                    add_pt(float(p[0]), float(p[1]))
            elif dtype == "POINT":
                add_pt(float(ent.dxf.location.x), float(ent.dxf.location.y))
            elif dtype in ("TEXT", "MTEXT") and ent.dxf.hasattr("insert"):
                add_pt(float(ent.dxf.insert.x), float(ent.dxf.insert.y))
        except (AttributeError, TypeError, ValueError):
            continue

    if not xs or not ys:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def _audit_samples(records: Sequence[Any]) -> list[str]:
    return [
        str(rec.message) if hasattr(rec, "message") else str(rec)
        for rec in records[:MAX_AUDIT_SAMPLES]
    ]


def _validate_api_numeric_args(
    min_entities: int,
    measurement_tol: float,
    expected_measurements: Sequence[float],
    expected_insunits: int | None = None,
) -> list[float]:
    if expected_insunits is not None and (
        isinstance(expected_insunits, bool) or not isinstance(expected_insunits, int)
    ):
        raise ValueError("expected_insunits must be an int or None")
    if isinstance(min_entities, bool) or not isinstance(min_entities, int) or min_entities < 0:
        raise ValueError(f"min_entities must be an integer >= 0, got {min_entities!r}")
    if (
        isinstance(measurement_tol, bool)
        or not isinstance(measurement_tol, (int, float))
        or not math.isfinite(float(measurement_tol))
        or float(measurement_tol) < 0.0
    ):
        raise ValueError(
            f"measurement_tol must be finite and >= 0, got {measurement_tol!r}"
        )

    validated_expected: list[float] = []
    for raw_val in expected_measurements:
        if isinstance(raw_val, bool) or not isinstance(raw_val, (int, float)):
            raise ValueError(
                f"expected_measurements entries must be finite numbers >= 0, got {raw_val!r}"
            )
        fval = float(raw_val)
        if not math.isfinite(fval) or fval < 0.0:
            raise ValueError(
                f"expected_measurements entries must be finite and >= 0, got {raw_val!r}"
            )
        validated_expected.append(fval)
    return validated_expected


def grade_dxf(
    dxf_path: str | Path,
    *,
    expected_insunits: int | None = None,
    min_entities: int = 1,
    require_closed_contour: bool = False,
    require_dimensions: bool = False,
    expected_measurements: Sequence[float] = (),
    measurement_tol: float = DEFAULT_MEASUREMENT_TOL,
    required_terms: Sequence[str] = (),
    roundtrip: bool = True,
) -> dict[str, Any]:
    """Grade a DXF file independently using stock `ezdxf`."""
    path = Path(dxf_path)
    if not path.is_file():
        raise FileNotFoundError(f"DXF file not found: {path}")
    validated_expected = _validate_api_numeric_args(
        min_entities=min_entities,
        measurement_tol=measurement_tol,
        expected_measurements=expected_measurements,
        expected_insunits=expected_insunits,
    )
    measurement_tol = float(measurement_tol)

    ezdxf, ezdxf_bbox, ezdxf_path = _import_ezdxf()

    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def base_result(
        *,
        dxfversion: str | None = None,
        insunits: int | None = None,
        metrics: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return _sanitize_json_value(
            {
                "ok": len(errors) == 0,
                "path": str(path),
                "dxfversion": dxfversion,
                "insunits": insunits,
                "metrics": metrics or {},
                "errors": errors,
                "warnings": warnings,
            }
        )

    try:
        doc = ezdxf.readfile(str(path))
    except PermissionError:
        raise
    except (ezdxf.DXFError, OSError, ValueError, UnicodeDecodeError, TypeError) as exc:
        errors.append(
            _make_error(
                "INVALID_DXF",
                f"Failed to parse DXF file: {exc}",
            )
        )
        return base_result()

    dxfversion: str | None = getattr(doc, "dxfversion", None)
    ac_code = _parse_ac_code(dxfversion)
    if ac_code is None or ac_code < MIN_DXF_VERSION_CODE:
        errors.append(
            _make_error(
                "DXF_VERSION",
                (
                    f"DXF version {dxfversion!r} is older than or incompatible with "
                    f"minimum AC{MIN_DXF_VERSION_CODE} (R2010)."
                ),
                measured=dxfversion,
                minimum=f"AC{MIN_DXF_VERSION_CODE}",
            )
        )

    # INSUNITS check
    raw_insunits = doc.header.get("$INSUNITS", None)
    insunits: int | None = None
    if raw_insunits is not None and not isinstance(raw_insunits, bool):
        try:
            insunits = int(raw_insunits)
        except (TypeError, ValueError):
            insunits = None
    if expected_insunits is not None and insunits != expected_insunits:
        errors.append(
            _make_error(
                "INSUNITS_MISMATCH",
                f"Expected $INSUNITS={expected_insunits}, found {raw_insunits!r}.",
                measured=insunits,
                expected=expected_insunits,
            )
        )

    # Inspect modelspace BEFORE doc.audit() mutates/repairs entities.
    msp = doc.modelspace()
    entities = list(msp)
    entity_count = len(entities)
    type_counts = dict(sorted(Counter(ent.dxftype() for ent in entities).items()))

    # P2-8: Explicit non-finite modelspace geometry sweep before bbox/contour/audit checks.
    nonfinite_errors = _sweep_nonfinite_geometry(doc, entities)
    if nonfinite_errors:
        errors.extend(nonfinite_errors)

    if entity_count < min_entities:
        errors.append(
            _make_error(
                "EMPTY_DXF",
                f"Modelspace has {entity_count} entities, below minimum {min_entities}.",
                measured=entity_count,
                minimum=min_entities,
            )
        )

    # EXTENTS check (D-008 two-sided + C14 strict sanitization)
    extmin_xy = _extract_xy(doc.header.get("$EXTMIN", None))
    extmax_xy = _extract_xy(doc.header.get("$EXTMAX", None))
    safe_extmin = _sanitize_xy(extmin_xy)
    safe_extmax = _sanitize_xy(extmax_xy)
    computed_bbox: tuple[float, float, float, float] | None = None

    if entity_count > 0:
        try:
            bbox = ezdxf_bbox.extents(msp, fast=False)
            if bbox.has_data:
                bx0, by0 = float(bbox.extmin.x), float(bbox.extmin.y)
                bx1, by1 = float(bbox.extmax.x), float(bbox.extmax.y)
                if all(math.isfinite(v) for v in (bx0, by0, bx1, by1)):
                    computed_bbox = (bx0, by0, bx1, by1)
        except Exception as exc:  # pragma: no cover - defensive fallback
            warnings.append(
                {
                    "code": "BBOX_FALLBACK",
                    "message": f"ezdxf.bbox.extents failed ({exc}); using entity fallback.",
                }
            )
            computed_bbox = _fallback_entity_bbox(entities)

    if extmin_xy is None or extmax_xy is None:
        errors.append(
            _make_error(
                "EXTENTS_MISMATCH",
                "Missing or invalid $EXTMIN/$EXTMAX header variables.",
                extmin=safe_extmin,
                extmax=safe_extmax,
            )
        )
    elif safe_extmin is None or safe_extmax is None:
        errors.append(
            _make_error(
                "EXTENTS_MISMATCH",
                (
                    "$EXTMIN/$EXTMAX header coordinates must be finite "
                    f"(got extmin={extmin_xy!r}, extmax={extmax_xy!r})."
                ),
                extmin=safe_extmin,
                extmax=safe_extmax,
            )
        )
    elif safe_extmin[0] > safe_extmax[0] or safe_extmin[1] > safe_extmax[1]:
        errors.append(
            _make_error(
                "EXTENTS_MISMATCH",
                f"$EXTMIN {tuple(safe_extmin)} exceeds $EXTMAX {tuple(safe_extmax)}.",
                extmin=safe_extmin,
                extmax=safe_extmax,
            )
        )
    else:
        ext_span_x = safe_extmax[0] - safe_extmin[0]
        ext_span_y = safe_extmax[1] - safe_extmin[1]
        if computed_bbox is not None:
            bx0, by0, bx1, by1 = computed_bbox
            comp_span_x = max(bx1 - bx0, 1.0)
            comp_span_y = max(by1 - by0, 1.0)
            max_allowed_x = max(EXTENTS_MAX_SPAN_FLOOR, EXTENTS_MAX_SPAN_MULTIPLIER * comp_span_x)
            max_allowed_y = max(EXTENTS_MAX_SPAN_FLOOR, EXTENTS_MAX_SPAN_MULTIPLIER * comp_span_y)
            if (
                safe_extmin[0] > bx0 + EXTENTS_TOLERANCE
                or safe_extmin[1] > by0 + EXTENTS_TOLERANCE
                or safe_extmax[0] < bx1 - EXTENTS_TOLERANCE
                or safe_extmax[1] < by1 - EXTENTS_TOLERANCE
            ):
                errors.append(
                    _make_error(
                        "EXTENTS_MISMATCH",
                        (
                            f"$EXTMIN/$EXTMAX ({tuple(safe_extmin)} .. {tuple(safe_extmax)}) "
                            f"do not enclose modelspace bbox ({bx0:.3f}, {by0:.3f}) .. "
                            f"({bx1:.3f}, {by1:.3f}) within tolerance {EXTENTS_TOLERANCE}."
                        ),
                        extmin=safe_extmin,
                        extmax=safe_extmax,
                        computed_bbox=list(computed_bbox),
                        tolerance=EXTENTS_TOLERANCE,
                    )
                )
            elif ext_span_x > max_allowed_x or ext_span_y > max_allowed_y:
                errors.append(
                    _make_error(
                        "EXTENTS_MISMATCH",
                        (
                            f"$EXTMIN/$EXTMAX span ({ext_span_x:.3f}, {ext_span_y:.3f}) "
                            f"exceeds upper bound ({max_allowed_x:.3f}, {max_allowed_y:.3f}) "
                            f"for modelspace bbox ({bx0:.3f}, {by0:.3f}) .. ({bx1:.3f}, {by1:.3f})."
                        ),
                        extmin=safe_extmin,
                        extmax=safe_extmax,
                        computed_bbox=list(computed_bbox),
                        ext_span=[ext_span_x, ext_span_y],
                        max_allowed_span=[max_allowed_x, max_allowed_y],
                    )
                )
        elif ext_span_x > EXTENTS_MAX_SPAN_FLOOR or ext_span_y > EXTENTS_MAX_SPAN_FLOOR:
            errors.append(
                _make_error(
                    "EXTENTS_MISMATCH",
                    (
                        f"$EXTMIN/$EXTMAX span ({ext_span_x:.3f}, {ext_span_y:.3f}) "
                        f"exceeds maximum empty-drawing span {EXTENTS_MAX_SPAN_FLOOR}."
                    ),
                    extmin=safe_extmin,
                    extmax=safe_extmax,
                    ext_span=[ext_span_x, ext_span_y],
                    max_allowed_span=[EXTENTS_MAX_SPAN_FLOOR, EXTENTS_MAX_SPAN_FLOOR],
                )
            )

    # Closed contour & outer profile check (C11, C12, P2-7)
    closed_contour_count, dangling_endpoint_count = _analyze_contours(
        doc, entities, ezdxf_path, tol=CONTOUR_CLOSE_TOLERANCE
    )
    if require_closed_contour:
        if closed_contour_count == 0:
            errors.append(
                _make_error(
                    "OPEN_CONTOUR",
                    (
                        "Expected at least one valid non-degenerate, non-self-intersecting "
                        "closed contour."
                    ),
                    closed_contour_count=closed_contour_count,
                    dangling_endpoint_count=dangling_endpoint_count,
                )
            )
        elif dangling_endpoint_count > 0:
            errors.append(
                _make_error(
                    "OPEN_CONTOUR",
                    (
                        f"Profile-layer open geometry has {dangling_endpoint_count} "
                        "dangling degree-1 endpoint(s)."
                    ),
                    closed_contour_count=closed_contour_count,
                    dangling_endpoint_count=dangling_endpoint_count,
                )
            )

    # DIMENSION integrity & measurement collection (C13 + P3-9 visible-only)
    dim_entities = [
        ent
        for ent in entities
        if ent.dxftype() == "DIMENSION" and not _is_entity_hidden(doc, ent)
    ]
    dim_measurements: list[float] = []
    corpus_chunks: list[str] = []

    for idx, dim in enumerate(dim_entities):
        dim_valid = True
        geom_name = getattr(dim.dxf, "geometry", None)
        if not isinstance(geom_name, str) or not geom_name or not geom_name.upper().startswith("*D"):
            dim_valid = False
            errors.append(
                _make_error(
                    "DIMENSION_INTEGRITY",
                    (
                        f"DIMENSION #{idx} geometry block {geom_name!r} must be a "
                        "non-empty anonymous '*D*' block."
                    ),
                    dimension_index=idx,
                    geometry_block=geom_name if isinstance(geom_name, str) else None,
                )
            )
        elif geom_name not in doc.blocks:
            dim_valid = False
            errors.append(
                _make_error(
                    "DIMENSION_INTEGRITY",
                    f"DIMENSION #{idx} references missing geometry block {geom_name!r}.",
                    dimension_index=idx,
                    geometry_block=geom_name,
                )
            )
        else:
            block_entities = list(doc.blocks.get(geom_name))
            if not block_entities:
                dim_valid = False
                errors.append(
                    _make_error(
                        "DIMENSION_INTEGRITY",
                        f"DIMENSION #{idx} geometry block {geom_name!r} is empty.",
                        dimension_index=idx,
                        geometry_block=geom_name,
                    )
                )

        meas: float | None = None
        try:
            raw_meas = dim.get_measurement()
            meas = _measurement_to_scalar(raw_meas)
        except Exception as exc:
            dim_valid = False
            errors.append(
                _make_error(
                    "DIMENSION_INTEGRITY",
                    f"DIMENSION #{idx} get_measurement() failed: {exc}",
                    dimension_index=idx,
                )
            )
        else:
            if meas is None or meas <= 0.0:
                dim_valid = False
                errors.append(
                    _make_error(
                        "DIMENSION_INTEGRITY",
                        (
                            f"DIMENSION #{idx} has non-scalar, non-positive, or non-finite "
                            f"measurement: {raw_meas!r}."
                        ),
                        dimension_index=idx,
                        measured=meas if (meas is not None and math.isfinite(meas)) else None,
                    )
                )

        # C13: Only collect measurements and searchable terms from valid scalar dimensions.
        if dim_valid and meas is not None and meas > 0.0:
            dim_measurements.append(meas)
            corpus_chunks.extend(_format_measurement_variants(meas))
            override_text = getattr(dim.dxf, "text", "") or ""
            if override_text:
                if "<>" in override_text:
                    for fmt in _format_measurement_variants(meas):
                        corpus_chunks.append(override_text.replace("<>", fmt))
                elif override_text.strip() != "<>":
                    corpus_chunks.append(override_text)

    if require_dimensions and len(dim_entities) == 0:
        errors.append(
            _make_error(
                "DIMENSION_INTEGRITY",
                "Expected at least one visible DIMENSION entity in modelspace, found 0.",
                dimension_count=0,
            )
        )

    for exp_val in validated_expected:
        if not any(abs(actual - exp_val) <= measurement_tol for actual in dim_measurements):
            errors.append(
                _make_error(
                    "DIMENSION_INTEGRITY",
                    (
                        f"Expected dimension measurement {exp_val} (+/- {measurement_tol}) "
                        f"not found in actual measurements {dim_measurements}."
                    ),
                    expected=exp_val,
                    tolerance=measurement_tol,
                    actual_measurements=dim_measurements,
                )
            )

    # Collect visible TEXT / MTEXT entities for MISSING_TERM (P3-9)
    text_entity_count = 0
    for ent in entities:
        dtype = ent.dxftype()
        if dtype not in ("TEXT", "MTEXT"):
            continue
        if _is_entity_hidden(doc, ent):
            continue
        if dtype == "TEXT":
            text_entity_count += 1
            corpus_chunks.append(str(getattr(ent.dxf, "text", "") or ""))
        elif dtype == "MTEXT":
            text_entity_count += 1
            try:
                corpus_chunks.append(str(ent.plain_text() or ""))
            except Exception:
                corpus_chunks.append(str(getattr(ent, "text", "") or ""))

    if required_terms:
        corpus_norm = _normalize_text(" ".join(corpus_chunks))
        for term in required_terms:
            term_norm = _normalize_text(term)
            if not term_norm:
                continue
            if not _term_matches_corpus(term, corpus_norm):
                errors.append(
                    _make_error(
                        "MISSING_TERM",
                        f"Required term {term!r} not found in visible DXF text or dimension measurements.",
                        term=term,
                    )
                )

    # Initial ezdxf audit
    auditor = doc.audit()
    audit_error_count = len(auditor.errors)
    audit_fix_count = len(auditor.fixes)
    if audit_error_count > 0:
        errors.append(
            _make_error(
                "DXF_AUDIT_ERROR",
                f"ezdxf audit reported {audit_error_count} error(s).",
                phase="initial",
                count=audit_error_count,
                samples=_audit_samples(auditor.errors),
            )
        )
    if audit_fix_count > 0:
        errors.append(
            _make_error(
                "DXF_AUDIT_FIX",
                f"ezdxf audit applied {audit_fix_count} fix(es).",
                phase="initial",
                count=audit_fix_count,
                samples=_audit_samples(auditor.fixes),
            )
        )

    # Roundtrip save + reopen audit
    roundtrip_checked = False
    rt_audit_error_count: int | None = None
    rt_audit_fix_count: int | None = None
    if roundtrip:
        roundtrip_checked = True
        try:
            with tempfile.TemporaryDirectory(prefix="sculta_dxf_oracle_") as tmpdir:
                rt_path = Path(tmpdir) / "roundtrip.dxf"
                doc.saveas(str(rt_path))
                rt_doc = ezdxf.readfile(str(rt_path))
                rt_auditor = rt_doc.audit()
                rt_audit_error_count = len(rt_auditor.errors)
                rt_audit_fix_count = len(rt_auditor.fixes)
                if rt_audit_error_count > 0:
                    errors.append(
                        _make_error(
                            "DXF_AUDIT_ERROR",
                            f"Roundtrip ezdxf audit reported {rt_audit_error_count} error(s).",
                            phase="roundtrip",
                            count=rt_audit_error_count,
                            samples=_audit_samples(rt_auditor.errors),
                        )
                    )
                if rt_audit_fix_count > 0:
                    errors.append(
                        _make_error(
                            "DXF_AUDIT_FIX",
                            f"Roundtrip ezdxf audit applied {rt_audit_fix_count} fix(es).",
                            phase="roundtrip",
                            count=rt_audit_fix_count,
                            samples=_audit_samples(rt_auditor.fixes),
                        )
                    )
        except Exception as exc:
            errors.append(
                _make_error(
                    "DXF_AUDIT_ERROR",
                    f"Roundtrip save/reopen failed: {exc}",
                    phase="roundtrip",
                )
            )

    metrics: dict[str, Any] = {
        "entity_count": entity_count,
        "entity_types": type_counts,
        "closed_contour_count": closed_contour_count,
        "dangling_endpoint_count": dangling_endpoint_count,
        "dimension_count": len(dim_entities),
        "dimension_measurements": dim_measurements,
        "text_entity_count": text_entity_count,
        "audit_errors": audit_error_count,
        "audit_fixes": audit_fix_count,
        "roundtrip_checked": roundtrip_checked,
        "roundtrip_audit_errors": rt_audit_error_count,
        "roundtrip_audit_fixes": rt_audit_fix_count,
        "extmin": safe_extmin,
        "extmax": safe_extmax,
        "computed_bbox": list(computed_bbox) if computed_bbox is not None else None,
    }
    return base_result(dxfversion=dxfversion, insunits=insunits, metrics=metrics)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Independent `ezdxf` structural oracle for Gate 2 DXF artifacts."
    )
    parser.add_argument("dxf", type=Path, help="Path to DXF file to verify")

    units_group = parser.add_mutually_exclusive_group()
    units_group.add_argument(
        "--expected-units",
        choices=sorted(UNIT_TO_INSUNITS.keys()),
        default=None,
        help="Expected drawing units mapped to $INSUNITS (mm=4, in=1, m=6, unitless=0)",
    )
    units_group.add_argument(
        "--expected-insunits",
        type=int,
        default=None,
        help="Expected integer $INSUNITS header code",
    )

    parser.add_argument(
        "--min-entities",
        type=int,
        default=1,
        help="Minimum number of modelspace entities (default: 1)",
    )
    parser.add_argument(
        "--require-closed-contour",
        action="store_true",
        help="Require valid closed contour(s) with no dangling profile endpoints",
    )
    parser.add_argument(
        "--require-dimensions",
        action="store_true",
        help="Require at least one valid visible DIMENSION entity",
    )
    parser.add_argument(
        "--expected-measurement",
        dest="expected_measurements",
        action="append",
        type=float,
        default=[],
        help="Expected dimension measurement value (finite >= 0, repeatable)",
    )
    parser.add_argument(
        "--measurement-tol",
        type=float,
        default=DEFAULT_MEASUREMENT_TOL,
        help=f"Tolerance for --expected-measurement (default: {DEFAULT_MEASUREMENT_TOL})",
    )
    parser.add_argument(
        "--required-term",
        dest="required_terms",
        action="append",
        default=[],
        help="Case-insensitive term required in visible TEXT/MTEXT/DIMENSION text (repeatable)",
    )
    parser.add_argument(
        "--no-roundtrip",
        action="store_true",
        help="Skip save-and-reopen roundtrip audit check",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON verdict (always enabled for structured oracle output)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.min_entities < 0:
        parser.error("--min-entities must be >= 0")
    if args.measurement_tol < 0.0 or not math.isfinite(args.measurement_tol):
        parser.error("--measurement-tol must be finite and >= 0")
    for val in args.expected_measurements:
        if val < 0.0 or not math.isfinite(val):
            parser.error("--expected-measurement must be finite and >= 0")

    expected_insunits = args.expected_insunits
    if args.expected_units is not None:
        expected_insunits = UNIT_TO_INSUNITS[args.expected_units]

    try:
        verdict = grade_dxf(
            args.dxf,
            expected_insunits=expected_insunits,
            min_entities=args.min_entities,
            require_closed_contour=args.require_closed_contour,
            require_dimensions=args.require_dimensions,
            expected_measurements=args.expected_measurements,
            measurement_tol=args.measurement_tol,
            required_terms=args.required_terms,
            roundtrip=not args.no_roundtrip,
        )
    except (FileNotFoundError, PermissionError, RuntimeError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, allow_nan=False), file=sys.stderr)
        return 2

    print(json.dumps(verdict, indent=2, allow_nan=False))
    return 0 if verdict["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
