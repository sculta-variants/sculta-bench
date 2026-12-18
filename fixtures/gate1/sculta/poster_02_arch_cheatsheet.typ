#import "@sculta/doc:0.1.0": *

#doc-setup(format: "letter", theme: "slate-light", min_font: 9pt)[
#stack(gap: 10pt)[
  #text(size: 18pt, weight: "bold")[Sculta-Doc Developer Cheatsheet]
  #cols(gutter: 14pt, widths: (52fr, 48fr))[
    #stack(gap: 10pt)[
      #card(title: "Core Primitives")[
        Configure pages via `doc-setup(format, theme, min_font, version, status, date)`. Supports `slate-light` and `slate-dark` palettes cleanly.
      ]
      #table-clean(
        headers: ("Primitive", "Role"),
        rows: (
          ("slide / section-page", "16:9 / 4:3 frames"),
          ("cols / grid / stack", "Multi-column / row flow"),
          ("figure-ref", "Sidecar-verified assets"),
        ),
      )
    ]
  ][
    #stack(gap: 10pt)[
      #figure-ref("assets/arch_pipeline.svg", width: 250pt, caption: "Architecture overview via #figure-ref")
      #callout(tone: "info")[Verify all outputs cleanly with `sculta-doc eval` before export.]
    ]
  ]
]
]
