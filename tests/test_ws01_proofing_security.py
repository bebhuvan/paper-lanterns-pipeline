"""Test-first WS-01 regression suite covering A5-01 through A5-12."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from lanterns.core.config import RepoPaths
from lanterns.core.models import PageIR, TableCell, make_boundary_anchor
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.epistolary.corrections import intake_proposal, load_structure_overrides, rebase_boundary_anchor
from lanterns.extraction.proof_overlay import (
    apply_corrections_and_proof_overlay,
    compute_page_text_sha256,
    load_book_corrections,
    load_proof_ledger,
    record_page_proof,
    save_book_corrections,
    save_proof_ledger,
)
from lanterns.renderers.html_utils import READER_STRICT_CSP
from lanterns.renderers.proofing_studio import STRICT_CSP, render_proofing_studio
from tests.conftest import make_block, make_page

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKER_JS = REPO_ROOT / "workers" / "proofing_relay" / "worker.js"
SCHEMA_SQL = REPO_ROOT / "workers" / "proofing_relay" / "schema.sql"


def _seed_mini_book(root: Path, book_id: str, title: str = "Test Book", archive_id: str | None = None) -> None:
    bdir = root / "books" / book_id
    bdir.mkdir(parents=True, exist_ok=True)
    archive_line = f'archive_id = "{archive_id}"\n' if archive_id else ""
    (bdir / "book.toml").write_text(
        f'book_id = "{book_id}"\ncollection = "world-correspondence"\n'
        f'title = "{title}"\nauthor_or_editor = "Ed"\nyear = 1890\n{archive_line}',
        encoding="utf-8",
    )


def _node_runner_prelude() -> str:
    schema_sql = json.dumps(SCHEMA_SQL.read_text(encoding="utf-8"))
    return f"""
import assert from "node:assert/strict";
import crypto from "node:crypto";
import {{ DatabaseSync }} from "node:sqlite";
import worker from {json.dumps(WORKER_JS.resolve().as_uri())};

const db = new DatabaseSync(":memory:");
db.exec({schema_sql});
const env = {{
  DB: {{
    prepare(sql) {{
      return {{
        _args: [],
        bind(...args) {{ this._args = args; return this; }},
        async first() {{ return db.prepare(sql).get(...this._args) ?? null; }},
        async all() {{ return {{ results: db.prepare(sql).all(...this._args) }}; }},
        async run() {{
          const info = db.prepare(sql).run(...this._args);
          return {{ meta: {{ changes: Number(info.changes) }} }};
        }},
      }};
    }},
    async batch(stmts) {{ return Promise.all(stmts.map((s) => s.run())); }},
  }},
  EXPORT_BEARER_TOKEN: "test-export-token-at-least-16-chars",
}};

async function addAcct(id, role, tok) {{
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(tok));
  const h = [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
  db.prepare("INSERT INTO accounts (account_id, role, credit_name, created_at) VALUES (?, ?, ?, ?)").run(id, role, id, "2026-01-01T00:00:00Z");
  db.prepare("INSERT INTO sessions (session_hash, account_id, expires_at, created_at) VALUES (?, ?, ?, ?)").run(h, id, Date.now() + 3600_000, "2026-01-01T00:00:00Z");
}}

await addAcct("alice", "proofreader", "tok-alice");
await addAcct("bob", "trusted", "tok-bob");
await addAcct("carol", "proofreader", "tok-carol");
await addAcct("maint", "maintainer", "tok-maint");

async function call(method, path, {{ token, body, ip }} = {{}}) {{
  const headers = {{}};
  if (token !== undefined) headers["Authorization"] = `Bearer ${{token}}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (ip) headers["CF-Connecting-IP"] = ip;
  const resp = await worker.fetch(new Request(`https://relay.example${{path}}`, {{
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  }}), env);
  return {{ status: resp.status, data: await resp.json() }};
}}
"""


def _run_node(script_body: str) -> dict[str, Any]:
    node_bin = shutil.which("node")
    assert node_bin is not None
    full_script = _node_runner_prelude() + script_body + "\nconsole.log(JSON.stringify(out));\n"
    proc = subprocess.run([node_bin, "--input-type=module", "-e", full_script], capture_output=True, text=True)
    assert proc.returncode == 0, f"Node script failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_a5_01_tagged_anchor_text_matches_short_block(tmp_path: Path) -> None:
    _seed_mini_book(tmp_path, "tagged-anchor-book")
    page = make_page(
        3,
        [make_block("p0003-b0005", 5, "body", "Gandhiji's Press.")],
    )
    # 66 chars tagged vs 17 chars plain -> raw difflib against plain_text is < 0.50!
    long_tagged_anchor = "<sc><unclear>Gandhiji's</unclear></sc> <unclear>Press.</unclear>"
    page = make_page(
        3,
        [make_block("p0003-b0005", 5, "body", long_tagged_anchor)],
    )
    save_book_corrections(
        "tagged-anchor-book",
        [
            {
                "correction_id": "corr-p0003-call-no",
                "page_number": 3,
                "block_id": "p0003-b0005",
                "anchor_text": long_tagged_anchor,
                "op": "set_text",
                "replacement_tagged_text": "Gandhiji's Press.",
                "source": "human",
            }
        ],
        repo_root=tmp_path,
    )
    out_pages, summary = apply_corrections_and_proof_overlay([page], book_id="tagged-anchor-book", repo_root=tmp_path)
    assert summary["unmatched_corrections"] == 0
    assert summary["applied_corrections"] == 1
    assert out_pages[0].blocks[0].plain_text == "Gandhiji's Press."


def test_a5_02_03_04_12_worker_relay_hardening() -> None:
    src_sha = "a" * 64
    txt1 = "1" * 64
    txt2 = "2" * 64
    res = _run_node(
        f"""
// 1. Empty Bearer token returns 401 cleanly (no empty SHA-256 query crash)
const emptyBearer = await call("POST", "/api/claim", {{ token: "", body: {{ book_id: "test-book", page_number: 1 }} }});

// 2. generated_by, missing correction_id, source=machine, cross-page injection rejected (422)
const c1 = await call("POST", "/api/claim", {{ token: "tok-alice", body: {{ book_id: "test-book", page_number: 1 }} }});
db.prepare("UPDATE page_leases SET claimed_at = ?").run(Date.now() - 10_000);

const badGen = await call("POST", "/api/proposal", {{
  token: "tok-alice",
  body: {{
    version: "correction-v2", book_id: "test-book", generated_by: "bot",
    lease_token: c1.data.lease_token, base_version: 0, corrections: [],
    page_signoff: {{ page_number: 1, status: "p1_proofed", source_page_sha256: "{src_sha}", page_text_sha256: "{txt1}" }},
  }},
}});
const badCrossPage = await call("POST", "/api/proposal", {{
  token: "tok-alice",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c1.data.lease_token, base_version: 0,
    corrections: [{{ correction_id: "c-x", page_number: 99, block_id: "p0099-b0001", op: "set_text", replacement_tagged_text: "X" }}],
    page_signoff: {{ page_number: 1, status: "p1_proofed", source_page_sha256: "{src_sha}", page_text_sha256: "{txt1}" }},
  }},
}});
const badSource = await call("POST", "/api/proposal", {{
  token: "tok-alice",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c1.data.lease_token, base_version: 0,
    corrections: [{{ correction_id: "c-m", page_number: 1, block_id: "p0001-b0001", op: "set_text", source: "machine", replacement_tagged_text: "M" }}],
    page_signoff: {{ page_number: 1, status: "p1_proofed", source_page_sha256: "{src_sha}", page_text_sha256: "{txt1}" }},
  }},
}});
const badNoId = await call("POST", "/api/proposal", {{
  token: "tok-alice",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c1.data.lease_token, base_version: 0,
    corrections: [{{ page_number: 1, block_id: "p0001-b0001", op: "set_text", replacement_tagged_text: "M" }}],
    page_signoff: {{ page_number: 1, status: "p1_proofed", source_page_sha256: "{src_sha}", page_text_sha256: "{txt1}" }},
  }},
}});

// 3. Incremental P1 edit preservation across repeated P1 save and P2 edit under DP Stopping Rule
const p1a = await call("POST", "/api/proposal", {{
  token: "tok-alice",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c1.data.lease_token, base_version: 0,
    corrections: [{{ correction_id: "c-b1", page_number: 1, block_id: "p0001-b0001", op: "set_text", replacement_tagged_text: "Fix 1" }}],
    page_signoff: {{ page_number: 1, status: "p1_proofed", source_page_sha256: "{src_sha}", page_text_sha256: "{txt1}" }},
  }},
}});
const c2 = await call("POST", "/api/claim", {{ token: "tok-bob", body: {{ book_id: "test-book", page_number: 1 }} }});
db.prepare("UPDATE page_leases SET claimed_at = ?").run(Date.now() - 10_000);
const p2edit = await call("POST", "/api/proposal", {{
  token: "tok-bob",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c2.data.lease_token, base_version: 1,
    corrections: [{{ correction_id: "c-b2", page_number: 1, block_id: "p0001-b0002", op: "set_text", replacement_tagged_text: "Fix 2" }}],
    page_signoff: {{ page_number: 1, status: "verified", source_page_sha256: "{src_sha}", page_text_sha256: "{txt2}" }},
  }},
}});
const pageAfterMerge = await call("GET", "/api/page?book_id=test-book&page_number=1");

// Verify by carol (now P2 != bob) -> role proofreader forbidden 403, alice verifies
const c3 = await call("POST", "/api/claim", {{ token: "tok-maint", body: {{ book_id: "test-book", page_number: 1 }} }});
db.prepare("UPDATE page_leases SET claimed_at = ?").run(Date.now() - 10_000);
const p2ok = await call("POST", "/api/proposal", {{
  token: "tok-maint",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c3.data.lease_token, base_version: 2,
    corrections: [],
    page_signoff: {{ page_number: 1, status: "verified", source_page_sha256: "{src_sha}", page_text_sha256: "{txt2}" }},
  }},
}});

// 4. Non-maintainer cannot downgrade verified page to needs_review or problem (409)
const c4 = await call("POST", "/api/claim", {{ token: "tok-carol", body: {{ book_id: "test-book", page_number: 1 }} }});
db.prepare("UPDATE page_leases SET claimed_at = ?").run(Date.now() - 10_000);
const downgradeBlocked = await call("POST", "/api/proposal", {{
  token: "tok-carol",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c4.data.lease_token, base_version: 3,
    corrections: [],
    page_signoff: {{ page_number: 1, status: "needs_review", source_page_sha256: "{src_sha}", page_text_sha256: "{txt2}" }},
  }},
}});

// 5. Per-IP flag cap + global cap does not overshoot + /api/flags after_flag_id cursor pagination
let ipCapResp = null;
for (let i = 0; i < 27; i++) {{
  ipCapResp = await call("POST", "/api/flag", {{ ip: "198.51.100.7", body: {{ book_id: "test-book", page_number: 1, reason: "typo_or_ocr_error" }} }});
}}
const flagsPage1 = await call("GET", "/api/flags?limit=10", {{ token: "test-export-token-at-least-16-chars" }});
const flagsPage2 = await call("GET", `/api/flags?limit=10&after_flag_id=${{flagsPage1.data.next_after_flag_id}}`, {{ token: "test-export-token-at-least-16-chars" }});
const globalCounter = db.prepare("SELECT count_value FROM daily_counters WHERE counter_name = 'flags'").get();

const out = {{
  emptyBearer: emptyBearer.status,
  badGen: badGen.status,
  badCrossPage: badCrossPage.status,
  badSource: badSource.status,
  badNoId: badNoId.status,
  p1a: p1a.status,
  p2editStatus: p2edit.status,
  p2editResultStatus: p2edit.data.status,
  mergedCorrectionIds: pageAfterMerge.data.proposal.corrections.map((c) => c.block_id),
  p2ok: p2ok.data.status,
  downgradeBlocked: downgradeBlocked.status,
  ipCapStatus: ipCapResp.status,
  flagsPage1Len: flagsPage1.data.flags.length,
  flagsPage1HasMore: flagsPage1.data.has_more,
  flagsPage2Len: flagsPage2.data.flags.length,
  flagsPage2FirstId: flagsPage2.data.flags[0]?.flag_id,
  flagsPage1LastId: flagsPage1.data.flags[flagsPage1.data.flags.length - 1]?.flag_id,
  globalCounterVal: globalCounter.count_value,
}};
"""
    )
    assert res["emptyBearer"] == 401
    assert res["badGen"] == 422
    assert res["badCrossPage"] == 422
    assert res["badSource"] == 422
    assert res["badNoId"] == 422
    assert res["p1a"] == 201
    assert res["p2editStatus"] == 201 and res["p2editResultStatus"] == "p1_proofed"
    assert res["mergedCorrectionIds"] == ["p0001-b0001", "p0001-b0002"]
    assert res["p2ok"] == "verified"
    assert res["downgradeBlocked"] == 409
    assert res["ipCapStatus"] == 429
    assert res["globalCounterVal"] == 25
    assert res["flagsPage1Len"] == 10 and res["flagsPage1HasMore"] is True
    assert res["flagsPage2Len"] == 10
    assert res["flagsPage2FirstId"] > res["flagsPage1LastId"]


def test_a5_03_04_06_11_python_intake_and_rebase_hardening(tmp_path: Path) -> None:
    _seed_mini_book(tmp_path, "intake-sec")
    p1 = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "body", "We send &amp;c. herewith*."),
            make_block("p0001-b0002", 2, "footnote", "* Note on dispatch.", note_label="*"),
        ],
    )
    p2 = make_page(2, [make_block("p0002-b0001", 1, "body", "Second page text.")])

    # A5-04: Cross-page correction injection must fail BEFORE mutating corrections/canonical.json
    cross_prop = tmp_path / "cross.json"
    cross_prop.write_text(
        json.dumps(
            {
                "version": "correction-v2",
                "book_id": "intake-sec",
                "reviewer": "alice",
                "corrections": [
                    {
                        "correction_id": "c-inj",
                        "page_number": 2,
                        "block_id": "p0002-b0001",
                        "op": "set_text",
                        "replacement_tagged_text": "Injected",
                        "source": "human",
                    }
                ],
                "page_signoff": {"page_number": 1, "status": "p1_proofed", "reviewer": "alice"},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="page_number"):
        intake_proposal("intake-sec", cross_prop, repo_root=tmp_path, pages=[p1, p2])
    assert load_book_corrections("intake-sec", repo_root=tmp_path) == []

    # A5-06 + A5-11: Repair entities (&amp;c. -> &c.) & promote (*) + split_block + letter_map_patch in ONE intake
    split_prop = tmp_path / "split.json"
    split_prop.write_text(
        json.dumps(
            {
                "version": "correction-v2",
                "book_id": "intake-sec",
                "reviewer": "alice",
                "corrections": [
                    {
                        "correction_id": "c-split-1",
                        "page_number": 1,
                        "block_id": "p0001-b0001",
                        "op": "split_block",
                        "split_blocks": [
                            {"block_id": "p0001-b0001-s1", "tagged_text": "We send &amp;c.", "type": "body"},
                            {"block_id": "p0001-b0001-s2", "tagged_text": "Dear Sir*.", "type": "salutation"},
                        ],
                        "source": "human",
                    }
                ],
                "letter_map_patch": {
                    "force_split_before_block_ids": ["p0001-b0001-s2"],
                    "enclosure_block_ranges": [{"start_block_id": "p0001-b0001-s2", "end_block_id": "p0001-b0001-s2"}],
                },
                "page_signoff": {"page_number": 1, "status": "p1_proofed", "reviewer": "alice"},
            }
        ),
        encoding="utf-8",
    )
    intake_proposal("intake-sec", split_prop, repo_root=tmp_path, pages=[p1, p2])
    rec1 = load_proof_ledger("intake-sec", repo_root=tmp_path)["pages"]["1"]
    acc_texts = [b["tagged_text"] for b in rec1["attestation"]["accepted_blocks"]]
    assert "We send &c." in acc_texts[0]
    assert "<fnref>*</fnref>" in acc_texts[1]
    ovr = load_structure_overrides("intake-sec", repo_root=tmp_path)
    assert ovr["force_unit_starts"] and ovr["force_unit_starts"][0]["anchor"]["block_id"] == "p0001-b0001-s2"
    assert ovr["enclosure_spans"] and ovr["enclosure_spans"][0]["start_anchor"]["block_id"] == "p0001-b0001-s2"

    # A5-03: P2 verifies, then needs_review cannot downgrade verified page without allow_reopen=True
    p2_ok = tmp_path / "p2_ok.json"
    p2_ok.write_text(
        json.dumps(
            {
                "version": "correction-v2",
                "book_id": "intake-sec",
                "reviewer": "bob",
                "corrections": [],
                "page_signoff": {"page_number": 1, "status": "verified", "reviewer": "bob"},
            }
        ),
        encoding="utf-8",
    )
    intake_proposal("intake-sec", p2_ok, repo_root=tmp_path, pages=[p1, p2])
    with pytest.raises(ValueError, match="P2-verified"):
        record_page_proof("intake-sec", page=p1, reviewer="carol", status="needs_review", proposal_sha256="f" * 64, repo_root=tmp_path)

    # A5-11: rebase_boundary_anchor handles >80-char merged block tail, short prefix bbox tie-break, and empty-text visual block
    long_head = "A" * 100
    merged_blk = make_block("p0005-b0001", 5, "body", f"{long_head} LETTER X. MY DEAR FRIEND,")
    anc_tail = make_boundary_anchor(make_block("p0005-b0002", 5, "letter_header", "LETTER X. MY DEAR FRIEND,"))
    assert rebase_boundary_anchor(anc_tail, [merged_blk]) == "p0005-b0001"

    early_sir = make_block("p0006-b0001", 6, "salutation", "Sir,", bbox=[100, 100, 300, 130])
    target_sir = make_block("p0006-b0009", 6, "salutation", "Sir,—", bbox=[100, 620, 320, 650])
    anc_sir = make_boundary_anchor(make_block("p0006-old9", 6, "salutation", "Sir,", bbox=[100, 618, 320, 648]))
    assert rebase_boundary_anchor(anc_sir, [early_sir, target_sir]) == "p0006-b0009"

    plate_blk = make_block("p0007-b0003", 7, "facsimile_plate", "", bbox=[100, 300, 800, 700])
    anc_plate = make_boundary_anchor(make_block("p0007-old3", 7, "facsimile_plate", "", bbox=[100, 305, 800, 702]))
    assert rebase_boundary_anchor(anc_plate, [plate_blk]) == "p0007-b0003"


def test_a5_05_08_09_10_11_12_proofing_studio_contracts(tmp_path: Path) -> None:
    _seed_mini_book(tmp_path, "studio-ws01", archive_id="ia_studio_01")
    table_blk = make_block(
        "p0001-b0002",
        1,
        "table_row",
        "Item | Qty",
        cells=[TableCell(text="Item"), TableCell(text="Qty")],
    )
    pages = [
        make_page(1, [make_block("p0001-b0001", 1, "letter_header", "LETTER I", epistolary_transition="starts_new_letter"), table_blk]),
        make_page(3, [make_block("p0003-b0001", 3, "body", "Sparse page 3.")]),
    ]
    ast = compile_collection_ast(pages, book_id="studio-ws01", title="Studio WS01", archive_id="ia_studio_01")
    save_proof_ledger(
        "studio-ws01",
        {
            "schema_version": "proof-ledger-v2",
            "book_id": "studio-ws01",
            "pages": {
                "1": {
                    "page_number": 1,
                    "status": "verified",
                    "signoff_method": "human",
                    "p1_reviewer_id": "alice",
                    "p2_verifier_id": "bob",
                    "reviewer": "bob",
                    "source_page_sha256": pages[0].source_page_sha256,
                }
            },
        },
        repo_root=tmp_path,
    )
    ed_dir = tmp_path / "library" / "world-correspondence" / "studio-ws01"
    render_proofing_studio(ast, ed_dir, proof_ledger=load_proof_ledger("studio-ws01", repo_root=tmp_path))

    # A5-10 / A5-12 CSP checks
    assert "https://*.archive.org" in STRICT_CSP and "https://*.archive.org" in READER_STRICT_CSP
    assert "frame-ancestors" not in STRICT_CSP and "frame-ancestors" not in READER_STRICT_CSP

    # A5-09 / A5-10 shard checks
    shard1 = json.loads((ed_dir / "proofing" / "pages" / "p0001.json").read_text(encoding="utf-8"))
    assert shard1["blocks"][1]["cells"] == [{"text": "Item", "colspan": 1, "rowspan": 1}, {"text": "Qty", "colspan": 1, "rowspan": 1}]
    assert shard1["fallback_scan_url"] and "iiif.archive.org" in shard1["fallback_scan_url"]
    assert shard1["archive_details_url"] and "archive.org/details/ia_studio_01" in shard1["archive_details_url"]

    app_js = (ed_dir / "proofing" / "app.js").read_text(encoding="utf-8")
    index_html = (ed_dir / "proofing" / "index.html").read_text(encoding="utf-8")
    assert "set_cells" in app_js
    assert "applyCorrectionOpToBlocks" in app_js
    assert "btn-needs-review" in index_html and "btn-flag-page" in index_html
    assert "forbidSplits" in app_js

    # Execute actual app.js in Node fake-DOM runtime to verify runtime state & sha256 alignment
    pages_u = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "body", "Alpha Beta"),
                make_block("p0001-b0002", 2, "body", "Second paragraph."),
                make_block(
                    "p0001-b0003",
                    3,
                    "table_row",
                    "Item | Qty",
                    cells=[TableCell(text="Item"), TableCell(text="Qty")],
                ),
            ],
        ),
        make_page(3, [make_block("p0003-b0001", 1, "body", "Sparse page.")]),
    ]
    ast_u = compile_collection_ast(pages_u, book_id="studio-rt", title="Studio RT", archive_id="ia_studio_01")
    from lanterns.core.models import ValidationFinding

    ast_u.findings.append(ValidationFinding(code="unclear_reading", severity="warning", message="Check scan", page_number=3))
    ed_u = tmp_path / "rt"
    render_proofing_studio(ast_u, ed_u, relay_url="https://relay.example")
    rt_js = (ed_u / "proofing" / "app.js").read_text(encoding="utf-8")
    manifest_json = (ed_u / "proofing" / "manifest.json").read_text(encoding="utf-8")
    p1_json = (ed_u / "proofing" / "pages" / "p0001.json").read_text(encoding="utf-8")
    p3_json = (ed_u / "proofing" / "pages" / "p0003.json").read_text(encoding="utf-8")

    node_bin = shutil.which("node")
    assert node_bin is not None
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
    selectionStart: 0,
    selectionEnd: 0,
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
    focus() {{}},
    setSelectionRange(a, b) {{ this.selectionStart = a; this.selectionEnd = b; }},
    click() {{ (this.listeners.click || []).forEach((fn) => fn({{ preventDefault() {{}} }})); }},
    get firstChild() {{ return this.children[0] || null; }},
  }};
  return el;
}}

const byId = {{}};
for (const [id, tag] of [
  ["scan-caption", "span"], ["scan-image", "img"], ["scan-stage", "div"], ["zoom-label", "span"],
  ["page-status-banner", "div"], ["blocks-container", "div"], ["epistolary-boundary-list", "div"],
  ["palette-bar", "div"], ["page-selector", "select"], ["reviewer-handle", "input"],
  ["reviewer-token", "input"], ["btn-prev-page", "button"], ["btn-next-page", "button"],
  ["btn-hotspot", "button"], ["btn-zoom-in", "button"], ["btn-zoom-out", "button"],
  ["btn-p1-save", "button"], ["btn-p2-verify", "button"], ["btn-needs-review", "button"],
  ["btn-flag-page", "button"], ["btn-claim-page", "button"], ["btn-export-json", "button"],
  ["signoff-feedback", "div"], ["active-bbox-rect", "rect"], ["scan-fallback-link", "a"], ["flag-reason", "select"], ["scan-error-box", "div"], ["scan-error-text", "span"],
]) byId[id] = makeNode(tag, id);
byId["reviewer-handle"].value = "alice_p1";
byId["flag-reason"].value = "typo_or_ocr_error";

const docListeners = {{}};
const downloadedBlobs = [];
const fetchCalls = [];
const manifestData = {manifest_json};
const pagesByFile = {{ "pages/p0001.json": {p1_json}, "pages/p0003.json": {p3_json} }};
let relayPageResp = {{ ok: true, status: "unproofed", version: 0, p1_reviewer_id: null, p2_verifier_id: null, proposal: null }};

const context = {{
  console, setTimeout, clearTimeout, Date, Math, JSON, Array, Object, Number, String, Boolean, Error, Event: function(t) {{ this.type = t; }},
  TextEncoder, Blob: function(parts) {{ this.text = parts.join(""); downloadedBlobs.push(this.text); }},
  URL: {{ createObjectURL() {{ return "blob:test"; }}, revokeObjectURL() {{}} }},
  fetch: async (url, opts) => {{
    fetchCalls.push({{ url: String(url), opts }});
    if (url === "manifest.json") return {{ ok: true, json: async () => manifestData }};
    if (pagesByFile[url]) return {{ ok: true, json: async () => JSON.parse(JSON.stringify(pagesByFile[url])) }};
    if (String(url).includes("/api/page?")) return {{ ok: true, json: async () => relayPageResp }};
    if (String(url).includes("/api/claim")) return {{ ok: true, json: async () => ({{ ok: true, lease_token: "lease-rt-1" }}) }};
    if (String(url).includes("/api/proposal")) {{
      capturedP2Proposal = JSON.parse(opts.body);
      return {{ ok: true, json: async () => ({{ ok: true, status: capturedP2Proposal.page_signoff.status, version: 2 }}) }};
    }}
    if (String(url).includes("/api/flag")) return {{ ok: true, json: async () => ({{ ok: true, queued: true }}) }};
    return {{ ok: false, status: 500, json: async () => ({{ error: "unexpected" }}) }};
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
vm.runInNewContext({json.dumps(rt_js)}, context);
await Promise.all((docListeners.DOMContentLoaded || []).map((fn) => fn()));
await new Promise((r) => setTimeout(r, 30));

// 1. Test jumpNextHotspot on sparse page [1, 3]
byId["btn-hotspot"].click();
await new Promise((r) => setTimeout(r, 30));
const jumpedToPage3 = context.window.location.hash === "page-3" || context.window.location.hash === "#page-3";

// Back to page 1 for edit / split / cell / forbid tests
byId["page-selector"].value = "1";
(byId["page-selector"].listeners.change || [])[0]({{ target: {{ value: "1" }} }});
await new Promise((r) => setTimeout(r, 30));

function walk(node, pred, acc = []) {{
  if (pred(node)) acc.push(node);
  for (const c of node.children || []) walk(c, pred, acc);
  return acc;
}}

// Edit table cell input on table_row block 3
const cellInputs = walk(byId["blocks-container"], (n) => n.className && n.className.includes("table-cell-input"));
cellInputs[0].value = "Updated Item";
(cellInputs[0].listeners.input || [])[0]();

// Toggle forbid-split checkbox on block 2
const forbidBoxes = walk(byId["blocks-container"], (n) => n.className && n.className.includes("forbid-split-checkbox"));
forbidBoxes[1].checked = true;
(forbidBoxes[1].listeners.change || [])[0]();

// Split block 1 at index 5 ("Alpha" | "Beta") -> should re-render live split cards
const tas = walk(byId["blocks-container"], (n) => n.className === "block-textarea");
tas[0].selectionStart = 5;
tas[0].selectionEnd = 5;
const splitBtns = walk(byId["blocks-container"], (n) => n.tagName === "BUTTON" && n.textContent === "Split at cursor");
splitBtns[0].click();
const tasAfterSplit = walk(byId["blocks-container"], (n) => n.className === "block-textarea");

byId["btn-export-json"].click();
await new Promise((r) => setTimeout(r, 30));
const propSplit = JSON.parse(downloadedBlobs[downloadedBlobs.length - 1]);

// Click Flag Page button
byId["btn-flag-page"].click();
await new Promise((r) => setTimeout(r, 30));
const flagPosted = fetchCalls.some((c) => c.url.includes("/api/flag"));

// Test clean P2 verify after relay hydration (unmodified P1 proposal should verify cleanly with corrections=[])
byId["reviewer-handle"].value = "bob_p2";
let capturedP2Proposal = null;
relayPageResp = {{
  ok: true,
  status: "p1_proofed",
  version: 1,
  p1_reviewer_id: "alice_p1",
  p2_verifier_id: null,
  proposal: {{
    version: "correction-v2",
    book_id: "studio-rt",
    corrections: [{{ correction_id: "c1", page_number: 1, block_id: "p0001-b0001", op: "set_text", replacement_tagged_text: "P1 Edited" }}],
    letter_map_patch: {{ force_split_before_block_ids: ["p0001-b0002"] }},
  }},
}};
byId["page-selector"].value = "3";
(byId["page-selector"].listeners.change || [])[0]({{ target: {{ value: "3" }} }});
await new Promise((r) => setTimeout(r, 30));
byId["page-selector"].value = "1";
(byId["page-selector"].listeners.change || [])[0]({{ target: {{ value: "1" }} }});
await new Promise((r) => setTimeout(r, 30));
byId["btn-p2-verify"].click();
await new Promise((r) => setTimeout(r, 30));
byId["btn-p2-verify"].click();
await new Promise((r) => setTimeout(r, 30));
// Force verified status check on page 1 against unseeded relay {{status:"unproofed", version:0}}
pagesByFile["pages/p0001.json"].proof_status = "verified";
pagesByFile["pages/p0001.json"].p1_reviewer = "alice_p1";
pagesByFile["pages/p0001.json"].p2_verifier = "bob_p2";
relayPageResp = {{ ok: true, status: "unproofed", version: 0, p1_reviewer_id: null, p2_verifier_id: null, proposal: null }};
byId["page-selector"].value = "1";
(byId["page-selector"].listeners.change || [])[0]({{ target: {{ value: "1" }} }});
await new Promise((r) => setTimeout(r, 30));
const verifiedRemainedLocked = byId["btn-p1-save"].disabled === true && byId["page-status-banner"].children[0].textContent.includes("verified");

console.log(JSON.stringify({{
  jumpedToPage3,
  cellCount: cellInputs.length,
  tasAfterSplitCount: tasAfterSplit.length,
  propSplit,
  flagPosted,
  capturedP2Proposal,
  verifiedRemainedLocked,
}}));
"""
    proc = subprocess.run([node_bin, "--input-type=module", "-e", harness], capture_output=True, text=True)
    assert proc.returncode == 0, f"Studio JS runtime failed:\nSTDOUT:{proc.stdout}\nSTDERR:{proc.stderr}"
    rt = json.loads(proc.stdout.strip().splitlines()[-1])
    assert rt["jumpedToPage3"] is True
    assert rt["cellCount"] == 2
    assert rt["tasAfterSplitCount"] == 4
    assert any(c.get("op") == "set_cells" for c in rt["propSplit"]["corrections"])
    assert rt["propSplit"]["letter_map_patch"]["forbid_split_before_block_ids"] == ["p0001-b0002"]
    split_pages, _ = apply_corrections_and_proof_overlay([pages_u[0]], book_id="studio-rt-check", repo_root=tmp_path, corrections=rt["propSplit"]["corrections"])
    assert rt["propSplit"]["page_signoff"]["page_text_sha256"] == compute_page_text_sha256(split_pages[0].blocks)
    assert rt["flagPosted"] is True
    assert rt["capturedP2Proposal"] is not None
    assert rt["capturedP2Proposal"]["corrections"] == []
    assert rt["capturedP2Proposal"]["page_signoff"]["status"] == "verified"
    assert rt["verifiedRemainedLocked"] is True


def test_a5_07_cli_intake_fallback_without_workspace_runs(tmp_path: Path) -> None:
    from lanterns import cli

    _seed_mini_book(tmp_path, "ci-intake-book")
    page = make_page(1, [make_block("p0001-b0001", 1, "body", "Original leaf text.")])
    ast = compile_collection_ast([page], book_id="ci-intake-book", title="CI Book")
    ed_dir = RepoPaths.from_root(tmp_path).edition_dir("world-correspondence", "ci-intake-book")
    ed_dir.mkdir(parents=True, exist_ok=True)
    (ed_dir / "collection_ast.json").write_text(ast.model_dump_json(indent=2), encoding="utf-8")
    prop = tmp_path / "prop.json"
    prop.write_text(
        json.dumps(
            {
                "version": "correction-v2",
                "book_id": "ci-intake-book",
                "reviewer": "alice",
                "corrections": [],
                "page_signoff": {"page_number": 1, "status": "p1_proofed", "reviewer": "alice"},
            }
        ),
        encoding="utf-8",
    )
    rc = cli.main(["--root", str(tmp_path), "intake", "ci-intake-book", "--proposal", str(prop)])
    assert rc == 0
    rec = load_proof_ledger("ci-intake-book", repo_root=tmp_path)["pages"]["1"]
    assert len(rec["attestation"]["accepted_blocks"]) == 1
    assert rec["page_text_sha256"] == compute_page_text_sha256([page.blocks[0]])


def test_a5_08_extraction_skips_human_protected_pages(tmp_path: Path) -> None:
    from io import BytesIO
    import fitz
    from PIL import Image, ImageDraw
    from lanterns.extraction.pipeline import run_extraction

    _seed_mini_book(tmp_path, "locked-extract-book")
    for folder in ("prompts", "schemas", "config"):
        (tmp_path / folder).symlink_to(REPO_ROOT / folder)
    pdf_path = tmp_path / "src.pdf"
    doc = fitz.open()
    for _ in range(2):
        pg = doc.new_page(width=400, height=600)
        im = Image.new("RGB", (400, 600), (240, 238, 230))
        draw = ImageDraw.Draw(im)
        for y in range(60, 520, 28):
            draw.rectangle([40, y, 360, y + 10], fill=(20, 20, 20))
        buf = BytesIO()
        im.save(buf, format="PNG")
        pg.insert_image(pg.rect, stream=buf.getvalue())
    doc.save(pdf_path)
    doc.close()

    (tmp_path / "books" / "locked-extract-book" / "book.toml").write_text(
        f'book_id = "locked-extract-book"\ncollection = "world-correspondence"\n'
        f'title = "Locked Book"\nyear = 1890\nsource_pdf = "{pdf_path}"\n',
        encoding="utf-8",
    )
    human_blk = make_block("p0001-b0001", 1, "body", "Sacred human transcription on leaf 1.")
    record_page_proof(
        "locked-extract-book",
        page=make_page(1, [human_blk]),
        reviewer="alice",
        status="p1_proofed",
        proposal_sha256="a" * 64,
        repo_root=tmp_path,
    )

    seen_pages: list[int] = []

    class _SpyMockProvider:
        name = "mock"
        model = "mock-extract"

        def generate(self, request):
            from lanterns.providers.base import ProviderSuccess

            pnum = int((request.settings or {}).get("page_number") or 0)
            seen_pages.append(pnum)
            return ProviderSuccess(
                data={"printed_folio": str(pnum), "blocks": [{"type": "body", "bbox": [50, 50, 900, 900], "text": f"AI text page {pnum}"}]},
                raw_response={},
                provenance={"provider": "mock", "model": "mock-extract", "cost_estimate_usd": 0.0},
            )

    res = run_extraction(
        "locked-extract-book",
        repo_root=tmp_path,
        pages="1-2",
        primary_provider_override=_SpyMockProvider(),
        resume=False,
    )
    assert seen_pages == [2], f"Human-protected page 1 still called VLM! seen={seen_pages}"
    p1_out = PageIR.model_validate(res["pages"][0])
    assert p1_out.blocks[0].plain_text == "Sacred human transcription on leaf 1."


def test_ws01_redteam_regressions_replay_atomicity_worker_and_failclosed(tmp_path: Path) -> None:
    from io import BytesIO
    import fitz
    from PIL import Image, ImageDraw
    from lanterns import cli
    from lanterns.epistolary.corrections import load_letter_map
    from lanterns.extraction.pipeline import run_extraction

    # 1. Redteam #1 & #2: Fallback CLI intake on already-overlaid collection_ast MUST NOT double-apply existing split_block,
    #    and bad signoff page_text_sha256 MUST fail atomically BEFORE mutating canonical.json or letter_map.json.
    _seed_mini_book(tmp_path, "replay-book")
    raw_p1 = make_page(1, [make_block("p0001-b0001", 1, "body", "Alpha Beta")])
    save_book_corrections(
        "replay-book",
        [
            {
                "correction_id": "c-orig-split",
                "page_number": 1,
                "block_id": "p0001-b0001",
                "op": "split_block",
                "split_blocks": [
                    {"block_id": "p0001-b0001-s1", "tagged_text": "Alpha", "type": "body"},
                    {"block_id": "p0001-b0001-s2", "tagged_text": "Beta", "type": "body"},
                ],
                "source": "human",
            }
        ],
        repo_root=tmp_path,
    )
    ast = compile_collection_ast([raw_p1], book_id="replay-book", title="Replay", repo_root=tmp_path)
    assert [b.block_id for b in ast.pages[0].blocks] == ["p0001-b0001-s1", "p0001-b0001-s2"]
    ed_dir = RepoPaths.from_root(tmp_path).edition_dir("world-correspondence", "replay-book")
    ed_dir.mkdir(parents=True, exist_ok=True)
    (ed_dir / "collection_ast.json").write_text(ast.model_dump_json(indent=2), encoding="utf-8")

    # Reject mismatched page_text_sha256 BEFORE writing canonical.json / letter_map.json
    bad_prop = tmp_path / "bad_sha_prop.json"
    bad_prop.write_text(
        json.dumps(
            {
                "version": "correction-v2",
                "book_id": "replay-book",
                "reviewer": "alice",
                "corrections": [
                    {
                        "correction_id": "c-bad-atom",
                        "page_number": 1,
                        "block_id": "p0001-b0001-s2",
                        "op": "set_text",
                        "replacement_tagged_text": "Beta Fixed",
                        "source": "human",
                    }
                ],
                "letter_map_patch": {"force_split_before_block_ids": ["p0001-b0001-s2"]},
                "page_signoff": {
                    "page_number": 1,
                    "status": "p1_proofed",
                    "reviewer": "alice",
                    "page_text_sha256": "deadbeef" * 8,
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="page_text_sha256"):
        intake_proposal("replay-book", bad_prop, repo_root=tmp_path, pages=list(ast.pages), pages_already_overlaid=True)
    assert [c["correction_id"] for c in load_book_corrections("replay-book", repo_root=tmp_path)] == ["c-orig-split"]
    assert not (RepoPaths.from_root(tmp_path).book_dir("replay-book") / "letter_map.json").exists()
    assert load_proof_ledger("replay-book", repo_root=tmp_path)["pages"] == {}

    # Valid CLI fallback intake with a new edit on s2 computes exact hash with zero double-split
    expected_after = [
        ast.pages[0].blocks[0],
        ast.pages[0].blocks[1].model_copy(update={"tagged_text": "Beta Fixed", "plain_text": "Beta Fixed"}),
    ]
    good_prop = tmp_path / "good_prop.json"
    good_prop.write_text(
        json.dumps(
            {
                "version": "correction-v2",
                "book_id": "replay-book",
                "reviewer": "alice",
                "corrections": [
                    {
                        "correction_id": "c-s2-edit",
                        "page_number": 1,
                        "block_id": "p0001-b0001-s2",
                        "op": "set_text",
                        "replacement_tagged_text": "Beta Fixed",
                        "source": "human",
                    }
                ],
                "page_signoff": {
                    "page_number": 1,
                    "status": "p1_proofed",
                    "reviewer": "alice",
                    "page_text_sha256": compute_page_text_sha256(expected_after),
                },
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["--root", str(tmp_path), "intake", "replay-book", "--proposal", str(good_prop)]) == 0
    rec = load_proof_ledger("replay-book", repo_root=tmp_path)["pages"]["1"]
    assert [b["block_id"] for b in rec["attestation"]["accepted_blocks"]] == ["p0001-b0001-s1", "p0001-b0001-s2"]
    assert "c-orig-split" in rec["attestation"]["applied_correction_ids"]
    assert "c-s2-edit" in rec["attestation"]["applied_correction_ids"]
    recompiled = compile_collection_ast([raw_p1], book_id="replay-book", title="Replay", repo_root=tmp_path)
    assert [b.block_id for b in recompiled.pages[0].blocks] == ["p0001-b0001-s1", "p0001-b0001-s2"]
    assert load_letter_map("replay-book", repo_root=tmp_path).get("force_split_before_block_ids", []) == []

    # Shard-only fallback (no collection_ast.json): shards with applied_correction_ids preserve pre-baked split; legacy shards without it fail closed!
    render_proofing_studio(ast, ed_dir)
    (ed_dir / "collection_ast.json").unlink()
    save_proof_ledger("replay-book", {"schema_version": "proof-ledger-v2", "book_id": "replay-book", "pages": {}}, repo_root=tmp_path)
    shard_only_prop = tmp_path / "shard_only.json"
    shard_only_prop.write_text(
        json.dumps(
            {
                "version": "correction-v2",
                "book_id": "replay-book",
                "reviewer": "bob",
                "corrections": [],
                "page_signoff": {
                    "page_number": 1,
                    "status": "p1_proofed",
                    "reviewer": "bob",
                    "page_text_sha256": compute_page_text_sha256(ast.pages[0].blocks),
                },
            }
        ),
        encoding="utf-8",
    )
    assert cli.main(["--root", str(tmp_path), "intake", "replay-book", "--proposal", str(shard_only_prop)]) == 0
    rec_shard = load_proof_ledger("replay-book", repo_root=tmp_path)["pages"]["1"]
    assert "c-orig-split" in rec_shard["attestation"]["applied_correction_ids"]
    recompiled_shard = compile_collection_ast([raw_p1], book_id="replay-book", title="Replay", repo_root=tmp_path)
    assert [b.block_id for b in recompiled_shard.pages[0].blocks] == ["p0001-b0001-s1", "p0001-b0001-s2"]

    # Legacy shard lacking applied_correction_ids MUST fail closed when prior corrections exist
    p1_shard_path = ed_dir / "proofing" / "pages" / "p0001.json"
    shard_raw = json.loads(p1_shard_path.read_text(encoding="utf-8"))
    shard_raw.pop("applied_correction_ids", None)
    p1_shard_path.write_text(json.dumps(shard_raw), encoding="utf-8")
    with pytest.raises(ValueError, match="applied_correction_ids"):
        cli.main(["--root", str(tmp_path), "intake", "replay-book", "--proposal", str(shard_only_prop)])

    # 2. Redteam #3, #4, #6, #7: Worker relay needs_review edits preserved, merge order preserved, patch conflict/dedup resolved
    src_sha = "a" * 64
    txt1 = "1" * 64
    txt2 = "2" * 64
    txt3 = "3" * 64
    w_res = _run_node(
        f"""
const c1 = await call("POST", "/api/claim", {{ token: "tok-alice", body: {{ book_id: "test-book", page_number: 5 }} }});
db.prepare("UPDATE page_leases SET claimed_at = ?").run(Date.now() - 10_000);
await call("POST", "/api/proposal", {{
  token: "tok-alice",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c1.data.lease_token, base_version: 0,
    corrections: [{{ correction_id: "c-set-x", page_number: 5, block_id: "p0005-b0001", op: "set_text", replacement_tagged_text: "X1" }}],
    letter_map_patch: {{
      force_split_before_block_ids: ["p0005-b0002"],
      explicit_letters: [{{ letter_id: "L1", start_block_id: "p0005-b0001", end_block_id: "p0005-b0003" }}],
      enclosure_block_ranges: [{{ start_block_id: "p0005-b0004", end_block_id: "p0005-b0005" }}],
    }},
    page_signoff: {{ page_number: 5, status: "p1_proofed", source_page_sha256: "{src_sha}", page_text_sha256: "{txt1}" }},
  }},
}});

// needs_review WITH edit must merge & stay in proposal_json for next P1 reviewer
const c2 = await call("POST", "/api/claim", {{ token: "tok-bob", body: {{ book_id: "test-book", page_number: 5 }} }});
db.prepare("UPDATE page_leases SET claimed_at = ?").run(Date.now() - 10_000);
await call("POST", "/api/proposal", {{
  token: "tok-bob",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c2.data.lease_token, base_version: 1,
    corrections: [{{ correction_id: "c-nr-b2", page_number: 5, block_id: "p0005-b0002", op: "set_text", replacement_tagged_text: "NR2" }}],
    page_signoff: {{ page_number: 5, status: "needs_review", source_page_sha256: "{src_sha}", page_text_sha256: "{txt2}" }},
  }},
}});

// Sequential P1 save sends [merge_with_next, set_text on p0005-b0001]; set_text MUST end AFTER merge_with_next & withdraw prior force split + dedupe patch
const c3 = await call("POST", "/api/claim", {{ token: "tok-carol", body: {{ book_id: "test-book", page_number: 5 }} }});
db.prepare("UPDATE page_leases SET claimed_at = ?").run(Date.now() - 10_000);
await call("POST", "/api/proposal", {{
  token: "tok-carol",
  body: {{
    version: "correction-v2", book_id: "test-book", lease_token: c3.data.lease_token, base_version: 2,
    corrections: [
      {{ correction_id: "c-merge-1", page_number: 5, block_id: "p0005-b0001", op: "merge_with_next" }},
      {{ correction_id: "c-set-x-after", page_number: 5, block_id: "p0005-b0001", op: "set_text", replacement_tagged_text: "X1_merged" }},
    ],
    letter_map_patch: {{
      forbid_split_before_block_ids: ["p0005-b0002"],
      explicit_letters: [{{ letter_id: "L1", start_block_id: "p0005-b0001", end_block_id: "p0005-b0006" }}],
      enclosure_block_ranges: [{{ start_block_id: "p0005-b0004", end_block_id: "p0005-b0005" }}],
    }},
    page_signoff: {{ page_number: 5, status: "p1_proofed", source_page_sha256: "{src_sha}", page_text_sha256: "{txt3}" }},
  }},
}});
const pg = await call("GET", "/api/page?book_id=test-book&page_number=5");
const out = {{
  corrIds: pg.data.proposal.corrections.map((c) => c.correction_id),
  patch: pg.data.proposal.letter_map_patch,
}};
"""
    )
    assert w_res["corrIds"] == ["c-nr-b2", "c-merge-1", "c-set-x-after"]
    assert w_res["patch"].get("force_split_before_block_ids", []) == []
    assert w_res["patch"]["forbid_split_before_block_ids"] == ["p0005-b0002"]
    assert len(w_res["patch"]["explicit_letters"]) == 1 and w_res["patch"]["explicit_letters"][0]["end_block_id"] == "p0005-b0006"
    assert len(w_res["patch"]["enclosure_block_ranges"]) == 1

    # 3. Redteam #5: Protected ledger page WITHOUT accepted_blocks or cached page JSON MUST fail closed rather than write empty non-failed page
    _seed_mini_book(tmp_path, "missing-snap-book")
    for folder in ("prompts", "schemas", "config"):
        (tmp_path / folder).symlink_to(REPO_ROOT / folder)
    pdf2 = tmp_path / "m.pdf"
    d2 = fitz.open()
    pg2 = d2.new_page(width=400, height=600)
    im2 = Image.new("RGB", (400, 600), (240, 238, 230))
    drw2 = ImageDraw.Draw(im2)
    for y in range(60, 520, 32):
        drw2.rectangle([40, y, 360, y + 10], fill=(20, 20, 20))
    b2 = BytesIO()
    im2.save(b2, format="PNG")
    pg2.insert_image(pg2.rect, stream=b2.getvalue())
    d2.save(pdf2)
    d2.close()
    (tmp_path / "books" / "missing-snap-book" / "book.toml").write_text(
        f'book_id = "missing-snap-book"\ncollection = "world-correspondence"\ntitle = "Missing Snap"\nyear = 1890\nsource_pdf = "{pdf2}"\n',
        encoding="utf-8",
    )
    # Record p1_proofed with empty blocks (simulating legacy pages=None intake without accepted_blocks)
    record_page_proof("missing-snap-book", page=make_page(1, []), reviewer="alice", status="p1_proofed", proposal_sha256="b" * 64, repo_root=tmp_path)

    class _NoCallStub:
        name = "mock"
        model = "mock-extract"

        def generate(self, request):
            raise AssertionError("VLM should not be called on protected page")

    ext_res = run_extraction("missing-snap-book", repo_root=tmp_path, pages="1", primary_provider_override=_NoCallStub(), resume=False)
    p_fail = PageIR.model_validate(ext_res["pages"][0])
    assert p_fail.failed_closed is True
