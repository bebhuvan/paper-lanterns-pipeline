"""Provider request/response contracts, bbox clamping, and deterministic MockProvider."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from enum import Enum
import re
from typing import Any, Callable

from lanterns.core.config import SchemaValidationError, validate_data


class ProviderErrorKind(str, Enum):
    AUTH = "auth"
    RATE_LIMITED = "rate_limited"
    TIMEOUT = "timeout"
    RECITATION = "recitation"
    SAFETY = "safety"
    MAX_TOKENS = "max_tokens"
    SCHEMA_INVALID = "schema_invalid"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    UNKNOWN = "unknown"


@dataclass
class ProviderRequest:
    prompt: str
    schema_name: str | None = None
    schema_dict: dict[str, Any] | None = None
    image_paths: list[str] = field(default_factory=list)
    dynamic_suffix: str | None = None
    settings: dict[str, Any] = field(default_factory=dict)


@dataclass
class BatchItemRequest:
    key: str
    request: ProviderRequest


@dataclass
class DecisionAnswer:
    question_id: str
    kind: str
    verdict: str
    score: float
    confidence: float
    probabilities: dict[str, float] = field(default_factory=dict)


@dataclass
class DecisionBatchResult:
    answers: dict[str, DecisionAnswer]
    provenance: dict[str, Any]


@dataclass
class ProviderSuccess:
    data: dict[str, Any]
    raw_response: dict[str, Any]
    provenance: dict[str, Any]


@dataclass
class ProviderError:
    kind: ProviderErrorKind
    message: str
    raw_response: dict[str, Any] | None = None
    provenance: dict[str, Any] | None = None


ProviderResult = ProviderSuccess | ProviderError


def _rescale_axis_bboxes(boxes: list[list[Any]], lo_i: int, hi_i: int) -> int:
    """Proportionally rescale overflowing coordinate axes into 0..1000 before edge clamping."""
    moved = 0
    vals = [(int(b[lo_i]), int(b[hi_i])) for b in boxes]
    axis_max = max((max(lo, hi) for lo, hi in vals), default=0)
    collapsed_hi = any(min(lo, hi) >= 1000 and max(lo, hi) > 1000 for lo, hi in vals)
    if axis_max > 1015 or (axis_max > 1000 and collapsed_hi):
        for box in boxes:
            lo_raw, hi_raw = max(0, int(box[lo_i])), max(0, int(box[hi_i]))
            lo_v, hi_v = min(lo_raw, hi_raw), max(lo_raw, hi_raw)
            new_lo = min(1000, max(0, round(lo_v * 1000 / axis_max)))
            new_hi = min(1000, max(0, round(hi_v * 1000 / axis_max)))
            if hi_v > lo_v and new_hi <= new_lo:
                new_lo, new_hi = (new_lo, new_lo + 1) if new_lo < 1000 else (999, 1000)
            for idx, target in ((lo_i, new_lo), (hi_i, new_hi)):
                if box[idx] != target:
                    box[idx] = target
                    moved += 1
        return moved
    for box in boxes:
        for idx in (lo_i, hi_i):
            val = int(box[idx])
            if not (0 <= val <= 1000):
                box[idx] = min(1000, max(0, val))
                moved += 1
    return moved


_ANOMALY_SKIP_TYPES = frozenset({"running_header", "folio", "scanner_residue", "noise", "imprint"})
_RARE_CIRCUMFLEX_CHARS = frozenset("ĉĝĥĵŝŵŷĈĜĤĴŜŴŶ")
_INLINE_WIRE_TAG_RE = re.compile(r"</?(?:i|em|b|strong|sc|fnref|sup|sub|unclear)>", re.IGNORECASE)
_LONG_S_TERM_SS_RE = re.compile(r"\w\u017f\u017f$")
_LONG_S_INIT_SS_RE = re.compile(r"^\u017f\u017f\w")
_TOKEN_STRIP_CHARS = ".,;:!?\"'“”‘’()[]—–-"


def _detect_long_s_cluster_corruption(joined: str, toks: list[str]) -> str | None:
    if "\u017f" not in joined:
        return None
    cleaned = [t.strip(_TOKEN_STRIP_CHARS) for t in toks]
    standalone_ss = sum(1 for t in cleaned if t == "\u017f\u017f")
    term_ss = sum(1 for t in cleaned if _LONG_S_TERM_SS_RE.search(t))
    init_ss = sum(1 for t in cleaned if _LONG_S_INIT_SS_RE.search(t))
    triple_s = sum(1 for t in cleaned if "\u017f\u017f\u017f" in t)
    if standalone_ss >= 1 or term_ss >= 2 or init_ss >= 1 or triple_s >= 1:
        return (
            f"catastrophic_script_anomaly:long_s_cluster_corruption("
            f"standalone={standalone_ss},term={term_ss},init={init_ss},triple={triple_s})"
        )
    return None


def _detect_extended_latin_burst(joined: str, toks: list[str]) -> str | None:
    ext_counts = Counter(
        ch
        for ch in joined
        if ch not in ("\u017f", "\u0152", "\u0153") and ((0x0100 <= ord(ch) <= 0x024F) or (0x1E00 <= ord(ch) <= 0x1EFF))
    )
    total_ext = sum(ext_counts.values())
    if total_ext < 8:
        return None
    for ch, cnt in ext_counts.items():
        if cnt < 8 or (cnt / total_ext) < 0.85:
            continue
        matching_toks = [t for t in toks if ch in t]
        stems = {re.sub(r"\W+", "", t).lower() for t in matching_toks}
        has_double = any(ch * 2 in t for t in matching_toks)
        if (has_double and len(stems) >= 4) or (ch in _RARE_CIRCUMFLEX_CHARS and len(stems) >= 5):
            return (
                f"catastrophic_script_anomaly:extended_latin_burst("
                f"U+{ord(ch):04X},{cnt}x,stems={len(stems)})"
            )
    return None


def detect_page_wire_corruption(data: Any) -> str | None:
    """Detect single-page catastrophic script/glyph substitution corruption without language word lists."""
    if not isinstance(data, dict):
        return None
    chunks: list[str] = []
    for blk in data.get("blocks") or []:
        if not isinstance(blk, dict) or blk.get("type") in _ANOMALY_SKIP_TYPES:
            continue
        raw = str(blk.get("plain_text") or blk.get("text") or "")
        if raw:
            chunks.append(_INLINE_WIRE_TAG_RE.sub("", raw))
    joined = "\n".join(chunks)
    if not joined:
        return None
    if joined.count("\ufffd") >= 2:
        return "catastrophic_script_anomaly:replacement_char_burst"
    if sum(1 for ch in joined if 0x1D400 <= ord(ch) <= 0x1D7FF) >= 5:
        return "catastrophic_script_anomaly:math_alphanum_burst"
    toks = joined.split()
    return _detect_long_s_cluster_corruption(joined, toks) or _detect_extended_latin_burst(joined, toks)


def clamp_wire_bboxes(data: Any) -> int:
    """Proportionally rescale overflowing axes or clamp edge block bounding box ints into 0..1000."""
    if not isinstance(data, dict):
        return 0
    boxes: list[list[Any]] = []
    moved = 0
    for block in data.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        box = block.get("bbox")
        if not isinstance(box, list):
            continue
        if len(box) == 4 and all(isinstance(v, int) and not isinstance(v, bool) for v in box):
            boxes.append(box)
        else:
            for idx, value in enumerate(box):
                if isinstance(value, int) and not isinstance(value, bool) and not (0 <= value <= 1000):
                    box[idx] = min(1000, max(0, value))
                    moved += 1
    if boxes:
        moved += _rescale_axis_bboxes(boxes, 0, 2)
        moved += _rescale_axis_bboxes(boxes, 1, 3)
    return moved


def _missing_table_row_content(data: dict[str, Any]) -> bool:
    for block in data.get("blocks") or []:
        if not isinstance(block, dict) or block.get("type") != "table_row":
            continue
        raw_cells = block.get("cells")
        has_cells = isinstance(raw_cells, list) and len(raw_cells) > 0
        has_text = bool(str(block.get("text") or "").strip())
        if not has_cells and not has_text:
            return True
    return False


def validate_wire_if_requested(
    request: ProviderRequest,
    data: dict[str, Any],
    *,
    raw_response: dict[str, Any],
    provenance: dict[str, Any],
) -> ProviderError | None:
    if request.schema_name == "page_extract_wire":
        clamped = clamp_wire_bboxes(data)
        if clamped:
            provenance["bbox_values_clamped"] = clamped
        data.setdefault("printed_folio", None)
        data.setdefault("warning_codes", [])
        data.setdefault("blocks", [])
    if request.schema_name:
        try:
            validate_data(request.schema_name, data)
        except SchemaValidationError as exc:
            return ProviderError(
                ProviderErrorKind.SCHEMA_INVALID,
                f"Schema validation failed: {exc}",
                raw_response=raw_response,
                provenance=provenance,
            )
    if request.schema_name == "page_extract_wire" and _missing_table_row_content(data):
        return ProviderError(
            ProviderErrorKind.SCHEMA_INVALID,
            "Schema validation failed: table_row block missing both cells and text",
            raw_response=raw_response,
            provenance=provenance,
        )
    return None


class MockProvider:
    """Deterministic spend-free provider for offline testing and pipeline dry runs."""

    name = "mock"
    pricing_family = "mock"
    harness = "mock"

    def __init__(
        self,
        model: str = "mock-v1",
        responder: Callable[[ProviderRequest], ProviderResult | dict[str, Any]] | None = None,
    ) -> None:
        self.model = model
        self._responder = responder

    def generate(self, request: ProviderRequest) -> ProviderResult:
        prov = {
            "provider": self.name,
            "model": self.model,
            "harness": self.harness,
            "input_tokens": 100,
            "cached_input_tokens": 0,
            "output_tokens": 50,
            "thoughts_tokens": 0,
            "cost_estimate_usd": 0.0,
        }
        if self._responder is not None:
            out = self._responder(request)
            if isinstance(out, (ProviderSuccess, ProviderError)):
                return out
            raw_mock = {"mock": True, "parsed": out}
            err = validate_wire_if_requested(request, out, raw_response=raw_mock, provenance=prov)
            if err is not None:
                return err
            return ProviderSuccess(data=out, raw_response=raw_mock, provenance=prov)

        default_payload: dict[str, Any] = {
            "printed_folio": "1",
            "page_orientation": "upright",
            "warning_codes": [],
            "blocks": [
                {
                    "type": "body",
                    "bbox": [100, 120, 900, 300],
                    "text": "Mock diplomatic transcription of historical correspondence.",
                }
            ],
        }
        return ProviderSuccess(data=default_payload, raw_response={"mock": True}, provenance=prov)
