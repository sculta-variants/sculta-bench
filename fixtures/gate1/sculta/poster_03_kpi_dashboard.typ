#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-dark", min_font: 11pt)[
#slide(title: "Production Telemetry Wall", kicker: "Operations")[
  #stack(gap: 12pt)[
    #grid(columns: 3, gutter: 14pt)[#metric("99.98%", label: "Cluster Uptime")][#metric("18,400/s", label: "Peak Throughput")][#metric("12.4 ms", label: "Eval p50 Latency")]
    #table-clean(
      headers: ("Subsystem", "Latency p95", "Errors (24h)", "Status"),
      rows: (
        ("Typst Host", "24 ms", "0", "Nominal"),
        ("Frame Linter", "3 ms", "0", "Nominal"),
        ("Sidecar Emitter", "2 ms", "0", "Nominal"),
      ),
    )
    #callout(tone: "success")[Zero critical Errors reported across all regional workers.]
  ]
]
]
