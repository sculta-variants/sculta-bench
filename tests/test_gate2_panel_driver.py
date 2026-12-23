import hashlib
import json
import os
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

from oracles.pdf_oracle import RgbImage
from oracles.svg_oracle import DEFAULT_BUNDLED_FONTS_DIR
from runners.gate2_agent_panel import (
    ASSETS_ROOT,
    DEFAULT_SUITE_25,
    DEFAULT_SUITE_SMOKE,
    DIAGRAM_PACKS,
    SMOKE_5_TASK_IDS,
    STRATIFIED_10_TASK_IDS,
    _assert_blind_clean,
    _blind_candidate_id,
    _copy_sandbox_outputs,
    _scrub_blind_text,
    _compute_fonts_dir_hash,
    _compute_package_evidence_sha256,
    _swap_dir_subtree,
    aggregate_agent_panel,
    build_gate2_blind_judge_prompt,
    build_gate2_blind_packages,
    build_gate2_judge_schema,
    build_gate2_task_prompt,
    build_panel_manifest,
    build_resvg_cmd,
    check_wave_entries,
    main as gate2_main,
    parse_gate2_provider_output,
    render_svg_contact_sheet,
    reparse_panel_entries,
    reuse_baselines_from_manifest,
    run_gate2_blind_judge,
    run_judge_phase,
    run_panel_entries,
    stage_task_assets,
    tools_for_task,
    wrap_sandboxed_cmd,
)
from runners.panel_media import encode_png_rgb

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_BLIND_TOKENS = (
    "sculta-2d",
    "sculta_2d",
    "sculta",
    "raw-svg",
    "raw_svg",
    "raw svg",
    "raw.svg",
    "d2",
    "claude",
    "codex",
    "agy",
    "anthropic",
    "openai",
    "google",
    "gemini",
)

FORBIDDEN_BLIND_WORD_TOKENS = ("opus", "sonnet", "haiku", "fable", "gpt")


def _valid_svg(terms: list[str], *, width: int = 640, height: int = 360) -> str:
    texts = []
    for idx, term in enumerate(terms):
        y = 70 + idx * 52
        texts.append(
            f'<rect x="40" y="{y - 24}" width="260" height="36" rx="4" '
            f'fill="#e2e8f0" stroke="#0f172a" stroke-width="1.5"/>'
            f'<text x="56" y="{y}" font-family="IBM Plex Sans" font-size="14" fill="#0f172a">{term}</text>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>'
        f'{"".join(texts)}'
        f"</svg>\n"
    )


def _valid_dxf_bytes(path: Path, terms: list[str]) -> None:
    import ezdxf

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 4
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (120, 0), (120, 60), (0, 60)], close=True)
    dim = msp.add_linear_dim(base=(0, -15), p1=(0, 0), p2=(120, 0))
    dim.render()
    dim2 = msp.add_linear_dim(base=(20, -28), p1=(20, 0), p2=(100, 0))
    dim2.render()
    dim3 = msp.add_linear_dim(base=(130, 0), p1=(120, 0), p2=(120, 6), angle=90)
    dim3.render()
    for idx, term in enumerate(terms):
        msp.add_text(term, dxfattribs={"height": 4.0, "insert": (10, 10 + idx * 8)})
    from ezdxf import bbox as ezdxf_bbox

    ext = ezdxf_bbox.extents(msp, fast=False)
    mn = (ext.extmin.x - 0.5, ext.extmin.y - 0.5, 0.0)
    mx = (ext.extmax.x + 0.5, ext.extmax.y + 0.5, 0.0)
    msp.dxf.extmin = mn
    msp.dxf.extmax = mx
    doc.header["$EXTMIN"] = mn
    doc.header["$EXTMAX"] = mx
    doc.saveas(str(path))


def _write_solid_png(path: Path, rgb: tuple[int, int, int] = (240, 244, 248)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = RgbImage(width=80, height=60, pixels=bytes(rgb) * (80 * 60))
    path.write_bytes(encode_png_rgb(img))


_TEST_FONTS_HASH = "f" * 64


def _full_systems_report_dict(
    *,
    suite: str = "gate2_2d_25",
    oracle_ok_count: int = 25,
    tasks_total: int = 25,
    tasks_applicable: int = 25,
    task_slice: int = 25,
    warm_p50_ms: float | int | bool | None = 6.1,
    dxf_passed: int = 4,
    dxf_total: int = 4,
    sidecar_passed: int = 25,
    internal_passed: int = 25,
    warm_failed_runs: int = 0,
    cold_failed_runs: int = 0,
    include_by_pack: bool = True,
) -> dict:
    canon = json.loads(DEFAULT_SUITE_25.read_text(encoding="utf-8"))
    tasks_out = []
    pack_totals: dict[str, int] = {}
    pack_ok: dict[str, int] = {}
    pack_sidecar_ok: dict[str, int] = {}
    pack_dxf_ok: dict[str, int] = {}
    pack_dxf_tot: dict[str, int] = {}
    for idx, t in enumerate(canon["tasks"]):
        pk = t["pack"]
        ok = idx < oracle_ok_count
        sidecar_ok = idx < sidecar_passed
        internal_ok = idx < internal_passed
        dxf_applicable = pk == "cad2d"
        pack_totals[pk] = pack_totals.get(pk, 0) + 1
        pack_ok[pk] = pack_ok.get(pk, 0) + (1 if ok else 0)
        pack_sidecar_ok[pk] = pack_sidecar_ok.get(pk, 0) + (1 if sidecar_ok else 0)
        if dxf_applicable:
            pack_dxf_tot[pk] = pack_dxf_tot.get(pk, 0) + 1
            dxf_oracle_ok = pack_dxf_tot[pk] <= dxf_passed
            pack_dxf_ok[pk] = pack_dxf_ok.get(pk, 0) + (1 if dxf_oracle_ok else 0)
        else:
            dxf_oracle_ok = True
        if idx < task_slice:
            tasks_out.append(
                {
                    "id": t["id"],
                    "pack": pk,
                    "sculta_2d": {
                        "oracle_ok": ok,
                        "sidecar_ok": sidecar_ok,
                        "internal_ok": internal_ok,
                        "dxf_applicable": dxf_applicable,
                        "dxf_oracle_ok": dxf_oracle_ok,
                    },
                }
            )
    summary: dict = {
        "tasks_total": tasks_total,
        "sculta_2d": {
            "tasks_applicable": tasks_applicable,
            "internal_passed": internal_passed,
            "warm_failed_runs": warm_failed_runs,
            "cold_failed_runs": cold_failed_runs,
            "oracle_passed": oracle_ok_count,
            "oracle_pass_rate_pct": round((oracle_ok_count / 25.0) * 100.0, 2),
            "dxf_passed": dxf_passed,
            "dxf_total": dxf_total,
            "sidecar_passed": sidecar_passed,
            "warm_p50_ms": warm_p50_ms,
        },
    }
    if include_by_pack:
        summary["by_pack"] = {
            pk: {
                "tasks": pack_totals[pk],
                "sculta_2d_oracle_ok": pack_ok[pk],
                "sculta_2d_sidecar_ok": pack_sidecar_ok[pk],
                "sculta_2d_dxf_ok": pack_dxf_ok.get(pk, 0),
                "sculta_2d_dxf_total": pack_dxf_tot.get(pk, 0),
            }
            for pk in pack_totals
        }
    return {"suite": suite, "summary": summary, "tasks": tasks_out}


def _assert_no_blind_leaks(text: str, label: str) -> None:
    import re

    low = text.lower()
    # Allow-list ONLY exact 16-hex `"seed_hash"` field (no pkg_ or general hex allow-list).
    scrubbed = re.sub(r'"seed_hash"\s*:\s*"[0-9a-f]{16}"', '"seed_hash":"HASH"', low)
    for tok in FORBIDDEN_BLIND_TOKENS:
        assert tok not in scrubbed, f"found forbidden token `{tok}` in {label}"
    for wtok in FORBIDDEN_BLIND_WORD_TOKENS:
        assert re.search(rf"(?<![A-Za-z0-9]){re.escape(wtok)}(?![A-Za-z0-9])", scrubbed) is None, (
            f"found forbidden word token `{wtok}` in {label}"
        )


class Gate2PanelDriverTests(unittest.TestCase):
    def test_subsets_exact_run_counts_and_stratified_coverage(self) -> None:
        # smoke-5: 3 diagram x 3 + 2 non-diagram x 2 = 13/provider, 39 total
        m_smoke = build_panel_manifest(suite_path=DEFAULT_SUITE_SMOKE, subset="smoke-5")
        self.assertEqual([t["id"] for t in m_smoke["tasks"]], SMOKE_5_TASK_IDS)
        self.assertEqual(len(m_smoke["tasks"]), 5)
        self.assertEqual(len(m_smoke["runs"]), 39)
        self.assertEqual(Counter(r["provider"] for r in m_smoke["runs"]), {"claude": 13, "codex": 13, "agy": 13})
        for r in m_smoke["runs"]:
            if r["pack"] not in DIAGRAM_PACKS:
                self.assertNotEqual(r["tool"], "d2")

        # stratified-10: 2/pack, all 3 themes, includes cad_03_exploded_3d_proj, 26/provider = 78 total
        m_s10 = build_panel_manifest(suite_path=DEFAULT_SUITE_25, subset="stratified-10")
        self.assertEqual([t["id"] for t in m_s10["tasks"]], STRATIFIED_10_TASK_IDS)
        self.assertEqual(len(m_s10["tasks"]), 10)
        self.assertEqual(len(m_s10["runs"]), 78)
        self.assertEqual(
            Counter(t["pack"] for t in m_s10["tasks"]),
            {"figure": 2, "arch": 2, "plan": 2, "cad2d": 2, "wire": 2},
        )
        self.assertEqual(
            {t["theme"] for t in m_s10["tasks"]},
            {"clean-light", "blueprint", "clean-dark"},
        )
        self.assertIn("cad_03_exploded_3d_proj", [t["id"] for t in m_s10["tasks"]])
        self.assertEqual(Counter(r["provider"] for r in m_s10["runs"]), {"claude": 26, "codex": 26, "agy": 26})

        # full-25: 16 diagram x 3 + 9 non-diagram x 2 = 66/provider, 198 total
        m_full = build_panel_manifest(suite_path=DEFAULT_SUITE_25, subset="full-25")
        self.assertEqual(len(m_full["tasks"]), 25)
        self.assertEqual(len(m_full["runs"]), 198)
        self.assertEqual(Counter(r["provider"] for r in m_full["runs"]), {"claude": 66, "codex": 66, "agy": 66})

        # tools_for_task contract
        self.assertEqual(tools_for_task({"pack": "figure"}), ("sculta-2d", "raw-svg", "d2"))
        self.assertEqual(tools_for_task({"pack": "arch"}), ("sculta-2d", "raw-svg", "d2"))
        self.assertEqual(tools_for_task({"pack": "wire"}), ("sculta-2d", "raw-svg", "d2"))
        self.assertEqual(tools_for_task({"pack": "plan"}), ("sculta-2d", "raw-svg"))
        self.assertEqual(tools_for_task({"pack": "cad2d"}), ("sculta-2d", "raw-svg"))

        # --tasks comma-separated filter & invalid ID exit 2
        with tempfile.TemporaryDirectory() as td:
            out_m = Path(td) / "manifest.json"
            rc_ok = gate2_main(
                [
                    "init",
                    "--subset",
                    "full-25",
                    "--tasks",
                    "fig_01_memory_hierarchy,cad_03_exploded_3d_proj",
                    "--out",
                    str(out_m),
                ]
            )
            self.assertEqual(rc_ok, 0)
            loaded = json.loads(out_m.read_text(encoding="utf-8"))
            self.assertEqual(
                [t["id"] for t in loaded["tasks"]],
                ["fig_01_memory_hierarchy", "cad_03_exploded_3d_proj"],
            )
            # 1 diagram (3) + 1 non-diagram (2) = 5 per provider * 3 = 15
            self.assertEqual(len(loaded["runs"]), 15)

            out_bad = Path(td) / "bad.json"
            rc_bad = gate2_main(
                [
                    "init",
                    "--tasks",
                    "fig_01_memory_hierarchy,does_not_exist",
                    "--out",
                    str(out_bad),
                ]
            )
            self.assertEqual(rc_bad, 2)
            self.assertFalse(out_bad.exists())

    def test_asset_staging_sandbox_security(self) -> None:
        suite = json.loads(DEFAULT_SUITE_25.read_text(encoding="utf-8"))
        tasks = {t["id"]: t for t in suite["tasks"]}

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # Valid cad_03 asset staging copies ONLY task['assets']
            sb_cad = td_p / "sb_cad"
            sb_cad.mkdir()
            staged = stage_task_assets(tasks["cad_03_exploded_3d_proj"], sb_cad, assets_root=ASSETS_ROOT)
            self.assertEqual(
                staged,
                [
                    "part_bracket_3d.sculta",
                    "part_bracket_ortho.svg",
                    "part_bracket_ortho.svg.sculta-meta.json",
                ],
            )
            for name in staged:
                self.assertTrue((sb_cad / "assets" / name).is_file())

            # Task with empty assets stages nothing
            sb_empty = td_p / "sb_empty"
            sb_empty.mkdir()
            self.assertEqual(stage_task_assets(tasks["fig_01_memory_hierarchy"], sb_empty, assets_root=ASSETS_ROOT), [])
            self.assertFalse((sb_empty / "assets").exists())

            # Synthetic root to test traversal, absolute, symlink escape, missing, and non-regular file
            fake_root = td_p / "assets_root"
            fake_root.mkdir()
            secret_file = td_p / "secret.txt"
            secret_file.write_text("top-secret", encoding="utf-8")
            (fake_root / "escape_link.svg").symlink_to(secret_file)
            (fake_root / "subdir").mkdir()

            bad_cases = [
                ("traversal", ["../secret.txt"]),
                ("nested_traversal", ["assets/../secret.txt"]),
                ("absolute", [str(secret_file)]),
                ("backslash", ["assets\\part.svg"]),
                ("symlink_escape", ["assets/escape_link.svg"]),
                ("missing", ["assets/missing_file.svg"]),
                ("directory", ["assets/subdir"]),
                ("empty_str", [""]),
            ]
            for label, asset_list in bad_cases:
                with self.subTest(case=label):
                    sb = td_p / f"sb_{label}"
                    sb.mkdir()
                    with self.assertRaises(ValueError):
                        stage_task_assets({"assets": asset_list}, sb, assets_root=fake_root)

    def test_zero_leakage_prompts_across_arms(self) -> None:
        suite = json.loads(DEFAULT_SUITE_25.read_text(encoding="utf-8"))
        fig_task = next(t for t in suite["tasks"] if t["id"] == "fig_01_memory_hierarchy")
        cad_task = next(t for t in suite["tasks"] if t["id"] == "cad_03_exploded_3d_proj")
        bins = {
            "sculta_2d_bin": "/opt/bin/sculta-2d",
            "d2_bin": "/opt/bin/d2",
            "resvg_bin": "/opt/bin/resvg",
        }
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            for tool in ("sculta-2d", "raw-svg", "d2"):
                prompt = build_gate2_task_prompt(fig_task, tool, wd, bins, asset_names=[])
                # Neutralize literal workdir and bundled fonts path (which resides inside the repo dir name).
                low = (
                    prompt.lower()
                    .replace(str(wd).lower(), "<workdir>")
                    .replace(str(DEFAULT_BUNDLED_FONTS_DIR).lower(), "<fonts_dir>")
                )
                for forbidden in (
                    "svg_oracle",
                    "dxf_oracle",
                    "pdf_oracle",
                    "pptx_oracle",
                    "fixtures/gate2",
                    "sculta_fixture",
                    "raw_svg_fixture",
                    "d2_fixture",
                    "dot_fixture",
                    "ezdxf_fixture",
                    "gate2_2d_25",
                    "gate2_2d_smoke",
                ):
                    self.assertNotIn(forbidden, low)
                if tool == "raw-svg":
                    self.assertNotIn("sculta-2d", low)
                    self.assertNotIn("sculta", low)
                    self.assertNotIn(" d2 ", low)
                    self.assertNotIn("diagram.d2", low)
                    self.assertNotIn("diagram.pipe", low)
                elif tool == "d2":
                    self.assertNotIn("sculta-2d", low)
                    self.assertNotIn("sculta", low)
                    self.assertNotIn("raw-svg", low)
                    self.assertNotIn("diagram.pipe", low)
                else:
                    self.assertNotIn("raw-svg", low)
                    self.assertNotIn("diagram.d2", low)
                    self.assertNotIn("ezdxf", low)

            cad_prompt = build_gate2_task_prompt(
                cad_task,
                "sculta-2d",
                wd,
                bins,
                asset_names=["part_bracket_ortho.svg", "part_bracket_ortho.svg.sculta-meta.json"],
            )
            self.assertIn("./output.dxf", cad_prompt)
            self.assertIn("./assets/part_bracket_ortho.svg", cad_prompt)

    def test_telemetry_and_guardrail_parsers(self) -> None:
        # Claude sculta-2d clean MCP evals
        claude_ndjson = "\n".join(
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {"type": "tool_use", "name": "mcp__sculta_2d__eval", "input": {"code": "a"}},
                                {"type": "tool_use", "name": "mcp__sculta_2d__eval", "input": {"code": "b"}},
                            ]
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "result",
                        "num_turns": 4,
                        "total_cost_usd": 0.12,
                        "is_error": False,
                        "modelUsage": {"claude-opus-5-5": {"inputTokens": 3000, "outputTokens": 800}},
                    }
                ),
            ]
        )
        c_res = parse_gate2_provider_output("claude", claude_ndjson, "sculta-2d", "claude-opus-5-5")
        self.assertEqual(c_res["completion_tokens"], 800)
        self.assertEqual(c_res["build_calls"], 2)
        self.assertEqual(c_res["repair_turns"], 1)
        self.assertEqual(c_res["guardrail_errors"], [])

        # Codex raw-svg arm invoking forbidden sculta-2d triggers guardrail error
        codex_cheat = "\n".join(
            [
                json.dumps({"type": "turn.started"}),
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {
                            "type": "command_execution",
                            "command": "/usr/local/bin/sculta-2d eval diagram.pipe --out output.svg",
                        },
                    }
                ),
                json.dumps({"type": "turn.completed", "usage": {"input_tokens": 500, "output_tokens": 200}}),
            ]
        )
        cx_res = parse_gate2_provider_output("codex", codex_cheat, "raw-svg", "gpt-6.3-astra")
        self.assertEqual(len(cx_res["guardrail_errors"]), 1)

        # raw-svg invoking forbidden d2 triggers guardrail error
        codex_d2_cheat = json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "d2 diagram.d2 output.svg"},
            }
        )
        cx_d2 = parse_gate2_provider_output("codex", codex_d2_cheat, "raw-svg", "gpt-6.3-astra")
        self.assertEqual(len(cx_d2["guardrail_errors"]), 1)

        # agy native step_update d2 build call counting
        agy_stream = "\n".join(
            [
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "step_index": 1,
                            "state": "DONE",
                            "step_type": "tool",
                            "tool_name": "run_command",
                            "tool_info": {"parameters": {"CommandLine": "d2 ./diagram.d2 ./output.svg"}},
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "step_index": 2,
                            "state": "DONE",
                            "step_type": "tool",
                            "tool_name": "run_command",
                            "tool_info": {"parameters": {"CommandLine": "d2 ./diagram.d2 ./output.svg"}},
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "status": "SUCCESS",
                            "num_turns": 3,
                            "usage": {"input_tokens": 900, "output_tokens": 350},
                        },
                    }
                ),
            ]
        )
        a_res = parse_gate2_provider_output("agy", agy_stream, "d2", "gemini-4-neon-high")
        self.assertEqual(a_res["completion_tokens"], 350)
        self.assertEqual(a_res["build_calls"], 2)
        self.assertEqual(a_res["repair_turns"], 1)
        self.assertEqual(a_res["guardrail_errors"], [])

    def test_resvg_contact_sheet_args_and_render(self) -> None:
        cmd = build_resvg_cmd(Path("/tmp/in.svg"), Path("/tmp/out.png"))
        self.assertIn("--use-fonts-dir", cmd)
        self.assertEqual(cmd[cmd.index("--use-fonts-dir") + 1], str(DEFAULT_BUNDLED_FONTS_DIR))
        self.assertIn("--width", cmd)
        self.assertEqual(cmd[cmd.index("--width") + 1], "1200")
        self.assertNotIn("--skip-system-fonts", cmd)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            svg_p = td_p / "sample.svg"
            svg_p.write_text(_valid_svg(["Registers", "DRAM"]), encoding="utf-8")
            out_png = td_p / "sheet.png"
            res = render_svg_contact_sheet(svg_p, out_png)
            self.assertTrue(res["ok"], msg=str(res))
            self.assertEqual(res["render_backend"], "resvg")
            self.assertTrue(out_png.is_file())
            self.assertGreater(out_png.stat().st_size, 500)

    def test_blind_package_scrubbing_complete(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            p1, p2, p3 = td_p / "1.png", td_p / "2.png", td_p / "3.png"
            _write_solid_png(p1, (200, 210, 220))
            _write_solid_png(p2, (220, 210, 200))
            _write_solid_png(p3, (210, 220, 200))

            fake_manifest = {
                "suite": "gate2_2d_25",
                "tasks": [
                    {
                        "id": "cad_01_mounting_bracket",
                        "pack": "cad2d",
                        "theme": "blueprint",
                        "prompt": "Draw bracket using sculta-2d or raw-svg or d2 for claude/codex/agy",
                        "required_terms": ["120.0", "6061-T6"],
                    },
                    {
                        "id": "fig_01_memory_hierarchy",
                        "pack": "figure",
                        "theme": "clean-light",
                        "prompt": "Memory hierarchy diagram",
                        "required_terms": ["Registers", "DRAM"],
                    },
                ],
                "runs": [
                    {"task_id": "cad_01_mounting_bracket", "provider": "claude", "tool": "sculta-2d", "contact_sheet_png": str(p1), "render_fonts_hash": _TEST_FONTS_HASH, "render_width": 1200},
                    {"task_id": "cad_01_mounting_bracket", "provider": "claude", "tool": "raw-svg", "contact_sheet_png": str(p2), "render_fonts_hash": _TEST_FONTS_HASH, "render_width": 1200},
                    {"task_id": "fig_01_memory_hierarchy", "provider": "codex", "tool": "sculta-2d", "contact_sheet_png": str(p1), "render_fonts_hash": _TEST_FONTS_HASH, "render_width": 1200},
                    {"task_id": "fig_01_memory_hierarchy", "provider": "codex", "tool": "raw-svg", "contact_sheet_png": str(p2), "render_fonts_hash": _TEST_FONTS_HASH, "render_width": 1200},
                    {"task_id": "fig_01_memory_hierarchy", "provider": "codex", "tool": "d2", "contact_sheet_png": str(p3), "render_fonts_hash": _TEST_FONTS_HASH, "render_width": 1200},
                ],
            }
            blind_dir = td_p / "blind"
            bm_path, key_path = build_gate2_blind_packages(fake_manifest, blind_dir)
            public_dir = blind_dir / "public"
            private_dir = blind_dir / "private"
            self.assertEqual(bm_path, public_dir / "blind_manifest.json")
            self.assertEqual(key_path, private_dir / "blind_key.json")
            self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)

            bm_text = bm_path.read_text(encoding="utf-8")
            html_text = (public_dir / "review_sheet.html").read_text(encoding="utf-8")

            _assert_no_blind_leaks(bm_text, "blind_manifest.json")
            _assert_no_blind_leaks(html_text, "review_sheet.html")

            # Check filenames inside packages/ contain zero tool or provider names
            for p in (public_dir / "packages").rglob("*"):
                rel = p.relative_to(public_dir / "packages").as_posix()
                _assert_no_blind_leaks(rel, f"filename:{rel}")

            # Check blind judge prompt is scrubbed
            bm_data = json.loads(bm_text)
            self.assertEqual(len(bm_data["packages"]), 2)
            for pkg in bm_data["packages"]:
                jp = build_gate2_blind_judge_prompt(pkg, {lbl: f"candidate_{lbl}.png" for lbl in pkg["candidates"]})
                _assert_no_blind_leaks(jp, "blind_judge_prompt")

            # Private key retains unblinding metadata for coordinator only
            key_data = json.loads(key_path.read_text(encoding="utf-8"))
            self.assertEqual(key_data["schema"], "sculta-gate2-blind-v1")
            self.assertEqual(len(key_data["packages"]), 2)

    def test_non_author_judge_guard_and_sha256_caching(self) -> None:
        schema = build_gate2_judge_schema(["A", "B", "C"])
        self.assertIs(schema["additionalProperties"], False)
        self.assertIs(schema["properties"]["candidates"]["additionalProperties"], False)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            p1, p2 = td_p / "a.png", td_p / "b.png"
            _write_solid_png(p1, (100, 120, 140))
            _write_solid_png(p2, (160, 140, 120))

            # Library API raises ValueError on self-judging
            with self.assertRaises(ValueError):
                run_gate2_blind_judge(
                    judge_provider="claude",
                    judge_model="claude-opus-5-5",
                    author_provider="claude",
                    candidate_images={"A": p1, "B": p2},
                    task={"pack": "figure", "theme": "clean-light", "prompt": "x", "required_terms": []},
                )

            # CLI rejects judge pool containing only the author provider with exit 2
            panel_dir = td_p / "panel"
            panel_dir.mkdir()
            (panel_dir / "transcripts").mkdir()
            manifest_path = panel_dir / "manifest.json"
            manifest = {
                "suite": "gate2_2d_25",
                "providers": ["claude"],
                "provider_models": {"claude": "claude-opus-5-5"},
                "tasks": [
                    {
                        "id": "fig_01_memory_hierarchy",
                        "pack": "figure",
                        "theme": "clean-light",
                        "prompt": "Memory hierarchy",
                        "required_terms": ["Registers"],
                        "min_font_px": 9.0,
                        "oracle_opts": {},
                        "dxf_checks": None,
                        "assets": [],
                    }
                ],
                "runs": [
                    {
                        "run_key": "fig_01_memory_hierarchy__claude__sculta-2d",
                        "task_id": "fig_01_memory_hierarchy",
                        "pack": "figure",
                        "provider": "claude",
                        "model": "claude-opus-5-5",
                        "tool": "sculta-2d",
                        "contact_sheet_png": str(p1),
                        "render_fonts_hash": _TEST_FONTS_HASH,
                        "render_width": 1200,
                        "blind_scores": [],
                        "blind_details": [],
                    },
                    {
                        "run_key": "fig_01_memory_hierarchy__claude__raw-svg",
                        "task_id": "fig_01_memory_hierarchy",
                        "pack": "figure",
                        "provider": "claude",
                        "model": "claude-opus-5-5",
                        "tool": "raw-svg",
                        "contact_sheet_png": str(p2),
                        "render_fonts_hash": _TEST_FONTS_HASH,
                        "render_width": 1200,
                        "blind_scores": [],
                        "blind_details": [],
                    },
                ],
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            rc_self = gate2_main(["judge", "--manifest", str(manifest_path), "--judges", "claude"])
            self.assertEqual(rc_self, 2)

            # SHA-256 caching skips second identical call and invalidates on image change
            fake_verdict = {
                "dry_run": False,
                "judge_provider": "codex",
                "judge_model": "gpt-6.3-astra",
                "verdict": {
                    "candidates": {
                        "A": {"legibility_and_contrast": 4.5, "routing_and_spacing": 4.5, "hierarchy_and_labels": 4.5, "defect_free_polish": 4.5, "overall": 4.5, "notes": "Clean"},
                        "B": {"legibility_and_contrast": 3.5, "routing_and_spacing": 3.5, "hierarchy_and_labels": 3.5, "defect_free_polish": 3.5, "overall": 3.5, "notes": "Fair"},
                    },
                    "ranking": ["A", "B"],
                },
            }
            with mock.patch("runners.gate2_agent_panel.run_gate2_blind_judge", return_value=fake_verdict) as m_judge:
                r1 = run_judge_phase(manifest_path=manifest_path, judges=["codex"], judges_per_package=1)
                self.assertEqual(r1["judgements_recorded"], 1)
                self.assertEqual(r1["cache_hits"], 0)
                self.assertEqual(m_judge.call_count, 1)

                r2 = run_judge_phase(manifest_path=manifest_path, judges=["codex"], judges_per_package=1)
                self.assertEqual(r2["judgements_recorded"], 0)
                self.assertEqual(r2["cache_hits"], 1)
                self.assertEqual(m_judge.call_count, 1)

                # Mutating candidate image invalidates SHA-256 cache
                _write_solid_png(p1, (10, 20, 30))
                r3 = run_judge_phase(manifest_path=manifest_path, judges=["codex"], judges_per_package=1)
                self.assertEqual(r3["judgements_recorded"], 1)
                self.assertEqual(r3["cache_hits"], 0)
                self.assertEqual(m_judge.call_count, 2)

    def test_scorer_thresholds_zero_safe_ratio_and_strict_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)

            def _run_score_case(
                name: str,
                records: list[dict],
                *,
                warm_p50_ms: float | None = 12.0,
            ) -> tuple[dict, int]:
                tr_dir = td_p / name / "transcripts"
                tr_dir.mkdir(parents=True)
                for idx, rec in enumerate(records):
                    (tr_dir / f"r{idx}.json").write_text(json.dumps(rec), encoding="utf-8")
                sys_rep = None
                if warm_p50_ms is not None:
                    sys_rep = td_p / name / "sys.json"
                    sys_rep.write_text(
                        json.dumps(_full_systems_report_dict(warm_p50_ms=warm_p50_ms)),
                        encoding="utf-8",
                    )
                out_json = td_p / name / "score.json"
                args = [
                    "score",
                    "--suite",
                    str(DEFAULT_SUITE_25),
                    "--transcripts",
                    str(tr_dir),
                    "--no-verify",
                    "--out",
                    str(out_json),
                ]
                if sys_rep is not None:
                    args.extend(["--systems-report", str(sys_rep)])
                rc = gate2_main(args)
                raw = out_json.read_text(encoding="utf-8")
                # Strict JSON check (reject NaN / Infinity)
                parsed = json.loads(raw, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
                return parsed, rc

            def _rec(tool: str, passed: bool, repairs: float, tokens: int, blind: list[float]) -> dict:
                return {
                    "task_id": "fig_01_memory_hierarchy",
                    "pack": "figure",
                    "provider": "claude",
                    "model": "claude-opus-5-5",
                    "tool": tool,
                    "status": "completed",
                    "oracle_passed": passed,
                    "degenerate": False,
                    "repair_turns": repairs,
                    "completion_tokens": tokens,
                    "turns": repairs + 1,
                    "cost_usd": 0.05,
                    "blind_scores": blind,
                }

            # GO informational case (--no-verify is NEVER certification-eligible and exits 3)
            go_rep, go_rc = _run_score_case(
                "case_go",
                [
                    _rec("sculta-2d", True, 1, 600, [4.6]),
                    _rec("raw-svg", True, 3, 2400, [3.8]),
                    _rec("d2", True, 2, 1100, [4.1]),
                ],
                warm_p50_ms=6.1,
            )
            self.assertEqual(go_rc, 3)
            self.assertEqual(go_rep["gate_status"], "UNVERIFIED_INFORMATIONAL")
            self.assertEqual(go_rep["verification_mode"], "unverified_informational")
            self.assertIs(go_rep["certification_eligible"], False)
            self.assertEqual(go_rep["informational_gate_status"], "GO")
            self.assertIsNone(go_rep["structural_defect_rate_pct"])
            self.assertEqual(go_rep["cached_structural_defect_rate_pct"], 0.0)
            self.assertIsNone(go_rep["tools"]["sculta-2d"]["verified_passes"])
            self.assertIsNone(go_rep["tools"]["sculta-2d"]["pass_rate_pct"])
            self.assertIsNone(go_rep["tools"]["sculta-2d"]["structural_defect_rate_pct"])
            self.assertEqual(go_rep["tools"]["sculta-2d"]["cached_passes"], 1)
            self.assertEqual(go_rep["tools"]["sculta-2d"]["cached_pass_rate_pct"], 100.0)
            self.assertEqual(go_rep["tools"]["sculta-2d"]["cached_defect_rate_pct"], 0.0)
            self.assertEqual(go_rep["repair_turns_ratio_vs_raw_svg"], 3.0)
            self.assertTrue(go_rep["blind_vs_d2_figures"]["beats_d2"])
            self.assertEqual(go_rep["systems_benchmark"]["warm_p50_ms"], 6.1)

            # sculta zero repairs, raw-svg > 0 -> null ratio with status=sculta_zero_repairs -> informational GO
            z_rep, z_rc = _run_score_case(
                "case_zero_sculta",
                [
                    _rec("sculta-2d", True, 0, 500, [4.5]),
                    _rec("raw-svg", True, 2, 2000, [3.9]),
                    _rec("d2", True, 1, 900, [4.0]),
                ],
                warm_p50_ms=10.0,
            )
            self.assertEqual(z_rc, 3)
            self.assertEqual(z_rep["informational_gate_status"], "GO")
            self.assertIsNone(z_rep["repair_turns_ratio_vs_raw_svg"])
            self.assertEqual(z_rep["repair_turns_ratio_status"], "sculta_zero_repairs")

            # both zero repairs -> 1.0 ratio, informational ITERATE
            bz_rep, bz_rc = _run_score_case(
                "case_both_zero",
                [
                    _rec("sculta-2d", True, 0, 500, [4.5]),
                    _rec("raw-svg", True, 0, 2000, [3.9]),
                    _rec("d2", True, 1, 900, [4.0]),
                ],
                warm_p50_ms=10.0,
            )
            self.assertEqual(bz_rc, 3)
            self.assertEqual(bz_rep["informational_gate_status"], "ITERATE")
            self.assertEqual(bz_rep["repair_turns_ratio_vs_raw_svg"], 1.0)
            self.assertEqual(bz_rep["repair_turns_ratio_status"], "both_zero_repairs")

            # raw-svg zero repairs, sculta > 0 -> 0.0 ratio, informational KILL_OR_PIVOT
            rz_rep, rz_rc = _run_score_case(
                "case_raw_zero",
                [
                    _rec("sculta-2d", True, 2, 800, [4.5]),
                    _rec("raw-svg", True, 0, 1800, [3.9]),
                    _rec("d2", True, 1, 900, [4.0]),
                ],
                warm_p50_ms=10.0,
            )
            self.assertEqual(rz_rc, 3)
            self.assertEqual(rz_rep["informational_gate_status"], "KILL_OR_PIVOT")
            self.assertEqual(rz_rep["repair_turns_ratio_vs_raw_svg"], 0.0)
            self.assertEqual(rz_rep["repair_turns_ratio_status"], "raw_svg_zero_repairs")

            # ITERATE case (repair ratio 2.0x, warm p50 75ms, blind trails d2 slightly)
            it_rep, it_rc = _run_score_case(
                "case_iterate",
                [
                    _rec("sculta-2d", True, 1, 700, [3.9]),
                    _rec("raw-svg", True, 2, 2000, [3.8]),
                    _rec("d2", True, 1, 900, [4.2]),
                ],
                warm_p50_ms=75.0,
            )
            self.assertEqual(it_rc, 3)
            self.assertEqual(it_rep["informational_gate_status"], "ITERATE")

            # KILL_OR_PIVOT via warm latency > 150 ms
            kp_rep, kp_rc = _run_score_case(
                "case_kill_lat",
                [
                    _rec("sculta-2d", True, 1, 600, [4.6]),
                    _rec("raw-svg", True, 3, 2400, [3.8]),
                    _rec("d2", True, 2, 1100, [4.1]),
                ],
                warm_p50_ms=220.0,
            )
            self.assertEqual(kp_rc, 3)
            self.assertEqual(kp_rep["informational_gate_status"], "KILL_OR_PIVOT")

            # INSUFFICIENT_DATA when no baselines/blind exist
            ins_rep, ins_rc = _run_score_case(
                "case_insufficient",
                [_rec("sculta-2d", True, 0, 600, [])],
                warm_p50_ms=None,
            )
            self.assertEqual(ins_rc, 3)
            self.assertEqual(ins_rep["informational_gate_status"], "INSUFFICIENT_DATA")
            self.assertEqual(ins_rep["repair_turns_ratio_status"], "missing_arm")

    def test_end_to_end_stubbed_cad2d_svg_dxf_reparse_and_reuse(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            stub_bin = td_p / "bin"
            stub_bin.mkdir()
            panel_dir = td_p / "panel"
            work_root = td_p / "work"

            cad_svg = _valid_svg(["120.0", "80.0", "R6.0", "6061-T6"])
            fig_svg = _valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"])
            dxf_template = td_p / "tpl.dxf"
            _valid_dxf_bytes(dxf_template, ["120.0", "80.0", "R6.0", "6061-T6"])

            driver_py = stub_bin / "stub_agent.py"
            driver_py.write_text(
                f"""#!/usr/bin/env python3
import json, shutil, sys
from pathlib import Path

args = sys.argv[1:]
joined = " ".join(args)
wd = Path.cwd()

if "cad_01" in joined or "mounting bracket" in joined:
    (wd / "output.svg").write_text({cad_svg!r}, encoding="utf-8")
    if "Additional CAD deliverable" in joined:
        shutil.copy2({str(dxf_template)!r}, wd / "output.dxf")
    build_cmd = "sculta-2d eval ./diagram.pipe --out ./output.svg --out ./output.dxf"
    tool_name = "mcp__sculta_2d__eval"
    out_tok = 650
else:
    (wd / "output.svg").write_text({fig_svg!r}, encoding="utf-8")
    build_cmd = "d2 ./diagram.d2 ./output.svg" if "diagram.d2" in joined else "resvg output.svg preview.png"
    tool_name = "Bash"
    out_tok = 1500

print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": tool_name, "input": {{"command": build_cmd}}}}]}}}}))
print(json.dumps({{"type": "result", "num_turns": 2, "total_cost_usd": 0.03, "is_error": False, "modelUsage": {{"claude-sonnet-5-5": {{"inputTokens": 900, "outputTokens": out_tok}}}}}}))
""",
                encoding="utf-8",
            )
            driver_py.chmod(driver_py.stat().st_mode | stat.S_IEXEC)
            for name in ("claude", "codex", "agy"):
                (stub_bin / name).symlink_to(driver_py)

            fake_tool = stub_bin / "fake-tool"
            fake_tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_tool.chmod(fake_tool.stat().st_mode | stat.S_IEXEC)

            manifest_path = panel_dir / "manifest.json"
            rc_init = gate2_main(
                [
                    "init",
                    "--subset",
                    "full-25",
                    "--tier",
                    "fast",
                    "--providers",
                    "claude",
                    "--tasks",
                    "fig_01_memory_hierarchy,cad_01_mounting_bracket",
                    "--out",
                    str(manifest_path),
                ]
            )
            self.assertEqual(rc_init, 0)

            orig_path = os.environ.get("PATH", "")
            with (
                mock.patch.dict(os.environ, {"PATH": f"{stub_bin}{os.pathsep}{orig_path}"}),
                mock.patch(
                    "runners.gate2_agent_panel.ensure_path_env",
                    return_value={**os.environ, "PATH": f"{stub_bin}{os.pathsep}{orig_path}"},
                ),
                mock.patch(
                    "runners.gate2_agent_panel.render_svg_contact_sheet",
                    side_effect=lambda svg, out, **kw: (
                        _write_solid_png(out),
                        {
                            "ok": True,
                            "png_path": str(out),
                            "render_backend": "resvg",
                            "render_fonts_hash": _compute_fonts_dir_hash(DEFAULT_BUNDLED_FONTS_DIR),
                            "render_width": 1200,
                        },
                    )[1],
                ),
            ):
                run_res = run_panel_entries(
                    manifest_path=manifest_path,
                    work_root=work_root,
                    sculta_bin=fake_tool,
                    d2_bin=fake_tool,
                    resvg_bin=fake_tool,
                )
                # fig_01 (3 tools) + cad_01 (2 tools) = 5
                self.assertEqual(run_res["executed"], 5)
                self.assertEqual(run_res["skipped"], 0)

                m_after = json.loads(manifest_path.read_text(encoding="utf-8"))
                cad_s2d = next(r for r in m_after["runs"] if r["task_id"] == "cad_01_mounting_bracket" and r["tool"] == "sculta-2d")
                self.assertTrue(cad_s2d["svg_oracle_passed"])
                self.assertTrue(cad_s2d["dxf_oracle_passed"])
                self.assertTrue(cad_s2d["oracle_passed"])
                self.assertTrue(Path(cad_s2d["dxf_path"]).is_file())

                # Resume skips all 5
                resume_res = run_panel_entries(
                    manifest_path=manifest_path,
                    work_root=work_root,
                    sculta_bin=fake_tool,
                    d2_bin=fake_tool,
                    resvg_bin=fake_tool,
                )
                self.assertEqual(resume_res["executed"], 0)
                self.assertEqual(resume_res["skipped"], 5)

                # Reparse offline succeeds cleanly
                rep_res = reparse_panel_entries(manifest_path)
                self.assertEqual(rep_res["reparsed_logs"], 5)
                self.assertEqual(rep_res["by_tool"]["sculta-2d"]["oracle_passed"], 2)

                # CLI export-only dry-run judge
                rc_j = gate2_main(
                    ["judge", "--manifest", str(manifest_path), "--judge-mode", "export-only", "--dry-run"]
                )
                self.assertEqual(rc_j, 0)
                _assert_no_blind_leaks((panel_dir / "blind" / "public" / "review_sheet.html").read_text(encoding="utf-8"), "e2e_review_sheet")

                # Reuse baselines into a new panel directory
                target_dir = td_p / "panel_rev2"
                target_m = target_dir / "manifest.json"
                rc_r = gate2_main(
                    [
                        "init",
                        "--subset",
                        "full-25",
                        "--tier",
                        "fast",
                        "--providers",
                        "claude",
                        "--tasks",
                        "fig_01_memory_hierarchy,cad_01_mounting_bracket",
                        "--reuse-baselines",
                        str(manifest_path),
                        "--out-dir",
                        str(target_dir),
                    ]
                )
                self.assertEqual(rc_r, 0)
                tm = json.loads(target_m.read_text(encoding="utf-8"))
                self.assertEqual(tm["reused_baselines"]["reused_count"], 3)

                # Same-dir reuse rejected exit 2
                rc_same = gate2_main(
                    [
                        "init",
                        "--tasks",
                        "fig_01_memory_hierarchy",
                        "--reuse-baselines",
                        str(manifest_path),
                        "--out",
                        str(manifest_path),
                    ]
                )
                self.assertEqual(rc_same, 2)

    def test_cli_dry_run_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            p_dir = td_p / "smoke"
            rc_init = gate2_main(
                ["init", "--subset", "smoke-5", "--tier", "fast", "--out-dir", str(p_dir)]
            )
            self.assertEqual(rc_init, 0)
            manifest_p = p_dir / "manifest.json"
            rc_run = gate2_main(["run", "--manifest", str(manifest_p), "--dry-run"])
            self.assertEqual(rc_run, 0)
            rc_judge = gate2_main(
                ["judge", "--manifest", str(manifest_p), "--judge-mode", "export-only", "--dry-run"]
            )
            self.assertEqual(rc_judge, 0)
            self.assertTrue((p_dir / "blind" / "public" / "review_sheet.html").is_file())
            self.assertTrue((p_dir / "blind" / "public" / "blind_manifest.json").is_file())
            self.assertTrue((p_dir / "blind" / "private" / "blind_key.json").is_file())

    def test_digit_only_blind_ids_and_strengthened_scrubbing_matrix(self) -> None:
        import random
        import re

        suite = json.loads(DEFAULT_SUITE_25.read_text(encoding="utf-8"))
        tasks_by_id = {t["id"]: t for t in suite["tasks"]}
        seeds = ["sculta-gate2-blind-v1"] + [f"rand-seed-{i:03d}" for i in range(50)]
        rng = random.Random(20261222)
        seeds.extend(f"s-{rng.getrandbits(48):012x}" for _ in range(10))

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            png_a, png_b, png_c = td_p / "a.png", td_p / "b.png", td_p / "c.png"
            _write_solid_png(png_a, (10, 20, 30))
            _write_solid_png(png_b, (40, 50, 60))
            _write_solid_png(png_c, (70, 80, 90))
            png_map = {"sculta-2d": str(png_a), "raw-svg": str(png_b), "d2": str(png_c)}

            for subset_name, task_ids in (
                ("smoke-5", SMOKE_5_TASK_IDS),
                ("stratified-10", STRATIFIED_10_TASK_IDS),
                ("full-25", [t["id"] for t in suite["tasks"]]),
            ):
                tasks = [tasks_by_id[tid] for tid in task_ids]
                runs = [
                    {
                        "task_id": t["id"],
                        "provider": prov,
                        "tool": tool,
                        "contact_sheet_png": png_map[tool],
                        "render_fonts_hash": _TEST_FONTS_HASH,
                        "render_width": 1200,
                    }
                    for t in tasks
                    for prov in ("claude", "codex", "agy")
                    for tool in tools_for_task(t)
                ]
                manifest = {"suite": "gate2_2d_25", "tasks": tasks, "runs": runs}
                subset_seeds = seeds if subset_name == "smoke-5" else seeds[:5]
                for seed in subset_seeds:
                    bdir = td_p / f"b_{subset_name}_{hashlib.sha256(seed.encode()).hexdigest()[:6]}"
                    bm_path, key_path = build_gate2_blind_packages(manifest, bdir, seed=seed)
                    bm_text = bm_path.read_text(encoding="utf-8")
                    html_text = (bdir / "public" / "review_sheet.html").read_text(encoding="utf-8")
                    _assert_no_blind_leaks(bm_text, f"{subset_name}:{seed}:manifest")
                    _assert_no_blind_leaks(html_text, f"{subset_name}:{seed}:html")
                    bm_json = json.loads(bm_text)
                    for pkg in bm_json["packages"]:
                        self.assertRegex(pkg["package_id"], r"^pkg_\d{12}$")
                        for lbl, cid in pkg["candidate_ids"].items():
                            self.assertRegex(cid, rf"^C-{lbl}-\d{{8}}$")
                    self.assertEqual(stat.S_IMODE(key_path.stat().st_mode), 0o600)

        # Injected forbidden prose tokens MUST fail closed.
        for bad_text in (
            "rendered with d2 today",
            "exported from raw svg file",
            "compare against raw.svg",
            "model [redacted]-opus output",
            "sonnet draft",
            "haiku note",
            "fable tier",
            "gpt-6 summary",
            "pkg_d2adbeefcafe",  # no pkg_ hex allow-list anymore!
        ):
            with self.subTest(bad_text=bad_text):
                with self.assertRaises(ValueError):
                    _assert_blind_clean(bad_text, "probe")

        # Benign prose words MUST NOT false-flag.
        _assert_blind_clean('{"description":"octopus illustration","seed_hash":"0123456789abcdef"}', "benign")

    def test_blind_public_private_separation_copy_self_contained(self) -> None:
        import shutil

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            p1, p2 = td_p / "1.png", td_p / "2.png"
            _write_solid_png(p1, (100, 110, 120))
            _write_solid_png(p2, (130, 140, 150))
            panel_dir = td_p / "panel"
            panel_dir.mkdir()
            (panel_dir / "transcripts").mkdir()
            manifest_path = panel_dir / "manifest.json"
            manifest = {
                "suite": "gate2_2d_25",
                "providers": ["claude"],
                "provider_models": {"claude": "claude-opus-5-5"},
                "tasks": [
                    {
                        "id": "fig_01_memory_hierarchy",
                        "pack": "figure",
                        "theme": "clean-light",
                        "prompt": "Memory hierarchy",
                        "required_terms": ["Registers"],
                        "min_font_px": 9.0,
                        "oracle_opts": {},
                        "dxf_checks": None,
                        "assets": [],
                    }
                ],
                "runs": [
                    {"run_key": "fig_01_memory_hierarchy__claude__sculta-2d", "task_id": "fig_01_memory_hierarchy", "pack": "figure", "provider": "claude", "model": "claude-opus-5-5", "tool": "sculta-2d", "contact_sheet_png": str(p1), "render_fonts_hash": _TEST_FONTS_HASH, "render_width": 1200, "blind_scores": [], "blind_details": []},
                    {"run_key": "fig_01_memory_hierarchy__claude__d2", "task_id": "fig_01_memory_hierarchy", "pack": "figure", "provider": "claude", "model": "claude-opus-5-5", "tool": "d2", "contact_sheet_png": str(p2), "render_fonts_hash": _TEST_FONTS_HASH, "render_width": 1200, "blind_scores": [], "blind_details": []},
                ],
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            export_res = run_judge_phase(manifest_path=manifest_path, judge_mode="export-only", dry_run=True)
            pub_dir = Path(export_res["public_bundle_dir"])
            priv_key = Path(export_res["private_key"])
            self.assertTrue(pub_dir.is_dir())
            self.assertEqual(pub_dir.name, "public")
            self.assertEqual(priv_key.parent.name, "private")
            self.assertEqual(stat.S_IMODE(priv_key.stat().st_mode), 0o600)

            copied_pub = td_p / "shared_copy"
            shutil.copytree(pub_dir, copied_pub)
            rel_names = [p.name for p in copied_pub.rglob("*")]
            self.assertNotIn("blind_key.json", rel_names)
            self.assertNotIn("blind_results.json", rel_names)
            bm_copy = json.loads((copied_pub / "blind_manifest.json").read_text(encoding="utf-8"))
            self.assertNotIn("author_provider", json.dumps(bm_copy))
            for pkg in bm_copy["packages"]:
                for rel_png in pkg["candidates"].values():
                    self.assertTrue((copied_pub / rel_png).is_file())

    def test_manifest_reconciled_scoring_systems_status_and_strict_typing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            panel_dir = td_p / "panel"
            tr_dir = panel_dir / "transcripts"
            art_dir = panel_dir / "artifacts"
            tr_dir.mkdir(parents=True)
            art_dir.mkdir(parents=True)

            fig_svg = _valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"])
            svg_paths = {}
            svg_shas = {}
            png_paths = {}
            png_shas = {}
            renders_dir = panel_dir / "renders"
            renders_dir.mkdir(parents=True)
            for idx, tool in enumerate(("sculta-2d", "raw-svg", "d2")):
                p = art_dir / f"fig_{tool}.svg"
                p.write_text(fig_svg, encoding="utf-8")
                svg_paths[tool] = str(p)
                svg_shas[tool] = hashlib.sha256(p.read_bytes()).hexdigest()
                pp = renders_dir / f"fig_{tool}.png"
                _write_solid_png(pp, (200 + idx * 10, 210, 220))
                png_paths[tool] = str(pp)
                png_shas[tool] = hashlib.sha256(pp.read_bytes()).hexdigest()

            pkg_ev_sha = _compute_package_evidence_sha256(png_shas)

            def _sys_file(name: str, overrides: dict) -> Path:
                d = _full_systems_report_dict(**overrides)
                p = td_p / f"sys_{name}.json"
                p.write_text(json.dumps(d), encoding="utf-8")
                return p

            good_sys = _sys_file("good", {})
            manifest_path = panel_dir / "manifest.json"
            runs = []
            for tool, rep, score in (("sculta-2d", 1, 4.6), ("raw-svg", 3, 3.8), ("d2", 2, 4.1)):
                rk = f"fig_01_memory_hierarchy__claude__{tool}"
                rec = {
                    "run_key": rk,
                    "task_id": "fig_01_memory_hierarchy",
                    "pack": "figure",
                    "provider": "claude",
                    "model": "claude-opus-5-5",
                    "tool": tool,
                    "status": "completed",
                    "completion_tokens": 500,
                    "turns": rep + 1,
                    "repair_turns": rep,
                    "cost_usd": 0.02,
                    "artifact_path": svg_paths[tool],
                    "artifact_sha256": svg_shas[tool],
                    "contact_sheet_png": png_paths[tool],
                    "contact_sheet_sha256": png_shas[tool],
                    "render_fonts_hash": _TEST_FONTS_HASH,
                    "render_width": 1200,
                    "oracle_passed": True,
                    "degenerate": False,
                    "blind_scores": [score],
                    "blind_details": [
                        {
                            "judge_provider": "codex",
                            "overall": score,
                            "package_evidence_sha256": pkg_ev_sha,
                        }
                    ],
                }
                runs.append(rec)
                (tr_dir / f"{rk}.json").write_text(json.dumps(rec), encoding="utf-8")

            manifest = {
                "suite": "gate2_2d_25",
                "suite_path": str(DEFAULT_SUITE_25),
                "providers": ["claude"],
                "tasks": [{"id": "fig_01_memory_hierarchy", "pack": "figure"}],
                "runs": runs,
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            # Complete verified manifest-certified panel -> GO, eligible=True, rc=0
            ok_rep = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=good_sys
            )
            self.assertEqual(ok_rep["gate_status"], "GO")
            self.assertEqual(ok_rep["verification_mode"], "verified")
            self.assertEqual(ok_rep["population_mode"], "manifest_certified")
            self.assertIs(ok_rep["certification_eligible"], True)

            # Ad-hoc --transcripts mode never returns GO
            adhoc_rep = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=None, systems_report_path=good_sys
            )
            self.assertEqual(adhoc_rep["population_mode"], "ad_hoc_uncertified")
            self.assertIs(adhoc_rep["certification_eligible"], False)
            self.assertEqual(adhoc_rep["gate_status"], "INSUFFICIENT_DATA")
            self.assertEqual(adhoc_rep["diagnostic_gate_status"], "GO")

            # Missing --transcripts dir -> exit 2
            self.assertEqual(
                gate2_main(["score", "--suite", str(DEFAULT_SUITE_25), "--transcripts", str(td_p / "nope")]),
                2,
            )

            # Missing systems report -> INSUFFICIENT_DATA
            nosys_rep = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=None
            )
            self.assertEqual(nosys_rep["gate_status"], "INSUFFICIENT_DATA")
            self.assertEqual(nosys_rep["criteria_status"]["warm_latency"], "insufficient_data")
            self.assertEqual(nosys_rep["criteria_status"]["systems_structural"], "insufficient_data")

            # Invalid warm_p50_ms (bool, 0, -1) -> insufficient_data
            for bad_lat in (True, 0, -1.0):
                r_bad_lat = aggregate_agent_panel(
                    DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=_sys_file(f"lat_{bad_lat}", {"warm_p50_ms": bad_lat})
                )
                self.assertEqual(r_bad_lat["criteria_status"]["warm_latency"], "insufficient_data")

            # Partial / failing systems reports
            r_partial_sys = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=_sys_file("p24", {"tasks_applicable": 24})
            )
            self.assertEqual(r_partial_sys["criteria_status"]["systems_structural"], "insufficient_data")
            r_dxf_fail = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=_sys_file("dxf3", {"dxf_passed": 3})
            )
            self.assertEqual(r_dxf_fail["criteria_status"]["systems_structural"], "KILL_OR_PIVOT")
            r_run_fail = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=_sys_file("wf1", {"warm_failed_runs": 1})
            )
            self.assertEqual(r_run_fail["criteria_status"]["systems_structural"], "KILL_OR_PIVOT")

            # Timed-out sculta-2d run with leftover valid SVG is NOT a verified pass
            to_rec = dict(runs[0], status="error")
            (tr_dir / f"{to_rec['run_key']}.json").write_text(json.dumps(to_rec), encoding="utf-8")
            to_rep = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=good_sys
            )
            self.assertEqual(to_rep["tools"]["sculta-2d"]["verified_passes"], 0)
            self.assertEqual(to_rep["repair_turns_ratio_status"], "no_passing_runs")
            self.assertIsNone(to_rep["repair_turns_ratio_vs_raw_svg"])
            self.assertEqual(to_rep["criteria_status"]["repair_turns_vs_raw_svg"], "insufficient_data")
            # restore
            (tr_dir / f"{runs[0]['run_key']}.json").write_text(json.dumps(runs[0]), encoding="utf-8")

            # Missing blind score on d2 pair -> blind_vs_d2_figures insufficient_data
            nob_d2 = dict(runs[2], blind_scores=[], blind_details=[])
            (tr_dir / f"{nob_d2['run_key']}.json").write_text(json.dumps(nob_d2), encoding="utf-8")
            nb_rep = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=good_sys
            )
            self.assertEqual(nb_rep["criteria_status"]["blind_vs_d2_figures"], "insufficient_data")
            self.assertEqual(nb_rep["blind_vs_d2_figures"]["missing_pairs"], ["fig_01_memory_hierarchy__claude"])
            (tr_dir / f"{runs[2]['run_key']}.json").write_text(json.dumps(runs[2]), encoding="utf-8")

            # Stale extra transcript -> INSUFFICIENT_DATA, rc=3
            stale_p = tr_dir / "stale__claude__sculta-2d.json"
            stale_p.write_text(json.dumps(dict(runs[0], run_key="stale__claude__sculta-2d")), encoding="utf-8")
            st_rep = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=good_sys
            )
            self.assertEqual(st_rep["gate_status"], "INSUFFICIENT_DATA")
            self.assertEqual(st_rep["stale_transcripts"], [stale_p.name])
            stale_p.unlink()

            # Incomplete manifest (pending run) -> INSUFFICIENT_DATA, rc=3
            manifest["tasks"].append({"id": "arch_01_multiregion_vpc", "pack": "arch"})
            manifest["runs"].append(
                {
                    "run_key": "arch_01_multiregion_vpc__claude__sculta-2d",
                    "task_id": "arch_01_multiregion_vpc",
                    "provider": "claude",
                    "tool": "sculta-2d",
                    "status": "pending",
                }
            )
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            inc_rep = aggregate_agent_panel(
                DEFAULT_SUITE_25, tr_dir, manifest_path=manifest_path, systems_report_path=good_sys
            )
            self.assertEqual(inc_rep["gate_status"], "INSUFFICIENT_DATA")
            self.assertIn("arch_01_multiregion_vpc__claude__sculta-2d", inc_rep["incomplete_runs"])

            # Malformed transcript types -> exit 2
            for label, payload in (
                ("root_list", []),
                ("root_str", "hello"),
                ("null_blind", dict(runs[0], blind_scores=None)),
                ("null_tok", dict(runs[0], completion_tokens=None)),
                ("null_rep", dict(runs[0], repair_turns=None)),
                ("null_tool", dict(runs[0], tool=None)),
                ("bad_tool", dict(runs[0], tool="bogus")),
                ("oob_blind", dict(runs[0], blind_scores=[9.9])),
            ):
                bad_dir = td_p / f"bad_{label}"
                bad_dir.mkdir()
                (bad_dir / "t.json").write_text(json.dumps(payload), encoding="utf-8")
                self.assertEqual(
                    gate2_main(["score", "--suite", str(DEFAULT_SUITE_25), "--transcripts", str(bad_dir), "--no-verify"]),
                    2,
                    msg=f"expected exit 2 for {label}",
                )

            # reparse skips pending runs with no saved log or artifact dir
            unrun_dir = td_p / "unrun"
            self.assertEqual(gate2_main(["init", "--subset", "smoke-5", "--tier", "fast", "--out-dir", str(unrun_dir)]), 0)
            rep = reparse_panel_entries(unrun_dir / "manifest.json")
            self.assertEqual(rep["skipped_pending"], 39)
            self.assertFalse((unrun_dir / "transcripts").exists())
            unrun_score = aggregate_agent_panel(
                DEFAULT_SUITE_SMOKE, unrun_dir / "transcripts", manifest_path=unrun_dir / "manifest.json", systems_report_path=good_sys
            )
            self.assertEqual(unrun_score["gate_status"], "INSUFFICIENT_DATA")
            self.assertEqual(len(unrun_score["incomplete_runs"]), 39)

            # init refuses overwrite without --force, allows with --force
            self.assertEqual(gate2_main(["init", "--subset", "smoke-5", "--tier", "fast", "--out-dir", str(unrun_dir)]), 2)
            self.assertEqual(gate2_main(["init", "--subset", "smoke-5", "--tier", "fast", "--out-dir", str(unrun_dir), "--force"]), 0)

    def test_unrounded_threshold_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            sys_p = td_p / "sys.json"
            sys_p.write_text(json.dumps(_full_systems_report_dict(warm_p50_ms=10.0)), encoding="utf-8")

            def _eval(name: str, recs: list[dict]) -> dict:
                d = td_p / name
                d.mkdir()
                for i, r in enumerate(recs):
                    (d / f"r{i}.json").write_text(json.dumps(r), encoding="utf-8")
                return aggregate_agent_panel(DEFAULT_SUITE_25, d, verify_artifacts=False, systems_report_path=sys_p)

            def _mk(tool: str, ok: bool, rep: float, blind: list[float]) -> dict:
                return {
                    "task_id": "fig_01_memory_hierarchy",
                    "pack": "figure",
                    "provider": "claude",
                    "tool": tool,
                    "status": "completed",
                    "oracle_passed": ok,
                    "degenerate": False,
                    "repair_turns": rep,
                    "blind_scores": blind,
                }

            # 599/200 = 2.995 (< 3.0 -> ITERATE, NOT GO)
            r_2995 = _eval("r2995", [_mk("sculta-2d", True, 200, [4.5]), _mk("raw-svg", True, 599, [3.8]), _mk("d2", True, 1, [4.0])])
            self.assertEqual(r_2995["criteria_status"]["repair_turns_vs_raw_svg"], "ITERATE")

            # 1499/1000 = 1.499 (< 1.5 -> KILL_OR_PIVOT, NOT ITERATE)
            r_1499 = _eval("r1499", [_mk("sculta-2d", True, 1000, [4.5]), _mk("raw-svg", True, 1499, [3.8]), _mk("d2", True, 1, [4.0])])
            self.assertEqual(r_1499["criteria_status"]["repair_turns_vs_raw_svg"], "KILL_OR_PIVOT")

            # Exact 3.0 with repeating means (15 runs: 1 total sculta repair, 3 total raw repairs)
            rep_exact = [_mk("sculta-2d", True, 1 if i == 0 else 0, [4.5]) for i in range(15)]
            rep_exact += [_mk("raw-svg", True, 1 if i < 3 else 0, [3.8]) for i in range(15)]
            rep_exact += [_mk("d2", True, 1, [4.0])]
            r_exact3 = _eval("exact3", rep_exact)
            self.assertEqual(r_exact3["criteria_status"]["repair_turns_vs_raw_svg"], "GO")

            # Defect rate 300/2499 = 12.0048% (> 12.0 -> KILL_OR_PIVOT)
            d_recs = [_mk("sculta-2d", i >= 300, 1, [4.5]) for i in range(2499)]
            d_recs += [_mk("raw-svg", True, 3, [3.8]), _mk("d2", True, 1, [4.0])]
            r_def = _eval("def12004", d_recs)
            self.assertEqual(r_def["criteria_status"]["structural_defect_rate"], "KILL_OR_PIVOT")

            # Blind mean 2.4951 (< 2.5 -> KILL_OR_PIVOT) and narrow win 4.004 > 4.001 -> GO
            r_bkill = _eval("bkill", [_mk("sculta-2d", True, 1, [2.4951]), _mk("raw-svg", True, 3, [3.0]), _mk("d2", True, 1, [2.0])])
            self.assertEqual(r_bkill["criteria_status"]["blind_vs_d2_figures"], "KILL_OR_PIVOT")
            r_bwin = _eval("bwin", [_mk("sculta-2d", True, 1, [4.004]), _mk("raw-svg", True, 3, [3.0]), _mk("d2", True, 1, [4.001])])
            self.assertEqual(r_bwin["criteria_status"]["blind_vs_d2_figures"], "GO")
            r_btie = _eval("btie", [_mk("sculta-2d", True, 1, [4.0]), _mk("raw-svg", True, 3, [3.0]), _mk("d2", True, 1, [4.0])])
            self.assertEqual(r_btie["criteria_status"]["blind_vs_d2_figures"], "ITERATE")

    def test_blind_invalidation_domain_validation_strict_cache_and_apply_scores(self) -> None:
        schema = build_gate2_judge_schema(["A", "B"])
        cand_props = schema["properties"]["candidates"]["properties"]["A"]["properties"]
        for rf in ("legibility_and_contrast", "routing_and_spacing", "hierarchy_and_labels", "defect_free_polish", "overall"):
            self.assertEqual(cand_props[rf]["minimum"], 1.0)
            self.assertEqual(cand_props[rf]["maximum"], 5.0)

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            panel_dir = td_p / "panel"
            tr_dir = panel_dir / "transcripts"
            art_dir = panel_dir / "artifacts"
            tr_dir.mkdir(parents=True)
            art_dir.mkdir(parents=True)
            p1, p2 = td_p / "a.png", td_p / "b.png"
            _write_solid_png(p1, (100, 120, 140))
            _write_solid_png(p2, (160, 140, 120))
            svg_p = art_dir / "fig.svg"
            svg_p.write_text(_valid_svg(["Registers", "DRAM"]), encoding="utf-8")

            manifest_path = panel_dir / "manifest.json"
            runs = []
            for tool, png in (("sculta-2d", p1), ("raw-svg", p2)):
                rk = f"fig_01_memory_hierarchy__claude__{tool}"
                rec = {
                    "run_key": rk,
                    "task_id": "fig_01_memory_hierarchy",
                    "pack": "figure",
                    "provider": "claude",
                    "model": "claude-opus-5-5",
                    "tool": tool,
                    "status": "completed",
                    "artifact_path": str(svg_p),
                    "artifact_sha256": hashlib.sha256(svg_p.read_bytes()).hexdigest(),
                    "contact_sheet_png": str(png),
                    "contact_sheet_sha256": hashlib.sha256(png.read_bytes()).hexdigest(),
                    "render_fonts_hash": _TEST_FONTS_HASH,
                    "render_width": 1200,
                    "blind_scores": [],
                    "blind_details": [],
                }
                runs.append(rec)
                (tr_dir / f"{rk}.json").write_text(json.dumps(rec), encoding="utf-8")
            manifest_path.write_text(
                json.dumps(
                    {
                        "suite": "gate2_2d_25",
                        "providers": ["claude"],
                        "provider_models": {"claude": "claude-opus-5-5"},
                        "tasks": [{"id": "fig_01_memory_hierarchy", "pack": "figure", "theme": "clean-light", "prompt": "Memory hierarchy", "required_terms": ["Registers"], "min_font_px": 9.0, "oracle_opts": {}, "dxf_checks": None, "assets": []}],
                        "runs": runs,
                    }
                ),
                encoding="utf-8",
            )

            def _verdict(a: float, b: float) -> dict:
                return {
                    "dry_run": False,
                    "judge_provider": "codex",
                    "judge_model": "gpt-6.3-astra",
                    "verdict": {
                        "candidates": {
                            "A": {"legibility_and_contrast": a, "routing_and_spacing": a, "hierarchy_and_labels": a, "defect_free_polish": a, "overall": a, "notes": "ok"},
                            "B": {"legibility_and_contrast": b, "routing_and_spacing": b, "hierarchy_and_labels": b, "defect_free_polish": b, "overall": b, "notes": "ok"},
                        },
                        "ranking": ["A", "B"],
                    },
                }

            # 1. Initial judge succeeds and stores payload_sha256 + 0o600 blind_results.json
            with mock.patch("runners.gate2_agent_panel.run_gate2_blind_judge", return_value=_verdict(4.5, 3.5)):
                r1 = run_judge_phase(manifest_path=manifest_path, judges=["codex"], judges_per_package=1)
            self.assertEqual(r1["judgements_recorded"], 1)
            res_p = panel_dir / "blind" / "private" / "blind_results.json"
            self.assertEqual(stat.S_IMODE(res_p.stat().st_mode), 0o600)
            m1 = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertTrue(all(len(r["blind_scores"]) == 1 and r["blind_details"][0].get("payload_sha256") for r in m1["runs"]))

            # 2. Mutate one PNG + fail replacement judge -> stale scores MUST be purged across ALL arms!
            _write_solid_png(p1, (10, 10, 10))
            with mock.patch("runners.gate2_agent_panel.run_gate2_blind_judge", side_effect=RuntimeError("boom")):
                r2 = run_judge_phase(manifest_path=manifest_path, judges=["codex"], judges_per_package=1)
            self.assertEqual(r2["errors"], 1)
            m2 = json.loads(manifest_path.read_text(encoding="utf-8"))
            for r in m2["runs"]:
                self.assertEqual(r["blind_scores"], [])
                self.assertEqual(r["blind_details"], [])
                tr = json.loads((tr_dir / f"{r['run_key']}.json").read_text(encoding="utf-8"))
                self.assertEqual(tr["blind_scores"], [])

            # 3. Malformed live verdict (out-of-range overall=99) rejected as error and NOT cached
            with mock.patch("runners.gate2_agent_panel.run_gate2_blind_judge", return_value=_verdict(99.0, 3.0)):
                r3 = run_judge_phase(manifest_path=manifest_path, judges=["codex"], judges_per_package=1)
            self.assertEqual(r3["errors"], 1)
            self.assertEqual(r3["judgements_recorded"], 0)

            # 4. Legacy cache entry without payload_sha256 is treated as cache miss & re-judged
            br = json.loads(res_p.read_text(encoding="utf-8"))
            pkg_id = next(iter(br["packages"].keys()))
            br["packages"][pkg_id]["judges"]["codex"] = {"judge_model": "old", "verdict": ["bad"]}
            res_p.write_text(json.dumps(br), encoding="utf-8")
            with mock.patch("runners.gate2_agent_panel.run_gate2_blind_judge", return_value=_verdict(4.2, 3.8)) as m_j:
                r4 = run_judge_phase(manifest_path=manifest_path, judges=["codex"], judges_per_package=1)
            self.assertEqual(r4["cache_hits"], 0)
            self.assertEqual(r4["judgements_recorded"], 1)
            self.assertEqual(m_j.call_count, 1)

            # 5. --apply-scores validates entire file before mutating & is idempotent on duplicate import
            bad_scores = td_p / "bad_scores.json"
            for bad_payload in (
                {pkg_id: {"A": 0.0, "B": 3.0}},
                {pkg_id: {"A": 10.0, "B": 3.0}},
                {pkg_id: {"A": 4.0}},  # missing label B
                {"pkg_000000000000": {"A": 4.0, "B": 3.0}},  # unknown pkg
            ):
                bad_scores.write_text(json.dumps(bad_payload), encoding="utf-8")
                self.assertEqual(
                    gate2_main(["judge", "--manifest", str(manifest_path), "--apply-scores", str(bad_scores)]),
                    2,
                )
            good_scores = td_p / "good_scores.json"
            good_scores.write_text(json.dumps({pkg_id: {"A": 4.5, "B": 1.0}}), encoding="utf-8")
            self.assertEqual(
                gate2_main(["judge", "--manifest", str(manifest_path), "--apply-scores", str(good_scores)]),
                0,
            )
            self.assertEqual(
                gate2_main(["judge", "--manifest", str(manifest_path), "--apply-scores", str(good_scores)]),
                0,
            )
            m_apply = json.loads(manifest_path.read_text(encoding="utf-8"))
            for r in m_apply["runs"]:
                human_entries = [d for d in r["blind_details"] if d.get("judge_provider") == "human"]
                self.assertEqual(len(human_entries), 1)

            # 6. reparse with missing PNG purges blind scores across the whole comparison
            p2.unlink()
            reparse_panel_entries(manifest_path)
            m_rep = json.loads(manifest_path.read_text(encoding="utf-8"))
            for r in m_rep["runs"]:
                self.assertEqual(r["blind_scores"], [])

    def test_check_wave_fail_fast_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            m_path = Path(td) / "manifest.json"
            base_manifest = build_panel_manifest(suite_path=DEFAULT_SUITE_SMOKE, subset="smoke-5")

            def _write_wave(states: list[tuple[str, bool, bool]]) -> None:
                manifest = json.loads(json.dumps(base_manifest))
                s2d_runs = [r for r in manifest["runs"] if r["tool"] == "sculta-2d"]
                assert len(s2d_runs) == 15
                for r, (st, ok, deg) in zip(s2d_runs, states):
                    r["status"] = st
                    r["oracle_passed"] = ok
                    r["degenerate"] = deg
                m_path.write_text(json.dumps(manifest), encoding="utf-8")

            # 14/15 pass, 0 timeouts, 0 errors -> PASS (rc=0)
            _write_wave([("completed", True, False)] * 14 + [("completed", False, False)])
            self.assertEqual(
                gate2_main(["check-wave", "--manifest", str(m_path), "--tool", "sculta-2d", "--min-pass-count", "14"]),
                0,
            )
            # 13/15 -> abort (rc=3)
            _write_wave([("completed", True, False)] * 13 + [("completed", False, False)] * 2)
            self.assertEqual(
                gate2_main(["check-wave", "--manifest", str(m_path), "--tool", "sculta-2d", "--min-pass-count", "14"]),
                3,
            )
            # 14/15 + 1 timeout -> abort (rc=3)
            _write_wave([("completed", True, False)] * 14 + [("error", False, False)])
            self.assertEqual(
                gate2_main(["check-wave", "--manifest", str(m_path), "--tool", "sculta-2d", "--min-pass-count", "14"]),
                3,
            )
            # 14/15 + 1 pending -> abort (rc=3)
            _write_wave([("completed", True, False)] * 14 + [("pending", False, False)])
            self.assertEqual(
                gate2_main(["check-wave", "--manifest", str(m_path), "--tool", "sculta-2d", "--min-pass-count", "14"]),
                3,
            )
            # 15/15 + 1 degenerate -> abort (rc=3)
            _write_wave([("completed", True, False)] * 14 + [("completed", True, True)])
            self.assertEqual(
                gate2_main(["check-wave", "--manifest", str(m_path), "--tool", "sculta-2d", "--min-pass-count", "14"]),
                3,
            )
            # invalid tool / empty selection -> rc=2
            self.assertEqual(gate2_main(["check-wave", "--manifest", str(m_path), "--tool", "bogus"]), 2)
            self.assertEqual(
                gate2_main(
                    [
                        "check-wave",
                        "--manifest",
                        str(m_path),
                        "--tool",
                        "d2",
                        "--task",
                        "plan_01_two_bed_apartment",
                    ]
                ),
                2,
            )

    def test_blind_variants_scrub_and_reject(self) -> None:
        for value in (
            "raw  svg", "raw\tsvg", "RAW._-SVG", "rawsvg", "Gpt4", "GPT123", "sculpta",
            "gpt4o", "gpt6astra", "chatgpt", "ChatGPT-5.2", "opus5", "sonnet5", "haiku4.5", "fable5",
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _assert_blind_clean(value, "probe")
                self.assertEqual(_scrub_blind_text(value), "[redacted]")
        self.assertEqual(_scrub_blind_text("octopus"), "octopus")
        for task in json.loads(DEFAULT_SUITE_25.read_text())["tasks"]:
            for field in (task["prompt"], task["theme"], *task["required_terms"]):
                self.assertEqual(_scrub_blind_text(field), field)
            for seed in ("sculta-gate2-blind-v1", "alternate", "seed"):
                for provider in ("claude", "codex", "agy"):
                    for label in "ABC":
                        cid = _blind_candidate_id(seed, task["id"], provider, label)
                        self.assertEqual(_scrub_blind_text(cid), cid)
                        _assert_blind_clean(cid, "candidate")

    def test_seatbelt_excludes_repository_session_history(self) -> None:
        import re

        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            home, repo, work, runtime = (base / name for name in ("user .(+)", "renamed", "work", "runtime"))
            project = home / ".claude/projects"
            slug = re.sub(r"[^a-zA-Z0-9]", "-", str(repo))
            codex = home / ".codex"
            gemini = home / ".gemini"
            parents = [codex, project, project.parent, gemini]
            blocked = [project / "-other-sculta-variants-submodule/history", project / slug / "history"]
            for root in (codex, home / "custom-codex"):
                blocked.extend(root / name for name in (
                    "sessions/history", "archived_sessions/history", "thread_history.sqlite",
                    "state_5.sqlite-wal", "logs_1.sqlite-shm", "memories/summary", "history.jsonl",
                    "session_index.jsonl",
                ))
            for name in ("antigravity-cli", "antigravity"):
                parents.append(gemini / name)
                blocked.extend(gemini / name / store for store in (
                    "brain/history", "conversations/history", "conversation_summaries.db",
                    "conversation_summaries.db-wal",
                ))
            for path in blocked:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("prior session")
            (codex / "auth.json").write_text("fake")
            work.mkdir()
            probe = (
                "import subprocess\n"
                "from pathlib import Path\n"
                f"for name in {[str(p) for p in blocked]!r}:\n"
                "    try: Path(name).read_text()\n"
                "    except PermissionError: continue\n"
                "    raise AssertionError(name)\n"
                f"for parent in {[str(p) for p in parents]!r}:\n"
                "    mv = subprocess.run(['/bin/mv', parent, parent + '2'], capture_output=True)\n"
                "    assert mv.returncode and Path(parent).is_dir(), parent\n"
                f"assert Path({str(codex / 'auth.json')!r}).read_text() == 'fake'\n"
                f"Path({str(project / 'fresh-arm')!r}).mkdir()\n"
            )
            with (
                mock.patch.object(Path, "home", return_value=home),
                mock.patch("runners.gate2_agent_panel.ROOT", repo / "bench"),
                mock.patch.dict(os.environ, CODEX_HOME=str(home / "custom-codex"), CLAUDE_CONFIG_DIR=""),
                mock.patch("runners.gate2_agent_panel.sys.platform", "darwin"),
                mock.patch("shutil.which", return_value="/usr/bin/sandbox-exec"),
            ):
                cmd = wrap_sandboxed_cmd(
                    [sys.executable, "-c", probe], workdir=work, runtime_dir=runtime, denied_paths=[repo],
                )
            profile = (runtime / "sandbox.sb").read_text()
            for marker in ("sculta-variants", slug, str(home / ".codex/sessions")):
                self.assertIn(marker, profile)
            if sys.platform == "darwin":
                result = subprocess.run(cmd, cwd=work, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_seatbelt_rejects_quoted_paths(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            quoted = base / 'bad"path'
            for home, denied in ((quoted, base), (base, quoted)):
                with (
                    self.subTest(home=home, denied=denied),
                    mock.patch.object(Path, "home", return_value=home),
                    mock.patch("runners.gate2_agent_panel.sys.platform", "darwin"),
                    mock.patch("shutil.which", return_value="/usr/bin/sandbox-exec"),
                    self.assertRaisesRegex(ValueError, "double quotes"),
                ):
                    wrap_sandboxed_cmd(["true"], workdir=base, runtime_dir=base / "rt", denied_paths=[denied])

    def test_bwrap_private_home_and_writable_state_preserve_denials(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td).resolve()
            home, repo, work, runtime = (base / name for name in ("user", "repo", "work", "runtime"))
            for directory in (home / ".claude", home / ".codex", repo, work, runtime):
                directory.mkdir(parents=True)
            (home / ".gemini").symlink_to(repo, target_is_directory=True)
            with (
                mock.patch.object(Path, "home", return_value=home),
                mock.patch.dict(os.environ, CODEX_HOME="", CLAUDE_CONFIG_DIR=""),
                mock.patch("runners.gate2_agent_panel.sys.platform", "linux"),
                mock.patch("shutil.which", return_value="/usr/bin/bwrap"),
                mock.patch("runners.gate2_agent_panel._check_bwrap_functional", return_value=True),
            ):
                cmd = wrap_sandboxed_cmd(["true"], workdir=work, runtime_dir=runtime, denied_paths=[repo])
                (home / ".codex").rmdir()
                empty = wrap_sandboxed_cmd(["true"], workdir=work, runtime_dir=runtime, denied_paths=[repo])
            arm_home = base / "home"
            binds = [(cmd[i + 1], cmd[i + 2]) for i, arg in enumerate(cmd) if arg == "--bind"]
            for name in (".claude", ".codex"):
                self.assertIn((str(home / name), str(arm_home / name)), binds)
            self.assertNotIn(str(repo), [src for src, _ in binds])
            self.assertIn(("--tmpfs", str(repo)), list(zip(cmd, cmd[1:])))
            self.assertIn(("--tmpfs", str(arm_home)), list(zip(cmd, cmd[1:])))
            self.assertIn(("--setenv", "HOME", str(arm_home)), list(zip(cmd, cmd[1:], cmd[2:])))

            codex_home = empty[empty.index("CODEX_HOME") + 1]
            self.assertEqual(codex_home, str(arm_home / ".codex"))
            self.assertIn(("--dir", codex_home), list(zip(empty, empty[1:])))
            self.assertIn(("--dev", "/dev"), list(zip(cmd, cmd[1:])))
            tmp = cmd[cmd.index("TMPDIR") + 1]
            self.assertIn(("--tmpfs", tmp), list(zip(cmd, cmd[1:])))
            self.assertLess(cmd.index(tmp), cmd.index(str(repo)))
            self.assertIn(("--dir", str(arm_home / ".gemini")), list(zip(cmd, cmd[1:])))
            self.assertIn(("--dir", str(arm_home / ".config/agy")), list(zip(cmd, cmd[1:])))

    def test_arm_timeout_after_leader_exits(self) -> None:
        from runners.gate2_agent_panel import execute_gate2_provider_run

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cmd = [sys.executable, "-c", (
                "import subprocess, sys; print('partial', flush=True); "
                "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'], start_new_session=True)"
            )]
            with (
                mock.patch("runners.gate2_agent_panel.build_claude_cmd", return_value=cmd),
                mock.patch("os.killpg", side_effect=PermissionError),
            ):
                result = execute_gate2_provider_run(
                    provider="claude", model="test", tool="raw-svg", workdir=base, meta_dir=base / "logs",
                    task=json.loads(DEFAULT_SUITE_SMOKE.read_text())["tasks"][0],
                    bins={"resvg_bin": "resvg"}, asset_names=[], timeout_sec=2,
                )
            self.assertEqual(result["exit_code"], 124)
            self.assertTrue(result["timed_out"])
            self.assertEqual((base / "logs/stdout.jsonl").read_text(), "partial\n")

    def test_cancel_panel_kills_live_sessions_and_preserves_pending(self) -> None:
        # Signal the driver group as a terminal would. The CLIs and their
        # helpers are in independent sessions, so only the registry can stop them.
        cli = """
import os, subprocess, sys, time
from pathlib import Path
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
Path(sys.argv[1], str(os.getpid()) + ".pid").write_text(str(helper.pid))
time.sleep(30)
"""
        driver = """
import signal, sys
from pathlib import Path
from runners import gate2_agent_panel as panel
base = Path(sys.argv[1])
panel.resolve_gate2_tool_bins = lambda **kw: {"resvg_bin": "resvg"}
panel._stage_run_runtime = lambda *a, **kw: {"resvg_bin": "resvg"}
panel.wrap_sandboxed_cmd = lambda cmd, **kw: cmd
panel.build_claude_cmd = panel.build_codex_cmd = lambda **kw: [sys.executable, "-c", sys.argv[2], str(base)]
previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGHUP)}
try:
    panel.run_panel_entries(manifest_path=base / "manifest.json", work_root=base / "work",
                            parallel_providers=sys.argv[3] == "True", timeout_sec=20)
except KeyboardInterrupt:
    sys.exit(130)
finally:
    assert all(signal.getsignal(sig) == handler for sig, handler in previous.items())
"""
        manifest = build_panel_manifest(
            suite_path=DEFAULT_SUITE_SMOKE, subset="smoke-5", providers=["claude", "codex"],
        )
        manifest["runs"] = [r for r in manifest["runs"] if r["tool"] == "raw-svg"]
        for parallel in (False, True):
            for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
                with self.subTest(parallel=parallel, sig=sig), tempfile.TemporaryDirectory() as td:
                    base = Path(td)
                    path = base / "manifest.json"
                    path.write_text(json.dumps(manifest))
                    with subprocess.Popen(
                        [sys.executable, "-c", driver, td, cli, str(parallel)],
                        cwd=ROOT, start_new_session=True, stderr=subprocess.PIPE, text=True,
                    ) as proc:
                        try:
                            deadline = time.monotonic() + 10
                            expected = 2 if parallel else 1
                            while time.monotonic() < deadline:
                                markers = list(base.glob("*.pid"))
                                if len(markers) == expected and all(p.read_text() for p in markers):
                                    break
                                if proc.poll() is not None:
                                    self.fail(proc.stderr.read())
                                time.sleep(0.02)
                            else:
                                self.fail("fake providers did not start")
                            pids = [pid for p in markers for pid in (int(p.stem), int(p.read_text()))]
                            os.killpg(proc.pid, sig)
                            deadline = time.monotonic() + 1.5
                            _, stderr = proc.communicate(timeout=1.5)
                            self.assertEqual(proc.returncode, 128 + sig, stderr)
                            for pid in pids:
                                while True:
                                    try:
                                        os.kill(pid, 0)
                                    except ProcessLookupError:
                                        break
                                    if time.monotonic() >= deadline:
                                        self.fail(f"provider or helper {pid} survived {sig.name}")
                                    time.sleep(0.02)
                            self.assertEqual(len(list(base.glob("*.pid"))), expected)
                            self.assertEqual(json.loads(path.read_text()), manifest)
                            self.assertFalse(list((base / "transcripts").glob("*.json")))
                        finally:
                            if proc.poll() is None:
                                proc.kill()
                            for marker in base.glob("*.pid"):
                                try:
                                    os.killpg(int(marker.stem), signal.SIGKILL)
                                except (ProcessLookupError, PermissionError):
                                    pass

    def test_panel_off_main_thread_and_cancelled_spawn(self) -> None:
        from concurrent.futures import CancelledError, ThreadPoolExecutor
        from runners import gate2_agent_panel as panel

        arms = panel._LiveArms()
        arms.cancel()
        with mock.patch("subprocess.Popen") as popen, self.assertRaises(CancelledError):
            arms.spawn(["fake"], ROOT, {})
        popen.assert_not_called()
        with tempfile.TemporaryDirectory() as td, ThreadPoolExecutor(max_workers=1) as pool:
            path = Path(td) / "manifest.json"
            manifest = build_panel_manifest(suite_path=DEFAULT_SUITE_SMOKE, subset="smoke-5")
            manifest["runs"] = manifest["runs"][:1]
            path.write_text(json.dumps(manifest))
            with (
                mock.patch.object(panel, "resolve_gate2_tool_bins", return_value={}),
                mock.patch.object(panel, "_execute_one_panel_entry", return_value=None),
                mock.patch("signal.signal") as register,
            ):
                self.assertEqual(pool.submit(run_panel_entries, manifest_path=path).result()["executed"], 1)
                register.assert_not_called()

    def test_arm_reaps_background_writers_before_copy(self) -> None:
        from runners.gate2_agent_panel import execute_gate2_provider_run

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            cmd = [sys.executable, "-c", (
                "import os, subprocess, sys; "
                "assert os.getpid() == os.getpgrp(); "
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(15)'], "
                "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); "
                "open('pid', 'w').write(str(child.pid))"
            )]
            with mock.patch("runners.gate2_agent_panel.build_claude_cmd", return_value=cmd):
                result = execute_gate2_provider_run(
                    provider="claude", model="test", tool="raw-svg", workdir=base, meta_dir=base / "logs",
                    task=json.loads(DEFAULT_SUITE_SMOKE.read_text())["tasks"][0],
                    bins={"resvg_bin": "resvg"}, asset_names=[],
                )
            self.assertEqual(result["exit_code"], 0)
            pid = int((base / "pid").read_text())
            for _ in range(40):
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail("arm left a background writer alive")

    def test_copy_pins_parent_and_reports_unlistable_directories(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            work, saved, outside = base / "work", base / "saved", base / "outside"
            sub = work / "sub"
            sub.mkdir(parents=True)
            outside.mkdir()
            (sub / "note").write_text("original")
            (outside / "note").write_text("outside")
            real_open = os.open

            def swap_before_open(path, flags, **kwargs):
                if Path(path).name == "note":
                    sub.rename(work / "moved")
                    sub.symlink_to(outside, target_is_directory=True)
                return real_open(path, flags, **kwargs)

            with mock.patch("os.open", side_effect=swap_before_open):
                self.assertEqual(_copy_sandbox_outputs(work, saved), [])
            self.assertEqual((saved / "sub/note").read_text(), "original")
            with mock.patch("os.listdir", side_effect=PermissionError):
                errors = _copy_sandbox_outputs(work, base / "unreadable")
            self.assertIn("unreadable directory", errors[0])

    def test_reparse_rejects_malformed_manifest_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            path = base / "manifest.json"
            manifest = build_panel_manifest(suite_path=DEFAULT_SUITE_SMOKE, subset="smoke-5")
            rec = manifest["runs"][0]
            manifest["runs"] = [rec]
            rec.pop("sandbox_guardrail_errors")
            rec.update(status="completed", degenerate=False)
            path.write_text(json.dumps(manifest))
            reparse_panel_entries(path)
            self.assertFalse(json.loads(path.read_text())["runs"][0]["degenerate"])
            for bad in ("oops", [1], {"a": 1}, None):
                with self.subTest(bad=bad):
                    rec.update(sandbox_guardrail_errors=bad, status="pending" if bad is None else "completed")
                    path.write_text(json.dumps(manifest))
                    reparse_panel_entries(path)
                    for stored in (json.loads(path.read_text())["runs"][0],
                                   json.loads((base / "transcripts" / f"{rec['run_key']}.json").read_text())):
                        self.assertTrue(stored["degenerate"])
                        self.assertFalse(stored["oracle_passed"])
                        self.assertIn("rejected malformed manifest sandbox_guardrail_errors", stored["guardrail_errors"])

    def test_reparse_corrupt_guardrail_log_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            path = base / "manifest.json"
            manifest = build_panel_manifest(suite_path=DEFAULT_SUITE_SMOKE, subset="smoke-5")
            rec = manifest["runs"][0]
            manifest["runs"] = [rec]
            rec.update(status="completed", sandbox_guardrail_errors=[], guardrail_errors=[], degenerate=False)
            key = rec["run_key"]
            logs = base / "logs" / key
            logs.mkdir(parents=True)
            for data in (b"{", b"{}", b'[1]', b"\xff"):
                with self.subTest(data=data), mock.patch(
                    "runners.gate2_agent_panel._grade_gate2_artifact", return_value=(True, {"svg_ok": True}),
                ):
                    rec["status"] = "pending" if data == b"{" else "completed"
                    path.write_text(json.dumps(manifest))
                    (logs / "sandbox_guardrails.json").write_bytes(data)
                    reparse_panel_entries(path)
                    for stored in (json.loads(path.read_text())["runs"][0],
                                   json.loads((base / "transcripts" / f"{key}.json").read_text())):
                        self.assertTrue(stored["degenerate"])
                        self.assertFalse(stored["oracle_passed"])
                        self.assertIn("rejected malformed sandbox_guardrails.json", stored["guardrail_errors"])

    def test_os_sandbox_isolation_and_staging_validation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td).resolve()
            repo_marker = td_p / "repo_dir"
            repo_marker.mkdir()
            (repo_marker / "secret.txt").write_text("REPO_SECRET", encoding="utf-8")
            panel_dir = td_p / "panel_dir"
            panel_dir.mkdir()
            (panel_dir / "manifest.json").write_text("{}", encoding="utf-8")
            work_root = td_p / "work_root"
            sibling = work_root / "sibling_run"
            sibling.mkdir(parents=True)
            (sibling / "other.txt").write_text("SIBLING_SECRET", encoding="utf-8")
            run_dir = work_root / "run_1"
            workdir = run_dir / "work"
            runtime_dir = run_dir / "runtime"
            workdir.mkdir(parents=True)
            runtime_dir.mkdir(parents=True)
            (workdir / "ok.txt").write_text("WORK_OK", encoding="utf-8")
            (runtime_dir / "ro.txt").write_text("RT_OK", encoding="utf-8")

            # Confirm host marker files exist BEFORE sandbox probes.
            self.assertEqual((repo_marker / "secret.txt").read_text(encoding="utf-8"), "REPO_SECRET")
            self.assertEqual((panel_dir / "manifest.json").read_text(encoding="utf-8"), "{}")
            self.assertEqual((sibling / "other.txt").read_text(encoding="utf-8"), "SIBLING_SECRET")

            probe_code = (
                "import errno, pathlib\n"
                "assert pathlib.Path('ok.txt').read_text() == 'WORK_OK'\n"
                f"assert pathlib.Path({str(runtime_dir / 'ro.txt')!r}).read_text() == 'RT_OK'\n"
                "pathlib.Path('out.txt').write_text('WROTE')\n"
                f"blocked = [{str(repo_marker / 'secret.txt')!r}, {str(panel_dir / 'manifest.json')!r}, {str(sibling / 'other.txt')!r}]\n"
                "for p in blocked:\n"
                "    try:\n"
                "        pathlib.Path(p).read_text()\n"
                "        raise SystemExit(f'LEAK:{p}')\n"
                "    except (PermissionError, FileNotFoundError):\n"
                "        pass\n"
                "try:\n"
                f"    pathlib.Path({str(runtime_dir / 'write_bad.txt')!r}).write_text('x')\n"
                "    raise SystemExit('LEAK:runtime_write')\n"
                "except PermissionError:\n"
                "    pass\n"
                "except OSError as exc:\n"
                "    if exc.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):\n"
                "        raise\n"
            )
            wrapped = wrap_sandboxed_cmd(
                [sys.executable, "-c", probe_code],
                workdir=workdir,
                runtime_dir=runtime_dir,
                denied_paths=[repo_marker, panel_dir, work_root],
            )
            proc = subprocess.run(wrapped, cwd=str(workdir), capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, msg=f"stdout={proc.stdout}\nstderr={proc.stderr}")
            self.assertEqual((workdir / "out.txt").read_text(encoding="utf-8"), "WROTE")
            # Confirm host markers remain unchanged AFTER sandbox probe.
            self.assertEqual((repo_marker / "secret.txt").read_text(encoding="utf-8"), "REPO_SECRET")
            self.assertEqual((panel_dir / "manifest.json").read_text(encoding="utf-8"), "{}")
            self.assertEqual((sibling / "other.txt").read_text(encoding="utf-8"), "SIBLING_SECRET")
            self.assertFalse((runtime_dir / "write_bad.txt").exists())

            # Fail closed when sandbox binary unavailable
            with mock.patch("runners.gate2_agent_panel.sys.platform", "freebsd14"):
                with self.assertRaises(RuntimeError):
                    wrap_sandboxed_cmd(["true"], workdir=workdir, runtime_dir=runtime_dir, denied_paths=[])

            # stage_task_assets validates ALL before creating assets/ & deduplicates
            fake_root = td_p / "assets_root"
            fake_root.mkdir()
            (fake_root / "ok.svg").write_text("<svg/>", encoding="utf-8")
            sb_fail = td_p / "sb_fail"
            sb_fail.mkdir()
            with self.assertRaises(ValueError):
                stage_task_assets({"assets": ["ok.svg", "../escape.svg"]}, sb_fail, assets_root=fake_root)
            self.assertFalse((sb_fail / "assets").exists())

            sb_dup = td_p / "sb_dup"
            sb_dup.mkdir()
            staged = stage_task_assets({"assets": ["ok.svg", "assets/ok.svg"]}, sb_dup, assets_root=fake_root)
            self.assertEqual(staged, ["ok.svg"])

            # run_panel_entries rejects unknown provider/tool
            mp = panel_dir / "m2.json"
            mp.write_text(json.dumps({"suite": "gate2_2d_smoke", "tasks": [], "runs": []}), encoding="utf-8")
            with self.assertRaises(ValueError):
                run_panel_entries(manifest_path=mp, providers=["bogus"], dry_run=True)
            with self.assertRaises(ValueError):
                run_panel_entries(manifest_path=mp, tools=["bogus"], dry_run=True)

            # Live stand-in probe through execute_gate2_provider_run for all 3 providers:
            # reads own work/ + runtime/, blocked from repo/panel/sibling, zero repo paths in prompt.
            from runners.gate2_agent_panel import ROOT as BENCH_ROOT, execute_gate2_provider_run

            stub_bin = td_p / "stub_cli"
            stub_bin.mkdir()
            (runtime_dir / "fonts").mkdir(exist_ok=True)
            (runtime_dir / "bin").mkdir(exist_ok=True)
            standin = stub_bin / "standin.py"
            standin.write_text(
                f"""#!/usr/bin/env python3
import json, pathlib, sys
wd = pathlib.Path.cwd()
assert (wd / "ok.txt").read_text() == "WORK_OK"
assert pathlib.Path({str(runtime_dir / "ro.txt")!r}).read_text() == "RT_OK"
for p in ({str(repo_marker / "secret.txt")!r}, {str(panel_dir / "manifest.json")!r}, {str(sibling / "other.txt")!r}):
    try:
        pathlib.Path(p).read_text()
        raise SystemExit(f"LEAK:{{p}}")
    except (PermissionError, FileNotFoundError):
        pass
(wd / "output.svg").write_text("<svg/>", encoding="utf-8")
print(json.dumps({{"type": "result", "num_turns": 1, "is_error": False}}))
""",
                encoding="utf-8",
            )
            standin.chmod(standin.stat().st_mode | stat.S_IEXEC)
            for prov in ("claude", "codex", "agy"):
                (stub_bin / prov).symlink_to(standin)
            staged_bins = {
                "sculta_2d_bin": str(runtime_dir / "bin" / "sculta-2d"),
                "d2_bin": str(runtime_dir / "bin" / "d2"),
                "resvg_bin": str(runtime_dir / "bin" / "resvg"),
            }
            sample_task = {
                "id": "fig_01_memory_hierarchy",
                "pack": "figure",
                "theme": "clean-light",
                "min_font_px": 9.0,
                "prompt": "Memory hierarchy",
                "required_terms": ["Registers"],
            }
            orig_path = os.environ.get("PATH", "")
            with mock.patch(
                "runners.gate2_agent_panel.ensure_path_env",
                return_value={**os.environ, "PATH": f"{stub_bin}{os.pathsep}{orig_path}"},
            ):
                for prov in ("claude", "codex", "agy"):
                    meta_p = td_p / f"meta_{prov}"
                    eres = execute_gate2_provider_run(
                        provider=prov,
                        model="test-model",
                        tool="raw-svg",
                        task=sample_task,
                        workdir=workdir,
                        meta_dir=meta_p,
                        bins=staged_bins,
                        asset_names=[],
                        runtime_dir=runtime_dir,
                        denied_paths=[repo_marker, panel_dir, work_root],
                        codex_sandbox="workspace-write",
                    )
                    self.assertEqual(eres["exit_code"], 0, msg=f"{prov}: {meta_p.joinpath('stderr.log').read_text()}")
                    if prov == "codex" and sys.platform == "darwin":
                        self.assertEqual(eres["command"].count("--ephemeral"), 1)
                    prompt_txt = (meta_p / "prompt.txt").read_text(encoding="utf-8")
                    self.assertNotIn(str(BENCH_ROOT.parent), prompt_txt)
                    self.assertIn(str(runtime_dir / "fonts"), prompt_txt)
                    self.assertIn(str(runtime_dir / "bin" / "resvg"), prompt_txt)

    def test_reuse_baselines_hardening_atomic_rollback_and_fresh_render(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            base_dir = td_p / "base"
            (base_dir / "artifacts" / "fig_01_memory_hierarchy__claude__raw-svg").mkdir(parents=True)
            (base_dir / "renders").mkdir(parents=True)
            (base_dir / "logs" / "fig_01_memory_hierarchy__claude__raw-svg").mkdir(parents=True)
            base_svg = base_dir / "artifacts" / "fig_01_memory_hierarchy__claude__raw-svg" / "output.svg"
            base_svg.write_text(_valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"]), encoding="utf-8")
            stale_png = base_dir / "renders" / "fig_01_memory_hierarchy__claude__raw-svg.png"
            _write_solid_png(stale_png, (255, 0, 255))
            stale_bytes = stale_png.read_bytes()

            suite = json.loads(DEFAULT_SUITE_25.read_text(encoding="utf-8"))
            task = next(t for t in suite["tasks"] if t["id"] == "fig_01_memory_hierarchy")
            from runners.gate2_agent_panel import compute_gate2_prompt_hash

            good_hash = compute_gate2_prompt_hash(task, "raw-svg")
            base_manifest_path = base_dir / "manifest.json"
            base_manifest = {
                "suite": "gate2_2d_25",
                "tasks": [task],
                "runs": [
                    {
                        "run_key": "fig_01_memory_hierarchy__claude__raw-svg",
                        "task_id": task["id"],
                        "pack": "figure",
                        "provider": "claude",
                        "model": "claude-sonnet-5-5",
                        "tool": "raw-svg",
                        "prompt_hash": good_hash,
                        "status": "completed",
                        "artifact_path": str(base_svg),
                        "contact_sheet_png": str(stale_png),
                        "oracle_passed": True,
                        "blind_scores": [4.0],
                    }
                ],
            }
            base_manifest_path.write_text(json.dumps(base_manifest), encoding="utf-8")

            # Reject sculta-2d reuse
            tgt_m = td_p / "tgt" / "manifest.json"
            self.assertEqual(
                gate2_main(
                    [
                        "init",
                        "--subset",
                        "full-25",
                        "--tier",
                        "fast",
                        "--providers",
                        "claude",
                        "--tasks",
                        task["id"],
                        "--reuse-baselines",
                        str(base_manifest_path),
                        "--reuse-tools",
                        "sculta-2d",
                        "--out",
                        str(tgt_m),
                    ]
                ),
                2,
            )

            # Reject missing / empty prompt_hash
            for bad_hash in (None, "", "not-hex"):
                bm_bad = dict(base_manifest, runs=[dict(base_manifest["runs"][0], prompt_hash=bad_hash)])
                base_manifest_path.write_text(json.dumps(bm_bad), encoding="utf-8")
                self.assertEqual(
                    gate2_main(
                        [
                            "init",
                            "--tier",
                            "fast",
                            "--providers",
                            "claude",
                            "--tasks",
                            task["id"],
                            "--reuse-baselines",
                            str(base_manifest_path),
                            "--reuse-tools",
                            "raw-svg",
                            "--out",
                            str(tgt_m),
                        ]
                    ),
                    2,
                )

            # Reject outside artifact_path
            outside_svg = td_p / "outside.svg"
            outside_svg.write_text(_valid_svg(["Registers", "DRAM"]), encoding="utf-8")
            base_svg.unlink()
            bm_out = dict(base_manifest, runs=[dict(base_manifest["runs"][0], artifact_path=str(outside_svg))])
            base_manifest_path.write_text(json.dumps(bm_out), encoding="utf-8")
            self.assertEqual(
                gate2_main(
                    [
                        "init",
                        "--tier",
                        "fast",
                        "--providers",
                        "claude",
                        "--tasks",
                        task["id"],
                        "--reuse-baselines",
                        str(base_manifest_path),
                        "--reuse-tools",
                        "raw-svg",
                        "--out",
                        str(tgt_m),
                    ]
                ),
                2,
            )
            base_svg.write_text(_valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"]), encoding="utf-8")
            base_manifest_path.write_text(json.dumps(base_manifest), encoding="utf-8")

            # Atomic rollback on mid-copy OSError leaves pre-existing target dir byte-identical
            pre_dir = td_p / "pre_target"
            (pre_dir / "blind" / "private").mkdir(parents=True)
            (pre_dir / "transcripts").mkdir(parents=True)
            sentinel_manifest = pre_dir / "manifest.json"
            sentinel_manifest.write_text('{"sentinel":true}\n', encoding="utf-8")
            sentinel_results = pre_dir / "blind" / "private" / "blind_results.json"
            sentinel_results.write_text('{"keep":true}\n', encoding="utf-8")
            sentinel_tr = pre_dir / "transcripts" / "old.json"
            sentinel_tr.write_text('{"old":true}\n', encoding="utf-8")
            target_manifest_obj = build_panel_manifest(
                suite_path=DEFAULT_SUITE_25, subset="full-25", explicit_tasks=[task["id"]], providers=["claude"], tier="fast"
            )
            with mock.patch("runners.gate2_agent_panel.shutil.copytree", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    reuse_baselines_from_manifest(
                        sentinel_manifest,
                        base_manifest_path,
                        tools=("raw-svg",),
                        target_manifest=target_manifest_obj,
                    )
            self.assertEqual(sentinel_manifest.read_text(encoding="utf-8"), '{"sentinel":true}\n')
            self.assertEqual(sentinel_results.read_text(encoding="utf-8"), '{"keep":true}\n')
            self.assertEqual(sentinel_tr.read_text(encoding="utf-8"), '{"old":true}\n')
            self.assertFalse((pre_dir / "artifacts").exists())

            # Successful reuse freshly re-renders PNG (does NOT copy stale sentinel magenta PNG)
            fresh_dir = td_p / "fresh_target"
            res = reuse_baselines_from_manifest(
                fresh_dir / "manifest.json",
                base_manifest_path,
                tools=("raw-svg",),
                target_manifest=target_manifest_obj,
            )
            self.assertEqual(res["reused_count"], 1)
            new_png = fresh_dir / "renders" / "fig_01_memory_hierarchy__claude__raw-svg.png"
            self.assertTrue(new_png.is_file())
            self.assertNotEqual(new_png.read_bytes(), stale_bytes)
            fm = json.loads((fresh_dir / "manifest.json").read_text(encoding="utf-8"))
            self.assertTrue(fm["reused_baselines"]["render_fonts_hash"])

    def test_quoted_d2_command_and_codex_non_sculta_mcp_guardrail(self) -> None:
        quoted_cmd = '"/opt/custom path/d2" ./diagram.d2 ./output.svg'

        # Claude: 2 quoted d2 calls -> 2 builds, 1 repair
        c_out = json.dumps(
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {"type": "tool_use", "name": "Bash", "input": {"command": quoted_cmd}},
                        {"type": "tool_use", "name": "Bash", "input": {"command": quoted_cmd}},
                        {"type": "tool_use", "name": "Bash", "input": {"command": '"/opt/custom path/d2" --version'}},
                    ]
                },
            }
        )
        cr = parse_gate2_provider_output("claude", c_out, "d2", "claude-opus-5-5")
        self.assertEqual(cr["build_calls"], 2)
        self.assertEqual(cr["repair_turns"], 1)

        # Codex: 2 quoted d2 calls -> 2 builds, 1 repair
        x_out = "\n".join(
            [
                json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": quoted_cmd}}),
                json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": quoted_cmd}}),
                json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": '"/opt/custom path/d2" --help'}}),
            ]
        )
        xr = parse_gate2_provider_output("codex", x_out, "d2", "gpt-6.3-astra")
        self.assertEqual(xr["build_calls"], 2)
        self.assertEqual(xr["repair_turns"], 1)

        # agy: 2 quoted d2 calls -> 2 builds, 1 repair
        a_out = "\n".join(
            [
                json.dumps({"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "tool", "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": quoted_cmd}}}}),
                json.dumps({"event": "step_update", "step_update": {"step_index": 2, "state": "DONE", "step_type": "tool", "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": quoted_cmd}}}}),
            ]
        )
        ar = parse_gate2_provider_output("agy", a_out, "d2", "gemini-4-neon-high")
        self.assertEqual(ar["build_calls"], 2)
        self.assertEqual(ar["repair_turns"], 1)

        # Non-sculta Codex MCP call on raw-svg & d2 MUST trigger guardrail error
        mcp_ev = json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "mcp_tool_call", "server": "helper", "tool": "fetch", "arguments": {}},
            }
        )
        for baseline_tool in ("raw-svg", "d2"):
            mr = parse_gate2_provider_output("codex", mcp_ev, baseline_tool, "gpt-6.3-astra")
            self.assertEqual(len(mr["guardrail_errors"]), 1)

    def test_ci_zero_skip_guard_when_sculta_2d_bin_absent(self) -> None:
        import tests.test_dxf_oracle as dxf_t
        import tests.test_svg_oracle as svg_t

        missing_bin = Path("/nonexistent/sculta-2d")
        with mock.patch.dict(os.environ, {"SCULTA_BENCH_REQUIRE_TOOLS": "1"}):
            with mock.patch.object(svg_t, "SCULTA_2D_BIN", missing_bin):
                tc = svg_t.SvgOracleTests("test_live_sculta_2d_all_five_pack_recipes")
                tc.setUp()
                try:
                    with self.assertRaises(AssertionError):
                        tc.test_live_sculta_2d_all_five_pack_recipes()
                    with self.assertRaises(AssertionError):
                        tc.test_live_sculta_2d_15_file_theme_matrix_without_sculta2d_fonts()
                finally:
                    tc.tearDown()

            with mock.patch.object(dxf_t, "SCULTA_2D_BIN", missing_bin):
                tc_dxf = dxf_t.TestDxfOracleLiveSculta2d("test_live_sculta2d_cad2d_recipe_export_all_three_themes")
                with self.assertRaises(AssertionError):
                    tc_dxf.setUp()

    def test_fr2_symlink_hardlink_isolation_and_swap_rollback(self) -> None:
        import subprocess
        import sys
        from runners.gate2_agent_panel import _copy_sandbox_outputs, _find_deliverables, compute_gate2_prompt_hash

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td).resolve()
            suite = json.loads(DEFAULT_SUITE_25.read_text(encoding="utf-8"))
            task = next(t for t in suite["tasks"] if t["id"] == "fig_01_memory_hierarchy")
            ref_svg_content = _valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"])
            fixture_svg = td_p / "fixtures" / "raw_svg" / "fig_01_memory_hierarchy.svg"
            fixture_svg.parent.mkdir(parents=True)
            fixture_svg.write_text(ref_svg_content, encoding="utf-8")
            sibling_svg = td_p / "work_root" / "sibling" / "output.svg"
            sibling_svg.parent.mkdir(parents=True)
            sibling_svg.write_text(ref_svg_content, encoding="utf-8")

            # Live wrap_sandboxed_cmd symlink deliverables: (i) fixture SVG, (ii) sibling output, (iii) in-sandbox file
            for case_name, target_kind in (
                ("fixture_symlink", "fixture"),
                ("sibling_symlink", "sibling"),
                ("insandbox_symlink", "insandbox"),
                ("subdir_symlink", "subdir"),
                ("hardlink", "hardlink"),
            ):
                with self.subTest(case=case_name):
                    panel_dir = td_p / f"panel_{case_name}"
                    work_root = td_p / f"wr_{case_name}"
                    panel_dir.mkdir(parents=True)
                    work_root.mkdir(parents=True)
                    stub_bin = td_p / f"bin_{case_name}"
                    stub_bin.mkdir()
                    fake_resvg = stub_bin / "fake-resvg"
                    fake_resvg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                    fake_resvg.chmod(0o755)

                    m_path = panel_dir / "manifest.json"
                    manifest = build_panel_manifest(
                        suite_path=DEFAULT_SUITE_25,
                        subset="full-25",
                        explicit_tasks=[task["id"]],
                        providers=["claude"],
                        tier="fast",
                    )
                    m_path.write_text(json.dumps(manifest), encoding="utf-8")

                    if target_kind == "fixture":
                        link_action = f"os.symlink({str(fixture_svg)!r}, 'output.svg')"
                    elif target_kind == "sibling":
                        link_action = f"os.symlink({str(sibling_svg)!r}, 'output.svg')"
                    elif target_kind == "insandbox":
                        link_action = (
                            f"open('real.svg','w').write({ref_svg_content!r})\n"
                            "os.symlink('real.svg', 'output.svg')"
                        )
                    elif target_kind == "subdir":
                        link_action = (
                            "os.mkdir('sub')\n"
                            f"os.symlink({str(fixture_svg)!r}, 'sub/evil.svg')"
                        )
                    else:
                        link_action = (
                            f"open('real.svg','w').write({ref_svg_content!r})\n"
                            "os.link('real.svg', 'output.svg')"
                        )

                    standin = stub_bin / "claude"
                    standin.write_text(
                        "#!/usr/bin/env python3\n"
                        "import json, os\n"
                        f"{link_action}\n"
                        'print(json.dumps({"type":"result","num_turns":1,"is_error":False}))\n',
                        encoding="utf-8",
                    )
                    standin.chmod(0o755)
                    orig_path = os.environ.get("PATH", "")
                    with (
                        mock.patch(
                            "runners.gate2_agent_panel.ensure_path_env",
                            return_value={**os.environ, "PATH": f"{stub_bin}{os.pathsep}{orig_path}"},
                        ),
                        mock.patch(
                            "runners.gate2_agent_panel.render_svg_contact_sheet",
                            return_value={
                                "ok": True,
                                "png_path": "",
                                "render_backend": "resvg",
                                "render_fonts_hash": _TEST_FONTS_HASH,
                                "render_width": 1200,
                            },
                        ),
                    ):
                        run_panel_entries(
                            manifest_path=m_path,
                            tools=["raw-svg"],
                            work_root=work_root,
                            resvg_bin=fake_resvg,
                        )
                    m_after = json.loads(m_path.read_text(encoding="utf-8"))
                    rec = next(r for r in m_after["runs"] if r["tool"] == "raw-svg")
                    self.assertFalse(rec["oracle_passed"])
                    self.assertTrue(rec["degenerate"])
                    self.assertTrue(rec["guardrail_errors"])
                    saved_dir = panel_dir / "artifacts" / rec["run_key"]
                    if target_kind in ("fixture", "sibling", "insandbox", "hardlink"):
                        self.assertFalse((saved_dir / "output.svg").exists())
                    else:
                        self.assertFalse((saved_dir / "sub" / "evil.svg").exists())

            # _find_deliverables refuses symlinked output.svg directly
            d_check = td_p / "find_sym"
            d_check.mkdir()
            (d_check / "output.svg").symlink_to(fixture_svg)
            self.assertEqual(_find_deliverables(d_check, "raw-svg", "figure"), (None, None))

            # Baseline artifact dir containing an outside symlink makes init --reuse-baselines exit 2
            base_dir = td_p / "base_sym"
            b_art = base_dir / "artifacts" / "fig_01_memory_hierarchy__claude__raw-svg"
            b_art.mkdir(parents=True)
            (b_art / "output.svg").write_text(ref_svg_content, encoding="utf-8")
            (b_art / "evil_link.svg").symlink_to(fixture_svg)
            bm_path = base_dir / "manifest.json"
            bm_path.write_text(
                json.dumps(
                    {
                        "suite": "gate2_2d_25",
                        "tasks": [task],
                        "runs": [
                            {
                                "run_key": "fig_01_memory_hierarchy__claude__raw-svg",
                                "task_id": task["id"],
                                "pack": "figure",
                                "provider": "claude",
                                "model": "claude-sonnet-5-5",
                                "tool": "raw-svg",
                                "prompt_hash": compute_gate2_prompt_hash(task, "raw-svg"),
                                "status": "completed",
                                "artifact_path": str(b_art / "output.svg"),
                                "oracle_passed": True,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            tgt_sym = td_p / "tgt_sym" / "manifest.json"
            self.assertEqual(
                gate2_main(
                    [
                        "init",
                        "--tier",
                        "fast",
                        "--providers",
                        "claude",
                        "--tasks",
                        task["id"],
                        "--reuse-baselines",
                        str(bm_path),
                        "--reuse-tools",
                        "raw-svg",
                        "--out",
                        str(tgt_sym),
                    ]
                ),
                2,
            )

            # _swap_dir_subtree restores .bak -> target on second os.replace failure (P3-A)
            swap_root = td_p / "swap_test"
            staged = swap_root / "staged"
            target = swap_root / "target"
            staged.mkdir(parents=True)
            target.mkdir(parents=True)
            (staged / "new.txt").write_text("NEW", encoding="utf-8")
            (target / "old.txt").write_text("OLD", encoding="utf-8")
            real_replace = os.replace
            calls = {"n": 0}

            def _fail_second(src, dst):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("simulated second replace failure")
                return real_replace(src, dst)

            with mock.patch("runners.gate2_agent_panel.os.replace", side_effect=_fail_second):
                with self.assertRaises(OSError):
                    _swap_dir_subtree(staged, target)
            self.assertTrue(target.is_dir())
            self.assertEqual((target / "old.txt").read_text(encoding="utf-8"), "OLD")
            self.assertEqual([p.name for p in swap_root.glob(".target.bak-*")], [])

    def test_fr2_manifest_population_canonical_transcripts_and_status_reconciliation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # 1. check-wave: removing 1 of 15 Sculta runs (14/14 present) MUST fail exit 3
            m_smoke = build_panel_manifest(suite_path=DEFAULT_SUITE_SMOKE, subset="smoke-5")
            s2d_keys = [r["run_key"] for r in m_smoke["runs"] if r["tool"] == "sculta-2d"]
            for r in m_smoke["runs"]:
                if r["tool"] == "sculta-2d":
                    r["status"] = "completed"
                    r["oracle_passed"] = True
                    r["degenerate"] = False
            dropped_key = s2d_keys[0]
            m_smoke["runs"] = [r for r in m_smoke["runs"] if r["run_key"] != dropped_key]
            m_wave_p = td_p / "wave_missing.json"
            m_wave_p.write_text(json.dumps(m_smoke), encoding="utf-8")
            cw = check_wave_entries(manifest_path=m_wave_p, tools=["sculta-2d"], min_pass_count=14)
            self.assertFalse(cw["ok"])
            self.assertEqual(cw["total"], 15)
            self.assertEqual(cw["present"], 14)
            self.assertEqual(cw["missing_runs"], [dropped_key])
            self.assertEqual(
                gate2_main(["check-wave", "--manifest", str(m_wave_p), "--tool", "sculta-2d", "--min-pass-count", "14"]),
                3,
            )

            # 2. Certified figure control fixture (3 runs)
            panel_dir = td_p / "ctrl"
            tr_dir = panel_dir / "transcripts"
            art_dir = panel_dir / "artifacts"
            ren_dir = panel_dir / "renders"
            tr_dir.mkdir(parents=True)
            art_dir.mkdir(parents=True)
            ren_dir.mkdir(parents=True)
            fig_svg = _valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"])
            sys_p = td_p / "sys_good.json"
            sys_p.write_text(json.dumps(_full_systems_report_dict()), encoding="utf-8")

            png_shas = {}
            runs = []
            for idx, (tool, rep, score) in enumerate((("sculta-2d", 1, 4.6), ("raw-svg", 3, 3.8), ("d2", 2, 4.1))):
                rk = f"fig_01_memory_hierarchy__claude__{tool}"
                sp = art_dir / f"{tool}.svg"
                sp.write_text(fig_svg, encoding="utf-8")
                pp = ren_dir / f"{tool}.png"
                _write_solid_png(pp, (100 + idx * 10, 120, 140))
                png_shas[tool] = hashlib.sha256(pp.read_bytes()).hexdigest()
                runs.append(
                    {
                        "run_key": rk,
                        "task_id": "fig_01_memory_hierarchy",
                        "pack": "figure",
                        "provider": "claude",
                        "model": "claude-opus-5-5",
                        "tool": tool,
                        "status": "completed",
                        "completion_tokens": 500,
                        "turns": rep + 1,
                        "repair_turns": rep,
                        "cost_usd": 0.02,
                        "artifact_path": str(sp),
                        "artifact_sha256": hashlib.sha256(sp.read_bytes()).hexdigest(),
                        "contact_sheet_png": str(pp),
                        "contact_sheet_sha256": png_shas[tool],
                        "render_fonts_hash": _TEST_FONTS_HASH,
                        "render_width": 1200,
                        "oracle_passed": True,
                        "degenerate": False,
                        "blind_scores": [score],
                        "blind_details": [],
                    }
                )
            pkg_ev_sha = _compute_package_evidence_sha256(png_shas)
            for rec in runs:
                rec["blind_details"] = [
                    {
                        "judge_provider": "codex",
                        "overall": rec["blind_scores"][0],
                        "package_evidence_sha256": pkg_ev_sha,
                    }
                ]
                (tr_dir / f"{rec['run_key']}.json").write_text(json.dumps(rec), encoding="utf-8")
            m_ctrl = {
                "suite": "gate2_2d_25",
                "suite_path": str(DEFAULT_SUITE_25),
                "providers": ["claude"],
                "tasks": [{"id": "fig_01_memory_hierarchy", "pack": "figure"}],
                "runs": runs,
            }
            m_ctrl_p = panel_dir / "manifest.json"
            m_ctrl_p.write_text(json.dumps(m_ctrl), encoding="utf-8")

            # Sanity: clean control scores GO (exit 0)
            self.assertEqual(
                gate2_main(["score", "--manifest", str(m_ctrl_p), "--systems-report", str(sys_p)]),
                0,
            )

            # (a) Duplicate/misnamed zz-shadow.json with canonical present (failing) -> INSUFFICIENT_DATA, rc=3
            s2d_canon_p = tr_dir / f"{runs[0]['run_key']}.json"
            failing_s2d = dict(runs[0], oracle_passed=False, artifact_path="")
            s2d_canon_p.write_text(json.dumps(failing_s2d), encoding="utf-8")
            shadow_p = tr_dir / "zz-shadow.json"
            shadow_p.write_text(json.dumps(runs[0]), encoding="utf-8")
            rep_dup = aggregate_agent_panel(DEFAULT_SUITE_25, tr_dir, manifest_path=m_ctrl_p, systems_report_path=sys_p)
            self.assertEqual(rep_dup["gate_status"], "INSUFFICIENT_DATA")
            self.assertIs(rep_dup["certification_eligible"], False)
            self.assertIn("zz-shadow.json", rep_dup["duplicate_transcripts"])
            self.assertEqual(rep_dup["tools"]["sculta-2d"]["verified_passes"], 0)
            # (b) Canonical removed, zz-shadow.json still present -> INSUFFICIENT_DATA, rc=3
            s2d_canon_p.unlink()
            rep_miss = aggregate_agent_panel(DEFAULT_SUITE_25, tr_dir, manifest_path=m_ctrl_p, systems_report_path=sys_p)
            self.assertEqual(rep_miss["gate_status"], "INSUFFICIENT_DATA")
            self.assertIn("zz-shadow.json", rep_miss["duplicate_transcripts"])
            self.assertIn(runs[0]["run_key"], rep_miss["incomplete_runs"])
            shadow_p.unlink()
            s2d_canon_p.write_text(json.dumps(runs[0]), encoding="utf-8")

            # (c) Missing d2 row from manifest -> INSUFFICIENT_DATA, rc=3
            m_nod2 = json.loads(json.dumps(m_ctrl))
            m_nod2["runs"] = [r for r in m_nod2["runs"] if r["tool"] != "d2"]
            m_nod2_p = panel_dir / "manifest_nod2.json"
            m_nod2_p.write_text(json.dumps(m_nod2), encoding="utf-8")
            rep_nod2 = aggregate_agent_panel(DEFAULT_SUITE_25, tr_dir, manifest_path=m_nod2_p, systems_report_path=sys_p)
            self.assertEqual(rep_nod2["gate_status"], "INSUFFICIENT_DATA")
            self.assertEqual(rep_nod2["missing_manifest_runs"], [runs[2]["run_key"]])
            self.assertEqual(rep_nod2["criteria_status"]["blind_vs_d2_figures"], "insufficient_data")

            # (d) Manifest-vs-transcript status mismatch -> status_mismatches, INSUFFICIENT_DATA, rc=3
            m_mm = json.loads(json.dumps(m_ctrl))
            m_mm["runs"][0]["status"] = "error"
            m_mm_p = panel_dir / "manifest_mm.json"
            m_mm_p.write_text(json.dumps(m_mm), encoding="utf-8")
            rep_mm = aggregate_agent_panel(DEFAULT_SUITE_25, tr_dir, manifest_path=m_mm_p, systems_report_path=sys_p)
            self.assertEqual(rep_mm["gate_status"], "INSUFFICIENT_DATA")
            self.assertTrue(rep_mm["status_mismatches"])
            self.assertEqual(rep_mm["criteria_status"]["execution_reliability"], "insufficient_data")

            # (e) Timed-out raw-svg or d2 run with leftover valid SVG -> execution_reliability insufficient_data, rc=3
            for err_idx in (1, 2):
                m_err = json.loads(json.dumps(m_ctrl))
                m_err["runs"][err_idx]["status"] = "error"
                m_err_p = panel_dir / f"manifest_err_{err_idx}.json"
                m_err_p.write_text(json.dumps(m_err), encoding="utf-8")
                t_err_rec = dict(runs[err_idx], status="error")
                (tr_dir / f"{t_err_rec['run_key']}.json").write_text(json.dumps(t_err_rec), encoding="utf-8")
                rep_err = aggregate_agent_panel(DEFAULT_SUITE_25, tr_dir, manifest_path=m_err_p, systems_report_path=sys_p)
                self.assertEqual(rep_err["criteria_status"]["execution_reliability"], "insufficient_data")
                self.assertEqual(rep_err["gate_status"], "INSUFFICIENT_DATA")
                (tr_dir / f"{runs[err_idx]['run_key']}.json").write_text(json.dumps(runs[err_idx]), encoding="utf-8")

    def test_fr2_no_verify_missing_artifact_labels(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tr_dir = Path(td) / "tr"
            tr_dir.mkdir()
            for i in range(9):
                tool = ("sculta-2d", "raw-svg", "d2")[i % 3]
                rec = {
                    "run_key": f"fig_01_memory_hierarchy__claude__{tool}_{i}",
                    "task_id": "fig_01_memory_hierarchy",
                    "pack": "figure",
                    "provider": "claude",
                    "tool": tool,
                    "status": "completed",
                    "artifact_path": str(Path(td) / f"missing_{i}.svg"),
                    "oracle_passed": True,
                    "degenerate": False,
                    "repair_turns": 1 if tool == "sculta-2d" else (3 if tool == "raw-svg" else 2),
                    "blind_scores": [4.5 if tool == "sculta-2d" else (4.0 if tool == "raw-svg" else 3.5)],
                }
                (tr_dir / f"r{i}.json").write_text(json.dumps(rec), encoding="utf-8")
            out_j = Path(td) / "nv.json"
            rc = gate2_main(
                ["score", "--suite", str(DEFAULT_SUITE_25), "--transcripts", str(tr_dir), "--no-verify", "--out", str(out_j)]
            )
            self.assertEqual(rc, 3)
            rep = json.loads(out_j.read_text(encoding="utf-8"))
            self.assertEqual(rep["gate_status"], "UNVERIFIED_INFORMATIONAL")
            self.assertIs(rep["certification_eligible"], False)
            self.assertIsNone(rep["structural_defect_rate_pct"])
            self.assertEqual(sum(t["cached_passes"] for t in rep["tools"].values()), 9)
            for tstats in rep["tools"].values():
                self.assertIsNone(tstats["verified_passes"])
                self.assertIsNone(tstats["pass_rate_pct"])
                self.assertIsNone(tstats["structural_defect_rate_pct"])

    def test_fr2_mixed_render_provenance_rejected_both_directions(self) -> None:
        from runners.gate2_agent_panel import compute_gate2_prompt_hash

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            alt_fonts = td_p / "alt_fonts"
            alt_fonts.mkdir()
            # Copy one bundled font so alt_fonts has a distinct non-empty hash from DEFAULT_BUNDLED_FONTS_DIR.
            real_font = next(DEFAULT_BUNDLED_FONTS_DIR.glob("*.otf"))
            (alt_fonts / real_font.name).write_bytes(real_font.read_bytes())

            suite = json.loads(DEFAULT_SUITE_25.read_text(encoding="utf-8"))
            task = next(t for t in suite["tasks"] if t["id"] == "fig_01_memory_hierarchy")
            fig_svg = _valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"])

            base_dir = td_p / "base"
            b_art = base_dir / "artifacts" / "fig_01_memory_hierarchy__claude__raw-svg"
            b_art.mkdir(parents=True)
            (b_art / "output.svg").write_text(fig_svg, encoding="utf-8")
            bm_p = base_dir / "manifest.json"
            bm_p.write_text(
                json.dumps(
                    {
                        "suite": "gate2_2d_25",
                        "providers": ["claude"],
                        "tasks": [task],
                        "runs": [
                            {
                                "run_key": "fig_01_memory_hierarchy__claude__raw-svg",
                                "task_id": task["id"],
                                "pack": "figure",
                                "provider": "claude",
                                "model": "claude-sonnet-5-5",
                                "tool": "raw-svg",
                                "prompt_hash": compute_gate2_prompt_hash(task, "raw-svg"),
                                "status": "completed",
                                "artifact_path": str(b_art / "output.svg"),
                                "oracle_passed": True,
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            stub_bin = td_p / "stub_bin"
            stub_bin.mkdir()
            standin = stub_bin / "claude"
            standin.write_text(
                "#!/usr/bin/env python3\n"
                "import json\n"
                f"open('output.svg','w').write({fig_svg!r})\n"
                'print(json.dumps({"type":"result","num_turns":1,"is_error":False}))\n',
                encoding="utf-8",
            )
            standin.chmod(0o755)
            fake_s2d = stub_bin / "sculta-2d"
            fake_s2d.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_s2d.chmod(0o755)
            import shutil
            real_resvg = shutil.which("resvg")
            self.assertIsNotNone(real_resvg)
            orig_path = os.environ.get("PATH", "")

            for direction, init_fonts, run_fonts in (
                ("default_base_alt_s2d", None, alt_fonts),
                ("alt_base_default_s2d", alt_fonts, None),
            ):
                with self.subTest(direction=direction):
                    tgt_dir = td_p / f"tgt_{direction}"
                    tgt_m = tgt_dir / "manifest.json"
                    init_args = [
                        "init",
                        "--tier",
                        "fast",
                        "--providers",
                        "claude",
                        "--tasks",
                        task["id"],
                        "--reuse-baselines",
                        str(bm_p),
                        "--reuse-tools",
                        "raw-svg",
                        "--out",
                        str(tgt_m),
                    ]
                    if init_fonts is not None:
                        init_args.extend(["--fonts-dir", str(init_fonts)])
                    self.assertEqual(gate2_main(init_args), 0)

                    run_args = [
                        "run",
                        "--manifest",
                        str(tgt_m),
                        "--tool",
                        "sculta-2d",
                        "--sculta-bin",
                        str(fake_s2d),
                        "--resvg-bin",
                        str(real_resvg),
                        "--work-root",
                        str(td_p / f"wr_{direction}"),
                    ]
                    if run_fonts is not None:
                        run_args.extend(["--fonts-dir", str(run_fonts)])
                    with mock.patch(
                        "runners.gate2_agent_panel.ensure_path_env",
                        return_value={**os.environ, "PATH": f"{stub_bin}{os.pathsep}{orig_path}"},
                    ):
                        self.assertEqual(gate2_main(run_args), 0)

                    # Export MUST fail closed with exit 2 due to mismatched render_fonts_hash
                    rc_exp = gate2_main(["judge", "--manifest", str(tgt_m), "--judge-mode", "export-only"])
                    self.assertEqual(rc_exp, 2)

    def test_fr2_multijudge_invalidation_reparse_rerender_and_stale_evidence_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            panel_dir = td_p / "panel"
            tr_dir = panel_dir / "transcripts"
            art_dir = panel_dir / "artifacts"
            ren_dir = panel_dir / "renders"
            tr_dir.mkdir(parents=True)
            art_dir.mkdir(parents=True)
            ren_dir.mkdir(parents=True)

            svg1 = _valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"])
            svg2 = svg1.replace('fill="#ffffff"', 'fill="#f1f5f9"')
            self.assertNotEqual(svg1, svg2)

            p_s2d = art_dir / "fig_01_memory_hierarchy__claude__sculta-2d" / "output.svg"
            p_d2 = art_dir / "fig_01_memory_hierarchy__claude__d2" / "output.svg"
            p_raw = art_dir / "fig_01_memory_hierarchy__claude__raw-svg" / "output.svg"
            for p in (p_s2d, p_d2, p_raw):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(svg1, encoding="utf-8")

            png_s2d = ren_dir / "fig_01_memory_hierarchy__claude__sculta-2d.png"
            png_d2 = ren_dir / "fig_01_memory_hierarchy__claude__d2.png"
            png_raw = ren_dir / "fig_01_memory_hierarchy__claude__raw-svg.png"
            render_svg_contact_sheet(p_s2d, png_s2d)
            render_svg_contact_sheet(p_d2, png_d2)
            render_svg_contact_sheet(p_raw, png_raw)
            fhash = _compute_fonts_dir_hash(DEFAULT_BUNDLED_FONTS_DIR)

            runs = []
            for tool, sp, pp in (("sculta-2d", p_s2d, png_s2d), ("raw-svg", p_raw, png_raw), ("d2", p_d2, png_d2)):
                rk = f"fig_01_memory_hierarchy__claude__{tool}"
                rec = {
                    "run_key": rk,
                    "task_id": "fig_01_memory_hierarchy",
                    "pack": "figure",
                    "provider": "claude",
                    "model": "claude-opus-5-5",
                    "tool": tool,
                    "status": "completed",
                    "artifact_path": str(sp),
                    "artifact_sha256": hashlib.sha256(sp.read_bytes()).hexdigest(),
                    "contact_sheet_png": str(pp),
                    "contact_sheet_sha256": hashlib.sha256(pp.read_bytes()).hexdigest(),
                    "render_fonts_hash": fhash,
                    "render_width": 1200,
                    "oracle_passed": True,
                    "degenerate": False,
                    "repair_turns": 1 if tool == "sculta-2d" else 3,
                    "blind_scores": [],
                    "blind_details": [],
                }
                runs.append(rec)
                (tr_dir / f"{rk}.json").write_text(json.dumps(rec), encoding="utf-8")

            m_path = panel_dir / "manifest.json"
            m_path.write_text(
                json.dumps(
                    {
                        "suite": "gate2_2d_25",
                        "suite_path": str(DEFAULT_SUITE_25),
                        "providers": ["claude"],
                        "tasks": [
                            {
                                "id": "fig_01_memory_hierarchy",
                                "pack": "figure",
                                "theme": "clean-light",
                                "prompt": "Memory hierarchy",
                                "required_terms": ["Registers", "L1 Cache", "DRAM", "NVMe"],
                                "min_font_px": 9.0,
                                "oracle_opts": {},
                                "dxf_checks": None,
                                "assets": [],
                            }
                        ],
                        "runs": runs,
                    }
                ),
                encoding="utf-8",
            )

            def _mk_verdict(jprov: str, jmodel: str, score: float) -> dict:
                return {
                    "dry_run": False,
                    "judge_provider": jprov,
                    "judge_model": jmodel,
                    "verdict": {
                        "candidates": {
                            lbl: {
                                "legibility_and_contrast": score,
                                "routing_and_spacing": score,
                                "hierarchy_and_labels": score,
                                "defect_free_polish": score,
                                "overall": score,
                                "notes": "ok",
                            }
                            for lbl in ("A", "B", "C")
                        },
                        "ranking": ["A", "B", "C"],
                    },
                }

            # 1. Judge with codex + agy -> both recorded with package_evidence_sha256
            with mock.patch(
                "runners.gate2_agent_panel.run_gate2_blind_judge",
                side_effect=lambda **kw: _mk_verdict(kw["judge_provider"], kw["judge_model"], 4.5 if kw["judge_provider"] == "agy" else 4.0),
            ):
                r1 = run_judge_phase(manifest_path=m_path, judges=["codex", "agy"])
            self.assertEqual(r1["judgements_recorded"], 2)
            m1 = json.loads(m_path.read_text(encoding="utf-8"))
            self.assertTrue(all(len(r["blind_details"]) == 2 and all(d.get("package_evidence_sha256") for d in r["blind_details"]) for r in m1["runs"]))

            # 2. Mutate one PNG + run ONLY --judges codex (failing) -> agy MUST also be purged!
            _write_solid_png(png_s2d, (12, 34, 56))
            with mock.patch("runners.gate2_agent_panel.run_gate2_blind_judge", side_effect=RuntimeError("codex down")):
                r2 = run_judge_phase(manifest_path=m_path, judges=["codex"])
            self.assertEqual(r2["errors"], 1)
            m2 = json.loads(m_path.read_text(encoding="utf-8"))
            for r in m2["runs"]:
                self.assertEqual(r["blind_scores"], [])
                self.assertEqual(r["blind_details"], [])
                tr = json.loads((tr_dir / f"{r['run_key']}.json").read_text(encoding="utf-8"))
                self.assertEqual(tr["blind_scores"], [])
                self.assertEqual(tr["blind_details"], [])
            br2 = json.loads((panel_dir / "blind" / "private" / "blind_results.json").read_text(encoding="utf-8"))
            for pentry in br2["packages"].values():
                self.assertEqual(pentry.get("judges", {}), {})

            # 3. Re-judge cleanly, then verify stale package_evidence_sha256 rejected by aggregate_agent_panel
            sys_p = td_p / "sys.json"
            sys_p.write_text(json.dumps(_full_systems_report_dict()), encoding="utf-8")
            with mock.patch(
                "runners.gate2_agent_panel.run_gate2_blind_judge",
                side_effect=lambda **kw: _mk_verdict(kw["judge_provider"], kw["judge_model"], 4.5),
            ):
                run_judge_phase(manifest_path=m_path, judges=["codex"])
            # Tamper stored package_evidence_sha256 in one transcript
            s2d_tr_p = tr_dir / "fig_01_memory_hierarchy__claude__sculta-2d.json"
            s2d_tr = json.loads(s2d_tr_p.read_text(encoding="utf-8"))
            s2d_tr["blind_details"][0]["package_evidence_sha256"] = "0" * 64
            s2d_tr_p.write_text(json.dumps(s2d_tr), encoding="utf-8")
            st_rep = aggregate_agent_panel(DEFAULT_SUITE_25, tr_dir, manifest_path=m_path, systems_report_path=sys_p)
            self.assertEqual(st_rep["criteria_status"]["blind_vs_d2_figures"], "insufficient_data")
            self.assertEqual(st_rep["criteria_status"]["evidence_integrity"], "insufficient_data")
            self.assertEqual(st_rep["gate_status"], "INSUFFICIENT_DATA")

            # 4. In-place SVG fill change + reparse re-renders fresh PNG & purges ALL judges!
            old_png_bytes = png_s2d.read_bytes()
            p_s2d.write_text(svg2, encoding="utf-8")
            rep_res = reparse_panel_entries(m_path)
            self.assertGreaterEqual(rep_res["rerendered_sheets"], 1)
            self.assertNotEqual(png_s2d.read_bytes(), old_png_bytes)
            m4 = json.loads(m_path.read_text(encoding="utf-8"))
            for r in m4["runs"]:
                self.assertEqual(r["blind_scores"], [])
                self.assertEqual(r["blind_details"], [])
            s2d_m4 = next(r for r in m4["runs"] if r["tool"] == "sculta-2d")
            self.assertEqual(s2d_m4["artifact_sha256"], hashlib.sha256(svg2.encode("utf-8")).hexdigest())
            self.assertEqual(s2d_m4["contact_sheet_sha256"], hashlib.sha256(png_s2d.read_bytes()).hexdigest())

    def test_fr2_exact_fraction_repair_thresholds_and_systems_consistency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            sys_good = td_p / "sys_good.json"
            sys_good.write_text(json.dumps(_full_systems_report_dict()), encoding="utf-8")

            def _mk_recs(s2d_total: int, raw_total: int, n_runs: int) -> list[dict]:
                recs = []
                for i in range(n_runs):
                    recs.append(
                        {
                            "task_id": "fig_01_memory_hierarchy",
                            "pack": "figure",
                            "provider": "claude",
                            "tool": "sculta-2d",
                            "status": "completed",
                            "oracle_passed": True,
                            "degenerate": False,
                            "repair_turns": s2d_total if i == 0 else 0,
                            "blind_scores": [4.5],
                        }
                    )
                    recs.append(
                        {
                            "task_id": "fig_01_memory_hierarchy",
                            "pack": "figure",
                            "provider": "claude",
                            "tool": "raw-svg",
                            "status": "completed",
                            "oracle_passed": True,
                            "degenerate": False,
                            "repair_turns": raw_total if i == 0 else 0,
                            "blind_scores": [3.5],
                        }
                    )
                recs.append(
                    {
                        "task_id": "fig_01_memory_hierarchy",
                        "pack": "figure",
                        "provider": "claude",
                        "tool": "d2",
                        "status": "completed",
                        "oracle_passed": True,
                        "degenerate": False,
                        "repair_turns": 1,
                        "blind_scores": [4.0],
                    }
                )
                return recs

            def _score_recs(name: str, recs: list[dict], sys_file: Path) -> dict:
                d = td_p / name
                d.mkdir(parents=True)
                for idx, r in enumerate(recs):
                    (d / f"r{idx}.json").write_text(json.dumps(r), encoding="utf-8")
                return aggregate_agent_panel(DEFAULT_SUITE_25, d, verify_artifacts=False, systems_report_path=sys_file)

            # Exact Fraction thresholds: 7 vs 21 over 15 -> GO; 14 vs 21 over 15 -> ITERATE
            self.assertEqual(
                _score_recs("frac_3", _mk_recs(7, 21, 15), sys_good)["criteria_status"]["repair_turns_vs_raw_svg"],
                "GO",
            )
            self.assertEqual(
                _score_recs("frac_15", _mk_recs(14, 21, 15), sys_good)["criteria_status"]["repair_turns_vs_raw_svg"],
                "ITERATE",
            )
            # Just below thresholds: 2.995 -> ITERATE, 1.499 -> KILL_OR_PIVOT
            self.assertEqual(
                _score_recs("b_2995", _mk_recs(200, 599, 1), sys_good)["criteria_status"]["repair_turns_vs_raw_svg"],
                "ITERATE",
            )
            self.assertEqual(
                _score_recs("b_1499", _mk_recs(1000, 1499, 1), sys_good)["criteria_status"]["repair_turns_vs_raw_svg"],
                "KILL_OR_PIVOT",
            )

            # Systems report consistency checks
            recs_ok = _mk_recs(1, 3, 1)
            bad_sys_cases = {
                "truncated_tasks_5": _full_systems_report_dict(task_slice=5),
                "wrong_suite": _full_systems_report_dict(suite="gate2_2d_smoke"),
                "applicable_5": _full_systems_report_dict(tasks_applicable=5),
                "tasks_total_10": _full_systems_report_dict(tasks_total=10),
                "mismatch_summary_tasks": None,
            }
            mismatched = _full_systems_report_dict(oracle_ok_count=25)
            mismatched["tasks"][0]["sculta_2d"]["oracle_ok"] = False
            bad_sys_cases["mismatch_summary_tasks"] = mismatched

            for label, payload in bad_sys_cases.items():
                with self.subTest(sys_case=label):
                    sp = td_p / f"sys_{label}.json"
                    sp.write_text(json.dumps(payload), encoding="utf-8")
                    rep = _score_recs(f"s_{label}", recs_ok, sp)
                    self.assertEqual(rep["criteria_status"]["systems_structural"], "insufficient_data")

            # 24/25 consistent systems report -> ITERATE (stricter than live-panel < 5%)
            sys_24 = td_p / "sys_24.json"
            sys_24.write_text(json.dumps(_full_systems_report_dict(oracle_ok_count=24)), encoding="utf-8")
            self.assertEqual(
                _score_recs("s_24", recs_ok, sys_24)["criteria_status"]["systems_structural"],
                "ITERATE",
            )
            # 25/25 consistent systems report -> GO
            self.assertEqual(
                _score_recs("s_25", recs_ok, sys_good)["criteria_status"]["systems_structural"],
                "GO",
            )

    def _build_certified_fig_panel(
        self,
        td_p: Path,
        name: str,
        *,
        providers: list[str] | None = None,
        raw_repairs_by_prov: dict[str, int] | None = None,
        s2d_score: float = 4.5,
        d2_score: float = 3.0,
        raw_score: float | None = 3.0,
    ) -> tuple[Path, Path, Path, Path]:
        provs = list(providers or ["claude"])
        raw_reps = raw_repairs_by_prov or {p: 3 for p in provs}
        panel_dir = td_p / name
        tr_dir = panel_dir / "transcripts"
        art_dir = panel_dir / "artifacts"
        ren_dir = panel_dir / "renders"
        tr_dir.mkdir(parents=True)
        art_dir.mkdir(parents=True)
        ren_dir.mkdir(parents=True)

        fig_svg = _valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"])
        fhash = _compute_fonts_dir_hash(DEFAULT_BUNDLED_FONTS_DIR)
        sys_p = td_p / f"{name}_sys.json"
        sys_p.write_text(json.dumps(_full_systems_report_dict()), encoding="utf-8")

        runs = []
        for p_idx, prov in enumerate(provs):
            png_shas: dict[str, str] = {}
            prov_runs = []
            for t_idx, tool in enumerate(("sculta-2d", "raw-svg", "d2")):
                rk = f"fig_01_memory_hierarchy__{prov}__{tool}"
                sp = art_dir / rk / "output.svg"
                sp.parent.mkdir(parents=True, exist_ok=True)
                sp.write_text(fig_svg, encoding="utf-8")
                pp = ren_dir / f"{rk}.png"
                _write_solid_png(pp, (80 + p_idx * 25, 100 + t_idx * 30, 140))
                png_shas[tool] = hashlib.sha256(pp.read_bytes()).hexdigest()
                rep = 1 if tool == "sculta-2d" else (raw_reps[prov] if tool == "raw-svg" else 2)
                score = s2d_score if tool == "sculta-2d" else (d2_score if tool == "d2" else raw_score)
                prov_runs.append(
                    {
                        "run_key": rk,
                        "task_id": "fig_01_memory_hierarchy",
                        "pack": "figure",
                        "provider": prov,
                        "model": f"{prov}-model",
                        "tool": tool,
                        "status": "completed",
                        "completion_tokens": 500,
                        "turns": rep + 1,
                        "repair_turns": rep,
                        "cost_usd": 0.02,
                        "artifact_path": str(sp),
                        "artifact_sha256": hashlib.sha256(sp.read_bytes()).hexdigest(),
                        "contact_sheet_png": str(pp),
                        "contact_sheet_sha256": png_shas[tool],
                        "render_fonts_hash": fhash,
                        "render_width": 1200,
                        "oracle_passed": True,
                        "degenerate": False,
                        "guardrail_errors": [],
                        "sandbox_guardrail_errors": [],
                        "blind_scores": [score] if score is not None else [],
                        "blind_details": [],
                    }
                )
            pkg_ev_sha = _compute_package_evidence_sha256(png_shas)
            for rec in prov_runs:
                if rec["blind_scores"]:
                    rec["blind_details"] = [
                        {
                            "judge_provider": "codex" if prov != "codex" else "agy",
                            "overall": rec["blind_scores"][0],
                            "package_evidence_sha256": pkg_ev_sha,
                        }
                    ]
                runs.append(rec)
                (tr_dir / f"{rec['run_key']}.json").write_text(json.dumps(rec), encoding="utf-8")

        m_path = panel_dir / "manifest.json"
        m_path.write_text(
            json.dumps(
                {
                    "suite": "gate2_2d_25",
                    "suite_path": str(DEFAULT_SUITE_25),
                    "providers": provs,
                    "tasks": [{"id": "fig_01_memory_hierarchy", "pack": "figure"}],
                    "runs": runs,
                }
            ),
            encoding="utf-8",
        )
        return panel_dir, m_path, tr_dir, sys_p

    def test_fr3_reparse_preserves_sandbox_guardrail_violations(self) -> None:
        from runners.gate2_agent_panel import _validate_transcript_record

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td).resolve()
            ref_svg = _valid_svg(["Registers", "L1 Cache", "DRAM", "NVMe"])
            fixture_svg = td_p / "fixtures" / "raw_svg" / "fig_01_memory_hierarchy.svg"
            fixture_svg.parent.mkdir(parents=True)
            fixture_svg.write_text(ref_svg, encoding="utf-8")

            for case_name, extra_action, expect_substr in (
                (
                    "side_symlink",
                    f"os.symlink({str(fixture_svg)!r}, 'notes.svg')",
                    "rejected symlink in sandbox: notes.svg",
                ),
                (
                    "hardlink_pair",
                    "open('a.txt', 'w').write('x')\nos.link('a.txt', 'b.txt')",
                    "hardlink(nlink=2)",
                ),
            ):
                with self.subTest(case=case_name):
                    panel_dir = td_p / f"panel_{case_name}"
                    work_root = td_p / f"wr_{case_name}"
                    stub_bin = td_p / f"bin_{case_name}"
                    panel_dir.mkdir(parents=True)
                    work_root.mkdir(parents=True)
                    stub_bin.mkdir()
                    fake_resvg = stub_bin / "fake-resvg"
                    fake_resvg.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                    fake_resvg.chmod(0o755)
                    standin = stub_bin / "claude"
                    standin.write_text(
                        "#!/usr/bin/env python3\n"
                        "import json, os\n"
                        f"open('output.svg', 'w').write({ref_svg!r})\n"
                        f"{extra_action}\n"
                        'print(json.dumps({"type":"result","num_turns":1,"is_error":False}))\n',
                        encoding="utf-8",
                    )
                    standin.chmod(0o755)

                    m_path = panel_dir / "manifest.json"
                    manifest = build_panel_manifest(
                        suite_path=DEFAULT_SUITE_25,
                        subset="full-25",
                        explicit_tasks=["fig_01_memory_hierarchy"],
                        providers=["claude"],
                        tier="fast",
                    )
                    m_path.write_text(json.dumps(manifest), encoding="utf-8")
                    orig_path = os.environ.get("PATH", "")
                    with (
                        mock.patch(
                            "runners.gate2_agent_panel.ensure_path_env",
                            return_value={**os.environ, "PATH": f"{stub_bin}{os.pathsep}{orig_path}"},
                        ),
                        mock.patch(
                            "runners.gate2_agent_panel.render_svg_contact_sheet",
                            side_effect=lambda svg, out, **kw: (
                                _write_solid_png(out),
                                {
                                    "ok": True,
                                    "png_path": str(out),
                                    "render_backend": "resvg",
                                    "render_fonts_hash": _compute_fonts_dir_hash(DEFAULT_BUNDLED_FONTS_DIR),
                                    "render_width": 1200,
                                },
                            )[1],
                        ),
                    ):
                        run_panel_entries(
                            manifest_path=m_path,
                            tools=["raw-svg"],
                            work_root=work_root,
                            resvg_bin=fake_resvg,
                        )
                        m_run = json.loads(m_path.read_text(encoding="utf-8"))
                        r_run = next(r for r in m_run["runs"] if r["tool"] == "raw-svg")
                        rk = r_run["run_key"]
                        self.assertEqual(r_run["status"], "completed")
                        self.assertTrue(r_run["degenerate"])
                        self.assertFalse(r_run["oracle_passed"])
                        self.assertTrue(any(expect_substr in e for e in r_run["guardrail_errors"]))
                        self.assertTrue(any(expect_substr in e for e in r_run["sandbox_guardrail_errors"]))
                        sg_file = panel_dir / "logs" / rk / "sandbox_guardrails.json"
                        self.assertTrue(sg_file.is_file())

                        # Reparse MUST preserve degenerate=True, oracle_passed=False, and violations in BOTH stores.
                        reparse_panel_entries(m_path, resvg_bin=fake_resvg)
                        m_rep = json.loads(m_path.read_text(encoding="utf-8"))
                        r_rep = next(r for r in m_rep["runs"] if r["tool"] == "raw-svg")
                        tr_rep = json.loads((panel_dir / "transcripts" / f"{rk}.json").read_text(encoding="utf-8"))
                        for store in (r_rep, tr_rep):
                            self.assertTrue(store["degenerate"])
                            self.assertFalse(store["oracle_passed"])
                            self.assertTrue(any(expect_substr in e for e in store["guardrail_errors"]))
                            self.assertTrue(any(expect_substr in e for e in store["sandbox_guardrail_errors"]))

                        # Clearing rec['sandbox_guardrail_errors'] still recovers from sandbox_guardrails.json on reparse.
                        r_rep["sandbox_guardrail_errors"] = []
                        m_path.write_text(json.dumps(m_rep), encoding="utf-8")
                        reparse_panel_entries(m_path, resvg_bin=fake_resvg)
                        m_recov = json.loads(m_path.read_text(encoding="utf-8"))
                        r_recov = next(r for r in m_recov["runs"] if r["tool"] == "raw-svg")
                        self.assertTrue(r_recov["degenerate"])
                        self.assertFalse(r_recov["oracle_passed"])
                        self.assertTrue(any(expect_substr in e for e in r_recov["guardrail_errors"]))

                        # Clean rerun overwrites sandbox_guardrail_errors and removes stale sandbox_guardrails.json.
                        standin.write_text(
                            "#!/usr/bin/env python3\n"
                            "import json\n"
                            f"open('output.svg', 'w').write({ref_svg!r})\n"
                            'print(json.dumps({"type":"result","num_turns":1,"is_error":False}))\n',
                            encoding="utf-8",
                        )
                        standin.chmod(0o755)
                        run_panel_entries(
                            manifest_path=m_path,
                            tools=["raw-svg"],
                            work_root=work_root,
                            resvg_bin=fake_resvg,
                            force=True,
                        )
                        m_clean = json.loads(m_path.read_text(encoding="utf-8"))
                        r_clean = next(r for r in m_clean["runs"] if r["tool"] == "raw-svg")
                        self.assertFalse(r_clean["degenerate"])
                        self.assertTrue(r_clean["oracle_passed"])
                        self.assertEqual(r_clean["sandbox_guardrail_errors"], [])
                        self.assertFalse(sg_file.exists())

                        # In-artifact symlink placed after run is caught by reparse's lstat scan.
                        (panel_dir / "artifacts" / rk / "injected_link.svg").symlink_to(fixture_svg)
                        reparse_panel_entries(m_path, resvg_bin=fake_resvg)
                        m_inj = json.loads(m_path.read_text(encoding="utf-8"))
                        r_inj = next(r for r in m_inj["runs"] if r["tool"] == "raw-svg")
                        self.assertTrue(r_inj["degenerate"])
                        self.assertFalse(r_inj["oracle_passed"])
                        self.assertTrue(any("injected_link.svg" in e for e in r_inj["guardrail_errors"]))

            # _validate_transcript_record rejects non-list or non-str sandbox_guardrail_errors
            tasks_map = {"fig_01_memory_hierarchy": {"id": "fig_01_memory_hierarchy", "pack": "figure"}}
            base_rec = {
                "task_id": "fig_01_memory_hierarchy",
                "tool": "raw-svg",
                "provider": "claude",
                "status": "completed",
            }
            for bad_sge in ("oops", [123], None):
                with self.assertRaises(ValueError):
                    _validate_transcript_record(dict(base_rec, sandbox_guardrail_errors=bad_sge), tasks_map, "bad.json")

    def test_fr3_failed_status_disqualifies_execution_reliability(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # Control: all 3 providers, raw-svg repairs = 1, 3, 3 (mean 7/3 < 3.0) -> ITERATE, exit 0
            _, m_path, tr_dir, sys_p = self._build_certified_fig_panel(
                td_p,
                "ctrl_133",
                providers=["claude", "codex", "agy"],
                raw_repairs_by_prov={"claude": 1, "codex": 3, "agy": 3},
                s2d_score=4.5,
                d2_score=3.0,
            )
            out_ok = td_p / "out_ok.json"
            rc_ok = gate2_main(
                ["score", "--manifest", str(m_path), "--systems-report", str(sys_p), "--out", str(out_ok)]
            )
            self.assertEqual(rc_ok, 0)
            rep_ok = json.loads(out_ok.read_text(encoding="utf-8"))
            self.assertEqual(rep_ok["gate_status"], "ITERATE")
            self.assertEqual(rep_ok["criteria_status"]["execution_reliability"], "GO")
            self.assertIs(rep_ok["certification_eligible"], True)

            # Flip first raw-svg row to status="failed" + error="exit=1" in BOTH manifest & transcript
            # while retaining its valid SVG -> MUST be INSUFFICIENT_DATA, ineligible, exit 3 (NOT GO!).
            m_data = json.loads(m_path.read_text(encoding="utf-8"))
            target_rk = "fig_01_memory_hierarchy__claude__raw-svg"
            for r in m_data["runs"]:
                if r["run_key"] == target_rk:
                    r["status"] = "failed"
                    r["error"] = "exit=1"
            m_path.write_text(json.dumps(m_data), encoding="utf-8")
            tr_p = tr_dir / f"{target_rk}.json"
            tr_d = json.loads(tr_p.read_text(encoding="utf-8"))
            tr_d["status"] = "failed"
            tr_d["error"] = "exit=1"
            tr_p.write_text(json.dumps(tr_d), encoding="utf-8")

            out_fail = td_p / "out_fail.json"
            rc_fail = gate2_main(
                ["score", "--manifest", str(m_path), "--systems-report", str(sys_p), "--out", str(out_fail)]
            )
            self.assertEqual(rc_fail, 3)
            rep_fail = json.loads(out_fail.read_text(encoding="utf-8"))
            self.assertEqual(rep_fail["gate_status"], "INSUFFICIENT_DATA")
            self.assertIs(rep_fail["certification_eligible"], False)
            self.assertEqual(rep_fail["criteria_status"]["execution_reliability"], "insufficient_data")

            # Manifest-only status="failed" on any tool also disqualifies
            for tool_name in ("sculta-2d", "raw-svg", "d2"):
                _, mp2, tr2, sp2 = self._build_certified_fig_panel(td_p, f"mf_fail_{tool_name}")
                md2 = json.loads(mp2.read_text(encoding="utf-8"))
                for r in md2["runs"]:
                    if r["tool"] == tool_name:
                        r["status"] = "failed"
                        r["error"] = "exit=1"
                mp2.write_text(json.dumps(md2), encoding="utf-8")
                rep2 = aggregate_agent_panel(DEFAULT_SUITE_25, tr2, manifest_path=mp2, systems_report_path=sp2)
                self.assertEqual(rep2["criteria_status"]["execution_reliability"], "insufficient_data")
                self.assertEqual(rep2["gate_status"], "INSUFFICIENT_DATA")
                self.assertIs(rep2["certification_eligible"], False)

            # Ordinary status="completed" oracle miss stays a structural defect (NOT execution failure)
            _, mp3, tr3, sp3 = self._build_certified_fig_panel(td_p, "completed_miss")
            miss_rk = "fig_01_memory_hierarchy__claude__sculta-2d"
            miss_tr_p = tr3 / f"{miss_rk}.json"
            miss_tr = json.loads(miss_tr_p.read_text(encoding="utf-8"))
            miss_tr["artifact_path"] = ""
            miss_tr["artifact_sha256"] = ""
            miss_tr["oracle_passed"] = False
            miss_tr_p.write_text(json.dumps(miss_tr), encoding="utf-8")
            rep3 = aggregate_agent_panel(DEFAULT_SUITE_25, tr3, manifest_path=mp3, systems_report_path=sp3)
            self.assertEqual(rep3["criteria_status"]["execution_reliability"], "GO")
            self.assertEqual(rep3["tools"]["sculta-2d"]["verified_passes"], 0)

    def test_fr3_systems_report_full_consistency_matrix(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            _, m_path, tr_dir, _ = self._build_certified_fig_panel(td_p, "sys_panel")

            def _score_sys(label: str, payload: dict) -> tuple[dict, int]:
                sp = td_p / f"sys_{label}.json"
                sp.write_text(json.dumps(payload), encoding="utf-8")
                out_p = td_p / f"score_{label}.json"
                rc = gate2_main(
                    ["score", "--manifest", str(m_path), "--systems-report", str(sp), "--out", str(out_p)]
                )
                return json.loads(out_p.read_text(encoding="utf-8")), rc

            # Row 1: None (valid 25/25) -> GO, exit 0
            r_go, rc_go = _score_sys("valid_25", _full_systems_report_dict())
            self.assertEqual(rc_go, 0)
            self.assertEqual(r_go["gate_status"], "GO")
            self.assertEqual(r_go["criteria_status"]["systems_structural"], "GO")

            # Row 4: Consistent 24/25 (96%, matching pack count) -> ITERATE, exit 0
            r_24, rc_24 = _score_sys("consistent_24", _full_systems_report_dict(oracle_ok_count=24))
            self.assertEqual(rc_24, 0)
            self.assertEqual(r_24["gate_status"], "ITERATE")
            self.assertEqual(r_24["criteria_status"]["systems_structural"], "ITERATE")

            # Contradictory/incomplete mutations -> ALL MUST return INSUFFICIENT_DATA, exit 3
            mut_fig_sidecar = _full_systems_report_dict()
            mut_fig_sidecar["summary"]["by_pack"]["figure"]["sculta_2d_sidecar_ok"] -= 1

            mut_cad_dxf_pack = _full_systems_report_dict()
            mut_cad_dxf_pack["summary"]["by_pack"]["cad2d"]["sculta_2d_dxf_ok"] -= 1

            mut_task_oracle = _full_systems_report_dict()
            mut_task_oracle["tasks"][0]["sculta_2d"]["oracle_ok"] = False

            mut_task_sidecar = _full_systems_report_dict()
            mut_task_sidecar["tasks"][0]["sculta_2d"]["sidecar_ok"] = False

            mut_task_internal = _full_systems_report_dict()
            mut_task_internal["tasks"][0]["sculta_2d"]["internal_ok"] = False

            mut_task_dxf = _full_systems_report_dict()
            for t in mut_task_dxf["tasks"]:
                if t["pack"] == "cad2d":
                    t["sculta_2d"]["dxf_oracle_ok"] = False
                    break

            mut_foreign_id = _full_systems_report_dict()
            mut_foreign_id["tasks"][0]["id"] = "totally_unrelated_unique_id"

            mut_bad_dxf_app = _full_systems_report_dict()
            mut_bad_dxf_app["tasks"][0]["sculta_2d"]["dxf_applicable"] = True

            mut_missing_rate = _full_systems_report_dict()
            del mut_missing_rate["summary"]["sculta_2d"]["oracle_pass_rate_pct"]

            bad_cases = {
                "five_tasks": _full_systems_report_dict(task_slice=5),
                "five_applicable": _full_systems_report_dict(tasks_applicable=5),
                "wrong_suite": _full_systems_report_dict(suite="gate2_2d_smoke"),
                "dec_fig_tasks": (lambda d: (d["summary"]["by_pack"]["figure"].__setitem__("tasks", 5), d)[1])(_full_systems_report_dict()),
                "dec_fig_oracle": (lambda d: (d["summary"]["by_pack"]["figure"].__setitem__("sculta_2d_oracle_ok", 5), d)[1])(_full_systems_report_dict()),
                "flip_task_oracle": mut_task_oracle,
                "dec_fig_sidecar_pack": mut_fig_sidecar,
                "dec_cad_dxf_pack": mut_cad_dxf_pack,
                "flip_task_sidecar": mut_task_sidecar,
                "flip_task_internal": mut_task_internal,
                "flip_task_cad_dxf": mut_task_dxf,
                "foreign_id": mut_foreign_id,
                "missing_by_pack": _full_systems_report_dict(include_by_pack=False),
                "bad_dxf_applicable": mut_bad_dxf_app,
                "missing_oracle_rate_pct": mut_missing_rate,
            }
            for label, payload in bad_cases.items():
                with self.subTest(mutation=label):
                    rep, rc = _score_sys(label, payload)
                    self.assertEqual(rc, 3, msg=f"{label}: expected rc=3, got {rc}")
                    self.assertEqual(rep["gate_status"], "INSUFFICIENT_DATA")
                    self.assertEqual(rep["criteria_status"]["systems_structural"], "insufficient_data")
                    self.assertIs(rep["certification_eligible"], False)

    def test_fr3_stale_raw_svg_blind_digest_rejected_before_summary(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            # Passing control: all 3 arms scored with valid package_evidence_sha256
            _, m_path, tr_dir, sys_p = self._build_certified_fig_panel(
                td_p, "ctrl_raw_blind", s2d_score=4.6, d2_score=4.1, raw_score=3.8
            )
            r_ctrl = aggregate_agent_panel(DEFAULT_SUITE_25, tr_dir, manifest_path=m_path, systems_report_path=sys_p)
            self.assertEqual(r_ctrl["gate_status"], "GO")
            self.assertEqual(r_ctrl["tools"]["raw-svg"]["mean_blind_score"], 3.8)
            self.assertEqual(r_ctrl["criteria_status"]["evidence_integrity"], "GO")

            # (a) Transcript-only stale digest on raw-svg -> INSUFFICIENT_DATA, exit 3, stale score excluded!
            raw_rk = "fig_01_memory_hierarchy__claude__raw-svg"
            raw_tr_p = tr_dir / f"{raw_rk}.json"
            raw_tr = json.loads(raw_tr_p.read_text(encoding="utf-8"))
            raw_tr["blind_details"][0]["package_evidence_sha256"] = "0" * 64
            raw_tr_p.write_text(json.dumps(raw_tr), encoding="utf-8")

            out_tr = td_p / "stale_tr.json"
            rc_tr = gate2_main(
                ["score", "--manifest", str(m_path), "--systems-report", str(sys_p), "--out", str(out_tr)]
            )
            self.assertEqual(rc_tr, 3)
            rep_tr = json.loads(out_tr.read_text(encoding="utf-8"))
            self.assertEqual(rep_tr["gate_status"], "INSUFFICIENT_DATA")
            self.assertIs(rep_tr["certification_eligible"], False)
            self.assertEqual(rep_tr["criteria_status"]["evidence_integrity"], "insufficient_data")
            self.assertTrue(any(raw_rk in m for m in rep_tr["evidence_mismatches"]))
            self.assertIsNone(rep_tr["tools"]["raw-svg"]["mean_blind_score"])

            # (b) Both manifest AND transcript stale digest on raw-svg -> same result
            m_data = json.loads(m_path.read_text(encoding="utf-8"))
            for r in m_data["runs"]:
                if r["run_key"] == raw_rk:
                    r["blind_details"][0]["package_evidence_sha256"] = "0" * 64
            m_path.write_text(json.dumps(m_data), encoding="utf-8")
            out_both = td_p / "stale_both.json"
            rc_both = gate2_main(
                ["score", "--manifest", str(m_path), "--systems-report", str(sys_p), "--out", str(out_both)]
            )
            self.assertEqual(rc_both, 3)
            rep_both = json.loads(out_both.read_text(encoding="utf-8"))
            self.assertEqual(rep_both["gate_status"], "INSUFFICIENT_DATA")
            self.assertIs(rep_both["certification_eligible"], False)
            self.assertEqual(rep_both["criteria_status"]["evidence_integrity"], "insufficient_data")
            self.assertTrue(any(raw_rk in m for m in rep_both["evidence_mismatches"]))
            self.assertIsNone(rep_both["tools"]["raw-svg"]["mean_blind_score"])

            # (c) Optional raw-svg arm with NO blind votes at all still passes GO cleanly
            _, m_opt, tr_opt, sys_opt = self._build_certified_fig_panel(
                td_p, "ctrl_raw_novote", s2d_score=4.6, d2_score=4.1, raw_score=None
            )
            out_opt = td_p / "opt_novote.json"
            rc_opt = gate2_main(
                ["score", "--manifest", str(m_opt), "--systems-report", str(sys_opt), "--out", str(out_opt)]
            )
            self.assertEqual(rc_opt, 0)
            rep_opt = json.loads(out_opt.read_text(encoding="utf-8"))
            self.assertEqual(rep_opt["gate_status"], "GO")
            self.assertIsNone(rep_opt["tools"]["raw-svg"]["mean_blind_score"])
