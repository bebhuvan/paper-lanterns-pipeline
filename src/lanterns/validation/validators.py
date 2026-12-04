"""ROLE: Two-tier archival AST validators enforcing 100% block conservation and diplomatic fidelity.
INPUTS: Compiled CollectionAST and optional proof_ledger / confirmed_block_ids.
OUTPUTS: Deterministic list of ValidationFinding items (blocker, warning, info).
INVARIANT: Flags issues with concrete evidence; never silently mutates or drops archival text.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter, defaultdict
from typing import Any

from lanterns.core.display_text import is_valid_calendar_date_iso
from lanterns.core.genre_ui import unit_noun
from lanterns.core.models import (
    FURNITURE_BLOCK_TYPES,
    BlockIR,
    CollectionAST,
    LetterUnit,
    ValidationFinding,
)
from lanterns.core.tags import SYMBOL_NOTE_LABELS, build_page_legacy_sup_map, split_note_label_markers
from lanterns.core.unicode_norm import is_valid_printed_folio
from lanterns.epistolary.compiler import _block_callout_markers, normalize_note_label
from lanterns.epistolary.corrections import is_human_protected_page
from lanterns.extraction.line_wraps import starts_lowercase
from lanterns.extraction.normalize import repair_transposed_page_bboxes

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\x80-\x9f]")
_PUA_CHAR_RE = re.compile(r"[\ue000-\uf8ff]")
_CYRILLIC_CHAR_RE = re.compile(r"[\u0400-\u04FF]")
_MIXED_I_DIGIT_RE = re.compile(r"\b(?:I\d{1,3}|\d{1,3}I)\b")
_SCANLINE_LEAK_RE = re.compile(r"\[L\d{2,3}\]")
_LITERAL_ESCAPED_NEWLINE_RE = re.compile(r"\\n")
_FOLIO_PREFIX_RE = re.compile(r"^\[p\.\s+[^\]]+\]\s*")
_FOLIO_WORD_PREFIX_RE = re.compile(r"^(?:page|p\.?)\s*", re.IGNORECASE)
_BARE_PAGE_NUM_RE = re.compile(r"^(?:[—–\-]\s*)?\d{1,4}(?:\s*[—–\-])?$")
_WORD_TOKEN_RE = re.compile(r"[^\W\d_]{4,}")
_NON_SUBSTANTIVE_OPENER_TYPES = frozenset(
    {
        "dateline",
        "letter_header",
        "margin_note",
        "ornamental_break",
        "salutation",
        "address_block",
        "heading",
        "illustration",
        "facsimile_plate",
        "caption",
    }
)


def _strip_folio_prefix(text: str) -> str:
    return _FOLIO_PREFIX_RE.sub("", (text or "").strip()).strip()


def _collect_confirmed_block_ids(
    ast: CollectionAST,
    proof_ledger: dict[str, Any] | None = None,
    *,
    human_only: bool = False,
) -> set[str]:
    confirmed: set[str] = set()
    if not human_only:
        confirmed.update(str(x) for x in (ast.proof_summary.get("confirmed_block_ids") or []))
    if not proof_ledger:
        return confirmed
    pages_by_num = {p.page_number: p for p in ast.pages}
    for p_str, rec in (proof_ledger.get("pages") or {}).items():
        if not isinstance(rec, dict):
            continue
        if not human_only:
            for bid in (rec.get("evidence") or {}).get("confirmed_block_ids") or []:
                confirmed.add(str(bid))
        if is_human_protected_page(rec) and int(p_str) in pages_by_num:
            for blk in pages_by_num[int(p_str)].blocks:
                if blk.type not in FURNITURE_BLOCK_TYPES:
                    confirmed.add(blk.block_id)
    return confirmed


def _check_units_coverage(
    ast: CollectionAST,
    expected_content_ids: set[str],
    findings: list[ValidationFinding],
) -> None:
    if not any(sec.units for sec in ast.sections):
        return
    seen_bids: set[str] = set()
    for sec in ast.sections:
        for unit in sec.units:
            unit_bids = set(unit.block_ids)
            overlap = seen_bids & unit_bids
            if overlap:
                findings.append(
                    ValidationFinding(
                        code="structural_unit_overlap",
                        severity="blocker",
                        page_number=unit.start_anchor.page_number,
                        block_id=sorted(overlap)[0],
                        message=f"StructuralUnit {unit.unit_id} overlaps earlier unit on block(s) {sorted(overlap)[:4]}.",
                    )
                )
            seen_bids.update(unit_bids)
            for child in unit.children:
                bad_child = set(child.block_ids) - unit_bids
                if bad_child:
                    findings.append(
                        ValidationFinding(
                            code="structural_child_out_of_bounds",
                            severity="blocker",
                            page_number=child.start_anchor.page_number,
                            block_id=sorted(bad_child)[0],
                            message=f"ChildSpan {child.child_id} includes blocks outside parent unit {unit.unit_id}.",
                        )
                    )
    for dropped in sorted(expected_content_ids - seen_bids):
        findings.append(
            ValidationFinding(
                code="source_block_dropped",
                severity="blocker",
                block_id=dropped,
                message=f"Content block {dropped} was omitted from CollectionAST section.units.",
                evidence={"block_id": dropped},
            )
        )


def source_block_coverage(ast: CollectionAST) -> list[ValidationFinding]:
    """Mathematical 100% conservation check across all non-furniture source blocks."""
    letters_by_id = {lu.letter_id: lu for lu in ast.letters}
    conserved_section_ids: set[str] = set()
    for sec in ast.sections:
        for item in sec.items:
            if item.kind == "blocks":
                conserved_section_ids.update(b.block_id for b in item.blocks)
            elif item.kind == "letter" and item.letter_id in letters_by_id:
                lu = letters_by_id[str(item.letter_id)]
                lu_ids = {b.block_id for b in lu.blocks}
                item_ids = {b.block_id for b in item.blocks} if item.blocks else lu_ids
                conserved_section_ids.update(lu_ids & item_ids)

    sec_claimed_fn_ids = {fid for sec in ast.sections for fid in sec.footnote_ids}
    conserved_fn_block_ids = {
        bid
        for fid, fn in ast.footnotes.items()
        if fid in sec_claimed_fn_ids
        for bid in fn.block_ids
    }

    findings: list[ValidationFinding] = []
    expected_content_ids: set[str] = set()
    for page in ast.pages:
        if page.failed_closed:
            continue
        for blk in page.blocks:
            if blk.type in FURNITURE_BLOCK_TYPES:
                continue
            if blk.type == "footnote":
                if blk.block_id not in conserved_fn_block_ids:
                    findings.append(
                        ValidationFinding(
                            code="source_block_dropped",
                            severity="blocker",
                            page_number=page.page_number,
                            block_id=blk.block_id,
                            message=f"Footnote block {blk.block_id} on page {page.page_number} is missing from CollectionAST footnotes/sections.",
                            evidence={"block_type": blk.type},
                        )
                    )
            else:
                expected_content_ids.add(blk.block_id)
                if blk.block_id not in conserved_section_ids:
                    findings.append(
                        ValidationFinding(
                            code="source_block_dropped",
                            severity="blocker",
                            page_number=page.page_number,
                            block_id=blk.block_id,
                            message=f"Content block {blk.block_id} ({blk.type}) on page {page.page_number} was dropped from CollectionAST sections.",
                            evidence={"block_type": blk.type},
                        )
                    )
    _check_units_coverage(ast, expected_content_ids, findings)
    if ast.pages:
        page_nums = sorted({p.page_number for p in ast.pages})
        if ast.total_pages and ast.total_pages > len(page_nums):
            findings.append(
                ValidationFinding(
                    code="partial_page_coverage",
                    severity="info",
                    page_number=page_nums[0],
                    message=(
                        f"CollectionAST covers {len(page_nums)} of {ast.total_pages} source pages "
                        "(partial/experiment slice)."
                    ),
                    evidence={"extracted_pages": len(page_nums), "total_pages": ast.total_pages},
                )
            )
        if page_nums[-1] - page_nums[0] + 1 > len(page_nums):
            missing_pages = sorted(set(range(page_nums[0], page_nums[-1] + 1)) - set(page_nums))
            findings.append(
                ValidationFinding(
                    code="non_contiguous_page_sequence",
                    severity="warning",
                    page_number=missing_pages[0],
                    message=f"Non-contiguous page sequence: missing page(s) {missing_pages[:5]} within extracted span.",
                    evidence={"missing_pages": missing_pages},
                )
            )
    return findings


def _check_single_text_corruption(
    text: str,
    page_number: int,
    block_id: str | None,
) -> list[ValidationFinding]:
    out: list[ValidationFinding] = []
    ctrl = _CONTROL_CHAR_RE.search(text)
    if ctrl:
        out.append(
            ValidationFinding(
                code="control_char_or_mojibake",
                severity="blocker",
                page_number=page_number,
                block_id=block_id,
                message=f"Illegal control character U+{ord(ctrl.group(0)):04X} found in block {block_id}.",
                evidence={"kind": "control_char", "codepoint": f"U+{ord(ctrl.group(0)):04X}"},
            )
        )
    if "\ufffd" in text:
        out.append(
            ValidationFinding(
                code="control_char_or_mojibake",
                severity="blocker",
                page_number=page_number,
                block_id=block_id,
                message=f"Unicode replacement character U+FFFD (mojibake) found in block {block_id}.",
                evidence={"kind": "replacement_char"},
            )
        )
    pua = _PUA_CHAR_RE.search(text)
    if pua:
        out.append(
            ValidationFinding(
                code="control_char_or_mojibake",
                severity="blocker",
                page_number=page_number,
                block_id=block_id,
                message=f"Private Use Area glyph U+{ord(pua.group(0)):04X} found in block {block_id}.",
                evidence={"kind": "private_use_area"},
            )
        )
    leak = _SCANLINE_LEAK_RE.search(text)
    if leak:
        out.append(
            ValidationFinding(
                code="control_char_or_mojibake",
                severity="blocker",
                page_number=page_number,
                block_id=block_id,
                message=f"Leaked scanline prefix {leak.group(0)!r} found in block {block_id}.",
                evidence={"kind": "leaked_scanline_prefix", "token": leak.group(0)},
            )
        )
    if _LITERAL_ESCAPED_NEWLINE_RE.search(text):
        out.append(
            ValidationFinding(
                code="control_char_or_mojibake",
                severity="blocker",
                page_number=page_number,
                block_id=block_id,
                message=f"Literal escaped newline '\\n' found in block {block_id}.",
                evidence={"kind": "literal_escaped_newline"},
            )
        )
    return out


def control_char_or_mojibake(ast: CollectionAST) -> list[ValidationFinding]:
    """Flag NUL/C0/C1 control chars, U+FFFD replacement chars, PUA glyphs, and leaked [L01] prefixes."""
    findings: list[ValidationFinding] = []
    seen_blocks: set[str] = set()
    all_blocks: list[BlockIR] = [
        *(b for p in ast.pages for b in p.blocks),
        *(b for s in ast.sections for it in s.items for b in it.blocks),
        *(b for lu in ast.letters for b in lu.blocks),
    ]
    for blk in all_blocks:
        if blk.block_id in seen_blocks:
            continue
        seen_blocks.add(blk.block_id)
        combined = f"{blk.tagged_text}\n{blk.plain_text}"
        findings.extend(_check_single_text_corruption(combined, blk.page_number, blk.block_id))

    for fn in ast.footnotes.values():
        bid = fn.block_ids[0] if fn.block_ids else None
        findings.extend(_check_single_text_corruption(f"{fn.tagged_text}\n{fn.plain_text}", fn.origin_page, bid))
    return findings


_EDGE_FOLIO_BLOCK_TYPES = frozenset({"body", "editorial", "signature", "dateline"})
_TOP_HEADER_BLOCK_TYPES = frozenset({"body", "editorial", "heading", "letter_header", "dateline"})
_TRAIL_HEADER_COUNTER_RE = re.compile(r"\s+(?:[IVXLCDM]{1,7}|\d{1,4}|[—–\-]\s*\d{1,4})$")
_SUBSTANTIVE_LETTER_BODY_TYPES = frozenset({"body", "blockquote", "verse", "postscript", "table_row", "list_item"})
_EPISTOLARY_FRAME_MARKER_TYPES = frozenset({"letter_header", "salutation", "dateline", "valediction"})
_NON_EPISTOLARY_SEC_KINDS = frozenset({"frontmatter", "backmatter", "index"})
_ALLOWED_EMPTY_CONTENT_TYPES = frozenset({"facsimile_plate", "illustration", "ornamental_break"})
_COMPILER_PRESERVED_FINDING_CODES = frozenset(
    {"unmatched_correction", "unrestored_human_snapshot", "unanchored_structure_override"}
)


def _check_edge_folio_leak(
    page_number: int,
    blk: BlockIR,
    idx: int,
    total_content: int,
    confirmed: set[str],
) -> ValidationFinding | None:
    if blk.type not in _EDGE_FOLIO_BLOCK_TYPES:
        return None
    txt = _strip_folio_prefix(blk.plain_text)
    y0 = blk.bbox[1] if len(blk.bbox) >= 4 else 500
    y1 = blk.bbox[3] if len(blk.bbox) >= 4 else 500
    at_edge = idx == 0 or idx == total_content - 1 or y0 <= 115 or y1 >= 885
    if not (at_edge and _BARE_PAGE_NUM_RE.match(txt)):
        return None
    extreme = y0 <= 90 or y1 >= 910
    sev = "info" if blk.block_id in confirmed else ("blocker" if extreme else "warning")
    return ValidationFinding(
        code="furniture_leak",
        severity=sev,
        page_number=page_number,
        block_id=blk.block_id,
        message=f"Bare folio numeral {txt!r} leaked as {blk.type} text at page margin.",
        evidence={"text": txt, "bbox": blk.bbox, "block_type": blk.type},
    )


def _top_header_cluster_key(blk: BlockIR, raw_txt: str) -> str:
    if blk.type != "letter_header":
        stem = _TRAIL_HEADER_COUNTER_RE.sub("", raw_txt).strip()
        if len(stem.split()) >= 2 and len(stem) >= 12:
            return stem.casefold()
    return raw_txt.casefold()


def _collect_top_header_candidate(
    page_number: int,
    blk: BlockIR,
    idx: int,
    top_headers: dict[str, list[tuple[int, str]]],
    *,
    top_furn_y1: int = 0,
) -> None:
    if idx != 0 or blk.type not in _TOP_HEADER_BLOCK_TYPES:
        return
    txt = _strip_folio_prefix(blk.plain_text)
    y0 = blk.bbox[1] if len(blk.bbox) >= 4 else 500
    if top_furn_y1 > 0 and y0 >= top_furn_y1 - 2:
        return
    if y0 <= 120 and "\n" not in txt and 3 <= len(txt) <= 80 and not _BARE_PAGE_NUM_RE.match(txt):
        top_headers[_top_header_cluster_key(blk, txt)].append((page_number, blk.block_id))


def furniture_leak(
    ast: CollectionAST,
    *,
    confirmed_block_ids: set[str] | None = None,
) -> list[ValidationFinding]:
    """Flag bare page numbers or repeated running headers leaked as content blocks."""
    confirmed = confirmed_block_ids or set()
    findings: list[ValidationFinding] = []
    top_headers: dict[str, list[tuple[int, str]]] = defaultdict(list)

    for page in ast.pages:
        if page.failed_closed:
            continue
        top_furn_y1 = max(
            (
                b.bbox[3]
                for b in page.blocks
                if b.type in {"running_header", "folio"} and len(b.bbox) >= 4 and b.bbox[3] <= 200
            ),
            default=0,
        )
        content = [b for b in page.blocks if b.type not in FURNITURE_BLOCK_TYPES]
        for idx, blk in enumerate(content):
            leak = _check_edge_folio_leak(page.page_number, blk, idx, len(content), confirmed)
            if leak is not None:
                findings.append(leak)
            _collect_top_header_candidate(page.page_number, blk, idx, top_headers, top_furn_y1=top_furn_y1)

    for norm_hdr, locs in top_headers.items():
        pnums = sorted({p for p, _ in locs})
        min_gap = min((b - a for a, b in zip(pnums, pnums[1:])), default=999)
        if len(locs) >= 3 and min_gap <= 5:
            for pnum, bid in locs:
                sev = "info" if bid in confirmed else "warning"
                findings.append(
                    ValidationFinding(
                        code="furniture_leak",
                        severity=sev,
                        page_number=pnum,
                        block_id=bid,
                        message=f"Repeated top-of-page header ({len(locs)}x) leaked as content block.",
                        evidence={"normalized_header": norm_hdr, "occurrences": len(locs)},
                    )
                )
    return findings


def _page_margin_labels(blocks: list[BlockIR]) -> set[str]:
    return {normalize_note_label(b.note_label) for b in blocks if b.type == "margin_note" and b.note_label}


def _cross_page_symbolic_collision_findings(ast: CollectionAST, confirmed: set[str]) -> list[ValidationFinding]:
    page_by_block = {b.block_id: p.page_number for p in ast.pages for b in p.blocks}
    out: list[ValidationFinding] = []
    for fn in ast.footnotes.values():
        if fn.is_orphan or not fn.referenced_in_block_ids or normalize_note_label(fn.label) not in SYMBOL_NOTE_LABELS:
            continue
        ref_pages = sorted({page_by_block[bid] for bid in fn.referenced_in_block_ids if bid in page_by_block})
        if len(ref_pages) <= 1:
            continue
        fn_bid = fn.block_ids[0] if fn.block_ids else None
        out.append(
            ValidationFinding(
                code="cross_page_symbolic_footnote_collision",
                severity="info" if any(bid in confirmed for bid in fn.block_ids) else "warning",
                page_number=fn.origin_page,
                block_id=fn_bid,
                message=(
                    f"Symbolic footnote {fn.footnote_id} ({fn.label}) on page {fn.origin_page} "
                    f"is referenced across multiple pages ({ref_pages}); possible dropped footnote label or greedy cross-page binding."
                ),
                evidence={"footnote_id": fn.footnote_id, "label": fn.label, "ref_pages": ref_pages},
            )
        )
    return out


def footnote_parity(
    ast: CollectionAST,
    confirmed_block_ids: set[str] | None = None,
) -> list[ValidationFinding]:
    """Verify inline callout-to-footnote parity and dual-projection consistency."""
    confirmed = set(confirmed_block_ids or ())
    findings: list[ValidationFinding] = []
    notes_by_block: dict[str, list[str]] = defaultdict(list)
    notes_by_page: dict[int, list[Any]] = defaultdict(list)
    for fn in ast.footnotes.values():
        notes_by_page[fn.origin_page].append(fn)
        for bid in fn.referenced_in_block_ids:
            notes_by_block[bid].extend(split_note_label_markers(fn.label))
    page_sup_map = build_page_legacy_sup_map(ast.pages, notes_by_page)

    letter_by_block = {bid: lu.letter_id for lu in ast.letters for bid in lu.block_ids}
    for page in ast.pages:
        if page.failed_closed:
            continue
        page_margin_labels = _page_margin_labels(page.blocks)
        page_allow_sup = page_sup_map.get(page.page_number, True)
        for blk in page.blocks:
            if blk.type in FURNITURE_BLOCK_TYPES or blk.type in {"footnote", "toc_entry"}:
                continue
            matched_labels = set(notes_by_block.get(blk.block_id, [])) | page_margin_labels
            for raw_marker in _block_callout_markers(blk, allow_legacy_sup=page_allow_sup):
                m_norm = normalize_note_label(raw_marker)
                if m_norm not in matched_labels:
                    findings.append(
                        ValidationFinding(
                            code="unmatched_callout",
                            severity="info" if blk.block_id in confirmed else "warning",
                            page_number=page.page_number,
                            block_id=blk.block_id,
                            letter_id=letter_by_block.get(blk.block_id),
                            message=f"Inline callout {raw_marker!r} on page {page.page_number} has no matching footnote.",
                            evidence={"marker": raw_marker},
                        )
                    )

    for fn in ast.footnotes.values():
        if fn.is_orphan or not fn.referenced_in_block_ids:
            folio_disp = fn.origin_folio or str(fn.origin_page)
            fn_bid = fn.block_ids[0] if fn.block_ids else None
            is_confirmed = any(bid in confirmed for bid in fn.block_ids)
            findings.append(
                ValidationFinding(
                    code="unlinked_footnote",
                    severity="info" if is_confirmed else "warning",
                    page_number=fn.origin_page,
                    block_id=fn_bid,
                    message=f"[Unlinked note, p. {folio_disp}] Footnote {fn.footnote_id} ({fn.label or 'unlabelled'}) has no matching inline callout.",
                    evidence={"footnote_id": fn.footnote_id, "label": fn.label},
                )
            )

    findings.extend(_cross_page_symbolic_collision_findings(ast, confirmed))

    sec_by_id = {s.section_id: s for s in ast.sections}
    for lu in ast.letters:
        parent_sec = sec_by_id.get(lu.section_id)
        parent_fids = set(parent_sec.footnote_ids) if parent_sec else set()
        for fid in lu.footnote_ids:
            if fid not in ast.footnotes or fid not in parent_fids:
                findings.append(
                    ValidationFinding(
                        code="broken_footnote_projection",
                        severity="blocker",
                        page_number=lu.start_page,
                        letter_id=lu.letter_id,
                        message=f"Letter {lu.letter_id} references footnote {fid} missing from section {lu.section_id} or AST footnotes.",
                        evidence={"footnote_id": fid},
                    )
                )
    return findings


_CALENDARED_STUB_TYPES = frozenset({"letter_header", "dateline", "editorial", "margin_note", "ornamental_break"})
_ADJUDICATED_BOUNDARY_CONFIDENCES = frozenset({"adjudicated", "human_mapped"})


def _calendared_or_missing_stub_letter_ids(ast: CollectionAST) -> set[str]:
    """Identify numbered/headed calendared or missing-letter stubs cleanly followed by another headed letter."""
    by_lid = {lu.letter_id: lu for lu in ast.letters}
    stubs: set[str] = set()
    for sec in ast.sections:
        items = sec.items
        for idx, it in enumerate(items[:-1]):
            if it.kind != "letter" or it.letter_id not in by_lid:
                continue
            lu = by_lid[it.letter_id]
            blks = lu.blocks
            if not blks or not all(b.type in _CALENDARED_STUB_TYPES for b in blks):
                continue
            if not any(b.type == "letter_header" for b in blks):
                continue
            if not any(b.type in {"editorial", "dateline", "ornamental_break"} for b in blks) and len(blks[0].plain_text) < 25:
                continue
            nxt = items[idx + 1]
            if (
                nxt.kind == "letter"
                and nxt.blocks
                and nxt.blocks[0].type == "letter_header"
                and nxt.blocks[0].epistolary_transition == "starts_new_letter"
            ):
                stubs.add(lu.letter_id)
    return stubs


def epistolary_boundary_anomalies(
    ast: CollectionAST,
    *,
    confirmed_block_ids: set[str] | None = None,
) -> list[ValidationFinding]:
    """Flag ambiguous boundaries, oversized (>25p) unheaded letters, and multiple signatures without enclosure."""
    confirmed = confirmed_block_ids or set()
    calendared_stubs = _calendared_or_missing_stub_letter_ids(ast)
    findings: list[ValidationFinding] = []
    is_sparse_slice = bool(ast.total_pages and len(ast.pages) < ast.total_pages)
    for lu in ast.letters:
        first_bid = lu.block_ids[0] if lu.block_ids else None
        if lu.boundary_confidence == "ambiguous":
            findings.append(
                ValidationFinding(
                    code="ambiguous_letter_boundary",
                    severity="warning",
                    page_number=lu.start_page,
                    block_id=first_bid,
                    letter_id=lu.letter_id,
                    message=f"Letter {lu.letter_id} opened without explicit structural header/salutation; verify boundary on scan.",
                )
            )
        extracted_pages_in_letter = len({b.page_number for b in lu.blocks})
        span_pages = extracted_pages_in_letter if is_sparse_slice else (lu.end_page - lu.start_page + 1)
        if (
            span_pages > 25
            and not any(b.type == "heading" for b in lu.blocks)
        ):
            ov_sev = (
                "info"
                if (lu.boundary_confidence in _ADJUDICATED_BOUNDARY_CONFIDENCES or (first_bid and first_bid in confirmed))
                else "warning"
            )
            findings.append(
                ValidationFinding(
                    code="oversized_letter_unit",
                    severity=ov_sev,
                    page_number=lu.start_page,
                    block_id=first_bid,
                    letter_id=lu.letter_id,
                    message=f"Letter {lu.letter_id} spans {span_pages} pages ({lu.start_page}–{lu.end_page}) without internal headings.",
                    evidence={"span_pages": span_pages},
                )
            )
        sig_blocks = _non_postscript_signatures(lu.blocks)
        if len(sig_blocks) >= 2 and not lu.metadata.has_enclosure:
            sig_sev = (
                "info"
                if (lu.boundary_confidence == "adjudicated" or sig_blocks[1].block_id in confirmed)
                else "warning"
            )
            findings.append(
                ValidationFinding(
                    code="multiple_signatures_without_enclosure",
                    severity=sig_sev,
                    page_number=sig_blocks[1].page_number,
                    block_id=sig_blocks[1].block_id,
                    letter_id=lu.letter_id,
                    message=(
                        f"Letter {lu.letter_id} contains {len(sig_blocks)} signature blocks without an enclosure transition; "
                        "adjudicate potential missed split."
                    ),
                    evidence={"signature_block_ids": [b.block_id for b in sig_blocks]},
                )
            )
        if not any(b.type in _SUBSTANTIVE_LETTER_BODY_TYPES for b in lu.blocks) and lu.blocks:
            ph_sev = "info" if (lu.letter_id in calendared_stubs or (first_bid and first_bid in confirmed)) else "warning"
            findings.append(
                ValidationFinding(
                    code="phantom_letter_unit",
                    severity=ph_sev,
                    page_number=lu.start_page,
                    block_id=first_bid,
                    letter_id=lu.letter_id,
                    message=(
                        f"{unit_noun(lu.unit_kind)} {lu.letter_id} contains only opener/framing blocks "
                        f"({[b.type for b in lu.blocks]}) without substantive body prose."
                    ),
                    evidence={"block_types": [b.type for b in lu.blocks]},
                )
            )
    findings.extend(_check_frontmatter_and_salutation_dates(ast, confirmed))
    findings.extend(_check_unit_level_structure_anomalies(ast, confirmed))
    findings.extend(_check_letter_number_continuity(ast, confirmed))
    return findings


_NUMBERED_HEADER_START_RE = re.compile(
    r"^(?:(?:[Ll]etter|[Ll]ettre|[Ee]pistle|[Ee]pistola|[Bb]rief|[Cc]arta|[Dd]ispatch)\s+[IVXLCDM\d]+|[IVXLCDM]{1,7}(?:\.|\)|\b)|[(\[]?\d{1,4}[a-z]?\b|[A-Z]\.)"
)
_SIGNED_CLOSER_TYPES = frozenset({"signature", "valediction"})


def _check_single_unit_anomaly(
    u: Any,
    nxt: Any | None,
    by_id: dict[str, BlockIR],
    confirmed: set[str],
    is_sparse_slice: bool,
) -> list[ValidationFinding]:
    ublks = [by_id[bid] for bid in (u.block_ids or []) if bid in by_id]
    if not ublks:
        return []
    out: list[ValidationFinding] = []
    types = [b.type for b in ublks]
    first_b = ublks[0]
    is_human_anc = getattr(getattr(u, "start_anchor", None), "source", None) == "human"
    sev = "info" if (is_human_anc or first_b.block_id in confirmed) else "warning"
    has_opener = any(
        b.epistolary_transition == "starts_new_letter" or b.type in {"letter_header", "salutation"}
        for b in ublks[:3]
    )
    has_signed_closer = any(b.type in _SIGNED_CLOSER_TYPES for b in ublks[-2:])

    if u.kind == "editorial_bridge":
        if types[0] == "letter_header" and "editorial" not in types and "body" in types and has_signed_closer:
            out.append(
                ValidationFinding(
                    code="complete_letter_in_editorial_bridge",
                    severity=sev,
                    page_number=first_b.page_number,
                    block_id=first_b.block_id,
                    message=f"Unit {u.unit_id} is classified as editorial_bridge but contains a complete signed letter.",
                )
            )
        elif "letter_header" in types and types[-1] != "ornamental_break" and nxt is not None and nxt.kind == "letter":
            n_blks = [by_id[bid] for bid in (nxt.block_ids or []) if bid in by_id]
            nxt_numbered = bool(n_blks) and n_blks[0].type == "letter_header" and bool(
                _NUMBERED_HEADER_START_RE.match(n_blks[0].plain_text.strip())
            )
            if not nxt_numbered:
                out.append(
                    ValidationFinding(
                        code="severed_letter_header_in_bridge",
                        severity=sev,
                        page_number=first_b.page_number,
                        block_id=first_b.block_id,
                        message=f"Editorial bridge {u.unit_id} strands a letter_header ahead of {nxt.unit_id}.",
                    )
                )
    elif u.kind == "letter_excerpt":
        if has_opener and has_signed_closer and "heading" not in types:
            out.append(
                ValidationFinding(
                    code="unpromoted_signed_letter_excerpt",
                    severity=sev,
                    page_number=first_b.page_number,
                    block_id=first_b.block_id,
                    message=f"Letter excerpt {u.unit_id} has both structural opener and signed closer; verify standalone promotion.",
                )
            )
        span_pages = len({b.page_number for b in ublks}) if is_sparse_slice else (ublks[-1].page_number - first_b.page_number + 1)
        has_ch_break = any(b.heading_level == 1 for b in ublks[1:])
        if has_ch_break or (span_pages >= 5 and "editorial" in types[1:]):
            out.append(
                ValidationFinding(
                    code="runaway_letter_excerpt_span",
                    severity=sev,
                    page_number=first_b.page_number,
                    block_id=first_b.block_id,
                    message=f"Letter excerpt {u.unit_id} spans {span_pages} pages or crosses a chapter heading; verify end-of-quote split.",
                    evidence={"span_pages": span_pages},
                )
            )
    return out


def _check_unit_level_structure_anomalies(ast: CollectionAST, confirmed: set[str]) -> list[ValidationFinding]:
    by_id = {b.block_id: b for p in ast.pages for b in p.blocks}
    is_sparse_slice = bool(ast.total_pages and len(ast.pages) < ast.total_pages)
    findings: list[ValidationFinding] = []
    for sec in ast.sections:
        units = sec.units or []
        for idx, u in enumerate(units):
            nxt = units[idx + 1] if idx + 1 < len(units) else None
            findings.extend(_check_single_unit_anomaly(u, nxt, by_id, confirmed, is_sparse_slice))
    return findings


_ROMAN_NUMERAL_RE = re.compile(r"M{0,3}(?:CM|CD|D?C{0,3})(?:XC|XL|L?X{0,3})(?:IX|IV|V?I{0,3})")
_NUMBER_TOKEN_RE = re.compile(r"\b(\d{1,4}|[IVXLCDM]{1,15})\b")
_ROMAN_VALUES = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
# Letter numbers in printed collections stay below this; four-digit tokens are years.
_MAX_LETTER_NUMBER = 999
# Numbered units that are legitimately not letters: calendared documents and appendices restart numbering.
_NON_LETTER_NUMBERED_KINDS = frozenset({"document", "apparatus"})


def _roman_value(token: str) -> int | None:
    if not _ROMAN_NUMERAL_RE.fullmatch(token):
        return None
    values = [_ROMAN_VALUES[c] for c in token]
    return sum(-v if i + 1 < len(values) and v < values[i + 1] else v for i, v in enumerate(values))


def letter_label_number(label: str | None) -> int | None:
    """First letter number in a unit label (`XXIV`, `LETTER CLXXX.`, `92.—Goethe to Zelter.`), or None.

    A lone capital followed by more text is a word or a personal initial (`I Made You`, `L. Lucceius`), not a numeral.
    """
    if not label:
        return None
    for m in _NUMBER_TOKEN_RE.finditer(label):
        token = m.group(1)
        # A lone capital is a numeral only when nothing but punctuation follows (`LETTER I.`, not `I Made You`).
        if len(token) == 1 and not token.isdigit() and label[m.end() :].strip(" .,;:)]}—–-"):
            continue
        value = int(token) if token.isdigit() else _roman_value(token)
        if value and value <= _MAX_LETTER_NUMBER:
            return value
    return None


# A numeral opens a heading line, or follows one word on a short line (`LETTER III.`, `Letter 10`).
_SHORT_HEADING_MAX_WORDS = 3


def _leading_letter_number(text: str) -> int | None:
    first = text.strip().split("\n", 1)[0].lstrip("[(")
    words = first.split()
    if not words:
        return None
    if _NUMBER_TOKEN_RE.match(first):
        return letter_label_number(first)
    if len(words) <= _SHORT_HEADING_MAX_WORDS and len(words) >= 2:
        return letter_label_number(" ".join(words[1:]))
    return None


def _published_letter_number(lu: LetterUnit) -> int | None:
    """The number readers see on a published letter: its label, else a numbered heading among its first blocks."""
    n = letter_label_number(lu.metadata.letter_number_label)
    if n is not None:
        return n
    head = next((b for b in lu.blocks[:3] if b.type == "letter_header"), None)
    return _leading_letter_number(head.plain_text) if head is not None else None


def _continuity_finding(code: str, b: BlockIR, n: int, message: str, confirmed: set[str]) -> ValidationFinding:
    return ValidationFinding(
        code=code,
        severity="info" if b.block_id in confirmed else "warning",
        page_number=b.page_number,
        block_id=b.block_id,
        message=message,
        evidence={"letter_number": n},
    )


def _check_letter_number_continuity(ast: CollectionAST, confirmed: set[str]) -> list[ValidationFinding]:
    """Use the editor's own letter numbering as ground truth for the boundaries readers see (D37).

    A heading numbered n, with letters n-1 and n+1 published but no letter n, means letter n was lost: its
    heading sits inside another letter (merged), or outside every letter while its body was published headless
    or the letter was classed as an excerpt (unpublished). A published letter n holding heading n+1 outside an
    enclosure means the boundary fell late. Numbered documents, appendices and enclosures are left alone.
    """
    numbers = [_published_letter_number(lu) for lu in ast.letters]
    published = {n for n in numbers if n}
    owner = {bid: i for i, lu in enumerate(ast.letters) for bid in lu.block_ids}
    unit_kind = {bid: u.kind for sec in ast.sections for u in sec.units for bid in u.block_ids}
    enclosed = {bid for lu in ast.letters for c in lu.children if c.kind == "enclosure" for bid in c.block_ids}
    order = {b.block_id: i for i, b in enumerate(b for p in ast.pages for b in p.blocks)}
    starts = sorted((order[lu.block_ids[0]], i) for i, lu in enumerate(ast.letters) if lu.block_ids and lu.block_ids[0] in order)
    out: list[ValidationFinding] = []
    for p in ast.pages:
        for b in p.blocks:
            if b.type != "letter_header" or b.block_id in enclosed or unit_kind.get(b.block_id) in _NON_LETTER_NUMBERED_KINDS:
                continue
            n = _leading_letter_number(b.plain_text)
            if n is None or n in published or n - 1 not in published or n + 1 not in published:
                continue
            if b.block_id in owner:
                held = numbers[owner[b.block_id]]
                msg = f"The heading of letter {n} sits inside published letter {held}: the two letters are merged."
                out.append(_continuity_finding("merged_numbered_letter", b, n, msg, confirmed))
                continue
            nxt = next((i for pos, i in starts if pos > order[b.block_id]), None)
            headless = nxt is not None and not any(x.type == "letter_header" for x in ast.letters[nxt].blocks[:2])
            if headless or unit_kind.get(b.block_id) == "letter_excerpt":
                msg = f"Letter {n} is not published as a letter: its heading is outside every letter " + (
                    "and the next letter starts without one." if headless else "and it was classed as an excerpt."
                )
                out.append(_continuity_finding("unpublished_numbered_letter", b, n, msg, confirmed))
    for lu, n in zip(ast.letters, numbers, strict=True):
        for b in lu.blocks[1:]:
            if n and b.type == "letter_header" and b.block_id not in enclosed and _leading_letter_number(b.plain_text) == n + 1:
                msg = f"Published letter {n} contains the heading of letter {n + 1}: the boundary falls too late."
                out.append(_continuity_finding("merged_numbered_letter", b, n + 1, msg, confirmed))
    return out


_is_valid_calendar_date_iso = is_valid_calendar_date_iso


def _check_frontmatter_and_salutation_dates(ast: CollectionAST, confirmed: set[str]) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    by_lid = {lu.letter_id: lu for lu in ast.letters}
    for sec in ast.sections:
        if sec.kind not in _NON_EPISTOLARY_SEC_KINDS:
            continue
        for item in sec.items:
            if item.kind != "letter" or item.letter_id not in by_lid:
                continue
            lu = by_lid[item.letter_id]
            if not any(b.type in _EPISTOLARY_FRAME_MARKER_TYPES for b in lu.blocks):
                first_bid = lu.block_ids[0] if lu.block_ids else None
                findings.append(
                    ValidationFinding(
                        code="frontmatter_letter_unit",
                        severity="info" if (first_bid and first_bid in confirmed) else "warning",
                        page_number=lu.start_page,
                        block_id=first_bid,
                        letter_id=lu.letter_id,
                        message=f"Letter {lu.letter_id} inside {sec.kind} section lacks letter header/salutation/dateline/valediction cues.",
                        evidence={"section_kind": sec.kind},
                    )
                )

    for lu in ast.letters:
        first_bid = lu.block_ids[0] if lu.block_ids else None
        for a, b in zip(lu.blocks, lu.blocks[1:]):
            a_plain = a.plain_text.rstrip()
            if (
                a.type == "salutation"
                and b.type == "body"
                and b.epistolary_transition != "starts_new_letter"
                and starts_lowercase(b.plain_text)
                and a_plain
                and not a_plain.endswith((",", ":", "!", ";"))
            ):
                findings.append(
                    ValidationFinding(
                        code="torn_runin_salutation",
                        severity="info" if b.block_id in confirmed else "warning",
                        page_number=a.page_number,
                        block_id=a.block_id,
                        letter_id=lu.letter_id,
                        message=f"Torn run-in salutation {a.block_id} continues mid-sentence into lowercase body {b.block_id}.",
                    )
                )
        for iso_val in [lu.metadata.date_iso, *(c.date_iso for c in lu.children)]:
            if iso_val and not _is_valid_calendar_date_iso(iso_val):
                findings.append(
                    ValidationFinding(
                        code="malformed_date_iso",
                        severity="warning",
                        page_number=lu.start_page,
                        block_id=first_bid,
                        letter_id=lu.letter_id,
                        message=f"Letter {lu.letter_id} carries invalid ISO calendar date {iso_val!r}.",
                        evidence={"date_iso": iso_val},
                    )
                )
    return findings


_SEAM_DANGLING_HYPHEN_RE = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ][-‐⸗]$")


def _non_postscript_signatures(blocks: list[BlockIR]) -> list[BlockIR]:
    sigs: list[BlockIR] = []
    seen_closer = False
    prev_post_closer_editorial = False
    for b in blocks:
        if b.type == "postscript":
            break
        if b.type in {"valediction", "signature"}:
            if b.type == "signature" and not prev_post_closer_editorial:
                sigs.append(b)
            seen_closer = True
            prev_post_closer_editorial = False
        elif b.type == "editorial" and seen_closer:
            prev_post_closer_editorial = True
        else:
            seen_closer = False
            prev_post_closer_editorial = False
    return sigs


def _check_layout_and_empty_blocks(ast: CollectionAST, confirmed: set[str]) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for page in ast.pages:
        if page.failed_closed:
            continue
        if repair_transposed_page_bboxes(page.blocks)[1]:
            findings.append(
                ValidationFinding(
                    code="transposed_page_bbox",
                    severity="warning",
                    page_number=page.page_number,
                    message=f"Page {page.page_number} retains transposed [y0, x0, y1, x1] bounding boxes.",
                )
            )
        for blk in page.blocks:
            if blk.type in FURNITURE_BLOCK_TYPES:
                continue
            if blk.type != "ornamental_break" and len(blk.bbox) == 4 and (
                (blk.bbox[2] - blk.bbox[0]) <= 2 or (blk.bbox[3] - blk.bbox[1]) <= 2
            ):
                findings.append(
                    ValidationFinding(
                        code="degenerate_bbox",
                        severity="info",
                        page_number=page.page_number,
                        block_id=blk.block_id,
                        message=f"Block {blk.block_id} ({blk.type}) on page {page.page_number} has degenerate bbox {blk.bbox}.",
                        evidence={"bbox": blk.bbox, "block_type": blk.type},
                    )
                )
            if blk.type in _ALLOWED_EMPTY_CONTENT_TYPES:
                continue
            has_cell_text = blk.type == "table_row" and bool(blk.cells) and any(c.text.strip() for c in blk.cells or ())
            if not blk.plain_text.strip() and not has_cell_text:
                findings.append(
                    ValidationFinding(
                        code="empty_content_block",
                        severity="info" if blk.block_id in confirmed else "warning",
                        page_number=page.page_number,
                        block_id=blk.block_id,
                        message=f"Non-furniture block {blk.block_id} ({blk.type}) on page {page.page_number} is empty.",
                        evidence={"block_type": blk.type},
                    )
                )
    return findings


def _check_cross_type_dangling_hyphen_seams(ast: CollectionAST, confirmed: set[str]) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    pages_by_num = {p.page_number: p for p in ast.pages if not p.failed_closed}
    for pnum, page in sorted(pages_by_num.items()):
        next_page = pages_by_num.get(pnum + 1)
        if next_page is None:
            continue
        fn_blocks = [b for b in page.blocks if b.type == "footnote" and b.plain_text.strip()]
        if not fn_blocks or not _SEAM_DANGLING_HYPHEN_RE.search(fn_blocks[-1].plain_text.strip()):
            continue
        next_cont_fn = any(
            b.type == "footnote" and (b.continues_from_prev or starts_lowercase(b.plain_text))
            for b in next_page.blocks
        )
        if next_cont_fn:
            continue
        cand = next(
            (
                b
                for b in next_page.blocks
                if b.type not in FURNITURE_BLOCK_TYPES and b.type != "footnote" and starts_lowercase(b.plain_text)
            ),
            None,
        )
        if cand is not None:
            findings.append(
                ValidationFinding(
                    code="cross_type_dangling_hyphen_seam",
                    severity="info" if cand.block_id in confirmed else "warning",
                    page_number=next_page.page_number,
                    block_id=cand.block_id,
                    message=f"Page {pnum} footnote ends on dangling hyphen before non-footnote lowercase {cand.block_id} on page {next_page.page_number}.",
                    evidence={"prev_footnote_block_id": fn_blocks[-1].block_id, "tail": fn_blocks[-1].plain_text.strip()[-24:]},
                )
            )
    return findings


def _strip_combining_ascii(token: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFD", token) if not unicodedata.combining(ch))


def _detect_diacritic_drift(
    content_blocks: list[BlockIR],
    confirmed: set[str],
) -> list[ValidationFinding]:
    by_stem: dict[str, Counter[str]] = defaultdict(Counter)
    locs: dict[tuple[str, str], list[tuple[int, str]]] = defaultdict(list)

    for blk in content_blocks:
        for tok in _WORD_TOKEN_RE.findall(_strip_folio_prefix(blk.plain_text)):
            if tok.isupper():
                continue
            stem = _strip_combining_ascii(tok).casefold()
            if len(stem) < 4:
                continue
            by_stem[stem][tok] += 1
            locs[(stem, tok)].append((blk.page_number, blk.block_id))

    findings: list[ValidationFinding] = []
    for stem, counts in by_stem.items():
        accented = {form: cnt for form, cnt in counts.items() if not form.replace("\u017f", "s").isascii()}
        bare = {form: cnt for form, cnt in counts.items() if form.replace("\u017f", "s").isascii()}
        if len({form.replace("\u017f", "s").casefold() for form in accented}) >= 2:
            forms_summary = ", ".join(f"{k} ({v}x)" for k, v in counts.most_common(4))
            first_form = next(iter(accented))
            pnum, bid = locs[(stem, first_form)][0]
            findings.append(
                ValidationFinding(
                    code="diacritic_drift_advisory",
                    severity="info",
                    page_number=pnum,
                    block_id=bid,
                    message=f"Multiple accented spellings coexist for stem {stem!r}: {forms_summary}; preserve printer ink.",
                    evidence={"forms": dict(counts)},
                )
            )
        cap_acc = {f: c for f, c in accented.items() if f[0].isupper()}
        cap_bare = {f: c for f, c in bare.items() if f[0].isupper()}
        if not cap_acc or not cap_bare:
            continue
        acc_total = sum(cap_acc.values())
        bare_total = sum(cap_bare.values())
        if acc_total >= 3 and acc_total >= bare_total * 2:
            dom = max(cap_acc.items(), key=lambda kv: kv[1])[0]
            for b_form in cap_bare:
                for pnum, bid in locs[(stem, b_form)]:
                    sev = "info" if bid in confirmed else "warning"
                    findings.append(
                        ValidationFinding(
                            code="diacritic_drift_advisory",
                            severity=sev,
                            page_number=pnum,
                            block_id=bid,
                            message=f"Proper noun {b_form!r} lacks diacritics here while {dom!r} appears {acc_total}x in volume.",
                            evidence={"bare_form": b_form, "dominant_form": dom},
                        )
                    )
    return findings


def _unclear_findings_for_block(
    blk: BlockIR,
    page_number: int,
    confirmed: set[str],
) -> list[ValidationFinding]:
    out: list[ValidationFinding] = []
    sev = "info" if blk.block_id in confirmed else "warning"
    for sp in blk.spans:
        if sp.tag == "unclear":
            snippet = blk.plain_text[sp.start : sp.end]
            out.append(
                ValidationFinding(
                    code="unclear_span",
                    severity=sev,
                    page_number=page_number,
                    block_id=blk.block_id,
                    message=f"Uncertain transcription <unclear>{snippet}</unclear> requires scan verification.",
                    evidence={"text": snippet},
                )
            )
    return out


_MIXED_SCRIPT_TOKEN_RE = re.compile(r"[^\W\d_]{2,}")


def _detect_mixed_script_homoglyphs(
    content_blocks: list[BlockIR],
    confirmed: set[str],
) -> list[ValidationFinding]:
    """Flag intra-word mixed Cyrillic+Greek/Latin homoglyph substitutions."""
    findings: list[ValidationFinding] = []
    for blk in content_blocks:
        for tok in _MIXED_SCRIPT_TOKEN_RE.findall(_strip_folio_prefix(blk.plain_text)):
            scripts = {
                unicodedata.name(ch, "").split(" ", 1)[0]
                for ch in tok
                if ch.isalpha() and not unicodedata.category(ch).startswith("M")
            }
            if "CYRILLIC" in scripts and ("GREEK" in scripts or "LATIN" in scripts):
                sev = "info" if blk.block_id in confirmed else "warning"
                findings.append(
                    ValidationFinding(
                        code="mixed_script_homoglyph",
                        severity=sev,
                        page_number=blk.page_number,
                        block_id=blk.block_id,
                        message=f"Mixed-script homoglyph token {tok!r} combines {', '.join(sorted(scripts))}; verify against scan.",
                        evidence={"token": tok, "scripts": sorted(scripts)},
                    )
                )
    return findings


def diacritic_and_script_integrity(
    ast: CollectionAST,
    *,
    confirmed_block_ids: set[str] | None = None,
) -> list[ValidationFinding]:
    """Flag uncomposed NFD sequences, intra-book diacritic drift, unclear spans, and rare chars."""
    confirmed = confirmed_block_ids or set()
    findings: list[ValidationFinding] = []
    content_blocks: list[BlockIR] = []
    char_counts: Counter[str] = Counter()
    char_first_loc: dict[str, tuple[int, str]] = {}

    for page in ast.pages:
        if page.failed_closed:
            continue
        for blk in page.blocks:
            if blk.type in FURNITURE_BLOCK_TYPES:
                if blk.type == "noise":
                    findings.extend(_unclear_findings_for_block(blk, page.page_number, confirmed))
                continue
            content_blocks.append(blk)
            if unicodedata.normalize("NFC", blk.plain_text) != blk.plain_text or (
                unicodedata.normalize("NFC", blk.tagged_text) != blk.tagged_text
            ):
                findings.append(
                    ValidationFinding(
                        code="uncomposed_nfd_sequence",
                        severity="warning",
                        page_number=page.page_number,
                        block_id=blk.block_id,
                        message=f"Block {blk.block_id} contains uncomposed NFD combining characters; expected canonical NFC.",
                    )
                )
            findings.extend(_unclear_findings_for_block(blk, page.page_number, confirmed))
            for ch in blk.plain_text:
                if not ch.isascii() and ch.isalpha():
                    char_counts[ch] += 1
                    char_first_loc.setdefault(ch, (page.page_number, blk.block_id))

    findings.extend(_detect_diacritic_drift(content_blocks, confirmed))
    findings.extend(_detect_mixed_script_homoglyphs(content_blocks, confirmed))

    rare_emitted = 0
    for ch, cnt in char_counts.items():
        if cnt == 1 and rare_emitted < 10:
            pnum, bid = char_first_loc[ch]
            rare_emitted += 1
            findings.append(
                ValidationFinding(
                    code="rare_character_advisory",
                    severity="info",
                    page_number=pnum,
                    block_id=bid,
                    message=f"Single-occurrence character {ch!r} (U+{ord(ch):04X}) on page {pnum}; optional scan spot-check.",
                    evidence={"char": ch, "codepoint": f"U+{ord(ch):04X}"},
                )
            )
    return findings


_TABLE_DATA_ROLES = frozenset({"data", "subtotal", "total"})


def _row_col_count(blk: BlockIR) -> int:
    return sum(c.colspan for c in blk.cells) if blk.cells else len(blk.tagged_text.split("|"))


def _iter_table_row_runs(ast: CollectionAST) -> list[list[BlockIR]]:
    runs: list[list[BlockIR]] = []
    cur: list[BlockIR] = []
    for page in ast.pages:
        if page.failed_closed:
            continue
        for blk in page.blocks:
            if blk.type in FURNITURE_BLOCK_TYPES or blk.type == "footnote":
                continue
            if blk.type == "table_row":
                cur.append(blk)
            elif cur:
                runs.append(cur)
                cur = []
    if cur:
        runs.append(cur)
    return runs


def _annotate_table_run_cols(run: list[BlockIR]) -> list[tuple[BlockIR, int, int]]:
    annotated: list[tuple[BlockIR, int, int]] = []
    active_rowspans: list[list[int]] = []
    for blk in run:
        own_cols = _row_col_count(blk)
        carried = sum(col_w for _, col_w in active_rowspans)
        annotated.append((blk, own_cols, own_cols + carried))
        next_active = [[rem - 1, col_w] for rem, col_w in active_rowspans if rem > 1]
        for cell in (blk.cells or ()):
            if cell.rowspan > 1:
                next_active.append([cell.rowspan - 1, cell.colspan])
        active_rowspans = next_active
    return annotated


def table_integrity(
    ast: CollectionAST,
    *,
    confirmed_block_ids: set[str] | None = None,
) -> list[ValidationFinding]:
    """Flag data/subtotal/total rows and multi-column headers missing columns inside multi-column tables."""
    confirmed = set(confirmed_block_ids or ())
    findings: list[ValidationFinding] = []
    for run in _iter_table_row_runs(ast):
        annotated = _annotate_table_run_cols(run)
        data_cols = [own for b, own, _ in annotated if (b.table_role or "data") in _TABLE_DATA_ROLES]
        max_cols = max(data_cols, default=0)
        if max_cols < 2:
            continue
        for blk, own_cols, eff_cols in annotated:
            role = blk.table_role or "data"
            bad_data = role in _TABLE_DATA_ROLES and eff_cols < max_cols
            bad_header = role == "header" and 1 < eff_cols < max_cols
            if bad_data or bad_header:
                findings.append(
                    ValidationFinding(
                        code="table_column_mismatch",
                        severity="info" if blk.block_id in confirmed else "warning",
                        page_number=blk.page_number,
                        block_id=blk.block_id,
                        message=(
                            f"Table row {blk.block_id} ({role}) has {own_cols} column(s) in a "
                            f"{max_cols}-column table; verify cells/column alignment."
                        ),
                        evidence={
                            "row_columns": own_cols,
                            "effective_columns": eff_cols,
                            "expected_columns": max_cols,
                            "table_role": role,
                        },
                    )
                )
    return findings


def folio_non_monotonic(ast: CollectionAST) -> list[ValidationFinding]:
    """Advisory check flagging printed Arabic folio regressions or unexpected single-page jumps."""
    findings: list[ValidationFinding] = []
    prev_p: int | None = None
    prev_f: int | None = None
    for page in ast.pages:
        if page.failed_closed or not page.printed_folio or not is_valid_printed_folio(page.printed_folio, page.page_number):
            continue
        cleaned = _FOLIO_WORD_PREFIX_RE.sub("", page.printed_folio.strip()).strip(" []().—–-")
        if not cleaned.isdigit():
            continue
        fval = int(cleaned)
        if prev_p is not None and prev_f is not None:
            if fval < prev_f:
                findings.append(
                    ValidationFinding(
                        code="folio_non_monotonic",
                        severity="info",
                        page_number=page.page_number,
                        message=f"Printed folio {fval} on page {page.page_number} regresses below previous folio {prev_f} (page {prev_p}).",
                        evidence={"prev_page": prev_p, "prev_folio": prev_f, "folio": fval},
                    )
                )
            elif page.page_number - prev_p == 1 and abs((fval - prev_f) - 1) > 1:
                findings.append(
                    ValidationFinding(
                        code="folio_non_monotonic",
                        severity="info",
                        page_number=page.page_number,
                        message=f"Printed folio jumps from {prev_f} (page {prev_p}) to {fval} (page {page.page_number}).",
                        evidence={"prev_page": prev_p, "prev_folio": prev_f, "folio": fval},
                    )
                )
        prev_p, prev_f = page.page_number, fval
    return findings


_ORDER_EXCLUDED_TYPES = frozenset({"margin_note", "footnote", "illustration", "facsimile_plate"})


def _check_page_reading_order(
    page_number: int,
    blocks: list[BlockIR],
    human_confirmed: set[str],
) -> list[ValidationFinding]:
    non_furn = [b for b in blocks if b.type not in FURNITURE_BLOCK_TYPES]
    out: list[ValidationFinding] = []
    cols_main = [(b, b.alignment) for b in non_furn if b.type != "footnote" and b.alignment in {"two_column_left", "two_column_right"}]
    cols_fn = [(b, b.alignment) for b in non_furn if b.type == "footnote" and b.alignment in {"two_column_left", "two_column_right"}]
    for cols in (cols_main, cols_fn):
        if sum(1 for (_, a), (_, b) in zip(cols, cols[1:]) if a != b) >= 2:
            out.append(
                ValidationFinding(
                    code="reading_order_inversion",
                    severity="info",
                    page_number=page_number,
                    block_id=cols[0][0].block_id,
                    message=f"Two-column alignment alternates repeatedly on page {page_number}; verify reading order.",
                )
            )
            break
    single = [
        b
        for b in non_furn
        if len(b.bbox) == 4
        and b.type not in _ORDER_EXCLUDED_TYPES
        and b.alignment not in {"two_column_left", "two_column_right"}
    ]
    for prev_b, cur_b in zip(single, single[1:]):
        x_overlap = min(prev_b.bbox[2], cur_b.bbox[2]) - max(prev_b.bbox[0], cur_b.bbox[0])
        if x_overlap > 0 and prev_b.bbox[1] - cur_b.bbox[1] > 60:
            out.append(
                ValidationFinding(
                    code="reading_order_inversion",
                    severity="info",
                    page_number=page_number,
                    block_id=cur_b.block_id,
                    message=(
                        f"Block {cur_b.block_id} ({cur_b.type}) y0={cur_b.bbox[1]} jumps upward above "
                        f"{prev_b.block_id} ({prev_b.type}) y0={prev_b.bbox[1]} on page {page_number}."
                    ),
                    evidence={
                        "prev_block_id": prev_b.block_id,
                        "prev_y0": prev_b.bbox[1],
                        "cur_y0": cur_b.bbox[1],
                        "confirmed": cur_b.block_id in human_confirmed,
                    },
                )
            )
    return out


def _check_reading_order_and_columns(ast: CollectionAST, human_confirmed: set[str]) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for page in ast.pages:
        if not page.failed_closed:
            findings.extend(_check_page_reading_order(page.page_number, page.blocks, human_confirmed))
    return findings


def _check_undeclared_cyrillic_blocks(
    ast: CollectionAST,
    confirmed: set[str],
    declared_scripts: list[str] | tuple[str, ...] | set[str] | None,
) -> list[ValidationFinding]:
    decl = {str(s).strip().casefold() for s in (declared_scripts or ()) if str(s).strip()}
    if "cyrl" in decl or "cyrillic" in decl or ast.language.casefold().startswith("ru"):
        return []
    findings: list[ValidationFinding] = []
    for page in ast.pages:
        if page.failed_closed:
            continue
        for blk in page.blocks:
            if blk.type in FURNITURE_BLOCK_TYPES:
                continue
            if m := _CYRILLIC_CHAR_RE.search(blk.plain_text):
                findings.append(
                    ValidationFinding(
                        code="undeclared_cyrillic_homoglyph",
                        severity="info" if blk.block_id in confirmed else "warning",
                        page_number=page.page_number,
                        block_id=blk.block_id,
                        message=f"Undeclared Cyrillic character {m.group(0)!r} (U+{ord(m.group(0)):04X}) in block {blk.block_id}.",
                        evidence={"char": m.group(0)},
                    )
                )
    return findings


def _check_wave1_block_and_unit_gates(ast: CollectionAST, confirmed: set[str]) -> list[ValidationFinding]:
    findings: list[ValidationFinding] = []
    for page in ast.pages:
        if page.failed_closed:
            continue
        for blk in page.blocks:
            sev = "info" if blk.block_id in confirmed else "warning"
            if blk.type == "table_row" and (
                any(c.text.count("\n") >= 4 for c in (blk.cells or ())) or blk.tagged_text.count("\n") >= 4
            ):
                findings.append(
                    ValidationFinding(
                        code="collapsed_multiline_table_cell",
                        severity=sev,
                        page_number=page.page_number,
                        block_id=blk.block_id,
                        message=f"Table row {blk.block_id} embeds >=4 newlines inside cell(s); verify against scan.",
                    )
                )
            if blk.type in {"letter_header", "heading", "table_row"} and (m := _MIXED_I_DIGIT_RE.search(blk.plain_text)):
                findings.append(
                    ValidationFinding(
                        code="mixed_roman_arabic_numeral",
                        severity=sev,
                        page_number=page.page_number,
                        block_id=blk.block_id,
                        message=f"Mixed Roman/Arabic token {m.group(0)!r} in {blk.block_id}; check serif '1' vs 'I'.",
                        evidence={"token": m.group(0)},
                    )
                )
            if blk.type == "footnote" and "<fnref>" in blk.tagged_text:
                findings.append(
                    ValidationFinding(
                        code="fnref_inside_footnote_body",
                        severity=sev,
                        page_number=page.page_number,
                        block_id=blk.block_id,
                        message=f"Footnote block {blk.block_id} contains <fnref> inside its body.",
                    )
                )
            if blk.type == "running_header" and "<fnref>" in blk.tagged_text:
                findings.append(
                    ValidationFinding(
                        code="running_header_with_fnref",
                        severity=sev,
                        page_number=page.page_number,
                        block_id=blk.block_id,
                        message=f"Running header block {blk.block_id} contains <fnref>; likely a misclassified heading.",
                    )
                )
    for lu in ast.letters:
        non_furn = [b for b in lu.blocks if b.type not in FURNITURE_BLOCK_TYPES]
        if non_furn and non_furn[-1].type == "letter_header" and non_furn[-1].epistolary_transition == "starts_new_letter":
            findings.append(
                ValidationFinding(
                    code="trailing_letter_header_in_unit",
                    severity="info" if non_furn[-1].block_id in confirmed else "warning",
                    page_number=non_furn[-1].page_number,
                    block_id=non_furn[-1].block_id,
                    letter_id=lu.letter_id,
                    message=f"Letter {lu.letter_id} ends with severed letter_header {non_furn[-1].block_id}.",
                )
            )
    return findings


def _check_duplicate_page_showthrough(
    ast: CollectionAST,
    confirmed: set[str],
) -> list[ValidationFinding]:
    """Flag offset-1 or offset-2 pages whose non-furniture body prose duplicates a prior page (e.g. tissue-guard show-through)."""
    findings: list[ValidationFinding] = []
    page_words: list[tuple[int, set[str], list[str]]] = []
    for page in ast.pages:
        non_furn = [b for b in page.blocks if b.type not in FURNITURE_BLOCK_TYPES]
        words = set(
            tok.casefold()
            for blk in non_furn
            for tok in _WORD_TOKEN_RE.findall(blk.plain_text or "")
        )
        page_words.append((page.page_number, words, [b.block_id for b in non_furn]))
    for idx, (pnum, words, bids) in enumerate(page_words):
        if len(words) < 25:
            continue
        for prev_idx in range(max(0, idx - 2), idx):
            prev_pnum, prev_words, _ = page_words[prev_idx]
            if pnum - prev_pnum > 2 or len(prev_words) < 25:
                continue
            union = len(words | prev_words)
            jaccard = (len(words & prev_words) / union) if union else 0.0
            if jaccard >= 0.60:
                sev = "info" if (bids and all(bid in confirmed for bid in bids)) else "warning"
                findings.append(
                    ValidationFinding(
                        code="duplicate_page_showthrough",
                        severity=sev,
                        page_number=pnum,
                        block_id=bids[0] if bids else None,
                        message=(
                            f"Page {pnum} duplicates {jaccard:.0%} of body vocabulary from page {prev_pnum} "
                            "(likely translucent tissue-guard show-through or double scan)."
                        ),
                        evidence={"source_page": prev_pnum, "jaccard": round(jaccard, 4)},
                    )
                )
                break
    return findings


def run_ast_validators(
    ast: CollectionAST,
    *,
    proof_ledger: dict[str, Any] | None = None,
    declared_scripts: list[str] | tuple[str, ...] | set[str] | None = None,
) -> list[ValidationFinding]:
    """Run all two-tier archival validators on `ast`, updating `ast.findings` in place."""
    human_confirmed = _collect_confirmed_block_ids(ast, proof_ledger, human_only=True)
    findings: list[ValidationFinding] = [
        ValidationFinding(
            code="failed_closed_page",
            severity="blocker",
            page_number=p.page_number,
            message=(
                f"[Page {p.page_number} unavailable — inspect source scan] "
                f"({p.failure_reason or 'extraction failed closed'})"
            ),
            evidence={"failure_reason": p.failure_reason or "failed_closed"},
        )
        for p in ast.pages
        if p.failed_closed
    ]
    findings.extend(source_block_coverage(ast))
    findings.extend(control_char_or_mojibake(ast))
    findings.extend(furniture_leak(ast, confirmed_block_ids=human_confirmed))
    findings.extend(footnote_parity(ast, confirmed_block_ids=human_confirmed))
    findings.extend(epistolary_boundary_anomalies(ast, confirmed_block_ids=human_confirmed))
    findings.extend(diacritic_and_script_integrity(ast, confirmed_block_ids=human_confirmed))
    findings.extend(table_integrity(ast, confirmed_block_ids=human_confirmed))
    findings.extend(folio_non_monotonic(ast))
    findings.extend(_check_layout_and_empty_blocks(ast, human_confirmed))
    findings.extend(_check_cross_type_dangling_hyphen_seams(ast, human_confirmed))
    findings.extend(_check_reading_order_and_columns(ast, human_confirmed))
    findings.extend(_check_undeclared_cyrillic_blocks(ast, human_confirmed, declared_scripts))
    findings.extend(_check_wave1_block_and_unit_gates(ast, human_confirmed))
    findings.extend(_check_duplicate_page_showthrough(ast, human_confirmed))
    preserved = [f for f in (ast.findings or ()) if f.code in _COMPILER_PRESERVED_FINDING_CODES]
    findings.extend(preserved)
    seen_keys: set[tuple[Any, ...]] = set()
    deduped: list[ValidationFinding] = []
    for f in findings:
        key = (f.code, f.severity, f.page_number, f.block_id, f.letter_id, f.message)
        if key not in seen_keys:
            seen_keys.add(key)
            deduped.append(f)
    ast.findings = deduped
    return deduped
