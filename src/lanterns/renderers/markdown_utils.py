"""Shared Scholarly & Individual-Letter Markdown block, table, and enclosure rendering helpers.

ROLE: Render CommonMark-valid tables (with rowspan/colspan carryovers), ChildSpan enclosures, headings, and lists.
INPUTS: BlockIR streams, footnote maps, and optional ChildSpan slices.
OUTPUTS: Clean Markdown line lists shared identically between `render_markdown_tei` and `render_letters`.
INVARIANT: Zero NL content-word regexes; zero `book_id` branching; deterministic structural routing.
"""

from __future__ import annotations

from lanterns.core.models import BlockIR, ChildSpan, FootnoteItem
from lanterns.renderers.html_utils import (
    FNREF_TAG_RE,
    build_md_callout_queue,
    coalesce_continued_blocks_with_map,
    count_redundant_leading_headings,
    format_markdown_block,
    render_inline_markdown,
    strip_constrained_tags,
)

_SKIP_MD_TYPES: frozenset[str] = frozenset({"running_header", "folio", "scanner_residue", "noise", "footnote"})
_PLATE_MD_LABELS: dict[str, str] = {"facsimile_plate": "Facsimile plate", "illustration": "Illustration"}


def _consume_pending_rowspan(row: list[str], col: int, pending: dict[int, int]) -> int:
    while pending.get(col, 0) > 0:
        row.append("")
        rem = pending[col] - 1
        if rem > 0:
            pending[col] = rem
        else:
            pending.pop(col, None)
        col += 1
    return col


def _drain_remaining_rowspans(row: list[str], col: int, pending: dict[int, int]) -> None:
    if not pending:
        return
    max_p = max(pending)
    while col <= max_p:
        row.append("")
        rem = pending.get(col, 0) - 1
        if rem > 0:
            pending[col] = rem
        else:
            pending.pop(col, None)
        col += 1


def md_render_table_group(
    blocks: list[BlockIR],
    start_idx: int,
    fn_by_block: dict[str, list[FootnoteItem]],
    *,
    allow_legacy_sup: bool = True,
) -> tuple[list[str], int]:
    """Render a caption + contiguous `table_row` run into a CommonMark pipe table honoring spans and header roles."""
    out: list[str] = []
    idx = start_idx
    if blocks[idx].type == "table_caption":
        cap = blocks[idx]
        cap_md = " ".join(
            render_inline_markdown(cap.tagged_text, fn_by_block.get(cap.block_id), allow_legacy_sup=allow_legacy_sup).split()
        )
        out.append(f"**{cap_md}**\n")
        idx += 1
    rows: list[list[str]] = []
    row_roles: list[str] = []
    first_row_role: str | None = None
    pending: dict[int, int] = {}
    while idx < len(blocks) and blocks[idx].type == "table_row":
        rblk = blocks[idx]
        role = rblk.table_role or "data"
        if first_row_role is None:
            first_row_role = role
        row_roles.append(role)
        cell_specs = (
            [(c.text, max(1, c.colspan), max(1, c.rowspan)) for c in rblk.cells]
            if rblk.cells
            else [(p, 1, 1) for p in rblk.tagged_text.split("|")]
        )
        row_queue = build_md_callout_queue(fn_by_block.get(rblk.block_id))
        row: list[str] = []
        col = 0
        for raw_txt, cspan, rspan in cell_specs:
            col = _consume_pending_rowspan(row, col, pending)
            rendered = (
                render_inline_markdown(raw_txt, callout_queue=row_queue, allow_legacy_sup=allow_legacy_sup)
                .replace("\n", " ")
                .replace("|", "\\|")
                .strip()
            )
            row.append(rendered)
            if cspan > 1:
                row.extend([""] * (cspan - 1))
            if rspan > 1:
                pending.update({col + off: rspan - 1 for off in range(cspan)})
            col += cspan
        _drain_remaining_rowspans(row, col, pending)
        rows.append(row)
        idx += 1
    if rows:
        if len(rows) == 1 and first_row_role == "header":
            label = " — ".join(c for c in rows[0] if c)
            if label:
                out.extend([f"**{label}**", ""])
            return out, idx
        width = max(len(r) for r in rows)
        padded = [r + [""] * (width - len(r)) for r in rows]
        sep = "| " + " | ".join("---" for _ in range(width)) + " |"
        if first_row_role == "header":
            hdr_row = padded[0]
            out.extend(["| " + " | ".join(hdr_row) + " |", sep])
            out.extend(
                "| " + " | ".join(r) + " |"
                for r_idx, r in enumerate(padded[1:], start=1)
                if not (row_roles[r_idx] == "header" and r == hdr_row)
            )
        else:
            blank_hdr = "| " + " | ".join("" for _ in range(width)) + " |"
            out.extend([blank_hdr, sep])
            out.extend("| " + " | ".join(r) + " |" for r in padded)
        out.append("")
    return out, idx


def _md_block_prefix(
    blk: BlockIR,
    *,
    heading_base: int,
    letter_header_level: int,
    inside_quote: bool = False,
) -> str:
    if blk.type == "letter_header":
        return "#" * min(6, letter_header_level) + " "
    if blk.type == "heading":
        return "#" * min(6, heading_base + max(1, blk.heading_level or 1)) + " "
    if inside_quote and blk.type in {"blockquote", "epigraph"}:
        return ""
    return {"blockquote": "> ", "epigraph": "> "}.get(blk.type, "")


def _render_md_single_block(
    blk: BlockIR,
    fn_by_block: dict[str, list[FootnoteItem]],
    *,
    heading_base: int,
    letter_header_level: int,
    allow_legacy_sup: bool,
    inside_quote: bool = False,
) -> str:
    txt = render_inline_markdown(blk.tagged_text, fn_by_block.get(blk.block_id), allow_legacy_sup=allow_legacy_sup)
    if blk.type == "list_item":
        cont_sep = "  \n  " if blk.line_breaks_preserved else "\n  "
        return f"- {cont_sep.join(txt.split(chr(10)))}"
    if blk.type == "ornamental_break":
        return "* * *\n"
    if blk.type == "margin_note":
        return f"> *[Margin: {txt.replace(chr(10), ' ')}]*\n"
    if blk.type in _PLATE_MD_LABELS and not FNREF_TAG_RE.sub("", blk.tagged_text).strip():
        return f"*[{_PLATE_MD_LABELS[blk.type]}, p. {blk.printed_folio or blk.page_number}]*{txt.strip()}\n"
    prefix = _md_block_prefix(
        blk,
        heading_base=heading_base,
        letter_header_level=letter_header_level,
        inside_quote=inside_quote,
    )
    if blk.alignment == "cascading" and "\n" in txt:
        casc_lines = [ln.strip() for ln in txt.split("\n") if ln.strip()]
        txt = "\n".join(f"{'\u00a0' * (4 * min(5, i))}{ln}" for i, ln in enumerate(casc_lines))
        return format_markdown_block(txt, prefix, preserve_line_breaks=True)
    return format_markdown_block(
        txt,
        prefix,
        preserve_line_breaks=blk.line_breaks_preserved or blk.type == "verse",
    )


def _index_child_spans(
    visible: list[BlockIR],
    children: list[ChildSpan],
    id_remap: dict[str, str],
) -> dict[str, tuple[ChildSpan, set[str]]]:
    span_by_start: dict[str, tuple[ChildSpan, set[str]]] = {}
    claimed: set[str] = set()
    vis_ids = {b.block_id for b in visible}
    for ch in children:
        mapped = list(dict.fromkeys(id_remap.get(bid, bid) for bid in ch.block_ids))
        c_ids = [bid for bid in mapped if bid in vis_ids and bid not in claimed]
        if c_ids and len(c_ids) < len(visible):
            span_by_start[c_ids[0]] = (ch, set(c_ids))
            claimed.update(c_ids)
    return span_by_start


def _escape_md_banner(text: str) -> str:
    for ch in ("\\", "[", "]", "*"):
        text = text.replace(ch, f"\\{ch}")
    return text


def _render_child_span_md(
    ch: ChildSpan,
    c_blks: list[BlockIR],
    merged_fns: dict[str, list[FootnoteItem]],
    *,
    heading_base: int,
    letter_header_level: int,
    allow_legacy_sup: bool,
) -> list[str]:
    title = (ch.title or "").strip()
    head_norms = {
        " ".join(strip_constrained_tags(b.tagged_text).split()).casefold()
        for b in c_blks
        if b.type in {"heading", "letter_header"}
    }
    show_title = bool(title) and " ".join(title.split()).casefold() not in head_norms
    kind_esc = _escape_md_banner(ch.kind)
    quoted: list[str] = [f"> **[{kind_esc}: {_escape_md_banner(title)}]**", ">"] if show_title else []
    inner = md_render_block_lines(
        c_blks,
        merged_fns,
        heading_base=min(5, heading_base + 1),
        letter_header_level=min(6, letter_header_level + 1),
        allow_legacy_sup=allow_legacy_sup,
        inside_quote=True,
    )
    for item_ln in inner:
        for sub_ln in item_ln.split("\n"):
            quoted.append(f"> {sub_ln}" if sub_ln else ">")
    while len(quoted) > 1 and quoted[-1] == ">":
        quoted.pop()
    if quoted:
        quoted.append("")
    return quoted


def md_render_block_lines(
    blocks: list[BlockIR],
    fn_by_block: dict[str, list[FootnoteItem]],
    *,
    children: list[ChildSpan] | None = None,
    leading_section_title: str = "",
    heading_base: int = 2,
    letter_header_level: int = 3,
    allow_legacy_sup: bool = True,
    inside_quote: bool = False,
) -> list[str]:
    """Render coalesced `BlockIR`s into Markdown lines, wrapping any `ChildSpan` enclosures cleanly."""
    merged, merged_fns, id_remap = coalesce_continued_blocks_with_map(blocks, fn_by_block, include_folio_tokens=False)
    visible = [b for b in merged if b.type not in _SKIP_MD_TYPES]
    skip_n = count_redundant_leading_headings(visible, leading_section_title)
    visible = visible[skip_n:]
    span_by_start = _index_child_spans(visible, list(children or ()), id_remap)
    lines: list[str] = []
    idx = 0
    seen_first_lh = False
    while idx < len(visible):
        spec = span_by_start.get(visible[idx].block_id)
        if spec is not None:
            ch, cset = spec
            c_blks: list[BlockIR] = []
            while idx < len(visible) and visible[idx].block_id in cset:
                c_blks.append(visible[idx])
                idx += 1
            lines.extend(
                _render_child_span_md(
                    ch,
                    c_blks,
                    merged_fns,
                    heading_base=heading_base,
                    letter_header_level=letter_header_level,
                    allow_legacy_sup=allow_legacy_sup,
                )
            )
            continue
        blk = visible[idx]
        if blk.type in {"table_caption", "table_row"}:
            tbl_lines, idx = md_render_table_group(visible, idx, merged_fns, allow_legacy_sup=allow_legacy_sup)
            lines.extend(tbl_lines)
            continue
        lh_lvl = letter_header_level + (1 if (seen_first_lh and letter_header_level == 1) else 0)
        if blk.type == "letter_header":
            seen_first_lh = True
        lines.append(
            _render_md_single_block(
                blk,
                merged_fns,
                heading_base=heading_base,
                letter_header_level=lh_lvl,
                allow_legacy_sup=allow_legacy_sup,
                inside_quote=inside_quote,
            )
        )
        idx += 1
    return lines
