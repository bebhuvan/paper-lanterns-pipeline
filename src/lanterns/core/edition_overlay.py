"""Editorial overlay for one edition: `books/<book_id>/edition.toml`.

ROLE: Load hand-curated, cited presentation data the compiler cannot infer: life periods, the full form of
correspondents' names, the default writer of a single-author volume, translators and publisher.
INPUTS: Optional TOML file beside book.toml. Kept separate because `BookConfig.save()` rewrites book.toml
from its own fields and would silently drop any extra table.
OUTPUTS: A frozen `EditionOverlay`; malformed data raises `EditionOverlayError` (never guessed around).
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

_ISO_RE = re.compile(r"(-?)(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?")


def iso_date_sort_key(date_iso: str) -> tuple[int, int, int]:
    """Return chronological `(signed_year, month_or_0, day_or_0)` sort key for ISO partial/full dates."""
    m = _ISO_RE.fullmatch(date_iso.strip())
    if m is None:
        raise EditionOverlayError(f"Invalid ISO date {date_iso!r} (expected [-]YYYY[-MM[-DD]])")
    sign, y_str, m_str, d_str = m.group(1), m.group(2), m.group(3), m.group(4)
    y_abs = int(y_str)
    year = -y_abs if sign == "-" else y_abs
    month = int(m_str) if m_str else 0
    day = int(d_str) if d_str else 0
    if (sign == "-" and y_abs == 0) or (m_str is not None and not (1 <= month <= 12)) or (d_str is not None and not (1 <= day <= 31)):
        raise EditionOverlayError(f"Invalid ISO date {date_iso!r}")
    return (year, month, day)


class EditionOverlayError(ValueError):
    """edition.toml is present but malformed."""


@dataclass(frozen=True)
class LifePeriod:
    label: str
    start: str
    end: str
    source: str


@dataclass(frozen=True)
class PersonBio:
    name: str
    bio: str
    dates: str = ""
    wikipedia: str = ""
    wikisource: str = ""

    def to_dict(self) -> dict[str, str]:
        out = {"name": self.name, "bio": self.bio}
        if self.dates:
            out["dates"] = self.dates
        if self.wikipedia:
            out["wikipedia"] = self.wikipedia
        if self.wikisource:
            out["wikisource"] = self.wikisource
        return out


@dataclass(frozen=True)
class ReferenceLink:
    label: str
    url: str


@dataclass(frozen=True)
class EditionOverlay:
    periods: tuple[LifePeriod, ...] = ()
    name_forms: dict[str, str] = field(default_factory=dict)
    default_sender: str = ""
    default_sender_source: str = ""
    translators: tuple[str, ...] = ()
    publisher: str = ""
    about: tuple[str, ...] = ()
    people: tuple[PersonBio, ...] = ()
    links: tuple[ReferenceLink, ...] = ()

    def full_name(self, printed: str | None) -> str:
        """The overlay's full form of a printed name, or the printed name unchanged."""
        text = (printed or "").strip()
        return self.name_forms.get(text, text)


def _text(row: dict[str, Any], key: str, where: str) -> str:
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise EditionOverlayError(f"{where}: `{key}` must be a non-empty string")
    return value.strip()


def _parse_periods(rows: Any) -> tuple[LifePeriod, ...]:
    if not isinstance(rows, list):
        raise EditionOverlayError("`life_periods` must be an array of tables")
    periods: list[LifePeriod] = []
    for idx, row in enumerate(rows):
        where = f"life_periods[{idx}]"
        if not isinstance(row, dict):
            raise EditionOverlayError(f"{where} must be a table")
        period = LifePeriod(*(_text(row, k, where) for k in ("label", "start", "end", "source")))
        start_key = iso_date_sort_key(period.start)
        end_key = iso_date_sort_key(period.end)
        if end_key <= start_key or (periods and start_key < iso_date_sort_key(periods[-1].end)):
            raise EditionOverlayError(f"{where}: periods must be non-empty and in order without overlap")
        periods.append(period)
    return tuple(periods)


def _parse_names(rows: Any) -> dict[str, str]:
    if not isinstance(rows, list):
        raise EditionOverlayError("`correspondents` must be an array of tables")
    forms: dict[str, str] = {}
    for idx, row in enumerate(rows):
        where = f"correspondents[{idx}]"
        if not isinstance(row, dict) or not isinstance(row.get("printed", []), list):
            raise EditionOverlayError(f"{where} must be a table with a `printed` list")
        full = _text(row, "name", where)
        for printed in [full, *row.get("printed", [])]:
            key = str(printed).strip()
            if forms.get(key, full) != full:
                raise EditionOverlayError(f"{where}: printed form {key!r} is already mapped to {forms[key]!r}")
            forms[key] = full
    return forms


def _https_url(row: dict[str, Any], key: str, where: str, *, required: bool = False) -> str:
    raw = row.get(key)
    if raw is None:
        if required:
            raise EditionOverlayError(f"{where}: `{key}` must be an https:// URL")
        return ""
    if not isinstance(raw, str) or not raw.strip().startswith("https://"):
        raise EditionOverlayError(f"{where}: `{key}` must be an https:// URL")
    return raw.strip()


def _parse_about(raw_about: Any) -> tuple[str, ...]:
    if raw_about is None:
        return ()
    if not isinstance(raw_about, dict):
        raise EditionOverlayError("`about` must be a table with a `paragraphs` list")
    raw_paras = raw_about.get("paragraphs", [])
    if not isinstance(raw_paras, list):
        raise EditionOverlayError("about.paragraphs must be a list of non-empty strings")
    paras: list[str] = []
    for idx, item in enumerate(raw_paras):
        if not isinstance(item, str) or not item.strip():
            raise EditionOverlayError(f"about.paragraphs[{idx}] must be a non-empty string")
        paras.append(item.strip())
    return tuple(paras)


def _parse_people(rows: Any) -> tuple[PersonBio, ...]:
    if not isinstance(rows, list):
        raise EditionOverlayError("`people` must be an array of tables")
    seen: set[str] = set()
    out: list[PersonBio] = []
    for idx, row in enumerate(rows):
        where = f"people[{idx}]"
        if not isinstance(row, dict):
            raise EditionOverlayError(f"{where} must be a table")
        name = _text(row, "name", where)
        if name in seen:
            raise EditionOverlayError(f"{where}: duplicate person name {name!r}")
        seen.add(name)
        bio = _text(row, "bio", where)
        dates = str(row.get("dates") or "").strip()
        wiki = _https_url(row, "wikipedia", where)
        wsrc = _https_url(row, "wikisource", where)
        out.append(PersonBio(name=name, bio=bio, dates=dates, wikipedia=wiki, wikisource=wsrc))
    return tuple(out)


def _parse_links(rows: Any) -> tuple[ReferenceLink, ...]:
    if not isinstance(rows, list):
        raise EditionOverlayError("`links` must be an array of tables")
    out: list[ReferenceLink] = []
    for idx, row in enumerate(rows):
        where = f"links[{idx}]"
        if not isinstance(row, dict):
            raise EditionOverlayError(f"{where} must be a table")
        out.append(ReferenceLink(label=_text(row, "label", where), url=_https_url(row, "url", where, required=True)))
    return tuple(out)


def parse_edition_overlay(raw: dict[str, Any]) -> EditionOverlay:
    """Validate the parsed TOML of an edition.toml."""
    sender = raw.get("default_sender") or {}
    if not isinstance(sender, dict):
        raise EditionOverlayError("`default_sender` must be a table with `name` and `source`")
    edition = raw.get("edition") or {}
    return EditionOverlay(
        periods=_parse_periods(raw.get("life_periods", [])),
        name_forms=_parse_names(raw.get("correspondents", [])),
        default_sender=_text(sender, "name", "default_sender") if sender else "",
        default_sender_source=_text(sender, "source", "default_sender") if sender else "",
        translators=tuple(str(t).strip() for t in edition.get("translators", []) if str(t).strip()),
        publisher=str(edition.get("publisher", "")).strip(),
        about=_parse_about(raw.get("about")),
        people=_parse_people(raw.get("people", [])),
        links=_parse_links(raw.get("links", [])),
    )


def load_edition_overlay(path: Path) -> EditionOverlay:
    """Read `books/<id>/edition.toml`; a missing file means no overlay."""
    if not path.is_file():
        return EditionOverlay()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise EditionOverlayError(f"{path}: {exc}") from exc
    return parse_edition_overlay(raw)
