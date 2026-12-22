#!/usr/bin/env python3
"""Deterministic ezdxf R2010 baseline generator for cad_04_flange_bolt_circle."""

from __future__ import annotations

import math
import sys
from pathlib import Path

import ezdxf
from ezdxf import bbox as ezdxf_bbox


def _filleted_lwpoly_pts(
    pts: list[tuple[float, float]], r: float
) -> list[tuple[float, float, float]]:
    """Return closed LWPOLYLINE (x, y, bulge) vertices for CCW 90-deg polygon corners with radius r."""
    bulge_90 = math.tan(math.pi / 8.0)
    n = len(pts)
    out: list[tuple[float, float, float]] = []
    for i in range(n):
        p_prev = pts[(i - 1) % n]
        p_cur = pts[i]
        p_next = pts[(i + 1) % n]
        vin_x, vin_y = p_cur[0] - p_prev[0], p_cur[1] - p_prev[1]
        vout_x, vout_y = p_next[0] - p_cur[0], p_next[1] - p_cur[1]
        lin = math.hypot(vin_x, vin_y)
        lout = math.hypot(vout_x, vout_y)
        uin_x, uin_y = vin_x / lin, vin_y / lin
        uout_x, uout_y = vout_x / lout, vout_y / lout
        cross = uin_x * uout_y - uin_y * uout_x
        b = bulge_90 if cross > 0.0 else -bulge_90
        out.append((p_cur[0] - r * uin_x, p_cur[1] - r * uin_y, b))
        out.append((p_cur[0] + r * uout_x, p_cur[1] + r * uout_y, 0.0))
    return out


def _finalize_and_save(doc: ezdxf.document.Drawing, out_path: Path) -> None:
    msp = doc.modelspace()
    box = ezdxf_bbox.extents(msp, fast=False)
    min_x = float(box.extmin.x) - 5.0
    min_y = float(box.extmin.y) - 5.0
    max_x = float(box.extmax.x) + 5.0
    max_y = float(box.extmax.y) + 5.0
    # D-008 ezdxf 1.4.4 guard: ensure neither extmin nor extmax is exact (0, 0, 0).
    if min_x == 0.0 and min_y == 0.0:
        min_x, min_y = -1.0, -1.0
    if max_x == 0.0 and max_y == 0.0:
        max_x, max_y = 1.0, 1.0
    doc.header["$EXTMIN"] = (min_x, min_y, 0.0)
    doc.header["$EXTMAX"] = (max_x, max_y, 0.0)
    msp.dxf.extmin = (min_x, min_y, 0.0)
    msp.dxf.extmax = (max_x, max_y, 0.0)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(out_path))


def _setup_doc() -> ezdxf.document.Drawing:
    doc = ezdxf.new("R2010", setup=True)
    doc.header["$INSUNITS"] = 4  # millimeters
    doc.layers.add("OUTLINE", color=7)
    doc.layers.add("CENTER", color=4, linetype="CENTER")
    doc.layers.add("HATCH", color=8)
    doc.layers.add("DIMS", color=3)
    doc.layers.add("ANNO", color=7)
    return doc


def _add_centerlines(msp, cx: float, cy: float, r: float) -> None:
    ext = r + 3.0
    msp.add_line((cx - ext, cy), (cx + ext, cy), dxfattribs={"layer": "CENTER"})
    msp.add_line((cx, cy - ext), (cx, cy + ext), dxfattribs={"layer": "CENTER"})


def build(out_path: Path) -> None:
    doc = _setup_doc()
    msp = doc.modelspace()
    pts = [
        (25.0, 0.0), (85.0, 0.0), (110.0, 25.0), (110.0, 85.0),
        (85.0, 110.0), (25.0, 110.0), (0.0, 85.0), (0.0, 25.0),
    ]
    msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": "OUTLINE"})
    msp.add_circle((55.0, 55.0), 20.0, dxfattribs={"layer": "OUTLINE"})
    _add_centerlines(msp, 55.0, 55.0, 20.0)
    for cx, cy in [(17.0, 30.0), (93.0, 30.0), (17.0, 80.0), (93.0, 80.0)]:
        msp.add_circle((cx, cy), 5.0, dxfattribs={"layer": "OUTLINE"})
        _add_centerlines(msp, cx, cy, 5.0)

    hatch = msp.add_hatch(dxfattribs={"layer": "HATCH"})
    hatch.set_pattern_fill("ANSI37", scale=2.0, style=ezdxf.const.HATCH_STYLE_NORMAL)
    hatch.paths.add_polyline_path(
        pts, is_closed=True, flags=ezdxf.const.BOUNDARY_PATH_EXTERNAL
    )
    for cx, cy, r in [
        (55.0, 55.0, 20.0),
        (17.0, 30.0, 5.0),
        (93.0, 30.0, 5.0),
        (17.0, 80.0, 5.0),
        (93.0, 80.0, 5.0),
    ]:
        ep = hatch.paths.add_edge_path(flags=ezdxf.const.BOUNDARY_PATH_OUTERMOST)
        ep.add_arc(center=(cx, cy), radius=r, start_angle=0.0, end_angle=360.0)

    d1 = msp.add_linear_dim(
        base=(55.0, -14.0), p1=(0.0, 0.0), p2=(110.0, 0.0),
        text="110.0", dxfattribs={"layer": "DIMS"},
    )
    d1.render()
    d2 = msp.add_linear_dim(
        base=(55.0, 122.0), p1=(17.0, 110.0), p2=(93.0, 110.0),
        text="76.0", dxfattribs={"layer": "DIMS"},
    )
    d2.render()
    d3 = msp.add_radius_dim(
        center=(55.0, 55.0), radius=20.0, angle=35.0,
        text="R20.0", dxfattribs={"layer": "DIMS"},
    )
    d3.render()

    mt = msp.add_mtext("Pipe Flange Plate Stainless 316L", dxfattribs={"layer": "ANNO", "char_height": 3.5})
    mt.set_location((118.0, 100.0))
    _finalize_and_save(doc, out_path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 cad_04_flange_bolt_circle.py <out.dxf>")
    build(Path(sys.argv[1]))
