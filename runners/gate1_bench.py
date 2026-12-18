#!/usr/bin/env python3
"""Gate 1 comparative benchmark harness: `Sculta-Doc` vs. Headless Chrome & `python-pptx`.

Measures real wall-clock latency (warm persistent MCP + cold CLI), Peak RSS,
binary/dependency footprint, source token counts, and independent external oracle
verdicts (`oracles/pdf_oracle.py` & `oracles/pptx_oracle.py`) across all 20 tasks.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from oracles.pdf_oracle import grade_pdf  # noqa: E402
from oracles.pptx_oracle import grade_pptx  # noqa: E402


def estimate_tokens(text: str) -> int:
    byte_est = (len(text.encode("utf-8")) + 2) // 3
    lexical = len(re.findall(r"[A-Za-z0-9_]+|[^\s]", text))
    return max(byte_est, lexical)


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, round((len(s) - 1) * p))
    return s[idx]


def find_sculta_bin(explicit: Path | None) -> Path:
    if explicit is not None:
        if not explicit.is_file():
            raise FileNotFoundError(f"sculta-doc binary not found: {explicit}")
        return explicit
    candidates = [
        ROOT.parent / "sculta-doc" / "target" / "release" / "sculta-doc",
        ROOT.parent / "sculta-doc" / "target" / "debug" / "sculta-doc",
    ]
    for c in candidates:
        if c.is_file():
            return c
    which = shutil.which("sculta-doc")
    if which:
        return Path(which)
    raise FileNotFoundError("could not locate sculta-doc binary; pass --sculta-bin")


def find_chrome_bin(explicit: Path | None) -> Path:
    if explicit is not None:
        if not explicit.is_file():
            raise FileNotFoundError(f"chrome binary not found: {explicit}")
        return explicit
    candidates = [
        Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
        Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ]
    for c in candidates:
        if c is None:
            continue
        p = Path(c)
        if p.is_file():
            return p
    raise FileNotFoundError("could not locate headless Chrome/Chromium binary")


def dir_size_mb(path: Path) -> float:
    if path.is_file():
        return round(path.stat().st_size / (1024.0 * 1024.0), 2)
    if not path.is_dir():
        return 0.0
    total = 0
    for root, _, files in os.walk(path):
        for fname in files:
            fpath = Path(root) / fname
            if not fpath.is_symlink():
                try:
                    total += fpath.stat().st_size
                except OSError:
                    pass
    return round(total / (1024.0 * 1024.0), 2)


def run_timed_rss(cmd: list[str]) -> tuple[int, str, str, float, float]:
    """Runs `cmd` wrapped with `/usr/bin/time` and returns `(rc, stdout, stderr, ms, rss_mb)`."""
    sys_name = platform.system()
    time_bin = Path("/usr/bin/time")
    if time_bin.is_file() and sys_name == "Darwin":
        wrapped = [str(time_bin), "-l", *cmd]
    elif time_bin.is_file() and sys_name == "Linux":
        wrapped = [str(time_bin), "-v", *cmd]
    else:
        wrapped = cmd

    t0 = time.perf_counter()
    proc = subprocess.run(wrapped, capture_output=True, text=True, check=False)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    rss_mb = 0.0
    if sys_name == "Darwin":
        m = re.search(r"(\d+)\s+maximum resident set size", proc.stderr)
        if m:
            rss_mb = int(m.group(1)) / (1024.0 * 1024.0)
    elif sys_name == "Linux":
        m = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", proc.stderr)
        if m:
            rss_mb = int(m.group(1)) / 1024.0

    return proc.returncode, proc.stdout, proc.stderr, elapsed_ms, rss_mb


def ensure_pptx_venv(venv_dir: Path) -> Path:
    py_bin = venv_dir / "bin" / "python3"
    if py_bin.is_file():
        probe = subprocess.run(
            [str(py_bin), "-c", "import pptx"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0:
            return py_bin

    venv_dir.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["uv", "venv", str(venv_dir)], check=True)
    subprocess.run(
        ["uv", "pip", "install", "--python", str(py_bin), "python-pptx"],
        check=True,
    )
    return py_bin


class McpClient:
    """Minimal line-delimited JSON-RPC 2.0 client over `sculta-doc mcp --root ...`."""

    def __init__(self, sculta_bin: Path, root_dir: Path) -> None:
        self.proc = subprocess.Popen(
            [str(sculta_bin), "mcp", "--root", str(root_dir)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        self._id = 0

    def request(self, method: str, params: dict | None = None) -> tuple[dict, float]:
        assert self.proc.stdin is not None
        assert self.proc.stdout is not None
        self._id += 1
        msg = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            msg["params"] = params
        line = json.dumps(msg, separators=(",", ":")) + "\n"
        t0 = time.perf_counter()
        self.proc.stdin.write(line)
        self.proc.stdin.flush()
        resp_line = self.proc.stdout.readline()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        if not resp_line:
            stderr = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"MCP server closed unexpectedly: {stderr}")
        return json.loads(resp_line), elapsed_ms

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.wait(timeout=10)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate 1 20-task comparative benchmark runner.")
    parser.add_argument(
        "--suite",
        type=Path,
        default=ROOT / "suites" / "gate1_doc_20.json",
        help="Path to Gate 1 suite JSON",
    )
    parser.add_argument("--sculta-bin", type=Path, default=None)
    parser.add_argument("--chrome-bin", type=Path, default=None)
    parser.add_argument("--warm-runs", type=int, default=5)
    parser.add_argument("--baseline-runs", type=int, default=3)
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / "results" / "gate1_doc_20_report.json",
    )
    args = parser.parse_args(argv)

    suite = json.loads(args.suite.read_text(encoding="utf-8"))
    tasks = suite["tasks"]
    sculta_bin = find_sculta_bin(args.sculta_bin)
    chrome_bin = find_chrome_bin(args.chrome_bin)
    pptx_venv = ROOT / "runs" / ".pptx-venv"
    pptx_py = ensure_pptx_venv(pptx_venv)

    sculta_fixtures_root = ROOT / "fixtures" / "gate1" / "sculta"
    sculta_disk_mb = dir_size_mb(sculta_bin)
    chrome_app = chrome_bin.parent.parent.parent
    chrome_disk_mb = (
        dir_size_mb(chrome_app)
        if chrome_app.suffix == ".app"
        else dir_size_mb(chrome_bin)
    )
    pptx_disk_mb = dir_size_mb(pptx_venv)

    mcp = McpClient(sculta_bin, sculta_fixtures_root)
    try:
        mcp.request("initialize")
        tools_list, _ = mcp.request("tools/list")
        tools_serialized = json.dumps(
            tools_list["result"]["tools"], separators=(",", ":")
        )
        mcp_schema_tokens = estimate_tokens(tools_serialized)

        task_results = []
        agg_sculta_warm: list[float] = []
        agg_sculta_cold: list[float] = []
        agg_sculta_rss: list[float] = []
        agg_chrome_pdf: list[float] = []
        agg_chrome_proof: list[float] = []
        agg_chrome_rss: list[float] = []
        agg_pptx_ms: list[float] = []
        agg_pptx_rss: list[float] = []

        cat_stats = defaultdict(
            lambda: {
                "tasks": 0,
                "sculta_oracle_ok": 0,
                "chrome_oracle_ok": 0,
                "pptx_oracle_ok": 0,
            }
        )

        with tempfile.TemporaryDirectory(prefix="sculta_gate1_run_") as tmpdir:
            work = Path(tmpdir)
            chrome_profile = work / "chrome_profile"
            chrome_profile.mkdir(parents=True, exist_ok=True)

            for task in tasks:
                tid = task["id"]
                cat = task["category"]
                cat_stats[cat]["tasks"] += 1

                typ_path = ROOT / task["sculta_fixture"]
                html_path = ROOT / task["html_fixture"]
                pptx_script = ROOT / task["pptx_fixture"]

                typ_src = typ_path.read_text(encoding="utf-8")
                html_src = html_path.read_text(encoding="utf-8")
                pptx_src = pptx_script.read_text(encoding="utf-8")

                sculta_tokens = estimate_tokens(typ_src)
                html_tokens = estimate_tokens(html_src)
                pptx_tokens = estimate_tokens(pptx_src)

                # --- 1A. Sculta-Doc Warm Persistent MCP ---
                mcp_pdf = work / f"{tid}_mcp.pdf"
                mcp_grid = work / f"{tid}_mcp_grid.png"
                eval_args = {
                    "code": typ_src,
                    "strict": True,
                    "lint": True,
                    "out": [str(mcp_pdf), str(mcp_grid)],
                    "pages": "grid",
                    "size": 1200,
                }
                # Warmup call
                warm0, _ = mcp.request("tools/call", {"name": "eval", "arguments": eval_args})
                if warm0["result"]["isError"]:
                    raise RuntimeError(f"Sculta warmup failed on {tid}: {warm0}")

                warm_times: list[float] = []
                last_resp = warm0
                for _ in range(args.warm_runs):
                    last_resp, dt = mcp.request(
                        "tools/call", {"name": "eval", "arguments": eval_args}
                    )
                    warm_times.append(dt)
                has_inline_png = any(
                    blk.get("type") == "image"
                    for blk in last_resp["result"].get("content", [])
                )
                sculta_internal_ok = (not last_resp["result"]["isError"]) and has_inline_png

                # --- 1B. Sculta-Doc Cold CLI ---
                cold_times: list[float] = []
                cold_rss_list: list[float] = []
                for r in range(args.baseline_runs):
                    c_pdf = work / f"{tid}_cold_{r}.pdf"
                    c_grid = work / f"{tid}_cold_{r}_grid.png"
                    rc, _out, err_s, c_ms, c_rss = run_timed_rss(
                        [
                            str(sculta_bin),
                            "eval",
                            str(typ_path),
                            "--out",
                            str(c_pdf),
                            "--out",
                            str(c_grid),
                            "--pages",
                            "grid",
                            "--size",
                            "1200",
                        ]
                    )
                    if rc != 0:
                        raise RuntimeError(f"Sculta cold CLI failed on {tid} (rc={rc}): {err_s}")
                    cold_times.append(c_ms)
                    if c_rss > 0:
                        cold_rss_list.append(c_rss)

                sculta_oracle = grade_pdf(
                    mcp_pdf,
                    min_pages=task["min_pages"],
                    required_terms=task["required_terms"],
                    min_font_pt=task["min_font_pt"],
                    check_pixels=True,
                )
                if sculta_oracle["ok"]:
                    cat_stats[cat]["sculta_oracle_ok"] += 1

                # --- 2. Headless Chrome HTML->PDF (+ pdftoppm PNG proof) ---
                chrome_pdf_times: list[float] = []
                chrome_proof_times: list[float] = []
                chrome_rss_list: list[float] = []
                final_chrome_pdf = work / f"{tid}_chrome_{args.baseline_runs - 1}.pdf"
                for r in range(args.baseline_runs):
                    ch_pdf = work / f"{tid}_chrome_{r}.pdf"
                    rc, _out, err_s, ch_ms, ch_rss = run_timed_rss(
                        [
                            str(chrome_bin),
                            "--headless=new",
                            "--disable-gpu",
                            "--no-pdf-header-footer",
                            "--no-first-run",
                            f"--user-data-dir={chrome_profile}",
                            f"--print-to-pdf={ch_pdf}",
                            html_path.resolve().as_uri(),
                        ]
                    )
                    if rc != 0 or not ch_pdf.is_file():
                        raise RuntimeError(f"Chrome failed on {tid} (rc={rc}): {err_s}")
                    ppm_prefix = work / f"{tid}_chrome_proof_{r}"
                    t_ppm0 = time.perf_counter()
                    subprocess.run(
                        ["pdftoppm", "-png", "-r", "96", str(ch_pdf), str(ppm_prefix)],
                        capture_output=True,
                        check=True,
                    )
                    ppm_ms = (time.perf_counter() - t_ppm0) * 1000.0
                    chrome_pdf_times.append(ch_ms)
                    chrome_proof_times.append(ch_ms + ppm_ms)
                    if ch_rss > 0:
                        chrome_rss_list.append(ch_rss)

                chrome_oracle = grade_pdf(
                    final_chrome_pdf,
                    min_pages=task["min_pages"],
                    required_terms=task["required_terms"],
                    min_font_pt=task["min_font_pt"],
                    check_pixels=True,
                )
                if chrome_oracle["ok"]:
                    cat_stats[cat]["chrome_oracle_ok"] += 1

                # --- 3. python-pptx ---
                pptx_times: list[float] = []
                pptx_rss_list: list[float] = []
                final_pptx = work / f"{tid}_{args.baseline_runs - 1}.pptx"
                for r in range(args.baseline_runs):
                    out_pptx = work / f"{tid}_{r}.pptx"
                    rc, _out, err_s, p_ms, p_rss = run_timed_rss(
                        [str(pptx_py), str(pptx_script), str(out_pptx)]
                    )
                    if rc != 0 or not out_pptx.is_file():
                        raise RuntimeError(f"python-pptx failed on {tid} (rc={rc}): {err_s}")
                    pptx_times.append(p_ms)
                    if p_rss > 0:
                        pptx_rss_list.append(p_rss)

                pptx_oracle = grade_pptx(
                    final_pptx,
                    min_pages=task["min_pages"],
                    required_terms=task["required_terms"],
                    min_font_pt=task["min_font_pt"],
                )
                if pptx_oracle["ok"]:
                    cat_stats[cat]["pptx_oracle_ok"] += 1

                agg_sculta_warm.extend(warm_times)
                agg_sculta_cold.extend(cold_times)
                agg_sculta_rss.extend(cold_rss_list)
                agg_chrome_pdf.extend(chrome_pdf_times)
                agg_chrome_proof.extend(chrome_proof_times)
                agg_chrome_rss.extend(chrome_rss_list)
                agg_pptx_ms.extend(pptx_times)
                agg_pptx_rss.extend(pptx_rss_list)

                task_results.append(
                    {
                        "id": tid,
                        "category": cat,
                        "format": task["format"],
                        "sculta_doc": {
                            "internal_ok": sculta_internal_ok,
                            "oracle_ok": sculta_oracle["ok"],
                            "oracle_errors": sculta_oracle["errors"],
                            "warm_p50_ms": round(percentile(warm_times, 0.50), 2),
                            "warm_p95_ms": round(percentile(warm_times, 0.95), 2),
                            "cold_p50_ms": round(percentile(cold_times, 0.50), 2),
                            "peak_rss_mb": round(max(cold_rss_list) if cold_rss_list else 0.0, 2),
                            "source_tokens": sculta_tokens,
                        },
                        "chrome_html_pdf": {
                            "oracle_ok": chrome_oracle["ok"],
                            "oracle_errors": chrome_oracle["errors"],
                            "pdf_p50_ms": round(percentile(chrome_pdf_times, 0.50), 2),
                            "pdf_plus_png_p50_ms": round(percentile(chrome_proof_times, 0.50), 2),
                            "peak_rss_mb": round(max(chrome_rss_list) if chrome_rss_list else 0.0, 2),
                            "source_tokens": html_tokens,
                        },
                        "python_pptx": {
                            "oracle_ok": pptx_oracle["ok"],
                            "oracle_errors": pptx_oracle["errors"],
                            "p50_ms": round(percentile(pptx_times, 0.50), 2),
                            "peak_rss_mb": round(max(pptx_rss_list) if pptx_rss_list else 0.0, 2),
                            "source_tokens": pptx_tokens,
                        },
                    }
                )
    finally:
        mcp.close()

    total = len(tasks)
    sculta_pass = sum(1 for t in task_results if t["sculta_doc"]["oracle_ok"])
    chrome_pass = sum(1 for t in task_results if t["chrome_html_pdf"]["oracle_ok"])
    pptx_pass = sum(1 for t in task_results if t["python_pptx"]["oracle_ok"])

    sculta_warm_p50 = percentile(agg_sculta_warm, 0.50)
    sculta_warm_p95 = percentile(agg_sculta_warm, 0.95)
    sculta_cold_p50 = percentile(agg_sculta_cold, 0.50)
    chrome_pdf_p50 = percentile(agg_chrome_pdf, 0.50)
    chrome_proof_p50 = percentile(agg_chrome_proof, 0.50)
    pptx_p50 = percentile(agg_pptx_ms, 0.50)

    mean_sculta_tok = statistics.mean(t["sculta_doc"]["source_tokens"] for t in task_results)
    mean_html_tok = statistics.mean(t["chrome_html_pdf"]["source_tokens"] for t in task_results)
    mean_pptx_tok = statistics.mean(t["python_pptx"]["source_tokens"] for t in task_results)

    summary = {
        "tasks_total": total,
        "mcp_schema_tokens": mcp_schema_tokens,
        "sculta_doc": {
            "oracle_passed": sculta_pass,
            "oracle_pass_rate_pct": round((sculta_pass / total) * 100.0, 2),
            "warm_p50_ms": round(sculta_warm_p50, 2),
            "warm_p95_ms": round(sculta_warm_p95, 2),
            "cold_p50_ms": round(sculta_cold_p50, 2),
            "cold_p95_ms": round(percentile(agg_sculta_cold, 0.95), 2),
            "median_peak_rss_mb": round(statistics.median(agg_sculta_rss) if agg_sculta_rss else 0.0, 2),
            "max_peak_rss_mb": round(max(agg_sculta_rss) if agg_sculta_rss else 0.0, 2),
            "disk_mb": sculta_disk_mb,
            "mean_source_tokens": round(mean_sculta_tok, 1),
        },
        "chrome_html_pdf": {
            "oracle_passed": chrome_pass,
            "oracle_pass_rate_pct": round((chrome_pass / total) * 100.0, 2),
            "pdf_p50_ms": round(chrome_pdf_p50, 2),
            "pdf_p95_ms": round(percentile(agg_chrome_pdf, 0.95), 2),
            "pdf_plus_png_p50_ms": round(chrome_proof_p50, 2),
            "pdf_plus_png_p95_ms": round(percentile(agg_chrome_proof, 0.95), 2),
            "median_peak_rss_mb": round(statistics.median(agg_chrome_rss) if agg_chrome_rss else 0.0, 2),
            "max_peak_rss_mb": round(max(agg_chrome_rss) if agg_chrome_rss else 0.0, 2),
            "disk_mb": chrome_disk_mb,
            "mean_source_tokens": round(mean_html_tok, 1),
        },
        "python_pptx": {
            "oracle_passed": pptx_pass,
            "oracle_pass_rate_pct": round((pptx_pass / total) * 100.0, 2),
            "p50_ms": round(pptx_p50, 2),
            "p95_ms": round(percentile(agg_pptx_ms, 0.95), 2),
            "median_peak_rss_mb": round(statistics.median(agg_pptx_rss) if agg_pptx_rss else 0.0, 2),
            "max_peak_rss_mb": round(max(agg_pptx_rss) if agg_pptx_rss else 0.0, 2),
            "disk_mb": pptx_disk_mb,
            "mean_source_tokens": round(mean_pptx_tok, 1),
        },
        "ratios": {
            "warm_speedup_vs_chrome_pdf": round(chrome_pdf_p50 / max(0.01, sculta_warm_p50), 2),
            "warm_speedup_vs_chrome_pdf_plus_png": round(
                chrome_proof_p50 / max(0.01, sculta_warm_p50), 2
            ),
            "cold_speedup_vs_chrome_pdf_plus_png": round(
                chrome_proof_p50 / max(0.01, sculta_cold_p50), 2
            ),
            "warm_speedup_vs_python_pptx": round(pptx_p50 / max(0.01, sculta_warm_p50), 2),
            "html_to_sculta_source_token_ratio": round(mean_html_tok / mean_sculta_tok, 2),
            "pptx_to_sculta_source_token_ratio": round(mean_pptx_tok / mean_sculta_tok, 2),
        },
        "by_category": dict(cat_stats),
    }

    report = {
        "suite": suite["suite"],
        "version": suite.get("version"),
        "environment": {
            "system": platform.system(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "sculta_bin": str(sculta_bin),
            "chrome_bin": str(chrome_bin),
            "warm_runs_per_task": args.warm_runs,
            "baseline_runs_per_task": args.baseline_runs,
        },
        "summary": summary,
        "tasks": task_results,
    }

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(
        f"Gate 1 Summary ({total} tasks): "
        f"Sculta-Doc warm p50={summary['sculta_doc']['warm_p50_ms']}ms "
        f"({summary['ratios']['warm_speedup_vs_chrome_pdf_plus_png']}x faster than Chrome PDF+PNG), "
        f"oracle pass: Sculta {sculta_pass}/{total}, Chrome {chrome_pass}/{total}, python-pptx {pptx_pass}/{total}."
    )
    print(f"Report written to {args.out}")
    return 0 if sculta_pass == total else 3


if __name__ == "__main__":
    raise SystemExit(main())
