import json
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from oracles.pptx_oracle import EMU_PER_PT, grade_pptx

ORACLE_PATH = Path(__file__).resolve().parent.parent / "oracles" / "pptx_oracle.py"


def _write_test_pptx(
    path: Path,
    slides_xml: list[str],
    slide_w_pt: float = 960.0,
    slide_h_pt: float = 540.0,
) -> None:
    cx = int(slide_w_pt * EMU_PER_PT)
    cy = int(slide_h_pt * EMU_PER_PT)
    sld_ids = "\n".join(
        f'<p:sldId id="{256 + i}" r:id="rId{i + 1}"/>'
        for i in range(len(slides_xml))
    )
    pres_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
                xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
                xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:sldIdLst>{sld_ids}</p:sldIdLst>
  <p:sldSz cx="{cx}" cy="{cy}"/>
</p:presentation>"""

    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("ppt/presentation.xml", pres_xml)
        for idx, body in enumerate(slides_xml, start=1):
            slide_doc = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"
       xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"
       xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">
  <p:cSld>
    <p:spTree>
      <p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>
      <p:grpSpPr/>
      {body}
    </p:spTree>
  </p:cSld>
</p:sld>"""
            zf.writestr(f"ppt/slides/slide{idx}.xml", slide_doc)


def _sp_xml(
    shape_id: int,
    name: str,
    x_pt: float,
    y_pt: float,
    w_pt: float,
    h_pt: float,
    text: str,
    font_pt: float = 14.0,
    fg_hex: str = "0F172A",
    bg_hex: str | None = None,
) -> str:
    x = int(x_pt * EMU_PER_PT)
    y = int(y_pt * EMU_PER_PT)
    cx = int(w_pt * EMU_PER_PT)
    cy = int(h_pt * EMU_PER_PT)
    sz = int(font_pt * 100)
    fill_xml = (
        f'<a:solidFill><a:srgbClr val="{bg_hex}"/></a:solidFill>'
        if bg_hex
        else "<a:noFill/>"
    )
    return f"""<p:sp>
  <p:nvSpPr><p:cNvPr id="{shape_id}" name="{name}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>
  <p:spPr>
    <a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/></a:xfrm>
    {fill_xml}
  </p:spPr>
  <p:txBody>
    <a:bodyPr wrap="square"/>
    <a:p><a:r>
      <a:rPr sz="{sz}"><a:solidFill><a:srgbClr val="{fg_hex}"/></a:solidFill></a:rPr>
      <a:t>{text}</a:t>
    </a:r></a:p>
  </p:txBody>
</p:sp>"""


class PptxOracleTests(unittest.TestCase):
    def test_clean_pptx_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "clean.pptx"
            slide = (
                _sp_xml(2, "Title", 36, 36, 888, 54, "Latency Overview", 24.0, "0F172A")
                + _sp_xml(
                    3,
                    "Body",
                    36,
                    110,
                    400,
                    180,
                    "Sub-30ms Typst compile and deterministic verification.",
                    13.0,
                    "0F172A",
                    "FFFFFF",
                )
            )
            _write_test_pptx(p, [slide])
            verdict = grade_pptx(p, min_pages=1, required_terms=["Latency", "Typst"], min_font_pt=11.0)
            self.assertTrue(verdict["ok"], verdict)
            self.assertEqual(verdict["pages"], 1)

    def test_catches_trim_overflow_wrap_overflow_collision_contrast_and_terms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "broken.pptx"
            long_body = " ".join(["Overflowing wrapped text block"] * 18)
            slide = (
                _sp_xml(2, "TrimSpill", 850, 40, 200, 50, "Off page", 14.0, "0F172A")
                + _sp_xml(3, "SmallCard", 40, 120, 180, 40, long_body, 14.0, "0F172A", "FFFFFF")
                + _sp_xml(4, "CollidingBox", 100, 130, 180, 60, "Overlap", 14.0, "0F172A", "FFFFFF")
                + _sp_xml(5, "LowContrast", 40, 260, 260, 50, "Faint", 12.0, "D1D5DB", "FFFFFF")
                + _sp_xml(6, "TinyText", 40, 340, 200, 40, "Tiny", 6.0, "0F172A", "FFFFFF")
            )
            _write_test_pptx(p, [slide])
            verdict = grade_pptx(p, min_pages=2, required_terms=["MissingTerm"], min_font_pt=11.0)
            self.assertFalse(verdict["ok"])
            codes = {err["code"] for err in verdict["errors"]}
            self.assertTrue(
                {"OVERFLOW", "COLLISION", "CONTRAST", "FONT_SIZE_FLOOR", "MIN_PAGES", "MISSING_TERM"}.issubset(
                    codes
                ),
                codes,
            )

    def test_missing_pptx_exits_2(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ORACLE_PATH), "/nonexistent/missing.pptx"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stderr)
        self.assertFalse(payload["ok"])


if __name__ == "__main__":
    unittest.main()
