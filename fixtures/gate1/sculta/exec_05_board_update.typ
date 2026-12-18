#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#slide(title: "Board Financial Health", kicker: "Treasury")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "Disciplined Capital Efficiency")[Monthly net Burn holds at \$62k while gross software Margin improved to 84% after inference caching.]
    ][
      #metric("$62k", label: "Monthly Net Burn")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "success")[Stage gates protect capital until empirical pass rates hold.]
    ][
      #metric("84%", label: "Gross Margin")
    ]
  ]
]

#slide(title: "Enterprise Onboarding Funnel", kicker: "Growth")[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ("Cohort Stage", "Median Time", "Pass Rate"),
      rows: (("Onboarding Setup", "12 min", "98%"), ("First Clean Deck", "4 turns", "96%"), ("Production Lock", "1 day", "100%")),
    )
    #callout(tone: "info")[Automated migration skill accelerates legacy PPTX transition.]
  ]
]

#slide(title: "Engineering Staffing Plan", kicker: "People")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "Focused Senior Hiring")[Q1 Staffing adds two systems engineers for Stage 2 constraint solver and orthogonal routing.]
    ][
      #metric("2 FTE", label: "Q1 Systems Hires")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "warn")[Maintain lean burn ahead of Series A validation.]
    ][
      #metric("6 FTE", label: "Total Core Team")
    ]
  ]
]
]
