"""Test-first WS-10 Proofing Studio UX & Relay Integration tests (A5-13, A5-14, A5-15, A5-17, A5-18)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from lanterns.core.models import EpistolaryMetadata, FootnoteItem, ValidationFinding
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.epistolary.corrections import intake_proposal, load_letter_map, save_letter_map
from lanterns.renderers import render_complete_edition
from lanterns.renderers.proofing_studio import STRICT_CSP
from lanterns.validation import validate_compiled_edition
from tests.conftest import make_block, make_page


def test_ws10_proofing_studio_ux_workbenches_queues_diff_a11y_and_node_vm(tmp_path: Path) -> None:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "I.", bbox=[0, 0, 0, 0], epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Alpha opening with <unclear>blur</unclear> text."),
            ],
            printed_folio="1",
        ),
        make_page(
            2,
            [
                make_block("p0002-b0001", 2, "body", "Second leaf prose with info advisory only."),
            ],
            printed_folio="2",
        ),
        make_page(
            3,
            [
                make_block("p0003-b0001", 3, "letter_header", "II.", epistolary_transition="starts_new_letter"),
                make_block("p0003-b0002", 3, "body", "Third leaf missing footnote target.<fnref>9</fnref>"),
                make_block("p0003-b0003", 3, "footnote", "9 Orphan note.", note_label="9"),
            ],
            printed_folio="3",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="ws10-proof", title="WS10 Proofing Studio")
    ast.letters[0].metadata = EpistolaryMetadata(
        sender_display="Swami Vivekananda",
        recipient_display="Mary Hale",
        dateline_plain="1896",
        letter_number_label="I.",
        incipit="Alpha opening",
    )
    ast.letters[1].metadata = EpistolaryMetadata(
        sender_display="",
        recipient_display="",
        dateline_plain="",
        letter_number_label="II.",
        incipit="Third leaf",
    )
    ast.footnotes = {
        "fn-p0003-9": FootnoteItem(
            footnote_id="fn-p0003-9",
            label="9",
            origin_page=3,
            origin_folio="3",
            is_orphan=True,
            block_ids=["p0003-b0003"],
            tagged_text="9 Orphan note.",
            plain_text="9 Orphan note.",
        )
    }
    ast.letters[1].footnote_ids = ["fn-p0003-9"]
    ast.sections[0].footnote_ids = ["fn-p0003-9"]
    ast.findings = [
        ValidationFinding(
            code="unclear_span",
            severity="info",
            page_number=1,
            block_id="p0001-b0002",
            message="Unclear reading on leaf 1",
        ),
        ValidationFinding(
            code="diacritic_drift_advisory",
            severity="info",
            page_number=2,
            block_id="p0002-b0001",
            message="Info-only advisory",
        ),
        ValidationFinding(
            code="unmatched_callout",
            severity="warning",
            page_number=3,
            block_id="p0003-b0002",
            message="Unmatched callout 9",
        ),
    ]

    ed_dir = tmp_path / "ed"
    ed_dir.mkdir(parents=True)
    render_complete_edition(
        ast,
        ed_dir,
        relay_url="https://proof.paperlanterns.org",
        include_proofing=True,
    )

    proof_dir = ed_dir / "proofing"
    manifest = json.loads((proof_dir / "manifest.json").read_text(encoding="utf-8"))
    workbenches = json.loads((proof_dir / "workbenches.json").read_text(encoding="utf-8"))
    index_html = (proof_dir / "index.html").read_text(encoding="utf-8")
    styles_css = (proof_dir / "styles.css").read_text(encoding="utf-8")
    app_js = (proof_dir / "app.js").read_text(encoding="utf-8")

    # Security & A5-18 clean HTML checks
    assert "'unsafe-inline'" not in STRICT_CSP
    assert "innerHTML" not in app_js and "outerHTML" not in app_js and "insertAdjacentHTML" not in app_js
    assert "OpenSeadragon" not in app_js
    assert 'hidden="hidden"' not in index_html
    assert ":focus-visible" in styles_css
    assert 'id="btn-zoom-out" aria-label=' in index_html
    assert 'id="btn-zoom-in" aria-label=' in index_html
    assert 'id="queue-selector"' in index_html
    assert 'id="toggle-p2-diff"' in index_html
    assert 'id="btn-crop-hotspot" aria-pressed="false"' in index_html
    assert 'id="btn-workbench-letters"' in index_html
    assert 'id="btn-workbench-footnotes"' in index_html

    # A5-13, A5-17 & A5-18 compact manifest + lazy workbenches telemetry (no unclear double-counting)
    assert "letters" not in manifest and "footnotes" not in manifest
    assert manifest["workbenches_url"] == "workbenches.json"
    assert manifest["letter_count"] == 2 and manifest["footnote_count"] == 1
    pages_by_num = {p["page_number"]: p for p in manifest["pages"]}
    assert pages_by_num[1]["unclear_count"] == 1
    assert pages_by_num[2]["info_count"] == 1 and pages_by_num[2]["warning_count"] == 0
    assert pages_by_num[3]["warning_count"] == 1 and pages_by_num[3]["critical_fn_count"] == 1
    assert pages_by_num[3]["missing_metadata"] is True
    assert len(workbenches["letters"]) == 2
    assert workbenches["letters"][1]["missing_sender"] is True
    assert len(workbenches["footnotes"]) == 1 and workbenches["footnotes"][0]["is_orphan"] is True

    # Validate syntax with node --check and run full DOM behavior in Node VM
    node_bin = shutil.which("node")
    assert node_bin is not None
    chk = subprocess.run([node_bin, "--check", str(proof_dir / "app.js")], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, chk.stderr

    p1_json = (proof_dir / "pages" / "p0001.json").read_text(encoding="utf-8")
    p2_json = (proof_dir / "pages" / "p0002.json").read_text(encoding="utf-8")
    p3_json = (proof_dir / "pages" / "p0003.json").read_text(encoding="utf-8")

    harness = f"""
import assert from "node:assert/strict";
import crypto from "node:crypto";
import vm from "node:vm";

function makeNode(tag, id) {{
  const el = {{
    tagName: tag.toUpperCase(),
    id: id || "",
    className: "",
    textContent: "",
    value: "",
    type: "",
    disabled: false,
    readOnly: false,
    checked: false,
    focused: false,
    selectionStart: 0,
    selectionEnd: 0,
    scrollLeft: 0,
    scrollTop: 0,
    scrollWidth: 2000,
    scrollHeight: 3000,
    clientWidth: 500,
    clientHeight: 600,
    children: [],
    listeners: {{}},
    attrs: {{}},
    classList: {{
      set: new Set(),
      add(c) {{ this.set.add(c); }},
      remove(c) {{ this.set.delete(c); }},
      contains(c) {{ return this.set.has(c); }},
    }},
    appendChild(c) {{ this.children.push(c); return c; }},
    removeChild(c) {{ this.children = this.children.filter((x) => x !== c); }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    getAttribute(k) {{ return this.attrs[k] ?? null; }},
    addEventListener(ev, fn) {{ (this.listeners[ev] ||= []).push(fn); }},
    dispatchEvent(ev) {{ (this.listeners[ev.type] || []).forEach((fn) => fn(ev)); }},
    focus() {{ this.focused = true; (this.listeners.focus || []).forEach((fn) => fn({{ type: "focus" }})); }},
    scrollIntoView() {{}},
    setSelectionRange(a, b) {{ this.selectionStart = a; this.selectionEnd = b; }},
    click() {{ (this.listeners.click || []).forEach((fn) => fn({{ preventDefault() {{}} }})); }},
    get firstChild() {{ return this.children[0] || null; }},
  }};
  return el;
}}

const byId = {{}};
for (const [id, tag] of [
  ["scan-caption", "span"], ["scan-image", "img"], ["scan-stage", "div"], ["zoom-label", "span"],
  ["osd-hook", "div"], ["page-status-banner", "div"], ["blocks-container", "div"], ["epistolary-boundary-list", "div"],
  ["palette-bar", "div"], ["page-selector", "select"], ["queue-selector", "select"], ["toggle-p2-diff", "input"],
  ["p2-diff-summary", "div"], ["btn-crop-hotspot", "button"], ["btn-workbench-letters", "button"],
  ["btn-workbench-footnotes", "button"], ["workbench-drawer", "section"], ["reviewer-handle", "input"],
  ["reviewer-token", "input"], ["btn-prev-page", "button"], ["btn-next-page", "button"],
  ["btn-hotspot", "button"], ["btn-zoom-in", "button"], ["btn-zoom-out", "button"],
  ["btn-p1-save", "button"], ["btn-p2-verify", "button"], ["btn-needs-review", "button"],
  ["btn-flag-page", "button"], ["btn-claim-page", "button"], ["btn-export-json", "button"],
  ["signoff-feedback", "div"], ["active-bbox-rect", "rect"], ["scan-fallback-link", "a"],
  ["flag-reason", "select"], ["scan-error-box", "div"], ["scan-error-text", "span"],
]) byId[id] = makeNode(tag, id);
byId["queue-selector"].value = "prioritized";
byId["reviewer-handle"].value = "verifier_p2";

function walk(node, pred, acc = []) {{
  if (!node) return acc;
  if (pred(node)) acc.push(node);
  for (const c of node.children || []) walk(c, pred, acc);
  return acc;
}}

const docListeners = {{}};
const downloadedBlobs = [];
const pagesByFile = {{
  "pages/p0001.json": {p1_json},
  "pages/p0002.json": {p2_json},
  "pages/p0003.json": {p3_json},
}};
const context = {{
  console, setTimeout, clearTimeout, Date, Math, JSON, Array, Object, Number, String, Boolean, Error,
  Event: function(t) {{ this.type = t; }},
  TextEncoder,
  Blob: function(parts) {{ downloadedBlobs.push(parts.join("")); }},
  URL: {{ createObjectURL() {{ return "blob:test"; }}, revokeObjectURL() {{}} }},
  fetch: async (url) => {{
    const s = String(url);
    if (s === "manifest.json") return {{ ok: true, json: async () => ({json.dumps(manifest)}) }};
    if (s === "workbenches.json") return {{ ok: true, json: async () => ({json.dumps(workbenches)}) }};
    if (pagesByFile[s]) return {{ ok: true, json: async () => JSON.parse(JSON.stringify(pagesByFile[s])) }};
    if (s.includes("/api/status?")) {{
      return {{ ok: true, json: async () => ({{ ok: true, pages: [{{ page_number: 2, status: "p1_proofed", p1_reviewer_id: "alice_p1" }}] }}) }};
    }}
    if (s.includes("/api/page?")) {{
      const pn = Number(s.split("page_number=")[1]);
      if (pn === 3) {{
        return {{
          ok: true,
          json: async () => ({{
            ok: true, status: "p1_proofed", version: 1, p1_reviewer_id: "alice_p1", p2_verifier_id: null,
            p1_proposal: {{
              corrections: [{{ block_id: "p0003-b0002", op: "set_text", replacement_tagged_text: "Third leaf P1 fixed.<fnref>9</fnref>" }}],
            }},
            proposal: {{
              corrections: [{{ block_id: "p0003-b0002", op: "set_text", replacement_tagged_text: "Third leaf P1 fixed.<fnref>9</fnref>" }}],
            }},
          }}),
        }};
      }}
      return {{ ok: true, json: async () => ({{ ok: true, status: "unproofed", version: 0, proposal: null, p1_proposal: null }}) }};
    }}
    return {{ ok: false, status: 404, json: async () => ({{}}) }};
  }},
  window: {{
    crypto: crypto.webcrypto,
    location: {{ hash: "" }},
    confirm: () => true,
    addEventListener() {{}},
  }},
  document: {{
    body: makeNode("body", "body"),
    createElement: (tag) => makeNode(tag, ""),
    getElementById: (id) => byId[id] || null,
    querySelectorAll: () => [],
    addEventListener: (ev, fn) => {{ (docListeners[ev] ||= []).push(fn); }},
  }},
}};
context.window.fetch = context.fetch;
vm.runInNewContext({json.dumps(app_js)}, context);
await Promise.all((docListeners.DOMContentLoaded || []).map((fn) => fn()));
await new Promise((r) => setTimeout(r, 40));

// A5-18: live /api/status hydrated page 2 label cleanly
const selOpts = byId["page-selector"].children.map((o) => o.textContent);
assert.ok(selOpts.some((t) => t.includes("Leaf 2") && t.includes("[P1]")), "Missing P1 status hydration: " + selOpts.join("|"));

// A5-18: aria-labels on dynamic textarea and selects
const p1Tas = walk(byId["blocks-container"], (n) => n.tagName === "TEXTAREA");
const p1Sels = walk(byId["blocks-container"], (n) => n.tagName === "SELECT");
assert.ok(p1Tas.every((t) => t.getAttribute("aria-label")));
assert.ok(p1Sels.length >= 3 && p1Sels.every((s) => s.getAttribute("aria-label")));

// A5-15: auto-scroll #osd-hook on textarea focus + Crop Hotspot aria-pressed toggle + degenerate [0,0,0,0] bbox not coerced to 1000
p1Tas[1].focus();
assert.ok(byId["osd-hook"].scrollLeft > 0 || byId["osd-hook"].scrollTop > 0);
byId["btn-crop-hotspot"].click();
assert.equal(byId["zoom-label"].textContent, "275%");
assert.equal(byId["btn-crop-hotspot"].getAttribute("aria-pressed"), "true");
byId["btn-crop-hotspot"].click();
assert.equal(byId["zoom-label"].textContent, "100%");
assert.equal(byId["btn-crop-hotspot"].getAttribute("aria-pressed"), "false");
p1Tas[0].focus();
assert.equal(byId["active-bbox-rect"].getAttribute("width"), "10");
assert.equal(byId["active-bbox-rect"].getAttribute("height"), "10");

// A5-13: Prioritized queue advances Tier 0 (page 3) -> Tier 2 (page 1 -> page 2) without trapping
byId["btn-hotspot"].click();
await new Promise((r) => setTimeout(r, 40));
assert.equal(context.window.location.hash, "page-3");

// A5-14: P1 diff summary & P2 Diff Only filter only shows P1-changed block (p0003-b0002)
assert.ok(byId["p2-diff-summary"].textContent.includes("1"));
byId["toggle-p2-diff"].checked = true;
(byId["toggle-p2-diff"].listeners.change || [])[0]();
const diffTas = walk(byId["blocks-container"], (n) => n.tagName === "TEXTAREA");
assert.equal(diffTas.length, 1);
assert.equal(diffTas[0].value, "Third leaf P1 fixed.<fnref>9</fnref>");
assert.ok(byId["blocks-container"].children.some((c) => walk(c, (n) => n.className && n.className.includes("p2-diff-box")).length > 0));

// A5-15: clickable finding jump button focuses target block
byId["toggle-p2-diff"].checked = false;
(byId["toggle-p2-diff"].listeners.change || [])[0]();
const findingBtns = walk(byId["page-status-banner"], (n) => n.tagName === "BUTTON");
assert.ok(findingBtns.length === 1);
findingBtns[0].click();
assert.equal(walk(byId["blocks-container"], (n) => n.tagName === "TEXTAREA")[1].focused, true);

// A5-17 & A5-18: lazy workbenches.json + schema-valid letter_map_patch + P2 downgrade
byId["btn-workbench-letters"].click();
await new Promise((r) => setTimeout(r, 20));
assert.ok(walk(byId["workbench-drawer"], (n) => n.textContent && n.textContent.includes("Swami Vivekananda")).length >= 1);
byId["btn-workbench-footnotes"].click();
await new Promise((r) => setTimeout(r, 20));
assert.ok(walk(byId["workbench-drawer"], (n) => n.textContent && n.textContent.includes("Orphan")).length >= 1);

const metaInputs = walk(byId["epistolary-boundary-list"], (n) => n.tagName === "INPUT");
assert.ok(metaInputs.length >= 4);
metaInputs[1].value = "Sister Nivedita";
(metaInputs[1].listeners.input || [])[0]();
byId["btn-export-json"].click();
await new Promise((r) => setTimeout(r, 30));
const exp = JSON.parse(downloadedBlobs[downloadedBlobs.length - 1]);
assert.equal(exp.letter_map_patch.explicit_letters[0].start_block_id, "p0003-b0001");
assert.equal(exp.letter_map_patch.explicit_letters[0].letter_id, undefined);
assert.equal(exp.letter_map_patch.explicit_letters[0].end_block_id, undefined);
assert.equal(exp.letter_map_patch.explicit_letters[0].sender_display, "Sister Nivedita");
assert.equal(exp.letter_map_patch.explicit_letters[0].recipient_display, undefined);
assert.equal(exp.letter_map_patch.explicit_letters[0].dateline_plain, undefined);
assert.equal(exp.letter_map_patch.explicit_letters[0].sender, undefined);
assert.equal(exp.letter_map_patch.explicit_letters[0].reviewer, "verifier_p2");

// Test P2 diff empty message on leaf with no P1 changes (Alt+ArrowLeft inside textarea is ignored!)
await Promise.all((docListeners.keydown || []).map((fn) => fn({{ altKey: true, key: "ArrowLeft", target: metaInputs[1], preventDefault() {{}} }})));
await new Promise((r) => setTimeout(r, 20));
assert.equal(context.window.location.hash, "page-3", "Alt+ArrowLeft inside input must not navigate pages");

// Verify Alt+H cycles page 3 -> page 1 -> page 2 without trapping in Tier 0
byId["btn-hotspot"].click();
await new Promise((r) => setTimeout(r, 30));
assert.equal(context.window.location.hash, "page-1");
byId["btn-hotspot"].click();
await new Promise((r) => setTimeout(r, 30));
assert.equal(context.window.location.hash, "page-2");
byId["toggle-p2-diff"].checked = true;
(byId["toggle-p2-diff"].listeners.change || [])[0]();
assert.ok(byId["blocks-container"].children.some((c) => c.textContent && c.textContent.includes("No P1 vs baseline block changes")));
byId["toggle-p2-diff"].checked = false;
(byId["toggle-p2-diff"].listeners.change || [])[0]();

// A5-18: keyboard shortcuts Alt+ArrowLeft -> page 1
await Promise.all((docListeners.keydown || []).map((fn) => fn({{ altKey: true, key: "ArrowLeft", preventDefault() {{}} }})));
await new Promise((r) => setTimeout(r, 30));
assert.equal(context.window.location.hash, "page-1");

console.log(JSON.stringify({{ ok: true, proposal: exp }}));
"""
    vm_proc = subprocess.run([node_bin, "--input-type=module", "-e", harness], capture_output=True, text=True, check=False)
    assert vm_proc.returncode == 0, f"VM FAILED:\nSTDOUT: {vm_proc.stdout}\nSTDERR: {vm_proc.stderr}"
    proposal = json.loads(vm_proc.stdout.strip().splitlines()[-1])["proposal"]

    # Real schema-validated intake_proposal roundtrip against drifted letter_map IDs
    repo_sim = tmp_path / "repo"
    (repo_sim / "books" / "ws10-proof").mkdir(parents=True)
    save_letter_map(
        "ws10-proof",
        {
            "book_id": "ws10-proof",
            "explicit_letters": [
                {
                    "letter_id": "letter-0001",
                    "start_block_id": "p0003-b0001",
                    "slug": "custom-letter-2",
                    "boundary_confidence": "human_mapped",
                    "reviewer": "alice_p1",
                },
                {
                    "letter_id": ast.letters[1].letter_id,
                    "start_block_id": "p0099-b0001",
                    "end_block_id": "p0099-b0004",
                    "letter_number_label": "II",
                    "sender_display": "Human Curated Other Letter",
                    "boundary_confidence": "human_mapped",
                    "reviewer": "visual-audit",
                },
            ],
        },
        repo_root=repo_sim,
    )
    prop_path = tmp_path / "proposal.json"
    prop_path.write_text(json.dumps(proposal, indent=2), encoding="utf-8")
    intake_res = intake_proposal("ws10-proof", prop_path, repo_root=repo_sim)
    assert intake_res["kind"] == "correction_proposal"
    assert intake_res["recorded_signoffs"] == 1
    merged_lmap = load_letter_map("ws10-proof", repo_root=repo_sim)
    import jsonschema

    lmap_schema = json.loads((Path(__file__).resolve().parents[1] / "schemas" / "letter_map.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(merged_lmap, lmap_schema)
    assert len(merged_lmap["explicit_letters"]) == 2
    entry_a = next(x for x in merged_lmap["explicit_letters"] if x["start_block_id"] == "p0003-b0001")
    assert entry_a["sender_display"] == "Sister Nivedita"
    assert entry_a["letter_id"] == "letter-0001"
    assert entry_a["boundary_confidence"] == "human_mapped"
    assert entry_a["slug"] == "custom-letter-2"
    assert "recipient_display" not in entry_a and "dateline_plain" not in entry_a
    entry_b = next(x for x in merged_lmap["explicit_letters"] if x["start_block_id"] == "p0099-b0001")
    assert entry_b["letter_id"] == ast.letters[1].letter_id
    assert entry_b["sender_display"] == "Human Curated Other Letter"
    assert entry_b["letter_number_label"] == "II"
    assert entry_b["reviewer"] == "visual-audit"
    assert entry_b["boundary_confidence"] == "human_mapped"

    # Sequence-index-only entries (e.g. tolstoy-essays-letters-1903) must not collapse on intake
    seq_repo = tmp_path / "seq_repo"
    (seq_repo / "books" / "ws10-proof").mkdir(parents=True)
    seq_entries = [
        {"sequence_index": idx, "letter_number_label": f"L{idx}", "sender_display": f"Sender {idx}"}
        for idx in range(0, 4)
    ]
    save_letter_map("ws10-proof", {"book_id": "ws10-proof", "explicit_letters": seq_entries}, repo_root=seq_repo)
    intake_proposal("ws10-proof", prop_path, repo_root=seq_repo)
    seq_merged = load_letter_map("ws10-proof", repo_root=seq_repo)
    jsonschema.validate(seq_merged, lmap_schema)
    assert len(seq_merged["explicit_letters"]) == 5
    assert [e["sequence_index"] for e in seq_merged["explicit_letters"] if "sequence_index" in e] == [0, 1, 2, 3]

    # Verify compiled gate passes without hidden page-N anchors
    gate = validate_compiled_edition(ed_dir, ast, require_proofing=True)
    assert gate["ok"], gate
