"""Letter-number continuity (D37): the editor's own numbering checks the boundaries readers see."""

from __future__ import annotations

from lanterns.core.models import (
    BookSection,
    BoundaryAnchor,
    ChildSpan,
    CollectionAST,
    EpistolaryMetadata,
    LetterUnit,
    StructuralUnit,
)
from lanterns.validation.validators import epistolary_boundary_anomalies, letter_label_number
from tests.conftest import make_block, make_page

CODES = {"merged_numbered_letter", "unpublished_numbered_letter"}


def _anc(b) -> BoundaryAnchor:  # noqa: ANN001
    return BoundaryAnchor(page_number=b.page_number, block_id=b.block_id, bbox_y0=100.0, anchor_text_prefix="x")


def _letter(idx: int, blocks: list, label: str | None, children: list | None = None) -> LetterUnit:
    return LetterUnit(
        letter_id=f"letter-{idx:04d}",
        slug=f"letter-{idx:04d}",
        sequence_index=idx,
        section_id="sec-01",
        start_page=blocks[0].page_number,
        end_page=blocks[-1].page_number,
        block_ids=[b.block_id for b in blocks],
        blocks=blocks,
        children=children or [],
        metadata=EpistolaryMetadata(letter_number_label=label),
    )


def _unit(uid: str, kind: str, blocks: list) -> StructuralUnit:
    return StructuralUnit(
        unit_id=uid,
        kind=kind,  # type: ignore[arg-type]
        start_anchor=_anc(blocks[0]),
        end_anchor=_anc(blocks[-1]),
        block_ids=[b.block_id for b in blocks],
    )


def _ast(blocks: list, letters: list[LetterUnit], units: list[StructuralUnit] | None = None) -> CollectionAST:
    pages = sorted({b.page_number for b in blocks})
    sec = BookSection(
        section_id="sec-01",
        kind="epistolary_part",
        title_tagged="Letters",
        title_plain="Letters",
        start_page=pages[0],
        end_page=pages[-1],
        items=[],
        units=units or [],
    )
    return CollectionAST(
        book_id="continuity-test",
        title="Continuity Test",
        active_run_id="exp",
        total_pages=len(pages),
        pages=[make_page(p, [b for b in blocks if b.page_number == p]) for p in pages],
        sections=[sec],
        letters=letters,
        footnotes={},
    )


def _found(ast: CollectionAST) -> list[tuple[str, str | None, int | None]]:
    return [
        (f.code, f.block_id, f.evidence.get("letter_number"))
        for f in epistolary_boundary_anomalies(ast)
        if f.code in CODES and f.severity == "warning"
    ]


def _simple(idx: int, page: int, number: str) -> tuple[list, LetterUnit]:
    h = make_block(f"p{page}-h{idx}", page, "letter_header", number, epistolary_transition="starts_new_letter")
    b = make_block(f"p{page}-b{idx}", page, "body", f"Body of letter {number}.")
    return [h, b], _letter(idx, [h, b], number)


def test_letter_label_number_reads_numerals_but_not_words_initials_or_years() -> None:
    assert letter_label_number("XXIV") == 24
    assert letter_label_number("LETTER CLXXX.") == 180
    assert letter_label_number("LETTER CCCLXXXVIII.") == 388
    assert letter_label_number("92.—Goethe to Zelter.") == 92
    assert letter_label_number("Epistle LV") == 55
    assert letter_label_number("LETTER I.") == 1
    assert letter_label_number("“I Made You what You Are”") is None
    assert letter_label_number("L. Lucceius to Cicero") is None
    assert letter_label_number("1764–1847") is None
    assert letter_label_number(None) is None


def test_heading_whose_letter_body_was_published_headless_is_flagged() -> None:
    b24, l24 = _simple(1, 1, "XXIV")
    h25 = make_block("p2-h", 2, "letter_header", "XXV")
    note = make_block("p2-n", 2, "editorial", "[Editor's headnote.]")
    body25 = make_block("p3-b", 3, "dateline", "Paris, April 15, 1743.")
    text25 = make_block("p3-c", 3, "body", "I had the honour to tell you.")
    b26, l26 = _simple(3, 4, "XXVI")
    ast = _ast(b24 + [h25, note, body25, text25] + b26, [l24, _letter(2, [body25, text25], None), l26])
    assert ("unpublished_numbered_letter", "p2-h", 25) in _found(ast)


def test_heading_followed_by_its_own_headed_letter_or_a_stub_entry_is_not_flagged() -> None:
    b1, l1 = _simple(1, 1, "131")
    stub = make_block("p2-h", 2, "letter_header", "132")
    missing = make_block("p2-m", 2, "editorial", "[Missing.]")
    b3, l3 = _simple(2, 3, "133")
    assert _found(_ast(b1 + [stub, missing] + b3, [l1, l3])) == []


def test_heading_of_a_letter_inside_another_published_letter_is_a_merge() -> None:
    b104, l104 = _simple(1, 1, "LETTER CIV.")
    h105 = make_block("p2-h105", 2, "letter_header", "LETTER CV.", epistolary_transition="starts_new_letter")
    s105 = make_block("p2-s105", 2, "editorial", "Directing him to repair to the Presence.")
    h106 = make_block("p2-h106", 2, "letter_header", "LETTER CVI.", epistolary_transition="starts_new_letter")
    t106 = make_block("p2-t106", 2, "body", "We have received your letter.")
    b107, l107 = _simple(3, 3, "LETTER CVII.")
    merged = _letter(2, [h105, s105, h106, t106], "LETTER CVI.")
    ast = _ast(b104 + [h105, s105, h106, t106] + b107, [l104, merged, l107])
    assert ("merged_numbered_letter", "p2-h105", 105) in _found(ast)


def test_next_letters_heading_left_inside_a_letter_is_flagged_but_enclosures_are_not() -> None:
    h91 = make_block("p1-h", 1, "letter_header", "91.—Goethe to Zelter.", epistolary_transition="starts_new_letter")
    b91 = make_block("p1-b", 1, "body", "Herewith a song.")
    h92 = make_block("p2-h", 2, "letter_header", "92.—Goethe to Zelter.")
    b92 = make_block("p2-b", 2, "body", "Indeed you have had another hard task.")
    late = _ast(
        [h91, b91, h92, b92],
        [_letter(1, [h91, b91, h92], "91.—Goethe to Zelter."), _letter(2, [b92], "92.—Goethe to Zelter.")],
    )
    assert ("merged_numbered_letter", "p2-h", 92) in _found(late)

    enclosure = ChildSpan(
        child_id="c1", kind="enclosure", start_anchor=_anc(h92), end_anchor=_anc(b92), block_ids=["p2-h", "p2-b"]
    )
    enclosed = _ast([h91, b91, h92, b92], [_letter(1, [h91, b91, h92, b92], "91.", children=[enclosure])])
    assert _found(enclosed) == []


def test_numbered_letter_classed_as_excerpt_is_unpublished_but_numbered_documents_are_not() -> None:
    b376, l376 = _simple(1, 1, "LETTER CCCLXXVI.")
    h377 = make_block("p2-h", 2, "letter_header", "LETTER CCCLXXVII.")
    t377 = make_block("p2-t", 2, "body", "Your two letters arrived.")
    b378, l378 = _simple(2, 3, "LETTER CCCLXXVIII.")
    excerpt = _ast(b376 + [h377, t377] + b378, [l376, l378], units=[_unit("u", "letter_excerpt", [h377, t377])])
    assert ("unpublished_numbered_letter", "p2-h", 377) in _found(excerpt)
    document = _ast(b376 + [h377, t377] + b378, [l376, l378], units=[_unit("u", "document", [h377, t377])])
    assert _found(document) == []
