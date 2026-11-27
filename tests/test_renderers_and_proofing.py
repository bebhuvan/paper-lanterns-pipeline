"""Adversarial end-to-end tests for multi-format renderers, Proofing Studio security, P1->P2 human sanctity, and compiled_gate."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

from lanterns.core.models import (
    ChildSpan,
    CollectionAST,
    CorrespondentRef,
    FootnoteItem,
    TableCell,
    make_boundary_anchor,
)
from lanterns.epistolary import compile_collection_ast, intake_proposal
from lanterns.renderers import render_complete_edition
from lanterns.validation.compiled_gate import validate_compiled_edition
from tests.conftest import make_block, make_page


def _build_sample_ast(repo_root: Path | None = None, *, include_failed_page: bool = False) -> CollectionAST:
    compile_fn = compile_collection_ast

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "heading", "CHAPTER I. EARLY LETTERS", heading_level=1),
                make_block("p0001-b0002", 1, "editorial", "Erasmus wrote from Antwerp to his guardian."),
                make_block("p0001-b0003", 1, "letter_header", "Epistle 1.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0004", 1, "salutation", "Erasmus to Master Peter Winckel."),
                make_block("p0001-b0005", 1, "body", "<i>Scire poteras</i><sup>*</sup> Rájput depôt Becauſe."),
                make_block("p0001-b0006", 1, "valediction", "Farewell.", alignment="cascading", line_breaks_preserved=True),
                make_block("p0001-b0007", 1, "signature", "<sc>Erasmus</sc>.", alignment="right"),
                make_block("p0001-b0008", 1, "dateline", "Antwerp, 4 Nov. 1506.", alignment="left"),
                make_block("p0001-b0009", 1, "footnote", "* Cf. Allen vol. i, p. 73.", note_label="*"),
            ],
            printed_folio="41",
        ),
        make_page(
            2,
            [
                make_block("p0002-b0001", 2, "editorial", "A second letter followed the next week."),
                make_block("p0002-b0002", 2, "letter_header", "Epistle 2.", epistolary_transition="starts_new_letter"),
                make_block("p0002-b0003", 2, "salutation", "Erasmus to Servatius."),
                make_block("p0002-b0004", 2, "body", "Pray do not suspect my affection<sup>†</sup>."),
                make_block("p0002-b0005", 2, "signature", "<sc>Erasmus</sc>.", alignment="right"),
                make_block("p0002-b0006", 2, "footnote", "† Servatius Rogerus at Stein.", note_label="†"),
            ],
            printed_folio="42",
        ),
    ]
    if include_failed_page:
        pages.append(make_page(3, [], printed_folio=None, failed_closed=True, failure_reason="Simulated timeout"))

    return compile_fn(
        pages,
        book_id="erasmus-sample",
        title="The Epistles of Erasmus",
        collection="world-correspondence",
        author_or_editor="F. M. Nichols",
        year=1901,
        active_run_id="run-render-test",
        repo_root=repo_root,
    )


def _render_full_edition(ast: CollectionAST, edition_dir: Path) -> None:
    render_complete_edition(ast, edition_dir, include_proofing=True)


class TestRenderersAndProofing:
    def test_end_to_end_multi_format_edition_and_compiled_gate(self, tmp_path: Path) -> None:
        ast = _build_sample_ast()
        edition_dir = tmp_path / "library" / "world-correspondence" / "erasmus-sample"
        _render_full_edition(ast, edition_dir)

        # 1. Whole-book Web HTML
        web_index = edition_dir / "web" / "index.html"
        assert web_index.is_file()
        sec_files = list((edition_dir / "web" / "sections").glob("*.html"))
        assert len(sec_files) >= 1
        sec_html = "\n".join(p.read_text(encoding="utf-8") for p in sec_files)
        assert "Becauſe" in sec_html
        assert "Rájput" in sec_html
        assert "depôt" in sec_html
        assert 'id="fn-' in sec_html and 'id="fnref-' in sec_html

        # 2. Individual Online Letters (self-contained footnotes + YAML frontmatter + JSON catalog)
        letters_index_json = json.loads((edition_dir / "letters" / "index.json").read_text(encoding="utf-8"))
        items = letters_index_json if isinstance(letters_index_json, list) else letters_index_json.get("letters", [])
        assert len(items) == 2

        for ltr in ast.letters:
            l_html_path = edition_dir / "letters" / f"{ltr.slug}.html"
            l_md_path = edition_dir / "letters" / f"{ltr.slug}.md"
            l_json_path = edition_dir / "letters" / f"{ltr.slug}.json"
            assert l_html_path.is_file()
            assert l_md_path.is_file()
            assert l_json_path.is_file()
            l_html = l_html_path.read_text(encoding="utf-8")
            assert 'href="#fn-' in l_html and 'href="#fnref-' in l_html
            md_text = l_md_path.read_text(encoding="utf-8")
            assert md_text.startswith("---\n")
            assert "slug:" in md_text

        # Verify Letter 1 HTML does NOT leak Letter 2's footnote!
        l1_html = (edition_dir / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
        assert "Allen vol. i" in l1_html
        assert "Servatius Rogerus at Stein" not in l1_html

        # 3. EPUB 3.3 structure & uncompressed mimetype first entry
        epub_path = edition_dir / "epub" / f"{ast.book_id}.epub"
        assert epub_path.is_file()
        with zipfile.ZipFile(epub_path, "r") as zf:
            names = zf.namelist()
            assert names[0] == "mimetype"
            info = zf.getinfo("mimetype")
            assert info.compress_type == zipfile.ZIP_STORED
            assert zf.read("mimetype") == b"application/epub+zip"
            assert "META-INF/container.xml" in names
            assert "OEBPS/content.opf" in names
            assert "OEBPS/nav.xhtml" in names
            ET.fromstring(zf.read("OEBPS/content.opf"))
            ET.fromstring(zf.read("OEBPS/nav.xhtml"))

        # 4. Scholarly Markdown & Well-formed TEI P5 XML with <correspDesc>
        md_book = edition_dir / "markdown" / f"{ast.book_id}.md"
        tei_book = edition_dir / "tei" / f"{ast.book_id}.tei.xml"
        assert md_book.is_file()
        assert tei_book.is_file()
        tei_xml = tei_book.read_text(encoding="utf-8")
        root = ET.fromstring(tei_xml)
        assert "correspDesc" in tei_xml
        xml_ids = [
            val
            for elem in root.iter()
            for attr, val in elem.attrib.items()
            if attr.endswith("id")
        ]
        assert len(xml_ids) == len(set(xml_ids)), f"Duplicate xml:id in TEI: {xml_ids}"

        # 5. Proofing Studio zero innerHTML & strict CSP
        proof_html = (edition_dir / "proofing" / "index.html").read_text(encoding="utf-8")
        proof_js = (edition_dir / "proofing" / "app.js").read_text(encoding="utf-8")
        assert "Content-Security-Policy" in proof_html
        for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML"):
            assert forbidden not in proof_js, f"Security violation: {forbidden} found in proofing/app.js!"
            assert forbidden not in proof_html, f"Security violation: {forbidden} found in proofing/index.html!"

        # 6. Compiled Gate passes with 0 errors on valid edition
        gate_res = validate_compiled_edition(edition_dir, ast, require_proofing=True)
        assert gate_res["ok"] is True, f"Compiled gate failed: {gate_res}"
        assert gate_res["error_count"] == 0

        # Adversarially inject innerHTML into proofing/app.js -> compiled_gate MUST fail!
        (edition_dir / "proofing" / "app.js").write_text(proof_js + "\n// el.innerHTML = 'x';\n", encoding="utf-8")
        bad_gate = validate_compiled_edition(edition_dir, ast, require_proofing=True)
        assert bad_gate["ok"] is False

    def test_failed_closed_page_renders_visible_unavailable_banner(self, tmp_path: Path) -> None:
        ast = _build_sample_ast(include_failed_page=True)
        edition_dir = tmp_path / "edition-unavail"
        _render_full_edition(ast, edition_dir)
        sec_html = "\n".join(p.read_text(encoding="utf-8") for p in (edition_dir / "web" / "sections").glob("*.html"))
        assert "page-unavailable" in sec_html or "Page 3 unavailable" in sec_html

    def test_p1_to_p2_signoff_enforces_distinct_verifier_and_protects_human_text(self, tmp_path: Path) -> None:
        # Set up synthetic repo_root with books/p1p2-book/
        (tmp_path / "books" / "p1p2-book").mkdir(parents=True)
        run1_pages = [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "salutation", "Sir,", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "body", "AI OCR typo: Induftry."),
                    make_block("p0001-b0003", 1, "signature", "NEWTON.", alignment="right"),
                ],
                printed_folio="1",
            )
        ]

        # P1 volunteer Alice fixes typo to diplomatic 'Induſtry.' and signs off p1_proofed
        p1_proposal = {
            "version": "correction-v2",
            "book_id": "p1p2-book",
            "reviewer": "alice_p1",
            "corrections": [
                {
                    "correction_id": "c-001",
                    "page_number": 1,
                    "block_id": "p0001-b0002",
                    "op": "set_text",
                    "replacement_tagged_text": "Human diplomatic fix: Induſtry.",
                    "reviewer": "alice_p1",
                    "source": "human",
                }
            ],
            "page_signoff": {
                "page_number": 1,
                "status": "p1_proofed",
                "reviewer": "alice_p1",
            },
        }
        p1_path = tmp_path / "p1.json"
        p1_path.write_text(json.dumps(p1_proposal), encoding="utf-8")
        res1 = intake_proposal("p1p2-book", p1_path, repo_root=tmp_path, pages=run1_pages)
        assert res1.get("ok", True) is True

        # Self-verification attempt by SAME user 'alice_p1' for P2 'verified' MUST fail/reject!
        same_user_p2 = {
            "version": "correction-v2",
            "book_id": "p1p2-book",
            "reviewer": "alice_p1",
            "corrections": [],
            "page_signoff": {
                "page_number": 1,
                "status": "verified",
                "reviewer": "alice_p1",
                "p1_reviewer": "alice_p1",
            },
        }
        bad_p2_path = tmp_path / "bad_p2.json"
        bad_p2_path.write_text(json.dumps(same_user_p2), encoding="utf-8")
        with pytest.raises((ValueError, RuntimeError)):
            res_bad = intake_proposal("p1p2-book", bad_p2_path, repo_root=tmp_path, pages=run1_pages)
            if isinstance(res_bad, dict) and res_bad.get("ok") is False:
                raise ValueError("Rejected self-verification as expected")

        # Distinct verifier 'bob_p2' succeeds!
        valid_p2 = {
            "version": "correction-v2",
            "book_id": "p1p2-book",
            "reviewer": "bob_p2",
            "corrections": [],
            "page_signoff": {
                "page_number": 1,
                "status": "verified",
                "reviewer": "bob_p2",
                "p1_reviewer": "alice_p1",
            },
        }
        ok_p2_path = tmp_path / "ok_p2.json"
        ok_p2_path.write_text(json.dumps(valid_p2), encoding="utf-8")
        intake_proposal("p1p2-book", ok_p2_path, repo_root=tmp_path, pages=run1_pages)

        # Now simulate a SUBSEQUENT AI model re-run that tries to emit different text OR a machine correction!
        machine_attempt = {
            "version": "correction-v2",
            "book_id": "p1p2-book",
            "generated_by": "verify-hotspots",
            "corrections": [
                {
                    "correction_id": "m-999",
                    "page_number": 1,
                    "block_id": "p0001-b0002",
                    "op": "set_text",
                    "replacement_tagged_text": "Machine overwrite attempt: Industry.",
                    "source": "machine",
                }
            ],
        }
        m_path = tmp_path / "machine.json"
        m_path.write_text(json.dumps(machine_attempt), encoding="utf-8")
        try:
            intake_proposal("p1p2-book", m_path, repo_root=tmp_path, pages=run1_pages)
        except (ValueError, RuntimeError):
            pass

        rerun_ai_pages = [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "salutation", "Sir,", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "body", "AI OCR typo: Induftry."),
                    make_block("p0001-b0003", 1, "signature", "NEWTON.", alignment="right"),
                ],
                printed_folio="1",
            )
        ]
        compiled = compile_collection_ast(
            rerun_ai_pages,
            book_id="p1p2-book",
            title="Newton Test",
            repo_root=tmp_path,
        )
        body_texts = [b.plain_text for ltr in compiled.letters for b in ltr.blocks if b.type == "body"]
        assert any("Human diplomatic fix: Induſtry." in t for t in body_texts), (
            f"Human-verified text was overwritten or lost! Got: {body_texts}"
        )

        # Verify EDITION_REPORT.md reflects Round P2 Verified count from ast.proof_summary
        ed_dir = tmp_path / "p1p2-edition"
        _render_full_edition(compiled, ed_dir)
        report_md = (ed_dir / "EDITION_REPORT.md").read_text(encoding="utf-8")
        assert "Round P2 Verified**: 1 page(s)" in report_md


def test_cross_page_paragraph_coalescing_and_heading_dedup(tmp_path: Path) -> None:
    from lanterns.epistolary.compiler import compile_collection_ast
    from lanterns.validation import validate_compiled_edition

    p1 = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "heading", "LETTERS", heading_level=1),
            make_block("p0001-b0002", 1, "heading", "FROM", heading_level=2),
            make_block("p0001-b0003", 1, "heading", "A CAMP", heading_level=1),
            make_block("p0001-b0004", 1, "letter_header", "LETTER I", epistolary_transition="starts_new_letter"),
            make_block(
                "p0001-b0005",
                1,
                "body",
                "They reigned<sup>1</sup> formerly at",
                continues_to_next=True,
            ),
            make_block("p0001-b0006", 1, "footnote", "<sup>1</sup> First note.", note_label="1"),
        ],
        printed_folio="9",
    )
    p2 = make_page(
        2,
        [
            make_block("p0002-b0001", 2, "running_header", "10 LETTERS FROM A CAMP"),
            make_block(
                "p0002-b0002",
                2,
                "body",
                "Biana,<sup>1</sup> and possessed extensive territories.",
                continues_from_prev=True,
            ),
            make_block("p0002-b0003", 2, "signature", "THE AUTHOR.", alignment="right"),
            make_block("p0002-b0004", 2, "footnote", "<sup>1</sup> Second note.", note_label="1"),
        ],
        printed_folio="10",
    )
    ast = compile_collection_ast([p1, p2], book_id="join-book", title="Join Test")
    assert len(ast.sections) == 1
    assert ast.sections[0].title_plain == "LETTERS FROM A CAMP"

    ed_dir = tmp_path / "join-edition"
    _render_full_edition(ast, ed_dir)
    gate = validate_compiled_edition(ed_dir, ast, require_proofing=True)
    assert gate["ok"] is True, gate["errors"]

    md_text = (ed_dir / "markdown" / "join-book.md").read_text(encoding="utf-8")
    assert "## LETTERS FROM A CAMP" in md_text
    assert "### LETTERS\n" not in md_text
    assert "formerly at Biana,[^fn-p0002-1] and possessed" in md_text
    assert "[p. 10]" not in md_text
    assert "reigned[^fn-p0001-1] formerly" in md_text

    ltr_html = (ed_dir / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
    assert "10 LETTERS FROM A CAMP" not in ltr_html
    assert 'id="page-2"' in ltr_html
    assert ltr_html.count('class="archival-block block-body') == 1


def test_cross_page_coalescing_across_type_drift_and_illustration_plate(tmp_path: Path) -> None:
    from lanterns.epistolary.compiler import compile_collection_ast

    pages = [
        make_page(
            14,
            [
                make_block("p0014-b0001", 14, "heading", "PREFACE", heading_level=1),
                make_block(
                    "p0014-b0002",
                    14,
                    "editorial",
                    "who, in literature and",
                    continues_to_next=True,
                ),
            ],
            printed_folio="vi",
        ),
        make_page(
            15,
            [
                make_block(
                    "p0015-b0001",
                    15,
                    "body",
                    "friendship, made use of guest and friend.",
                    continues_from_prev=True,
                ),
            ],
            printed_folio="vii",
        ),
        make_page(
            16,
            [
                make_block(
                    "p0016-b0001",
                    16,
                    "body",
                    "Alamgir was a new indented paragraph.",
                    alignment="indented",
                    continues_from_prev=True,
                ),
            ],
            printed_folio="viii",
        ),
        make_page(
            44,
            [
                make_block("p0044-b0001", 44, "letter_header", "LETTER I", epistolary_transition="starts_new_letter"),
                make_block(
                    "p0044-b0002",
                    44,
                    "body",
                    "make a few false pro-",
                    continues_to_next=True,
                ),
            ],
            printed_folio="6",
        ),
        make_page(
            45,
            [
                make_block("p0045-b0001", 45, "illustration", ""),
                make_block("p0045-b0002", 45, "caption", "Portrait plate."),
            ],
            printed_folio="7",
        ),
        make_page(
            46,
            [
                make_block(
                    "p0046-b0001",
                    46,
                    "editorial",
                    "mises to lure them back.",
                    continues_from_prev=True,
                ),
                make_block("p0046-b0002", 46, "signature", "&c. &c.", alignment="right"),
            ],
            printed_folio="8",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="drift-plate-book", title="Drift Plate Test")
    assert len(ast.letters) == 1
    assert ast.letters[0].metadata.letter_number_label == "I"
    assert ast.letters[0].metadata.sender_display is None

    ed_dir = tmp_path / "drift-edition"
    _render_full_edition(ast, ed_dir)
    md_text = (ed_dir / "markdown" / "drift-plate-book.md").read_text(encoding="utf-8")
    assert "literature and friendship, made use" in md_text
    assert "guest and friend.\n\nAlamgir was a new indented paragraph." in md_text
    assert "false promises to lure them back." in md_text
    assert "[p. vii]" not in md_text
    assert "[p. viii]" not in md_text
    assert "[p. 8]" not in md_text

    letters_idx = json.loads((ed_dir / "letters" / "index.json").read_text(encoding="utf-8"))
    assert letters_idx["letters"][0]["header_label"] == "LETTER I"
    ltr_html = (ed_dir / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
    assert '<h1 class="block-heading">LETTER I</h1>' in ltr_html
    assert "— → —" not in (ed_dir / "letters" / "index.html").read_text(encoding="utf-8")


def test_cross_page_blockquote_prose_coalescing_and_same_page_guard(tmp_path: Path) -> None:
    from lanterns.renderers.html_utils import coalesce_continued_blocks

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "LETTER I", epistolary_transition="starts_new_letter"),
                make_block(
                    "p0001-b0002",
                    1,
                    "body",
                    "until they reach home. And",
                    continues_to_next=True,
                ),
            ],
            printed_folio="1",
        ),
        make_page(
            2,
            [
                make_block(
                    "p0002-b0001",
                    2,
                    "blockquote",
                    "they shall arrive in safety.",
                    alignment="indented",
                    continues_from_prev=True,
                ),
            ],
            printed_folio="2",
        ),
        make_page(
            3,
            [
                make_block(
                    "p0003-b0001",
                    3,
                    "blockquote",
                    "she pleaded that her grand-",
                    alignment="indented",
                    continues_to_next=True,
                ),
            ],
            printed_folio="3",
        ),
        make_page(
            4,
            [
                make_block(
                    "p0004-b0001",
                    4,
                    "editorial",
                    "mother agreed to wait.",
                    continues_from_prev=True,
                ),
                make_block("p0004-b0002", 4, "signature", "S.", alignment="right"),
            ],
            printed_folio="4",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="bq-coalesce-book", title="Blockquote Coalesce Test")
    assert len(ast.letters) == 1

    ed_dir = tmp_path / "bq-edition"
    _render_full_edition(ast, ed_dir)
    gate = validate_compiled_edition(ed_dir, ast, require_proofing=True)
    assert gate["ok"] is True, gate["errors"]

    md_text = (ed_dir / "markdown" / "bq-coalesce-book.md").read_text(encoding="utf-8")
    assert "until they reach home. And they shall arrive in safety." in md_text
    assert "\n> " not in md_text.split("in safety.", 1)[0]
    assert "\n\n> she pleaded that her grandmother agreed to wait." in md_text

    ltr_html = (ed_dir / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
    assert "<blockquote" not in ltr_html.split("in safety.", 1)[0]
    assert ltr_html.count("block-body") == 1
    assert ltr_html.count("block-blockquote") == 1
    assert "until they reach home. And" in ltr_html
    assert "they shall arrive in safety." in ltr_html
    assert "she pleaded that her grandmother" in ltr_html
    assert "agreed to wait." in ltr_html
    ltr_md = (ed_dir / "letters" / f"{ast.letters[0].slug}.md").read_text(encoding="utf-8")
    assert "until they reach home. And they shall arrive in safety." in ltr_md
    assert "\n\n> she pleaded that her grandmother agreed to wait." in ltr_md

    same_page_blocks = [
        make_block("p0005-b0001", 5, "body", "first half", continues_to_next=True),
        make_block(
            "p0005-b0002",
            5,
            "blockquote",
            "second half",
            alignment="indented",
            continues_from_prev=True,
        ),
    ]
    merged_same_page, _ = coalesce_continued_blocks(same_page_blocks, {})
    assert len(merged_same_page) == 2


def test_markdown_multiline_headings_blockquotes_and_list_items(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block(
                    "p0001-b0001",
                    1,
                    "heading",
                    "PART ONE\nRECORDS",
                    heading_level=1,
                    line_breaks_preserved=True,
                ),
                make_block(
                    "p0001-b0002",
                    1,
                    "letter_header",
                    "ORDER FOR THE INSERTION OF\nAN INTERCALARY MONTH\nIN THE CALENDAR.",
                    epistolary_transition="starts_new_letter",
                    alignment="center",
                    line_breaks_preserved=True,
                ),
                make_block(
                    "p0001-b0003",
                    1,
                    "heading",
                    "<b>PART ONE\nDOCUMENTS</b>",
                    heading_level=2,
                    alignment="center",
                    line_breaks_preserved=True,
                ),
                make_block("p0001-b0004", 1, "body", "First sentence of the dispatch."),
                make_block(
                    "p0001-b0005",
                    1,
                    "blockquote",
                    "Quoted line one\nQuoted line two",
                    alignment="indented",
                    line_breaks_preserved=True,
                ),
                make_block(
                    "p0001-b0006",
                    1,
                    "epigraph",
                    "Epigraph line one\nEpigraph line two",
                    alignment="center",
                    line_breaks_preserved=True,
                ),
                make_block(
                    "p0001-b0007",
                    1,
                    "list_item",
                    "Item one line one\nItem one line two",
                    line_breaks_preserved=True,
                ),
                make_block("p0001-b0008", 1, "signature", "S.", alignment="right"),
            ],
            printed_folio="1",
        )
    ]
    ast = compile_collection_ast(pages, book_id="multiline-md-book", title="Multiline Markdown Test")
    assert len(ast.letters) == 1

    ed_dir = tmp_path / "multiline-md-edition"
    _render_full_edition(ast, ed_dir)
    gate = validate_compiled_edition(ed_dir, ast, require_proofing=True)
    assert gate["ok"] is True, gate["errors"]

    md_text = (ed_dir / "markdown" / "multiline-md-book.md").read_text(encoding="utf-8")
    assert "## PART ONE RECORDS\n" in md_text
    assert "#### ORDER FOR THE INSERTION OF<br />AN INTERCALARY MONTH<br />IN THE CALENDAR.\n" in md_text
    assert "##### **PART ONE<br />DOCUMENTS**\n" in md_text
    assert "\nAN INTERCALARY MONTH" not in md_text
    assert "\nDOCUMENTS**" not in md_text
    assert "> Quoted line one  \n> Quoted line two\n" in md_text
    assert "> Epigraph line one  \n> Epigraph line two\n" in md_text
    assert "- Item one line one  \n  Item one line two\n" in md_text

    ltr_md = (ed_dir / "letters" / f"{ast.letters[0].slug}.md").read_text(encoding="utf-8")
    assert "# ORDER FOR THE INSERTION OF<br />AN INTERCALARY MONTH<br />IN THE CALENDAR.\n" in ltr_md
    assert "### **PART ONE<br />DOCUMENTS**\n" in ltr_md
    assert "> Quoted line one  \n> Quoted line two\n" in ltr_md
    assert "> Epigraph line one  \n> Epigraph line two\n" in ltr_md

    ltr_html = (ed_dir / "letters" / f"{ast.letters[0].slug}.html").read_text(encoding="utf-8")
    sec_html = "\n".join(p.read_text(encoding="utf-8") for p in (ed_dir / "web" / "sections").glob("*.html"))
    expected_br = "ORDER FOR THE INSERTION OF<br />\nAN INTERCALARY MONTH<br />\nIN THE CALENDAR."
    assert expected_br in ltr_html
    assert expected_br in sec_html


def test_phase_a3_proof_overlay_integrity_and_unmatched_findings(tmp_path: Path) -> None:
    from lanterns.core.paths import RepoPaths
    from lanterns.extraction.proof_overlay import (
        apply_corrections_and_proof_overlay,
        load_book_corrections,
        load_proof_ledger,
        record_page_proof,
        save_book_corrections,
    )

    repo = RepoPaths.from_root(tmp_path)
    orig_blk = make_block("p0001-b0001", 1, "body", "Original AI text.")
    human_blk = make_block("p0001-b0001", 1, "body", "Sacred human verified ink.")
    p1_drift = make_page(1, [orig_blk]).model_copy(update={"source_page_sha256": "new-dpi-hash"})
    p2_missing_snap = make_page(2, [make_block("p0002-b0001", 2, "body", "Page two.")])

    # 1. DPI/hash drift keeps human protection & snapshot restoration, surfaces scan_hash_mismatches;
    # missing accepted_blocks records unrestored_human_snapshots and excludes page from verified_ratio.
    ledger = {
        "version": "proof-ledger-v2",
        "book_id": "overlay-a3",
        "pages": {
            "1": {
                "page_number": 1,
                "status": "verified",
                "signoff_method": "human",
                "p1_reviewer_id": "alice",
                "p2_verifier_id": "bob",
                "source_page_sha256": "old-dpi-hash",
                "attestation": {"accepted_blocks": [human_blk.model_dump(mode="json")], "applied_correction_ids": []},
            },
            "2": {
                "page_number": 2,
                "status": "verified",
                "signoff_method": "human",
                "p1_reviewer_id": "alice",
                "p2_verifier_id": "bob",
                "source_page_sha256": p2_missing_snap.source_page_sha256,
                "attestation": {"applied_correction_ids": []},
            },
        },
    }
    machine_corr = {
        "correction_id": "m-over",
        "page_number": 1,
        "block_id": "p0001-b0001",
        "op": "set_text",
        "replacement_tagged_text": "Machine clobber",
        "source": "machine",
    }
    out_pages, summary = apply_corrections_and_proof_overlay(
        [p1_drift, p2_missing_snap],
        book_id="overlay-a3",
        repo_root=tmp_path,
        corrections=[machine_corr],
        proof_ledger=ledger,
    )
    assert out_pages[0].blocks[0].plain_text == "Sacred human verified ink."
    assert summary["skipped_human_protected"] == 1
    assert summary["scan_hash_mismatches"] == [1]
    assert summary["unrestored_human_snapshots"] == [2]
    assert summary["verified"] == 1
    assert summary["verified_ratio"] == 0.5

    # 2. Multi-file deduplication prefers human over machine
    save_book_corrections(
        "overlay-a3",
        [{"correction_id": "c-dup", "page_number": 2, "block_id": "p0002-b0001", "op": "set_text", "replacement_tagged_text": "Machine", "source": "machine"}],
        filename="01_machine.json",
        repo_root=tmp_path,
    )
    save_book_corrections(
        "overlay-a3",
        [{"correction_id": "c-dup", "page_number": 2, "block_id": "p0002-b0001", "op": "set_text", "replacement_tagged_text": "Human", "source": "human"}],
        filename="02_human.json",
        repo_root=tmp_path,
    )
    deduped = load_book_corrections("overlay-a3", repo_root=tmp_path)
    assert len(deduped) == 1 and deduped[0]["replacement_tagged_text"] == "Human"

    # 3. Reject spoofed p1_reviewer_hint with no prior human P1, reject verified->p1_proofed downgrade,
    # carry forward accepted_blocks when pages=None, and do not bake unmatched correction IDs
    repo.book_dir("signoff-a3").mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError):
        record_page_proof(
            "signoff-a3",
            page=p2_missing_snap,
            reviewer="bob",
            status="verified",
            proposal_sha256="a" * 64,
            p1_reviewer_hint="spoofed_alice",
            repo_root=tmp_path,
        )

    record_page_proof(
        "signoff-a3",
        page=make_page(1, [human_blk]),
        reviewer="alice",
        status="p1_proofed",
        proposal_sha256="b" * 64,
        repo_root=tmp_path,
    )
    p2_prop = {
        "version": "correction-v2",
        "book_id": "signoff-a3",
        "reviewer": "bob",
        "corrections": [
            {
                "correction_id": "c-unmatched-99",
                "page_number": 1,
                "block_id": "p0001-nonexistent",
                "anchor_text": "Text completely absent from page",
                "op": "set_text",
                "replacement_tagged_text": "Should not bake",
                "source": "human",
            }
        ],
        "page_signoff": {"page_number": 1, "status": "verified", "reviewer": "bob"},
    }
    p2_path = tmp_path / "p2_signoff.json"
    p2_path.write_text(json.dumps(p2_prop), encoding="utf-8")
    intake_proposal("signoff-a3", p2_path, repo_root=tmp_path, pages=None)
    saved_ledger = load_proof_ledger("signoff-a3", repo_root=tmp_path)
    rec1 = saved_ledger["pages"]["1"]
    assert rec1["attestation"].get("accepted_blocks"), "P2 signoff with pages=None dropped P1 accepted_blocks!"
    assert "c-unmatched-99" not in (rec1["attestation"].get("applied_correction_ids") or [])

    with pytest.raises(ValueError):
        record_page_proof(
            "signoff-a3",
            page=make_page(1, [human_blk]),
            reviewer="charlie",
            status="p1_proofed",
            proposal_sha256="c" * 64,
            repo_root=tmp_path,
        )

    # 4. Unmatched correction and unrestored snapshot surface as compile_collection_ast findings
    ast_warn = compile_collection_ast(
        [p2_missing_snap],
        book_id="warn-a3",
        repo_root=tmp_path,
        corrections=[p2_prop["corrections"][0]],
        proof_ledger={
            "version": "proof-ledger-v2",
            "book_id": "warn-a3",
            "pages": {"2": ledger["pages"]["2"]},
        },
        structure_plan={},
    )
    codes = {f.code for f in ast_warn.findings}
    assert "unmatched_correction" in codes
    assert "unrestored_human_snapshot" in codes


def test_phase_a5_epub_standard_ebooks_craft_zero_inline_style_and_tei_relaxng(tmp_path: Path) -> None:
    """Stage A5a: Standard Ebooks EPUB 3.3 craft, zero inline style, CC BY 4.0, FIFO table footnotes, and TEI P5."""
    import io
    from PIL import Image
    from lanterns.renderers.html_utils import READER_STRICT_CSP

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "heading", "INTRODUCTION", heading_level=1),
                make_block("p0001-b0002", 1, "editorial", "Archival preface with Søren, Łódź, and Đurić."),
            ],
            printed_folio="i",
        ),
        make_page(
            2,
            [
                make_block("p0002-b0001", 2, "heading", "CORRESPONDENCE", heading_level=1),
                make_block(
                    "p0002-b0002",
                    2,
                    "letter_header",
                    "LETTER I",
                    epistolary_transition="starts_new_letter",
                    alignment="center",
                ),
                make_block("p0002-b0003", 2, "salutation", "My dear friend,"),
                make_block(
                    "p0002-b0004",
                    2,
                    "body",
                    "Opening paragraph continues",
                    continues_to_next=True,
                ),
            ],
            printed_folio="1",
        ),
        make_page(
            3,
            [
                make_block(
                    "p0003-b0001",
                    3,
                    "body",
                    "across the leaf turn inside an enclosure.",
                    continues_from_prev=True,
                    continues_to_next=False,
                ),
                make_block(
                    "p0003-b0002",
                    3,
                    "verse",
                    "Stanza one line one\nStanza one line two\n\nStanza two line one\nStanza two line two",
                    line_breaks_preserved=True,
                ),
                make_block("p0003-b0003", 3, "table_caption", "Expenses Account"),
                make_block(
                    "p0003-b0004",
                    3,
                    "table_row",
                    "Item | Amount",
                    table_role="header",
                    cells=[TableCell(text="Item"), TableCell(text="Amount")],
                ),
                make_block(
                    "p0003-b0005",
                    3,
                    "table_row",
                    "Paper<fnref>1</fnref> | Ink<fnref>1</fnref>",
                    table_role="body",
                    cells=[TableCell(text="Paper<fnref>1</fnref>"), TableCell(text="Ink<fnref>1</fnref>")],
                ),
                make_block("p0003-b0006", 3, "margin_note", "1849 ledger", bbox=[840, 420, 960, 460]),
                make_block("p0003-b0007", 3, "footnote", "1 Table note alpha.", note_label="1"),
                make_block("p0003-b0008", 3, "footnote", "1 Table note beta.", note_label="1"),
            ],
            printed_folio="2",
        ),
        make_page(
            4,
            [
                make_block(
                    "p0004-b0001",
                    4,
                    "table_row",
                    "Quills | Seal",
                    table_role="body",
                    cells=[TableCell(text="Quills"), TableCell(text="Seal")],
                ),
                make_block(
                    "p0004-b0002",
                    4,
                    "valediction",
                    "Yours affectionately,\nRemaining ever yours,",
                    alignment="cascading",
                    line_breaks_preserved=True,
                ),
                make_block("p0004-b0003", 4, "signature", "<sc>Alice</sc>", alignment="right"),
            ],
            printed_folio="3",
        ),
        make_page(5, [], printed_folio=None, failed_closed=True, failure_reason="Missing scan leaf"),
        make_page(
            6,
            [
                make_block("p0006-b0001", 6, "letter_header", "LETTER II", epistolary_transition="starts_new_letter"),
                make_block("p0006-b0002", 6, "dateline", "30 Feb. 1849.", alignment="right", line_breaks_preserved=True),
                make_block("p0006-b0003", 6, "body", "Second letter with typographic x<sup>e</sup> marker."),
            ],
            printed_folio="5",
        ),
        make_page(
            7,
            [
                make_block("p0007-b0001", 7, "heading", "INDEX", heading_level=1),
                make_block("p0007-b0002", 7, "index_entry", "Alice, p. 3"),
            ],
            printed_folio="6",
        ),
    ]

    plan = {
        "sections": [
            {
                "kind": "frontmatter",
                "title_plain": "INTRODUCTION",
                "start_block_id": "p0001-b0001",
                "end_block_id": "p0001-b0002",
                "units": [
                    {"kind": "narrative", "start_block_id": "p0001-b0001", "end_block_id": "p0001-b0002"},
                ],
            },
            {
                "kind": "epistolary_part",
                "title_plain": "CORRESPONDENCE",
                "start_block_id": "p0002-b0001",
                "end_block_id": "p0006-b0003",
                "units": [
                    {"kind": "editorial_bridge", "start_block_id": "p0002-b0001", "end_block_id": "p0002-b0001"},
                    {"kind": "letter", "start_block_id": "p0002-b0002", "end_block_id": "p0004-b0003"},
                    {"kind": "letter", "start_block_id": "p0006-b0001", "end_block_id": "p0006-b0003"},
                ],
            },
            {
                "kind": "backmatter",
                "title_plain": "INDEX",
                "start_block_id": "p0007-b0001",
                "end_block_id": "p0007-b0002",
                "units": [
                    {"kind": "apparatus", "start_block_id": "p0007-b0001", "end_block_id": "p0007-b0002"},
                ],
            },
        ]
    }
    ast = compile_collection_ast(
        pages,
        book_id="a5-craft-sample",
        title="Letters & Essays of an Antiquary",
        collection="world-correspondence",
        author_or_editor="Dr. Sample Editor",
        year=1888,
        structure_plan=plan,
    )
    ast.archive_id = "samplearchive"
    # Attach ChildSpan spanning coalesced opening paragraph (p0002-b0004 + p0003-b0001) + verse
    ltr1 = ast.letters[0]
    p2_b4 = next(b for b in ltr1.blocks if b.block_id == "p0002-b0004")
    p3_b1 = next(b for b in ltr1.blocks if b.block_id == "p0003-b0001")
    ltr1.children.append(
        ChildSpan(
            child_id="enc-1",
            kind="enclosure",
            start_anchor=make_boundary_anchor(p2_b4),
            end_anchor=make_boundary_anchor(p3_b1),
            block_ids=["p0002-b0004", "p0003-b0001"],
            title="Enclosed Note",
            senders=[CorrespondentRef(name="Colleague", kind="person")],
            date_raw="1849",
            date_iso="1849",
        )
    )
    # Attach two distinct footnotes both labeled "1" referenced by p0003-b0005, plus malformed date on letter 2
    ast.footnotes = {
        "fn-p0003-1a": FootnoteItem(
            footnote_id="fn-p0003-1a",
            label="1",
            origin_page=3,
            block_ids=["p0003-b0007"],
            tagged_text="Table note alpha.",
            plain_text="Table note alpha.",
            referenced_in_block_ids=["p0003-b0005"],
            referenced_in_letter_ids=[ltr1.letter_id],
        ),
        "fn-p0003-1b": FootnoteItem(
            footnote_id="fn-p0003-1b",
            label="1",
            origin_page=3,
            block_ids=["p0003-b0008"],
            tagged_text="Table note beta.",
            plain_text="Table note beta.",
            referenced_in_block_ids=["p0003-b0005"],
            referenced_in_letter_ids=[ltr1.letter_id],
        ),
    }
    ltr1.footnote_ids = ["fn-p0003-1a", "fn-p0003-1b"]
    ast.sections[1].footnote_ids = ["fn-p0003-1a", "fn-p0003-1b"]
    ast.letters[1].metadata.date_iso = "1849-02-30"

    assert "'unsafe-inline'" not in READER_STRICT_CSP

    ed_dir = tmp_path / "edition"
    render_complete_edition(ast, ed_dir, include_proofing=True)

    # Zero inline style= anywhere in Web or Letters HTML
    for html_path in [
        *list((ed_dir / "web").glob("*.html")),
        *list((ed_dir / "web" / "sections").glob("*.html")),
        *list((ed_dir / "letters").glob("*.html")),
    ]:
        txt = html_path.read_text(encoding="utf-8")
        assert 'style="' not in txt, f"Inline style found in {html_path}"

    # Web table with intervening margin_note stays a single table; cell footnotes link to distinct targets
    sec_web_html = sorted((ed_dir / "web" / "sections").glob("sec-*.html"))[1].read_text(encoding="utf-8")
    assert sec_web_html.count('<table class="archival-table">') == 1
    assert 'href="#fn-p0003-1a"' in sec_web_html
    assert 'href="#fn-p0003-1b"' in sec_web_html
    assert '<div class="enclosure-span">' in sec_web_html

    # Web search index & JS enhancements
    search_json = (ed_dir / "web" / "search_index.json").read_text(encoding="utf-8")
    assert "table note beta" in search_json
    reader_js = (ed_dir / "web" / "reader.js").read_text(encoding="utf-8")
    assert ".jpg" in reader_js and ".webp" in reader_js
    assert "ø" in reader_js or "\\u00f8" in reader_js
    assert "ł" in reader_js or "\\u0142" in reader_js
    letters_js = (ed_dir / "letters" / "letters.js").read_text(encoding="utf-8")
    assert ".catch(function () {})" not in letters_js
    assert "ø" in letters_js or "\\u00f8" in letters_js

    # EPUB 3.3 Standard Ebooks craft checks
    epub_path = ed_dir / "epub" / "a5-craft-sample.epub"
    epub_ns = "{http://www.idpf.org/2007/ops}type"
    with zipfile.ZipFile(epub_path, "r") as zf:
        names = set(zf.namelist())
        for req in ("OEBPS/cover.png", "OEBPS/cover.xhtml", "OEBPS/titlepage.xhtml", "OEBPS/colophon.xhtml"):
            assert req in names, f"Missing {req} in EPUB"
        cover_img = Image.open(io.BytesIO(zf.read("OEBPS/cover.png")))
        assert cover_img.size == (1400, 2100)

        for name in names:
            if name.endswith((".xhtml", ".opf")):
                raw = zf.read(name).decode("utf-8")
                assert "CC0 1.0" not in raw, f"Legacy CC0 found in {name}"
                if name.endswith(".xhtml"):
                    assert 'style="' not in raw, f"Inline style found in EPUB {name}"

        opf_raw = zf.read("OEBPS/content.opf").decode("utf-8")
        assert "CC BY 4.0" in opf_raw
        assert "<dc:publisher>" in opf_raw
        assert "<dc:source>" in opf_raw
        assert "<dc:description>" in opf_raw
        assert 'properties="cover-image"' in opf_raw
        assert "relators" in opf_raw or 'scheme="marc:relators"' in opf_raw

        col_raw = zf.read("OEBPS/colophon.xhtml").decode("utf-8")
        assert "CC BY 4.0" in col_raw
        assert 'epub:type="colophon"' in col_raw
        assert 'epub:type="cover"' in zf.read("OEBPS/cover.xhtml").decode("utf-8")
        assert 'epub:type="titlepage"' in zf.read("OEBPS/titlepage.xhtml").decode("utf-8")

        nav_tree = ET.fromstring(zf.read("OEBPS/nav.xhtml"))
        landmarks = [
            el for el in nav_tree.iter() if el.tag.endswith("nav") and "landmarks" in el.attrib.get(epub_ns, "").split()
        ]
        assert landmarks, "Missing <nav epub:type='landmarks'> in nav.xhtml"
        toc_nav = next(
            el for el in nav_tree.iter() if el.tag.endswith("nav") and "toc" in el.attrib.get(epub_ns, "").split()
        )
        nested_ol = [el for el in toc_nav.findall(".//{http://www.w3.org/1999/xhtml}li/{http://www.w3.org/1999/xhtml}ol")]
        assert nested_ol, "Letters should be nested under section <li> in toc"

        sec_names = sorted(n for n in names if n.startswith("OEBPS/sec-") and n.endswith(".xhtml"))
        assert len(sec_names) == 3
        front_xhtml = zf.read(sec_names[0]).decode("utf-8")
        main_sec = sec_names[1]
        back_xhtml = zf.read(sec_names[2]).decode("utf-8")
        assert 'epub:type="frontmatter"' in front_xhtml
        assert 'epub:type="backmatter"' in back_xhtml

        main_tree = ET.fromstring(zf.read(main_sec))
        # Empty TTS-safe pagebreaks and never inside <td>/<th>
        for el in main_tree.iter():
            if "pagebreak" in el.attrib.get(epub_ns, "").split():
                assert not (el.text or "").strip() and len(el) == 0
        for cell_tag in ("{http://www.w3.org/1999/xhtml}td", "{http://www.w3.org/1999/xhtml}th"):
            for cell in main_tree.findall(f".//{cell_tag}"):
                for sub in cell.iter():
                    assert "pagebreak" not in sub.attrib.get(epub_ns, "").split()
        assert '<div class="enclosure-span">' in zf.read(main_sec).decode("utf-8")

    # TEI P5 checks
    tei_raw = (ed_dir / "tei" / "a5-craft-sample.tei.xml").read_text(encoding="utf-8")
    assert "CC0 1.0" not in tei_raw
    assert "CC BY 4.0" in tei_raw
    assert "<encodingDesc>" in tei_raw and tei_raw.index("<encodingDesc>") < tei_raw.index("<profileDesc>")
    assert "https://archive.org/details/samplearchive" in tei_raw
    assert "<front>" in tei_raw and "<body>" in tei_raw and "<back>" in tei_raw
    assert 'cols="2" rows="3"' in tei_raw or 'cols="2"' in tei_raw
    assert '<row role="label">' in tei_raw
    assert '<lg type="stanza">' in tei_raw and tei_raw.count('<lg type="stanza">') >= 2
    assert 'when="1849-02-30"' not in tei_raw
    assert "<floatingText" in tei_raw and "Enclosed Note" in tei_raw

    # External RelaxNG + EPUBCheck 5.1.0 strict verification
    gate = validate_compiled_edition(ed_dir, ast, require_proofing=True, strict_standards=True, run_external_tools=True)
    assert gate["ok"], f"Stage A5 edition failed external compiled_gate: {gate['errors']}"


def test_multiline_footnote_line_breaks_and_tei_dateline_without_calendar_date(tmp_path: Path) -> None:
    pages = [
        make_page(
            15,
            [
                make_block("p0015-b0001", 15, "letter_header", "TO MISS HUNT", epistolary_transition="starts_new_letter"),
                make_block("p0015-b0002", 15, "dateline", "Pisa (direct to us here).", alignment="right"),
                make_block("p0015-b0003", 15, "body", "Do not forget the verses<fnref>*</fnref> we copied."),
                make_block("p0015-b0004", 15, "signature", "MARY S.", alignment="right"),
                make_block("p0015-b0005", 15, "footnote", "* Intro—\nLine 1\nLine 2", note_label="*", line_breaks_preserved=True),
            ],
            printed_folio="15",
        )
    ]
    plan = {
        "sections": [
            {
                "kind": "epistolary_part",
                "title_plain": "LETTERS",
                "start_block_id": "p0015-b0001",
                "end_block_id": "p0015-b0004",
                "units": [
                    {
                        "kind": "letter",
                        "start_block_id": "p0015-b0001",
                        "end_block_id": "p0015-b0004",
                        "senders": [{"name": "Mary Shelley", "kind": "person"}],
                        "recipients": [{"name": "Marianne Hunt", "kind": "person"}],
                        "place": "Pisa",
                        "date_iso": None,
                        "date_raw": None,
                    }
                ],
            }
        ]
    }
    ast = compile_collection_ast(
        pages,
        book_id="fn-lb-and-tei-place",
        title="Test Multiline Footnote and TEI Place",
        active_run_id="exp-fn-lb",
        structure_plan=plan,
    )
    out_dir = tmp_path / "dist"
    render_info = render_complete_edition(ast, out_dir)

    html_text = sorted((out_dir / "web" / "sections").glob("sec-*.html"))[0].read_text(encoding="utf-8")
    letter_html = next(p for p in (out_dir / "letters").glob("*.html") if p.name != "index.html").read_text(encoding="utf-8")
    md_text = Path(render_info["markdown_tei"]["markdown_path"]).read_text(encoding="utf-8")
    tei_text = Path(render_info["markdown_tei"]["tei_path"]).read_text(encoding="utf-8")

    assert "Intro—<br />\nLine 1<br />\nLine 2" in html_text
    assert "Intro—<br />\nLine 1<br />\nLine 2" in letter_html
    assert "Intro—  \n    Line 1  \n    Line 2" in md_text
    assert "Intro—<lb/>Line 1<lb/>Line 2" in tei_text
    assert "<placeName>Pisa</placeName></correspAction>" in tei_text
    assert "(direct to us here).</date>" not in tei_text


def test_letters_catalog_uses_script_labels_while_preserving_filter_id_and_json_key(tmp_path: Path) -> None:
    from lanterns.epistolary.compiler import compile_collection_ast
    from lanterns.renderers.render_letters import render_letters_edition

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Plain café text."),
            ],
        )
    ]
    ast = compile_collection_ast(pages, book_id="script-label-test", title="Script Label Test")
    out_dir = tmp_path / "ed"
    render_letters_edition(ast, out_dir, has_book_web=False, has_proofing=False)

    idx_html = (out_dir / "letters" / "index.html").read_text(encoding="utf-8")
    letters_js = (out_dir / "letters" / "letters.js").read_text(encoding="utf-8")
    idx_json = json.loads((out_dir / "letters" / "index.json").read_text(encoding="utf-8"))

    assert '<select id="filter-language"><option value="">All Scripts</option></select>' in idx_html
    assert "<label>Script\n" in idx_html
    assert '<th scope="col">Scripts</th>' in idx_html
    assert "All Languages" not in idx_html
    assert '<th scope="col">Languages</th>' not in idx_html
    assert '"All Scripts"' in letters_js
    assert '"All Languages"' not in letters_js
    assert "languages" in idx_json["letters"][0]

