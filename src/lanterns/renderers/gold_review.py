"""ROLE: Build the local gold-page review tool: scan beside editable gold text, for human verification (D35).
INPUTS: `benchmarks/epistolary_exam/` (manifest, gold files, scans).
OUTPUTS: A static folder (index.html, review.js, review.css, pages/*.png) under `workspace/builds/previews/`.
INVARIANT: Safe DOM only (createElement + textContent, no raw-HTML insertion) under a strict CSP; the page never
           writes to the repository. It downloads a review file that `lanterns gold-intake` checks and applies.
"""

from __future__ import annotations

import html
import json
import shutil
from pathlib import Path
from typing import Any, get_args

from lanterns.core.models import BlockType
from lanterns.renderers.html_utils import atomic_write_text
from lanterns.validation.gold_standard import manifest_entries, gold_file_sha256, load_gold_pages

_CSP = (
    "default-src 'none'; img-src 'self'; style-src 'self'; script-src 'self'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def _page_payload(exam_dir: Path, out_dir: Path, page_id: str, page: Any, entry: dict[str, Any]) -> dict[str, Any]:
    scan_rel = str(entry.get("page_image") or f"pages/{page_id}.png")
    target = out_dir / "pages" / Path(scan_rel).name
    shutil.copy2(exam_dir / scan_rel, target)
    return {
        "page_id": page_id,
        "split": entry.get("split"),
        "book": entry.get("book_title") or entry.get("book_id") or entry.get("source_pdf") or "",
        "year": entry.get("year"),
        "scan": f"pages/{target.name}",
        "base_sha256": gold_file_sha256(exam_dir, page_id),
        "page": page.model_dump(mode="json"),
    }


def _embed_json(payload: dict[str, Any]) -> str:
    # `<` escaped as < keeps any text (even "</script>") inert inside the data element and is still valid JSON.
    return json.dumps(payload, ensure_ascii=False).replace("<", "\\u003c")


def render_gold_review(exam_dir: Path, out_dir: Path) -> Path:
    """Write the review tool for every gold page; returns the index.html path."""
    entries = manifest_entries(exam_dir)
    gold = load_gold_pages(exam_dir)
    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "pages").mkdir(parents=True)
    payload = {
        "block_types": list(get_args(BlockType)),
        "pages": [_page_payload(exam_dir, out_dir, pid, page, entries[pid]) for pid, page in gold.items()],
    }
    index = out_dir / "index.html"
    csp_attr = html.escape(_CSP, quote=False).replace('"', "&quot;")
    atomic_write_text(index, _INDEX_HTML.replace("__CSP__", csp_attr).replace("__DATA__", _embed_json(payload)))
    atomic_write_text(out_dir / "review.js", REVIEW_JS)
    atomic_write_text(out_dir / "review.css", REVIEW_CSS)
    return index


_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <meta http-equiv="Content-Security-Policy" content="__CSP__" />
  <meta name="referrer" content="no-referrer" />
  <title>Gold page review · Paper Lanterns</title>
  <link rel="stylesheet" href="review.css" />
</head>
<body>
  <header class="top">
    <h1>Gold page review</h1>
    <label class="reviewer">Your name <input id="reviewer" type="text" autocomplete="name" /></label>
    <span id="progress" class="progress"></span>
    <button id="download" type="button" class="primary">Download my review</button>
  </header>
  <details class="help">
    <summary>How to review a page</summary>
    <ol>
      <li>Read the scan on the left against the text on the right, block by block. Zoom in for small print.</li>
      <li>Check every character: spelling as printed (never modernized), long-s ſ, accents, quotes ‘ ’ “ ”, dashes — –, and non-English scripts.</li>
      <li>Check each block's label (body, signature, footnote …) and the tick for “a new letter starts here”.</li>
      <li>To fix text, open “Edit text”. Tags: &lt;i&gt; italic, &lt;sc&gt; small capitals, &lt;sup&gt; superscript, &lt;fnref&gt; footnote marker in the text, &lt;unclear&gt; damaged print.</li>
      <li>When the page matches the scan exactly, press “Looks right — mark verified”. Your work is saved in this browser as you go.</li>
      <li>When you are done (or want to stop), press “Download my review” and hand the file over to be applied.</li>
    </ol>
  </details>
  <div class="layout">
    <nav aria-label="Gold pages"><ol id="page-list"></ol></nav>
    <main id="review" aria-live="polite"></main>
  </div>
  <script type="application/json" id="gold-data">__DATA__</script>
  <script src="review.js" defer></script>
</body>
</html>
"""

REVIEW_CSS = """:root { --ink: #1d1b16; --muted: #6b655a; --line: #d9d3c7; --paper: #fbf9f4; --accent: #7a4b12; --ok: #2f6b3a; --warn: #9a5b00; }
* { box-sizing: border-box; }
body { margin: 0; font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; color: var(--ink); background: var(--paper); }
.top { display: flex; gap: 1rem; align-items: center; flex-wrap: wrap; padding: .6rem 1rem; border-bottom: 1px solid var(--line); background: #fff; position: sticky; top: 0; z-index: 2; }
.top h1 { font-size: 1.1rem; margin: 0 auto 0 0; }
.reviewer input { margin-left: .4rem; padding: .3rem .5rem; border: 1px solid var(--line); border-radius: 4px; }
.progress { color: var(--muted); font-size: .9rem; }
button { font: inherit; padding: .35rem .8rem; border: 1px solid var(--line); border-radius: 4px; background: #fff; cursor: pointer; }
button:hover { border-color: var(--accent); }
button.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
button.verified { background: var(--ok); color: #fff; border-color: var(--ok); }
.help { margin: .5rem 1rem; color: var(--muted); }
.layout { display: grid; grid-template-columns: 19rem 1fr; min-height: calc(100vh - 4rem); }
nav { border-right: 1px solid var(--line); overflow-y: auto; max-height: calc(100vh - 4rem); position: sticky; top: 3.2rem; }
nav ol { list-style: none; margin: 0; padding: 0; }
nav button { width: 100%; text-align: left; border: 0; border-bottom: 1px solid var(--line); border-radius: 0; padding: .45rem .7rem; font-size: .85rem; display: flex; justify-content: space-between; gap: .5rem; }
nav button span:first-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
nav button[aria-current="true"] { background: #f1e8d8; }
.badge { font-size: .72rem; padding: 0 .4rem; border-radius: 3px; background: #ece7dc; white-space: nowrap; }
.badge.human_verified, .badge.local-verified { background: var(--ok); color: #fff; }
.badge.local-edited { background: var(--warn); color: #fff; }
main { display: grid; grid-template-columns: 1fr 1fr; gap: 1rem; padding: 1rem; align-items: start; }
.scan-pane { position: sticky; top: 3.6rem; }
.scan-tools { display: flex; gap: .4rem; align-items: center; margin-bottom: .4rem; }
.scan-box { overflow: auto; max-height: calc(100vh - 7rem); border: 1px solid var(--line); background: #fff; }
.scan-box img { display: block; width: 100%; height: auto; }
.meta { color: var(--muted); font-size: .85rem; margin: 0 0 .6rem; }
.notes { background: #fff7e6; border: 1px solid #f0d9a8; border-radius: 4px; padding: .6rem .8rem; white-space: pre-wrap; font-size: .9rem; margin-bottom: .8rem; }
.notes h3 { margin: 0 0 .3rem; font-size: .9rem; }
.page-flags { display: grid; gap: .3rem; margin-bottom: .8rem; font-size: .9rem; }
.block { background: #fff; border: 1px solid var(--line); border-radius: 6px; padding: .6rem .7rem; margin-bottom: .6rem; }
.block.furniture { opacity: .75; border-style: dashed; }
.block-head { display: flex; gap: .4rem; align-items: center; flex-wrap: wrap; font-size: .85rem; margin-bottom: .4rem; }
.block-head .num { color: var(--muted); min-width: 1.6rem; }
.block-head select, .block-head input[type=text] { font: inherit; padding: .15rem .3rem; }
.block-head .spacer { flex: 1; }
.block-head button { padding: .1rem .45rem; font-size: .8rem; }
.preview { font-family: Georgia, "Noto Serif", "Noto Serif Devanagari", "Noto Serif Bengali", "Noto Naskh Arabic", serif; font-size: 1.12rem; line-height: 1.6; white-space: normal; overflow-wrap: anywhere; }
.preview .sc { font-variant: small-caps; }
.preview .fnref { color: var(--accent); font-weight: 600; }
.preview .unclear { background: #fde2e2; border-bottom: 2px dotted #b33; }
.preview .special { background: #e3efff; outline: 1px solid #9fc0ef; border-radius: 2px; }
.preview .empty { color: var(--muted); font-style: italic; }
textarea { width: 100%; min-height: 5rem; font: 1rem/1.5 ui-monospace, "Noto Sans Mono", monospace; padding: .4rem; border: 1px solid var(--line); border-radius: 4px; }
.verify-bar { display: grid; gap: .5rem; margin-top: 1rem; padding-top: .8rem; border-top: 1px solid var(--line); }
.row { display: flex; gap: .5rem; flex-wrap: wrap; align-items: center; }
@media (max-width: 900px) { .layout, main { grid-template-columns: 1fr; } nav { position: static; max-height: 12rem; } .scan-pane { position: static; } }
"""

REVIEW_JS = r"""'use strict';
/* Paper Lanterns gold review. Builds every node with createElement/textContent; never parses HTML strings. */
(function () {
  const DATA = JSON.parse(document.getElementById('gold-data').textContent);
  const TYPES = DATA.block_types;
  const FURNITURE = new Set(['running_header', 'folio', 'scanner_residue', 'noise']);
  const TAG_RE = /<(\/?)(i|b|sc|sup|sub|unclear|fnref)>/g;
  const SPECIAL_RE = /[^\u0000-\u007f]/u;
  const LETTER_OR_MARK = /[\p{L}\p{M}]/u;
  const KEY = (id) => 'gold-review:' + id;
  const state = new Map();
  let current = 0;
  let showSpecial = true;
  let zoom = 100;

  function el(tag, props, children) {
    const node = document.createElement(tag);
    Object.entries(props || {}).forEach(([k, v]) => {
      if (k === 'text') node.textContent = v;
      else if (k === 'class') node.className = v;
      else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
      else if (v === true) node.setAttribute(k, '');
      else if (v !== false && v !== null && v !== undefined) node.setAttribute(k, String(v));
    });
    (children || []).forEach((c) => node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c));
    return node;
  }

  function clone(obj) { return JSON.parse(JSON.stringify(obj)); }

  function load() {
    DATA.pages.forEach((p) => {
      let saved = null;
      try { saved = JSON.parse(localStorage.getItem(KEY(p.page_id)) || 'null'); } catch (e) { saved = null; }
      const fresh = saved && saved.base_sha256 === p.base_sha256;
      state.set(p.page_id, fresh ? saved : { base_sha256: p.base_sha256, page: clone(p.page), verified: false, comment: '' });
    });
    document.getElementById('reviewer').value = localStorage.getItem('gold-review:reviewer') || '';
  }

  function save(id) { localStorage.setItem(KEY(id), JSON.stringify(state.get(id))); renderList(); renderProgress(); }

  function isEdited(p) { return JSON.stringify(state.get(p.page_id).page) !== JSON.stringify(p.page); }

  function badgeFor(p) {
    const s = state.get(p.page_id);
    if (s.verified) return ['verified (you)', 'local-verified'];
    if (isEdited(p)) return ['edited', 'local-edited'];
    return [p.page.verification.status.replace('_', ' '), p.page.verification.status];
  }

  function appendText(parent, text) {
    text.split('\n').forEach((line, i) => {
      if (i > 0) parent.appendChild(el('br'));
      if (!showSpecial) { parent.appendChild(document.createTextNode(line)); return; }
      let run = '';
      for (const ch of line) {
        if (SPECIAL_RE.test(ch) && LETTER_OR_MARK.test(ch)) {
          if (run) { parent.appendChild(document.createTextNode(run)); run = ''; }
          parent.appendChild(el('span', { class: 'special', title: 'U+' + ch.codePointAt(0).toString(16).toUpperCase().padStart(4, '0'), text: ch }));
        } else run += ch;
      }
      if (run) parent.appendChild(document.createTextNode(run));
    });
  }

  const TAG_NODE = { i: ['em', ''], b: ['strong', ''], sc: ['span', 'sc'], sup: ['sup', ''], sub: ['sub', ''], unclear: ['span', 'unclear'], fnref: ['sup', 'fnref'] };

  function renderTagged(text) {
    const root = el('div', { class: 'preview' });
    if (!text) { root.appendChild(el('span', { class: 'empty', text: '(no text: decorative or blank)' })); return root; }
    const stack = [root];
    let last = 0;
    for (const m of text.matchAll(TAG_RE)) {
      appendText(stack[stack.length - 1], text.slice(last, m.index));
      last = m.index + m[0].length;
      if (m[1] === '/') { if (stack.length > 1) stack.pop(); continue; }
      const [tag, cls] = TAG_NODE[m[2]];
      const node = el(tag, cls ? { class: cls, title: m[2] === 'unclear' ? 'damaged in print' : null } : {});
      stack[stack.length - 1].appendChild(node);
      stack.push(node);
    }
    appendText(stack[stack.length - 1], text.slice(last));
    return root;
  }

  function renderList() {
    const list = document.getElementById('page-list');
    list.replaceChildren(...DATA.pages.map((p, i) => {
      const [label, cls] = badgeFor(p);
      return el('li', {}, [el('button', { type: 'button', 'aria-current': i === current ? 'true' : 'false', onclick: () => { current = i; render(); } },
        [el('span', { text: p.page_id }), el('span', { class: 'badge ' + cls, text: label })])]);
    }));
  }

  function renderProgress() {
    const done = DATA.pages.filter((p) => state.get(p.page_id).verified || p.page.verification.status === 'human_verified').length;
    document.getElementById('progress').textContent = done + ' of ' + DATA.pages.length + ' pages verified';
  }

  function mutate(id, fn) { const s = state.get(id); fn(s.page); s.verified = false; save(id); render(); }

  function blockCard(id, page, idx) {
    const b = page.blocks[idx];
    const select = el('select', { 'aria-label': 'Block label', onchange: (e) => mutate(id, (pg) => { pg.blocks[idx].type = e.target.value; }) },
      TYPES.map((t) => el('option', { value: t, selected: t === b.type, text: t.replace(/_/g, ' ') })));
    const head = [el('span', { class: 'num', text: String(idx + 1) }), select];
    if (b.type === 'footnote') {
      head.push(el('label', {}, ['marker ', el('input', { type: 'text', size: 4, value: b.note_label || '',
        onchange: (e) => mutate(id, (pg) => { pg.blocks[idx].note_label = e.target.value.trim() || null; }) })]));
    }
    head.push(el('label', {}, [el('input', { type: 'checkbox', checked: b.epistolary_transition === 'starts_new_letter',
      onchange: (e) => mutate(id, (pg) => { pg.blocks[idx].epistolary_transition = e.target.checked ? 'starts_new_letter' : 'none'; }) }), ' a new letter starts here']));
    head.push(el('span', { class: 'spacer' }));
    head.push(el('button', { type: 'button', title: 'Move up', 'aria-label': 'Move block up', disabled: idx === 0,
      onclick: () => mutate(id, (pg) => { pg.blocks.splice(idx - 1, 0, pg.blocks.splice(idx, 1)[0]); }) }, ['↑']));
    head.push(el('button', { type: 'button', title: 'Move down', 'aria-label': 'Move block down', disabled: idx === page.blocks.length - 1,
      onclick: () => mutate(id, (pg) => { pg.blocks.splice(idx + 1, 0, pg.blocks.splice(idx, 1)[0]); }) }, ['↓']));
    head.push(el('button', { type: 'button', title: 'Add an empty block below', onclick: () => mutate(id, (pg) => {
      pg.blocks.splice(idx + 1, 0, { type: 'body', text: '', epistolary_transition: 'none', note_label: null }); }) }, ['+ block']));
    head.push(el('button', { type: 'button', title: 'Delete this block', onclick: () => {
      if (window.confirm('Delete block ' + (idx + 1) + '?')) mutate(id, (pg) => { pg.blocks.splice(idx, 1); }); } }, ['delete']));
    const preview = renderTagged(b.text);
    const area = el('textarea', { 'aria-label': 'Block ' + (idx + 1) + ' text', spellcheck: 'false' });
    area.value = b.text;
    area.addEventListener('input', () => {
      const s = state.get(id);
      s.page.blocks[idx].text = area.value.normalize('NFC');
      s.verified = false;
      preview.replaceWith(renderTagged(s.page.blocks[idx].text));
      save(id);
    });
    area.addEventListener('change', () => render());
    return el('section', { class: 'block' + (FURNITURE.has(b.type) ? ' furniture' : '') },
      [el('div', { class: 'block-head' }, head), preview, el('details', {}, [el('summary', { text: 'Edit text' }), area])]);
  }

  function flag(id, page, key, label) {
    return el('label', {}, [el('input', { type: 'checkbox', checked: !!page[key], onchange: (e) => mutate(id, (pg) => { pg[key] = e.target.checked; }) }), ' ' + label]);
  }

  function render() {
    const p = DATA.pages[current];
    const s = state.get(p.page_id);
    const page = s.page;
    const img = el('img', { src: p.scan, alt: 'Scan of ' + p.page_id });
    img.style.width = zoom + '%';
    const setZoom = (z) => { zoom = Math.max(50, Math.min(400, z)); img.style.width = zoom + '%'; zoomLabel.textContent = zoom + '%'; };
    const zoomLabel = el('span', { text: zoom + '%' });
    const scan = el('section', { class: 'scan-pane', 'aria-label': 'Scan' }, [
      el('div', { class: 'scan-tools' }, [
        el('button', { type: 'button', 'aria-label': 'Zoom out', onclick: () => setZoom(zoom - 25) }, ['−']),
        zoomLabel,
        el('button', { type: 'button', 'aria-label': 'Zoom in', onclick: () => setZoom(zoom + 25) }, ['+']),
        el('button', { type: 'button', onclick: () => setZoom(100) }, ['fit width']),
      ]),
      el('div', { class: 'scan-box' }, [img]),
    ]);
    const v = page.verification;
    const textPane = el('section', { 'aria-label': 'Gold text' }, [
      el('h2', { text: p.page_id }),
      el('p', { class: 'meta', text: [p.book, p.year, p.split === 'held_out' ? 'held-out page' : 'tuning page', 'drafted from ' + v.drafted_from].filter(Boolean).join(' · ') }),
      el('div', { class: 'notes' }, [el('h3', { text: 'What the AI checker changed and was unsure about' }), v.notes || 'No notes.']),
      el('div', { class: 'row' }, [
        el('label', {}, [el('input', { type: 'checkbox', checked: showSpecial, onchange: (e) => { showSpecial = e.target.checked; render(); } }), ' highlight special characters']),
      ]),
      el('div', { class: 'page-flags' }, [
        el('label', {}, ['Printed page number ', el('input', { type: 'text', size: 8, value: page.printed_folio || '',
          onchange: (e) => mutate(p.page_id, (pg) => { pg.printed_folio = e.target.value.trim() || null; }) })]),
        flag(p.page_id, page, 'continues_from_prev', 'the first paragraph continues from the previous page (not indented)'),
        flag(p.page_id, page, 'continues_to_next', 'the last paragraph runs on to the next page'),
      ]),
      ...page.blocks.map((_, i) => blockCard(p.page_id, page, i)),
      el('div', { class: 'verify-bar' }, [
        el('label', {}, ['Comment for this page (optional)', el('textarea', { onchange: (e) => { s.comment = e.target.value; save(p.page_id); } }, [s.comment || ''])]),
        el('div', { class: 'row' }, [
          el('button', { type: 'button', class: s.verified ? 'verified' : 'primary', onclick: () => { s.verified = !s.verified; save(p.page_id); render(); } },
            [s.verified ? '✓ Verified — click to undo' : 'Looks right — mark verified']),
          el('button', { type: 'button', onclick: () => {
            if (!window.confirm('Throw away your changes to this page?')) return;
            state.set(p.page_id, { base_sha256: p.base_sha256, page: clone(p.page), verified: false, comment: '' }); save(p.page_id); render(); } }, ['Undo my changes on this page']),
          el('button', { type: 'button', disabled: current === DATA.pages.length - 1, onclick: () => { current += 1; render(); window.scrollTo(0, 0); } }, ['Next page →']),
        ]),
      ]),
    ]);
    document.getElementById('review').replaceChildren(scan, textPane);
    renderList();
    renderProgress();
  }

  function download() {
    const reviewer = document.getElementById('reviewer').value.trim();
    if (!reviewer) { window.alert('Please type your name at the top first.'); return; }
    const pages = DATA.pages.filter((p) => state.get(p.page_id).verified || isEdited(p) || state.get(p.page_id).comment)
      .map((p) => { const s = state.get(p.page_id); return { page_id: p.page_id, base_sha256: s.base_sha256, verified: s.verified, comment: s.comment || '', page: s.page }; });
    if (!pages.length) { window.alert('Nothing to download yet: no page is edited or verified.'); return; }
    const blob = new Blob([JSON.stringify({ schema: 'gold-review-v1', reviewer: reviewer, pages: pages }, null, 2)], { type: 'application/json' });
    const stamp = new Date().toISOString().slice(0, 16).replace(/[-:T]/g, '');
    const a = el('a', { href: URL.createObjectURL(blob), download: 'gold-review-' + stamp + '.json' });
    document.body.appendChild(a); a.click(); a.remove();
  }

  document.getElementById('reviewer').addEventListener('change', (e) => localStorage.setItem('gold-review:reviewer', e.target.value.trim()));
  document.getElementById('download').addEventListener('click', download);
  load();
  render();
})();
"""
