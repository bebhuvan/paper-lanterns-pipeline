"""Adversarial hardening tests for Paper Lanterns Diary & Mixed modes (Step 1 audit findings)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

from lanterns.core.edition_overlay import EditionOverlay
from lanterns.core.models import EpistolaryMetadata, FootnoteItem
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.epistolary.structure_compile import compile_from_structure_plan
from lanterns.extraction import structure_pass
from lanterns.renderers import (
    render_complete_edition,
    render_letters_edition,
    render_markdown_and_tei,
)
from lanterns.renderers.render_hugo import (
    HugoEditionMeta,
    build_book_front_matter,
    build_hugo_bundle,
    build_letter_front_matter,
)
from lanterns.renderers.reports import render_edition_report
from lanterns.validation import validate_compiled_edition
from tests.conftest import make_block, make_page


def _build_diary_ast() -> Any:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "running_header", "1862", printed_folio="1"),
                make_block("p0001-b0002", 1, "heading", "CHAPTER I", heading_level=1, printed_folio="1"),
                make_block(
                    "p0001-b0003",
                    1,
                    "body",
                    "<i>Sept. 8.</i>—Cabinet met at noon in Washington.<fnref>1</fnref>",
                    epistolary_transition="starts_new_letter",
                    printed_folio="1",
                ),
                make_block("p0001-b0004", 1, "footnote", "1 Diary footnote.", note_label="1", printed_folio="1"),
            ],
            printed_folio="1",
        ),
        make_page(
            2,
            [
                make_block(
                    "p0002-b0001",
                    2,
                    "body",
                    "<i>Sunday night.</i> Quiet reflection without sender.",
                    epistolary_transition="starts_new_letter",
                    printed_folio="2",
                ),
            ],
            printed_folio="2",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="diary-hardening", title="Diary Hardening Vol I")
    ast = ast.model_copy(update={"genre": "diary"})
    ast.sections[0].kind = "chapter"
    ast.sections[0].title_plain = "CHAPTER I"
    ast.sections[0].title_tagged = "CHAPTER I"
    ast.letters[0] = ast.letters[0].model_copy(
        update={
            "letter_id": "entry-0001",
            "slug": "entry-0001-1862-09-08",
            "unit_kind": "diary_entry",
            "metadata": EpistolaryMetadata(
                dateline_plain="Sept. 8.",
                date_iso="1862-09-08",
                place="Washington",
                incipit="Cabinet met at noon in Washington.",
            ),
        }
    )
    ast.letters[1] = ast.letters[1].model_copy(
        update={
            "letter_id": "entry-0002",
            "slug": "entry-0002-undated",
            "unit_kind": "diary_entry",
            "metadata": EpistolaryMetadata(
                dateline_plain="Oct. 3, 1862",
                date_iso="1862-10-03",
                place="Hartford",
                incipit="Quiet reflection without sender.",
            ),
        }
    )
    ast.footnotes = {
        "fn-p0001-1": FootnoteItem(
            footnote_id="fn-p0001-1",
            label="1",
            origin_page=1,
            origin_folio="1",
            is_orphan=False,
            block_ids=["p0001-b0004"],
            tagged_text="1 Diary footnote.",
            plain_text="1 Diary footnote.",
        )
    }
    ast.letters[0].footnote_ids = ["fn-p0001-1"]
    ast.sections[0].footnote_ids = ["fn-p0001-1"]
    return ast


def _build_mixed_ast() -> Any:
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "heading", "1840", heading_level=1, printed_folio="1"),
                make_block(
                    "p0001-b0002",
                    1,
                    "body",
                    "<i>March 4th.</i>—Breakfasted with Wordsworth.",
                    epistolary_transition="starts_new_letter",
                    printed_folio="1",
                ),
            ],
            printed_folio="1",
        ),
        make_page(
            2,
            [
                make_block(
                    "p0002-b0001",
                    2,
                    "letter_header",
                    "TO THOMAS ROBINSON",
                    epistolary_transition="starts_new_letter",
                    printed_folio="2",
                ),
                make_block("p0002-b0002", 2, "salutation", "My dear Brother,", printed_folio="2"),
                make_block("p0002-b0003", 2, "body", "We set out tomorrow.", printed_folio="2"),
            ],
            printed_folio="2",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="mixed-hardening", title="Diary and Correspondence")
    ast = ast.model_copy(update={"genre": "mixed"})
    ast.letters[0] = ast.letters[0].model_copy(
        update={
            "letter_id": "entry-0001",
            "slug": "entry-0001-1840-03-04",
            "unit_kind": "diary_entry",
            "metadata": EpistolaryMetadata(
                dateline_plain="March 4th.",
                date_iso="1840-03-04",
                place="London",
                incipit="Breakfasted with Wordsworth.",
            ),
        }
    )
    ast.letters[1] = ast.letters[1].model_copy(
        update={
            "letter_id": "letter-0002",
            "slug": "letter-0002-1840-03-05",
            "unit_kind": "letter",
            "metadata": EpistolaryMetadata(
                sender_display="H. C. Robinson",
                recipient_display="Thomas Robinson",
                dateline_plain="March 5, 1840",
                date_iso="1840-03-05",
                place="Bury",
                incipit="We set out tomorrow.",
            ),
        }
    )
    return ast


def test_hugo_renderer_diary_and_mixed_fidelity() -> None:
    ast = _build_diary_ast()
    overlay = EditionOverlay(default_sender="Gideon Welles")
    meta = HugoEditionMeta(overlay=overlay)

    book_fm = build_book_front_matter(ast, meta)
    assert book_fm["genre"] == "diary"
    assert book_fm["kind_counts"] == {"diary_entry": 2}
    assert book_fm["month_counts"] == [["1862-09", 1], ["1862-10", 1]]
    assert book_fm["place_counts"] == [["Hartford", 1], ["Washington", 1]]
    assert book_fm["counts"]["diary_entries"] == 2
    assert book_fm["counts"]["letters"] == 2

    entry1_fm = build_letter_front_matter(ast.letters[0], ast, meta)
    assert entry1_fm["genre"] == "diary"
    assert entry1_fm["unit_kind"] == "diary_entry"
    assert entry1_fm["date_raw"] == "Sept. 8."
    assert entry1_fm["sender_full"] == "Gideon Welles"
    assert "Letter" not in entry1_fm["page_title"]
    assert entry1_fm["heading"] == "Entry 1"

    # Undated, senderless fallback must also say Entry, never Letter
    undated = ast.letters[1].model_copy(
        update={"metadata": EpistolaryMetadata(incipit="Late night note.")}
    )
    undated_fm = build_letter_front_matter(undated, ast, HugoEditionMeta())
    assert "Letter" not in undated_fm["page_title"]
    assert undated_fm["heading"] == "Entry 2"

    mixed = _build_mixed_ast()
    mixed_fm = build_book_front_matter(mixed, HugoEditionMeta())
    assert mixed_fm["genre"] == "mixed"
    assert mixed_fm["kind_counts"] == {"diary_entry": 1, "letter": 1}
    assert mixed_fm["counts"]["diary_entries"] == 1
    assert mixed_fm["counts"]["letters"] == 2
    bundle = build_hugo_bundle(mixed, HugoEditionMeta())
    m1 = json.loads(bundle["1.md"])
    m2 = json.loads(bundle["2.md"])
    assert m1["unit_kind"] == "diary_entry"
    assert "Letter" not in m1["page_title"]
    assert m2["unit_kind"] == "letter"


def test_entries_catalog_js_vm_filters_and_slug_pages(tmp_path: Path) -> None:
    ast = _build_diary_ast()
    ed_dir = tmp_path / "diary_ed"
    ed_dir.mkdir(parents=True)
    render_letters_edition(ast, ed_dir)

    entries_dir = ed_dir / "entries"
    assert entries_dir.is_dir()
    assert not (ed_dir / "letters").exists()

    index_html = (entries_dir / "index.html").read_text(encoding="utf-8")
    index_json = json.loads((entries_dir / "index.json").read_text(encoding="utf-8"))
    letters_js = (entries_dir / "letters.js").read_text(encoding="utf-8")
    slug1_html = (entries_dir / "entry-0001-1862-09-08.html").read_text(encoding="utf-8")
    slug1_md = (entries_dir / "entry-0001-1862-09-08.md").read_text(encoding="utf-8")

    # Sender/recipient selectors hidden on pure diary; chronological/place selectors present
    assert 'id="filter-sender"' not in index_html
    assert 'id="filter-recipient"' not in index_html
    assert 'id="filter-year"' in index_html
    assert 'id="filter-month"' in index_html
    assert 'id="filter-place"' in index_html

    assert index_json["genre"] == "diary"
    rec0 = index_json["letters"][0]
    assert rec0["unit_kind"] == "diary_entry"
    assert rec0["year"] == "1862"
    assert rec0["month"] == "1862-09"
    assert rec0["place"] == "Washington"
    assert rec0["display_title"] and "Letter #" not in rec0["display_title"]

    # Standalone HTML & MD copy fidelity
    assert "All Entries" in slug1_html
    assert "Entry #1" in slug1_html
    assert "Notes to This Entry" in slug1_html
    assert "Entry #2 →" in slug1_html
    assert "· Diary" in slug1_html
    assert "Letter #" not in slug1_html
    assert "Notes to This Letter" not in slug1_html
    assert 'unit_kind: "diary_entry"' in slug1_md
    assert 'date_iso: "1862-09-08"' in slug1_md
    assert 'place: "Washington"' in slug1_md

    # Execute entries/letters.js in Node VM to verify title rendering, count wording & filters
    node_bin = shutil.which("node")
    assert node_bin is not None
    vm_script = f"""
import assert from "node:assert/strict";
import vm from "node:vm";

function makeNode(tag, id = "") {{
  return {{
    tagName: tag.toUpperCase(),
    id,
    className: "",
    textContent: "",
    value: "",
    children: [],
    listeners: {{}},
    attrs: {{}},
    appendChild(c) {{ this.children.push(c); return c; }},
    setAttribute(k, v) {{ this.attrs[k] = String(v); }},
    addEventListener(ev, fn) {{ (this.listeners[ev] ||= []).push(fn); }},
    dispatchEvent(ev) {{ (this.listeners[ev.type] || []).forEach((fn) => fn(ev)); }},
  }};
}}
const ids = [
  "filter-query", "filter-year", "filter-month", "filter-place",
  "filter-date", "filter-language", "filter-section",
  "letters-count-summary", "letters-catalog-tbody",
];
const byId = Object.fromEntries(ids.map((id) => [
  id,
  makeNode(
    id === "letters-catalog-tbody" ? "tbody" : (id === "filter-query" || id === "filter-date" ? "input" : (id.startsWith("filter-") ? "select" : "p")),
    id,
  ),
]));
function allText(node) {{
  let s = node.textContent || "";
  for (const c of node.children || []) s += " " + allText(c);
  return s;
}}
const context = {{
  console, setTimeout, clearTimeout, JSON, Array, Object, String, Number,
  Event: function(t) {{ this.type = t; }},
  fetch: async () => ({{ ok: true, json: async () => ({json.dumps(index_json)}) }}),
  document: {{
    createElement: (t) => makeNode(t),
    getElementById: (id) => byId[id] || null,
    addEventListener: (ev, fn) => {{ if (ev === "DOMContentLoaded") context._ready = fn; }},
  }},
}};
vm.runInNewContext({json.dumps(letters_js)}, context);
context._ready();
await new Promise((r) => setTimeout(r, 25));
assert.ok(byId["letters-count-summary"].textContent.includes("2 of 2 entries"), byId["letters-count-summary"].textContent);
const rowsText = allText(byId["letters-catalog-tbody"]);
assert.ok(!rowsText.includes("Letter #"), "JS overwrote entry title with Letter #: " + rowsText);
byId["filter-place"].value = "Washington";
(byId["filter-place"].listeners.change || [])[0]();
assert.ok(byId["letters-count-summary"].textContent.includes("1 of 2 entries"), byId["letters-count-summary"].textContent);
assert.ok(byId["filter-month"].children.length >= 3);
"""
    proc = subprocess.run([node_bin, "--input-type=module", "-e", vm_script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr + proc.stdout

    # Mixed genre includes kind filter alongside place/year/month
    mixed = _build_mixed_ast()
    mixed_dir = tmp_path / "mixed_ed"
    mixed_dir.mkdir(parents=True)
    render_letters_edition(mixed, mixed_dir)
    mixed_idx_html = (mixed_dir / "letters" / "index.html").read_text(encoding="utf-8")
    assert 'id="filter-kind"' in mixed_idx_html
    assert 'id="filter-sender"' in mixed_idx_html
    assert "Entry #1" in (mixed_dir / "letters" / "entry-0001-1840-03-04.html").read_text(encoding="utf-8")
    assert "Letter #2" in (mixed_dir / "letters" / "letter-0002-1840-03-05.html").read_text(encoding="utf-8")


def test_book_web_epub_markdown_tei_reports_and_proofing_studio_diary_mode(tmp_path: Path) -> None:
    ast = _build_diary_ast()
    # Add a 3rd entry missing dateline to verify Proofing Studio missing_metadata only flags missing dateline on diary
    p3 = make_page(
        3,
        [make_block("p0003-b0001", 3, "body", "Undated scrap.", epistolary_transition="starts_new_letter", printed_folio="3")],
        printed_folio="3",
    )
    pages_ext = list(ast.pages) + [p3]
    ast_ext = compile_collection_ast(pages_ext, book_id="diary-full-surface", title="Full Surface Diary")
    ast_ext = ast_ext.model_copy(update={"genre": "diary"})
    ast_ext.letters[0] = ast_ext.letters[0].model_copy(
        update={
            "letter_id": "entry-0001",
            "slug": "entry-0001-1862-09-08",
            "unit_kind": "diary_entry",
            "metadata": EpistolaryMetadata(dateline_plain="Sept. 8.", date_iso="1862-09-08", place="Washington", incipit="Cabinet met."),
        }
    )
    ast_ext.letters[1] = ast_ext.letters[1].model_copy(
        update={
            "letter_id": "entry-0002",
            "slug": "entry-0002-1862-10-03",
            "unit_kind": "diary_entry",
            "metadata": EpistolaryMetadata(dateline_plain="Oct. 3.", date_iso="1862-10-03", incipit="Quiet reflection."),
        }
    )
    ast_ext.letters[2] = ast_ext.letters[2].model_copy(
        update={
            "letter_id": "entry-0003",
            "slug": "entry-0003-undated",
            "unit_kind": "diary_entry",
            "metadata": EpistolaryMetadata(dateline_plain="", incipit="Undated scrap."),
        }
    )

    ed_dir = tmp_path / "ed"
    ed_dir.mkdir(parents=True)
    render_complete_edition(ast_ext, ed_dir, include_proofing=True)
    render_edition_report(ast_ext, ed_dir)

    # 1. Book Web
    book_html = (ed_dir / "web" / "index.html").read_text(encoding="utf-8")
    search_idx = (ed_dir / "web" / "search_index.json").read_text(encoding="utf-8")
    assert "Sequential Table of Diary Entries" in book_html
    assert "Diary Entries:" in book_html
    assert "Sequential Table of Letters" not in book_html
    assert "Correspondents:" not in book_html
    assert "Entry #1" in search_idx
    assert '"kind": "diary_entry"' in search_idx

    # 2. EPUB
    import zipfile

    epub_files = list((ed_dir / "epub").glob("*.epub"))
    assert len(epub_files) == 1
    with zipfile.ZipFile(epub_files[0]) as zf:
        nav_xhtml = zf.read("OEBPS/nav.xhtml").decode("utf-8")
        opf_xml = zf.read("OEBPS/content.opf").decode("utf-8")
        colophon_xhtml = zf.read("OEBPS/colophon.xhtml").decode("utf-8")
    assert "entry-0001-1862-09-08" not in nav_xhtml
    assert "1. Sept. 8." in nav_xhtml or "1. 1862-09-08" in nav_xhtml
    assert "letters," not in opf_xml
    assert "Correspondence Library" not in opf_xml
    assert "epistolary layouts" not in colophon_xhtml

    # 3. Markdown & TEI & Reports
    md_text = (ed_dir / "markdown" / f"{ast_ext.book_id}.md").read_text(encoding="utf-8")
    assert "- **Entries**: 3" in md_text
    assert "### Entry 1:" in md_text
    tei_info = render_markdown_and_tei(ast_ext, ed_dir)
    assert tei_info["corresp_count"] == 0
    rep_text = (ed_dir / "EDITION_REPORT.md").read_text(encoding="utf-8")
    assert "Individual Letters Extracted" not in rep_text
    assert "Entries Extracted" in rep_text or "Diary Entries" in rep_text

    # 4. External validation passes cleanly
    val = validate_compiled_edition(ed_dir, ast_ext, require_proofing=True, run_external_tools=True)
    assert val["ok"], val

    # 5. Proofing Studio
    manifest = json.loads((ed_dir / "proofing" / "manifest.json").read_text(encoding="utf-8"))
    workbenches = json.loads((ed_dir / "proofing" / "workbenches.json").read_text(encoding="utf-8"))
    proof_html = (ed_dir / "proofing" / "index.html").read_text(encoding="utf-8")
    app_js = (ed_dir / "proofing" / "app.js").read_text(encoding="utf-8")

    assert manifest["genre"] == "diary"
    pages_by_num = {p["page_number"]: p for p in manifest["pages"]}
    assert pages_by_num[1]["missing_metadata"] is False
    assert pages_by_num[3]["missing_metadata"] is True
    assert workbenches["letters"][0]["unit_kind"] == "diary_entry"
    assert workbenches["letters"][0]["missing_sender"] is False
    assert workbenches["letters"][0]["missing_recipient"] is False
    assert workbenches["letters"][0]["missing_dateline"] is False
    assert workbenches["letters"][2]["missing_dateline"] is True
    assert 'id="btn-workbench-letters"' in proof_html
    assert "Entries Table" in proof_html
    node_bin = shutil.which("node")
    assert node_bin is not None
    chk = subprocess.run([node_bin, "--check", str(ed_dir / "proofing" / "app.js")], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, chk.stderr
    assert "Diary Structure" in proof_html and "Volume Entries Audit" in app_js


def test_structure_pass_and_compiler_diary_pipeline_bugs() -> None:
    # 1. build_unit_skeleton must never elide blocks with fn_glosses OR consecutive body blocks in diary/mixed
    p1 = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "running_header", "1862", printed_folio="1"),
            make_block("p0001-b0002", 1, "body", "Opening diary reflection line 1.", printed_folio="1"),
            make_block("p0001-b0003", 1, "body", "March 5. Clear sunny morning in Richmond.", printed_folio="1"),
            make_block("p0001-b0004", 1, "body", "March 6. Heavy rain all afternoon.<fnref>1</fnref>", printed_folio="1"),
            make_block("p0001-b0005", 1, "body", "Closing thought for the week.", printed_folio="1"),
            make_block("p0001-b0006", 1, "footnote", "1 Important note.", note_label="1", printed_folio="1"),
        ],
        printed_folio="1",
    )
    glosses = structure_pass._build_header_footnote_glosses([p1])
    skel_diary = "\n".join(structure_pass.build_unit_skeleton(p1.blocks, glosses, book_genre="diary"))
    assert "p0001-b0003" in skel_diary and "March 5." in skel_diary
    assert "p0001-b0004" in skel_diary and "[fn 1:" in skel_diary

    # Even in epistolary, a middle body block carrying a fn_gloss must not be dropped
    gloss_ep = {"p0001-b0003": "[fn 2: Check me]"}
    skel_ep = "\n".join(structure_pass.build_unit_skeleton(p1.blocks, gloss_ep))
    assert "p0001-b0003" in skel_ep

    # 2. Pass-2B subbatch defaults to "diary_entry" when book_genre == "diary"
    from lanterns.providers.base import ProviderSuccess

    class _MockProv:
        name = "mock"

        def generate(self, req: Any) -> ProviderSuccess:
            return ProviderSuccess(
                data={
                    "units": [
                        {
                            "start_block_id": "p0001-b0002",
                            "end_block_id": "p0001-b0005",
                            "title": "",
                            "date_raw": "March 5.",
                            "date_iso": "1862-03-05",
                            "senders": [],
                            "recipients": [],
                            "place": "",
                            "uncertainty_notes": "",
                        }
                    ]
                },
                raw_response={},
                provenance={"model": "mock", "output_tokens": 10},
            )

    units, _, _ = structure_pass._run_pass2b_subbatch(
        sec_title="CHAPTER I",
        sec_kind="chapter",
        batch_blocks=[b for b in p1.blocks if b.type not in {"running_header", "footnote"}],
        prompt_text="stub",
        pass2b_model="gemini/gemini-3.8-flash",
        fallback_model=None,
        ledger=None,
        provider_factory=lambda _m: _MockProv(),
        repo_root=None,
        book_genre="diary",
    )
    assert units[0]["kind"] == "diary_entry"

    # 3. Pass-2C _split_unit_for_new_letter preserves diary_entry on non-epistolary right split
    left_blks = [make_block("p0001-b0002", 1, "body", "First entry.")]
    right_diary_blks = [make_block("p0001-b0003", 1, "dateline", "Sept. 9, 1862.")]
    diary_unit = {"unit_id": "u-001", "kind": "diary_entry", "title": "Sept. 8.", "start_block_id": "p0001-b0002", "end_block_id": "p0001-b0003", "date_iso": "1862-09-08", "date_raw": "Sept. 8.", "senders": [], "recipients": [], "place": "", "uncertainty_notes": ""}
    _u_l, u_r = structure_pass._split_unit_for_new_letter(diary_unit, left_blks, right_diary_blks)
    assert u_r["kind"] == "diary_entry"

    # Whereas an embedded salutation/letter_header yields a letter
    right_ltr_blks = [make_block("p0001-b0004", 1, "salutation", "My dear Sir,")]
    _u_l2, u_r2 = structure_pass._split_unit_for_new_letter(diary_unit, left_blks, right_ltr_blks)
    assert u_r2["kind"] == "letter"

    # 4. Margin-note rebalancing works between diary_entry units
    b_a = make_block("p0001-b0001", 1, "body", "Monday reflection.", bbox=[120, 100, 900, 180], printed_folio="1")
    b_mn = make_block("p0001-b0002", 1, "margin_note", "Oct. 12.", bbox=[40, 220, 120, 250], printed_folio="1")
    b_b = make_block("p0001-b0003", 1, "body", "Dined with the colonel today.", bbox=[120, 215, 900, 300], printed_folio="1")
    spans = [
        {"kind": "diary_entry", "start_idx": 0, "end_idx": 1, "title": "Entry 1"},
        {"kind": "diary_entry", "start_idx": 2, "end_idx": 2, "title": "Entry 2"},
    ]
    structure_pass.rebalance_plan_unit_margin_notes(spans, [b_a, b_mn, b_b], "chapter")
    assert spans[0]["end_idx"] == 0
    assert spans[1]["start_idx"] == 1

    # 5. _extract_prior_year_hint picks up [hdr: 1862] gloss across blocks
    hint = structure_pass._extract_prior_year_hint(p1.blocks, len(p1.blocks) - 1, glosses)
    assert hint == "1862"

    # 6. _find_boundary_candidates detects unanchored_split on diary_entry
    b_x = make_block("p0001-b0010", 1, "body", "Oct 1.")
    b_y = make_block("p0001-b0011", 1, "body", "Oct 2.")
    cands = structure_pass._find_boundary_candidates(
        [b_x, b_y],
        [{"kind": "diary_entry", "start_block_id": "p0001-b0011", "block_ids": ["p0001-b0011"]}],
        max_boundaries=10,
    )
    assert len(cands) == 1 and cands[0]["reason"] == "unanchored_split"

    # 7. structure_compile sanitizes impossible calendar date_iso from Pass 2
    bad_plan = {
        "sections": [
            {
                "section_id": "sec-01",
                "title": "Diary",
                "kind": "chapter",
                "start_block_id": "p0001-b0001",
                "end_block_id": "p0001-b0003",
                "units": [
                    {
                        "kind": "diary_entry",
                        "title": "Bad Iso Entry",
                        "start_block_id": "p0001-b0001",
                        "end_block_id": "p0001-b0003",
                        "date_raw": "Sept. 8, 1862",
                        "date_iso": "1862-02-30",
                        "senders": [],
                        "recipients": [],
                        "place": "",
                    }
                ],
            }
        ]
    }
    _secs, compiled_units = compile_from_structure_plan(
        [b_a, b_b],
        book_title="Test",
        all_page_numbers=[1],
        failed_pages=set(),
        structure_plan=bad_plan,
    )
    # Must reject 1862-02-30 and recover 1862-09-08 from date_raw!
    assert compiled_units[0].metadata.date_iso == "1862-09-08"


def test_cli_init_book_genre_and_proof_site_entries(tmp_path: Path, monkeypatch: Any) -> None:
    import argparse
    from lanterns.cli import _cmd_init_book, _cmd_proof_site
    from lanterns.core.config import BookConfig
    from lanterns.core.paths import RepoPaths

    coll_dir = tmp_path / "collections"
    coll_dir.mkdir()
    (coll_dir / "historical-diaries.toml").write_text(
        'slug = "historical-diaries"\ntitle = "Historical Diaries"\ngenre = "diary"\nprofile = "claude_sonnet_epistolary"\n',
        encoding="utf-8",
    )
    repo = RepoPaths.from_root(tmp_path)
    _cmd_init_book(
        argparse.Namespace(
            book_id="inherited-diary",
            title="Inherited Diary",
            author=["Diarist"],
            year=1880,
            collection="historical-diaries",
            genre=None,
            language="en",
            archive_id="",
            source_pdf="",
            profile="claude_sonnet_epistolary",
        ),
        repo,
    )
    assert BookConfig.load("inherited-diary", paths=repo).genre == "diary"

    _cmd_init_book(
        argparse.Namespace(
            book_id="explicit-mixed",
            title="Explicit Mixed",
            author=["Writer"],
            year=1869,
            collection="historical-diaries",
            genre="mixed",
            language="en",
            archive_id="",
            source_pdf="",
            profile="claude_sonnet_epistolary",
        ),
        repo,
    )
    assert BookConfig.load("explicit-mixed", paths=repo).genre == "mixed"

    # proof-site detects entries/index.html when ast.genre == "diary"
    ast = _build_diary_ast()
    cfg = BookConfig.load("inherited-diary", paths=repo)
    cfg.active_run_id = "manual"
    cfg.save(paths=repo)
    (repo.runs_dir / "inherited-diary" / "manual").mkdir(parents=True, exist_ok=True)
    ed_dir = repo.edition_dir("historical-diaries", "inherited-diary")
    ed_dir.mkdir(parents=True)
    render_complete_edition(ast, ed_dir, include_proofing=True)
    (ed_dir / "collection_ast.json").write_text(ast.model_dump_json(), encoding="utf-8")
    monkeypatch.setattr("lanterns.cli.RepoPaths.from_root", lambda *_a, **_kw: repo)
    rc = _cmd_proof_site(
        argparse.Namespace(
            book_id="inherited-diary",
            run_id=None,
            output_dir=str(ed_dir),
            source_pdf=None,
            bundle_scans=False,
            relay_url="",
        ),
        repo,
    )
    assert rc == 0
    proof_html = (ed_dir / "proofing" / "index.html").read_text(encoding="utf-8")
    assert "../entries/index.html" in proof_html


def test_format_unit_title_clips_undated_diary_incipit() -> None:
    from lanterns.core.genre_ui import format_unit_title
    from lanterns.core.models import LetterUnit

    long_incipit = (
        "tion, the operator of the telegraph in Springfield, and there is no doubt that "
        "important news arrived overnight from the front."
    )
    unit = LetterUnit(
        letter_id="entry-0001",
        slug="entry-0001",
        sequence_index=1,
        section_id="sec-0001",
        start_page=1,
        end_page=1,
        unit_kind="diary_entry",
        metadata=EpistolaryMetadata(incipit=long_incipit),
    )
    label = format_unit_title(unit)
    assert len(label) <= 60
    assert label.endswith("\u2026")
    assert "telegraph" in label


def test_normalize_reorders_top_aligned_outer_margin_dates() -> None:
    from lanterns.extraction.normalize import _repair_page_geometry_and_entities, normalize_wire_to_page_ir

    wire = {
        "page_orientation": "upright",
        "printed_folio": "4",
        "blocks": [
            {"type": "running_header", "text": "DIARY.", "bbox": [160, 40, 850, 70]},
            {
                "type": "body",
                "text": "He told me the King had sent for Mr. Fox.",
                "bbox": [160, 711, 852, 975],
            },
            {
                "type": "margin_note",
                "text": "Aug. 9.",
                "alignment": "right",
                "bbox": [879, 711, 996, 738],
            },
            {
                "type": "body",
                "text": "A later paragraph with a mid-paragraph gloss.",
                "bbox": [160, 760, 852, 850],
            },
            {
                "type": "margin_note",
                "text": "Mid-para gloss",
                "alignment": "right",
                "bbox": [879, 800, 996, 822],
            },
        ],
    }
    page = normalize_wire_to_page_ir(wire, page_number=4)
    assert [b.type for b in page.blocks] == ["running_header", "margin_note", "body", "body", "margin_note"]
    assert page.blocks[1].plain_text == "Aug. 9."
    assert [b.block_id for b in page.blocks] == [f"p0004-b{i:04d}" for i in range(1, 6)]
    assert [b.reading_order for b in page.blocks] == [0, 1, 2, 3, 4]
    assert page.blocks[4].plain_text == "Mid-para gloss"

    # Existing saved PageIR repair preserves block_ids while fixing reading order
    unrepaired = make_page(
        4,
        [
            make_block("p0004-b0001", 4, "body", "He told me.", bbox=[160, 711, 852, 975]),
            make_block("p0004-b0002", 4, "margin_note", "Aug. 9.", alignment="right", bbox=[879, 711, 996, 738]),
        ],
    )
    repaired = _repair_page_geometry_and_entities(unrepaired)
    assert [b.block_id for b in repaired.blocks] == ["p0004-b0002", "p0004-b0001"]
    assert [b.reading_order for b in repaired.blocks] == [0, 1]


def test_boundary_guards_protect_chapter_opening_diary_entry_and_styled_runin() -> None:
    b1 = make_block("p0005-b0001", 5, "heading", "CHAPTER VII.", heading_level=1)
    b2 = make_block("p0005-b0002", 5, "body", "<i>DACCA—Account of the city.</i>")
    b3 = make_block("p0005-b0003", 5, "body", "<sc>July</sc> 4.—We went up to Dacca this morning.")
    b4 = make_block("p0005-b0004", 5, "body", "It was warm in the afternoon.")
    sec_blocks = [b1, b2, b3, b4]
    sec_units = [
        {
            "kind": "apparatus",
            "start_block_id": "p0005-b0001",
            "end_block_id": "p0005-b0002",
            "block_ids": ["p0005-b0001", "p0005-b0002"],
            "children": [],
        },
        {
            "kind": "diary_entry",
            "start_block_id": "p0005-b0003",
            "end_block_id": "p0005-b0004",
            "block_ids": ["p0005-b0003", "p0005-b0004"],
            "date_raw": "July 4.",
            "date_iso": "1824-07-04",
            "children": [],
        },
    ]
    cands = structure_pass._find_boundary_candidates(sec_blocks, sec_units, max_boundaries=10)
    assert all(c["block"].block_id != "p0005-b0003" for c in cands)

    merged = structure_pass._apply_boundary_verdict(sec_units, sec_blocks, "p0005-b0003", "continuation")
    assert len(merged) == 2
    assert merged[0]["kind"] == "apparatus"
    assert merged[1]["kind"] == "diary_entry"
    assert merged[1]["start_block_id"] == "p0005-b0003"


def test_coalesce_phantom_diary_openers_and_mid_entry_plates() -> None:
    from lanterns.epistolary.compiler import compile_collection_ast

    b_open1 = make_block("p0010-b0001", 10, "heading", "JOURNAL X", heading_level=1)
    b_open2 = make_block("p0010-b0002", 10, "heading", "THE WIDE WORLD, NO. 9", heading_level=2)
    b_epi = make_block("p0010-b0003", 10, "epigraph", "Truth above all.")
    b_dl = make_block("p0010-b0004", 10, "dateline", "December 21, 1822.", epistolary_transition="starts_new_letter")
    b_body1 = make_block("p0010-b0005", 10, "body", "First paragraph continues", continues_to_next=True)
    b_plate = make_block("p0011-b0001", 11, "facsimile_plate", "")
    b_cap = make_block("p0011-b0002", 11, "caption", "SKETCHES")
    b_tail = make_block("p0012-b0001", 12, "body", "after the tipped-in plate.", continues_from_prev=True)
    blks = [b_open1, b_open2, b_epi, b_dl, b_body1, b_plate, b_cap, b_tail]
    plan = {
        "schema_version": "1.0.0",
        "book_id": "diary-coalesce-test",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "chapter",
                "title_plain": "JOURNAL",
                "start_block_id": "p0010-b0001",
                "end_block_id": "p0012-b0001",
                "units": [
                    {
                        "unit_id": "unit-0001",
                        "kind": "diary_entry",
                        "start_block_id": "p0010-b0001",
                        "end_block_id": "p0010-b0003",
                        "block_ids": ["p0010-b0001", "p0010-b0002", "p0010-b0003"],
                        "children": [],
                    },
                    {
                        "unit_id": "unit-0002",
                        "kind": "diary_entry",
                        "start_block_id": "p0010-b0004",
                        "end_block_id": "p0010-b0005",
                        "block_ids": ["p0010-b0004", "p0010-b0005"],
                        "date_iso": "1822-12-21",
                        "children": [],
                    },
                    {
                        "unit_id": "unit-0003",
                        "kind": "apparatus",
                        "start_block_id": "p0011-b0001",
                        "end_block_id": "p0012-b0001",
                        "block_ids": ["p0011-b0001", "p0011-b0002", "p0012-b0001"],
                        "children": [],
                    },
                ],
            }
        ],
    }
    cleaned = structure_pass.coalesce_phantom_plan_units(plan, blks)
    units = cleaned["sections"][0]["units"]
    entry_units = [u for u in units if u["kind"] == "diary_entry"]
    assert len(entry_units) == 1
    assert "p0010-b0001" not in entry_units[0]["block_ids"]
    assert "p0012-b0001" in entry_units[0]["block_ids"]
    assert all(u["kind"] != "apparatus" for u in units)

    ast = compile_collection_ast(
        [
            make_page(10, [b_open1, b_open2, b_epi, b_dl, b_body1], printed_folio="10"),
            make_page(11, [b_plate, b_cap], printed_folio=None),
            make_page(12, [b_tail], printed_folio="11"),
        ],
        book_id="diary-coalesce-test",
        title="Journal",
        structure_plan=plan,
    ).model_copy(update={"genre": "diary"})
    assert len(ast.letters) == 1
    assert "p0012-b0001" in ast.letters[0].block_ids


def test_framing_does_not_slice_substantive_documents_or_h1_openers() -> None:
    from lanterns.epistolary.segmentation import _link_editorial_framing
    from lanterns.core.models import SectionItem
    from lanterns.epistolary.compiler import compile_collection_ast

    b1 = make_block("p0001-b0001", 1, "dateline", "October 5.", epistolary_transition="starts_new_letter")
    b2 = make_block("p0001-b0002", 1, "body", "Milord wrote today.")
    d_ed = make_block("p0002-b0001", 2, "editorial", "[In April, 1822, Emerson wrote]")
    d_body = make_block("p0002-b0002", 2, "body", "Actual quoted prose text.")
    h1 = make_block("p0003-b0001", 3, "heading", "JOURNAL II", heading_level=1)
    h2 = make_block("p0003-b0002", 3, "heading", "THE WIDE WORLD, NO. 1", heading_level=2)
    ed_intro = make_block("p0003-b0003", 3, "editorial", "[These journals begin in February.]")
    b3 = make_block("p0003-b0004", 3, "dateline", "February, 1820.", epistolary_transition="starts_new_letter")
    b4 = make_block("p0003-b0005", 3, "body", "Mixing with the world.")

    ast = compile_collection_ast(
        [make_page(1, [b1, b2]), make_page(2, [d_ed, d_body]), make_page(3, [h1, h2, ed_intro, b3, b4])],
        book_id="framing-test",
        title="Journal",
    ).model_copy(update={"genre": "diary"})
    # Substantive document item with editorial + body must NOT lose its editorial block onto entry 1
    e1 = ast.letters[0]
    _link_editorial_framing(
        [
            SectionItem(kind="letter", letter_id=e1.letter_id, blocks=e1.blocks),
            SectionItem(kind="blocks", blocks=[d_ed, d_body]),
        ],
        {e1.letter_id: e1},
    )
    assert "p0002-b0001" not in e1.following_editorial_block_ids

    # Direct bridge test: h1 + h2 + editorial before next entry attaches forward to next entry, never prev entry
    l1 = ast.letters[0]
    l2 = ast.letters[-1]
    l1.following_editorial_block_ids.clear()
    l2.preceding_editorial_block_ids.clear()
    _link_editorial_framing(
        [
            SectionItem(kind="letter", letter_id=l1.letter_id, blocks=l1.blocks),
            SectionItem(kind="blocks", blocks=[h1, h2, ed_intro]),
            SectionItem(kind="letter", letter_id=l2.letter_id, blocks=l2.blocks),
        ],
        {l1.letter_id: l1, l2.letter_id: l2},
    )
    assert l1.following_editorial_block_ids == []
    assert l2.preceding_editorial_block_ids == ["p0003-b0001", "p0003-b0002", "p0003-b0003"]


def test_diary_multi_surface_labels_and_tei_publisher(tmp_path: Path) -> None:
    from lanterns.core.genre_ui import epub_toc_label, format_markdown_unit_heading
    from lanterns.epistolary.compiler import compile_collection_ast
    from lanterns.renderers.render_book_web import _letter_search_title, render_book_web
    from lanterns.renderers.render_markdown_tei import render_tei_edition

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "heading", "Friendship", heading_level=2, epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "A note on friendship in youth."),
            ],
            printed_folio="1",
        )
    ]
    ast = compile_collection_ast(pages, book_id="diary-surface-test", title="Journal").model_copy(update={"genre": "diary"})
    entry = ast.letters[0].model_copy(
        update={
            "unit_kind": "diary_entry",
            "metadata": ast.letters[0].metadata.model_copy(update={"date_iso": "1824"}),
        }
    )
    ast.letters[0] = entry
    assert "Friendship" in epub_toc_label(entry)
    assert "Friendship" in format_markdown_unit_heading(entry)
    assert "Friendship" in _letter_search_title(entry)

    render_book_web(ast, tmp_path)
    sec_html = (tmp_path / "web" / "sections" / "sec-01.html").read_text(encoding="utf-8")
    assert "Friendship" in sec_html

    tei_out = render_tei_edition(ast, tmp_path)
    tei_xml = Path(tei_out["tei_path"]).read_text(encoding="utf-8")
    assert "<publisher>Paper Lanterns Historical Diaries Library</publisher>" in tei_xml


def test_duplicate_page_showthrough_validator_flags_tissue_guard_offset_two() -> None:
    """Offset-1 or offset-2 tissue-guard scans duplicating >=60% body words must emit a warning."""
    from lanterns.epistolary.compiler import compile_collection_ast
    from lanterns.validation.validators import run_ast_validators

    shared_prose = (
        "The snow-laden pitch pines along the hillside stood motionless beneath the pale winter sky, "
        "each cluster of needles carrying a delicate crest of frost crystals toward the meadow edge "
        "where the brook wound silently under overhanging alders and birch."
    )
    pages = [
        make_page(10, [make_block("p0010-b0001", 10, "body", shared_prose)], printed_folio="260"),
        make_page(11, [make_block("p0011-b0001", 11, "illustration", "")], printed_folio=None),
        make_page(12, [make_block("p0012-b0001", 12, "body", shared_prose)], printed_folio="260"),
        make_page(
            13,
            [
                make_block(
                    "p0013-b0001",
                    13,
                    "body",
                    "Completely different journal entry about Concord river freshets, sparrows, "
                    "willow catkins, muskrat houses, and early spring sunshine across the flooded meadows.",
                )
            ],
            printed_folio="261",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="dup-showthrough-test", title="Journal").model_copy(update={"genre": "diary"})
    findings = run_ast_validators(ast)
    dup_findings = [f for f in findings if f.code == "duplicate_page_showthrough"]
    assert len(dup_findings) == 1
    assert dup_findings[0].page_number == 12
    assert dup_findings[0].severity == "warning"


def test_coalesce_section_units_merges_three_unit_plate_severed_continuation() -> None:
    """[diary_entry] -> [plate-only apparatus] -> [undated continues_from_prev diary_entry] must coalesce."""
    from lanterns.extraction.structure_pass import _coalesce_section_units

    b1 = make_block("p0290-b0001", 290, "body", "Jan. 31. The snow-laden pines stand by the wood-path", continues_to_next=True)
    b2 = make_block("p0291-b0001", 291, "illustration", "")
    b3 = make_block("p0291-b0002", 291, "caption", "Snow-Laden Pitch Pines")
    b4 = make_block("p0295-b0001", 295, "body", "and cast a sombre light across the drifted snow.", continues_from_prev=True)
    by_id = {b.block_id: b for b in (b1, b2, b3, b4)}

    units = [
        {
            "kind": "diary_entry",
            "start_block_id": "p0290-b0001",
            "end_block_id": "p0290-b0001",
            "block_ids": ["p0290-b0001"],
            "date_raw": "Jan. 31.",
            "date_iso": "1852-01-31",
            "children": [],
        },
        {
            "kind": "apparatus",
            "start_block_id": "p0291-b0001",
            "end_block_id": "p0291-b0002",
            "block_ids": ["p0291-b0001", "p0291-b0002"],
            "children": [],
        },
        {
            "kind": "diary_entry",
            "start_block_id": "p0295-b0001",
            "end_block_id": "p0295-b0001",
            "block_ids": ["p0295-b0001"],
            "date_raw": None,
            "date_iso": None,
            "children": [],
        },
    ]
    coalesced = _coalesce_section_units(units, by_id, sec_kind="chapter")
    assert len(coalesced) == 1
    assert coalesced[0]["date_iso"] == "1852-01-31"
    assert coalesced[0]["block_ids"] == ["p0290-b0001", "p0291-b0001", "p0291-b0002", "p0295-b0001"]




