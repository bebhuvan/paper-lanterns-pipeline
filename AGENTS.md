# AGENTS.md — Paper Lanterns Constitutional Reference

Read this file completely—alongside [docs/FOUNDER_INTENT_AND_MANIFESTO.md](docs/FOUNDER_INTENT_AND_MANIFESTO.md) (founder Bhuvan's solo, self-funded mission and Project Gutenberg / Standard Ebooks quality north star) and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) (§3.4 living failure-class taxonomy and §4.1 targeted human proofreading goals)—before modifying any prompt, schema, compiler pass, renderer, or test. Every rule below is enforced mechanically by `./verify`, `uv run lanterns doctor`, and `lanterns.validation.architecture_guard`. Do **not** create `.agents/rules/*.md` files (`AGENTS.md` is the single normative constitution).

---

## 0. Chief-Architect Discipline: The Pipeline Is Sacrosanct (Anti-Cruft & Monotonic Progress Law)

Paper Lanterns is a solo, salary-funded, long-term archival preservation system aiming as close as possible to Project Gutenberg and Standard Ebooks quality—never trade architectural purity for quick wins, lazy workarounds, or creeping complexity, and treat every API dollar and every minute of human eye-strain as precious:

1. **Evidence Only — Zero Guesses:** Before proposing or editing any code in `src/lanterns/`, trace the exact upstream root cause in raw IR/AST/scans and verify your hypothesis empirically across the compiled corpus (`library/`) and `benchmarks/epistolary_exam/`. Never guess, hand-wave, or patch symptoms downstream.
2. **Strict Binary Triage & Multi-Collection Generalization Law:** Every audit or book defect must be classified upfront into one of two buckets—never a brittle middle ground:
   - **(A) Generalizable Pipeline Fix:** Solvable cleanly via structural geometry, typed IR, Pass-2/AST contracts, or corpus attestation with zero `book_id` branches, zero natural-language content-word regexes, zero gimmicks, and zero brittle heuristics. Any behavioral, layout, or prompt rule **must be proven across several (`>= 3`) independent collections** (and held-out pages) before merging; only always-true structural, standards, or security invariants may land on first verified reproduction. If it does not generalize, it stays out.
   - **(B) Plane-2 Book State:** Single-page OCR/scan-damage slips, physical page defects, or 1–2 book layout artifacts belong strictly in `books/<book_id>/corrections/`, `scan_overrides/`, or `structure_overrides.json`—never as ad-hoc rules in `src/lanterns/`.
3. **Fix Upstream Contracts, Never Layer Band-Aids:** Prefer fixing or tightening the upstream contract (e.g., normalizing wire artifacts in `extraction/normalize.py` and gating them in `validators.py` + `compiled_gate.py`, or trusting Pass-2's explicit `senders: []` over prose regexes) rather than adding defensive special cases in 6 renderers.
4. **Monotonic Forward Progress & Test-First Proof:** The main pipeline is sacrosanct—every change must move extraction and assembly quality **strictly forward**, never backward. Every pipeline fix must begin with a failing unit test reproducing the root cause, prove zero regressions across the full test suite (`./verify`), `benchmarks/epistolary_exam/`, and `validate-edition --external-tools`, and stay strictly inside all AST McCabe/branch budgets.

---

## 1. The Archival North Star: 100% Diplomatic Fidelity

Paper Lanterns is archival preservation work—**never** modernization, copy-editing, or summarization:

1. **Preserve Every Printed Character & Mark:**
   - Retain period spellings (`shew`, `connexion`, `publick`, `Mahomedan`), original printer errata, `[sic]`, editorial square brackets (`[? May 1849]`, `[torn]`), and cipher/redaction dashes (`M——`, `Count ***`) verbatim.
   - Preserve lexical/historical ligatures and letterforms (`æ`, `œ`, `Æ`, `Œ`, medial long-s `ſ`) while decomposing ONLY pure presentation ligatures `U+FB00..U+FB06` (`ﬀ`, `ﬁ`, `ﬂ`, `ﬃ`, `ﬄ`) during NFC normalization (`core/unicode_norm.py`).
   - Preserve exact historical Romanization schemes (Hunterian `Rájput`, `Kâshmîr` vs. Geneva IAST `Rājput`, `Śiva`, `ṛ`, `ṣ`, `ṃ`, `ḥ`), exact printed European diacritics (`depôt` vs. `dépôt`), and native inline scripts (Devanagari, Bengali, Gujarati, Tamil, Perso-Arabic, Greek, Cyrillic).
2. **Preserve Epistolary Spatial Layouts in Exact Source Order:**
   - Never reorder blocks to fit a modern template. Bottom-placed datelines, cascading valedictions (`alignment="cascading"`, `line_breaks_preserved=True`), postscripts (`P.S.`), superscriptions (`address_block`), nested enclosures (`ChildSpan`), and outer-margin shoulder notes (`margin_note`) remain in exact printed sequence.
3. **Separate Only Page Furniture—Conserve 100% of Content:**
   - Only `running_header`, `folio`, `scanner_residue`, and `noise` are excluded from reading prose (while remaining auditable in `PageIR`).
   - Every non-furniture `BlockIR` (including `facsimile_plate`) is verified by `source_block_coverage` across both `BookSection.items` and `BookSection.units` for **100% mathematical block conservation**.

---

## 2. Five-Plane Storage & Experiment Isolation Law

Never mix test/canary runs with canonical book editions:

| Plane | Path | Git Tracked? | Rule |
| :--- | :--- | :---: | :--- |
| **1. Sources** | `sources/` | Gitignored | Raw PDFs & JBIG2-free `.originals.pdf` JP2 assemblies; immutable once hashed (`source_pdf_sha256`). |
| **2. Book State** | `collections/`, `books/<book_id>/` | **Tracked** | `book.toml`, `edition.toml` (cited website overlay: `[about]`, `[[people]]`, `[[correspondents]]`, `D25`/`D29`), `structure_overrides.json` (plus legacy `letter_map.json`/`chapter_map.json`), `corrections/*.json`, `proof_ledger.json`, `scan_overrides/page_NNNN.json`, `audit_checks.jsonl`. |
| **3a. Experiments** | `workspace/experiments/` | Gitignored | All `--kind experiment` canaries & benchmarks. Preview compiles go to `workspace/builds/previews/`. |
| **3b. Canonical Runs** | `workspace/runs/<book_id>/<run_id>/` | Gitignored | Only `--kind canonical` runs eligible for `--set-active` (`ir/pages.json`, `ir/structure_auto.json`, `cost_ledger.jsonl`). |
| **4. Library** | `library/<collection>/<book_id>/` | **Tracked** | Compiled Web, Individual Online Letters, EPUB 3.3, Scholarly Markdown, TEI P5 XML, and Proofing Studio. |
| **5. Edge Relay** | `workers/proofing_relay/` | **Tracked** | Stateless Cloudflare Worker + D1 schema for lease-enforced `P1 -> P2` community proofing & daily Git sync. |

---

## 3. Conveyor-Belt Compiler Law & AST Anti-Bloat Gate (`architecture_guard.py`)

`epistolary/` and `renderers/` are deterministic compilers over typed `BlockIR` / `CollectionAST` structures:

1. **Zero Content-Word Regexes or Book Branching:** Never match natural-language words (`"dear"`, `"yours"`, `"sincerely"`, month/correspondent names) in `epistolary/` or `renderers/`, and never write `if book_id == ...` anywhere in `src/lanterns/`. Route strictly on `BlockIR.type`, `epistolary_transition`, `alignment`, `bbox`, continuation flags, `heading_level`, `note_label`, `<fnref>`, and anchored structure plans/overrides.
2. **Strict Acyclic Layer DAG:** `core -> source -> providers -> extraction -> epistolary -> validation -> renderers -> ops -> cli`. Only `providers/` imports VLM SDKs (`google.genai`, `anthropic`, `httpx`). Whole-book LLM structure passes (`Pass 2A/2B/2C`) live in `extraction/structure_pass.py`; `epistolary/` stays 100% pure and `$0` offline.
3. **Ratcheted Complexity & Branch Budgets:** Per-function McCabe complexity `<= 18`; subsystem branch budgets `epistolary <= 230`, `ops <= 100` (renderers capped at `<= 12` modules); per-module branch caps `epistolary <= 95`, `renderers <= 110` (`html_utils.py <= 145`, `render_markdown_tei.py <= 115`), `ops <= 65`; zero value-yielding `ternary_boolop_evasion` expressions (`(cond and val) or fallback`); global prompts `<= 2,000` words/file (`<= 4,500` total) with zero book-specific proper nouns; zero silent `except Exception: pass`; tuning vs. held-out parity on `benchmarks/epistolary_exam/`.

---

## 4. Dual Footnotes, Sacred Human Provenance & Zero-`innerHTML` Security

- ** Wire `<fnref>` vs. `<sup>` & Dual Apparatus:** Pass-1 tags footnote/endnote callouts as `<fnref>...</fnref>` and typographic superscripts (`yᵉ`, `Sʳ`, `dº`, `ˡⁱ`) as `<sup>...</sup>` (with a deterministic attested-footnote fallback for legacy `<sup>`). `compiler.py` populates `BookSection.footnote_ids`, `StructuralUnit.footnote_ids`, and `LetterUnit.footnote_ids` without dropping orphans (`is_orphan=True`), and never suppresses `footnote_parity` warnings via machine `scan_check`/`machine_reread` records (`human_only=True`).
- **Human Work Is Sacred:** Pages marked `p1_proofed` or `verified` (`p2_verifier_id != p1_reviewer_id`) in `proof_ledger.json` are never overwritten by model runs, and `BoundaryAnchor` rebasing preserves human `structure_overrides.json` across single-page re-extractions.
- **Zero-`innerHTML` DOM & Strict CSP:** `renderers/` and `proofing_studio.py` never use `innerHTML`, `outerHTML`, or `insertAdjacentHTML`; all interactive scripts build DOM nodes with `document.createElement` + `textContent` under strict Content-Security-Policy headers.

---

## 5. SDK, Model Routing & Spend Discipline

Before modifying `src/lanterns/providers/`, `config/pricing.json`, or `config/profiles.json`, consult [docs/reference/gemini-api/INDEX.md](docs/reference/gemini-api/INDEX.md) and [docs/reference/claude-api/INDEX.md](docs/reference/claude-api/INDEX.md):

1. **Modern SDKs & Locked v3 Models:** Require `google-genai >= 3.2.0` (`from google import genai`) and `anthropic >= 2.8.0`. Never use `google-generativeai`, legacy `gemini-1.5/2.0/2.5-*`, or `gemini-4-argon` in active profiles. Primary Pass-1 Batch uses `gemini/gemini-4-hydrogen` + symmetric `anthropic/claude-sonnet-5-5` fallback (`[L01]` reserved strictly for Tier-2 `RECITATION`/content-filter rescue); Pass 2A/2B uses `gemini/gemini-3.8-flash`; Pass 2C uses `gemini/gemini-decision-1` (`client.decisions.create` on `v1beta` with `"criteria"` dict, escalating `< 0.85` confidence to `gemini-4-hydrogen`).
2. **SDK Parameter Traps:** Set `MEDIA_RESOLUTION_ULTRA_HIGH` per-part only (never on global `GenerateContentConfig`); clamp `thinking_level="minimal"` up to `"low"` on Gemini `3.7/3.8/4-*`; never pass `temperature=0.0` to Gemini 3/4; always pass `BLOCK_NONE` archival safety settings and explicit millisecond `timeout` alongside `api_version` inside `http_options`; enforce `config/pricing.json` + `--cost-ceiling-usd` via `CostLedger` before spending a token.

---

## 6. Documentation Philosophy: Four Jobs, One Owner Per Fact, Telemetry in JSON

Documentation sprawl and drift are treated as architectural defects enforced by `uv run lanterns doctor`:

1. **Root (`4` files only):** `README.md` (quickstart & map), `AGENTS.md` (single constitution), `DECISIONS.md` (concise ADRs for architectural trade-offs & falsified hypotheses only), and `CATALOG_STATUS.md` (`100%` auto-generated via `uv run lanterns status`).
2. **`docs/` (`3` core files + `docs/reference/{gemini-api,claude-api}/`):**
   - `docs/FOUNDER_INTENT_AND_MANIFESTO.md` — Origin story (in Bhuvan's voice), solo mission, and philosophical manifesto.
   - `docs/ARCHITECTURE.md` — Single unified technical specification (pipeline, schemas, diplomatic/rubric standards, living failure-class taxonomy, model/resource view, targeted `P1 -> P2` proofing, audit checklist). Link to it; never copy its tables elsewhere.
   - `docs/LAB_NOTEBOOK.md` — Reproducible cross-book R&D benchmarks & falsification experiments **only**. Per-book run telemetry belongs strictly in JSON (`edition_manifest.json`, `cost_ledger.jsonl`) and auto-generated `CATALOG_STATUS.md`—never manual prose essays per book, and never leave handoff/scratch `.md` files behind after implementation lands.

---

## 7. Git Commit, Public Pipeline Sync & Live Release Discipline

Agents must keep the repository clean without ever pushing or deploying unprompted:

1. **Pre-Flight Hygiene & Parallel-Session Safety:**
   - Run `git status --short` (and check file `mtime`s if dirty) at the start of every task and immediately before committing. Keep `git config core.hooksPath .githooks` active so `gitleaks` scans every staged commit.
   - **Never** run `git reset --hard`, `git clean`, or blind `git add -A` / `git add .` when untracked or modified files outside your task exist. If another session is actively editing files (`mtime < 5 min`), do not stage or overwrite them; use isolated `git worktree` checkouts or `/swarm` `workspace="share"` for concurrent writers.
2. **Tier 1 — Auto-Commit Locally at Every Verified Milestone (No Prompt Needed):**
   - Once a requested task or milestone passes its verification gates, **commit locally before ending the task**—never leave completed, verified work sitting uncommitted in the working tree:
     - *Pipeline / schema / prompt / test / doc changes*: `uv run ruff check src tests`, relevant `uv run pytest` tests, and `uv run lanterns doctor` pass (`./verify` for full pipeline waves).
     - *Book or wave editions / Plane-2 remediations*: `uv run lanterns validate-edition <book_id> --external-tools --require-hugo` (`0` errors) and `uv run lanterns status` (`CATALOG_STATUS.md`) pass.
   - Stage **explicit paths only** (`git add <paths>`) using Conventional Commits (`feat(...)`, `fix(...)`, `content(...)`, `docs(...)`, `chore(...)`). Never commit failing code, `--kind experiment` outputs, `.env*` secrets, or scratch scripts.
3. **Tier 2 & Tier 3 — Never Push or Deploy Live Without Explicit Owner Instruction:**
   - **Never** push to GitHub or run `wrangler deploy` automatically.
   - **Public Pipeline Repo (`bebhuvan/paper-lanterns-pipeline`):** Sync **only** when the owner explicitly says `"push"`, `"sync public repo"`, or `"take live"`, exclusively via `./scripts/sync_public_pipeline.sh` (exports committed non-`library/` patches into an isolated `/tmp` clone, verifies `0` local `.env` values appear in any git object, runs `gitleaks git` + `gitleaks dir`, and fast-forwards `origin/main`).
   - **Live Website (`paperlanterns.ink` / `../Paper Lanterns Site`):** Push and run `wrangler deploy` **only** when the owner explicitly says `"take live"` or `"deploy"`, after `../Paper Lanterns Site/verify` passes completely.
