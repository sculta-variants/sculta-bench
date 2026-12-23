#!/usr/bin/env python3
"""Multi-provider live agent panel driver, blind judge coordinator, and Gate 1 scorer.

Orchestrates matched `sculta-doc` vs. `chrome-html` vs. `python-pptx` agent runs across
three model families (`claude`, `codex`, `agy`), verifies every exported artifact using
independent external oracles (`pdf_oracle.py` and `pptx_oracle.py`), renders unlabeled
PNG contact sheets for blind non-author visual review, and computes the Gate 1
Go/Iterate/Kill decision matrix across Dimensions 3–7.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from oracles.pdf_oracle import grade_pdf  # noqa: E402
from oracles.pptx_oracle import grade_pptx  # noqa: E402
from runners.panel_media import build_blind_packages, render_artifact_contact_sheet  # noqa: E402
from runners.panel_providers import (  # noqa: E402
    DEFAULT_JUDGE_MODELS,
    DEFAULT_PROVIDER_MODELS,
    JUDGE_TIERS,
    PROVIDER_TIERS,
    canonical_prompt_for_task,
    compute_prompt_hash,
    execute_provider_run,
    normalize_prompt_text,
    parse_provider_output,
    resolve_tool_bins,
    run_blind_judge,
)

ASSETS_SRC = ROOT / "fixtures" / "gate1" / "assets"

TRANSCRIPT_FIELDS: tuple[str, ...] = (
    "run_key",
    "task_id",
    "category",
    "provider",
    "model",
    "tool",
    "status",
    "completion_tokens",
    "input_tokens",
    "tokens_estimated",
    "turns",
    "build_calls",
    "repair_turns",
    "cost_usd",
    "cost_estimated",
    "wall_ms",
    "artifact_path",
    "contact_sheet_png",
    "render_backend",
    "oracle_passed",
    "blind_scores",
    "blind_details",
    "degenerate",
    "guardrail_errors",
    "error",
    "reused_from",
    "reused_baseline_model",
    "cross_tier_baseline",
    "effort",
    "max_budget_usd",
)


def _grade_artifact(
    artifact_path: Path | None, tool: str, task: dict, missing_msg: str
) -> tuple[bool, dict]:
    if artifact_path is None or not artifact_path.is_file():
        return (
            False,
            {
                "ok": False,
                "errors": [{"code": "MISSING_ARTIFACT", "message": missing_msg}],
                "warnings": [],
            },
        )
    if tool == "python-pptx":
        verdict = grade_pptx(
            artifact_path,
            min_pages=task["min_pages"],
            required_terms=task["required_terms"],
            min_font_pt=task["min_font_pt"],
        )
    else:
        verdict = grade_pdf(
            artifact_path,
            min_pages=task["min_pages"],
            required_terms=task["required_terms"],
            min_font_pt=task["min_font_pt"],
            check_pixels=True,
        )
    return bool(verdict["ok"]), verdict


def _write_transcript(transcripts_dir: Path, rec: dict) -> None:
    record = {k: rec[k] for k in TRANSCRIPT_FIELDS if k in rec}
    _atomic_write_json(transcripts_dir / f"{rec['run_key']}.json", record)


def _is_same_dir(a: Path, b: Path) -> bool:
    if a.resolve() == b.resolve():
        return True
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def _detail_overall(detail: dict) -> float | None:
    try:
        if "overall" in detail and detail["overall"] is not None:
            return float(detail["overall"])
        if "score" in detail:
            val = detail["score"]
            if isinstance(val, dict) and "overall" in val and val["overall"] is not None:
                return float(val["overall"])
            if isinstance(val, (int, float)):
                return float(val)
    except (TypeError, ValueError):
        return None
    return None


def _sync_blind_verdict(
    pkg: dict,
    j_prov: str,
    j_model: str,
    verdict: dict,
    run_by_key: dict[str, dict],
    transcripts_dir: Path,
) -> None:
    cands = verdict.get("candidates") or {}
    for lbl, tool in pkg["labels"].items():
        if lbl not in cands:
            continue
        cscore = cands[lbl]
        if not isinstance(cscore, dict) or "overall" not in cscore:
            continue
        rk = f"{pkg['task_id']}__{pkg['author_provider']}__{tool}"
        rec = run_by_key.get(rk)
        if rec is None:
            continue
        rec["blind_details"] = [
            d for d in rec.get("blind_details", []) if d.get("judge_provider") != j_prov
        ]
        rec["blind_details"].append(
            {
                "judge_provider": j_prov,
                "judge_model": j_model,
                "label": lbl,
                **cscore,
            }
        )
        scores = [_detail_overall(d) for d in rec["blind_details"]]
        rec["blind_scores"] = [s for s in scores if s is not None]
        if (transcripts_dir / f"{rk}.json").is_file():
            _write_transcript(transcripts_dir, rec)

TOOLS: tuple[str, ...] = ("sculta-doc", "chrome-html", "python-pptx")

# Stratified 8-task subset (2 per category across all 5 formats, light/dark, SVG assets & version lock):
STRATIFIED_8_TASK_IDS: list[str] = [
    "exec_01_seed_pitch",
    "exec_04_product_launch",
    "data_02_svg_chart_report",
    "data_05_4x3_lab_briefing",
    "brief_01_rfc_protocol",
    "brief_03_incident_postmortem",
    "poster_01_conference_a1",
    "poster_04_release_onepager",
]

SMOKE_3_TASK_IDS: list[str] = [
    "exec_01_seed_pitch",
    "data_02_svg_chart_report",
    "brief_01_rfc_protocol",
]


def _atomic_write_json(path: Path, payload: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def build_template_manifest(suite_path: Path, models: list[str]) -> dict:
    """Legacy template manifest generator (preserved for compatibility)."""
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    runs = []
    for task in suite["tasks"]:
        for model in models:
            for tool in TOOLS:
                runs.append(
                    {
                        "task_id": task["id"],
                        "tool": tool,
                        "model": model,
                        "completion_tokens": 0,
                        "turns": 0,
                        "repair_turns": 0,
                        "cost_usd": 0.0,
                        "artifact_path": "",
                        "blind_scores": [],
                        "degenerate": False,
                    }
                )
    return {"suite": suite["suite"], "runs": runs}


def select_tasks(suite: dict, subset: str, explicit_tasks: list[str] | None = None) -> list[dict]:
    all_tasks = {t["id"]: t for t in suite["tasks"]}
    if explicit_tasks:
        selected = []
        for tid in explicit_tasks:
            if tid not in all_tasks:
                raise ValueError(f"unknown task id `{tid}` in --tasks")
            selected.append(all_tasks[tid])
        return selected
    if subset == "full-20":
        return list(suite["tasks"])
    if subset == "smoke-3":
        return [all_tasks[tid] for tid in SMOKE_3_TASK_IDS if tid in all_tasks]
    if subset == "stratified-8":
        return [all_tasks[tid] for tid in STRATIFIED_8_TASK_IDS if tid in all_tasks]
    raise ValueError(f"unsupported subset `{subset}`")


def build_panel_manifest(
    *,
    suite_path: Path,
    subset: str = "stratified-8",
    explicit_tasks: list[str] | None = None,
    providers: list[str] | None = None,
    provider_models: dict[str, str] | None = None,
    tier: str = "flagship",
    effort: str | None = None,
) -> dict:
    """Builds an initialized, resumable Gate 1 multi-provider agent panel manifest."""
    if tier not in PROVIDER_TIERS:
        raise ValueError(f"unsupported tier `{tier}`")
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    selected_tasks = select_tasks(suite, subset, explicit_tasks=explicit_tasks)
    provs = list(providers or ["claude", "codex", "agy"])
    models_map = dict(PROVIDER_TIERS[tier])
    if provider_models:
        for k, v in provider_models.items():
            if v:
                models_map[k] = v

    runs: list[dict] = []
    for task in selected_tasks:
        for provider in provs:
            if provider not in models_map:
                raise ValueError(f"no model configured for provider `{provider}`")
            model = models_map[provider]
            for tool in TOOLS:
                run_key = f"{task['id']}__{provider}__{tool}"
                runs.append(
                    {
                        "run_key": run_key,
                        "task_id": task["id"],
                        "category": task["category"],
                        "provider": provider,
                        "model": model,
                        "tool": tool,
                        "prompt_hash": compute_prompt_hash(
                            task,
                            tool,
                            assets_dir=ASSETS_SRC if ASSETS_SRC.is_dir() else None,
                        ),
                        "status": "pending",
                        "completion_tokens": 0,
                        "input_tokens": 0,
                        "tokens_estimated": False,
                        "turns": 0,
                        "build_calls": 0,
                        "repair_turns": 0,
                        "cost_usd": 0.0,
                        "cost_estimated": False,
                        "wall_ms": 0.0,
                        "artifact_path": "",
                        "contact_sheet_png": "",
                        "render_backend": "",
                        "oracle_passed": False,
                        "oracle_verdict": None,
                        "blind_scores": [],
                        "blind_details": [],
                        "degenerate": False,
                        "guardrail_errors": [],
                        "error": None,
                        "effort": effort,
                    }
                )

    return {
        "suite": suite["suite"],
        "suite_path": str(suite_path.resolve()),
        "subset": subset,
        "tier": tier,
        "effort": effort,
        "providers": provs,
        "provider_models": {p: models_map[p] for p in provs},
        "tasks": [
            {
                "id": t["id"],
                "category": t["category"],
                "format": t["format"],
                "theme": t.get("theme", "slate-light"),
                "min_pages": t["min_pages"],
                "min_font_pt": t["min_font_pt"],
                "prompt": t["prompt"],
                "required_terms": t["required_terms"],
            }
            for t in selected_tasks
        ],
        "runs": runs,
    }


def reuse_baselines_from_manifest(
    target_manifest_path: Path,
    baseline_manifest_path: Path,
    *,
    tools: tuple[str, ...] = ("chrome-html", "python-pptx"),
    allow_model_mismatch: bool = False,
) -> dict:
    """Atomically validates and copies locked baseline runs into a target panel."""
    target_manifest_path = target_manifest_path.resolve()
    baseline_manifest_path = baseline_manifest_path.resolve()
    target_dir = target_manifest_path.parent
    base_dir = baseline_manifest_path.parent

    if _is_same_dir(target_dir, base_dir):
        raise ValueError(
            f"cannot reuse baselines within the same panel directory: `{target_dir}`"
        )

    unknown_tools = sorted(set(tools) - set(TOOLS))
    if unknown_tools:
        raise ValueError(
            f"unsupported tool(s) in reuse tools: {unknown_tools} (valid: {list(TOOLS)})"
        )

    target_manifest = json.loads(target_manifest_path.read_text(encoding="utf-8"))
    base_manifest = json.loads(baseline_manifest_path.read_text(encoding="utf-8"))

    target_transcripts = target_dir / "transcripts"
    target_artifacts = target_dir / "artifacts"
    target_renders = target_dir / "renders"
    target_logs = target_dir / "logs"

    target_tasks = {t["id"]: t for t in target_manifest["tasks"]}
    base_tasks = {t["id"]: t for t in base_manifest["tasks"]}
    base_runs: dict[tuple[str, str, str], dict] = {}
    for br in base_manifest.get("runs", []):
        if br.get("status", "pending") != "pending":
            base_runs[(br["task_id"], br["provider"], br["tool"])] = br

    tool_set = set(tools)
    assets_dir = ASSETS_SRC if ASSETS_SRC.is_dir() else None
    copied_fields = (
        "status",
        "completion_tokens",
        "input_tokens",
        "tokens_estimated",
        "turns",
        "build_calls",
        "repair_turns",
        "cost_usd",
        "cost_estimated",
        "wall_ms",
        "render_backend",
        "degenerate",
        "guardrail_errors",
        "error",
        "effort",
        "max_budget_usd",
    )

    # Phase 1: Validate ALL matching baseline entries before writing a single file.
    validated: list[dict] = []
    pending_count = 0
    for rec in target_manifest["runs"]:
        if rec["tool"] not in tool_set:
            if rec.get("status", "pending") == "pending":
                pending_count += 1
            continue

        key = (rec["task_id"], rec["provider"], rec["tool"])
        if key not in base_runs:
            raise ValueError(
                f"baseline manifest `{baseline_manifest_path}` missing executed run for {key}"
            )
        base_rec = base_runs[key]
        target_task = target_tasks[rec["task_id"]]
        base_task = base_tasks.get(rec["task_id"])
        if base_task is None:
            raise ValueError(
                f"baseline manifest `{baseline_manifest_path}` missing task `{rec['task_id']}`"
            )

        target_hash = compute_prompt_hash(
            target_task,
            rec["tool"],
            assets_dir=assets_dir,
            effort=rec.get("effort"),
        )
        base_key = base_rec["run_key"]
        if base_rec.get("prompt_hash"):
            if base_rec["prompt_hash"] != target_hash:
                raise ValueError(
                    f"prompt/asset/effort mismatch for {key}: "
                    f"target={target_hash[:12]} baseline={base_rec['prompt_hash'][:12]}"
                )
        else:
            prompt_txt_path = base_dir / "logs" / base_key / "prompt.txt"
            if prompt_txt_path.is_file():
                expected_norm = canonical_prompt_for_task(
                    target_task, rec["tool"], assets_dir=assets_dir
                )
                saved_norm = normalize_prompt_text(
                    prompt_txt_path.read_text(encoding="utf-8", errors="replace")
                )
                if saved_norm != expected_norm:
                    raise ValueError(
                        f"legacy prompt.txt mismatch for {key}: baseline prompt/assets differ from current task"
                    )
            else:
                t_min_hash = compute_prompt_hash(target_task, rec["tool"])
                b_min_hash = compute_prompt_hash(base_task, rec["tool"])
                if t_min_hash != b_min_hash:
                    raise ValueError(
                        f"prompt/task mismatch for {key}: target={t_min_hash[:12]} baseline={b_min_hash[:12]}"
                    )

        cross_tier = False
        if rec.get("effort") != base_rec.get("effort"):
            if not allow_model_mismatch:
                raise ValueError(
                    f"effort mismatch for {key}: target={rec.get('effort')} baseline={base_rec.get('effort')} "
                    "(pass allow_model_mismatch=True / --allow-cross-tier-baselines to override)"
                )
            cross_tier = True

        if rec["model"] != base_rec["model"]:
            if not allow_model_mismatch:
                raise ValueError(
                    f"model mismatch for {key}: target={rec['model']} baseline={base_rec['model']} "
                    "(pass allow_model_mismatch=True / --allow-cross-tier-baselines to override)"
                )
            cross_tier = True

        src_art_dir = base_dir / "artifacts" / base_key
        raw_base_art = base_rec.get("artifact_path") or ""
        src_art_file: Path | None = None
        if raw_base_art:
            art_name = Path(raw_base_art).name
            cand_local = src_art_dir / art_name
            if cand_local.is_file():
                src_art_file = cand_local
            elif Path(raw_base_art).is_file():
                src_art_file = Path(raw_base_art)
        if (base_rec.get("status") == "completed" or base_rec.get("oracle_passed")) and (
            src_art_file is None or not src_art_file.is_file()
        ):
            raise ValueError(
                f"baseline missing artifact file for {key}: `{raw_base_art or src_art_dir}`"
            )

        src_sheet = base_dir / "renders" / f"{base_key}.png"
        if not src_sheet.is_file() and base_rec.get("contact_sheet_png"):
            cand_sheet = Path(base_rec["contact_sheet_png"])
            if cand_sheet.is_file():
                src_sheet = cand_sheet

        validated.append(
            {
                "rec": rec,
                "base_rec": base_rec,
                "target_task": target_task,
                "target_hash": target_hash,
                "cross_tier": cross_tier,
                "src_art_dir": src_art_dir,
                "src_art_file": src_art_file,
                "src_sheet": src_sheet if src_sheet.is_file() else None,
                "src_log_dir": base_dir / "logs" / base_key,
            }
        )

    # Phase 2: Copy validated artifacts/logs/renders, re-grade fresh, clear stale blind cache.
    stale_blind_results = target_dir / "blind" / "blind_results.json"
    if stale_blind_results.is_file():
        stale_blind_results.unlink()

    reused_count = 0
    for item in validated:
        rec = item["rec"]
        base_rec = item["base_rec"]
        run_key = rec["run_key"]
        src_art_dir: Path = item["src_art_dir"]
        dst_art_dir = target_artifacts / run_key
        if src_art_dir.is_dir():
            if dst_art_dir.exists():
                shutil.rmtree(dst_art_dir)
            dst_art_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src_art_dir, dst_art_dir)

        new_art_path = ""
        copied_art: Path | None = None
        src_art_file: Path | None = item["src_art_file"]
        if src_art_file is not None:
            copied_art = dst_art_dir / src_art_file.name
            if not copied_art.is_file():
                dst_art_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_art_file, copied_art)
            new_art_path = str(copied_art.resolve())

        new_sheet_path = ""
        src_sheet: Path | None = item["src_sheet"]
        if src_sheet is not None:
            dst_sheet = target_renders / f"{run_key}.png"
            dst_sheet.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_sheet, dst_sheet)
            new_sheet_path = str(dst_sheet.resolve())

        src_log_dir: Path = item["src_log_dir"]
        if src_log_dir.is_dir():
            dst_log_dir = target_logs / run_key
            if dst_log_dir.exists():
                shutil.rmtree(dst_log_dir)
            dst_log_dir.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(src_log_dir, dst_log_dir)

        if item["cross_tier"]:
            rec["reused_baseline_model"] = base_rec["model"]
            rec["cross_tier_baseline"] = True
            rec["model"] = base_rec["model"]
        else:
            rec.pop("reused_baseline_model", None)
            rec.pop("cross_tier_baseline", None)

        for field in copied_fields:
            if field in base_rec:
                rec[field] = base_rec[field]
        rec["effort"] = base_rec.get("effort")
        rec["max_budget_usd"] = base_rec.get("max_budget_usd")

        oracle_ok, oracle_verdict = _grade_artifact(
            copied_art,
            rec["tool"],
            item["target_task"],
            f"reused baseline artifact missing for {run_key}",
        )
        rec["oracle_passed"] = oracle_ok and not bool(rec.get("degenerate", False))
        rec["oracle_verdict"] = oracle_verdict
        rec["prompt_hash"] = item["target_hash"]
        rec["artifact_path"] = new_art_path
        rec["contact_sheet_png"] = new_sheet_path
        # Always reset blind scores so judging runs fresh against the new candidate tool.
        rec["blind_scores"] = []
        rec["blind_details"] = []
        rec["reused_from"] = str(baseline_manifest_path)

        _write_transcript(target_transcripts, rec)
        reused_count += 1

    target_manifest["reused_baselines"] = {
        "source": str(baseline_manifest_path),
        "tools": list(tools),
        "reused_count": reused_count,
        "cross_tier": any(item["cross_tier"] for item in validated),
    }
    _atomic_write_json(target_manifest_path, target_manifest)
    return {
        "source": str(baseline_manifest_path),
        "tools": list(tools),
        "reused_count": reused_count,
        "pending_count": pending_count,
    }


def _find_deliverable(workdir: Path, tool: str) -> Path | None:
    expected_ext = ".pptx" if tool == "python-pptx" else ".pdf"
    primary = workdir / f"output{expected_ext}"
    if primary.is_file() and primary.stat().st_size > 0:
        return primary
    candidates = [
        p
        for p in workdir.glob(f"*{expected_ext}")
        if p.is_file() and p.stat().st_size > 0 and not p.name.startswith("page")
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return candidates[0]


def _copy_sandbox_outputs(sandbox: Path, dest_dir: Path) -> None:
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    for item in sandbox.iterdir():
        if item.name in (".chrome-profile", "assets"):
            continue
        if item.is_file():
            shutil.copy2(item, dest_dir / item.name)


def _execute_one_panel_entry(
    rec: dict,
    *,
    task: dict,
    panel_dir: Path,
    manifest_path: Path,
    manifest: dict,
    transcripts_dir: Path,
    artifacts_root: Path,
    renders_root: Path,
    logs_root: Path,
    assets_src: Path,
    bins: dict[str, str],
    timeout_sec: int,
    codex_sandbox: str,
    effort: str | None,
    max_budget_usd: float | None,
    dry_run: bool,
    keep_sandbox: bool,
    lock: threading.Lock,
) -> dict | None:
    run_key = rec["run_key"]
    live_model = rec["model"]
    if rec.get("cross_tier_baseline") and rec["provider"] in manifest.get("provider_models", {}):
        live_model = manifest["provider_models"][rec["provider"]]
    sandbox = (
        Path(tempfile.gettempdir())
        / "sculta_gate1_panel"
        / panel_dir.name
        / run_key
    )
    if sandbox.exists():
        shutil.rmtree(sandbox)
    sandbox.mkdir(parents=True, exist_ok=True)
    if assets_src.is_dir():
        shutil.copytree(assets_src, sandbox / "assets")

    meta_dir = logs_root / run_key
    exec_res = execute_provider_run(
        provider=rec["provider"],
        model=live_model,
        tool=rec["tool"],
        task=task,
        workdir=sandbox,
        meta_dir=meta_dir,
        bins=bins,
        timeout_sec=timeout_sec,
        codex_sandbox=codex_sandbox,
        effort=effort,
        max_budget_usd=max_budget_usd,
        dry_run=dry_run,
    )

    if dry_run:
        if sandbox.exists() and not keep_sandbox:
            shutil.rmtree(sandbox)
        return {"run_key": run_key, "command": exec_res["command"]}

    parsed = exec_res["parsed"]
    saved_dir = artifacts_root / run_key
    _copy_sandbox_outputs(sandbox, saved_dir)
    deliverable = _find_deliverable(sandbox, rec["tool"])

    saved_artifact: Path | None = None
    if deliverable is not None:
        saved_artifact = saved_dir / deliverable.name
        if not saved_artifact.is_file():
            shutil.copy2(deliverable, saved_artifact)

    oracle_ok, oracle_verdict = _grade_artifact(
        saved_artifact,
        rec["tool"],
        task,
        f"agent produced no output artifact (rc={exec_res['exit_code']})",
    )
    if saved_artifact is None:
        render_res = {"ok": False, "png_path": "", "render_backend": ""}
    else:
        render_out = renders_root / f"{run_key}.png"
        try:
            render_res = render_artifact_contact_sheet(
                saved_artifact, rec["tool"], render_out
            )
        except Exception as exc:  # noqa: BLE001
            render_res = {"ok": False, "png_path": "", "render_backend": "", "error": str(exc)}

    if sandbox.exists() and not keep_sandbox:
        shutil.rmtree(sandbox)

    guardrails = list(parsed.get("guardrail_errors") or [])
    degenerate = bool(guardrails)
    if exec_res.get("timed_out"):
        run_status = "error"
        err_msg = f"timeout after {timeout_sec}s"
    elif saved_artifact is None or (exec_res["exit_code"] != 0 and parsed.get("is_error")):
        run_status = "failed"
        err_msg = f"exit={exec_res['exit_code']}"
    else:
        run_status = "completed"
        err_msg = None

    updates = {
        "model": live_model,
        "status": run_status,
        "completion_tokens": int(parsed.get("completion_tokens") or 0),
        "input_tokens": int(parsed.get("input_tokens") or 0),
        "tokens_estimated": bool(parsed.get("tokens_estimated", False)),
        "turns": int(parsed.get("turns") or 0),
        "build_calls": int(parsed.get("build_calls") or 0),
        "repair_turns": int(parsed.get("repair_turns") or 0),
        "cost_usd": float(parsed.get("cost_usd") or 0.0),
        "cost_estimated": bool(parsed.get("cost_estimated", False)),
        "wall_ms": float(exec_res.get("wall_ms") or 0.0),
        "artifact_path": str(saved_artifact.resolve()) if saved_artifact else "",
        "contact_sheet_png": str(render_res.get("png_path") or ""),
        "render_backend": str(render_res.get("render_backend") or ""),
        "oracle_passed": oracle_ok and not degenerate,
        "oracle_verdict": oracle_verdict,
        "degenerate": degenerate,
        "guardrail_errors": guardrails,
        "error": err_msg,
        "effort": effort,
        "max_budget_usd": max_budget_usd if rec["provider"] == "claude" else None,
        "prompt_hash": compute_prompt_hash(
            task,
            rec["tool"],
            assets_dir=assets_src if assets_src.is_dir() else None,
            effort=effort,
        ),
    }

    with lock:
        rec.pop("reused_from", None)
        rec.pop("reused_baseline_model", None)
        rec.pop("cross_tier_baseline", None)
        rec.update(updates)
        _write_transcript(transcripts_dir, rec)
        _atomic_write_json(manifest_path, manifest)
        print(
            f"[{run_status.upper()}] {run_key}: tokens={rec['completion_tokens']}, "
            f"turns={rec['turns']}, repair={rec['repair_turns']}, oracle={rec['oracle_passed']}",
            flush=True,
        )
    return None


def run_panel_entries(
    *,
    manifest_path: Path,
    providers: list[str] | None = None,
    tasks: list[str] | None = None,
    tools: list[str] | None = None,
    timeout_sec: int = 300,
    codex_sandbox: str = "bypass",
    sculta_bin: Path | None = None,
    chrome_bin: Path | None = None,
    pptx_py: Path | None = None,
    effort: str | None = None,
    max_budget_usd: float | None = None,
    parallel_providers: bool = False,
    rerun_failed: bool = False,
    force: bool = False,
    dry_run: bool = False,
    keep_sandbox: bool = False,
) -> dict:
    """Executes filtered pending/retry entries in isolated `/tmp` sandboxes."""
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if effort is None:
        effort = manifest.get("effort")
    panel_dir = manifest_path.parent
    transcripts_dir = panel_dir / "transcripts"
    artifacts_root = panel_dir / "artifacts"
    renders_root = panel_dir / "renders"
    logs_root = panel_dir / "logs"
    assets_src = ROOT / "fixtures" / "gate1" / "assets"
    bins = resolve_tool_bins(ROOT, sculta_bin=sculta_bin, chrome_bin=chrome_bin, pptx_py=pptx_py)

    tasks_by_id = {t["id"]: t for t in manifest["tasks"]}
    prov_filter = set(providers) if providers else None
    task_filter = set(tasks) if tasks else None
    tool_filter = set(tools) if tools else None

    runnable: list[dict] = []
    skipped = 0
    for rec in manifest["runs"]:
        if prov_filter and rec["provider"] not in prov_filter:
            continue
        if task_filter and rec["task_id"] not in task_filter:
            continue
        if tool_filter and rec["tool"] not in tool_filter:
            continue

        status = rec.get("status", "pending")
        should_skip = False
        if not force:
            if status == "completed":
                should_skip = True
            elif status in ("failed", "error") and not rerun_failed:
                should_skip = True
        if should_skip and not dry_run:
            skipped += 1
            continue
        runnable.append(rec)

    if max_budget_usd is not None and any(r["provider"] in ("codex", "agy") for r in runnable):
        print(
            "[WARN] --max-budget-usd applies only to `claude`; ignored for `codex` and `agy`.",
            file=sys.stderr,
        )

    executed = 0
    dry_commands: list[dict] = []
    lock = threading.Lock()
    stop_event = threading.Event()
    common_kwargs = {
        "panel_dir": panel_dir,
        "manifest_path": manifest_path,
        "manifest": manifest,
        "transcripts_dir": transcripts_dir,
        "artifacts_root": artifacts_root,
        "renders_root": renders_root,
        "logs_root": logs_root,
        "assets_src": assets_src,
        "bins": bins,
        "timeout_sec": timeout_sec,
        "codex_sandbox": codex_sandbox,
        "effort": effort,
        "max_budget_usd": max_budget_usd,
        "dry_run": dry_run,
        "keep_sandbox": keep_sandbox,
        "lock": lock,
    }

    if parallel_providers and not dry_run and len(runnable) > 1:
        groups: dict[str, list[dict]] = defaultdict(list)
        for rec in runnable:
            groups[rec["provider"]].append(rec)

        def _run_group(entries: list[dict]) -> int:
            count = 0
            for entry in entries:
                if stop_event.is_set():
                    break
                _execute_one_panel_entry(entry, task=tasks_by_id[entry["task_id"]], **common_kwargs)
                count += 1
            return count

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(groups)))
        try:
            futs = [pool.submit(_run_group, entries) for entries in groups.values()]
            for fut in concurrent.futures.as_completed(futs):
                executed += fut.result()
        except KeyboardInterrupt:
            stop_event.set()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            pool.shutdown(wait=True)
    else:
        for rec in runnable:
            dry_cmd = _execute_one_panel_entry(rec, task=tasks_by_id[rec["task_id"]], **common_kwargs)
            if dry_run and dry_cmd is not None:
                dry_commands.append(dry_cmd)
            else:
                executed += 1

    return {
        "manifest_path": str(manifest_path),
        "executed": executed,
        "skipped": skipped,
        "dry_run": dry_run,
        "dry_commands": dry_commands,
    }


def reparse_panel_entries(manifest_path: Path) -> dict:
    """Offline re-parses saved logs and re-grades saved artifacts without calling LLMs."""
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    panel_dir = manifest_path.parent
    logs_root = panel_dir / "logs"
    artifacts_root = panel_dir / "artifacts"
    transcripts_dir = panel_dir / "transcripts"
    tasks_by_id = {t["id"]: t for t in manifest["tasks"]}

    reparsed = 0
    for rec in manifest["runs"]:
        run_key = rec["run_key"]
        task = tasks_by_id[rec["task_id"]]
        log_path = logs_root / run_key / "stdout.jsonl"
        if log_path.is_file():
            stdout = log_path.read_text(encoding="utf-8", errors="replace")
            parsed = parse_provider_output(rec["provider"], stdout, rec["tool"], model=rec["model"])
            guardrails = list(parsed.get("guardrail_errors") or [])
            rec.update(
                {
                    "completion_tokens": int(parsed.get("completion_tokens") or 0),
                    "input_tokens": int(parsed.get("input_tokens") or 0),
                    "tokens_estimated": bool(parsed.get("tokens_estimated", False)),
                    "turns": int(parsed.get("turns") or 0),
                    "build_calls": int(parsed.get("build_calls") or 0),
                    "repair_turns": int(parsed.get("repair_turns") or 0),
                    "cost_usd": float(parsed.get("cost_usd") or 0.0),
                    "cost_estimated": bool(parsed.get("cost_estimated", False)),
                    "degenerate": bool(guardrails),
                    "guardrail_errors": guardrails,
                }
            )
            reparsed += 1

        art_raw = rec.get("artifact_path") or ""
        artifact_path = Path(art_raw) if art_raw else None
        if artifact_path is None or not artifact_path.is_file():
            art_dir = artifacts_root / run_key
            artifact_path = _find_deliverable(art_dir, rec["tool"]) if art_dir.is_dir() else None
            if artifact_path is not None:
                rec["artifact_path"] = str(artifact_path.resolve())

        oracle_ok, oracle_verdict = _grade_artifact(
            artifact_path,
            rec["tool"],
            task,
            f"artifact missing for `{run_key}`",
        )
        rec["oracle_verdict"] = oracle_verdict
        rec["oracle_passed"] = oracle_ok and not bool(rec.get("degenerate", False))
        _write_transcript(transcripts_dir, rec)

    _atomic_write_json(manifest_path, manifest)

    oracle_summary: dict[str, dict[str, int]] = {}
    for tool in TOOLS:
        items = [r for r in manifest["runs"] if r["tool"] == tool]
        if items:
            oracle_summary[tool] = {
                "runs": len(items),
                "oracle_passed": sum(1 for r in items if r.get("oracle_passed")),
                "degenerate": sum(1 for r in items if r.get("degenerate")),
            }
    return {
        "manifest_path": str(manifest_path),
        "reparsed_logs": reparsed,
        "by_tool": oracle_summary,
    }


def run_judge_phase(
    *,
    manifest_path: Path,
    judge_mode: str = "cross-provider",
    judges: list[str] | None = None,
    judge_models: dict[str, str] | None = None,
    tier: str | None = None,
    judges_per_package: int | None = None,
    parallel_judges: bool = False,
    providers: list[str] | None = None,
    tasks: list[str] | None = None,
    timeout_sec: int = 240,
    apply_scores_path: Path | None = None,
    force: bool = False,
    dry_run: bool = False,
) -> dict:
    """Builds blind A/B/C PNG packages and runs non-author vision judges."""
    if judges_per_package is not None and judges_per_package < 1:
        raise ValueError("judges_per_package must be >= 1")
    if tier is not None and tier not in JUDGE_TIERS:
        raise ValueError(f"unsupported judge tier `{tier}`")

    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    panel_dir = manifest_path.parent
    blind_dir = panel_dir / "blind"
    transcripts_dir = panel_dir / "transcripts"
    key_path = build_blind_packages(manifest, blind_dir)
    key_data = json.loads(key_path.read_text(encoding="utf-8"))

    run_by_key = {r["run_key"]: r for r in manifest["runs"]}

    if apply_scores_path is not None:
        ext_scores = json.loads(apply_scores_path.read_text(encoding="utf-8"))
        applied = 0
        for pkg in key_data["packages"]:
            pkg_id = pkg["package_id"]
            if pkg_id not in ext_scores:
                continue
            pkg_entry = ext_scores[pkg_id]
            for label, tool in pkg["labels"].items():
                if label not in pkg_entry:
                    continue
                val = pkg_entry[label]
                overall = float(val["overall"] if isinstance(val, dict) else val)
                rk = f"{pkg['task_id']}__{pkg['author_provider']}__{tool}"
                rec = run_by_key.get(rk)
                if rec is not None:
                    rec.setdefault("blind_scores", []).append(overall)
                    rec.setdefault("blind_details", []).append(
                        {"judge_provider": "human", "label": label, "score": val}
                    )
                    applied += 1
                    tpath = transcripts_dir / f"{rk}.json"
                    if tpath.is_file():
                        _atomic_write_json(tpath, rec)
        _atomic_write_json(manifest_path, manifest)
        return {"blind_key": str(key_path), "applied_human_scores": applied}

    if judge_mode == "export-only":
        return {
            "judge_mode": "export-only",
            "blind_key": str(key_path),
            "review_sheet": str(blind_dir / "review_sheet.html"),
            "packages": len(key_data["packages"]),
            "skipped": len(key_data["skipped"]),
        }

    judge_pool = list(judges or manifest.get("providers") or ["claude", "codex", "agy"])
    if tier is not None:
        models_map = dict(JUDGE_TIERS[tier])
    else:
        models_map = dict(DEFAULT_JUDGE_MODELS)
        models_map.update(manifest.get("provider_models") or {})
    if judge_models:
        models_map.update(judge_models)

    prov_filter = set(providers) if providers else None
    task_filter = set(tasks) if tasks else None
    results_path = blind_dir / "blind_results.json"
    existing_results: dict = (
        json.loads(results_path.read_text(encoding="utf-8"))
        if results_path.is_file()
        else {"packages": {}}
    )

    task_order = {t["id"]: idx for idx, t in enumerate(manifest.get("tasks", []))}
    prov_order = {p: idx for idx, p in enumerate(judge_pool)}
    jobs: list[tuple[dict, str, str, dict[str, Path], dict[str, str]]] = []
    for pkg in key_data["packages"]:
        if prov_filter and pkg["author_provider"] not in prov_filter:
            continue
        if task_filter and pkg["task_id"] not in task_filter:
            continue

        pkg_id = pkg["package_id"]
        pkg_res = existing_results["packages"].setdefault(
            pkg_id, {"author_provider": pkg["author_provider"], "judges": {}}
        )
        cand_imgs = {lbl: Path(p) for lbl, p in pkg["candidate_paths"].items()}
        cand_hashes = {
            lbl: hashlib.sha256(p.read_bytes()).hexdigest()
            for lbl, p in sorted(cand_imgs.items())
            if p.is_file()
        }
        eligible_judges = [j for j in judge_pool if j != pkg["author_provider"]]
        if judges_per_package is not None and eligible_judges:
            rot = (
                task_order.get(pkg["task_id"], 0) + prov_order.get(pkg["author_provider"], 0)
            ) % len(eligible_judges)
            rotated = eligible_judges[rot:] + eligible_judges[:rot]
            eligible_judges = rotated[:judges_per_package]

        if force and not dry_run:
            for lbl, tool in pkg["labels"].items():
                rk = f"{pkg['task_id']}__{pkg['author_provider']}__{tool}"
                if rk in run_by_key:
                    run_by_key[rk]["blind_scores"] = []
                    run_by_key[rk]["blind_details"] = []

        for j_prov in eligible_judges:
            j_model = models_map[j_prov]
            if not force and not dry_run and j_prov in pkg_res["judges"]:
                cached = pkg_res["judges"][j_prov]
                if (
                    cached.get("labels") == pkg["labels"]
                    and cached.get("candidate_hashes") == cand_hashes
                ):
                    _sync_blind_verdict(
                        pkg,
                        j_prov,
                        str(cached.get("judge_model") or j_model),
                        cached.get("verdict") or {},
                        run_by_key,
                        transcripts_dir,
                    )
                    continue
            jobs.append((pkg, j_prov, j_model, cand_imgs, cand_hashes))

    judged_count = 0
    error_count = 0
    dry_commands: list[dict] = []
    lock = threading.Lock()
    stop_event = threading.Event()

    def _run_one_job(
        job: tuple[dict, str, str, dict[str, Path], dict[str, str]]
    ) -> tuple[int, int, dict | None]:
        pkg, j_prov, j_model, cand_imgs, cand_hashes = job
        pkg_id = pkg["package_id"]
        try:
            res = run_blind_judge(
                judge_provider=j_prov,
                judge_model=j_model,
                author_provider=pkg["author_provider"],
                candidate_images=cand_imgs,
                task=pkg,
                timeout_sec=timeout_sec,
                dry_run=dry_run,
            )
        except (
            OSError,
            subprocess.TimeoutExpired,
            RuntimeError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            err_text = str(exc)
            with lock:
                pkg_res = existing_results["packages"].setdefault(
                    pkg_id, {"author_provider": pkg["author_provider"], "judges": {}}
                )
                pkg_res.setdefault("errors", {})[j_prov] = err_text
                _atomic_write_json(results_path, existing_results)
                print(f"[JUDGE_ERROR] {pkg_id} ({j_prov}): {err_text[:200]}", flush=True)
            return 0, 1, None

        if dry_run:
            return 0, 0, {"package_id": pkg_id, "judge_provider": j_prov, "command": res["command"]}

        verdict = res["verdict"]
        with lock:
            pkg_res = existing_results["packages"].setdefault(
                pkg_id, {"author_provider": pkg["author_provider"], "judges": {}}
            )
            pkg_res["judges"][j_prov] = {
                "judge_model": j_model,
                "labels": dict(pkg["labels"]),
                "candidate_hashes": cand_hashes,
                "verdict": verdict,
            }
            if isinstance(pkg_res.get("errors"), dict):
                pkg_res["errors"].pop(j_prov, None)
            print(f"[JUDGED] {pkg_id} ({j_prov})", flush=True)
            _sync_blind_verdict(pkg, j_prov, j_model, verdict, run_by_key, transcripts_dir)
            _atomic_write_json(results_path, existing_results)
            _atomic_write_json(manifest_path, manifest)
        return 1, 0, None

    if parallel_judges and not dry_run and len(jobs) > 1:
        groups: dict[str, list[tuple[dict, str, str, dict[str, Path], dict[str, str]]]] = defaultdict(list)
        for job in jobs:
            groups[job[1]].append(job)

        def _run_judge_group(
            group_jobs: list[tuple[dict, str, str, dict[str, Path], dict[str, str]]]
        ) -> tuple[int, int]:
            jc = 0
            ec = 0
            for gjob in group_jobs:
                if stop_event.is_set():
                    break
                dj, de, _ = _run_one_job(gjob)
                jc += dj
                ec += de
            return jc, ec

        pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, len(groups)))
        try:
            futs = [pool.submit(_run_judge_group, gj) for gj in groups.values()]
            for fut in concurrent.futures.as_completed(futs):
                dj, de = fut.result()
                judged_count += dj
                error_count += de
        except KeyboardInterrupt:
            stop_event.set()
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        else:
            pool.shutdown(wait=True)
    else:
        for job in jobs:
            dj, de, dcmd = _run_one_job(job)
            judged_count += dj
            error_count += de
            if dcmd is not None:
                dry_commands.append(dcmd)

    if not dry_run:
        _atomic_write_json(manifest_path, manifest)
    return {
        "judge_mode": judge_mode,
        "blind_key": str(key_path),
        "review_sheet": str(blind_dir / "review_sheet.html"),
        "blind_results": str(results_path),
        "judgements_recorded": judged_count,
        "errors": error_count,
        "dry_run": dry_run,
        "dry_commands": dry_commands,
    }


def _summarize_group(items: list[dict]) -> dict:
    passes = [x for x in items if x["verified_pass"]]
    pass_rate = (len(passes) / len(items)) * 100.0 if items else 0.0
    completed = [x for x in items if x.get("status", "completed") == "completed"]
    timed_out = sum(1 for x in items if x.get("status") == "error")
    completed_tokens = [
        float(x["completion_tokens"]) for x in completed if float(x.get("completion_tokens", 0)) > 0
    ]
    all_tokens = [
        float(x["completion_tokens"]) for x in items if float(x.get("completion_tokens", 0)) > 0
    ]
    tokens = completed_tokens if completed_tokens else all_tokens
    turns = [float(x["turns"]) for x in items if float(x.get("turns", 0)) > 0]
    repairs = [float(x.get("repair_turns", 0)) for x in items]
    all_scores = [float(s) for x in items for s in x.get("blind_scores", [])]
    if items and all(x.get("blind_scores") for x in passes):
        gated_per_run = [
            statistics.mean([float(s) for s in x["blind_scores"]])
            if x["verified_pass"]
            else 0.0
            for x in items
        ]
        mean_oracle_gated_blind_score: float | None = round(
            statistics.mean(gated_per_run), 2
        )
    else:
        mean_oracle_gated_blind_score = None
    total_cost = sum(float(x.get("cost_usd", 0.0)) for x in items)
    degen = sum(1 for x in items if x.get("degenerate"))

    return {
        "runs": len(items),
        "completed_runs": len(completed),
        "timed_out_runs": timed_out,
        "verified_passes": len(passes),
        "pass_rate_pct": round(pass_rate, 2),
        "degenerate_runs": degen,
        "mean_completion_tokens": round(statistics.mean(tokens), 1) if tokens else 0.0,
        "mean_completion_tokens_all_runs": round(statistics.mean(all_tokens), 1) if all_tokens else 0.0,
        "tokens_per_passing_artifact": round(sum(all_tokens) / len(passes), 1) if passes else None,
        "mean_turns": round(statistics.mean(turns), 2) if turns else 0.0,
        "mean_repair_turns": round(statistics.mean(repairs), 2) if repairs else 0.0,
        "mean_blind_score": round(statistics.mean(all_scores), 2) if all_scores else None,
        "mean_oracle_gated_blind_score": mean_oracle_gated_blind_score,
        "cost_per_passing_artifact_usd": (
            round(total_cost / len(passes), 4) if passes else None
        ),
    }


def aggregate_agent_panel(
    suite_path: Path,
    transcripts_dir: Path,
    verify_artifacts: bool = True,
    systems_report_path: Path | None = None,
) -> dict:
    """Loads transcript JSON records and grades Gate 1 LLM agent dimensions 3–7."""
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    tasks_by_id = {t["id"]: t for t in suite["tasks"]}

    records: list[dict] = []
    for p in sorted(transcripts_dir.glob("*.json")):
        payload = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "runs" in payload:
            records.extend(payload["runs"])
        elif isinstance(payload, list):
            records.extend(payload)
        elif isinstance(payload, dict):
            records.append(payload)

    by_tool: dict[str, list[dict]] = defaultdict(list)
    by_provider_tool: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    by_category_tool: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))

    for rec in records:
        tid = rec["task_id"]
        if tid not in tasks_by_id:
            raise ValueError(f"unknown task_id `{tid}` in transcript record")
        task = tasks_by_id[tid]
        degenerate = bool(rec.get("degenerate", False))

        oracle_ok = bool(rec.get("oracle_passed", False))
        artifact_raw = rec.get("artifact_path", "")
        if verify_artifacts:
            if not artifact_raw:
                oracle_ok = False
            else:
                artifact = Path(artifact_raw)
                if not artifact.is_absolute():
                    artifact = transcripts_dir / artifact
                if not artifact.is_file():
                    oracle_ok = False
                elif rec["tool"] == "python-pptx":
                    verdict = grade_pptx(
                        artifact,
                        min_pages=task["min_pages"],
                        required_terms=task["required_terms"],
                        min_font_pt=task["min_font_pt"],
                    )
                    oracle_ok = bool(verdict["ok"]) and not degenerate
                else:
                    verdict = grade_pdf(
                        artifact,
                        min_pages=task["min_pages"],
                        required_terms=task["required_terms"],
                        min_font_pt=task["min_font_pt"],
                        check_pixels=True,
                    )
                    oracle_ok = bool(verdict["ok"]) and not degenerate

        enriched = dict(rec)
        enriched["verified_pass"] = oracle_ok and not degenerate
        tool_name = rec["tool"]
        by_tool[tool_name].append(enriched)
        prov_key = str(rec.get("provider") or rec.get("model") or "unknown")
        by_provider_tool[prov_key][tool_name].append(enriched)
        by_category_tool[task["category"]][tool_name].append(enriched)

    summary_by_tool = {tool: _summarize_group(items) for tool, items in by_tool.items()}
    summary_by_provider = {
        prov: {tool: _summarize_group(items) for tool, items in tmap.items()}
        for prov, tmap in sorted(by_provider_tool.items())
    }
    summary_by_category = {
        cat: {tool: _summarize_group(items) for tool, items in tmap.items()}
        for cat, tmap in sorted(by_category_tool.items())
    }

    tok_reduction: dict[str, float | None] = {}
    tok_reduction_completed: dict[str, float] = {}
    token_gate_passed: bool | None = None
    inconclusive_baseline = False
    gate_status = "PENDING_TRANSCRIPTS"
    blind_gate_passed: bool | None = None
    blind_gate_raw_unconditional_passed: bool | None = None

    if "sculta-doc" in summary_by_tool:
        sd = summary_by_tool["sculta-doc"]
        sd_tpp = sd["tokens_per_passing_artifact"]
        tok_ratios: list[float] = []
        present_baselines = 0
        for base in ("chrome-html", "python-pptx"):
            if base not in summary_by_tool:
                continue
            b = summary_by_tool[base]
            if b["runs"] > 0:
                present_baselines += 1
            if sd["mean_completion_tokens"] > 0 and b["mean_completion_tokens"] > 0:
                tok_reduction_completed[f"vs_{base}"] = round(
                    b["mean_completion_tokens"] / sd["mean_completion_tokens"],
                    2,
                )
            if sd_tpp is not None and sd_tpp > 0:
                base_tpp = b["tokens_per_passing_artifact"]
                if base_tpp is None:
                    tok_reduction[f"vs_{base}"] = None
                    # A 0-pass baseline only counts as beaten if it actually ran & spent tokens.
                    if b["runs"] > 0 and b["mean_completion_tokens_all_runs"] <= 0:
                        inconclusive_baseline = True
                else:
                    ratio = round(base_tpp / sd_tpp, 2)
                    tok_reduction[f"vs_{base}"] = ratio
                    tok_ratios.append(ratio)

        if sd_tpp is None or sd_tpp <= 0 or inconclusive_baseline:
            token_gate_passed = False
        elif tok_ratios:
            token_gate_passed = min(tok_ratios) >= 2.0
        elif present_baselines > 0:
            token_gate_passed = True
        else:
            token_gate_passed = False

        base_blinds = [
            summary_by_tool[b]["mean_blind_score"]
            for b in ("chrome-html", "python-pptx")
            if b in summary_by_tool and summary_by_tool[b]["mean_blind_score"] is not None
        ]
        if sd["mean_blind_score"] is not None and base_blinds:
            blind_gate_raw_unconditional_passed = sd["mean_blind_score"] >= max(base_blinds)

        present_base_names = [b for b in ("chrome-html", "python-pptx") if b in summary_by_tool]
        gated_base_blinds = [
            summary_by_tool[b]["mean_oracle_gated_blind_score"]
            for b in present_base_names
        ]
        if (
            sd["mean_oracle_gated_blind_score"] is not None
            and present_base_names
            and all(v is not None for v in gated_base_blinds)
        ):
            blind_gate_passed = sd["mean_oracle_gated_blind_score"] >= max(gated_base_blinds)

        if sd["pass_rate_pct"] >= 95.0 and token_gate_passed and (blind_gate_passed is not False):
            gate_status = "GO"
        elif sd["pass_rate_pct"] < 80.0:
            gate_status = "KILL_OR_PIVOT"
        else:
            gate_status = "ITERATE"

    cross_tier = any(bool(r.get("cross_tier_baseline")) for r in records)
    if not cross_tier:
        for prov_map in by_provider_tool.values():
            sc_models = {r.get("model") for r in prov_map.get("sculta-doc", []) if r.get("model")}
            base_models = {
                r.get("model")
                for bt in ("chrome-html", "python-pptx")
                for r in prov_map.get(bt, [])
                if r.get("model")
            }
            if sc_models and base_models and sc_models != base_models:
                cross_tier = True
                break
            sc_efforts = {r.get("effort") for r in prov_map.get("sculta-doc", [])}
            base_efforts = {
                r.get("effort")
                for bt in ("chrome-html", "python-pptx")
                for r in prov_map.get(bt, [])
            }
            if sc_efforts and base_efforts and sc_efforts != base_efforts:
                cross_tier = True
                break

    result: dict = {
        "suite": suite["suite"],
        "gate_status": gate_status,
        "completion_token_reduction": tok_reduction,
        "completion_token_reduction_basis": "tokens_per_passing_artifact",
        "completion_token_reduction_completed_only": tok_reduction_completed,
        "token_gate_passed": token_gate_passed,
        "blind_gate_passed": blind_gate_passed,
        "blind_gate_basis": "mean_oracle_gated_blind_score",
        "blind_gate_raw_unconditional_passed": blind_gate_raw_unconditional_passed,
        "cross_tier_comparison": cross_tier,
        "tools": summary_by_tool,
        "by_provider": summary_by_provider,
        "by_category": summary_by_category,
    }
    if cross_tier:
        result["cross_tier_warning"] = (
            "Candidate and baseline tools were run on different model tiers; "
            "not an apples-to-apples Gate 1 certification."
        )

    if systems_report_path is not None and systems_report_path.is_file():
        sys_rep = json.loads(systems_report_path.read_text(encoding="utf-8"))
        sys_summary = sys_rep.get("summary") or {}
        sys_speedup = (sys_summary.get("ratios") or {}).get("warm_speedup_vs_chrome_pdf_plus_png", 0.0)
        sys_pass = (sys_summary.get("sculta_doc") or {}).get("oracle_pass_rate_pct", 0.0)
        systems_ok = sys_speedup >= 50.0 and sys_pass >= 95.0
        result["systems_benchmark"] = {
            "report_path": str(systems_report_path),
            "warm_speedup_vs_chrome_pdf_plus_png": sys_speedup,
            "sculta_oracle_pass_rate_pct": sys_pass,
            "systems_gate_passed": systems_ok,
        }
        if systems_ok and gate_status == "GO":
            result["overall_gate1_status"] = "GO"
        elif gate_status == "KILL_OR_PIVOT" or not systems_ok:
            result["overall_gate1_status"] = "ITERATE" if gate_status != "KILL_OR_PIVOT" else "KILL_OR_PIVOT"
        else:
            result["overall_gate1_status"] = gate_status

    return result


def _legacy_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Gate 1 multi-provider agent transcript evaluator.")
    parser.add_argument("--suite", type=Path, default=ROOT / "suites" / "gate1_doc_20.json")
    parser.add_argument("--transcripts", type=Path, default=None)
    parser.add_argument("--template-out", type=Path, default=None)
    parser.add_argument(
        "--models",
        nargs="+",
        default=["claude-opus-5-5", "gpt-6.3-astra", "gemini-4-neon"],
    )
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.template_out is not None:
        tpl = build_template_manifest(args.suite, args.models)
        args.template_out.parent.mkdir(parents=True, exist_ok=True)
        args.template_out.write_text(json.dumps(tpl, indent=2) + "\n", encoding="utf-8")
        print(f"Wrote {len(tpl['runs'])} template run entries to {args.template_out}")
        return 0

    if args.transcripts is None:
        print("Pass either --transcripts <dir> or --template-out <path>", file=sys.stderr)
        return 2

    report = aggregate_agent_panel(args.suite, args.transcripts, verify_artifacts=True)
    rendered = json.dumps(report, indent=2) + "\n"
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8")
    print(rendered)
    return 0 if report["gate_status"] in ("GO", "ITERATE") else 3


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    subcommands = {"init", "run", "reparse", "judge", "score"}
    if raw_argv and raw_argv[0] not in subcommands and not raw_argv[0] in ("-h", "--help"):
        return _legacy_main(raw_argv)

    parser = argparse.ArgumentParser(
        description="Gate 1 multi-provider live agent panel driver, blind judge, and scorer."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize a resumable Gate 1 panel manifest JSON.")
    p_init.add_argument("--suite", type=Path, default=ROOT / "suites" / "gate1_doc_20.json")
    p_init.add_argument(
        "--subset",
        choices=("stratified-8", "full-20", "smoke-3"),
        default="stratified-8",
    )
    p_init.add_argument("--tasks", nargs="+", default=None)
    p_init.add_argument("--providers", nargs="+", default=["claude", "codex", "agy"])
    p_init.add_argument(
        "--tier",
        choices=("flagship", "fast"),
        default="flagship",
    )
    p_init.add_argument("--effort", choices=("low", "medium", "high"), default=None)
    p_init.add_argument("--claude-model", default=None)
    p_init.add_argument("--codex-model", default=None)
    p_init.add_argument("--agy-model", default=None)
    p_init.add_argument("--reuse-baselines", type=Path, default=None)
    p_init.add_argument(
        "--reuse-tools",
        nargs="+",
        default=["chrome-html", "python-pptx"],
    )
    p_init.add_argument("--allow-cross-tier-baselines", action="store_true")
    p_init.add_argument(
        "--out",
        type=Path,
        default=ROOT / "runs" / "gate1_panel" / "manifest.json",
    )

    # run
    p_run = sub.add_parser("run", help="Execute pending panel runs in isolated /tmp sandboxes.")
    p_run.add_argument("--manifest", type=Path, required=True)
    p_run.add_argument("--provider", nargs="+", default=None)
    p_run.add_argument("--task", nargs="+", default=None)
    p_run.add_argument("--tool", nargs="+", default=None)
    p_run.add_argument("--timeout-sec", type=int, default=300)
    p_run.add_argument(
        "--codex-sandbox",
        choices=("bypass", "workspace-write", "danger-full-access"),
        default="bypass",
    )
    p_run.add_argument("--sculta-bin", type=Path, default=None)
    p_run.add_argument("--chrome-bin", type=Path, default=None)
    p_run.add_argument("--pptx-py", type=Path, default=None)
    p_run.add_argument("--effort", choices=("low", "medium", "high"), default=None)
    p_run.add_argument("--max-budget-usd", type=float, default=None)
    p_run.add_argument("--parallel-providers", action="store_true")
    p_run.add_argument("--rerun-failed", action="store_true")
    p_run.add_argument("--force", action="store_true")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--keep-sandbox", action="store_true")

    # reparse
    p_reparse = sub.add_parser(
        "reparse",
        help="Offline re-parse saved logs and re-grade saved artifacts without LLM calls.",
    )
    p_reparse.add_argument("--manifest", type=Path, required=True)

    # judge
    p_judge = sub.add_parser("judge", help="Build blind A/B/C PNG packages and run non-author judges.")
    p_judge.add_argument("--manifest", type=Path, required=True)
    p_judge.add_argument(
        "--judge-mode",
        choices=("cross-provider", "export-only"),
        default="cross-provider",
    )
    p_judge.add_argument("--judges", nargs="+", default=None)
    p_judge.add_argument("--tier", choices=("flagship", "fast"), default=None)
    p_judge.add_argument("--judges-per-package", type=int, default=None)
    p_judge.add_argument("--parallel-judges", action="store_true")
    p_judge.add_argument("--claude-judge-model", default=None)
    p_judge.add_argument("--codex-judge-model", default=None)
    p_judge.add_argument("--agy-judge-model", default=None)
    p_judge.add_argument("--provider", nargs="+", default=None)
    p_judge.add_argument("--task", nargs="+", default=None)
    p_judge.add_argument("--timeout-sec", type=int, default=240)
    p_judge.add_argument("--apply-scores", type=Path, default=None)
    p_judge.add_argument("--force", action="store_true")
    p_judge.add_argument("--dry-run", action="store_true")

    # score
    p_score = sub.add_parser("score", help="Aggregate verified transcripts into Gate 1 Go/Iterate/Kill report.")
    p_score.add_argument("--manifest", type=Path, default=None)
    p_score.add_argument("--suite", type=Path, default=ROOT / "suites" / "gate1_doc_20.json")
    p_score.add_argument("--transcripts", type=Path, default=None)
    p_score.add_argument("--systems-report", type=Path, default=None)
    p_score.add_argument("--no-verify", action="store_true")
    p_score.add_argument("--out", type=Path, default=None)

    args = parser.parse_args(raw_argv)

    if args.cmd == "init":
        if args.reuse_baselines is not None:
            if _is_same_dir(args.out.parent, args.reuse_baselines.parent):
                print(
                    f"Error: --out and --reuse-baselines cannot share panel directory `{args.out.resolve().parent}`",
                    file=sys.stderr,
                )
                return 2
        overrides = {
            k: v
            for k, v in (
                ("claude", args.claude_model),
                ("codex", args.codex_model),
                ("agy", args.agy_model),
            )
            if v is not None
        }
        manifest = build_panel_manifest(
            suite_path=args.suite,
            subset=args.subset,
            explicit_tasks=args.tasks,
            providers=args.providers,
            provider_models=overrides or None,
            tier=args.tier,
            effort=args.effort,
        )
        existed_before = args.out.exists()
        old_bytes = args.out.read_bytes() if existed_before else None
        _atomic_write_json(args.out, manifest)
        if args.reuse_baselines is not None:
            try:
                reused = reuse_baselines_from_manifest(
                    args.out,
                    args.reuse_baselines,
                    tools=tuple(args.reuse_tools),
                    allow_model_mismatch=args.allow_cross_tier_baselines,
                )
            except (ValueError, OSError, KeyError, json.JSONDecodeError) as exc:
                if existed_before and old_bytes is not None:
                    args.out.write_bytes(old_bytes)
                elif args.out.exists():
                    args.out.unlink()
                print(f"Error: baseline reuse failed: {exc}", file=sys.stderr)
                return 2
            print(
                f"Initialized Gate 1 panel manifest (tier={args.tier}, {len(manifest['tasks'])} tasks x "
                f"{len(manifest['providers'])} providers x {len(TOOLS)} tools = "
                f"{len(manifest['runs'])} runs) -> {args.out}"
            )
            print(json.dumps({"reused_baselines": reused}, indent=2))
            return 0
        print(
            f"Initialized Gate 1 panel manifest (tier={args.tier}, {len(manifest['tasks'])} tasks x "
            f"{len(manifest['providers'])} providers x {len(TOOLS)} tools = "
            f"{len(manifest['runs'])} runs) -> {args.out}"
        )
        return 0

    if args.cmd == "run":
        res = run_panel_entries(
            manifest_path=args.manifest,
            providers=args.provider,
            tasks=args.task,
            tools=args.tool,
            timeout_sec=args.timeout_sec,
            codex_sandbox=args.codex_sandbox,
            sculta_bin=args.sculta_bin,
            chrome_bin=args.chrome_bin,
            pptx_py=args.pptx_py,
            effort=args.effort,
            max_budget_usd=args.max_budget_usd,
            parallel_providers=args.parallel_providers,
            rerun_failed=args.rerun_failed,
            force=args.force,
            dry_run=args.dry_run,
            keep_sandbox=args.keep_sandbox,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "reparse":
        res = reparse_panel_entries(args.manifest)
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "judge":
        jmodels: dict[str, str] = {}
        if args.claude_judge_model:
            jmodels["claude"] = args.claude_judge_model
        if args.codex_judge_model:
            jmodels["codex"] = args.codex_judge_model
        if args.agy_judge_model:
            jmodels["agy"] = args.agy_judge_model
        res = run_judge_phase(
            manifest_path=args.manifest,
            judge_mode=args.judge_mode,
            judges=args.judges,
            judge_models=jmodels or None,
            tier=args.tier,
            judges_per_package=args.judges_per_package,
            parallel_judges=args.parallel_judges,
            providers=args.provider,
            tasks=args.task,
            timeout_sec=args.timeout_sec,
            apply_scores_path=args.apply_scores,
            force=args.force,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.cmd == "score":
        suite_path = args.suite
        transcripts_dir = args.transcripts
        if args.manifest is not None:
            m = json.loads(args.manifest.read_text(encoding="utf-8"))
            if "suite_path" in m and Path(m["suite_path"]).is_file():
                suite_path = Path(m["suite_path"])
            if transcripts_dir is None:
                transcripts_dir = args.manifest.parent / "transcripts"
        if transcripts_dir is None:
            print("Pass --manifest or --transcripts <dir>", file=sys.stderr)
            return 2

        report = aggregate_agent_panel(
            suite_path,
            transcripts_dir,
            verify_artifacts=not args.no_verify,
            systems_report_path=args.systems_report,
        )
        rendered = json.dumps(report, indent=2) + "\n"
        if args.out is not None:
            _atomic_write_json(args.out, report)
        print(rendered)
        return 0 if report["gate_status"] in ("GO", "ITERATE") else 3

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
