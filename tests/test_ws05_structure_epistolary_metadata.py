"""Test-first WS-05 regression suite covering A3-01..A3-19, A6-S02, A6-S07, and A7-15."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from lanterns.core.display_text import parse_explicit_date_iso
from lanterns.core.tags import sanitize_plan_unit_label
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.epistolary.metadata import parse_header_metadata_lines
from lanterns.epistolary.segmentation import _attach_framing_side
from lanterns.epistolary.structure_compile import compile_from_structure_plan
from lanterns.extraction.structure_pass import (
    _PASS2B_OBJECT_SCHEMA,
    _coalesce_section_units,
    _find_boundary_candidates,
    _format_skeleton_line,
    _normalize_corrs,
    _normalize_raw_unit,
    _run_pass2b_sections,
    _split_unit_for_new_letter,
)
from lanterns.providers.base import ProviderSuccess
from lanterns.validation.architecture_guard import MAX_SUBSYSTEM_BRANCHES, run_architecture_guard
from tests.conftest import make_block, make_page


def _minimal_plan(sec_kind: str, units: list[dict[str, Any]], all_blocks: list[Any]) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "book_id": "test-book",
        "decisions_verified": 0,
        "escalated_count": 0,
        "models_used": {},
        "total_cost_usd": 0.0,
        "sections": [
            {
                "section_id": "sec-01",
                "kind": sec_kind,
                "title_plain": "Correspondence",
                "start_block_id": all_blocks[0].block_id,
                "end_block_id": all_blocks[-1].block_id,
                "start_anchor": {"page_number": all_blocks[0].page_number, "block_id": all_blocks[0].block_id},
                "end_anchor": {"page_number": all_blocks[-1].page_number, "block_id": all_blocks[-1].block_id},
                "units": units,
            }
        ],
    }


def test_a3_01_and_a3_02_coalesce_preserves_headed_calendared_and_dateline_opened_letters() -> None:
    # A3-01: Three short calendared letter abstracts on p.213 (header + dateline + editorial note) must NOT merge forward.
    blks_01 = [
        make_block("p0213-b0012", 213, "letter_header", "5", epistolary_transition="starts_new_letter"),
        make_block("p0213-b0013", 213, "dateline", "Thomas Keridge from Agimere, 20th September, 1614."),
        make_block("p0213-b0014", 213, "editorial", "[See No. 165.]"),
        make_block("p0213-b0015", 213, "letter_header", "6", epistolary_transition="starts_new_letter"),
        make_block("p0213-b0016", 213, "dateline", "Wm. Edwards' private letter to Sir Thomas Smith."),
        make_block("p0213-b0017", 213, "editorial", "[See No. 219.]"),
        make_block("p0213-b0018", 213, "letter_header", "7", epistolary_transition="starts_new_letter"),
        make_block("p0213-b0019", 213, "dateline", "Richard Baker's letter in Saldania, 20th June, 1615."),
        make_block("p0213-b0020", 213, "body", "All the masters erred in their course."),
    ]
    by_id_01 = {b.block_id: b for b in blks_01}
    units_01 = [
        {"unit_id": "u1", "kind": "letter", "start_block_id": "p0213-b0012", "end_block_id": "p0213-b0014", "block_ids": ["p0213-b0012", "p0213-b0013", "p0213-b0014"], "label": "5", "boundary_confidence": "high"},
        {"unit_id": "u2", "kind": "letter", "start_block_id": "p0213-b0015", "end_block_id": "p0213-b0017", "block_ids": ["p0213-b0015", "p0213-b0016", "p0213-b0017"], "label": "6", "boundary_confidence": "high"},
        {"unit_id": "u3", "kind": "letter", "start_block_id": "p0213-b0018", "end_block_id": "p0213-b0020", "block_ids": ["p0213-b0018", "p0213-b0019", "p0213-b0020"], "label": "7", "boundary_confidence": "high"},
    ]
    out_01 = _coalesce_section_units(units_01, by_id_01, sec_kind="epistolary_part")
    assert [u["label"] for u in out_01] == ["5", "6", "7"]

    # Genuine orphan opener before a headerless body unit still merges forward.
    blks_orphan = [
        make_block("p0001-b0001", 1, "dateline", "Calcutta, May 1, 1918", epistolary_transition="starts_new_letter"),
        make_block("p0001-b0002", 1, "body", "Dear Friend, I write today."),
    ]
    out_orphan = _coalesce_section_units(
        [
            {"unit_id": "ua", "kind": "letter", "start_block_id": "p0001-b0001", "end_block_id": "p0001-b0001", "block_ids": ["p0001-b0001"], "boundary_confidence": "high"},
            {"unit_id": "ub", "kind": "letter", "start_block_id": "p0001-b0002", "end_block_id": "p0001-b0002", "block_ids": ["p0001-b0002"], "boundary_confidence": "high"},
        ],
        {b.block_id: b for b in blks_orphan},
        sec_kind="epistolary_part",
    )
    assert len(out_orphan) == 1

    # A3-02: Dateline opener followed by misclassified editorial_bridge containing body MUST NOT merge backward onto prior letter.
    blks_02 = [
        make_block("p0079-b0005", 79, "dateline", "Shileida, July 20th, 1917", epistolary_transition="starts_new_letter"),
        make_block("p0079-b0006", 79, "body", "Glowing and glistening."),
        make_block("p0079-b0009", 79, "dateline", "Calcutta, March 6th, 1918", epistolary_transition="starts_new_letter"),
        make_block("p0079-b0010", 79, "editorial", "(The letters that follow were written to W. W. Pearson)"),
        make_block("p0079-b0011", 79, "body", "Each one of us in this unfortunate country is looked upon with suspicion."),
    ]
    units_02 = [
        {"unit_id": "u54", "kind": "letter", "start_block_id": "p0079-b0005", "end_block_id": "p0079-b0006", "block_ids": ["p0079-b0005", "p0079-b0006"], "date_raw": "July 20th, 1917", "boundary_confidence": "high"},
        {"unit_id": "u55", "kind": "letter", "start_block_id": "p0079-b0009", "end_block_id": "p0079-b0009", "block_ids": ["p0079-b0009"], "date_raw": "March 6th, 1918", "date_iso": "1918-03-06", "boundary_confidence": "high"},
        {"unit_id": "u56", "kind": "editorial_bridge", "start_block_id": "p0079-b0010", "end_block_id": "p0079-b0011", "block_ids": ["p0079-b0010", "p0079-b0011"], "boundary_confidence": "high"},
    ]
    out_02 = _coalesce_section_units(units_02, {b.block_id: b for b in blks_02}, sec_kind="epistolary_part")
    assert len(out_02) == 2
    assert out_02[0]["block_ids"] == ["p0079-b0005", "p0079-b0006"]
    assert out_02[1]["kind"] == "letter"
    assert out_02[1]["date_iso"] == "1918-03-06"
    assert out_02[1]["block_ids"] == ["p0079-b0009", "p0079-b0010", "p0079-b0011"]


def test_a3_04_and_a7_15_promote_headed_epistolary_part_letter_excerpts_only() -> None:
    blks = [
        make_block("p0088-b0004", 88, "letter_header", "XLI", epistolary_transition="starts_new_letter"),
        make_block("p0088-b0005", 88, "editorial", "Extract from a letter to Charles Eliot Norton."),
        make_block("p0088-b0006", 88, "dateline", "Jan. 23, '76."),
        make_block("p0088-b0007", 88, "body", "I suppose you may see one of the Carlyle Medallions."),
        make_block("p0090-b0001", 90, "body", "In his youth he wrote: You must persevere in your study."),
    ]
    plan_ep = _minimal_plan(
        "epistolary_part",
        [
            {"unit_id": "u1", "kind": "letter_excerpt", "start_block_id": "p0088-b0004", "block_ids": ["p0088-b0004", "p0088-b0005", "p0088-b0006", "p0088-b0007"], "label": "XLI"},
            {"unit_id": "u2", "kind": "letter_excerpt", "start_block_id": "p0090-b0001", "block_ids": ["p0090-b0001"]},
        ],
        blks,
    )
    secs_ep, letters_ep = compile_from_structure_plan(
        blks, book_title="Selected Letters", all_page_numbers=[88, 90], failed_pages=set(), structure_plan=plan_ep
    )
    assert [lu.metadata.letter_number_label for lu in letters_ep] == ["XLI"]
    assert secs_ep[0].units[0].kind == "letter_excerpt"

    # Inside a biography chapter, inline letter_excerpt (even if given a label or header) stays non-standalone.
    plan_ch = _minimal_plan(
        "chapter",
        [{"unit_id": "u1", "kind": "letter_excerpt", "start_block_id": "p0088-b0004", "block_ids": ["p0088-b0004", "p0088-b0007"], "label": "XLI"}],
        [blks[0], blks[3]],
    )
    _, letters_ch = compile_from_structure_plan(
        [blks[0], blks[3]], book_title="Biography", all_page_numbers=[88], failed_pages=set(), structure_plan=plan_ch
    )
    assert letters_ch == []


def test_a3_06_skeleton_and_label_callout_sanitization() -> None:
    hdr_fn = make_block("p0021-b0005", 21, "letter_header", "1704. LETTER VII<fnref>1</fnref>.")
    hdr_sup = make_block("p0174-b0003", 174, "letter_header", "174<sup>1</sup>")
    hdr_star = make_block("p0270-b0001", 270, "letter_header", "LETTER XX.<sup>*</sup>")
    hdr_clean = make_block("p0174-b0009", 174, "letter_header", "1741")

    skel = _format_skeleton_line(hdr_fn)
    assert "LETTER VII." in skel and "VII1" not in skel

    assert sanitize_plan_unit_label("LETTER VII1.", [hdr_fn]) == "LETTER VII."
    assert sanitize_plan_unit_label("1741", [hdr_sup]) == "174"
    assert sanitize_plan_unit_label("LETTER XX.*", [hdr_star]) == "LETTER XX."
    # Must NEVER strip valid digits when the header has no <fnref>/<sup> callout
    assert sanitize_plan_unit_label("1741", [hdr_clean]) == "1741"


def test_a3_07_prompt_schema_and_unit_normalization_contract() -> None:
    prompt_txt = Path("prompts/structure_pass_v1.md").read_text(encoding="utf-8")
    assert "[name, kind]" in prompt_txt
    assert "[name, role]" not in prompt_txt

    assert _normalize_corrs([{"name": "East India Co.", "role": "org"}]) == [{"name": "East India Co.", "kind": "org"}]

    req = set(_PASS2B_OBJECT_SCHEMA["properties"]["units"]["items"]["required"])
    assert {"kind", "start_block_id", "end_block_id", "label", "senders", "recipients", "place", "date_raw", "date_iso", "children"} <= req
    assert "title" in _PASS2B_OBJECT_SCHEMA["properties"]["units"]["items"]["properties"]

    u = _normalize_raw_unit({"kind": "document", "start_block_id": "p1-b1", "end_block_id": "p1-b2", "title": "Treaty Draft"})
    assert u is not None and u["title"] == "Treaty Draft"


def test_a3_08_and_a3_16_explicit_date_iso_and_cross_section_year_hint(tmp_path: Path) -> None:
    assert parse_explicit_date_iso("Laus Deo Aboard the Darling 13th of May, 1611.") == "1611-05-13"
    assert parse_explicit_date_iso("January 29, 1881.") == "1881-01-29"
    assert parse_explicit_date_iso("Paris, 17 or 18 May, 1866") == "1866-05"
    assert parse_explicit_date_iso("1656.") == "1656"
    # Dual-year, ambiguous, or uncertain dates must stay None
    assert parse_explicit_date_iso("Aboard the Hector in 14° latitude, the 10th March 1614 [1615].") is None
    assert parse_explicit_date_iso("Cambridge, Feb. 25, 1692-3.") is None
    assert parse_explicit_date_iso("[1845 ?]") is None
    assert parse_explicit_date_iso("[Before June, 1606.]") is None
    assert parse_explicit_date_iso("or 1701. LETTER LVI.") is None

    # Pass 2C split unit preserves dateline date_raw and date_iso
    left_b = [make_block("p0279-b0003", 279, "body", "Ending prior letter.")]
    right_b = [
        make_block("p0279-b0004", 279, "dateline", "John Sandcroft and Edmond Aspinall in Tecoo, 13th November 1615."),
        make_block("p0279-b0005", 279, "body", "Goods sold here."),
    ]
    _, r_unit = _split_unit_for_new_letter({"unit_id": "u78", "block_ids": [b.block_id for b in [*left_b, *right_b]], "children": []}, left_b, right_b)
    assert r_unit["date_iso"] == "1615-11-13"
    assert r_unit["date_raw"] == "John Sandcroft and Edmond Aspinall in Tecoo, 13th November 1615."

    # Cross-section year hint injection (ignores frontmatter publication year)
    blks = [
        make_block("p0001-b0001", 1, "heading", "1925 Edition Preface"),
        make_block("p0002-b0001", 2, "dateline", "Paris, June 1, 1866.", epistolary_transition="starts_new_letter"),
        make_block("p0002-b0002", 2, "body", "First part body."),
        make_block("p0003-b0001", 3, "dateline", "July 4.", epistolary_transition="starts_new_letter"),
        make_block("p0003-b0002", 3, "body", "Second part body."),
    ]
    snapped = [
        {"kind": "frontmatter", "title_plain": "Front", "start_idx": 0, "end_idx": 0},
        {"kind": "epistolary_part", "title_plain": "Part 1", "start_idx": 1, "end_idx": 2},
        {"kind": "epistolary_part", "title_plain": "Part 2", "start_idx": 3, "end_idx": 4},
    ]
    seen_prompts: list[str] = []

    class _MockProv:
        name = "mock"

        def generate(self, req: Any) -> ProviderSuccess:
            body = getattr(req, "dynamic_suffix", "") or req.prompt
            seen_prompts.append(body)
            bids = [ln.split(" ", 1)[0] for ln in body.splitlines() if ln.startswith("p000")]
            return ProviderSuccess(
                data={"units": [["letter", bids[0], bids[-1], None, [], [], None, None, None, []]]},
                raw_response={},
                provenance={},
            )

    from lanterns.core.cost import CostLedger

    _run_pass2b_sections(
        blks,
        snapped,
        prompt_text="Structure",
        pass2b_model="mock/mock",
        fallback_model=None,
        ledger=CostLedger(tmp_path / "ledger.jsonl"),
        provider_factory=lambda _: _MockProv(),
        repo_root=tmp_path,
        max_concurrency=1,
        models_used={},
        max_out_tok=0,
    )
    part2_prompt = next(p for p in seen_prompts if "Part 2" in p)
    assert "1866" in part2_prompt
    assert "1925" not in part2_prompt


def test_a3_09_pass2c_detects_post_closer_signature_or_editorial_bridge() -> None:
    blks = [
        make_block("p0127-b0001", 127, "letter_header", "62. HUMBOLDT TO VARNHAGEN.", epistolary_transition="starts_new_letter"),
        make_block("p0127-b0002", 127, "body", "First letter body."),
        make_block("p0127-b0003", 127, "signature", "A. HT."),
        make_block("p0128-b0003", 128, "editorial", "NOTE BY VARNHAGEN.—On Tuesday Humboldt wrote me..."),
        make_block("p0128-b0004", 128, "body", "You need not return the trash."),
        make_block("p0128-b0005", 128, "signature", "A. HT."),
    ]
    unit = {"unit_id": "u62", "kind": "letter", "start_block_id": "p0127-b0001", "block_ids": [b.block_id for b in blks], "children": []}
    cands = _find_boundary_candidates(blks, [unit], max_boundaries=10)
    assert any(c["block"].block_id == "p0128-b0003" for c in cands)

    # Normal adjacent co-signatures at end of a single letter must NOT fire
    single = [
        make_block("p0001-b0001", 1, "dateline", "Bantam, May 1, 1615.", epistolary_transition="starts_new_letter"),
        make_block("p0001-b0002", 1, "body", "We sign below."),
        make_block("p0001-b0003", 1, "signature", "John Jourdain."),
        make_block("p0001-b0004", 1, "signature", "Geo. Ball."),
    ]
    assert _find_boundary_candidates(single, [{"unit_id": "u1", "kind": "letter", "start_block_id": "p0001-b0001", "block_ids": [b.block_id for b in single], "children": []}], max_boundaries=10) == []


def test_a3_15_tight_header_correspondent_fallback() -> None:
    blks = [
        make_block("p0138-b0003", 138, "letter_header", "Sir Henry Middleton to Lawrence Femell.", epistolary_transition="starts_new_letter"),
        make_block("p0138-b0004", 138, "dateline", "Laus Deo Aboard the Darling 13th of May, 1611."),
        make_block("p0138-b0005", 138, "body", "I have received your letters."),
        make_block("p0138-b0006", 138, "signature", "Henry Middleton."),
    ]
    plan = _minimal_plan("epistolary_part", [{"unit_id": "u1", "kind": "letter", "start_block_id": "p0138-b0003", "block_ids": [b.block_id for b in blks]}], blks)
    _, letters = compile_from_structure_plan(blks, book_title="EIC", all_page_numbers=[138], failed_pages=set(), structure_plan=plan)
    assert letters[0].metadata.recipient_display == "Lawrence Femell"
    assert letters[0].metadata.date_iso == "1611-05-13"

    # Must NOT produce false matches on thematic titles, fragments, or blank dashes
    for bad_hdr in (
        "XXIX\nTHE ARYANS COME TO INDIA",
        "I. Overland route to Calcutta.",
        "To John Sterling,\nin reply to a letter from him.",
        "LVII\n———",
    ):
        s, r, _ = parse_header_metadata_lines([bad_hdr])
        assert s is None and r in (None, "John Sterling")


def test_a6_s02_trailing_margin_note_reassigned_to_next_letter() -> None:
    blks = [
        make_block("p0411-b0001", 411, "letter_header", "LETTER CCXXXI", epistolary_transition="starts_new_letter"),
        make_block("p0411-b0002", 411, "body", "My dear Irving, I wrote in haste."),
        make_block("p0411-b0004", 411, "signature", "Charles Dickens.", bbox=[500, 310, 900, 340]),
        make_block("p0411-b0005", 411, "margin_note", "[Æt. 46]", bbox=[80, 380, 220, 410]),
        make_block("p0411-b0006", 411, "letter_header", "TO EDMUND YATES", epistolary_transition="starts_new_letter", bbox=[150, 420, 850, 455]),
        make_block("p0411-b0007", 411, "body", "My dear Yates, come Thursday.", bbox=[100, 470, 900, 520]),
    ]
    plan = _minimal_plan(
        "epistolary_part",
        [
            {"unit_id": "u1", "kind": "letter", "start_block_id": "p0411-b0001", "block_ids": ["p0411-b0001", "p0411-b0002", "p0411-b0004"]},
            {"unit_id": "u2", "kind": "letter", "start_block_id": "p0411-b0006", "block_ids": ["p0411-b0006", "p0411-b0007"]},
        ],
        blks,
    )
    _, letters = compile_from_structure_plan(blks, book_title="19c", all_page_numbers=[411], failed_pages=set(), structure_plan=plan)
    assert letters[0].block_ids == ["p0411-b0001", "p0411-b0002", "p0411-b0004"]
    assert letters[1].block_ids[0] == "p0411-b0005"


def test_a6_s07_trailing_ornamental_break_editorial_attaches_to_prev_letter() -> None:
    p1_blks = [make_block("p0345-b0001", 345, "letter_header", "C.", epistolary_transition="starts_new_letter"), make_block("p0345-b0002", 345, "signature", "Faraday")]
    p2_blks = [make_block("p0345-b0005", 345, "letter_header", "CI.", epistolary_transition="starts_new_letter"), make_block("p0345-b0006", 345, "body", "Next letter.")]
    l1 = compile_collection_ast([make_page(345, p1_blks)], book_id="b1").letters[0]
    l2 = compile_collection_ast([make_page(345, p2_blks)], book_id="b2").letters[0]
    ed_post = [
        make_block("p0345-b0003", 345, "editorial", "The note referred to above is still preserved."),
        make_block("p0345-b0004", 345, "ornamental_break", "* * *"),
    ]
    _attach_framing_side(l1, l2, ed_post)
    assert l1.following_editorial_block_ids == ["p0345-b0003"]
    assert l2.preceding_editorial_block_ids == []


def test_a3_19_epistolary_branch_budget_and_architecture_guard() -> None:
    report = run_architecture_guard(Path("."))
    assert report["ok"] is True, report["violations"]
    assert report["metrics"]["subsystem_branches"]["epistolary"] <= MAX_SUBSYSTEM_BRANCHES["epistolary"]


def test_redteam_ws05_blocker_regressions() -> None:
    # Blocker 1: sanitize_plan_unit_label must not corrupt substring matches inside later tokens (e.g. '1821')
    hdr_18 = make_block("p0018-b0001", 18, "letter_header", "No. 18<fnref>2</fnref>. To Goethe. Weimar, 1821")
    assert sanitize_plan_unit_label("No. 182. To Goethe. Weimar, 1821", [hdr_18]) == "No. 18. To Goethe. Weimar, 1821"
    hdr_18_nop = make_block("p0018-b0002", 18, "letter_header", "No. 18<fnref>2</fnref> To Goethe, 1821")
    assert sanitize_plan_unit_label("No. 182 To Goethe, 1821", [hdr_18_nop]) == "No. 18 To Goethe, 1821"

    # Blocker 2: Old Style/New Style dual dates, pre-1752 Jan-Mar Lady Day dates, false months ('Gen.'/'Mar'/'May'), 'c.'/'ca.'
    for ambiguous_dl in (
        "Rome, September 18 [30], 1863",
        "[December 28, o.s., 1893.]",
        "3 May 1849 (N.S. 15 May)",
        "25th February, 1614",
        "the 7th of March, 1614, in Surratt.",
        "c. 1849",
        "ca. May 1849",
    ):
        assert parse_explicit_date_iso(ambiguous_dl) is None, ambiguous_dl
    assert parse_explicit_date_iso("Gen. Greene's Camp, 1781") == "1781"
    assert parse_explicit_date_iso("Mar Lodge, 1849") == "1849"
    assert parse_explicit_date_iso("Mrs. May, 1849") == "1849"

    # Blocker 3: legitimate long/quoted/nobiliary headers must still parse; rejected s_to_r must not leak dateline
    assert parse_header_metadata_lines(["To Giovan Simone di Lodovico di Buonarrota Simoni, at Florence."])[1] == (
        "Giovan Simone di Lodovico di Buonarrota Simoni, at Florence"
    )
    assert parse_header_metadata_lines(["To the Editor of the “Examiner.”"])[1] == "the Editor of the “Examiner.”"
    assert parse_header_metadata_lines(["To “Master Mahashay.”"])[1] == "“Master Mahashay.”"
    assert parse_header_metadata_lines(["To M. Vedel, Manager of the Comédie Française."])[1] == (
        "M. Vedel, Manager of the Comédie Française"
    )
    assert parse_header_metadata_lines(["Giovanni della Casa to Michelangelo."])[:2] == (
        "Giovanni della Casa",
        "Michelangelo",
    )
    assert parse_header_metadata_lines(["Overland route to Calcutta."]) == (None, None, None)
    assert parse_header_metadata_lines(["Nicholas Downton and others to the East India Company, 20th May, 1614."])[2] == "20th May, 1614."
    assert parse_header_metadata_lines(
        ["V.—VISIT TO THE LOUVRE IN 1814 WITH MRS. SIDDONS.", "<i>Thomas Campbell to Dr. Beattie.</i>"]
    ) == ("Thomas Campbell", "Dr. Beattie", None)
    louvre_blks = [
        make_block("p0244-b0007", 244, "letter_header", "V.—VISIT TO THE LOUVRE IN 1814 WITH MRS. SIDDONS.", epistolary_transition="starts_new_letter"),
        make_block("p0244-b0008", 244, "letter_header", "<i>Thomas Campbell to Dr. Beattie.</i>"),
        make_block("p0244-b0009", 244, "body", "We visited the gallery today."),
    ]
    _, louvre_letters = compile_from_structure_plan(
        louvre_blks,
        book_title="Lit",
        all_page_numbers=[244],
        failed_pages=set(),
        structure_plan=_minimal_plan(
            "epistolary_part",
            [{"unit_id": "u1", "kind": "letter", "start_block_id": "p0244-b0007", "end_block_id": "p0244-b0009", "block_ids": ["p0244-b0007", "p0244-b0008", "p0244-b0009"], "date_raw": "1814"}],
            louvre_blks,
        ),
    )
    assert louvre_letters[0].metadata.dateline_plain == "1814"
    assert parse_explicit_date_iso("No. 12. May 1849") == "1849"
    assert parse_explicit_date_iso("No. 12. June 1849") == "1849-06"

    # Blocker 4: calendared/missing stubs (header+editorial+next headed letter) must not trigger phantom_letter_unit:warning,
    # whereas a torn header followed directly by a body-only fragment MUST still trigger warning.
    from lanterns.validation.validators import epistolary_boundary_anomalies

    stub_blks = [
        make_block("p0213-b0012", 213, "letter_header", "5", epistolary_transition="starts_new_letter"),
        make_block("p0213-b0013", 213, "dateline", "Thomas Keridge from Agimere, 20th September, 1614."),
        make_block("p0213-b0014", 213, "editorial", "[See No. 165.]"),
        make_block("p0213-b0015", 213, "letter_header", "6", epistolary_transition="starts_new_letter"),
        make_block("p0213-b0016", 213, "body", "Full letter body text follows."),
    ]
    stub_ast = compile_collection_ast(
        [make_page(213, stub_blks)],
        book_id="cal-book",
        structure_plan=_minimal_plan(
            "epistolary_part",
            [
                {"unit_id": "u1", "kind": "letter", "start_block_id": "p0213-b0012", "end_block_id": "p0213-b0014", "block_ids": ["p0213-b0012", "p0213-b0013", "p0213-b0014"], "label": "5"},
                {"unit_id": "u2", "kind": "letter", "start_block_id": "p0213-b0015", "end_block_id": "p0213-b0016", "block_ids": ["p0213-b0015", "p0213-b0016"], "label": "6"},
            ],
            stub_blks,
        ),
    )
    assert [f for f in epistolary_boundary_anomalies(stub_ast) if f.code == "phantom_letter_unit" and f.severity == "warning"] == []

    from lanterns.core.models import CollectionAST

    torn_blks = [
        make_block("p0010-b0001", 10, "letter_header", "Letter I", epistolary_transition="starts_new_letter"),
        make_block("p0010-b0002", 10, "body", "Detached body fragment."),
    ]
    t_secs, t_lets = compile_from_structure_plan(
        torn_blks,
        book_title="Torn",
        all_page_numbers=[10],
        failed_pages=set(),
        structure_plan=_minimal_plan(
            "epistolary_part",
            [
                {"unit_id": "u1", "kind": "letter", "start_block_id": "p0010-b0001", "end_block_id": "p0010-b0001", "block_ids": ["p0010-b0001"]},
                {"unit_id": "u2", "kind": "letter", "start_block_id": "p0010-b0002", "end_block_id": "p0010-b0002", "block_ids": ["p0010-b0002"]},
            ],
            torn_blks,
        ),
    )
    torn_ast = CollectionAST(
        book_id="torn-book",
        title="Torn",
        active_run_id="test",
        total_pages=1,
        pages=[make_page(10, torn_blks)],
        sections=t_secs,
        letters=t_lets,
    )
    assert any(f.code == "phantom_letter_unit" and f.severity == "warning" for f in epistolary_boundary_anomalies(torn_ast))
