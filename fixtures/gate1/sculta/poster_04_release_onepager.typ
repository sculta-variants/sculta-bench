#import "@sculta/doc:0.1.0": *

#doc-setup(format: "a4", theme: "slate-light", min_font: 9pt, version: "1.0.0", status: "final", date: "2026-12-17")[
#stack(gap: 12pt)[
  #text(size: 18pt, weight: "bold")[Sculta-Doc Release Attestation v1.0.0]
  #callout(tone: "success")[Finalized milestone 1.0.0 pinned to immutable UTC date 2026-12-17.]
  #comparison(left-title: "Source & Assets", right-title: "Lockfile Determinism")[
    Primary `.typ` specifications and local figures are hashed into `.sculta-lock.json` on finalization.
  ][
    Rebuilding locked Release 1.0.0 produces bit-identical PDF, SVG, and PNG deliverables regardless of host clock.
  ]
  #table-clean(
    headers: ("Artifact", "Contract", "State"),
    rows: (
      ("Release Binary", "45 MB stripped static fonts", "Verified"),
      ("Attestation Lock", "version=1.0.0 date=2026-12-17", "Locked"),
      ("External Oracle", "Poppler bbox + raster contrast", "Passing"),
    ),
  )
]
]
