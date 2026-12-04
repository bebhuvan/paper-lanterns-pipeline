"""ROLE: Dual `StructuralUnit` + `LetterUnit` materialization from `structure_auto` / `structure_overrides` or `$0` offline items.

INPUTS: Joined non-furniture/non-footnote `BlockIR` stream, optional `structure_plan` & `structure_overrides`, or `BookSection`s.
OUTPUTS: Source-ordered `BookSection` (`items` + conserved `units`) and `LetterUnit` projections.
INVARIANT: Zero VLM imports; zero content-word heuristics; 100% block conservation across `sec.units` and `sec.items`.
"""

from __future__ import annotations

from typing import Any, cast

from lanterns.core.display_text import parse_explicit_date_iso, sanitize_calendar_date_iso
from lanterns.core.models import (
    BlockIR,
    BookSection,
    BoundaryAnchor,
    BoundaryConfidence,
    ChildSpan,
    ChildSpanKind,
    CorrespondentRef,
    EpistolaryMetadata,
    LetterUnit,
    PUBLISHABLE_UNIT_KINDS,
    PublishableUnitKind,
    SectionItem,
    SectionKind,
    StructuralUnit,
    StructuralUnitKind,
    ValidationFinding,
    make_boundary_anchor,
)
from lanterns.core.tags import sanitize_plan_unit_label
from lanterns.epistolary.corrections import rebase_boundary_anchor
from lanterns.epistolary.metadata import build_letter_slug, extract_epistolary_metadata, parse_header_metadata_lines
from lanterns.epistolary.segmentation import _assign_unavailable_pages, _link_editorial_framing
from lanterns.extraction.structure_pass import rebalance_plan_unit_margin_notes

_UNIT_KIND_BY_TYPE: dict[str, StructuralUnitKind] = {
    "heading": "apparatus",
    "toc_entry": "apparatus",
    "index_entry": "apparatus",
    "imprint": "apparatus",
    "facsimile_plate": "apparatus",
    "caption": "apparatus",
    "illustration": "apparatus",
    "editorial": "editorial_bridge",
}
_LEADING_PLATE_TYPES = frozenset({"illustration", "facsimile_plate", "caption"})
_UNIT_ID_PREFIX: dict[str, str] = {"diary_entry": "entry"}
_PUBLISHABLE_KIND_MAP: dict[str, PublishableUnitKind] = {"diary_entry": "diary_entry"}


def _split_leading_unnumbered_plates(ublks: list[BlockIR]) -> tuple[list[BlockIR], list[BlockIR]]:
    split_i = 0
    while split_i < len(ublks) and ublks[split_i].type in _LEADING_PLATE_TYPES and not ublks[split_i].printed_folio:
        split_i += 1
    if 0 < split_i < len(ublks) and ublks[split_i].page_number > ublks[split_i - 1].page_number:
        return ublks[:split_i], ublks[split_i:]
    return [], ublks


def _block_unit_kind(btype: str, sec_kind: str) -> StructuralUnitKind:
    return "apparatus" if sec_kind in {"frontmatter", "index", "backmatter"} else _UNIT_KIND_BY_TYPE.get(btype, "narrative")


def _derive_enclosure_children(blocks: list[BlockIR], child_seq: int) -> tuple[list[ChildSpan], int]:
    children: list[ChildSpan] = []
    enc_buf: list[BlockIR] = []
    for blk in blocks:
        if blk.epistolary_transition == "starts_enclosure" and not enc_buf:
            enc_buf = [blk]
        elif enc_buf:
            enc_buf.append(blk)
            if blk.epistolary_transition == "ends_enclosure":
                child_seq += 1
                children.append(
                    ChildSpan(
                        child_id=f"child-{child_seq:04d}",
                        kind="enclosure",
                        start_anchor=make_boundary_anchor(enc_buf[0]),
                        end_anchor=make_boundary_anchor(enc_buf[-1]),
                        block_ids=[b.block_id for b in enc_buf],
                    )
                )
                enc_buf = []
    return children, child_seq


def _flush_block_run_units(
    sec_kind: str,
    blocks: list[BlockIR],
    u_seq: int,
) -> tuple[list[StructuralUnit], int]:
    groups: list[tuple[StructuralUnitKind, list[BlockIR]]] = []
    for blk in blocks:
        ukind = _block_unit_kind(blk.type, sec_kind)
        if groups and (
            groups[-1][0] == ukind
            or (blk.continues_from_prev and {groups[-1][0], ukind} <= {"narrative", "editorial_bridge"})
        ):
            groups[-1][1].append(blk)
        else:
            groups.append((ukind, [blk]))
    units: list[StructuralUnit] = []
    for ukind, gblks in groups:
        u_seq += 1
        units.append(
            StructuralUnit(
                unit_id=f"unit-{u_seq:04d}",
                kind=ukind,
                start_anchor=make_boundary_anchor(gblks[0]),
                end_anchor=make_boundary_anchor(gblks[-1]),
                block_ids=[b.block_id for b in gblks],
            )
        )
    return units, u_seq


def _make_structural_unit(
    unit_id: str,
    kind: StructuralUnitKind,
    blocks: list[BlockIR],
    *,
    children: list[ChildSpan] = (),  # type: ignore[assignment]
    label: str | None = None,
    title: str | None = None,
    senders: list[CorrespondentRef] = (),  # type: ignore[assignment]
    recipients: list[CorrespondentRef] = (),  # type: ignore[assignment]
    place: str | None = None,
    date_raw: str | None = None,
    date_iso: str | None = None,
    footnote_ids: list[str] = (),  # type: ignore[assignment]
) -> StructuralUnit:
    return StructuralUnit(
        unit_id=unit_id,
        kind=kind,
        start_anchor=make_boundary_anchor(blocks[0]),
        end_anchor=make_boundary_anchor(blocks[-1]),
        block_ids=[b.block_id for b in blocks],
        children=list(children),
        label=label,
        title=title,
        senders=list(senders),
        recipients=list(recipients),
        place=place,
        date_raw=date_raw,
        date_iso=date_iso,
        footnote_ids=list(footnote_ids),
    )


def populate_section_units_from_items(
    sections: list[BookSection],
    letters_by_id: dict[str, LetterUnit],
    all_letters: list[LetterUnit] | None = None,
) -> None:
    """Populate 100%-conserving `sec.units` in source order from legacy `sec.items` (`$0` offline path)."""
    by_first_bid = {
        lu.blocks[0].block_id: lu for lu in (all_letters or letters_by_id.values()) if lu.blocks
    }
    u_seq, c_seq = 0, 0
    for sec in sections:
        sec_units: list[StructuralUnit] = []
        for item in sec.items:
            blks = item.blocks
            if not blks:
                continue
            if item.kind == "letter":
                lu = by_first_bid.get(blks[0].block_id) or letters_by_id.get(str(item.letter_id or ""))
                u_seq += 1
                meta = lu.metadata if lu is not None else EpistolaryMetadata()
                children, c_seq = (
                    (lu.children, c_seq) if (lu is not None and lu.children) else _derive_enclosure_children(blks, c_seq)
                )
                if lu is not None:
                    lu.children = children
                sec_units.append(
                    _make_structural_unit(
                        f"unit-{u_seq:04d}",
                        "letter",
                        blks,
                        children=children,
                        label=meta.letter_number_label,
                        senders=meta.senders,
                        recipients=meta.recipients,
                        place=meta.place,
                        date_raw=meta.dateline_plain,
                        date_iso=meta.date_iso,
                        footnote_ids=lu.footnote_ids if lu is not None else [],
                    )
                )
            else:
                run_units, u_seq = _flush_block_run_units(sec.kind, blks, u_seq)
                sec_units.extend(run_units)
        sec.units = sec_units


def _rebase_spec_anchor(raw_anchor: Any, fallback_bid: str, blocks: list[BlockIR], id_to_idx: dict[str, int]) -> int | None:
    if isinstance(raw_anchor, dict) and raw_anchor.get("block_id"):
        rebased = rebase_boundary_anchor(BoundaryAnchor.model_validate(raw_anchor), blocks)
        if rebased in id_to_idx:
            return id_to_idx[rebased]
    return id_to_idx.get(fallback_bid)


def _clamp_indexed_spans(
    raw_specs: list[dict[str, Any]],
    total_len: int,
    default_kind: str,
    default_title: str,
) -> list[dict[str, Any]]:
    ordered = sorted(raw_specs, key=lambda s: int(s["start_idx"]))
    if not ordered:
        return [{"kind": default_kind, "title_plain": default_title, "start_idx": 0, "end_idx": total_len - 1}]
    out: list[dict[str, Any]] = []
    if int(ordered[0]["start_idx"]) > 0:
        out.append({"kind": default_kind, "title_plain": default_title, "start_idx": 0, "end_idx": int(ordered[0]["start_idx"]) - 1})
    for spec in ordered:
        s_i = int(spec["start_idx"])
        if out and s_i <= int(out[-1]["start_idx"]):
            continue
        if out:
            out[-1]["end_idx"] = s_i - 1
        out.append({**spec, "start_idx": s_i, "end_idx": total_len - 1})
    return out


def _record_unanchored(findings_out: list[ValidationFinding] | None, raw_anchor: Any, role: str) -> None:
    if findings_out is None:
        return
    anc = raw_anchor if isinstance(raw_anchor, dict) else {}
    pnum = max(1, int(anc.get("page_number") or 1))
    bid = str(anc.get("block_id") or "") or None
    findings_out.append(
        ValidationFinding(
            code="unanchored_structure_override",
            severity="warning",
            page_number=pnum,
            block_id=bid,
            message=f"Human structure override ({role}) could not anchor to live blocks ({bid or 'unknown'} on p. {pnum}).",
            evidence={"role": role, "anchor": anc},
        )
    )


def _index_overrides(
    overrides: dict[str, Any] | None,
    content_blocks: list[BlockIR],
    findings_out: list[ValidationFinding] | None = None,
) -> tuple[set[str], dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    ovr = overrides or {}
    forbid_ids: set[str] = set()
    for anc in ovr.get("forbid_unit_splits") or []:
        bid = rebase_boundary_anchor(BoundaryAnchor.model_validate(anc), content_blocks)
        if bid:
            forbid_ids.add(bid)
        else:
            _record_unanchored(findings_out, anc, "forbid_unit_splits")

    force_by_bid: dict[str, dict[str, Any]] = {}
    for fs in ovr.get("force_unit_starts") or []:
        bid = rebase_boundary_anchor(BoundaryAnchor.model_validate(fs["anchor"]), content_blocks)
        if bid:
            force_by_bid[bid] = {**fs, "boundary_confidence": "human_mapped", "_locked_keys": frozenset(fs)}
        else:
            _record_unanchored(findings_out, fs.get("anchor"), "force_unit_starts")

    encs_by_start_bid: dict[str, list[dict[str, Any]]] = {}
    for enc in ovr.get("enclosure_spans") or []:
        s_bid = rebase_boundary_anchor(BoundaryAnchor.model_validate(enc["start_anchor"]), content_blocks)
        e_bid = rebase_boundary_anchor(BoundaryAnchor.model_validate(enc["end_anchor"]), content_blocks)
        if s_bid:
            encs_by_start_bid.setdefault(s_bid, []).append(
                {**enc, "start_block_id": s_bid, "end_block_id": e_bid or s_bid, "_source": "human"}
            )
        else:
            _record_unanchored(findings_out, enc.get("start_anchor"), "enclosure_spans")
    return forbid_ids, force_by_bid, encs_by_start_bid


def _apply_override_directives(
    unit_specs: list[dict[str, Any]],
    sec_id_to_idx: dict[str, int],
    forbid_ids: set[str],
    force_by_bid: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    forbid_starts = {sec_id_to_idx[bid] for bid in forbid_ids if bid in sec_id_to_idx}
    ai_by_start = {int(sp["start_idx"]): sp for sp in unit_specs}
    forced_specs: list[dict[str, Any]] = []
    human_starts: set[int] = set()
    for bid, fs in force_by_bid.items():
        if bid not in sec_id_to_idx:
            continue
        s_i = sec_id_to_idx[bid]
        human_starts.add(s_i)
        merged = {**fs, "start_idx": s_i}
        if base := ai_by_start.get(s_i):
            for key in ("senders", "recipients", "place", "date_raw", "date_iso", "label", "title", "children"):
                if key not in fs and base.get(key):
                    merged[key] = base[key]
        forced_specs.append(merged)
    filtered = [
        sp
        for sp in unit_specs
        if int(sp["start_idx"]) not in human_starts and (sp["start_idx"] == 0 or int(sp["start_idx"]) not in forbid_starts)
    ]
    filtered.extend(forced_specs)
    return filtered


def _build_rebased_children(
    raw_children: list[dict[str, Any]],
    unit_blocks: list[BlockIR],
    child_seq: int,
) -> tuple[list[ChildSpan], int]:
    u_idx = {b.block_id: i for i, b in enumerate(unit_blocks)}
    human_spans: list[tuple[int, int, dict[str, Any]]] = []
    ai_spans: list[tuple[int, int, dict[str, Any]]] = []
    for rc in raw_children:
        s_i = _rebase_spec_anchor(rc.get("start_anchor"), str(rc.get("start_block_id") or ""), unit_blocks, u_idx)
        e_i = _rebase_spec_anchor(rc.get("end_anchor"), str(rc.get("end_block_id") or ""), unit_blocks, u_idx)
        if s_i is not None:
            tup = (s_i, max(s_i, e_i if e_i is not None else s_i), rc)
            if rc.get("_source") == "human":
                human_spans.append(tup)
            else:
                ai_spans.append(tup)

    chosen: list[tuple[int, int, dict[str, Any]]] = []
    for span_bucket in (human_spans, ai_spans):
        for s_i, e_i, rc in sorted(span_bucket, key=lambda t: (t[0], t[1])):
            if not any(s_i <= c_end and e_i >= c_start for c_start, c_end, _ in chosen):
                chosen.append((s_i, e_i, rc))
    chosen.sort(key=lambda t: (t[0], t[1]))

    out: list[ChildSpan] = []
    for s_i, e_i, rc in chosen:
        span = unit_blocks[s_i : e_i + 1]
        kind = cast(ChildSpanKind, str(rc.get("kind") or "enclosure"))
        if rc.get("_source") != "human" and kind == "verse_insert":
            v_idxs = [i for i, b in enumerate(span) if b.type in {"verse", "blockquote"}]
            if not v_idxs:
                continue
            span = span[v_idxs[0] : v_idxs[-1] + 1]
        child_seq += 1
        out.append(
            ChildSpan(
                child_id=f"child-{child_seq:04d}",
                kind=kind,
                start_anchor=make_boundary_anchor(span[0]),
                end_anchor=make_boundary_anchor(span[-1]),
                block_ids=[b.block_id for b in span],
                title=rc.get("title"),
                senders=[CorrespondentRef.model_validate(c) for c in (rc.get("senders") or [])],
                recipients=[CorrespondentRef.model_validate(c) for c in (rc.get("recipients") or [])],
                place=rc.get("place"),
                date_raw=rc.get("date_raw"),
                date_iso=rc.get("date_iso"),
            )
        )
    return out, child_seq


def _rebase_cleared_section_start(
    start_anc: Any,
    end_anc: Any,
    e_i: int | None,
    content_blocks: list[BlockIR],
) -> int | None:
    s_page = int((start_anc or {}).get("page_number") or 0)
    max_page = content_blocks[e_i].page_number if e_i is not None else int((end_anc or {}).get("page_number") or 0)
    if s_page < 1 or max_page < s_page or any(b.page_number == s_page for b in content_blocks):
        return None
    limit = e_i + 1 if e_i is not None else None
    return next((i for i, b in enumerate(content_blocks[:limit]) if s_page <= b.page_number <= max_page), None)


def _index_section_cands(
    raw_secs: list[dict[str, Any]],
    content_blocks: list[BlockIR],
    id_to_idx: dict[str, int],
    *,
    default_end: int | None,
    warn_role: str | None = None,
    findings_out: list[ValidationFinding] | None = None,
) -> list[tuple[int, int | None, dict[str, Any]]]:
    cands: list[tuple[int, int | None, dict[str, Any]]] = []
    for rs in raw_secs:
        s_i = _rebase_spec_anchor(rs.get("start_anchor"), str(rs.get("start_block_id") or ""), content_blocks, id_to_idx)
        e_i = _rebase_spec_anchor(rs.get("end_anchor"), str(rs.get("end_block_id") or ""), content_blocks, id_to_idx)
        if s_i is None:
            s_i = _rebase_cleared_section_start(rs.get("start_anchor"), rs.get("end_anchor"), e_i, content_blocks)
        if s_i is None:
            if warn_role:
                _record_unanchored(findings_out, rs.get("start_anchor"), warn_role)
            continue
        cands.append((s_i, max(s_i, e_i) if e_i is not None else default_end, rs))
    return cands


def _merge_section_specs(
    plan_secs: list[dict[str, Any]],
    ovr_secs: list[dict[str, Any]],
    content_blocks: list[BlockIR],
    id_to_idx: dict[str, int],
    *,
    replace_all: bool = False,
    findings_out: list[ValidationFinding] | None = None,
) -> list[dict[str, Any]]:
    plan_cands = _index_section_cands(plan_secs, content_blocks, id_to_idx, default_end=max(0, len(content_blocks) - 1))
    human_cands = _index_section_cands(
        ovr_secs, content_blocks, id_to_idx, default_end=None, warn_role="section_overrides", findings_out=findings_out
    )

    if not ovr_secs or replace_all or not plan_cands:
        chosen_specs = plan_cands if not ovr_secs else human_cands
        return [{**rs, "start_idx": s_i} for s_i, _, rs in chosen_specs]

    merged: dict[int, dict[str, Any]] = {s_i: {**rs, "start_idx": s_i} for s_i, _, rs in plan_cands}
    for hs_i, he_i, hrs in human_cands:
        if he_i is not None:
            for k in [k for k in merged if hs_i <= k <= he_i]:
                merged.pop(k, None)
            if he_i + 1 < len(content_blocks) and (he_i + 1) not in merged:
                enclosing = next(((ps, pe, prs) for ps, pe, prs in plan_cands if ps < hs_i and he_i < pe), None)
                if enclosing is not None:
                    _, _, prs = enclosing
                    merged[he_i + 1] = {**prs, "units": [], "start_idx": he_i + 1}
        merged[hs_i] = {**hrs, "start_idx": hs_i}
    return list(merged.values())


def _resolve_correspondents(
    explicit_refs: list[CorrespondentRef],
    hdr_name: str | None,
    meta_refs: list[CorrespondentRef],
    meta_disp: str | None,
    *,
    locked: bool,
) -> tuple[list[CorrespondentRef], str | None]:
    if locked:
        return explicit_refs, (" / ".join(c.name for c in explicit_refs) or None)
    eff = explicit_refs or [CorrespondentRef(name=n) for n in (hdr_name,) if n]
    return (eff or meta_refs), (" / ".join(c.name for c in eff) or meta_disp)


def compile_from_structure_plan(
    content_blocks: list[BlockIR],
    *,
    book_title: str,
    all_page_numbers: list[int],
    failed_pages: set[int],
    structure_plan: dict[str, Any],
    structure_overrides: dict[str, Any] | None = None,
    findings_out: list[ValidationFinding] | None = None,
) -> tuple[list[BookSection], list[LetterUnit]]:
    """Materialize conserved `BookSection`s (`items` + `units`) and `LetterUnit`s from `structure_plan`."""
    if not content_blocks:
        return [], []
    id_to_idx = {b.block_id: i for i, b in enumerate(content_blocks)}
    ovr = structure_overrides or {}
    forbid_ids, force_by_bid, encs_by_start_bid = _index_overrides(ovr, content_blocks, findings_out=findings_out)
    sec_candidates = _merge_section_specs(
        list(structure_plan.get("sections") or []),
        list(ovr.get("section_overrides") or []),
        content_blocks,
        id_to_idx,
        replace_all=bool(ovr.get("replace_all_sections")),
        findings_out=findings_out,
    )
    sec_spans = _clamp_indexed_spans(sec_candidates, len(content_blocks), "epistolary_part", book_title or "Correspondence")

    sections: list[BookSection] = []
    all_letters: list[LetterUnit] = []
    used_slugs: set[str] = set()
    l_seq, u_seq, c_seq = 0, 0, 0

    plan_units = [u for psec in (structure_plan.get("sections") or []) for u in (psec.get("units") or [])]
    indexed_plan_units = [
        (g_i, ru)
        for ru in plan_units
        if (g_i := _rebase_spec_anchor(ru.get("start_anchor"), str(ru.get("start_block_id") or ""), content_blocks, id_to_idx)) is not None
    ]

    for sec_i, sp in enumerate(sec_spans, start=1):
        sec_id = f"sec-{sec_i:02d}"
        s_start, s_end = int(sp["start_idx"]), int(sp["end_idx"])
        sec_blocks = content_blocks[s_start : s_end + 1]
        sec_idx = {b.block_id: i for i, b in enumerate(sec_blocks)}
        sec_kind = cast(SectionKind, str(sp.get("kind") or "chapter"))
        if sp.get("units"):
            u_cands = [
                {**ru, "start_idx": u_si}
                for ru in sp["units"]
                if (u_si := _rebase_spec_anchor(ru.get("start_anchor"), str(ru.get("start_block_id") or ""), sec_blocks, sec_idx)) is not None
            ]
        else:
            u_cands = [{**ru, "start_idx": g_i - s_start} for g_i, ru in indexed_plan_units if s_start <= g_i <= s_end]
        u_filtered = _apply_override_directives(u_cands, sec_idx, forbid_ids, force_by_bid)
        u_spans = _clamp_indexed_spans(u_filtered, len(sec_blocks), "narrative", "")
        rebalance_plan_unit_margin_notes(u_spans, sec_blocks, sec_kind)

        sec_items: list[SectionItem] = []
        sec_units: list[StructuralUnit] = []
        sec_letters: dict[str, LetterUnit] = {}
        for usp in u_spans:
            ublks = sec_blocks[int(usp["start_idx"]) : int(usp["end_idx"]) + 1]
            ukind = cast(StructuralUnitKind, str(usp.get("kind") or "narrative"))
            lead_plates, ublks = _split_leading_unnumbered_plates(ublks) if ukind in PUBLISHABLE_UNIT_KINDS else ([], ublks)
            if lead_plates:
                u_seq += 1
                sec_units.append(_make_structural_unit(f"unit-{u_seq:04d}", "apparatus", lead_plates))
                sec_items.append(SectionItem(kind="blocks", blocks=lead_plates))
            u_seq += 1
            ubids = {b.block_id for b in ublks}
            unit_extra_encs = [e for bid in ubids for e in encs_by_start_bid.get(bid, [])]
            children, c_seq = _build_rebased_children([*(usp.get("children") or []), *unit_extra_encs], ublks, c_seq)
            clean_label = sanitize_plan_unit_label(usp.get("label"), ublks)
            senders = [CorrespondentRef.model_validate(c) for c in (usp.get("senders") or [])]
            recipients = [CorrespondentRef.model_validate(c) for c in (usp.get("recipients") or [])]
            unit_obj = _make_structural_unit(
                f"unit-{u_seq:04d}",
                ukind,
                ublks,
                children=children,
                label=clean_label,
                title=usp.get("title"),
                senders=senders,
                recipients=recipients,
                place=usp.get("place"),
                date_raw=usp.get("date_raw"),
                date_iso=usp.get("date_iso"),
            )
            sec_units.append(unit_obj)

            is_standalone = ukind in PUBLISHABLE_UNIT_KINDS or (
                ukind == "letter_excerpt"
                and sec_kind == "epistolary_part"
                and any(b.type == "letter_header" for b in ublks)
            )
            if is_standalone:
                l_seq += 1
                pub_kind = _PUBLISHABLE_KIND_MAP.get(ukind, "letter")
                lid = f"{_UNIT_ID_PREFIX.get(pub_kind, 'letter')}-{l_seq:04d}"
                meta = extract_epistolary_metadata(
                    ublks,
                    enclosure_block_ids={bid for ch in children for bid in ch.block_ids},
                    trust_header_correspondents=False,
                    trust_explicit_enclosures=True,
                )
                hdr_s, hdr_r, _ = parse_header_metadata_lines(
                    [b.tagged_text for b in ublks if b.type == "letter_header"]
                )
                locked_keys = usp.get("_locked_keys") or frozenset()
                fin_senders, s_disp = _resolve_correspondents(
                    senders, hdr_s, meta.senders, meta.sender_display, locked=("senders" in locked_keys)
                )
                fin_recipients, r_disp = _resolve_correspondents(
                    recipients, hdr_r, meta.recipients, meta.recipient_display, locked=("recipients" in locked_keys)
                )
                eff_date_iso = (
                    sanitize_calendar_date_iso(usp.get("date_iso"))
                    or sanitize_calendar_date_iso(meta.date_iso)
                    or parse_explicit_date_iso(meta.dateline_plain or usp.get("date_raw"))
                )
                sec_units[-1] = unit_obj.model_copy(update={"date_iso": eff_date_iso})
                meta = meta.model_copy(
                    update={
                        "letter_number_label": clean_label or meta.letter_number_label,
                        "sender_display": s_disp,
                        "recipient_display": r_disp,
                        "senders": fin_senders,
                        "recipients": fin_recipients,
                        "place": usp.get("place") or meta.place,
                        "date_iso": eff_date_iso,
                        "dateline_plain": meta.dateline_plain or usp.get("date_raw"),
                        "has_enclosure": meta.has_enclosure or bool(children),
                    }
                )
                lu = LetterUnit(
                    letter_id=lid,
                    slug=build_letter_slug(l_seq, meta, used_slugs=used_slugs, unit_kind=pub_kind),
                    sequence_index=l_seq,
                    section_id=sec_id,
                    unit_kind=pub_kind,
                    start_page=ublks[0].page_number,
                    end_page=ublks[-1].page_number,
                    start_folio=ublks[0].printed_folio,
                    end_folio=ublks[-1].printed_folio,
                    block_ids=[b.block_id for b in ublks],
                    blocks=ublks,
                    children=children,
                    metadata=meta,
                    boundary_confidence=cast(BoundaryConfidence, str(usp.get("boundary_confidence") or "adjudicated")),
                )
                all_letters.append(lu)
                sec_letters[lid] = lu
                sec_items.append(SectionItem(kind="letter", letter_id=lid, blocks=ublks))
            else:
                sec_items.append(SectionItem(kind="blocks", blocks=ublks))

        _link_editorial_framing(sec_items, sec_letters)
        pnums = [b.page_number for b in sec_blocks]
        title_p = str(sp.get("title_plain") or book_title or f"Section {sec_i}")
        sections.append(
            BookSection(
                section_id=sec_id,
                kind=sec_kind,
                title_tagged=str(sp.get("title_tagged") or title_p),
                title_plain=title_p,
                start_page=min(pnums),
                end_page=max(pnums),
                items=sec_items,
                units=sec_units,
            )
        )

    _assign_unavailable_pages(sections, failed_pages, all_page_numbers or [1])
    return sections, all_letters
