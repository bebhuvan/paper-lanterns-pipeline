"""Stage A4 tests for archival validators, honest rubric scoring, and compiled_gate enforcement."""

from __future__ import annotations

from pathlib import Path

from lanterns.core.models import (
    BlockIR,
    BookSection,
    CollectionAST,
    EpistolaryMetadata,
    LetterUnit,
    PageIR,
    SectionItem,
    ValidationFinding,
)
from lanterns.renderers import render_complete_edition
from lanterns.validation.compiled_gate import validate_compiled_edition
from lanterns.validation.rubric import score_collection_rubric
from lanterns.validation.validators import (
    diacritic_and_script_integrity,
    epistolary_boundary_anomalies,
    furniture_leak,
    run_ast_validators,
)
from tests.conftest import make_block, make_page


def _make_letter(
    letter_id: str,
    blocks: list[BlockIR],
    *,
    section_id: str = "sec-01",
    date_iso: str | None = None,
) -> LetterUnit:
    return LetterUnit(
        letter_id=letter_id,
        slug=letter_id,
        sequence_index=1,
        section_id=section_id,
        start_page=blocks[0].page_number,
        end_page=blocks[-1].page_number,
        block_ids=[b.block_id for b in blocks],
        blocks=blocks,
        metadata=EpistolaryMetadata(date_iso=date_iso),
    )


def test_phase_a4_furniture_leak_and_diacritic_drift_accuracy() -> None:
    # 1. Sparse section opener spaced >=6 pages apart and subhead strictly below actual running_header are NOT leaks;
    # consecutive numbered/Roman running headers leaked as content blocks ARE caught.
    pages: list[PageIR] = []
    # Sparse COMMENT headings on p.10, p.20, p.30 (min_gap=10 >= 6)
    for pnum in (10, 20, 30):
        pages.append(
            make_page(
                pnum,
                [
                    make_block(f"p{pnum:04d}-b0001", pnum, "heading", "COMMENT", bbox=[200, 90, 400, 120]),
                    make_block(f"p{pnum:04d}-b0002", pnum, "body", f"Commentary body on page {pnum}."),
                ],
                printed_folio=str(pnum),
            )
        )
    # Title below actual running_header on p.40..p.42
    for pnum in (40, 41, 42):
        pages.append(
            make_page(
                pnum,
                [
                    make_block(f"p{pnum:04d}-b0001", pnum, "running_header", "LETTERS OF TIPU", bbox=[200, 40, 750, 70]),
                    make_block(f"p{pnum:04d}-b0002", pnum, "heading", "OBSERVATIONS.", bbox=[300, 100, 600, 125]),
                    make_block(f"p{pnum:04d}-b0003", pnum, "body", "Observations text."),
                ],
                printed_folio=str(pnum),
            )
        )
    # Leaked numbered Roman running headers on p.50..p.52
    for idx, pnum in enumerate((50, 51, 52)):
        roman = ("XII", "XIII", "XIV")[idx]
        pages.append(
            make_page(
                pnum,
                [
                    make_block(f"p{pnum:04d}-b0001", pnum, "heading", f"LETTERS OF ERASMUS {roman}", bbox=[200, 90, 750, 115]),
                    make_block(f"p{pnum:04d}-b0002", pnum, "body", "Erasmus letter text."),
                ],
                printed_folio=str(pnum),
            )
        )
    ast_fl = CollectionAST(
        book_id="fl-a4",
        title="FL Test",
        active_run_id="r1",
        total_pages=len(pages),
        pages=pages,
        sections=[],
        letters=[],
    )
    fl_blocks = {f.block_id for f in furniture_leak(ast_fl)}
    assert "p0010-b0001" not in fl_blocks
    assert "p0040-b0002" not in fl_blocks
    assert {"p0050-b0001", "p0051-b0001", "p0052-b0001"} <= fl_blocks

    # 2. Diacritic drift catches bare_total >= 3 when accented dominates (20x Rajput vs 3x Rajput)
    acc_blocks = [make_block(f"p0001-b{i:04d}", 1, "body", "Rájput chiefs.") for i in range(1, 21)]
    bare_blocks = [make_block(f"p0002-b{i:04d}", 2, "body", "Rajput chiefs.") for i in range(1, 4)]
    ast_drift = CollectionAST(
        book_id="drift-a4",
        title="Drift Test",
        active_run_id="r1",
        total_pages=2,
        pages=[make_page(1, acc_blocks), make_page(2, bare_blocks)],
        sections=[],
        letters=[],
    )
    drift_warns = [f for f in diacritic_and_script_integrity(ast_drift) if f.code == "diacritic_drift_advisory" and f.severity == "warning"]
    assert len(drift_warns) == 3


def test_phase_a4_structural_date_empty_transposed_and_rubric_honesty() -> None:
    # Construct AST with planted defects that bypass earlier pass or arrive via legacy artifacts
    b_fm = make_block("p0001-b0001", 1, "body", "Introduction without letter cues.")
    b_ed_hdr = make_block("p0002-b0001", 2, "editorial", "Editorial note.")
    b_hdr = make_block("p0002-b0002", 2, "letter_header", "I.")
    b_sal_torn = make_block("p0002-b0003", 2, "salutation", "My dear Sir—it appears")
    b_body_torn = make_block("p0002-b0004", 2, "body", "quite clear that tomorrow works.")
    b_empty = make_block("p0002-b0005", 2, "body", "   ")
    b_ok_sal = make_block("p0002-b0006", 2, "salutation", "ચિ. મીરા,")
    b_ok_body = make_block("p0002-b0007", 2, "body", "your note. All anxiety is over.")
    # Transposed page 3
    p3_tr = make_page(
        3,
        [
            make_block("p0003-b0001", 3, "body", "First transposed line inside portrait leaf.", bbox=[120, 120, 160, 880]),
            make_block("p0003-b0002", 3, "body", "Second transposed line inside portrait leaf.", bbox=[240, 150, 265, 700]),
            make_block("p0003-b0003", 3, "folio", "3", bbox=[890, 420, 910, 470]),
        ],
        printed_folio="3",
    )

    lu_fm = _make_letter("letter-0001", [b_fm], section_id="sec-01", date_iso="1849-02-30")
    lu_phantom = _make_letter("letter-0002", [b_ed_hdr, b_hdr], section_id="sec-02")
    lu_torn = _make_letter("letter-0003", [b_sal_torn, b_body_torn, b_empty, b_ok_sal, b_ok_body], section_id="sec-02")
    lu_p3 = _make_letter("letter-0004", p3_tr.blocks[:2], section_id="sec-02")

    s1 = BookSection(
        section_id="sec-01",
        kind="frontmatter",
        title_tagged="Intro",
        title_plain="Intro",
        start_page=1,
        end_page=1,
        items=[SectionItem(kind="letter", letter_id="letter-0001", blocks=[b_fm])],
    )
    s2 = BookSection(
        section_id="sec-02",
        kind="epistolary_part",
        title_tagged="Letters",
        title_plain="Letters",
        start_page=2,
        end_page=3,
        items=[
            SectionItem(kind="letter", letter_id="letter-0002", blocks=lu_phantom.blocks),
            SectionItem(kind="letter", letter_id="letter-0003", blocks=lu_torn.blocks),
            SectionItem(kind="letter", letter_id="letter-0004", blocks=lu_p3.blocks),
        ],
    )
    prior_compiler_finding = ValidationFinding(
        code="unmatched_correction",
        severity="warning",
        page_number=2,
        message="Unmatched human correction test.",
    )
    ast = CollectionAST(
        book_id="a4-val-book",
        title="Validators A4",
        active_run_id="r1",
        total_pages=3,
        pages=[make_page(1, [b_fm]), make_page(2, [b_ed_hdr, b_hdr, b_sal_torn, b_body_torn, b_empty, b_ok_sal, b_ok_body]), p3_tr],
        sections=[s1, s2],
        letters=[lu_fm, lu_phantom, lu_torn, lu_p3],
        findings=[prior_compiler_finding],
    )
    # Bypass unit overlap warning by testing directly
    assert any(f.code == "phantom_letter_unit" for f in epistolary_boundary_anomalies(ast))

    all_f = run_ast_validators(ast)
    codes = {f.code for f in all_f}
    assert "phantom_letter_unit" in codes
    assert "frontmatter_letter_unit" in codes
    assert "torn_runin_salutation" in codes
    assert "malformed_date_iso" in codes
    assert "empty_content_block" in codes
    assert "transposed_page_bbox" in codes
    assert "unmatched_correction" in codes
    # Standalone Gujarati comma salutation must NOT trigger torn_runin_salutation
    torn_bids = {f.block_id for f in all_f if f.code == "torn_runin_salutation"}
    assert torn_bids == {"p0002-b0003"}

    rub = score_collection_rubric(ast)
    assert rub.text_and_diacritic_fidelity < 30.0
    assert rub.epistolary_structure_and_layout < 25.0
    assert rub.completeness_and_page_coverage < 15.0

    # AST blocker must prevent compiled_output_validity from reaching 10.0 even with clean compiled_gate_result
    ast.findings.append(ValidationFinding(code="failed_closed_page", severity="blocker", page_number=1, message="Missing"))
    rub_blocked = score_collection_rubric(ast, compiled_gate_result={"ok": True, "error_count": 0, "errors": []})
    assert rub_blocked.compiled_output_validity < 10.0


def test_phase_a4_compiled_gate_js_csp_and_hugo_checks(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Clean archival body."),
            ],
            printed_folio="1",
        )
    ]
    from lanterns.epistolary.compiler import compile_collection_ast

    ast = compile_collection_ast(pages, book_id="gate-a4-book", title="Gate A4")
    ed_dir = tmp_path / "edition"
    render_complete_edition(ast, ed_dir, include_proofing=True)

    # Plant JS innerHTML sink in web/reader.js, strip CSP from letters/index.html, and plant corrupted hugo/ page
    js_path = ed_dir / "web" / "reader.js"
    js_path.write_text(js_path.read_text(encoding="utf-8") + "\ndocument.body.innerHTML = 'bad';\n", encoding="utf-8")

    letters_idx = ed_dir / "letters" / "index.html"
    letters_idx.write_text(
        letters_idx.read_text(encoding="utf-8").replace('http-equiv="Content-Security-Policy"', 'data-disabled="csp"'),
        encoding="utf-8",
    )

    hugo_dir = ed_dir / "hugo"
    hugo_dir.mkdir()
    (hugo_dir / "1.md").write_text('{"title": "Letter 1", "layout": "letter"}\n', encoding="utf-8")
    (hugo_dir / "letter-0001.md").write_text("---\ntitle: X\n---\nCorrupted \ufffd text [[NOTE:leak]]", encoding="utf-8")
    (hugo_dir / "broken.md").write_text('{"title": broken', encoding="utf-8")

    gate = validate_compiled_edition(ed_dir, ast, require_proofing=True, strict_standards=True)
    assert gate["ok"] is False
    err_codes = {(e["surface"], e["code"]) for e in gate["errors"]}
    assert ("web", "unsafe_dom_sink") in err_codes
    assert ("letters", "missing_csp") in err_codes
    assert ("hugo", "corrupted_hugo_markdown") in err_codes
    assert ("hugo", "invalid_hugo_frontmatter") in err_codes
    hugo_files = {e["file"] for e in gate["errors"] if e["surface"] == "hugo"}
    assert "hugo/1.md" not in hugo_files
    assert "hugo/broken.md" in hugo_files
