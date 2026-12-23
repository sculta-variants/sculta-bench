# `sculta-bench`

Independent external oracle verifiers and funding-gate benchmark suites for the [Sculta Variants](https://github.com/sculta-variants/sculta-variants) suite.

## Structure

- `oracles/pdf_oracle.py` — Independent Poppler (`pdftotext -bbox-layout` + `pdftoppm -r 96`) PDF geometry and rendered WCAG contrast oracle checking `EMPTY_DOCUMENT`, `EMPTY_PAGE`, `MIN_PAGES`, `MISSING_TERM`, `OVERFLOW`, `COLLISION`, `FONT_SIZE_FLOOR`, and `CONTRAST` without trusting the producer's linter.
- `oracles/pptx_oracle.py` — Independent pure-Python OOXML `.pptx` parser verifying `EMPTY_DOCUMENT`, `MIN_PAGES`, `MISSING_TERM`, trimmed/wrapped `OVERFLOW`, `COLLISION`, `FONT_SIZE_FLOOR`, and `CONTRAST`.
- `oracles/svg_oracle.py` — Independent `usvg`/`resvg` SVG geometry, pixel contrast, crossing budget, and `plan` egress BFS oracle across all 5 `Sculta-2D` domain packs (uses bundled OFL fonts in `fonts/` alongside system fonts; zero `data-sculta-*` shortcuts).
- `oracles/dxf_oracle.py` — Independent stock `ezdxf` R2010+ DXF oracle verifying audit cleanliness (initial + roundtrip), `$INSUNITS`, `$EXTMIN`/`$EXTMAX`, closed contours, dimension blocks/measurements, and visible terms.
- `suites/gate1_doc_smoke.json` — Starter 3-task Gate 1 smoke suite (`Sculta-Doc`).
- `suites/gate1_doc_20.json` — Full 20-task Stage 1 Gate 1 benchmark suite across 4 categories (6 Executive, 5 Data, 5 Briefs, 4 Posters).
- `suites/gate2_2d_smoke.json` — Starter 5-task Gate 2 smoke suite (1 per pack).
- `suites/gate2_2d_25.json` — Full 25-task Stage 2 Gate 2 benchmark suite across 5 packs (6 `figure`, 6 `arch`, 5 `plan`, 4 `cad2d`, 4 `wire`).
- `fixtures/gate1/build_fixtures.py` — Deterministic generator producing matched `.typ`, HTML+CSS, `python-pptx` scripts, and shared cross-tool SVG/PNG/`.sculta-meta.json` assets.
- `fixtures/gate2/` — Deterministic 25-task Gate 2 fixtures (`.pipe`, raw SVG, `d2`, `dot`, `ezdxf`, and `cad_03` orthographic projection assets).
- `runners/gate1_bench.py` — Comparative systems + external oracle benchmark harness (`Sculta-Doc` warm MCP & cold CLI vs. Headless Chrome HTML→PDF and `python-pptx`).
- `runners/gate1_agent_panel.py` — Resumable multi-provider live agent panel CLI (`init` / `run` / `judge` / `score`), defaulting to `stratified-8` (72 runs across 4 categories) and supporting `full-20` (180 runs) and `smoke-3` (27 runs).
- `runners/gate2_bench.py` — Gate 2 comparative systems benchmark harness (`Sculta-2D` warm MCP & cold CLI vs. `raw-svg`, `d2`, `dot`, and `python-ezdxf`).
- `runners/gate2_agent_panel.py` — Resumable multi-provider Gate 2 live agent panel CLI (`init` / `run` / `reparse` / `judge` / `score`), supporting `smoke-5` (39 runs), `stratified-10` (78 runs), and `full-25` (198 runs) with scrubbed blind packaging and non-author judge caching.
- `runners/panel_providers.py` — Matched task prompt builder (zero oracle/fixture leakage), CLI runners/telemetry parsers (`claude`, `codex`, `agy`), and non-author cross-provider blind vision judge.
- `runners/panel_media.py` — Pure-Python PNG contact-sheet composer (`pdftoppm` / `soffice` / `qlmanage`) and anonymized A/B/C blind packaging (`blind_key.json` + `review_sheet.html`).
- `GATE2_CERTIFICATION.md` — Quota-gated runbook for deferred Gate 2 live multi-provider agent certification (`smoke-5` / `stratified-10` / `full-25`).
- `tests/` — 220 unit tests covering PDF/PPTX/SVG/DXF external oracles, Gate 1 & Gate 2 fixture invariants, and Gate 1 & Gate 2 panel drivers/scorers (0 skips).
- `runs/` & `results/` *(gitignored)* — Ephemeral benchmark logs, `.pptx-venv`, panel runs, and JSON reports.

## Usage & Verification

```bash
nix develop --no-write-lock-file --command python3 -m unittest discover -s tests -v
nix develop --no-write-lock-file --command python3 oracles/pdf_oracle.py path/to/output.pdf
nix develop --no-write-lock-file --command python3 oracles/pdf_oracle.py path/to/fixed-length-deck.pdf --expected-pages 3
nix develop --no-write-lock-file --command python3 oracles/pptx_oracle.py path/to/output.pptx
nix develop --no-write-lock-file --command python3 oracles/svg_oracle.py path/to/output.svg --pack figure
nix develop --no-write-lock-file --command python3 oracles/dxf_oracle.py path/to/output.dxf
nix develop --no-write-lock-file --command python3 runners/gate1_bench.py --out results/gate1_doc_20_report.json
nix develop --no-write-lock-file --command python3 runners/gate2_bench.py --out results/gate2_2d_25_report.json

# Gate 1 multi-provider live agent panel (default stratified-8 = 72 runs; use --subset full-20 for 180)
nix develop --no-write-lock-file --command python3 runners/gate1_agent_panel.py init --subset stratified-8 --out runs/gate1_panel/manifest.json
nix develop --no-write-lock-file --command python3 runners/gate1_agent_panel.py run --manifest runs/gate1_panel/manifest.json
nix develop --no-write-lock-file --command python3 runners/gate1_agent_panel.py judge --manifest runs/gate1_panel/manifest.json --judge-mode cross-provider
nix develop --no-write-lock-file --command python3 runners/gate1_agent_panel.py score --manifest runs/gate1_panel/manifest.json --systems-report results/gate1_doc_20_report.json --out results/gate1_panel_summary.json

# Gate 2 multi-provider live agent panel (quota-gated; see GATE2_CERTIFICATION.md)
nix develop --no-write-lock-file --command python3 runners/gate2_agent_panel.py init --subset smoke-5 --tier fast --out-dir runs/gate2_panel_smoke5_fast
nix develop --no-write-lock-file --command python3 runners/gate2_agent_panel.py run --manifest runs/gate2_panel_smoke5_fast/manifest.json --dry-run
nix develop --no-write-lock-file --command python3 runners/gate2_agent_panel.py judge --manifest runs/gate2_panel_smoke5_fast/manifest.json --judge-mode export-only --dry-run
nix develop --no-write-lock-file --command python3 runners/gate2_agent_panel.py score --manifest runs/gate2_panel_smoke5_fast/manifest.json --systems-report results/gate2_2d_25_report.json --out results/gate2_panel_smoke5_fast_summary.json
```

## License

Licensed under [AGPL-3.0-only](./LICENSE).
