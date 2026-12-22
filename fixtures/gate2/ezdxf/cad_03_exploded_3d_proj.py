#!/usr/bin/env python3
"""Deterministic ezdxf R2010 baseline generator for cad_03_exploded_3d_proj."""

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
    doc.layers.add("PROJECTION", color=5)
    msp = doc.modelspace()

    # Upper bracket orthographic projection matching `part_bracket_3d.sculta` / `part_bracket_ortho.svg`
    # placed at (x=10, y=75) in DXF Y-up space: 100x50 mm outer, 20x16 mm recess at x=50..70 y=92..108,
    # and exact frozen 32-vertex bore_a / bore_b contours.
    proj_pts = [(10.0, 75.0), (110.0, 75.0), (110.0, 125.0), (10.0, 125.0)]
    recess_pts = [(50.0, 92.0), (70.0, 92.0), (70.0, 108.0), (50.0, 108.0)]
    bore_a_pts = [
        (29.0, 100.0), (29.115, 101.17), (29.457, 102.296), (30.011, 103.333),
        (30.757, 104.243), (31.667, 104.989), (32.704, 105.543), (33.83, 105.885),
        (35.0, 106.0), (36.17, 105.885), (37.296, 105.543), (38.333, 104.989),
        (39.243, 104.243), (39.989, 103.333), (40.543, 102.296), (40.885, 101.17),
        (41.0, 100.0), (40.885, 98.83), (40.543, 97.704), (39.989, 96.667),
        (39.243, 95.757), (38.333, 95.011), (37.296, 94.457), (36.17, 94.115),
        (35.0, 94.0), (33.83, 94.115), (32.704, 94.457), (31.667, 95.011),
        (30.757, 95.757), (30.011, 96.667), (29.457, 97.704), (29.115, 98.83),
    ]
    bore_b_pts = [
        (79.0, 100.0), (79.115, 101.17), (79.457, 102.296), (80.011, 103.333),
        (80.757, 104.243), (81.667, 104.989), (82.704, 105.543), (83.83, 105.885),
        (85.0, 106.0), (86.17, 105.885), (87.296, 105.543), (88.333, 104.989),
        (89.243, 104.243), (89.989, 103.333), (90.543, 102.296), (90.885, 101.17),
        (91.0, 100.0), (90.885, 98.83), (90.543, 97.704), (89.989, 96.667),
        (89.243, 95.757), (88.333, 95.011), (87.296, 94.457), (86.17, 94.115),
        (85.0, 94.0), (83.83, 94.115), (82.704, 94.457), (81.667, 95.011),
        (80.757, 95.757), (80.011, 96.667), (79.457, 97.704), (79.115, 98.83),
    ]
    msp.add_lwpolyline(proj_pts, close=True, dxfattribs={"layer": "PROJECTION"})
    msp.add_lwpolyline(recess_pts, close=True, dxfattribs={"layer": "PROJECTION"})
    msp.add_lwpolyline(bore_a_pts, close=True, dxfattribs={"layer": "PROJECTION"})
    msp.add_lwpolyline(bore_b_pts, close=True, dxfattribs={"layer": "PROJECTION"})

    # Lower mating gasket plate on profile layer (100x38 mm, R3 fillets, two R5 bores)
    gasket_pts = [(10.0, 0.0), (110.0, 0.0), (110.0, 38.0), (10.0, 38.0)]
    gasket_filleted = _filleted_lwpoly_pts(gasket_pts, 3.0)
    msp.add_lwpolyline(gasket_filleted, format="xyb", close=True, dxfattribs={"layer": "OUTLINE"})
    msp.add_circle((35.0, 19.0), 5.0, dxfattribs={"layer": "OUTLINE"})
    msp.add_circle((85.0, 19.0), 5.0, dxfattribs={"layer": "OUTLINE"})
    _add_centerlines(msp, 35.0, 19.0, 5.0)
    _add_centerlines(msp, 85.0, 19.0, 5.0)

    hatch = msp.add_hatch(dxfattribs={"layer": "HATCH"})
    hatch.set_pattern_fill("ANSI31", scale=1.5, style=ezdxf.const.HATCH_STYLE_NORMAL)
    hatch.paths.add_polyline_path(
        gasket_filleted, is_closed=True, flags=ezdxf.const.BOUNDARY_PATH_EXTERNAL
    )
    for cx, cy, r in [(35.0, 19.0, 5.0), (85.0, 19.0, 5.0)]:
        ep = hatch.paths.add_edge_path(flags=ezdxf.const.BOUNDARY_PATH_OUTERMOST)
        ep.add_arc(center=(cx, cy), radius=r, start_angle=0.0, end_angle=360.0)

    d1 = msp.add_linear_dim(
        base=(60.0, 62.0), p1=(35.0, 100.0), p2=(85.0, 100.0),
        text="50.0", dxfattribs={"layer": "DIMS"},
    )
    d1.render()
    d2 = msp.add_linear_dim(
        base=(60.0, -14.0), p1=(10.0, 0.0), p2=(110.0, 0.0),
        text="100.0", dxfattribs={"layer": "DIMS"},
    )
    d2.render()
    d3 = msp.add_radius_dim(
        center=(35.0, 19.0), radius=5.0, angle=135.0,
        text="R5.0", dxfattribs={"layer": "DIMS"},
    )
    d3.render()

    mt = msp.add_mtext("Exploded Bracket Assembly 6061-T6", dxfattribs={"layer": "ANNO", "char_height": 3.5})
    mt.set_location((10.0, 134.0))
    _finalize_and_save(doc, out_path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 cad_03_exploded_3d_proj.py <out.dxf>")
    build(Path(sys.argv[1]))
