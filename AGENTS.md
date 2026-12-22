# `sculta-bench` Repository Instructions

Reproducible benchmark harness and independent external oracles (`AGPL-3.0-only`).

## Invariants

- **No Self-Grading:** Oracles (`oracles/pdf_oracle.py`, `oracles/pptx_oracle.py`, `oracles/svg_oracle.py`, `oracles/dxf_oracle.py`) parse final exported artifacts using external tools (`poppler` `pdftotext` + `pdftoppm`, OOXML ZIP/XML parsing, `usvg`, `resvg`, stock `ezdxf`, `kicad-cli`), never the candidate tool's internal linter or `data-sculta-*` shortcuts.
- **Deterministic Fixtures & Matched Baselines:** Gate 1 fixtures live under `fixtures/gate1/` for `suites/gate1_doc_20.json` and `suites/gate1_doc_smoke.json`; Gate 2 fixtures live under `fixtures/gate2/` for `suites/gate2_2d_25.json` and `suites/gate2_2d_smoke.json`.
- **Comparative & Panel Runners:** Gate 1 uses `runners/gate1_bench.py` and `runners/gate1_agent_panel.py` (`BATCHED_CERTIFICATION.md`); Gate 2 uses `runners/gate2_bench.py` and `runners/gate2_agent_panel.py` (`GATE2_CERTIFICATION.md`). Both panel drivers share `runners/panel_providers.py` and `runners/panel_media.py` for telemetry parsing, contact-sheet composition, isolated sandboxes, and non-author cross-provider blind judging.
- **Keep Outputs Untracked:** Ephemeral outputs go only under `runs/` or `results/` (gitignored).
- **Standardized Oracle Exit Codes:** `0` = clean, `2` = CLI/IO error, `3` = structural failure.

## Verification Gate

```bash
nix develop --no-write-lock-file --command python3 -m unittest discover -s tests -v
```

*(169 unit tests passing, 0 skips across Gate 1 & Gate 2 oracles, suites, and panel drivers.)*
