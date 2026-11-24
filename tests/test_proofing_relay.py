"""Adversarial Stage A6 contract tests for `workers/proofing_relay/worker.js` and `proofing_studio.py`."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from lanterns.core.models import CollectionAST
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.renderers.proofing_studio import render_proofing_studio
from tests.conftest import make_block, make_page

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKER_JS = REPO_ROOT / "workers" / "proofing_relay" / "worker.js"
SCHEMA_SQL = REPO_ROOT / "workers" / "proofing_relay" / "schema.sql"


def _run_node_worker_scenario(scenario_js: str) -> dict[str, Any]:
    runner = f"""
import fs from "node:fs";
import {{ DatabaseSync }} from "node:sqlite";
import worker from {json.dumps(WORKER_JS.as_uri())};

const schemaSql = fs.readFileSync({json.dumps(str(SCHEMA_SQL))}, "utf8");
const db = new DatabaseSync(":memory:");
db.exec(schemaSql);

let raceHook = null;

function wrapStmt(sql, params = []) {{
  return {{
    bind(...args) {{
      return wrapStmt(sql, args);
    }},
    async first() {{
      const row = db.prepare(sql).get(...params) ?? null;
      if (raceHook) raceHook(sql, row);
      return row;
    }},
    async all() {{
      return {{ results: db.prepare(sql).all(...params) }};
    }},
    async run() {{
      const info = db.prepare(sql).run(...params);
      return {{ success: true, meta: {{ changes: Number(info.changes) }} }};
    }},
    _execSync() {{
      const info = db.prepare(sql).run(...params);
      return {{ success: true, meta: {{ changes: Number(info.changes) }} }};
    }},
  }};
}}

const env = {{
  ALLOWED_ORIGIN: "https://proof.paperlanterns.org",
  EXPORT_BEARER_TOKEN: "test-export-token-at-least-16-chars",
  ALLOW_DEV_HEADERS: "0",
  SKIP_DWELL_CHECK: "0",
  DB: {{
    prepare(sql) {{ return wrapStmt(sql); }},
    async batch(stmts) {{
      db.exec("BEGIN");
      try {{
        const res = stmts.map((s) => s._execSync());
        db.exec("COMMIT");
        return res;
      }} catch (err) {{
        db.exec("ROLLBACK");
        throw err;
      }}
    }},
  }},
}};

async function callWorker(method, path, {{ body = null, token = null, origin = "https://proof.paperlanterns.org" }} = {{}}) {{
  const headers = new Headers();
  if (origin) headers.set("Origin", origin);
  if (token) headers.set("Authorization", `Bearer ${{token}}`);
  if (body !== null) headers.set("Content-Type", "application/json");
  const req = new Request(`https://relay.example${{path}}`, {{
    method,
    headers,
    body: body === null ? undefined : JSON.stringify(body),
  }});
  const resp = await worker.fetch(req, env);
  const text = await resp.text();
  return {{ status: resp.status, data: text ? JSON.parse(text) : null }};
}}

async function sha256(s) {{
  const buf = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}}

const out = await (async () => {{
{scenario_js}
}})();
console.log(JSON.stringify(out));
"""
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", runner],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert proc.returncode == 0, f"Node runner failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}"
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_worker_relay_security_p1_p2_dwell_optimistic_lock_and_export() -> None:
    """Verify worker.js enforces GET /api/page, DB-backed P1!=P2, verified lock, dwell-before-quota, optimistic locking, cursor export & flags."""
    scenario = """
  const nowIso = new Date().toISOString();
  const futureExp = Date.now() + 86400_000;
  for (const [id, role] of [["alice", "proofreader"], ["Alice", "trusted"], ["bob", "trusted"], ["carol", "proofreader"]]) {
    db.prepare("INSERT INTO accounts (account_id, role, credit_name, suspended, created_at) VALUES (?, ?, ?, 0, ?)").run(id, role, id, nowIso);
    const tokHash = await sha256(`tok-${id}`);
    db.prepare("INSERT INTO sessions (session_hash, account_id, expires_at, created_at) VALUES (?, ?, ?, ?)").run(tokHash, id, futureExp, nowIso);
  }
  const srcSha = "a".repeat(64);
  const txtSha = "b".repeat(64);

  // 1. Rejected dwell/lease MUST NOT consume daily save quota
  const claim1 = await callWorker("POST", "/api/claim", { token: "tok-alice", body: { book_id: "test-book", page_number: 1 } });
  const badDwell = await callWorker("POST", "/api/proposal", {
    token: "tok-alice",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      base_version: 0,
      lease_token: claim1.data.lease_token,
      page_signoff: { page_number: 1, status: "p1_proofed", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });
  const missingLease = await callWorker("POST", "/api/proposal", {
    token: "tok-alice",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      base_version: 0,
      lease_token: "wrong-lease-token",
      page_signoff: { page_number: 1, status: "p1_proofed", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });
  const quotaAfterRejects = db.prepare("SELECT count_value FROM daily_counters WHERE counter_name = 'saves:alice'").get();

  // Backdate claim_at to satisfy 5s dwell and test forged signoff.p1_reviewer when page is unproofed in DB
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 1").run(Date.now() - 10_000);
  const claimBob1 = await callWorker("POST", "/api/claim", { token: "tok-alice", body: { book_id: "test-book", page_number: 1 } });
  // Release alice lease so bob can claim
  db.prepare("DELETE FROM page_leases WHERE book_id = 'test-book' AND page_number = 1").run();
  const cBob = await callWorker("POST", "/api/claim", { token: "tok-bob", body: { book_id: "test-book", page_number: 1 } });
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 1").run(Date.now() - 10_000);
  const forgedVerify = await callWorker("POST", "/api/proposal", {
    token: "tok-bob",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      base_version: 0,
      lease_token: cBob.data.lease_token,
      page_signoff: { page_number: 1, status: "verified", p1_reviewer: "ghost_p1", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });

  // 2. Clean P1 save by alice, then GET /api/page returns live proposal & p1_reviewer_id
  db.prepare("DELETE FROM page_leases WHERE book_id = 'test-book' AND page_number = 1").run();
  const cAlice2 = await callWorker("POST", "/api/claim", { token: "tok-alice", body: { book_id: "test-book", page_number: 1 } });
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 1").run(Date.now() - 10_000);
  const p1Save = await callWorker("POST", "/api/proposal", {
    token: "tok-alice",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [{ correction_id: "c-p1-1", op: "set_text", page_number: 1, block_id: "p0001-b0001", replacement_tagged_text: "Edited P1" }],
      base_version: 0,
      lease_token: cAlice2.data.lease_token,
      page_signoff: { page_number: 1, status: "p1_proofed", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });
  const getPage1 = await callWorker("GET", "/api/page?book_id=test-book&page_number=1");

  // 3. Case-insensitive P1 != P2 rejects "Alice" verifying "alice"
  const cUpper = await callWorker("POST", "/api/claim", { token: "tok-Alice", body: { book_id: "test-book", page_number: 1 } });
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 1").run(Date.now() - 10_000);
  const samePersonVerify = await callWorker("POST", "/api/proposal", {
    token: "tok-Alice",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      base_version: 1,
      lease_token: cUpper.data.lease_token,
      page_signoff: { page_number: 1, status: "verified", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });

  // 4. Mid-flight optimistic version race returns 409 without inserting phantom proof_events
  db.prepare("DELETE FROM page_leases WHERE book_id = 'test-book' AND page_number = 1").run();
  const cBob2 = await callWorker("POST", "/api/claim", { token: "tok-bob", body: { book_id: "test-book", page_number: 1 } });
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 1").run(Date.now() - 10_000);
  const evBeforeRace = db.prepare("SELECT COUNT(*) AS n FROM proof_events WHERE book_id = 'test-book' AND page_number = 1").get().n;
  raceHook = (sql) => {
    if (sql.includes("FROM page_states")) {
      raceHook = null;
      db.prepare("UPDATE page_states SET version = 99 WHERE book_id = 'test-book' AND page_number = 1").run();
    }
  };
  const raceConflict = await callWorker("POST", "/api/proposal", {
    token: "tok-bob",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      base_version: 1,
      lease_token: cBob2.data.lease_token,
      page_signoff: { page_number: 1, status: "verified", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });
  const evAfterRace = db.prepare("SELECT COUNT(*) AS n FROM proof_events WHERE book_id = 'test-book' AND page_number = 1").get().n;
  // Reset version back to 1 and let bob cleanly verify page 1
  db.prepare("UPDATE page_states SET version = 1 WHERE book_id = 'test-book' AND page_number = 1").run();
  const bobVerify = await callWorker("POST", "/api/proposal", {
    token: "tok-bob",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      base_version: 1,
      lease_token: cBob2.data.lease_token,
      page_signoff: { page_number: 1, status: "verified", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });

  // 5. Non-maintainer P1 submission on an already-verified page returns 409
  const cCarol = await callWorker("POST", "/api/claim", { token: "tok-carol", body: { book_id: "test-book", page_number: 1 } });
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 1").run(Date.now() - 10_000);
  const overwriteVerified = await callWorker("POST", "/api/proposal", {
    token: "tok-carol",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [{ correction_id: "c-vandal-1", op: "set_text", page_number: 1, block_id: "p0001-b0001", replacement_tagged_text: "Vandal" }],
      base_version: 2,
      lease_token: cCarol.data.lease_token,
      page_signoff: { page_number: 1, status: "p1_proofed", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });

  // 6. Seed 2nd & 3rd pages for cursor export + anonymous flag + GET /api/flags
  for (const pn of [2, 3]) {
    const cl = await callWorker("POST", "/api/claim", { token: "tok-alice", body: { book_id: "test-book", page_number: pn } });
    db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = ?").run(Date.now() - 10_000, pn);
    await callWorker("POST", "/api/proposal", {
      token: "tok-alice",
      body: {
        version: "correction-v2",
        book_id: "test-book",
        corrections: [],
        base_version: 0,
        lease_token: cl.data.lease_token,
        page_signoff: { page_number: pn, status: "p1_proofed", source_page_sha256: srcSha, page_text_sha256: txtSha },
      },
    });
  }
  const expPage1 = await callWorker("GET", "/api/export?limit=2", { token: "test-export-token-at-least-16-chars" });
  const expPage2 = expPage1.data?.next_cursor
    ? await callWorker("GET", `/api/export?limit=2&after_book_id=${expPage1.data.next_cursor.book_id}&after_page_number=${expPage1.data.next_cursor.page_number}`, { token: "test-export-token-at-least-16-chars" })
    : null;
  await callWorker("POST", "/api/flag", { body: { book_id: "test-book", page_number: 2, reason: "missing_diacritic", note: "ā missing" } });
  const flagsUnauth = await callWorker("GET", "/api/flags");
  const flagsAuth = await callWorker("GET", "/api/flags?book_id=test-book", { token: "test-export-token-at-least-16-chars" });

  return {
    badDwellStatus: badDwell.status,
    missingLeaseStatus: missingLease.status,
    quotaAfterRejects: quotaAfterRejects ? quotaAfterRejects.count_value : 0,
    forgedVerifyStatus: forgedVerify.status,
    p1SaveStatus: p1Save.status,
    getPage1Status: getPage1.status,
    getPage1: getPage1.data,
    samePersonVerifyStatus: samePersonVerify.status,
    raceConflictStatus: raceConflict.status,
    evBeforeRace,
    evAfterRace,
    bobVerifyStatus: bobVerify.status,
    overwriteVerifiedStatus: overwriteVerified.status,
    expPage1Status: expPage1.status,
    expPage1: expPage1.data,
    expPage2: expPage2 ? expPage2.data : null,
    flagsUnauthStatus: flagsUnauth.status,
    flagsAuthStatus: flagsAuth.status,
    flagsAuth: flagsAuth.data,
  };
"""
    res = _run_node_worker_scenario(scenario)

    assert res["badDwellStatus"] == 422
    assert res["missingLeaseStatus"] == 409
    assert res["quotaAfterRejects"] == 0, "Rejected dwell/lease must NOT increment daily quota!"
    assert res["forgedVerifyStatus"] == 422
    assert res["p1SaveStatus"] == 201
    assert res["getPage1Status"] == 200
    assert res["getPage1"]["p1_reviewer_id"] == "alice"
    assert res["getPage1"]["proposal"]["corrections"][0]["replacement_tagged_text"] == "Edited P1"
    assert res["samePersonVerifyStatus"] == 422
    assert res["raceConflictStatus"] == 409
    assert res["evAfterRace"] == res["evBeforeRace"], "Optimistic lock conflict inserted phantom proof_event!"
    assert res["bobVerifyStatus"] == 201
    assert res["overwriteVerifiedStatus"] == 409
    assert res["expPage1Status"] == 200
    assert res["expPage1"]["has_more"] is True
    assert len(res["expPage1"]["items"]) == 2
    assert res["expPage2"] and len(res["expPage2"]["items"]) == 1
    assert res["expPage2"]["has_more"] is False
    assert res["flagsUnauthStatus"] == 403
    assert res["flagsAuthStatus"] == 200
    assert len(res["flagsAuth"]["flags"]) == 1 and res["flagsAuth"]["flags"][0]["reason"] == "missing_diacritic"


def test_proofing_studio_relay_hydration_lang_dirty_guard_and_structure_ops(tmp_path: Path) -> None:
    """Verify Stage A6b proofing studio HTML/JS contracts (lang/dir, /api/page hydration, no doomed submit, beforeunload, split/merge/drop)."""
    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "LETTER I", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "body", "Paragraph one."),
                make_block("p0001-b0003", 1, "body", "Paragraph two."),
            ],
            printed_folio="1",
        )
    ]
    ast: CollectionAST = compile_collection_ast(pages, book_id="studio-a6", title="Studio A6")
    ast.language = "fa"
    ast.text_direction = "rtl"
    ed_dir = tmp_path / "ed"
    render_proofing_studio(ast, ed_dir, relay_url="https://relay.example")

    index_html = (ed_dir / "proofing" / "index.html").read_text(encoding="utf-8")
    app_js = (ed_dir / "proofing" / "app.js").read_text(encoding="utf-8")

    assert 'lang="fa" dir="rtl"' in index_html
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML"):
        assert bad not in index_html and bad not in app_js

    assert "/api/page?" in app_js
    assert "beforeunload" in app_js
    assert "split_block" in app_js
    assert "merge_with_next" in app_js
    assert "drop_residue" in app_js
    # Claiming inside submitToRelay must pause cleanly for dwell rather than immediately POSTing /api/proposal
    submit_idx = app_js.index("async function submitToRelay")
    submit_body = app_js[submit_idx : submit_idx + 1400]
    assert "return;" in submit_body.split("if (!state.leaseToken)")[1].split("/api/proposal")[0]
    # manifest.json fetch handles errors visually
    init_idx = app_js.index("function initStudio")
    init_head = app_js[init_idx : init_idx + 1200]
    assert ".catch(" in init_head


def test_proofing_relay_downgrades_p2_letter_map_patch_only_edit_and_merges() -> None:
    """Verify P2 submitting letter_map_patch without block text changes downgrades to p1_proofed and merges cleanly."""
    scenario = """
  const nowIso = new Date().toISOString();
  const futureExp = Date.now() + 86400_000;
  for (const [id, role] of [
    ["alice", "proofreader"],
    ["bob", "trusted"],
    ["carol", "trusted"],
  ]) {
    db.prepare("INSERT INTO accounts (account_id, role, credit_name, suspended, created_at) VALUES (?, ?, ?, 0, ?)").run(
      id, role, id, nowIso
    );
    const tokHash = await sha256(`tok-${id}`);
    db.prepare("INSERT INTO sessions (session_hash, account_id, expires_at, created_at) VALUES (?, ?, ?, ?)").run(
      tokHash, id, futureExp, nowIso
    );
  }
  const srcSha = "a".repeat(64);
  const txtSha = "b".repeat(64);

  const cAlice = await callWorker("POST", "/api/claim", { token: "tok-alice", body: { book_id: "test-book", page_number: 2 } });
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 2").run(Date.now() - 10_000);
  await callWorker("POST", "/api/proposal", {
    token: "tok-alice",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      letter_map_patch: {
        explicit_letters: [{ letter_id: "ltr-0001", boundary_confidence: "human_mapped", sender_display: "Original P1" }],
      },
      base_version: 0,
      lease_token: cAlice.data.lease_token,
      page_signoff: { page_number: 2, status: "p1_proofed", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });

  const cBob = await callWorker("POST", "/api/claim", { token: "tok-bob", body: { book_id: "test-book", page_number: 2 } });
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 2").run(Date.now() - 10_000);
  const bobEditMeta = await callWorker("POST", "/api/proposal", {
    token: "tok-bob",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      letter_map_patch: {
        explicit_letters: [{ letter_id: "ltr-0001", sender_display: "Updated P2 Sender" }],
      },
      base_version: 1,
      lease_token: cBob.data.lease_token,
      page_signoff: { page_number: 2, status: "verified", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });
  const pg2 = await callWorker("GET", "/api/page?book_id=test-book&page_number=2");

  // Carol echoes Bob's identical inherited letter_map_patch with no new edits -> must verify cleanly without downgrading!
  const cCarol = await callWorker("POST", "/api/claim", { token: "tok-carol", body: { book_id: "test-book", page_number: 2 } });
  db.prepare("UPDATE page_leases SET claimed_at = ? WHERE book_id = 'test-book' AND page_number = 2").run(Date.now() - 10_000);
  const carolVerify = await callWorker("POST", "/api/proposal", {
    token: "tok-carol",
    body: {
      version: "correction-v2",
      book_id: "test-book",
      corrections: [],
      letter_map_patch: pg2.data.proposal.letter_map_patch,
      base_version: 2,
      lease_token: cCarol.data.lease_token,
      page_signoff: { page_number: 2, status: "verified", source_page_sha256: srcSha, page_text_sha256: txtSha },
    },
  });
  const pg2AfterCarol = await callWorker("GET", "/api/page?book_id=test-book&page_number=2");
  return {
    bobStatus: bobEditMeta.status,
    bobData: bobEditMeta.data,
    pg2: pg2.data,
    carolStatus: carolVerify.status,
    carolData: carolVerify.data,
    pg2AfterCarol: pg2AfterCarol.data,
  };
"""
    res = _run_node_worker_scenario(scenario)
    assert res["bobStatus"] == 201
    assert res["bobData"]["status"] == "p1_proofed"
    assert res["pg2"]["p1_reviewer_id"] == "bob"
    assert res["pg2"]["p2_verifier_id"] is None
    merged_ltr = res["pg2"]["proposal"]["letter_map_patch"]["explicit_letters"][0]
    assert merged_ltr["sender_display"] == "Updated P2 Sender"
    assert merged_ltr["boundary_confidence"] == "human_mapped"

    assert res["carolStatus"] == 201
    assert res["carolData"]["status"] == "verified"
    assert res["pg2AfterCarol"]["p1_reviewer_id"] == "bob"
    assert res["pg2AfterCarol"]["p2_verifier_id"] == "carol"
    assert res["pg2AfterCarol"]["proposal"]["letter_map_patch"]["explicit_letters"][0]["sender_display"] == "Updated P2 Sender"
