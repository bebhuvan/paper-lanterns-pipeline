"""Letter-number continuity (D37): severed numbered headers and numbered letters merged into their predecessor."""

from __future__ import annotations

from lanterns.core.models import BookSection, BoundaryAnchor, ChildSpan, CollectionAST, StructuralUnit
from lanterns.validation.validators import epistolary_boundary_anomalies, letter_label_number
from tests.conftest import make_block, make_page


def _anc(bid: str, page: int) -> BoundaryAnchor:
    return BoundaryAnchor(page_number=page, block_id=bid, bbox_y0=100.0, anchor_text_prefix="x")


def _unit(uid: str, kind: str, blocks: list, label: str | None = None, children: list | None = None) -> StructuralUnit:
    return StructuralUnit(
        unit_id=uid,
        kind=kind,  # type: ignore[arg-type]
        start_anchor=_anc(blocks[0].block_id, blocks[0].page_number),
        end_anchor=_anc(blocks[-1].block_id, blocks[-1].page_number),
        block_ids=[b.block_id for b in blocks],
        label=label,
        children=children or [],
    )


def _ast(blocks: list, units: list[StructuralUnit]) -> CollectionAST:
    pages = sorted({b.page_number for b in blocks})
    sec = BookSection(
        section_id="sec-01",
        kind="epistolary_part",
        title_tagged="Letters",
        title_plain="Letters",
        start_page=pages[0],
        end_page=pages[-1],
        items=[],
        units=units,
    )
    return CollectionAST(
        book_id="continuity-test",
        title="Continuity Test",
        active_run_id="exp",
        total_pages=len(pages),
        pages=[make_page(p, [b for b in blocks if b.page_number == p]) for p in pages],
        sections=[sec],
        letters=[],
        footnotes={},
    )


def _numbered(ast: CollectionAST) -> list[tuple[str, str | None]]:
    """Only findings raised from the editor's letter numbering (they carry `letter_number` evidence)."""
    return [(f.code, f.block_id) for f in epistolary_boundary_anomalies(ast) if "letter_number" in f.evidence]


def test_letter_label_number_reads_roman_and_arabic_but_not_initials_or_years() -> None:
    assert letter_label_number("XXIV") == 24
    assert letter_label_number("LETTER CLXXX.") == 180
    assert letter_label_number("92.—Goethe to Zelter.") == 92
    assert letter_label_number("Epistle LV") == 55
    assert letter_label_number("I.") == 1
    assert letter_label_number("L. Lucceius to Cicero") is None
    assert letter_label_number("1764–1847") is None
    assert letter_label_number(None) is None


def test_numbered_header_stranded_in_bridge_before_an_unnumbered_letter_is_flagged() -> None:
    l24 = make_block("p1-b1", 1, "letter_header", "XXIV", epistolary_transition="starts_new_letter")
    l24b = make_block("p1-b2", 1, "body", "Body of letter twenty-four.")
    h25 = make_block("p2-b1", 2, "letter_header", "XXV")
    h25t = make_block("p2-b2", 2, "letter_header", "To M. de Vauvenargues")
    ed = make_block("p2-b3", 2, "editorial", "[Editor's headnote.]")
    plate = make_block("p3-b1", 3, "illustration", "")
    body = make_block("p4-b1", 4, "body", "I had the honour to tell you yesterday.")
    blocks = [l24, l24b, h25, h25t, ed, plate, body]
    ast = _ast(
        blocks,
        [
            _unit("u1", "letter", [l24, l24b], "XXIV"),
            _unit("u2", "editorial_bridge", [h25, h25t, ed], "XXV"),
            _unit("u3", "apparatus", [plate]),
            _unit("u4", "letter", [body]),
        ],
    )
    assert ("severed_letter_header_in_bridge", "p2-b1") in _numbered(ast)


def test_numbered_documents_and_initials_are_not_severed_headers() -> None:
    l14 = make_block("p1-b1", 1, "letter_header", "14", epistolary_transition="starts_new_letter")
    l14b = make_block("p1-b2", 1, "body", "Letter fourteen.")
    d15 = make_block("p2-b1", 2, "letter_header", "15")
    d15b = make_block("p2-b2", 2, "editorial", "(This document is missing.)")
    initial = make_block("p3-b1", 3, "letter_header", "O. Writer to the Company")
    body = make_block("p4-b1", 4, "body", "An unnumbered letter.")
    blocks = [l14, l14b, d15, d15b, initial, body]
    ast = _ast(
        blocks,
        [
            _unit("u1", "letter", [l14, l14b], "14"),
            _unit("u2", "document", [d15, d15b], "15"),
            _unit("u3", "editorial_bridge", [initial], "O. Writer to the Company"),
            _unit("u4", "letter", [body]),
        ],
    )
    assert _numbered(ast) == []


def test_next_numbered_letter_header_inside_a_letter_is_a_merge_unless_enclosed() -> None:
    h91 = make_block("p1-b1", 1, "letter_header", "91.—Goethe to Zelter.", epistolary_transition="starts_new_letter")
    b91 = make_block("p1-b2", 1, "body", "Herewith a song.")
    h92 = make_block("p2-b1", 2, "letter_header", "92.—Goethe to Zelter.")
    b92 = make_block("p2-b2", 2, "body", "Indeed you have had another hard task.")
    merged = _ast([h91, b91, h92, b92], [_unit("u1", "letter", [h91, b91, h92, b92], "91.—Goethe to Zelter.")])
    assert ("merged_numbered_letter", "p2-b1") in _numbered(merged)

    enclosure = ChildSpan(
        child_id="c1",
        kind="enclosure",
        start_anchor=_anc("p2-b1", 2),
        end_anchor=_anc("p2-b2", 2),
        block_ids=["p2-b1", "p2-b2"],
    )
    enclosed = _ast(
        [h91, b91, h92, b92],
        [_unit("u1", "letter", [h91, b91, h92, b92], "91.—Goethe to Zelter.", children=[enclosure])],
    )
    assert _numbered(enclosed) == []


def test_next_heading_left_at_the_end_of_the_previous_letter_is_flagged() -> None:
    h91 = make_block("p1-b1", 1, "letter_header", "91.—Goethe to Zelter.", epistolary_transition="starts_new_letter")
    b91 = make_block("p1-b2", 1, "body", "Herewith a song.")
    h92 = make_block("p2-b1", 2, "letter_header", "92.—Goethe to Zelter.")
    b92 = make_block("p2-b2", 2, "body", "Indeed you have had another hard task.")
    ast = _ast(
        [h91, b91, h92, b92],
        [_unit("u1", "letter", [h91, b91, h92], "91.—Goethe to Zelter."), _unit("u2", "letter", [b92], "92.—Goethe to Zelter.")],
    )
    findings = [f for f in epistolary_boundary_anomalies(ast) if "letter_number" in f.evidence]
    assert [(f.code, f.block_id) for f in findings] == [("merged_numbered_letter", "p2-b1")]
    assert findings[0].evidence["next_number_has_unit"] is True
