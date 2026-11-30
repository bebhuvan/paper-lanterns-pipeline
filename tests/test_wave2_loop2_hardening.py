"""Loop-2 Wave 2 pipeline hardening tests (Phase A deterministic upstream fixes)."""

from __future__ import annotations

from lanterns.core.config import load_schema, validate_data
from lanterns.core.models import BlockIR, PageIR
from lanterns.core.tags import parse_tagged_text, resolve_endnote_row_target
from lanterns.epistolary.compiler import compile_collection_ast, resolve_block_callout_targets
from lanterns.extraction.line_wraps import apply_cross_page_prose_joins
from lanterns.extraction.normalize import (
    normalize_wire_to_page_ir,
    promote_attested_legacy_sup_callouts,
    repair_pages_for_compile,
    split_note_label_markers,
)
from lanterns.extraction.structure_pass import (
    _snap_contiguous_spans,
    _split_section_subbatches,
    coalesce_phantom_plan_units,
)
from lanterns.providers.anthropic import reconcile_claude_wire_output
from lanterns.providers.base import ProviderRequest, clamp_wire_bboxes, validate_wire_if_requested
from lanterns.validation.rubric import score_collection_rubric
from lanterns.validation.validators import diacritic_and_script_integrity, footnote_parity, run_ast_validators


def _blk(
    block_id: str,
    page_number: int,
    btype: str,
    tagged_text: str,
    *,
    bbox: list[int] | None = None,
    note_label: str | None = None,
    continues_from_prev: bool = False,
    continues_to_next: bool = False,
    epistolary_transition: str = "none",
    alignment: str = "left",
    printed_folio: str | None = None,
) -> BlockIR:
    tt, pt, sp = parse_tagged_text(tagged_text)
    return BlockIR(
        block_id=block_id,
        page_number=page_number,
        reading_order=int(block_id.split("-b")[-1][:4]),
        type=btype,  # type: ignore[arg-type]
        bbox=bbox or [80, 120, 900, 300],
        tagged_text=tt,
        plain_text=pt,
        spans=sp,
        note_label=note_label,
        continues_from_prev=continues_from_prev,
        continues_to_next=continues_to_next,
        epistolary_transition=epistolary_transition,  # type: ignore[arg-type]
        alignment=alignment,  # type: ignore[arg-type]
        printed_folio=printed_folio or str(page_number),
    )


def _page(page_number: int, blocks: list[BlockIR], *, folio: str | None = None) -> PageIR:
    return PageIR(
        page_number=page_number,
        printed_folio=folio or str(page_number),
        page_orientation="upright",
        warning_codes=[],
        failed_closed=False,
        source_page_sha256="a" * 64,
        blocks=blocks,
        provider="anthropic",
        model="claude-sonnet-5-5",
        harness="batch",
    )


def test_phase_a1_bbox_axis_proportional_rescaling_and_edge_clamp() -> None:
    schema = load_schema("page_extract_wire")
    # 1. Tall page width-normalized coordinates (y up to 1620): must rescale Y cleanly, never collapse bottom to [x0, 999, x1, 1000]
    tall_wire = {
        "printed_folio": "15",
        "page_orientation": "upright",
        "warning_codes": [],
        "blocks": [
            {"type": "body", "bbox": [40, 120, 900, 1400], "text": "Upper prose."},
            {"type": "body", "bbox": [40, 1410, 900, 1550], "text": "Lower prose."},
            {"type": "footnote", "bbox": [240, 1570, 540, 1620], "text": "Bottom footnote.", "note_label": "1"},
        ],
    }
    cleaned = reconcile_claude_wire_output(tall_wire, schema)
    validate_data("page_extract_wire", cleaned)
    b0, b1, b2 = cleaned["blocks"]
    assert b1["bbox"][1] < b1["bbox"][3] < b2["bbox"][1] < b2["bbox"][3] == 1000
    assert b2["bbox"][1] < 995 and (b2["bbox"][3] - b2["bbox"][1]) >= 20

    # 2. Horizontal X overflow (right-aligned signature pushed >= 1000) rescales X proportionally
    wide_wire = {
        "printed_folio": "246",
        "page_orientation": "upright",
        "warning_codes": [],
        "blocks": [
            {"type": "body", "bbox": [138, 88, 1080, 230], "text": "Main prose."},
            {"type": "signature", "bbox": [1040, 262, 1180, 285], "text": "Ric. Cocks."},
        ],
    }
    req = ProviderRequest(prompt="p", schema_name="page_extract_wire")
    prov: dict[str, object] = {}
    err = validate_wire_if_requested(req, wide_wire, raw_response={}, provenance=prov)
    assert err is None
    sig_box = wide_wire["blocks"][1]["bbox"]
    assert sig_box[0] < sig_box[2] <= 1000 and sig_box[0] < 950

    # 3. Edge graze [-2, 10, 1004, 995] clamps without rescaling other coords
    graze = {"blocks": [{"type": "body", "bbox": [-2, 10, 1004, 995], "text": "Edge."}]}
    clamp_wire_bboxes(graze)
    assert graze["blocks"][0]["bbox"] == [0, 10, 1000, 995]

    # 4. Direct normalize_wire_to_page_ir also rescales un-clamped overflow coordinates cleanly
    raw_unclamped = {
        "printed_folio": "64",
        "page_orientation": "upright",
        "warning_codes": [],
        "blocks": [
            {"type": "letter_header", "bbox": [400, 80, 600, 120], "text": "1.", "epistolary_transition": "starts_new_letter"},
            {"type": "body", "bbox": [140, 772, 925, 1460], "text": "Body prose."},
            {"type": "footnote", "bbox": [240, 1520, 540, 1600], "text": "Poetical Sketches.", "note_label": "1"},
        ],
    }
    page_ir = normalize_wire_to_page_ir(
        raw_unclamped,
        page_number=64,
        provider="anthropic",
        model="claude-sonnet-5-5",
        harness="batch",
        source_page_sha256="b" * 64,
    )
    assert page_ir.blocks[2].bbox[1] < 995
    assert page_ir.blocks[1].bbox[3] < page_ir.blocks[2].bbox[1]
    ast_ok = compile_collection_ast([page_ir], book_id="rescaled-bbox-test", title="T")
    assert [f for f in run_ast_validators(ast_ok) if f.code == "degenerate_bbox"] == []


def test_phase_a2_long_s_excluded_from_diacritic_drift() -> None:
    blocks = [
        _blk(
            "p0001-b0001",
            1,
            "letter_header",
            "I.",
            epistolary_transition="starts_new_letter",
        ),
        _blk(
            "p0001-b0002",
            1,
            "body",
            "Conſtable, Conſtable, Conſtable, Fiſher, Fiſher, Fiſher, Meſſrs, Meſſrs, Meſſrs, Kâſhmîr, Kâſhmîr, Kâſhmîr, Sáhib, Sáhib, Sáhib.",
        ),
        _blk(
            "p0001-b0003",
            1,
            "body",
            "Conſtable met Constable; Fisher and Fiſher; Messrs and Meſſrs; Kâshmîr (variant long-s); Sahib (dropped accent).",
        ),
    ]
    ast = compile_collection_ast([_page(1, blocks)], book_id="long-s-drift-test", title="Constable Drift")
    drift_findings = [f for f in diacritic_and_script_integrity(ast) if f.code == "diacritic_drift_advisory"]
    stems_warned = [f.message for f in drift_findings]
    assert not any("Constable" in m or "Fisher" in m or "Messrs" in m for m in stems_warned), stems_warned
    # Mixed ſ vs s on an accented word must not emit a spurious 'Multiple accented spellings coexist' info note
    assert not any("kâshmîr" in m.lower() or "kashmir" in m.lower() for m in stems_warned), stems_warned
    # Real proper-noun diacritic drop (Sáhib -> Sahib) STILL fires cleanly!
    assert any("Sahib" in m and f.severity == "warning" for f, m in zip(drift_findings, stems_warned))
    # Pure long-s book gets 0 drift penalty in rubric
    ast_pure = compile_collection_ast(
        [_page(1, blocks[:1] + [_blk("p0001-b0002", 1, "body", "Conſtable, Conſtable, Conſtable vs Constable; Fiſher, Fiſher, Fiſher vs Fisher.")])],
        book_id="pure-long-s",
        title="Pure",
    )
    assert [f for f in diacritic_and_script_integrity(ast_pure) if f.code == "diacritic_drift_advisory"] == []
    ast_pure.findings.extend(run_ast_validators(ast_pure))
    rub = score_collection_rubric(ast_pure)
    assert rub.text_and_diacritic_fidelity == 30.0


def test_phase_a3a_leading_fnref_echo_normalized_and_nested_preserved() -> None:
    raw_wire = {
        "printed_folio": "10",
        "page_orientation": "upright",
        "warning_codes": [],
        "blocks": [
            {"type": "letter_header", "bbox": [400, 80, 600, 110], "text": "I.", "epistolary_transition": "starts_new_letter"},
            {"type": "body", "bbox": [80, 130, 900, 260], "text": "Text one<fnref>1</fnref>, two<fnref>*</fnref>, and three<fnref>a</fnref>."},
            {"type": "footnote", "bbox": [80, 740, 900, 790], "text": "<fnref>1</fnref> <i>Aliquid præter invicem.</i>", "note_label": "1"},
            {"type": "footnote", "bbox": [80, 800, 900, 840], "text": "(<fnref>*</fnref>) Holy books.", "note_label": None},
            {"type": "footnote", "bbox": [80, 850, 900, 910], "text": "Gloss referencing sub-note<fnref>b</fnref>.", "note_label": "a"},
            {"type": "footnote", "bbox": [80, 920, 900, 960], "text": "Nested sub-note.", "note_label": "b"},
        ],
    }
    p_norm = normalize_wire_to_page_ir(
        raw_wire,
        page_number=10,
        provider="gemini",
        model="gemini-4-hydrogen",
        harness="batch",
        source_page_sha256="c" * 64,
    )
    fn1, fn_star, fn_nested = p_norm.blocks[2], p_norm.blocks[3], p_norm.blocks[4]
    assert fn1.note_label == "1" and fn1.tagged_text == "<i>Aliquid præter invicem.</i>"
    assert fn_star.note_label == "*" and fn_star.tagged_text == "Holy books."
    assert "<fnref>b</fnref>" in fn_nested.tagged_text

    # Existing legacy PageIR repaired via repair_pages_for_compile too (unless locked/protected)
    legacy_fn = _blk("p0011-b0002", 11, "footnote", "<fnref>2</fnref> Already stored note.", note_label="2")
    legacy_locked = _blk("p0011-b0003", 11, "footnote", "<fnref>3</fnref> Locked note.", note_label="3")
    legacy_p = _page(11, [_blk("p0011-b0001", 11, "body", "Note<fnref>2</fnref><fnref>3</fnref>."), legacy_fn, legacy_locked])
    repaired = repair_pages_for_compile([legacy_p], locked_note_label_block_ids={"p0011-b0003"})
    assert repaired[0].blocks[1].tagged_text == "Already stored note."
    assert repaired[0].blocks[2].tagged_text == "<fnref>3</fnref> Locked note."

    ast = compile_collection_ast([p_norm], book_id="fnref-echo-test", title="Echo")
    echo_warns = [f for f in run_ast_validators(ast) if f.code == "fnref_inside_footnote_body"]
    # Only the legitimate nested callout in fn_nested triggers, zero for leading echoes
    assert [f.block_id for f in echo_warns] == ["p0010-b0005"]


def test_phase_a3b_shared_compound_and_range_footnote_labels() -> None:
    assert split_note_label_markers("2, 3") == ("2", "3")
    assert split_note_label_markers("3-4") == ("3", "4")
    assert split_note_label_markers("2–4") == ("2", "3", "4")
    assert split_note_label_markers("1800-1802") == ("1800-1802",)
    assert split_note_label_markers("1-20") == ("1-20",)

    # Blake pp.244-245 + p.256 compound '2, 3' and range '3–4'
    p1 = _page(
        244,
        [
            _blk("p0244-b0001", 244, "letter_header", "XLVI.", epistolary_transition="starts_new_letter"),
            _blk("p0244-b0002", 244, "body", "First note<fnref>1</fnref>, Pliny<fnref>2</fnref>, Hecate<fnref>3</fnref>."),
            _blk("p0244-b0003", 244, "footnote", "See p. 128.", note_label="1"),
            _blk("p0244-b0004", 244, "footnote", "See p. 134.", note_label="2"),
            _blk("p0244-b0005", 244, "footnote", "See p. 147.", note_label="3"),
        ],
    )
    p2 = _page(
        245,
        [
            _blk("p0245-b0001", 245, "body", "Hawkins<fnref>1</fnref>, Catherine<fnref>2</fnref>, Romeo<fnref>3</fnref>."),
            _blk("p0245-b0002", 245, "footnote", "See p. 52.", note_label="1"),
            _blk("p0245-b0003", 245, "footnote", "The two prints engraved by Blake.", note_label="2, 3"),
        ],
    )
    p3 = _page(
        256,
        [
            _blk("p0256-b0001", 256, "body", "Lost<fnref>1</fnref>, Widow<fnref>2</fnref>, Dying<fnref>3</fnref>, Angels<fnref>4</fnref>."),
            _blk("p0256-b0002", 256, "footnote", "Lost.", note_label="1"),
            _blk("p0256-b0003", 256, "footnote", "Gilchrist.", note_label="2"),
            _blk("p0256-b0004", 256, "footnote", "These two were engraved.", note_label="3–4"),
        ],
    )
    ast = compile_collection_ast([p1, p2, p3], book_id="compound-fn-test", title="Blake Compound")
    fn245_23 = ast.footnotes["fn-p0245-2"]
    fn256_34 = ast.footnotes["fn-p0256-3"]
    assert fn245_23.is_orphan is False and fn245_23.referenced_in_block_ids == ["p0245-b0001"]
    assert fn256_34.is_orphan is False and fn256_34.referenced_in_block_ids == ["p0256-b0001"]
    # Page 245's <fnref>2</fnref> and <fnref>3</fnref> MUST NOT leak onto p.244's notes 2 & 3
    assert ast.footnotes["fn-p0244-2"].referenced_in_block_ids == ["p0244-b0002"]
    assert ast.footnotes["fn-p0244-3"].referenced_in_block_ids == ["p0244-b0002"]
    assert resolve_block_callout_targets(p3.blocks[0], ast.footnotes) == [
        ("1", "fn-p0256-1"),
        ("2", "fn-p0256-2"),
        ("3", "fn-p0256-3"),
        ("4", "fn-p0256-3"),
    ]
    assert [f for f in footnote_parity(ast) if f.code in {"unmatched_callout", "unlinked_footnote"}] == []

    # Legacy sup promotion on mixed book respects compound '2, 3'
    p_mix = _page(
        10,
        [
            _blk("p0010-b0001", 10, "body", "Alpha<sup>2</sup> beta<sup>3</sup>."),
            _blk("p0010-b0002", 10, "footnote", "Combined note.", note_label="2, 3"),
        ],
    )
    p_explicit = _page(11, [_blk("p0011-b0001", 11, "body", "Other<fnref>1</fnref>."), _blk("p0011-b0002", 11, "footnote", "One.", note_label="1")])
    from lanterns.core.models import FootnoteItem

    promoted = promote_attested_legacy_sup_callouts(
        [p_mix, p_explicit],
        {"fn-p0010-1": FootnoteItem(footnote_id="fn-p0010-1", label="2, 3", origin_page=10, block_ids=["p0010-b0002"], tagged_text="Combined note.", plain_text="Combined note.")},
    )
    assert "<fnref>2</fnref>" in promoted[0].blocks[0].tagged_text
    assert "<fnref>3</fnref>" in promoted[0].blocks[0].tagged_text


def test_phase_a4a_editorial_continuation_does_not_overwrite_body() -> None:
    p203 = _page(
        203,
        [
            _blk(
                "p0203-b0008",
                203,
                "editorial",
                "The following note to Mr. Samuel Lane must have been written then. “My dear Lane, I left him so",
                continues_to_next=True,
            )
        ],
    )
    p204 = _page(
        204,
        [
            _blk(
                "p0204-b0004",
                204,
                "body",
                "much better that I am cheered. I advised him to dismiss his doctors.”",
                continues_from_prev=True,
            )
        ],
    )
    joined = apply_cross_page_prose_joins([p203, p204])
    assert joined[1].type == "body", f"Expected continuing letter body to stay 'body', got {joined[1].type!r}"

    # Reverse direction (mistagged editorial continuation after continuing body) still harmonizes to body
    p1 = _page(1, [_blk("p0001-b0001", 1, "body", "I remain, my dear friend, in great", continues_to_next=True)])
    p2 = _page(2, [_blk("p0002-b0001", 2, "editorial", "haste to see you again.", continues_from_prev=True)])
    joined_rev = apply_cross_page_prose_joins([p1, p2])
    assert joined_rev[1].type == "body"


def test_phase_a4b_cross_section_headpiece_reunited_preserving_tailpieces() -> None:
    blks = [
        _blk("p0020-b0001", 20, "editorial", "End of preface.", bbox=[80, 100, 900, 200]),
        _blk("p0021-b0001", 21, "illustration", "", bbox=[82, 52, 800, 169]),
        _blk("p0021-b0002", 21, "heading", "CHAPTER I.", bbox=[322, 364, 550, 381]),
        _blk("p0021-b0003", 21, "editorial", "Chapter summary.", bbox=[20, 447, 865, 580]),
        _blk("p0049-b0001", 49, "index_entry", "Zoo, 99.", bbox=[80, 100, 450, 200]),
        _blk("p0050-b0001", 50, "index_entry", "Zurich, 100.", bbox=[80, 100, 450, 160]),
        _blk("p0050-b0002", 50, "editorial", "THE END.", bbox=[420, 700, 560, 720]),
        _blk("p0050-b0003", 50, "ornamental_break", "——", bbox=[460, 760, 540, 780]),
        _blk("p0050-b0004", 50, "heading", "DIRECTIONS TO THE BINDER.", bbox=[350, 820, 650, 840]),
        _blk("p0050-b0005", 50, "imprint", "London: Printed by X.", bbox=[200, 920, 800, 960]),
    ]
    # 1. Pass 2A _snap_contiguous_spans shifts section boundary backward onto page-top headpiece, NOT tailpiece
    raw_spans = [
        {"kind": "frontmatter", "title_plain": "Preface", "start_block_id": "p0020-b0001", "end_block_id": "p0020-b0001"},
        {"kind": "chapter", "title_plain": "CHAPTER I.", "start_block_id": "p0021-b0002", "end_block_id": "p0049-b0001"},
        {"kind": "backmatter", "title_plain": "Colophon", "start_block_id": "p0050-b0004", "end_block_id": "p0050-b0005"},
    ]
    snapped = _snap_contiguous_spans(raw_spans, blks, default_kind="chapter", default_title="Letters")
    assert blks[snapped[0]["end_idx"]].block_id == "p0020-b0001"
    assert blks[snapped[1]["start_idx"]].block_id == "p0021-b0001"
    # Genuine tailpiece p0050-b0003 stays in sec[1], NOT shifted to backmatter
    assert blks[snapped[1]["end_idx"]].block_id == "p0050-b0003"
    assert blks[snapped[2]["start_idx"]].block_id == "p0050-b0004"

    # 2. Plan-level coalesce_phantom_plan_units also rescues stranded page-top headpiece in existing structure_auto plans
    plan = {
        "schema_version": "1.0",
        "book_id": "headpiece-test",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "frontmatter",
                "title_plain": "Preface",
                "title_tagged": "Preface",
                "start_block_id": "p0020-b0001",
                "end_block_id": "p0021-b0001",
                "units": [
                    {"unit_id": "u-1", "kind": "narrative", "start_block_id": "p0020-b0001", "end_block_id": "p0020-b0001", "block_ids": ["p0020-b0001"]},
                    {"unit_id": "u-2", "kind": "apparatus", "start_block_id": "p0021-b0001", "end_block_id": "p0021-b0001", "block_ids": ["p0021-b0001"]},
                ],
            },
            {
                "section_id": "sec-02",
                "kind": "chapter",
                "title_plain": "CHAPTER I.",
                "title_tagged": "CHAPTER I.",
                "start_block_id": "p0021-b0002",
                "end_block_id": "p0050-b0003",
                "units": [
                    {"unit_id": "u-3", "kind": "narrative", "start_block_id": "p0021-b0002", "end_block_id": "p0021-b0003", "block_ids": ["p0021-b0002", "p0021-b0003"]},
                    {"unit_id": "u-4", "kind": "apparatus", "start_block_id": "p0049-b0001", "end_block_id": "p0050-b0003", "block_ids": ["p0049-b0001", "p0050-b0001", "p0050-b0002", "p0050-b0003"]},
                ],
            },
            {
                "section_id": "sec-03",
                "kind": "backmatter",
                "title_plain": "Colophon",
                "title_tagged": "Colophon",
                "start_block_id": "p0050-b0004",
                "end_block_id": "p0050-b0005",
                "units": [
                    {"unit_id": "u-5", "kind": "apparatus", "start_block_id": "p0050-b0004", "end_block_id": "p0050-b0005", "block_ids": ["p0050-b0004", "p0050-b0005"]},
                ],
            },
        ],
    }
    fixed_plan = coalesce_phantom_plan_units(plan, blks)
    s0, s1, s2 = fixed_plan["sections"]
    assert s0["end_block_id"] == "p0020-b0001"
    assert s1["start_block_id"] == "p0021-b0001"
    assert s1["units"][0]["block_ids"] == ["p0021-b0001", "p0021-b0002", "p0021-b0003"]
    assert s1["end_block_id"] == "p0050-b0003"
    assert s2["start_block_id"] == "p0050-b0004"

    # 3. human_mapped boundary is never mutated
    plan["sections"][1]["units"][0]["boundary_confidence"] = "human_mapped"
    fixed_locked = coalesce_phantom_plan_units(plan, blks)
    assert fixed_locked["sections"][0]["end_block_id"] == "p0021-b0001"
    assert fixed_locked["sections"][1]["start_block_id"] == "p0021-b0002"


def test_phase_b5_script_anomaly_detector_and_router_batch_fallback(tmp_path: object) -> None:
    from pathlib import Path

    from lanterns.core.cost import CostLedger
    from lanterns.extraction.batch_runner import execute_batch_candidate_pages
    from lanterns.extraction.pdf_ingest import PagePreflight
    from lanterns.providers.base import ProviderRequest, ProviderSuccess, detect_page_wire_corruption
    from lanterns.providers.router import FallbackRouter

    tmp = Path(str(tmp_path))

    # 1. Detector catches Constable p.11 (22x ŵ substitution) & p.223 (ſ/ſſ cluster corruption)
    w_burst = {
        "blocks": [
            {
                "type": "body",
                "bbox": [40, 120, 900, 880],
                "text": (
                    "IN the firŵt arrangement of theŵe Memoirs conŵiŵt paŵŵages intereŵt "
                    "Conŵtable’s correŵpondence reŵtore ſuggeŵted wiŵh aŵŵiŵt "
                    "worthy preŵervation paŵŵage eŵtimation hiŵtory."
                ),
            }
        ]
    }
    long_s_corrupt = {
        "blocks": [
            {
                "type": "body",
                "bbox": [40, 120, 900, 880],
                "text": "When the painting materials were ſſ, he purchaſſ the palette; laſſ night he felt great ſuddenneſſ, and we expect ſſing him.",
            }
        ]
    }
    assert detect_page_wire_corruption(w_burst) is not None
    assert detect_page_wire_corruption(long_s_corrupt) is not None

    # 2. Zero false positives on valid medial long-ſ, French/Sanskrit/IAST, and multi-diacritic Akkadian šš/ḫḫ
    valid_samples = [
        {"blocks": [{"type": "body", "bbox": [40, 120, 900, 400], "text": "Conſtable was always on friendly terms; he purchaſed the ſilver plate on the firﬅ day."}]},
        {"blocks": [{"type": "body", "bbox": [40, 120, 900, 400], "text": "Aššur and Šamaš and šamaššammu with arḫu, maṣṣaru, and ḳibūma in Hammurabi’s tablet."}]},
        {"blocks": [{"type": "body", "bbox": [40, 120, 900, 400], "text": "Śiva, Kālidāsa, Rājput, mahākṛṣṇa, Brāhmaṇa, Schœnbein, châteaux."}]},
        {"blocks": [{"type": "imprint", "bbox": [40, 120, 900, 400], "text": "𝕯𝖉𝖆 𝕺𝖋𝖆𝖄𝖌𝖆𝖑𝖅𝖈𝖄𝖌𝖆𝖑"}]},
    ]
    for sample in valid_samples:
        assert detect_page_wire_corruption(sample) is None, sample

    # 3. Sync FallbackRouter auto-retries anomalous primary (Gemini->Anthropic direction) & accepts clean cross-family rescue
    clean_wire = {
        "printed_folio": "11",
        "page_orientation": "upright",
        "warning_codes": [],
        "blocks": [{"type": "body", "bbox": [40, 120, 900, 400], "text": "IN the fir\u017ft arrangement of the\u017fe Memoirs."}],
    }

    class _CorruptGemini:
        name = "gemini"
        model = "gemini-4-hydrogen"
        harness = "sdk"

        def generate(self, req: ProviderRequest) -> ProviderSuccess:
            return ProviderSuccess(data=w_burst, raw_response={}, provenance={"provider": "gemini", "model": self.model, "cost_estimate_usd": 0.002})

    class _CleanClaude:
        name = "anthropic"
        model = "claude-sonnet-5-5"
        harness = "sdk"

        def generate(self, req: ProviderRequest) -> ProviderSuccess:
            return ProviderSuccess(data=clean_wire, raw_response={}, provenance={"provider": "anthropic", "model": self.model, "cost_estimate_usd": 0.004})

    router = FallbackRouter(_CorruptGemini(), fallback_providers=[_CleanClaude()])
    req = ProviderRequest(prompt="p", schema_name="page_extract_wire")
    out = router.execute_page(req, page_number=11)
    assert out.failed_closed is False and out.rescued is True and out.tier_reached == 3
    assert out.success is not None and "fir\u017ft" in out.success.data["blocks"][0]["text"]
    assert any(a.error_kind == "script_anomaly" for a in out.attempts)

    # 4. Reverse direction (Anthropic->Gemini) + Tier-2 scanline self-rescue works too
    class _ScanlineSelfHealAnthropic:
        name = "anthropic"
        model = "claude-sonnet-5-5"
        harness = "sdk"

        def generate(self, r: ProviderRequest) -> ProviderSuccess:
            use_clean = "[L01]" in (r.dynamic_suffix or "")
            return ProviderSuccess(
                data=clean_wire if use_clean else long_s_corrupt,
                raw_response={},
                provenance={"provider": "anthropic", "model": self.model, "cost_estimate_usd": 0.003},
            )

    r_t2 = FallbackRouter(_ScanlineSelfHealAnthropic(), fallback_providers=[])
    out_t2 = r_t2.execute_page(req, page_number=223)
    assert out_t2.rescued is True and out_t2.tier_reached == 2
    assert "fir\u017ft" in out_t2.success.data["blocks"][0]["text"]  # type: ignore[union-attr]

    # 5. If every retry stays anomalous, never fail-closed a readable page; tag warning instead
    class _StillCorruptBackup:
        name = "anthropic"
        model = "claude-sonnet-5-5"
        harness = "sdk"

        def generate(self, r: ProviderRequest) -> ProviderSuccess:
            return ProviderSuccess(data=long_s_corrupt, raw_response={}, provenance={"provider": "anthropic", "model": self.model, "cost_estimate_usd": 0.003})

    r_exh = FallbackRouter(_CorruptGemini(), fallback_providers=[_StillCorruptBackup()])
    out_exh = r_exh.execute_page(req, page_number=11)
    assert out_exh.failed_closed is False and out_exh.success is not None
    assert "script_anomaly_unrescued" in out_exh.success.data.get("warning_codes", [])

    # 6. Batch runner hooks anomaly rescue on batch Tier-1 ProviderSuccess automatically
    class _BatchCorruptPrimary:
        name = "gemini"
        model = "gemini-4-hydrogen"
        harness = "batch"

        def generate(self, r: ProviderRequest) -> ProviderSuccess:
            return ProviderSuccess(data=w_burst, raw_response={}, provenance={"provider": "gemini", "model": self.model, "cost_estimate_usd": 0.002})

        def submit_batch_job(self, items: object, staging_path: object, *, display_name: str = "") -> str:
            return "batches/anom-1"

        def retrieve_batch_job(self, job_name: str) -> dict[str, object]:
            return {"done": True, "state": "JOB_STATE_SUCCEEDED"}

        def collect_batch_job_results(self, job_name: str, requests_by_key: dict[str, ProviderRequest]) -> dict[str, ProviderSuccess]:
            return {
                k: ProviderSuccess(data=w_burst, raw_response={}, provenance={"provider": "gemini", "model": self.model, "harness": "batch", "cost_estimate_usd": 0.001})
                for k in requests_by_key
            }

    (tmp / "run" / "raw_wire").mkdir(parents=True)
    (tmp / "run" / "pages").mkdir(parents=True)
    ledger = CostLedger(tmp / "cost.jsonl", ceiling_usd=2.0, default_reservation_usd=0.04)
    page_map = {}
    execute_batch_candidate_pages(
        to_extract=[11],
        primary_provider=_BatchCorruptPrimary(),
        build_request_fn=lambda p: ProviderRequest(prompt="p", schema_name="page_extract_wire"),
        router=FallbackRouter(_BatchCorruptPrimary(), fallback_providers=[_CleanClaude()]),
        ledger=ledger,
        preflights={
            11: PagePreflight(
                page_number=11,
                width_pt=400.0,
                height_pt=600.0,
                witness_text="",
                witness_char_count=0,
                global_ink_ratio=0.1,
                max_tile_ink_ratio=0.2,
                is_blank_or_tissue=False,
                uses_jbig2=False,
                is_mrc_derivative=False,
                source_page_sha256="d" * 64,
            )
        },
        run_root=tmp / "run",
        raw_wire_dir=tmp / "run" / "raw_wire",
        pages_out_dir=tmp / "run" / "pages",
        page_map=page_map,
        poll_interval_s=0.0,
    )
    assert page_map[11].rescued is True and page_map[11].provider == "anthropic"
    assert "fir\u017ft" in page_map[11].blocks[0].plain_text


def test_phase_a7_subbatch_enclosure_state_reset_across_unclosed_enclosures() -> None:
    # 1. Unclosed starts_enclosure on p.2 must NOT starve subbatching across a 100-letter section
    blocks: list[BlockIR] = []
    for p in range(1, 101):
        blocks.append(
            _blk(
                f"p{p:04d}-b0001",
                p,
                "letter_header",
                f"{p}.—To Correspondent.",
                epistolary_transition="starts_new_letter",
            )
        )
        blocks.append(_blk(f"p{p:04d}-b0002", p, "body", f"Letter {p} prose."))
        if p == 2:
            blocks.append(
                _blk(
                    "p0002-b0003",
                    2,
                    "blockquote",
                    "Unclosed quoted clipping.",
                    epistolary_transition="starts_enclosure",
                )
            )
    batches = _split_section_subbatches(blocks, max_openers=24, max_lines=60)
    assert len(batches) >= 4
    assert sum(len(b) for b in batches) == len(blocks)

    # 2. Genuine bounded enclosure (pages 18..21) right at split threshold is never split mid-enclosure
    enc_blocks: list[BlockIR] = []
    for p in range(1, 45):
        if 19 <= p <= 21:
            tr = "ends_enclosure" if p == 21 else "none"
            enc_blocks.append(_blk(f"p{p:04d}-b0001", p, "dateline", "Enclosed sheet.", epistolary_transition=tr))
            enc_blocks.append(_blk(f"p{p:04d}-b0002", p, "body", "Enclosed prose."))
        else:
            enc_blocks.append(
                _blk(
                    f"p{p:04d}-b0001",
                    p,
                    "dateline",
                    f"Page {p}, 1828.",
                    epistolary_transition="starts_new_letter",
                )
            )
            enc_blocks.append(_blk(f"p{p:04d}-b0002", p, "body", "Top-level prose."))
            if p == 18:
                enc_blocks.append(
                    _blk(
                        "p0018-b0003",
                        18,
                        "blockquote",
                        "Enclosed dispatch start.",
                        epistolary_transition="starts_enclosure",
                    )
                )
    enc_batches = _split_section_subbatches(enc_blocks, max_openers=20, max_lines=50)
    assert len(enc_batches) >= 2
    for sb in enc_batches:
        ids = {b.block_id for b in sb}
        if "p0018-b0003" in ids:
            assert "p0021-b0001" in ids

    # 3. Headerless epistolary stream with unclosed starts_enclosure resets after bounded page span (> 12 pages)
    headerless: list[BlockIR] = []
    for p in range(1, 90):
        headerless.append(
            _blk(f"p{p:04d}-b0001", p, "dateline", f"May {p}", epistolary_transition="starts_new_letter")
        )
        headerless.append(_blk(f"p{p:04d}-b0002", p, "body", "Body text."))
        if p == 3:
            headerless.append(
                _blk("p0003-b0003", 3, "blockquote", "Unclosed quote.", epistolary_transition="starts_enclosure")
            )
    hl_batches = _split_section_subbatches(headerless, max_openers=24, max_lines=60)
    assert len(hl_batches) >= 3


def test_phase_a8_backmatter_endnote_paren_and_dotted_folio_plus_space_labels() -> None:
    folio_map = {"18": 28, "24": 34, "3": 107}
    # 1. Parenthetical Stephanus/page endnotes: '1. (360a; p. 18) In the Greek...'
    tp, tf, lbl, rest = resolve_endnote_row_target(
        "1. (360a; p. 18) In the Greek, the salutation forms part of the first sentence.",
        None,
        folio_map,
        current_page=149,
        target_page=None,
        target_folio=None,
    )
    assert (tp, tf, lbl) == (28, "18", "1")
    assert rest.startswith("(360a; p. 18) In the Greek")

    # 2. Dotted folio endnotes: '3. 1. Soror is here used for cousin.'
    tp2, tf2, lbl2, rest2 = resolve_endnote_row_target(
        "3. 1. <i>Soror</i> is here used for cousin.",
        None,
        folio_map,
        current_page=232,
        target_page=None,
        target_folio=None,
    )
    assert (tp2, tf2, lbl2) == (107, "3", "1")
    assert rest2 == "<i>Soror</i> is here used for cousin."

    # 3. Space-consolidated numeric footnote labels: '5 6'
    assert split_note_label_markers("5 6") == ("5", "6")


def test_phase_a9_human_mapped_boundary_confidence_adjudicates_oversized_and_multisig_warnings() -> None:
    pages = [
        PageIR(
            page_number=p,
            blocks=[
                _blk(f"p{p:04d}-b0001", p, "letter_header" if p == 1 else "body", "Epistle VII" if p == 1 else f"Page {p} prose.")
                if p not in {29, 30}
                else _blk(f"p{p:04d}-b0001", p, "signature", f"Sig {p}")
            ],
        )
        for p in range(1, 31)
    ]
    structure_plan = {
        "schema_version": "structure-auto-v1",
        "book_id": "test-book",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "epistolary_part",
                "title_plain": "Epistles",
                "start_block_id": "p0001-b0001",
                "end_block_id": "p0030-b0001",
                "units": [
                    {
                        "unit_id": "unit-0001",
                        "kind": "letter",
                        "start_block_id": "p0001-b0001",
                        "end_block_id": "p0030-b0001",
                        "block_ids": [f"p{p:04d}-b0001" for p in range(1, 31)],
                        "label": "Epistle VII",
                        "senders": [],
                        "recipients": [],
                        "children": [],
                        "boundary_confidence": "high",
                    }
                ],
            }
        ],
    }
    structure_overrides = {
        "schema_version": "1.0.0",
        "book_id": "test-book",
        "force_unit_starts": [
            {
                "anchor": {
                    "page_number": 1,
                    "block_id": "p0001-b0001",
                    "bbox_y0": 100.0,
                    "anchor_text_prefix": "Epistle VII",
                    "source": "human",
                },
                "kind": "letter",
                "label": "Epistle VII",
            }
        ],
    }
    ast = compile_collection_ast(
        book_id="test-book",
        collection="world-correspondence",
        title="Test Epistles",
        pages=pages,
        structure_plan=structure_plan,
        structure_overrides=structure_overrides,
    )
    assert ast.letters[0].boundary_confidence == "human_mapped"
    findings = run_ast_validators(ast)
    by_code = {f.code: f.severity for f in findings if f.code in {"oversized_letter_unit", "multiple_signatures_without_enclosure"}}
    assert by_code["oversized_letter_unit"] == "info"
    assert by_code["multiple_signatures_without_enclosure"] == "warning"




