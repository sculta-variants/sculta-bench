#!/usr/bin/env python3
"""Independent pure-Python OOXML structural oracle for `.pptx` Gate 1 baselines.

Inspects `ppt/presentation.xml` and `ppt/slides/slide*.xml` directly inside the
ZIP archive (zero LibreOffice or `python-pptx` dependency) to check:
- `EMPTY_DOCUMENT`
- `MIN_PAGES`
- `MISSING_TERM`
- `OVERFLOW` (shape frame trim overflow AND estimated word-wrap text overflow)
- `COLLISION` (sibling non-backdrop shape bbox intersections)
- `FONT_SIZE_FLOOR`
- `CONTRAST` (explicit foreground/background WCAG 2.1 ratio)
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

EMU_PER_PT = 12700.0
OVERFLOW_TOLERANCE_PT = 0.5
TEXT_WRAP_TOLERANCE_PT = 4.0
COLLISION_MIN_AREA_PT2 = 1.0
WCAG_AA_NORMAL = 4.5
WCAG_AA_LARGE = 3.0

NS = {
    "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


@dataclass(frozen=True)
class ShapeBox:
    slide: int
    name: str
    kind: str
    x0: float
    y0: float
    x1: float
    y1: float
    text: str

    @property
    def area(self) -> float:
        return max(0.0, self.x1 - self.x0) * max(0.0, self.y1 - self.y0)


def _srgb_to_linear(channel: int) -> float:
    c = max(0.0, min(1.0, channel / 255.0))
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    return (
        0.2126 * _srgb_to_linear(rgb[0])
        + 0.7152 * _srgb_to_linear(rgb[1])
        + 0.0722 * _srgb_to_linear(rgb[2])
    )


def contrast_ratio(fg: tuple[int, int, int], bg: tuple[int, int, int]) -> float:
    l1 = relative_luminance(fg)
    l2 = relative_luminance(bg)
    bright, dark = (l1, l2) if l1 >= l2 else (l2, l1)
    return (bright + 0.05) / (dark + 0.05)


def _parse_hex_rgb(val: str) -> tuple[int, int, int] | None:
    clean = val.strip().lstrip("#")
    if len(clean) != 6:
        return None
    try:
        return (int(clean[0:2], 16), int(clean[2:4], 16), int(clean[4:6], 16))
    except ValueError:
        return None


def _resolve_solid_fill(
    elem: ET.Element | None,
    scheme: dict[str, tuple[int, int, int]],
) -> tuple[int, int, int] | None:
    if elem is None:
        return None
    fill = elem.find("a:solidFill", NS)
    if fill is None:
        return None
    srgb = fill.find("a:srgbClr", NS)
    if srgb is not None and "val" in srgb.attrib:
        return _parse_hex_rgb(srgb.attrib["val"])
    sch = fill.find("a:schemeClr", NS)
    if sch is not None and "val" in sch.attrib:
        key = sch.attrib["val"]
        alias = {"tx1": "dk1", "tx2": "dk2", "bg1": "lt1", "bg2": "lt2"}.get(key, key)
        return scheme.get(alias)
    return None


def _parse_theme_scheme(zf: zipfile.ZipFile) -> dict[str, tuple[int, int, int]]:
    defaults: dict[str, tuple[int, int, int]] = {
        "dk1": (0, 0, 0),
        "lt1": (255, 255, 255),
        "dk2": (31, 41, 55),
        "lt2": (243, 244, 246),
    }
    theme_names = sorted(n for n in zf.namelist() if re.match(r"^ppt/theme/theme\d+\.xml$", n))
    if not theme_names:
        return defaults
    try:
        root = ET.fromstring(zf.read(theme_names[0]))
    except (KeyError, ET.ParseError):
        return defaults
    clr = root.find(".//a:clrScheme", NS)
    if clr is None:
        return defaults
    for child in clr:
        tag = child.tag.rsplit("}", 1)[-1]
        srgb = child.find("a:srgbClr", NS)
        if srgb is not None and "val" in srgb.attrib:
            parsed = _parse_hex_rgb(srgb.attrib["val"])
            if parsed:
                defaults[tag] = parsed
        else:
            sys_clr = child.find("a:sysClr", NS)
            if sys_clr is not None and "lastClr" in sys_clr.attrib:
                parsed = _parse_hex_rgb(sys_clr.attrib["lastClr"])
                if parsed:
                    defaults[tag] = parsed
    return defaults


def _parse_xfrm(elem: ET.Element | None) -> tuple[float, float, float, float] | None:
    if elem is None:
        return None
    off = elem.find("a:off", NS)
    ext = elem.find("a:ext", NS)
    if off is None or ext is None:
        return None
    try:
        x0 = int(off.attrib.get("x", "0")) / EMU_PER_PT
        y0 = int(off.attrib.get("y", "0")) / EMU_PER_PT
        w = int(ext.attrib.get("cx", "0")) / EMU_PER_PT
        h = int(ext.attrib.get("cy", "0")) / EMU_PER_PT
    except ValueError:
        return None
    if w <= 0.0 or h <= 0.0:
        return None
    return (x0, y0, x0 + w, y0 + h)


def _estimate_wrapped_height_pt(
    paragraphs: list[tuple[str, float, float]],
    inner_w_pt: float,
) -> float:
    total = 0.0
    for text, font_pt, space_after_pt in paragraphs:
        avg_char_w = max(1.0, 0.50 * font_pt)
        cols = max(1, int(inner_w_pt / avg_char_w))
        lines = 0
        for raw_line in text.split("\n"):
            words = raw_line.split()
            if not words:
                lines += 1
                continue
            cur = 0
            line_cnt = 1
            for w in words:
                wlen = len(w)
                if cur == 0:
                    cur = wlen
                elif cur + 1 + wlen <= cols:
                    cur += 1 + wlen
                else:
                    line_cnt += 1
                    cur = wlen
                if wlen > cols and cur == wlen:
                    extra = math.ceil(wlen / cols) - 1
                    line_cnt += extra
                    cur = wlen % cols or cols
            lines += line_cnt
        total += lines * (1.18 * font_pt) + space_after_pt
    return total


def grade_pptx(
    pptx_path: Path,
    min_pages: int | None = None,
    required_terms: Sequence[str] | None = None,
    min_font_pt: float | None = None,
) -> dict:
    """Grades a `.pptx` archive independently using pure-Python XML geometry parsing."""
    if not pptx_path.is_file():
        raise FileNotFoundError(f"PPTX file not found: {pptx_path}")

    try:
        zf = zipfile.ZipFile(pptx_path, "r")
    except zipfile.BadZipFile as exc:
        raise ValueError(f"invalid PPTX zip archive: {exc}") from exc

    with zf:
        try:
            pres_root = ET.fromstring(zf.read("ppt/presentation.xml"))
        except (KeyError, ET.ParseError) as exc:
            raise ValueError(f"failed to parse ppt/presentation.xml: {exc}") from exc

        sld_sz = pres_root.find("p:sldSz", NS)
        if sld_sz is None:
            slide_w, slide_h = 960.0, 540.0
        else:
            slide_w = int(sld_sz.attrib.get("cx", str(int(960 * EMU_PER_PT)))) / EMU_PER_PT
            slide_h = int(sld_sz.attrib.get("cy", str(int(540 * EMU_PER_PT)))) / EMU_PER_PT

        scheme = _parse_theme_scheme(zf)

        slide_files = sorted(
            (n for n in zf.namelist() if re.match(r"^ppt/slides/slide(\d+)\.xml$", n)),
            key=lambda p: int(re.search(r"slide(\d+)\.xml$", p).group(1)),  # type: ignore[union-attr]
        )

        errors: list[dict] = []
        warnings: list[dict] = []
        all_texts: list[str] = []
        word_count = 0

        for slide_idx, slide_name in enumerate(slide_files, start=1):
            try:
                sroot = ET.fromstring(zf.read(slide_name))
            except ET.ParseError as exc:
                raise ValueError(f"failed to parse {slide_name}: {exc}") from exc

            bg_pr = sroot.find(".//p:cSld/p:bg/p:bgPr", NS)
            slide_bg = _resolve_solid_fill(bg_pr, scheme) or (255, 255, 255)

            sp_tree = sroot.find(".//p:cSld/p:spTree", NS)
            if sp_tree is None:
                continue

            collidable_boxes: list[ShapeBox] = []
            slide_area = max(1.0, slide_w * slide_h)

            for child in sp_tree:
                tag = child.tag.rsplit("}", 1)[-1]
                if tag == "sp":
                    nv = child.find("./p:nvSpPr/p:cNvPr", NS)
                    shape_name = (
                        nv.attrib.get("name", f"shape_{slide_idx}")
                        if nv is not None
                        else f"shape_{slide_idx}"
                    )
                    sp_pr = child.find("p:spPr", NS)
                    bounds = _parse_xfrm(sp_pr.find("a:xfrm", NS) if sp_pr is not None else None)
                    if bounds is None:
                        continue
                    x0, y0, x1, y1 = bounds
                    box_w = x1 - x0
                    box_h = y1 - y0
                    shape_fill = _resolve_solid_fill(sp_pr, scheme)
                    effective_bg = shape_fill or slide_bg

                    overflow = max(0.0, -x0, -y0, x1 - slide_w, y1 - slide_h)
                    if overflow > OVERFLOW_TOLERANCE_PT:
                        errors.append(
                            {
                                "code": "OVERFLOW",
                                "severity": "error",
                                "page": slide_idx,
                                "target": shape_name,
                                "bbox": [x0, y0, x1, y1],
                                "measured": round(overflow, 2),
                                "limit": OVERFLOW_TOLERANCE_PT,
                                "message": (
                                    f"Shape `{shape_name}` on slide {slide_idx} extends {overflow:.2f}pt "
                                    f"outside slide bounds ({slide_w:.1f}x{slide_h:.1f}pt)."
                                ),
                            }
                        )

                    tx_body = child.find("p:txBody", NS)
                    shape_text_parts: list[str] = []
                    paragraphs_for_wrap: list[tuple[str, float, float]] = []
                    l_ins = r_ins = 7.2
                    t_ins = b_ins = 3.6
                    wraps_text = True

                    if tx_body is not None:
                        body_pr = tx_body.find("a:bodyPr", NS)
                        if body_pr is not None:
                            if body_pr.attrib.get("wrap") == "none":
                                wraps_text = False
                            if "lIns" in body_pr.attrib:
                                l_ins = int(body_pr.attrib["lIns"]) / EMU_PER_PT
                            if "rIns" in body_pr.attrib:
                                r_ins = int(body_pr.attrib["rIns"]) / EMU_PER_PT
                            if "tIns" in body_pr.attrib:
                                t_ins = int(body_pr.attrib["tIns"]) / EMU_PER_PT
                            if "bIns" in body_pr.attrib:
                                b_ins = int(body_pr.attrib["bIns"]) / EMU_PER_PT

                        for p_elem in tx_body.findall("a:p", NS):
                            p_pr = p_elem.find("a:pPr", NS)
                            def_rpr = p_pr.find("a:defRPr", NS) if p_pr is not None else None
                            p_sz = (
                                int(def_rpr.attrib["sz"]) / 100.0
                                if def_rpr is not None and "sz" in def_rpr.attrib
                                else 14.0
                            )
                            space_after_pt = 0.0
                            if p_pr is not None:
                                spc_aft = p_pr.find("./a:spcAft/a:spcPts", NS)
                                if spc_aft is not None and "val" in spc_aft.attrib:
                                    space_after_pt = int(spc_aft.attrib["val"]) / 100.0

                            p_text_parts: list[str] = []
                            max_run_font = p_sz
                            for run in p_elem.findall("a:r", NS):
                                t_elem = run.find("a:t", NS)
                                r_text = (t_elem.text or "") if t_elem is not None else ""
                                if not r_text.strip():
                                    if r_text:
                                        p_text_parts.append(r_text)
                                    continue
                                p_text_parts.append(r_text)
                                shape_text_parts.append(r_text.strip())
                                rpr = run.find("a:rPr", NS)
                                font_pt = (
                                    int(rpr.attrib["sz"]) / 100.0
                                    if rpr is not None and "sz" in rpr.attrib
                                    else p_sz
                                )
                                max_run_font = max(max_run_font, font_pt)

                                if min_font_pt is not None and font_pt + 0.05 < min_font_pt:
                                    errors.append(
                                        {
                                            "code": "FONT_SIZE_FLOOR",
                                            "severity": "error",
                                            "page": slide_idx,
                                            "target": shape_name,
                                            "text": r_text.strip()[:32],
                                            "measured": font_pt,
                                            "limit": min_font_pt,
                                            "message": (
                                                f"Text `{r_text.strip()[:28]}` on slide {slide_idx} uses "
                                                f"{font_pt:.1f}pt (< {min_font_pt:.1f}pt floor)."
                                            ),
                                        }
                                    )

                                fg_rgb = _resolve_solid_fill(rpr, scheme)
                                if fg_rgb is not None:
                                    ratio = contrast_ratio(fg_rgb, effective_bg)
                                    is_large = font_pt >= 18.0 or (
                                        font_pt >= 14.0 and rpr is not None and rpr.attrib.get("b") == "1"
                                    )
                                    limit = WCAG_AA_LARGE if is_large else WCAG_AA_NORMAL
                                    if ratio + 1e-6 < limit:
                                        errors.append(
                                            {
                                                "code": "CONTRAST",
                                                "severity": "error",
                                                "page": slide_idx,
                                                "target": shape_name,
                                                "text": r_text.strip()[:32],
                                                "measured": round(ratio, 2),
                                                "limit": limit,
                                                "message": (
                                                    f"Contrast {ratio:.2f}:1 for `{r_text.strip()[:28]}` on slide "
                                                    f"{slide_idx} is below {limit:.1f}:1 floor."
                                                ),
                                            }
                                        )

                            joined_p = "".join(p_text_parts).strip()
                            if joined_p:
                                paragraphs_for_wrap.append((joined_p, max_run_font, space_after_pt))

                    joined_shape = " ".join(shape_text_parts).strip()
                    if joined_shape:
                        all_texts.append(joined_shape)
                        word_count += len(joined_shape.split())

                        if wraps_text and paragraphs_for_wrap:
                            inner_w = max(8.0, box_w - l_ins - r_ins)
                            inner_h = max(4.0, box_h - t_ins - b_ins)
                            est_h = _estimate_wrapped_height_pt(paragraphs_for_wrap, inner_w)
                            wrap_over = est_h - inner_h
                            if wrap_over > TEXT_WRAP_TOLERANCE_PT:
                                errors.append(
                                    {
                                        "code": "OVERFLOW",
                                        "severity": "error",
                                        "page": slide_idx,
                                        "target": shape_name,
                                        "bbox": [x0, y0, x1, y1],
                                        "measured": round(wrap_over, 2),
                                        "limit": TEXT_WRAP_TOLERANCE_PT,
                                        "message": (
                                            f"Text inside `{shape_name}` on slide {slide_idx} overflows "
                                            f"shape height by ~{wrap_over:.1f}pt ({est_h:.1f}pt > {inner_h:.1f}pt)."
                                        ),
                                    }
                                )

                    box_area = box_w * box_h
                    is_backdrop = box_area >= 0.85 * slide_area and not joined_shape
                    if not is_backdrop and (joined_shape or shape_fill is not None):
                        collidable_boxes.append(
                            ShapeBox(slide_idx, shape_name, "sp", x0, y0, x1, y1, joined_shape)
                        )

                elif tag == "pic":
                    nv = child.find("./p:nvPicPr/p:cNvPr", NS)
                    pic_name = (
                        nv.attrib.get("name", f"pic_{slide_idx}")
                        if nv is not None
                        else f"pic_{slide_idx}"
                    )
                    sp_pr = child.find("p:spPr", NS)
                    bounds = _parse_xfrm(sp_pr.find("a:xfrm", NS) if sp_pr is not None else None)
                    if bounds is None:
                        continue
                    x0, y0, x1, y1 = bounds
                    overflow = max(0.0, -x0, -y0, x1 - slide_w, y1 - slide_h)
                    if overflow > OVERFLOW_TOLERANCE_PT:
                        errors.append(
                            {
                                "code": "OVERFLOW",
                                "severity": "error",
                                "page": slide_idx,
                                "target": pic_name,
                                "bbox": [x0, y0, x1, y1],
                                "measured": round(overflow, 2),
                                "limit": OVERFLOW_TOLERANCE_PT,
                                "message": f"Image `{pic_name}` overflows slide {slide_idx} by {overflow:.2f}pt.",
                            }
                        )
                    collidable_boxes.append(
                        ShapeBox(slide_idx, pic_name, "pic", x0, y0, x1, y1, "")
                    )

                elif tag == "graphicFrame":
                    nv = child.find("./p:nvGraphicFramePr/p:cNvPr", NS)
                    gf_name = (
                        nv.attrib.get("name", f"table_{slide_idx}")
                        if nv is not None
                        else f"table_{slide_idx}"
                    )
                    bounds = _parse_xfrm(child.find("p:xfrm", NS))
                    cell_texts = [
                        (t.text or "").strip()
                        for t in child.findall(".//a:tc//a:t", NS)
                        if (t.text or "").strip()
                    ]
                    joined_tbl = " ".join(cell_texts)
                    if joined_tbl:
                        all_texts.append(joined_tbl)
                        word_count += len(joined_tbl.split())

                    for cell in child.findall(".//a:tc", NS):
                        cell_bg = _resolve_solid_fill(cell.find("a:tcPr", NS), scheme) or slide_bg
                        for run in cell.findall(".//a:r", NS):
                            t_el = run.find("a:t", NS)
                            if t_el is None or not (t_el.text or "").strip():
                                continue
                            rpr = run.find("a:rPr", NS)
                            font_pt = (
                                int(rpr.attrib["sz"]) / 100.0
                                if rpr is not None and "sz" in rpr.attrib
                                else 12.0
                            )
                            if min_font_pt is not None and font_pt + 0.05 < min_font_pt:
                                errors.append(
                                    {
                                        "code": "FONT_SIZE_FLOOR",
                                        "severity": "error",
                                        "page": slide_idx,
                                        "target": gf_name,
                                        "measured": font_pt,
                                        "limit": min_font_pt,
                                        "message": f"Table cell text on slide {slide_idx} uses {font_pt:.1f}pt (< {min_font_pt:.1f}pt).",
                                    }
                                )
                            fg_rgb = _resolve_solid_fill(rpr, scheme)
                            if fg_rgb is not None:
                                ratio = contrast_ratio(fg_rgb, cell_bg)
                                if ratio + 1e-6 < WCAG_AA_NORMAL:
                                    errors.append(
                                        {
                                            "code": "CONTRAST",
                                            "severity": "error",
                                            "page": slide_idx,
                                            "target": gf_name,
                                            "measured": round(ratio, 2),
                                            "limit": WCAG_AA_NORMAL,
                                            "message": f"Table cell contrast {ratio:.2f}:1 below 4.5:1 on slide {slide_idx}.",
                                        }
                                    )

                    if bounds is not None:
                        x0, y0, x1, y1 = bounds
                        overflow = max(0.0, -x0, -y0, x1 - slide_w, y1 - slide_h)
                        if overflow > OVERFLOW_TOLERANCE_PT:
                            errors.append(
                                {
                                    "code": "OVERFLOW",
                                    "severity": "error",
                                    "page": slide_idx,
                                    "target": gf_name,
                                    "bbox": [x0, y0, x1, y1],
                                    "measured": round(overflow, 2),
                                    "limit": OVERFLOW_TOLERANCE_PT,
                                    "message": f"Table `{gf_name}` overflows slide {slide_idx} by {overflow:.2f}pt.",
                                }
                            )
                        collidable_boxes.append(
                            ShapeBox(slide_idx, gf_name, "table", x0, y0, x1, y1, joined_tbl)
                        )

            # Pairwise collision checks across slide objects.
            # Container card fill boxes behind child text boxes are allowed ONLY if one
            # strictly encloses the other (`intersection >= 0.90 * smaller_area`) AND the
            # enclosing box itself has no body text colliding with the child.
            for i, a in enumerate(collidable_boxes):
                for b in collidable_boxes[i + 1 :]:
                    ix0 = max(a.x0, b.x0)
                    iy0 = max(a.y0, b.y0)
                    ix1 = min(a.x1, b.x1)
                    iy1 = min(a.y1, b.y1)
                    if ix1 <= ix0 or iy1 <= iy0:
                        continue
                    area = (ix1 - ix0) * (iy1 - iy0)
                    if area <= COLLISION_MIN_AREA_PT2:
                        continue
                    smaller = min(a.area, b.area)
                    nested_card_container = smaller > 0.0 and (area >= 0.90 * smaller) and (
                        (a.area > b.area and not a.text) or (b.area > a.area and not b.text)
                    )
                    if nested_card_container:
                        continue
                    errors.append(
                        {
                            "code": "COLLISION",
                            "severity": "error",
                            "page": slide_idx,
                            "target": f"{a.name} <-> {b.name}",
                            "bbox": [ix0, iy0, ix1, iy1],
                            "measured": round(area, 2),
                            "limit": COLLISION_MIN_AREA_PT2,
                            "message": (
                                f"Shapes `{a.name}` and `{b.name}` collide on slide {slide_idx} "
                                f"(overlap {area:.2f}pt^2)."
                            ),
                        }
                    )

        slide_count = len(slide_files)
        if slide_count == 0 or word_count == 0:
            errors.append(
                {
                    "code": "EMPTY_DOCUMENT",
                    "severity": "error",
                    "page": slide_count,
                    "measured": float(word_count),
                    "limit": 1.0,
                    "message": f"PPTX contains {slide_count} slides and {word_count} words.",
                }
            )
        elif min_pages is not None and slide_count < min_pages:
            errors.append(
                {
                    "code": "MIN_PAGES",
                    "severity": "error",
                    "page": slide_count,
                    "measured": float(slide_count),
                    "limit": float(min_pages),
                    "message": f"PPTX has {slide_count} slides, below min_pages={min_pages}.",
                }
            )

        if required_terms:
            joined = re.sub(r"\s+", " ", " ".join(all_texts)).lower()
            for term in required_terms:
                clean_term = term.strip()
                if clean_term and clean_term.lower() not in joined:
                    errors.append(
                        {
                            "code": "MISSING_TERM",
                            "severity": "error",
                            "text": clean_term,
                            "message": f"Required term `{clean_term}` is missing from PPTX text.",
                        }
                    )

        return {
            "ok": len(errors) == 0,
            "pages": slide_count,
            "word_count": word_count,
            "errors": errors,
            "warnings": warnings,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Independent pure-Python OOXML structural oracle for `.pptx`."
    )
    parser.add_argument("pptx", type=Path, help="Path to PPTX file to verify")
    parser.add_argument("--min-pages", type=int, default=None)
    parser.add_argument("--min-font-pt", type=float, default=None)
    parser.add_argument("--require-term", action="append", default=[])
    args = parser.parse_args(argv)

    try:
        verdict = grade_pptx(
            args.pptx,
            min_pages=args.min_pages,
            required_terms=args.require_term,
            min_font_pt=args.min_font_pt,
        )
    except (FileNotFoundError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 2

    print(json.dumps(verdict, indent=2))
    return 0 if verdict["ok"] else 3


if __name__ == "__main__":
    raise SystemExit(main())
