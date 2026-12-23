# Batched Fail-Fast Gate 2 Certification (`smoke-5` / `stratified-10` / `full-25`)

Operational runbook for quota-gated live multi-provider Gate 2 certification of `Sculta-2D` via [`runners/gate2_agent_panel.py`](./runners/gate2_agent_panel.py) (`sculta-2d` vs. `raw-svg` vs. `d2` on diagram packs `figure`, `arch`, `wire`).

## Live Panel Deferral Status (`D-012`)

- **Status:** **`PENDING — Quota-Gated`**
- **Deferred timestamp:** `2026-12-22T04:46:41Z` — no live LLM panel runs were executed during Phase 2.4 M4.
- **Provider quota snapshot at deferral:**
  - `antigravity` Gemini pool: **`YELLOW`** (`34%` remaining, pace `-10.9%`)
  - `antigravity` 3P pool: **`RED [EXHAUSTED]`**
  - `claudeAgent` native: **`GREEN`** (`42%` remaining)
  - `codex` native: **`GREEN`** (`79%` remaining)
- **Prerequisite:** Do not start live `smoke-5`, `stratified-10`, or `full-25` waves until all three native providers (`antigravity`, `claudeAgent`, `codex`) return to `GREEN`. Never route Anthropic/OpenAI arms or judges through Antigravity's 3P pool while `RED`.

## Deterministic Systems Baseline (`results/gate2_2d_25_report.json`)

Measured locally with zero LLM calls via `runners/gate2_bench.py`:

- **External oracles:** `25/25` SVG (`100.0%`), `4/4` `cad2d` DXF (`100.0%`), `25/25` `.sculta-meta.json` sidecars.
- **Latency & footprint:** `6.10 ms` warm `p50` (`25.34 ms` `p95`), `15.32 ms` cold `p50` (`34.96 ms` `p95`), `17.02 MB` median RSS, `6.57 MB` binary disk.
- **MCP budget:** `515` schema tokens, `182` raw grammar tokens, `375.8` mean source tokens.
- **Warm speedups:** `15.05×` vs. `d2` (SVG+PNG), `15.37×` vs. `dot` (SVG+PNG), `8.52×` vs. `raw-svg` (PNG), `23.73×` vs. `python-ezdxf`.

## 1. Run Counts by Subset (3 Providers: `claude`, `codex`, `agy`)

`d2` runs only on diagram packs (`figure`, `arch`, `wire`). `plan` and `cad2d` run `sculta-2d` and `raw-svg` only.

| Subset | Suite | Tasks | Diagram × 3 | Non-Diagram × 2 | Runs / Provider | Total Runs (3p) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: |
| `smoke-5` | `suites/gate2_2d_smoke.json` | 5 | 3 × 3 = 9 | 2 × 2 = 4 | 13 | **39** |
| `stratified-10` | `suites/gate2_2d_25.json` | 10 | 6 × 3 = 18 | 4 × 2 = 8 | 26 | **78** |
| `full-25` | `suites/gate2_2d_25.json` | 25 | 16 × 3 = 48 | 9 × 2 = 18 | 66 | **198** |

`stratified-10` selects 2 tasks per pack across all 5 packs, covers all 3 themes (`clean-light`, `blueprint`, `clean-dark`), and explicitly includes `cad_03_exploded_3d_proj` (the sandboxed `import_proj()` 3D asset bridge):
`fig_01_memory_hierarchy`, `fig_04_neural_transformer_block`, `arch_01_multiregion_vpc`, `arch_04_microservice_mesh`, `plan_01_two_bed_apartment`, `plan_04_conference_booth`, `cad_01_mounting_bracket`, `cad_03_exploded_3d_proj`, `wire_03_mobile_checkout`, `wire_04_observability_dashboard`.

Every `cad_03_exploded_3d_proj` arm receives the same three declared inputs in `work/assets/`. They are the source model `part_bracket_3d.sculta`, the projection `part_bracket_ortho.svg`, and its sidecar `part_bracket_ortho.svg.sculta-meta.json`. The driver excludes this staged input directory when collecting outputs.

### Provider state and isolation

Keep the work root outside the checkout. On macOS, Seatbelt denies reads and writes to the following history stores, including database sidecars.

| Provider | State roots | Denied stores |
| --- | --- | --- |
| Claude | `~/.claude` and `CLAUDE_CONFIG_DIR` | Entries under `projects/` whose names contain `sculta-variants` or the resolved checkout slug, including submodules |
| Codex | `~/.codex` and `CODEX_HOME` | `sessions/`, `archived_sessions/`, `thread_history*`, `state*`, `logs*`, `memories*`, `history.jsonl*` and `session_index.jsonl*` |
| Antigravity | `~/.gemini/antigravity-cli` and `~/.gemini/antigravity` | `brain/`, `conversations/` and `conversation_summaries.db*` |

Seatbelt also blocks removal or renaming of each state root, Claude’s `projects/` directory and `~/.gemini`. Paths containing double quotes are rejected. Codex arms use `--ephemeral`. Claude can create a session for the temporary working directory.

On Linux, bubblewrap gives each arm a writable temporary home, a private `TMPDIR` at `/var/tmp` and a device filesystem. It mounts existing CLI state directories read-write when they do not overlap a denied tree. Missing or excluded state directories start empty. The repository, fixtures, other arms and panel logs remain masked.

**Provider state is shared.** The macOS rules cover the listed paths only. Other projects, caches, copies in external stores and Linux provider history may still contain benchmark material. Use a dedicated clean account for certification when that is possible.

Interrupting a panel run with Ctrl-C, `SIGTERM` or `SIGHUP` stops active provider process groups and leaves interrupted arms available for retry. A helper that starts a separate session can outlive its provider group.

## 2. Quota & Binary Pre-Flight

Always run inside the pinned Nix devShell with `--no-write-lock-file` (never `bash -lc`):

```bash
python3 ~/.agents/knowledge/skills/t3-teamwork/scripts/quota_advisor.py --lead antigravity

nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
cd /path/to/sculta-variants/sculta-bench
SCULTA_BENCH_REQUIRE_TOOLS=1 PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v'
```

## 3. Fast Canary (`smoke-5`, `--tier fast`, 39 Runs)

Run `sculta-2d` first (15 runs) as a fail-fast wave and enforce `check-wave` + a manual DSL-gap checkpoint **before** spending baseline quota on `raw-svg` and `d2` (24 runs):

```bash
# Step A — Wave A: initialize smoke-5 and run sculta-2d canary (15 runs) + automated gate
nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
cd /path/to/sculta-variants/sculta-bench
MANIFEST="runs/gate2_panel_smoke5_fast/manifest.json"
SCULTA_BIN="../sculta-2d/target/release/sculta-2d"

python3 runners/gate2_agent_panel.py init \
  --subset smoke-5 --tier fast \
  --out "${MANIFEST}"

python3 runners/gate2_agent_panel.py run \
  --manifest "${MANIFEST}" \
  --tool sculta-2d \
  --sculta-bin "${SCULTA_BIN}" \
  --parallel-providers

# Automated fail-fast stop: exits 3 if < 14/15 passed, any pending/timeout/error/degenerate run
python3 runners/gate2_agent_panel.py check-wave \
  --manifest "${MANIFEST}" \
  --tool sculta-2d \
  --min-pass-count 14 \
  --max-timeouts 0 \
  --max-errors 0'
```

- **Mandatory manual DSL-gap checkpoint (STOP before Step B):** Inspect `runs/gate2_panel_smoke5_fast/logs/` and rendered contact sheets for any DSL expressiveness gap blocking clean layout. Only after **both** `check-wave` exits `0` **and** you confirm zero blocking DSL gaps, run Step B:

```bash
# Step B — Wave B: baselines (24 runs) + 1 fast non-author judge/package + score
nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
cd /path/to/sculta-variants/sculta-bench
MANIFEST="runs/gate2_panel_smoke5_fast/manifest.json"

python3 runners/gate2_agent_panel.py run \
  --manifest "${MANIFEST}" \
  --tool raw-svg d2 \
  --parallel-providers

python3 runners/gate2_agent_panel.py check-wave \
  --manifest "${MANIFEST}" \
  --tool raw-svg d2 \
  --max-timeouts 0 \
  --max-errors 0

python3 runners/gate2_agent_panel.py judge \
  --manifest "${MANIFEST}" \
  --tier fast --judges-per-package 1 --parallel-judges

rc=0
python3 runners/gate2_agent_panel.py score \
  --manifest "${MANIFEST}" \
  --systems-report results/gate2_2d_25_report.json \
  --out results/gate2_panel_smoke5_fast_summary.json || rc=$?
echo "score_exit=$rc"
[ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]'
```

- **Fail-fast abort trigger:** Halt before Step B if `check-wave` exits non-zero (`< 14/15` oracle pass, any pending run, timeout, error, or degenerate run) or if manual inspection finds a blocking DSL gap.

## 4. Stratified Certification (`stratified-10`, 78 Runs)

Swap `TIER=fast` → `TIER=flagship` (and omit `--tier fast --judges-per-package 1` on `judge` for full 2-judge cross-provider coverage). Run each wave's `sculta-2d` arm followed by `check-wave` and a manual DSL-gap checkpoint **before** baselines:

```bash
# Wave 1A: initialize and run sculta-2d on smoke-5 tasks + check-wave
nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
cd /path/to/sculta-variants/sculta-bench
TIER=flagship
MANIFEST="runs/gate2_panel_s10_${TIER}/manifest.json"
SCULTA_BIN="../sculta-2d/target/release/sculta-2d"
TASKS_W1="fig_01_memory_hierarchy arch_01_multiregion_vpc plan_01_two_bed_apartment cad_01_mounting_bracket wire_03_mobile_checkout"

python3 runners/gate2_agent_panel.py init \
  --subset stratified-10 --tier "${TIER}" \
  --out "${MANIFEST}"

python3 runners/gate2_agent_panel.py run --manifest "${MANIFEST}" --tool sculta-2d --task ${TASKS_W1} --sculta-bin "${SCULTA_BIN}" --parallel-providers
python3 runners/gate2_agent_panel.py check-wave --manifest "${MANIFEST}" --tool sculta-2d --task ${TASKS_W1} --min-pass-count 14 --max-timeouts 0 --max-errors 0'
```

- **Mandatory manual DSL-gap checkpoint (Wave 1A → Wave 1B):** Confirm zero blocking DSL gaps in Wave 1A before spending Wave 1B baseline quota.

```bash
# Wave 1B + Wave 2A: baselines for W1, then sculta-2d for W2 + check-wave
nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
cd /path/to/sculta-variants/sculta-bench
TIER=flagship
MANIFEST="runs/gate2_panel_s10_${TIER}/manifest.json"
SCULTA_BIN="../sculta-2d/target/release/sculta-2d"
TASKS_W1="fig_01_memory_hierarchy arch_01_multiregion_vpc plan_01_two_bed_apartment cad_01_mounting_bracket wire_03_mobile_checkout"
TASKS_W2="fig_04_neural_transformer_block arch_04_microservice_mesh plan_04_conference_booth cad_03_exploded_3d_proj wire_04_observability_dashboard"

python3 runners/gate2_agent_panel.py run --manifest "${MANIFEST}" --tool raw-svg d2 --task ${TASKS_W1} --parallel-providers
python3 runners/gate2_agent_panel.py check-wave --manifest "${MANIFEST}" --tool raw-svg d2 --task ${TASKS_W1} --max-timeouts 0 --max-errors 0

python3 runners/gate2_agent_panel.py run --manifest "${MANIFEST}" --tool sculta-2d --task ${TASKS_W2} --sculta-bin "${SCULTA_BIN}" --parallel-providers
python3 runners/gate2_agent_panel.py check-wave --manifest "${MANIFEST}" --tool sculta-2d --task ${TASKS_W2} --min-pass-count 14 --max-timeouts 0 --max-errors 0'
```

- **Mandatory manual DSL-gap checkpoint (Wave 2A → Wave 2B):** Confirm zero blocking DSL gaps in Wave 2A (especially `cad_03_exploded_3d_proj` `import_proj()` bridge and dark-theme contrast) before running Wave 2B baselines and judging.

```bash
# Wave 2B + blind cross-provider judging (2 non-author judges/package) + score
nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
cd /path/to/sculta-variants/sculta-bench
TIER=flagship
MANIFEST="runs/gate2_panel_s10_${TIER}/manifest.json"
TASKS_W2="fig_04_neural_transformer_block arch_04_microservice_mesh plan_04_conference_booth cad_03_exploded_3d_proj wire_04_observability_dashboard"

python3 runners/gate2_agent_panel.py run --manifest "${MANIFEST}" --tool raw-svg d2 --task ${TASKS_W2} --parallel-providers
python3 runners/gate2_agent_panel.py check-wave --manifest "${MANIFEST}" --tool raw-svg d2 --task ${TASKS_W2} --max-timeouts 0 --max-errors 0

python3 runners/gate2_agent_panel.py judge \
  --manifest "${MANIFEST}" \
  --parallel-judges

rc=0
python3 runners/gate2_agent_panel.py score \
  --manifest "${MANIFEST}" \
  --systems-report results/gate2_2d_25_report.json \
  --out "results/gate2_panel_s10_${TIER}_summary.json" || rc=$?
echo "score_exit=$rc"
[ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]'
```

## 5. Full Certification (`full-25`, 198 Runs)

Initialize with `--subset full-25` and run Wave A (`sculta-2d`) → `check-wave` + manual DSL-gap checkpoint → Wave B (`raw-svg`/`d2`) → `judge` → `score`. Keep `runs/` and `results/` untracked.

```bash
# Wave A: initialize + sculta-2d (75 runs) + automated check-wave gate
nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
cd /path/to/sculta-variants/sculta-bench
MANIFEST="runs/gate2_panel_full25_flagship/manifest.json"
python3 runners/gate2_agent_panel.py init --subset full-25 --tier flagship --out "${MANIFEST}"
python3 runners/gate2_agent_panel.py run --manifest "${MANIFEST}" --tool sculta-2d --parallel-providers
python3 runners/gate2_agent_panel.py check-wave --manifest "${MANIFEST}" --tool sculta-2d --min-pass-rate 0.93 --max-timeouts 0 --max-errors 0'
```

- **Mandatory manual DSL-gap checkpoint (Wave A → Wave B):** Confirm zero blocking DSL gaps before dispatching the 123 baseline runs in Wave B:

```bash
# Wave B: baselines + cross-provider judging + certified score
nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
cd /path/to/sculta-variants/sculta-bench
MANIFEST="runs/gate2_panel_full25_flagship/manifest.json"
python3 runners/gate2_agent_panel.py run --manifest "${MANIFEST}" --tool raw-svg d2 --parallel-providers
python3 runners/gate2_agent_panel.py check-wave --manifest "${MANIFEST}" --tool raw-svg d2 --max-timeouts 0 --max-errors 0
python3 runners/gate2_agent_panel.py judge --manifest "${MANIFEST}" --parallel-judges
rc=0
python3 runners/gate2_agent_panel.py score \
  --manifest "${MANIFEST}" \
  --systems-report results/gate2_2d_25_report.json \
  --out results/gate2_panel_full25_flagship_summary.json || rc=$?
echo "score_exit=$rc"
[ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]'
```

## 6. Reusing Locked Baselines, Offline Reparse & Export-Only Review

- **Reuse locked `raw-svg` and `d2` baselines** when evaluating a new `sculta-2d` revision (restricted strictly to `raw-svg` and `d2`, rejects `sculta-2d` reuse, requires exact 64-hex `prompt_hash` match and link-free in-dir artifact/log paths, re-renders every baseline SVG fresh under active `resvg`/fonts via `--fonts-dir`, stages atomically before swapping, and clears stale blind scores):
  ```bash
  nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
  cd /path/to/sculta-variants/sculta-bench
  python3 runners/gate2_agent_panel.py init \
    --subset stratified-10 --tier flagship \
    --fonts-dir fonts \
    --reuse-baselines runs/gate2_panel_s10_flagship/manifest.json \
    --out runs/gate2_panel_s10_rev2/manifest.json'
  ```
- **Offline log re-parse & oracle re-grade** (zero LLM calls; skips untouched `pending` runs, compares current on-disk SHA-256 digests against stored `artifact_sha256`/`dxf_sha256`/`contact_sheet_sha256`, re-renders contact sheets fresh on changed/missing evidence, and invalidates all judges' blind scores across the affected comparison):
  ```bash
  nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
  cd /path/to/sculta-variants/sculta-bench
  python3 runners/gate2_agent_panel.py reparse --manifest runs/gate2_panel_s10_flagship/manifest.json'
  ```
- **Output violations persist across reparses.** Submit ordinary single-link files. Even a convenience symlink such as `final.svg` pointing to `output.svg` makes the arm degenerate and prevents an oracle pass. The driver also rejects hardlinks, special files and unreadable directories. A malformed `logs/<run_key>/sandbox_guardrails.json` or manifest `sandbox_guardrail_errors` field counts as a violation. Both must be lists of strings when present. If `reparse` finds a violation in saved artifacts, removing the offending file and reparsing again preserves the violation. Only a clean `run --force` for the affected arm clears it.
- **Export scrubbed human review bundle without calling judges** — **share ONLY `blind/public/`** (`blind_manifest.json`, `review_sheet.html`, and `packages/pkg_<12digits>/candidate_<L>.png`). Private files stay isolated in `blind/private/` (`blind_key.json`, `blind_results.json`, mode `0600`) and are never distributed to reviewers:
  ```bash
  nix develop --no-write-lock-file --command bash -c 'set -euo pipefail
  cd /path/to/sculta-variants/sculta-bench
  python3 runners/gate2_agent_panel.py judge \
    --manifest runs/gate2_panel_s10_flagship/manifest.json \
    --judge-mode export-only --dry-run'
  ```
- **Transient retries & overwrite guard:** Append `--rerun-failed` to `run` to retry only errored entries without duplicating completed runs. `init` refuses to overwrite an existing non-empty panel directory unless `--force` is passed. Re-running `judge` hits the strict 64-hex SHA-256 verdict cache automatically (verdicts validated in `[1.0, 5.0]`) unless `--force` is passed; cache misses and failed re-judges purge stale scores for the affected judge immediately before dispatch.

## 7. Gate 2 Exit Thresholds ([`docs/16-sculta-2d-phase24-spec.md`](../docs/16-sculta-2d-phase24-spec.md) §3)

All threshold checks run on **unrounded** raw floats; rounding applies strictly to presentation fields.

| Criterion | **GO** | **ITERATE** | **KILL / PIVOT** |
| :--- | :--- | :--- | :--- |
| Structural defect rate (`sculta-2d` external oracles, live panel) | `< 5%` | `5–12%` | `> 12%` |
| Systems 25-task structural report (`--systems-report`)² | `25/25` (`0%` defects), `0` failed, `4/4` DXF, `25/25` sidecars | `22–24/25` (`4–12%` defects, zero run/DXF/sidecar failure) | `> 12%` defects or any run/DXF/sidecar failure |
| Repair turns to clean pass vs. `raw-svg` (exact `Fraction`) | `>= 3.0×` fewer (or `sculta_zero_repairs`) | `1.5–2.9×` fewer (or `both_zero_repairs`¹) | `< 1.5×` (or `raw_svg_zero_repairs`) |
| Warm `eval` + lint + PNG proof `p50` | `< 50 ms` | `50–150 ms` | `> 150 ms` |
| Blind visual rubric on `figure` pack (1–5 non-author, complete paired comparisons) | Beats `d2` | Trails `d2` (`>= 2.5`) | `< 2.5` (unacceptable legibility) |

¹ *`both_zero_repairs` heuristic:* When both `sculta-2d` and `raw-svg` achieve `0.0` mean repair turns across verified passing runs (literal ratio `1.0`), the criterion is scored **`ITERATE`** rather than `KILL_OR_PIVOT` because zero-repair parity does not indicate regression. When either arm has `0` verified passing runs, the scorer emits `repair_turns_ratio_status = "no_passing_runs"` (`INSUFFICIENT_DATA`) rather than falling back to failed runs.

² *Strict deterministic systems policy:* The deterministic 25-task `--systems-report` gate requires **`25/25` (`0%` defects)** for **`GO`** (matching `scripts/sync_site_data.py`'s `PASS` criterion), which is intentionally stricter than the live-agent panel's `< 5%` structural defect rule. A `24/25` (`4%`) or `22–23/25` (`8–12%`) deterministic report with zero run/DXF/sidecar failure scores **`ITERATE`**. Truncated `tasks` lists, wrong `suite`, wrong `tasks_applicable`, or mismatched summary/`by_pack` totals score `insufficient_data`.

Exit codes:
- `score`: `0` (`GO` or `ITERATE` in certified manifest-reconciled verified mode), `2` (CLI/IO/config/malformed-input error), `3` (`KILL_OR_PIVOT`, `INSUFFICIENT_DATA`, `UNVERIFIED_INFORMATIONAL` under `--no-verify`, or ad-hoc `--transcripts` uncertified mode).
- `check-wave`: `0` (wave cleared), `2` (invalid args/empty selection), `3` (wave gate aborted).
