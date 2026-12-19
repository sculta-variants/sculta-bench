#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#cover-slide(kicker: "Overview", title: "Q4 Quarterly Business Review", subtitle: "Operational velocity, Net Retention, and Q1 execution readiness")

#slide(title: "Annual Recurring Revenue Growth", kicker: "Financials")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "Enterprise Cohort Momentum")[Net Revenue reached \$4.6M annualized run rate with 118% net dollar Retention across developer tool accounts.]
    ][
      #metric("$4.6M", label: "Ending ARR")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "success")[Zero Tier-1 churn during Q4 enterprise renewals.]
    ][
      #metric("118%", label: "Net Dollar Retention")
    ]
  ]
]

#slide(title: "Regional Pipeline & Tooling Throughput", kicker: "Velocity")[
  #cols(gutter: 18pt, widths: (58fr, 42fr))[
    #figure-ref("assets/metrics_bar.svg", caption: "Q4 Pipeline attainment by deployment tier")
  ][
    #card(title: "Qualified Pipeline Conversion", accent: "accent")[North America and EU Pipeline closed at 31% win rate after cutting agent doc verification latency.]
  ]
]

#slide(title: "Executive Priorities & Owners", kicker: "Q1 Outlook")[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ("Workstream", "Owner", "Target Date"),
      rows: (("Priorities: Stage 2 Router", "Core Systems", "2027-02-15"), ("Enterprise SSO Rollout", "Platform Eng", "2027-03-01"), ("ISO Readiness Audit", "Security Team", "2027-03-20")),
    )
    #callout(tone: "info")[Weekly Gate checkpoints track SLA compliance.]
  ]
]
]
