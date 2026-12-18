# `sculta-bench` Repository Instructions

Reproducible benchmark harness and independent external oracles (`AGPL-3.0-only`).

## Invariants

- **No Self-Grading:** Oracles parse final exported artifacts using external tools (`poppler` `pdftotext`, `usvg`, `kicad-cli`), never the candidate tool's internal linter.
- **Keep Outputs Untracked:** Ephemeral outputs go only under `runs/` or `results/` (gitignored).
- **Standardized Oracle Exit Codes:** `0` = clean, `2` = CLI/IO error, `3` = structural failure.

## Verification Gate

```bash
nix develop --command python3 -m unittest discover -s tests -v
```
