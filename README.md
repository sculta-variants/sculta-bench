# `sculta-bench`

Independent external oracle verifiers and funding-gate benchmark suites for the [Sculta Variants](https://github.com/sculta-variants/sculta-variants) suite.

## Structure

- `oracles/pdf_oracle.py` — Independent Poppler (`pdftotext -bbox-layout` + `pdftoppm -r 96`) PDF geometry and rendered WCAG contrast oracle checking `EMPTY_DOCUMENT`, `EMPTY_PAGE`, `MIN_PAGES`, `MISSING_TERM`, `OVERFLOW`, `COLLISION`, `FONT_SIZE_FLOOR`, and `CONTRAST` without trusting the producer's linter.
- `oracles/pptx_oracle.py` — Independent pure-Python OOXML `.pptx` parser verifying `EMPTY_DOCUMENT`, `MIN_PAGES`, `MISSING_TERM`, trimmed/wrapped `OVERFLOW`, `COLLISION`, `FONT_SIZE_FLOOR`, and `CONTRAST`.
- `suites/gate1_doc_smoke.json` — Starter 3-task Gate 1 smoke suite (`Sculta-Doc`).
- `suites/gate1_doc_20.json` — Full 20-task Stage 1 Gate 1 benchmark suite across 4 categories (6 Executive, 5 Data, 5 Briefs, 4 Posters).
- `fixtures/gate1/build_fixtures.py` — Deterministic generator producing matched `.typ`, HTML+CSS, `python-pptx` scripts, and shared cross-tool SVG/PNG/`.sculta-meta.json` assets.
- `runners/gate1_bench.py` — Comparative systems + external oracle benchmark harness (`Sculta-Doc` warm MCP & cold CLI vs. Headless Chrome HTML→PDF and `python-pptx`).
- `runners/gate1_agent_panel.py` — Multi-provider LLM transcript & blind visual rubric aggregator for Gate 1 Dimensions 3–7.
- `tests/` — Unit tests covering PDF/PPTX external oracles, 20-task fixture invariants, and panel scoring.
- `runs/` & `results/` *(gitignored)* — Ephemeral benchmark logs, `.pptx-venv`, and JSON reports.

## Usage & Verification

```bash
nix develop --command python3 -m unittest discover -s tests -v
nix develop --command python3 oracles/pdf_oracle.py path/to/output.pdf
nix develop --command python3 oracles/pptx_oracle.py path/to/output.pptx
nix develop --command python3 runners/gate1_bench.py --out results/gate1_doc_20_report.json
```

## License

Licensed under [AGPL-3.0-only](./LICENSE).
