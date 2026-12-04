"""Regression tests for Wave-1 Historical Diaries + Fugger root-cause fixes (P-01..P-05)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from lanterns.core.display_text import (
    assign_header_correspondent_pair,
    parse_bibliographic_contributors,
)
from lanterns.core.models import (
    BlockIR,
    BookSection,
    CollectionAST,
    PageIR,
)
from lanterns.epistolary.structure_compile import compile_from_structure_plan, make_boundary_anchor
from lanterns.extraction.normalize import normalize_wire_to_page_ir
from lanterns.extraction.structure_pass import coalesce_phantom_plan_units
from lanterns.renderers.render_markdown_tei import render_tei_edition


def _mk_block(
    block_id: str,
    page_number: int,
    order: int,
    btype: str,
    text: str,
    *,
    continues_from_prev: bool = False,
    continues_to_next: bool = False,
    transition: str = "none",
) -> BlockIR:
    return BlockIR(
        block_id=block_id,
        page_number=page_number,
        reading_order=order,
        printed_folio=str(page_number),
        type=btype,  # type: ignore[arg-type]
        bbox=[80, 100, 900, 300],
        tagged_text=text,
        plain_text=text.replace("<unclear>", "").replace("</unclear>", ""),
        spans=[],
        alignment="left",
        epistolary_transition=transition,  # type: ignore[arg-type]
        continues_from_prev=continues_from_prev,
        continues_to_next=continues_to_next,
        provenance_provider="mock",
        provenance_model="mock",
        provenance_harness="test",
        source_page_sha256="a" * 64,
    )


def test_p01_normalize_wire_preserves_cells_text_on_non_table_row_blocks() -> None:
    wire = {
        "printed_folio": "viii",
        "page_orientation": "upright",
        "warning_codes": [],
        "blocks": [
            {
                "type": "toc_entry",
                "bbox": [130, 130, 880, 155],
                "text": "",
                "alignment": "left",
                "epistolary_transition": "none",
                "cells": [
                    {"text": "XVIII."},
                    {"text": "1880"},
                    {"text": "285"},
                ],
            },
            {
                "type": "toc_entry",
                "bbox": [130, 350, 880, 375],
                "text": "",
                "alignment": "left",
                "epistolary_transition": "none",
                "cells": [
                    {"text": "<sc>Index</sc>", "colspan": 2},
                    {"text": "393"},
                ],
            },
        ],
    }
    page_ir = normalize_wire_to_page_ir(
        wire,
        page_number=16,
        source_page_sha256="b" * 64,
        provider="anthropic",
        model="claude-sonnet-5-5",
        harness="anthropic_batch",
    )
    assert len(page_ir.blocks) == 2
    assert page_ir.blocks[0].type == "toc_entry"
    assert page_ir.blocks[0].cells is None
    assert page_ir.blocks[0].plain_text == "XVIII. 1880 285"
    assert page_ir.blocks[1].tagged_text == "<sc>Index</sc> 393"
    assert page_ir.blocks[1].plain_text == "Index 393"


def test_p02_tei_facsimile_plate_with_unclear_validates_relaxng(tmp_path: Path) -> None:
    plate_blk = _mk_block(
        "p0141-b0001",
        141,
        0,
        "facsimile_plate",
        "R. P. Edmundus Campianus, Soc: IESV, pro Fide <unclear>occisus</unclear> Londini.",
    )
    page = PageIR(
        page_number=141,
        printed_folio="141",
        source_page_sha256="c" * 64,
        blocks=[plate_blk],
    )
    ast = CollectionAST(
        book_id="test-plate-unclear",
        collection="world-correspondence",
        genre="epistolary",
        title="Test Plate Edition",
        author_or_editor="Editor",
        year=1926,
        language="en",
        active_run_id="run-01",
        total_pages=1,
        pages=[page],
        sections=[
            BookSection(
                section_id="sec-01",
                kind="epistolary_part",
                title_tagged="Letters",
                title_plain="Letters",
                start_page=141,
                end_page=141,
                items=[{"kind": "blocks", "blocks": [plate_blk]}],  # type: ignore[list-item]
                units=[
                    {
                        "unit_id": "unit-0001",
                        "kind": "apparatus",
                        "start_block_id": "p0141-b0001",
                        "end_block_id": "p0141-b0001",
                        "start_anchor": make_boundary_anchor(plate_blk),
                        "end_anchor": make_boundary_anchor(plate_blk),
                        "block_ids": ["p0141-b0001"],
                    }  # type: ignore[list-item]
                ],
            )
        ],
    )
    res_tei = render_tei_edition(ast, tmp_path)
    xml_path = Path(res_tei["tei_path"])
    xml_text = xml_path.read_text(encoding="utf-8")
    assert "<unclear>occisus</unclear>" in xml_text
    rng_path = Path("workspace/tools/tei_all.rng")
    if shutil.which("xmllint") and rng_path.is_file():
        proc = subprocess.run(
            ["xmllint", "--noout", "--relaxng", str(rng_path), str(xml_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr


def test_p03_coalesce_phantom_plan_units_reunites_plate_interrupted_continuations() -> None:
    b1 = _mk_block("p0140-b0001", 140, 0, "letter_header", "126. Arrests in England", transition="starts_new_letter")
    b2 = _mk_block("p0140-b0002", 140, 1, "body", "over the people on behalf of the", continues_to_next=True)
    b3 = _mk_block("p0141-b0001", 141, 0, "facsimile_plate", "")
    b4 = _mk_block("p0141-b0002", 141, 1, "caption", "EDMUND CAMPION")
    b5 = _mk_block("p0141-b0003", 141, 2, "imprint", "Day & Son Lith.")
    b6 = _mk_block("p0143-b0001", 143, 0, "body", "Pope, have been arrested.", continues_from_prev=True)
    b7 = _mk_block("p0144-b0001", 144, 0, "body", "March 10.—A distinct new entry.", continues_from_prev=False)
    blocks = [b1, b2, b3, b4, b5, b6, b7]

    # Case A: post-plate tail mistyped `editorial_bridge` + plate with `imprint` + inherited `date_iso`
    plan = {
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "epistolary_part",
                "units": [
                    {
                        "unit_id": "u1",
                        "kind": "letter",
                        "start_block_id": "p0140-b0001",
                        "end_block_id": "p0140-b0002",
                        "block_ids": ["p0140-b0001", "p0140-b0002"],
                        "date_iso": "1581-12-12",
                    },
                    {
                        "unit_id": "u2",
                        "kind": "apparatus",
                        "start_block_id": "p0141-b0001",
                        "end_block_id": "p0141-b0003",
                        "block_ids": ["p0141-b0001", "p0141-b0002", "p0141-b0003"],
                    },
                    {
                        "unit_id": "u3",
                        "kind": "editorial_bridge",
                        "start_block_id": "p0143-b0001",
                        "end_block_id": "p0143-b0001",
                        "block_ids": ["p0143-b0001"],
                        "date_iso": "1581-12-12",
                        "date_raw": None,
                    },
                    {
                        "unit_id": "u4",
                        "kind": "diary_entry",
                        "start_block_id": "p0144-b0001",
                        "end_block_id": "p0144-b0001",
                        "block_ids": ["p0144-b0001"],
                        "date_iso": "1582-03-10",
                        "date_raw": "March 10",
                    },
                ],
            }
        ]
    }
    res = coalesce_phantom_plan_units(plan, blocks)
    units = res["sections"][0]["units"]
    assert len(units) == 2
    assert units[0]["kind"] == "letter"
    assert units[0]["block_ids"] == [
        "p0140-b0001",
        "p0140-b0002",
        "p0141-b0001",
        "p0141-b0002",
        "p0141-b0003",
        "p0143-b0001",
    ]
    assert units[1]["unit_id"] == "u4"


def test_p04_structure_compile_keeps_structural_unit_and_letter_date_iso_in_sync() -> None:
    b1 = _mk_block("p0439-b0001", 439, 0, "letter_header", "639. News from England", transition="starts_new_letter")
    b2 = _mk_block("p0439-b0002", 439, 1, "dateline", "London, 18 July 1598.")
    b3 = _mk_block("p0439-b0003", 439, 2, "body", "The fleet is ready to sail.")
    plan = {
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "epistolary_part",
                "title": "Letters",
                "start_block_id": "p0439-b0001",
                "end_block_id": "p0439-b0003",
                "units": [
                    {
                        "unit_id": "unit-0001",
                        "kind": "letter",
                        "start_block_id": "p0439-b0001",
                        "end_block_id": "p0439-b0003",
                        "block_ids": ["p0439-b0001", "p0439-b0002", "p0439-b0003"],
                        "label": "639",
                        "date_iso": None,
                        "date_raw": "London, 18 July 1598.",
                    }
                ],
            }
        ]
    }
    sections, letters = compile_from_structure_plan(
        [b1, b2, b3],
        book_title="Fugger News-Letters",
        all_page_numbers=[439],
        failed_pages=set(),
        structure_plan=plan,
        structure_overrides={},
    )
    assert len(letters) == 1
    assert letters[0].metadata.date_iso == "1598-07-18"
    assert sections[0].units[0].date_iso == "1598-07-18"


def test_p05_display_text_semicolon_authors_and_interrogative_header_guard() -> None:
    contribs = parse_bibliographic_contributors(
        "Victor von Klarwill (ed.); L. S. R. Byrne (tr.)",
        authors=["Victor von Klarwill (ed.); L. S. R. Byrne (tr.)"],
    )
    assert ("Victor von Klarwill", "edt") in contribs
    assert ("L. S. R. Byrne", "trl") in contribs

    s, r, ok = assign_header_correspondent_pair(
        "Not",
        "Bayona surely ?",
        None,
        None,
        allow_all_caps=False,
    )
    assert not ok
    assert s is None and r is None

    s2, r2, ok2 = assign_header_correspondent_pair(
        "Caroline Fox",
        "[? John Sterling]",
        None,
        None,
        allow_all_caps=False,
    )
    assert ok2
    assert s2 == "Caroline Fox" and r2 == "[? John Sterling]"


def test_p06_tei_diary_entry_emits_machine_readable_when_date(tmp_path: Path) -> None:
    entry_blk = _mk_block("p0019-b0001", 19, 0, "body", "<i>Friday Night, Septr. 13th.</i>—Drove from Merton.")
    page = PageIR(page_number=19, printed_folio="15", source_page_sha256="e" * 64, blocks=[entry_blk])
    ast = CollectionAST(
        book_id="test-diary-tei-when",
        collection="historical-diaries",
        genre="diary",
        title="Test Diary TEI",
        author_or_editor="Horatio Nelson",
        year=1917,
        language="en",
        active_run_id="run-01",
        total_pages=1,
        pages=[page],
        sections=[
            BookSection(
                section_id="sec-01",
                kind="chapter",
                title_tagged="Private Diary",
                title_plain="Private Diary",
                start_page=19,
                end_page=19,
                items=[{"kind": "blocks", "blocks": [entry_blk]}],  # type: ignore[list-item]
                units=[
                    {
                        "unit_id": "unit-0001",
                        "kind": "diary_entry",
                        "start_block_id": "p0019-b0001",
                        "end_block_id": "p0019-b0001",
                        "start_anchor": make_boundary_anchor(entry_blk),
                        "end_anchor": make_boundary_anchor(entry_blk),
                        "block_ids": ["p0019-b0001"],
                        "date_iso": "1805-09-13",
                    }  # type: ignore[list-item]
                ],
            )
        ],
    )
    res_tei = render_tei_edition(ast, tmp_path)
    xml_path = Path(res_tei["tei_path"])
    xml_text = xml_path.read_text(encoding="utf-8")
    assert '<div xml:id="div-unit-0001" type="diaryEntry">' in xml_text
    assert '<dateline><date when="1805-09-13"/></dateline>' in xml_text
    rng_path = Path("workspace/tools/tei_all.rng")
    if shutil.which("xmllint") and rng_path.is_file():
        proc = subprocess.run(
            ["xmllint", "--noout", "--relaxng", str(rng_path), str(xml_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr
