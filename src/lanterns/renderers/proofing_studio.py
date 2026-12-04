"""Distributed Proofreaders (P1 -> P2) Static Community Proofing Studio (`proofing/`).

ROLE: Emit a safe-DOM, strict-CSP static proofreading bundle with IIIF/offline scan zoom, bbox sync, and P1->P2 sign-off.
INPUTS: CollectionAST, optional proof_ledger dict, optional run_dir/source_pdf for local scan bundling.
OUTPUTS: proofing/{index.html, styles.css, app.js, manifest.json, pages/pNNNN.json, scans/*}.
INVARIANT: Safe DOM (createElement/textContent only); strict CSP; P2 verifier != P1 reviewer.
"""

from __future__ import annotations

import hashlib
import html
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from lanterns.core.models import BlockIR, CollectionAST, PageIR
from lanterns.extraction.pdf_ingest import bundle_local_scans, collect_existing_local_scans
from lanterns.renderers.html_utils import atomic_write_json, atomic_write_text, html_lang_dir_attrs
from lanterns.source.archive_org import build_iiif_page_url

DIACRITIC_PALETTE: tuple[str, ...] = (
    "ā", "ī", "ū", "ṛ", "ṝ", "ḷ", "ṭ", "ḍ", "ṇ", "ś", "ṣ", "ṃ", "ḥ", "ṅ", "ñ",
    "Ā", "Ī", "Ū", "Ṛ", "Ṭ", "Ḍ", "Ṇ", "Ś", "Ṣ", "Ṅ", "Ñ",
    "á", "é", "í", "ó", "ú", "à", "è", "ù", "â", "ê", "î", "ô", "û", "ä", "ö", "ü", "ß", "ç",
    "æ", "Æ", "œ", "Œ", "ſ", "ḥ", "ẓ", "ġ", "ʿ", "ʾ", "—", "–", "†", "‡", "§", "‖", "¶",
)

STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data: https://iiif.archive.org https://archive.org https://*.archive.org; "
    "connect-src 'self' https://iiif.archive.org; "
    "font-src 'self'; "
    "base-uri 'self'; "
    "form-action 'self'"
)


def _build_proofing_csp(relay_url: str = "") -> str:
    parts = urlsplit(relay_url.strip()) if relay_url else None
    origin = (
        f" {parts.scheme}://{parts.netloc}"
        if (parts and parts.scheme in {"http", "https"} and parts.netloc)
        else ""
    )
    return STRICT_CSP.replace(
        "connect-src 'self' https://iiif.archive.org;",
        f"connect-src 'self' https://iiif.archive.org{origin};",
    )


def compute_page_blocks_sha256(blocks: list[BlockIR]) -> str:
    """Compute canonical SHA-256 matching `epistolary.corrections.compute_page_text_sha256`."""
    lines = [
        f"{b.type}:{b.alignment}:{b.epistolary_transition}:{b.tagged_text}"
        for b in blocks
        if b.type not in {"scanner_residue", "noise"}
    ]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


_collect_existing_local_scans = collect_existing_local_scans


def _bundle_local_scans(
    ast: CollectionAST,
    scans_dir: Path,
    *,
    run_dir: Path | None,
    source_pdf: Path | None,
    overwrite: bool = False,
) -> dict[int, str]:
    return bundle_local_scans(
        {p.page_number for p in ast.pages},
        ast.total_pages,
        scans_dir,
        run_dir=run_dir,
        source_pdf=source_pdf,
        image_format="webp",
        overwrite=overwrite,
    )


_CRITICAL_FN_CODES: frozenset[str] = frozenset({"unmatched_callout", "unlinked_footnote", "footnote_parity"})


def _unit_missing_metadata(ltr: dict[str, Any]) -> bool:
    if ltr.get("unit_kind") == "diary_entry":
        return not bool(ltr.get("dateline"))
    return not (ltr.get("sender") and ltr.get("recipient") and ltr.get("dateline"))


def _page_queue_metrics(
    page: PageIR,
    page_findings: list[dict[str, Any]],
    page_letters: list[dict[str, Any]],
) -> dict[str, Any]:
    blocker_c = sum(1 for f in page_findings if f.get("severity") == "blocker")
    warning_c = sum(1 for f in page_findings if f.get("severity") == "warning")
    info_c = sum(1 for f in page_findings if f.get("severity") not in {"blocker", "warning"})
    crit_fn_c = sum(1 for f in page_findings if f.get("severity") == "blocker" or f.get("code") in _CRITICAL_FN_CODES)
    unclear_c = max(
        sum(b.tagged_text.count("<unclear>") for b in page.blocks),
        sum(1 for f in page_findings if f.get("code") == "unclear_span"),
    )
    missing_meta = any(
        ltr.get("is_start", True) and _unit_missing_metadata(ltr)
        for ltr in page_letters
    )
    return {
        "blocker_count": blocker_c,
        "warning_count": warning_c,
        "info_count": info_c,
        "critical_fn_count": crit_fn_c,
        "unclear_count": unclear_c,
        "missing_metadata": missing_meta,
    }


def _build_page_shard(
    page: PageIR,
    *,
    page_letters: list[dict[str, Any]],
    page_findings: list[dict[str, Any]],
    ledger_entry: dict[str, Any],
    local_scan: str | None,
    archive_id: str | None,
    applied_correction_ids: list[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    pnum = page.page_number
    iiif_url = build_iiif_page_url(archive_id, max(0, pnum - 1), width=1600) if archive_id else None
    iiif_alt = (
        build_iiif_page_url(archive_id, max(0, pnum - 1), use_iiif_endpoint=True)
        if archive_id
        else None
    )
    primary_scan = local_scan or iiif_url or f"scans/page_{pnum:04d}.png"
    fallback_scan = (iiif_url if local_scan else iiif_alt) if archive_id else None
    archive_details_url = f"https://archive.org/details/{archive_id}/page/n{max(0, pnum - 1)}" if archive_id else None

    status = str(ledger_entry.get("status") or "unproofed")
    is_human = str(ledger_entry.get("signoff_method") or "human") == "human" and status in {"p1_proofed", "verified"}
    p1_rev = (
        (ledger_entry.get("p1_reviewer_id") or (ledger_entry.get("reviewer") if status == "p1_proofed" else None))
        if is_human
        else None
    )
    p2_ver = ledger_entry.get("p2_verifier_id") if (is_human and status == "verified") else None
    text_sha = compute_page_blocks_sha256(page.blocks)

    blocks_json = [
        {
            "block_id": blk.block_id,
            "reading_order": blk.reading_order,
            "type": blk.type,
            "alignment": blk.alignment,
            "epistolary_transition": blk.epistolary_transition,
            "line_breaks_preserved": blk.line_breaks_preserved,
            "note_label": blk.note_label,
            "heading_level": blk.heading_level,
            "continues_from_prev": blk.continues_from_prev,
            "continues_to_next": blk.continues_to_next,
            "table_role": blk.table_role,
            "cells": [{"text": c.text, "colspan": c.colspan, "rowspan": c.rowspan} for c in (blk.cells or [])],
            "bbox": blk.bbox,
            "tagged_text": blk.tagged_text,
            "plain_text": blk.plain_text,
        }
        for blk in page.blocks
    ]

    shard = {
        "page_number": pnum,
        "printed_folio": page.printed_folio or str(pnum),
        "version": int(ledger_entry.get("version") or 0),
        "failed_closed": page.failed_closed,
        "failure_reason": page.failure_reason,
        "source_page_sha256": page.source_page_sha256,
        "page_text_sha256": text_sha,
        "proof_status": status,
        "p1_reviewer": p1_rev,
        "p2_verifier": p2_ver,
        "scan_url": primary_scan,
        "fallback_scan_url": fallback_scan,
        "archive_details_url": archive_details_url,
        "findings": page_findings,
        "letters_on_page": page_letters,
        "applied_correction_ids": sorted(applied_correction_ids or []),
        "blocks": blocks_json,
    }
    metrics = _page_queue_metrics(page, page_findings, page_letters)
    summary = {
        "page_number": pnum,
        "folio": page.printed_folio or str(pnum),
        "proof_status": status,
        "p1_reviewer": p1_rev,
        "p2_verifier": p2_ver,
        "hotspot_count": len(page_findings),
        **metrics,
    }
    return shard, summary


PROOFING_CSS = """/* Paper Lanterns v2 — Safe-DOM Distributed Proofreaders Studio */
:root {
  --paper: #faf7f2;
  --panel: #f2ece2;
  --card: #fffdf9;
  --ink: #1a1816;
  --muted: #6f675e;
  --accent: #6e242b;
  --verified: #1f5c3a;
  --p1: #8a5a14;
  --border: rgba(26, 24, 22, 0.18);
  --serif: "EB Garamond", Georgia, serif;
  --sans: "IBM Plex Sans", -apple-system, BlinkMacSystemFont, sans-serif;
  --mono: "IBM Plex Mono", ui-monospace, monospace;
}

* { box-sizing: border-box; }
body { margin: 0; background: var(--paper); color: var(--ink); font-family: var(--sans); font-size: 14px; }

.studio-topbar {
  display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
  gap: 0.6rem 1rem; padding: 0.65rem 1.2rem; background: var(--panel); border-bottom: 1px solid var(--border);
}
.studio-brand { font-family: var(--serif); font-size: 1.15rem; font-weight: 600; }
.studio-controls { display: flex; flex-wrap: wrap; gap: 0.45rem; align-items: center; }

button, select, input {
  font-family: var(--sans); font-size: 0.82rem; padding: 0.35rem 0.6rem;
  border: 1px solid var(--border); background: var(--card); color: var(--ink);
}
button { cursor: pointer; }
button:hover { border-color: var(--accent); color: var(--accent); }
button.primary-btn { background: var(--accent); color: #fff; border-color: var(--accent); font-weight: 600; }
:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.is-hidden { display: none; }
.finding-jump-btn { width: 100%; text-align: left; cursor: pointer; display: block; border-radius: 0; }
.diff-toggle-wrap { display: inline-flex; align-items: center; gap: 0.25rem; font-size: 0.78rem; margin-left: auto; }
.p2-diff-box {
  margin-top: 0.35rem; padding: 0.35rem 0.55rem; background: var(--panel); border-left: 3px solid var(--p1);
  font-family: var(--mono); font-size: 0.75rem; white-space: pre-wrap;
}
.workbench-drawer {
  border-bottom: 1px solid var(--border); background: var(--card); max-height: 36vh; overflow: auto; padding: 0.7rem 1.2rem;
}
.workbench-table { width: 100%; border-collapse: collapse; font-size: 0.8rem; }
.workbench-table th, .workbench-table td { border-bottom: 1px solid var(--border); padding: 0.3rem 0.45rem; text-align: left; }
.epistolary-letter-row { display: flex; flex-wrap: wrap; gap: 0.35rem; align-items: center; margin-bottom: 0.4rem; }
.epistolary-meta-input { flex: 1 1 8rem; font-size: 0.78rem; }

.studio-grid {
  display: grid; grid-template-columns: 1fr 1fr; height: calc(100vh - 3.3rem);
}
@media (max-width: 900px) {
  .studio-grid { grid-template-columns: 1fr; height: auto; }
}

.scan-pane {
  display: flex; flex-direction: column; border-right: 1px solid var(--border); background: #262320; color: #f5f0e8; overflow: hidden;
}
.scan-toolbar {
  display: flex; justify-content: space-between; align-items: center; padding: 0.45rem 0.8rem;
  background: #1d1b18; border-bottom: 1px solid rgba(255,255,255,0.12); font-size: 0.78rem;
}
.scan-scroll { flex: 1; overflow: auto; padding: 0.75rem; position: relative; }
.scan-stage { position: relative; display: inline-block; transform-origin: top left; }
.scan-stage.zoom-100 { width: 100%; }
.scan-stage.zoom-150 { width: 150%; }
.scan-stage.zoom-200 { width: 200%; }
.scan-stage.zoom-275 { width: 275%; }
.scan-stage img { display: block; width: 100%; height: auto; }
.bbox-overlay {
  position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none;
}
.bbox-rect {
  fill: rgba(110, 36, 43, 0.16); stroke: #d93848; stroke-width: 4; vector-effect: non-scaling-stroke;
}
.bbox-hidden { display: none; }

.editor-pane {
  display: flex; flex-direction: column; overflow: hidden; background: var(--paper);
}
.palette-bar {
  display: flex; flex-wrap: wrap; gap: 0.25rem; padding: 0.45rem 0.8rem;
  background: var(--panel); border-bottom: 1px solid var(--border);
}
.palette-bar button { padding: 0.2rem 0.42rem; font-family: var(--serif); font-size: 0.92rem; }

.editor-scroll { flex: 1; overflow-y: auto; padding: 0.9rem 1.1rem; }

.status-banner {
  padding: 0.55rem 0.8rem; margin-bottom: 0.8rem; border-left: 3px solid var(--accent);
  background: var(--panel); font-size: 0.82rem;
}
.status-verified { border-left-color: var(--verified); }
.status-p1 { border-left-color: var(--p1); }

.block-card {
  border: 1px solid var(--border); background: var(--card); padding: 0.65rem 0.75rem; margin-bottom: 0.7rem;
}
.block-card.active-card { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); }
.block-card-head {
  display: flex; flex-wrap: wrap; justify-content: space-between; gap: 0.4rem; margin-bottom: 0.45rem; font-size: 0.76rem; color: var(--muted);
}
.note-label-input { width: 5.5rem; }
.block-textarea {
  width: 100%; min-height: 4.2rem; font-family: var(--serif); font-size: 1.05rem; line-height: 1.5;
  padding: 0.45rem; border: 1px solid var(--border); background: #fff; color: var(--ink); resize: vertical;
}
.block-ops-bar { display: flex; flex-wrap: wrap; gap: 0.35rem; margin-top: 0.35rem; align-items: center; }
.block-dropped { opacity: 0.55; border-style: dashed; }
.table-cells-grid { display: flex; flex-wrap: wrap; gap: 0.35rem; margin-bottom: 0.4rem; }
.table-cell-input { flex: 1 1 8rem; font-family: var(--serif); }
.forbid-split-wrap { display: inline-flex; align-items: center; gap: 0.25rem; font-size: 0.78rem; color: var(--muted); }
.scan-error-box {
  margin-top: 0.65rem; padding: 0.55rem 0.75rem; background: #3b2424; color: #f8e9e4;
  border: 1px solid #d93848; font-size: 0.82rem; display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: center;
}
.scan-error-box.is-hidden { display: none; }
.scan-error-link { color: #ffd49c; text-decoration: underline; }

.epistolary-panel, .signoff-panel {
  border-top: 1px solid var(--border); padding: 0.75rem 1.1rem; background: var(--panel);
}
.panel-title { font-weight: 600; font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.06em; margin: 0 0 0.5rem; }
.signoff-row { display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: center; }
.feedback-msg { margin-top: 0.45rem; font-size: 0.8rem; color: var(--accent); font-weight: 600; }
"""


PROOFING_JS = """/* Paper Lanterns v2 — Safe-DOM Distributed Proofreaders (P1 -> P2) Studio */
(function () {
  "use strict";

  var state = {
    manifest: null,
    workbenches: null,
    currentPage: 1,
    lastHotspotPage: null,
    shard: null,
    baseBlocks: [],
    preP1Blocks: [],
    workingBlocks: [],
    p1Proposal: null,
    p2DiffOnly: false,
    activeBbox: null,
    cropped: false,
    activeBlockIndex: -1,
    activeTextarea: null,
    textareasByBlock: {},
    editsByBlock: {},
    letterMetaEdits: {},
    dirty: false,
    structuralOps: [],
    priorRelayCorrections: [],
    droppedBlocks: {},
    forceSplits: {},
    forbidSplits: {},
    leaseToken: null,
    baseVersion: 0,
    zoomIndex: 0
  };
  var ZOOM_CLASSES = ["zoom-100", "zoom-150", "zoom-200", "zoom-275"];

  function hasUnsavedChanges() {
    return Boolean(state.dirty || state.structuralOps.length > 0 || Object.keys(state.letterMetaEdits).length > 0);
  }

  function cloneBlock(b) {
    return {
      block_id: b.block_id,
      reading_order: b.reading_order,
      type: b.type,
      alignment: b.alignment,
      epistolary_transition: b.epistolary_transition,
      line_breaks_preserved: Boolean(b.line_breaks_preserved),
      note_label: b.note_label || null,
      heading_level: b.heading_level || null,
      continues_from_prev: Boolean(b.continues_from_prev),
      continues_to_next: Boolean(b.continues_to_next),
      table_role: b.table_role || null,
      cells: Array.isArray(b.cells) ? b.cells.map(function (c) {
        return { text: String(c.text || ""), colspan: Number(c.colspan || 1), rowspan: Number(c.rowspan || 1) };
      }) : [],
      bbox: Array.isArray(b.bbox) ? b.bbox.slice() : [0, 0, 1000, 1000],
      tagged_text: String(b.tagged_text || ""),
      plain_text: String(b.plain_text || "")
    };
  }

  function cloneBlocks(list) {
    return (Array.isArray(list) ? list : []).map(cloneBlock);
  }

  function stripSimpleTags(s) {
    return String(s || "").replace(/<\\/?(i|b|sc|fnref|sup|sub|unclear)>/g, "");
  }

  function applyCorrectionOpToBlocks(blocks, corr) {
    var next = cloneBlocks(blocks);
    var idx = next.findIndex(function (b) { return b.block_id === corr.block_id; });
    if (idx < 0) return next;
    var blk = next[idx];
    if (corr.op === "split_block" && Array.isArray(corr.split_blocks) && corr.split_blocks.length > 0) {
      var parts = corr.split_blocks.map(function (sp, sIdx) {
        var copy = cloneBlock(blk);
        copy.block_id = sp.block_id || (blk.block_id + "-s" + (sIdx + 1));
        copy.tagged_text = String(sp.tagged_text || sp.text || "");
        copy.plain_text = stripSimpleTags(copy.tagged_text);
        if (sp.type) copy.type = sp.type;
        if (sp.alignment) copy.alignment = sp.alignment;
        copy.epistolary_transition = sp.epistolary_transition || "none";
        if (sp.note_label !== undefined) copy.note_label = sp.note_label;
        return copy;
      });
      next.splice.apply(next, [idx, 1].concat(parts));
    } else if (corr.op === "merge_with_next") {
      if (idx + 1 < next.length) {
        var nxt = next[idx + 1];
        var sep = blk.line_breaks_preserved ? "\\n" : " ";
        blk.tagged_text = (blk.tagged_text + sep + nxt.tagged_text).trim();
        blk.plain_text = stripSimpleTags(blk.tagged_text);
        blk.continues_to_next = nxt.continues_to_next;
        next.splice(idx + 1, 1);
      }
    } else {
      if (typeof corr.replacement_type === "string") blk.type = corr.replacement_type;
      if (typeof corr.replacement_alignment === "string") blk.alignment = corr.replacement_alignment;
      if (typeof corr.replacement_transition === "string") blk.epistolary_transition = corr.replacement_transition;
      if (corr.replacement_note_label !== undefined) blk.note_label = corr.replacement_note_label;
      if (typeof corr.replacement_tagged_text === "string") {
        blk.tagged_text = corr.replacement_tagged_text;
        blk.plain_text = stripSimpleTags(corr.replacement_tagged_text);
      }
      if (corr.op === "set_cells" && Array.isArray(corr.replacement_cells)) {
        blk.cells = corr.replacement_cells.map(function (c) {
          return typeof c === "object" && c !== null
            ? { text: String(c.text || ""), colspan: Number(c.colspan || 1), rowspan: Number(c.rowspan || 1) }
            : { text: String(c || ""), colspan: 1, rowspan: 1 };
        });
        blk.tagged_text = blk.cells.map(function (c) { return c.text; }).join(" | ");
        blk.plain_text = stripSimpleTags(blk.tagged_text);
      }
      if (corr.op === "drop_residue") {
        blk.type = "scanner_residue";
      }
    }
    next.forEach(function (b, orderIdx) { b.reading_order = orderIdx + 1; });
    return next;
  }

  function clearChildren(node) {
    while (node && node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function makeEl(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text !== undefined && text !== null) el.textContent = String(text);
    return el;
  }

  function pad4(n) {
    return String(n).padStart(4, "0");
  }

  async function sha256Hex(str) {
    if (window.crypto && window.crypto.subtle) {
      var bytes = new TextEncoder().encode(str);
      var buf = await window.crypto.subtle.digest("SHA-256", bytes);
      return Array.from(new Uint8Array(buf)).map(function (b) { return b.toString(16).padStart(2, "0"); }).join("");
    }
    return "";
  }

  function insertAtCursor(textarea, snippet, wrapClose) {
    if (!textarea || textarea.readOnly || textarea.disabled) return;
    var start = textarea.selectionStart || 0;
    var end = textarea.selectionEnd || 0;
    var val = textarea.value;
    var selected = val.slice(start, end);
    var replacement = wrapClose ? (snippet + selected + wrapClose) : snippet;
    textarea.value = val.slice(0, start) + replacement + val.slice(end);
    textarea.focus();
    var cursor = start + replacement.length;
    textarea.setSelectionRange(cursor, cursor);
    textarea.dispatchEvent(new Event("input"));
  }

  function numOr(val, fallback) {
    if (typeof val === "number" && Number.isFinite(val)) return val;
    if (val !== "" && val !== null && val !== undefined) {
      var parsed = Number(val);
      if (Number.isFinite(parsed)) return parsed;
    }
    return fallback;
  }

  function updateBboxHighlight(bbox) {
    state.activeBbox = bbox || null;
    var rect = document.getElementById("active-bbox-rect");
    if (!rect) return;
    if (!bbox || bbox.length !== 4) {
      rect.setAttribute("class", "bbox-rect bbox-hidden");
      return;
    }
    var x = Math.max(0, numOr(bbox[0], 0));
    var y = Math.max(0, numOr(bbox[1], 0));
    var w = Math.max(10, numOr(bbox[2], 1000) - x);
    var h = Math.max(10, numOr(bbox[3], 1000) - y);
    rect.setAttribute("x", String(x));
    rect.setAttribute("y", String(y));
    rect.setAttribute("width", String(w));
    rect.setAttribute("height", String(h));
    rect.setAttribute("class", "bbox-rect");
    var hook = document.getElementById("osd-hook");
    var stage = document.getElementById("scan-stage");
    if (hook && hook.clientWidth > 0 && hook.clientHeight > 0) {
      var sw = (stage && stage.offsetWidth) || hook.scrollWidth || hook.clientWidth;
      var sh = (stage && stage.offsetHeight) || hook.scrollHeight || hook.clientHeight;
      var ox = (stage && stage.offsetLeft) || 0;
      var oy = (stage && stage.offsetTop) || 0;
      if (sw > hook.clientWidth || ox > 0) {
        hook.scrollLeft = Math.max(0, Math.round(ox + ((x + w / 2) / 1000) * sw - hook.clientWidth / 2));
      }
      if (sh > hook.clientHeight || oy > 0) {
        hook.scrollTop = Math.max(0, Math.round(oy + ((y + h / 2) / 1000) * sh - hook.clientHeight / 2));
      }
    }
  }

  function syncCropButtonState() {
    var cropBtn = document.getElementById("btn-crop-hotspot");
    if (cropBtn) cropBtn.setAttribute("aria-pressed", state.cropped ? "true" : "false");
  }

  function setZoom(idx, keepCrop) {
    state.zoomIndex = Math.max(0, Math.min(ZOOM_CLASSES.length - 1, idx));
    if (!keepCrop) {
      state.cropped = false;
      syncCropButtonState();
    }
    var stage = document.getElementById("scan-stage");
    var label = document.getElementById("zoom-label");
    if (stage) {
      stage.className = "scan-stage " + ZOOM_CLASSES[state.zoomIndex];
    }
    if (label) {
      var pct = ZOOM_CLASSES[state.zoomIndex].replace("zoom-", "") + "%";
      label.textContent = pct;
    }
  }

  function toggleCropHotspot() {
    state.cropped = !state.cropped;
    syncCropButtonState();
    setZoom(state.cropped ? ZOOM_CLASSES.length - 1 : 0, true);
    if (state.activeBbox) updateBboxHighlight(state.activeBbox);
  }

  function renderScanView(shard) {
    var img = document.getElementById("scan-image");
    var caption = document.getElementById("scan-caption");
    var errBox = document.getElementById("scan-error-box");
    var errText = document.getElementById("scan-error-text");
    var fallbackLink = document.getElementById("scan-fallback-link");
    if (!img || !caption) return;
    if (errBox) errBox.classList.add("is-hidden");
    caption.textContent = "Leaf " + shard.page_number + " (p. " + shard.printed_folio + ")";
    var triedFallback = false;
    img.onerror = function () {
      if (!triedFallback && shard.fallback_scan_url && img.src !== shard.fallback_scan_url) {
        triedFallback = true;
        img.src = shard.fallback_scan_url;
        return;
      }
      img.onerror = null;
      if (errBox) errBox.classList.remove("is-hidden");
      if (errText) errText.textContent = "Unable to load scan image (" + (shard.scan_url || "missing") + "). ";
      if (fallbackLink) {
        fallbackLink.setAttribute("href", shard.archive_details_url || shard.fallback_scan_url || "#");
      }
    };
    img.src = shard.scan_url;
  }

  function focusBlockById(blockId) {
    var ta = state.textareasByBlock[blockId] || document.getElementById("block-ta-" + blockId);
    if (!ta) return;
    if (typeof ta.scrollIntoView === "function") {
      ta.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    ta.focus();
  }

  function computeP1Blocks() {
    var out = cloneBlocks(state.preP1Blocks);
    var p1Corrs = (state.p1Proposal && Array.isArray(state.p1Proposal.corrections))
      ? state.p1Proposal.corrections
      : state.priorRelayCorrections;
    (p1Corrs || []).forEach(function (c) {
      out = applyCorrectionOpToBlocks(out, c);
    });
    return out;
  }

  function blockDiffMap() {
    var preById = {};
    state.preP1Blocks.forEach(function (b) { preById[b.block_id] = b; });
    var p1ById = {};
    computeP1Blocks().forEach(function (b) { p1ById[b.block_id] = b; });
    var diffs = {};
    (state.workingBlocks || []).forEach(function (b) {
      var pre = preById[b.block_id] || null;
      var p1 = p1ById[b.block_id] || null;
      var target = p1 || b;
      var p1Changed = !pre || target.tagged_text !== pre.tagged_text || target.type !== pre.type ||
        target.alignment !== pre.alignment || target.epistolary_transition !== pre.epistolary_transition ||
        (target.note_label || null) !== (pre.note_label || null) ||
        JSON.stringify(target.cells || []) !== JSON.stringify(pre.cells || []);
      var draftChanged = !p1 || b.tagged_text !== p1.tagged_text || b.type !== p1.type ||
        b.alignment !== p1.alignment || b.epistolary_transition !== p1.epistolary_transition ||
        (b.note_label || null) !== (p1.note_label || null) ||
        JSON.stringify(b.cells || []) !== JSON.stringify(p1.cells || []);
      if (p1Changed || draftChanged) diffs[b.block_id] = { baseline: pre, p1: p1 };
    });
    return diffs;
  }

  function renderHotspotBanner(shard) {
    var container = document.getElementById("page-status-banner");
    clearChildren(container);
    var statusText = "Status: " + shard.proof_status;
    if (shard.p1_reviewer) statusText += " · P1: " + shard.p1_reviewer;
    if (shard.p2_verifier) statusText += " · P2: " + shard.p2_verifier;
    var banner = makeEl("div", "status-banner", statusText);
    if (shard.proof_status === "verified") banner.classList.add("status-verified");
    if (shard.proof_status === "p1_proofed") banner.classList.add("status-p1");
    container.appendChild(banner);

    var diffSum = document.getElementById("p2-diff-summary");
    if (diffSum) {
      var dCount = Object.keys(blockDiffMap()).length;
      diffSum.textContent = dCount ? ("P1 changed " + dCount + " block(s) vs baseline.") : "";
    }

    (shard.findings || []).forEach(function (f) {
      var label = "[" + f.severity.toUpperCase() + "] " + f.code + ": " + f.message;
      if (f.block_id) {
        var btn = makeEl("button", "status-banner finding-jump-btn", label + " (jump to " + f.block_id + ")");
        btn.type = "button";
        btn.addEventListener("click", function () {
          if (state.p2DiffOnly) {
            state.p2DiffOnly = false;
            var cb = document.getElementById("toggle-p2-diff");
            if (cb) cb.checked = false;
            renderBlocksEditor(shard);
          }
          focusBlockById(f.block_id);
        });
        container.appendChild(btn);
      } else {
        container.appendChild(makeEl("div", "status-banner", label));
      }
    });
  }

  function renderEpistolaryBoundaryCheck(shard) {
    var box = document.getElementById("epistolary-boundary-list");
    clearChildren(box);
    var letters = shard.letters_on_page || [];
    var bookGenre = (state.manifest && state.manifest.genre) || "epistolary";
    if (letters.length === 0) {
      var emptyMsg = bookGenre === "epistolary"
        ? "No letter start/end boundaries flagged on this leaf. Use block Transition selector above to split or enclose a letter."
        : "No entry or letter boundaries flagged on this leaf. Use block Transition selector above to mark a split.";
      box.appendChild(makeEl("div", null, emptyMsg));
      return;
    }
    var locked = shard.proof_status === "verified";
    letters.forEach(function (ltr) {
      var isEntry = ltr.unit_kind === "diary_entry";
      var uLabel = isEntry ? "Entry" : "Letter";
      var row = makeEl("div", "epistolary-letter-row");
      row.appendChild(makeEl("span", null, uLabel + " #" + ltr.sequence_index + " (" + ltr.confidence + "):"));
      var fields = isEntry
        ? [
            ["letter_number_label", "letter_number_label", "Entry Label", ltr.letter_number_label || ""],
            ["dateline", "dateline_plain", "Dateline / Date", ltr.dateline || ""]
          ]
        : [
            ["letter_number_label", "letter_number_label", "Number", ltr.letter_number_label || ""],
            ["sender", "sender_display", "Sender", ltr.sender || ""],
            ["recipient", "recipient_display", "Recipient", ltr.recipient || ""],
            ["dateline", "dateline_plain", "Dateline", ltr.dateline || ""]
          ];
      var editKey = ltr.start_block_id || ltr.letter_id;
      fields.forEach(function (spec) {
        var inp = makeEl("input", "epistolary-meta-input");
        inp.type = "text";
        inp.placeholder = spec[2];
        inp.value = spec[3];
        inp.disabled = locked;
        inp.setAttribute("aria-label", uLabel + " " + ltr.sequence_index + " " + spec[2]);
        inp.addEventListener("input", function () {
          ltr[spec[0]] = inp.value;
          state.dirty = true;
          var entry = state.letterMetaEdits[editKey] || {};
          if (ltr.start_block_id) {
            entry.start_block_id = ltr.start_block_id;
          } else if (ltr.letter_id) {
            entry.letter_id = ltr.letter_id;
          }
          entry[spec[1]] = inp.value.trim() || null;
          state.letterMetaEdits[editKey] = entry;
        });
        row.appendChild(inp);
      });
      box.appendChild(row);
    });
  }

  async function ensureWorkbenchesLoaded() {
    if (state.workbenches) return state.workbenches;
    if (state.manifest && (Array.isArray(state.manifest.letters) || Array.isArray(state.manifest.footnotes))) {
      state.workbenches = {
        letters: state.manifest.letters || [],
        footnotes: state.manifest.footnotes || []
      };
      return state.workbenches;
    }
    var wbUrl = (state.manifest && state.manifest.workbenches_url) || "workbenches.json";
    var resp = await fetch(wbUrl);
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    state.workbenches = await resp.json();
    return state.workbenches;
  }

  async function renderWorkbench(kind) {
    var drawer = document.getElementById("workbench-drawer");
    if (!drawer || !state.manifest) return;
    if (drawer.getAttribute("data-open-kind") === kind && !drawer.classList.contains("is-hidden")) {
      drawer.classList.add("is-hidden");
      drawer.setAttribute("data-open-kind", "");
      return;
    }
    clearChildren(drawer);
    drawer.classList.remove("is-hidden");
    drawer.setAttribute("data-open-kind", kind);
    var bookGenre = (state.manifest && state.manifest.genre) || "epistolary";
    var isDiary = bookGenre === "diary";
    var unitTitle = isDiary ? "Volume Entries Audit" : (bookGenre === "mixed" ? "Volume Entries & Letters Audit" : "Volume Letters Audit");
    var headRow = makeEl("div", "signoff-row");
    headRow.appendChild(makeEl("strong", null, kind === "letters" ? unitTitle : "Volume Footnotes Audit"));
    var closeBtn = makeEl("button", null, "Close");
    closeBtn.type = "button";
    closeBtn.addEventListener("click", function () {
      drawer.classList.add("is-hidden");
      drawer.setAttribute("data-open-kind", "");
    });
    headRow.appendChild(closeBtn);
    drawer.appendChild(headRow);

    var wb;
    try {
      wb = await ensureWorkbenchesLoaded();
    } catch (_err) {
      drawer.appendChild(makeEl("div", "status-banner", "Unable to load workbenches.json."));
      return;
    }
    if (drawer.getAttribute("data-open-kind") !== kind || drawer.classList.contains("is-hidden")) return;

    var tbl = makeEl("table", "workbench-table");
    var thead = makeEl("thead");
    var htr = makeEl("tr");
    var letterCols = isDiary ? ["#", "Leaf", "Dateline", "Flags"] : ["#", "Leaf", "Sender", "Recipient", "Dateline", "Flags"];
    var cols = kind === "letters" ? letterCols : ["Label", "Leaf", "Refs", "Status"];
    cols.forEach(function (c) {
      var th = makeEl("th", null, c);
      th.setAttribute("scope", "col");
      htr.appendChild(th);
    });
    thead.appendChild(htr);
    tbl.appendChild(thead);

    var tbody = makeEl("tbody");
    var items = kind === "letters" ? (wb.letters || []) : (wb.footnotes || []);
    items.forEach(function (it) {
      var tr = makeEl("tr");
      var pg = kind === "letters" ? it.start_page : it.origin_page;
      var jumpBtn = makeEl("button", "workbench-jump-btn", "Leaf " + pg);
      jumpBtn.type = "button";
      jumpBtn.addEventListener("click", function () { loadPage(pg); });
      var unitRow;
      if (isDiary) {
        unitRow = [
          "#" + it.sequence_index,
          null,
          it.dateline || "—",
          [it.missing_date ? "missing_date" : "", it.confidence].filter(Boolean).join(" ")
        ];
      } else {
        var flags = it.unit_kind === "diary_entry"
          ? [it.missing_date ? "missing_date" : "", it.confidence]
          : [it.missing_sender ? "missing_sender" : "", it.missing_recipient ? "missing_recipient" : "", it.confidence];
        unitRow = ["#" + it.sequence_index, null, it.sender || "—", it.recipient || "—", it.dateline || "—", flags.filter(Boolean).join(" ")];
      }
      var rowVals = kind === "letters"
        ? unitRow
        : [it.label || "*", null, String(it.ref_count || 0), it.is_orphan ? "Orphan footnote" : "Linked"];
      rowVals.forEach(function (val, cIdx) {
        var td = makeEl("td", null, cIdx === 1 ? "" : val);
        if (cIdx === 1) td.appendChild(jumpBtn);
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
    tbl.appendChild(tbody);
    drawer.appendChild(tbl);
  }

  function setActionButtonsLocked(isLocked) {
    ["btn-claim-page", "btn-p1-save", "btn-p2-verify", "btn-needs-review"].forEach(function (btnId) {
      var btn = document.getElementById(btnId);
      if (btn) btn.disabled = Boolean(isLocked);
    });
  }

  function renderBlocksEditor(shard) {
    var container = document.getElementById("blocks-container");
    clearChildren(container);
    state.editsByBlock = {};
    state.textareasByBlock = {};
    state.activeTextarea = null;
    var isVerifiedLocked = shard.proof_status === "verified";
    setActionButtonsLocked(isVerifiedLocked);
    var blocks = state.workingBlocks.length ? state.workingBlocks : shard.blocks;
    var diffMap = blockDiffMap();
    var renderedCount = 0;

    blocks.forEach(function (blk, idx) {
      var hasDiff = Object.prototype.hasOwnProperty.call(diffMap, blk.block_id);
      if (state.p2DiffOnly && !hasDiff) return;
      renderedCount += 1;
      var card = makeEl("div", "block-card");
      if (state.droppedBlocks[blk.block_id] || blk.type === "scanner_residue") {
        card.classList.add("block-dropped");
      }
      var head = makeEl("div", "block-card-head");
      head.appendChild(makeEl("span", null, blk.block_id + " · #" + blk.reading_order));

      var controlsWrap = makeEl("div", "studio-controls");
      var typeSel = makeEl("select");
      typeSel.setAttribute("aria-label", "Block " + blk.block_id + " type");
      state.manifest.block_types.forEach(function (bt) {
        var opt = makeEl("option", null, bt);
        opt.value = bt;
        if (bt === blk.type) opt.selected = true;
        typeSel.appendChild(opt);
      });

      var alignSel = makeEl("select");
      alignSel.setAttribute("aria-label", "Block " + blk.block_id + " alignment");
      state.manifest.alignments.forEach(function (al) {
        var opt = makeEl("option", null, "align:" + al);
        opt.value = al;
        if (al === blk.alignment) opt.selected = true;
        alignSel.appendChild(opt);
      });

      var transSel = makeEl("select");
      transSel.setAttribute("aria-label", "Block " + blk.block_id + " epistolary transition");
      ["none", "starts_new_letter", "starts_enclosure", "ends_enclosure"].forEach(function (tr) {
        var opt = makeEl("option", null, "trans:" + tr);
        opt.value = tr;
        if (tr === blk.epistolary_transition) opt.selected = true;
        transSel.appendChild(opt);
      });

      var noteInput = makeEl("input", "note-label-input");
      noteInput.type = "text";
      noteInput.placeholder = "note label";
      noteInput.setAttribute("aria-label", "Footnote label");
      noteInput.value = blk.note_label || "";

      var forbidWrap = makeEl("label", "forbid-split-wrap");
      var forbidChk = makeEl("input", "forbid-split-checkbox");
      forbidChk.type = "checkbox";
      forbidChk.checked = Boolean(state.forbidSplits[blk.block_id]);
      forbidWrap.appendChild(forbidChk);
      forbidWrap.appendChild(makeEl("span", null, "Forbid letter split"));

      controlsWrap.appendChild(typeSel);
      controlsWrap.appendChild(alignSel);
      controlsWrap.appendChild(transSel);
      controlsWrap.appendChild(noteInput);
      controlsWrap.appendChild(forbidWrap);
      head.appendChild(controlsWrap);
      card.appendChild(head);

      var ta = makeEl("textarea", "block-textarea");
      ta.id = "block-ta-" + blk.block_id;
      ta.setAttribute("aria-label", "Block " + blk.block_id + " tagged text");
      ta.value = blk.tagged_text;
      state.textareasByBlock[blk.block_id] = ta;
      ta.addEventListener("focus", function () {
        state.activeBlockIndex = idx;
        state.activeTextarea = ta;
        document.querySelectorAll(".block-card").forEach(function (c) { c.classList.remove("active-card"); });
        card.classList.add("active-card");
        updateBboxHighlight(blk.bbox);
      });
      if (hasDiff) {
        var diffInfo = diffMap[blk.block_id] || {};
        var preBlk = diffInfo.baseline || null;
        var p1Blk = diffInfo.p1 || null;
        var diffBox = makeEl("div", "p2-diff-box");
        diffBox.appendChild(makeEl("div", null, "- Baseline: " + (preBlk ? ("[" + preBlk.type + "] " + preBlk.tagged_text) : "(new block)")));
        diffBox.appendChild(makeEl("div", null, "+ P1: " + (p1Blk ? ("[" + p1Blk.type + "] " + p1Blk.tagged_text) : ("[" + blk.type + "] " + blk.tagged_text))));
        if (p1Blk && (blk.tagged_text !== p1Blk.tagged_text || blk.type !== p1Blk.type || blk.alignment !== p1Blk.alignment || blk.epistolary_transition !== p1Blk.epistolary_transition)) {
          diffBox.appendChild(makeEl("div", null, "+ P2 draft: [" + blk.type + "] " + blk.tagged_text));
        }
        card.appendChild(diffBox);
      }

      var cellInputs = [];
      if (blk.type === "table_row" || (Array.isArray(blk.cells) && blk.cells.length > 0)) {
        var cellsGrid = makeEl("div", "table-cells-grid");
        var cellList = Array.isArray(blk.cells) && blk.cells.length > 0
          ? blk.cells
          : (blk.tagged_text ? blk.tagged_text.split("|").map(function (t) { return { text: t.trim(), colspan: 1, rowspan: 1 }; }) : [{ text: "", colspan: 1, rowspan: 1 }]);
        cellList.forEach(function (cell, cIdx) {
          var cinp = makeEl("input", "table-cell-input");
          cinp.type = "text";
          cinp.value = String(cell.text || "");
          cinp.setAttribute("aria-label", "Cell " + (cIdx + 1));
          cinp.disabled = isVerifiedLocked;
          cinp.addEventListener("input", function () {
            cell.text = cinp.value;
            blk.cells = cellList;
            blk._cellsEdited = true;
            ta.value = cellList.map(function (x) { return String(x.text || ""); }).join(" | ");
            recordChange();
          });
          cellInputs.push(cinp);
          cellsGrid.appendChild(cinp);
        });
        card.appendChild(cellsGrid);
      }

      function recordChange() {
        var cleanLabel = noteInput.value.trim() || null;
        blk.tagged_text = ta.value;
        blk.plain_text = stripSimpleTags(ta.value);
        blk.type = typeSel.value;
        blk.alignment = alignSel.value;
        blk.epistolary_transition = transSel.value;
        blk.note_label = cleanLabel;
        state.dirty = true;
        state.editsByBlock[blk.block_id] = {
          original: blk,
          tagged_text: ta.value,
          type: typeSel.value,
          alignment: alignSel.value,
          transition: transSel.value,
          note_label: cleanLabel
        };
        if (transSel.value === "starts_new_letter") {
          state.forceSplits[blk.block_id] = true;
          delete state.forbidSplits[blk.block_id];
          forbidChk.checked = false;
        } else {
          delete state.forceSplits[blk.block_id];
        }
      }

      forbidChk.addEventListener("change", function () {
        state.dirty = true;
        if (forbidChk.checked) {
          state.forbidSplits[blk.block_id] = true;
          delete state.forceSplits[blk.block_id];
        } else {
          delete state.forbidSplits[blk.block_id];
        }
      });

      ta.addEventListener("input", recordChange);
      typeSel.addEventListener("change", recordChange);
      alignSel.addEventListener("change", recordChange);
      transSel.addEventListener("change", recordChange);
      noteInput.addEventListener("input", recordChange);

      ta.readOnly = isVerifiedLocked;
      typeSel.disabled = isVerifiedLocked;
      alignSel.disabled = isVerifiedLocked;
      transSel.disabled = isVerifiedLocked;
      noteInput.disabled = isVerifiedLocked;
      forbidChk.disabled = isVerifiedLocked;

      card.appendChild(ta);

      var opsBar = makeEl("div", "block-ops-bar");
      var splitBtn = makeEl("button", null, "Split at cursor");
      splitBtn.type = "button";
      splitBtn.disabled = isVerifiedLocked;
      splitBtn.addEventListener("click", function () {
        var pos = typeof ta.selectionStart === "number" ? ta.selectionStart : Math.floor(ta.value.length / 2);
        var left = ta.value.slice(0, pos).trim();
        var right = ta.value.slice(pos).trim();
        var msg = document.getElementById("signoff-feedback");
        if (!left || !right) {
          if (msg) msg.textContent = "Place cursor inside block text to split into two non-empty parts.";
          return;
        }
        var splitOp = {
          correction_id: "corr-split-" + blk.block_id + "-" + Date.now(),
          page_number: shard.page_number,
          block_id: blk.block_id,
          anchor_text: (blk.plain_text || "").slice(0, 120),
          op: "split_block",
          split_blocks: [
            {
              block_id: blk.block_id + "-s1",
              tagged_text: left,
              type: typeSel.value,
              alignment: alignSel.value,
              epistolary_transition: transSel.value
            },
            {
              block_id: blk.block_id + "-s2",
              tagged_text: right,
              type: typeSel.value,
              alignment: alignSel.value,
              epistolary_transition: "none"
            }
          ],
          source: "human"
        };
        state.dirty = true;
        state.structuralOps.push(splitOp);
        state.workingBlocks = applyCorrectionOpToBlocks(state.workingBlocks, splitOp);
        renderBlocksEditor(shard);
        if (msg) msg.textContent = "Applied split_block on " + blk.block_id + ".";
      });
      opsBar.appendChild(splitBtn);

      if (idx + 1 < blocks.length) {
        var mergeBtn = makeEl("button", null, "Merge ↓");
        mergeBtn.type = "button";
        mergeBtn.disabled = isVerifiedLocked;
        mergeBtn.addEventListener("click", function () {
          blk.tagged_text = ta.value;
          var mergeOp = {
            correction_id: "corr-merge-" + blk.block_id + "-" + Date.now(),
            page_number: shard.page_number,
            block_id: blk.block_id,
            anchor_text: (blk.plain_text || "").slice(0, 120),
            op: "merge_with_next",
            source: "human"
          };
          state.dirty = true;
          state.structuralOps.push(mergeOp);
          state.workingBlocks = applyCorrectionOpToBlocks(state.workingBlocks, mergeOp);
          renderBlocksEditor(shard);
          var msg = document.getElementById("signoff-feedback");
          if (msg) msg.textContent = "Applied merge_with_next on " + blk.block_id + ".";
        });
        opsBar.appendChild(mergeBtn);
      }

      var dropBtn = makeEl("button", null, "Drop residue");
      dropBtn.type = "button";
      dropBtn.disabled = isVerifiedLocked;
      dropBtn.addEventListener("click", function () {
        var dropOp = {
          correction_id: "corr-drop-" + blk.block_id + "-" + Date.now(),
          page_number: shard.page_number,
          block_id: blk.block_id,
          anchor_text: (blk.plain_text || "").slice(0, 120),
          op: "drop_residue",
          source: "human"
        };
        state.dirty = true;
        state.droppedBlocks[blk.block_id] = true;
        state.structuralOps.push(dropOp);
        state.workingBlocks = applyCorrectionOpToBlocks(state.workingBlocks, dropOp);
        renderBlocksEditor(shard);
        var msg = document.getElementById("signoff-feedback");
        if (msg) msg.textContent = "Marked " + blk.block_id + " as scanner_residue (drop_residue).";
      });
      opsBar.appendChild(dropBtn);
      card.appendChild(opsBar);
      container.appendChild(card);
    });
    if (state.p2DiffOnly && renderedCount === 0) {
      var bakedCount = Array.isArray(shard.applied_correction_ids) ? shard.applied_correction_ids.length : 0;
      var emptyDiffMsg = bakedCount > 0
        ? ("P1 corrections (" + bakedCount + ") are already baked into this compiled shard; no additional live P1 diff blocks.")
        : "No P1 vs baseline block changes recorded on this leaf.";
      container.appendChild(makeEl("div", "status-banner", emptyDiffMsg));
    }
  }

  function loadPage(pageNumber, forceDiscard) {
    if (!forceDiscard && state.shard && hasUnsavedChanges()) {
      if (!window.confirm("Discard unsaved proofreading edits on leaf " + state.currentPage + "?")) {
        var selKeep = document.getElementById("page-selector");
        if (selKeep) selKeep.value = String(state.currentPage);
        return;
      }
    }
    state.currentPage = pageNumber;
    state.lastHotspotPage = null;
    state.dirty = false;
    state.structuralOps = [];
    state.priorRelayCorrections = [];
    state.letterMetaEdits = {};
    state.preP1Blocks = [];
    state.p1Proposal = null;
    state.droppedBlocks = {};
    state.forceSplits = {};
    state.forbidSplits = {};
    state.leaseToken = null;
    state.baseVersion = 0;
    var sel = document.getElementById("page-selector");
    if (sel) sel.value = String(pageNumber);
    window.location.hash = "page-" + pageNumber;
    updateBboxHighlight(null);

    fetch("pages/p" + pad4(pageNumber) + ".json")
      .then(function (r) { return r.json(); })
      .then(function (shard) {
        state.shard = shard;
        state.baseBlocks = cloneBlocks(shard.blocks);
        state.preP1Blocks = cloneBlocks(shard.blocks);
        state.workingBlocks = cloneBlocks(shard.blocks);
        state.baseVersion = Number(shard.version || 0);
        renderScanView(shard);
        renderHotspotBanner(shard);
        renderBlocksEditor(shard);
        renderEpistolaryBoundaryCheck(shard);
        if (state.manifest && state.manifest.relay_url) {
          syncRelayPageVersion(state.manifest.relay_url.replace(/\\/$/, ""));
        }
      })
      .catch(function () {
        var msg = document.getElementById("signoff-feedback");
        if (msg) msg.textContent = "Unable to load page shard p" + pad4(pageNumber) + ".json";
      });
  }

  function queuePredicate(mode, tier) {
    if (mode === "blockers_footnotes") {
      return function (p) { return (p.blocker_count || 0) > 0 || (p.critical_fn_count || 0) > 0; };
    }
    if (mode === "boundaries_metadata") {
      return function (p) { return Boolean(p.missing_metadata); };
    }
    if (mode === "unclear_silent") {
      return function (p) { return (p.unclear_count || 0) > 0; };
    }
    if (mode === "p2_review") {
      return function (p) { return p.proof_status === "p1_proofed"; };
    }
    if (mode === "prioritized") {
      if (tier === 0) return function (p) { return (p.blocker_count || 0) > 0 || (p.critical_fn_count || 0) > 0; };
      if (tier === 1) return function (p) { return (p.warning_count || 0) > 0; };
    }
    return function (p) { return (p.hotspot_count || 0) > 0; };
  }

  function orderedHotspotPages(mode) {
    var pages = (state.manifest && state.manifest.pages) || [];
    var maxTiers = mode === "prioritized" ? 3 : 1;
    var tiers = [];
    for (var t = 0; t < maxTiers; t++) tiers.push(queuePredicate(mode, t));
    var seen = {};
    var unverified = [];
    var anyStatus = [];
    tiers.forEach(function (pred) {
      pages.forEach(function (p) {
        if (!pred(p) || seen[p.page_number]) return;
        seen[p.page_number] = true;
        anyStatus.push(p.page_number);
        if (p.proof_status !== "verified") {
          unverified.push(p.page_number);
        }
      });
    });
    return unverified.length ? unverified : anyStatus;
  }

  function jumpNextHotspot() {
    if (!state.manifest) return;
    var qEl = document.getElementById("queue-selector");
    var mode = qEl && qEl.value ? qEl.value : "prioritized";
    var ordered = orderedHotspotPages(mode);
    if (!ordered.length) return;
    var curPos = ordered.indexOf(state.currentPage);
    var nextPage;
    if (state.lastHotspotPage === state.currentPage && curPos >= 0) {
      nextPage = ordered[(curPos + 1) % ordered.length];
    } else if (ordered[0] === state.currentPage && ordered.length > 1) {
      nextPage = ordered[1];
    } else {
      nextPage = ordered[0];
    }
    if (nextPage === state.currentPage && ordered.length === 1) {
      var fb = document.getElementById("signoff-feedback");
      if (fb) fb.textContent = "Only 1 matching hotspot leaf (#" + nextPage + ").";
      return;
    }
    loadPage(nextPage);
    state.lastHotspotPage = nextPage;
  }

  async function buildProposalPayload(roundTarget) {
    var feedback = document.getElementById("signoff-feedback");
    feedback.textContent = "";
    var reviewerInput = document.getElementById("reviewer-handle");
    var reviewer = (reviewerInput.value || "").trim();
    if (!reviewer) {
      feedback.textContent = "Enter your proofreader handle before signing off.";
      return null;
    }

    var shard = state.shard;
    if (!shard) return null;

    var baseRef = cloneBlocks(state.baseBlocks);
    state.priorRelayCorrections.forEach(function (op) {
      baseRef = applyCorrectionOpToBlocks(baseRef, op);
    });
    var combinedStruct = state.structuralOps.slice();
    combinedStruct.forEach(function (op) {
      baseRef = applyCorrectionOpToBlocks(baseRef, op);
    });
    var refById = {};
    baseRef.forEach(function (b) { refById[b.block_id] = b; });

    var corrections = combinedStruct.slice();
    var currentBlocksJoined = [];
    state.workingBlocks.forEach(function (blk) {
      if (blk.type !== "scanner_residue" && blk.type !== "noise") {
        currentBlocksJoined.push(blk.type + ":" + blk.alignment + ":" + blk.epistolary_transition + ":" + blk.tagged_text);
      }
      var ref = refById[blk.block_id];
      if (!ref) return;
      var cellsChanged = JSON.stringify(blk.cells || []) !== JSON.stringify(ref.cells || []);
      var textChanged = blk.tagged_text !== ref.tagged_text;
      var typeChanged = blk.type !== ref.type;
      var alignChanged = blk.alignment !== ref.alignment;
      var transChanged = blk.epistolary_transition !== ref.epistolary_transition;
      var noteChanged = (blk.note_label || null) !== (ref.note_label || null);
      if (cellsChanged || textChanged || typeChanged || alignChanged || transChanged || noteChanged) {
        var op = cellsChanged
          ? "set_cells"
          : (textChanged
            ? "set_text"
            : (typeChanged
              ? "set_type"
              : (alignChanged
                ? "set_alignment"
                : (noteChanged ? "set_note_label" : "set_transition"))));
        var corr = {
          correction_id: "corr-" + blk.block_id + "-" + Date.now(),
          page_number: shard.page_number,
          block_id: blk.block_id,
          anchor_text: (ref.plain_text || "").slice(0, 120),
          op: op,
          replacement_tagged_text: blk.tagged_text,
          replacement_type: blk.type,
          replacement_alignment: blk.alignment,
          replacement_transition: blk.epistolary_transition,
          replacement_note_label: blk.note_label || null,
          reviewer: reviewer,
          source: "human"
        };
        if (cellsChanged) {
          corr.replacement_cells = blk.cells;
        }
        corrections.push(corr);
      }
    });

    var forceIds = Object.keys(state.forceSplits);
    var forbidIds = Object.keys(state.forbidSplits);
    var metaEdits = Object.values(state.letterMetaEdits)
      .filter(function (entry) { return !(entry.start_block_id && state.forbidSplits[entry.start_block_id]); })
      .map(function (entry) {
        return Object.assign({}, entry, { reviewer: reviewer });
      });
    var hasLocalMapEdits = Boolean(state.dirty || metaEdits.length > 0 || roundTarget !== "verified");
    var letterMapPatch = null;
    if (hasLocalMapEdits && (forceIds.length || forbidIds.length || metaEdits.length)) {
      letterMapPatch = {};
      if (forceIds.length) letterMapPatch.force_split_before_block_ids = forceIds;
      if (forbidIds.length) letterMapPatch.forbid_split_before_block_ids = forbidIds;
      if (metaEdits.length) letterMapPatch.explicit_letters = metaEdits;
    }

    var priorP1 = shard.p1_reviewer || "";
    var finalStatus = roundTarget;
    if (roundTarget === "verified") {
      if (!priorP1) {
        feedback.textContent = "Round P1 must be completed before Round P2 verification.";
        return null;
      }
      if (priorP1.toLowerCase() === reviewer.toLowerCase()) {
        feedback.textContent = "Two-person rule: P2 verifier (" + reviewer + ") must differ from P1 proofreader (" + priorP1 + ").";
        return null;
      }
      if ((corrections.length > 0 || Boolean(letterMapPatch)) && state.dirty) {
        finalStatus = "p1_proofed";
        feedback.textContent = "Edits detected during P2 check; saving as new P1 text so an independent P2 can verify.";
      }
    }

    var textSha = await sha256Hex(currentBlocksJoined.join("\\n"));
    if (!textSha) {
      feedback.textContent = "WebCrypto SHA-256 unavailable (requires HTTPS or localhost); refusing unverified sign-off.";
      return null;
    }

    var proposal = {
      version: "correction-v2",
      book_id: state.manifest.book_id,
      run_id: state.manifest.active_run_id,
      reviewer: reviewer,
      created_at: new Date().toISOString(),
      corrections: corrections,
      page_signoff: {
        page_number: shard.page_number,
        status: finalStatus,
        reviewer: reviewer,
        p1_reviewer: finalStatus === "verified" ? priorP1 : reviewer,
        source_page_sha256: shard.source_page_sha256 || "",
        page_text_sha256: textSha,
        verified_at: new Date().toISOString()
      }
    };
    if (letterMapPatch) {
      proposal.letter_map_patch = letterMapPatch;
    }
    return proposal;
  }

  function buildRelayHeaders() {
    var headers = { "Content-Type": "application/json" };
    var tokenEl = document.getElementById("reviewer-token");
    var tok = tokenEl ? String(tokenEl.value || "").trim() : "";
    if (tok) {
      headers["Authorization"] = "Bearer " + tok;
    }
    return headers;
  }

  function applyLiveRelayProposal(shard, proposal) {
    if (!proposal || !Array.isArray(proposal.corrections)) return;
    state.priorRelayCorrections = proposal.corrections.slice();
    var nextBlocks = cloneBlocks(state.baseBlocks.length ? state.baseBlocks : shard.blocks);
    proposal.corrections.forEach(function (c) {
      nextBlocks = applyCorrectionOpToBlocks(nextBlocks, c);
    });
    state.workingBlocks = nextBlocks;
    var patch = proposal.letter_map_patch;
    if (patch) {
      (patch.force_split_before_block_ids || []).forEach(function (id) { state.forceSplits[id] = true; });
      (patch.forbid_split_before_block_ids || []).forEach(function (id) { state.forbidSplits[id] = true; });
      if (Array.isArray(patch.explicit_letters) && Array.isArray(shard.letters_on_page)) {
        var metaByStart = {};
        var metaById = {};
        patch.explicit_letters.forEach(function (item) {
          if (!item) return;
          if (item.start_block_id) metaByStart[item.start_block_id] = item;
          if (item.letter_id) metaById[item.letter_id] = item;
        });
        shard.letters_on_page.forEach(function (ltr) {
          var ov = (ltr.start_block_id && metaByStart[ltr.start_block_id]) || metaById[ltr.letter_id];
          if (!ov) return;
          if (ov.sender_display !== undefined) ltr.sender = ov.sender_display || "";
          if (ov.recipient_display !== undefined) ltr.recipient = ov.recipient_display || "";
          if (ov.dateline_plain !== undefined) ltr.dateline = ov.dateline_plain || "";
          if (ov.letter_number_label !== undefined) ltr.letter_number_label = ov.letter_number_label || "";
        });
      }
    }
  }

  async function syncRelayPageVersion(baseUrl) {
    try {
      var pgResp = await fetch(
        baseUrl + "/api/page?book_id=" + encodeURIComponent(state.manifest.book_id) + "&page_number=" + state.currentPage
      );
      if (!pgResp.ok) return;
      var pgData = await pgResp.json();
      state.baseVersion = Number(pgData.version || 0);
      if (state.shard) {
        var relaySeeded = Boolean(pgData.version > 0 || (pgData.status && pgData.status !== "unproofed") || pgData.proposal);
        state.shard.version = state.baseVersion;
        if (pgData.p1_reviewer_id) state.shard.p1_reviewer = pgData.p1_reviewer_id;
        if (pgData.p2_verifier_id) state.shard.p2_verifier = pgData.p2_verifier_id;
        if (pgData.status && (relaySeeded || state.shard.proof_status === "unproofed")) {
          state.shard.proof_status = pgData.status;
        }
        state.p1Proposal = pgData.p1_proposal || pgData.proposal || null;
        if (pgData.proposal && !hasUnsavedChanges()) {
          applyLiveRelayProposal(state.shard, pgData.proposal);
        }
        renderBlocksEditor(state.shard);
        renderHotspotBanner(state.shard);
        renderEpistolaryBoundaryCheck(state.shard);
      }
    } catch (_err) {
      // Offline or relay unavailable; handled on claim/submit
    }
  }

  async function submitFlag() {
    var relayUrl = state.manifest ? state.manifest.relay_url : "";
    var feedback = document.getElementById("signoff-feedback");
    if (!relayUrl || !state.shard) {
      if (feedback) feedback.textContent = "Relay URL not configured; download proposal.json to report issues.";
      return;
    }
    var reasonEl = document.getElementById("flag-reason");
    var reason = reasonEl ? reasonEl.value : "typo_or_ocr_error";
    var baseUrl = relayUrl.replace(/\\/$/, "");
    try {
      var resp = await fetch(baseUrl + "/api/flag", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          book_id: state.manifest.book_id,
          page_number: state.currentPage,
          reason: reason
        })
      });
      var data = await resp.json();
      if (feedback) {
        feedback.textContent = resp.ok && data.ok ? "Flagged leaf " + state.currentPage + " for review." : ("Flag failed: " + (data.error || data.message || resp.status));
      }
    } catch (_err) {
      if (feedback) feedback.textContent = "Unable to submit anonymous flag while offline.";
    }
  }

  async function claimCurrentPage() {
    var feedback = document.getElementById("signoff-feedback");
    var relayUrl = state.manifest ? state.manifest.relay_url : "";
    if (!relayUrl || !state.shard) {
      if (feedback) feedback.textContent = "Relay URL not configured; using offline proposal.json mode.";
      return null;
    }
    var reviewer = ((document.getElementById("reviewer-handle") || {}).value || "").trim();
    if (!reviewer) {
      feedback.textContent = "Enter your proofreader handle before checking out a leaf.";
      return null;
    }
    var baseUrl = relayUrl.replace(/\\/$/, "");
    await syncRelayPageVersion(baseUrl);
    var resp = await fetch(baseUrl + "/api/claim", {
      method: "POST",
      headers: buildRelayHeaders(),
      body: JSON.stringify({
        book_id: state.manifest.book_id,
        page_number: state.currentPage,
        reviewer_id: reviewer
      })
    });
    var res = await resp.json();
    if (!resp.ok || !res.ok || !res.lease_token) {
      throw new Error(res.error || ("Claim failed (HTTP " + resp.status + ")"));
    }
    state.leaseToken = res.lease_token;
    feedback.textContent = "Leaf checked out (version=" + state.baseVersion + ").";
    return res.lease_token;
  }

  async function downloadProposal(roundTarget) {
    var proposal = await buildProposalPayload(roundTarget);
    if (!proposal) return;
    var blob = new Blob([JSON.stringify(proposal, null, 2) + "\\n"], { type: "application/json" });
    var url = URL.createObjectURL(blob);
    var a = makeEl("a");
    a.setAttribute("href", url);
    a.setAttribute("download", "proposal-" + proposal.book_id + "-p" + pad4(proposal.page_signoff.page_number) + ".json");
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    document.getElementById("signoff-feedback").textContent = "Downloaded proposal.json (" + proposal.page_signoff.status + ").";
  }

  async function submitToRelay(roundTarget) {
    var relayUrl = state.manifest ? state.manifest.relay_url : "";
    var feedback = document.getElementById("signoff-feedback");
    if (!relayUrl) {
      await downloadProposal(roundTarget);
      return;
    }
    var baseUrl = relayUrl.replace(/\\/$/, "");
    try {
      await syncRelayPageVersion(baseUrl);
      var proposal = await buildProposalPayload(roundTarget);
      if (!proposal) return;
      if (!state.leaseToken) {
        await claimCurrentPage();
        feedback.textContent = "Leaf checked out (v" + state.baseVersion + "). Inspect the scan against the transcription (minimum 5s), then click Save/Verify again.";
        return;
      }
      proposal.lease_token = state.leaseToken;
      proposal.base_version = state.baseVersion;
      var resp = await fetch(baseUrl + "/api/proposal", {
        method: "POST",
        headers: buildRelayHeaders(),
        body: JSON.stringify(proposal)
      });
      var res = await resp.json();
      if (!resp.ok || !res.ok) {
        if (resp.status === 409) state.leaseToken = null;
        feedback.textContent = "Relay error: " + (res.error || ("HTTP " + resp.status));
        return;
      }
      state.leaseToken = null;
      state.dirty = false;
      state.editsByBlock = {};
      state.letterMetaEdits = {};
      state.structuralOps = [];
      state.droppedBlocks = {};
      state.forceSplits = {};
      state.forbidSplits = {};
      state.baseVersion = Number(res.version || state.baseVersion + 1);
      feedback.textContent = "Submitted to relay: status=" + res.status + " (v" + state.baseVersion + ")";
    } catch (err) {
      feedback.textContent = "Relay error (" + (err && err.message ? err.message : "unreachable") + "); downloading offline proposal.json instead.";
      await downloadProposal(roundTarget);
    }
  }

  function buildPalettes(diacritics) {
    var bar = document.getElementById("palette-bar");
    clearChildren(bar);
    var tags = [
      ["i", "<i>", "</i>"],
      ["b", "<b>", "</b>"],
      ["sc", "<sc>", "</sc>"],
      ["fnref", "<fnref>", "</fnref>"],
      ["sup", "<sup>", "</sup>"],
      ["sub", "<sub>", "</sub>"],
      ["unclear", "<unclear>", "</unclear>"]
    ];
    tags.forEach(function (spec) {
      var btn = makeEl("button", null, "<" + spec[0] + ">");
      btn.type = "button";
      btn.addEventListener("click", function () {
        insertAtCursor(state.activeTextarea, spec[1], spec[2]);
      });
      bar.appendChild(btn);
    });
    diacritics.forEach(function (ch) {
      var btn = makeEl("button", null, ch);
      btn.type = "button";
      btn.addEventListener("click", function () {
        insertAtCursor(state.activeTextarea, ch, null);
      });
      bar.appendChild(btn);
    });
  }

  function parseInitialHashPage(maxPages) {
    var m = /^#(?:page|leaf)-?(\\d+)$/i.exec(window.location.hash || "");
    if (!m) return 1;
    var n = parseInt(m[1], 10);
    return Math.max(1, Math.min(maxPages, n));
  }

  function populatePageSelector(manifest) {
    var sel = document.getElementById("page-selector");
    if (!sel) return;
    clearChildren(sel);
    var frag = typeof document.createDocumentFragment === "function" ? document.createDocumentFragment() : sel;
    (manifest.pages || []).forEach(function (p) {
      var badge = p.proof_status === "verified" ? " [P2✓]" : (p.proof_status === "p1_proofed" ? " [P1]" : "");
      var hs = p.hotspot_count > 0 ? (" · " + p.hotspot_count + "!") : "";
      var opt = makeEl("option", null, "Leaf " + p.page_number + " (p. " + p.folio + ")" + badge + hs);
      opt.value = String(p.page_number);
      frag.appendChild(opt);
    });
    if (frag !== sel) sel.appendChild(frag);
    sel.value = String(state.currentPage);
  }

  function stepPage(delta) {
    if (!state.manifest || !Array.isArray(state.manifest.pages)) return;
    var nums = state.manifest.pages.map(function (x) { return x.page_number; });
    var idx = nums.indexOf(state.currentPage);
    var nxt = idx + delta;
    if (idx >= 0 && nxt >= 0 && nxt < nums.length) loadPage(nums[nxt]);
  }

  async function syncRelayVolumeStatus(baseUrl, manifest) {
    try {
      var resp = await fetch(baseUrl + "/api/status?book_id=" + encodeURIComponent(manifest.book_id));
      if (!resp.ok) return;
      var data = await resp.json();
      if (!data || !Array.isArray(data.pages)) return;
      var byNum = {};
      data.pages.forEach(function (rp) { byNum[rp.page_number] = rp; });
      (manifest.pages || []).forEach(function (mp) {
        var live = byNum[mp.page_number];
        if (live && live.status) {
          mp.proof_status = live.status;
          if (live.p1_reviewer_id) mp.p1_reviewer = live.p1_reviewer_id;
          if (live.p2_verifier_id) mp.p2_verifier = live.p2_verifier_id;
        }
      });
      populatePageSelector(manifest);
    } catch (_err) {
      // Offline mode keeps manifest snapshot
    }
  }

  function initStudio() {
    fetch("manifest.json")
      .then(function (r) { return r.json(); })
      .then(function (manifest) {
        state.manifest = manifest;
        populatePageSelector(manifest);
        buildPalettes(manifest.diacritics || []);
        var startP = parseInitialHashPage((manifest.pages || []).length || 1);
        if (manifest.pages && manifest.pages.length > 0) {
          var knownNums = manifest.pages.map(function (x) { return x.page_number; });
          if (knownNums.indexOf(startP) === -1) startP = knownNums[0];
          loadPage(startP, true);
        }
        if (manifest.relay_url) {
          syncRelayVolumeStatus(manifest.relay_url.replace(/\\/$/, ""), manifest);
        }
      })
      .catch(function () {
        var msg = document.getElementById("signoff-feedback");
        if (msg) msg.textContent = "Unable to load manifest.json (serve Proofing Studio over HTTP to edit & sign off).";
      });

    window.addEventListener("beforeunload", function (ev) {
      if (hasUnsavedChanges()) {
        ev.preventDefault();
        ev.returnValue = "";
      }
    });

    document.getElementById("page-selector").addEventListener("change", function (ev) {
      loadPage(parseInt(ev.target.value, 10));
    });
    document.getElementById("btn-prev-page").addEventListener("click", function () { stepPage(-1); });
    document.getElementById("btn-next-page").addEventListener("click", function () { stepPage(1); });
    document.getElementById("btn-hotspot").addEventListener("click", jumpNextHotspot);
    document.getElementById("btn-zoom-in").addEventListener("click", function () { setZoom(state.zoomIndex + 1); });
    document.getElementById("btn-zoom-out").addEventListener("click", function () { setZoom(state.zoomIndex - 1); });
    var cropBtn = document.getElementById("btn-crop-hotspot");
    if (cropBtn) cropBtn.addEventListener("click", toggleCropHotspot);
    var wbLettersBtn = document.getElementById("btn-workbench-letters");
    if (wbLettersBtn) wbLettersBtn.addEventListener("click", function () { renderWorkbench("letters"); });
    var wbFnBtn = document.getElementById("btn-workbench-footnotes");
    if (wbFnBtn) wbFnBtn.addEventListener("click", function () { renderWorkbench("footnotes"); });
    var diffChk = document.getElementById("toggle-p2-diff");
    if (diffChk) {
      diffChk.addEventListener("change", function () {
        state.p2DiffOnly = Boolean(diffChk.checked);
        if (state.shard) renderBlocksEditor(state.shard);
      });
    }
    document.getElementById("btn-p1-save").addEventListener("click", function () { submitToRelay("p1_proofed"); });
    document.getElementById("btn-p2-verify").addEventListener("click", function () { submitToRelay("verified"); });
    var nrBtn = document.getElementById("btn-needs-review");
    if (nrBtn) nrBtn.addEventListener("click", function () { submitToRelay("needs_review"); });
    var flagBtn = document.getElementById("btn-flag-page");
    if (flagBtn) flagBtn.addEventListener("click", function () { submitFlag(); });
    document.getElementById("btn-claim-page").addEventListener("click", function () {
      claimCurrentPage().catch(function (err) {
        var msg = document.getElementById("signoff-feedback");
        if (msg) msg.textContent = "Checkout error: " + (err && err.message ? err.message : "failed");
      });
    });
    document.getElementById("btn-export-json").addEventListener("click", function () { downloadProposal("p1_proofed"); });

    document.addEventListener("keydown", function (ev) {
      if (!ev.altKey) return;
      var k = ev.key;
      var tgt = ev.target || null;
      var tag = (tgt && tgt.tagName) ? String(tgt.tagName).toUpperCase() : "";
      var inTextInput = tag === "TEXTAREA" || tag === "INPUT" || tag === "SELECT";
      if (k === "h" || k === "H") {
        ev.preventDefault();
        jumpNextHotspot();
      } else if (k === "ArrowLeft" && !inTextInput) {
        ev.preventDefault();
        stepPage(-1);
      } else if (k === "ArrowRight" && !inTextInput) {
        ev.preventDefault();
        stepPage(1);
      } else if (k === "=" || k === "+") {
        ev.preventDefault();
        setZoom(state.zoomIndex + 1);
      } else if (k === "-") {
        ev.preventDefault();
        setZoom(state.zoomIndex - 1);
      } else if ((k === "i" || k === "I") && state.activeTextarea && (!document.activeElement || document.activeElement === state.activeTextarea) && (!tgt || tgt === state.activeTextarea || !inTextInput)) {
        ev.preventDefault();
        insertAtCursor(state.activeTextarea, "<i>", "</i>");
      } else if ((k === "b" || k === "B") && state.activeTextarea && (!document.activeElement || document.activeElement === state.activeTextarea) && (!tgt || tgt === state.activeTextarea || !inTextInput)) {
        ev.preventDefault();
        insertAtCursor(state.activeTextarea, "<b>", "</b>");
      }
    });
  }

  document.addEventListener("DOMContentLoaded", initStudio);
})();
"""


def _build_studio_index_html(
    ast: CollectionAST,
    *,
    has_book_web: bool,
    has_letters: bool,
    relay_url: str = "",
) -> str:
    from lanterns.core.genre_ui import get_genre_ui

    ui = get_genre_ui(ast.genre)
    web_link = '<a href="../web/index.html">Book Edition</a>' if has_book_web else ""
    letters_link = f'<a href="../{ui.dir_name}/index.html">{html.escape(ui.item_plural)}</a>' if has_letters else ""
    table_btn_label = {"diary": "Entries Table", "mixed": "Entries & Letters Table"}.get(ui.genre, "Letters Table")
    structure_panel_title = {"diary": "Diary Structure &amp; Metadata Check", "mixed": "Diary &amp; Epistolary Check"}.get(
        ui.genre, "Epistolary Boundary &amp; Metadata Check"
    )
    boundary_opt_label = "Wrong letter boundary" if ui.genre == "epistolary" else "Wrong boundary"
    lang_attrs = html_lang_dir_attrs(ast)
    return f"""<!DOCTYPE html>
<html {lang_attrs}>
<head>
  <meta charset="utf-8" />
  <meta http-equiv="Content-Security-Policy" content="{html.escape(_build_proofing_csp(relay_url), quote=True)}" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Proofing Studio — {html.escape(ast.title)}</title>
  <link rel="stylesheet" href="styles.css" />
</head>
<body>
  <header class="studio-topbar">
    <div class="studio-brand">{html.escape(ast.title)} · Community Proofing Studio (P1 → P2)</div>
    <div class="studio-controls">
      <button type="button" id="btn-prev-page" title="Alt+Left">← Prev</button>
      <select id="page-selector" aria-label="Select leaf"></select>
      <button type="button" id="btn-next-page" title="Alt+Right">Next →</button>
      <select id="queue-selector" aria-label="Proofing queue">
        <option value="prioritized">Queue: Ranked (Blockers → Warnings → Info)</option>
        <option value="blockers_footnotes">Queue 1: Blockers &amp; Footnotes</option>
        <option value="boundaries_metadata">Queue 2: Boundaries &amp; Missing Metadata</option>
        <option value="unclear_silent">Queue 3: Unclear &amp; Silent Risk</option>
        <option value="p2_review">Queue 5: Ready for P2 (P1 Proofed)</option>
        <option value="all_hotspots">All Hotspots</option>
      </select>
      <button type="button" id="btn-hotspot" title="Alt+H">Next Hotspot (Alt+H)</button>
      <button type="button" id="btn-workbench-letters">{html.escape(table_btn_label)}</button>
      <button type="button" id="btn-workbench-footnotes">Footnotes Audit</button>
      {web_link}
      {letters_link}
    </div>
  </header>
  <section id="workbench-drawer" class="workbench-drawer is-hidden" aria-label="Volume audit workbench"></section>
  <main class="studio-grid">
    <section class="scan-pane" aria-label="Source scan facsimile">
      <div class="scan-toolbar">
        <span id="scan-caption">Loading scan...</span>
        <div class="studio-controls">
          <button type="button" id="btn-zoom-out" aria-label="Zoom out scan" title="Alt+-">−</button>
          <span id="zoom-label">100%</span>
          <button type="button" id="btn-zoom-in" aria-label="Zoom in scan" title="Alt+=">+</button>
          <button type="button" id="btn-crop-hotspot" aria-pressed="false" aria-label="Toggle hotspot crop zoom">Crop Hotspot</button>
        </div>
      </div>
      <div class="scan-scroll" id="osd-hook">
        <div class="scan-stage zoom-100" id="scan-stage">
          <img id="scan-image" alt="Archival scan leaf" />
          <svg class="bbox-overlay" viewBox="0 0 1000 1000" preserveAspectRatio="none">
            <rect id="active-bbox-rect" class="bbox-rect bbox-hidden" x="0" y="0" width="0" height="0" />
          </svg>
        </div>
        <div class="scan-error-box is-hidden" id="scan-error-box">
          <span id="scan-error-text"></span>
          <a class="scan-error-link" id="scan-fallback-link" target="_blank" rel="noopener noreferrer">Open on Internet Archive</a>
        </div>
      </div>
    </section>
    <section class="editor-pane" aria-label="Diplomatic transcription &amp; epistolary check">
      <div class="palette-bar" id="palette-bar" role="toolbar" aria-label="Constrained tags and diacritics"></div>
      <div class="editor-scroll">
        <div class="signoff-row">
          <span id="p2-diff-summary"></span>
          <label class="diff-toggle-wrap"><input type="checkbox" id="toggle-p2-diff" /> P2 Diff Only</label>
        </div>
        <div id="page-status-banner"></div>
        <div id="blocks-container"></div>
      </div>
      <div class="epistolary-panel">
        <div class="panel-title">{structure_panel_title}</div>
        <div id="epistolary-boundary-list"></div>
      </div>
      <div class="signoff-panel">
        <div class="panel-title">Two-Round Sign-Off (Type What the Printer Printed)</div>
        <div class="signoff-row">
          <input type="text" id="reviewer-handle" placeholder="Proofreader handle (e.g. c_asha)" aria-label="Proofreader handle" />
          <input type="password" id="reviewer-token" placeholder="Relay Bearer token (online)" aria-label="Relay session token" />
          <button type="button" id="btn-claim-page">Checkout Leaf</button>
          <button type="button" class="primary-btn" id="btn-p1-save">Save Round P1 (p1_proofed)</button>
          <button type="button" id="btn-p2-verify">Verify Round P2 (verified · P2 ≠ P1)</button>
          <button type="button" id="btn-needs-review">Needs Review</button>
          <select id="flag-reason" aria-label="Anonymous flag reason">
            <option value="typo_or_ocr_error">Typo / OCR error</option>
            <option value="missing_diacritic">Missing diacritic</option>
            <option value="wrong_letter_boundary">{boundary_opt_label}</option>
            <option value="broken_footnote">Broken footnote</option>
            <option value="damaged_or_missing_scan">Damaged / missing scan</option>
          </select>
          <button type="button" id="btn-flag-page">Flag Page</button>
          <button type="button" id="btn-export-json">Download proposal.json</button>
        </div>
        <div class="feedback-msg" id="signoff-feedback" role="status"></div>
      </div>
    </section>
  </main>
  <script src="app.js" defer></script>
</body>
</html>
"""


def _build_volume_audit_index(ast: CollectionAST) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    letters_summary = [
        {
            "letter_id": ltr.letter_id,
            "unit_kind": ltr.unit_kind,
            "sequence_index": ltr.sequence_index,
            "start_page": ltr.start_page,
            "end_page": ltr.end_page,
            "start_block_id": ltr.block_ids[0] if ltr.block_ids else "",
            "end_block_id": ltr.block_ids[-1] if ltr.block_ids else "",
            "sender": ltr.metadata.sender_display or "",
            "recipient": ltr.metadata.recipient_display or "",
            "dateline": ltr.metadata.dateline_plain or "",
            "letter_number_label": ltr.metadata.letter_number_label or "",
            "confidence": ltr.boundary_confidence,
            "missing_sender": False if ltr.unit_kind == "diary_entry" else not bool((ltr.metadata.sender_display or "").strip()),
            "missing_recipient": False if ltr.unit_kind == "diary_entry" else not bool((ltr.metadata.recipient_display or "").strip()),
            "missing_date": not bool((ltr.metadata.dateline_plain or "").strip()),
            "missing_dateline": not bool((ltr.metadata.dateline_plain or "").strip()),
        }
        for ltr in ast.letters
    ]
    footnotes_summary = [
        {
            "footnote_id": fn.footnote_id,
            "label": fn.label,
            "origin_page": fn.origin_page,
            "is_orphan": bool(fn.is_orphan),
            "ref_count": len(fn.referenced_in_block_ids),
        }
        for fn in ast.footnotes.values()
    ]
    return letters_summary, footnotes_summary


def render_proofing_studio(
    ast: CollectionAST,
    edition_dir: str | Path,
    *,
    proof_ledger: dict[str, Any] | None = None,
    run_dir: str | Path | None = None,
    source_pdf: str | Path | None = None,
    bundle_scans: bool = False,
    relay_url: str = "",
    has_book_web: bool = True,
    has_letters: bool = True,
) -> dict[str, Any]:
    """Render Safe-DOM Distributed Proofreaders (`P1 -> P2`) Studio into `<edition_dir>/proofing/`."""
    ed_root = Path(edition_dir)
    proof_dir = ed_root / "proofing"
    pages_dir = proof_dir / "pages"
    scans_dir = proof_dir / "scans"
    pages_dir.mkdir(parents=True, exist_ok=True)

    should_bundle = bundle_scans or (not bool(ast.archive_id))
    bundled_scans = (
        _bundle_local_scans(
            ast,
            scans_dir,
            run_dir=Path(run_dir) if run_dir else None,
            source_pdf=Path(source_pdf) if source_pdf else None,
            overwrite=bool(bundle_scans),
        )
        if should_bundle
        else ({} if ast.archive_id else _collect_existing_local_scans(scans_dir))
    )

    ledger_pages = (proof_ledger or {}).get("pages") or {}
    findings_by_page: dict[int, list[dict[str, Any]]] = {}
    for finding in ast.findings:
        if finding.page_number is not None:
            findings_by_page.setdefault(finding.page_number, []).append(finding.model_dump(mode="json"))

    letters_by_page: dict[int, list[dict[str, Any]]] = {}
    for ltr in ast.letters:
        for pnum in range(ltr.start_page, ltr.end_page + 1):
            letters_by_page.setdefault(pnum, []).append(
                {
                    "letter_id": ltr.letter_id,
                    "unit_kind": ltr.unit_kind,
                    "sequence_index": ltr.sequence_index,
                    "is_start": pnum == ltr.start_page,
                    "start_block_id": ltr.block_ids[0] if ltr.block_ids else "",
                    "end_block_id": ltr.block_ids[-1] if ltr.block_ids else "",
                    "letter_number_label": ltr.metadata.letter_number_label or "",
                    "sender": ltr.metadata.sender_display or "",
                    "recipient": ltr.metadata.recipient_display or "",
                    "dateline": ltr.metadata.dateline_plain or "",
                    "confidence": ltr.boundary_confidence,
                }
            )

    pages_to_emit = list(ast.pages)
    if not pages_to_emit and ast.total_pages > 0:
        pages_to_emit = [PageIR(page_number=p) for p in range(1, ast.total_pages + 1)]

    raw_applied_map = (ast.proof_summary or {}).get("applied_ids_by_page") or {}
    page_summaries: list[dict[str, Any]] = []
    for page in pages_to_emit:
        pnum = page.page_number
        applied_ids = [
            str(cid)
            for cid in (raw_applied_map.get(pnum) or raw_applied_map.get(str(pnum)) or [])
        ]
        shard, summary = _build_page_shard(
            page,
            page_letters=letters_by_page.get(pnum, []),
            page_findings=findings_by_page.get(pnum, []),
            ledger_entry=ledger_pages.get(str(pnum)) or {},
            local_scan=bundled_scans.get(pnum),
            archive_id=ast.archive_id,
            applied_correction_ids=applied_ids,
        )
        atomic_write_json(pages_dir / f"p{pnum:04d}.json", shard)
        page_summaries.append(summary)

    from lanterns.core.models import BLOCK_ALIGNMENTS, BLOCK_TYPES

    letters_summary, footnotes_summary = _build_volume_audit_index(ast)
    manifest = {
        "schema_version": "1.0.0",
        "book_id": ast.book_id,
        "title": ast.title,
        "genre": ast.genre,
        "active_run_id": ast.active_run_id,
        "archive_id": ast.archive_id,
        "relay_url": relay_url,
        "diacritics": list(DIACRITIC_PALETTE),
        "block_types": list(BLOCK_TYPES),
        "alignments": list(BLOCK_ALIGNMENTS),
        "workbenches_url": "workbenches.json",
        "letter_count": len(letters_summary),
        "footnote_count": len(footnotes_summary),
        "pages": page_summaries,
    }
    workbenches = {
        "letters": letters_summary,
        "footnotes": footnotes_summary,
    }
    atomic_write_text(
        proof_dir / "manifest.json",
        json.dumps(manifest, ensure_ascii=False, separators=(",", ":")) + "\n",
    )
    atomic_write_text(
        proof_dir / "workbenches.json",
        json.dumps(workbenches, ensure_ascii=False, separators=(",", ":")) + "\n",
    )
    atomic_write_text(proof_dir / "styles.css", PROOFING_CSS)
    atomic_write_text(proof_dir / "app.js", PROOFING_JS)
    atomic_write_text(
        proof_dir / "index.html",
        _build_studio_index_html(ast, has_book_web=has_book_web, has_letters=has_letters, relay_url=relay_url),
    )
    return {
        "proofing_index": str(proof_dir / "index.html"),
        "manifest_path": str(proof_dir / "manifest.json"),
        "workbenches_path": str(proof_dir / "workbenches.json"),
        "shard_count": len(page_summaries),
        "bundled_scans": len(bundled_scans),
    }
