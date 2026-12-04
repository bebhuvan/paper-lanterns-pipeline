"""ROLE: Restore curly quotation marks that a reading model flattened to straight ' and " (D36).
INPUTS: A whole book's extracted `PageIR` list.
OUTPUTS: The same pages, with straight quotes in prose blocks replaced by the curly forms their context implies,
         but only when the book itself attests curly typesetting (at least CURLY_ATTESTATION_MIN curly glyphs).
INVARIANT: Length-preserving and tag-preserving, so spans stay valid; table rows (ditto marks) and page furniture
           are never touched; marks after a digit (feet, minutes, ditto) are left as read; a book with no curly
           evidence is left exactly as read. Runs before Plane-2 corrections, so human work always wins.
"""

from __future__ import annotations

import re

from lanterns.core.models import FURNITURE_BLOCK_TYPES, PageIR
from lanterns.core.tags import strip_constrained_tags

# Measured on 103 canonical runs: every curly-typeset book shows far more than this many curly glyphs even
# when its reader flattened most of them (EIC vol. 6: 54 curly vs 1,791 straight); books read as straight
# throughout show none.
CURLY_ATTESTATION_MIN = 20

_CURLY = "‘’“”"
_SKIP_TYPES = FURNITURE_BLOCK_TYPES | {"table_row"}
_TAG_RE = re.compile(r"<(/?)(?:i|b|sc|fnref|sup|sub|unclear)>")
_TAG_END, _TAG_START = "\0", "\1"
_CLOSE_AFTER = frozenset(".,;:!?)]}…")
_GLYPH = {("'", True): "’", ("'", False): "‘", ('"', True): "”", ('"', False): "“"}
_ELISION_PREFIX_RE = re.compile(
    r"(?:[Tt](?:is|was|were|will|would)|[Mm]id|[Nn]eath|[Tt]ween|[Mm]ong|[Gg]ainst|[Cc]ause|[Tt]|s|m|ll|ve|rt)"
    r"(?=$|[\s\0\1.,;:!?)\]}…])"
)
_RE_ELISION_RE = re.compile(r"re(?=$|[\s\0\1.,;:!?)\]}…])")
_RE_QUOTED_RE = re.compile(
    r"re(?=$|[\s\0\1.,;:!?)\]}…])[^'\n]{0,24}\S['’](?=$|[\s\0\1.,;:!?)\]}…])"
)


def _is_elision_apostrophe(prev: str, tail: str) -> bool:
    """Return True when leading ``'`` marks an elided enclitic/proclitic, not an opener."""
    if prev.isalnum():
        return False
    if _ELISION_PREFIX_RE.match(tail):
        return True
    return bool(_RE_ELISION_RE.match(tail) and not _RE_QUOTED_RE.match(tail))


def _ends_word(ch: str) -> bool:
    return ch != "" and (ch == _TAG_END or ch.isalnum() or ch in _CLOSE_AFTER or ch in "’”")


def _starts_word(ch: str) -> bool:
    return ch != "" and (ch == _TAG_START or ch.isalnum() or ch in "‘“'\"([")


def _closes(prev: str, nxt: str, after: str) -> bool:
    if _ends_word(prev):
        return True
    if _starts_word(nxt):
        return False
    if nxt in ("", "\n") or nxt in _CLOSE_AFTER:
        return True
    # Spaces on both sides (period printers set them inside quotes): decide from what follows the spaces.
    return not _starts_word(after)


def curl_straight_quotes(tagged_text: str) -> str:
    """Replace straight quotes with curly ones by surrounding context; inline tags count as word edges."""
    tags = [m.group(0) for m in _TAG_RE.finditer(tagged_text)]
    marked = _TAG_RE.sub(lambda m: _TAG_END if m.group(1) else _TAG_START, tagged_text)
    out: list[str] = []
    for i, ch in enumerate(marked):
        if ch not in "'\"":
            out.append(ch)
            continue
        prev = marked[i - 1] if i else ""
        nxt = marked[i + 1] if i + 1 < len(marked) else ""
        tail = marked[i + 1 :]
        if prev.isdigit() and not nxt.isalnum():
            out.append(ch)
        elif ch == "'" and (nxt.isdigit() or (prev.isalnum() and nxt.isalnum()) or _is_elision_apostrophe(prev, tail)):
            out.append("’")
        else:
            out.append(_GLYPH[(ch, _closes(prev, nxt, tail.lstrip(" ")[:1]))])
    restore = iter(tags)
    return re.sub(f"[{_TAG_END}{_TAG_START}]", lambda _: next(restore), "".join(out))


def book_prints_curly_quotes(pages: list[PageIR]) -> bool:
    """True when the book's own readings show curly quotation marks, so it was typeset with them."""
    count = 0
    for page in pages:
        for block in page.blocks:
            if block.type not in _SKIP_TYPES:
                count += sum(block.tagged_text.count(c) for c in _CURLY)
                if count >= CURLY_ATTESTATION_MIN:
                    return True
    return False


def harmonize_quote_glyphs(pages: list[PageIR]) -> list[PageIR]:
    """Curl straight quotes in prose blocks of a curly-typeset book; other books are returned unchanged."""
    if not book_prints_curly_quotes(pages):
        return pages
    result: list[PageIR] = []
    for page in pages:
        blocks = []
        for block in page.blocks:
            if block.type in _SKIP_TYPES or ("'" not in block.tagged_text and '"' not in block.tagged_text):
                blocks.append(block)
                continue
            tagged = curl_straight_quotes(block.tagged_text)
            blocks.append(block.model_copy(update={"tagged_text": tagged, "plain_text": strip_constrained_tags(tagged)}))
        result.append(page.model_copy(update={"blocks": blocks}))
    return result
