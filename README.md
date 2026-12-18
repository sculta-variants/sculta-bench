# `sculta-bench`

Independent external oracle verifiers and funding-gate benchmark suites for the [Sculta Variants](https://github.com/sculta-variants/sculta-variants) suite.

## Structure

- `oracles/pdf_oracle.py` — Independent Poppler (`pdftotext -bbox-layout`) PDF geometry oracle checking `EMPTY_DOCUMENT`, `OVERFLOW`, and `COLLISION` without trusting the producer's linter.
- `suites/gate1_doc_smoke.json` — Starter 3-task Gate 1 smoke suite (`Sculta-Doc`).
- `tests/` — Unit tests for independent oracles.
- `runs/` & `results/` *(gitignored)* — Ephemeral benchmark logs and outputs.

## Usage & Verification

```bash
nix develop --command python3 -m unittest discover -s tests -v
nix develop --command python3 oracles/pdf_oracle.py path/to/output.pdf
```

## License

Licensed under [AGPL-3.0-only](./LICENSE).
