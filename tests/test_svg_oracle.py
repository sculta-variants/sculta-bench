import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import oracles.svg_oracle as svg_oracle_mod
from oracles.svg_oracle import DEFAULT_BUNDLED_FONTS_DIR, grade_svg

BENCH_ROOT = Path(__file__).resolve().parent.parent
ORACLE_PATH = BENCH_ROOT / "oracles" / "svg_oracle.py"
SCULTA_2D_BIN = BENCH_ROOT.parent / "sculta-2d" / "target" / "debug" / "sculta-2d"


def _write_svg(tmpdir: Path, name: str, content: str) -> Path:
    p = tmpdir / name
    p.write_text(content, encoding="utf-8")
    return p


class SvgOracleTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="test_svg_oracle_")
        self.tmp = Path(self._td.name)

    def tearDown(self) -> None:
        self._td.cleanup()

    def _grade(self, name: str, content: str, **kwargs) -> dict:
        svg_path = _write_svg(self.tmp, name, content)
        return grade_svg(svg_path, **kwargs)

    # ------------------------------------------------------------------
    # INVALID_SVG & EMPTY_DOCUMENT
    # ------------------------------------------------------------------

    def test_invalid_svg_malformed_xml_non_svg_and_zero_viewport(self) -> None:
        v_bad = self._grade("bad.svg", "<svg><rect></svg>")
        self.assertFalse(v_bad["ok"])
        self.assertEqual(v_bad["errors"][0]["code"], "INVALID_SVG")

        v_html = self._grade("not_svg.svg", "<html><body>Hi</body></html>")
        self.assertFalse(v_html["ok"])
        self.assertEqual(v_html["errors"][0]["code"], "INVALID_SVG")

        v_zero = self._grade(
            "zero.svg",
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 0 100" width="0" height="100"/>',
        )
        self.assertFalse(v_zero["ok"])
        self.assertEqual(v_zero["errors"][0]["code"], "INVALID_SVG")

    def test_empty_document_backdrop_only_and_uniform_blank_png(self) -> None:
        v_empty = self._grade(
            "empty.svg",
            '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200">'
            '<rect x="0" y="0" width="300" height="200" fill="#ffffff"/>'
            "</svg>",
        )
        self.assertFalse(v_empty["ok"])
        self.assertIn("EMPTY_DOCUMENT", {e["code"] for e in v_empty["errors"]})

        # White-on-white element produces a completely uniform blank PNG.
        v_blank = self._grade(
            "blank.svg",
            '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200">'
            '<rect x="0" y="0" width="300" height="200" fill="#ffffff"/>'
            '<rect x="40" y="40" width="120" height="60" fill="#ffffff"/>'
            "</svg>",
            check_pixels=True,
        )
        self.assertFalse(v_blank["ok"])
        self.assertIn("EMPTY_DOCUMENT", {e["code"] for e in v_blank["errors"]})

    # ------------------------------------------------------------------
    # MISSING_TERM
    # ------------------------------------------------------------------

    def test_missing_term_and_case_insensitive_match(self) -> None:
        svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="140">
          <rect x="0" y="0" width="320" height="140" fill="#ffffff"/>
          <rect x="30" y="30" width="240" height="70" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <text x="150" y="70" text-anchor="middle" font-size="14" fill="#0f172a">Payment   Gateway</text>
        </svg>"""
        v_ok = self._grade(
            "term_ok.svg", svg, required_terms=["payment gateway"]
        )
        self.assertTrue(v_ok["ok"], v_ok["errors"])

        v_miss = self._grade(
            "term_miss.svg", svg, required_terms=["Payment Gateway", "Audit Ledger"]
        )
        self.assertFalse(v_miss["ok"])
        self.assertEqual([e["code"] for e in v_miss["errors"]], ["MISSING_TERM"])
        self.assertEqual(v_miss["errors"][0]["text"], "Audit Ledger")

    # ------------------------------------------------------------------
    # CLIPPING
    # ------------------------------------------------------------------

    def test_clipping_detected_and_negative_viewbox_clean(self) -> None:
        clipped_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120">
          <rect x="0" y="0" width="240" height="120" fill="#ffffff"/>
          <rect x="170" y="30" width="100" height="50" fill="#e2e8f0" stroke="#0f172a" stroke-width="1.5"/>
          <text x="200" y="60" font-size="14" fill="#0f172a">OverflowingLabelText</text>
        </svg>"""
        v_clip = self._grade("clipped.svg", clipped_svg)
        self.assertFalse(v_clip["ok"])
        self.assertIn("CLIPPING", {e["code"] for e in v_clip["errors"]})

        # Negative viewBox origin shifted cleanly by usvg must pass.
        neg_vb_svg = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="-100 -50 300 150" width="300" height="150">
          <rect x="-100" y="-50" width="300" height="150" fill="#ffffff"/>
          <rect x="-60" y="-20" width="140" height="60" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <text x="10" y="15" text-anchor="middle" font-size="14" fill="#0f172a">Shifted</text>
        </svg>"""
        v_ok = self._grade("neg_vb.svg", neg_vb_svg)
        self.assertTrue(v_ok["ok"], v_ok["errors"])

    # ------------------------------------------------------------------
    # TEXT_OVERLAP
    # ------------------------------------------------------------------

    def test_text_overlap_fails_distinct_texts_and_allows_tspan_siblings(self) -> None:
        overlap_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="300" height="120">
          <rect x="0" y="0" width="300" height="120" fill="#ffffff"/>
          <text x="60" y="60" font-size="16" fill="#0f172a">PrimaryLabel</text>
          <text x="80" y="62" font-size="16" fill="#0f172a">CollidingText</text>
        </svg>"""
        v_fail = self._grade("text_overlap.svg", overlap_svg)
        self.assertFalse(v_fail["ok"])
        self.assertIn("TEXT_OVERLAP", {e["code"] for e in v_fail["errors"]})

        tspan_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120">
          <rect x="0" y="0" width="320" height="120" fill="#ffffff"/>
          <text x="40" y="60" font-size="14" fill="#0f172a">
            <tspan font-weight="600">Alpha</tspan><tspan dx="6">Beta</tspan>
          </text>
        </svg>"""
        v_ok = self._grade("tspan_ok.svg", tspan_svg)
        self.assertTrue(v_ok["ok"], v_ok["errors"])

    # ------------------------------------------------------------------
    # TEXT_ON_LINE (unmasked FAIL vs opaque halo PASS vs SVG mask PASS)
    # ------------------------------------------------------------------

    def test_text_on_line_unmasked_fail_vs_opaque_halo_and_mask_pass(self) -> None:
        unmasked_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_fail = self._grade("tol_fail.svg", unmasked_svg)
        self.assertFalse(v_fail["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_fail["errors"]})

        # Vertical unmasked line through text must also fail.
        vert_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="220">
          <rect x="0" y="0" width="240" height="220" fill="#ffffff"/>
          <rect x="70" y="10" width="100" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="70" y="170" width="100" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 120 50 L 120 170" fill="none" stroke="#1e293b" stroke-width="2"/>
          <text x="120" y="114" text-anchor="middle" font-size="13" fill="#0f172a">Sync</text>
        </svg>"""
        v_vert = self._grade("tol_vert_fail.svg", vert_svg)
        self.assertFalse(v_vert["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_vert["errors"]})

        # Same geometry, now with an opaque background pill drawn AFTER line and BEFORE text.
        halo_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          <rect x="172" y="54" width="56" height="22" rx="4" fill="#ffffff" stroke="none"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_halo = self._grade("tol_halo.svg", halo_svg)
        self.assertTrue(v_halo["ok"], v_halo["errors"])

        # Same geometry masked via SVG <mask> cutout (D2 style).
        mask_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <defs>
            <mask id="cut" maskUnits="userSpaceOnUse" x="0" y="0" width="400" height="140">
              <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
              <rect x="172" y="54" width="56" height="22" fill="#000000"/>
            </mask>
          </defs>
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <g mask="url(#cut)">
            <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          </g>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_mask = self._grade("tol_mask.svg", mask_svg)
        self.assertTrue(v_mask["ok"], v_mask["errors"])

    # ------------------------------------------------------------------
    # NODE_OVERLAP (partial FAIL vs nested PASS vs flush wall PASS)
    # ------------------------------------------------------------------

    def test_node_overlap_partial_fail_nested_pass_and_flush_wall_pass(self) -> None:
        partial_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="160">
          <rect x="0" y="0" width="320" height="160" fill="#ffffff"/>
          <rect x="40" y="40" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
          <rect x="120" y="55" width="120" height="60" fill="#dcfce7" stroke="#15803d" stroke-width="1.5"/>
        </svg>"""
        v_fail = self._grade("node_partial.svg", partial_svg)
        self.assertFalse(v_fail["ok"])
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_fail["errors"]})

        nested_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180">
          <rect x="0" y="0" width="320" height="180" fill="#ffffff"/>
          <rect x="20" y="20" width="280" height="140" fill="#f1f5f9" stroke="#64748b" stroke-width="1.5"/>
          <rect x="60" y="60" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
        </svg>"""
        v_nested = self._grade("node_nested.svg", nested_svg)
        self.assertTrue(v_nested["ok"], v_nested["errors"])

        flush_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="160">
          <rect x="0" y="0" width="320" height="160" fill="#ffffff"/>
          <rect x="40" y="40" width="110" height="80" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="150" y="40" width="110" height="80" fill="#e2e8f0" stroke="#334155" stroke-width="1.5"/>
        </svg>"""
        v_flush = self._grade("node_flush.svg", flush_svg)
        self.assertTrue(v_flush["ok"], v_flush["errors"])

    # ------------------------------------------------------------------
    # FONT_SIZE_FLOOR
    # ------------------------------------------------------------------

    def test_font_size_floor_direct_and_scaled(self) -> None:
        tiny_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="100">
          <rect x="0" y="0" width="240" height="100" fill="#ffffff"/>
          <text x="40" y="50" font-size="6" fill="#0f172a">Microscopic</text>
        </svg>"""
        v_tiny = self._grade("tiny.svg", tiny_svg, min_font_px=8.0)
        self.assertFalse(v_tiny["ok"])
        self.assertIn("FONT_SIZE_FLOOR", {e["code"] for e in v_tiny["errors"]})

        scaled_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="100">
          <rect x="0" y="0" width="240" height="100" fill="#ffffff"/>
          <g transform="translate(30, 30) scale(0.4)">
            <text x="10" y="30" font-size="14" fill="#0f172a">ScaledTiny</text>
          </g>
        </svg>"""
        v_scaled = self._grade("scaled_tiny.svg", scaled_svg, min_font_px=8.0)
        self.assertFalse(v_scaled["ok"])
        self.assertIn("FONT_SIZE_FLOOR", {e["code"] for e in v_scaled["errors"]})

    # ------------------------------------------------------------------
    # CONTRAST (light, dark, blueprint)
    # ------------------------------------------------------------------

    def test_contrast_light_dark_and_blueprint_themes(self) -> None:
        # Light theme: pale gray on white -> FAIL; slate-900 on white -> PASS.
        light_fail = """<svg xmlns="http://www.w3.org/2000/svg" width="280" height="100">
          <rect x="0" y="0" width="280" height="100" fill="#ffffff"/>
          <text x="40" y="55" font-size="14" fill="#cbd5e1">LowContrastLight</text>
        </svg>"""
        v_lf = self._grade("c_light_fail.svg", light_fail)
        self.assertFalse(v_lf["ok"])
        self.assertIn("CONTRAST", {e["code"] for e in v_lf["errors"]})

        # Dark theme: crisp white on slate-900 -> PASS; muted slate-700 on slate-900 -> FAIL.
        dark_ok = """<svg xmlns="http://www.w3.org/2000/svg" width="280" height="100">
          <rect x="0" y="0" width="280" height="100" fill="#0f172a"/>
          <text x="40" y="55" font-size="14" fill="#f8fafc">DarkThemeOK</text>
        </svg>"""
        self.assertTrue(self._grade("c_dark_ok.svg", dark_ok)["ok"])

        dark_fail = """<svg xmlns="http://www.w3.org/2000/svg" width="280" height="100">
          <rect x="0" y="0" width="280" height="100" fill="#0f172a"/>
          <text x="40" y="55" font-size="14" fill="#334155">DarkThemeLow</text>
        </svg>"""
        v_df = self._grade("c_dark_fail.svg", dark_fail)
        self.assertFalse(v_df["ok"])
        self.assertIn("CONTRAST", {e["code"] for e in v_df["errors"]})

        # Blueprint theme: ice-white on deep navy -> PASS; mid-blue on navy -> FAIL.
        bp_ok = """<svg xmlns="http://www.w3.org/2000/svg" width="280" height="100">
          <rect x="0" y="0" width="280" height="100" fill="#0d2d53"/>
          <text x="40" y="55" font-size="14" fill="#f1f5f9">BlueprintOK</text>
        </svg>"""
        self.assertTrue(self._grade("c_bp_ok.svg", bp_ok)["ok"])

        bp_fail = """<svg xmlns="http://www.w3.org/2000/svg" width="280" height="100">
          <rect x="0" y="0" width="280" height="100" fill="#0d2d53"/>
          <text x="40" y="55" font-size="14" fill="#1e4b7a">BlueprintLow</text>
        </svg>"""
        v_bf = self._grade("c_bp_fail.svg", bp_fail)
        self.assertFalse(v_bf["ok"])
        self.assertIn("CONTRAST", {e["code"] for e in v_bf["errors"]})

    # ------------------------------------------------------------------
    # UNCONNECTED
    # ------------------------------------------------------------------

    def test_unconnected_floating_connector_fail_vs_connected_pass(self) -> None:
        floating_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 220 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 220 61 L 230 65 L 220 69 Z" fill="#0f172a"/>
        </svg>"""
        v_fail = self._grade("unconn_fail.svg", floating_svg, pack="figure")
        self.assertFalse(v_fail["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_fail["errors"]})

        connected_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 262 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 260 61 L 270 65 L 260 69 Z" fill="#0f172a"/>
        </svg>"""
        v_ok = self._grade("unconn_ok.svg", connected_svg, pack="figure")
        self.assertTrue(v_ok["ok"], v_ok["errors"])

    # ------------------------------------------------------------------
    # ARCH: CROSSING_BUDGET & ZONE_ENCLOSURE
    # ------------------------------------------------------------------

    def test_arch_crossing_budget_and_zone_enclosure(self) -> None:
        crossing_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="220">
          <rect x="0" y="0" width="380" height="220" fill="#ffffff"/>
          <rect x="20" y="20" width="80" height="45" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="20" y="150" width="80" height="45" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="280" y="20" width="80" height="45" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="280" y="150" width="80" height="45" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 100 42 L 280 172" fill="none" stroke="#1e293b" stroke-width="1.5"/>
          <path d="M 100 172 L 280 42" fill="none" stroke="#1e293b" stroke-width="1.5"/>
        </svg>"""
        v_fail = self._grade("arch_cross.svg", crossing_svg, pack="arch", max_crossings=0)
        self.assertFalse(v_fail["ok"])
        self.assertEqual(v_fail["metrics"]["crossings"], 1)
        self.assertIn("CROSSING_BUDGET", {e["code"] for e in v_fail["errors"]})

        v_allow = self._grade("arch_cross_ok.svg", crossing_svg, pack="arch", max_crossings=1)
        self.assertTrue(v_allow["ok"], v_allow["errors"])

        straddle_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="220">
          <rect x="0" y="0" width="380" height="220" fill="#ffffff"/>
          <rect x="30" y="30" width="220" height="160" fill="#f1f5f9" stroke="#64748b" stroke-width="1.5" stroke-dasharray="6 4"/>
          <rect x="200" y="80" width="110" height="50" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
        </svg>"""
        v_zone = self._grade("arch_zone_fail.svg", straddle_svg, pack="arch")
        self.assertFalse(v_zone["ok"])
        self.assertIn("ZONE_ENCLOSURE", {e["code"] for e in v_zone["errors"]})

    # ------------------------------------------------------------------
    # PLAN: EGRESS_BLOCKED & DOOR_CLEARANCE
    # ------------------------------------------------------------------

    def test_plan_egress_sealed_fail_window_only_fail_open_pass_and_door_clearance(self) -> None:
        # Sealed room with no doorway -> EGRESS_BLOCKED.
        sealed_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Vault</text>
        </svg>"""
        v_sealed = self._grade("plan_sealed.svg", sealed_svg, pack="plan")
        self.assertFalse(v_sealed["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_sealed["errors"]})

        # Room with ONLY a window (wall-break + 2 glazing lines) -> still EGRESS_BLOCKED.
        window_only_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="130" y1="40" x2="230" y2="40" stroke="#ffffff" stroke-width="4"/>
          <line x1="130" y1="38" x2="230" y2="38" stroke="#0f172a" stroke-width="1.2"/>
          <line x1="130" y1="42" x2="230" y2="42" stroke="#0f172a" stroke-width="1.2"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">SealedSunroom</text>
        </svg>"""
        v_win = self._grade("plan_window_only.svg", window_only_svg, pack="plan")
        self.assertFalse(v_win["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_win["errors"]})

        # Open doorway via background wall-break (60px) -> PASS.
        open_door_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_open = self._grade(
            "plan_open.svg", open_door_svg, pack="plan", min_door_px=40.0
        )
        self.assertTrue(v_open["ok"], v_open["errors"])
        self.assertEqual(v_open["metrics"]["door_widths_px"], [60.0])

        # Narrow doorway (24px) with min_door_px=36 -> DOOR_CLEARANCE.
        narrow_door_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="60" y1="110" x2="60" y2="134" stroke="#ffffff" stroke-width="4"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Closet</text>
        </svg>"""
        v_narrow = self._grade(
            "plan_narrow.svg", narrow_door_svg, pack="plan", min_door_px=36.0
        )
        self.assertFalse(v_narrow["ok"])
        self.assertEqual([e["code"] for e in v_narrow["errors"]], ["DOOR_CLEARANCE"])
        self.assertAlmostEqual(v_narrow["errors"][0]["measured"], 24.0, places=1)

        # Fixture placed right across an open doorway blocks egress -> EGRESS_BLOCKED.
        blocked_door_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <rect x="61" y="92" width="40" height="76" fill="#cbd5e1" stroke="#334155" stroke-width="1.5"/>
          <text x="200" y="130" text-anchor="middle" font-size="13" fill="#0f172a">BlockedLab</text>
        </svg>"""
        v_blocked = self._grade("plan_blocked_door.svg", blocked_door_svg, pack="plan")
        self.assertFalse(v_blocked["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_blocked["errors"]})

    # ------------------------------------------------------------------
    # WIRE: TARGET_SIZE
    # ------------------------------------------------------------------

    def test_wire_target_size_28px_fail_vs_48px_pass(self) -> None:
        small_btn_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200">
          <rect x="0" y="0" width="320" height="200" fill="#ffffff"/>
          <rect x="20" y="20" width="280" height="160" rx="8" fill="#f8fafc" stroke="#94a3b8" stroke-width="1.5"/>
          <rect x="60" y="80" width="28" height="28" rx="4" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
          <text x="74" y="98" text-anchor="middle" font-size="10" fill="#0f172a">Go</text>
        </svg>"""
        v_fail = self._grade(
            "wire_28.svg",
            small_btn_svg,
            pack="wire",
            min_target_px=44.0,
            target_labels=["Go"],
        )
        self.assertFalse(v_fail["ok"])
        self.assertEqual([e["code"] for e in v_fail["errors"]], ["TARGET_SIZE"])
        self.assertAlmostEqual(v_fail["errors"][0]["measured"], 28.0, places=1)

        big_btn_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200">
          <rect x="0" y="0" width="320" height="200" fill="#ffffff"/>
          <rect x="20" y="20" width="280" height="160" rx="8" fill="#f8fafc" stroke="#94a3b8" stroke-width="1.5"/>
          <rect x="60" y="70" width="120" height="48" rx="6" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
          <text x="120" y="98" text-anchor="middle" font-size="13" fill="#0f172a">Go</text>
        </svg>"""
        v_ok = self._grade(
            "wire_48.svg",
            big_btn_svg,
            pack="wire",
            min_target_px=44.0,
            target_labels=["Go"],
        )
        self.assertTrue(v_ok["ok"], v_ok["errors"])

    # ------------------------------------------------------------------
    # CAD2D
    # ------------------------------------------------------------------

    def test_cad2d_contour_and_dimension_checks(self) -> None:
        cad_ok = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="240">
          <rect x="0" y="0" width="360" height="240" fill="#0d2d53"/>
          <path d="M 60 60 L 300 60 L 300 180 L 60 180 Z" fill="none" stroke="#f1f5f9" stroke-width="1.5"/>
          <circle cx="140" cy="120" r="24" fill="none" stroke="#f1f5f9" stroke-width="1.5"/>
          <line x1="60" y1="205" x2="300" y2="205" stroke="#bae6fd" stroke-width="1.2"/>
          <text x="180" y="200" text-anchor="middle" font-size="11" fill="#f1f5f9">120.0 mm</text>
        </svg>"""
        v_ok = self._grade(
            "cad_ok.svg", cad_ok, pack="cad2d", required_terms=["120.0 mm"]
        )
        self.assertTrue(v_ok["ok"], v_ok["errors"])

        cad_empty = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="240">
          <rect x="0" y="0" width="360" height="240" fill="#0d2d53"/>
          <text x="180" y="120" text-anchor="middle" font-size="12" fill="#f1f5f9">NoGeometry</text>
        </svg>"""
        v_empty = self._grade("cad_empty.svg", cad_empty, pack="cad2d")
        self.assertFalse(v_empty["ok"])
        self.assertIn("EMPTY_DOCUMENT", {e["code"] for e in v_empty["errors"]})

    # ------------------------------------------------------------------
    # CLI exit codes: 0, 2, 3
    # ------------------------------------------------------------------

    def test_cli_exit_codes_0_2_3(self) -> None:
        clean_path = _write_svg(
            self.tmp,
            "cli_clean.svg",
            """<svg xmlns="http://www.w3.org/2000/svg" width="260" height="120">
              <rect x="0" y="0" width="260" height="120" fill="#ffffff"/>
              <rect x="30" y="25" width="200" height="70" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <text x="130" y="65" text-anchor="middle" font-size="14" fill="#0f172a">Healthy</text>
            </svg>""",
        )
        p0 = subprocess.run(
            [sys.executable, str(ORACLE_PATH), str(clean_path), "--pack", "figure", "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p0.returncode, 0, p0.stderr + p0.stdout)
        self.assertTrue(json.loads(p0.stdout)["ok"])

        # Missing file -> exit 2.
        p2 = subprocess.run(
            [sys.executable, str(ORACLE_PATH), str(self.tmp / "missing.svg")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p2.returncode, 2)
        self.assertFalse(json.loads(p2.stderr)["ok"])

        # Missing usvg/resvg in PATH -> exit 2.
        env_no_bins = dict(os.environ)
        env_no_bins["PATH"] = ""
        p2_bin = subprocess.run(
            [sys.executable, str(ORACLE_PATH), str(clean_path)],
            capture_output=True,
            text=True,
            env=env_no_bins,
            check=False,
        )
        self.assertEqual(p2_bin.returncode, 2)
        self.assertIn("usvg", p2_bin.stderr)

        # Malformed SVG XML -> exit 3 with INVALID_SVG.
        bad_path = _write_svg(self.tmp, "cli_bad.svg", "<svg><broken>")
        p3 = subprocess.run(
            [sys.executable, str(ORACLE_PATH), str(bad_path), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p3.returncode, 3)
        payload3 = json.loads(p3.stdout)
        self.assertFalse(payload3["ok"])
        self.assertEqual(payload3["errors"][0]["code"], "INVALID_SVG")

    # ------------------------------------------------------------------
    # Live tool-agnostic integration: d2, Graphviz dot, all 5 sculta-2d packs
    # ------------------------------------------------------------------

    def _require_tool(self, tool: str) -> None:
        if shutil.which(tool) is None:
            message = f"{tool} binary not found in PATH"
            if os.environ.get("SCULTA_BENCH_REQUIRE_TOOLS") == "1":
                self.fail(f"SCULTA_BENCH_REQUIRE_TOOLS=1 but {message}")
            self.skipTest(message)

    def test_baseline_tools_required_in_ci(self) -> None:
        with mock.patch("shutil.which", return_value=None):
            for tool in ("d2", "dot"):
                with self.subTest(tool=tool):
                    with mock.patch.dict(os.environ, SCULTA_BENCH_REQUIRE_TOOLS="1"):
                        with self.assertRaisesRegex(AssertionError, tool):
                            self._require_tool(tool)
                    with mock.patch.dict(os.environ, SCULTA_BENCH_REQUIRE_TOOLS="0"):
                        with self.assertRaises(unittest.SkipTest):
                            self._require_tool(tool)

    def test_gate2_d2_bundled_fonts_with_and_without_data_attributes(self) -> None:
        import xml.etree.ElementTree as ET

        self._require_tool("d2")
        suite = json.loads((BENCH_ROOT / "suites/gate2_2d_25.json").read_text(encoding="utf-8"))
        tasks = [t for t in suite["tasks"] if t["d2_fixture"]]
        self.assertEqual(len(tasks), 16)
        for task in tasks:
            svg = self.tmp / f"{task['id']}.svg"
            subprocess.run(
                ["d2", str(BENCH_ROOT / task["d2_fixture"]), str(svg)],
                check=True, capture_output=True,
            )
            for stripped in (False, True):
                with self.subTest(task=task["id"], stripped=stripped):
                    if stripped:
                        tree = ET.parse(svg)
                        for elem in tree.iter():
                            for attr in list(elem.attrib):
                                if attr.startswith("data-"):
                                    del elem.attrib[attr]
                        tree.write(svg, encoding="utf-8")
                    verdict = grade_svg(
                        svg, pack=task["pack"], required_terms=task["required_terms"],
                        min_font_px=task["min_font_px"], skip_system_fonts=True,
                        **task["oracle_opts"],
                    )
                    self.assertEqual(verdict["errors"], [])
                    self.assertTrue(verdict["ok"])

    def test_live_d2_svg_passes(self) -> None:
        self._require_tool("d2")
        d2_src = self.tmp / "arch.d2"
        d2_svg = self.tmp / "arch_d2.svg"
        d2_src.write_text(
            "gateway: API Gateway\n"
            "auth: Auth Service\n"
            "db: Postgres\n"
            "gateway -> auth: JWT\n"
            "auth -> db: SQL\n",
            encoding="utf-8",
        )
        proc = subprocess.run(
            ["d2", str(d2_src), str(d2_svg)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        verdict = grade_svg(
            d2_svg,
            pack="arch",
            required_terms=["API Gateway", "Auth Service", "Postgres", "JWT", "SQL"],
            max_crossings=0,
        )
        self.assertTrue(verdict["ok"], verdict["errors"])
        self.assertEqual(verdict["metrics"]["crossings"], 0)
        self.assertGreaterEqual(verdict["metrics"]["peer_box_count"], 3)

    def test_live_graphviz_dot_svg_passes(self) -> None:
        self._require_tool("dot")
        dot_src = self.tmp / "graph.dot"
        dot_svg = self.tmp / "graph_dot.svg"
        dot_src.write_text(
            'digraph G {\n'
            '  rankdir=LR;\n'
            '  client [label="Web Client" shape=box style=filled fillcolor="#e2e8f0"];\n'
            '  api [label="Core API" shape=box style=filled fillcolor="#dbeafe"];\n'
            '  client -> api [label="HTTPS"];\n'
            '}\n',
            encoding="utf-8",
        )
        proc = subprocess.run(
            ["dot", "-Tsvg", str(dot_src), "-o", str(dot_svg)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        verdict = grade_svg(
            dot_svg,
            pack="figure",
            required_terms=["Web Client", "Core API", "HTTPS"],
        )
        self.assertTrue(verdict["ok"], verdict["errors"])
        self.assertGreaterEqual(verdict["metrics"]["peer_box_count"], 2)

    def test_live_sculta_2d_all_five_pack_recipes(self) -> None:
        if not SCULTA_2D_BIN.is_file():
            if os.environ.get("SCULTA_BENCH_REQUIRE_TOOLS") == "1":
                self.fail(
                    f"SCULTA_BENCH_REQUIRE_TOOLS=1 but sculta-2d binary absent at {SCULTA_2D_BIN}"
                )
            self.skipTest(f"sculta-2d binary absent at {SCULTA_2D_BIN}")

        pack_checks = {
            "figure": {"required_terms": ["Gateway", "Auth Service", "Primary DB"]},
            "arch": {"required_terms": ["Web Client", "DMZ", "Core"], "max_crossings": 0},
            "wire": {"required_terms": ["Sign In", "Continue", "Dashboard"], "min_target_px": 44.0},
            "plan": {
                "required_terms": ["Entry Hall", "Bench Lab"],
                "check_plan_egress": True,
                "min_door_px": 36.0,
            },
            "cad2d": {"required_terms": ["100.0", "R6.0"]},
        }

        for pack, opts in pack_checks.items():
            with self.subTest(pack=pack):
                insp = subprocess.run(
                    [str(SCULTA_2D_BIN), "inspect", "--topic", f"pack:{pack}"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(insp.returncode, 0, insp.stderr)
                recipe = json.loads(insp.stdout)["recipe"]
                pipe_path = self.tmp / f"{pack}.pipe"
                svg_path = self.tmp / f"{pack}.svg"
                pipe_path.write_text(recipe, encoding="utf-8")

                exp = subprocess.run(
                    [str(SCULTA_2D_BIN), "export", "--out", str(svg_path), str(pipe_path)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(exp.returncode, 0, exp.stderr)
                verdict = grade_svg(svg_path, pack=pack, **opts)
                self.assertTrue(verdict["ok"], f"{pack} failed: {verdict['errors']}")
                if pack == "plan":
                    self.assertEqual(verdict["metrics"]["room_count"], 2)
                    self.assertEqual(len(verdict["metrics"]["door_widths_px"]), 2)

    # ------------------------------------------------------------------
    # P1-1 + M2-I2 (D-007): Bench-Owned Fonts, 3x Contrast & Pill Stability
    # ------------------------------------------------------------------

    def test_p1_1_bench_owned_fonts_fail_closed_and_metadata(self) -> None:
        self.assertEqual(DEFAULT_BUNDLED_FONTS_DIR, BENCH_ROOT / "fonts")
        self.assertNotIn("sculta-2d", str(DEFAULT_BUNDLED_FONTS_DIR))
        src_text = ORACLE_PATH.read_text(encoding="utf-8")
        self.assertNotIn("sculta-2d/crates", src_text)

        clean = """<svg xmlns="http://www.w3.org/2000/svg" width="260" height="100">
          <rect x="0" y="0" width="260" height="100" fill="#ffffff"/>
          <text x="40" y="55" font-size="14" fill="#0f172a">BenchFonts</text>
        </svg>"""
        svg_path = _write_svg(self.tmp, "bench_fonts.svg", clean)
        v = grade_svg(svg_path)
        self.assertTrue(v["ok"], v["errors"])
        self.assertEqual(len(v["metrics"]["font_set_hash"]), 64)
        self.assertAlmostEqual(v["metrics"]["contrast_zoom"], 3.0, places=2)

        # Missing fonts_dir fails closed (API FileNotFoundError, CLI exit 2).
        with self.assertRaises(FileNotFoundError):
            grade_svg(svg_path, fonts_dir=self.tmp / "no_such_fonts")

        # Empty fonts_dir fails closed (zero .otf/.ttf files).
        empty_fonts = self.tmp / "empty_fonts"
        empty_fonts.mkdir()
        (empty_fonts / "README.txt").write_text("no fonts", encoding="utf-8")
        with self.assertRaises(FileNotFoundError):
            grade_svg(svg_path, fonts_dir=empty_fonts)

        p_empty = subprocess.run(
            [sys.executable, str(ORACLE_PATH), str(svg_path), "--fonts-dir", str(empty_fonts)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p_empty.returncode, 2)
        self.assertFalse(json.loads(p_empty.stderr)["ok"])

        # Custom --zoom flag validated and reflected in metrics.
        v_z2 = grade_svg(svg_path, zoom=2.0)
        self.assertTrue(v_z2["ok"], v_z2["errors"])
        self.assertAlmostEqual(v_z2["metrics"]["contrast_zoom"], 2.0, places=2)

    def test_p1_1_monospace_10px_11px_contrast_matrix_and_negatives(self) -> None:
        # Challenger P1-1 exact repro: monospace 10px/11px across clean fg/bg combinations.
        for fs in (10, 11):
            for fg in ("#475569", "#333333"):
                for bg in ("#ffffff", "#f1f5f9", "#f8fafc"):
                    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="260" height="80">
                      <rect x="0" y="0" width="260" height="80" fill="{bg}"/>
                      <text x="20" y="45" font-family="monospace" font-size="{fs}" fill="{fg}">pg17 · us-east-1</text>
                    </svg>"""
                    with self.subTest(fs=fs, fg=fg, bg=bg):
                        v = self._grade(f"mono_{fs}_{fg[1:]}_{bg[1:]}.svg", svg)
                        self.assertTrue(v["ok"], f"{fs}px {fg} on {bg}: {v['errors']}")

        # Low-contrast & occluded negatives must still fail CONTRAST.
        negatives = [
            ("pale", "#ffffff", "#d0d0d0"),
            ("dark_low", "#1e293b", "#334155"),
            ("same_fg_bg", "#ffffff", "#ffffff"),
        ]
        for name, bg, fg in negatives:
            svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="240" height="80">
              <rect x="0" y="0" width="240" height="80" fill="{bg}"/>
              <rect x="10" y="10" width="40" height="40" fill="#0ea5e9"/>
              <text x="70" y="45" font-family="monospace" font-size="11" fill="{fg}">LowContrast</text>
            </svg>"""
            with self.subTest(neg=name):
                v = self._grade(f"mono_neg_{name}.svg", svg)
                self.assertFalse(v["ok"])
                self.assertIn("CONTRAST", {e["code"] for e in v["errors"]})

        # Text occluded under an opaque box drawn after it must fail CONTRAST.
        occluded = """<svg xmlns="http://www.w3.org/2000/svg" width="260" height="100">
          <rect x="0" y="0" width="260" height="100" fill="#ffffff"/>
          <text x="50" y="55" font-size="14" fill="#0f172a">BuriedLabel</text>
          <rect x="30" y="25" width="180" height="50" fill="#cbd5e1"/>
        </svg>"""
        v_occ = self._grade("occluded.svg", occluded)
        self.assertFalse(v_occ["ok"])
        self.assertIn("CONTRAST", {e["code"] for e in v_occ["errors"]})

    def test_m2_i2_strokeless_card_overlap_font_independent(self) -> None:
        # Exact M2-I2 repro: two overlapping cards (one strokeless #fafafa, NO connector).
        svg = """<svg xmlns="http://www.w3.org/2000/svg" width="200" height="110">
          <rect x="0" y="0" width="200" height="110" fill="#ffffff"/>
          <rect x="75" y="27" width="80" height="60" fill="#ccddee"/>
          <rect x="30" y="20" width="85" height="24" fill="#fafafa"/>
          <text x="60" y="35" font-family="JetBrains Mono" font-size="10" fill="#0f172a">MMMMMM</text>
        </svg>"""
        svg_path = _write_svg(self.tmp, "m2_i2.svg", svg)

        # Subset font dir lacking JetBrains Mono forces fallback font metrics.
        sans_only = self.tmp / "sans_only_fonts"
        sans_only.mkdir()
        shutil.copy2(
            DEFAULT_BUNDLED_FONTS_DIR / "IBMPlexSans-Regular.otf",
            sans_only / "IBMPlexSans-Regular.otf",
        )
        v_full = grade_svg(svg_path)
        v_sans = grade_svg(svg_path, fonts_dir=sans_only)
        self.assertFalse(v_full["ok"])
        self.assertFalse(v_sans["ok"])
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_full["errors"]})
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_sans["errors"]})
        self.assertEqual(v_full["metrics"]["peer_box_count"], 2)
        self.assertEqual(v_sans["metrics"]["peer_box_count"], 2)

    # ------------------------------------------------------------------
    # C06 + C07 (D-009): Per-Run Spans, Vertical Axis & CSS px Thresholds
    # ------------------------------------------------------------------

    def test_c06_invisible_tspan_and_colliding_repositioned_tspans(self) -> None:
        # C06 repro 1: white-on-white tspan inside readable <text> fails CONTRAST & MISSING_TERM.
        invis_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="100">
          <rect x="0" y="0" width="320" height="100" fill="#ffffff"/>
          <text x="50" y="60" font-size="16" fill="#0f172a">OK<tspan fill="#ffffff">Invisible</tspan></text>
        </svg>"""
        v_inv = self._grade("c06_invis.svg", invis_svg, required_terms=["Invisible"])
        self.assertFalse(v_inv["ok"])
        codes = {e["code"] for e in v_inv["errors"]}
        self.assertIn("CONTRAST", codes)
        self.assertIn("MISSING_TERM", codes)

        # Zero-opacity tspan cannot satisfy required_terms either.
        zero_op_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="100">
          <rect x="0" y="0" width="320" height="100" fill="#ffffff"/>
          <text x="50" y="60" font-size="16" fill="#0f172a">OK<tspan fill-opacity="0">GhostTerm</tspan></text>
        </svg>"""
        v_zero = self._grade("c06_zero_op.svg", zero_op_svg, required_terms=["GhostTerm"])
        self.assertFalse(v_zero["ok"])
        self.assertIn("CONTRAST", {e["code"] for e in v_zero["errors"]})
        self.assertIn("MISSING_TERM", {e["code"] for e in v_zero["errors"]})

        # C06 repro 2: coincident repositioned tspans inside one <text> fail TEXT_OVERLAP.
        collide_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="300" height="100">
          <rect x="0" y="0" width="300" height="100" fill="#ffffff"/>
          <text font-size="16" fill="#0f172a"><tspan x="60" y="60">ABCDEFG</tspan><tspan x="60" y="60">HIJKLMN</tspan></text>
        </svg>"""
        v_col = self._grade("c06_collide.svg", collide_svg)
        self.assertFalse(v_col["ok"])
        self.assertIn("TEXT_OVERLAP", {e["code"] for e in v_col["errors"]})

        # Positive guardrail: properly separated multi-line tspans pass.
        multiline_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="300" height="120">
          <rect x="0" y="0" width="300" height="120" fill="#ffffff"/>
          <text font-size="14" fill="#0f172a"><tspan x="40" y="45">Line One</tspan><tspan x="40" y="72">Line Two</tspan></text>
        </svg>"""
        v_ml = self._grade("c06_multiline_ok.svg", multiline_svg, required_terms=["Line One", "Line Two"])
        self.assertTrue(v_ml["ok"], v_ml["errors"])

    def test_c07_vertical_font_axis_and_css_px_wcag_thresholds(self) -> None:
        # C07 repro 1: anisotropic scale(2, 0.25) shrinks 16px vertical em to 4px -> FONT_SIZE_FLOOR.
        aniso_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="260" height="120">
          <rect x="0" y="0" width="260" height="120" fill="#ffffff"/>
          <text x="20" y="200" font-size="16" fill="#0f172a" transform="scale(2 0.25)">Tiny</text>
        </svg>"""
        v_aniso = self._grade("c07_aniso.svg", aniso_svg, min_font_px=8.0, check_pixels=False)
        self.assertFalse(v_aniso["ok"])
        self.assertIn("FONT_SIZE_FLOOR", {e["code"] for e in v_aniso["errors"]})
        self.assertAlmostEqual(v_aniso["metrics"]["min_font_px_observed"], 4.0, places=2)

        # Rotated 16px text preserves vertical em height of 16px.
        rot_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="260" height="180">
          <rect x="0" y="0" width="260" height="180" fill="#ffffff"/>
          <text x="120" y="100" font-size="16" fill="#0f172a" transform="rotate(-30 120 100)">Rotated</text>
        </svg>"""
        v_rot = self._grade("c07_rot.svg", rot_svg, min_font_px=8.0)
        self.assertTrue(v_rot["ok"], v_rot["errors"])
        self.assertAlmostEqual(v_rot["metrics"]["min_font_px_observed"], 16.0, places=2)

        # C07 repro 2: #888888 on #ffffff (~3.54:1) fails at 20px normal (<24px) & 18px bold (<18.67px),
        # passes at 24px normal and 19px bold (font-weight=600).
        for name, fs, weight, should_pass in (
            ("20px_normal", "20", "400", False),
            ("24px_normal", "24", "400", True),
            ("18px_bold", "18", "600", False),
            ("19px_bold", "19", "600", True),
        ):
            svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="320" height="100">
              <rect x="0" y="0" width="320" height="100" fill="#ffffff"/>
              <text x="40" y="60" font-family="IBM Plex Sans" font-weight="{weight}" font-size="{fs}" fill="#888888">Threshold</text>
            </svg>"""
            with self.subTest(case=name):
                v = self._grade(f"c07_{name}.svg", svg)
                self.assertEqual(v["ok"], should_pass, f"{name}: {v['errors']}")

    # ------------------------------------------------------------------
    # C05 + P2-1 + P3-3: Effective TEXT_ON_LINE Paint Verification
    # ------------------------------------------------------------------

    def test_c05_p2_1_p3_3_text_on_line_masks_holes_dashes_and_hairlines(self) -> None:
        # C05 repro 1: mask-type="alpha" with black rect still paints connector -> TEXT_ON_LINE.
        alpha_mask_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <defs>
            <mask id="cut" mask-type="alpha" maskUnits="userSpaceOnUse" x="0" y="0" width="400" height="140">
              <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
              <rect x="172" y="54" width="56" height="22" fill="#000000"/>
            </mask>
          </defs>
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <g mask="url(#cut)"><path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/></g>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_alpha = self._grade("c05_alpha.svg", alpha_mask_svg)
        self.assertFalse(v_alpha["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_alpha["errors"]})

        # C05 repro 2: white rect inside luminance mask does NOT cut out connector -> TEXT_ON_LINE.
        white_mask_svg = alpha_mask_svg.replace('mask-type="alpha"', "").replace('fill="#000000"', 'fill="#ffffff"')
        v_white = self._grade("c05_white_mask.svg", white_mask_svg)
        self.assertFalse(v_white["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_white["errors"]})

        # C05 repro 3: hollow even-odd ring pill exposes connector through hole -> TEXT_ON_LINE.
        hollow_pill_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          <path d="M172 54h56v22h-56Z M175 56h50v18h-50Z" fill="#ffffff" fill-rule="evenodd"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_hollow = self._grade("c05_hollow.svg", hollow_pill_svg)
        self.assertFalse(v_hollow["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_hollow["errors"]})

        # Translucent pill & earlier pill must also fail.
        trans_pill_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          <rect x="172" y="54" width="56" height="22" fill="#ffffff" fill-opacity="0.3"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_trans = self._grade("c05_trans.svg", trans_pill_svg)
        self.assertFalse(v_trans["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_trans["errors"]})

        earlier_pill_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="172" y="54" width="56" height="22" fill="#ffffff"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_early = self._grade("c05_early.svg", earlier_pill_svg)
        self.assertFalse(v_early["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_early["errors"]})

        # P2-1 & C05: dashed connector slicing label fails in figure/arch/wire, while real dash gap passes.
        dashed_hit_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2" stroke-dasharray="4 3"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">async</text>
        </svg>"""
        for pk in ("figure", "arch", "wire"):
            v_dh = self._grade(f"p2_1_dash_{pk}.svg", dashed_hit_svg, pack=pk)
            self.assertFalse(v_dh["ok"])
            self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_dh["errors"]})

        # Real dash gap cleanly passing under text (dash 40px at 110..150, gap 100px at 150..250).
        dash_gap_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2" stroke-dasharray="40 100"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gap</text>
        </svg>"""
        v_gap = self._grade("c05_dash_gap_ok.svg", dash_gap_svg)
        self.assertTrue(v_gap["ok"], v_gap["errors"])

        # P3-3: opacity=0.45 black line and 0.75px hairline through text fail TEXT_ON_LINE.
        op45_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#000000" stroke-opacity="0.45" stroke-width="2"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">Semi</text>
        </svg>"""
        v_op45 = self._grade("p3_3_op45.svg", op45_svg)
        self.assertFalse(v_op45["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_op45["errors"]})

        hairline_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#000000" stroke-width="0.75"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">Hair</text>
        </svg>"""
        v_hair = self._grade("p3_3_hair.svg", hairline_svg)
        self.assertFalse(v_hair["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_hair["errors"]})

        # P2-1 cad2d: unmasked label on dashed bore centreline must fail TEXT_ON_LINE.
        cad_cl_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="240">
          <rect x="0" y="0" width="360" height="240" fill="#0d2d53"/>
          <path d="M 60 60 L 300 60 L 300 180 L 60 180 Z" fill="none" stroke="#f1f5f9" stroke-width="1.5"/>
          <line x1="80" y1="120" x2="280" y2="120" stroke="#7dd3fc" stroke-width="1.0" stroke-dasharray="6 4"/>
          <text x="180" y="124" text-anchor="middle" font-size="12" fill="#f1f5f9">R6.0</text>
        </svg>"""
        v_cad_cl = self._grade("p2_1_cad_cl.svg", cad_cl_svg, pack="cad2d")
        self.assertFalse(v_cad_cl["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_cad_cl["errors"]})

    # ------------------------------------------------------------------
    # C08 + C09 + C10 + P2-2 + P2-3 + P2-9 + P3-4 + P3-6
    # ------------------------------------------------------------------

    def test_c08_p2_2_p2_3_containment_outlined_overlap_and_zone_straddle(self) -> None:
        # Stacked identical boxes fail NODE_OVERLAP.
        stacked_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="160">
          <rect x="0" y="0" width="320" height="160" fill="#ffffff"/>
          <rect x="60" y="40" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
          <rect x="60" y="40" width="120" height="60" fill="#dcfce7" stroke="#15803d" stroke-width="1.5"/>
        </svg>"""
        v_stack = self._grade("c08_stacked.svg", stacked_svg)
        self.assertFalse(v_stack["ok"])
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_stack["errors"]})

        # C08 repro: 120x60 shifted 10px right (91.7% overlap) fails NODE_OVERLAP.
        shift10_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="160">
          <rect x="0" y="0" width="320" height="160" fill="#ffffff"/>
          <rect x="40" y="40" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
          <rect x="50" y="40" width="120" height="60" fill="#dcfce7" stroke="#15803d" stroke-width="1.5"/>
        </svg>"""
        v_s10 = self._grade("c08_shift10.svg", shift10_svg)
        self.assertFalse(v_s10["ok"])
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_s10["errors"]})

        # 4px-inset shift fails NODE_OVERLAP.
        inset4_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="160">
          <rect x="0" y="0" width="320" height="160" fill="#ffffff"/>
          <rect x="40" y="40" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
          <rect x="44" y="44" width="120" height="60" fill="#dcfce7" stroke="#15803d" stroke-width="1.5"/>
        </svg>"""
        v_i4 = self._grade("p2_2_inset4.svg", inset4_svg)
        self.assertFalse(v_i4["ok"])
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_i4["errors"]})

        # P2-3: two overlapping fill="none" stroked boxes fail NODE_OVERLAP.
        outlined_ov_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="220">
          <rect x="0" y="0" width="320" height="220" fill="#ffffff"/>
          <rect x="50" y="100" width="120" height="60" fill="none" stroke="#1d4ed8" stroke-width="1.5"/>
          <rect x="140" y="120" width="120" height="60" fill="none" stroke="#15803d" stroke-width="1.5"/>
        </svg>"""
        v_out = self._grade("p2_3_outlined.svg", outlined_ov_svg)
        self.assertFalse(v_out["ok"])
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_out["errors"]})

        # C08 + P2-2: arch zone straddle at 10px overhang (90% inside) AND 4% inside (both dashed & filled).
        for name, zone_attrs, node_x in (
            ("dashed_10px_out", 'fill="none" stroke="#64748b" stroke-width="1.5" stroke-dasharray="6 4"', 130),
            ("dashed_4pct_in", 'fill="none" stroke="#64748b" stroke-width="1.5" stroke-dasharray="6 4"', 216),
            ("filled_10px_out", 'fill="#f1f5f9" stroke="#64748b" stroke-width="1.5"', 130),
            ("filled_4pct_in", 'fill="#f1f5f9" stroke="#64748b" stroke-width="1.5"', 216),
        ):
            zsvg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="360" height="200">
              <rect x="0" y="0" width="360" height="200" fill="#ffffff"/>
              <rect x="20" y="20" width="200" height="160" {zone_attrs}/>
              <rect x="{node_x}" y="70" width="100" height="50" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
            </svg>"""
            with self.subTest(zone_case=name):
                vz = self._grade(f"zone_{name}.svg", zsvg, pack="arch")
                self.assertFalse(vz["ok"])
                self.assertIn("ZONE_ENCLOSURE", {e["code"] for e in vz["errors"]})

    def test_c09_p2_3_p2_9_p3_4_p3_6_wire_outlined_clipped_frames_and_badges(self) -> None:
        # C09 + P2-3: 28x28 fill="none" button without target_labels fails TARGET_SIZE.
        outlined_btn = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200">
          <rect x="0" y="0" width="320" height="200" fill="#ffffff"/>
          <rect x="20" y="20" width="280" height="160" rx="8" fill="none" stroke="#94a3b8" stroke-width="1.5"/>
          <rect x="60" y="80" width="28" height="28" rx="4" fill="none" stroke="#1d4ed8" stroke-width="1.5"/>
          <text x="74" y="98" text-anchor="middle" font-size="10" fill="#0f172a">X</text>
        </svg>"""
        v_ob = self._grade("c09_outlined_btn.svg", outlined_btn, pack="wire", min_target_px=44.0)
        self.assertFalse(v_ob["ok"])
        self.assertIn("TARGET_SIZE", {e["code"] for e in v_ob["errors"]})

        # C09: 120x48 button clipped by clipPath to 40px wide -> CLIPPING and TARGET_SIZE.
        clipped_btn = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200">
          <defs><clipPath id="cp"><rect x="100" y="60" width="40" height="80"/></clipPath></defs>
          <rect x="0" y="0" width="320" height="200" fill="#ffffff"/>
          <rect x="20" y="20" width="280" height="160" rx="8" fill="#f8fafc" stroke="#94a3b8" stroke-width="1.5"/>
          <rect x="60" y="70" width="120" height="48" rx="6" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5" clip-path="url(#cp)"/>
          <text x="120" y="98" text-anchor="middle" font-size="13" fill="#0f172a">Go</text>
        </svg>"""
        v_cb = self._grade(
            "c09_clipped_btn.svg",
            clipped_btn,
            pack="wire",
            min_target_px=44.0,
            target_labels=["Go"],
        )
        self.assertFalse(v_cb["ok"])
        codes_cb = {e["code"] for e in v_cb["errors"]}
        self.assertIn("CLIPPING", codes_cb)
        self.assertIn("TARGET_SIZE", codes_cb)

        # C09: thick stroke (stroke-width=16 at x=0) overflows viewport by 8px -> CLIPPING.
        thick_stroke = """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="120">
          <rect x="0" y="0" width="240" height="120" fill="#ffffff"/>
          <rect x="0" y="20" width="100" height="60" fill="#dbeafe" stroke="#000000" stroke-width="16"/>
          <text x="30" y="55" font-size="14" fill="#0f172a">OK</text>
        </svg>"""
        v_ts = self._grade("c09_thick_stroke.svg", thick_stroke)
        self.assertFalse(v_ts["ok"])
        self.assertIn("CLIPPING", {e["code"] for e in v_ts["errors"]})

        # P3-4: nested <svg> viewport clips overflowing text -> CLIPPING.
        nested_svg_clip = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120">
          <rect x="0" y="0" width="320" height="120" fill="#ffffff"/>
          <svg x="10" y="10" width="100" height="60">
            <text x="60" y="35" font-size="14" fill="#0f172a">OverflowingNestedText</text>
          </svg>
        </svg>"""
        v_ns = self._grade("p3_4_nested_svg.svg", nested_svg_clip)
        self.assertFalse(v_ns["ok"])
        self.assertIn("CLIPPING", {e["code"] for e in v_ns["errors"]})

        # P2-9: wire screen-frame containment clipping (stroke-only AND filled frames).
        for name, frame_fill in (("stroke_only", "none"), ("filled", "#f8fafc")):
            frame_clip = f"""<svg xmlns="http://www.w3.org/2000/svg" width="420" height="320">
              <rect x="0" y="0" width="420" height="320" fill="#ffffff"/>
              <rect x="100" y="10" width="200" height="280" fill="{frame_fill}" stroke="#334155" stroke-width="1.5"/>
              <rect x="250" y="120" width="120" height="48" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
              <text x="310" y="149" text-anchor="middle" font-size="13" fill="#0f172a">Pay</text>
            </svg>"""
            with self.subTest(frame=name):
                v_fc = self._grade(f"p2_9_{name}.svg", frame_clip, pack="wire", min_target_px=44.0)
                self.assertFalse(v_fc["ok"])
                self.assertIn("CLIPPING", {e["code"] for e in v_fc["errors"]})

        # P3-6: inner fill-only decorative badge inside stroked 160x48 button passes TARGET_SIZE.
        badge_btn = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200">
          <rect x="0" y="0" width="320" height="200" fill="#ffffff"/>
          <rect x="20" y="20" width="280" height="160" rx="8" fill="#f8fafc" stroke="#94a3b8" stroke-width="1.5"/>
          <rect x="60" y="70" width="160" height="48" rx="6" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
          <rect x="110" y="83" width="60" height="22" rx="4" fill="#bfdbfe" stroke="none"/>
          <text x="140" y="98" text-anchor="middle" font-size="12" fill="#0f172a">Continue</text>
        </svg>"""
        v_badge = self._grade(
            "p3_6_badge.svg",
            badge_btn,
            pack="wire",
            min_target_px=44.0,
            target_labels=["Continue"],
        )
        self.assertTrue(v_badge["ok"], v_badge["errors"])

    def test_c10_backdrop_circle_zero_chord_cubic_and_cad2d_part_geometry(self) -> None:
        # C10 repro 1: red circle r=97 on 200x200 canvas is NOT a canvas backdrop -> PASS.
        red_circle = """<svg xmlns="http://www.w3.org/2000/svg" width="200" height="200">
          <rect x="0" y="0" width="200" height="200" fill="#ffffff"/>
          <circle cx="100" cy="100" r="97" fill="#dc2626"/>
        </svg>"""
        v_rc = self._grade("c10_red_circle.svg", red_circle, pack="figure")
        self.assertTrue(v_rc["ok"], v_rc["errors"])

        # C10 repro 2: zero-chord cubic loop M100 180 C30 10 290 10 100 180 Z is valid CAD geometry -> PASS.
        cubic_loop = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="220">
          <rect x="0" y="0" width="320" height="220" fill="#ffffff"/>
          <path d="M100 180 C30 10 290 10 100 180 Z" fill="none" stroke="#0f172a" stroke-width="2"/>
        </svg>"""
        v_cl = self._grade("c10_cubic_loop.svg", cubic_loop, pack="cad2d")
        self.assertTrue(v_cl["ok"], v_cl["errors"])

        # C10 repro 3: CAD annotation-only (dim line + arrows + 120.0 mm, no part) fails EMPTY_DOCUMENT.
        cad_annot_only = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="240">
          <rect x="0" y="0" width="360" height="240" fill="#0d2d53"/>
          <line x1="60" y1="205" x2="300" y2="205" stroke="#bae6fd" stroke-width="1.2"/>
          <path d="M 60 205 L 66 202.5 L 66 207.5 Z" fill="#bae6fd"/>
          <path d="M 300 205 L 294 202.5 L 294 207.5 Z" fill="#bae6fd"/>
          <text x="180" y="200" text-anchor="middle" font-size="11" fill="#f1f5f9">120.0 mm</text>
        </svg>"""
        v_ao = self._grade("c10_cad_annot.svg", cad_annot_only, pack="cad2d")
        self.assertFalse(v_ao["ok"])
        self.assertIn("EMPTY_DOCUMENT", {e["code"] for e in v_ao["errors"]})

        # Positive guardrail: open 2D orthographic projection in cad2d passes.
        cad_open_proj = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="240">
          <rect x="0" y="0" width="360" height="240" fill="#0d2d53"/>
          <path d="M 60 60 L 280 60 L 280 160 L 140 160" fill="none" stroke="#f1f5f9" stroke-width="1.5"/>
          <line x1="60" y1="200" x2="280" y2="200" stroke="#bae6fd" stroke-width="1.2"/>
          <text x="170" y="195" text-anchor="middle" font-size="11" fill="#f1f5f9">220.0 mm</text>
        </svg>"""
        v_op = self._grade("c10_cad_open_proj.svg", cad_open_proj, pack="cad2d")
        self.assertTrue(v_op["ok"], v_op["errors"])

    # ------------------------------------------------------------------
    # M2-I3 + C03 + C04 + P2-5 + P2-6: Connectors, Subpaths & Crossings
    # ------------------------------------------------------------------

    def test_m2_i3_c03_unconnected_12px_boundary_and_floating_text(self) -> None:
        def _gap_svg(end_x: float) -> str:
            return f"""<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
              <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
              <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <path d="M 110 65 L {end_x} 65" fill="none" stroke="#0f172a" stroke-width="2"/>
            </svg>"""

        # 12.0px gap passes; 12.5px and 13.0px fail UNCONNECTED with limit == 12.0.
        self.assertTrue(self._grade("gap_12.svg", _gap_svg(258.0), pack="figure")["ok"])
        for gap_name, end_x in (("12_5px", 257.5), ("13px", 257.0)):
            with self.subTest(gap=gap_name):
                v = self._grade(f"gap_{gap_name}.svg", _gap_svg(end_x), pack="figure")
                self.assertFalse(v["ok"])
                u_errs = [e for e in v["errors"] if e["code"] == "UNCONNECTED"]
                self.assertEqual(len(u_errs), 1)
                self.assertEqual(u_errs[0]["limit"], 12.0)

        # Floating text without an attached shape must still fail UNCONNECTED.
        float_txt_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 240 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <text x="245" y="69" font-size="14" fill="#0f172a">FloatingOnly</text>
        </svg>"""
        v_ft = self._grade("p2_6_float_txt.svg", float_txt_svg, pack="figure")
        self.assertFalse(v_ft["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_ft["errors"]})

    def test_c04_p2_5_multi_subpath_t_junction_and_vertex_crossings(self) -> None:
        # C04 repro 1: single <path> with two crossing M subpaths -> crossings == 1.
        concat_cross = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="220">
          <rect x="0" y="0" width="380" height="220" fill="#ffffff"/>
          <rect x="20" y="20" width="80" height="45" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="20" y="150" width="80" height="45" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="280" y="20" width="80" height="45" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="280" y="150" width="80" height="45" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 100 42 L 280 172 M 100 172 L 280 42" fill="none" stroke="#1e293b" stroke-width="1.5"/>
        </svg>"""
        v_cc = self._grade("c04_concat.svg", concat_cross, pack="arch", max_crossings=0)
        self.assertFalse(v_cc["ok"])
        self.assertEqual(v_cc["metrics"]["crossings"], 1)
        self.assertIn("CROSSING_BUDGET", {e["code"] for e in v_cc["errors"]})

        # C04 repro 2: single <path> valid T-junction passes UNCONNECTED and has 0 crossings.
        tjunc = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="240">
          <rect x="0" y="0" width="380" height="240" fill="#ffffff"/>
          <rect x="10" y="90" width="50" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="300" y="90" width="50" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="160" y="180" width="40" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 60 110 H 300 M 180 180 V 110" fill="none" stroke="#1e293b" stroke-width="1.5"/>
        </svg>"""
        v_tj = self._grade("c04_tjunc.svg", tjunc, pack="arch", max_crossings=0)
        self.assertTrue(v_tj["ok"], v_tj["errors"])
        self.assertEqual(v_tj["metrics"]["crossings"], 0)

        # P2-5 + C04 vertex crossings: S-curves, mirrored curves, collinear-split, vertex-on-interior, redundant L190 107.
        boxes = """
          <rect x="0" y="0" width="400" height="300" fill="#ffffff"/>
          <rect x="40" y="20" width="80" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="40" y="230" width="80" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="280" y="20" width="80" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="280" y="230" width="80" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
        """
        vertex_cases = [
            (
                "s_curves",
                '<path d="M 120 45 C 210 45 190 255 280 255" fill="none" stroke="#1e293b" stroke-width="1.5"/>'
                '<path d="M 120 255 C 230 250 170 50 280 45" fill="none" stroke="#1e293b" stroke-width="1.5"/>',
            ),
            (
                "mirrored_curves",
                '<path d="M 120 45 C 200 45 200 255 280 255" fill="none" stroke="#1e293b" stroke-width="1.5"/>'
                '<path d="M 120 255 C 200 255 200 45 280 45" fill="none" stroke="#1e293b" stroke-width="1.5"/>',
            ),
            (
                "collinear_split",
                '<path d="M 120 45 L 200 150 L 280 255" fill="none" stroke="#1e293b" stroke-width="1.5"/>'
                '<path d="M 120 255 L 200 150 L 280 45" fill="none" stroke="#1e293b" stroke-width="1.5"/>',
            ),
            (
                "vertex_on_interior",
                '<path d="M 120 45 L 200 150 L 280 45" fill="none" stroke="#1e293b" stroke-width="1.5"/>'
                '<path d="M 120 255 L 200 150 L 280 255" fill="none" stroke="#1e293b" stroke-width="1.5"/>',
            ),
        ]
        # Note: vertex_on_interior above is a tangential bounce (A,A,B,B) -> 0 crossings!
        for name, paths_xml in vertex_cases:
            svg = f'<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300">{boxes}{paths_xml}</svg>'
            with self.subTest(vcase=name):
                vv = self._grade(f"p2_5_{name}.svg", svg, pack="arch", max_crossings=0, check_pixels=False)
                if name == "vertex_on_interior":
                    self.assertEqual(vv["metrics"]["crossings"], 0)
                else:
                    self.assertEqual(vv["metrics"]["crossings"], 1)
                    self.assertIn("CROSSING_BUDGET", {e["code"] for e in vv["errors"]})

        # True vertex-on-interior crossing: horizontal split at (200,150) crossed vertically.
        voi_cross = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="300">
          <rect x="0" y="0" width="400" height="300" fill="#ffffff"/>
          <rect x="20" y="130" width="80" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="300" y="130" width="80" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="160" y="20" width="80" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="160" y="240" width="80" height="40" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 100 150 L 200 150 L 300 150" fill="none" stroke="#1e293b" stroke-width="1.5"/>
          <path d="M 200 60 L 200 240" fill="none" stroke="#1e293b" stroke-width="1.5"/>
        </svg>"""
        v_voi = self._grade("p2_5_voi_cross.svg", voi_cross, pack="arch", max_crossings=0, check_pixels=False)
        self.assertEqual(v_voi["metrics"]["crossings"], 1)
        self.assertIn("CROSSING_BUDGET", {e["code"] for e in v_voi["errors"]})

    # ------------------------------------------------------------------
    # M2-I1 + C01 + C02 + P2-4 + P3-10 + P3-11: Unified Paint-Order Plan BFS
    # ------------------------------------------------------------------

    def test_m2_i1_c01_c02_p2_4_p3_11_plan_unified_bfs_and_paint_order(self) -> None:
        # M2-I1 repro: Room A closed rect (open door) + Room B 4 independent <line>s (sealed) -> EGRESS_BLOCKED.
        mixed_sealed = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200">
          <rect x="0" y="0" width="400" height="200" fill="#ffffff"/>
          <rect x="20" y="40" width="140" height="120" fill="none" stroke="#000000" stroke-width="2"/>
          <line x1="20" y1="75" x2="20" y2="125" stroke="#ffffff" stroke-width="4"/>
          <line x1="210" y1="40" x2="370" y2="40" stroke="#000000" stroke-width="2"/>
          <line x1="370" y1="40" x2="370" y2="160" stroke="#000000" stroke-width="2"/>
          <line x1="370" y1="160" x2="210" y2="160" stroke="#000000" stroke-width="2"/>
          <line x1="210" y1="160" x2="210" y2="40" stroke="#000000" stroke-width="2"/>
          <text x="60" y="105" font-size="16" fill="#000000">Room A</text>
          <text x="250" y="105" font-size="16" fill="#000000">Room B</text>
        </svg>"""
        v_ms = self._grade(
            "m2_i1_sealed.svg",
            mixed_sealed,
            pack="plan",
            check_plan_egress=True,
            required_terms=["Room A", "Room B"],
            min_door_px=36.0,
        )
        self.assertFalse(v_ms["ok"])
        self.assertEqual(v_ms["metrics"]["room_count"], 2)
        eg_rooms = {e.get("room") for e in v_ms["errors"] if e["code"] == "EGRESS_BLOCKED"}
        self.assertIn("Room B", eg_rooms)

        # Open counterpart of M2-I1 (Room B gets a 50px white door break after its lines) -> PASS.
        mixed_open = mixed_sealed.replace(
            '<text x="60"',
            '<line x1="370" y1="75" x2="370" y2="125" stroke="#ffffff" stroke-width="4"/><text x="60"',
        )
        v_mo = self._grade(
            "m2_i1_open.svg",
            mixed_open,
            pack="plan",
            check_plan_egress=True,
            required_terms=["Room A", "Room B"],
            min_door_px=36.0,
        )
        self.assertTrue(v_mo["ok"], v_mo["errors"])
        self.assertEqual(v_mo["metrics"]["room_count"], 2)

        # C01 repro 1: interior partition sealing Studio -> EGRESS_BLOCKED.
        partition_sealed = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <path d="M130 40V220" fill="none" stroke="#000000" stroke-width="4"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_part = self._grade("c01_partition.svg", partition_sealed, pack="plan")
        self.assertFalse(v_part["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_part["errors"]})

        # P2-4 repro: interior polyline sealed closet inside open room -> EGRESS_BLOCKED.
        closet_sealed = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <path d="M140 40 L140 100 L300 100" fill="none" stroke="#000000" stroke-width="4"/>
          <text x="220" y="75" text-anchor="middle" font-size="12" fill="#0f172a">Closet</text>
          <text x="180" y="170" text-anchor="middle" font-size="12" fill="#0f172a">Hall</text>
        </svg>"""
        v_closet = self._grade("p2_4_closet.svg", closet_sealed, pack="plan")
        self.assertFalse(v_closet["ok"])
        self.assertIn("Closet", {e.get("room") for e in v_closet["errors"] if e["code"] == "EGRESS_BLOCKED"})

        # C01 repro 2: standalone walls with fixture covering gap -> EGRESS_BLOCKED.
        standalone_fix_blocked = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <path d="M60 40H300 M300 40V220 M300 220H60 M60 220V160 M60 100V40" fill="none" stroke="#000000" stroke-width="2"/>
          <rect x="59" y="92" width="40" height="76" fill="#cbd5e1" stroke="#334155" stroke-width="1.5"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Room</text>
        </svg>"""
        v_sfb = self._grade("c01_standalone_fix.svg", standalone_fix_blocked, pack="plan")
        self.assertFalse(v_sfb["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_sfb["errors"]})

        # P2-3: stroke-only fixture across exterior door -> EGRESS_BLOCKED.
        stroke_fix_blocked = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <rect x="61" y="96" width="40" height="68" fill="none" stroke="#334155" stroke-width="1.5"/>
          <text x="200" y="130" text-anchor="middle" font-size="13" fill="#0f172a">BlockedLab</text>
        </svg>"""
        v_stf = self._grade("p2_3_plan_stroke_fix.svg", stroke_fix_blocked, pack="plan")
        self.assertFalse(v_stf["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_stf["errors"]})

        # C01 + P2-4: wall-less text-only plan fails closed with EGRESS_BLOCKED.
        text_only_plan = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <text x="180" y="130" text-anchor="middle" font-size="14" fill="#0f172a">Vault</text>
        </svg>"""
        v_top = self._grade("c01_text_only_plan.svg", text_only_plan, pack="plan")
        self.assertFalse(v_top["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_top["errors"]})

        # C02 repro 1: white break drawn BEFORE room rect -> EGRESS_BLOCKED & empty door_widths.
        reversed_break = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_rev = self._grade("c02_reversed.svg", reversed_break, pack="plan")
        self.assertFalse(v_rev["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_rev["errors"]})
        self.assertEqual(v_rev["metrics"]["door_widths_px"], [])

        # C02 repro 2: fixture extending 4px past jambs (y=96, h=68) blocks y=100..160 door -> EGRESS_BLOCKED.
        tight_blocker = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <rect x="61" y="96" width="40" height="68" fill="#cbd5e1" stroke="#334155" stroke-width="1.5"/>
          <text x="200" y="130" text-anchor="middle" font-size="13" fill="#0f172a">BlockedLab</text>
        </svg>"""
        v_tb = self._grade("c02_tight_blocker.svg", tight_blocker, pack="plan")
        self.assertFalse(v_tb["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_tb["errors"]})

        # C02 repro 3: standalone unfilled wall path with white door break AFTER it -> PASS with width 60.
        standalone_white_break = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <path d="M60 40H300 M300 40V220 M300 220H60 M60 220V40" fill="none" stroke="#000000" stroke-width="2"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_swb = self._grade("c02_standalone_break.svg", standalone_white_break, pack="plan", min_door_px=40.0)
        self.assertTrue(v_swb["ok"], v_swb["errors"])
        self.assertEqual(v_swb["metrics"]["door_widths_px"], [60.0])

        # C02 repro 4: narrow 6px physical gap fails DOOR_CLEARANCE with min_door_px=40.
        gap_6px = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <path d="M60 40H300 M300 40V220 M300 220H60 M60 220V106 M60 100V40" fill="none" stroke="#000000" stroke-width="2"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Room</text>
        </svg>"""
        v_g6 = self._grade("c02_gap6.svg", gap_6px, pack="plan", min_door_px=40.0)
        self.assertFalse(v_g6["ok"])
        self.assertIn("DOOR_CLEARANCE", {e["code"] for e in v_g6["errors"]})
        self.assertIn(6.0, v_g6["metrics"]["door_widths_px"])

        # P3-11: colored glazing rect drawn after break is a window -> EGRESS_BLOCKED.
        glazing_rect_win = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="130" y1="40" x2="230" y2="40" stroke="#ffffff" stroke-width="4"/>
          <rect x="130" y="37" width="100" height="6" fill="#bfdbfe" stroke="#1d4ed8" stroke-width="1"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">GlazedRoom</text>
        </svg>"""
        v_gr = self._grade("p3_11_glazing_rect.svg", glazing_rect_win, pack="plan")
        self.assertFalse(v_gr["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_gr["errors"]})

        # P3-10: large 20000x20000 plan canvas stays fast via <= 250k BFS grid cell cap.
        huge_plan = """<svg xmlns="http://www.w3.org/2000/svg" width="20000" height="20000">
          <rect x="0" y="0" width="20000" height="20000" fill="#ffffff"/>
          <rect x="2000" y="2000" width="8000" height="6000" fill="#f8fafc" stroke="#0f172a" stroke-width="40"/>
          <line x1="2000" y1="4000" x2="2000" y2="6000" stroke="#ffffff" stroke-width="80"/>
          <text x="6000" y="5000" text-anchor="middle" font-size="400" fill="#0f172a">Hall</text>
        </svg>"""
        v_huge = self._grade("p3_10_huge_plan.svg", huge_plan, pack="plan", check_pixels=False)
        self.assertTrue(v_huge["ok"], v_huge["errors"])

    # ------------------------------------------------------------------
    # C14 + P3-1 + P3-10 (D-009): Token Match, Strict JSON, Timeouts
    # ------------------------------------------------------------------

    def test_p3_1_token_boundary_missing_term(self) -> None:
        svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="100">
          <rect x="0" y="0" width="320" height="100" fill="#ffffff"/>
          <text x="30" y="55" font-size="14" fill="#0f172a">Rapid queue R60 1000.0</text>
        </svg>"""
        for bad_term in ("API", "R6", "100"):
            with self.subTest(term=bad_term):
                v = self._grade(f"p3_1_{bad_term}.svg", svg, required_terms=[bad_term])
                self.assertFalse(v["ok"])
                self.assertEqual([e["code"] for e in v["errors"]], ["MISSING_TERM"])

        v_ok = self._grade("p3_1_ok.svg", svg, required_terms=["Rapid", "R60", "1000.0"])
        self.assertTrue(v_ok["ok"], v_ok["errors"])

    def test_c14_p3_10_nonfinite_flags_strict_json_and_timeout(self) -> None:
        clean = _write_svg(
            self.tmp,
            "c14_clean.svg",
            """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="100">
              <rect x="0" y="0" width="240" height="100" fill="#ffffff"/>
              <text x="40" y="55" font-size="14" fill="#0f172a">StrictJSON</text>
            </svg>""",
        )
        # Non-finite CLI flags must exit 2 (usage error), never 0 or bare NaN JSON.
        for flag, val in (
            ("--min-font-px", "nan"),
            ("--min-font-px", "inf"),
            ("--min-target-px", "nan"),
            ("--min-door-px", "-inf"),
            ("--zoom", "nan"),
            ("--zoom", "0"),
        ):
            with self.subTest(flag=flag, val=val):
                proc = subprocess.run(
                    [sys.executable, str(ORACLE_PATH), str(clean), flag, val],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

        # API raises ValueError on non-finite parameters.
        with self.assertRaises(ValueError):
            grade_svg(clean, min_font_px=float("nan"))
        with self.assertRaises(ValueError):
            grade_svg(clean, zoom=float("inf"))

        # Subprocess timeout maps cleanly to RuntimeError (exit 2 in CLI).
        with mock.patch.object(
            svg_oracle_mod.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["usvg"], timeout=30.0),
        ):
            with self.assertRaises(RuntimeError):
                grade_svg(clean)

        # Strict JSON decoder rejects any NaN/Infinity token in CLI output.
        p_ok = subprocess.run(
            [sys.executable, str(ORACLE_PATH), str(clean), "--json"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(p_ok.returncode, 0)

        def _reject_const(tok: str) -> None:
            raise ValueError(f"Non-standard JSON constant: {tok}")

        parsed = json.loads(p_ok.stdout, parse_constant=_reject_const)
        self.assertTrue(parsed["ok"])

    # ------------------------------------------------------------------
    # Live Guardrail Matrices (§4): 15/15 sculta-2d, d2 person/c4/dashed/fan/HTTPS TP, dot clusters
    # ------------------------------------------------------------------

    def test_live_sculta_2d_15_file_theme_matrix_without_sculta2d_fonts(self) -> None:
        if not SCULTA_2D_BIN.is_file():
            if os.environ.get("SCULTA_BENCH_REQUIRE_TOOLS") == "1":
                self.fail(
                    f"SCULTA_BENCH_REQUIRE_TOOLS=1 but sculta-2d binary absent at {SCULTA_2D_BIN}"
                )
            self.skipTest(f"sculta-2d binary absent at {SCULTA_2D_BIN}")

        pack_checks = {
            "figure": {"required_terms": ["Gateway", "Auth Service", "Primary DB"]},
            "arch": {"required_terms": ["Web Client", "DMZ", "Core"], "max_crossings": 0},
            "wire": {"required_terms": ["Sign In", "Continue", "Dashboard"], "min_target_px": 44.0},
            "plan": {
                "required_terms": ["Entry Hall", "Bench Lab"],
                "check_plan_egress": True,
                "min_door_px": 36.0,
            },
            "cad2d": {"required_terms": ["100.0", "R6.0"]},
        }

        for pack, opts in pack_checks.items():
            insp = subprocess.run(
                [str(SCULTA_2D_BIN), "inspect", "--topic", f"pack:{pack}"],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(insp.returncode, 0, insp.stderr)
            base_recipe = json.loads(insp.stdout)["recipe"]
            for theme in ("clean-light", "clean-dark", "blueprint"):
                with self.subTest(pack=pack, theme=theme):
                    r_themed = re.sub(r'theme\("[^"]+"\)', f'theme("{theme}")', base_recipe)
                    if "theme(" not in r_themed:
                        r_themed = f'theme("{theme}")\n' + r_themed
                    pipe_p = self.tmp / f"{pack}_{theme}.pipe"
                    svg_p = self.tmp / f"{pack}_{theme}.svg"
                    pipe_p.write_text(r_themed, encoding="utf-8")
                    exp = subprocess.run(
                        [str(SCULTA_2D_BIN), "export", "--out", str(svg_p), str(pipe_p)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(exp.returncode, 0, exp.stderr)
                    verdict = grade_svg(svg_p, pack=pack, **opts)
                    self.assertTrue(verdict["ok"], f"{pack}/{theme} failed: {verdict['errors']}")

    def test_live_d2_person_c4_dashed_fan_and_dark_https_tp(self) -> None:
        self._require_tool("d2")

        clean_cases = [
            ("person_t0", "a: Alpha {shape: person}\nb: Beta\na -> b\n", "0", "figure", {}),
            ("person_t200", "a: Alpha {shape: person}\nb: Beta\na -> b\n", "200", "figure", {}),
            ("person_t300", "a: Alpha {shape: person}\nb: Beta\na -> b\n", "300", "figure", {}),
            ("c4_person", "a: Alpha {shape: c4-person}\nb: Beta\na -> b\n", "0", "figure", {}),
            (
                "dashed_labels",
                "a: API\nb: Queue\na -> b: async {style.stroke-dash: 4}\n",
                "0",
                "arch",
                {"max_crossings": 0},
            ),
            (
                "fan_dagre",
                "hub: Hub\na: A\nb: B\nc: C\nhub -> a\nhub -> b\nhub -> c\n",
                "0",
                "arch",
                {"max_crossings": 0},
            ),
        ]
        for name, src, theme, pack, opts in clean_cases:
            with self.subTest(d2_case=name):
                ds = self.tmp / f"{name}.d2"
                do = self.tmp / f"{name}.svg"
                ds.write_text(src, encoding="utf-8")
                proc = subprocess.run(
                    ["d2", "--theme", theme, str(ds), str(do)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                v = grade_svg(do, pack=pack, **opts)
                self.assertTrue(v["ok"], f"d2 {name} failed: {v['errors']}")

        # Guardrail: d2 theme 200 HTTPS inside container (#BAC2DE on #585B70 = 3.77:1) MUST still fail CONTRAST.
        ds_tp = self.tmp / "d2_dark_https.d2"
        do_tp = self.tmp / "d2_dark_https.svg"
        ds_tp.write_text("vpc: VPC {\n  api: API\n  db: DB\n  api -> db: HTTPS\n}\n", encoding="utf-8")
        proc_tp = subprocess.run(
            ["d2", "--theme", "200", str(ds_tp), str(do_tp)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_tp.returncode, 0, proc_tp.stderr)
        v_tp = grade_svg(do_tp, pack="arch")
        self.assertFalse(v_tp["ok"])
        c_errs = [e for e in v_tp["errors"] if e["code"] == "CONTRAST" and e.get("text") == "HTTPS"]
        self.assertTrue(c_errs, f"Expected HTTPS CONTRAST true positive, got: {v_tp['errors']}")
        self.assertAlmostEqual(c_errs[0]["measured"], 3.77, delta=0.15)

    def test_live_dot_clusters_and_dashed_edges(self) -> None:
        self._require_tool("dot")
        dot_src = self.tmp / "cluster.dot"
        dot_svg = self.tmp / "cluster.svg"
        dot_src.write_text(
            'digraph G {\n'
            '  rankdir=LR;\n'
            '  subgraph cluster_0 {\n'
            '    label="VPC"; style=filled; fillcolor="#f1f5f9";\n'
            '    a [label="API" shape=box style=filled fillcolor="#dbeafe"];\n'
            '    b [label="DB" shape=box style=filled fillcolor="#dcfce7"];\n'
            '    a -> b [label="SQL" style=dashed];\n'
            '  }\n'
            '}\n',
            encoding="utf-8",
        )
        proc = subprocess.run(
            ["dot", "-Tsvg", str(dot_src), "-o", str(dot_svg)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        v = grade_svg(dot_svg, pack="arch", max_crossings=0, required_terms=["VPC", "API", "DB", "SQL"])
        self.assertTrue(v["ok"], v["errors"])

    # ------------------------------------------------------------------
    # Refine Cycle 2 Closure Tests: M2-I1, R1-01 + N3, R1-03, R1-04, R1-P1-1
    # ------------------------------------------------------------------

    def test_r2_m2_i1_mixed_stroke_weight_rooms_independent(self) -> None:
        # Room A: 4px black rect + 8px white break (50px); Room B: 2px standalone black lines.
        mixed_4px_2px_sealed = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="200">
          <rect x="0" y="0" width="400" height="200" fill="#ffffff"/>
          <rect x="20" y="40" width="140" height="120" fill="none" stroke="#000000" stroke-width="4"/>
          <line x1="20" y1="75" x2="20" y2="125" stroke="#ffffff" stroke-width="8"/>
          <line x1="210" y1="40" x2="370" y2="40" stroke="#000000" stroke-width="2"/>
          <line x1="370" y1="40" x2="370" y2="160" stroke="#000000" stroke-width="2"/>
          <line x1="370" y1="160" x2="210" y2="160" stroke="#000000" stroke-width="2"/>
          <line x1="210" y1="160" x2="210" y2="40" stroke="#000000" stroke-width="2"/>
          <text x="60" y="105" font-size="16" fill="#000000">Room A</text>
          <text x="250" y="105" font-size="16" fill="#000000">Room B</text>
        </svg>"""
        v_sealed = self._grade(
            "r2_m2_i1_sealed.svg",
            mixed_4px_2px_sealed,
            pack="plan",
            check_plan_egress=True,
            required_terms=["Room A", "Room B"],
            min_door_px=36.0,
        )
        self.assertFalse(v_sealed["ok"])
        self.assertEqual(v_sealed["metrics"]["room_count"], 2)
        self.assertEqual(v_sealed["metrics"]["door_widths_px"], [50.0])
        eg_rooms = {e.get("room") for e in v_sealed["errors"] if e["code"] == "EGRESS_BLOCKED"}
        self.assertIn("Room B", eg_rooms)

        # Open counterpart: add a 50px white door break on Room B's 2px right wall -> PASS.
        mixed_4px_2px_open = mixed_4px_2px_sealed.replace(
            '<text x="60"',
            '<line x1="370" y1="75" x2="370" y2="125" stroke="#ffffff" stroke-width="4"/><text x="60"',
        )
        v_open = self._grade(
            "r2_m2_i1_open.svg",
            mixed_4px_2px_open,
            pack="plan",
            check_plan_egress=True,
            required_terms=["Room A", "Room B"],
            min_door_px=36.0,
        )
        self.assertTrue(v_open["ok"], v_open["errors"])
        self.assertEqual(v_open["metrics"]["room_count"], 2)
        self.assertEqual(v_open["metrics"]["door_widths_px"], [50.0, 50.0])

    def test_r2_r1_01_n3_full_cross_wall_coverage_rect_breaks_and_zero_anchor(self) -> None:
        # 1. Offset white break (x=62 on x=60, 2px wall, 4px break -> leaves wall pixels at x=59) -> EGRESS_BLOCKED.
        offset_break = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>
          <line x1="62" y1="100" x2="62" y2="160" stroke="#ffffff" stroke-width="4"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_off = self._grade("r1_01_offset.svg", offset_break, pack="plan", min_door_px=40.0)
        self.assertFalse(v_off["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_off["errors"]})
        self.assertEqual(v_off["metrics"]["door_widths_px"], [])

        # 2. Under-wide break: 4px white break on 10px wall -> EGRESS_BLOCKED.
        thin_break = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="10"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="4"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_thin = self._grade("r1_01_thin_break.svg", thin_break, pack="plan", min_door_px=40.0)
        self.assertFalse(v_thin["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_thin["errors"]})
        self.assertEqual(v_thin["metrics"]["door_widths_px"], [])

        # 3. Full-coverage control: 12px white break on 10px wall -> PASS.
        wide_break = thin_break.replace('stroke-width="4"', 'stroke-width="12"')
        v_wide = self._grade("r1_01_wide_break.svg", wide_break, pack="plan", min_door_px=40.0)
        self.assertTrue(v_wide["ok"], v_wide["errors"])
        self.assertEqual(v_wide["metrics"]["door_widths_px"], [60.0])

        # 4. Filled wall bar coverage: 4px break on 10px filled bar -> EGRESS_BLOCKED; 12px break -> PASS.
        bar_base = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="55" y="40" width="10" height="180" fill="#0f172a"/>
          <rect x="55" y="40" width="250" height="10" fill="#0f172a"/>
          <rect x="295" y="40" width="10" height="180" fill="#0f172a"/>
          <rect x="55" y="210" width="250" height="10" fill="#0f172a"/>
          <line x1="60" y1="100" x2="60" y2="160" stroke="#ffffff" stroke-width="{brk}"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_bar_fail = self._grade("r1_01_bar_fail.svg", bar_base.format(brk="4"), pack="plan", min_door_px=40.0)
        self.assertFalse(v_bar_fail["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_bar_fail["errors"]})
        v_bar_ok = self._grade("r1_01_bar_ok.svg", bar_base.format(brk="12"), pack="plan", min_door_px=40.0)
        self.assertTrue(v_bar_ok["ok"], v_bar_ok["errors"])
        self.assertEqual(v_bar_ok["metrics"]["door_widths_px"], [60.0])

        # 5. Zero-anchor sealed 4-segment room (no text) -> EGRESS_BLOCKED.
        empty_sealed = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <path d="M60 40H300 M300 40V220 M300 220H60 M60 220V40" fill="none" stroke="#000000" stroke-width="2"/>
        </svg>"""
        v_es = self._grade("r1_01_empty_sealed.svg", empty_sealed, pack="plan")
        self.assertFalse(v_es["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_es["errors"]})

        # 6. 4-segment sealed room + exterior-only "Vault" at (180, 30) -> EGRESS_BLOCKED.
        ext_vault = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <path d="M60 40H300 M300 40V220 M300 220H60 M60 220V40" fill="none" stroke="#000000" stroke-width="2"/>
          <text x="180" y="30" text-anchor="middle" font-size="13" fill="#0f172a">Vault</text>
        </svg>"""
        v_ev = self._grade("r1_01_ext_vault.svg", ext_vault, pack="plan")
        self.assertFalse(v_ev["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_ev["errors"]})

        # 7. N3: white filled-<rect> door break spanning full wall thickness (60x8 on 4px wall AND 60x12 on 10px wall) -> PASS.
        rect_break_4px = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="4"/>
          <rect x="150" y="36" width="60" height="8" fill="#ffffff" stroke="none"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_rb4 = self._grade("r1_01_n3_rect4.svg", rect_break_4px, pack="plan", min_door_px=40.0)
        self.assertTrue(v_rb4["ok"], v_rb4["errors"])
        self.assertEqual(v_rb4["metrics"]["door_widths_px"], [60.0])

        rect_break_10px = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="10"/>
          <rect x="150" y="34" width="60" height="12" fill="#ffffff" stroke="none"/>
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        v_rb10 = self._grade("r1_01_n3_rect10.svg", rect_break_10px, pack="plan", min_door_px=40.0)
        self.assertTrue(v_rb10["ok"], v_rb10["errors"])
        self.assertEqual(v_rb10["metrics"]["door_widths_px"], [60.0])

        # P3-11 guardrail: colored glazing rect drawn AFTER white rect break is still a window -> EGRESS_BLOCKED.
        rect_break_glazed = rect_break_4px.replace(
            '<text x="180"',
            '<rect x="150" y="37" width="60" height="6" fill="#bfdbfe" stroke="#1d4ed8" stroke-width="1"/><text x="180"',
        )
        v_rbg = self._grade("r1_01_n3_glazed.svg", rect_break_glazed, pack="plan")
        self.assertFalse(v_rbg["ok"])
        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v_rbg["errors"]})

    def test_r2_r1_03_coincident_duplicate_connectors_text_on_line(self) -> None:
        # Duplicated unmasked connector immediately before text MUST fail TEXT_ON_LINE.
        dup_unmasked_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_dup = self._grade("r1_03_dup_fail.svg", dup_unmasked_svg)
        self.assertFalse(v_dup["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_dup["errors"]})

        # Positive controls: duplicated connectors covered by opaque pill or <mask> stay clean.
        dup_halo_svg = dup_unmasked_svg.replace(
            '<text x="200"',
            '<rect x="172" y="54" width="56" height="22" rx="4" fill="#ffffff" stroke="none"/><text x="200"',
        )
        v_dup_halo = self._grade("r1_03_dup_halo_ok.svg", dup_halo_svg)
        self.assertTrue(v_dup_halo["ok"], v_dup_halo["errors"])

        dup_mask_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <defs>
            <mask id="cut" maskUnits="userSpaceOnUse" x="0" y="0" width="400" height="140">
              <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
              <rect x="172" y="54" width="56" height="22" fill="#000000"/>
            </mask>
          </defs>
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <g mask="url(#cut)">
            <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
            <path d="M 110 65 L 290 65" fill="none" stroke="#1e293b" stroke-width="2"/>
          </g>
          <text x="200" y="69" text-anchor="middle" font-size="13" fill="#0f172a">gRPC</text>
        </svg>"""
        v_dup_mask = self._grade("r1_03_dup_mask_ok.svg", dup_mask_svg)
        self.assertTrue(v_dup_mask["ok"], v_dup_mask["errors"])

    def test_r2_r1_04_exact_connector_paint_for_label_pill(self) -> None:
        # Exact R1-04 repro: card ends at y=44; connector at y=47 (paint starts y=46) and y=50 BOTH fail NODE_OVERLAP.
        for conn_y in (47, 50):
            svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="200" height="110">
              <rect x="0" y="0" width="200" height="110" fill="#ffffff"/>
              <rect x="5" y="30" width="20" height="36" fill="#aaeedd"/>
              <rect x="75" y="27" width="80" height="60" fill="#ccddee"/>
              <path d="M25 {conn_y}H75" stroke="black" stroke-width="2" fill="none"/>
              <rect x="30" y="20" width="75" height="24" fill="#fafafa"/>
              <text x="50" y="35" font-family="JetBrains Mono" font-size="10" fill="#0f172a">MMMMMM</text>
            </svg>"""
            with self.subTest(conn_y=conn_y):
                v = self._grade(f"r1_04_y{conn_y}.svg", svg, pack="figure")
                self.assertFalse(v["ok"])
                self.assertIn("NODE_OVERLAP", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["peer_box_count"], 3)

        # Positive control: genuine edge-label pill intersecting connector passes cleanly.
        pill_ok = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="120">
          <rect x="0" y="0" width="320" height="120" fill="#ffffff"/>
          <rect x="20" y="35" width="70" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="230" y="35" width="70" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 90 60 L 230 60" stroke="#0f172a" stroke-width="2" fill="none"/>
          <rect x="132" y="49" width="56" height="22" rx="4" fill="#ffffff" stroke="none"/>
          <text x="160" y="64" text-anchor="middle" font-size="12" fill="#0f172a">HTTP</text>
        </svg>"""
        v_pill = self._grade("r1_04_pill_ok.svg", pill_ok, pack="figure")
        self.assertTrue(v_pill["ok"], v_pill["errors"])

    def test_r2_r1_p1_1_same_node_premerge_raw_and_guardrails(self) -> None:
        # 1. Raw SVG concentric double-border card -> PASS.
        raw_double_border = """<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200">
          <rect x="0" y="0" width="300" height="200" fill="#ffffff"/>
          <rect x="50" y="40" width="200" height="120" fill="#f8fafc" stroke="#1e293b" stroke-width="2"/>
          <rect x="55" y="45" width="190" height="110" fill="#f8fafc" stroke="#1e293b" stroke-width="2"/>
          <text x="150" y="105" text-anchor="middle" font-size="14" fill="#0f172a">Double Border</text>
        </svg>"""
        v_db = self._grade("r1_p1_1_raw_double.svg", raw_double_border, pack="figure")
        self.assertTrue(v_db["ok"], v_db["errors"])

        # 2. Raw SVG drop-shadow card (unstroked darker shadow offset (+4,+4) beneath white card) -> PASS.
        raw_drop_shadow = """<svg xmlns="http://www.w3.org/2000/svg" width="300" height="200">
          <rect x="0" y="0" width="300" height="200" fill="#ffffff"/>
          <rect x="54" y="44" width="200" height="120" fill="#cbd5e1" stroke="none"/>
          <rect x="50" y="40" width="200" height="120" fill="#ffffff" stroke="#334155" stroke-width="1.5"/>
          <text x="150" y="105" text-anchor="middle" font-size="14" fill="#0f172a">Shadow Card</text>
        </svg>"""
        v_ds = self._grade("r1_p1_1_raw_shadow.svg", raw_drop_shadow, pack="figure")
        self.assertTrue(v_ds["ok"], v_ds["errors"])

        # 3. Guardrail: two overlapping labeled cards in SAME <g> with SAME paint MUST still fail NODE_OVERLAP.
        same_g_interleaved = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="160">
          <rect x="0" y="0" width="320" height="160" fill="#ffffff"/>
          <g>
            <rect x="40" y="40" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
            <text x="80" y="74" text-anchor="middle" font-size="13" fill="#0f172a">Alpha</text>
            <rect x="48" y="46" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
            <text x="128" y="80" text-anchor="middle" font-size="13" fill="#0f172a">Beta</text>
          </g>
        </svg>"""
        v_sgi = self._grade("r1_p1_1_guard_interleaved.svg", same_g_interleaved, pack="figure")
        self.assertFalse(v_sgi["ok"])
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_sgi["errors"]})

        same_g_deferred_txt = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="160">
          <rect x="0" y="0" width="320" height="160" fill="#ffffff"/>
          <g>
            <rect x="40" y="40" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
            <rect x="48" y="46" width="120" height="60" fill="#dbeafe" stroke="#1d4ed8" stroke-width="1.5"/>
            <text x="72" y="74" text-anchor="middle" font-size="13" fill="#0f172a">Alpha</text>
            <text x="136" y="80" text-anchor="middle" font-size="13" fill="#0f172a">Beta</text>
          </g>
        </svg>"""
        v_sgd = self._grade("r1_p1_1_guard_deferred.svg", same_g_deferred_txt, pack="figure")
        self.assertFalse(v_sgd["ok"])
        self.assertIn("NODE_OVERLAP", {e["code"] for e in v_sgd["errors"]})

    def test_r2_r1_p1_1_live_d2_compound_shapes_and_theme300_matrix(self) -> None:
        self._require_tool("d2")

        clean_cases = [
            ("page_t0", "a: Page {shape: page}\n", "0", "figure"),
            ("page_t200", "a: Page {shape: page}\n", "200", "figure"),
            ("page_t300", "a: Page {shape: page}\n", "300", "figure"),
            ("multiple_t0", "a: Multi {style.multiple: true}\n", "0", "figure"),
            ("multiple_t300", "a: Multi {style.multiple: true}\n", "300", "figure"),
            ("dbl_node_t0", "a: Node {style.double-border: true}\n", "0", "figure"),
            ("dbl_node_t300", "a: Node {style.double-border: true}\n", "300", "figure"),
            ("dbl_cont_t0", "c: Box {style.double-border: true; a; b; a -> b}\n", "0", "figure"),
            ("dbl_cont_t300", "c: Box {style.double-border: true; a; b; a -> b}\n", "300", "figure"),
            ("grid_t300", "g: {grid-rows: 2; a; b; c; d}\n", "300", "figure"),
            ("sql_table_t300", "t: Users {shape: sql_table; id: int {constraint: primary_key}; name: text}\n", "300", "figure"),
            ("vpc_t300", "vpc: VPC {api; db; api -> db}\n", "300", "figure"),
        ]
        for name, src, theme, pack in clean_cases:
            with self.subTest(d2_r2=name):
                ds = self.tmp / f"{name}.d2"
                do = self.tmp / f"{name}.svg"
                ds.write_text(src, encoding="utf-8")
                proc = subprocess.run(
                    ["d2", "--theme", theme, str(ds), str(do)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr)
                v = grade_svg(do, pack=pack)
                self.assertTrue(v["ok"], f"d2 {name} failed: {v['errors']}")

        # d2_containers x theme 300: only known true positives (TEXT_ON_LINE/TEXT_OVERLAP), NO NODE_OVERLAP.
        ds_c = self.tmp / "d2_containers_t300.d2"
        do_c = self.tmp / "d2_containers_t300.svg"
        ds_c.write_text(
            "user: User\n"
            "vpc: VPC {\n"
            "  api: API\n"
            "  db: DB\n"
            "  api -> db: SQL\n"
            "}\n"
            "user -> vpc.api: browse\n",
            encoding="utf-8",
        )
        proc_c = subprocess.run(
            ["d2", "--theme", "300", str(ds_c), str(do_c)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_c.returncode, 0, proc_c.stderr)
        v_c = grade_svg(do_c, pack="arch")
        err_codes = {e["code"] for e in v_c["errors"]}
        self.assertNotIn("NODE_OVERLAP", err_codes, f"Unexpected NODE_OVERLAP: {v_c['errors']}")
        self.assertTrue(
            err_codes <= {"TEXT_ON_LINE", "TEXT_OVERLAP"},
            f"Unexpected error codes in d2_containers t300: {v_c['errors']}",
        )

    def test_r3_r2_01_masked_and_clipped_door_breaks(self) -> None:
        base_rect = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          {defs}
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="4"/>
          {patch}
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""

        def _mask_defs(x: int, y: int, w: int, h: int, units: str = "userSpaceOnUse") -> str:
            if units == "objectBoundingBox":
                return (
                    '<defs><mask id="cut" maskUnits="objectBoundingBox" x="0" y="0" width="1" height="1">'
                    '<rect x="0" y="0" width="1" height="1" fill="white"/>'
                    '<rect x="0" y="0" width="1" height="1" fill="black"/>'
                    "</mask></defs>"
                )
            return (
                '<defs><mask id="cut" maskUnits="userSpaceOnUse" x="0" y="0" width="360" height="260">'
                '<rect width="360" height="260" fill="white"/>'
                f'<rect x="{x}" y="{y}" width="{w}" height="{h}" fill="black"/>'
                "</mask></defs>"
            )

        primitives = {
            "rect": '<rect x="150" y="36" width="60" height="8" fill="#ffffff" stroke="none"{mod}/>',
            "line": '<line x1="150" x2="210" y1="40" y2="40" stroke="#ffffff" stroke-width="8"{mod}/>',
        }

        for kind, tmpl in primitives.items():
            # Unmasked control -> PASS [60.0]
            with self.subTest(kind=kind, case="unmasked"):
                svg = base_rect.format(defs="", patch=tmpl.format(mod=""))
                v = self._grade(f"r2_01_{kind}_unmasked.svg", svg, pack="plan", min_door_px=40.0)
                self.assertTrue(v["ok"], v["errors"])
                self.assertEqual(v["metrics"]["door_widths_px"], [60.0])

            # Black mask width 80 (covers entire 60px break) -> EGRESS_BLOCKED []
            with self.subTest(kind=kind, case="mask_w80"):
                svg = base_rect.format(
                    defs=_mask_defs(140, 30, 80, 20),
                    patch=tmpl.format(mod=' mask="url(#cut)"'),
                )
                v = self._grade(f"r2_01_{kind}_mask80.svg", svg, pack="plan", min_door_px=40.0)
                self.assertFalse(v["ok"])
                self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["door_widths_px"], [])

            # Black mask width 50 (hides 150..190, leaves 190..210 = 20px) -> DOOR_CLEARANCE [20.0]
            with self.subTest(kind=kind, case="mask_w50"):
                svg = base_rect.format(
                    defs=_mask_defs(140, 30, 50, 20),
                    patch=tmpl.format(mod=' mask="url(#cut)"'),
                )
                v = self._grade(f"r2_01_{kind}_mask50.svg", svg, pack="plan", min_door_px=40.0)
                self.assertFalse(v["ok"])
                self.assertIn("DOOR_CLEARANCE", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["door_widths_px"], [20.0])

            # Cross-wall half-height mask (hides y=30..40, leaving only bottom half visible) -> EGRESS_BLOCKED []
            with self.subTest(kind=kind, case="mask_half_wall"):
                svg = base_rect.format(
                    defs=_mask_defs(140, 30, 80, 10),
                    patch=tmpl.format(mod=' mask="url(#cut)"'),
                )
                v = self._grade(f"r2_01_{kind}_half.svg", svg, pack="plan", min_door_px=40.0)
                self.assertFalse(v["ok"])
                self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["door_widths_px"], [])

            # Partial <clipPath> (x=190, width=20) -> DOOR_CLEARANCE [20.0]
            with self.subTest(kind=kind, case="clip_partial"):
                cp_defs = '<defs><clipPath id="cp"><rect x="190" y="30" width="20" height="20"/></clipPath></defs>'
                svg = base_rect.format(defs=cp_defs, patch=tmpl.format(mod=' clip-path="url(#cp)"'))
                v = self._grade(f"r2_01_{kind}_clip_partial.svg", svg, pack="plan", min_door_px=40.0)
                self.assertFalse(v["ok"])
                self.assertIn("DOOR_CLEARANCE", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["door_widths_px"], [20.0])

            # Off-break <clipPath> -> EGRESS_BLOCKED []
            with self.subTest(kind=kind, case="clip_off"):
                cp_defs = '<defs><clipPath id="cp"><rect x="240" y="30" width="20" height="20"/></clipPath></defs>'
                svg = base_rect.format(defs=cp_defs, patch=tmpl.format(mod=' clip-path="url(#cp)"'))
                v = self._grade(f"r2_01_{kind}_clip_off.svg", svg, pack="plan", min_door_px=40.0)
                self.assertFalse(v["ok"])
                self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["door_widths_px"], [])

            # check_pixels=False with maskUnits="objectBoundingBox" -> fail closed EGRESS_BLOCKED []
            with self.subTest(kind=kind, case="nopx_obb_mask"):
                svg = base_rect.format(
                    defs=_mask_defs(0, 0, 1, 1, units="objectBoundingBox"),
                    patch=tmpl.format(mod=' mask="url(#cut)"'),
                )
                v = self._grade(
                    f"r2_01_{kind}_nopx_obb.svg",
                    svg,
                    pack="plan",
                    min_door_px=40.0,
                    check_pixels=False,
                )
                self.assertFalse(v["ok"])
                self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["door_widths_px"], [])

            # D-010: check_pixels=False fails closed on masked/clipped/filtered breaks (even partial masks).
            with self.subTest(kind=kind, case="nopx_unmasked"):
                svg = base_rect.format(defs="", patch=tmpl.format(mod=""))
                v = self._grade(
                    f"r2_01_{kind}_nopx_open.svg",
                    svg,
                    pack="plan",
                    min_door_px=40.0,
                    check_pixels=False,
                )
                self.assertTrue(v["ok"], v["errors"])
                self.assertEqual(v["metrics"]["door_widths_px"], [60.0])

            with self.subTest(kind=kind, case="nopx_usu_w80"):
                svg = base_rect.format(
                    defs=_mask_defs(140, 30, 80, 20),
                    patch=tmpl.format(mod=' mask="url(#cut)"'),
                )
                v = self._grade(
                    f"r2_01_{kind}_nopx_w80.svg",
                    svg,
                    pack="plan",
                    min_door_px=40.0,
                    check_pixels=False,
                )
                self.assertFalse(v["ok"])
                self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["door_widths_px"], [])

            with self.subTest(kind=kind, case="nopx_usu_w50"):
                svg = base_rect.format(
                    defs=_mask_defs(140, 30, 50, 20),
                    patch=tmpl.format(mod=' mask="url(#cut)"'),
                )
                v = self._grade(
                    f"r2_01_{kind}_nopx_w50.svg",
                    svg,
                    pack="plan",
                    min_door_px=40.0,
                    check_pixels=False,
                )
                self.assertFalse(v["ok"])
                self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                self.assertEqual(v["metrics"]["door_widths_px"], [])

        # R3-01 & R4-01 (D-010): 10px wall + 60x12 white patch / 12px white stroke with thin 2px
        # black mask strip (rect, implicit-close path, explicit-Z path) and evenodd clipPath.
        base_10px = """<svg xmlns="http://www.w3.org/2000/svg" width="360" height="260">
          {defs}
          <rect x="0" y="0" width="360" height="260" fill="#ffffff"/>
          <rect x="60" y="40" width="240" height="180" fill="#f8fafc" stroke="#0f172a" stroke-width="10"/>
          {patch}
          <text x="180" y="130" text-anchor="middle" font-size="13" fill="#0f172a">Studio</text>
        </svg>"""
        primitives_10px = {
            "rect12": '<rect x="150" y="34" width="60" height="12" fill="#ffffff" stroke="none"{mod}/>',
            "line12": '<line x1="150" x2="210" y1="40" y2="40" stroke="#ffffff" stroke-width="12"{mod}/>',
        }
        for kind, tmpl in primitives_10px.items():
            for check_px in (True, False):
                with self.subTest(kind=kind, case="unmasked_12_10", check_pixels=check_px):
                    svg = base_10px.format(defs="", patch=tmpl.format(mod=""))
                    v = self._grade(
                        f"r3_01_{kind}_open_px{int(check_px)}.svg",
                        svg,
                        pack="plan",
                        min_door_px=40.0,
                        check_pixels=check_px,
                    )
                    self.assertTrue(v["ok"], v["errors"])
                    self.assertEqual(v["metrics"]["door_widths_px"], [60.0])

                with self.subTest(kind=kind, case="strip_w80", check_pixels=check_px):
                    svg = base_10px.format(
                        defs=_mask_defs(140, 38, 80, 2),
                        patch=tmpl.format(mod=' mask="url(#cut)"'),
                    )
                    v = self._grade(
                        f"r3_01_{kind}_w80_px{int(check_px)}.svg",
                        svg,
                        pack="plan",
                        min_door_px=40.0,
                        check_pixels=check_px,
                    )
                    self.assertFalse(v["ok"])
                    self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                    self.assertEqual(v["metrics"]["door_widths_px"], [])

                with self.subTest(kind=kind, case="strip_w50", check_pixels=check_px):
                    svg = base_10px.format(
                        defs=_mask_defs(140, 38, 50, 2),
                        patch=tmpl.format(mod=' mask="url(#cut)"'),
                    )
                    v = self._grade(
                        f"r3_01_{kind}_w50_px{int(check_px)}.svg",
                        svg,
                        pack="plan",
                        min_door_px=40.0,
                        check_pixels=check_px,
                    )
                    self.assertFalse(v["ok"])
                    if check_px:
                        self.assertIn("DOOR_CLEARANCE", {e["code"] for e in v["errors"]})
                        self.assertEqual(v["metrics"]["door_widths_px"], [20.0])
                    else:
                        # D-010: masked breaks fail closed without raster verification.
                        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                        self.assertEqual(v["metrics"]["door_widths_px"], [])

                # R4-01: Implicit-close and explicit-Z mask paths (H220 full, H190 partial).
                for label, x_end, is_partial in (
                    ("impl_h220", 220, False),
                    ("expl_h220", 220, False),
                    ("impl_h190", 190, True),
                    ("expl_h190", 190, True),
                ):
                    z_suffix = " Z" if label.startswith("expl") else ""
                    mask_path_defs = (
                        '<defs><mask id="cut" maskUnits="userSpaceOnUse" x="0" y="0" width="360" height="260">'
                        '<rect width="360" height="260" fill="white"/>'
                        f'<path d="M140 38 H{x_end} V40 H140{z_suffix}" fill="black"/>'
                        "</mask></defs>"
                    )
                    with self.subTest(kind=kind, case=f"r4_01_{label}", check_pixels=check_px):
                        svg = base_10px.format(
                            defs=mask_path_defs,
                            patch=tmpl.format(mod=' mask="url(#cut)"'),
                        )
                        v = self._grade(
                            f"r4_01_{kind}_{label}_px{int(check_px)}.svg",
                            svg,
                            pack="plan",
                            min_door_px=40.0,
                            check_pixels=check_px,
                        )
                        self.assertFalse(v["ok"])
                        if is_partial and check_px:
                            self.assertIn("DOOR_CLEARANCE", {e["code"] for e in v["errors"]})
                            self.assertEqual(v["metrics"]["door_widths_px"], [20.0])
                        else:
                            self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                            self.assertEqual(v["metrics"]["door_widths_px"], [])

                # R4-01: evenodd clipPath hole (implicit-close and explicit-Z).
                for label, z_suffix in (("clip_eo_impl", ""), ("clip_eo_expl", " Z")):
                    clip_eo_defs = (
                        '<defs><clipPath id="cut">'
                        f'<path clip-rule="evenodd" d="M0 0H360V260H0Z M140 38H220V40H140{z_suffix}"/>'
                        "</clipPath></defs>"
                    )
                    with self.subTest(kind=kind, case=f"r4_01_{label}", check_pixels=check_px):
                        svg = base_10px.format(
                            defs=clip_eo_defs,
                            patch=tmpl.format(mod=' clip-path="url(#cut)"'),
                        )
                        v = self._grade(
                            f"r4_01_{kind}_{label}_px{int(check_px)}.svg",
                            svg,
                            pack="plan",
                            min_door_px=40.0,
                            check_pixels=check_px,
                        )
                        self.assertFalse(v["ok"])
                        self.assertIn("EGRESS_BLOCKED", {e["code"] for e in v["errors"]})
                        self.assertEqual(v["metrics"]["door_widths_px"], [])

    # ------------------------------------------------------------------
    # D-011: Glyph-Occupancy TEXT_ON_LINE & Terminal Arrowhead UNCONNECTED
    # ------------------------------------------------------------------

    def test_d011_text_on_line_glyph_occupancy_mask(self) -> None:
        # 1. Line passing through empty descender/whitespace region of all-caps text bbox
        #    (0 glyph-ink overlap) -> PASS (light & dark themes).
        ws_light_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 68 L 290 68" fill="none" stroke="#1e293b" stroke-width="1.5"/>
          <text x="200" y="65" text-anchor="middle" font-family="IBM Plex Sans" font-size="16" fill="#0f172a">DATA</text>
        </svg>"""
        v_ws_light = self._grade("d011_ws_light.svg", ws_light_svg)
        self.assertTrue(v_ws_light["ok"], v_ws_light["errors"])

        # Leading-space whitespace inside bbox (like dot edge label " -450 N ") -> PASS.
        ws_lead_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180">
          <rect x="0" y="0" width="320" height="180" fill="#ffffff"/>
          <rect x="80" y="10" width="120" height="36" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="80" y="134" width="120" height="36" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 142 46 L 142 134" fill="none" stroke="#1e293b" stroke-width="1.5"/>
          <text x="140" y="95" font-family="IBM Plex Sans" font-size="14" fill="#0f172a" xml:space="preserve">   -450 N </text>
        </svg>"""
        v_ws_lead = self._grade("d011_ws_lead.svg", ws_lead_svg)
        self.assertTrue(v_ws_lead["ok"], v_ws_lead["errors"])

        # Dark theme (light text on dark bg -> comp_rgb=(0,0,0)): empty descender space -> PASS,
        # glyph ink strike -> FAIL TEXT_ON_LINE.
        ws_dark_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#0f172a"/>
          <rect x="20" y="40" width="90" height="50" fill="#1e293b" stroke="#94a3b8" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#1e293b" stroke="#94a3b8" stroke-width="1.5"/>
          <path d="M 110 68 L 290 68" fill="none" stroke="#94a3b8" stroke-width="1.5"/>
          <text x="200" y="65" text-anchor="middle" font-family="IBM Plex Sans" font-size="16" fill="#f1f5f9">DATA</text>
        </svg>"""
        v_ws_dark = self._grade("d011_ws_dark.svg", ws_dark_svg)
        self.assertTrue(v_ws_dark["ok"], v_ws_dark["errors"])

        hit_dark_svg = ws_dark_svg.replace("M 110 68 L 290 68", "M 110 59 L 290 59")
        v_hit_dark = self._grade("d011_hit_dark.svg", hit_dark_svg)
        self.assertFalse(v_hit_dark["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_hit_dark["errors"]})

        # 2. True line crossing glyph ink -> FAIL TEXT_ON_LINE.
        hit_svg = ws_light_svg.replace("M 110 68 L 290 68", "M 110 59 L 290 59")
        v_hit = self._grade("d011_hit_ink.svg", hit_svg)
        self.assertFalse(v_hit["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_hit["errors"]})

        # 3. Opaque pill masking line over glyph ink -> PASS.
        pill_svg = hit_svg.replace(
            '<text x="200"',
            '<rect x="172" y="48" width="56" height="24" rx="4" fill="#ffffff" stroke="none"/><text x="200"',
        )
        v_pill = self._grade("d011_pill_ok.svg", pill_svg)
        self.assertTrue(v_pill["ok"], v_pill["errors"])

        # 4. <mask> cutout over glyph ink -> PASS.
        mask_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <defs>
            <mask id="cut" maskUnits="userSpaceOnUse" x="0" y="0" width="400" height="140">
              <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
              <rect x="172" y="48" width="56" height="24" fill="#000000"/>
            </mask>
          </defs>
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="290" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <g mask="url(#cut)">
            <path d="M 110 59 L 290 59" fill="none" stroke="#1e293b" stroke-width="1.5"/>
          </g>
          <text x="200" y="65" text-anchor="middle" font-family="IBM Plex Sans" font-size="16" fill="#0f172a">DATA</text>
        </svg>"""
        v_mask = self._grade("d011_mask_ok.svg", mask_svg)
        self.assertTrue(v_mask["ok"], v_mask["errors"])

        # 5. Coincident duplicate strokes crossing glyph ink -> FAIL TEXT_ON_LINE.
        dup_svg = hit_svg.replace(
            '<path d="M 110 59 L 290 59" fill="none" stroke="#1e293b" stroke-width="1.5"/>',
            '<path d="M 110 59 L 290 59" fill="none" stroke="#1e293b" stroke-width="1.5"/>'
            '<path d="M 110 59 L 290 59" fill="none" stroke="#1e293b" stroke-width="1.5"/>',
        )
        v_dup = self._grade("d011_dup_ink_fail.svg", dup_svg)
        self.assertFalse(v_dup["ok"])
        self.assertIn("TEXT_ON_LINE", {e["code"] for e in v_dup["errors"]})

    def test_d011_live_dot_fig05_free_body_zero_false_positive_text_on_line(self) -> None:
        self._require_tool("dot")
        dot_src = BENCH_ROOT / "fixtures" / "gate2" / "dot" / "fig_05_free_body_diagram.dot"
        self.assertTrue(dot_src.is_file(), f"Missing fixture: {dot_src}")
        dot_svg = self.tmp / "fig_05_free_body_diagram.svg"
        proc = subprocess.run(
            ["dot", "-Tsvg", str(dot_src), "-o", str(dot_svg)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        verdict = grade_svg(dot_svg, pack="figure")
        tol_errs = [e for e in verdict["errors"] if e["code"] == "TEXT_ON_LINE"]
        self.assertEqual(tol_errs, [], f"False-positive TEXT_ON_LINE on fig_05: {tol_errs}")
        self.assertTrue(verdict["ok"], verdict["errors"])

    def test_d011_unconnected_terminal_arrowheads(self) -> None:
        # 1. Small filled triangle AND SVG <marker> arrowhead attached to shaft with tip at
        #    6.6 px and 11.5 px from both square and rounded cards -> PASS.
        for card_kind, rx_attr in (("square", ""), ("rounded", ' rx="10" ry="10"')):
            for gap in (6.6, 11.5):
                tip_x = 270.0 - gap
                shaft_end = tip_x - 10.0  # 16.6px or 21.5px (> 12px) from right card!
                tri_svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
                  <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
                  <rect x="20" y="40" width="90" height="50"{rx_attr} fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
                  <rect x="270" y="40" width="90" height="50"{rx_attr} fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
                  <path d="M 110 65 L {shaft_end:.2f} 65" fill="none" stroke="#0f172a" stroke-width="2"/>
                  <path d="M {shaft_end:.2f} 61 L {tip_x:.2f} 65 L {shaft_end:.2f} 69 Z" fill="#0f172a"/>
                </svg>"""
                with self.subTest(kind="triangle", card=card_kind, gap=gap):
                    v = self._grade(f"d011_tri_{card_kind}_{gap}.svg", tri_svg, pack="figure")
                    self.assertTrue(v["ok"], v["errors"])

                # SVG <marker> (userSpaceOnUse 10x8)
                marker_svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
                  <defs>
                    <marker id="arr" viewBox="0 0 10 8" refX="0" refY="4" markerWidth="10" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto">
                      <path d="M 0 0 L 10 4 L 0 8 Z" fill="#0f172a"/>
                    </marker>
                  </defs>
                  <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
                  <rect x="20" y="40" width="90" height="50"{rx_attr} fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
                  <rect x="270" y="40" width="90" height="50"{rx_attr} fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
                  <path d="M 110 65 L {shaft_end:.2f} 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr)"/>
                </svg>"""
                with self.subTest(kind="marker_usu", card=card_kind, gap=gap):
                    v = self._grade(f"d011_mk_usu_{card_kind}_{gap}.svg", marker_svg, pack="figure")
                    self.assertTrue(v["ok"], v["errors"])

                # SVG <marker> (default strokeWidth scaling: 8x8 * sw=2 -> 16x16 triangle)
                shaft_end_sw = tip_x - 16.0
                marker_sw_svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
                  <defs>
                    <marker id="arr2" viewBox="0 0 10 10" refX="0" refY="5" markerWidth="8" markerHeight="8" orient="auto">
                      <path d="M 0 0 L 10 5 L 0 10 Z" fill="#0f172a"/>
                    </marker>
                  </defs>
                  <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
                  <rect x="20" y="40" width="90" height="50"{rx_attr} fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
                  <rect x="270" y="40" width="90" height="50"{rx_attr} fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
                  <path d="M 110 65 L {shaft_end_sw:.2f} 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr2)"/>
                </svg>"""
                with self.subTest(kind="marker_sw", card=card_kind, gap=gap):
                    v = self._grade(f"d011_mk_sw_{card_kind}_{gap}.svg", marker_sw_svg, pack="figure")
                    self.assertTrue(v["ok"], v["errors"])

        # Diagonal arrowhead aiming at rounded corner of card (tip at 6.6 px from corner arc) -> PASS.
        # Rounded rect [270..360, 40..90] with rx=12 has top-left arc centered at (282, 52), radius 12;
        # along (-1/sqrt2, -1/sqrt2) arc boundary is at (273.51, 43.51); 6.6px back is (268.85, 38.85).
        diag_rounded_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="160">
          <rect x="0" y="0" width="380" height="160" fill="#ffffff"/>
          <rect x="140" y="10" width="90" height="40" rx="12" ry="12" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" rx="12" ry="12" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 230 30 L 261.0 34.0" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 261.0 30.0 L 269.5 38.5 L 258.5 38.0 Z" fill="#0f172a"/>
        </svg>"""
        v_diag = self._grade("d011_diag_rounded_ok.svg", diag_rounded_svg, pack="figure")
        self.assertTrue(v_diag["ok"], v_diag["errors"])

        # 2. Floating arrowhead with tip at 14.0 px from card -> FAIL UNCONNECTED (triangle & markers).
        float_tri_14 = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 246 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 246 61 L 256 65 L 246 69 Z" fill="#0f172a"/>
        </svg>"""
        v_ft14 = self._grade("d011_float_tri_14.svg", float_tri_14, pack="figure")
        self.assertFalse(v_ft14["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_ft14["errors"]})

        float_mk_sw_14 = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <defs>
            <marker id="arr2" viewBox="0 0 10 10" refX="0" refY="5" markerWidth="8" markerHeight="8" orient="auto">
              <path d="M 0 0 L 10 5 L 0 10 Z" fill="#0f172a"/>
            </marker>
          </defs>
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 240 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr2)"/>
        </svg>"""
        v_fmk14 = self._grade("d011_float_mk_sw_14.svg", float_mk_sw_14, pack="figure")
        self.assertFalse(v_fmk14["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_fmk14["errors"]})

        # 3. Backward-pointing triangle touching floating shaft (shaft at x=255, 15px from card) -> FAIL UNCONNECTED.
        backward_tri = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 255 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 255 61 L 245 65 L 255 69 Z" fill="#0f172a"/>
        </svg>"""
        v_back = self._grade("d011_backward_tri.svg", backward_tri, pack="figure")
        self.assertFalse(v_back["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_back["errors"]})

        # Backward-pointing triangle whose base sits slightly past shaft end (within 12px of card) -> FAIL UNCONNECTED.
        backward_close = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 257 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 259 61 L 247 65 L 259 69 Z" fill="#0f172a"/>
        </svg>"""
        v_back2 = self._grade("d011_backward_close.svg", backward_close, pack="figure")
        self.assertFalse(v_back2["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_back2["errors"]})

        # 4. Detached forward triangle (5 px gap from shaft, tip 5 px from card) -> FAIL UNCONNECTED.
        detached_tri = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 250 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 255 61 L 265 65 L 255 69 Z" fill="#0f172a"/>
        </svg>"""
        v_det = self._grade("d011_detached_tri.svg", detached_tri, pack="figure")
        self.assertFalse(v_det["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_det["errors"]})

        # 5. Plain shaft ending 13.0 px from card -> FAIL UNCONNECTED.
        plain_13 = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 257 65" fill="none" stroke="#0f172a" stroke-width="2"/>
        </svg>"""
        v_p13 = self._grade("d011_plain_13.svg", plain_13, pack="figure")
        self.assertFalse(v_p13["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p13["errors"]})

        # 6. Integrity P1-2: backward filled triangle (base near target, apex at shaft) -> FAIL UNCONNECTED.
        p12_backward_tri = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 254 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 264 61 L 254 65 L 264 69 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_back = self._grade("d011_p12_backward_tri.svg", p12_backward_tri, pack="figure")
        self.assertFalse(v_p12_back["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_back["errors"]})

        # 7. Integrity P1-2: backward SVG marker-end -> FAIL UNCONNECTED.
        p12_backward_marker = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <defs>
            <marker id="arr_back" viewBox="0 0 10 8" refX="0" refY="4" markerWidth="10" markerHeight="8" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M 10 0 L 0 4 L 10 8 Z" fill="#0f172a"/>
            </marker>
          </defs>
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 254 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr_back)"/>
        </svg>"""
        v_p12_bmk = self._grade("d011_p12_backward_marker.svg", p12_backward_marker, pack="figure")
        self.assertFalse(v_p12_bmk["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_bmk["errors"]})

        # 8. Integrity P1-2: detached larger forward triangle (16x16, 5px shaft gap) -> FAIL UNCONNECTED;
        #    attached version (shaft ending at 249, 65) -> PASS.
        p12_detached_large = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 244 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 57 L 265 65 L 249 73 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_det = self._grade("d011_p12_detached_large.svg", p12_detached_large, pack="figure")
        self.assertFalse(v_p12_det["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_det["errors"]})

        p12_attached_large = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 57 L 265 65 L 249 73 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_att = self._grade("d011_p12_attached_large.svg", p12_attached_large, pack="figure")
        self.assertTrue(v_p12_att["ok"], v_p12_att["errors"])

        # 9. Integrity P1-2: small adjacent rectangles below the peer_box floor (max>=16, min>=10, area>=120)
        #    beside shaft endpoint enter candidate_markers and must be rejected as non-arrowheads -> FAIL UNCONNECTED.
        for rw, rh in ((15, 10), (16, 9)):
            rx = 270 - rw
            ry = 65 - rh / 2
            p12_adj_rect = f"""<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
              <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
              <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <path d="M 110 65 L {rx} 65" fill="none" stroke="#0f172a" stroke-width="2"/>
              <rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" fill="#0f172a"/>
            </svg>"""
            with self.subTest(kind="adj_rect", w=rw, h=rh):
                v_p12_rect = self._grade(f"d011_p12_adj_rect_{rw}x{rh}.svg", p12_adj_rect, pack="figure")
                self.assertFalse(v_p12_rect["ok"])
                self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_rect["errors"]})

        # 10. Integrity P1-2 (Re-Audit 2): angled backward triangle (filled path + marker-end) -> FAIL UNCONNECTED.
        p12_angled_back_tri = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 65 L 266 69 L 256 81 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_ang_tri = self._grade("d011_p12_angled_back_tri.svg", p12_angled_back_tri, pack="figure")
        self.assertFalse(v_p12_ang_tri["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_ang_tri["errors"]})

        p12_angled_back_marker = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <defs>
            <marker id="arr_ang_back" viewBox="0 0 17 16" refX="0" refY="0" markerWidth="17" markerHeight="16" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M 0 0 L 17 4 L 7 16 Z" fill="#0f172a"/>
            </marker>
          </defs>
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr_ang_back)"/>
        </svg>"""
        v_p12_ang_mk = self._grade("d011_p12_angled_back_marker.svg", p12_angled_back_marker, pack="figure")
        self.assertFalse(v_p12_ang_mk["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_ang_mk["errors"]})

        # 11. Integrity P1-2 (Re-Audit 3): tilted equilateral backward triangle (16px, apex at (249,65), 20 deg) -> FAIL UNCONNECTED.
        import math as _math
        eq_s = 16.0
        eq_h = eq_s * _math.sqrt(3.0) / 2.0
        ang_rad = _math.radians(20.0)
        ux_b, uy_b = _math.cos(ang_rad), _math.sin(ang_rad)
        nx_b, ny_b = -uy_b, ux_b
        eq_apex = (249.0, 65.0)
        eq_b1 = (eq_apex[0] + eq_h * ux_b - (eq_s / 2.0) * nx_b, eq_apex[1] + eq_h * uy_b - (eq_s / 2.0) * ny_b)
        eq_b2 = (eq_apex[0] + eq_h * ux_b + (eq_s / 2.0) * nx_b, eq_apex[1] + eq_h * uy_b + (eq_s / 2.0) * ny_b)
        p12_eq_back = f"""<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M {eq_apex[0]:.2f} {eq_apex[1]:.2f} L {eq_b1[0]:.2f} {eq_b1[1]:.2f} L {eq_b2[0]:.2f} {eq_b2[1]:.2f} Z" fill="#0f172a"/>
        </svg>"""
        v_p12_eq = self._grade("d011_p12_equilateral_back_20deg.svg", p12_eq_back, pack="figure")
        self.assertFalse(v_p12_eq["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_eq["errors"]})

        # 12. Integrity P1-2 (Re-Audit 3): backward & angled-backward 4-vertex concave darts -> FAIL UNCONNECTED;
        #     forward 4-vertex concave dart attached at reflex notch -> PASS.
        p12_dart_back = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 65 L 264 60 L 260 65 L 264 70 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_db = self._grade("d011_p12_dart_back.svg", p12_dart_back, pack="figure")
        self.assertFalse(v_p12_db["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_db["errors"]})

        p12_dart_ang_back = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 65 L 266 68 L 259 72 L 256 80 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_dab = self._grade("d011_p12_dart_ang_back.svg", p12_dart_ang_back, pack="figure")
        self.assertFalse(v_p12_dab["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_dab["errors"]})

        p12_dart_fwd = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 253 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 60 L 264 65 L 249 70 L 253 65 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_df = self._grade("d011_p12_dart_fwd.svg", p12_dart_fwd, pack="figure")
        self.assertTrue(v_p12_df["ok"], v_p12_df["errors"])

        # 13. Integrity P1-2 (Re-Audit 4): shallow-notch backward darts (46.875% bbox area), collinear-subdivided
        #     backward triangle -> FAIL UNCONNECTED; mirrored shallow-notch forward dart & 16x10 peer rect -> PASS.
        p12_shallow_dart_back = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 65 L 265 57 L 264 65 L 265 73 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_sdb = self._grade("d011_p12_shallow_dart_back.svg", p12_shallow_dart_back, pack="figure")
        self.assertFalse(v_p12_sdb["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_sdb["errors"]})

        p12_shallow_dart_marker = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <defs>
            <marker id="arr_shallow_back" viewBox="0 0 16 16" markerWidth="16" markerHeight="16" refX="0" refY="8" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M 0 8 L 16 0 L 15 8 L 16 16 Z" fill="#0f172a"/>
            </marker>
          </defs>
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr_shallow_back)"/>
        </svg>"""
        v_p12_sdm = self._grade("d011_p12_shallow_dart_marker.svg", p12_shallow_dart_marker, pack="figure")
        self.assertFalse(v_p12_sdm["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_sdm["errors"]})

        p12_shallow_dart_fwd = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 250 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 265 65 L 249 57 L 250 65 L 249 73 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_sdf = self._grade("d011_p12_shallow_dart_fwd.svg", p12_shallow_dart_fwd, pack="figure")
        self.assertTrue(v_p12_sdf["ok"], v_p12_sdf["errors"])

        p12_collinear_tri_back = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 65 L 265 57 L 265 65 L 265 73 Z" fill="#0f172a"/>
        </svg>"""
        v_p12_ctb = self._grade("d011_p12_collinear_tri_back.svg", p12_collinear_tri_back, pack="figure")
        self.assertFalse(v_p12_ctb["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_ctb["errors"]})

        p12_peer_16x10 = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 254 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <rect x="254" y="60" width="16" height="10" fill="#0f172a"/>
        </svg>"""
        v_p12_peer = self._grade("d011_p12_peer_16x10.svg", p12_peer_16x10, pack="figure")
        self.assertTrue(v_p12_peer["ok"], v_p12_peer["errors"])

        # 14. Integrity P1-2 (Re-Audit 5): two exact subdivisions (both windings, explicit & marker-end),
        #     exact-subdivided backward triangle, and near-collinear perturbed backward dart -> FAIL UNCONNECTED;
        #     mirrored two-subdivision forward dart (both windings) -> PASS.
        for label, d_path in (
            ("subdiv_dart_back_fwd", "M 249 65 L 264.9 57.05 L 265 57 L 264.5 61 L 264 65 L 265 73 Z"),
            ("subdiv_dart_back_rev", "M 249 65 L 265 73 L 264 65 L 264.5 61 L 265 57 L 264.9 57.05 Z"),
            ("subdiv_tri_back_fwd", "M 249 65 L 264.9 57.05 L 265 57 L 265 65 L 265 73 Z"),
            ("subdiv_tri_back_rev", "M 249 65 L 265 73 L 265 65 L 265 57 L 264.9 57.05 Z"),
            ("perturbed_dart_back", "M 249 65 L 257 61.001 L 265 57 L 264 65 L 265 73 Z"),
        ):
            svg_bad = f"""<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
              <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
              <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
              <path d="{d_path}" fill="#0f172a"/>
            </svg>"""
            with self.subTest(kind=label):
                v_bad = self._grade(f"d011_p12_{label}.svg", svg_bad, pack="figure")
                self.assertFalse(v_bad["ok"])
                self.assertIn("UNCONNECTED", {e["code"] for e in v_bad["errors"]})

        p12_subdiv_dart_marker = """<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
          <defs>
            <marker id="arr_subdiv_back" viewBox="0 0 16 16" markerWidth="16" markerHeight="16" refX="0" refY="8" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M 0 8 L 15.9 0.05 L 16 0 L 15.5 4 L 15 8 L 16 16 Z" fill="#0f172a"/>
            </marker>
          </defs>
          <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr_subdiv_back)"/>
        </svg>"""
        v_p12_sd_mk = self._grade("d011_p12_subdiv_dart_marker.svg", p12_subdiv_dart_marker, pack="figure")
        self.assertFalse(v_p12_sd_mk["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_p12_sd_mk["errors"]})

        for label, d_path in (
            ("subdiv_dart_fwd_cw", "M 265 65 L 249.1 57.05 L 249 57 L 249.5 61 L 250 65 L 249 73 Z"),
            ("subdiv_dart_fwd_ccw", "M 265 65 L 249 73 L 250 65 L 249.5 61 L 249 57 L 249.1 57.05 Z"),
        ):
            svg_ok = f"""<svg xmlns="http://www.w3.org/2000/svg" width="380" height="140">
              <rect x="0" y="0" width="380" height="140" fill="#ffffff"/>
              <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <path d="M 110 65 L 250 65" fill="none" stroke="#0f172a" stroke-width="2"/>
              <path d="{d_path}" fill="#0f172a"/>
            </svg>"""
            with self.subTest(kind=label):
                v_ok = self._grade(f"d011_p12_{label}.svg", svg_ok, pack="figure")
                self.assertTrue(v_ok["ok"], v_ok["errors"])

        # 15. Integrity P1-2 (Re-Audit 6): compound redundant interior contour on backward dart
        #     (explicit & marker-end) -> FAIL UNCONNECTED; mirrored compound forward dart -> PASS;
        #     connected diamond, elongated rhombus, 30-deg rotated 16x10 rect, unrotated 16x10 rect -> PASS.
        p12_compound_back = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 249 65 L 265 57 L 264 65 L 265 73 Z M 255 64 L 257 64 L 257 66 L 255 66 Z" fill="#0f172a"/>
        </svg>"""
        v_cb = self._grade("d011_p12_compound_back.svg", p12_compound_back, pack="figure")
        self.assertFalse(v_cb["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_cb["errors"]})

        p12_compound_back_mk = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <defs>
            <marker id="arr_cmp_back" viewBox="0 0 16 16" markerWidth="16" markerHeight="16" refX="0" refY="8" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M 0 8 L 16 0 L 15 8 L 16 16 Z M 6 7 L 8 7 L 8 9 L 6 9 Z" fill="#0f172a"/>
            </marker>
          </defs>
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr_cmp_back)"/>
        </svg>"""
        v_cbm = self._grade("d011_p12_compound_back_mk.svg", p12_compound_back_mk, pack="figure")
        self.assertFalse(v_cbm["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_cbm["errors"]})

        p12_compound_fwd = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 250 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 265 65 L 249 57 L 250 65 L 249 73 Z M 257 64 L 257 66 L 259 66 L 259 64 Z" fill="#0f172a"/>
        </svg>"""
        v_cf = self._grade("d011_p12_compound_fwd.svg", p12_compound_fwd, pack="figure")
        self.assertTrue(v_cf["ok"], v_cf["errors"])

        # 16. Integrity P1-2 (Re-Audit 7): same-winding curved (Q/A) redundant interior contours on
        #     forward dart (explicit & marker-end) -> PASS; rotated quadratic backward dart (explicit &
        #     marker-end, 70.31% OBB fill, concave hull ratio 0.9574 < 0.995) -> FAIL UNCONNECTED.
        for label, inner_d in (
            ("fwd_quad_inner", "M 257 64 L 257 66 L 259 66 Q 259.5 65 259 64 Z"),
            ("fwd_arc_inner", "M 257 64 L 257 66 L 259 66 A 1 1 0 0 0 259 64 Z"),
        ):
            svg_ci = f"""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
              <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
              <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <path d="M 110 65 L 250 65" fill="none" stroke="#0f172a" stroke-width="2"/>
              <path d="M 265 65 L 249 57 L 250 65 L 249 73 Z {inner_d}" fill="#0f172a"/>
            </svg>"""
            with self.subTest(kind=label):
                v_ci = self._grade(f"d011_p12_{label}.svg", svg_ci, pack="figure")
                self.assertTrue(v_ci["ok"], v_ci["errors"])

        p12_fwd_quad_inner_mk = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <defs>
            <marker id="arr_fwd_qi" viewBox="0 0 16 16" markerWidth="16" markerHeight="16" refX="1" refY="8" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M 16 8 L 0 0 L 1 8 L 0 16 Z M 8 7 L 8 9 L 10 9 Q 10.5 8 10 7 Z" fill="#0f172a"/>
            </marker>
          </defs>
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 250 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr_fwd_qi)"/>
        </svg>"""
        v_fqim = self._grade("d011_p12_fwd_quad_inner_mk.svg", p12_fwd_quad_inner_mk, pack="figure")
        self.assertTrue(v_fqim["ok"], v_fqim["errors"])

        p12_rot_quad_back = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2"/>
          <path d="M 0 0 Q 4 -8 16 -8 L 15 0 L 16 8 Q 4 8 0 0 Z" transform="translate(249 65) rotate(30)" fill="#0f172a"/>
        </svg>"""
        v_rqb = self._grade("d011_p12_rot_quad_back.svg", p12_rot_quad_back, pack="figure")
        self.assertFalse(v_rqb["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_rqb["errors"]})

        p12_rot_quad_back_mk = """<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
          <defs>
            <marker id="arr_rot_qb" viewBox="0 0 26 26" markerWidth="26" markerHeight="26" refX="4" refY="12" markerUnits="userSpaceOnUse" orient="auto">
              <path d="M 0 0 Q 4 -8 16 -8 L 15 0 L 16 8 Q 4 8 0 0 Z" transform="translate(4 12) rotate(30)" fill="#0f172a"/>
            </marker>
          </defs>
          <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
          <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <rect x="270" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
          <path d="M 110 65 L 249 65" fill="none" stroke="#0f172a" stroke-width="2" marker-end="url(#arr_rot_qb)"/>
        </svg>"""
        v_rqbm = self._grade("d011_p12_rot_quad_back_mk.svg", p12_rot_quad_back_mk, pack="figure")
        self.assertFalse(v_rqbm["ok"])
        self.assertIn("UNCONNECTED", {e["code"] for e in v_rqbm["errors"]})

        for label, body in (
            (
                "diamond",
                '<path d="M 247 65 L 257 55 L 267 65 L 257 75 Z" fill="#0f172a"/>'
                '<path d="M 110 65 L 247 65" fill="none" stroke="#0f172a" stroke-width="2"/>'
                '<path d="M 267 65 L 300 65" fill="none" stroke="#0f172a" stroke-width="2"/>',
            ),
            (
                "rhombus",
                '<path d="M 247 65 L 257 59 L 267 65 L 257 71 Z" fill="#0f172a"/>'
                '<path d="M 110 65 L 247 65" fill="none" stroke="#0f172a" stroke-width="2"/>'
                '<path d="M 267 65 L 300 65" fill="none" stroke="#0f172a" stroke-width="2"/>',
            ),
            (
                "rect_rot30",
                '<rect x="257" y="60" width="16" height="10" transform="rotate(30 265 65)" fill="#0f172a"/>'
                '<path d="M 110 65 L 255.7624 65" fill="none" stroke="#0f172a" stroke-width="2"/>'
                '<path d="M 274.2376 65 L 300 65" fill="none" stroke="#0f172a" stroke-width="2"/>',
            ),
            (
                "rect_unrot",
                '<rect x="257" y="60" width="16" height="10" fill="#0f172a"/>'
                '<path d="M 110 65 L 257 65" fill="none" stroke="#0f172a" stroke-width="2"/>'
                '<path d="M 273 65 L 300 65" fill="none" stroke="#0f172a" stroke-width="2"/>',
            ),
        ):
            svg_node = f"""<svg xmlns="http://www.w3.org/2000/svg" width="400" height="140">
              <rect x="0" y="0" width="400" height="140" fill="#ffffff"/>
              <rect x="20" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              <rect x="300" y="40" width="90" height="50" fill="#f1f5f9" stroke="#334155" stroke-width="1.5"/>
              {body}
            </svg>"""
            with self.subTest(kind=label):
                v_node = self._grade(f"d011_p12_node_{label}.svg", svg_node, pack="figure")
                self.assertTrue(v_node["ok"], v_node["errors"])

    def test_generic_font_fallbacks_pass_under_skip_system_fonts(self) -> None:
        # Simulates bare Linux runners lacking system Times/Arial/Courier fonts.
        family_cases = [
            ("default", "", 12, "#0f172a", "DefaultText"),
            ("sans_serif", ' font-family="sans-serif"', 12, "#0f172a", "SansText"),
            ("serif", ' font-family="serif"', 12, "#0f172a", "SerifText"),
            ("monospace", ' font-family="monospace"', 10, "#475569", "MonoText"),
            ("arial", ' font-family="Arial"', 12, "#0f172a", "ArialText"),
            ("times_serif", ' font-family="Times,serif"', 12, "#0f172a", "TimesText"),
        ]
        for label, attr, fs, fg, term in family_cases:
            svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="240" height="80">
              <rect x="0" y="0" width="240" height="80" fill="#ffffff"/>
              <text x="20" y="45"{attr} font-size="{fs}" fill="{fg}">{term}</text>
            </svg>"""
            with self.subTest(family=label):
                path = _write_svg(self.tmp, f"skip_sys_{label}.svg", svg)
                v = grade_svg(path, required_terms=[term], skip_system_fonts=True)
                self.assertTrue(v["ok"], f"{label}: {v['errors']}")

        # Plan room with unspecified font-family must keep its interior anchor and pass.
        plan_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="320" height="220">
          <rect x="0" y="0" width="320" height="220" fill="#ffffff"/>
          <rect x="40" y="40" width="240" height="140" fill="none" stroke="#000000" stroke-width="2"/>
          <line x1="280" y1="85" x2="280" y2="135" stroke="#ffffff" stroke-width="6"/>
          <text x="160" y="115" text-anchor="middle" font-size="14" fill="#0f172a">Office</text>
        </svg>"""
        plan_path = _write_svg(self.tmp, "skip_sys_plan.svg", plan_svg)
        v_plan = grade_svg(
            plan_path,
            pack="plan",
            check_plan_egress=True,
            required_terms=["Office"],
            min_door_px=36.0,
            skip_system_fonts=True,
        )
        self.assertTrue(v_plan["ok"], v_plan["errors"])
        self.assertEqual(v_plan["metrics"]["room_count"], 1)

        # Subset fonts_dir containing only IBMPlexSans-Regular.otf maps monospace -> IBM Plex Sans.
        sans_only = self.tmp / "skip_sys_sans_only"
        sans_only.mkdir()
        shutil.copy2(
            DEFAULT_BUNDLED_FONTS_DIR / "IBMPlexSans-Regular.otf",
            sans_only / "IBMPlexSans-Regular.otf",
        )
        mono_svg = """<svg xmlns="http://www.w3.org/2000/svg" width="240" height="80">
          <rect x="0" y="0" width="240" height="80" fill="#ffffff"/>
          <text x="20" y="45" font-family="monospace" font-size="11" fill="#0f172a">MonoFallback</text>
        </svg>"""
        mono_path = _write_svg(self.tmp, "skip_sys_mono_fallback.svg", mono_svg)
        v_fb = grade_svg(
            mono_path,
            required_terms=["MonoFallback"],
            fonts_dir=sans_only,
            skip_system_fonts=True,
        )
        self.assertTrue(v_fb["ok"], v_fb["errors"])


if __name__ == "__main__":
    unittest.main()
