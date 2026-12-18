#!/usr/bin/env python3
"""Rendering and blind-packaging helpers for the Gate 1 live agent panel.

Converts candidate PDFs and `.pptx` decks into anonymized contact-sheet PNGs and
deterministically shuffles them into `A`/`B`/`C` blind evaluation packages alongside
`blind_key.json` and an HTML `review_sheet.html`. Uses pure Python 3.13 stdlib
plus Poppler (`pdftoppm`), LibreOffice (`soffice`, if present), or macOS
QuickLook (`qlmanage`) for `.pptx` preview fallback.
"""

from __future__ import annotations

import html
import json
import random
import re
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

from oracles.pdf_oracle import RgbImage, decode_png_rgb

DEFAULT_BG_RGB: tuple[int, int, int] = (241, 245, 249)
DEFAULT_BORDER_RGB: tuple[int, int, int] = (203, 213, 225)


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(tag + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)


def encode_png_rgb(img: RgbImage) -> bytes:
    """Encodes an `RgbImage` into a valid 8-bit RGB PNG byte string."""
    expected = img.width * img.height * 3
    if len(img.pixels) != expected:
        raise ValueError(
            f"pixel buffer length {len(img.pixels)} != {expected} ({img.width}x{img.height})"
        )
    stride = img.width * 3
    raw = bytearray((stride + 1) * img.height)
    out_pos = 0
    for y in range(img.height):
        raw[out_pos] = 0  # filter type None
        out_pos += 1
        src_off = y * stride
        raw[out_pos : out_pos + stride] = img.pixels[src_off : src_off + stride]
        out_pos += stride

    ihdr = struct.pack(">IIBBBBB", img.width, img.height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(raw), level=6))
        + _png_chunk(b"IEND", b"")
    )


def resize_rgb_image(img: RgbImage, target_w: int, target_h: int) -> RgbImage:
    """Resizes an `RgbImage` cleanly using 2x2 area/bilinear sampling in pure Python."""
    target_w = max(1, target_w)
    target_h = max(1, target_h)
    if img.width == target_w and img.height == target_h:
        return img

    out = bytearray(target_w * target_h * 3)
    src = img.pixels
    sw, sh = img.width, img.height
    x_ratio = (sw - 1) / max(1, target_w - 1) if target_w > 1 else 0.0
    y_ratio = (sh - 1) / max(1, target_h - 1) if target_h > 1 else 0.0

    for dy in range(target_h):
        sy_f = dy * y_ratio
        y0 = int(sy_f)
        y1 = min(y0 + 1, sh - 1)
        wy = sy_f - y0
        inv_wy = 1.0 - wy
        row0 = y0 * sw
        row1 = y1 * sw
        dst_row = dy * target_w * 3
        for dx in range(target_w):
            sx_f = dx * x_ratio
            x0 = int(sx_f)
            x1 = min(x0 + 1, sw - 1)
            wx = sx_f - x0
            inv_wx = 1.0 - wx

            i00 = (row0 + x0) * 3
            i10 = (row0 + x1) * 3
            i01 = (row1 + x0) * 3
            i11 = (row1 + x1) * 3

            w00 = inv_wx * inv_wy
            w10 = wx * inv_wy
            w01 = inv_wx * wy
            w11 = wx * wy

            dst_idx = dst_row + dx * 3
            out[dst_idx] = int(
                src[i00] * w00 + src[i10] * w10 + src[i01] * w01 + src[i11] * w11 + 0.5
            )
            out[dst_idx + 1] = int(
                src[i00 + 1] * w00
                + src[i10 + 1] * w10
                + src[i01 + 1] * w01
                + src[i11 + 1] * w11
                + 0.5
            )
            out[dst_idx + 2] = int(
                src[i00 + 2] * w00
                + src[i10 + 2] * w10
                + src[i01 + 2] * w01
                + src[i11 + 2] * w11
                + 0.5
            )
    return RgbImage(width=target_w, height=target_h, pixels=bytes(out))


def _fit_within(img: RgbImage, max_w: int, max_h: int) -> RgbImage:
    if img.width <= max_w and img.height <= max_h:
        return img
    scale = min(max_w / max(1, img.width), max_h / max(1, img.height))
    return resize_rgb_image(
        img,
        max(1, round(img.width * scale)),
        max(1, round(img.height * scale)),
    )


def compose_contact_sheet(
    images: list[RgbImage],
    *,
    tile_max_w: int | None = None,
    tile_max_h: int = 900,
    pad: int = 16,
    bg: tuple[int, int, int] = DEFAULT_BG_RGB,
    border: tuple[int, int, int] = DEFAULT_BORDER_RGB,
) -> RgbImage:
    """Stitches up to `N` page images into an unlabeled, bordered grid PNG."""
    if not images:
        raise ValueError("compose_contact_sheet requires at least one image")

    n = len(images)
    cols = 1 if n == 1 else (2 if n <= 4 else 3)
    rows = (n + cols - 1) // cols
    if tile_max_w is None:
        tile_max_w = 1160 if cols == 1 else (580 if cols == 2 else 420)

    fitted = [_fit_within(im, tile_max_w, tile_max_h) for im in images]
    cell_w = max(im.width for im in fitted) + 2  # +2 for 1px crisp frame
    cell_h = max(im.height for im in fitted) + 2

    canvas_w = pad + cols * (cell_w + pad)
    canvas_h = pad + rows * (cell_h + pad)
    bg_row = bytes(bg) * canvas_w
    buf = bytearray(bg_row * canvas_h)

    def blit_border_and_tile(tile: RgbImage, bx: int, by: int) -> None:
        framed_w = tile.width + 2
        framed_h = tile.height + 2
        border_bytes = bytes(border) * framed_w
        # Top & bottom border lines
        top_off = (by * canvas_w + bx) * 3
        bot_off = ((by + framed_h - 1) * canvas_w + bx) * 3
        buf[top_off : top_off + framed_w * 3] = border_bytes
        buf[bot_off : bot_off + framed_w * 3] = border_bytes

        tile_stride = tile.width * 3
        b_px = bytes(border)
        for y in range(tile.height):
            dst_off = ((by + 1 + y) * canvas_w + bx) * 3
            buf[dst_off : dst_off + 3] = b_px
            src_off = y * tile_stride
            buf[dst_off + 3 : dst_off + 3 + tile_stride] = tile.pixels[
                src_off : src_off + tile_stride
            ]
            buf[dst_off + 3 + tile_stride : dst_off + 6 + tile_stride] = b_px

    for idx, tile in enumerate(fitted):
        r = idx // cols
        c = idx % cols
        cell_x = pad + c * (cell_w + pad) + (cell_w - (tile.width + 2)) // 2
        cell_y = pad + r * (cell_h + pad) + (cell_h - (tile.height + 2)) // 2
        blit_border_and_tile(tile, cell_x, cell_y)

    return RgbImage(width=canvas_w, height=canvas_h, pixels=bytes(buf))


def _natural_page_sort_key(path: Path) -> tuple[int, str]:
    match = re.search(r"-(\d+)\.png$", path.name)
    return (int(match.group(1)) if match else 0, path.name)


def _render_pdf_pages(
    pdf_path: Path, tmp_dir: Path, max_pages: int, tile_scale_x: int
) -> list[RgbImage]:
    prefix = tmp_dir / "page"
    subprocess.run(
        [
            "pdftoppm",
            "-png",
            "-f",
            "1",
            "-l",
            str(max_pages),
            "-scale-to-x",
            str(tile_scale_x),
            "-scale-to-y",
            "-1",
            str(pdf_path),
            str(prefix),
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    png_files = sorted(tmp_dir.glob("page-*.png"), key=_natural_page_sort_key)
    if not png_files:
        raise RuntimeError(f"pdftoppm emitted zero PNG pages for {pdf_path}")
    return [decode_png_rgb(p.read_bytes()) for p in png_files[:max_pages]]


def render_artifact_contact_sheet(
    artifact_path: Path,
    tool: str,
    out_png: Path,
    max_pages: int = 6,
) -> dict:
    """Renders an unlabeled PNG contact sheet for a PDF or `.pptx` artifact."""
    if not artifact_path.is_file():
        return {"ok": False, "error": f"artifact missing: {artifact_path}"}

    out_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="sculta_panel_render_") as tmp:
        tmp_dir = Path(tmp)
        is_pptx = tool == "python-pptx" or artifact_path.suffix.lower() == ".pptx"

        if is_pptx:
            soffice = shutil.which("soffice") or shutil.which("libreoffice")
            if soffice:
                conv_dir = tmp_dir / "conv"
                conv_dir.mkdir()
                subprocess.run(
                    [
                        soffice,
                        "--headless",
                        "--convert-to",
                        "pdf",
                        "--outdir",
                        str(conv_dir),
                        str(artifact_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=True,
                )
                pdfs = list(conv_dir.glob("*.pdf"))
                if not pdfs:
                    return {"ok": False, "error": "LibreOffice produced no PDF"}
                imgs = _render_pdf_pages(pdfs[0], tmp_dir, max_pages, tile_scale_x=580)
                sheet = compose_contact_sheet(imgs)
                out_png.write_bytes(encode_png_rgb(sheet))
                return {
                    "ok": True,
                    "png_path": str(out_png),
                    "pages_rendered": len(imgs),
                    "render_backend": "soffice+pdftoppm",
                    "width": sheet.width,
                    "height": sheet.height,
                }

            qlmanage = shutil.which("qlmanage")
            if qlmanage:
                ql_dir = tmp_dir / "ql"
                ql_dir.mkdir()
                subprocess.run(
                    [qlmanage, "-t", "-s", "1200", "-o", str(ql_dir), str(artifact_path)],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=True,
                )
                ql_png = ql_dir / f"{artifact_path.name}.png"
                if not ql_png.is_file():
                    candidates = list(ql_dir.glob("*.png"))
                    if not candidates:
                        return {"ok": False, "error": f"qlmanage produced no PNG for {artifact_path}"}
                    ql_png = candidates[0]
                img = decode_png_rgb(ql_png.read_bytes())
                sheet = compose_contact_sheet([img], tile_max_w=1160)
                out_png.write_bytes(encode_png_rgb(sheet))
                return {
                    "ok": True,
                    "png_path": str(out_png),
                    "pages_rendered": 1,
                    "render_backend": "qlmanage-cover",
                    "note": "QuickLook cover preview; LibreOffice absent on host",
                    "width": sheet.width,
                    "height": sheet.height,
                }

            return {
                "ok": False,
                "error": "No PPTX renderer available (checked soffice, libreoffice, qlmanage)",
            }

        # PDF path: measure page count using single-page probe sizing or direct render at 580px
        # Render up to `max_pages` first at high clarity; re-tile single pages wider via -scale-to-x 1160.
        first_pass = _render_pdf_pages(artifact_path, tmp_dir, max_pages, tile_scale_x=580)
        if len(first_pass) == 1:
            single_dir = tmp_dir / "single"
            single_dir.mkdir()
            first_pass = _render_pdf_pages(artifact_path, single_dir, 1, tile_scale_x=1160)
        sheet = compose_contact_sheet(first_pass)
        out_png.write_bytes(encode_png_rgb(sheet))
        return {
            "ok": True,
            "png_path": str(out_png),
            "pages_rendered": len(first_pass),
            "render_backend": "pdftoppm",
            "width": sheet.width,
            "height": sheet.height,
        }


def build_blind_packages(
    manifest: dict,
    blind_dir: Path,
    seed: str = "sculta-gate1-blind-v1",
) -> Path:
    """Groups runs by `(task_id, provider)` and writes shuffled A/B/C PNG packages."""
    blind_dir.mkdir(parents=True, exist_ok=True)
    packages_dir = blind_dir / "packages"
    packages_dir.mkdir(parents=True, exist_ok=True)

    grouped: dict[tuple[str, str], list[dict]] = {}
    for run in manifest.get("runs", []):
        png_raw = run.get("contact_sheet_png") or ""
        if not png_raw:
            continue
        png_path = Path(png_raw)
        if not png_path.is_file():
            continue
        key = (run["task_id"], run["provider"])
        grouped.setdefault(key, []).append(run)

    tasks_meta = {t["id"]: t for t in manifest.get("tasks", [])}
    packages: list[dict] = []
    skipped: list[dict] = []

    for (task_id, provider), items in sorted(grouped.items()):
        # Ensure deterministic base order before shuffling
        ordered = sorted(items, key=lambda r: r["tool"])
        if len(ordered) < 2:
            skipped.append(
                {
                    "task_id": task_id,
                    "author_provider": provider,
                    "reason": f"only {len(ordered)} rendered candidate(s)",
                }
            )
            continue

        rng = random.Random(f"{seed}:{task_id}:{provider}")
        shuffled = list(ordered)
        rng.shuffle(shuffled)

        pkg_id = f"{task_id}__{provider}"
        pkg_dir = packages_dir / pkg_id
        pkg_dir.mkdir(parents=True, exist_ok=True)

        labels: dict[str, str] = {}
        candidate_paths: dict[str, str] = {}
        label_letters = [chr(ord("A") + idx) for idx in range(len(shuffled))]
        for label, rec in zip(label_letters, shuffled):
            dest_png = pkg_dir / f"candidate_{label}.png"
            shutil.copy2(Path(rec["contact_sheet_png"]), dest_png)
            labels[label] = rec["tool"]
            candidate_paths[label] = str(dest_png)

        task_info = tasks_meta.get(task_id, {})
        packages.append(
            {
                "package_id": pkg_id,
                "task_id": task_id,
                "category": task_info.get("category", ""),
                "format": task_info.get("format", ""),
                "theme": task_info.get("theme", ""),
                "prompt": task_info.get("prompt", ""),
                "min_pages": task_info.get("min_pages", 1),
                "required_terms": task_info.get("required_terms", []),
                "author_provider": provider,
                "labels": labels,
                "candidate_paths": candidate_paths,
            }
        )

    key_data = {
        "suite": manifest.get("suite"),
        "seed": seed,
        "packages": packages,
        "skipped": skipped,
    }
    key_path = blind_dir / "blind_key.json"
    key_path.write_text(json.dumps(key_data, indent=2) + "\n", encoding="utf-8")

    # Emit standalone review_sheet.html (completely anonymized, no tool names!)
    sections: list[str] = []
    for pkg in packages:
        cards_html = []
        for label, cpath in sorted(pkg["candidate_paths"].items()):
            rel_path = Path(cpath).relative_to(blind_dir)
            cards_html.append(
                f'<div class="cand"><div class="lbl">Candidate {html.escape(label)}</div>'
                f'<img src="{html.escape(str(rel_path))}" alt="Candidate {html.escape(label)}" /></div>'
            )
        sections.append(
            f'<section class="pkg">'
            f'<h2>{html.escape(pkg["task_id"])} · Author: {html.escape(pkg["author_provider"])} '
            f'({html.escape(pkg["format"])}, {html.escape(pkg["theme"])})</h2>'
            f'<p class="prompt">{html.escape(pkg["prompt"])}</p>'
            f'<div class="grid">{"".join(cards_html)}</div>'
            f"</section>"
        )

    sheet_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>Gate 1 Blind Visual Review Sheet</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", sans-serif; margin: 24px; background: #f8fafc; color: #0f172a; }}
  h1 {{ margin: 0 0 8px; }}
  .sub {{ color: #475569; margin-bottom: 24px; }}
  .pkg {{ background: #fff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 16px; margin-bottom: 24px; }}
  .pkg h2 {{ margin: 0 0 6px; font-size: 16px; }}
  .prompt {{ color: #334155; font-size: 13px; margin: 0 0 14px; }}
  .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 14px; }}
  .cand {{ border: 1px solid #e2e8f0; border-radius: 8px; padding: 10px; background: #f8fafc; }}
  .lbl {{ font-weight: 700; font-size: 13px; margin-bottom: 8px; }}
  .cand img {{ width: 100%; height: auto; border-radius: 4px; display: block; }}
</style>
</head>
<body>
<h1>Gate 1 Blind Visual Review Sheet</h1>
<p class="sub">Packages: {len(packages)} · Tool identities anonymized as A / B / C.</p>
{''.join(sections)}
</body>
</html>
"""
    (blind_dir / "review_sheet.html").write_text(sheet_html, encoding="utf-8")
    return key_path
