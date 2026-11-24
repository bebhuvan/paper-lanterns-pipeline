"""Optical DPI triage, JBIG2 risk detection, and immutable 300-400 DPI scan rendering via PyMuPDF."""

from __future__ import annotations

import copy
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf as fitz
from PIL import Image

from lanterns.core.hashes import sha256_bytes, sha256_file
from lanterns.core.unicode_norm import strip_scanline_markers

INK_DARK_THRESHOLD = 175
BLANK_GLOBAL_INK_MAX = 0.0025
BLANK_LOCAL_TILE_MAX = 0.035
BLANK_FINE_PEAK_MAX = 0.030
NON_UPRIGHT_ORIENTATIONS: frozenset[str] = frozenset({"rotated_cw_90", "rotated_ccw_90", "upside_down"})


@dataclass(frozen=True)
class PagePreflight:
    page_number: int
    width_pt: float
    height_pt: float
    witness_text: str
    witness_char_count: int
    global_ink_ratio: float
    max_tile_ink_ratio: float
    is_blank_or_tissue: bool
    uses_jbig2: bool
    is_mrc_derivative: bool
    source_page_sha256: str
    render_px: tuple[int, int] = (0, 0)
    native_optical_dpi: float | None = None
    spread_gutter_x: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "page_number": self.page_number,
            "width_pt": round(self.width_pt, 2),
            "height_pt": round(self.height_pt, 2),
            "witness_char_count": self.witness_char_count,
            "global_ink_ratio": round(self.global_ink_ratio, 6),
            "max_tile_ink_ratio": round(self.max_tile_ink_ratio, 6),
            "is_blank_or_tissue": self.is_blank_or_tissue,
            "uses_jbig2": self.uses_jbig2,
            "is_mrc_derivative": self.is_mrc_derivative,
            "source_page_sha256": self.source_page_sha256,
            "render_px": list(self.render_px),
            "native_optical_dpi": round(self.native_optical_dpi, 1) if self.native_optical_dpi else None,
            "spread_gutter_x": self.spread_gutter_x,
        }


def _safe_xref_key(doc: Any, xref: int, key: str) -> tuple[str, str]:
    try:
        return doc.xref_get_key(xref, key)
    except ValueError:
        return ("null", "null")


def _xref_uses_jbig2(doc: Any, xref: int, visited: set[int] | None = None) -> bool:
    """Return True when `xref` or any linked `/SMask` or 1-bit `/Mask` stream uses `/JBIG2Decode`."""
    seen = visited if visited is not None else set()
    if xref <= 0 or xref in seen:
        return False
    seen.add(xref)
    if "JBIG2Decode" in str(_safe_xref_key(doc, xref, "Filter")[1] or ""):
        return True
    for mask_key in ("SMask", "Mask"):
        kind, mask_val = _safe_xref_key(doc, xref, mask_key)
        if kind == "xref" and mask_val:
            head = str(mask_val).split()[0]
            if head.isdigit() and _xref_uses_jbig2(doc, int(head), seen):
                return True
    return False


def _xref_has_1bit_mask(doc: Any, xref: int, visited: set[int] | None = None) -> bool:
    seen = visited if visited is not None else set()
    if xref <= 0 or xref in seen:
        return False
    seen.add(xref)
    for mask_key in ("SMask", "Mask"):
        kind, mask_val = _safe_xref_key(doc, xref, mask_key)
        if kind == "xref" and mask_val:
            head = str(mask_val).split()[0]
            if head.isdigit():
                mx = int(head)
                filt_val = str(_safe_xref_key(doc, mx, "Filter")[1] or "")
                bpc_val = str(_safe_xref_key(doc, mx, "BitsPerComponent")[1] or "").strip()
                if bpc_val == "1" or "JBIG2Decode" in filt_val or "CCITTFaxDecode" in filt_val:
                    return True
                if _xref_has_1bit_mask(doc, mx, seen):
                    return True
    return False


def _top_layer_uses_jbig2(page: Any, xref: int) -> bool:
    """Backward-compatible wrapper checking JBIG2 across `xref` and its masks."""
    return _xref_uses_jbig2(page.parent, xref)


def _grid_union_coverage(rasters: list[dict[str, Any]], rect: Any, bins: int = 20) -> float:
    w_pt = max(1.0, float(rect.width))
    h_pt = max(1.0, float(rect.height))
    x0_base, y0_base = float(rect.x0), float(rect.y0)
    covered: set[tuple[int, int]] = set()
    for r in rasters:
        bx0, by0, bx1, by1 = r["bbox"]
        gx0 = max(0, min(bins, int((bx0 - x0_base) / w_pt * bins)))
        gy0 = max(0, min(bins, int((by0 - y0_base) / h_pt * bins)))
        gx1 = max(gx0, min(bins, int(((bx1 - x0_base) / w_pt * bins) + 0.999)))
        gy1 = max(gy0, min(bins, int(((by1 - y0_base) / h_pt * bins) + 0.999)))
        for gx in range(gx0, gx1):
            for gy in range(gy0, gy1):
                covered.add((gx, gy))
    return len(covered) / float(bins * bins)


def _extract_page_rasters(page: Any) -> tuple[list[dict[str, Any]], set[int]]:
    rect = page.rect
    rot_mat = getattr(page, "rotation_matrix", None)
    rot_swapped = (int(getattr(page, "rotation", 0) or 0) % 180) == 90
    page_area_pt = max(1.0, float(rect.width)) * max(1.0, float(rect.height))
    infos = page.get_image_info(xrefs=True) or []
    rasters: list[dict[str, Any]] = []
    all_xrefs: set[int] = set()
    for img_tup in page.get_images(full=True) or []:
        if img_tup and int(img_tup[0] or 0) > 0:
            all_xrefs.add(int(img_tup[0]))
        if len(img_tup) > 1 and int(img_tup[1] or 0) > 0:
            all_xrefs.add(int(img_tup[1]))
    for info in infos:
        iw, ih = int(info.get("width") or 0), int(info.get("height") or 0)
        xref = int(info.get("xref") or 0)
        if xref > 0:
            all_xrefs.add(xref)
        bbox = info.get("bbox") or (0, 0, 0, 0)
        disp = fitz.Rect(bbox) * rot_mat if rot_mat is not None else fitz.Rect(bbox)
        cx0, cy0 = max(float(rect.x0), float(disp.x0)), max(float(rect.y0), float(disp.y0))
        cx1, cy1 = min(float(rect.x1), float(disp.x1)), min(float(rect.y1), float(disp.y1))
        bw, bh = max(0.0, cx1 - cx0), max(0.0, cy1 - cy0)
        if iw > 0 and ih > 0 and bw > 1.0 and bh > 1.0:
            tr = info.get("transform")
            cm_swapped = (
                isinstance(tr, (list, tuple))
                and len(tr) >= 4
                and abs(float(tr[1])) > abs(float(tr[0]))
                and abs(float(tr[2])) > abs(float(tr[3]))
            )
            eff_w, eff_h = (ih, iw) if (cm_swapped ^ rot_swapped) else (iw, ih)
            dpi_x = eff_w / max(bw / 72.0, 1.0 / 72.0)
            dpi_y = eff_h / max(bh / 72.0, 1.0 / 72.0)
            rasters.append(
                {
                    "width_px": eff_w,
                    "height_px": eff_h,
                    "bbox": (cx0, cy0, cx1, cy1),
                    "area_pt": bw * bh,
                    "area_ratio": (bw * bh) / page_area_pt,
                    "optical_dpi": max(dpi_x, dpi_y),
                    "bpc": int(info.get("bpc") or 8),
                    "xref": xref,
                }
            )
    return rasters, all_xrefs


def inspect_page_optical_dpi(page: Any) -> dict[str, Any]:
    """Inspect embedded raster images on `page` for true optical DPI, strip tiles, MRC layers, and JBIG2 risk."""
    rasters, all_xrefs = _extract_page_rasters(page)
    uses_jbig2 = any(_xref_uses_jbig2(page.parent, xr) for xr in all_xrefs)
    spanning = [r for r in rasters if r["area_ratio"] >= 0.45]
    if not spanning:
        if not rasters or _grid_union_coverage(rasters, page.rect) < 0.45:
            return {
                "has_full_page_scan": False,
                "native_long_px": None,
                "optical_dpi": None,
                "is_mrc_derivative": False,
                "is_bitonal_1bit": False,
                "uses_jbig2": uses_jbig2,
            }
        high_tiles = [r for r in rasters if r["bpc"] > 1] or rasters
        tot_area = sum(r["area_pt"] for r in high_tiles) or 1.0
        weighted_dpi = sum(r["optical_dpi"] * r["area_pt"] for r in high_tiles) / tot_area
        pt_long = max(1.0, float(page.rect.width), float(page.rect.height))
        has_tile_mask = any(r["bpc"] > 1 and _xref_has_1bit_mask(page.parent, r["xref"]) for r in rasters)
        is_mrc_tiled = has_tile_mask or (
            any(r["bpc"] == 1 for r in rasters) and any(r["bpc"] > 1 for r in rasters)
        )
        return {
            "has_full_page_scan": True,
            "native_long_px": round(weighted_dpi * (pt_long / 72.0)),
            "optical_dpi": round(float(weighted_dpi), 1),
            "is_mrc_derivative": is_mrc_tiled,
            "is_bitonal_1bit": all(r["bpc"] == 1 for r in rasters),
            "uses_jbig2": uses_jbig2,
        }

    high_bpc = [s for s in spanning if s["bpc"] > 1]
    best = max(high_bpc or spanning, key=lambda s: s["width_px"] * s["height_px"])
    has_mask = any(_xref_has_1bit_mask(page.parent, s["xref"]) for s in spanning)
    has_1bit_mask = has_mask or any(s["bpc"] == 1 for s in spanning)
    low_res_bg = any(s["bpc"] > 1 and s["optical_dpi"] < 190 for s in spanning)
    top_sharp = spanning[-1]["bpc"] > 1 and spanning[-1]["optical_dpi"] >= 240 and not uses_jbig2 and not has_mask
    is_mrc = (len(spanning) >= 2 and (has_1bit_mask or low_res_bg) and not top_sharp) or (bool(high_bpc) and has_mask)

    return {
        "has_full_page_scan": True,
        "native_long_px": max(best["width_px"], best["height_px"]),
        "optical_dpi": round(float(best["optical_dpi"]), 1),
        "is_mrc_derivative": is_mrc,
        "is_bitonal_1bit": all(s["bpc"] == 1 for s in spanning),
        "uses_jbig2": uses_jbig2,
    }


def compute_optimal_render_zoom(
    page: Any,
    *,
    dpi: int = 350,
    min_long_px: int = 2400,
    max_long_px: int = 3800,
) -> tuple[float, dict[str, Any]]:
    """Compute `(zoom, optical_info)` rendering scans crisply at 300-400 DPI without resampling blur."""
    clamped_dpi = max(150, min(450, int(dpi)))
    rect = page.rect
    pt_long = max(1.0, float(rect.width), float(rect.height))
    is_landscape = float(rect.width) > float(rect.height) * 1.12
    eff_max_px = max(max_long_px, 4200) if is_landscape else max_long_px

    opt = inspect_page_optical_dpi(page)
    native_long_px = opt.get("native_long_px")
    if native_long_px:
        if native_long_px >= min_long_px:
            target_long_px = min(float(eff_max_px), float(native_long_px))
        else:
            requested_px = pt_long * (clamped_dpi / 72.0)
            target_long_px = min(float(eff_max_px), max(float(native_long_px), requested_px))
        return max(0.25, target_long_px / pt_long), opt

    requested_px = pt_long * (clamped_dpi / 72.0)
    return max(0.25, min(float(eff_max_px), requested_px) / pt_long), opt


def _paper_dark_cutoff(gray_inner: Image.Image) -> int:
    hist = gray_inner.histogram()
    target = int((sum(hist) or 1) * 0.90)
    acc = 0
    p90 = 255
    for val, count in enumerate(hist):
        acc += count
        if acc >= target:
            p90 = val
            break
    return max(40, min(INK_DARK_THRESHOLD, p90 - 42))


def _max_grid_ink_ratio(binary: Image.Image, iw: int, ih: int, grid: int) -> float:
    max_tile = 0.0
    tw, th = max(1, iw // grid), max(1, ih // grid)
    for gx in range(grid):
        for gy in range(grid):
            tile = binary.crop((gx * tw, gy * th, min(iw, (gx + 1) * tw), min(ih, (gy + 1) * th)))
            t_hist = tile.histogram()
            ratio = (t_hist[1] / max(1, tile.width * tile.height)) if len(t_hist) > 1 else 0.0
            if ratio > max_tile:
                max_tile = ratio
    return max_tile


def _measure_ink_metrics(image: Image.Image, grid: int = 8) -> tuple[float, float, float]:
    gray = image.convert("L")
    w, h = gray.size
    tx, ty = int(w * 0.05), int(h * 0.05)
    inner = gray.crop((tx, ty, max(tx + 1, w - tx), max(ty + 1, h - ty)))
    iw, ih = inner.size
    dark_cutoff = _paper_dark_cutoff(inner)
    binary = inner.point(lambda v: 1 if v < dark_cutoff else 0)
    hist = binary.histogram()
    global_ink = (hist[1] / max(1, iw * ih)) if len(hist) > 1 else 0.0
    return global_ink, _max_grid_ink_ratio(binary, iw, ih, grid), _max_grid_ink_ratio(binary, iw, ih, 32)


def measure_ink_density(image: Image.Image, grid: int = 8) -> tuple[float, float]:
    """Return `(global_ink_ratio, max_grid_tile_ink_ratio)` after 5% frame trim."""
    global_ink, max_tile, _ = _measure_ink_metrics(image, grid=grid)
    return global_ink, max_tile


def detect_two_page_spread_gutter(image: Image.Image) -> int | None:
    """Return normalized gutter `x` (`430..570`) when `image` is a 2-page facing landscape spread, else `None`."""
    w, h = image.size
    if w < h * 1.18 or w < 300 or h < 200:
        return None
    ty = int(h * 0.10)
    band = image.convert("L").crop((0, ty, w, max(ty + 1, h - ty)))
    bins_x, bins_y = 200, 120
    thumb = band.resize((bins_x, bins_y), Image.Resampling.BILINEAR)
    cutoff = _paper_dark_cutoff(thumb)
    raw = thumb.tobytes()
    col_ink = [
        sum(1 for r in range(bins_y) if raw[r * bins_x + c] < cutoff) / float(bins_y)
        for c in range(bins_x)
    ]
    left_mean = sum(col_ink[20:82]) / 62.0
    right_mean = sum(col_ink[118:180]) / 62.0
    if max(left_mean, right_mean) < 0.015 or min(left_mean, right_mean) < 0.002:
        return None
    body_ref = max(min(left_mean, right_mean), max(left_mean, right_mean) * 0.25)
    win = [
        (col_ink[max(0, i - 1)] + col_ink[i] + col_ink[min(bins_x - 1, i + 1)]) / 3.0
        for i in range(bins_x)
    ]
    center_min_idx = min(range(86, 115), key=lambda i: (round(win[i], 4), abs(i - 100)))
    if win[center_min_idx] <= min(0.010, body_ref * 0.18):
        return center_min_idx * 5
    left_valley = min(win[84:97])
    right_valley = min(win[104:117])
    if left_valley <= min(0.012, body_ref * 0.22) and right_valley <= min(0.012, body_ref * 0.22):
        spine_idx = max(range(86, 115), key=lambda i: (round(win[i], 4), -abs(i - 100)))
        return spine_idx * 5
    return None


def split_spread_two_halves(
    image_path: str | Path,
    gutter_x: int,
    work_dir: Path,
    tag: str,
    *,
    overlap_norm: int = 12,
) -> tuple[Path, Path, int, int]:
    """Crop a 2-page spread into verso (`0..left_x1`) and recto (`right_x0..1000`) PNG images."""
    work_dir.mkdir(parents=True, exist_ok=True)
    left_x1 = min(1000, max(450, int(gutter_x) + overlap_norm))
    right_x0 = max(0, min(550, int(gutter_x) - overlap_norm))
    left_p = work_dir / f"{tag}_spread_left.png"
    right_p = work_dir / f"{tag}_spread_right.png"
    with Image.open(image_path) as raw:
        w, h = raw.size
        raw.crop((0, 0, max(1, round(w * left_x1 / 1000.0)), h)).save(left_p, format="PNG")
        raw.crop((min(w - 1, round(w * right_x0 / 1000.0)), 0, w, h)).save(right_p, format="PNG")
    return left_p, right_p, left_x1, right_x0


def merge_two_page_spread_wires(
    left_wire: dict[str, Any],
    right_wire: dict[str, Any],
    *,
    left_x1: int,
    right_x0: int,
) -> dict[str, Any]:
    """Merge verso + recto `PageExtractWire` dicts back onto `[0..1000]` full-spread coordinates."""
    merged: list[dict[str, Any]] = []
    for blk in left_wire.get("blocks") or []:
        bc = copy.deepcopy(blk)
        box = bc.get("bbox") or [0, 0, 1000, 1000]
        x0 = round(int(box[0]) * left_x1 / 1000.0)
        x1 = round(int(box[2]) * left_x1 / 1000.0)
        bc["bbox"] = [max(0, min(999, x0)), int(box[1]), max(x0 + 1, min(1000, x1)), int(box[3])]
        bc["text"] = strip_scanline_markers(str(bc.get("text") or ""))
        merged.append(bc)

    r_span = max(1, 1000 - right_x0)
    for blk in right_wire.get("blocks") or []:
        bc = copy.deepcopy(blk)
        box = bc.get("bbox") or [0, 0, 1000, 1000]
        x0 = right_x0 + round(int(box[0]) * r_span / 1000.0)
        x1 = right_x0 + round(int(box[2]) * r_span / 1000.0)
        bc["bbox"] = [max(0, min(999, x0)), int(box[1]), max(x0 + 1, min(1000, x1)), int(box[3])]
        bc["text"] = strip_scanline_markers(str(bc.get("text") or ""))
        merged.append(bc)

    lf = str(left_wire.get("printed_folio") or "").strip()
    rf = str(right_wire.get("printed_folio") or "").strip()
    folio = f"{lf}-{rf}" if (lf and rf and lf != rf) else (lf or rf or None)
    warns = list(
        dict.fromkeys(["two_page_spread", *(left_wire.get("warning_codes") or []), *(right_wire.get("warning_codes") or [])])
    )
    return {
        "printed_folio": folio,
        "page_orientation": "upright",
        "warning_codes": warns,
        "blocks": merged,
    }


def render_upright_page_image(image_path: str | Path, orientation: str, out_path: Path) -> Path:
    """Rotate a sideways/inverted scan PNG upright for high-accuracy VLM re-extraction."""
    transpose_map = {
        "rotated_cw_90": Image.Transpose.ROTATE_90,
        "rotated_ccw_90": Image.Transpose.ROTATE_270,
        "upside_down": Image.Transpose.ROTATE_180,
    }
    if orientation not in transpose_map:
        raise ValueError(f"Unsupported non-upright orientation: {orientation!r}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(image_path) as raw:
        raw.transpose(transpose_map[orientation]).save(out_path, format="PNG")
    return out_path


def _inverse_project_single_bbox(box: list[int], orientation: str) -> list[int]:
    ux0, uy0, ux1, uy1 = [max(0, min(1000, int(v))) for v in box]
    if orientation == "rotated_cw_90":
        ox0, oy0, ox1, oy1 = 1000 - uy1, ux0, 1000 - uy0, ux1
    elif orientation == "rotated_ccw_90":
        ox0, oy0, ox1, oy1 = uy0, 1000 - ux1, uy1, 1000 - ux0
    elif orientation == "upside_down":
        ox0, oy0, ox1, oy1 = 1000 - ux1, 1000 - uy1, 1000 - ux0, 1000 - uy0
    else:
        return [ux0, uy0, ux1, uy1]
    return [min(999, ox0), min(999, oy0), max(min(999, ox0) + 1, ox1), max(min(999, oy0) + 1, oy1)]


_ORIENTATION_ORDER: tuple[str, ...] = ("upright", "rotated_cw_90", "upside_down", "rotated_ccw_90")


def _is_upright_frame_block(blk: dict[str, Any]) -> bool:
    if str(blk.get("type") or "") not in {"running_header", "folio", "heading"}:
        return False
    box = blk.get("bbox")
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        return True
    x0, y0, x1, y1 = float(box[0]), float(box[1]), float(box[2]), float(box[3])
    return (x1 - x0) >= (y1 - y0) or y1 <= 180.0 or y0 >= 820.0


def should_reextract_upright(wire_data: dict[str, Any]) -> str | None:
    """Return orientation requiring whole-page rotation unless page is upright with a sideways_table warning."""
    orient = str(wire_data.get("page_orientation") or "upright").strip()
    if orient not in NON_UPRIGHT_ORIENTATIONS:
        return None
    warnings = {str(w).strip() for w in (wire_data.get("warning_codes") or [])}
    if "sideways_table" in warnings:
        blocks = [b for b in (wire_data.get("blocks") or []) if isinstance(b, dict)]
        if any(_is_upright_frame_block(b) for b in blocks):
            return None
    return orient


def inverse_project_upright_wire_bboxes(wire_data: dict[str, Any], original_orientation: str) -> dict[str, Any]:
    """Map upright `0..1000` bboxes back onto the original scan leaf's coordinate frame."""
    out = copy.deepcopy(wire_data)
    for blk in out.get("blocks") or []:
        if isinstance(blk, dict) and isinstance(blk.get("bbox"), list) and len(blk["bbox"]) == 4:
            blk["bbox"] = _inverse_project_single_bbox(blk["bbox"], original_orientation)
    warns = list(out.get("warning_codes") or [])
    tag = f"auto_uprighted:{original_orientation}"
    if tag not in warns:
        warns.append(tag)
    second_orient = str(out.get("page_orientation") or "upright").strip()
    if second_orient == "upright":
        out["page_orientation"] = "upright"
    else:
        orig_step = _ORIENTATION_ORDER.index(original_orientation) if original_orientation in _ORIENTATION_ORDER else 0
        sec_step = _ORIENTATION_ORDER.index(second_orient) if second_orient in _ORIENTATION_ORDER else 0
        out["page_orientation"] = _ORIENTATION_ORDER[(orig_step + sec_step) % 4]
        warn2 = f"upright_retry_non_upright:{second_orient}"
        if warn2 not in warns:
            warns.append(warn2)
    out["warning_codes"] = warns
    return out


def _is_nearly_grayscale(img: Image.Image) -> bool:
    if img.mode == "L":
        return True
    thumb = img.convert("RGB").resize((min(120, img.width), min(120, img.height)), Image.Resampling.BILINEAR)
    raw = thumb.tobytes()
    total = len(raw) // 3
    if total == 0:
        return False
    colorful = 0
    for idx in range(0, len(raw), 3):
        if max(raw[idx], raw[idx + 1], raw[idx + 2]) - min(raw[idx], raw[idx + 1], raw[idx + 2]) > 12:
            colorful += 1
            if colorful > max(2, int(total * 0.015)):
                return False
    return True


def _compute_pdf_page_sig(doc: Any, page: Any, exp_w: int, exp_h: int) -> str:
    parts = [
        f"{exp_w}x{exp_h}:{page.rotation}:{tuple(round(v, 2) for v in page.rect)}".encode(),
        bytes(page.read_contents() or b""),
    ]
    xrefs: list[int] = []
    for img_tup in page.get_images(full=False) or []:
        for idx in (0, 1):
            if len(img_tup) > idx and int(img_tup[idx] or 0) > 0:
                xrefs.append(int(img_tup[idx]))
    for xr in xrefs:
        try:
            stream = doc.xref_stream(xr) or b""
            parts.append(sha256_bytes(stream).encode())
        except (RuntimeError, ValueError):
            parts.append(str(xr).encode())
    return sha256_bytes(b"|".join(parts))


def _page_sig_sidecar(out_png: Path) -> Path:
    return out_png.with_name(f".{out_png.stem}.sig")


def _cached_png_matches_zoom(out_png: Path, expected_w: int, expected_h: int, expected_sig: str | None = None) -> bool:
    if not out_png.is_file() or out_png.stat().st_size == 0:
        return False
    sig_path = _page_sig_sidecar(out_png)
    if expected_sig and sig_path.is_file():
        try:
            if sig_path.read_text(encoding="utf-8").strip() != expected_sig:
                return False
        except OSError:
            return False
    try:
        with Image.open(out_png) as existing:
            if abs(existing.width - expected_w) > 2 or abs(existing.height - expected_h) > 2:
                return False
            existing.load()
            return True
    except (OSError, SyntaxError, ValueError):
        return False


def inspect_and_render_page(
    pdf_path: str | Path,
    page_number: int,
    out_png: str | Path,
    *,
    dpi: int = 350,
    grayscale_if_monochrome: bool = True,
    out_witness_txt: str | Path | None = None,
    doc: Any | None = None,
    reuse_existing: bool = True,
) -> PagePreflight:
    """Render 1-based `page_number` to immutable PNG, record `source_page_sha256`, and run optical preflight."""
    out_png = Path(out_png)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    owns_doc = doc is None
    active_doc = fitz.open(pdf_path) if owns_doc else doc
    try:
        if page_number < 1 or page_number > active_doc.page_count:
            raise IndexError(f"Page {page_number} out of range 1..{active_doc.page_count}")
        page = active_doc[page_number - 1]
        witness_text = page.get_text("text", sort=True) or ""
        zoom, opt_info = compute_optimal_render_zoom(page, dpi=dpi)
        width_pt, height_pt = float(page.rect.width), float(page.rect.height)
        exp_w, exp_h = max(1, round(width_pt * zoom)), max(1, round(height_pt * zoom))
        page_sig = _compute_pdf_page_sig(active_doc, page, exp_w, exp_h)
        if reuse_existing and _cached_png_matches_zoom(out_png, exp_w, exp_h, expected_sig=page_sig):
            png_bytes = out_png.read_bytes()
            render_dims = (0, 0)
        else:
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
            pil_img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            if grayscale_if_monochrome and _is_nearly_grayscale(pil_img):
                pil_img = pil_img.convert("L")
            tmp_png = out_png.with_name(f".{out_png.name}.tmp-{os.getpid()}")
            try:
                pil_img.save(tmp_png, format="PNG")
                os.replace(tmp_png, out_png)
            finally:
                if tmp_png.exists():
                    tmp_png.unlink(missing_ok=True)
            sig_path = _page_sig_sidecar(out_png)
            tmp_sig = sig_path.with_name(f"{sig_path.name}.tmp-{os.getpid()}")
            try:
                tmp_sig.write_text(page_sig, encoding="utf-8")
                os.replace(tmp_sig, sig_path)
            finally:
                if tmp_sig.exists():
                    tmp_sig.unlink(missing_ok=True)
            png_bytes = out_png.read_bytes()
            render_dims = (int(pil_img.width), int(pil_img.height))
    finally:
        if owns_doc:
            active_doc.close()

    if out_witness_txt is not None:
        wpath = Path(out_witness_txt)
        wpath.parent.mkdir(parents=True, exist_ok=True)
        wpath.write_text(witness_text, encoding="utf-8")

    with Image.open(out_png) as img:
        if render_dims == (0, 0):
            render_dims = (int(img.width), int(img.height))
        global_ink, max_tile_ink, fine_peak_ink = _measure_ink_metrics(img)
        spread_gutter = detect_two_page_spread_gutter(img)

    clean_witness_chars = sum(1 for ch in witness_text if not ch.isspace())
    is_blank = (
        global_ink <= BLANK_GLOBAL_INK_MAX
        and max_tile_ink <= BLANK_LOCAL_TILE_MAX
        and fine_peak_ink <= BLANK_FINE_PEAK_MAX
        and clean_witness_chars < 12
    )
    return PagePreflight(
        page_number=page_number,
        width_pt=width_pt,
        height_pt=height_pt,
        witness_text=witness_text,
        witness_char_count=clean_witness_chars,
        global_ink_ratio=global_ink,
        max_tile_ink_ratio=max_tile_ink,
        is_blank_or_tissue=is_blank,
        uses_jbig2=bool(opt_info.get("uses_jbig2", False)),
        is_mrc_derivative=bool(opt_info.get("is_mrc_derivative", False)),
        source_page_sha256=sha256_bytes(png_bytes),
        render_px=render_dims,
        native_optical_dpi=opt_info.get("optical_dpi"),
        spread_gutter_x=spread_gutter,
    )


def crop_normalized_bbox(
    source_image_or_pdf: str | Path,
    bbox: list[int] | tuple[int, int, int, int],
    out_path: str | Path,
    *,
    page_number: int | None = None,
    dpi: int = 450,
    pad_norm: int = 10,
) -> Path:
    """Render an isolated `[x0, y0, x1, y1]` (`0..1000`) crop at 450 DPI for hotspot verification."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    x0 = max(0, int(bbox[0]) - pad_norm)
    y0 = max(0, int(bbox[1]) - pad_norm)
    x1 = min(1000, int(bbox[2]) + pad_norm)
    y1 = min(1000, int(bbox[3]) + pad_norm)
    if x1 <= x0 or y1 <= y0:
        raise ValueError(f"Invalid bbox for crop: {bbox}")

    src = Path(source_image_or_pdf)
    if src.suffix.lower() == ".pdf":
        if page_number is None:
            raise ValueError("page_number is required when cropping directly from a PDF")
        with fitz.open(src) as doc:
            page = doc[page_number - 1]
            rect = page.rect
            clip = fitz.Rect(
                rect.x0 + rect.width * (x0 / 1000.0),
                rect.y0 + rect.height * (y0 / 1000.0),
                rect.x0 + rect.width * (x1 / 1000.0),
                rect.y0 + rect.height * (y1 / 1000.0),
            )
            zoom = dpi / 72.0
            pix = page.get_pixmap(matrix=fitz.Matrix(zoom, zoom), clip=clip, alpha=False)
            img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
    else:
        with Image.open(src) as raw:
            w, h = raw.size
            img = raw.convert("RGB").crop(
                (int(w * x0 / 1000.0), int(h * y0 / 1000.0), int(w * x1 / 1000.0), int(h * y1 / 1000.0))
            )

    img.save(out, format="PNG")
    return out


def triage_pdf(pdf_path: str | Path, *, sample_pages: list[int] | None = None) -> dict[str, Any]:
    """Run optical DPI, OCR witness, MRC, and JBIG2 lossy-mask triage across a correspondence PDF."""
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF not found: {path}")
    pdf_sha = sha256_file(path)
    with fitz.open(path) as doc:
        total = int(doc.page_count)
        indices = (
            [p for p in sample_pages if 1 <= p <= total]
            if sample_pages
            else list(range(1, total + 1))
        )
        jbig2_pages: list[int] = []
        mrc_pages: list[int] = []
        ocr_pages = 0
        dpis: list[float] = []
        page_reports: list[dict[str, Any]] = []

        for pnum in indices:
            page = doc[pnum - 1]
            opt = inspect_page_optical_dpi(page)
            wit = (page.get_text("text", sort=True) or "").strip()
            if len(wit) >= 20:
                ocr_pages += 1
            if opt["uses_jbig2"]:
                jbig2_pages.append(pnum)
            if opt["is_mrc_derivative"]:
                mrc_pages.append(pnum)
            if opt["optical_dpi"] is not None:
                dpis.append(float(opt["optical_dpi"]))
            page_reports.append(
                {
                    "page_number": pnum,
                    "optical_dpi": opt["optical_dpi"],
                    "native_long_px": opt["native_long_px"],
                    "uses_jbig2": opt["uses_jbig2"],
                    "is_mrc_derivative": opt["is_mrc_derivative"],
                    "ocr_chars": len(wit),
                }
            )

    median_dpi = sorted(dpis)[len(dpis) // 2] if dpis else None
    recommended_dpi = 400 if (median_dpi and median_dpi >= 370) else 350
    warnings: list[str] = []
    if jbig2_pages:
        warnings.append(
            f"JBIG2 lossy-mask risk detected on {len(jbig2_pages)} page(s) (first: {jbig2_pages[:8]}); "
            "prefer raw camera JP2 originals via `fetch-archive` to prevent glyph substitution."
        )
    if median_dpi is not None and median_dpi < 200:
        warnings.append(f"Low optical scan DPI ({median_dpi:.1f} DPI); recommend `MEDIA_RESOLUTION_ULTRA_HIGH`.")

    return {
        "pdf_path": str(path),
        "source_pdf_sha256": pdf_sha,
        "total_pages": total,
        "inspected_pages": len(indices),
        "median_optical_dpi": median_dpi,
        "recommended_render_dpi": recommended_dpi,
        "ocr_layer_pages": ocr_pages,
        "jbig2_pages": jbig2_pages,
        "mrc_pages": mrc_pages,
        "warnings": warnings,
        "pages": page_reports,
    }


def pdf_page_count(pdf_path: str | Path) -> int:
    with fitz.open(pdf_path) as doc:
        return int(doc.page_count)


def compute_pdf_sha256(pdf_path: str | Path) -> str:
    return sha256_file(pdf_path)


_ALLOWED_SCAN_EXTS: frozenset[str] = frozenset({".png", ".webp", ".jpg", ".jpeg"})


def collect_existing_local_scans(scans_dir: Path) -> dict[int, str]:
    """Collect image-only `scans/page_NNNN.*` entries without deleting sibling non-image files."""
    found: dict[int, str] = {}
    if not scans_dir.is_dir():
        return found
    for img_p in sorted(scans_dir.glob("page_*.*")):
        if img_p.suffix.lower() in _ALLOWED_SCAN_EXTS:
            digits = "".join(ch for ch in img_p.stem if ch.isdigit())
            if digits:
                found[int(digits)] = f"scans/{img_p.name}"
    return found


def _write_scaled_bundled_scan(src_img: Image.Image, dest: Path, *, max_long_px: int, image_format: str | None) -> None:
    w, h = src_img.size
    if max(w, h) > max_long_px:
        scale = float(max_long_px) / float(max(w, h))
        src_img = src_img.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
    fmt = (image_format or "").lower()
    if fmt == "webp":
        src_img.save(str(dest), format="WEBP", quality=80)
    elif fmt in {"jpg", "jpeg"}:
        src_img.convert("RGB").save(str(dest), format="JPEG", quality=82, optimize=True)
    else:
        src_img.save(str(dest), format="PNG", optimize=True)


def _unlink_alt_scan_exts(scans_dir: Path, pnum: int, keep: Path) -> None:
    for old_alt in scans_dir.glob(f"page_{pnum:04d}.*"):
        if old_alt != keep and old_alt.suffix.lower() in _ALLOWED_SCAN_EXTS:
            old_alt.unlink()


def _copy_run_dir_scans(
    scans_dir: Path,
    run_dir: Path | None,
    bundled: dict[int, str],
    *,
    ext: str,
    image_format: str | None,
    max_long_px: int,
    overwrite: bool,
) -> set[int]:
    import shutil

    refreshed: set[int] = set()
    if run_dir is None:
        return refreshed
    for cand_sub in (run_dir / "renders", run_dir / "evidence" / "renders"):
        if not cand_sub.is_dir():
            continue
        for img_p in sorted(cand_sub.glob("page_*.*")):
            if img_p.suffix.lower() not in _ALLOWED_SCAN_EXTS:
                continue
            digits = "".join(ch for ch in img_p.stem if ch.isdigit())
            if not digits:
                continue
            pnum = int(digits)
            target_ext = ext if image_format else img_p.suffix.lower()
            dest = scans_dir / f"page_{pnum:04d}{target_ext}"
            if (overwrite and pnum not in refreshed) or not dest.exists():
                if overwrite:
                    _unlink_alt_scan_exts(scans_dir, pnum, dest)
                with Image.open(img_p) as im:
                    if max(im.size) <= max_long_px and target_ext == img_p.suffix.lower():
                        shutil.copy2(img_p, dest)
                    else:
                        _write_scaled_bundled_scan(im, dest, max_long_px=max_long_px, image_format=image_format or img_p.suffix.lstrip("."))
                refreshed.add(pnum)
            bundled[pnum] = f"scans/{dest.name}"
    return refreshed


def _render_missing_pdf_scans(
    scans_dir: Path,
    source_pdf: Path,
    missing: list[int],
    bundled: dict[int, str],
    *,
    ext: str,
    image_format: str | None,
    max_long_px: int,
    overwrite: bool,
) -> None:
    with fitz.open(source_pdf) as pdf_doc:
        for pnum in missing:
            if 1 <= pnum <= len(pdf_doc):
                pix = pdf_doc[pnum - 1].get_pixmap(dpi=150)
                dest = scans_dir / f"page_{pnum:04d}{ext}"
                if overwrite:
                    _unlink_alt_scan_exts(scans_dir, pnum, dest)
                im = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
                _write_scaled_bundled_scan(im, dest, max_long_px=max_long_px, image_format=image_format)
                bundled[pnum] = f"scans/{dest.name}"


def bundle_local_scans(
    page_numbers: set[int],
    total_pages: int,
    scans_dir: Path,
    *,
    run_dir: Path | None,
    source_pdf: Path | None,
    image_format: str | None = None,
    max_long_px: int = 1600,
    overwrite: bool = False,
) -> dict[int, str]:
    """Copy/downscale existing page scans or render compact 150-DPI previews from `source_pdf`."""
    ext = f".{image_format.lower().lstrip('.')}" if image_format else ".png"
    scans_dir.mkdir(parents=True, exist_ok=True)
    for stale_page_json in scans_dir.glob("page_*.json"):
        if stale_page_json.stem.removeprefix("page_").isdigit():
            stale_page_json.unlink()
    bundled = collect_existing_local_scans(scans_dir)
    refreshed = _copy_run_dir_scans(
        scans_dir,
        run_dir,
        bundled,
        ext=ext,
        image_format=image_format,
        max_long_px=max_long_px,
        overwrite=overwrite,
    )
    targets = page_numbers or set(range(1, total_pages + 1))
    has_pdf = source_pdf is not None and source_pdf.is_file()
    missing = sorted(targets - refreshed) if (overwrite and has_pdf) else sorted(targets - set(bundled))
    if missing and has_pdf and source_pdf is not None:
        _render_missing_pdf_scans(
            scans_dir,
            source_pdf,
            missing,
            bundled,
            ext=ext,
            image_format=image_format,
            max_long_px=max_long_px,
            overwrite=overwrite,
        )
    return bundled
