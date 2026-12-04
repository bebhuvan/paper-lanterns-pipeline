"""Crash-resumable 50%-discount Batch VLM extraction runner with per-page FallbackRouter rescue.

ROLE: Orchestrate chunked Anthropic Message Batches & Gemini Batch API jobs with durable job-id checkpointing.
INPUTS: Candidate page list, ProviderRequest builder, primary provider, FallbackRouter, and CostLedger.
OUTPUTS: Persisted `batch_jobs.json`, `raw_wire/page_NNNN.json`, `pages/page_NNNN.json`, and populated `page_map`.
INVARIANT: Never resubmits an already-checkpointed `batch_id` on `--resume`; rescues any failed batch item via `FallbackRouter`.
"""

from __future__ import annotations

import copy
import json
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lanterns.core.atomic import atomic_write_json
from lanterns.core.cost import CostCeilingExceeded, CostLedger
from lanterns.core.models import PageIR
from lanterns.extraction.normalize import normalize_wire_to_page_ir
from lanterns.extraction.pdf_ingest import (
    PagePreflight,
    inverse_project_upright_wire_bboxes,
    render_upright_page_image,
    should_reextract_upright,
)
from lanterns.providers.base import (
    BatchItemRequest,
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    ProviderResult,
    ProviderSuccess,
    detect_page_wire_corruption,
)
from lanterns.providers.gemini_cli_harness import load_native_scan_check
from lanterns.providers.router import (
    FallbackRouter,
    _with_scanline_prefix,
    make_failed_closed_page_ir,
)

GEMINI_TERMINAL_STATES = frozenset(
    {
        "JOB_STATE_SUCCEEDED",
        "JOB_STATE_FAILED",
        "JOB_STATE_CANCELLED",
        "JOB_STATE_EXPIRED",
        "SUCCEEDED",
        "FAILED",
        "CANCELLED",
        "EXPIRED",
    }
)

QWEN_TERMINAL_STATES = frozenset({"completed", "failed", "expired", "cancelled"})


def supports_batch_extraction(provider: Any) -> bool:
    """Return True when `provider` supports 50%-discounted batch submission (or mock test mode)."""
    if hasattr(provider, "supports_batch"):
        return bool(provider.supports_batch()[0])
    return (
        hasattr(provider, "submit_message_batch")
        or hasattr(provider, "submit_batch_job")
        or getattr(provider, "name", "") == "mock"
    )


def batch_unsupported_reason(provider: Any) -> str:
    """Return a specific reason explaining why `provider` cannot run in `--batch` mode."""
    if hasattr(provider, "supports_batch"):
        ok, reason = provider.supports_batch()
        if not ok and reason:
            return reason
    return (
        f"Primary provider {getattr(provider, 'name', provider)!r} "
        f"({getattr(provider, 'model', 'unknown')}) does not support `--batch`."
    )


def _load_batch_manifest(manifest_path: Path) -> dict[str, Any]:
    if not manifest_path.is_file():
        return {"version": "batch-jobs-v1", "chunks": {}}
    try:
        return json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": "batch-jobs-v1", "chunks": {}}


def _chunk_pages(pages: list[int], chunk_size: int) -> list[list[int]]:
    step = max(1, int(chunk_size))
    return [pages[idx : idx + step] for idx in range(0, len(pages), step)]


def _submit_provider_chunk(
    provider: Any,
    chunk_id: str,
    reqs_by_cid: dict[str, ProviderRequest],
    staging_dir: Path,
) -> tuple[str, str]:
    if hasattr(provider, "submit_message_batch"):
        info = provider.submit_message_batch(list(reqs_by_cid.items()))
        return "anthropic", str(info["id"])
    if hasattr(provider, "submit_batch_job"):
        items = [BatchItemRequest(key=cid, request=req) for cid, req in reqs_by_cid.items()]
        job_name = provider.submit_batch_job(
            items,
            staging_dir / f"{chunk_id}.input.jsonl",
            display_name=f"lanterns-{chunk_id}",
        )
        return "gemini", job_name
    if hasattr(provider, "submit_openai_batch") and hasattr(provider, "supports_batch"):
        ok, reason = provider.supports_batch()
        if not ok:
            raise ValueError(reason)
        items = [BatchItemRequest(key=cid, request=req) for cid, req in reqs_by_cid.items()]
        batch_id = provider.submit_openai_batch(
            items,
            staging_dir / f"{chunk_id}.input.jsonl",
            metadata={"ds_name": f"lanterns-{chunk_id}"},
        )
        return "qwen_cloud", batch_id
    if getattr(provider, "name", "") == "mock":
        return "mock", f"mockbatch-{chunk_id}"
    raise ValueError(f"Provider {getattr(provider, 'name', provider)!r} does not support `--batch` mode.")


def _is_payload_too_large(exc: Exception) -> bool:
    status = getattr(exc, "status_code", None)
    msg = str(exc).lower()
    return status == 413 or "413" in msg or "request_too_large" in msg


def _prepare_batch_request(
    pnum: int,
    build_request_fn: Callable[[int], ProviderRequest],
    router: FallbackRouter,
) -> ProviderRequest:
    req = build_request_fn(pnum)
    if router.use_scanline_prefix:
        req = _with_scanline_prefix(req)
        if not req.prompt and router.prompt_fallback_text and not req.settings.get("cached_content"):
            req = copy.deepcopy(req)
            req.prompt = router.prompt_fallback_text
    return req


def _resolve_scan_override_pages(
    to_extract: list[int],
    router: FallbackRouter,
    preflights: dict[int, PagePreflight],
    raw_wire_dir: Path,
    pages_out_dir: Path,
    page_map: dict[int, PageIR],
) -> list[int]:
    if not router.prefer_scan_checks or router.book_dir is None:
        return list(to_extract)
    remaining: list[int] = []
    for pnum in to_extract:
        checked = load_native_scan_check(router.book_dir, pnum)
        if checked is None:
            remaining.append(pnum)
            continue
        pf = preflights[pnum]
        prov = dict(checked.provenance or {})
        extra_warns = ["jbig2_lossy_mask_risk"] if pf.uses_jbig2 else []
        atomic_write_json(
            raw_wire_dir / f"page_{pnum:04d}.json",
            {
                "page_number": pnum,
                "wire": checked.data,
                "provenance": prov,
                "attempts": [{"stage": "native_scan_check", "status": "ok"}],
            },
        )
        page_ir = normalize_wire_to_page_ir(
            checked.data,
            page_number=pnum,
            source_page_sha256=pf.source_page_sha256,
            provider=str(prov.get("provider") or "gemini_cli"),
            model=str(prov.get("model") or "scan-check"),
            harness=str(prov.get("harness") or "scan_override"),
            rescued=False,
            cost_usd=0.0,
            extra_warnings=extra_warns,
        )
        atomic_write_json(pages_out_dir / f"page_{pnum:04d}.json", page_ir.model_dump(mode="json"))
        page_map[pnum] = page_ir
    return remaining


def _submit_provider_chunk_list(
    provider: Any,
    chunk_id: str,
    reqs_by_cid: dict[str, ProviderRequest],
    staging_dir: Path,
    *,
    on_subchunk: Callable[[str, str, str, list[int], dict[str, ProviderRequest]], None] | None = None,
) -> list[tuple[str, str, str, list[int], dict[str, ProviderRequest]]]:
    try:
        backend, job_id = _submit_provider_chunk(provider, chunk_id, reqs_by_cid, staging_dir)
        pgs = [int(cid.split("-", 1)[1]) for cid in reqs_by_cid]
        if on_subchunk is not None:
            on_subchunk(chunk_id, backend, job_id, pgs, reqs_by_cid)
        return [(chunk_id, backend, job_id, pgs, reqs_by_cid)]
    except Exception as exc:
        if _is_payload_too_large(exc) and len(reqs_by_cid) > 1:
            items = list(reqs_by_cid.items())
            mid = len(items) // 2
            left = _submit_provider_chunk_list(
                provider, f"{chunk_id}a", dict(items[:mid]), staging_dir, on_subchunk=on_subchunk
            )
            right = _submit_provider_chunk_list(
                provider, f"{chunk_id}b", dict(items[mid:]), staging_dir, on_subchunk=on_subchunk
            )
            return [*left, *right]
        raise


def _check_chunk_finished(provider: Any, backend: str, job_id: str) -> tuple[bool, str]:
    if backend == "mock":
        return True, "ended"
    try:
        if backend == "anthropic":
            st = provider.retrieve_message_batch(job_id)
            proc = str(st.get("processing_status") or "")
            counts = st.get("request_counts") or {}
            summary = (
                f"{proc} (ok={counts.get('succeeded', 0)} "
                f"proc={counts.get('processing', 0)} err={counts.get('errored', 0)})"
            )
            return proc == "ended", summary
        if backend == "qwen_cloud":
            st = provider.retrieve_openai_batch(job_id)
            status = str(st.get("status") or "")
            counts = st.get("request_counts") or {}
            summary = (
                f"{status} (ok={counts.get('completed', 0)} "
                f"fail={counts.get('failed', 0)} tot={counts.get('total', 0)})"
            )
            return status in QWEN_TERMINAL_STATES, summary
        st = provider.retrieve_batch_job(job_id)
        state = str(st.get("state") or "")
        return state in GEMINI_TERMINAL_STATES, state
    except Exception as exc:
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        return False, f"poll_error: {exc}"


def _collect_provider_chunk(
    provider: Any,
    backend: str,
    job_id: str,
    reqs_by_cid: dict[str, ProviderRequest],
) -> dict[str, ProviderResult]:
    if backend == "anthropic":
        return provider.collect_message_batch_results(job_id, reqs_by_cid)
    if backend == "gemini":
        return provider.collect_batch_job_results(job_id, reqs_by_cid)
    if backend == "qwen_cloud":
        return provider.collect_openai_batch_results(job_id, reqs_by_cid)
    out: dict[str, ProviderResult] = {}
    for cid, req in reqs_by_cid.items():
        res = provider.generate(req)
        if isinstance(res, ProviderSuccess):
            prov = dict(res.provenance or {})
            prov["is_batch"] = True
            prov["cost_estimate_usd"] = round(float(prov.get("cost_estimate_usd") or 0.0) * 0.5, 8)
            res = ProviderSuccess(data=res.data, raw_response=res.raw_response, provenance=prov)
        out[cid] = res
    return out


def _maybe_upright_batch_success(
    pnum: int,
    succ: ProviderSuccess,
    req: ProviderRequest,
    router: FallbackRouter,
    ledger: CostLedger,
) -> tuple[ProviderSuccess, float, bool]:
    orient = should_reextract_upright(succ.data)
    if orient is None or router.band_split_dir is None or not req.image_paths:
        return succ, 0.0, False
    png_path = Path(req.image_paths[0])
    if not png_path.is_file():
        return succ, 0.0, False
    upright_png = render_upright_page_image(png_path, orient, router.band_split_dir / f"p{pnum:04d}_upright.png")
    up_req = copy.deepcopy(req)
    up_req.image_paths = [str(upright_png)]
    up_router = copy.copy(router)
    up_router.prefer_scan_checks = False
    up_out = up_router.execute_page(up_req, page_number=pnum, ledger=ledger)
    if up_out.failed_closed or up_out.success is None:
        return succ, up_out.total_cost_usd, False
    projected = inverse_project_upright_wire_bboxes(up_out.success.data, orient)
    merged_prov = {**(up_out.success.provenance or {}), "auto_uprighted_from": orient}
    return (
        ProviderSuccess(data=projected, raw_response=up_out.success.raw_response, provenance=merged_prov),
        up_out.total_cost_usd,
        up_out.rescued,
    )


def _persist_batch_success(
    pnum: int,
    succ: ProviderSuccess,
    req: ProviderRequest,
    pf: PagePreflight,
    reserved_usd: float,
    router: FallbackRouter,
    ledger: CostLedger,
    raw_wire_dir: Path,
    pages_out_dir: Path,
    *,
    stage: str = "tier1_batch",
    rescued: bool = False,
) -> PageIR:
    prov = dict(succ.provenance or {})
    cost = float(prov.get("cost_estimate_usd") or 0.0)
    prov_name = str(prov.get("provider") or "")
    model_name = str(prov.get("model") or "")
    harness = str(prov.get("harness") or "batch")
    ledger.release_and_record(
        reserved_usd,
        stage=stage,
        provider=prov_name,
        model=model_name,
        harness=harness,
        page_number=pnum,
        cost_usd=cost,
        input_tokens=int(prov.get("input_tokens") or 0),
        cached_input_tokens=int(prov.get("cached_input_tokens") or 0),
        output_tokens=int(prov.get("output_tokens") or 0),
        thoughts_tokens=int(prov.get("thoughts_tokens") or 0),
        is_batch=True,
        status="ok",
    )
    final_succ, extra_cost, up_rescued = _maybe_upright_batch_success(pnum, succ, req, router, ledger)
    total_cost = round(cost + extra_cost, 8)
    attempts_payload: list[dict[str, Any]] = [{"stage": stage, "status": "ok"}]
    if req.schema_name == "page_extract_wire" and (anom := detect_page_wire_corruption(final_succ.data)):
        anom_out = router.rescue_anomalous_success(
            req, final_succ, anom, page_number=pnum, ledger=ledger, base_cost=total_cost
        )
        if anom_out.success is not None:
            final_succ = anom_out.success
        total_cost = anom_out.total_cost_usd
        rescued = rescued or anom_out.rescued
        attempts_payload = [a.__dict__ for a in anom_out.attempts]
    final_prov = dict(final_succ.provenance or {})
    extra_warns = ["jbig2_lossy_mask_risk"] if pf.uses_jbig2 else []
    atomic_write_json(
        raw_wire_dir / f"page_{pnum:04d}.json",
        {
            "page_number": pnum,
            "wire": final_succ.data,
            "provenance": final_prov,
            "attempts": attempts_payload,
        },
    )
    page_ir = normalize_wire_to_page_ir(
        final_succ.data,
        page_number=pnum,
        source_page_sha256=pf.source_page_sha256,
        provider=str(final_prov.get("provider") or prov_name),
        model=str(final_prov.get("model") or model_name),
        harness=str(final_prov.get("harness") or harness),
        rescued=rescued or up_rescued,
        cost_usd=total_cost,
        extra_warnings=extra_warns,
    )
    atomic_write_json(pages_out_dir / f"page_{pnum:04d}.json", page_ir.model_dump(mode="json"))
    return page_ir


def _record_batch_item_error(
    ledger: CostLedger,
    pnum: int,
    err: ProviderError,
    reserved_usd: float,
    primary_provider: Any,
    *,
    stage: str = "tier1_batch",
) -> None:
    eprov = err.provenance or {}
    ledger.release_and_record(
        reserved_usd,
        stage=stage,
        provider=str(eprov.get("provider") or getattr(primary_provider, "name", "")),
        model=str(eprov.get("model") or getattr(primary_provider, "model", "")),
        harness="batch",
        page_number=pnum,
        cost_usd=float(eprov.get("cost_estimate_usd") or 0.0),
        input_tokens=int(eprov.get("input_tokens") or 0),
        cached_input_tokens=int(eprov.get("cached_input_tokens") or 0),
        output_tokens=int(eprov.get("output_tokens") or 0),
        thoughts_tokens=int(eprov.get("thoughts_tokens") or 0),
        is_batch=True,
        status=f"error:{err.kind.value}",
    )


def _rescue_failed_batch_page(
    pnum: int,
    req: ProviderRequest,
    err: ProviderError,
    pf: PagePreflight,
    reserved_usd: float,
    primary_provider: Any,
    router: FallbackRouter,
    ledger: CostLedger,
    raw_wire_dir: Path,
    pages_out_dir: Path,
    *,
    stage: str = "tier1_batch",
) -> PageIR:
    _record_batch_item_error(ledger, pnum, err, reserved_usd, primary_provider, stage=stage)
    outcome = router.execute_page(req, page_number=pnum, ledger=ledger, initial_error=err)
    if outcome.failed_closed or outcome.success is None:
        failed_ir = make_failed_closed_page_ir(
            pnum,
            outcome.failure_reason or err.message,
            source_page_sha256=pf.source_page_sha256,
            cost_usd=outcome.total_cost_usd,
        )
        atomic_write_json(pages_out_dir / f"page_{pnum:04d}.json", failed_ir.model_dump(mode="json"))
        return failed_ir

    succ = outcome.success
    prov = succ.provenance or {}
    extra_warns = ["jbig2_lossy_mask_risk"] if pf.uses_jbig2 else []
    atomic_write_json(
        raw_wire_dir / f"page_{pnum:04d}.json",
        {
            "page_number": pnum,
            "wire": succ.data,
            "provenance": prov,
            "attempts": [a.__dict__ for a in outcome.attempts],
        },
    )
    page_ir = normalize_wire_to_page_ir(
        succ.data,
        page_number=pnum,
        source_page_sha256=pf.source_page_sha256,
        provider=str(prov.get("provider") or ""),
        model=str(prov.get("model") or ""),
        harness=str(prov.get("harness") or "sdk"),
        rescued=True,
        cost_usd=outcome.total_cost_usd,
        extra_warnings=extra_warns,
    )
    atomic_write_json(pages_out_dir / f"page_{pnum:04d}.json", page_ir.model_dump(mode="json"))
    return page_ir


def _acquire_batch_slots(
    pages: list[int],
    ledger: CostLedger,
    preflights: dict[int, PagePreflight],
    pages_out_dir: Path,
    page_map: dict[int, PageIR],
) -> tuple[dict[int, float], bool]:
    batch_page_est = round(ledger.default_reservation_usd * 0.5, 6)
    reserved_by_p: dict[int, float] = {}
    halted = False
    for pnum in pages:
        try:
            reserved_by_p[pnum] = ledger.acquire_slot(batch_page_est)
        except CostCeilingExceeded as exc:
            halted = True
            failed_ir = make_failed_closed_page_ir(
                pnum, str(exc), source_page_sha256=preflights[pnum].source_page_sha256
            )
            atomic_write_json(pages_out_dir / f"page_{pnum:04d}.json", failed_ir.model_dump(mode="json"))
            page_map[pnum] = failed_ir
    return reserved_by_p, halted


def _resume_saved_chunks(
    *,
    remaining_pages: list[int],
    chunks_meta: dict[str, Any],
    build_request_fn: Callable[[int], ProviderRequest],
    router: FallbackRouter,
    ledger: CostLedger,
    preflights: dict[int, PagePreflight],
    pages_out_dir: Path,
    page_map: dict[int, PageIR],
) -> tuple[dict[str, tuple[str, str, list[int], dict[str, ProviderRequest], dict[int, float]]], list[int], bool]:
    """Re-attach any previously submitted batch chunks covering pages in `remaining_pages` (per-page overlap)."""
    pending: dict[str, tuple[str, str, list[int], dict[str, ProviderRequest], dict[int, float]]] = {}
    unclaimed = set(remaining_pages)
    halted = False
    for saved_cid, meta in chunks_meta.items():
        if not isinstance(meta, dict) or not meta.get("job_id") or meta.get("status") == "completed":
            continue
        raw_pages = meta.get("pages") or []
        overlap = [int(p) for p in raw_pages if int(p) in unclaimed]
        if not overlap:
            continue
        unclaimed.difference_update(overlap)
        reserved_by_p, chunk_halted = _acquire_batch_slots(overlap, ledger, preflights, pages_out_dir, page_map)
        if chunk_halted:
            halted = True
        valid_pages = [p for p in overlap if p in reserved_by_p]
        if not valid_pages:
            if halted:
                break
            continue
        reqs_by_cid = {f"page-{p:04d}": _prepare_batch_request(p, build_request_fn, router) for p in valid_pages}
        backend, job_id = str(meta["backend"]), str(meta["job_id"])
        print(f"[batch] Resuming {saved_cid} ({len(valid_pages)} pages) -> {job_id}", file=sys.stderr, flush=True)
        pending[saved_cid] = (backend, job_id, valid_pages, reqs_by_cid, reserved_by_p)
        if halted:
            break
    still_needed = [p for p in remaining_pages if p in unclaimed]
    return pending, still_needed, halted


def _submit_single_chunk(
    *,
    c_idx: int,
    c_pages: list[int],
    primary_provider: Any,
    build_request_fn: Callable[[int], ProviderRequest],
    router: FallbackRouter,
    ledger: CostLedger,
    preflights: dict[int, PagePreflight],
    pages_out_dir: Path,
    page_map: dict[int, PageIR],
    chunks_meta: dict[str, Any],
    manifest: dict[str, Any],
    manifest_path: Path,
    staging_dir: Path,
    chunk_id_override: str | None = None,
) -> tuple[list[tuple[str, str, str, list[int], dict[str, ProviderRequest], dict[int, float]]], bool]:
    chunk_id = chunk_id_override or f"chunk_{c_idx:03d}_p{c_pages[0]:04d}_p{c_pages[-1]:04d}"
    while chunk_id in chunks_meta:
        chunk_id = f"{chunk_id}_r"
    reserved_by_p, halted = _acquire_batch_slots(c_pages, ledger, preflights, pages_out_dir, page_map)
    valid_pages = [p for p in c_pages if p in reserved_by_p]
    if not valid_pages:
        return [], halted
    reqs_by_cid = {f"page-{p:04d}": _prepare_batch_request(p, build_request_fn, router) for p in valid_pages}
    entries: list[tuple[str, str, str, list[int], dict[str, ProviderRequest], dict[int, float]]] = []
    submitted_pages: set[int] = set()

    def _checkpoint_subchunk(
        sub_cid: str,
        backend: str,
        job_id: str,
        sub_pages: list[int],
        sub_reqs: dict[str, ProviderRequest],
    ) -> None:
        submitted_pages.update(sub_pages)
        sub_res = {p: reserved_by_p[p] for p in sub_pages}
        chunks_meta[sub_cid] = {
            "backend": backend,
            "job_id": job_id,
            "pages": sub_pages,
            "submitted_at": datetime.now(timezone.utc).isoformat(),
            "status": "submitted",
        }
        atomic_write_json(manifest_path, manifest)
        print(f"[batch] Submitted {sub_cid} ({len(sub_pages)} pages) -> {job_id}", file=sys.stderr, flush=True)
        entries.append((sub_cid, backend, job_id, sub_pages, sub_reqs, sub_res))

    try:
        _submit_provider_chunk_list(
            primary_provider,
            chunk_id,
            reqs_by_cid,
            staging_dir,
            on_subchunk=_checkpoint_subchunk,
        )
    except Exception:
        for pnum, res_amt in reserved_by_p.items():
            if pnum not in submitted_pages:
                ledger.release_without_spend(res_amt)
        raise
    return entries, halted


def _finalize_completed_chunk(
    *,
    cid: str,
    backend: str,
    jid: str,
    pgs: list[int],
    reqs: dict[str, ProviderRequest],
    res_map: dict[int, float],
    primary_provider: Any,
    router: FallbackRouter,
    ledger: CostLedger,
    preflights: dict[int, PagePreflight],
    raw_wire_dir: Path,
    pages_out_dir: Path,
    page_map: dict[int, PageIR],
    stage: str = "tier1_batch",
    rescued: bool = False,
    deferred_recitation: list[tuple[int, ProviderRequest, ProviderError]] | None = None,
) -> None:
    batch_results = _collect_provider_chunk(primary_provider, backend, jid, reqs)
    for pnum in pgs:
        key = f"page-{pnum:04d}"
        r_item = batch_results.get(key)
        if isinstance(r_item, ProviderSuccess):
            page_map[pnum] = _persist_batch_success(
                pnum,
                r_item,
                reqs[key],
                preflights[pnum],
                res_map[pnum],
                router,
                ledger,
                raw_wire_dir,
                pages_out_dir,
                stage=stage,
                rescued=rescued,
            )
            continue
        err_obj = (
            r_item
            if isinstance(r_item, ProviderError)
            else ProviderError(ProviderErrorKind.UNKNOWN, f"Missing batch item {key}")
        )
        if (
            deferred_recitation is not None
            and backend == "anthropic"
            and err_obj.kind == ProviderErrorKind.RECITATION
            and not router.use_scanline_prefix
        ):
            _record_batch_item_error(ledger, pnum, err_obj, res_map[pnum], primary_provider, stage=stage)
            deferred_recitation.append((pnum, reqs[key], err_obj))
            continue
        page_map[pnum] = _rescue_failed_batch_page(
            pnum,
            reqs[key],
            err_obj,
            preflights[pnum],
            res_map[pnum],
            primary_provider,
            router,
            ledger,
            raw_wire_dir,
            pages_out_dir,
            stage=stage,
        )


def _poll_pending_chunks(
    *,
    pending: dict[str, tuple[str, str, list[int], dict[str, ProviderRequest], dict[int, float]]],
    primary_provider: Any,
    router: FallbackRouter,
    ledger: CostLedger,
    preflights: dict[int, PagePreflight],
    raw_wire_dir: Path,
    pages_out_dir: Path,
    page_map: dict[int, PageIR],
    chunks_meta: dict[str, Any],
    manifest: dict[str, Any],
    manifest_path: Path,
    poll_interval_s: float,
    max_wait_s: float,
    stage: str = "tier1_batch",
    rescued: bool = False,
    deferred_recitation: list[tuple[int, ProviderRequest, ProviderError]] | None = None,
) -> None:
    deadline = time.monotonic() + max_wait_s
    while pending:
        for cid, (backend, jid, pgs, reqs, res_map) in list(pending.items()):
            done, status_txt = _check_chunk_finished(primary_provider, backend, jid)
            print(f"[batch] {cid} ({jid}): {status_txt}", file=sys.stderr, flush=True)
            if done:
                _finalize_completed_chunk(
                    cid=cid,
                    backend=backend,
                    jid=jid,
                    pgs=pgs,
                    reqs=reqs,
                    res_map=res_map,
                    primary_provider=primary_provider,
                    router=router,
                    ledger=ledger,
                    preflights=preflights,
                    raw_wire_dir=raw_wire_dir,
                    pages_out_dir=pages_out_dir,
                    page_map=page_map,
                    stage=stage,
                    rescued=rescued,
                    deferred_recitation=deferred_recitation,
                )
                chunks_meta[cid]["status"] = "completed"
                chunks_meta[cid]["completed_at"] = datetime.now(timezone.utc).isoformat()
                atomic_write_json(manifest_path, manifest)
                pending.pop(cid, None)
        if pending:
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Batch jobs still pending after {max_wait_s}s: {sorted(pending)}")
            time.sleep(poll_interval_s)


def _run_batched_scanline_rescue(
    *,
    deferred: list[tuple[int, ProviderRequest, ProviderError]],
    primary_provider: Any,
    router: FallbackRouter,
    ledger: CostLedger,
    preflights: dict[int, PagePreflight],
    raw_wire_dir: Path,
    pages_out_dir: Path,
    page_map: dict[int, PageIR],
    chunks_meta: dict[str, Any],
    manifest: dict[str, Any],
    manifest_path: Path,
    staging_dir: Path,
    chunk_size: int,
    poll_interval_s: float,
    max_wait_s: float,
) -> None:
    """Submit a 50%-discounted Wave-2 `[L01]` scanline Message Batch for Anthropic content-filter hits."""
    if not deferred or not hasattr(primary_provider, "submit_message_batch"):
        return
    req_by_page = {pnum: req for pnum, req, _err in deferred}
    wave2_router = copy.copy(router)
    wave2_router.use_scanline_prefix = True
    pending: dict[str, tuple[str, str, list[int], dict[str, ProviderRequest], dict[int, float]]] = {}
    deferred_pages = [pnum for pnum, _r, _e in deferred]
    for idx, c_pages in enumerate(_chunk_pages(deferred_pages, chunk_size), start=1):
        cid_prefix = f"t2_scanline_{idx:03d}_p{c_pages[0]:04d}_p{c_pages[-1]:04d}"
        entries, chunk_halted = _submit_single_chunk(
            c_idx=idx,
            c_pages=c_pages,
            primary_provider=primary_provider,
            build_request_fn=lambda p, m=req_by_page: m[p],
            router=wave2_router,
            ledger=ledger,
            preflights=preflights,
            pages_out_dir=pages_out_dir,
            page_map=page_map,
            chunks_meta=chunks_meta,
            manifest=manifest,
            manifest_path=manifest_path,
            staging_dir=staging_dir,
            chunk_id_override=cid_prefix,
        )
        for entry in entries:
            pending[entry[0]] = entry[1:]
        if chunk_halted:
            break
    if pending:
        _poll_pending_chunks(
            pending=pending,
            primary_provider=primary_provider,
            router=wave2_router,
            ledger=ledger,
            preflights=preflights,
            raw_wire_dir=raw_wire_dir,
            pages_out_dir=pages_out_dir,
            page_map=page_map,
            chunks_meta=chunks_meta,
            manifest=manifest,
            manifest_path=manifest_path,
            poll_interval_s=poll_interval_s,
            max_wait_s=max_wait_s,
            stage="tier2_scanline_batch",
            rescued=True,
            deferred_recitation=None,
        )


def execute_batch_candidate_pages(
    *,
    to_extract: list[int],
    primary_provider: Any,
    build_request_fn: Callable[[int], ProviderRequest],
    router: FallbackRouter,
    ledger: CostLedger,
    preflights: dict[int, PagePreflight],
    run_root: Path,
    raw_wire_dir: Path,
    pages_out_dir: Path,
    page_map: dict[int, PageIR],
    resume: bool = True,
    chunk_size: int = 25,
    poll_interval_s: float = 10.0,
    max_wait_s: float = 7200.0,
) -> None:
    """Submit, checkpoint, poll, and collect 50%-discounted VLM batches across `to_extract`."""
    if not to_extract:
        return
    if not supports_batch_extraction(primary_provider):
        raise ValueError(batch_unsupported_reason(primary_provider))

    remaining = _resolve_scan_override_pages(
        to_extract, router, preflights, raw_wire_dir, pages_out_dir, page_map
    )
    if not remaining:
        return

    manifest_path = run_root / "batch_jobs.json"
    staging_dir = run_root / "batch_staging"
    manifest = _load_batch_manifest(manifest_path) if resume else {"version": "batch-jobs-v1", "chunks": {}}
    chunks_meta: dict[str, Any] = manifest.setdefault("chunks", {})

    pending: dict[str, tuple[str, str, list[int], dict[str, ProviderRequest], dict[int, float]]] = {}
    halted = False
    if resume:
        pending, remaining, halted = _resume_saved_chunks(
            remaining_pages=remaining,
            chunks_meta=chunks_meta,
            build_request_fn=build_request_fn,
            router=router,
            ledger=ledger,
            preflights=preflights,
            pages_out_dir=pages_out_dir,
            page_map=page_map,
        )

    if not halted and remaining:
        for c_idx, c_pages in enumerate(_chunk_pages(remaining, chunk_size), start=1):
            entries, chunk_halted = _submit_single_chunk(
                c_idx=c_idx,
                c_pages=c_pages,
                primary_provider=primary_provider,
                build_request_fn=build_request_fn,
                router=router,
                ledger=ledger,
                preflights=preflights,
                pages_out_dir=pages_out_dir,
                page_map=page_map,
                chunks_meta=chunks_meta,
                manifest=manifest,
                manifest_path=manifest_path,
                staging_dir=staging_dir,
            )
            for entry in entries:
                pending[entry[0]] = entry[1:]
            if chunk_halted:
                break

    deferred_recitation: list[tuple[int, ProviderRequest, ProviderError]] = []
    if pending:
        _poll_pending_chunks(
            pending=pending,
            primary_provider=primary_provider,
            router=router,
            ledger=ledger,
            preflights=preflights,
            raw_wire_dir=raw_wire_dir,
            pages_out_dir=pages_out_dir,
            page_map=page_map,
            chunks_meta=chunks_meta,
            manifest=manifest,
            manifest_path=manifest_path,
            poll_interval_s=poll_interval_s,
            max_wait_s=max_wait_s,
            stage="tier1_batch",
            rescued=False,
            deferred_recitation=deferred_recitation,
        )

    if deferred_recitation:
        _run_batched_scanline_rescue(
            deferred=deferred_recitation,
            primary_provider=primary_provider,
            router=router,
            ledger=ledger,
            preflights=preflights,
            raw_wire_dir=raw_wire_dir,
            pages_out_dir=pages_out_dir,
            page_map=page_map,
            chunks_meta=chunks_meta,
            manifest=manifest,
            manifest_path=manifest_path,
            staging_dir=staging_dir,
            chunk_size=chunk_size,
            poll_interval_s=poll_interval_s,
            max_wait_s=max_wait_s,
        )
