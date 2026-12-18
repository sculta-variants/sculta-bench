#import "@sculta/doc:0.1.0": *

#doc-setup(format: "deck-4x3", theme: "slate-light", min_font: 11pt)[
#slide(title: "4:3 Projector Characterization Bench", kicker: "Lab Briefing")[
  #stack(gap: 12pt)[
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #card(title: "Oscilloscope Capture Series")[Measured 4:3 aspect format slides ensure crisp rendering on legacy conference Projector hardware.]
    ][
      #metric("10k", label: "Sample Window")
    ]
    #cols(gutter: 18pt, widths: (55fr, 45fr))[
      #callout(tone: "info")[Verified 800x600pt layout geometry across both slides.]
    ][
      #metric("100%", label: "Calibration Pass")
    ]
  ]
]

#slide(title: "Thermal & Timing Calibration Log", kicker: "Bench Readings")[
  #stack(gap: 12pt)[
    #table-clean(
      headers: ("Channel", "Nominal", "Measured", "Status"),
      rows: (("Rail 3V3", "3.30 V", "3.31 V", "Pass"), ("Clock 48M", "48.0 MHz", "48.00 MHz", "Pass"), ("Thermal Idle", "35 C", "34.4 C", "Pass")),
    )
    #callout(tone: "success")[Calibration tolerances held within +-1% margin.]
  ]
]
]
