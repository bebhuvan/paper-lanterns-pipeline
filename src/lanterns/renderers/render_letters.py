"""Individual Online Letters Edition renderer (`letters/index.{html,json}`, `letters/<slug>.{html,md,json}`).

ROLE: Project every LetterUnit from CollectionAST into standalone browseable HTML, Astro/Hugo Markdown, and JSON.
INPUTS: CollectionAST from lanterns.core.models.
OUTPUTS: letters/index.html, letters/index.json, letters/styles.css, letters/letters.js, letters/<slug>.{html,md,json}.
INVARIANT: Self-contained per-letter footnotes; safe DOM (createElement/textContent only); zero book_id branching.
"""

from __future__ import annotations

import html
import shutil
from pathlib import Path
from typing import Any

from lanterns.core.display_text import clip_words
from lanterns.core.genre_ui import (
    catalog_count_noun,
    extract_iso_year_month,
    format_unit_title,
    get_genre_ui,
    letter_header_label,
    masthead_noun,
    unit_noun,
)
from lanterns.core.models import BlockIR, CollectionAST, FootnoteItem, LetterUnit
from lanterns.core.tags import book_uses_numeric_fnref
from lanterns.renderers.html_utils import (
    EDITORIAL_SHARED_CSS,
    READER_STRICT_CSP,
    atomic_write_json,
    atomic_write_text,
    fold_diacritics_for_search,
    footnotes_by_block_map,
    format_markdown_block,
    format_markdown_footnote,
    html_lang_dir_attrs,
    index_ast_blocks,
    render_block_stream_html,
    render_footnotes_apparatus_html,
    render_inline_markdown,
    render_optional_links,
    render_pager_slot,
    resolve_has_local_scans,
    unit_lang_attr,
    sanitize_xml_id,
    strip_constrained_tags,
)
from lanterns.renderers.markdown_utils import md_render_block_lines
from lanterns.renderers.render_book_web import (
    READER_JS,
    build_folio_to_page_map,
    build_scan_dialog_html,
    letter_dom_anchor,
    section_filename_stem,
)

_index_blocks_by_id = index_ast_blocks


_letter_header_label = letter_header_label


def _letter_display_title(letter: LetterUnit) -> str:
    return format_unit_title(letter, header_label=_letter_header_label(letter))


def _yaml_quote(value: str | None) -> str:
    if value is None:
        return "null"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    return f'"{escaped}"'


_inline_markdown = render_inline_markdown


def _render_letter_markdown(
    letter: LetterUnit,
    ast: CollectionAST,
    block_lookup: dict[str, BlockIR],
    *,
    allow_legacy_sup: bool = True,
) -> str:
    meta = letter.metadata
    langs_yaml = "[" + ", ".join(_yaml_quote(lang) for lang in meta.languages) + "]"
    lines: list[str] = [
        "---",
        f"letter_id: {_yaml_quote(letter.letter_id)}",
        f"slug: {_yaml_quote(letter.slug)}",
        f"sequence_index: {letter.sequence_index}",
        f"unit_kind: {_yaml_quote(letter.unit_kind)}",
        f"sender: {_yaml_quote(meta.sender_display)}",
        f"recipient: {_yaml_quote(meta.recipient_display)}",
        f"dateline: {_yaml_quote(meta.dateline_plain)}",
        f"date_iso: {_yaml_quote(meta.date_iso)}",
        f"place: {_yaml_quote(meta.place)}",
        f"start_page: {letter.start_page}",
        f"end_page: {letter.end_page}",
        f"start_folio: {_yaml_quote(letter.start_folio)}",
        f"languages: {langs_yaml}",
        f"boundary_confidence: {_yaml_quote(letter.boundary_confidence)}",
        "---",
        "",
    ]

    ltr_fns = {fid: ast.footnotes[fid] for fid in letter.footnote_ids if fid in ast.footnotes}
    fn_by_blk = footnotes_by_block_map(ltr_fns)

    prec_blocks = [block_lookup[bid] for bid in letter.preceding_editorial_block_ids if bid in block_lookup]
    if prec_blocks:
        lines.append("> **Editorial Context**")
        for pblk in prec_blocks:
            md_p = _inline_markdown(pblk.tagged_text, fn_by_blk.get(pblk.block_id), allow_legacy_sup=allow_legacy_sup)
            lines.append(format_markdown_block(md_p, "> ").rstrip("\n"))
        lines.append("")

    lines.extend(
        md_render_block_lines(
            letter.blocks,
            fn_by_blk,
            children=letter.children,
            heading_base=1,
            letter_header_level=1,
            allow_legacy_sup=allow_legacy_sup,
        )
    )

    foll_blocks = [block_lookup[bid] for bid in letter.following_editorial_block_ids if bid in block_lookup]
    if foll_blocks:
        lines.append("> **Editorial Note**")
        for fblk in foll_blocks:
            md_f = _inline_markdown(fblk.tagged_text, fn_by_blk.get(fblk.block_id), allow_legacy_sup=allow_legacy_sup)
            lines.append(format_markdown_block(md_f, "> ").rstrip("\n"))
        lines.append("")

    if ltr_fns:
        lines.append("## Notes\n")
        for fid in letter.footnote_ids:
            if fid in ltr_fns:
                lines.append(
                    format_markdown_footnote(
                        ltr_fns[fid],
                        include_orphan_prefix=True,
                        inner_footnotes_map=fn_by_blk,
                        allow_legacy_sup=allow_legacy_sup,
                    )
                )
        lines.append("")
    return "\n".join(lines)


def _render_editorial_frame_html(
    label: str,
    blocks: list[BlockIR],
    *,
    fn_by_block: dict[str, list[FootnoteItem]],
    ltr_footnotes: dict[str, FootnoteItem],
    ref_registry: dict[str, list[str]],
    seen_page_ids: set[int],
    folio_to_page: dict[str, int],
    proof_href: str | None,
    allow_legacy_sup: bool = True,
) -> str:
    if not blocks:
        return ""
    inner = render_block_stream_html(
        blocks,
        fn_by_block=fn_by_block,
        available_footnotes=ltr_footnotes,
        ref_registry=ref_registry,
        seen_page_ids=seen_page_ids,
        folio_to_page=folio_to_page,
        proof_href_prefix=proof_href,
        heading_base=2,
        allow_legacy_sup=allow_legacy_sup,
    )
    return f'<aside class="editorial-frame-box"><span class="editorial-frame-label">{html.escape(label)}</span>{inner}</aside>'


def _render_standalone_letter_html(
    ast: CollectionAST,
    letter: LetterUnit,
    *,
    prev_letter: LetterUnit | None,
    next_letter: LetterUnit | None,
    sec_stem: str,
    block_lookup: dict[str, BlockIR],
    folio_to_page: dict[str, int],
    has_book_web: bool,
    has_proofing: bool,
    has_local_scans: bool = False,
    allow_legacy_sup: bool = True,
) -> str:
    ltr_footnotes = {fid: ast.footnotes[fid] for fid in letter.footnote_ids if fid in ast.footnotes}
    fn_by_block = footnotes_by_block_map(ltr_footnotes)
    ref_registry: dict[str, list[str]] = {}
    seen_page_ids: set[int] = set()
    proof_href = "../proofing/index.html" if has_proofing else None

    prec_blocks = [block_lookup[bid] for bid in letter.preceding_editorial_block_ids if bid in block_lookup]
    foll_blocks = [block_lookup[bid] for bid in letter.following_editorial_block_ids if bid in block_lookup]

    prec_html = _render_editorial_frame_html(
        "Preceding Editorial Context",
        prec_blocks,
        fn_by_block=fn_by_block,
        ltr_footnotes=ltr_footnotes,
        ref_registry=ref_registry,
        seen_page_ids=seen_page_ids,
        folio_to_page=folio_to_page,
        proof_href=proof_href,
        allow_legacy_sup=allow_legacy_sup,
    )
    letter_body_html = render_block_stream_html(
        letter.blocks,
        fn_by_block=fn_by_block,
        available_footnotes=ltr_footnotes,
        ref_registry=ref_registry,
        seen_page_ids=seen_page_ids,
        folio_to_page=folio_to_page,
        proof_href_prefix=proof_href,
        heading_base=2,
        children=letter.children,
        allow_legacy_sup=allow_legacy_sup,
    )
    foll_html = _render_editorial_frame_html(
        "Following Editorial Note",
        foll_blocks,
        fn_by_block=fn_by_block,
        ltr_footnotes=ltr_footnotes,
        ref_registry=ref_registry,
        seen_page_ids=seen_page_ids,
        folio_to_page=folio_to_page,
        proof_href=proof_href,
        allow_legacy_sup=allow_legacy_sup,
    )
    ui = get_genre_ui(ast.genre)
    unoun = unit_noun(letter.unit_kind)
    all_label = f"All {ui.item_plural}"
    apparatus_html = render_footnotes_apparatus_html(
        letter.footnote_ids,
        ltr_footnotes,
        ref_registry,
        seen_page_ids=seen_page_ids,
        folio_to_page=folio_to_page,
        proof_href_prefix=proof_href,
        heading_label=f"Notes to This {unoun}",
        allow_legacy_sup=allow_legacy_sup,
    )

    display_heading = _letter_display_title(letter)
    book_deep_link = render_optional_links(
        (
            (
                has_book_web,
                f'<a href="../web/sections/{html.escape(sec_stem, quote=True)}.html#{html.escape(letter_dom_anchor(letter.letter_id), quote=True)}">'
                "Read in Complete Book</a>",
            ),
        )
    )
    proof_deep_link = render_optional_links(
        (
            (
                has_proofing,
                f'<a href="../proofing/index.html#page-{letter.start_page}">Verify Source Scan (p. {html.escape(letter.start_folio or str(letter.start_page))})</a>',
            ),
        )
    )
    prev_nav = render_pager_slot(
        f"{prev_letter.slug}.html" if prev_letter else None,
        f"← {unit_noun(prev_letter.unit_kind)} #{prev_letter.sequence_index}" if prev_letter else None,
    )
    next_nav = render_pager_slot(
        f"{next_letter.slug}.html" if next_letter else None,
        f"{unit_noun(next_letter.unit_kind)} #{next_letter.sequence_index} →" if next_letter else None,
    )

    archive_attr = html.escape(ast.archive_id or "", quote=True)
    csp_escaped = html.escape(READER_STRICT_CSP, quote=True)
    has_scan_drawer = bool(has_book_web or ast.archive_id or has_local_scans)
    drawer_html = render_optional_links(((has_scan_drawer, build_scan_dialog_html()),))
    js_src = "../web/reader.js" if has_book_web else "reader.js"
    drawer_js = render_optional_links(((has_scan_drawer, f'<script src="{js_src}" defer></script>'),))
    lang_attrs = html_lang_dir_attrs(ast)

    return f"""<!DOCTYPE html>
<html {lang_attrs}>
<head>
  <meta charset="utf-8" />
  <meta http-equiv="Content-Security-Policy" content="{csp_escaped}" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(display_heading)} — {html.escape(ast.title)}</title>
  <link rel="stylesheet" href="styles.css" />
</head>
<body data-archive-id="{archive_attr}" data-scan-prefix="../proofing/scans" data-has-local-scans="{int(bool(has_local_scans))}">
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <header class="masthead">
    <a class="masthead-brand" href="index.html">{html.escape(ast.title)} · {html.escape(masthead_noun(ast.genre))}</a>
    <nav class="masthead-nav" aria-label="{html.escape(unoun)} header navigation">
      <a href="index.html">{html.escape(all_label)}</a>
      {book_deep_link}
      {proof_deep_link}
    </nav>
  </header>
  <main id="main-content" class="edition-container">
    <article class="reading-column" id="{html.escape(sanitize_xml_id(letter.letter_id, 'letter'), quote=True)}"{unit_lang_attr(letter.metadata.languages[0] if len(letter.metadata.languages) == 1 else "", ast.language)}>
      <div class="letter-meta-bar">
        <span>{html.escape(unoun)} #{letter.sequence_index} · {html.escape(letter.metadata.dateline_plain or f"p. {letter.start_folio or letter.start_page}")}</span>
        <span>Confidence: {html.escape(letter.boundary_confidence)}</span>
      </div>
      <h1 class="block-heading">{html.escape(display_heading)}</h1>
      {prec_html}
      <div class="letter-stream">
        {letter_body_html}
      </div>
      {foll_html}
      {apparatus_html}
      <nav class="pager-nav" aria-label="{html.escape(unoun)} sequence navigation">
        {prev_nav}
        {next_nav}
      </nav>
    </article>
  </main>
  {drawer_html}
  {drawer_js}
</body>
</html>
"""


LETTERS_CATALOG_JS = """/* Paper Lanterns v2 — Safe-DOM Interactive Correspondence Catalog */
(function () {
  "use strict";

  function fold(str) {
    return String(str || "")
      .replace(/[æÆ]/g, "ae")
      .replace(/[œŒ]/g, "oe")
      .replace(/[øØ]/g, "o")
      .replace(/[łŁ]/g, "l")
      .replace(/[đĐ]/g, "d")
      .replace(/ſ/g, "s")
      .replace(/ß/g, "ss")
      .normalize("NFD")
      .replace(/[\\u0300-\\u036f]/g, "")
      .toLowerCase();
  }

  function clearChildren(el) {
    while (el.firstChild) el.removeChild(el.firstChild);
  }

  function populateSelect(selectEl, values, allLabel) {
    if (!selectEl) return;
    clearChildren(selectEl);
    var optAll = document.createElement("option");
    optAll.value = "";
    optAll.textContent = allLabel;
    selectEl.appendChild(optAll);
    values.forEach(function (val) {
      var opt = document.createElement("option");
      opt.value = val;
      opt.textContent = val;
      selectEl.appendChild(opt);
    });
  }

  function uniqueSorted(arr) {
    var seen = {};
    var out = [];
    arr.forEach(function (v) {
      if (v && !seen[v]) {
        seen[v] = true;
        out.push(v);
      }
    });
    return out.sort();
  }

  function formatUnitLinkTitle(item) {
    if (item.display_title) return item.display_title;
    if (item.unit_kind === "diary_entry") {
      return item.dateline || item.header_label || item.date_iso || ("Entry #" + item.sequence_index);
    }
    return (item.sender || item.recipient)
      ? ((item.sender || "—") + " → " + (item.recipient || "—"))
      : (item.header_label || ("Letter #" + item.sequence_index));
  }

  function initCatalog() {
    var tbody = document.getElementById("letters-catalog-tbody");
    var countEl = document.getElementById("letters-count-summary");
    if (!tbody) return;

    var qInput = document.getElementById("filter-query");
    var senderSel = document.getElementById("filter-sender");
    var recSel = document.getElementById("filter-recipient");
    var yearSel = document.getElementById("filter-year");
    var monthSel = document.getElementById("filter-month");
    var placeSel = document.getElementById("filter-place");
    var kindSel = document.getElementById("filter-kind");
    var dateInput = document.getElementById("filter-date");
    var langSel = document.getElementById("filter-language");
    var secSel = document.getElementById("filter-section");

    var letters = [];
    var bookGenre = "epistolary";

    function renderRows() {
      var q = fold(qInput ? qInput.value.trim() : "");
      var sVal = senderSel ? senderSel.value : "";
      var rVal = recSel ? recSel.value : "";
      var yVal = yearSel ? yearSel.value : "";
      var mVal = monthSel ? monthSel.value : "";
      var pVal = placeSel ? placeSel.value : "";
      var kVal = kindSel ? kindSel.value : "";
      var dVal = fold(dateInput ? dateInput.value.trim() : "");
      var lVal = langSel ? langSel.value : "";
      var secVal = secSel ? secSel.value : "";

      var filtered = letters.filter(function (item) {
        if (sVal && item.sender !== sVal) return false;
        if (rVal && item.recipient !== rVal) return false;
        if (yVal && item.year !== yVal) return false;
        if (mVal && item.month !== mVal) return false;
        if (pVal && item.place !== pVal) return false;
        if (kVal && (item.unit_kind || "letter") !== kVal) return false;
        if (secVal && item.section_title !== secVal) return false;
        if (lVal && (item.languages || []).indexOf(lVal) === -1) return false;
        if (dVal && fold((item.dateline || "") + " " + (item.place || "")).indexOf(dVal) === -1) return false;
        if (q && item.search_folded.indexOf(q) === -1) return false;
        return true;
      });

      clearChildren(tbody);
      if (countEl) {
        var noun = bookGenre === "diary" ? "entries" : (bookGenre === "mixed" ? "items" : "letters");
        countEl.textContent = "Showing " + filtered.length + " of " + letters.length + " " + noun;
      }

      filtered.forEach(function (item) {
        var tr = document.createElement("tr");

        var tdSeq = document.createElement("td");
        tdSeq.textContent = String(item.sequence_index);
        tr.appendChild(tdSeq);

        var tdCorr = document.createElement("td");
        var link = document.createElement("a");
        link.setAttribute("href", item.slug + ".html");
        link.textContent = formatUnitLinkTitle(item);
        tdCorr.appendChild(link);
        tr.appendChild(tdCorr);

        var tdDate = document.createElement("td");
        tdDate.textContent = item.dateline || "—";
        tr.appendChild(tdDate);

        var tdLang = document.createElement("td");
        tdLang.textContent = (item.languages || []).join(", ") || "—";
        tr.appendChild(tdLang);

        var tdIncipit = document.createElement("td");
        tdIncipit.textContent = item.incipit || "";
        tr.appendChild(tdIncipit);

        var tdPage = document.createElement("td");
        tdPage.textContent = "p. " + (item.start_folio || String(item.start_page));
        tr.appendChild(tdPage);

        tbody.appendChild(tr);
      });
    }

    fetch("index.json")
      .then(function (res) { return res.json(); })
      .then(function (doc) {
        letters = doc.letters || [];
        bookGenre = doc.genre || "epistolary";
        populateSelect(senderSel, uniqueSorted(letters.map(function (x) { return x.sender; })), "All Senders");
        populateSelect(recSel, uniqueSorted(letters.map(function (x) { return x.recipient; })), "All Recipients");
        populateSelect(yearSel, uniqueSorted(letters.map(function (x) { return x.year; })), "All Years");
        populateSelect(monthSel, uniqueSorted(letters.map(function (x) { return x.month; })), "All Months");
        populateSelect(placeSel, uniqueSorted(letters.map(function (x) { return x.place; })), "All Places");
        populateSelect(kindSel, uniqueSorted(letters.map(function (x) { return x.unit_kind || "letter"; })), "All Kinds");
        var allLangs = [];
        letters.forEach(function (x) {
          (x.languages || []).forEach(function (lg) { allLangs.push(lg); });
        });
        populateSelect(langSel, uniqueSorted(allLangs), "All Scripts");
        populateSelect(secSel, uniqueSorted(letters.map(function (x) { return x.section_title; })), "All Sections");
        renderRows();
      })
      .catch(function () {
        if (countEl) {
          countEl.textContent = "Unable to load interactive index (serve over HTTP to enable dynamic filtering).";
        }
      });

    [qInput, dateInput].forEach(function (el) {
      if (el) el.addEventListener("input", renderRows);
    });
    [senderSel, recSel, yearSel, monthSel, placeSel, kindSel, langSel, secSel].forEach(function (el) {
      if (el) el.addEventListener("change", renderRows);
    });
  }

  document.addEventListener("DOMContentLoaded", initCatalog);
})();
"""


def _render_letters_index_html(ast: CollectionAST, initial_rows_html: str, *, has_book_web: bool, has_proofing: bool) -> str:
    ui = get_genre_ui(ast.genre)
    web_link = render_optional_links(((has_book_web, '<a href="../web/index.html">Complete Book Edition</a>'),))
    proof_link = render_optional_links(((has_proofing, '<a href="../proofing/index.html">Proofing Studio</a>'),))
    lang_attrs = html_lang_dir_attrs(ast)
    cat_title = "Correspondence Catalog" if ui.genre == "epistolary" else ui.catalog_label
    brand_sub = "Individual Letters" if ui.genre == "epistolary" else ui.edition_label
    count_noun = catalog_count_noun(ui.genre)
    col_heading = "Sender → Recipient" if ui.show_correspondents else "Entry / Date"
    corr_filters_html = (
        '      <label>Sender\n        <select id="filter-sender"><option value="">All Senders</option></select>\n      </label>\n'
        '      <label>Recipient\n        <select id="filter-recipient"><option value="">All Recipients</option></select>\n      </label>\n'
        if ui.show_correspondents
        else ""
    )
    kind_filter_html = (
        '      <label>Kind\n        <select id="filter-kind"><option value="">All Kinds</option></select>\n      </label>\n'
        if ui.genre == "mixed"
        else ""
    )
    return f"""<!DOCTYPE html>
<html {lang_attrs}>
<head>
  <meta charset="utf-8" />
  <meta http-equiv="Content-Security-Policy" content="{html.escape(READER_STRICT_CSP, quote=True)}" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>{html.escape(cat_title)} — {html.escape(ast.title)}</title>
  <link rel="stylesheet" href="styles.css" />
</head>
<body>
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <header class="masthead">
    <span class="masthead-brand">{html.escape(ast.title)} · {html.escape(brand_sub)}</span>
    <nav class="masthead-nav" aria-label="{html.escape(cat_title)} navigation">
      {web_link}
      {proof_link}
    </nav>
  </header>
  <main id="main-content" class="edition-container">
    <h1>Interactive {html.escape(cat_title)}</h1>
    <p id="letters-count-summary" class="letters-count-summary">
      {len(ast.letters)} {html.escape(count_noun)} indexed
    </p>
    <div class="catalog-filters" role="search">
      <label>Full-Text / Incipit Search
        <input type="search" id="filter-query" placeholder="Diacritic-insensitive (e.g. Rajput, depot)..." />
      </label>
{corr_filters_html}{kind_filter_html}      <label>Year
        <select id="filter-year"><option value="">All Years</option></select>
      </label>
      <label>Month
        <select id="filter-month"><option value="">All Months</option></select>
      </label>
      <label>Place
        <select id="filter-place"><option value="">All Places</option></select>
      </label>
      <label>Dateline / Date
        <input type="search" id="filter-date" placeholder="Year, place, or date..." />
      </label>
      <label>Script
        <select id="filter-language"><option value="">All Scripts</option></select>
      </label>
      <label>Section
        <select id="filter-section"><option value="">All Sections</option></select>
      </label>
    </div>
    <table class="catalog-table">
      <thead>
        <tr>
          <th scope="col">#</th>
          <th scope="col">{html.escape(col_heading)}</th>
          <th scope="col">Dateline</th>
          <th scope="col">Scripts</th>
          <th scope="col">Incipit</th>
          <th scope="col">Folio</th>
        </tr>
      </thead>
      <tbody id="letters-catalog-tbody">
        {initial_rows_html}
      </tbody>
    </table>
  </main>
  <script src="letters.js" defer></script>
</body>
</html>
"""


def render_letters_edition(
    ast: CollectionAST,
    edition_dir: str | Path,
    *,
    has_book_web: bool = True,
    has_proofing: bool = True,
    has_local_scans: bool | None = None,
) -> dict[str, Any]:
    """Render Individual Online Letters/Entries Edition into `<edition_dir>/<dir_name>/`."""
    ui = get_genre_ui(ast.genre)
    ed_root = Path(edition_dir)
    letters_dir = ed_root / ui.dir_name
    shutil.rmtree(letters_dir, ignore_errors=True)
    letters_dir.mkdir(parents=True, exist_ok=True)
    local_scans_flag = resolve_has_local_scans(ed_root, has_local_scans)

    atomic_write_text(letters_dir / "styles.css", EDITORIAL_SHARED_CSS)
    atomic_write_text(letters_dir / "letters.js", LETTERS_CATALOG_JS)
    if not has_book_web and (ast.archive_id or local_scans_flag):
        atomic_write_text(letters_dir / "reader.js", READER_JS)

    block_lookup = _index_blocks_by_id(ast)
    folio_to_page = build_folio_to_page_map(ast)
    allow_legacy_sup = not book_uses_numeric_fnref(ast.pages)
    sec_by_id = {s.section_id: s for s in ast.sections}

    catalog_records: list[dict[str, Any]] = []
    static_rows: list[str] = []

    for idx, ltr in enumerate(ast.letters):
        prev_ltr = ast.letters[idx - 1] if idx > 0 else None
        next_ltr = ast.letters[idx + 1] if idx + 1 < len(ast.letters) else None
        sec = sec_by_id.get(ltr.section_id)
        sec_stem = section_filename_stem(sec.section_id) if sec is not None else "sec"
        sec_title = sec.title_plain if sec is not None else ltr.section_id

        ltr_html = _render_standalone_letter_html(
            ast,
            ltr,
            prev_letter=prev_ltr,
            next_letter=next_ltr,
            sec_stem=sec_stem,
            block_lookup=block_lookup,
            folio_to_page=folio_to_page,
            has_book_web=has_book_web,
            has_proofing=has_proofing,
            has_local_scans=local_scans_flag,
            allow_legacy_sup=allow_legacy_sup,
        )
        atomic_write_text(letters_dir / f"{ltr.slug}.html", ltr_html)

        ltr_md = _render_letter_markdown(ltr, ast, block_lookup, allow_legacy_sup=allow_legacy_sup)
        atomic_write_text(letters_dir / f"{ltr.slug}.md", ltr_md)

        ltr_fns = [ast.footnotes[fid].model_dump(mode="json") for fid in ltr.footnote_ids if fid in ast.footnotes]
        ltr_json = {
            **ltr.model_dump(mode="json"),
            "footnotes_resolved": ltr_fns,
        }
        atomic_write_json(letters_dir / f"{ltr.slug}.json", ltr_json)

        full_plain = " ".join(strip_constrained_tags(b.tagged_text) for b in ltr.blocks)
        search_haystack = " ".join(
            p
            for p in (
                ltr.metadata.sender_display,
                ltr.metadata.recipient_display,
                ltr.metadata.dateline_plain,
                ltr.metadata.incipit,
                full_plain,
            )
            if p
        )
        hdr_lbl = _letter_header_label(ltr)
        display_title = _letter_display_title(ltr)
        yr, ym = extract_iso_year_month(ltr.metadata.date_iso)
        catalog_records.append(
            {
                "letter_id": ltr.letter_id,
                "slug": ltr.slug,
                "sequence_index": ltr.sequence_index,
                "unit_kind": ltr.unit_kind,
                "section_id": ltr.section_id,
                "section_title": sec_title,
                "display_title": display_title,
                "sender": ltr.metadata.sender_display,
                "recipient": ltr.metadata.recipient_display,
                "header_label": hdr_lbl,
                "dateline": ltr.metadata.dateline_plain,
                "date_iso": ltr.metadata.date_iso or "",
                "year": yr,
                "month": ym,
                "place": ltr.metadata.place or "",
                "languages": ltr.metadata.languages,
                "incipit": ltr.metadata.incipit,
                "start_page": ltr.start_page,
                "end_page": ltr.end_page,
                "start_folio": ltr.start_folio,
                "boundary_confidence": ltr.boundary_confidence,
                "footnote_count": len(ltr_fns),
                "search_folded": fold_diacritics_for_search(search_haystack),
            }
        )
        static_rows.append(
            f"<tr><td>{ltr.sequence_index}</td>"
            f'<td><a href="{html.escape(ltr.slug, quote=True)}.html">'
            f"{html.escape(display_title)}</a></td>"
            f'<td>{html.escape(ltr.metadata.dateline_plain or "—")}</td>'
            f'<td>{html.escape(", ".join(ltr.metadata.languages) or "—")}</td>'
            f"<td>{html.escape(clip_words(ltr.metadata.incipit, 90))}</td>"
            f"<td>p. {html.escape(ltr.start_folio or str(ltr.start_page))}</td></tr>"
        )

    atomic_write_json(
        letters_dir / "index.json",
        {
            "book_id": ast.book_id,
            "title": ast.title,
            "genre": ast.genre,
            "letter_count": len(catalog_records),
            "letters": catalog_records,
        },
    )
    atomic_write_text(
        letters_dir / "index.html",
        _render_letters_index_html(ast, "".join(static_rows), has_book_web=has_book_web, has_proofing=has_proofing),
    )
    return {
        "letters_index": str(letters_dir / "index.html"),
        "letters_json": str(letters_dir / "index.json"),
        "letter_count": len(catalog_records),
    }
