"""Test-first WS-04 regression suite covering A2-S06, A2-S15, A2-S16, A2-S17, A2-S18."""

from __future__ import annotations

import json
import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from google.genai import decisions as genai_decisions

from lanterns.core.config import BookConfig, RepoPaths
from lanterns.core.cost import CostLedger
from lanterns.core.models import TableCell
from lanterns.core.tags import split_tagged_cells_balanced
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.extraction.batch_runner import (
    _acquire_batch_slots,
    _rescue_failed_batch_page,
)
from lanterns.extraction.hotspot_verifier import _arbitrate_boundary_targets
from lanterns.extraction.normalize import normalize_wire_to_page_ir, repair_pages_for_compile
from lanterns.extraction.pdf_ingest import PagePreflight
from lanterns.extraction.pipeline import _build_page_provider_request, _resolve_routes, run_extraction
from lanterns.extraction.proof_overlay import _apply_single_op
from lanterns.providers.anthropic import AnthropicProvider
from lanterns.providers.base import (
    DecisionAnswer,
    DecisionBatchResult,
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    validate_wire_if_requested,
)
from lanterns.providers.gemini import GeminiProvider
from lanterns.providers.router import FallbackRouter
from lanterns.renderers.render_markdown_tei import render_scholarly_markdown
from lanterns.validation.validators import table_integrity
from tests.conftest import make_block, make_page


def test_a2_s06_table_cells_synthesis_and_md_colspan_rowspan(tmp_path: Path) -> None:
    wire = {
        "printed_folio": "26",
        "blocks": [
            {"type": "table_row", "bbox": [100, 100, 900, 140], "table_role": "total", "text": "150/-/- |  | <i>150/-/-</i>"},
            {"type": "table_row", "bbox": [100, 145, 900, 180], "table_role": "data", "text": "Single cell row"},
        ],
    }
    page = normalize_wire_to_page_ir(wire, page_number=36)
    assert [c.text for c in (page.blocks[0].cells or [])] == ["150/-/-", "", "<i>150/-/-</i>"]
    assert [c.text for c in (page.blocks[1].cells or [])] == ["Single cell row"]

    # Legacy PageIR with cells=None gets cells populated by repair_pages_for_compile unless protected
    legacy_p1 = make_page(1, [make_block("p0001-b0001", 1, "table_row", "Dr. |  | Cr.", cells=None)])
    legacy_p2 = make_page(2, [make_block("p0002-b0001", 2, "table_row", "Protected | Row", cells=None)])
    repaired = repair_pages_for_compile([legacy_p1, legacy_p2], protected_pages={2})
    assert [c.text for c in (repaired[0].blocks[0].cells or [])] == ["Dr.", "", "Cr."]
    assert repaired[1].blocks[0].cells is None

    # Markdown renderer expands both colspan and rowspan cleanly into rectangular grid
    tbl_pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
                make_block(
                    "p0001-b0002",
                    1,
                    "table_row",
                    "A | B | C",
                    table_role="header",
                    cells=[TableCell(text="A"), TableCell(text="B"), TableCell(text="C")],
                ),
                make_block(
                    "p0001-b0003",
                    1,
                    "table_row",
                    "Grp | X | 1",
                    table_role="data",
                    cells=[TableCell(text="Grp", rowspan=2), TableCell(text="X"), TableCell(text="1")],
                ),
                make_block(
                    "p0001-b0004",
                    1,
                    "table_row",
                    "Y | 2",
                    table_role="data",
                    cells=[TableCell(text="Y"), TableCell(text="2")],
                ),
                make_block(
                    "p0001-b0005",
                    1,
                    "table_row",
                    "Subtotal | 150",
                    table_role="subtotal",
                    cells=[TableCell(text="Subtotal", colspan=2), TableCell(text="150")],
                ),
            ],
        )
    ]
    ast = compile_collection_ast(tbl_pages, book_id="tbl-md", title="Tables")
    md_res = render_scholarly_markdown(ast, tmp_path / "md_out")
    md_text = Path(md_res["markdown_path"]).read_text(encoding="utf-8")
    assert "| Grp | X | 1 |" in md_text
    assert "|  | Y | 2 |" in md_text
    assert "| Subtotal |  | 150 |" in md_text

    # Inline style tags spanning '|' remain balanced across split cells
    assert split_tagged_cells_balanced("<i>A | B</i>") == ["<i>A</i>", "<i>B</i>"]
    assert split_tagged_cells_balanced("A | <fnref>1</fnref> |") == ["A", "<fnref>1</fnref>", ""]

    # Plane-2 set_text, split_block, and merge_with_next keep table_row.cells in sync (never shadowed)
    t_blk = page.blocks[0]
    edited_row = _apply_single_op(
        [t_blk], 0, {"op": "set_text", "replacement_tagged_text": "150/-/- | Moneys received | 150/-/-"}
    )[0]
    assert [c.text for c in (edited_row.cells or [])] == ["150/-/-", "Moneys received", "150/-/-"]

    # set_text preserves existing colspan/rowspan when cell count matches
    span_blk = make_block(
        "p0001-b0009",
        1,
        "table_row",
        "Subtotal | 150",
        table_role="subtotal",
        cells=[TableCell(text="Subtotal", colspan=2), TableCell(text="150")],
    )
    edited_span = _apply_single_op([span_blk], 0, {"op": "set_text", "replacement_tagged_text": "Sub-total | 150"})[0]
    assert edited_span.cells is not None
    assert edited_span.cells[0].colspan == 2 and edited_span.cells[0].text == "Sub-total"
    span_ast = compile_collection_ast(
        [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "table_row", "A | B | C", table_role="header", cells=[TableCell(text="A"), TableCell(text="B"), TableCell(text="C")]),
                    edited_span,
                ],
            )
        ],
        book_id="tbl-span-settext",
        title="Span",
    )
    span_md = Path(render_scholarly_markdown(span_ast, tmp_path / "md_span")["markdown_path"]).read_text(encoding="utf-8")
    assert "| Sub-total |  | 150 |" in span_md
    split_rows = _apply_single_op(
        [t_blk],
        0,
        {
            "op": "split_block",
            "split_blocks": [
                {"type": "table_row", "text": "A | 1"},
                {"type": "table_row", "text": "B | 2"},
            ],
        },
    )
    assert [c.text for c in (split_rows[0].cells or [])] == ["A", "1"]
    assert [c.text for c in (split_rows[1].cells or [])] == ["B", "2"]
    merged_rows = _apply_single_op(split_rows, 0, {"op": "merge_with_next"})
    assert len(merged_rows) == 1 and [c.text for c in (merged_rows[0].cells or [])] == ["A", "1 B", "2"]

    # Trailing rowspan on a short row drains cleanly without leaking into subsequent rows
    leak_pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "table_row", "Date | Item | Amount", table_role="header", cells=[TableCell(text="Date"), TableCell(text="Item"), TableCell(text="Amount")]),
                make_block("p0001-b0003", 1, "table_row", "12/8 | Tonga | Note", table_role="data", cells=[TableCell(text="12/8"), TableCell(text="Tonga"), TableCell(text="Note", rowspan=2)]),
                make_block("p0001-b0004", 1, "table_row", "13/8", table_role="data", cells=[TableCell(text="13/8")]),
                make_block("p0001-b0005", 1, "table_row", "14/8 | Postage | 3/8/-", table_role="data", cells=[TableCell(text="14/8"), TableCell(text="Postage"), TableCell(text="3/8/-")]),
            ],
        )
    ]
    leak_ast = compile_collection_ast(leak_pages, book_id="tbl-leak", title="Leak Check")
    leak_md = Path(render_scholarly_markdown(leak_ast, tmp_path / "md_leak")["markdown_path"]).read_text(encoding="utf-8")
    assert "| 13/8 |  |  |" in leak_md
    assert "| 14/8 | Postage | 3/8/- |" in leak_md
    assert "| 14/8 | Postage |  | 3/8/- |" not in leak_md


def test_a2_s15_hotspot_noul_criteria_uses_sdk_fields(tmp_path: Path) -> None:
    captured_questions: list[dict[str, Any]] = []

    class _FakeGeminiDecisionProvider(GeminiProvider):
        def __init__(self) -> None:
            super().__init__(model="gemini-decision-1", api_key="test-key")

        def evaluate_decisions(
            self,
            input_text: str,
            questions: dict[str, dict[str, Any]],
            *,
            model: str | None = None,
            image_paths: list[str] | None = None,
            timeout_ms: int = 120_000,
        ) -> DecisionBatchResult:
            captured_questions.append(questions)
            return DecisionBatchResult(
                answers={
                    "new_letter": DecisionAnswer(
                        question_id="new_letter",
                        kind="noul",
                        verdict="yes",
                        score=0.9,
                        confidence=0.95,
                    )
                },
                provenance={"model": "gemini-decision-1", "cost_estimate_usd": 0.0001, "input_tokens": 20},
            )

    targets = [
        {
            "page_number": 5,
            "prev_block": make_block("p0004-b0009", 4, "signature", "Yours, John."),
            "candidate_block": make_block("p0005-b0001", 5, "salutation", "My dear Sir,"),
        }
    ]
    ledger = CostLedger(tmp_path / "cost.jsonl", ceiling_usd=1.0, default_reservation_usd=0.01)
    corrections: list[dict[str, Any]] = []
    verifications: list[dict[str, Any]] = []
    _arbitrate_boundary_targets(
        targets=targets,
        decision_provider=_FakeGeminiDecisionProvider(),
        dec_mod_name="gemini-decision-1",
        boundary_provider=None,
        arbiter_prompt="Check boundary",
        ledger=ledger,
        verify_id="hv-1",
        reviewer_id="gemini/gemini-decision-1",
        now_iso="2026-11-24T00:00:00+00:00",
        corrections=corrections,
        verifications=verifications,
    )
    assert len(captured_questions) == 1
    crit = captured_questions[0]["new_letter"]["criteria"]
    assert "true_description" in crit and "false_description" in crit
    assert "yes" not in crit and "no" not in crit
    parsed = genai_decisions.NoulCriteria.model_validate(crit)
    assert parsed.true_description and parsed.false_description


def test_a2_s16_anthropic_batch_cache_error_prov_and_gemini_interactions_tier(tmp_path: Path) -> None:
    img_path = tmp_path / "scan_0001.png"
    img_path.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00"
        b"\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    prov = AnthropicProvider(model="claude-sonnet-5-5", api_key="test-key")
    req_default = ProviderRequest(
        prompt="Static prompt",
        image_paths=[str(img_path)],
        settings={"enable_context_cache": True},
    )
    payload_batch, _ = prov.build_payload(req_default, use_structured_format=False, is_batch=True)
    assert payload_batch["messages"][0]["content"][0].get("cache_control") == {"type": "ephemeral"}

    req_explicit_off = ProviderRequest(
        prompt="Static prompt",
        image_paths=[str(img_path)],
        settings={"enable_context_cache": True, "enable_batch_context_cache": False},
    )
    payload_off, _ = prov.build_payload(req_explicit_off, use_structured_format=False, is_batch=True)
    assert "cache_control" not in payload_off["messages"][0]["content"][0]

    built_req = _build_page_provider_request(
        png_path=img_path,
        pnum=1,
        total_pdf_pages=10,
        settings={"enable_context_cache": True, "enable_batch_context_cache": False},
        extract_prompt="Prompt",
        cache_name=None,
        dossier_hint="",
        book_dir=tmp_path,
    )
    assert built_req.settings.get("enable_batch_context_cache") is False

    # collect_message_batch_results preserves image metadata and error provenance/raw_response
    class _FakeBatchClient:
        class _MsgBatches:
            def results(self, batch_id: str) -> list[Any]:
                return [
                    SimpleNamespace(
                        custom_id="page-0001",
                        result=SimpleNamespace(
                            type="succeeded",
                            message=SimpleNamespace(
                                model_dump=lambda: {
                                    "stop_reason": "end_turn",
                                    "content": [{"type": "text", "text": json.dumps({"printed_folio": "1", "blocks": []})}],
                                    "usage": {"input_tokens": 100, "output_tokens": 50},
                                }
                            ),
                        ),
                    ),
                    SimpleNamespace(
                        custom_id="page-0002",
                        result=SimpleNamespace(
                            type="errored",
                            error={"type": "invalid_request_error", "message": "Blocked by content filtering policy"},
                            model_dump=lambda mode="json": {"type": "errored", "error": {"message": "Blocked"}},
                        ),
                    ),
                ]

        def __init__(self) -> None:
            self.messages = SimpleNamespace(batches=self._MsgBatches())

    prov._get_client = lambda timeout_s: _FakeBatchClient()  # type: ignore[method-assign]
    reqs = {
        "page-0001": ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img_path)]),
        "page-0002": ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img_path)]),
    }
    res_map = prov.collect_message_batch_results("msgbatch_1", reqs)
    succ_imgs = res_map["page-0001"].provenance["images"]  # type: ignore[union-attr]
    assert len(succ_imgs) == 1 and succ_imgs[0]["source_path"] == "scan_0001.png"
    err2 = res_map["page-0002"]
    assert isinstance(err2, ProviderError)
    assert err2.kind == ProviderErrorKind.RECITATION
    assert err2.provenance is not None and err2.provenance["is_batch"] is True
    assert err2.provenance["images"][0]["source_path"] == "scan_0001.png"
    assert err2.raw_response is not None

    # Gemini Interactions service_tier forwarding + pricing/provenance
    gprov = GeminiProvider(model="gemini-4-hydrogen", api_key="test-key")
    req_flex = ProviderRequest(prompt="P", image_paths=[str(img_path)], settings={"service_tier": "flex"})
    ikw = gprov._build_interaction_kwargs(req_flex)
    assert ikw.get("service_tier") == "flex"
    fake_interaction = SimpleNamespace(
        status="completed",
        output_text='{"printed_folio": null, "blocks": []}',
        model_dump=lambda mode="json": {
            "status": "completed",
            "usage": {"total_input_tokens": 1_000_000, "total_output_tokens": 0, "total_thought_tokens": 0},
        },
    )
    parsed_flex = gprov._parse_interaction_response(req_flex, fake_interaction, started=0.0)
    assert parsed_flex.provenance["service_tier"] == "flex"  # type: ignore[union-attr]
    req_std = ProviderRequest(prompt="P", image_paths=[str(img_path)], settings={"service_tier": "standard"})
    parsed_std = gprov._parse_interaction_response(req_std, fake_interaction, started=0.0)
    assert parsed_flex.provenance["cost_estimate_usd"] == pytest.approx(  # type: ignore[union-attr]
        parsed_std.provenance["cost_estimate_usd"] * 0.5  # type: ignore[union-attr]
    )


def test_a2_s17_batch_error_tokens_flex_reservation_and_cache_cleanup(tmp_path: Path) -> None:
    run_root = tmp_path / "run"
    raw_dir = run_root / "raw_wire"
    pages_dir = run_root / "pages"
    raw_dir.mkdir(parents=True)
    pages_dir.mkdir(parents=True)

    pf = PagePreflight(
        page_number=1,
        width_pt=400.0,
        height_pt=600.0,
        witness_text="",
        witness_char_count=0,
        global_ink_ratio=0.1,
        max_tile_ink_ratio=0.2,
        is_blank_or_tissue=False,
        uses_jbig2=False,
        is_mrc_derivative=False,
        source_page_sha256="sha-1",
    )

    class _FailPrimary:
        name = "gemini"
        model = "gemini-4-hydrogen"

        def generate(self, req: ProviderRequest) -> ProviderError:
            return ProviderError(ProviderErrorKind.RECITATION, "sync fail")

    class _OkFallback:
        name = "anthropic"
        model = "claude-sonnet-5-5"

        def generate(self, req: ProviderRequest) -> ProviderError:
            return ProviderError(ProviderErrorKind.RECITATION, "fb fail")

    ledger = CostLedger(run_root / "cost_ledger.jsonl", ceiling_usd=2.0, default_reservation_usd=0.02)
    res_amt = ledger.acquire_slot(0.01)
    err = ProviderError(
        ProviderErrorKind.RECITATION,
        "RECITATION",
        provenance={
            "provider": "gemini",
            "model": "gemini-4-hydrogen",
            "cost_estimate_usd": 0.0045,
            "input_tokens": 2500,
            "cached_input_tokens": 1200,
            "output_tokens": 45,
            "thoughts_tokens": 80,
        },
    )
    _rescue_failed_batch_page(
        1,
        ProviderRequest(prompt="Test", settings={"page_number": 1}),
        err,
        pf,
        res_amt,
        _FailPrimary(),
        FallbackRouter(_FailPrimary(), fallback_providers=[_OkFallback()]),
        ledger,
        raw_dir,
        pages_dir,
    )
    batch_err_entry = next(e for e in ledger.entries if e.get("stage") == "tier1_batch")
    assert batch_err_entry["input_tokens"] == 2500
    assert batch_err_entry["cached_input_tokens"] == 1200
    assert batch_err_entry["output_tokens"] == 45
    assert batch_err_entry["thoughts_tokens"] == 80

    # _acquire_batch_slots reserves 0.5x without double-discounting flex or shrinking ceiling capacity
    ledger_batch = CostLedger(tmp_path / "l_batch.jsonl", ceiling_usd=1.0, default_reservation_usd=0.02)
    r_batch, _ = _acquire_batch_slots([1], ledger_batch, {1: pf}, pages_dir, {})
    assert r_batch[1] == pytest.approx(0.01)

    # Pipeline deletes Gemini explicit ContextCache on non-TimeoutError batch exception, skips on TimeoutError
    import pymupdf

    repo_root = tmp_path / "repo"
    (repo_root / "sources").mkdir(parents=True)
    (repo_root / "collections").mkdir(parents=True)
    (repo_root / "books" / "btest").mkdir(parents=True)
    pdf_p = repo_root / "sources" / "btest.pdf"
    doc = pymupdf.open()
    for pno in range(1, 5):
        pg = doc.new_page()
        pg.insert_text((72, 120), f"Hello archive page {pno} text for preflight.")
    doc.save(pdf_p)
    doc.close()
    (repo_root / "books" / "btest" / "book.toml").write_text(
        '[book]\nbook_id = "btest"\ntitle = "Test"\ncollection = "world-correspondence"\nprofile = "english_epistolary"\n'
        '[source]\nsource_pdf = "sources/btest.pdf"\n',
        encoding="utf-8",
    )
    for cname in ("world-correspondence",):
        (repo_root / "collections" / f"{cname}.toml").write_text(f'slug = "{cname}"\ntitle = "Test"\n', encoding="utf-8")
    (repo_root / "prompts").mkdir()
    (repo_root / "prompts" / "extract_epistolary_v1.md").write_text("Prompt", encoding="utf-8")
    (repo_root / "config").mkdir()
    for fname in ("profiles.json", "pricing.json"):
        (repo_root / "config" / fname).write_text((Path(__file__).resolve().parents[1] / "config" / fname).read_text(encoding="utf-8"), encoding="utf-8")

    deleted_caches: list[str] = []

    class _CacheCrashGemini(GeminiProvider):
        def __init__(self, fail_mode: str) -> None:
            super().__init__(model="gemini-3.8-flash", api_key="k")
            self.fail_mode = fail_mode

        def create_context_cache(self, *args: Any, **kwargs: Any) -> str:
            return "cachedContents/test-123"

        def delete_context_cache(self, cache_name: str | None) -> None:
            if cache_name:
                deleted_caches.append(cache_name)

        def submit_batch_job(self, items: list[Any], staging_jsonl: Any = None, **kwargs: Any) -> dict[str, Any]:
            if self.fail_mode == "runtime":
                raise RuntimeError("boom before job started")
            return {"name": "batches/job-1"}

        def retrieve_batch_job(self, job_id: str) -> dict[str, Any]:
            return {"name": job_id, "state": "JOB_STATE_RUNNING"}

    with pytest.raises(RuntimeError, match="boom"):
        run_extraction(
            "btest",
            kind="experiment",
            run_id="r-rt",
            pages="1-4",
            batch=True,
            primary_provider_override=_CacheCrashGemini("runtime"),
            prefer_scan_checks=False,
            repo_root=repo_root,
        )
    assert deleted_caches == ["cachedContents/test-123"]

    # Non-timeout finished / timeout pending preserves cache only on TimeoutError
    import lanterns.extraction.pipeline as pl_mod

    orig_exec_batch = pl_mod.execute_batch_candidate_pages
    try:
        deleted_caches.clear()
        pl_mod.execute_batch_candidate_pages = lambda **kw: (_ for _ in ()).throw(TimeoutError("still pending"))  # type: ignore[assignment]
        with pytest.raises(TimeoutError):
            run_extraction(
                "btest",
                kind="experiment",
                run_id="r-to",
                pages="1-4",
                batch=True,
                primary_provider_override=_CacheCrashGemini("timeout"),
                prefer_scan_checks=False,
                repo_root=repo_root,
            )
        assert deleted_caches == []

        # Also preserve cache if an active chunk was already submitted before a non-timeout error
        sub_run = repo_root / "workspace" / "experiments" / "btest" / "r-sub"
        sub_run.mkdir(parents=True, exist_ok=True)
        (sub_run / "batch_jobs.json").write_text(
            json.dumps({"version": "batch-jobs-v1", "chunks": {"c1": {"status": "submitted"}}}),
            encoding="utf-8",
        )
        deleted_caches.clear()
        pl_mod.execute_batch_candidate_pages = lambda **kw: (_ for _ in ()).throw(RuntimeError("chunk2 crash"))  # type: ignore[assignment]
        with pytest.raises(RuntimeError, match="chunk2 crash"):
            run_extraction(
                "btest",
                kind="experiment",
                run_id="r-sub",
                pages="1-4",
                batch=True,
                primary_provider_override=_CacheCrashGemini("timeout"),
                prefer_scan_checks=False,
                repo_root=repo_root,
            )
        assert deleted_caches == []
    finally:
        pl_mod.execute_batch_candidate_pages = orig_exec_batch


def test_a2_s18_collections_no_argon_and_book_override_no_shadowing() -> None:
    real_root = Path(__file__).resolve().parents[1]
    for toml_path in sorted((real_root / "collections").glob("*.toml")):
        data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
        ext = data.get("extraction") or {}
        assert "gemini-4-argon" not in str(ext.get("hotspot_model") or ""), toml_path.name
        assert not any("qwen3-vl" in str(r) for r in ext.get("fallback_chain") or []), toml_path.name

    with pytest.raises(ValueError) as exc_info:
        GeminiProvider(model="gemini-2.5-flash", api_key="k")
    assert "gemini-4-argon" not in str(exc_info.value)

    repo = RepoPaths.from_root(real_root)
    book = BookConfig(
        book_id="override-test",
        title="Override Test",
        profile="english_epistolary",
        extraction_overrides={"primary_provider": "anthropic", "primary_model": "claude-opus-5-5"},
    )
    settings = book.resolved_extraction_settings(paths=repo)
    assert settings["primary"] == "anthropic/claude-opus-5-5"
    assert _resolve_routes(settings, None)[:2] == ("anthropic", "claude-opus-5-5")

    book_mod_only = BookConfig(
        book_id="override-mod",
        title="Override Mod",
        profile="english_epistolary",
        extraction_overrides={"primary_model": "gemini-4-hydrogen"},
    )
    s2 = book_mod_only.resolved_extraction_settings(paths=repo)
    assert s2["primary"] == "gemini/gemini-4-hydrogen"
    assert _resolve_routes(s2, None)[:2] == ("gemini", "gemini-4-hydrogen")

    book_mix_model = BookConfig(
        book_id="mix-mod",
        title="Mix Mod",
        profile="english_epistolary",
        extraction_overrides={"primary_model": "claude-opus-5-5"},
    )
    with pytest.raises(ValueError, match="mixes provider"):
        book_mix_model.resolved_extraction_settings(paths=repo)

    book_mix_prov = BookConfig(
        book_id="mix-prov",
        title="Mix Prov",
        profile="english_epistolary",
        extraction_overrides={"primary_provider": "anthropic"},
    )
    with pytest.raises(ValueError, match="mixes provider"):
        book_mix_prov.resolved_extraction_settings(paths=repo)


def test_empty_table_row_rejected_by_wire_validation_and_validator_safe_on_none_cells() -> None:
    req = ProviderRequest(prompt="p", schema_name="page_extract_wire")
    empty_wire: dict[str, Any] = {
        "printed_folio": "xiv",
        "warning_codes": [],
        "blocks": [
            {"type": "table_row", "bbox": [114, 92, 918, 102], "text": "", "table_role": "header"},
        ],
    }
    err = validate_wire_if_requested(req, empty_wire, raw_response={}, provenance={})
    assert isinstance(err, ProviderError)
    assert err.kind == ProviderErrorKind.SCHEMA_INVALID

    empty_cells_wire: dict[str, Any] = {
        "printed_folio": "xiv",
        "warning_codes": [],
        "blocks": [
            {"type": "table_row", "bbox": [114, 92, 918, 102], "text": "", "table_role": "data", "cells": []},
        ],
    }
    err2 = validate_wire_if_requested(req, empty_cells_wire, raw_response={}, provenance={})
    assert isinstance(err2, ProviderError)
    assert err2.kind == ProviderErrorKind.SCHEMA_INVALID

    valid_cells_wire: dict[str, Any] = {
        "printed_folio": "xiv",
        "warning_codes": [],
        "blocks": [
            {"type": "table_row", "bbox": [114, 92, 918, 102], "text": "", "table_role": "data", "cells": [{"text": "A"}]},
        ],
    }
    assert validate_wire_if_requested(req, valid_cells_wire, raw_response={}, provenance={}) is None

    valid_text_wire: dict[str, Any] = {
        "printed_folio": "xiv",
        "warning_codes": [],
        "blocks": [
            {"type": "table_row", "bbox": [114, 92, 918, 102], "text": "A | B", "table_role": "data"},
        ],
    }
    assert validate_wire_if_requested(req, valid_text_wire, raw_response={}, provenance={}) is None

    ast = compile_collection_ast(
        [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "table_row", "A | B", table_role="data", cells=None),
                    make_block("p0001-b0002", 1, "table_row", "", table_role="data", cells=None),
                ],
            )
        ],
        book_id="tbl-none-cells",
        title="Table None Cells",
    )
    findings = table_integrity(ast)
    assert any(f.code == "table_column_mismatch" and f.block_id == "p0001-b0002" for f in findings)
