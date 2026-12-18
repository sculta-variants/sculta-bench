#import "@sculta/doc:0.1.0": *

#doc-setup(format: "letter", theme: "slate-light", min_font: 9pt)[
#text(size: 18pt, weight: "bold")[Sculta-Doc CLI & MCP API Reference]
#v(6pt)
#text(size: 10.5pt)[Concise CLI and JSON-RPC MCP reference; inline examples render using bundled JetBrains Mono monospace.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "MCP Server Startup")[Launch `sculta-doc mcp --root ./workspace` so local `.typ` includes and `#figure-ref` assets resolve inside a canonical root jail.]][#card(title: "Snapshots & Lock")[Call `tx(action="checkpoint")` before major edits and `tx(action="finalize")` once `#doc-setup` sets `status: "final"`.]]
#v(10pt)
#table-clean(headers: ("Subcommand", "Key Flags", "Notes"), rows: (("eval", "--root, --date, --out", "Runs CoW compile + lints"), ("inspect", "--lint, --page, --topic", "Metrics, sidecars, docs"), ("export", "--out, --pages, --size", "PDF, SVG, PNG + sidecar"), ("finalize", "--version, --date, --lock", "Pins final lockfile")))
#v(10pt)
#callout(tone: "info")[All subcommands return deterministic exit codes 0, 1, 2, or 3.]
#pagebreak()
#text(size: 18pt, weight: "bold")[Semantic Stdlib Primitives & Lint Codes]
#v(6pt)
#text(size: 10.5pt)[Every primitive emits structured metadata consumed by the Frame-tree walker.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "Layout Primitives")[Use `#slide`, `#section-page`, `#cols`, `#grid`, `#stack`, `#card`, `#metric`, `#callout`, `#comparison`, `#table-clean`, and `#figure-ref`.]][#card(title: "Contrast & Overlays")[Text above gradients, images, or partial shapes triggers lazy background raster sampling at 10th-percentile contrast.]]
#v(10pt)
#table-clean(headers: ("Diagnostic Code", "Default Severity", "Trigger"), rows: (("OVERFLOW", "Error", "> 0.5pt bounds spill"), ("COLLISION", "Error", "> 1.0pt^2 sibling overlap"), ("CONTRAST", "Error", "< 4.5:1 normal / 3.0:1 large"), ("REPRODUCIBILITY", "Error", "Unbumped final edit")))
#v(10pt)
#callout(tone: "success")[Query inspect(topic="lints") anytime for machine-readable rule floors.]]
