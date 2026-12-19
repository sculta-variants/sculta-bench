# Batched Fail-Fast Gate 1 Certification (`stratified-8` / `full-20`)

Operational runbook for completing deferred full Gate 1 certification of `sculta-doc` (currently provisionally closed at **`f366883`** / Stage 1.5.4) without changing `runners/gate1_agent_panel.py`.

## Provisional Stage 1.5.4 Baseline (`sculta-doc @ f366883`)

- **Systems (`gate1_doc_20_report.json`):** `20/20` Poppler oracle, `5.42 ms` warm p50 (**`165.01×`** vs Chrome PDF+PNG `894.22 ms`), `595` MCP schema tokens.
- **Flagship `smoke-3` (`gate1_panel_v1_5_4_canary_summary.json`):** `9/9` (`100%`, `0` timeouts), `9,594.0` tok/pass (**`2.53×`** vs Chrome, `7.79×` vs PPTX), `$0.5784`/pass, `4.24` vs Chrome `4.44` (`ITERATE`).
- **Fast `smoke-3` (`gate1_panel_v1_5_4_fast_canary_summary.json`):** `9/9` (`100%`, `0` timeouts), `9,777.4` tok/pass (**`2.06×`** vs Chrome, `8.27×` vs PPTX), `$0.1866`/pass, `4.21` vs Chrome `4.30` (`ITERATE`).
- **Prior `stratified-8` (`v1.0`, `gate1_panel_summary.json`):** `23/24` (`95.83%`, `0` timeouts), `13,593.6` tok/pass, `3.74` vs Chrome `4.39` (`ITERATE`).

## 1. Why Batch (`sculta-doc`-First Per Wave)

Running `sculta-doc` alone for a 2–3 task wave (`6–9` runs) finishes in ~5–10 minutes and immediately scores completed transcripts via `score --manifest` (which aggregates only written `transcripts/*.json` files and ignores `pending` entries). If a regression or lint blind spot appears in Wave 1, you stop immediately before spending tokens or wall-clock time on `chrome-html` / `python-pptx` baselines or later waves.

## 2. Quota & Binary Pre-Flight

1. **Check live provider quota:**
   ```bash
   python3 /Users/hays/.gemini/config/skills/t3-teamwork/scripts/quota_advisor.py --lead antigravity
   ```
   - Require `codex` weekly headroom **`>= 35%`** before a full `flagship` 72-run pass (or run `--tier fast` first, which consumes ~`3×` less quota and avoids Chrome/PPTX timeouts).
   - Require `claudeAgent` and `antigravity` Gemini pools `GREEN`. Never route Anthropic/OpenAI work through Antigravity's 3P pool while `RED`.
2. **Confirm release binary & systems gate** (always inside `nix develop`, never `bash -lc`):
   ```bash
   nix develop --command bash -c 'set -euo pipefail
   cd /Users/hays/Projects/sculta-variants
   make check-matrix
   make bench-gate1'
   ```
   Confirm `40/40` matrix pass, `20/20` Poppler oracle, and `>= 50×` speedup.

## 3. Initialize One Resumable Manifest (`stratified-8`, 72 Runs)

`STRATIFIED_8_TASK_IDS` (8 tasks × 3 providers × 3 tools = 72 runs) covers all 4 categories, all 5 formats, light/dark themes, SVG assets, and version lock:

- `exec_01_seed_pitch`, `exec_04_product_launch`
- `data_02_svg_chart_report`, `data_05_4x3_lab_briefing`
- `brief_01_rfc_protocol`, `brief_03_incident_postmortem`
- `poster_01_conference_a1`, `poster_04_release_onepager`

Initialize once (swap `fast` → `flagship` for full flagship certification):

```bash
nix develop --command bash -c 'set -euo pipefail
cd /Users/hays/Projects/sculta-variants
TIER=fast
OUT="sculta-bench/runs/gate1_panel_v1_5_4_s8_${TIER}/manifest.json"
python3 sculta-bench/runners/gate1_agent_panel.py init \
  --subset stratified-8 --tier "${TIER}" \
  --out "${OUT}"'
```

*(Note: Once any `s8` manifest has all 48 `chrome-html` + `python-pptx` baseline runs completed, subsequent `sculta-doc` revisions can skip baseline execution completely via `--reuse-baselines <completed-s8-manifest.json>`.)*

## 4. Three Fail-Fast Waves

Note that `gate1_agent_panel.py score` exits `0` on `GO` or `ITERATE` and `3` on `KILL_OR_PIVOT` or `PENDING_TRANSCRIPTS` (after writing its JSON report). In interactive batched runs, wrap `score` with `rc=0; ... || rc=$?; [ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]` and inspect the printed JSON; drop `|| rc=$?` if you want `KILL_OR_PIVOT` to halt a non-interactive script immediately.

### Wave 1 — Core Smoke (`3` tasks: `exec_01_seed_pitch`, `data_02_svg_chart_report`, `brief_01_rfc_protocol`)

```bash
nix develop --command bash -c 'set -euo pipefail
cd /Users/hays/Projects/sculta-variants
TIER=fast
MANIFEST="sculta-bench/runs/gate1_panel_v1_5_4_s8_${TIER}/manifest.json"
TASKS="exec_01_seed_pitch data_02_svg_chart_report brief_01_rfc_protocol"

# 1. sculta-doc first (9 runs)
python3 sculta-bench/runners/gate1_agent_panel.py run \
  --manifest "${MANIFEST}" \
  --tool sculta-doc --task ${TASKS} \
  --sculta-bin sculta-doc/target/release/sculta-doc \
  --parallel-providers

# 2. Early fail-fast score
rc=0
python3 sculta-bench/runners/gate1_agent_panel.py score \
  --manifest "${MANIFEST}" \
  --systems-report sculta-bench/results/gate1_doc_20_report.json || rc=$?
[ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]'
```

- **Fail-fast gate:** Abort & diagnose before running baselines if `sculta-doc` oracle pass **`< 8/9`** (`< 88.9%`), any timeout occurs, or `mean_repair_turns > 5.0`.
- **Wave 1 baselines & blind judge** (add `--tier fast --judges-per-package 1` for fast; omit for flagship 2-judge panel):

```bash
nix develop --command bash -c 'set -euo pipefail
cd /Users/hays/Projects/sculta-variants
TIER=fast
MANIFEST="sculta-bench/runs/gate1_panel_v1_5_4_s8_${TIER}/manifest.json"
TASKS="exec_01_seed_pitch data_02_svg_chart_report brief_01_rfc_protocol"
JUDGE_FLAGS="--tier fast --judges-per-package 1"  # set "" for flagship

python3 sculta-bench/runners/gate1_agent_panel.py run \
  --manifest "${MANIFEST}" \
  --tool chrome-html python-pptx --task ${TASKS} \
  --parallel-providers
python3 sculta-bench/runners/gate1_agent_panel.py judge \
  --manifest "${MANIFEST}" --task ${TASKS} ${JUDGE_FLAGS} --parallel-judges
rc=0
python3 sculta-bench/runners/gate1_agent_panel.py score \
  --manifest "${MANIFEST}" \
  --systems-report sculta-bench/results/gate1_doc_20_report.json || rc=$?
[ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]'
```

Confirm **`0` blind judge errors** and cumulative Dim 3 token ratio **`>= 1.8×`** before starting Wave 2.

### Wave 2 — High-Risk Formats (`2` tasks: `poster_01_conference_a1`, `data_05_4x3_lab_briefing`)

```bash
nix develop --command bash -c 'set -euo pipefail
cd /Users/hays/Projects/sculta-variants
TIER=fast
MANIFEST="sculta-bench/runs/gate1_panel_v1_5_4_s8_${TIER}/manifest.json"
TASKS="poster_01_conference_a1 data_05_4x3_lab_briefing"

python3 sculta-bench/runners/gate1_agent_panel.py run \
  --manifest "${MANIFEST}" \
  --tool sculta-doc --task ${TASKS} \
  --sculta-bin sculta-doc/target/release/sculta-doc \
  --parallel-providers
rc=0
python3 sculta-bench/runners/gate1_agent_panel.py score \
  --manifest "${MANIFEST}" \
  --systems-report sculta-bench/results/gate1_doc_20_report.json || rc=$?
[ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]'
```

- **Fail-fast gate:** Abort before baselines if cumulative `sculta-doc` pass **`< 14/15`** (`< 93.3%`), any single-sheet `poster-a1` spill or timeout occurs, or `mean_repair_turns > 5.0`.
- Then run Wave 2 baselines (`--tool chrome-html python-pptx --task poster_01_conference_a1 data_05_4x3_lab_briefing --parallel-providers`), Wave 2 `judge --task ... --parallel-judges`, and cumulative `score`.

### Wave 3 — Remaining Coverage (`3` tasks: `exec_04_product_launch`, `brief_03_incident_postmortem`, `poster_04_release_onepager`)

```bash
nix develop --command bash -c 'set -euo pipefail
cd /Users/hays/Projects/sculta-variants
TIER=fast
MANIFEST="sculta-bench/runs/gate1_panel_v1_5_4_s8_${TIER}/manifest.json"
TASKS="exec_04_product_launch brief_03_incident_postmortem poster_04_release_onepager"
JUDGE_FLAGS="--tier fast --judges-per-package 1"  # set "" for flagship

python3 sculta-bench/runners/gate1_agent_panel.py run \
  --manifest "${MANIFEST}" \
  --tool sculta-doc --task ${TASKS} \
  --sculta-bin sculta-doc/target/release/sculta-doc \
  --parallel-providers
python3 sculta-bench/runners/gate1_agent_panel.py run \
  --manifest "${MANIFEST}" \
  --tool chrome-html python-pptx --task ${TASKS} \
  --parallel-providers
python3 sculta-bench/runners/gate1_agent_panel.py judge \
  --manifest "${MANIFEST}" --task ${TASKS} ${JUDGE_FLAGS} --parallel-judges
rc=0
python3 sculta-bench/runners/gate1_agent_panel.py score \
  --manifest "${MANIFEST}" \
  --systems-report sculta-bench/results/gate1_doc_20_report.json \
  --out "sculta-bench/results/gate1_panel_v1_5_4_s8_${TIER}_summary.json" || rc=$?
echo "score_exit=$rc"
[ "$rc" -eq 0 ] || [ "$rc" -eq 3 ]'
```

## 5. Recovery & Hygiene

- **Dry-run any wave first:** Append `--dry-run` to `run` (writes nothing to the manifest or disk) or `judge` (writes the `blind/` review-sheet package inside gitignored `runs/` without invoking judge models or mutating the manifest).
- **Transient provider failure:** Re-run the same wave with `--rerun-failed` to retry only errored entries without duplicating completed runs.
- **Blind judge errors (`errors > 0`):** Re-run `judge --task ... --parallel-judges` (already-recorded judgements are skipped unless `--force` is passed).
- **Git hygiene:** Keep `sculta-bench/runs/` and `sculta-bench/results/` untracked. After certification finishes, update `scripts/sync_site_data.py` if needed, run `make sync-site`, and re-check `make check`.

## 6. Optional `full-20` Extension

Initialize with `--subset full-20` and run the remaining 12 tasks (`exec_02_quarterly_review`, `exec_03_arch_tradeoffs`, `exec_05_board_update`, `exec_06_roadmap_milestones`, `data_01_benchmark_2col`, `data_03_pricing_matrix`, `data_04_ab_experiment`, `brief_02_hardware_bom`, `brief_04_api_reference`, `brief_05_security_audit`, `poster_02_arch_cheatsheet`, `poster_03_kpi_dashboard`) in 4 waves of 3 tasks using the exact same `sculta-doc`-first → fail-fast gate → baselines → judge → score pattern.
