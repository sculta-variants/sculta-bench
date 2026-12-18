#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-light", min_font: 11pt)[
#slide(title: "Product Tier & Feature Matrix", kicker: "Packaging")[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ("Capability", "Open Core", "Team", "Enterprise"),
      rows: (("License Term", "AGPL-3.0", "Commercial", "Custom SLA"), ("CoW Snapshots", "Included", "Included", "Audit Log"), ("OFL Font Bundle", "Included", "Custom Fonts", "Air-Gapped"), ("Support Target", "Community", "Next Day", "99.9% SLA")),
    )
    #callout(tone: "info")[Every Open Core crate compiles offline with zero telemetry.]
  ]
]

#slide(title: "Deployment Model Comparison", kicker: "Procurement")[
  #comparison(left-title: "Self-Hosted Open CLI", right-title: "Enterprise Dedicated Runner")[
    Run sculta-doc directly inside CI or developer Nix shells under AGPL-3.0.
  ][
    Hardware-signed lockfiles, compliance retention, and 99.9% contractual SLA.
  ]
]
]
