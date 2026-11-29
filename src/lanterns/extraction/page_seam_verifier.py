"""Two-stage multimodal verification of cross-page paragraph seams (`D31`).

ROLE: Eliminate single-page Batch VLM blind spots where a top-of-page indented paragraph
is mis-tagged `alignment='left', continues_from_prev=True` (or `continues_to_next=True`
is set on a short terminal bottom line), causing false cross-page paragraph merges.
INPUTS: Stored `PageIR` sequence (`run_dir`), `source_pdf` (or rendered PNGs), and `CostLedger`.
OUTPUTS: `<run_dir>/ir/seam_breaks_auto.json` consumed deterministically before Plane-2 overlays.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any

from PIL import Image

from lanterns.core.atomic import atomic_write_json
from lanterns.core.cost import CostCeilingExceeded, CostLedger
from lanterns.core.models import FURNITURE_BLOCK_TYPES, BlockIR, PageIR
from lanterns.core.pricing import conservative_call_reservation_usd, estimate_cost_usd, parse_model_route
from lanterns.extraction.line_wraps import (
    _boundary_prose_index,
    _is_bridgeable_pair,
    _is_completed_paragraph_break,
    count_corpus_word_forms,
    starts_lowercase,
)
from lanterns.extraction.pdf_ingest import crop_normalized_bbox
from lanterns.extraction.pipeline import SEAM_BREAKS_FILENAME, apply_seam_breaks_auto, load_pages_from_run_dir
from lanterns.providers.base import ProviderRequest, ProviderSuccess
from lanterns.providers.router import build_provider

__all__ = [
    "DEFAULT_SEAM_STAGE1_MODEL",
    "DEFAULT_SEAM_STAGE2_MODEL",
    "SEAM_BREAKS_FILENAME",
    "apply_seam_breaks_auto",
    "crop_aligned_seam_strip",
    "find_terminal_prose_seam_candidates",
    "verify_cross_page_paragraph_seams",
]

DEFAULT_SEAM_STAGE1_MODEL = "gemini/gemini-3.8-flash"
DEFAULT_SEAM_STAGE2_MODEL = "gemini/gemini-4-hydrogen"

_STRIP_INLINE_TAGS_RE = re.compile(r"<fnref>[^<]*</fnref>|<sup>[^<]*</sup>|</?[a-z]{1,2}>", re.IGNORECASE)
_TERMINAL_SENTENCE_RE = re.compile(r'[.?!]["”\x27’)\]]*\s*$')

_SEAM_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["prev_line_short", "first_line_indented", "verdict"],
    "properties": {
        "prev_line_short": {"type": "boolean"},
        "first_line_indented": {"type": "boolean"},
        "verdict": {"type": "string", "enum": ["new_paragraph", "same_paragraph_continuation"]},
    },
}

_SEAM_PROMPT = (
    "Inspect this rail-aligned two-page prose seam strip separated by a dark horizontal bar "
    "(running headers and footnotes are cropped out).\n"
    "- TOP panel (end of page N): final lines of the bottom block ending with `prev_tail`.\n"
    "- BOTTOM panel (top of page N+1): opening lines of the top block starting with `next_head`.\n\n"
    "Classify whether `next_head` starts a `new_paragraph` or is a `same_paragraph_continuation`:\n"
    "1. Within the TOP panel only: compare the right end of the last line of `prev_tail` (ignoring any "
    "bottom-right catchword or signature mark) against the full justified lines immediately above it. "
    "Set `prev_line_short: true` ONLY if that final line stops clearly short with blank white space before "
    "the right margin (< ~82% of full line width). Full-width justified lines are `prev_line_short: false`.\n"
    "2. Within the BOTTOM panel only: compare line 1's left ink edge of `next_head` strictly against "
    "line 2's left ink edge of that SAME block (never compare TOP left margin to BOTTOM left margin, as "
    "recto/verso margins shift). Set `first_line_indented: true` if line 1 is visibly indented inward "
    "relative to line 2, or opens a standalone heading or numbered item.\n"
    "3. Return `new_paragraph` if `prev_line_short` is true OR `first_line_indented` is true; return "
    "`same_paragraph_continuation` when BOTH are false."
)


def _ends_with_terminal_punctuation(tagged_text: str) -> bool:
    cleaned = _STRIP_INLINE_TAGS_RE.sub("", tagged_text or "").strip()
    return bool(_TERMINAL_SENTENCE_RE.search(cleaned))


def find_terminal_prose_seam_candidates(
    pages: list[PageIR],
    *,
    protected_pages: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Return cross-page prose join candidates where `left_blk` ends at terminal `.?!` and `right_blk` starts non-lowercase."""
    prot = set(protected_pages or ())
    joined_counts, hyphen_counts = count_corpus_word_forms(pages)
    failed_pnums = {p.page_number for p in pages if p.failed_closed}
    page_by_num = {p.page_number: p for p in pages if not p.failed_closed}
    content_by_page = {
        pnum: [b for b in page.blocks if b.type not in FURNITURE_BLOCK_TYPES and b.type != "footnote"]
        for pnum, page in page_by_num.items()
    }
    sorted_pnums = sorted(pnum for pnum, blks in content_by_page.items() if blks)
    prose_pages = [
        (pnum, first_i, last_i)
        for pnum in sorted_pnums
        if (first_i := _boundary_prose_index(content_by_page[pnum], from_end=False)) is not None
        and (last_i := _boundary_prose_index(content_by_page[pnum], from_end=True)) is not None
    ]

    candidates: list[dict[str, Any]] = []
    for idx in range(len(prose_pages) - 1):
        p_curr, _, left_idx = prose_pages[idx]
        p_next, right_idx, _ = prose_pages[idx + 1]
        lb = content_by_page[p_curr][left_idx]
        rb = content_by_page[p_next][right_idx]
        if not _is_bridgeable_pair(p_curr, p_next, lb, rb, failed_pnums, prot):
            continue
        if _is_completed_paragraph_break(lb, rb, joined_counts, hyphen_counts):
            continue
        if starts_lowercase(rb.plain_text or "") or not _ends_with_terminal_punctuation(lb.tagged_text):
            continue
        candidates.append(
            {
                "left_page": page_by_num[p_curr],
                "right_page": page_by_num[p_next],
                "left_block": lb,
                "right_block": rb,
            }
        )
    return candidates


def _resolve_scan_source(page_number: int, run_dir: Path | None, source_pdf: Path | None) -> Path | None:
    if run_dir is not None:
        for sub in ("renders", "evidence/renders"):
            cand = run_dir / sub / f"page_{page_number:04d}.png"
            if cand.is_file():
                return cand
    return source_pdf if (source_pdf is not None and source_pdf.is_file()) else None


def _compute_top_crop_box(left_blk: BlockIR, left_page: PageIR) -> list[int]:
    lx0, ly0, lx1, ly1 = left_blk.bbox if len(left_blk.bbox) == 4 else [0, 500, 1000, 920]
    fn_ys = [
        b.bbox[1]
        for b in left_page.blocks
        if b.type == "footnote" and len(b.bbox) == 4 and b.bbox != [0, 0, 1000, 1000] and b.bbox[1] > 450
    ]
    eff_y1 = min(ly1 + 18, min(fn_ys) - 6) if fn_ys else min(1000, ly1 + 18)
    eff_y1 = max(200, min(1000, eff_y1))
    eff_y0 = max(0, min(ly0 - 80, eff_y1 - 240))
    return [max(0, lx0 - 20), eff_y0, min(1000, lx1 + 20), max(eff_y0 + 40, eff_y1)]


def _compute_bottom_crop_box(right_blk: BlockIR, right_page: PageIR) -> list[int]:
    rx0, ry0, rx1, ry1 = right_blk.bbox if len(right_blk.bbox) == 4 else [0, 100, 1000, 480]
    hdr_ys = [
        b.bbox[3]
        for b in right_page.blocks
        if b.type == "running_header" and len(b.bbox) == 4 and b.bbox != [0, 0, 1000, 1000] and b.bbox[3] < 220
    ]
    min_y0 = max(hdr_ys) + 4 if hdr_ys else 0
    eff_y0 = max(min_y0, ry0 - 14)
    eff_y1 = min(1000, max(eff_y0 + 80, min(ry1 + 140, eff_y0 + 480)))
    return [max(0, rx0 - 20), eff_y0, min(1000, rx1 + 20), eff_y1]


def crop_aligned_seam_strip(
    left_blk: BlockIR,
    right_blk: BlockIR,
    *,
    left_page: PageIR,
    right_page: PageIR,
    run_dir: Path | None,
    source_pdf: Path | None,
    out_path: Path,
) -> str | None:
    """Render a width-normalized, running-header-free, footnote-free two-page seam strip."""
    left_src = _resolve_scan_source(left_page.page_number, run_dir, source_pdf)
    right_src = _resolve_scan_source(right_page.page_number, run_dir, source_pdf)
    if left_src is None or right_src is None:
        return None

    out_path.parent.mkdir(parents=True, exist_ok=True)
    top_tmp = out_path.with_name(f"_tmp_{out_path.stem}_top.png")
    bot_tmp = out_path.with_name(f"_tmp_{out_path.stem}_bot.png")
    crop_normalized_bbox(
        left_src,
        _compute_top_crop_box(left_blk, left_page),
        top_tmp,
        page_number=left_page.page_number,
        dpi=220,
        pad_norm=0,
    )
    crop_normalized_bbox(
        right_src,
        _compute_bottom_crop_box(right_blk, right_page),
        bot_tmp,
        page_number=right_page.page_number,
        dpi=220,
        pad_norm=0,
    )
    if not (top_tmp.is_file() and bot_tmp.is_file()):
        top_tmp.unlink(missing_ok=True)
        bot_tmp.unlink(missing_ok=True)
        return None

    target_w = 960
    with Image.open(top_tmp) as im1, Image.open(bot_tmp) as im2:
        h1 = max(40, int(im1.height * target_w / max(1, im1.width)))
        h2 = max(40, int(im2.height * target_w / max(1, im2.width)))
        r1 = im1.convert("RGB").resize((target_w, h1), Image.Resampling.LANCZOS)
        r2 = im2.convert("RGB").resize((target_w, h2), Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (target_w, h1 + 8 + h2), (70, 70, 75))
        canvas.paste(r1, (0, 0))
        canvas.paste(r2, (0, h1 + 8))
        canvas.save(out_path, format="PNG")
    top_tmp.unlink(missing_ok=True)
    bot_tmp.unlink(missing_ok=True)
    return str(out_path) if out_path.is_file() else None


def _invoke_seam_model(
    route_spec: str,
    context_text: str,
    strip_path: str,
    *,
    page_number: int,
    ledger: CostLedger | None,
    provider_factory: Callable[[str], Any],
    repo_root: str | Path | None,
) -> dict[str, Any] | None:
    prov_name, model_name = parse_model_route(route_spec)
    provider = provider_factory(route_spec)
    is_mock = getattr(provider, "name", prov_name) == "mock"
    reserved = 0.0
    if ledger is not None and not is_mock:
        est = conservative_call_reservation_usd(prov_name, model_name, root=str(repo_root) if repo_root else None)
        reserved = ledger.acquire_slot(min(0.015, est))
    req = ProviderRequest(
        prompt=_SEAM_PROMPT,
        dynamic_suffix=context_text,
        image_paths=[strip_path],
        schema_dict=_SEAM_SCHEMA,
        settings={"service_tier": "standard", "thinking_level": "low", "max_output_tokens": 512, "timeout_ms": 60_000},
    )
    res = provider.extract_page(req)
    if isinstance(res, ProviderSuccess):
        if ledger is not None and not is_mock:
            in_tok = int(res.provenance.get("input_tokens") or 0)
            out_tok = int(res.provenance.get("output_tokens") or 0)
            cost_val = estimate_cost_usd(
                prov_name,
                model_name,
                in_tok,
                out_tok,
                root=str(repo_root) if repo_root else None,
            )
            ledger.release_and_record(
                reserved,
                stage="structure_seam_verify",
                provider=prov_name,
                model=model_name,
                cost_usd=cost_val,
                page_number=page_number,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )
        return res.data if res.data.get("verdict") in {"new_paragraph", "same_paragraph_continuation"} else None
    if ledger is not None and not is_mock:
        ledger.release_without_spend(reserved)
    return None


def _adjudicate_seam_candidate(
    cand: dict[str, Any],
    *,
    run_dir: Path,
    source_pdf: Path | None,
    strip_dir: Path,
    stage1_model: str,
    stage2_model: str,
    ledger: CostLedger | None,
    provider_factory: Callable[[str], Any],
    repo_root: str | Path | None,
) -> dict[str, Any] | None:
    lb: BlockIR = cand["left_block"]
    rb: BlockIR = cand["right_block"]
    lp: PageIR = cand["left_page"]
    rp: PageIR = cand["right_page"]
    strip_file = strip_dir / f"seam_{lb.block_id}_{rb.block_id}.png"
    strip_path = crop_aligned_seam_strip(
        lb,
        rb,
        left_page=lp,
        right_page=rp,
        run_dir=run_dir,
        source_pdf=source_pdf,
        out_path=strip_file,
    )
    if strip_path is None:
        return None
    ctx = (
        f"TOP (`prev_tail`, p.{lp.page_number} {lb.block_id}): ...{(lb.plain_text or '').strip()[-90:]}\n"
        f"BOTTOM (`next_head`, p.{rp.page_number} {rb.block_id}): {(rb.plain_text or '').strip()[:90]}..."
    )
    s1 = _invoke_seam_model(
        stage1_model,
        ctx,
        strip_path,
        page_number=rp.page_number,
        ledger=ledger,
        provider_factory=provider_factory,
        repo_root=repo_root,
    )
    if s1 is None or s1.get("verdict") != "new_paragraph":
        return None
    s2 = _invoke_seam_model(
        stage2_model,
        ctx,
        strip_path,
        page_number=rp.page_number,
        ledger=ledger,
        provider_factory=provider_factory,
        repo_root=repo_root,
    )
    if s2 is None or s2.get("verdict") != "new_paragraph":
        return None
    return {
        "left_page": lp.page_number,
        "left_block_id": lb.block_id,
        "right_page": rp.page_number,
        "right_block_id": rb.block_id,
        "prev_line_short": bool(s2.get("prev_line_short")),
        "first_line_indented": bool(s2.get("first_line_indented")),
    }


def verify_cross_page_paragraph_seams(
    *,
    run_dir: str | Path,
    source_pdf: str | Path | None = None,
    protected_pages: set[int] | None = None,
    stage1_model: str = DEFAULT_SEAM_STAGE1_MODEL,
    stage2_model: str = DEFAULT_SEAM_STAGE2_MODEL,
    max_concurrency: int = 4,
    ledger: CostLedger | None = None,
    provider_factory: Callable[[str], Any] | None = None,
    repo_root: str | Path | None = None,
) -> dict[str, Any]:
    """Verify cross-page terminal-punctuation prose seams via Stage-1 Flash + Stage-2 Hydrogen confirmation."""
    rdir = Path(run_dir)
    eff_factory = provider_factory or build_provider
    pdf_p = Path(source_pdf) if source_pdf is not None else None
    raw_pages = load_pages_from_run_dir(rdir)
    cands = find_terminal_prose_seam_candidates(raw_pages, protected_pages=protected_pages)
    strip_dir = rdir / "ir" / "_seam_strips"

    confirmed: list[dict[str, Any]] = []
    if cands:
        with ThreadPoolExecutor(max_workers=max(1, max_concurrency)) as pool:
            futs = [
                pool.submit(
                    _adjudicate_seam_candidate,
                    cand,
                    run_dir=rdir,
                    source_pdf=pdf_p,
                    strip_dir=strip_dir,
                    stage1_model=stage1_model,
                    stage2_model=stage2_model,
                    ledger=ledger,
                    provider_factory=eff_factory,
                    repo_root=repo_root,
                )
                for cand in cands
            ]
            for fut in as_completed(futs):
                try:
                    hit = fut.result()
                except CostCeilingExceeded:
                    continue
                if hit is not None:
                    confirmed.append(hit)

    confirmed.sort(key=lambda item: (int(item["left_page"]), int(item["right_page"])))
    payload = {
        "version": "seam-breaks-v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "stage1_model": stage1_model,
        "stage2_model": stage2_model,
        "candidates_checked": len(cands),
        "breaks_confirmed": len(confirmed),
        "breaks": confirmed,
    }
    atomic_write_json(rdir / "ir" / SEAM_BREAKS_FILENAME, payload)
    return payload
