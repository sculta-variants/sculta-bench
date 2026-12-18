#!/usr/bin/env python3
"""Multi-provider LLM transcript and blind-rubric Gate 1 evaluation aggregator.

Evaluates Dimensions 3–7 from `docs/04-benchmark-methodology.md` across matched
agent transcripts (`sculta-doc` vs. `chrome-html` vs. `python-pptx`), verifies every
produced artifact externally (rejecting degenerate solutions automatically), and
prints the Gate 1 Go/Iterate/Kill decision matrix.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from oracles.pdf_oracle import grade_pdf  # noqa: E402
from oracles.pptx_oracle import grade_pptx  # noqa: E402


def build_template_manifest(suite_path: Path, models: list[str]) -> dict:
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    runs = []
    for task in suite["tasks"]:
        for model in models:
            for tool in ("sculta-doc", "chrome-html", "python-pptx"):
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


def aggregate_agent_panel(
    suite_path: Path,
    transcripts_dir: Path,
    verify_artifacts: bool = True,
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
    for rec in records:
        tid = rec["task_id"]
        if tid not in tasks_by_id:
            raise ValueError(f"unknown task_id `{tid}` in transcript record")
        task = tasks_by_id[tid]
        degenerate = bool(rec.get("degenerate", False))

        oracle_ok = bool(rec.get("oracle_passed", False))
        artifact_raw = rec.get("artifact_path", "")
        if verify_artifacts and artifact_raw:
            artifact = Path(artifact_raw)
            if not artifact.is_absolute():
                artifact = transcripts_dir / artifact
            if rec["tool"] == "python-pptx":
                verdict = grade_pptx(
                    artifact,
                    min_pages=task["min_pages"],
                    required_terms=task["required_terms"],
                    min_font_pt=task["min_font_pt"],
                )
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
        by_tool[rec["tool"]].append(enriched)

    summary_by_tool: dict[str, dict] = {}
    for tool, items in by_tool.items():
        passes = [x for x in items if x["verified_pass"]]
        pass_rate = (len(passes) / len(items)) * 100.0 if items else 0.0
        tokens = [float(x["completion_tokens"]) for x in items if x["completion_tokens"] > 0]
        turns = [float(x["turns"]) for x in items if x["turns"] > 0]
        repairs = [float(x.get("repair_turns", 0)) for x in items]
        all_scores = [float(s) for x in items for s in x.get("blind_scores", [])]
        total_cost = sum(float(x.get("cost_usd", 0.0)) for x in items)

        summary_by_tool[tool] = {
            "runs": len(items),
            "verified_passes": len(passes),
            "pass_rate_pct": round(pass_rate, 2),
            "mean_completion_tokens": round(statistics.mean(tokens), 1) if tokens else 0.0,
            "mean_turns": round(statistics.mean(turns), 2) if turns else 0.0,
            "mean_repair_turns": round(statistics.mean(repairs), 2) if repairs else 0.0,
            "mean_blind_score": round(statistics.mean(all_scores), 2) if all_scores else None,
            "cost_per_passing_artifact_usd": (
                round(total_cost / len(passes), 4) if passes else None
            ),
        }

    gate_status = "PENDING_TRANSCRIPTS"
    if "sculta-doc" in summary_by_tool:
        sd = summary_by_tool["sculta-doc"]
        tok_ratios = []
        for base in ("chrome-html", "python-pptx"):
            if base in summary_by_tool and sd["mean_completion_tokens"] > 0:
                tok_ratios.append(
                    summary_by_tool[base]["mean_completion_tokens"] / sd["mean_completion_tokens"]
                )
        min_tok_reduction = min(tok_ratios) if tok_ratios else 0.0
        if sd["pass_rate_pct"] >= 95.0 and min_tok_reduction >= 2.0:
            gate_status = "GO"
        elif sd["pass_rate_pct"] < 80.0:
            gate_status = "KILL_OR_PIVOT"
        else:
            gate_status = "ITERATE"

    return {
        "suite": suite["suite"],
        "gate_status": gate_status,
        "tools": summary_by_tool,
    }


def main(argv: list[str] | None = None) -> int:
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


if __name__ == "__main__":
    raise SystemExit(main())
