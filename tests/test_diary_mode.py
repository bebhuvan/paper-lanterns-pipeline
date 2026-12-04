"""End-to-end tests for Diary & Mixed genre support across Pass 2, Compiler, Renderers, and Gates."""

from __future__ import annotations

import json
from pathlib import Path

from lanterns.core.config import BookConfig, CollectionConfig
from lanterns.core.genre_ui import get_genre_ui
from lanterns.core.models import BlockIR, PageIR
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.extraction.structure_pass import (
    _build_header_footnote_glosses,
    build_unit_skeleton,
)
from lanterns.renderers import render_complete_edition
from lanterns.validation.compiled_gate import validate_compiled_edition
from lanterns.validation.validators import run_ast_validators


def _mk_block(
    page: int,
    idx: int,
    btype: str,
    text: str,
    *,
    note_label: str | None = None,
    folio: str | None = None,
) -> BlockIR:
    return BlockIR(
        block_id=f"p{page:04d}-b{idx:04d}",
        page_number=page,
        reading_order=idx - 1,
        printed_folio=folio or str(page),
        type=btype,  # type: ignore[arg-type]
        bbox=[100, idx * 80, 900, idx * 80 + 60],
        tagged_text=text,
        plain_text=text.replace("<i>", "").replace("</i>", "").replace("<fnref>1</fnref>", "1"),
        note_label=note_label,
    )


def test_historical_diaries_collection_genre_inheritance(tmp_path: Path) -> None:
    coll = CollectionConfig.load("historical-diaries")
    assert coll.genre == "diary"
    assert get_genre_ui("diary").dir_name == "entries"
    assert get_genre_ui("epistolary").dir_name == "letters"

    # Book inheriting collection genre when `genre` omitted from book.toml
    bdir = tmp_path / "books" / "sample-diary"
    bdir.mkdir(parents=True)
    (tmp_path / "collections").mkdir()
    (tmp_path / "collections" / "historical-diaries.toml").write_text(
        'slug = "historical-diaries"\ntitle = "Historical Diaries"\ngenre = "diary"\n',
        encoding="utf-8",
    )
    (bdir / "book.toml").write_text(
        '[book]\nbook_id = "sample-diary"\ntitle = "Sample Diary"\ncollection = "historical-diaries"\n',
        encoding="utf-8",
    )
    from lanterns.core.paths import RepoPaths

    cfg = BookConfig.load("sample-diary", paths=RepoPaths.from_root(tmp_path))
    assert cfg.genre == "diary"


def test_pass2_running_header_year_gloss_and_run_in_date_not_compressed() -> None:
    pages = [
        PageIR(
            page_number=115,
            printed_folio="115",
            blocks=[
                _mk_block(115, 1, "running_header", "1862] A FORWARD MOVEMENT"),
                _mk_block(115, 2, "body", "First paragraph continuing previous entry."),
                _mk_block(115, 3, "body", "Second interior paragraph."),
                _mk_block(115, 4, "body", "<i>September 8, Monday.</i> Less sensation and fewer rumors."),
                _mk_block(115, 5, "body", "Fourth paragraph in new entry."),
            ],
        )
    ]
    glosses = _build_header_footnote_glosses(pages)
    assert "[hdr: 1862] A FORWARD MOVEMENT]" in glosses["p0115-b0002"]

    content_blocks = [b for b in pages[0].blocks if b.type != "running_header"]
    skel = "\n".join(build_unit_skeleton(content_blocks, glosses))
    assert "p0115-b0004" in skel
    assert "September 8, Monday." in skel


def test_diary_compile_render_and_validate_end_to_end(tmp_path: Path) -> None:
    pages = [
        PageIR(
            page_number=1,
            printed_folio="1",
            blocks=[
                _mk_block(1, 1, "running_header", "1862] DIARY OF GIDEON WELLES"),
                _mk_block(1, 2, "heading", "CHAPTER I — 1862"),
                _mk_block(1, 3, "body", "<i>September 8, Monday.</i> Less sensation and fewer rumors today.<fnref>1</fnref>"),
                _mk_block(1, 4, "body", "Evening. The cabinet met at seven to review dispatches."),
                _mk_block(1, 5, "footnote", "1. Secretary of the Navy under President Lincoln.", note_label="1"),
            ],
        ),
        PageIR(
            page_number=2,
            printed_folio="2",
            blocks=[
                _mk_block(2, 1, "running_header", "1862] DIARY OF GIDEON WELLES"),
                _mk_block(2, 2, "dateline", "September 9, Tuesday."),
                _mk_block(2, 3, "body", "Clear morning in Washington. News arrived from Maryland."),
            ],
        ),
    ]
    structure_plan = {
        "schema_version": "1.0.0",
        "book_id": "test-diary-1911",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "chapter",
                "title_plain": "CHAPTER I — 1862",
                "start_block_id": "p0001-b0002",
                "end_block_id": "p0002-b0003",
                "units": [
                    {
                        "unit_id": "unit-0001",
                        "kind": "apparatus",
                        "start_block_id": "p0001-b0002",
                        "end_block_id": "p0001-b0002",
                    },
                    {
                        "unit_id": "unit-0002",
                        "kind": "diary_entry",
                        "start_block_id": "p0001-b0003",
                        "end_block_id": "p0001-b0004",
                        "date_raw": "September 8, Monday.",
                        "date_iso": "1862-09-08",
                        "place": "Washington",
                    },
                    {
                        "unit_id": "unit-0003",
                        "kind": "diary_entry",
                        "start_block_id": "p0002-b0002",
                        "end_block_id": "p0002-b0003",
                        "date_raw": "September 9, Tuesday.",
                        "date_iso": "1862-09-09",
                    },
                ],
            }
        ],
    }

    ast = compile_collection_ast(
        pages,
        book_id="test-diary-1911",
        title="Diary of Gideon Welles",
        collection="historical-diaries",
        author_or_editor="Gideon Welles",
        year=1911,
        structure_plan=structure_plan,
        repo_root=Path.cwd(),
    )
    assert ast.genre == "diary"
    assert len(ast.letters) == 2
    assert ast.letters[0].unit_kind == "diary_entry"
    assert ast.letters[0].letter_id == "entry-0001"
    assert ast.letters[0].slug == "entry-0001-1862-09-08"
    assert ast.letters[0].footnote_ids == ["fn-p0001-1"]
    assert ast.letters[1].slug == "entry-0002-1862-09-09"

    findings = run_ast_validators(ast)
    blockers = [f for f in findings if f.severity == "blocker"]
    assert blockers == []

    ed_dir = tmp_path / "edition"
    render_complete_edition(ast, ed_dir, include_proofing=True, bundle_scans=False)

    assert (ed_dir / "entries" / "index.html").is_file()
    assert (ed_dir / "entries" / "index.json").is_file()
    assert (ed_dir / "entries" / "entry-0001-1862-09-08.html").is_file()
    assert not (ed_dir / "letters").exists()

    idx_payload = json.loads((ed_dir / "entries" / "index.json").read_text(encoding="utf-8"))
    assert idx_payload["letter_count"] == 2
    assert "Diary Entries" in (ed_dir / "entries" / "index.html").read_text(encoding="utf-8")
    assert "../entries/index.html" in (ed_dir / "web" / "index.html").read_text(encoding="utf-8")
    assert "../entries/index.html" in (ed_dir / "proofing" / "index.html").read_text(encoding="utf-8")

    tei_xml = (ed_dir / "tei" / "test-diary-1911.tei.xml").read_text(encoding="utf-8")
    assert 'type="diaryEntry"' in tei_xml

    gate = validate_compiled_edition(ed_dir, ast=ast, require_proofing=True, run_external_tools=True)
    assert gate["ok"], f"Compiled gate failed: {gate['errors']}"
