#!/usr/bin/env python3
"""Independent Poppler-based PDF structural oracle (`EMPTY_DOCUMENT`, `OVERFLOW`, `COLLISION`)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

OVERFLOW_TOLERANCE_PT = 0.5
COLLISION_MIN_AREA_PT2 = 1.0


@dataclass(frozen=True)
class WordBox:
    page: int
    text: str
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def width(self) -> float:
        return max(0.0, self.x1 - self.x0)

    @property
    def height(self) -> float:
        return max(0.0, self.y1 - self.y0)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _intersection_area(a: WordBox, b: WordBox) -> float:
    ix0 = max(a.x0, b.x0)
    iy0 = max(a.y0, b.y0)
    ix1 = min(a.x1, b.x1)
    iy1 = min(a.y1, b.y1)
    if ix1 <= ix0 or iy1 <= iy0:
        return 0.0
    return (ix1 - ix0) * (iy1 - iy0)


def grade_bbox_xml(xml_text: str) -> dict:
    """Grades `pdftotext -bbox-layout` XHTML output independently of the PDF producer."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ValueError(f"failed to parse pdftotext bbox XML: {exc}") from exc

    errors: list[dict] = []
    warnings: list[dict] = []
    page_count = 0
    word_count = 0

    for elem in root.iter():
        if _local_name(elem.tag) != "page":
            continue
        page_count += 1
        page_w = float(elem.attrib.get("width", "0"))
        page_h = float(elem.attrib.get("height", "0"))
        words: list[WordBox] = []

        for child in elem.iter():
            if _local_name(child.tag) != "word":
                continue
            word_count += 1
            word = WordBox(
                page=page_count,
                text=(child.text or "").strip(),
                x0=float(child.attrib["xMin"]),
                y0=float(child.attrib["yMin"]),
                x1=float(child.attrib["xMax"]),
                y1=float(child.attrib["yMax"]),
            )
            words.append(word)

            overflow = max(
                0.0,
                -word.x0,
                -word.y0,
                word.x1 - page_w,
                word.y1 - page_h,
            )
            if overflow > OVERFLOW_TOLERANCE_PT:
                errors.append(
                    {
                        "code": "OVERFLOW",
                        "severity": "error",
                        "page": page_count,
                        "text": word.text,
                        "bbox": [word.x0, word.y0, word.x1, word.y1],
                        "measured": round(overflow, 3),
                        "limit": OVERFLOW_TOLERANCE_PT,
                        "message": (
                            f"Word `{word.text}` on page {page_count} extends {overflow:.2f}pt "
                            f"outside page bounds ({page_w:.1f}x{page_h:.1f}pt)."
                        ),
                    }
                )

        # Pairwise intersection check per page sorted by x0 for early pruning.
        words_sorted = sorted(words, key=lambda w: w.x0)
        for i, w1 in enumerate(words_sorted):
            for w2 in words_sorted[i + 1 :]:
                if w2.x0 >= w1.x1:
                    break
                area = _intersection_area(w1, w2)
                if area > COLLISION_MIN_AREA_PT2:
                    errors.append(
                        {
                            "code": "COLLISION",
                            "severity": "error",
                            "page": page_count,
                            "text": f"{w1.text} <-> {w2.text}",
                            "bbox": [
                                max(w1.x0, w2.x0),
                                max(w1.y0, w2.y0),
                                min(w1.x1, w2.x1),
                                min(w1.y1, w2.y1),
                            ],
                            "measured": round(area, 3),
                            "limit": COLLISION_MIN_AREA_PT2,
                            "message": (
                                f"Words `{w1.text}` and `{w2.text}` collide on page {page_count} "
                                f"(overlap {area:.2f}pt^2)."
                            ),
                        }
                    )

    if page_count == 0 or word_count == 0:
        errors.append(
            {
                "code": "EMPTY_DOCUMENT",
                "severity": "error",
                "page": page_count,
                "measured": float(word_count),
                "limit": 1.0,
                "message": f"PDF contains {page_count} pages and {word_count} extracted words.",
            }
        )

    return {
        "ok": len(errors) == 0,
        "pages": page_count,
        "word_count": word_count,
        "errors": errors,
        "warnings": warnings,
    }


def grade_pdf(pdf_path: Path) -> dict:
    """Runs `pdftotext -bbox-layout` on `pdf_path` and grades the extracted layout."""
    if not pdf_path.is_file():
        raise FileNotFoundError(f"PDF file not found: {pdf_path}")

    proc = subprocess.run(
        ["pdftotext", "-bbox-layout", str(pdf_path), "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"pdftotext failed (exit {proc.returncode}): {proc.stderr.strip()}"
        )
    return grade_bbox_xml(proc.stdout)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Independent Poppler PDF structural oracle for Gate 1."
    )
    parser.add_argument("pdf", type=Path, help="Path to PDF file to verify")
    args = parser.parse_args(argv)

    try:
        verdict = grade_pdf(args.pdf)
    except (FileNotFoundError, RuntimeError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2

    print(json.dumps(verdict, indent=2))
    return 0 if verdict["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
