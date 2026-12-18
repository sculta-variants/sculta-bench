#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#slide(title: "Funding-Gated Three-Stage Horizon", kicker: "Roadmap")[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ("Stage", "Primary Crate", "Exit Gate"),
      rows: (("Stage 1", "sculta-doc + sculta-core", "20-Task Poppler Oracle"), ("Stage 2", "sculta-2d orthogonal Routing", "25-Task SVG Oracle"), ("Stage 3", "EDA / Motion / Viz / Audio", "Domain CLI Verification")),
    )
    #callout(tone: "info")[Every Stage proves independent verification before expansion.]
  ]
]

#slide(title: "Cross-Tool Sidecar Contract", kicker: "Interoperability")[
  #comparison(left-title: "Upstream Producers", right-title: "Downstream Consumer")[
    Sculta-2D and Sculta-Viz emit SVG graphs paired with .sculta-meta.json Sidecar bounds and palettes.
  ][
    Sculta-Doc verifies Sidecar aspect ratios, DPI floors, and light/dark theme coherence automatically.
  ]
]

#slide(title: "Independent Oracle Verification Discipline", kicker: "Governance")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "Zero Self-Grading")[No tool grades its own benchmarks; external Poppler, OOXML, SVG, and KiCad Oracle passes enforce truth.]
    ][
      #metric("7 Checks", label: "Zero-ML Doc Lints")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "success")[Gate 1 benchmark harness locks reproducible scorecards.]
    ][
      #metric("100%", label: "Oracle separation")
    ]
  ]
]
]
