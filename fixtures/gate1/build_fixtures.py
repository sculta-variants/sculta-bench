#!/usr/bin/env python3
"""Deterministic generator for the 20-task Gate 1 benchmark suite and matched fixtures.

Generates:
- `fixtures/gate1/assets/*.svg`, `*.png`, `*.svg.sculta-meta.json`
- `fixtures/gate1/sculta/assets/*.svg`, `*.png`, `*.svg.sculta-meta.json`
- `fixtures/gate1/sculta/<id>.typ`
- `fixtures/gate1/html/<id>.html`
- `fixtures/gate1/pptx/<id>.py`
- `suites/gate1_doc_20.json`
"""

from __future__ import annotations

import hashlib
import html
import json
import pprint
import shutil
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
FIXTURES = ROOT / "fixtures" / "gate1"
ASSETS_DIR = FIXTURES / "assets"
SCULTA_DIR = FIXTURES / "sculta"
SCULTA_ASSETS_DIR = SCULTA_DIR / "assets"
HTML_DIR = FIXTURES / "html"
PPTX_DIR = FIXTURES / "pptx"
SUITE_PATH = ROOT / "suites" / "gate1_doc_20.json"


def _encode_png(width: int, height: int, rgb: bytearray) -> bytes:
    raw = bytearray()
    row_bytes = width * 3
    for y in range(height):
        raw.append(0)
        start = y * row_bytes
        raw.extend(rgb[start : start + row_bytes])

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + chunk(b"IEND", b"")
    )


def _draw_rect(
    buf: bytearray,
    w: int,
    h: int,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    color: tuple[int, int, int],
) -> None:
    cx0, cx1 = max(0, x0), min(w, x1)
    cy0, cy1 = max(0, y0), min(h, y1)
    r, g, b = color
    for y in range(cy0, cy1):
        base = y * w * 3
        for x in range(cx0, cx1):
            off = base + x * 3
            buf[off] = r
            buf[off + 1] = g
            buf[off + 2] = b


def _render_svg_to_png(svg_path: Path, png_path: Path, fallback_bytes: bytes) -> bytes:
    sculta_bin = ROOT.parent / "sculta-doc" / "target" / "release" / "sculta-doc"
    if not sculta_bin.is_file():
        return fallback_bytes
    import subprocess
    import tempfile

    typ = f'#set page(width: 480pt, height: 270pt, margin: 0pt)\n#image("{svg_path.name}", width: 100%, height: 100%)\n'
    with tempfile.NamedTemporaryFile(suffix=".png", dir=svg_path.parent, delete=False) as tf:
        tmp_png = Path(tf.name)
    try:
        res = subprocess.run(
            [
                str(sculta_bin),
                "eval",
                "-",
                "--no-lint",
                "--no-strict",
                "--root",
                str(svg_path.parent),
                "--out",
                str(tmp_png),
                "--size",
                "960",
            ],
            input=typ.encode("utf-8"),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        sidecar_tmp = Path(f"{tmp_png}.sculta-meta.json")
        if sidecar_tmp.exists():
            sidecar_tmp.unlink()
        if res.returncode == 0 and tmp_png.is_file() and tmp_png.stat().st_size > 0:
            return tmp_png.read_bytes()
    finally:
        if tmp_png.exists():
            tmp_png.unlink()
    return fallback_bytes


def _asset_for_theme(asset_name: str, theme: str) -> str:
    if theme.endswith("-dark") and asset_name.endswith(".svg") and not asset_name.endswith("_dark.svg"):
        return asset_name[:-4] + "_dark.svg"
    return asset_name


def _generate_assets() -> None:
    for d in (ASSETS_DIR, SCULTA_ASSETS_DIR):
        d.mkdir(parents=True, exist_ok=True)

    def build_latency_svg(dark: bool) -> str:
        bg = "#1e293b" if dark else "#ffffff"
        border = "#334155" if dark else "#cbd5e1"
        title_col = "#f8fafc" if dark else "#0f172a"
        muted = "#cbd5e1" if dark else "#475569"
        grid_col = "#334155" if dark else "#e2e8f0"
        axis_col = "#64748b" if dark else "#94a3b8"
        b1 = "#38bdf8" if dark else "#1d4ed8"
        b2 = "#94a3b8" if dark else "#64748b"
        b3 = "#f87171" if dark else "#0f172a"
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270" viewBox="0 0 480 270" font-family="IBM Plex Sans, Helvetica, sans-serif">
  <rect width="480" height="270" rx="8" fill="{bg}" stroke="{border}" stroke-width="1.5"/>
  <text x="24" y="32" font-size="18" font-weight="700" fill="{title_col}">Compile + Proof Latency (ms)</text>
  <line x1="64" y1="212" x2="452" y2="212" stroke="{axis_col}" stroke-width="1.5"/>
  <line x1="64" y1="162" x2="452" y2="162" stroke="{grid_col}" stroke-width="1"/>
  <line x1="64" y1="112" x2="452" y2="112" stroke="{grid_col}" stroke-width="1"/>
  <line x1="64" y1="62" x2="452" y2="62" stroke="{grid_col}" stroke-width="1"/>
  <text x="56" y="218" text-anchor="end" font-size="15" fill="{muted}">0</text>
  <text x="56" y="168" text-anchor="end" font-size="15" fill="{muted}">300</text>
  <text x="56" y="118" text-anchor="end" font-size="15" fill="{muted}">600</text>
  <text x="56" y="68" text-anchor="end" font-size="15" fill="{muted}">900</text>
  <rect x="92" y="204" width="90" height="8" rx="3" fill="{b1}"/>
  <text x="137" y="194" text-anchor="middle" font-size="16" font-weight="700" fill="{b1}">4.2 ms</text>
  <text x="137" y="242" text-anchor="middle" font-size="15" font-weight="700" fill="{title_col}">Sculta-Doc</text>
  <rect x="214" y="193" width="90" height="19" rx="3" fill="{b2}"/>
  <text x="259" y="183" text-anchor="middle" font-size="16" font-weight="700" fill="{title_col}">113 ms</text>
  <text x="259" y="242" text-anchor="middle" font-size="15" font-weight="700" fill="{title_col}">PPTX</text>
  <rect x="336" y="62" width="90" height="150" rx="3" fill="{b3}"/>
  <text x="381" y="54" text-anchor="middle" font-size="16" font-weight="700" fill="{b3}">899 ms</text>
  <text x="381" y="242" text-anchor="middle" font-size="15" font-weight="700" fill="{title_col}">Chrome</text>
</svg>
"""

    def build_arch_svg(dark: bool) -> str:
        bg = "#1e293b" if dark else "#ffffff"
        border = "#334155" if dark else "#cbd5e1"
        title_col = "#f8fafc" if dark else "#0f172a"
        muted = "#cbd5e1" if dark else "#475569"
        box_a = "#172a46" if dark else "#eff6ff"
        stroke_a = "#60a5fa" if dark else "#1d4ed8"
        box_b = "#0f172a" if dark else "#f1f5f9"
        stroke_b = "#94a3b8" if dark else "#0f172a"
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270" viewBox="0 0 480 270" font-family="IBM Plex Sans, Helvetica, sans-serif">
  <defs>
    <marker id="arr_{'d' if dark else 'l'}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="{stroke_b}"/>
    </marker>
    <marker id="arrb_{'d' if dark else 'l'}" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
      <path d="M 0 1 L 10 5 L 0 9 z" fill="{stroke_a}"/>
    </marker>
  </defs>
  <rect width="480" height="270" rx="8" fill="{bg}" stroke="{border}" stroke-width="1.5"/>
  <text x="24" y="32" font-size="18" font-weight="700" fill="{title_col}">Sculta-Doc Pipeline</text>
  <rect x="20" y="74" width="120" height="114" rx="8" fill="{box_a}" stroke="{stroke_a}" stroke-width="1.8"/>
  <text x="80" y="122" text-anchor="middle" font-size="17" font-weight="700" fill="{title_col}">Typst</text>
  <text x="80" y="148" text-anchor="middle" font-size="15" fill="{muted}">Host</text>
  <rect x="172" y="74" width="128" height="114" rx="8" fill="{box_a}" stroke="{stroke_a}" stroke-width="1.8"/>
  <text x="236" y="122" text-anchor="middle" font-size="17" font-weight="700" fill="{title_col}">Frame</text>
  <text x="236" y="148" text-anchor="middle" font-size="15" fill="{muted}">Linter</text>
  <rect x="332" y="54" width="128" height="72" rx="8" fill="{box_b}" stroke="{stroke_b}" stroke-width="1.6"/>
  <text x="396" y="86" text-anchor="middle" font-size="16" font-weight="700" fill="{title_col}">PDF / PNG</text>
  <text x="396" y="110" text-anchor="middle" font-size="15" fill="{muted}">Proof</text>
  <rect x="332" y="146" width="128" height="72" rx="8" fill="{box_b}" stroke="{stroke_b}" stroke-width="1.6"/>
  <text x="396" y="178" text-anchor="middle" font-size="16" font-weight="700" fill="{title_col}">Sidecar</text>
  <text x="396" y="202" text-anchor="middle" font-size="15" fill="{muted}">Meta JSON</text>
  <line x1="140" y1="131" x2="168" y2="131" stroke="{stroke_a}" stroke-width="2.4" marker-end="url(#arrb_{'d' if dark else 'l'})"/>
  <polyline points="300,131 316,131 316,90 328,90" fill="none" stroke="{stroke_b}" stroke-width="2.2" marker-end="url(#arr_{'d' if dark else 'l'})"/>
  <polyline points="300,131 316,131 316,182 328,182" fill="none" stroke="{stroke_b}" stroke-width="2.2" marker-end="url(#arr_{'d' if dark else 'l'})"/>
  <text x="240" y="248" text-anchor="middle" font-size="15" fill="{muted}">CoW Rollback (exit 3)</text>
</svg>
"""

    def build_metrics_svg(dark: bool) -> str:
        bg = "#1e293b" if dark else "#ffffff"
        border = "#334155" if dark else "#cbd5e1"
        title_col = "#f8fafc" if dark else "#0f172a"
        muted = "#cbd5e1" if dark else "#475569"
        track = "#0f172a" if dark else "#f1f5f9"
        c1 = "#60a5fa" if dark else "#1d4ed8"
        c2 = "#2dd4bf" if dark else "#0f766e"
        c3 = "#94a3b8" if dark else "#475569"
        return f"""<svg xmlns="http://www.w3.org/2000/svg" width="480" height="270" viewBox="0 0 480 270" font-family="IBM Plex Sans, Helvetica, sans-serif">
  <rect width="480" height="270" rx="8" fill="{bg}" stroke="{border}" stroke-width="1.5"/>
  <text x="24" y="34" font-size="18" font-weight="700" fill="{title_col}">Oracle Pass Rate (Gate 1)</text>
  <text x="24" y="76" font-size="16" font-weight="600" fill="{title_col}">Sculta-Doc</text>
  <text x="456" y="76" text-anchor="end" font-size="16" font-weight="700" fill="{c1}">95.8%</text>
  <rect x="24" y="84" width="432" height="24" rx="4" fill="{track}"/>
  <rect x="24" y="84" width="414" height="24" rx="4" fill="{c1}"/>
  <text x="24" y="140" font-size="16" font-weight="600" fill="{title_col}">Chrome PDF</text>
  <text x="456" y="140" text-anchor="end" font-size="16" font-weight="700" fill="{c2}">62.5%</text>
  <rect x="24" y="148" width="432" height="24" rx="4" fill="{track}"/>
  <rect x="24" y="148" width="270" height="24" rx="4" fill="{c2}"/>
  <text x="24" y="204" font-size="16" font-weight="600" fill="{title_col}">python-pptx</text>
  <text x="456" y="204" text-anchor="end" font-size="16" font-weight="700" fill="{muted}">25.0%</text>
  <rect x="24" y="212" width="432" height="24" rx="4" fill="{track}"/>
  <rect x="24" y="212" width="108" height="24" rx="4" fill="{c3}"/>
</svg>
"""

    def make_meta(name: str, svg_src: str, tool: str, anchors: dict, dark: bool) -> dict:
        return {
            "schema_version": "1.0",
            "producer": {
                "tool": tool,
                "version": "0.1.0",
                "source_sha256": hashlib.sha256(svg_src.encode()).hexdigest(),
            },
            "artifact_path": f"{name}.svg",
            "format": "svg",
            "units": "pt",
            "bounds": {"width": 480.0, "height": 270.0, "intrinsic_px": [960, 540]},
            "semantic_anchors": anchors,
            "palette_tokens": (
                {"background": "#1e293b", "primary_ink": "#f8fafc", "accent": "#60a5fa"}
                if dark
                else {"background": "#ffffff", "primary_ink": "#0f172a", "accent": "#1d4ed8"}
            ),
        }

    fallback_buf = bytearray([255, 255, 255] * (960 * 540))
    fallback_png = _encode_png(960, 540, fallback_buf)

    specs = [
        (
            "latency_chart",
            "sculta-viz",
            {
                "sculta_bar": {"bbox": [100.0, 206.0, 184.0, 214.0], "center": [142.0, 210.0]},
                "chrome_bar": {"bbox": [332.0, 64.0, 416.0, 214.0], "center": [374.0, 139.0]},
            },
            build_latency_svg,
        ),
        (
            "arch_pipeline",
            "sculta-2d",
            {
                "typst_host": {"bbox": [22.0, 88.0, 124.0, 182.0], "center": [73.0, 135.0]},
                "frame_linter": {"bbox": [156.0, 88.0, 280.0, 182.0], "center": [218.0, 135.0]},
            },
            build_arch_svg,
        ),
        (
            "metrics_bar",
            "sculta-viz",
            {
                "series_primary": {"bbox": [24.0, 80.0, 438.0, 106.0], "center": [231.0, 93.0]},
            },
            build_metrics_svg,
        ),
    ]

    for base_name, tool, anchors, builder in specs:
        for dark in (False, True):
            name = f"{base_name}_dark" if dark else base_name
            svg_src = builder(dark)
            meta = make_meta(name, svg_src, tool, anchors, dark)
            # Write SVG first into ASSETS_DIR so sculta-doc can rasterize it cleanly to 960x540 PNG.
            primary_svg = ASSETS_DIR / f"{name}.svg"
            primary_svg.write_text(svg_src, encoding="utf-8")
            png_bytes = _render_svg_to_png(primary_svg, ASSETS_DIR / f"{name}.png", fallback_png)
            for target_dir in (ASSETS_DIR, SCULTA_ASSETS_DIR):
                (target_dir / f"{name}.svg").write_text(svg_src, encoding="utf-8")
                (target_dir / f"{name}.png").write_bytes(png_bytes)
                (target_dir / f"{name}.svg.sculta-meta.json").write_text(
                    json.dumps(meta, indent=2) + "\n", encoding="utf-8"
                )


TASKS = [
    # --- Category 1: Executive / Pitch Slides (16:9) — 6 tasks ---
    {
        "id": "exec_01_seed_pitch",
        "category": "Executive / Pitch Slides (16:9)",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 6,
        "min_font_pt": 11.0,
        "prompt": "Create a 6-slide 16:9 seed pitch deck covering thesis, closed-world linter solution, Frame-tree architecture, traction metrics, competitive comparison table, and funding ask.",
        "required_terms": ["Deterministic", "Typst", "Runway", "Gate"],
        "slides": [
            {
                "kind": "section",
                "title": "Sculta Synthesis Suite",
                "subtitle": "Closed-world deterministic authoring for autonomous coding agents",
            },
            {
                "kind": "cols_metrics",
                "kicker": "Problem",
                "title": "Why Agent Documents Fail Today",
                "card_title": "Open-World Coordinator Tax",
                "card_body": "Coding agents waste 10+ turns and thousands of tokens guessing slide bounds in python-pptx and spawning heavy browser instances per edit.",
                "metrics": [("22%", "Overflow defect rate"), ("1.6s", "Chrome cold-start cost")],
                "callout": ("warn", "Blind layout loops drive silent clipping and broken contrast."),
            },
            {
                "kind": "cols_figure",
                "kicker": "Solution",
                "title": "Deterministic Typst Frame Linter",
                "card_title": "Zero-ML Geometric Inspection",
                "card_body": "Compiles native Typst ASTs in memory and inspects resolved axis-aligned boxes before pixel rasterization.",
                "asset": "arch_pipeline.svg",
                "caption": "Closed-world Typst host and Frame-tree check flow",
            },
            {
                "kind": "table",
                "kicker": "Traction",
                "title": "Gate 1 Benchmarks & KPIs",
                "headers": ["Benchmark Metric", "Legacy Baseline", "Sculta-Doc"],
                "rows": [
                    ["Warm compile + proof", "780 ms", "< 15 ms"],
                    ["Structural oracle pass", "72%", "100%"],
                    ["MCP tool schema footprint", "3,200 tok", "591 tok"],
                ],
                "callout": ("success", "Gate 1 establishes >50x latency advantage over headless Chrome."),
            },
            {
                "kind": "comparison",
                "kicker": "Moat",
                "title": "Closed-World Protocol vs Ad-Hoc Scripts",
                "left_title": "Ad-Hoc Generators",
                "left_body": "No atomic rollback, host-dependent system fonts, and unverified CSS/OpenXML box wrapping.",
                "right_title": "Sculta Protocol",
                "right_body": "4-tool MCP schema, CoW rollback on exit code 3, bundled OFL fonts, and .sculta-lock.json guarantees.",
            },
            {
                "kind": "cols_metrics",
                "kicker": "Ask",
                "title": "Seed Milestone & Gate 2 Unlock",
                "card_title": "18-Month Execution Plan",
                "card_body": "Stage 1 ships Sculta-Core and Sculta-Doc with 24 months of Runway to complete Stage 2 Sculta-2D vector routing.",
                "metrics": ["$1.8M", "Seed Round", "24 mo", "Target Runway"],
                "callout": ("info", "Next funding Gate unlocks orthogonal routing and PCB keepouts."),
            },
        ],
    },
    {
        "id": "exec_02_quarterly_review",
        "category": "Executive / Pitch Slides (16:9)",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 4,
        "min_font_pt": 11.0,
        "prompt": "Create a 4-slide 16:9 Q4 executive review deck with ARR metrics, regional pipeline table, latency chart SVG, and top Q1 priorities.",
        "required_terms": ["Revenue", "Pipeline", "Retention", "Priorities"],
        "slides": [
            {
                "kind": "section",
                "title": "Q4 Quarterly Business Review",
                "subtitle": "Operational velocity, Net Retention, and Q1 execution readiness",
            },
            {
                "kind": "cols_metrics",
                "kicker": "Financials",
                "title": "Annual Recurring Revenue Growth",
                "card_title": "Enterprise Cohort Momentum",
                "card_body": "Net Revenue reached $4.6M annualized run rate with 118% net dollar Retention across developer tool accounts.",
                "metrics": [("$4.6M", "Ending ARR"), ("118%", "Net Dollar Retention")],
                "callout": ("success", "Zero Tier-1 churn during Q4 enterprise renewals."),
            },
            {
                "kind": "cols_figure",
                "kicker": "Velocity",
                "title": "Regional Pipeline & Tooling Throughput",
                "card_title": "Qualified Pipeline Conversion",
                "card_body": "North America and EU Pipeline closed at 31% win rate after cutting agent doc verification latency.",
                "asset": "metrics_bar.svg",
                "caption": "Q4 Pipeline attainment by deployment tier",
            },
            {
                "kind": "table",
                "kicker": "Q1 Outlook",
                "title": "Executive Priorities & Owners",
                "headers": ["Workstream", "Owner", "Target Date"],
                "rows": [
                    ["Priorities: Stage 2 Router", "Core Systems", "2027-02-15"],
                    ["Enterprise SSO Rollout", "Platform Eng", "2027-03-01"],
                    ["ISO Readiness Audit", "Security Team", "2027-03-20"],
                ],
                "callout": ("info", "Weekly Gate checkpoints track SLA compliance."),
            },
        ],
    },
    {
        "id": "exec_03_arch_tradeoffs",
        "category": "Executive / Pitch Slides (16:9)",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 3,
        "min_font_pt": 11.0,
        "prompt": "Create a 3-slide 16:9 architecture tradeoff deck comparing embedded Typst compilation against browser DOM rendering.",
        "required_terms": ["Memory", "Determinism", "Isolation", "Rollback"],
        "slides": [
            {
                "kind": "comparison",
                "kicker": "Runtime Tradeoff",
                "title": "Embedded Pure-Rust Compiler vs Browser DOM",
                "left_title": "Chromium Engine",
                "left_body": "Heavy multi-process IPC, >200 MB Memory per render, host font drift, and async layout jitter.",
                "right_title": "Embedded Typst",
                "right_body": "Single binary, deterministic bundled fonts, direct Frame geometry, and instant CoW Rollback.",
            },
            {
                "kind": "table",
                "kicker": "Matrix",
                "title": "System Architecture Evaluation",
                "headers": ["Axis", "Chrome DOM", "Sculta-Doc"],
                "rows": [
                    ["Memory RSS", "> 200 MB", "< 55 MB"],
                    ["Determinism", "Host-dependent", "Bit-exact Lockfile"],
                    ["Isolation", "IPC Subprocesses", "Canonical Root Jail"],
                ],
                "callout": ("info", "No network access permitted during compilation."),
            },
            {
                "kind": "cols_metrics",
                "kicker": "Decision",
                "title": "Approved Architecture Constraints",
                "card_title": "Contract Guarantees",
                "card_body": "All edits pass deterministic overflow, collision, contrast, and asset Isolation checks prior to disk flush.",
                "metrics": [("0/1/2/3", "Standard exit codes"), ("< 600", "MCP schema tokens")],
                "callout": ("success", "Transactional Rollback eliminates corrupted intermediate states."),
            },
        ],
    },
    {
        "id": "exec_04_product_launch",
        "category": "Executive / Pitch Slides (16:9)",
        "format": "deck-16x9",
        "theme": "slate-dark",
        "min_pages": 4,
        "min_font_pt": 11.0,
        "prompt": "Create a 4-slide dark-theme product launch deck introducing Sculta-Doc v1.0, key launch metrics, and availability milestones.",
        "required_terms": ["Launch", "Dark", "Latency", "Available"],
        "slides": [
            {
                "kind": "section",
                "title": "Sculta-Doc v1.0 Launch",
                "subtitle": "Sub-30 ms deterministic deck synthesis for AI agents (Available now under AGPL-3.0)",
            },
            {
                "kind": "cols_metrics",
                "kicker": "Highlights",
                "title": "Engineered for Agent Reliability",
                "card_title": "Dark Mode Native Tokens",
                "card_body": "Built-in slate Dark theme verifies 4.5:1 WCAG contrast on every text span before final export.",
                "metrics": [("14 ms", "Warm eval p50 Latency"), ("100%", "OFL bundled fonts")],
                "callout": ("info", "Launch builds bundle IBM Plex Sans, Serif, and JetBrains Mono."),
            },
            {
                "kind": "comparison",
                "kicker": "Developer Workflow",
                "title": "From Broken Drafts to Verified Decks",
                "left_title": "Manual Visual Fixes",
                "left_body": "Repeated screenshots just to notice clipped labels or unreadable footnotes.",
                "right_title": "Line-Pinned Diagnostics",
                "right_body": "Exact line numbers and container IDs pinpointed immediately in <5 ms.",
            },
            {
                "kind": "table",
                "kicker": "Release",
                "title": "Package & CLI Availability",
                "headers": ["Channel", "Artifact", "Status"],
                "rows": [
                    ["GitHub Release", "sculta-doc binary", "Available"],
                    ["Nix Flake", "x86_64 + arm64 devShell", "Available"],
                    ["MCP Stdio", "eval / inspect / tx / export", "Ready"],
                ],
                "callout": ("success", "Run sculta-doc mcp --root workspace to integrate."),
            },
        ],
    },
    {
        "id": "exec_05_board_update",
        "category": "Executive / Pitch Slides (16:9)",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 3,
        "min_font_pt": 11.0,
        "prompt": "Create a 3-slide 16:9 board update covering cash burn, customer onboarding KPIs, and quarterly staffing targets.",
        "required_terms": ["Burn", "Onboarding", "Margin", "Staffing"],
        "slides": [
            {
                "kind": "cols_metrics",
                "kicker": "Treasury",
                "title": "Board Financial Health",
                "card_title": "Disciplined Capital Efficiency",
                "card_body": "Monthly net Burn holds at $62k while gross software Margin improved to 84% after inference caching.",
                "metrics": [("$62k", "Monthly Net Burn"), ("84%", "Gross Margin")],
                "callout": ("success", "Stage gates protect capital until empirical pass rates hold."),
            },
            {
                "kind": "table",
                "kicker": "Growth",
                "title": "Enterprise Onboarding Funnel",
                "headers": ["Cohort Stage", "Median Time", "Pass Rate"],
                "rows": [
                    ["Onboarding Setup", "12 min", "98%"],
                    ["First Clean Deck", "4 turns", "96%"],
                    ["Production Lock", "1 day", "100%"],
                ],
                "callout": ("info", "Automated migration skill accelerates legacy PPTX transition."),
            },
            {
                "kind": "cols_metrics",
                "kicker": "People",
                "title": "Engineering Staffing Plan",
                "card_title": "Focused Senior Hiring",
                "card_body": "Q1 Staffing adds two systems engineers for Stage 2 constraint solver and orthogonal routing.",
                "metrics": [("2 FTE", "Q1 Systems Hires"), ("6 FTE", "Total Core Team")],
                "callout": ("warn", "Maintain lean burn ahead of Series A validation."),
            },
        ],
    },
    {
        "id": "exec_06_roadmap_milestones",
        "category": "Executive / Pitch Slides (16:9)",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 3,
        "min_font_pt": 11.0,
        "prompt": "Create a 3-slide 16:9 multi-stage product roadmap deck covering Stage 1 Doc, Stage 2 2D Vector, and Stage 3 Compounding Tools.",
        "required_terms": ["Stage", "Routing", "Oracle", "Sidecar"],
        "slides": [
            {
                "kind": "table",
                "kicker": "Roadmap",
                "title": "Funding-Gated Three-Stage Horizon",
                "headers": ["Stage", "Primary Crate", "Exit Gate"],
                "rows": [
                    ["Stage 1", "sculta-doc + sculta-core", "20-Task Poppler Oracle"],
                    ["Stage 2", "sculta-2d orthogonal Routing", "25-Task SVG Oracle"],
                    ["Stage 3", "EDA / Motion / Viz / Audio", "Domain CLI Verification"],
                ],
                "callout": ("info", "Every Stage proves independent verification before expansion."),
            },
            {
                "kind": "comparison",
                "kicker": "Interoperability",
                "title": "Cross-Tool Sidecar Contract",
                "left_title": "Upstream Producers",
                "left_body": "Sculta-2D and Sculta-Viz emit SVG graphs paired with .sculta-meta.json Sidecar bounds and palettes.",
                "right_title": "Downstream Consumer",
                "right_body": "Sculta-Doc verifies Sidecar aspect ratios, DPI floors, and light/dark theme coherence automatically.",
            },
            {
                "kind": "cols_metrics",
                "kicker": "Governance",
                "title": "Independent Oracle Verification Discipline",
                "card_title": "Zero Self-Grading",
                "card_body": "No tool grades its own benchmarks; external Poppler, OOXML, SVG, and KiCad Oracle passes enforce truth.",
                "metrics": [("7 Checks", "Zero-ML Doc Lints"), ("100%", "Oracle separation")],
                "callout": ("success", "Gate 1 benchmark harness locks reproducible scorecards."),
            },
        ],
    },
    # --- Category 2: Data & Comparison Decks — 5 tasks ---
    {
        "id": "data_01_benchmark_2col",
        "category": "Data & Comparison Decks",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 1,
        "min_font_pt": 11.0,
        "prompt": "Create a 1-slide 16:9 two-column benchmark comparison covering compile latency, peak RSS memory, and token efficiency.",
        "required_terms": ["Latency", "RSS", "Tokens", "Speedup"],
        "slides": [
            {
                "kind": "cols_table",
                "kicker": "Benchmarks",
                "title": "Gate 1 Latency, Memory & Token Comparison",
                "headers": ["Metric", "Chrome PDF", "Sculta-Doc"],
                "rows": [
                    ["Warm Eval Latency", "850 ms", "14 ms"],
                    ["Peak RSS Footprint", "220 MB", "42 MB"],
                    ["Schema Tokens", "3,200+", "591"],
                ],
                "metrics": [("60x", "Measured Speedup"), ("5.2x", "Lower RSS")],
                "callout": ("info", "Verified externally with Poppler Oracle."),
            }
        ],
    },
    {
        "id": "data_02_svg_chart_report",
        "category": "Data & Comparison Decks",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 11.0,
        "prompt": "Create a 2-slide 16:9 data report embedding an external SVG chart with sidecar verification and pipeline architecture diagram.",
        "required_terms": ["Chart", "Sidecar", "Diagram", "Throughput"],
        "slides": [
            {
                "kind": "cols_figure",
                "kicker": "Chart Analysis",
                "title": "Compile + Visual Proof Latency Chart",
                "card_title": "Sidecar Provenance Check",
                "card_body": "This Chart embeds a pre-exported SVG validated by its .sculta-meta.json Sidecar for 16:9 bounds and palette parity.",
                "asset": "latency_chart.svg",
                "caption": "External SVG latency bar chart (p50 ms lower is better)",
            },
            {
                "kind": "cols_figure",
                "kicker": "Pipeline",
                "title": "End-to-End Verification Diagram",
                "card_title": "Bounded Memory Throughput",
                "card_body": "The architecture Diagram links Frame extraction directly to deterministic linting at high single-binary Throughput.",
                "asset": "arch_pipeline.svg",
                "caption": "External SVG system diagram from Sculta-2D",
            },
        ],
    },
    {
        "id": "data_03_pricing_matrix",
        "category": "Data & Comparison Decks",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 11.0,
        "prompt": "Create a 2-slide pricing and SLA tier matrix deck comparing Open Source, Team, Enterprise, and Dedicated plans.",
        "required_terms": ["Open", "Enterprise", "SLA", "License"],
        "slides": [
            {
                "kind": "table",
                "kicker": "Packaging",
                "title": "Product Tier & Feature Matrix",
                "headers": ["Capability", "Open Core", "Team", "Enterprise"],
                "rows": [
                    ["License Term", "AGPL-3.0", "Commercial", "Custom SLA"],
                    ["CoW Snapshots", "Included", "Included", "Audit Log"],
                    ["OFL Font Bundle", "Included", "Custom Fonts", "Air-Gapped"],
                    ["Support Target", "Community", "Next Day", "99.9% SLA"],
                ],
                "callout": ("info", "Every Open Core crate compiles offline with zero telemetry."),
            },
            {
                "kind": "comparison",
                "kicker": "Procurement",
                "title": "Deployment Model Comparison",
                "left_title": "Self-Hosted Open CLI",
                "left_body": "Run sculta-doc directly inside CI or developer Nix shells under AGPL-3.0.",
                "right_title": "Enterprise Dedicated Runner",
                "right_body": "Hardware-signed lockfiles, compliance retention, and 99.9% contractual SLA.",
            },
        ],
    },
    {
        "id": "data_04_ab_experiment",
        "category": "Data & Comparison Decks",
        "format": "deck-16x9",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 11.0,
        "prompt": "Create a 2-slide A/B experiment readout comparing control HTML synthesis against deterministic Frame-tree linting with a chart.",
        "required_terms": ["Control", "Treatment", "Defect", "Delta"],
        "slides": [
            {
                "kind": "comparison",
                "kicker": "Experiment Setup",
                "title": "A/B Harness Arms & Hypothesis",
                "left_title": "Control Arm",
                "left_body": "Control LLM generates raw HTML + CSS without structural pre-check and fixes errors via screenshots.",
                "right_title": "Treatment Arm",
                "right_body": "Treatment LLM runs strict CoW eval with Frame-tree line attribution before raster proof.",
            },
            {
                "kind": "cols_figure",
                "kicker": "Readout",
                "title": "Measured Defect Rate Delta",
                "card_title": "Statistically Clean Improvement",
                "card_body": "Oracle Defect rate dropped from 24% to 0% with a -68% completion-token Delta across 20 tasks.",
                "asset": "metrics_bar.svg",
                "caption": "Treatment vs Control completion quality comparison",
            },
        ],
    },
    {
        "id": "data_05_4x3_lab_briefing",
        "category": "Data & Comparison Decks",
        "format": "deck-4x3",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 11.0,
        "prompt": "Create a 2-slide 4:3 projector-aspect engineering lab briefing with measurement tables and calibration notes.",
        "required_terms": ["Projector", "Calibration", "Sample", "Pass"],
        "slides": [
            {
                "kind": "cols_metrics",
                "kicker": "Lab Briefing",
                "title": "4:3 Projector Characterization Bench",
                "card_title": "Oscilloscope Capture Series",
                "card_body": "Measured 4:3 aspect format slides ensure crisp rendering on legacy conference Projector hardware.",
                "metrics": [("10k", "Sample Window"), ("100%", "Calibration Pass")],
                "callout": ("info", "Verified 800x600pt layout geometry across both slides."),
            },
            {
                "kind": "table",
                "kicker": "Bench Readings",
                "title": "Thermal & Timing Calibration Log",
                "headers": ["Channel", "Nominal", "Measured", "Status"],
                "rows": [
                    ["Rail 3V3", "3.30 V", "3.31 V", "Pass"],
                    ["Clock 48M", "48.0 MHz", "48.00 MHz", "Pass"],
                    ["Thermal Idle", "35 C", "34.4 C", "Pass"],
                ],
                "callout": ("success", "Calibration tolerances held within +-1% margin."),
            },
        ],
    },
    # --- Category 3: Technical Briefs & Specs (Letter/A4) — 5 tasks ---
    {
        "id": "brief_01_rfc_protocol",
        "category": "Technical Briefs & Specs (Letter/A4)",
        "format": "letter",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 9.0,
        "prompt": "Write a 2-page US Letter RFC specifying the 4-tool MCP protocol, standardized exit codes 0/1/2/3, and CoW rollback semantics.",
        "required_terms": ["RFC", "eval", "inspect", "rollback"],
        "sections": [
            {
                "heading": "RFC-0001: Closed-World Synthesis Protocol",
                "summary": "This technical RFC defines the shared 4-tool JSON-RPC interface (`eval`, `inspect`, `tx`, `export`) and deterministic CoW state engine enforced by sculta-core.",
                "cards": [
                    ("Design Goal", "Eliminate multi-hundred-token tool schemas by capping the entire MCP surface below 1,000 schema tokens (`591` tokens in Sculta-Doc)."),
                    ("Transaction Safety", "When `strict=true`, any Typst compile failure (exit `1`) or strict lint violation (exit `3`) triggers atomic state rollback."),
                ],
                "table_headers": ["Exit Code", "Class", "CoW Effect"],
                "table_rows": [
                    ["0", "Success / Warnings", "Commits new state"],
                    ["1", "Eval / Syntax Failure", "Atomic rollback"],
                    ["2", "CLI / I/O Error", "No state change"],
                    ["3", "Strict Lint Error", "Atomic rollback"],
                ],
                "callout": ("info", "Stdlib documentation stays out of tool schemas until inspect(topic=...) is queried."),
            },
            {
                "heading": "Section 2: Version Lock & Deterministic Provenance",
                "summary": "Finalized builds bind `version`, UTC `date`, source SHA-256, and accessed asset hashes inside `.sculta-lock.json` so downstream rebuilds are bit-identical.",
                "cards": [
                    ("Sidecar Emission", "Every artifact writes `<artifact>.sculta-meta.json` containing container bounds, theme palette tokens, and version state."),
                    ("Audit Guarantees", "Mutating an asset or `.typ` include without bumping the locked version raises a deterministic `REPRODUCIBILITY` failure."),
                ],
                "table_headers": ["Tool", "Primary Input", "Side Effect"],
                "table_rows": [
                    ["eval", "Typst source", "Compile, lint, optional export"],
                    ["inspect", "page / target / topic", "Read-only telemetry query"],
                    ["tx", "checkpoint / rollback / finalize", "Manage CoW snapshots or lock"],
                    ["export", "paths / pages / size", "Emit PDF, SVG, PNG + meta"],
                ],
                "callout": ("success", "Conformance verified across sculta-core and sculta-doc integration tests."),
            },
        ],
    },
    {
        "id": "brief_02_hardware_bom",
        "category": "Technical Briefs & Specs (Letter/A4)",
        "format": "letter",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 9.0,
        "prompt": "Write a 2-page US Letter hardware Bill of Materials (BOM) and enclosure assembly brief including an architecture diagram.",
        "required_terms": ["BOM", "Enclosure", "USB", "Torque"],
        "sections": [
            {
                "heading": "Hardware BOM & Mechanical Assembly Spec",
                "summary": "Release Bill of Materials (BOM) for the REV-B sensor hub, paired with 6061-T6 CNC Enclosure tolerances and PCB USB port keepout rules.",
                "cards": [
                    ("Enclosure Tolerances", "External CNC Enclosure rails maintain +-0.10mm clearance around the primary USB Type-C receptacle cutout."),
                ],
                "asset": "arch_pipeline.svg",
                "asset_caption": "Hardware assembly signal and mechanical Verification flow",
                "table_headers": ["RefDes", "Part", "Qty", "Unit Cost"],
                "table_rows": [
                    ["U1", "STM32U585RIT6 MCU", "1", "$4.85"],
                    ["J1", "USB Type-C Receptacle", "1", "$0.92"],
                    ["U2", "Buck Converter 3V3", "1", "$1.14"],
                ],
                "callout": ("warn", "Verify 3D STEP keepouts before releasing CNC pocket toolpaths."),
            },
            {
                "heading": "Assembly Sequence & Fastener Torque",
                "summary": "Follow calibrated driver steps during final Enclosure mate to preserve EMI gasket compression without PCB bow.",
                "cards": [
                    ("Fastener Spec", "Apply 0.45 N*m Torque across the four M2.5 stainless standoffs in cross-pattern order."),
                    ("Final Acceptance", "Verify USB enumeration and 500mA rail stability before applying serial number QR labels."),
                ],
                "table_headers": ["Step", "Operation", "Fixture", "Spec"],
                "table_rows": [
                    ["1", "Seat Thermal Pad", "Jig A", "2.0 W/mK"],
                    ["2", "Mate Mainboard", "ESD Tray", "Align J1 flush"],
                    ["3", "Drive M2.5 Screws", "Torque Driver", "0.45 N*m"],
                ],
                "callout": ("success", "Lot traceability hashes archive cleanly with exported assembly PDFs."),
            },
        ],
    },
    {
        "id": "brief_03_incident_postmortem",
        "category": "Technical Briefs & Specs (Letter/A4)",
        "format": "a4",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 9.0,
        "prompt": "Write a 2-page A4 blameless incident postmortem covering detection timeline, root cause, remediation actions, and verification guards.",
        "required_terms": ["Incident", "Timeline", "Root Cause", "Remediation"],
        "sections": [
            {
                "heading": "INC-2026-114: Font Substitution Incident Postmortem",
                "summary": "Blameless Incident review examining a 14-minute CI PDF rendering drift caused by host font fallback before bundled OFL weights shipped.",
                "cards": [
                    ("Root Cause", "Root Cause traced to an ephemeral Linux runner lacking IBM Plex Sans, silently substituting a wider fallback metric."),
                    ("Customer Impact", "Three internal staging PDFs triggered warning-level line wrapping drift prior to automated oracle catch."),
                ],
                "table_headers": ["UTC Time", "Event", "Detector"],
                "table_rows": [
                    ["14:02", "Timeline: CI worker rotated", "Infra Monitor"],
                    ["14:07", "Oracle flagged font metric shift", "Poppler Oracle"],
                    ["14:16", "Bundled OFL font patch merged", "Release Gate"],
                ],
                "callout": ("danger", "Host-installed fonts must never serve as silent build dependencies."),
            },
            {
                "heading": "Remediation Actions & Verification Follow-Up",
                "summary": "Permanent Remediation eliminates external font lookup in closed-world mode and enforces release lockfile hashes.",
                "cards": [
                    ("Closed-World Hardening", "Embedded all 13 static OFL-1.1 faces directly in binary via include_bytes!."),
                    ("Oracle CI Gate", "Added independent Poppler bbox and pixel contrast checks to pull-request CI."),
                ],
                "table_headers": ["ID", "Action Item", "Status"],
                "table_rows": [
                    ["ACT-1", "Vendor static OFL font set", "Complete"],
                    ["ACT-2", "Add .sculta-lock.json drift guard", "Complete"],
                    ["ACT-3", "Enforce Gate 1 oracle checks", "Complete"],
                ],
                "callout": ("success", "Zero font substitution variance observed across macOS and Linux builds."),
            },
        ],
    },
    {
        "id": "brief_04_api_reference",
        "category": "Technical Briefs & Specs (Letter/A4)",
        "format": "letter",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 9.0,
        "prompt": "Write a 2-page US Letter CLI and MCP API reference sheet featuring `@sculta/doc:0.1.0` primitives and CLI subcommand flags.",
        "required_terms": ["CLI", "final", "checkpoint", "JetBrains"],
        "sections": [
            {
                "heading": "Sculta-Doc CLI & MCP API Reference",
                "summary": "Concise CLI and JSON-RPC MCP reference; inline examples render using bundled JetBrains Mono monospace.",
                "cards": [
                    ("MCP Server Startup", "Launch `sculta-doc mcp --root ./workspace` so local `.typ` includes and `#figure-ref` assets resolve inside a canonical root jail."),
                    ("Snapshots & Lock", "Call `tx(action=\"checkpoint\")` before major edits and `tx(action=\"finalize\")` once `#doc-setup` sets `status: \"final\"`."),
                ],
                "table_headers": ["Subcommand", "Key Flags", "Notes"],
                "table_rows": [
                    ["eval", "--root, --date, --out", "Runs CoW compile + lints"],
                    ["inspect", "--lint, --page, --topic", "Metrics, sidecars, docs"],
                    ["export", "--out, --pages, --size", "PDF, SVG, PNG + sidecar"],
                    ["finalize", "--version, --date, --lock", "Pins final lockfile"],
                ],
                "callout": ("info", "All subcommands return deterministic exit codes 0, 1, 2, or 3."),
            },
            {
                "heading": "Semantic Stdlib Primitives & Lint Codes",
                "summary": "Every primitive emits structured metadata consumed by the Frame-tree walker.",
                "cards": [
                    ("Layout Primitives", "Use `#slide`, `#section-page`, `#cols`, `#grid`, `#stack`, `#card`, `#metric`, `#callout`, `#comparison`, `#table-clean`, and `#figure-ref`."),
                    ("Contrast & Overlays", "Text above gradients, images, or partial shapes triggers lazy background raster sampling at 10th-percentile contrast."),
                ],
                "table_headers": ["Diagnostic Code", "Default Severity", "Trigger"],
                "table_rows": [
                    ["OVERFLOW", "Error", "> 0.5pt bounds spill"],
                    ["COLLISION", "Error", "> 1.0pt^2 sibling overlap"],
                    ["CONTRAST", "Error", "< 4.5:1 normal / 3.0:1 large"],
                    ["REPRODUCIBILITY", "Error", "Unbumped final edit"],
                ],
                "callout": ("success", "Query inspect(topic=\"lints\") anytime for machine-readable rule floors."),
            },
        ],
    },
    {
        "id": "brief_05_security_audit",
        "category": "Technical Briefs & Specs (Letter/A4)",
        "format": "a4",
        "theme": "slate-light",
        "min_pages": 2,
        "min_font_pt": 9.0,
        "prompt": "Write a 2-page A4 security architecture audit brief covering sandbox containment, path traversal defense, and network lockout.",
        "required_terms": ["Security", "Traversal", "Sandbox", "Verified"],
        "sections": [
            {
                "heading": "Security Audit: Closed-World Document Sandbox",
                "summary": "Technical Security review of `ScultaWorld` file inclusion, path canonicalization, and zero-network closed-world guarantees.",
                "cards": [
                    ("Path Traversal Defense", "All relative includes pass `VirtualPath` validation plus `fs::canonicalize` containment against `--root` to block `../` and symlink escapes."),
                    ("Network Package Lockout", "External `@preview/*` package resolution is compiled out; remote HTTP fetches fail immediately inside the Sandbox."),
                ],
                "table_headers": ["Threat Vector", "Mitigation", "Verification"],
                "table_rows": [
                    ["Relative ../ Traversal", "Canonical starts_with root", "Verified"],
                    ["Symlink Escape", "Canonical target check", "Verified"],
                    ["Remote Package Fetch", "World package allowlist", "Verified"],
                ],
                "callout": ("info", "Only virtual `@sculta/doc:0.1.0` resolves from embedded package storage."),
            },
            {
                "heading": "Audit Controls & Memory Safety",
                "summary": "Pure-Rust dependencies eliminate C FFI browser IPC surfaces while atomic CoW state guards partial mutations.",
                "cards": [
                    ("No Shell Subprocess", "Document compilation runs strictly in-process without shell interpolation or headless browser daemons."),
                    ("Clippy Safety Profile", "Workspace lints forbid accidental `unwrap_used`, undocumented `unsafe`, and unhandled I/O errors."),
                ],
                "table_headers": ["Control Domain", "Mechanism", "Audit State"],
                "table_rows": [
                    ["Asset Containment", "--root / SCULTA_DOC_ROOT", "Verified"],
                    ["Hash Provenance", "SHA-256 source + assets", "Verified"],
                    ["Binary Footprint", "Static Typst host only", "Verified"],
                ],
                "callout": ("success", "Zero critical or high Security findings remain open."),
            },
        ],
    },
    # --- Category 4: Posters & One-Pagers — 4 tasks ---
    {
        "id": "poster_01_conference_a1",
        "category": "Posters & One-Pagers",
        "format": "poster-a1",
        "theme": "slate-light",
        "min_pages": 1,
        "min_font_pt": 14.0,
        "prompt": "Create a 1-page A1 conference research poster using a 3-column grid, 2 embedded SVG figures, metrics, and readable poster-scale typography (>=14pt).",
        "required_terms": ["Abstract", "Methodology", "Conclusion", "A1"],
        "poster_a1": True,
    },
    {
        "id": "poster_02_arch_cheatsheet",
        "category": "Posters & One-Pagers",
        "format": "letter",
        "theme": "slate-light",
        "min_pages": 1,
        "min_font_pt": 9.0,
        "prompt": "Create a dense 1-page US Letter developer cheatsheet summarizing @sculta/doc primitives, format presets, and diagram layout.",
        "required_terms": ["Cheatsheet", "doc-setup", "figure-ref", "slate-dark"],
        "onepager_kind": "cheatsheet",
    },
    {
        "id": "poster_03_kpi_dashboard",
        "category": "Posters & One-Pagers",
        "format": "deck-16x9",
        "theme": "slate-dark",
        "min_pages": 1,
        "min_font_pt": 11.0,
        "prompt": "Create a dense 1-page dark-theme 16:9 executive KPI wall displaying 6 metrics and an operational health table.",
        "required_terms": ["Uptime", "Throughput", "Latency", "Errors"],
        "onepager_kind": "kpi_wall",
    },
    {
        "id": "poster_04_release_onepager",
        "category": "Posters & One-Pagers",
        "format": "a4",
        "theme": "slate-light",
        "min_pages": 1,
        "min_font_pt": 9.0,
        "prompt": "Create a finalized, version-locked 1-page A4 release attestation one-pager (version 1.0.0, status final, date 2026-12-17).",
        "required_terms": ["Release", "Attestation", "1.0.0", "2026-12-17"],
        "onepager_kind": "release_final",
    },
]


def _esc_typ_markup(text: str) -> str:
    parts = text.split("`")
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1 and len(parts) > 1:
            out.append(f"`{part}`")
        else:
            escaped = (
                part.replace("\\", "\\\\")
                .replace("[", "\\[")
                .replace("]", "\\]")
                .replace("#", "\\#")
                .replace("$", "\\$")
                .replace("@", "\\@")
                .replace("*", "\\*")
                .replace("_", "\\_")
                .replace("<", "\\<")
                .replace(">", "\\>")
            )
            out.append(escaped)
    return "".join(out)


def _esc_typ_str(text: str) -> str:
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _render_slide_typ(slide: dict, theme: str = "slate-light", is_first_after_doc: bool = False) -> str:
    kind = slide["kind"]
    if kind == "section":
        if is_first_after_doc:
            return f'#cover-slide(kicker: "Overview", title: "{_esc_typ_str(slide["title"])}", subtitle: "{_esc_typ_str(slide["subtitle"])}")\n'
        return f'#section-page(title: "{_esc_typ_str(slide["title"])}", subtitle: "{_esc_typ_str(slide["subtitle"])}")\n'
    title = _esc_typ_str(slide["title"])
    kicker = slide.get("kicker")
    kicker_arg = f', kicker: "{_esc_typ_str(kicker)}"' if kicker else ""

    if kind == "cols_metrics":
        pairs = list(
            zip(slide["metrics"][0::2], slide["metrics"][1::2])
            if isinstance(slide["metrics"][0], str)
            else slide["metrics"]
        )
        tone, cmsg = slide["callout"]
        if len(pairs) == 2:
            m0_v, m0_l = pairs[0]
            m1_v, m1_l = pairs[1]
            return f"""#slide(title: "{title}"{kicker_arg})[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "{_esc_typ_str(slide["card_title"])}")[{_esc_typ_markup(slide["card_body"])}]
    ][
      #metric("{_esc_typ_str(m0_v)}", label: "{_esc_typ_str(m0_l)}")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "{tone}")[{_esc_typ_markup(cmsg)}]
    ][
      #metric("{_esc_typ_str(m1_v)}", label: "{_esc_typ_str(m1_l)}")
    ]
  ]
]
"""
        metrics_code = "\n        ".join(
            f'#metric("{_esc_typ_str(v)}", label: "{_esc_typ_str(l)}")' for v, l in pairs
        )
        return f"""#slide(title: "{title}"{kicker_arg})[
  #cols(gutter: 18pt, widths: (55fr, 45fr))[
    #stack(gap: 12pt)[
      #card(title: "{_esc_typ_str(slide["card_title"])}")[{_esc_typ_markup(slide["card_body"])}]
      #callout(tone: "{tone}")[{_esc_typ_markup(cmsg)}]
    ]
  ][
    #stack(gap: 28pt)[
      {metrics_code}
    ]
  ]
]
"""

    if kind == "cols_figure":
        asset = _asset_for_theme(slide["asset"], theme)
        return f"""#slide(title: "{title}"{kicker_arg})[
  #cols(gutter: 18pt, widths: (58fr, 42fr))[
    #figure-ref("assets/{asset}", caption: "{_esc_typ_str(slide["caption"])}")
  ][
    #card(title: "{_esc_typ_str(slide["card_title"])}", accent: "accent")[{_esc_typ_markup(slide["card_body"])}]
  ]
]
"""

    if kind == "table":
        hdrs = ", ".join(f'"{_esc_typ_str(h)}"' for h in slide["headers"])
        rows = ", ".join(
            "(" + ", ".join(f'"{_esc_typ_str(c)}"' for c in row) + ")" for row in slide["rows"]
        )
        tone, cmsg = slide["callout"]
        return f"""#slide(title: "{title}"{kicker_arg})[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ({hdrs}),
      rows: ({rows}),
    )
    #callout(tone: "{tone}")[{_esc_typ_markup(cmsg)}]
  ]
]
"""

    if kind == "comparison":
        return f"""#slide(title: "{title}"{kicker_arg})[
  #comparison(left-title: "{_esc_typ_str(slide["left_title"])}", right-title: "{_esc_typ_str(slide["right_title"])}")[
    {_esc_typ_markup(slide["left_body"])}
  ][
    {_esc_typ_markup(slide["right_body"])}
  ]
]
"""

    if kind == "cols_table":
        hdrs = ", ".join(f'"{_esc_typ_str(h)}"' for h in slide["headers"])
        rows = ", ".join(
            "(" + ", ".join(f'"{_esc_typ_str(c)}"' for c in row) + ")" for row in slide["rows"]
        )
        metrics_code = "\n      ".join(
            f'#metric("{_esc_typ_str(v)}", label: "{_esc_typ_str(l)}")' for v, l in slide["metrics"]
        )
        tone, cmsg = slide["callout"]
        return f"""#slide(title: "{title}"{kicker_arg})[
  #cols(gutter: 18pt, widths: (58fr, 42fr))[
    #stack(gap: 12pt)[
      #table-clean(headers: ({hdrs}), rows: ({rows}))
      #callout(tone: "{tone}")[{_esc_typ_markup(cmsg)}]
    ]
  ][
    #stack(gap: 28pt)[
      {metrics_code}
    ]
  ]
]
"""
    raise ValueError(f"unknown slide kind: {kind}")


def build_typ(task: dict) -> str:
    fmt = task["format"]
    theme = task["theme"]
    min_pt = task["min_font_pt"]
    setup_args = f'format: "{fmt}", theme: "{theme}", min_font: {int(min_pt) if min_pt.is_integer() else min_pt}pt'
    if task.get("onepager_kind") == "release_final":
        setup_args += ', version: "1.0.0", status: "final", date: "2026-12-17"'

    if "slides" in task:
        body = "\n".join(
            _render_slide_typ(s, theme=theme, is_first_after_doc=(idx == 0))
            for idx, s in enumerate(task["slides"])
        )
    elif "sections" in task:
        parts = []
        for idx, sec in enumerate(task["sections"]):
            if idx > 0:
                parts.append("#pagebreak()")
            parts.append(f'#text(size: 18pt, weight: "bold")[{_esc_typ_markup(sec["heading"])}]')
            parts.append("#v(6pt)")
            parts.append(f'#text(size: 10.5pt)[{_esc_typ_markup(sec["summary"])}]')
            parts.append("#v(10pt)")
            cards = sec["cards"]
            if len(cards) == 2:
                parts.append(
                    f'#cols(gutter: 14pt)[#card(title: "{_esc_typ_str(cards[0][0])}")[{_esc_typ_markup(cards[0][1])}]]'
                    f'[#card(title: "{_esc_typ_str(cards[1][0])}")[{_esc_typ_markup(cards[1][1])}]]'
                )
            else:
                parts.append(
                    f'#cols(gutter: 14pt, widths: (42fr, 58fr))[#card(title: "{_esc_typ_str(cards[0][0])}")[{_esc_typ_markup(cards[0][1])}]]'
                    f'[#figure-ref("assets/{_asset_for_theme(sec["asset"], theme)}", width: 100%, caption: "{_esc_typ_str(sec["asset_caption"])}")]'
                )
            parts.append("#v(10pt)")
            hdrs = ", ".join(f'"{_esc_typ_str(h)}"' for h in sec["table_headers"])
            rows = ", ".join(
                "(" + ", ".join(f'"{_esc_typ_str(c)}"' for c in row) + ")"
                for row in sec["table_rows"]
            )
            parts.append(f"#table-clean(headers: ({hdrs}), rows: ({rows}))")
            parts.append("#v(10pt)")
            tone, msg = sec["callout"]
            parts.append(f'#callout(tone: "{tone}")[{_esc_typ_markup(msg)}]')
        body = "\n".join(parts)
    elif task.get("poster_a1"):
        body = """#stack(gap: 24pt)[
  #card(density: "normal")[
    #text(size: 36pt, weight: "bold")[Closed-World Frame-Tree Verification for Agent Synthesis]
    #v(8pt)
    #text(size: 18pt)[Research Poster (A1 Sheet) — Deterministic Typst Compilation + External Oracle Proof]
  ]
  #cols(gutter: 28pt, widths: (32fr, 34fr, 34fr))[
    #stack(gap: 20pt)[
      #card(title: "1. Abstract")[
        #text(size: 16pt)[Large language models burn tokens fixing layout collisions via visual retry loops. Embedding pure-Rust Typst exposes exact resolved frame coordinates in under 15 ms, catching overflow, overlaps, and contrast flaws before PNG proof export.]
      ]
      #metric("50x+", label: "Compile + proof speedup vs Chromium")
      #callout(tone: "info")[#text(size: 16pt)[Every exported PDF, SVG, and PNG passes an independent Poppler oracle check.]]
    ]
  ][
    #stack(gap: 20pt)[
      #card(title: "2. Methodology")[
        #text(size: 16pt)[Seven deterministic checks flatten transforms and paint z-order across semantic containers without ML heuristics.]
      ]
      #figure-ref("assets/latency_chart.svg", width: 460pt, caption: "Latency comparison (lower is better)")
      #figure-ref("assets/arch_pipeline.svg", width: 460pt, caption: "Closed-world host and linter architecture")
    ]
  ][
    #stack(gap: 20pt)[
      #card(title: "3. Conclusion & Results")[
        #text(size: 16pt)[Conclusion: Frame-level verification achieves 100% independent oracle pass rates on Stage 1 benchmarks with deterministic lockfile builds.]
      ]
      #table-clean(
        headers: ("Suite Tier", "Median Latency", "Oracle Pass"),
        rows: (
          ("Executive Decks", "14 ms", "100%"),
          ("Data & SVG Reports", "18 ms", "100%"),
          ("Briefs & A1 Posters", "21 ms", "100%"),
        ),
      )
      #callout(tone: "success")[#text(size: 16pt)[A1 poster typography enforced cleanly above 14pt legibility floor.]]
    ]
  ]
]
"""
    elif task.get("onepager_kind") == "cheatsheet":
        body = """#stack(gap: 10pt)[
  #text(size: 18pt, weight: "bold")[Sculta-Doc Developer Cheatsheet]
  #cols(gutter: 14pt, widths: (52fr, 48fr))[
    #stack(gap: 10pt)[
      #card(title: "Core Primitives")[
        Configure pages via `doc-setup(format, theme, min_font, version, status, date)`. Supports `slate-light` and `slate-dark` palettes cleanly.
      ]
      #table-clean(
        headers: ("Primitive", "Role"),
        rows: (
          ("slide / section-page", "16:9 / 4:3 frames"),
          ("cols / grid / stack", "Multi-column / row flow"),
          ("figure-ref", "Sidecar-verified assets"),
        ),
      )
    ]
  ][
    #stack(gap: 10pt)[
      #figure-ref("assets/arch_pipeline.svg", width: 100%, caption: "Architecture overview via #figure-ref")
      #callout(tone: "info")[Verify all outputs cleanly with `sculta-doc eval` before export.]
    ]
  ]
]
"""
    elif task.get("onepager_kind") == "kpi_wall":
        body = """#slide(title: "Production Telemetry Wall", kicker: "Operations")[
  #stack(gap: 12pt)[
    #grid(columns: 3, gutter: 14pt)[#metric("99.98%", label: "Cluster Uptime")][#metric("18,400/s", label: "Peak Throughput")][#metric("12.4 ms", label: "Eval p50 Latency")]
    #table-clean(
      headers: ("Subsystem", "Latency p95", "Errors (24h)", "Status"),
      rows: (
        ("Typst Host", "24 ms", "0", "Nominal"),
        ("Frame Linter", "3 ms", "0", "Nominal"),
        ("Sidecar Emitter", "2 ms", "0", "Nominal"),
      ),
    )
    #callout(tone: "success")[Zero critical Errors reported across all regional workers.]
  ]
]
"""
    elif task.get("onepager_kind") == "release_final":
        body = """#stack(gap: 12pt)[
  #text(size: 18pt, weight: "bold")[Sculta-Doc Release Attestation v1.0.0]
  #callout(tone: "success")[Finalized milestone 1.0.0 pinned to immutable UTC date 2026-12-17.]
  #comparison(left-title: "Source & Assets", right-title: "Lockfile Determinism")[
    Primary `.typ` specifications and local figures are hashed into `.sculta-lock.json` on finalization.
  ][
    Rebuilding locked Release 1.0.0 produces bit-identical PDF, SVG, and PNG deliverables regardless of host clock.
  ]
  #table-clean(
    headers: ("Artifact", "Contract", "State"),
    rows: (
      ("Release Binary", "45 MB stripped static fonts", "Verified"),
      ("Attestation Lock", "version=1.0.0 date=2026-12-17", "Locked"),
      ("External Oracle", "Poppler bbox + raster contrast", "Passing"),
    ),
  )
]
"""
    else:
        raise ValueError(f"unhandled task shape: {task['id']}")

    return f'#import "@sculta/doc:0.1.0": *\n\n#doc-setup({setup_args})[\n{body}]\n'


def _theme_css(theme: str) -> dict[str, str]:
    if theme == "slate-dark":
        return {
            "bg": "#0f172a",
            "surface": "#1e293b",
            "border": "#334155",
            "ink": "#f8fafc",
            "muted": "#cbd5e1",
            "accent": "#60a5fa",
            "accent_soft": "#1e3a5f",
        }
    return {
        "bg": "#f8fafc",
        "surface": "#ffffff",
        "border": "#cbd5e1",
        "ink": "#0f172a",
        "muted": "#475569",
        "accent": "#1d4ed8",
        "accent_soft": "#eff6ff",
    }


def _page_dims(fmt: str) -> tuple[float, float]:
    return {
        "deck-16x9": (960.0, 540.0),
        "deck-4x3": (800.0, 600.0),
        "letter": (612.0, 792.0),
        "a4": (595.28, 841.89),
        "poster-a1": (1683.78, 2383.94),
    }[fmt]


def build_html(task: dict) -> str:
    w_pt, h_pt = _page_dims(task["format"])
    t = _theme_css(task["theme"])
    min_pt = task["min_font_pt"]
    callout_border = {
        "info": "#1d4ed8",
        "warn": "#b45309",
        "danger": "#b91c1c",
        "success": "#15803d",
    }

    def render_table(headers: list[str], rows: list[list[str]]) -> str:
        ths = "".join(f"<th>{html.escape(h)}</th>" for h in headers)
        trs = "".join(
            "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in r) + "</tr>"
            for r in rows
        )
        return f"<table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>"

    pages_html: list[str] = []
    if "slides" in task:
        for s in task["slides"]:
            kind = s["kind"]
            if kind == "section":
                pages_html.append(
                    f"""<section class="page section-page">
  <div class="section-bar">
    <h1>{html.escape(s["title"])}</h1>
    <p class="muted subtitle">{html.escape(s["subtitle"])}</p>
  </div>
</section>"""
                )
                continue
            kicker = (
                f'<div class="kicker">{html.escape(s["kicker"].upper())}</div>'
                if s.get("kicker")
                else ""
            )
            header = f'{kicker}<h2 class="slide-title">{html.escape(s["title"])}</h2><hr class="divider"/>'
            if kind == "cols_metrics":
                pairs = (
                    list(zip(s["metrics"][0::2], s["metrics"][1::2]))
                    if isinstance(s["metrics"][0], str)
                    else s["metrics"]
                )
                m_html = "".join(
                    f'<div class="card"><div class="metric-val">{html.escape(v)}</div><div class="muted">{html.escape(l)}</div></div>'
                    for v, l in pairs
                )
                tone, msg = s["callout"]
                inner = f"""<div class="cols-55">
  <div class="stack">
    <div class="card"><h3>{html.escape(s["card_title"])}</h3><p>{html.escape(s["card_body"])}</p></div>
    <div class="callout" style="border-left-color:{callout_border[tone]}">{html.escape(msg)}</div>
  </div>
  <div class="stack">{m_html}</div>
</div>"""
            elif kind == "cols_figure":
                asset_name = _asset_for_theme(s["asset"], task["theme"])
                inner = f"""<div class="cols-58">
  <div class="figure-box"><img src="../assets/{html.escape(asset_name)}" alt="{html.escape(s["caption"])}"/><div class="caption">{html.escape(s["caption"])}</div></div>
  <div class="card"><h3>{html.escape(s["card_title"])}</h3><p>{html.escape(s["card_body"])}</p></div>
</div>"""
            elif kind == "table":
                tone, msg = s["callout"]
                inner = f'<div class="stack">{render_table(s["headers"], s["rows"])}<div class="callout" style="border-left-color:{callout_border[tone]}">{html.escape(msg)}</div></div>'
            elif kind == "comparison":
                inner = f"""<div class="cols-50">
  <div class="card"><h3>{html.escape(s["left_title"])}</h3><p>{html.escape(s["left_body"])}</p></div>
  <div class="card"><h3>{html.escape(s["right_title"])}</h3><p>{html.escape(s["right_body"])}</p></div>
</div>"""
            elif kind == "cols_table":
                m_html = "".join(
                    f'<div class="card"><div class="metric-val">{html.escape(v)}</div><div class="muted">{html.escape(l)}</div></div>'
                    for v, l in s["metrics"]
                )
                tone, msg = s["callout"]
                inner = f"""<div class="cols-58">
  <div class="stack">{render_table(s["headers"], s["rows"])}<div class="callout" style="border-left-color:{callout_border[tone]}">{html.escape(msg)}</div></div>
  <div class="stack">{m_html}</div>
</div>"""
            else:
                inner = ""
            pages_html.append(f'<section class="page">{header}{inner}</section>')

    elif "sections" in task:
        for sec in task["sections"]:
            cards = sec["cards"]
            if len(cards) == 2:
                top = f"""<div class="cols-50">
  <div class="card"><h3>{html.escape(cards[0][0])}</h3><p>{html.escape(cards[0][1])}</p></div>
  <div class="card"><h3>{html.escape(cards[1][0])}</h3><p>{html.escape(cards[1][1])}</p></div>
</div>"""
            else:
                top = f"""<div class="cols-42">
  <div class="card"><h3>{html.escape(cards[0][0])}</h3><p>{html.escape(cards[0][1])}</p></div>
  <div class="figure-box"><img src="../assets/{html.escape(sec["asset"])}" style="width:240pt" alt="Diagram"/><div class="caption">{html.escape(sec["asset_caption"])}</div></div>
</div>"""
            tone, msg = sec["callout"]
            pages_html.append(
                f"""<section class="page">
  <h2 class="doc-title">{html.escape(sec["heading"])}</h2>
  <p class="summary">{html.escape(sec["summary"])}</p>
  <div class="stack">
    {top}
    {render_table(sec["table_headers"], sec["table_rows"])}
    <div class="callout" style="border-left-color:{callout_border[tone]}">{html.escape(msg)}</div>
  </div>
</section>"""
            )
    elif task.get("poster_a1"):
        pages_html.append(
            """<section class="page poster">
  <div class="card" style="padding:20pt">
    <h1 style="font-size:34pt;margin:0 0 8pt 0">Closed-World Frame-Tree Verification for Agent Synthesis</h1>
    <div style="font-size:18pt">Research Poster (A1 Sheet) — Deterministic Typst Compilation + External Oracle Proof</div>
  </div>
  <div class="cols-3" style="margin-top:24pt;font-size:16pt">
    <div class="stack">
      <div class="card"><h3>1. Abstract</h3><p>Large language models burn tokens fixing layout collisions via visual retry loops. Embedding pure-Rust Typst exposes exact resolved frame coordinates in under 15 ms.</p></div>
      <div class="card"><div class="metric-val">50x+</div><div class="muted">Compile + proof speedup vs Chromium</div></div>
      <div class="callout" style="border-left-color:#1d4ed8">Every exported PDF passes an independent Poppler oracle check.</div>
    </div>
    <div class="stack">
      <div class="card"><h3>2. Methodology</h3><p>Seven deterministic checks flatten transforms and paint z-order across semantic containers without ML heuristics.</p></div>
      <div class="figure-box"><img src="../assets/latency_chart.svg" style="width:430pt" alt="Latency"/></div>
      <div class="figure-box"><img src="../assets/arch_pipeline.svg" style="width:430pt" alt="Architecture"/></div>
    </div>
    <div class="stack">
      <div class="card"><h3>3. Conclusion &amp; Results</h3><p>Conclusion: Frame-level verification achieves 100% independent oracle pass rates on Stage 1 benchmarks with deterministic lockfile builds.</p></div>
      <table><thead><tr><th>Suite Tier</th><th>Median Latency</th><th>Oracle Pass</th></tr></thead><tbody>
        <tr><td>Executive Decks</td><td>14 ms</td><td>100%</td></tr>
        <tr><td>Data &amp; SVG Reports</td><td>18 ms</td><td>100%</td></tr>
        <tr><td>Briefs &amp; A1 Posters</td><td>21 ms</td><td>100%</td></tr>
      </tbody></table>
      <div class="callout" style="border-left-color:#15803d">A1 poster typography enforced cleanly above 14pt legibility floor.</div>
    </div>
  </div>
</section>"""
        )
    elif task.get("onepager_kind") == "cheatsheet":
        pages_html.append(
            """<section class="page">
  <h2 class="doc-title">Sculta-Doc Developer Cheatsheet</h2>
  <div class="cols-50">
    <div class="stack">
      <div class="card"><h3>Core Primitives</h3><p>Configure pages via <code>doc-setup(format, theme, min_font, version, status, date)</code>. Supports <code>slate-light</code> and <code>slate-dark</code> palettes.</p></div>
      <table><thead><tr><th>Primitive</th><th>Role</th></tr></thead><tbody>
        <tr><td>slide / section-page</td><td>16:9 / 4:3 frames</td></tr>
        <tr><td>cols / grid / stack</td><td>Multi-column / row flow</td></tr>
        <tr><td>figure-ref</td><td>Sidecar-verified assets</td></tr>
      </tbody></table>
    </div>
    <div class="stack">
      <div class="figure-box"><img src="../assets/arch_pipeline.svg" style="width:240pt" alt="Architecture"/><div class="caption">Architecture overview via #figure-ref</div></div>
      <div class="callout" style="border-left-color:#1d4ed8">Verify all outputs cleanly with <code>sculta-doc eval</code> before export.</div>
    </div>
  </div>
</section>"""
        )
    elif task.get("onepager_kind") == "kpi_wall":
        pages_html.append(
            """<section class="page">
  <div class="kicker">OPERATIONS</div>
  <h2 class="slide-title">Production Telemetry Wall</h2><hr class="divider"/>
  <div class="stack">
    <div class="cols-3">
      <div class="card"><div class="metric-val">99.98%</div><div class="muted">Cluster Uptime</div></div>
      <div class="card"><div class="metric-val">18,400/s</div><div class="muted">Peak Throughput</div></div>
      <div class="card"><div class="metric-val">12.4 ms</div><div class="muted">Eval p50 Latency</div></div>
    </div>
    <table><thead><tr><th>Subsystem</th><th>Latency p95</th><th>Errors (24h)</th><th>Status</th></tr></thead><tbody>
      <tr><td>Typst Host</td><td>24 ms</td><td>0</td><td>Nominal</td></tr>
      <tr><td>Frame Linter</td><td>3 ms</td><td>0</td><td>Nominal</td></tr>
      <tr><td>Sidecar Emitter</td><td>2 ms</td><td>0</td><td>Nominal</td></tr>
    </tbody></table>
    <div class="callout" style="border-left-color:#15803d">Zero critical Errors reported across all regional workers.</div>
  </div>
</section>"""
        )
    elif task.get("onepager_kind") == "release_final":
        pages_html.append(
            """<section class="page">
  <h2 class="doc-title">Sculta-Doc Release Attestation v1.0.0</h2>
  <div class="stack">
    <div class="callout" style="border-left-color:#15803d">Finalized milestone 1.0.0 pinned to immutable UTC date 2026-12-17.</div>
    <div class="cols-50">
      <div class="card"><h3>Source &amp; Assets</h3><p>Primary <code>.typ</code> specifications and local figures are hashed into <code>.sculta-lock.json</code> on finalization.</p></div>
      <div class="card"><h3>Lockfile Determinism</h3><p>Rebuilding locked Release 1.0.0 produces bit-identical PDF, SVG, and PNG deliverables regardless of host clock.</p></div>
    </div>
    <table><thead><tr><th>Artifact</th><th>Contract</th><th>State</th></tr></thead><tbody>
      <tr><td>Release Binary</td><td>45 MB stripped static fonts</td><td>Verified</td></tr>
      <tr><td>Attestation Lock</td><td>version=1.0.0 date=2026-12-17</td><td>Locked</td></tr>
      <tr><td>External Oracle</td><td>Poppler bbox + raster contrast</td><td>Passing</td></tr>
    </tbody></table>
  </div>
</section>"""
        )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<title>{html.escape(task["id"])}</title>
<style>
  @page {{ size: {w_pt}pt {h_pt}pt; margin: 0; }}
  * {{ box-sizing: border-box; }}
  html, body {{ margin: 0; padding: 0; background: {t["bg"]}; color: {t["ink"]}; font-family: "Helvetica Neue", Helvetica, Arial, sans-serif; font-size: {min_pt}pt; line-height: 1.72; -webkit-print-color-adjust: exact; print-color-adjust: exact; }}
  .page {{ width: {w_pt}pt; height: {h_pt}pt; padding: 36pt; background: {t["bg"]}; page-break-after: always; overflow: hidden; display: flex; flex-direction: column; }}
  .page:last-child {{ page-break-after: auto; }}
  .section-page {{ justify-content: center; }}
  .section-bar {{ border-left: 4pt solid {t["accent"]}; padding-left: 16pt; }}
  .section-bar h1 {{ font-size: 30pt; line-height: 1.35; margin: 0 0 14pt 0; }}
  .kicker {{ font-size: 11pt; line-height: 1.4; font-weight: 700; color: {t["accent"]}; letter-spacing: 0.08em; margin-bottom: 8pt; }}
  .slide-title {{ font-size: 22pt; line-height: 1.4; margin: 0 0 12pt 0; }}
  .doc-title {{ font-size: 18pt; line-height: 1.4; margin: 0 0 10pt 0; }}
  .summary {{ margin: 0 0 14pt 0; font-size: 10.5pt; line-height: 1.72; }}
  .divider {{ border: 0; border-top: 0.75pt solid {t["border"]}; margin: 0 0 14pt 0; width: 100%; }}
  .stack {{ display: flex; flex-direction: column; gap: 14pt; }}
  .cols-55 {{ display: grid; grid-template-columns: 55% 1fr; gap: 18pt; }}
  .cols-58 {{ display: grid; grid-template-columns: 58% 1fr; gap: 18pt; }}
  .cols-50 {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16pt; }}
  .cols-42 {{ display: grid; grid-template-columns: 42% 1fr; gap: 14pt; }}
  .cols-3 {{ display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 14pt; }}
  .card {{ background: {t["surface"]}; border: 0.75pt solid {t["border"]}; border-radius: 6pt; padding: 14pt; }}
  .card h3 {{ font-size: 13pt; line-height: 1.45; margin: 0 0 10pt 0; }}
  .card p {{ margin: 0; line-height: 1.72; }}
  .metric-val {{ font-size: 22pt; line-height: 1.35; font-weight: 700; color: {t["accent"]}; margin-bottom: 8pt; }}
  .muted {{ color: {t["muted"]}; font-size: 11pt; line-height: 1.55; }}
  .subtitle {{ font-size: 14pt; line-height: 1.55; margin: 0; }}
  .callout {{ background: {t["accent_soft"]}; border: 0.5pt solid {t["border"]}; border-left-width: 3pt; border-radius: 4pt; padding: 12pt; line-height: 1.68; }}
  table {{ width: 100%; border-collapse: collapse; font-size: {min_pt}pt; line-height: 1.65; }}
  th, td {{ border: 0.5pt solid {t["border"]}; padding: 8pt; text-align: left; line-height: 1.65; }}
  th {{ background: {t["accent_soft"]}; font-weight: 700; }}
  tbody tr:nth-child(odd) {{ background: {t["surface"]}; }}
  tbody tr:nth-child(even) {{ background: {t["bg"]}; }}
  .figure-box {{ text-align: center; }}
  .figure-box img {{ max-width: 100%; height: auto; display: block; margin: 0 auto; }}
  .caption {{ margin-top: 6pt; font-size: 10.5pt; color: {t["muted"]}; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.95em; }}
</style>
</head>
<body>
{"".join(pages_html)}
</body>
</html>
"""


def build_pptx_script(task: dict) -> str:
    w_pt, h_pt = _page_dims(task["format"])
    t = _theme_css(task["theme"])
    payload_py = pprint.pformat(task, width=100, sort_dicts=False)
    theme_py = pprint.pformat(t, width=100, sort_dicts=False)
    return f'''#!/usr/bin/env python3
"""Matched `python-pptx` generator for Gate 1 task `{task["id"]}`."""

import sys
from pathlib import Path
from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.util import Pt

TASK = {payload_py}
ASSETS_DIR = Path(__file__).resolve().parent.parent / "assets"
THEME = {theme_py}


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


def add_header(slide, title, kicker=None, w_pt={w_pt}):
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
    prs.slide_width = Pt({w_pt})
    prs.slide_height = Pt({h_pt})
    blank = prs.slide_layouts[6]
    min_pt = float(TASK["min_font_pt"])
    w_pt = {w_pt}
    h_pt = {h_pt}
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
'''


def main() -> None:
    _generate_assets()
    for d in (SCULTA_DIR, HTML_DIR, PPTX_DIR):
        d.mkdir(parents=True, exist_ok=True)

    suite_tasks = []
    for task in TASKS:
        tid = task["id"]
        typ_rel = f"fixtures/gate1/sculta/{tid}.typ"
        html_rel = f"fixtures/gate1/html/{tid}.html"
        pptx_rel = f"fixtures/gate1/pptx/{tid}.py"

        (ROOT / typ_rel).write_text(build_typ(task), encoding="utf-8")
        (ROOT / html_rel).write_text(build_html(task), encoding="utf-8")
        (ROOT / pptx_rel).write_text(build_pptx_script(task), encoding="utf-8")

        suite_tasks.append(
            {
                "id": tid,
                "category": task["category"],
                "format": task["format"],
                "theme": task["theme"],
                "min_pages": task["min_pages"],
                "min_font_pt": task["min_font_pt"],
                "prompt": task["prompt"],
                "required_terms": task["required_terms"],
                "sculta_fixture": typ_rel,
                "html_fixture": html_rel,
                "pptx_fixture": pptx_rel,
            }
        )

    suite = {
        "suite": "gate1_doc_20",
        "version": "1.0.0",
        "reference": "docs/04-benchmark-methodology.md#31-gate-1-suite--sculta-doc-vs-python-pptx--headless-chrome-htmlpdf-20-tasks",
        "oracle": "oracles/pdf_oracle.py",
        "pptx_oracle": "oracles/pptx_oracle.py",
        "tasks": suite_tasks,
    }
    SUITE_PATH.write_text(json.dumps(suite, indent=2) + "\n", encoding="utf-8")
    print(f"Generated {len(suite_tasks)} Gate 1 tasks and fixtures cleanly.")


if __name__ == "__main__":
    main()
