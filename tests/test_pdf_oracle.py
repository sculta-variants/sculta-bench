import json
import struct
import subprocess
import sys
import zlib
from pathlib import Path
import unittest

from oracles.pdf_oracle import (
    RgbImage,
    WordBox,
    contrast_ratio,
    decode_png_rgb,
    grade_bbox_xml,
    grade_page_pixels,
)

ORACLE_PATH = Path(__file__).resolve().parent.parent / "oracles" / "pdf_oracle.py"


def _make_png(width: int, height: int, fill_fn) -> bytes:
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        for x in range(width):
            r, g, b = fill_fn(x, y)
            raw.extend((r, g, b))

    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


class PdfOracleTests(unittest.TestCase):
    def test_clean_layout_passes(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="960.0" height="540.0">
            <flow><block><line>
              <word xMin="36.0" yMin="40.0" xMax="120.0" yMax="52.0">Hello</word>
              <word xMin="125.0" yMin="40.0" xMax="210.0" yMax="52.0">World</word>
            </line></block></flow>
          </page></doc></body>
        </html>"""
        verdict = grade_bbox_xml(
            xml, min_pages=1, required_terms=["hello", "world"], min_font_pt=11.0
        )
        self.assertTrue(verdict["ok"])
        self.assertEqual(verdict["pages"], 1)
        self.assertEqual(verdict["word_count"], 2)
        self.assertEqual(verdict["errors"], [])

    def test_overflow_detected(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="500.0" height="300.0">
            <word xMin="450.0" yMin="40.0" xMax="512.0" yMax="60.0">Clipped</word>
          </page></doc></body>
        </html>"""
        verdict = grade_bbox_xml(xml)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["errors"][0]["code"], "OVERFLOW")
        self.assertAlmostEqual(verdict["errors"][0]["measured"], 12.0, places=2)

    def test_collision_detected(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="960.0" height="540.0">
            <word xMin="100.0" yMin="100.0" xMax="200.0" yMax="130.0">Alpha</word>
            <word xMin="150.0" yMin="110.0" xMax="240.0" yMax="140.0">Beta</word>
          </page></doc></body>
        </html>"""
        verdict = grade_bbox_xml(xml)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["errors"][0]["code"], "COLLISION")
        self.assertGreater(verdict["errors"][0]["measured"], 1.0)

    def test_vertical_leading_embox_kiss_not_flagged_as_collision(self) -> None:
        # Consecutive wrapped lines with <=15% vertical em-box touch should pass cleanly.
        xml_kiss = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="960.0" height="540.0">
            <word xMin="50.0" yMin="100.0" xMax="140.0" yMax="110.0">LineOne</word>
            <word xMin="50.0" yMin="109.5" xMax="140.0" yMax="119.5">LineTwo</word>
          </page></doc></body>
        </html>"""
        self.assertTrue(grade_bbox_xml(xml_kiss)["ok"])

        # Genuine >15% vertical collision is still flagged.
        xml_real = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="960.0" height="540.0">
            <word xMin="50.0" yMin="100.0" xMax="140.0" yMax="110.0">LineOne</word>
            <word xMin="50.0" yMin="106.0" xMax="140.0" yMax="116.0">LineTwo</word>
          </page></doc></body>
        </html>"""
        verdict_real = grade_bbox_xml(xml_real)
        self.assertFalse(verdict_real["ok"])
        self.assertEqual(verdict_real["errors"][0]["code"], "COLLISION")

    def test_empty_document_detected(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="960.0" height="540.0" /></doc></body>
        </html>"""
        verdict = grade_bbox_xml(xml)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["errors"][0]["code"], "EMPTY_DOCUMENT")

    def test_min_pages_missing_term_and_font_floor_detected(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="960.0" height="540.0">
            <flow><block><line>
              <word xMin="40.0" yMin="40.0" xMax="100.0" yMax="44.2">TinyText</word>
            </line></block></flow>
          </page></doc></body>
        </html>"""
        verdict = grade_bbox_xml(
            xml,
            min_pages=2,
            required_terms=["Budget"],
            min_font_pt=11.0,
        )
        self.assertFalse(verdict["ok"])
        codes = {err["code"] for err in verdict["errors"]}
        self.assertEqual(codes, {"MIN_PAGES", "MISSING_TERM", "FONT_SIZE_FLOOR"})

    def test_expected_pages_over_under_and_equal(self) -> None:
        page = """<page width="960.0" height="540.0">
          <word xMin="36.0" yMin="40.0" xMax="120.0" yMax="52.0">Hello</word>
        </page>"""
        xml = f"<doc>{page * 2}</doc>"
        default_verdict = grade_bbox_xml(xml)
        self.assertTrue(default_verdict["ok"])
        self.assertEqual(grade_bbox_xml(xml, 1, ["hello"], 11.0), default_verdict)
        self.assertEqual(grade_bbox_xml(xml, expected_pages=2), default_verdict)

        for expected_pages in (1, 3):
            with self.subTest(expected_pages=expected_pages):
                verdict = grade_bbox_xml(xml, min_pages=1, expected_pages=expected_pages)
                self.assertFalse(verdict["ok"])
                self.assertEqual(verdict["pages"], 2)
                self.assertEqual(len(verdict["errors"]), 1)
                error = verdict["errors"][0]
                self.assertEqual(error["code"], "PAGE_COUNT_MISMATCH")
                self.assertEqual(error["measured"], 2)
                self.assertEqual(error["limit"], expected_pages)

        verdict = grade_bbox_xml(xml, min_pages=3, expected_pages=2)
        self.assertEqual([error["code"] for error in verdict["errors"]], ["MIN_PAGES"])

    def test_pixel_contrast_verification_passes_high_contrast_and_catches_low(self) -> None:
        # High contrast: dark ink (15, 23, 42) inside word box on white page (248, 250, 252).
        high_png = _make_png(
            200,
            100,
            lambda x, y: (15, 23, 42) if (30 <= x <= 90 and 30 <= y <= 45) else (248, 250, 252),
        )
        high_img: RgbImage = decode_png_rgb(high_png)
        word = WordBox(page=1, text="ClearTitle", x0=30.0, y0=30.0, x1=90.0, y1=45.0)
        self.assertEqual(grade_page_pixels(high_img, 1, 200.0, 100.0, [word]), [])

        # Low contrast: pale gray ink (209, 213, 219) on white background (255, 255, 255).
        low_png = _make_png(
            200,
            100,
            lambda x, y: (209, 213, 219) if (30 <= x <= 90 and 30 <= y <= 45) else (255, 255, 255),
        )
        low_img = decode_png_rgb(low_png)
        errs = grade_page_pixels(low_img, 1, 200.0, 100.0, [word])
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["code"], "CONTRAST")
        self.assertLess(contrast_ratio((209, 213, 219), (255, 255, 255)), 2.0)

    def test_pixel_contrast_no_monospace_nyquist_aliasing(self) -> None:
        # 170x22 word box with 2px strokes repeating every 10px: old step_ix=170//16=10 missed all ink.
        word = WordBox(page=1, text=".sculta-meta.json", x0=20.0, y0=18.0, x1=190.0, y1=40.0)
        bg = (241, 245, 249)
        dark_ink = (15, 23, 42)
        pale_ink = (209, 213, 219)

        high_png = _make_png(
            220,
            60,
            lambda x, y: dark_ink
            if (20 <= x < 190 and 20 <= y < 38 and (x - 20) % 10 in (3, 4))
            else bg,
        )
        self.assertEqual(grade_page_pixels(decode_png_rgb(high_png), 1, 220.0, 60.0, [word]), [])

        low_png = _make_png(
            220,
            60,
            lambda x, y: pale_ink
            if (20 <= x < 190 and 20 <= y < 38 and (x - 20) % 10 in (3, 4))
            else bg,
        )
        errs = grade_page_pixels(decode_png_rgb(low_png), 1, 220.0, 60.0, [word])
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["code"], "CONTRAST")

    def test_expected_pages_requires_positive_cli_count(self) -> None:
        for count in ("0", "-1"):
            with self.subTest(count=count):
                proc = subprocess.run(
                    [sys.executable, str(ORACLE_PATH), "unused.pdf", "--expected-pages", count],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(proc.returncode, 2)
                self.assertIn("--expected-pages must be a positive integer", proc.stderr)

    def test_missing_pdf_exits_2(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ORACLE_PATH), "/nonexistent/does_not_exist.pdf"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        payload = json.loads(proc.stderr)
        self.assertFalse(payload["ok"])


if __name__ == "__main__":
    unittest.main()
