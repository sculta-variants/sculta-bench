"""Independent SVG geometry cases for Phase 3 T6 (families F, S, D, T of the specimens-v2 synthesis).

Every SVG below is authored inline from raw geometry. None is produced by, copied from, or keyed to a
candidate tool: no producer imports, CLI calls, sidecars, IDs, captions or palette constants. Each test
also re-grades the document with every ``data-*`` attribute stripped and requires an identical verdict,
and several fixtures carry deliberately MISLEADING ``data-*`` roles to prove they are ignored.

* F - ``test_relative_text_runs*``: ordered text-cursor resolution for relative ``dx``/``dy`` runs.
* S - ``test_sliding_pair_egress*``: complementary bypass sliding-leaf pairs in plan egress BFS.
* D - ``test_dimension_vs_anchor_and_divider*``: geometric dimension evidence for anchors & dividers.
* T - ``test_target_roles_and_duplicates*``: target-only heading / connector-caption role filtering.

Phase 3 refine closures (audit ``phase3-audit-cde``): P1-2 intervening walls vs. dimension labels
(``*_intervening_wall_*``), P1-3 non-door details beside a clear opening (``*_non_door_details_*``),
P1-4 same-style controls on a connector (``*_same_style_control_*`` / ``*_flush_padded_*``) and P1-5
anchored / displaced / blank chunk cursors (``AnchoredCursorTests``).

Refine cycle 2 (audit ``phase3-audit-cde-reaudit-1``): P1-2 walls sharing one ``<path>`` with the shaft
(``*_combined_path_*``), P1-3 eraser-independent hardware weight (``*_eraser_width_*``) and P1-5 cursor
measurement past the contextual probe cap (``CursorProbeBudgetTests``).
"""

from __future__ import annotations

import math
import re
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

import oracles.svg_oracle as svg_oracle_mod
from oracles.svg_oracle import (
    CURSOR_PROBE_MAX,
    TextMeasurementError,
    _resolve_text_chunk_origins,
    _text_chunk_layout,
    grade_svg,
)

SVG_NS = "http://www.w3.org/2000/svg"
_DATA_ATTR_RE = re.compile(r"""\s+data-[A-Za-z0-9_.:-]+\s*=\s*("[^"]*"|'[^']*')""")
FONT = 'font-family="IBM Plex Sans"'


def _svg(w: float, h: float, body: str, bg: str = "#ffffff") -> str:
    return (
        f'<svg xmlns="{SVG_NS}" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
        f'<rect x="0" y="0" width="{w}" height="{h}" fill="{bg}"/>{body}</svg>'
    )


def _codes(v: dict) -> list[str]:
    return sorted(e["code"] for e in v["errors"])


def _errs(v: dict, code: str) -> list[dict]:
    return [e for e in v["errors"] if e["code"] == code]


def _signature(v: dict) -> tuple:
    """Verdict signature used for raw vs. `data-*`-stripped parity (everything but the file path)."""
    errs = tuple(
        sorted(
            (e["code"], e.get("element_id"), e.get("text"), tuple(e.get("bbox") or ()), e.get("measured"))
            for e in v["errors"]
        )
    )
    return (v["ok"], errs, v.get("metrics", {}).get("room_count"))


class _GeometryCase(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="test_svg_geometry_")
        self.tmp = Path(self._td.name)
        self._n = 0

    def tearDown(self) -> None:
        self._td.cleanup()

    def grade(self, content: str, **kwargs) -> dict:
        """Grades the SVG and its `data-*`-stripped twin, asserting identical verdicts."""
        self._n += 1
        raw = self.tmp / f"case_{self._n}.svg"
        raw.write_text(content, encoding="utf-8")
        stripped_text = _DATA_ATTR_RE.sub("", content)
        self.assertNotIn("data-", stripped_text)
        stripped = self.tmp / f"case_{self._n}_stripped.svg"
        stripped.write_text(stripped_text, encoding="utf-8")
        v_raw = grade_svg(raw, **kwargs)
        v_str = grade_svg(stripped, **kwargs)
        self.assertEqual(_signature(v_raw), _signature(v_str), "verdict changed after stripping data-*")
        return v_raw


# ======================================================================================
# F - relative <tspan dx/dy> text-cursor resolution
# ======================================================================================


def _chunked_text(attrs: str, chunks: list[tuple[str, str]]) -> ET.Element:
    """Builds a usvg-normalised `<text>` (chunk tspans holding one styled run each)."""
    xml = f'<text xmlns="{SVG_NS}" xml:space="preserve" {attrs}>' + "".join(
        f"<tspan {ca}><tspan>{txt}</tspan></tspan>" for ca, txt in chunks
    ) + "</text>"
    return ET.fromstring(xml)


class RelativeTextRunTests(_GeometryCase):
    def test_relative_text_runs_cursor_resolution_per_axis(self) -> None:
        # Parent baseline carried; relative dy consumed exactly once per character; per-axis resets.
        el = _chunked_text(
            'dy="0 0 0 15 0 0 0 -30 0 0 0 0"',
            [('x="100" y="50"', "One"), ('x="100"', "Two "), ('x="20"', "neg"), ('y="200"', "rst")],
        )
        layout = _text_chunk_layout(el)
        self.assertEqual([c["char_start"] for c in layout], [0, 3, 7, 10])
        origins = _resolve_text_chunk_origins(el, layout, {2: 18.0})
        self.assertEqual(origins[0], (100.0, 50.0))
        # Second line: absolute x, Y carried from the parent baseline (its own dy=15 stays on the chunk).
        self.assertEqual(origins[1], (100.0, 50.0))
        # Third chunk: Y = 50 + 15 consumed by chunk 1; negative dy belongs to chunk 2 itself.
        self.assertEqual(origins[2], (20.0, 65.0))
        # Y-only reset: absolute Y, X continues after the measured advance of chunk 2.
        self.assertEqual(origins[3], (38.0, 200.0))

    def test_relative_text_runs_blank_chunks_and_per_character_lists(self) -> None:
        # A whitespace-only chunk still consumes its characters' offsets (blank-line advance).
        el = _chunked_text(
            'dy="0 0 12 12 12 0 0"',
            [('x="10" y="20"', "ab"), ('x="10"', " "), ('x="10"', " "), ('x="10"', "cde")],
        )
        layout = _text_chunk_layout(el)
        self.assertEqual([c["n_chars"] for c in layout], [2, 1, 1, 3])
        origins = _resolve_text_chunk_origins(el, layout, {})
        self.assertEqual(origins[3], (10.0, 44.0))

        # Anchored continuation: a middle-anchored chunk's end is origin + advance / 2.
        el2 = _chunked_text(
            "",
            [('x="100" y="10" text-anchor="middle"', "abcd"), ('y="30"', "e")],
        )
        o2 = _resolve_text_chunk_origins(el2, _text_chunk_layout(el2), {0: 40.0})
        self.assertEqual(o2[1], (120.0, 30.0))

    def _callout(self, second: str, third: str, fill2: str = "#1f2937", card: str = "#f8fafc") -> str:
        return _svg(
            420,
            220,
            f'<g data-sculta-id="callout" data-role="note" transform="translate(30 20)">'
            f'<rect x="10" y="40" width="240" height="96" rx="6" fill="{card}" stroke="#334155"/>'
            f'<text x="130" y="72" text-anchor="middle" {FONT} font-size="13" fill="#1f2937">'
            f'<tspan x="130" dy="0">out-of-order issue,</tspan>'
            f'<tspan x="130" {second} fill="{fill2}">in-order retire</tspan>'
            f'<tspan x="130" {third}>commit queue</tspan></text></g>',
            bg="#ffffff",
        )

    def test_relative_text_runs_figure_callout_matches_absolute_baselines(self) -> None:
        v_rel = self.grade(self._callout('dy="17"', 'dy="17"'), pack="figure")
        self.assertTrue(v_rel["ok"], v_rel["errors"])
        v_abs = self.grade(self._callout('y="89"', 'y="106"'), pack="figure")
        self.assertTrue(v_abs["ok"], v_abs["errors"])

        # Low contrast at the corrected position still fails, at the SAME box in both encodings.
        low_rel = self.grade(self._callout('dy="17"', 'dy="17"', fill2="#f1f5f9"), pack="figure")
        low_abs = self.grade(self._callout('y="89"', 'y="106"', fill2="#f1f5f9"), pack="figure")
        c_rel, c_abs = _errs(low_rel, "CONTRAST"), _errs(low_abs, "CONTRAST")
        self.assertEqual(len(c_rel), 1, low_rel["errors"])
        self.assertEqual(c_rel[0]["bbox"], c_abs[0]["bbox"])
        y0, y1 = c_rel[0]["bbox"][1], c_rel[0]["bbox"][3]
        self.assertTrue(95.0 <= y0 and y1 <= 115.0, c_rel[0]["bbox"])  # translated line 2, not y~0

        # Genuine overlap (negative dy pulls line 3 back onto line 2) still fails.
        v_ov = self.grade(self._callout('dy="17"', 'dy="-2"'), pack="figure")
        self.assertIn("TEXT_OVERLAP", _codes(v_ov))

    def _plan_label(self, extra: str = "", fill: str = "#f1f5f9") -> str:
        # Dark floor, light wrapped fixture label with relative lines, inside a room.
        return _svg(
            360,
            300,
            '<rect data-role="room" x="20" y="20" width="320" height="260" fill="#0f325b" '
            'stroke="#7dd3fc" stroke-width="1.5"/>'
            f'<text x="60" y="44" {FONT} font-size="11" fill="#f1f5f9">Workshop</text>'
            f'<text x="180" y="150" text-anchor="middle" {FONT} font-size="12" font-weight="600" fill="{fill}">'
            '<tspan x="180" dy="0">Coffe</tspan><tspan x="180" dy="15.6">e</tspan>'
            '<tspan x="180" dy="15.6">Table</tspan></text>'
            '<line x1="190" y1="20" x2="190" y2="0" stroke="#0d2d53" stroke-width="3.5"/>' + extra,
            bg="#0d2d53",
        )

    def test_relative_text_runs_plan_wrapped_label(self) -> None:
        v = self.grade(self._plan_label(), pack="plan")
        self.assertNotIn("CONTRAST", _codes(v), v["errors"])
        self.assertNotIn("TEXT_OVERLAP", _codes(v), v["errors"])

        # Text-on-line at the corrected third baseline (y ~ 181) fails; the old teleport y is irrelevant.
        hit = self.grade(
            self._plan_label('<line x1="150" y1="177" x2="210" y2="177" stroke="#e2e8f0" stroke-width="1.5"/>'),
            pack="plan",
        )
        tol = [e for e in _errs(hit, "TEXT_ON_LINE") if e.get("text") == "Table"]
        self.assertEqual(len(tol), 1, hit["errors"])
        miss = self.grade(
            self._plan_label('<line x1="150" y1="9" x2="210" y2="9" stroke="#e2e8f0" stroke-width="1.5"/>'),
            pack="plan",
        )
        self.assertEqual(_errs(miss, "TEXT_ON_LINE"), [], miss["errors"])

    def _wire_field(self, dy2: str, fill: str = "#cbd5e1", extra: str = "") -> str:
        return _svg(
            320,
            160,
            '<rect x="16" y="16" width="288" height="128" rx="10" fill="#172234" stroke="#64748b"/>'
            '<g data-role="label"><rect x="24" y="24" width="228" height="64" rx="6" fill="#0b1220" stroke="#475569"/>'
            f'<text x="138" y="45.74" text-anchor="middle" {FONT} font-size="10.2" fill="{fill}">'
            f'<tspan x="138" dy="0">Paste a rollback reference or</tspan>'
            f'<tspan x="138" {dy2}>incident change ticket</tspan></text></g>' + extra,
            bg="#0f172a",
        )

    def test_relative_text_runs_wire_placeholder_scoped_and_unscoped(self) -> None:
        for kwargs in ({}, {"min_target_px": 44.0}):
            v = self.grade(self._wire_field('dy="13.26"'), pack="wire", **kwargs)
            self.assertNotIn("CONTRAST", _codes(v), v["errors"])
        low = self.grade(self._wire_field('dy="13.26"', fill="#1a2433"), pack="wire")
        cons = _errs(low, "CONTRAST")
        self.assertTrue(cons, low["errors"])
        self.assertTrue(all(c["bbox"][1] >= 24.0 for c in cons), cons)

    def test_relative_text_runs_mixed_styles_transform_and_clip(self) -> None:
        # Second line has two styled runs (bold + regular) under a scaled, translated, clipped group.
        def doc(dy: str, fill: str) -> str:
            return _svg(
                400,
                240,
                '<defs><clipPath id="c"><rect x="0" y="0" width="150" height="90"/></clipPath></defs>'
                '<g transform="translate(40 30) scale(1.5)" clip-path="url(#c)">'
                '<rect x="0" y="0" width="150" height="90" fill="#ffffff" stroke="#0f172a"/>'
                f'<text x="10" y="30" {FONT} font-size="11" fill="#111827">'
                f'<tspan x="10" dy="0">Status:</tspan>'
                f'<tspan x="10" {dy}><tspan font-weight="700" fill="{fill}">late</tspan> by two days</tspan>'
                "</text></g>",
            )

        v = self.grade(doc('dy="20"', "#111827"), pack="figure")
        self.assertTrue(v["ok"], v["errors"])
        low = self.grade(doc('dy="20"', "#f3f4f6"), pack="figure")
        cons = _errs(low, "CONTRAST")
        self.assertEqual([c["text"] for c in cons], ["late"], low["errors"])
        # Line 2 baseline is 30 + 20 = 50 local -> 30 + 1.5 * 50 = 105 in the viewport.
        self.assertTrue(80.0 <= cons[0]["bbox"][1] <= 105.0 <= cons[0]["bbox"][3] + 4.0, cons[0]["bbox"])

    def test_relative_text_runs_y_only_chunk_continues_x(self) -> None:
        # A Y-only chunk continues horizontally after the preceding chunk's advance (not from x=0).
        def doc(line: str) -> str:
            return _svg(
                400,
                120,
                f'<text x="40" y="40" {FONT} font-size="14" fill="#111827">'
                f'<tspan x="40" y="40">Alpha</tspan><tspan y="80">Omega</tspan></text>{line}',
            )

        clean = self.grade(doc(""), pack="figure")
        self.assertTrue(clean["ok"], clean["errors"])
        # A vertical line through x=110 crosses "Omega" (which starts after "Alpha"'s ~40px advance).
        hit = self.grade(doc('<line x1="110" y1="60" x2="110" y2="100" stroke="#111827"/>'), pack="figure")
        self.assertEqual([e.get("text") for e in _errs(hit, "TEXT_ON_LINE")], ["Omega"], hit["errors"])
        # The same line at x=45 (where a teleported chunk would sit) touches nothing.
        miss = self.grade(doc('<line x1="45" y1="60" x2="45" y2="100" stroke="#111827"/>'), pack="figure")
        self.assertEqual(_errs(miss, "TEXT_ON_LINE"), [], miss["errors"])


# Cursor X after the first chunk(s), as laid out by intact resvg with the bundled IBM Plex Sans 20px.
# Each relative case has an absolute twin that sets the continuation's ``x`` to this value.
_CURSOR_CASES: dict[str, tuple[str, float]] = {
    # Leading dx is a displacement: an end anchor shifts only the glyph advance (cursor 120 + 20).
    "end_dx": ('<tspan x="120" y="40" text-anchor="end" dx="20">Alpha</tspan>', 140.0),
    # Middle anchor: 120 + 20 + advance / 2 (never (advance + dx) / 2).
    "middle_dx": ('<tspan x="120" y="40" text-anchor="middle" dx="20">Alpha</tspan>', 165.95),
    # Negative per-character dx: no glyph bbox edge coincides with the final cursor.
    "negative_char_dx": ('<tspan x="120" y="40" dx="0 0 0 0 -60">Alpha</tspan>', 130.68),
    # Preserved whitespace-only chunk advances the cursor by its five spaces.
    "blank_five_spaces": (
        '<tspan x="120" y="40">Alpha</tspan><tspan x="120" dy="20">     </tspan>',
        143.6,
    ),
    # Two blank lines (2 + 3 spaces), the second itself a Y-only continuation.
    "blank_lines": (
        '<tspan x="120" y="40">Alpha</tspan><tspan x="120" dy="20">  </tspan><tspan y="80">   </tspan>',
        143.6,
    ),
    # Mixed styled runs inside the anchored chunk: same cursor as the plain end-anchored chunk.
    "mixed_runs_end_dx": (
        '<tspan x="120" y="40" text-anchor="end" dx="20">Al<tspan font-weight="700">pha</tspan></tspan>',
        140.0,
    ),
}


def _cursor_doc(first: str, cont_x: float | None, *, fill: str = "#111827", line_x: float | None = None,
                cont_y: str = 'y="140"', wrap: tuple[str, str] = ("", "")) -> str:
    x_attr = f' x="{cont_x}"' if cont_x is not None else ""
    line = ""
    if line_x is not None:
        line = (
            f'<rect x="{line_x - 40}" y="45" width="80" height="65" stroke="#000000" fill="#ffffff"/>'
            f'<rect x="{line_x - 40}" y="160" width="80" height="65" stroke="#000000" fill="#ffffff"/>'
            f'<line x1="{line_x}" y1="110" x2="{line_x}" y2="160" stroke="#0e1227" stroke-width="2"/>'
        )
    return _svg(
        420,
        240,
        f'{line}{wrap[0]}<text data-cursor-x="0" xml:space="preserve" {FONT} font-size="20" fill="#111827">{first}'
        f'<tspan{x_attr} {cont_y} data-anchor="start" fill="{fill}">OmegaOmegaOmega</tspan></text>{wrap[1]}',
    )


class AnchoredCursorTests(_GeometryCase):
    """P1-5: anchored, displaced and blank chunks keep the intact horizontal cursor."""

    def _box(self, v: dict, code: str) -> list[float]:
        hits = [e for e in _errs(v, code) if e.get("text") == "OmegaOmegaOmega"]
        self.assertEqual(len(hits), 1, v["errors"])
        return hits[0]["bbox"]

    def _assert_same_box(self, a: list[float], b: list[float]) -> None:
        for va, vb in zip(a, b):
            self.assertAlmostEqual(va, vb, delta=0.05, msg=f"{a} != {b}")

    def test_anchored_cursor_resolution_unit(self) -> None:
        # Leading dx moves the cursor 1:1; only the undisplaced advance is anchor-scaled.
        for anchor, expected in (("end", 140.0), ("middle", 165.0), ("start", 190.0)):
            el = _chunked_text(
                'dx="20 0 0 0 0"', [(f'x="120" y="40" text-anchor="{anchor}"', "Alpha"), ('y="140"', "Omega")]
            )
            origins = _resolve_text_chunk_origins(el, _text_chunk_layout(el), {0: 50.0})
            self.assertEqual(origins[1], (expected, 140.0), anchor)
        # A measured original-context cursor wins over any closed-form estimate.
        el = _chunked_text('dx="0 0 0 0 -60"', [('x="120" y="40"', "Alpha"), ('y="140"', "Omega")])
        origins = _resolve_text_chunk_origins(el, _text_chunk_layout(el), {0: 51.9}, {0: 130.68})
        self.assertEqual(origins[1], (130.68, 140.0))
        # Whitespace-only chunks keep their own layout slot (no run lookup needed).
        el = _chunked_text("", [('x="120" y="40"', "Alpha"), ('x="120" dy="20"', "     "), ('y="140"', "O")])
        self.assertEqual([c["n_chars"] for c in _text_chunk_layout(el)], [5, 5, 1])

    def test_anchored_cursor_text_on_line_relative_matches_absolute(self) -> None:
        for name, (first, cursor) in _CURSOR_CASES.items():
            with self.subTest(case=name):
                line_x = 320.0
                rel = self.grade(_cursor_doc(first, None, line_x=line_x), pack="figure")
                ab = self.grade(_cursor_doc(first, cursor, line_x=line_x), pack="figure")
                b_rel, b_abs = self._box(rel, "TEXT_ON_LINE"), self._box(ab, "TEXT_ON_LINE")
                self._assert_same_box(b_rel, b_abs)
                self.assertAlmostEqual(b_rel[0], cursor, delta=0.05)

    def test_anchored_cursor_low_contrast_relative_matches_absolute(self) -> None:
        for name, (first, cursor) in _CURSOR_CASES.items():
            with self.subTest(case=name):
                rel = self.grade(_cursor_doc(first, None, fill="#f3f4f6"), pack="figure")
                ab = self.grade(_cursor_doc(first, cursor, fill="#f3f4f6"), pack="figure")
                self._assert_same_box(self._box(rel, "CONTRAST"), self._box(ab, "CONTRAST"))

    def test_anchored_cursor_miss_where_old_estimate_hit(self) -> None:
        # Negative per-character dx: intact right edge ~322.02; a line at x=340 touches nothing.
        first = _CURSOR_CASES["negative_char_dx"][0]
        v = self.grade(_cursor_doc(first, None, line_x=340.0), pack="figure")
        self.assertEqual(_errs(v, "TEXT_ON_LINE"), [], v["errors"])
        # End anchor + dx: intact run starts at 140; a line at x=130 sits left of it.
        first = _CURSOR_CASES["end_dx"][0]
        v = self.grade(_cursor_doc(first, None, line_x=130.0), pack="figure")
        self.assertEqual(_errs(v, "TEXT_ON_LINE"), [], v["errors"])

    def test_anchored_cursor_negative_dy_clip_and_scale(self) -> None:
        first = _CURSOR_CASES["end_dx"][0]
        # Negative relative dy on the continuation (absolute y=160 then dy=-20 -> baseline 140).
        rel = self.grade(_cursor_doc(first, None, line_x=320.0, cont_y='y="160" dy="-20"'), pack="figure")
        ab = self.grade(_cursor_doc(first, 140.0, line_x=320.0, cont_y='y="160" dy="-20"'), pack="figure")
        self._assert_same_box(self._box(rel, "TEXT_ON_LINE"), self._box(ab, "TEXT_ON_LINE"))
        # Scaled, translated and clipped group: both encodings yield the same viewport box.
        wrap = (
            '<defs><clipPath id="cc"><rect x="0" y="0" width="420" height="240"/></clipPath></defs>'
            '<g transform="translate(12 6) scale(0.9)" clip-path="url(#cc)">',
            "</g>",
        )
        for name in ("end_dx", "middle_dx", "negative_char_dx", "blank_five_spaces"):
            first, cursor = _CURSOR_CASES[name]
            with self.subTest(case=name):
                rel = self.grade(_cursor_doc(first, None, fill="#f3f4f6", wrap=wrap), pack="figure")
                ab = self.grade(_cursor_doc(first, cursor, fill="#f3f4f6", wrap=wrap), pack="figure")
                b_rel, b_abs = self._box(rel, "CONTRAST"), self._box(ab, "CONTRAST")
                self._assert_same_box(b_rel, b_abs)
                self.assertAlmostEqual(b_rel[0], 12.0 + 0.9 * cursor, delta=0.1)


def _with_prefix(doc: str, n: int, continuation: str = "I") -> str:
    """Prepends ``n`` two-chunk texts, each spending one contextual cursor probe."""
    doc = doc.replace("420", "960").replace("240", "880")
    prefix = "".join(
        f'<text {FONT} font-size="10"><tspan x="{440 + i % 20 * 24}" y="{20 + i // 20 * 32}">I</tspan>'
        f'<tspan y="{34 + i // 20 * 32}">{continuation}</tspan></text>'
        for i in range(n)
    )
    return doc.replace("<text data-cursor", prefix + "<text data-cursor")


class CursorProbeBudgetTests(_GeometryCase):
    """P1-5: past the contextual cap a cursor is still measured, or the grade fails explicitly."""

    _box = AnchoredCursorTests._box
    _assert_same_box = AnchoredCursorTests._assert_same_box

    def test_cursor_budget_boundary_text_on_line_and_contrast(self) -> None:
        self.assertEqual(CURSOR_PROBE_MAX, 512)
        first = _CURSOR_CASES["middle_dx"][0]
        for n in (511, 512, 520):
            for x in (None, 165.95):
                with self.subTest(n=n, x=x):
                    hit = self.grade(_with_prefix(_cursor_doc(first, x, line_x=340), n), pack="figure")
                    self._assert_same_box(self._box(hit, "TEXT_ON_LINE"), [165.95, 119.5, 357.29, 145.5])
                    low = self.grade(_with_prefix(_cursor_doc(first, x, fill="#f3f4f6"), n), pack="figure")
                    box = self._box(low, "CONTRAST")
                    self._assert_same_box(box, [165.95, box[1], 357.29, box[3]])

    # Past the cap: styled advances that a flattened or unscaled estimate would get wrong.
    _UNCAPPED = {
        "end_dx": _CURSOR_CASES["end_dx"][0],
        "blank_five_spaces": _CURSOR_CASES["blank_five_spaces"][0],
        "blank_lines": _CURSOR_CASES["blank_lines"][0],
        "mixed_runs_end_dx": _CURSOR_CASES["mixed_runs_end_dx"][0],
        "leading_negative_dx": '<tspan x="160" y="40" text-anchor="middle" dx="-20">Alpha</tspan>',
        "inner_positive_dx_middle": '<tspan x="120" y="40" text-anchor="middle" dx="5 0 9">Alpha</tspan>',
        "inner_positive_dx_ligature": '<tspan x="120" y="40" dx="0 7">fi</tspan>',
        "baseline_shift": '<tspan x="120" y="40">Al<tspan baseline-shift="super" font-weight="700">pha</tspan></tspan>',
        "letter_spacing": '<tspan x="120" y="40" text-anchor="middle" letter-spacing="-20">Alpha</tspan>',
        "wide_stroke": '<tspan x="120" y="40" stroke="#111827" stroke-width="60">Alpha</tspan>',
        "hidden_run": '<tspan x="120" y="40" visibility="hidden">Alpha</tspan>',
        "chained": '<tspan x="120" y="40">Al</tspan><tspan y="60" dx="4">pha</tspan><tspan y="80">be</tspan>',
    }

    def test_cursor_budget_closed_form_matches_contextual_probe(self) -> None:
        for name, first in self._UNCAPPED.items():
            with self.subTest(case=name):
                doc = _cursor_doc(first, None, line_x=300)
                probed = self._box(self.grade(doc, pack="figure"), "TEXT_ON_LINE")
                with mock.patch.object(svg_oracle_mod, "CURSOR_PROBE_MAX", 0):
                    uncapped = self._box(self.grade(doc, pack="figure"), "TEXT_ON_LINE")
                self._assert_same_box(probed, uncapped)

    def test_cursor_budget_uncapped_scale_applies_once(self) -> None:
        first, cursor = _CURSOR_CASES["middle_dx"]
        doc = _cursor_doc(first, None, fill="#f3f4f6",
                          wrap=('<g transform="translate(12 6) scale(0.9)">', "</g>"))
        with mock.patch.object(svg_oracle_mod, "CURSOR_PROBE_MAX", 0):
            box = self._box(self.grade(doc, pack="figure"), "CONTRAST")
        self.assertAlmostEqual(box[0], 12.0 + 0.9 * cursor, delta=0.1)

    def test_cursor_budget_uncovered_negative_character_dx_fails_closed(self) -> None:
        doc = _cursor_doc(_CURSOR_CASES["negative_char_dx"][0], None, line_x=320)
        covered = self.grade(_with_prefix(doc, 511), pack="figure")
        self.assertAlmostEqual(self._box(covered, "TEXT_ON_LINE")[0], 130.68, delta=0.05)
        for n in (512, 520):
            with self.subTest(n=n), self.assertRaisesRegex(TextMeasurementError, "original-context probe"):
                self.grade(_with_prefix(doc, n), pack="figure")
        # The CLI reports the failure and exits non-zero.
        path = self.tmp / "uncovered.svg"
        path.write_text(_with_prefix(doc, 512), encoding="utf-8")
        with mock.patch("sys.stderr"), mock.patch("sys.stdout"):
            self.assertEqual(svg_oracle_mod.main([str(path)]), 2)

    def test_cursor_budget_missing_sentinels(self) -> None:
        doc = _cursor_doc(_CURSOR_CASES["middle_dx"][0], None, line_x=340)
        negative = _cursor_doc(_CURSOR_CASES["negative_char_dx"][0], None, line_x=320)
        real = svg_oracle_mod._parse_query_all

        def dropping(*prefixes: str):
            return mock.patch.object(
                svg_oracle_mod,
                "_parse_query_all",
                lambda out: {k: v for k, v in real(out).items() if not k.startswith(prefixes)},
            )

        # One surviving measurement is enough when it is exact for the chunk.
        for prefix in ("__ctx_", "__adv_"):
            with self.subTest(dropped=prefix), dropping(prefix):
                box = self._box(self.grade(doc, pack="figure"), "TEXT_ON_LINE")
                self._assert_same_box(box, [165.95, 119.5, 357.29, 145.5])
        for case, content, prefixes in (
            ("both probes", doc, ("__ctx_", "__adv_")),
            ("sentinel baseline", doc, ("__sen_",)),
            ("context of negative dx", negative, ("__ctx_",)),
        ):
            with self.subTest(dropped=case), dropping(*prefixes):
                with self.assertRaises(TextMeasurementError):
                    self.grade(content, pack="figure")

    def test_cursor_budget_failed_query_fails_closed(self) -> None:
        doc = _cursor_doc(_CURSOR_CASES["middle_dx"][0], None, line_x=340)
        real = svg_oracle_mod._run_subprocess
        for name in ("chunk_advance_query", "chunk_cursor_query", "runs_query"):

            def failing(cmd: list[str], _name: str = name):
                proc = real(cmd)
                if Path(cmd[-1]).name.startswith(_name):
                    proc.returncode, proc.stdout = 1, ""
                return proc

            with self.subTest(query=name), mock.patch.object(svg_oracle_mod, "_run_subprocess", failing):
                with self.assertRaisesRegex(TextMeasurementError, "text query"):
                    self.grade(doc, pack="figure")

    def test_cursor_budget_empty_query_is_not_a_failure(self) -> None:
        root = ET.fromstring(f'<svg xmlns="{SVG_NS}" width="9" height="9"><text id="t"/></svg>')
        self.assertEqual(svg_oracle_mod._query_text_probes(root, [], self.tmp, "empty"), {})

    def test_cursor_budget_resolver_never_defaults_to_zero(self) -> None:
        el = _chunked_text("", [('x="120" y="40"', "Alpha"), ('y="140"', "Omega")])
        with self.assertRaises(TextMeasurementError):
            _resolve_text_chunk_origins(el, _text_chunk_layout(el), {})
        # An absolute X on the next chunk needs no measurement at all.
        el = _chunked_text("", [('x="120" y="40"', "Alpha"), ('x="50" y="140"', "Omega")])
        self.assertEqual(_resolve_text_chunk_origins(el, _text_chunk_layout(el), {})[1], (50.0, 140.0))

    def test_cursor_budget_batches_and_bounds_distinct_advances(self) -> None:
        doc = _with_prefix(_cursor_doc(_CURSOR_CASES["middle_dx"][0], None, line_x=340), 5)
        with mock.patch.object(svg_oracle_mod, "ADVANCE_PROBE_BATCH", 1):
            self._assert_same_box(
                self._box(self.grade(doc, pack="figure"), "TEXT_ON_LINE"), [165.95, 119.5, 357.29, 145.5]
            )
        # Five identical prefixes share one probe: two distinct advances in total.
        with mock.patch.object(svg_oracle_mod, "ADVANCE_PROBE_MAX", 2):
            self.grade(doc, pack="figure")
        with mock.patch.object(svg_oracle_mod, "ADVANCE_PROBE_MAX", 1):
            with self.assertRaises(TextMeasurementError):
                self.grade(doc, pack="figure")


# ======================================================================================
# S - complementary bypass sliding-door leaf pairs in `plan` egress BFS
# ======================================================================================

FLOOR = "#0f325b"
CANVAS = "#0d2d53"
WALL = "#7dd3fc"


def _sliding_plan(
    *,
    vertical: bool,
    scale: float = 1.0,
    shift: float = 0.0,
    canvas: tuple[float, float] = (420.0, 300.0),
    leaves: str = "pair",
    break_attrs: str = "",
    break_sw: float = 3.5,
    after: str = "",
) -> str:
    """Two rooms sharing a wall; the inner room is reachable ONLY through a sliding door.

    The outer room has a plain exterior opening. ``leaves`` selects the door hardware geometry.
    """
    s, o = scale, shift
    W, H = canvas[0] * s, canvas[1] * s
    if vertical:
        # Rooms side by side; shared vertical wall at x = 200.
        a_rect = (40, 40, 160, 200)
        b_rect = (200, 40, 160, 200)
        brk = ((200, 110), (200, 178.8))
    else:
        a_rect = (40, 40, 320, 110)
        b_rect = (40, 150, 320, 110)
        brk = ((140, 150), (208.8, 150))

    def P(x: float, y: float) -> tuple[float, float]:
        return (x * s + o, y * s + o)

    def rect(r: tuple[float, float, float, float], extra: str = "") -> str:
        x, y = P(r[0], r[1])
        return (
            f'<rect x="{x}" y="{y}" width="{r[2] * s}" height="{r[3] * s}" fill="{FLOOR}" '
            f'stroke="{WALL}" stroke-width="{1.5 * s}" {extra}/>'
        )

    def line(a, b, stroke: str, sw: float, extra: str = "") -> str:
        (x1, y1), (x2, y2) = P(*a), P(*b)
        return (
            f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{stroke}" '
            f'stroke-width="{sw * s}" {extra}/>'
        )

    (bx0, by0), (bx1, by1) = brk
    mx, my = 0.5 * (bx0 + bx1), 0.5 * (by0 + by1)
    if vertical:
        nrm = (1.0, 0.0)
    else:
        nrm = (0.0, 1.0)

    def off(pt, d):
        return (pt[0] + nrm[0] * d, pt[1] + nrm[1] * d)

    hw = 1.75
    if leaves == "pair":
        hardware = line(off(brk[0], 2), off((mx, my), 2), WALL, hw, 'data-role="wall"') + line(
            off((mx, my), -2), off(brk[1], -2), WALL, hw, 'data-role="wall"'
        )
    elif leaves == "one_rail":
        hardware = line(off(brk[0], 2), off(brk[1], 2), WALL, hw)
    elif leaves == "lone_half_rail":
        hardware = line(off(brk[0], 2), off((mx, my), 2), WALL, hw)
    elif leaves == "same_side":
        hardware = line(off(brk[0], 2), off((mx, my), 2), WALL, hw) + line(
            off((mx, my), 2), off(brk[1], 2), WALL, hw
        )
    elif leaves == "mismatched_weight":
        hardware = line(off(brk[0], 2), off((mx, my), 2), WALL, hw) + line(
            off((mx, my), -2), off(brk[1], -2), WALL, 3.5
        )
    elif leaves == "window":
        hardware = line(off(brk[0], 1.5), off(brk[1], 1.5), WALL, 1.0) + line(
            off(brk[0], -1.5), off(brk[1], -1.5), WALL, 1.0
        )
    else:
        hardware = ""

    ex0, ex1 = P(80, 40), P(150, 40)
    body = (
        rect(a_rect, 'data-role="room"')
        + rect(b_rect)
        + f'<text x="{P(56, 62)[0]}" y="{P(56, 62)[1]}" {FONT} font-size="{11 * s}" fill="#f1f5f9">Hall</text>'
        + f'<text x="{P(b_rect[0] + 16, b_rect[1] + 60)[0]}" y="{P(b_rect[0] + 16, b_rect[1] + 60)[1]}" '
        f'{FONT} font-size="{11 * s}" fill="#f1f5f9">Closet</text>'
        # Exterior opening on the outer room's north wall.
        + f'<line x1="{ex0[0]}" y1="{ex0[1]}" x2="{ex1[0]}" y2="{ex1[1]}" stroke="{CANVAS}" stroke-width="{3.5 * s}"/>'
        + line(brk[0], brk[1], CANVAS, break_sw, break_attrs)
        + hardware
        + after
    )
    return _svg(W, H, body, bg=CANVAS)


class SlidingPairEgressTests(_GeometryCase):
    def _egress(self, doc: str) -> list[dict]:
        v = self.grade(doc, pack="plan", check_pixels=True)
        return _errs(v, "EGRESS_BLOCKED")

    def test_sliding_pair_egress_both_axes_and_canvas_sizes(self) -> None:
        for vertical in (False, True):
            for scale, canvas in (
                (1.0, (420.0, 300.0)),
                (1.0, (900.0, 760.0)),
                (1.0, (1360.0, 960.0)),
                (2.4, (420.0, 300.0)),
            ):
                for shift in (0.0, 0.37, 0.81):
                    with self.subTest(vertical=vertical, scale=scale, canvas=canvas, shift=shift):
                        errs = self._egress(
                            _sliding_plan(vertical=vertical, scale=scale, canvas=canvas, shift=shift)
                        )
                        self.assertEqual(errs, [])

    def test_sliding_pair_egress_negative_controls_fail_closed(self) -> None:
        cases = {
            "one_rail": {"leaves": "one_rail"},
            "lone_half_rail": {"leaves": "lone_half_rail"},
            "continuous_window": {"leaves": "window"},
            "same_side_halves": {"leaves": "same_side"},
            "mismatched_weight": {"leaves": "mismatched_weight"},
        }
        for vertical in (False, True):
            for canvas in ((420.0, 300.0), (900.0, 760.0), (1360.0, 960.0)):
                for name, kw in cases.items():
                    with self.subTest(case=name, vertical=vertical, canvas=canvas):
                        errs = self._egress(_sliding_plan(vertical=vertical, canvas=canvas, **kw))
                        self.assertEqual([e["room"] for e in errs], ["Closet"])

    def test_sliding_pair_egress_blocked_portal_masked_break_and_later_wall(self) -> None:
        for vertical in (False, True):
            if vertical:
                block = '<rect x="186" y="104" width="28" height="80" fill="#133a68" stroke="#93c5fd"/>'
                wall = f'<line x1="200" y1="100" x2="200" y2="190" stroke="{WALL}" stroke-width="1.5"/>'
            else:
                block = '<rect x="134" y="136" width="80" height="28" fill="#133a68" stroke="#93c5fd"/>'
                wall = f'<line x1="130" y1="150" x2="220" y2="150" stroke="{WALL}" stroke-width="1.5"/>'
            mask = (
                '<defs><mask id="m" maskUnits="userSpaceOnUse" x="0" y="0" width="420" height="300">'
                '<rect x="0" y="0" width="420" height="300" fill="#000000"/></mask></defs>'
            )
            with self.subTest(case="fixture_blocks_portal", vertical=vertical):
                errs = self._egress(_sliding_plan(vertical=vertical, after=block))
                self.assertIn("Closet", [e["room"] for e in errs])
            with self.subTest(case="masked_break", vertical=vertical):
                errs = self._egress(
                    _sliding_plan(vertical=vertical, break_attrs='mask="url(#m)"', after=mask)
                )
                self.assertIn("Closet", [e["room"] for e in errs])
            with self.subTest(case="later_opaque_wall", vertical=vertical):
                errs = self._egress(_sliding_plan(vertical=vertical, after=wall))
                self.assertIn("Closet", [e["room"] for e in errs])


    def test_sliding_pair_egress_non_door_details_stay_open(self) -> None:
        # P1-3: trims, thresholds and lines that end at (or before) a jamb are NOT door hardware;
        # the clear opening must stay open on both axes and at several scales/canvases.
        def details(vertical: bool, s: float) -> dict[str, str]:
            def ln(x1, y1, x2, y2, sw):
                return (
                    f'<line data-role="sliding-leaf" x1="{x1 * s}" y1="{y1 * s}" x2="{x2 * s}" y2="{y2 * s}" '
                    f'stroke="{WALL}" stroke-width="{sw * s}"/>'
                )

            if vertical:  # break at X=200, Y=110..178.8
                return {
                    "trim_before_jamb": ln(202, 80, 202, 109, 0.5),
                    "trim_pair": ln(202, 80, 202, 109, 0.5) + ln(198, 80, 198, 109, 0.5),
                    "line_ends_at_jamb": ln(202, 80, 202, 110, 1.75),
                    "inset_threshold": ln(202, 125, 202, 155, 0.5),
                }
            return {  # break at Y=150, X=140..208.8
                "trim_before_jamb": ln(110, 152, 139, 152, 0.5),
                "trim_pair": ln(110, 152, 139, 152, 0.5) + ln(110, 148, 139, 148, 0.5),
                "line_ends_at_jamb": ln(110, 152, 140, 152, 1.75),
                "inset_threshold": ln(155, 152, 185, 152, 0.5),
            }

        for vertical in (False, True):
            for scale, canvas in ((1.0, (420.0, 300.0)), (1.0, (900.0, 760.0)), (2.4, (420.0, 300.0))):
                for name, extra in details(vertical, scale).items():
                    with self.subTest(case=name, vertical=vertical, scale=scale, canvas=canvas):
                        errs = self._egress(
                            _sliding_plan(vertical=vertical, scale=scale, canvas=canvas, leaves="none",
                                          after=extra)
                        )
                        self.assertEqual(errs, [])
        # Fail-closed hardware still seals at a larger scale too.
        for vertical in (False, True):
            for leaves in ("lone_half_rail", "mismatched_weight", "same_side"):
                with self.subTest(case=leaves, vertical=vertical, scale=2.4):
                    errs = self._egress(_sliding_plan(vertical=vertical, scale=2.4, leaves=leaves))
                    self.assertEqual([e["room"] for e in errs], ["Closet"])


    def test_sliding_pair_egress_eraser_width_never_changes_the_verdict(self) -> None:
        # P1-3: the eraser is invisible, so its thickness must not decide whether a lone rail blocks.
        def ln(vertical: bool, s: float, u0: float, u1: float, sw: float, stroke: str = WALL) -> str:
            # Segment along the opening (u from its first jamb), 2px off the wall axis.
            p0, p1 = ((202, 110 + u0), (202, 110 + u1)) if vertical else ((140 + u0, 152), (140 + u1, 152))
            return (
                f'<line x1="{p0[0] * s}" y1="{p0[1] * s}" x2="{p1[0] * s}" y2="{p1[1] * s}" '
                f'stroke="{stroke}" stroke-width="{sw * s}"/>'
            )

        blocked = ("mismatched_weight", "same_side", "one_rail", "window")
        for vertical in (False, True):
            for scale in (1.0, 2.4):
                for sw in (3.5, 5.0, 5.5, 8.0):
                    def run(expected: list[str], case: str, **kw) -> None:
                        with self.subTest(case=case, vertical=vertical, scale=scale, eraser=sw):
                            errs = self._egress(
                                _sliding_plan(vertical=vertical, scale=scale, break_sw=sw, **kw)
                            )
                            self.assertEqual([e["room"] for e in errs], expected)

                    run(["Closet"], "lone_half_rail", leaves="lone_half_rail")
                    if scale != 1.0 and sw != 5.5:
                        continue  # every other case: all widths at 1x, one wide eraser at 2.4x
                    for leaves in blocked:
                        run(["Closet"], leaves, leaves=leaves)
                    run([], "pair")
                    run([], "bare", leaves="none")
                    for case, geom in (
                        ("hairline_trim_pair", (-30, -1, 0.5)),
                        ("hairline_from_jamb_to_middle", (0, 34.4, 0.5)),
                        ("line_ends_at_jamb", (-30, 0, 1.75)),
                        ("inset_threshold", (15, 45, 0.5)),
                    ):
                        run([], case, leaves="none", after=ln(vertical, scale, *geom))

    def test_sliding_pair_egress_eraser_width_keeps_obstacles_and_masks(self) -> None:
        mask = (
            '<defs><mask id="m" maskUnits="userSpaceOnUse" x="0" y="0" width="420" height="300">'
            '<rect x="0" y="0" width="420" height="300" fill="#000000"/></mask></defs>'
        )
        for vertical in (False, True):
            if vertical:
                block = '<rect x="186" y="104" width="28" height="80" fill="#133a68" stroke="#93c5fd"/>'
                wall = f'<line x1="200" y1="100" x2="200" y2="190" stroke="{WALL}" stroke-width="1.5"/>'
            else:
                block = '<rect x="134" y="136" width="80" height="28" fill="#133a68" stroke="#93c5fd"/>'
                wall = f'<line x1="130" y1="150" x2="220" y2="150" stroke="{WALL}" stroke-width="1.5"/>'
            for sw in (5.5, 8.0):
                for case, kw in (
                    ("fixture", {"after": block}),
                    ("later_wall", {"after": wall}),
                    ("masked_break", {"break_attrs": 'mask="url(#m)"', "after": mask}),
                ):
                    with self.subTest(case=case, vertical=vertical, eraser=sw):
                        errs = self._egress(_sliding_plan(vertical=vertical, break_sw=sw, **kw))
                        self.assertIn("Closet", [e["room"] for e in errs])


# ======================================================================================
# D - geometric dimension evidence vs. room anchors and decorative dividers
# ======================================================================================


def _dim(x1: float, y1: float, x2: float, y2: float, label: str, *, witness: bool = True,
         arrows: bool = True, ticks: bool = False, label_at: tuple[float, float] | None = None,
         attrs: str = "") -> str:
    """Linear dimension: shaft, opposing arrowheads (or ticks), perpendicular witnesses, label."""
    L = math.hypot(x2 - x1, y2 - y1)
    ux, uy = (x2 - x1) / L, (y2 - y1) / L
    nx, ny = -uy, ux
    out = [f'<g {attrs}>']
    if witness:
        for (px, py) in ((x1, y1), (x2, y2)):
            out.append(
                f'<line x1="{px - nx * 30}" y1="{py - ny * 30}" x2="{px + nx * 4}" y2="{py + ny * 4}" '
                f'stroke="{WALL}" stroke-width="0.75"/>'
            )
    out.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{WALL}" stroke-width="1"/>')
    if arrows:
        for (px, py), sgn in (((x1, y1), 1), ((x2, y2), -1)):
            bx, by = px + sgn * ux * 6, py + sgn * uy * 6
            out.append(
                f'<polygon points="{px},{py} {bx + nx * 2.4},{by + ny * 2.4} {bx - nx * 2.4},{by - ny * 2.4}" '
                f'fill="{WALL}"/>'
            )
    if ticks:
        for (px, py) in ((x1, y1), (x2, y2)):
            dx, dy = (ux + nx) * 3.0, (uy + ny) * 3.0
            out.append(
                f'<line x1="{px - dx}" y1="{py - dy}" x2="{px + dx}" y2="{py + dy}" stroke="{WALL}" '
                f'stroke-width="1"/>'
            )
    lx, ly = label_at if label_at is not None else (0.5 * (x1 + x2) - ny * 4 * -1, 0.5 * (y1 + y2) - 4)
    out.append(
        f'<text x="{lx}" y="{ly}" text-anchor="middle" {FONT} font-size="10" fill="#f1f5f9">{label}</text>'
    )
    out.append("</g>")
    return "".join(out)


def _courtyard_plan(dim_body: str, extra: str = "") -> str:
    """L-shaped pair of rooms around a recessed courtyard (lower-left), exterior door on the north."""
    return _svg(
        720,
        620,
        f'<rect x="40" y="100" width="640" height="240" fill="{FLOOR}" stroke="{WALL}" stroke-width="1.5"/>'
        f'<text x="52" y="118" {FONT} font-size="11" fill="#f1f5f9">North Wing</text>'
        f'<rect x="360" y="340" width="320" height="240" fill="{FLOOR}" stroke="{WALL}" stroke-width="1.5"/>'
        f'<text x="372" y="358" {FONT} font-size="11" fill="#f1f5f9">South Wing</text>'
        f'<line x1="120" y1="100" x2="190" y2="100" stroke="{CANVAS}" stroke-width="3.5"/>'
        f'<line x1="440" y1="340" x2="510" y2="340" stroke="{CANVAS}" stroke-width="3.5"/>'
        + dim_body
        + extra,
        bg=CANVAS,
    )


class DimensionEvidenceTests(_GeometryCase):
    def test_dimension_vs_anchor_and_divider_courtyard_room_count(self) -> None:
        # Exterior dimension (witnesses + arrows) in the courtyard: never a room anchor.
        v = self.grade(
            _courtyard_plan(_dim(40, 376, 340, 376, "8.00 m", label_at=(190, 372), attrs='data-role="room-label"')),
            pack="plan",
        )
        self.assertEqual(v["metrics"]["room_count"], 2, v["errors"])
        # Tick-terminated architectural dimension: same exclusion.
        v_t = self.grade(
            _courtyard_plan(_dim(40, 376, 340, 376, "8.00 m", arrows=False, ticks=True, label_at=(190, 372))),
            pack="plan",
        )
        self.assertEqual(v_t["metrics"]["room_count"], 2, v_t["errors"])

    def test_dimension_vs_anchor_and_divider_chained_shared_witness(self) -> None:
        # Two end-to-end collinear dimensions sharing a witness vertex: both arrowheads coexist there.
        chained = _dim(40, 376, 190, 376, "3.00 m", label_at=(115, 372)) + _dim(
            190, 376, 340, 376, "3.00 m", label_at=(265, 372)
        )
        v = self.grade(_courtyard_plan(chained), pack="plan")
        self.assertEqual(v["metrics"]["room_count"], 2, v["errors"])

        chained_ticks = _dim(40, 376, 190, 376, "3.00 m", arrows=False, ticks=True, label_at=(115, 372)) + _dim(
            190, 376, 340, 376, "3.00 m", arrows=False, ticks=True, label_at=(265, 372)
        )
        v_t = self.grade(_courtyard_plan(chained_ticks), pack="plan")
        self.assertEqual(v_t["metrics"]["room_count"], 2, v_t["errors"])

        # Negative control: both arrowheads pointing the same way are NOT an opposing dimension pair.
        same_dir = (
            f'<line x1="40" y1="346" x2="40" y2="380" stroke="{WALL}" stroke-width="0.75"/>'
            f'<line x1="340" y1="346" x2="340" y2="380" stroke="{WALL}" stroke-width="0.75"/>'
            f'<line x1="40" y1="376" x2="340" y2="376" stroke="{WALL}" stroke-width="1"/>'
            f'<polygon points="40,376 46,378.4 46,373.6" fill="{WALL}"/>'
            f'<polygon points="340,376 346,378.4 346,373.6" fill="{WALL}"/>'
            f'<text x="190" y="372" text-anchor="middle" {FONT} font-size="10" fill="#f1f5f9">8.00 m</text>'
        )
        v_bad = self.grade(_courtyard_plan(same_dir), pack="plan")
        self.assertEqual(v_bad["metrics"]["room_count"], 3, v_bad["errors"])

    def test_dimension_vs_anchor_and_divider_incomplete_evidence_keeps_anchor(self) -> None:
        # Missing witnesses, or missing terminators: not a confident dimension -> still an anchor.
        for kw in ({"witness": False}, {"arrows": False}):
            with self.subTest(**kw):
                v = self.grade(
                    _courtyard_plan(_dim(40, 376, 340, 376, "8.00 m", label_at=(190, 372), **kw)),
                    pack="plan",
                )
                self.assertEqual(v["metrics"]["room_count"], 3, v["errors"])

    def test_dimension_vs_anchor_and_divider_preserves_numeric_and_wall_anchors(self) -> None:
        # Numeric room name in a standalone-wall region of the courtyard is still a real anchor,
        # even next to a confident dimension (only the dimension's own label is excluded).
        walls = (
            f'<line x1="40" y1="340" x2="40" y2="580" stroke="{WALL}" stroke-width="2"/>'
            f'<line x1="40" y1="580" x2="360" y2="580" stroke="{WALL}" stroke-width="2"/>'
            f'<text x="150" y="470" {FONT} font-size="12" fill="#f1f5f9">101</text>'
        )
        v = self.grade(
            _courtyard_plan(_dim(40, 376, 340, 376, "8.00 m", label_at=(190, 372)), extra=walls),
            pack="plan",
        )
        self.assertEqual(v["metrics"]["room_count"], 3, v["errors"])

        # Unlabeled room keeps its center fallback; the dimension inside it does not "cover" it.
        unl = _svg(
            400,
            300,
            f'<rect x="40" y="40" width="320" height="220" fill="{FLOOR}" stroke="{WALL}" stroke-width="1.5"/>'
            f'<line x1="120" y1="260" x2="200" y2="260" stroke="{CANVAS}" stroke-width="3.5"/>'
            + _dim(80, 40, 80, 260, "2.75 m", label_at=(96, 150)),
            bg=CANVAS,
        )
        v_u = self.grade(unl, pack="plan")
        self.assertEqual(v_u["metrics"]["room_count"], 1, v_u["errors"])
        self.assertEqual(_errs(v_u, "EGRESS_BLOCKED"), [], v_u["errors"])

        # Zero-anchor fail-closed probe still fires when the only text is a dimension label.
        sealed = _svg(
            400,
            300,
            f'<line x1="60" y1="60" x2="340" y2="60" stroke="{WALL}" stroke-width="2"/>'
            f'<line x1="340" y1="60" x2="340" y2="240" stroke="{WALL}" stroke-width="2"/>'
            f'<line x1="340" y1="240" x2="60" y2="240" stroke="{WALL}" stroke-width="2"/>'
            f'<line x1="60" y1="240" x2="60" y2="60" stroke="{WALL}" stroke-width="2"/>'
            + _dim(60, 30, 340, 30, "3.50 m", label_at=(200, 26)),
            bg=CANVAS,
        )
        v_s = self.grade(sealed, pack="plan")
        self.assertIn("EGRESS_BLOCKED", _codes(v_s), v_s["errors"])

    def _studio(self, shaft: str) -> str:
        return _svg(
            380,
            340,
            f'<rect x="28" y="40" width="320" height="260" fill="{FLOOR}" stroke="{WALL}" stroke-width="1.5"/>'
            f'<line x1="140" y1="300" x2="210" y2="300" stroke="{CANVAS}" stroke-width="3.5"/>'
            f'<text x="80" y="180" text-anchor="middle" {FONT} font-size="12" font-weight="600" '
            f'fill="#f1f5f9">Workbench</text>' + shaft,
            bg=CANVAS,
        )

    def test_dimension_vs_anchor_and_divider_text_on_line_override(self) -> None:
        # Inward dimension shaft crossing real glyphs of the room text: TEXT_ON_LINE.
        inward = self._studio(_dim(64, 40, 64, 300, "3.25 m", label_at=(64, 250), attrs='data-role="divider"'))
        v = self.grade(inward, pack="plan")
        self.assertIn("Workbench", [e.get("text") for e in _errs(v, "TEXT_ON_LINE")], v["errors"])

        # The identical bare rule (no terminators, no witnesses) is a decorative divider: exempt.
        bare = self._studio(f'<line x1="64" y1="40" x2="64" y2="300" stroke="{WALL}" stroke-width="1"/>')
        v_b = self.grade(bare, pack="plan")
        self.assertNotIn("Workbench", [e.get("text") for e in _errs(v_b, "TEXT_ON_LINE")], v_b["errors"])

        # Dimension shaft beside (not on) the glyphs: no contact -> no error.
        beside = self._studio(_dim(140, 40, 140, 300, "3.25 m", label_at=(150, 250)))
        v_s = self.grade(beside, pack="plan")
        self.assertNotIn("Workbench", [e.get("text") for e in _errs(v_s, "TEXT_ON_LINE")], v_s["errors"])

    def test_dimension_vs_anchor_and_divider_keeps_figure_divider(self) -> None:
        # Card header divider inside a box stays decorative (connector counts & text check unchanged).
        doc = _svg(
            320,
            200,
            '<rect x="20" y="20" width="200" height="120" fill="#f8fafc" stroke="#334155"/>'
            '<line x1="20" y1="60" x2="220" y2="60" stroke="#334155"/>'
            f'<text x="40" y="64" {FONT} font-size="12" fill="#0f172a">Header line</text>',
        )
        v = self.grade(doc, pack="figure")
        self.assertEqual(_errs(v, "TEXT_ON_LINE"), [], v["errors"])
        self.assertEqual(v["metrics"]["connector_count"], 0)


    def _sealed_101(self, dim_body: str, *, closed_room: bool = False) -> str:
        if closed_room:
            walls = f'<rect x="40" y="485" width="320" height="95" fill="{FLOOR}" stroke="{WALL}" stroke-width="2"/>'
        else:
            walls = f'<path d="M40 485 H360 M40 485 V580 H360" fill="none" stroke="{WALL}" stroke-width="2"/>'
        room = (
            f'<text data-role="dimension-label" x="190" y="500" text-anchor="middle" {FONT} font-size="12" '
            'fill="#f1f5f9">101</text>'
        )
        return _courtyard_plan(dim_body, extra=walls + room)

    def _assert_101_blocked(self, doc: str, rooms: int = 3) -> None:
        v = self.grade(doc, pack="plan")
        self.assertEqual(v["metrics"]["room_count"], rooms, v["errors"])
        self.assertEqual([e["room"] for e in _errs(v, "EGRESS_BLOCKED")], ["101"], v["errors"])

    def test_dimension_vs_anchor_and_divider_intervening_wall_keeps_anchor(self) -> None:
        # P1-2 exact repro: the wall at Y=485 separates title "101" from the shaft at Y=480.
        for label_at in ((222, 476), (190, 476)):
            for rev in (False, True):
                for kw in ({}, {"arrows": False, "ticks": True}):
                    with self.subTest(label_at=label_at, reversed=rev, **kw):
                        x1, x2 = (340, 40) if rev else (40, 340)
                        self._assert_101_blocked(
                            self._sealed_101(_dim(x1, 480, x2, 480, "8.00 m", label_at=label_at, **kw))
                        )

    def test_dimension_vs_anchor_and_divider_intervening_wall_chained_and_closed(self) -> None:
        # Chained dimensions sharing a witness; room title under the first label, behind the wall.
        chained = _dim(40, 480, 190, 480, "3.00 m", label_at=(130, 476)) + _dim(
            190, 480, 340, 480, "3.00 m", label_at=(265, 476)
        )
        walls = f'<path d="M40 485 H360 M40 485 V580 H360" fill="none" stroke="{WALL}" stroke-width="2"/>'
        room = f'<text x="115" y="500" text-anchor="middle" {FONT} font-size="12" fill="#f1f5f9">101</text>'
        self._assert_101_blocked(_courtyard_plan(chained, extra=walls + room))
        # A closed sealed room keeps its numeric title as identity (not a center fallback).
        self._assert_101_blocked(
            self._sealed_101(_dim(40, 480, 340, 480, "8.00 m", label_at=(222, 476)), closed_room=True)
        )

    def test_dimension_vs_anchor_and_divider_unseparated_label_still_excluded(self) -> None:
        # Controls: without an intervening wall the dimension text is still claimed (2-space courtyard),
        # and a sealed unlabeled region still fails closed through its center fallback.
        v = self.grade(_courtyard_plan(_dim(40, 376, 340, 376, "8.00 m", label_at=(222, 372))), pack="plan")
        self.assertEqual(v["metrics"]["room_count"], 2, v["errors"])
        unl = _courtyard_plan(
            _dim(40, 480, 340, 480, "8.00 m", label_at=(222, 476)),
            extra=f'<rect x="40" y="485" width="320" height="95" fill="{FLOOR}" stroke="{WALL}" stroke-width="2"/>',
        )
        v_u = self.grade(unl, pack="plan")
        self.assertEqual(v_u["metrics"]["room_count"], 3, v_u["errors"])
        self.assertEqual(len(_errs(v_u, "EGRESS_BLOCKED")), 1, v_u["errors"])


    def _shaft_and_walls(self, *, combined: bool, rev: bool, label_at: tuple[float, float], **kw) -> str:
        """The dimension at Y=480 whose shaft and the wall at Y=485 are one `<path>` or two."""
        x1, x2 = (340, 40) if rev else (40, 340)
        dim = _dim(x1, 480, x2, 480, "8.00 m", label_at=label_at, **kw)
        shaft = f'<line x1="{x1}" y1="480" x2="{x2}" y2="480" stroke="{WALL}" stroke-width="1"/>'
        self.assertEqual(dim.count(shaft), 1)
        paint = f'fill="none" stroke="{WALL}" stroke-width="2"/>'
        d_shaft, d_walls = f"M{x1} 480 H{x2}", "M40 485 H360 M40 485 V580 H360"
        paths = (
            f'<path data-role="dimension" d="{d_shaft} {d_walls}" {paint}'
            if combined
            else f'<path d="{d_shaft}" {paint}<path d="{d_walls}" {paint}'
        )
        room = f'<text x="190" y="500" text-anchor="middle" {FONT} font-size="12" fill="#f1f5f9">101</text>'
        return _courtyard_plan(dim.replace(shaft, paths), extra=room)

    def test_dimension_vs_anchor_and_divider_combined_path_wall_keeps_anchor(self) -> None:
        # P1-2: a wall subpath sharing the shaft's <path> is still a wall.
        for label_at in ((222, 476), (190, 476)):
            for rev in (False, True):
                for kw in ({}, {"arrows": False, "ticks": True}):
                    for combined in (False, True):
                        with self.subTest(label_at=label_at, reversed=rev, combined=combined, **kw):
                            self._assert_101_blocked(
                                self._shaft_and_walls(combined=combined, rev=rev, label_at=label_at, **kw)
                            )

    def test_dimension_vs_anchor_and_divider_combined_path_owns_its_parts(self) -> None:
        # A whole dimension (shaft, witnesses, ticks, label outline) in one <path> still owns its label.
        whole = (
            f'<path d="M40 376 H340 M40 346 V380 M340 346 V380 M37 373 L43 379 M337 373 L343 379 '
            f'M168 362 H212 V375 H168 Z" fill="none" stroke="{WALL}" stroke-width="1"/>'
            f'<text x="190" y="372" text-anchor="middle" {FONT} font-size="10" fill="#f1f5f9">8.00 m</text>'
        )
        v = self.grade(_courtyard_plan(whole), pack="plan")
        self.assertEqual(v["metrics"]["room_count"], 2, v["errors"])

    def test_dimension_vs_anchor_and_divider_ambiguity_margin(self) -> None:
        # Two unseparated 10px texts: claimed only when one is nearer by more than 2.5px.
        for lead, rooms in ((2.4, 4), (2.6, 3)):
            with self.subTest(lead=lead):
                other = (
                    f'<text x="{190 + 30 + lead}" y="372" text-anchor="middle" {FONT} font-size="10" '
                    'fill="#f1f5f9">8.00 m</text>'
                )
                v = self.grade(
                    _courtyard_plan(_dim(40, 376, 340, 376, "8.00 m", label_at=(160, 372)), extra=other),
                    pack="plan",
                )
                self.assertEqual(v["metrics"]["room_count"], rooms, v["errors"])

    def test_dimension_vs_anchor_and_divider_override_is_per_segment(self) -> None:
        # Only the shaft segment (either direction) loses the divider exemption, not its element.
        def check(shafts: list) -> list[dict]:
            pt = [(64.0, 40.0), (64.0, 300.0)]
            sp = svg_oracle_mod.Subpath(points=pt, closed=False)
            line = mock.Mock(
                elem_id="p", order=1, is_dashed=False, has_curves=False, is_internal_divider=True,
                stroke_width=1.0, active_masks=[], open_subpaths=[sp], bbox=sp.bbox,
            )
            box = svg_oracle_mod.BBox(40.0, 170.0, 100.0, 186.0)
            run = mock.Mock(run_id="r", text="Workbench", bbox=box)
            text = mock.Mock(elem_id="t", order=2, bbox=box, runs=[run])
            card = mock.Mock(elem_id="c", bbox=svg_oracle_mod.BBox(28.0, 40.0, 348.0, 300.0))
            with mock.patch.object(svg_oracle_mod, "_is_stroke_visible_against_bg", return_value=True):
                return svg_oracle_mod._check_text_on_line(
                    [text], [line], [], [], [card], (0, 0, 0), "plan", check_pixels=False,
                    dimension_shafts=shafts,
                )

        def shaft(a: tuple[float, float], b: tuple[float, float]):
            return svg_oracle_mod._DimensionAssembly(shaft_id="p", a=a, b=b, label_text_id=None)

        self.assertEqual(check([]), [])
        self.assertEqual(check([shaft((90.0, 40.0), (90.0, 300.0))]), [])
        for a, b in (((64.0, 40.0), (64.0, 300.0)), ((64.0, 300.0), (64.0, 40.0))):
            self.assertEqual([e["code"] for e in check([shaft(a, b)])], ["TEXT_ON_LINE"])

    def test_dimension_vs_anchor_and_divider_combined_path_split_and_joined(self) -> None:
        paint = f'fill="none" stroke="{WALL}" stroke-width="1"/>'
        variants = (
            (False, True),
            (True, True),
            (False, False),
            (True, False),
        )
        for shaft_x, rule_x, expect_hit in ((140, 64, False), (64, 140, True)):
            for rev, arrows in variants:
                with self.subTest(shaft_x=shaft_x, rule_x=rule_x, rev=rev, arrows=arrows):
                    y1, y2 = (300, 40) if rev else (40, 300)
                    dim = _dim(
                        shaft_x,
                        y1,
                        shaft_x,
                        y2,
                        "3.25 m",
                        arrows=arrows,
                        ticks=not arrows,
                        label_at=(shaft_x + 24, 250),
                    )
                    old = f'<line x1="{shaft_x}" y1="{y1}" x2="{shaft_x}" y2="{y2}" stroke="{WALL}" stroke-width="1"/>'
                    split = f'<path d="M{shaft_x} {y1} V{y2}" {paint}<path d="M{rule_x} 40 V300" {paint}'
                    joined = f'<path d="M{shaft_x} {y1} V{y2} M{rule_x} 40 V300" {paint}'
                    for mode, repl in (("split", split), ("joined", joined)):
                        res = self.grade(self._studio(dim.replace(old, repl)), pack="plan")
                        tols = [e for e in res["errors"] if e["code"] == "TEXT_ON_LINE"]
                        if expect_hit:
                            self.assertEqual(len(tols), 1, (mode, res["errors"]))
                            self.assertEqual(tols[0]["text"], "Workbench")
                        else:
                            self.assertEqual(tols, [], (mode, res["errors"]))

        # Near-miss pixel isolation: shaft at X=112.1 triggers analytic A/B check (half_sw=0.5
        # reaches past Workbench's 111.75 right edge) while exempt divider at X=64 crosses text.
        for shaft_x, expect_hit in ((112.1, False), (80, True)):
            with self.subTest(near_miss_shaft_x=shaft_x):
                dim = _dim(shaft_x, 40, shaft_x, 300, "3.25 m", label_at=(shaft_x + 24, 250))
                old = f'<line x1="{shaft_x}" y1="40" x2="{shaft_x}" y2="300" stroke="{WALL}" stroke-width="1"/>'
                split = f'<path d="M{shaft_x} 40 V300" {paint}<path d="M64 40 V300" {paint}'
                joined = f'<path d="M{shaft_x} 40 V300 M64 40 V300" {paint}'
                for mode, repl in (("split", split), ("joined", joined)):
                    res = self.grade(self._studio(dim.replace(old, repl)), pack="plan")
                    tols = [e for e in res["errors"] if e["code"] == "TEXT_ON_LINE"]
                    if expect_hit:
                        self.assertEqual(len(tols), 1, (mode, res["errors"]))
                        self.assertEqual(tols[0]["text"], "Workbench")
                    else:
                        self.assertEqual(tols, [], (mode, res["errors"]))

        # Non-divider wall control: partial interior segment (Y=120..240) stays a wall barrier.
        dim = _dim(140, 40, 140, 300, "3.25 m", label_at=(164, 250))
        old = f'<line x1="140" y1="40" x2="140" y2="300" stroke="{WALL}" stroke-width="1"/>'
        split = f'<path d="M140 40 V300" {paint}<path d="M64 120 V240" {paint}'
        joined = f'<path d="M140 40 V300 M64 120 V240" {paint}'
        for mode, repl in (("split", split), ("joined", joined)):
            res = self.grade(self._studio(dim.replace(old, repl)), pack="plan")
            tols = [e for e in res["errors"] if e["code"] == "TEXT_ON_LINE"]
            self.assertEqual(len(tols), 1, (mode, res["errors"]))
            self.assertEqual(tols[0]["text"], "Workbench")

    def test_dimension_vs_anchor_and_divider_mixed_open_closed_and_fallback(self) -> None:
        paint = f'fill="none" stroke="{WALL}" stroke-width="1"/>'
        rect_part = "M220 100 h30 v20 h-30 Z"
        # Mixed open + closed path: partial wall (Y=120..240) must NEVER supply its own
        # divider boundary evidence; full-height rule (Y=40..300) remains exempt.
        for wall_part, expect_hit in (("M64 120 V240", True), ("M64 40 V300", False)):
            for rev, arrows in ((False, True), (True, True), (False, False), (True, False)):
                y1, y2 = (300, 40) if rev else (40, 300)
                shaft_part = f"M140 {y1} V{y2}"
                for rect_first in (False, True):
                    with self.subTest(
                        wall=wall_part, rev=rev, arrows=arrows, rect_first=rect_first
                    ):
                        parts = (
                            [rect_part, shaft_part, wall_part]
                            if rect_first
                            else [shaft_part, wall_part, rect_part]
                        )
                        dim = _dim(
                            140,
                            y1,
                            140,
                            y2,
                            "3.25 m",
                            arrows=arrows,
                            ticks=not arrows,
                            label_at=(164, 250),
                        )
                        old = (
                            f'<line x1="140" y1="{y1}" x2="140" y2="{y2}" '
                            f'stroke="{WALL}" stroke-width="1"/>'
                        )
                        split = "".join(f'<path d="{p}" {paint}' for p in parts)
                        joined = f'<path d="{" ".join(parts)}" {paint}'
                        for mode, repl in (("split", split), ("joined", joined)):
                            res = self.grade(self._studio(dim.replace(old, repl)), pack="plan")
                            tols = [e for e in res["errors"] if e["code"] == "TEXT_ON_LINE"]
                            if expect_hit:
                                self.assertEqual(len(tols), 1, (mode, res["errors"]))
                                self.assertEqual(tols[0]["text"], "Workbench")
                            else:
                                self.assertEqual(tols, [], (mode, res["errors"]))

        # A real full-height divider sharing a <path> with its own enclosing outline stays exempt.
        shared = (
            f'<path d="M28 40 H348 V300 H28 Z M64 40 V300" fill="{FLOOR}" '
            f'stroke="{WALL}" stroke-width="1.5"/>'
        )
        shared_doc = _svg(
            376,
            340,
            shared
            + f'<line x1="120" y1="40" x2="190" y2="40" stroke="{CANVAS}" stroke-width="3.5"/>'
            + f'<text x="80" y="180" text-anchor="middle" {FONT} font-size="12" '
            f'fill="#f1f5f9">Workbench</text>',
            bg=CANVAS,
        )
        self.assertEqual(
            [e for e in self.grade(shared_doc, pack="plan")["errors"] if e["code"] == "TEXT_ON_LINE"],
            [],
        )

        # Direct verifier fallback test: a relative-`m` near-miss shaft (X=112.1) + exempt
        # divider (X=64) must stay clean alone, yet must NOT suppress a co-rendered real wall (X=80).
        import tempfile
        import xml.etree.ElementTree as ET

        svg_ns = "http://www.w3.org/2000/svg"
        fonts_dir, _ = svg_oracle_mod._resolve_fonts_dir(None)
        font_args = svg_oracle_mod.build_font_args(fonts_dir)

        def run_fallback(include_real_wall: bool) -> dict[tuple[str, str], bool]:
            root = ET.Element(f"{{{svg_ns}}}svg", {"width": "200", "height": "320", "viewBox": "0 0 200 320"})
            ET.SubElement(root, f"{{{svg_ns}}}rect", {"x": "0", "y": "0", "width": "200", "height": "320", "fill": CANVAS})
            ET.SubElement(
                root,
                f"{{{svg_ns}}}path",
                {"id": "mix", "d": "M 112.1 40 v 260 m -48.1 -260 v 260", "fill": "none", "stroke": WALL, "stroke-width": "1"},
            )
            if include_real_wall:
                ET.SubElement(
                    root,
                    f"{{{svg_ns}}}path",
                    {"id": "wall", "d": "M 80 120 L 80 240", "fill": "none", "stroke": WALL, "stroke-width": "1"},
                )
            txt = ET.SubElement(
                root,
                f"{{{svg_ns}}}text",
                {"id": "t1", "x": "80", "y": "180", "text-anchor": "middle", "font-family": "IBM Plex Sans", "font-size": "12", "fill": "#f1f5f9"},
            )
            txt.text = "Workbench"
            box = svg_oracle_mod.BBox(48.25, 167.7, 111.75, 183.3)
            run = mock.Mock(run_id="r1", text="Workbench", bbox=box, fill_rgb=(241, 245, 249))
            t_item = mock.Mock(elem_id="t1", bbox=box)
            sp_shaft = svg_oracle_mod.Subpath(points=[(112.1, 40.0), (112.1, 300.0)], closed=False)
            sp_div = svg_oracle_mod.Subpath(points=[(64.0, 40.0), (64.0, 300.0)], closed=False)
            p_mix = mock.Mock(elem_id="mix", stroke_width=1.0, subpaths=[sp_shaft, sp_div])
            checks = [(run, t_item, p_mix, True, frozenset({0}), [sp_shaft])]
            if include_real_wall:
                sp_w = svg_oracle_mod.Subpath(points=[(80.0, 120.0), (80.0, 240.0)], closed=False)
                p_wall = mock.Mock(elem_id="wall", stroke_width=1.0, subpaths=[sp_w])
                checks.append((run, t_item, p_wall, True, None, [sp_w]))
            with tempfile.TemporaryDirectory() as td:
                return svg_oracle_mod._verify_line_visibility_resvg(
                    root, 200.0, 320.0, font_args, Path(td), checks
                )

        self.assertEqual(run_fallback(False), {("r1", "mix"): False})
        with_wall = run_fallback(True)
        self.assertTrue(with_wall.get(("r1", "wall")), with_wall)


# ======================================================================================
# T - target-only role filtering for --min-target-px
# ======================================================================================


def _screen(x: float, y: float, w: float, h: float, title: str, attrs: str = "") -> str:
    return (
        f'<g {attrs}><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="#172234" '
        f'stroke="#64748b" stroke-width="1.5"/>'
        f'<line x1="{x}" y1="{y + 25}" x2="{x + w}" y2="{y + 25}" stroke="#64748b"/>'
        f'<text x="{x + 12}" y="{y + 18}" {FONT} font-size="11" font-weight="600" fill="#f8fafc">{title}</text></g>'
    )


def _button(x: float, y: float, w: float, h: float, label: str, *, outline: bool = True,
            fill: str = "#1e3a8a", attrs: str = "", size: float = 12, bold: bool = True) -> str:
    stroke = 'stroke="#60a5fa" stroke-width="1.88"' if outline else ""
    weight = 'font-weight="600"' if bold else ""
    return (
        f'<g {attrs}><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="6" fill="{fill}" {stroke}/>'
        f'<text x="{x + w / 2}" y="{y + h / 2 + 4}" text-anchor="middle" {FONT} font-size="{size}" {weight} '
        f'fill="#f8fafc">{label}</text></g>'
    )


def _heading(x: float, y: float, w: float, h: float, label: str, *, rule: bool = True,
             size: float = 13.5, attrs: str = "") -> str:
    rule_el = (
        f'<line x1="{x}" y1="{y + h}" x2="{x + w}" y2="{y + h}" stroke="#60a5fa" stroke-width="1.5"/>'
        if rule
        else ""
    )
    return (
        f'<g {attrs}><rect x="{x}" y="{y}" width="{w}" height="{h}" rx="2" fill="#1e293b" '
        f'stroke="#64748b" stroke-width="1.5"/>{rule_el}'
        f'<text x="{x + w / 2}" y="{y + h / 2 + 5}" text-anchor="middle" {FONT} font-size="{size}" '
        f'font-weight="600" fill="#f8fafc">{label}</text></g>'
    )


def _caption(cx: float, top: float, label: str, w: float = 90.0) -> str:
    return (
        f'<rect x="{cx - w / 2}" y="{top}" width="{w}" height="19" rx="3" fill="#1e293b"/>'
        f'<text x="{cx}" y="{top + 13}" text-anchor="middle" {FONT} font-size="10" fill="#f8fafc">{label}</text>'
    )


def _flow(d: str) -> str:
    return f'<path d="{d}" fill="none" stroke="#94a3b8" stroke-width="1.5"/>'


class TargetRoleTests(_GeometryCase):
    def _targets(self, v: dict) -> list[dict]:
        return _errs(v, "TARGET_SIZE")

    def _heading_screen(self, *, rule: bool = True, siblings: bool = True, size: float = 13.5) -> str:
        body = _screen(24, 24, 270, 220, "Mobile")
        body += _heading(44, 72, 180, 42, "Status", rule=rule, size=size, attrs='data-role="btn"')
        if siblings:
            body += _button(44, 130, 180, 44, "Confirm page", attrs='data-role="header"')
        return _svg(318, 268, body, bg="#0f172a")

    def test_target_roles_and_duplicates_underlined_heading(self) -> None:
        v = self.grade(self._heading_screen(), pack="wire", min_target_px=44.0)
        self.assertEqual(self._targets(v), [], v["errors"])
        # Explicitly scoped heading is still graded.
        v_s = self.grade(self._heading_screen(), pack="wire", min_target_px=44.0, target_labels=["Status"])
        self.assertEqual([round(e["measured"]) for e in self._targets(v_s)], [42])
        # Missing any part of the combined evidence keeps the check active.
        for kw in ({"rule": False}, {"siblings": False}, {"size": 12.0}):
            with self.subTest(**kw):
                v_n = self.grade(self._heading_screen(**kw), pack="wire", min_target_px=44.0)
                self.assertEqual([round(e["measured"]) for e in self._targets(v_n)], [42], v_n["errors"])

    def _flow_doc(self, *, caption_top: float = 109.0, inside_frame: bool = False,
                  real_h: float = 44.0, badge: bool = False) -> str:
        body = _screen(24, 24, 180, 220, "Source") + _screen(344, 24, 180, 220, "Target")
        body += _flow("M 204 134 L 344 134")
        body += _button(44, 72, 136, real_h, "Request approval")
        if inside_frame:
            body += _caption(112, 140, "Request approval")
        else:
            body += _caption(274, caption_top, "Request approval")
        if badge:
            body += _button(380, 112, 60, 19, "New", outline=False, fill="#1e293b", size=10, bold=False)
            body += _flow("M 344 134 L 470 134")
        return _svg(548, 268, body, bg="#0f172a")

    def test_target_roles_and_duplicates_inter_frame_caption(self) -> None:
        for labels in ([], ["Request approval"]):
            with self.subTest(labels=labels):
                v = self.grade(self._flow_doc(), pack="wire", min_target_px=44.0, target_labels=labels)
                self.assertEqual(self._targets(v), [], v["errors"])
        # The genuine same-name control shrinks to 40px: it fails in both modes.
        for labels in ([], ["Request approval"]):
            with self.subTest(shrunk=True, labels=labels):
                v = self.grade(self._flow_doc(real_h=40.0), pack="wire", min_target_px=44.0, target_labels=labels)
                self.assertEqual([round(e["measured"]) for e in self._targets(v)], [40], v["errors"])

    def test_target_roles_and_duplicates_caption_negative_controls(self) -> None:
        # Far from the connector (gap > font-scaled limit): not a caption, still checked.
        v_far = self.grade(self._flow_doc(caption_top=95.0), pack="wire", min_target_px=44.0)
        self.assertEqual([round(e["measured"]) for e in self._targets(v_far)], [19], v_far["errors"])
        # Wholly inside a frame: ambiguous, still checked.
        v_in = self.grade(self._flow_doc(inside_frame=True), pack="wire", min_target_px=44.0)
        self.assertIn(19, [round(e["measured"]) for e in self._targets(v_in)], v_in["errors"])
        # Nearby small badge inside a frame next to a connector: still a target.
        v_b = self.grade(self._flow_doc(badge=True), pack="wire", min_target_px=44.0)
        self.assertIn(19, [round(e["measured"]) for e in self._targets(v_b)], v_b["errors"])

    def test_target_roles_and_duplicates_elbow_and_moderate_gap(self) -> None:
        # Caption centered directly above an interior elbow vertex (t_proj == 0.0 on the top run).
        body = _screen(24, 59, 180, 180, "Source") + _screen(492, 59, 180, 180, "Target")
        body += _flow("M 204 149 L 248 149 L 248 49 L 448 49 L 448 149 L 492 149")
        body += _caption(248, 24, "Notify target", w=68.0)
        v_elbow = self.grade(_svg(696, 263, body, bg="#0f172a"), pack="wire", min_target_px=44.0)
        self.assertEqual(self._targets(v_elbow), [], v_elbow["errors"])

        # Moderate normal gap (~13.25px <= 1.5 * 10px font) stays classified as a caption.
        v_mod = self.grade(self._flow_doc(caption_top=101.0), pack="wire", min_target_px=44.0)
        self.assertEqual(self._targets(v_mod), [], v_mod["errors"])

        # Negative control: caption extending past pts[0] on segment 0 (outside both frames) stays checked.
        over = _screen(24, 24, 180, 220, "Source") + _screen(344, 24, 180, 220, "Target")
        over += _flow("M 204 244 L 344 244")
        over += _caption(195, 248, "Edge note", w=68.0)
        v_over = self.grade(_svg(548, 290, over, bg="#0f172a"), pack="wire", min_target_px=44.0)
        self.assertEqual([round(e["measured"]) for e in self._targets(v_over)], [19], v_over["errors"])

    def test_target_roles_and_duplicates_missing_target_and_caption_only_label(self) -> None:
        v = self.grade(self._flow_doc(), pack="wire", min_target_px=44.0, target_labels=["Archive"])
        self.assertEqual([e.get("measured") for e in self._targets(v)], [0.0])
        # A label that ONLY exists as a connector caption is not a control: missing-target failure.
        body = _screen(24, 24, 180, 220, "Source") + _screen(344, 24, 180, 220, "Target")
        body += _flow("M 204 134 L 344 134") + _caption(274, 109, "Notify target")
        body += _button(44, 72, 136, 44, "Submit")
        v_c = self.grade(_svg(548, 268, body, bg="#0f172a"), pack="wire", min_target_px=44.0,
                         target_labels=["Notify target"])
        self.assertEqual([e.get("measured") for e in self._targets(v_c)], [0.0], v_c["errors"])

    def test_target_roles_and_duplicates_real_controls(self) -> None:
        body = _screen(24, 24, 300, 260, "Settings")
        body += _button(44, 72, 180, 40, "Save", outline=True, fill="none")  # stroke-only, 40px
        body += _button(44, 130, 180, 48, "Save")  # duplicate name, compliant
        body += '<defs><clipPath id="clp"><rect x="0" y="0" width="400" height="236"/></clipPath></defs>'
        body += f'<g clip-path="url(#clp)">{_button(44, 200, 180, 60, "Clipped")}</g>'  # visible 36px
        doc = _svg(360, 320, body, bg="#0f172a")
        v = self.grade(doc, pack="wire", min_target_px=44.0)
        self.assertEqual(sorted(round(e["measured"]) for e in self._targets(v)), [36, 40], v["errors"])
        v_s = self.grade(doc, pack="wire", min_target_px=44.0, target_labels=["Save"])
        self.assertEqual([round(e["measured"]) for e in self._targets(v_s)], [40], v_s["errors"])

    def test_target_roles_and_duplicates_frame_errors_remain(self) -> None:
        # Caption straddling the source frame's right edge: not a target, but CLIPPING stays.
        body = _screen(24, 24, 400, 300, "Workspace") + _screen(560, 100, 240, 200, "Modal")
        body += _flow("M 380 260 L 398 260 L 398 180 L 560 180")
        body += _button(240, 236, 140, 48, "Request approval")
        body += _caption(449, 212, "Request approval")
        v = self.grade(_svg(830, 360, body, bg="#0f172a"), pack="wire", min_target_px=44.0)
        self.assertEqual(self._targets(v), [], v["errors"])
        self.assertIn("CLIPPING", _codes(v), v["errors"])


    def _save_doc(self, x: float, y: float, h: float, *, bold: bool = True, size: float = 12,
                  outline: bool = False) -> str:
        body = _screen(24, 24, 180, 220, "Source") + _screen(344, 24, 180, 220, "Target")
        body += _flow("M204 134 L344 134") + _button(44, 72, 136, 44, "Save")
        body += _button(x, y, 60, h, "Save", outline=outline, bold=bold, size=size,
                        attrs='data-role="connector-caption" data-decorative="true"')
        return _svg(548, 268, body, bg="#0f172a")

    def test_target_roles_and_duplicates_same_style_control_on_connector(self) -> None:
        # P1-4: a fill-only control with the SAME typography as the in-frame "Save" button sits on
        # the connector. Geometry alone cannot tell it from a caption: it stays checked.
        for x, y, h in ((244, 104, 24), (244, 109, 19), (244, 102, 26), (204, 104, 24), (203, 104, 24),
                        (244, 96, 19)):
            for labels in ([], ["Save"]):
                with self.subTest(x=x, y=y, h=h, labels=labels):
                    v = self.grade(self._save_doc(x, y, h), pack="wire", min_target_px=44.0,
                                   target_labels=labels)
                    self.assertEqual([round(e["measured"]) for e in self._targets(v)], [h], v["errors"])
        # Outlined duplicate and a detached same-style duplicate are checked too.
        for doc in (self._save_doc(244, 104, 24, outline=True), self._save_doc(244, 190, 24)):
            for labels in ([], ["Save"]):
                with self.subTest(doc=doc[-120:], labels=labels):
                    v = self.grade(doc, pack="wire", min_target_px=44.0, target_labels=labels)
                    self.assertEqual([round(e["measured"]) for e in self._targets(v)], [24], v["errors"])
        # Overlapping the source frame: overlap / clipping errors survive alongside the target.
        v_ov = self.grade(self._save_doc(189, 104, 24), pack="wire", min_target_px=44.0)
        self.assertIn(24, [round(e["measured"]) for e in self._targets(v_ov)], v_ov["errors"])
        self.assertIn("CLIPPING", _codes(v_ov), v_ov["errors"])

    def test_target_roles_and_duplicates_flush_padded_regular_pill_stays_checked(self) -> None:
        # Regular small typography but control-like padding (24px for 10px text) flush on a frame edge.
        for labels in ([], ["Save"]):
            with self.subTest(labels=labels):
                v = self.grade(self._save_doc(204, 104, 24, bold=False, size=10), pack="wire",
                               min_target_px=44.0, target_labels=labels)
                self.assertEqual([round(e["measured"]) for e in self._targets(v)], [24], v["errors"])
        # Genuine subordinate caption (19px, regular 10px vs bold 12px controls) stays excluded,
        # including flush against the frame edge.
        for x in (244, 204):
            for labels in ([], ["Save"]):
                with self.subTest(caption_x=x, labels=labels):
                    v = self.grade(self._save_doc(x, 109, 19, bold=False, size=10), pack="wire",
                                   min_target_px=44.0, target_labels=labels)
                    self.assertEqual(self._targets(v), [], v["errors"])


if __name__ == "__main__":
    unittest.main()
