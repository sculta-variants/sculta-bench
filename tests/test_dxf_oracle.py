#!/usr/bin/env python3
"""Unit and integration tests for the independent `ezdxf` DXF oracle."""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import ezdxf
from ezdxf import bbox as ezdxf_bbox

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "oracles"))

import dxf_oracle  # noqa: E402

ORACLE_SCRIPT = REPO_ROOT / "oracles" / "dxf_oracle.py"
SCULTA_2D_BIN = REPO_ROOT.parent / "sculta-2d" / "target" / "debug" / "sculta-2d"


def _sync_extents(doc: ezdxf.document.Drawing, pad: float = 0.5) -> None:
    ext = ezdxf_bbox.extents(doc.modelspace(), fast=False)
    assert ext.has_data, "expected non-empty bbox for test fixture"
    mn = (ext.extmin.x - pad, ext.extmin.y - pad, 0.0)
    mx = (ext.extmax.x + pad, ext.extmax.y + pad, 0.0)
    # ezdxf 1.4.4 Drawing.update_extents() reads msp.dxf.extmin/extmax on saveas()
    # and skips exact (0, 0, 0) because bool(Vec3(0, 0, 0)) is False.
    if mn == (0.0, 0.0, 0.0):
        mn = (-1e-3, -1e-3, 0.0)
    if mx == (0.0, 0.0, 0.0):
        mx = (1e-3, 1e-3, 0.0)
    doc.modelspace().dxf.extmin = mn
    doc.modelspace().dxf.extmax = mx
    doc.header["$EXTMIN"] = mn
    doc.header["$EXTMAX"] = mx


def _new_clean_doc(version: str = "R2010", insunits: int = 4) -> ezdxf.document.Drawing:
    doc = ezdxf.new(version)
    doc.header["$INSUNITS"] = insunits
    return doc


def _error_codes(verdict: dict[str, Any]) -> set[str]:
    return {e["code"] for e in verdict["errors"]}


def _strict_json_loads(raw: str) -> Any:
    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Non-standard JSON constant: {token!r}")

    return json.loads(raw, parse_constant=_reject_constant)


def _replace_in_entities_section(dxf_text: str, old: str, new: str, count: int = 1) -> str:
    marker = "\nENTITIES\n"
    idx = dxf_text.find(marker)
    assert idx != -1, "ENTITIES section not found in DXF"
    head = dxf_text[:idx]
    tail = dxf_text[idx:]
    assert old in tail, f"{old!r} not found in ENTITIES section"
    return head + tail.replace(old, new, count)


class TestDxfOracleClean(unittest.TestCase):
    def test_closed_lwpolyline_with_text_and_mtext(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "plate.dxf"
            doc = _new_clean_doc(insunits=4)
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
            msp.add_text("Mounting Plate", dxfattribs={"insert": (10, 25), "height": 4.0})
            mt = msp.add_mtext("Material: 6061-T6\nFinish: Anodized", dxfattribs={"insert": (10, 15)})
            mt.dxf.char_height = 2.5
            _sync_extents(doc)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(
                p,
                expected_insunits=4,
                require_closed_contour=True,
                required_terms=["mounting   plate", "6061-t6", "anodized"],
            )
            self.assertTrue(verdict["ok"], verdict)
            self.assertEqual(verdict["dxfversion"], "AC1024")
            self.assertEqual(verdict["insunits"], 4)
            self.assertEqual(verdict["metrics"]["closed_contour_count"], 1)
            self.assertEqual(verdict["metrics"]["dangling_endpoint_count"], 0)
            self.assertEqual(verdict["metrics"]["audit_errors"], 0)
            self.assertEqual(verdict["metrics"]["audit_fixes"], 0)
            self.assertTrue(verdict["metrics"]["roundtrip_checked"])
            self.assertEqual(verdict["metrics"]["roundtrip_audit_errors"], 0)
            self.assertEqual(verdict["metrics"]["roundtrip_audit_fixes"], 0)

    def test_stitched_line_and_arc_filleted_contour(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "filleted.dxf"
            doc = _new_clean_doc(insunits=4)
            msp = doc.modelspace()
            r = 5.0
            w, h = 40.0, 20.0
            # Rounded rectangle: 4 LINE + 4 quarter-circle ARC segments
            msp.add_line((r, 0), (w - r, 0))
            msp.add_arc((w - r, r), radius=r, start_angle=270, end_angle=360)
            msp.add_line((w, r), (w, h - r))
            msp.add_arc((w - r, h - r), radius=r, start_angle=0, end_angle=90)
            msp.add_line((w - r, h), (r, h))
            msp.add_arc((r, h - r), radius=r, start_angle=90, end_angle=180)
            msp.add_line((0, h - r), (0, r))
            msp.add_arc((r, r), radius=r, start_angle=180, end_angle=270)
            _sync_extents(doc)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(p, require_closed_contour=True)
            self.assertTrue(verdict["ok"], verdict)
            self.assertEqual(verdict["metrics"]["closed_contour_count"], 1)
            self.assertEqual(verdict["metrics"]["dangling_endpoint_count"], 0)

    def test_linear_radial_and_diametric_dimensions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dims.dxf"
            doc = _new_clean_doc(insunits=4)
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
            msp.add_circle((50, 25), radius=10)
            d1 = msp.add_linear_dim(base=(0, 62), p1=(0, 0), p2=(100, 0))
            d1.render()
            d2 = msp.add_radius_dim(center=(50, 25), radius=10, angle=45)
            d2.render()
            d3 = msp.add_diameter_dim(center=(50, 25), radius=10, angle=135)
            d3.render()
            _sync_extents(doc, pad=1.0)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(
                p,
                expected_insunits=4,
                require_closed_contour=True,
                require_dimensions=True,
                expected_measurements=[100.0, 10.0, 20.0],
                required_terms=["100.0", "20"],
            )
            self.assertTrue(verdict["ok"], verdict)
            self.assertEqual(verdict["metrics"]["dimension_count"], 3)
            self.assertGreaterEqual(verdict["metrics"]["closed_contour_count"], 2)

    def test_valid_zeros_allowed_in_api(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "zeros.dxf"
            doc = _new_clean_doc(insunits=0)
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (50, 0), (50, 25), (0, 25)], close=True)
            d1 = msp.add_linear_dim(base=(0, 35), p1=(0, 0), p2=(50, 0))
            d1.render()
            _sync_extents(doc, pad=1.0)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(
                p,
                expected_insunits=0,
                min_entities=0,
                require_closed_contour=True,
                require_dimensions=True,
                expected_measurements=[50.0],
                measurement_tol=0.0,
            )
            self.assertTrue(verdict["ok"], verdict)


class TestDxfOracleContoursC11C12P27(unittest.TestCase):
    """Closure tests for C11 (ARC sweep/dedup), C12 (bulges/degenerate rings), and P2-7 (profile/curves/blocks)."""

    def test_c11_arc_full_turn_and_near_full_gap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 0 -> 360 full turn PASS
            p_full = Path(tmp) / "arc_0_360.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_arc((0, 0), radius=100, start_angle=0, end_angle=360)
            _sync_extents(doc)
            doc.saveas(p_full)
            v_full = dxf_oracle.grade_dxf(p_full, require_closed_contour=True)
            self.assertTrue(v_full["ok"], v_full)
            self.assertEqual(v_full["metrics"]["closed_contour_count"], 1)

            # 90 -> 450 full turn PASS
            p_shift = Path(tmp) / "arc_90_450.dxf"
            doc_s = _new_clean_doc(insunits=4)
            doc_s.modelspace().add_arc((0, 0), radius=50, start_angle=90, end_angle=450)
            _sync_extents(doc_s)
            doc_s.saveas(p_shift)
            v_shift = dxf_oracle.grade_dxf(p_shift, require_closed_contour=True)
            self.assertTrue(v_shift["ok"], v_shift)
            self.assertEqual(v_shift["metrics"]["closed_contour_count"], 1)

            # 0 -> 0 zero sweep FAIL
            p_zero = Path(tmp) / "arc_0_0.dxf"
            doc_z = _new_clean_doc(insunits=4)
            doc_z.modelspace().add_arc((0, 0), radius=100, start_angle=0, end_angle=0)
            doc_z.modelspace().dxf.extmin = (-101, -101, 0)
            doc_z.modelspace().dxf.extmax = (101, 101, 0)
            doc_z.saveas(p_zero)
            v_zero = dxf_oracle.grade_dxf(p_zero, require_closed_contour=True)
            self.assertFalse(v_zero["ok"], v_zero)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_zero))

            # 359.9999999 -> 0 tiny CCW arc FAIL
            p_tiny = Path(tmp) / "arc_tiny.dxf"
            doc_t = _new_clean_doc(insunits=4)
            doc_t.modelspace().add_arc((0, 0), radius=100, start_angle=359.9999999, end_angle=0)
            _sync_extents(doc_t)
            doc_t.saveas(p_tiny)
            v_tiny = dxf_oracle.grade_dxf(p_tiny, require_closed_contour=True)
            self.assertFalse(v_tiny["ok"], v_tiny)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_tiny))

            # 0 -> 359.995 on r=100 has chord gap ~0.00873 > 1e-3 -> FAIL
            p_gap = Path(tmp) / "arc_gap.dxf"
            doc_g = _new_clean_doc(insunits=4)
            doc_g.modelspace().add_arc((0, 0), radius=100, start_angle=0, end_angle=359.995)
            _sync_extents(doc_g)
            doc_g.saveas(p_gap)
            v_gap = dxf_oracle.grade_dxf(p_gap, require_closed_contour=True)
            self.assertFalse(v_gap["ok"], v_gap)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_gap))

            # 0 -> 359.9995 on r=100 has chord gap ~0.000873 <= 1e-3 -> PASS
            p_close_tol = Path(tmp) / "arc_close_tol.dxf"
            doc_c = _new_clean_doc(insunits=4)
            doc_c.modelspace().add_arc((0, 0), radius=100, start_angle=0, end_angle=359.9995)
            _sync_extents(doc_c)
            doc_c.saveas(p_close_tol)
            v_close_tol = dxf_oracle.grade_dxf(p_close_tol, require_closed_contour=True)
            self.assertTrue(v_close_tol["ok"], v_close_tol)
            self.assertEqual(v_close_tol["metrics"]["closed_contour_count"], 1)

    def test_r102_arc_and_ellipse_physical_endpoint_closure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. ARC(0, 0, r=100, 0->450): reopens as 0..90 quarter arc -> OPEN_CONTOUR
            p_over = Path(tmp) / "arc_0_450.dxf"
            doc_over = _new_clean_doc(insunits=4)
            doc_over.modelspace().add_arc((0, 0), radius=100, start_angle=0, end_angle=450)
            _sync_extents(doc_over)
            doc_over.saveas(p_over)
            reopened_arc = next(iter(ezdxf.readfile(str(p_over)).modelspace()))
            self.assertEqual([float(a) for a in reopened_arc.angles(3)], [0.0, 45.0, 90.0])
            v_over = dxf_oracle.grade_dxf(p_over, require_closed_contour=True)
            self.assertFalse(v_over["ok"], v_over)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_over))
            self.assertEqual(v_over["metrics"]["closed_contour_count"], 0)
            self.assertEqual(v_over["metrics"]["dangling_endpoint_count"], 2)

            # 2. High-radius ARC(0, 0, r=100000, 0->359.9999991): gap ~0.001571 > 1e-3 -> OPEN_CONTOUR
            p_hr_fail = Path(tmp) / "arc_hr_open.dxf"
            doc_hr_fail = _new_clean_doc(insunits=4)
            doc_hr_fail.modelspace().add_arc(
                (0, 0), radius=100000, start_angle=0, end_angle=359.9999991
            )
            _sync_extents(doc_hr_fail)
            doc_hr_fail.saveas(p_hr_fail)
            v_hr_fail = dxf_oracle.grade_dxf(p_hr_fail, require_closed_contour=True)
            self.assertFalse(v_hr_fail["ok"], v_hr_fail)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_hr_fail))
            self.assertEqual(v_hr_fail["metrics"]["closed_contour_count"], 0)
            self.assertEqual(v_hr_fail["metrics"]["dangling_endpoint_count"], 2)

            # 3. High-radius ARC threshold pair at r=100000: gap 0.0008 PASS vs 0.0012 FAIL
            for target_gap, expect_ok in ((0.0008, True), (0.0012, False)):
                with self.subTest(kind="arc", gap=target_gap):
                    end_deg = 360.0 - math.degrees(2.0 * math.asin(target_gap / (2.0 * 100000.0)))
                    p_arc_thr = Path(tmp) / f"arc_thr_{target_gap}.dxf"
                    doc_thr = _new_clean_doc(insunits=4)
                    doc_thr.modelspace().add_arc(
                        (0, 0), radius=100000, start_angle=0, end_angle=end_deg
                    )
                    _sync_extents(doc_thr)
                    doc_thr.saveas(p_arc_thr)
                    v_thr = dxf_oracle.grade_dxf(p_arc_thr, require_closed_contour=True)
                    if expect_ok:
                        self.assertTrue(v_thr["ok"], v_thr)
                        self.assertEqual(v_thr["metrics"]["closed_contour_count"], 1)
                    else:
                        self.assertFalse(v_thr["ok"], v_thr)
                        self.assertIn("OPEN_CONTOUR", _error_codes(v_thr))
                        self.assertEqual(v_thr["metrics"]["closed_contour_count"], 0)
                        self.assertEqual(v_thr["metrics"]["dangling_endpoint_count"], 2)

            # 4. High-radius ELLIPSE(a=10000, ratio=0.5, 0->tau-0.0000009): gap ~0.0045 > 1e-3 -> OPEN_CONTOUR
            p_ell_fail = Path(tmp) / "ell_hr_open.dxf"
            doc_ef = _new_clean_doc(insunits=4)
            doc_ef.modelspace().add_ellipse(
                (0, 0),
                major_axis=(10000, 0),
                ratio=0.5,
                start_param=0,
                end_param=math.tau - 0.0000009,
            )
            _sync_extents(doc_ef)
            doc_ef.saveas(p_ell_fail)
            v_ef = dxf_oracle.grade_dxf(p_ell_fail, require_closed_contour=True)
            self.assertFalse(v_ef["ok"], v_ef)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_ef))
            self.assertEqual(v_ef["metrics"]["closed_contour_count"], 0)
            self.assertEqual(v_ef["metrics"]["dangling_endpoint_count"], 2)

            # 5. High-radius ELLIPSE threshold pair at a=10000, ratio=0.5: gap 0.0008 PASS vs 0.0012 FAIL
            for delta, expect_ok in ((0.00000016, True), (0.00000024, False)):
                with self.subTest(kind="ellipse", delta=delta):
                    p_ell_thr = Path(tmp) / f"ell_thr_{delta}.dxf"
                    doc_et = _new_clean_doc(insunits=4)
                    doc_et.modelspace().add_ellipse(
                        (0, 0),
                        major_axis=(10000, 0),
                        ratio=0.5,
                        start_param=0,
                        end_param=math.tau - delta,
                    )
                    _sync_extents(doc_et)
                    doc_et.saveas(p_ell_thr)
                    v_et = dxf_oracle.grade_dxf(p_ell_thr, require_closed_contour=True)
                    if expect_ok:
                        self.assertTrue(v_et["ok"], v_et)
                        self.assertEqual(v_et["metrics"]["closed_contour_count"], 1)
                    else:
                        self.assertFalse(v_et["ok"], v_et)
                        self.assertIn("OPEN_CONTOUR", _error_codes(v_et))
                        self.assertEqual(v_et["metrics"]["closed_contour_count"], 0)
                        self.assertEqual(v_et["metrics"]["dangling_endpoint_count"], 2)

            # 6. ELLIPSE residual sweep (0 -> tau + 1.0) and tiny reverse wrap (tau-1e-7 -> 0) -> OPEN_CONTOUR
            for label, sp, ep, maj in (
                ("over_turn", 0.0, math.tau + 1.0, (10000, 0)),
                ("tiny_reverse", math.tau - 1e-7, 0.0, (100, 0)),
            ):
                with self.subTest(kind="ellipse", case=label):
                    p_bad_ell = Path(tmp) / f"ell_{label}.dxf"
                    doc_be = _new_clean_doc(insunits=4)
                    doc_be.modelspace().add_ellipse(
                        (0, 0), major_axis=maj, ratio=0.5, start_param=sp, end_param=ep
                    )
                    _sync_extents(doc_be)
                    doc_be.saveas(p_bad_ell)
                    v_be = dxf_oracle.grade_dxf(p_bad_ell, require_closed_contour=True)
                    self.assertFalse(v_be["ok"], v_be)
                    self.assertIn("OPEN_CONTOUR", _error_codes(v_be))
                    self.assertEqual(v_be["metrics"]["closed_contour_count"], 0)

            # 7. Full high-radius ELLIPSE (0 -> tau) -> PASS
            p_ell_full = Path(tmp) / "ell_hr_full.dxf"
            doc_efull = _new_clean_doc(insunits=4)
            doc_efull.modelspace().add_ellipse(
                (0, 0), major_axis=(10000, 0), ratio=0.5, start_param=0, end_param=math.tau
            )
            _sync_extents(doc_efull)
            doc_efull.saveas(p_ell_full)
            v_efull = dxf_oracle.grade_dxf(p_ell_full, require_closed_contour=True)
            self.assertTrue(v_efull["ok"], v_efull)
            self.assertEqual(v_efull["metrics"]["closed_contour_count"], 1)

    def test_c11_duplicate_arcs_fail_complementary_arcs_and_d_shape_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Duplicate 0 -> 90 arcs FAIL
            p_dup90 = Path(tmp) / "dup_arc_90.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_arc((0, 0), radius=50, start_angle=0, end_angle=90)
            doc.modelspace().add_arc((0, 0), radius=50, start_angle=0, end_angle=90)
            _sync_extents(doc)
            doc.saveas(p_dup90)
            v_dup90 = dxf_oracle.grade_dxf(p_dup90, require_closed_contour=True)
            self.assertFalse(v_dup90["ok"], v_dup90)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_dup90))

            # Duplicate 0 -> 180 arcs FAIL (P2-7)
            p_dup180 = Path(tmp) / "dup_arc_180.dxf"
            doc2 = _new_clean_doc(insunits=4)
            doc2.modelspace().add_arc((0, 0), radius=50, start_angle=0, end_angle=180)
            doc2.modelspace().add_arc((0, 0), radius=50, start_angle=0, end_angle=180)
            _sync_extents(doc2)
            doc2.saveas(p_dup180)
            v_dup180 = dxf_oracle.grade_dxf(p_dup180, require_closed_contour=True)
            self.assertFalse(v_dup180["ok"], v_dup180)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_dup180))

            # Complementary 0 -> 180 and 180 -> 360 semicircles PASS
            p_semi = Path(tmp) / "two_semicircles.dxf"
            doc3 = _new_clean_doc(insunits=4)
            doc3.modelspace().add_arc((0, 0), radius=50, start_angle=0, end_angle=180)
            doc3.modelspace().add_arc((0, 0), radius=50, start_angle=180, end_angle=360)
            _sync_extents(doc3)
            doc3.saveas(p_semi)
            v_semi = dxf_oracle.grade_dxf(p_semi, require_closed_contour=True)
            self.assertTrue(v_semi["ok"], v_semi)
            self.assertEqual(v_semi["metrics"]["closed_contour_count"], 1)

            # Arc + chord LINE ("D" shape) PASS
            p_dshape = Path(tmp) / "arc_chord.dxf"
            doc4 = _new_clean_doc(insunits=4)
            doc4.modelspace().add_arc((0, 0), radius=50, start_angle=0, end_angle=180)
            doc4.modelspace().add_line((-50, 0), (50, 0))
            _sync_extents(doc4)
            doc4.saveas(p_dshape)
            v_dshape = dxf_oracle.grade_dxf(p_dshape, require_closed_contour=True)
            self.assertTrue(v_dshape["ok"], v_dshape)
            self.assertEqual(v_dshape["metrics"]["closed_contour_count"], 1)

    def test_c12_bulged_polylines_pass_and_degenerate_rings_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 2-bulged-vertex LWPOLYLINE circle PASS
            p_bulge = Path(tmp) / "lw_bulge.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_lwpolyline([(0, 0, 1), (10, 0, 1)], format="xyb", close=True)
            _sync_extents(doc)
            doc.saveas(p_bulge)
            v_bulge = dxf_oracle.grade_dxf(p_bulge, require_closed_contour=True)
            self.assertTrue(v_bulge["ok"], v_bulge)
            self.assertEqual(v_bulge["metrics"]["closed_contour_count"], 1)

            # 2-bulged-vertex 2D POLYLINE circle PASS
            p_pl2d = Path(tmp) / "pl2d_bulge.dxf"
            doc_pl = _new_clean_doc(insunits=4)
            doc_pl.modelspace().add_polyline2d(
                [(0, 0, 0, 0, 1), (10, 0, 0, 0, 1)], format="xyseb", close=True
            )
            _sync_extents(doc_pl)
            doc_pl.saveas(p_pl2d)
            v_pl2d = dxf_oracle.grade_dxf(p_pl2d, require_closed_contour=True)
            self.assertTrue(v_pl2d["ok"], v_pl2d)
            self.assertEqual(v_pl2d["metrics"]["closed_contour_count"], 1)

            # 2 straight vertices LWPOLYLINE close=True FAIL
            p_two = Path(tmp) / "lw_two_straight.dxf"
            doc2 = _new_clean_doc(insunits=4)
            doc2.modelspace().add_lwpolyline([(0, 0), (10, 0)], close=True)
            _sync_extents(doc2)
            doc2.saveas(p_two)
            v_two = dxf_oracle.grade_dxf(p_two, require_closed_contour=True)
            self.assertFalse(v_two["ok"], v_two)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_two))

            # Collinear closed LWPOLYLINE FAIL
            p_col = Path(tmp) / "lw_collinear.dxf"
            doc3 = _new_clean_doc(insunits=4)
            doc3.modelspace().add_lwpolyline([(0, 0), (50, 0), (100, 0)], close=True)
            _sync_extents(doc3)
            doc3.saveas(p_col)
            v_col = dxf_oracle.grade_dxf(p_col, require_closed_contour=True)
            self.assertFalse(v_col["ok"], v_col)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_col))

            # Collinear LINE walk (0,0)->(10,0)->(20,0)->(0,0) FAIL
            p_col_lines = Path(tmp) / "lines_collinear.dxf"
            doc4 = _new_clean_doc(insunits=4)
            doc4.modelspace().add_line((0, 0), (10, 0))
            doc4.modelspace().add_line((10, 0), (20, 0))
            doc4.modelspace().add_line((20, 0), (0, 0))
            _sync_extents(doc4)
            doc4.saveas(p_col_lines)
            v_col_lines = dxf_oracle.grade_dxf(p_col_lines, require_closed_contour=True)
            self.assertFalse(v_col_lines["ok"], v_col_lines)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_col_lines))

            # 1e-7 sliver LWPOLYLINE FAIL
            p_sliver = Path(tmp) / "lw_sliver.dxf"
            doc5 = _new_clean_doc(insunits=4)
            doc5.modelspace().add_lwpolyline([(0, 0), (100, 0), (50, 1e-7)], close=True)
            _sync_extents(doc5)
            doc5.saveas(p_sliver)
            v_sliver = dxf_oracle.grade_dxf(p_sliver, require_closed_contour=True)
            self.assertFalse(v_sliver["ok"], v_sliver)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_sliver))

            # Bowtie self-intersecting LWPOLYLINE FAIL (asymmetric nonzero area too)
            p_bow_lw = Path(tmp) / "bowtie_lw.dxf"
            doc6 = _new_clean_doc(insunits=4)
            doc6.modelspace().add_lwpolyline([(0, 0), (10, 10), (10, 0), (0, 4)], close=True)
            _sync_extents(doc6)
            doc6.saveas(p_bow_lw)
            v_bow_lw = dxf_oracle.grade_dxf(p_bow_lw, require_closed_contour=True)
            self.assertFalse(v_bow_lw["ok"], v_bow_lw)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_bow_lw))

            # Bowtie self-intersecting LINE loop FAIL
            p_bow_ln = Path(tmp) / "bowtie_lines.dxf"
            doc7 = _new_clean_doc(insunits=4)
            doc7.modelspace().add_line((0, 0), (10, 10))
            doc7.modelspace().add_line((10, 10), (10, 0))
            doc7.modelspace().add_line((10, 0), (0, 10))
            doc7.modelspace().add_line((0, 10), (0, 0))
            _sync_extents(doc7)
            doc7.saveas(p_bow_ln)
            v_bow_ln = dxf_oracle.grade_dxf(p_bow_ln, require_closed_contour=True)
            self.assertFalse(v_bow_ln["ok"], v_bow_ln)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_bow_ln))

            # Valid ordinary triangle LINEs PASS
            p_tri = Path(tmp) / "triangle_lines.dxf"
            doc8 = _new_clean_doc(insunits=4)
            doc8.modelspace().add_line((0, 0), (20, 0))
            doc8.modelspace().add_line((20, 0), (10, 15))
            doc8.modelspace().add_line((10, 15), (0, 0))
            _sync_extents(doc8)
            doc8.saveas(p_tri)
            v_tri = dxf_oracle.grade_dxf(p_tri, require_closed_contour=True)
            self.assertTrue(v_tri["ok"], v_tri)
            self.assertEqual(v_tri["metrics"]["closed_contour_count"], 1)

            # Valid 3D POLYLINE closed contour PASS
            p_3d = Path(tmp) / "poly3d.dxf"
            doc9 = _new_clean_doc(insunits=4)
            doc9.modelspace().add_polyline3d(
                [(0, 0, 0), (20, 0, 0), (20, 15, 0), (0, 15, 0)], close=True
            )
            _sync_extents(doc9)
            doc9.saveas(p_3d)
            v_3d = dxf_oracle.grade_dxf(p_3d, require_closed_contour=True)
            self.assertTrue(v_3d["ok"], v_3d)
            self.assertEqual(v_3d["metrics"]["closed_contour_count"], 1)

    def test_p27_open_outline_with_bolt_hole_fails_and_ellipse_spline_insert_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Open outer outline (5 mm gap) + closed bolt-hole CIRCLE -> FAIL
            p_bolt = Path(tmp) / "open_with_hole.dxf"
            doc = _new_clean_doc(insunits=4)
            msp = doc.modelspace()
            msp.add_line((0, 0), (100, 0))
            msp.add_line((100, 0), (100, 60))
            msp.add_line((100, 60), (0, 60))
            msp.add_line((0, 60), (0, 5))  # 5 mm gap at (0,5)-(0,0)
            msp.add_circle((50, 30), radius=6)
            _sync_extents(doc)
            doc.saveas(p_bolt)
            v_bolt = dxf_oracle.grade_dxf(p_bolt, require_closed_contour=True)
            self.assertFalse(v_bolt["ok"], v_bolt)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_bolt))
            self.assertEqual(v_bolt["metrics"]["closed_contour_count"], 1)
            self.assertEqual(v_bolt["metrics"]["dangling_endpoint_count"], 2)

            # Open outer LWPOLYLINE + closed bolt-hole CIRCLE -> FAIL
            p_bolt_lw = Path(tmp) / "open_lw_with_hole.dxf"
            doc_blw = _new_clean_doc(insunits=4)
            msp_blw = doc_blw.modelspace()
            msp_blw.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=False)
            msp_blw.add_circle((50, 30), radius=6)
            _sync_extents(doc_blw)
            doc_blw.saveas(p_bolt_lw)
            v_bolt_lw = dxf_oracle.grade_dxf(p_bolt_lw, require_closed_contour=True)
            self.assertFalse(v_bolt_lw["ok"], v_bolt_lw)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_bolt_lw))
            self.assertEqual(v_bolt_lw["metrics"]["dangling_endpoint_count"], 2)

            # Closed profile + open annotation/centerline/hatch lines & dashed line -> PASS
            p_anno = Path(tmp) / "closed_plus_anno.dxf"
            doc_a = _new_clean_doc(insunits=4)
            doc_a.layers.add("CENTERLINE")
            doc_a.layers.add("HATCH")
            doc_a.linetypes.add("DASHED", pattern=[0.6, 0.4, -0.2])
            msp_a = doc_a.modelspace()
            msp_a.add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True)
            msp_a.add_line((-5, 30), (105, 30), dxfattribs={"layer": "CENTERLINE"})
            msp_a.add_line((10, 0), (0, 10), dxfattribs={"layer": "HATCH"})
            msp_a.add_line((50, -5), (50, 65), dxfattribs={"linetype": "DASHED"})
            _sync_extents(doc_a)
            doc_a.saveas(p_anno)
            v_anno = dxf_oracle.grade_dxf(p_anno, require_closed_contour=True)
            self.assertTrue(v_anno["ok"], v_anno)
            self.assertEqual(v_anno["metrics"]["dangling_endpoint_count"], 0)

            # Full ELLIPSE -> PASS
            p_ell = Path(tmp) / "full_ellipse.dxf"
            doc_e = _new_clean_doc(insunits=4)
            doc_e.modelspace().add_ellipse(
                center=(0, 0), major_axis=(30, 0), ratio=0.5, start_param=0, end_param=math.tau
            )
            _sync_extents(doc_e)
            doc_e.saveas(p_ell)
            v_ell = dxf_oracle.grade_dxf(p_ell, require_closed_contour=True)
            self.assertTrue(v_ell["ok"], v_ell)
            self.assertEqual(v_ell["metrics"]["closed_contour_count"], 1)

            # Partial ELLIPSE alone -> FAIL
            p_ell_part = Path(tmp) / "partial_ellipse.dxf"
            doc_ep = _new_clean_doc(insunits=4)
            doc_ep.modelspace().add_ellipse(
                center=(0, 0), major_axis=(30, 0), ratio=0.5, start_param=0, end_param=math.pi
            )
            _sync_extents(doc_ep)
            doc_ep.saveas(p_ell_part)
            v_ell_part = dxf_oracle.grade_dxf(p_ell_part, require_closed_contour=True)
            self.assertFalse(v_ell_part["ok"], v_ell_part)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_ell_part))

            # Closed SPLINE -> PASS
            p_sp = Path(tmp) / "closed_spline.dxf"
            doc_sp = _new_clean_doc(insunits=4)
            doc_sp.modelspace().add_spline([(0, 0), (20, 0), (20, 20), (0, 20), (0, 0)])
            _sync_extents(doc_sp)
            doc_sp.saveas(p_sp)
            v_sp = dxf_oracle.grade_dxf(p_sp, require_closed_contour=True)
            self.assertTrue(v_sp["ok"], v_sp)
            self.assertEqual(v_sp["metrics"]["closed_contour_count"], 1)

            # Open SPLINE alone -> FAIL
            p_sp_open = Path(tmp) / "open_spline.dxf"
            doc_spo = _new_clean_doc(insunits=4)
            doc_spo.modelspace().add_open_spline([(0, 0), (10, 15), (20, 15), (30, 0)])
            _sync_extents(doc_spo)
            doc_spo.saveas(p_sp_open)
            v_spo = dxf_oracle.grade_dxf(p_sp_open, require_closed_contour=True)
            self.assertFalse(v_spo["ok"], v_spo)
            self.assertIn("OPEN_CONTOUR", _error_codes(v_spo))

            # Closed LWPOLYLINE inside INSERT block -> PASS
            p_ins = Path(tmp) / "insert_block.dxf"
            doc_i = _new_clean_doc(insunits=4)
            blk = doc_i.blocks.new(name="BRACKET_PROFILE")
            blk.add_lwpolyline([(0, 0), (40, 0), (40, 25), (0, 25)], close=True)
            doc_i.modelspace().add_blockref("BRACKET_PROFILE", insert=(10, 10))
            _sync_extents(doc_i)
            doc_i.saveas(p_ins)
            v_ins = dxf_oracle.grade_dxf(p_ins, require_closed_contour=True)
            self.assertTrue(v_ins["ok"], v_ins)
            self.assertEqual(v_ins["metrics"]["closed_contour_count"], 1)


class TestDxfOracleNegativeControls(unittest.TestCase):
    def test_invalid_dxf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "corrupt.dxf"
            p.write_text("NOT A VALID DXF\n\x00\x01\xff", encoding="latin-1")

            verdict = dxf_oracle.grade_dxf(p)
            self.assertFalse(verdict["ok"])
            self.assertIn("INVALID_DXF", _error_codes(verdict))

    def test_empty_dxf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "empty.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().dxf.extmin = (-0.5, -0.5, 0.0)
            doc.modelspace().dxf.extmax = (0.5, 0.5, 0.0)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(p, min_entities=1)
            self.assertFalse(verdict["ok"])
            self.assertIn("EMPTY_DXF", _error_codes(verdict))
            self.assertNotIn("EXTENTS_MISMATCH", _error_codes(verdict))

    def test_dxf_version_r12_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "r12.dxf"
            doc = ezdxf.new("R12")
            msp = doc.modelspace()
            msp.add_line((0, 0), (10, 0))
            _sync_extents(doc)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(p, roundtrip=False)
            self.assertFalse(verdict["ok"])
            self.assertIn("DXF_VERSION", _error_codes(verdict))
            self.assertEqual(verdict["dxfversion"], "AC1009")

    def test_dxf_audit_error_and_fix_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "audit_fix.dxf"
            doc = _new_clean_doc(insunits=4)
            msp = doc.modelspace()
            line = msp.add_line((0, 0), (20, 0))
            line.dxf.linetype = "NONEXISTENT_LTYPE_XYZ"
            _sync_extents(doc)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(p)
            self.assertFalse(verdict["ok"])
            codes = _error_codes(verdict)
            self.assertTrue(
                "DXF_AUDIT_FIX" in codes or "DXF_AUDIT_ERROR" in codes,
                f"Expected audit error/fix, got {verdict}",
            )

    def test_dxf_audit_phases_independent_initial_and_roundtrip(self) -> None:
        """Critic note: assert initial vs roundtrip audit phases and counts independently."""
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "audit_phase.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_line((0, 0), (10, 0))
            _sync_extents(doc)
            doc.saveas(p)

            clean_auditor = mock.Mock(errors=[], fixes=[])
            rt_auditor = mock.Mock(
                errors=[mock.Mock(message="rt broken handle")],
                fixes=[mock.Mock(message="rt repaired ref")],
            )
            init_auditor = mock.Mock(
                errors=[mock.Mock(message="init broken handle")],
                fixes=[mock.Mock(message="init fix 1"), mock.Mock(message="init fix 2")],
            )

            orig_readfile = ezdxf.readfile

            # 1. Roundtrip-only error & fix (initial clean)
            call_count = 0

            def patched_rt_only(path_str: str):
                nonlocal call_count
                call_count += 1
                loaded = orig_readfile(path_str)
                loaded.audit = (  # type: ignore[method-assign]
                    (lambda: clean_auditor) if call_count == 1 else (lambda: rt_auditor)
                )
                return loaded

            with mock.patch.object(ezdxf, "readfile", side_effect=patched_rt_only):
                v_rt = dxf_oracle.grade_dxf(p, roundtrip=True)

            self.assertFalse(v_rt["ok"])
            self.assertEqual(v_rt["metrics"]["audit_errors"], 0)
            self.assertEqual(v_rt["metrics"]["audit_fixes"], 0)
            self.assertEqual(v_rt["metrics"]["roundtrip_audit_errors"], 1)
            self.assertEqual(v_rt["metrics"]["roundtrip_audit_fixes"], 1)
            audit_errs = [
                e for e in v_rt["errors"] if e["code"] in ("DXF_AUDIT_ERROR", "DXF_AUDIT_FIX")
            ]
            self.assertEqual(len(audit_errs), 2)
            self.assertTrue(all(e["phase"] == "roundtrip" for e in audit_errs), audit_errs)

            # 2. Initial-only error & fixes (roundtrip clean)
            call_count = 0

            def patched_init_only(path_str: str):
                nonlocal call_count
                call_count += 1
                loaded = orig_readfile(path_str)
                loaded.audit = (  # type: ignore[method-assign]
                    (lambda: init_auditor) if call_count == 1 else (lambda: clean_auditor)
                )
                return loaded

            with mock.patch.object(ezdxf, "readfile", side_effect=patched_init_only):
                v_init = dxf_oracle.grade_dxf(p, roundtrip=True)

            self.assertFalse(v_init["ok"])
            self.assertEqual(v_init["metrics"]["audit_errors"], 1)
            self.assertEqual(v_init["metrics"]["audit_fixes"], 2)
            self.assertEqual(v_init["metrics"]["roundtrip_audit_errors"], 0)
            self.assertEqual(v_init["metrics"]["roundtrip_audit_fixes"], 0)
            init_errs = [
                e for e in v_init["errors"] if e["code"] in ("DXF_AUDIT_ERROR", "DXF_AUDIT_FIX")
            ]
            self.assertEqual(len(init_errs), 2)
            self.assertTrue(all(e["phase"] == "initial" for e in init_errs), init_errs)

    def test_insunits_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "inches.dxf"
            doc = _new_clean_doc(insunits=1)
            doc.modelspace().add_line((0, 0), (10, 0))
            _sync_extents(doc)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(p, expected_insunits=4)
            self.assertFalse(verdict["ok"])
            self.assertIn("INSUNITS_MISMATCH", _error_codes(verdict))
            self.assertEqual(verdict["insunits"], 1)

    def test_extents_mismatch_two_sided_d008_and_p38(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Extents too small
            p_small = Path(tmp) / "small_ext.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_line((0, 0), (100, 50))
            doc.modelspace().dxf.extmin = (-1.0, -1.0, 0.0)
            doc.modelspace().dxf.extmax = (10.0, 10.0, 0.0)
            doc.saveas(p_small)

            verdict_small = dxf_oracle.grade_dxf(p_small)
            self.assertFalse(verdict_small["ok"])
            self.assertIn("EXTENTS_MISMATCH", _error_codes(verdict_small))

            # 2. Stock ezdxf.new() 1e20 / -1e20 unset sentinel -> FAIL
            p_unset = Path(tmp) / "unset_ext.dxf"
            doc2 = _new_clean_doc(insunits=4)
            doc2.modelspace().add_line((0, 0), (10, 10))
            doc2.saveas(p_unset)

            verdict_unset = dxf_oracle.grade_dxf(p_unset)
            self.assertFalse(verdict_unset["ok"])
            self.assertIn("EXTENTS_MISMATCH", _error_codes(verdict_unset))

            # 3. Huge +/-1e9 extents -> FAIL (D-008 / P3-8)
            p_huge = Path(tmp) / "huge_ext.dxf"
            doc3 = _new_clean_doc(insunits=4)
            doc3.modelspace().add_circle((50, 30), radius=10)
            doc3.modelspace().dxf.extmin = (-1e9, -1e9, 0.0)
            doc3.modelspace().dxf.extmax = (1e9, 1e9, 0.0)
            doc3.saveas(p_huge)

            verdict_huge = dxf_oracle.grade_dxf(p_huge)
            self.assertFalse(verdict_huge["ok"], verdict_huge)
            self.assertIn("EXTENTS_MISMATCH", _error_codes(verdict_huge))

            # 4. Sheet-framed A4 extents around 100x60 part -> PASS (D-008)
            p_a4 = Path(tmp) / "a4_ext.dxf"
            doc4 = _new_clean_doc(insunits=4)
            doc4.modelspace().add_lwpolyline([(0, 0), (100, 0), (100, 60), (0, 60)], close=True)
            doc4.modelspace().dxf.extmin = (-35.0, -35.0, 0.0)
            doc4.modelspace().dxf.extmax = (262.0, 175.0, 0.0)
            doc4.saveas(p_a4)

            verdict_a4 = dxf_oracle.grade_dxf(p_a4, require_closed_contour=True)
            self.assertTrue(verdict_a4["ok"], verdict_a4)

    def test_open_contour_lwpolyline_and_line_chain(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_poly = Path(tmp) / "open_poly.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_lwpolyline([(0, 0), (10, 0), (10, 10), (0, 10)], close=False)
            _sync_extents(doc)
            doc.saveas(p_poly)

            verdict_poly = dxf_oracle.grade_dxf(p_poly, require_closed_contour=True)
            self.assertFalse(verdict_poly["ok"])
            self.assertIn("OPEN_CONTOUR", _error_codes(verdict_poly))

            p_lines = Path(tmp) / "open_chain.dxf"
            doc2 = _new_clean_doc(insunits=4)
            msp2 = doc2.modelspace()
            msp2.add_line((0, 0), (10, 0))
            msp2.add_line((10, 0), (10, 10))
            msp2.add_line((10, 10), (0, 10))
            msp2.add_line((0, 10), (0, 0.1))
            _sync_extents(doc2)
            doc2.saveas(p_lines)

            verdict_lines = dxf_oracle.grade_dxf(p_lines, require_closed_contour=True)
            self.assertFalse(verdict_lines["ok"])
            self.assertIn("OPEN_CONTOUR", _error_codes(verdict_lines))

    def test_duplicate_line_not_treated_as_closed_contour(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dup_line.dxf"
            doc = _new_clean_doc(insunits=4)
            msp = doc.modelspace()
            msp.add_line((0, 0), (10, 0))
            msp.add_line((10, 0), (0, 0))
            _sync_extents(doc)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(p, require_closed_contour=True)
            self.assertFalse(verdict["ok"])
            self.assertIn("OPEN_CONTOUR", _error_codes(verdict))

    def test_c13_dimension_blocks_ordinate_zero_and_tolerance(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Missing dimension when required
            p_none = Path(tmp) / "no_dim.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_circle((0, 0), radius=5)
            _sync_extents(doc)
            doc.saveas(p_none)

            v_none = dxf_oracle.grade_dxf(p_none, require_dimensions=True)
            self.assertFalse(v_none["ok"])
            self.assertIn("DIMENSION_INTEGRITY", _error_codes(v_none))

            # 2. Empty *D* geometry block
            p_empty_blk = Path(tmp) / "empty_dim_blk.dxf"
            doc2 = _new_clean_doc(insunits=4)
            msp2 = doc2.modelspace()
            msp2.add_line((0, 0), (50, 0))
            dim_override = msp2.add_linear_dim(base=(0, 10), p1=(0, 0), p2=(50, 0))
            dim_override.render()
            blk_name = dim_override.dimension.dxf.geometry
            blk = doc2.blocks.get(blk_name)
            for e in list(blk):
                blk.delete_entity(e)
            _sync_extents(doc2)
            doc2.saveas(p_empty_blk)

            v_empty_blk = dxf_oracle.grade_dxf(p_empty_blk, require_dimensions=True)
            self.assertFalse(v_empty_blk["ok"])
            self.assertIn("DIMENSION_INTEGRITY", _error_codes(v_empty_blk))

            # 3. Missing *D* block reference
            p_missing_blk = Path(tmp) / "missing_dim_blk.dxf"
            doc3 = _new_clean_doc(insunits=4)
            msp3 = doc3.modelspace()
            msp3.add_line((0, 0), (50, 0))
            dim_override3 = msp3.add_linear_dim(base=(0, 10), p1=(0, 0), p2=(50, 0))
            dim_override3.render()
            dim_override3.dimension.dxf.geometry = "*D999"
            _sync_extents(doc3)
            doc3.saveas(p_missing_blk)

            v_missing_blk = dxf_oracle.grade_dxf(p_missing_blk, require_dimensions=True)
            self.assertFalse(v_missing_blk["ok"])
            self.assertIn("DIMENSION_INTEGRITY", _error_codes(v_missing_blk))

            # 4. C13: Unrelated non-*D block OTHER containing geometry -> FAIL
            p_other = Path(tmp) / "other_dim_blk.dxf"
            doc_other = _new_clean_doc(insunits=4)
            other_blk = doc_other.blocks.new(name="OTHER")
            other_blk.add_line((1, 1), (3, 3))
            msp_o = doc_other.modelspace()
            msp_o.add_line((0, 0), (50, 0))
            d_other = msp_o.add_linear_dim(base=(0, 20), p1=(0, 0), p2=(50, 0))
            d_other.render()
            d_other.dimension.dxf.geometry = "OTHER"
            _sync_extents(doc_other)
            doc_other.saveas(p_other)

            v_other = dxf_oracle.grade_dxf(
                p_other, require_dimensions=True, expected_measurements=[50.0]
            )
            self.assertFalse(v_other["ok"], v_other)
            self.assertIn("DIMENSION_INTEGRITY", _error_codes(v_other))
            self.assertEqual(v_other["metrics"]["dimension_measurements"], [])

            # 5. C13: Ordinate dimension Vec3(30, 40, 0) -> FAIL (neither [50] nor term "50")
            p_ord = Path(tmp) / "ordinate_dim.dxf"
            doc_ord = _new_clean_doc(insunits=4)
            msp_ord = doc_ord.modelspace()
            msp_ord.add_circle((30, 40), radius=5)
            d_ord = msp_ord.add_ordinate_dim(
                feature_location=(30, 40), offset=(10, 10), dtype=1
            )
            d_ord.render()
            _sync_extents(doc_ord, pad=2.0)
            doc_ord.saveas(p_ord)

            v_ord = dxf_oracle.grade_dxf(
                p_ord,
                require_dimensions=True,
                expected_measurements=[50.0],
                required_terms=["50"],
            )
            self.assertFalse(v_ord["ok"], v_ord)
            self.assertIn("DIMENSION_INTEGRITY", _error_codes(v_ord))
            self.assertIn("MISSING_TERM", _error_codes(v_ord))
            self.assertEqual(v_ord["metrics"]["dimension_measurements"], [])

            # 6. Zero-length dimension -> FAIL
            p_zero_dim = Path(tmp) / "zero_dim.dxf"
            doc_z = _new_clean_doc(insunits=4)
            msp_z = doc_z.modelspace()
            msp_z.add_circle((0, 0), radius=5)
            d_z = msp_z.add_linear_dim(base=(0, 10), p1=(5, 0), p2=(5, 0))
            d_z.render()
            _sync_extents(doc_z, pad=1.0)
            doc_z.saveas(p_zero_dim)

            v_z = dxf_oracle.grade_dxf(p_zero_dim, require_dimensions=True)
            self.assertFalse(v_z["ok"], v_z)
            self.assertIn("DIMENSION_INTEGRITY", _error_codes(v_z))

            # 7. Tolerance boundary checks
            p_tol = Path(tmp) / "tol_dim.dxf"
            doc4 = _new_clean_doc(insunits=4)
            msp4 = doc4.modelspace()
            msp4.add_line((0, 0), (50, 0))
            d4 = msp4.add_linear_dim(base=(0, 10), p1=(0, 0), p2=(50, 0))
            d4.render()
            _sync_extents(doc4)
            doc4.saveas(p_tol)

            v_in_tol = dxf_oracle.grade_dxf(
                p_tol,
                require_dimensions=True,
                expected_measurements=[50.15],
                measurement_tol=0.15,
            )
            self.assertTrue(v_in_tol["ok"], v_in_tol)

            v_out_tol = dxf_oracle.grade_dxf(
                p_tol,
                require_dimensions=True,
                expected_measurements=[50.16],
                measurement_tol=0.15,
            )
            self.assertFalse(v_out_tol["ok"])
            self.assertIn("DIMENSION_INTEGRITY", _error_codes(v_out_tol))

    def test_p31_missing_term_token_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "term_boundaries.dxf"
            doc = _new_clean_doc(insunits=4)
            msp = doc.modelspace()
            msp.add_text("Alpha Part R60", dxfattribs={"insert": (0, 0), "height": 3.0})
            msp.add_line((0, 0), (1000, 0))
            d = msp.add_linear_dim(base=(0, 20), p1=(0, 0), p2=(1000, 0))
            d.render()
            _sync_extents(doc, pad=1.0)
            doc.saveas(p)

            # R6 must NOT match R60; 100 must NOT match 1000.0
            verdict = dxf_oracle.grade_dxf(p, required_terms=["alpha", "R6", "100"])
            self.assertFalse(verdict["ok"], verdict)
            missing = [e["term"] for e in verdict["errors"] if e["code"] == "MISSING_TERM"]
            self.assertEqual(missing, ["R6", "100"])

            # Exact tokens R60 and 1000.0 MUST match
            verdict_ok = dxf_oracle.grade_dxf(p, required_terms=["alpha part", "R60", "1000.0"])
            self.assertTrue(verdict_ok["ok"], verdict_ok)

    def test_p39_hidden_off_frozen_layers_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "hidden_layers.dxf"
            doc = _new_clean_doc(insunits=4)
            frozen_layer = doc.layers.add("FROZEN_ANNO")
            frozen_layer.freeze()
            off_layer = doc.layers.add("OFF_ANNO")
            off_layer.off()

            msp = doc.modelspace()
            msp.add_circle((0, 0), radius=10)
            msp.add_text(
                "SECRET_FROZEN",
                dxfattribs={"insert": (0, 0), "height": 3.0, "layer": "FROZEN_ANNO"},
            )
            msp.add_mtext(
                "SECRET_OFF",
                dxfattribs={"insert": (0, 5), "layer": "OFF_ANNO"},
            )
            msp.add_text(
                "SECRET_INVIS",
                dxfattribs={"insert": (0, 8), "height": 3.0, "invisible": 1},
            )
            d_hidden = msp.add_linear_dim(
                base=(0, 20),
                p1=(0, 0),
                p2=(25, 0),
                dxfattribs={"layer": "OFF_ANNO"},
            )
            d_hidden.render()
            _sync_extents(doc, pad=1.0)
            doc.saveas(p)

            verdict = dxf_oracle.grade_dxf(
                p,
                require_dimensions=True,
                required_terms=["SECRET_FROZEN", "SECRET_OFF", "SECRET_INVIS", "25"],
            )
            self.assertFalse(verdict["ok"], verdict)
            self.assertIn("DIMENSION_INTEGRITY", _error_codes(verdict))
            self.assertEqual(verdict["metrics"]["text_entity_count"], 0)
            self.assertEqual(verdict["metrics"]["dimension_count"], 0)
            missing = [e["term"] for e in verdict["errors"] if e["code"] == "MISSING_TERM"]
            self.assertEqual(missing, ["SECRET_FROZEN", "SECRET_OFF", "SECRET_INVIS", "25"])

    def test_p28_nonfinite_modelspace_geometry_and_strict_json(self) -> None:
        cases = [
            ("line_end", "LINE", "nan"),
            ("circle_radius", "CIRCLE", "nan"),
            ("lwpolyline_vertex", "LWPOLYLINE", "nan"),
            ("dimension_defpoint", "DIMENSION", "nan"),
            ("insert_scale", "INSERT", "inf"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for case, expected_type, bad_literal in cases:
                with self.subTest(case=case):
                    p = Path(tmp) / f"nan_{case}.dxf"
                    doc = _new_clean_doc(insunits=4)
                    msp = doc.modelspace()
                    if case == "line_end":
                        msp.add_lwpolyline([(0, 0), (50, 0), (50, 30), (0, 30)], close=True)
                        msp.add_line((10, 10), (77.125, 33))
                        token = "77.125"
                    elif case == "circle_radius":
                        msp.add_circle((0, 0), radius=12.375)
                        token = "12.375"
                    elif case == "lwpolyline_vertex":
                        msp.add_lwpolyline([(0, 0), (33.625, 0), (33.625, 20), (0, 20)], close=True)
                        token = "33.625"
                    elif case == "dimension_defpoint":
                        msp.add_lwpolyline([(0, 0), (50, 0), (50, 20), (0, 20)], close=True)
                        dim = msp.add_linear_dim(base=(0, 30), p1=(0, 0), p2=(55.75, 0))
                        dim.render()
                        token = "55.75"
                    else:
                        blk = doc.blocks.new(name="PART_SCALE")
                        blk.add_circle((0, 0), radius=5)
                        msp.add_blockref("PART_SCALE", insert=(0, 0), dxfattribs={"xscale": 2.375})
                        token = "2.375"

                    _sync_extents(doc, pad=1.0)
                    doc.saveas(p)
                    mutated = _replace_in_entities_section(
                        p.read_text(encoding="utf-8"), token, bad_literal, 1
                    )
                    p.write_text(mutated, encoding="utf-8")

                    proc = subprocess.run(
                        [
                            sys.executable,
                            str(ORACLE_SCRIPT),
                            str(p),
                            "--expected-units",
                            "mm",
                            "--require-closed-contour",
                            "--json",
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 3, proc.stdout + proc.stderr)
                    payload = _strict_json_loads(proc.stdout)
                    self.assertFalse(payload["ok"])
                    invalid_errs = [e for e in payload["errors"] if e["code"] == "INVALID_DXF"]
                    self.assertGreaterEqual(len(invalid_errs), 1, payload)
                    self.assertTrue(
                        any(
                            e.get("entity_type") == expected_type and bool(e.get("handle"))
                            for e in invalid_errs
                        ),
                        invalid_errs,
                    )

    def test_c14_nonfinite_api_args_and_extmin_strict_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "circle.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_circle((0, 0), radius=5.0)
            _sync_extents(doc, pad=0.5)
            doc.saveas(p)

            # API rejects NaN/Inf/negative numeric parameters with ValueError
            for bad_val in (float("nan"), float("inf"), float("-inf"), -1.0):
                with self.assertRaises(ValueError):
                    dxf_oracle.grade_dxf(p, expected_measurements=[bad_val])
                with self.assertRaises(ValueError):
                    dxf_oracle.grade_dxf(p, measurement_tol=bad_val)
            with self.assertRaises(ValueError):
                dxf_oracle.grade_dxf(p, min_entities=-1)
            for bad_insunits in (float("nan"), True, False, 4.0, "mm"):
                with self.assertRaises(ValueError):
                    dxf_oracle.grade_dxf(p, expected_insunits=bad_insunits)  # type: ignore[arg-type]

            # CLI rejects --expected-measurement nan / inf / negative with exit 2
            for bad_flag_args in (
                ["--expected-measurement", "nan"],
                ["--expected-measurement", "inf"],
                ["--expected-measurement", "-5"],
                ["--measurement-tol", "nan"],
                ["--measurement-tol", "inf"],
                ["--measurement-tol", "-0.1"],
                ["--min-entities", "-1"],
            ):
                proc_bad = subprocess.run(
                    [sys.executable, str(ORACLE_SCRIPT), str(p), *bad_flag_args],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc_bad.returncode, 2, (bad_flag_args, proc_bad.stderr))

            # C14: Replace $EXTMIN group 10 value -5.5 with nan -> exit 3 + strict JSON
            p_nan_ext = Path(tmp) / "nan_extmin.dxf"
            raw = p.read_text(encoding="utf-8")
            self.assertIn("-5.5", raw)
            p_nan_ext.write_text(raw.replace("-5.5", "nan", 1), encoding="utf-8")

            proc_ext = subprocess.run(
                [sys.executable, str(ORACLE_SCRIPT), str(p_nan_ext), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc_ext.returncode, 3, proc_ext.stdout + proc_ext.stderr)
            payload = _strict_json_loads(proc_ext.stdout)
            self.assertFalse(payload["ok"])
            self.assertIn("EXTENTS_MISMATCH", _error_codes(payload))
            self.assertIsNone(payload["metrics"]["extmin"])
            ext_errs = [e for e in payload["errors"] if e["code"] == "EXTENTS_MISMATCH"]
            self.assertTrue(all(e.get("extmin") is None for e in ext_errs), ext_errs)

    def test_parse_ac_code_handles_non_standard_versions(self) -> None:
        self.assertIsNone(dxf_oracle._parse_ac_code(None))
        self.assertIsNone(dxf_oracle._parse_ac_code("UNKNOWN"))
        self.assertEqual(dxf_oracle._parse_ac_code("AC1024"), 1024)
        self.assertEqual(dxf_oracle._parse_ac_code("ac1032"), 1032)

    def test_r3_r2_02_tiny_positive_residual_after_full_turn(self) -> None:
        cases = [
            # (name, builder, expect_ok, expect_closed)
            ("arc_360_0005", lambda m: m.add_arc((0, 0), 100, 0, 360.0005), False, 0),
            ("arc_0_0005", lambda m: m.add_arc((0, 0), 100, 0, 0.0005), False, 0),
            ("arc_359_9995", lambda m: m.add_arc((0, 0), 100, 0, 359.9995), True, 1),
            ("arc_rev_near_full", lambda m: m.add_arc((0, 0), 100, 10, 9.9995), True, 1),
            ("arc_rev_tiny_cross", lambda m: m.add_arc((0, 0), 100, 359.9999999, 0), False, 0),
            ("arc_360_plus_1e11", lambda m: m.add_arc((0, 0), 100, 0, 360.0 + 1e-11), False, 0),
            (
                "ell_tau_plus_1e5",
                lambda m: m.add_ellipse(
                    (0, 0), major_axis=(100, 0), ratio=0.5, start_param=0, end_param=math.tau + 1e-5
                ),
                False,
                0,
            ),
            (
                "ell_0_1e5",
                lambda m: m.add_ellipse(
                    (0, 0), major_axis=(100, 0), ratio=0.5, start_param=0, end_param=1e-5
                ),
                False,
                0,
            ),
            (
                "ell_tau_minus_1e5",
                lambda m: m.add_ellipse(
                    (0, 0), major_axis=(100, 0), ratio=0.5, start_param=0, end_param=math.tau - 1e-5
                ),
                True,
                1,
            ),
            (
                "ell_tau_plus_1e11",
                lambda m: m.add_ellipse(
                    (0, 0), major_axis=(100, 0), ratio=0.5, start_param=0, end_param=math.tau + 1e-11
                ),
                False,
                0,
            ),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for name, builder, expect_ok, expect_closed in cases:
                with self.subTest(case=name):
                    p = Path(tmp) / f"{name}.dxf"
                    doc = _new_clean_doc(insunits=4)
                    builder(doc.modelspace())
                    _sync_extents(doc, pad=0.5)
                    doc.saveas(p)

                    verdict = dxf_oracle.grade_dxf(
                        p,
                        expected_insunits=4,
                        require_closed_contour=True,
                        roundtrip=True,
                    )
                    self.assertEqual(verdict["ok"], expect_ok, (name, verdict))
                    self.assertEqual(
                        verdict["metrics"]["closed_contour_count"], expect_closed, (name, verdict)
                    )
                    if not expect_ok:
                        self.assertIn("OPEN_CONTOUR", _error_codes(verdict), (name, verdict))


class TestDxfOracleCli(unittest.TestCase):
    def test_cli_exit_0_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "ok.dxf"
            doc = _new_clean_doc(insunits=4)
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (40, 0), (40, 20), (0, 20)], close=True)
            d = msp.add_linear_dim(base=(0, 28), p1=(0, 0), p2=(40, 0))
            d.render()
            msp.add_text("Bracket", dxfattribs={"insert": (5, 8), "height": 2.5})
            _sync_extents(doc, pad=1.0)
            doc.saveas(p)

            proc = subprocess.run(
                [
                    sys.executable,
                    str(ORACLE_SCRIPT),
                    str(p),
                    "--expected-units",
                    "mm",
                    "--require-closed-contour",
                    "--require-dimensions",
                    "--expected-measurement",
                    "40",
                    "--required-term",
                    "bracket",
                    "--json",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr + proc.stdout)
            payload = _strict_json_loads(proc.stdout)
            self.assertTrue(payload["ok"])

    def test_cli_exit_2_missing_file_and_bad_args(self) -> None:
        proc_missing = subprocess.run(
            [sys.executable, str(ORACLE_SCRIPT), "/nonexistent/path/does_not_exist.dxf"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_missing.returncode, 2)

        proc_bad = subprocess.run(
            [
                sys.executable,
                str(ORACLE_SCRIPT),
                "foo.dxf",
                "--expected-units",
                "mm",
                "--expected-insunits",
                "4",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_bad.returncode, 2)

    def test_cli_exit_3_structural_and_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p_corrupt = Path(tmp) / "bad.dxf"
            p_corrupt.write_text("garbage content", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(ORACLE_SCRIPT), str(p_corrupt), "--json"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 3, proc.stderr)
            payload = _strict_json_loads(proc.stdout)
            self.assertFalse(payload["ok"])
            self.assertIn("INVALID_DXF", _error_codes(payload))

            p_open = Path(tmp) / "open.dxf"
            doc = _new_clean_doc(insunits=4)
            doc.modelspace().add_line((0, 0), (10, 0))
            _sync_extents(doc)
            doc.saveas(p_open)

            proc2 = subprocess.run(
                [
                    sys.executable,
                    str(ORACLE_SCRIPT),
                    str(p_open),
                    "--require-closed-contour",
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc2.returncode, 3, proc2.stderr)
            payload2 = _strict_json_loads(proc2.stdout)
            self.assertIn("OPEN_CONTOUR", _error_codes(payload2))

    def test_cli_missing_ezdxf_exits_2(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dummy.dxf"
            p.write_text("", encoding="utf-8")
            with mock.patch.object(
                dxf_oracle,
                "_import_ezdxf",
                side_effect=RuntimeError("ezdxf is required"),
            ):
                rc = dxf_oracle.main([str(p)])
            self.assertEqual(rc, 2)


class TestDxfOracleLiveSculta2d(unittest.TestCase):
    def setUp(self) -> None:
        if not SCULTA_2D_BIN.is_file():
            if os.environ.get("SCULTA_BENCH_REQUIRE_TOOLS") == "1":
                self.fail(
                    f"SCULTA_BENCH_REQUIRE_TOOLS=1 but sculta-2d binary absent at {SCULTA_2D_BIN}"
                )
            self.skipTest("sculta-2d debug binary not built")

    def test_live_sculta2d_cad2d_recipe_export_all_three_themes(self) -> None:
        topic_proc = subprocess.run(
            [str(SCULTA_2D_BIN), "inspect", "--topic", "pack:cad2d", "--json"],
            capture_output=True,
            text=True,
            check=True,
        )
        base_recipe = json.loads(topic_proc.stdout)["recipe"]
        self.assertIsInstance(base_recipe, str)
        self.assertTrue(len(base_recipe.strip()) > 0)

        for theme in ("clean-light", "clean-dark", "blueprint"):
            with self.subTest(theme=theme):
                themed_recipe = re.sub(
                    r'theme\("[^"]+"\)', f'theme("{theme}")', base_recipe
                )
                self.assertIn(f'theme("{theme}")', themed_recipe)
                with tempfile.TemporaryDirectory() as tmp:
                    dxf_out = Path(tmp) / f"cad2d_{theme}.dxf"
                    export_proc = subprocess.run(
                        [
                            str(SCULTA_2D_BIN),
                            "export",
                            "-",
                            "--out",
                            str(dxf_out),
                            "--no-meta",
                            "--json",
                        ],
                        input=themed_recipe,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(
                        export_proc.returncode,
                        0,
                        f"sculta-2d export ({theme}) failed: "
                        f"stdout={export_proc.stdout} stderr={export_proc.stderr}",
                    )
                    self.assertTrue(dxf_out.is_file())

                    verdict = dxf_oracle.grade_dxf(
                        dxf_out,
                        expected_insunits=4,
                        min_entities=1,
                        require_closed_contour=True,
                        require_dimensions=True,
                        expected_measurements=(100.0, 6.0),
                        required_terms=("100.0", "R6.0"),
                        roundtrip=True,
                    )
                    self.assertTrue(verdict["ok"], json.dumps(verdict, indent=2))
                    self.assertEqual(verdict["dxfversion"], "AC1024")
                    self.assertEqual(verdict["insunits"], 4)
                    self.assertEqual(verdict["metrics"]["closed_contour_count"], 2)
                    self.assertEqual(verdict["metrics"]["dangling_endpoint_count"], 0)
                    self.assertEqual(verdict["metrics"]["dimension_count"], 2)
                    self.assertEqual(verdict["metrics"]["audit_errors"], 0)
                    self.assertEqual(verdict["metrics"]["audit_fixes"], 0)
                    self.assertEqual(verdict["metrics"]["roundtrip_audit_errors"], 0)
                    self.assertEqual(verdict["metrics"]["roundtrip_audit_fixes"], 0)
                    self.assertTrue(math.isfinite(verdict["metrics"]["extmin"][0]))


if __name__ == "__main__":
    unittest.main()
