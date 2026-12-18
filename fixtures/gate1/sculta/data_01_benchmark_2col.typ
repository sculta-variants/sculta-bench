#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#slide(title: "Gate 1 Latency, Memory & Token Comparison", kicker: "Benchmarks")[
  #cols(gutter: 18pt, widths: (58fr, 42fr))[
    #stack(gap: 12pt)[
      #table-clean(headers: ("Metric", "Chrome PDF", "Sculta-Doc"), rows: (("Warm Eval Latency", "850 ms", "14 ms"), ("Peak RSS Footprint", "220 MB", "42 MB"), ("Schema Tokens", "3,200+", "591")))
      #callout(tone: "info")[Verified externally with Poppler Oracle.]
    ]
  ][
    #stack(gap: 28pt)[
      #metric("60x", label: "Measured Speedup")
      #metric("5.2x", label: "Lower RSS")
    ]
  ]
]
]
