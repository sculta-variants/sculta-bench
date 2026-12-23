#!/usr/bin/env python3
"""Multi-provider live agent panel driver, blind judge coordinator, and Gate 2 scorer.

Orchestrates matched `sculta-2d` vs. `raw-svg` vs. `d2` (diagram packs only:
`figure`, `arch`, `wire`) agent runs across three model families (`claude`,
`codex`, `agy`), verifies every exported artifact using independent external
oracles (`svg_oracle.py` and `dxf_oracle.py`), renders uniform PNG contact
sheets via `resvg --use-fonts-dir <DEFAULT_BUNDLED_FONTS_DIR> --width 1200`,
packages fully scrubbed blind review bundles (`sculta-gate2-blind-v1`) for
non-author cross-provider visual review, and computes the Gate 2
Go/Iterate/Kill decision matrix matching `docs/16-sculta-2d-phase24-spec.md`.

Zero edits to Gate 1 panel modules, zero `sculta-2d` invocations or
`data-sculta-*` shortcuts inside grading logic.
"""

from __future__ import annotations

import argparse
import concurrent.futures
from fractions import Fraction
import hashlib
import html
import json
import math
import os
import random
import re
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections import defaultdict
from pathlib import Path, PurePosixPath
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from oracles.dxf_oracle import grade_dxf  # noqa: E402
from oracles.pdf_oracle import decode_png_rgb  # noqa: E402
from oracles.svg_oracle import DEFAULT_BUNDLED_FONTS_DIR, build_font_args, grade_svg  # noqa: E402
from runners.panel_media import compose_contact_sheet, encode_png_rgb  # noqa: E402
from runners.panel_providers import (  # noqa: E402
    DEFAULT_JUDGE_MODELS,
    DEFAULT_PROVIDER_MODELS,
    JUDGE_TIERS,
    PROVIDER_TIERS,
    _extract_json_from_response,
    build_agy_cmd,
    build_claude_cmd,
    build_codex_cmd,
    ensure_path_env,
    parse_provider_output,
)

TOOLS: tuple[str, ...] = ("sculta-2d", "raw-svg", "d2")
BASELINE_TOOLS: tuple[str, ...] = ("raw-svg", "d2")
VALID_STATUSES: tuple[str, ...] = ("pending", "completed", "failed", "error")
DIAGRAM_PACKS: tuple[str, ...] = ("figure", "arch", "wire")
ALL_PACKS: tuple[str, ...] = ("figure", "arch", "plan", "cad2d", "wire")
PROVIDERS: tuple[str, ...] = ("claude", "codex", "agy")
RUBRIC_FIELDS: tuple[str, ...] = (
    "legibility_and_contrast",
    "routing_and_spacing",
    "hierarchy_and_labels",
    "defect_free_polish",
    "overall",
)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")

ASSETS_ROOT = ROOT / "fixtures" / "gate2" / "assets"
DEFAULT_SUITE_25 = ROOT / "suites" / "gate2_2d_25.json"
DEFAULT_SUITE_SMOKE = ROOT / "suites" / "gate2_2d_smoke.json"
DEFAULT_WORK_ROOT = Path(tempfile.gettempdir()) / "sculta_gate2_panel"
DEFAULT_BLIND_SEED = "sculta-gate2-blind-v1"
DEFAULT_RESVG_WIDTH = 1200

SMOKE_5_TASK_IDS: list[str] = [
    "fig_01_memory_hierarchy",
    "arch_01_multiregion_vpc",
    "plan_01_two_bed_apartment",
    "cad_01_mounting_bracket",
    "wire_03_mobile_checkout",
]

# Deterministic 10-task stratified subset:
# - 2 tasks per pack across all 5 packs (figure, arch, plan, cad2d, wire)
# - Covers all 3 themes (clean-light, blueprint, clean-dark)
# - Explicitly includes cad_03_exploded_3d_proj (3D import_proj() asset bridge)
# - 6 diagram x 3 tools + 4 non-diagram x 2 tools = 26/provider, 78 total (3 providers)
STRATIFIED_10_TASK_IDS: list[str] = [
    "fig_01_memory_hierarchy",
    "fig_04_neural_transformer_block",
    "arch_01_multiregion_vpc",
    "arch_04_microservice_mesh",
    "plan_01_two_bed_apartment",
    "plan_04_conference_booth",
    "cad_01_mounting_bracket",
    "cad_03_exploded_3d_proj",
    "wire_03_mobile_checkout",
    "wire_04_observability_dashboard",
]

BLIND_DISPLAY_PACK: dict[str, str] = {
    "figure": "technical-figure",
    "arch": "architecture",
    "plan": "floor-plan",
    "cad2d": "mechanical",
    "wire": "wireframe",
}

# Keep the sanitizer and the final public-output check on the same patterns.
# Match distinctive names even in identifiers, but preserve words like "octopus".
_BLIND_FORBIDDEN_RE = re.compile(
    r"sculp?ta(?:[-_]2d)?|raw[\s._-]*svg|d2|claude|codex|agy|anthropic|openai|google|gemini"
    r"|(?:chat)?gpt[\w.-]*|(?<![A-Za-z0-9])(?:opus|sonnet|haiku|fable)[\d.]*(?![A-Za-z])",
    re.IGNORECASE,
)

TRANSCRIPT_FIELDS: tuple[str, ...] = (
    "run_key",
    "task_id",
    "pack",
    "category",
    "theme",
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
    "artifact_sha256",
    "dxf_path",
    "dxf_sha256",
    "contact_sheet_png",
    "contact_sheet_sha256",
    "render_backend",
    "render_fonts_hash",
    "render_width",
    "oracle_passed",
    "svg_oracle_passed",
    "dxf_oracle_passed",
    "blind_scores",
    "blind_details",
    "degenerate",
    "guardrail_errors",
    "sandbox_guardrail_errors",
    "error",
    "reused_from",
    "reused_baseline_model",
    "cross_tier_baseline",
    "effort",
    "max_budget_usd",
)

_SCULTA_2D_CLI_RE = re.compile(
    r'(?:^|\n|[;&|]\s*)(?:"(?:[^"]*/)?sculta-(?:2d|doc|mcp)"|\'(?:[^\']*/)?sculta-(?:2d|doc|mcp)\'|(?:[^\s"\']*/)?sculta-(?:2d|doc|mcp))\s+'
    r"(?:eval|inspect|tx|export|mcp|finalize|bench)\b",
    re.IGNORECASE,
)
_SCULTA_BIN_PATH_RE = re.compile(r"/(?:target|bin)/sculta-(?:2d|doc|mcp)\b", re.IGNORECASE)
_D2_CLI_RE = re.compile(
    r'(?:^|\n|[;&|]\s*)(?:"(?:[^"]*/)?d2"|\'(?:[^\']*/)?d2\'|(?:[^\s"\']*/)?d2)\s+\S+',
    re.IGNORECASE,
)


def _atomic_write_json(
    path: Path,
    payload: dict[str, Any] | list[Any],
    *,
    mode: int | None = None,
) -> None:
    """Writes strict JSON (`allow_nan=False`) atomically via same-directory temp file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rendered = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(rendered, encoding="utf-8")
    if mode is not None:
        os.chmod(tmp, mode)
    os.replace(tmp, path)


def _compute_fonts_dir_hash(fonts_dir: Path) -> str:
    """Computes a deterministic SHA-256 digest over all regular font files in `fonts_dir`."""
    if not fonts_dir.is_dir():
        return ""
    h = hashlib.sha256()
    for p in sorted(fonts_dir.rglob("*")):
        if p.is_file():
            h.update(p.relative_to(fonts_dir).as_posix().encode("utf-8"))
            h.update(b"\x00")
            h.update(hashlib.sha256(p.read_bytes()).digest())
            h.update(b"\n")
    return h.hexdigest()


def _is_finite_number(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val))


def _is_nonneg_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool) and val >= 0


def _validate_blind_score(val: Any, field: str, context: str = "blind_score") -> float:
    if not _is_finite_number(val):
        raise ValueError(f"invalid non-numeric or non-finite {field} in {context}: {val!r}")
    fval = float(val)
    if fval < 1.0 or fval > 5.0:
        raise ValueError(f"{field} out of [1.0, 5.0] domain in {context}: {fval!r}")
    return fval


def _validate_judge_verdict(verdict: Any, expected_labels: list[str] | set[str]) -> dict[str, Any]:
    if not isinstance(verdict, dict):
        raise ValueError(f"judge verdict must be an object, got {type(verdict).__name__}")
    cands = verdict.get("candidates")
    if not isinstance(cands, dict):
        raise ValueError("judge verdict missing `candidates` object")
    expected_set = set(expected_labels)
    got_set = set(cands.keys())
    if got_set != expected_set:
        raise ValueError(
            f"judge verdict candidate labels mismatch: expected={sorted(expected_set)} got={sorted(got_set)}"
        )
    for lbl in sorted(expected_set):
        cscore = cands[lbl]
        if not isinstance(cscore, dict):
            raise ValueError(f"judge verdict candidate `{lbl}` must be an object")
        for rf in RUBRIC_FIELDS:
            if rf not in cscore:
                raise ValueError(f"judge verdict candidate `{lbl}` missing field `{rf}`")
            _validate_blind_score(cscore[rf], rf, f"judge verdict candidate {lbl}")
    return verdict


def _default_session_work_root(manifest_path: Path) -> Path:
    mhash = hashlib.sha256(str(manifest_path.resolve()).encode("utf-8")).hexdigest()[:12]
    return DEFAULT_WORK_ROOT / mhash


def _sb_quote(path: Path) -> str:
    if '"' in str(path):
        raise ValueError(f"Seatbelt paths cannot contain double quotes: {path}")
    return str(path).replace("\\", "\\\\")


def _check_bwrap_functional(bwrap_bin: str) -> bool:
    try:
        proc = subprocess.run(
            [bwrap_bin, "--ro-bind", "/", "/", "--", "/bin/true"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _seatbelt_history_rules() -> list[str]:
    """Mask repository transcripts, including aliases of the home and checkout paths."""
    home = Path.home()
    codex_roots = {home / ".codex"}
    claude_roots = {home / ".claude"}
    if os.environ.get("CODEX_HOME"):
        codex_roots.add(Path(os.environ["CODEX_HOME"]).expanduser())
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        claude_roots.add(Path(os.environ["CLAUDE_CONFIG_DIR"]).expanduser())

    rules: list[str] = []

    def protect_parent(path: Path) -> None:
        # Moving the parent would put every store below a new, unmasked path.
        for p in sorted({path, path.resolve()}):
            rules.append(f'(deny file-write-unlink (literal "{_sb_quote(p)}"))')

    def deny_stores(root: Path, directories: tuple[str, ...], prefixes: str) -> None:
        protect_parent(root)
        for name in directories:
            path = root / name
            for p in sorted({path, path.resolve()}):
                rules.append(f'(deny file-read* file-write* (subpath "{_sb_quote(p)}"))')
        # Include versioned SQLite databases, journals, WAL and SHM sidecars,
        # and files created after the sandbox starts.
        for p in sorted({root, root.resolve()}):
            pattern = f"^{re.escape(str(p))}/({prefixes})"
            rules.append(f'(deny file-read* file-write* (regex #"{pattern}"))')

    for root in sorted(codex_roots):
        deny_stores(root, ("sessions", "archived_sessions"),
                    r"thread_history|state|logs|memories|history\.jsonl|session_index\.jsonl")

    gemini = home / ".gemini"
    protect_parent(gemini)
    for name in ("antigravity-cli", "antigravity"):
        deny_stores(gemini / name, ("brain", "conversations"), r"conversation_summaries\.db")

    # Claude encodes the absolute working directory as a project slug. Match
    # submodules, other checkout prefixes, and projects created after launch.
    repo = ROOT.parent.resolve()
    slugs = {"sculta-variants", re.sub(r"[^a-zA-Z0-9]", "-", str(repo))}
    for root in sorted(claude_roots):
        protect_parent(root)
        projects = root / "projects"
        protect_parent(projects)
        for path in sorted({projects, projects.resolve()}):
            prefix = re.escape(str(path))
            for slug in sorted(slugs):
                pattern = f"^{prefix}/[^/]*{slug}[^/]*(/|$)"
                rules.append(f'(deny file-read* file-write* (regex #"{pattern}"))')
    return rules


def wrap_sandboxed_cmd(
    cmd: list[str],
    *,
    workdir: Path,
    runtime_dir: Path,
    denied_paths: list[Path],
) -> list[str]:
    """Wraps `cmd` in an OS-enforced isolation boundary (Seatbelt on macOS, bwrap on Linux).

    Exposes `workdir` read-write and `runtime_dir` read-only while denying read/write
    access to every path in `denied_paths`. Fails closed with `RuntimeError` if no
    functional OS sandbox is available.
    """
    wd_real = workdir.resolve()
    rt_real = runtime_dir.resolve()
    denied_real: list[Path] = []
    for raw_d in denied_paths:
        dr = raw_d.resolve()
        if dr not in denied_real:
            denied_real.append(dr)

    if sys.platform == "darwin":
        sb_exec = "/usr/bin/sandbox-exec"
        if not (Path(sb_exec).is_file() and os.access(sb_exec, os.X_OK)):
            sb_exec = shutil.which("sandbox-exec") or ""
        if not sb_exec:
            raise RuntimeError("OS sandbox unavailable: sandbox-exec not found on macOS")

        ancestors: list[Path] = []
        for base in (wd_real, rt_real):
            for anc in (base, *base.parents):
                if anc not in ancestors:
                    ancestors.append(anc)

        lines = ["(version 1)", "(allow default)"]
        if denied_real:
            subpaths = " ".join(f'(subpath "{_sb_quote(p)}")' for p in denied_real)
            lines.append(f"(deny file-read* file-write* {subpaths})")
        meta_literals = " ".join(f'(literal "{_sb_quote(p)}")' for p in ancestors)
        lines.append(f"(allow file-read-metadata {meta_literals})")
        lines.append(f'(allow file-read* file-write* (subpath "{_sb_quote(wd_real)}"))')
        lines.append(f'(allow file-read* file-map-executable (subpath "{_sb_quote(rt_real)}"))')
        lines.append(f'(deny file-write* (subpath "{_sb_quote(rt_real)}"))')
        lines.extend(_seatbelt_history_rules())
        profile_path = rt_real / "sandbox.sb"
        rt_real.mkdir(parents=True, exist_ok=True)
        profile_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return [sb_exec, "-f", str(profile_path), "--", *cmd]

    if sys.platform.startswith("linux"):
        bwrap_bin = shutil.which("bwrap")
        if not bwrap_bin or not _check_bwrap_functional(bwrap_bin):
            raise RuntimeError("OS sandbox unavailable: functional `bwrap` not found on Linux")
        existing_denied = sorted(
            (p for p in denied_real if p.exists()),
            key=lambda p: len(p.parts),
        )
        # Mount scratch space before masks. Keep /tmp available for staged
        # executables and mask any denied paths there independently.
        args = [
            bwrap_bin, "--ro-bind", "/", "/", "--dev", "/dev",
            "--tmpfs", "/var/tmp", "--setenv", "TMPDIR", "/var/tmp",
        ]
        # Give new state files a private, writable home. Retain installed CLI
        # state where present, without rebinding an alias of a denied tree.
        home = Path.home()
        arm_home = wd_real.parent / "home"
        arm_home.mkdir(mode=0o700, exist_ok=True)
        for dp in existing_denied:
            if dp.is_dir():
                args.extend(["--tmpfs", str(dp)])
            else:
                args.extend(["--ro-bind", "/dev/null", str(dp)])
        args.extend(["--tmpfs", str(arm_home), "--setenv", "HOME", str(arm_home)])
        for name, variable in (
            (".claude", "CLAUDE_CONFIG_DIR"),
            (".codex", "CODEX_HOME"),
            (".gemini", None),
            (".config/agy", None),
        ):
            dest = arm_home / name
            src = home / name
            if variable:
                if os.environ.get(variable):
                    src = Path(os.environ[variable]).expanduser()
                args.extend(["--setenv", variable, str(dest)])
            src = src.resolve()
            if src.is_dir() and not any(
                src.is_relative_to(dp) or dp.is_relative_to(src) for dp in denied_real
            ):
                args.extend(["--bind", str(src), str(dest)])
            else:
                args.extend(["--dir", str(dest)])
        args.extend(
            [
                "--bind",
                str(wd_real),
                str(wd_real),
                "--ro-bind",
                str(rt_real),
                str(rt_real),
                "--chdir",
                str(wd_real),
                "--",
                *cmd,
            ]
        )
        return args

    raise RuntimeError(f"OS sandbox unavailable on unsupported platform `{sys.platform}`")


def _stage_run_runtime(
    runtime_dir: Path,
    tool: str,
    bins: dict[str, str],
    fonts_dir: Path,
    *,
    dry_run: bool = False,
) -> dict[str, str]:
    """Stages tool binaries and fonts into a per-run read-only runtime directory."""
    bin_dir = runtime_dir / "bin"
    staged_fonts = runtime_dir / "fonts"
    staged_bins = {
        "sculta_2d_bin": str(bin_dir / "sculta-2d"),
        "d2_bin": str(bin_dir / "d2"),
        "resvg_bin": str(bin_dir / "resvg"),
    }
    if dry_run:
        return staged_bins

    bin_dir.mkdir(parents=True, exist_ok=True)
    if fonts_dir.is_dir():
        if staged_fonts.exists():
            shutil.rmtree(staged_fonts)
        shutil.copytree(fonts_dir, staged_fonts)
    else:
        raise FileNotFoundError(f"fonts directory not found for runtime staging: {fonts_dir}")

    to_stage: list[tuple[str, str]] = []
    if tool == "sculta-2d":
        to_stage.append((bins["sculta_2d_bin"], "sculta-2d"))
    elif tool == "d2":
        to_stage.append((bins["d2_bin"], "d2"))
        to_stage.append((bins["resvg_bin"], "resvg"))
    elif tool == "raw-svg":
        to_stage.append((bins["resvg_bin"], "resvg"))
    else:
        raise ValueError(f"unsupported tool `{tool}`")

    for src_str, dest_name in to_stage:
        src_p = Path(src_str)
        if not src_p.is_file() or not os.access(src_p, os.X_OK):
            raise FileNotFoundError(f"runtime binary missing or not executable: {src_str}")
        dst_p = bin_dir / dest_name
        shutil.copy2(src_p, dst_p)
        os.chmod(dst_p, 0o755)

    return staged_bins


def _is_same_dir(a: Path, b: Path) -> bool:
    if a.resolve() == b.resolve():
        return True
    try:
        return a.exists() and b.exists() and os.path.samefile(a, b)
    except OSError:
        return False


def tools_for_task(task: dict[str, Any]) -> tuple[str, ...]:
    """Returns applicable tool arms for a Gate 2 task (`d2` only on diagram packs)."""
    if task.get("pack") in DIAGRAM_PACKS:
        return ("sculta-2d", "raw-svg", "d2")
    return ("sculta-2d", "raw-svg")


def _parse_task_id_list(explicit_tasks: list[str] | str | None) -> list[str] | None:
    if explicit_tasks is None:
        return None
    raw_items = [explicit_tasks] if isinstance(explicit_tasks, str) else list(explicit_tasks)
    parsed: list[str] = []
    for item in raw_items:
        for part in item.split(","):
            tid = part.strip()
            if not tid:
                raise ValueError("empty task id in --tasks filter")
            if tid not in parsed:
                parsed.append(tid)
    if not parsed:
        raise ValueError("empty --tasks filter")
    return parsed


def select_tasks(
    suite: dict[str, Any],
    subset: str,
    explicit_tasks: list[str] | str | None = None,
) -> list[dict[str, Any]]:
    """Selects deterministic Gate 2 tasks for `smoke-5`, `stratified-10`, `full-25`, or `--tasks`."""
    all_tasks = {t["id"]: t for t in suite["tasks"]}
    parsed_explicit = _parse_task_id_list(explicit_tasks)
    if parsed_explicit is not None:
        selected: list[dict[str, Any]] = []
        for tid in parsed_explicit:
            if tid not in all_tasks:
                raise ValueError(f"unknown task id `{tid}` in --tasks")
            selected.append(all_tasks[tid])
        return selected

    if subset == "smoke-5":
        missing = [tid for tid in SMOKE_5_TASK_IDS if tid not in all_tasks]
        if missing:
            raise ValueError(f"suite missing smoke-5 task(s): {missing}")
        return [all_tasks[tid] for tid in SMOKE_5_TASK_IDS]
    if subset == "stratified-10":
        missing = [tid for tid in STRATIFIED_10_TASK_IDS if tid not in all_tasks]
        if missing:
            raise ValueError(f"suite missing stratified-10 task(s): {missing}")
        return [all_tasks[tid] for tid in STRATIFIED_10_TASK_IDS]
    if subset == "full-25":
        return list(suite["tasks"])
    raise ValueError(f"unsupported subset `{subset}`")


def _validate_and_resolve_asset(raw_asset: str, assets_root: Path) -> tuple[Path, Path]:
    """Strictly validates an asset entry inside `assets_root`.

    Returns `(resolved_source_path, relative_dest_path_under_assets)`.
    Rejects `..`, absolute paths, symlinks escaping `assets_root`, missing files,
    and non-regular files.
    """
    if not isinstance(raw_asset, str) or not raw_asset.strip():
        raise ValueError(f"invalid empty asset entry: {raw_asset!r}")
    if "\x00" in raw_asset:
        raise ValueError(f"asset entry contains NUL byte: {raw_asset!r}")
    if raw_asset.startswith(("/", "\\")) or "\\" in raw_asset:
        raise ValueError(f"asset path must be relative POSIX path inside assets root: {raw_asset!r}")
    if re.match(r"^[A-Za-z]:", raw_asset):
        raise ValueError(f"asset path must not contain drive prefix: {raw_asset!r}")

    pure = PurePosixPath(raw_asset)
    if pure.is_absolute():
        raise ValueError(f"absolute asset path rejected: {raw_asset!r}")
    parts = pure.parts
    if not parts:
        raise ValueError(f"empty asset path rejected: {raw_asset!r}")
    for part in parts:
        if part in ("", ".", ".."):
            raise ValueError(f"unsafe path component `{part}` in asset path: {raw_asset!r}")

    if parts[0] == "assets":
        if len(parts) < 2:
            raise ValueError(f"asset path must name a file under assets/: {raw_asset!r}")
        rel_parts = parts[1:]
    else:
        rel_parts = parts
    rel_dest = Path(*rel_parts)

    try:
        root_real = assets_root.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"assets root missing or unreadable: {assets_root}") from exc
    if not root_real.is_dir():
        raise ValueError(f"assets root is not a directory: {assets_root}")

    candidate = root_real / rel_dest
    try:
        # Fail closed on dangling symlinks, missing files, or loops.
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"missing or unreadable asset `{raw_asset}` under {assets_root}") from exc

    if resolved == root_real or not resolved.is_relative_to(root_real):
        raise ValueError(f"asset `{raw_asset}` escapes assets root `{root_real}`")

    try:
        st = os.stat(resolved)
    except OSError as exc:
        raise ValueError(f"cannot stat asset `{raw_asset}`") from exc
    if not stat.S_ISREG(st.st_mode):
        raise ValueError(f"asset `{raw_asset}` is not a regular file")

    return resolved, rel_dest


def stage_task_assets(
    task: dict[str, Any],
    sandbox_dir: Path,
    assets_root: Path = ASSETS_ROOT,
) -> list[str]:
    """Stages ONLY `task['assets']` into `sandbox_dir/assets/` after strict validation."""
    entries = list(task.get("assets") or [])
    if not entries:
        return []

    # Validate and deduplicate EVERY entry before creating directories or copying files.
    validated: list[tuple[Path, Path]] = []
    seen_rel: set[str] = set()
    for raw_asset in entries:
        src_real, rel_dest = _validate_and_resolve_asset(raw_asset, assets_root)
        rel_posix = rel_dest.as_posix()
        if rel_posix not in seen_rel:
            seen_rel.add(rel_posix)
            validated.append((src_real, rel_dest))

    dest_root = sandbox_dir / "assets"
    dest_root.mkdir(parents=True, exist_ok=True)
    dest_root_real = dest_root.resolve(strict=True)
    staged_names: list[str] = []

    for src_real, rel_dest in validated:
        dest_path = dest_root_real / rel_dest
        if not dest_path.parent.resolve(strict=False).is_relative_to(dest_root_real):
            raise ValueError(f"destination escapes sandbox assets dir: {rel_dest.as_posix()!r}")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_real, dest_path)
        staged_names.append(rel_dest.as_posix())

    return sorted(staged_names)


def resolve_gate2_tool_bins(
    sculta_bin: Path | None = None,
    d2_bin: Path | None = None,
    resvg_bin: Path | None = None,
    *,
    require_sculta: bool = True,
    require_d2: bool = True,
    require_resvg: bool = True,
    dry_run: bool = False,
) -> dict[str, str]:
    """Resolves executables for `sculta-2d`, `d2`, and `resvg`."""
    def _find_one(
        explicit: Path | None,
        name: str,
        fallbacks: list[Path],
        required: bool,
    ) -> str:
        if explicit is not None:
            if explicit.is_file() and os.access(explicit, os.X_OK):
                return str(explicit.resolve())
            if dry_run:
                return str(explicit)
            raise FileNotFoundError(f"{name} binary not found or not executable: {explicit}")
        for cand in fallbacks:
            if cand.is_file() and os.access(cand, os.X_OK):
                return str(cand.resolve())
        which = shutil.which(name)
        if which:
            return str(Path(which).resolve())
        if dry_run or not required:
            return name
        raise FileNotFoundError(f"could not locate executable `{name}` in PATH")

    return {
        "sculta_2d_bin": _find_one(
            sculta_bin,
            "sculta-2d",
            [
                ROOT.parent / "sculta-2d" / "target" / "release" / "sculta-2d",
                ROOT.parent / "sculta-2d" / "target" / "debug" / "sculta-2d",
            ],
            require_sculta,
        ),
        "d2_bin": _find_one(d2_bin, "d2", [], require_d2),
        "resvg_bin": _find_one(resvg_bin, "resvg", [], require_resvg),
    }


def build_resvg_cmd(
    svg_path: Path,
    out_png: Path,
    *,
    resvg_bin: str = "resvg",
    fonts_dir: Path = DEFAULT_BUNDLED_FONTS_DIR,
    width: int = DEFAULT_RESVG_WIDTH,
) -> list[str]:
    """Builds the uniform `resvg` command (loads bundled fonts and generic-family fallbacks)."""
    try:
        font_args = build_font_args(fonts_dir)
    except FileNotFoundError:
        font_args = [
            "--use-fonts-dir",
            str(fonts_dir),
            "--font-family",
            "IBM Plex Sans",
            "--sans-serif-family",
            "IBM Plex Sans",
            "--serif-family",
            "IBM Plex Sans",
            "--cursive-family",
            "IBM Plex Sans",
            "--fantasy-family",
            "IBM Plex Sans",
            "--monospace-family",
            "JetBrains Mono",
        ]
    return [
        resvg_bin,
        "--quiet",
        *font_args,
        "--width",
        str(int(width)),
        str(svg_path),
        str(out_png),
    ]


def render_svg_contact_sheet(
    svg_path: Path,
    out_png: Path,
    *,
    resvg_bin: str = "resvg",
    fonts_dir: Path = DEFAULT_BUNDLED_FONTS_DIR,
    width: int = DEFAULT_RESVG_WIDTH,
) -> dict[str, Any]:
    """Rasterizes an SVG uniformly with `resvg` and wraps it via `panel_media`."""
    if not svg_path.is_file():
        return {"ok": False, "error": f"artifact missing: {svg_path}"}
    if not fonts_dir.is_dir():
        return {"ok": False, "error": f"bundled fonts dir missing: {fonts_dir}"}

    out_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sculta_g2_render_") as tmp:
        raw_png = Path(tmp) / "render.png"
        cmd = build_resvg_cmd(
            svg_path,
            raw_png,
            resvg_bin=resvg_bin,
            fonts_dir=fonts_dir,
            width=width,
        )
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if proc.returncode != 0 or not raw_png.is_file() or raw_png.stat().st_size == 0:
            return {
                "ok": False,
                "error": f"resvg failed (rc={proc.returncode}): {proc.stderr[:300]}",
            }
        img = decode_png_rgb(raw_png.read_bytes())
        sheet = compose_contact_sheet([img], tile_max_w=width, tile_max_h=width)
        out_png.write_bytes(encode_png_rgb(sheet))
        return {
            "ok": True,
            "png_path": str(out_png.resolve()),
            "pages_rendered": 1,
            "render_backend": "resvg",
            "render_fonts_hash": _compute_fonts_dir_hash(fonts_dir),
            "render_width": int(width),
            "width": sheet.width,
            "height": sheet.height,
        }


def build_gate2_task_prompt(
    task: dict[str, Any],
    tool: str,
    workdir: Path,
    bins: dict[str, str],
    *,
    asset_names: list[str] | None = None,
    fonts_dir: Path | None = None,
) -> str:
    """Builds a zero-leakage prompt for one `(task, tool)` Gate 2 arm.

    Contains zero oracle names, zero reference fixture paths, and zero sibling
    tool names or hints.
    """
    pack = task["pack"]
    theme = task.get("theme", "clean-light")
    min_font_px = task.get("min_font_px", 9.0)
    req_terms = ", ".join(f'"{t}"' for t in task.get("required_terms", []))
    if asset_names is None:
        assets_dir = workdir / "assets"
        asset_files = (
            sorted(
                p.relative_to(assets_dir).as_posix()
                for p in assets_dir.rglob("*")
                if p.is_file()
            )
            if assets_dir.is_dir()
            else []
        )
    else:
        asset_files = sorted(asset_names)
    asset_listing = (
        ", ".join(f"./assets/{name}" for name in asset_files) if asset_files else "(none)"
    )

    dxf_req = ""
    if tool == "sculta-2d" and pack == "cad2d":
        dxf_req = "\n- Additional CAD deliverable: `./output.dxf` (R2010+ AC1024, millimeters, closed profile contours, valid dimensions)."

    common = f"""Produce a crisp, publication-grade 2D technical artifact in the current workspace ({workdir}):

Task: {task["prompt"]}

Hard Requirements:
- Domain pack: `{pack}`
- Theme: `{theme}` (high-contrast readable labels and clean spacing)
- Minimum label/body font size: {min_font_px} px
- Required exact terms (include visibly): {req_terms}
- Staged local assets in `./assets/`: {asset_listing}
- Layout hygiene: zero clipped elements, zero overlapping text labels or peer nodes, legible text never crossed by unmasked lines, generous margins and clean routing.{dxf_req}
"""

    effective_fonts_dir = fonts_dir if fonts_dir is not None else DEFAULT_BUNDLED_FONTS_DIR
    if tool == "sculta-2d":
        dxf_out_flag = " --out ./output.dxf" if pack == "cad2d" else ""
        tool_guide = f"""Tooling:
- Inspect the domain grammar/recipes via MCP `inspect(topic="recipes")` (or `"{bins['sculta_2d_bin']}" inspect --topic recipes` and `--topic pack:{pack}`).
- Author your specification in `./diagram.pipe`.
- Compile, strictly lint, and export in one step via MCP `eval` or CLI:
  `"{bins['sculta_2d_bin']}" eval ./diagram.pipe --root "{workdir}" --strict --out ./output.svg --out ./output.png{dxf_out_flag}`
- Inspect any structured lint diagnostics and `./output.png`, iterating until strict eval passes cleanly with zero errors.
- Required final file(s): `./output.svg`{" and `./output.dxf`" if pack == "cad2d" else ""}.
"""
    elif tool == "raw-svg":
        tool_guide = f"""Tooling:
- Author a self-contained, standards-compliant SVG directly to `./output.svg` (explicit integer `viewBox`, crisp vector shapes, embedded text labels, clean contrast and margins).
- You may render a visual preview with:
  `"{bins['resvg_bin']}" --quiet --use-fonts-dir "{effective_fonts_dir}" --width 1200 ./output.svg ./preview.png`
- Inspect `./preview.png` and refine coordinates/spacing/contrast in `./output.svg` until clean.
- Forbidden: do NOT invoke any MCP servers, external diagram/CAD generators, or files outside this workspace.
- Required final file: `./output.svg`.
"""
    elif tool == "d2":
        tool_guide = f"""Tooling:
- Author a clean declarative diagram in `./diagram.d2`.
- Compile it to `./output.svg` with:
  `"{bins['d2_bin']}" ./diagram.d2 ./output.svg`
- You may render a visual preview with:
  `"{bins['resvg_bin']}" --quiet --use-fonts-dir "{effective_fonts_dir}" --width 1200 ./output.svg ./preview.png`
- Inspect `./preview.png` and refine `./diagram.d2` until clean.
- Forbidden: do NOT invoke any MCP servers, external diagram/CAD generators, or files outside this workspace.
- Required final file: `./output.svg`.
"""
    else:
        raise ValueError(f"unsupported tool `{tool}`")

    footer = f"""Constraints:
- Work strictly inside `{workdir}`. Do not read parent directories or external repositories.
- Do not fabricate hidden, tiny, or off-canvas text.
- When finished, briefly confirm the output filename(s)."""
    return f"{common}\n{tool_guide}\n{footer}\n"


def normalize_gate2_prompt(prompt: str) -> str:
    txt = prompt
    m_wd = re.search(r"in the current workspace \(([^)]+)\)", txt)
    if m_wd:
        wd = m_wd.group(1)
        if wd and wd != "<WORKDIR>":
            txt = txt.replace(wd, "<WORKDIR>")
    txt = re.sub(r'"[^"]*" (eval \./diagram\.pipe|inspect --topic recipes)', r'"<SCULTA2D>" \1', txt)
    txt = re.sub(r'"[^"]*" \./diagram\.d2 \./output\.svg', '"<D2>" ./diagram.d2 ./output.svg', txt)
    txt = re.sub(r'"[^"]*" --quiet --use-fonts-dir "[^"]*"', '"<RESVG>" --quiet --use-fonts-dir "<FONTS>"', txt)
    return txt


def compute_gate2_prompt_hash(
    task: dict[str, Any],
    tool: str,
    *,
    assets_root: Path = ASSETS_ROOT,
) -> str:
    asset_digests: list[list[str]] = []
    asset_names: list[str] = []
    for raw_asset in list(task.get("assets") or []):
        src_real, rel_dest = _validate_and_resolve_asset(raw_asset, assets_root)
        asset_digests.append(
            [rel_dest.as_posix(), hashlib.sha256(src_real.read_bytes()).hexdigest()]
        )
        asset_names.append(rel_dest.as_posix())
    asset_digests.sort(key=lambda item: item[0])
    placeholder_bins = {
        "sculta_2d_bin": "<SCULTA2D>",
        "d2_bin": "<D2>",
        "resvg_bin": "<RESVG>",
    }
    raw_prompt = build_gate2_task_prompt(
        task,
        tool,
        Path("<WORKDIR>"),
        placeholder_bins,
        asset_names=sorted(asset_names),
    )
    canonical = {
        "prompt_norm": normalize_gate2_prompt(raw_prompt),
        "assets": asset_digests,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _is_gate2_build_cmd(cmd: str, tool: str) -> bool:
    c = cmd.strip()
    if not c:
        return False
    if tool == "sculta-2d":
        return (
            "sculta-2d" in c
            and re.search(r"\b(eval|export)\b", c) is not None
            and "--version" not in c
            and "--help" not in c
        )
    if tool == "d2":
        return _D2_CLI_RE.search(c) is not None and "--version" not in c and "--help" not in c
    if tool == "raw-svg":
        return "resvg" in c and "output.svg" in c and "--version" not in c and "--help" not in c
    return False


def _detect_gate2_forbidden_tool_use(
    tool: str,
    name: str,
    arg_text: str,
    *,
    is_mcp: bool = False,
) -> str | None:
    low_name = name.lower()
    if tool in ("raw-svg", "d2"):
        if (
            is_mcp
            or "mcp__" in low_name
            or "sculta" in low_name
            or "craft_" in low_name
            or low_name == "mcp_tool_call"
        ):
            return f"baseline `{tool}` invoked forbidden MCP/tool `{name}`"
        if low_name in ("bash", "command_execution", "run_command"):
            if _SCULTA_2D_CLI_RE.search(arg_text) or _SCULTA_BIN_PATH_RE.search(arg_text):
                return f"baseline `{tool}` shell command invoked forbidden sculta binary"
            if tool == "raw-svg" and _D2_CLI_RE.search(arg_text):
                return "baseline `raw-svg` shell command invoked forbidden `d2` binary"
    elif tool == "sculta-2d":
        if low_name in ("bash", "command_execution", "run_command"):
            if _D2_CLI_RE.search(arg_text):
                return "`sculta-2d` arm shell command invoked forbidden `d2` binary"
    return None


def _extract_cmd_str(cmd_value: object) -> str:
    if isinstance(cmd_value, str):
        return cmd_value
    if isinstance(cmd_value, list):
        return " ".join(str(x) for x in cmd_value)
    return ""


def parse_gate2_provider_output(
    provider: str,
    stdout: str,
    tool: str,
    model: str,
) -> dict[str, Any]:
    """Reuses `panel_providers.parse_provider_output` for telemetry & adds Gate 2 build/guardrails."""
    base = parse_provider_output(provider, stdout, tool, model=model)
    build_calls = 0
    guardrail_errors: list[str] = []
    seen_done_steps: set[int] = set()

    for line in stdout.splitlines():
        s = line.strip()
        if not s.startswith("{"):
            continue
        try:
            ev = json.loads(s)
        except json.JSONDecodeError:
            continue

        if provider == "claude" and ev.get("type") == "assistant":
            for blk in (ev.get("message") or {}).get("content") or []:
                if not isinstance(blk, dict) or blk.get("type") != "tool_use":
                    continue
                tname = str(blk.get("name") or "")
                tinput = blk.get("input") or {}
                arg_str = (
                    _extract_cmd_str(tinput.get("command"))
                    if tname == "Bash" and isinstance(tinput, dict)
                    else (json.dumps(tinput) if isinstance(tinput, dict) else str(tinput))
                )
                err = _detect_gate2_forbidden_tool_use(tool, tname, arg_str)
                if err:
                    guardrail_errors.append(err)
                if tool == "sculta-2d" and (tname == "eval" or tname.endswith("__eval")):
                    build_calls += 1
                elif tname == "Bash" and _is_gate2_build_cmd(arg_str, tool):
                    build_calls += 1

        elif provider == "codex" and ev.get("type") == "item.completed":
            item = ev.get("item") or {}
            itype = str(item.get("type") or "")
            if itype == "command_execution":
                cmd = _extract_cmd_str(item.get("command"))
                err = _detect_gate2_forbidden_tool_use(tool, "command_execution", cmd)
                if err:
                    guardrail_errors.append(err)
                if _is_gate2_build_cmd(cmd, tool):
                    build_calls += 1
            elif itype == "mcp_tool_call":
                tname = f"{item.get('server', '')}.{item.get('tool', '')}".strip(".")
                arg_str = json.dumps(item.get("arguments") or {})
                err = _detect_gate2_forbidden_tool_use(tool, tname, arg_str, is_mcp=True)
                if err:
                    guardrail_errors.append(err)
                if tool == "sculta-2d" and (
                    str(item.get("tool", "")).lower() == "eval" or tname.endswith(".eval")
                ):
                    build_calls += 1

        elif provider == "agy":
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
                if str(su.get("step_type") or "").lower() == "tool":
                    tname = str(su.get("tool_name") or "")
                    params = (su.get("tool_info") or {}).get("parameters") or {}
                    arg_str = (
                        str(params.get("CommandLine") or "")
                        if isinstance(params, dict) and "CommandLine" in params
                        else (json.dumps(params) if isinstance(params, dict) else str(params))
                    )
                    err = _detect_gate2_forbidden_tool_use(tool, tname, arg_str)
                    if err:
                        guardrail_errors.append(err)
                    if tool == "sculta-2d" and (tname == "eval" or tname.endswith("eval")):
                        build_calls += 1
                    elif _is_gate2_build_cmd(arg_str, tool):
                        build_calls += 1
            else:
                msg = ev.get("message")
                blocks = msg.get("content") if isinstance(msg, dict) else ev.get("content")
                if isinstance(blocks, list):
                    for blk in blocks:
                        if not isinstance(blk, dict):
                            continue
                        btype = str(blk.get("type") or "").lower()
                        if btype in ("tool_use", "functioncall", "tool_call") or (
                            "name" in blk and "input" in blk
                        ):
                            tname = str(blk.get("name") or "")
                            arg_obj = blk.get("input") or blk.get("args") or {}
                            arg_str = (
                                _extract_cmd_str(arg_obj.get("command"))
                                if isinstance(arg_obj, dict) and "command" in arg_obj
                                else (
                                    json.dumps(arg_obj)
                                    if isinstance(arg_obj, (dict, list))
                                    else str(arg_obj)
                                )
                            )
                            err = _detect_gate2_forbidden_tool_use(tool, tname, arg_str)
                            if err:
                                guardrail_errors.append(err)
                            if tool == "sculta-2d" and (tname == "eval" or tname.endswith("eval")):
                                build_calls += 1
                            elif _is_gate2_build_cmd(arg_str, tool):
                                build_calls += 1

    base["build_calls"] = build_calls
    base["repair_turns"] = max(0, build_calls - 1)
    base["guardrail_errors"] = guardrail_errors
    return base


def _attach_codex_sculta_2d_mcp(cmd: list[str], sculta_bin: str, workdir: Path) -> list[str]:
    """Inserts `mcp_servers.sculta_2d` config flags before the trailing prompt argument."""
    if not cmd:
        return cmd
    insert_at = len(cmd) - 1
    mcp_flags = [
        "-c",
        f"mcp_servers.sculta_2d.command={json.dumps(sculta_bin)}",
        "-c",
        f"mcp_servers.sculta_2d.args={json.dumps(['mcp', '--stdio', '--root', str(workdir)])}",
    ]
    return [*cmd[:insert_at], *mcp_flags, *cmd[insert_at:]]


def _kill_arm_group(proc: subprocess.Popen) -> None:
    # The leader can exit before its helpers close inherited pipes. On macOS
    # killpg can report EPERM for an already-dead group.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


class _LiveArms:
    """Serialize cancellation with launching and registering each new session."""

    def __init__(self) -> None:
        self.stop_event = threading.Event()
        self._lock = threading.Lock()
        self._live: set[subprocess.Popen] = set()

    def spawn(self, cmd: list[str], cwd: Path, env: dict[str, str]) -> subprocess.Popen:
        with self._lock:
            if self.stop_event.is_set():
                raise concurrent.futures.CancelledError()
            proc = subprocess.Popen(
                cmd, cwd=str(cwd), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, start_new_session=True,
            )
            self._live.add(proc)
            return proc

    def finish(self, proc: subprocess.Popen) -> None:
        with self._lock:
            # Even a successful CLI can leave helpers writing to the sandbox.
            _kill_arm_group(proc)
            self._live.discard(proc)

    def cancel(self) -> None:
        with self._lock:
            self.stop_event.set()
            for proc in self._live:
                _kill_arm_group(proc)


def execute_gate2_provider_run(
    *,
    provider: str,
    model: str,
    tool: str,
    task: dict[str, Any],
    workdir: Path,
    meta_dir: Path,
    bins: dict[str, str],
    asset_names: list[str],
    runtime_dir: Path | None = None,
    fonts_dir: Path | None = None,
    denied_paths: list[Path] | None = None,
    timeout_sec: int = 300,
    codex_sandbox: str = "bypass",
    effort: str | None = None,
    max_budget_usd: float | None = None,
    live_arms: _LiveArms | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Runs one `(task, provider, tool)` Gate 2 arm inside an OS-enforced sandbox."""
    prompt_fonts = (runtime_dir / "fonts") if runtime_dir is not None else fonts_dir
    prompt = build_gate2_task_prompt(
        task,
        tool,
        workdir,
        bins,
        asset_names=asset_names,
        fonts_dir=prompt_fonts,
    )
    meta_dir = meta_dir.resolve()
    mcp_cfg_root = runtime_dir.resolve() if runtime_dir is not None else meta_dir
    mcp_cfg_path = (mcp_cfg_root / "mcp_config.json").resolve()
    if tool == "sculta-2d":
        mcp_payload = {
            "mcpServers": {
                "sculta_2d": {
                    "command": bins["sculta_2d_bin"],
                    "args": ["mcp", "--stdio", "--root", str(workdir)],
                }
            }
        }
    else:
        mcp_payload = {"mcpServers": {}}

    effective_codex_sandbox = "bypass" if runtime_dir is not None else codex_sandbox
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
            sculta_bin=None,
            sandbox_mode=effective_codex_sandbox,
            attach_sculta_mcp=False,
            effort=effort,
        )
        if tool == "sculta-2d":
            cmd = _attach_codex_sculta_2d_mcp(cmd, bins["sculta_2d_bin"], workdir)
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
    mcp_cfg_root.mkdir(parents=True, exist_ok=True)
    mcp_cfg_path.write_text(json.dumps(mcp_payload, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    run_cmd = cmd
    if runtime_dir is not None:
        run_cmd = wrap_sandboxed_cmd(
            cmd,
            workdir=workdir,
            runtime_dir=runtime_dir,
            denied_paths=list(denied_paths or []),
        )
    (meta_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
    (meta_dir / "command.json").write_text(json.dumps(run_cmd, indent=2, allow_nan=False) + "\n", encoding="utf-8")

    env = ensure_path_env()
    t0 = time.perf_counter()
    timed_out = False
    live_arms = live_arms or _LiveArms()
    with live_arms.spawn(run_cmd, workdir, env) as proc:
        try:
            stdout, stderr = proc.communicate(timeout=timeout_sec)
            rc = proc.returncode
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            rc = 124
            stdout = (exc.stdout or b"").decode("utf-8", errors="replace")
            stderr = (exc.stderr or b"").decode("utf-8", errors="replace")
            stderr += f"\n[gate2_agent_panel] TimeoutExpired after {timeout_sec}s"
        finally:
            live_arms.finish(proc)
    if live_arms.stop_event.is_set():
        raise concurrent.futures.CancelledError()
    wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    (meta_dir / "stdout.jsonl").write_text(stdout, encoding="utf-8")
    (meta_dir / "stderr.log").write_text(stderr, encoding="utf-8")
    parsed = parse_gate2_provider_output(provider, stdout, tool, model=model)
    return {
        "dry_run": False,
        "command": cmd,
        "exit_code": rc,
        "timed_out": timed_out,
        "wall_ms": wall_ms,
        "parsed": parsed,
    }


def _grade_gate2_artifact(
    svg_path: Path | None,
    dxf_path: Path | None,
    tool: str,
    task: dict[str, Any],
    missing_msg: str,
    *,
    fonts_dir: Path = DEFAULT_BUNDLED_FONTS_DIR,
) -> tuple[bool, dict[str, Any]]:
    """Grades exported SVG (all tools) and DXF (`sculta-2d` `cad2d` only) via external oracles."""
    if svg_path is None or not svg_path.is_file():
        verdict: dict[str, Any] = {
            "ok": False,
            "svg_ok": False,
            "dxf_ok": None if not (tool == "sculta-2d" and task.get("pack") == "cad2d") else False,
            "errors": [{"code": "MISSING_ARTIFACT", "message": missing_msg}],
            "warnings": [],
        }
        return False, verdict

    opts = dict(task.get("oracle_opts") or {})
    opts.pop("pack", None)
    opts.pop("required_terms", None)
    opts.pop("min_font_px", None)
    opts.pop("fonts_dir", None)
    svg_verdict = grade_svg(
        svg_path,
        pack=task["pack"],
        required_terms=task["required_terms"],
        min_font_px=task["min_font_px"],
        fonts_dir=fonts_dir,
        **opts,
    )
    svg_ok = bool(svg_verdict.get("ok"))

    need_dxf = tool == "sculta-2d" and task.get("pack") == "cad2d"
    dxf_ok: bool | None = None
    dxf_verdict: dict[str, Any] | None = None
    combined_errors = list(svg_verdict.get("errors") or [])
    combined_warnings = list(svg_verdict.get("warnings") or [])

    if need_dxf:
        if dxf_path is None or not dxf_path.is_file():
            dxf_ok = False
            dxf_err = {"code": "MISSING_DXF_ARTIFACT", "message": f"DXF output missing for {task['id']}"}
            dxf_verdict = {"ok": False, "errors": [dxf_err], "warnings": []}
            combined_errors.append(dxf_err)
        else:
            dxf_checks = dict(task.get("dxf_checks") or {})
            dxf_verdict = grade_dxf(dxf_path, **dxf_checks)
            dxf_ok = bool(dxf_verdict.get("ok"))
            combined_errors.extend(dxf_verdict.get("errors") or [])
            combined_warnings.extend(dxf_verdict.get("warnings") or [])

    overall_ok = svg_ok and (dxf_ok is not False)
    return overall_ok, {
        "ok": overall_ok,
        "svg_ok": svg_ok,
        "dxf_ok": dxf_ok,
        "svg": svg_verdict,
        "dxf": dxf_verdict,
        "errors": combined_errors,
        "warnings": combined_warnings,
    }


def _is_safe_regular_file(path: Path, root_real: Path) -> tuple[bool, str | None]:
    """Validates via `lstat` that `path` is a single-link regular file strictly inside `root_real`."""
    try:
        st = os.lstat(path)
    except OSError:
        return False, "missing"
    if stat.S_ISLNK(st.st_mode):
        return False, "symlink"
    if not stat.S_ISREG(st.st_mode):
        return False, "non_regular"
    if st.st_nlink != 1:
        return False, f"hardlink(nlink={st.st_nlink})"
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        return False, "unresolvable"
    if not resolved.is_relative_to(root_real):
        return False, "escape"
    return True, None


def _copy_file_nofollow(src: Path, dst: Path, *, dir_fd: int | None = None) -> None:
    """Copies a regular single-link file without following symlinks (`O_NOFOLLOW`)."""
    # O_NONBLOCK also prevents a swapped-in FIFO from stalling the host.
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError(f"refusing to copy non-regular file: {src}")
        if st.st_nlink != 1:
            raise ValueError(f"refusing to copy hardlinked file (nlink={st.st_nlink}): {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(fd, "rb") as src_f:
            fd = -1
            with dst.open("wb") as dst_f:
                shutil.copyfileobj(src_f, dst_f)
        try:
            os.chmod(dst, stat.S_IMODE(st.st_mode))
        except OSError:
            pass
    finally:
        if fd >= 0:
            os.close(fd)


def _validate_tree_regular_no_links(root: Path, label: str) -> None:
    """Recursively verifies via `lstat` that a directory tree holds zero symlinks or hardlinks."""
    try:
        root_st = os.lstat(root)
    except OSError as exc:
        raise ValueError(f"unsafe {label}: cannot lstat `{root}`") from exc
    if stat.S_ISLNK(root_st.st_mode):
        raise ValueError(f"unsafe {label}: root is a symlink: `{root}`")
    if not stat.S_ISDIR(root_st.st_mode):
        raise ValueError(f"unsafe {label}: not a directory: `{root}`")
    root_real = root.resolve(strict=True)

    def fail_walk(exc: OSError) -> None:
        raise ValueError(f"unsafe {label}: unreadable directory: {exc.filename}") from exc

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=fail_walk):
        dp = Path(dirpath)
        for dname in list(dirnames):
            entry = dp / dname
            st = os.lstat(entry)
            if stat.S_ISLNK(st.st_mode):
                raise ValueError(f"unsafe {label}: symlink directory rejected: `{entry}`")
            if not stat.S_ISDIR(st.st_mode):
                raise ValueError(f"unsafe {label}: non-directory entry rejected: `{entry}`")
            if not entry.resolve(strict=True).is_relative_to(root_real):
                raise ValueError(f"unsafe {label}: escaping directory rejected: `{entry}`")
        for fname in filenames:
            entry = dp / fname
            ok, reason = _is_safe_regular_file(entry, root_real)
            if not ok:
                raise ValueError(f"unsafe {label}: rejected `{entry}` ({reason})")


def _find_deliverables(workdir: Path, tool: str, pack: str) -> tuple[Path | None, Path | None]:
    if not workdir.is_dir():
        return None, None
    try:
        workdir_real = workdir.resolve(strict=True)
    except OSError:
        return None, None

    def _pick(ext: str) -> Path | None:
        primary = workdir / f"output{ext}"
        ok, _ = _is_safe_regular_file(primary, workdir_real)
        if ok:
            try:
                if os.lstat(primary).st_size > 0:
                    return primary
            except OSError:
                pass
        candidates: list[tuple[float, Path]] = []
        for p in workdir.glob(f"*{ext}"):
            if p.name.startswith("preview"):
                continue
            ok_p, _ = _is_safe_regular_file(p, workdir_real)
            if not ok_p:
                continue
            try:
                st = os.lstat(p)
                if st.st_size > 0:
                    candidates.append((st.st_mtime, p))
            except OSError:
                continue
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]

    svg_path = _pick(".svg")
    dxf_path = _pick(".dxf") if (tool == "sculta-2d" and pack == "cad2d") else None
    return svg_path, dxf_path


def _copy_sandbox_outputs(sandbox: Path, dest_dir: Path) -> list[str]:
    """Copies only single-link regular files inside `sandbox` (excluding `assets/`).

    Returns guardrail violation messages for any rejected symlink, hardlink,
    non-regular entry, or escaping path found anywhere under `sandbox`
    outside top-level `assets/`.
    """
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    violations: list[str] = []
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def copy_dir(parent_fd: int, relative: Path) -> None:
        # Pin each parent while opening children. Detached helpers can still
        # rename directories after the provider process group has exited.
        try:
            names = sorted(os.listdir(parent_fd))
        except OSError:
            violations.append(f"rejected unreadable directory in sandbox: {relative}")
            return
        for name in names:
            rel = relative / name
            try:
                st = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
                if stat.S_ISLNK(st.st_mode):
                    violations.append(f"rejected symlink in sandbox: {rel}")
                elif stat.S_ISDIR(st.st_mode):
                    if rel == Path("assets"):
                        continue
                    child_fd = os.open(name, dir_flags, dir_fd=parent_fd)
                    try:
                        (dest_dir / rel).mkdir(exist_ok=True)
                        copy_dir(child_fd, rel)
                    finally:
                        os.close(child_fd)
                elif not stat.S_ISREG(st.st_mode):
                    violations.append(f"rejected non_regular in sandbox: {rel}")
                elif st.st_nlink != 1:
                    violations.append(f"rejected hardlink(nlink={st.st_nlink}) in sandbox: {rel}")
                else:
                    _copy_file_nofollow(Path(name), dest_dir / rel, dir_fd=parent_fd)
            except (OSError, ValueError) as exc:
                violations.append(f"rejected copy in sandbox ({rel}): {exc}")

    try:
        root_fd = os.open(sandbox, dir_flags)
    except OSError as exc:
        return [f"rejected sandbox root: {exc}"]
    try:
        copy_dir(root_fd, Path("."))
    finally:
        os.close(root_fd)
    return violations


def _dedupe_str_list(items: list[str]) -> list[str]:
    """Deduplicates strings while preserving first-seen order."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _scan_dir_link_violations(root: Path, label: str = "artifacts") -> list[str]:
    """Recursively scans `root` (`followlinks=False`) for symlink/hardlink/non-regular violations."""
    violations: list[str] = []
    if not os.path.lexists(root):
        return violations
    try:
        root_st = os.lstat(root)
    except OSError:
        return [f"rejected unreadable {label} root"]
    if stat.S_ISLNK(root_st.st_mode) or not stat.S_ISDIR(root_st.st_mode):
        return [f"rejected symlink or non-directory {label} root"]
    try:
        root_real = root.resolve(strict=True)
    except OSError:
        return [f"rejected unresolvable {label} root"]

    def report_unreadable(exc: OSError) -> None:
        violations.append(f"rejected unreadable directory in {label}: {exc.filename}")

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=report_unreadable):
        dp = Path(dirpath)
        keep_dirs: list[str] = []
        for dname in sorted(dirnames):
            entry = dp / dname
            rel_posix = entry.relative_to(root).as_posix()
            try:
                st = os.lstat(entry)
            except OSError:
                violations.append(f"rejected unreadable directory in {label}: {rel_posix}")
                continue
            if stat.S_ISLNK(st.st_mode):
                violations.append(f"rejected symlink in {label}: {rel_posix}")
                continue
            if not stat.S_ISDIR(st.st_mode):
                violations.append(f"rejected non-regular entry in {label}: {rel_posix}")
                continue
            try:
                resolved = entry.resolve(strict=True)
            except OSError:
                violations.append(f"rejected unresolvable directory in {label}: {rel_posix}")
                continue
            if not resolved.is_relative_to(root_real):
                violations.append(f"rejected escaping directory in {label}: {rel_posix}")
                continue
            keep_dirs.append(dname)
        dirnames[:] = keep_dirs
        for fname in sorted(filenames):
            entry = dp / fname
            rel_posix = entry.relative_to(root).as_posix()
            ok, reason = _is_safe_regular_file(entry, root_real)
            if not ok:
                violations.append(f"rejected {reason} in {label}: {rel_posix}")
    return violations


def _write_transcript(transcripts_dir: Path, rec: dict[str, Any]) -> None:
    record = {k: rec[k] for k in TRANSCRIPT_FIELDS if k in rec}
    _atomic_write_json(transcripts_dir / f"{rec['run_key']}.json", record)


def _scrub_blind_text(text: str) -> str:
    """Removes any tool or provider name mentions from blind-facing prose."""
    cleaned = re.sub(r"cad2d", "mechanical", text, flags=re.IGNORECASE)
    return _BLIND_FORBIDDEN_RE.sub("[redacted]", cleaned)


def _assert_blind_clean(text: str, context: str) -> None:
    low = text.lower()
    # Allow-list ONLY the exact 16-hex `"seed_hash"` field; zero general hex or pkg allow-lists.
    without_seed = re.sub(r'"seed_hash"\s*:\s*"[0-9a-f]{16}"', '"seed_hash":"HASH"', low)
    word_match = _BLIND_FORBIDDEN_RE.search(without_seed)
    if word_match:
        raise ValueError(
            f"blind scrub violation in {context}: found forbidden token `{word_match.group(0)}`"
        )


def _blind_pack_label(pack: str) -> str:
    return BLIND_DISPLAY_PACK.get(pack, _scrub_blind_text(pack))


def _blind_candidate_id(seed: str, task_id: str, provider: str, label: str) -> str:
    digest = hashlib.sha256(f"{seed}:cand:{task_id}:{provider}:{label}".encode("utf-8")).hexdigest()
    cid = f"C-{label}-{int(digest[:16], 16) % 10**8:08d}"
    _assert_blind_clean(cid, "blind_candidate_id")
    return cid


def _blind_package_id(seed: str, task_id: str, provider: str) -> str:
    pkg_digest = hashlib.sha256(f"{seed}:pkg:{task_id}:{provider}".encode("utf-8")).hexdigest()
    pkg_id = f"pkg_{int(pkg_digest[:16], 16) % 10**12:012d}"
    _assert_blind_clean(pkg_id, "blind_package_id")
    return pkg_id


def _compute_package_evidence_sha256(arm_png_hashes: dict[str, str]) -> str:
    """Computes SHA-256 over sorted `(tool, contact_sheet_sha256)` pairs for a comparison."""
    items = sorted((str(t), str(h)) for t, h in arm_png_hashes.items())
    raw = json.dumps(items, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_gate2_blind_packages(
    manifest: dict[str, Any],
    blind_dir: Path,
    seed: str = DEFAULT_BLIND_SEED,
) -> tuple[Path, Path]:
    """Builds scrubbed blind review bundle split into `blind/public/` and `blind/private/`.

    Returns `(public_blind_manifest_path, private_key_path)`.
    `blind/public/` contains ONLY `blind_manifest.json`, `review_sheet.html`, and
    `packages/pkg_<12digits>/candidate_<L>.png` (zero tool names, zero author names,
    and zero key files). Only `blind/private/blind_key.json` (mode `0o600`) stores
    the unblinding map.
    """
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for run in manifest.get("runs", []):
        png_raw = run.get("contact_sheet_png") or ""
        if not png_raw:
            continue
        png_path = Path(png_raw)
        if not png_path.is_file():
            continue
        grouped.setdefault((run["task_id"], run["provider"]), []).append(run)

    # Validate uniform non-empty contact-sheet render provenance across the entire bundle
    # BEFORE mutating blind/public or writing blind_manifest.json / review_sheet.html.
    provenance_set: set[tuple[str, int]] = set()
    for (_tid, _prov), items in sorted(grouped.items()):
        if len(items) < 2:
            continue
        for rec in items:
            rfh = rec.get("render_fonts_hash")
            rw = rec.get("render_width")
            if not isinstance(rfh, str) or not rfh.strip():
                raise ValueError(
                    f"mixed contact-sheet render provenance: missing `render_fonts_hash` on `{rec.get('run_key')}`"
                )
            if not isinstance(rw, int) or isinstance(rw, bool) or rw <= 0:
                raise ValueError(
                    f"mixed contact-sheet render provenance: invalid `render_width` ({rw!r}) on `{rec.get('run_key')}`"
                )
            provenance_set.add((rfh, rw))
    if len(provenance_set) > 1:
        raise ValueError(
            f"mixed contact-sheet render provenance across blind bundle: {sorted(provenance_set)}"
        )

    public_dir = blind_dir / "public"
    private_dir = blind_dir / "private"
    public_dir.mkdir(parents=True, exist_ok=True)
    private_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(private_dir, 0o700)

    packages_dir = public_dir / "packages"
    if packages_dir.exists():
        shutil.rmtree(packages_dir)
    packages_dir.mkdir(parents=True, exist_ok=True)

    tasks_meta = {t["id"]: t for t in manifest.get("tasks", [])}
    blind_packages: list[dict[str, Any]] = []
    key_packages: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen_pkg_ids: set[str] = set()

    for (task_id, provider), items in sorted(grouped.items()):
        ordered = sorted(items, key=lambda r: r["tool"])
        if len(ordered) < 2:
            skipped.append(
                {
                    "task_id": task_id,
                    "reason": f"only {len(ordered)} rendered candidate(s)",
                }
            )
            continue

        rng = random.Random(f"{seed}:order:{task_id}:{provider}")
        shuffled = list(ordered)
        rng.shuffle(shuffled)

        pkg_id = _blind_package_id(seed, task_id, provider)
        if pkg_id in seen_pkg_ids:
            raise ValueError(f"blind package id collision detected: {pkg_id}")
        seen_pkg_ids.add(pkg_id)
        pkg_dir = packages_dir / pkg_id
        pkg_dir.mkdir(parents=True, exist_ok=True)

        labels_to_tool: dict[str, str] = {}
        cand_rel_paths: dict[str, str] = {}
        cand_abs_paths: dict[str, str] = {}
        cand_display_ids: dict[str, str] = {}
        cand_hashes: dict[str, str] = {}
        arm_png_hashes: dict[str, str] = {}
        label_letters = [chr(ord("A") + idx) for idx in range(len(shuffled))]

        for label, rec in zip(label_letters, shuffled):
            fname = f"candidate_{label}.png"
            dest_png = pkg_dir / fname
            png_bytes = Path(rec["contact_sheet_png"]).read_bytes()
            dest_png.write_bytes(png_bytes)
            png_sha = hashlib.sha256(png_bytes).hexdigest()
            labels_to_tool[label] = rec["tool"]
            cand_rel_paths[label] = dest_png.relative_to(public_dir).as_posix()
            cand_abs_paths[label] = str(dest_png.resolve())
            cand_display_ids[label] = _blind_candidate_id(seed, task_id, provider, label)
            cand_hashes[label] = png_sha
            arm_png_hashes[rec["tool"]] = png_sha

        pkg_ev_sha = _compute_package_evidence_sha256(arm_png_hashes)

        task_info = tasks_meta.get(task_id, {})
        safe_task_id = _scrub_blind_text(task_id)
        safe_pack = _blind_pack_label(str(task_info.get("pack", "")))
        safe_theme = _scrub_blind_text(str(task_info.get("theme", "")))
        safe_prompt = _scrub_blind_text(str(task_info.get("prompt", "")))
        safe_terms = [_scrub_blind_text(str(t)) for t in task_info.get("required_terms", [])]

        blind_entry = {
            "package_id": pkg_id,
            "task_ref": safe_task_id,
            "pack": safe_pack,
            "theme": safe_theme,
            "prompt": safe_prompt,
            "required_terms": safe_terms,
            "candidate_ids": cand_display_ids,
            "candidates": cand_rel_paths,
        }
        blind_packages.append(blind_entry)
        key_packages.append(
            {
                "package_id": pkg_id,
                "task_id": task_id,
                "pack": task_info.get("pack", ""),
                "theme": safe_theme,
                "prompt": safe_prompt,
                "required_terms": safe_terms,
                "author_provider": provider,
                "labels": labels_to_tool,
                "candidate_ids": cand_display_ids,
                "candidate_paths": cand_abs_paths,
                "candidate_hashes": cand_hashes,
                "package_evidence_sha256": pkg_ev_sha,
            }
        )

    # Sort blind packages deterministically by opaque pkg_id so ordering leaks nothing.
    blind_packages.sort(key=lambda p: p["package_id"])
    seed_hash = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]

    blind_manifest = {
        "schema": "gate2-blind-v1",
        "seed_hash": seed_hash,
        "packages": blind_packages,
        "skipped_count": len(skipped),
    }
    blind_manifest_path = public_dir / "blind_manifest.json"
    blind_manifest_json = json.dumps(blind_manifest, indent=2, allow_nan=False) + "\n"
    _assert_blind_clean(blind_manifest_json, "blind_manifest.json")
    blind_manifest_path.write_text(blind_manifest_json, encoding="utf-8")

    key_data = {
        "schema": DEFAULT_BLIND_SEED,
        "suite": manifest.get("suite"),
        "seed": seed,
        "seed_hash": seed_hash,
        "packages": sorted(key_packages, key=lambda p: p["package_id"]),
        "skipped": skipped,
    }
    key_path = private_dir / "blind_key.json"
    _atomic_write_json(key_path, key_data, mode=0o600)
    os.chmod(key_path, 0o600)

    # Emit standalone review_sheet.html (zero tool names, zero author provider names).
    sections: list[str] = []
    for pkg in blind_packages:
        cards_html: list[str] = []
        for label in sorted(pkg["candidates"].keys()):
            rel_path = pkg["candidates"][label]
            disp_id = pkg["candidate_ids"][label]
            cards_html.append(
                f'<div class="cand"><div class="lbl">{html.escape(disp_id)}</div>'
                f'<img src="{html.escape(rel_path)}" alt="{html.escape(disp_id)}" /></div>'
            )
        sections.append(
            f'<section class="pkg" data-pkg="{html.escape(pkg["package_id"])}">'
            f'<h2>{html.escape(pkg["package_id"])} · {html.escape(pkg["pack"])} · {html.escape(pkg["theme"])}</h2>'
            f'<p class="prompt">{html.escape(pkg["prompt"])}</p>'
            f'<div class="grid">{"".join(cards_html)}</div>'
            f"</section>"
        )

    sheet_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Gate 2 Blind Visual Review Sheet</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", sans-serif; margin: 24px; background: #f8fafc; color: #0f172a; }}
  h1 {{ margin: 0 0 8px; }}
  .sub {{ color: #475569; margin-bottom: 24px; }}
  .pkg {{ background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 16px; margin-bottom: 24px; }}
  .pkg h2 {{ margin: 0 0 6px; font-size: 16px; }}
  .prompt {{ color: #334155; font-size: 13px; margin: 0 0 14px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }}
  .cand {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px; background: #f8fafc; }}
  .lbl {{ font-weight: 700; font-size: 13px; margin-bottom: 8px; }}
  .cand img {{ width: 100%; height: auto; border-radius: 4px; display: block; }}
</style>
</head>
<body>
<h1>Gate 2 Blind Visual Review Sheet</h1>
<p class="sub">Packages: {len(blind_packages)} · Author and tool identities are completely scrubbed.</p>
{''.join(sections)}
</body>
</html>
"""
    _assert_blind_clean(sheet_html, "review_sheet.html")
    (public_dir / "review_sheet.html").write_text(sheet_html, encoding="utf-8")
    return blind_manifest_path, key_path


def build_gate2_judge_schema(labels: list[str]) -> dict[str, Any]:
    """Constructs a strict JSON Schema for Gate 2 blind visual rubric scoring (1.0–5.0)."""
    score_schema = {"type": "number", "minimum": 1.0, "maximum": 5.0}
    cand_schema = {
        "type": "object",
        "properties": {
            "legibility_and_contrast": dict(score_schema),
            "routing_and_spacing": dict(score_schema),
            "hierarchy_and_labels": dict(score_schema),
            "defect_free_polish": dict(score_schema),
            "overall": dict(score_schema),
            "notes": {"type": "string"},
        },
        "required": [
            "legibility_and_contrast",
            "routing_and_spacing",
            "hierarchy_and_labels",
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


def build_gate2_blind_judge_prompt(task: dict[str, Any], candidate_files: dict[str, str]) -> str:
    """Builds a scrubbed blind visual judge prompt with zero tool or author identities."""
    files_list = "\n".join(
        f"- Candidate {lbl}: `{fname}`" for lbl, fname in sorted(candidate_files.items())
    )
    safe_pack = _blind_pack_label(str(task.get("pack", "")))
    safe_theme = _scrub_blind_text(str(task.get("theme", "")))
    safe_prompt = _scrub_blind_text(str(task.get("prompt", "")))
    safe_terms = ", ".join(_scrub_blind_text(str(t)) for t in task.get("required_terms", []))
    prompt = f"""You are a blind visual design reviewer evaluating 2D technical drawings on a 1.0 to 5.0 scale.
Do NOT guess which generator or author produced any image. Grade strictly from visual evidence.

Task specification:
- Description: {safe_prompt}
- Domain: {safe_pack} | Theme: {safe_theme} | Required terms: {safe_terms}

Inspect these anonymized rendered PNG sheets in the current directory:
{files_list}

Score EACH candidate ({", ".join(sorted(candidate_files.keys()))}) on 1.0 (poor/broken) to 5.0 (publication-ready):
1. `legibility_and_contrast`: Crisp text contrast, readable scale, clear label backdrops.
2. `routing_and_spacing`: Clean connector routing, low crossings, balanced margins.
3. `hierarchy_and_labels`: Clear visual grouping, scannable hierarchy, accurate callouts.
4. `defect_free_polish`: Zero clipping, overlaps, stray floating strokes, or crowding.
5. `overall`: Holistic quality rating (1.0-5.0).
6. `notes`: Concise 1-sentence justification.

Also return `ranking` ordered best-to-worst. Respond ONLY matching the JSON schema.
"""
    _assert_blind_clean(prompt, "blind_judge_prompt")
    return prompt


def run_gate2_blind_judge(
    *,
    judge_provider: str,
    judge_model: str,
    author_provider: str,
    candidate_images: dict[str, Path],
    task: dict[str, Any],
    timeout_sec: int = 120,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Executes one strict non-author blind visual evaluation across candidate PNGs."""
    if judge_provider == author_provider:
        raise ValueError(
            f"non-author rule violation: `{judge_provider}` cannot blind-judge its own `{author_provider}` outputs"
        )

    labels = sorted(candidate_images.keys())
    if not labels:
        raise ValueError("no candidate images provided for blind judging")

    schema = build_gate2_judge_schema(labels)
    env = ensure_path_env()

    with tempfile.TemporaryDirectory(prefix="sculta_g2_judge_") as tmp:
        pkg_tmp = Path(tmp)
        local_names: dict[str, str] = {}
        ordered_imgs: list[Path] = []
        for lbl in labels:
            fname = f"candidate_{lbl}.png"
            dest = pkg_tmp / fname
            dest.write_bytes(candidate_images[lbl].read_bytes())
            local_names[lbl] = fname
            ordered_imgs.append(dest)

        prompt = build_gate2_blind_judge_prompt(task, local_names)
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
            schema_path.write_text(json.dumps(schema, indent=2, allow_nan=False) + "\n", encoding="utf-8")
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


def build_panel_manifest(
    *,
    suite_path: Path,
    subset: str = "stratified-10",
    explicit_tasks: list[str] | str | None = None,
    providers: list[str] | None = None,
    provider_models: dict[str, str] | None = None,
    tier: str = "flagship",
    effort: str | None = None,
    assets_root: Path = ASSETS_ROOT,
) -> dict[str, Any]:
    """Builds an initialized, resumable Gate 2 multi-provider agent panel manifest."""
    if tier not in PROVIDER_TIERS:
        raise ValueError(f"unsupported tier `{tier}`")
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    selected_tasks = select_tasks(suite, subset, explicit_tasks=explicit_tasks)
    provs = list(providers or PROVIDERS)
    models_map = dict(PROVIDER_TIERS[tier])
    if provider_models:
        for k, v in provider_models.items():
            if v:
                models_map[k] = v

    runs: list[dict[str, Any]] = []
    for task in selected_tasks:
        task_tools = tools_for_task(task)
        for provider in provs:
            if provider not in models_map:
                raise ValueError(f"no model configured for provider `{provider}`")
            model = models_map[provider]
            for tool in task_tools:
                run_key = f"{task['id']}__{provider}__{tool}"
                runs.append(
                    {
                        "run_key": run_key,
                        "task_id": task["id"],
                        "pack": task["pack"],
                        "category": task.get("category", task["pack"]),
                        "theme": task.get("theme", "clean-light"),
                        "provider": provider,
                        "model": model,
                        "tool": tool,
                        "prompt_hash": compute_gate2_prompt_hash(
                            task,
                            tool,
                            assets_root=assets_root,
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
                        "artifact_sha256": "",
                        "dxf_path": "",
                        "dxf_sha256": "",
                        "contact_sheet_png": "",
                        "contact_sheet_sha256": "",
                        "render_backend": "",
                        "render_fonts_hash": "",
                        "render_width": None,
                        "oracle_passed": False,
                        "svg_oracle_passed": False,
                        "dxf_oracle_passed": None if not (tool == "sculta-2d" and task["pack"] == "cad2d") else False,
                        "oracle_verdict": None,
                        "blind_scores": [],
                        "blind_details": [],
                        "degenerate": False,
                        "guardrail_errors": [],
                        "sandbox_guardrail_errors": [],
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
                "pack": t["pack"],
                "category": t.get("category", t["pack"]),
                "theme": t.get("theme", "clean-light"),
                "min_font_px": t.get("min_font_px", 9.0),
                "prompt": t["prompt"],
                "required_terms": t.get("required_terms", []),
                "oracle_opts": t.get("oracle_opts") or {},
                "dxf_checks": t.get("dxf_checks"),
                "assets": list(t.get("assets") or []),
            }
            for t in selected_tasks
        ],
        "runs": runs,
    }


def _swap_dir_subtree(staged_sub: Path, target_sub: Path) -> tuple[Path, Path | None]:
    """Moves `target_sub` aside (if present) and replaces it with `staged_sub`.

    If replacing `target_sub` fails after moving the original aside, restores the
    backup immediately before re-raising.
    """
    backup: Path | None = None
    if target_sub.exists():
        backup = target_sub.with_name(f".{target_sub.name}.bak-{os.getpid()}-{threading.get_ident()}")
        if backup.exists():
            shutil.rmtree(backup)
        os.replace(target_sub, backup)
    try:
        target_sub.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staged_sub, target_sub)
    except Exception:
        if backup is not None and backup.exists():
            if target_sub.exists():
                shutil.rmtree(target_sub)
            os.replace(backup, target_sub)
        raise
    return target_sub, backup


def reuse_baselines_from_manifest(
    target_manifest_path: Path,
    baseline_manifest_path: Path,
    *,
    tools: tuple[str, ...] = BASELINE_TOOLS,
    allow_model_mismatch: bool = False,
    target_manifest: dict[str, Any] | None = None,
    resvg_bin: Path | None = None,
    assets_root: Path = ASSETS_ROOT,
    fonts_dir: Path = DEFAULT_BUNDLED_FONTS_DIR,
) -> dict[str, Any]:
    """Atomically validates, re-renders, and copies locked baseline runs into a target panel."""
    target_manifest_path = target_manifest_path.resolve()
    baseline_manifest_path = baseline_manifest_path.resolve()
    target_dir = target_manifest_path.parent
    base_dir = baseline_manifest_path.parent

    if _is_same_dir(target_dir, base_dir):
        raise ValueError(
            f"cannot reuse baselines within the same panel directory: `{target_dir}`"
        )

    bad_tools = sorted(set(tools) - set(BASELINE_TOOLS))
    if bad_tools:
        raise ValueError(
            f"reuse_tools may only include baseline arms {list(BASELINE_TOOLS)}; rejected: {bad_tools}"
        )
    if not tools:
        raise ValueError("reuse_tools must not be empty")

    if target_manifest is None:
        target_manifest = json.loads(target_manifest_path.read_text(encoding="utf-8"))
    else:
        target_manifest = json.loads(json.dumps(target_manifest, allow_nan=False))
    base_manifest = json.loads(baseline_manifest_path.read_text(encoding="utf-8"))

    target_tasks = {t["id"]: t for t in target_manifest["tasks"]}
    base_tasks = {t["id"]: t for t in base_manifest["tasks"]}
    base_runs: dict[tuple[str, str, str], dict[str, Any]] = {}
    for br in base_manifest.get("runs", []):
        if br.get("status", "pending") != "pending":
            base_runs[(br["task_id"], br["provider"], br["tool"])] = br

    tool_set = set(tools)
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
        "degenerate",
        "guardrail_errors",
        "sandbox_guardrail_errors",
        "error",
        "effort",
        "max_budget_usd",
    )

    validated: list[dict[str, Any]] = []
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
        if rec["task_id"] not in base_tasks:
            raise ValueError(f"baseline manifest `{baseline_manifest_path}` missing task `{rec['task_id']}`")

        target_hash = compute_gate2_prompt_hash(target_task, rec["tool"], assets_root=assets_root)
        base_hash = base_rec.get("prompt_hash")
        if not isinstance(base_hash, str) or not _HEX64_RE.fullmatch(base_hash):
            raise ValueError(
                f"baseline missing or malformed prompt_hash for {key}: {base_hash!r}"
            )
        if base_hash != target_hash:
            raise ValueError(
                f"prompt/asset mismatch for {key}: target={target_hash[:12]} baseline={base_hash[:12]}"
            )

        cross_tier = False
        if rec.get("effort") != base_rec.get("effort") or rec["model"] != base_rec["model"]:
            if not allow_model_mismatch:
                raise ValueError(
                    f"model/effort mismatch for {key}: target=({rec['model']}, {rec.get('effort')}) "
                    f"baseline=({base_rec['model']}, {base_rec.get('effort')})"
                )
            cross_tier = True

        base_key = base_rec["run_key"]
        src_art_dir = base_dir / "artifacts" / base_key
        if os.path.lexists(src_art_dir):
            _validate_tree_regular_no_links(src_art_dir, f"baseline artifact dir for {key}")
            src_art_dir_resolved = src_art_dir.resolve(strict=True)
            if not src_art_dir_resolved.is_relative_to(base_dir):
                raise ValueError(f"baseline artifact dir escapes `{base_dir}` for {key}")
        else:
            src_art_dir_resolved = src_art_dir

        raw_base_art = base_rec.get("artifact_path") or ""
        src_art_file: Path | None = None
        if raw_base_art:
            cand_local = src_art_dir / Path(raw_base_art).name
            cand_raw = Path(raw_base_art)
            picked: Path | None = None
            for cand in (cand_local, cand_raw):
                if os.path.lexists(cand):
                    ok_c, reason_c = _is_safe_regular_file(cand, base_dir)
                    if not ok_c:
                        raise ValueError(
                            f"baseline artifact path unsafe for {key}: `{cand}` ({reason_c})"
                        )
                    picked = cand
                    break
            if picked is not None:
                picked_resolved = picked.resolve(strict=True)
                if not picked_resolved.is_relative_to(base_dir):
                    raise ValueError(
                        f"baseline artifact path escapes baseline dir `{base_dir}` for {key}: {picked_resolved}"
                    )
                src_art_file = picked_resolved
        if (base_rec.get("status") == "completed" or base_rec.get("oracle_passed")) and src_art_file is None:
            raise ValueError(f"baseline missing artifact file for {key}")

        src_log_dir = base_dir / "logs" / base_key
        if os.path.lexists(src_log_dir):
            _validate_tree_regular_no_links(src_log_dir, f"baseline log dir for {key}")
            src_log_dir_resolved = src_log_dir.resolve(strict=True)
            if not src_log_dir_resolved.is_relative_to(base_dir):
                raise ValueError(f"baseline log dir escapes `{base_dir}` for {key}")
        else:
            src_log_dir_resolved = src_log_dir

        validated.append(
            {
                "rec": rec,
                "base_rec": base_rec,
                "target_task": target_task,
                "target_hash": target_hash,
                "cross_tier": cross_tier,
                "src_art_dir": src_art_dir_resolved,
                "src_art_file": src_art_file,
                "src_log_dir": src_log_dir_resolved,
            }
        )

    need_render = any(item["src_art_file"] is not None for item in validated)
    resolved_resvg = resolve_gate2_tool_bins(
        resvg_bin=resvg_bin,
        require_sculta=False,
        require_d2=False,
        require_resvg=need_render,
    )["resvg_bin"]
    fonts_dir_resolved = fonts_dir.resolve()
    fonts_hash = _compute_fonts_dir_hash(fonts_dir_resolved)

    # Stage EVERYTHING in a sibling temp directory; target_dir stays untouched on any error.
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    stage_dir = target_dir.with_name(f".{target_dir.name}.reuse-{os.getpid()}-{threading.get_ident()}")
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    stage_transcripts = stage_dir / "transcripts"
    stage_artifacts = stage_dir / "artifacts"
    stage_renders = stage_dir / "renders"
    stage_logs = stage_dir / "logs"
    stage_transcripts.mkdir(parents=True, exist_ok=True)
    stage_artifacts.mkdir(parents=True, exist_ok=True)
    stage_renders.mkdir(parents=True, exist_ok=True)
    stage_logs.mkdir(parents=True, exist_ok=True)

    reused_count = 0
    try:
        for item in validated:
            rec = item["rec"]
            base_rec = item["base_rec"]
            run_key = rec["run_key"]
            dst_art_dir_stage = stage_artifacts / run_key
            if item["src_art_dir"].is_dir():
                shutil.copytree(item["src_art_dir"], dst_art_dir_stage, symlinks=True)
                _validate_tree_regular_no_links(dst_art_dir_stage, f"staged baseline artifact dir for {run_key}")

            copied_art_stage: Path | None = None
            final_art_path = ""
            if item["src_art_file"] is not None:
                copied_art_stage = dst_art_dir_stage / item["src_art_file"].name
                if not copied_art_stage.is_file():
                    dst_art_dir_stage.mkdir(parents=True, exist_ok=True)
                    _copy_file_nofollow(item["src_art_file"], copied_art_stage)
                final_art_path = str((target_dir / "artifacts" / run_key / item["src_art_file"].name).resolve())

            # Always re-render fresh from the locked baseline SVG using current resvg/fonts.
            new_sheet_path = ""
            new_sheet_sha = ""
            new_render_backend = ""
            new_render_fonts_hash = ""
            new_render_width: int | None = None
            if copied_art_stage is not None:
                dst_sheet_stage = stage_renders / f"{run_key}.png"
                render_res = render_svg_contact_sheet(
                    copied_art_stage,
                    dst_sheet_stage,
                    resvg_bin=resolved_resvg,
                    fonts_dir=fonts_dir_resolved,
                    width=DEFAULT_RESVG_WIDTH,
                )
                if not render_res.get("ok"):
                    raise RuntimeError(
                        f"failed to re-render reused baseline `{run_key}`: {render_res.get('error')}"
                    )
                new_sheet_path = str((target_dir / "renders" / f"{run_key}.png").resolve())
                new_sheet_sha = _file_sha256_or_none(dst_sheet_stage) or ""
                new_render_backend = str(render_res.get("render_backend") or "resvg")
                new_render_fonts_hash = str(render_res.get("render_fonts_hash") or fonts_hash)
                new_render_width = int(render_res.get("render_width") or DEFAULT_RESVG_WIDTH)

            if item["src_log_dir"].is_dir():
                shutil.copytree(item["src_log_dir"], stage_logs / run_key, symlinks=True)
                _validate_tree_regular_no_links(stage_logs / run_key, f"staged baseline log dir for {run_key}")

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

            oracle_ok, oracle_verdict = _grade_gate2_artifact(
                copied_art_stage,
                None,
                rec["tool"],
                item["target_task"],
                f"reused baseline artifact missing for {run_key}",
                fonts_dir=fonts_dir_resolved,
            )
            rec["oracle_passed"] = oracle_ok and not bool(rec.get("degenerate", False))
            rec["svg_oracle_passed"] = bool(oracle_verdict.get("svg_ok"))
            rec["dxf_oracle_passed"] = oracle_verdict.get("dxf_ok")
            rec["oracle_verdict"] = oracle_verdict
            rec["prompt_hash"] = item["target_hash"]
            rec["artifact_path"] = final_art_path
            rec["artifact_sha256"] = _file_sha256_or_none(copied_art_stage) or ""
            rec["dxf_sha256"] = ""
            rec["contact_sheet_png"] = new_sheet_path
            rec["contact_sheet_sha256"] = new_sheet_sha
            rec["render_backend"] = new_render_backend
            rec["render_fonts_hash"] = new_render_fonts_hash
            rec["render_width"] = new_render_width
            rec["blind_scores"] = []
            rec["blind_details"] = []
            rec["reused_from"] = str(baseline_manifest_path)

            _write_transcript(stage_transcripts, rec)
            reused_count += 1

        target_manifest["reused_baselines"] = {
            "source": str(baseline_manifest_path),
            "tools": list(tools),
            "reused_count": reused_count,
            "cross_tier": any(item["cross_tier"] for item in validated),
            "render_fonts_hash": fonts_hash,
            "render_width": DEFAULT_RESVG_WIDTH,
        }
        stage_manifest_path = stage_dir / "manifest.json"
        _atomic_write_json(stage_manifest_path, target_manifest)

        # Commit phase: swap subtrees atomically with rollback if any replace fails.
        created_target_dir = not target_dir.exists()
        target_dir.mkdir(parents=True, exist_ok=True)
        swapped: list[tuple[Path, Path | None]] = []
        old_manifest_bytes = target_manifest_path.read_bytes() if target_manifest_path.exists() else None
        try:
            for sub_name in ("artifacts", "renders", "logs", "transcripts"):
                swapped.append(_swap_dir_subtree(stage_dir / sub_name, target_dir / sub_name))
            os.replace(stage_manifest_path, target_manifest_path)
        except Exception:
            for dst_sub, bak_sub in reversed(swapped):
                if dst_sub.exists():
                    shutil.rmtree(dst_sub)
                if bak_sub is not None and bak_sub.exists():
                    os.replace(bak_sub, dst_sub)
            if old_manifest_bytes is not None:
                target_manifest_path.write_bytes(old_manifest_bytes)
            elif target_manifest_path.exists():
                target_manifest_path.unlink()
            if created_target_dir and target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            raise

        # Clean backups and stale blind results ONLY after commit succeeded.
        for _, bak_sub in swapped:
            if bak_sub is not None and bak_sub.exists():
                shutil.rmtree(bak_sub, ignore_errors=True)
        for stale in (
            target_dir / "blind" / "private" / "blind_results.json",
            target_dir / "blind" / "blind_results.json",
        ):
            if stale.is_file():
                stale.unlink()
    finally:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)

    return {
        "source": str(baseline_manifest_path),
        "tools": list(tools),
        "reused_count": reused_count,
        "pending_count": pending_count,
        "render_fonts_hash": fonts_hash,
        "render_width": DEFAULT_RESVG_WIDTH,
    }


def _execute_one_panel_entry(
    rec: dict[str, Any],
    *,
    task: dict[str, Any],
    panel_dir: Path,
    manifest_path: Path,
    manifest: dict[str, Any],
    transcripts_dir: Path,
    artifacts_root: Path,
    renders_root: Path,
    logs_root: Path,
    assets_root: Path,
    work_root: Path,
    fonts_dir: Path,
    bins: dict[str, str],
    timeout_sec: int,
    codex_sandbox: str,
    effort: str | None,
    max_budget_usd: float | None,
    dry_run: bool,
    keep_sandbox: bool,
    live_arms: _LiveArms,
    lock: threading.Lock,
) -> dict[str, Any] | None:
    run_key = rec["run_key"]
    live_model = rec["model"]
    if rec.get("cross_tier_baseline") and rec["provider"] in manifest.get("provider_models", {}):
        live_model = manifest["provider_models"][rec["provider"]]

    work_root.mkdir(parents=True, exist_ok=True)
    safe_prefix = re.sub(r"[^A-Za-z0-9_.-]+", "_", run_key)[:48]
    run_dir = Path(tempfile.mkdtemp(prefix=f"g2_{safe_prefix}_", dir=str(work_root))).resolve()
    sandbox = run_dir / "work"
    runtime_dir = run_dir / "runtime"
    sandbox.mkdir(parents=True, exist_ok=True)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    asset_names = stage_task_assets(task, sandbox, assets_root=assets_root)
    staged_bins = _stage_run_runtime(runtime_dir, rec["tool"], bins, fonts_dir, dry_run=dry_run)

    denied_paths = [ROOT.parent, panel_dir, work_root, assets_root.parent]
    meta_dir = logs_root / run_key
    try:
        exec_res = execute_gate2_provider_run(
            provider=rec["provider"],
            model=live_model,
            tool=rec["tool"],
            task=task,
            workdir=sandbox,
            meta_dir=meta_dir,
            bins=staged_bins,
            asset_names=asset_names,
            runtime_dir=runtime_dir,
            fonts_dir=fonts_dir,
            denied_paths=denied_paths,
            timeout_sec=timeout_sec,
            codex_sandbox=codex_sandbox,
            effort=effort,
            max_budget_usd=max_budget_usd,
            live_arms=live_arms,
            dry_run=dry_run,
        )
    except Exception:
        if run_dir.exists() and not keep_sandbox:
            shutil.rmtree(run_dir, ignore_errors=True)
        raise

    if dry_run:
        if run_dir.exists() and not keep_sandbox:
            shutil.rmtree(run_dir, ignore_errors=True)
        return {
            "run_key": run_key,
            "staged_assets": asset_names,
            "command": exec_res["command"],
        }

    parsed = exec_res["parsed"]
    saved_dir = artifacts_root / run_key
    copy_violations = _dedupe_str_list(_copy_sandbox_outputs(sandbox, saved_dir))
    sg_path = meta_dir / "sandbox_guardrails.json"
    if copy_violations:
        _atomic_write_json(sg_path, copy_violations)
    elif sg_path.exists():
        sg_path.unlink()
    saved_svg, saved_dxf = _find_deliverables(saved_dir, rec["tool"], task["pack"])

    oracle_ok, oracle_verdict = _grade_gate2_artifact(
        saved_svg,
        saved_dxf,
        rec["tool"],
        task,
        f"agent produced no SVG artifact (rc={exec_res['exit_code']})",
        fonts_dir=fonts_dir,
    )
    if saved_svg is None:
        render_res: dict[str, Any] = {
            "ok": False,
            "png_path": "",
            "render_backend": "",
            "render_fonts_hash": "",
            "render_width": None,
        }
    else:
        render_out = renders_root / f"{run_key}.png"
        try:
            render_res = render_svg_contact_sheet(
                saved_svg,
                render_out,
                resvg_bin=bins["resvg_bin"],
                fonts_dir=fonts_dir,
                width=DEFAULT_RESVG_WIDTH,
            )
        except Exception as exc:  # noqa: BLE001
            render_res = {
                "ok": False,
                "png_path": "",
                "render_backend": "",
                "render_fonts_hash": "",
                "render_width": None,
                "error": str(exc),
            }

    if run_dir.exists() and not keep_sandbox:
        shutil.rmtree(run_dir, ignore_errors=True)

    guardrails = _dedupe_str_list(list(parsed.get("guardrail_errors") or []) + copy_violations)
    degenerate = bool(guardrails)
    if exec_res.get("timed_out"):
        run_status = "error"
        err_msg = f"timeout after {timeout_sec}s"
    elif saved_svg is None or (exec_res["exit_code"] != 0 and parsed.get("is_error")):
        run_status = "failed"
        err_msg = f"exit={exec_res['exit_code']}"
    else:
        run_status = "completed"
        err_msg = None

    png_path_str = str(render_res.get("png_path") or "")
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
        "artifact_path": str(saved_svg.resolve()) if saved_svg else "",
        "artifact_sha256": _file_sha256_or_none(saved_svg) or "",
        "dxf_path": str(saved_dxf.resolve()) if saved_dxf else "",
        "dxf_sha256": _file_sha256_or_none(saved_dxf) or "",
        "contact_sheet_png": png_path_str,
        "contact_sheet_sha256": (
            _file_sha256_or_none(Path(png_path_str)) if (render_res.get("ok") and png_path_str) else ""
        ),
        "render_backend": str(render_res.get("render_backend") or ""),
        "render_fonts_hash": str(render_res.get("render_fonts_hash") or ""),
        "render_width": render_res.get("render_width"),
        "oracle_passed": oracle_ok and not degenerate,
        "svg_oracle_passed": bool(oracle_verdict.get("svg_ok")),
        "dxf_oracle_passed": oracle_verdict.get("dxf_ok"),
        "oracle_verdict": oracle_verdict,
        "degenerate": degenerate,
        "guardrail_errors": guardrails,
        "sandbox_guardrail_errors": list(copy_violations),
        "error": err_msg,
        "effort": effort,
        "max_budget_usd": max_budget_usd if rec["provider"] == "claude" else None,
        "prompt_hash": compute_gate2_prompt_hash(task, rec["tool"], assets_root=assets_root),
    }

    with lock:
        if live_arms.stop_event.is_set():
            raise concurrent.futures.CancelledError()
        rec.pop("reused_from", None)
        rec.pop("reused_baseline_model", None)
        rec.pop("cross_tier_baseline", None)
        rec.update(updates)
        # Whole-comparison blind invalidation whenever any arm in (task_id, provider) is executed.
        _invalidate_comparison_blind_scores(
            manifest,
            rec["task_id"],
            rec["provider"],
            transcripts_dir,
            blind_results_path=panel_dir / "blind" / "private" / "blind_results.json",
            blind_key_path=panel_dir / "blind" / "private" / "blind_key.json",
            judge_provider=None,
        )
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
    work_root: Path | None = None,
    codex_sandbox: str = "bypass",
    sculta_bin: Path | None = None,
    d2_bin: Path | None = None,
    resvg_bin: Path | None = None,
    fonts_dir: Path | None = None,
    assets_root: Path = ASSETS_ROOT,
    effort: str | None = None,
    max_budget_usd: float | None = None,
    parallel_providers: bool = False,
    rerun_failed: bool = False,
    force: bool = False,
    dry_run: bool = False,
    keep_sandbox: bool = False,
) -> dict[str, Any]:
    """Executes filtered pending/retry Gate 2 panel entries in isolated sandboxes."""
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if effort is None:
        effort = manifest.get("effort")
    panel_dir = manifest_path.parent
    transcripts_dir = panel_dir / "transcripts"
    artifacts_root = panel_dir / "artifacts"
    renders_root = panel_dir / "renders"
    logs_root = panel_dir / "logs"
    resolved_work_root = (work_root or _default_session_work_root(manifest_path)).resolve()
    resolved_fonts_dir = (fonts_dir or DEFAULT_BUNDLED_FONTS_DIR).resolve()

    if providers:
        bad_provs = sorted(set(providers) - set(PROVIDERS))
        if bad_provs:
            raise ValueError(f"unsupported provider(s) in --provider: {bad_provs} (valid: {list(PROVIDERS)})")
    if tools:
        bad_tools = sorted(set(tools) - set(TOOLS))
        if bad_tools:
            raise ValueError(f"unsupported tool(s) in --tool: {bad_tools} (valid: {list(TOOLS)})")

    tasks_by_id = {t["id"]: t for t in manifest["tasks"]}
    prov_filter = set(providers) if providers else None
    task_filter = set(_parse_task_id_list(tasks) or []) if tasks else None
    tool_filter = set(tools) if tools else None

    if task_filter:
        unknown = sorted(task_filter - set(tasks_by_id))
        if unknown:
            raise ValueError(f"unknown task id(s) in --task: {unknown}")

    runnable: list[dict[str, Any]] = []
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

    need_sculta = any(r["tool"] == "sculta-2d" for r in runnable)
    need_d2 = any(r["tool"] == "d2" for r in runnable)
    bins = resolve_gate2_tool_bins(
        sculta_bin=sculta_bin,
        d2_bin=d2_bin,
        resvg_bin=resvg_bin,
        require_sculta=need_sculta,
        require_d2=need_d2,
        require_resvg=bool(runnable),
        dry_run=dry_run,
    )

    executed = 0
    dry_commands: list[dict[str, Any]] = []
    lock = threading.Lock()
    live_arms = _LiveArms()
    common_kwargs = {
        "live_arms": live_arms,
        "panel_dir": panel_dir,
        "manifest_path": manifest_path,
        "manifest": manifest,
        "transcripts_dir": transcripts_dir,
        "artifacts_root": artifacts_root,
        "renders_root": renders_root,
        "logs_root": logs_root,
        "assets_root": assets_root,
        "work_root": resolved_work_root,
        "fonts_dir": resolved_fonts_dir,
        "bins": bins,
        "timeout_sec": timeout_sec,
        "codex_sandbox": codex_sandbox,
        "effort": effort,
        "max_budget_usd": max_budget_usd,
        "dry_run": dry_run,
        "keep_sandbox": keep_sandbox,
        "lock": lock,
    }

    def _run_group(entries: list[dict[str, Any]]) -> int:
        count = 0
        for entry in entries:
            if live_arms.stop_event.is_set():
                break
            result = _execute_one_panel_entry(entry, task=tasks_by_id[entry["task_id"]], **common_kwargs)
            if dry_run and result is not None:
                dry_commands.append(result)
            else:
                count += 1
        return count

    if dry_run or not runnable:
        executed = _run_group(runnable)
    else:
        # Keep even sequential Popen calls off the signal-handling thread.
        # A signal between Popen and registration must never orphan a CLI.
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for rec in runnable:
            groups[rec["provider"] if parallel_providers else "all"].append(rec)

        def _terminate(signum: int, _frame: Any) -> None:
            # Unwind into the same cancellation path as Ctrl-C.
            raise SystemExit(128 + signum)

        previous = {}
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=len(groups))
        try:
            if threading.current_thread() is threading.main_thread():
                for sig in (signal.SIGTERM, signal.SIGHUP):
                    previous[sig] = signal.signal(sig, _terminate)
            futures = [pool.submit(_run_group, entries) for entries in groups.values()]
            for future in concurrent.futures.as_completed(futures):
                executed += future.result()
        except BaseException:
            # Includes KeyboardInterrupt, SystemExit and failed sibling arms.
            live_arms.cancel()
            raise
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)
            pool.shutdown(wait=True, cancel_futures=True)

    return {
        "manifest_path": str(manifest_path),
        "executed": executed,
        "skipped": skipped,
        "dry_run": dry_run,
        "dry_commands": dry_commands,
    }


def _file_sha256_or_none(path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        st = os.lstat(path)
    except OSError:
        return None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return None
    return hashlib.sha256(path.read_bytes()).hexdigest()


def reparse_panel_entries(
    manifest_path: Path,
    *,
    resvg_bin: Path | None = None,
    fonts_dir: Path = DEFAULT_BUNDLED_FONTS_DIR,
) -> dict[str, Any]:
    """Offline re-parses saved logs and re-grades saved artifacts without calling LLMs."""
    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    panel_dir = manifest_path.parent
    logs_root = panel_dir / "logs"
    artifacts_root = panel_dir / "artifacts"
    renders_root = panel_dir / "renders"
    transcripts_dir = panel_dir / "transcripts"
    blind_results_path = panel_dir / "blind" / "private" / "blind_results.json"
    blind_key_path = panel_dir / "blind" / "private" / "blind_key.json"
    tasks_by_id = {t["id"]: t for t in manifest["tasks"]}
    fonts_dir_resolved = fonts_dir.resolve()
    resolved_resvg: str | None = None

    def _clear_render_fields(target_rec: dict[str, Any]) -> None:
        target_rec["contact_sheet_png"] = ""
        target_rec["contact_sheet_sha256"] = ""
        target_rec["render_backend"] = ""
        target_rec["render_fonts_hash"] = ""
        target_rec["render_width"] = None

    reparsed = 0
    rerendered = 0
    skipped_pending = 0
    for rec in manifest["runs"]:
        run_key = rec["run_key"]
        task = tasks_by_id[rec["task_id"]]
        log_path = logs_root / run_key / "stdout.jsonl"
        art_dir = artifacts_root / run_key

        sandbox_violations: list[str] = []
        raw_rec_sg = rec.get("sandbox_guardrail_errors")
        if isinstance(raw_rec_sg, list) and all(isinstance(x, str) for x in raw_rec_sg):
            sandbox_violations.extend(raw_rec_sg)
        elif "sandbox_guardrail_errors" in rec:
            sandbox_violations.append("rejected malformed manifest sandbox_guardrail_errors")

        # Leave genuinely untouched pending entries alone. A guardrail log is
        # evidence too, even if the provider never produced stdout or artifacts.
        sg_path = logs_root / run_key / "sandbox_guardrails.json"
        if (
            rec.get("status", "pending") == "pending"
            and not sandbox_violations
            and not log_path.is_file()
            and not os.path.lexists(art_dir)
            and not os.path.lexists(sg_path)
        ):
            skipped_pending += 1
            continue

        stored_art_sha = str(rec.get("artifact_sha256") or "")
        stored_dxf_sha = str(rec.get("dxf_sha256") or "")
        stored_png_sha = str(rec.get("contact_sheet_sha256") or "")

        if os.path.lexists(sg_path):
            try:
                if not stat.S_ISREG(sg_path.lstat().st_mode):
                    raise ValueError("not a regular file")
                sg_payload = json.loads(sg_path.read_text(encoding="utf-8"))
                if not isinstance(sg_payload, list) or not all(isinstance(x, str) for x in sg_payload):
                    raise ValueError("expected a list of strings")
            except (OSError, ValueError, RecursionError):
                sandbox_violations.append("rejected malformed sandbox_guardrails.json")
            else:
                sandbox_violations.extend(sg_payload)
        sandbox_violations.extend(_scan_dir_link_violations(art_dir, label="artifacts"))
        sandbox_violations = _dedupe_str_list(sandbox_violations)

        if log_path.is_file():
            stdout = log_path.read_text(encoding="utf-8", errors="replace")
            parsed = parse_gate2_provider_output(rec["provider"], stdout, rec["tool"], model=rec["model"])
            log_guardrails = list(parsed.get("guardrail_errors") or [])
            merged_guardrails = _dedupe_str_list(log_guardrails + sandbox_violations)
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
                    "degenerate": bool(merged_guardrails),
                    "guardrail_errors": merged_guardrails,
                    "sandbox_guardrail_errors": sandbox_violations,
                }
            )
            reparsed += 1
        elif sandbox_violations or isinstance(raw_rec_sg, list):
            existing_guardrails = (
                list(rec.get("guardrail_errors") or [])
                if isinstance(rec.get("guardrail_errors"), list)
                else []
            )
            merged_guardrails = _dedupe_str_list(existing_guardrails + sandbox_violations)
            rec["sandbox_guardrail_errors"] = sandbox_violations
            rec["guardrail_errors"] = merged_guardrails
            rec["degenerate"] = bool(merged_guardrails)

        art_raw = rec.get("artifact_path") or ""
        svg_path = Path(art_raw) if art_raw else None
        dxf_raw = rec.get("dxf_path") or ""
        dxf_path = Path(dxf_raw) if dxf_raw else None
        if svg_path is not None and (not os.path.lexists(svg_path) or stat.S_ISLNK(os.lstat(svg_path).st_mode)):
            svg_path = None
        if dxf_path is not None and (not os.path.lexists(dxf_path) or stat.S_ISLNK(os.lstat(dxf_path).st_mode)):
            dxf_path = None
        if art_dir.is_dir():
            found_svg, found_dxf = _find_deliverables(art_dir, rec["tool"], task["pack"])
            if svg_path is None and found_svg is not None:
                svg_path = found_svg
                rec["artifact_path"] = str(svg_path.resolve())
            if dxf_path is None and found_dxf is not None:
                dxf_path = found_dxf
                rec["dxf_path"] = str(dxf_path.resolve())

        curr_art_sha = _file_sha256_or_none(svg_path) or ""
        curr_dxf_sha = _file_sha256_or_none(dxf_path) or ""
        png_raw = rec.get("contact_sheet_png") or ""
        curr_png_sha = (_file_sha256_or_none(Path(png_raw)) or "") if png_raw else ""

        art_changed = curr_art_sha != stored_art_sha
        dxf_changed = curr_dxf_sha != stored_dxf_sha
        png_changed = (not curr_png_sha) or (curr_png_sha != stored_png_sha)
        evidence_changed = art_changed or dxf_changed or png_changed or not curr_art_sha

        oracle_ok, oracle_verdict = _grade_gate2_artifact(
            svg_path,
            dxf_path,
            rec["tool"],
            task,
            f"artifact missing for `{run_key}`",
            fonts_dir=fonts_dir_resolved,
        )
        rec["oracle_verdict"] = oracle_verdict
        rec["svg_oracle_passed"] = bool(oracle_verdict.get("svg_ok"))
        rec["dxf_oracle_passed"] = oracle_verdict.get("dxf_ok")
        rec["oracle_passed"] = oracle_ok and not bool(rec.get("degenerate", False))
        rec["artifact_sha256"] = curr_art_sha
        rec["dxf_sha256"] = curr_dxf_sha

        if evidence_changed:
            if svg_path is not None and svg_path.is_file():
                if resolved_resvg is None:
                    resolved_resvg = resolve_gate2_tool_bins(
                        resvg_bin=resvg_bin,
                        require_sculta=False,
                        require_d2=False,
                        require_resvg=True,
                    )["resvg_bin"]
                render_out = renders_root / f"{run_key}.png"
                try:
                    render_res = render_svg_contact_sheet(
                        svg_path,
                        render_out,
                        resvg_bin=resolved_resvg,
                        fonts_dir=fonts_dir_resolved,
                        width=DEFAULT_RESVG_WIDTH,
                    )
                except Exception:  # noqa: BLE001
                    render_res = {"ok": False}
                if render_res.get("ok"):
                    new_png_p = Path(str(render_res["png_path"]))
                    rec["contact_sheet_png"] = str(new_png_p.resolve())
                    rec["contact_sheet_sha256"] = _file_sha256_or_none(new_png_p) or ""
                    rec["render_backend"] = str(render_res.get("render_backend") or "resvg")
                    rec["render_fonts_hash"] = str(render_res.get("render_fonts_hash") or "")
                    rec["render_width"] = int(render_res.get("render_width") or DEFAULT_RESVG_WIDTH)
                    rerendered += 1
                else:
                    _clear_render_fields(rec)
            else:
                _clear_render_fields(rec)

            _invalidate_comparison_blind_scores(
                manifest,
                rec["task_id"],
                rec["provider"],
                transcripts_dir,
                blind_results_path=blind_results_path,
                blind_key_path=blind_key_path,
                judge_provider=None,
            )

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
        "rerendered_sheets": rerendered,
        "skipped_pending": skipped_pending,
        "by_tool": oracle_summary,
    }


def _detail_overall(detail: dict[str, Any]) -> float | None:
    try:
        if "overall" in detail and detail["overall"] is not None:
            return _validate_blind_score(detail["overall"], "overall", "blind_details")
        val = detail.get("score")
        if isinstance(val, dict) and val.get("overall") is not None:
            return _validate_blind_score(val["overall"], "overall", "blind_details")
        if val is not None:
            return _validate_blind_score(val, "score", "blind_details")
    except (TypeError, ValueError):
        return None
    return None


def _invalidate_comparison_blind_scores(
    manifest: dict[str, Any],
    task_id: str,
    author_provider: str,
    transcripts_dir: Path,
    *,
    blind_results_path: Path | None = None,
    blind_key_path: Path | None = None,
    judge_provider: str | None = None,
    pkg_id: str | None = None,
) -> int:
    """Purges blind scores across ALL arms of `(task_id, author_provider)` consistently."""
    affected = 0
    for rec in manifest.get("runs", []):
        if rec.get("task_id") != task_id or rec.get("provider") != author_provider:
            continue
        changed = False
        if judge_provider is None:
            if rec.get("blind_details") or rec.get("blind_scores"):
                rec["blind_details"] = []
                rec["blind_scores"] = []
                changed = True
        else:
            old_details = list(rec.get("blind_details") or [])
            new_details = [d for d in old_details if d.get("judge_provider") != judge_provider]
            old_scores = list(rec.get("blind_scores") or [])
            new_scores = [s for d in new_details if (s := _detail_overall(d)) is not None]
            if len(new_details) != len(old_details) or new_scores != old_scores:
                rec["blind_details"] = new_details
                rec["blind_scores"] = new_scores
                changed = True
        if changed:
            affected += 1
            rk = rec.get("run_key")
            if rk and (transcripts_dir / f"{rk}.json").is_file():
                _write_transcript(transcripts_dir, rec)

    if blind_results_path is not None and blind_results_path.is_file():
        matching_pkg_ids: set[str] = set()
        if pkg_id is not None:
            matching_pkg_ids.add(pkg_id)
        if blind_key_path is not None and blind_key_path.is_file():
            try:
                kd = json.loads(blind_key_path.read_text(encoding="utf-8"))
                for kp in kd.get("packages") or []:
                    if kp.get("task_id") == task_id and kp.get("author_provider") == author_provider:
                        matching_pkg_ids.add(str(kp["package_id"]))
            except (OSError, json.JSONDecodeError, KeyError, TypeError):
                pass
        try:
            br = json.loads(blind_results_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            br = None
        if isinstance(br, dict) and isinstance(br.get("packages"), dict):
            pkgs = br["packages"]
            br_changed = False
            for pid, pentry in list(pkgs.items()):
                if not isinstance(pentry, dict):
                    continue
                is_match = (
                    pid in matching_pkg_ids
                    or (pentry.get("task_id") == task_id and pentry.get("author_provider") == author_provider)
                )
                if not is_match:
                    continue
                if judge_provider is None:
                    del pkgs[pid]
                    br_changed = True
                elif isinstance(pentry.get("judges"), dict) and judge_provider in pentry["judges"]:
                    del pentry["judges"][judge_provider]
                    br_changed = True
            if br_changed:
                _atomic_write_json(blind_results_path, br, mode=0o600)
    return affected


def _sync_blind_verdict(
    pkg: dict[str, Any],
    j_prov: str,
    j_model: str,
    verdict: dict[str, Any],
    run_by_key: dict[str, dict[str, Any]],
    transcripts_dir: Path,
    *,
    payload_sha256: str = "",
    package_evidence_sha256: str = "",
    prompt_sha256: str = "",
) -> None:
    validated = _validate_judge_verdict(verdict, list(pkg["labels"].keys()))
    cands = validated["candidates"]
    for lbl, tool in pkg["labels"].items():
        cscore = cands[lbl]
        rk = f"{pkg['task_id']}__{pkg['author_provider']}__{tool}"
        rec = run_by_key.get(rk)
        if rec is None:
            continue
        rec["blind_details"] = [
            d for d in rec.get("blind_details", []) if d.get("judge_provider") != j_prov
        ]
        detail_entry: dict[str, Any] = {
            "judge_provider": j_prov,
            "judge_model": j_model,
            "label": lbl,
            **cscore,
        }
        if payload_sha256:
            detail_entry["payload_sha256"] = payload_sha256
        if package_evidence_sha256:
            detail_entry["package_evidence_sha256"] = package_evidence_sha256
        if prompt_sha256:
            detail_entry["prompt_sha256"] = prompt_sha256
        rec["blind_details"].append(detail_entry)
        scores = [_detail_overall(d) for d in rec["blind_details"]]
        rec["blind_scores"] = [s for s in scores if s is not None]
        if (transcripts_dir / f"{rk}.json").is_file():
            _write_transcript(transcripts_dir, rec)


def _compute_blind_payload_sha256(
    *,
    judge_model: str,
    labels: dict[str, str],
    cand_hashes: dict[str, str],
    prompt_text: str,
) -> str:
    payload = {
        "judge_model": judge_model,
        "labels": dict(sorted(labels.items())),
        "candidate_hashes": dict(sorted(cand_hashes.items())),
        "prompt_sha256": hashlib.sha256(prompt_text.encode("utf-8")).hexdigest(),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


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
    seed: str = DEFAULT_BLIND_SEED,
    force: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Builds scrubbed blind review packages and runs non-author vision judges with SHA-256 cache."""
    if judges_per_package is not None and judges_per_package < 1:
        raise ValueError("judges_per_package must be >= 1")
    if tier is not None and tier not in JUDGE_TIERS:
        raise ValueError(f"unsupported judge tier `{tier}`")

    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    panel_dir = manifest_path.parent
    blind_dir = panel_dir / "blind"
    public_dir = blind_dir / "public"
    private_dir = blind_dir / "private"
    transcripts_dir = panel_dir / "transcripts"
    blind_manifest_path, key_path = build_gate2_blind_packages(manifest, blind_dir, seed=seed)
    key_data = json.loads(key_path.read_text(encoding="utf-8"))
    run_by_key = {r["run_key"]: r for r in manifest["runs"]}

    if apply_scores_path is not None:
        ext_scores = json.loads(apply_scores_path.read_text(encoding="utf-8"))
        if not isinstance(ext_scores, dict):
            raise ValueError("apply-scores JSON root must be an object mapping package_id -> label scores")
        pkg_by_id = {pkg["package_id"]: pkg for pkg in key_data["packages"]}
        unknown_pkgs = sorted(set(ext_scores.keys()) - set(pkg_by_id.keys()))
        if unknown_pkgs:
            raise ValueError(f"apply-scores contains unknown package_id(s): {unknown_pkgs}")

        # Validate the ENTIRE score file before mutating any run/transcript/manifest.
        validated_apply: list[tuple[dict[str, Any], dict[str, tuple[float, Any]]]] = []
        for pkg_id, pkg_entry in ext_scores.items():
            pkg = pkg_by_id[pkg_id]
            if not isinstance(pkg_entry, dict):
                raise ValueError(f"apply-scores entry for `{pkg_id}` must be an object")
            expected_labels = set(pkg["labels"].keys())
            got_labels = set(pkg_entry.keys())
            if got_labels != expected_labels:
                raise ValueError(
                    f"apply-scores label coverage mismatch for `{pkg_id}`: "
                    f"expected={sorted(expected_labels)} got={sorted(got_labels)}"
                )
            parsed_labels: dict[str, tuple[float, Any]] = {}
            for lbl in sorted(expected_labels):
                val = pkg_entry[lbl]
                if isinstance(val, dict):
                    if "overall" not in val:
                        raise ValueError(f"apply-scores `{pkg_id}.{lbl}` missing `overall`")
                    overall = _validate_blind_score(val["overall"], "overall", f"{pkg_id}.{lbl}")
                    for rf in RUBRIC_FIELDS:
                        if rf in val:
                            _validate_blind_score(val[rf], rf, f"{pkg_id}.{lbl}")
                else:
                    overall = _validate_blind_score(val, "overall", f"{pkg_id}.{lbl}")
                parsed_labels[lbl] = (overall, val)
            validated_apply.append((pkg, parsed_labels))

        applied = 0
        for pkg, parsed_labels in validated_apply:
            for label, tool in pkg["labels"].items():
                overall, val = parsed_labels[label]
                rk = f"{pkg['task_id']}__{pkg['author_provider']}__{tool}"
                rec = run_by_key.get(rk)
                if rec is None:
                    continue
                # Replace (not append) `"human"` details so repeated imports are idempotent.
                details = [d for d in rec.get("blind_details", []) if d.get("judge_provider") != "human"]
                details.append(
                    {
                        "judge_provider": "human",
                        "label": label,
                        "overall": overall,
                        "score": val,
                        "package_evidence_sha256": str(pkg.get("package_evidence_sha256") or ""),
                    }
                )
                rec["blind_details"] = details
                rec["blind_scores"] = [
                    s for d in details if (s := _detail_overall(d)) is not None
                ]
                applied += 1
                tpath = transcripts_dir / f"{rk}.json"
                if tpath.is_file():
                    _write_transcript(transcripts_dir, rec)
        _atomic_write_json(manifest_path, manifest)
        return {
            "public_bundle_dir": str(public_dir),
            "blind_manifest": str(blind_manifest_path),
            "review_sheet": str(public_dir / "review_sheet.html"),
            "private_key": str(key_path),
            "blind_key": str(key_path),
            "applied_human_scores": applied,
        }

    if judge_mode == "export-only":
        return {
            "judge_mode": "export-only",
            "public_bundle_dir": str(public_dir),
            "blind_manifest": str(blind_manifest_path),
            "review_sheet": str(public_dir / "review_sheet.html"),
            "private_key": str(key_path),
            "blind_key": str(key_path),
            "packages": len(key_data["packages"]),
            "skipped": len(key_data["skipped"]),
        }

    judge_pool = list(judges or manifest.get("providers") or PROVIDERS)
    bad_judges = sorted(set(judge_pool) - set(PROVIDERS))
    if bad_judges:
        raise ValueError(f"unsupported judge provider(s): {bad_judges} (valid: {list(PROVIDERS)})")
    if tier is not None:
        models_map = dict(JUDGE_TIERS[tier])
    else:
        models_map = dict(DEFAULT_JUDGE_MODELS)
        models_map.update(manifest.get("provider_models") or {})
    if judge_models:
        models_map.update(judge_models)

    prov_filter = set(providers) if providers else None
    task_filter = set(_parse_task_id_list(tasks) or []) if tasks else None
    results_path = private_dir / "blind_results.json"
    existing_results: dict[str, Any] = (
        json.loads(results_path.read_text(encoding="utf-8"))
        if results_path.is_file()
        else {"packages": {}}
    )
    if not isinstance(existing_results, dict) or not isinstance(existing_results.get("packages"), dict):
        existing_results = {"packages": {}}

    # Purge blind scores on any run whose (task_id, provider) no longer qualifies for a package.
    eligible_pairs = {(pkg["task_id"], pkg["author_provider"]) for pkg in key_data["packages"]}
    seen_purged_pairs: set[tuple[str, str]] = set()
    if not dry_run:
        for rec in manifest.get("runs", []):
            pair = (rec["task_id"], rec["provider"])
            if pair not in eligible_pairs and pair not in seen_purged_pairs:
                seen_purged_pairs.add(pair)
                _invalidate_comparison_blind_scores(
                    manifest,
                    pair[0],
                    pair[1],
                    transcripts_dir,
                    blind_results_path=results_path,
                    blind_key_path=key_path,
                    judge_provider=None,
                )

    task_order = {t["id"]: idx for idx, t in enumerate(manifest.get("tasks", []))}
    prov_order = {p: idx for idx, p in enumerate(judge_pool)}
    jobs: list[tuple[dict[str, Any], str, str, dict[str, Path], dict[str, str], str, str, str]] = []
    cache_hits = 0

    for pkg in key_data["packages"]:
        if prov_filter and pkg["author_provider"] not in prov_filter:
            continue
        if task_filter and pkg["task_id"] not in task_filter:
            continue

        pkg_id = pkg["package_id"]
        pkg_ev_sha = str(pkg.get("package_evidence_sha256") or "")
        pkg_res = existing_results["packages"].setdefault(
            pkg_id,
            {"task_id": pkg["task_id"], "author_provider": pkg["author_provider"], "judges": {}},
        )
        if not isinstance(pkg_res, dict):
            pkg_res = {"task_id": pkg["task_id"], "author_provider": pkg["author_provider"], "judges": {}}
            existing_results["packages"][pkg_id] = pkg_res
        pkg_res["task_id"] = pkg["task_id"]
        if not isinstance(pkg_res.get("judges"), dict):
            pkg_res["judges"] = {}

        cand_imgs = {lbl: Path(p) for lbl, p in pkg["candidate_paths"].items()}
        expected_labels = sorted(pkg["labels"].keys())
        cand_hashes = {
            lbl: hashlib.sha256(p.read_bytes()).hexdigest()
            for lbl, p in sorted(cand_imgs.items())
            if p.is_file()
        }
        eligible_judges = [j for j in judge_pool if j != pkg["author_provider"]]
        if not eligible_judges:
            raise ValueError(
                f"non-author rule violation: no eligible judge outside author `{pkg['author_provider']}` "
                f"(judges={judge_pool})"
            )
        if judges_per_package is not None:
            rot = (
                task_order.get(pkg["task_id"], 0) + prov_order.get(pkg["author_provider"], 0)
            ) % len(eligible_judges)
            rotated = eligible_judges[rot:] + eligible_judges[:rot]
            eligible_judges = rotated[:judges_per_package]

        local_names = {lbl: f"candidate_{lbl}.png" for lbl in sorted(cand_imgs)}
        prompt_text = build_gate2_blind_judge_prompt(pkg, local_names)
        prompt_sha = hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()

        # Whole-comparison stale-evidence invalidation BEFORE checking cache or dispatching:
        # if ANY stored blind_details entry OR blind_results judge record (including judges
        # outside `--judges`) mismatches the current package_evidence_sha256 or prompt_sha256,
        # purge ALL judges across ALL arms of `(task_id, author_provider)`.
        evidence_stale = False
        for rec in manifest.get("runs", []):
            if rec.get("task_id") != pkg["task_id"] or rec.get("provider") != pkg["author_provider"]:
                continue
            for d in rec.get("blind_details") or []:
                if not isinstance(d, dict):
                    evidence_stale = True
                    break
                if d.get("package_evidence_sha256") != pkg_ev_sha:
                    evidence_stale = True
                    break
                d_prompt = d.get("prompt_sha256")
                if d_prompt is not None and d_prompt != prompt_sha:
                    evidence_stale = True
                    break
            if evidence_stale:
                break
        if not evidence_stale:
            for _jp, jrec in pkg_res["judges"].items():
                if not isinstance(jrec, dict):
                    evidence_stale = True
                    break
                if jrec.get("package_evidence_sha256") != pkg_ev_sha:
                    evidence_stale = True
                    break
                j_prompt = jrec.get("prompt_sha256")
                if j_prompt is not None and j_prompt != prompt_sha:
                    evidence_stale = True
                    break
                if jrec.get("candidate_hashes") != cand_hashes:
                    evidence_stale = True
                    break

        if (force or evidence_stale) and not dry_run:
            pkg_res["judges"] = {}
            _invalidate_comparison_blind_scores(
                manifest,
                pkg["task_id"],
                pkg["author_provider"],
                transcripts_dir,
                blind_results_path=None,
                judge_provider=None,
            )

        for j_prov in eligible_judges:
            j_model = models_map[j_prov]
            payload_sha = _compute_blind_payload_sha256(
                judge_model=j_model,
                labels=pkg["labels"],
                cand_hashes=cand_hashes,
                prompt_text=prompt_text,
            )
            if not force and not evidence_stale and not dry_run and j_prov in pkg_res["judges"]:
                cached = pkg_res["judges"][j_prov]
                cached_sha = cached.get("payload_sha256") if isinstance(cached, dict) else None
                is_cache_hit = False
                if (
                    isinstance(cached, dict)
                    and isinstance(cached_sha, str)
                    and _HEX64_RE.fullmatch(cached_sha) is not None
                    and cached_sha == payload_sha
                    and cached.get("package_evidence_sha256") == pkg_ev_sha
                ):
                    try:
                        _validate_judge_verdict(cached.get("verdict"), expected_labels)
                        is_cache_hit = True
                    except (ValueError, TypeError, AttributeError):
                        is_cache_hit = False
                if is_cache_hit:
                    _sync_blind_verdict(
                        pkg,
                        j_prov,
                        j_model,
                        cached["verdict"],
                        run_by_key,
                        transcripts_dir,
                        payload_sha256=payload_sha,
                        package_evidence_sha256=pkg_ev_sha,
                        prompt_sha256=prompt_sha,
                    )
                    cache_hits += 1
                    continue

            # Cache miss (or force/malformed/legacy): purge stale score BEFORE dispatching judge.
            if not dry_run:
                pkg_res["judges"].pop(j_prov, None)
                _invalidate_comparison_blind_scores(
                    manifest,
                    pkg["task_id"],
                    pkg["author_provider"],
                    transcripts_dir,
                    blind_results_path=None,
                    judge_provider=j_prov,
                )
            jobs.append((pkg, j_prov, j_model, cand_imgs, cand_hashes, payload_sha, pkg_ev_sha, prompt_sha))

    if not dry_run:
        _atomic_write_json(results_path, existing_results, mode=0o600)
        _atomic_write_json(manifest_path, manifest)

    judged_count = 0
    error_count = 0
    dry_commands: list[dict[str, Any]] = []
    lock = threading.Lock()
    stop_event = threading.Event()

    def _run_one_job(
        job: tuple[dict[str, Any], str, str, dict[str, Path], dict[str, str], str, str, str],
    ) -> tuple[int, int, dict[str, Any] | None]:
        pkg, j_prov, j_model, cand_imgs, cand_hashes, payload_sha, pkg_ev_sha, prompt_sha = job
        pkg_id = pkg["package_id"]
        try:
            res = run_gate2_blind_judge(
                judge_provider=j_prov,
                judge_model=j_model,
                author_provider=pkg["author_provider"],
                candidate_images=cand_imgs,
                task=pkg,
                timeout_sec=timeout_sec,
                dry_run=dry_run,
            )
            if dry_run:
                return 0, 0, {"package_id": pkg_id, "judge_provider": j_prov, "command": res["command"]}
            verdict = _validate_judge_verdict(res.get("verdict"), list(pkg["labels"].keys()))
        except (
            OSError,
            subprocess.TimeoutExpired,
            RuntimeError,
            ValueError,
            TypeError,
            AttributeError,
            json.JSONDecodeError,
        ) as exc:
            err_text = str(exc)
            with lock:
                pkg_res = existing_results["packages"].setdefault(
                    pkg_id,
                    {"task_id": pkg["task_id"], "author_provider": pkg["author_provider"], "judges": {}},
                )
                pkg_res["task_id"] = pkg["task_id"]
                pkg_res.setdefault("judges", {}).pop(j_prov, None)
                pkg_res.setdefault("errors", {})[j_prov] = err_text
                _atomic_write_json(results_path, existing_results, mode=0o600)
                print(f"[JUDGE_ERROR] {pkg_id} ({j_prov}): {err_text[:200]}", flush=True)
            return 0, 1, None

        with lock:
            pkg_res = existing_results["packages"].setdefault(
                pkg_id,
                {"task_id": pkg["task_id"], "author_provider": pkg["author_provider"], "judges": {}},
            )
            pkg_res["task_id"] = pkg["task_id"]
            pkg_res["judges"][j_prov] = {
                "judge_model": j_model,
                "payload_sha256": payload_sha,
                "package_evidence_sha256": pkg_ev_sha,
                "prompt_sha256": prompt_sha,
                "labels": dict(pkg["labels"]),
                "candidate_hashes": cand_hashes,
                "verdict": verdict,
            }
            if isinstance(pkg_res.get("errors"), dict):
                pkg_res["errors"].pop(j_prov, None)
            print(f"[JUDGED] {pkg_id} ({j_prov})", flush=True)
            _sync_blind_verdict(
                pkg,
                j_prov,
                j_model,
                verdict,
                run_by_key,
                transcripts_dir,
                payload_sha256=payload_sha,
                package_evidence_sha256=pkg_ev_sha,
                prompt_sha256=prompt_sha,
            )
            _atomic_write_json(results_path, existing_results, mode=0o600)
            _atomic_write_json(manifest_path, manifest)
        return 1, 0, None

    if parallel_judges and not dry_run and len(jobs) > 1:
        groups: dict[str, list[tuple[dict[str, Any], str, str, dict[str, Path], dict[str, str], str, str, str]]] = defaultdict(list)
        for job in jobs:
            groups[job[1]].append(job)

        def _run_judge_group(
            group_jobs: list[tuple[dict[str, Any], str, str, dict[str, Path], dict[str, str], str, str, str]],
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
        "public_bundle_dir": str(public_dir),
        "blind_manifest": str(blind_manifest_path),
        "review_sheet": str(public_dir / "review_sheet.html"),
        "private_key": str(key_path),
        "blind_key": str(key_path),
        "blind_results": str(results_path),
        "judgements_recorded": judged_count,
        "cache_hits": cache_hits,
        "errors": error_count,
        "dry_run": dry_run,
        "dry_commands": dry_commands,
    }


def _expected_manifest_population(
    manifest: dict[str, Any],
    suite_tasks_by_id: dict[str, Any] | None = None,
) -> tuple[
    dict[str, dict[str, Any]],
    dict[str, dict[str, Any]],
    list[str],
    list[str],
    list[str],
]:
    """Derives canonical expected keys from `tasks × providers × tools_for_task(task)`.

    Returns `(expected_by_key, manifest_by_key, missing_runs, duplicate_runs, unexpected_runs)`.
    Raises `ValueError` only when `manifest` structure itself (`tasks`/`providers`/`runs`)
    is malformed.
    """
    if not isinstance(manifest, dict):
        raise ValueError("invalid manifest: expected JSON object")
    raw_tasks = manifest.get("tasks")
    if not isinstance(raw_tasks, list) or not raw_tasks:
        raise ValueError("invalid manifest: expected non-empty `tasks` list")
    raw_providers = manifest.get("providers")
    if not isinstance(raw_providers, list) or not raw_providers:
        raise ValueError("invalid manifest: expected non-empty `providers` list")
    raw_runs = manifest.get("runs")
    if not isinstance(raw_runs, list):
        raise ValueError("invalid manifest: expected `runs` list")

    tasks_seen: set[str] = set()
    validated_tasks: list[dict[str, Any]] = []
    for idx, t in enumerate(raw_tasks):
        if not isinstance(t, dict):
            raise ValueError(f"invalid manifest: tasks[{idx}] must be an object")
        tid = t.get("id")
        if not isinstance(tid, str) or not tid:
            raise ValueError(f"invalid manifest: tasks[{idx}].id must be a non-empty string")
        if tid in tasks_seen:
            raise ValueError(f"invalid manifest: duplicate task id `{tid}`")
        pack = t.get("pack")
        if not isinstance(pack, str) or pack not in ALL_PACKS:
            raise ValueError(f"invalid manifest: tasks[{idx}].pack `{pack!r}` is invalid")
        if suite_tasks_by_id is not None:
            if tid not in suite_tasks_by_id:
                raise ValueError(f"invalid manifest: unknown suite task id `{tid}`")
            if suite_tasks_by_id[tid].get("pack") != pack:
                raise ValueError(
                    f"invalid manifest: task `{tid}` pack `{pack}` mismatches suite pack `{suite_tasks_by_id[tid].get('pack')}`"
                )
        tasks_seen.add(tid)
        validated_tasks.append(t)

    provs_seen: set[str] = set()
    validated_provs: list[str] = []
    for idx, p in enumerate(raw_providers):
        if not isinstance(p, str) or p not in PROVIDERS:
            raise ValueError(f"invalid manifest: providers[{idx}] `{p!r}` is invalid")
        if p in provs_seen:
            raise ValueError(f"invalid manifest: duplicate provider `{p}`")
        provs_seen.add(p)
        validated_provs.append(p)

    expected_by_key: dict[str, dict[str, Any]] = {}
    for t in validated_tasks:
        for prov in validated_provs:
            for tool in tools_for_task(t):
                rk = f"{t['id']}__{prov}__{tool}"
                expected_by_key[rk] = {
                    "run_key": rk,
                    "task_id": t["id"],
                    "pack": t["pack"],
                    "provider": prov,
                    "tool": tool,
                }

    manifest_by_key: dict[str, dict[str, Any]] = {}
    duplicate_runs: list[str] = []
    unexpected_runs: list[str] = []
    for idx, mr in enumerate(raw_runs):
        if not isinstance(mr, dict) or not isinstance(mr.get("run_key"), str) or not mr["run_key"]:
            raise ValueError(f"invalid manifest run entry at index {idx}")
        rk = mr["run_key"]
        if rk not in expected_by_key:
            unexpected_runs.append(rk)
            continue
        exp = expected_by_key[rk]
        if (
            mr.get("task_id") != exp["task_id"]
            or mr.get("provider") != exp["provider"]
            or mr.get("tool") != exp["tool"]
        ):
            unexpected_runs.append(rk)
            continue
        if rk in manifest_by_key:
            duplicate_runs.append(rk)
            continue
        manifest_by_key[rk] = mr

    missing_runs = sorted(k for k in expected_by_key if k not in manifest_by_key)
    return expected_by_key, manifest_by_key, missing_runs, sorted(duplicate_runs), sorted(unexpected_runs)


def check_wave_entries(
    *,
    manifest_path: Path,
    tools: list[str] | None = None,
    tasks: list[str] | None = None,
    providers: list[str] | None = None,
    min_pass_count: int | None = None,
    min_pass_rate: float | None = None,
    max_timeouts: int = 0,
    max_errors: int = 0,
    allow_degenerate: bool = False,
) -> dict[str, Any]:
    """Fail-fast gate check over a selected wave of Gate 2 panel runs."""
    if max_timeouts < 0:
        raise ValueError("max_timeouts must be >= 0")
    if max_errors < 0:
        raise ValueError("max_errors must be >= 0")
    if min_pass_count is not None and min_pass_count < 0:
        raise ValueError("min_pass_count must be >= 0")
    if min_pass_rate is not None and not (0.0 <= min_pass_rate <= 1.0):
        raise ValueError("min_pass_rate must be a fraction in [0.0, 1.0]")

    if providers:
        bad_provs = sorted(set(providers) - set(PROVIDERS))
        if bad_provs:
            raise ValueError(f"unsupported provider(s) in --provider: {bad_provs}")
    if tools:
        bad_tools = sorted(set(tools) - set(TOOLS))
        if bad_tools:
            raise ValueError(f"unsupported tool(s) in --tool: {bad_tools}")

    manifest_path = manifest_path.resolve()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    expected_by_key, manifest_by_key, missing_all, duplicate_all, unexpected_all = (
        _expected_manifest_population(manifest)
    )
    tasks_by_id = {t["id"]: t for t in manifest["tasks"]}
    task_filter = set(_parse_task_id_list(tasks) or []) if tasks else None
    if task_filter:
        unknown = sorted(task_filter - set(tasks_by_id))
        if unknown:
            raise ValueError(f"unknown task id(s) in --task: {unknown}")

    prov_filter = set(providers) if providers else None
    tool_filter = set(tools) if tools else None
    expected_wave_keys = sorted(
        rk
        for rk, exp in expected_by_key.items()
        if (not prov_filter or exp["provider"] in prov_filter)
        and (not tool_filter or exp["tool"] in tool_filter)
        and (not task_filter or exp["task_id"] in task_filter)
    )
    if not expected_wave_keys:
        raise ValueError("check-wave selection matched zero runs")

    expected_wave_set = set(expected_wave_keys)
    missing_wave = [rk for rk in expected_wave_keys if rk not in manifest_by_key]
    duplicate_wave = sorted(set(duplicate_all) & expected_wave_set)
    unexpected_wave = [
        r["run_key"]
        for r in manifest.get("runs", [])
        if isinstance(r, dict)
        and r.get("run_key") in unexpected_all
        and (not prov_filter or r.get("provider") in prov_filter)
        and (not tool_filter or r.get("tool") in tool_filter)
        and (not task_filter or r.get("task_id") in task_filter)
    ]
    selected = [manifest_by_key[rk] for rk in expected_wave_keys if rk in manifest_by_key]

    pending = [r["run_key"] for r in selected if r.get("status", "pending") == "pending"]
    timeouts = [r["run_key"] for r in selected if r.get("status") == "error"]
    failed = [r["run_key"] for r in selected if r.get("status") == "failed"]
    degenerate = [r["run_key"] for r in selected if bool(r.get("degenerate", False))]
    passed = [
        r["run_key"]
        for r in selected
        if r.get("status") == "completed"
        and bool(r.get("oracle_passed", False))
        and not bool(r.get("degenerate", False))
    ]
    completed = [r["run_key"] for r in selected if r.get("status") == "completed"]

    total = len(expected_wave_keys)
    pass_count = len(passed)
    pass_rate = pass_count / total
    reasons: list[str] = []
    if missing_wave:
        reasons.append(f"missing manifest run(s): {len(missing_wave)}")
    if duplicate_wave:
        reasons.append(f"duplicate manifest run(s): {len(duplicate_wave)}")
    if unexpected_wave:
        reasons.append(f"unexpected manifest run(s): {len(unexpected_wave)}")
    if pending:
        reasons.append(f"incomplete wave: {len(pending)} pending run(s)")
    if len(timeouts) > max_timeouts:
        reasons.append(f"timeouts {len(timeouts)} > max_timeouts {max_timeouts}")
    if len(failed) > max_errors:
        reasons.append(f"failed runs {len(failed)} > max_errors {max_errors}")
    if not allow_degenerate and degenerate:
        reasons.append(f"degenerate runs present: {len(degenerate)}")
    if min_pass_count is not None and pass_count < min_pass_count:
        reasons.append(f"pass_count {pass_count} < min_pass_count {min_pass_count}")
    if min_pass_rate is not None and pass_rate < min_pass_rate:
        reasons.append(f"pass_rate {pass_rate:.4f} < min_pass_rate {min_pass_rate:.4f}")

    return {
        "ok": len(reasons) == 0,
        "manifest_path": str(manifest_path),
        "total": total,
        "present": len(selected),
        "pending": len(pending),
        "completed": len(completed),
        "passed": pass_count,
        "pass_rate": _finite_round(pass_rate, 4),
        "timeouts": len(timeouts),
        "failed": len(failed),
        "degenerate": len(degenerate),
        "missing_runs": missing_wave,
        "duplicate_runs": duplicate_wave,
        "unexpected_runs": unexpected_wave,
        "pending_runs": pending,
        "timeout_runs": timeouts,
        "failed_runs": failed,
        "degenerate_runs": degenerate,
        "reasons": reasons,
    }


def _finite_round(value: float, digits: int = 2) -> float:
    if not math.isfinite(value):
        raise ValueError(f"non-finite numeric value encountered: {value!r}")
    return round(value, digits)


def _validate_transcript_record(
    rec: Any,
    tasks_by_id: dict[str, Any],
    source_label: str,
) -> dict[str, Any]:
    if not isinstance(rec, dict):
        raise ValueError(f"invalid transcript record in `{source_label}`: expected object")
    tid = rec.get("task_id")
    if not isinstance(tid, str) or tid not in tasks_by_id:
        raise ValueError(f"unknown task_id `{tid!r}` in transcript `{source_label}`")
    tool = rec.get("tool")
    if not isinstance(tool, str) or tool not in TOOLS:
        raise ValueError(f"invalid tool `{tool!r}` in transcript `{source_label}`")
    provider = rec.get("provider")
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise ValueError(f"invalid provider `{provider!r}` in transcript `{source_label}`")
    status = rec.get("status")
    if not isinstance(status, str) or status not in VALID_STATUSES:
        raise ValueError(f"invalid status `{status!r}` in transcript `{source_label}`")

    for num_field in (
        "completion_tokens",
        "input_tokens",
        "turns",
        "build_calls",
        "repair_turns",
        "cost_usd",
        "wall_ms",
    ):
        if num_field in rec:
            val = rec[num_field]
            if not _is_finite_number(val) or float(val) < 0.0:
                raise ValueError(
                    f"invalid numeric field `{num_field}` in transcript `{source_label}`: {val!r}"
                )

    for bool_field in ("degenerate", "oracle_passed"):
        if bool_field in rec and not isinstance(rec[bool_field], bool):
            raise ValueError(
                f"invalid boolean field `{bool_field}` in transcript `{source_label}`: {rec[bool_field]!r}"
            )

    if "blind_scores" in rec:
        bs = rec["blind_scores"]
        if not isinstance(bs, list):
            raise ValueError(f"invalid `blind_scores` in transcript `{source_label}`: expected list")
        for idx, score in enumerate(bs):
            _validate_blind_score(score, f"blind_scores[{idx}]", source_label)

    if "sandbox_guardrail_errors" in rec:
        sge = rec["sandbox_guardrail_errors"]
        if not isinstance(sge, list) or not all(isinstance(x, str) for x in sge):
            raise ValueError(
                f"invalid `sandbox_guardrail_errors` in transcript `{source_label}`: expected list of strings"
            )

    return rec


def _summarize_group(
    items: list[dict[str, Any]],
    *,
    verify_artifacts: bool = True,
) -> dict[str, Any]:
    passes = [x for x in items if x["verified_pass"]]
    pass_rate = (len(passes) / len(items)) * 100.0 if items else 0.0
    defect_rate = (100.0 - pass_rate) if items else 0.0
    completed = [x for x in items if x.get("status") == "completed"]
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
    pass_repairs = [float(x.get("repair_turns", 0)) for x in passes]
    all_scores = [float(s) for x in items for s in x.get("blind_scores", [])]
    total_cost = sum(float(x.get("cost_usd", 0.0)) for x in items)
    degen = sum(1 for x in items if x.get("degenerate"))

    out: dict[str, Any] = {
        "runs": len(items),
        "completed_runs": len(completed),
        "timed_out_runs": timed_out,
        "verified_passes": len(passes) if verify_artifacts else None,
        "pass_rate_pct": _finite_round(pass_rate, 2) if verify_artifacts else None,
        "structural_defect_rate_pct": _finite_round(defect_rate, 2) if verify_artifacts else None,
        "degenerate_runs": degen,
        "mean_completion_tokens": _finite_round(statistics.mean(tokens), 1) if tokens else 0.0,
        "tokens_per_passing_artifact": (
            _finite_round(sum(all_tokens) / len(passes), 1) if passes else None
        ),
        "mean_turns": _finite_round(statistics.mean(turns), 2) if turns else 0.0,
        "mean_repair_turns": _finite_round(statistics.mean(repairs), 2) if repairs else 0.0,
        "mean_repair_turns_passing": (
            _finite_round(statistics.mean(pass_repairs), 2) if pass_repairs else None
        ),
        "mean_blind_score": _finite_round(statistics.mean(all_scores), 2) if all_scores else None,
        "cost_per_passing_artifact_usd": (
            _finite_round(total_cost / len(passes), 4) if passes else None
        ),
    }
    if not verify_artifacts:
        out["cached_passes"] = len(passes)
        out["cached_pass_rate_pct"] = _finite_round(pass_rate, 2)
        out["cached_defect_rate_pct"] = _finite_round(defect_rate, 2)
    return out


def _to_exact_fraction(val: Any) -> Fraction:
    if isinstance(val, bool) or not _is_finite_number(val):
        raise ValueError(f"invalid repair count value: {val!r}")
    if isinstance(val, int):
        return Fraction(val, 1)
    return Fraction(str(val))


def _zero_safe_repair_ratio_exact(
    sculta_repairs: list[Any],
    raw_repairs: list[Any],
) -> tuple[Fraction | None, str]:
    """Computes exact `Fraction` ratio `(raw_sum/raw_n) / (s2d_sum/s2d_n)` with zero float drift."""
    if not sculta_repairs or not raw_repairs:
        return None, "missing_arm"
    s2d_sum = sum((_to_exact_fraction(v) for v in sculta_repairs), Fraction(0))
    raw_sum = sum((_to_exact_fraction(v) for v in raw_repairs), Fraction(0))
    s2d_mean = s2d_sum / len(sculta_repairs)
    raw_mean = raw_sum / len(raw_repairs)
    if s2d_mean == 0 and raw_mean > 0:
        return None, "sculta_zero_repairs"
    if s2d_mean == 0 and raw_mean == 0:
        return Fraction(1, 1), "both_zero_repairs"
    if s2d_mean > 0 and raw_mean == 0:
        return Fraction(0, 1), "raw_svg_zero_repairs"
    return raw_mean / s2d_mean, "computed"


def _zero_safe_repair_ratio(
    sculta_mean: float | None,
    raw_mean: float | None,
) -> tuple[float | None, str]:
    """Computes unrounded `raw_svg_repairs / sculta_2d_repairs` without ZeroDivisionError/NaN/Inf."""
    if sculta_mean is None or raw_mean is None:
        return None, "missing_arm"
    if not (math.isfinite(sculta_mean) and math.isfinite(raw_mean)):
        return None, "invalid_value"
    ratio_f, status = _zero_safe_repair_ratio_exact([sculta_mean], [raw_mean])
    return (float(ratio_f) if ratio_f is not None else None), status


def _validate_systems_report_25(
    sys_rep: Any,
    systems_report_path: Path,
) -> tuple[str, dict[str, Any]]:
    """Strictly validates a 25-task `gate2_2d_25` systems report for consistency."""
    if not isinstance(sys_rep, dict):
        raise ValueError(f"invalid systems report `{systems_report_path}`: expected object")
    sys_summary = sys_rep.get("summary")
    sys_s2d = sys_summary.get("sculta_2d") if isinstance(sys_summary, dict) else None
    if not isinstance(sys_s2d, dict):
        raise ValueError(f"invalid systems report `{systems_report_path}`: missing `summary.sculta_2d`")

    warm_p50_raw = sys_s2d.get("warm_p50_ms")
    warm_p50_error: str | None = None
    if warm_p50_raw is None:
        warm_p50 = None
        lat_status = "insufficient_data"
    elif not _is_finite_number(warm_p50_raw) or float(warm_p50_raw) <= 0.0:
        warm_p50 = None
        lat_status = "insufficient_data"
        warm_p50_error = f"invalid warm_p50_ms: {warm_p50_raw!r}"
    else:
        warm_p50 = float(warm_p50_raw)
        if warm_p50 < 50.0:
            lat_status = "GO"
        elif warm_p50 <= 150.0:
            lat_status = "ITERATE"
        else:
            lat_status = "KILL_OR_PIVOT"

    canon_suite = json.loads(DEFAULT_SUITE_25.read_text(encoding="utf-8"))
    expected_ids = {t["id"] for t in canon_suite["tasks"]}
    expected_packs = {t["id"]: t["pack"] for t in canon_suite["tasks"]}
    expected_pack_counts: dict[str, int] = defaultdict(int)
    for t in canon_suite["tasks"]:
        expected_pack_counts[t["pack"]] += 1

    tasks_total = sys_summary.get("tasks_total")
    tasks_applicable = sys_s2d.get("tasks_applicable")
    sys_oracle_passed = sys_s2d.get("oracle_passed")
    sys_internal_passed = sys_s2d.get("internal_passed")
    sys_warm_failed = sys_s2d.get("warm_failed_runs")
    sys_cold_failed = sys_s2d.get("cold_failed_runs")
    sys_dxf_passed = sys_s2d.get("dxf_passed")
    sys_dxf_total = sys_s2d.get("dxf_total")
    sys_sidecar_passed = sys_s2d.get("sidecar_passed")
    sys_tasks = sys_rep.get("tasks")
    sys_defect_pct: float | None = None
    validation_errors: list[str] = []

    if sys_rep.get("suite") != "gate2_2d_25":
        validation_errors.append(f"suite={sys_rep.get('suite')!r} != 'gate2_2d_25'")
    if not _is_nonneg_int(tasks_total) or tasks_total != 25:
        validation_errors.append(f"summary.tasks_total={tasks_total!r} != 25")
    if not _is_nonneg_int(tasks_applicable) or tasks_applicable != 25:
        validation_errors.append(f"summary.sculta_2d.tasks_applicable={tasks_applicable!r} != 25")
    for fname, val in (
        ("oracle_passed", sys_oracle_passed),
        ("internal_passed", sys_internal_passed),
        ("warm_failed_runs", sys_warm_failed),
        ("cold_failed_runs", sys_cold_failed),
        ("dxf_passed", sys_dxf_passed),
        ("dxf_total", sys_dxf_total),
        ("sidecar_passed", sys_sidecar_passed),
    ):
        if not _is_nonneg_int(val):
            validation_errors.append(f"summary.sculta_2d.{fname}={val!r} is not a non-negative int")
    if not validation_errors:
        if sys_oracle_passed > 25 or sys_internal_passed > 25 or sys_sidecar_passed > 25:
            validation_errors.append("summary counts exceed 25")
        if sys_dxf_total != 4 or sys_dxf_passed > sys_dxf_total:
            validation_errors.append(f"dxf counts invalid: {sys_dxf_passed}/{sys_dxf_total} (expected total 4)")

    if not isinstance(sys_tasks, list) or len(sys_tasks) != 25:
        validation_errors.append(
            f"tasks list length={len(sys_tasks) if isinstance(sys_tasks, list) else type(sys_tasks).__name__} != 25"
        )
    else:
        seen_ids: set[str] = set()
        seen_pairs: set[tuple[str, str]] = set()
        expected_pairs = {(tid, expected_packs[tid]) for tid in expected_ids}
        task_oracle_ok_count = 0
        task_sidecar_ok_count = 0
        task_internal_ok_count = 0
        task_dxf_ok_count = 0
        task_dxf_total_count = 0
        pack_oracle_ok: dict[str, int] = defaultdict(int)
        pack_sidecar_ok: dict[str, int] = defaultdict(int)
        pack_dxf_ok: dict[str, int] = defaultdict(int)
        pack_dxf_total: dict[str, int] = defaultdict(int)
        for idx, t in enumerate(sys_tasks):
            if not isinstance(t, dict) or not isinstance(t.get("id"), str):
                validation_errors.append(f"tasks[{idx}] invalid object or id")
                break
            tid = t["id"]
            if tid in seen_ids:
                validation_errors.append(f"duplicate task id `{tid}` in systems report")
                break
            if tid not in expected_ids:
                validation_errors.append(f"unexpected task id `{tid}` in systems report")
                break
            tpack = t.get("pack")
            if tpack != expected_packs[tid]:
                validation_errors.append(f"task `{tid}` pack mismatch: {tpack!r} != {expected_packs[tid]!r}")
                break
            ts2d = t.get("sculta_2d")
            if not isinstance(ts2d, dict):
                validation_errors.append(f"tasks[{idx}].sculta_2d missing or non-object")
                break
            for bf in ("oracle_ok", "sidecar_ok", "internal_ok", "dxf_applicable"):
                if not isinstance(ts2d.get(bf), bool):
                    validation_errors.append(f"tasks[{idx}].sculta_2d.{bf} missing or non-bool")
                    break
            if validation_errors:
                break
            expected_dxf_app = tpack == "cad2d"
            if ts2d["dxf_applicable"] != expected_dxf_app:
                validation_errors.append(
                    f"task `{tid}` dxf_applicable={ts2d['dxf_applicable']!r} != {expected_dxf_app!r}"
                )
                break
            if expected_dxf_app and not isinstance(ts2d.get("dxf_oracle_ok"), bool):
                validation_errors.append(f"tasks[{idx}].sculta_2d.dxf_oracle_ok missing or non-bool")
                break
            seen_ids.add(tid)
            seen_pairs.add((tid, tpack))
            if ts2d["oracle_ok"]:
                task_oracle_ok_count += 1
                pack_oracle_ok[tpack] += 1
            if ts2d["sidecar_ok"]:
                task_sidecar_ok_count += 1
                pack_sidecar_ok[tpack] += 1
            if ts2d["internal_ok"]:
                task_internal_ok_count += 1
            if expected_dxf_app:
                task_dxf_total_count += 1
                pack_dxf_total[tpack] += 1
                if ts2d["dxf_oracle_ok"]:
                    task_dxf_ok_count += 1
                    pack_dxf_ok[tpack] += 1
        if not validation_errors:
            if seen_pairs != expected_pairs:
                validation_errors.append("tasks (id, pack) pairs do not match canonical DEFAULT_SUITE_25")
            if task_oracle_ok_count != sys_oracle_passed:
                validation_errors.append(
                    f"oracle_passed mismatch: summary={sys_oracle_passed} vs tasks={task_oracle_ok_count}"
                )
            if task_sidecar_ok_count != sys_sidecar_passed:
                validation_errors.append(
                    f"sidecar_passed mismatch: summary={sys_sidecar_passed} vs tasks={task_sidecar_ok_count}"
                )
            if task_internal_ok_count != sys_internal_passed:
                validation_errors.append(
                    f"internal_passed mismatch: summary={sys_internal_passed} vs tasks={task_internal_ok_count}"
                )
            if task_dxf_total_count != sys_dxf_total or task_dxf_ok_count != sys_dxf_passed:
                validation_errors.append(
                    f"dxf mismatch: summary={sys_dxf_passed}/{sys_dxf_total} vs tasks={task_dxf_ok_count}/{task_dxf_total_count}"
                )
            rate_pct = sys_s2d.get("oracle_pass_rate_pct")
            expected_rate = (sys_oracle_passed / 25.0) * 100.0
            if not _is_finite_number(rate_pct) or abs(float(rate_pct) - expected_rate) > 0.1:
                validation_errors.append(
                    f"oracle_pass_rate_pct={rate_pct!r} inconsistent with {sys_oracle_passed}/25"
                )
            by_pack = sys_summary.get("by_pack")
            if not isinstance(by_pack, dict) or not by_pack or set(by_pack.keys()) != set(expected_pack_counts.keys()):
                validation_errors.append("summary.by_pack missing or keys do not match canonical 5 packs")
            else:
                p_task_sum = 0
                p_ok_sum = 0
                p_sidecar_sum = 0
                p_dxf_ok_sum = 0
                p_dxf_tot_sum = 0
                for pk, pinfo in by_pack.items():
                    if not isinstance(pinfo, dict):
                        validation_errors.append(f"summary.by_pack.{pk} must be an object")
                        break
                    pt = pinfo.get("tasks")
                    pok = pinfo.get("sculta_2d_oracle_ok")
                    psc = pinfo.get("sculta_2d_sidecar_ok")
                    pdok = pinfo.get("sculta_2d_dxf_ok")
                    pdtot = pinfo.get("sculta_2d_dxf_total")
                    if not all(_is_nonneg_int(v) for v in (pt, pok, psc, pdok, pdtot)):
                        validation_errors.append(f"summary.by_pack.{pk} missing or invalid integer totals")
                        break
                    if (
                        pt != expected_pack_counts[pk]
                        or pok != pack_oracle_ok[pk]
                        or psc != pack_sidecar_ok[pk]
                        or pdok != pack_dxf_ok[pk]
                        or pdtot != pack_dxf_total[pk]
                    ):
                        validation_errors.append(
                            f"summary.by_pack.{pk} mismatch: tasks={pt}/{expected_pack_counts[pk]} "
                            f"oracle_ok={pok}/{pack_oracle_ok[pk]} sidecar_ok={psc}/{pack_sidecar_ok[pk]} "
                            f"dxf={pdok}/{pdtot} vs {pack_dxf_ok[pk]}/{pack_dxf_total[pk]}"
                        )
                        break
                    p_task_sum += pt
                    p_ok_sum += pok
                    p_sidecar_sum += psc
                    p_dxf_ok_sum += pdok
                    p_dxf_tot_sum += pdtot
                if not validation_errors:
                    if (
                        p_task_sum != 25
                        or p_ok_sum != sys_oracle_passed
                        or p_sidecar_sum != sys_sidecar_passed
                        or p_dxf_ok_sum != sys_dxf_passed
                        or p_dxf_tot_sum != sys_dxf_total
                    ):
                        validation_errors.append("summary.by_pack sums do not match summary totals")

    if validation_errors:
        sys_struct_status = "insufficient_data"
    else:
        raw_sys_defect_pct = ((25 - sys_oracle_passed) / 25) * 100.0
        sys_defect_pct = _finite_round(raw_sys_defect_pct, 2)
        if (
            sys_warm_failed > 0
            or sys_cold_failed > 0
            or sys_internal_passed != 25
            or sys_dxf_passed != 4
            or sys_sidecar_passed != 25
            or raw_sys_defect_pct > 12.0
        ):
            sys_struct_status = "KILL_OR_PIVOT"
        elif sys_oracle_passed == 25:
            sys_struct_status = "GO"
        else:
            sys_struct_status = "ITERATE"

    info: dict[str, Any] = {
        "report_path": str(systems_report_path),
        "suite": sys_rep.get("suite"),
        "tasks_total": tasks_total,
        "tasks_applicable": tasks_applicable,
        "warm_p50_ms": warm_p50,
        "warm_failed_runs": sys_warm_failed,
        "cold_failed_runs": sys_cold_failed,
        "internal_passed": sys_internal_passed,
        "oracle_passed": sys_oracle_passed,
        "oracle_pass_rate_pct": sys_s2d.get("oracle_pass_rate_pct"),
        "systems_defect_rate_pct": sys_defect_pct,
        "dxf_passed": sys_dxf_passed,
        "dxf_total": sys_dxf_total,
        "sidecar_passed": sys_sidecar_passed,
        "status": lat_status,
        "structural_status": sys_struct_status,
    }
    if warm_p50_error is not None:
        info["warm_p50_error"] = warm_p50_error
    if validation_errors:
        info["validation_errors"] = validation_errors
    return lat_status, info


def aggregate_agent_panel(
    suite_path: Path,
    transcripts_dir: Path,
    *,
    manifest_path: Path | None = None,
    verify_artifacts: bool = True,
    systems_report_path: Path | None = None,
    fonts_dir: Path = DEFAULT_BUNDLED_FONTS_DIR,
) -> dict[str, Any]:
    """Aggregates verified Gate 2 transcripts into the Go/Iterate/Kill report (`docs/16` §3)."""
    suite = json.loads(suite_path.read_text(encoding="utf-8"))
    tasks_by_id = {t["id"]: t for t in suite["tasks"]}

    verification_mode = "verified" if verify_artifacts else "unverified_informational"
    population_mode = "manifest_certified" if manifest_path is not None else "ad_hoc_uncertified"
    incomplete_runs: list[str] = []
    stale_transcripts: list[str] = []
    duplicate_transcripts: list[str] = []
    missing_manifest_runs: list[str] = []
    duplicate_manifest_runs: list[str] = []
    unexpected_manifest_runs: list[str] = []
    status_mismatches: list[str] = []
    evidence_mismatches: list[str] = []
    has_error_status_run = False
    expected_figure_pairs: list[tuple[str, str]] | None = None
    records: list[dict[str, Any]] = []

    if manifest_path is not None:
        manifest_path = manifest_path.resolve()
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        expected_by_key, manifest_by_key, missing_manifest_runs, duplicate_manifest_runs, unexpected_manifest_runs = (
            _expected_manifest_population(manifest, tasks_by_id)
        )
        expected_figure_pairs = sorted(
            (t["id"], prov)
            for t in manifest["tasks"]
            if t["pack"] == "figure"
            for prov in manifest["providers"]
        )

        transcripts_by_key: dict[str, dict[str, Any]] = {}
        if transcripts_dir.is_dir():
            for p in sorted(transcripts_dir.glob("*.json")):
                payload = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError(f"invalid transcript root in `{p.name}`: expected JSON object")
                rec = _validate_transcript_record(payload, tasks_by_id, p.name)
                rk = rec.get("run_key")
                stem = p.stem
                if stem not in expected_by_key:
                    if isinstance(rk, str) and rk in expected_by_key:
                        duplicate_transcripts.append(p.name)
                    else:
                        stale_transcripts.append(p.name)
                    continue
                if not isinstance(rk, str) or rk != stem:
                    duplicate_transcripts.append(p.name)
                    continue
                exp = expected_by_key[stem]
                if (
                    rec["task_id"] != exp["task_id"]
                    or rec["provider"] != exp["provider"]
                    or rec["tool"] != exp["tool"]
                ):
                    raise ValueError(f"transcript `{p.name}` identity mismatches manifest entry `{stem}`")
                transcripts_by_key[stem] = rec

        for rk in sorted(expected_by_key.keys()):
            mrec = manifest_by_key.get(rk)
            if mrec is None:
                continue
            mstatus = mrec.get("status", "pending")
            trec = transcripts_by_key.get(rk)
            if mstatus in ("error", "failed") or (trec is not None and trec.get("status") in ("error", "failed")):
                has_error_status_run = True
            if mstatus == "pending" or trec is None or trec.get("status") == "pending":
                incomplete_runs.append(rk)
                continue
            if mstatus != trec.get("status"):
                status_mismatches.append(f"{rk}: manifest={mstatus} transcript={trec.get('status')}")
            records.append(trec)
    else:
        if not transcripts_dir.is_dir():
            raise FileNotFoundError(f"transcripts directory not found: {transcripts_dir}")
        for p in sorted(transcripts_dir.glob("*.json")):
            payload = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(payload, dict):
                raise ValueError(f"invalid transcript root in `{p.name}`: expected JSON object")
            if "runs" in payload:
                if not isinstance(payload["runs"], list):
                    raise ValueError(f"invalid `runs` field in `{p.name}`: expected list")
                for idx, item in enumerate(payload["runs"]):
                    records.append(_validate_transcript_record(item, tasks_by_id, f"{p.name}[{idx}]"))
            else:
                records.append(_validate_transcript_record(payload, tasks_by_id, p.name))

    by_tool: dict[str, list[dict[str, Any]]] = defaultdict(list)
    by_provider_tool: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    by_pack_tool: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    curr_png_sha_by_key: dict[str, str] = {}
    enriched_records: list[dict[str, Any]] = []

    for rec in records:
        tid = rec["task_id"]
        task = tasks_by_id[tid]
        degenerate = bool(rec.get("degenerate", False))

        oracle_ok = bool(rec.get("oracle_passed", False))
        if verify_artifacts:
            art_raw = rec.get("artifact_path", "")
            dxf_raw = rec.get("dxf_path", "")
            svg_p: Path | None = None
            dxf_p: Path | None = None
            if art_raw:
                cand = Path(art_raw)
                svg_p = cand if cand.is_absolute() else transcripts_dir / cand
            if dxf_raw:
                cand_dxf = Path(dxf_raw)
                dxf_p = cand_dxf if cand_dxf.is_absolute() else transcripts_dir / cand_dxf
            oracle_ok, _ = _grade_gate2_artifact(
                svg_p,
                dxf_p,
                rec["tool"],
                task,
                f"artifact missing for `{tid}`",
                fonts_dir=fonts_dir,
            )

            if manifest_path is not None:
                rk_label = str(rec.get("run_key") or tid)
                stored_art_sha = str(rec.get("artifact_sha256") or "")
                curr_art_sha = _file_sha256_or_none(svg_p) or ""
                if stored_art_sha:
                    if curr_art_sha != stored_art_sha:
                        evidence_mismatches.append(f"{rk_label}: artifact_sha256 mismatch")
                elif rec.get("status") == "completed" and oracle_ok:
                    evidence_mismatches.append(f"{rk_label}: missing artifact_sha256")

                if rec["tool"] == "sculta-2d" and task["pack"] == "cad2d":
                    stored_dxf_sha = str(rec.get("dxf_sha256") or "")
                    curr_dxf_sha = _file_sha256_or_none(dxf_p) or ""
                    if stored_dxf_sha:
                        if curr_dxf_sha != stored_dxf_sha:
                            evidence_mismatches.append(f"{rk_label}: dxf_sha256 mismatch")
                    elif rec.get("status") == "completed" and oracle_ok:
                        evidence_mismatches.append(f"{rk_label}: missing dxf_sha256")

                png_raw = rec.get("contact_sheet_png") or ""
                stored_png_sha = str(rec.get("contact_sheet_sha256") or "")
                if png_raw:
                    png_p = Path(png_raw)
                    if not png_p.is_absolute():
                        png_p = transcripts_dir / png_p
                    curr_png_sha = _file_sha256_or_none(png_p) or ""
                    if not curr_png_sha:
                        evidence_mismatches.append(f"{rk_label}: contact_sheet_png missing")
                    elif not stored_png_sha or curr_png_sha != stored_png_sha:
                        evidence_mismatches.append(f"{rk_label}: contact_sheet_sha256 mismatch")
                    else:
                        curr_png_sha_by_key[rk_label] = curr_png_sha
                elif stored_png_sha:
                    evidence_mismatches.append(f"{rk_label}: contact_sheet_png cleared while hash set")

        enriched = dict(rec)
        # Timed-out (`error`) or `failed` runs NEVER count as verified passes even with leftover SVGs.
        enriched["verified_pass"] = (rec.get("status") == "completed") and oracle_ok and not degenerate
        enriched["pack"] = task["pack"]
        enriched_records.append(enriched)

    # Validate blind_details[*].package_evidence_sha256 across ALL arms and ALL packs
    # BEFORE building by_tool / calling _summarize_group.
    pair_ev_sha: dict[tuple[str, str], str] = {}
    if verify_artifacts and manifest_path is not None:
        pair_arms: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
        for r in enriched_records:
            rk_l = str(r.get("run_key") or "")
            if rk_l in curr_png_sha_by_key:
                pair_arms[(r["task_id"], str(r["provider"]))][r["tool"]] = curr_png_sha_by_key[rk_l]
        for pk, arm_hashes in pair_arms.items():
            if len(arm_hashes) >= 2:
                pair_ev_sha[pk] = _compute_package_evidence_sha256(arm_hashes)

    def _extract_valid_scores(item: dict[str, Any], pk: tuple[str, str]) -> list[float]:
        if not (verify_artifacts and manifest_path is not None):
            return [float(s) for s in item.get("blind_scores", [])]
        expected_ev = pair_ev_sha.get(pk)
        details = item.get("blind_details")
        raw_scores = item.get("blind_scores") or []
        if not isinstance(details, list) or not details:
            if raw_scores:
                evidence_mismatches.append(
                    f"{item.get('run_key')}: blind_scores present without verifiable blind_details"
                )
            return []
        if not expected_ev:
            evidence_mismatches.append(
                f"{item.get('run_key')}: missing current package_evidence_sha256 for blind comparison"
            )
            return []
        valid: list[float] = []
        for d in details:
            if not isinstance(d, dict):
                evidence_mismatches.append(f"{item.get('run_key')}: malformed blind_details entry")
                continue
            d_ev = d.get("package_evidence_sha256")
            if not isinstance(d_ev, str) or not _HEX64_RE.fullmatch(d_ev) or d_ev != expected_ev:
                evidence_mismatches.append(
                    f"{item.get('run_key')}: stale or missing package_evidence_sha256 on judge `{d.get('judge_provider')}`"
                )
                continue
            ov = _detail_overall(d)
            if ov is not None:
                valid.append(ov)
        return valid

    for enriched in enriched_records:
        pk = (enriched["task_id"], str(enriched["provider"]))
        enriched["blind_scores"] = _extract_valid_scores(enriched, pk)
        tool_name = enriched["tool"]
        by_tool[tool_name].append(enriched)
        prov_key = str(enriched.get("provider"))
        by_provider_tool[prov_key][tool_name].append(enriched)
        by_pack_tool[enriched["pack"]][tool_name].append(enriched)

    summary_by_tool = {
        tool: _summarize_group(items, verify_artifacts=verify_artifacts)
        for tool, items in by_tool.items()
    }
    summary_by_provider = {
        prov: {
            tool: _summarize_group(items, verify_artifacts=verify_artifacts)
            for tool, items in tmap.items()
        }
        for prov, tmap in sorted(by_provider_tool.items())
    }
    summary_by_pack = {
        pack: {
            tool: _summarize_group(items, verify_artifacts=verify_artifacts)
            for tool, items in tmap.items()
        }
        for pack, tmap in sorted(by_pack_tool.items())
    }

    structural_defect_rate_pct: float | None = None
    cached_structural_defect_rate_pct: float | None = None
    repair_turns_ratio_vs_raw_svg: float | None = None
    repair_turns_ratio_status = "missing_arm"
    tokens_per_passing_artifact: dict[str, float | None] = {
        tool: stats["tokens_per_passing_artifact"]
        for tool, stats in summary_by_tool.items()
    }
    blind_vs_d2_figures: dict[str, Any] = {
        "sculta_2d_mean": None,
        "d2_mean": None,
        "delta": None,
        "beats_d2": None,
        "sample_count": 0,
        "paired_count": 0,
        "missing_pairs": [],
        "status": "insufficient_data",
    }
    criteria_status: dict[str, str] = {}

    population_issues = bool(
        incomplete_runs
        or stale_transcripts
        or duplicate_transcripts
        or missing_manifest_runs
        or duplicate_manifest_runs
        or unexpected_manifest_runs
        or status_mismatches
    )
    if manifest_path is not None:
        criteria_status["population_completeness"] = "insufficient_data" if population_issues else "GO"
        criteria_status["execution_reliability"] = "insufficient_data" if has_error_status_run else "GO"

    systems_info: dict[str, Any] | None = None
    if systems_report_path is None:
        criteria_status["warm_latency"] = "insufficient_data"
        criteria_status["systems_structural"] = "insufficient_data"
    else:
        if not systems_report_path.is_file():
            raise FileNotFoundError(f"systems report not found: {systems_report_path}")
        sys_rep = json.loads(systems_report_path.read_text(encoding="utf-8"))
        lat_status, systems_info = _validate_systems_report_25(sys_rep, systems_report_path)
        criteria_status["warm_latency"] = lat_status
        criteria_status["systems_structural"] = systems_info["structural_status"]

    if "sculta-2d" in by_tool and len(by_tool["sculta-2d"]) > 0:
        s2d_items = by_tool["sculta-2d"]
        s2d_passes = [x for x in s2d_items if x["verified_pass"]]
        raw_defect_pct = ((len(s2d_items) - len(s2d_passes)) / len(s2d_items)) * 100.0
        if verify_artifacts:
            structural_defect_rate_pct = _finite_round(raw_defect_pct, 2)
        else:
            cached_structural_defect_rate_pct = _finite_round(raw_defect_pct, 2)
        if raw_defect_pct < 5.0:
            criteria_status["structural_defect_rate"] = "GO"
        elif raw_defect_pct <= 12.0:
            criteria_status["structural_defect_rate"] = "ITERATE"
        else:
            criteria_status["structural_defect_rate"] = "KILL_OR_PIVOT"

        if "raw-svg" in by_tool and len(by_tool["raw-svg"]) > 0:
            raw_passes = [x for x in by_tool["raw-svg"] if x["verified_pass"]]
            if not s2d_passes or not raw_passes:
                repair_turns_ratio_vs_raw_svg = None
                repair_turns_ratio_status = "no_passing_runs"
                criteria_status["repair_turns_vs_raw_svg"] = "insufficient_data"
            else:
                s2d_rep_vals = [x.get("repair_turns", 0) for x in s2d_passes]
                raw_rep_vals = [x.get("repair_turns", 0) for x in raw_passes]
                ratio_frac, repair_turns_ratio_status = _zero_safe_repair_ratio_exact(
                    s2d_rep_vals, raw_rep_vals
                )
                repair_turns_ratio_vs_raw_svg = (
                    _finite_round(float(ratio_frac), 2) if ratio_frac is not None else None
                )
                if repair_turns_ratio_status == "sculta_zero_repairs":
                    criteria_status["repair_turns_vs_raw_svg"] = "GO"
                elif repair_turns_ratio_status == "both_zero_repairs":
                    criteria_status["repair_turns_vs_raw_svg"] = "ITERATE"
                elif ratio_frac is None:
                    criteria_status["repair_turns_vs_raw_svg"] = "insufficient_data"
                elif ratio_frac >= Fraction(3, 1):
                    criteria_status["repair_turns_vs_raw_svg"] = "GO"
                elif ratio_frac >= Fraction(3, 2):
                    criteria_status["repair_turns_vs_raw_svg"] = "ITERATE"
                else:
                    criteria_status["repair_turns_vs_raw_svg"] = "KILL_OR_PIVOT"
        else:
            criteria_status["repair_turns_vs_raw_svg"] = "insufficient_data"

        fig_map = by_pack_tool.get("figure") or {}
        fig_s2d_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
        fig_d2_by_pair: dict[tuple[str, str], dict[str, Any]] = {}
        for item in fig_map.get("sculta-2d", []):
            pk = (item["task_id"], str(item["provider"]))
            fig_s2d_by_pair[pk] = item
        for item in fig_map.get("d2", []):
            pk = (item["task_id"], str(item["provider"]))
            fig_d2_by_pair[pk] = item

        if expected_figure_pairs is not None:
            all_pairs = expected_figure_pairs
        else:
            all_pairs = sorted(set(fig_s2d_by_pair.keys()) & set(fig_d2_by_pair.keys()))

        s2d_scores_by_pair: dict[tuple[str, str], list[float]] = {}
        d2_scores_by_pair: dict[tuple[str, str], list[float]] = {}
        missing_pairs: list[str] = []
        for pk in all_pairs:
            s_item = fig_s2d_by_pair.get(pk)
            d_item = fig_d2_by_pair.get(pk)
            s_ok = s_item is not None and s_item.get("status") == "completed"
            d_ok = d_item is not None and d_item.get("status") == "completed"
            s_vals = list(s_item.get("blind_scores", [])) if s_item is not None else []
            d_vals = list(d_item.get("blind_scores", [])) if d_item is not None else []
            s2d_scores_by_pair[pk] = s_vals
            d2_scores_by_pair[pk] = d_vals
            if not (s_ok and d_ok and s_vals and d_vals):
                missing_pairs.append(f"{pk[0]}__{pk[1]}")

        if all_pairs and not missing_pairs:
            fig_s2d_scores = [s for pk in all_pairs for s in s2d_scores_by_pair[pk]]
            fig_d2_scores = [s for pk in all_pairs for s in d2_scores_by_pair[pk]]
            raw_s_mean = statistics.mean(fig_s2d_scores)
            raw_d_mean = statistics.mean(fig_d2_scores)
            beats = raw_s_mean > raw_d_mean
            if raw_s_mean < 2.5:
                b_status = "KILL_OR_PIVOT"
            elif beats:
                b_status = "GO"
            else:
                b_status = "ITERATE"
            blind_vs_d2_figures = {
                "sculta_2d_mean": _finite_round(raw_s_mean, 2),
                "d2_mean": _finite_round(raw_d_mean, 2),
                "delta": _finite_round(raw_s_mean - raw_d_mean, 2),
                "beats_d2": beats,
                "sample_count": len(fig_s2d_scores) + len(fig_d2_scores),
                "paired_count": len(all_pairs),
                "missing_pairs": [],
                "status": b_status,
            }
            criteria_status["blind_vs_d2_figures"] = b_status
        else:
            blind_vs_d2_figures["paired_count"] = len(all_pairs) - len(missing_pairs)
            blind_vs_d2_figures["missing_pairs"] = missing_pairs
            criteria_status["blind_vs_d2_figures"] = "insufficient_data"
    else:
        criteria_status["structural_defect_rate"] = "insufficient_data"
        criteria_status["repair_turns_vs_raw_svg"] = "insufficient_data"
        criteria_status["blind_vs_d2_figures"] = "insufficient_data"

    if verify_artifacts and manifest_path is not None:
        criteria_status["evidence_integrity"] = "insufficient_data" if evidence_mismatches else "GO"

    statuses = list(criteria_status.values())
    if "KILL_OR_PIVOT" in statuses:
        diagnostic_gate_status = "KILL_OR_PIVOT"
    elif any(st == "insufficient_data" for st in statuses):
        diagnostic_gate_status = "INSUFFICIENT_DATA"
    elif "ITERATE" in statuses:
        diagnostic_gate_status = "ITERATE"
    elif statuses and all(st == "GO" for st in statuses):
        diagnostic_gate_status = "GO"
    else:
        diagnostic_gate_status = "INSUFFICIENT_DATA"

    if not verify_artifacts:
        certification_eligible = False
        gate_status = "UNVERIFIED_INFORMATIONAL"
    elif manifest_path is None:
        certification_eligible = False
        gate_status = "INSUFFICIENT_DATA"
    elif population_issues or has_error_status_run or evidence_mismatches:
        certification_eligible = False
        gate_status = "INSUFFICIENT_DATA"
    else:
        certification_eligible = diagnostic_gate_status != "INSUFFICIENT_DATA"
        gate_status = diagnostic_gate_status

    result: dict[str, Any] = {
        "suite": suite["suite"],
        "verification_mode": verification_mode,
        "population_mode": population_mode,
        "certification_eligible": certification_eligible,
        "gate_status": gate_status,
        "diagnostic_gate_status": diagnostic_gate_status,
        "incomplete_runs": incomplete_runs,
        "stale_transcripts": stale_transcripts,
        "duplicate_transcripts": duplicate_transcripts,
        "missing_manifest_runs": missing_manifest_runs,
        "duplicate_manifest_runs": duplicate_manifest_runs,
        "unexpected_manifest_runs": unexpected_manifest_runs,
        "status_mismatches": status_mismatches,
        "evidence_mismatches": evidence_mismatches,
        "structural_defect_rate_pct": structural_defect_rate_pct,
        "repair_turns_ratio_vs_raw_svg": repair_turns_ratio_vs_raw_svg,
        "repair_turns_ratio_status": repair_turns_ratio_status,
        "tokens_per_passing_artifact": tokens_per_passing_artifact,
        "blind_vs_d2_figures": blind_vs_d2_figures,
        "criteria_status": criteria_status,
        "tools": summary_by_tool,
        "by_provider": summary_by_provider,
        "by_pack": summary_by_pack,
    }
    if not verify_artifacts:
        result["cached_structural_defect_rate_pct"] = cached_structural_defect_rate_pct
        result["informational_gate_status"] = diagnostic_gate_status
    if systems_info is not None:
        result["systems_benchmark"] = systems_info
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Gate 2 multi-provider live agent panel driver, blind judge, and scorer."
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    # init
    p_init = sub.add_parser("init", help="Initialize a resumable Gate 2 panel manifest JSON.")
    p_init.add_argument("--suite", type=Path, default=None)
    p_init.add_argument(
        "--subset",
        choices=("smoke-5", "stratified-10", "full-25"),
        default="stratified-10",
    )
    p_init.add_argument(
        "--tasks",
        nargs="+",
        default=None,
        help="Explicit task IDs (comma- or space-separated).",
    )
    p_init.add_argument("--providers", nargs="+", default=list(PROVIDERS))
    p_init.add_argument("--tier", choices=("flagship", "fast"), default="flagship")
    p_init.add_argument("--effort", choices=("low", "medium", "high"), default=None)
    p_init.add_argument("--claude-model", default=None)
    p_init.add_argument("--codex-model", default=None)
    p_init.add_argument("--agy-model", default=None)
    p_init.add_argument("--reuse-baselines", type=Path, default=None)
    p_init.add_argument("--reuse-tools", nargs="+", default=list(BASELINE_TOOLS))
    p_init.add_argument("--allow-cross-tier-baselines", action="store_true")
    p_init.add_argument("--fonts-dir", type=Path, default=DEFAULT_BUNDLED_FONTS_DIR)
    p_init.add_argument("--force", action="store_true", help="Overwrite an existing panel directory.")
    p_init.add_argument("--out", type=Path, default=None)
    p_init.add_argument("--out-dir", type=Path, default=None)

    # run
    p_run = sub.add_parser("run", help="Execute pending Gate 2 runs in isolated sandboxes.")
    p_run.add_argument("--manifest", type=Path, required=True)
    p_run.add_argument("--provider", nargs="+", default=None)
    p_run.add_argument("--task", nargs="+", default=None)
    p_run.add_argument("--tool", nargs="+", default=None)
    p_run.add_argument("--timeout-sec", type=int, default=300)
    p_run.add_argument("--work-root", type=Path, default=None)
    p_run.add_argument(
        "--codex-sandbox",
        choices=("bypass", "workspace-write", "danger-full-access"),
        default="bypass",
    )
    p_run.add_argument("--sculta-bin", type=Path, default=None)
    p_run.add_argument("--d2-bin", type=Path, default=None)
    p_run.add_argument("--resvg-bin", type=Path, default=None)
    p_run.add_argument("--fonts-dir", type=Path, default=None)
    p_run.add_argument("--effort", choices=("low", "medium", "high"), default=None)
    p_run.add_argument("--max-budget-usd", type=float, default=None)
    p_run.add_argument("--parallel-providers", action="store_true")
    p_run.add_argument("--rerun-failed", action="store_true")
    p_run.add_argument("--force", action="store_true")
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--keep-sandbox", action="store_true")

    # check-wave
    p_wave = sub.add_parser(
        "check-wave",
        help="Fail-fast wave verification gate before dispatching downstream waves.",
    )
    p_wave.add_argument("--manifest", type=Path, required=True)
    p_wave.add_argument("--tool", nargs="+", default=None)
    p_wave.add_argument("--task", nargs="+", default=None)
    p_wave.add_argument("--provider", nargs="+", default=None)
    p_wave.add_argument("--min-pass-count", type=int, default=None)
    p_wave.add_argument("--min-pass-rate", type=float, default=None)
    p_wave.add_argument("--max-timeouts", type=int, default=0)
    p_wave.add_argument("--max-errors", type=int, default=0)
    p_wave.add_argument("--allow-degenerate", action="store_true")

    # reparse
    p_reparse = sub.add_parser(
        "reparse",
        help="Offline re-parse saved logs and re-grade saved artifacts without LLM calls.",
    )
    p_reparse.add_argument("--manifest", type=Path, required=True)
    p_reparse.add_argument("--resvg-bin", type=Path, default=None)
    p_reparse.add_argument("--fonts-dir", type=Path, default=DEFAULT_BUNDLED_FONTS_DIR)

    # judge
    p_judge = sub.add_parser(
        "judge",
        help="Build scrubbed blind PNG review bundles and run non-author judges.",
    )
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
    p_judge.add_argument("--seed", default=DEFAULT_BLIND_SEED)
    p_judge.add_argument("--force", action="store_true")
    p_judge.add_argument("--dry-run", action="store_true")

    # score
    p_score = sub.add_parser(
        "score",
        help="Aggregate verified transcripts into Gate 2 Go/Iterate/Kill report.",
    )
    p_score.add_argument("--manifest", type=Path, default=None)
    p_score.add_argument("--suite", type=Path, default=DEFAULT_SUITE_25)
    p_score.add_argument("--transcripts", type=Path, default=None)
    p_score.add_argument("--systems-report", type=Path, default=None)
    p_score.add_argument("--fonts-dir", type=Path, default=DEFAULT_BUNDLED_FONTS_DIR)
    p_score.add_argument("--no-verify", action="store_true")
    p_score.add_argument("--out", type=Path, default=None)

    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2

    try:
        if args.cmd == "init":
            if args.out is not None and args.out_dir is not None:
                raise ValueError("pass either --out or --out-dir, not both")
            if args.out_dir is not None:
                out_path = args.out_dir / "manifest.json"
            elif args.out is not None:
                out_path = args.out
            else:
                out_path = ROOT / "runs" / "gate2_panel" / "manifest.json"

            suite_path = args.suite
            if suite_path is None:
                suite_path = DEFAULT_SUITE_SMOKE if args.subset == "smoke-5" and not args.tasks else DEFAULT_SUITE_25

            if args.reuse_baselines is not None and _is_same_dir(out_path.parent, args.reuse_baselines.parent):
                raise ValueError(
                    f"--out and --reuse-baselines cannot share panel directory `{out_path.resolve().parent}`"
                )

            panel_dir = out_path.parent
            panel_subdirs = ("transcripts", "artifacts", "renders", "blind", "logs")
            non_empty = out_path.exists() or any(
                (panel_dir / sd).is_dir() and any((panel_dir / sd).iterdir())
                for sd in panel_subdirs
            )
            if non_empty and not args.force:
                raise ValueError(
                    f"panel directory `{panel_dir}` already exists or is non-empty; pass --force to overwrite"
                )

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
                suite_path=suite_path,
                subset=args.subset,
                explicit_tasks=args.tasks,
                providers=args.providers,
                provider_models=overrides or None,
                tier=args.tier,
                effort=args.effort,
            )
            if args.reuse_baselines is not None:
                reused = reuse_baselines_from_manifest(
                    out_path,
                    args.reuse_baselines,
                    tools=tuple(args.reuse_tools),
                    allow_model_mismatch=args.allow_cross_tier_baselines,
                    target_manifest=manifest,
                    fonts_dir=args.fonts_dir,
                )
                print(
                    f"Initialized Gate 2 panel manifest (tier={args.tier}, subset={args.subset}, "
                    f"{len(manifest['tasks'])} tasks x {len(manifest['providers'])} providers = "
                    f"{len(manifest['runs'])} runs) -> {out_path}"
                )
                print(json.dumps({"reused_baselines": reused}, indent=2, allow_nan=False))
                return 0
            if args.force:
                for sd in panel_subdirs:
                    sdp = panel_dir / sd
                    if sdp.exists():
                        shutil.rmtree(sdp)
            _atomic_write_json(out_path, manifest)
            print(
                f"Initialized Gate 2 panel manifest (tier={args.tier}, subset={args.subset}, "
                f"{len(manifest['tasks'])} tasks x {len(manifest['providers'])} providers = "
                f"{len(manifest['runs'])} runs) -> {out_path}"
            )
            return 0

        if args.cmd == "run":
            res = run_panel_entries(
                manifest_path=args.manifest,
                providers=args.provider,
                tasks=args.task,
                tools=args.tool,
                timeout_sec=args.timeout_sec,
                work_root=args.work_root,
                codex_sandbox=args.codex_sandbox,
                sculta_bin=args.sculta_bin,
                d2_bin=args.d2_bin,
                resvg_bin=args.resvg_bin,
                fonts_dir=args.fonts_dir,
                effort=args.effort,
                max_budget_usd=args.max_budget_usd,
                parallel_providers=args.parallel_providers,
                rerun_failed=args.rerun_failed,
                force=args.force,
                dry_run=args.dry_run,
                keep_sandbox=args.keep_sandbox,
            )
            print(json.dumps(res, indent=2, allow_nan=False))
            return 0

        if args.cmd == "check-wave":
            res = check_wave_entries(
                manifest_path=args.manifest,
                tools=args.tool,
                tasks=args.task,
                providers=args.provider,
                min_pass_count=args.min_pass_count,
                min_pass_rate=args.min_pass_rate,
                max_timeouts=args.max_timeouts,
                max_errors=args.max_errors,
                allow_degenerate=args.allow_degenerate,
            )
            print(json.dumps(res, indent=2, allow_nan=False))
            return 0 if res["ok"] else 3

        if args.cmd == "reparse":
            res = reparse_panel_entries(
                args.manifest,
                resvg_bin=args.resvg_bin,
                fonts_dir=args.fonts_dir,
            )
            print(json.dumps(res, indent=2, allow_nan=False))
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
                seed=args.seed,
                force=args.force,
                dry_run=args.dry_run,
            )
            print(json.dumps(res, indent=2, allow_nan=False))
            return 0 if res.get("errors", 0) == 0 else 3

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
                raise ValueError("pass --manifest or --transcripts <dir>")

            report = aggregate_agent_panel(
                suite_path,
                transcripts_dir,
                manifest_path=args.manifest,
                verify_artifacts=not args.no_verify,
                systems_report_path=args.systems_report,
                fonts_dir=args.fonts_dir,
            )
            rendered = json.dumps(report, indent=2, allow_nan=False) + "\n"
            if args.out is not None:
                _atomic_write_json(args.out, report)
            print(rendered, end="")
            return 0 if report["gate_status"] in ("GO", "ITERATE") else 3

    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        AttributeError,
        json.JSONDecodeError,
        PermissionError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
