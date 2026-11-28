"""Test-first Wave 2B Empirical Failure Ledger regression suite (L1, L2, L4, L8)."""

from __future__ import annotations

from pathlib import Path

from lanterns.core.models import TableCell
from lanterns.core.tags import build_page_legacy_sup_map
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.extraction.normalize import reconcile_dual_stream_footnotes
from lanterns.renderers.render_book_web import render_book_web
from lanterns.renderers.render_markdown_tei import render_tei_edition
from lanterns.validation.validators import run_ast_validators
from tests.conftest import make_block, make_page


def test_l1_multiline_table_cells_and_tei_list_preserve_line_breaks(tmp_path: Path) -> None:
    """L1: Multi-line table cells and `line_breaks_preserved=True` list items emit `<br />` in HTML and `<lb/>` in TEI."""
    p62 = make_page(
        62,
        [
            make_block(
                "p0062-b0003",
                62,
                "table_row",
                "163 | Event one.\nEvent two.\nEvent three.",
                cells=[
                    TableCell(text="163"),
                    TableCell(text="Event one.\nEvent two.\nEvent three."),
                ],
            ),
            make_block(
                "p0062-b0004",
                62,
                "list_item",
                "R = Codex Riccardianus\nB = Codex Ashburnhamensis",
                line_breaks_preserved=True,
            ),
        ],
    )
    ast = compile_collection_ast([p62], book_id="l1-multiline", title="L1 Multiline")
    out_dir = tmp_path / "l1_out"
    render_book_web(ast, out_dir)
    render_tei_edition(ast, out_dir)

    sec_html = (out_dir / "web" / "sections" / "sec-01.html").read_text(encoding="utf-8")
    tei_xml = (out_dir / "tei" / "l1-multiline.tei.xml").read_text(encoding="utf-8")

    assert "Event one.<br />" in sec_html
    assert "Event two.<br />" in sec_html
    assert "Event one.<lb/>Event two.<lb/>Event three." in tei_xml
    assert "R = Codex Riccardianus<lb/>B = Codex Ashburnhamensis" in tei_xml


def test_l2_alphabetic_fnref_book_suppresses_unattested_legacy_sup_callouts(tmp_path: Path) -> None:
    """L2: Books using alphabetic `<fnref>a</fnref>` suppress unattested `<sup>1</sup>` siglum exponents."""
    p1 = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "body", "Pliny wrote to Trajan.<fnref>a</fnref>"),
            make_block("p0001-b0002", 1, "footnote", "See Book X.", note_label="a"),
        ],
    )
    p2 = make_page(
        2,
        [
            make_block(
                "p0002-b0001",
                2,
                "list_item",
                "K<sup>1</sup> = First hand.\nK<sup>2</sup> = Second hand.",
                line_breaks_preserved=True,
            )
        ],
    )
    sup_map = build_page_legacy_sup_map([p1, p2])
    assert sup_map[1] is False
    assert sup_map[2] is False

    ast = compile_collection_ast([p1, p2], book_id="l2-alpha-fnref", title="L2 Alpha Fnref")
    assert not [f for f in ast.findings if f.code == "unmatched_callout"]

    out_dir = tmp_path / "l2_out"
    render_book_web(ast, out_dir)
    sec_html = (out_dir / "web" / "sections" / "sec-01.html").read_text(encoding="utf-8")
    assert "K<sup>1</sup>" in sec_html
    assert "fnref-p0002" not in sec_html


def test_l8_reconcile_dual_stream_preserves_trailing_editorial_blocks() -> None:
    """L8: `_reconcile_same_page_footnote_tail` must not overwrite explicit `editorial` blocks trailing a footnote."""
    p217 = make_page(
        217,
        [
            make_block("p0217-b0005", 217, "body", "Open sentence continuing across spread", continues_to_next=True),
            make_block("p0217-b0006", 217, "footnote", "Marius.", note_label="1"),
            make_block("p0217-b0008", 217, "editorial", "Seven lines are lost from datum."),
            make_block("p0217-b0009", 217, "editorial", "From here to the end of p. 262 are thirteen lines."),
        ],
    )
    reconciled = reconcile_dual_stream_footnotes([p217])
    assert reconciled[0].blocks[2].type == "editorial"
    assert reconciled[0].blocks[3].type == "editorial"


def test_l4_running_header_with_fnref_emits_warning() -> None:
    """L4: A `running_header` containing `<fnref>` is an always-true structural anomaly and must emit a warning."""
    p311 = make_page(
        311,
        [
            make_block("p0311-b0001", 311, "running_header", "THE APOCRYPHAL LETTERS<fnref>1</fnref>"),
            make_block("p0311-b0002", 311, "body", "Text of the section."),
            make_block("p0311-b0003", 311, "footnote", "Editorial introduction to the spurious letters.", note_label="1"),
        ],
    )
    ast = compile_collection_ast([p311], book_id="l4-rh-fnref", title="L4 Running Header Fnref")
    findings = run_ast_validators(ast)
    assert any(f.code == "running_header_with_fnref" and f.severity == "warning" for f in findings)
