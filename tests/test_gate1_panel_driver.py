import io
import json
import os
import stat
import tempfile
import unittest
import zipfile
from collections import Counter
from pathlib import Path
from unittest import mock

from oracles.pdf_oracle import RgbImage, decode_png_rgb
from runners.gate1_agent_panel import (
    STRATIFIED_8_TASK_IDS,
    build_panel_manifest,
    main as panel_main,
    reparse_panel_entries,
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


if __name__ == "__main__":
    unittest.main()
