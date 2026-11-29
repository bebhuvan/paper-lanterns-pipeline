"""Tests for D31 Cross-Page Paragraph Seam Verification & Continuation Overrides (Layers A, B, C)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pymupdf

from lanterns.core.config import load_prompt, load_schema, validate_data
from lanterns.core.cost import CostLedger
from lanterns.core.models import BlockIR, PageIR
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.epistolary.corrections import apply_corrections_and_proof_overlay
from lanterns.providers.base import MockProvider, ProviderRequest, ProviderSuccess


def _blk(
    block_id: str,
    page_number: int,
    btype: str,
    tagged_text: str,
    *,
    alignment: str = "left",
    continues_from_prev: bool = False,
    continues_to_next: bool = False,
    bbox: list[int] | None = None,
    epistolary_transition: str = "none",
    printed_folio: str | None = None,
) -> BlockIR:
    from lanterns.core.tags import parse_tagged_text

    tt, pt, sp = parse_tagged_text(tagged_text)
    return BlockIR(
        block_id=block_id,
        page_number=page_number,
        reading_order=int(block_id.split("-b")[-1][:4]),
        type=btype,  # type: ignore[arg-type]
        bbox=bbox or [80, 120, 920, 860],
        tagged_text=tt,
        plain_text=pt,
        spans=sp,
        alignment=alignment,  # type: ignore[arg-type]
        epistolary_transition=epistolary_transition,  # type: ignore[arg-type]
        continues_from_prev=continues_from_prev,
        continues_to_next=continues_to_next,
        printed_folio=printed_folio or str(page_number),
    )


def _page(page_number: int, blocks: list[BlockIR], *, folio: str | None = None) -> PageIR:
    return PageIR(
        page_number=page_number,
        printed_folio=folio or str(page_number),
        page_orientation="upright",
        warning_codes=[],
        failed_closed=False,
        source_page_sha256="a" * 64,
        blocks=blocks,
        provider="anthropic",
        model="claude-sonnet-5-5",
        harness="batch",
    )


def _make_two_page_pdf(pdf_path: Path, page_count: int = 3) -> Path:
    doc = pymupdf.open()
    for i in range(1, page_count + 1):
        p = doc.new_page(width=600, height=900)
        p.insert_text((240, 50), f"RUNNING HEADER {i}", fontsize=10)
        p.insert_text((60, 140), f"Page {i} opening prose line.", fontsize=12)
        p.insert_text((60, 740), f"Page {i} closing prose line.", fontsize=12)
        p.insert_text((90, 840), f"1 Footnote on page {i}.", fontsize=9)
    doc.save(pdf_path)
    doc.close()
    return pdf_path


def test_layer_c_correction_v2_set_continuation_and_split_flags() -> None:
    """`correction-v2` supports `set_continuation` and explicit continuation flags on `split_block`."""
    payload = {
        "version": "correction-v2",
        "book_id": "seneca-epistles-vol1-1917",
        "generated_by": "test",
        "corrections": [
            {
                "correction_id": "c-unmerge-other-break",
                "page_number": 20,
                "block_id": "p0020-b0002",
                "anchor_text": "The Epistles contain also",
                "op": "set_continuation",
                "replacement_continues_from_prev": False,
                "replacement_continues_to_next": False,
                "source": "machine",
            }
        ],
    }
    validate_data("correction_v2", payload)

    p19 = _page(
        19,
        [
            _blk(
                "p0019-b0004",
                19,
                "body",
                "The craze for athletics is also analyzed and rebuked (XV.).\n1. Footnote.",
                continues_to_next=True,
            )
        ],
    )
    p20 = _page(
        20,
        [
            _blk(
                "p0020-b0002",
                20,
                "body",
                "The Epistles contain also, of course, the usual literary types.",
                alignment="left",
                continues_from_prev=True,
            )
        ],
    )
    split_corr = {
        "correction_id": "c-split-p19",
        "page_number": 19,
        "block_id": "p0019-b0004",
        "anchor_text": "The craze for athletics",
        "op": "split_block",
        "split_blocks": [
            {
                "type": "body",
                "tagged_text": "The craze for athletics is also analyzed and rebuked (XV.).",
                "alignment": "indented",
                "continues_from_prev": False,
                "continues_to_next": False,
            },
            {
                "type": "footnote",
                "note_label": "1",
                "tagged_text": "Footnote.",
                "alignment": "left",
            },
        ],
        "source": "machine",
    }
    out_pages, summary = apply_corrections_and_proof_overlay(
        [p19, p20],
        corrections=[split_corr, *payload["corrections"]],
    )
    assert summary["unmatched_correction_details"] == []
    assert out_pages[0].blocks[0].block_id == "p0019-b0004-s1"
    assert out_pages[0].blocks[0].continues_to_next is False
    assert out_pages[1].blocks[0].alignment == "left"
    assert out_pages[1].blocks[0].continues_from_prev is False


def test_layer_b_candidate_finder_and_recto_seam_cropper(tmp_path: Path) -> None:
    """Candidate finder catches terminal `.?!` (+ `<fnref>`) seams across `gap <= 4` while skipping lowercase/indented."""
    from lanterns.extraction.page_seam_verifier import (
        crop_aligned_seam_strip,
        find_terminal_prose_seam_candidates,
    )

    p1 = _page(
        1,
        [
            _blk("p0001-b0001", 1, "letter_header", "EPISTLE I", epistolary_transition="starts_new_letter"),
            _blk(
                "p0001-b0002",
                1,
                "body",
                "Gather and save your time.<fnref>a</fnref>",
                continues_to_next=False,
                bbox=[80, 720, 880, 820],
            ),
            _blk("p0001-b0003", 1, "footnote", "Note text.", bbox=[80, 850, 880, 930]),
        ],
        folio="1",
    )
    # Recto slice gap == 2 (page 1 -> page 3)
    p3 = _page(
        3,
        [
            _blk("p0003-b0001", 3, "running_header", "EPISTLE I", bbox=[200, 40, 700, 75]),
            _blk(
                "p0003-b0002",
                3,
                "body",
                "Hold every hour in your grasp.",
                alignment="left",
                continues_from_prev=True,
                bbox=[90, 105, 890, 420],
            ),
        ],
        folio="3",
    )
    # Lowercase continuation must NOT be flagged as a terminal seam candidate
    p5 = _page(
        5,
        [
            _blk(
                "p0005-b0001",
                5,
                "body",
                "and thus live to-day.",
                alignment="left",
                continues_from_prev=True,
            )
        ],
        folio="5",
    )
    p3.blocks[-1] = p3.blocks[-1].model_copy(update={"continues_to_next": True})

    cands = find_terminal_prose_seam_candidates([p1, p3, p5])
    assert len(cands) == 1
    assert cands[0]["left_block"].block_id == "p0001-b0002"
    assert cands[0]["right_block"].block_id == "p0003-b0002"

    pdf_path = _make_two_page_pdf(tmp_path / "source.pdf", page_count=3)
    strip_out = tmp_path / "seam_1_3.png"
    res_path = crop_aligned_seam_strip(
        cands[0]["left_block"],
        cands[0]["right_block"],
        left_page=p1,
        right_page=p3,
        run_dir=None,
        source_pdf=pdf_path,
        out_path=strip_out,
    )
    assert res_path is not None and Path(res_path).is_file()


def test_layer_b_two_stage_seam_verifier_and_end_to_end_compile(tmp_path: Path) -> None:
    """Stage-1 Flash short-circuits continuations; Stage-2 Hydrogen confirms breaks -> `seam_breaks_auto.json` -> `$0` compile."""
    from lanterns.extraction.page_seam_verifier import verify_cross_page_paragraph_seams

    run_dir = tmp_path / "runs" / "seneca-test" / "run-v1"
    (run_dir / "pages").mkdir(parents=True)
    pdf_path = _make_two_page_pdf(tmp_path / "seneca.pdf", page_count=3)

    p1 = _page(
        1,
        [
            _blk("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
            _blk(
                "p0001-b0002",
                1,
                "body",
                "The craze for athletics is also analyzed and rebuked (XV.).",
                alignment="indented",
                continues_to_next=False,
            ),
        ],
    )
    p2 = _page(
        2,
        [
            _blk(
                "p0002-b0001",
                2,
                "body",
                "The Epistles contain also, of course, the usual literary types.",
                alignment="left",
                continues_from_prev=True,
                continues_to_next=False,
            )
        ],
    )
    p3 = _page(
        3,
        [
            _blk(
                "p0003-b0001",
                3,
                "body",
                "Genuine flush continuation sentence.",
                alignment="left",
                continues_from_prev=True,
            )
        ],
    )
    for pg in (p1, p2, p3):
        (run_dir / "pages" / f"page_{pg.page_number:04d}.json").write_text(pg.model_dump_json(indent=2), encoding="utf-8")

    calls: list[str] = []

    class _SeamMockProvider:
        name = "mock"

        def __init__(self, spec: str) -> None:
            self.spec = spec

        def generate(self, req: ProviderRequest) -> ProviderSuccess:
            calls.append(self.spec)
            is_first_seam = "p0001-b0002" in (req.dynamic_suffix or "")
            if is_first_seam:
                data: dict[str, Any] = {
                    "prev_line_short": True,
                    "first_line_indented": True,
                    "verdict": "new_paragraph",
                }
            else:
                data = {
                    "prev_line_short": False,
                    "first_line_indented": False,
                    "verdict": "same_paragraph_continuation",
                }
            return ProviderSuccess(data=data, raw_response=data, provenance={"input_tokens": 1000, "output_tokens": 20})

    ledger = CostLedger(tmp_path / "ledger.jsonl", ceiling_usd=0.25)
    seam_report = verify_cross_page_paragraph_seams(
        run_dir=run_dir,
        source_pdf=pdf_path,
        ledger=ledger,
        provider_factory=lambda spec: _SeamMockProvider(spec),
    )
    # Seam 1->2 triggers Flash + Hydrogen confirmation (2 calls); Seam 2->3 short-circuits on Flash (1 call) = 3 calls total
    assert seam_report["candidates_checked"] == 2
    assert seam_report["breaks_confirmed"] == 1
    assert calls.count("gemini/gemini-3.8-flash") == 2
    assert calls.count("gemini/gemini-4-hydrogen") == 1
    assert (run_dir / "ir" / "seam_breaks_auto.json").is_file()

    ast = compile_collection_ast(book_id="seneca-test", run_dir=run_dir, repo_root=tmp_path)
    letter_blocks = ast.letters[0].blocks
    assert letter_blocks[1].block_id == "p0001-b0002" and letter_blocks[1].continues_to_next is False
    assert letter_blocks[2].block_id == "p0002-b0001" and letter_blocks[2].continues_from_prev is False
    assert letter_blocks[2].alignment == "indented"
    # Seam 2->3 remained joined!
    assert letter_blocks[2].continues_to_next is True
    assert letter_blocks[3].block_id == "p0003-b0001" and letter_blocks[3].continues_from_prev is True

    # Plane-2 `set_continuation` override MUST beat `seam_breaks_auto.json`!
    override_corr = [
        {
            "correction_id": "force-join-p2",
            "page_number": 2,
            "block_id": "p0002-b0001",
            "anchor_text": "The Epistles contain also",
            "op": "set_continuation",
            "replacement_alignment": "left",
            "replacement_continues_from_prev": True,
            "source": "human",
        }
    ]
    ast_overridden = compile_collection_ast(
        book_id="seneca-test",
        run_dir=run_dir,
        repo_root=tmp_path,
        corrections=override_corr,
    )
    lb_ovr = ast_overridden.letters[0].blocks
    assert lb_ovr[1].continues_to_next is True and lb_ovr[2].continues_from_prev is True


def test_layer_a_pass1_prompt_and_wire_schema_encode_top_block_indent_rule() -> None:
    """`extract_epistolary_v1` and `page_extract_wire` explicitly guard top-of-page first-line indents."""
    prompt = load_prompt("extract_epistolary_v1")
    schema = load_schema("page_extract_wire")
    assert "first prose block of a page" in prompt
    assert "short of the right" in prompt
    block_props = schema["properties"]["blocks"]["items"]["properties"]
    assert "line 1" in block_props["continues_from_prev"]["description"]
    assert len(prompt.split()) <= 2000


def test_seam_verifier_calls_provider_generate_on_mock_provider(tmp_path: Path) -> None:
    """Regression test: `_invoke_seam_model` must call `provider.generate(req)`, not `extract_page(req)`."""
    from lanterns.extraction.page_seam_verifier import verify_cross_page_paragraph_seams

    run_dir = tmp_path / "runs" / "seam-mock" / "run-v1"
    (run_dir / "pages").mkdir(parents=True)
    pdf_path = _make_two_page_pdf(tmp_path / "seam.pdf", page_count=2)

    p1 = _page(
        1,
        [
            _blk("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
            _blk(
                "p0001-b0002",
                1,
                "body",
                "First page ends with a full stop.",
                alignment="indented",
                continues_to_next=False,
            ),
        ],
    )
    p2 = _page(
        2,
        [
            _blk(
                "p0002-b0001",
                2,
                "body",
                "Second page starts a new paragraph.",
                alignment="left",
                continues_from_prev=True,
                continues_to_next=False,
            )
        ],
    )
    for pg in (p1, p2):
        (run_dir / "pages" / f"page_{pg.page_number:04d}.json").write_text(pg.model_dump_json(indent=2), encoding="utf-8")

    calls: list[str] = []

    def _make_mock(spec: str) -> MockProvider:
        def _responder(_req: ProviderRequest) -> dict[str, Any]:
            calls.append(spec)
            return {
                "prev_line_short": True,
                "first_line_indented": True,
                "verdict": "new_paragraph",
            }

        return MockProvider(model=spec, responder=_responder)

    report = verify_cross_page_paragraph_seams(
        run_dir=run_dir,
        source_pdf=pdf_path,
        ledger=None,
        provider_factory=_make_mock,
    )
    assert report["candidates_checked"] == 1
    assert report["breaks_confirmed"] == 1
    assert calls == ["gemini/gemini-3.8-flash", "gemini/gemini-4-hydrogen"]
