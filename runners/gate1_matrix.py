#!/usr/bin/env python3
"""Tier 0 zero-token parametric oracle matrix & Tier 1 artifact replay for `sculta-doc`.

Checks deterministic layout invariants against BOTH `sculta-doc eval` AND the
independent external Poppler oracle (`oracles/pdf_oracle.py`) with zero LLM tokens:
1. Accented & descender headers/covers across all 5 formats x 2 themes.
2. Hero nesting & stack restoration across all 4 themes (`hero -> panel -> hero`).
3. `#doc-header` clearance after paragraph and list items on `letter`.
4. 24-offset sub-pixel badge halo sweep across all 4 themes x all 6 tones on `letter`.

Optionally replays saved agent-authored `*__sculta-doc/doc.typ` files (Tier 1).
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from oracles.pdf_oracle import grade_pdf  # noqa: E402
from runners.gate1_bench import find_sculta_bin  # noqa: E402

ALL_FORMATS: tuple[str, ...] = ("deck-16x9", "deck-4x3", "letter", "a4", "poster-a1")
ALL_THEMES: tuple[str, ...] = ("slate-light", "editorial-light", "slate-dark", "midnight-dark")
ALL_TONES: tuple[str, ...] = ("accent", "success", "warn", "danger", "neutral", "hero")
ASSETS_SRC: Path = ROOT / "fixtures" / "gate1" / "assets"


def _eval_and_grade(
    sculta_bin: Path,
    doc_path: Path,
    pdf_path: Path,
    *,
    root_dir: Path | None = None,
    min_pages: int = 1,
    required_terms: list[str] | None = None,
    min_font_pt: float = 8.0,
    timeout_sec: int = 60,
) -> tuple[bool, str | None]:
    cmd = [str(sculta_bin), "eval"]
    if root_dir is not None:
        cmd.extend(["--root", str(root_dir)])
    cmd.extend([str(doc_path), "--out", str(pdf_path)])
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout_sec, check=False
        )
    except subprocess.TimeoutExpired:
        return False, f"eval timed out after {timeout_sec}s"
    raw_json = proc.stdout if proc.stdout.strip() else proc.stderr
    try:
        payload = json.loads(raw_json) if raw_json.strip() else {}
    except json.JSONDecodeError:
        return False, f"eval rc={proc.returncode} non-JSON output: {(proc.stderr or proc.stdout)[:200]}"

    summary = payload.get("summary") or {}
    errs = int(summary.get("errors", 0))
    warns = int(summary.get("warnings", 0))
    if proc.returncode != 0 or errs != 0 or warns != 0:
        return False, f"eval rc={proc.returncode} e={errs} w={warns} payload={json.dumps(payload)[:300]}"

    verdict = grade_pdf(
        pdf_path,
        min_pages=min_pages,
        required_terms=list(required_terms or []),
        min_font_pt=min_font_pt,
        check_pixels=True,
    )
    if not verdict.get("ok"):
        return False, f"oracle failed: {json.dumps(verdict.get('errors', []))[:300]}"
    return True, None


def _build_matrix_cases() -> list[tuple[str, str]]:
    cases: list[tuple[str, str]] = []

    # 1. Accented & descender headers/covers across all 5 formats x 2 themes.
    for fmt in ALL_FORMATS:
        for theme in ("slate-light", "slate-dark"):
            extra = ", single_sheet: false" if fmt == "poster-a1" else ""
            poster_hl = (
                ', highlights: ((value: "207x", label: "Warm speedup vs Chrome"), (value: "20/20", label: "Independent oracle pass"), (value: "595", label: "MCP schema tokens"))'
                if fmt == "poster-a1"
                else ""
            )
            poster_sub = (
                "Über alles gpyq — deterministic closed-world typography verification for multi-column technical posters and architecture sheets. "
                * 3
                if fmt == "poster-a1"
                else "Über alles gpyq"
            )
            slide_body = (
                '#card(title: "Poster Body Fill")[#lorem(45)] #v(16pt) #card(title: "Summary")[#lorem(45)]'
                if fmt == "poster-a1"
                else "Body."
            )
            src = (
                '#import "@sculta/doc:0.1.0": *\n'
                f'#doc-setup(format: "{fmt}", theme: "{theme}"{extra})[\n'
                f'  #cover-slide(kicker: "Intro", tag: "v1", title: "Équipe", subtitle: "{poster_sub}"{poster_hl})\n'
                f'  #section-page(kicker: "Part 1", title: "Équipe", subtitle: "{poster_sub}")\n'
                f'  #slide(kicker: "Plan", title: "Égpyq", subtitle: "Über alles")[{slide_body}]\n'
                '  #doc-header(kicker: "RFC", title: "Égpyq", subtitle: "Über alles")\n'
                ']\n'
            )
            cases.append((f"accent_{fmt}_{theme}", src))

    # 2. Hero nesting & stack restoration across all 4 themes.
    for theme in ALL_THEMES:
        src = (
            '#import "@sculta/doc:0.1.0": *\n'
            f'#doc-setup(format: "letter", theme: "{theme}")[\n'
            '  #card(variant: "hero")[\n'
            '    #doc-header(kicker: "RFC", title: "Outer Hero", subtitle: "Sub", tag: "v1")\n'
            '    #metric("99.9%", label: "Uptime", delta: "+12%", variant: "hero")\n'
            '    #v(6pt)\n'
            '    #timeline(items: (\n'
            '      (date: "Q1", title: "Outer Step", detail: "Foundations", tone: "accent"),\n'
            '    ))\n'
            '    #v(6pt)\n'
            '    #card(variant: "panel")[\n'
            '      #doc-header(kicker: "Inner", title: "Light Panel", subtitle: "Sub", tag: "v2")\n'
            '      #timeline(items: (\n'
            '        (date: "Q2", title: "Panel Step", detail: "Nested light", tone: "success"),\n'
            '      ))\n'
            '    ]\n'
            '    #v(6pt)\n'
            '    #doc-header(kicker: "After", title: "Restored Hero", subtitle: "Sub", tag: "v3")\n'
            '    #timeline(items: (\n'
            '      (date: "Q3", title: "Restored Step", detail: "Back to hero", tone: "accent"),\n'
            '    ))\n'
            '  ]\n'
            '  #v(8pt)\n'
            '  #callout(variant: "hero", title: "Hero Callout")[\n'
            '    #doc-header(kicker: "Callout", title: "Callout Header", subtitle: "Sub", tag: "v4")\n'
            '    #metric("4.5 ms", label: "Warm p50", delta: "181x", variant: "hero")\n'
            '    #v(6pt)\n'
            '    #timeline(items: (\n'
            '      (date: "Q4", title: "Callout Step", detail: "Verified", tone: "success"),\n'
            '    ))\n'
            '  ]\n'
            ']\n'
        )
        cases.append((f"hero_nest_{theme}", src))

    # 3. Preceding paragraph & list #doc-header clearance.
    cases.append(
        (
            "doc_header_after_paragraph",
            '#import "@sculta/doc:0.1.0": *\n'
            '#doc-setup(format: "letter", theme: "slate-light")[\n'
            '  Preceding paragraph gpyq jumps.\n'
            '  #doc-header(kicker: "RFC", title: "Header after text")\n'
            ']\n',
        )
    )
    cases.append(
        (
            "doc_header_after_list",
            '#import "@sculta/doc:0.1.0": *\n'
            '#doc-setup(format: "letter", theme: "slate-light")[\n'
            '  - Bullet gpyq item\n'
            '  #doc-header(kicker: "RFC", title: "Header after list")\n'
            ']\n',
        )
    )

    # 4. 24-offset sub-pixel badge halo sweep across all 4 themes x all 6 tones on letter.
    for theme in ALL_THEMES:
        for tone in ALL_TONES:
            wrap_open = '#card(variant: "hero")[\n' if tone == "hero" else ""
            wrap_close = "]\n" if tone == "hero" else ""
            cells = "\n".join(
                f'  [#v({i * 0.23:.2f}pt); #badge("Q{i}", tone: "{tone}") #h(6pt) *T{i}*],'
                for i in range(24)
            )
            src = (
                '#import "@sculta/doc:0.1.0": *\n'
                f'#doc-setup(format: "letter", theme: "{theme}")[\n'
                f"{wrap_open}"
                '#std.grid(columns: (1fr, 1fr, 1fr), column-gutter: 10pt, row-gutter: 4pt,\n'
                f"{cells}\n"
                ")\n"
                f"{wrap_close}"
                "]\n"
            )
            cases.append((f"badge_sweep_{theme}_{tone}", src))

    return cases


def run_matrix(
    *,
    sculta_bin: Path,
    replay_dir: Path | None = None,
    only_replay: bool = False,
) -> dict:
    t0 = time.perf_counter()
    passed = 0
    failures: list[dict[str, str]] = []
    total = 0

    with tempfile.TemporaryDirectory(prefix="sculta_gate1_matrix_") as tmp:
        tmp_root = Path(tmp)

        if not only_replay:
            matrix_dir = tmp_root / "matrix"
            matrix_dir.mkdir(parents=True, exist_ok=True)
            for name, src in _build_matrix_cases():
                total += 1
                doc_p = matrix_dir / f"{name}.typ"
                pdf_p = matrix_dir / f"{name}.pdf"
                doc_p.write_text(src, encoding="utf-8")
                ok, err = _eval_and_grade(sculta_bin, doc_p, pdf_p)
                if ok:
                    passed += 1
                else:
                    failures.append({"case": name, "error": err or "unknown error"})

        if replay_dir is not None:
            replay_root = tmp_root / "replay"
            replay_root.mkdir(parents=True, exist_ok=True)
            tasks_meta: dict[str, dict] = {}
            manifest_candidate = replay_dir.parent / "manifest.json"
            if manifest_candidate.is_file():
                try:
                    manifest_data = json.loads(manifest_candidate.read_text(encoding="utf-8"))
                    tasks_meta = {
                        t["id"]: t for t in manifest_data.get("tasks", []) if "id" in t
                    }
                except (OSError, json.JSONDecodeError):
                    tasks_meta = {}
            docs = sorted(replay_dir.glob("*__sculta-doc/doc.typ"))
            for doc in docs:
                total += 1
                case_name = doc.parent.name
                task_id = case_name.split("__", 1)[0]
                tmeta = tasks_meta.get(task_id, {})
                case_dir = replay_root / case_name
                case_dir.mkdir(parents=True, exist_ok=True)
                local_doc = case_dir / "doc.typ"
                shutil.copy2(doc, local_doc)
                if ASSETS_SRC.is_dir():
                    shutil.copytree(ASSETS_SRC, case_dir / "assets")
                for item in doc.parent.iterdir():
                    if (
                        item.name != "doc.typ"
                        and item.is_file()
                        and not (case_dir / item.name).exists()
                    ):
                        shutil.copy2(item, case_dir / item.name)
                pdf_p = case_dir / f"{case_name}.pdf"
                ok, err = _eval_and_grade(
                    sculta_bin,
                    local_doc,
                    pdf_p,
                    root_dir=case_dir,
                    min_pages=int(tmeta.get("min_pages", 1)),
                    required_terms=list(tmeta.get("required_terms") or []),
                    min_font_pt=float(tmeta.get("min_font_pt", 8.0)),
                )
                if ok:
                    passed += 1
                else:
                    failures.append({"case": f"replay:{case_name}", "error": err or "unknown error"})

    elapsed_s = round(time.perf_counter() - t0, 2)
    result: dict = {
        "total": total,
        "passed": passed,
        "failed": len(failures),
        "elapsed_s": elapsed_s,
        "failures": failures,
    }
    if total == 0:
        result["error"] = "no matrix or replay cases found"
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Tier 0 parametric oracle matrix and Tier 1 artifact replay for sculta-doc."
    )
    parser.add_argument("--sculta-bin", type=Path, default=None)
    parser.add_argument("--replay-dir", type=Path, default=None)
    parser.add_argument("--only-replay", action="store_true")
    args = parser.parse_args(argv)

    if args.only_replay and args.replay_dir is None:
        print("--only-replay requires --replay-dir", file=sys.stderr)
        return 2

    sb = find_sculta_bin(args.sculta_bin)
    report = run_matrix(
        sculta_bin=sb,
        replay_dir=args.replay_dir,
        only_replay=args.only_replay,
    )
    print(json.dumps(report, indent=2))
    if report["total"] == 0:
        return 2
    return 0 if report["failed"] == 0 else 3


if __name__ == "__main__":
    raise SystemExit(main())
