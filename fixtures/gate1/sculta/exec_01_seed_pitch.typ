#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#cover-slide(kicker: "Overview", title: "Sculta Synthesis Suite", subtitle: "Closed-world deterministic authoring for autonomous coding agents")

#slide(title: "Why Agent Documents Fail Today", kicker: "Problem")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "Open-World Coordinator Tax")[Coding agents waste 10+ turns and thousands of tokens guessing slide bounds in python-pptx and spawning heavy browser instances per edit.]
    ][
      #metric("22%", label: "Overflow defect rate")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "warn")[Blind layout loops drive silent clipping and broken contrast.]
    ][
      #metric("1.6s", label: "Chrome cold-start cost")
    ]
  ]
]

#slide(title: "Deterministic Typst Frame Linter", kicker: "Solution")[
  #cols(gutter: 18pt, widths: (58fr, 42fr))[
    #figure-ref("assets/arch_pipeline.svg", caption: "Closed-world Typst host and Frame-tree check flow")
  ][
    #card(title: "Zero-ML Geometric Inspection", accent: "accent")[Compiles native Typst ASTs in memory and inspects resolved axis-aligned boxes before pixel rasterization.]
  ]
]

#slide(title: "Gate 1 Benchmarks & KPIs", kicker: "Traction")[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ("Benchmark Metric", "Legacy Baseline", "Sculta-Doc"),
      rows: (("Warm compile + proof", "780 ms", "< 15 ms"), ("Structural oracle pass", "72%", "100%"), ("MCP tool schema footprint", "3,200 tok", "591 tok")),
    )
    #callout(tone: "success")[Gate 1 establishes \>50x latency advantage over headless Chrome.]
  ]
]

#slide(title: "Closed-World Protocol vs Ad-Hoc Scripts", kicker: "Moat")[
  #comparison(left-title: "Ad-Hoc Generators", right-title: "Sculta Protocol")[
    No atomic rollback, host-dependent system fonts, and unverified CSS/OpenXML box wrapping.
  ][
    4-tool MCP schema, CoW rollback on exit code 3, bundled OFL fonts, and .sculta-lock.json guarantees.
  ]
]

#slide(title: "Seed Milestone & Gate 2 Unlock", kicker: "Ask")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "18-Month Execution Plan")[Stage 1 ships Sculta-Core and Sculta-Doc with 24 months of Runway to complete Stage 2 Sculta-2D vector routing.]
    ][
      #metric("$1.8M", label: "Seed Round")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "info")[Next funding Gate unlocks orthogonal routing and PCB keepouts.]
    ][
      #metric("24 mo", label: "Target Runway")
    ]
  ]
]
]
