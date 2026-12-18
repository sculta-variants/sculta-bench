#import "@sculta/doc:0.1.0": *

#doc-setup(format: "poster-a1", theme: "slate-light", min_font: 14pt)[
#stack(gap: 24pt)[
  #card(density: "normal")[
    #text(size: 36pt, weight: "bold")[Closed-World Frame-Tree Verification for Agent Synthesis]
    #v(8pt)
    #text(size: 18pt)[Research Poster (A1 Sheet) — Deterministic Typst Compilation + External Oracle Proof]
  ]
  #cols(gutter: 28pt, widths: (32fr, 34fr, 34fr))[
    #stack(gap: 20pt)[
      #card(title: "1. Abstract")[
        #text(size: 16pt)[Large language models burn tokens fixing layout collisions via visual retry loops. Embedding pure-Rust Typst exposes exact resolved frame coordinates in under 15 ms, catching overflow, overlaps, and contrast flaws before PNG proof export.]
      ]
      #metric("50x+", label: "Compile + proof speedup vs Chromium")
      #callout(tone: "info")[#text(size: 16pt)[Every exported PDF, SVG, and PNG passes an independent Poppler oracle check.]]
    ]
  ][
    #stack(gap: 20pt)[
      #card(title: "2. Methodology")[
        #text(size: 16pt)[Seven deterministic checks flatten transforms and paint z-order across semantic containers without ML heuristics.]
      ]
      #figure-ref("assets/latency_chart.svg", width: 460pt, caption: "Latency comparison (lower is better)")
      #figure-ref("assets/arch_pipeline.svg", width: 460pt, caption: "Closed-world host and linter architecture")
    ]
  ][
    #stack(gap: 20pt)[
      #card(title: "3. Conclusion & Results")[
        #text(size: 16pt)[Conclusion: Frame-level verification achieves 100% independent oracle pass rates on Stage 1 benchmarks with deterministic lockfile builds.]
      ]
      #table-clean(
        headers: ("Suite Tier", "Median Latency", "Oracle Pass"),
        rows: (
          ("Executive Decks", "14 ms", "100%"),
          ("Data & SVG Reports", "18 ms", "100%"),
          ("Briefs & A1 Posters", "21 ms", "100%"),
        ),
      )
      #callout(tone: "success")[#text(size: 16pt)[A1 poster typography enforced cleanly above 14pt legibility floor.]]
    ]
  ]
]
]
