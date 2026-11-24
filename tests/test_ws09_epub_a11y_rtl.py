"""Test-first WS-09 regression suite covering A4-16..A4-21."""

from __future__ import annotations

import shutil
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

from lanterns.cli import main as cli_main
from lanterns.core.display_text import parse_bibliographic_contributors
from lanterns.core.models import TableCell
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.renderers import render_complete_edition
from lanterns.validation import validate_compiled_edition
from tests.conftest import make_block, make_page

TEI_NS = "{http://www.tei-c.org/ns/1.0}"
TEI_RNG_PATH = Path(__file__).resolve().parents[1] / "workspace" / "tools" / "tei_all.rng"


def test_a4_16_17_epub_page_locus_indent_and_split_table_thead(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "heading", "CHAPTER I", heading_level=1),
                make_block("p0001-b0002", 1, "body", "First paragraph ends cleanly before page turn."),
            ],
            printed_folio="10",
        ),
        make_page(
            2,
            [
                make_block("p0002-b0001", 2, "body", "Second paragraph after page turn must keep first-line indent."),
                # Table across p2 (header with callout!) -> p3 (no reprinted header) -> p4 (spanning subheader only -> must stay in tbody & inherit District/Year header!) -> p5 (reprinted full header)
                make_block(
                    "p0002-b0002",
                    2,
                    "table_row",
                    "Year<fnref>1</fnref> | Commodity",
                    table_role="header",
                    cells=[TableCell(text="Year<fnref>1</fnref>"), TableCell(text="Commodity")],
                ),
                make_block(
                    "p0002-b0003",
                    2,
                    "table_row",
                    "1611 | Cloves",
                    table_role="data",
                    cells=[TableCell(text="1611"), TableCell(text="Cloves")],
                ),
                make_block("p0002-b0004", 2, "footnote", "1 Calendar year note.", note_label="1"),
            ],
            printed_folio="11",
        ),
        make_page(
            3,
            [
                make_block(
                    "p0003-b0001",
                    3,
                    "table_row",
                    "1612 | Pepper",
                    table_role="data",
                    cells=[TableCell(text="1612"), TableCell(text="Pepper")],
                ),
            ],
            printed_folio="12",
        ),
        make_page(
            4,
            [
                make_block(
                    "p0004-b0001",
                    4,
                    "table_row",
                    "Northern Provinces",
                    table_role="header",
                    cells=[TableCell(text="Northern Provinces", colspan=2)],
                ),
                make_block(
                    "p0004-b0002",
                    4,
                    "table_row",
                    "1613 | Silk",
                    table_role="data",
                    cells=[TableCell(text="1613"), TableCell(text="Silk")],
                ),
            ],
            printed_folio="13",
        ),
        make_page(
            5,
            [
                make_block(
                    "p0005-b0001",
                    5,
                    "table_row",
                    "Year | Commodity",
                    table_role="header",
                    cells=[TableCell(text="Year"), TableCell(text="Commodity")],
                ),
                make_block(
                    "p0005-b0002",
                    5,
                    "table_row",
                    "1614 | Indigo",
                    table_role="data",
                    cells=[TableCell(text="1614"), TableCell(text="Indigo")],
                ),
            ],
            printed_folio="14",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="ws09-epub", title="WS09 EPUB Test")

    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)
    epub_path = ed / "epub" / "ws09-epub.epub"
    with zipfile.ZipFile(epub_path) as zf:
        css = zf.read("OEBPS/styles.css").decode("utf-8")
        sec_xhtml = zf.read("OEBPS/sec-01.xhtml").decode("utf-8")

    # A4-16: page-locus between body paragraphs restores indent
    assert ".block-body + .page-locus + .block-body" in css

    # A4-17: Every split table fragment has <thead> with <th scope="col">, copied header strips duplicate fnref ID, and spanning subheader stays in <tbody>
    assert sec_xhtml.count('id="fnref-p0002-1"') == 1
    root = ET.fromstring(sec_xhtml.encode("utf-8"))
    xh = "{http://www.w3.org/1999/xhtml}"
    tables = root.findall(f".//{xh}table")
    assert len(tables) == 4
    for tbl in tables:
        thead = tbl.find(f"./{xh}thead")
        assert thead is not None, f"Split table missing <thead> in:\n{sec_xhtml}"
        ths = thead.findall(f".//{xh}th")
        assert ths and all(th.attrib.get("scope") == "col" for th in ths)
        assert "Northern Provinces" not in "".join(thead.itertext())
    assert "Northern Provinces" in "".join(tables[2].findall(f"./{xh}tbody/{xh}tr[@class='table-subheader']")[0].itertext())

    res = validate_compiled_edition(ed, ast, require_proofing=False, run_external_tools=bool(shutil.which("java")))
    assert res["ok"], res


def test_a4_18_bibliographic_contributors_marc_relators_and_metadata_parity(tmp_path: Path) -> None:
    assert parse_bibliographic_contributors("Fyodor Dostoevsky (tr. Ethel Colburn Mayne)") == [
        ("Fyodor Dostoevsky", "aut"),
        ("Ethel Colburn Mayne", "trl"),
    ]
    assert parse_bibliographic_contributors("East India Company, William Foster (ed.)") == [
        ("East India Company", "aut"),
        ("William Foster", "edt"),
    ]
    assert parse_bibliographic_contributors("Hermann Hirt (ed.)") == [("Hermann Hirt", "edt")]
    assert parse_bibliographic_contributors("", authors=["Hammurabi, King of Babylonia", "L. W. King (tr. & ed.)"]) == [
        ("Hammurabi, King of Babylonia", "aut"),
        ("L. W. King", "trl"),
        ("L. W. King", "edt"),
    ]
    assert parse_bibliographic_contributors("Hernán Cortés (trans. & ed. Francis Augustus MacNutt)") == [
        ("Hernán Cortés", "aut"),
        ("Francis Augustus MacNutt", "trl"),
        ("Francis Augustus MacNutt", "edt"),
    ]
    assert parse_bibliographic_contributors(
        "",
        authors=["M. K. Gandhi", "R. L. Khipple (comp. & ed.)"],
    ) == [("M. K. Gandhi", "aut"), ("R. L. Khipple", "com"), ("R. L. Khipple", "edt")]
    assert parse_bibliographic_contributors("", authors=["H. L. Mencken (intro.)"]) == [("H. L. Mencken", "aui")]
    assert parse_bibliographic_contributors("", authors=["S. G. Tallentyre (Evelyn Beatrice Hall)"]) == [
        ("S. G. Tallentyre (Evelyn Beatrice Hall)", "aut")
    ]

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Translated letter body."),
            ],
            printed_folio="1",
        )
    ]
    ast = compile_collection_ast(
        pages,
        book_id="ws09-meta",
        title="Letters of Dostoevsky",
        author_or_editor="Fyodor Dostoevsky (tr. Ethel Colburn Mayne)",
        year=1914,
    )
    ast = ast.model_copy(
        update={
            "subtitle": "Translated by Ethel Colburn Mayne",
            "imprint": "London: Chatto & Windus / New York: The Macmillan Company, 1914",
            "authors": ["Fyodor Dostoevsky", "Ethel Colburn Mayne (tr.)", "Alexander Eliasberg (ed.)"],
            "translators": ["Ethel Colburn Mayne"],
            "publisher": "The Macmillan Company",
        }
    )

    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)

    with zipfile.ZipFile(ed / "epub" / "ws09-meta.epub") as zf:
        opf = zf.read("OEBPS/content.opf").decode("utf-8")
        colophon = zf.read("OEBPS/colophon.xhtml").decode("utf-8")
    tei_path = ed / "tei" / "ws09-meta.tei.xml"
    tei_xml = tei_path.read_text(encoding="utf-8")
    web_idx = (ed / "web" / "index.html").read_text(encoding="utf-8")

    # OPF: primary aut creator + trl & edt contributors + Paper Lanterns digital publisher + imprint preserved
    assert "<dc:publisher>Paper Lanterns Archival Correspondence Library</dc:publisher>" in opf
    assert ">Fyodor Dostoevsky</dc:creator>" in opf
    assert "Ethel Colburn Mayne" in opf and ">trl</meta>" in opf
    assert "Alexander Eliasberg" in opf and ">edt</meta>" in opf
    assert "Macmillan" in opf or "Chatto" in colophon

    # TEI: separate author, editor, respStmt Translator, and imprint in sourceDesc/bibl
    assert "<author>Fyodor Dostoevsky</author>" in tei_xml
    assert "<editor>Alexander Eliasberg</editor>" in tei_xml
    assert "<respStmt>" in tei_xml and "Ethel Colburn Mayne" in tei_xml
    assert "The Macmillan Company" in tei_xml
    assert "Translated by Ethel Colburn Mayne" in web_idx

    res = validate_compiled_edition(ed, ast, require_proofing=False, run_external_tools=True)
    assert res["ok"], res


def test_a4_19_20_rtl_bdi_foreign_unit_lang_and_a11y_dark_mode(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "heading", "PROSE INTRO", heading_level=1),
                make_block("p0001-b0002", 1, "body", "Billet écrit en français."),
                make_block("p0001-b0003", 1, "letter_header", "LETTER I.", epistolary_transition="starts_new_letter"),
                make_block(
                    "p0001-b0004",
                    1,
                    "body",
                    "In the original علم دار means standard-bearer; compare שלום too.<fnref>1</fnref>",
                ),
                make_block(
                    "p0001-b0005",
                    1,
                    "footnote",
                    "1 Persian note عمل دار for collector.",
                    note_label="1",
                ),
            ],
            printed_folio="291",
        )
    ]
    ast = compile_collection_ast(pages, book_id="ws09-rtl", title="WS09 RTL & A11y")
    ast.sections[0].units[0] = ast.sections[0].units[0].model_copy(update={"language": "fr"})
    ast.letters[0].metadata.languages = ["fr"]

    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)

    styles_css = (ed / "web" / "styles.css").read_text(encoding="utf-8")
    ltr_css = (ed / "letters" / "styles.css").read_text(encoding="utf-8")
    web_idx = (ed / "web" / "index.html").read_text(encoding="utf-8")
    web_sec = next((ed / "web" / "sections").glob("*.html")).read_text(encoding="utf-8")
    ltr_idx = (ed / "letters" / "index.html").read_text(encoding="utf-8")
    ltr_html = (ed / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
    tei_xml = (ed / "tei" / "ws09-rtl.tei.xml").read_text(encoding="utf-8")
    with zipfile.ZipFile(ed / "epub" / "ws09-rtl.epub") as zf:
        epub_sec = zf.read("OEBPS/sec-01.xhtml").decode("utf-8")

    # A4-19: RTL isolation via <bdi dir="rtl"> in Web/Letters/EPUB & <foreign xml:lang=...> in TEI + unit lang
    for doc in (web_sec, ltr_html, epub_sec):
        assert '<bdi dir="rtl">علم دار</bdi>' in doc
        assert '<bdi dir="rtl">שלום</bdi>' in doc
        assert '<bdi dir="rtl">عمل دار</bdi>' in doc
        assert 'lang="fr"' in doc
    assert '<foreign xml:lang="und-Arab">علم دار</foreign>' in tei_xml
    assert '<foreign xml:lang="und-Hebr">שלום</foreign>' in tei_xml
    assert '<foreign xml:lang="und-Arab">عمل دار</foreign>' in tei_xml
    assert 'xml:lang="fr"' in tei_xml

    # A4-20: dark mode + focus-visible + skip link + aria-label nav + scope="col"
    for css in (styles_css, ltr_css):
        assert "@media (prefers-color-scheme: dark)" in css
        assert ":focus-visible" in css
        assert ".skip-link" in css
    for page_html in (web_idx, web_sec, ltr_idx, ltr_html):
        assert 'href="#main-content"' in page_html
        assert 'id="main-content"' in page_html
        assert '<nav class="masthead-nav" aria-label=' in page_html
    assert '<th scope="col">' in web_idx
    assert '<th scope="col">' in ltr_idx

    res = validate_compiled_edition(ed, ast, require_proofing=False, run_external_tools=True)
    assert res["ok"], res


def test_a4_21_validate_edition_cli_require_hugo(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Clean body."),
            ],
        )
    ]
    ast = compile_collection_ast(pages, book_id="ws09-cli", title="WS09 CLI")
    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)

    assert cli_main(["validate-edition", "--edition-dir", str(ed), "--skip-proofing"]) == 0
    assert cli_main(["validate-edition", "--edition-dir", str(ed), "--skip-proofing", "--require-hugo"]) == 1


def test_ws09b_rejects_script_names_as_unit_lang_attrs(tmp_path: Path) -> None:
    """Script labels like 'Latin' or 'Devanagari' in metadata.languages must never emit invalid lang/xml:lang."""
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "English 18th-century letter body."),
                make_block("p0001-b0003", 2, "letter_header", "II.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0004", 2, "body", "Lettre en français."),
            ],
            printed_folio="1",
        )
    ]
    ast = compile_collection_ast(pages, book_id="ws09b-lang", title="WS09b Lang Guard")
    ast.letters[0].metadata.languages = ["Latin"]
    ast.letters[1].metadata.languages = ["fr"]

    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)

    web_sec = next((ed / "web" / "sections").glob("*.html")).read_text(encoding="utf-8")
    ltr1_html = (ed / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
    ltr2_html = (ed / "letters" / f"{ast.letters[1].slug}.html").read_text(encoding="utf-8")
    tei_xml = (ed / "tei" / "ws09b-lang.tei.xml").read_text(encoding="utf-8")
    with zipfile.ZipFile(ed / "epub" / "ws09b-lang.epub") as zf:
        epub_sec = zf.read("OEBPS/sec-01.xhtml").decode("utf-8")

    for doc in (web_sec, ltr1_html, epub_sec, tei_xml):
        assert 'lang="Latin"' not in doc
    for doc in (web_sec, ltr2_html, epub_sec):
        assert 'lang="fr"' in doc
    assert 'xml:lang="fr"' in tei_xml
