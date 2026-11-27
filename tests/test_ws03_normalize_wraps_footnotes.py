"""Test-first WS-03 regression suite covering A2-S08, S11..S14, A6-S01, S03, A7-03, 04, 11, 12."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from lanterns.core.models import FootnoteItem
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.extraction.line_wraps import (
    apply_cross_page_prose_joins,
    count_corpus_word_forms,
    dedup_or_join_cross_page_tagged,
    judge_hyphen_wrap,
    resolve_page_ir_line_wraps,
)
from lanterns.extraction.normalize import (
    normalize_wire_to_page_ir,
    promote_attested_legacy_sup_callouts,
    reconcile_dual_stream_footnotes,
    repair_pages_for_compile,
    repair_transposed_page_bboxes,
)
from lanterns.validation.validators import run_ast_validators
from tests.conftest import make_block, make_page


def test_a2_s08_phantom_zero_area_empty_block_dropped() -> None:
    wire = {
        "printed_folio": "219",
        "warning_codes": [],
        "blocks": [
            {"type": "letter_header", "bbox": [400, 120, 600, 150], "text": "VII.", "epistolary_transition": "starts_new_letter"},
            {"type": "salutation", "bbox": [0, 0, 0, 0], "text": ""},
            {"type": "body", "bbox": [100, 200, 900, 500], "text": "Thank you for your nice little letter."},
            {"type": "ornamental_break", "bbox": [450, 520, 550, 535], "text": ""},
        ],
    }
    page_ir = normalize_wire_to_page_ir(wire, page_number=233, model="claude-sonnet-5-5")
    assert all(b.type != "salutation" for b in page_ir.blocks)
    assert [b.type for b in page_ir.blocks] == ["letter_header", "body", "ornamental_break"]
    # Dropping a phantom block preserves downstream raw block numbering (p0233-b0003)
    assert [b.block_id for b in page_ir.blocks] == ["p0233-b0001", "p0233-b0003", "p0233-b0004"]

    # Legacy compiled/stored PageIR with [0, 0, 1, 1] empty salutation heals during repair_pages_for_compile
    legacy_p = make_page(
        233,
        [
            make_block("p0233-b0011", 233, "dateline", "[1838.]", epistolary_transition="starts_new_letter", bbox=[700, 180, 880, 210]),
            make_block("p0233-b0012", 233, "salutation", "", bbox=[0, 0, 1, 1]),
            make_block("p0233-b0013", 233, "body", "Thank you for your nice little letter.", bbox=[100, 220, 900, 480]),
        ],
        printed_folio="219",
    )
    repaired = repair_pages_for_compile([legacy_p])
    assert [b.block_id for b in repaired[0].blocks] == ["p0233-b0011", "p0233-b0013"]


def test_a2_s11_a6_s01_judge_hyphen_wrap_preserves_attested_compounds(tmp_path: Path) -> None:
    jc = Counter({"involved": 11, "an": 414, "mat": 3, "covered": 3, "flower": 25, "garden": 18, "wire": 2, "gauze": 2, "de": 15, "formed": 4, "smooth": 7, "ness": 2, "bound": 15, "ing": 7, "land": 69, "row": 2, "comfort": 3, "ably": 2, "at": 100, "tendance": 1, "may": 10, "fair": 5, "for": 40, "gotten": 2, "be": 50, "loved": 8, "jaw": 3, "break": 4})
    hc = Counter()

    assert judge_hyphen_wrap("involved", "an", jc, hc)[0] == "keep"
    assert judge_hyphen_wrap("mat", "covered", jc, hc)[0] == "keep"
    assert judge_hyphen_wrap("flower", "garden", jc, hc)[0] == "keep"
    assert judge_hyphen_wrap("wire", "gauze", jc, hc)[0] == "keep"

    # Productive affixes, capitalized halves, and non->=2 pairs still soft-wrap cleanly
    assert judge_hyphen_wrap("de", "formed", jc, hc)[0] == "join"
    assert judge_hyphen_wrap("smooth", "ness", jc, hc)[0] == "join"
    assert judge_hyphen_wrap("bound", "ing", jc, hc)[0] == "join"
    assert judge_hyphen_wrap("comfort", "ably", jc, hc)[0] == "join"
    assert judge_hyphen_wrap("Row", "land", jc, hc)[0] == "join"
    assert judge_hyphen_wrap("May", "fair", jc, hc)[0] == "join"
    assert judge_hyphen_wrap("at", "tendance", jc, hc)[0] == "join"

    # Self-attestation & U+00AC witness soft-hyphens must NOT self-attest continuation fragments
    wdir = tmp_path / "wit"
    wdir.mkdir()
    (wdir / "page_0010.txt").write_text(
        "stretched wire and gauze across the wire and gauze window\nIt was hor\u00ac\nribly cold.",
        encoding="utf-8",
    )
    p = make_page(
        162,
        [make_block("p0162-b0003", 162, "body", "Everything eat-\nable goes in the wire-\ngauze cupboard. And hor-\nribly still.")],
    )
    w_jc, _ = count_corpus_word_forms([p], witness_dir=wdir)
    assert w_jc["hor"] == 0 and w_jc["ribly"] == 0
    out_pages, _ = resolve_page_ir_line_wraps([p], witness_dir=wdir)
    assert out_pages[0].blocks[0].plain_text == "Everything eatable goes in the wire-gauze cupboard. And horribly still."

    # One-sided multi-hyphenated compounds join when second half is a bound affix or unattested, and never orphan '-creatures'
    assert dedup_or_join_cross_page_tagged("long-for-", "gotten days", jc, hc)[0] == "long-forgotten"
    assert dedup_or_join_cross_page_tagged("well-be-", "loved friend", jc, hc)[0] == "well-beloved"
    assert dedup_or_join_cross_page_tagged("jaw-break-", "ing word", jc, hc)[0] == "jaw-breaking"
    jc_fel = Counter({"fellow": 5, "fel": 1, "low": 20})
    assert dedup_or_join_cross_page_tagged("your fel-", "low-creatures.", jc_fel, hc) == ("your fellow-creatures.", "")

    # Cross-page hyphen + matching witnesses/page_NNNN.txt must NOT double-count 'tendance' (1+1=2)
    wit2 = tmp_path / "witnesses"
    wit2.mkdir()
    (wit2 / "page_0146.txt").write_text("and is ever in at-\n", encoding="utf-8")
    (wit2 / "page_0147.txt").write_text("HEADER\n133\ntendance on human thought.", encoding="utf-8")
    p146 = make_page(146, [make_block("p0146-b0009", 146, "body", "and is ever in at-", continues_to_next=True)])
    p147 = make_page(147, [make_block("p0147-b0003", 147, "body", "tendance on human thought.", continues_from_prev=True)])
    jc2, _ = count_corpus_word_forms([p146, p147], witness_dir=wit2)
    assert jc2["tendance"] <= 1
    joined_att = apply_cross_page_prose_joins([p146, p147], witness_dir=wit2)
    assert joined_att[0].plain_text == "and is ever in attendance" and joined_att[1].plain_text == "on human thought."


def test_a2_s12_a6_s03_cross_page_folio_gap_multi_hyphen_and_completed_para() -> None:
    # 1. Missing printed folios (xlix=49 -> lii=52) must NEVER bridge
    p57 = make_page(57, [make_block("p0057-b0005", 57, "body", "refrained from all con-", continues_to_next=True)], printed_folio="xlix")
    p58 = make_page(58, [make_block("p0058-b0001", 58, "body", "removal again to Rouen.", continues_from_prev=True)], printed_folio="lii")
    out_folio = apply_cross_page_prose_joins([p57, p58])
    assert out_folio[0].plain_text.endswith("con-") and out_folio[1].plain_text.startswith("removal")

    # Arabic folio gap (10 -> 13) also blocked
    p10 = make_page(10, [make_block("p0010-b0001", 10, "body", "going by-", continues_to_next=True)], printed_folio="10")
    p11 = make_page(11, [make_block("p0011-b0001", 11, "body", "way of Paris.", continues_from_prev=True)], printed_folio="13")
    out_ar = apply_cross_page_prose_joins([p10, p11])
    assert out_ar[0].plain_text.endswith("by-")

    # 2. Multi-hyphen compound across page turn retains hyphen cleanly on left block
    l_res, r_res = dedup_or_join_cross_page_tagged("<i>ne-me-</i>", "<i>it-ti-šu</i> <b>90</b>", Counter(), Counter())
    assert l_res == "<i>ne-me-it-ti-šu</i>" and r_res == "<b>90</b>"

    # 3. A6-S03: Indented new paragraph after terminal punctuation MUST NOT merge; flush-left continuation stays joined; catchwords strip & join
    p36 = make_page(36, [make_block("p0036-b0009", 36, "body", "We shall reach you when I come there.", continues_to_next=False)], printed_folio="26")
    p37 = make_page(37, [make_block("p0037-b0002", 37, "body", "Dhulia is a very restful place.", continues_from_prev=True, alignment="indented")], printed_folio="27")
    out_ind = apply_cross_page_prose_joins([p36, p37])
    assert out_ind[0].continues_to_next is False
    assert out_ind[1].continues_from_prev is False

    p151 = make_page(151, [make_block("p0151-b0009", 151, "body", "they failed. Why ?", continues_to_next=False)], printed_folio="140")
    p152 = make_page(152, [make_block("p0152-b0002", 152, "body", "Because few ever persevere.", continues_from_prev=True, alignment="left")], printed_folio="141")
    out_flush = apply_cross_page_prose_joins([p151, p152])
    assert out_flush[0].continues_to_next is True
    assert out_flush[1].continues_from_prev is True

    p16 = make_page(16, [make_block("p0016-b0002", 16, "body", "accurately poised upon their\nPoints.", continues_to_next=False)], printed_folio="6")
    p17 = make_page(17, [make_block("p0017-b0002", 17, "body", "Points. This proves my theorem.", continues_from_prev=True, alignment="indented")], printed_folio="7")
    out_cw = apply_cross_page_prose_joins([p16, p17])
    assert out_cw[0].continues_to_next is True and out_cw[0].plain_text.endswith("their")
    assert out_cw[1].continues_from_prev is True and out_cw[1].plain_text.startswith("Points.")


def test_a2_s13_mixed_book_numeric_sup_promotion_and_legacy_linking() -> None:
    p1 = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
            make_block("p0001-b0002", 1, "body", "Modern page note<fnref>1</fnref>."),
            make_block("p0001-b0003", 1, "footnote", "First note.", note_label="1"),
        ],
    )
    # p2 is un-migrated numeric <sup> page; p3 is sacred human-protected legacy <sup> page
    p2 = make_page(
        2,
        [
            make_block("p0002-b0001", 2, "body", "Legacy page text<sup>1</sup> and cuneiform:\n<sup>2</sup>[a-na]."),
            make_block("p0002-b0002", 2, "footnote", "Second note.", note_label="1"),
        ],
    )
    p3 = make_page(
        3,
        [
            make_block("p0003-b0001", 3, "body", "Human protected page<sup>1</sup>."),
            make_block("p0003-b0002", 3, "footnote", "Protected note.", note_label="1"),
        ],
    )
    fns = {
        "fn-p0001-1": FootnoteItem(footnote_id="fn-p0001-1", label="1", origin_page=1, tagged_text="First note.", plain_text="First note.", block_ids=["p0001-b0003"]),
        "fn-p0002-1": FootnoteItem(footnote_id="fn-p0002-1", label="1", origin_page=2, tagged_text="Second note.", plain_text="Second note.", block_ids=["p0002-b0002"]),
        "fn-p0003-1": FootnoteItem(footnote_id="fn-p0003-1", label="1", origin_page=3, tagged_text="Protected note.", plain_text="Protected note.", block_ids=["p0003-b0002"]),
    }
    promoted = promote_attested_legacy_sup_callouts([p1, p2, p3], fns, protected_pages={3})
    assert "<fnref>1</fnref>" in promoted[1].blocks[0].tagged_text
    assert "<sup>2</sup>[a-na]" in promoted[1].blocks[0].tagged_text
    assert "<fnref>" not in promoted[2].blocks[0].tagged_text  # p3 kept immutable

    ast = compile_collection_ast(
        [p1, p2, p3],
        book_id="mix-fn",
        title="Mix",
        proof_ledger={"pages": {"3": {"status": "p1_proofed", "p1_reviewer_id": "v1"}}},
    )
    unlinked = [f for f in ast.findings if f.code in {"unmatched_callout", "unlinked_footnote"}]
    assert not unlinked, f"Mixed book lost legacy callouts on p2/p3: {unlinked}"
    from lanterns.renderers.html_utils import render_inline_html, render_inline_markdown
    from lanterns.renderers.render_markdown_tei import _render_tei_inline

    p3_blk = next(b for b in ast.pages[2].blocks if b.block_id == "p0003-b0001")
    p3_fn = ast.footnotes["fn-p0003-1"]
    assert 'class="fn-ref"' in render_inline_html(p3_blk.tagged_text, block_footnotes=[p3_fn], allow_legacy_sup=False)
    assert "[^" in render_inline_markdown(p3_blk.tagged_text, [p3_fn], allow_legacy_sup=False)
    assert 'type="noteref"' in _render_tei_inline(p3_blk.tagged_text, block_footnotes=[p3_fn], allow_legacy_sup=False)


def test_a2_s14_a7_11_a7_12_dual_stream_footnote_spills_and_seam_validator() -> None:
    # Case 1 (rammohun p120->p121 + p275->p276): bottom footnote ALREADY on p+1 + main upper ends on period
    p275 = make_page(
        275,
        [
            make_block("p0275-b0001", 275, "body", "Finished upper prose sentence.", continues_to_next=False, bbox=[100, 100, 900, 600]),
            make_block("p0275-b0002", 275, "footnote", "† Open note without punct", note_label="†", continues_to_next=False, bbox=[100, 700, 900, 900]),
        ],
    )
    p276 = make_page(
        276,
        [
            make_block("p0276-b0001", 276, "body", "New paragraph above continuing to next.", continues_to_next=True, bbox=[100, 100, 900, 280]),
            make_block("p0276-b0002", 276, "blockquote", "honour to have entrusted to him.", bbox=[100, 320, 900, 500]),
            make_block("p0276-b0003", 276, "footnote", "* Second tier note.", note_label="*", bbox=[100, 600, 900, 750]),
        ],
    )
    rec1 = reconcile_dual_stream_footnotes([p275, p276])
    assert rec1[1].blocks[0].type == "body"
    assert rec1[1].blocks[1].type == "footnote" and rec1[1].blocks[1].continues_from_prev is True
    assert rec1[1].blocks[2].note_label == "*"

    # Case 2 (hammurabi p313->p314): list_item upper block
    p313 = make_page(
        313,
        [
            make_block("p0313-b0001", 313, "list_item", "Item one open", bbox=[100, 100, 900, 600]),
            make_block("p0313-b0002", 313, "footnote", "48 See also", note_label="48", bbox=[100, 700, 900, 900]),
        ],
    )
    p314 = make_page(
        314,
        [
            make_block("p0314-b0012", 314, "list_item", "next listed item.", bbox=[100, 100, 900, 220]),
            make_block("p0314-b0013", 314, "body", "lines 12 and 14 of obverse.", bbox=[100, 260, 900, 360]),
            make_block("p0314-b0014", 314, "footnote", "49 Another note.", note_label="49", bbox=[100, 500, 900, 620]),
        ],
    )
    rec2 = reconcile_dual_stream_footnotes([p313, p314])
    assert rec2[1].blocks[1].type == "footnote"

    # Case 3 (literature p85->p86 clamped [999, 1000] & p368->p369 gap=15)
    p85 = make_page(
        85,
        [
            make_block("p0085-b0001", 85, "body", "Duchess had four virgins in", bbox=[100, 100, 900, 600]),
            make_block("p0085-b0005", 85, "footnote", "1 A living wit-", note_label="1", bbox=[100, 700, 900, 900]),
        ],
    )
    p86 = make_page(
        86,
        [
            make_block("p0086-b0004", 86, "body", "attendance on her trial.", bbox=[158, 295, 1000, 1000]),
            make_block("p0086-b0005", 86, "body", "ness of the first marriage.", continues_from_prev=True, bbox=[158, 999, 1000, 1000]),
        ],
    )
    rec3 = reconcile_dual_stream_footnotes([p85, p86])
    assert rec3[1].blocks[1].type == "footnote"

    p368 = make_page(
        368,
        [
            make_block("p0368-b0005", 368, "body", "they agreed in opinion that", bbox=[100, 100, 900, 600]),
            make_block("p0368-b0006", 368, "footnote", "1 He made", note_label="1", bbox=[100, 700, 900, 900]),
        ],
    )
    p369 = make_page(
        369,
        [
            make_block("p0369-b0004", 369, "body", "a speech be given.", bbox=[100, 100, 900, 250]),
            make_block("p0369-b0005", 369, "body", "others which gave pleasure.", bbox=[100, 265, 900, 420]),
        ],
    )
    rec4 = reconcile_dual_stream_footnotes([p368, p369])
    assert rec4[1].blocks[1].type == "footnote"

    # Same-page tail MUST NOT swallow new letter header / salutation / heading
    p_tail = make_page(
        5,
        [
            make_block("p0005-b0001", 5, "body", "Open prose line", continues_to_next=True),
            make_block("p0005-b0002", 5, "footnote", "1 Bottom note.", note_label="1"),
            make_block("p0005-b0003", 5, "salutation", "My dear Sir,", epistolary_transition="starts_new_letter"),
        ],
    )
    rec_tail = reconcile_dual_stream_footnotes([p_tail])
    assert rec_tail[0].blocks[2].type == "salutation" and rec_tail[0].blocks[2].epistolary_transition == "starts_new_letter"

    # Cross-type dangling hyphen seam check fires loudly on unhealed split
    ast_seam = compile_collection_ast(
        [
            make_page(85, [make_block("p0085-b0001", 85, "letter_header", "I", epistolary_transition="starts_new_letter"), make_block("p0085-b0002", 85, "body", "Main text<fnref>1</fnref>"), make_block("p0085-b0005", 85, "footnote", "1 A living wit-", note_label="1")]),
            make_page(86, [make_block("p0086-b0001", 86, "body", "ness of the first marriage.")]),
        ],
        book_id="seam-warn",
        title="Seam",
        proof_ledger={"pages": {"85": {"status": "p1_proofed", "p1_reviewer_id": "v1"}, "86": {"status": "p1_proofed", "p1_reviewer_id": "v1"}}},
    )
    findings = run_ast_validators(ast_seam)
    assert any(f.code == "cross_type_dangling_hyphen_seam" for f in findings)


def test_a7_03_a7_04_mixed_axis_bboxes_and_degenerate_bbox_warning() -> None:
    # Case 1 (bapu p354): upright top block + per-block transposed [y0, x0, y1, x1] blocks
    mixed_full = [
        make_block("p0354-b0001", 354, "body", "me. I want you to feel inner joy.", bbox=[101, 75, 959, 125]),
        make_block("p0354-b0002", 354, "valediction", "Love,", bbox=[127, 473, 151, 559]),
        make_block("p0354-b0004", 354, "postscript", "Your khadi has now come and I saw it.", bbox=[175, 105, 249, 960]),
        make_block("p0354-b0009", 354, "body", "I have your big and good letter today.", bbox=[391, 111, 514, 969]),
    ]
    fixed1, hit1 = repair_transposed_page_bboxes(mixed_full)
    assert hit1 is True
    assert fixed1[0].bbox == [101, 75, 959, 125]  # Upright preserved
    assert fixed1[2].bbox == [105, 175, 960, 249]  # Transposed fixed
    assert repair_transposed_page_bboxes(fixed1)[1] is False

    # Case 2 (vivekananda p360): leading-pair [y0, x0, x1, y1] distortion
    mixed_xy = [
        make_block("p0360-b0001", 360, "running_header", "LETTERS", bbox=[291, 78, 714, 93]),
        make_block("p0360-b0004", 360, "body", "Most of our friends came safely here.", bbox=[168, 120, 884, 323]),
        make_block("p0360-b0005", 360, "body", "I enjoyed Switzerland immensely today.", bbox=[334, 119, 884, 488]),
        make_block("p0360-b0009", 360, "body", "It is getting late in the night now.", bbox=[769, 117, 880, 857]),
    ]
    fixed2, hit2 = repair_transposed_page_bboxes(mixed_xy)
    assert hit2 is True
    assert fixed2[0].bbox == [291, 78, 714, 93]
    assert fixed2[3].bbox == [117, 769, 880, 857]
    assert repair_transposed_page_bboxes(fixed2)[1] is False

    # Case 3 (rammohun p135): sideways table_rows under upright header MUST NOT swap
    sideways_tbl = [
        make_block("p0135-b0001", 135, "running_header", "STATISTICS", bbox=[332, 51, 681, 67]),
        make_block("p0135-b0003", 135, "table_row", "Division of Calcutta.", bbox=[36, 703, 72, 899]),
        make_block("p0135-b0005", 135, "table_row", "Burdwan | 50 | 67", bbox=[134, 668, 152, 902]),
    ]
    _, hit_tbl = repair_transposed_page_bboxes(sideways_tbl)
    assert hit_tbl is False

    # Case 4 (A7-04): degenerate bbox sliver emits validator warning, excluding ornamental_break
    ast_deg = compile_collection_ast(
        [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter", bbox=[400, 100, 600, 130]),
                    make_block("p0001-b0002", 1, "body", "Clamped sliver.", bbox=[158, 999, 1000, 1000]),
                    make_block("p0001-b0003", 1, "ornamental_break", "* * *", bbox=[350, 500, 650, 501]),
                ],
            )
        ],
        book_id="deg-warn",
        title="Deg",
    )
    deg_findings = [f for f in run_ast_validators(ast_deg) if f.code == "degenerate_bbox"]
    assert len(deg_findings) == 1 and deg_findings[0].block_id == "p0001-b0002" and deg_findings[0].severity == "info"


def test_ws03_ast_diff_regression_guards() -> None:
    # 1. Mixed-book vulgar fractions & subscripts MUST NOT promote to <fnref>, and pure-legacy books avoid rewriting numeric <sup>
    p1_mix = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "body", "Modern note<fnref>1</fnref>."),
            make_block("p0001-b0002", 1, "footnote", "Note one.", note_label="1"),
        ],
    )
    p2_frac = make_page(
        2,
        [
            make_block("p0002-b0001", 2, "body", "About <sup>1</sup>/<sub>1000</sub> part, 5<sup>1</sup>\u2044<sub>2</sub> yards, 3<sub>2</sub><sup>1</sup> taies, and <sup>1</sup>[a-na], <sup>1</sup>[sa]."),
        ],
    )
    fns_frac = {
        "fn-p0001-1": FootnoteItem(footnote_id="fn-p0001-1", label="1", origin_page=1, tagged_text="Note one.", plain_text="Note one.", block_ids=["p0001-b0002"]),
        "fn-p0001-star": FootnoteItem(footnote_id="fn-p0001-star", label="*", origin_page=1, tagged_text="Star note.", plain_text="Star note.", block_ids=["p0001-b0003"]),
    }
    prom_mix = promote_attested_legacy_sup_callouts([p1_mix, p2_frac], fns_frac)
    assert prom_mix[1].blocks[0].tagged_text == p2_frac.blocks[0].tagged_text

    # Pure legacy book does not rewrite numeric <sup>1</sup> or symbol <sup>*</sup> into <fnref>
    p1_leg = make_page(1, [make_block("p0001-b0001", 1, "footnote", "First.", note_label="1"), make_block("p0001-b0002", 1, "footnote", "Star.", note_label="*")])
    p2_leg = make_page(2, [make_block("p0002-b0001", 2, "body", "Legacy<sup>1</sup> text<sup>*</sup>.")])
    prom_leg = promote_attested_legacy_sup_callouts([p1_leg, p2_leg], fns_frac)
    assert prom_leg[1].blocks[0].tagged_text == "Legacy<sup>1</sup> text<sup>*</sup>."

    # 2. Upright constant-x0 / right-column / right-aligned / TOC blocks MUST NOT trigger _detect_xy_leading_swap_indices
    upright_pages = [
        [
            make_block("b1", 363, "body", "Left col.", alignment="two_column_left", bbox=[60, 100, 460, 900]),
            make_block("b2", 363, "body", "Index item A.", alignment="two_column_right", bbox=[493, 248, 777, 263]),
            make_block("b3", 363, "body", "Index item B.", alignment="two_column_right", bbox=[493, 263, 791, 278]),
        ],
        [
            make_block("b4", 29, "body", "Left text block.", bbox=[120, 180, 900, 230]),
            make_block("b5", 29, "valediction", "Yours faithfully,", bbox=[726, 240, 916, 260]),
            make_block("b6", 29, "signature", "Rammohun.", bbox=[734, 270, 926, 289]),
        ],
        [
            make_block("b7", 14, "toc_entry", "Letter I.", bbox=[165, 96, 900, 135]),
            make_block("b8", 14, "toc_entry", "Letter II.", bbox=[165, 105, 900, 140]),
        ],
    ]
    for blks in upright_pages:
        _, hit = repair_transposed_page_bboxes(blks)
        assert hit is False

    # 3. Embedded quoted letter inside footnote introducing via ':—' stays footnote (rammohun p72)
    p_emb = make_page(
        72,
        [
            make_block("p0072-b0003", 72, "editorial", "wrote in a letter* to Mr. Estlin", continues_to_next=True),
            make_block("p0072-b0004", 72, "footnote", "* Worth reproducing in its entirety:—", note_label="*"),
            make_block("p0072-b0005", 72, "dateline", "24, Gower Street,\n27th Nov. 1833.", epistolary_transition="starts_new_letter"),
            make_block("p0072-b0006", 72, "body", "My dear Sir, Your kind letter."),
        ],
    )
    rec_emb = reconcile_dual_stream_footnotes([p_emb])
    assert rec_emb[0].blocks[2].type == "footnote" and rec_emb[0].blocks[2].epistolary_transition == "none"
    assert rec_emb[0].blocks[3].type == "footnote"

    # 4. Sequential list_item ('a) ...' -> 'b) ...') with vertical gap>=12 MUST NOT flip to footnote (faraday p97)
    p_prev = make_page(
        96,
        [
            make_block("p0096-b0011", 96, "body", "Main upper text", bbox=[100, 100, 900, 600]),
            make_block("p0096-b0015", 96, "footnote", "4 This letter was read at the", note_label="4", bbox=[100, 750, 900, 880]),
        ],
    )
    p_list = make_page(
        97,
        [
            make_block("p0097-b0006", 97, "list_item", "a) upon the nature of metal", bbox=[131, 499, 825, 534]),
            make_block("p0097-b0007", 97, "list_item", "b) upon the chemical constitution.", bbox=[130, 547, 825, 584]),
        ],
    )
    rec_list = reconcile_dual_stream_footnotes([p_prev, p_list])
    assert rec_list[1].blocks[1].type == "list_item"


def test_ws03_round2_r1_r2_regression_guards(tmp_path: Path) -> None:
    # R2.1 (poe-valentine p30): mid-line hyphens stay intact when j_uses == 2 without a witness line-end break
    p_poe_2 = make_page(
        30,
        [make_block("p0030-b0001", 30, "body", "Paid the shoe-maker and hair-dresser; the shoemaker met a shoemaker, and the hairdresser met a hairdresser.")],
    )
    out_poe, _ = resolve_page_ir_line_wraps([p_poe_2])
    assert "shoe-maker and hair-dresser;" in out_poe[0].blocks[0].plain_text

    # R2.2 (vivekananda p189): mid-line compound appearing once in PageIR + once mid-line in witness hits h_uses==2 and stays hyphenated
    wit_pc = tmp_path / "wit_pc"
    wit_pc.mkdir()
    (wit_pc / "page_0189.txt").write_text("beware of priest-craft and priestcraft priestcraft priestcraft.", encoding="utf-8")
    p_pc = make_page(189, [make_block("p0189-b0001", 189, "body", "beware of priest-craft in all ages.")])
    out_pc, _ = resolve_page_ir_line_wraps([p_pc], witness_dir=wit_pc)
    assert "priest-craft" in out_pc[0].blocks[0].plain_text

    # R2.3 (newton p35): witness line-end break allows j_uses == 2 to heal VLM-flattened inline wrap mechani-cal -> mechanical
    wit_mech = tmp_path / "wit_mech"
    wit_mech.mkdir()
    (wit_mech / "page_0035.txt").write_text("purely mechani-\ncal causes; mechanical laws and mechanical force.", encoding="utf-8")
    p_mech = make_page(35, [make_block("p0035-b0001", 35, "body", "purely mechani-cal causes.")])
    out_mech, _ = resolve_page_ir_line_wraps([p_mech], witness_dir=wit_mech)
    assert out_mech[0].blocks[0].plain_text == "purely mechanical causes."

    # R1: Indented capitalized blockquote, list_item, numbered comma-ended body, and semicolon legal body MUST stay split;
    # hanging-indent index_entry -> index_entry stays joined.
    pairs = [
        (
            make_block("p0102-b0008", 102, "editorial", "she continues:—", continues_to_next=True),
            make_block("p0103-b0002", 103, "blockquote", "“ Overjoyed was I to read your note.", alignment="indented", continues_from_prev=True),
        ),
        (
            make_block("p0261-b0007", 261, "body", "Remember these few points :—", continues_to_next=True),
            make_block("p0262-b0002", 262, "list_item", "1. We are Sannyasins.", alignment="indented", continues_from_prev=True),
        ),
        (
            make_block("p0144-b0005", 144, "body", "4. Richard Steel ... heard from the Lord Ambassador,", continues_to_next=False),
            make_block("p0145-b0002", 145, "body", "5. Tho. Rastell is of opinion that", alignment="indented", continues_from_prev=True),
        ),
        (
            make_block("p0555-b0011", 555, "blockquote", "according to the manner of our ancestors;", continues_to_next=False),
            make_block("p0556-b0002", 556, "blockquote", "And I direct the said Annie H. Ide", alignment="indented", continues_from_prev=True),
        ),
    ]
    for lb, rb in pairs:
        res = apply_cross_page_prose_joins([make_page(lb.page_number, [lb]), make_page(rb.page_number, [rb])])
        assert res[0].continues_to_next is False, f"Merged {lb.block_id}->{rb.block_id}"
        assert res[1].continues_from_prev is False, f"Merged {lb.block_id}->{rb.block_id}"

    idx_l = make_block("p0367-b0009", 367, "index_entry", "English and", continues_to_next=True)
    idx_r = make_block("p0368-b0002", 368, "index_entry", "American stars.", alignment="indented", continues_from_prev=True)
    res_idx = apply_cross_page_prose_joins([make_page(367, [idx_l]), make_page(368, [idx_r])])
    assert res_idx[0].continues_to_next is True and res_idx[1].continues_from_prev is True


def test_wave2a_app3_concordance_volume_sup_not_promoted_to_fnref() -> None:
    from lanterns.core.models import TableCell

    p20 = make_page(
        20,
        [
            make_block(
                "p0020-b0004",
                20,
                "table_row",
                "15 a | 382<sup>2</sup> <fnref>*</fnref> | 499<sup>3</sup>",
                cells=[
                    TableCell(text="15 a"),
                    TableCell(text="382<sup>2</sup> <fnref>*</fnref>"),
                    TableCell(text="499<sup>3</sup>"),
                ],
            ),
            make_block("p0020-b0052", 20, "footnote", "Also in F. viii. 16.", note_label="*"),
        ],
    )
    p22 = make_page(
        22,
        [
            make_block(
                "p0022-b0004",
                22,
                "table_row",
                "13 a<fnref>1</fnref> | 799<sup>4</sup> | 840<sup>4</sup>",
                cells=[
                    TableCell(text="13 a<fnref>1</fnref>"),
                    TableCell(text="799<sup>4</sup>"),
                    TableCell(text="840<sup>4</sup>"),
                ],
            ),
            make_block("p0022-b0020", 22, "footnote", "Teubner arrangement.", note_label="1"),
        ],
    )
    p23 = make_page(
        23,
        [
            make_block(
                "p0023-b0001",
                23,
                "body",
                "Intro<fnref>1</fnref> quote<fnref>2</fnref> more<fnref>3</fnref> end<fnref>4</fnref>.",
            ),
            make_block("p0023-b0005", 23, "footnote", "Note one.", note_label="1"),
            make_block("p0023-b0006", 23, "footnote", "Note two.", note_label="2"),
            make_block("p0023-b0007", 23, "footnote", "Note three.", note_label="3"),
            make_block("p0023-b0008", 23, "footnote", "Note four.", note_label="4"),
        ],
    )
    ast = compile_collection_ast([p20, p22, p23], book_id="concordance-sup-test", title="Concordance Sup Test")
    fn_findings = [f for f in ast.findings if f.code in {"unmatched_callout", "unlinked_footnote"}]
    assert not fn_findings, f"Volume superscripts promoted into false callouts: {fn_findings}"
    p22_row = next(b for b in ast.pages[1].blocks if b.block_id == "p0022-b0004")
    assert "799<sup>4</sup>" in p22_row.tagged_text
    assert "<fnref>4</fnref>" not in p22_row.tagged_text

