#import "@sculta/doc:0.1.0": *

#doc-setup(format: "a4", theme: "slate-light", min_font: 9pt)[
#text(size: 18pt, weight: "bold")[INC-2026-114: Font Substitution Incident Postmortem]
#v(6pt)
#text(size: 10.5pt)[Blameless Incident review examining a 14-minute CI PDF rendering drift caused by host font fallback before bundled OFL weights shipped.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "Root Cause")[Root Cause traced to an ephemeral Linux runner lacking IBM Plex Sans, silently substituting a wider fallback metric.]][#card(title: "Customer Impact")[Three internal staging PDFs triggered warning-level line wrapping drift prior to automated oracle catch.]]
#v(10pt)
#table-clean(headers: ("UTC Time", "Event", "Detector"), rows: (("14:02", "Timeline: CI worker rotated", "Infra Monitor"), ("14:07", "Oracle flagged font metric shift", "Poppler Oracle"), ("14:16", "Bundled OFL font patch merged", "Release Gate")))
#v(10pt)
#callout(tone: "danger")[Host-installed fonts must never serve as silent build dependencies.]
#pagebreak()
#text(size: 18pt, weight: "bold")[Remediation Actions & Verification Follow-Up]
#v(6pt)
#text(size: 10.5pt)[Permanent Remediation eliminates external font lookup in closed-world mode and enforces release lockfile hashes.]
#v(10pt)
#cols(gutter: 14pt)[#card(title: "Closed-World Hardening")[Embedded all 13 static OFL-1.1 faces directly in binary via include\_bytes!.]][#card(title: "Oracle CI Gate")[Added independent Poppler bbox and pixel contrast checks to pull-request CI.]]
#v(10pt)
#table-clean(headers: ("ID", "Action Item", "Status"), rows: (("ACT-1", "Vendor static OFL font set", "Complete"), ("ACT-2", "Add .sculta-lock.json drift guard", "Complete"), ("ACT-3", "Enforce Gate 1 oracle checks", "Complete")))
#v(10pt)
#callout(tone: "success")[Zero font substitution variance observed across macOS and Linux builds.]]
