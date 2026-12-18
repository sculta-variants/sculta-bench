import json
import subprocess
import sys
import unittest
from pathlib import Path

from oracles.pdf_oracle import grade_bbox_xml

ORACLE_PATH = Path(__file__).resolve().parent.parent / "oracles" / "pdf_oracle.py"


class PdfOracleTests(unittest.TestCase):
    def test_clean_layout_passes(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="960.0" height="540.0">
            <flow><block><line>
              <word xMin="36.0" yMin="40.0" xMax="120.0" yMax="60.0">Hello</word>
              <word xMin="125.0" yMin="40.0" xMax="210.0" yMax="60.0">World</word>
            </line></block></flow>
          </page></doc></body>
        </html>"""
        verdict = grade_bbox_xml(xml)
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

    def test_empty_document_detected(self) -> None:
        xml = """<?xml version="1.0" encoding="UTF-8"?>
        <html xmlns="http://www.w3.org/1999/xhtml">
          <body><doc><page width="960.0" height="540.0" /></doc></body>
        </html>"""
        verdict = grade_bbox_xml(xml)
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["errors"][0]["code"], "EMPTY_DOCUMENT")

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
