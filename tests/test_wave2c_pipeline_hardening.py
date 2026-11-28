"""Test-first Wave 2C pipeline hardening suite (FL-DATE-01, FL-HUGO-01, FL-STRUCT-02/03, Section Rebase, FL-HTML-01)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lanterns.core.display_text import is_valid_calendar_date_iso
from lanterns.core.edition_overlay import EditionOverlay, EditionOverlayError, LifePeriod, iso_date_sort_key, parse_edition_overlay
from lanterns.core.models import make_boundary_anchor
from lanterns.core.tags import sanitize_plan_unit_label
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.epistolary.structure_compile import compile_from_structure_plan
from lanterns.renderers.html_utils import render_single_block_html
from lanterns.renderers.render_hugo import (
    HugoEditionMeta,
    build_hugo_bundle,
    collect_download_files,
    format_letter_date,
    render_hugo_edition,
)
from lanterns.renderers.render_markdown_tei import render_tei_edition
from tests.conftest import make_block, make_page


def test_fl_date_01_astronomical_year_0000_and_unpadded_classical_ce_dates(tmp_path: Path) -> None:
    """FL-DATE-01: Support ISO 8601 year `0000` (`1 B.C.`), unpad `0064`/`0386` -> `64`/`386`, and reject `-0000`."""
    assert is_valid_calendar_date_iso("0000")
    assert is_valid_calendar_date_iso("0000-05")
    assert is_valid_calendar_date_iso("0000-02-29")  # 1 B.C. is a leap year in ISO 8601 proleptic calendar
    assert not is_valid_calendar_date_iso("0000-02-30")
    assert not is_valid_calendar_date_iso("-0000")
    assert not is_valid_calendar_date_iso("-0000-05")

    assert iso_date_sort_key("-0001") < iso_date_sort_key("0000") < iso_date_sort_key("0000-05") < iso_date_sort_key("0001")
    with pytest.raises(EditionOverlayError):
        iso_date_sort_key("-0000")

    ov = parse_edition_overlay(
        {
            "life_periods": [
                {"label": "Late Republic & Augustus", "start": "-0019", "end": "0000", "source": "Intro p. x"},
                {"label": "Turn of Era & Exile", "start": "0000", "end": "0014", "source": "Intro p. xi"},
            ]
        }
    )
    assert len(ov.periods) == 2

    assert format_letter_date("0000") == {"iso": "0000", "display": "1 B.C.", "short": "1 B.C."}
    assert format_letter_date("0000-05") == {"iso": "0000-05", "display": "May 1 B.C.", "short": "V · 1 B.C."}
    assert format_letter_date("-0019") == {"iso": "-0019", "display": "20 B.C.", "short": "20 B.C."}
    assert format_letter_date("0064") == {"iso": "0064", "display": "64", "short": "64"}
    assert format_letter_date("0386-11-04") == {
        "iso": "0386-11-04",
        "display": "4 November 386",
        "short": "4 · XI · 386",
    }

    # Verify Hugo page_title, periods display fields, and TEI `when-iso` on year 0000
    p1 = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "letter_header", "XCI.", epistolary_transition="starts_new_letter"),
            make_block("p0001-b0002", 1, "body", "Liberalis our friend is downcast."),
        ],
    )
    p2 = make_page(
        2,
        [
            make_block("p0002-b0001", 2, "letter_header", "XCII.", epistolary_transition="starts_new_letter"),
            make_block("p0002-b0002", 2, "body", "Written in 1 B.C."),
        ],
    )
    ast = compile_collection_ast([p1, p2], book_id="classical-dates", title="Classical Dates")
    ast.letters[0].metadata.sender_display = "Seneca"
    ast.letters[0].metadata.recipient_display = "Lucilius"
    ast.letters[0].metadata.date_iso = "0064"
    ast.letters[1].metadata.sender_display = "Ovid"
    ast.letters[1].metadata.recipient_display = "Atticus"
    ast.letters[1].metadata.date_iso = "0000"

    bundle = build_hugo_bundle(
        ast,
        HugoEditionMeta(
            overlay=EditionOverlay(
                periods=(
                    LifePeriod(label="Turn of Era", start="0000", end="0065", source="p. ix"),
                )
            )
        ),
    )
    l1_fm = json.loads(bundle["1.md"])
    l2_fm = json.loads(bundle["2.md"])
    book_fm = json.loads(bundle["_index.md"])
    assert l1_fm["page_title"] == "Seneca to Lucilius, 64"
    assert l2_fm["page_title"] == "Ovid to Atticus, 1 B.C."
    assert book_fm["periods"] == [{"label": "Turn of Era", "start": "0000", "end": "0065", "source": "p. ix", "count": 2}]

    ed_dir = tmp_path / "tei_y0"
    render_tei_edition(ast, ed_dir)
    tei_xml = (ed_dir / "tei" / "classical-dates.tei.xml").read_text(encoding="utf-8")
    assert 'when="0064"' in tei_xml
    assert 'when-iso="0000"' in tei_xml
    assert 'when="0000"' not in tei_xml


def test_fl_hugo_01_facsimile_plate_frontispiece_and_stale_letter_pruning(tmp_path: Path) -> None:
    """FL-HUGO-01: `_plate()` detects `facsimile_plate` + `caption` frontispiece and `render_hugo_edition` prunes `<k>.md`."""
    p_front = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "facsimile_plate", "[Ambrosian Codex Leaf]"),
            make_block("p0001-b0002", 1, "caption", "<i>Ambrosian Codex Frontispiece</i>", alignment="center"),
        ],
    )
    p_l1 = make_page(
        2,
        [
            make_block("p0002-b0001", 2, "letter_header", "I", epistolary_transition="starts_new_letter"),
            make_block("p0002-b0002", 2, "body", "First letter."),
        ],
    )
    p_l2 = make_page(
        3,
        [
            make_block("p0003-b0001", 3, "letter_header", "II", epistolary_transition="starts_new_letter"),
            make_block("p0003-b0002", 3, "body", "Second letter."),
        ],
    )
    plan_2 = {
        "schema_version": "1.0.0",
        "book_id": "porphyry-sim",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "frontmatter",
                "title_plain": "Frontmatter",
                "start_block_id": "p0001-b0001",
                "end_block_id": "p0001-b0002",
                "units": [],
            },
            {
                "section_id": "sec-02",
                "kind": "epistolary_part",
                "title_plain": "Letters",
                "start_block_id": "p0002-b0001",
                "end_block_id": "p0003-b0002",
                "units": [
                    {"unit_id": "u1", "kind": "letter", "start_block_id": "p0002-b0001", "end_block_id": "p0002-b0002", "block_ids": ["p0002-b0001", "p0002-b0002"], "children": []},
                    {"unit_id": "u2", "kind": "letter", "start_block_id": "p0003-b0001", "end_block_id": "p0003-b0002", "block_ids": ["p0003-b0001", "p0003-b0002"], "children": []},
                ],
            },
        ],
    }
    ed = tmp_path / "ed"
    for sub, name in (("epub", "porphyry-sim.epub"), ("markdown", "porphyry-sim.md"), ("tei", "porphyry-sim.tei.xml")):
        (ed / sub).mkdir(parents=True)
        (ed / sub / name).write_text(sub, encoding="utf-8")
    dl = collect_download_files(ed, "porphyry-sim")

    ast_two = compile_collection_ast([p_front, p_l1, p_l2], book_id="porphyry-sim", structure_plan=plan_2)
    render_hugo_edition(ast_two, ed, HugoEditionMeta(downloads=dl))
    assert (ed / "hugo" / "2.md").is_file()

    # Now shrink to 1 letter -> 2.md must be pruned and frontispiece must populate from facsimile_plate
    plan_1 = json.loads(json.dumps(plan_2))
    plan_1["sections"][1]["units"] = [
        {"unit_id": "u1", "kind": "letter", "start_block_id": "p0002-b0001", "end_block_id": "p0003-b0002", "block_ids": ["p0002-b0001", "p0002-b0002", "p0003-b0001", "p0003-b0002"], "children": []}
    ]
    ast_one = compile_collection_ast([p_front, p_l1, p_l2], book_id="porphyry-sim", structure_plan=plan_1)
    render_hugo_edition(ast_one, ed, HugoEditionMeta(downloads=dl))
    assert not (ed / "hugo" / "2.md").exists()
    idx_fm = json.loads((ed / "hugo" / "_index.md").read_text(encoding="utf-8"))
    assert idx_fm["frontispiece"] == {
        "page": 1,
        "leaf": 0,
        "caption": "Ambrosian Codex Frontispiece",
    }


def test_fl_struct_02_03_and_cleared_page_section_forward_rebase() -> None:
    """FL-STRUCT-02/03 + Section Rebase: explicit empty correspondents, stale verse_insert prune, and page-1 residue rebase."""
    # Page 1 had p0001-b0001 reclassified to scanner_residue, so content_blocks starts on page 3!
    b_front = make_block("p0003-b0001", 3, "heading", "PREFACE", heading_level=1)
    b_front_end = make_block("p0010-b0002", 10, "body", "End of preface.")
    b_hdr = make_block("p0011-b0001", 11, "letter_header", "VIII. To a Friend—in Warning", epistolary_transition="starts_new_letter")
    b_body = make_block("p0011-b0002", 11, "body", "All you who touch these rolls.")
    b_sig = make_block("p0011-b0003", 11, "signature", "Naso.")
    content_blocks = [b_front, b_front_end, b_hdr, b_body, b_sig]

    plan = {
        "schema_version": "1.0.0",
        "book_id": "struct-hardening",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "frontmatter",
                "title_plain": "Preface",
                "start_block_id": "p0001-b0001",
                "end_block_id": "p0010-b0002",
                "start_anchor": {"page_number": 1, "block_id": "p0001-b0001", "bbox_y0": 100.0, "anchor_text_prefix": "CLOTH COVER"},
                "end_anchor": make_boundary_anchor(b_front_end).model_dump(mode="json"),
                "units": [
                    {"unit_id": "u0", "kind": "apparatus", "start_block_id": "p0003-b0001", "end_block_id": "p0010-b0002", "block_ids": ["p0003-b0001", "p0010-b0002"], "children": []}
                ],
            },
            {
                "section_id": "sec-02",
                "kind": "epistolary_part",
                "title_plain": "Epistles",
                "start_block_id": "p0011-b0001",
                "end_block_id": "p0011-b0003",
                "start_anchor": make_boundary_anchor(b_hdr).model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(b_sig).model_dump(mode="json"),
                "units": [
                    {
                        "unit_id": "u1",
                        "kind": "letter",
                        "start_block_id": "p0011-b0001",
                        "end_block_id": "p0011-b0003",
                        "block_ids": ["p0011-b0001", "p0011-b0002", "p0011-b0003"],
                        "children": [
                            {
                                "child_id": "c-stale",
                                "kind": "verse_insert",
                                "start_block_id": "p0011-b0002",
                                "end_block_id": "p0011-b0002",
                                "start_anchor": make_boundary_anchor(b_body).model_dump(mode="json"),
                                "end_anchor": make_boundary_anchor(b_body).model_dump(mode="json"),
                                "block_ids": ["p0011-b0002"],
                            }
                        ],
                    }
                ],
            },
        ],
    }
    overrides = {
        "schema_version": "1.0.0",
        "book_id": "struct-hardening",
        "force_unit_starts": [
            {
                "anchor": make_boundary_anchor(b_hdr, source="human").model_dump(mode="json"),
                "kind": "letter",
                "label": "VIII",
                "senders": [],
                "recipients": [],
            }
        ],
    }

    secs, ltrs = compile_from_structure_plan(
        content_blocks,
        book_title="Struct Hardening",
        all_page_numbers=[1, 2, 3, 10, 11],
        failed_pages=set(),
        structure_plan=plan,
        structure_overrides=overrides,
    )
    # 1. sec-01 frontmatter rebased forward from cleared page 1 to page 3 instead of collapsing into epistolary_part
    assert [(s.kind, s.title_plain) for s in secs] == [("frontmatter", "Preface"), ("epistolary_part", "Epistles")]
    # 2. Explicit `senders: []` and `recipients: []` suppress header ("a Friend—in Warning") & signature ("Naso.") fallback
    assert len(ltrs) == 1
    assert ltrs[0].metadata.senders == []
    assert ltrs[0].metadata.recipients == []
    assert ltrs[0].metadata.sender_display is None
    assert ltrs[0].metadata.recipient_display is None
    # 3. Stale AI `verse_insert` on `body` block pruned
    assert ltrs[0].children == []
    assert ltrs[0].metadata.has_enclosure is False


def test_fl_html_01_unit_label_wire_tag_stripping_and_right_aligned_margin_note() -> None:
    """FL-HTML-01: `sanitize_plan_unit_label` strips wire tags; `margin_note` with `alignment='right'` gets `.margin-right`."""
    hdr = make_block("p0001-b0001", 1, "heading", "<sc>Introductory Note</sc>")
    assert sanitize_plan_unit_label("<sc>Introductory Note</sc>", [hdr]) == "Introductory Note"

    mn = make_block("p0100-b0002-s1", 100, "margin_note", "310b", alignment="right", bbox=[40, 200, 770, 230])
    html_out = render_single_block_html(
        mn,
        fn_by_block={},
        available_footnotes={},
        ref_registry={},
        seen_page_ids=set(),
        folio_to_page={},
    )
    assert "margin-right" in html_out
    assert "margin-left" not in html_out
