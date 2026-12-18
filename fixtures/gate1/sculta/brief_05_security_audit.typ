#import "@sculta/doc:0.1.0": *

#doc-setup(format: "a4", theme: "slate-light", min_font: 9pt)[
#text(size: 18pt, weight: "bold")[Security Audit: Closed-World Document Sandbox]
#v(6pt)
#text(size: 10.5pt)[Technical Security review of `ScultaWorld` file inclusion, path canonicalization, and zero-network closed-world guarantees.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "Path Traversal Defense")[All relative includes pass `VirtualPath` validation plus `fs::canonicalize` containment against `--root` to block `../` and symlink escapes.]][#card(title: "Network Package Lockout")[External `@preview/*` package resolution is compiled out; remote HTTP fetches fail immediately inside the Sandbox.]]
#v(10pt)
#table-clean(headers: ("Threat Vector", "Mitigation", "Verification"), rows: (("Relative ../ Traversal", "Canonical starts_with root", "Verified"), ("Symlink Escape", "Canonical target check", "Verified"), ("Remote Package Fetch", "World package allowlist", "Verified")))
#v(10pt)
#callout(tone: "info")[Only virtual `@sculta/doc:0.1.0` resolves from embedded package storage.]
#pagebreak()
#text(size: 18pt, weight: "bold")[Audit Controls & Memory Safety]
#v(6pt)
#text(size: 10.5pt)[Pure-Rust dependencies eliminate C FFI browser IPC surfaces while atomic CoW state guards partial mutations.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "No Shell Subprocess")[Document compilation runs strictly in-process without shell interpolation or headless browser daemons.]][#card(title: "Clippy Safety Profile")[Workspace lints forbid accidental `unwrap_used`, undocumented `unsafe`, and unhandled I/O errors.]]
#v(10pt)
#table-clean(headers: ("Control Domain", "Mechanism", "Audit State"), rows: (("Asset Containment", "--root / SCULTA_DOC_ROOT", "Verified"), ("Hash Provenance", "SHA-256 source + assets", "Verified"), ("Binary Footprint", "Static Typst host only", "Verified")))
#v(10pt)
#callout(tone: "success")[Zero critical or high Security findings remain open.]]
