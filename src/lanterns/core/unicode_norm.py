"""Diplomatic Unicode NFC normalization for multilingual historical correspondence.

Decomposes ONLY pure typographic presentation ligatures `U+FB00..U+FB06`:
  - `ﬀ` (U+FB00) -> `ff`
  - `ﬁ` (U+FB01) -> `fi`
  - `ﬂ` (U+FB02) -> `fl`
  - `ﬃ` (U+FB03) -> `ffi`
  - `ﬄ` (U+FB04) -> `ffl`
  - `ﬅ` (U+FB05) -> `ſt` (preserves medial long-s `ſ` U+017F)
  - `ﬆ` (U+FB06) -> `st`

Strictly preserves lexical/orthographic ligatures (`æ`, `œ`, `Æ`, `Œ`, `ß`), medial long-s (`ſ`),
Hunterian/Jonesian (`Rájput`, `Khán`), IAST (`Śiva`, `ṛ`, `ṃ`, `ḥ`, `ṅ`, `ñ`, `ṭ`, `ḍ`, `ṇ`, `ś`, `ṣ`),
European diacritics (`depôt` vs `dépôt`, `ä`, `ö`, `ü`), Greek, Cyrillic, Perso-Arabic, and Indic scripts.
Never applies NFKC/NFKD compatibility folding to archival text.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

PRESENTATION_LIGATURE_MAP = str.maketrans(
    {
        "\ufb00": "ff",
        "\ufb01": "fi",
        "\ufb02": "fl",
        "\ufb03": "ffi",
        "\ufb04": "ffl",
        "\ufb05": "\u017ft",
        "\ufb06": "st",
    }
)

_URL_SPAN_RE = re.compile(r"(?:https?|file)://\S+", re.IGNORECASE)
_VLM_UTF8_PERCENT_RE = re.compile(
    r"(?:%(?:C[2-9A-Fa-f]|D[0-9A-Fa-f])%[89ABab][0-9A-Fa-f]"
    r"|%E[0-9A-Fa-f](?:%[89ABab][0-9A-Fa-f]){2}"
    r"|%F[0-4](?:%[89ABab][0-9A-Fa-f]){3})+"
)
_C0_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_INLINE_SCANLINE_MARKER_RE = re.compile(r"(?<!\n)[ \t]*\[L\d{1,3}\][ \t]*")
_LEADING_SCANLINE_MARKER_RE = re.compile(r"(?m)^[ \t]*\[L\d{1,3}\][ \t]*")
_LITERAL_NEWLINE_RE = re.compile(r"(?:\\r)?\\n\n?")

CONTROL_CHARS_WARNING = "control_chars_stripped"


def unescape_literal_newlines(text: str) -> str:
    """Decode VLM JSON double-escaped literal `\\n` sequences into real newlines."""
    if "\\n" not in text:
        return text
    return _LITERAL_NEWLINE_RE.sub("\n", text)


def strip_scanline_markers(text: str) -> str:
    """Strip anti-recitation `[L01]`..`[L999]` markers while preserving `\\n` line breaks."""
    if "[L" not in text:
        return text
    cleaned = _LEADING_SCANLINE_MARKER_RE.sub("", text)
    cleaned = _INLINE_SCANLINE_MARKER_RE.sub("\n", cleaned)
    return _LEADING_SCANLINE_MARKER_RE.sub("", cleaned).strip("\n")


def _decode_vlm_utf8_percent_escapes(text: str) -> str:
    """Decode multi-byte UTF-8 percent-encoding glitches emitted by VLM JSON tokenizers outside URLs."""
    if "%" not in text:
        return text
    url_spans = [m.span() for m in _URL_SPAN_RE.finditer(text)]

    def _replace(match: re.Match[str]) -> str:
        ms, me = match.span()
        if any(us <= ms and me <= ue for us, ue in url_spans):
            return match.group(0)
        raw_seq = match.group(0)
        try:
            decoded = bytes.fromhex(raw_seq.replace("%", "")).decode("utf-8")
        except ValueError:
            return raw_seq
        if decoded and all(ch.isprintable() for ch in decoded):
            return decoded
        return raw_seq

    return _VLM_UTF8_PERCENT_RE.sub(_replace, text)


def normalize_diplomatic_text(text: str) -> str:
    """Return canonical diplomatic NFC text with ONLY U+FB00..U+FB06 presentation ligatures decomposed."""
    if not text:
        return ""
    cleaned = unescape_literal_newlines(_decode_vlm_utf8_percent_escapes(text)).translate(PRESENTATION_LIGATURE_MAP)
    return unicodedata.normalize("NFC", cleaned)


nfc_text = normalize_diplomatic_text


_LIGATURE_SEARCH_MAP: dict[str, str] = {
    "æ": "ae",
    "Æ": "ae",
    "œ": "oe",
    "Œ": "oe",
    "ſ": "s",
    "ß": "ss",
    "ø": "o",
    "Ø": "o",
    "ł": "l",
    "Ł": "l",
    "đ": "d",
    "Đ": "d",
}


def fold_diacritics_for_search(text: str) -> str:
    """Fold diacritics and historical ligatures strictly for accent-insensitive search (`Rájput` -> `rajput`)."""
    if not text:
        return ""
    expanded = "".join(_LIGATURE_SEARCH_MAP.get(ch, ch) for ch in text)
    decomposed = unicodedata.normalize("NFD", expanded)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return unicodedata.normalize("NFC", stripped).casefold()


fold_for_search = fold_diacritics_for_search


def strip_control_chars(value: Any) -> tuple[Any, bool]:
    """Recursively strip NUL and C0 control characters (except \\n and \\t) from wire JSON payloads."""
    if isinstance(value, str):
        if _C0_CONTROL_RE.search(value):
            return _C0_CONTROL_RE.sub("", value), True
        return value, False
    if isinstance(value, list):
        changed = False
        out_list: list[Any] = []
        for item in value:
            cleaned, hit = strip_control_chars(item)
            out_list.append(cleaned)
            changed = changed or hit
        return out_list, changed
    if isinstance(value, dict):
        changed = False
        out_dict: dict[str, Any] = {}
        for k, v in value.items():
            cleaned, hit = strip_control_chars(v)
            out_dict[str(k)] = cleaned
            changed = changed or hit
        return out_dict, changed
    return value, False


_FOLIO_PREFIX_STRIP_RE = re.compile(r"^(?:page|p\.?)\s*", re.IGNORECASE)
_ROMAN_FOLIO_RE = re.compile(
    r"^(?=[ivxlcdm]+$)m{0,3}(?:cm|cd|d?c{0,3})(?:xc|xl|l?x{0,3})(?:ix|iv|v?i{0,3})$",
    re.IGNORECASE,
)


_CANCEL_FOLIO_RE = re.compile(r"^[1-9]\d{0,3}(?:[a-d*]|\*[a-d]?|[rv])\.?$", re.IGNORECASE)
_SPREAD_FOLIO_SPLIT_RE = re.compile(r"\s*[-–—/]\s*")


def _is_valid_single_folio_token(cleaned: str, page_number: int) -> bool:
    if not cleaned or len(cleaned) > 12:
        return False
    if cleaned.isascii() and cleaned.isdigit():
        return 1 <= int(cleaned) <= 9999
    if _CANCEL_FOLIO_RE.fullmatch(cleaned):
        return True
    if _ROMAN_FOLIO_RE.fullmatch(cleaned) and (cleaned.isupper() or cleaned.islower()):
        return not (len(cleaned) == 1 and cleaned in {"C", "D", "L", "M"} and page_number < 85)
    return False


def normalize_printed_folio(folio_text: str | None, page_number: int = 1) -> str | None:
    """Return canonical printed folio token stripped of decorative brackets/rules (`[ 5`, `2 ]`, `vi]`), or None."""
    if not folio_text:
        return None
    stripped = folio_text.strip().strip(" []().—–-")
    cleaned = _FOLIO_PREFIX_STRIP_RE.sub("", stripped).strip(" []().—–-")
    if not cleaned or len(cleaned) > 25:
        return None
    if _is_valid_single_folio_token(cleaned, page_number):
        return cleaned
    parts = _SPREAD_FOLIO_SPLIT_RE.split(cleaned)
    if len(parts) == 2 and all(_is_valid_single_folio_token(p, page_number) for p in parts):
        if parts[0].isascii() and parts[0].isdigit() and parts[1].isascii() and parts[1].isdigit():
            return f"{parts[0]}-{parts[1]}" if 0 < int(parts[1]) - int(parts[0]) <= 3 else None
        return f"{parts[0]}-{parts[1]}"
    return None


def is_valid_printed_folio(folio_text: str | None, page_number: int = 1) -> bool:
    """Return True strictly when `folio_text` matches a valid printed Arabic (`1..9999`), cancel/recto-verso, Roman, or facing-spread page number."""
    return normalize_printed_folio(folio_text, page_number) is not None


_ROMAN_VALUES = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}


def parse_folio_ordinal(folio_text: str | None) -> tuple[str, int] | None:
    """Return `('arabic', n)` or `('roman', n)` for a printed folio, or `None` if non-ordinal."""
    if not folio_text:
        return None
    cleaned = _FOLIO_PREFIX_STRIP_RE.sub("", folio_text.strip().strip(" []().—–-")).strip(" []().—–-")
    if cleaned.isascii() and cleaned.isdigit():
        return ("arabic", int(cleaned))
    low = cleaned.lower()
    if low and _ROMAN_FOLIO_RE.fullmatch(low):
        total, prev = 0, 0
        for ch in reversed(low):
            val = _ROMAN_VALUES[ch]
            total = total - val if val < prev else total + val
            prev = val
        return ("roman", total)
    return None


def is_binder_signature(folio_text: str | None, page_number: int = 1) -> bool:
    """Return True when a bottom-margin token (`A*`, `B`, `B 2`, `G.C.–4`) is not a valid printed folio."""
    if not folio_text:
        return False
    return not is_valid_printed_folio(folio_text, page_number)


IAST_CODEPOINTS = frozenset(
    "āĀīĪūŪṛṚṝṜḷḶḹḸṁṀṃṂḥḤṅṄñÑṭṬḍḌṇṆśŚṣṢ"
    "ḏḎḫḪẖḳḲḵḴḻḺṟṞṯṮẓẒẕẔʿʾ"
)

EUROPEAN_DIACRITIC_CODEPOINTS = frozenset(
    "àáâãäåæçèéêëìíîïðñòóôõöøùúûüýþÿßœčďěğĺľłńňőřšťůűźżž"
    "ÀÁÂÃÄÅÆÇÈÉÊËÌÍÎÏÐÑÒÓÔÕÖØÙÚÛÜÝÞŸŒČĎĚĞĹĽŁŃŇŐŘŠŤŮŰŹŻŽ"
)

_SCRIPT_RANGES: tuple[tuple[str, int, int], ...] = (
    ("Greek", 0x0370, 0x03FF),
    ("Greek", 0x1F00, 0x1FFF),
    ("Cyrillic", 0x0400, 0x052F),
    ("Armenian", 0x0530, 0x058F),
    ("Hebrew", 0x0590, 0x05FF),
    ("Arabic/Perso-Arabic", 0x0600, 0x06FF),
    ("Syriac", 0x0700, 0x074F),
    ("Arabic/Perso-Arabic", 0x0750, 0x077F),
    ("Arabic/Perso-Arabic", 0x08A0, 0x08FF),
    ("Arabic/Perso-Arabic", 0xFB50, 0xFDFF),
    ("Arabic/Perso-Arabic", 0xFE70, 0xFEFF),
    ("Devanagari", 0x0900, 0x097F),
    ("Devanagari", 0xA8E0, 0xA8FF),
    ("Bengali", 0x0980, 0x09FF),
    ("Gurmukhi", 0x0A00, 0x0A7F),
    ("Gujarati", 0x0A80, 0x0AFF),
    ("Oriya", 0x0B00, 0x0B7F),
    ("Tamil", 0x0B80, 0x0BFF),
    ("Telugu", 0x0C00, 0x0C7F),
    ("Kannada", 0x0C80, 0x0CFF),
    ("Malayalam", 0x0D00, 0x0D7F),
    ("Sinhala", 0x0D80, 0x0DFF),
    ("Thai", 0x0E00, 0x0E7F),
    ("Tibetan", 0x0F00, 0x0FFF),
    ("Georgian", 0x10A0, 0x10FF),
    ("Georgian", 0x1C90, 0x1CBF),
    ("Ethiopic", 0x1200, 0x137F),
    ("CJK", 0x3040, 0x30FF),
    ("CJK", 0x3400, 0x4DBF),
    ("CJK", 0x4E00, 0x9FFF),
    ("CJK", 0xAC00, 0xD7AF),
    ("Modi", 0x11600, 0x1165F),
)

_SCRIPT_ORDER: tuple[str, ...] = (
    "Latin",
    "Devanagari",
    "Arabic/Perso-Arabic",
    "Bengali",
    "Gurmukhi",
    "Gujarati",
    "Oriya",
    "Tamil",
    "Telugu",
    "Kannada",
    "Malayalam",
    "Sinhala",
    "Modi",
    "Tibetan",
    "Thai",
    "Greek",
    "Cyrillic",
    "Hebrew",
    "Syriac",
    "Armenian",
    "Georgian",
    "Ethiopic",
    "CJK",
    "IAST",
    "European diacritics",
)


def _classify_char_script(ch: str) -> str | None:
    code = ord(ch)
    if (0x0041 <= code <= 0x005A) or (0x0061 <= code <= 0x007A) or (0x00C0 <= code <= 0x024F) or (0x1E00 <= code <= 0x1EFF):
        return "Latin"
    for label, low, high in _SCRIPT_RANGES:
        if low <= code <= high:
            return label
    return None


def detect_scripts_and_orthography(text: str) -> list[str]:
    """Detect scripts and scholarly diacritic layers strictly from Unicode codepoints."""
    found: set[str] = set()
    nfc = unicodedata.normalize("NFC", text or "")
    for ch in nfc:
        if not ch.isalpha() and ch not in IAST_CODEPOINTS:
            continue
        script_name = _classify_char_script(ch)
        if script_name is not None:
            found.add(script_name)
        if ch in IAST_CODEPOINTS:
            found.add("IAST")
        elif ch in EUROPEAN_DIACRITIC_CODEPOINTS:
            found.add("European diacritics")
    return [name for name in _SCRIPT_ORDER if name in found]

