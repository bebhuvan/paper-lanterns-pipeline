---
name: wave-swarm-ops
description: >-
  Standard operating playbook for running multi-book archival digitization waves with a
  /swarm coordinator, frontier book-runners, 5-vector cross-family adversarial reviewers,
  and pixel-level @verifier adjudication across Phase 1 scouting, Phase 2 Sonnet Batch
  extraction, Phase 3 visual & OCR-witness proofing, and Phase 4 Plane-2 remediation +
  Empirical Failure Ledger.
---

# Wave Swarm Operations Playbook

Follow this playbook whenever launching a multi-volume digitization wave with `/swarm` (Classical Wave 2+, Regional/Indic Waves, Modern Correspondence Waves) alongside `AGENTS.md`, `.agents/skills/ingest-and-canary/SKILL.md`, `.agents/skills/native-vision-adjudicator/SKILL.md`, `.agents/skills/community-proofing-ops/SKILL.md`, and `.agents/skills/adversarial-edition-audit/SKILL.md`.

**Quality North Star (Surpassing Project Gutenberg & Standard Ebooks):** Aim for **100% diplomatic fidelity**—preserving every printed table, Roman calendar/concordance, section heading/subheading, top/bottom dateline, salutation, cascading valediction, postscript, inline verse, outer-margin shoulder note, polytonic Greek accent, Latin ligature, authentic compositor erratum, and dual footnote apparatus across Whole-Book Web, Standalone Individual Letters, EPUB 3.3, Scholarly Markdown, TEI P5 XML, Hugo, and Proofing Studio with zero validation blockers.

---

## 1. Swarm Architecture, Workspace Isolation & Model Routing

- **Concurrency & Git Safety (CRITICAL):**
  - **Never** run two active swarms concurrently in the same working copy. Git index locks, `CATALOG_STATUS.md`, `books/<id>/`, and shared `tests/` will collide.
  - Before starting a new wave in a new tab/conversation, verify either (a) the prior wave's commits are cleanly landed (`git status --short` empty), or (b) run the second wave inside a dedicated `git worktree` (e.g., sharing `sources/` via symlink so immutable downloads are not duplicated).
- **Role & Model Split (Two Approved Profiles):**
  - **Hybrid Frontier Roster (Default for maximum archival quality):**
    - **Coordinator + `@verifier`**: Active primary / high-acuity vision model (`gemini-4-carbon-medium` / `gemini-4-neon-high`) for judgment, scan pixel adjudication, and final commit gate.
    - **Book-runners (1 per volume for Phases 1–2)**: `gemini-4-hydrogen-medium` (or `gemini-3.8-flash-high` in quota-frugal mode).
    - **5-Vector Cross-Family Adversarial Reviewers (Phase 3)**: `@audit-boundaries`, `@audit-apparatus`, `@audit-layout` (`gemini-4-hydrogen-high`), `@audit-glyphs` (`gemini-4-neon-high`), and `@audit-philology` (`claude-opus-5-5-high` for orthogonal cross-family verification).
  - **Quota-Frugal Roster:** Primary model for Coordinator + `@verifier`; Gemini Flash (`gemini-3.8-flash-high`) for book-runners and specialist proofers.
  - **Workspace mode**: Workers that only read scans/IR/compiled HTML or run separate `<book_id>` CLI pipelines may share the repository (`inherit`) cleanly as long as each worker owns distinct `<book_id>` targets and **never edits `src/lanterns/`, `prompts/`, `schemas/`, or `CATALOG_STATUS.md` in parallel**. Only the coordinator edits shared root files or `CATALOG_STATUS.md` (via `uv run lanterns status`) at the end.
- **Pass-1 API Key & Profile Discipline:**
  - Always double-check environment/slot flags requested by the user (e.g., `LANTERNS_ANTHROPIC_KEY_SLOT=2` + `--profile claude_sonnet_epistolary` with `--batch` so spend routes to the intended key and `--cost-ceiling-usd` prevents runaway retries).

---

## 2. Four-Phase Execution Flow (Read-Only on `src/lanterns/`)

### Phase 1 — Scan Scouting & Visual Optical Triage ($0)
1. Query Internet Archive with `uv run lanterns search-archive` and IA metadata API across **all** unrestricted digitized copies of the target volume/edition before settling on a seed ID.
2. **Hard selection criteria:**
   - Must have unrestricted continuous-tone `_jp2.zip` camera scans (`360–500+ PPI` preferred; avoid bitonal Google JBIG2-only PDFs without JP2s).
   - Must be **100% Public Domain worldwide** (check translator/editor death dates and imprint leaf for `US`, `India`, and `UK/EU`; exclude `access-restricted-item: true` Controlled Digital Lending).
   - English-only editions unless multilingual layout is explicitly targeted (reject facing-page Loeb Greek/Latin interleaving when building English-only correspondence editions).
   - Prefer single-page leaves over unsplit 2-up camera spreads.
3. Download (`uv run lanterns fetch-archive <id>`), register (`uv run lanterns init-book ... --collection <slug> --profile <profile>`), run `uv run lanterns triage-pdf <book_id>`, and inspect rendered `.png` scans with `read_file` on:
   - Title page, copyright/imprint leaf, Table of Contents, and 2 mid-book letter + footnote pages.

### Phase 2 — Bounded Canary → Canonical Batch → Compile → Hugo → Strict Gate
1. Run a 6-page `--kind experiment` canary (`--cost-ceiling-usd 0.25`) spanning frontmatter, a multi-letter boundary page, dense footnotes, tables/verse, and polyglot/diacritic script. Visually compare >= 2 rendered `.png` leaves against `pages/page_NNNN.json` before spending on full extraction.
2. Execute full canonical extraction, structure, compile, citation overlay, Hugo export, and strict validation:
   ```bash
   LANTERNS_ANTHROPIC_KEY_SLOT=2 uv run lanterns extract <book_id> \
     --kind canonical --run-id canonical-sonnet55-batch-v1 \
     --profile claude_sonnet_epistolary --batch --cost-ceiling-usd 6.50
   uv run lanterns structure <book_id> --run-id canonical-sonnet55-batch-v1 --cost-ceiling-usd 0.35
   uv run lanterns compile <book_id> --run-id canonical-sonnet55-batch-v1 --set-active
   # Author cited books/<book_id>/edition.toml ([edition], [[correspondents]], [about], [[people]])
   uv run lanterns render-hugo <book_id>
   uv run lanterns validate-edition <book_id> --external-tools --require-hugo
   ```
3. Confirm `0` validation blockers across EPUBCheck 5.1, TEI RelaxNG, block conservation (`source_block_coverage`), zero-`innerHTML`, Hugo frontmatter/B.C. dates, and Proofing Studio shards (`proofing/pages/pNNNN.json`).

### Phase 3 — 5-Vector Cross-Family Adversarial Review (Read-Only on `src/lanterns/`)
Generate a `$0` risk-ranked manifest of **15–20 suspect/hard pages per volume** from `ir/pages.json` + `collection_ast.json` (`<unclear>` spans, diacritic drift warnings, unmatched callouts / unlinked footnotes, high footnote/table/verse density, short boundary headers, failed-closed or low-block pages, TOC vs `LetterUnit` count deltas) **plus whole-book IA OCR-witness vs. `ir/pages.json` divergence flags** (pages with large character/number deltas to catch silent drops or VLM loops on unflagged leaves) **plus 5 stratified random pages**.

Fan out the 5 adversarial reviewers—every reviewer **must open actual rendered `.png` scans with `read_file`** and compare pixel-by-pixel against `web/`, `letters/`, `epub/`, `markdown/`, `tei/`, and `hugo/`:
1. **`@audit-boundaries`**: Multi-letter splits, Roman/Greek numerals in letter headers (`To <Recipient>`), chronological numbering continuity, frontmatter life/introduction or backmatter indexes leaking into letters, nested `ChildSpan` enclosures, editorial bridges, TOC count vs `LetterUnit` count.
2. **`@audit-apparatus`**: `<fnref>` vs. typographic `<sup>`, bidirectional `#fn` ↔ `#fnref` across chapter & standalone-letter views, side-by-side 2-column footnotes merged into one block, cross-page split footnotes, orphan/uncalled notes, leading `<fnref>N</fnref>` echoes inside footnote bodies.
3. **`@audit-layout`**: Every table & Roman calendar/concordance (`table_caption`, `table_row` cells), section headings/subheadings, datelines (top & bottom), salutations, cascading valedictions, postscripts, line breaks in verse/inscriptions, running-header leaks into body prose, margin notes (`margin_note`).
4. **`@audit-glyphs`**: Polytonic Greek breathings/accents (`ἀ`, `ἁ`, `ῆ`, `ῖ`, iota subscripts), Latin ligatures (`æ`, `œ`) and circumflexes/macrons, serif `1` vs `I` vs `l` numeral confusions (`I22` → `122`, `II` → `11`), archaic spellings, `<unclear>` vs verso bleed-through, and verification of every OCR-witness divergence leaf so zero dropped lines survive.
5. **`@audit-philology`** *(orthogonal cross-family model, e.g., `claude-opus-5-5-high`)*: End-to-end philological & packaging review across `markdown/`, `tei/`, `epub/`, `hugo/`, `letters/`, and `edition.toml` — verifying B.C. astronomical ISO dates (`-0067` = `68 B.C.`), classical/patristic prosopography & scan citations, TEI P5 `<correspDesc>` + `<opener>`/`<closer>`, Standard-Ebooks-grade EPUB 3.3 navigation/accessibility, and cross-references.

### Phase 4 — `@verifier` Pixel Adjudication & Empirical Failure Ledger
- **Mandatory Diagnostic Triad (No Guessing — Always Do the Hard Bit):** Every finding submitted for adjudication or remediation must state:
  1. **Exact Scan/Wire/IR Root Cause** (`book_id`, `page`, `block_id`, pixel observation from `read_file` on `.png`, and current compiled output)
  2. **Expected Verbatim Diplomatic Output** (exact source-faithful characters/structure)
  3. **Strict Bucket Classification** (**Plane-2 Book State** vs. **`>= 3`-Collection Generalizable Pipeline Root Cause**).
- `@verifier` opens the exact `.png` leaf (`read_file`) for every flagged issue to reject false alarms and separate **true OCR/typing defects** from **authentic printer errata / physical damage**.
- Apply verified per-book fixes strictly in **Plane 2** (`books/<book_id>/`), `$0` recompile, re-run `render-hugo`, and re-validate (`--external-tools --require-hugo`).
- Produce a structured **Cross-Book Empirical Failure Ledger** grouping every real bug (`book_id`, `page`, `block_id`, scan proof, and cross-collection count `>= 3`). Any pipeline fix (`Commit 2`) requires empirical proof across `>= 3` independent collections, a failing unit test first, full `./verify` + `lanterns doctor` + `benchmarks/epistolary_exam/`, and empirical recompile validation across actual shelf books—never book-specific hacks, content-word regexes, gimmicks, or brittle deterministic rules.

---

## 3. What to Watch Out For (Empirical Trap Checklist)

1. **Leading `<fnref>N</fnref>` echoes in footnote bodies (`fnref_inside_footnote_body`)**: VLMs sometimes wrap the footnote's own label (`<fnref>1</fnref> Note text...`) even though `note_label="1"` already renders it. Strip the leading `<fnref>N</fnref>` via `set_text` in Plane 2 unless it is genuinely an internal cross-reference note.
2. **Side-by-side 2-column footnotes merged into one block**: Scholarly footnotes like `3 VIII. xiii. 4.   4 IX. ix. 12.` often extract as `"VIII. xiii. 4. <fnref>4</fnref> IX. ix. 12."`. Fix via `op: "split_block"` with `"split_blocks"`.
3. **Uncalled page-foot editorial / letter commentary notes**: Editions such as Fitzgerald's Synesius place letter-level commentary at the bottom of the page keyed by letter number (`4. This letter was written...`) with no inline body callout. If authentic bottom-of-page commentary (not a true missing callout), reclassify from `footnote` to `editorial` (`set_type`) so readers aren't shown false `[Unlinked note]` badges.
4. **Authentic original printer errata & physical damage (`DO NOT "FIX"`)**:
   - Authentic printer slips (`1` in prose vs `2` in footnote; inconsistent historical spelling `Petale` vs `Petalë` printed on the page; uninked type ` ypes`) are **diplomatic compositor ink**—confirm them in `audit_checks.jsonl` (`confirmed_original_compositor_ink`), **never** silently copy-edit them.
   - Physical gutter rub / damp loss (`<unclear>`) is honest diplomatic uncertainty—retain `<unclear>` unless legible in the PNG or collated from a second verified scan.
5. **Verso bleed-through & marginal pencil marks (`scanner_residue` vs `noise`)**: Blank reverse-page show-through or reader pencil marginalia should be `scanner_residue` (never `body` with `<unclear>`).
6. **B.C. astronomical ISO dates (`-YYYY`)**: Classical correspondence uses negative ISO years (`-0050` = `51 B.C.`); check Hugo frontmatter & display formatting.
7. **Serif `1` / `I` / `l` confusion in numerals & Roman headers**: Watch headers and folios (`I` vs `1`, `II` vs `11`, `I20` vs `120`, `I22` vs `122`).
8. **Back-of-book `<page>. <note>.` endnote volumes**: Record unmatched endnotes cleanly in the Empirical Failure Ledger; do not add ad-hoc `src/lanterns/` heuristics before confirming the layout across `>= 3` independent collections (`AGENTS.md §0`).

---

## 4. Constitutional Do / Do-Not Laws & `correction-v2` Reference

### Strict Do / Do-Not Rules
- **DO NOT** write `p1_proofed` or `verified` into `books/<book_id>/proof_ledger.json` (or include `page_signoff` / `page_signoffs` in AI proposals). Those states belong strictly to two independent humans (`P1 != P2`). Keep `recorded_signoffs == 0`!
- **DO** include `"generated_by": "<tool-or-pass>"` and `"source": "machine"` on all AI-authored `correction-v2` proposals, ingest via `uv run lanterns intake <book_id> <proposal.json>`, and log pixel audits in `books/<book_id>/audit_checks.jsonl`.
- **DO NOT** edit `src/lanterns/` or `prompts/` mid-wave. Collect the Empirical Failure Ledger first; never introduce `book_id` branches, natural-language content-word regexes, gimmicks, or brittle deterministic heuristics (`AGENTS.md §0, §3`). Write failing regression tests and prove empirical recompile accuracy across actual shelf books before landing generalizable fixes (`>= 3` collections).
- **DO NOT** leave scratch `.md` reports in root or `docs/` (`uv run lanterns doctor` rejects unauthorized docs paths). Keep temporary JSON/scripts inside `<appDataDir>/brain/<conversation-id>/scratch/`.

### `correction-v2` Allowed `op` Reference (Schema: `schemas/correction_v2.schema.json`)
| `op` | Key Payload Fields | Typical Use |
| :--- | :--- | :--- |
| `set_text` | `replacement_tagged_text` | Fix OCR typo, polytonic accent, missing `<fnref>`, `<unclear>`, leading `<fnref>` echo |
| `set_type` | `replacement_type` | Reclassify `footnote` → `editorial`, `noise` → `scanner_residue`, `body` ↔ `verse` |
| `set_alignment` | `replacement_alignment` | Fix `cascading`, `right`, `center`, `indented`, `two_column_left/right` |
| `set_transition` | `replacement_transition` | Set `starts_new_letter`, `starts_enclosure`, `ends_enclosure`, `none` |
| `set_note_label` | `replacement_note_label` | Correct footnote/margin note marker (`"1"`, `"*"`, etc.) |
| `set_cells` | `replacement_cells` | Repair table row cell splits |
| `split_block` | `split_blocks: [{type, note_label?, tagged_text, alignment?, epistolary_transition?}, ...]` | Separate two merged footnotes or run-on headers/paragraphs |
| `merge_with_next` | *(none beyond target `block_id`)* | Rejoin falsely split paragraph or verse block |
| `drop_residue` | *(none beyond target `block_id`)* | Drop confirmed scanner artifact inside `corrections/` flow |

*(Use `books/<book_id>/structure_overrides.json` for `force_split_before_block_ids` / `forbid_split_before_block_ids` / metadata overrides, keeping `"date_iso": null` explicit when clearing a false auto date.)*

---

## 5. Clean Three-Commit Landing Cadence

Land waves in clean atomic commits on `master` (passing `./verify` and `uv run lanterns status` before final commit):
1. **Commit 1 — Pure Archival Wave Content:** `books/<wave_books>/`, `library/<collection>/<wave_books>/`, `CATALOG_STATUS.md`.
2. **Commit 2 — Test-First `$0` Pipeline Hardening (only after `>= 3` collection proof):** `tests/`, `src/lanterns/` (with failing test verified first, full `./verify` + `lanterns doctor` `violation_count: 0`).
3. **Commit 3 — Plane-2 Polish & Recompile:** `books/<books>/`, recompiled `library/`, `CATALOG_STATUS.md`, ensuring zero untracked artifacts and `git status --short` completely clean.
