"""Normalize `PageExtractWire` observations into canonical `PageIR` and `BlockIR`.

Handles:
  - Diplomatic NFC normalization (`U+FB00..U+FB06` presentation ligatures only)
  - Stripping anti-recitation `[L01]`..`[L999]` scanline markers while preserving `\\n`
  - Constrained inline tag parsing into `(tagged_text, plain_text, list[StyleSpan])`
  - Clean two-column reading-order sorting ONLY when `two_column_left` / `two_column_right`
    appear, NEVER scrambling single-column right-aligned datelines or signatures
  - Canonicalizing `footnote.note_label` across numeric, symbol (`*`, `†`, `‡`), and alpha (`a`, `b`) registers
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable
import re
from typing import Any, cast

from lanterns.core.models import (
    BLOCK_ALIGNMENTS,
    BLOCK_TYPES,
    EPISTOLARY_TRANSITIONS,
    FURNITURE_BLOCK_TYPES,
    BlockAlignment,
    BlockIR,
    BlockType,
    EpistolaryTransition,
    FootnoteItem,
    PageIR,
    TableCell,
)
from lanterns.core.tags import (
    SYMBOL_NOTE_LABELS,
    book_uses_numeric_fnref,
    build_page_legacy_sup_map,
    extract_inline_markers,
    has_unescapable_html_entity,
    is_fraction_superscript_context,
    normalize_note_label,
    page_fnref_labels,
    parse_tagged_text,
    promote_bare_symbol_in_tagged,
    split_note_label_markers,
    split_tagged_cells_balanced,
    strip_constrained_tags,
)
from lanterns.core.unicode_norm import (
    CONTROL_CHARS_WARNING,
    is_binder_signature,
    is_valid_printed_folio,
    normalize_diplomatic_text,
    normalize_printed_folio,
    strip_control_chars,
    strip_scanline_markers,
    unescape_literal_newlines,
)
from lanterns.extraction.line_wraps import starts_lowercase
from lanterns.providers.base import clamp_wire_bboxes

_TYPO_FN_SYMBOLS = frozenset({"*", "**", "†", "††", "‡", "§", "‖", "¶", "★", "✱", "✳", "﹡", "＊", "☆", "⁎", "∗"})
_LEADING_PLAIN_SYMBOL_RE = re.compile(r"^\s*([*†‡§‖¶★✱✳﹡＊☆⁎∗]{1,2})\s+\S")
_LEADING_NOTE_MARKER_RE = re.compile(
    r"^\s*(?:<(?:sup|fnref)>\s*([*†‡§‖¶★✱✳﹡＊☆⁎∗]+|\d+|[a-zA-Z])\s*</(?:sup|fnref)>"
    r"|\(\s*([*†‡§‖¶★✱✳﹡＊☆⁎∗]+|\d+|[a-zA-Z])\s*\)"
    r"|\[\s*([*†‡§‖¶★✱✳﹡＊☆⁎∗]+|\d+|[a-zA-Z])\s*\]"
    r"|([*†‡§‖¶★✱✳﹡＊☆⁎∗]+|\d+[.)](?=\s)|[a-zA-Z]\)))\s*"
)
_LABEL_TAG_RE = re.compile(r"</?(?:fnref|sup|sub|i|b|sc|unclear)>", re.IGNORECASE)
_FOLIO_NUM_PREFIX_RE = re.compile(r"^(?:page|p\.?)\s*", re.IGNORECASE)
_UNNUMBERED_LEAF_TYPES = frozenset({"illustration", "facsimile_plate", "caption"})
_LINE_BREAK_EPISTOLARY_TYPES = frozenset(
    {"dateline", "salutation", "valediction", "signature", "address_block", "verse", "epigraph"}
)


_LEADING_FNREF_ECHO_RE = re.compile(
    r"^\s*(?:\(\s*<fnref>\s*([^<]+?)\s*</fnref>\s*\)|\[\s*<fnref>\s*([^<]+?)\s*</fnref>\s*\]|<fnref>\s*([^<]+?)\s*</fnref>\.?)\s*"
)


def _strip_leading_fnref_echo(
    tagged_text: str,
    note_label: str | None,
    *,
    continues_from_prev: bool = False,
) -> tuple[str, str | None]:
    """Strip a redundant leading `<fnref>...</fnref>` label echo into `note_label` while preserving nested inline `<fnref>`s."""
    if continues_from_prev or "<fnref>" not in tagged_text:
        return tagged_text, note_label
    m = _LEADING_FNREF_ECHO_RE.match(tagged_text)
    if not m:
        return tagged_text, note_label
    echo_norm = normalize_note_label(next((g for g in m.groups() if g), ""))
    rest = tagged_text[m.end() :].lstrip()
    if not echo_norm or not rest or not strip_constrained_tags(rest).strip():
        return tagged_text, note_label
    if note_label and echo_norm not in split_note_label_markers(note_label):
        return tagged_text, note_label
    return rest, (note_label or echo_norm)


def canonicalize_footnote_label(
    note_label: str | None,
    plain_text: str,
    tagged_text: str = "",
    *,
    continues_from_prev: bool = False,
) -> str | None:
    """Return bare canonical `note_label` (`'1'`, `'*'`, `'†'`, `'a'`), or `None` for continuations."""
    if continues_from_prev and not note_label:
        return None
    bare = _LABEL_TAG_RE.sub("", normalize_diplomatic_text(str(note_label or ""))).strip().strip("\"'“”‘’")
    bare = normalize_note_label(bare.strip("()[]").rstrip("."))
    txt = (plain_text or "").strip()
    m_sym = _LEADING_PLAIN_SYMBOL_RE.match(txt)
    if m_sym and not txt.startswith("* *"):
        lead_sym = normalize_note_label(m_sym.group(1))
        if not bare or (bare != lead_sym and not bare.isdigit()):
            return lead_sym
    if bare:
        return bare
    if not continues_from_prev and (tagged_text or txt):
        m_lead = _LEADING_NOTE_MARKER_RE.match(tagged_text or txt)
        if m_lead:
            inferred = next((g for g in m_lead.groups() if g), "").strip("().[] ")
            return normalize_note_label(inferred) or None
    return None


def _clamp_axis_pair(lo: int, hi: int) -> tuple[int, int]:
    a, b = min(lo, hi), max(lo, hi)
    if b > a:
        return a, b
    return (a, a + 1) if b < 1000 else (999, 1000)


def _normalize_bbox(raw_bbox: Any) -> list[int]:
    if isinstance(raw_bbox, list) and len(raw_bbox) == 4:
        vals = [max(0, min(1000, int(v))) for v in raw_bbox]
        x0, x1 = _clamp_axis_pair(vals[0], vals[2])
        y0, y1 = _clamp_axis_pair(vals[1], vals[3])
        return [x0, y0, x1, y1]
    return [0, 0, 1000, 1000]


def _two_column_axis_vote(blocks: list[BlockIR]) -> str | None:
    left = [b for b in blocks if b.alignment == "two_column_left" and b.bbox != [0, 0, 1000, 1000]]
    right = [b for b in blocks if b.alignment == "two_column_right" and b.bbox != [0, 0, 1000, 1000]]
    if len(left) < 2 or len(right) < 2:
        return None
    mx_l = sum((b.bbox[0] + b.bbox[2]) / 2 for b in left) / len(left)
    mx_r = sum((b.bbox[0] + b.bbox[2]) / 2 for b in right) / len(right)
    my_l = sum((b.bbox[1] + b.bbox[3]) / 2 for b in left) / len(left)
    my_r = sum((b.bbox[1] + b.bbox[3]) / 2 for b in right) / len(right)
    if (my_r - my_l) > 220 and (my_r - my_l) > abs(mx_r - mx_l) * 1.5:
        return "transposed"
    if (mx_r - mx_l) > 220 and (mx_r - mx_l) > abs(my_r - my_l) * 1.5:
        return "upright"
    return None


def _single_line_aspect_counts(blocks: list[BlockIR]) -> tuple[int, int]:
    upright_lines, transposed_lines = 0, 0
    for blk in blocks:
        if blk.bbox == [0, 0, 1000, 1000] or "\n" in blk.plain_text:
            continue
        if blk.type in {"running_header", "folio", "margin_note", "illustration", "facsimile_plate", "table_row"}:
            continue
        if not (20 <= len(blk.plain_text.strip()) <= 95):
            continue
        w = max(1, blk.bbox[2] - blk.bbox[0])
        h = max(1, blk.bbox[3] - blk.bbox[1])
        if w > h * 2.5 and w >= 150:
            upright_lines += 1
        elif h > w * 2.5 and h >= 150:
            transposed_lines += 1
    return upright_lines, transposed_lines


def _strip_aspect_counts(blocks: list[BlockIR]) -> tuple[int, int]:
    upright_strips, transposed_strips = 0, 0
    for blk in blocks:
        if blk.bbox == [0, 0, 1000, 1000] or len(blk.bbox) != 4:
            continue
        if blk.type in {"running_header", "folio", "margin_note", "illustration", "facsimile_plate", "table_row"}:
            continue
        w = max(1, blk.bbox[2] - blk.bbox[0])
        h = max(1, blk.bbox[3] - blk.bbox[1])
        if h <= 200 and w >= 250 and w >= h * 2.0:
            upright_strips += 1
        elif w <= 200 and h >= 250 and h >= w * 2.0:
            transposed_strips += 1
    return upright_strips, transposed_strips


def _is_unambiguously_upright_furniture(blk: BlockIR) -> bool:
    if len(blk.bbox) != 4 or blk.bbox == [0, 0, 1000, 1000]:
        return False
    x0, y0, x1, y1 = blk.bbox
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    if blk.type == "running_header":
        return y1 <= 200 and w > h * 1.5
    if blk.type == "folio":
        return (y1 <= 160 or y0 >= 840) and w >= h
    return False


def _furniture_axis_vote(blocks: list[BlockIR]) -> tuple[int, int]:
    upright_furn, transposed_furn = 0, 0
    for blk in blocks:
        if blk.bbox == [0, 0, 1000, 1000] or len(blk.bbox) != 4:
            continue
        x0, y0, x1, y1 = blk.bbox
        w, h = max(1, x1 - x0), max(1, y1 - y0)
        if blk.type == "running_header":
            if y1 <= 200 and w > h * 1.5:
                upright_furn += 1
            elif x1 <= 200 and h > w * 1.5:
                transposed_furn += 1
        elif blk.type == "footnote":
            if y0 >= 550 and w >= 150 and w > h * 1.5:
                upright_furn += 1
            elif x0 >= 550 and h >= 150 and h > w * 1.5 and y0 < 400:
                transposed_furn += 1
        elif blk.type == "folio":
            if (y1 <= 160 or y0 >= 840) and (x1 > 180 and x0 < 820):
                upright_furn += 1
            elif (x1 <= 160 or x0 >= 840) and (180 < y0 < 820):
                transposed_furn += 1
    return upright_furn, transposed_furn


def _reading_order_axis_vote(blocks: list[BlockIR]) -> tuple[bool, bool]:
    seq = [
        b
        for b in blocks
        if b.bbox != [0, 0, 1000, 1000]
        and b.type not in {"margin_note", "illustration", "facsimile_plate", "folio", "running_header"}
        and b.alignment not in {"two_column_left", "two_column_right"}
    ]
    if len(seq) < 4:
        return False, False
    x0s = [b.bbox[0] for b in seq]
    y0s = [b.bbox[1] for b in seq]
    pairs = len(seq) - 1
    x_adv = sum(1 for i in range(pairs) if x0s[i + 1] - x0s[i] > 15)
    x_rev = sum(1 for i in range(pairs) if x0s[i + 1] - x0s[i] < -20)
    y_adv = sum(1 for i in range(pairs) if y0s[i + 1] - y0s[i] > 15)
    y_rev = sum(1 for i in range(pairs) if y0s[i + 1] - y0s[i] < -20)
    x_rng, y_rng = max(x0s) - min(x0s), max(y0s) - min(y0s)
    transposed = x_adv >= 3 and x_adv >= y_adv * 2 and x_rev <= 1 and x_rng >= 300 and y_rng <= 260
    upright = y_adv >= 3 and y_adv >= x_adv * 2 and y_rev <= 1 and y_rng >= 300 and x_rng <= 260
    return upright, transposed


_MIXED_AXIS_SKIP_TYPES = frozenset(
    {
        *FURNITURE_BLOCK_TYPES,
        "margin_note",
        "illustration",
        "facsimile_plate",
        "table_row",
        "table_caption",
        "ornamental_break",
    }
)


def _is_phantom_empty_block(blk: BlockIR) -> bool:
    if blk.type in FURNITURE_BLOCK_TYPES or blk.type in {"illustration", "facsimile_plate", "ornamental_break"}:
        return False
    if blk.plain_text.strip():
        return False
    if blk.type == "table_row" and blk.cells and any(c.text.strip() for c in blk.cells):
        return False
    if len(blk.bbox) != 4:
        return True
    return (blk.bbox[2] - blk.bbox[0]) <= 2 and (blk.bbox[3] - blk.bbox[1]) <= 2


def _detect_xy_leading_swap_indices(blocks: list[BlockIR]) -> set[int]:
    seq = [
        (i, b)
        for i, b in enumerate(blocks)
        if b.type not in _MIXED_AXIS_SKIP_TYPES and len(b.bbox) == 4 and b.bbox != [0, 0, 1000, 1000]
    ]
    hits: set[int] = set()
    for pos, (idx, b) in enumerate(seq):
        bx = b.bbox
        if not (bx[0] > bx[1] + 20 and bx[1] <= 250 and bx[3] > bx[0] and (bx[2] - bx[1]) >= 250):
            continue
        nxt = seq[pos + 1][1].bbox if pos + 1 < len(seq) else None
        prev_idx = seq[pos - 1][0] if pos > 0 else -1
        prv = seq[pos - 1][1].bbox if pos > 0 else None
        chain_next = (
            nxt is not None
            and nxt[3] > nxt[0]
            and nxt[0] > bx[0] + 10
            and nxt[0] >= bx[3] - 5
            and nxt[0] < bx[2] - 30
            and abs(bx[1] - nxt[1]) <= 30
            and abs(bx[2] - nxt[2]) <= 30
        )
        chain_prev = (
            prev_idx in hits
            and prv is not None
            and bx[0] > prv[0] + 10
            and bx[0] >= prv[3] - 5
            and abs(bx[1] - prv[1]) <= 30
            and abs(bx[2] - prv[2]) <= 30
        )
        if chain_next or chain_prev:
            hits.add(idx)
    return hits


def _detect_mixed_transpose_indices(blocks: list[BlockIR], skip_indices: set[int]) -> set[int]:
    cands = [
        (i, b)
        for i, b in enumerate(blocks)
        if i not in skip_indices
        and b.type not in _MIXED_AXIS_SKIP_TYPES
        and b.alignment not in {"two_column_left", "two_column_right"}
        and len(b.bbox) == 4
        and b.bbox != [0, 0, 1000, 1000]
    ]
    anchors = [
        (i, b)
        for i, b in cands
        if (b.bbox[2] - b.bbox[0]) <= 220 and (b.bbox[3] - b.bbox[1]) >= 280 and (b.bbox[3] - b.bbox[1]) >= (b.bbox[2] - b.bbox[0]) * 2.2
    ]
    if not anchors:
        return set()
    hits = {i for i, _ in anchors}
    y_lo = min(b.bbox[0] for _, b in anchors) - 200
    y_hi = max(b.bbox[2] for _, b in anchors) + 200
    for i, b in cands:
        w, h = b.bbox[2] - b.bbox[0], b.bbox[3] - b.bbox[1]
        if w >= 250 and w >= h * 2.0:
            continue
        if w <= 120 and h > w and y_lo <= b.bbox[0] and b.bbox[2] <= y_hi:
            hits.add(i)
    return hits


def _repair_mixed_axis_blocks(blocks: list[BlockIR]) -> tuple[list[BlockIR], bool]:
    xy_hits = _detect_xy_leading_swap_indices(blocks)
    tr_hits = _detect_mixed_transpose_indices(blocks, xy_hits)
    if not xy_hits and not tr_hits:
        return blocks, False
    out: list[BlockIR] = []
    for i, blk in enumerate(blocks):
        bx = blk.bbox
        if i in xy_hits:
            out.append(blk.model_copy(update={"bbox": _normalize_bbox([bx[1], bx[0], bx[2], bx[3]])}))
        elif i in tr_hits:
            out.append(blk.model_copy(update={"bbox": _normalize_bbox([bx[1], bx[0], bx[3], bx[2]])}))
        else:
            out.append(blk)
    return out, True


def repair_transposed_page_bboxes(blocks: list[BlockIR]) -> tuple[list[BlockIR], bool]:
    """Detect and repair page-wide `[y0, x0, y1, x1]` or mixed-axis per-block transposed bboxes."""
    valid = [b for b in blocks if len(b.bbox) == 4 and b.bbox != [0, 0, 1000, 1000]]
    if len(valid) < 2:
        return blocks, False
    two_col = _two_column_axis_vote(blocks)
    if two_col == "upright":
        return _repair_mixed_axis_blocks(blocks)
    up_lines, tr_lines = _single_line_aspect_counts(blocks)
    if up_lines > 0:
        return _repair_mixed_axis_blocks(blocks)
    up_strips, tr_strips = _strip_aspect_counts(blocks)
    if up_strips > 0:
        return _repair_mixed_axis_blocks(blocks)
    up_furn, tr_furn = _furniture_axis_vote(blocks)
    up_order, tr_order = _reading_order_axis_vote(blocks)
    if up_order and not tr_order:
        return _repair_mixed_axis_blocks(blocks)
    strong_content_tr = (
        two_col == "transposed"
        or (tr_lines >= 2 and up_lines == 0)
        or (tr_strips >= 2 and up_strips == 0)
        or tr_order
    )
    if up_furn > 0 and tr_furn == 0 and not strong_content_tr:
        return _repair_mixed_axis_blocks(blocks)
    ev_score = (
        int(tr_furn > up_furn)
        + int(tr_furn >= 2 and up_furn == 0)
        + int(tr_order)
        + int(tr_lines >= 1)
        + int(tr_lines >= 2 and up_lines == 0)
        + int(tr_strips >= 1)
        + int(tr_strips >= 2 and up_strips == 0)
    )
    if not (two_col == "transposed" or ev_score >= 3 or (ev_score >= 2 and (tr_furn > up_furn or tr_order or tr_lines >= 2))):
        return _repair_mixed_axis_blocks(blocks)
    swapped = [
        b
        if _is_unambiguously_upright_furniture(b)
        else (
            b.model_copy(update={"bbox": _normalize_bbox([b.bbox[1], b.bbox[0], b.bbox[3], b.bbox[2]])})
            if len(b.bbox) == 4 and b.bbox != [0, 0, 1000, 1000]
            else b
        )
        for b in blocks
    ]
    return swapped, True


def _parse_raw_cell_items(raw_cells: Any) -> list[TableCell]:
    if not isinstance(raw_cells, list) or not raw_cells:
        return []
    cells: list[TableCell] = []
    for item in raw_cells:
        if isinstance(item, dict):
            raw_cell_text = strip_scanline_markers(normalize_diplomatic_text(str(item.get("text") or "")))
            ctagged, _, _ = parse_tagged_text(raw_cell_text)
            cells.append(
                TableCell(
                    text=ctagged.strip(),
                    colspan=max(1, int(item.get("colspan") or 1)),
                    rowspan=max(1, int(item.get("rowspan") or 1)),
                )
            )
    return cells


def _normalize_cells(raw_cells: Any, btype: str) -> list[TableCell] | None:
    if btype != "table_row":
        return None
    cells = _parse_raw_cell_items(raw_cells)
    return cells or None


def _cells_from_table_tagged_text(tagged_text: str) -> list[TableCell] | None:
    if not tagged_text.strip():
        return None
    return [TableCell(text=cell_txt) for cell_txt in split_tagged_cells_balanced(tagged_text)]


def _column_divider_side(blk: BlockIR) -> str | None:
    if blk.alignment in {"two_column_left", "two_column_right"}:
        return blk.alignment
    if blk.type in FURNITURE_BLOCK_TYPES or len(blk.bbox) != 4 or blk.bbox == [0, 0, 1000, 1000]:
        return None
    stripped = blk.plain_text.strip()
    is_short_divider = len(stripped) <= 4 or (blk.type == "heading" and len(stripped) <= 24)
    if not is_short_divider:
        return None
    x0, _, x1, _ = blk.bbox
    if (x1 - x0) >= 420 or (x0 < 450 and x1 > 550):
        return None
    return "two_column_left" if (x0 + x1) / 2 < 500 else "two_column_right"


_MARGIN_HOST_TYPES = frozenset({"body", "editorial", "blockquote", "dateline"})


def _reindex_blocks(blocks: list[BlockIR], *, preserve_ids: bool = False) -> list[BlockIR]:
    final_blocks: list[BlockIR] = []
    for order_idx, blk in enumerate(blocks):
        updates: dict[str, Any] = {"reading_order": order_idx}
        if not preserve_ids:
            updates["block_id"] = f"p{blk.page_number:04d}-b{order_idx + 1:04d}"
        final_blocks.append(blk.model_copy(update=updates))
    return final_blocks


def _is_top_aligned_outer_margin(mn: BlockIR, host: BlockIR) -> bool:
    """Return True when `mn` sits in the left/right outer margin aligned with the top lines of `host`."""
    if mn.type != "margin_note" or host.type not in _MARGIN_HOST_TYPES:
        return False
    if len(mn.bbox) != 4 or len(host.bbox) != 4:
        return False
    if mn.bbox == [0, 0, 1000, 1000] or host.bbox == [0, 0, 1000, 1000]:
        return False
    if mn.bbox[2] - mn.bbox[0] <= 0 or host.bbox[2] - host.bbox[0] <= 0:
        return False
    if host.alignment in {"two_column_left", "two_column_right"}:
        return False
    outer_side = mn.bbox[2] <= host.bbox[0] + 25 or mn.bbox[0] >= host.bbox[2] - 25
    if not outer_side:
        return False
    dy_top = mn.bbox[1] - host.bbox[1]
    return -15 <= dy_top <= 30 and mn.bbox[3] <= host.bbox[3] + 18


def reorder_top_aligned_margin_notes(blocks: list[BlockIR], *, preserve_ids: bool = False) -> list[BlockIR]:
    """Place outer-margin dates/glosses aligned to the top of a prose block directly before that host block."""
    out: list[BlockIR] = []
    changed = False
    for blk in blocks:
        if out and _is_top_aligned_outer_margin(blk, out[-1]):
            host = out.pop()
            if host.epistolary_transition == "starts_new_letter" and blk.epistolary_transition == "none":
                blk = blk.model_copy(update={"epistolary_transition": "starts_new_letter"})
                host = host.model_copy(update={"epistolary_transition": "none"})
            out.append(blk)
            out.append(host)
            changed = True
        else:
            out.append(blk)
    return _reindex_blocks(out, preserve_ids=preserve_ids) if changed else blocks


def sort_two_column_blocks(blocks: list[BlockIR], *, preserve_ids: bool = False) -> list[BlockIR]:
    """Order `two_column_left` runs before `two_column_right` runs ONLY when explicit two-column alignments appear.

    Single-column pages (including right-aligned datelines, cascading valedictions, and signatures)
    are returned in their exact original sequence without modification.
    """
    if not any(b.alignment in {"two_column_left", "two_column_right"} for b in blocks):
        return blocks

    reordered: list[BlockIR] = []
    idx = 0
    total = len(blocks)
    while idx < total:
        if blocks[idx].alignment not in {"two_column_left", "two_column_right"}:
            reordered.append(blocks[idx])
            idx += 1
            continue
        end = idx
        while end < total and _column_divider_side(blocks[end]) is not None:
            end += 1
        while end > idx + 1 and blocks[end - 1].alignment not in {"two_column_left", "two_column_right"}:
            end -= 1
        col_slice = blocks[idx:end]
        left_col = sorted(
            (b for b in col_slice if _column_divider_side(b) == "two_column_left"),
            key=lambda b: (b.bbox[1], b.reading_order),
        )
        right_col = sorted(
            (b for b in col_slice if _column_divider_side(b) == "two_column_right"),
            key=lambda b: (b.bbox[1], b.reading_order),
        )
        reordered.extend(left_col)
        reordered.extend(right_col)
        idx = end

    return _reindex_blocks(reordered, preserve_ids=preserve_ids)


def _coerce_block_type(raw_type: Any) -> BlockType:
    val = str(raw_type or "body").strip()
    if val in BLOCK_TYPES:
        return cast(BlockType, val)
    return "body"


def _coerce_alignment(raw_align: Any) -> BlockAlignment:
    val = str(raw_align or "left").strip()
    if val in BLOCK_ALIGNMENTS:
        return cast(BlockAlignment, val)
    return "left"


def _coerce_transition(raw_trans: Any) -> EpistolaryTransition:
    val = str(raw_trans or "none").strip()
    if val in EPISTOLARY_TRANSITIONS:
        return cast(EpistolaryTransition, val)
    return "none"


def _resolve_heading_level(btype: str, raw_hl: Any) -> int | None:
    if btype != "heading":
        return None
    if isinstance(raw_hl, int) and 1 <= raw_hl <= 6:
        return int(raw_hl)
    return 2


def _build_single_block_ir(
    raw: dict[str, Any],
    *,
    idx: int,
    page_number: int,
    printed_folio: str | None,
    provider: str,
    model: str,
    harness: str,
    source_page_sha256: str,
) -> tuple[BlockIR, str | None]:
    btype = _coerce_block_type(raw.get("type"))
    alignment = _coerce_alignment(raw.get("alignment"))
    transition = _coerce_transition(raw.get("epistolary_transition"))
    cleaned_text = strip_scanline_markers(normalize_diplomatic_text(str(raw.get("text") or "")))
    canonical_tagged, plain_text, spans = parse_tagged_text(cleaned_text)

    eff_folio = printed_folio
    if btype == "folio" and eff_folio is None and plain_text.strip():
        cand = normalize_printed_folio(plain_text, page_number)
        if cand is not None:
            eff_folio = cand

    cells = _normalize_cells(raw.get("cells"), btype)
    if btype == "table_row" and cells is None and plain_text.strip():
        cells = _cells_from_table_tagged_text(canonical_tagged)
    if btype == "table_row" and cells and not plain_text.strip():
        canonical_tagged, plain_text, spans = parse_tagged_text(" | ".join(c.text for c in cells))
    elif btype != "table_row" and not plain_text.strip() and raw.get("cells"):
        extra_cells = _parse_raw_cell_items(raw.get("cells"))
        joined_non_table = " ".join(c.text for c in extra_cells if c.text)
        if joined_non_table:
            canonical_tagged, plain_text, spans = parse_tagged_text(joined_non_table)

    cont_prev = bool(raw.get("continues_from_prev", False))
    note_label = (
        canonicalize_footnote_label(raw.get("note_label"), plain_text, canonical_tagged, continues_from_prev=cont_prev)
        if btype in {"footnote", "margin_note"}
        else None
    )
    if btype == "footnote":
        stripped_tag, note_label = _strip_leading_fnref_echo(
            canonical_tagged, note_label, continues_from_prev=cont_prev
        )
        if stripped_tag != canonical_tagged:
            canonical_tagged, plain_text, spans = parse_tagged_text(stripped_tag)
    preserve_lb = bool(raw.get("line_breaks_preserved", False)) or (
        btype in _LINE_BREAK_EPISTOLARY_TYPES and ("\n" in canonical_tagged or btype in {"verse", "epigraph"})
    )
    blk = BlockIR(
        block_id=f"p{page_number:04d}-b{idx + 1:04d}",
        page_number=page_number,
        reading_order=idx,
        printed_folio=eff_folio,
        type=btype,
        bbox=_normalize_bbox(raw.get("bbox")),
        tagged_text=canonical_tagged,
        plain_text=plain_text,
        spans=spans,
        alignment=alignment,
        epistolary_transition=transition,
        line_breaks_preserved=preserve_lb,
        heading_level=_resolve_heading_level(btype, raw.get("heading_level")),
        note_label=note_label,
        continues_from_prev=cont_prev,
        continues_to_next=bool(raw.get("continues_to_next", False)),
        table_role=str(raw["table_role"]) if (btype == "table_row" and raw.get("table_role")) else None,
        cells=cells,
        provenance_provider=provider,
        provenance_model=model,
        provenance_harness=harness,
        source_page_sha256=source_page_sha256,
    )
    return blk, eff_folio


def _wrap_one_bare_symbol(tagged: str, sym: str) -> tuple[str, bool]:
    return promote_bare_symbol_in_tagged(tagged, sym, max_replacements=1)


def _promote_bare_symbol_callouts(blocks: list[BlockIR]) -> list[BlockIR]:
    """Promote attested page-local bare footnote symbols (`Chiapé*`) into canonical `<sup>*</sup>` spans."""
    attested: list[str] = []
    existing_sups: set[str] = set()
    for blk in blocks:
        if blk.type == "footnote" and not blk.continues_from_prev:
            for lbl in split_note_label_markers(blk.note_label):
                if lbl in _TYPO_FN_SYMBOLS and lbl not in attested:
                    attested.append(lbl)
        elif blk.type not in FURNITURE_BLOCK_TYPES and blk.type != "footnote":
            existing_sups.update(extract_inline_markers(blk.tagged_text))

    needed = [sym for sym in attested if sym not in existing_sups]
    if not needed:
        return blocks

    updated = list(blocks)
    for sym in needed:
        for i, blk in enumerate(updated):
            if blk.type in FURNITURE_BLOCK_TYPES or blk.type in {"footnote", "ornamental_break"}:
                continue
            new_tagged, hit = _wrap_one_bare_symbol(blk.tagged_text, sym)
            if hit:
                ct, cp, csp = parse_tagged_text(new_tagged)
                updated[i] = blk.model_copy(update={"tagged_text": ct, "plain_text": cp, "spans": csp})
                break
    return updated


def normalize_wire_to_page_ir(
    wire_data: dict[str, Any],
    *,
    page_number: int,
    source_page_sha256: str = "",
    provider: str = "",
    model: str = "",
    harness: str = "sdk",
    rescued: bool = False,
    cost_usd: float = 0.0,
    extra_warnings: list[str] | None = None,
) -> PageIR:
    """Convert raw `PageExtractWire` dict into a normalized `PageIR` with typed `BlockIR` records."""
    cleaned_wire, had_ctrl = strip_control_chars(wire_data)
    clamp_wire_bboxes(cleaned_wire)
    raw_folio = cleaned_wire.get("printed_folio")
    printed_folio = (
        normalize_printed_folio(normalize_diplomatic_text(str(raw_folio)), page_number)
        if raw_folio is not None
        else None
    )

    built_blocks: list[BlockIR] = []
    for raw_idx, raw in enumerate(cleaned_wire.get("blocks") or []):
        if not isinstance(raw, dict):
            continue
        blk, printed_folio = _build_single_block_ir(
            raw,
            idx=raw_idx,
            page_number=page_number,
            printed_folio=printed_folio,
            provider=provider,
            model=model,
            harness=harness,
            source_page_sha256=source_page_sha256,
        )
        if not _is_phantom_empty_block(blk):
            built_blocks.append(blk)

    if printed_folio is not None:
        built_blocks = [
            b.model_copy(update={"printed_folio": printed_folio}) if b.printed_folio != printed_folio else b
            for b in built_blocks
        ]

    warnings = list(cleaned_wire.get("warning_codes") or [])
    if had_ctrl and CONTROL_CHARS_WARNING not in warnings:
        warnings.append(CONTROL_CHARS_WARNING)
    for w in extra_warnings or []:
        if w not in warnings:
            warnings.append(w)

    repaired_blocks, _ = repair_transposed_page_bboxes(built_blocks)
    col_sorted = sort_two_column_blocks(repaired_blocks)
    margin_sorted = reorder_top_aligned_margin_notes(col_sorted, preserve_ids=False)
    ordered_blocks = _promote_bare_symbol_callouts(margin_sorted)
    return PageIR(
        page_number=page_number,
        printed_folio=printed_folio,
        page_orientation=str(cleaned_wire.get("page_orientation") or "upright"),
        warning_codes=warnings,
        failed_closed=False,
        failure_reason=None,
        source_page_sha256=source_page_sha256,
        blocks=ordered_blocks,
        provider=provider,
        model=model,
        harness=harness,
        rescued=rescued,
        cost_usd=round(float(cost_usd), 8),
    )


def _parse_arabic_folio(folio_text: str | None, page_number: int) -> int | None:
    if not folio_text or not is_valid_printed_folio(folio_text, page_number):
        return None
    stripped = folio_text.strip().strip(" []().—–-")
    cleaned = _FOLIO_NUM_PREFIX_RE.sub("", stripped).strip(" []().—–-")
    return int(cleaned) if cleaned.isascii() and cleaned.isdigit() else None


def _outlier_anchor_pnums(anchors: list[tuple[int, int]]) -> set[int]:
    bad: set[int] = set()
    n = len(anchors)
    if n < 3:
        return bad
    # Pass 1: Bracketed continuity check catches 1-3 consecutive misread anchors without blaming clean endpoints
    for l_idx in range(n - 2):
        p_l, f_l = anchors[l_idx]
        for r_idx in range(l_idx + 2, min(n, l_idx + 5)):
            p_r, f_r = anchors[r_idx]
            if f_l < f_r and (p_r - p_l) <= 16 and (f_r - f_l) == (p_r - p_l):
                for m_idx in range(l_idx + 1, r_idx):
                    p_m, f_m = anchors[m_idx]
                    if f_m != f_l + (p_m - p_l):
                        bad.add(p_m)
    rem = [a for a in anchors if a[0] not in bad]
    m = len(rem)
    if m < 3:
        return bad
    # Pass 2: Local 3-point monotonicity check over remaining anchors
    for i, (pnum, fv) in enumerate(rem):
        if 0 < i < m - 1:
            f_prev, f_next = rem[i - 1][1], rem[i + 1][1]
            if f_prev < f_next and (fv <= f_prev or fv >= f_next):
                bad.add(pnum)
        elif i == 0 and rem[1][1] < rem[2][1] and fv >= rem[1][1]:
            bad.add(pnum)
        elif i == m - 1 and rem[-3][1] < rem[-2][1] and fv <= rem[-2][1]:
            bad.add(pnum)
    return bad


def _book_uses_top_folios(pages: list[PageIR]) -> bool:
    top_n, bot_n = 0, 0
    for p in pages:
        if p.failed_closed:
            continue
        for b in p.blocks:
            if b.type == "folio" and len(b.bbox) == 4 and _parse_arabic_folio(b.plain_text, p.page_number) is not None:
                if b.bbox[1] < 250:
                    top_n += 1
                elif b.bbox[1] >= 850:
                    bot_n += 1
    return top_n >= 3 and top_n > bot_n * 2


def _has_grounded_arabic_folio(page: PageIR, fval: int, *, ignore_bottom_sig: bool = False) -> bool:
    return any(
        b.type == "folio"
        and _parse_arabic_folio(b.plain_text, page.page_number) == fval
        and not (ignore_bottom_sig and len(b.bbox) == 4 and b.bbox[1] >= 850)
        for b in page.blocks
    )


def _is_unnumbered_leaf(page: PageIR) -> bool:
    if "blank_page" in page.warning_codes:
        return True
    content = [b for b in page.blocks if b.type not in FURNITURE_BLOCK_TYPES]
    return not content or all(b.type in _UNNUMBERED_LEAF_TYPES for b in content)


def _set_page_folio(page: PageIR, folio_str: str | None) -> PageIR:
    upd_blocks = [
        b.model_copy(update={"printed_folio": folio_str}) if b.printed_folio != folio_str else b for b in page.blocks
    ]
    return page.model_copy(update={"printed_folio": folio_str, "blocks": upd_blocks})


def _is_contradicted_ungrounded_folio(
    pnum: int,
    fval: int,
    anchor_pnums: list[int],
    anchors: list[tuple[int, int]],
) -> bool:
    pos = bisect_right(anchor_pnums, pnum)
    left = anchors[pos - 1] if pos > 0 else None
    right = anchors[pos] if pos < len(anchors) else None
    if left is not None and right is not None and left[1] < right[1]:
        p_l, f_l = left
        p_r, f_r = right
        if (p_r - p_l) <= 16 and (f_r - f_l) == (p_r - p_l) and fval != f_l + (pnum - p_l):
            return True
        if fval <= f_l or fval >= f_r:
            return True
    if left is None and right is not None and fval >= right[1]:
        return True
    if right is None and left is not None and fval <= left[1]:
        return True
    return False


def solve_monotonic_folios(pages: list[PageIR]) -> list[PageIR]:
    """Sanitize invalid/ungrounded outlier folios and interpolate unnumbered gaps strictly via local brackets."""
    ignore_bottom_sig = _book_uses_top_folios(pages)
    sanitized: list[PageIR] = []
    for page in pages:
        if page.failed_closed or not page.printed_folio:
            sanitized.append(page)
            continue
        clean_folio = normalize_printed_folio(page.printed_folio, page.page_number)
        if clean_folio is None:
            sanitized.append(_set_page_folio(page, None))
            continue
        if clean_folio != page.printed_folio:
            page = _set_page_folio(page, clean_folio)
        fval = _parse_arabic_folio(page.printed_folio, page.page_number)
        if fval is not None and _is_unnumbered_leaf(page) and not _has_grounded_arabic_folio(
            page, fval, ignore_bottom_sig=ignore_bottom_sig
        ):
            sanitized.append(_set_page_folio(page, None))
            continue
        sanitized.append(page)

    raw_anchors = sorted(
        (p.page_number, fv)
        for p in sanitized
        if not p.failed_closed
        and (fv := _parse_arabic_folio(p.printed_folio, p.page_number)) is not None
        and _has_grounded_arabic_folio(p, fv, ignore_bottom_sig=ignore_bottom_sig)
    )
    outlier_pnums = _outlier_anchor_pnums(raw_anchors)
    anchors = [a for a in raw_anchors if a[0] not in outlier_pnums]
    if anchors:
        anchor_pnums = [pnum for pnum, _ in anchors]
        cleared: list[PageIR] = []
        for page in sanitized:
            fv = _parse_arabic_folio(page.printed_folio, page.page_number)
            if (
                not page.failed_closed
                and fv is not None
                and not _has_grounded_arabic_folio(page, fv, ignore_bottom_sig=ignore_bottom_sig)
                and _is_contradicted_ungrounded_folio(page.page_number, fv, anchor_pnums, anchors)
            ):
                cleared.append(_set_page_folio(page, None))
            else:
                cleared.append(page)
        sanitized = cleared

    obs = sorted(
        (p.page_number, fv)
        for p in sanitized
        if not p.failed_closed
        and p.page_number not in outlier_pnums
        and (fv := _parse_arabic_folio(p.printed_folio, p.page_number)) is not None
    )
    inferred_map: dict[int, str] = {}
    for (p_l, f_l), (p_r, f_r) in zip(obs, obs[1:]):
        if 1 < (p_r - p_l) <= 16 and (f_r - f_l) == (p_r - p_l):
            for p_i in range(p_l + 1, p_r):
                inferred_map[p_i] = str(f_l + (p_i - p_l))

    out: list[PageIR] = []
    for page in sanitized:
        if (
            not page.failed_closed
            and not page.printed_folio
            and not _is_unnumbered_leaf(page)
            and page.page_number in inferred_map
        ):
            out.append(_set_page_folio(page, inferred_map[page.page_number]))
        else:
            out.append(page)
    return out


def promote_page_symbol_callouts(
    pages: list[PageIR],
    *,
    protected_pages: set[int] | None = None,
) -> list[PageIR]:
    """Promote bare page-level symbol callouts (`*`, `†`, `‡`, ...) matching attested footnotes."""
    protected = frozenset(protected_pages or ())
    promoted_pages: list[PageIR] = []
    for page in pages:
        if page.failed_closed or page.page_number in protected:
            promoted_pages.append(page)
            continue
        existing_sups: set[str] = set()
        for blk in page.blocks:
            if blk.type not in FURNITURE_BLOCK_TYPES and blk.type != "footnote":
                existing_sups.update(extract_inline_markers(blk.tagged_text))
        syms = sorted(
            {
                normalize_note_label(b.note_label)
                for b in page.blocks
                if b.type == "footnote" and normalize_note_label(b.note_label) in SYMBOL_NOTE_LABELS
            }
            - existing_sups,
            key=len,
            reverse=True,
        )
        if not syms:
            promoted_pages.append(page)
            continue
        new_blocks: list[BlockIR] = []
        for blk in page.blocks:
            if blk.type in FURNITURE_BLOCK_TYPES:
                new_blocks.append(blk)
                continue
            own_lbl = normalize_note_label(blk.note_label) if blk.type == "footnote" else ""
            curr_tagged = blk.tagged_text
            changed = False
            for sym in syms:
                if sym == own_lbl:
                    continue
                curr_tagged, hit = promote_bare_symbol_in_tagged(curr_tagged, sym)
                changed = changed or hit
            if changed:
                t_str, p_str, sp_list = parse_tagged_text(curr_tagged)
                blk = blk.model_copy(update={"tagged_text": t_str, "plain_text": p_str, "spans": sp_list})
            new_blocks.append(blk)
        promoted_pages.append(page.model_copy(update={"blocks": new_blocks}))
    return promoted_pages


def propagate_page_folios(pages: list[PageIR]) -> list[PageIR]:
    """Propagate validated non-binder printed folios down onto blocks and infer missing page 1."""
    updated_pages: list[PageIR] = []
    for page in pages:
        folio = None if (page.printed_folio and is_binder_signature(page.printed_folio, page.page_number)) else page.printed_folio
        if not folio:
            folio = next(
                (
                    b.plain_text.strip()
                    for b in page.blocks
                    if b.type == "folio"
                    and b.plain_text.strip()
                    and not is_binder_signature(b.plain_text.strip(), page.page_number)
                ),
                None,
            )
        eff_blocks = [
            b
            if (b.printed_folio and not is_binder_signature(b.printed_folio, page.page_number))
            else b.model_copy(update={"printed_folio": folio})
            for b in page.blocks
        ]
        updated_pages.append(page.model_copy(update={"printed_folio": folio, "blocks": eff_blocks}))
    for idx, pg in enumerate(updated_pages[:-1]):
        if (
            not pg.printed_folio
            and (updated_pages[idx + 1].printed_folio or "").strip() == "2"
            and not _is_unnumbered_leaf(pg)
            and not any(b.type == "imprint" for b in pg.blocks)
            and any(
                b.type in {"body", "heading", "letter_header", "salutation", "dateline", "editorial", "blockquote", "verse"}
                for b in pg.blocks
            )
        ):
            eff_blks = [b.model_copy(update={"printed_folio": "1"}) for b in pg.blocks]
            updated_pages[idx] = pg.model_copy(update={"printed_folio": "1", "blocks": eff_blks})
    return updated_pages


def _reparse_block_entities(blk: BlockIR) -> BlockIR:
    updates: dict[str, Any] = {}
    needs_text = (
        "\\n" in blk.tagged_text
        or "\\n" in blk.plain_text
        or has_unescapable_html_entity(blk.tagged_text)
        or has_unescapable_html_entity(blk.plain_text)
    )
    if needs_text:
        ct, cp, csp = parse_tagged_text(unescape_literal_newlines(blk.tagged_text))
        updates["tagged_text"] = ct
        updates["plain_text"] = cp
        updates["spans"] = csp
    if blk.cells and any("\\n" in c.text or has_unescapable_html_entity(c.text) for c in blk.cells):
        updates["cells"] = [
            c.model_copy(update={"text": parse_tagged_text(unescape_literal_newlines(c.text))[0].strip()})
            if ("\\n" in c.text or has_unescapable_html_entity(c.text))
            else c
            for c in blk.cells
        ]
    elif blk.type == "table_row" and not blk.cells and (updates.get("plain_text") or blk.plain_text).strip():
        syn_cells = _cells_from_table_tagged_text(updates.get("tagged_text") or blk.tagged_text)
        if syn_cells:
            updates["cells"] = syn_cells
    return blk.model_copy(update=updates) if updates else blk


_COMPLETE_SENTENCE_SALUTATION_RE = re.compile(
    r"(?:[—–]|--)\s*[^\W\d_]+(?:"
    r"(?:\s+(?:[^\W\d_]|[,;:.!?()'\"“”‘’—–-])+){6,}[.!?][\"'”’)]*"
    r"|[\s\S]*?[.!?]\s+[^\W\d_]+(?:\s+(?:[^\W\d_]|[,;:.!?()'\"“”‘’—–-])+){4,}[,;:]"
    r")\s*$"
)
_CLOSER_OR_BOUNDARY_TYPES = frozenset(
    {"valediction", "signature", "postscript", "address_block", "ornamental_break", "editorial", "letter_header"}
)


def _promote_runin_sentence_salutations(blocks: list[BlockIR]) -> list[BlockIR]:
    non_furn = [(i, b) for i, b in enumerate(blocks) if b.type not in FURNITURE_BLOCK_TYPES and b.type != "footnote"]
    to_promote: set[int] = set()
    for pos, (orig_i, blk) in enumerate(non_furn):
        if blk.type != "salutation" or not _COMPLETE_SENTENCE_SALUTATION_RE.search(blk.plain_text):
            continue
        nxt = non_furn[pos + 1][1] if pos + 1 < len(non_furn) else None
        if nxt is None or nxt.epistolary_transition == "starts_new_letter" or nxt.type in _CLOSER_OR_BOUNDARY_TYPES:
            to_promote.add(orig_i)
    if not to_promote:
        return blocks
    return [
        b.model_copy(update={"type": "body", "line_breaks_preserved": False}) if i in to_promote else b
        for i, b in enumerate(blocks)
    ]


def _repair_page_geometry_and_entities(page: PageIR) -> PageIR:
    if page.failed_closed:
        return page
    normed = [
        b.model_copy(update={"bbox": _normalize_bbox(b.bbox)}) if _normalize_bbox(b.bbox) != b.bbox else b
        for b in page.blocks
        if not _is_phantom_empty_block(b)
    ]
    repaired_blks, was_transposed = repair_transposed_page_bboxes(normed)
    if was_transposed and any(b.alignment in {"two_column_left", "two_column_right"} for b in repaired_blks):
        repaired_blks = sort_two_column_blocks(repaired_blks, preserve_ids=True)
    repaired_blks = reorder_top_aligned_margin_notes(repaired_blks, preserve_ids=True)
    final_blks = _promote_runin_sentence_salutations([_reparse_block_entities(b) for b in repaired_blks])
    return page.model_copy(update={"blocks": final_blks})


def _infer_explicit_leading_note_label(tagged_text: str) -> str | None:
    if not tagged_text:
        return None
    m_lead = _LEADING_NOTE_MARKER_RE.match(tagged_text)
    if not m_lead:
        return None
    inferred = next((g for g in m_lead.groups() if g), "").strip("().[] ")
    return normalize_note_label(inferred) or None


def _repair_page_footnote_labels(
    page: PageIR,
    *,
    allow_legacy_sup: bool,
    locked_note_label_block_ids: frozenset[str] = frozenset(),
) -> PageIR:
    if page.failed_closed:
        return page
    page_callouts = {
        normalize_note_label(m)
        for blk in page.blocks
        if blk.type not in FURNITURE_BLOCK_TYPES and blk.type != "footnote"
        for m in extract_inline_markers(blk.tagged_text, allow_legacy_sup=allow_legacy_sup)
    }
    new_blocks: list[BlockIR] = []
    changed = False
    for blk in page.blocks:
        if blk.type != "footnote" or blk.block_id in locked_note_label_block_ids:
            new_blocks.append(blk)
            continue
        new_lbl = normalize_note_label(blk.note_label) if blk.note_label else blk.note_label
        if not new_lbl and not blk.continues_from_prev:
            new_lbl = _infer_explicit_leading_note_label(blk.tagged_text)
        elif new_lbl and new_lbl.isdigit() and new_lbl not in page_callouts:
            txt = (blk.plain_text or "").strip()
            m_sym = _LEADING_PLAIN_SYMBOL_RE.match(txt)
            if m_sym and not txt.startswith("* *"):
                sym_norm = normalize_note_label(m_sym.group(1))
                if sym_norm in page_callouts:
                    new_lbl = sym_norm
        new_tagged, new_lbl = _strip_leading_fnref_echo(
            blk.tagged_text, new_lbl, continues_from_prev=blk.continues_from_prev
        )
        upd: dict[str, Any] = {}
        if new_lbl != blk.note_label:
            upd["note_label"] = new_lbl
        if new_tagged != blk.tagged_text:
            ct, cp, csp = parse_tagged_text(new_tagged)
            upd.update({"tagged_text": ct, "plain_text": cp, "spans": csp})
        if upd:
            changed = True
            new_blocks.append(blk.model_copy(update=upd))
        else:
            new_blocks.append(blk)
    return page.model_copy(update={"blocks": new_blocks}) if changed else page


_OPEN_STREAM_TERM_RE = re.compile(r'[.!?…:;—–]["\'”’)\]\s]*$')
_QUOTE_INTRO_END_RE = re.compile(r'[:;—–-]["\'”’)\]\s]*$')
_TRAILING_HYPHEN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ][-‐⸗]$")
_NON_TEXT_FOOTNOTE_TAIL_TYPES = frozenset({"footnote", "ornamental_break", "illustration", "facsimile_plate", "caption"})
_FOOTNOTE_TAIL_STOP_TYPES = frozenset(
    {
        "heading",
        "letter_header",
        "table_caption",
        "table_row",
        "ornamental_break",
        "editorial",
    }
)
_DUAL_STREAM_MAIN_TYPES = frozenset({"body", "editorial", "blockquote", "list_item"})


def _ends_open_stream(blk: BlockIR) -> bool:
    if blk.continues_to_next:
        return True
    txt = blk.plain_text.strip() if blk.plain_text else ""
    if not txt:
        return False
    return not bool(_OPEN_STREAM_TERM_RE.search(txt))


def _reconcile_same_page_footnote_tail(page: PageIR) -> PageIR:
    if any(b.alignment in {"two_column_left", "two_column_right"} for b in page.blocks):
        return page
    content_idx = [i for i, b in enumerate(page.blocks) if b.type not in FURNITURE_BLOCK_TYPES and b.type != "margin_note"]
    first_fn_pos = next((pos for pos, i in enumerate(content_idx) if page.blocks[i].type == "footnote"), None)
    if first_fn_pos is None or first_fn_pos == 0:
        return page
    above_last = page.blocks[content_idx[first_fn_pos - 1]]
    if not above_last.continues_to_next:
        return page
    first_fn = page.blocks[content_idx[first_fn_pos]]
    fn_introduces_embedded = _ends_open_stream(first_fn) or bool(
        _QUOTE_INTRO_END_RE.search((first_fn.plain_text or "").strip())
    )
    tail_targets: set[int] = set()
    for i in content_idx[first_fn_pos + 1 :]:
        blk = page.blocks[i]
        if blk.type in _FOOTNOTE_TAIL_STOP_TYPES or (not fn_introduces_embedded and blk.epistolary_transition != "none"):
            break
        if blk.type not in _NON_TEXT_FOOTNOTE_TAIL_TYPES:
            tail_targets.add(i)
    if not tail_targets:
        return page
    updated = [
        b.model_copy(update={"type": "footnote", "note_label": None, "epistolary_transition": "none"})
        if i in tail_targets
        else b
        for i, b in enumerate(page.blocks)
    ]
    return page.model_copy(update={"blocks": updated})


def _find_dual_stream_split_pos(content: list[BlockIR], *, prev_fn_hyphen: bool = False) -> int | None:
    for k in range(len(content) - 1):
        bk, bk1 = content[k], content[k + 1]
        if bk.type not in _DUAL_STREAM_MAIN_TYPES:
            continue
        if bk1.epistolary_transition != "none" or bk1.type in _FOOTNOTE_TAIL_STOP_TYPES or bk1.type == "list_item":
            continue
        if not (bk1.continues_from_prev or starts_lowercase(bk1.plain_text)):
            continue
        gap = (bk1.bbox[1] - bk.bbox[3]) if (len(bk.bbox) == 4 and len(bk1.bbox) == 4) else 0
        clamped_bottom = len(bk.bbox) == 4 and len(bk1.bbox) == 4 and (bk.bbox[3] >= 998 or bk1.bbox[1] >= 998)
        if gap >= 12 or (clamped_bottom and (bk1.continues_from_prev or (prev_fn_hyphen and starts_lowercase(bk1.plain_text)))):
            return k
    return None


def _reconcile_cross_page_footnote_spill(page: PageIR, *, prev_fn_hyphen: bool = False) -> PageIR:
    if any(b.alignment in {"two_column_left", "two_column_right"} for b in page.blocks):
        return page
    content_idx = [i for i, b in enumerate(page.blocks) if b.type not in FURNITURE_BLOCK_TYPES and b.type != "margin_note"]
    content = [page.blocks[i] for i in content_idx]
    first_fn_pos = next((pos for pos, b in enumerate(content) if b.type == "footnote"), len(content))
    prefix = content[:first_fn_pos]
    if len(prefix) < 2:
        return page
    split_pos = _find_dual_stream_split_pos(prefix, prev_fn_hyphen=prev_fn_hyphen)
    if split_pos is None:
        return page
    main_tail_i = content_idx[split_pos]
    first_spill_i = content_idx[split_pos + 1]
    spill_set: set[int] = set()
    for i in content_idx[split_pos + 1 : first_fn_pos]:
        blk = page.blocks[i]
        if blk.epistolary_transition != "none" or blk.type in _FOOTNOTE_TAIL_STOP_TYPES:
            break
        if blk.type not in _NON_TEXT_FOOTNOTE_TAIL_TYPES:
            spill_set.add(i)
    if not spill_set:
        return page
    new_blocks: list[BlockIR] = []
    for i, blk in enumerate(page.blocks):
        if i == main_tail_i and not blk.continues_to_next and _ends_open_stream(blk):
            new_blocks.append(blk.model_copy(update={"continues_to_next": True}))
        elif i in spill_set:
            cont_prev = True if i == first_spill_i else blk.continues_from_prev
            new_blocks.append(
                blk.model_copy(
                    update={
                        "type": "footnote",
                        "note_label": None,
                        "epistolary_transition": "none",
                        "continues_from_prev": cont_prev,
                    }
                )
            )
        else:
            new_blocks.append(blk)
    return page.model_copy(update={"blocks": new_blocks})


def _page_has_dual_open_streams(page: PageIR) -> tuple[bool, bool]:
    content = [b for b in page.blocks if b.type not in FURNITURE_BLOCK_TYPES and b.type != "margin_note"]
    fn_blocks = [b for b in content if b.type == "footnote"]
    main_blocks = [b for b in content if b.type != "footnote"]
    if not (fn_blocks and main_blocks and _ends_open_stream(fn_blocks[-1])):
        return False, False
    fn_tail = fn_blocks[-1].plain_text.strip() if fn_blocks[-1].plain_text else ""
    return True, bool(_TRAILING_HYPHEN_RE.search(fn_tail))


_SANDWICHED_FN_INNER_TYPES = frozenset({"verse", "blockquote"})


def _reconcile_sandwiched_page_footnotes(page: PageIR) -> PageIR:
    if page.failed_closed:
        return page
    content_idx = [
        i for i, b in enumerate(page.blocks) if b.type not in FURNITURE_BLOCK_TYPES and b.type != "margin_note"
    ]
    convert_idx: set[int] = set()
    pos = 0
    while pos < len(content_idx):
        if page.blocks[content_idx[pos]].type != "footnote":
            pos += 1
            continue
        end = pos + 1
        while end < len(content_idx):
            cand = page.blocks[content_idx[end]]
            if cand.type in _SANDWICHED_FN_INNER_TYPES and cand.epistolary_transition == "none":
                end += 1
                continue
            break
        if (
            end > pos + 1
            and end < len(content_idx)
            and page.blocks[content_idx[end]].type == "footnote"
            and not (page.blocks[content_idx[end]].note_label or "").strip()
        ):
            convert_idx.update(content_idx[pos + 1 : end])
            pos = end
            continue
        pos += 1
    if not convert_idx:
        return page
    new_blocks: list[BlockIR] = []
    for i, blk in enumerate(page.blocks):
        if i in convert_idx:
            ct, cp, csp = parse_tagged_text(blk.tagged_text)
            new_blocks.append(
                blk.model_copy(
                    update={
                        "type": "footnote",
                        "note_label": None,
                        "epistolary_transition": "none",
                        "continues_from_prev": False,
                        "line_breaks_preserved": blk.line_breaks_preserved or blk.type == "verse",
                        "tagged_text": ct,
                        "plain_text": cp,
                        "spans": csp,
                    }
                )
            )
        else:
            new_blocks.append(blk)
    return page.model_copy(update={"blocks": new_blocks})


def reconcile_sandwiched_footnote_blocks(
    pages: list[PageIR],
    *,
    protected_pages: frozenset[int] = frozenset(),
) -> list[PageIR]:
    """Fold verse/blockquote blocks sandwiched between a footnote and its continuation into the footnote stream."""
    return [
        p if p.page_number in protected_pages else _reconcile_sandwiched_page_footnotes(p)
        for p in pages
    ]


def reconcile_dual_stream_footnotes(
    pages: list[PageIR],
    *,
    protected_pages: frozenset[int] = frozenset(),
) -> list[PageIR]:
    """Reconcile bottom-zone footnote continuations and unruled multi-page dual-stream footnote spills."""
    out: list[PageIR] = []
    prev_pnum: int | None = None
    prev_dual_open = False
    prev_fn_hyphen = False
    for page in pages:
        if page.failed_closed:
            out.append(page)
            prev_pnum = page.page_number
            prev_dual_open = False
            prev_fn_hyphen = False
            continue
        curr = page
        if page.page_number not in protected_pages:
            curr = _reconcile_same_page_footnote_tail(curr)
            if prev_dual_open and prev_pnum is not None and page.page_number == prev_pnum + 1:
                curr = _reconcile_cross_page_footnote_spill(curr, prev_fn_hyphen=prev_fn_hyphen)
        out.append(curr)
        prev_pnum = curr.page_number
        prev_dual_open, prev_fn_hyphen = _page_has_dual_open_streams(curr)
    return out


def repair_pages_for_compile(
    pages: list[PageIR],
    *,
    locked_note_label_block_ids: Iterable[str] | None = None,
    protected_pages: set[int] | None = None,
) -> list[PageIR]:
    """Deterministically normalize stored run pages (geometry, entities, fn labels, folios) while keeping human pages immutable."""
    prot = frozenset(protected_pages or ())
    locked = frozenset(locked_note_label_block_ids or ())
    geom_pages = [p if p.page_number in prot else _repair_page_geometry_and_entities(p) for p in pages]
    page_sup_map = build_page_legacy_sup_map(geom_pages)
    labeled_pages = [
        p
        if p.page_number in prot
        else _repair_page_footnote_labels(
            p,
            allow_legacy_sup=page_sup_map.get(p.page_number, True),
            locked_note_label_block_ids=locked,
        )
        for p in geom_pages
    ]
    reconciled = reconcile_dual_stream_footnotes(labeled_pages, protected_pages=prot)
    solved = solve_monotonic_folios(propagate_page_folios(reconciled))
    if not prot:
        return solved
    orig_by_num = {p.page_number: p for p in pages}
    return [orig_by_num[p.page_number] if p.page_number in prot else p for p in solved]


def _page_has_note_label(notes: list[Any], marker_norm: str) -> bool:
    return any(marker_norm in split_note_label_markers(getattr(fn, "label", None)) for fn in notes)


def _match_adjacent_numeric_footnote(
    marker_norm: str,
    page_num: int,
    notes_by_page: dict[int, list[Any]],
    both_reset: bool,
) -> Any:
    if not (marker_norm.isascii() and marker_norm.isdigit() and int(marker_norm) > 1):
        return None
    for adj in (page_num - 1, page_num + 1):
        adj_notes = notes_by_page.get(adj, [])
        if both_reset and _page_has_note_label(adj_notes, "1"):
            continue
        hit = next((fn for fn in adj_notes if marker_norm in split_note_label_markers(fn.label)), None)
        if hit is not None and not (_page_has_note_label(adj_notes, "1") and getattr(hit, "referenced_in_block_ids", None)):
            return hit
    return None


def collect_pages_with_footnotes(pages: Iterable[Any]) -> set[int]:
    """Return page numbers that physically contain at least one `footnote` block."""
    return {
        p.page_number
        for p in pages
        if not p.failed_closed and any(b.type == "footnote" for b in p.blocks)
    }


def _unclaimed_with_label(notes: list[Any], marker_norm: str) -> list[Any]:
    return [fn for fn in notes if not fn.referenced_in_block_ids and marker_norm in split_note_label_markers(fn.label)]


def match_shared_or_same_page_footnote(
    marker_norm: str,
    page_num: int,
    notes_by_page: dict[int, list[Any]],
    page_callout_labels: dict[int, Any],
    *,
    has_page_footnotes: bool = False,
    allow_cross_page: bool = True,
) -> Any:
    """Match an already-claimed same-page note or unambiguous adjacent shared note without masking drops."""
    curr_notes = notes_by_page.get(page_num, [])
    same_hit = next((fn for fn in curr_notes if marker_norm in split_note_label_markers(fn.label)), None)
    if same_hit is not None:
        return same_hit
    if not allow_cross_page:
        return None

    curr_note_labels = {
        lbl
        for fn in curr_notes
        if getattr(fn, "label", None)
        for lbl in split_note_label_markers(fn.label)
    }
    curr_callouts = set(page_callout_labels.get(page_num, ()))
    if (num_hit := _match_adjacent_numeric_footnote(marker_norm, page_num, notes_by_page, "1" in curr_note_labels)) is not None:
        return num_hit

    for adj in (page_num - 1, page_num + 1):
        adj_notes = notes_by_page.get(adj, [])
        adj_labels = {
            lbl
            for fn in adj_notes
            if getattr(fn, "label", None)
            for lbl in split_note_label_markers(fn.label)
        }
        if len((curr_callouts - curr_note_labels) & adj_labels) >= 2:
            hit = next((fn for fn in adj_notes if marker_norm in split_note_label_markers(fn.label)), None)
            if hit is not None:
                return hit

    if marker_norm in SYMBOL_NOTE_LABELS and not curr_notes and not has_page_footnotes:
        for adj in (page_num + 1, page_num - 1):
            hit = next((fn for fn in notes_by_page.get(adj, []) if marker_norm in split_note_label_markers(fn.label)), None)
            if hit is not None:
                return hit
    return None


def match_callout_with_guard(
    marker_norm: str,
    page_num: int,
    notes_by_page: dict[int, list[Any]],
    page_callout_labels: dict[int, Any],
    *,
    continues_from_prev: bool = False,
    has_page_footnotes: bool = False,
    allow_cross_page: bool = True,
) -> Any:
    """Match a callout in exact priority order while guarding TOC and missing-label pages."""
    curr_notes = notes_by_page.get(page_num, [])
    same_unclaimed = _unclaimed_with_label(curr_notes, marker_norm)
    if not allow_cross_page:
        if same_unclaimed:
            return same_unclaimed[0]
        return match_shared_or_same_page_footnote(
            marker_norm,
            page_num,
            notes_by_page,
            page_callout_labels,
            allow_cross_page=False,
        )
    prev_unclaimed = _unclaimed_with_label(notes_by_page.get(page_num - 1, []), marker_norm)
    if prev_unclaimed and (continues_from_prev or not _page_has_note_label(curr_notes, marker_norm)):
        return prev_unclaimed[0]
    if same_unclaimed:
        return same_unclaimed[0]
    next_unclaimed = _unclaimed_with_label(notes_by_page.get(page_num + 1, []), marker_norm)
    if len(next_unclaimed) > page_callout_labels.get(page_num + 1, {}).get(marker_norm, 0):
        return next_unclaimed[0]
    return match_shared_or_same_page_footnote(
        marker_norm,
        page_num,
        notes_by_page,
        page_callout_labels,
        has_page_footnotes=has_page_footnotes,
    )


_SCRIBAL_BASE_RE = re.compile(r"(?:^|[\s(\[\"“‘>])([yYdDsSmMlLnNcC])$")


def _is_scribal_contraction_sup(preceding: str, sup_label: str) -> bool:
    sup_l = sup_label.lower()
    m = _SCRIBAL_BASE_RE.search(preceding)
    if m is not None:
        base = m.group(1)
        if base in {"y", "Y"} and sup_l in {"e", "t", "u"}:
            return True
        if base in {"d", "D"} and sup_l == "o":
            return True
        if base in {"S", "M", "L", "N", "C", "D"} and sup_l in {"r", "d", "o", "c"}:
            return True
    if sup_l in {"d", "e", "o", "a"} and preceding and preceding[-1].isdigit():
        return True
    return False


def promote_attested_legacy_sup_callouts(
    pages: list[PageIR],
    footnotes: dict[str, FootnoteItem],
    *,
    protected_pages: set[int] | None = None,
) -> list[PageIR]:
    """Promote attested legacy `<sup>` callouts (alpha/symbol everywhere; numeric on mixed books) to `<fnref>`."""
    protected = frozenset(protected_pages or ())
    is_mixed = book_uses_numeric_fnref(pages)
    fns_by_page: dict[int, set[str]] = {}
    for fn in footnotes.values():
        for lbl in split_note_label_markers(fn.label):
            fns_by_page.setdefault(fn.origin_page, set()).add(lbl)
    present_by_page = {
        p.page_number: page_fnref_labels(p)
        for p in pages
        if not p.failed_closed
    }
    unclaimed_fns_by_page = {
        pnum: labels - present_by_page.get(pnum, set())
        for pnum, labels in fns_by_page.items()
    }
    out: list[PageIR] = []
    for page in pages:
        present = present_by_page.get(page.page_number, set())
        window = {
            lbl
            for off in (-1, 0, 1)
            for lbl in unclaimed_fns_by_page.get(page.page_number + off, ())
        } | {
            normalize_note_label(b.note_label)
            for b in page.blocks
            if b.type == "margin_note" and b.note_label
        }
        missing = [
            lbl
            for lbl in sorted(window - present)
            if (len(lbl) == 1 and lbl.isalpha())
            or (is_mixed and ((lbl.isdigit() and 1 <= int(lbl) <= 99) or lbl in SYMBOL_NOTE_LABELS))
        ]
        if page.failed_closed or page.page_number in protected or not missing:
            out.append(page)
            continue
        pat = re.compile(r"<sup>\s*(" + "|".join(re.escape(x) for x in missing) + r")\s*</sup>")
        new_blocks: list[BlockIR] = []
        for blk in page.blocks:
            if blk.type not in FURNITURE_BLOCK_TYPES and blk.type != "footnote" and pat.search(blk.tagged_text):
                raw_text = blk.tagged_text
                changed = False

                def _repl_sup(m: re.Match[str], src: str = raw_text) -> str:
                    nonlocal changed
                    lbl = m.group(1).strip()
                    before = src[: m.start()]
                    after = src[m.end() :]
                    if is_fraction_superscript_context(before, after) or _is_scribal_contraction_sup(before, lbl):
                        return m.group(0)
                    if (before == "" or before[-1].isspace()) and after.startswith("["):
                        return m.group(0)
                    changed = True
                    return f"<fnref>{m.group(1)}</fnref>"

                replaced = pat.sub(_repl_sup, raw_text)
                if changed:
                    t_str, p_str, sp_list = parse_tagged_text(replaced)
                    blk = blk.model_copy(update={"tagged_text": t_str, "plain_text": p_str, "spans": sp_list})
            new_blocks.append(blk)
        out.append(page.model_copy(update={"blocks": new_blocks}))
    return out
