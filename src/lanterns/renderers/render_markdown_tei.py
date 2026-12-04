"""Scholarly Markdown (`markdown/<book_id>.md`) and TEI P5 XML (`tei/<book_id>.tei.xml`) renderers.

ROLE: Export CollectionAST into single-volume Scholarly Markdown and `tei_all.rng`/CMIF-compliant TEI P5 XML.
INPUTS: CollectionAST from lanterns.core.models.
OUTPUTS: markdown/<book_id>.md and tei/<book_id>.tei.xml (tessellated `<div>`s, unified `<opener>`/`<closer>`, CMIF `<correspDesc>`).
INVARIANT: Pure structural projection; zero prose-word regexes; zero `book_id` branching; 100% block & footnote conservation.
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from lanterns.core.display_text import is_valid_calendar_date_iso, parse_bibliographic_contributors
from lanterns.core.genre_ui import archive_imprint_label, colophon_layout_phrase, format_markdown_unit_heading, get_genre_ui
from lanterns.core.models import (
    BlockIR,
    ChildSpan,
    CollectionAST,
    CorrespondentRef,
    FootnoteItem,
    LetterUnit,
    TableCell,
)
from lanterns.core.tags import (
    book_uses_numeric_fnref,
    normalize_note_label,
    split_tagged_lines_balanced,
    split_tagged_paragraphs_balanced,
)
from lanterns.renderers.html_utils import (
    FNREF_TAG_RE,
    RTL_SCRIPT_RUN_RE,
    TEI_TAG_CLOSE,
    TEI_TAG_OPEN,
    alloc_fnref_id,
    atomic_write_text,
    coalesce_continued_blocks_with_map,
    collect_section_footnotes,
    count_redundant_leading_headings,
    fn_anchor_id,
    footnotes_by_block_map,
    index_ast_blocks,
    iter_section_render_units,
    sanitize_xml_id,
    strip_constrained_tags,
    tokenize_tagged_text,
    valid_unit_bcp47_lang,
)
from lanterns.renderers.markdown_utils import md_render_block_lines

_TEI_TEXT_MARKER_RE = re.compile(
    r"\[\[NOTE:([^:\]]+):(?:(\d+):)?([^\]]+)\]\]"
    r"|\[\[(?:FN)?FOLIO:(\d+):([^\]]*)\]\]"
)

_TEI_FRONT_KINDS: frozenset[str] = frozenset({"frontmatter", "front_matter", "toc", "introduction"})
_TEI_BACK_KINDS: frozenset[str] = frozenset({"appendix", "endnotes", "index", "backmatter"})

_SKIP_TYPES: frozenset[str] = frozenset({"running_header", "folio", "scanner_residue", "noise", "footnote"})
_HEAD_TYPES: frozenset[str] = frozenset({"heading", "letter_header"})
_OPENER_TYPES: frozenset[str] = frozenset({"epigraph", "dateline", "salutation", "address_block"})
_DIV_TOP_TYPES: frozenset[str] = _HEAD_TYPES | _OPENER_TYPES | frozenset({"margin_note"})
_CLOSER_TYPES: frozenset[str] = frozenset({"valediction", "signature", "dateline", "address_block"})
_TEI_GLOBAL_TRAIL_TYPES: frozenset[str] = frozenset({"ornamental_break", "margin_note"})
_PS_TRAIL_TYPES: frozenset[str] = frozenset({"postscript", "body", "blockquote", "verse", "editorial"}) | _CLOSER_TYPES | _TEI_GLOBAL_TRAIL_TYPES
_COMMON_TYPES: frozenset[str] = frozenset(
    {
        "body",
        "editorial",
        "blockquote",
        "epigraph",
        "verse",
        "list_item",
        "table_caption",
        "table_row",
        "caption",
        "imprint",
        "toc_entry",
        "index_entry",
    }
)
_OPENER_CLOSER_TAG: dict[str, str] = {
    "dateline": "dateline",
    "salutation": "salute",
    "valediction": "salute",
    "signature": "signed",
}
_TEI_INLINE_MAP: dict[str, dict[str, str]] = {"open": TEI_TAG_OPEN, "close": TEI_TAG_CLOSE}
_PLATE_LABELS: dict[str, str] = {"facsimile_plate": "Facsimile plate", "illustration": "Illustration"}
_CORR_TAG_BY_KIND: dict[str, str] = {"org": "orgName", "person": "persName"}
_UNIT_DIV_TYPE: dict[str, str] = {
    "letter": "letter",
    "diary_entry": "diaryEntry",
    "letter_excerpt": "letter_excerpt",
    "narrative": "narrative",
    "editorial_bridge": "editorial",
    "document": "document",
    "apparatus": "apparatus",
}


@dataclass
class _TeiCtx:
    fn_by_block: dict[str, list[FootnoteItem]]
    available_footnotes: dict[str, FootnoteItem]
    ref_registry: dict[str, list[str]]
    seen_pb_pages: set[int]
    used_ids: set[str]
    allow_legacy_sup: bool = True


@dataclass(frozen=True)
class _FloatingItem:
    xml: str


_DivItem = BlockIR | _FloatingItem


def corresp_xml_id(letter_id: str) -> str:
    """Return canonical `<correspDesc xml:id="letter-...">` identifier."""
    raw = letter_id.strip()
    return sanitize_xml_id(raw if raw.startswith("letter-") else f"letter-{raw}", "letter")


def render_scholarly_markdown(ast: CollectionAST, edition_dir: str | Path) -> dict[str, Any]:
    """Render single-volume Scholarly Markdown into `<edition_dir>/markdown/<book_id>.md`."""
    from lanterns.renderers.html_utils import format_markdown_footnote

    md_dir = Path(edition_dir) / "markdown"
    md_dir.mkdir(parents=True, exist_ok=True)
    out_path = md_dir / f"{ast.book_id}.md"

    block_lookup = index_ast_blocks(ast)
    fn_by_block = footnotes_by_block_map(ast.footnotes)
    allow_legacy_sup = not book_uses_numeric_fnref(ast.pages)
    emitted_fn_ids: set[str] = set()

    ui = get_genre_ui(ast.genre)
    lines: list[str] = [
        f"# {' '.join(ast.title.split())}",
        "",
        f"- **Author / Editor**: {ast.author_or_editor or 'Public Domain'}",
        f"- **Year**: {ast.year or 'n.d.'}",
        f"- **{ui.item_plural}**: {len(ast.letters)}",
        f"- **Pages**: {ast.total_pages}",
        "",
    ]

    for sec in ast.sections:
        lines.append(f"## {' '.join(sec.title_plain.split())}\n")
        for upage in sorted(sec.unavailable_pages):
            lines.append(f"> **[Page {upage} unavailable — inspect source scan]**\n")
        sec_fn_ids, sec_fns = collect_section_footnotes(sec, ast)
        for u_idx, (ukind, ublks, lu, su) in enumerate(iter_section_render_units(sec, ast, block_lookup)):
            u_children = lu.children if lu is not None else (su.children if su is not None else ())
            if ukind in {"letter", "diary_entry"} and lu is not None:
                lines.append(f"{format_markdown_unit_heading(lu)}\n")
                lines.extend(
                    md_render_block_lines(
                        ublks,
                        fn_by_block,
                        children=list(u_children),
                        heading_base=3,
                        letter_header_level=4,
                        allow_legacy_sup=allow_legacy_sup,
                    )
                )
            elif ublks:
                lines.extend(
                    md_render_block_lines(
                        ublks,
                        fn_by_block,
                        children=list(u_children),
                        leading_section_title=sec.title_plain if u_idx == 0 else "",
                        heading_base=2,
                        letter_header_level=3,
                        allow_legacy_sup=allow_legacy_sup,
                    )
                )

        unemitted_sec_fns = [fid for fid in sec_fn_ids if fid in sec_fns and fid not in emitted_fn_ids]
        if unemitted_sec_fns:
            lines.append("### Notes\n")
            for fid in unemitted_sec_fns:
                emitted_fn_ids.add(fid)
                lines.append(
                    format_markdown_footnote(
                        sec_fns[fid],
                        inner_footnotes_map=fn_by_block,
                        allow_legacy_sup=allow_legacy_sup,
                    )
                )
            lines.append("")

    atomic_write_text(out_path, "\n".join(lines).rstrip() + "\n")
    return {"markdown_path": str(out_path)}


def _unique_xml_id(candidate: str, used_ids: set[str]) -> str:
    clean = sanitize_xml_id(candidate, "id")
    if clean not in used_ids:
        used_ids.add(clean)
        return clean
    seq = 2
    while f"{clean}-{seq}" in used_ids:
        seq += 1
    final = f"{clean}-{seq}"
    used_ids.add(final)
    return final


def _tei_pb_if_needed(blk: BlockIR, seen_pb_pages: set[int], used_ids: set[str]) -> str:
    if blk.page_number in seen_pb_pages:
        return ""
    seen_pb_pages.add(blk.page_number)
    page_id = _unique_xml_id(f"page-{blk.page_number}", used_ids)
    fol_esc = html.escape(blk.printed_folio or str(blk.page_number), quote=True)
    return f'<pb xml:id="{page_id}" n="{fol_esc}"/>'


def _escape_rtl_tei(raw: str) -> str:
    if not RTL_SCRIPT_RUN_RE.search(raw):
        return html.escape(raw, quote=False)
    out: list[str] = []
    pos = 0
    for m in RTL_SCRIPT_RUN_RE.finditer(raw):
        if m.start() > pos:
            out.append(html.escape(raw[pos : m.start()], quote=False))
        seg = m.group(0)
        lang_tag = "und-Hebr" if any("\u0590" <= ch <= "\u05FF" for ch in seg) else "und-Arab"
        out.append(f'<foreign xml:lang="{lang_tag}">{html.escape(seg, quote=False)}</foreign>')
        pos = m.end()
    if pos < len(raw):
        out.append(html.escape(raw[pos:], quote=False))
    return "".join(out)


def _tei_escape_chunk(chunk: str, ctx: _TeiCtx) -> str:
    out: list[str] = []
    last = 0
    for match in _TEI_TEXT_MARKER_RE.finditer(chunk):
        if match.start() > last:
            out.append(_escape_rtl_tei(chunk[last : match.start()]))
        last = match.end()
        if match.group(1) is not None:
            fn_id, lbl = match.group(1), match.group(3)
            if fn_id in ctx.available_footnotes:
                tid = html.escape(fn_anchor_id(fn_id), quote=True)
                rid = html.escape(alloc_fnref_id(fn_id, ctx.ref_registry), quote=True)
                out.append(f'<ref xml:id="{rid}" type="noteref" target="#{tid}">{html.escape(lbl, quote=False)}</ref>')
            else:
                out.append(f'<hi rend="sup">{html.escape(lbl, quote=False)}</hi>')
        else:
            pnum = int(match.group(4))
            fol = html.escape(match.group(5) or str(pnum), quote=True)
            id_attr = ""
            if pnum not in ctx.seen_pb_pages:
                ctx.seen_pb_pages.add(pnum)
                pid = _unique_xml_id(f"page-{pnum}", ctx.used_ids)
                id_attr = f' xml:id="{pid}"'
            out.append(f'<pb{id_attr} n="{fol}"/>')
    if last < len(chunk):
        out.append(_escape_rtl_tei(chunk[last:]))
    return "".join(out)


def _build_tei_callout_queue(block_footnotes: list[FootnoteItem] | None) -> dict[str, list[FootnoteItem]]:
    queue: dict[str, list[FootnoteItem]] = {}
    for fn in block_footnotes or []:
        queue.setdefault(normalize_note_label(fn.label), []).append(fn)
    return queue


def _render_tei_inline(
    tagged_text: str,
    block_footnotes: list[FootnoteItem] | None = None,
    ctx: _TeiCtx | None = None,
    *,
    callout_queue: dict[str, list[FootnoteItem]] | None = None,
    available_footnotes: dict[str, FootnoteItem] | None = None,
    ref_registry: dict[str, list[str]] | None = None,
    seen_pb_pages: set[int] | None = None,
    preserve_lb: bool = False,
    allow_legacy_sup: bool | None = None,
) -> str:
    active_ctx = ctx or _TeiCtx(
        fn_by_block={},
        available_footnotes=available_footnotes or {},
        ref_registry={} if ref_registry is None else ref_registry,
        seen_pb_pages=set() if seen_pb_pages is None else seen_pb_pages,
        used_ids=set(),
    )
    queue = callout_queue if callout_queue is not None else _build_tei_callout_queue(block_footnotes)
    base_legacy = active_ctx.allow_legacy_sup if allow_legacy_sup is None else allow_legacy_sup
    eff_legacy = bool(base_legacy or (queue and "<fnref>" not in tagged_text))

    def _one_line(line_txt: str) -> str:
        tokens = tokenize_tagged_text(line_txt)
        parts: list[str] = []
        idx = 0
        while idx < len(tokens):
            kind, val = tokens[idx]
            is_fn = (
                kind == "open"
                and (val == "fnref" or (eff_legacy and val == "sup"))
                and idx + 2 < len(tokens)
                and tokens[idx + 1][0] == "text"
                and tokens[idx + 2] == ("close", val)
            )
            bucket = queue.get(normalize_note_label(tokens[idx + 1][1])) if is_fn else None
            if bucket:
                fn = bucket.pop(0) if len(bucket) > 1 else bucket[0]
                tid = html.escape(fn_anchor_id(fn.footnote_id), quote=True)
                rid = html.escape(alloc_fnref_id(fn.footnote_id, active_ctx.ref_registry), quote=True)
                parts.append(f'<ref xml:id="{rid}" type="noteref" target="#{tid}">{html.escape(tokens[idx + 1][1], quote=False)}</ref>')
                idx += 3
                continue
            parts.append(_TEI_INLINE_MAP[kind][val] if kind in _TEI_INLINE_MAP else _tei_escape_chunk(val, active_ctx))
            idx += 1
        return "".join(parts)

    if preserve_lb and "\n" in tagged_text:
        return "<lb/>".join(_one_line(ln) for ln in split_tagged_lines_balanced(tagged_text))
    return _one_line(tagged_text)


def _rend_attr(val: str) -> str:
    return "" if val in {"", "left"} else f' rend="{html.escape(val, quote=True)}"'


def _render_tei_address(blk: BlockIR, ctx: _TeiCtx) -> str:
    fns = ctx.fn_by_block.get(blk.block_id)
    raw_lines = [ln for ln in split_tagged_lines_balanced(blk.tagged_text) if ln.strip()] or [blk.tagged_text]
    addr_lines = "".join(f"<addrLine>{_render_tei_inline(ln, fns, ctx)}</addrLine>" for ln in raw_lines)
    return f"<address>{addr_lines}</address>"


def _render_opener_or_closer_item(blk: BlockIR, ctx: _TeiCtx) -> str:
    pb = _tei_pb_if_needed(blk, ctx.seen_pb_pages, ctx.used_ids)
    rend = _rend_attr(blk.alignment)
    if blk.type == "address_block":
        return f"{pb}{_render_tei_address(blk, ctx)}"
    if blk.type == "epigraph":
        inner = _render_tei_inline(blk.tagged_text, ctx.fn_by_block.get(blk.block_id), ctx, preserve_lb=blk.line_breaks_preserved)
        return f"{pb}<epigraph><p{rend}>{inner}</p></epigraph>"
    tag = _OPENER_CLOSER_TAG[blk.type]
    inner = _render_tei_inline(blk.tagged_text, ctx.fn_by_block.get(blk.block_id), ctx, preserve_lb=True)
    return f"{pb}<{tag}{rend}>{inner}</{tag}>"


def _render_tei_verse(blk: BlockIR, pb: str, rend: str, ctx: _TeiCtx) -> str:
    fns = ctx.fn_by_block.get(blk.block_id)
    stanzas: list[list[str]] = [[]]
    for ln in split_tagged_lines_balanced(blk.tagged_text):
        if ln.strip():
            stanzas[-1].append(ln)
        elif stanzas[-1]:
            stanzas.append([])
    clean_stanzas = [st for st in stanzas if st] or [[blk.tagged_text]]
    if len(clean_stanzas) == 1:
        l_xml = "".join(f"<l>{_render_tei_inline(ln, fns, ctx)}</l>" for ln in clean_stanzas[0])
        return f"{pb}<lg{rend}>{l_xml}</lg>"
    stanzas_xml = "".join(
        '<lg type="stanza">' + "".join(f"<l>{_render_tei_inline(ln, fns, ctx)}</l>" for ln in st) + "</lg>"
        for st in clean_stanzas
    )
    return f"{pb}<lg{rend}>{stanzas_xml}</lg>"


def _render_tei_common_single(blk: BlockIR, ctx: _TeiCtx) -> str:
    pb = _tei_pb_if_needed(blk, ctx.seen_pb_pages, ctx.used_ids)
    rend = _rend_attr(blk.alignment)
    fns = ctx.fn_by_block.get(blk.block_id)
    if blk.type == "ornamental_break":
        return f'{pb}<milestone unit="section" rend="ornament"/>'
    if blk.type == "margin_note":
        return f'{pb}<note place="margin">{_render_tei_inline(blk.tagged_text, fns, ctx)}</note>'
    if blk.type == "verse":
        return _render_tei_verse(blk, pb, rend, ctx)
    if blk.type in _PLATE_LABELS:
        inner = _render_tei_inline(blk.tagged_text, fns, ctx)
        fallback = html.escape(f"{blk.type} on p. {blk.printed_folio or blk.page_number}")
        if "<unclear>" in inner:
            return f'{pb}<figure type="{blk.type}"><figDesc>{fallback}</figDesc><ab>{inner}</ab></figure>'
        desc = f"{fallback}{inner}" if not FNREF_TAG_RE.sub("", blk.tagged_text).strip() else inner
        return f'{pb}<figure type="{blk.type}"><figDesc>{desc}</figDesc></figure>'
    preserve_lb = blk.line_breaks_preserved or blk.type in {"dateline", "salutation", "valediction", "signature", "address_block"}
    inner = _render_tei_inline(blk.tagged_text, fns, ctx, preserve_lb=preserve_lb)
    if blk.type in {"blockquote", "epigraph"}:
        return f"{pb}<quote><p{rend}>{inner}</p></quote>"
    p_rend = _rend_attr(blk.alignment if blk.type in {"body", "editorial"} else blk.type)
    return f"{pb}<p{p_rend}>{inner}</p>"


def _render_tei_list(items: list[_DivItem], start: int, ctx: _TeiCtx) -> tuple[str, int]:
    first = items[start]
    assert isinstance(first, BlockIR)
    list_pb = _tei_pb_if_needed(first, ctx.seen_pb_pages, ctx.used_ids)
    li_xml: list[str] = []
    idx = start
    while idx < len(items) and isinstance(items[idx], BlockIR) and items[idx].type == "list_item":  # type: ignore[union-attr]
        cur = items[idx]
        assert isinstance(cur, BlockIR)
        ipb = _tei_pb_if_needed(cur, ctx.seen_pb_pages, ctx.used_ids)
        li_xml.append(
            f"{ipb}<item>{_render_tei_inline(cur.tagged_text, ctx.fn_by_block.get(cur.block_id), ctx, preserve_lb=cur.line_breaks_preserved)}</item>"
        )
        idx += 1
    return f"{list_pb}<list>{''.join(li_xml)}</list>", idx


def _format_tei_cell(cell: TableCell, callout_queue: dict[str, list[FootnoteItem]], ctx: _TeiCtx) -> str:
    cols_attr = f' cols="{cell.colspan}"' if cell.colspan > 1 else ""
    rows_attr = f' rows="{cell.rowspan}"' if cell.rowspan > 1 else ""
    inner = _render_tei_inline(cell.text, None, ctx, callout_queue=callout_queue, preserve_lb=("\n" in cell.text))
    return f"<cell{cols_attr}{rows_attr}>{inner}</cell>"


def _render_tei_table(items: list[_DivItem], start: int, ctx: _TeiCtx) -> tuple[str, int]:
    first = items[start]
    assert isinstance(first, BlockIR)
    tbl_pb = _tei_pb_if_needed(first, ctx.seen_pb_pages, ctx.used_ids)
    head_xml = ""
    idx = start
    if first.type == "table_caption":
        head_xml = f"<head>{_render_tei_inline(first.tagged_text, ctx.fn_by_block.get(first.block_id), ctx)}</head>"
        idx += 1
    rows_xml: list[str] = []
    max_cols = 1
    while idx < len(items) and isinstance(items[idx], BlockIR) and items[idx].type == "table_row":  # type: ignore[union-attr]
        rblk = items[idx]
        assert isinstance(rblk, BlockIR)
        rpb = _tei_pb_if_needed(rblk, ctx.seen_pb_pages, ctx.used_ids)
        cells = list(rblk.cells) if rblk.cells else [TableCell(text=p.strip()) for p in rblk.tagged_text.split("|")]
        max_cols = max(max_cols, sum(max(1, c.colspan) for c in cells))
        row_queue = _build_tei_callout_queue(ctx.fn_by_block.get(rblk.block_id))
        c_xml = "".join(_format_tei_cell(c, row_queue, ctx) for c in cells)
        role_attr = ' role="label"' if rblk.table_role == "header" else ""
        rows_xml.append(f"{rpb}<row{role_attr}>{c_xml}</row>")
        idx += 1
    if not rows_xml:
        return _render_tei_common_single(first, ctx), start + 1
    return f'{tbl_pb}<table cols="{max_cols}" rows="{len(rows_xml)}">{head_xml}{"".join(rows_xml)}</table>', idx


def _render_tei_common_stream(items: list[_DivItem], ctx: _TeiCtx) -> list[str]:
    out: list[str] = []
    idx = 0
    while idx < len(items):
        cur = items[idx]
        if isinstance(cur, _FloatingItem):
            out.append(cur.xml)
            idx += 1
        elif cur.type == "list_item":
            xml, idx = _render_tei_list(items, idx, ctx)
            out.append(xml)
        elif cur.type in {"table_caption", "table_row"}:
            xml, idx = _render_tei_table(items, idx, ctx)
            out.append(xml)
        else:
            out.append(_render_tei_common_single(cur, ctx))
            idx += 1
    return out


def _item_is_common(item: _DivItem) -> bool:
    return isinstance(item, _FloatingItem) or item.type in _COMMON_TYPES


def _find_postscript_start(items: list[_DivItem], top_end: int) -> int:
    for idx in range(top_end, len(items)):
        cur = items[idx]
        if isinstance(cur, BlockIR) and cur.type == "postscript":
            tail_ok = all(isinstance(it, BlockIR) and it.type in _PS_TRAIL_TYPES for it in items[idx:])
            if tail_ok and any(_item_is_common(it) for it in items[top_end:idx]):
                return idx
    return len(items)


def _partition_div_indices(items: list[_DivItem]) -> tuple[int, int, int, int]:
    has_common = any(_item_is_common(it) for it in items)
    top_end = 0
    top_allowed = _DIV_TOP_TYPES if has_common else _HEAD_TYPES
    while top_end < len(items) and isinstance(items[top_end], BlockIR) and items[top_end].type in top_allowed:
        top_end += 1
    if not has_common:
        return top_end, len(items), len(items), len(items)

    ps_start = _find_postscript_start(items, top_end)
    tail_trail = ps_start
    while (
        tail_trail > top_end
        and isinstance(items[tail_trail - 1], BlockIR)
        and items[tail_trail - 1].type in _TEI_GLOBAL_TRAIL_TYPES
    ):
        tail_trail -= 1
    bot_start = tail_trail
    while (
        bot_start > top_end
        and isinstance(items[bot_start - 1], BlockIR)
        and items[bot_start - 1].type in _CLOSER_TYPES
        and any(_item_is_common(it) for it in items[top_end : bot_start - 1])
    ):
        bot_start -= 1
    return top_end, bot_start, tail_trail, ps_start


def _render_tei_top_items(top_items: list[_DivItem], ctx: _TeiCtx) -> list[str]:
    out: list[str] = []
    opener_buf: list[BlockIR] = []

    def _flush_opener() -> None:
        if opener_buf:
            op_inner = "".join(_render_opener_or_closer_item(it, ctx) for it in opener_buf)
            out.append(f"<opener>{op_inner}</opener>")
            opener_buf.clear()

    for it in top_items:
        assert isinstance(it, BlockIR)
        if it.type in _OPENER_TYPES:
            opener_buf.append(it)
            continue
        _flush_opener()
        pb = _tei_pb_if_needed(it, ctx.seen_pb_pages, ctx.used_ids)
        if it.type == "margin_note":
            out.append(f'{pb}<note place="margin">{_render_tei_inline(it.tagged_text, ctx.fn_by_block.get(it.block_id), ctx)}</note>')
        else:
            rend = _rend_attr(it.alignment)
            head_txt = _render_tei_inline(
                it.tagged_text,
                ctx.fn_by_block.get(it.block_id),
                ctx,
                preserve_lb=it.line_breaks_preserved,
            )
            out.append(f"{pb}<head{rend}>{head_txt}</head>")
    _flush_opener()
    return out


def _render_tei_postscript(ps_items: list[_DivItem], ctx: _TeiCtx) -> str:
    trail_start = len(ps_items)
    while (
        trail_start > 1
        and isinstance(ps_items[trail_start - 1], BlockIR)
        and ps_items[trail_start - 1].type in _TEI_GLOBAL_TRAIL_TYPES
    ):
        trail_start -= 1
    c_start = trail_start
    while c_start > 1 and isinstance(ps_items[c_start - 1], BlockIR) and ps_items[c_start - 1].type in _CLOSER_TYPES:
        c_start -= 1
    body_parts = _render_tei_common_stream(ps_items[:c_start], ctx)
    closer_xml = ""
    if c_start < trail_start:
        c_inner = "".join(_render_opener_or_closer_item(it, ctx) for it in ps_items[c_start:trail_start] if isinstance(it, BlockIR))
        closer_xml = f"<closer>{c_inner}</closer>"
    trail_parts = _render_tei_common_stream(ps_items[trail_start:], ctx) if trail_start < len(ps_items) else []
    return f"<postscript>{''.join(body_parts)}{closer_xml}{''.join(trail_parts)}</postscript>"


def _enclosure_front_xml(ch: ChildSpan, inner_blocks: list[BlockIR] | None = None) -> str:
    bits: list[str] = []
    if ch.title:
        title_norm = " ".join(ch.title.split()).casefold()
        head_norms = {
            " ".join(strip_constrained_tags(b.tagged_text).split()).casefold()
            for b in (inner_blocks or ())
            if b.type in _HEAD_TYPES
        }
        if title_norm not in head_norms:
            bits.append(ch.title)
    senders = ", ".join(r.name for r in ch.senders if r.name)
    if senders:
        bits.append(f"From {senders}")
    recipients = ", ".join(r.name for r in ch.recipients if r.name)
    if recipients:
        bits.append(f"To {recipients}")
    if ch.place:
        bits.append(ch.place)
    if ch.date_raw or ch.date_iso:
        bits.append(ch.date_raw or ch.date_iso or "")
    if not bits:
        return ""
    return f'<front><div type="enclosure_metadata"><p>{html.escape(" · ".join(bits))}</p></div></front>'


def _splice_child_spans(
    visible: list[BlockIR],
    children: list[ChildSpan],
    ctx: _TeiCtx,
    id_remap: dict[str, str] | None = None,
) -> list[_DivItem]:
    if not children:
        return list(visible)
    remap = id_remap or {}
    span_by_start: dict[str, tuple[ChildSpan, set[str]]] = {}
    claimed: set[str] = set()
    vis_ids = {b.block_id for b in visible}
    for ch in children:
        mapped = list(dict.fromkeys(remap.get(bid, bid) for bid in ch.block_ids))
        c_ids = [bid for bid in mapped if bid in vis_ids and bid not in claimed]
        if c_ids and len(c_ids) < len(visible):
            span_by_start[c_ids[0]] = (ch, set(c_ids))
            claimed.update(c_ids)

    items: list[_DivItem] = []
    idx = 0
    while idx < len(visible):
        spec = span_by_start.get(visible[idx].block_id)
        if spec is None:
            items.append(visible[idx])
            idx += 1
            continue
        ch, cset = spec
        c_blks: list[BlockIR] = []
        while idx < len(visible) and visible[idx].block_id in cset:
            c_blks.append(visible[idx])
            idx += 1
        inner = _render_tei_div_blocks(c_blks, [], ctx)
        front_xml = _enclosure_front_xml(ch, inner_blocks=c_blks)
        items.append(
            _FloatingItem(
                f'<floatingText type="{html.escape(ch.kind, quote=True)}">{front_xml}<body><div>{inner}</div></body></floatingText>'
            )
        )
    return items


def _render_tei_div_blocks(blocks: list[BlockIR], children: list[ChildSpan], ctx: _TeiCtx) -> str:
    saved_fns = ctx.fn_by_block
    coalesced, merged_fns, id_remap = coalesce_continued_blocks_with_map(blocks, saved_fns)
    ctx.fn_by_block = merged_fns
    visible = [b for b in coalesced if b.type not in _SKIP_TYPES]
    if not visible:
        ctx.fn_by_block = saved_fns
        return ""

    items = _splice_child_spans(visible, children, ctx, id_remap=id_remap)
    top_end, bot_start, tail_trail, ps_start = _partition_div_indices(items)

    out = _render_tei_top_items(items[:top_end], ctx)
    out.extend(_render_tei_common_stream(items[top_end:bot_start], ctx))

    if tail_trail > bot_start:
        cl_inner = "".join(_render_opener_or_closer_item(it, ctx) for it in items[bot_start:tail_trail] if isinstance(it, BlockIR))
        out.append(f"<closer>{cl_inner}</closer>")

    if ps_start > tail_trail:
        out.extend(_render_tei_common_stream(items[tail_trail:ps_start], ctx))

    if ps_start < len(items):
        out.append(_render_tei_postscript(items[ps_start:], ctx))

    ctx.fn_by_block = saved_fns
    return "\n".join(out)


def _format_corresp_refs(refs: list[CorrespondentRef], fallback_display: str | None) -> list[str]:
    valid = [r for r in refs if r.name.strip() and r.name.strip().casefold() != "unknown"]
    if valid:
        return [
            f"<{_CORR_TAG_BY_KIND.get(r.kind, 'persName')}>{html.escape(r.name.strip())}</{_CORR_TAG_BY_KIND.get(r.kind, 'persName')}>"
            for r in valid
        ]
    disp = (fallback_display or "").strip()
    return [f"<persName>{html.escape(disp)}</persName>"] if (disp and disp.casefold() != "unknown") else []


def _format_corresp_sent_action(ltr: LetterUnit) -> str:
    meta = ltr.metadata
    parts = _format_corresp_refs(meta.senders, meta.sender_display)
    place = (meta.place or "").strip()
    if place:
        parts.append(f"<placeName>{html.escape(place)}</placeName>")
    iso = (meta.date_iso or "").strip()
    date_attr = "when-iso" if iso.startswith("0000") else "when"
    when_attr = f' {date_attr}="{iso}"' if is_valid_calendar_date_iso(iso) else ""
    date_txt = (meta.dateline_plain or iso).strip()
    if place and date_txt.startswith(place):
        date_txt = date_txt[len(place) :].lstrip(" ,.;—-")
    if not date_txt and when_attr:
        date_txt = iso
    if date_txt and (when_attr or any(ch.isdigit() for ch in date_txt)):
        parts.append(f"<date{when_attr}>{html.escape(date_txt)}</date>")
    return f'        <correspAction type="sent">{"".join(parts)}</correspAction>' if parts else ""


def _build_corresp_descriptions(letters: list[LetterUnit], used_ids: set[str]) -> tuple[str, dict[str, str]]:
    id_map: dict[str, str] = {}
    descs: list[str] = []
    for ltr in letters:
        cid = _unique_xml_id(corresp_xml_id(ltr.letter_id), used_ids)
        id_map[ltr.letter_id] = cid
        sent_xml = _format_corresp_sent_action(ltr)
        rec_refs = _format_corresp_refs(ltr.metadata.recipients, ltr.metadata.recipient_display)
        rec_xml = f'        <correspAction type="received">{"".join(rec_refs)}</correspAction>' if rec_refs else ""
        body_lines = [ln for ln in (sent_xml, rec_xml) if ln] or ["        <note>Correspondents unrecorded in source</note>"]
        descs.append(f'      <correspDesc xml:id="{html.escape(cid, quote=True)}">\n' + "\n".join(body_lines) + "\n      </correspDesc>")
    return "\n".join(descs), id_map


def _render_tei_footnote(fn: FootnoteItem, nid: str, ctx: _TeiCtx) -> str:
    n_attr = html.escape(fn.label or "*", quote=True)
    paras = split_tagged_paragraphs_balanced(fn.tagged_text)
    orphan = f"[Unlinked note, p. {html.escape(fn.origin_folio or str(fn.origin_page))}] " if fn.is_orphan else ""
    inner_fns = [f for bid in fn.block_ids for f in ctx.fn_by_block.get(bid, ()) if f.footnote_id != fn.footnote_id]
    fn_queue = _build_tei_callout_queue(inner_fns)
    p_xml = "".join(
        f"<p>{orphan if i == 0 else ''}{_render_tei_inline(p_txt, None, ctx, callout_queue=fn_queue, preserve_lb=True)}</p>"
        for i, p_txt in enumerate(paras)
    )
    return f'<note place="foot" xml:id="{html.escape(nid, quote=True)}" n="{n_attr}">{p_xml}</note>'


def _tei_unit_lang_attr(unit_lang: str | None, book_lang: str | None) -> str:
    clean = valid_unit_bcp47_lang(unit_lang, book_lang)
    if not clean:
        return ""
    return f' xml:lang="{html.escape(clean, quote=True)}"'


def _render_tei_div_attr_lang(lu: LetterUnit | None, su: Any, book_lang: str | None) -> str:
    if lu is not None:
        raw = lu.metadata.languages[0] if len(lu.metadata.languages) == 1 else ""
    else:
        raw = su.language if su is not None else ""
    return _tei_unit_lang_attr(raw, book_lang)


def _prepend_diary_dateline(inner: str, ukind: str, lu: LetterUnit | None, su: Any) -> str:
    raw_iso = lu.metadata.date_iso if lu is not None else getattr(su, "date_iso", None)
    clean = str(raw_iso).strip() if raw_iso else ""
    if ukind != "diary_entry" or not is_valid_calendar_date_iso(clean):
        return inner
    date_attr = "when-iso" if clean.startswith("0000") else "when"
    return f'<dateline><date {date_attr}="{clean}"/></dateline>\n{inner}'


def _render_tei_section(
    sec: Any,
    ast: CollectionAST,
    block_lookup: dict[str, BlockIR],
    corresp_id_by_letter: dict[str, str],
    emitted_fn_ids: set[str],
    ctx: _TeiCtx,
) -> str:
    sec_xml_id = _unique_xml_id(f"sec-{sec.section_id}", ctx.used_ids)
    sec_children: list[str] = [f"<head>{html.escape(sec.title_plain)}</head>"]

    unavail_sorted = sorted(p for p in sec.unavailable_pages if p not in ctx.seen_pb_pages)
    unavail_idx = 0

    for u_idx, (ukind, raw_blks, lu, su) in enumerate(iter_section_render_units(sec, ast, block_lookup)):
        first_page = raw_blks[0].page_number if raw_blks else sec.end_page + 1
        while unavail_idx < len(unavail_sorted) and unavail_sorted[unavail_idx] <= first_page:
            upage = unavail_sorted[unavail_idx]
            ctx.seen_pb_pages.add(upage)
            gap_id = _unique_xml_id(f"page-{upage}", ctx.used_ids)
            sec_children.append(f'<pb xml:id="{gap_id}" n="{upage}"/><gap reason="unavailable" unit="page" quantity="1"/>')
            unavail_idx += 1

        skip_n = count_redundant_leading_headings(raw_blks, sec.title_plain) if (u_idx == 0 and lu is None) else 0
        if skip_n > 0 and raw_blks:
            pb0 = _tei_pb_if_needed(raw_blks[0], ctx.seen_pb_pages, ctx.used_ids)
            if pb0:
                sec_children.append(pb0)
        ublks = raw_blks[skip_n:]
        if lu is not None:
            u_children = lu.children
        elif su is not None:
            u_children = su.children
        else:
            u_children = []
        inner = _render_tei_div_blocks(ublks, list(u_children), ctx)
        if not inner:
            continue
        lang_a = _render_tei_div_attr_lang(lu, su, ast.language)
        if lu is not None and lu.letter_id in corresp_id_by_letter:
            cid = corresp_id_by_letter[lu.letter_id]
            div_id = _unique_xml_id(f"div-{cid}", ctx.used_ids)
            sec_children.append(f'<div xml:id="{html.escape(div_id, quote=True)}" type="letter" corresp="#{html.escape(cid, quote=True)}"{lang_a}>\n{inner}\n</div>')
        else:
            div_type = _UNIT_DIV_TYPE.get(ukind, "narrative")
            base_id = su.unit_id if su is not None else f"{sec.section_id}-u{u_idx + 1}"
            div_id = _unique_xml_id(f"div-{base_id}", ctx.used_ids)
            dated_inner = _prepend_diary_dateline(inner, ukind, lu, su)
            sec_children.append(f'<div xml:id="{html.escape(div_id, quote=True)}" type="{div_type}"{lang_a}>\n{dated_inner}\n</div>')

    while unavail_idx < len(unavail_sorted):
        upage = unavail_sorted[unavail_idx]
        ctx.seen_pb_pages.add(upage)
        gap_id = _unique_xml_id(f"page-{upage}", ctx.used_ids)
        sec_children.append(f'<pb xml:id="{gap_id}" n="{upage}"/><gap reason="unavailable" unit="page" quantity="1"/>')
        unavail_idx += 1

    sec_fn_order, _ = collect_section_footnotes(sec, ast)
    notes_xml: list[str] = []
    for fid in sec_fn_order:
        if fid not in emitted_fn_ids and fid in ast.footnotes:
            emitted_fn_ids.add(fid)
            fn = ast.footnotes[fid]
            nid = _unique_xml_id(fn_anchor_id(fn.footnote_id), ctx.used_ids)
            notes_xml.append(_render_tei_footnote(fn, nid, ctx))
    if notes_xml:
        notes_div_id = _unique_xml_id(f"notes-{sec.section_id}", ctx.used_ids)
        sec_children.append(f'<div xml:id="{html.escape(notes_div_id, quote=True)}" type="notes"><head>Notes</head>\n' + "\n".join(notes_xml) + "\n</div>")

    return f'<div xml:id="{html.escape(sec_xml_id, quote=True)}" type="{html.escape(sec.kind, quote=True)}">\n' + "\n".join(sec_children) + "\n</div>"


def _partition_tei_text_divisions(
    section_pairs: list[tuple[Any, str]],
    orphan_div: str | None,
) -> tuple[list[str], list[str], list[str]]:
    f_idx = 0
    while f_idx < len(section_pairs) and section_pairs[f_idx][0].kind in _TEI_FRONT_KINDS:
        f_idx += 1
    b_idx = len(section_pairs)
    while b_idx > f_idx and section_pairs[b_idx - 1][0].kind in _TEI_BACK_KINDS:
        b_idx -= 1
    mid = [div for _, div in section_pairs[f_idx:b_idx]]
    if not mid:
        all_divs = [div for _, div in section_pairs]
        if orphan_div:
            all_divs.append(orphan_div)
        return [], all_divs, []
    front_divs = [div for _, div in section_pairs[:f_idx]]
    back_divs = [div for _, div in section_pairs[b_idx:]]
    if orphan_div:
        back_divs.append(orphan_div)
    return front_divs, mid, back_divs


def _tei_contributors_xml(ast: CollectionAST) -> str:
    contribs = parse_bibliographic_contributors(
        ast.author_or_editor,
        getattr(ast, "authors", ()),
        getattr(ast, "translators", ()),
    )
    if not contribs:
        return "<author>Public Domain</author>"
    role_tags = {
        "aut": lambda n: f"<author>{html.escape(n)}</author>",
        "edt": lambda n: f"<editor>{html.escape(n)}</editor>",
        "trl": lambda n: f"<respStmt><resp>Translator</resp><name>{html.escape(n)}</name></respStmt>",
        "com": lambda n: f"<respStmt><resp>Compiler</resp><name>{html.escape(n)}</name></respStmt>",
        "aui": lambda n: f"<respStmt><resp>Introduction</resp><name>{html.escape(n)}</name></respStmt>",
    }
    ordered = sorted(contribs, key=lambda pair: {"aut": 0, "edt": 1}.get(pair[1], 2))
    return "\n        ".join(role_tags.get(r, role_tags["aut"])(n) for n, r in ordered)


def render_tei_edition(ast: CollectionAST, edition_dir: str | Path) -> dict[str, Any]:
    """Render `CollectionAST` into `tei_all.rng`-valid TEI P5 XML at `<edition_dir>/tei/<book_id>.tei.xml`."""
    tei_dir = Path(edition_dir) / "tei"
    tei_dir.mkdir(parents=True, exist_ok=True)
    out_path = tei_dir / f"{ast.book_id}.tei.xml"

    used_ids: set[str] = set()
    corresp_xml, corresp_id_by_letter = _build_corresp_descriptions(
        [lu for lu in ast.letters if lu.unit_kind == "letter"], used_ids
    )
    block_lookup = index_ast_blocks(ast)
    ctx = _TeiCtx(
        fn_by_block=footnotes_by_block_map(ast.footnotes),
        available_footnotes=ast.footnotes,
        ref_registry={},
        seen_pb_pages=set(),
        used_ids=used_ids,
        allow_legacy_sup=not book_uses_numeric_fnref(ast.pages),
    )
    emitted_fn_ids: set[str] = set()

    section_pairs = [
        (sec, _render_tei_section(sec, ast, block_lookup, corresp_id_by_letter, emitted_fn_ids, ctx))
        for sec in ast.sections
    ]
    orphan_notes = [
        _render_tei_footnote(fn, _unique_xml_id(fn_anchor_id(fid), used_ids), ctx)
        for fid, fn in ast.footnotes.items()
        if fid not in emitted_fn_ids
    ]
    orphan_div: str | None = None
    if orphan_notes:
        app_id = _unique_xml_id("notes-unlinked", used_ids)
        orphan_div = f'<div xml:id="{app_id}" type="notes"><head>Unlinked Notes</head>\n' + "\n".join(orphan_notes) + "\n</div>"

    front_divs, body_divs, back_divs = _partition_tei_text_divisions(section_pairs, orphan_div)
    front_block = ("\n    <front>\n      " + "\n      ".join(front_divs) + "\n    </front>") if front_divs else ""
    body_xml = "\n      ".join(body_divs) or "<div><p>Empty edition</p></div>"
    back_block = ("\n    <back>\n      " + "\n      ".join(back_divs) + "\n    </back>") if back_divs else ""
    lang_esc = html.escape(ast.language or "en", quote=True)
    author_el = _tei_contributors_xml(ast)
    date_el = f"<date>{ast.year or 'Public Domain'}</date>"
    imprint_val = getattr(ast, "imprint", "") or getattr(ast, "publisher", "")
    imprint_el = f"\n          <publisher>{html.escape(imprint_val)}</publisher>" if imprint_val else ""
    archive_el = (
        f'\n          <idno type="URI">https://archive.org/details/{html.escape(ast.archive_id)}</idno>'
        if ast.archive_id
        else ""
    )
    profile_block = f"\n    <profileDesc>\n{corresp_xml}\n    </profileDesc>" if corresp_xml else ""

    tei_doc = f"""<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0" xml:lang="{lang_esc}">
  <teiHeader>
    <fileDesc>
      <titleStmt>
        <title>{html.escape(ast.title)}</title>
        {author_el}
      </titleStmt>
      <publicationStmt>
        <publisher>{html.escape(archive_imprint_label(ast.genre))}</publisher>
        <idno type="book_id">{html.escape(ast.book_id)}</idno>
        <availability status="free"><p>CC BY 4.0 (https://creativecommons.org/licenses/by/4.0/)</p></availability>
      </publicationStmt>
      <sourceDesc>
        <bibl>
          <title>{html.escape(ast.title)}</title>{imprint_el}
          {date_el}{archive_el}
        </bibl>
      </sourceDesc>
    </fileDesc>
    <encodingDesc>
      <editorialDecl>
        <p>Diplomatic archival transcription preserving historical orthography, diacritics, {html.escape(colophon_layout_phrase(ast.genre))}, and footnotes.</p>
      </editorialDecl>
    </encodingDesc>{profile_block}
  </teiHeader>
  <text>{front_block}
    <body>
      {body_xml}
    </body>{back_block}
  </text>
</TEI>
"""
    ET.fromstring(tei_doc.encode("utf-8"))
    atomic_write_text(out_path, tei_doc)
    return {"tei_path": str(out_path), "corresp_count": len(corresp_id_by_letter)}


def render_markdown_and_tei(ast: CollectionAST, edition_dir: str | Path) -> dict[str, Any]:
    """Render both Scholarly Markdown and Archival TEI P5 XML."""
    md_res = render_scholarly_markdown(ast, edition_dir)
    tei_res = render_tei_edition(ast, edition_dir)
    return {**md_res, **tei_res}
