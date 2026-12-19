# `sculta-bench`

Independent external oracle verifiers and funding-gate benchmark suites for the [Sculta Variants](https://github.com/sculta-variants/sculta-variants) suite.

## Structure

- `oracles/pdf_oracle.py` — Independent Poppler (`pdftotext -bbox-layout` + `pdftoppm -r 96`) PDF geometry and rendered WCAG contrast oracle checking `EMPTY_DOCUMENT`, `EMPTY_PAGE`, `MIN_PAGES`, `MISSING_TERM`, `OVERFLOW`, `COLLISION`, `FONT_SIZE_FLOOR`, and `CONTRAST` without trusting the producer's linter.
- `oracles/pptx_oracle.py` — Independent pure-Python OOXML `.pptx` parser verifying `EMPTY_DOCUMENT`, `MIN_PAGES`, `MISSING_TERM`, trimmed/wrapped `OVERFLOW`, `COLLISION`, `FONT_SIZE_FLOOR`, and `CONTRAST`.
- `suites/gate1_doc_smoke.json` — Starter 3-task Gate 1 smoke suite (`Sculta-Doc`).
- `suites/gate1_doc_20.json` — Full 20-task Stage 1 Gate 1 benchmark suite across 4 categories (6 Executive, 5 Data, 5 Briefs, 4 Posters).
- `fixtures/gate1/build_fixtures.py` — Deterministic generator producing matched `.typ`, HTML+CSS, `python-pptx` scripts, and shared cross-tool SVG/PNG/`.sculta-meta.json` assets.
- `runners/gate1_bench.py` — Comparative systems + external oracle benchmark harness (`Sculta-Doc` warm MCP & cold CLI vs. Headless Chrome HTML→PDF and `python-pptx`).
- `runners/gate1_agent_panel.py` — Resumable multi-provider live agent panel CLI (`init` / `run` / `judge` / `score`), defaulting to `stratified-8` (72 runs across 4 categories) and supporting `full-20` (180 runs) and `smoke-3` (27 runs).
- `runners/panel_providers.py` — Matched task prompt builder (zero oracle/fixture leakage), CLI runners/telemetry parsers (`claude`, `codex`, `agy`), and non-author cross-provider blind vision judge.
- `runners/panel_media.py` — Pure-Python PNG contact-sheet composer (`pdftoppm` / `soffice` / `qlmanage`) and anonymized A/B/C blind packaging (`blind_key.json` + `review_sheet.html`).
- `tests/` — Unit tests covering PDF/PPTX external oracles, 20-task fixture invariants, and the panel driver/scorer.
- `runs/` & `results/` *(gitignored)* — Ephemeral benchmark logs, `.pptx-venv`, panel runs, and JSON reports.

## Usage & Verification

```bash
nix develop --command python3 -m unittest discover -s tests -v
nix develop --command python3 oracles/pdf_oracle.py path/to/output.pdf
nix develop --command python3 oracles/pdf_oracle.py path/to/fixed-length-deck.pdf --expected-pages 3
nix develop --command python3 oracles/pptx_oracle.py path/to/output.pptx
nix develop --command python3 runners/gate1_bench.py --out results/gate1_doc_20_report.json

# Multi-provider live agent panel (default stratified-8 = 72 runs; use --subset full-20 for 180)
nix develop --command python3 runners/gate1_agent_panel.py init --subset stratified-8 --out runs/gate1_panel/manifest.json
nix develop --command python3 runners/gate1_agent_panel.py run --manifest runs/gate1_panel/manifest.json
nix develop --command python3 runners/gate1_agent_panel.py judge --manifest runs/gate1_panel/manifest.json --judge-mode cross-provider
nix develop --command python3 runners/gate1_agent_panel.py score --manifest runs/gate1_panel/manifest.json --systems-report results/gate1_doc_20_report.json --out results/gate1_panel_summary.json
```

## License

Licensed under [AGPL-3.0-only](./LICENSE).
