#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#slide(title: "A/B Harness Arms & Hypothesis", kicker: "Experiment Setup")[
  #comparison(left-title: "Control Arm", right-title: "Treatment Arm")[
    Control LLM generates raw HTML + CSS without structural pre-check and fixes errors via screenshots.
  ][
    Treatment LLM runs strict CoW eval with Frame-tree line attribution before raster proof.
  ]
]

#slide(title: "Measured Defect Rate Delta", kicker: "Readout")[
  #cols(gutter: 18pt, widths: (58fr, 42fr))[
    #figure-ref("assets/metrics_bar.svg", caption: "Treatment vs Control completion quality comparison")
  ][
    #card(title: "Statistically Clean Improvement", accent: "accent")[Oracle Defect rate dropped from 24% to 0% with a -68% completion-token Delta across 20 tasks.]
  ]
]
]
