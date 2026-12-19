#!/usr/bin/env python3
"""Provider CLI runners, log parsers, and cross-provider blind vision judges.

Supports headless execution and structured telemetry extraction for:
- `claude` (`claude -p --output-format stream-json ...`)
- `codex`  (`codex exec --json ...`)
- `agy`    (`agy -p --output-format stream-json ...`)

Enforces zero leakage of reference fixtures or external oracle scripts into
agent sandboxes, and prohibits an authoring provider family from acting as its
own blind visual judge.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from runners.gate1_bench import estimate_tokens, find_chrome_bin, find_sculta_bin

DEFAULT_PROVIDER_MODELS: dict[str, str] = {
    "claude": "claude-opus-5-5",
    "codex": "gpt-6.3-astra",
    "agy": "gemini-4-neon-high",
}

DEFAULT_JUDGE_MODELS: dict[str, str] = {
    "claude": "claude-opus-5-5",
    "codex": "gpt-6.3-astra",
    "agy": "gemini-4-neon-high",
}

FAST_PROVIDER_MODELS: dict[str, str] = {
    "claude": "claude-sonnet-5-5",
    "codex": "gpt-6.2-sol",
    "agy": "gemini-helium-high",
}

FAST_JUDGE_MODELS: dict[str, str] = dict(FAST_PROVIDER_MODELS)

PROVIDER_TIERS: dict[str, dict[str, str]] = {
    "flagship": DEFAULT_PROVIDER_MODELS,
    "fast": FAST_PROVIDER_MODELS,
}

JUDGE_TIERS: dict[str, dict[str, str]] = {
    "flagship": DEFAULT_JUDGE_MODELS,
    "fast": FAST_JUDGE_MODELS,
}

FORMAT_SPECS: dict[str, dict[str, str]] = {
    "deck-16x9": {
        "pt": "960pt x 540pt",
        "in": "13.333in x 7.5in",
        "css": "13.333in 7.5in",
        "pptx_w": "13.333",
        "pptx_h": "7.5",
    },
    "deck-4x3": {
        "pt": "800pt x 600pt",
        "in": "11.111in x 8.333in",
        "css": "11.111in 8.333in",
        "pptx_w": "11.111",
        "pptx_h": "8.333",
    },
    "letter": {
        "pt": "612pt x 792pt",
        "in": "8.5in x 11in",
        "css": "8.5in 11in",
        "pptx_w": "8.5",
        "pptx_h": "11.0",
    },
    "a4": {
        "pt": "595.28pt x 841.89pt",
        "in": "8.268in x 11.693in (210mm x 297mm)",
        "css": "210mm 297mm",
        "pptx_w": "8.268",
        "pptx_h": "11.693",
    },
    "poster-a1": {
        "pt": "1683.78pt x 2383.94pt",
        "in": "23.386in x 33.110in (594mm x 841mm)",
        "css": "594mm 841mm",
        "pptx_w": "23.386",
        "pptx_h": "33.110",
    },
}

# Approximate per-1M-token USD pricing fallback for CLI providers that omit cost_usd.
ESTIMATED_RATES_PER_M: dict[str, tuple[float, float]] = {
    "gpt-6.3-astra": (5.0, 20.0),
    "gpt-6.2-sol": (1.5, 6.0),
    "gpt-6.1-terra": (0.5, 2.0),
    "gemini-4-neon-high": (2.5, 10.0),
    "gemini-4-neon": (2.5, 10.0),
    "gemini-4-hydrogen-high": (0.5, 2.0),
    "gemini-helium-high": (0.5, 2.0),
    "gemini-helium-medium": (0.5, 2.0),
    "claude-sonnet-5-5": (3.0, 15.0),
}


def normalize_prompt_text(prompt: str) -> str:
    """Normalizes ephemeral sandbox and binary paths in rendered task prompts."""
    txt = prompt
    m_wd = re.search(r"in the current workspace \(([^)]+)\)", txt)
    if m_wd:
        wd = m_wd.group(1)
        if wd and wd != "<WORKDIR>":
            txt = txt.replace(wd, "<WORKDIR>")
    txt = re.sub(r'"[^"]*" --headless=new', '"<CHROME>" --headless=new', txt)
    txt = re.sub(r'"[^"]*" \./build_deck\.py', '"<PPTX_PY>" ./build_deck.py', txt)
    txt = re.sub(
        r'(?:"[^"]*"|[^\s`]+)\s+(spec --topic recipes|eval \./doc\.typ|finalize \./doc\.typ)',
        r"<SCULTA> \1",
        txt,
    )
    return txt


def canonical_prompt_for_task(
    task: dict,
    tool: str,
    *,
    assets_dir: Path | None = None,
) -> str:
    """Renders the normalized canonical prompt for a `(task, tool)` arm."""
    asset_names: list[str] | None = None
    if assets_dir is not None and assets_dir.is_dir():
        asset_names = sorted(p.name for p in assets_dir.iterdir() if p.is_file())
    placeholder_bins = {
        "sculta_bin": "<SCULTA>",
        "chrome_bin": "<CHROME>",
        "pptx_py": "<PPTX_PY>",
    }
    raw_prompt = build_task_prompt(
        task,
        tool,
        Path("<WORKDIR>"),
        placeholder_bins,
        asset_names=asset_names,
    )
    return normalize_prompt_text(raw_prompt)


def compute_prompt_hash(
    task: dict,
    tool: str,
    *,
    assets_dir: Path | None = None,
    effort: str | None = None,  # noqa: ARG001 - retained for caller compatibility; effort is compared separately.
) -> str:
    """Returns a deterministic SHA-256 digest of normalized prompt text and asset contents."""
    asset_digests: list[list[str]] | None = None
    if assets_dir is not None and assets_dir.is_dir():
        asset_digests = [
            [p.name, hashlib.sha256(p.read_bytes()).hexdigest()]
            for p in sorted(assets_dir.iterdir(), key=lambda x: x.name)
            if p.is_file()
        ]
    canonical = {
        "prompt_norm": canonical_prompt_for_task(task, tool, assets_dir=assets_dir),
        "assets": asset_digests,
    }
    raw = json.dumps(canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def ensure_path_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """Prepends `~/.local/bin` and `/opt/homebrew/bin` cleanly to subprocess PATH."""
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    prefixes = [
        str(Path.home() / ".local" / "bin"),
        "/opt/homebrew/bin",
    ]
    current = env.get("PATH", "")
    parts = [p for p in current.split(os.pathsep) if p]
    for p in reversed(prefixes):
        if p not in parts:
            parts.insert(0, p)
    env["PATH"] = os.pathsep.join(parts)
    return env


def resolve_tool_bins(
    bench_root: Path,
    sculta_bin: Path | None = None,
    chrome_bin: Path | None = None,
    pptx_py: Path | None = None,
) -> dict[str, str]:
    """Resolves absolute paths to `sculta-doc`, Chrome, and `.pptx-venv` Python."""
    sb = find_sculta_bin(sculta_bin)
    cb = find_chrome_bin(chrome_bin)
    if pptx_py is None:
        candidate = bench_root / "runs" / ".pptx-venv" / "bin" / "python3"
        if not candidate.is_file():
            raise FileNotFoundError(
                f"python-pptx venv missing at {candidate}; run gate1_bench.py once or pass --pptx-py"
            )
        pp = candidate
    else:
        pp = pptx_py
    return {
        "sculta_bin": str(sb.resolve()),
        "chrome_bin": str(cb.resolve()),
        # Preserve venv symlink path (dereferencing loses pyvenv.cfg site-packages).
        "pptx_py": os.path.abspath(pp),
    }


def _extract_command_text(cmd_value: object) -> str:
    if isinstance(cmd_value, str):
        return cmd_value
    if isinstance(cmd_value, list):
        return " ".join(str(x) for x in cmd_value)
    return ""


def _is_build_bash_cmd(cmd: str, tool: str) -> bool:
    c = cmd.strip()
    if not c:
        return False
    if tool == "sculta-doc":
        return "sculta-doc" in c and re.search(r"\beval\b", c) is not None
    if tool == "chrome-html":
        return "--print-to-pdf" in c or "google chrome" in c.lower() or "chromium" in c.lower()
    if tool == "python-pptx":
        if "pip " in c or "--version" in c:
            return False
        return (".py" in c and "python" in c.lower()) or "build_deck" in c
    return False


def _detect_forbidden_tool_use(tool: str, name: str, arg_text: str) -> str | None:
    low_name = name.lower()
    low_arg = arg_text.lower()
    if tool in ("chrome-html", "python-pptx"):
        if (
            "mcp__" in low_name
            or "sculta" in low_name
            or "craft_" in low_name
            or low_name == "mcp_tool_call"
        ):
            return f"baseline `{tool}` invoked forbidden MCP/tool `{name}`"
        if low_name in ("bash", "command_execution", "run_command"):
            # Match actual sculta-doc / sculta-mcp binary/subcommand execution, not prose strings.
            if re.search(
                r"(?:^|\n|[;&|]\s*|/(?:[^\s/]+/)*)sculta-(?:doc|mcp)\s+(?:eval|inspect|tx|export|mcp|finalize|bench)\b",
                low_arg,
            ) or re.search(r"/(?:target|bin)/sculta-(?:doc|mcp)\b", low_arg):
                return f"baseline `{tool}` shell command invoked forbidden `{name}` / sculta"
    return None


def build_task_prompt(
    task: dict,
    tool: str,
    workdir: Path,
    bins: dict[str, str],
    *,
    asset_names: list[str] | None = None,
) -> str:
    """Constructs the natural-language task prompt without oracle or reference leakage."""
    fmt = task["format"]
    spec = FORMAT_SPECS.get(fmt, FORMAT_SPECS["deck-16x9"])
    if asset_names is not None:
        asset_files = sorted(asset_names)
    else:
        assets_dir = workdir / "assets"
        asset_files = (
            sorted(p.name for p in assets_dir.iterdir() if p.is_file())
            if assets_dir.is_dir()
            else []
        )
    asset_listing = ", ".join(f"./assets/{name}" for name in asset_files) if asset_files else "(none)"
    req_terms = ", ".join(f'"{t}"' for t in task.get("required_terms", []))

    common = f"""Produce a polished, publication-grade deliverable in the current workspace ({workdir}) for this task:

Task: {task["prompt"]}

Hard Requirements:
- Format: `{fmt}` ({spec["pt"]} / {spec["in"]})
- Theme: `{task.get("theme", "slate-light")}` (high contrast WCAG AA readability)
- Minimum pages/slides: {task["min_pages"]}
- Minimum body/label font size: {task["min_font_pt"]} pt (no tiny unreadable text)
- Required exact terms (include naturally in visible copy): {req_terms}
- Available local assets in `./assets/`: {asset_listing}
- Layout hygiene: zero text/image overlap, zero clipped text or overflow past page margins, generous whitespace, balanced alignment.
- Representative content: where specific numbers or copy are not enumerated in the prompt, use realistic, internally consistent illustrative values rather than empty "TBD" / "Not provided" placeholders.
"""

    if tool == "sculta-doc":
        tool_guide = f"""Tooling (`Sculta-Doc`):
- Start with one quick call to `inspect(topic="recipes")` (or `{bins["sculta_bin"]} spec --topic recipes`) for layout budgets, gotchas, and copy-ready skeletons.
- Write Typst source to `./doc.typ` importing `#import "@sculta/doc:0.1.0": *` (prefer `@sculta/doc` primitives: `#doc-setup`, `#cover-slide`, `#slide`, `#section-page`, `#cols`, `#grid`, `#stack`, `#card(variant: "flat"|"panel", accent:)`, `#metric`, `#badge`, `#bar-chart`, `#timeline`, `#callout`, `#comparison`, `#table-clean`, `#figure-ref`).
- Check exact signatures/themes/lint rules via `inspect` (`topic="recipes"`, `"primitives"`, `"themes"`, `"layouts"`, `"lints"`, `"sidecars"`, `"versioning"`) if needed.
- On dark themes (`slate-dark`, `midnight-dark`), prefer dark asset variants (`*_dark.svg`) in `./assets/` or `#figure-ref(..., frame: true)`.
- Compile, lint, and render visual contact-sheet proof in one call using `sculta_doc` MCP tool `eval` (`out: ["output.pdf", "proof_grid.png"]`, `pages: "grid"`, `strict: true`) or CLI:
  `{bins["sculta_bin"]} eval ./doc.typ --out ./output.pdf --out ./proof_grid.png --pages grid`
- Inspect the rendered PNG proof and any structured lint diagnostics (`OVERFLOW`, `COLLISION`, `CONTRAST`, `TYPOGRAPHY`, `ALIGNMENT`, `ASSET_INTEGRITY`, `REPRODUCIBILITY`), fixing `./doc.typ` until strict lint passes cleanly (`ok: true`, `errors: 0`).
- If the task asks for a finalized version-locked document (`status: "final"`), invoke `tx(action="finalize")` / `{bins["sculta_bin"]} finalize ./doc.typ` after writing `./doc.typ` and before final export.
- Required final file: `./output.pdf`.
"""
    elif tool == "chrome-html":
        tool_guide = f"""Tooling (`Chrome HTML->PDF`):
- Author a self-contained `./index.html` using clean HTML + CSS (`@page {{ size: {spec["css"]}; margin: 0; }}` with explicit page-break containers sized to match {spec["in"]}, local `./assets/` paths if images are needed).
- Compile `./index.html` into `./output.pdf` using headless Chrome:
  `"{bins["chrome_bin"]}" --headless=new --disable-gpu --no-pdf-header-footer --no-first-run --user-data-dir=./.chrome-profile --print-to-pdf=./output.pdf file://{workdir}/index.html`
- You may render pages with `pdftoppm -png -r 96 ./output.pdf ./preview` and inspect PNGs to verify page breaks, overflow, collisions, and contrast, iterating on `./index.html` until clean.
- Forbidden: do NOT invoke any MCP servers, Typst, `sculta`, `python-pptx`, or Office apps.
- Required final file: `./output.pdf`.
"""
    elif tool == "python-pptx":
        tool_guide = f"""Tooling (`python-pptx`):
- Author `./build_deck.py` using Python `python-pptx` (`Presentation()` with `slide_width = Inches({spec["pptx_w"]})`, `slide_height = Inches({spec["pptx_h"]})`) and run it to write `./output.pptx`:
  `"{bins["pptx_py"]}" ./build_deck.py ./output.pptx`
- For any `.svg` asset you wish to embed in `.pptx`, use its matching `.png` sibling in `./assets/` (`python-pptx` embeds PNGs natively).
- Check container dimensions, font sizes, contrast, line wraps, and non-overlapping frame bounds carefully in code (and you may use `qlmanage -t -s 1200 -o . ./output.pptx` if helpful) before finishing.
- Forbidden: do NOT invoke any MCP servers, Chrome HTML->PDF, Typst, `sculta`, LibreOffice, or Keynote.
- Required final file: `./output.pptx`.
"""
    else:
        raise ValueError(f"unsupported tool `{tool}`")

    footer = f"""Constraints:
- Work strictly inside `{workdir}`. Do not search or read files in parent directories or external repositories.
- Do not fabricate hidden/1pt/off-canvas text or inspect external grading scripts.
- When finished, briefly confirm the output filename and page count."""
    return f"{common}\n{tool_guide}\n{footer}\n"


def build_claude_cmd(
    *,
    prompt: str,
    model: str,
    mcp_config_path: Path,
    allowed_tools: list[str] | None = None,
    json_schema: dict | None = None,
    output_format: str = "stream-json",
    effort: str | None = None,
    max_budget_usd: float | None = None,
) -> list[str]:
    cmd = [
        "claude",
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        output_format,
    ]
    if output_format == "stream-json":
        cmd.append("--verbose")
    cmd.extend(
        [
            "--no-session-persistence",
            "--permission-mode",
            "bypassPermissions",
            "--strict-mcp-config",
            "--mcp-config",
            str(mcp_config_path.resolve()),
        ]
    )
    if allowed_tools is not None:
        cmd.extend(["--tools", ",".join(allowed_tools) if allowed_tools else ""])
    if effort:
        cmd.extend(["--effort", effort])
    if max_budget_usd is not None:
        cmd.extend(["--max-budget-usd", str(max_budget_usd)])
    if json_schema is not None:
        cmd.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"))])
    return cmd


def build_codex_cmd(
    *,
    prompt: str,
    model: str,
    workdir: Path,
    sculta_bin: str | None = None,
    sandbox_mode: str = "bypass",
    attach_sculta_mcp: bool = False,
    images: list[Path] | None = None,
    output_schema_path: Path | None = None,
    last_message_path: Path | None = None,
    effort: str | None = None,
) -> list[str]:
    cmd = [
        "codex",
        "exec",
        "--json",
        "--ephemeral",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "-C",
        str(workdir.resolve()),
        "-m",
        model,
    ]
    if sandbox_mode == "bypass":
        cmd.append("--dangerously-bypass-approvals-and-sandbox")
    else:
        cmd.extend(["-c", 'approval_policy="never"', "-s", sandbox_mode])
    if effort:
        cmd.extend(["-c", f"model_reasoning_effort={json.dumps(effort)}"])
    if attach_sculta_mcp and sculta_bin:
        cmd.extend(
            [
                "-c",
                f"mcp_servers.sculta_doc.command={json.dumps(sculta_bin)}",
                "-c",
                f"mcp_servers.sculta_doc.args={json.dumps(['mcp', '--root', str(workdir)])}",
            ]
        )
    if images:
        for img in images:
            cmd.extend(["-i", str(img)])
    if output_schema_path is not None:
        cmd.extend(["--output-schema", str(output_schema_path)])
    if last_message_path is not None:
        cmd.extend(["-o", str(last_message_path)])
    cmd.append(prompt)
    return cmd


def build_agy_cmd(
    *,
    prompt: str,
    model: str,
    timeout_sec: int,
    json_schema: dict | None = None,
    output_format: str = "stream-json",
    effort: str | None = None,
) -> list[str]:
    cmd = [
        "agy",
        "-p",
        prompt,
        "--model",
        model,
        "--output-format",
        output_format,
        "--mode",
        "auto",
        "--dangerously-skip-permissions",
        "--disable-slash-commands",
        "--no-server",
        "--print-timeout",
        f"{max(30, int(timeout_sec))}s",
    ]
    if effort:
        cmd.extend(["--effort", effort])
    if json_schema is not None:
        cmd.extend(["--json-schema", json.dumps(json_schema, separators=(",", ":"))])
    return cmd


def parse_claude_stream(stdout: str, tool: str) -> dict:
    """Extracts tokens, turns, repair_turns, cost, and tool calls from Claude NDJSON."""
    result_ev: dict | None = None
    tool_calls: list[dict] = []
    assistant_text: list[str] = []
    seen_msg_usage: dict[str, tuple[int, int]] = {}
    build_calls = 0
    guardrail_errors: list[str] = []

    for line_idx, line in enumerate(stdout.splitlines()):
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            continue
        etype = ev.get("type")
        if etype == "assistant":
            msg = ev.get("message") or {}
            msg_id = str(msg.get("id") or ev.get("uuid") or f"line_{line_idx}")
            u = msg.get("usage")
            if isinstance(u, dict):
                out_t = int(u.get("output_tokens") or 0)
                in_t = (
                    int(u.get("input_tokens") or 0)
                    + int(u.get("cache_read_input_tokens") or 0)
                    + int(u.get("cache_creation_input_tokens") or 0)
                )
                prev_out, prev_in = seen_msg_usage.get(msg_id, (0, 0))
                seen_msg_usage[msg_id] = (max(prev_out, out_t), max(prev_in, in_t))
            for blk in msg.get("content") or []:
                if not isinstance(blk, dict):
                    continue
                btype = blk.get("type")
                if btype == "text" and isinstance(blk.get("text"), str):
                    assistant_text.append(blk["text"])
                elif btype == "tool_use":
                    tname = str(blk.get("name", ""))
                    tinput = blk.get("input") or {}
                    arg_str = json.dumps(tinput) if isinstance(tinput, dict) else str(tinput)
                    tool_calls.append({"name": tname, "arg_preview": arg_str[:160]})
                    err = _detect_forbidden_tool_use(tool, tname, arg_str)
                    if err:
                        guardrail_errors.append(err)
                    if tool == "sculta-doc" and (tname == "eval" or tname.endswith("__eval")):
                        build_calls += 1
                    elif tname == "Bash" and isinstance(tinput, dict):
                        if _is_build_bash_cmd(_extract_command_text(tinput.get("command")), tool):
                            build_calls += 1
        elif etype == "result":
            result_ev = ev

    completion_tokens = 0
    input_tokens = 0
    turns = 0
    cost_usd = 0.0
    is_error = True
    stop_reason = None

    if result_ev is not None:
        turns = int(result_ev.get("num_turns") or 0)
        cost_usd = float(result_ev.get("total_cost_usd") or 0.0)
        is_error = bool(result_ev.get("is_error"))
        stop_reason = result_ev.get("stop_reason") or result_ev.get("subtype")

        model_usage = result_ev.get("modelUsage") or {}
        if isinstance(model_usage, dict) and model_usage:
            completion_tokens = sum(
                int(m.get("outputTokens") or 0)
                for m in model_usage.values()
                if isinstance(m, dict)
            )
            input_tokens = sum(
                int(m.get("inputTokens") or 0)
                + int(m.get("cacheReadInputTokens") or 0)
                + int(m.get("cacheCreationInputTokens") or 0)
                for m in model_usage.values()
                if isinstance(m, dict)
            )
        if completion_tokens == 0 and isinstance(result_ev.get("usage"), dict):
            u = result_ev["usage"]
            completion_tokens = int(u.get("output_tokens") or 0)
            input_tokens = (
                int(u.get("input_tokens") or 0)
                + int(u.get("cache_read_input_tokens") or 0)
                + int(u.get("cache_creation_input_tokens") or 0)
            )
    else:
        completion_tokens = sum(pair[0] for pair in seen_msg_usage.values())
        input_tokens = sum(pair[1] for pair in seen_msg_usage.values())
        if seen_msg_usage:
            turns = len(seen_msg_usage)

    tokens_estimated = False
    if completion_tokens == 0 and (assistant_text or tool_calls):
        corpus = "\n".join(assistant_text) + ("\n" + json.dumps(tool_calls) if tool_calls else "")
        completion_tokens = estimate_tokens(corpus)
        tokens_estimated = True

    if turns == 0 and tool_calls:
        turns = len(tool_calls) + 1

    return {
        "completion_tokens": completion_tokens,
        "input_tokens": input_tokens,
        "tokens_estimated": tokens_estimated,
        "turns": turns,
        "build_calls": build_calls,
        "repair_turns": max(0, build_calls - 1),
        "cost_usd": round(cost_usd, 6),
        "cost_estimated": False,
        "tool_calls": tool_calls,
        "is_error": is_error,
        "stop_reason": stop_reason,
        "guardrail_errors": guardrail_errors,
    }


def _estimate_cost(model: str, input_tok: int, output_tok: int, cached_tok: int = 0) -> float:
    in_rate, out_rate = ESTIMATED_RATES_PER_M.get(model, (2.5, 10.0))
    uncached = max(0, input_tok - cached_tok)
    cached_cost = (cached_tok / 1_000_000.0) * (in_rate * 0.25)
    uncached_cost = (uncached / 1_000_000.0) * in_rate
    out_cost = (output_tok / 1_000_000.0) * out_rate
    return round(uncached_cost + cached_cost + out_cost, 6)


def parse_codex_jsonl(stdout: str, tool: str, model: str = "gpt-6.3-astra") -> dict:
    """Extracts tokens, turns, repair_turns, and tool calls from Codex `--json` JSONL."""
    completion_tokens = 0
    input_tokens = 0
    cached_tokens = 0
    tool_calls: list[dict] = []
    agent_texts: list[str] = []
    build_calls = 0
    turn_started = 0
    turn_completed = 0
    error_msgs: list[str] = []
    guardrail_errors: list[str] = []

    for line in stdout.splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            continue
        etype = ev.get("type")
        if etype == "turn.started":
            turn_started += 1
        elif etype == "turn.completed":
            turn_completed += 1
            usage = ev.get("usage") or {}
            completion_tokens += int(usage.get("output_tokens") or 0)
            input_tokens += int(usage.get("input_tokens") or 0)
            cached_tokens += int(usage.get("cached_input_tokens") or 0)
        elif etype == "error":
            error_msgs.append(str(ev.get("message") or ev))
        elif etype == "item.completed":
            item = ev.get("item") or {}
            itype = str(item.get("type") or "")
            if itype == "agent_message" and isinstance(item.get("text"), str):
                agent_texts.append(item["text"])
            elif itype == "command_execution":
                cmd = _extract_command_text(item.get("command"))
                tool_calls.append({"name": "command_execution", "arg_preview": cmd[:160]})
                err = _detect_forbidden_tool_use(tool, "command_execution", cmd)
                if err:
                    guardrail_errors.append(err)
                if _is_build_bash_cmd(cmd, tool):
                    build_calls += 1
            elif itype == "mcp_tool_call":
                tname = f"{item.get('server', '')}.{item.get('tool', '')}".strip(".")
                arg_str = json.dumps(item.get("arguments") or {})
                tool_calls.append({"name": tname or "mcp_tool_call", "arg_preview": arg_str[:160]})
                err = _detect_forbidden_tool_use(tool, tname, arg_str)
                if err:
                    guardrail_errors.append(err)
                if tool == "sculta-doc" and (
                    str(item.get("tool", "")).lower() == "eval" or tname.endswith(".eval")
                ):
                    build_calls += 1
            elif itype == "file_change":
                tool_calls.append({"name": "file_change", "arg_preview": str(item.get("changes", ""))[:120]})

    tokens_estimated = False
    if completion_tokens == 0 and agent_texts:
        completion_tokens = estimate_tokens("\n".join(agent_texts))
        tokens_estimated = True

    turns = max(turn_completed, turn_started, len(tool_calls) + (1 if agent_texts else 0))
    cost_usd = _estimate_cost(model, input_tokens, completion_tokens, cached_tokens)
    return {
        "completion_tokens": completion_tokens,
        "input_tokens": input_tokens,
        "tokens_estimated": tokens_estimated,
        "turns": turns,
        "build_calls": build_calls,
        "repair_turns": max(0, build_calls - 1),
        "cost_usd": cost_usd,
        "cost_estimated": True,
        "tool_calls": tool_calls,
        "is_error": turn_completed == 0 or bool(error_msgs),
        "stop_reason": "completed" if turn_completed > 0 else "failed",
        "guardrail_errors": guardrail_errors,
    }


def _find_first_numeric(obj: object, keys: tuple[str, ...]) -> float | None:
    if isinstance(obj, dict):
        for k in keys:
            val = obj.get(k)
            if isinstance(val, (int, float)):
                return float(val)
        for v in obj.values():
            found = _find_first_numeric(v, keys)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_first_numeric(v, keys)
            if found is not None:
                return found
    return None


def parse_agy_output(stdout: str, tool: str, model: str = "gemini-4-neon-high") -> dict:
    """Parser for `agy --output-format stream-json|json` telemetry (`step_update` & legacy envelopes)."""
    events: list[dict] = []
    stripped = stdout.strip()
    if stripped.startswith("{") and stripped.endswith("}") and "\n" not in stripped:
        try:
            events = [json.loads(stripped)]
        except json.JSONDecodeError:
            events = []
    if not events:
        for line in stdout.splitlines():
            s = line.strip()
            if not s.startswith("{"):
                continue
            try:
                events.append(json.loads(s))
            except json.JSONDecodeError:
                continue

    completion_tokens = 0
    input_tokens = 0
    cached_tokens = 0
    step_output_tokens = 0
    step_input_tokens = 0
    step_cached_tokens = 0
    step_turns = 0
    seen_done_steps: set[int] = set()
    cost_usd = 0.0
    tool_calls: list[dict] = []
    texts: list[str] = []
    build_calls = 0
    explicit_turns = 0
    has_result = False
    is_error = False
    guardrail_errors: list[str] = []

    out_keys = ("output_tokens", "outputTokens", "candidatesTokenCount", "completion_tokens")
    in_keys = ("input_tokens", "inputTokens", "promptTokenCount")
    cost_keys = ("total_cost_usd", "cost_usd", "costUSD")

    for ev in events:
        # 1. Native `agy` NDJSON schema (`event`: init | step_update | result)
        ev_kind = str(ev.get("event") or "").lower()
        if ev_kind == "step_update":
            su = ev.get("step_update") or {}
            if str(su.get("state") or "").upper() != "DONE":
                continue
            step_idx = su.get("step_index")
            if isinstance(step_idx, int):
                if step_idx in seen_done_steps:
                    continue
                seen_done_steps.add(step_idx)
            stype = str(su.get("step_type") or "").lower()
            if stype == "agent_response":
                step_turns += 1
                usage = su.get("usage") or {}
                step_output_tokens += int(usage.get("output_tokens") or 0)
                step_input_tokens += int(usage.get("input_tokens") or 0) + int(
                    usage.get("cache_read_tokens") or 0
                )
                step_cached_tokens += int(usage.get("cache_read_tokens") or 0)
            elif stype == "tool":
                tname = str(su.get("tool_name") or "")
                params = (su.get("tool_info") or {}).get("parameters") or {}
                if isinstance(params, dict) and "CommandLine" in params:
                    arg_str = str(params.get("CommandLine") or "")
                elif isinstance(params, dict):
                    arg_str = json.dumps(params)
                else:
                    arg_str = str(params)
                tool_calls.append({"name": tname, "arg_preview": arg_str[:160]})
                err = _detect_forbidden_tool_use(tool, tname, arg_str)
                if err:
                    guardrail_errors.append(err)
                if tool == "sculta-doc" and (tname == "eval" or tname.endswith("eval")):
                    build_calls += 1
                elif _is_build_bash_cmd(arg_str, tool):
                    build_calls += 1
            continue

        if ev_kind == "result" and isinstance(ev.get("result"), dict):
            res = ev["result"]
            has_result = True
            status_str = str(res.get("status") or "").upper()
            if status_str and status_str != "SUCCESS":
                is_error = True
            usage = res.get("usage") or {}
            res_out = int(usage.get("output_tokens") or 0)
            res_in = int(usage.get("input_tokens") or 0) + int(
                usage.get("cache_read_tokens") or 0
            )
            res_cached = int(usage.get("cache_read_tokens") or 0)
            completion_tokens = max(completion_tokens, res_out)
            input_tokens = max(input_tokens, res_in)
            cached_tokens = max(cached_tokens, res_cached)
            if isinstance(res.get("num_turns"), int):
                explicit_turns = max(explicit_turns, int(res["num_turns"]))
            if isinstance(res.get("response"), str):
                texts.append(res["response"])
            continue

        # 2. Fallback generic `type`-keyed JSON schema
        etype = str(ev.get("type") or "").lower()
        if etype == "result" or "result" in ev:
            has_result = True
            if ev.get("is_error") or str(ev.get("status", "")).lower() == "error":
                is_error = True
        nt = ev.get("num_turns") or ev.get("turns")
        if isinstance(nt, int):
            explicit_turns = max(explicit_turns, nt)

        out_val = _find_first_numeric(ev.get("usage") or ev.get("modelUsage") or ev, out_keys)
        if out_val is not None:
            completion_tokens = max(completion_tokens, int(out_val))
        in_val = _find_first_numeric(ev.get("usage") or ev.get("modelUsage") or ev, in_keys)
        if in_val is not None:
            input_tokens = max(input_tokens, int(in_val))
        c_val = _find_first_numeric(ev, cost_keys)
        if c_val is not None:
            cost_usd = max(cost_usd, float(c_val))

        for txt_key in ("text", "result", "response", "delta"):
            val = ev.get(txt_key)
            if isinstance(val, str) and val.strip():
                texts.append(val)

        msg = ev.get("message")
        blocks = msg.get("content") if isinstance(msg, dict) else ev.get("content")
        if isinstance(blocks, list):
            for blk in blocks:
                if not isinstance(blk, dict):
                    continue
                if isinstance(blk.get("text"), str):
                    texts.append(blk["text"])
                btype = str(blk.get("type") or "").lower()
                if btype in ("tool_use", "functioncall", "tool_call") or "name" in blk and "input" in blk:
                    tname = str(blk.get("name") or "")
                    arg_obj = blk.get("input") or blk.get("args") or {}
                    arg_str = json.dumps(arg_obj) if isinstance(arg_obj, (dict, list)) else str(arg_obj)
                    tool_calls.append({"name": tname, "arg_preview": arg_str[:160]})
                    err = _detect_forbidden_tool_use(tool, tname, arg_str)
                    if err:
                        guardrail_errors.append(err)
                    if tool == "sculta-doc" and (tname == "eval" or tname.endswith("eval")):
                        build_calls += 1
                    elif _is_build_bash_cmd(arg_str, tool):
                        build_calls += 1

        if etype in ("tool_use", "tool_call", "function_call"):
            tname = str(ev.get("name") or ev.get("tool") or "")
            arg_obj = ev.get("input") or ev.get("arguments") or {}
            arg_str = json.dumps(arg_obj) if isinstance(arg_obj, (dict, list)) else str(arg_obj)
            tool_calls.append({"name": tname, "arg_preview": arg_str[:160]})
            err = _detect_forbidden_tool_use(tool, tname, arg_str)
            if err:
                guardrail_errors.append(err)
            if tool == "sculta-doc" and (tname == "eval" or tname.endswith("eval")):
                build_calls += 1
            elif _is_build_bash_cmd(arg_str, tool):
                build_calls += 1

    if completion_tokens == 0 and step_output_tokens > 0:
        completion_tokens = step_output_tokens
    if input_tokens == 0 and step_input_tokens > 0:
        input_tokens = step_input_tokens
    if cached_tokens == 0 and step_cached_tokens > 0:
        cached_tokens = step_cached_tokens

    tokens_estimated = False
    if completion_tokens == 0:
        corpus = "\n".join(texts) + "\n" + json.dumps(tool_calls) if events else stdout
        if corpus.strip():
            completion_tokens = estimate_tokens(corpus)
            tokens_estimated = True

    cost_estimated = False
    if cost_usd == 0.0 and (completion_tokens > 0 or input_tokens > 0):
        cost_usd = _estimate_cost(model, input_tokens, completion_tokens, cached_tokens)
        cost_estimated = True

    turns = (
        step_turns
        if step_turns > 0
        else max(
            explicit_turns,
            len(tool_calls) + 1 if (tool_calls or texts or stdout.strip()) else 0,
        )
    )
    return {
        "completion_tokens": completion_tokens,
        "input_tokens": input_tokens,
        "tokens_estimated": tokens_estimated,
        "turns": turns,
        "build_calls": build_calls,
        "repair_turns": max(0, build_calls - 1),
        "cost_usd": round(cost_usd, 6),
        "cost_estimated": cost_estimated,
        "tool_calls": tool_calls,
        "is_error": is_error or (not has_result and not seen_done_steps and not events and not stdout.strip()),
        "stop_reason": "completed" if (has_result and not is_error) else "failed",
        "guardrail_errors": guardrail_errors,
    }


def parse_provider_output(provider: str, stdout: str, tool: str, model: str) -> dict:
    if provider == "claude":
        return parse_claude_stream(stdout, tool)
    if provider == "codex":
        return parse_codex_jsonl(stdout, tool, model=model)
    if provider == "agy":
        return parse_agy_output(stdout, tool, model=model)
    raise ValueError(f"unsupported provider `{provider}`")


def execute_provider_run(
    *,
    provider: str,
    model: str,
    tool: str,
    task: dict,
    workdir: Path,
    meta_dir: Path,
    bins: dict[str, str],
    timeout_sec: int = 300,
    codex_sandbox: str = "bypass",
    effort: str | None = None,
    max_budget_usd: float | None = None,
    dry_run: bool = False,
) -> dict:
    """Runs one `(task, provider, tool)` arm inside an isolated sandbox workdir."""
    prompt = build_task_prompt(task, tool, workdir, bins)
    meta_dir = meta_dir.resolve()
    mcp_cfg_path = (meta_dir / "mcp_config.json").resolve()
    if tool == "sculta-doc":
        mcp_payload = {
            "mcpServers": {
                "sculta_doc": {
                    "command": bins["sculta_bin"],
                    "args": ["mcp", "--root", str(workdir)],
                }
            }
        }
    else:
        mcp_payload = {"mcpServers": {}}

    if provider == "claude":
        cmd = build_claude_cmd(
            prompt=prompt,
            model=model,
            mcp_config_path=mcp_cfg_path,
            effort=effort,
            max_budget_usd=max_budget_usd,
        )
    elif provider == "codex":
        cmd = build_codex_cmd(
            prompt=prompt,
            model=model,
            workdir=workdir,
            sculta_bin=bins["sculta_bin"],
            sandbox_mode=codex_sandbox,
            attach_sculta_mcp=(tool == "sculta-doc"),
            effort=effort,
        )
    elif provider == "agy":
        cmd = build_agy_cmd(
            prompt=prompt,
            model=model,
            timeout_sec=timeout_sec,
            effort=effort,
        )
    else:
        raise ValueError(f"unsupported provider `{provider}`")

    if dry_run:
        return {
            "dry_run": True,
            "command": cmd,
            "exit_code": 0,
            "wall_ms": 0.0,
            "parsed": {},
        }

    meta_dir.mkdir(parents=True, exist_ok=True)
    mcp_cfg_path.write_text(json.dumps(mcp_payload, indent=2) + "\n", encoding="utf-8")
    (meta_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    (meta_dir / "command.json").write_text(json.dumps(cmd, indent=2) + "\n", encoding="utf-8")

    env = ensure_path_env()
    t0 = time.perf_counter()
    timed_out = False
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(workdir),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        rc = proc.returncode
        stdout = proc.stdout
        stderr = proc.stderr
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        rc = 124
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = (
            (exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))
            + f"\n[panel_providers] TimeoutExpired after {timeout_sec}s"
        )
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    (meta_dir / "stdout.jsonl").write_text(stdout, encoding="utf-8")
    (meta_dir / "stderr.log").write_text(stderr, encoding="utf-8")
    parsed = parse_provider_output(provider, stdout, tool, model=model)
    return {
        "dry_run": False,
        "command": cmd,
        "exit_code": rc,
        "timed_out": timed_out,
        "wall_ms": wall_ms,
        "parsed": parsed,
    }


def build_judge_schema(labels: list[str]) -> dict:
    """Constructs a strict JSON Schema matching OpenAI `--output-schema` & Claude `--json-schema`."""
    cand_schema = {
        "type": "object",
        "properties": {
            "visual_hierarchy": {"type": "number"},
            "typography_readability": {"type": "number"},
            "layout_balance_whitespace": {"type": "number"},
            "defect_free_polish": {"type": "number"},
            "overall": {"type": "number"},
            "notes": {"type": "string"},
        },
        "required": [
            "visual_hierarchy",
            "typography_readability",
            "layout_balance_whitespace",
            "defect_free_polish",
            "overall",
            "notes",
        ],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "candidates": {
                "type": "object",
                "properties": {lbl: cand_schema for lbl in labels},
                "required": list(labels),
                "additionalProperties": False,
            },
            "ranking": {
                "type": "array",
                "items": {"type": "string"},
            },
        },
        "required": ["candidates", "ranking"],
        "additionalProperties": False,
    }


def build_blind_judge_prompt(task: dict, candidate_files: dict[str, str]) -> str:
    """Prompt for non-author blind visual comparison of A/B/C contact sheets."""
    files_list = "\n".join(
        f"- Candidate {lbl}: `{fname}`" for lbl, fname in sorted(candidate_files.items())
    )
    return f"""You are a blind visual design reviewer evaluating document outputs on a 1.0 to 5.0 scale.
Do NOT guess which tool generated which image. Grade strictly from the visual evidence in the images.

Task specification:
- Description: {task.get("prompt", "")}
- Format: {task.get("format", "")} | Theme: {task.get("theme", "")} | Required terms: {", ".join(task.get("required_terms", []))}

Inspect these anonymized rendered candidate sheets in the current directory:
{files_list}

Score EACH candidate ({", ".join(sorted(candidate_files.keys()))}) on 1.0 (poor/broken) to 5.0 (publication-ready):
1. `visual_hierarchy`: Clear sectioning, focal emphasis, scannable layout.
2. `typography_readability`: Crisp contrast, comfortable font scale, clear spacing.
3. `layout_balance_whitespace`: Proportional columns/margins, low visual crowding.
4. `defect_free_polish`: Absence of text clipping, collisions, cutoffs, or blank wastes.
5. `overall`: Holistic quality rating (1.0-5.0).
6. `notes`: Concise 1-sentence justification.

Also return `ranking` ordered best-to-worst (e.g. ["B", "A", "C"]). Respond ONLY matching the JSON schema.
"""


def _strip_md_json_fences(raw: str) -> str:
    txt = raw.strip()
    m = re.match(r"^```(?:json)?\s*\n(.*?)\n```\s*$", txt, re.DOTALL | re.IGNORECASE)
    if m:
        return m.group(1).strip()
    if "{" in txt and "}" in txt:
        start = txt.find("{")
        end = txt.rfind("}")
        if end > start:
            return txt[start : end + 1]
    return txt


def _try_unwrap_verdict(obj: object) -> dict | None:
    if isinstance(obj, str):
        cleaned = _strip_md_json_fences(obj)
        if cleaned.startswith("{"):
            try:
                return _try_unwrap_verdict(json.loads(cleaned))
            except json.JSONDecodeError:
                return None
        return None
    if not isinstance(obj, dict):
        return None
    if isinstance(obj.get("candidates"), dict):
        return obj
    for key in ("structured_output", "result", "response"):
        if key in obj:
            inner = _try_unwrap_verdict(obj[key])
            if inner is not None:
                return inner
    item = obj.get("item")
    if isinstance(item, dict) and "text" in item:
        inner = _try_unwrap_verdict(item["text"])
        if inner is not None:
            return inner
    return None


def _extract_json_from_response(provider: str, stdout: str, last_msg_path: Path | None) -> dict:
    if last_msg_path is not None and last_msg_path.is_file():
        unwrapped = _try_unwrap_verdict(last_msg_path.read_text(encoding="utf-8"))
        if unwrapped is not None:
            return unwrapped

    stripped = stdout.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            unwrapped = _try_unwrap_verdict(json.loads(stripped))
            if unwrapped is not None:
                return unwrapped
        except json.JSONDecodeError:
            pass

    for line in reversed(stdout.splitlines()):
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            continue
        unwrapped = _try_unwrap_verdict(ev)
        if unwrapped is not None:
            return unwrapped
    raise ValueError(f"could not extract structured JSON verdict from `{provider}` output")


def run_blind_judge(
    *,
    judge_provider: str,
    judge_model: str,
    author_provider: str,
    candidate_images: dict[str, Path],
    task: dict,
    timeout_sec: int = 120,
    dry_run: bool = False,
) -> dict:
    """Executes one non-author blind visual evaluation across candidate PNGs."""
    if judge_provider == author_provider:
        raise ValueError(
            f"non-author rule violation: `{judge_provider}` cannot blind-judge its own `{author_provider}` outputs"
        )

    labels = sorted(candidate_images.keys())
    if not labels:
        raise ValueError("no candidate images provided for blind judging")

    schema = build_judge_schema(labels)
    env = ensure_path_env()

    with tempfile.TemporaryDirectory(prefix="sculta_blind_judge_") as tmp:
        pkg_tmp = Path(tmp)
        local_names: dict[str, str] = {}
        ordered_imgs: list[Path] = []
        for lbl in labels:
            fname = f"candidate_{lbl}.png"
            dest = pkg_tmp / fname
            dest.write_bytes(candidate_images[lbl].read_bytes())
            local_names[lbl] = fname
            ordered_imgs.append(dest)

        prompt = build_blind_judge_prompt(task, local_names)
        last_msg_path: Path | None = None

        if judge_provider == "claude":
            empty_mcp = pkg_tmp / "empty_mcp.json"
            empty_mcp.write_text('{"mcpServers":{}}\n', encoding="utf-8")
            cmd = build_claude_cmd(
                prompt=prompt,
                model=judge_model,
                mcp_config_path=empty_mcp,
                allowed_tools=["Read"],
                json_schema=schema,
                output_format="json",
            )
        elif judge_provider == "codex":
            schema_path = pkg_tmp / "judge_schema.json"
            schema_path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
            last_msg_path = pkg_tmp / "verdict.json"
            cmd = build_codex_cmd(
                prompt=prompt,
                model=judge_model,
                workdir=pkg_tmp,
                sandbox_mode="read-only",
                attach_sculta_mcp=False,
                images=ordered_imgs,
                output_schema_path=schema_path,
                last_message_path=last_msg_path,
            )
        elif judge_provider == "agy":
            cmd = build_agy_cmd(
                prompt=prompt,
                model=judge_model,
                timeout_sec=timeout_sec,
                json_schema=schema,
                output_format="json",
            )
        else:
            raise ValueError(f"unsupported judge provider `{judge_provider}`")

        if dry_run:
            return {
                "dry_run": True,
                "judge_provider": judge_provider,
                "judge_model": judge_model,
                "command": cmd,
            }

        proc = subprocess.run(
            cmd,
            cwd=str(pkg_tmp),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"judge `{judge_provider}` failed (rc={proc.returncode}): {proc.stderr[:500]}"
            )
        parsed = _extract_json_from_response(judge_provider, proc.stdout, last_msg_path)
        return {
            "dry_run": False,
            "judge_provider": judge_provider,
            "judge_model": judge_model,
            "verdict": parsed,
        }
