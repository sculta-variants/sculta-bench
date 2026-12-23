import io
import json
import os
import stat
import tempfile
import threading
import unittest
import zipfile
from collections import Counter
from pathlib import Path
from unittest import mock

from oracles.pdf_oracle import RgbImage, decode_png_rgb
from runners.gate1_agent_panel import (
    STRATIFIED_8_TASK_IDS,
    aggregate_agent_panel,
    build_panel_manifest,
    main as panel_main,
    reparse_panel_entries,
    reuse_baselines_from_manifest,
    run_judge_phase,
    run_panel_entries,
)
from runners.panel_media import (
    build_blind_packages,
    compose_contact_sheet,
    encode_png_rgb,
    render_artifact_contact_sheet,
)
from runners.panel_providers import (
    DEFAULT_PROVIDER_MODELS,
    FAST_PROVIDER_MODELS,
    _extract_json_from_response,
    build_agy_cmd,
    build_claude_cmd,
    build_codex_cmd,
    build_judge_schema,
    build_task_prompt,
    parse_agy_output,
    parse_claude_stream,
    parse_codex_jsonl,
    run_blind_judge,
)

ROOT = Path(__file__).resolve().parent.parent
SUITE_20_PATH = ROOT / "suites" / "gate1_doc_20.json"


def _minimal_pdf_bytes(text: str = "Gate1 Test Smoke RequiredTerms") -> bytes:
    # Valid single-page Type-1 Helvetica PDF readable cleanly by Poppler pdftotext & pdftoppm
    stream = f"BT /F1 14 Tf 54 480 Td ({text}) Tj ET".encode("latin1")
    objs = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 960 540] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >> endobj\n",
        b"4 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
        (
            f"5 0 obj << /Length {len(stream)} >> stream\n".encode("ascii")
            + stream
            + b"\nendstream endobj\n"
        ),
    ]
    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer << /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(buf)


def _minimal_pptx_bytes(text: str = "Deterministic Typst Runway Gate") -> bytes:
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "ppt/presentation.xml",
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
            '<p:sldSz cx="12192000" cy="6858000"/>'
            "</p:presentation>",
        )
        zf.writestr(
            "ppt/slides/slide1.xml",
            f'<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            f'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            f"<p:cSld><p:spTree><p:sp><p:spPr>"
            f'<a:xfrm><a:off x="914400" y="914400"/><a:ext cx="9144000" cy="1828800"/></a:xfrm>'
            f"</p:spPr><p:txBody><a:bodyPr/><a:lstStyle/>"
            f'<a:p><a:r><a:rPr sz="1600"><a:solidFill><a:srgbClr val="0F172A"/></a:solidFill></a:rPr>'
            f"<a:t>{text}</a:t></a:r></a:p>"
            f"</p:txBody></p:sp></p:spTree></p:cSld></p:sld>",
        )
    return bio.getvalue()


class Gate1PanelDriverTests(unittest.TestCase):
    def test_stratified_8_coverage_and_manifest_shape(self) -> None:
        self.assertEqual(len(STRATIFIED_8_TASK_IDS), 8)
        manifest = build_panel_manifest(suite_path=SUITE_20_PATH, subset="stratified-8")
        tasks = manifest["tasks"]
        self.assertEqual(len(tasks), 8)
        self.assertEqual(len(manifest["runs"]), 8 * 3 * 3)

        cats = Counter(t["category"] for t in tasks)
        self.assertEqual(
            dict(cats),
            {
                "Executive / Pitch Slides (16:9)": 2,
                "Data & Comparison Decks": 2,
                "Technical Briefs & Specs (Letter/A4)": 2,
                "Posters & One-Pagers": 2,
            },
        )
        formats = {t["format"] for t in tasks}
        self.assertEqual(formats, {"deck-16x9", "deck-4x3", "letter", "a4", "poster-a1"})
        themes = {t["theme"] for t in tasks}
        self.assertEqual(themes, {"slate-light", "slate-dark"})
        self.assertIn("poster_04_release_onepager", [t["id"] for t in tasks])

    def test_prompts_have_no_oracle_or_fixture_leak_and_cmds_isolate_mcp(self) -> None:
        suite = json.loads(SUITE_20_PATH.read_text(encoding="utf-8"))
        task = suite["tasks"][0]
        bins = {
            "sculta_bin": "/usr/local/bin/sculta-doc",
            "chrome_bin": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "pptx_py": "/tmp/venv/bin/python3",
        }
        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            (wd / "assets").mkdir()
            (wd / "assets" / "latency_chart.svg").write_text("<svg/>", encoding="utf-8")

            for tool in ("sculta-doc", "chrome-html", "python-pptx"):
                prompt = build_task_prompt(task, tool, wd, bins)
                low = prompt.lower()
                self.assertNotIn("pdf_oracle", low)
                self.assertNotIn("pptx_oracle", low)
                self.assertNotIn("fixtures/gate1", low)
                self.assertIn("latency_chart.svg", prompt)

            mcp_cfg = wd / "mcp.json"
            c_sculta = build_claude_cmd(prompt="hi", model="claude-opus-5-5", mcp_config_path=mcp_cfg)
            self.assertIn("--strict-mcp-config", c_sculta)
            self.assertIn("--output-format", c_sculta)
            self.assertIn("stream-json", c_sculta)

            cx_sculta = build_codex_cmd(
                prompt="hi",
                model="gpt-6.3-astra",
                workdir=wd,
                sculta_bin=bins["sculta_bin"],
                attach_sculta_mcp=True,
            )
            self.assertIn("--ignore-user-config", cx_sculta)
            self.assertIn("--dangerously-bypass-approvals-and-sandbox", cx_sculta)
            self.assertTrue(any("mcp_servers.sculta_doc.command" in x for x in cx_sculta))

            cx_sandbox = build_codex_cmd(
                prompt="hi",
                model="gpt-6.3-astra",
                workdir=wd,
                sandbox_mode="workspace-write",
            )
            self.assertIn("workspace-write", cx_sandbox)
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", cx_sandbox)

            cx_base = build_codex_cmd(
                prompt="hi",
                model="gpt-6.3-astra",
                workdir=wd,
                sculta_bin=bins["sculta_bin"],
                attach_sculta_mcp=False,
            )
            self.assertFalse(any("mcp_servers.sculta_doc" in x for x in cx_base))

            agy_cmd = build_agy_cmd(prompt="hi", model="gemini-4-neon-high", timeout_sec=180)
            self.assertIn("--output-format", agy_cmd)
            self.assertIn("--disable-slash-commands", agy_cmd)
            self.assertIn("--no-server", agy_cmd)

    def test_parsers_extract_tokens_turns_repairs_and_guardrails(self) -> None:
        claude_ndjson = "\n".join(
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {"type": "tool_use", "name": "mcp__sculta_doc__eval", "input": {"code": "a"}},
                                {"type": "tool_use", "name": "mcp__sculta_doc__eval", "input": {"code": "b"}},
                            ]
                        },
                    }
                ),
                json.dumps(
                    {
                        "type": "result",
                        "num_turns": 4,
                        "total_cost_usd": 0.123,
                        "is_error": False,
                        "modelUsage": {"claude-opus-5-5": {"inputTokens": 4000, "outputTokens": 950}},
                    }
                ),
            ]
        )
        c_res = parse_claude_stream(claude_ndjson, "sculta-doc")
        self.assertEqual(c_res["completion_tokens"], 950)
        self.assertEqual(c_res["turns"], 4)
        self.assertEqual(c_res["build_calls"], 2)
        self.assertEqual(c_res["repair_turns"], 1)
        self.assertAlmostEqual(c_res["cost_usd"], 0.123, places=4)
        self.assertEqual(c_res["guardrail_errors"], [])

        # Baseline invoking forbidden sculta triggers guardrail error
        codex_jsonl = "\n".join(
            [
                json.dumps({"type": "turn.started"}),
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {"type": "command_execution", "command": "chrome --print-to-pdf=out.pdf index.html"},
                    }
                ),
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {"type": "command_execution", "command": "chrome --print-to-pdf=out.pdf index.html"},
                    }
                ),
                json.dumps(
                    {
                        "type": "turn.completed",
                        "usage": {"input_tokens": 5000, "cached_input_tokens": 2000, "output_tokens": 1800},
                    }
                ),
            ]
        )
        cx_res = parse_codex_jsonl(codex_jsonl, "chrome-html", model="gpt-6.3-astra")
        self.assertEqual(cx_res["completion_tokens"], 1800)
        self.assertEqual(cx_res["build_calls"], 2)
        self.assertEqual(cx_res["repair_turns"], 1)
        self.assertTrue(cx_res["cost_estimated"])
        self.assertEqual(cx_res["guardrail_errors"], [])

        codex_cheat = json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "mcp_tool_call", "server": "sculta", "tool": "eval", "arguments": {}},
            }
        )
        cheat_res = parse_codex_jsonl(codex_cheat, "python-pptx")
        self.assertEqual(len(cheat_res["guardrail_errors"]), 1)

        # Antigravity fallback estimation when usage block absent
        agy_out = "\n".join(
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {"content": [{"type": "text", "text": "Building deck now with four slides."}]},
                    }
                ),
                json.dumps({"type": "result", "num_turns": 3, "is_error": False}),
            ]
        )
        a_res = parse_agy_output(agy_out, "chrome-html")
        self.assertTrue(a_res["tokens_estimated"])
        self.assertGreater(a_res["completion_tokens"], 5)
        self.assertEqual(a_res["turns"], 3)

    def test_guardrail_prose_vs_cli_agy_step_schema_claude_timeout_and_fences(self) -> None:
        # Prose "Sculta-Doc v1.0" inside Write or heredoc must NOT flag baseline runs.
        claude_prose = "\n".join(
            [
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "id": "m1",
                            "usage": {"input_tokens": 100, "output_tokens": 40},
                            "content": [
                                {"type": "tool_use", "name": "Write", "input": {"content": "<h1>Sculta-Doc v1.0</h1>"}},
                                {"type": "tool_use", "name": "Bash", "input": {"command": "cat > index.html <<'EOF'\n<p>Sculta-Doc v1.0</p>\nEOF"}},
                            ],
                        },
                    }
                ),
                # Duplicate message id with updated partial usage keeps max (deduped)
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "id": "m1",
                            "usage": {"input_tokens": 100, "output_tokens": 90},
                            "content": [],
                        },
                    }
                ),
            ]
        )
        cp = parse_claude_stream(claude_prose, "chrome-html")
        self.assertEqual(cp["guardrail_errors"], [])
        self.assertEqual(cp["completion_tokens"], 90)
        self.assertEqual(cp["turns"], 1)
        self.assertTrue(cp["is_error"])

        # Actual CLI invocation of sculta-doc eval MUST still flag baseline runs.
        codex_cli_cheat = json.dumps(
            {
                "type": "item.completed",
                "item": {"type": "command_execution", "command": "/usr/local/bin/sculta-doc eval doc.typ --out output.pdf"},
            }
        )
        self.assertEqual(len(parse_codex_jsonl(codex_cli_cheat, "chrome-html")["guardrail_errors"]), 1)

        # Native agy stream-json schema (step_update + result) — completed & timed out
        agy_steps = "\n".join(
            [
                json.dumps({"event": "init", "init": {"model": "gemini-4-neon-high"}}),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "step_index": 1,
                            "state": "DONE",
                            "step_type": "agent_response",
                            "usage": {"input_tokens": 1000, "output_tokens": 300, "cache_read_tokens": 200},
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
                            "tool_info": {"parameters": {"CommandLine": "sculta-doc eval doc.typ --out output.pdf"}},
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "step_index": 3,
                            "state": "DONE",
                            "step_type": "agent_response",
                            "usage": {"input_tokens": 500, "output_tokens": 200, "cache_read_tokens": 1000},
                        },
                    }
                ),
                json.dumps(
                    {
                        "event": "step_update",
                        "step_update": {
                            "step_index": 4,
                            "state": "DONE",
                            "step_type": "tool",
                            "tool_name": "run_command",
                            "tool_info": {"parameters": {"CommandLine": "sculta-doc eval doc.typ --out output.pdf"}},
                        },
                    }
                ),
            ]
        )
        # Timed-out stream (no result event) keeps summed step tokens & real turns/repairs
        agy_tout = parse_agy_output(agy_steps, "sculta-doc")
        self.assertEqual(agy_tout["completion_tokens"], 500)
        self.assertEqual(agy_tout["turns"], 2)
        self.assertEqual(agy_tout["build_calls"], 2)
        self.assertEqual(agy_tout["repair_turns"], 1)
        self.assertFalse(agy_tout["tokens_estimated"])

        agy_done_line = json.dumps(
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "num_turns": 1,
                    "usage": {"input_tokens": 1500, "output_tokens": 650, "cache_read_tokens": 1200},
                    "response": "Done.",
                },
            }
        )
        agy_done = parse_agy_output(agy_steps + "\n" + agy_done_line, "sculta-doc")
        self.assertEqual(agy_done["completion_tokens"], 650)
        self.assertEqual(agy_done["turns"], 2)
        self.assertEqual(agy_done["repair_turns"], 1)
        self.assertFalse(agy_done["is_error"])

        # Fenced JSON inside agy result.response unwraps cleanly
        fenced_envelope = json.dumps(
            {
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": "```json\n{\"candidates\": {\"A\": {\"overall\": 4.2}}, \"ranking\": [\"A\"]}\n```",
                },
            }
        )
        verdict = _extract_json_from_response("agy", fenced_envelope, None)
        self.assertEqual(verdict["ranking"], ["A"])
        self.assertEqual(verdict["candidates"]["A"]["overall"], 4.2)

    def test_reparse_preserves_blind_scores_and_refreshes_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            manifest_path = td_p / "manifest.json"
            rk = "exec_04_product_launch__claude__chrome-html"
            art_dir = td_p / "artifacts" / rk
            log_dir = td_p / "logs" / rk
            tr_dir = td_p / "transcripts"
            art_dir.mkdir(parents=True)
            log_dir.mkdir(parents=True)
            tr_dir.mkdir(parents=True)

            pdf_path = art_dir / "output.pdf"
            pdf_path.write_bytes(_minimal_pdf_bytes("Launch Sculta-Doc Architecture Milestones Benchmarks"))
            (log_dir / "stdout.jsonl").write_text(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "id": "x1",
                            "content": [
                                {"type": "tool_use", "name": "Write", "input": {"content": "Sculta-Doc v1.0"}}
                            ],
                        },
                    }
                )
                + "\n"
                + json.dumps(
                    {
                        "type": "result",
                        "num_turns": 3,
                        "total_cost_usd": 0.05,
                        "is_error": False,
                        "modelUsage": {"claude-opus-5-5": {"inputTokens": 500, "outputTokens": 420}},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            manifest = {
                "suite": "gate1_doc_20",
                "tasks": [
                    {
                        "id": "exec_04_product_launch",
                        "category": "Executive / Pitch Slides (16:9)",
                        "format": "deck-16x9",
                        "min_pages": 1,
                        "min_font_pt": 11.0,
                        "required_terms": ["Launch", "Sculta-Doc"],
                    }
                ],
                "runs": [
                    {
                        "run_key": rk,
                        "task_id": "exec_04_product_launch",
                        "category": "Executive / Pitch Slides (16:9)",
                        "provider": "claude",
                        "model": "claude-opus-5-5",
                        "tool": "chrome-html",
                        "status": "completed",
                        "completion_tokens": 99999,
                        "degenerate": True,
                        "oracle_passed": False,
                        "blind_scores": [4.3],
                        "blind_details": [{"judge_provider": "codex", "overall": 4.3}],
                        "artifact_path": str(pdf_path),
                    }
                ],
            }
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            res = reparse_panel_entries(manifest_path)
            self.assertEqual(res["reparsed_logs"], 1)
            updated = json.loads(manifest_path.read_text(encoding="utf-8"))["runs"][0]
            self.assertEqual(updated["completion_tokens"], 420)
            self.assertFalse(updated["degenerate"])
            self.assertTrue(updated["oracle_passed"])
            self.assertEqual(updated["blind_scores"], [4.3])

    def test_contact_sheet_png_and_blind_packaging(self) -> None:
        red = RgbImage(width=80, height=60, pixels=bytes([200, 40, 40]) * (80 * 60))
        blue = RgbImage(width=80, height=60, pixels=bytes([40, 80, 210]) * (80 * 60))
        sheet = compose_contact_sheet([red, blue])
        encoded = encode_png_rgb(sheet)
        decoded = decode_png_rgb(encoded)
        self.assertEqual((decoded.width, decoded.height), (sheet.width, sheet.height))

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            pdf_p = td_p / "sample.pdf"
            pdf_p.write_bytes(_minimal_pdf_bytes("Deterministic Typst Runway Gate"))
            out_png = td_p / "sheet.png"
            render_res = render_artifact_contact_sheet(pdf_p, "sculta-doc", out_png)
            self.assertTrue(render_res["ok"])
            self.assertTrue(out_png.is_file())

            # Blind packages anonymize tool names completely in review_sheet.html
            fake_png_b = td_p / "b.png"
            fake_png_b.write_bytes(encoded)
            fake_manifest = {
                "suite": "test",
                "tasks": [
                    {
                        "id": "exec_01_seed_pitch",
                        "category": "Executive",
                        "format": "deck-16x9",
                        "theme": "slate-light",
                        "min_pages": 1,
                        "prompt": "Seed pitch",
                        "required_terms": ["Gate"],
                    }
                ],
                "runs": [
                    {"task_id": "exec_01_seed_pitch", "provider": "claude", "tool": "sculta-doc", "contact_sheet_png": str(out_png)},
                    {"task_id": "exec_01_seed_pitch", "provider": "claude", "tool": "chrome-html", "contact_sheet_png": str(fake_png_b)},
                ],
            }
            key_path = build_blind_packages(fake_manifest, td_p / "blind")
            key_data = json.loads(key_path.read_text(encoding="utf-8"))
            self.assertEqual(len(key_data["packages"]), 1)
            self.assertEqual(set(key_data["packages"][0]["labels"].values()), {"sculta-doc", "chrome-html"})
            review_html = (td_p / "blind" / "review_sheet.html").read_text(encoding="utf-8")
            self.assertNotIn("sculta-doc", review_html)
            self.assertNotIn("chrome-html", review_html)

    def test_non_author_judge_guard_and_strict_schema(self) -> None:
        schema = build_judge_schema(["A", "B", "C"])
        self.assertIs(schema["additionalProperties"], False)
        self.assertIs(schema["properties"]["candidates"]["additionalProperties"], False)
        with tempfile.TemporaryDirectory() as td:
            img = Path(td) / "a.png"
            img.write_bytes(encode_png_rgb(RgbImage(10, 10, bytes([255, 255, 255]) * 100)))
            with self.assertRaises(ValueError):
                run_blind_judge(
                    judge_provider="claude",
                    judge_model="claude-opus-5-5",
                    author_provider="claude",
                    candidate_images={"A": img},
                    task={"prompt": "x"},
                )

    def test_end_to_end_stubbed_init_run_judge_score(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            stub_bin = td_p / "bin"
            stub_bin.mkdir()
            panel_dir = td_p / "panel"

            pdf_sculta = _minimal_pdf_bytes("Chart Sidecar Diagram Throughput Latency Gate")
            pdf_chrome = _minimal_pdf_bytes("Chart Sidecar Diagram Throughput Latency Gate")
            pptx_bytes = _minimal_pptx_bytes("Chart Sidecar Diagram Throughput Latency Gate")

            # Fake provider script shared by stub claude/codex/agy binaries
            driver_py = stub_bin / "stub_agent.py"
            driver_py.write_text(
                f"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path

prog = Path(sys.argv[0]).name
args = sys.argv[1:]
joined = " ".join(args)

if "blind visual design reviewer" in joined.lower():
    # Judge invocation
    out = {{
        "candidates": {{
            "A": {{"visual_hierarchy": 4.5, "typography_readability": 4.5, "layout_balance_whitespace": 4.5, "defect_free_polish": 4.5, "overall": 4.5, "notes": "Clean"}},
            "B": {{"visual_hierarchy": 4.0, "typography_readability": 4.0, "layout_balance_whitespace": 4.0, "defect_free_polish": 4.0, "overall": 4.0, "notes": "Good"}},
            "C": {{"visual_hierarchy": 3.5, "typography_readability": 3.5, "layout_balance_whitespace": 3.5, "defect_free_polish": 3.5, "overall": 3.5, "notes": "Fair"}},
        }},
        "ranking": ["A", "B", "C"],
    }}
    if "-o" in args:
        idx = args.index("-o")
        Path(args[idx + 1]).write_text(json.dumps(out), encoding="utf-8")
    if prog == "claude":
        print(json.dumps({{"structured_output": out}}))
    else:
        print(json.dumps(out))
    raise SystemExit(0)

# Builder invocation in sandbox CWD
wd = Path.cwd()
if "Tooling (`python-pptx`)" in joined:
    (wd / "output.pptx").write_bytes({pptx_bytes!r})
    out_tok = 2600
    build_cmd = "python3 build_deck.py output.pptx"
    tool_name = "Bash"
elif "Tooling (`Chrome HTML->PDF`)" in joined:
    (wd / "output.pdf").write_bytes({pdf_chrome!r})
    out_tok = 2200
    build_cmd = "google-chrome --print-to-pdf=output.pdf index.html"
    tool_name = "Bash"
else:
    (wd / "output.pdf").write_bytes({pdf_sculta!r})
    out_tok = 700
    build_cmd = "mcp__sculta_doc__eval"
    tool_name = "mcp__sculta_doc__eval"

if prog == "claude":
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": tool_name, "input": {{"command": build_cmd}}}}]}}}}))
    print(json.dumps({{"type": "result", "num_turns": 2, "total_cost_usd": 0.02, "is_error": False, "modelUsage": {{"claude-opus-5-5": {{"inputTokens": 1000, "outputTokens": out_tok}}}}}}))
elif prog == "codex":
    print(json.dumps({{"type": "turn.started"}}))
    item = {{"type": "mcp_tool_call", "server": "sculta_doc", "tool": "eval", "arguments": {{}}}} if tool_name == "mcp__sculta_doc__eval" else {{"type": "command_execution", "command": build_cmd}}
    print(json.dumps({{"type": "item.completed", "item": item}}))
    print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": out_tok}}}}))
else:
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": tool_name, "input": {{"command": build_cmd}}}}]}}}}))
    print(json.dumps({{"type": "result", "num_turns": 2, "is_error": False, "usage": {{"input_tokens": 1000, "output_tokens": out_tok}}}}))
""",
                encoding="utf-8",
            )
            driver_py.chmod(driver_py.stat().st_mode | stat.S_IEXEC)
            for name in ("claude", "codex", "agy"):
                wrapper = stub_bin / name
                wrapper.symlink_to(driver_py)

            # Fake pptx & sculta/chrome paths for resolve_tool_bins
            fake_bin = stub_bin / "fake-tool"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

            manifest_path = panel_dir / "manifest.json"
            manifest = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["data_02_svg_chart_report"],
                providers=["claude", "codex"],
            )
            manifest["runs"] = manifest["runs"]
            manifest_path.parent.mkdir(parents=True, exist_ok=True)
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            # Use a single-page requirement clone suite inside td for 1-page minimal PDF verification
            mock_suite_data = json.loads(SUITE_20_PATH.read_text(encoding="utf-8"))
            for t in mock_suite_data["tasks"]:
                if t["id"] == "data_02_svg_chart_report":
                    t["min_pages"] = 1
            mock_suite_path = td_p / "suite.json"
            mock_suite_path.write_text(json.dumps(mock_suite_data), encoding="utf-8")
            manifest = build_panel_manifest(
                suite_path=mock_suite_path,
                explicit_tasks=["data_02_svg_chart_report"],
                providers=["claude", "codex"],
            )
            manifest["tasks"][0]["min_pages"] = 1
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            from runners.panel_media import render_artifact_contact_sheet as real_render

            def _safe_render(artifact_path: Path, tool: str, out_png: Path) -> dict:
                if tool == "python-pptx":
                    out_png.parent.mkdir(parents=True, exist_ok=True)
                    img = RgbImage(width=120, height=80, pixels=bytes([250, 250, 250]) * (120 * 80))
                    out_png.write_bytes(encode_png_rgb(img))
                    return {"ok": True, "png_path": str(out_png), "render_backend": "stub-pptx"}
                return real_render(artifact_path, tool, out_png)

            orig_path = os.environ.get("PATH", "")
            with (
                mock.patch.dict(os.environ, {"PATH": f"{stub_bin}{os.pathsep}{orig_path}"}),
                mock.patch(
                    "runners.panel_providers.ensure_path_env",
                    return_value={**os.environ, "PATH": f"{stub_bin}{os.pathsep}{orig_path}"},
                ),
                mock.patch(
                    "runners.gate1_agent_panel.render_artifact_contact_sheet",
                    side_effect=_safe_render,
                ),
            ):
                # Force resolve_tool_bins to accept our fake binaries cleanly
                run_res = run_panel_entries(
                    manifest_path=manifest_path,
                    sculta_bin=fake_bin,
                    chrome_bin=fake_bin,
                    pptx_py=fake_bin,
                )
                self.assertEqual(run_res["executed"], 6)
                self.assertEqual(run_res["skipped"], 0)

                # Resuming immediately skips all 6 completed entries
                resume_res = run_panel_entries(
                    manifest_path=manifest_path,
                    sculta_bin=fake_bin,
                    chrome_bin=fake_bin,
                    pptx_py=fake_bin,
                )
                self.assertEqual(resume_res["executed"], 0)
                self.assertEqual(resume_res["skipped"], 6)

                judge_res = run_judge_phase(manifest_path=manifest_path)
                self.assertEqual(judge_res["judgements_recorded"], 2)

                sys_rep = td_p / "sys.json"
                sys_rep.write_text(
                    json.dumps(
                        {
                            "summary": {
                                "sculta_doc": {"oracle_pass_rate_pct": 100.0},
                                "ratios": {"warm_speedup_vs_chrome_pdf_plus_png": 200.0},
                            }
                        }
                    ),
                    encoding="utf-8",
                )
                score_out = td_p / "summary.json"
                rc = panel_main(
                    [
                        "score",
                        "--manifest",
                        str(manifest_path),
                        "--suite",
                        str(mock_suite_path),
                        "--systems-report",
                        str(sys_rep),
                        "--out",
                        str(score_out),
                    ]
                )
                self.assertEqual(rc, 0)
                scored = json.loads(score_out.read_text(encoding="utf-8"))
                self.assertEqual(scored["gate_status"], "GO")
                self.assertEqual(scored["overall_gate1_status"], "GO")
                self.assertGreaterEqual(scored["completion_token_reduction"]["vs_chrome-html"], 2.0)
                self.assertEqual(
                    scored["by_provider"]["codex"]["sculta-doc"]["mean_completion_tokens"], 700.0
                )
                self.assertEqual(
                    scored["by_provider"]["claude"]["sculta-doc"]["mean_completion_tokens"], 700.0
                )

    def test_tier_defaults_overrides_and_effort_budget_flags(self) -> None:
        m_flag = build_panel_manifest(suite_path=SUITE_20_PATH, subset="smoke-3", tier="flagship")
        self.assertEqual(m_flag["tier"], "flagship")
        self.assertEqual(m_flag["provider_models"], DEFAULT_PROVIDER_MODELS)

        m_fast = build_panel_manifest(
            suite_path=SUITE_20_PATH,
            subset="smoke-3",
            tier="fast",
            provider_models={"codex": "gpt-6.1-terra"},
        )
        self.assertEqual(m_fast["tier"], "fast")
        self.assertEqual(m_fast["provider_models"]["claude"], FAST_PROVIDER_MODELS["claude"])
        self.assertEqual(m_fast["provider_models"]["agy"], FAST_PROVIDER_MODELS["agy"])
        self.assertEqual(m_fast["provider_models"]["codex"], "gpt-6.1-terra")
        self.assertTrue(all(len(r.get("prompt_hash", "")) == 64 for r in m_fast["runs"]))

        with tempfile.TemporaryDirectory() as td:
            wd = Path(td)
            mcp = wd / "mcp.json"
            c_cmd = build_claude_cmd(
                prompt="hi",
                model="claude-sonnet-5-5",
                mcp_config_path=mcp,
                effort="medium",
                max_budget_usd=1.25,
            )
            self.assertIn("--effort", c_cmd)
            self.assertEqual(c_cmd[c_cmd.index("--effort") + 1], "medium")
            self.assertIn("--max-budget-usd", c_cmd)
            self.assertEqual(c_cmd[c_cmd.index("--max-budget-usd") + 1], "1.25")

            cx_cmd = build_codex_cmd(
                prompt="hi", model="gpt-6.2-sol", workdir=wd, effort="low"
            )
            self.assertIn('model_reasoning_effort="low"', cx_cmd)

            agy_cmd = build_agy_cmd(
                prompt="hi", model="gemini-helium-high", timeout_sec=120, effort="medium"
            )
            self.assertIn("--effort", agy_cmd)
            self.assertEqual(agy_cmd[agy_cmd.index("--effort") + 1], "medium")

    def test_reuse_baselines_copies_state_resets_blind_and_validates(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            base_dir = td_p / "base_panel"
            target_dir = td_p / "target_panel"
            base_manifest_p = base_dir / "manifest.json"
            target_manifest_p = target_dir / "manifest.json"

            base_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch"],
                providers=["claude"],
            )
            for rec in base_m["runs"]:
                rk = rec["run_key"]
                rec["status"] = "completed"
                rec["completion_tokens"] = 1200 if rec["tool"] != "sculta-doc" else 500
                rec["oracle_passed"] = True
                rec["blind_scores"] = [4.0]
                rec["blind_details"] = [{"judge_provider": "codex", "overall": 4.0}]
                art_dir = base_dir / "artifacts" / rk
                art_dir.mkdir(parents=True, exist_ok=True)
                ext = ".pptx" if rec["tool"] == "python-pptx" else ".pdf"
                art_file = art_dir / f"output{ext}"
                art_file.write_bytes(
                    _minimal_pptx_bytes("No matching terms")
                    if ext == ".pptx"
                    else _minimal_pdf_bytes("No matching terms")
                )
                rec["artifact_path"] = str(art_file.resolve())
                sheet = base_dir / "renders" / f"{rk}.png"
                sheet.parent.mkdir(parents=True, exist_ok=True)
                sheet.write_bytes(b"png")
                rec["contact_sheet_png"] = str(sheet.resolve())
                log_dir = base_dir / "logs" / rk
                log_dir.mkdir(parents=True, exist_ok=True)
                (log_dir / "stdout.jsonl").write_text("{}", encoding="utf-8")
            base_manifest_p.parent.mkdir(parents=True, exist_ok=True)
            base_manifest_p.write_text(json.dumps(base_m), encoding="utf-8")

            # Normal reuse copies only baselines, rewrites paths, resets blind scores
            target_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch"],
                providers=["claude"],
            )
            target_manifest_p.parent.mkdir(parents=True, exist_ok=True)
            target_manifest_p.write_text(json.dumps(target_m), encoding="utf-8")
            summary = reuse_baselines_from_manifest(target_manifest_p, base_manifest_p)
            self.assertEqual(summary["reused_count"], 2)
            self.assertEqual(summary["pending_count"], 1)

            loaded = json.loads(target_manifest_p.read_text(encoding="utf-8"))
            by_tool = {r["tool"]: r for r in loaded["runs"]}
            self.assertEqual(by_tool["sculta-doc"]["status"], "pending")
            for btool in ("chrome-html", "python-pptx"):
                br = by_tool[btool]
                self.assertEqual(br["status"], "completed")
                self.assertFalse(br["oracle_passed"])  # stale True on b"stub" is re-graded fresh
                self.assertEqual(br["blind_scores"], [])
                self.assertEqual(br["blind_details"], [])
                self.assertTrue(br["artifact_path"].startswith(str(target_dir.resolve())))
                self.assertTrue(br["contact_sheet_png"].startswith(str(target_dir.resolve())))
                self.assertTrue(Path(br["artifact_path"]).is_file())
                self.assertTrue(Path(br["contact_sheet_png"]).is_file())
                self.assertTrue((target_dir / "logs" / br["run_key"] / "stdout.jsonl").is_file())
                self.assertTrue((target_dir / "transcripts" / f"{br['run_key']}.json").is_file())

            # Prompt mismatch raises ValueError
            bad_prompt_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch"],
                providers=["claude"],
            )
            bad_prompt_m["tasks"][0]["prompt"] += " CHANGED"
            for rec in bad_prompt_m["runs"]:
                rec.pop("prompt_hash", None)
            bad_p = td_p / "bad_prompt" / "manifest.json"
            bad_p.parent.mkdir(parents=True, exist_ok=True)
            bad_p.write_text(json.dumps(bad_prompt_m), encoding="utf-8")
            with self.assertRaises(ValueError):
                reuse_baselines_from_manifest(bad_p, base_manifest_p)

            # Model mismatch raises unless allow_model_mismatch=True
            fast_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch"],
                providers=["claude"],
                tier="fast",
            )
            fast_p = td_p / "fast_panel" / "manifest.json"
            fast_p.parent.mkdir(parents=True, exist_ok=True)
            fast_p.write_text(json.dumps(fast_m), encoding="utf-8")
            with self.assertRaises(ValueError):
                reuse_baselines_from_manifest(fast_p, base_manifest_p)
            cross = reuse_baselines_from_manifest(
                fast_p, base_manifest_p, allow_model_mismatch=True
            )
            self.assertEqual(cross["reused_count"], 2)
            fast_loaded = json.loads(fast_p.read_text(encoding="utf-8"))
            self.assertTrue(fast_loaded["reused_baselines"]["cross_tier"])
            for r in fast_loaded["runs"]:
                if r["tool"] != "sculta-doc":
                    self.assertTrue(r["cross_tier_baseline"])
                    self.assertEqual(r["model"], DEFAULT_PROVIDER_MODELS["claude"])

    def test_parallel_providers_and_judges_per_package(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            stub_bin = td_p / "bin"
            stub_bin.mkdir()
            panel_dir = td_p / f"par_{td_p.name}"

            pdf_bytes = _minimal_pdf_bytes("Chart Sidecar Diagram Throughput Latency Gate")
            pptx_bytes = _minimal_pptx_bytes("Chart Sidecar Diagram Throughput Latency Gate")
            driver_py = stub_bin / "stub_agent.py"
            driver_py.write_text(
                f"""#!/usr/bin/env python3
import json, sys
from pathlib import Path

prog = Path(sys.argv[0]).name
args = sys.argv[1:]
joined = " ".join(args)

if "blind visual design reviewer" in joined.lower():
    out = {{
        "candidates": {{
            "A": {{"visual_hierarchy": 4.5, "typography_readability": 4.5, "layout_balance_whitespace": 4.5, "defect_free_polish": 4.5, "overall": 4.5, "notes": "ok"}},
            "B": {{"visual_hierarchy": 4.0, "typography_readability": 4.0, "layout_balance_whitespace": 4.0, "defect_free_polish": 4.0, "overall": 4.0, "notes": "ok"}},
            "C": {{"visual_hierarchy": 3.5, "typography_readability": 3.5, "layout_balance_whitespace": 3.5, "defect_free_polish": 3.5, "overall": 3.5, "notes": "ok"}},
        }},
        "ranking": ["A", "B", "C"],
    }}
    if "-o" in args:
        Path(args[args.index("-o") + 1]).write_text(json.dumps(out), encoding="utf-8")
    if prog == "claude":
        print(json.dumps({{"structured_output": out}}))
    else:
        print(json.dumps(out))
    raise SystemExit(0)

wd = Path.cwd()
if "Tooling (`python-pptx`)" in joined:
    (wd / "output.pptx").write_bytes({pptx_bytes!r})
    out_tok = 2000
    cmd = "python3 build_deck.py output.pptx"
    tname = "Bash"
elif "Tooling (`Chrome HTML->PDF`)" in joined:
    (wd / "output.pdf").write_bytes({pdf_bytes!r})
    out_tok = 1800
    cmd = "google-chrome --print-to-pdf=output.pdf index.html"
    tname = "Bash"
else:
    (wd / "output.pdf").write_bytes({pdf_bytes!r})
    out_tok = 600
    cmd = "mcp__sculta_doc__eval"
    tname = "mcp__sculta_doc__eval"

if prog == "claude":
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": tname, "input": {{"command": cmd}}}}]}}}}))
    print(json.dumps({{"type": "result", "num_turns": 2, "total_cost_usd": 0.01, "is_error": False, "modelUsage": {{"claude-opus-5-5": {{"inputTokens": 500, "outputTokens": out_tok}}}}}}))
elif prog == "codex":
    print(json.dumps({{"type": "turn.started"}}))
    item = {{"type": "mcp_tool_call", "server": "sculta_doc", "tool": "eval", "arguments": {{}}}} if tname == "mcp__sculta_doc__eval" else {{"type": "command_execution", "command": cmd}}
    print(json.dumps({{"type": "item.completed", "item": item}}))
    print(json.dumps({{"type": "turn.completed", "usage": {{"input_tokens": 500, "cached_input_tokens": 0, "output_tokens": out_tok}}}}))
else:
    print(json.dumps({{"type": "assistant", "message": {{"content": [{{"type": "tool_use", "name": tname, "input": {{"command": cmd}}}}]}}}}))
    print(json.dumps({{"type": "result", "num_turns": 2, "is_error": False, "usage": {{"input_tokens": 500, "output_tokens": out_tok}}}}))
""",
                encoding="utf-8",
            )
            driver_py.chmod(driver_py.stat().st_mode | stat.S_IEXEC)
            for name in ("claude", "codex", "agy"):
                (stub_bin / name).symlink_to(driver_py)
            fake_bin = stub_bin / "fake-tool"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

            mock_suite = json.loads(SUITE_20_PATH.read_text(encoding="utf-8"))
            for t in mock_suite["tasks"]:
                if t["id"] == "data_02_svg_chart_report":
                    t["min_pages"] = 1
            mock_suite_p = td_p / "suite.json"
            mock_suite_p.write_text(json.dumps(mock_suite), encoding="utf-8")

            manifest = build_panel_manifest(
                suite_path=mock_suite_p,
                explicit_tasks=["data_02_svg_chart_report"],
                providers=["claude", "codex", "agy"],
            )
            manifest_p = panel_dir / "manifest.json"
            manifest_p.parent.mkdir(parents=True, exist_ok=True)
            manifest_p.write_text(json.dumps(manifest), encoding="utf-8")

            from runners.panel_media import render_artifact_contact_sheet as real_render

            def _safe_render(artifact_path: Path, tool: str, out_png: Path) -> dict:
                if tool == "python-pptx":
                    out_png.parent.mkdir(parents=True, exist_ok=True)
                    img = RgbImage(width=80, height=60, pixels=bytes([250, 250, 250]) * (80 * 60))
                    out_png.write_bytes(encode_png_rgb(img))
                    return {"ok": True, "png_path": str(out_png), "render_backend": "stub-pptx"}
                return real_render(artifact_path, tool, out_png)

            orig_path = os.environ.get("PATH", "")
            with (
                mock.patch.dict(os.environ, {"PATH": f"{stub_bin}{os.pathsep}{orig_path}"}),
                mock.patch(
                    "runners.panel_providers.ensure_path_env",
                    return_value={**os.environ, "PATH": f"{stub_bin}{os.pathsep}{orig_path}"},
                ),
                mock.patch(
                    "runners.gate1_agent_panel.render_artifact_contact_sheet",
                    side_effect=_safe_render,
                ),
            ):
                run_res = run_panel_entries(
                    manifest_path=manifest_p,
                    sculta_bin=fake_bin,
                    chrome_bin=fake_bin,
                    pptx_py=fake_bin,
                    parallel_providers=True,
                )
                self.assertEqual(run_res["executed"], 9)

                jres = run_judge_phase(
                    manifest_path=manifest_p,
                    judges_per_package=1,
                    parallel_judges=True,
                )
                self.assertEqual(jres["judgements_recorded"], 3)
                self.assertEqual(jres["errors"], 0)
                bresults = json.loads((panel_dir / "blind" / "blind_results.json").read_text())
                for pkg_data in bresults["packages"].values():
                    self.assertEqual(len(pkg_data["judges"]), 1)
                    self.assertNotIn(pkg_data["author_provider"], pkg_data["judges"])

    def test_dim3_scoring_uses_tokens_per_passing_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            records = [
                # sculta-doc: 2/2 pass, 8000 tok each -> tpp = 8000
                {"task_id": "exec_01_seed_pitch", "tool": "sculta-doc", "provider": "claude", "status": "completed", "completion_tokens": 8000, "oracle_passed": True, "blind_scores": [4.5]},
                {"task_id": "brief_01_rfc_protocol", "tool": "sculta-doc", "provider": "codex", "status": "completed", "completion_tokens": 8000, "oracle_passed": True, "blind_scores": [4.5]},
                # chrome-html: 1/2 pass, 12000 completed + 20000 timeout -> tpp = 32000 (4.0x)
                {"task_id": "exec_01_seed_pitch", "tool": "chrome-html", "provider": "claude", "status": "completed", "completion_tokens": 12000, "oracle_passed": True, "blind_scores": [4.4]},
                {"task_id": "brief_01_rfc_protocol", "tool": "chrome-html", "provider": "codex", "status": "error", "completion_tokens": 20000, "oracle_passed": False, "blind_scores": []},
                # python-pptx: survivor bias! 1/2 pass, completed-only mean 6000 (< 8000 = 0.75x)
                # but all_tokens = 26000 -> tpp = 26000 (3.25x >= 2.0x)
                {"task_id": "exec_01_seed_pitch", "tool": "python-pptx", "provider": "claude", "status": "completed", "completion_tokens": 6000, "oracle_passed": True, "blind_scores": [3.0]},
                {"task_id": "brief_01_rfc_protocol", "tool": "python-pptx", "provider": "codex", "status": "error", "completion_tokens": 20000, "oracle_passed": False, "blind_scores": []},
            ]
            (tdir / "panel.json").write_text(json.dumps(records), encoding="utf-8")
            agg = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertEqual(agg["completion_token_reduction_basis"], "tokens_per_passing_artifact")
            self.assertAlmostEqual(agg["completion_token_reduction"]["vs_chrome-html"], 4.0, places=2)
            self.assertAlmostEqual(agg["completion_token_reduction"]["vs_python-pptx"], 3.25, places=2)
            self.assertAlmostEqual(
                agg["completion_token_reduction_completed_only"]["vs_python-pptx"], 0.75, places=2
            )
            self.assertTrue(agg["token_gate_passed"])
            self.assertEqual(agg["gate_status"], "GO")

            # Zero-pass baseline maps to None and does not fail token_gate_passed
            zero_pass = list(records[:2]) + [
                {"task_id": "exec_01_seed_pitch", "tool": "python-pptx", "provider": "claude", "status": "error", "completion_tokens": 18000, "oracle_passed": False, "blind_scores": []},
            ]
            (tdir / "panel.json").write_text(json.dumps(zero_pass), encoding="utf-8")
            agg2 = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertIsNone(agg2["completion_token_reduction"]["vs_python-pptx"])
            self.assertTrue(agg2["token_gate_passed"])
            self.assertEqual(agg2["gate_status"], "GO")

    def test_reuse_rejects_same_dir_partial_missing_artifact_and_stale_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            base_dir = td_p / "base_panel"
            base_m_path = base_dir / "manifest.json"
            base_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch", "brief_01_rfc_protocol"],
                providers=["claude"],
            )
            for rec in base_m["runs"]:
                rk = rec["run_key"]
                rec["status"] = "completed"
                rec["oracle_passed"] = True
                art_dir = base_dir / "artifacts" / rk
                art_dir.mkdir(parents=True, exist_ok=True)
                ext = ".pptx" if rec["tool"] == "python-pptx" else ".pdf"
                art_file = art_dir / f"output{ext}"
                art_file.write_bytes(b"real-bytes")
                rec["artifact_path"] = str(art_file.resolve())
            base_m_path.parent.mkdir(parents=True, exist_ok=True)
            orig_bytes = json.dumps(base_m).encode("utf-8")
            base_m_path.write_bytes(orig_bytes)

            # P0: same-directory reuse rejected before touching files
            same_alt = base_dir / "manifest_fast.json"
            same_alt.write_bytes(orig_bytes)
            with self.assertRaises(ValueError):
                reuse_baselines_from_manifest(same_alt, base_m_path)
            self.assertTrue(
                (base_dir / "artifacts" / "exec_01_seed_pitch__claude__chrome-html" / "output.pdf").is_file()
            )
            rc = panel_main(
                ["init", "--out", str(base_m_path), "--reuse-baselines", str(base_m_path)]
            )
            self.assertEqual(rc, 2)
            self.assertEqual(base_m_path.read_bytes(), orig_bytes)

            # P2: atomic reuse — missing 2nd task baseline writes ZERO transcripts
            incomplete_m = json.loads(orig_bytes.decode("utf-8"))
            for rec in incomplete_m["runs"]:
                if rec["task_id"] == "brief_01_rfc_protocol" and rec["tool"] == "python-pptx":
                    rec["status"] = "pending"
            inc_p = td_p / "incomplete" / "manifest.json"
            inc_p.parent.mkdir(parents=True, exist_ok=True)
            inc_p.write_text(json.dumps(incomplete_m), encoding="utf-8")
            tgt_dir = td_p / "tgt_atomic"
            tgt_p = tgt_dir / "manifest.json"
            tgt_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch", "brief_01_rfc_protocol"],
                providers=["claude"],
            )
            tgt_p.parent.mkdir(parents=True, exist_ok=True)
            tgt_p.write_text(json.dumps(tgt_m), encoding="utf-8")
            with self.assertRaises(ValueError):
                reuse_baselines_from_manifest(tgt_p, inc_p)
            self.assertFalse((tgt_dir / "transcripts").exists())

            # P1 #3: missing artifact file rejected
            miss_dir = td_p / "missing_art"
            miss_m = json.loads(orig_bytes.decode("utf-8"))
            for rec in miss_m["runs"]:
                ext = ".pptx" if rec["tool"] == "python-pptx" else ".pdf"
                rec["artifact_path"] = str((miss_dir / "artifacts" / rec["run_key"] / f"output{ext}").resolve())
            miss_p = miss_dir / "manifest.json"
            miss_p.parent.mkdir(parents=True, exist_ok=True)
            miss_p.write_text(json.dumps(miss_m), encoding="utf-8")
            with self.assertRaises(ValueError):
                reuse_baselines_from_manifest(tgt_p, miss_p)

            # P1 #2: legacy manifest without prompt_hash rejects stale prompt.txt
            legacy_dir = td_p / "legacy_stale"
            legacy_m = json.loads(orig_bytes.decode("utf-8"))
            for rec in legacy_m["runs"]:
                rec.pop("prompt_hash", None)
                rk = rec["run_key"]
                art_dir = legacy_dir / "artifacts" / rk
                art_dir.mkdir(parents=True, exist_ok=True)
                ext = ".pptx" if rec["tool"] == "python-pptx" else ".pdf"
                af = art_dir / f"output{ext}"
                af.write_bytes(b"real-bytes")
                rec["artifact_path"] = str(af.resolve())
                ld = legacy_dir / "logs" / rk
                ld.mkdir(parents=True, exist_ok=True)
                (ld / "prompt.txt").write_text("OLD STALE PROMPT WITH MISSING ASSETS", encoding="utf-8")
            legacy_p = legacy_dir / "manifest.json"
            legacy_p.parent.mkdir(parents=True, exist_ok=True)
            legacy_p.write_text(json.dumps(legacy_m), encoding="utf-8")
            with self.assertRaises(ValueError):
                reuse_baselines_from_manifest(tgt_p, legacy_p)

    def test_score_rejects_missing_artifact_zero_token_baseline_and_flags_cross_tier(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            # Broken 0-token baselines cannot produce GO
            broken_base = [
                {"task_id": "exec_01_seed_pitch", "tool": "sculta-doc", "provider": "claude", "model": "claude-sonnet-5-5", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "blind_scores": [4.5]},
                {"task_id": "exec_01_seed_pitch", "tool": "chrome-html", "provider": "claude", "model": "claude-opus-5-5", "status": "failed", "completion_tokens": 0, "oracle_passed": False, "blind_scores": [], "cross_tier_baseline": True},
                {"task_id": "exec_01_seed_pitch", "tool": "python-pptx", "provider": "claude", "model": "claude-opus-5-5", "status": "failed", "completion_tokens": 0, "oracle_passed": False, "blind_scores": [], "cross_tier_baseline": True},
            ]
            (tdir / "panel.json").write_text(json.dumps(broken_base), encoding="utf-8")
            agg = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertFalse(agg["token_gate_passed"])
            self.assertEqual(agg["gate_status"], "ITERATE")
            self.assertTrue(agg["cross_tier_comparison"])
            self.assertIn("cross_tier_warning", agg)

            # verify_artifacts=True rejects empty artifact_path even when oracle_passed=True
            empty_art = [
                {"task_id": "exec_01_seed_pitch", "tool": "sculta-doc", "provider": "claude", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "artifact_path": "", "blind_scores": [4.5]},
            ]
            (tdir / "panel.json").write_text(json.dumps(empty_art), encoding="utf-8")
            agg_miss = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=True)
            self.assertEqual(agg_miss["tools"]["sculta-doc"]["verified_passes"], 0)
            self.assertEqual(agg_miss["tools"]["sculta-doc"]["pass_rate_pct"], 0.0)

    def test_rerun_failed_restores_model_and_clears_reuse_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            manifest_p = td_p / "manifest.json"
            m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch"],
                providers=["claude"],
                tier="fast",
            )
            for r in m["runs"]:
                if r["tool"] == "chrome-html":
                    r["status"] = "failed"
                    r["model"] = "claude-opus-5-5"
                    r["reused_from"] = "/old/manifest.json"
                    r["reused_baseline_model"] = "claude-opus-5-5"
                    r["cross_tier_baseline"] = True
                else:
                    r["status"] = "completed"
            manifest_p.write_text(json.dumps(m), encoding="utf-8")
            fake_bin = td_p / "fake-tool"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)
            seen_models: list[str] = []

            def _fake_exec(**kwargs):
                seen_models.append(kwargs["model"])
                return {
                    "exit_code": 0,
                    "timed_out": False,
                    "wall_ms": 10.0,
                    "parsed": {"completion_tokens": 100, "input_tokens": 200, "turns": 1},
                }

            with mock.patch("runners.gate1_agent_panel.execute_provider_run", side_effect=_fake_exec):
                run_panel_entries(
                    manifest_path=manifest_p,
                    rerun_failed=True,
                    effort="medium",
                    sculta_bin=fake_bin,
                    chrome_bin=fake_bin,
                    pptx_py=fake_bin,
                )
            self.assertEqual(seen_models, ["claude-sonnet-5-5"])
            updated = json.loads(manifest_p.read_text(encoding="utf-8"))
            ch = next(r for r in updated["runs"] if r["tool"] == "chrome-html")
            self.assertEqual(ch["model"], "claude-sonnet-5-5")
            self.assertEqual(ch["effort"], "medium")
            self.assertNotIn("reused_from", ch)
            self.assertNotIn("cross_tier_baseline", ch)

    def test_judge_rotation_balanced_cache_safe_and_force_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            panel_dir = td_p / "rot_panel"
            manifest_p = panel_dir / "manifest.json"
            m = build_panel_manifest(suite_path=SUITE_20_PATH, subset="smoke-3")
            img_bytes = encode_png_rgb(RgbImage(16, 12, bytes([240, 240, 240]) * (16 * 12)))
            for r in m["runs"]:
                p = panel_dir / "renders" / f"{r['run_key']}.png"
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(img_bytes)
                r["contact_sheet_png"] = str(p.resolve())
                r["status"] = "completed"
                r["blind_scores"] = [4.0]
            manifest_p.write_text(json.dumps(m), encoding="utf-8")

            # --force --dry-run must NOT wipe existing blind_scores
            with mock.patch(
                "runners.gate1_agent_panel.run_blind_judge",
                return_value={"dry_run": True, "command": ["echo"]},
            ):
                run_judge_phase(
                    manifest_path=manifest_p,
                    judges_per_package=1,
                    force=True,
                    dry_run=True,
                )
            after_dry = json.loads(manifest_p.read_text(encoding="utf-8"))
            self.assertTrue(all(r["blind_scores"] == [4.0] for r in after_dry["runs"]))

            # Partial subset then full set with judges_per_package=1 yields exact 3/3/3 balance
            def _fake_judge(**kwargs):
                lbls = sorted(kwargs["candidate_images"].keys())
                return {
                    "dry_run": False,
                    "judge_provider": kwargs["judge_provider"],
                    "judge_model": kwargs["judge_model"],
                    "verdict": {
                        "candidates": {l: {"overall": 4.2, "notes": "ok"} for l in lbls},
                        "ranking": lbls,
                    },
                }

            with mock.patch("runners.gate1_agent_panel.run_blind_judge", side_effect=_fake_judge) as m_j:
                run_judge_phase(
                    manifest_path=manifest_p,
                    judges_per_package=1,
                    tasks=["exec_01_seed_pitch"],
                )
                run_judge_phase(manifest_path=manifest_p, judges_per_package=1)
                self.assertEqual(m_j.call_count, 9)

            bresults = json.loads((panel_dir / "blind" / "blind_results.json").read_text())
            counts = Counter(j for pkg in bresults["packages"].values() for j in pkg["judges"])
            self.assertEqual(dict(counts), {"claude": 3, "codex": 3, "agy": 3})

            # Changing stored labels invalidates cache and forces re-judge
            first_pkg = next(iter(bresults["packages"].values()))
            first_j = next(iter(first_pkg["judges"].values()))
            first_j["labels"] = {"A": "swapped-tool"}
            (panel_dir / "blind" / "blind_results.json").write_text(json.dumps(bresults))
            with mock.patch("runners.gate1_agent_panel.run_blind_judge", side_effect=_fake_judge) as m_j2:
                run_judge_phase(manifest_path=manifest_p, judges_per_package=1)
                self.assertEqual(m_j2.call_count, 1)

    def test_parallel_concurrency_and_keyboard_interrupt_cancellation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            manifest_p = td_p / "manifest.json"
            m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch", "brief_01_rfc_protocol"],
                providers=["claude", "codex", "agy"],
            )
            manifest_p.write_text(json.dumps(m), encoding="utf-8")
            fake_bin = td_p / "fake-tool"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

            barrier = threading.Barrier(3, timeout=5.0)
            first_seen: set[str] = set()
            seen_lock = threading.Lock()

            def _barrier_exec(**kwargs):
                prov = kwargs["provider"]
                with seen_lock:
                    is_first = prov not in first_seen
                    first_seen.add(prov)
                if is_first:
                    barrier.wait()
                return {
                    "exit_code": 0,
                    "timed_out": False,
                    "wall_ms": 5.0,
                    "parsed": {"completion_tokens": 100, "input_tokens": 100, "turns": 1},
                }

            with mock.patch("runners.gate1_agent_panel.execute_provider_run", side_effect=_barrier_exec):
                res = run_panel_entries(
                    manifest_path=manifest_p,
                    tools=["sculta-doc"],
                    parallel_providers=True,
                    sculta_bin=fake_bin,
                    chrome_bin=fake_bin,
                    pptx_py=fake_bin,
                )
            self.assertEqual(res["executed"], 3 * 2)

            # Verify KeyboardInterrupt stops remaining queued entries cleanly
            m2_p = td_p / "manifest2.json"
            m2 = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                subset="smoke-3",
                providers=["claude", "codex", "agy"],
            )
            m2_p.write_text(json.dumps(m2), encoding="utf-8")
            calls = 0
            c_lock = threading.Lock()
            started = threading.Event()
            release = threading.Event()
            created_pools = []
            real_tpe = __import__("concurrent.futures").futures.ThreadPoolExecutor

            class _TrackedPool(real_tpe):
                def __init__(self, *args, **kwargs):
                    super().__init__(*args, **kwargs)
                    created_pools.append(self)

            def _slow_exec(**_kwargs):
                nonlocal calls
                with c_lock:
                    calls += 1
                    started.set()
                release.wait(timeout=2.0)
                return {
                    "exit_code": 0,
                    "timed_out": False,
                    "wall_ms": 5.0,
                    "parsed": {"completion_tokens": 10, "input_tokens": 10, "turns": 1},
                }

            def _interrupt_as_completed(_futs):
                started.wait(timeout=2.0)
                raise KeyboardInterrupt("stop now")

            with (
                mock.patch("runners.gate1_agent_panel.execute_provider_run", side_effect=_slow_exec),
                mock.patch("concurrent.futures.ThreadPoolExecutor", _TrackedPool),
                mock.patch("concurrent.futures.as_completed", side_effect=_interrupt_as_completed),
            ):
                try:
                    with self.assertRaises(KeyboardInterrupt):
                        run_panel_entries(
                            manifest_path=m2_p,
                            tools=["sculta-doc"],
                            parallel_providers=True,
                            sculta_bin=fake_bin,
                            chrome_bin=fake_bin,
                            pptx_py=fake_bin,
                        )
                finally:
                    # Wait for in-flight stub worker threads inside the patch context so
                    # mocks are never torn down under a still-running thread.
                    release.set()
                    for p in created_pools:
                        p.shutdown(wait=True)
            self.assertLess(calls, 9)

    def test_gate1_matrix_empty_and_failure_exit_codes_and_manifest_replay(self) -> None:
        from runners.gate1_matrix import main as matrix_main

        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            fake_bin = td_p / "sculta-doc"
            fake_bin.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

            # Empty / nonexistent replay dir exits 2
            rc_empty = matrix_main(
                ["--sculta-bin", str(fake_bin), "--replay-dir", str(td_p / "nope"), "--only-replay"]
            )
            self.assertEqual(rc_empty, 2)

            # Replay failure exits 3 and forwards sibling manifest task requirements
            art_dir = td_p / "artifacts"
            case_dir = art_dir / "exec_01_seed_pitch__claude__sculta-doc"
            case_dir.mkdir(parents=True, exist_ok=True)
            (case_dir / "doc.typ").write_text("= Stub\n", encoding="utf-8")
            (td_p / "manifest.json").write_text(
                json.dumps(
                    {
                        "tasks": [
                            {
                                "id": "exec_01_seed_pitch",
                                "min_pages": 6,
                                "required_terms": ["Deterministic"],
                                "min_font_pt": 11.0,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            rc_fail = matrix_main(
                ["--sculta-bin", str(fake_bin), "--replay-dir", str(art_dir), "--only-replay"]
            )
            self.assertEqual(rc_fail, 3)

            with (
                mock.patch(
                    "runners.gate1_matrix.subprocess.run",
                    return_value=mock.Mock(
                        returncode=0,
                        stdout=json.dumps({"summary": {"errors": 0, "warnings": 0}}),
                        stderr="",
                    ),
                ),
                mock.patch(
                    "runners.gate1_matrix.grade_pdf",
                    return_value={"ok": True, "errors": []},
                ) as m_grade,
            ):
                rc_ok = matrix_main(
                    ["--sculta-bin", str(fake_bin), "--replay-dir", str(art_dir), "--only-replay"]
                )
            self.assertEqual(rc_ok, 0)
            self.assertEqual(m_grade.call_args.kwargs["min_pages"], 6)
            self.assertEqual(m_grade.call_args.kwargs["required_terms"], ["Deterministic"])
            self.assertEqual(m_grade.call_args.kwargs["min_font_pt"], 11.0)

    def test_dry_run_preserves_legacy_prompt_logs_and_init_error_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            legacy_dir = td_p / "legacy_panel"
            legacy_m_p = legacy_dir / "manifest.json"
            legacy_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch"],
                providers=["claude"],
            )
            rk = "exec_01_seed_pitch__claude__chrome-html"
            for r in legacy_m["runs"]:
                r.pop("prompt_hash", None)
                r["status"] = "completed"
                r["oracle_passed"] = True
                art_dir = legacy_dir / "artifacts" / r["run_key"]
                art_dir.mkdir(parents=True, exist_ok=True)
                ext = ".pptx" if r["tool"] == "python-pptx" else ".pdf"
                af = art_dir / f"output{ext}"
                af.write_bytes(
                    _minimal_pptx_bytes("No terms") if ext == ".pptx" else _minimal_pdf_bytes("No terms")
                )
                r["artifact_path"] = str(af.resolve())
                ld = legacy_dir / "logs" / r["run_key"]
                ld.mkdir(parents=True, exist_ok=True)
                (ld / "prompt.txt").write_text("OLD STALE PROMPT", encoding="utf-8")
                (ld / "command.json").write_text('["old"]', encoding="utf-8")
                (ld / "mcp_config.json").write_text('{"old": true}', encoding="utf-8")
            legacy_m_p.write_text(json.dumps(legacy_m), encoding="utf-8")

            fake_bin = td_p / "fake-tool"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(fake_bin.stat().st_mode | stat.S_IEXEC)

            # run --dry-run must NOT touch prompt.txt / command.json / mcp_config.json
            dry = run_panel_entries(
                manifest_path=legacy_m_p,
                sculta_bin=fake_bin,
                chrome_bin=fake_bin,
                pptx_py=fake_bin,
                dry_run=True,
            )
            self.assertTrue(dry["dry_run"])
            self.assertEqual((legacy_dir / "logs" / rk / "prompt.txt").read_text(), "OLD STALE PROMPT")
            self.assertEqual((legacy_dir / "logs" / rk / "command.json").read_text(), '["old"]')
            self.assertEqual((legacy_dir / "logs" / rk / "mcp_config.json").read_text(), '{"old": true}')

            # Stale legacy prompt is STILL rejected after dry-run
            tgt_p = td_p / "tgt_after_dry" / "manifest.json"
            tgt_p.parent.mkdir(parents=True, exist_ok=True)
            tgt_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch"],
                providers=["claude"],
            )
            tgt_p.write_text(json.dumps(tgt_m), encoding="utf-8")
            with self.assertRaises(ValueError):
                reuse_baselines_from_manifest(tgt_p, legacy_m_p)

            # init --reuse-baselines <missing> exits 2 and preserves existing --out / leaves no new file
            new_out = td_p / "should_not_exist" / "manifest.json"
            rc_new = panel_main(
                ["init", "--out", str(new_out), "--reuse-baselines", str(td_p / "missing.json")]
            )
            self.assertEqual(rc_new, 2)
            self.assertFalse(new_out.exists())

            existing_bytes = tgt_p.read_bytes()
            rc_exist = panel_main(
                ["init", "--out", str(tgt_p), "--reuse-baselines", str(td_p / "missing.json")]
            )
            self.assertEqual(rc_exist, 2)
            self.assertEqual(tgt_p.read_bytes(), existing_bytes)

            # Unknown --reuse-tools raises ValueError and exits 2 via CLI
            with self.assertRaises(ValueError):
                reuse_baselines_from_manifest(tgt_p, legacy_m_p, tools=("chrome",))
            rc_bad_tool = panel_main(
                [
                    "init",
                    "--out",
                    str(new_out),
                    "--reuse-baselines",
                    str(legacy_m_p),
                    "--reuse-tools",
                    "chrome",
                ]
            )
            self.assertEqual(rc_bad_tool, 2)
            self.assertFalse(new_out.exists())

    def test_effort_reuse_validation_and_mixed_effort_score_flag(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            base_dir = td_p / "base_default_effort"
            base_p = base_dir / "manifest.json"
            base_m = build_panel_manifest(
                suite_path=SUITE_20_PATH,
                explicit_tasks=["exec_01_seed_pitch"],
                providers=["claude"],
            )
            for r in base_m["runs"]:
                r["status"] = "completed"
                art_dir = base_dir / "artifacts" / r["run_key"]
                art_dir.mkdir(parents=True, exist_ok=True)
                ext = ".pptx" if r["tool"] == "python-pptx" else ".pdf"
                af = art_dir / f"output{ext}"
                af.write_bytes(
                    _minimal_pptx_bytes("No terms") if ext == ".pptx" else _minimal_pdf_bytes("No terms")
                )
                r["artifact_path"] = str(af.resolve())
            base_p.parent.mkdir(parents=True, exist_ok=True)
            base_p.write_text(json.dumps(base_m), encoding="utf-8")

            low_out = td_p / "low_effort" / "manifest.json"
            rc_reject = panel_main(
                [
                    "init",
                    "--subset",
                    "smoke-3",
                    "--tasks",
                    "exec_01_seed_pitch",
                    "--providers",
                    "claude",
                    "--effort",
                    "low",
                    "--out",
                    str(low_out),
                    "--reuse-baselines",
                    str(base_p),
                ]
            )
            self.assertEqual(rc_reject, 2)
            self.assertFalse(low_out.exists())

            rc_allow = panel_main(
                [
                    "init",
                    "--subset",
                    "smoke-3",
                    "--tasks",
                    "exec_01_seed_pitch",
                    "--providers",
                    "claude",
                    "--effort",
                    "low",
                    "--out",
                    str(low_out),
                    "--reuse-baselines",
                    str(base_p),
                    "--allow-cross-tier-baselines",
                ]
            )
            self.assertEqual(rc_allow, 0)
            loaded = json.loads(low_out.read_text(encoding="utf-8"))
            self.assertTrue(loaded["reused_baselines"]["cross_tier"])
            self.assertEqual(loaded["effort"], "low")
            for r in loaded["runs"]:
                if r["tool"] == "sculta-doc":
                    self.assertEqual(r["effort"], "low")
                else:
                    self.assertIsNone(r["effort"])
                    self.assertTrue(r["cross_tier_baseline"])

            # score flags mixed effort even when model slugs match and cross_tier_baseline is absent
            tdir = td_p / "mixed_eff"
            tdir.mkdir()
            recs = [
                {"task_id": "exec_01_seed_pitch", "tool": "sculta-doc", "provider": "claude", "model": "claude-opus-5-5", "effort": "low", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "blind_scores": [4.5]},
                {"task_id": "exec_01_seed_pitch", "tool": "chrome-html", "provider": "claude", "model": "claude-opus-5-5", "effort": None, "status": "completed", "completion_tokens": 12000, "oracle_passed": True, "blind_scores": [4.4]},
            ]
            (tdir / "panel.json").write_text(json.dumps(recs), encoding="utf-8")
            agg = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertTrue(agg["cross_tier_comparison"])
            self.assertIn("cross_tier_warning", agg)

    def test_dim6_oracle_gated_blind_scoring_v2(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tdir = Path(td)
            # Case 1: baseline has high-beauty oracle failures / timeout / degenerate run
            recs_go = [
                {"task_id": "exec_01_seed_pitch", "tool": "sculta-doc", "provider": "claude", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "blind_scores": [4.2, 4.4]},
                {"task_id": "brief_01_rfc_protocol", "tool": "sculta-doc", "provider": "codex", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "blind_scores": [4.2, 4.4]},
                {"task_id": "poster_01_conference_a1", "tool": "sculta-doc", "provider": "agy", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "blind_scores": [4.2, 4.4]},
                # chrome-html: 1 pass (4.6) + 1 oracle fail (4.6) + 1 degenerate (4.6) -> raw 4.6, gated 1.53
                {"task_id": "exec_01_seed_pitch", "tool": "chrome-html", "provider": "claude", "status": "completed", "completion_tokens": 12000, "oracle_passed": True, "blind_scores": [4.6, 4.6]},
                {"task_id": "brief_01_rfc_protocol", "tool": "chrome-html", "provider": "codex", "status": "error", "completion_tokens": 12000, "oracle_passed": False, "blind_scores": [4.6, 4.6]},
                {"task_id": "poster_01_conference_a1", "tool": "chrome-html", "provider": "agy", "status": "completed", "completion_tokens": 12000, "oracle_passed": True, "degenerate": True, "blind_scores": [4.6, 4.6]},
            ]
            (tdir / "panel.json").write_text(json.dumps(recs_go), encoding="utf-8")
            agg_go = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertEqual(agg_go["blind_gate_basis"], "mean_oracle_gated_blind_score")
            self.assertTrue(agg_go["blind_gate_passed"])
            self.assertFalse(agg_go["blind_gate_raw_unconditional_passed"])
            self.assertEqual(agg_go["gate_status"], "GO")
            self.assertEqual(agg_go["tools"]["sculta-doc"]["mean_blind_score"], 4.3)
            self.assertEqual(agg_go["tools"]["sculta-doc"]["mean_oracle_gated_blind_score"], 4.3)
            self.assertEqual(agg_go["tools"]["chrome-html"]["mean_blind_score"], 4.6)
            self.assertEqual(agg_go["tools"]["chrome-html"]["mean_oracle_gated_blind_score"], 1.53)

            # Case 2: 100% passing baseline with higher visual score -> ITERATE
            recs_iter = [
                {"task_id": "exec_01_seed_pitch", "tool": "sculta-doc", "provider": "claude", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "blind_scores": [4.29]},
                {"task_id": "exec_01_seed_pitch", "tool": "chrome-html", "provider": "claude", "status": "completed", "completion_tokens": 12000, "oracle_passed": True, "blind_scores": [4.6]},
            ]
            (tdir / "panel.json").write_text(json.dumps(recs_iter), encoding="utf-8")
            agg_iter = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertFalse(agg_iter["blind_gate_passed"])
            self.assertFalse(agg_iter["blind_gate_raw_unconditional_passed"])
            self.assertEqual(agg_iter["gate_status"], "ITERATE")

            # Case 3: unjudged passing run yields None (never fabricates 0.0)
            recs_unjudged = [
                {"task_id": "exec_01_seed_pitch", "tool": "sculta-doc", "provider": "claude", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "blind_scores": []},
                {"task_id": "exec_01_seed_pitch", "tool": "chrome-html", "provider": "claude", "status": "completed", "completion_tokens": 12000, "oracle_passed": True, "blind_scores": [4.4]},
            ]
            (tdir / "panel.json").write_text(json.dumps(recs_unjudged), encoding="utf-8")
            agg_unj = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertIsNone(agg_unj["tools"]["sculta-doc"]["mean_oracle_gated_blind_score"])
            self.assertIsNone(agg_unj["blind_gate_passed"])

            # Case 4: 0-pass baseline with mix of rendered failures and empty timeouts -> 0.0 gated, raw preserved
            recs_zero = [
                {"task_id": "exec_01_seed_pitch", "tool": "sculta-doc", "provider": "claude", "status": "completed", "completion_tokens": 5000, "oracle_passed": True, "blind_scores": [4.2]},
                {"task_id": "exec_01_seed_pitch", "tool": "python-pptx", "provider": "claude", "status": "completed", "completion_tokens": 12000, "oracle_passed": False, "blind_scores": [3.4, 3.8]},
                {"task_id": "brief_01_rfc_protocol", "tool": "python-pptx", "provider": "codex", "status": "error", "completion_tokens": 12000, "oracle_passed": False, "blind_scores": []},
            ]
            (tdir / "panel.json").write_text(json.dumps(recs_zero), encoding="utf-8")
            agg_zero = aggregate_agent_panel(SUITE_20_PATH, tdir, verify_artifacts=False)
            self.assertEqual(agg_zero["tools"]["python-pptx"]["mean_oracle_gated_blind_score"], 0.0)
            self.assertEqual(agg_zero["tools"]["python-pptx"]["mean_blind_score"], 3.6)
            self.assertTrue(agg_zero["blind_gate_passed"])


if __name__ == "__main__":
    unittest.main()
