#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#slide(title: "Compile + Visual Proof Latency Chart", kicker: "Chart Analysis")[
  #cols(gutter: 18pt, widths: (58fr, 42fr))[
    #figure-ref("assets/latency_chart.svg", caption: "External SVG latency bar chart (p50 ms lower is better)")
  ][
    #card(title: "Sidecar Provenance Check", accent: "accent")[This Chart embeds a pre-exported SVG validated by its .sculta-meta.json Sidecar for 16:9 bounds and palette parity.]
  ]
]

#slide(title: "End-to-End Verification Diagram", kicker: "Pipeline")[
  #cols(gutter: 18pt, widths: (58fr, 42fr))[
    #figure-ref("assets/arch_pipeline.svg", caption: "External SVG system diagram from Sculta-2D")
  ][
    #card(title: "Bounded Memory Throughput", accent: "accent")[The architecture Diagram links Frame extraction directly to deterministic linting at high single-binary Throughput.]
  ]
]
]
