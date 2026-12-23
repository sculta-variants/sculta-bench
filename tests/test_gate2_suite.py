from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import math
import os
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib
from collections import Counter
from pathlib import Path
from unittest import mock

from runners.gate2_bench import (
    _grade_trial_artifacts,
    _validate_task_oracle_options,
    collect_tool_versions,
    compute_summary,
    count_lexical_tokens,
    estimate_tokens,
    main as gate2_bench_main,
    percentile,
    run_timed_rss,
    verify_sidecar,
)

ROOT = Path(__file__).resolve().parent.parent
SUITE_25_PATH = ROOT / "suites" / "gate2_2d_25.json"
SMOKE_5_PATH = ROOT / "suites" / "gate2_2d_smoke.json"
BUILD_FIXTURES_PATH = ROOT / "fixtures" / "gate2" / "build_fixtures.py"

EXPECTED_IDS = [
    # figure (6)
    "fig_01_memory_hierarchy",
    "fig_02_fsm_protocol",
    "fig_03_optical_ray_path",
    "fig_04_neural_transformer_block",
    "fig_05_free_body_diagram",
    "fig_06_signal_dsp_chain",
    # arch (6)
    "arch_01_multiregion_vpc",
    "arch_02_event_ingestion_pipeline",
    "arch_03_zero_trust_auth",
    "arch_04_microservice_mesh",
    "arch_05_cicd_supply_chain",
    "arch_06_multi_tenant_saas",
    # plan (5)
    "plan_01_two_bed_apartment",
    "plan_02_maker_workshop_egress",
    "plan_03_server_room_aisles",
    "plan_04_conference_booth",
    "plan_05_wet_lab_suite",
    # cad2d (4)
    "cad_01_mounting_bracket",
    "cad_02_enclosure_panel_cutouts",
    "cad_03_exploded_3d_proj",
    "cad_04_flange_bolt_circle",
    # wire (4)
    "wire_01_saas_onboarding_modal",
    "wire_02_settings_split_pane",
    "wire_03_mobile_checkout",
    "wire_04_observability_dashboard",
]

EXPECTED_SMOKE_IDS = [
    "fig_01_memory_hierarchy",
    "arch_01_multiregion_vpc",
    "plan_01_two_bed_apartment",
    "cad_01_mounting_bracket",
    "wire_03_mobile_checkout",
]

FORBIDDEN_PROMPT_LEAKS = ("sculta-pipe", "sculta-2d", "import_proj", "pack(")
_TERM_BOUNDARY_CHAR_RE = re.compile(r"[A-Za-z0-9_.]")


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _term_matches_corpus(term: str, corpus_norm: str) -> bool:
    term_norm = _normalize_text(term)
    if not term_norm:
        return True
    prefix = r"(?<![A-Za-z0-9_.])" if _TERM_BOUNDARY_CHAR_RE.match(term_norm[0]) else ""
    suffix = r"(?![A-Za-z0-9_.])" if _TERM_BOUNDARY_CHAR_RE.match(term_norm[-1]) else ""
    return re.search(f"{prefix}{re.escape(term_norm)}{suffix}", corpus_norm) is not None


def _make_1x1_png_bytes() -> bytes:
    def _chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\xff\xff")
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def _make_sidecar_dict(
    artifact_name: str,
    fmt: str,
    source_sha256: str,
    *,
    tool: str = "sculta-2d",
    version: str = "0.1.0",
    units: str = "px",
    bounds: dict[str, object] | None = None,
) -> dict[str, object]:
    bval = {"width": 600.0, "height": 400.0} if bounds is None else bounds
    return {
        "schema_version": "1.0",
        "producer": {
            "tool": tool,
            "version": version,
            "source_sha256": source_sha256,
        },
        "artifact_path": artifact_name,
        "format": fmt,
        "units": units,
        "bounds": bval,
        "semantic_anchors": {},
        "palette_tokens": {},
        "safe_zones": [],
        "timing_cues": [],
        "keepouts_3d": [],
    }


def _make_minimal_passing_svg(label: str) -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="600" height="400" viewBox="0 0 600 400">\n'
        '  <rect x="0" y="0" width="600" height="400" fill="#ffffff"/>\n'
        '  <rect x="120" y="120" width="360" height="160" fill="#f8fafc" stroke="#0f172a" stroke-width="2"/>\n'
        f'  <text x="300" y="206" text-anchor="middle" font-family="IBM Plex Sans" font-size="20" fill="#0f172a">{label}</text>\n'
        "</svg>\n"
    )


def _write_stub_sculta_bin(path: Path) -> None:
    script = f"""#!{sys.executable}
import base64
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

CFG = json.loads(Path(os.environ["GATE2_STUB_CONFIG"]).read_text(encoding="utf-8"))
PNG_BYTES = base64.b64decode(CFG["png_b64"])
SVG_TEXT = CFG["svg_text"]
DXF_TEMPLATE = CFG.get("dxf_template")
DXF_WRONG_TEMPLATE = CFG.get("dxf_wrong_template")
MODE = CFG.get("mode", "ok")
BAD_SC_PHASE = CFG.get("sidecar_bad_phase")
BAD_SC_EXT = CFG.get("sidecar_bad_ext")
BAD_SC_BOUNDS = CFG.get("sidecar_bad_bounds")

def write_outputs(out_paths, source_sha256, *, write_sidecar=True, marker_label=None, wrong_dxf=False, phase=None, run_idx=None):
    svg = SVG_TEXT if marker_label is None else SVG_TEXT.replace("ALPHA_LABEL", marker_label)
    dxf_src = DXF_WRONG_TEMPLATE if (wrong_dxf and DXF_WRONG_TEMPLATE) else DXF_TEMPLATE
    for out_str in out_paths:
        p = Path(out_str)
        ext = p.suffix.lstrip(".").lower()
        if ext == "svg":
            p.write_text(svg, encoding="utf-8")
        elif ext == "png":
            p.write_bytes(PNG_BYTES)
        elif ext == "dxf":
            shutil.copyfile(dxf_src, p)
        if write_sidecar:
            meta = {{
                "schema_version": "1.0",
                "producer": {{
                    "tool": "sculta-2d",
                    "version": "0.1.0-stub",
                    "source_sha256": source_sha256,
                }},
                "artifact_path": p.name,
                "format": ext,
                "units": "mm" if ext == "dxf" else "px",
                "bounds": {{"width": 600.0, "height": 400.0}},
            }}
            if phase == BAD_SC_PHASE and run_idx == 0 and ext == BAD_SC_EXT:
                if BAD_SC_BOUNDS == "omit":
                    del meta["bounds"]
                elif BAD_SC_BOUNDS == "null":
                    meta["bounds"] = None
            Path(f"{{p}}.sculta-meta.json").write_text(json.dumps(meta), encoding="utf-8")

args = sys.argv[1:]
if args == ["--version"]:
    print("sculta-2d 0.1.0-stub")
    raise SystemExit(0)

if args and args[0] == "eval":
    src_path = Path(args[1])
    src_sha = hashlib.sha256(src_path.read_bytes()).hexdigest()
    out_paths = []
    i = 2
    while i < len(args):
        if args[i] == "--out":
            out_paths.append(args[i + 1])
            i += 2
        else:
            i += 1
    cold_idx = 0
    for op in out_paths:
        m_name = Path(op).stem
        if "_cold_" in m_name:
            cold_idx = int(m_name.rsplit("_cold_", 1)[1])
            break
    if MODE == "cold_rc1":
        sys.stderr.write("stub cold eval failure\\n")
        raise SystemExit(1)
    marker = "WRONG" if (MODE == "cold_wrong_svg_0" and cold_idx == 0) else None
    wrong_dxf = MODE == "cold_wrong_dxf_0" and cold_idx == 0
    write_outputs(out_paths, src_sha, marker_label=marker, wrong_dxf=wrong_dxf, phase="cold", run_idx=cold_idx)
    raise SystemExit(0)

if args and args[0] == "mcp":
    eval_calls = 0
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        rid = req.get("id")
        method = req.get("method")
        if method == "initialize":
            resp = {{"jsonrpc": "2.0", "id": rid, "result": {{"protocolVersion": "2024-11-05"}}}}
        elif method == "tools/list":
            resp = {{
                "jsonrpc": "2.0",
                "id": rid,
                "result": {{
                    "tools": [
                        {{"name": "eval"}},
                        {{"name": "inspect"}},
                        {{"name": "tx"}},
                        {{"name": "export"}},
                    ]
                }},
            }}
            if MODE == "crash_after_tools_list":
                sys.stdout.write(json.dumps(resp) + "\\n")
                sys.stdout.flush()
                sys.stderr.write("stub crash after tools/list\\n")
                raise SystemExit(70)
        elif method == "tools/call":
            params = req.get("params", {{}})
            name = params.get("name")
            arguments = params.get("arguments", {{}})
            if name == "inspect":
                resp = {{
                    "jsonrpc": "2.0",
                    "id": rid,
                    "result": {{"content": [{{"type": "text", "text": json.dumps({{"grammar": "pack ::= 'figure'"}})}}]}},
                }}
            elif name == "eval":
                if MODE == "mcp_hang":
                    time.sleep(30.0)
                idx = eval_calls  # 0 == warmup, 1..N == timed warm runs
                eval_calls += 1
                warm_idx = idx - 1
                code = arguments.get("code", "")
                src_sha = hashlib.sha256(code.encode("utf-8")).hexdigest()
                out_paths = arguments.get("out", [])

                if MODE == "warm_is_error_0" and idx == 1:
                    resp = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{"isError": True, "content": [{{"type": "text", "text": "warm 0 failed"}}]}},
                    }}
                elif MODE == "warm_is_error_1" and idx == 2:
                    resp = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{"isError": True, "content": [{{"type": "text", "text": "warm 1 failed"}}]}},
                    }}
                elif MODE == "warm_is_error_2" and idx == 3:
                    resp = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{"isError": True, "content": [{{"type": "text", "text": "warm 2 failed"}}]}},
                    }}
                elif MODE == "all_warm_fail" and idx >= 1:
                    resp = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{"isError": True, "content": [{{"type": "text", "text": f"warm {{warm_idx}} failed"}}]}},
                    }}
                elif MODE == "warm_bad_png" and idx >= 1:
                    write_outputs(out_paths, src_sha, phase="warm", run_idx=warm_idx)
                    resp = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{
                            "isError": False,
                            "content": [
                                {{"type": "text", "text": "ok"}},
                                {{"type": "image", "mimeType": "image/png", "data": base64.b64encode(b"NOTAPNG!").decode("ascii")}},
                            ],
                        }},
                    }}
                elif MODE == "warm_missing_png" and idx >= 1:
                    write_outputs(out_paths, src_sha, phase="warm", run_idx=warm_idx)
                    resp = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{
                            "isError": False,
                            "content": [{{"type": "text", "text": "ok"}}],
                        }},
                    }}
                else:
                    marker = None
                    if MODE == "warm_wrong_svg_0" and warm_idx == 0:
                        marker = "WRONG"
                    elif MODE == "warm_wrong_svg_1" and warm_idx == 1:
                        marker = "WRONG"
                    wrong_dxf = (
                        (MODE == "warm_wrong_dxf_0" and warm_idx == 0)
                        or (MODE == "warm_wrong_dxf_1" and warm_idx == 1)
                    )
                    write_outputs(
                        out_paths,
                        src_sha,
                        marker_label=marker,
                        wrong_dxf=wrong_dxf,
                        phase="warm" if idx >= 1 else "warmup",
                        run_idx=warm_idx if idx >= 1 else None,
                    )
                    resp = {{
                        "jsonrpc": "2.0",
                        "id": rid,
                        "result": {{
                            "isError": False,
                            "content": [
                                {{"type": "text", "text": "ok"}},
                                {{"type": "image", "mimeType": "image/png", "data": CFG["png_b64"]}},
                            ],
                        }},
                    }}
            else:
                resp = {{"jsonrpc": "2.0", "id": rid, "error": {{"code": -32601, "message": "unknown tool"}}}}
        else:
            resp = {{"jsonrpc": "2.0", "id": rid, "error": {{"code": -32601, "message": "unknown method"}}}}
        sys.stdout.write(json.dumps(resp) + "\\n")
        sys.stdout.flush()
    raise SystemExit(0)

raise SystemExit(2)
"""
    path.write_text(script, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


class Gate2SuiteTests(unittest.TestCase):
    def test_gate2_2d_25_schema_ids_packs_and_themes(self) -> None:
        suite = json.loads(SUITE_25_PATH.read_text(encoding="utf-8"))
        for key in ("suite", "version", "reference", "svg_oracle", "dxf_oracle", "tasks"):
            self.assertIn(key, suite)

        tasks = suite["tasks"]
        self.assertEqual(len(tasks), 25)
        self.assertEqual(
            Counter(t["pack"] for t in tasks),
            {
                "figure": 6,
                "arch": 6,
                "plan": 5,
                "cad2d": 4,
                "wire": 4,
            },
        )
        self.assertEqual([t["id"] for t in tasks], EXPECTED_IDS)

        themes = Counter(t["theme"] for t in tasks)
        self.assertGreaterEqual(themes.get("clean-dark", 0), 3)
        self.assertGreaterEqual(themes.get("blueprint", 0), 2)

        for task in tasks:
            prompt_lower = task["prompt"].lower()
            for forbidden in FORBIDDEN_PROMPT_LEAKS:
                self.assertNotIn(
                    forbidden,
                    prompt_lower,
                    f"prompt leak `{forbidden}` in task {task['id']}",
                )

    def test_baseline_applicability_dxf_checks_wire_targets_and_cad03_provenance(self) -> None:
        suite = json.loads(SUITE_25_PATH.read_text(encoding="utf-8"))
        tasks = suite["tasks"]
        by_id = {t["id"]: t for t in tasks}

        d2_tasks = [t for t in tasks if t.get("d2_fixture") is not None]
        dot_tasks = [t for t in tasks if t.get("dot_fixture") is not None]
        ez_tasks = [t for t in tasks if t.get("ezdxf_fixture") is not None]

        self.assertEqual(len(d2_tasks), 16)
        self.assertTrue(all(t["pack"] in ("figure", "arch", "wire") for t in d2_tasks))
        self.assertEqual(len(dot_tasks), 12)
        self.assertTrue(all(t["pack"] in ("figure", "arch") for t in dot_tasks))
        self.assertEqual(len(ez_tasks), 4)
        self.assertTrue(all(t["pack"] == "cad2d" for t in ez_tasks))

        cad_tasks = [t for t in tasks if t["pack"] == "cad2d"]
        self.assertTrue(all(bool(t.get("dxf_checks")) for t in cad_tasks))

        self.assertEqual(by_id["wire_01_saas_onboarding_modal"]["oracle_opts"].get("min_target_px"), 48.0)
        self.assertEqual(by_id["wire_03_mobile_checkout"]["oracle_opts"].get("min_target_px"), 48.0)

        assets_dir = ROOT / "fixtures" / "gate2" / "assets"
        src_3d = assets_dir / "part_bracket_3d.sculta"
        meta_path = assets_dir / "part_bracket_ortho.svg.sculta-meta.json"
        self.assertTrue(src_3d.is_file(), f"missing 3D source asset: {src_3d}")
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        expected_sha = hashlib.sha256(src_3d.read_bytes()).hexdigest()
        self.assertEqual(meta["producer"]["source_sha256"], expected_sha)
        anchors = set((meta.get("semantic_anchors") or {}).keys())
        self.assertTrue({"outline", "recess", "bore_a", "bore_b"}.issubset(anchors))

    def test_gate2_smoke_suite_matches_25_task_definitions(self) -> None:
        suite_25 = json.loads(SUITE_25_PATH.read_text(encoding="utf-8"))
        smoke = json.loads(SMOKE_5_PATH.read_text(encoding="utf-8"))
        by_id = {t["id"]: t for t in suite_25["tasks"]}

        smoke_tasks = smoke["tasks"]
        self.assertEqual(len(smoke_tasks), 5)
        self.assertEqual([t["id"] for t in smoke_tasks], EXPECTED_SMOKE_IDS)
        self.assertEqual(
            Counter(t["pack"] for t in smoke_tasks),
            {"figure": 1, "arch": 1, "plan": 1, "cad2d": 1, "wire": 1},
        )
        for task in smoke_tasks:
            self.assertEqual(task, by_id[task["id"]])

    def test_all_fixtures_assets_and_required_terms_present(self) -> None:
        suite = json.loads(SUITE_25_PATH.read_text(encoding="utf-8"))
        for task in suite["tasks"]:
            tid = task["id"]
            for asset_rel in task.get("assets", []):
                asset_path = ROOT / "fixtures" / "gate2" / asset_rel
                self.assertTrue(asset_path.is_file(), f"{tid} missing asset {asset_path}")

            fixture_fields = [
                ("sculta_fixture", task["sculta_fixture"]),
                ("raw_svg_fixture", task["raw_svg_fixture"]),
            ]
            for opt_field in ("d2_fixture", "dot_fixture", "ezdxf_fixture"):
                val = task.get(opt_field)
                if val is not None:
                    fixture_fields.append((opt_field, val))

            for field, rel_path in fixture_fields:
                fpath = ROOT / rel_path
                self.assertTrue(fpath.is_file(), f"{tid} missing {field}: {fpath}")
                corpus_norm = _normalize_text(fpath.read_text(encoding="utf-8"))
                for term in task["required_terms"]:
                    self.assertTrue(
                        _term_matches_corpus(term, corpus_norm),
                        f"{tid} {field} ({rel_path}) missing token-boundary term {term!r}",
                    )

    def test_build_fixtures_check_exits_zero(self) -> None:
        self.assertTrue(BUILD_FIXTURES_PATH.is_file(), f"missing {BUILD_FIXTURES_PATH}")
        proc = subprocess.run(
            [sys.executable, str(BUILD_FIXTURES_PATH), "--check"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"build_fixtures.py --check failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}",
        )

    def test_build_fixtures_relative_parent_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            script = root / "fixtures/gate2/build_fixtures.py"
            cwd = script.parent / "d2"
            cwd.mkdir(parents=True)
            shutil.copyfile(BUILD_FIXTURES_PATH, script)
            for args in ([], ["--check"]):
                result = subprocess.run(
                    [sys.executable, "../build_fixtures.py", *args], cwd=cwd, capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "suites" / SUITE_25_PATH.name).read_bytes(), SUITE_25_PATH.read_bytes())

    def test_build_fixtures_check_rejects_symlinked_outputs(self) -> None:
        for rel in ("fixtures", "fixtures/gate2", "fixtures/gate2/d2", "suites",
                    "suites/gate2_2d_25.json", "fixtures/gate2/d2/fig_03_optical_ray_path.d2"):
            with self.subTest(rel=rel), tempfile.TemporaryDirectory() as td:
                base = Path(td)
                shutil.copytree(ROOT / "fixtures/gate2", base / "fixtures/gate2")
                shutil.copytree(ROOT / "suites", base / "suites")
                target = base / rel
                moved = target.rename(base / "moved")
                target.symlink_to(moved, target_is_directory=moved.is_dir())
                proc = subprocess.run(
                    [sys.executable, str(base / "fixtures/gate2/build_fixtures.py"), "--check"],
                    capture_output=True, text=True,
                )
                self.assertEqual(proc.returncode, 1, proc.stderr)
                self.assertIn("symlink", proc.stderr)

    def test_build_fixtures_check_negative_mutations(self) -> None:
        def _run_mutated_check(mutate_fn) -> subprocess.CompletedProcess[str]:
            with tempfile.TemporaryDirectory(prefix="sculta_bf_neg_") as tmpdir:
                tmp_root = Path(tmpdir)
                shutil.copytree(ROOT / "fixtures" / "gate2", tmp_root / "fixtures" / "gate2")
                shutil.copytree(ROOT / "suites", tmp_root / "suites")
                mutate_fn(tmp_root / "fixtures" / "gate2")
                return subprocess.run(
                    [sys.executable, str(tmp_root / "fixtures" / "gate2" / "build_fixtures.py"), "--check"],
                    capture_output=True,
                    text=True,
                    check=False,
                )

        def _flip_byte(fdir: Path) -> None:
            target = fdir / "sculta" / "fig_01_memory_hierarchy.pipe"
            raw = bytearray(target.read_bytes())
            raw[0] ^= 0x01
            target.write_bytes(bytes(raw))

        def _delete_file(fdir: Path) -> None:
            (fdir / "sculta" / "fig_01_memory_hierarchy.pipe").unlink()

        def _stray_file(fdir: Path) -> None:
            (fdir / "sculta" / "stray.txt").write_text("stray\n", encoding="utf-8")

        def _stray_pycache_pipe(fdir: Path) -> None:
            d = fdir / "sculta" / "__pycache__"
            d.mkdir(parents=True, exist_ok=True)
            (d / "x.pipe").write_text("pack(\"figure\")\n", encoding="utf-8")

        def _stray_pyc(fdir: Path) -> None:
            (fdir / "ezdxf" / "evil.pyc").write_bytes(b"\x00\x01\x02")

        for label, fn in (
            ("1-byte flip", _flip_byte),
            ("missing file", _delete_file),
            ("stray file", _stray_file),
            ("stray sculta/__pycache__/x.pipe", _stray_pycache_pipe),
            ("stray ezdxf/evil.pyc", _stray_pyc),
        ):
            with self.subTest(case=label):
                proc = _run_mutated_check(fn)
                self.assertEqual(
                    proc.returncode,
                    1,
                    f"expected rc=1 for {label}, got {proc.returncode}:\n{proc.stdout}\n{proc.stderr}",
                )


class Gate2BenchUnitTests(unittest.TestCase):
    def test_token_estimators_and_percentile(self) -> None:
        self.assertEqual(count_lexical_tokens(""), 0)
        self.assertEqual(count_lexical_tokens('pack("figure")'), 6)
        self.assertEqual(count_lexical_tokens("a_1 -> b_2"), 4)
        self.assertEqual(estimate_tokens("hello"), 2)
        self.assertEqual(estimate_tokens('pack("figure")'), 6)

        self.assertEqual(percentile([], 0.50), 0.0)
        self.assertEqual(percentile([7.5], 0.95), 7.5)
        self.assertEqual(percentile([30.0, 10.0, 20.0], 0.50), 20.0)
        self.assertEqual(percentile([1.0, 2.0, 3.0, 4.0, 5.0], 0.95), 5.0)
        self.assertIn("nearest-rank (round-half-even)", percentile.__doc__ or "")

    def test_collect_tool_versions_keys_font_hash_and_dot_font(self) -> None:
        versions = collect_tool_versions()
        expected_keys = {
            "sculta_2d",
            "resvg",
            "usvg",
            "d2",
            "graphviz_dot",
            "graphviz_dot_resolved_font",
            "python",
            "ezdxf",
            "font_set_hash",
        }
        self.assertEqual(set(versions.keys()), expected_keys)
        self.assertIsNotNone(versions["python"])
        self.assertIsNotNone(versions["resvg"])
        self.assertIsNotNone(versions["usvg"])
        self.assertIsNotNone(versions["d2"])
        self.assertIsNotNone(versions["graphviz_dot"])
        self.assertIn("graphviz", (versions["graphviz_dot"] or "").lower())
        self.assertIn("IBM Plex Sans", versions["graphviz_dot_resolved_font"] or "")
        self.assertIsNotNone(versions["ezdxf"])
        self.assertRegex(versions["font_set_hash"] or "", r"^[0-9a-f]{64}$")

    def test_verify_sidecar_validation(self) -> None:
        sha = "a" * 64
        with tempfile.TemporaryDirectory(prefix="sculta_sidecar_test_") as tmpdir:
            tdir = Path(tmpdir)

            # Valid 2-export (.svg, .png) and 3-export (+ .dxf)
            for ext in ("svg", "png", "dxf"):
                art = tdir / f"sample.{ext}"
                art.write_bytes(b"payload")
                meta = _make_sidecar_dict(art.name, ext, sha)
                Path(f"{art}.sculta-meta.json").write_text(json.dumps(meta), encoding="utf-8")
                ok, err = verify_sidecar(art, ext, sha)
                self.assertTrue(ok, f"{ext} failed: {err}")
                self.assertIsNone(err)

            svg_art = tdir / "check.svg"
            svg_art.write_bytes(b"<svg/>")
            sidecar = Path(f"{svg_art}.sculta-meta.json")

            # Missing
            ok, _ = verify_sidecar(svg_art, "svg", sha)
            self.assertFalse(ok)

            # Corrupt JSON
            sidecar.write_text("{not-json", encoding="utf-8")
            ok, _ = verify_sidecar(svg_art, "svg", sha)
            self.assertFalse(ok)

            # Non-finite JSON constant (NaN)
            sidecar.write_text(
                '{"schema_version":"1.0","artifact_path":"check.svg","format":"svg",'
                '"producer":{"tool":"sculta-2d","version":"0.1.0","source_sha256":"'
                + sha
                + '"},"units":"px","bounds":{"width":NaN,"height":10}}',
                encoding="utf-8",
            )
            ok, _ = verify_sidecar(svg_art, "svg", sha)
            self.assertFalse(ok)

            # Version-only
            sidecar.write_text(json.dumps({"schema_version": "1.0"}), encoding="utf-8")
            ok, _ = verify_sidecar(svg_art, "svg", sha)
            self.assertFalse(ok)

            # Swapped filename
            sidecar.write_text(
                json.dumps(_make_sidecar_dict("other.svg", "svg", sha)), encoding="utf-8"
            )
            ok, _ = verify_sidecar(svg_art, "svg", sha)
            self.assertFalse(ok)

            # Wrong format
            sidecar.write_text(
                json.dumps(_make_sidecar_dict("check.svg", "png", sha)), encoding="utf-8"
            )
            ok, _ = verify_sidecar(svg_art, "svg", sha)
            self.assertFalse(ok)

            # Stale source hash
            sidecar.write_text(
                json.dumps(_make_sidecar_dict("check.svg", "svg", "b" * 64)), encoding="utf-8"
            )
            ok, _ = verify_sidecar(svg_art, "svg", sha)
            self.assertFalse(ok)

            # Wrong producer tool / empty version / empty units / invalid bounds
            for bad_meta in (
                _make_sidecar_dict("check.svg", "svg", sha, tool="other-tool"),
                _make_sidecar_dict("check.svg", "svg", sha, version="  "),
                _make_sidecar_dict("check.svg", "svg", sha, units=""),
                _make_sidecar_dict("check.svg", "svg", sha, bounds={"width": True, "height": 10}),
                _make_sidecar_dict("check.svg", "svg", sha, bounds={"width": 0, "height": 10}),
                _make_sidecar_dict("check.svg", "svg", sha, bounds={"width": 10, "height": -5}),
            ):
                sidecar.write_text(json.dumps(bad_meta), encoding="utf-8")
                ok, _ = verify_sidecar(svg_art, "svg", sha)
                self.assertFalse(ok, f"expected failure for {bad_meta}")

            # C3: omitted bounds, bounds: null, and non-dict bounds must fail across .svg/.png/.dxf
            for ext in ("svg", "png", "dxf"):
                art = tdir / f"c3_{ext}.{ext}"
                art.write_bytes(b"payload")
                sc_path = Path(f"{art}.sculta-meta.json")
                omit_meta = _make_sidecar_dict(art.name, ext, sha)
                del omit_meta["bounds"]
                null_meta = _make_sidecar_dict(art.name, ext, sha)
                null_meta["bounds"] = None
                list_meta = _make_sidecar_dict(art.name, ext, sha)
                list_meta["bounds"] = [600.0, 400.0]
                for label, bad_meta in (("omit", omit_meta), ("null", null_meta), ("list", list_meta)):
                    with self.subTest(ext=ext, bounds_case=label):
                        sc_path.write_text(json.dumps(bad_meta), encoding="utf-8")
                        ok, err = verify_sidecar(art, ext, sha)
                        self.assertFalse(ok, f"expected failure for {ext} bounds={label}")
                        self.assertIn("bounds", err or "")

    def test_grade_trial_artifacts_deduplicates_by_sha256_and_tags_runs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sculta_grade_trials_") as tmpdir:
            tdir = Path(tmpdir)
            good1 = tdir / "good1.svg"
            good2 = tdir / "good2.svg"
            bad1 = tdir / "bad1.svg"
            bad2 = tdir / "bad2.svg"
            good1.write_text("<svg>ok</svg>", encoding="utf-8")
            good2.write_text("<svg>ok</svg>", encoding="utf-8")
            bad1.write_text("<svg>bad</svg>", encoding="utf-8")
            bad2.write_text("<svg>bad</svg>", encoding="utf-8")

            calls: list[str] = []

            def fake_grade(p: Path) -> dict[str, object]:
                calls.append(p.name)
                if "bad" in p.name:
                    return {"ok": False, "errors": [{"code": "MISSING_TERM", "message": "missing"}]}
                return {"ok": True, "errors": []}

            ok, errs = _grade_trial_artifacts(
                [("warm_0", good1), ("warm_1", good2), ("cold_0", bad1), ("cold_1", bad2)],
                fake_grade,
            )
            self.assertFalse(ok)
            self.assertEqual(len(calls), 2, f"expected 1 call per unique sha256, got {calls}")
            self.assertEqual([e["run"] for e in errs], ["cold_0", "cold_1"])
            self.assertTrue(all(e["code"] == "MISSING_TERM" for e in errs))

            # Empty trials -> EXEC_ERROR
            ok_empty, errs_empty = _grade_trial_artifacts([], fake_grade)
            self.assertFalse(ok_empty)
            self.assertEqual(errs_empty[0]["code"], "EXEC_ERROR")

    def test_validate_task_oracle_options_validation(self) -> None:
        def base_task() -> dict[str, object]:
            return {
                "id": "sample_task",
                "min_font_px": 8.0,
                "oracle_opts": {
                    "min_elements": 1,
                    "check_plan_egress": False,
                    "min_door_px": 56.0,
                    "max_crossings": 1,
                    "min_target_px": 48.0,
                    "target_labels": ["Save"],
                    "zoom": 2.0,
                },
                "dxf_checks": {
                    "expected_insunits": 4,
                    "min_entities": 4,
                    "require_closed_contour": True,
                    "require_dimensions": True,
                    "expected_measurements": [120.0, 0.0],
                    "measurement_tol": 0.2,
                    "required_terms": ["120.0"],
                    "roundtrip": True,
                },
            }

        # Valid including min_font_px=0.0 and dxf_checks=None
        t = base_task()
        _validate_task_oracle_options(t)
        t["min_font_px"] = 0.0
        t["dxf_checks"] = None
        _validate_task_oracle_options(t)

        invalid_mutations = [
            ("min_font_px_neg", lambda d: d.__setitem__("min_font_px", -1.0)),
            ("min_font_px_bool", lambda d: d.__setitem__("min_font_px", True)),
            ("min_font_px_nan", lambda d: d.__setitem__("min_font_px", float("nan"))),
            ("oracle_opts_none", lambda d: d.__setitem__("oracle_opts", None)),
            ("oracle_opts_unknown", lambda d: d["oracle_opts"].__setitem__("bogus", 1)),
            ("min_elements_bool", lambda d: d["oracle_opts"].__setitem__("min_elements", True)),
            ("min_elements_neg", lambda d: d["oracle_opts"].__setitem__("min_elements", -1)),
            ("min_target_px_zero", lambda d: d["oracle_opts"].__setitem__("min_target_px", 0)),
            ("min_door_px_inf", lambda d: d["oracle_opts"].__setitem__("min_door_px", float("inf"))),
            ("zoom_neg", lambda d: d["oracle_opts"].__setitem__("zoom", -0.5)),
            ("max_crossings_neg", lambda d: d["oracle_opts"].__setitem__("max_crossings", -1)),
            ("check_plan_egress_int", lambda d: d["oracle_opts"].__setitem__("check_plan_egress", 1)),
            ("target_labels_non_str", lambda d: d["oracle_opts"].__setitem__("target_labels", [123])),
            ("dxf_unknown", lambda d: d["dxf_checks"].__setitem__("bogus", True)),
            ("dxf_insunits_bool", lambda d: d["dxf_checks"].__setitem__("expected_insunits", False)),
            ("dxf_min_entities_neg", lambda d: d["dxf_checks"].__setitem__("min_entities", -1)),
            ("dxf_tol_neg", lambda d: d["dxf_checks"].__setitem__("measurement_tol", -0.1)),
            ("dxf_meas_nan", lambda d: d["dxf_checks"].__setitem__("expected_measurements", [float("nan")])),
            ("dxf_roundtrip_str", lambda d: d["dxf_checks"].__setitem__("roundtrip", "yes")),
            ("dxf_terms_bad", lambda d: d["dxf_checks"].__setitem__("required_terms", "120.0")),
        ]
        for label, mutate in invalid_mutations:
            with self.subTest(case=label):
                bad = base_task()
                mutate(bad)
                with self.assertRaises(ValueError):
                    _validate_task_oracle_options(bad)

    def test_bench_cancellation_reaps_timed_process_group(self) -> None:
        # Signal an isolated runner while it is waiting on /usr/bin/time.
        for sig in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(sig=sig), tempfile.TemporaryDirectory() as td:
                marker = Path(td) / "pid"
                child = (
                    "import os, sys, time; "
                    f"open({str(marker)!r}, 'w').write(str(os.getpid())); "
                    f"os.kill(int(sys.argv[1]), {int(sig)}); time.sleep(15)"
                )
                runner = (
                    "import os, sys\n"
                    "from runners import gate2_bench as bench\n"
                    "def probe(**kwargs):\n"
                    f"    bench.run_timed_rss([sys.executable, '-c', {child!r}, str(os.getpid())])\n"
                    "bench.collect_tool_versions = probe\n"
                    "try: bench.main(['--sculta-bin', sys.executable])\n"
                    "except KeyboardInterrupt: sys.exit(130)\n"
                )
                proc = subprocess.run([sys.executable, "-c", runner], cwd=ROOT, timeout=10, capture_output=True)
                self.assertEqual(proc.returncode, 143 if sig == signal.SIGTERM else 130, proc.stderr)
                pid = int(marker.read_text())
                for _ in range(40):
                    try:
                        os.kill(pid, 0)
                    except ProcessLookupError:
                        break
                    time.sleep(0.05)
                else:
                    self.fail(f"measured process {pid} survived {sig.name}")

    def test_capture_timeout_after_leader_exits(self) -> None:
        from runners.gate2_bench import _run_captured

        script = (
            "import subprocess, sys; print('partial', flush=True); "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'], start_new_session=True)"
        )
        with mock.patch("os.killpg", side_effect=PermissionError), self.assertRaises(subprocess.TimeoutExpired) as cm:
            _run_captured([sys.executable, "-c", script], timeout=2, env=None)
        self.assertEqual(cm.exception.stdout, b"partial\n")

    def test_mcp_reaps_leader_even_when_killpg_fails(self) -> None:
        from runners.gate2_bench import McpClient

        for exc in (PermissionError, ProcessLookupError):
            with self.subTest(exc=exc), mock.patch("os.killpg", side_effect=exc):
                client = object.__new__(McpClient)
                client.proc = mock.Mock()
                client._force_kill()
                client.proc.wait.assert_called_once_with(timeout=3)

    def test_run_timed_rss_kills_process_group_on_timeout(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sculta_pgkill_") as tmpdir:
            pid_file = Path(tmpdir) / "child.pid"
            script = (
                "import os, subprocess, sys, time; "
                "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                f"open({str(pid_file)!r}, 'w').write(str(c.pid)); "
                "time.sleep(30)"
            )
            with self.assertRaises(subprocess.TimeoutExpired):
                run_timed_rss([sys.executable, "-c", script], timeout=0.6)
            self.assertTrue(pid_file.is_file(), "child process did not write its PID")
            child_pid = int(pid_file.read_text(encoding="utf-8").strip())
            # Give the OS a brief moment to reap the killed grandchild.
            alive = True
            for _ in range(20):
                try:
                    os.kill(child_pid, 0)
                    time.sleep(0.05)
                except ProcessLookupError:
                    alive = False
                    break
            if alive:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(child_pid, signal.SIGKILL)
            self.assertFalse(alive, f"grandchild PID {child_pid} survived run_timed_rss timeout")

    def test_compute_summary_disjoint_latencies_and_matched_speedups(self) -> None:
        sample_tasks = [
            {
                "id": "fig_01",
                "pack": "figure",
                "sculta_2d": {
                    "internal_ok": True,
                    "oracle_ok": True,
                    "dxf_applicable": False,
                    "dxf_oracle_ok": True,
                    "sidecar_ok": True,
                    "warm_errors": [],
                    "cold_errors": [],
                    "warm_samples_ms": [5.0, 5.0, 5.0],
                    "cold_samples_ms": [10.0, 10.0],
                    "warm_p50_ms": 5.0,
                    "cold_p50_ms": 10.0,
                    "peak_rss_mb": 12.0,
                    "source_tokens": 100,
                },
                "raw_svg": {
                    "oracle_ok": True,
                    "samples_ms": [25.0, 25.0],
                    "render_p50_ms": 25.0,
                    "peak_rss_mb": 18.0,
                    "source_tokens": 400,
                },
                "d2": {
                    "oracle_ok": False,
                    "svg_samples_ms": [50.0],
                    "svg_plus_png_samples_ms": [75.0],
                    "svg_p50_ms": 50.0,
                    "svg_plus_png_p50_ms": 75.0,
                    "peak_rss_mb": 40.0,
                    "source_tokens": 150,
                },
                "dot": {
                    "oracle_ok": True,
                    "svg_samples_ms": [30.0],
                    "svg_plus_png_samples_ms": [],  # failed PNG render -> excluded!
                    "svg_p50_ms": 30.0,
                    "svg_plus_png_p50_ms": 0.0,
                    "peak_rss_mb": 22.0,
                    "source_tokens": 120,
                },
                "python_ezdxf": None,
            },
            {
                "id": "cad_01",
                "pack": "cad2d",
                "sculta_2d": {
                    "internal_ok": True,
                    "oracle_ok": True,
                    "dxf_applicable": True,
                    "dxf_oracle_ok": True,
                    "sidecar_ok": True,
                    "warm_errors": [],
                    "cold_errors": [],
                    "warm_samples_ms": [20.0, 20.0],
                    "cold_samples_ms": [50.0, 50.0],
                    "warm_p50_ms": 20.0,
                    "cold_p50_ms": 50.0,
                    "peak_rss_mb": 14.0,
                    "source_tokens": 200,
                },
                "raw_svg": {
                    "oracle_ok": False,
                    "samples_ms": [40.0, 40.0, 40.0],
                    "render_p50_ms": 40.0,
                    "peak_rss_mb": 19.0,
                    "source_tokens": 500,
                },
                "d2": None,
                "dot": None,
                "python_ezdxf": {
                    "oracle_ok": True,
                    "samples_ms": [100.0, 100.0],
                    "p50_ms": 100.0,
                    "peak_rss_mb": 45.0,
                    "source_tokens": 600,
                },
            },
        ]

        summary = compute_summary(
            sample_tasks,
            mcp_schema_tokens=515,
            mcp_schema_lexical_tokens=200,
            grammar_raw_tokens=182,
            grammar_json_tokens=227,
            tool_versions={"sculta_2d": "sculta-2d 0.1.0"},
            disk_mb={
                "footprint_mode": "executable_plus_package_dir",
                "sculta_2d_bin_mb": 6.57,
                "resvg_bin_mb": 4.0,
                "python_ezdxf_mb": 5.25,
            },
        )
        self.assertIn("methodology_note", summary)
        self.assertIn("SVG+PNG+DXF", summary["methodology_note"])
        self.assertEqual(summary["sculta_2d"]["internal_passed"], 2)
        self.assertEqual(summary["sculta_2d"]["warm_failed_runs"], 0)
        self.assertEqual(summary["sculta_2d"]["cold_failed_runs"], 0)
        self.assertEqual(summary["python_ezdxf"]["disk_mb"], 5.25)

        mt = summary["matched_timing"]
        # d2 matches only fig_01 (5 ms warm, 10 ms cold vs 75 ms d2) -> NOT polluted by cad_01 (20 ms)!
        self.assertEqual(mt["d2"]["matched_task_count"], 1)
        self.assertEqual(mt["d2"]["matched_task_ids"], ["fig_01"])
        self.assertEqual(mt["d2"]["excluded_task_ids"], [])
        self.assertEqual(mt["d2"]["sculta_matched_warm_p50_ms"], 5.0)
        self.assertEqual(mt["d2"]["sculta_matched_cold_p50_ms"], 10.0)
        self.assertEqual(mt["d2"]["baseline_p50_ms"], 75.0)
        self.assertEqual(mt["d2"]["warm_speedup"], 15.0)
        self.assertEqual(mt["d2"]["cold_speedup"], 7.5)

        # dot had empty svg_plus_png_samples_ms -> excluded -> None!
        self.assertEqual(mt["dot"]["matched_task_count"], 0)
        self.assertEqual(mt["dot"]["excluded_task_ids"], ["fig_01"])
        self.assertIsNone(mt["dot"]["warm_speedup"])
        self.assertIsNone(mt["dot"]["cold_speedup"])

        # python_ezdxf matches only cad_01 (20 ms warm, 50 ms cold vs 100 ms ezdxf)!
        self.assertEqual(mt["python_ezdxf"]["matched_task_count"], 1)
        self.assertEqual(mt["python_ezdxf"]["matched_task_ids"], ["cad_01"])
        self.assertEqual(mt["python_ezdxf"]["sculta_matched_warm_p50_ms"], 20.0)
        self.assertEqual(mt["python_ezdxf"]["sculta_matched_cold_p50_ms"], 50.0)
        self.assertEqual(mt["python_ezdxf"]["warm_speedup"], 5.0)
        self.assertEqual(mt["python_ezdxf"]["cold_speedup"], 2.0)

        # raw_svg pools fig_01 (3x 5ms) + cad_01 (2x 20ms) -> sorted [5,5,5,20,20] p50=5.0
        # cold pools fig_01 (2x 10ms) + cad_01 (2x 50ms) -> sorted [10,10,50,50] idx=round(1.5)=2 -> 50.0
        # raw_svg pooled [25,25,40,40,40] p50=40.0
        self.assertEqual(mt["raw_svg"]["matched_task_count"], 2)
        self.assertEqual(mt["raw_svg"]["sculta_matched_warm_p50_ms"], 5.0)
        self.assertEqual(mt["raw_svg"]["sculta_matched_cold_p50_ms"], 50.0)
        self.assertEqual(mt["raw_svg"]["baseline_p50_ms"], 40.0)
        self.assertEqual(summary["ratios"]["warm_speedup_vs_raw_svg_png"], 8.0)
        self.assertEqual(summary["ratios"]["cold_speedup_vs_raw_svg_png"], 0.8)
        self.assertEqual(summary["ratios"]["warm_speedup_vs_d2_svg_plus_png"], 15.0)
        self.assertEqual(summary["ratios"]["cold_speedup_vs_d2_svg_plus_png"], 7.5)
        self.assertIsNone(summary["ratios"]["warm_speedup_vs_dot_svg_plus_png"])
        self.assertIsNone(summary["ratios"]["cold_speedup_vs_dot_svg_plus_png"])
        self.assertEqual(summary["ratios"]["warm_speedup_vs_python_ezdxf"], 5.0)
        self.assertEqual(summary["ratios"]["cold_speedup_vs_python_ezdxf"], 2.0)
        json.dumps(summary, allow_nan=False)

    def test_compute_summary_zero_division_safety(self) -> None:
        only_plan = [
            {
                "id": "plan_01",
                "pack": "plan",
                "sculta_2d": {
                    "oracle_ok": True,
                    "dxf_applicable": False,
                    "dxf_oracle_ok": True,
                    "sidecar_ok": True,
                    "warm_p50_ms": 0.0,
                    "cold_p50_ms": 0.0,
                    "peak_rss_mb": 0.0,
                    "source_tokens": 0,
                },
                "raw_svg": {
                    "oracle_ok": True,
                    "render_p50_ms": 0.0,
                    "peak_rss_mb": 0.0,
                    "source_tokens": 0,
                },
                "d2": None,
                "dot": None,
                "python_ezdxf": None,
            }
        ]
        summary = compute_summary(only_plan)
        self.assertEqual(summary["d2"]["tasks_applicable"], 0)
        self.assertEqual(summary["d2"]["oracle_pass_rate_pct"], 0.0)
        self.assertEqual(summary["dot"]["tasks_applicable"], 0)
        self.assertEqual(summary["python_ezdxf"]["tasks_applicable"], 0)
        for val in summary["ratios"].values():
            self.assertIsNone(val)
        json.dumps(summary, allow_nan=False)

        empty_summary = compute_summary([])
        self.assertEqual(empty_summary["tasks_total"], 0)
        self.assertEqual(empty_summary["sculta_2d"]["oracle_pass_rate_pct"], 0.0)
        json.dumps(empty_summary, allow_nan=False)


class Gate2BenchIntegrationTests(unittest.TestCase):
    def _build_sandbox(
        self,
        tdir: Path,
        *,
        include_ezdxf: bool = False,
        ezdxf_body: str = "",
        mode: str = "ok",
        extra_cfg: dict[str, object] | None = None,
    ) -> tuple[Path, Path, Path, Path, Path]:
        fix_root = tdir / "fixtures"
        (fix_root / "sculta").mkdir(parents=True)
        (fix_root / "raw_svg").mkdir(parents=True)
        svg_text = _make_minimal_passing_svg("ALPHA_LABEL")
        (fix_root / "sculta" / "t1.pipe").write_text('pack("figure")\n', encoding="utf-8")
        (fix_root / "raw_svg" / "t1.svg").write_text(svg_text, encoding="utf-8")

        task: dict[str, object] = {
            "id": "t1",
            "pack": "figure",
            "required_terms": ["ALPHA_LABEL"],
            "min_font_px": 8.0,
            "oracle_opts": {},
            "dxf_checks": None,
            "assets": [],
            "sculta_fixture": "sculta/t1.pipe",
            "raw_svg_fixture": "raw_svg/t1.svg",
            "d2_fixture": None,
            "dot_fixture": None,
            "ezdxf_fixture": None,
        }

        dxf_template: Path | None = None
        dxf_wrong_template: Path | None = None
        if include_ezdxf:
            import ezdxf

            def _write_dxf(target: Path, text_label: str) -> None:
                doc = ezdxf.new("R2010")
                doc.header["$INSUNITS"] = 4
                msp = doc.modelspace()
                msp.add_lwpolyline([(0, 0), (100, 0), (100, 50), (0, 50)], close=True)
                msp.add_text(text_label, height=5.0).set_placement((10, 20))
                doc.header["$EXTMIN"] = (-5.0, -5.0, 0.0)
                doc.header["$EXTMAX"] = (105.0, 55.0, 0.0)
                msp.dxf.extmin = (-5.0, -5.0, 0.0)
                msp.dxf.extmax = (105.0, 55.0, 0.0)
                doc.saveas(str(target))

            dxf_template = tdir / "template.dxf"
            dxf_wrong_template = tdir / "template_wrong.dxf"
            _write_dxf(dxf_template, "ALPHA_LABEL")
            _write_dxf(dxf_wrong_template, "WRONG")

            (fix_root / "ezdxf").mkdir(parents=True)
            (fix_root / "ezdxf" / "t1.py").write_text(ezdxf_body, encoding="utf-8")
            task["pack"] = "cad2d"
            task["ezdxf_fixture"] = "ezdxf/t1.py"
            task["dxf_checks"] = {
                "expected_insunits": 4,
                "min_entities": 1,
                "require_closed_contour": True,
                "require_dimensions": False,
                "required_terms": ["ALPHA_LABEL"],
            }

        suite_path = tdir / "suite.json"
        suite_path.write_text(
            json.dumps({"suite": "stub_suite", "version": "1", "tasks": [task]}),
            encoding="utf-8",
        )

        cfg_data: dict[str, object] = {
            "mode": mode,
            "svg_text": svg_text,
            "png_b64": base64.b64encode(_make_1x1_png_bytes()).decode("ascii"),
            "dxf_template": str(dxf_template) if dxf_template else None,
            "dxf_wrong_template": str(dxf_wrong_template) if dxf_wrong_template else None,
        }
        if extra_cfg:
            cfg_data.update(extra_cfg)
        cfg_path = tdir / "stub_cfg.json"
        cfg_path.write_text(json.dumps(cfg_data), encoding="utf-8")

        stub_bin = tdir / "sculta-2d-stub"
        _write_stub_sculta_bin(stub_bin)
        out_path = tdir / "report.json"
        return suite_path, fix_root, stub_bin, cfg_path, out_path

    def test_preflight_exit_2_cases(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sculta_preflight_") as tmp:
            tdir = Path(tmp)
            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(tdir)

            # Invalid numeric flags
            self.assertEqual(gate2_bench_main(["--warm-runs", "-1"]), 2)
            self.assertEqual(gate2_bench_main(["--baseline-runs", "0"]), 2)
            self.assertEqual(gate2_bench_main(["--timeout", "0"]), 2)
            self.assertEqual(gate2_bench_main(["--timeout", "nan"]), 2)

            # Missing suite
            self.assertEqual(gate2_bench_main(["--suite", str(tdir / "missing.json")]), 2)

            # List-root suite
            list_suite = tdir / "list_suite.json"
            list_suite.write_text("[]", encoding="utf-8")
            self.assertEqual(gate2_bench_main(["--suite", str(list_suite)]), 2)

            # Non-executable sculta-bin
            non_exec = tdir / "non_exec_bin"
            non_exec.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
            non_exec.chmod(0o644)
            self.assertEqual(
                gate2_bench_main(
                    [
                        "--suite",
                        str(suite_path),
                        "--fixtures-root",
                        str(fix_root),
                        "--sculta-bin",
                        str(non_exec),
                        "--out",
                        str(out_path),
                    ]
                ),
                2,
            )

            # Missing asset
            bad_asset_suite = tdir / "bad_asset_suite.json"
            data = json.loads(suite_path.read_text(encoding="utf-8"))
            data["tasks"][0]["assets"] = ["assets/nonexistent.svg"]
            bad_asset_suite.write_text(json.dumps(data), encoding="utf-8")
            self.assertEqual(
                gate2_bench_main(
                    [
                        "--suite",
                        str(bad_asset_suite),
                        "--fixtures-root",
                        str(fix_root),
                        "--sculta-bin",
                        str(stub_bin),
                        "--out",
                        str(out_path),
                    ]
                ),
                2,
            )

            # Missing fonts dir
            with mock.patch("runners.gate2_bench.svg_oracle._resolve_fonts_dir", side_effect=FileNotFoundError("no fonts")):
                self.assertEqual(
                    gate2_bench_main(
                        [
                            "--suite",
                            str(suite_path),
                            "--fixtures-root",
                            str(fix_root),
                            "--sculta-bin",
                            str(stub_bin),
                            "--out",
                            str(out_path),
                        ]
                    ),
                    2,
                )

            # Missing external tool on PATH
            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                with mock.patch("runners.gate2_bench.shutil.which", return_value=None):
                    self.assertEqual(
                        gate2_bench_main(
                            [
                                "--suite",
                                str(suite_path),
                                "--fixtures-root",
                                str(fix_root),
                                "--sculta-bin",
                                str(stub_bin),
                                "--out",
                                str(out_path),
                            ]
                        ),
                        2,
                    )

    def test_stub_cold_rc1_returns_3_and_excludes_from_cold_p50(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sculta_cold_rc1_") as tmp:
            tdir = Path(tmp)
            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(tdir, mode="cold_rc1")
            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                rc = gate2_bench_main(
                    [
                        "--suite",
                        str(suite_path),
                        "--fixtures-root",
                        str(fix_root),
                        "--sculta-bin",
                        str(stub_bin),
                        "--warm-runs",
                        "2",
                        "--baseline-runs",
                        "2",
                        "--out",
                        str(out_path),
                    ]
                )
            self.assertEqual(rc, 3)
            report = json.loads(out_path.read_text(encoding="utf-8"))
            sc = report["tasks"][0]["sculta_2d"]
            self.assertEqual(sc["cold_samples_ms"], [])
            self.assertEqual(report["summary"]["sculta_2d"]["cold_p50_ms"], 0.0)
            self.assertEqual(report["summary"]["sculta_2d"]["cold_failed_runs"], 2)
            self.assertIsNone(report["summary"]["ratios"]["cold_speedup_vs_raw_svg_png"])

    def test_stub_warm_is_error_first_middle_last_returns_3(self) -> None:
        for mode in ("warm_is_error_0", "warm_is_error_1", "warm_is_error_2"):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory(prefix="sculta_warm_err_") as tmp:
                    tdir = Path(tmp)
                    suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(tdir, mode=mode)
                    with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                        rc = gate2_bench_main(
                            [
                                "--suite",
                                str(suite_path),
                                "--fixtures-root",
                                str(fix_root),
                                "--sculta-bin",
                                str(stub_bin),
                                "--warm-runs",
                                "3",
                                "--baseline-runs",
                                "1",
                                "--out",
                                str(out_path),
                            ]
                        )
                    self.assertEqual(rc, 3)
                    report = json.loads(out_path.read_text(encoding="utf-8"))
                    self.assertEqual(report["summary"]["sculta_2d"]["warm_failed_runs"], 1)
                    self.assertEqual(report["summary"]["sculta_2d"]["internal_passed"], 0)
                    self.assertEqual(len(report["tasks"][0]["sculta_2d"]["warm_samples_ms"]), 2)

    def test_stub_bad_and_missing_inline_png_return_3(self) -> None:
        for mode in ("warm_bad_png", "warm_missing_png"):
            with self.subTest(mode=mode):
                with tempfile.TemporaryDirectory(prefix="sculta_png_") as tmp:
                    tdir = Path(tmp)
                    suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(tdir, mode=mode)
                    with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                        rc = gate2_bench_main(
                            [
                                "--suite",
                                str(suite_path),
                                "--fixtures-root",
                                str(fix_root),
                                "--sculta-bin",
                                str(stub_bin),
                                "--warm-runs",
                                "2",
                                "--baseline-runs",
                                "1",
                                "--out",
                                str(out_path),
                            ]
                        )
                    self.assertEqual(rc, 3)
                    report = json.loads(out_path.read_text(encoding="utf-8"))
                    sc = report["tasks"][0]["sculta_2d"]
                    self.assertEqual(sc["warm_samples_ms"], [])
                    self.assertFalse(sc["internal_ok"])
                    self.assertFalse(sc["sidecar_ok"])
                    self.assertEqual(len(sc["warm_errors"]), 2)
                    # Cold run succeeded and produced valid SVG, so oracle_ok reflects measured cold_0.
                    self.assertTrue(sc["oracle_ok"])

    def test_stub_mcp_crash_after_tools_list_returns_3(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sculta_crash_") as tmp:
            tdir = Path(tmp)
            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(
                tdir, mode="crash_after_tools_list"
            )
            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                rc = gate2_bench_main(
                    [
                        "--suite",
                        str(suite_path),
                        "--fixtures-root",
                        str(fix_root),
                        "--sculta-bin",
                        str(stub_bin),
                        "--warm-runs",
                        "1",
                        "--baseline-runs",
                        "1",
                        "--out",
                        str(out_path),
                    ]
                )
            self.assertEqual(rc, 3)

    def test_stub_mcp_hang_times_out_exit_3_and_cleans_tmpdir(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sculta_hang_") as tmp:
            tdir = Path(tmp)
            iso_tmp = tdir / "iso_tmp"
            iso_tmp.mkdir()
            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(tdir, mode="mcp_hang")
            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path), "TMPDIR": str(iso_tmp)}):
                with mock.patch.object(tempfile, "tempdir", str(iso_tmp)):
                    rc = gate2_bench_main(
                        [
                            "--suite",
                            str(suite_path),
                            "--fixtures-root",
                            str(fix_root),
                            "--sculta-bin",
                            str(stub_bin),
                            "--warm-runs",
                            "1",
                            "--baseline-runs",
                            "1",
                            "--timeout",
                            "1.5",
                            "--out",
                            str(out_path),
                        ]
                    )
            self.assertEqual(rc, 3)
            leftovers = list(iso_tmp.glob("sculta_gate2_run_*"))
            self.assertEqual(leftovers, [], f"leaked temp dirs: {leftovers}")

    def test_stub_hung_baseline_ezdxf_continues_and_exits_0(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sculta_ez_hang_") as tmp:
            tdir = Path(tmp)
            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(
                tdir,
                include_ezdxf=True,
                ezdxf_body="import time\ntime.sleep(30.0)\n",
                mode="ok",
            )
            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                rc = gate2_bench_main(
                    [
                        "--suite",
                        str(suite_path),
                        "--fixtures-root",
                        str(fix_root),
                        "--sculta-bin",
                        str(stub_bin),
                        "--warm-runs",
                        "1",
                        "--baseline-runs",
                        "1",
                        "--timeout",
                        "1.5",
                        "--out",
                        str(out_path),
                    ]
                )
            self.assertEqual(rc, 0)
            report = json.loads(out_path.read_text(encoding="utf-8"))
            ez = report["tasks"][0]["python_ezdxf"]
            self.assertFalse(ez["oracle_ok"])
            self.assertEqual(ez["samples_ms"], [])
            self.assertTrue(any(e.get("code") == "TIMEOUT" for e in ez["oracle_errors"]))
            self.assertIsNone(report["summary"]["ratios"]["warm_speedup_vs_python_ezdxf"])
            self.assertIsNone(report["summary"]["ratios"]["cold_speedup_vs_python_ezdxf"])

    def test_c2_multi_trial_svg_and_dxf_grading_and_control(self) -> None:
        # Clean identical-output control -> exit 0
        with tempfile.TemporaryDirectory(prefix="sculta_c2_ok_") as tmp:
            tdir = Path(tmp)
            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(
                tdir, include_ezdxf=True, ezdxf_body="raise SystemExit(1)\n", mode="ok"
            )
            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                rc = gate2_bench_main(
                    [
                        "--suite", str(suite_path),
                        "--fixtures-root", str(fix_root),
                        "--sculta-bin", str(stub_bin),
                        "--warm-runs", "2",
                        "--baseline-runs", "2",
                        "--out", str(out_path),
                    ]
                )
            self.assertEqual(rc, 0)
            report = json.loads(out_path.read_text(encoding="utf-8"))
            sc = report["tasks"][0]["sculta_2d"]
            self.assertTrue(sc["oracle_ok"])
            self.assertTrue(sc["dxf_oracle_ok"])

        # Wrong label in ONLY warm_0, ONLY warm_1, ONLY cold_0 for BOTH SVG and DXF
        svg_cases = [
            ("warm_wrong_svg_0", "warm_0"),
            ("warm_wrong_svg_1", "warm_1"),
            ("cold_wrong_svg_0", "cold_0"),
        ]
        for mode, expected_run in svg_cases:
            with self.subTest(kind="svg", mode=mode):
                with tempfile.TemporaryDirectory(prefix="sculta_c2_svg_") as tmp:
                    tdir = Path(tmp)
                    suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(
                        tdir, include_ezdxf=True, ezdxf_body="raise SystemExit(1)\n", mode=mode
                    )
                    with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                        rc = gate2_bench_main(
                            [
                                "--suite", str(suite_path),
                                "--fixtures-root", str(fix_root),
                                "--sculta-bin", str(stub_bin),
                                "--warm-runs", "2",
                                "--baseline-runs", "2",
                                "--out", str(out_path),
                            ]
                        )
                    self.assertEqual(rc, 3)
                    report = json.loads(out_path.read_text(encoding="utf-8"))
                    sc = report["tasks"][0]["sculta_2d"]
                    self.assertFalse(sc["oracle_ok"])
                    self.assertEqual(
                        {e.get("run") for e in sc["oracle_errors"]},
                        {expected_run},
                        f"expected only {expected_run} in {sc['oracle_errors']}",
                    )

        dxf_cases = [
            ("warm_wrong_dxf_0", "warm_0"),
            ("warm_wrong_dxf_1", "warm_1"),
            ("cold_wrong_dxf_0", "cold_0"),
        ]
        for mode, expected_run in dxf_cases:
            with self.subTest(kind="dxf", mode=mode):
                with tempfile.TemporaryDirectory(prefix="sculta_c2_dxf_") as tmp:
                    tdir = Path(tmp)
                    suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(
                        tdir, include_ezdxf=True, ezdxf_body="raise SystemExit(1)\n", mode=mode
                    )
                    with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                        rc = gate2_bench_main(
                            [
                                "--suite", str(suite_path),
                                "--fixtures-root", str(fix_root),
                                "--sculta-bin", str(stub_bin),
                                "--warm-runs", "2",
                                "--baseline-runs", "2",
                                "--out", str(out_path),
                            ]
                        )
                    self.assertEqual(rc, 3)
                    report = json.loads(out_path.read_text(encoding="utf-8"))
                    sc = report["tasks"][0]["sculta_2d"]
                    self.assertFalse(sc["dxf_oracle_ok"])
                    self.assertEqual(
                        {e.get("run") for e in sc["dxf_oracle_errors"]},
                        {expected_run},
                        f"expected only {expected_run} in {sc['dxf_oracle_errors']}",
                    )

        # All-warm-failed -> exit 3
        with tempfile.TemporaryDirectory(prefix="sculta_c2_allwarm_") as tmp:
            tdir = Path(tmp)
            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(
                tdir, mode="all_warm_fail"
            )
            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                rc = gate2_bench_main(
                    [
                        "--suite", str(suite_path),
                        "--fixtures-root", str(fix_root),
                        "--sculta-bin", str(stub_bin),
                        "--warm-runs", "2",
                        "--baseline-runs", "1",
                        "--out", str(out_path),
                    ]
                )
            self.assertEqual(rc, 3)
            report = json.loads(out_path.read_text(encoding="utf-8"))
            sc = report["tasks"][0]["sculta_2d"]
            self.assertEqual(sc["warm_samples_ms"], [])
            self.assertFalse(sc["internal_ok"])
            self.assertFalse(sc["sidecar_ok"])

    def test_c3_sidecar_bounds_missing_and_null_fail_warm_and_cold(self) -> None:
        # Clean 2-export (.svg/.png) control -> exit 0
        with tempfile.TemporaryDirectory(prefix="sculta_c3_2exp_") as tmp:
            tdir = Path(tmp)
            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(tdir, mode="ok")
            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                rc = gate2_bench_main(
                    [
                        "--suite", str(suite_path),
                        "--fixtures-root", str(fix_root),
                        "--sculta-bin", str(stub_bin),
                        "--warm-runs", "1",
                        "--baseline-runs", "1",
                        "--out", str(out_path),
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(out_path.read_text(encoding="utf-8"))["tasks"][0]["sculta_2d"]["sidecar_ok"])

        for phase in ("warm", "cold"):
            for ext in ("svg", "png", "dxf"):
                for bounds_mode in ("omit", "null"):
                    with self.subTest(phase=phase, ext=ext, bounds=bounds_mode):
                        with tempfile.TemporaryDirectory(prefix="sculta_c3_bad_") as tmp:
                            tdir = Path(tmp)
                            suite_path, fix_root, stub_bin, cfg_path, out_path = self._build_sandbox(
                                tdir,
                                include_ezdxf=True,
                                ezdxf_body="raise SystemExit(1)\n",
                                mode="ok",
                                extra_cfg={
                                    "sidecar_bad_phase": phase,
                                    "sidecar_bad_ext": ext,
                                    "sidecar_bad_bounds": bounds_mode,
                                },
                            )
                            with mock.patch.dict(os.environ, {"GATE2_STUB_CONFIG": str(cfg_path)}):
                                rc = gate2_bench_main(
                                    [
                                        "--suite", str(suite_path),
                                        "--fixtures-root", str(fix_root),
                                        "--sculta-bin", str(stub_bin),
                                        "--warm-runs", "1",
                                        "--baseline-runs", "1",
                                        "--out", str(out_path),
                                    ]
                                )
                            self.assertEqual(rc, 3)
                            report = json.loads(out_path.read_text(encoding="utf-8"))
                            sc = report["tasks"][0]["sculta_2d"]
                            self.assertFalse(sc["sidecar_ok"])
                            expected_run = f"{phase}_0"
                            self.assertTrue(
                                any(
                                    f["run"] == expected_run and f["artifact"].endswith(f".{ext}")
                                    for f in sc["sidecar_failures"]
                                ),
                                f"expected failure for {expected_run} *.{ext} in {sc['sidecar_failures']}",
                            )

    def test_c4_preflight_invalid_oracle_and_dxf_opts_exit_2_no_traceback(self) -> None:
        suite_data = json.loads(SUITE_25_PATH.read_text(encoding="utf-8"))
        by_id = {t["id"]: t for t in suite_data["tasks"]}

        cases = [
            ("wire_03_min_target_px_zero", by_id["wire_03_mobile_checkout"], "oracle_opts", "min_target_px", 0),
            ("cad_03_min_entities_neg", by_id["cad_03_exploded_3d_proj"], "dxf_checks", "min_entities", -1),
        ]
        for label, task_tmpl, section, key, bad_val in cases:
            with self.subTest(case=label):
                with tempfile.TemporaryDirectory(prefix="sculta_c4_") as tmp:
                    tdir = Path(tmp)
                    task = json.loads(json.dumps(task_tmpl))
                    task[section][key] = bad_val
                    suite_path = tdir / "bad_suite.json"
                    suite_path.write_text(
                        json.dumps({"suite": "c4", "version": "1", "tasks": [task]}),
                        encoding="utf-8",
                    )
                    stderr_buf = io.StringIO()
                    with contextlib.redirect_stderr(stderr_buf):
                        rc = gate2_bench_main(
                            [
                                "--suite", str(suite_path),
                                "--fixtures-root", str(ROOT / "fixtures" / "gate2"),
                                "--out", str(tdir / "report.json"),
                            ]
                        )
                    self.assertEqual(rc, 2)
                    err_text = stderr_buf.getvalue()
                    self.assertNotIn("Traceback", err_text)
                    self.assertIn(f"{section}.{key}", err_text)

    def test_p1_4_cad03_projection_bore_lwpolyline_matches_ortho_svg(self) -> None:
        import xml.etree.ElementTree as ET
        import ezdxf

        svg_path = ROOT / "fixtures" / "gate2" / "assets" / "part_bracket_ortho.svg"
        svg_root = ET.fromstring(svg_path.read_text(encoding="utf-8"))
        vb = [float(x) for x in svg_root.attrib["viewBox"].split()]
        svg_h = vb[3]

        def _parse_poly_path(d_attr: str) -> list[tuple[float, float]]:
            tokens = re.findall(r"[MLZmlz]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d_attr)
            pts: list[tuple[float, float]] = []
            i = 0
            while i < len(tokens):
                tok = tokens[i]
                if tok in ("M", "L"):
                    pts.append((float(tokens[i + 1]), svg_h - float(tokens[i + 2])))
                    i += 3
                elif tok in ("Z", "z"):
                    i += 1
                else:
                    raise AssertionError(f"unexpected SVG path command {tok!r} in {d_attr}")
            return pts

        svg_bores: list[list[tuple[float, float]]] = []
        for elem in svg_root.iter():
            if elem.tag.endswith("path"):
                pts = _parse_poly_path(elem.attrib["d"])
                if len(pts) > 4:
                    svg_bores.append(pts)
        self.assertEqual(len(svg_bores), 2, "expected 2 bore paths in part_bracket_ortho.svg")

        with tempfile.TemporaryDirectory(prefix="sculta_p14_") as tmp:
            dxf_out = Path(tmp) / "cad03.dxf"
            proc = subprocess.run(
                [sys.executable, str(ROOT / "fixtures" / "gate2" / "ezdxf" / "cad_03_exploded_3d_proj.py"), str(dxf_out)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"cad_03 generator failed: {proc.stderr}")
            doc = ezdxf.readfile(str(dxf_out))
            msp = doc.modelspace()

            proj_polys = list(msp.query('LWPOLYLINE[layer=="PROJECTION"]'))
            # Outer PROJECTION rectangle defines local-mm origin.
            rect_polys = [p for p in proj_polys if len(p.get_points("xy")) == 4]
            self.assertGreaterEqual(len(rect_polys), 1, "missing outer PROJECTION rectangle")
            outer_pts = max(
                (list(p.get_points("xy")) for p in rect_polys),
                key=lambda pts: (max(x for x, _ in pts) - min(x for x, _ in pts))
                * (max(y for _, y in pts) - min(y for _, y in pts)),
            )
            ox = min(float(x) for x, _ in outer_pts)
            oy = min(float(y) for _, y in outer_pts)

            dxf_bores = [
                [(float(x) - ox, float(y) - oy) for x, y in p.get_points("xy")]
                for p in proj_polys
                if len(p.get_points("xy")) > 4
            ]
            self.assertEqual(
                len(dxf_bores),
                2,
                "waiting on P24-M3R2-W2: cad_03 PROJECTION bores must be LWPOLYLINEs matching part_bracket_ortho.svg (not CIRCLEs)",
            )

            def _centroid(pts: list[tuple[float, float]]) -> tuple[float, float]:
                return (
                    sum(p[0] for p in pts) / len(pts),
                    sum(p[1] for p in pts) / len(pts),
                )

            svg_sorted = sorted(svg_bores, key=_centroid)
            dxf_sorted = sorted(dxf_bores, key=_centroid)
            for idx, (s_pts, d_pts) in enumerate(zip(svg_sorted, dxf_sorted)):
                self.assertEqual(len(d_pts), len(s_pts), f"bore {idx} vertex count mismatch")
                max_err = max(
                    min(math.hypot(dx - sx, dy - sy) for sx, sy in s_pts)
                    for dx, dy in d_pts
                )
                self.assertLess(
                    max_err,
                    1e-3,
                    f"bore {idx} vertex max deviation {max_err:.6f} mm >= 1e-3 mm",
                )

    def test_p2_1_cad_hatch_excludes_all_bore_circles(self) -> None:
        import ezdxf
        from ezdxf.render import hatching as ezdxf_hatching

        def _seg_point_dist(
            p0: tuple[float, float],
            p1: tuple[float, float],
            cx: float,
            cy: float,
        ) -> float:
            dx, dy = p1[0] - p0[0], p1[1] - p0[1]
            l2 = dx * dx + dy * dy
            if l2 <= 1e-18:
                return math.hypot(p0[0] - cx, p0[1] - cy)
            t = max(0.0, min(1.0, ((cx - p0[0]) * dx + (cy - p0[1]) * dy) / l2))
            return math.hypot(p0[0] + t * dx - cx, p0[1] + t * dy - cy)

        for script_name in (
            "cad_01_mounting_bracket.py",
            "cad_03_exploded_3d_proj.py",
            "cad_04_flange_bolt_circle.py",
        ):
            with self.subTest(fixture=script_name):
                with tempfile.TemporaryDirectory(prefix="sculta_p21_") as tmp:
                    dxf_out = Path(tmp) / f"{script_name}.dxf"
                    proc = subprocess.run(
                        [sys.executable, str(ROOT / "fixtures" / "gate2" / "ezdxf" / script_name), str(dxf_out)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(proc.returncode, 0, f"{script_name} failed: {proc.stderr}")
                    doc = ezdxf.readfile(str(dxf_out))
                    msp = doc.modelspace()
                    bores = [
                        (float(c.dxf.center.x), float(c.dxf.center.y), float(c.dxf.radius))
                        for c in msp.query('CIRCLE[layer=="OUTLINE"]')
                    ]
                    self.assertGreater(len(bores), 0, f"{script_name} expected OUTLINE bore circles")
                    hatches = list(msp.query("HATCH"))
                    self.assertGreater(len(hatches), 0, f"{script_name} expected HATCH entity")

                    violations: list[tuple[tuple[float, float, float], float]] = []
                    for h in hatches:
                        for p0, p1 in ezdxf_hatching.hatch_entity(h, filter_text_boxes=False):
                            a = (float(p0.x), float(p0.y))
                            b = (float(p1.x), float(p1.y))
                            for bore in bores:
                                cx, cy, r = bore
                                d = _seg_point_dist(a, b, cx, cy)
                                if d < r - 1e-3:
                                    violations.append((bore, d))
                    self.assertEqual(
                        violations,
                        [],
                        f"waiting on P24-M3R2-W2: {script_name} has {len(violations)} hatch stroke(s) inside bore circle(s); first={violations[0] if violations else None}",
                    )


if __name__ == "__main__":
    unittest.main()
