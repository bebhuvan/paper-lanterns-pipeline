"""Surgical 450-DPI isolated crop verification and `gemini-decision-1` / VLM boundary arbitration.

Operates non-mutatingly on an extracted run (`workspace/runs/` or `workspace/experiments/`),
emitting a validated `correction-v2` proposal ready for `lanterns intake`.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from lanterns.core.atomic import atomic_write_json
from lanterns.core.config import BookConfig, load_prompt, validate_data
from lanterns.core.cost import CostCeilingExceeded, CostLedger
from lanterns.core.models import FURNITURE_BLOCK_TYPES, BlockIR, PageIR
from lanterns.core.paths import RepoPaths
from lanterns.core.pricing import conservative_call_reservation_usd, ensure_priced_routes, parse_model_route
from lanterns.core.tags import extract_inline_markers, parse_tagged_text
from lanterns.extraction.normalize import split_note_label_markers
from lanterns.extraction.pdf_ingest import crop_normalized_bbox
from lanterns.extraction.pipeline import load_run_pages
from lanterns.extraction.proof_overlay import (
    is_human_protected_page,
    load_proof_ledger,
    record_machine_reread,
)
from lanterns.providers.base import DecisionBatchResult, ProviderError, ProviderRequest, ProviderSuccess
from lanterns.providers.gemini import GeminiProvider
from lanterns.providers.router import build_provider

_MULTI_DIGIT_RE = re.compile(r"\b\d[\d,]{2,}\b")
_ANY_DIGIT_RE = re.compile(r"\b\d[\d,]*\b")
_UNICODE_WORD_RE = re.compile(r"(?<!\w)[^\W\d_]{3,}(?!\w)")
_OPTICAL_RISK_WARNINGS = frozenset(
    {"low_optical_dpi", "degraded_scan", "bleed_through", "faint_print", "jbig2_lossy_mask_risk"}
)


def _extract_cap_words(text: str) -> list[str]:
    return [w for w in _UNICODE_WORD_RE.findall(text) if w[0].isupper()]


def _ascii_base_fold(word: str) -> str:
    decomp = unicodedata.normalize("NFKD", word)
    return "".join(ch for ch in decomp if not unicodedata.combining(ch)).casefold()


def _glyph_confusion_skeleton(word: str) -> str:
    folded = _ascii_base_fold(word)
    for src, dst in (("rn", "m"), ("cl", "d"), ("vv", "w"), ("li", "h")):
        folded = folded.replace(src, dst)
    return folded


def _load_witness_map(run_dir: Path) -> dict[int, str]:
    wit_dir = run_dir / "witnesses"
    if not wit_dir.is_dir():
        return {}
    out: dict[int, str] = {}
    for p in sorted(wit_dir.glob("page_*.txt")):
        digits = "".join(ch for ch in p.stem if ch.isdigit())
        if digits:
            out[int(digits)] = p.read_text(encoding="utf-8", errors="replace")
    return out


def collect_epistolary_hotspots(
    pages: list[PageIR],
    witness_by_page: dict[int, str],
    *,
    protected_pages: set[int] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Identify $0 block-level text hotspots and ambiguous epistolary boundary candidates."""
    sacred = frozenset(protected_pages or ())
    proper_counts: Counter[str] = Counter()
    for page in pages:
        for blk in page.blocks:
            if blk.type not in FURNITURE_BLOCK_TYPES:
                proper_counts.update(_extract_cap_words(blk.plain_text))

    crop_targets: list[dict[str, Any]] = []
    boundary_targets: list[dict[str, Any]] = []
    for page in pages:
        if not page.failed_closed and page.page_number not in sacred:
            _collect_page_hotspots(
                page,
                witness_by_page.get(page.page_number, ""),
                proper_counts,
                crop_targets,
                boundary_targets,
            )
    return {"crop_targets": crop_targets, "boundary_targets": boundary_targets}


def _collect_page_hotspots(
    page: PageIR,
    witness_txt: str,
    proper_counts: Counter[str],
    crop_targets: list[dict[str, Any]],
    boundary_targets: list[dict[str, Any]],
) -> None:
    wit_unwrapped = re.sub(r"-\s*\n\s*", "", witness_txt)
    wit_nums = {m.replace(",", "") for m in _MULTI_DIGIT_RE.findall(witness_txt)}
    wit_all_nums = {m.replace(",", "") for m in _ANY_DIGIT_RE.findall(witness_txt)}
    wit_caps = set(_extract_cap_words(wit_unwrapped))
    wit_skeletons = {_glyph_confusion_skeleton(w): w for w in _UNICODE_WORD_RE.findall(wit_unwrapped)}
    page_warns = [w for w in (page.warning_codes or []) if w in _OPTICAL_RISK_WARNINGS]
    callouts: list[str] = []
    note_labels: set[str] = set()
    seen_sig = False
    flagged_bids: set[str] = set()

    for idx, blk in enumerate(page.blocks):
        if blk.type in FURNITURE_BLOCK_TYPES:
            continue
        reasons = _inspect_block_reasons(
            blk, wit_nums, wit_all_nums, wit_caps, wit_skeletons, proper_counts, page_warns
        )
        if reasons and blk.bbox != [0, 0, 1000, 1000]:
            crop_targets.append({"page_number": page.page_number, "block": blk, "reasons": reasons})
            flagged_bids.add(blk.block_id)

        if blk.type == "footnote":
            note_labels.update(split_note_label_markers(blk.note_label))
        else:
            callouts.extend(extract_inline_markers(blk.tagged_text))

        seen_sig = _track_boundary_candidate(page, idx, blk, seen_sig, boundary_targets)

    unmatched = [c for c in dict.fromkeys(callouts) if c not in note_labels]
    fn_blocks = [
        b for b in page.blocks if b.type == "footnote" and b.bbox != [0, 0, 1000, 1000] and b.block_id not in flagged_bids
    ]
    if unmatched and fn_blocks:
        crop_targets.append(
            {
                "page_number": page.page_number,
                "block": fn_blocks[0],
                "reasons": [f"unmatched_callout:{','.join(unmatched[:4])}"],
            }
        )


def _track_boundary_candidate(
    page: PageIR,
    idx: int,
    blk: BlockIR,
    seen_sig: bool,
    boundary_targets: list[dict[str, Any]],
) -> bool:
    if blk.epistolary_transition == "starts_new_letter":
        seen_sig = False
    elif blk.type in {"salutation", "letter_header", "dateline"} and seen_sig and idx > 0:
        boundary_targets.append(
            {
                "page_number": page.page_number,
                "prev_block": page.blocks[idx - 1],
                "candidate_block": blk,
                "reason": "opener_after_signature_without_transition",
            }
        )
        seen_sig = False
    if blk.type == "signature":
        return True
    return seen_sig


def _has_one_char_match(target: str, candidates: set[str], *, same_initial: bool = False) -> bool:
    for cand in candidates:
        if len(cand) != len(target):
            continue
        if same_initial and _ascii_base_fold(cand[0]) != _ascii_base_fold(target[0]):
            continue
        if sum(a != b for a, b in zip(cand, target)) == 1:
            return True
    return False


def _has_short_digit_diff(blk: BlockIR, wit_all_nums: set[str]) -> str | None:
    if blk.type not in {"letter_header", "dateline"} or not wit_all_nums:
        return None
    for raw_num in _ANY_DIGIT_RE.findall(blk.plain_text):
        norm = raw_num.replace(",", "")
        if 1 <= len(norm) <= 2 and norm not in wit_all_nums:
            return raw_num
    return None


def _has_proper_or_confusion_diff(
    blk: BlockIR,
    wit_caps: set[str],
    wit_skeletons: dict[str, str],
    proper_counts: Counter[str],
) -> str | None:
    for word in _extract_cap_words(blk.plain_text):
        if word in wit_caps:
            continue
        skel = _glyph_confusion_skeleton(word)
        wit_match = wit_skeletons.get(skel)
        if wit_match and wit_match.casefold() != word.casefold():
            return word
        if proper_counts[word] <= 2 and _has_one_char_match(word, wit_caps, same_initial=True):
            return word
    return None


def _inspect_block_reasons(
    blk: BlockIR,
    wit_nums: set[str],
    wit_all_nums: set[str],
    wit_caps: set[str],
    wit_skeletons: dict[str, str],
    proper_counts: Counter[str],
    page_warns: list[str],
) -> list[str]:
    reasons: list[str] = []
    if "<unclear>" in blk.tagged_text or any(sp.tag == "unclear" for sp in blk.spans):
        reasons.append("unclear_span")
    for raw_num in _MULTI_DIGIT_RE.findall(blk.plain_text):
        norm = raw_num.replace(",", "")
        if len(norm) >= 3 and norm not in wit_nums and _has_one_char_match(norm, wit_nums):
            reasons.append(f"witness_numeric_diff:{raw_num}")
            break
    short_diff = _has_short_digit_diff(blk, wit_all_nums)
    if short_diff:
        reasons.append(f"header_digit_diff:{short_diff}")
    prop_diff = _has_proper_or_confusion_diff(blk, wit_caps, wit_skeletons, proper_counts)
    if prop_diff:
        reasons.append(f"witness_proper_noun_diff:{prop_diff}")
    if page_warns and blk.type in {"letter_header", "dateline", "signature", "footnote"} and not reasons:
        reasons.append(f"page_warning:{page_warns[0]}")
    return reasons


def _persist_hotspot_confirmations(
    book_id: str,
    pages_by_num: dict[int, PageIR],
    verifications: list[dict[str, Any]],
    *,
    verify_id: str,
    reviewer_id: str,
    repo_root: Path,
) -> None:
    confirmed_by_page: dict[int, list[str]] = {}
    reread_by_page: dict[int, list[str]] = {}
    for v in verifications:
        verdict = str(v.get("verdict") or "")
        if verdict not in {"confirmed", "propose_set_text"}:
            continue
        pnum = int(v["page_number"])
        bid = str(v["block_id"])
        reread_by_page.setdefault(pnum, []).append(bid)
        if verdict == "confirmed":
            confirmed_by_page.setdefault(pnum, []).append(bid)

    for pnum, conf_ids in sorted(confirmed_by_page.items()):
        page_obj = pages_by_num.get(pnum)
        sha = page_obj.source_page_sha256 if page_obj is not None else ""
        record_machine_reread(
            book_id,
            page_number=pnum,
            source_page_sha256=sha,
            confirmed_block_ids=conf_ids,
            reread_block_ids=reread_by_page.get(pnum, conf_ids),
            method="machine_reread",
            verify_id=verify_id,
            reviewer=reviewer_id,
            repo_root=repo_root,
        )


def verify_hotspots(
    book_id: str,
    *,
    run_id: str | None = None,
    verify_id: str | None = None,
    cost_ceiling_usd: float = 0.10,
    model: str | None = None,
    source_pdf: str | Path | None = None,
    crop_provider_override: Any = None,
    decision_provider_override: Any = None,
    persist_confirmations: bool = True,
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Run 450-DPI isolated crop verification + `gemini-decision-1` / VLM boundary arbitration."""
    repo = RepoPaths.from_root(repo_root)
    book = BookConfig.load(book_id, paths=repo)
    target_run_id = book.resolve_run_id(run_id)
    base_run_dir = repo.find_run_dir(book_id, target_run_id)
    pages = load_run_pages(base_run_dir)
    pages_by_num = {p.page_number: p for p in pages}
    witness_map = _load_witness_map(base_run_dir)
    proof_ledger = load_proof_ledger(book_id, repo_root=repo.root)
    protected_pages = {
        int(k)
        for k, rec in (proof_ledger.get("pages") or {}).items()
        if str(k).isdigit() and is_human_protected_page(rec)
    }

    pdf_path = book.resolve_source_pdf_path(source_pdf, paths=repo)
    settings = book.resolved_extraction_settings(paths=repo)
    crop_route = model or str(settings.get("hotspot_model") or "gemini/gemini-4-hydrogen")
    decision_route = str(settings.get("decision_model") or "gemini/gemini-decision-1")
    boundary_route = str(settings.get("boundary_model") or "gemini/gemini-4-hydrogen")

    crop_prov_name, crop_mod_name = parse_model_route(crop_route)
    dec_prov_name, dec_mod_name = parse_model_route(decision_route)
    bnd_prov_name, bnd_mod_name = parse_model_route(boundary_route)

    if crop_provider_override is None and crop_prov_name != "mock":
        ensure_priced_routes(
            [(crop_prov_name, crop_mod_name), (dec_prov_name, dec_mod_name), (bnd_prov_name, bnd_mod_name)],
            root=str(repo.root),
        )

    crop_provider = crop_provider_override or build_provider(crop_prov_name, crop_mod_name)
    boundary_provider = (
        crop_provider_override
        if crop_provider_override is not None
        else (
            crop_provider
            if (bnd_prov_name, bnd_mod_name) == (crop_prov_name, crop_mod_name)
            else build_provider(bnd_prov_name, bnd_mod_name)
        )
    )
    decision_provider = decision_provider_override or (
        GeminiProvider(model=dec_mod_name) if dec_prov_name == "gemini" and crop_prov_name != "mock" else boundary_provider
    )

    eff_verify_id = verify_id or f"verify-{target_run_id}-{datetime.now(timezone.utc).strftime('%H%M%S')}"
    verify_dir = repo.run_dir(book_id, eff_verify_id, kind="experiment")
    crops_dir = verify_dir / "crops"
    crops_dir.mkdir(parents=True, exist_ok=True)

    reserve_est = (
        0.0
        if getattr(crop_provider, "name", "") == "mock"
        else conservative_call_reservation_usd(crop_prov_name, crop_mod_name, is_crop=True, root=str(repo.root))
    )
    ledger = CostLedger(verify_dir / "cost_ledger.jsonl", ceiling_usd=cost_ceiling_usd, default_reservation_usd=reserve_est)

    hotspots = collect_epistolary_hotspots(pages, witness_map, protected_pages=protected_pages)
    crop_prompt = load_prompt("hotspot_crop_verify_v1", root=str(repo.root))
    arbiter_prompt = load_prompt("boundary_arbiter_v1", root=str(repo.root))
    now_iso = datetime.now(timezone.utc).isoformat()
    reviewer_id = f"verify-hotspots:{getattr(crop_provider, 'model', crop_mod_name)}"

    corrections: list[dict[str, Any]] = []
    verifications: list[dict[str, Any]] = []

    _verify_crop_targets(
        targets=hotspots["crop_targets"],
        pdf_path=pdf_path,
        base_run_dir=base_run_dir,
        crops_dir=crops_dir,
        crop_prompt=crop_prompt,
        crop_provider=crop_provider,
        ledger=ledger,
        verify_id=eff_verify_id,
        reviewer_id=reviewer_id,
        now_iso=now_iso,
        corrections=corrections,
        verifications=verifications,
    )
    _arbitrate_boundary_targets(
        targets=hotspots["boundary_targets"],
        decision_provider=decision_provider,
        dec_mod_name=dec_mod_name,
        boundary_provider=boundary_provider,
        arbiter_prompt=arbiter_prompt,
        ledger=ledger,
        verify_id=eff_verify_id,
        reviewer_id=reviewer_id,
        now_iso=now_iso,
        corrections=corrections,
        verifications=verifications,
    )
    ledger.flush()

    if persist_confirmations and verifications:
        _persist_hotspot_confirmations(
            book_id,
            pages_by_num,
            verifications,
            verify_id=eff_verify_id,
            reviewer_id=reviewer_id,
            repo_root=repo.root,
        )

    proposal_doc = {
        "version": "correction-v2",
        "book_id": book_id,
        "run_id": target_run_id,
        "reviewer": reviewer_id,
        "generated_by": "verify-hotspots",
        "created_at": now_iso,
        "corrections": corrections,
    }
    validate_data("correction_v2", proposal_doc, root=str(repo.root))
    proposal_path = verify_dir / "hotspot_proposal.json"
    report_path = verify_dir / "hotspot_report.json"
    atomic_write_json(proposal_path, proposal_doc)

    report = {
        "book_id": book_id,
        "run_id": target_run_id,
        "verify_id": eff_verify_id,
        "verify_dir": str(verify_dir),
        "proposal_path": str(proposal_path),
        "skipped_human_pages": sorted(protected_pages),
        "crop_hotspot_count": len(hotspots["crop_targets"]),
        "boundary_hotspot_count": len(hotspots["boundary_targets"]),
        "proposed_corrections_count": len(corrections),
        "total_spend_usd": round(ledger.total_spent_usd, 6),
        "verifications": verifications,
    }
    atomic_write_json(report_path, report)
    return report


def _record_crop_spend(
    ledger: CostLedger,
    crop_provider: Any,
    reserved: float,
    prov: dict[str, Any],
    pnum: int,
    *,
    status: str = "ok",
) -> None:
    if getattr(crop_provider, "name", "") == "mock":
        return
    ledger.release_and_record(
        reserved,
        stage="hotspot_crop_450dpi",
        provider=str(prov.get("provider") or "gemini"),
        model=str(prov.get("model") or "unknown"),
        cost_usd=float(prov.get("cost_estimate_usd") or 0.0),
        page_number=pnum,
        input_tokens=int(prov.get("input_tokens") or 0),
        output_tokens=int(prov.get("output_tokens") or 0),
        thoughts_tokens=int(prov.get("thoughts_tokens") or 0),
        status=status,
    )


def _select_target_zoom_raw(blk: BlockIR, z_blocks: list[dict[str, Any]]) -> str:
    non_empty = [zb for zb in z_blocks if str(zb.get("text") or "").strip()]
    if not non_empty:
        return ""
    if len(non_empty) > 1 and len(blk.plain_text) >= 12:
        same_type = [
            zb
            for zb in non_empty
            if str(zb.get("type") or "") == blk.type
            and 0.70 <= len(str(zb.get("text") or "")) / max(1, len(blk.tagged_text)) <= 1.40
        ]
        if len(same_type) == 1:
            return str(same_type[0].get("text") or "").strip()
    joiner = "\n" if blk.line_breaks_preserved else " "
    return joiner.join(str(zb.get("text") or "").strip() for zb in non_empty)


def _apply_zoom_comparison(
    blk: BlockIR,
    pnum: int,
    reasons: list[str],
    res_data: dict[str, Any],
    *,
    verify_id: str,
    reviewer_id: str,
    now_iso: str,
    corrections: list[dict[str, Any]],
    verifications: list[dict[str, Any]],
) -> None:
    z_blocks = res_data.get("blocks") or []
    z_raw = _select_target_zoom_raw(blk, z_blocks)
    z_tagged, z_plain, _ = parse_tagged_text(z_raw)
    old_unclear = blk.tagged_text.count("<unclear>")
    new_unclear = z_tagged.count("<unclear>")
    ratio = len(z_plain) / float(max(1, len(blk.plain_text)))
    ratio_ok = True if len(blk.plain_text) < 12 else (0.55 <= ratio <= 1.65)
    keep_change = bool(z_plain and z_tagged != blk.tagged_text and new_unclear <= old_unclear and ratio_ok)
    if keep_change:
        corrections.append(
            {
                "correction_id": f"hs-{verify_id}-{blk.block_id}",
                "page_number": pnum,
                "block_id": blk.block_id,
                "block_id_hint": blk.block_id,
                "anchor_text": blk.plain_text[:160],
                "op": "set_text",
                "replacement_tagged_text": z_tagged,
                "source": "machine",
                "reviewer": reviewer_id,
                "note": f"450-DPI isolated crop verification ({', '.join(reasons)}).",
                "created_at": now_iso,
            }
        )
        verifications.append({"page_number": pnum, "block_id": blk.block_id, "verdict": "propose_set_text", "zoom_tagged": z_tagged})
    else:
        verifications.append({"page_number": pnum, "block_id": blk.block_id, "verdict": "confirmed"})


def _verify_crop_targets(
    *,
    targets: list[dict[str, Any]],
    pdf_path: Path | None,
    base_run_dir: Path,
    crops_dir: Path,
    crop_prompt: str,
    crop_provider: Any,
    ledger: CostLedger,
    verify_id: str,
    reviewer_id: str,
    now_iso: str,
    corrections: list[dict[str, Any]],
    verifications: list[dict[str, Any]],
) -> None:
    is_mock = getattr(crop_provider, "name", "") == "mock"
    for item in targets:
        pnum = int(item["page_number"])
        blk: BlockIR = item["block"]
        src = pdf_path if (pdf_path is not None and pdf_path.is_file()) else (base_run_dir / "renders" / f"page_{pnum:04d}.png")
        if not src.is_file():
            continue
        crop_png = crops_dir / f"crop_{blk.block_id}.png"
        try:
            crop_normalized_bbox(src, blk.bbox, crop_png, page_number=pnum, dpi=450, pad_norm=10)
            reserved = 0.0 if is_mock else ledger.acquire_slot()
        except CostCeilingExceeded:
            break
        except ValueError:
            continue

        req = ProviderRequest(
            prompt=crop_prompt,
            schema_name="page_extract_wire",
            image_paths=[str(crop_png)],
            dynamic_suffix=f"Block `{blk.block_id}` (`{blk.type}`) on page {pnum}. Reasons: {', '.join(item['reasons'])}.",
            settings={"media_resolution": "MEDIA_RESOLUTION_ULTRA_HIGH", "thinking_level": "low", "max_output_tokens": 2048},
        )
        res = crop_provider.generate(req)
        if not isinstance(res, ProviderSuccess):
            eprov = res.provenance or {}
            if not is_mock and float(eprov.get("cost_estimate_usd") or 0.0) > 0.0:
                _record_crop_spend(ledger, crop_provider, reserved, eprov, pnum, status=f"error:{res.kind.value}")
            elif reserved > 0:
                ledger.release_without_spend(reserved)
            verifications.append({"page_number": pnum, "block_id": blk.block_id, "verdict": "provider_error"})
            continue

        _record_crop_spend(ledger, crop_provider, reserved, res.provenance or {}, pnum)
        _apply_zoom_comparison(
            blk,
            pnum,
            item["reasons"],
            res.data,
            verify_id=verify_id,
            reviewer_id=reviewer_id,
            now_iso=now_iso,
            corrections=corrections,
            verifications=verifications,
        )


def _arbitrate_boundary_targets(
    *,
    targets: list[dict[str, Any]],
    decision_provider: Any,
    dec_mod_name: str,
    boundary_provider: Any,
    arbiter_prompt: str,
    ledger: CostLedger,
    verify_id: str,
    reviewer_id: str,
    now_iso: str,
    corrections: list[dict[str, Any]],
    verifications: list[dict[str, Any]],
) -> None:
    for item in targets:
        pnum = int(item["page_number"])
        prev_blk: BlockIR = item["prev_block"]
        cand_blk: BlockIR = item["candidate_block"]
        context = (
            f"Page {pnum} preceding block ({prev_blk.type}, align={prev_blk.alignment}): {prev_blk.plain_text}\n"
            f"Candidate block ({cand_blk.type}, align={cand_blk.alignment}): {cand_blk.plain_text}"
        )

        verdict = "continues_same_letter"
        if isinstance(decision_provider, GeminiProvider):
            try:
                reserved = ledger.acquire_slot(0.001)
            except CostCeilingExceeded:
                break
            dec_res = decision_provider.evaluate_decisions(
                context,
                {
                    "new_letter": {
                        "type": "noul",
                        "instructions": "Does a distinct new top-level letter begin at the candidate block (rather than an enclosure or continuation)?",
                        "criteria": {
                            "true_description": "Begins a distinct new top-level letter, postcard, or dispatch.",
                            "false_description": "Continues the preceding letter or opens an inner enclosure/editorial bridge.",
                        },
                    }
                },
                model=dec_mod_name,
            )
            if isinstance(dec_res, DecisionBatchResult) and "new_letter" in dec_res.answers:
                ans = dec_res.answers["new_letter"]
                ledger.release_and_record(
                    reserved,
                    stage="boundary_decision_api",
                    provider="gemini",
                    model=str(dec_res.provenance.get("model") or dec_mod_name),
                    cost_usd=float(dec_res.provenance.get("cost_estimate_usd") or 0.0),
                    page_number=pnum,
                    input_tokens=int(dec_res.provenance.get("input_tokens") or 0),
                )
                if ans.verdict == "yes" and ans.score >= 0.65:
                    verdict = "starts_new_letter"
                elif float(ans.confidence) < 0.85:
                    verdict = _fallback_vlm_boundary_check(
                        context, arbiter_prompt, boundary_provider, ledger=ledger, page_number=pnum
                    )
            else:
                if isinstance(dec_res, ProviderError) and float((dec_res.provenance or {}).get("cost_estimate_usd") or 0.0) > 0.0:
                    ledger.release_and_record(
                        reserved,
                        stage="boundary_decision_api",
                        provider="gemini",
                        model=dec_mod_name,
                        cost_usd=float((dec_res.provenance or {}).get("cost_estimate_usd") or 0.0),
                        page_number=pnum,
                        status=f"error:{dec_res.kind.value}",
                    )
                else:
                    ledger.release_without_spend(reserved)
                verdict = _fallback_vlm_boundary_check(
                    context, arbiter_prompt, boundary_provider, ledger=ledger, page_number=pnum
                )
        else:
            verdict = _fallback_vlm_boundary_check(
                context, arbiter_prompt, boundary_provider, ledger=ledger, page_number=pnum
            )

        if verdict == "starts_new_letter":
            corrections.append(
                {
                    "correction_id": f"bnd-{verify_id}-{cand_blk.block_id}",
                    "page_number": pnum,
                    "block_id": cand_blk.block_id,
                    "block_id_hint": cand_blk.block_id,
                    "anchor_text": cand_blk.plain_text[:160],
                    "op": "set_transition",
                    "replacement_transition": "starts_new_letter",
                    "source": "machine",
                    "reviewer": reviewer_id,
                    "note": "Calibrated boundary arbitration confirmed start of new top-level letter.",
                    "created_at": now_iso,
                }
            )
        verifications.append({"page_number": pnum, "block_id": cand_blk.block_id, "verdict": verdict})


def _fallback_vlm_boundary_check(
    context: str,
    arbiter_prompt: str,
    provider: Any,
    *,
    ledger: CostLedger | None = None,
    page_number: int = 0,
) -> str:
    arb_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["verdict", "confidence", "rationale"],
        "properties": {
            "verdict": {
                "type": "string",
                "enum": ["starts_new_letter", "continues_same_letter", "enclosure_inside_letter", "editorial_interlude"],
            },
            "confidence": {"type": "number"},
            "rationale": {"type": "string"},
        },
    }
    is_mock = getattr(provider, "name", "") == "mock"
    reserved = 0.0
    if ledger is not None and not is_mock:
        try:
            reserved = ledger.acquire_slot()
        except CostCeilingExceeded:
            return "continues_same_letter"
    req = ProviderRequest(prompt=arbiter_prompt, schema_dict=arb_schema, dynamic_suffix=context)
    res = provider.generate(req)
    prov = res.provenance or {}
    cost = float(prov.get("cost_estimate_usd") or 0.0)
    if ledger is not None and not is_mock:
        if isinstance(res, ProviderSuccess) or cost > 0.0:
            ledger.release_and_record(
                reserved,
                stage="boundary_vlm_fallback",
                provider=str(prov.get("provider") or getattr(provider, "name", "unknown")),
                model=str(prov.get("model") or getattr(provider, "model", "unknown")),
                cost_usd=cost,
                page_number=page_number,
                input_tokens=int(prov.get("input_tokens") or 0),
                output_tokens=int(prov.get("output_tokens") or 0),
                status="ok" if isinstance(res, ProviderSuccess) else f"error:{res.kind.value}",
            )
        else:
            ledger.release_without_spend(reserved)
    if isinstance(res, ProviderSuccess):
        return str(res.data.get("verdict") or "continues_same_letter")
    return "continues_same_letter"
