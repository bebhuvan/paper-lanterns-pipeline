"""Short display strings derived from transcribed text: website headlines, descriptions and page titles.

ROLE: Pure helpers that cut printed text at punctuation or word boundaries; they never rewrite the words.
INPUTS: Plain diplomatic text and correspondent/date strings.
OUTPUTS: Strings for headlines (opening words), meta descriptions and HTML <title>s.
INVARIANT: Routing is on punctuation and length only; no natural-language word lists.
"""

from __future__ import annotations

import datetime
import re

_YEAR_RE = re.compile(r"^\d{4}$")
_YEAR_MONTH_RE = re.compile(r"^(\d{4})-(\d{2})$")
_YEAR_MONTH_DAY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def is_valid_calendar_date_iso(val: str) -> bool:
    """Return True if `val` is a valid calendar ISO partial/full date (`YYYY`, `YYYY-MM`, or `YYYY-MM-DD`)."""
    s = val.strip()
    if _YEAR_RE.fullmatch(s):
        return 1 <= int(s) <= 9999
    if m_ym := _YEAR_MONTH_RE.fullmatch(s):
        return 1 <= int(m_ym.group(1)) <= 9999 and 1 <= int(m_ym.group(2)) <= 12
    m_ymd = _YEAR_MONTH_DAY_RE.fullmatch(s)
    if not m_ymd:
        return False
    try:
        datetime.date(int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3)))
    except ValueError:
        return False
    return True

ELLIPSIS = "…"
# A sentence ends at . ! or ? followed by whitespace and a Unicode uppercase capital (after optional quote/bracket).
_SENTENCE_END_RE = re.compile(r"[.!?](?=\s+[\"“‘(\[]*\S)")
_CLAUSE_BREAK_RE = re.compile(r"\s*(?:[,;:]|—|–|\s-\s)\s*")
_SPACE_RE = re.compile(r"\s+")
_HEADING_LABEL_LINE_RE = re.compile(r"^(?:[^\W\d_]+\.?\s+)?[(\[]?(?:\d{1,4}[a-z]?|[IVXLCDM]{1,9})[.)\]]?$")


def format_letter_heading_lines(lines: list[str], fallback_label: str | None = None) -> str:
    """Join multi-line letter header lines with `' · '` after a label/numeral line and `' '` for wrapped title lines."""
    parts = [_normalise(ln) for ln in lines if _normalise(ln)]
    if not parts:
        return _normalise(fallback_label or "")
    out = parts[0]
    for prev, cur in zip(parts, parts[1:], strict=False):
        sep = " · " if _HEADING_LABEL_LINE_RE.match(prev) else " "
        out = f"{out}{sep}{cur}"
    return out


def _normalise(text: str) -> str:
    return _SPACE_RE.sub(" ", text).strip()


def _word_before(text: str, end: int) -> str:
    start = text.rfind(" ", 0, end) + 1
    return text[start:end]


def _starts_with_upper_after(text: str, idx: int) -> bool:
    rest = text[idx:].lstrip(" \t\r\n\"“‘([«")
    return bool(rest and rest[0].isupper())


def opening_headline(text: str, limit: int = 90, minimum: int = 20) -> str:
    """The letter's own opening words: the first sentence if it fits, else up to a clause break, else whole words.

    A full stop after a short word ("Mme.", "N.") is not taken as a sentence end, so initials never cut a name.
    """
    flat = _normalise(text)
    if len(flat) <= limit:
        return flat
    for m in _SENTENCE_END_RE.finditer(flat, 0, limit + 1):
        if (
            m.end() >= minimum
            and _starts_with_upper_after(flat, m.end())
            and len(_word_before(flat, m.start()).strip("\"“”‘’()[]")) >= 4
        ):
            return flat[: m.end()]
    breaks = [m.start() for m in _CLAUSE_BREAK_RE.finditer(flat, 0, limit) if m.start() >= minimum]
    if breaks:
        return flat[: breaks[-1]].rstrip() + ELLIPSIS
    return clip_words(flat, limit)


def clip_words(text: str, limit: int = 155) -> str:
    """Whole words up to `limit` characters, with an ellipsis when anything was cut."""
    flat = _normalise(text)
    if len(flat) <= limit:
        return flat
    cut = flat.rfind(" ", 0, limit)
    return flat[: cut if cut > 0 else limit].rstrip(" ,;:—–-") + ELLIPSIS


def letter_page_title(sender: str, recipient: str, date_display: str) -> str:
    """"Sender to recipient, date", degrading gracefully when any part is missing."""
    who = (
        f"{sender} to {recipient}"
        if sender and recipient
        else sender or (f"Letter to {recipient}" if recipient else "Letter")
    )
    return f"{who}, {date_display}" if date_display else who
