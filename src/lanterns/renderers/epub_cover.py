"""Standard-Ebooks-tier cover PNG, titlepage, and colophon generators for EPUB 3.3 editions.

ROLE: Produce archival typography cover art (`1400x2100` PNG via Pillow) and valid XHTML5 front/back matter.
INPUTS: CollectionAST metadata (`book_id`, `title`, `author_or_editor`, `year`, `collection`, `archive_id`).
OUTPUTS: PNG bytes (`OEBPS/cover.png`) and XHTML documents (`cover.xhtml`, `titlepage.xhtml`, `colophon.xhtml`).
INVARIANT: Zero `book_id` branching; zero inline `style=`; CC BY 4.0 licensing; strict XML valid before packaging.
"""

from __future__ import annotations

import hashlib
import html
import io
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from lanterns.core.genre_ui import archive_imprint_label, colophon_layout_phrase
from lanterns.core.tags import strip_constrained_tags
from lanterns.renderers.html_utils import html_lang_dir_attrs

COVER_WIDTH = 1400
COVER_HEIGHT = 2100

_COVER_PALETTES: tuple[tuple[str, str, str, str, str], ...] = (
    ("#581f24", "#f7f1e5", "#1c1714", "#8c6d46", "#581f24"),
    ("#1e3042", "#f6f1e6", "#171d26", "#967b4d", "#1e3042"),
    ("#223a30", "#f6f1e6", "#18231d", "#8e7b51", "#223a30"),
    ("#3a2c23", "#f6efe2", "#201914", "#9a7449", "#6e242b"),
    ("#292b30", "#f7f2e8", "#1a1b1f", "#8a7554", "#6e242b"),
)

_SERIF_BOLD_FONTS = (
    "/usr/share/fonts/liberation/LiberationSerif-Bold.ttf",
    "/usr/share/fonts/gsfonts/P052-Bold.otf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
)
_SERIF_ITALIC_FONTS = (
    "/usr/share/fonts/liberation/LiberationSerif-Italic.ttf",
    "/usr/share/fonts/gsfonts/P052-Italic.otf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Italic.ttf",
)
_SERIF_REG_FONTS = (
    "/usr/share/fonts/liberation/LiberationSerif-Regular.ttf",
    "/usr/share/fonts/gsfonts/P052-Roman.otf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
)
_SANS_REG_FONTS = (
    "/usr/share/fonts/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)


def _load_font(candidates: tuple[str, ...], size: int) -> Any:
    for cand in candidates:
        if Path(cand).is_file():
            return ImageFont.truetype(cand, size=size)
    return ImageFont.load_default()


def _wrap_lines(draw: ImageDraw.ImageDraw, text: str, font: Any, max_width: int) -> list[str]:
    words = text.split()
    if not words:
        return [""]
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        candidate = f"{cur} {word}"
        if draw.textlength(candidate, font=font) <= max_width:
            cur = candidate
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def _fit_title_font(
    draw: ImageDraw.ImageDraw,
    title_text: str,
    max_width: int,
    max_lines: int,
) -> tuple[Any, list[str], int]:
    for size in (86, 74, 62, 52, 44):
        font = _load_font(_SERIF_BOLD_FONTS, size)
        lines = _wrap_lines(draw, title_text, font, max_width)
        widest = max((draw.textlength(ln, font=font) for ln in lines), default=0.0)
        if len(lines) <= max_lines and widest <= max_width:
            return font, lines, size
    fallback = _load_font(_SERIF_BOLD_FONTS, 38)
    return fallback, _wrap_lines(draw, title_text, fallback, max_width)[:max_lines], 38


def _draw_centered_lines(
    draw: ImageDraw.ImageDraw,
    lines: list[str],
    *,
    font: Any,
    fill: str,
    start_y: int,
    line_step: int,
) -> int:
    y = start_y
    for line in lines:
        w = draw.textlength(line, font=font)
        draw.text(((COVER_WIDTH - w) / 2.0, y), line, font=font, fill=fill)
        y += line_step
    return y


def generate_epub_cover_png(
    title: str,
    author_or_editor: str | None = None,
    year: int | None = None,
    collection: str | None = None,
    *,
    seed: str = "",
) -> bytes:
    """Render an archival `1400x2100` serif typographic EPUB cover PNG in memory."""
    digest = hashlib.sha256((seed or title or "lanterns").encode("utf-8")).digest()
    bg_hex, plate_hex, ink_hex, rule_hex, accent_hex = _COVER_PALETTES[digest[0] % len(_COVER_PALETTES)]

    img = Image.new("RGB", (COVER_WIDTH, COVER_HEIGHT), bg_hex)
    draw = ImageDraw.Draw(img)

    # Fine outer frame, subtle cloth spine crease, and inner vellum cartouche
    draw.rectangle((48, 0, 50, COVER_HEIGHT), fill=rule_hex)
    draw.rectangle((72, 72, COVER_WIDTH - 72, COVER_HEIGHT - 72), outline=rule_hex, width=2)
    draw.rectangle((128, 165, COVER_WIDTH - 128, COVER_HEIGHT - 165), fill=plate_hex, outline=rule_hex, width=4)
    draw.rectangle((154, 191, COVER_WIDTH - 154, COVER_HEIGHT - 191), outline=accent_hex, width=2)
    draw.rectangle((168, 205, COVER_WIDTH - 168, COVER_HEIGHT - 205), outline=rule_hex, width=1)

    eyebrow = (collection or "Epistolary Archive").replace("-", " ").replace("_", " ").upper()
    eyebrow_font = _load_font(_SANS_REG_FONTS, 24)
    y_after_eye = _draw_centered_lines(
        draw,
        _wrap_lines(draw, eyebrow, eyebrow_font, 920)[:2],
        font=eyebrow_font,
        fill=accent_hex,
        start_y=280,
        line_step=34,
    )
    rule_y = y_after_eye + 28
    draw.line((440, rule_y, COVER_WIDTH - 440, rule_y), fill=rule_hex, width=2)

    title_clean = " ".join(strip_constrained_tags(title).split()) or "Archival Correspondence"
    title_font, title_lines, title_size = _fit_title_font(draw, title_clean, 920, 7)
    title_step = int(title_size * 1.24)
    block_h = len(title_lines) * title_step
    title_start_y = max(rule_y + 70, 780 - block_h // 2)
    y_after_title = _draw_centered_lines(
        draw,
        title_lines,
        font=title_font,
        fill=ink_hex,
        start_y=title_start_y,
        line_step=title_step,
    )

    orn_y = y_after_title + 56
    cx = COVER_WIDTH // 2
    draw.line((460, orn_y, cx - 26, orn_y), fill=rule_hex, width=2)
    draw.polygon([(cx, orn_y - 11), (cx + 11, orn_y), (cx, orn_y + 11), (cx - 11, orn_y)], fill=accent_hex)
    draw.line((cx + 26, orn_y, COVER_WIDTH - 460, orn_y), fill=rule_hex, width=2)

    cur_y = orn_y + 58
    if author_or_editor and author_or_editor.strip():
        auth_font = _load_font(_SERIF_ITALIC_FONTS, 44)
        auth_lines = _wrap_lines(draw, " ".join(author_or_editor.split()), auth_font, 880)[:3]
        cur_y = _draw_centered_lines(draw, auth_lines, font=auth_font, fill=ink_hex, start_y=cur_y, line_step=58)

    if year:
        yr_font = _load_font(_SERIF_REG_FONTS, 38)
        _draw_centered_lines(draw, [str(year)], font=yr_font, fill=accent_hex, start_y=cur_y + 18, line_step=46)

    draw.line((340, 1745, COVER_WIDTH - 340, 1745), fill=rule_hex, width=2)
    pub_font = _load_font(_SANS_REG_FONTS, 24)
    sub_font = _load_font(_SANS_REG_FONTS, 19)
    _draw_centered_lines(draw, ["PAPER LANTERNS"], font=pub_font, fill=ink_hex, start_y=1785, line_step=30)
    _draw_centered_lines(draw, ["DIPLOMATIC ARCHIVAL EDITION"], font=sub_font, fill=accent_hex, start_y=1828, line_step=26)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def build_cover_xhtml(ast: Any) -> str:
    """Build valid XHTML5 `OEBPS/cover.xhtml` referencing `cover.png`."""
    lang_attrs = html_lang_dir_attrs(ast, xhtml=True)
    alt = html.escape(f"Cover of {ast.title}", quote=True)
    doc = f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" {lang_attrs}>
<head>
  <meta charset="utf-8"/>
  <title>Cover — {html.escape(ast.title)}</title>
  <link rel="stylesheet" type="text/css" href="styles.css"/>
</head>
<body class="cover-page" epub:type="cover">
  <figure class="cover-figure">
    <img class="cover-image" src="cover.png" alt="{alt}"/>
  </figure>
</body>
</html>
"""
    ET.fromstring(doc.encode("utf-8"))
    return doc


def build_titlepage_xhtml(ast: Any) -> str:
    """Build valid XHTML5 `OEBPS/titlepage.xhtml` (`epub:type="titlepage"`)."""
    lang_attrs = html_lang_dir_attrs(ast, xhtml=True)
    kicker = html.escape((ast.collection or "Archival Correspondence").replace("-", " ").replace("_", " ").title())
    author_p = f'  <p class="titlepage-author">{html.escape(ast.author_or_editor)}</p>\n' if ast.author_or_editor else ""
    year_p = f'  <p class="titlepage-meta">{ast.year}</p>\n' if ast.year else ""
    doc = f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" {lang_attrs}>
<head>
  <meta charset="utf-8"/>
  <title>Title Page — {html.escape(ast.title)}</title>
  <link rel="stylesheet" type="text/css" href="styles.css"/>
</head>
<body epub:type="frontmatter">
  <section class="titlepage" epub:type="titlepage" aria-label="Title page">
    <p class="titlepage-kicker">{kicker}</p>
    <h1 class="titlepage-title">{html.escape(ast.title)}</h1>
{author_p}{year_p}    <p class="titlepage-meta">{html.escape(archive_imprint_label(getattr(ast, "genre", None)))} · CC BY 4.0</p>
  </section>
</body>
</html>
"""
    ET.fromstring(doc.encode("utf-8"))
    return doc


def build_colophon_xhtml(ast: Any) -> str:
    """Build valid XHTML5 `OEBPS/colophon.xhtml` (`epub:type="colophon"`) with CC BY 4.0 notice."""
    lang_attrs = html_lang_dir_attrs(ast, xhtml=True)
    source_line = (
        f'The primary page facsimiles were archived at '
        f'<a href="https://archive.org/details/{html.escape(ast.archive_id, quote=True)}">'
        f"archive.org/details/{html.escape(ast.archive_id)}</a>."
        if ast.archive_id
        else f"Volume identifier: <code>{html.escape(ast.book_id)}</code>."
    )
    imprint_val = getattr(ast, "imprint", "") or getattr(ast, "publisher", "")
    imprint_p = f"    <p>Historical imprint: {html.escape(imprint_val)}.</p>\n" if imprint_val else ""
    doc = f"""<?xml version="1.0" encoding="UTF-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" {lang_attrs}>
<head>
  <meta charset="utf-8"/>
  <title>Colophon — {html.escape(ast.title)}</title>
  <link rel="stylesheet" type="text/css" href="styles.css"/>
</head>
<body epub:type="backmatter">
  <section class="colophon" epub:type="colophon" aria-label="Colophon">
    <h1>Colophon</h1>
    <p>This edition of <em>{html.escape(ast.title)}</em> was compiled by Paper Lanterns with strict diplomatic preservation of historical orthography, diacritics, {html.escape(colophon_layout_phrase(getattr(ast, "genre", None)))}, and footnotes. {source_line}</p>
{imprint_p}    <p>Edition transcriptions and structured apparatus are licensed under Creative Commons Attribution 4.0 International (CC BY 4.0).</p>
  </section>
</body>
</html>
"""
    ET.fromstring(doc.encode("utf-8"))
    return doc
