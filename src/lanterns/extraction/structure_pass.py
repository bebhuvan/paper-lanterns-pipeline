"""Hierarchical Pass 2A/2B/2C structure pass for paper-faithful volume segmentation.

ROLE: Partition content BlockIR streams into sections (Pass 2A), compact structural-unit
tuples with optional one-level nested enclosures (Pass 2B), and multimodal boundary
verification via `gemini-decision-1` + `gemini-4-hydrogen` escalation (Pass 2C).
INPUTS: Post-wrap/post-join `BlockIR` sequence (or `run_dir` + `book_id`).
OUTPUTS: Schema-validated `structure_plan` (`ir/structure_auto.json`) with `BoundaryAnchor`s.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image

from lanterns.core.atomic import atomic_write_json
from lanterns.core.config import BookConfig, load_prompt, validate_data
from lanterns.core.cost import CostCeilingExceeded, CostLedger
from lanterns.core.display_text import parse_explicit_date_iso
from lanterns.core.models import BlockIR, PageIR, make_boundary_anchor
from lanterns.core.paths import RepoPaths
from lanterns.core.pricing import (
    conservative_call_reservation_usd,
    ensure_priced_routes,
    estimate_cost_usd,
    parse_model_route,
)
from lanterns.core.tags import extract_inline_markers, strip_footnote_callouts_plain
from lanterns.extraction.line_wraps import apply_cross_page_prose_joins, resolve_page_ir_line_wraps
from lanterns.extraction.normalize import (
    promote_page_symbol_callouts,
    repair_pages_for_compile,
    split_note_label_markers,
)
from lanterns.extraction.pdf_ingest import crop_normalized_bbox
from lanterns.extraction.pipeline import resolve_compile_pages
from lanterns.extraction.proof_overlay import apply_corrections_and_proof_overlay
from lanterns.providers.base import DecisionBatchResult, ProviderError, ProviderRequest, ProviderSuccess
from lanterns.providers.gemini import GeminiProvider
from lanterns.providers.router import build_provider

DEFAULT_PASS2A_MODEL = "gemini/gemini-3.8-flash"
DEFAULT_PASS2B_MODEL = "gemini/gemini-3.8-flash"
DEFAULT_DECISION_MODEL = "gemini/gemini-decision-1"
DEFAULT_ESCALATION_MODEL = "gemini/gemini-4-hydrogen"
DEFAULT_FALLBACK_MODEL = "anthropic/claude-sonnet-5-5"

SECTION_KINDS = ("frontmatter", "chapter", "epistolary_part", "appendix", "index", "backmatter")
UNIT_KINDS = ("letter", "diary_entry", "letter_excerpt", "narrative", "editorial_bridge", "document", "apparatus")
CHILD_KINDS = ("enclosure", "letter_excerpt", "verse_insert")
_HDR_YEAR_RE = re.compile(r"\b(?:1[4-9]\d{2}|20\d{2})\b")
_RUN_IN_STYLE_PREFIXES = ("<i>", "<b>", "<sc>")
# Pass 2C boundary-verification verdicts (distinct from Pass-1 `hotspot_verifier.py` + `boundary_arbiter_v1.md`).
PASS2C_VERDICTS = ("starts_new_letter", "starts_enclosure", "narrative_or_document", "continuation")
_QUOTE_OPEN_CHARS = ('"', "“", "'", "‘", "«", "„")
_NON_SUBSTANTIVE_OPENER_TYPES = frozenset(
    {
        "dateline",
        "letter_header",
        "margin_note",
        "ornamental_break",
        "salutation",
        "address_block",
        "heading",
        "illustration",
        "facsimile_plate",
        "caption",
    }
)
_FRAMING_ONLY_LETTER_TYPES = frozenset(
    {
        "dateline",
        "letter_header",
        "margin_note",
        "ornamental_break",
        "salutation",
        "address_block",
        "heading",
    }
)


def _has_substantive_content(blks: list[BlockIR]) -> bool:
    return any(b.type not in _NON_SUBSTANTIVE_OPENER_TYPES for b in blks)

_PASS2A_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["sections"],
    "properties": {
        "sections": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["kind", "title_plain", "start_block_id", "end_block_id"],
                "properties": {
                    "kind": {"type": "string", "enum": list(SECTION_KINDS)},
                    "title_plain": {"type": "string"},
                    "start_block_id": {"type": "string"},
                    "end_block_id": {"type": "string"},
                },
            },
        }
    },
}

_CORR_TUPLE_SCHEMA: dict[str, Any] = {
    "type": "array",
    "minItems": 2,
    "maxItems": 2,
    "prefixItems": [
        {"type": "string"},
        {"type": "string", "enum": ["person", "org"]},
    ],
}

_CHILD_TUPLE_SCHEMA: dict[str, Any] = {
    "type": "array",
    "minItems": 4,
    "maxItems": 4,
    "prefixItems": [
        {"type": "string", "enum": list(CHILD_KINDS)},
        {"type": "string"},
        {"type": "string"},
        {"type": ["string", "null"]},
    ],
}

_UNIT_TUPLE_SCHEMA: dict[str, Any] = {
    "type": "array",
    "minItems": 10,
    "maxItems": 10,
    "prefixItems": [
        {"type": "string", "enum": list(UNIT_KINDS)},
        {"type": "string"},
        {"type": "string"},
        {"type": ["string", "null"]},
        {"type": "array", "items": _CORR_TUPLE_SCHEMA},
        {"type": "array", "items": _CORR_TUPLE_SCHEMA},
        {"type": ["string", "null"]},
        {"type": ["string", "null"]},
        {"type": ["string", "null"]},
        {"type": "array", "items": _CHILD_TUPLE_SCHEMA},
    ],
}

_PASS2B_TUPLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["units"],
    "properties": {
        "units": {"type": "array", "items": _UNIT_TUPLE_SCHEMA},
    },
}

_CORR_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "kind"],
    "properties": {
        "name": {"type": "string"},
        "kind": {"type": "string", "enum": ["person", "org"]},
    },
}

_CHILD_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["kind", "start_block_id", "end_block_id", "title"],
    "properties": {
        "kind": {"type": "string", "enum": list(CHILD_KINDS)},
        "start_block_id": {"type": "string"},
        "end_block_id": {"type": "string"},
        "title": {"type": ["string", "null"]},
    },
}

_PASS2B_OBJECT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["units"],
    "properties": {
        "units": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "kind",
                    "start_block_id",
                    "end_block_id",
                    "label",
                    "senders",
                    "recipients",
                    "place",
                    "date_raw",
                    "date_iso",
                    "children",
                ],
                "properties": {
                    "kind": {"type": "string", "enum": list(UNIT_KINDS)},
                    "start_block_id": {"type": "string"},
                    "end_block_id": {"type": "string"},
                    "label": {"type": ["string", "null"]},
                    "title": {"type": ["string", "null"]},
                    "senders": {"type": "array", "items": _CORR_OBJECT_SCHEMA},
                    "recipients": {"type": "array", "items": _CORR_OBJECT_SCHEMA},
                    "place": {"type": ["string", "null"]},
                    "date_raw": {"type": ["string", "null"]},
                    "date_iso": {"type": ["string", "null"]},
                    "children": {"type": "array", "items": _CHILD_OBJECT_SCHEMA},
                },
            },
        }
    },
}

_OBJECT_SCHEMA_FORMAT_NOTE = (
    "\n\nIMPORTANT OUTPUT FORMAT: Return JSON objects inside `units` (not arrays/tuples): "
    "`{\"kind\", \"start_block_id\", \"end_block_id\", \"label\", \"senders\": [{\"name\", \"kind\"}], "
    "\"recipients\": [{\"name\", \"kind\"}], \"place\", \"date_raw\", \"date_iso\", "
    "\"children\": [{\"kind\", \"start_block_id\", \"end_block_id\", \"title\"}]}`."
)
_GLOSS_ELIGIBLE_TYPES = frozenset({"letter_header", "salutation", "dateline", "heading", "signature", "margin_note", "body"})
_PRINTED_YEAR_RE = re.compile(r"\b(1[4-9]\d{2}|20[0-2]\d)\b")

_PASS2C_ESCALATION_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "confidence", "rationale"],
    "properties": {
        "verdict": {"type": "string", "enum": list(PASS2C_VERDICTS)},
        "confidence": {"type": "number"},
        "rationale": {"type": "string"},
    },
}


def load_structure_auto(run_dir: str | Path | None) -> dict[str, Any] | None:
    """Load `<run_dir>/ir/structure_auto.json` if present."""
    if run_dir is None:
        return None
    cand = Path(run_dir) / "ir" / "structure_auto.json"
    if not cand.is_file():
        return None
    return json.loads(cand.read_text(encoding="utf-8"))


def _build_header_footnote_glosses(pages: list[PageIR]) -> dict[str, str]:
    """Attach compact attested footnote snippets onto header/opener blocks for Pass 2A/2B/2C metadata visibility."""
    glosses: dict[str, str] = {}
    for page in pages:
        if page.failed_closed:
            continue
        fn_by_label: dict[str, str] = {}
        for blk in page.blocks:
            if blk.type == "footnote":
                snippet = " ".join(blk.plain_text.split())
                if len(snippet) > 120:
                    snippet = f"{snippet[:117]}..."
                for lbl in split_note_label_markers(blk.note_label):
                    fn_by_label.setdefault(lbl, snippet)
        hdr_texts = [
            " ".join(b.plain_text.split())
            for b in page.blocks
            if b.type == "running_header" and _HDR_YEAR_RE.search(b.plain_text or "")
        ]
        if hdr_texts:
            first_content = next(
                (b for b in page.blocks if b.type not in {"running_header", "folio", "scanner_residue", "noise", "footnote"}),
                None,
            )
            if first_content is not None:
                hdr_tag = f"[hdr: {hdr_texts[0][:60]}]"
                prev_g = glosses.get(first_content.block_id)
                glosses[first_content.block_id] = f"{hdr_tag} {prev_g}" if prev_g else hdr_tag
        if not fn_by_label:
            continue
        for blk in page.blocks:
            if blk.type not in _GLOSS_ELIGIBLE_TYPES:
                continue
            notes = [
                f"[fn {m}: {fn_by_label[m]}]"
                for m in dict.fromkeys(extract_inline_markers(blk.tagged_text))
                if m in fn_by_label
            ]
            if notes:
                prev_g = glosses.get(blk.block_id)
                note_str = " ".join(notes[:2])
                glosses[blk.block_id] = f"{prev_g} {note_str}" if prev_g else note_str
    return glosses


def prepare_structure_blocks_with_glosses(
    pages: list[PageIR] | None = None,
    *,
    book_id: str = "",
    active_run_id: str = "manual",
    run_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
    corrections: list[dict[str, Any]] | None = None,
    proof_ledger: dict[str, Any] | None = None,
) -> tuple[list[BlockIR], Path | None, dict[str, str]]:
    """Run deterministic pre-segmentation block pipeline plus header-footnote gloss extraction."""
    raw_pages, resolved_run_dir = resolve_compile_pages(pages, run_dir, book_id, active_run_id, repo_root)
    overlaid, proof_summary = apply_corrections_and_proof_overlay(
        raw_pages,
        book_id=book_id,
        repo_root=repo_root,
        corrections=corrections,
        proof_ledger=proof_ledger,
    )
    witness_dir = resolved_run_dir / "witnesses" if resolved_run_dir else None
    dehyphenated, _ = resolve_page_ir_line_wraps(overlaid, witness_dir=witness_dir)
    normalized = promote_page_symbol_callouts(
        repair_pages_for_compile(
            dehyphenated,
            locked_note_label_block_ids=proof_summary.get("locked_note_label_block_ids"),
        )
    )
    glosses = _build_header_footnote_glosses(normalized)
    return apply_cross_page_prose_joins(normalized, witness_dir=witness_dir), resolved_run_dir, glosses


def prepare_structure_blocks(
    pages: list[PageIR] | None = None,
    *,
    book_id: str = "",
    active_run_id: str = "manual",
    run_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
    corrections: list[dict[str, Any]] | None = None,
    proof_ledger: dict[str, Any] | None = None,
) -> tuple[list[BlockIR], Path | None]:
    """Run the deterministic pre-segmentation block pipeline matching `compile_collection_ast`."""
    content_blocks, resolved_run_dir, _ = prepare_structure_blocks_with_glosses(
        pages,
        book_id=book_id,
        active_run_id=active_run_id,
        run_dir=run_dir,
        repo_root=repo_root,
        corrections=corrections,
        proof_ledger=proof_ledger,
    )
    return content_blocks, resolved_run_dir


def _format_skeleton_line(blk: BlockIR, fn_glosses: dict[str, str] | None = None) -> str:
    txt = " ".join(strip_footnote_callouts_plain(blk.tagged_text).split())
    cap = 110 if blk.type == "body" else 240
    if len(txt) > cap:
        txt = f"{txt[: cap - 3]}..."
    if fn_glosses and blk.block_id in fn_glosses:
        txt = f"{txt} {fn_glosses[blk.block_id]}"
    hl = f" h={blk.heading_level}" if blk.heading_level is not None else ""
    tr = f" trans={blk.epistolary_transition}" if blk.epistolary_transition != "none" else ""
    al = f" align={blk.alignment}" if blk.alignment != "left" else ""
    fol = blk.printed_folio or str(blk.page_number)
    return f"{blk.block_id} p={blk.page_number} fol={fol} type={blk.type}{hl}{al}{tr} | {txt}"


def build_section_skeleton(blocks: list[BlockIR], fn_glosses: dict[str, str] | None = None) -> str:
    """Build compact volume-level Pass 2A skeleton highlighting headings, TOC, and boundaries."""
    ep_indices = [
        i for i, b in enumerate(blocks) if b.type == "letter_header" or b.epistolary_transition == "starts_new_letter"
    ]
    first_last_ep = {ep_indices[0], ep_indices[-1]} if ep_indices else set()
    lines: list[str] = []
    for idx, blk in enumerate(blocks):
        is_edge = idx == 0 or idx == len(blocks) - 1
        is_struct = blk.type in {"toc_entry", "imprint"} or (
            blk.type == "heading" and blk.heading_level in {None, 1, 2}
        )
        is_index_edge = blk.type == "index_entry" and (
            idx == 0 or blocks[idx - 1].type != "index_entry" or idx == len(blocks) - 1 or blocks[idx + 1].type != "index_entry"
        )
        if is_edge or is_struct or is_index_edge or idx in first_last_ep:
            lines.append(_format_skeleton_line(blk, fn_glosses))
    return "\n".join(lines)


def _is_compressible_body(
    blocks: list[BlockIR],
    idx: int,
    fn_glosses: dict[str, str] | None = None,
    *,
    book_genre: str = "epistolary",
) -> bool:
    if book_genre != "epistolary":
        return False
    if idx <= 0 or idx >= len(blocks) - 1:
        return False
    blk = blocks[idx]
    if blk.type != "body" or blk.epistolary_transition != "none":
        return False
    if fn_glosses and blk.block_id in fn_glosses:
        return False
    if blk.plain_text.lstrip().startswith(_QUOTE_OPEN_CHARS):
        return False
    if blk.tagged_text.lstrip().startswith(_RUN_IN_STYLE_PREFIXES):
        return False
    if blocks[idx - 1].plain_text.rstrip().endswith(":"):
        return False
    return True


def build_unit_skeleton(
    sec_blocks: list[BlockIR],
    fn_glosses: dict[str, str] | None = None,
    *,
    book_genre: str = "epistolary",
) -> list[str]:
    """Render Pass 2B skeleton lines, preserving glossed blocks and all prose in diary/mixed books."""
    out: list[str] = []
    idx = 0
    while idx < len(sec_blocks):
        if _is_compressible_body(sec_blocks, idx, fn_glosses, book_genre=book_genre):
            run_end = idx
            while run_end + 1 < len(sec_blocks) and _is_compressible_body(sec_blocks, run_end + 1, fn_glosses, book_genre=book_genre):
                run_end += 1
            run_len = run_end - idx + 1
            if run_len >= 3:
                out.append(_format_skeleton_line(sec_blocks[idx], fn_glosses))
                out.append(
                    f"[... {run_len - 2} interior body paragraphs omitted "
                    f"({sec_blocks[idx + 1].block_id}..{sec_blocks[run_end - 1].block_id}) ...]"
                )
                out.append(_format_skeleton_line(sec_blocks[run_end], fn_glosses))
                idx = run_end + 1
                continue
        out.append(_format_skeleton_line(sec_blocks[idx], fn_glosses))
        idx += 1
    return out


def _call_structured_llm(
    *,
    route_spec: str,
    fallback_spec: str | None,
    prompt_text: str,
    dynamic_suffix: str,
    schema_dict: dict[str, Any],
    fallback_schema_dict: dict[str, Any] | None,
    stage: str,
    ledger: CostLedger | None,
    provider_factory: Callable[[str], Any],
    repo_root: str | Path | None,
    image_paths: list[str] | None = None,
) -> tuple[dict[str, Any], str, int]:
    candidates: list[tuple[str, dict[str, Any]]] = [(route_spec, schema_dict)]
    if fallback_spec and parse_model_route(fallback_spec) != parse_model_route(route_spec):
        candidates.append((fallback_spec, fallback_schema_dict or schema_dict))

    last_err = "No structure provider succeeded"
    for spec, active_schema in candidates:
        prov_name, model_name = parse_model_route(spec)
        provider = provider_factory(spec)
        if prov_name == "gemini" and hasattr(provider, "max_retries"):
            provider.max_retries = 1
        tier_plans = (
            (("standard", 60_000),)
            if stage == "structure_pass2c_escalation" or prov_name != "gemini"
            else (("flex", 75_000), ("standard", 90_000))
        )
        eff_suffix = (
            f"{dynamic_suffix}{_OBJECT_SCHEMA_FORMAT_NOTE}"
            if active_schema is _PASS2B_OBJECT_SCHEMA
            else dynamic_suffix
        )
        for tier, timeout_ms in tier_plans:
            settings = {
                "service_tier": tier,
                "thinking_level": "low",
                "max_output_tokens": 65536,
                "timeout_ms": timeout_ms,
            }
            req = ProviderRequest(
                prompt=prompt_text,
                dynamic_suffix=eff_suffix,
                image_paths=list(image_paths or []),
                schema_dict=active_schema,
                settings=settings,
            )
            res, out_tok = _run_single_provider_call(
                provider=provider,
                prov_name=prov_name,
                model_name=model_name,
                req=req,
                stage=stage,
                ledger=ledger,
                repo_root=repo_root,
            )
            if isinstance(res, ProviderSuccess):
                return res.data, f"{prov_name}/{model_name}", out_tok
            last_err = res.message
    raise RuntimeError(f"Structure pass `{stage}` failed closed: {last_err}")


def _run_single_provider_call(
    *,
    provider: Any,
    prov_name: str,
    model_name: str,
    req: ProviderRequest,
    stage: str,
    ledger: CostLedger | None,
    repo_root: str | Path | None,
) -> tuple[ProviderSuccess | ProviderError, int]:
    reserved = 0.0
    is_mock = getattr(provider, "name", prov_name) == "mock"
    if ledger is not None and not is_mock:
        est = conservative_call_reservation_usd(prov_name, model_name, root=str(repo_root) if repo_root else None)
        reserved = ledger.acquire_slot(min(est, 0.08))
    try:
        res = provider.generate(req)
    except Exception:
        if ledger is not None and not is_mock and reserved > 0.0:
            ledger.release_without_spend(reserved)
        raise
    prov_meta = res.provenance or {}
    call_cost = _resolve_call_cost(prov_name, model_name, prov_meta, req.settings.get("service_tier"), repo_root)
    out_tok = int(prov_meta.get("output_tokens") or 0)
    if ledger is not None and not is_mock:
        if isinstance(res, ProviderSuccess) or call_cost > 0.0:
            ledger.release_and_record(
                reserved,
                stage=stage,
                provider=str(prov_meta.get("provider") or prov_name),
                model=str(prov_meta.get("model") or model_name),
                cost_usd=call_cost,
                input_tokens=int(prov_meta.get("input_tokens") or 0),
                cached_input_tokens=int(prov_meta.get("cached_input_tokens") or 0),
                output_tokens=out_tok,
                thoughts_tokens=int(prov_meta.get("thoughts_tokens") or 0),
                status="ok" if isinstance(res, ProviderSuccess) else f"error:{res.kind.value}",
            )
        else:
            ledger.release_without_spend(reserved)
    return res, out_tok


def _resolve_call_cost(
    prov_name: str,
    model_name: str,
    prov_meta: dict[str, Any],
    service_tier: Any,
    repo_root: str | Path | None,
) -> float:
    explicit = float(prov_meta.get("cost_estimate_usd") or 0.0)
    if explicit > 0.0:
        return explicit
    in_tok = int(prov_meta.get("input_tokens") or 0)
    out_tok = int(prov_meta.get("output_tokens") or 0)
    thought_tok = int(prov_meta.get("thoughts_tokens") or 0)
    if in_tok == 0 and out_tok == 0 and thought_tok == 0:
        return 0.0
    return estimate_cost_usd(
        prov_name,
        model_name,
        in_tok,
        out_tok,
        thought_tok,
        cached_input_tokens=int(prov_meta.get("cached_input_tokens") or 0),
        service_tier=str(service_tier) if service_tier else None,
        root=str(repo_root) if repo_root else None,
    )


def _lookup_block_idx(raw_id: Any, id_to_idx: dict[str, int], norm_to_idx: dict[str, int]) -> int | None:
    s = str(raw_id or "")
    if s in id_to_idx:
        return id_to_idx[s]
    norm = re.sub(r"\s+", "", s).lower()
    return norm_to_idx.get(norm)


def _shift_start_onto_page_top_headpiece(
    blocks: list[BlockIR],
    s_i: int,
    prev_start: int,
    sec_item: dict[str, Any],
) -> int:
    if str(sec_item.get("kind") or "chapter") == "backmatter" or s_i <= prev_start:
        return s_i
    head = blocks[s_i]
    if head.type not in {"heading", "letter_header"}:
        return s_i
    walk = s_i
    while (
        walk > prev_start
        and blocks[walk - 1].page_number == head.page_number
        and blocks[walk - 1].type in {"illustration", "ornamental_break"}
    ):
        walk -= 1
    if walk < s_i and walk > prev_start and blocks[walk - 1].page_number < head.page_number:
        return walk
    return s_i


def _snap_contiguous_spans(
    raw_spans: list[dict[str, Any]],
    blocks: list[BlockIR],
    *,
    default_kind: str,
    default_title: str,
) -> list[dict[str, Any]]:
    """Deterministically clamp & stitch raw `[start_block_id, end_block_id]` spans to 100% block coverage."""
    if not blocks:
        return []
    id_to_idx = {b.block_id: idx for idx, b in enumerate(blocks)}
    norm_to_idx = {re.sub(r"\s+", "", b.block_id).lower(): idx for idx, b in enumerate(blocks)}
    resolved: list[tuple[int, int, dict[str, Any]]] = []
    seen_starts: set[int] = set()
    next_avail = 0
    for item in raw_spans:
        s_i = _lookup_block_idx(item.get("start_block_id"), id_to_idx, norm_to_idx)
        e_i = _lookup_block_idx(item.get("end_block_id"), id_to_idx, norm_to_idx)
        if s_i is None and e_i is not None and next_avail <= e_i:
            s_i = next_avail
        if s_i is not None and s_i not in seen_starts:
            seen_starts.add(s_i)
            eff_end = max(s_i, e_i if e_i is not None else s_i)
            resolved.append((s_i, eff_end, dict(item)))
            next_avail = max(next_avail, eff_end + 1)
    resolved.sort(key=lambda t: (t[0], t[1]))

    if not resolved:
        return [{"kind": default_kind, "title_plain": default_title, "start_idx": 0, "end_idx": len(blocks) - 1}]

    stitched: list[dict[str, Any]] = []
    if resolved[0][0] > 0:
        stitched.append({"kind": default_kind, "title_plain": default_title, "start_idx": 0, "end_idx": resolved[0][0] - 1})
    for s_i, _, item in resolved:
        if stitched and s_i <= stitched[-1]["start_idx"]:
            continue
        if stitched:
            s_i = _shift_start_onto_page_top_headpiece(blocks, s_i, stitched[-1]["start_idx"], item)
            stitched[-1]["end_idx"] = s_i - 1
        stitched.append({**item, "start_idx": s_i, "end_idx": len(blocks) - 1})
    return stitched


def run_pass_2a(
    blocks: list[BlockIR],
    *,
    prompt_text: str,
    pass2a_model: str = DEFAULT_PASS2A_MODEL,
    fallback_model: str | None = DEFAULT_FALLBACK_MODEL,
    ledger: CostLedger | None = None,
    provider_factory: Callable[[str], Any] | None = None,
    repo_root: str | Path | None = None,
    fn_glosses: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str], int]:
    """Partition `blocks` into contiguous top-level `BookSection` spans (Pass 2A)."""
    eff_factory = provider_factory or build_provider
    if not blocks:
        return [], {}, 0
    page_set = {b.page_number for b in blocks}
    has_struct_markers = any(b.type in {"heading", "toc_entry"} for b in blocks)
    if len(page_set) <= 2 and not has_struct_markers:
        return (
            [{"kind": "epistolary_part", "title_plain": "Correspondence", "start_idx": 0, "end_idx": len(blocks) - 1}],
            {"pass2a": "local/trivial"},
            0,
        )

    skeleton = build_section_skeleton(blocks, fn_glosses)
    dyn = f"## Task: Pass 2A Section Partition\nPartition all blocks into contiguous sections.\n\n{skeleton}"
    data, used_model, out_tok = _call_structured_llm(
        route_spec=pass2a_model,
        fallback_spec=fallback_model,
        prompt_text=prompt_text,
        dynamic_suffix=dyn,
        schema_dict=_PASS2A_SCHEMA,
        fallback_schema_dict=_PASS2A_SCHEMA,
        stage="structure_pass2a",
        ledger=ledger,
        provider_factory=eff_factory,
        repo_root=repo_root,
    )
    snapped = _snap_contiguous_spans(
        list(data.get("sections") or []),
        blocks,
        default_kind="epistolary_part",
        default_title="Correspondence",
    )
    return snapped, {"pass2a": used_model}, out_tok


def _is_subbatch_split_candidate(
    blk: BlockIR,
    in_enclosure: bool,
    has_epistolary_openers: bool,
    cur_openers: int,
    span_len: int,
    max_openers: int,
    max_lines: int,
) -> bool:
    if in_enclosure or blk.epistolary_transition == "starts_enclosure":
        return False
    opener_target = max(1, int(max_openers * 0.75))
    line_target = max(1, int(max_lines * 0.75))
    if blk.epistolary_transition == "starts_new_letter" or blk.type == "letter_header":
        return cur_openers >= opener_target or span_len >= line_target
    if not has_epistolary_openers and span_len >= line_target and blk.type in {"heading", "ornamental_break"}:
        return True
    return (
        not has_epistolary_openers
        and span_len >= max_lines
        and not blk.continues_from_prev
        and blk.epistolary_transition == "none"
    )


def _enter_subbatch_block(in_enclosure: bool, enc_start_page: int, blk: BlockIR) -> tuple[bool, int]:
    """Reset unclosed Pass-1 enclosure state at top-level letter headers or >12-page runaway spans."""
    if in_enclosure:
        if blk.type == "letter_header" and blk.epistolary_transition == "starts_new_letter":
            in_enclosure = False
        elif blk.page_number - enc_start_page > 12:
            in_enclosure = False
    if blk.epistolary_transition == "starts_enclosure":
        return True, blk.page_number
    return in_enclosure, enc_start_page


def _split_section_subbatches(
    sec_blocks: list[BlockIR],
    max_openers: int = 160,
    max_lines: int = 420,
    *,
    book_genre: str = "epistolary",
) -> list[list[BlockIR]]:
    """Split huge sections strictly outside enclosures on top-level letter or structural boundaries."""
    skeleton = build_unit_skeleton(sec_blocks, book_genre=book_genre)
    opener_count = sum(
        1
        for b in sec_blocks
        if b.epistolary_transition != "none" or b.type in {"letter_header", "salutation", "dateline", "heading"}
    )
    if opener_count <= max_openers and len(skeleton) <= max_lines:
        return [sec_blocks]

    has_epistolary_openers = any(
        b.epistolary_transition == "starts_new_letter"
        or (b.type == "letter_header" and b.epistolary_transition != "starts_enclosure")
        for b in sec_blocks
    )
    batches: list[list[BlockIR]] = []
    start_i = 0
    cur_openers = 0
    in_enclosure = False
    enc_start_page = 0
    for idx, blk in enumerate(sec_blocks):
        in_enclosure, enc_start_page = _enter_subbatch_block(in_enclosure, enc_start_page, blk)
        if blk.epistolary_transition != "none" or blk.type in {"letter_header", "salutation", "dateline"}:
            cur_openers += 1
        span_len = idx - start_i
        if idx > start_i and _is_subbatch_split_candidate(
            blk, in_enclosure, has_epistolary_openers, cur_openers, span_len, max_openers, max_lines
        ):
            batches.append(sec_blocks[start_i:idx])
            start_i = idx
            cur_openers = 1
        if blk.epistolary_transition == "ends_enclosure":
            in_enclosure = False
    if start_i < len(sec_blocks):
        batches.append(sec_blocks[start_i:])
    return batches


def _extract_prior_year_hint(
    sec_blocks: list[BlockIR],
    stop_idx: int,
    fn_glosses: dict[str, str] | None = None,
) -> str | None:
    """Scan preceding blocks and glosses in the section for the most recent explicit 4-digit year."""
    for blk in reversed(sec_blocks[:stop_idx]):
        if fn_glosses and (gloss := fn_glosses.get(blk.block_id)):
            if g_matches := _PRINTED_YEAR_RE.findall(gloss):
                return g_matches[-1]
        if blk.type in {"dateline", "letter_header", "heading", "margin_note", "running_header"}:
            matches = _PRINTED_YEAR_RE.findall(blk.plain_text)
            if matches:
                return matches[-1]
        elif blk.tagged_text.lstrip().startswith(_RUN_IN_STYLE_PREFIXES):
            matches = _PRINTED_YEAR_RE.findall(blk.plain_text[:120])
            if matches:
                return matches[-1]
    return None


def _normalize_corrs(raw_list: Any) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in raw_list or []:
        if isinstance(item, list) and item:
            name = str(item[0] or "").strip()
            kind = str(item[1] if len(item) > 1 else "person").strip()
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            kind = str(item.get("kind") or item.get("role") or "person").strip()
        else:
            continue
        if name and name.casefold() != "unknown":
            out.append({"name": name, "kind": kind if kind in {"person", "org"} else "person"})
    return out


def _opt_str(val: Any) -> str | None:
    return str(val) if val else None


def _normalize_raw_unit(raw: Any, *, default_kind: str = "letter") -> dict[str, Any] | None:
    fallback = default_kind if default_kind in UNIT_KINDS else "letter"
    if isinstance(raw, list) and len(raw) >= 3:
        kind = str(raw[0] or fallback)
        return {
            "kind": kind if kind in UNIT_KINDS else fallback,
            "start_block_id": str(raw[1] or ""),
            "end_block_id": str(raw[2] or ""),
            "label": _opt_str(raw[3]) if len(raw) > 3 else None,
            "senders": _normalize_corrs(raw[4] if len(raw) > 4 else []),
            "recipients": _normalize_corrs(raw[5] if len(raw) > 5 else []),
            "place": _opt_str(raw[6]) if len(raw) > 6 else None,
            "date_raw": _opt_str(raw[7]) if len(raw) > 7 else None,
            "date_iso": _opt_str(raw[8]) if len(raw) > 8 else None,
            "children_raw": list(raw[9]) if len(raw) > 9 and isinstance(raw[9], list) else [],
        }
    if isinstance(raw, dict):
        kind = str(raw.get("kind") or fallback)
        return {
            "kind": kind if kind in UNIT_KINDS else fallback,
            "start_block_id": str(raw.get("start_block_id") or ""),
            "end_block_id": str(raw.get("end_block_id") or ""),
            "label": _opt_str(raw.get("label")),
            "title": _opt_str(raw.get("title")),
            "senders": _normalize_corrs(raw.get("senders")),
            "recipients": _normalize_corrs(raw.get("recipients")),
            "place": _opt_str(raw.get("place")),
            "date_raw": _opt_str(raw.get("date_raw")),
            "date_iso": _opt_str(raw.get("date_iso")),
            "children_raw": list(raw.get("children") or []),
        }
    return None


def _snap_children_to_unit(
    raw_children: list[Any],
    unit_blocks: list[BlockIR],
    child_seq_start: int,
) -> tuple[list[dict[str, Any]], int]:
    id_to_idx = {b.block_id: i for i, b in enumerate(unit_blocks)}
    spans: list[tuple[int, int, str, str | None]] = []
    for rc in raw_children:
        if isinstance(rc, list) and len(rc) >= 3:
            ckind, s_id, e_id = str(rc[0] or "enclosure"), str(rc[1] or ""), str(rc[2] or "")
            title = str(rc[3]) if len(rc) > 3 and rc[3] else None
        elif isinstance(rc, dict):
            ckind, s_id, e_id = str(rc.get("kind") or "enclosure"), str(rc.get("start_block_id") or ""), str(rc.get("end_block_id") or "")
            title = str(rc["title"]) if rc.get("title") else None
        else:
            continue
        s_i = id_to_idx.get(s_id)
        e_i = id_to_idx.get(e_id)
        if s_i is not None:
            eff_e = max(s_i, e_i if e_i is not None else s_i)
            spans.append((s_i, min(eff_e, len(unit_blocks) - 1), ckind if ckind in CHILD_KINDS else "enclosure", title))

    spans.sort(key=lambda t: (t[0], t[1]))
    children_out: list[dict[str, Any]] = []
    last_end = -1
    seq = child_seq_start
    for s_i, e_i, ckind, title in spans:
        if s_i <= last_end:
            continue
        last_end = e_i
        seq += 1
        span_blks = unit_blocks[s_i : e_i + 1]
        children_out.append(
            {
                "child_id": f"child-{seq:04d}",
                "kind": ckind,
                "start_block_id": span_blks[0].block_id,
                "end_block_id": span_blks[-1].block_id,
                "start_anchor": make_boundary_anchor(span_blks[0]).model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(span_blks[-1]).model_dump(mode="json"),
                "block_ids": [b.block_id for b in span_blks],
                "title": title,
            }
        )
    return children_out, seq


def _run_pass2b_subbatch(
    *,
    sec_title: str,
    sec_kind: str,
    batch_blocks: list[BlockIR],
    prompt_text: str,
    pass2b_model: str,
    fallback_model: str | None,
    ledger: CostLedger | None,
    provider_factory: Callable[[str], Any],
    repo_root: str | Path | None,
    fn_glosses: dict[str, str] | None = None,
    prior_year_hint: str | None = None,
    book_genre: str = "epistolary",
) -> tuple[list[dict[str, Any]], str, int]:
    skel_lines = build_unit_skeleton(batch_blocks, fn_glosses, book_genre=book_genre)
    genre_note = (
        f"Volume genre: `{book_genre}` (emit `\"diary_entry\"` for dated journal/diary entries; "
        "keep sub-day continuations inside the same entry).\n"
        if book_genre != "epistolary"
        else ""
    )
    year_note = (
        f"Prior section chronology hint: active printed year preceding this sub-batch is `{prior_year_hint}` "
        "(apply only when a printed dateline omits the year and no new year intervenes).\n"
        if prior_year_hint
        else ""
    )
    dyn = (
        f"## Task: Pass 2B Section Unit Partition\nSection: `{sec_title}` (kind=`{sec_kind}`)\n"
        f"{genre_note}{year_note}\n" + "\n".join(skel_lines)
    )
    data, used_model, out_tok = _call_structured_llm(
        route_spec=pass2b_model,
        fallback_spec=fallback_model,
        prompt_text=prompt_text,
        dynamic_suffix=dyn,
        schema_dict=_PASS2B_TUPLE_SCHEMA,
        fallback_schema_dict=_PASS2B_OBJECT_SCHEMA,
        stage="structure_pass2b",
        ledger=ledger,
        provider_factory=provider_factory,
        repo_root=repo_root,
    )
    default_kind = (
        "apparatus"
        if sec_kind in {"frontmatter", "index", "backmatter"}
        else ("diary_entry" if book_genre == "diary" else "letter")
    )
    normalized = [
        u
        for item in (data.get("units") or [])
        if (u := _normalize_raw_unit(item, default_kind=default_kind)) is not None
    ]
    return _snap_contiguous_spans(normalized, batch_blocks, default_kind=default_kind, default_title=sec_title), used_model, out_tok


def _materialize_units(
    snapped: list[dict[str, Any]],
    sec_blocks: list[BlockIR],
    unit_seq_start: int,
    child_seq_start: int,
) -> tuple[list[dict[str, Any]], int, int]:
    units_out: list[dict[str, Any]] = []
    u_seq, c_seq = unit_seq_start, child_seq_start
    for sp in snapped:
        u_seq += 1
        ublks = sec_blocks[int(sp["start_idx"]) : int(sp["end_idx"]) + 1]
        children, c_seq = _snap_children_to_unit(list(sp.get("children_raw") or []), ublks, c_seq)
        units_out.append(
            {
                "unit_id": f"unit-{u_seq:04d}",
                "kind": str(sp.get("kind") or "letter"),
                "start_block_id": ublks[0].block_id,
                "end_block_id": ublks[-1].block_id,
                "start_anchor": make_boundary_anchor(ublks[0]).model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(ublks[-1]).model_dump(mode="json"),
                "block_ids": [b.block_id for b in ublks],
                "children": children,
                "label": sp.get("label"),
                "title": sp.get("title"),
                "senders": list(sp.get("senders") or []),
                "recipients": list(sp.get("recipients") or []),
                "place": sp.get("place"),
                "date_raw": sp.get("date_raw"),
                "date_iso": sp.get("date_iso"),
                "boundary_confidence": "high",
            }
        )
    return units_out, u_seq, c_seq


def _post_closer_candidate_bids(
    units: list[dict[str, Any]],
    idx_by_id: dict[str, int],
    blocks: list[BlockIR],
) -> set[str]:
    out: set[str] = set()
    for u in units:
        if u.get("kind") != "letter":
            continue
        bids = list(u.get("block_ids") or ())
        child_bids = {cb for c in (u.get("children") or []) for cb in (c.get("block_ids") or ())}
        seen_closer = False
        prev_type: str | None = None
        for pos, bid in enumerate(bids):
            if bid not in idx_by_id or bid in child_bids:
                continue
            blk = blocks[idx_by_id[bid]]
            if seen_closer:
                tail = [blocks[idx_by_id[tb]] for tb in bids[pos + 1 :] if tb in idx_by_id and tb not in child_bids]
                has_subst = any(tb.type in {"body", "dateline", "salutation", "signature"} for tb in tail)
                if (blk.type == "editorial" and has_subst) or (
                    blk.type == "signature" and prev_type not in {"valediction", "signature", "postscript"}
                ):
                    out.add(bid)
                    break
            if blk.type in {"valediction", "signature"}:
                seen_closer = True
            prev_type = blk.type
    return out


def _biographical_boundary_candidate_bids(
    units: list[dict[str, Any]],
    idx_by_id: dict[str, int],
    blocks: list[BlockIR],
) -> tuple[set[str], set[str]]:
    embedded_starts: set[str] = set()
    excerpt_exits: set[str] = set()
    for u in units:
        ukind = str(u.get("kind") or "")
        bids = [bid for bid in (u.get("block_ids") or ()) if bid in idx_by_id]
        if len(bids) < 2:
            continue
        if ukind in {"narrative", "editorial_bridge"}:
            for pos in range(1, len(bids)):
                blk = blocks[idx_by_id[bids[pos]]]
                tail = [blocks[idx_by_id[tb]] for tb in bids[pos : pos + 4]]
                has_signed_tail = any(tb.type in {"signature", "valediction"} for tb in tail[1:])
                if blk.type in {"salutation", "dateline"} or (blk.type == "blockquote" and has_signed_tail):
                    embedded_starts.add(blk.block_id)
        elif ukind == "letter_excerpt":
            for pos in range(1, len(bids)):
                blk = blocks[idx_by_id[bids[pos]]]
                rem = [blocks[idx_by_id[tb]] for tb in bids[pos:]]
                rem_pages = {rb.page_number for rb in rem}
                no_epistolary_rem = not any(rb.type in {"salutation", "signature", "valediction"} for rb in rem[1:])
                if blk.heading_level == 1 or (blk.type == "editorial" and len(rem_pages) >= 2 and no_epistolary_rem):
                    excerpt_exits.add(blk.block_id)
                    break
    return embedded_starts, excerpt_exits


def _find_boundary_candidates(
    blocks: list[BlockIR],
    units: list[dict[str, Any]],
    *,
    max_boundaries: int,
) -> list[dict[str, Any]]:
    idx_by_id = {b.block_id: i for i, b in enumerate(blocks)}
    unit_by_start = {u["start_block_id"]: u for u in units}
    unit_by_bid = {u_bid: u for u in units for u_bid in (u.get("block_ids") or ())}
    child_starts = {c["start_block_id"] for u in units for c in u.get("children") or []}
    bio_starts, bio_exits = _biographical_boundary_candidate_bids(units, idx_by_id, blocks)
    post_closer_bids = _post_closer_candidate_bids(units, idx_by_id, blocks) | bio_exits
    cands: list[dict[str, Any]] = []

    for idx, blk in enumerate(blocks):
        bid = blk.block_id
        in_units_start = bid in unit_by_start
        enc_u = unit_by_bid.get(bid)
        has_left_body = True
        if enc_u is not None and bid in (enc_u.get("block_ids") or ()) and not in_units_start:
            split_pos = enc_u["block_ids"].index(bid)
            left_slice = [blocks[idx_by_id[ub]] for ub in enc_u["block_ids"][:split_pos] if ub in idx_by_id]
            has_left_body = _has_substantive_content(left_slice)
        is_enc = blk.epistolary_transition == "starts_enclosure" or bid in child_starts
        is_missed_p1 = (
            (blk.epistolary_transition == "starts_new_letter" or bid in bio_starts)
            and not in_units_start
            and idx > 0
            and has_left_body
        )
        u = unit_by_start.get(bid)
        has_diary_opener = (
            u is not None
            and u.get("kind") == "diary_entry"
            and (
                blk.tagged_text.lstrip().startswith(_RUN_IN_STYLE_PREFIXES)
                or bool(u.get("date_raw") or u.get("date_iso"))
            )
        )
        is_unanchored_split = (
            u is not None
            and idx > 0
            and u.get("kind") in {"letter", "diary_entry"}
            and blk.type in {"body", "editorial"}
            and blk.epistolary_transition == "none"
            and not has_diary_opener
        )
        is_post_closer = bid in post_closer_bids and not in_units_start
        if is_enc or is_missed_p1 or is_unanchored_split or is_post_closer:
            reason = (
                "enclosure"
                if is_enc
                else ("missed_p1" if is_missed_p1 else ("post_closer_split" if is_post_closer else "unanchored_split"))
            )
            cands.append(
                {
                    "block_idx": idx_by_id[bid],
                    "block": blk,
                    "reason": reason,
                    "priority": 0 if is_enc else 1,
                    "unit": enc_u,
                }
            )

    cands.sort(key=lambda c: (int(c["priority"]), int(c["block_idx"])))
    return cands[:max_boundaries]


def _build_boundary_context(
    cand: dict[str, Any],
    blocks: list[BlockIR],
    fn_glosses: dict[str, str] | None = None,
) -> str:
    idx = int(cand["block_idx"])
    blk: BlockIR = cand["block"]
    idx_by_id = {b.block_id: i for i, b in enumerate(blocks)}
    lines: list[str] = ["Boundary Context:"]
    unit = cand.get("unit")
    if isinstance(unit, dict):
        s_bid = str(unit.get("start_block_id") or "")
        s_lbl = unit.get("label") or "(unlabelled)"
        lines.append(f"Enclosing Unit: kind={unit.get('kind')} label={s_lbl!r}")
        if s_bid in idx_by_id:
            lines.append(f"  Unit start: {_format_skeleton_line(blocks[idx_by_id[s_bid]], fn_glosses)}")
    for pb in blocks[max(0, idx - 2) : idx]:
        lines.append(f"  Prev: {_format_skeleton_line(pb, fn_glosses)}")
    lines.append(f"  TARGET -> {_format_skeleton_line(blk, fn_glosses)}")
    for nb in blocks[idx + 1 : idx + 3]:
        lines.append(f"  Next: {_format_skeleton_line(nb, fn_glosses)}")
    return "\n".join(lines)


def _resolve_page_render_or_pdf(
    page_num: int,
    run_dir: Path | None,
    source_pdf: Path | None,
) -> Path | None:
    if run_dir is not None:
        for sub in ("renders", "evidence/renders"):
            cand = run_dir / sub / f"page_{page_num:04d}.png"
            if cand.is_file():
                return cand
    return source_pdf if (source_pdf is not None and source_pdf.is_file()) else None


def _stitch_two_page_seam_strips(top_p: Path, bot_p: Path, out_p: Path) -> None:
    with Image.open(top_p) as im_top, Image.open(bot_p) as im_bot:
        w = max(im_top.width, im_bot.width)
        canvas = Image.new("RGB", (w, im_top.height + 4 + im_bot.height), (120, 120, 120))
        canvas.paste(im_top.convert("RGB"), (0, 0))
        canvas.paste(im_bot.convert("RGB"), (0, im_top.height + 4))
        canvas.save(out_p, format="PNG")
    top_p.unlink(missing_ok=True)
    bot_p.unlink(missing_ok=True)


def _crop_boundary_strip(
    blk: BlockIR,
    *,
    prev_blk: BlockIR | None = None,
    run_dir: Path | None,
    source_pdf: Path | None,
    crop_dir: Path,
) -> str | None:
    src = _resolve_page_render_or_pdf(blk.page_number, run_dir, source_pdf)
    if src is None or len(blk.bbox) != 4:
        return None
    out_p = crop_dir / f"strip_{blk.block_id}.png"
    y1 = min(1000, int(blk.bbox[3]) + 140)
    if prev_blk is not None and 0 < blk.page_number - prev_blk.page_number <= 4 and len(prev_blk.bbox) == 4:
        prev_src = _resolve_page_render_or_pdf(prev_blk.page_number, run_dir, source_pdf)
        if prev_src is not None:
            top_tmp = crop_dir / f"strip_{blk.block_id}_prev.png"
            bot_tmp = crop_dir / f"strip_{blk.block_id}_curr.png"
            py0 = max(0, int(prev_blk.bbox[1]) - 90)
            crop_normalized_bbox(
                prev_src, [40, py0, 960, 1000], top_tmp, page_number=prev_blk.page_number, dpi=200, pad_norm=0
            )
            crop_normalized_bbox(
                src, [40, 0, 960, max(120, y1)], bot_tmp, page_number=blk.page_number, dpi=200, pad_norm=0
            )
            if top_tmp.is_file() and bot_tmp.is_file():
                _stitch_two_page_seam_strips(top_tmp, bot_tmp, out_p)
                return str(out_p) if out_p.is_file() else None
    y0 = max(0, int(blk.bbox[1]) - 140)
    crop_normalized_bbox(src, [40, y0, 960, max(y0 + 20, y1)], out_p, page_number=blk.page_number, dpi=200, pad_norm=0)
    return str(out_p) if out_p.is_file() else None


def _adjudicate_single_boundary(
    *,
    cand: dict[str, Any],
    blocks: list[BlockIR],
    decision_provider: Any,
    decision_model: str,
    escalation_model: str,
    fallback_model: str | None,
    run_dir: Path | None,
    source_pdf: Path | None,
    crop_dir: Path,
    ledger: CostLedger | None,
    provider_factory: Callable[[str], Any],
    repo_root: str | Path | None,
    fn_glosses: dict[str, str] | None = None,
) -> tuple[str | None, bool, bool]:
    blk: BlockIR = cand["block"]
    b_idx = int(cand["block_idx"])
    prev_blk = blocks[b_idx - 1] if b_idx > 0 else None
    context = _build_boundary_context(cand, blocks, fn_glosses)
    strip_path = _crop_boundary_strip(
        blk, prev_blk=prev_blk, run_dir=run_dir, source_pdf=source_pdf, crop_dir=crop_dir
    )
    img_args = [strip_path] if strip_path else None

    _, dec_mod_name = parse_model_route(decision_model)
    reserved = 0.0
    if ledger is not None and getattr(decision_provider, "name", "") != "mock":
        reserved = ledger.acquire_slot(0.002)
    dec_res = decision_provider.evaluate_decisions(
        context,
        {
            "boundary": {
                "type": "choice",
                "instructions": "Inspect the scan strip and enclosing unit context. Classify the structural role at the target boundary block.",
                "criteria": {
                    "starts_new_letter": "Begins a distinct new top-level letter, postcard, dispatch, or standalone dated diary entry (never merely a parallel translation/transliteration or sub-day continuation of the enclosing unit).",
                    "starts_enclosure": "Begins an inner letter or document enclosed inside an active parent letter.",
                    "narrative_or_document": "Begins non-letter biographical narrative, editorial bridge, or standalone report.",
                    "continuation": "Continues the enclosing unit (including parallel translations/transliterations, postscripts, diary sub-dates, and bottom datelines).",
                },
            }
        },
        image_paths=img_args,
        model=dec_mod_name,
    )
    if isinstance(dec_res, DecisionBatchResult) and "boundary" in dec_res.answers:
        ans = dec_res.answers["boundary"]
        if ledger is not None and getattr(decision_provider, "name", "") != "mock":
            cost_val = _resolve_call_cost("gemini", dec_mod_name, dec_res.provenance, None, repo_root)
            ledger.release_and_record(
                reserved,
                stage="structure_pass2c_decision",
                provider="gemini",
                model=dec_mod_name,
                cost_usd=cost_val,
                page_number=blk.page_number,
                input_tokens=int(dec_res.provenance.get("input_tokens") or 0),
            )
        if float(ans.confidence) >= 0.85 and ans.verdict in PASS2C_VERDICTS:
            return ans.verdict, True, False
    elif ledger is not None and getattr(decision_provider, "name", "") != "mock":
        ledger.release_without_spend(reserved)

    esc_prompt = (
        "Classify the unit boundary at the TARGET block into one of: "
        "`starts_new_letter` (new top-level letter OR distinct dated diary entry), `starts_enclosure`, `narrative_or_document`, `continuation`. "
        "Keep sub-day diary timestamps (`Evening.`, `Midnight.`) or parallel translations as `continuation`."
    )
    esc_data, _, _ = _call_structured_llm(
        route_spec=escalation_model,
        fallback_spec=fallback_model,
        prompt_text=esc_prompt,
        dynamic_suffix=context,
        schema_dict=_PASS2C_ESCALATION_SCHEMA,
        fallback_schema_dict=_PASS2C_ESCALATION_SCHEMA,
        stage="structure_pass2c_escalation",
        ledger=ledger,
        provider_factory=provider_factory,
        repo_root=repo_root,
        image_paths=img_args,
    )
    verdict = str(esc_data.get("verdict") or "continuation")
    return (verdict if verdict in PASS2C_VERDICTS else None), True, True


def _split_unit_for_new_letter(
    unit: dict[str, Any],
    left_blks: list[BlockIR],
    right_blks: list[BlockIR],
) -> tuple[dict[str, Any], dict[str, Any]]:
    left_ids = {b.block_id for b in left_blks}
    right_ids = {b.block_id for b in right_blks}
    left_unit = {
        **unit,
        "end_block_id": left_blks[-1].block_id,
        "end_anchor": make_boundary_anchor(left_blks[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in left_blks],
        "children": [c for c in unit.get("children", []) if set(c["block_ids"]) <= left_ids],
        "boundary_confidence": "adjudicated",
    }
    r_label: str | None = None
    if right_blks[0].type == "letter_header":
        hdr = " ".join(right_blks[0].plain_text.split())
        if 0 < len(hdr) <= 80:
            r_label = hdr
    r_dl = next((b for b in right_blks[:4] if b.type == "dateline"), None)
    r_date_raw = " ".join(r_dl.plain_text.split()) if r_dl is not None else None
    r_date_iso = parse_explicit_date_iso(r_date_raw)
    has_epistolary_opener = any(b.type in {"letter_header", "salutation"} for b in right_blks[:3])
    right_kind = "diary_entry" if (unit.get("kind") == "diary_entry" and not has_epistolary_opener) else "letter"
    right_unit = {
        "unit_id": f"{unit['unit_id']}-b",
        "kind": right_kind,
        "start_block_id": right_blks[0].block_id,
        "end_block_id": right_blks[-1].block_id,
        "start_anchor": make_boundary_anchor(right_blks[0]).model_dump(mode="json"),
        "end_anchor": make_boundary_anchor(right_blks[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in right_blks],
        "children": [c for c in unit.get("children", []) if set(c["block_ids"]) <= right_ids],
        "label": r_label,
        "title": None,
        "senders": [],
        "recipients": [],
        "place": None,
        "date_raw": r_date_raw,
        "date_iso": r_date_iso,
        "boundary_confidence": "adjudicated",
    }
    return left_unit, right_unit


def _split_unit_for_narrative_tail(
    unit: dict[str, Any],
    left_blks: list[BlockIR],
    right_blks: list[BlockIR],
) -> tuple[dict[str, Any], dict[str, Any]]:
    left_ids = {b.block_id for b in left_blks}
    right_ids = {b.block_id for b in right_blks}
    left_unit = {
        **unit,
        "end_block_id": left_blks[-1].block_id,
        "end_anchor": make_boundary_anchor(left_blks[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in left_blks],
        "children": [c for c in unit.get("children", []) if set(c["block_ids"]) <= left_ids],
        "boundary_confidence": "adjudicated",
    }
    right_kind = "narrative" if unit.get("kind") == "letter_excerpt" else "editorial_bridge"
    right_unit = {
        "unit_id": f"{unit['unit_id']}-nar",
        "kind": right_kind,
        "start_block_id": right_blks[0].block_id,
        "end_block_id": right_blks[-1].block_id,
        "start_anchor": make_boundary_anchor(right_blks[0]).model_dump(mode="json"),
        "end_anchor": make_boundary_anchor(right_blks[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in right_blks],
        "children": [c for c in unit.get("children", []) if set(c["block_ids"]) <= right_ids],
        "boundary_confidence": "adjudicated",
    }
    return left_unit, right_unit


def _apply_boundary_verdict(
    sec_units: list[dict[str, Any]],
    sec_blocks: list[BlockIR],
    target_bid: str,
    verdict: str,
) -> list[dict[str, Any]]:
    idx_by_id = {b.block_id: i for i, b in enumerate(sec_blocks)}
    if target_bid not in idx_by_id:
        return sec_units

    u_pos = next((ui for ui, u in enumerate(sec_units) if target_bid in u["block_ids"]), None)
    if u_pos is None:
        return sec_units
    unit = sec_units[u_pos]

    if verdict == "continuation" and target_bid == unit["start_block_id"] and u_pos > 0:
        prev = sec_units[u_pos - 1]
        if prev.get("kind") in {"apparatus", "editorial_bridge"} and unit.get("kind") in {"letter", "diary_entry"}:
            return sec_units
        prev["block_ids"] = [*prev["block_ids"], *unit["block_ids"]]
        prev["end_block_id"] = unit["end_block_id"]
        prev["end_anchor"] = unit["end_anchor"]
        prev["children"] = [*prev.get("children", []), *unit.get("children", [])]
        prev["boundary_confidence"] = "adjudicated"
        return [*sec_units[:u_pos], *sec_units[u_pos + 1 :]]

    if verdict == "narrative_or_document":
        if target_bid == unit["start_block_id"]:
            unit["kind"] = "document" if len(unit["block_ids"]) > 2 else "narrative"
            unit["boundary_confidence"] = "adjudicated"
            return sec_units
        split_at = unit["block_ids"].index(target_bid)
        left_blks = [sec_blocks[idx_by_id[bid]] for bid in unit["block_ids"][:split_at]]
        right_blks = [sec_blocks[idx_by_id[bid]] for bid in unit["block_ids"][split_at:]]
        if left_blks and right_blks:
            left_unit, right_unit = _split_unit_for_narrative_tail(unit, left_blks, right_blks)
            return [*sec_units[:u_pos], left_unit, right_unit, *sec_units[u_pos + 1 :]]
        return sec_units

    if verdict == "starts_enclosure":
        return _apply_enclosure_verdict(sec_units, sec_blocks, u_pos, target_bid)

    if verdict == "starts_new_letter" and target_bid != unit["start_block_id"]:
        split_at = unit["block_ids"].index(target_bid)
        left_blks = [sec_blocks[idx_by_id[bid]] for bid in unit["block_ids"][:split_at]]
        right_blks = [sec_blocks[idx_by_id[bid]] for bid in unit["block_ids"][split_at:]]
        if not _has_substantive_content(left_blks) or not _has_substantive_content(right_blks):
            return sec_units
        left_unit, right_unit = _split_unit_for_new_letter(unit, left_blks, right_blks)
        return [*sec_units[:u_pos], left_unit, right_unit, *sec_units[u_pos + 1 :]]
    return sec_units


_ENCLOSURE_OPENER_TYPES = frozenset({"letter_header", "dateline", "salutation"})
_ENCLOSURE_FLOW_TYPES = frozenset(
    {"dateline", "salutation", "body", "blockquote", "verse", "valediction", "signature", "postscript", "address_block"}
)
_ENCLOSURE_CLOSER_TYPES = frozenset({"valediction", "signature", "address_block"})


def _find_implicit_enclosure_end(
    unit_bids: list[str],
    pos_in_unit: int,
    target_type: str,
    sec_blocks: list[BlockIR],
    idx_by_id: dict[str, int],
) -> int:
    end_pos = pos_in_unit
    if target_type in {"blockquote", "editorial", "verse"}:
        while end_pos + 1 < len(unit_bids):
            nxt = sec_blocks[idx_by_id[unit_bids[end_pos + 1]]]
            if nxt.type == target_type and nxt.epistolary_transition == "none":
                end_pos += 1
            else:
                break
        return end_pos
    if target_type not in _ENCLOSURE_OPENER_TYPES:
        return end_pos

    seen_closer = False
    while end_pos + 1 < len(unit_bids):
        nxt = sec_blocks[idx_by_id[unit_bids[end_pos + 1]]]
        if nxt.epistolary_transition == "starts_new_letter" or nxt.type not in _ENCLOSURE_FLOW_TYPES:
            break
        if seen_closer and nxt.type not in (_ENCLOSURE_CLOSER_TYPES | {"postscript"}):
            break
        end_pos += 1
        if nxt.type in _ENCLOSURE_CLOSER_TYPES:
            seen_closer = True
    return end_pos


def _apply_enclosure_verdict(
    sec_units: list[dict[str, Any]],
    sec_blocks: list[BlockIR],
    u_pos: int,
    target_bid: str,
) -> list[dict[str, Any]]:
    idx_by_id = {b.block_id: i for i, b in enumerate(sec_blocks)}
    unit = sec_units[u_pos]
    if target_bid == unit["start_block_id"] and u_pos > 0:
        prev = sec_units[u_pos - 1]
        prev["block_ids"] = [*prev["block_ids"], *unit["block_ids"]]
        prev["end_block_id"] = unit["end_block_id"]
        prev["end_anchor"] = unit["end_anchor"]
        enc_blks = [sec_blocks[idx_by_id[bid]] for bid in unit["block_ids"]]
        child = _build_enclosure_child(enc_blks, f"child-enc-{len(prev.get('children', [])) + 1}")
        prev["children"] = [*prev.get("children", []), child]
        prev["boundary_confidence"] = "adjudicated"
        return [*sec_units[:u_pos], *sec_units[u_pos + 1 :]]

    if any(target_bid in c["block_ids"] for c in unit.get("children") or []):
        return sec_units

    unit_bids = list(unit["block_ids"])
    pos_in_unit = unit_bids.index(target_bid)
    explicit_end = next(
        (
            i
            for i in range(pos_in_unit, len(unit_bids))
            if sec_blocks[idx_by_id[unit_bids[i]]].epistolary_transition == "ends_enclosure"
        ),
        None,
    )
    target_type = sec_blocks[idx_by_id[target_bid]].type
    end_pos = (
        explicit_end
        if explicit_end is not None
        else _find_implicit_enclosure_end(unit_bids, pos_in_unit, target_type, sec_blocks, idx_by_id)
    )
    enc_blks = [sec_blocks[idx_by_id[bid]] for bid in unit_bids[pos_in_unit : end_pos + 1]]
    child = _build_enclosure_child(enc_blks, f"child-enc-{len(unit.get('children', [])) + 1}")
    unit["children"] = [*unit.get("children", []), child]
    unit["boundary_confidence"] = "adjudicated"
    return sec_units


def _build_enclosure_child(enc_blks: list[BlockIR], child_id: str) -> dict[str, Any]:
    return {
        "child_id": child_id,
        "kind": "enclosure",
        "start_block_id": enc_blks[0].block_id,
        "end_block_id": enc_blks[-1].block_id,
        "start_anchor": make_boundary_anchor(enc_blks[0]).model_dump(mode="json"),
        "end_anchor": make_boundary_anchor(enc_blks[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in enc_blks],
        "title": None,
    }


def _resequence_section_units(sections_out: list[dict[str, Any]]) -> None:
    u_seq = 0
    for sec in sections_out:
        for unit in sec["units"]:
            u_seq += 1
            unit["unit_id"] = f"unit-{u_seq:04d}"


_FORWARD_HEADNOTE_TYPES = _FRAMING_ONLY_LETTER_TYPES | frozenset(
    {"editorial", "illustration", "caption", "epigraph"}
)


_COALESCE_UNIT_KINDS = frozenset({"letter", "letter_excerpt", "diary_entry"})
_PLATE_BRIDGE_PREV_KINDS = _COALESCE_UNIT_KINDS | frozenset({"narrative"})
_PLATE_BRIDGE_NEXT_KINDS = _COALESCE_UNIT_KINDS | frozenset({"editorial_bridge", "narrative", "document"})
_PLATE_CONTINUATION_LEAD_TYPES = frozenset(
    {"facsimile_plate", "illustration", "caption", "imprint", "ornamental_break"}
)
_POST_PLATE_BODY_TYPES = frozenset(
    {"body", "verse", "blockquote", "list_item", "postscript", "valediction", "signed"}
)


def _is_post_plate_continuation_unit(unit: dict[str, Any], by_id: dict[str, BlockIR]) -> bool:
    """Return True when a non-unit span opens with a mid-unit plate/caption then continues prior prose."""
    ublks = [by_id[bid] for bid in (unit.get("block_ids") or ()) if bid in by_id]
    if not ublks or ublks[0].type not in {"facsimile_plate", "illustration"}:
        return False
    first_prose = next((b for b in ublks if b.type not in _PLATE_CONTINUATION_LEAD_TYPES), None)
    return bool(
        first_prose
        and first_prose.type in _POST_PLATE_BODY_TYPES
        and first_prose.continues_from_prev
        and first_prose.epistolary_transition != "starts_new_letter"
    )


def _is_plate_only_apparatus(unit: dict[str, Any], by_id: dict[str, BlockIR]) -> bool:
    """Return True when a standalone apparatus unit contains only plate/illustration/caption blocks."""
    if unit.get("kind") != "apparatus":
        return False
    ublks = [by_id[bid] for bid in (unit.get("block_ids") or ()) if bid in by_id]
    return bool(
        ublks
        and all(b.type in _PLATE_CONTINUATION_LEAD_TYPES for b in ublks)
        and any(b.type in {"facsimile_plate", "illustration"} for b in ublks)
    )


def _is_undated_prose_continuation(unit: dict[str, Any], by_id: dict[str, BlockIR]) -> bool:
    """Return True when an unheaded unit opens directly with prose continuing from the previous page."""
    if unit.get("date_raw"):
        return False
    ublks = [by_id[bid] for bid in (unit.get("block_ids") or ()) if bid in by_id]
    return bool(
        ublks
        and ublks[0].type in _POST_PLATE_BODY_TYPES
        and ublks[0].continues_from_prev
        and ublks[0].epistolary_transition != "starts_new_letter"
    )


def _can_merge_plate_bridge(work: list[dict[str, Any]], idx: int, by_id: dict[str, BlockIR]) -> bool:
    if idx <= 0 or idx + 1 >= len(work):
        return False
    prev_u, curr_u, next_u = work[idx - 1], work[idx], work[idx + 1]
    if prev_u.get("boundary_confidence") == "human_mapped" or next_u.get("boundary_confidence") == "human_mapped":
        return False
    return (
        prev_u.get("kind") in _PLATE_BRIDGE_PREV_KINDS
        and next_u.get("kind") in _PLATE_BRIDGE_NEXT_KINDS
        and _is_plate_only_apparatus(curr_u, by_id)
        and _is_undated_prose_continuation(next_u, by_id)
    )


def _is_framing_only_letter_unit(
    unit: dict[str, Any],
    by_id: dict[str, BlockIR],
    *,
    allow_illustrated_headnote: bool = False,
) -> bool:
    if unit.get("kind") not in _COALESCE_UNIT_KINDS:
        return False
    ublks = [by_id[bid] for bid in (unit.get("block_ids") or ()) if bid in by_id]
    if not ublks:
        return False
    has_epistolary_frame = any(
        b.type in {"letter_header", "dateline", "salutation", "address_block", "margin_note"} for b in ublks
    )
    allowed = _FORWARD_HEADNOTE_TYPES if allow_illustrated_headnote else (_FRAMING_ONLY_LETTER_TYPES | {"editorial"})
    return all(b.type in allowed for b in ublks) and (
        has_epistolary_frame or all(b.type in _FRAMING_ONLY_LETTER_TYPES for b in ublks)
    )


def _merge_unit_pair(
    first: dict[str, Any],
    second: dict[str, Any],
    *,
    primary_is_second: bool,
) -> dict[str, Any]:
    primary = second if primary_is_second else first
    secondary = first if primary_is_second else second
    merged: dict[str, Any] = {**primary}
    merged["start_block_id"] = first["start_block_id"]
    merged["end_block_id"] = second["end_block_id"]
    if "start_anchor" in first:
        merged["start_anchor"] = first["start_anchor"]
    if "end_anchor" in second:
        merged["end_anchor"] = second["end_anchor"]
    merged["block_ids"] = [*(first.get("block_ids") or ()), *(second.get("block_ids") or ())]
    merged["children"] = [*(first.get("children") or ()), *(second.get("children") or ())]
    for key in ("label", "title", "senders", "recipients", "place", "date_raw", "date_iso"):
        if not merged.get(key) and secondary.get(key):
            merged[key] = secondary[key]
    return merged


_EDITORIAL_ONLY_LETTER_TYPES = frozenset(
    {"editorial", "heading", "ornamental_break", "illustration", "facsimile_plate", "caption", "epigraph"}
)
_EPISTOLARY_MARKER_TYPES = frozenset({"letter_header", "salutation", "dateline", "valediction"})
_NON_EPISTOLARY_SECTION_KINDS = frozenset(
    {"frontmatter", "backmatter", "index", "toc", "preface", "introduction", "bibliography", "glossary"}
)


def _split_leading_editorial_stub(
    unit: dict[str, Any],
    sec_kind: str,
    by_id: dict[str, BlockIR],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    bids = list(unit.get("block_ids") or ())
    ublks = [by_id[bid] for bid in bids if bid in by_id]
    split_i = 0
    while split_i < len(ublks) and ublks[split_i].type in {"editorial", "heading", "ornamental_break"}:
        split_i += 1
    if split_i == 0 or split_i >= len(ublks):
        return None, unit
    lead = ublks[:split_i]
    tail = ublks[split_i:]
    lead_kind = "narrative" if sec_kind in _NON_EPISTOLARY_SECTION_KINDS else "editorial_bridge"
    lead_unit = {
        "unit_id": f"{unit.get('unit_id', 'unit')}-ed",
        "kind": lead_kind,
        "start_block_id": lead[0].block_id,
        "end_block_id": lead[-1].block_id,
        "start_anchor": make_boundary_anchor(lead[0]).model_dump(mode="json"),
        "end_anchor": make_boundary_anchor(lead[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in lead],
        "children": [],
    }
    tail_unit = {
        **unit,
        "start_block_id": tail[0].block_id,
        "end_block_id": tail[-1].block_id,
        "start_anchor": make_boundary_anchor(tail[0]).model_dump(mode="json"),
        "end_anchor": make_boundary_anchor(tail[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in tail],
    }
    return lead_unit, tail_unit


def _normalize_plan_units_hygiene(
    units: list[dict[str, Any]],
    sec_kind: str,
    by_id: dict[str, BlockIR],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for raw_u in units:
        u = dict(raw_u)
        if u.get("boundary_confidence") == "human_mapped" or u.get("kind") not in _COALESCE_UNIT_KINDS:
            out.append(u)
            continue
        ublks = [by_id[bid] for bid in (u.get("block_ids") or ()) if bid in by_id]
        if not ublks:
            out.append(u)
            continue
        if all(b.type in _EDITORIAL_ONLY_LETTER_TYPES for b in ublks):
            u["kind"] = "narrative" if sec_kind in _NON_EPISTOLARY_SECTION_KINDS else "editorial_bridge"
            out.append(u)
        elif sec_kind in _NON_EPISTOLARY_SECTION_KINDS and not any(b.type in _EPISTOLARY_MARKER_TYPES for b in ublks):
            u["kind"] = "narrative"
            out.append(u)
        else:
            out.append(u)
    return out


def _coalesce_section_units(
    units: list[dict[str, Any]],
    by_id: dict[str, BlockIR],
    *,
    sec_kind: str = "epistolary_part",
) -> list[dict[str, Any]]:
    work = _normalize_plan_units_hygiene(units, sec_kind, by_id)
    idx = 0
    while idx < len(work):
        curr = work[idx]
        if curr.get("boundary_confidence") == "human_mapped":
            idx += 1
            continue
        has_prev = (
            idx > 0
            and work[idx - 1].get("kind") in _COALESCE_UNIT_KINDS
            and work[idx - 1].get("boundary_confidence") != "human_mapped"
        )
        has_next = (
            idx + 1 < len(work)
            and work[idx + 1].get("kind") in _COALESCE_UNIT_KINDS
            and work[idx + 1].get("boundary_confidence") != "human_mapped"
        )
        if has_prev and _is_post_plate_continuation_unit(curr, by_id):
            work[idx - 1 : idx + 1] = [_merge_unit_pair(work[idx - 1], curr, primary_is_second=False)]
            idx = max(0, idx - 1)
            continue
        if _can_merge_plate_bridge(work, idx, by_id):
            merged_plate = _merge_unit_pair(work[idx - 1], curr, primary_is_second=False)
            work[idx - 1 : idx + 2] = [_merge_unit_pair(merged_plate, work[idx + 1], primary_is_second=False)]
            idx = max(0, idx - 1)
            continue
        is_basic_frame = _is_framing_only_letter_unit(curr, by_id, allow_illustrated_headnote=False)
        is_illus_headnote = has_next and _is_framing_only_letter_unit(curr, by_id, allow_illustrated_headnote=True)
        if not is_basic_frame and not is_illus_headnote:
            idx += 1
            continue
        ublks = [by_id[bid] for bid in (curr.get("block_ids") or ()) if bid in by_id]
        is_closing_addr = all(b.type == "address_block" for b in ublks)
        curr_has_hdr = any(b.type == "letter_header" for b in ublks)
        curr_opens_new = bool(ublks) and (
            ublks[0].type == "letter_header" or ublks[0].epistolary_transition == "starts_new_letter"
        )
        next_blks = (
            [by_id[bid] for bid in (work[idx + 1].get("block_ids") or ()) if bid in by_id]
            if idx + 1 < len(work)
            else []
        )
        next_opens_distinct = (
            bool(next_blks)
            and next_blks[0].type == "letter_header"
            and next_blks[0].epistolary_transition == "starts_new_letter"
            and (
                any(b.type in {"dateline", "ornamental_break"} for b in ublks)
                or not any(b.type == "editorial" for b in ublks)
                or bool(
                    re.match(
                        r"^(?:(?:[Ll]etter|[Ll]ettre|[Ee]pistle|[Ee]pistola|[Bb]rief|[Cc]arta|[Dd]ispatch)\s+[IVXLCDM]{1,7}|[IVXLCDM]{1,7}(?:\.|\)|$)|[(\[]?\d{1,4}\b)",
                        next_blks[0].plain_text.strip(),
                    )
                )
            )
        )
        next_is_body_bridge = (
            idx + 1 < len(work)
            and work[idx + 1].get("kind") == "editorial_bridge"
            and work[idx + 1].get("boundary_confidence") != "human_mapped"
            and any(b.type in {"body", "verse"} for b in next_blks)
        )
        if next_is_body_bridge and not is_closing_addr and curr.get("kind") in {"letter", "diary_entry"}:
            work[idx : idx + 2] = [_merge_unit_pair(curr, work[idx + 1], primary_is_second=False)]
        elif (is_closing_addr and has_prev) or (is_basic_frame and has_prev and not has_next and not curr_opens_new):
            work[idx - 1 : idx + 1] = [_merge_unit_pair(work[idx - 1], curr, primary_is_second=False)]
            idx = max(0, idx - 1)
        elif has_next and not is_closing_addr and not (curr_has_hdr and next_opens_distinct):
            lead_unit, tail_unit = _split_leading_editorial_stub(curr, sec_kind, by_id)
            merged_next = _merge_unit_pair(tail_unit, work[idx + 1], primary_is_second=True)
            work[idx : idx + 2] = [lead_unit, merged_next] if lead_unit is not None else [merged_next]
            if lead_unit is not None:
                idx += 1
        elif is_closing_addr and not has_prev:
            work[idx] = {**curr, "kind": "document"}
            idx += 1
        else:
            idx += 1
    return work


def _is_standalone_letter_span(span: dict[str, Any], sec_blocks: list[BlockIR], sec_kind: str) -> bool:
    ukind = str(span.get("kind") or "narrative")
    if ukind in {"letter", "diary_entry"}:
        return True
    return (
        ukind == "letter_excerpt"
        and sec_kind == "epistolary_part"
        and any(b.type == "letter_header" for b in sec_blocks[int(span["start_idx"]) : int(span["end_idx"]) + 1])
    )


def rebalance_plan_unit_margin_notes(
    u_spans: list[dict[str, Any]],
    sec_blocks: list[BlockIR],
    sec_kind: str,
) -> None:
    """Reassign trailing leading-shoulder margin_notes from prior letter's end to next letter's start (A6-S02)."""
    for k in range(len(u_spans) - 1):
        prev_u, curr_u = u_spans[k], u_spans[k + 1]
        if curr_u.get("boundary_confidence") == "human_mapped":
            continue
        if not (_is_standalone_letter_span(prev_u, sec_blocks, sec_kind) and _is_standalone_letter_span(curr_u, sec_blocks, sec_kind)):
            continue
        while int(prev_u["end_idx"]) > int(prev_u["start_idx"]):
            p_end = int(prev_u["end_idx"])
            c_start = int(curr_u["start_idx"])
            mn = sec_blocks[p_end]
            next_first = sec_blocks[c_start]
            if mn.type != "margin_note" or mn.page_number != next_first.page_number:
                break
            prev_non_mn = next(
                (sec_blocks[j] for j in range(p_end - 1, int(prev_u["start_idx"]) - 1, -1) if sec_blocks[j].type != "margin_note"),
                None,
            )
            if prev_non_mn is None:
                break
            below_prev = mn.page_number > prev_non_mn.page_number or (
                len(mn.bbox) == 4
                and len(prev_non_mn.bbox) == 4
                and (
                    mn.bbox[1] >= prev_non_mn.bbox[3] - 10
                    or (prev_non_mn.type in {"valediction", "signature", "postscript"} and mn.bbox[1] >= prev_non_mn.bbox[1] - 5)
                )
            )
            if not below_prev:
                break
            prev_u["end_idx"] = p_end - 1
            curr_u["start_idx"] = c_start - 1


_HEADPIECE_BLOCK_TYPES = frozenset({"illustration", "ornamental_break"})


def _pop_trailing_page_top_headpiece(
    curr_units: list[dict[str, Any]],
    target_pg: int,
    by_id: dict[str, BlockIR],
) -> list[BlockIR] | None:
    tail_u = curr_units[-1]
    tail_blks = [by_id[bid] for bid in (tail_u.get("block_ids") or ()) if bid in by_id]
    cut = len(tail_blks)
    while cut > 0 and tail_blks[cut - 1].page_number == target_pg and tail_blks[cut - 1].type in _HEADPIECE_BLOCK_TYPES:
        cut -= 1
    if cut == len(tail_blks):
        return None
    if cut > 0:
        if tail_blks[cut - 1].page_number >= target_pg:
            return None
        kept = tail_blks[:cut]
        curr_units[-1] = {
            **tail_u,
            "block_ids": [b.block_id for b in kept],
            "end_block_id": kept[-1].block_id,
            "end_anchor": make_boundary_anchor(kept[-1]).model_dump(mode="json"),
        }
        return tail_blks[cut:]
    if len(curr_units) < 2:
        return None
    prev_end = by_id.get(str(curr_units[-2].get("end_block_id") or ""))
    if prev_end is None or prev_end.page_number >= target_pg:
        return None
    curr_units.pop()
    return tail_blks


def _reunite_cross_section_headpieces(
    sections: list[dict[str, Any]],
    by_id: dict[str, BlockIR],
) -> None:
    """Move page-top `illustration`/`ornamental_break` headpieces stranded at end of `sections[si]` into `sections[si+1]`."""
    for si in range(len(sections) - 1):
        curr_units = sections[si].get("units") or []
        next_units = sections[si + 1].get("units") or []
        if not curr_units or not next_units or sections[si + 1].get("kind") == "backmatter":
            continue
        tail_u, head_u = curr_units[-1], next_units[0]
        if tail_u.get("boundary_confidence") == "human_mapped" or head_u.get("boundary_confidence") == "human_mapped":
            continue
        head_blks = [by_id[bid] for bid in (head_u.get("block_ids") or ()) if bid in by_id]
        if not head_blks or head_blks[0].type not in {"heading", "letter_header"}:
            continue
        moved_blks = _pop_trailing_page_top_headpiece(curr_units, head_blks[0].page_number, by_id)
        if not moved_blks:
            continue
        new_curr_end = by_id.get(str(curr_units[-1].get("end_block_id") or ""))
        sections[si]["end_block_id"] = curr_units[-1]["end_block_id"]
        if new_curr_end is not None:
            sections[si]["end_anchor"] = make_boundary_anchor(new_curr_end).model_dump(mode="json")

        moved_bids = [b.block_id for b in moved_blks]
        start_anchor = make_boundary_anchor(moved_blks[0]).model_dump(mode="json")
        if head_u.get("kind") in {"letter", "letter_excerpt", "diary_entry"}:
            next_units.insert(
                0,
                {
                    "unit_id": f"headpiece-{moved_bids[0]}",
                    "kind": "apparatus",
                    "start_block_id": moved_bids[0],
                    "end_block_id": moved_bids[-1],
                    "start_anchor": start_anchor,
                    "end_anchor": make_boundary_anchor(moved_blks[-1]).model_dump(mode="json"),
                    "block_ids": moved_bids,
                },
            )
        else:
            next_units[0] = {
                **head_u,
                "start_block_id": moved_bids[0],
                "start_anchor": start_anchor,
                "block_ids": [*moved_bids, *(head_u.get("block_ids") or ())],
            }
        sections[si + 1]["start_block_id"] = moved_bids[0]
        sections[si + 1]["start_anchor"] = start_anchor


def _reunite_cross_section_trailing_openers(
    sections: list[dict[str, Any]],
    by_id: dict[str, BlockIR],
) -> None:
    for si in range(len(sections) - 1):
        curr_units = sections[si].get("units") or []
        next_units = sections[si + 1].get("units") or []
        if len(curr_units) < 2 or not next_units:
            continue
        tail_u = curr_units[-1]
        head_u = next_units[0]
        if (
            tail_u.get("boundary_confidence") == "human_mapped"
            or head_u.get("boundary_confidence") == "human_mapped"
            or head_u.get("kind") not in {"letter", "letter_excerpt", "diary_entry"}
            or not _is_framing_only_letter_unit(tail_u, by_id, allow_illustrated_headnote=True)
        ):
            continue
        tail_blks = [by_id[bid] for bid in (tail_u.get("block_ids") or ()) if bid in by_id]
        if not tail_blks or all(b.type == "address_block" for b in tail_blks):
            continue
        curr_units.pop()
        new_curr_end = by_id.get(curr_units[-1]["end_block_id"])
        sections[si]["end_block_id"] = curr_units[-1]["end_block_id"]
        if new_curr_end is not None:
            sections[si]["end_anchor"] = make_boundary_anchor(new_curr_end).model_dump(mode="json")

        merged_head = _merge_unit_pair(tail_u, head_u, primary_is_second=True)
        next_units[0] = merged_head
        sections[si + 1]["start_block_id"] = merged_head["start_block_id"]
        sections[si + 1]["start_anchor"] = make_boundary_anchor(tail_blks[0]).model_dump(mode="json")


def _hoist_frontmatter_trailing_arabic_letters(
    sections: list[dict[str, Any]],
    by_id: dict[str, BlockIR],
) -> None:
    """Move trailing Arabic-folio `letter` units trapped at the end of `frontmatter` into the following epistolary section."""
    for si in range(len(sections) - 1):
        if sections[si].get("kind") != "frontmatter":
            continue
        if sections[si + 1].get("kind") not in {"epistolary_part", "chapter"}:
            continue
        curr_units = sections[si].get("units") or []
        next_units = sections[si + 1].get("units") or []
        moved = False
        while len(curr_units) >= 2:
            tail_u = curr_units[-1]
            if tail_u.get("boundary_confidence") == "human_mapped" or tail_u.get("kind") not in {"letter", "diary_entry"}:
                break
            first_bid = (tail_u.get("block_ids") or [tail_u.get("start_block_id")])[0]
            first_blk = by_id.get(first_bid) if first_bid else None
            folio = (first_blk.printed_folio or "").strip() if first_blk is not None else ""
            if not (folio.isascii() and folio.isdigit()):
                break
            next_units.insert(0, curr_units.pop())
            moved = True
        if not moved:
            continue
        new_curr_end = by_id.get(curr_units[-1]["end_block_id"])
        sections[si]["end_block_id"] = curr_units[-1]["end_block_id"]
        if new_curr_end is not None:
            sections[si]["end_anchor"] = make_boundary_anchor(new_curr_end).model_dump(mode="json")
        new_next_start = by_id.get(next_units[0]["start_block_id"])
        sections[si + 1]["start_block_id"] = next_units[0]["start_block_id"]
        if new_next_start is not None:
            sections[si + 1]["start_anchor"] = make_boundary_anchor(new_next_start).model_dump(mode="json")


_BRIDGE_HEADNOTE_ALLOWED_TYPES = _FORWARD_HEADNOTE_TYPES | frozenset({"blockquote", "verse"})
_BRIDGE_PRE_HEADER_TYPES = frozenset({"editorial", "blockquote", "verse", "ornamental_break", "heading"})
_SIGNED_CLOSER_TYPES = frozenset({"signature", "valediction"})
_NUMBERED_HEADER_START_RE = re.compile(
    r"^(?:(?:[Ll]etter|[Ll]ettre|[Ee]pistle|[Ee]pistola|[Bb]rief|[Cc]arta|[Dd]ispatch)\s+[IVXLCDM\d]+|[IVXLCDM]{1,7}(?:\.|\)|\b)|[(\[]?\d{1,4}[a-z]?\b|[A-Z]\.)"
)


def _split_bridge_before_header(
    unit: dict[str, Any],
    sec_kind: str,
    by_id: dict[str, BlockIR],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    ublks = [by_id[bid] for bid in (unit.get("block_ids") or ()) if bid in by_id]
    types = [b.type for b in ublks]
    if "letter_header" not in types:
        return None, unit
    first_lh = types.index("letter_header")
    if first_lh == 0 or not all(t in _BRIDGE_PRE_HEADER_TYPES for t in types[:first_lh]):
        return None, unit
    lead = ublks[:first_lh]
    tail = ublks[first_lh:]
    lead_kind = "narrative" if sec_kind in _NON_EPISTOLARY_SECTION_KINDS else "editorial_bridge"
    lead_unit = {
        "unit_id": f"{unit.get('unit_id', 'unit')}-ed",
        "kind": lead_kind,
        "start_block_id": lead[0].block_id,
        "end_block_id": lead[-1].block_id,
        "start_anchor": make_boundary_anchor(lead[0]).model_dump(mode="json"),
        "end_anchor": make_boundary_anchor(lead[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in lead],
        "children": [],
    }
    tail_unit = {
        **unit,
        "start_block_id": tail[0].block_id,
        "end_block_id": tail[-1].block_id,
        "start_anchor": make_boundary_anchor(tail[0]).model_dump(mode="json"),
        "end_anchor": make_boundary_anchor(tail[-1]).model_dump(mode="json"),
        "block_ids": [b.block_id for b in tail],
    }
    return lead_unit, tail_unit


def _is_severed_bridge_headnote(
    tail_blks: list[BlockIR],
    nxt_blks: list[BlockIR],
) -> bool:
    if not tail_blks or tail_blks[0].type != "letter_header" or tail_blks[-1].type == "ornamental_break":
        return False
    t_types = [b.type for b in tail_blks]
    if not all(t in _BRIDGE_HEADNOTE_ALLOWED_TYPES for t in t_types):
        return False
    if any(t in {"dateline", "salutation", "signature", "valediction", "body"} for t in t_types):
        return False
    nxt_numbered = (
        bool(nxt_blks)
        and nxt_blks[0].type == "letter_header"
        and bool(_NUMBERED_HEADER_START_RE.match(nxt_blks[0].plain_text.strip()))
    )
    return not nxt_numbered


def _rescue_and_reunite_bridge_headers(
    units: list[dict[str, Any]],
    sec_kind: str,
    by_id: dict[str, BlockIR],
) -> list[dict[str, Any]]:
    rescued: list[dict[str, Any]] = []
    for raw_u in units:
        u = dict(raw_u)
        if u.get("boundary_confidence") != "human_mapped" and u.get("kind") == "editorial_bridge":
            ublks = [by_id[bid] for bid in (u.get("block_ids") or ()) if bid in by_id]
            types = [b.type for b in ublks]
            if ublks and types[0] == "letter_header" and "editorial" not in types and "body" in types and any(t in _SIGNED_CLOSER_TYPES for t in types):
                u = {**u, "kind": "letter"}
        rescued.append(u)

    out: list[dict[str, Any]] = []
    idx = 0
    while idx < len(rescued):
        curr = rescued[idx]
        nxt = rescued[idx + 1] if idx + 1 < len(rescued) else None
        can_check = (
            curr.get("kind") == "editorial_bridge"
            and curr.get("boundary_confidence") != "human_mapped"
            and nxt is not None
            and nxt.get("kind") in _COALESCE_UNIT_KINDS
            and nxt.get("boundary_confidence") != "human_mapped"
        )
        if can_check:
            lead_u, tail_u = _split_bridge_before_header(curr, sec_kind, by_id)
            t_blks = [by_id[bid] for bid in (tail_u.get("block_ids") or ()) if bid in by_id]
            n_blks = [by_id[bid] for bid in (nxt.get("block_ids") or ()) if bid in by_id] if nxt else []
            if _is_severed_bridge_headnote(t_blks, n_blks) and nxt is not None:
                if lead_u is not None:
                    out.append(lead_u)
                rescued[idx + 1] = _merge_unit_pair(tail_u, nxt, primary_is_second=True)
                idx += 1
                continue
        out.append(curr)
        idx += 1
    return out


def _promote_complete_signed_excerpts(
    units: list[dict[str, Any]],
    by_id: dict[str, BlockIR],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for u in units:
        if u.get("kind") == "letter_excerpt" and u.get("boundary_confidence") != "human_mapped":
            ublks = [by_id[bid] for bid in (u.get("block_ids") or ()) if bid in by_id]
            types = [b.type for b in ublks]
            has_opener = any(
                b.epistolary_transition == "starts_new_letter" or b.type in {"letter_header", "salutation"}
                for b in ublks[:3]
            )
            has_closer = any(b.type in _SIGNED_CLOSER_TYPES for b in ublks[-2:])
            if has_opener and has_closer and "heading" not in types:
                u = {**u, "kind": "letter"}
        out.append(u)
    return out


def coalesce_phantom_plan_units(plan: dict[str, Any], content_blocks: list[BlockIR]) -> dict[str, Any]:
    """Deterministically normalize mistagged framing/editorial units without mutating human_mapped spans."""
    by_id = {b.block_id: b for b in content_blocks}
    raw_sections = [dict(s, units=list(s.get("units") or ())) for s in (plan.get("sections") or ())]
    _reunite_cross_section_headpieces(raw_sections, by_id)
    _reunite_cross_section_trailing_openers(raw_sections, by_id)
    _hoist_frontmatter_trailing_arabic_letters(raw_sections, by_id)
    new_sections: list[dict[str, Any]] = []
    for sec in raw_sections:
        sec_copy = dict(sec)
        sec_kind = str(sec.get("kind") or "epistolary_part")
        norm_units = _normalize_plan_units_hygiene(list(sec.get("units") or ()), sec_kind, by_id)
        reunited_units = _rescue_and_reunite_bridge_headers(norm_units, sec_kind, by_id)
        coalesced_units = _coalesce_section_units(reunited_units, by_id, sec_kind=sec_kind)
        sec_copy["units"] = _promote_complete_signed_excerpts(coalesced_units, by_id)
        new_sections.append(sec_copy)
    return {**plan, "sections": new_sections}


def _run_pass2b_sections(
    content_blocks: list[BlockIR],
    snapped_sections: list[dict[str, Any]],
    *,
    prompt_text: str,
    pass2b_model: str,
    fallback_model: str | None,
    ledger: CostLedger,
    provider_factory: Callable[[str], Any],
    repo_root: Path,
    max_concurrency: int,
    models_used: dict[str, str],
    max_out_tok: int,
    fn_glosses: dict[str, str] | None = None,
    book_genre: str = "epistolary",
) -> tuple[list[dict[str, Any]], int]:
    non_fm_start = next(
        (
            int(s["start_idx"])
            for s in snapped_sections
            if str(s.get("kind") or "chapter") not in {"frontmatter", "index", "backmatter"}
        ),
        0,
    )
    tasks: list[tuple[int, int, str, str, list[BlockIR], str | None]] = []
    for sec_i, sp in enumerate(snapped_sections):
        sec_start = int(sp["start_idx"])
        sec_blks = content_blocks[sec_start : int(sp["end_idx"]) + 1]
        title_p = str(sp.get("title_plain") or f"Section {sec_i + 1}")
        skind = str(sp.get("kind") or "chapter")
        offset = 0
        for sub_i, sub_blks in enumerate(_split_section_subbatches(sec_blks, book_genre=book_genre)):
            g_pos = sec_start + offset
            yr_hint = (
                _extract_prior_year_hint(content_blocks[non_fm_start:g_pos], g_pos - non_fm_start, fn_glosses)
                if (skind in {"epistolary_part", "chapter"} and g_pos > non_fm_start) or sub_i > 0
                else None
            )
            tasks.append((sec_i, sub_i, title_p, skind, sub_blks, yr_hint))
            offset += len(sub_blks)

    subbatch_results: dict[tuple[int, int], tuple[list[dict[str, Any]], list[BlockIR], str]] = {}
    with ThreadPoolExecutor(max_workers=max(1, max_concurrency)) as pool:
        futs = {
            pool.submit(
                _run_pass2b_subbatch,
                sec_title=title_p,
                sec_kind=skind,
                batch_blocks=sub_blks,
                prompt_text=prompt_text,
                pass2b_model=pass2b_model,
                fallback_model=fallback_model,
                ledger=ledger,
                provider_factory=provider_factory,
                repo_root=repo_root,
                fn_glosses=fn_glosses,
                prior_year_hint=yr_hint,
                book_genre=book_genre,
            ): (sec_i, sub_i, sub_blks)
            for sec_i, sub_i, title_p, skind, sub_blks, yr_hint in tasks
        }
        for fut in as_completed(futs):
            sec_i, sub_i, sub_blks = futs[fut]
            snapped_u, used_m, out_tok = fut.result()
            max_out_tok = max(max_out_tok, out_tok)
            models_used.setdefault("pass2b", used_m)
            subbatch_results[(sec_i, sub_i)] = (snapped_u, sub_blks, used_m)

    sections_out: list[dict[str, Any]] = []
    u_seq, c_seq = 0, 0
    for sec_i, sp in enumerate(snapped_sections):
        sec_blks = content_blocks[int(sp["start_idx"]) : int(sp["end_idx"]) + 1]
        sec_units: list[dict[str, Any]] = []
        for key in sorted(k for k in subbatch_results if k[0] == sec_i):
            snapped_u, sub_blks, _ = subbatch_results[key]
            part_u, u_seq, c_seq = _materialize_units(snapped_u, sub_blks, u_seq, c_seq)
            sec_units.extend(part_u)
        title_p = str(sp.get("title_plain") or f"Section {sec_i + 1}")
        sections_out.append(
            {
                "section_id": f"sec-{sec_i + 1:02d}",
                "kind": str(sp.get("kind") or "chapter"),
                "title_plain": title_p,
                "title_tagged": title_p,
                "start_block_id": sec_blks[0].block_id,
                "end_block_id": sec_blks[-1].block_id,
                "start_anchor": make_boundary_anchor(sec_blks[0]).model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(sec_blks[-1]).model_dump(mode="json"),
                "units": sec_units,
            }
        )
    return sections_out, max_out_tok


def _run_pass2c_verification(
    *,
    content_blocks: list[BlockIR],
    sections_out: list[dict[str, Any]],
    decision_model: str,
    escalation_model: str,
    fallback_model: str | None,
    max_boundaries: int,
    resolved_run_dir: Path | None,
    source_pdf: Path | None,
    crop_dir: Path,
    ledger: CostLedger,
    provider_factory: Callable[[str], Any],
    repo_root: Path,
    models_used: dict[str, str],
    fn_glosses: dict[str, str] | None = None,
) -> tuple[int, int]:
    all_units = [u for sec in sections_out for u in sec["units"]]
    cands = _find_boundary_candidates(content_blocks, all_units, max_boundaries=max_boundaries)
    dec_provider = provider_factory(decision_model)
    if not (isinstance(dec_provider, GeminiProvider) or getattr(dec_provider, "name", "") == "mock"):
        return 0, 0

    verified, escalated = 0, 0
    for cand in cands:
        bid = cand["block"].block_id
        live_unit = next(
            (u for sec in sections_out for u in sec["units"] if bid in (u.get("block_ids") or ())),
            cand.get("unit"),
        )
        live_cand = {**cand, "unit": live_unit}
        try:
            verdict, did_verify, did_esc = _adjudicate_single_boundary(
                cand=live_cand,
                blocks=content_blocks,
                decision_provider=dec_provider,
                decision_model=decision_model,
                escalation_model=escalation_model,
                fallback_model=fallback_model,
                run_dir=resolved_run_dir,
                source_pdf=source_pdf,
                crop_dir=crop_dir,
                ledger=ledger,
                provider_factory=provider_factory,
                repo_root=repo_root,
                fn_glosses=fn_glosses,
            )
        except CostCeilingExceeded:
            break
        except RuntimeError:
            continue
        if did_verify:
            verified += 1
            models_used.setdefault("pass2c_decision", decision_model)
        if did_esc:
            escalated += 1
            models_used.setdefault("pass2c_escalation", escalation_model)
        if verdict:
            for sec in sections_out:
                sec_ids = {u_bid for u in sec["units"] for u_bid in u["block_ids"]}
                if bid in sec_ids:
                    sec_blks = [b for b in content_blocks if b.block_id in sec_ids]
                    sec["units"] = _apply_boundary_verdict(sec["units"], sec_blks, bid, verdict)
                    break
    return verified, escalated


def _maybe_verify_run_paragraph_seams(
    *,
    pages: list[PageIR] | None,
    skip_decisions: bool,
    book_id: str,
    active_run_id: str,
    run_dir: str | Path | None,
    source_pdf: str | Path | None,
    pass2a_model: str,
    max_concurrency: int,
    cost_ceiling_usd: float,
    out_path: str | Path | None,
    ledger: CostLedger | None,
    provider_factory: Callable[[str], Any],
    repo: RepoPaths,
) -> CostLedger | None:
    if pages is not None or skip_decisions or parse_model_route(pass2a_model)[0] == "mock":
        return ledger
    cand_rdir = Path(run_dir) if run_dir is not None else repo.find_run_dir(book_id, active_run_id)
    if cand_rdir is None or not cand_rdir.is_dir():
        return ledger
    if (cand_rdir / "ir" / "seam_breaks_auto.json").is_file():
        return ledger
    from lanterns.extraction.page_seam_verifier import verify_cross_page_paragraph_seams
    from lanterns.extraction.proof_overlay import is_human_protected_page, load_proof_ledger

    target_out = Path(out_path) if out_path is not None else (cand_rdir / "ir" / "structure_auto.json")
    eff_ledger = ledger or CostLedger(target_out.parent / "structure_cost_ledger.jsonl", ceiling_usd=cost_ceiling_usd)
    proof_pages = (load_proof_ledger(book_id, repo_root=repo.root).get("pages") or {}) if book_id else {}
    prot = {int(k) for k, v in proof_pages.items() if str(k).isdigit() and is_human_protected_page(v)}
    verify_cross_page_paragraph_seams(
        run_dir=cand_rdir,
        source_pdf=_resolve_pdf_hint(book_id, source_pdf, repo),
        protected_pages=prot,
        max_concurrency=max_concurrency,
        ledger=eff_ledger,
        provider_factory=provider_factory,
        repo_root=repo.root,
    )
    return eff_ledger


def run_structure_pass(
    *,
    pages: list[PageIR] | None = None,
    book_id: str = "book",
    active_run_id: str = "manual",
    run_dir: str | Path | None = None,
    out_path: str | Path | None = None,
    repo_root: str | Path | None = None,
    source_pdf: str | Path | None = None,
    cost_ceiling_usd: float = 0.25,
    max_concurrency: int = 4,
    max_boundaries: int = 40,
    skip_decisions: bool = False,
    pass2a_model: str = DEFAULT_PASS2A_MODEL,
    pass2b_model: str = DEFAULT_PASS2B_MODEL,
    decision_model: str = DEFAULT_DECISION_MODEL,
    escalation_model: str = DEFAULT_ESCALATION_MODEL,
    fallback_model: str | None = DEFAULT_FALLBACK_MODEL,
    ledger: CostLedger | None = None,
    provider_factory: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """Execute Seam Verify -> Pass 2A -> Pass 2B -> Pass 2C and write schema-validated `structure_auto.json`."""
    eff_factory = provider_factory or build_provider
    repo = RepoPaths.from_root(repo_root)
    routes = [r for r in (pass2a_model, pass2b_model, decision_model, escalation_model, fallback_model) if r]
    non_mock_routes = [r for r in routes if parse_model_route(r)[0] != "mock"]
    if non_mock_routes:
        ensure_priced_routes(non_mock_routes, root=str(repo.root))

    ledger = _maybe_verify_run_paragraph_seams(
        pages=pages,
        skip_decisions=skip_decisions,
        book_id=book_id,
        active_run_id=active_run_id,
        run_dir=run_dir,
        source_pdf=source_pdf,
        pass2a_model=pass2a_model,
        max_concurrency=max_concurrency,
        cost_ceiling_usd=cost_ceiling_usd,
        out_path=out_path,
        ledger=ledger,
        provider_factory=eff_factory,
        repo=repo,
    )

    content_blocks, resolved_run_dir, fn_glosses = prepare_structure_blocks_with_glosses(
        pages,
        book_id=book_id,
        active_run_id=active_run_id,
        run_dir=run_dir,
        repo_root=repo.root,
    )
    target_out = (
        Path(out_path)
        if out_path is not None
        else ((resolved_run_dir / "ir" / "structure_auto.json") if resolved_run_dir else repo.structure_auto_path(book_id, active_run_id))
    )
    eff_ledger = ledger or CostLedger(target_out.parent / "structure_cost_ledger.jsonl", ceiling_usd=cost_ceiling_usd)
    spend_before = eff_ledger.total_spent_usd
    prompt_text = load_prompt("structure_pass_v1", root=str(repo.root))

    if not content_blocks:
        empty_plan = {
            "schema_version": "1.0.0",
            "book_id": book_id,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "decisions_verified": 0,
            "escalated_count": 0,
            "max_call_output_tokens": 0,
            "models_used": {},
            "total_cost_usd": 0.0,
            "sections": [],
        }
        atomic_write_json(target_out, empty_plan)
        return empty_plan

    snapped_sections, models_used, max_out_tok = run_pass_2a(
        content_blocks,
        prompt_text=prompt_text,
        pass2a_model=pass2a_model,
        fallback_model=fallback_model,
        ledger=eff_ledger,
        provider_factory=eff_factory,
        repo_root=repo.root,
        fn_glosses=fn_glosses,
    )
    book_meta = BookConfig.resolve_collection_defaults(book_id, repo_root=repo.root)
    book_genre = str(book_meta.get("genre") or "epistolary")
    sections_out, max_out_tok = _run_pass2b_sections(
        content_blocks,
        snapped_sections,
        prompt_text=prompt_text,
        pass2b_model=pass2b_model,
        fallback_model=fallback_model,
        ledger=eff_ledger,
        provider_factory=eff_factory,
        repo_root=repo.root,
        max_concurrency=max_concurrency,
        models_used=models_used,
        max_out_tok=max_out_tok,
        fn_glosses=fn_glosses,
        book_genre=book_genre,
    )
    decisions_verified, escalated_count = (
        (0, 0)
        if skip_decisions
        else _run_pass2c_verification(
            content_blocks=content_blocks,
            sections_out=sections_out,
            decision_model=decision_model,
            escalation_model=escalation_model,
            fallback_model=fallback_model,
            max_boundaries=max_boundaries,
            resolved_run_dir=resolved_run_dir,
            source_pdf=_resolve_pdf_hint(book_id, source_pdf, repo),
            crop_dir=target_out.parent / "_boundary_strips",
            ledger=eff_ledger,
            provider_factory=eff_factory,
            repo_root=repo.root,
            models_used=models_used,
            fn_glosses=fn_glosses,
        )
    )
    eff_ledger.flush()
    plan: dict[str, Any] = {
        "schema_version": "1.0.0",
        "book_id": book_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "decisions_verified": decisions_verified,
        "escalated_count": escalated_count,
        "max_call_output_tokens": max_out_tok,
        "models_used": models_used,
        "total_cost_usd": round(max(0.0, eff_ledger.total_spent_usd - spend_before), 6),
        "sections": sections_out,
    }
    plan = coalesce_phantom_plan_units(plan, content_blocks)
    _resequence_section_units(plan["sections"])
    validate_data("structure_plan", plan, root=str(repo.root))
    atomic_write_json(target_out, plan)
    return plan


def _resolve_pdf_hint(book_id: str, source_pdf: str | Path | None, repo: RepoPaths) -> Path | None:
    if source_pdf:
        return Path(source_pdf)
    toml_p = repo.book_dir(book_id) / "book.toml"
    if not toml_p.is_file():
        return None
    return BookConfig.load(book_id, paths=repo).resolve_source_pdf_path(paths=repo)


def has_live_gemini_credentials() -> bool:
    return bool(os.environ.get("GEMINI_API_KEY", "").strip())
