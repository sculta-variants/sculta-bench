#!/usr/bin/env python3
"""Deterministic generator for the 25-task Gate 2 benchmark suite and matched fixtures.

Generates:
- `suites/gate2_2d_25.json`
- `suites/gate2_2d_smoke.json`
- `fixtures/gate2/assets/part_bracket_3d.sculta`
- `fixtures/gate2/assets/part_bracket_ortho.svg`
- `fixtures/gate2/assets/part_bracket_ortho.svg.sculta-meta.json`
- `fixtures/gate2/sculta/<id>.pipe` (25)
- `fixtures/gate2/raw_svg/<id>.svg` (25)
- `fixtures/gate2/d2/<id>.d2` (16: figure, arch, wire)
- `fixtures/gate2/dot/<id>.dot` (12: figure, arch)
- `fixtures/gate2/ezdxf/<id>.py` (4: cad2d)

Usage:
    python3 fixtures/gate2/build_fixtures.py          # write/refresh all files
    python3 fixtures/gate2/build_fixtures.py --check  # verify byte-identical determinism
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

BENCH_ROOT = Path(os.path.abspath(__file__)).parent.parent.parent
FIXTURES_DIR = BENCH_ROOT / "fixtures" / "gate2"
SUITES_DIR = BENCH_ROOT / "suites"

SMOKE_IDS: tuple[str, ...] = (
    "fig_01_memory_hierarchy",
    "arch_01_multiregion_vpc",
    "plan_01_two_bed_apartment",
    "cad_01_mounting_bracket",
    "wire_03_mobile_checkout",
)

SUITE_REFERENCE = (
    "docs/04-benchmark-methodology.md"
    "#32-gate-2-suite--sculta-2d-vs-raw-llm-svg-mermaidd2--tikz-25-tasks"
)

THEMES: dict[str, dict[str, str]] = {
    "clean-light": {
        "bg": "#ffffff",
        "surface": "#f8fafc",
        "zone_fill": "#f1f5f9",
        "border": "#64748b",
        "primary_ink": "#0f172a",
        "muted_ink": "#334155",
        "accent": "#1d4ed8",
        "accent_ink": "#ffffff",
        "edge": "#334155",
        "callout_fill": "#eff6ff",
        "callout_stroke": "#2563eb",
        "wall": "#0f172a",
        "floor": "#f8fafc",
        "fixture_fill": "#e2e8f0",
        "hatch": "#94a3b8",
        "d2_theme": "0",
    },
    "clean-dark": {
        "bg": "#0f172a",
        "surface": "#1e293b",
        "zone_fill": "#172234",
        "border": "#64748b",
        "primary_ink": "#f8fafc",
        "muted_ink": "#cbd5e1",
        "accent": "#2563eb",
        "accent_ink": "#ffffff",
        "edge": "#94a3b8",
        "callout_fill": "#172554",
        "callout_stroke": "#60a5fa",
        "wall": "#e2e8f0",
        "floor": "#1e293b",
        "fixture_fill": "#334155",
        "hatch": "#64748b",
        "d2_theme": "201",
    },
    "blueprint": {
        "bg": "#0d2d53",
        "surface": "#133a68",
        "zone_fill": "#0f325b",
        "border": "#93c5fd",
        "primary_ink": "#f1f5f9",
        "muted_ink": "#cbd5e1",
        "accent": "#7dd3fc",
        "accent_ink": "#0b2444",
        "edge": "#bae6fd",
        "callout_fill": "#0b2444",
        "callout_stroke": "#7dd3fc",
        "wall": "#e0f2fe",
        "floor": "#133a68",
        "fixture_fill": "#1d4e89",
        "hatch": "#7dd3fc",
        "d2_theme": "201",
    },
}


# ---------------------------------------------------------------------------
# 1. Task Definitions (25 Tasks: 6 figure / 6 arch / 5 plan / 4 cad2d / 4 wire)
# ---------------------------------------------------------------------------


def _task(
    *,
    task_id: str,
    pack: str,
    category: str,
    theme: str,
    prompt: str,
    required_terms: list[str],
    oracle_opts: dict[str, Any],
    dxf_checks: dict[str, Any] | None = None,
    assets: list[str] | None = None,
) -> dict[str, Any]:
    min_font_px = 8.0 if pack in ("plan", "cad2d") else 9.0
    has_d2 = pack in ("figure", "arch", "wire")
    has_dot = pack in ("figure", "arch")
    has_ezdxf = pack == "cad2d"
    return {
        "id": task_id,
        "pack": pack,
        "category": category,
        "theme": theme,
        "prompt": prompt,
        "required_terms": required_terms,
        "min_font_px": min_font_px,
        "oracle_opts": oracle_opts,
        "dxf_checks": dxf_checks,
        "assets": assets if assets is not None else [],
        "sculta_fixture": f"fixtures/gate2/sculta/{task_id}.pipe",
        "raw_svg_fixture": f"fixtures/gate2/raw_svg/{task_id}.svg",
        "d2_fixture": f"fixtures/gate2/d2/{task_id}.d2" if has_d2 else None,
        "dot_fixture": f"fixtures/gate2/dot/{task_id}.dot" if has_dot else None,
        "ezdxf_fixture": f"fixtures/gate2/ezdxf/{task_id}.py" if has_ezdxf else None,
    }


TASKS: list[dict[str, Any]] = [
    # --- figure (6) ---
    _task(
        task_id="fig_01_memory_hierarchy",
        pack="figure",
        category="Technical & Scientific Figures",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme computer architecture diagram of a memory hierarchy "
            "showing CPU Registers, L1 Cache, L2 Cache, Main DRAM, and NVMe SSD connected in "
            "a top-to-bottom latency/capacity flow with labeled bandwidth and latency links, "
            "grouped into On-Die SRAM and Off-Die Storage zones."
        ),
        required_terms=["Registers", "L1 Cache", "DRAM", "NVMe"],
        oracle_opts={},
    ),
    _task(
        task_id="fig_02_fsm_protocol",
        pack="figure",
        category="Technical & Scientific Figures",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme finite-state machine diagram for a reliable transport "
            "handshake with states Closed, SynSent, Established, Closing, and TimeWait, "
            "connected by labeled transitions (SYN, SYN-ACK, FIN, Timeout) and a callout "
            "noting bounded exponential retry backoff."
        ),
        required_terms=["Closed", "SynSent", "Established", "TimeWait", "backoff"],
        oracle_opts={},
    ),
    _task(
        task_id="fig_03_optical_ray_path",
        pack="figure",
        category="Technical & Scientific Figures",
        theme="blueprint",
        prompt=(
            "Create a blueprint-theme optical bench schematic tracing a collimated beam "
            "left-to-right from a Laser Source through a Beam Collimator, Focusing Lens, "
            "Dichroic Mirror, and CMOS Detector, grouped into Illumination and Detection "
            "stages with wavelength and beam annotations."
        ),
        required_terms=["Laser", "Collimator", "Dichroic", "CMOS"],
        oracle_opts={},
    ),
    _task(
        task_id="fig_04_neural_transformer_block",
        pack="figure",
        category="Technical & Scientific Figures",
        theme="clean-dark",
        prompt=(
            "Create a dark-theme neural network block diagram of a decoder Transformer layer "
            "showing Token Embedding, LayerNorm, Multi-Head Attention, Feed-Forward MLP, and "
            "Output Logits connected with labeled tensor-flow arrows."
        ),
        required_terms=["Embedding", "LayerNorm", "Attention", "Logits"],
        oracle_opts={},
    ),
    _task(
        task_id="fig_05_free_body_diagram",
        pack="figure",
        category="Technical & Scientific Figures",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme mechanical free-body diagram of a cantilevered beam "
            "anchored to a fixed Cantilever Wall support at the left end, showing Applied Load "
            "(-450 N downward), Gravity Force, upward Support Reaction (+Ry), Reaction Moment "
            "(Mz), and horizontal Friction Force (-Fx) acting on the Beam Mass with labeled "
            "force vectors and a static Equilibrium note."
        ),
        required_terms=["Applied Load", "Gravity", "Reaction", "Equilibrium"],
        oracle_opts={},
    ),
    _task(
        task_id="fig_06_signal_dsp_chain",
        pack="figure",
        category="Technical & Scientific Figures",
        theme="clean-dark",
        prompt=(
            "Create a dark-theme digital signal processing pipeline diagram tracing an analog "
            "input through an Anti-Alias Filter, 16-bit ADC, FIR Decimator, FFT Analyzer, and "
            "Ring Buffer grouped into Analog Front-End and Digital Core stages with sample-rate labels."
        ),
        required_terms=["ADC", "Decimator", "FFT", "Buffer"],
        oracle_opts={},
    ),
    # --- arch (6) ---
    _task(
        task_id="arch_01_multiregion_vpc",
        pack="arch",
        category="System & Cloud Architecture",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme cloud architecture diagram for multi-region "
            "active-passive VPC Failover with an External Client, Edge DNS zone, Primary "
            "Region VPC (API Gateway, Order Service, Primary Postgres), and Standby Region VPC "
            "(Standby API, Replica Postgres) using encrypted cross-zone flows and HA replicas."
        ),
        required_terms=["Failover", "Gateway", "Postgres", "Standby"],
        oracle_opts={"max_crossings": 1},
    ),
    _task(
        task_id="arch_02_event_ingestion_pipeline",
        pack="arch",
        category="System & Cloud Architecture",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme event-driven telemetry ingestion architecture showing "
            "IoT Edge Devices feeding an Ingest Collector in a DMZ zone, routing over encrypted "
            "channels to a Kafka Broker queue, Stream Processor service, and Parquet Lake store "
            "inside a Private Analytics zone."
        ),
        required_terms=["Collector", "Kafka", "Processor", "Parquet"],
        oracle_opts={"max_crossings": 1},
    ),
    _task(
        task_id="arch_03_zero_trust_auth",
        pack="arch",
        category="System & Cloud Architecture",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme zero-trust authentication architecture showing a "
            "Workforce Client authenticating through an Identity Proxy in an Edge zone, "
            "verified by an OIDC Provider and Policy Engine in an Identity Core zone before "
            "reaching a Vault Secrets store over encrypted mTLS channels."
        ),
        required_terms=["Identity", "OIDC", "Policy", "Vault"],
        oracle_opts={"max_crossings": 1},
    ),
    _task(
        task_id="arch_04_microservice_mesh",
        pack="arch",
        category="System & Cloud Architecture",
        theme="clean-dark",
        prompt=(
            "Create a dark-theme microservice mesh architecture showing a Mobile App entering "
            "an Ingress Envoy gateway in a Public zone, routing encrypted gRPC traffic to "
            "Catalog Service, Checkout Service, Payment Queue, and Ledger DB inside a Private "
            "Mesh zone with high-availability replicas."
        ),
        required_terms=["Envoy", "Catalog", "Checkout", "Ledger"],
        oracle_opts={"max_crossings": 2},
    ),
    _task(
        task_id="arch_05_cicd_supply_chain",
        pack="arch",
        category="System & Cloud Architecture",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme secure CI/CD software supply-chain architecture with "
            "a Developer pushing to a Git Forge in a Dev zone, triggering a Build Runner and "
            "SBOM Signer in a Hardened Build zone, publishing signed artifacts to an OCI "
            "Registry and Deploy Controller in a Production zone."
        ),
        required_terms=["Forge", "Runner", "SBOM", "Registry"],
        oracle_opts={"max_crossings": 1},
    ),
    _task(
        task_id="arch_06_multi_tenant_saas",
        pack="arch",
        category="System & Cloud Architecture",
        theme="clean-dark",
        prompt=(
            "Create a dark-theme multi-tenant SaaS architecture showing a Tenant Admin "
            "connecting via an Edge Router to a Tenant API and Billing Worker in a Shared "
            "Control Plane, dispatching isolated encrypted queries to a Shard Router and "
            "Tenant Store in a Data Plane."
        ),
        required_terms=["Tenant", "Control Plane", "Billing", "Shard"],
        oracle_opts={"max_crossings": 2},
    ),
    # --- plan (5) ---
    _task(
        task_id="plan_01_two_bed_apartment",
        pack="plan",
        category="Architectural Floor Plans",
        theme="blueprint",
        prompt=(
            "Create a blueprint-theme architectural floor plan in meters for a compact "
            "two-bedroom apartment with an Entry Hallway (exterior egress door), Living Room, "
            "Primary Bedroom, Second Bedroom, and Bathroom, including furniture fixtures, "
            "interior doors with swing arcs, exterior windows, and wall dimensions."
        ),
        required_terms=["Hallway", "Living Room", "Primary Bedroom", "Bathroom"],
        oracle_opts={"check_plan_egress": True, "min_door_px": 56.0},
    ),
    _task(
        task_id="plan_02_maker_workshop_egress",
        pack="plan",
        category="Architectural Floor Plans",
        theme="blueprint",
        prompt=(
            "Create a blueprint-theme architectural floor plan in meters for a maker workshop "
            "with an Egress Corridor (two exterior exit doors), CNC Bay, Electronics Bench "
            "room, and Tool Storage room, including workbenches, unobstructed egress paths, "
            "interior doors, windows, and exterior wall dimensions."
        ),
        required_terms=["Egress Corridor", "CNC Bay", "Electronics", "Storage"],
        oracle_opts={"check_plan_egress": True, "min_door_px": 56.0},
    ),
    _task(
        task_id="plan_03_server_room_aisles",
        pack="plan",
        category="Architectural Floor Plans",
        theme="blueprint",
        prompt=(
            "Create a blueprint-theme architectural floor plan in meters for a small server "
            "suite with an Access Vestibule (exterior egress door), Cold Aisle server hall "
            "with dual rack banks, and UPS Power Room, showing unobstructed maintenance "
            "aisles, wide doors, and room dimensions."
        ),
        required_terms=["Vestibule", "Cold Aisle", "Rack", "UPS"],
        oracle_opts={"check_plan_egress": True, "min_door_px": 56.0},
    ),
    _task(
        task_id="plan_04_conference_booth",
        pack="plan",
        category="Architectural Floor Plans",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme architectural floor plan in meters for a trade-show "
            "conference booth with an Entry Promenade (wide exterior entrance), Demo Stage, "
            "Meeting Lounge, and AV Closet, including demo kiosks, clear circulation paths, "
            "doorways, and overall booth dimensions."
        ),
        required_terms=["Promenade", "Demo Stage", "Lounge", "Closet"],
        oracle_opts={"check_plan_egress": True, "min_door_px": 56.0},
    ),
    _task(
        task_id="plan_05_wet_lab_suite",
        pack="plan",
        category="Architectural Floor Plans",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme architectural floor plan in meters for a chemistry "
            "wet-lab suite featuring a Safety Corridor with exterior egress, Analysis Lab "
            "with fume bench, Prep Room, and Cold Storage, showing accessible doorways, "
            "bench clearances, windows, and overall dimensions."
        ),
        required_terms=["Safety Corridor", "Analysis Lab", "Prep Room", "Cold Storage"],
        oracle_opts={"check_plan_egress": True, "min_door_px": 56.0},
    ),
    # --- cad2d (4) ---
    _task(
        task_id="cad_01_mounting_bracket",
        pack="cad2d",
        category="Mechanical 2D & Callouts",
        theme="blueprint",
        prompt=(
            "Create a blueprint-theme 1:1 millimeter mechanical engineering drawing on an A4 "
            "sheet of an L-profile aluminum mounting bracket with a 120.0 mm base, 4 mm corner "
            "fillets, two 12 mm mounting bores spaced 80.0 mm apart with centerlines, ANSI31 "
            "section hatching, linear and R6.0 radial dimensions, and a 6061-T6 material callout."
        ),
        required_terms=["120.0", "80.0", "R6.0", "6061-T6"],
        oracle_opts={},
        dxf_checks={
            "expected_insunits": 4,
            "min_entities": 4,
            "require_closed_contour": True,
            "require_dimensions": True,
            "expected_measurements": [120.0, 80.0, 6.0],
            "measurement_tol": 0.2,
            "required_terms": ["120.0", "80.0", "R6.0", "6061-T6"],
        },
    ),
    _task(
        task_id="cad_02_enclosure_panel_cutouts",
        pack="cad2d",
        category="Mechanical 2D & Callouts",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme 1:1 millimeter mechanical engineering drawing on an A4 "
            "sheet of a laser-cut 160.0 mm anodized enclosure front panel with four corner "
            "fastener holes on a 130.0 mm horizontal span, two 16.0 mm circular connector "
            "ports with centerlines, linear and diameter dimensions, and a 5052-H32 callout."
        ),
        required_terms=["160.0", "130.0", "16.0", "5052-H32"],
        oracle_opts={},
        dxf_checks={
            "expected_insunits": 4,
            "min_entities": 4,
            "require_closed_contour": True,
            "require_dimensions": True,
            "expected_measurements": [160.0, 130.0, 16.0],
            "measurement_tol": 0.2,
            "required_terms": ["160.0", "130.0", "16.0", "5052-H32"],
        },
    ),
    _task(
        task_id="cad_03_exploded_3d_proj",
        pack="cad2d",
        category="Mechanical 2D & Callouts",
        theme="blueprint",
        prompt=(
            "Create a blueprint-theme 1:1 millimeter exploded assembly callout sheet on an A4 "
            "sheet combining the provided orthographic bracket elevation SVG (dimensioning its "
            "50.0 mm bore pitch from the reference anchors) above a 100.0 mm mating gasket "
            "plate with aligned 10 mm bores, centerlines, R5.0 radial dimension, and an "
            "Assembly callout."
        ),
        required_terms=["50.0", "100.0", "R5.0", "Assembly"],
        oracle_opts={},
        dxf_checks={
            "expected_insunits": 4,
            "min_entities": 4,
            "require_closed_contour": True,
            "require_dimensions": True,
            "expected_measurements": [50.0, 100.0, 5.0],
            "measurement_tol": 0.2,
            "required_terms": ["50.0", "100.0", "R5.0", "Assembly"],
        },
        assets=[
            "assets/part_bracket_3d.sculta",
            "assets/part_bracket_ortho.svg",
            "assets/part_bracket_ortho.svg.sculta-meta.json",
        ],
    ),
    _task(
        task_id="cad_04_flange_bolt_circle",
        pack="cad2d",
        category="Mechanical 2D & Callouts",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme 1:1 millimeter mechanical drawing on an A4 sheet of "
            "an octagonal 110.0 mm pipe flange plate featuring a 40 mm central bore (R20.0) "
            "and four symmetric 10 mm perimeter bolt holes on a 76.0 mm horizontal bolt pitch "
            "with centerlines, cross-hatching, linear and radial dimensions, and a 316L callout."
        ),
        required_terms=["110.0", "76.0", "R20.0", "316L"],
        oracle_opts={},
        dxf_checks={
            "expected_insunits": 4,
            "min_entities": 4,
            "require_closed_contour": True,
            "require_dimensions": True,
            "expected_measurements": [110.0, 76.0, 20.0],
            "measurement_tol": 0.2,
            "required_terms": ["110.0", "76.0", "R20.0", "316L"],
        },
    ),
    # --- wire (4) ---
    _task(
        task_id="wire_01_saas_onboarding_modal",
        pack="wire",
        category="UI Wireframes",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme SaaS onboarding wireframe showing a Workspace Setup "
            "modal (Workspace Name input, Work Email input, primary Create Workspace button, "
            "and secondary Skip Setup button) linked to a Welcome Checklist desktop screen "
            "with accessible 48px-tall controls."
        ),
        required_terms=["Workspace", "Email", "Create Workspace", "Skip Setup"],
        oracle_opts={
            "min_target_px": 48.0,
            "target_labels": [
                "Workspace Name",
                "Work Email",
                "Create Workspace",
                "Skip Setup",
            ],
        },
    ),
    _task(
        task_id="wire_02_settings_split_pane",
        pack="wire",
        category="UI Wireframes",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme desktop settings wireframe featuring a Settings "
            "screen with vertical sidebar navigation (Profile, Security, Billing), API Key "
            "input, Webhook URL input, Save Changes button, and Rotate Key button flowing "
            "to a Confirmation modal."
        ),
        required_terms=["Security", "Webhook", "Save Changes", "Rotate Key"],
        oracle_opts={
            "min_target_px": 40.0,
            "target_labels": ["Save Changes", "Rotate Key"],
        },
    ),
    _task(
        task_id="wire_03_mobile_checkout",
        pack="wire",
        category="UI Wireframes",
        theme="clean-light",
        prompt=(
            "Create a clean light-theme two-screen mobile checkout wireframe showing a "
            "Payment screen (Cardholder Name input, Promo Code input, and Pay Now button) "
            "transitioning via a labeled flow link to an Order Receipt screen with a "
            "Track Order button, all using accessible 48px-tall controls."
        ),
        required_terms=["Payment", "Promo", "Pay Now", "Track Order"],
        oracle_opts={
            "min_target_px": 48.0,
            "target_labels": [
                "Cardholder Name",
                "Promo Code",
                "Pay Now",
                "Track Order",
            ],
        },
    ),
    _task(
        task_id="wire_04_observability_dashboard",
        pack="wire",
        category="UI Wireframes",
        theme="clean-dark",
        prompt=(
            "Create a dark-theme observability dashboard wireframe showing an Incident "
            "Console desktop screen with top navigation (Metrics, Logs, Traces), a PromQL "
            "Query field, Run Query button, and Acknowledge button transitioning to an "
            "Alert Detail screen with high-contrast accessible controls."
        ),
        required_terms=["Incident", "PromQL", "Run Query", "Acknowledge"],
        oracle_opts={
            "min_target_px": 40.0,
            "target_labels": ["Acknowledge", "Run Query"],
        },
    ),
]


# ---------------------------------------------------------------------------
# 2. Projection Asset, 3D Source & Sidecar for `cad_03_exploded_3d_proj`
# ---------------------------------------------------------------------------

PART_BRACKET_3D_SCULTA = (
    'units("mm")\n'
    "plate = box(100, 50, 12) | move(50, 25, 6)\n"
    "recess = box(20, 16, 16) | move(50, 25, 6)\n"
    "bore_a = cyl(6, 16, segs=32, axis=z) | move(25, 25, 6)\n"
    "bore_b = cyl(6, 16, segs=32, axis=z) | move(75, 25, 6)\n"
    "bracket = plate | cut(recess) | cut(bore_a) | cut(bore_b)\n"
)

# Exact TOP (X-Y) orthographic silhouette loops extracted once from
# `sculta 0.4.8-dev draw --unit mm` on `PART_BRACKET_3D_SCULTA`
# (WT=ok, NM=0, g=3, vol=53463.071 mm^3) and frozen offline for determinism.
PART_BRACKET_OUTLINE_LOOP: tuple[tuple[float, float], ...] = (
    (0.0, 0.0),
    (0.0, 50.0),
    (100.0, 50.0),
    (100.0, 0.0),
)
PART_BRACKET_RECESS_LOOP: tuple[tuple[float, float], ...] = (
    (40.0, 17.0),
    (40.0, 33.0),
    (60.0, 33.0),
    (60.0, 17.0),
)
PART_BRACKET_BORE_A_LOOP: tuple[tuple[float, float], ...] = (
    (19.0, 25.0),
    (19.115, 23.83),
    (19.457, 22.704),
    (20.011, 21.667),
    (20.757, 20.757),
    (21.667, 20.011),
    (22.704, 19.457),
    (23.83, 19.115),
    (25.0, 19.0),
    (26.17, 19.115),
    (27.296, 19.457),
    (28.333, 20.011),
    (29.243, 20.757),
    (29.989, 21.667),
    (30.543, 22.704),
    (30.885, 23.83),
    (31.0, 25.0),
    (30.885, 26.17),
    (30.543, 27.296),
    (29.989, 28.333),
    (29.243, 29.243),
    (28.333, 29.989),
    (27.296, 30.543),
    (26.17, 30.885),
    (25.0, 31.0),
    (23.83, 30.885),
    (22.704, 30.543),
    (21.667, 29.989),
    (20.757, 29.243),
    (20.011, 28.333),
    (19.457, 27.296),
    (19.115, 26.17),
)
PART_BRACKET_BORE_B_LOOP: tuple[tuple[float, float], ...] = (
    (69.0, 25.0),
    (69.115, 23.83),
    (69.457, 22.704),
    (70.011, 21.667),
    (70.757, 20.757),
    (71.667, 20.011),
    (72.704, 19.457),
    (73.83, 19.115),
    (75.0, 19.0),
    (76.17, 19.115),
    (77.296, 19.457),
    (78.333, 20.011),
    (79.243, 20.757),
    (79.989, 21.667),
    (80.543, 22.704),
    (80.885, 23.83),
    (81.0, 25.0),
    (80.885, 26.17),
    (80.543, 27.296),
    (79.989, 28.333),
    (79.243, 29.243),
    (78.333, 29.989),
    (77.296, 30.543),
    (76.17, 30.885),
    (75.0, 31.0),
    (73.83, 30.885),
    (72.704, 30.543),
    (71.667, 29.989),
    (70.757, 29.243),
    (70.011, 28.333),
    (69.457, 27.296),
    (69.115, 26.17),
)


def _loop_to_svg_path_d(
    pts: tuple[tuple[float, float], ...], ox: float = 0.0, oy: float = 0.0
) -> str:
    head = f"M {ox + pts[0][0]:g} {oy + pts[0][1]:g}"
    rest = " ".join(f"L {ox + px:g} {oy + py:g}" for px, py in pts[1:])
    return f"{head} {rest} Z"


def build_projection_assets() -> tuple[bytes, bytes, bytes]:
    """Build deterministic 3D source, 100x50 mm TOP orthographic SVG, and sidecar."""
    sculta_3d_bytes = PART_BRACKET_3D_SCULTA.encode("utf-8")
    source_sha256 = hashlib.sha256(sculta_3d_bytes).hexdigest()

    svg_text = (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50" viewBox="0 0 100 50">\n'
        f'  <path d="{_loop_to_svg_path_d(PART_BRACKET_OUTLINE_LOOP)}" '
        'fill="none" stroke="#111111" stroke-width="0.8"/>\n'
        f'  <path d="{_loop_to_svg_path_d(PART_BRACKET_RECESS_LOOP)}" '
        'fill="none" stroke="#111111" stroke-width="0.6"/>\n'
        f'  <path d="{_loop_to_svg_path_d(PART_BRACKET_BORE_A_LOOP)}" '
        'fill="none" stroke="#111111" stroke-width="0.6"/>\n'
        f'  <path d="{_loop_to_svg_path_d(PART_BRACKET_BORE_B_LOOP)}" '
        'fill="none" stroke="#111111" stroke-width="0.6"/>\n'
        "</svg>\n"
    )
    svg_bytes = svg_text.encode("utf-8")
    meta_obj = {
        "schema_version": "1.0",
        "producer": {
            "tool": "sculta",
            "version": "0.4.8-dev",
            "source_sha256": source_sha256,
        },
        "artifact_path": "part_bracket_ortho.svg",
        "format": "svg",
        "units": "mm",
        "bounds": {
            "width": 100.0,
            "height": 50.0,
            "intrinsic_px": None,
        },
        "semantic_anchors": {
            "outline": {
                "bbox": [0.0, 0.0, 100.0, 50.0],
                "center": [50.0, 25.0],
                "ports": {},
            },
            "recess": {
                "bbox": [40.0, 17.0, 60.0, 33.0],
                "center": [50.0, 25.0],
                "ports": {},
            },
            "bore_a": {
                "bbox": [19.0, 19.0, 31.0, 31.0],
                "center": [25.0, 25.0],
                "ports": {},
            },
            "bore_b": {
                "bbox": [69.0, 19.0, 81.0, 31.0],
                "center": [75.0, 25.0],
                "ports": {},
            },
        },
        "palette_tokens": {},
        "safe_zones": [],
        "timing_cues": [],
        "keepouts_3d": [],
    }
    meta_bytes = (json.dumps(meta_obj, indent=2) + "\n").encode("utf-8")
    return sculta_3d_bytes, svg_bytes, meta_bytes


# ---------------------------------------------------------------------------
# 3. Sculta-Pipe v0.2 Fixtures (25)
# ---------------------------------------------------------------------------

SCULTA_SOURCES: dict[str, str] = {
    # --- figure (6) ---
    "fig_01_memory_hierarchy": """\
pack("figure")
units("px")
theme("clean-light")

on_die = zone("On-Die SRAM", sublabel="sub-nanosecond") {
    regs = node("CPU Registers", sublabel="0.3 ns | 1 KB")
    l1 = box("L1 Cache", sublabel="1 ns | 64 KB") | south_of(regs, gap=52) | align_x(regs)
    l2 = box("L2 Cache", sublabel="4 ns | 1 MB") | south_of(l1, gap=52) | align_x(l1)
}

off_die = zone("Off-Die Storage", sublabel="high capacity") | south_of(on_die, gap=68) | align_x(on_die) {
    dram = box("Main DRAM", sublabel="65 ns | 64 GB")
    nvme = box("NVMe SSD", sublabel="80 us | 4 TB") | south_of(dram, gap=56) | align_x(dram)
}

arrow(regs.south -> l1.north, role="flow", label="1 cycle")
arrow(l1.south -> l2.north, role="flow", label="128 B/cyc")
route(l2.south -> dram.north, role="flow", label="64 GB/s")
arrow(dram.south -> nvme.north, role="flow", label="PCIe Gen5")
""",
    "fig_02_fsm_protocol": """\
pack("figure")
units("px")
theme("clean-light")

closed = node("Closed", sublabel="idle")
syn_sent = box("SynSent", sublabel="await ACK") | east_of(closed, gap=88) | align_y(closed)
established = box("Established", sublabel="data stream") | east_of(syn_sent, gap=92) | align_y(syn_sent)
closing = box("Closing", sublabel="drain TX") | south_of(established, gap=76) | align_x(established)
time_wait = box("TimeWait", sublabel="2x MSL") | west_of(closing, gap=92) | align_y(closing)
callout("Retry Policy: max 5, exp backoff") | south_of(closed, gap=76) | align_x(closed)

arrow(closed.east -> syn_sent.west, role="flow", label="SYN")
arrow(syn_sent.east -> established.west, role="flow", label="SYN-ACK")
arrow(established.south -> closing.north, role="flow", label="FIN")
arrow(closing.west -> time_wait.east, role="flow", label="FIN-ACK")
route(time_wait.north -> closed.south, role="causal", label="Timeout")
""",
    "fig_03_optical_ray_path": """\
pack("figure")
units("px")
theme("blueprint")

illum = zone("Illumination Stage", sublabel="532 nm CW") {
    laser = node("Laser Source", sublabel="532 nm / 50 mW")
    coll = box("Beam Collimator", sublabel="f = 50 mm") | east_of(laser, gap=76) | align_y(laser)
    lens = box("Focusing Lens", sublabel="NA 0.45") | east_of(coll, gap=76) | align_y(coll)
}

detect = zone("Detection Stage", sublabel="confocal") | east_of(illum, gap=84) | align_y(illum) {
    dichroic = box("Dichroic Mirror", sublabel="550 nm LP")
    cmos = node("CMOS Detector", sublabel="16-bit 4K") | east_of(dichroic, gap=76) | align_y(dichroic)
}

callout("Beam waist: 1.2 um at sample") | south_of(detect, gap=36) | align_left(detect)

arrow(laser.east -> coll.west, role="flow", label="532 nm")
arrow(coll.east -> lens.west, role="flow", label="collimated")
route(lens.east -> dichroic.west, role="flow", label="focused")
arrow(dichroic.east -> cmos.west, role="flow", label="emission")
""",
    "fig_04_neural_transformer_block": """\
pack("figure")
units("px")
theme("clean-dark")

embed = node("Token Embedding", sublabel="[B, T, d_model]")
ln1 = box("LayerNorm 1", sublabel="RMSNorm") | east_of(embed, gap=76) | align_y(embed)
attn = box("Multi-Head Attention", sublabel="causal mask") | east_of(ln1, gap=84) | align_y(ln1)
mlp = box("Feed-Forward MLP", sublabel="SwiGLU 4x") | south_of(attn, gap=76) | align_x(attn)
ln2 = box("LayerNorm 2", sublabel="final norm") | west_of(mlp, gap=84) | align_y(mlp)
logits = node("Output Logits", sublabel="[B, T, vocab]") | west_of(ln2, gap=76) | align_y(ln2)

arrow(embed.east -> ln1.west, role="flow", label="tokens")
arrow(ln1.east -> attn.west, role="flow", label="QKV")
arrow(attn.south -> mlp.north, role="flow", label="resid + attn")
arrow(mlp.west -> ln2.east, role="flow", label="resid + mlp")
arrow(ln2.west -> logits.east, role="flow", label="LM head")
""",
    "fig_05_free_body_diagram": """\
pack("figure")
units("px")
theme("clean-light")

wall = box("Cantilever Wall", sublabel="fixed support")
moment = node("Reaction Moment", sublabel="Mz = 900 N-m") | north_of(wall, gap=72) | align_x(wall)
reaction = node("Support Reaction", sublabel="Ry = 568 N") | south_of(wall, gap=72) | align_x(wall)
beam = box("Beam Mass", sublabel="m = 12 kg | L = 2 m") | east_of(wall, gap=84) | align_y(wall)
load = node("Applied Load", sublabel="F = 450 N") | north_of(beam, gap=72) | align_x(beam)
gravity = node("Gravity Force", sublabel="mg = 118 N") | south_of(beam, gap=72) | align_x(beam)
friction = node("Friction Force", sublabel="Fx = 95 N") | east_of(beam, gap=92) | align_y(beam)
callout("Static Equilibrium: sum F = 0, sum M = 0") | east_of(gravity, gap=44) | align_y(gravity)

arrow(moment.south -> wall.north, role="causal", label="Mz")
arrow(reaction.north -> wall.south, role="causal", label="+Ry")
arrow(wall.east -> beam.west, role="flow", label="fixed")
arrow(load.south -> beam.north, role="causal", label="-450 N")
arrow(beam.south -> gravity.north, role="causal", label="-mg")
arrow(friction.west -> beam.east, role="causal", label="-Fx")
""",
    "fig_06_signal_dsp_chain": """\
pack("figure")
units("px")
theme("clean-dark")

analog = zone("Analog Front-End", sublabel="low-noise") {
    aaf = box("Anti-Alias Filter", sublabel="fc = 20 kHz")
    adc = node("16-bit ADC", sublabel="96 kS/s") | east_of(aaf, gap=76) | align_y(aaf)
}

digital = zone("Digital Core", sublabel="fixed-point") | east_of(analog, gap=84) | align_y(analog) {
    dec = box("FIR Decimator", sublabel="4x / 24 kS/s")
    fft = box("FFT Analyzer", sublabel="1024-pt Hann") | east_of(dec, gap=76) | align_y(dec)
    buf = node("Ring Buffer", sublabel="DMA 64 KB") | east_of(fft, gap=76) | align_y(fft)
}

arrow(aaf.east -> adc.west, role="flow", label="V_in")
route(adc.east -> dec.west, role="flow", label="96 kS/s")
arrow(dec.east -> fft.west, role="flow", label="24 kS/s")
arrow(fft.east -> buf.west, role="flow", label="bins")
""",
    # --- arch (6) ---
    "arch_01_multiregion_vpc": """\
pack("arch")
units("px")
theme("clean-light")

client = actor("External Client", external=true)

edge = zone("Edge DNS", trust="dmz") | east_of(client, gap=72) | align_y(client) {
    dns = service("Geo Failover DNS", replicas=2, ha=true, spof=false)
}

primary = zone("Primary Region VPC", trust="private") | east_of(edge, gap=88) | align_top(edge) {
    gw = service("API Gateway", replicas=3, ha=true, spof=false)
    orders = service("Order Service", replicas=3, ha=true, spof=false) | east_of(gw, gap=72) | align_y(gw)
    pg_pri = store("Primary Postgres", engine="pg17", encrypted=true, replicas=2, ha=true) | east_of(orders, gap=72) | align_y(orders)
}

standby = zone("Standby Region VPC", trust="private-dr") | south_of(primary, gap=72) | align_left(primary) {
    dr_api = service("Standby API", replicas=2, ha=true, spof=false)
    pg_rep = store("Replica Postgres", engine="pg17", encrypted=true, replicas=2, ha=true) | east_of(dr_api, gap=140) | align_y(dr_api)
}

flow(client.east -> dns.west, protocol="https", encrypted=true, label="TLS 1.3")
flow(dns.east -> gw.west, protocol="https", encrypted=true, label="active")
flow(dns.south -> dr_api.west, protocol="https", encrypted=true, label="failover")
flow(gw.east -> orders.west, protocol="grpc", encrypted=true, label="mTLS")
flow(orders.east -> pg_pri.west, protocol="sql", encrypted=true, label="write")
flow(pg_pri.south -> pg_rep.north, protocol="wal", encrypted=true, label="WAL sync")
flow(dr_api.east -> pg_rep.west, protocol="sql", encrypted=true, label="read")
""",
    "arch_02_event_ingestion_pipeline": """\
pack("arch")
units("px")
theme("clean-light")

iot = actor("IoT Edge Devices", external=true)

dmz = zone("DMZ Ingest", trust="dmz") | east_of(iot, gap=72) | align_y(iot) {
    collector = service("Ingest Collector", replicas=3, ha=true, spof=false)
}

analytics = zone("Private Analytics", trust="private") | east_of(dmz, gap=84) | align_y(dmz) {
    kafka = queue("Kafka Broker", replicas=3, ha=true)
    proc = service("Stream Processor", replicas=4, ha=true, spof=false) | east_of(kafka, gap=76) | align_y(kafka)
    lake = store("Parquet Lake", engine="iceberg", encrypted=true, replicas=3, ha=true) | east_of(proc, gap=76) | align_y(proc)
}

flow(iot.east -> collector.west, protocol="mqtts", encrypted=true, label="MQTTS")
flow(collector.east -> kafka.west, protocol="kafka", encrypted=true, label="publish")
flow(kafka.east -> proc.west, protocol="kafka", encrypted=true, label="consume")
flow(proc.east -> lake.west, protocol="s3", encrypted=true, label="flush")
""",
    "arch_03_zero_trust_auth": """\
pack("arch")
units("px")
theme("clean-light")

user = actor("Workforce Client", external=true)

edge = zone("Edge Perimeter", trust="dmz") | east_of(user, gap=72) | align_y(user) {
    proxy = service("Identity Proxy", replicas=2, ha=true, spof=false)
}

id_core = zone("Identity Core", trust="private") | east_of(edge, gap=84) | align_y(edge) {
    oidc = service("OIDC Provider", replicas=2, ha=true, spof=false)
    policy = service("Policy Engine", replicas=2, ha=true, spof=false) | south_of(oidc, gap=64) | align_x(oidc)
    vault = store("Vault Secrets", engine="vault", encrypted=true, replicas=3, ha=true) | east_of(policy, gap=84) | align_y(policy)
}

flow(user.east -> proxy.west, protocol="https", encrypted=true, label="TLS 1.3")
flow(proxy.east -> oidc.west, protocol="oidc", encrypted=true, label="JWT check")
flow(oidc.south -> policy.north, protocol="grpc", encrypted=true, label="claims")
flow(policy.east -> vault.west, protocol="mtls", encrypted=true, label="lease")
""",
    "arch_04_microservice_mesh": """\
pack("arch")
units("px")
theme("clean-dark")

mobile = actor("Mobile App", external=true)

pub = zone("Public Edge", trust="dmz") | east_of(mobile, gap=80) | align_y(mobile) {
    envoy = service("Ingress Envoy", replicas=3, ha=true, spof=false)
}

mesh = zone("Private Mesh", trust="private") | east_of(pub, gap=112) | align_y(pub) {
    catalog = service("Catalog Service", replicas=3, ha=true, spof=false)
    checkout = service("Checkout Service", replicas=3, ha=true, spof=false) | south_of(catalog, gap=68) | align_x(catalog)
    pay_q = queue("Payment Queue", replicas=3, ha=true) | east_of(checkout, gap=84) | align_y(checkout)
    ledger = store("Ledger DB", engine="pg17", encrypted=true, replicas=2, ha=true) | east_of(catalog, gap=84) | align_y(catalog)
}

flow(mobile.east -> envoy.west, protocol="https", encrypted=true, label="HTTPS")
flow(envoy.east -> catalog.west, protocol="grpc", encrypted=true, label="browse")
flow(envoy.east -> checkout.west, protocol="grpc", encrypted=true, label="order")
flow(catalog.east -> ledger.west, protocol="sql", encrypted=true, label="stock")
flow(checkout.east -> pay_q.west, protocol="amqp", encrypted=true, label="charge")
flow(pay_q.north -> ledger.south, protocol="sql", encrypted=true, label="settle")
""",
    "arch_05_cicd_supply_chain": """\
pack("arch")
units("px")
theme("clean-light")

dev = actor("Developer", external=true)

dev_z = zone("Dev Zone", trust="dev") | east_of(dev, gap=68) | align_y(dev) {
    forge = service("Git Forge", replicas=2, ha=true, spof=false)
}

build_z = zone("Hardened Build", trust="build") | east_of(dev_z, gap=80) | align_y(dev_z) {
    runner = service("Build Runner", replicas=4, ha=true, spof=false)
    signer = service("SBOM Signer", replicas=2, ha=true, spof=false) | east_of(runner, gap=72) | align_y(runner)
}

prod_z = zone("Production", trust="prod") | east_of(build_z, gap=80) | align_y(build_z) {
    reg = store("OCI Registry", engine="oci", encrypted=true, replicas=3, ha=true)
    deploy = service("Deploy Controller", replicas=2, ha=true, spof=false) | south_of(reg, gap=60) | align_x(reg)
}

flow(dev.east -> forge.west, protocol="ssh", encrypted=true, label="git push")
flow(forge.east -> runner.west, protocol="https", encrypted=true, label="webhook")
flow(runner.east -> signer.west, protocol="grpc", encrypted=true, label="attest")
flow(signer.east -> reg.west, protocol="https", encrypted=true, label="push oci")
flow(reg.south -> deploy.north, protocol="https", encrypted=true, label="verify")
""",
    "arch_06_multi_tenant_saas": """\
pack("arch")
units("px")
theme("clean-dark")

admin = actor("Tenant Admin", external=true)

cp = zone("Control Plane", trust="control") | east_of(admin, gap=72) | align_y(admin) {
    router = service("Edge Router", replicas=3, ha=true, spof=false)
    t_api = service("Tenant API", replicas=3, ha=true, spof=false) | east_of(router, gap=76) | align_y(router)
    billing = service("Billing Worker", replicas=2, ha=true, spof=false) | south_of(t_api, gap=64) | align_x(t_api)
}

dp = zone("Data Plane", trust="data") | east_of(cp, gap=84) | align_y(cp) {
    shard = service("Shard Router", replicas=3, ha=true, spof=false)
    t_store = store("Tenant Store", engine="pg17", encrypted=true, replicas=3, ha=true) | south_of(shard, gap=64) | align_x(shard)
}

flow(admin.east -> router.west, protocol="https", encrypted=true, label="HTTPS")
flow(router.east -> t_api.west, protocol="grpc", encrypted=true, label="authz")
flow(t_api.south -> billing.north, protocol="grpc", encrypted=true, label="meter")
flow(t_api.east -> shard.west, protocol="mtls", encrypted=true, label="dispatch")
flow(shard.south -> t_store.north, protocol="sql", encrypted=true, label="tenant sql")
""",
    # --- plan (5) ---
    "plan_01_two_bed_apartment": """\
pack("plan")
units("m")
theme("blueprint")

hall = corridor("Entry Hallway", w=1.6, h=6.4, min_width=1.0)
living = room("Living Room", w=4.4, h=3.4, min_area=12.0, target_area=15.0) | east_of(hall, flush=true) | align_top(hall) {
    sofa = fixture("Sofa", x=2.2, y=0.6, w=1.8, h=0.8)
}
bath = room("Bathroom", w=2.2, h=3.0, min_area=5.0, target_area=6.6) | south_of(living, flush=true) | align_left(living)
bed2 = room("Second Bedroom", w=2.2, h=3.0, min_area=5.5, target_area=6.6) | east_of(bath, flush=true) | align_top(bath)
bed1 = room("Primary Bedroom", w=3.8, h=3.6, min_area=11.0, target_area=13.7) | west_of(hall, flush=true) | align_top(hall) {
    bed = fixture("Queen Bed", x=0.4, y=0.6, w=1.6, h=1.8)
}

door(on=hall, side="south", at=0.3, width=0.95, swing="out", egress=true)
door(between=[hall, living], side="east", at=1.2, width=0.90, swing="in", egress=false)
door(between=[hall, bath], side="east", at=1.0, width=0.85, swing="in", egress=false)
door(between=[living, bed2], side="south", at=0.7, width=0.85, swing="out", egress=false)
door(between=[hall, bed1], side="west", at=1.4, width=0.90, swing="in", egress=false)
window(on=living, side="north", at=1.2, width=1.8)
window(on=bed1, side="north", at=1.0, width=1.6)
dim(living.north_wall, label="4.40 m", offset=-0.4)
dim(bed1.north_wall, label="3.80 m", offset=-0.4)
""",
    "plan_02_maker_workshop_egress": """\
pack("plan")
units("m")
theme("blueprint")

cor = corridor("Egress Corridor", w=1.8, h=6.6, min_width=1.2)
cnc = room("CNC Bay", w=4.6, h=3.6, min_area=14.0, target_area=16.5) | east_of(cor, flush=true) | align_top(cor) {
    mill = fixture("CNC Mill", x=2.2, y=0.6, w=1.8, h=1.0)
}
elec = room("Electronics Bench", w=4.6, h=3.0, min_area=11.0, target_area=13.8) | south_of(cnc, flush=true) | align_left(cnc) {
    bench = fixture("ESD Bench", x=2.2, y=1.5, w=1.8, h=0.8)
}
store = room("Tool Storage", w=3.2, h=3.6, min_area=9.0, target_area=11.5) | west_of(cor, flush=true) | align_top(cor)

door(on=cor, side="north", at=0.4, width=1.00, swing="out", egress=true)
door(on=cor, side="south", at=0.4, width=1.00, swing="out", egress=true)
door(between=[cor, cnc], side="east", at=1.2, width=1.00, swing="in", egress=false)
door(between=[cor, elec], side="east", at=1.0, width=0.95, swing="in", egress=false)
door(between=[cor, store], side="west", at=1.2, width=0.95, swing="in", egress=false)
window(on=cnc, side="north", at=1.4, width=1.8)
window(on=elec, side="south", at=1.4, width=1.8)
dim(cnc.north_wall, label="4.60 m", offset=-0.4)
dim(store.north_wall, label="3.20 m", offset=-0.4)
""",
    "plan_03_server_room_aisles": """\
pack("plan")
units("m")
theme("blueprint")

vest = corridor("Access Vestibule", w=1.8, h=6.0, min_width=1.2)
aisle = room("Cold Aisle", w=5.6, h=6.0, min_area=28.0, target_area=33.6) | east_of(vest, flush=true) | align_top(vest) {
    rack_n = fixture("Rack Bank A", x=1.6, y=0.5, w=3.2, h=0.9)
    rack_s = fixture("Rack Bank B", x=1.6, y=4.6, w=3.2, h=0.9)
}
ups = room("UPS Power Room", w=3.6, h=4.0, min_area=11.0, target_area=14.4) | west_of(vest, flush=true) | align_top(vest) {
    batt = fixture("UPS Battery", x=0.4, y=0.5, w=1.8, h=1.2)
}

door(on=vest, side="south", at=0.4, width=1.05, swing="out", egress=true)
door(between=[vest, aisle], side="east", at=2.4, width=1.05, swing="in", egress=false)
door(between=[vest, ups], side="west", at=1.4, width=0.95, swing="in", egress=false)
dim(aisle.north_wall, label="5.60 m", offset=-0.4)
dim(ups.north_wall, label="3.60 m", offset=-0.4)
""",
    "plan_04_conference_booth": """\
pack("plan")
units("m")
theme("clean-light")

prom = corridor("Entry Promenade", w=1.8, h=6.0, min_width=1.2)
stage = room("Demo Stage", w=4.8, h=3.4, min_area=13.0, target_area=16.3) | east_of(prom, flush=true) | align_top(prom) {
    kiosk = fixture("Demo Kiosk", x=2.4, y=0.6, w=1.8, h=0.9)
}
lounge = room("Meeting Lounge", w=4.8, h=2.6, min_area=10.0, target_area=12.5) | south_of(stage, flush=true) | align_left(stage)
closet = room("AV Closet", w=2.6, h=3.2, min_area=6.0, target_area=8.3) | west_of(prom, flush=true) | align_top(prom)

door(on=prom, side="south", at=0.35, width=1.10, swing="out", egress=true)
door(between=[prom, stage], side="east", at=1.2, width=1.00, swing="in", egress=false)
door(between=[prom, lounge], side="east", at=0.8, width=0.95, swing="in", egress=false)
door(between=[prom, closet], side="west", at=1.0, width=0.90, swing="in", egress=false)
window(on=stage, side="north", at=1.5, width=2.0)
dim(stage.north_wall, label="4.80 m", offset=-0.4)
dim(closet.north_wall, label="2.60 m", offset=-0.4)
""",
    "plan_05_wet_lab_suite": """\
pack("plan")
units("m")
theme("clean-light")

cor = corridor("Safety Corridor", w=1.8, h=6.4, min_width=1.2)
lab = room("Analysis Lab", w=5.0, h=3.6, min_area=15.0, target_area=18.0) | east_of(cor, flush=true) | align_top(cor) {
    fume = fixture("Fume Bench", x=2.4, y=0.6, w=2.0, h=0.9)
}
prep = room("Prep Room", w=5.0, h=2.8, min_area=11.0, target_area=14.0) | south_of(lab, flush=true) | align_left(lab)
cold = room("Cold Storage", w=3.2, h=3.4, min_area=8.0, target_area=10.8) | west_of(cor, flush=true) | align_top(cor)

door(on=cor, side="south", at=0.4, width=1.00, swing="out", egress=true)
door(between=[cor, lab], side="east", at=1.2, width=0.95, swing="in", egress=false)
door(between=[cor, prep], side="east", at=0.9, width=0.95, swing="in", egress=false)
door(between=[cor, cold], side="west", at=1.1, width=0.95, swing="in", egress=false)
window(on=lab, side="north", at=1.4, width=2.0)
dim(lab.north_wall, label="5.00 m", offset=-0.4)
dim(cold.north_wall, label="3.20 m", offset=-0.4)
""",
    # --- cad2d (4) ---
    "cad_01_mounting_bracket": """\
pack("cad2d")
units("mm")
theme("blueprint")
canvas(sheet="A4", scale="1:1")

bracket = poly(points=[[0, 0], [120, 0], [120, 42], [44, 42], [44, 84], [0, 84]], closed=true, fillet=4, layer="OUTLINE")
bore_l = hole(cx=20, cy=21, d=12, min_wall=4.0)
bore_r = hole(cx=100, cy=21, d=12, min_wall=4.0)
centerline(bore_l)
centerline(bore_r)
hatch(target=bracket, pattern="ansi31", spacing=7)
dim_linear(from=[0, 0], to=[120, 0], offset=-14, label="120.0")
dim_linear(from=[20, 42], to=[100, 42], offset=12, label="80.0")
dim_rad(bore_r, offset=32, label="R6.0")
callout("Mounting Bracket 6061-T6")
""",
    "cad_02_enclosure_panel_cutouts": """\
pack("cad2d")
units("mm")
theme("clean-light")
canvas(sheet="A4", scale="1:1")

panel = poly(points=[[0, 0], [160, 0], [160, 80], [0, 80]], closed=true, fillet=3, layer="OUTLINE")
m_bl = hole(cx=15, cy=12, d=5, min_wall=3.0)
m_br = hole(cx=145, cy=12, d=5, min_wall=3.0)
m_tl = hole(cx=15, cy=68, d=5, min_wall=3.0)
m_tr = hole(cx=145, cy=68, d=5, min_wall=3.0)
port_a = hole(cx=55, cy=40, d=16, min_wall=6.0)
port_b = hole(cx=105, cy=40, d=16, min_wall=6.0)
centerline(m_bl)
centerline(m_br)
centerline(m_tl)
centerline(m_tr)
centerline(port_a)
centerline(port_b)
dim_linear(from=[0, 0], to=[160, 0], offset=-14, label="160.0")
dim_linear(from=[15, 80], to=[145, 80], offset=12, label="130.0")
dim_rad(port_a, offset=12, diameter=true, label="16.0")
callout("Front Enclosure Panel 5052-H32")
""",
    "cad_03_exploded_3d_proj": """\
pack("cad2d")
units("mm")
theme("blueprint")
canvas(sheet="A4", scale="1:1")

proj = import_proj("assets/part_bracket_ortho.svg", role="elevation", x=10, y=75)
dim_linear(from=proj.bore_a, to=proj.bore_b, offset=-34, label="50.0")

gasket = poly(points=[[10, 0], [110, 0], [110, 38], [10, 38]], closed=true, fillet=3, layer="OUTLINE")
g_a = hole(cx=35, cy=19, d=10, min_wall=4.0)
g_b = hole(cx=85, cy=19, d=10, min_wall=4.0)
centerline(g_a)
centerline(g_b)
hatch(target=gasket, pattern="ansi31", spacing=6)
dim_linear(from=[10, 0], to=[110, 0], offset=-14, label="100.0")
dim_rad(g_b, offset=30, label="R5.0")
callout("Exploded Bracket Assembly 6061-T6")
""",
    "cad_04_flange_bolt_circle": """\
pack("cad2d")
units("mm")
theme("clean-light")
canvas(sheet="A4", scale="1:1")

flange = poly(points=[[25, 0], [85, 0], [110, 25], [110, 85], [85, 110], [25, 110], [0, 85], [0, 25]], closed=true, layer="OUTLINE")
center_bore = hole(cx=55, cy=55, d=40, min_wall=6.0)
b_sw = hole(cx=17, cy=30, d=10, min_wall=4.0)
b_se = hole(cx=93, cy=30, d=10, min_wall=4.0)
b_nw = hole(cx=17, cy=80, d=10, min_wall=4.0)
b_ne = hole(cx=93, cy=80, d=10, min_wall=4.0)
centerline(center_bore)
centerline(b_sw)
centerline(b_se)
centerline(b_nw)
centerline(b_ne)
hatch(target=flange, pattern="cross", spacing=9)
dim_linear(from=[0, 0], to=[110, 0], offset=-14, label="110.0")
dim_linear(from=[17, 110], to=[93, 110], offset=12, label="76.0")
dim_rad(center_bore, offset=14, label="R20.0")
callout("Pipe Flange Plate Stainless 316L")
""",
    # --- wire (4) ---
    "wire_01_saas_onboarding_modal": """\
pack("wire")
units("px")
theme("clean-light")

setup = modal("Workspace Setup", dismissible=true, w=440, h=420) {
    hdr = header("Set Up Workspace", level=1)
    ws_name = form_field("Workspace Name", placeholder="acme-eng", required=true, w=360, h=48, focus_order=1) | south_of(hdr, gap=24) | align_left(hdr)
    email = form_field("Work Email", placeholder="alex@acme.io", required=true, w=360, h=48, focus_order=2) | south_of(ws_name, gap=16) | align_left(ws_name)
    create_btn = btn("Create Workspace", variant="primary", w=180, h=48, focus_order=3) | south_of(email, gap=24) | align_left(email)
    skip_btn = btn("Skip Setup", variant="secondary", w=156, h=48, focus_order=4) | east_of(create_btn, gap=24) | align_y(create_btn)
}

welcome = screen("Welcome Checklist", device="desktop", w=460, h=420) | east_of(setup, gap=96) | align_top(setup) {
    w_hdr = header("Workspace Ready", level=1)
    start_btn = btn("Open Console", variant="primary", w=220, h=48, focus_order=5) | south_of(w_hdr, gap=28) | align_left(w_hdr)
}

flow_link(create_btn.east -> welcome.west, label="provision")
""",
    "wire_02_settings_split_pane": """\
pack("wire")
units("px")
theme("clean-light")

settings = screen("Workspace Settings", device="desktop", w=640, h=440) {
    side_nav = nav("Settings Nav", items=["Profile", "Security", "Billing"], orientation="vertical", focus_order=1)
    s_hdr = header("Security & Keys", level=1) | east_of(side_nav, gap=32) | align_top(side_nav)
    api_key = form_field("API Key", placeholder="sk_live_••••", required=true, w=360, h=48, focus_order=2) | south_of(s_hdr, gap=20) | align_left(s_hdr)
    webhook = form_field("Webhook URL", placeholder="https://hooks.acme.io", required=true, w=360, h=48, focus_order=3) | south_of(api_key, gap=16) | align_left(api_key)
    save_btn = btn("Save Changes", variant="primary", w=168, h=48, focus_order=4) | south_of(webhook, gap=24) | align_left(webhook)
    rotate_btn = btn("Rotate Key", variant="secondary", w=168, h=48, focus_order=5) | east_of(save_btn, gap=24) | align_y(save_btn)
}

confirm = modal("Confirm Rotation", dismissible=true, w=360, h=280) | east_of(settings, gap=96) | align_top(settings) {
    c_hdr = header("Revoke Old Key", level=2)
    confirm_btn = btn("Confirm Rotate", variant="primary", w=220, h=48, focus_order=6) | south_of(c_hdr, gap=28) | align_left(c_hdr)
}

flow_link(rotate_btn.east -> confirm.west, label="rotate")
""",
    "wire_03_mobile_checkout": """\
pack("wire")
units("px")
theme("clean-light")

pay = screen("Payment", device="mobile", w=360, h=520) {
    p_hdr = header("Checkout Payment", level=1)
    card_name = form_field("Cardholder Name", placeholder="Jordan Lee", required=true, w=296, h=48, focus_order=1) | south_of(p_hdr, gap=24) | align_left(p_hdr)
    promo = form_field("Promo Code", placeholder="SAVE20", required=false, w=296, h=48, focus_order=2) | south_of(card_name, gap=16) | align_left(card_name)
    pay_btn = btn("Pay Now", variant="primary", w=296, h=48, focus_order=3) | south_of(promo, gap=28) | align_left(promo)
}

receipt = screen("Order Receipt", device="mobile", w=360, h=520) | east_of(pay, gap=96) | align_top(pay) {
    r_hdr = header("Order Confirmed", level=1)
    track_btn = btn("Track Order", variant="primary", w=296, h=48, focus_order=4) | south_of(r_hdr, gap=36) | align_left(r_hdr)
}

flow_link(pay_btn.east -> receipt.west, label="authorize")
""",
    "wire_04_observability_dashboard": """\
pack("wire")
units("px")
theme("clean-dark")

console = screen("Incident Console", device="desktop", w=600, h=440) {
    top_nav = nav("Telemetry Nav", items=["Metrics", "Logs", "Traces"], orientation="horizontal", focus_order=1)
    i_hdr = header("Active Incident P1", level=1) | south_of(top_nav, gap=20) | align_left(top_nav)
    promql = form_field("PromQL Query", placeholder="rate(http_5xx[5m])", required=true, w=500, h=48, focus_order=2) | south_of(i_hdr, gap=20) | align_left(i_hdr)
    run_btn = btn("Run Query", variant="primary", w=180, h=48, focus_order=3) | south_of(promql, gap=24) | align_left(promql)
    ack_btn = btn("Acknowledge", variant="secondary", w=180, h=48, focus_order=4) | east_of(run_btn, gap=24) | align_y(run_btn)
}

detail = screen("Alert Detail", device="desktop", w=420, h=440) | east_of(console, gap=96) | align_top(console) {
    d_hdr = header("Error Budget Impact", level=1)
    esc_btn = btn("Escalate On-Call", variant="primary", w=220, h=48, focus_order=5) | south_of(d_hdr, gap=28) | align_left(d_hdr)
}

flow_link(ack_btn.east -> detail.west, label="inspect")
""",
}


# ---------------------------------------------------------------------------
# 4. Raw SVG Baseline Generator (25 genuine, clean SVGs across all 5 packs)
# ---------------------------------------------------------------------------


def _esc(text: str) -> str:
    return html.escape(text, quote=True)


def _svg_wrap(w: float, h: float, bg: str, body: list[str]) -> str:
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w:g}" height="{h:g}" viewBox="0 0 {w:g} {h:g}">',
        f'  <rect x="0" y="0" width="{w:g}" height="{h:g}" fill="{bg}"/>',
        *body,
        "</svg>",
        "",
    ]
    return "\n".join(lines)


def _svg_zone(
    body: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    sub: str,
    pal: dict[str, str],
) -> None:
    body.append(
        f'  <rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="10" '
        f'fill="{pal["zone_fill"]}" stroke="{pal["border"]}" stroke-width="1.5" stroke-dasharray="6,4"/>'
    )
    label = f"{title} ({sub})" if sub else title
    body.append(
        f'  <text x="{x + 14:g}" y="{y + 22:g}" font-family="IBM Plex Sans, sans-serif" '
        f'font-size="12" font-weight="600" fill="{pal["primary_ink"]}">{_esc(label)}</text>'
    )


def _svg_card(
    body: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    sub: str,
    pal: dict[str, str],
    *,
    is_callout: bool = False,
    rx: float = 6.0,
) -> None:
    fill = pal["callout_fill"] if is_callout else pal["surface"]
    stroke = pal["callout_stroke"] if is_callout else pal["border"]
    body.append(
        f'  <rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{rx:g}" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
    )
    cx = x + w / 2.0
    if sub:
        body.append(
            f'  <text x="{cx:g}" y="{y + h * 0.43:g}" text-anchor="middle" '
            f'font-family="IBM Plex Sans, sans-serif" font-size="13" font-weight="600" '
            f'fill="{pal["primary_ink"]}">{_esc(title)}</text>'
        )
        body.append(
            f'  <text x="{cx:g}" y="{y + h * 0.74:g}" text-anchor="middle" '
            f'font-family="JetBrains Mono, monospace" font-size="10.5" '
            f'fill="{pal["muted_ink"]}">{_esc(sub)}</text>'
        )
    else:
        body.append(
            f'  <text x="{cx:g}" y="{y + h * 0.57:g}" text-anchor="middle" '
            f'font-family="IBM Plex Sans, sans-serif" font-size="12.5" font-weight="600" '
            f'fill="{pal["primary_ink"]}">{_esc(title)}</text>'
        )


def _svg_arrow(
    body: list[str],
    pts: list[tuple[float, float]],
    label: str,
    pal: dict[str, str],
    *,
    label_pos: tuple[float, float] | None = None,
) -> None:
    d_parts = [f"M {pts[0][0]:g} {pts[0][1]:g}"] + [
        f"L {px:g} {py:g}" for px, py in pts[1:]
    ]
    body.append(
        f'  <path d="{" ".join(d_parts)}" fill="none" stroke="{pal["edge"]}" stroke-width="1.8"/>'
    )
    # Arrowhead triangle at final segment
    x0, y0 = pts[-2]
    x1, y1 = pts[-1]
    ang = math.atan2(y1 - y0, x1 - x0)
    ah = 8.0
    aw = 4.2
    bx = x1 - ah * math.cos(ang)
    by = y1 - ah * math.sin(ang)
    p1x = bx - aw * math.sin(ang)
    p1y = by + aw * math.cos(ang)
    p2x = bx + aw * math.sin(ang)
    p2y = by - aw * math.cos(ang)
    body.append(
        f'  <polygon points="{x1:.2f},{y1:.2f} {p1x:.2f},{p1y:.2f} {p2x:.2f},{p2y:.2f}" '
        f'fill="{pal["edge"]}"/>'
    )
    if label:
        if label_pos is None:
            mid_idx = len(pts) // 2 - 1
            a, b = pts[mid_idx], pts[mid_idx + 1]
            lx, ly = 0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1])
        else:
            lx, ly = label_pos
        pw = max(46.0, len(label) * 7.2 + 14.0)
        ph = 20.0
        body.append(
            f'  <rect x="{lx - pw / 2.0:.2f}" y="{ly - ph / 2.0:.2f}" width="{pw:.2f}" height="{ph:.2f}" '
            f'rx="4" fill="{pal["bg"]}" stroke="none"/>'
        )
        body.append(
            f'  <text x="{lx:.2f}" y="{ly + 3.8:.2f}" text-anchor="middle" '
            f'font-family="IBM Plex Sans, sans-serif" font-size="10.5" '
            f'fill="{pal["primary_ink"]}">{_esc(label)}</text>'
        )


def _port(box: tuple[Any, ...], side: str) -> tuple[float, float]:
    x, y, w, h = box[0], box[1], box[2], box[3]
    if side == "north":
        return (x + w / 2.0, y)
    if side == "south":
        return (x + w / 2.0, y + h)
    if side == "east":
        return (x + w, y + h / 2.0)
    if side == "west":
        return (x, y + h / 2.0)
    raise ValueError(side)


def _build_raw_diagram_svg(
    w: float,
    h: float,
    theme: str,
    zones: list[tuple[float, float, float, float, str, str]],
    nodes: dict[str, tuple[float, float, float, float, str, str]],
    edges: list[tuple[list[tuple[float, float]], str, tuple[float, float] | None]],
    callouts: list[tuple[float, float, float, float, str]] = (),
) -> str:
    pal = THEMES[theme]
    body: list[str] = []
    for zx, zy, zw, zh, zt, zs in zones:
        _svg_zone(body, zx, zy, zw, zh, zt, zs, pal)
    for nx, ny, nw, nh, nt, ns in nodes.values():
        _svg_card(body, nx, ny, nw, nh, nt, ns, pal)
    for cx, cy, cw, ch, ct in callouts:
        _svg_card(body, cx, cy, cw, ch, ct, "", pal, is_callout=True)
    for pts, lbl, lpos in edges:
        _svg_arrow(body, pts, lbl, pal, label_pos=lpos)
    return _svg_wrap(w, h, pal["bg"], body)


def _build_raw_plan_svg(
    theme: str,
    rooms: list[tuple[float, float, float, float, str, str]],
    fixtures: list[tuple[float, float, float, float, str]],
    doors: list[tuple[str, float, float, float, str]],
    windows: list[tuple[str, float, float, float]],
    dims: list[tuple[float, float, float, float, str]],
    w: float,
    h: float,
) -> str:
    """Build clean architectural floor plan SVG with true paint-order door breaks."""
    pal = THEMES[theme]
    wall_sw = 4.0
    body: list[str] = []
    # 1. Room outlines & fills
    for rx, ry, rw, rh, _, _ in rooms:
        body.append(
            f'  <rect x="{rx:g}" y="{ry:g}" width="{rw:g}" height="{rh:g}" '
            f'fill="{pal["floor"]}" stroke="{pal["wall"]}" stroke-width="{wall_sw:g}"/>'
        )
    # 2. Door breaks (painted AFTER walls with full wall coverage) + swing arcs & leaves
    for orient, x, y, width, swing in doors:
        brk_thick = wall_sw + 4.0
        if orient == "h":
            body.append(
                f'  <rect x="{x:g}" y="{y - brk_thick / 2.0:g}" width="{width:g}" height="{brk_thick:g}" '
                f'fill="{pal["floor"]}" stroke="none"/>'
            )
            dy = -width if swing == "north" else width
            sweep = 1 if swing == "north" else 0
            body.append(
                f'  <line x1="{x:g}" y1="{y:g}" x2="{x:g}" y2="{y + dy:g}" '
                f'stroke="{pal["accent"]}" stroke-width="2"/>'
            )
            body.append(
                f'  <path d="M {x:g} {y + dy:g} A {width:g} {width:g} 0 0 {sweep} {x + width:g} {y:g}" '
                f'fill="none" stroke="{pal["accent"]}" stroke-width="1.2" stroke-dasharray="4,3"/>'
            )
        else:
            body.append(
                f'  <rect x="{x - brk_thick / 2.0:g}" y="{y:g}" width="{brk_thick:g}" height="{width:g}" '
                f'fill="{pal["floor"]}" stroke="none"/>'
            )
            dx = width if swing == "east" else -width
            sweep = 1 if swing == "east" else 0
            body.append(
                f'  <line x1="{x:g}" y1="{y:g}" x2="{x + dx:g}" y2="{y:g}" '
                f'stroke="{pal["accent"]}" stroke-width="2"/>'
            )
            body.append(
                f'  <path d="M {x + dx:g} {y:g} A {width:g} {width:g} 0 0 {sweep} {x:g} {y + width:g}" '
                f'fill="none" stroke="{pal["accent"]}" stroke-width="1.2" stroke-dasharray="4,3"/>'
            )
    # 3. Windows (glazing bar drawn over wall)
    for orient, x, y, width in windows:
        if orient == "h":
            body.append(
                f'  <rect x="{x:g}" y="{y - 3:g}" width="{width:g}" height="6" '
                f'fill="{pal["accent"]}" stroke="{pal["wall"]}" stroke-width="1"/>'
            )
        else:
            body.append(
                f'  <rect x="{x - 3:g}" y="{y:g}" width="6" height="{width:g}" '
                f'fill="{pal["accent"]}" stroke="{pal["wall"]}" stroke-width="1"/>'
            )
    # 4. Fixtures
    for fx, fy, fw, fh, flbl in fixtures:
        body.append(
            f'  <rect x="{fx:g}" y="{fy:g}" width="{fw:g}" height="{fh:g}" rx="3" '
            f'fill="{pal["fixture_fill"]}" stroke="{pal["border"]}" stroke-width="1.5"/>'
        )
        body.append(
            f'  <text x="{fx + fw / 2.0:g}" y="{fy + fh / 2.0 + 4:g}" text-anchor="middle" '
            f'font-family="IBM Plex Sans, sans-serif" font-size="10.5" '
            f'fill="{pal["primary_ink"]}">{_esc(flbl)}</text>'
        )
    # 5. Room labels (offset clear of fixtures)
    for rx, ry, rw, rh, rname, pos_mode in rooms:
        tx = rx + rw / 2.0
        if pos_mode == "bottom":
            ty = ry + rh - 24.0
        elif pos_mode == "top":
            ty = ry + 28.0
        else:
            ty = ry + rh / 2.0 + 4.0
        body.append(
            f'  <text x="{tx:g}" y="{ty:g}" text-anchor="middle" '
            f'font-family="IBM Plex Sans, sans-serif" font-size="12" font-weight="600" '
            f'fill="{pal["primary_ink"]}">{_esc(rname)}</text>'
        )
    # 6. Exterior dimension lines
    for x0, y0, x1, y1, dlbl in dims:
        body.append(
            f'  <line x1="{x0:g}" y1="{y0:g}" x2="{x1:g}" y2="{y1:g}" '
            f'stroke="{pal["edge"]}" stroke-width="1.2"/>'
        )
        body.append(
            f'  <line x1="{x0:g}" y1="{y0 - 6:g}" x2="{x0:g}" y2="{y0 + 6:g}" '
            f'stroke="{pal["edge"]}" stroke-width="1.2"/>'
        )
        body.append(
            f'  <line x1="{x1:g}" y1="{y1 - 6:g}" x2="{x1:g}" y2="{y1 + 6:g}" '
            f'stroke="{pal["edge"]}" stroke-width="1.2"/>'
        )
        mx, my = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
        pw = max(50.0, len(dlbl) * 7.2 + 12.0)
        body.append(
            f'  <rect x="{mx - pw / 2.0:.1f}" y="{my - 10:.1f}" width="{pw:.1f}" height="20" '
            f'rx="3" fill="{pal["bg"]}"/>'
        )
        body.append(
            f'  <text x="{mx:.1f}" y="{my + 4:.1f}" text-anchor="middle" '
            f'font-family="JetBrains Mono, monospace" font-size="10.5" '
            f'fill="{pal["primary_ink"]}">{_esc(dlbl)}</text>'
        )
    return _svg_wrap(w, h, pal["bg"], body)


def _svg_wrap_mm(w_mm: float, h_mm: float, bg: str, body: list[str]) -> str:
    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w_mm:g}mm" height="{h_mm:g}mm" '
        f'viewBox="0 0 {w_mm:g} {h_mm:g}">',
        f'  <rect x="0" y="0" width="{w_mm:g}" height="{h_mm:g}" fill="{bg}"/>',
        *body,
        "</svg>",
        "",
    ]
    return "\n".join(lines)


def _cad_fillet_path_svg(
    pts_cad: list[tuple[float, float]],
    r: float,
    ox: float,
    oy: float,
) -> str:
    """Build an SVG <path> d-string for a CCW 90-deg-corner polygon with true R-mm circular fillets."""
    n = len(pts_cad)
    cmds: list[str] = []
    for i in range(n):
        p_prev = pts_cad[(i - 1) % n]
        p_cur = pts_cad[i]
        p_next = pts_cad[(i + 1) % n]
        vin_x, vin_y = p_cur[0] - p_prev[0], p_cur[1] - p_prev[1]
        vout_x, vout_y = p_next[0] - p_cur[0], p_next[1] - p_cur[1]
        lin = math.hypot(vin_x, vin_y)
        lout = math.hypot(vout_x, vout_y)
        uin_x, uin_y = vin_x / lin, vin_y / lin
        uout_x, uout_y = vout_x / lout, vout_y / lout
        cross = uin_x * uout_y - uin_y * uout_x
        # Y-up CCW (cross > 0) -> SVG Y-down CCW -> sweep=0; Y-up CW (cross < 0) -> sweep=1.
        sweep = 0 if cross > 0.0 else 1
        ax, ay = p_cur[0] - r * uin_x, p_cur[1] - r * uin_y
        bx, by = p_cur[0] + r * uout_x, p_cur[1] + r * uout_y
        sax, say = ox + ax, oy - ay
        sbx, sby = ox + bx, oy - by
        if i == 0:
            cmds.append(f"M {sax:.3f} {say:.3f}")
        else:
            cmds.append(f"L {sax:.3f} {say:.3f}")
        cmds.append(f"A {r:g} {r:g} 0 0 {sweep} {sbx:.3f} {sby:.3f}")
    cmds.append("Z")
    return " ".join(cmds)


def _subtract_circle_from_intervals(
    intervals: list[tuple[float, float]],
    cx: float,
    cy: float,
    r: float,
    slope: float,
    intercept: float,
) -> list[tuple[float, float]]:
    """Subtract circle `(x-cx)^2 + (y-cy)^2 <= r^2` from x-intervals along `y = slope*x + intercept`."""
    # (x - cx)^2 + (slope*x + intercept - cy)^2 = r^2
    dy = intercept - cy
    a = 1.0 + slope * slope
    b = 2.0 * (slope * dy - cx)
    c = cx * cx + dy * dy - r * r
    disc = b * b - 4.0 * a * c
    if disc <= 0.0:
        return intervals
    sq = math.sqrt(disc)
    t0 = (-b - sq) / (2.0 * a)
    t1 = (-b + sq) / (2.0 * a)
    out: list[tuple[float, float]] = []
    for lo, hi in intervals:
        if hi <= t0 or lo >= t1:
            out.append((lo, hi))
        else:
            if lo < t0:
                out.append((lo, t0))
            if hi > t1:
                out.append((t1, hi))
    return out


def _cad_hatch_svg(
    body: list[str],
    pts_cad: list[tuple[float, float]],
    holes_cad: list[tuple[float, float, float]],
    ox: float,
    oy: float,
    spacing: float,
    angles_deg: tuple[float, ...],
    pal: dict[str, str],
) -> None:
    """Emit crisp analytical vector hatch lines clipped to `pts_cad` minus `holes_cad`."""
    xs = [p[0] for p in pts_cad]
    ys = [p[1] for p in pts_cad]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    n = len(pts_cad)
    inset = 0.6
    for ang in angles_deg:
        slope = 1.0 if ang > 0 else -1.0
        # Line: y = slope * x + c  =>  c = y - slope * x; perpendicular spacing = spacing * sqrt(2)
        step = spacing * math.sqrt(2.0)
        corners_c = [
            y - slope * x
            for x in (min_x, max_x)
            for y in (min_y, max_y)
        ]
        c_lo = min(corners_c)
        c_hi = max(corners_c)
        c = math.floor(c_lo / step) * step + 0.5 * step
        while c <= c_hi:
            hits: list[float] = []
            for i in range(n):
                x0, y0 = pts_cad[i]
                x1, y1 = pts_cad[(i + 1) % n]
                f0 = y0 - (slope * x0 + c)
                f1 = y1 - (slope * x1 + c)
                if (f0 <= 0.0 < f1) or (f1 <= 0.0 < f0):
                    t = f0 / (f0 - f1)
                    hits.append(x0 + t * (x1 - x0))
            hits.sort()
            intervals: list[tuple[float, float]] = []
            for idx in range(0, len(hits) - 1, 2):
                lo, hi = hits[idx] + inset, hits[idx + 1] - inset
                if hi > lo:
                    intervals.append((lo, hi))
            for hcx, hcy, hr in holes_cad:
                intervals = _subtract_circle_from_intervals(
                    intervals, hcx, hcy, hr + 0.6, slope, c
                )
            for lo, hi in intervals:
                if (hi - lo) * math.sqrt(2.0) < 1.5:
                    continue
                y_lo = slope * lo + c
                y_hi = slope * hi + c
                body.append(
                    f'  <line x1="{ox + lo:.2f}" y1="{oy - y_lo:.2f}" '
                    f'x2="{ox + hi:.2f}" y2="{oy - y_hi:.2f}" '
                    f'stroke="{pal["hatch"]}" stroke-width="0.24" opacity="0.72"/>'
                )
            c += step


def _cad_dim_h(
    body: list[str],
    x0: float,
    x1: float,
    y_feat: float,
    y_dim: float,
    label: str,
    pal: dict[str, str],
) -> None:
    body.append(
        f'  <line x1="{x0:.2f}" y1="{y_feat:.2f}" x2="{x0:.2f}" y2="{y_dim:.2f}" '
        f'stroke="{pal["edge"]}" stroke-width="0.28"/>'
    )
    body.append(
        f'  <line x1="{x1:.2f}" y1="{y_feat:.2f}" x2="{x1:.2f}" y2="{y_dim:.2f}" '
        f'stroke="{pal["edge"]}" stroke-width="0.28"/>'
    )
    body.append(
        f'  <line x1="{x0:.2f}" y1="{y_dim:.2f}" x2="{x1:.2f}" y2="{y_dim:.2f}" '
        f'stroke="{pal["edge"]}" stroke-width="0.36"/>'
    )
    mx = 0.5 * (x0 + x1)
    pw = max(13.0, len(label) * 2.1 + 4.0)
    ph = 5.4
    body.append(
        f'  <rect x="{mx - pw / 2.0:.2f}" y="{y_dim - ph / 2.0:.2f}" width="{pw:.2f}" height="{ph:.2f}" '
        f'rx="0.9" fill="{pal["bg"]}"/>'
    )
    body.append(
        f'  <text x="{mx:.2f}" y="{y_dim + 1.05:.2f}" text-anchor="middle" '
        f'font-family="JetBrains Mono, monospace" font-size="3.0" '
        f'fill="{pal["primary_ink"]}">{_esc(label)}</text>'
    )


def _cad_hole(
    body: list[str], cx: float, cy: float, r: float, pal: dict[str, str]
) -> None:
    body.append(
        f'  <circle cx="{cx:.2f}" cy="{cy:.2f}" r="{r:.2f}" fill="{pal["bg"]}" '
        f'stroke="{pal["wall"]}" stroke-width="0.55"/>'
    )
    ext = r + 3.0
    body.append(
        f'  <line x1="{cx - ext:.2f}" y1="{cy:.2f}" x2="{cx + ext:.2f}" y2="{cy:.2f}" '
        f'stroke="{pal["accent"]}" stroke-width="0.28" stroke-dasharray="2.4,1.2,0.8,1.2"/>'
    )
    body.append(
        f'  <line x1="{cx:.2f}" y1="{cy - ext:.2f}" x2="{cx:.2f}" y2="{cy + ext:.2f}" '
        f'stroke="{pal["accent"]}" stroke-width="0.28" stroke-dasharray="2.4,1.2,0.8,1.2"/>'
    )


def _cad_rad_leader(
    body: list[str],
    cx: float,
    cy: float,
    r: float,
    dx: float,
    dy: float,
    label: str,
    pal: dict[str, str],
) -> None:
    dist = math.hypot(dx, dy)
    ux, uy = dx / dist, dy / dist
    sx, sy = cx + r * ux, cy + r * uy
    ex, ey = cx + dx, cy + dy
    body.append(
        f'  <line x1="{sx:.2f}" y1="{sy:.2f}" x2="{ex:.2f}" y2="{ey:.2f}" '
        f'stroke="{pal["edge"]}" stroke-width="0.34"/>'
    )
    pw = max(13.0, len(label) * 2.1 + 4.0)
    ph = 5.4
    lx = ex + (pw / 2.0 + 1.2 if dx >= 0 else -(pw / 2.0 + 1.2))
    body.append(
        f'  <rect x="{lx - pw / 2.0:.2f}" y="{ey - ph / 2.0:.2f}" width="{pw:.2f}" height="{ph:.2f}" '
        f'rx="0.9" fill="{pal["bg"]}"/>'
    )
    body.append(
        f'  <text x="{lx:.2f}" y="{ey + 1.05:.2f}" text-anchor="middle" '
        f'font-family="JetBrains Mono, monospace" font-size="3.0" '
        f'fill="{pal["primary_ink"]}">{_esc(label)}</text>'
    )


def _cad_callout_mm(
    body: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    pal: dict[str, str],
) -> None:
    body.append(
        f'  <rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" rx="1.6" '
        f'fill="{pal["callout_fill"]}" stroke="{pal["callout_stroke"]}" stroke-width="0.45"/>'
    )
    body.append(
        f'  <text x="{x + w / 2.0:.2f}" y="{y + h * 0.62:.2f}" text-anchor="middle" '
        f'font-family="IBM Plex Sans, sans-serif" font-size="3.2" font-weight="600" '
        f'fill="{pal["primary_ink"]}">{_esc(title)}</text>'
    )


def _build_raw_cad2d_svg(task_id: str, theme: str) -> str:
    pal = THEMES[theme]
    # True A4 landscape 1:1 mm viewport matching `sculta-2d` (`297mm x 210mm`).
    w_mm, h_mm = 297.0, 210.0
    body: list[str] = []
    if task_id == "cad_01_mounting_bracket":
        ox, oy = 70.0, 154.0
        pts = [(0.0, 0.0), (120.0, 0.0), (120.0, 42.0), (44.0, 42.0), (44.0, 84.0), (0.0, 84.0)]
        holes = [(20.0, 21.0, 6.0), (100.0, 21.0, 6.0)]
        d_str = _cad_fillet_path_svg(pts, 4.0, ox, oy)
        body.append(
            f'  <path d="{d_str}" fill="{pal["surface"]}" '
            f'stroke="{pal["wall"]}" stroke-width="0.65"/>'
        )
        _cad_hatch_svg(body, pts, holes, ox, oy, spacing=7.0, angles_deg=(45.0,), pal=pal)
        for hx, hy, hr in holes:
            _cad_hole(body, ox + hx, oy - hy, hr, pal)
        _cad_dim_h(body, ox, ox + 120.0, oy, oy + 16.0, "120.0", pal)
        _cad_dim_h(body, ox + 20.0, ox + 100.0, oy - 84.0, oy - 98.0, "80.0", pal)
        _cad_rad_leader(body, ox + 100.0, oy - 21.0, 6.0, 32.0, -10.0, "R6.0", pal)
        _cad_callout_mm(body, 198.0, 16.0, 82.0, 13.0, "Mounting Bracket 6061-T6", pal)
    elif task_id == "cad_02_enclosure_panel_cutouts":
        ox, oy = 66.0, 152.0
        pts = [(0.0, 0.0), (160.0, 0.0), (160.0, 80.0), (0.0, 80.0)]
        d_str = _cad_fillet_path_svg(pts, 3.0, ox, oy)
        body.append(
            f'  <path d="{d_str}" fill="{pal["surface"]}" '
            f'stroke="{pal["wall"]}" stroke-width="0.65"/>'
        )
        for hx, hy in [(15.0, 12.0), (145.0, 12.0), (15.0, 68.0), (145.0, 68.0)]:
            _cad_hole(body, ox + hx, oy - hy, 2.5, pal)
        _cad_hole(body, ox + 55.0, oy - 40.0, 8.0, pal)
        _cad_hole(body, ox + 105.0, oy - 40.0, 8.0, pal)
        _cad_dim_h(body, ox, ox + 160.0, oy, oy + 16.0, "160.0", pal)
        _cad_dim_h(body, ox + 15.0, ox + 145.0, oy - 80.0, oy - 96.0, "130.0", pal)
        _cad_rad_leader(body, ox + 55.0, oy - 40.0, 8.0, -18.0, -15.0, "16.0", pal)
        _cad_callout_mm(body, 190.0, 14.0, 92.0, 13.0, "Front Enclosure Panel 5052-H32", pal)
    elif task_id == "cad_03_exploded_3d_proj":
        ox, oy = 64.0, 172.0
        # Upper projected 3D bracket matching `part_bracket_ortho.svg` at (x=10, y=75) in 1:1 mm:
        # 100x50 mm outer profile, 20x16 mm recess (x=50..70, y=92..108), two R6 bores at (35,100) & (85,100).
        proj_ox, proj_oy = ox + 10.0, oy - 125.0
        body.append(
            f'  <path d="{_loop_to_svg_path_d(PART_BRACKET_OUTLINE_LOOP, proj_ox, proj_oy)}" '
            f'fill="{pal["surface"]}" stroke="{pal["wall"]}" stroke-width="0.6"/>'
        )
        body.append(
            f'  <path d="{_loop_to_svg_path_d(PART_BRACKET_RECESS_LOOP, proj_ox, proj_oy)}" '
            f'fill="{pal["bg"]}" stroke="{pal["border"]}" stroke-width="0.45"/>'
        )
        body.append(
            f'  <path d="{_loop_to_svg_path_d(PART_BRACKET_BORE_A_LOOP, proj_ox, proj_oy)}" '
            f'fill="{pal["bg"]}" stroke="{pal["wall"]}" stroke-width="0.5"/>'
        )
        body.append(
            f'  <path d="{_loop_to_svg_path_d(PART_BRACKET_BORE_B_LOOP, proj_ox, proj_oy)}" '
            f'fill="{pal["bg"]}" stroke="{pal["wall"]}" stroke-width="0.5"/>'
        )
        _cad_dim_h(body, ox + 35.0, ox + 85.0, oy - 75.0, oy - 58.0, "50.0", pal)
        # Lower mating gasket plate: 100x38 mm at x=10..110, y=0..38 with R3 fillets & ANSI31 hatch
        gasket_pts = [(10.0, 0.0), (110.0, 0.0), (110.0, 38.0), (10.0, 38.0)]
        gasket_holes = [(35.0, 19.0, 5.0), (85.0, 19.0, 5.0)]
        body.append(
            f'  <path d="{_cad_fillet_path_svg(gasket_pts, 3.0, ox, oy)}" '
            f'fill="{pal["surface"]}" stroke="{pal["wall"]}" stroke-width="0.65"/>'
        )
        _cad_hatch_svg(
            body, gasket_pts, gasket_holes, ox, oy, spacing=6.0, angles_deg=(45.0,), pal=pal
        )
        for hx, hy, hr in gasket_holes:
            _cad_hole(body, ox + hx, oy - hy, hr, pal)
        _cad_dim_h(body, ox + 10.0, ox + 110.0, oy, oy + 16.0, "100.0", pal)
        _cad_rad_leader(body, ox + 85.0, oy - 19.0, 5.0, 34.0, -8.0, "R5.0", pal)
        _cad_callout_mm(body, 190.0, 18.0, 92.0, 13.0, "Exploded Bracket Assembly 6061-T6", pal)
    elif task_id == "cad_04_flange_bolt_circle":
        ox, oy = 68.0, 166.0
        pts = [
            (25.0, 0.0), (85.0, 0.0), (110.0, 25.0), (110.0, 85.0),
            (85.0, 110.0), (25.0, 110.0), (0.0, 85.0), (0.0, 25.0),
        ]
        holes = [
            (55.0, 55.0, 20.0),
            (17.0, 30.0, 5.0),
            (93.0, 30.0, 5.0),
            (17.0, 80.0, 5.0),
            (93.0, 80.0, 5.0),
        ]
        pstr = " ".join(f"{ox + px:.2f},{oy - py:.2f}" for px, py in pts)
        body.append(
            f'  <polygon points="{pstr}" fill="{pal["surface"]}" '
            f'stroke="{pal["wall"]}" stroke-width="0.65"/>'
        )
        _cad_hatch_svg(
            body, pts, holes, ox, oy, spacing=9.0, angles_deg=(45.0, -45.0), pal=pal
        )
        for hx, hy, hr in holes:
            _cad_hole(body, ox + hx, oy - hy, hr, pal)
        _cad_dim_h(body, ox, ox + 110.0, oy, oy + 16.0, "110.0", pal)
        _cad_dim_h(body, ox + 17.0, ox + 93.0, oy - 110.0, oy - 126.0, "76.0", pal)
        _cad_rad_leader(body, ox + 55.0, oy - 55.0, 20.0, 68.0, 0.0, "R20.0", pal)
        _cad_callout_mm(body, 190.0, 18.0, 92.0, 13.0, "Pipe Flange Plate Stainless 316L", pal)
    else:
        raise ValueError(task_id)
    return _svg_wrap_mm(w_mm, h_mm, pal["bg"], body)


def _wire_frame(
    body: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    title: str,
    pal: dict[str, str],
) -> None:
    body.append(
        f'  <rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="12" '
        f'fill="{pal["zone_fill"]}" stroke="{pal["border"]}" stroke-width="2"/>'
    )
    body.append(
        f'  <text x="{x + 20:g}" y="{y + 30:g}" font-family="IBM Plex Sans, sans-serif" '
        f'font-size="14" font-weight="600" fill="{pal["primary_ink"]}">{_esc(title)}</text>'
    )


def _wire_field(
    body: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    label: str,
    placeholder: str,
    pal: dict[str, str],
) -> None:
    body.append(
        f'  <rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="6" '
        f'fill="{pal["surface"]}" stroke="{pal["border"]}" stroke-width="1.5"/>'
    )
    body.append(
        f'  <text x="{x + 12:g}" y="{y + 20:g}" font-family="IBM Plex Sans, sans-serif" '
        f'font-size="11" font-weight="600" fill="{pal["primary_ink"]}">{_esc(label)}</text>'
    )
    body.append(
        f'  <text x="{x + 12:g}" y="{y + 38:g}" font-family="JetBrains Mono, monospace" '
        f'font-size="10.5" fill="{pal["muted_ink"]}">{_esc(placeholder)}</text>'
    )


def _wire_btn(
    body: list[str],
    x: float,
    y: float,
    w: float,
    h: float,
    label: str,
    primary: bool,
    pal: dict[str, str],
) -> None:
    fill = pal["accent"] if primary else pal["surface"]
    ink = pal["accent_ink"] if primary else pal["primary_ink"]
    stroke = pal["accent"] if primary else pal["border"]
    body.append(
        f'  <rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="6" '
        f'fill="{fill}" stroke="{stroke}" stroke-width="1.5"/>'
    )
    body.append(
        f'  <text x="{x + w / 2.0:g}" y="{y + h / 2.0 + 4.5:g}" text-anchor="middle" '
        f'font-family="IBM Plex Sans, sans-serif" font-size="12.5" font-weight="600" '
        f'fill="{ink}">{_esc(label)}</text>'
    )


def _build_raw_wire_svg(task_id: str, theme: str) -> str:
    pal = THEMES[theme]
    body: list[str] = []
    if task_id == "wire_01_saas_onboarding_modal":
        w, h = 1020.0, 440.0
        _wire_frame(body, 28, 28, 430, 384, "Workspace Setup", pal)
        _wire_field(body, 56, 78, 374, 52, "Workspace Name", "acme-eng", pal)
        _wire_field(body, 56, 150, 374, 52, "Work Email", "alex@acme.io", pal)
        _wire_btn(body, 56, 234, 180, 50, "Create Workspace", True, pal)
        _wire_btn(body, 256, 234, 174, 50, "Skip Setup", False, pal)
        _wire_frame(body, 562, 28, 430, 384, "Welcome Checklist", pal)
        _wire_btn(body, 594, 110, 220, 50, "Open Console", True, pal)
        _svg_arrow(body, [(458, 220), (562, 220)], "provision", pal)
    elif task_id == "wire_02_settings_split_pane":
        w, h = 1120.0, 460.0
        _wire_frame(body, 28, 28, 640, 404, "Workspace Settings", pal)
        _svg_card(body, 50, 74, 148, 220, "Profile / Security", "Billing", pal)
        _wire_field(body, 224, 74, 412, 52, "API Key", "sk_live_****", pal)
        _wire_field(body, 224, 148, 412, 52, "Webhook URL", "https://hooks.acme.io", pal)
        _wire_btn(body, 224, 236, 186, 50, "Save Changes", True, pal)
        _wire_btn(body, 434, 236, 186, 50, "Rotate Key", False, pal)
        _wire_frame(body, 770, 28, 322, 300, "Confirm Rotation", pal)
        _wire_btn(body, 804, 116, 240, 50, "Confirm Rotate", True, pal)
        _svg_arrow(body, [(668, 210), (770, 210)], "rotate", pal)
    elif task_id == "wire_03_mobile_checkout":
        w, h = 880.0, 520.0
        _wire_frame(body, 28, 28, 356, 464, "Payment", pal)
        _wire_field(body, 56, 86, 300, 52, "Cardholder Name", "Jordan Lee", pal)
        _wire_field(body, 56, 162, 300, 52, "Promo Code", "SAVE20", pal)
        _wire_btn(body, 56, 252, 300, 50, "Pay Now", True, pal)
        _wire_frame(body, 496, 28, 356, 464, "Order Receipt", pal)
        _wire_btn(body, 524, 130, 300, 50, "Track Order", True, pal)
        _svg_arrow(body, [(384, 260), (496, 260)], "authorize", pal)
    elif task_id == "wire_04_observability_dashboard":
        w, h = 1120.0, 460.0
        _wire_frame(body, 28, 28, 580, 404, "Incident Console", pal)
        _svg_card(body, 56, 70, 524, 48, "Metrics  |  Logs  |  Traces", "", pal)
        _wire_field(body, 56, 144, 524, 52, "PromQL Query", "rate(http_5xx[5m])", pal)
        _wire_btn(body, 56, 232, 186, 50, "Run Query", True, pal)
        _wire_btn(body, 266, 232, 186, 50, "Acknowledge", False, pal)
        _wire_frame(body, 712, 28, 380, 404, "Alert Detail", pal)
        _wire_btn(body, 748, 126, 240, 50, "Escalate On-Call", True, pal)
        _svg_arrow(body, [(608, 224), (712, 224)], "inspect", pal)
    else:
        raise ValueError(task_id)
    return _svg_wrap(w, h, pal["bg"], body)


def build_raw_svg(task_id: str, pack: str, theme: str) -> str:
    if pack == "cad2d":
        return _build_raw_cad2d_svg(task_id, theme)
    if pack == "wire":
        return _build_raw_wire_svg(task_id, theme)

    # --- figure (6) ---
    if task_id == "fig_01_memory_hierarchy":
        nodes = {
            "regs": (150, 68, 220, 54, "CPU Registers", "0.3 ns | 1 KB"),
            "l1": (150, 174, 220, 54, "L1 Cache", "1 ns | 64 KB"),
            "l2": (150, 280, 220, 54, "L2 Cache", "4 ns | 1 MB"),
            "dram": (150, 454, 220, 54, "Main DRAM", "65 ns | 64 GB"),
            "nvme": (150, 562, 220, 54, "NVMe SSD", "80 us | 4 TB"),
        }
        zones = [
            (32, 26, 444, 326, "On-Die SRAM", "fast"),
            (32, 412, 444, 224, "Off-Die Storage", "bulk"),
        ]
        edges = [
            ([_port(nodes["regs"], "south"), _port(nodes["l1"], "north")], "1 cycle", None),
            ([_port(nodes["l1"], "south"), _port(nodes["l2"], "north")], "128 B/cyc", None),
            ([_port(nodes["l2"], "south"), _port(nodes["dram"], "north")], "64 GB/s", (260, 382)),
            ([_port(nodes["dram"], "south"), _port(nodes["nvme"], "north")], "PCIe Gen5", None),
        ]
        return _build_raw_diagram_svg(508, 668, theme, zones, nodes, edges)

    if task_id == "fig_02_fsm_protocol":
        nodes = {
            "closed": (44, 54, 176, 56, "Closed", "idle"),
            "syn": (324, 54, 176, 56, "SynSent", "await ACK"),
            "est": (604, 54, 176, 56, "Established", "data stream"),
            "close": (604, 214, 176, 56, "Closing", "drain TX"),
            "tw": (324, 214, 176, 56, "TimeWait", "2x MSL"),
        }
        callouts = [(24, 214, 256, 56, "Retry Policy: max 5, exp backoff")]
        edges = [
            ([_port(nodes["closed"], "east"), _port(nodes["syn"], "west")], "SYN", None),
            ([_port(nodes["syn"], "east"), _port(nodes["est"], "west")], "SYN-ACK", None),
            ([_port(nodes["est"], "south"), _port(nodes["close"], "north")], "FIN", None),
            ([_port(nodes["close"], "west"), _port(nodes["tw"], "east")], "FIN-ACK", None),
            (
                [_port(nodes["tw"], "north"), (412, 160), (132, 160), _port(nodes["closed"], "south")],
                "Timeout",
                (272, 160),
            ),
        ]
        return _build_raw_diagram_svg(824, 314, theme, [], nodes, edges, callouts)

    if task_id == "fig_03_optical_ray_path":
        nodes = {
            "laser": (48, 78, 152, 56, "Laser Source", "532 nm / 50 mW"),
            "coll": (292, 78, 162, 56, "Beam Collimator", "f = 50 mm"),
            "lens": (556, 78, 152, 56, "Focusing Lens", "NA 0.45"),
            "dich": (836, 78, 162, 56, "Dichroic Mirror", "550 nm LP"),
            "cmos": (1094, 78, 156, 56, "CMOS Detector", "16-bit 4K"),
        }
        zones = [
            (26, 30, 704, 126, "Illumination Stage", "532 nm CW"),
            (814, 30, 458, 126, "Detection Stage", "confocal"),
        ]
        callouts = [(814, 184, 260, 42, "Beam waist: 1.2 um at sample")]
        edges = [
            ([_port(nodes["laser"], "east"), _port(nodes["coll"], "west")], "532 nm", None),
            ([_port(nodes["coll"], "east"), _port(nodes["lens"], "west")], "collimated", None),
            ([_port(nodes["lens"], "east"), _port(nodes["dich"], "west")], "focused", None),
            ([_port(nodes["dich"], "east"), _port(nodes["cmos"], "west")], "emission", None),
        ]
        return _build_raw_diagram_svg(1298, 254, theme, zones, nodes, edges, callouts)

    if task_id == "fig_04_neural_transformer_block":
        nodes = {
            "emb": (36, 48, 190, 56, "Token Embedding", "[B, T, d_model]"),
            "ln1": (316, 48, 176, 56, "LayerNorm 1", "RMSNorm"),
            "attn": (586, 48, 210, 56, "Multi-Head Attention", "causal mask"),
            "mlp": (586, 206, 210, 56, "Feed-Forward MLP", "SwiGLU 4x"),
            "ln2": (316, 206, 176, 56, "LayerNorm 2", "final norm"),
            "log": (36, 206, 190, 56, "Output Logits", "[B, T, vocab]"),
        }
        edges = [
            ([_port(nodes["emb"], "east"), _port(nodes["ln1"], "west")], "tokens", None),
            ([_port(nodes["ln1"], "east"), _port(nodes["attn"], "west")], "QKV", None),
            ([_port(nodes["attn"], "south"), _port(nodes["mlp"], "north")], "resid + attn", None),
            ([_port(nodes["mlp"], "west"), _port(nodes["ln2"], "east")], "resid + mlp", None),
            ([_port(nodes["ln2"], "west"), _port(nodes["log"], "east")], "LM head", None),
        ]
        return _build_raw_diagram_svg(834, 306, theme, [], nodes, edges)

    if task_id == "fig_05_free_body_diagram":
        nodes = {
            "moment": (36, 32, 186, 56, "Reaction Moment", "Mz = 900 N-m"),
            "load": (316, 32, 184, 56, "Applied Load", "F = 450 N"),
            "wall": (36, 174, 186, 56, "Cantilever Wall", "fixed support"),
            "beam": (316, 174, 184, 56, "Beam Mass", "m = 12 kg | L = 2 m"),
            "fric": (592, 174, 176, 56, "Friction Force", "Fx = 95 N"),
            "react": (36, 316, 186, 56, "Support Reaction", "Ry = 568 N"),
            "grav": (316, 316, 184, 56, "Gravity Force", "mg = 118 N"),
        }
        callouts = [(544, 320, 260, 48, "Static Equilibrium: sum F = 0, sum M = 0")]
        edges = [
            ([_port(nodes["moment"], "south"), _port(nodes["wall"], "north")], "Mz", None),
            ([_port(nodes["react"], "north"), _port(nodes["wall"], "south")], "+Ry", None),
            ([_port(nodes["wall"], "east"), _port(nodes["beam"], "west")], "fixed", None),
            ([_port(nodes["load"], "south"), _port(nodes["beam"], "north")], "-450 N", None),
            ([_port(nodes["beam"], "south"), _port(nodes["grav"], "north")], "-mg", None),
            ([_port(nodes["fric"], "west"), _port(nodes["beam"], "east")], "-Fx", None),
        ]
        return _build_raw_diagram_svg(836, 404, theme, [], nodes, edges, callouts)

    if task_id == "fig_06_signal_dsp_chain":
        nodes = {
            "aaf": (46, 78, 166, 56, "Anti-Alias Filter", "fc = 20 kHz"),
            "adc": (286, 78, 148, 56, "16-bit ADC", "96 kS/s"),
            "dec": (542, 78, 156, 56, "FIR Decimator", "4x / 24 kS/s"),
            "fft": (774, 78, 156, 56, "FFT Analyzer", "1024-pt Hann"),
            "buf": (1006, 78, 148, 56, "Ring Buffer", "DMA 64 KB"),
        }
        zones = [
            (26, 30, 428, 126, "Analog Front-End", "low-noise"),
            (522, 30, 654, 126, "Digital Core", "fixed-point"),
        ]
        edges = [
            ([_port(nodes["aaf"], "east"), _port(nodes["adc"], "west")], "V_in", None),
            ([_port(nodes["adc"], "east"), _port(nodes["dec"], "west")], "96 kS/s", None),
            ([_port(nodes["dec"], "east"), _port(nodes["fft"], "west")], "24 kS/s", None),
            ([_port(nodes["fft"], "east"), _port(nodes["buf"], "west")], "bins", None),
        ]
        return _build_raw_diagram_svg(1204, 186, theme, zones, nodes, edges)

    # --- arch (6) ---
    if task_id == "arch_01_multiregion_vpc":
        nodes = {
            "client": (24, 96, 146, 56, "External Client", "external"),
            "dns": (254, 96, 164, 56, "Geo Failover DNS", "HA x2"),
            "gw": (526, 76, 154, 56, "API Gateway", "HA x3"),
            "ord": (758, 76, 154, 56, "Order Service", "HA x3"),
            "pg1": (990, 76, 168, 56, "Primary Postgres", "pg17 enc"),
            "dr": (526, 260, 154, 56, "Standby API", "HA x2"),
            "pg2": (990, 260, 168, 56, "Replica Postgres", "pg17 enc"),
        }
        zones = [
            (234, 48, 204, 124, "Edge DNS", "dmz"),
            (504, 28, 678, 132, "Primary Region VPC", "private"),
            (504, 212, 678, 132, "Standby Region VPC", "private-dr"),
        ]
        edges = [
            ([_port(nodes["client"], "east"), _port(nodes["dns"], "west")], "TLS 1.3", None),
            ([_port(nodes["dns"], "east"), (468, 124), (468, 104), _port(nodes["gw"], "west")], "active", (468, 104)),
            ([_port(nodes["dns"], "south"), (336, 288), _port(nodes["dr"], "west")], "failover", (426, 288)),
            ([_port(nodes["gw"], "east"), _port(nodes["ord"], "west")], "mTLS", None),
            ([_port(nodes["ord"], "east"), _port(nodes["pg1"], "west")], "write", None),
            ([_port(nodes["pg1"], "south"), _port(nodes["pg2"], "north")], "WAL sync", (1074, 186)),
            ([_port(nodes["dr"], "east"), _port(nodes["pg2"], "west")], "read", None),
        ]
        return _build_raw_diagram_svg(1210, 374, theme, zones, nodes, edges)

    if task_id == "arch_02_event_ingestion_pipeline":
        nodes = {
            "iot": (24, 78, 154, 56, "IoT Edge Devices", "external"),
            "col": (262, 78, 162, 56, "Ingest Collector", "HA x3"),
            "kaf": (534, 78, 156, 56, "Kafka Broker", "queue x3"),
            "prc": (770, 78, 164, 56, "Stream Processor", "HA x4"),
            "lak": (1014, 78, 158, 56, "Parquet Lake", "iceberg enc"),
        }
        zones = [
            (242, 30, 202, 126, "DMZ Ingest", "dmz"),
            (514, 30, 680, 126, "Private Analytics", "private"),
        ]
        edges = [
            ([_port(nodes["iot"], "east"), _port(nodes["col"], "west")], "MQTTS", None),
            ([_port(nodes["col"], "east"), _port(nodes["kaf"], "west")], "publish", None),
            ([_port(nodes["kaf"], "east"), _port(nodes["prc"], "west")], "consume", None),
            ([_port(nodes["prc"], "east"), _port(nodes["lak"], "west")], "flush", None),
        ]
        return _build_raw_diagram_svg(1220, 186, theme, zones, nodes, edges)

    if task_id == "arch_03_zero_trust_auth":
        nodes = {
            "usr": (24, 78, 154, 56, "Workforce Client", "external"),
            "prx": (262, 78, 158, 56, "Identity Proxy", "HA x2"),
            "oid": (532, 78, 160, 56, "OIDC Provider", "HA x2"),
            "pol": (532, 210, 160, 56, "Policy Engine", "HA x2"),
            "vlt": (786, 210, 162, 56, "Vault Secrets", "vault enc"),
        }
        zones = [
            (242, 30, 198, 126, "Edge Perimeter", "dmz"),
            (510, 30, 462, 260, "Identity Core", "private"),
        ]
        edges = [
            ([_port(nodes["usr"], "east"), _port(nodes["prx"], "west")], "TLS 1.3", None),
            ([_port(nodes["prx"], "east"), _port(nodes["oid"], "west")], "JWT check", None),
            ([_port(nodes["oid"], "south"), _port(nodes["pol"], "north")], "claims", None),
            ([_port(nodes["pol"], "east"), _port(nodes["vlt"], "west")], "lease", None),
        ]
        return _build_raw_diagram_svg(1002, 320, theme, zones, nodes, edges)

    if task_id == "arch_04_microservice_mesh":
        nodes = {
            "mob": (24, 144, 140, 56, "Mobile App", "external"),
            "env": (246, 144, 156, 56, "Ingress Envoy", "HA x3"),
            "cat": (514, 78, 164, 56, "Catalog Service", "HA x3"),
            "chk": (514, 214, 164, 56, "Checkout Service", "HA x3"),
            "led": (776, 78, 162, 56, "Ledger DB", "pg17 enc"),
            "pay": (776, 214, 162, 56, "Payment Queue", "queue x3"),
        }
        zones = [
            (226, 94, 196, 130, "Public Edge", "dmz"),
            (494, 30, 468, 264, "Private Mesh", "private"),
        ]
        edges = [
            ([_port(nodes["mob"], "east"), _port(nodes["env"], "west")], "HTTPS", None),
            ([_port(nodes["env"], "east"), (454, 172), (454, 106), _port(nodes["cat"], "west")], "browse", (454, 106)),
            ([_port(nodes["env"], "south"), (324, 242), _port(nodes["chk"], "west")], "order", (424, 242)),
            ([_port(nodes["cat"], "east"), _port(nodes["led"], "west")], "stock", None),
            ([_port(nodes["chk"], "east"), _port(nodes["pay"], "west")], "charge", None),
            ([_port(nodes["pay"], "north"), _port(nodes["led"], "south")], "settle", None),
        ]
        return _build_raw_diagram_svg(990, 324, theme, zones, nodes, edges)

    if task_id == "arch_05_cicd_supply_chain":
        nodes = {
            "dev": (24, 78, 130, 56, "Developer", "external"),
            "frg": (236, 78, 144, 56, "Git Forge", "HA x2"),
            "run": (488, 78, 150, 56, "Build Runner", "HA x4"),
            "sgn": (718, 78, 150, 56, "SBOM Signer", "HA x2"),
            "reg": (976, 78, 158, 56, "OCI Registry", "oci enc"),
            "dep": (976, 208, 158, 56, "Deploy Controller", "HA x2"),
        }
        zones = [
            (216, 30, 184, 126, "Dev Zone", "dev"),
            (468, 30, 420, 126, "Hardened Build", "build"),
            (956, 30, 198, 258, "Production", "prod"),
        ]
        edges = [
            ([_port(nodes["dev"], "east"), _port(nodes["frg"], "west")], "git push", None),
            ([_port(nodes["frg"], "east"), _port(nodes["run"], "west")], "webhook", None),
            ([_port(nodes["run"], "east"), _port(nodes["sgn"], "west")], "attest", None),
            ([_port(nodes["sgn"], "east"), _port(nodes["reg"], "west")], "push oci", None),
            ([_port(nodes["reg"], "south"), _port(nodes["dep"], "north")], "verify", None),
        ]
        return _build_raw_diagram_svg(1182, 316, theme, zones, nodes, edges)

    if task_id == "arch_06_multi_tenant_saas":
        nodes = {
            "adm": (24, 78, 144, 56, "Tenant Admin", "external"),
            "rtr": (250, 78, 150, 56, "Edge Router", "HA x3"),
            "api": (482, 78, 152, 56, "Tenant API", "HA x3"),
            "bil": (482, 210, 152, 56, "Billing Worker", "HA x2"),
            "shd": (744, 78, 156, 56, "Shard Router", "HA x3"),
            "str": (744, 210, 156, 56, "Tenant Store", "pg17 enc"),
        }
        zones = [
            (230, 30, 424, 260, "Control Plane", "control"),
            (724, 30, 196, 260, "Data Plane", "data"),
        ]
        edges = [
            ([_port(nodes["adm"], "east"), _port(nodes["rtr"], "west")], "HTTPS", None),
            ([_port(nodes["rtr"], "east"), _port(nodes["api"], "west")], "authz", None),
            ([_port(nodes["api"], "south"), _port(nodes["bil"], "north")], "meter", None),
            ([_port(nodes["api"], "east"), _port(nodes["shd"], "west")], "dispatch", None),
            ([_port(nodes["shd"], "south"), _port(nodes["str"], "north")], "tenant sql", None),
        ]
        return _build_raw_diagram_svg(948, 320, theme, zones, nodes, edges)

    # --- plan (5) --- (scale 80 px/m)
    if task_id == "plan_01_two_bed_apartment":
        # bed1 (304x288) | hall (128x512) | living (352x272) / bath (176x240) + bed2 (176x240)
        rooms = [
            (36, 76, 304, 288, "Primary Bedroom", "bottom"),
            (340, 76, 128, 512, "Entry Hallway", "center"),
            (468, 76, 352, 272, "Living Room", "bottom"),
            (468, 348, 176, 240, "Bathroom", "center"),
            (644, 348, 176, 240, "Second Bedroom", "center"),
        ]
        fixtures = [
            (68, 120, 128, 140, "Queen Bed"),
            (640, 120, 144, 68, "Sofa"),
        ]
        doors = [
            ("h", 364, 588, 76, "south"),
            ("v", 468, 168, 72, "east"),
            ("v", 468, 444, 68, "east"),
            ("h", 692, 348, 68, "south"),
            ("v", 340, 184, 72, "west"),
        ]
        windows = [
            ("h", 564, 76, 144),
            ("h", 116, 76, 128),
        ]
        dims = [
            (36, 42, 340, 42, "3.80 m"),
            (468, 42, 820, 42, "4.40 m"),
        ]
        return _build_raw_plan_svg(theme, rooms, fixtures, doors, windows, dims, 860, 680)

    if task_id == "plan_02_maker_workshop_egress":
        rooms = [
            (36, 128, 256, 288, "Tool Storage", "center"),
            (292, 128, 144, 528, "Egress Corridor", "center"),
            (436, 128, 368, 288, "CNC Bay", "bottom"),
            (436, 416, 368, 240, "Electronics Bench", "top"),
        ]
        fixtures = [
            (612, 176, 144, 80, "CNC Mill"),
            (612, 540, 144, 64, "ESD Bench"),
        ]
        doors = [
            ("h", 324, 128, 80, "north"),
            ("h", 324, 656, 80, "south"),
            ("v", 436, 224, 80, "east"),
            ("v", 436, 496, 76, "east"),
            ("v", 292, 224, 76, "west"),
        ]
        windows = [
            ("h", 548, 128, 144),
            ("h", 548, 656, 144),
        ]
        dims = [
            (36, 42, 292, 42, "3.20 m"),
            (436, 42, 804, 42, "4.60 m"),
        ]
        return _build_raw_plan_svg(theme, rooms, fixtures, doors, windows, dims, 848, 756)

    if task_id == "plan_03_server_room_aisles":
        rooms = [
            (36, 76, 272, 320, "UPS Power Room", "bottom"),
            (308, 76, 144, 480, "Access Vestibule", "center"),
            (452, 76, 448, 480, "Cold Aisle", "center"),
        ]
        fixtures = [
            (68, 120, 96, 160, "Battery Cabinet"),
            (580, 116, 256, 72, "Rack Bank A"),
            (580, 444, 256, 72, "Rack Bank B"),
        ]
        doors = [
            ("h", 340, 556, 84, "south"),
            ("v", 452, 268, 84, "east"),
            ("v", 308, 188, 76, "west"),
        ]
        windows = []
        dims = [
            (36, 42, 308, 42, "3.40 m"),
            (452, 42, 900, 42, "5.60 m"),
        ]
        return _build_raw_plan_svg(theme, rooms, fixtures, doors, windows, dims, 940, 660)

    if task_id == "plan_04_conference_booth":
        rooms = [
            (36, 76, 208, 256, "AV Closet", "center"),
            (244, 76, 144, 480, "Entry Promenade", "center"),
            (388, 76, 384, 272, "Demo Stage", "bottom"),
            (388, 348, 384, 208, "Meeting Lounge", "center"),
        ]
        fixtures = [
            (580, 124, 144, 72, "Demo Kiosk"),
        ]
        doors = [
            ("h", 272, 556, 88, "south"),
            ("v", 388, 172, 80, "east"),
            ("v", 388, 420, 76, "east"),
            ("v", 244, 156, 72, "west"),
        ]
        windows = [
            ("h", 508, 76, 160),
        ]
        dims = [
            (36, 42, 244, 42, "2.60 m"),
            (388, 42, 772, 42, "4.80 m"),
        ]
        return _build_raw_plan_svg(theme, rooms, fixtures, doors, windows, dims, 816, 668)

    if task_id == "plan_05_wet_lab_suite":
        rooms = [
            (36, 76, 256, 272, "Cold Storage", "center"),
            (292, 76, 144, 512, "Safety Corridor", "center"),
            (436, 76, 400, 288, "Analysis Lab", "bottom"),
            (436, 364, 400, 224, "Prep Room", "center"),
        ]
        fixtures = [
            (628, 124, 160, 72, "Fume Bench"),
        ]
        doors = [
            ("h", 324, 588, 80, "south"),
            ("v", 436, 172, 76, "east"),
            ("v", 436, 444, 76, "east"),
            ("v", 292, 164, 76, "west"),
        ]
        windows = [
            ("h", 548, 76, 160),
        ]
        dims = [
            (36, 42, 292, 42, "3.20 m"),
            (436, 42, 836, 42, "5.00 m"),
        ]
        return _build_raw_plan_svg(theme, rooms, fixtures, doors, windows, dims, 880, 692)

    raise ValueError(f"Unhandled raw SVG task: {task_id}")


# ---------------------------------------------------------------------------
# 5. D2 v0.9.0 Baselines (16: figure, arch, wire)
# ---------------------------------------------------------------------------


def _d2_header(theme: str, direction: str = "right") -> str:
    theme_id = THEMES[theme]["d2_theme"]
    return (
        "vars: {\n"
        "  d2-config: {\n"
        f"    theme-id: {theme_id}\n"
        "  }\n"
        "}\n"
        f"direction: {direction}\n\n"
    )


D2_SOURCES: dict[str, str] = {
    # --- figure (6) ---
    "fig_01_memory_hierarchy": _d2_header("clean-light", "down")
    + """\
on_die: On-Die SRAM {
  regs: CPU Registers (0.3 ns | 1 KB)
  l1: L1 Cache (1 ns | 64 KB)
  l2: L2 Cache (4 ns | 1 MB)
  regs -> l1: 1 cycle
  l1 -> l2: 128 B/cyc
}

off_die: Off-Die Storage {
  label.near: outside-bottom-left
  dram: Main DRAM (65 ns | 64 GB)
  nvme: NVMe SSD (80 us | 4 TB)
  dram -> nvme: PCIe Gen5
}

on_die.l2 -> off_die.dram: 64 GB/s
""",
    "fig_02_fsm_protocol": _d2_header("clean-light", "down")
    + """\
closed: Closed (idle)
syn_sent: SynSent (await ACK)
established: Established (data stream)
closing: Closing (drain TX)
time_wait: TimeWait (2x MSL)
note: Retry Policy: max 5, exp backoff

closed -> syn_sent: SYN {
  style.fill: "#ffffff"
}
syn_sent -> established: SYN-ACK {
  style.fill: "#ffffff"
}
established -> closing: FIN {
  style.fill: "#ffffff"
}
closing -> time_wait: FIN-ACK {
  style.fill: "#ffffff"
}
time_wait -> closed: Timeout {
  style.fill: "#ffffff"
}
""",
    # Bold edge labels reserve wider line masks for fallback fonts in headless renders.
    "fig_03_optical_ray_path": _d2_header("blueprint", "right")
    + """\
illum: Illumination Stage (532 nm CW) {
  laser: Laser Source (532 nm)
  coll: Beam Collimator (f = 50 mm)
  lens: Focusing Lens (NA 0.45)
  laser -> coll: 532 nm {style.bold: true}
  coll -> lens: collimated {style.bold: true}
}

detect: Detection Stage (confocal) {
  dichroic: Dichroic Mirror (550 nm LP)
  cmos: CMOS Detector (16-bit 4K)
  dichroic -> cmos: emission {style.bold: true}
}

illum.lens -> detect.dichroic: focused {style.bold: true}
""",
    "fig_04_neural_transformer_block": _d2_header("clean-dark", "right")
    + """\
embed: "Token Embedding [B, T, d_model]"
ln1: LayerNorm 1 (RMSNorm)
attn: Multi-Head Attention (causal mask)
mlp: Feed-Forward MLP (SwiGLU 4x)
ln2: LayerNorm 2 (final norm)
logits: "Output Logits [B, T, vocab]"

embed -> ln1: tokens {style.bold: true}
ln1 -> attn: QKV {style.bold: true}
attn -> mlp: resid + attn {style.bold: true}
mlp -> ln2: resid + mlp {style.bold: true}
ln2 -> logits: LM head {style.bold: true}
""",
    "fig_05_free_body_diagram": _d2_header("clean-light", "right")
    + """\
diagram: "" {
  grid-rows: 3
  grid-columns: 3
  grid-gap: 72
  style.fill: transparent
  style.stroke: transparent

  moment: Reaction Moment (Mz = 900 N-m)
  load: Applied Load (450 N)
  spacer_tr: "" {
    style.opacity: 0
    width: 1
    height: 1
  }

  wall: Cantilever Wall (fixed support)
  beam: Beam Mass (12 kg | L = 2 m)
  friction: Friction Force (95 N)

  reaction: Support Reaction (Ry = 568 N)
  gravity: Gravity Force (118 N)
  note: Static Equilibrium: sum F = 0, sum M = 0
}

diagram.moment -> diagram.wall: Mz {
  style.fill: "#ffffff"
}
diagram.reaction -> diagram.wall: +Ry {
  style.fill: "#ffffff"
}
diagram.wall -> diagram.beam: fixed {
  style.fill: "#ffffff"
}
diagram.load -> diagram.beam: -450 N {
  style.fill: "#ffffff"
}
diagram.beam -> diagram.gravity: -mg {
  style.fill: "#ffffff"
}
diagram.friction -> diagram.beam: -Fx {
  style.fill: "#ffffff"
}
""",
    "fig_06_signal_dsp_chain": _d2_header("clean-dark", "right")
    + """\
analog: Analog Front-End {
  aaf: Anti-Alias Filter (20 kHz)
  adc: 16-bit ADC (96 kS/s)
  aaf -> adc: V_in {
    style.fill: "#0f172a"
  }
}

digital: Digital Core {
  dec: FIR Decimator (24 kS/s)
  fft: FFT Analyzer (1024-pt)
  buf: Ring Buffer (DMA 64 KB)
  dec -> fft: 24 kS/s {
    style.fill: "#0f172a"
  }
  fft -> buf: bins {
    style.fill: "#0f172a"
  }
}

analog.adc -> digital.dec: 96 kS/s {
  style.fill: "#0f172a"
}
""",
    # --- arch (6) ---
    "arch_01_multiregion_vpc": _d2_header("clean-light", "right")
    + """\
client: External Client

edge: Edge DNS (DMZ) {
  label.near: outside-bottom-left
  dns: Geo Failover DNS (HA x2)
}

primary: Primary Region VPC {
  gw: API Gateway (HA x3)
  orders: Order Service (HA x3)
  pg_pri: Primary Postgres (pg17)
  gw -> orders: mTLS {
    style.fill: "#ffffff"
  }
  orders -> pg_pri: write {
    style.fill: "#ffffff"
  }
}

standby: Standby Region VPC {
  label.near: outside-bottom-left
  dr_api: Standby API (HA x2)
  pg_rep: Replica Postgres (pg17)
  dr_api -> pg_rep: read {
    style.fill: "#ffffff"
  }
}

client -> edge.dns: TLS 1.3 {
  style.fill: "#ffffff"
}
edge.dns -> primary.gw: active {
  style.fill: "#ffffff"
}
edge.dns -> standby.dr_api: failover {
  style.fill: "#ffffff"
}
primary.pg_pri -> standby.pg_rep: WAL sync {
  style.fill: "#ffffff"
}
""",
    "arch_02_event_ingestion_pipeline": _d2_header("clean-light", "right")
    + """\
iot: IoT Edge Devices

dmz: DMZ Ingest {
  label.near: outside-bottom-left
  collector: Ingest Collector (HA x3)
}

analytics: Private Analytics {
  label.near: outside-bottom-left
  kafka: Kafka Broker (queue x3)
  proc: Stream Processor (HA x4)
  lake: Parquet Lake (Iceberg)
  kafka -> proc: consume {
    style.fill: "#ffffff"
  }
  proc -> lake: flush {
    style.fill: "#ffffff"
  }
}

iot -> dmz.collector: MQTTS {
  style.fill: "#ffffff"
}
dmz.collector -> analytics.kafka: publish {
  style.fill: "#ffffff"
}
""",
    "arch_03_zero_trust_auth": _d2_header("clean-light", "right")
    + """\
user: Workforce Client

edge: Edge Perimeter {
  label.near: outside-bottom-left
  proxy: Identity Proxy (HA x2)
}

id_core: Identity Core {
  label.near: outside-bottom-left
  oidc: OIDC Provider (HA x2)
  policy: Policy Engine (HA x2)
  vault: Vault Secrets (HA x3)
  oidc -> policy: claims {
    style.fill: "#ffffff"
  }
  policy -> vault: lease {
    style.fill: "#ffffff"
  }
}

user -> edge.proxy: TLS 1.3 {
  style.fill: "#ffffff"
}
edge.proxy -> id_core.oidc: JWT check {
  style.fill: "#ffffff"
}
""",
    "arch_04_microservice_mesh": _d2_header("clean-dark", "right")
    + """\
mobile: Mobile App

pub: Public Edge {
  envoy: Ingress Envoy (HA x3)
}

mesh: Private Mesh {
  catalog: Catalog Service (HA x3)
  checkout: Checkout Service (HA x3)
  pay_q: Payment Queue (HA x3)
  ledger: Ledger DB (pg17)
  catalog -> ledger: stock
  checkout -> pay_q: charge
  pay_q -> ledger: settle
}

mobile -> pub.envoy: HTTPS
pub.envoy -> mesh.catalog: browse
pub.envoy -> mesh.checkout: order
""",
    "arch_05_cicd_supply_chain": _d2_header("clean-light", "right")
    + """\
dev: Developer

dev_z: Dev Zone {
  label.near: outside-bottom-left
  forge: Git Forge (HA x2)
}

build_z: Hardened Build {
  label.near: outside-bottom-left
  runner: Build Runner (HA x4)
  signer: SBOM Signer (HA x2)
  runner -> signer: attest {
    style.fill: "#ffffff"
  }
}

prod_z: Production {
  label.near: outside-bottom-left
  reg: OCI Registry (HA x3)
  deploy: Deploy Controller (HA x2)
  reg -> deploy: verify {
    style.fill: "#ffffff"
  }
}

dev -> dev_z.forge: git push {
  style.fill: "#ffffff"
}
dev_z.forge -> build_z.runner: webhook {
  style.fill: "#ffffff"
}
build_z.signer -> prod_z.reg: push oci {
  style.fill: "#ffffff"
}
""",
    "arch_06_multi_tenant_saas": _d2_header("clean-dark", "right")
    + """\
admin: Tenant Admin

cp: Control Plane {
  router: Edge Router (HA x3)
  t_api: Tenant API (HA x3)
  billing: Billing Worker (HA x2)
  router -> t_api: authz
  t_api -> billing: meter
}

dp: Data Plane {
  shard: Shard Router (HA x3)
  t_store: Tenant Store (pg17)
  shard -> t_store: tenant sql
}

admin -> cp.router: HTTPS
cp.t_api -> dp.shard: dispatch
""",
    # --- wire (4) ---
    "wire_01_saas_onboarding_modal": _d2_header("clean-light", "right")
    + """\
setup: Workspace Setup {
  ws_name: Workspace Name {
    width: 240
    height: 48
  }
  email: Work Email {
    width: 240
    height: 48
  }
  create_btn: Create Workspace {
    width: 180
    height: 48
  }
  skip_btn: Skip Setup {
    width: 156
    height: 48
  }
}

welcome: Welcome Checklist {
  start_btn: Open Console {
    width: 200
    height: 48
  }
}

setup.create_btn -> welcome: provision
""",
    "wire_02_settings_split_pane": _d2_header("clean-light", "right")
    + """\
settings: Workspace Settings {
  nav: Settings Nav {
    grid-columns: 1
    grid-gap: 10
    profile: Profile {
      width: 140
      height: 44
    }
    security: Security {
      width: 140
      height: 44
    }
    billing: Billing {
      width: 140
      height: 44
    }
  }
  api_key: API Key {
    width: 240
    height: 48
  }
  webhook: Webhook URL {
    width: 240
    height: 48
  }
  save_btn: Save Changes {
    width: 180
    height: 48
  }
  rotate_btn: Rotate Key {
    width: 180
    height: 48
  }
}

confirm: Confirm Rotation {
  confirm_btn: Confirm Rotate {
    width: 200
    height: 48
  }
}

settings.rotate_btn -> confirm: rotate
""",
    "wire_03_mobile_checkout": _d2_header("clean-light", "right")
    + """\
pay: Payment {
  grid-columns: 1
  grid-gap: 24
  status: "9:41  |  Checkout" {
    width: 296
    height: 48
  }
  card_name: Cardholder Name {
    width: 296
    height: 48
  }
  promo: Promo Code {
    width: 296
    height: 48
  }
  summary: "Order Total: USD 49.00" {
    width: 296
    height: 140
  }
  pay_btn: Pay Now {
    width: 296
    height: 48
  }
}

receipt: Order Receipt {
  grid-columns: 1
  grid-gap: 24
  status: "9:42  |  Confirmed" {
    width: 296
    height: 48
  }
  details: "Order #4821 Confirmed" {
    width: 296
    height: 284
  }
  track_btn: Track Order {
    width: 296
    height: 48
  }
}

pay.pay_btn -> receipt: authorize
""",
    "wire_04_observability_dashboard": _d2_header("clean-dark", "right")
    + """\
console: Incident Console {
  nav: Metrics | Logs | Traces {
    width: 240
    height: 48
  }
  promql: PromQL Query {
    width: 260
    height: 48
  }
  run_btn: Run Query {
    width: 180
    height: 48
  }
  ack_btn: Acknowledge {
    width: 180
    height: 48
  }
}

detail: Alert Detail {
  esc_btn: Escalate On-Call {
    width: 220
    height: 48
  }
}

console.ack_btn -> detail: inspect
""",
}


# ---------------------------------------------------------------------------
# 6. Graphviz DOT Baselines (12: figure, arch)
# ---------------------------------------------------------------------------


def _dot_edge_lbl(text: str) -> str:
    """Native zero-border HTML table edge label with cell padding to clear splines."""
    return (
        f'<<TABLE BORDER="0" CELLBORDER="0" CELLPADDING="5">'
        f"<TR><TD>{_esc(text)}</TD></TR></TABLE>>"
    )


def _dot_graph(
    name: str,
    theme: str,
    rankdir: str,
    body: str,
    *,
    nodesep: float = 0.6,
    ranksep: float = 0.8,
    arrowsize: float | None = None,
) -> str:
    pal = THEMES[theme]
    arrow_attr = f', arrowsize="{arrowsize:g}"' if arrowsize is not None else ""
    return (
        f"digraph {name} {{\n"
        f"  rankdir={rankdir};\n"
        f'  bgcolor="{pal["bg"]}";\n'
        f'  graph [fontname="IBM Plex Sans", fontsize=12, pad="0.35", nodesep="{nodesep:g}", '
        f'ranksep="{ranksep:g}", labeljust="l", fontcolor="{pal["primary_ink"]}"];\n'
        f'  node [shape=box, style="rounded,filled", fontname="IBM Plex Sans", fontsize=11, '
        f'fillcolor="{pal["surface"]}", color="{pal["border"]}", fontcolor="{pal["primary_ink"]}", '
        f'margin="0.22,0.12"];\n'
        f'  edge [fontname="IBM Plex Sans", fontsize=10, color="{pal["edge"]}", '
        f'fontcolor="{pal["primary_ink"]}"{arrow_attr}];\n'
        f"{body}"
        "}\n"
    )


def _dot_cluster(
    cid: str,
    label: str,
    theme: str,
    lines: list[str],
    *,
    labelloc: str = "t",
) -> str:
    pal = THEMES[theme]
    inner = "\n".join(f"    {ln}" for ln in lines)
    return (
        f"  subgraph cluster_{cid} {{\n"
        f'    label="{label}";\n'
        f'    labelloc="{labelloc}";\n'
        f'    style="rounded,filled";\n'
        f'    fillcolor="{pal["zone_fill"]}";\n'
        f'    color="{pal["border"]}";\n'
        f'    fontcolor="{pal["primary_ink"]}";\n'
        f"{inner}\n"
        "  }\n"
    )


DOT_SOURCES: dict[str, str] = {
    "fig_01_memory_hierarchy": _dot_graph(
        "memory_hierarchy",
        "clean-light",
        "TB",
        _dot_cluster(
            "on_die",
            "On-Die SRAM",
            "clean-light",
            [
                'regs [label="CPU Registers (0.3 ns | 1 KB)"];',
                'l1 [label="L1 Cache (1 ns | 64 KB)"];',
                'l2 [label="L2 Cache (4 ns | 1 MB)"];',
            ],
            labelloc="t",
        )
        + _dot_cluster(
            "off_die",
            "Off-Die Storage",
            "clean-light",
            [
                'dram [label="Main DRAM (65 ns | 64 GB)"];',
                'nvme [label="NVMe SSD (80 us | 4 TB)"];',
            ],
            labelloc="b",
        )
        + f"  regs -> l1 [label={_dot_edge_lbl('1 cycle')}];\n"
        + f"  l1 -> l2 [label={_dot_edge_lbl('128 B/cyc')}];\n"
        + f"  l2 -> dram [label={_dot_edge_lbl('64 GB/s')}];\n"
        + f"  dram -> nvme [label={_dot_edge_lbl('PCIe Gen5')}];\n",
    ),
    "fig_02_fsm_protocol": _dot_graph(
        "fsm_protocol",
        "clean-light",
        "LR",
        '  closed [label="Closed (idle)"];\n'
        '  syn_sent [label="SynSent (await ACK)"];\n'
        '  established [label="Established (data stream)"];\n'
        '  closing [label="Closing (drain TX)"];\n'
        '  time_wait [label="TimeWait (2x MSL)"];\n'
        '  note [shape=box, style="filled", fillcolor="#eff6ff", color="#2563eb", '
        'label="Retry Policy: max 5, exp backoff"];\n'
        + f"  closed -> syn_sent [label={_dot_edge_lbl('SYN')}];\n"
        + f"  syn_sent -> established [label={_dot_edge_lbl('SYN-ACK')}];\n"
        + f"  established -> closing [label={_dot_edge_lbl('FIN')}];\n"
        + f"  closing -> time_wait [label={_dot_edge_lbl('FIN-ACK')}];\n"
        + f"  time_wait -> closed [label={_dot_edge_lbl('Timeout')}];\n",
        nodesep=0.65,
        ranksep=0.85,
        arrowsize=1.2,
    ),
    "fig_03_optical_ray_path": _dot_graph(
        "optical_ray_path",
        "blueprint",
        "LR",
        _dot_cluster(
            "illum",
            "Illumination Stage",
            "blueprint",
            [
                'laser [label="Laser Source (532 nm)"];',
                'coll [label="Beam Collimator (f=50mm)"];',
                'lens [label="Focusing Lens (NA 0.45)"];',
            ],
        )
        + _dot_cluster(
            "detect",
            "Detection Stage",
            "blueprint",
            [
                'dichroic [label="Dichroic Mirror (550 nm)"];',
                'cmos [label="CMOS Detector (16-bit)"];',
            ],
        )
        + f"  laser -> coll [label={_dot_edge_lbl('532 nm')}];\n"
        + f"  coll -> lens [label={_dot_edge_lbl('collimated')}];\n"
        + f"  lens -> dichroic [label={_dot_edge_lbl('focused')}];\n"
        + f"  dichroic -> cmos [label={_dot_edge_lbl('emission')}];\n",
    ),
    "fig_04_neural_transformer_block": _dot_graph(
        "transformer_block",
        "clean-dark",
        "LR",
        '  embed [label="Token Embedding [B, T, d]"];\n'
        '  ln1 [label="LayerNorm 1 (RMSNorm)"];\n'
        '  attn [label="Multi-Head Attention"];\n'
        '  mlp [label="Feed-Forward MLP (4x)"];\n'
        '  ln2 [label="LayerNorm 2 (final)"];\n'
        '  logits [label="Output Logits [B, T, V]"];\n'
        + f"  embed -> ln1 [label={_dot_edge_lbl('tokens')}];\n"
        + f"  ln1 -> attn [label={_dot_edge_lbl('QKV')}];\n"
        + f"  attn -> mlp [label={_dot_edge_lbl('resid + attn')}];\n"
        + f"  mlp -> ln2 [label={_dot_edge_lbl('resid + mlp')}];\n"
        + f"  ln2 -> logits [label={_dot_edge_lbl('LM head')}];\n",
    ),
    "fig_05_free_body_diagram": _dot_graph(
        "free_body",
        "clean-light",
        "TB",
        '  moment [label="Reaction Moment (Mz = 900 N-m)"];\n'
        '  load [label="Applied Load (450 N)"];\n'
        '  wall [label="Cantilever Wall (fixed support)"];\n'
        '  beam [label="Beam Mass (12 kg | L = 2 m)"];\n'
        '  friction [label="Friction Force (95 N)"];\n'
        '  reaction [label="Support Reaction (Ry = 568 N)"];\n'
        '  gravity [label="Gravity Force (118 N)"];\n'
        '  note [shape=box, style="filled", fillcolor="#eff6ff", color="#2563eb", '
        'label="Static Equilibrium: sum F = 0, sum M = 0"];\n'
        '  { rank=same; moment; load; }\n'
        '  { rank=same; wall; beam; friction; }\n'
        '  { rank=same; reaction; gravity; note; }\n'
        + f"  moment -> wall [label={_dot_edge_lbl('Mz')}];\n"
        + f"  wall -> reaction [dir=back, label={_dot_edge_lbl('+Ry')}];\n"
        + f"  wall -> beam [label={_dot_edge_lbl('fixed')}];\n"
        + f"  load -> beam [label={_dot_edge_lbl('-450 N')}];\n"
        + f"  beam -> gravity [label={_dot_edge_lbl('-mg')}];\n"
        + f"  beam -> friction [dir=back, label={_dot_edge_lbl('-Fx')}];\n",
        nodesep=0.8,
        ranksep=0.85,
    ),
    "fig_06_signal_dsp_chain": _dot_graph(
        "signal_dsp",
        "clean-dark",
        "LR",
        _dot_cluster(
            "analog",
            "Analog Front-End",
            "clean-dark",
            [
                'aaf [label="Anti-Alias Filter (20 kHz)"];',
                'adc [label="16-bit ADC (96 kS/s)"];',
            ],
        )
        + _dot_cluster(
            "digital",
            "Digital Core",
            "clean-dark",
            [
                'dec [label="FIR Decimator (24 kS/s)"];',
                'fft [label="FFT Analyzer (1024-pt)"];',
                'buf [label="Ring Buffer (64 KB)"];',
            ],
        )
        + f"  aaf -> adc [label={_dot_edge_lbl('V_in')}];\n"
        + f"  adc -> dec [label={_dot_edge_lbl('96 kS/s')}];\n"
        + f"  dec -> fft [label={_dot_edge_lbl('24 kS/s')}];\n"
        + f"  fft -> buf [label={_dot_edge_lbl('bins')}];\n",
    ),
    "arch_01_multiregion_vpc": _dot_graph(
        "multiregion_vpc",
        "clean-light",
        "LR",
        '  client [label="External Client"];\n'
        + _dot_cluster("edge", "Edge DNS", "clean-light", ['dns [label="Geo Failover DNS (HA x2)"];'])
        + _dot_cluster(
            "primary",
            "Primary Region VPC",
            "clean-light",
            [
                'gw [label="API Gateway (HA x3)"];',
                'orders [label="Order Service (HA x3)"];',
                'pg_pri [label="Primary Postgres (pg17)"];',
            ],
        )
        + _dot_cluster(
            "standby",
            "Standby Region VPC",
            "clean-light",
            [
                'dr_api [label="Standby API (HA x2)"];',
                'pg_rep [label="Replica Postgres (pg17)"];',
            ],
            labelloc="b",
        )
        + f"  client -> dns [label={_dot_edge_lbl('TLS 1.3')}];\n"
        + f"  dns -> gw [label={_dot_edge_lbl('active')}];\n"
        + f"  dns -> dr_api [label={_dot_edge_lbl('failover')}];\n"
        + f"  gw -> orders [label={_dot_edge_lbl('mTLS')}];\n"
        + f"  orders -> pg_pri [label={_dot_edge_lbl('write')}];\n"
        + f"  pg_pri -> pg_rep [label={_dot_edge_lbl('WAL sync')}];\n"
        + f"  dr_api -> pg_rep [label={_dot_edge_lbl('read')}];\n",
    ),
    "arch_02_event_ingestion_pipeline": _dot_graph(
        "event_ingestion",
        "clean-light",
        "LR",
        '  iot [label="IoT Edge Devices"];\n'
        + _dot_cluster("dmz", "DMZ Ingest", "clean-light", ['collector [label="Ingest Collector (HA x3)"];'])
        + _dot_cluster(
            "analytics",
            "Private Analytics",
            "clean-light",
            [
                'kafka [label="Kafka Broker (queue x3)"];',
                'proc [label="Stream Processor (HA x4)"];',
                'lake [label="Parquet Lake (Iceberg)"];',
            ],
        )
        + f"  iot -> collector [label={_dot_edge_lbl('MQTTS')}];\n"
        + f"  collector -> kafka [label={_dot_edge_lbl('publish')}];\n"
        + f"  kafka -> proc [label={_dot_edge_lbl('consume')}];\n"
        + f"  proc -> lake [label={_dot_edge_lbl('flush')}];\n",
    ),
    "arch_03_zero_trust_auth": _dot_graph(
        "zero_trust_auth",
        "clean-light",
        "LR",
        '  user [label="Workforce Client"];\n'
        + _dot_cluster("edge", "Edge Perimeter", "clean-light", ['proxy [label="Identity Proxy (HA x2)"];'])
        + _dot_cluster(
            "id_core",
            "Identity Core",
            "clean-light",
            [
                'oidc [label="OIDC Provider (HA x2)"];',
                'policy [label="Policy Engine (HA x2)"];',
                'vault [label="Vault Secrets (HA x3)"];',
            ],
        )
        + f"  user -> proxy [label={_dot_edge_lbl('TLS 1.3')}];\n"
        + f"  proxy -> oidc [label={_dot_edge_lbl('JWT check')}];\n"
        + f"  oidc -> policy [label={_dot_edge_lbl('claims')}];\n"
        + f"  policy -> vault [label={_dot_edge_lbl('lease')}];\n",
    ),
    "arch_04_microservice_mesh": _dot_graph(
        "microservice_mesh",
        "clean-dark",
        "LR",
        '  mobile [label="Mobile App"];\n'
        + _dot_cluster("pub", "Public Edge", "clean-dark", ['envoy [label="Ingress Envoy (HA x3)"];'])
        + _dot_cluster(
            "mesh",
            "Private Mesh",
            "clean-dark",
            [
                'catalog [label="Catalog Service (HA x3)"];',
                'checkout [label="Checkout Service (HA x3)"];',
                'pay_q [label="Payment Queue (HA x3)"];',
                'ledger [label="Ledger DB (pg17)"];',
            ],
        )
        + f"  mobile -> envoy [label={_dot_edge_lbl('HTTPS')}];\n"
        + f"  envoy -> catalog [label={_dot_edge_lbl('browse')}];\n"
        + f"  envoy -> checkout [label={_dot_edge_lbl('order')}];\n"
        + f"  catalog -> ledger [label={_dot_edge_lbl('stock')}];\n"
        + f"  checkout -> pay_q [label={_dot_edge_lbl('charge')}];\n"
        + f"  pay_q -> ledger [label={_dot_edge_lbl('settle')}];\n",
    ),
    "arch_05_cicd_supply_chain": _dot_graph(
        "cicd_supply_chain",
        "clean-light",
        "LR",
        '  dev [label="Developer"];\n'
        + _dot_cluster("dev_z", "Dev Zone", "clean-light", ['forge [label="Git Forge (HA x2)"];'])
        + _dot_cluster(
            "build_z",
            "Hardened Build",
            "clean-light",
            [
                'runner [label="Build Runner (HA x4)"];',
                'signer [label="SBOM Signer (HA x2)"];',
            ],
        )
        + _dot_cluster(
            "prod_z",
            "Production",
            "clean-light",
            [
                'reg [label="OCI Registry (HA x3)"];',
                'deploy [label="Deploy Controller (HA x2)"];',
            ],
        )
        + f"  dev -> forge [label={_dot_edge_lbl('git push')}];\n"
        + f"  forge -> runner [label={_dot_edge_lbl('webhook')}];\n"
        + f"  runner -> signer [label={_dot_edge_lbl('attest')}];\n"
        + f"  signer -> reg [label={_dot_edge_lbl('push oci')}];\n"
        + f"  reg -> deploy [label={_dot_edge_lbl('verify')}];\n",
    ),
    "arch_06_multi_tenant_saas": _dot_graph(
        "multi_tenant_saas",
        "clean-dark",
        "LR",
        '  admin [label="Tenant Admin"];\n'
        + _dot_cluster(
            "cp",
            "Control Plane",
            "clean-dark",
            [
                'router [label="Edge Router (HA x3)"];',
                't_api [label="Tenant API (HA x3)"];',
                'billing [label="Billing Worker (HA x2)"];',
            ],
        )
        + _dot_cluster(
            "dp",
            "Data Plane",
            "clean-dark",
            [
                'shard [label="Shard Router (HA x3)"];',
                't_store [label="Tenant Store (pg17)"];',
            ],
        )
        + f"  admin -> router [label={_dot_edge_lbl('HTTPS')}];\n"
        + f"  router -> t_api [label={_dot_edge_lbl('authz')}];\n"
        + f"  t_api -> billing [label={_dot_edge_lbl('meter')}];\n"
        + f"  t_api -> shard [label={_dot_edge_lbl('dispatch')}];\n"
        + f"  shard -> t_store [label={_dot_edge_lbl('tenant sql')}];\n",
        nodesep=0.75,
        ranksep=0.9,
    ),
}


# ---------------------------------------------------------------------------
# 7. ezdxf Baseline Scripts (4: cad2d) with D-008 ezdxf 1.4.4 Extents Fix
# ---------------------------------------------------------------------------

_EZDXF_COMMON = '''\
#!/usr/bin/env python3
"""Deterministic ezdxf R2010 baseline generator for {task_id}."""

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
    msp.add_line((cx - ext, cy), (cx + ext, cy), dxfattribs={{"layer": "CENTER"}})
    msp.add_line((cx, cy - ext), (cx, cy + ext), dxfattribs={{"layer": "CENTER"}})
'''

def _dxf_proj_loop_literal(
    loop: tuple[tuple[float, float], ...],
    ox: float = 10.0,
    oy: float = 75.0,
    svg_h: float = 50.0,
) -> str:
    """Format an SVG Y-down projection loop into a DXF Y-up coordinate list literal."""
    pts = [(round(ox + px, 4), round(oy + (svg_h - py), 4)) for px, py in loop]
    lines: list[str] = ["["]
    for i in range(0, len(pts), 4):
        chunk = ", ".join(f"({x}, {y})" for x, y in pts[i : i + 4])
        lines.append(f"        {chunk},")
    lines.append("    ]")
    return "\n".join(lines)


EZDXF_SOURCES: dict[str, str] = {
    "cad_01_mounting_bracket": _EZDXF_COMMON.format(task_id="cad_01_mounting_bracket")
    + """

def build(out_path: Path) -> None:
    doc = _setup_doc()
    msp = doc.modelspace()
    pts = [(0.0, 0.0), (120.0, 0.0), (120.0, 42.0), (44.0, 42.0), (44.0, 84.0), (0.0, 84.0)]
    filleted = _filleted_lwpoly_pts(pts, 4.0)
    msp.add_lwpolyline(filleted, format="xyb", close=True, dxfattribs={"layer": "OUTLINE"})
    msp.add_circle((20.0, 21.0), 6.0, dxfattribs={"layer": "OUTLINE"})
    msp.add_circle((100.0, 21.0), 6.0, dxfattribs={"layer": "OUTLINE"})
    _add_centerlines(msp, 20.0, 21.0, 6.0)
    _add_centerlines(msp, 100.0, 21.0, 6.0)

    hatch = msp.add_hatch(dxfattribs={"layer": "HATCH"})
    hatch.set_pattern_fill("ANSI31", scale=1.5, style=ezdxf.const.HATCH_STYLE_NORMAL)
    hatch.paths.add_polyline_path(
        filleted, is_closed=True, flags=ezdxf.const.BOUNDARY_PATH_EXTERNAL
    )
    for cx, cy, r in [(20.0, 21.0, 6.0), (100.0, 21.0, 6.0)]:
        ep = hatch.paths.add_edge_path(flags=ezdxf.const.BOUNDARY_PATH_OUTERMOST)
        ep.add_arc(center=(cx, cy), radius=r, start_angle=0.0, end_angle=360.0)

    d1 = msp.add_linear_dim(
        base=(60.0, -14.0), p1=(0.0, 0.0), p2=(120.0, 0.0),
        text="120.0", dxfattribs={"layer": "DIMS"},
    )
    d1.render()
    d2 = msp.add_linear_dim(
        base=(60.0, 54.0), p1=(20.0, 42.0), p2=(100.0, 42.0),
        text="80.0", dxfattribs={"layer": "DIMS"},
    )
    d2.render()
    d3 = msp.add_radius_dim(
        center=(20.0, 21.0), radius=6.0, angle=135.0,
        text="R6.0", dxfattribs={"layer": "DIMS"},
    )
    d3.render()

    mt = msp.add_mtext("Mounting Bracket 6061-T6", dxfattribs={"layer": "ANNO", "char_height": 3.5})
    mt.set_location((55.0, 74.0))
    _finalize_and_save(doc, out_path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 cad_01_mounting_bracket.py <out.dxf>")
    build(Path(sys.argv[1]))
""",
    "cad_02_enclosure_panel_cutouts": _EZDXF_COMMON.format(task_id="cad_02_enclosure_panel_cutouts")
    + """

def build(out_path: Path) -> None:
    doc = _setup_doc()
    msp = doc.modelspace()
    pts = [(0.0, 0.0), (160.0, 0.0), (160.0, 80.0), (0.0, 80.0)]
    filleted = _filleted_lwpoly_pts(pts, 3.0)
    msp.add_lwpolyline(filleted, format="xyb", close=True, dxfattribs={"layer": "OUTLINE"})
    for cx, cy in [(15.0, 12.0), (145.0, 12.0), (15.0, 68.0), (145.0, 68.0)]:
        msp.add_circle((cx, cy), 2.5, dxfattribs={"layer": "OUTLINE"})
        _add_centerlines(msp, cx, cy, 2.5)
    for cx, cy in [(55.0, 40.0), (105.0, 40.0)]:
        msp.add_circle((cx, cy), 8.0, dxfattribs={"layer": "OUTLINE"})
        _add_centerlines(msp, cx, cy, 8.0)

    d1 = msp.add_linear_dim(
        base=(80.0, -14.0), p1=(0.0, 0.0), p2=(160.0, 0.0),
        text="160.0", dxfattribs={"layer": "DIMS"},
    )
    d1.render()
    d2 = msp.add_linear_dim(
        base=(80.0, 92.0), p1=(15.0, 80.0), p2=(145.0, 80.0),
        text="130.0", dxfattribs={"layer": "DIMS"},
    )
    d2.render()
    d3 = msp.add_diameter_dim(
        center=(55.0, 40.0), radius=8.0, angle=135.0,
        text="16.0", dxfattribs={"layer": "DIMS"},
    )
    d3.render()

    mt = msp.add_mtext("Front Enclosure Panel 5052-H32", dxfattribs={"layer": "ANNO", "char_height": 3.5})
    mt.set_location((10.0, 104.0))
    _finalize_and_save(doc, out_path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 cad_02_enclosure_panel_cutouts.py <out.dxf>")
    build(Path(sys.argv[1]))
""",
    "cad_03_exploded_3d_proj": _EZDXF_COMMON.format(task_id="cad_03_exploded_3d_proj")
    + f"""

def build(out_path: Path) -> None:
    doc = _setup_doc()
    doc.layers.add("PROJECTION", color=5)
    msp = doc.modelspace()

    # Upper bracket orthographic projection matching `part_bracket_3d.sculta` / `part_bracket_ortho.svg`
    # placed at (x=10, y=75) in DXF Y-up space: 100x50 mm outer, 20x16 mm recess at x=50..70 y=92..108,
    # and exact frozen 32-vertex bore_a / bore_b contours.
    proj_pts = [(10.0, 75.0), (110.0, 75.0), (110.0, 125.0), (10.0, 125.0)]
    recess_pts = [(50.0, 92.0), (70.0, 92.0), (70.0, 108.0), (50.0, 108.0)]
    bore_a_pts = {_dxf_proj_loop_literal(PART_BRACKET_BORE_A_LOOP)}
    bore_b_pts = {_dxf_proj_loop_literal(PART_BRACKET_BORE_B_LOOP)}
    msp.add_lwpolyline(proj_pts, close=True, dxfattribs={{"layer": "PROJECTION"}})
    msp.add_lwpolyline(recess_pts, close=True, dxfattribs={{"layer": "PROJECTION"}})
    msp.add_lwpolyline(bore_a_pts, close=True, dxfattribs={{"layer": "PROJECTION"}})
    msp.add_lwpolyline(bore_b_pts, close=True, dxfattribs={{"layer": "PROJECTION"}})

    # Lower mating gasket plate on profile layer (100x38 mm, R3 fillets, two R5 bores)
    gasket_pts = [(10.0, 0.0), (110.0, 0.0), (110.0, 38.0), (10.0, 38.0)]
    gasket_filleted = _filleted_lwpoly_pts(gasket_pts, 3.0)
    msp.add_lwpolyline(gasket_filleted, format="xyb", close=True, dxfattribs={{"layer": "OUTLINE"}})
    msp.add_circle((35.0, 19.0), 5.0, dxfattribs={{"layer": "OUTLINE"}})
    msp.add_circle((85.0, 19.0), 5.0, dxfattribs={{"layer": "OUTLINE"}})
    _add_centerlines(msp, 35.0, 19.0, 5.0)
    _add_centerlines(msp, 85.0, 19.0, 5.0)

    hatch = msp.add_hatch(dxfattribs={{"layer": "HATCH"}})
    hatch.set_pattern_fill("ANSI31", scale=1.5, style=ezdxf.const.HATCH_STYLE_NORMAL)
    hatch.paths.add_polyline_path(
        gasket_filleted, is_closed=True, flags=ezdxf.const.BOUNDARY_PATH_EXTERNAL
    )
    for cx, cy, r in [(35.0, 19.0, 5.0), (85.0, 19.0, 5.0)]:
        ep = hatch.paths.add_edge_path(flags=ezdxf.const.BOUNDARY_PATH_OUTERMOST)
        ep.add_arc(center=(cx, cy), radius=r, start_angle=0.0, end_angle=360.0)

    d1 = msp.add_linear_dim(
        base=(60.0, 62.0), p1=(35.0, 100.0), p2=(85.0, 100.0),
        text="50.0", dxfattribs={{"layer": "DIMS"}},
    )
    d1.render()
    d2 = msp.add_linear_dim(
        base=(60.0, -14.0), p1=(10.0, 0.0), p2=(110.0, 0.0),
        text="100.0", dxfattribs={{"layer": "DIMS"}},
    )
    d2.render()
    d3 = msp.add_radius_dim(
        center=(35.0, 19.0), radius=5.0, angle=135.0,
        text="R5.0", dxfattribs={{"layer": "DIMS"}},
    )
    d3.render()

    mt = msp.add_mtext("Exploded Bracket Assembly 6061-T6", dxfattribs={{"layer": "ANNO", "char_height": 3.5}})
    mt.set_location((10.0, 134.0))
    _finalize_and_save(doc, out_path)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python3 cad_03_exploded_3d_proj.py <out.dxf>")
    build(Path(sys.argv[1]))
""",
    "cad_04_flange_bolt_circle": _EZDXF_COMMON.format(task_id="cad_04_flange_bolt_circle")
    + """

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
""",
}


# ---------------------------------------------------------------------------
# 8. Deterministic File Emission & `--check` Drift Verification
# ---------------------------------------------------------------------------


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _suite_payload(suite_name: str, tasks: list[dict[str, Any]]) -> bytes:
    obj = {
        "suite": suite_name,
        "version": "1.0.0",
        "reference": SUITE_REFERENCE,
        "svg_oracle": "oracles/svg_oracle.py",
        "dxf_oracle": "oracles/dxf_oracle.py",
        "tasks": tasks,
    }
    return (json.dumps(obj, indent=2) + "\n").encode("utf-8")


def generate_all(fixtures_dir: Path, suites_dir: Path) -> None:
    # Sanity checks on contract invariants before writing (explicit exceptions, never disabled by -O).
    if len(TASKS) != 25:
        raise ValueError(f"Expected 25 tasks, got {len(TASKS)}")
    forbidden = ("sculta-pipe", "sculta-2d", "import_proj", "pack(")
    for t in TASKS:
        low = t["prompt"].lower()
        for bad in forbidden:
            if bad in low:
                raise ValueError(f"Prompt leakage `{bad}` in task `{t['id']}`")

    # 1. Projection assets (3D source + TOP ortho SVG + sidecar)
    sculta_3d_bytes, svg_bytes, meta_bytes = build_projection_assets()
    _write_bytes(fixtures_dir / "assets" / "part_bracket_3d.sculta", sculta_3d_bytes)
    _write_bytes(fixtures_dir / "assets" / "part_bracket_ortho.svg", svg_bytes)
    _write_bytes(
        fixtures_dir / "assets" / "part_bracket_ortho.svg.sculta-meta.json", meta_bytes
    )

    # 2. Per-task fixtures
    for t in TASKS:
        tid = t["id"]
        pack = t["pack"]
        theme = t["theme"]

        _write_bytes(
            fixtures_dir / "sculta" / f"{tid}.pipe",
            SCULTA_SOURCES[tid].encode("utf-8"),
        )
        _write_bytes(
            fixtures_dir / "raw_svg" / f"{tid}.svg",
            build_raw_svg(tid, pack, theme).encode("utf-8"),
        )
        if t["d2_fixture"] is not None:
            _write_bytes(
                fixtures_dir / "d2" / f"{tid}.d2",
                D2_SOURCES[tid].encode("utf-8"),
            )
        if t["dot_fixture"] is not None:
            _write_bytes(
                fixtures_dir / "dot" / f"{tid}.dot",
                DOT_SOURCES[tid].encode("utf-8"),
            )
        if t["ezdxf_fixture"] is not None:
            _write_bytes(
                fixtures_dir / "ezdxf" / f"{tid}.py",
                EZDXF_SOURCES[tid].encode("utf-8"),
            )

    # 3. Suite JSON files
    by_id = {t["id"]: t for t in TASKS}
    smoke_tasks = [by_id[sid] for sid in SMOKE_IDS]
    _write_bytes(suites_dir / "gate2_2d_25.json", _suite_payload("gate2_2d_25", TASKS))
    _write_bytes(
        suites_dir / "gate2_2d_smoke.json",
        _suite_payload("gate2_2d_smoke", smoke_tasks),
    )


def _collect_fixture_tree(root: Path) -> tuple[dict[str, bytes], dict[str, str]]:
    out: dict[str, bytes] = {}
    unreadable: dict[str, str] = {}
    if not root.exists():
        return out, unreadable
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root)
        rel_str = rel.as_posix()
        if p.is_symlink():
            unreadable[rel_str] = "symlink"
            continue
        if rel_str == "build_fixtures.py":
            continue
        if p.name == ".DS_Store":
            continue
        try:
            if p.is_dir():
                continue
        except OSError as exc:
            unreadable[rel_str] = str(exc)
            continue
        try:
            out[rel_str] = p.read_bytes()
        except OSError as exc:
            unreadable[rel_str] = str(exc)
    return out, unreadable


def check_determinism(fixtures_dir: Path, suites_dir: Path) -> int:
    # Check lexical paths before traversal, including a symlinked fixtures/ parent.
    for directory in (fixtures_dir.parent, fixtures_dir, suites_dir):
        if directory.is_symlink():
            print(f"Rejected symlinked output directory: {directory}", file=sys.stderr)
            return 1
    with tempfile.TemporaryDirectory(prefix="sculta_gate2_check_") as tmpdir:
        tmp_root = Path(tmpdir)
        tmp_fix = tmp_root / "fixtures_gate2"
        tmp_suites = tmp_root / "suites"
        generate_all(tmp_fix, tmp_suites)

        expected_fix, exp_unreadable = _collect_fixture_tree(tmp_fix)
        if exp_unreadable:
            raise ValueError(f"Generated temp fixture unreadable: {exp_unreadable}")
        actual_fix, unreadable_fix = _collect_fixture_tree(fixtures_dir)

        diffs: list[str] = []
        all_rels = sorted(set(expected_fix) | set(actual_fix) | set(unreadable_fix))
        for rel in all_rels:
            if rel in unreadable_fix:
                diffs.append(
                    f"UNREADABLE fixture: fixtures/gate2/{rel} ({unreadable_fix[rel]})"
                )
            elif rel not in actual_fix:
                diffs.append(f"MISSING fixture: fixtures/gate2/{rel}")
            elif rel not in expected_fix:
                diffs.append(f"EXTRA fixture: fixtures/gate2/{rel}")
            elif expected_fix[rel] != actual_fix[rel]:
                diffs.append(f"DRIFTED fixture: fixtures/gate2/{rel}")

        for sname in ("gate2_2d_25.json", "gate2_2d_smoke.json"):
            exp_path = tmp_suites / sname
            act_path = suites_dir / sname
            if act_path.is_symlink():
                diffs.append(f"UNREADABLE suite: suites/{sname} (symlink)")
            elif not act_path.exists():
                diffs.append(f"MISSING suite: suites/{sname}")
            else:
                try:
                    act_bytes = act_path.read_bytes()
                except OSError as exc:
                    diffs.append(f"UNREADABLE suite: suites/{sname} ({exc})")
                    continue
                if exp_path.read_bytes() != act_bytes:
                    diffs.append(f"DRIFTED suite: suites/{sname}")

        if diffs:
            for d in diffs:
                print(d, file=sys.stderr)
            return 1
        print(
            f"OK: {len(expected_fix)} generated fixture files + 2 suite JSONs "
            "are byte-identical."
        )
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Deterministic generator for the 25-task Gate 2 benchmark suite."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Verify generated files in fixtures/gate2/ and suites/ are byte-identical.",
    )
    args = parser.parse_args(argv)
    if args.check:
        return check_determinism(FIXTURES_DIR, SUITES_DIR)
    generate_all(FIXTURES_DIR, SUITES_DIR)
    print(f"Generated 25-task Gate 2 suite & fixtures under {FIXTURES_DIR} and {SUITES_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
