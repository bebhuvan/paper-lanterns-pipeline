"""Diplomatic end-of-line dehyphenation over `PageIR` / `BlockIR`.

Operates directly on `tagged_text` and recomputes `(plain_text, spans)` via `parse_tagged_text`,
strictly respecting `block.line_breaks_preserved` on epistolary headers, datelines, salutations,
cascading valedictions, signatures, address blocks, and verse.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from lanterns.core.models import FURNITURE_BLOCK_TYPES, BlockIR, PageIR
from lanterns.core.tags import parse_tagged_text
from lanterns.core.unicode_norm import parse_folio_ordinal, unescape_literal_newlines

CONTINUABLE_PROSE_TYPES = frozenset(
    {"body", "blockquote", "editorial", "postscript", "list_item", "index_entry", "salutation"}
)
FLOAT_BLOCK_TYPES = frozenset({"illustration", "facsimile_plate", "caption", "margin_note"})
_COMPAT_PROSE_TYPES = frozenset({"body", "blockquote", "editorial"})

DEHYPHENATABLE_PROSE_TYPES: frozenset[str] = frozenset(
    {"body", "blockquote", "editorial", "postscript", "footnote", "margin_note", "list_item", "index_entry", "toc_entry"}
)

_CARDINAL_TENS = frozenset({"twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"})
_CARDINAL_ONES = frozenset({"one", "two", "three", "four", "five", "six", "seven", "eight", "nine"})
_PRODUCTIVE_COMPOUND_PREFIXES = frozenset(
    {
        "non",
        "self",
        "well",
        "half",
        "vice",
        "quasi",
        "anglo",
        "indo",
        "franco",
        "austro",
        "greco",
    }
)
_CLITIC_PARTICLES = frozenset({"i", "e", "ul", "al", "el", "ud", "ad", "un", "ur", "uz", "ba"})
_SUSPENDED_CONJUNCTIONS = frozenset({"and", "or", "nor", "to", "et", "und", "ou", "oder"})
_BOUND_PREFIXES = frozenset(
    {
        "un",
        "in",
        "im",
        "il",
        "ir",
        "re",
        "de",
        "dis",
        "mis",
        "pre",
        "pro",
        "per",
        "con",
        "com",
        "sub",
        "sur",
        "ex",
        "for",
        "up",
        "over",
        "under",
        "out",
        "em",
        "en",
        "be",
        "fore",
        "forth",
        "down",
    }
)
_BOUND_SUFFIXES = frozenset(
    {
        "ing",
        "ings",
        "ed",
        "es",
        "er",
        "ers",
        "est",
        "ly",
        "ness",
        "lessness",
        "less",
        "lessly",
        "ment",
        "ments",
        "ful",
        "fulness",
        "able",
        "ably",
        "ible",
        "ibly",
        "tion",
        "sion",
        "ation",
        "ition",
        "tional",
        "ity",
        "ive",
        "ous",
        "ary",
        "ory",
        "age",
        "hood",
        "ship",
        "ish",
        "ishes",
        "ingly",
        "ism",
        "ist",
        "ward",
        "wards",
        "wise",
        "most",
        "more",
        "how",
        "some",
        "man",
        "men",
        "way",
        "ways",
    }
)
_LETTERS = r"[^\W\d_]+"
_HYPHENS = r"[-‐­⸗]"
_LINE_END_HYPHENS = r"[-‐­⸗\u00ac]"
_INLINE_TAG_NAME = r"(?:i|b|sc|unclear)"
_TOKEN_RE = re.compile(rf"{_LETTERS}(?:[-‐⸗]{_LETTERS})*")
_LINE_END_HYPHENS_RE = re.compile(rf"{_LETTERS}{_LINE_END_HYPHENS}\s*$")
_WITNESS_BREAK_LEFT_RE = re.compile(rf"({_LETTERS}){_LINE_END_HYPHENS}\s*$")
_LEADING_CONT_FRAG_RE = re.compile(rf"^\s*{_LETTERS}(?:[-‐⸗]{_LETTERS})*")
_HYPHEN_INSIDE_CLOSE_TAG_RE = re.compile(
    rf"({_LETTERS})({_HYPHENS})(</{_INLINE_TAG_NAME}>)(?=[ \t]*\n)",
    re.IGNORECASE,
)
_TAGGED_HYPHEN_WRAP_RE = re.compile(
    rf"({_LETTERS})(</{_INLINE_TAG_NAME}>)?({_HYPHENS})[ \t]*\n[ \t]*(<{_INLINE_TAG_NAME}>)?({_LETTERS})",
    re.IGNORECASE,
)
_ADJACENT_LEFT_HYPHEN_RE = re.compile(rf"{_LETTERS}[-‐⸗](?:</?{_INLINE_TAG_NAME}>)*$", re.IGNORECASE)
_ADJACENT_RIGHT_HYPHEN_RE = re.compile(rf"^(?:</?{_INLINE_TAG_NAME}>)*[-‐⸗]{_LETTERS}", re.IGNORECASE)


def _same_style_boundary(close_tag: str | None, open_tag: str | None) -> bool:
    if not close_tag or not open_tag:
        return False
    return close_tag[2:-1].strip().lower() == open_tag[1:-1].strip().lower()


def _has_adjacent_compound_hyphen(text: str, start: int, end: int) -> bool:
    return bool(_ADJACENT_LEFT_HYPHEN_RE.search(text[:start]) or _ADJACENT_RIGHT_HYPHEN_RE.match(text[end:]))


def _accumulate_line_word_forms(
    lines: Iterable[str],
    joined: Counter[str],
    hyphenated: Counter[str],
    *,
    initial_prev_hyphen: bool = False,
) -> bool:
    prev_ended_hyphen = initial_prev_hyphen
    for line in lines:
        stripped = line.rstrip()
        if prev_ended_hyphen:
            stripped = _LEADING_CONT_FRAG_RE.sub("", stripped)
        ends_h = bool(_LINE_END_HYPHENS_RE.search(stripped))
        clean_line = _LINE_END_HYPHENS_RE.sub("", stripped) if ends_h else stripped
        prev_ended_hyphen = ends_h
        for tok in _TOKEN_RE.findall(clean_line):
            cf = tok.casefold().replace("‐", "-").replace("⸗", "-")
            if "-" in cf:
                hyphenated[cf] += 1
            elif len(cf) >= 2:
                joined[cf] += 1
    return prev_ended_hyphen


def _count_pages_word_forms(pages: list[PageIR]) -> tuple[Counter[str], Counter[str]]:
    joined: Counter[str] = Counter()
    hyphenated: Counter[str] = Counter()
    prev_main_hyphen = False
    prev_fn_hyphen = False
    for page in sorted(pages, key=lambda p: p.page_number):
        if page.failed_closed:
            continue
        main_idxs = [
            i
            for i, b in enumerate(page.blocks)
            if b.type not in FURNITURE_BLOCK_TYPES and b.type not in FLOAT_BLOCK_TYPES and b.type != "footnote"
        ]
        fn_idxs = [i for i, b in enumerate(page.blocks) if b.type == "footnote"]
        first_main = main_idxs[0] if main_idxs else -1
        last_main = main_idxs[-1] if main_idxs else -1
        first_fn = fn_idxs[0] if fn_idxs else -1
        last_fn = fn_idxs[-1] if fn_idxs else -1
        next_main_hyphen = False
        next_fn_hyphen = False
        for idx, blk in enumerate(page.blocks):
            init = prev_main_hyphen if idx == first_main else (prev_fn_hyphen if idx == first_fn else False)
            ended = _accumulate_line_word_forms(
                blk.plain_text.splitlines(),
                joined,
                hyphenated,
                initial_prev_hyphen=init,
            )
            if idx == last_main:
                next_main_hyphen = ended
            elif idx == last_fn:
                next_fn_hyphen = ended
        if main_idxs:
            prev_main_hyphen = next_main_hyphen
        if fn_idxs:
            prev_fn_hyphen = next_fn_hyphen
    return joined, hyphenated


def _extract_witness_line_end_breaks(witness_dir: str | Path | None) -> set[str]:
    """Collect >=3-char lowercase left fragments ending in a line-break hyphen in `witness_dir`."""
    breaks: set[str] = set()
    if witness_dir is None:
        return breaks
    wpath_dir = Path(witness_dir)
    if not wpath_dir.is_dir():
        return breaks
    for wfile in sorted(wpath_dir.glob("*.txt")):
        for raw_line in wfile.read_text(encoding="utf-8", errors="ignore").splitlines():
            m = _WITNESS_BREAK_LEFT_RE.search(raw_line)
            if m and len(m.group(1)) >= 3:
                breaks.add(m.group(1).casefold())
    return breaks


def count_corpus_word_forms(
    pages: list[PageIR],
    witness_dir: str | Path | None = None,
) -> tuple[Counter[str], Counter[str]]:
    """Count intra-volume attested joined words (`correspondence`) vs mid-line hyphenated words (`self-same`)."""
    joined, hyphenated = _count_pages_word_forms(pages)
    if witness_dir is not None:
        wpath_dir = Path(witness_dir)
        if wpath_dir.is_dir():
            wit_joined: Counter[str] = Counter()
            wit_hyphen: Counter[str] = Counter()
            for wfile in sorted(wpath_dir.glob("*.txt")):
                _accumulate_line_word_forms(
                    wfile.read_text(encoding="utf-8", errors="ignore").splitlines(),
                    wit_joined,
                    wit_hyphen,
                )
            joined = joined | wit_joined
            hyphenated = hyphenated + wit_hyphen
    return joined, hyphenated


def _is_structural_compound(left: str, right: str) -> tuple[bool, str]:
    l_cf, r_cf = left.casefold(), right.casefold()
    if l_cf in _CARDINAL_TENS and r_cf in _CARDINAL_ONES:
        return True, "cardinal_compound"
    if l_cf in _PRODUCTIVE_COMPOUND_PREFIXES and r_cf not in {"teenth", "tieth"}:
        return True, "prefix_compound"
    if (r_cf in _CLITIC_PARTICLES and (left[:1].isupper() or len(r_cf) == 1)) or (
        l_cf in {"al", "el", "ul", "ud", "mir", "shah"} and left[:1].isupper()
    ):
        return True, "clitic_compound"
    if right[:1].isupper() and not left.isupper():
        return True, "capitalized_second_element"
    return False, ""


def _is_alpha_with_marks(tok: str) -> bool:
    return bool(tok) and any(ch.isalpha() for ch in tok) and all(
        ch.isalpha() or unicodedata.category(ch).startswith("M") for ch in tok
    )


def judge_hyphen_wrap(
    left: str,
    right: str,
    joined_counts: Counter[str],
    hyphen_counts: Counter[str],
) -> tuple[str, str]:
    """Decide `'join'` vs `'keep'` for a physical line-end hyphenated word pair `(left, right)`."""
    l_cf, r_cf = left.casefold(), right.casefold()
    j_uses = joined_counts[f"{l_cf}{r_cf}"]
    h_uses = hyphen_counts[f"{l_cf}-{r_cf}"]

    if j_uses > 0 and h_uses == 0:
        return "join", "corpus_joined"
    if h_uses > 0 and j_uses == 0:
        return "keep", "corpus_hyphenated"
    if j_uses > h_uses * 2:
        return "join", "corpus_majority"
    if h_uses > 0:
        return "keep", "corpus_hyphen_retained"

    is_comp, reason = _is_structural_compound(left, right)
    if is_comp:
        return "keep", reason
    if (
        left.islower()
        and l_cf not in _BOUND_PREFIXES
        and r_cf not in _BOUND_SUFFIXES
        and joined_counts[l_cf] >= 2
        and joined_counts[r_cf] >= 2
    ):
        return "keep", "attested_standalone_components"
    case_ok = right.islower() or (left.isupper() and right.isupper())
    if _is_alpha_with_marks(left) and _is_alpha_with_marks(right) and len(left) >= 2 and len(right) >= 2 and case_ok:
        return "join", "morphological_soft_wrap"
    return "keep", "conservative_retain"


def _is_multi_hyphen_cross_boundary(
    left_prefix: str,
    right_rest: str,
    left_word: str,
    right_word: str,
    joined_counts: Counter[str],
) -> bool:
    left_adj = bool(_ADJACENT_LEFT_HYPHEN_RE.search(left_prefix))
    right_adj = bool(_ADJACENT_RIGHT_HYPHEN_RE.match(right_rest))
    if left_adj and right_adj:
        return True
    if not (left_adj or right_adj):
        return False
    l_cf, r_cf = left_word.casefold(), right_word.casefold()
    if joined_counts[f"{l_cf}{r_cf}"] > 0 or l_cf in _BOUND_PREFIXES or r_cf in _BOUND_SUFFIXES or not left_word.islower():
        return False
    return joined_counts[l_cf] >= 2 and joined_counts[r_cf] >= 2


def merge_hyphenated_tagged_pair(left_tagged: str, right_tagged: str) -> tuple[str, str, bool]:
    """Join a cross-page hyphenated boundary `(left_tagged, right_tagged)` diplomatically when soft-wrapped."""
    lt = left_tagged.rstrip()
    rt = right_tagged.lstrip()
    m_left = re.search(rf"({_LETTERS})({_HYPHENS})((?:</{_INLINE_TAG_NAME}>)*)$", lt, re.IGNORECASE)
    if not m_left:
        return lt, rt, False
    left_word = m_left.group(1)
    closes = m_left.group(3) or ""
    m_right = re.match(rf"^((?:<{_INLINE_TAG_NAME}>)*)({_LETTERS})(.*)$", rt, re.IGNORECASE | re.DOTALL)
    if not m_right:
        return lt, rt, False
    opens = m_right.group(1) or ""
    right_word = m_right.group(2)
    rest_right = m_right.group(3)
    if _is_multi_hyphen_cross_boundary(lt[: m_left.start(1)], rest_right, left_word, right_word, Counter()):
        return lt, rt, False
    verdict, _ = judge_hyphen_wrap(left_word, right_word, Counter(), Counter())
    if verdict != "join":
        return lt, rt, False
    prefix_left = lt[: m_left.start(2)]
    if _same_style_boundary(closes, opens):
        return f"{prefix_left}{right_word}", rest_right.lstrip(), True
    return f"{prefix_left}{closes}{opens}{right_word}", rest_right.lstrip(), True


def _resolve_single_block(
    blk: BlockIR,
    joined_counts: Counter[str],
    hyphen_counts: Counter[str],
    decisions: list[dict[str, Any]],
    *,
    wit_breaks: set[str] | None = None,
) -> BlockIR:
    if blk.line_breaks_preserved or blk.type not in DEHYPHENATABLE_PROSE_TYPES:
        return blk
    if not any(ch in blk.tagged_text for ch in ("\n", "-", "‐", "\xad", "⸗")) and "\\n" not in blk.tagged_text:
        return blk

    prepped = _HYPHEN_INSIDE_CLOSE_TAG_RE.sub(r"\1\3\2", unescape_literal_newlines(blk.tagged_text))

    def _repl(match: re.Match[str]) -> str:
        left = match.group(1)
        close_t = match.group(2) or ""
        open_t = match.group(4) or ""
        right = match.group(5)
        if (
            _has_adjacent_compound_hyphen(prepped, match.start(), match.end())
            and joined_counts[left.casefold()] > 0
            and joined_counts[right.casefold()] > 0
        ):
            verdict, basis = "keep", "multi_hyphen_compound"
        else:
            verdict, basis = judge_hyphen_wrap(left, right, joined_counts, hyphen_counts)
        decisions.append(
            {
                "block_id": blk.block_id,
                "page_number": blk.page_number,
                "left": left,
                "right": right,
                "verdict": verdict,
                "basis": basis,
            }
        )
        if verdict == "join":
            if _same_style_boundary(close_t, open_t):
                return f"{left}{right}"
            return f"{left}{close_t}{open_t}{right}"
        return f"{left}{close_t}-{open_t}{right}"

    dehyphenated = _TAGGED_HYPHEN_WRAP_RE.sub(_repl, prepped)
    norm_breaks = re.sub(r"[ \t]*\n(?:[ \t]*\n)+[ \t]*", "\n\n", dehyphenated)
    unwrapped = re.sub(r"(?<!\n)[ \t]*\n[ \t]*(?!\n)", " ", norm_breaks).replace("\xad", "")
    unwrapped = _resolve_inline_soft_wraps(unwrapped, joined_counts, hyphen_counts, wit_breaks=wit_breaks)
    if unwrapped == blk.tagged_text:
        return blk
    canonical_tagged, plain_text, spans = parse_tagged_text(unwrapped)
    return blk.model_copy(update={"tagged_text": canonical_tagged, "plain_text": plain_text, "spans": spans})


_INLINE_SOFT_WRAP_RE = re.compile(
    rf"(?<![-‐⸗])(?P<left>{_LETTERS})(?P<close></{_INLINE_TAG_NAME}>)?[-‐⸗](?P<open><{_INLINE_TAG_NAME}>)?(?P<right>{_LETTERS})(?![-‐⸗])"
)


def _resolve_inline_soft_wraps(
    text: str,
    joined_counts: Counter[str],
    hyphen_counts: Counter[str],
    *,
    wit_breaks: set[str] | None = None,
) -> str:
    """Recover mid-line space-free soft wraps (e.g. `commo-dities`) strongly attested as joined."""

    def _repl_inline(match: re.Match[str]) -> str:
        left = match.group("left")
        close_t = match.group("close") or ""
        open_t = match.group("open") or ""
        right = match.group("right")
        if (
            len(left) < 3
            or len(right) < 3
            or not left[0].isalpha()
            or not right.islower()
            or _has_adjacent_compound_hyphen(text, match.start(), match.end())
            or _is_structural_compound(left, right)[0]
        ):
            return match.group(0)
        l_cf, r_cf = left.casefold(), right.casefold()
        if joined_counts[l_cf] >= 2 and joined_counts[r_cf] >= 2:
            return match.group(0)
        j_uses = joined_counts[f"{l_cf}{r_cf}"]
        h_uses = hyphen_counts[f"{l_cf}-{r_cf}"]
        if h_uses <= 1 and (j_uses >= 3 or (j_uses >= 2 and wit_breaks is not None and l_cf in wit_breaks)):
            if _same_style_boundary(close_t, open_t):
                return f"{left}{right}"
            return f"{left}{close_t}{open_t}{right}"
        return match.group(0)

    return _INLINE_SOFT_WRAP_RE.sub(_repl_inline, text)


def _join_cross_page_hyphen_tags(
    prefix: str,
    left_frag: str,
    joiner: str,
    closes: str,
    opens: str,
    right_frag: str,
    r_rest: str,
) -> tuple[str, str]:
    if _same_style_boundary(closes, opens):
        matched_close = re.match(rf"^(\s*{re.escape(closes)})(.*)$", r_rest, re.DOTALL | re.IGNORECASE)
        if matched_close:
            return f"{prefix}{left_frag}{joiner}{right_frag}{closes}", matched_close.group(2).lstrip()
        return f"{prefix}{left_frag}{joiner}{right_frag}{closes}", f"{opens}{r_rest.lstrip()}"
    if closes and not opens:
        return f"{prefix}{left_frag}{joiner}{closes}{right_frag}", r_rest.lstrip()
    if opens and not closes:
        expected_close = f"</{opens[1:-1]}>"
        matched_close = re.match(rf"^(\s*{re.escape(expected_close)})(.*)$", r_rest, re.DOTALL | re.IGNORECASE)
        if matched_close:
            return (
                f"{prefix}{left_frag}{joiner}{opens}{right_frag}{expected_close}",
                matched_close.group(2).lstrip(),
            )
    return f"{prefix}{left_frag}{joiner}{right_frag}{closes}", f"{opens}{r_rest.lstrip()}"


def dedup_or_join_cross_page_tagged(
    left_tagged: str,
    right_tagged: str,
    joined_counts: Counter[str],
    hyphen_counts: Counter[str],
    *,
    allow_bare_lowercase: bool = False,
) -> tuple[str, str]:
    """Resolve cross-page hyphen joins via `judge_hyphen_wrap` or deduplicate printed catchwords."""
    l_raw = left_tagged.rstrip()
    r_raw = right_tagged.lstrip()
    hyph_m = re.search(rf"({_LETTERS}){_HYPHENS}((?:</{_INLINE_TAG_NAME}>)*)\s*$", l_raw, re.IGNORECASE)
    word_m = re.match(
        rf"^((?:<{_INLINE_TAG_NAME}>)*)(?:[“\"‘']\s*)?({_LETTERS})([.,;:!?)”’\"'\]]*)(.*)$",
        r_raw,
        re.DOTALL | re.IGNORECASE,
    )
    if hyph_m and word_m and len(hyph_m.group(1)) >= 2 and word_m.group(2)[0].islower():
        left_frag = hyph_m.group(1)
        right_frag = word_m.group(2)
        trail_punct = word_m.group(3) or ""
        if (
            len(left_frag) >= 4
            and len(right_frag) > len(left_frag)
            and right_frag.casefold().startswith(left_frag.casefold())
        ):
            return l_raw[: hyph_m.start()].rstrip(), r_raw
        r_rest_all = f"{trail_punct}{word_m.group(4) or ''}"
        is_multi = _is_multi_hyphen_cross_boundary(l_raw[: hyph_m.start(1)], r_rest_all, left_frag, right_frag, joined_counts)
        if is_multi:
            verdict = "keep"
        else:
            verdict, _ = judge_hyphen_wrap(left_frag, right_frag, joined_counts, hyphen_counts)
        joiner = "" if verdict == "join" else "-"
        right_out = f"{right_frag}{trail_punct}"
        r_tail = word_m.group(4) or ""
        if not trail_punct:
            m_chain = re.match(rf"^((?:[-‐⸗]{_LETTERS})+)([.,;:!?)”’\"'\]]*)(.*)$", r_tail, re.DOTALL | re.IGNORECASE)
            if m_chain:
                right_out = f"{right_frag}{m_chain.group(1)}{m_chain.group(2)}"
                r_tail = m_chain.group(3)
        return _join_cross_page_hyphen_tags(
            l_raw[: hyph_m.start()],
            left_frag,
            joiner,
            hyph_m.group(2) or "",
            word_m.group(1) or "",
            right_out,
            r_tail,
        )

    if not hyph_m and l_raw and r_raw:
        l_parts = l_raw.rsplit(None, 1)
        r_parts = r_raw.split(None, 2)
        if len(l_parts) == 2 and len(r_parts) >= 1:
            last_tok = re.sub(r"</?[a-z]+>", "", l_parts[1])
            first_tok = re.sub(r"</?[a-z]+>", "", r_parts[0])
            if len(r_parts) >= 2 and re.fullmatch(r"[.,;:!?)]+", re.sub(r"</?[a-z]+>", "", r_parts[1])):
                first_tok = f"{first_tok}{re.sub(r'</?[a-z]+>', '', r_parts[1])}"
            clean_tok = last_tok.strip(".,;:!?()[]\"'“”‘’")
            tagged_tok = "</" in l_parts[1] and "</" in r_parts[0]
            if (
                len(clean_tok) >= 4
                and last_tok == first_tok
                and (
                    clean_tok[0].isupper()
                    or last_tok != clean_tok
                    or tagged_tok
                    or (allow_bare_lowercase and len(clean_tok) >= 5)
                )
            ):
                return l_parts[0], r_raw

    return l_raw, r_raw


def resolve_page_ir_line_wraps(
    pages: list[PageIR],
    *,
    witness_dir: str | Path | None = None,
    protected_pages: set[int] | None = None,
) -> tuple[list[PageIR], dict[str, Any]]:
    """Resolve end-of-line hyphens across `pages`, returning `(updated_pages, wrap_report)`."""
    joined_counts, hyphen_counts = count_corpus_word_forms(pages, witness_dir=witness_dir)
    wit_breaks = _extract_witness_line_end_breaks(witness_dir)
    protected = frozenset(protected_pages or ())
    decisions: list[dict[str, Any]] = []
    out_pages: list[PageIR] = []

    for page in pages:
        if page.failed_closed or not page.blocks or page.page_number in protected:
            out_pages.append(page)
            continue
        new_blocks = [
            _resolve_single_block(blk, joined_counts, hyphen_counts, decisions, wit_breaks=wit_breaks)
            for blk in page.blocks
        ]
        out_pages.append(page.model_copy(update={"blocks": new_blocks}))

    summary = Counter(d["verdict"] for d in decisions)
    report = {
        "version": "line-wraps-v2",
        "site_count": len(decisions),
        "verdicts": dict(sorted(summary.items())),
        "sites": decisions,
    }
    return out_pages, report


def starts_lowercase(text: str) -> bool:
    """Return True if the first alphanumeric character in `text` is a lowercase letter (never `'28th'`/`'2d.'`)."""
    first = next((ch for ch in text if ch.isalnum()), "")
    return bool(first and first.isalpha() and first.islower())


def _boundary_prose_index(blocks: list[BlockIR], *, from_end: bool) -> int | None:
    indices = range(len(blocks) - 1, -1, -1) if from_end else range(len(blocks))
    return next((i for i in indices if blocks[i].type not in FLOAT_BLOCK_TYPES), None)


def _join_cross_page_pair(
    left_blk: BlockIR,
    right_blk: BlockIR,
    joined_counts: Counter[str],
    hyphen_counts: Counter[str],
    *,
    allow_bare_lowercase: bool = False,
) -> tuple[BlockIR, BlockIR]:
    compat_type = {left_blk.type, right_blk.type} <= _COMPAT_PROSE_TYPES or (
        left_blk.type == "postscript" and right_blk.type in _COMPAT_PROSE_TYPES
    )
    can_harmonize = (
        left_blk.type != right_blk.type
        and compat_type
        and not (left_blk.type == "editorial" and right_blk.type in {"body", "blockquote"})
        and ((left_blk.continues_to_next and right_blk.continues_from_prev) or starts_lowercase(right_blk.plain_text))
    )
    target_type = left_blk.type if can_harmonize else right_blk.type
    l_raw, r_raw = dedup_or_join_cross_page_tagged(
        left_blk.tagged_text,
        right_blk.tagged_text,
        joined_counts,
        hyphen_counts,
        allow_bare_lowercase=allow_bare_lowercase,
    )
    lt, lp, lsp = parse_tagged_text(l_raw)
    new_left = left_blk.model_copy(
        update={"tagged_text": lt, "plain_text": lp, "spans": lsp, "continues_to_next": True}
    )
    rt, rp, rsp = parse_tagged_text(r_raw)
    new_right = right_blk.model_copy(
        update={
            "type": target_type,
            "tagged_text": rt,
            "plain_text": rp,
            "spans": rsp,
            "continues_from_prev": True,
        }
    )
    return new_left, new_right


def _is_bridgeable_pair(
    p_curr: int,
    p_next: int,
    left_blk: BlockIR,
    right_blk: BlockIR,
    failed_pnums: set[int],
    protected: set[int],
) -> bool:
    if not (0 < p_next - p_curr <= 4):
        return False
    if any(p_curr < fp < p_next for fp in failed_pnums):
        return False
    if p_curr in protected or p_next in protected:
        return False
    lf = parse_folio_ordinal(left_blk.printed_folio)
    rf = parse_folio_ordinal(right_blk.printed_folio)
    if lf is not None and rf is not None and lf[0] == rf[0] and (rf[1] - lf[1]) > max(1, p_next - p_curr):
        return False
    return (
        left_blk.type in CONTINUABLE_PROSE_TYPES
        and right_blk.type in CONTINUABLE_PROSE_TYPES
        and right_blk.epistolary_transition != "starts_new_letter"
        and (left_blk.continues_to_next or right_blk.continues_from_prev)
    )


def _is_completed_paragraph_break(
    left_blk: BlockIR,
    right_blk: BlockIR,
    joined_counts: Counter[str],
    hyphen_counts: Counter[str],
    *,
    allow_bare_lowercase: bool = False,
) -> bool:
    if right_blk.alignment != "indented" or starts_lowercase(right_blk.plain_text):
        return False
    if left_blk.type == "index_entry" and right_blk.type == "index_entry":
        return False
    l_trimmed = left_blk.tagged_text.rstrip()
    if re.search(rf"{_LETTERS}{_HYPHENS}(?:</{_INLINE_TAG_NAME}>)*\s*$", l_trimmed):
        return False
    l_cw, _ = dedup_or_join_cross_page_tagged(
        l_trimmed,
        right_blk.tagged_text,
        joined_counts,
        hyphen_counts,
        allow_bare_lowercase=allow_bare_lowercase,
    )
    return l_cw == l_trimmed


def apply_cross_page_prose_joins(
    pages: list[PageIR],
    *,
    witness_dir: str | Path | None = None,
    protected_pages: set[int] | None = None,
) -> list[BlockIR]:
    """Filter non-furniture/non-footnote blocks and join cross-page continuations/catchwords."""
    joined_counts, hyphen_counts = count_corpus_word_forms(pages, witness_dir=witness_dir)
    failed_pnums = {p.page_number for p in pages if p.failed_closed}
    protected = set(protected_pages or ())
    page_blocks_map: dict[int, list[BlockIR]] = {}
    for page in pages:
        if not page.failed_closed:
            content = [
                b.model_copy(deep=True)
                for b in page.blocks
                if b.type not in FURNITURE_BLOCK_TYPES and b.type != "footnote"
            ]
            if content:
                page_blocks_map[page.page_number] = content

    sorted_pnums = sorted(page_blocks_map)
    prose_pages = [
        (pnum, first_i, last_i)
        for pnum in sorted_pnums
        if (first_i := _boundary_prose_index(page_blocks_map[pnum], from_end=False)) is not None
        and (last_i := _boundary_prose_index(page_blocks_map[pnum], from_end=True)) is not None
    ]

    strict_cw_hits = 0
    for idx in range(len(prose_pages) - 1):
        p_curr, _, left_idx = prose_pages[idx]
        p_next, right_idx, _ = prose_pages[idx + 1]
        lb = page_blocks_map[p_curr][left_idx]
        rb = page_blocks_map[p_next][right_idx]
        if _is_bridgeable_pair(p_curr, p_next, lb, rb, failed_pnums, protected):
            l_trimmed = lb.tagged_text.rstrip()
            if not re.search(rf"{_LETTERS}{_HYPHENS}(?:</{_INLINE_TAG_NAME}>)*\s*$", l_trimmed):
                l_cw, _ = dedup_or_join_cross_page_tagged(l_trimmed, rb.tagged_text, joined_counts, hyphen_counts)
                if l_cw != l_trimmed:
                    strict_cw_hits += 1
    is_catchword_book = strict_cw_hits >= 2

    for idx in range(len(prose_pages) - 1):
        p_curr, _, left_idx = prose_pages[idx]
        p_next, right_idx, _ = prose_pages[idx + 1]
        left_blk = page_blocks_map[p_curr][left_idx]
        right_blk = page_blocks_map[p_next][right_idx]
        if _is_bridgeable_pair(p_curr, p_next, left_blk, right_blk, failed_pnums, protected):
            if _is_completed_paragraph_break(
                left_blk,
                right_blk,
                joined_counts,
                hyphen_counts,
                allow_bare_lowercase=is_catchword_book,
            ):
                page_blocks_map[p_curr][left_idx] = left_blk.model_copy(update={"continues_to_next": False})
                page_blocks_map[p_next][right_idx] = right_blk.model_copy(update={"continues_from_prev": False})
            else:
                new_l, new_r = _join_cross_page_pair(
                    left_blk,
                    right_blk,
                    joined_counts,
                    hyphen_counts,
                    allow_bare_lowercase=is_catchword_book,
                )
                page_blocks_map[p_curr][left_idx] = new_l
                page_blocks_map[p_next][right_idx] = new_r

    return [blk for pnum in sorted_pnums for blk in page_blocks_map[pnum]]
