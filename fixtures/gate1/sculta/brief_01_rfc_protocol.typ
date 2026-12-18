#import "@sculta/doc:0.1.0": *

#doc-setup(format: "letter", theme: "slate-light", min_font: 9pt)[
#text(size: 18pt, weight: "bold")[RFC-0001: Closed-World Synthesis Protocol]
#v(6pt)
#text(size: 10.5pt)[This technical RFC defines the shared 4-tool JSON-RPC interface (`eval`, `inspect`, `tx`, `export`) and deterministic CoW state engine enforced by sculta-core.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "Design Goal")[Eliminate multi-hundred-token tool schemas by capping the entire MCP surface below 1,000 schema tokens (`591` tokens in Sculta-Doc).]][#card(title: "Transaction Safety")[When `strict=true`, any Typst compile failure (exit `1`) or strict lint violation (exit `3`) triggers atomic state rollback.]]
#v(10pt)
#table-clean(headers: ("Exit Code", "Class", "CoW Effect"), rows: (("0", "Success / Warnings", "Commits new state"), ("1", "Eval / Syntax Failure", "Atomic rollback"), ("2", "CLI / I/O Error", "No state change"), ("3", "Strict Lint Error", "Atomic rollback")))
#v(10pt)
#callout(tone: "info")[Stdlib documentation stays out of tool schemas until inspect(topic=...) is queried.]
#pagebreak()
#text(size: 18pt, weight: "bold")[Section 2: Version Lock & Deterministic Provenance]
#v(6pt)
#text(size: 10.5pt)[Finalized builds bind `version`, UTC `date`, source SHA-256, and accessed asset hashes inside `.sculta-lock.json` so downstream rebuilds are bit-identical.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "Sidecar Emission")[Every artifact writes `<artifact>.sculta-meta.json` containing container bounds, theme palette tokens, and version state.]][#card(title: "Audit Guarantees")[Mutating an asset or `.typ` include without bumping the locked version raises a deterministic `REPRODUCIBILITY` failure.]]
#v(10pt)
#table-clean(headers: ("Tool", "Primary Input", "Side Effect"), rows: (("eval", "Typst source", "Compile, lint, optional export"), ("inspect", "page / target / topic", "Read-only telemetry query"), ("tx", "checkpoint / rollback / finalize", "Manage CoW snapshots or lock"), ("export", "paths / pages / size", "Emit PDF, SVG, PNG + meta")))
#v(10pt)
#callout(tone: "success")[Conformance verified across sculta-core and sculta-doc integration tests.]]
