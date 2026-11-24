"""ROLE: Unified CollectionAST compiler with cross-page stitching and dual footnote projection.
INPUTS: PageIR list (or run_dir on disk), human corrections/proof_ledger, letter_map, chapter_map.
OUTPUTS: Complete CollectionAST serving both Whole-Book Editions and Standalone Online Letters.
INVARIANT: 100% conservation of non-furniture blocks; zero content-word regexes; zero validation imports.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from lanterns.core.config import BookConfig
from lanterns.core.models import (
    FURNITURE_BLOCK_TYPES,
    BlockIR,
    BookSection,
    CollectionAST,
    FootnoteItem,
    LetterUnit,
    PageIR,
    ValidationFinding,
)
from lanterns.core.tags import (
    SYMBOL_NOTE_LABELS,
    book_uses_numeric_fnref,
    build_page_legacy_sup_map,
    extract_inline_markers,
    normalize_note_label,
    parse_tagged_text,
    resolve_endnote_row_target,
    split_side_by_side_footnote_tagged,
    strip_redundant_leading_label,
)
from lanterns.extraction.line_wraps import (
    apply_cross_page_prose_joins as _apply_cross_page_prose_joins,
    count_corpus_word_forms,
    dedup_or_join_cross_page_tagged,
    resolve_page_ir_line_wraps,
    starts_lowercase as _starts_lowercase,
)
from lanterns.extraction.normalize import (
    match_shared_or_same_page_footnote as _match_shared_or_same_page_footnote,
    promote_attested_legacy_sup_callouts as _promote_attested_legacy_sup_callouts,
    promote_page_symbol_callouts as _promote_page_symbol_callouts,
    repair_pages_for_compile as _repair_pages_for_compile,
)
from lanterns.extraction.pipeline import (
    load_pages_from_run_dir,
    read_ledger_spend as _read_ledger_spend,
    resolve_compile_pages,
)
from lanterns.extraction.structure_pass import coalesce_phantom_plan_units, load_structure_auto
from lanterns.epistolary.corrections import (
    apply_corrections_and_proof_overlay,
    load_chapter_map,
    load_letter_map,
    load_structure_overrides,
)
from lanterns.epistolary.segmentation import segment_epistolary_collection
from lanterns.epistolary.structure_compile import (
    compile_from_structure_plan,
    populate_section_units_from_items,
)

__all__ = [
    "compile_collection_ast",
    "load_pages_from_run_dir",
    "normalize_note_label",
    "resolve_block_callout_targets",
]

_LEADING_WORD_NO_TAG_RE = re.compile(r"^([^\s<]+)(?:\s+(.*))?$", re.DOTALL)
_TRAILING_HYPHEN_RE = re.compile(r"([-‐])((?:</(?:i|b|sc|fnref|sup|sub|unclear)>)*)\s*$")
_ENDNOTE_PAGE_RE = re.compile(r"^Pages?\s+(\d+|[ivxlcdm]+)\b", re.IGNORECASE)
_LEGEND_CARRIER_TYPES = frozenset({"dateline", "letter_header", "salutation"})
_strip_redundant_leading_label = strip_redundant_leading_label


def _join_hyphenated_tagged(left_tagged: str, right_tagged: str) -> str:
    hyph_match = _TRAILING_HYPHEN_RE.search(left_tagged)
    word_match = _LEADING_WORD_NO_TAG_RE.match(right_tagged.lstrip())
    if hyph_match and word_match and _starts_lowercase(word_match.group(1)):
        head_word = word_match.group(1)
        rest = (word_match.group(2) or "").strip()
        closing_tags = hyph_match.group(2)
        stem_left = left_tagged[: hyph_match.start()]
        joined_word = f"{stem_left}{head_word}{closing_tags}"
        return f"{joined_word} {rest}".strip() if rest else joined_word
    return f"{left_tagged.rstrip()} {right_tagged.lstrip()}".strip()


def _append_footnote_continuation(
    parent: FootnoteItem,
    blk: BlockIR,
    *,
    join_inline: bool,
    raw_text: str | None = None,
) -> None:
    src = blk.tagged_text if raw_text is None else raw_text
    joined_raw = (
        _join_hyphenated_tagged(parent.tagged_text, src)
        if join_inline
        else f"{parent.tagged_text.rstrip()}\n\n{src.lstrip()}"
    )
    tagged, plain, _ = parse_tagged_text(joined_raw)
    parent.tagged_text = tagged
    parent.plain_text = plain
    parent.block_ids = list(dict.fromkeys([*parent.block_ids, blk.block_id]))


def _detect_unlabelled_next_num_footnote(seg_text: str, active_on_page: FootnoteItem | None) -> str | None:
    if active_on_page is None:
        return None
    prev_lbl = normalize_note_label(active_on_page.label)
    if not (prev_lbl.isascii() and prev_lbl.isdigit()):
        return None
    next_n = int(prev_lbl) + 1
    m = re.match(
        rf"^\s*(?:<(?:sup|fnref|i|b)>\s*)?({next_n})(?:\s*</(?:sup|fnref|i|b)>)?(?:\s*[.)](?=\s|$)|\s+\S)",
        seg_text,
    )
    return str(next_n) if m is not None else None


def _stitch_footnote_segment(
    assembled: list[FootnoteItem],
    active_on_page: FootnoteItem | None,
    *,
    page: PageIR,
    blk: BlockIR,
    eff_lbl: str,
    seg_text: str,
    target_page: int | None,
    target_folio: str | None,
    page_seq: dict[int, int],
    last_page_by_fn: dict[str, int],
) -> FootnoteItem:
    if not eff_lbl and not blk.continues_from_prev:
        eff_lbl = _detect_unlabelled_next_num_footnote(seg_text, active_on_page) or ""

    if (blk.continues_from_prev or target_page is None) and not eff_lbl and active_on_page is None and assembled:
        max_gap = 4 if blk.continues_from_prev else 1
        candidates = [
            fn
            for fn in assembled
            if 0 < page.page_number - last_page_by_fn.get(fn.footnote_id, fn.origin_page) <= max_gap
        ]
        if candidates:
            target = candidates[-1]
            _append_footnote_continuation(target, blk, join_inline=bool(blk.continues_from_prev), raw_text=seg_text)
            last_page_by_fn[target.footnote_id] = page.page_number
            return target

    if not eff_lbl and (active_on_page is not None or (target_page is not None and assembled)):
        parent = active_on_page or assembled[-1]
        _append_footnote_continuation(parent, blk, join_inline=blk.continues_from_prev, raw_text=seg_text)
        last_page_by_fn[parent.footnote_id] = page.page_number
        return parent

    orig_p = target_page or page.page_number
    seq = page_seq.get(orig_p, 0) + 1
    page_seq[orig_p] = seq
    fn_id = f"fn-p{orig_p:04d}-{seq}"
    cleaned_raw = _strip_redundant_leading_label(seg_text, eff_lbl)
    tagged, plain, _ = parse_tagged_text(cleaned_raw)
    new_fn = FootnoteItem(
        footnote_id=fn_id,
        label=eff_lbl,
        origin_page=orig_p,
        origin_folio=target_folio or blk.printed_folio or page.printed_folio,
        block_ids=[blk.block_id],
        tagged_text=tagged,
        plain_text=plain,
    )
    assembled.append(new_fn)
    last_page_by_fn[fn_id] = page.page_number
    return new_fn


def _stitch_footnotes(pages: list[PageIR]) -> dict[str, FootnoteItem]:
    folio_to_pnum = {
        p.printed_folio.strip(): p.page_number
        for p in pages
        if not p.failed_closed and p.printed_folio and p.printed_folio.strip()
    }
    assembled: list[FootnoteItem] = []
    page_seq: dict[int, int] = {}
    last_page_by_fn: dict[str, int] = {}
    endnote_target_page: int | None = None
    endnote_target_folio: str | None = None

    for page in pages:
        if page.failed_closed:
            continue
        active_on_page: FootnoteItem | None = None
        for blk in page.blocks:
            if blk.type == "heading" and (m_end := _ENDNOTE_PAGE_RE.match(blk.plain_text.strip())):
                endnote_target_folio = m_end.group(1)
                endnote_target_page = folio_to_pnum.get(endnote_target_folio)
                active_on_page = None
                continue
            if (blk.type == "heading" and blk.heading_level == 1) or blk.type in {"letter_header", "index_entry"}:
                endnote_target_page = endnote_target_folio = None
            if blk.type != "footnote":
                continue

            endnote_target_page, endnote_target_folio, raw_lbl, row_text = resolve_endnote_row_target(
                blk.tagged_text,
                blk.note_label,
                folio_to_pnum,
                page.page_number,
                endnote_target_page,
                endnote_target_folio,
            )
            base_lbl = normalize_note_label(raw_lbl)
            for seg_idx, (seg_lbl, seg_text) in enumerate(split_side_by_side_footnote_tagged(row_text)):
                eff_lbl = seg_lbl or (base_lbl if seg_idx == 0 else "")
                active_on_page = _stitch_footnote_segment(
                    assembled,
                    active_on_page,
                    page=page,
                    blk=blk,
                    eff_lbl=eff_lbl,
                    seg_text=seg_text,
                    target_page=endnote_target_page,
                    target_folio=endnote_target_folio,
                    page_seq=page_seq,
                    last_page_by_fn=last_page_by_fn,
                )
    return {fn.footnote_id: fn for fn in assembled}


def _block_callout_markers(blk: BlockIR, *, allow_legacy_sup: bool) -> list[str]:
    markers = extract_inline_markers(blk.tagged_text, allow_legacy_sup=allow_legacy_sup)
    if blk.type != "table_row" or not blk.cells:
        return markers
    t_counts = Counter(markers)
    for cell in blk.cells:
        for m in extract_inline_markers(cell.text, allow_legacy_sup=allow_legacy_sup):
            if t_counts[m] > 0:
                t_counts[m] -= 1
            else:
                markers.append(m)
    return markers


def _collect_page_callout_labels(
    pages: list[PageIR],
    *,
    allow_legacy_sup: bool = True,
    page_sup_map: dict[int, bool] | None = None,
) -> dict[int, Counter[str]]:
    return {
        page.page_number: Counter(
            normalize_note_label(raw_m)
            for blk in page.blocks
            if blk.type not in FURNITURE_BLOCK_TYPES and blk.type != "footnote"
            for raw_m in _block_callout_markers(
                blk,
                allow_legacy_sup=(page_sup_map or {}).get(page.page_number, allow_legacy_sup),
            )
        )
        for page in pages
        if not page.failed_closed
    }


def _unclaimed_with_label(notes: list[FootnoteItem], marker_norm: str) -> list[FootnoteItem]:
    return [fn for fn in notes if not fn.referenced_in_block_ids and normalize_note_label(fn.label) == marker_norm]


def _match_single_callout(
    marker_norm: str,
    page_num: int,
    notes_by_page: dict[int, list[FootnoteItem]],
    page_callout_labels: dict[int, Counter[str]],
    *,
    continues_from_prev: bool = False,
) -> FootnoteItem | None:
    prev_unclaimed = _unclaimed_with_label(notes_by_page.get(page_num - 1, []), marker_norm)
    same_unclaimed = _unclaimed_with_label(notes_by_page.get(page_num, []), marker_norm)
    if prev_unclaimed and (not same_unclaimed or continues_from_prev):
        return prev_unclaimed[0]
    if same_unclaimed:
        return same_unclaimed[0]
    next_unclaimed = _unclaimed_with_label(notes_by_page.get(page_num + 1, []), marker_norm)
    if len(next_unclaimed) > page_callout_labels.get(page_num + 1, Counter()).get(marker_norm, 0):
        return next_unclaimed[0]
    return _match_shared_or_same_page_footnote(marker_norm, page_num, notes_by_page, page_callout_labels)


def _link_block_callouts(
    page_num: int,
    blk: BlockIR,
    *,
    allow_legacy_sup: bool,
    notes_by_page: dict[int, list[FootnoteItem]],
    page_callout_labels: dict[int, Counter[str]],
    margin_labels: set[str],
    legend_by_sym: dict[str, tuple[FootnoteItem, int]],
    refs_by_block: dict[str, list[str]],
    findings: list[ValidationFinding],
) -> None:
    own_lbl = normalize_note_label(blk.note_label) if blk.type == "footnote" else ""
    if blk.type == "footnote" and own_lbl in SYMBOL_NOTE_LABELS:
        legend_by_sym.pop(own_lbl, None)
    for raw_marker in _block_callout_markers(blk, allow_legacy_sup=allow_legacy_sup):
        m_norm = normalize_note_label(raw_marker)
        if not m_norm:
            continue
        is_fn_self = blk.type == "footnote" and (
            m_norm == own_lbl
            or (m_norm not in SYMBOL_NOTE_LABELS and f"<fnref>{raw_marker}" not in blk.tagged_text and not own_lbl)
        )
        if is_fn_self:
            continue
        matched = _match_single_callout(
            m_norm,
            page_num,
            notes_by_page,
            page_callout_labels,
            continues_from_prev=blk.continues_from_prev,
        )
        if matched is None and m_norm in SYMBOL_NOTE_LABELS and blk.type in _LEGEND_CARRIER_TYPES:
            leg_hit = legend_by_sym.get(m_norm)
            if leg_hit is not None and 0 <= page_num - leg_hit[1] <= 2:
                matched = leg_hit[0]
        if matched is None:
            if blk.type == "toc_entry" or m_norm in margin_labels:
                continue
            findings.append(
                ValidationFinding(
                    code="unmatched_callout",
                    severity="warning",
                    page_number=page_num,
                    block_id=blk.block_id,
                    message=(
                        f"Inline footnote callout {raw_marker!r} on p. {blk.printed_folio or page_num} "
                        "has no matching footnote block."
                    ),
                    evidence={"marker": raw_marker},
                )
            )
            continue
        if m_norm in SYMBOL_NOTE_LABELS and blk.type in _LEGEND_CARRIER_TYPES:
            legend_by_sym[m_norm] = (matched, page_num)
        matched.referenced_in_block_ids = list(dict.fromkeys([*matched.referenced_in_block_ids, blk.block_id]))
        refs_by_block.setdefault(blk.block_id, []).append(matched.footnote_id)


def _link_callouts_to_footnotes(
    pages: list[PageIR],
    footnotes: dict[str, FootnoteItem],
) -> tuple[dict[str, list[str]], list[ValidationFinding]]:
    notes_by_page: dict[int, list[FootnoteItem]] = {}
    for fn in footnotes.values():
        notes_by_page.setdefault(fn.origin_page, []).append(fn)
    page_sup_map = build_page_legacy_sup_map(pages, notes_by_page)
    page_callout_labels = _collect_page_callout_labels(pages, allow_legacy_sup=not book_uses_numeric_fnref(pages), page_sup_map=page_sup_map)

    refs_by_block: dict[str, list[str]] = {}
    findings: list[ValidationFinding] = []
    legend_by_sym: dict[str, tuple[FootnoteItem, int]] = {}
    for page in pages:
        if page.failed_closed:
            continue
        margin_labels = {
            normalize_note_label(b.note_label) for b in page.blocks if b.type == "margin_note" and b.note_label
        }
        page_allow_sup = page_sup_map.get(page.page_number, True)
        for blk in page.blocks:
            if blk.type in FURNITURE_BLOCK_TYPES:
                continue
            _link_block_callouts(
                page.page_number,
                blk,
                allow_legacy_sup=page_allow_sup,
                notes_by_page=notes_by_page,
                page_callout_labels=page_callout_labels,
                margin_labels=margin_labels,
                legend_by_sym=legend_by_sym,
                refs_by_block=refs_by_block,
                findings=findings,
            )

    for fn in [fn for fn in footnotes.values() if not fn.referenced_in_block_ids]:
        fn.is_orphan = True
        folio_disp = fn.origin_folio or str(fn.origin_page)
        findings.append(
            ValidationFinding(
                code="unlinked_footnote",
                severity="warning",
                page_number=fn.origin_page,
                block_id=fn.block_ids[0] if fn.block_ids else None,
                message=f"[Unlinked note, p. {folio_disp}] Footnote {fn.footnote_id} ({fn.label or 'unlabelled'}) has no matching inline callout.",
                evidence={"footnote_id": fn.footnote_id, "label": fn.label},
            )
        )
    return refs_by_block, findings


def resolve_block_callout_targets(
    block: BlockIR,
    footnotes: Mapping[str, FootnoteItem],
    *,
    allow_legacy_sup: bool | None = None,
) -> list[tuple[str, str]]:
    """Return ordered `(raw_marker, footnote_id)` pairs for inline callouts in `block`."""
    candidates = [fn for fn in footnotes.values() if block.block_id in fn.referenced_in_block_ids]
    if not candidates:
        return []
    eff_sup = ("<fnref>" not in block.tagged_text) if allow_legacy_sup is None else allow_legacy_sup
    used_ids: set[str] = set()
    resolved: list[tuple[str, str]] = []
    for raw_marker in _block_callout_markers(block, allow_legacy_sup=eff_sup):
        m_norm = normalize_note_label(raw_marker)
        chosen = next(
            (fn for fn in candidates if fn.footnote_id not in used_ids and normalize_note_label(fn.label) == m_norm),
            None,
        ) or next((fn for fn in candidates if normalize_note_label(fn.label) == m_norm), None)
        if chosen is not None:
            used_ids.add(chosen.footnote_id)
            resolved.append((raw_marker, chosen.footnote_id))
    return resolved


def _expand_transitive_footnotes(
    seed_fids: list[str],
    footnotes: Mapping[str, FootnoteItem],
    refs_by_block: Mapping[str, list[str]],
) -> list[str]:
    ordered = list(dict.fromkeys(seed_fids))
    seen = set(ordered)
    queue = list(ordered)
    while queue:
        fid = queue.pop(0)
        fn = footnotes.get(fid)
        if fn is None:
            continue
        for fn_bid in fn.block_ids:
            for sfid in refs_by_block.get(fn_bid, ()):
                if sfid not in seen:
                    seen.add(sfid)
                    ordered.append(sfid)
                    queue.append(sfid)
    return ordered


def _project_letter_footnotes(
    letters: list[LetterUnit],
    footnotes: dict[str, FootnoteItem],
    refs_by_block: dict[str, list[str]],
) -> None:
    for lu in letters:
        frame_and_letter = [*lu.preceding_editorial_block_ids, *lu.block_ids, *lu.following_editorial_block_ids]
        direct = [fid for bid in frame_and_letter for fid in refs_by_block.get(bid, [])]
        lu.footnote_ids = _expand_transitive_footnotes(direct, footnotes, refs_by_block)
        for fid in lu.footnote_ids:
            footnotes[fid].referenced_in_letter_ids = list(
                dict.fromkeys([*footnotes[fid].referenced_in_letter_ids, lu.letter_id])
            )


def _project_section_footnotes(
    sections: list[BookSection],
    footnotes: dict[str, FootnoteItem],
    refs_by_block: dict[str, list[str]],
) -> None:
    for sec in sections:
        direct = [fid for item in sec.items for blk in item.blocks for fid in refs_by_block.get(blk.block_id, [])]
        sec.footnote_ids = _expand_transitive_footnotes(direct, footnotes, refs_by_block)
        for unit in sec.units:
            u_dir = [fid for bid in unit.block_ids for fid in refs_by_block.get(bid, [])]
            unit.footnote_ids = _expand_transitive_footnotes(u_dir, footnotes, refs_by_block)
        for fid in sec.footnote_ids:
            footnotes[fid].section_id = footnotes[fid].section_id or sec.section_id


def _project_dual_footnotes(
    sections: list[BookSection],
    letters: list[LetterUnit],
    footnotes: dict[str, FootnoteItem],
    refs_by_block: dict[str, list[str]],
) -> None:
    _project_letter_footnotes(letters, footnotes, refs_by_block)
    _project_section_footnotes(sections, footnotes, refs_by_block)
    if not sections:
        return
    for fn in footnotes.values():
        if fn.section_id is not None:
            continue
        target_sec = next((s for s in sections if s.start_page <= fn.origin_page <= s.end_page), None) or min(
            sections,
            key=lambda s: min(abs(s.start_page - fn.origin_page), abs(s.end_page - fn.origin_page)),
        )
        fn.section_id = target_sec.section_id
        target_sec.footnote_ids = list(dict.fromkeys([*target_sec.footnote_ids, fn.footnote_id]))


def _resolve_book_metadata(
    book_id: str,
    title: str,
    collection: str,
    author_or_editor: str,
    year: int | None,
    archive_id: str | None,
    active_run_id: str,
    repo_root: str | Path | None,
) -> dict[str, Any]:
    return BookConfig.resolve_collection_defaults(
        book_id,
        title=title,
        collection=collection,
        author_or_editor=author_or_editor,
        year=year,
        archive_id=archive_id,
        active_run_id=active_run_id,
        repo_root=repo_root,
    )


_DASH_CLAUSE_SALUTATION_RE = re.compile(
    r"(?:[—–]|--)\s*[^\W\d_]+(?:\s+(?:[^\W\d_]|[,;:'\"“”‘’()-])+)+[,;]\s*$"
)


def _heal_torn_runin_salutations(
    blocks: list[BlockIR],
    joined_counts: Counter[str],
    hyphen_counts: Counter[str],
    *,
    protected_pages: set[int] | None = None,
) -> list[BlockIR]:
    if len(blocks) < 2:
        return blocks
    prot = frozenset(protected_pages or ())
    out = [b.model_copy(deep=True) for b in blocks]
    for i in range(len(out) - 1):
        a, b = out[i], out[i + 1]
        if a.page_number in prot or b.page_number in prot:
            continue
        if a.type != "salutation" or b.type != "body" or b.epistolary_transition == "starts_new_letter":
            continue
        a_plain = a.plain_text.rstrip()
        has_terminal_sal_punct = a_plain.endswith((",", ":", "!", ";")) and not _DASH_CLAUSE_SALUTATION_RE.search(a_plain)
        if not a_plain or has_terminal_sal_punct or not _starts_lowercase(b.plain_text):
            continue
        l_tag, r_tag = a.tagged_text, b.tagged_text
        if re.search(r"[-‐­⸗](?:</(?:i|b|sc|unclear)>)*\s*$", l_tag):
            l_tag, r_tag = dedup_or_join_cross_page_tagged(l_tag, r_tag, joined_counts, hyphen_counts)
        lt, lp, lsp = parse_tagged_text(l_tag)
        rt, rp, rsp = parse_tagged_text(r_tag)
        out[i] = a.model_copy(
            update={
                "type": "body",
                "line_breaks_preserved": False,
                "continues_to_next": True,
                "tagged_text": lt,
                "plain_text": lp,
                "spans": lsp,
            }
        )
        out[i + 1] = b.model_copy(
            update={"continues_from_prev": True, "tagged_text": rt, "plain_text": rp, "spans": rsp}
        )
    return out


def compile_collection_ast(
    pages: list[PageIR] | None = None,
    *,
    book_id: str = "book",
    title: str = "",
    collection: str = "world-correspondence",
    author_or_editor: str = "",
    year: int | None = None,
    archive_id: str | None = None,
    active_run_id: str = "manual",
    total_pages: int | None = None,
    run_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
    letter_map: dict[str, Any] | None = None,
    chapter_map: dict[str, Any] | None = None,
    corrections: list[dict[str, Any]] | None = None,
    proof_ledger: dict[str, Any] | None = None,
    structure_plan: dict[str, Any] | None = None,
    structure_overrides: dict[str, Any] | None = None,
    total_spend_usd: float | None = None,
) -> CollectionAST:
    """Compile extracted `PageIR`s into a unified `CollectionAST` for Book + Standalone Letter editions."""
    meta = _resolve_book_metadata(
        book_id, title, collection, author_or_editor, year, archive_id, active_run_id, repo_root
    )
    eff_title = str(meta["title"])
    eff_run = str(meta["active_run_id"])
    raw_pages, resolved_run_dir = resolve_compile_pages(pages, run_dir, book_id, eff_run, repo_root)

    overlaid_pages, proof_summary = apply_corrections_and_proof_overlay(
        raw_pages,
        book_id=book_id,
        repo_root=repo_root,
        corrections=corrections,
        proof_ledger=proof_ledger,
    )
    protected_pages = {int(p) for p in (proof_summary.get("protected_pages") or ())}
    witness_dir = resolved_run_dir / "witnesses" if resolved_run_dir else None
    dehyphenated_pages, _ = resolve_page_ir_line_wraps(
        overlaid_pages,
        witness_dir=witness_dir,
        protected_pages=protected_pages,
    )
    folio_pages = _promote_page_symbol_callouts(
        _repair_pages_for_compile(
            dehyphenated_pages,
            locked_note_label_block_ids=proof_summary.get("locked_note_label_block_ids"),
            protected_pages=protected_pages,
        ),
        protected_pages=protected_pages,
    )

    footnotes = _stitch_footnotes(folio_pages)
    folio_pages = _promote_attested_legacy_sup_callouts(folio_pages, footnotes, protected_pages=protected_pages)
    refs_by_block, fn_findings = _link_callouts_to_footnotes(folio_pages, footnotes)
    joined_counts, hyphen_counts = count_corpus_word_forms(folio_pages, witness_dir=witness_dir)
    joined_content_blocks = _heal_torn_runin_salutations(
        _apply_cross_page_prose_joins(folio_pages, witness_dir=witness_dir, protected_pages=protected_pages),
        joined_counts,
        hyphen_counts,
        protected_pages=protected_pages,
    )

    failed_page_nums = {p.page_number for p in folio_pages if p.failed_closed}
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
        for p in folio_pages
        if p.failed_closed
    ]
    for um in proof_summary.get("unmatched_correction_details") or []:
        findings.append(
            ValidationFinding(
                code="unmatched_correction",
                severity="warning",
                page_number=max(1, int(um.get("page_number") or 1)),
                block_id=str(um.get("block_id") or "") or None,
                message=f"Correction {um.get('correction_id') or '(unknown)'} on p. {um.get('page_number')} matched no block.",
                evidence=um,
            )
        )
    for ur_pnum in proof_summary.get("unrestored_human_snapshots") or []:
        findings.append(
            ValidationFinding(
                code="unrestored_human_snapshot",
                severity="warning",
                page_number=int(ur_pnum),
                message=f"Human proofed page {ur_pnum} has no accepted_blocks snapshot in proof_ledger.json.",
                evidence={"page_number": int(ur_pnum)},
            )
        )
    findings.extend(fn_findings)

    all_pnums = [p.page_number for p in folio_pages]
    eff_plan = structure_plan if structure_plan is not None else (
        load_structure_auto(resolved_run_dir) if (letter_map is None and chapter_map is None) else None
    )
    if eff_plan:
        eff_plan = coalesce_phantom_plan_units(eff_plan, joined_content_blocks)
        eff_ovr = load_structure_overrides(book_id, repo_root=repo_root) if structure_overrides is None else structure_overrides
        ovr_findings: list[ValidationFinding] = []
        sections, letters = compile_from_structure_plan(
            joined_content_blocks,
            book_title=eff_title,
            all_page_numbers=all_pnums,
            failed_pages=failed_page_nums,
            structure_plan=eff_plan,
            structure_overrides=eff_ovr,
            findings_out=ovr_findings,
        )
        findings.extend(ovr_findings)
    else:
        eff_letter_map = letter_map if letter_map is not None else load_letter_map(book_id, repo_root=repo_root)
        eff_chapter_map = chapter_map if chapter_map is not None else load_chapter_map(book_id, repo_root=repo_root)
        sections, letters = segment_epistolary_collection(
            joined_content_blocks,
            book_title=eff_title,
            all_page_numbers=all_pnums,
            failed_pages=failed_page_nums,
            letter_map=eff_letter_map,
            chapter_map=eff_chapter_map,
        )
        populate_section_units_from_items(sections, {lu.letter_id: lu for lu in letters}, all_letters=letters)
    _project_dual_footnotes(sections, letters, footnotes, refs_by_block)

    model_breakdown = dict(
        Counter(f"{p.provider}/{p.model}".strip("/") or "unknown" for p in folio_pages if not p.failed_closed)
    )
    eff_total_pages = max(all_pnums, default=0) if total_pages is None else total_pages
    eff_spend = _read_ledger_spend(resolved_run_dir, folio_pages) if total_spend_usd is None else total_spend_usd

    return CollectionAST(
        book_id=book_id,
        collection=str(meta["collection"]),
        title=eff_title,
        subtitle=str(meta.get("subtitle") or ""),
        author_or_editor=str(meta["author_or_editor"]),
        authors=list(meta.get("authors") or ()),
        translators=list(meta.get("translators") or ()),
        publisher=str(meta.get("publisher") or ""),
        imprint=str(meta.get("imprint") or ""),
        year=meta["year"],
        archive_id=meta["archive_id"],
        active_run_id=eff_run,
        language=str(meta["language"]),
        text_direction=meta["text_direction"],
        series_id=meta["series_id"],
        volume_number=meta["volume_number"],
        total_pages=eff_total_pages,
        pages=folio_pages,
        sections=sections,
        letters=letters,
        footnotes=footnotes,
        findings=findings,
        proof_summary=proof_summary,
        model_breakdown=model_breakdown,
        total_spend_usd=eff_spend,
    )
