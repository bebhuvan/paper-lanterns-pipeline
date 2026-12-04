"""Short display strings derived from transcribed text: website headlines, descriptions and page titles.

ROLE: Pure helpers that cut printed text at punctuation or word boundaries; they never rewrite the words.
INPUTS: Plain diplomatic text and correspondent/date strings.
OUTPUTS: Strings for headlines (opening words), meta descriptions and HTML <title>s.
INVARIANT: Routing is on punctuation and length only; no natural-language word lists.
"""

from __future__ import annotations

import datetime
import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence

_YEAR_RE = re.compile(r"^(-?\d{4})$")
_YEAR_MONTH_RE = re.compile(r"^(-?\d{4})-(\d{2})$")
_YEAR_MONTH_DAY_RE = re.compile(r"^(-?\d{4})-(\d{2})-(\d{2})$")
_YEAR_TOKEN_RE = re.compile(r"\b(1[4-9]\d{2}|20\d{2})\b")
_YEAR_SPLIT_RANGE_RE = re.compile(r"\b(?:1[4-9]\d{2}|20\d{2})\s*[-/–—]\s*\d{1,4}\b")
_UNCERTAIN_DATE_RE = re.compile(
    r"\b(?:no\s+date|before|after|about|circa|between|early|late|summer|winter|spring|autumn)\b"
    r"|\b(?:c|ca)\.\s*(?=\d|[A-Za-zÀ-ÿ]+\s+\d)"
    r"|\b[on]\.\s*s\.?\b",
    re.I,
)
_DUAL_DAY_BRACKET_RE = re.compile(r"\b\d{1,2}(?:st|nd|rd|th)?\s*[\[(]\s*\d{1,2}(?:st|nd|rd|th)?\s*[\])]", re.I)
_DAY_RANGE_RE = re.compile(r"\b\d{1,2}(?:st|nd|rd|th)?\s*(?:or|and|to|[-–—])\s*(?:the\s+)?\d{1,2}(?:st|nd|rd|th)?\b", re.I)
_MONTH_MAP: dict[str, int] = {
    "jan": 1, "january": 1, "janv": 1, "janvier": 1, "januar": 1, "januario": 1, "janner": 1, "gennaio": 1,
    "feb": 2, "feby": 2, "febr": 2, "february": 2, "fev": 2, "fevr": 2, "fevrier": 2, "februar": 2, "februario": 2, "febb": 2, "febbraio": 2,
    "mar": 3, "march": 3, "mars": 3, "marz": 3, "maerz": 3, "mart": 3, "martii": 3, "marzo": 3,
    "apr": 4, "april": 4, "avr": 4, "avril": 4, "aprilis": 4, "aprile": 4,
    "may": 5, "mai": 5, "maius": 5, "maio": 5, "maggio": 5,
    "jun": 6, "june": 6, "juin": 6, "juni": 6, "junii": 6, "giugno": 6,
    "jul": 7, "july": 7, "juil": 7, "juillet": 7, "juli": 7, "julii": 7, "luglio": 7,
    "aug": 8, "august": 8, "aout": 8, "augusti": 8, "agosto": 8,
    "sep": 9, "sept": 9, "september": 9, "septembre": 9, "septembr": 9, "settembre": 9,
    "oct": 10, "october": 10, "octobre": 10, "octobr": 10, "oktober": 10, "ottobre": 10,
    "nov": 11, "november": 11, "novembre": 11, "novembr": 11,
    "dec": 12, "decr": 12, "december": 12, "decembre": 12, "dez": 12, "dezember": 12, "dicembre": 12,
}
_AMBIGUOUS_SHORT_MONTHS = frozenset({"mar", "may"})
_MONTH_WORD_RE = re.compile(r"\b([A-Za-zÀ-ÿ]{3,12})\.?\b")
_DM_DAY_RE = re.compile(r"(?:^|[\s,(])(?<!\bno\.\s)(?<!\bno\s)(\d{1,2})(?:st|nd|rd|th|d)?\.?(?:\s+of)?\s+$", re.I)
_MD_DAY_RE = re.compile(r"^[.,]?\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th|d)?(?=[,\s.\];:\)]|$)(?!\s*°)", re.I)
_YEAR_PREFIX_NO_RE = re.compile(r"\b(?:no|p|pp|vol|fol|letter|line)\.?\s+(?:1[4-9]\d{2}|20\d{2})\b", re.I)


def _fold_ascii_word(word: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", word) if not unicodedata.combining(ch)).lower()


def _extract_single_month_day(folded_text: str, year: int) -> str | None:
    if _DUAL_DAY_BRACKET_RE.search(folded_text):
        return None
    hits: list[tuple[int, int, int, re.Match[str] | None]] = []
    for m in _MONTH_WORD_RE.finditer(folded_text):
        key = _fold_ascii_word(m.group(1))
        if key not in _MONTH_MAP:
            continue
        day_m = _MD_DAY_RE.match(folded_text[m.end() :]) or _DM_DAY_RE.search(folded_text[: m.start()])
        if key in _AMBIGUOUS_SHORT_MONTHS and day_m is None:
            continue
        hits.append((m.start(), m.end(), _MONTH_MAP[key], day_m))
    if not hits:
        return None if _YEAR_PREFIX_NO_RE.search(folded_text) else f"{year:04d}"
    if len({h[2] for h in hits}) > 1:
        return None
    _, _, m_num, day_m = hits[0]
    if year < 1752 and m_num in {1, 2, 3}:
        return None
    if _DAY_RANGE_RE.search(folded_text):
        return f"{year:04d}-{m_num:02d}"
    if day_m is not None:
        cand = f"{year:04d}-{m_num:02d}-{int(day_m.group(1)):02d}"
        if is_valid_calendar_date_iso(cand):
            return cand
    return f"{year:04d}-{m_num:02d}"


def parse_explicit_date_iso(text: str | None) -> str | None:
    """Parse an unambiguous explicit-year diplomatic dateline into `YYYY[-MM[-DD]]` without guessing."""
    raw = " ".join((text or "").split())
    if not raw or "?" in raw or raw.lower().startswith("or ") or _UNCERTAIN_DATE_RE.search(raw):
        return None
    if _YEAR_SPLIT_RANGE_RE.search(raw):
        return None
    years = sorted(set(_YEAR_TOKEN_RE.findall(raw)))
    if len(years) != 1:
        return None
    return _extract_single_month_day(raw, int(years[0]))


def is_valid_header_person_fragment(
    frag: str,
    *,
    allow_lowercase_start: bool = False,
    allow_all_caps: bool = False,
    max_words: int = 14,
    allow_quotes: bool = True,
) -> bool:
    """Structural precision filter for `letter_header` sender/recipient fragments."""
    s = frag.strip()
    unbrack = re.sub(r"\s*\[[^\]]*\]\s*$", "", s).strip()
    words = s.split()
    tail_words = unbrack.split()
    return (
        bool(s)
        and ";" not in s
        and not any(ch in unbrack for ch in ("?", "!"))
        and (allow_quotes or not any(q in s for q in ('"', "“", "”")))
        and sum(ch.isalpha() for ch in s) >= 2
        and s.count("[") == s.count("]")
        and s.count("(") == s.count(")")
        and len(words) <= max_words
        and (not s.isupper() or (allow_all_caps and len(words) <= 6))
        and (
            allow_lowercase_start
            or (
                not s[0].islower()
                and (s.startswith("[") or (bool(tail_words) and not tail_words[-1][0].islower()))
            )
        )
    )


def assign_header_correspondent_pair(
    cand_s: str,
    cand_r: str,
    sender: str | None,
    recipient: str | None,
    *,
    allow_all_caps: bool,
    max_words: int = 14,
    allow_quotes: bool = True,
) -> tuple[str | None, str | None, bool]:
    """Validate and backfill `(sender, recipient)` pair from `letter_header` fragments."""
    ok = is_valid_header_person_fragment(
        cand_s, allow_all_caps=allow_all_caps, max_words=min(6, max_words), allow_quotes=allow_quotes
    ) and is_valid_header_person_fragment(
        cand_r, allow_lowercase_start=True, allow_all_caps=allow_all_caps, max_words=max_words, allow_quotes=allow_quotes
    )
    if not ok:
        return sender, recipient, False
    return sender or cand_s, recipient or cand_r, True


def is_valid_calendar_date_iso(val: str) -> bool:
    """Return True if `val` is a valid calendar ISO partial/full date (`YYYY`, `-YYYY`, `YYYY-MM`, or `YYYY-MM-DD`)."""
    s = val.strip()
    if s.startswith("-0000"):
        return False
    if _YEAR_RE.fullmatch(s):
        return -9999 <= int(s) <= 9999
    if m_ym := _YEAR_MONTH_RE.fullmatch(s):
        return -9999 <= int(m_ym.group(1)) <= 9999 and 1 <= int(m_ym.group(2)) <= 12
    m_ymd = _YEAR_MONTH_DAY_RE.fullmatch(s)
    if not m_ymd:
        return False
    y = int(m_ymd.group(1))
    if not (-9999 <= y <= 9999):
        return False
    try:
        datetime.date(2000 if y == 0 else abs(y), int(m_ymd.group(2)), int(m_ymd.group(3)))
    except ValueError:
        return False
    return True


def sanitize_calendar_date_iso(raw: str | None) -> str | None:
    """Return stripped `raw` if it is a valid ISO calendar date, else None."""
    val = (raw or "").strip()
    return val if val and is_valid_calendar_date_iso(val) else None

ELLIPSIS = "…"
# A sentence ends at . ! or ? followed by whitespace and a Unicode uppercase capital (after optional quote/bracket).
_SENTENCE_END_RE = re.compile(r"[.!?](?=\s+[\"“‘(\[]*\S)")
_CLAUSE_BREAK_RE = re.compile(r"\s*(?:[,;:]|—|–|\s-\s)\s*")
_SPACE_RE = re.compile(r"\s+")
_LOWER_ROMAN_PAT = r"(?=[ivxlcdm])m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})"
_HEADING_LABEL_NUM_PAT = (
    rf"(?:\d{{1,4}}(?:\s*[a-z])?(?:\s*\([0-9ivxlcdm]+\.?\)?)?|[IVXLCDM]{{1,15}}|{_LOWER_ROMAN_PAT})"
)
_HEADING_LABEL_LINE_RE = re.compile(
    rf"^(?:[^\W\d_]+\.?\s+)?[(\[]?{_HEADING_LABEL_NUM_PAT}(?:\s*&\s*{_HEADING_LABEL_NUM_PAT})?\.?[.)\]]*$"
)
_TRAIL_CLIP_CHARS = " \t,;:.!?-([“‘«"
_CORPUS_WORD_DOT_RE = re.compile(r"(?<![^\W\d_])([^\W\d_]{2,})(\.)?(?![^\W\d_])")


def detect_corpus_abbreviations(texts: Iterable[str], *, min_dot_count: int = 3) -> frozenset[str]:
    """Identify capitalized 4..6-char tokens attested only with a trailing period across the volume."""
    dot_counts: Counter[str] = Counter()
    bare_counts: Counter[str] = Counter()
    for text in texts:
        for m in _CORPUS_WORD_DOT_RE.finditer(text):
            word, dot = m.group(1), m.group(2)
            if dot:
                dot_counts[word] += 1
            else:
                bare_counts[word] += 1
    return frozenset(
        word
        for word, count in dot_counts.items()
        if count >= min_dot_count and bare_counts[word] == 0 and word[0].isupper() and 4 <= len(word) <= 6
    )


def _strip_clipped_tail(text: str, minimum: int = 20) -> str:
    cleaned = text.rstrip(_TRAIL_CLIP_CHARS)
    for op, cl in (("(", ")"), ("[", "]")):
        if cleaned.count(op) > cleaned.count(cl):
            idx = cleaned.rfind(op)
            if idx >= minimum:
                cleaned = cleaned[:idx].rstrip(_TRAIL_CLIP_CHARS)
    return cleaned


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


def opening_headline(
    text: str,
    limit: int = 90,
    minimum: int = 20,
    *,
    abbreviations: frozenset[str] = frozenset(),
) -> str:
    """The letter's own opening words: the first sentence if it fits, else up to a clause break, else whole words.

    A full stop after a short token ("Mme.", "N.") or corpus-attested abbreviation ("Prof.") is not a sentence end.
    """
    flat = _normalise(text)
    if len(flat) <= limit:
        return flat
    for m in _SENTENCE_END_RE.finditer(flat, 0, limit + 1):
        word_tok = _word_before(flat, m.start()).strip("\"“”‘’()[]")
        is_attested_abbr = flat[m.start()] == "." and word_tok in abbreviations
        if (
            m.end() >= minimum
            and _starts_with_upper_after(flat, m.end())
            and len(word_tok) >= 4
            and not is_attested_abbr
        ):
            return flat[: m.end()]
    breaks = [m.start() for m in _CLAUSE_BREAK_RE.finditer(flat, 0, limit) if m.start() >= minimum]
    if breaks:
        return _strip_clipped_tail(flat[: breaks[-1]], minimum) + ELLIPSIS
    return clip_words(flat, limit)


def clip_words(text: str, limit: int = 155) -> str:
    """Whole words up to `limit` characters, with an ellipsis when anything was cut."""
    flat = _normalise(text)
    if len(flat) <= limit:
        return flat
    cut = flat.rfind(" ", 0, limit)
    return _strip_clipped_tail(flat[: cut if cut > 0 else limit], min(20, limit // 2)) + ELLIPSIS


_ROLE_TOKEN_PAT = r"(?:ed\.|eds\.|tr\.|trans\.|comp\.|intro\.)"
_ROLE_CHAIN_PAT = rf"{_ROLE_TOKEN_PAT}(?:\s*&\s*{_ROLE_TOKEN_PAT})*"
_ROLE_SUFFIX_RE = re.compile(rf"\(\s*({_ROLE_CHAIN_PAT})\s*\)\s*$", re.I)
_INLINE_ROLE_PAREN_RE = re.compile(rf"\(\s*({_ROLE_CHAIN_PAT})\s+([^)]+)\)", re.I)
_SINGLE_ROLE_RE = re.compile(_ROLE_TOKEN_PAT, re.I)
_ROLE_CODE_MAP: dict[str, str] = {
    "ed.": "edt",
    "eds.": "edt",
    "tr.": "trl",
    "trans.": "trl",
    "comp.": "com",
    "intro.": "aui",
}


def _extract_roles(role_expr: str) -> list[str]:
    roles: list[str] = []
    for tok in _SINGLE_ROLE_RE.findall(role_expr.lower()):
        code = _ROLE_CODE_MAP.get(tok)
        if code and code not in roles:
            roles.append(code)
    return roles or ["edt"]


def _parse_single_contributor(entry: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    cleaned = entry.strip()
    tail_roles = ["aut"]
    if m_suf := _ROLE_SUFFIX_RE.search(cleaned):
        tail_roles = _extract_roles(m_suf.group(1))
        cleaned = cleaned[: m_suf.start()].strip()
    inline_hits = list(_INLINE_ROLE_PAREN_RE.finditer(cleaned))
    base = _INLINE_ROLE_PAREN_RE.sub("", cleaned).strip(" ,;")
    if base:
        for role in tail_roles:
            out.append((base, role))
    for m_in in inline_hits:
        roles = _extract_roles(m_in.group(1))
        for sub in re.split(r"\s*,\s*|\s+&\s+", m_in.group(2)):
            name = sub.strip()
            if name:
                for role in roles:
                    out.append((name, role))
    return out


def parse_bibliographic_contributors(
    author_or_editor: str,
    authors: Sequence[str] = (),
    translators: Sequence[str] = (),
) -> list[tuple[str, str]]:
    """Parse contributor names and MARC relator roles (`aut`, `edt`, `trl`, `com`, `aui`) without guessing."""
    raw_entries = [
        p.strip()
        for a in authors
        for p in re.split(r"\s*;\s*", str(a).strip())
        if p.strip()
    ]
    if not raw_entries and author_or_editor.strip():
        raw_entries = [p.strip() for p in re.split(r"\s*;\s*|,\s+(?=[A-Z])", author_or_editor.strip()) if p.strip()]
    seen: dict[tuple[str, str], None] = {}
    for entry in raw_entries:
        for pair in _parse_single_contributor(entry):
            seen.setdefault(pair, None)
    for tr in translators:
        tr_name = str(tr).strip()
        if tr_name and (tr_name, "trl") not in seen:
            seen[(tr_name, "trl")] = None
    return list(seen.keys())


def letter_page_title(sender: str, recipient: str, date_display: str, *, unit_kind: str = "letter") -> str:
    """"Sender to recipient, date", degrading gracefully for letters and diary entries."""
    if unit_kind == "diary_entry":
        if date_display:
            return f"{sender or 'Entry'}, {date_display}"
        return f"{sender} — Diary Entry" if sender else "Diary Entry"
    who = (
        f"{sender} to {recipient}"
        if sender and recipient
        else sender or (f"Letter to {recipient}" if recipient else "Letter")
    )
    return f"{who}, {date_display}" if date_display else who
