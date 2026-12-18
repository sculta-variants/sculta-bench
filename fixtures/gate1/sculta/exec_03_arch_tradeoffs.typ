#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#slide(title: "Embedded Pure-Rust Compiler vs Browser DOM", kicker: "Runtime Tradeoff")[
  #comparison(left-title: "Chromium Engine", right-title: "Embedded Typst")[
    Heavy multi-process IPC, \>200 MB Memory per render, host font drift, and async layout jitter.
  ][
    Single binary, deterministic bundled fonts, direct Frame geometry, and instant CoW Rollback.
  ]
]

#slide(title: "System Architecture Evaluation", kicker: "Matrix")[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ("Axis", "Chrome DOM", "Sculta-Doc"),
      rows: (("Memory RSS", "> 200 MB", "< 55 MB"), ("Determinism", "Host-dependent", "Bit-exact Lockfile"), ("Isolation", "IPC Subprocesses", "Canonical Root Jail")),
    )
    #callout(tone: "info")[No network access permitted during compilation.]
  ]
]

#slide(title: "Approved Architecture Constraints", kicker: "Decision")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "Contract Guarantees")[All edits pass deterministic overflow, collision, contrast, and asset Isolation checks prior to disk flush.]
    ][
      #metric("0/1/2/3", label: "Standard exit codes")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "success")[Transactional Rollback eliminates corrupted intermediate states.]
    ][
      #metric("< 600", label: "MCP schema tokens")
    ]
  ]
]
]
