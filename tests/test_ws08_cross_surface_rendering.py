"""Test-first WS-08 regression suite covering A4-01..A4-15 and A6-S04..A6-S06."""

from __future__ import annotations

import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from lanterns.core.display_text import (
    clip_words,
    detect_corpus_abbreviations,
    format_letter_heading_lines,
    opening_headline,
)
from lanterns.core.models import (
    BlockIR,
    ChildSpan,
    FootnoteItem,
    StyleSpan,
    TableCell,
)
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.renderers import render_complete_edition
from lanterns.renderers.html_utils import format_markdown_block
from lanterns.renderers.render_hugo import HugoEditionMeta, build_hugo_bundle
from tests.conftest import make_block, make_page

TEI_NS = "{http://www.tei-c.org/ns/1.0}"
TEI_RNG_PATH = Path(__file__).resolve().parents[1] / "workspace" / "tools" / "tei_all.rng"


def _anchor(blk: BlockIR) -> dict[str, object]:
    from lanterns.epistolary.structure_compile import make_boundary_anchor

    return make_boundary_anchor(blk)


def test_a4_01_02_03_06_08_12_a6_s06_markdown_and_letters_parity(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "heading", "BOOK II", heading_level=1),
                make_block(
                    "p0001-b0002",
                    1,
                    "letter_header",
                    "To Edmund Yates<fnref>1</fnref>\n[troublesome virtues]",
                    line_breaks_preserved=True,
                    epistolary_transition="starts_new_letter",
                ),
                make_block("p0001-b0003", 1, "heading", "TRANSCRIPTION.", heading_level=3),
                make_block("p0001-b0004", 1, "list_item", "First bullet point."),
                make_block("p0001-b0005", 1, "illustration", ""),
                # A4-03 headerless rowspan table + A4-01 table_caption
                make_block("p0001-b0006", 1, "table_caption", "Accounts Ledger"),
                make_block(
                    "p0001-b0007",
                    1,
                    "table_row",
                    "63. | Clara | 154",
                    table_role="data",
                    cells=[TableCell(text="63."), TableCell(text="Clara"), TableCell(text="154")],
                ),
                make_block(
                    "p0001-b0008",
                    1,
                    "table_row",
                    "64. | Robert | 156",
                    table_role="data",
                    cells=[TableCell(text="64.", rowspan=2), TableCell(text="Robert"), TableCell(text="156")],
                ),
                make_block(
                    "p0001-b0009",
                    1,
                    "table_row",
                    "Clara again | 157",
                    table_role="data",
                    cells=[TableCell(text="Clara again"), TableCell(text="157")],
                ),
                # A4-06 enclosure ChildSpan (heading + 2 paragraphs + verse with line breaks)
                make_block("p0001-b0010", 1, "heading", "Enclosed Ode", heading_level=2),
                make_block("p0001-b0010a", 1, "body", "First enclosed paragraph."),
                make_block("p0001-b0010b", 1, "body", "Second enclosed paragraph."),
                make_block("p0001-b0011", 1, "verse", "Line one\nLine two", line_breaks_preserved=True),
                make_block("p0001-b0012", 1, "footnote", "1 Header note.", note_label="1"),
            ],
            printed_folio="10",
        ),
        make_page(
            2,
            [
                make_block("p0002-b0001", 2, "heading", "APPENDIX", heading_level=1),
                make_block("p0002-b0002", 2, "body", "Shared note ref<fnref>*</fnref>."),
                make_block("p0002-b0003", 2, "footnote", "* Shared fn.", note_label="*"),
            ],
            printed_folio="11",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="ws08-md", title="WS08 MD Test")
    ltr = ast.letters[0]
    b_enc_h = next(b for b in ltr.blocks if b.block_id == "p0001-b0010")
    ltr.children.append(
        ChildSpan(
            child_id="child-enc-1",
            kind="verse_insert",
            title="Enclosed Ode",
            start_anchor=_anchor(b_enc_h),
            end_anchor=_anchor(next(b for b in ltr.blocks if b.block_id == "p0001-b0011")),
            block_ids=["p0001-b0010", "p0001-b0010a", "p0001-b0010b", "p0001-b0011"],
        )
    )
    # Force duplicate footnote id presence in two sections to verify A4-08 deduplication
    ast.footnotes["fn-p0002-star"] = FootnoteItem(
        footnote_id="fn-p0002-star",
        label="*",
        origin_page=2,
        block_ids=["p0002-b0003"],
        tagged_text="Shared fn.",
        plain_text="Shared fn.",
        referenced_in_block_ids=["p0002-b0002"],
        referenced_in_letter_ids=[ltr.letter_id],
    )
    ltr.footnote_ids.append("fn-p0002-star")

    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)

    book_md = (ed / "markdown" / "ws08-md.md").read_text(encoding="utf-8")
    ltr_md = (ed / "letters" / f"{ltr.slug}.md").read_text(encoding="utf-8")
    tei_xml = (ed / "tei" / "ws08-md.tei.xml").read_text(encoding="utf-8")

    # A4-01: clean table in letters/*.md with caption & no blank rows inside table
    assert "**Accounts Ledger**" in ltr_md
    assert "| 63. | Clara | 154 |\n|\n" not in ltr_md
    assert "\n| --- | --- | --- |\n" in ltr_md

    # A4-02: list_item & plate fallback in letters/*.md
    assert "- First bullet point." in ltr_md
    assert "*[Illustration, p. 10]*" in ltr_md

    # A4-03: headerless row 63. NOT treated as header delimiter row, and row 3 keeps Clara in column 2!
    assert "| 63. | Clara | 154 |\n| --- | --- | --- |" not in book_md
    assert "|  | Clara again | 157 |" in book_md
    assert "|  | Clara again | 157 |" in ltr_md

    # A4-06 & B1: ChildSpan suppresses duplicate/untitled banner in Markdown, preserves multi-para gaps & verse hard breaks
    assert "> **[verse_insert]**" not in book_md
    assert "> **[verse_insert: Enclosed Ode]**" not in book_md
    assert "> ###### Enclosed Ode" in book_md
    assert "> First enclosed paragraph.\n>\n> Second enclosed paragraph." in book_md
    assert "> First enclosed paragraph.\n>\n> Second enclosed paragraph." in ltr_md
    assert "> Line one  \n> Line two" in book_md
    assert "> **[verse_insert]**" not in ltr_md
    assert "> #### Enclosed Ode" in ltr_md
    assert "> Line one  \n> Line two" in ltr_md
    assert "<div type=\"enclosure_metadata\"><p>Enclosed Ode</p></div>" not in tei_xml

    # A4-08: Shared footnote definition emitted strictly once in single-volume Markdown
    assert book_md.count("[^fn-p0002-star]:") == 1

    # A4-12: heading hierarchy under ### Letter 1 doesn't collapse to ###
    assert "\n### TRANSCRIPTION." not in book_md
    assert "\n#### " in book_md or "\n###### " in book_md

    # A6-S06: line breaks preserved on multiline ATX heading in Markdown and <head> in TEI
    assert "<br />" in format_markdown_block("Line A\nLine B", "### ", preserve_line_breaks=True)
    assert "To Edmund Yates" in tei_xml
    assert "<lb/>[troublesome virtues]</head>" in tei_xml


def test_a4_04_05_09_footnotes_callout_queues_transitive_and_hugo_parity(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Alpha body."),
                make_block(
                    "p0001-b0003",
                    1,
                    "table_row",
                    "Patna | <fnref>†</fnref>59 | <fnref>†</fnref>47 | <fnref>†</fnref>65",
                    table_role="data",
                ),
                make_block("p0001-b0004", 1, "footnote", "† Single note body with inner ref<fnref>*</fnref>.", note_label="†"),
                make_block("p0001-b0005", 1, "footnote", "* Sub-note target.", note_label="*"),
                make_block("p0001-b0006", 1, "footnote", "9 Orphan paragraph one.\n\nOrphan paragraph two.", note_label="9"),
            ],
            printed_folio="5",
        )
    ]
    ast = compile_collection_ast(pages, book_id="ws08-fn", title="WS08 FN Test")
    ltr = ast.letters[0]
    ast.footnotes = {
        "fn-p0001-dagger": FootnoteItem(
            footnote_id="fn-p0001-dagger",
            label="†",
            origin_page=1,
            block_ids=["p0001-b0004"],
            tagged_text="Single note body with inner ref<fnref>*</fnref>.",
            plain_text="Single note body with inner ref*.",
            referenced_in_block_ids=["p0001-b0003"],
            referenced_in_letter_ids=[ltr.letter_id],
        ),
        "fn-p0001-star": FootnoteItem(
            footnote_id="fn-p0001-star",
            label="*",
            origin_page=1,
            block_ids=["p0001-b0005"],
            tagged_text="Sub-note target.",
            plain_text="Sub-note target.",
            referenced_in_block_ids=["p0001-b0004"],
            referenced_in_letter_ids=[ltr.letter_id],
        ),
        "fn-p0001-orphan": FootnoteItem(
            footnote_id="fn-p0001-orphan",
            label="9",
            origin_page=1,
            origin_folio="5",
            is_orphan=True,
            block_ids=["p0001-b0006"],
            tagged_text="Orphan paragraph one.\n\nOrphan paragraph two.",
            plain_text="Orphan paragraph one.\n\nOrphan paragraph two.",
            referenced_in_block_ids=[],
            referenced_in_letter_ids=[],
        ),
    }
    ltr.footnote_ids = ["fn-p0001-dagger", "fn-p0001-star", "fn-p0001-orphan"]
    ast.sections[0].footnote_ids = list(ltr.footnote_ids)

    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)
    web_sec = next((ed / "web" / "sections").glob("*.html")).read_text(encoding="utf-8")
    ltr_html = (ed / "letters" / f"{ltr.slug}.html").read_text(encoding="utf-8")
    ltr_md = (ed / "letters" / f"{ltr.slug}.md").read_text(encoding="utf-8")
    book_md = (ed / "markdown" / "ws08-fn.md").read_text(encoding="utf-8")
    tei_xml = (ed / "tei" / "ws08-fn.tei.xml").read_text(encoding="utf-8")
    hugo_files = build_hugo_bundle(ast, HugoEditionMeta())
    hugo_doc = json.loads(hugo_files["1.md"])

    # A4-04: ALL 3 repeated † callouts inside pipe-delimited table_row link to #fn-p0001-dagger
    assert web_sec.count('href="#fn-p0001-dagger"') == 3
    assert ltr_html.count('href="#fn-p0001-dagger"') == 3
    assert book_md.count("[^fn-p0001-dagger]") == 4  # 3 refs + 1 def
    assert tei_xml.count('target="#fn-p0001-dagger"') == 3

    # A4-05: transitive footnote callout * inside fn-p0001-dagger links to #fn-p0001-star AND backlinks
    assert 'href="#fn-p0001-star"' in web_sec
    assert 'href="#fn-p0001-star"' in ltr_html
    assert "↩" in ltr_html.split('id="fn-p0001-star"')[1].split("</li>")[0]
    assert "[^fn-p0001-star]" in book_md
    assert 'target="#fn-p0001-star"' in tei_xml

    # A4-09: letters/*.md preserves orphan prefix; Hugo emits is_orphan, non-empty multi-para lines, & pipe cells
    assert "[Unlinked note, p. 5]" in ltr_md
    hugo_fns = {f["id"]: f for f in hugo_doc["footnotes"]}
    assert hugo_fns["fn-p0001-orphan"]["is_orphan"] is True
    assert [] not in hugo_fns["fn-p0001-orphan"]["lines"]
    assert len(hugo_fns["fn-p0001-orphan"]["paragraphs"]) == 2
    # Transitive ref in Hugo footnote
    assert any(r.get("fn") == "fn-p0001-star" for ln in hugo_fns["fn-p0001-dagger"]["lines"] for r in ln)
    tbl_payload = next(b for b in hugo_doc["blocks"] if b["type"] == "table_row")
    assert "lines" not in tbl_payload
    assert len(tbl_payload["cells"]) == 4
    dagger_fns = [r.get("fn") for c in tbl_payload["cells"] for ln in c["lines"] for r in ln if r.get("fn")]
    assert dagger_fns == ["fn-p0001-dagger"] * 3


def test_a4_07_a6_s04_a6_s05_tei_opener_closer_postscript_and_rng_validity(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "dateline", "From Rome, Jan. 5, 1510.", alignment="right", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "letter_header", "<i>To Lodovico</i>,\nin Florence.", line_breaks_preserved=True),
                make_block("p0001-b0003", 1, "salutation", "<sc>Dearest Father</sc>,—"),
                make_block("p0001-b0004", 1, "body", "Main body paragraph."),
                make_block("p0001-b0005", 1, "valediction", "Farewell,\nYours faithfully,", alignment="cascading", line_breaks_preserved=True),
                make_block("p0001-b0006", 1, "signature", "<sc>Charles Dickens.</sc>", alignment="right"),
                make_block("p0001-b0006a", 1, "postscript", "P. S.—Forgive haste."),
                make_block("p0001-b0006b", 1, "signature", "C. D.", alignment="right"),
                make_block("p0001-b0007", 1, "margin_note", "[Æt. 46]"),
                make_block("p0001-b0008", 1, "ornamental_break", "***"),
            ],
            printed_folio="63",
        )
    ]
    ast = compile_collection_ast(pages, book_id="ws08-tei", title="WS08 TEI Test")
    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)
    tei_path = ed / "tei" / "ws08-tei.tei.xml"
    tei_xml = tei_path.read_text(encoding="utf-8")
    root = ET.fromstring(tei_xml)
    letter_div = root.find(f".//{TEI_NS}div[@type='letter']")
    assert letter_div is not None

    # A6-S05: dateline before letter_header -> salutation must not degrade letter_header or salutation to <p rend=...>
    assert letter_div.find(f".//{TEI_NS}p[@rend='letter_header']") is None
    assert letter_div.find(f".//{TEI_NS}p[@rend='salutation']") is None
    assert letter_div.find(f"./{TEI_NS}head") is not None
    assert letter_div.find(f"./{TEI_NS}opener/{TEI_NS}salute") is not None

    # A4-07 & A6-S04 & A1: trailing margin_note + ornamental_break do not degrade <closer> or <postscript><closer>
    closer = letter_div.find(f"./{TEI_NS}closer")
    assert closer is not None
    assert closer.find(f"./{TEI_NS}signed") is not None
    ps = letter_div.find(f"./{TEI_NS}postscript")
    assert ps is not None
    assert ps.find(f"./{TEI_NS}closer/{TEI_NS}signed") is not None
    assert ps.find(f"./{TEI_NS}note[@place='margin']") is not None
    assert 'rend="cascading"' in tei_xml
    assert letter_div.find(f".//{TEI_NS}p[@rend='valediction']") is None
    assert letter_div.find(f".//{TEI_NS}p[@rend='signature']") is None

    if shutil.which("xmllint") and TEI_RNG_PATH.is_file():
        proc = subprocess.run(
            ["xmllint", "--noout", "--relaxng", str(TEI_RNG_PATH), str(tei_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"tei_all.rng validation failed:\n{proc.stderr}"


def test_a4_10_11_13_14_15_display_text_and_index_rendering(tmp_path: Path) -> None:
    # A4-13 & B2: corpus-attested abbreviations skip ONLY on '.', never on '?'; proper nouns stay intact
    abbrs = detect_corpus_abbreviations(
        [
            "Visited Prof. Müller yesterday.",
            "Heard from Prof. Deussen today.",
            "Spoke with Prof. Bose and Dr. Phil. Paulsen.",
            "Dr. Phil. wrote again; Dr. Phil. answered.",
            "Sent to Captn. Cock, Captn. Best, Captn. Downton.",
            "We reached Rome yesterday and left Paris for the Hills.",
        ]
    )
    assert {"Prof", "Phil", "Captn"} <= abbrs
    assert not (abbrs & {"Rome", "Paris", "Hills"})
    prof_txt = "Day before yesterday I had a fine visit with Prof. Max Müller about the old Sanskrit books and friends."
    assert not opening_headline(prof_txt, abbreviations=abbrs).endswith("Prof.")
    phil_txt = "I have just finished reading the pamphlet written by Dr. Phil. Ulrich von Willamowitz about tragedy."
    assert not opening_headline(phil_txt, abbreviations=abbrs).endswith("Phil.")
    captn_txt = "By the last ship we wrote aen Captn. Ric. Cock concerning the pepper cargo and silver reals."
    assert not opening_headline(captn_txt, abbreviations=abbrs).endswith("Captn.")
    assert opening_headline(
        "Lionardo,—I have already written informing thee of my return to Rome. Afterwards I had a letter from you.",
        abbreviations=abbrs,
    ).endswith("Rome.")
    assert opening_headline(
        "When are you coming to stay with me in the Hills? I am afraid you are passing through a great deal of trouble.",
        abbreviations=frozenset({"Hills"}),
    ).endswith("Hills?")
    ord_txt = "Yesterday we departed for the Falls on the 20th. Mr. Joshee accompanied us all the way to the train."
    assert opening_headline(ord_txt, abbreviations=abbrs).endswith("20th.")

    # A4-14 & A5: heading label separators reject non-Roman words like "To mid" / "Dear civil"
    for lbl in ("99 a", "242 (2)", "252 (2).", "586 (i)", "75 & 81", "(3.)", "LETTER CCLXXXVIII.", "lxxvii."):
        assert " · " in format_letter_heading_lines([lbl, "George Ball to Edmond Camden."])
    assert " · " not in format_letter_heading_lines(["Charles Dickens.", "Second line"])
    assert " · " not in format_letter_heading_lines(["To mid", "Dear civil", "Third line"])

    # A4-15 & A5: no trailing double-punct or unclosed openers before ellipsis; straight quote preserved
    assert not clip_words("So kind, so true, so generous (because you care for all of us in town)", 34).endswith("(…")
    assert not clip_words("I had a long talk with Jones. About the long road through the village today.", 30).endswith(".…")
    assert clip_words('As she wrote "one, two, three!" and then something very different indeed', 33).endswith('!"…')
    assert clip_words("As to the opinion intimated by Sir Samuel J—— yesterday in Parliament", 46).endswith("J——…")
    assert not opening_headline("He spoke of (i.e. all the matters that came up in the council yesterday morning, and more)", 50).endswith(".…")

    # A4-10 & A4-11: callout stripping in letters H1/title/index + web index fallback & whole-word incipit clipping
    long_body = (
        "This unsheltered sea heaves and heaves and blanches into foam while I remain in my "
        "twenty-seventh year without anything else."
    )
    pages = [
        make_page(
            1,
            [
                make_block(
                    "p0001-b0001",
                    1,
                    "letter_header",
                    "LETTER CLXXXI.<sup>1</sup>",
                    spans=[StyleSpan(tag="sup", start=15, end=16)],
                    epistolary_transition="starts_new_letter",
                ),
                make_block("p0001-b0002", 1, "body", long_body),
                make_block("p0001-b0003", 1, "footnote", "1 Attribution note.", note_label="1"),
            ],
            printed_folio="175",
        )
    ]
    ast = compile_collection_ast(pages, book_id="ws08-idx", title="WS08 Idx")
    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)

    idx_json = json.loads((ed / "letters" / "index.json").read_text(encoding="utf-8"))
    assert idx_json["letters"][0]["header_label"] == "LETTER CLXXXI."
    ltr_html = (ed / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
    assert "CLXXXI.1" not in ltr_html

    web_idx = (ed / "web" / "index.html").read_text(encoding="utf-8")
    ltr_idx = (ed / "letters" / "index.html").read_text(encoding="utf-8")
    assert "— → —" not in web_idx
    assert "LETTER CLXXXI." in web_idx
    assert "twenty-s…" not in web_idx
    assert "twenty-s…" not in ltr_idx


def test_tei_illustration_only_letter_valid_and_asterisk_label_variants(tmp_path: Path) -> None:
    from lanterns.core.tags import normalize_note_label
    from lanterns.renderers.render_markdown_tei import render_tei_edition

    assert normalize_note_label("⁎") == "*"
    assert normalize_note_label("∗") == "*"
    assert normalize_note_label("$*$") == "*"

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "47. <i>Elisabet to Brahms.</i>", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "dateline", "[Leipzig] November 17, 1878.", alignment="right"),
                make_block("p0001-b0003", 1, "illustration", ""),
            ],
            printed_folio="68",
        ),
        make_page(
            2,
            [
                make_block("p0002-b0001", 2, "illustration", ""),
                make_block("p0002-b0002", 2, "signature", "E. H.", alignment="right"),
                make_block("p0002-b0003", 2, "letter_header", "48. <i>Brahms to Elisabet.</i>", epistolary_transition="starts_new_letter"),
                make_block("p0002-b0004", 2, "body", "See note<fnref>*</fnref> here."),
                make_block("p0002-b0005", 2, "footnote", "Musical note.", note_label="⁎"),
            ],
            printed_folio="69",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="ws08-illus-tei", title="Illustration Letter TEI")
    assert len(ast.footnotes) == 1
    fn = next(iter(ast.footnotes.values()))
    assert not fn.is_orphan

    ed_dir = tmp_path / "ed"
    render_tei_edition(ast, ed_dir)
    tei_path = ed_dir / "tei" / "ws08-illus-tei.tei.xml"
    tei_xml = tei_path.read_text(encoding="utf-8")
    root = ET.fromstring(tei_xml)
    div47 = root.find(f".//{TEI_NS}div[@type='letter']")
    assert div47 is not None
    assert div47.find(f"./{TEI_NS}closer") is None
    assert div47.find(f"./{TEI_NS}p[@rend='dateline']") is not None
    assert div47.find(f"./{TEI_NS}p[@rend='signature']") is not None

    if shutil.which("xmllint") and TEI_RNG_PATH.is_file():
        proc = subprocess.run(
            ["xmllint", "--noout", "--relaxng", str(TEI_RNG_PATH), str(tei_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"tei_all.rng validation failed:\n{proc.stderr}"


def test_fnref_only_plate_blocks_preserve_placeholder_and_callout_across_surfaces(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "47. <i>Elisabet to Brahms.</i>", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "illustration", "<fnref>*</fnref>"),
                make_block("p0001-b0003", 1, "illustration", ""),
                make_block("p0001-b0004", 1, "illustration", "[Musical notation]<fnref>†</fnref>"),
                make_block("p0001-b0005", 1, "footnote", "* Stave note.", note_label="*"),
                make_block("p0001-b0006", 1, "footnote", "† Notation note.", note_label="†"),
            ],
            printed_folio="69",
        )
    ]
    ast = compile_collection_ast(pages, book_id="ws08-plate-fnref", title="Plate Fnref")
    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)

    web_sec = next((ed / "web" / "sections").glob("*.html")).read_text(encoding="utf-8")
    ltr_html = (ed / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
    book_md = (ed / "markdown" / "ws08-plate-fnref.md").read_text(encoding="utf-8")
    tei_xml = (ed / "tei" / "ws08-plate-fnref.tei.xml").read_text(encoding="utf-8")

    for html_out in (web_sec, ltr_html):
        assert "[Illustration on p. 69]" in html_out
        assert 'id="p0001-b0002"' in html_out and 'href="#fn-p0001-1"' in html_out
        assert '[Illustration on p. 69] <sup class="fn-ref">' in html_out
        assert "<figcaption>[Illustration on p. 69]</figcaption>" in html_out
        assert "[Illustration on p. 69] [Musical notation]" not in html_out

    assert "*[Illustration, p. 69]*[^fn-p0001-1]" in book_md
    assert "\n\n*[Illustration, p. 69]*\n" in book_md
    assert "[Musical notation][^fn-p0001-2]" in book_md
    assert "*[Illustration, p. 69]*[Musical notation]" not in book_md

    assert "<figDesc>illustration on p. 69<ref " in tei_xml
    assert 'target="#fn-p0001-1">*</ref></figDesc>' in tei_xml
    assert "<figDesc>illustration on p. 69</figDesc>" in tei_xml
    assert "<figDesc>[Musical notation]<ref " in tei_xml
    assert 'target="#fn-p0001-2">†</ref></figDesc>' in tei_xml
    if shutil.which("xmllint") and TEI_RNG_PATH.is_file():
        proc = subprocess.run(
            ["xmllint", "--noout", "--relaxng", str(TEI_RNG_PATH), str(ed / "tei" / "ws08-plate-fnref.tei.xml")],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


def test_enclosure_child_span_flattens_inner_blockquote_and_omits_untitled_banner(tmp_path: Path) -> None:
    import zipfile

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "I send you Antony's letter."),
                make_block(
                    "p0001-b0003",
                    1,
                    "blockquote",
                    "“Your decision is perfectly right.”",
                    epistolary_transition="starts_enclosure",
                ),
                make_block("p0001-b0004", 1, "body", "There is a Laconic despatch!", epistolary_transition="ends_enclosure"),
                make_block("p0001-b0005", 1, "letter_header", "II", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0006", 1, "body", "I enclose the bill."),
                make_block("p0001-b0007", 1, "blockquote", "Item one.", epistolary_transition="starts_enclosure"),
                make_block("p0001-b0008", 1, "body", "Paid in full.", epistolary_transition="ends_enclosure"),
            ],
            printed_folio="1",
        )
    ]
    ast = compile_collection_ast(pages, book_id="enc-nest-test", title="Enclosure Nesting Test")
    ast.letters[0].children = [
        ChildSpan(
            child_id="child-0001",
            kind="enclosure",
            title=None,
            start_anchor=_anchor(ast.letters[0].blocks[2]),
            end_anchor=_anchor(ast.letters[0].blocks[2]),
            block_ids=["p0001-b0003"],
        )
    ]
    ast.letters[1].children = [
        ChildSpan(
            child_id="child-0002",
            kind="enclosure",
            title="INVOICE",
            start_anchor=_anchor(ast.letters[1].blocks[2]),
            end_anchor=_anchor(ast.letters[1].blocks[2]),
            block_ids=["p0001-b0007"],
        )
    ]
    ed = tmp_path / "ed"
    render_complete_edition(ast, ed, include_proofing=False)

    book_md = (ed / "markdown" / "enc-nest-test.md").read_text(encoding="utf-8")
    ltr1_md = (ed / "letters" / f"{ast.letters[0].slug}.md").read_text(encoding="utf-8")
    ltr2_md = (ed / "letters" / f"{ast.letters[1].slug}.md").read_text(encoding="utf-8")

    for txt in (book_md, ltr1_md):
        assert "> “Your decision is perfectly right.”" in txt
        assert "> > " not in txt
        assert "**[enclosure]**" not in txt
    for txt in (book_md, ltr2_md):
        assert "> **[enclosure: INVOICE]**\n>\n> Item one." in txt
        assert "> > " not in txt

    web_css = (ed / "web" / "styles.css").read_text(encoding="utf-8")
    ltr_css = (ed / "letters" / "styles.css").read_text(encoding="utf-8")
    with zipfile.ZipFile(ed / "epub" / "enc-nest-test.epub") as zf:
        epub_css_name = next(n for n in zf.namelist() if n.endswith(".css"))
        epub_css = zf.read(epub_css_name).decode("utf-8")
    for css in (web_css, ltr_css, epub_css):
        assert ".enclosure-span > .block-blockquote" in css
        assert ".unit-letter-excerpt > .block-blockquote" in css
        assert "border-left: none;" in css

