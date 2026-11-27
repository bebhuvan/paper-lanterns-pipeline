"""Test-first regressions for Classical Wave 1 & shelf empirical audit findings (F1–F5, F8–F9, F13–F14, CSS/MD/WCAG)."""

from __future__ import annotations

from pathlib import Path

from lanterns.core.display_text import is_valid_calendar_date_iso
from lanterns.core.models import (
    BookSection,
    CollectionAST,
    EpistolaryMetadata,
    FootnoteItem,
    LetterUnit,
    SectionItem,
    StructuralUnit,
    TableCell,
    make_boundary_anchor,
)
from lanterns.epistolary.structure_compile import _apply_override_directives
from lanterns.renderers import render_complete_edition
from lanterns.renderers.html_utils import (
    EDITORIAL_EPUB_CSS,
    EDITORIAL_SHARED_CSS,
    render_footnotes_apparatus_html,
    render_inline_html,
    render_single_block_html,
)
from lanterns.renderers.markdown_utils import md_render_block_lines, md_render_table_group
from lanterns.renderers.render_hugo import format_letter_date
from lanterns.validation.compiled_gate import validate_compiled_edition
from lanterns.validation.validators import run_ast_validators
from tests.conftest import make_block, make_page


def test_css_indent_headers_and_eink_contrast() -> None:
    for css in (EDITORIAL_SHARED_CSS, EDITORIAL_EPUB_CSS):
        assert ".block-body.align-indented" in css
        assert ".block-editorial.align-indented" in css
        assert "padding-left: 0;" in css
        assert ".letter-unit .block-letter-header" in css
        assert ".block-letter-header + .block-letter-header" in css
        assert "border-top: none;" in css
    for weak in ("0.28)", "0.3)", "0.32)", "0.35)"):
        assert weak not in EDITORIAL_EPUB_CSS


def test_render_inline_html_no_newline_after_br_for_verse() -> None:
    verse_blk = make_block("p0001-b0001", 1, "verse", "Line 1\nLine 2", line_breaks_preserved=True)
    verse_html = render_single_block_html(
        verse_blk,
        fn_by_block={},
        available_footnotes={},
        ref_registry={},
        seen_page_ids=set(),
        folio_to_page={},
    )
    assert "Line 1<br />Line 2" in verse_html
    assert "<br />\n" not in verse_html
    assert render_inline_html("Line 1\nLine 2", preserve_line_breaks=True) == "Line 1<br />\nLine 2"


def test_footnote_backlink_aria_labels_use_note_label() -> None:
    fn1 = FootnoteItem(
        footnote_id="fn-p0001-1",
        label="1",
        origin_page=1,
        block_ids=["p0001-b0010"],
        tagged_text="First note.",
        plain_text="First note.",
        referenced_in_block_ids=["p0001-b0001"],
    )
    fn2 = FootnoteItem(
        footnote_id="fn-p0001-2",
        label="2",
        origin_page=1,
        block_ids=["p0001-b0011"],
        tagged_text="Second note.",
        plain_text="Second note.",
        referenced_in_block_ids=["p0001-b0001", "p0001-b0002"],
    )
    fn_star = FootnoteItem(
        footnote_id="fn-p0001-star",
        label="*",
        origin_page=1,
        block_ids=["p0001-b0012"],
        tagged_text="Star note.",
        plain_text="Star note.",
        referenced_in_block_ids=["p0001-b0003"],
    )
    html_out = render_footnotes_apparatus_html(
        ["fn-p0001-1", "fn-p0001-2", "fn-p0001-star"],
        {"fn-p0001-1": fn1, "fn-p0001-2": fn2, "fn-p0001-star": fn_star},
        ref_registry={
            "fn-p0001-1": ["fnref-p0001-1"],
            "fn-p0001-2": ["fnref-p0001-2", "fnref-p0001-2b"],
            "fn-p0001-star": ["fnref-p0001-star"],
        },
        epub=True,
    )
    assert 'aria-label="Return to note 1"' in html_out
    assert 'aria-label="Return to note 2, citation 1"' in html_out
    assert 'aria-label="Return to note 2, citation 2"' in html_out
    assert 'aria-label="Return to note *"' in html_out
    assert 'aria-label="Return to citation 1"' not in html_out


def test_markdown_tables_and_cascading_valediction() -> None:
    # Repeated header row on multi-page table is deduplicated in Markdown
    hdr_cells = [TableCell(text="Collection"), TableCell(text="Number")]
    rows = [
        make_block("p0001-b0001", 1, "table_row", "Collection | Number", table_role="header", cells=hdr_cells),
        make_block("p0001-b0002", 1, "table_row", "Fam. II | 182", table_role="data", cells=[TableCell(text="Fam. II"), TableCell(text="182")]),
        make_block("p0002-b0001", 2, "table_row", "Collection | Number", table_role="header", cells=hdr_cells),
        make_block("p0002-b0002", 2, "table_row", "Att. V | 183", table_role="data", cells=[TableCell(text="Att. V"), TableCell(text="183")]),
    ]
    md_lines, next_i = md_render_table_group(rows, 0, {})
    assert next_i == 4
    joined = "\n".join(md_lines)
    assert joined.count("| Collection | Number |") == 1
    assert "| Fam. II | 182 |" in joined
    assert "| Att. V | 183 |" in joined

    # Lonely header-only table renders as bold text rather than empty table
    solo_hdr = [make_block("p0003-b0001", 3, "table_row", "PAGE", table_role="header", cells=[TableCell(text="PAGE")])]
    solo_lines, _ = md_render_table_group(solo_hdr, 0, {})
    assert solo_lines == ["**PAGE**", ""]

    # Cascading valediction preserves stepped indentation in Markdown
    casc = make_block(
        "p0004-b0001",
        4,
        "valediction",
        "I have the honour to be,\nMy Lord,\nYour obedient servant,",
        alignment="cascading",
        line_breaks_preserved=True,
    )
    md_unit = "\n".join(md_render_block_lines([casc], {}))
    assert "\u00a0\u00a0\u00a0\u00a0My Lord," in md_unit
    assert "\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0\u00a0Your obedient servant," in md_unit


def test_bc_negative_iso_dates_and_hugo_formatting() -> None:
    assert is_valid_calendar_date_iso("-0050")
    assert is_valid_calendar_date_iso("-0050-05")
    assert is_valid_calendar_date_iso("-0050-05-10")
    assert is_valid_calendar_date_iso("-0004-02-29")
    assert not is_valid_calendar_date_iso("0000")
    assert not is_valid_calendar_date_iso("-0000")
    assert not is_valid_calendar_date_iso("-0050-13-01")
    assert not is_valid_calendar_date_iso("-0050-02-30")

    assert format_letter_date("-0050") == {"iso": "-0050", "display": "51 B.C.", "short": "51 B.C."}
    assert format_letter_date("-0050-05") == {"iso": "-0050-05", "display": "May 51 B.C.", "short": "V · 51 B.C."}
    assert format_letter_date("-0050-05-10") == {
        "iso": "-0050-05-10",
        "display": "10 May 51 B.C.",
        "short": "10 · V · 51 B.C.",
    }


def test_explicit_null_structure_override_clears_base_field() -> None:
    unit_specs = [{"start_idx": 0, "kind": "letter", "date_iso": "-0050-05-10", "place": "Minturnæ", "label": "CLXXXIII"}]
    sec_idx = {"p0001-b0001": 0}
    cleared = _apply_override_directives(
        unit_specs,
        sec_idx,
        set(),
        {"p0001-b0001": {"kind": "letter", "date_iso": None}},
    )
    assert len(cleared) == 1
    assert cleared[0]["date_iso"] is None
    assert cleared[0]["place"] == "Minturnæ"

    inherited = _apply_override_directives(
        unit_specs,
        sec_idx,
        set(),
        {"p0001-b0001": {"kind": "letter"}},
    )
    assert inherited[0]["date_iso"] == "-0050-05-10"


def test_wave1_empirical_validators_and_compiled_gate_cyrillic(tmp_path: Path) -> None:
    b_cyr = make_block("p0001-b0001", 1, "body", "<i>mancеps</i>")  # U+0435 Cyrillic е
    b_hdr = make_block("p0001-b0002", 1, "letter_header", "I12 To Troilus", epistolary_transition="starts_new_letter")
    b_tbl = make_block(
        "p0001-b0003",
        1,
        "table_row",
        "1\n2\n3\n4\n5",
        table_role="data",
        cells=[TableCell(text="1\n2\n3\n4\n5")],
    )
    b_fn = make_block("p0001-b0004", 1, "footnote", "<fnref>1</fnref> Note body.", note_label="1")
    b_trail = make_block("p0001-b0005", 1, "letter_header", "CCXXI (f iii, 8)", epistolary_transition="starts_new_letter")
    p1 = make_page(1, [b_hdr, b_cyr, b_tbl, b_fn, b_trail], printed_folio="1")

    lu = LetterUnit(
        letter_id="ltr-1",
        slug="ltr-1",
        sequence_index=1,
        section_id="sec-01",
        start_page=1,
        end_page=1,
        block_ids=[b.block_id for b in [b_hdr, b_cyr, b_tbl, b_trail]],
        blocks=[b_hdr, b_cyr, b_tbl, b_trail],
        metadata=EpistolaryMetadata(),
    )
    sec = BookSection(
        section_id="sec-01",
        kind="chapter",
        title_tagged="Letters",
        title_plain="Letters",
        start_page=1,
        end_page=1,
        items=[SectionItem(kind="letter", letter_id="ltr-1", blocks=lu.blocks)],
        units=[
            StructuralUnit(
                unit_id="u-1",
                kind="letter",
                start_block_id=b_hdr.block_id,
                end_block_id=b_trail.block_id,
                start_anchor=make_boundary_anchor(b_hdr),
                end_anchor=make_boundary_anchor(b_trail),
                block_ids=lu.block_ids,
            )
        ],
    )
    ast = CollectionAST(
        book_id="cyrl-test",
        title="Cyrl Test",
        active_run_id="r1",
        total_pages=1,
        pages=[p1],
        sections=[sec],
        letters=[lu],
    )
    codes = {f.code for f in run_ast_validators(ast)}
    assert "undeclared_cyrillic_homoglyph" in codes
    assert "collapsed_multiline_table_cell" in codes
    assert "mixed_roman_arabic_numeral" in codes
    assert "fnref_inside_footnote_body" in codes
    assert "trailing_letter_header_in_unit" in codes

    # Declared Cyrl suppresses undeclared_cyrillic_homoglyph
    codes_cyrl = {f.code for f in run_ast_validators(ast, declared_scripts=["Latn", "Cyrl"])}
    assert "undeclared_cyrillic_homoglyph" not in codes_cyrl

    # Compiled gate rejects undeclared Cyrillic when book.toml does not list Cyrl
    (tmp_path / "books" / "cyrl-test").mkdir(parents=True)
    (tmp_path / "books" / "cyrl-test" / "book.toml").write_text(
        '[book]\nbook_id = "cyrl-test"\ntitle = "T"\ndeclared_scripts = ["Latn", "Grek"]\n',
        encoding="utf-8",
    )
    ed_dir = tmp_path / "library" / "world-correspondence" / "cyrl-test"
    render_complete_edition(ast, ed_dir, include_proofing=False)
    gate = validate_compiled_edition(ed_dir, ast, require_proofing=False, validate_hugo=False)
    assert not gate["valid"]
    assert any(e["code"] == "undeclared_cyrillic_homoglyph" for e in gate["errors"])
