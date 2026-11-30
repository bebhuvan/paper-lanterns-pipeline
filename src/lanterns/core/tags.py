"""Deterministic parser and safe HTML/XML helpers for constrained inline tags.

Allowed inline tags: `<i>`, `<b>`, `<sc>`, `<fnref>`, `<sup>`, `<sub>`, `<unclear>`
(synonyms `<em>` -> `i` and `<strong>` -> `b` are canonicalized on parse).
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

from lanterns.core.models import FURNITURE_BLOCK_TYPES, StyleSpan
from lanterns.core.unicode_norm import normalize_diplomatic_text

TagLiteral = Literal["i", "b", "sc", "fnref", "sup", "sub", "unclear"]

RAW_TAG_MAP: dict[str, TagLiteral] = {
    "i": "i",
    "em": "i",
    "b": "b",
    "strong": "b",
    "sc": "sc",
    "fnref": "fnref",
    "sup": "sup",
    "sub": "sub",
    "unclear": "unclear",
}

_TAG_RANK: dict[str, int] = {
    "b": 1,
    "i": 2,
    "sc": 3,
    "fnref": 4,
    "sup": 5,
    "sub": 6,
    "unclear": 7,
}

_TAG_TOKEN_RE = re.compile(r"<(/?)(i|em|b|strong|sc|fnref|sup|sub|unclear)\s*>", re.IGNORECASE)
_ANY_ANGLE_TAG_RE = re.compile(r"</?([A-Za-z][A-Za-z0-9_-]*)(?:\s[^>]*)?>")
_HTML_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_SMALL_CAPS_SPAN_RE = re.compile(r"<span\b[^>]*(?:small[-_ ]?caps|\bsc\b)[^>]*>([\s\S]*?)</span>", re.IGNORECASE)
_BARE_SPAN_TAG_RE = re.compile(r"</?span(?:\s[^>]*)?>", re.IGNORECASE)
SYMBOL_NOTE_LABELS = frozenset({"*", "**", "†", "‡", "§", "‖", "||", "¶"})
_LEADING_NOTE_SUP_RE = re.compile(r"^\s*<(?:sup|fnref)>\s*([^<]+?)\s*</(?:sup|fnref)>\s*")
_STAR_GLYPH_TRANSLATE = str.maketrans("★✱✳﹡＊☆⁎∗", "********")
_NUMERIC_FNREF_RE = re.compile(r"<fnref>\s*\d+\s*</fnref>", re.IGNORECASE)
_EXPLICIT_FNREF_RE = re.compile(r"<fnref>\s*(?:\d+|[a-z]{1,2})\s*</fnref>")
_HTML_ENTITY_SAFE_RE = re.compile(
    r"&(?!(?:lt|gt|#0*60|#0*62|#x0*3[ce]);)(?:[A-Za-z][A-Za-z0-9]{1,31}|#\d{1,7}|#x[0-9A-Fa-f]{1,6});",
    re.IGNORECASE,
)


def has_unescapable_html_entity(text: str) -> bool:
    """Return True when `text` contains HTML character entities other than `<`/`>` escapes."""
    return bool(text and "&" in text and _HTML_ENTITY_SAFE_RE.search(text))


def _unescape_html_entities_safe(text: str) -> str:
    if not text or "&" not in text:
        return text
    out = text
    for _ in range(2):
        nxt = _HTML_ENTITY_SAFE_RE.sub(
            lambda m: m.group(0)
            if (ch := html.unescape(m.group(0))) in {"<", ">"}
            else ch.replace("\u00a0", " "),
            out,
        )
        if nxt == out:
            break
        out = nxt
    return out


def escape_html(text: str, *, quote: bool = True) -> str:
    """Safely escape text for HTML5/XHTML output."""
    return html.escape(text or "", quote=quote)


def escape_xml(text: str, *, quote: bool = True) -> str:
    """Safely escape text for strict XML/TEI P5 output."""
    escaped = html.escape(text or "", quote=quote)
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", escaped)


def validate_constrained_tags(raw_text: str) -> list[str]:
    """Return any disallowed XML/HTML tag names present in `raw_text`."""
    bad: list[str] = []
    for match in _ANY_ANGLE_TAG_RE.finditer(raw_text or ""):
        name = match.group(1).lower()
        if name not in RAW_TAG_MAP and name != "br":
            bad.append(name)
    return sorted(set(bad))


def _preprocess_tag_synonyms(raw_text: str) -> str:
    source = normalize_diplomatic_text(_unescape_html_entities_safe(raw_text or ""))
    if "<" not in source:
        return source
    source = _HTML_BR_RE.sub("\n", source)
    source = _SMALL_CAPS_SPAN_RE.sub(r"<sc>\1</sc>", source)
    return _BARE_SPAN_TAG_RE.sub("", source)


def parse_tagged_text(raw_text: str) -> tuple[str, str, list[StyleSpan]]:
    """Parse constrained inline tags into `(canonical_tagged_text, plain_text, spans)`."""
    source = _preprocess_tag_synonyms(raw_text)
    plain_parts: list[str] = []
    open_stack: list[tuple[TagLiteral, int]] = []
    raw_spans: list[StyleSpan] = []

    cursor = 0
    plain_len = 0
    for match in _TAG_TOKEN_RE.finditer(source):
        literal = source[cursor : match.start()]
        if literal:
            plain_parts.append(literal)
            plain_len += len(literal)
        is_closing = bool(match.group(1))
        tag = RAW_TAG_MAP[match.group(2).lower()]
        if not is_closing:
            open_stack.append((tag, plain_len))
        else:
            for idx in range(len(open_stack) - 1, -1, -1):
                if open_stack[idx][0] == tag:
                    _, start_pos = open_stack.pop(idx)
                    if plain_len > start_pos:
                        raw_spans.append(StyleSpan(tag=tag, start=start_pos, end=plain_len))
                    break
        cursor = match.end()

    tail = source[cursor:]
    if tail:
        plain_parts.append(tail)
        plain_len += len(tail)

    plain_text = "".join(plain_parts)
    while open_stack:
        tag, start_pos = open_stack.pop()
        if plain_len > start_pos:
            raw_spans.append(StyleSpan(tag=tag, start=start_pos, end=plain_len))

    deduped = {(s.tag, s.start, s.end): s for s in raw_spans}
    ordered = sorted(
        deduped.values(),
        key=lambda s: (s.start, -(s.end - s.start), _TAG_RANK.get(s.tag, 99)),
    )
    non_crossing = _filter_non_crossing_spans(ordered, len(plain_text))
    canonical_tagged = serialize_tagged_text(plain_text, non_crossing)
    return canonical_tagged, plain_text, non_crossing


def parse_inline_tags(raw_text: str) -> tuple[str, list[StyleSpan]]:
    """Parse constrained inline tags into `(plain_text, list[StyleSpan])`."""
    _, plain_text, spans = parse_tagged_text(raw_text)
    return plain_text, spans


def _coerce_span_tuple(item: StyleSpan | dict[str, Any], text_len: int) -> tuple[TagLiteral, int, int] | None:
    if isinstance(item, StyleSpan):
        raw_tag, start, end = item.tag, item.start, item.end
    else:
        raw_tag = str(item.get("tag") or "")
        start = int(item.get("start") or 0)
        end = int(item.get("end") or 0)
    tag = RAW_TAG_MAP.get(raw_tag.lower())
    if tag is None:
        return None
    clamped_start = max(0, min(text_len, start))
    clamped_end = max(0, min(text_len, end))
    if clamped_end <= clamped_start:
        return None
    return tag, clamped_start, clamped_end


def _filter_non_crossing_spans(spans: list[StyleSpan], text_len: int) -> list[StyleSpan]:
    accepted: list[StyleSpan] = []
    seen: set[tuple[str, int, int]] = set()
    work: list[StyleSpan | dict[str, Any]] = list(reversed(spans))
    while work:
        item = work.pop()
        coerced = _coerce_span_tuple(item, text_len)
        if coerced is None:
            continue
        tag, start, end = coerced
        if (tag, start, end) in seen:
            continue
        splitter = next(
            (a for a in accepted if (start < a.start < end < a.end) or (a.start < start < a.end < end)),
            None,
        )
        if splitter is not None:
            cut = splitter.end if (splitter.start < start < splitter.end < end) else splitter.start
            work.append(StyleSpan(tag=tag, start=cut, end=end))
            work.append(StyleSpan(tag=tag, start=start, end=cut))
            continue
        seen.add((tag, start, end))
        accepted.append(StyleSpan(tag=tag, start=start, end=end))
    return accepted


def serialize_tagged_text(plain_text: str, spans: list[StyleSpan | dict[str, Any]]) -> str:
    """Reconstruct balanced canonical tagged text from `plain_text` and non-crossing spans."""
    text = normalize_diplomatic_text(plain_text)
    if not spans:
        return text
    coerced_spans: list[StyleSpan] = []
    for item in spans:
        tup = _coerce_span_tuple(item, len(text))
        if tup is not None:
            coerced_spans.append(StyleSpan(tag=tup[0], start=tup[1], end=tup[2]))
    valid = _filter_non_crossing_spans(
        sorted(coerced_spans, key=lambda s: (s.start, -(s.end - s.start), _TAG_RANK.get(s.tag, 99))),
        len(text),
    )
    opens: dict[int, list[tuple[int, int, str]]] = {}
    closes: dict[int, list[tuple[int, int, str]]] = {}
    for span in valid:
        rank = _TAG_RANK.get(span.tag, 99)
        opens.setdefault(span.start, []).append((-(span.end - span.start), rank, span.tag))
        closes.setdefault(span.end, []).append(((span.end - span.start), -rank, span.tag))

    out: list[str] = []
    for pos in range(len(text) + 1):
        if pos in closes:
            for _, _, tag in sorted(closes[pos]):
                out.append(f"</{tag}>")
        if pos in opens:
            for _, _, tag in sorted(opens[pos]):
                out.append(f"<{tag}>")
        if pos < len(text):
            out.append(text[pos])
    return "".join(out)


def _split_tagged_segments_balanced(tagged_text: str, sep: str, *, strip_segments: bool) -> list[str]:
    if sep not in tagged_text:
        return [parse_tagged_text(tagged_text.strip())[0].strip()] if strip_segments else [tagged_text]
    _, plain_text, spans = parse_tagged_text(tagged_text)
    out: list[str] = []
    pos = 0
    for raw_seg in plain_text.split(sep):
        seg_end = pos + len(raw_seg)
        if not raw_seg.strip():
            out.append("" if strip_segments else raw_seg)
        else:
            lead = len(raw_seg) - len(raw_seg.lstrip()) if strip_segments else 0
            seg_txt = raw_seg.strip() if strip_segments else raw_seg
            sub_start = pos + lead
            sub_end = sub_start + len(seg_txt)
            seg_spans = [
                StyleSpan(tag=s.tag, start=max(s.start, sub_start) - sub_start, end=min(s.end, sub_end) - sub_start)
                for s in spans
                if s.end > sub_start and s.start < sub_end
            ]
            out.append(serialize_tagged_text(seg_txt, seg_spans))
        pos = seg_end + len(sep)
    return out


def split_tagged_lines_balanced(tagged_text: str) -> list[str]:
    """Split `tagged_text` on `\\n`, closing and reopening active inline tags on each line."""
    return _split_tagged_segments_balanced(tagged_text, "\n", strip_segments=False)


def split_tagged_cells_balanced(tagged_text: str) -> list[str]:
    """Split pipe-delimited `tagged_text` on `|`, balancing and trimming inline tags per cell."""
    return _split_tagged_segments_balanced(tagged_text, "|", strip_segments=True)


_FRACTION_SLASHES = ("/", "\u2044", "\u2215")
_FRACTION_AFTER_TAGS = (*_FRACTION_SLASHES, "<sub>")


def is_fraction_superscript_context(before: str, after: str) -> bool:
    """Return True when a `<sup>` tag sits in a vulgar fraction or subscript pair."""
    return after.lstrip(" ").startswith(_FRACTION_AFTER_TAGS) or before.rstrip(" ").endswith("</sub>")


def is_non_callout_superscript_span(
    plain_text: str,
    span_start: int,
    span_end: int,
    cleaned: str,
    spans: list[StyleSpan] | None = None,
) -> bool:
    """Public check whether legacy `<sup>...</sup>` is a contraction, ordinal, exponent, or line-start line number."""
    return _is_non_callout_superscript(plain_text, span_start, span_end, cleaned, spans)


def _is_non_callout_superscript(
    plain_text: str,
    span_start: int,
    span_end: int,
    cleaned: str,
    spans: list[StyleSpan] | None = None,
) -> bool:
    """Return True when legacy `<sup>...</sup>` is a typographic contraction, ordinal, fraction, or exponent."""
    if not cleaned or len(cleaned) > 6 or " " in cleaned or cleaned == "0":
        return True
    if plain_text[span_end:].lstrip(" ").startswith(_FRACTION_SLASHES):
        return True
    if (span_start == 0 or plain_text[span_start - 1].isspace()) and plain_text[span_end : span_end + 1] == "[":
        return True
    if spans and cleaned.isdigit() and any(s.tag == "sub" and (s.end == span_start or s.start == span_end) for s in spans):
        return True
    alpha = cleaned.rstrip(".")
    if alpha.isalpha():
        return True
    return False


_SIDE_BY_SIDE_FN_SPLIT_RE = re.compile(
    r"(?:\s{2,}|\n|(?<!\b[A-Za-z]\.)(?<!\b[A-Za-z]{2}\.)(?<!\b[A-Za-z]{3}\.)(?<=[.!?])\s+)"
    r"\s*(?=<sup>\s*(?:\d+|[a-zA-Z]|[*†‡§‖¶]+)\s*</sup>)"
)
_PLAIN_NOTE_LEAD_SUP_RE = re.compile(r"^\s*<(?:sup|fnref)>\s*([^<]+?)\s*</(?:sup|fnref)>")


def split_side_by_side_footnote_tagged(tagged_text: str) -> list[tuple[str | None, str]]:
    """Split two-column consolidated footnote blocks (`<sup>3</sup> ...  <sup>4</sup> ...`) into segments."""
    parts = [p.strip() for p in _SIDE_BY_SIDE_FN_SPLIT_RE.split(tagged_text) if p and p.strip()]
    if len(parts) <= 1:
        return [(None, tagged_text)]
    out: list[tuple[str | None, str]] = []
    for part in parts:
        m_sup = _PLAIN_NOTE_LEAD_SUP_RE.match(part)
        lbl = m_sup.group(1).strip().strip("()[]").rstrip(".") if m_sup else None
        out.append((lbl or None, part))
    return out


def _callout_label_for_span(
    plain_text: str,
    span: StyleSpan,
    spans: list[StyleSpan],
    *,
    allow_legacy_sup: bool = True,
) -> str | None:
    if span.tag not in {"fnref", "sup"}:
        return None
    if span.tag == "sup" and not allow_legacy_sup:
        return None
    cleaned = plain_text[span.start : span.end].strip().strip("()[]")
    if not cleaned:
        return None
    if span.tag == "sup" and _is_non_callout_superscript(plain_text, span.start, span.end, cleaned, spans):
        return None
    return cleaned


def extract_inline_markers(tagged_text: str, *, allow_legacy_sup: bool = True) -> list[str]:
    """Extract inline `<fnref>` and (when `allow_legacy_sup` is True) eligible legacy `<sup>` callout labels."""
    _, plain_text, spans = parse_tagged_text(tagged_text)
    return [
        lbl
        for s in spans
        if (lbl := _callout_label_for_span(plain_text, s, spans, allow_legacy_sup=allow_legacy_sup)) is not None
    ]


def book_uses_numeric_fnref(pages: Sequence[Any]) -> bool:
    """Return True when non-furniture content blocks use explicit `<fnref>N</fnref>` tags."""
    return any(
        getattr(b, "type", None) not in FURNITURE_BLOCK_TYPES
        and getattr(b, "type", None) != "footnote"
        and bool(_NUMERIC_FNREF_RE.search(getattr(b, "tagged_text", "") or ""))
        for p in pages
        if not getattr(p, "failed_closed", False)
        for b in getattr(p, "blocks", ())
    )


def book_uses_explicit_fnref(pages: Sequence[Any]) -> bool:
    """Return True when non-furniture content blocks use explicit numeric or alphabetic `<fnref>` tags."""
    return any(
        getattr(b, "type", None) not in FURNITURE_BLOCK_TYPES
        and getattr(b, "type", None) != "footnote"
        and bool(_EXPLICIT_FNREF_RE.search(getattr(b, "tagged_text", "") or ""))
        for p in pages
        if not getattr(p, "failed_closed", False)
        for b in getattr(p, "blocks", ())
    )


def _block_tagged_sources(block: Any) -> list[str]:
    texts = [getattr(block, "tagged_text", "") or ""]
    for cell in getattr(block, "cells", None) or ():
        texts.append(getattr(cell, "text", "") or "")
    return texts


def page_fnref_labels(page: Any) -> set[str]:
    """Return normalized explicit `<fnref>` callout labels present on non-footnote blocks (incl. cells)."""
    labels: set[str] = set()
    for blk in getattr(page, "blocks", ()):
        if getattr(blk, "type", None) in FURNITURE_BLOCK_TYPES or getattr(blk, "type", None) == "footnote":
            continue
        for raw_txt in _block_tagged_sources(blk):
            for marker in extract_inline_markers(raw_txt, allow_legacy_sup=False):
                if norm := normalize_note_label(marker):
                    labels.add(norm)
    return labels


def _page_legacy_sup_only_labels(page: Any) -> set[str]:
    labels: set[str] = set()
    for blk in getattr(page, "blocks", ()):
        if getattr(blk, "type", None) in FURNITURE_BLOCK_TYPES or getattr(blk, "type", None) == "footnote":
            continue
        for raw_txt in _block_tagged_sources(blk):
            _, plain_text, spans = parse_tagged_text(raw_txt)
            for span in spans:
                if span.tag != "sup":
                    continue
                if lbl := _callout_label_for_span(plain_text, span, spans, allow_legacy_sup=True):
                    if norm := normalize_note_label(lbl):
                        labels.add(norm)
    return labels


def build_page_legacy_sup_map(
    pages: Sequence[Any],
    notes_by_page: Mapping[int, Sequence[Any]] | None = None,
) -> dict[int, bool]:
    """Return per-page `allow_legacy_sup`, preserving attested legacy `<sup>` pages inside mixed books."""
    if not book_uses_explicit_fnref(pages):
        return {getattr(p, "page_number", 0): True for p in pages}
    fnref_by_p = {
        getattr(p, "page_number", 0): page_fnref_labels(p)
        for p in pages
        if not getattr(p, "failed_closed", False)
    }
    out: dict[int, bool] = {}
    for p in pages:
        pnum = getattr(p, "page_number", 0)
        if getattr(p, "failed_closed", False) or book_uses_numeric_fnref([p]):
            out[pnum] = False
            continue
        blocks = getattr(p, "blocks", ())
        fn_labels = {
            lbl
            for b in blocks
            if getattr(b, "type", None) == "footnote" and getattr(b, "note_label", None)
            for lbl in split_note_label_markers(getattr(b, "note_label", None))
        } - fnref_by_p.get(pnum, set())
        if notes_by_page:
            for off in (-1, 0, 1):
                q = pnum + off
                fn_labels.update(
                    lbl
                    for fn in notes_by_page.get(q, ())
                    for lbl in split_note_label_markers(getattr(fn, "label", None))
                    if lbl and lbl not in fnref_by_p.get(q, set())
                )
        fn_labels.discard("")
        out[pnum] = bool(fn_labels & _page_legacy_sup_only_labels(p))
    return out


def strip_footnote_callouts_plain(tagged_text: str) -> str:
    """Return `plain_text` with inline `<fnref>` and legacy footnote callouts stripped cleanly."""
    _, plain_text, spans = parse_tagged_text(tagged_text)
    drop_ranges = [(s.start, s.end) for s in spans if _callout_label_for_span(plain_text, s, spans) is not None]
    if not drop_ranges:
        return plain_text
    out: list[str] = []
    cursor = 0
    for start, end in sorted(drop_ranges):
        if start > cursor:
            out.append(plain_text[cursor:start])
        if start > 0 and end < len(plain_text) and plain_text[start - 1].isalnum() and plain_text[end].isalnum():
            out.append(" ")
        cursor = max(cursor, end)
    if cursor < len(plain_text):
        out.append(plain_text[cursor:])
    return re.sub(r"[ \t]{2,}", " ", "".join(out)).strip()


def sanitize_plan_unit_label(raw_label: str | None, unit_blocks: Sequence[Any]) -> str | None:
    """Strip wire tags and header-attested callout markers glued into Pass-2 unit labels."""
    if not raw_label:
        return raw_label
    cleaned_raw = " ".join(strip_constrained_tags(raw_label).split()).strip()
    if not cleaned_raw or not unit_blocks:
        return cleaned_raw or raw_label
    hdr_blks: list[Any] = []
    for blk in unit_blocks:
        btype = getattr(blk, "type", None)
        if btype in {"letter_header", "heading"}:
            hdr_blks.append(blk)
            if len(hdr_blks) >= 2:
                break
        elif btype not in {"margin_note", "ornamental_break"}:
            break
    out = cleaned_raw
    for blk in hdr_blks:
        tagged = getattr(blk, "tagged_text", "") or ""
        if "<fnref>" not in tagged and "<sup>" not in tagged:
            continue
        _, plain_text, spans = parse_tagged_text(tagged)
        for sp in spans:
            if sp.tag not in {"fnref", "sup"}:
                continue
            marker = plain_text[sp.start : sp.end].strip()
            if not marker or (sp.tag == "sup" and _is_non_callout_superscript(plain_text, sp.start, sp.end, marker.strip("()[]"), spans)):
                continue
            pre_chunk = plain_text[: sp.start].strip()
            pre_tok = pre_chunk.rsplit(None, 1)[-1] if pre_chunk else ""
            post_tail = plain_text[sp.end : min(len(plain_text), sp.end + 2)].lstrip()
            post_ch = post_tail[:1] if post_tail and not post_tail[0].isalnum() else ""
            if pre_tok:
                pat = rf"(?<!\w)({re.escape(pre_tok)}){re.escape(marker)}({re.escape(post_ch)})(?=$|\s|[.,:;!?)\]])"
                nxt, count = re.subn(pat, r"\1\2", out, count=1)
                if count == 0 and post_ch:
                    nxt = re.sub(rf"(?<!\w)({re.escape(pre_tok)}){re.escape(marker)}(?=$|\s|[.,:;!?)\]])", r"\1", out, count=1)
                out = nxt
    return " ".join(out.split()).strip() or cleaned_raw


_GLUED_DIGITS_ALPHA_RE = re.compile(r"(?<=[A-Za-z\u00C0-\u024F][a-z\u00DF-\u00F6\u00F8-\u024F])\d{1,2}\b")
_GLUED_DIGITS_PUNCT_RE = re.compile(r"(?<=[A-Za-z\u00C0-\u024F][a-z\u00DF-\u00F6\u00F8-\u024F][,;!?)\]])\d{1,2}\b")
_GLUED_DIGITS_PERIOD_RE = re.compile(r"(?<=[A-Za-z\u00C0-\u024F][a-z\u00DF-\u00F6\u00F8-\u024F]{2}\.)\d{1,2}(?=\s|$|[)\],;!?])")
_GLUED_DIGITS_YEAR_RE = re.compile(r"(?<=\b(?:1[4-9]\d{2}|20\d{2})\.)[1-9]\d?(?=\s|$|[)\],;!?])")


_DATE_MONTH_DAY_YEAR_RE = re.compile(r"^[A-Z][a-z]{2,4}\.(?:[1-9]|[12]\d|3[01])(?:st|nd|rd|th)?,?\s+(?:1[4-9]\d{2}|20\d{2})\b")


def strip_glued_footnote_digits(text: str) -> str:
    """Strip untagged footnote callout digits glued to words, clause punct, or 4-digit years (preserving postal/formula codes and dates)."""
    if not text:
        return text
    out = _GLUED_DIGITS_ALPHA_RE.sub("", text)
    out = _GLUED_DIGITS_PUNCT_RE.sub("", out)

    def _repl_period(m: re.Match[str]) -> str:
        word_start = max(out.rfind(" ", 0, m.start()), out.rfind("\n", 0, m.start())) + 1
        snippet = out[word_start : m.end() + 12].lstrip("\"'([")
        if _DATE_MONTH_DAY_YEAR_RE.match(snippet):
            return m.group(0)
        return ""

    out = _GLUED_DIGITS_PERIOD_RE.sub(_repl_period, out)
    out = _GLUED_DIGITS_YEAR_RE.sub("", out)
    return re.sub(r"[ \t]{2,}", " ", out).strip()


_ENDNOTE_ROW_FOLIO_RE = re.compile(
    r"^\s*(?:(?:PAGE|<sc>\s*Page\s*</sc>)\s+)?(\d+|[ivxlcdm]+)\.?\s+(\d+|[A-Za-z])\.\s+([\s\S]+)$",
    re.IGNORECASE,
)
_ENDNOTE_ROW_PAREN_PAGE_RE = re.compile(
    r"^\s*(?:(\d+|[A-Za-z])\.\s+)?\(([^)\n]*?\bp\.\s*(\d+|[ivxlcdm]+))\)\s+([\s\S]+)$",
    re.IGNORECASE,
)
_SPACE_SEPARATED_NUM_LABELS_RE = re.compile(r"^\d{1,3}(?:\s+\d{1,3})+$")
_SUP_TAG_MASK_RE = re.compile(r"<(?:sup|fnref)>.*?</(?:sup|fnref)>", re.DOTALL | re.IGNORECASE)
_CIPHER_INITIAL_RE = re.compile(r"(?:^|[\s(\[\"“‘>])[A-Z]\.?$")


def promote_bare_symbol_in_tagged(
    tagged_text: str,
    sym: str,
    *,
    max_replacements: int = 0,
) -> tuple[str, bool]:
    """Promote bare footnote symbols (`Chiapé*`) to `<fnref>*</fnref>`, skipping cipher asterisks (`Mr. B*`, `***`)."""
    if not sym or sym not in tagged_text:
        return tagged_text, False
    esc = re.escape(sym)
    first_ch = re.escape(sym[0])
    pat = re.compile(
        rf"(?:[\w.,;:!?'\"“”‘’)\]]|</(?:i|b|sc|unclear)>)[ \t]?({esc})(?!{first_ch})(?![ \t]*{first_ch})(?!\w)"
    )
    masked = _SUP_TAG_MASK_RE.sub(lambda m: " " * len(m.group(0)), tagged_text)
    out: list[str] = []
    cursor = 0
    replaced = 0
    for match in pat.finditer(masked):
        if max_replacements > 0 and replaced >= max_replacements:
            break
        m_start, m_end = match.start(1), match.end(1)
        if sym == "*":
            prefix = tagged_text[: match.start(1)].rstrip(" \t")
            after = tagged_text[m_end:].lstrip(" \t")
            if _CIPHER_INITIAL_RE.search(prefix) or after.startswith(("—", "–")):
                continue
        out.append(tagged_text[cursor:m_start])
        out.append(f"<fnref>{sym}</fnref>")
        cursor = m_end
        replaced += 1
    if not replaced:
        return tagged_text, False
    out.append(tagged_text[cursor:])
    return "".join(out), True


def _lookup_prior_folio(folio_to_pnum: Mapping[str, int], folio_tok: str, current_page: int) -> int | None:
    mapped = folio_to_pnum.get(folio_tok) or folio_to_pnum.get(folio_tok.lower())
    return mapped if mapped is not None and mapped < current_page else None


def resolve_endnote_row_target(
    tagged_text: str,
    raw_note_label: str | None,
    folio_to_pnum: Mapping[str, int],
    current_page: int,
    target_page: int | None,
    target_folio: str | None,
) -> tuple[int | None, str | None, str, str]:
    """Resolve optional leading `<folio>[.] <label>. <text>` or `<label>. (...; p. <folio>) <text>` on endnotes."""
    norm_lbl = (raw_note_label or "").strip().strip("()[]").rstrip(".")
    text_in = tagged_text or ""
    if match := _ENDNOTE_ROW_FOLIO_RE.match(text_in):
        folio_tok, lbl_tok, rest_text = match.group(1), match.group(2), match.group(3).lstrip()
        mapped_page = _lookup_prior_folio(folio_to_pnum, folio_tok, current_page)
        if mapped_page is not None and (not norm_lbl or norm_lbl == lbl_tok):
            return mapped_page, folio_tok, lbl_tok, rest_text
    if pmatch := _ENDNOTE_ROW_PAREN_PAGE_RE.match(text_in):
        lbl_tok = pmatch.group(1) or norm_lbl
        paren_body, folio_tok, rest_text = pmatch.group(2), pmatch.group(3), pmatch.group(4).lstrip()
        mapped_page = _lookup_prior_folio(folio_to_pnum, folio_tok, current_page)
        if lbl_tok and mapped_page is not None and (not norm_lbl or norm_lbl == lbl_tok):
            return mapped_page, folio_tok, lbl_tok, f"({paren_body}) {rest_text}"
    return target_page, target_folio, norm_lbl, tagged_text


_EXPANDABLE_TYPO_SYMBOLS = SYMBOL_NOTE_LABELS | frozenset({"††"})
_NOTE_LABEL_RANGE_RE = re.compile(r"^(\d{1,3})\s*[-–—]\s*(\d{1,3})$")


def normalize_note_label(raw_label: str | None) -> str:
    """Normalize printed footnote marker for deterministic callout-to-note pairing."""
    if raw_label is None:
        return ""
    cleaned = str(raw_label).strip().strip("()[]$").translate(_STAR_GLYPH_TRANSLATE)
    if cleaned.endswith(".") and len(cleaned) > 1 and cleaned[:-1].isalnum():
        cleaned = cleaned[:-1]
    return cleaned.strip()


def split_note_label_markers(note_label: str | None) -> tuple[str, ...]:
    """Expand single, comma/space-consolidated, or bounded range `note_label` into bare markers."""
    if note_label is None:
        return ()
    raw = normalize_diplomatic_text(str(note_label)).strip()
    if not raw:
        return ()
    if "," in raw or _SPACE_SEPARATED_NUM_LABELS_RE.match(raw):
        parts = [normalize_note_label(p) for p in re.split(r"[\s,]+", raw) if normalize_note_label(p)]
        if len(parts) >= 2 and all(
            p in _EXPANDABLE_TYPO_SYMBOLS or (p.isascii() and p.isdigit() and len(p) <= 3) or (len(p) == 1 and p.isalpha())
            for p in parts
        ):
            return tuple(dict.fromkeys(parts))
    cleaned = raw.strip("()[]").rstrip(".")
    if m := _NOTE_LABEL_RANGE_RE.match(cleaned):
        lo, hi = int(m.group(1)), int(m.group(2))
        if 1 <= lo < hi <= 999 and (hi - lo) <= 5:
            return tuple(str(n) for n in range(lo, hi + 1))
    norm = normalize_note_label(cleaned)
    return (norm,) if norm else ()


def strip_redundant_leading_label(tagged_text: str, norm_label: str) -> str:
    """Strip a redundant leading superscript/symbol/parenthesized marker matching `norm_label`."""
    if not norm_label:
        return tagged_text
    match = _LEADING_NOTE_SUP_RE.match(tagged_text)
    if match and normalize_note_label(match.group(1)) == norm_label:
        rest = tagged_text[match.end() :].lstrip()
        return rest or tagged_text
    head_folded = tagged_text[: len(norm_label)].translate(_STAR_GLYPH_TRANSLATE)
    if norm_label in SYMBOL_NOTE_LABELS and head_folded == norm_label and tagged_text[len(norm_label) : len(norm_label) + 1].isspace():
        return tagged_text[len(norm_label) :].lstrip()
    bare_pat = rf"^\s*(?:\(\s*{re.escape(norm_label)}\s*\)|{re.escape(norm_label)}[.)]?)\s+"
    stripped = re.sub(bare_pat, "", tagged_text, count=1)
    return stripped if stripped.strip() else tagged_text


_INLINE_TOKEN_RE = re.compile(r"(</?(?:i|b|sc|fnref|sup|sub|unclear)>)")
_NCNAME_CLEAN_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def sanitize_xml_id(raw_id: str, prefix: str = "id") -> str:
    """Normalize an identifier into a valid XML/HTML NCName."""
    cleaned = _NCNAME_CLEAN_RE.sub("-", raw_id.strip()).strip("-.")
    if not cleaned:
        return prefix
    if not (cleaned[0].isalpha() or cleaned[0] == "_"):
        return f"{prefix}-{cleaned}"
    return cleaned


def fn_anchor_id(footnote_id: str) -> str:
    """Canonical DOM/XML target id (`#fn-...`) for a FootnoteItem."""
    raw = footnote_id.strip()
    return sanitize_xml_id(raw if raw.startswith("fn-") else f"fn-{raw}", "fn")


def alloc_fnref_id(footnote_id: str, ref_registry: dict[str, list[str]]) -> str:
    """Allocate a globally unique `#fnref-...` callout anchor id and record it."""
    target = fn_anchor_id(footnote_id)
    base = target[3:] if target.startswith("fn-") else target
    existing = ref_registry.setdefault(footnote_id, [])
    occ = len(existing) + 1
    ref_id = sanitize_xml_id(f"fnref-{base}" if occ == 1 else f"fnref-{base}-{occ}", "fnref")
    existing.append(ref_id)
    return ref_id


def tokenize_tagged_text(tagged_text: str) -> list[tuple[str, str]]:
    """Tokenize constrained inline tags with strict LIFO stack balancing."""
    tokens: list[tuple[str, str]] = []
    stack: list[str] = []
    for part in _INLINE_TOKEN_RE.split(tagged_text):
        if not part:
            continue
        if part.startswith("</") and part.endswith(">"):
            tag = part[2:-1]
            if tag in stack:
                idx = len(stack) - 1 - stack[::-1].index(tag)
                to_reopen = stack[idx + 1 :]
                for open_t in reversed(stack[idx:]):
                    tokens.append(("close", open_t))
                del stack[idx:]
                for reopen_t in to_reopen:
                    stack.append(reopen_t)
                    tokens.append(("open", reopen_t))
            else:
                tokens.append(("text", part))
        elif part.startswith("<") and part.endswith(">"):
            tag = part[1:-1]
            stack.append(tag)
            tokens.append(("open", tag))
        else:
            tokens.append(("text", part))
    while stack:
        tokens.append(("close", stack.pop()))
    return tokens


def strip_constrained_tags(tagged_text: str) -> str:
    """Return plain diplomatic text with constrained inline tags removed."""
    return "".join(val for kind, val in tokenize_tagged_text(tagged_text) if kind == "text")


def split_tagged_paragraphs_balanced(tagged_text: str) -> list[str]:
    """Split `tagged_text` on `\\n\\n`, keeping inline tags balanced inside every paragraph."""
    if "\n\n" not in tagged_text:
        return [tagged_text] if tagged_text.strip() else [tagged_text]
    _, plain_text, spans = parse_tagged_text(tagged_text)
    paragraphs: list[str] = []
    pos = 0
    for chunk in plain_text.split("\n\n"):
        chunk_end = pos + len(chunk)
        if chunk.strip():
            c_spans = [
                StyleSpan(tag=s.tag, start=max(s.start, pos) - pos, end=min(s.end, chunk_end) - pos)
                for s in spans
                if s.end > pos and s.start < chunk_end
            ]
            paragraphs.append(serialize_tagged_text(chunk, c_spans))
        pos = chunk_end + 2
    return paragraphs or [tagged_text]
