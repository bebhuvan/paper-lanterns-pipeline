"""Data-driven UI labels, output directory names, and TEI mappings per book genre."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import re
from typing import Any

from lanterns.core.display_text import clip_words, format_letter_heading_lines
from lanterns.core.tags import split_tagged_lines_balanced, strip_footnote_callouts_plain

_YM_RE = re.compile(r"^(-?\d{4}-\d{2})(?:$|-\d{2}$)")
_Y_RE = re.compile(r"^(-?\d{4})(?:$|-)")


@dataclass(frozen=True, slots=True)
class GenreUI:
    genre: str
    dir_name: str
    item_singular: str
    item_plural: str
    edition_label: str
    catalog_label: str
    tei_div_type: str
    id_prefix: str
    slug_prefix: str
    show_correspondents: bool


_GENRE_UI_MAP: dict[str, GenreUI] = {
    "epistolary": GenreUI(
        genre="epistolary",
        dir_name="letters",
        item_singular="Letter",
        item_plural="Letters",
        edition_label="Individual Online Letters",
        catalog_label="Letters Catalog",
        tei_div_type="letter",
        id_prefix="letter",
        slug_prefix="letter",
        show_correspondents=True,
    ),
    "diary": GenreUI(
        genre="diary",
        dir_name="entries",
        item_singular="Entry",
        item_plural="Entries",
        edition_label="Individual Online Diary Entries",
        catalog_label="Diary Entries",
        tei_div_type="diaryEntry",
        id_prefix="entry",
        slug_prefix="entry",
        show_correspondents=False,
    ),
    "mixed": GenreUI(
        genre="mixed",
        dir_name="letters",
        item_singular="Entry",
        item_plural="Letters & Entries",
        edition_label="Individual Online Letters & Entries",
        catalog_label="Letters & Entries",
        tei_div_type="letter",
        id_prefix="letter",
        slug_prefix="letter",
        show_correspondents=True,
    ),
}


def get_genre_ui(genre: str | None) -> GenreUI:
    """Return the immutable `GenreUI` specification for `genre` (defaulting to `'epistolary'`)."""
    return _GENRE_UI_MAP.get(str(genre or "epistolary").strip().lower(), _GENRE_UI_MAP["epistolary"])


def unit_noun(unit_kind: str | None) -> str:
    """Return singular display noun for a publishable structural unit."""
    return "Entry" if unit_kind == "diary_entry" else "Letter"


def unit_plural_noun(unit_kind: str | None) -> str:
    """Return plural lowercase display noun for a publishable structural unit."""
    return "entries" if unit_kind == "diary_entry" else "letters"


def catalog_count_noun(genre: str | None) -> str:
    """Return plural lowercase noun for a book-level catalog count badge."""
    return {"diary": "entries", "mixed": "items"}.get((genre or "").strip().lower(), "letters")


def masthead_noun(genre: str | None) -> str:
    """Return concise masthead domain label for standalone unit pages."""
    return {"diary": "Diary", "mixed": "Letters & Entries"}.get((genre or "").strip().lower(), "Correspondence")


def archive_imprint_label(genre: str | None) -> str:
    """Return genre-appropriate library descriptor for EPUB OPF, colophons, and covers."""
    return {
        "diary": "Paper Lanterns Historical Diaries Library",
        "mixed": "Paper Lanterns Letters & Diaries Library",
    }.get((genre or "").strip().lower(), "Paper Lanterns Archival Correspondence Library")


def count_unit_kinds(letters: Sequence[Any]) -> dict[str, int]:
    """Return sorted counts per publishable `unit_kind` across compiled units."""
    counts: dict[str, int] = {}
    for ltr in letters:
        kind = str(getattr(ltr, "unit_kind", "letter") or "letter")
        counts[kind] = counts.get(kind, 0) + 1
    return dict(sorted(counts.items()))


def count_unit_months(dates_iso: Sequence[str | None]) -> list[list[Any]]:
    """Return chronological `[[YYYY-MM, count], ...]` buckets for compiled dates."""
    buckets: dict[str, int] = {}
    for raw in dates_iso:
        if not raw:
            continue
        m = _YM_RE.match(str(raw).strip())
        if m:
            ym = m.group(1)
            buckets[ym] = buckets.get(ym, 0) + 1
    return [[k, buckets[k]] for k in sorted(buckets)]


def extract_iso_year_month(date_iso: str | None) -> tuple[str, str]:
    """Return `(year, year_month)` strings from a partial or full ISO date (`YYYY-MM-DD`)."""
    s = (date_iso or "").strip()
    ym = _YM_RE.match(s)
    y = _Y_RE.match(s)
    return (y.group(1) if y else "", ym.group(1) if ym else "")


def count_unit_places(places: Sequence[str | None]) -> list[list[Any]]:
    """Return alphabetically sorted `[[place, count], ...]` buckets for non-empty places."""
    buckets: dict[str, int] = {}
    for raw in places:
        place = " ".join(str(raw or "").split())
        if place:
            buckets[place] = buckets.get(place, 0) + 1
    return [[k, buckets[k]] for k in sorted(buckets)]


def letter_header_label(letter: Any) -> str:
    """Return single-line cleaned unit header label from ``header_tagged`` or ``letter_number_label``."""
    meta = getattr(letter, "metadata", None)
    if meta is None:
        return ""
    raw_lines = [
        strip_footnote_callouts_plain(x)
        for x in split_tagged_lines_balanced(getattr(meta, "header_tagged", "") or "")
    ]
    return format_letter_heading_lines(raw_lines, getattr(meta, "letter_number_label", None))


def format_meta_bar_label(letter: Any) -> str:
    """Return concise metadata bar label for an inline unit card in Complete Web Book."""
    meta = getattr(letter, "metadata", None)
    seq = getattr(letter, "sequence_index", 0)
    if getattr(letter, "unit_kind", "letter") == "diary_entry":
        return format_unit_title(letter)
    sender_rec = " \u2192 ".join(
        p for p in (getattr(meta, "sender_display", ""), getattr(meta, "recipient_display", "")) if p
    )
    return sender_rec or getattr(meta, "dateline_plain", "") or letter_header_label(letter) or f"Letter #{seq}"


def format_unit_title(letter: Any, *, header_label: str = "", include_seq_prefix: bool = False) -> str:
    """Build consistent display label for either a `diary_entry` or a `letter` unit."""
    meta = getattr(letter, "metadata", None)
    seq = getattr(letter, "sequence_index", 0)
    ukind = getattr(letter, "unit_kind", "letter")
    eff_hdr = header_label or letter_header_label(letter)
    if ukind == "diary_entry":
        raw_incipit = getattr(meta, "incipit", "")
        core = (
            getattr(meta, "dateline_plain", "")
            or eff_hdr
            or getattr(meta, "date_iso", None)
            or (clip_words(raw_incipit, 52) if raw_incipit else "")
        )
        if include_seq_prefix:
            return f"Entry #{seq}: {core}" if core else f"Entry #{seq}"
        return core or f"Entry #{seq}"
    corr = " \u2192 ".join(
        p for p in (getattr(meta, "sender_display", ""), getattr(meta, "recipient_display", "")) if p
    )
    if include_seq_prefix:
        return f"Letter #{seq}: {corr}" if corr else (f"Letter #{seq}: {eff_hdr}" if eff_hdr else f"Letter #{seq}")
    return corr or eff_hdr or f"Letter #{seq}"


def stats_unit_label(genre: str | None) -> str:
    """Return plural unit label for summary stats and tables (`Letters` / `Diary Entries` / `Letters & Entries`)."""
    return {"diary": "Diary Entries", "mixed": "Letters & Entries"}.get((genre or "").strip().lower(), "Letters")


def public_domain_byline(genre: str | None) -> str:
    """Return fallback archival byline for volumes without a named author or editor."""
    return {
        "diary": "Public Domain Archival Diary",
        "mixed": "Public Domain Archival Letters & Diaries",
    }.get((genre or "").strip().lower(), "Public Domain Archival Correspondence")


def colophon_layout_phrase(genre: str | None) -> str:
    """Return genre-accurate layout phrase for EPUB colophons and TEI encoding declarations."""
    return {
        "diary": "diary layouts",
        "mixed": "epistolary and diary layouts",
    }.get((genre or "").strip().lower(), "epistolary layouts")


def epub_toc_label(letter: Any) -> str:
    """Return clean navigation label for EPUB TOC entries without leaking raw URL slugs on diaries."""
    meta = getattr(letter, "metadata", None)
    seq = getattr(letter, "sequence_index", 0)
    if getattr(letter, "unit_kind", "letter") == "diary_entry":
        return f"{seq}. {format_unit_title(letter)}"
    corr = " \u2192 ".join(
        p for p in (getattr(meta, "sender_display", ""), getattr(meta, "recipient_display", "")) if p
    )
    label = f"{seq}. {corr or getattr(letter, 'slug', '')}"
    dateline = getattr(meta, "dateline_plain", "")
    return f"{label} ({dateline})" if dateline else label


def format_markdown_unit_heading(letter: Any) -> str:
    """Format level-3 Scholarly Markdown heading for a letter or diary entry."""
    meta = getattr(letter, "metadata", None)
    seq = getattr(letter, "sequence_index", 0)
    if getattr(letter, "unit_kind", "letter") == "diary_entry":
        label = format_unit_title(letter)
        return f"### Entry {seq}: {label}" if label != f"Entry #{seq}" else f"### Entry {seq}"
    corr = " \u2192 ".join(
        p for p in (getattr(meta, "sender_display", ""), getattr(meta, "recipient_display", "")) if p
    )
    suffix = f": {corr}" if corr else ""
    return f"### Letter {seq}{suffix}"


