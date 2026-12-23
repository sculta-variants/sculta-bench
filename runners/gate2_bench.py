#!/usr/bin/env python3
"""Gate 2 comparative systems benchmark harness: `Sculta-2D` vs. `raw-svg`, `d2`, `dot`, `python-ezdxf`.

Measures real wall-clock latency (warm persistent MCP + cold CLI), Peak RSS,
disk footprint, MCP schema & `grammar` topic token counts, source token counts,
`.sculta-meta.json` sidecar validity across all requested export formats, and
independent external oracle verdicts (`oracles/svg_oracle.py` & `oracles/dxf_oracle.py`)
across all Gate 2 tasks.

Exit codes:
- `0`: `sculta-2d` achieved 100% internal execution pass, 0 warm/cold failed runs,
  100% SVG oracle pass, 100% `cad2d` DXF oracle pass, and 100% valid sidecars.
- `2`: CLI/IO error, invalid numeric flags, malformed suite, missing fixtures/assets,
  missing fonts or required external binaries/dependencies, or oracle infrastructure failure.
- `3`: `sculta-2d` warmup/crash/timeout, warm/cold run failure, SVG oracle, DXF oracle,
  or sidecar failure.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import math
import os
import platform
import re
import selectors
import shutil
import signal
import stat
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape as xml_escape

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from oracles import svg_oracle  # noqa: E402
from oracles.dxf_oracle import grade_dxf  # noqa: E402
from oracles.svg_oracle import DEFAULT_BUNDLED_FONTS_DIR, grade_svg  # noqa: E402

VALID_PACKS = ("figure", "arch", "plan", "cad2d", "wire")
_LEXICAL_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+|[^\s]")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_DOT_FONT_PROBE_GRAPH = 'digraph G { node [fontname="IBM Plex Sans"]; a; }\n'
_DOT_RESOLVED_RE = re.compile(r"resolved to:\s*(.+)")
_BASELINES = ("raw_svg", "d2", "dot", "python_ezdxf")
_METHODOLOGY_NOTE = (
    "Percentiles use nearest-rank (round-half-even). Speedup ratios are computed "
    "against task-ID-matched pooled p50 latencies (warm and cold separately). "
    "sculta_2d CAD timings include SVG+PNG+DXF exports plus 3 .sculta-meta.json "
    "sidecars, whereas python_ezdxf emits DXF only. Structural oracle failures whose "
    "renders succeeded remain in timing pools; execution/timeout failures are excluded."
)


class MissingToolError(RuntimeError):
    """Raised when a required external binary or Python package is unavailable."""


class WarmupFailedError(RuntimeError):
    """Raised when `sculta-2d` fails its initial strict warmup eval."""


class ScultaCrashError(RuntimeError):
    """Raised when `sculta-2d` crashes, returns invalid JSON, or times out."""


def count_lexical_tokens(text: str) -> int:
    """Count lexical tokens identically to `sculta-2d/crates/sculta-2d/src/topics.rs`."""
    return len(_LEXICAL_TOKEN_RE.findall(text))


def estimate_tokens(text: str) -> int:
    """Conservative token estimator matching `sculta-core`'s `estimate_schema_tokens`."""
    byte_est = (len(text.encode("utf-8")) + 2) // 3
    lexical = count_lexical_tokens(text)
    return max(byte_est, lexical)


def percentile(values: list[float], p: float) -> float:
    """Return the p-th percentile using nearest-rank (round-half-even)."""
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, max(0, round((len(s) - 1) * p)))
    return s[idx]


def find_sculta_bin(explicit: Path | None) -> Path:
    if explicit is not None:
        if not explicit.is_file():
            raise FileNotFoundError(f"sculta-2d binary not found: {explicit}")
        if not os.access(explicit, os.X_OK):
            raise PermissionError(f"sculta-2d binary is not executable: {explicit}")
        return explicit.resolve()
    candidates = [
        ROOT.parent / "sculta-2d" / "target" / "release" / "sculta-2d",
        ROOT.parent / "sculta-2d" / "target" / "debug" / "sculta-2d",
    ]
    for c in candidates:
        if c.is_file() and os.access(c, os.X_OK):
            return c.resolve()
    which = shutil.which("sculta-2d")
    if which:
        return Path(which).resolve()
    raise MissingToolError("could not locate executable sculta-2d binary; pass --sculta-bin")


def dir_size_mb(path: Path) -> float:
    """Measure regular-file disk footprint in MiB with `(st_dev, st_ino)` deduplication."""
    seen: set[tuple[int, int]] = set()
    total = 0

    def _accumulate(p: Path) -> None:
        nonlocal total
        try:
            st = p.stat()
        except OSError:
            return
        if not stat.S_ISREG(st.st_mode):
            return
        key = (st.st_dev, st.st_ino)
        if key in seen:
            return
        seen.add(key)
        total += st.st_size

    if path.is_file():
        _accumulate(path)
        return round(total / (1024.0 * 1024.0), 2)
    if not path.is_dir():
        return 0.0

    for root, _, files in os.walk(path):
        for fname in files:
            fpath = Path(root) / fname
            if not fpath.is_symlink():
                _accumulate(fpath)
    return round(total / (1024.0 * 1024.0), 2)


def bin_disk_mb(binary: str | Path | None) -> float:
    if binary is None:
        return 0.0
    p = Path(binary)
    if p.exists():
        return dir_size_mb(p.resolve())
    which = shutil.which(str(binary))
    if not which:
        return 0.0
    return dir_size_mb(Path(which).resolve())


def collect_disk_mb(sculta_bin: Path | None) -> dict[str, Any]:
    """Collect measured executable and package-directory disk footprints."""
    python_bin_mb = bin_disk_mb(Path(sys.executable).resolve())
    ezdxf_pkg_mb: float | None
    python_ezdxf_mb: float | None
    try:
        import ezdxf

        ezdxf_file = getattr(ezdxf, "__file__", None)
        if ezdxf_file:
            ezdxf_pkg_mb = dir_size_mb(Path(ezdxf_file).resolve().parent)
            python_ezdxf_mb = round(python_bin_mb + ezdxf_pkg_mb, 2)
        else:
            ezdxf_pkg_mb = None
            python_ezdxf_mb = None
    except ImportError:
        ezdxf_pkg_mb = None
        python_ezdxf_mb = None

    return {
        "footprint_mode": "executable_plus_package_dir",
        "sculta_2d_bin_mb": bin_disk_mb(sculta_bin),
        "resvg_bin_mb": bin_disk_mb("resvg"),
        "d2_bin_mb": bin_disk_mb("d2"),
        "graphviz_dot_bin_mb": bin_disk_mb("dot"),
        "python_bin_mb": python_bin_mb,
        "ezdxf_pkg_mb": ezdxf_pkg_mb,
        "python_ezdxf_mb": python_ezdxf_mb,
    }


def build_dot_env(tmp_dir: Path, fonts_dir: Path) -> dict[str, str]:
    """Write a minimal fontconfig pinning Graphviz `dot` to `fonts_dir`."""
    conf_path = tmp_dir / "fonts.conf"
    escaped_dir = xml_escape(str(fonts_dir))
    conf_path.write_text(
        '<?xml version="1.0"?>\n'
        '<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">\n'
        "<fontconfig>\n"
        f"  <dir>{escaped_dir}</dir>\n"
        "</fontconfig>\n",
        encoding="utf-8",
    )
    return {
        **os.environ,
        "FONTCONFIG_FILE": str(conf_path),
        "PANGOCAIRO_BACKEND": "fc",
    }


def _kill_process_group(proc: subprocess.Popen) -> None:
    # The leader may already have exited while helpers still own the pipes.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _run_captured(
    cmd: list[str], *, timeout: float, env: dict[str, str] | None, stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    with subprocess.Popen(
        cmd, start_new_session=True, env=env, text=True,
        stdin=subprocess.PIPE if stdin is not None else None,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    ) as proc:
        try:
            stdout, stderr = proc.communicate(input=stdin, timeout=timeout)
        except BaseException:
            # Includes TimeoutExpired, KeyboardInterrupt and SIGTERM's SystemExit.
            # Popen.__exit__ closes the pipes and waits for the group leader.
            _kill_process_group(proc)
            raise
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def run_timed_rss(
    cmd: list[str],
    *,
    timeout: float = 60.0,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str, float, float]:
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
    proc = _run_captured(wrapped, timeout=timeout, env=env)
    stdout, stderr = proc.stdout, proc.stderr
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    rss_mb = 0.0
    if sys_name == "Darwin":
        m = re.search(r"(\d+)\s+maximum resident set size", stderr)
        if m:
            rss_mb = int(m.group(1)) / (1024.0 * 1024.0)
    elif sys_name == "Linux":
        m = re.search(r"Maximum resident set size \(kbytes\):\s*(\d+)", stderr)
        if m:
            rss_mb = int(m.group(1)) / 1024.0

    return proc.returncode, stdout, stderr, elapsed_ms, rss_mb


def _probe_cmd_version(
    cmd: list[str],
    *,
    prefer_stderr: bool = False,
    env: dict[str, str] | None = None,
) -> str | None:
    try:
        proc = _run_captured(cmd, timeout=10.0, env=env)
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    streams = (proc.stderr, proc.stdout) if prefer_stderr else (proc.stdout, proc.stderr)
    for stream in streams:
        for line in stream.splitlines():
            stripped = line.strip()
            if stripped:
                return stripped
    return None


def _probe_dot_resolved_font(dot_env: dict[str, str]) -> str | None:
    try:
        proc = _run_captured(
            ["dot", "-v", "-Tsvg"], stdin=_DOT_FONT_PROBE_GRAPH, timeout=10.0, env=dot_env,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return None
    combined = f"{proc.stderr}\n{proc.stdout}"
    for line in combined.splitlines():
        m = _DOT_RESOLVED_RE.search(line)
        if m:
            return m.group(1).strip()
    return None


def _compute_font_set_hash(fonts_dir: Path | None = None) -> str | None:
    try:
        _, digest = svg_oracle._resolve_fonts_dir(fonts_dir)
        return digest
    except (FileNotFoundError, OSError):
        return None


def collect_tool_versions(
    sculta_bin: Path | None = None,
    fonts_dir: Path | None = None,
) -> dict[str, str | None]:
    """Probe live external tool versions, pinned font bundle SHA-256, and `dot` resolved font."""
    sculta_cmd = str(sculta_bin) if sculta_bin is not None else shutil.which("sculta-2d")
    if sculta_cmd is None:
        try:
            sculta_cmd = str(find_sculta_bin(None))
        except (FileNotFoundError, PermissionError, MissingToolError):
            sculta_cmd = None

    ezdxf_ver: str | None
    try:
        import ezdxf

        ezdxf_ver = str(ezdxf.__version__)
    except ImportError:
        ezdxf_ver = None

    resolved_fonts: Path | None = None
    font_set_hash: str | None = None
    try:
        resolved_fonts, font_set_hash = svg_oracle._resolve_fonts_dir(fonts_dir)
    except (FileNotFoundError, OSError):
        resolved_fonts = None
        font_set_hash = None

    dot_ver: str | None = None
    dot_resolved_font: str | None = None
    if resolved_fonts is not None:
        with tempfile.TemporaryDirectory(prefix="sculta_dot_probe_") as tmpdir:
            dot_env = build_dot_env(Path(tmpdir), resolved_fonts)
            dot_ver = _probe_cmd_version(["dot", "-V"], prefer_stderr=True, env=dot_env)
            dot_resolved_font = _probe_dot_resolved_font(dot_env)
    else:
        dot_ver = _probe_cmd_version(["dot", "-V"], prefer_stderr=True)

    return {
        "sculta_2d": _probe_cmd_version([sculta_cmd, "--version"]) if sculta_cmd else None,
        "resvg": _probe_cmd_version(["resvg", "--version"]),
        "usvg": _probe_cmd_version(["usvg", "--version"]),
        "d2": _probe_cmd_version(["d2", "--version"]),
        "graphviz_dot": dot_ver,
        "graphviz_dot_resolved_font": dot_resolved_font,
        "python": platform.python_version(),
        "ezdxf": ezdxf_ver,
        "font_set_hash": font_set_hash,
    }


class McpClient:
    """Line-delimited JSON-RPC 2.0 client over `sculta-2d mcp --stdio --root ...`."""

    def __init__(
        self,
        sculta_bin: Path,
        root_dir: Path,
        *,
        stderr_path: Path | None = None,
    ) -> None:
        self._owns_stderr = False
        self._stderr_path = stderr_path
        if stderr_path is not None:
            self._stderr_file = open(stderr_path, "w+b")
        else:
            self._stderr_file = tempfile.TemporaryFile(mode="w+b")
            self._owns_stderr = True

        try:
            self.proc = subprocess.Popen(
                [str(sculta_bin), "mcp", "--stdio", "--root", str(root_dir)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self._stderr_file,
                start_new_session=True,
                bufsize=0,
            )
        except OSError:
            try:
                self._stderr_file.close()
            except OSError:
                pass
            raise

        self._id = 0
        self._read_buf = bytearray()
        self._closed = False

    def _read_stderr_tail(self, limit: int = 500) -> str:
        try:
            self._stderr_file.flush()
            self._stderr_file.seek(0, os.SEEK_END)
            size = self._stderr_file.tell()
            start = max(0, size - limit)
            self._stderr_file.seek(start)
            data = self._stderr_file.read(limit)
            return data.decode("utf-8", errors="replace").strip()
        except OSError:
            return ""

    def _force_kill(self) -> None:
        try:
            _kill_process_group(self.proc)
            self.proc.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def _read_line_with_timeout(self, timeout: float) -> bytes:
        assert self.proc.stdout is not None
        stdout_fd = self.proc.stdout.fileno()
        deadline = time.monotonic() + timeout
        while True:
            nl = self._read_buf.find(b"\n")
            if nl != -1:
                line = bytes(self._read_buf[:nl])
                del self._read_buf[: nl + 1]
                return line

            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                self._force_kill()
                raise ScultaCrashError(f"MCP server timed out after {timeout:.2f}s")

            sel = selectors.DefaultSelector()
            try:
                sel.register(stdout_fd, selectors.EVENT_READ)
                events = sel.select(timeout=remaining)
            finally:
                sel.close()

            if not events:
                self._force_kill()
                raise ScultaCrashError(f"MCP server timed out after {timeout:.2f}s")

            try:
                chunk = os.read(stdout_fd, 65536)
            except OSError as exc:
                raise ScultaCrashError(f"MCP read error: {exc}") from exc

            if not chunk:
                tail = self._read_stderr_tail()
                detail = f": {tail}" if tail else ""
                raise ScultaCrashError(f"MCP server closed unexpectedly{detail}")
            self._read_buf.extend(chunk)

    def request(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout: float = 60.0,
    ) -> tuple[dict[str, Any], float]:
        assert self.proc.stdin is not None
        self._id += 1
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": self._id, "method": method}
        if params is not None:
            msg["params"] = params
        raw = (json.dumps(msg, separators=(",", ":")) + "\n").encode("utf-8")

        t0 = time.perf_counter()
        try:
            self.proc.stdin.write(raw)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            tail = self._read_stderr_tail()
            detail = f" ({tail})" if tail else ""
            raise ScultaCrashError(f"MCP write failed on `{method}`: {exc}{detail}") from exc

        resp_bytes = self._read_line_with_timeout(timeout)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        try:
            resp_text = resp_bytes.decode("utf-8")
            parsed = json.loads(resp_text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ScultaCrashError(f"MCP returned invalid JSON on `{method}`: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ScultaCrashError(f"MCP returned non-object JSON on `{method}`")
        return parsed, elapsed_ms

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self.proc.stdin and not self.proc.stdin.closed:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        finally:
            # Also reap helpers if the server exited normally after stdin EOF.
            self._force_kill()
        try:
            if self.proc.stdout and not self.proc.stdout.closed:
                self.proc.stdout.close()
        except OSError:
            pass
        try:
            self._stderr_file.close()
        except OSError:
            pass


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value}")


def _is_finite_number(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(val)


def _is_non_bool_int(val: Any) -> bool:
    return not isinstance(val, bool) and isinstance(val, int)


def _is_finite_positive_number(val: Any) -> bool:
    return _is_finite_number(val) and float(val) > 0.0


def verify_sidecar(
    artifact_path: Path,
    expected_format: str,
    expected_source_sha256: str,
) -> tuple[bool, str | None]:
    """Validate a Schema v1.0 `.sculta-meta.json` sidecar against expected artifact metadata."""
    sidecar_path = Path(f"{artifact_path}.sculta-meta.json")
    if not sidecar_path.is_file():
        return False, f"missing sidecar: {sidecar_path.name}"
    try:
        payload = json.loads(
            sidecar_path.read_text(encoding="utf-8"),
            parse_constant=_reject_json_constant,
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        return False, f"invalid sidecar JSON: {exc}"
    if not isinstance(payload, dict):
        return False, "sidecar JSON root must be an object"
    if payload.get("schema_version") != "1.0":
        return False, f"expected schema_version '1.0', got {payload.get('schema_version')!r}"

    meta_artifact = payload.get("artifact_path")
    if not isinstance(meta_artifact, str) or not meta_artifact.strip():
        return False, "missing or invalid artifact_path"
    if Path(meta_artifact).name != artifact_path.name:
        return (
            False,
            f"artifact_path basename mismatch: expected {artifact_path.name!r}, got {meta_artifact!r}",
        )

    if payload.get("format") != expected_format:
        return (
            False,
            f"format mismatch: expected {expected_format!r}, got {payload.get('format')!r}",
        )

    producer = payload.get("producer")
    if not isinstance(producer, dict):
        return False, "missing or invalid producer object"
    if producer.get("tool") != "sculta-2d":
        return False, f"expected producer.tool 'sculta-2d', got {producer.get('tool')!r}"
    version = producer.get("version")
    if not isinstance(version, str) or not version.strip():
        return False, "missing or empty producer.version"
    source_sha = producer.get("source_sha256")
    if not isinstance(source_sha, str) or source_sha != expected_source_sha256:
        return (
            False,
            f"producer.source_sha256 mismatch: expected {expected_source_sha256!r}, got {source_sha!r}",
        )

    units = payload.get("units")
    if not isinstance(units, str) or not units.strip():
        return False, "missing or empty units"

    if "bounds" not in payload or not isinstance(payload["bounds"], dict):
        return (
            False,
            f"missing or null bounds object (got {payload.get('bounds')!r})",
        )
    bounds = payload["bounds"]
    for dim in ("width", "height"):
        if not _is_finite_positive_number(bounds.get(dim)):
            return False, f"bounds.{dim} must be a finite positive number, got {bounds.get(dim)!r}"

    return True, None


def _summarize_mcp_error(resp: dict[str, Any], max_len: int = 500) -> str:
    """Extract concise text-only error summary from an MCP response (never dump base64)."""
    if not isinstance(resp, dict):
        return str(resp)[:max_len]
    if "error" in resp:
        err_obj = resp["error"]
        if isinstance(err_obj, dict):
            msg = str(err_obj.get("message", err_obj))
            code = err_obj.get("code")
            summary = f"JSON-RPC error {code}: {msg}" if code is not None else f"JSON-RPC error: {msg}"
        else:
            summary = f"JSON-RPC error: {err_obj}"
        return summary[:max_len]
    result = resp.get("result")
    if not isinstance(result, dict):
        return f"invalid MCP result type: {type(result).__name__}"[:max_len]
    texts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str):
                texts.append(blk["text"])
    if texts:
        return " | ".join(texts)[:max_len]
    return f"isError={result.get('isError')!r} (no text block)"[:max_len]


def _verify_inline_png(result: dict[str, Any]) -> tuple[bool, str | None]:
    content = result.get("content")
    if not isinstance(content, list):
        return False, "MCP result content is not a list"
    found_image = False
    for blk in content:
        if not isinstance(blk, dict):
            continue
        if blk.get("type") != "image":
            continue
        found_image = True
        if blk.get("mimeType") != "image/png":
            continue
        data = blk.get("data")
        if not isinstance(data, str) or not data:
            return False, "inline PNG block has empty or non-string data"
        try:
            decoded = base64.b64decode(data, validate=True)
        except (binascii.Error, ValueError) as exc:
            return False, f"inline PNG base64 decode failed: {exc}"
        if not decoded.startswith(_PNG_MAGIC):
            return False, "inline PNG payload missing PNG magic header"
        return True, None
    if found_image:
        return False, "inline image block missing mimeType 'image/png'"
    return False, "missing inline PNG image block"


def _grade_trial_artifacts(
    trials: list[tuple[str, Path]],
    grade_fn: Any,
    *,
    empty_error_message: str = "zero successful measured runs",
) -> tuple[bool, list[dict[str, Any]]]:
    """Grade every trial artifact, caching verdicts per unique byte SHA-256."""
    if not trials:
        return False, [{"code": "EXEC_ERROR", "message": empty_error_message}]

    verdict_cache: dict[str, dict[str, Any]] = {}
    all_ok = True
    aggregated_errors: list[dict[str, Any]] = []
    for run_label, artifact_path in trials:
        digest = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
        if digest not in verdict_cache:
            verdict_cache[digest] = grade_fn(artifact_path)
        verdict = verdict_cache[digest]
        if not bool(verdict.get("ok")):
            all_ok = False
            errs = verdict.get("errors") or []
            if errs:
                for err in errs:
                    entry = dict(err) if isinstance(err, dict) else {"message": str(err)}
                    entry["run"] = run_label
                    aggregated_errors.append(entry)
            else:
                aggregated_errors.append(
                    {
                        "code": "ORACLE_ERROR",
                        "message": f"oracle returned ok=False with no error details for {artifact_path.name}",
                        "run": run_label,
                    }
                )
    return all_ok, aggregated_errors


def _run_svg_oracle_for_task(svg_path: Path, task: dict[str, Any]) -> dict[str, Any]:
    """Run SVG oracle; let infrastructure exceptions propagate to exit `2`."""
    opts = dict(task.get("oracle_opts") or {})
    opts.pop("pack", None)
    opts.pop("required_terms", None)
    opts.pop("min_font_px", None)
    return grade_svg(
        svg_path,
        pack=task["pack"],
        required_terms=task["required_terms"],
        min_font_px=task["min_font_px"],
        **opts,
    )


def _run_dxf_oracle_for_task(dxf_path: Path, task: dict[str, Any]) -> dict[str, Any]:
    """Run DXF oracle; let infrastructure exceptions propagate to exit `2`."""
    checks = dict(task.get("dxf_checks") or {})
    return grade_dxf(dxf_path, **checks)


def _safe_ratio(numerator: float | None, denominator: float | None) -> float | None:
    if numerator is None or denominator is None:
        return None
    if not (math.isfinite(numerator) and math.isfinite(denominator)):
        return None
    if denominator <= 0.0:
        return None
    return round(numerator / denominator, 2)


def _mean_or_zero(values: list[float | int]) -> float:
    if not values:
        return 0.0
    return round(float(statistics.mean(values)), 1)


def _median_or_zero(values: list[float]) -> float:
    if not values:
        return 0.0
    return round(float(statistics.median(values)), 2)


def _max_or_zero(values: list[float]) -> float:
    if not values:
        return 0.0
    return round(float(max(values)), 2)


def _pass_rate(passed: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return round((passed / total) * 100.0, 2)


def _extract_grammar_tokens(resp: dict[str, Any]) -> tuple[int, int]:
    result = resp.get("result")
    content = result.get("content", []) if isinstance(result, dict) else []
    raw_json_text = ""
    if isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") == "text" and isinstance(blk.get("text"), str):
                raw_json_text = blk["text"]
                break
    if not raw_json_text:
        return 0, 0
    grammar_json_tokens = count_lexical_tokens(raw_json_text)
    grammar_raw = raw_json_text
    try:
        parsed = json.loads(raw_json_text)
        if isinstance(parsed, dict):
            for key in ("ebnf", "grammar"):
                if isinstance(parsed.get(key), str):
                    grammar_raw = parsed[key]
                    break
    except json.JSONDecodeError:
        pass
    return count_lexical_tokens(grammar_raw), grammar_json_tokens


def _extract_task_samples(
    entry: dict[str, Any] | None,
    raw_key: str,
    fallback_p50_key: str,
) -> list[float]:
    if entry is None:
        return []
    if raw_key in entry:
        raw = entry[raw_key]
        if not isinstance(raw, list):
            return []
        return [
            float(x)
            for x in raw
            if not isinstance(x, bool) and isinstance(x, (int, float)) and math.isfinite(x)
        ]
    fallback = entry.get(fallback_p50_key)
    if (
        fallback is not None
        and not isinstance(fallback, bool)
        and isinstance(fallback, (int, float))
        and math.isfinite(fallback)
    ):
        return [float(fallback)]
    return []


def compute_summary(
    task_results: list[dict[str, Any]],
    *,
    mcp_schema_tokens: int = 0,
    mcp_schema_lexical_tokens: int = 0,
    grammar_raw_tokens: int = 0,
    grammar_json_tokens: int = 0,
    tool_versions: dict[str, str | None] | None = None,
    disk_mb: dict[str, Any] | None = None,
    agg_latencies: dict[str, list[float]] | None = None,
    agg_rss: dict[str, list[float]] | None = None,
) -> dict[str, Any]:
    """Aggregate per-task results into the Gate 2 report summary (task-ID-matched speedups)."""
    total = len(task_results)
    disk = disk_mb or {}
    lat = agg_latencies or {}
    rss = agg_rss or {}

    def _pooled_samples(
        lat_key: str,
        entries: list[dict[str, Any]],
        raw_key: str,
        fallback_p50_key: str,
    ) -> list[float]:
        if lat_key in lat:
            return [float(x) for x in lat[lat_key]]
        out: list[float] = []
        for e in entries:
            out.extend(_extract_task_samples(e, raw_key, fallback_p50_key))
        return out

    def _rss_samples(key: str, entries: list[dict[str, Any]]) -> list[float]:
        if key in rss:
            return [float(x) for x in rss[key]]
        return [float(e["peak_rss_mb"]) for e in entries if e.get("peak_rss_mb", 0.0) > 0.0]

    sculta_entries = [t["sculta_2d"] for t in task_results if t.get("sculta_2d") is not None]
    raw_svg_entries = [t["raw_svg"] for t in task_results if t.get("raw_svg") is not None]
    d2_pairs = [(t["d2"], t["sculta_2d"]) for t in task_results if t.get("d2") is not None]
    dot_pairs = [(t["dot"], t["sculta_2d"]) for t in task_results if t.get("dot") is not None]
    ezdxf_pairs = [
        (t["python_ezdxf"], t["sculta_2d"])
        for t in task_results
        if t.get("python_ezdxf") is not None
    ]

    d2_entries = [pair[0] for pair in d2_pairs]
    dot_entries = [pair[0] for pair in dot_pairs]
    ezdxf_entries = [pair[0] for pair in ezdxf_pairs]

    sculta_internal_passed = sum(
        1 for e in sculta_entries if e.get("internal_ok", e.get("oracle_ok"))
    )
    sculta_warm_failed_runs = sum(len(e.get("warm_errors") or []) for e in sculta_entries)
    sculta_cold_failed_runs = sum(len(e.get("cold_errors") or []) for e in sculta_entries)
    sculta_pass = sum(1 for e in sculta_entries if e.get("oracle_ok"))
    sculta_dxf_entries = [e for e in sculta_entries if e.get("dxf_applicable")]
    sculta_dxf_total = len(sculta_dxf_entries)
    sculta_dxf_passed = sum(1 for e in sculta_dxf_entries if e.get("dxf_oracle_ok"))
    sculta_sidecar_passed = sum(1 for e in sculta_entries if e.get("sidecar_ok"))

    raw_svg_pass = sum(1 for e in raw_svg_entries if e.get("oracle_ok"))
    d2_pass = sum(1 for e in d2_entries if e.get("oracle_ok"))
    dot_pass = sum(1 for e in dot_entries if e.get("oracle_ok"))
    ezdxf_pass = sum(1 for e in ezdxf_entries if e.get("oracle_ok"))

    sculta_warm_samples = _pooled_samples("sculta_warm", sculta_entries, "warm_samples_ms", "warm_p50_ms")
    sculta_cold_samples = _pooled_samples("sculta_cold", sculta_entries, "cold_samples_ms", "cold_p50_ms")
    sculta_rss_samples = _rss_samples("sculta_2d", sculta_entries)

    raw_svg_ms_samples = _pooled_samples("raw_svg_render", raw_svg_entries, "samples_ms", "render_p50_ms")
    raw_svg_rss_samples = _rss_samples("raw_svg", raw_svg_entries)

    d2_svg_samples = _pooled_samples("d2_svg", d2_entries, "svg_samples_ms", "svg_p50_ms")
    d2_total_samples = _pooled_samples(
        "d2_svg_plus_png", d2_entries, "svg_plus_png_samples_ms", "svg_plus_png_p50_ms"
    )
    d2_rss_samples = _rss_samples("d2", d2_entries)

    dot_svg_samples = _pooled_samples("dot_svg", dot_entries, "svg_samples_ms", "svg_p50_ms")
    dot_total_samples = _pooled_samples(
        "dot_svg_plus_png", dot_entries, "svg_plus_png_samples_ms", "svg_plus_png_p50_ms"
    )
    dot_rss_samples = _rss_samples("dot", dot_entries)

    ezdxf_ms_samples = _pooled_samples("python_ezdxf", ezdxf_entries, "samples_ms", "p50_ms")
    ezdxf_rss_samples = _rss_samples("python_ezdxf", ezdxf_entries)

    sculta_warm_p50 = percentile(sculta_warm_samples, 0.50)
    sculta_warm_p95 = percentile(sculta_warm_samples, 0.95)
    sculta_cold_p50 = percentile(sculta_cold_samples, 0.50)
    sculta_cold_p95 = percentile(sculta_cold_samples, 0.95)

    raw_svg_p50 = percentile(raw_svg_ms_samples, 0.50)
    d2_svg_p50 = percentile(d2_svg_samples, 0.50)
    d2_total_p50 = percentile(d2_total_samples, 0.50)
    dot_svg_p50 = percentile(dot_svg_samples, 0.50)
    dot_total_p50 = percentile(dot_total_samples, 0.50)
    ezdxf_p50 = percentile(ezdxf_ms_samples, 0.50)

    # Task-ID-matched pooled latency comparisons for each baseline.
    baseline_specs: dict[str, tuple[str, str]] = {
        "raw_svg": ("samples_ms", "render_p50_ms"),
        "d2": ("svg_plus_png_samples_ms", "svg_plus_png_p50_ms"),
        "dot": ("svg_plus_png_samples_ms", "svg_plus_png_p50_ms"),
        "python_ezdxf": ("samples_ms", "p50_ms"),
    }
    matched_timing: dict[str, dict[str, Any]] = {}
    for base_key in _BASELINES:
        raw_field, fallback_field = baseline_specs[base_key]
        applicable_ids: list[str] = []
        matched_ids: list[str] = []
        excluded_ids: list[str] = []

        warm_sc_pool: list[float] = []
        warm_base_pool: list[float] = []
        cold_sc_pool: list[float] = []
        cold_base_pool: list[float] = []
        any_base_pool: list[float] = []

        for idx, t in enumerate(task_results):
            base_entry = t.get(base_key)
            if base_entry is None:
                continue
            tid = str(t.get("id", idx))
            applicable_ids.append(tid)
            sc_entry = t.get("sculta_2d")
            sc_warm = _extract_task_samples(sc_entry, "warm_samples_ms", "warm_p50_ms")
            sc_cold = _extract_task_samples(sc_entry, "cold_samples_ms", "cold_p50_ms")
            b_samples = _extract_task_samples(base_entry, raw_field, fallback_field)

            has_warm_match = bool(sc_warm) and bool(b_samples)
            has_cold_match = bool(sc_cold) and bool(b_samples)
            if has_warm_match or has_cold_match:
                matched_ids.append(tid)
                any_base_pool.extend(b_samples)
            else:
                excluded_ids.append(tid)

            if has_warm_match:
                warm_sc_pool.extend(sc_warm)
                warm_base_pool.extend(b_samples)
            if has_cold_match:
                cold_sc_pool.extend(sc_cold)
                cold_base_pool.extend(b_samples)

        sc_warm_matched_p50 = percentile(warm_sc_pool, 0.50) if warm_sc_pool else None
        sc_cold_matched_p50 = percentile(cold_sc_pool, 0.50) if cold_sc_pool else None
        base_warm_matched_p50 = percentile(warm_base_pool, 0.50) if warm_base_pool else None
        base_cold_matched_p50 = percentile(cold_base_pool, 0.50) if cold_base_pool else None
        base_matched_p50 = percentile(any_base_pool, 0.50) if any_base_pool else None

        matched_timing[base_key] = {
            "matched_task_count": len(matched_ids),
            "matched_task_ids": matched_ids,
            "excluded_task_ids": excluded_ids,
            "sculta_matched_warm_p50_ms": (
                round(sc_warm_matched_p50, 2) if sc_warm_matched_p50 is not None else None
            ),
            "sculta_matched_cold_p50_ms": (
                round(sc_cold_matched_p50, 2) if sc_cold_matched_p50 is not None else None
            ),
            "baseline_p50_ms": (
                round(base_matched_p50, 2) if base_matched_p50 is not None else None
            ),
            "warm_speedup": _safe_ratio(base_warm_matched_p50, sc_warm_matched_p50),
            "cold_speedup": _safe_ratio(base_cold_matched_p50, sc_cold_matched_p50),
        }

    mean_sculta_tok = _mean_or_zero([e["source_tokens"] for e in sculta_entries])
    mean_raw_svg_tok = _mean_or_zero([e["source_tokens"] for e in raw_svg_entries])
    mean_d2_tok = _mean_or_zero([e["source_tokens"] for e in d2_entries])
    mean_dot_tok = _mean_or_zero([e["source_tokens"] for e in dot_entries])
    mean_ezdxf_tok = _mean_or_zero([e["source_tokens"] for e in ezdxf_entries])

    # Compare source token counts on matching applicable task subsets.
    mean_sculta_on_d2 = _mean_or_zero([s["source_tokens"] for _, s in d2_pairs if s is not None])
    mean_sculta_on_dot = _mean_or_zero([s["source_tokens"] for _, s in dot_pairs if s is not None])
    mean_sculta_on_ezdxf = _mean_or_zero(
        [s["source_tokens"] for _, s in ezdxf_pairs if s is not None]
    )

    by_pack: dict[str, dict[str, int]] = {
        pack: {
            "tasks": 0,
            "sculta_2d_oracle_ok": 0,
            "sculta_2d_dxf_ok": 0,
            "sculta_2d_dxf_total": 0,
            "sculta_2d_sidecar_ok": 0,
            "raw_svg_oracle_ok": 0,
            "d2_applicable": 0,
            "d2_oracle_ok": 0,
            "dot_applicable": 0,
            "dot_oracle_ok": 0,
            "python_ezdxf_applicable": 0,
            "python_ezdxf_oracle_ok": 0,
        }
        for pack in VALID_PACKS
    }
    for t in task_results:
        pack = t["pack"]
        bucket = by_pack.setdefault(
            pack,
            {
                "tasks": 0,
                "sculta_2d_oracle_ok": 0,
                "sculta_2d_dxf_ok": 0,
                "sculta_2d_dxf_total": 0,
                "sculta_2d_sidecar_ok": 0,
                "raw_svg_oracle_ok": 0,
                "d2_applicable": 0,
                "d2_oracle_ok": 0,
                "dot_applicable": 0,
                "dot_oracle_ok": 0,
                "python_ezdxf_applicable": 0,
                "python_ezdxf_oracle_ok": 0,
            },
        )
        bucket["tasks"] += 1
        sc = t.get("sculta_2d")
        if sc is not None:
            if sc.get("oracle_ok"):
                bucket["sculta_2d_oracle_ok"] += 1
            if sc.get("dxf_applicable"):
                bucket["sculta_2d_dxf_total"] += 1
                if sc.get("dxf_oracle_ok"):
                    bucket["sculta_2d_dxf_ok"] += 1
            if sc.get("sidecar_ok"):
                bucket["sculta_2d_sidecar_ok"] += 1
        rs = t.get("raw_svg")
        if rs is not None and rs.get("oracle_ok"):
            bucket["raw_svg_oracle_ok"] += 1
        d2 = t.get("d2")
        if d2 is not None:
            bucket["d2_applicable"] += 1
            if d2.get("oracle_ok"):
                bucket["d2_oracle_ok"] += 1
        dot = t.get("dot")
        if dot is not None:
            bucket["dot_applicable"] += 1
            if dot.get("oracle_ok"):
                bucket["dot_oracle_ok"] += 1
        ez = t.get("python_ezdxf")
        if ez is not None:
            bucket["python_ezdxf_applicable"] += 1
            if ez.get("oracle_ok"):
                bucket["python_ezdxf_oracle_ok"] += 1

    return {
        "tasks_total": total,
        "methodology_note": _METHODOLOGY_NOTE,
        "tool_versions": dict(tool_versions) if tool_versions is not None else {},
        "mcp_schema_tokens": mcp_schema_tokens,
        "mcp_schema_lexical_tokens": mcp_schema_lexical_tokens,
        "grammar_raw_tokens": grammar_raw_tokens,
        "grammar_json_tokens": grammar_json_tokens,
        "sculta_2d_dxf_passed": sculta_dxf_passed,
        "sculta_2d_dxf_total": sculta_dxf_total,
        "sculta_2d_sidecar_passed": sculta_sidecar_passed,
        "sculta_2d": {
            "tasks_applicable": len(sculta_entries),
            "internal_passed": sculta_internal_passed,
            "warm_failed_runs": sculta_warm_failed_runs,
            "cold_failed_runs": sculta_cold_failed_runs,
            "oracle_passed": sculta_pass,
            "oracle_pass_rate_pct": _pass_rate(sculta_pass, len(sculta_entries)),
            "dxf_passed": sculta_dxf_passed,
            "dxf_total": sculta_dxf_total,
            "sidecar_passed": sculta_sidecar_passed,
            "warm_p50_ms": round(sculta_warm_p50, 2),
            "warm_p95_ms": round(sculta_warm_p95, 2),
            "cold_p50_ms": round(sculta_cold_p50, 2),
            "cold_p95_ms": round(sculta_cold_p95, 2),
            "median_peak_rss_mb": _median_or_zero(sculta_rss_samples),
            "max_peak_rss_mb": _max_or_zero(sculta_rss_samples),
            "disk_mb": disk.get("sculta_2d_bin_mb", 0.0),
            "mean_source_tokens": mean_sculta_tok,
        },
        "raw_svg": {
            "tasks_applicable": len(raw_svg_entries),
            "oracle_passed": raw_svg_pass,
            "oracle_pass_rate_pct": _pass_rate(raw_svg_pass, len(raw_svg_entries)),
            "render_p50_ms": round(raw_svg_p50, 2),
            "render_p95_ms": round(percentile(raw_svg_ms_samples, 0.95), 2),
            "median_peak_rss_mb": _median_or_zero(raw_svg_rss_samples),
            "max_peak_rss_mb": _max_or_zero(raw_svg_rss_samples),
            "disk_mb": disk.get("resvg_bin_mb", 0.0),
            "mean_source_tokens": mean_raw_svg_tok,
        },
        "d2": {
            "tasks_applicable": len(d2_entries),
            "oracle_passed": d2_pass,
            "oracle_pass_rate_pct": _pass_rate(d2_pass, len(d2_entries)),
            "svg_p50_ms": round(d2_svg_p50, 2),
            "svg_plus_png_p50_ms": round(d2_total_p50, 2),
            "svg_plus_png_p95_ms": round(percentile(d2_total_samples, 0.95), 2),
            "median_peak_rss_mb": _median_or_zero(d2_rss_samples),
            "max_peak_rss_mb": _max_or_zero(d2_rss_samples),
            "disk_mb": disk.get("d2_bin_mb", 0.0),
            "mean_source_tokens": mean_d2_tok,
        },
        "dot": {
            "tasks_applicable": len(dot_entries),
            "oracle_passed": dot_pass,
            "oracle_pass_rate_pct": _pass_rate(dot_pass, len(dot_entries)),
            "svg_p50_ms": round(dot_svg_p50, 2),
            "svg_plus_png_p50_ms": round(dot_total_p50, 2),
            "svg_plus_png_p95_ms": round(percentile(dot_total_samples, 0.95), 2),
            "median_peak_rss_mb": _median_or_zero(dot_rss_samples),
            "max_peak_rss_mb": _max_or_zero(dot_rss_samples),
            "disk_mb": disk.get("graphviz_dot_bin_mb", 0.0),
            "mean_source_tokens": mean_dot_tok,
        },
        "python_ezdxf": {
            "tasks_applicable": len(ezdxf_entries),
            "oracle_passed": ezdxf_pass,
            "oracle_pass_rate_pct": _pass_rate(ezdxf_pass, len(ezdxf_entries)),
            "p50_ms": round(ezdxf_p50, 2),
            "p95_ms": round(percentile(ezdxf_ms_samples, 0.95), 2),
            "median_peak_rss_mb": _median_or_zero(ezdxf_rss_samples),
            "max_peak_rss_mb": _max_or_zero(ezdxf_rss_samples),
            "disk_mb": disk.get("python_ezdxf_mb"),
            "mean_source_tokens": mean_ezdxf_tok,
        },
        "matched_timing": matched_timing,
        "ratios": {
            "warm_speedup_vs_d2_svg_plus_png": matched_timing["d2"]["warm_speedup"],
            "warm_speedup_vs_dot_svg_plus_png": matched_timing["dot"]["warm_speedup"],
            "warm_speedup_vs_raw_svg_png": matched_timing["raw_svg"]["warm_speedup"],
            "warm_speedup_vs_python_ezdxf": matched_timing["python_ezdxf"]["warm_speedup"],
            "cold_speedup_vs_d2_svg_plus_png": matched_timing["d2"]["cold_speedup"],
            "cold_speedup_vs_dot_svg_plus_png": matched_timing["dot"]["cold_speedup"],
            "cold_speedup_vs_raw_svg_png": matched_timing["raw_svg"]["cold_speedup"],
            "cold_speedup_vs_python_ezdxf": matched_timing["python_ezdxf"]["cold_speedup"],
            "raw_svg_to_sculta_source_token_ratio": _safe_ratio(
                mean_raw_svg_tok if raw_svg_entries else None,
                mean_sculta_tok if sculta_entries else None,
            ),
            "d2_to_sculta_source_token_ratio": _safe_ratio(
                mean_d2_tok if d2_pairs else None,
                mean_sculta_on_d2 if d2_pairs else None,
            ),
            "dot_to_sculta_source_token_ratio": _safe_ratio(
                mean_dot_tok if dot_pairs else None,
                mean_sculta_on_dot if dot_pairs else None,
            ),
            "ezdxf_to_sculta_source_token_ratio": _safe_ratio(
                mean_ezdxf_tok if ezdxf_pairs else None,
                mean_sculta_on_ezdxf if ezdxf_pairs else None,
            ),
        },
        "by_pack": by_pack,
    }


def _check_required_tools(tasks: list[dict[str, Any]], sculta_bin: Path) -> None:
    if not sculta_bin.is_file():
        raise MissingToolError(f"sculta-2d binary not found: {sculta_bin}")
    if not os.access(sculta_bin, os.X_OK):
        raise PermissionError(f"sculta-2d binary is not executable: {sculta_bin}")
    if shutil.which("resvg") is None:
        raise MissingToolError("Required external tool `resvg` not found in PATH.")
    if shutil.which("usvg") is None:
        raise MissingToolError("Required external tool `usvg` not found in PATH.")
    if any(t.get("d2_fixture") for t in tasks) and shutil.which("d2") is None:
        raise MissingToolError("Required external tool `d2` not found in PATH.")
    if any(t.get("dot_fixture") for t in tasks) and shutil.which("dot") is None:
        raise MissingToolError("Required external tool `dot` (graphviz) not found in PATH.")
    if any(t.get("ezdxf_fixture") or t.get("dxf_checks") is not None for t in tasks):
        try:
            import ezdxf  # noqa: F401
        except ImportError as exc:
            raise MissingToolError(
                "Required Python package `ezdxf` not importable; run inside `nix develop`."
            ) from exc


_ORACLE_OPT_KEYS = frozenset(
    {
        "min_elements",
        "check_plan_egress",
        "min_door_px",
        "max_crossings",
        "min_target_px",
        "target_labels",
        "zoom",
    }
)
_DXF_CHECK_KEYS = frozenset(
    {
        "expected_insunits",
        "min_entities",
        "require_closed_contour",
        "require_dimensions",
        "expected_measurements",
        "measurement_tol",
        "required_terms",
        "roundtrip",
    }
)


def _validate_task_oracle_options(task: dict[str, Any]) -> None:
    """Preflight-validate `min_font_px`, `oracle_opts`, and `dxf_checks` before launching MCP."""
    tid = task["id"]

    min_font_px = task.get("min_font_px")
    if not (_is_finite_number(min_font_px) and float(min_font_px) >= 0.0):
        raise ValueError(
            f"task `{tid}` invalid task.min_font_px: expected finite number >= 0.0, got {min_font_px!r}"
        )

    if "oracle_opts" not in task or not isinstance(task["oracle_opts"], dict):
        raise ValueError(
            f"task `{tid}` invalid oracle_opts: expected object, got {task.get('oracle_opts')!r}"
        )
    for key, val in task["oracle_opts"].items():
        if key not in _ORACLE_OPT_KEYS:
            raise ValueError(f"task `{tid}` invalid oracle_opts.{key}: unknown key")
        if key == "min_elements":
            if not (_is_non_bool_int(val) and val >= 0):
                raise ValueError(
                    f"task `{tid}` invalid oracle_opts.{key}: expected non-bool int >= 0, got {val!r}"
                )
        elif key in ("min_door_px", "min_target_px", "zoom"):
            if val is not None and not (_is_finite_number(val) and float(val) > 0.0):
                raise ValueError(
                    f"task `{tid}` invalid oracle_opts.{key}: expected finite number > 0.0 or null, got {val!r}"
                )
        elif key == "max_crossings":
            if val is not None and not (_is_non_bool_int(val) and val >= 0):
                raise ValueError(
                    f"task `{tid}` invalid oracle_opts.{key}: expected non-bool int >= 0 or null, got {val!r}"
                )
        elif key == "check_plan_egress":
            if not isinstance(val, bool):
                raise ValueError(
                    f"task `{tid}` invalid oracle_opts.{key}: expected bool, got {val!r}"
                )
        elif key == "target_labels":
            if val is not None and (
                not isinstance(val, list) or not all(isinstance(x, str) for x in val)
            ):
                raise ValueError(
                    f"task `{tid}` invalid oracle_opts.{key}: expected list[str] or null, got {val!r}"
                )

    dxf_checks = task.get("dxf_checks")
    if dxf_checks is not None:
        if not isinstance(dxf_checks, dict):
            raise ValueError(
                f"task `{tid}` invalid dxf_checks: expected object or null, got {dxf_checks!r}"
            )
        for key, val in dxf_checks.items():
            if key not in _DXF_CHECK_KEYS:
                raise ValueError(f"task `{tid}` invalid dxf_checks.{key}: unknown key")
            if key == "expected_insunits":
                if val is not None and not (_is_non_bool_int(val) and val >= 0):
                    raise ValueError(
                        f"task `{tid}` invalid dxf_checks.{key}: expected non-bool int >= 0 or null, got {val!r}"
                    )
            elif key == "min_entities":
                if not (_is_non_bool_int(val) and val >= 0):
                    raise ValueError(
                        f"task `{tid}` invalid dxf_checks.{key}: expected non-bool int >= 0, got {val!r}"
                    )
            elif key == "measurement_tol":
                if not (_is_finite_number(val) and float(val) >= 0.0):
                    raise ValueError(
                        f"task `{tid}` invalid dxf_checks.{key}: expected finite number >= 0.0, got {val!r}"
                    )
            elif key == "expected_measurements":
                if not isinstance(val, list) or not all(
                    _is_finite_number(x) and float(x) >= 0.0 for x in val
                ):
                    raise ValueError(
                        f"task `{tid}` invalid dxf_checks.{key}: expected list of finite numbers >= 0.0, got {val!r}"
                    )
            elif key in ("require_closed_contour", "require_dimensions", "roundtrip"):
                if not isinstance(val, bool):
                    raise ValueError(
                        f"task `{tid}` invalid dxf_checks.{key}: expected bool, got {val!r}"
                    )
            elif key == "required_terms":
                if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                    raise ValueError(
                        f"task `{tid}` invalid dxf_checks.{key}: expected list[str], got {val!r}"
                    )


def _validate_suite(suite: Any, suite_path: Path) -> list[dict[str, Any]]:
    if not isinstance(suite, dict):
        raise ValueError(f"suite `{suite_path}` root must be a JSON object")
    tasks = suite.get("tasks")
    if not isinstance(tasks, list) or not tasks:
        raise ValueError(f"suite `{suite_path}` contains no tasks list")

    seen_ids: set[str] = set()
    for idx, task in enumerate(tasks):
        if not isinstance(task, dict):
            raise ValueError(f"suite `{suite_path}` task[{idx}] must be an object")
        for req_str in ("id", "pack", "sculta_fixture", "raw_svg_fixture"):
            val = task.get(req_str)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"suite `{suite_path}` task[{idx}] missing non-empty `{req_str}`")
        tid = task["id"]
        if tid in seen_ids:
            raise ValueError(f"suite `{suite_path}` contains duplicate task id `{tid}`")
        seen_ids.add(tid)
        if task["pack"] not in VALID_PACKS:
            raise ValueError(f"suite `{suite_path}` task `{tid}` has invalid pack {task['pack']!r}")
        req_terms = task.get("required_terms")
        if not isinstance(req_terms, list) or not all(isinstance(x, str) for x in req_terms):
            raise ValueError(f"suite `{suite_path}` task `{tid}` must have list[str] `required_terms`")
        for opt_fix in ("d2_fixture", "dot_fixture", "ezdxf_fixture"):
            val = task.get(opt_fix)
            if val is not None and (not isinstance(val, str) or not val.strip()):
                raise ValueError(
                    f"suite `{suite_path}` task `{tid}` field `{opt_fix}` must be a non-empty string or null"
                )
        assets = task.get("assets")
        if assets is not None and (
            not isinstance(assets, list) or not all(isinstance(a, str) and a.strip() for a in assets)
        ):
            raise ValueError(f"suite `{suite_path}` task `{tid}` field `assets` must be list[str]")
        _validate_task_oracle_options(task)
    return tasks


def _resolve_fixture(rel_path: str, fixtures_root: Path | None = None) -> Path:
    default_root = (ROOT / "fixtures" / "gate2").resolve()
    if fixtures_root is not None:
        resolved_root = fixtures_root.resolve()
        prefix = "fixtures/gate2/"
        if rel_path.startswith(prefix):
            sub = rel_path[len(prefix) :]
            candidate = resolved_root / sub
        else:
            candidate = resolved_root / rel_path
        if candidate.is_file():
            return candidate
        if resolved_root == default_root:
            fallback = ROOT / rel_path
            if fallback.is_file():
                return fallback
        raise FileNotFoundError(f"Fixture file not found: {candidate}")
    p = ROOT / rel_path
    if not p.is_file():
        raise FileNotFoundError(f"Fixture file not found: {p}")
    return p


def _check_expected_outputs(expected_exports: list[tuple[str, Path]]) -> list[str]:
    errs: list[str] = []
    for fmt, fpath in expected_exports:
        if not fpath.is_file():
            errs.append(f"missing {fmt} output: {fpath.name}")
        elif fpath.stat().st_size <= 0:
            errs.append(f"empty {fmt} output: {fpath.name}")
    return errs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Gate 2 comparative systems benchmark runner.")
    parser.add_argument(
        "--suite",
        type=Path,
        default=ROOT / "suites" / "gate2_2d_25.json",
        help="Path to Gate 2 suite JSON",
    )
    parser.add_argument(
        "--sculta-bin",
        type=Path,
        default=None,
        help="Explicit path to sculta-2d binary (auto-detects release, debug, PATH)",
    )
    parser.add_argument(
        "--fixtures-root",
        type=Path,
        default=ROOT / "fixtures" / "gate2",
        help="Sandboxed root directory passed via --root to sculta-2d",
    )
    parser.add_argument("--warm-runs", type=int, default=5)
    parser.add_argument("--baseline-runs", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument(
        "--out",
        type=Path,
        default=ROOT / "results" / "gate2_2d_25_report.json",
    )
    args = parser.parse_args(argv)

    if args.warm_runs < 1:
        print("Error: --warm-runs must be >= 1", file=sys.stderr)
        return 2
    if args.baseline_runs < 1:
        print("Error: --baseline-runs must be >= 1", file=sys.stderr)
        return 2
    if not (math.isfinite(args.timeout) and args.timeout > 0.0):
        print("Error: --timeout must be a finite number > 0", file=sys.stderr)
        return 2

    if not args.suite.is_file():
        print(f"Error: suite file not found: {args.suite}", file=sys.stderr)
        return 2
    if not args.fixtures_root.is_dir():
        print(f"Error: fixtures root directory not found: {args.fixtures_root}", file=sys.stderr)
        return 2

    try:
        suite = json.loads(args.suite.read_text(encoding="utf-8"))
        tasks = _validate_suite(suite, args.suite)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
        print(f"Error: failed to load suite JSON `{args.suite}`: {exc}", file=sys.stderr)
        return 2

    fixtures_root = args.fixtures_root.resolve()
    try:
        sculta_bin = find_sculta_bin(args.sculta_bin)
        _check_required_tools(tasks, sculta_bin)
        resolved_fonts_dir, _font_hash = svg_oracle._resolve_fonts_dir(None)
        # Fail fast with exit 2 if any declared fixture or asset is missing.
        for task in tasks:
            _resolve_fixture(task["sculta_fixture"], fixtures_root)
            _resolve_fixture(task["raw_svg_fixture"], fixtures_root)
            if task.get("d2_fixture"):
                _resolve_fixture(task["d2_fixture"], fixtures_root)
            if task.get("dot_fixture"):
                _resolve_fixture(task["dot_fixture"], fixtures_root)
            if task.get("ezdxf_fixture"):
                _resolve_fixture(task["ezdxf_fixture"], fixtures_root)
            for asset_rel in task.get("assets") or []:
                asset_path = fixtures_root / asset_rel
                if not asset_path.is_file():
                    raise FileNotFoundError(f"Task `{task['id']}` asset not found: {asset_path}")
    except (FileNotFoundError, PermissionError, OSError, MissingToolError, KeyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    prev_sigterm = None
    sigterm_installed = False
    try:
        def _handle_sigterm(_signum: int, _frame: Any) -> None:
            raise SystemExit(143)

        prev_sigterm = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, _handle_sigterm)
        sigterm_installed = True
    except ValueError:
        # Not on the main thread; skip signal registration.
        pass

    mcp: McpClient | None = None
    try:
        tool_versions = collect_tool_versions(sculta_bin=sculta_bin, fonts_dir=resolved_fonts_dir)
        disk_mb = collect_disk_mb(sculta_bin)
        task_results: list[dict[str, Any]] = []
        resvg_font_args = svg_oracle._build_font_args(resolved_fonts_dir, _font_hash)
        with tempfile.TemporaryDirectory(prefix="sculta_gate2_run_") as tmpdir:
            work = Path(tmpdir)
            dot_env = build_dot_env(work, resolved_fonts_dir)

            try:
                mcp = McpClient(sculta_bin, fixtures_root, stderr_path=work / "mcp_stderr.log")
            except (OSError, PermissionError) as exc:
                print(f"Error: failed to launch sculta-2d MCP server: {exc}", file=sys.stderr)
                return 2

            try:
                init_resp, _ = mcp.request("initialize", timeout=args.timeout)
                if "error" in init_resp or "result" not in init_resp:
                    raise ScultaCrashError(f"MCP initialize failed: {_summarize_mcp_error(init_resp)}")

                tools_list, _ = mcp.request("tools/list", timeout=args.timeout)
                tools_obj = tools_list.get("result", {}).get("tools") if isinstance(tools_list.get("result"), dict) else None
                if "error" in tools_list or not isinstance(tools_obj, list):
                    raise ScultaCrashError(f"MCP tools/list failed: {_summarize_mcp_error(tools_list)}")
                tools_serialized = json.dumps(tools_obj, separators=(",", ":"))
                mcp_schema_tokens = estimate_tokens(tools_serialized)
                mcp_schema_lexical_tokens = count_lexical_tokens(tools_serialized)

                grammar_resp, _ = mcp.request(
                    "tools/call",
                    {"name": "inspect", "arguments": {"topic": "grammar"}},
                    timeout=args.timeout,
                )
                if "error" in grammar_resp or "result" not in grammar_resp:
                    raise ScultaCrashError(
                        f"MCP inspect(grammar) failed: {_summarize_mcp_error(grammar_resp)}"
                    )
                grammar_raw_tokens, grammar_json_tokens = _extract_grammar_tokens(grammar_resp)

                for task in tasks:
                    tid = task["id"]
                    pack = task["pack"]
                    is_cad2d = pack == "cad2d" or task.get("dxf_checks") is not None

                    sculta_path = _resolve_fixture(task["sculta_fixture"], fixtures_root)
                    raw_svg_path = _resolve_fixture(task["raw_svg_fixture"], fixtures_root)
                    sculta_bytes = sculta_path.read_bytes()
                    source_sha256 = hashlib.sha256(sculta_bytes).hexdigest()
                    sculta_src = sculta_bytes.decode("utf-8")
                    raw_svg_src = raw_svg_path.read_text(encoding="utf-8")

                    # --- 1A. Sculta-2D Warm Persistent MCP ---
                    warmup_exports: list[tuple[str, Path]] = [
                        ("svg", work / f"{tid}_warmup.svg"),
                        ("png", work / f"{tid}_warmup.png"),
                    ]
                    if is_cad2d:
                        warmup_exports.append(("dxf", work / f"{tid}_warmup.dxf"))
                    warmup_args = {
                        "code": sculta_src,
                        "strict": True,
                        "lint": True,
                        "out": [str(p) for _, p in warmup_exports],
                        "size": 1200,
                    }
                    warm0, _ = mcp.request(
                        "tools/call",
                        {"name": "eval", "arguments": warmup_args},
                        timeout=args.timeout,
                    )
                    warm0_res = warm0.get("result")
                    if (
                        "error" in warm0
                        or not isinstance(warm0_res, dict)
                        or bool(warm0_res.get("isError", False))
                    ):
                        raise WarmupFailedError(
                            f"sculta-2d warmup failed on {tid}: {_summarize_mcp_error(warm0)}"
                        )

                    warm_times: list[float] = []
                    warm_errors: list[dict[str, str]] = []
                    sidecar_failures: list[dict[str, str]] = []
                    sculta_measured_trials: list[tuple[str, Path, Path | None]] = []

                    for r in range(args.warm_runs):
                        w_svg = work / f"{tid}_warm_{r}.svg"
                        w_png = work / f"{tid}_warm_{r}.png"
                        w_exports: list[tuple[str, Path]] = [("svg", w_svg), ("png", w_png)]
                        w_dxf: Path | None = None
                        if is_cad2d:
                            w_dxf = work / f"{tid}_warm_{r}.dxf"
                            w_exports.append(("dxf", w_dxf))
                        eval_args = {
                            "code": sculta_src,
                            "strict": True,
                            "lint": True,
                            "out": [str(p) for _, p in w_exports],
                            "size": 1200,
                        }
                        resp, dt = mcp.request(
                            "tools/call",
                            {"name": "eval", "arguments": eval_args},
                            timeout=args.timeout,
                        )
                        # Verify strictly outside the timer.
                        run_errs: list[str] = []
                        res = resp.get("result")
                        if "error" in resp or not isinstance(res, dict):
                            run_errs.append(_summarize_mcp_error(resp))
                        elif bool(res.get("isError", False)):
                            run_errs.append(_summarize_mcp_error(resp))
                        else:
                            run_errs.extend(_check_expected_outputs(w_exports))
                            png_ok, png_err = _verify_inline_png(res)
                            if not png_ok:
                                run_errs.append(png_err or "invalid inline PNG")
                            for fmt, fpath in w_exports:
                                sc_ok, sc_err = verify_sidecar(fpath, fmt, source_sha256)
                                if not sc_ok:
                                    reason = sc_err or "sidecar validation failed"
                                    sidecar_failures.append(
                                        {"run": f"warm_{r}", "artifact": fpath.name, "reason": reason}
                                    )
                                    run_errs.append(f"sidecar({fpath.name}): {reason}")

                        if run_errs:
                            warm_errors.append({"run": f"warm_{r}", "reason": "; ".join(run_errs)})
                        else:
                            warm_times.append(dt)
                            sculta_measured_trials.append((f"warm_{r}", w_svg, w_dxf))

                    # --- 1B. Sculta-2D Cold CLI ---
                    cold_times: list[float] = []
                    cold_rss_list: list[float] = []
                    cold_errors: list[dict[str, str]] = []
                    for r in range(args.baseline_runs):
                        c_svg = work / f"{tid}_cold_{r}.svg"
                        c_png = work / f"{tid}_cold_{r}.png"
                        c_exports: list[tuple[str, Path]] = [("svg", c_svg), ("png", c_png)]
                        c_dxf: Path | None = None
                        cmd = [
                            str(sculta_bin),
                            "eval",
                            str(sculta_path),
                            "--root",
                            str(fixtures_root),
                            "--out",
                            str(c_svg),
                            "--out",
                            str(c_png),
                        ]
                        if is_cad2d:
                            c_dxf = work / f"{tid}_cold_{r}.dxf"
                            c_exports.append(("dxf", c_dxf))
                            cmd.extend(["--out", str(c_dxf)])
                        cmd.extend(["--size", "1200"])
                        try:
                            rc, _out, err_s, c_ms, c_rss = run_timed_rss(cmd, timeout=args.timeout)
                        except subprocess.TimeoutExpired as exc:
                            raise ScultaCrashError(
                                f"sculta-2d cold CLI timed out on {tid} (cold_{r}) after {args.timeout:.2f}s"
                            ) from exc

                        run_errs = []
                        if rc != 0:
                            run_errs.append(f"rc={rc}: {err_s.strip()[:300]}")
                        else:
                            run_errs.extend(_check_expected_outputs(c_exports))
                            for fmt, fpath in c_exports:
                                sc_ok, sc_err = verify_sidecar(fpath, fmt, source_sha256)
                                if not sc_ok:
                                    reason = sc_err or "sidecar validation failed"
                                    sidecar_failures.append(
                                        {"run": f"cold_{r}", "artifact": fpath.name, "reason": reason}
                                    )
                                    run_errs.append(f"sidecar({fpath.name}): {reason}")

                        if run_errs:
                            cold_errors.append({"run": f"cold_{r}", "reason": "; ".join(run_errs)})
                        else:
                            cold_times.append(c_ms)
                            if c_rss > 0.0:
                                cold_rss_list.append(c_rss)
                            sculta_measured_trials.append((f"cold_{r}", c_svg, c_dxf))

                    # Grade EVERY successful measured warm and cold artifact (byte-deduplicated; never warmup).
                    sculta_dxf_applicable = task.get("dxf_checks") is not None
                    sculta_svg_trials = [
                        (lbl, svg_p) for lbl, svg_p, _ in sculta_measured_trials
                    ]
                    sculta_svg_ok, sculta_svg_errors = _grade_trial_artifacts(
                        sculta_svg_trials,
                        lambda p: _run_svg_oracle_for_task(p, task),
                        empty_error_message="zero successful measured runs",
                    )
                    if sculta_dxf_applicable:
                        sculta_dxf_trials = [
                            (lbl, dxf_p)
                            for lbl, _, dxf_p in sculta_measured_trials
                            if dxf_p is not None
                        ]
                        sculta_dxf_ok, sculta_dxf_errors = _grade_trial_artifacts(
                            sculta_dxf_trials,
                            lambda p: _run_dxf_oracle_for_task(p, task),
                            empty_error_message="zero successful measured runs",
                        )
                    else:
                        sculta_dxf_ok = True
                        sculta_dxf_errors = []

                    sidecar_ok = (len(sidecar_failures) == 0) and bool(warm_times) and bool(cold_times)
                    sidecar_error = sidecar_failures[0]["reason"] if sidecar_failures else None
                    sculta_internal_ok = (
                        bool(warm_times)
                        and bool(cold_times)
                        and not warm_errors
                        and not cold_errors
                    )

                    sculta_result: dict[str, Any] = {
                        "internal_ok": sculta_internal_ok,
                        "oracle_ok": sculta_svg_ok,
                        "oracle_errors": sculta_svg_errors,
                        "dxf_applicable": sculta_dxf_applicable,
                        "dxf_oracle_ok": sculta_dxf_ok,
                        "dxf_oracle_errors": sculta_dxf_errors,
                        "sidecar_ok": sidecar_ok,
                        "sidecar_error": sidecar_error,
                        "sidecar_failures": sidecar_failures,
                        "warm_errors": warm_errors,
                        "cold_errors": cold_errors,
                        "warm_samples_ms": list(warm_times),
                        "cold_samples_ms": list(cold_times),
                        "warm_p50_ms": round(percentile(warm_times, 0.50), 2),
                        "warm_p95_ms": round(percentile(warm_times, 0.95), 2),
                        "cold_p50_ms": round(percentile(cold_times, 0.50), 2),
                        "peak_rss_mb": _max_or_zero(cold_rss_list),
                        "source_tokens": estimate_tokens(sculta_src),
                    }

                    # --- 2. raw_svg (resvg render + svg_oracle) ---
                    raw_render_times: list[float] = []
                    raw_rss_list: list[float] = []
                    raw_run_errors: list[dict[str, str]] = []
                    for r in range(args.baseline_runs):
                        out_png = work / f"{tid}_raw_{r}.png"
                        try:
                            rc, _out, err_s, r_ms, r_rss = run_timed_rss(
                                [
                                    "resvg",
                                    "--quiet",
                                    *resvg_font_args,
                                    str(raw_svg_path),
                                    str(out_png),
                                ],
                                timeout=args.timeout,
                            )
                        except subprocess.TimeoutExpired:
                            raw_run_errors.append(
                                {
                                    "code": "TIMEOUT",
                                    "message": f"resvg timed out after {args.timeout:.2f}s",
                                }
                            )
                            continue
                        if rc != 0 or not out_png.is_file() or out_png.stat().st_size <= 0:
                            raw_run_errors.append(
                                {
                                    "code": "RENDER_ERROR",
                                    "message": f"resvg rc={rc}: {err_s.strip()[:300]}",
                                }
                            )
                        else:
                            raw_render_times.append(r_ms)
                        if r_rss > 0.0:
                            raw_rss_list.append(r_rss)

                    raw_oracle = _run_svg_oracle_for_task(raw_svg_path, task)
                    raw_errors = list(raw_oracle.get("errors", []))
                    raw_errors.extend(raw_run_errors)
                    raw_ok = bool(raw_oracle.get("ok")) and not raw_run_errors

                    raw_svg_result: dict[str, Any] = {
                        "oracle_ok": raw_ok,
                        "oracle_errors": raw_errors,
                        "samples_ms": list(raw_render_times),
                        "render_p50_ms": round(percentile(raw_render_times, 0.50), 2),
                        "peak_rss_mb": _max_or_zero(raw_rss_list),
                        "source_tokens": estimate_tokens(raw_svg_src),
                    }

                    # --- 3. d2 (when d2_fixture is non-null) ---
                    d2_result: dict[str, Any] | None = None
                    if task.get("d2_fixture"):
                        d2_path = _resolve_fixture(task["d2_fixture"], fixtures_root)
                        d2_src = d2_path.read_text(encoding="utf-8")
                        d2_svg_times: list[float] = []
                        d2_total_times: list[float] = []
                        d2_rss_list: list[float] = []
                        d2_run_errors: list[dict[str, str]] = []
                        d2_svg_trials: list[tuple[str, Path]] = []
                        for r in range(args.baseline_runs):
                            out_svg = work / f"{tid}_d2_{r}.svg"
                            out_png = work / f"{tid}_d2_{r}.png"
                            try:
                                rc, _out, err_s, d_ms, d_rss = run_timed_rss(
                                    ["d2", str(d2_path), str(out_svg)],
                                    timeout=args.timeout,
                                )
                            except subprocess.TimeoutExpired:
                                d2_run_errors.append(
                                    {
                                        "code": "TIMEOUT",
                                        "message": f"d2 timed out after {args.timeout:.2f}s",
                                    }
                                )
                                continue
                            if rc != 0 or not out_svg.is_file() or out_svg.stat().st_size <= 0:
                                d2_run_errors.append(
                                    {
                                        "code": "EXEC_ERROR",
                                        "message": f"d2 rc={rc}: {err_s.strip()[:300]}",
                                    }
                                )
                                if d_rss > 0.0:
                                    d2_rss_list.append(d_rss)
                                continue
                            d2_svg_times.append(d_ms)
                            d2_svg_trials.append((f"baseline_{r}", out_svg))
                            try:
                                r_rc, _r_out, r_err, r_ms, r_rss = run_timed_rss(
                                    [
                                        "resvg",
                                        "--quiet",
                                        *resvg_font_args,
                                        str(out_svg),
                                        str(out_png),
                                    ],
                                    timeout=args.timeout,
                                )
                            except subprocess.TimeoutExpired:
                                d2_run_errors.append(
                                    {
                                        "code": "TIMEOUT",
                                        "message": f"resvg (d2) timed out after {args.timeout:.2f}s",
                                    }
                                )
                                if d_rss > 0.0:
                                    d2_rss_list.append(d_rss)
                                continue
                            if r_rc != 0 or not out_png.is_file() or out_png.stat().st_size <= 0:
                                d2_run_errors.append(
                                    {
                                        "code": "EXEC_ERROR",
                                        "message": f"resvg rc={r_rc}: {r_err.strip()[:300]}",
                                    }
                                )
                            else:
                                d2_total_times.append(d_ms + r_ms)
                            peak = max(d_rss, r_rss)
                            if peak > 0.0:
                                d2_rss_list.append(peak)

                        if d2_svg_trials:
                            d2_oracle_ok, d2_oracle_errors = _grade_trial_artifacts(
                                d2_svg_trials,
                                lambda p: _run_svg_oracle_for_task(p, task),
                            )
                            d2_errors = list(d2_oracle_errors)
                            d2_ok = d2_oracle_ok and not d2_run_errors
                        else:
                            d2_errors = []
                            d2_ok = False
                        d2_errors.extend(d2_run_errors)

                        d2_result = {
                            "oracle_ok": d2_ok,
                            "oracle_errors": d2_errors,
                            "svg_samples_ms": list(d2_svg_times),
                            "svg_plus_png_samples_ms": list(d2_total_times),
                            "svg_p50_ms": round(percentile(d2_svg_times, 0.50), 2),
                            "svg_plus_png_p50_ms": round(percentile(d2_total_times, 0.50), 2),
                            "peak_rss_mb": _max_or_zero(d2_rss_list),
                            "source_tokens": estimate_tokens(d2_src),
                        }

                    # --- 4. Graphviz dot (when dot_fixture is non-null) ---
                    dot_result: dict[str, Any] | None = None
                    if task.get("dot_fixture"):
                        dot_path = _resolve_fixture(task["dot_fixture"], fixtures_root)
                        dot_src = dot_path.read_text(encoding="utf-8")
                        dot_svg_times: list[float] = []
                        dot_total_times: list[float] = []
                        dot_rss_list: list[float] = []
                        dot_run_errors: list[dict[str, str]] = []
                        dot_svg_trials: list[tuple[str, Path]] = []
                        for r in range(args.baseline_runs):
                            out_svg = work / f"{tid}_dot_{r}.svg"
                            out_png = work / f"{tid}_dot_{r}.png"
                            try:
                                rc, _out, err_s, g_ms, g_rss = run_timed_rss(
                                    ["dot", "-Tsvg", str(dot_path), "-o", str(out_svg)],
                                    timeout=args.timeout,
                                    env=dot_env,
                                )
                            except subprocess.TimeoutExpired:
                                dot_run_errors.append(
                                    {
                                        "code": "TIMEOUT",
                                        "message": f"dot timed out after {args.timeout:.2f}s",
                                    }
                                )
                                continue
                            if rc != 0 or not out_svg.is_file() or out_svg.stat().st_size <= 0:
                                dot_run_errors.append(
                                    {
                                        "code": "EXEC_ERROR",
                                        "message": f"dot rc={rc}: {err_s.strip()[:300]}",
                                    }
                                )
                                if g_rss > 0.0:
                                    dot_rss_list.append(g_rss)
                                continue
                            dot_svg_times.append(g_ms)
                            dot_svg_trials.append((f"baseline_{r}", out_svg))
                            try:
                                r_rc, _r_out, r_err, r_ms, r_rss = run_timed_rss(
                                    [
                                        "resvg",
                                        "--quiet",
                                        *resvg_font_args,
                                        str(out_svg),
                                        str(out_png),
                                    ],
                                    timeout=args.timeout,
                                )
                            except subprocess.TimeoutExpired:
                                dot_run_errors.append(
                                    {
                                        "code": "TIMEOUT",
                                        "message": f"resvg (dot) timed out after {args.timeout:.2f}s",
                                    }
                                )
                                if g_rss > 0.0:
                                    dot_rss_list.append(g_rss)
                                continue
                            if r_rc != 0 or not out_png.is_file() or out_png.stat().st_size <= 0:
                                dot_run_errors.append(
                                    {
                                        "code": "EXEC_ERROR",
                                        "message": f"resvg rc={r_rc}: {r_err.strip()[:300]}",
                                    }
                                )
                            else:
                                dot_total_times.append(g_ms + r_ms)
                            peak = max(g_rss, r_rss)
                            if peak > 0.0:
                                dot_rss_list.append(peak)

                        if dot_svg_trials:
                            dot_oracle_ok, dot_oracle_errors = _grade_trial_artifacts(
                                dot_svg_trials,
                                lambda p: _run_svg_oracle_for_task(p, task),
                            )
                            dot_errors = list(dot_oracle_errors)
                            dot_ok = dot_oracle_ok and not dot_run_errors
                        else:
                            dot_errors = []
                            dot_ok = False
                        dot_errors.extend(dot_run_errors)

                        dot_result = {
                            "oracle_ok": dot_ok,
                            "oracle_errors": dot_errors,
                            "svg_samples_ms": list(dot_svg_times),
                            "svg_plus_png_samples_ms": list(dot_total_times),
                            "svg_p50_ms": round(percentile(dot_svg_times, 0.50), 2),
                            "svg_plus_png_p50_ms": round(percentile(dot_total_times, 0.50), 2),
                            "peak_rss_mb": _max_or_zero(dot_rss_list),
                            "source_tokens": estimate_tokens(dot_src),
                        }

                    # --- 5. python-ezdxf (when ezdxf_fixture is non-null) ---
                    ezdxf_result: dict[str, Any] | None = None
                    if task.get("ezdxf_fixture"):
                        ez_path = _resolve_fixture(task["ezdxf_fixture"], fixtures_root)
                        ez_src = ez_path.read_text(encoding="utf-8")
                        ez_times: list[float] = []
                        ez_rss_list: list[float] = []
                        ez_run_errors: list[dict[str, str]] = []
                        ez_dxf_trials: list[tuple[str, Path]] = []
                        for r in range(args.baseline_runs):
                            out_dxf = work / f"{tid}_ezdxf_{r}.dxf"
                            try:
                                rc, _out, err_s, e_ms, e_rss = run_timed_rss(
                                    [sys.executable, str(ez_path), str(out_dxf)],
                                    timeout=args.timeout,
                                )
                            except subprocess.TimeoutExpired:
                                ez_run_errors.append(
                                    {
                                        "code": "TIMEOUT",
                                        "message": f"python-ezdxf timed out after {args.timeout:.2f}s",
                                    }
                                )
                                continue
                            if rc != 0 or not out_dxf.is_file() or out_dxf.stat().st_size <= 0:
                                ez_run_errors.append(
                                    {
                                        "code": "EXEC_ERROR",
                                        "message": f"python-ezdxf rc={rc}: {err_s.strip()[:300]}",
                                    }
                                )
                            else:
                                ez_times.append(e_ms)
                                ez_dxf_trials.append((f"baseline_{r}", out_dxf))
                            if e_rss > 0.0:
                                ez_rss_list.append(e_rss)

                        if ez_dxf_trials:
                            ez_oracle_ok, ez_oracle_errors = _grade_trial_artifacts(
                                ez_dxf_trials,
                                lambda p: _run_dxf_oracle_for_task(p, task),
                            )
                            ez_errors = list(ez_oracle_errors)
                            ez_ok = ez_oracle_ok and not ez_run_errors
                        else:
                            ez_errors = []
                            ez_ok = False
                        ez_errors.extend(ez_run_errors)

                        ezdxf_result = {
                            "oracle_ok": ez_ok,
                            "oracle_errors": ez_errors,
                            "samples_ms": list(ez_times),
                            "p50_ms": round(percentile(ez_times, 0.50), 2),
                            "peak_rss_mb": _max_or_zero(ez_rss_list),
                            "source_tokens": estimate_tokens(ez_src),
                        }

                    task_results.append(
                        {
                            "id": tid,
                            "pack": pack,
                            "category": task.get("category"),
                            "theme": task.get("theme"),
                            "sculta_2d": sculta_result,
                            "raw_svg": raw_svg_result,
                            "d2": d2_result,
                            "dot": dot_result,
                            "python_ezdxf": ezdxf_result,
                        }
                    )
            finally:
                if mcp is not None:
                    if isinstance(sys.exception(), (KeyboardInterrupt, SystemExit)):
                        mcp._force_kill()
                    mcp.close()
    except (WarmupFailedError, ScultaCrashError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 3
    except (FileNotFoundError, RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    finally:
        if sigterm_installed:
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except ValueError:
                pass

    summary = compute_summary(
        task_results,
        mcp_schema_tokens=mcp_schema_tokens,
        mcp_schema_lexical_tokens=mcp_schema_lexical_tokens,
        grammar_raw_tokens=grammar_raw_tokens,
        grammar_json_tokens=grammar_json_tokens,
        tool_versions=tool_versions,
        disk_mb=disk_mb,
    )

    report = {
        "suite": suite.get("suite"),
        "version": suite.get("version"),
        "tool_versions": tool_versions,
        "environment": {
            "system": platform.system(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "sculta_bin": str(sculta_bin),
            "fixtures_root": str(fixtures_root),
            "warm_runs_per_task": args.warm_runs,
            "baseline_runs_per_task": args.baseline_runs,
            "timeout_sec": args.timeout,
            "disk_mb": disk_mb,
        },
        "summary": summary,
        "tasks": task_results,
    }

    try:
        payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding="utf-8")
    except (OSError, ValueError, TypeError) as exc:
        print(f"Error: failed to write report `{args.out}`: {exc}", file=sys.stderr)
        return 2

    total = summary["tasks_total"]
    internal_pass = summary["sculta_2d"]["internal_passed"]
    warm_failed_runs = summary["sculta_2d"]["warm_failed_runs"]
    cold_failed_runs = summary["sculta_2d"]["cold_failed_runs"]
    sculta_pass = summary["sculta_2d"]["oracle_passed"]
    dxf_pass = summary["sculta_2d_dxf_passed"]
    dxf_total = summary["sculta_2d_dxf_total"]
    sidecar_pass = summary["sculta_2d_sidecar_passed"]
    raw_pass = summary["raw_svg"]["oracle_passed"]
    d2_pass = summary["d2"]["oracle_passed"]
    d2_total = summary["d2"]["tasks_applicable"]
    dot_pass = summary["dot"]["oracle_passed"]
    dot_total = summary["dot"]["tasks_applicable"]
    ez_pass = summary["python_ezdxf"]["oracle_passed"]
    ez_total = summary["python_ezdxf"]["tasks_applicable"]

    print(
        f"Gate 2 Summary ({total} tasks): "
        f"Sculta-2D internal={internal_pass}/{total} "
        f"(warm_fail={warm_failed_runs}, cold_fail={cold_failed_runs}), "
        f"warm p50={summary['sculta_2d']['warm_p50_ms']}ms, "
        f"cold p50={summary['sculta_2d']['cold_p50_ms']}ms, "
        f"SVG oracle: Sculta {sculta_pass}/{total}, raw-svg {raw_pass}/{total}, "
        f"d2 {d2_pass}/{d2_total}, dot {dot_pass}/{dot_total}; "
        f"DXF oracle: Sculta {dxf_pass}/{dxf_total}, python-ezdxf {ez_pass}/{ez_total}; "
        f"sidecars: {sidecar_pass}/{total}."
    )
    print(f"Report written to {args.out}")

    all_sculta_ok = (
        internal_pass == total
        and warm_failed_runs == 0
        and cold_failed_runs == 0
        and sculta_pass == total
        and dxf_pass == dxf_total
        and sidecar_pass == total
    )
    return 0 if all_sculta_ok else 3


if __name__ == "__main__":
    raise SystemExit(main())
