"""ROLE: Score page extractions against hand-checked gold transcriptions (D33).
INPUTS: `benchmarks/epistolary_exam/manifest.json`, `benchmarks/epistolary_exam/gold/<page_id>.json`,
        and a directory of predictions named `<page_id>.json` (PageIR or Pass-1 wire JSON).
OUTPUTS: Character/word error rates, diplomatic-character survival, block-type accuracy, letter-start,
         footnote-callout and continuation agreement, per page and micro-averaged per split.
INVARIANT: Gold is never derived silently from a model: every file carries a verification status, and any
           score computed against gold that is not `human_verified` is reported as `provisional`.
"""

from __future__ import annotations

import difflib
import json
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from lanterns.core.atomic import atomic_write_json
from lanterns.core.hashes import sha256_file
from lanterns.core.models import FURNITURE_BLOCK_TYPES, BlockType, EpistolaryTransition
from lanterns.core.tags import normalize_note_label, strip_redundant_leading_label, tokenize_tagged_text

GOLD_SCHEMA_VERSION = "1.0.0"
VerificationStatus = Literal["draft", "model_checked", "human_verified"]

# A predicted block counts as "the same block" as a gold block when their texts are at least this similar.
# Below it the gold block is treated as missing (a merge, split or drop), which is itself a structure error.
_BLOCK_MATCH_MIN_RATIO = 0.6
# Exact Levenshtein on one unmatched region is quadratic; past this many cells we use the region's longer
# side, which is an upper bound and only reachable when a page is almost entirely wrong anyway.
_EXACT_REGION_MAX_CELLS = 4_000_000
# Dot leaders guide the eye across a table row; they are layout, not text (prose ellipses are kept).
_TABLE_DOT_LEADER_RE = re.compile(r"(?:\s*\.){2,}\s+(?=\S)")
_FNREF_RE = re.compile(r"<fnref>(.*?)</fnref>", re.DOTALL)
_WS_RE = re.compile(r"\s+")
# Period printers set a thin space before these marks; it is typesetting, not text, so it never counts.
_SPACE_BEFORE_MARK_RE = re.compile(r" (?=[,;:!?।॥])")
# The same holds for spaces set just inside curly quotes. Removing them on both sides can only hide a
# missing space (e.g. before an elided ’tis), never invent an error.
_SPACE_INSIDE_QUOTES_RE = re.compile(r"(?<=[“‘]) | (?=[”’])")


class GoldScoringError(ValueError):
    """Raised when gold files or the manifest are malformed; gold must never be silently skipped."""


class GoldVerification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: VerificationStatus
    drafted_from: str
    checked_by: list[str] = Field(default_factory=list)
    checked_on: str | None = None
    notes: str = ""


class GoldBlock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: BlockType
    text: str
    epistolary_transition: EpistolaryTransition = "none"
    note_label: str | None = None


class GoldPage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = GOLD_SCHEMA_VERSION
    page_id: str
    verification: GoldVerification
    printed_folio: str | None = None
    continues_from_prev: bool
    continues_to_next: bool
    blocks: list[GoldBlock]


def anchored_edit_distance(gold: Sequence[Any], cand: Sequence[Any]) -> int:
    """Levenshtein distance, computed exactly inside each region that difflib could not match."""
    sm = difflib.SequenceMatcher(None, gold, cand, autojunk=False)
    total = 0
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if tag != "replace":
            total += max(i2 - i1, j2 - j1)
            continue
        total += _region_distance(gold[i1:i2], cand[j1:j2])
    return total


def _region_distance(a: Sequence[Any], b: Sequence[Any]) -> int:
    if len(a) * len(b) > _EXACT_REGION_MAX_CELLS:
        return max(len(a), len(b))
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, start=1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return prev[-1]


def _is_diplomatic_char(ch: str) -> bool:
    """Non-ASCII letters and combining marks: long-s, ligatures, diacritics, and non-Latin scripts."""
    return ord(ch) > 127 and unicodedata.category(ch)[0] in {"L", "M"}


def _plain(tagged_text: str) -> str:
    """Tags removed. Small-capital text is upper-cased: which letters are full vs small capitals is a
    typesetting distinction models and editors record inconsistently, so it never counts as a text error."""
    out: list[str] = []
    sc_depth = 0
    for kind, val in tokenize_tagged_text(tagged_text):
        if val == "sc" and kind in {"open", "close"}:
            sc_depth += 1 if kind == "open" else -1
        elif kind == "text":
            out.append(val.upper() if sc_depth > 0 else val)
    return "".join(out)


def _normalize(text: str) -> str:
    collapsed = _WS_RE.sub(" ", unicodedata.normalize("NFC", text)).strip()
    return _SPACE_INSIDE_QUOTES_RE.sub("", _SPACE_BEFORE_MARK_RE.sub("", collapsed))


def _block_raw_text(block: dict[str, Any]) -> str:
    text = block.get("tagged_text")
    if text is None:
        text = block.get("text") or ""
    if not text.strip() and block.get("cells"):
        text = " ".join(str(c.get("text") or "") for c in block["cells"])
    if block.get("type") == "table_row":
        text = _TABLE_DOT_LEADER_RE.sub(" ", str(text))
    if block.get("type") == "footnote":
        # Whether a note repeats its own printed marker is a recording convention; the marker lives in note_label.
        text = strip_redundant_leading_label(str(text), normalize_note_label(block.get("note_label")))
    return str(text)


def _prediction_blocks(prediction: dict[str, Any]) -> list[dict[str, Any]]:
    blocks = list(prediction.get("blocks") or [])
    if all("reading_order" in b for b in blocks):
        blocks.sort(key=lambda b: b["reading_order"])
    return blocks


def _content(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [b for b in blocks if b.get("type") not in FURNITURE_BLOCK_TYPES]


def _reading_text(blocks: list[dict[str, Any]]) -> str:
    return _normalize(" ".join(_plain(_block_raw_text(b)) for b in blocks))


def _diplomatic_survival(gold_text: str, cand_text: str) -> tuple[int, int]:
    total = sum(1 for ch in gold_text if _is_diplomatic_char(ch))
    kept = 0
    sm = difflib.SequenceMatcher(None, gold_text, cand_text, autojunk=False)
    for tag, i1, i2, _j1, _j2 in sm.get_opcodes():
        if tag == "equal":
            kept += sum(1 for ch in gold_text[i1:i2] if _is_diplomatic_char(ch))
    return kept, total


def _match_blocks(gold_blocks: list[dict[str, Any]], pred_blocks: list[dict[str, Any]]) -> list[dict[str, Any] | None]:
    pred_texts = [_normalize(_plain(_block_raw_text(p))) for p in pred_blocks]
    matches: list[dict[str, Any] | None] = []
    for g in gold_blocks:
        g_text = _normalize(_plain(_block_raw_text(g)))
        best, best_ratio = None, 0.0
        for p, p_text in zip(pred_blocks, pred_texts, strict=True):
            ratio = difflib.SequenceMatcher(None, g_text, p_text, autojunk=False).ratio()
            if ratio > best_ratio:
                best, best_ratio = p, ratio
        matches.append(best if best_ratio >= _BLOCK_MATCH_MIN_RATIO else None)
    return matches


def _structure_scores(gold_blocks: list[dict[str, Any]], pred_blocks: list[dict[str, Any]]) -> dict[str, Any]:
    matches = _match_blocks(gold_blocks, pred_blocks)
    correct = 0
    confusions: list[dict[str, str]] = []
    starts_matched = 0
    for g, p in zip(gold_blocks, matches, strict=True):
        p_type = p.get("type") if p is not None else "missing"
        if p_type == g["type"]:
            correct += 1
        else:
            text = _normalize(_plain(_block_raw_text(g)))
            confusions.append({"gold": g["type"], "predicted": str(p_type), "text_prefix": text[:60]})
        if g.get("epistolary_transition") == "starts_new_letter" and p is not None:
            starts_matched += p.get("epistolary_transition") == "starts_new_letter"
    return {
        "block_type_accuracy": round(correct / len(gold_blocks), 4) if gold_blocks else 1.0,
        "type_confusions": confusions,
        "letter_starts": {
            "gold": sum(g.get("epistolary_transition") == "starts_new_letter" for g in gold_blocks),
            "predicted": sum(p.get("epistolary_transition") == "starts_new_letter" for p in pred_blocks),
            "matched": starts_matched,
        },
    }


def _fnref_labels(blocks: list[dict[str, Any]]) -> Counter[str]:
    return Counter(normalize_note_label(m) for b in blocks for m in _FNREF_RE.findall(_block_raw_text(b)))


def _predicted_continuations(content: list[dict[str, Any]]) -> tuple[bool, bool]:
    prose = [b for b in content if b.get("type") != "footnote"]
    first = bool(content[0].get("continues_from_prev")) if content else False
    last = bool(prose[-1].get("continues_to_next")) if prose else False
    return first, last


def score_gold_page(gold: GoldPage, prediction: dict[str, Any]) -> dict[str, Any]:
    """Score one prediction (PageIR or wire dict) against one gold page."""
    gold_blocks = _content([b.model_dump() for b in gold.blocks])
    pred_blocks = _content(_prediction_blocks(prediction))
    gold_text, cand_text = _reading_text(gold_blocks), _reading_text(pred_blocks)
    char_errors = anchored_edit_distance(gold_text, cand_text)
    gold_words, cand_words = gold_text.split(), cand_text.split()
    word_errors = anchored_edit_distance(gold_words, cand_words)
    kept, total = _diplomatic_survival(gold_text, cand_text)
    gold_fn, pred_fn = _fnref_labels(gold_blocks), _fnref_labels(pred_blocks)
    from_prev, to_next = _predicted_continuations(pred_blocks)
    return {
        "page_id": gold.page_id,
        "verification_status": gold.verification.status,
        "gold_chars": len(gold_text),
        "char_errors": char_errors,
        "cer": round(char_errors / max(1, len(gold_text)), 6),
        "gold_words": len(gold_words),
        "word_errors": word_errors,
        "wer": round(word_errors / max(1, len(gold_words)), 6),
        "diplomatic_chars_total": total,
        "diplomatic_chars_kept": kept,
        "diplomatic_char_recall": round(kept / total, 4) if total else 1.0,
        **_structure_scores(gold_blocks, pred_blocks),
        "fnref": {
            "gold": sum(gold_fn.values()),
            "predicted": sum(pred_fn.values()),
            "matched": sum((gold_fn & pred_fn).values()),
        },
        "continues_from_prev_ok": from_prev == gold.continues_from_prev,
        "continues_to_next_ok": to_next == gold.continues_to_next,
    }


def manifest_entries(exam_dir: Path) -> dict[str, dict[str, Any]]:
    """Exam pages (with structural expectations) plus gold-only pages, keyed by page id."""
    manifest_path = exam_dir / "manifest.json"
    if not manifest_path.is_file():
        raise GoldScoringError(f"missing exam manifest: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    cases = (manifest.get("cases") or manifest.get("pages") or []) + (manifest.get("gold_pages") or [])
    return {str(c.get("page_id") or c.get("exam_id") or c.get("case_id")): c for c in cases}


def _manifest_splits(exam_dir: Path) -> dict[str, str]:
    return {pid: str(c.get("split")) for pid, c in manifest_entries(exam_dir).items()}


def _check_scan_hash(exam_dir: Path, entry: dict[str, Any], page_id: str) -> None:
    """The gold text is only meaningful for the exact scan it was checked against."""
    if not entry.get("page_image") or not entry.get("page_sha256"):
        return
    scan = exam_dir / str(entry["page_image"])
    if not scan.is_file():
        raise GoldScoringError(f"{page_id}: scan {scan} is missing")
    if sha256_file(scan) != entry["page_sha256"]:
        raise GoldScoringError(f"{page_id}: scan {scan} does not match its manifest sha256")


def load_gold_pages(exam_dir: Path) -> dict[str, GoldPage]:
    """Load and check every gold file; any malformed or unlisted file stops the run."""
    entries = manifest_entries(exam_dir)
    pages: dict[str, GoldPage] = {}
    for path in sorted((exam_dir / "gold").glob("*.json")):
        try:
            page = GoldPage.model_validate_json(path.read_text(encoding="utf-8"))
        except ValidationError as exc:
            raise GoldScoringError(f"{path}: invalid gold file: {exc}") from exc
        if page.page_id != path.stem:
            raise GoldScoringError(f"{path}: page_id {page.page_id!r} does not match filename")
        if page.page_id not in entries:
            raise GoldScoringError(f"{path}: page_id {page.page_id!r} is not listed in manifest.json")
        _check_scan_hash(exam_dir, entries[page.page_id], page.page_id)
        if any(b.text != unicodedata.normalize("NFC", b.text) for b in page.blocks):
            raise GoldScoringError(f"{path}: gold text must be NFC-normalized")
        pages[page.page_id] = page
    return pages


def _aggregate(rows: list[dict[str, Any]]) -> dict[str, Any]:
    chars = sum(r["gold_chars"] for r in rows)
    words = sum(r["gold_words"] for r in rows)
    dip_total = sum(r["diplomatic_chars_total"] for r in rows)
    return {
        "pages": len(rows),
        "cer": round(sum(r["char_errors"] for r in rows) / chars, 6) if chars else None,
        "wer": round(sum(r["word_errors"] for r in rows) / words, 6) if words else None,
        "diplomatic_char_recall": round(sum(r["diplomatic_chars_kept"] for r in rows) / dip_total, 4) if dip_total else None,
        "mean_block_type_accuracy": round(sum(r["block_type_accuracy"] for r in rows) / len(rows), 4) if rows else None,
        "letter_starts_exact": sum(r["letter_starts"]["gold"] == r["letter_starts"]["matched"] == r["letter_starts"]["predicted"] for r in rows),
        "fnref_exact": sum(r["fnref"]["gold"] == r["fnref"]["matched"] == r["fnref"]["predicted"] for r in rows),
        "continuations_ok": sum(r["continues_from_prev_ok"] and r["continues_to_next_ok"] for r in rows),
    }


def score_gold_set(exam_dir: Path, predictions_dir: Path) -> dict[str, Any]:
    """Score every gold page that has a prediction; report missing predictions rather than skipping them."""
    splits = _manifest_splits(exam_dir)
    gold_pages = load_gold_pages(exam_dir)
    rows: list[dict[str, Any]] = []
    missing: list[str] = []
    for page_id, gold in gold_pages.items():
        pred_path = predictions_dir / f"{page_id}.json"
        if not pred_path.is_file():
            missing.append(page_id)
            continue
        rows.append(score_gold_page(gold, json.loads(pred_path.read_text(encoding="utf-8"))))
    statuses = Counter(g.verification.status for g in gold_pages.values())
    return {
        "gold_pages": len(gold_pages),
        "pages_scored": len(rows),
        "missing_predictions": missing,
        "verification_counts": dict(sorted(statuses.items())),
        "provisional": any(s != "human_verified" for s in statuses),
        "overall": _aggregate(rows),
        "splits": {
            split: _aggregate([r for r in rows if splits[r["page_id"]] == split]) for split in ("tuning", "held_out")
        },
        "pages": rows,
    }


def draft_gold_from_prediction(page_id: str, prediction: dict[str, Any], *, drafted_from: str) -> GoldPage:
    """Start a gold file from a model's output. It stays `draft` until someone checks it against the scan."""
    blocks = _prediction_blocks(prediction)
    content = _content(blocks)
    from_prev, to_next = _predicted_continuations(content)
    return GoldPage(
        page_id=page_id,
        verification=GoldVerification(status="draft", drafted_from=drafted_from),
        printed_folio=prediction.get("printed_folio"),
        continues_from_prev=from_prev,
        continues_to_next=to_next,
        blocks=[
            GoldBlock(
                type=b["type"],
                text=unicodedata.normalize("NFC", _block_raw_text(b)),
                epistolary_transition=b.get("epistolary_transition") or "none",
                note_label=b.get("note_label"),
            )
            for b in blocks
        ],
    )


REVIEW_SCHEMA = "gold-review-v1"


def gold_file_sha256(exam_dir: Path, page_id: str) -> str:
    """Fingerprint of a gold file as stored, so a review can tell whether the file moved underneath it."""
    return sha256_file(exam_dir / "gold" / f"{page_id}.json")


def _reviewed_page(
    current: GoldPage, item: dict[str, Any], reviewer: str, today: str
) -> tuple[GoldPage, dict[str, Any]]:
    """Merge one page of a human review into its gold page (pure: no files touched)."""
    try:
        edited = GoldPage.model_validate({**item["page"], "page_id": current.page_id, "verification": current.verification.model_dump()})
    except (KeyError, ValidationError) as exc:
        raise GoldScoringError(f"{current.page_id}: invalid reviewed page: {exc}") from exc
    blocks = [b.model_copy(update={"text": unicodedata.normalize("NFC", b.text)}) for b in edited.blocks]
    old = [b.model_dump_json() for b in current.blocks]
    new = [b.model_dump_json() for b in blocks]
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    changed = sum(max(i2 - i1, j2 - j1) for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal")
    verified = bool(item.get("verified"))
    note = f"Human review by {reviewer} on {today}: {changed} block(s) changed"
    note += "; verified against the scan." if verified else "; not yet verified."
    if str(item.get("comment") or "").strip():
        note += f" Comment: {str(item['comment']).strip()}"
    v = current.verification
    verification = v.model_copy(
        update={
            "status": "human_verified" if verified else v.status,
            "checked_by": [*v.checked_by, reviewer] if verified and reviewer not in v.checked_by else list(v.checked_by),
            "checked_on": today if verified else v.checked_on,
            "notes": f"{v.notes}\n{note}".strip(),
        }
    )
    page = edited.model_copy(update={"blocks": blocks, "verification": verification})
    return page, {"page_id": current.page_id, "verified": verified, "blocks_changed": changed}


def prepare_gold_review(
    exam_dir: Path, review: dict[str, Any], *, reviewer: str, today: str
) -> tuple[list[GoldPage], list[dict[str, Any]]]:
    """Check a whole review before anything is written; one bad page rejects the review."""
    reviewer = reviewer.strip()
    if not reviewer:
        raise GoldScoringError("a reviewer name is required")
    if review.get("schema") != REVIEW_SCHEMA:
        raise GoldScoringError(f"not a gold review file (expected schema {REVIEW_SCHEMA!r})")
    gold = load_gold_pages(exam_dir)
    pages: list[GoldPage] = []
    summary: list[dict[str, Any]] = []
    for item in review.get("pages") or []:
        page_id = str(item.get("page_id"))
        if page_id not in gold:
            raise GoldScoringError(f"{page_id}: no such gold page")
        if item.get("base_sha256") != gold_file_sha256(exam_dir, page_id):
            raise GoldScoringError(f"{page_id}: gold file changed since this review started; rebuild the review page")
        page, line = _reviewed_page(gold[page_id], item, reviewer, today)
        pages.append(page)
        summary.append(line)
    return pages, summary


def apply_gold_review(exam_dir: Path, review: dict[str, Any], *, reviewer: str, today: str) -> list[dict[str, Any]]:
    """Write a checked human review into the gold files."""
    pages, summary = prepare_gold_review(exam_dir, review, reviewer=reviewer, today=today)
    for page in pages:
        atomic_write_json(exam_dir / "gold" / f"{page.page_id}.json", page.model_dump(mode="json"))
    return summary
