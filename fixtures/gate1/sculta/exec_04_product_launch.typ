#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-16x9", theme: "slate-dark", min_font: 11pt)[
#cover-slide(kicker: "Overview", title: "Sculta-Doc v1.0 Launch", subtitle: "Sub-30 ms deterministic deck synthesis for AI agents (Available now under AGPL-3.0)")

#slide(title: "Engineered for Agent Reliability", kicker: "Highlights")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "Dark Mode Native Tokens")[Built-in slate Dark theme verifies 4.5:1 WCAG contrast on every text span before final export.]
    ][
      #metric("14 ms", label: "Warm eval p50 Latency")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "info")[Launch builds bundle IBM Plex Sans, Serif, and JetBrains Mono.]
    ][
      #metric("100%", label: "OFL bundled fonts")
    ]
  ]
]

#slide(title: "From Broken Drafts to Verified Decks", kicker: "Developer Workflow")[
  #comparison(left-title: "Manual Visual Fixes", right-title: "Line-Pinned Diagnostics")[
    Repeated screenshots just to notice clipped labels or unreadable footnotes.
  ][
    Exact line numbers and container IDs pinpointed immediately in \<5 ms.
  ]
]

#slide(title: "Package & CLI Availability", kicker: "Release")[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ("Channel", "Artifact", "Status"),
      rows: (("GitHub Release", "sculta-doc binary", "Available"), ("Nix Flake", "x86_64 + arm64 devShell", "Available"), ("MCP Stdio", "eval / inspect / tx / export", "Ready")),
    )
    #callout(tone: "success")[Run sculta-doc mcp --root workspace to integrate.]
  ]
]
]
