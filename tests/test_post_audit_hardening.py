"""Regression tests for post-audit Tagore (1921) & Nehru (1929) generalizable pipeline fixes."""

from __future__ import annotations

from collections import Counter

from lanterns.core.models import (
    BlockIR,
    BookSection,
    CollectionAST,
    EpistolaryMetadata,
    LetterUnit,
    PageIR,
    SectionItem,
)
from lanterns.core.tags import strip_redundant_leading_label
from lanterns.epistolary.metadata import extract_epistolary_metadata
from lanterns.epistolary.structure_compile import compile_from_structure_plan
from lanterns.extraction.line_wraps import (
    dedup_or_join_cross_page_tagged,
    resolve_page_ir_line_wraps,
)
from lanterns.extraction.normalize import normalize_wire_to_page_ir, repair_pages_for_compile
from lanterns.renderers.render_hugo import (
    HugoEditionMeta,
    build_book_front_matter,
    build_letter_front_matter,
)
from lanterns.renderers.render_letters import _letter_header_label
from lanterns.validation.compiled_gate import _LEAKED_PLACEHOLDER_RE
from lanterns.validation.validators import control_char_or_mojibake


def _blk(
    bid: str,
    btype: str,
    text: str,
    *,
    page: int = 1,
    folio: str | None = "1",
    cont_prev: bool = False,
    cont_next: bool = False,
    lb: bool = False,
) -> BlockIR:
    return BlockIR(
        block_id=bid,
        page_number=page,
        reading_order=0,
        printed_folio=folio,
        type=btype,  # type: ignore[arg-type]
        bbox=[100, 100, 900, 200],
        tagged_text=text,
        plain_text=text,
        line_breaks_preserved=lb,
        continues_from_prev=cont_prev,
        continues_to_next=cont_next,
    )


def test_literal_escaped_newline_normalized_and_gated() -> None:
    wire = {
        "printed_folio": "66",
        "blocks": [
            {"type": "dateline", "bbox": [500, 100, 900, 160], "text": "<sc>Bolpur</sc>,\\n\n<i>16th Jaistha 1892.</i>"},
            {"type": "body", "bbox": [100, 200, 900, 400], "text": "human habita-\\n tion and shoes\\n and umbrellas."},
        ],
    }
    page = normalize_wire_to_page_ir(wire, page_number=78)
    assert "\\n" not in page.blocks[0].tagged_text
    assert "\\n" not in page.blocks[1].tagged_text
    assert page.blocks[0].tagged_text == "<sc>Bolpur</sc>,\n<i>16th Jaistha 1892.</i>"

    wrapped_pages, _ = resolve_page_ir_line_wraps([page])
    assert "habitation and shoes and umbrellas." in wrapped_pages[0].blocks[1].plain_text

    # Existing stored IR with literal \n is also repaired at compile time
    stored = PageIR(
        page_number=78,
        printed_folio="66",
        blocks=[_blk("p0078-b0001", "body", "habita-\\n tion", page=78, folio="66")],
    )
    repaired = repair_pages_for_compile([stored])
    assert "\\n" not in repaired[0].blocks[0].tagged_text
    assert "\n" in repaired[0].blocks[0].tagged_text

    # Validator gates literal \n as a blocker
    bad_ast = CollectionAST(
        book_id="test",
        collection="test",
        title="Test",
        author_or_editor="Author",
        year=1921,
        active_run_id="test-run",
        total_pages=1,
        pages=[stored],
    )
    findings = control_char_or_mojibake(bad_ast)
    assert any(f.code == "control_char_or_mojibake" and f.severity == "blocker" for f in findings)
    assert _LEAKED_PLACEHOLDER_RE.search("<p>shoes\\n and umbrellas</p>") is not None


def test_strip_redundant_bare_leading_footnote_label() -> None:
    assert strip_redundant_leading_label("1 Book of poems by Kalidas.", "1") == "Book of poems by Kalidas."
    assert strip_redundant_leading_label("1. Bernier.", "1") == "Bernier."
    assert strip_redundant_leading_label("2) Second note.", "2") == "Second note."
    assert strip_redundant_leading_label("1892 was a wet year.", "1") == "1892 was a wet year."
    assert strip_redundant_leading_label("* Bapu made envelopes.", "*") == "Bapu made envelopes."


def test_structure_plan_empty_correspondents_does_not_split_topical_to_header() -> None:
    blks = [
        _blk("p0153-b0001", "ornamental_break", "", page=153, folio="112"),
        _blk("p0153-b0002", "letter_header", "XXIX\nTHE ARYANS COME TO INDIA", page=153, folio="112", lb=True),
        _blk("p0153-b0003", "body", "So far we have discussed very old times.", page=153, folio="112"),
    ]
    plan = {
        "sections": [
            {
                "kind": "epistolary_part",
                "title_plain": "Letters",
                "start_block_id": "p0153-b0001",
                "units": [
                    {
                        "kind": "letter",
                        "start_block_id": "p0153-b0001",
                        "label": "XXIX THE ARYANS COME TO INDIA",
                        "senders": [],
                        "recipients": [],
                    }
                ],
            }
        ]
    }
    _, letters = compile_from_structure_plan(
        blks, book_title="Letters", all_page_numbers=[153], failed_pages=set(), structure_plan=plan
    )
    assert len(letters) == 1
    assert letters[0].metadata.sender_display is None
    assert letters[0].metadata.recipient_display is None
    assert "the-aryans-come" not in letters[0].slug


def test_leading_heading_populates_header_tagged_and_formats_cleanly() -> None:
    blks = [
        _blk("p0035-b0001", "ornamental_break", "", page=35, folio="19"),
        _blk("p0035-b0002", "heading", "V\nTHE ANIMALS APPEAR", page=35, folio="19", lb=True),
        _blk("p0035-b0003", "body", "We have seen that the first signs of life...", page=35, folio="19"),
    ]
    meta = extract_epistolary_metadata(blks)
    assert meta.header_tagged == "V\nTHE ANIMALS APPEAR"

    lu = LetterUnit(
        letter_id="letter-0005",
        slug="letter-0005",
        sequence_index=5,
        section_id="sec-01",
        start_page=35,
        end_page=35,
        start_folio="19",
        end_folio="19",
        block_ids=[b.block_id for b in blks],
        blocks=blks,
        metadata=meta,
    )
    assert _letter_header_label(lu) == "V · THE ANIMALS APPEAR"

    # Multi-line wrapped title joins wrapped lines with space, numeral line with " · "
    lu_wrapped = lu.model_copy(
        update={
            "metadata": EpistolaryMetadata(
                header_tagged="XIV\nTHE CHANGES BROUGHT ABOUT BY\nAGRICULTURE"
            )
        }
    )
    assert _letter_header_label(lu_wrapped) == "XIV · THE CHANGES BROUGHT ABOUT BY AGRICULTURE"


def test_leading_cross_page_unnumbered_plate_split_into_apparatus_unit() -> None:
    blks = [
        _blk("p0070-b0001", "illustration", "", page=70, folio=None),
        _blk("p0070-b0002", "caption", "An extinct Reptile—the Iguanodon", page=70, folio=None),
        _blk("p0072-b0001", "ornamental_break", "", page=72, folio="55"),
        _blk("p0072-b0002", "letter_header", "XI\nWHAT IS CIVILIZATION?", page=72, folio="55", lb=True),
        _blk("p0072-b0003", "body", "I am going to tell you something.", page=72, folio="55"),
    ]
    plan = {
        "sections": [
            {
                "kind": "epistolary_part",
                "title_plain": "Letters",
                "start_block_id": "p0070-b0001",
                "units": [
                    {
                        "kind": "letter",
                        "start_block_id": "p0070-b0001",
                        "label": "XI WHAT IS CIVILIZATION?",
                        "senders": [],
                        "recipients": [],
                    }
                ],
            }
        ]
    }
    sections, letters = compile_from_structure_plan(
        blks, book_title="Letters", all_page_numbers=[70, 72], failed_pages=set(), structure_plan=plan
    )
    assert len(letters) == 1
    assert letters[0].start_page == 72
    assert letters[0].start_folio == "55"
    assert letters[0].block_ids == ["p0072-b0001", "p0072-b0002", "p0072-b0003"]
    # 100% block conservation: plate becomes preceding apparatus unit
    assert len(sections[0].units) == 2
    assert sections[0].units[0].kind == "apparatus"
    assert sections[0].units[0].block_ids == ["p0070-b0001", "p0070-b0002"]
    assert sections[0].units[1].kind == "letter"


def test_line_wraps_cross_page_punct_allcaps_and_compound_wrap() -> None:
    # Cross-page trailing comma travels with joined word (no stray space before comma)
    left, right = dedup_or_join_cross_page_tagged(
        "Coming through these <i>beels</i> to Kali-",
        "gram, an idea took shape.",
        Counter(),
        Counter(),
    )
    assert left == "Coming through these <i>beels</i> to Kaligram,"
    assert right == "an idea took shape."

    # Compound-adjacent soft wraps and ALL-CAPS line-end wraps join cleanly
    page = PageIR(
        page_number=1,
        printed_folio="1",
        blocks=[
            _blk(
                "p0001-b0001",
                "body",
                "sundry pack-\ning-cases, world-renuncia-\ntion, over-enthusi-\nastic, gold-em-\nbroidered, "
                "tied-up, hubble-bubble, rice-fields.",
                page=1,
                folio="1",
            ),
            _blk(
                "p0001-b0002",
                "list_item",
                "<sc>ABANIN</sc>-\n<sc>DRANATH TAGORE</sc> and MAHAR-\nSHI DEVENDRANATH",
                page=1,
                folio="1",
            ),
        ],
    )
    resolved, _ = resolve_page_ir_line_wraps([page])
    body_txt = resolved[0].blocks[0].plain_text
    assert "packing-cases" in body_txt
    assert "world-renunciation" in body_txt
    assert "over-enthusiastic" in body_txt
    assert "gold-embroidered" in body_txt
    assert "tied-up" in body_txt
    assert "hubble-bubble" in body_txt
    assert "rice-fields" in body_txt
    list_txt = resolved[0].blocks[1].plain_text
    assert "ABANINDRANATH TAGORE" in list_txt
    assert "MAHARSHI DEVENDRANATH" in list_txt


def test_hugo_pages_includes_continuation_pages_and_title_page_prefers_heading_imprint() -> None:
    p6 = PageIR(
        page_number=6,
        printed_folio=None,
        blocks=[
            _blk("p0006-b0001", "illustration", "", page=6, folio=None),
            _blk("p0006-b0002", "imprint", "MACMILLAN AND CO.", page=6, folio=None),
        ],
    )
    p7 = PageIR(
        page_number=7,
        printed_folio=None,
        blocks=[
            _blk("p0007-b0001", "heading", "GLIMPSES OF BENGAL", page=7, folio=None),
            _blk("p0007-b0002", "imprint", "MACMILLAN AND CO., LIMITED", page=7, folio=None),
        ],
    )
    b14 = _blk("p0014-b0001", "body", "First paragraph.", page=14, folio="1", cont_next=True)
    b15 = _blk("p0015-b0001", "body", "continued on page 15", page=15, folio="2", cont_prev=True, cont_next=True)
    b16 = _blk("p0016-b0001", "body", "continued on page 16", page=16, folio="3", cont_prev=True, cont_next=True)
    b17 = _blk("p0017-b0001", "body", "ends on page 17.", page=17, folio="4", cont_prev=True)

    lu = LetterUnit(
        letter_id="letter-0001",
        slug="letter-0001",
        sequence_index=1,
        section_id="sec-02",
        start_page=14,
        end_page=17,
        start_folio="1",
        end_folio="4",
        block_ids=[b.block_id for b in (b14, b15, b16, b17)],
        blocks=[b14, b15, b16, b17],
        metadata=EpistolaryMetadata(header_tagged="I\nTHE BOOK OF NATURE"),
    )
    ast = CollectionAST(
        book_id="test-book",
        collection="test",
        title="Test Book",
        author_or_editor="Author",
        year=1921,
        active_run_id="test-run",
        total_pages=17,
        pages=[
            p6,
            p7,
            PageIR(page_number=14, printed_folio="1", blocks=[b14]),
            PageIR(page_number=15, printed_folio="2", blocks=[b15]),
            PageIR(page_number=16, printed_folio="3", blocks=[b16]),
            PageIR(page_number=17, printed_folio="4", blocks=[b17]),
        ],
        sections=[
            BookSection(
                section_id="sec-01",
                kind="frontmatter",
                title_tagged="Front",
                title_plain="Front",
                start_page=6,
                end_page=7,
                items=[SectionItem(kind="blocks", blocks=[*p6.blocks, *p7.blocks])],
            ),
            BookSection(
                section_id="sec-02",
                kind="epistolary_part",
                title_tagged="Letters",
                title_plain="Letters",
                start_page=14,
                end_page=17,
                items=[SectionItem(kind="letter", letter_id="letter-0001", blocks=lu.blocks)],
            ),
        ],
        letters=[lu],
    )
    book_fm = build_book_front_matter(ast, HugoEditionMeta())
    assert book_fm["title_page"] == {"page": 7, "leaf": 6}

    ltr_fm = build_letter_front_matter(lu, ast, HugoEditionMeta())
    assert [p["page"] for p in ltr_fm["pages"]] == [14, 15, 16, 17]


def test_structure_compile_preserves_full_printed_dateline_over_date_raw() -> None:
    blks = [
        _blk("p0013-b0002", "dateline", "<sc>Bandora, by the Sea,</sc>\n<i>October 1885.</i>", page=13, folio="1", lb=True),
        _blk("p0013-b0003", "body", "The unsheltered sea heaves.", page=13, folio="1"),
    ]
    plan = {
        "sections": [
            {
                "kind": "epistolary_part",
                "title_plain": "Letters",
                "start_block_id": "p0013-b0002",
                "units": [
                    {
                        "kind": "letter",
                        "start_block_id": "p0013-b0002",
                        "place": "Bandora, by the Sea",
                        "date_raw": "October 1885",
                        "date_iso": "1885-10",
                        "senders": [],
                        "recipients": [],
                    }
                ],
            }
        ]
    }
    _, letters = compile_from_structure_plan(
        blks, book_title="Letters", all_page_numbers=[13], failed_pages=set(), structure_plan=plan
    )
    assert letters[0].metadata.dateline_plain == "Bandora, by the Sea, October 1885."


def test_hugo_plate_prefers_centered_caption_over_artist_credits() -> None:
    p8_blocks = [
        _blk("p0008-b0001", "illustration", "", page=8),
        _blk("p0008-b0002", "caption", "<i>E. Miersch, pinx.</i>", page=8).model_copy(update={"alignment": "left"}),
        _blk("p0008-b0003", "caption", "<i>Bruckmann, photo.</i>", page=8).model_copy(update={"alignment": "right"}),
        _blk("p0008-b0004", "caption", "<i>Johannes Brahms</i>", page=8).model_copy(update={"alignment": "center"}),
    ]
    lu_blocks = [
        _blk("p0010-b0001", "letter_header", "1.", page=10, folio="1"),
        _blk("p0010-b0002", "body", "Hello.", page=10, folio="1"),
    ]
    lu = LetterUnit(
        letter_id="letter-0001",
        sequence_index=1,
        section_id="sec-02",
        slug="1-test",
        start_page=10,
        end_page=10,
        blocks=lu_blocks,
        metadata=EpistolaryMetadata(header_tagged="1."),
        block_ids=[b.block_id for b in lu_blocks],
    )
    ast = CollectionAST(
        book_id="frontispiece-cap",
        collection="test",
        title="Frontispiece Cap",
        author_or_editor="Author",
        year=1909,
        active_run_id="test-run",
        total_pages=10,
        pages=[PageIR(page_number=8, blocks=p8_blocks), PageIR(page_number=10, printed_folio="1", blocks=lu.blocks)],
        sections=[
            BookSection(
                section_id="sec-01",
                kind="frontmatter",
                title_tagged="Frontmatter",
                title_plain="Frontmatter",
                start_page=8,
                end_page=8,
                items=[SectionItem(kind="blocks", blocks=p8_blocks)],
            ),
            BookSection(
                section_id="sec-02",
                kind="epistolary_part",
                title_tagged="Letters",
                title_plain="Letters",
                start_page=10,
                end_page=10,
                items=[SectionItem(kind="letter", letter_id="letter-0001", blocks=lu.blocks)],
            ),
        ],
        letters=[lu],
    )
    fm = build_book_front_matter(ast, HugoEditionMeta())
    assert fm["frontispiece"] == {"page": 8, "leaf": 7, "caption": "Johannes Brahms"}

    ast.pages[0].blocks = [
        _blk("p0008-b0001", "illustration", "", page=8),
        _blk("p0008-b0002", "caption", "First Credit.", page=8).model_copy(update={"alignment": "left"}),
    ]
    assert build_book_front_matter(ast, HugoEditionMeta())["frontispiece"]["caption"] == "First Credit."
