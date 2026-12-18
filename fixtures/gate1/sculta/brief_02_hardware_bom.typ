#import "@sculta/doc:0.1.0": *

#doc-setup(format: "letter", theme: "slate-light", min_font: 9pt)[
#text(size: 18pt, weight: "bold")[Hardware BOM & Mechanical Assembly Spec]
#v(6pt)
#text(size: 10.5pt)[Release Bill of Materials (BOM) for the REV-B sensor hub, paired with 6061-T6 CNC Enclosure tolerances and PCB USB port keepout rules.]
#v(10pt)
#cols(gutter: 14pt, widths: (42fr, 58fr))[#card(title: "Enclosure Tolerances")[External CNC Enclosure rails maintain +-0.10mm clearance around the primary USB Type-C receptacle cutout.]][#figure-ref("assets/arch_pipeline.svg", width: 250pt, caption: "Hardware assembly signal and mechanical Verification flow")]
#v(10pt)
#table-clean(headers: ("RefDes", "Part", "Qty", "Unit Cost"), rows: (("U1", "STM32U585RIT6 MCU", "1", "$4.85"), ("J1", "USB Type-C Receptacle", "1", "$0.92"), ("U2", "Buck Converter 3V3", "1", "$1.14")))
#v(10pt)
#callout(tone: "warn")[Verify 3D STEP keepouts before releasing CNC pocket toolpaths.]
#pagebreak()
#text(size: 18pt, weight: "bold")[Assembly Sequence & Fastener Torque]
#v(6pt)
#text(size: 10.5pt)[Follow calibrated driver steps during final Enclosure mate to preserve EMI gasket compression without PCB bow.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "Fastener Spec")[Apply 0.45 N\*m Torque across the four M2.5 stainless standoffs in cross-pattern order.]][#card(title: "Final Acceptance")[Verify USB enumeration and 500mA rail stability before applying serial number QR labels.]]
#v(10pt)
#table-clean(headers: ("Step", "Operation", "Fixture", "Spec"), rows: (("1", "Seat Thermal Pad", "Jig A", "2.0 W/mK"), ("2", "Mate Mainboard", "ESD Tray", "Align J1 flush"), ("3", "Drive M2.5 Screws", "Torque Driver", "0.45 N*m")))
#v(10pt)
#callout(tone: "success")[Lot traceability hashes archive cleanly with exported assembly PDFs.]]
