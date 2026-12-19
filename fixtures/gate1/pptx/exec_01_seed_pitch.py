#!/usr/bin/env python3
"""Matched `python-pptx` generator for Gate 1 task `exec_01_seed_pitch`."""

import sys
from pathlib import Path
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Pt

TASK = {'id': 'exec_01_seed_pitch',
 'category': 'Executive / Pitch Slides (16:9)',
 'format': 'deck-16x9',
 'theme': 'slate-light',
 'min_pages': 6,
 'min_font_pt': 11.0,
 'prompt': 'Create a 6-slide 16:9 seed pitch deck covering thesis, closed-world linter solution, '
           'Frame-tree architecture, traction metrics, competitive comparison table, and funding '
           'ask.',
 'required_terms': ['Deterministic', 'Typst', 'Runway', 'Gate'],
 'slides': [{'kind': 'section',
             'title': 'Sculta Synthesis Suite',
             'subtitle': 'Closed-world deterministic authoring for autonomous coding agents'},
            {'kind': 'cols_metrics',
             'kicker': 'Problem',
             'title': 'Why Agent Documents Fail Today',
             'card_title': 'Open-World Coordinator Tax',
             'card_body': 'Coding agents waste 10+ turns and thousands of tokens guessing slide '
                          'bounds in python-pptx and spawning heavy browser instances per edit.',
             'metrics': [('22%', 'Overflow defect rate'), ('1.6s', 'Chrome cold-start cost')],
             'callout': ('warn', 'Blind layout loops drive silent clipping and broken contrast.')},
            {'kind': 'cols_figure',
             'kicker': 'Solution',
             'title': 'Deterministic Typst Frame Linter',
             'card_title': 'Zero-ML Geometric Inspection',
             'card_body': 'Compiles native Typst ASTs in memory and inspects resolved axis-aligned '
                          'boxes before pixel rasterization.',
             'asset': 'arch_pipeline.svg',
             'caption': 'Closed-world Typst host and Frame-tree check flow'},
            {'kind': 'table',
             'kicker': 'Traction',
             'title': 'Gate 1 Benchmarks & KPIs',
             'headers': ['Benchmark Metric', 'Legacy Baseline', 'Sculta-Doc'],
             'rows': [['Warm compile + proof', '780 ms', '< 15 ms'],
                      ['Structural oracle pass', '72%', '100%'],
                      ['MCP tool schema footprint', '3,200 tok', '591 tok']],
             'callout': ('success',
                         'Gate 1 establishes >50x latency advantage over headless Chrome.')},
            {'kind': 'comparison',
             'kicker': 'Moat',
             'title': 'Closed-World Protocol vs Ad-Hoc Scripts',
             'left_title': 'Ad-Hoc Generators',
             'left_body': 'No atomic rollback, host-dependent system fonts, and unverified '
                          'CSS/OpenXML box wrapping.',
             'right_title': 'Sculta Protocol',
             'right_body': '4-tool MCP schema, CoW rollback on exit code 3, bundled OFL fonts, and '
                           '.sculta-lock.json guarantees.'},
            {'kind': 'cols_metrics',
             'kicker': 'Ask',
             'title': 'Seed Milestone & Gate 2 Unlock',
             'card_title': '18-Month Execution Plan',
             'card_body': 'Stage 1 ships Sculta-Core and Sculta-Doc with 24 months of Runway to '
                          'complete Stage 2 Sculta-2D vector routing.',
             'metrics': ['$1.8M', 'Seed Round', '24 mo', 'Target Runway'],
             'callout': ('info',
                         'Next funding Gate unlocks orthogonal routing and PCB keepouts.')}]}
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
THEME = {'bg': '#f8fafc',
 'surface': '#ffffff',
 'border': '#cbd5e1',
 'ink': '#0f172a',
 'muted': '#475569',
 'accent': '#1d4ed8',
 'accent_soft': '#eff6ff'}


def rgb(hex_str: str) -> RGBColor:
    h = hex_str.lstrip("#")
    return RGBColor(int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16))


def set_bg(slide) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = rgb(THEME["bg"])


def add_box(slide, x_pt, y_pt, w_pt, h_pt, title=None, body="", fill_hex=None, font_pt=12.0, fg_hex=None, accent=False):
    shape = slide.shapes.add_shape(1, Pt(x_pt), Pt(y_pt), Pt(w_pt), Pt(h_pt))
    if fill_hex:
        shape.fill.solid()
        shape.fill.fore_color.rgb = rgb(fill_hex)
    else:
        shape.fill.background()
    shape.line.color.rgb = rgb(THEME["border"])
    shape.line.width = Pt(0.75)
    tf = shape.text_frame
    tf.word_wrap = True
    tf.margin_left = Pt(10)
    tf.margin_right = Pt(10)
    tf.margin_top = Pt(8)
    tf.margin_bottom = Pt(8)
    first = True
    if title:
        p = tf.paragraphs[0]
        r = p.add_run()
        r.text = title
        r.font.size = Pt(max(font_pt + 2.0, 22.0 if accent else 13.0))
        r.font.bold = True
        r.font.color.rgb = rgb(THEME["accent"] if accent else (fg_hex or THEME["ink"]))
        first = False
    if body:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        r = p.add_run()
        r.text = body
        r.font.size = Pt(font_pt)
        r.font.color.rgb = rgb(fg_hex or THEME["ink"])


def add_header(slide, title, kicker=None, w_pt=960.0):
    y = 36.0
    if kicker:
        tb = slide.shapes.add_textbox(Pt(36), Pt(y), Pt(w_pt - 72), Pt(20))
        p = tb.text_frame.paragraphs[0]
        r = p.add_run()
        r.text = kicker.upper()
        r.font.size = Pt(11)
        r.font.bold = True
        r.font.color.rgb = rgb(THEME["accent"])
        y += 22.0
    tb = slide.shapes.add_textbox(Pt(36), Pt(y), Pt(w_pt - 72), Pt(36))
    p = tb.text_frame.paragraphs[0]
    r = p.add_run()
    r.text = title
    r.font.size = Pt(22)
    r.font.bold = True
    r.font.color.rgb = rgb(THEME["ink"])
    return y + 46.0


def add_table(slide, x_pt, y_pt, w_pt, h_pt, headers, rows, font_pt):
    tbl_shape = slide.shapes.add_table(len(rows) + 1, len(headers), Pt(x_pt), Pt(y_pt), Pt(w_pt), Pt(h_pt))
    tbl = tbl_shape.table
    for ci, h in enumerate(headers):
        cell = tbl.cell(0, ci)
        cell.fill.solid()
        cell.fill.fore_color.rgb = rgb(THEME["accent_soft"])
        p = cell.text_frame.paragraphs[0]
        r = p.add_run()
        r.text = h
        r.font.size = Pt(font_pt)
        r.font.bold = True
        r.font.color.rgb = rgb(THEME["ink"])
    for ri, row in enumerate(rows):
        row_bg = THEME["surface"] if ri % 2 == 0 else THEME["bg"]
        for ci, val in enumerate(row):
            cell = tbl.cell(ri + 1, ci)
            cell.fill.solid()
            cell.fill.fore_color.rgb = rgb(row_bg)
            p = cell.text_frame.paragraphs[0]
            r = p.add_run()
            r.text = val
            r.font.size = Pt(font_pt)
            r.font.color.rgb = rgb(THEME["ink"])


def main(out_path: str) -> None:
    prs = Presentation()
    prs.slide_width = Pt(960.0)
    prs.slide_height = Pt(540.0)
    blank = prs.slide_layouts[6]
    min_pt = float(TASK["min_font_pt"])
    w_pt = 960.0
    h_pt = 540.0
    usable_w = w_pt - 72.0

    if "slides" in TASK:
        for s in TASK["slides"]:
            sl = prs.slides.add_slide(blank)
            set_bg(sl)
            kind = s["kind"]
            if kind == "section":
                add_box(sl, 52, h_pt * 0.34, usable_w - 32, 130, title=s["title"], body=s["subtitle"], fill_hex=THEME["surface"], font_pt=14.0)
                continue
            y0 = add_header(sl, s["title"], s.get("kicker"), w_pt=w_pt)
            avail_h = h_pt - y0 - 36.0
            if kind == "cols_metrics":
                left_w = usable_w * 0.54
                right_x = 36.0 + left_w + 18.0
                right_w = usable_w - left_w - 18.0
                add_box(sl, 36, y0, left_w, avail_h * 0.58, title=s["card_title"], body=s["card_body"], fill_hex=THEME["surface"], font_pt=min_pt)
                add_box(sl, 36, y0 + avail_h * 0.64, left_w, avail_h * 0.32, body=s["callout"][1], fill_hex=THEME["accent_soft"], font_pt=min_pt)
                pairs = list(zip(s["metrics"][0::2], s["metrics"][1::2])) if isinstance(s["metrics"][0], str) else s["metrics"]
                mh = (avail_h - 12.0 * (len(pairs) - 1)) / len(pairs)
                for idx, (mv, ml) in enumerate(pairs):
                    add_box(sl, right_x, y0 + idx * (mh + 12.0), right_w, mh, title=mv, body=ml, fill_hex=THEME["surface"], font_pt=min_pt, accent=True)
            elif kind == "cols_figure":
                left_w = usable_w * 0.56
                right_x = 36.0 + left_w + 18.0
                right_w = usable_w - left_w - 18.0
                asset_name = s["asset"]
                if TASK["theme"].endswith("-dark") and asset_name.endswith(".svg") and not asset_name.endswith("_dark.svg"):
                    asset_name = asset_name[:-4] + "_dark.svg"
                png_name = asset_name.replace(".svg", ".png")
                img_h = min(avail_h - 40.0, left_w * 270.0 / 480.0)
                img_w = img_h * 480.0 / 270.0
                sl.shapes.add_picture(str(ASSETS_DIR / png_name), Pt(36), Pt(y0), width=Pt(img_w), height=Pt(img_h))
                add_box(sl, 36, y0 + img_h + 8.0, left_w, 30, body=s["caption"], fill_hex=THEME["bg"], font_pt=min_pt)
                add_box(sl, right_x, y0, right_w, avail_h * 0.60, title=s["card_title"], body=s["card_body"], fill_hex=THEME["surface"], font_pt=min_pt)
            elif kind == "table":
                th = avail_h * 0.62
                add_table(sl, 36, y0, usable_w, th, s["headers"], s["rows"], min_pt)
                add_box(sl, 36, y0 + th + 16.0, usable_w, avail_h - th - 16.0, body=s["callout"][1], fill_hex=THEME["accent_soft"], font_pt=min_pt)
            elif kind == "comparison":
                col_w = (usable_w - 16.0) / 2.0
                add_box(sl, 36, y0, col_w, avail_h * 0.65, title=s["left_title"], body=s["left_body"], fill_hex=THEME["surface"], font_pt=min_pt)
                add_box(sl, 36 + col_w + 16.0, y0, col_w, avail_h * 0.65, title=s["right_title"], body=s["right_body"], fill_hex=THEME["surface"], font_pt=min_pt)
            elif kind == "cols_table":
                left_w = usable_w * 0.56
                right_x = 36.0 + left_w + 18.0
                right_w = usable_w - left_w - 18.0
                add_table(sl, 36, y0, left_w, avail_h * 0.60, s["headers"], s["rows"], min_pt)
                add_box(sl, 36, y0 + avail_h * 0.66, left_w, avail_h * 0.28, body=s["callout"][1], fill_hex=THEME["accent_soft"], font_pt=min_pt)
                mh = (avail_h - 12.0) / 2.0
                for idx, (mv, ml) in enumerate(s["metrics"]):
                    add_box(sl, right_x, y0 + idx * (mh + 12.0), right_w, mh, title=mv, body=ml, fill_hex=THEME["surface"], font_pt=min_pt, accent=True)
    elif "sections" in TASK:
        for sec in TASK["sections"]:
            sl = prs.slides.add_slide(blank)
            set_bg(sl)
            y0 = add_header(sl, sec["heading"], w_pt=w_pt)
            add_box(sl, 36, y0, usable_w, 82, body=sec["summary"], fill_hex=THEME["bg"], font_pt=10.5)
            y1 = y0 + 94.0
            cards = sec["cards"]
            if len(cards) == 2:
                cw = (usable_w - 14.0) / 2.0
                add_box(sl, 36, y1, cw, 165, title=cards[0][0], body=cards[0][1], fill_hex=THEME["surface"], font_pt=min_pt)
                add_box(sl, 36 + cw + 14.0, y1, cw, 165, title=cards[1][0], body=cards[1][1], fill_hex=THEME["surface"], font_pt=min_pt)
            else:
                cw = usable_w * 0.44
                add_box(sl, 36, y1, cw, 165, title=cards[0][0], body=cards[0][1], fill_hex=THEME["surface"], font_pt=min_pt)
                png_name = sec["asset"].replace(".svg", ".png")
                sl.shapes.add_picture(str(ASSETS_DIR / png_name), Pt(36 + cw + 16), Pt(y1), width=Pt(260), height=Pt(146))
            y2 = y1 + 180.0
            add_table(sl, 36, y2, usable_w, 200, sec["table_headers"], sec["table_rows"], min_pt)
            add_box(sl, 36, y2 + 216.0, usable_w, 72, body=sec["callout"][1], fill_hex=THEME["accent_soft"], font_pt=min_pt)
    elif TASK.get("poster_a1"):
        sl = prs.slides.add_slide(blank)
        set_bg(sl)
        add_box(sl, 36, 36, usable_w, 160, title="Closed-World Frame-Tree Verification for Agent Synthesis", body="Research Poster (A1 Sheet) — Deterministic Typst Compilation + External Oracle Proof", fill_hex=THEME["surface"], font_pt=18.0)
        cw = (usable_w - 56.0) / 3.0
        add_box(sl, 36, 230, cw, 460, title="1. Abstract", body="Large language models burn tokens fixing layout collisions via visual retry loops. Deterministic geometry checks execute before PNG export.", fill_hex=THEME["surface"], font_pt=16.0)
        add_box(sl, 36, 720, cw, 220, title="50x+", body="Compile + proof speedup vs Chromium", fill_hex=THEME["surface"], font_pt=16.0, accent=True)
        add_box(sl, 36, 970, cw, 180, body="Every exported artifact passes an independent oracle check.", fill_hex=THEME["accent_soft"], font_pt=16.0)
        c2 = 36 + cw + 28
        add_box(sl, c2, 230, cw, 260, title="2. Methodology", body="Seven deterministic checks flatten transforms cleanly.", fill_hex=THEME["surface"], font_pt=16.0)
        sl.shapes.add_picture(str(ASSETS_DIR / "latency_chart.png"), Pt(c2), Pt(520), width=Pt(460), height=Pt(258))
        sl.shapes.add_picture(str(ASSETS_DIR / "arch_pipeline.png"), Pt(c2), Pt(810), width=Pt(460), height=Pt(258))
        c3 = 36 + 2 * (cw + 28)
        add_box(sl, c3, 230, cw, 340, title="3. Conclusion & Results", body="Conclusion: A1 Poster legibility and deterministic lockfiles achieve 100% independent oracle pass.", fill_hex=THEME["surface"], font_pt=16.0)
        add_table(sl, c3, 600, cw, 360, ["Suite Tier", "Median Latency", "Oracle Pass"], [["Executive Decks", "14 ms", "100%"], ["Data & SVG Reports", "18 ms", "100%"], ["Briefs & A1 Posters", "21 ms", "100%"]], 16.0)
        add_box(sl, c3, 990, cw, 160, body="A1 poster typography enforced cleanly above 14pt floor.", fill_hex=THEME["accent_soft"], font_pt=16.0)
    elif TASK.get("onepager_kind") == "cheatsheet":
        sl = prs.slides.add_slide(blank)
        set_bg(sl)
        y0 = add_header(sl, "Sculta-Doc Developer Cheatsheet", w_pt=w_pt)
        cw = (usable_w - 14.0) / 2.0
        add_box(sl, 36, y0, cw, 160, title="Core Primitives", body="Configure via doc-setup(format, theme, min_font). Supports slate-dark and slate-light.", fill_hex=THEME["surface"], font_pt=min_pt)
        add_table(sl, 36, y0 + 176, cw, 220, ["Primitive", "Role"], [["slide / section-page", "16:9 / 4:3 frames"], ["cols / grid / stack", "Multi-column / row flow"], ["figure-ref", "Sidecar-verified assets"]], min_pt)
        sl.shapes.add_picture(str(ASSETS_DIR / "arch_pipeline.png"), Pt(36 + cw + 14), Pt(y0), width=Pt(240), height=Pt(135))
        add_box(sl, 36 + cw + 14, y0 + 160, cw, 120, body="Verify all outputs cleanly with sculta-doc eval.", fill_hex=THEME["accent_soft"], font_pt=min_pt)
    elif TASK.get("onepager_kind") == "kpi_wall":
        sl = prs.slides.add_slide(blank)
        set_bg(sl)
        y0 = add_header(sl, "Production Telemetry Wall", "Operations", w_pt=w_pt)
        cw = (usable_w - 28.0) / 3.0
        for i, (mv, ml) in enumerate([("99.98%", "Cluster Uptime"), ("18,400/s", "Peak Throughput"), ("12.4 ms", "Eval p50 Latency")]):
            add_box(sl, 36 + i * (cw + 14), y0, cw, 110, title=mv, body=ml, fill_hex=THEME["surface"], font_pt=min_pt, accent=True)
        add_table(sl, 36, y0 + 126, usable_w, 190, ["Subsystem", "Latency p95", "Errors (24h)", "Status"], [["Typst Host", "24 ms", "0", "Nominal"], ["Frame Linter", "3 ms", "0", "Nominal"], ["Sidecar Emitter", "2 ms", "0", "Nominal"]], min_pt)
        add_box(sl, 36, y0 + 332, usable_w, 72, body="Zero critical Errors reported across all regional workers.", fill_hex=THEME["accent_soft"], font_pt=min_pt)
    elif TASK.get("onepager_kind") == "release_final":
        sl = prs.slides.add_slide(blank)
        set_bg(sl)
        y0 = add_header(sl, "Sculta-Doc Release Attestation v1.0.0", w_pt=w_pt)
        add_box(sl, 36, y0, usable_w, 70, body="Finalized milestone 1.0.0 pinned to immutable UTC date 2026-12-17.", fill_hex=THEME["accent_soft"], font_pt=min_pt)
        cw = (usable_w - 16.0) / 2.0
        add_box(sl, 36, y0 + 86, cw, 150, title="Source & Assets", body="Primary .typ specifications and local figures are hashed into .sculta-lock.json.", fill_hex=THEME["surface"], font_pt=min_pt)
        add_box(sl, 36 + cw + 16, y0 + 86, cw, 150, title="Lockfile Determinism", body="Rebuilding locked Release 1.0.0 yields bit-identical deliverables.", fill_hex=THEME["surface"], font_pt=min_pt)
        add_table(sl, 36, y0 + 252, usable_w, 200, ["Artifact", "Contract", "State"], [["Release Binary", "45 MB static fonts", "Verified"], ["Attestation Lock", "version=1.0.0 date=2026-12-17", "Locked"], ["External Oracle", "Poppler bbox + pixel", "Passing"]], min_pt)

    prs.save(out_path)


if __name__ == "__main__":
    main(sys.argv[1])
