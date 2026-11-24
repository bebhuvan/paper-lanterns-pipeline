"""Test-first WS-06 regression suite covering A2-S01/02/05, A3-11, A7-01/02/05/06/07/08/09/16."""

from __future__ import annotations

import argparse
import json
import zipfile
from pathlib import Path

from lanterns import cli as cli_mod
from lanterns.core.atomic import atomic_write_json
from lanterns.core.config import BookConfig
from lanterns.core.models import BookSection, CollectionAST, StyleSpan, TableCell, ValidationFinding
from lanterns.core.paths import RepoPaths
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.ops.catalog_status import generate_catalog_status
from lanterns.renderers import render_complete_edition
from lanterns.validation.compiled_gate import validate_compiled_edition
from lanterns.validation.rubric import score_collection_rubric
from lanterns.validation.validators import (
    _detect_diacritic_drift,
    diacritic_and_script_integrity,
    epistolary_boundary_anomalies,
    run_ast_validators,
    source_block_coverage,
    table_integrity,
)
from tests.conftest import make_block, make_page


def test_a2_s01_and_a7_02_machine_reread_never_suppresses_warnings_or_blockers() -> None:
    p1 = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "folio", "42"),
            make_block("p0001-b0002", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
            make_block("p0001-b0003", 1, "body", "Engl<unclear>is</unclear>h Works.", spans=[StyleSpan(tag="unclear", start=4, end=6)]),
            make_block("p0001-b0004", 1, "body", "99", bbox=[450, 40, 500, 60]),  # extreme edge furniture_leak blocker
            make_block(
                "p0001-b0005",
                1,
                "table_row",
                "A | B",
                cells=[TableCell(text="A"), TableCell(text="B")],
            ),
            make_block(
                "p0001-b0006",
                1,
                "table_row",
                "OnlyOne",
                cells=[TableCell(text="OnlyOne")],
            ),
        ],
        printed_folio="42",
    )
    ast = compile_collection_ast([p1], book_id="machine-reread-book", title="MR")
    machine_ledger = {
        "pages": {
            "1": {
                "status": "machine_reread",
                "signoff_method": "scan_check",
                "p1_reviewer_id": None,
                "p2_verifier_id": None,
                "evidence": {"confirmed_block_ids": ["p0001-b0003", "p0001-b0004", "p0001-b0006"]},
            }
        }
    }
    findings = run_ast_validators(ast, proof_ledger=machine_ledger)
    by_code_blk = {(f.code, f.block_id): f.severity for f in findings}
    assert by_code_blk[("unclear_span", "p0001-b0003")] == "warning"
    assert by_code_blk[("furniture_leak", "p0001-b0004")] == "blocker"
    assert by_code_blk[("table_column_mismatch", "p0001-b0006")] == "warning"


def test_a2_s02_diacritic_drift_case_folds_identically_accented_forms() -> None:
    blks = [
        make_block("p0014-b0007", 14, "body", "Farmán from Shah. Note the farmán of 1617 and another farmán."),
    ]
    findings = _detect_diacritic_drift(blks, set())
    assert [f for f in findings if f.code == "diacritic_drift_advisory"] == []


def test_a2_s05_table_integrity_tracks_active_rowspan_carryovers() -> None:
    rows = [
        make_block(
            "p0355-b0009",
            355,
            "table_row",
            "In Bantam | 1 Factory | upon the Isle of Java major.",
            cells=[TableCell(text="In Bantam"), TableCell(text="1 Factory"), TableCell(text="upon the Isle of Java major.", rowspan=3)],
        ),
        make_block(
            "p0355-b0010",
            355,
            "table_row",
            "Jaquatra | 1 Factory",
            cells=[TableCell(text="Jaquatra"), TableCell(text="1 Factory")],
        ),
        make_block(
            "p0355-b0011",
            355,
            "table_row",
            "Grassee | 1 Factory",
            cells=[TableCell(text="Grassee"), TableCell(text="1 Factory")],
        ),
    ]
    ast = CollectionAST(
        book_id="rowspan-tbl",
        title="Tbl",
        active_run_id="r",
        total_pages=1,
        pages=[make_page(355, rows)],
        sections=[],
        letters=[],
    )
    assert table_integrity(ast) == []

    # Duplicated rowspan cell on row 1 must not inflate max_cols to 4 and flag clean 3-col rows
    dup_rows = [
        make_block("p1-r0", 1, "table_row", "A | B | C", cells=[TableCell(text="A"), TableCell(text="B"), TableCell(text="C", rowspan=2)]),
        make_block("p1-r1", 1, "table_row", "D | E | C", cells=[TableCell(text="D"), TableCell(text="E"), TableCell(text="C")]),
        make_block("p1-r2", 1, "table_row", "F | G | H", cells=[TableCell(text="F"), TableCell(text="G"), TableCell(text="H")]),
    ]
    assert table_integrity(ast.model_copy(update={"pages": [make_page(1, dup_rows)]})) == []


def test_a3_11_ignores_signature_immediately_following_post_closer_editorial_docket() -> None:
    blks = [
        make_block("p0345-b0010", 345, "letter_header", "Miss Schœnbein to Faraday.", epistolary_transition="starts_new_letter"),
        make_block("p0345-b0012", 345, "body", "Believe me very truly yours,"),
        make_block("p0345-b0014", 345, "signature", "Emilie Schœnbein."),
        make_block("p0345-b0015", 345, "editorial", "Died at half past 7 o'clk A.M. on the 13th Feb. 1859 —"),
        make_block("p0345-b0016", 345, "signature", "M. F."),
    ]
    ast = compile_collection_ast([make_page(345, blks)], book_id="docket-book", title="Docket")
    assert [f for f in epistolary_boundary_anomalies(ast) if f.code == "multiple_signatures_without_enclosure"] == []


def test_a7_01_rubric_enforces_numeric_score_thresholds_per_tier() -> None:
    base = compile_collection_ast(
        [make_page(1, [make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"), make_block("p0001-b0002", 1, "body", "Clean text.")])],
        book_id="tier-book",
        title="Tier",
    )
    # 0 blockers + multiple warnings across pillars -> total_score < 70 -> blocked
    low_ast = base.model_copy(
        update={
            "findings": [
                *(ValidationFinding(code="uncomposed_nfd_sequence", severity="warning", page_number=1, block_id=f"n{i}", message="w") for i in range(4)),
                *(ValidationFinding(code="diacritic_drift_advisory", severity="warning", page_number=1, block_id=f"d{i}", message="w") for i in range(5)),
                *(ValidationFinding(code="unmatched_callout", severity="warning", page_number=1, block_id=f"u{i}", message="w") for i in range(5)),
                *(ValidationFinding(code="table_column_mismatch", severity="warning", page_number=1, block_id=f"t{i}", message="w") for i in range(4)),
            ]
        }
    )
    rub_low = score_collection_rubric(low_ast)
    assert rub_low.total_score < 70.0
    assert rub_low.provenance_tier == "blocked"

    # 0 hotspots + >=2 empty sections -> total_score 94.0 < 95.0 -> community (NOT machine_checked / source_certified)
    empty_sec = BookSection(section_id="sec-99", kind="chapter", title_tagged="E", title_plain="E", start_page=1, end_page=1, items=[])
    sec_ast = base.model_copy(
        update={
            "sections": [
                *base.sections,
                empty_sec,
                empty_sec.model_copy(update={"section_id": "sec-98"}),
            ]
        }
    )
    rub_mc = score_collection_rubric(sec_ast)
    assert rub_mc.total_score == 94.0
    assert rub_mc.provenance_tier == "community"

    p2_ledger = {"pages": {"1": {"status": "verified", "p1_reviewer_id": "alice", "p2_verifier_id": "bob"}}}
    rub_sc = score_collection_rubric(sec_ast, proof_ledger=p2_ledger)
    assert rub_sc.total_score == 94.0
    assert rub_sc.provenance_tier == "community"


def test_a7_05_unclear_span_inside_noise_block_is_flagged() -> None:
    p = make_page(
        304,
        [
            make_block("p0304-b0001", 304, "illustration", ""),
            make_block(
                "p0304-b0002",
                304,
                "noise",
                "<unclear>handwritten Russian notes</unclear>",
                spans=[StyleSpan(tag="unclear", start=0, end=25)],
            ),
        ],
    )
    ast = compile_collection_ast([p], book_id="noise-book", title="Noise")
    findings = diacritic_and_script_integrity(ast)
    assert any(f.code == "unclear_span" and f.severity == "warning" and f.block_id == "p0304-b0002" for f in findings)


def test_a7_06_non_contiguous_page_check_and_cli_persists_gate_findings(tmp_path: Path) -> None:
    # Non-contiguous missing page when total_pages matches or exceeds page count
    ast_gap = CollectionAST(
        book_id="gap-book",
        title="Gap",
        active_run_id="r",
        total_pages=2,
        pages=[
            make_page(1, [make_block("p0001-b0001", 1, "body", "One.")]),
            make_page(3, [make_block("p0003-b0001", 3, "body", "Three.")]),
        ],
        sections=[],
        letters=[],
    )
    cov_findings = source_block_coverage(ast_gap)
    assert any(f.code == "non_contiguous_page_sequence" for f in cov_findings)

    ast_sparse = ast_gap.model_copy(update={"total_pages": 5})
    sparse_codes = {f.code for f in source_block_coverage(ast_sparse)}
    assert "partial_page_coverage" in sparse_codes
    assert "non_contiguous_page_sequence" in sparse_codes

    # A7-06(2): cli._cmd_compile persists gate_res["findings"] into serialized collection_ast.json without double-counting,
    # and ignores stale hugo/ manifest during compile until render-hugo runs.
    repo = RepoPaths.from_root(tmp_path)
    (tmp_path / "collections").mkdir(parents=True, exist_ok=True)
    (tmp_path / "collections" / "test-coll.toml").write_text('slug = "test-coll"\nname = "Test Coll"\n', encoding="utf-8")
    BookConfig(book_id="cli-gate-persist", title="CLI Gate Persist", collection="test-coll", active_run_id="canon-1").save(paths=repo)
    run_dir = repo.run_dir("cli-gate-persist", "canon-1", kind="canonical")
    (run_dir / "ir").mkdir(parents=True)
    pg = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
            make_block("p0001-b0002", 1, "body", "Clean archival prose."),
        ],
        printed_folio="1",
    )
    atomic_write_json(run_dir / "ir" / "pages.json", {"pages": [pg.model_dump(mode="json")]})
    stale_hugo = repo.edition_dir("test-coll", "cli-gate-persist") / "hugo"
    stale_hugo.mkdir(parents=True)
    (stale_hugo / "_index.md").write_text("---\ntitle: Index\n---\n", encoding="utf-8")
    (stale_hugo / "1.md").write_text("---\ntitle: I\n---\n", encoding="utf-8")
    (stale_hugo / "manifest.json").write_text(json.dumps({"book_id": "cli-gate-persist", "source_ast_sha256": "stale"}), encoding="utf-8")

    rc_clean = cli_mod._cmd_compile(
        argparse.Namespace(
            book_id="cli-gate-persist",
            run_id="canon-1",
            output_dir=None,
            set_active=False,
            publish_preview_to_library=False,
            source_pdf=None,
            bundle_scans=False,
            relay_url="",
        ),
        repo,
    )
    assert rc_clean == 0  # Stale hugo/manifest.json must not deadlock compile before render-hugo

    import lanterns.validation as val_mod

    orig_gate = val_mod.validate_compiled_edition

    def _inject_finding(*a, **kw):
        res = orig_gate(*a, **kw)
        res["findings"] = [ValidationFinding(code="compiled_gate_test_diag", severity="blocker", message="Diag")]
        res["errors"] = [{"code": "test_diag", "surface": "epub", "message": "Diag"}]
        res["error_count"] = 1
        res["ok"] = False
        res["valid"] = False
        return res

    val_mod.validate_compiled_edition = _inject_finding
    try:
        rc = cli_mod._cmd_compile(
            argparse.Namespace(
                book_id="cli-gate-persist",
                run_id="canon-1",
                output_dir=None,
                set_active=False,
                publish_preview_to_library=False,
                source_pdf=None,
                bundle_scans=False,
                relay_url="",
            ),
            repo,
        )
    finally:
        val_mod.validate_compiled_edition = orig_gate
    assert rc == 1
    saved_ast = CollectionAST.model_validate_json((repo.edition_dir("test-coll", "cli-gate-persist") / "collection_ast.json").read_text(encoding="utf-8"))
    assert any(f.code == "compiled_gate_test_diag" for f in saved_ast.findings)
    assert saved_ast.rubric is not None
    assert saved_ast.rubric.blocker_count == 1
    assert saved_ast.rubric.compiled_output_validity == 7.5


def test_a7_07_08_09_compiled_gate_strict_surfaces_hugo_manifest_and_catalog_status(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Archival body."),
            ],
            printed_folio="1",
        )
    ]
    ast = compile_collection_ast(pages, book_id="gate-ws06", title="Gate WS06")
    ed_dir = tmp_path / "library" / "world-correspondence" / "gate-ws06"
    render_complete_edition(ast, ed_dir, include_proofing=True)
    # Write collection_ast.json & edition_manifest.json with renderer_version "3.1.0"
    (ed_dir / "collection_ast.json").write_text(ast.model_dump_json(indent=2), encoding="utf-8")
    (ed_dir / "edition_manifest.json").write_text(
        json.dumps({"book_id": "gate-ws06", "renderer_version": "3.1.0"}), encoding="utf-8"
    )

    # Plant Hugo dir with mismatched source_ast_sha256, bad download checksum, & missing 1.md
    hdir = ed_dir / "hugo"
    hdir.mkdir()
    (hdir / "_index.md").write_text("---\ntitle: Index\n---\n", encoding="utf-8")
    (hdir / "manifest.json").write_text(
        json.dumps(
            {
                "book_id": "gate-ws06",
                "source_ast_sha256": "deadbeef",
                "downloads": [{"from": "markdown/gate-ws06.md", "sha256": "badbad"}],
            }
        ),
        encoding="utf-8",
    )

    # Plant U+FFFD in TEI XML & unsafe CSP style-src + U+FFFD + heading skip in proofing/index.html
    tei_p = next((ed_dir / "tei").glob("*.xml"))
    tei_p.write_text(tei_p.read_text(encoding="utf-8").replace("Archival body.", "Archival \ufffd body."), encoding="utf-8")

    epub_p = next((ed_dir / "epub").glob("*.epub"))
    with zipfile.ZipFile(epub_p, "r") as zin, zipfile.ZipFile(ed_dir / "epub" / "tmp.epub", "w") as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename.endswith(".xhtml") and b"Archival body." in data:
                data = data.replace(b"Archival body.", "Archival \ufffd body.".encode("utf-8"))
            zout.writestr(item, data)
    (ed_dir / "epub" / "tmp.epub").replace(epub_p)

    idx_p = ed_dir / "proofing" / "index.html"
    idx_txt = idx_p.read_text(encoding="utf-8")
    idx_txt = idx_txt.replace("style-src 'self'", "style-src 'unsafe-inline'").replace(
        "style-src &#x27;self&#x27;", "style-src &#x27;unsafe-inline&#x27;"
    )
    idx_txt = idx_txt.replace("</h1>", "</h1><h4>Skip</h4>").replace("<body>", "<body><h1>T</h1><h4>Skip</h4>", 1) + "<!-- \ufffd -->"
    idx_p.write_text(idx_txt, encoding="utf-8")

    # Also test markdown section mismatch when markdown has fewer ## sections
    md_p = next((ed_dir / "markdown").glob("*.md"))
    md_p.write_text("# Only Title\n\nNo section heading.\n", encoding="utf-8")

    gate = validate_compiled_edition(ed_dir, require_proofing=True, require_hugo=True)
    err_codes = {(e["surface"], e["code"]) for e in gate["errors"]}
    assert gate["strict_standards"] is True  # 3.1.0 accepted by _resolve_strict_standards_flag
    assert gate["cmif_telemetry"]["total"] == 1
    assert gate["cmif_telemetry"]["empty_corresp"] == 1
    assert ("epub", "corrupted_epub_xhtml") in err_codes
    assert ("tei", "corrupted_tei_xml") in err_codes
    assert ("proofing", "unsafe_csp_style_src") in err_codes
    assert ("proofing", "heading_level_skip") in err_codes
    assert ("proofing", "leaked_placeholder_or_mojibake") in err_codes
    assert ("markdown", "markdown_section_mismatch") in err_codes
    assert ("hugo", "hugo_manifest_sha_mismatch") in err_codes
    assert ("hugo", "hugo_download_mismatch") in err_codes
    assert ("hugo", "missing_hugo_letter") in err_codes

    # A7-09: catalog_status distinguishes P1 human-protected vs P2 verified pages
    bdir = tmp_path / "books" / "gate-ws06"
    bdir.mkdir(parents=True)
    (bdir / "book.toml").write_text('book_id = "gate-ws06"\ntitle = "Gate WS06"\ncollection = "world-correspondence"\nauthor_or_editor = "Ed"\n', encoding="utf-8")
    (bdir / "proof_ledger.json").write_text(
        json.dumps(
            {
                "pages": {
                    "1": {"status": "p1_proofed", "signoff_method": "human", "p1_reviewer_id": "a"},
                    "2": {"status": "verified", "p1_reviewer_id": "a", "p2_verifier_id": "b"},
                }
            }
        ),
        encoding="utf-8",
    )
    # Create collections/ dir minimal so BookConfig loads cleanly
    cdir = tmp_path / "collections"
    cdir.mkdir(parents=True)
    (cdir / "world-correspondence.toml").write_text('name = "World Correspondence"\n', encoding="utf-8")
    cat = generate_catalog_status(tmp_path, write_markdown=False)
    row = cat["books"][0]
    assert row["p1_proofed_pages"] == 1
    assert row["p2_verified_pages"] == 1


def test_a7_16_detects_reading_order_y_inversion_and_two_col_zigzag() -> None:
    p_inv = make_page(
        289,
        [
            make_block("p0289-b0004", 289, "body", "Upper distress.", bbox=[35, 305, 945, 400]),
            make_block("p0289-b0005", 289, "valediction", "Ever yours,", bbox=[360, 205, 880, 225]),
        ],
    )
    p_zz = make_page(
        357,
        [
            make_block("p0357-b0001", 357, "footnote", "Note A", alignment="two_column_left"),
            make_block("p0357-b0002", 357, "footnote", "Note B", alignment="two_column_right"),
            make_block("p0357-b0003", 357, "footnote", "Note C", alignment="two_column_left"),
        ],
    )
    p_clean_2col = make_page(
        358,
        [
            make_block("p0358-b0001", 358, "body", "Left body", alignment="two_column_left"),
            make_block("p0358-b0002", 358, "body", "Right body", alignment="two_column_right"),
            make_block("p0358-b0003", 358, "footnote", "Left fn", alignment="two_column_left"),
            make_block("p0358-b0004", 358, "footnote", "Right fn", alignment="two_column_right"),
        ],
    )
    ast = compile_collection_ast([p_inv, p_zz, p_clean_2col], book_id="order-book", title="Order")
    findings = run_ast_validators(ast)
    codes = [(f.code, f.page_number, f.severity) for f in findings if f.code == "reading_order_inversion"]
    assert ("reading_order_inversion", 289, "info") in codes
    assert ("reading_order_inversion", 357, "info") in codes
    assert ("reading_order_inversion", 358, "info") not in codes
