# Architectural Decision Records (DECISIONS.md)

Append-only record of foundational architectural choices in **Paper Lanterns**, why they were made, and what alternatives were rejected. To revise a decision, append a new numbered ADR referencing the superseded entry.

---

## D1 — Five-Plane Storage & Strict Experiment vs. Canonical Run Isolation (2026-11-16)

- **Decision:** Partition all repository state into five non-overlapping planes: (1) `sources/` (immutable raw PDFs/JP2s, gitignored), (2) `collections/` + `books/<book_id>/` (durable tracked config, human corrections, `proof_ledger.json`, `letter_map.json`, `scan_checks/`), (3) `workspace/` (gitignored ephemeral compute split strictly into `workspace/experiments/<book_id>/<exp_id>/`, `workspace/runs/<book_id>/<run_id>/`, and `workspace/builds/previews/`), (4) `library/<collection>/<book_id>/` (tracked canonical editions), and (5) `workers/proofing_relay/` (Cloudflare Worker + D1 community proofing queue).
- **Why:** Earlier digitization pipelines stored human fixes inside run directories and allowed quick single-page prompt tests to overwrite or pollute canonical book shelves and status ledgers. Separating `experiments/` from `runs/` lets operators and QA agents run aggressive canary tests freely while keeping `library/` and `CATALOG_STATUS.md` spotless and provenance-pure.
- **Rejected:** A single `data/books/<id>/extractions/` mutable folder shared by tests and production runs; storing human edits inside ephemeral run folders.

---

## D2 — Lean Epistolary Observation Wire Schema with Constrained Inline Tags (2026-11-16)

- **Decision:** VLMs emit `PageExtractWire` (`schemas/page_extract_wire.schema.json`) containing visual observations only: `printed_folio`, `page_orientation`, `warning_codes`, and ordered `WireBlock` items with 28 semantic `BlockType`s, `[x0, y0, x1, y1]` `0..1000` `bbox`, `alignment`, `epistolary_transition` (`none`, `starts_new_letter`, `starts_enclosure`, `ends_enclosure`), `line_breaks_preserved`, `note_label`, `continues_from_prev`/`continues_to_next`, and verbatim `text` marked up exclusively with six constrained tags (`<i>`, `<b>`, `<sc>`, `<sup>`, `<sub>`, `<unclear>`). `extraction/normalize.py` deterministically parses tags into `(plain_text, list[StyleSpan])` on `BlockIR`.
- **Why:** Asking VLMs to emit 0-based Unicode codepoint offsets (`start`, `end`) wastes ~50% of output tokens and breaks constantly on multi-byte IAST/Indic/European diacritics. Constrained inline tags preserve exact typography at minimal token cost while deterministic Python code computes exact spans and SHA-256 hashes.
- **Rejected:** Character-offset style annotations on the VLM wire; two-pass separate italic re-extraction (`format.py`) which doubled VLM spend and risked text drift between passes.

---

## D3 — Unified `CollectionAST` Driving Both Complete Books and Individual Online Letters (2026-11-16)

- **Decision:** Compile every volume once into a single validated `CollectionAST` (`schemas/collection_ast.schema.json`) containing both the sequential `BookSection` stream (`frontmatter`, `chapter`, `epistolary_part`, `appendix`, `index`, `backmatter`) and the indexed `LetterUnit` sequence (with `preceding_editorial_block_ids` and `following_editorial_block_ids`). All five output formats—Whole-Book Web HTML, Individual Online Letters (`letters/index.html` + `<slug>.{html,md,json}`), EPUB 3.3, Scholarly Markdown, and Archival TEI P5 XML (`<correspDesc>`)—render purely from `CollectionAST`.
- **Why:** Correspondence is read in two distinct ways: cover-to-cover as an edited historical book (where biographer narrative between letters matters), and letter-by-letter as searchable historical artifacts (by sender, recipient, date, or topic). Divergent assembly pipelines inevitably drift in text, numbering, or footnotes.
- **Rejected:** Separate assembly code paths for EPUB vs. Web/Astro; dropping interleaved `editorial` blocks or merging biographer commentary silently into letter bodies.

---

## D4 — Dual Footnote Projection: Chapter-End in Books, Self-Contained in Standalone Letters (2026-11-16)

- **Decision:** `epistolary/compiler.py` stitches cross-page split footnotes (`continues_from_prev=True`), resolves per-page resetting symbols (`*`, `†`, `‡`, `§`, `‖`, `¶`), variant letters (`a`, `b`, `c`), and numbers (`1`, `2`, `3`) into globally unique `FootnoteItem`s (`fn-p0012-1`), and projects references onto **two** surfaces simultaneously:
  1. `BookSection.footnote_ids` — ordered section/chapter-end apparatus for Complete Book Web, EPUB 3 (`epub:type="footnote"`), and Markdown.
  2. `LetterUnit.footnote_ids` — exact subset of footnotes referenced inside that letter (and its attached framing blocks), rendered directly at the bottom of `<slug>.html` and `<slug>.md` with working bidirectional `#fnref-*` <-> `#fn-*` links.
  Unmatched footnotes are retained with `is_orphan=True` and an explicit `[Unlinked note, p. <folio>]` warning—never dropped.
- **Why:** In a standalone online letter, a footnote link pointing to a separate chapter file breaks self-contained reading; in a full book chapter containing 40 short letters, repeating apparatus 40 times interrupts narrative flow unless aggregated cleanly at section end.
- **Rejected:** Global end-of-book footnote dumps; dropping unlinked footnotes when lead type wore away a superscript marker.

---

## D5 — Diplomatic Source-Order Preservation of Unusual Epistolary Layouts (2026-11-16)

- **Decision:** Preserve blocks inside every `LetterUnit` in exact physical reading order alongside spatial metadata (`alignment` in `left`, `center`, `right`, `indented`, `cascading`, `inline`, `two_column_left`, `two_column_right`; `line_breaks_preserved`; `dateline_position` in `top`, `bottom`, `inline`, `absent`).
- **Why:** Historical correspondence across centuries places datelines at bottom-left after the signature (Erasmus, Goethe, 18th-c. English), cascades polite valedictions across four stepped lines (*"I am, / Sir, / Your most obedient / humble Servant"*), prints marginal age/date shoulder notes (`1831. Æt. 39.`), and appends postscripts (`P.S.`) or postal superscriptions (`address_block`) after the signature. Normalizing letters into a rigid `[Header -> Date -> Salutation -> Body -> Close]` template falsifies archival typography.
- **Rejected:** Reordering bottom datelines to the top of the letter; flattening cascading valedictions and multi-line signatures into left-aligned body paragraphs.

---

## D6 — Three-Stage Block-Level Letter Boundary Compiler + `letter_map.json` (2026-11-16)

- **Decision:** Segment correspondence at **`BlockIR` granularity** (never coarse page granularity) across three stages without a single content-word regex:
  1. **Structural & Transition Routing:** Split at `epistolary_transition == "starts_new_letter"` and structural block transitions (`letter_header`, `ornamental_break` preceding opener, new opener after completed `signature`/`postscript`/`address_block`) while keeping `starts_enclosure`..`ends_enclosure` inside the parent `LetterUnit` (`has_enclosure=True`).
  2. **Selective Ambiguity Adjudication:** Escalate ambiguous transitions to `gemini-decision-1` (`client.decisions.create` `noul`/`choice` with 0 output tokens) and `gemini-4-hydrogen` (`boundary_arbiter_v1.md`).
  3. **Deterministic Human Override (`books/<book_id>/letter_map.json`):** Apply `force_split_before_block_ids`, `forbid_split_before_block_ids`, and `explicit_letters` metadata overrides last so human judgment always wins at `$0` re-compile cost.
- **Why:** Pages frequently hold three short letters/telegrams on a single leaf or one letter spanning six pages with a quoted inner letter on page 3. Page-level segmentation cannot represent multi-letter pages, and English regexes (`Dear`, `Yours`) fail immediately on Latin, German, French, or Sanskritized letters.
- **Rejected:** Page-level boundary indices; sliding-window text-LLM re-reading of whole books; regex matching on salutation/valediction words.

---

## D7 — Multi-Model, Multi-Harness Resilience & 4-Tier Anti-`RECITATION` Defense (2026-11-16)

- **Decision:** Concentrate all VLM calls behind `src/lanterns/providers/` supporting native `google-genai >= 3.2.0` (`gemini-4-hydrogen`, `gemini-4-argon`, `gemini-4-carbon`, `gemini-3.8-flash`, `gemini-decision-1`), OpenAI-compatible vision endpoints (`openrouter/qwen/*`, `qwen_cloud/*`, `deepseek/*`), Anthropic (`claude-sonnet-5-5`, `claude-haiku-5-5`), and `gemini_cli_harness` (supporting committed native-vision `books/<book_id>/scan_checks/page_NNNN.json` overrides and optional CLI subprocess execution). Route failures through four tiers: (1) Primary model (with optional `[L01]` scanline prefixing), (2) Same-family alternate model or 2-band horizontal image split on `RECITATION`/`MAX_TOKENS`, (3) Cross-family VLM fallback (`Qwen` / `Claude`), and (4) Explicit `PageIR(failed_closed=True)` banner—never silent page loss.
- **Why:** Famous public-domain letters (Goethe, Napoleon, Gandhi, Newton) can trigger VLM memorization/recitation stops on one model family while succeeding cleanly on `[L01]` scanline-prefixed retries or an independent model family.
- **Rejected:** Single-provider lock-in; retrying the identical model+prompt in a loop; silently skipping failed pages.

---

## D8 — Distributed Proofreaders (`P1 -> P2`) Community Edition & Sacred Human Text (2026-11-16)

- **Decision:** Follow the Distributed Proofreaders / Wikisource two-round page verification model (`unproofed -> p1_proofed -> verified` requiring two distinct human reviewers `p2_verifier_id != p1_reviewer_id`), backed by a lightweight Cloudflare Worker + D1 work-in-progress queue that exports daily to Git. In `epistolary/corrections.py`, pages with human `p1_proofed` or `verified` status in `proof_ledger.json` are **never** overwritten by subsequent model extractions. Edition provenance badges (`blocked < community < machine_checked < source_certified`) report exact machine vs. human page counts honestly.
- **Why:** Losing human volunteer corrections on a model re-run (the historical Trove failure mode) destroys community trust. Conversely, blocking public access for years awaiting 100% manual keyboarding defeats public-domain liberation when a `community` or `machine_checked` edition with co-present scan links is already 99%+ accurate.
- **Rejected:** Per-edit GitHub PR spam from an internet-facing Worker holding repo write tokens; single-reviewer self-verification; overwriting human-proofed text during re-extraction.

---

## D9 — Zero-`innerHTML` DOM Construction & Strict CSP in Proofing Studio and Readers (2026-11-16)

- **Decision:** Forbid `innerHTML`, `outerHTML`, and `insertAdjacentHTML` across `proofing_studio.py` and interactive client scripts (enforced statically by `doctor.py` and `compiled_gate.py`). Build all dynamic UI elements via `document.createElement` and `textContent`, ship page payloads as pure JSON shards (`proofing/pages/pNNNN.json`), and emit a strict `<meta http-equiv="Content-Security-Policy">` header.
- **Why:** Historical transcriptions and community proposals contain raw angle brackets, archaic markup, and untrusted user input. Structural elimination of HTML sink APIs prevents stored/DOM XSS by construction rather than relying on fragile regex sanitizers.
- **Rejected:** Hand-rolled JS HTML sanitizers; embedding page data inside `<script>` string literals.

---

## D10 — Strict Anti-Sprawl Documentation Cap & Evidence-Only Claims (2026-11-16)

- **Decision:** Enforce a fixed allowlist of Markdown files via `uv run lanterns doctor`: four root files (`README.md`, `AGENTS.md`, `DECISIONS.md`, auto-generated `CATALOG_STATUS.md`) and six `docs/` files (`FOUNDER_INTENT_AND_MANIFESTO.md`, `ARCHITECTURE.md`, `ARCHIVAL_STANDARDS_AND_RUBRIC.md`, `COMMUNITY_PROOFING_DESIGN.md`, `ADVERSARIAL_REVIEW_FRAMEWORK.md`, `LAB_NOTEBOOK.md`) plus the durable `docs/reference/gemini-api/` snapshot. Every empirical claim must cite actual executed runs, native-vision pixel checks, and `cost_ledger.jsonl` spend.
- **Why:** Multi-agent and multi-sprint repositories rapidly decay when scratch notes, redundant status summaries, and unverified claims proliferate across dozens of `.md` files.
- **Rejected:** Unbounded `docs/*.md` scratch files; qualitative accuracy claims without page/pixel citations.

---

## D11 — AST-Based Structural Anti-Bloat & Complexity Budget (`architecture_guard.py`) (2026-11-16)

- **Decision:** Enforce architectural cleanliness via Python `ast` analysis (`src/lanterns/validation/architecture_guard.py`) rather than naive per-file `wc -l` line-count tripwires alone. Specifically enforce: (1) AST ban on natural-language content-word regexes/comparisons in `epistolary/` and `renderers/`, (2) ban on `book_id`/author conditionals across `src/lanterns/`, (3) per-function McCabe cyclomatic complexity ceiling (`<= 18`) **plus** total subsystem AST branch-node and module-count budgets across `epistolary/` and `renderers/`, (4) strict acyclic layer imports (`core -> source -> providers -> extraction -> epistolary -> validation -> renderers -> cli`), (5) global prompt word-count & proper-noun hygiene guards on `prompts/*.md`, and (6) ban on silent `except Exception: pass`.
- **Why:** Per-file line-count limits are trivially gamed by splitting tangled special-case branching across 20 tiny helper modules, and naive substring greps miss AST-level regex compilations or layer-inversion imports. Measuring cyclomatic complexity + subsystem-wide branch budgets stops architectural rot at its root.
- **Rejected:** Relying solely on `wc -l` line tripwires; allowing `epistolary/` or `renderers/` to accumulate ad-hoc fallback branches per book.

---

## D12 — Stratified Tuning vs. Held-Out Epistolary Generalization Exam (2026-11-16)

- **Decision:** Maintain a permanent, pixel-verified 12-page multi-book benchmark in `benchmarks/epistolary_exam/` partitioned strictly into `split: "tuning"` (6 pages) and `split: "held_out"` (6 pages) spanning diverse historical correspondence archetypes (multi-letter pages, 18th-c. long-s & cascading closes, Latin dense footnotes, polyglot unchaptered letters, marginalia `Æt.`, Indian correspondence), evaluated automatically by `evaluate_epistolary_exam()` and `uv run lanterns benchmark`.
- **Why:** Tuning prompts or segmentation rules solely on the pages where a bug was discovered invites silent regressions and overfitting. Measuring generalization gap between `tuning` and `held_out` splits guarantees that structural fixes generalize across centuries, scripts, and printers.
- **Rejected:** Single-book smoke testing; tuning rules directly on the entire benchmark without a held-out split.


## D13. Empirical Multi-Provider Routing Law: Qwen 4 Max & Official Anthropic Claude 5.5 Tiers (2026-11-16)
- **Decision:** Integrate the official `anthropic >= 2.8.0` Python SDK (`output_config.format` constrained JSON decoding, `output_config.effort`, `0.05x` prompt caching, Message Batches) across Opus, Sonnet, and Haiku tiers, and `qwen_cloud/qwen4-max` via QwenCloud Global (`reasoning_effort="low"`, `$0.071/1M` cache read). Enforce era-specific routing in `config/profiles.json` based on our 36-call pixel-scored bake-off:
  1. **All-Era / Pre-1800 Long-s (`ſ`) & Polyglot Tiers:** `gemini-4-hydrogen`, `claude-opus-5-5`, and `qwen4-max` (all verified `17/17` exact medial `ſ` + `Labiatæ` + `Carrotte` preservation).
  2. **19th/20th-Century Modern-Orthography Tiers:** `claude-sonnet-5-5` (`~$0.0107/page` in `--batch`) is the proven workhorse for post-1800 non-long-s volumes (preserving Russian tonic acutes, polytonic Greek, French/German diacritics, `toc_entry` small-caps, and two-column indices across Hooker 1848, Broughton 1892, Voltaire 1919, and Tolstoy 1903). By contrast, `claude-haiku-5-5` (`$0.0014/page`) is restricted to pure ASCII/plain-English experiments because it dropped Russian tonic acute accents (`VERIGIN`, `DOUKHOBOR`, `BONDAREF`, `Desyatina`) and collapsed `CONTENTS` into a single `table_row` on the Tolstoy 1903 canary (`docs/LAB_NOTEBOOK.md`). Both Sonnet 5.5 and Haiku 5.5 are excluded from pre-1800 long-s (`ſ`) books.
  3. **Disqualified Primary Wire Models:** `qwen3.7-plus` (`0/4` valid Wire JSON) and `qwen3.8-flash` (`1/4` valid Wire JSON) are excluded from primary extraction routes.
- **Reason:** Live pixel-verified evidence across 9 models × 4 historical archetypes (`docs/LAB_NOTEBOOK.md`) exposed exact orthographic and schema failure boundaries that synthetic benchmarks miss.
- **Rejected:** Treating all Qwen 3/4 or Claude tiers as interchangeable drop-ins across 18th-century vs. 19th-century typography; relying on unverified prompt-only JSON without `output_config.format` on Claude.

---

## D14. Crash-Resumable 50%-Discount Batch Extraction (`--batch`), JBIG2-Free `.originals.pdf` Assembly & Multi-Witness Collation (2026-11-16)
- **Decision:**
  1. `lanterns fetch-archive <id>` automatically streams `*_jp2.zip` + `scandata` (both `.xml` and `scandata.zip`) to assemble a JBIG2-free `<id>.originals.pdf` (`/JPXDecode`, preserving full 400–600 PPI optical camera resolution without 1-bit `/JBIG2Decode` glyph-substitution masks).
  2. Support end-to-end 50%-discounted VLM batch extraction (`lanterns extract --batch`) via `src/lanterns/extraction/batch_runner.py`, encoding images as `quality=94` WebP in bounded `25`-page chunks (`~28 MB`/batch, with recursive HTTP `413` payload auto-halving), checkpointing every `batch_id` atomically in `run_dir/batch_jobs.json` before polling so `--resume` re-attaches without double-submitting, and automatically routing any single failed batch item through `FallbackRouter`. Note: pass `--cost-ceiling-usd 14.00` on 350–400 page books so pre-flight slot reservations (`~$0.0268/page`) submit in one wave while actual billed batch spend settles at `~$3.60–$4.55`.
  3. When a primary scan witness suffers physical page mutilation (e.g., torn fore-edge on UCLA `letterswrittenin00brou` pp. 175–176), never allow VLM contextual guessing; wrap damaged spans in `<unclear>` and collate verbatim against a second archival witness of the identical edition via IIIF slice streaming into Plane-2 `books/<book_id>/corrections/`.
- **Why:** Batch mode cuts 300–600 page extraction spend in half (`0.5x` token multiplier) without sacrificing per-page cross-family rescue or crash durability, while `.originals.pdf` eliminates Archive.org derivative JBIG2 corruption at the source.
- **Rejected:** Single monolithic 300+ page batch POSTs or uncompressed lossless WebP chunks >50 pages (exceeding Anthropic's `256 MB` HTTP cap); re-submitting uncollected batches on process restart; transcribing derivative Text PDFs containing JBIG2 `/SMask` layers.

---

## D15. Hybrid Essay + Correspondence Volumes, Cross-Page Paragraph Coalescing & Multi-Paragraph Footnotes (2026-11-16)
- **Decision:**
  1. **Hybrid Volumes (`Essays and Letters`, `Life, Letters, and Speeches`):** Non-epistolary essays/treatises on Arabic folios keep `SectionKind = "chapter"` (`segmentation.py`: `_classify_h1_slices`, `_is_trailing_prose_date`), pre-TOC signed Roman-folio Prefaces remain `"frontmatter"`, and `"starts_enclosure"` only nests inside an already-active `LetterUnit` (never turning a speech quoted inside an essay into a spurious letter). `books/<book_id>/chapter_map.json` maps exact 1-to-1 Whole-Book chapter boundaries when numbered essays and numbered letters share a single sequence (`I–XXVI`).
  2. **Cross-Page Split Paragraphs (`renderers/html_utils.py`):** Renderers coalesce `continues_to_next` / `continues_from_prev` prose blocks across page turns into a single continuous paragraph with inline `[p. N]` / `<pb n="N"/>` folio milestones and FIFO footnote callout queues.
  3. **Same-Page Multi-Paragraph Footnotes & Shared TOC Legends (`compiler.py`, `validators.py`):** Unlabelled `footnote` blocks (`note_label: null`) immediately following an active footnote on the same page merge as `\n\n` continuation paragraphs of that footnote rather than orphaning, and shared legend symbols (`*`) on `toc_entry` lines do not raise false `unmatched_callout` warnings.
- **Why:** Verified across Voltaire (`334` pp., `88` letters) and Tolstoy (`388` pp., `26` chapters, `10` standalone letters, `100/100` footnotes linked), eliminating orphan multi-paragraph apparatus notes and broken cross-page paragraphs across all 5 output formats without a single content-word heuristic.
- **Rejected:** Forcing non-epistolary essays into `LetterUnit`s; leaving cross-page split sentences fragmented into separate `<p>` tags; dropping or orphaning second paragraphs of long footnotes.

---

## D16. Type-Drift & Float-Plate Coalescing, Roman-Folio Frontmatter Guards & Anthropic Content-Filter Retry (2026-11-16)
- **Decision:**
  1. **Cross-Page Coalescing Across `body <-> editorial` Drift & Float Plates (`epistolary/compiler.py`, `renderers/html_utils.py`):** Treat `illustration`, `caption`, and `margin_note` as boundary float plates when finding cross-page prose continuations, and coalesce `continues_to_next` -> `continues_from_prev` across compatible prose types (`body`, `editorial`), preventing split-sentence paragraphs from breaking at page turns or inline plate inserts.
  2. **Generalizable Biographical-Memoir & Frontmatter Segmentation (`epistolary/segmentation.py`):**
     - Guard `_slice_has_true_epistolary_start` on Roman-folio pre-Arabic sections and restrict opener initiation in `_handle_inactive_block` to `sec_kind in {"chapter", "epistolary_part"}` so signed Roman-folio forewords/introductions (`FOREWORD`, `INTRODUCTION`) after TOC always remain `frontmatter`.
     - Only increment `enclosure_depth` on `starts_enclosure` when `len(active_blocks) > 1`, decrement `enclosure_depth` on `ends_enclosure` prior to checking `has_closer`, ignore editorial-introduced `blockquote`s before `has_dateline` for `has_body`, and extend `_editorial_run_precedes_boundary` to `blockquote`/`verse`.
  3. **Individual Online Letters Fallback & Bare Callout Promotion (`render_letters.py`, `metadata.py`, `normalize.py`):** Fall back to `sender_display → recipient_display` when `header_tagged` is absent (eliminating `— → —`), filter `&c. &c.` noise signatures, parse `LETTER I` numerals, and promote optional-space bare `*`/`**` callouts after terminal punctuation (`; *`).
  4. **Anthropic `content filtering policy` -> `RECITATION` Retry (`anthropic.py`, `router.py`, `batch_runner.py`):** Classify Anthropic HTTP `400` / batch item `"content filtering policy"` rejections as `ProviderErrorKind.RECITATION` and pass `initial_error` into `FallbackRouter.execute_page`, bypassing duplicate un-prefixed retries and going straight to `[L01]` scanline-prefixed rescue.
- **Why:** Verified across all `6` canonical editions (`100.0 / 100.0` rubric, `0` validation errors on `validate-edition --all`), recovering `40/40` content-filtered Nietzsche-Wagner pages cleanly on `claude-sonnet-5-5` at batch rates (`$4.2495` total for `342` pages) without violating `epistolary/` AST complexity caps or prose-word rules.
- **Rejected:** Re-trying raw un-prefixed primary calls on content-filtered batch items; adding book-specific `book_id` branches or prose-keyword matchers inside `src/lanterns/`.

---

## D17. Pre-Flight Corpus Hardening for 17th–19th Century Indian Epistolary Series (2026-11-17)

- **Decision:** Harden ingest, segmentation, fallback routing, and operational safety ahead of the 19-volume *Letters Received* / *English Factories* / *Forrest State Papers* / *Select Letters* digitization waves (verified via `./verify` with `61 passed`, `0` architecture/doctor issues, and `7/7` editions valid):
  1. **Archive.org Ingest & OCR Witness Wiring (`cli.py`, `core/config.py`, `source/archive_org.py`):** `lanterns fetch-archive` automatically syncs `source_pdf` and `source_pdf_sha256` to `books/<book_id>/book.toml`, `BookConfig.resolve_source_pdf_path()` falls back to `sources/<archive_id>/<archive_id>.originals.pdf`, `_pick_jp2_zip` supports `_tif.zip` Google scans, `scandata` handles gzip `.zip` XML, `download_archive_source` downloads `meta["pdf"]` when assembling `.originals.pdf` so the Archive.org OCR witness text layer and rotation flags are preserved (`preserved_ocr_witness=True`), `Image.MAX_IMAGE_PIXELS` is raised to `250_000_000` for large foldouts, and `access_leaves()` aligns 0-based `scandata.xml` vs `_0001.jp2` only when `len(xml_nums) == len(leaf_nums)` so missing `leafNum="0"` cards never drop `_0001.jp2`.
  2. **Leading Marginalia Attachment (`epistolary/segmentation.py`):** Update `_StreamState.pop_leading_margin_notes` and its callers in `_handle_active_block` and `_segment_section_blocks` to detach trailing `margin_note` blocks (e.g., `"1617. May 12."`) on page 1, after same-page closers (`signature`), or across page breaks and attach them to the opening of the new `LetterUnit` instead of leaking into the preceding letter's tail.
  3. **Fallback Tiering, Indic Scripts & Operational Guards (`providers/router.py`, `epistolary/metadata.py`, `renderers/catalog_status.py`, `renderers/doctor.py`, `prompts/extract_epistolary_v1.md`):** Escalate `16384 -> 32768 -> 65536` tokens and attempt the same-tier 2-band horizontal split on `primary_provider` **before** `tier2_same_family_alt` in `FallbackRouter`; recognize `Oriya`, `Sinhala`, and `Modi` scripts in `metadata.py`; add explicit 17th-century orthography (`u/v`, `i/j`, `ye`/`yt`/`ff`, `long-s`), apothecary/weight symbols, and Roman-numeral preservation instructions to `extract_epistolary_v1.md`; guard active `run.lock` and non-terminal `batch_jobs.json` runs in `lanterns gc` unless `--force` is passed; and enforce pricing-table coverage across all `config/profiles.json` routes in `lanterns doctor`.
- **Why:** Pre-flight code audit and independent verification exposed missing `book.toml` source wiring on `fetch-archive`, dropped OCR witness layers when fetching JP2 zips, `margin_note` leakage into preceding letters when a `signature` left `active_blocks` open, and `FallbackRouter` downgrading models before attempting `65k` or 2-band primary retries.
- **Rejected:** Re-extracting any of the 7 already-completed editions (none had leading shoulder-note boundaries affected in `ir/blocks.json`); allowing `lanterns gc` to delete active batch renders without `--force`.


---

## D18. Two-Pass Zero-Trust Corpus Hardening, Multiline Tag Balancing, Backmatter Endnotes & Honest Structural Parity (2026-11-18)

- **Decision:** Harden archival conservation, multiline inline rendering, footnote resolution, epistolary framing, and structural grading across all 25 canonical editions (zero VLM spend, `$0.00` recompile):
  1. **Sacred Human Proof Ledger Guards & Anchor Slice Matching (`epistolary/corrections.py`, `cli.py`):** Guard `_restore_human_snapshot_if_present` and `record_page_proof` so empty `accepted_blocks: []` snapshots never wipe non-empty `PageIR.blocks` (restoring Page 13 of `newton-bentley-1756`); forward active-run `pages` and `witness_dir` through `lanterns intake` -> `intake_proposal` -> `resolve_page_ir_line_wraps` so `page_text_sha256` matches compiled `PageIR`s; and match 120-char Proofing Studio `anchor_text` against `blk.plain_text[:len(anchor) + 40]` on `>360`-char paragraphs.
  2. **Multiline Inline Tag Balancing & Escaped-Tag Gate (`core/tags.py`, `renderers/html_utils.py`, `renderers/render_markdown_tei.py`, `validation/compiled_gate.py`):** Split multiline `tagged_text` with `split_tagged_lines_balanced` (closing/reopening active `StyleSpan`s on each line before `tokenize_tagged_text` instead of raw `.split("\n")`), and gate `&lt;/?(?:i|b|sc|sup|sub|unclear)&gt;` in `_LEAKED_PLACEHOLDER_RE`.
  3. **Archive.org `/page/n` 0-Based Leaf URLs, Image-Only Scan Bundling & Standalone Scan Drawer (`source/archive_org.py`, `renderers/proofing_studio.py`, `renderers/render_book_web.py`, `renderers/render_letters.py`):** Use `/page/n<leaf_idx>_w<width>.jpg` for Archive.org BookReader leaf scaling, restrict `proofing/scans/` to image extensions (`.png`, `.jpg`, `.jpeg`, `.webp`), and embed `<dialog id="scan-drawer">` + `../web/reader.js` in standalone `letters/<slug>.html` pages.
  4. **Post-Letter Commentary Framing, Bottom Datelines & Postscript State (`epistolary/segmentation.py`):** Track `in_postscript`, keep bottom-placed datelines after `has_closer=True`, and in `_attach_framing_side` split on `ornamental_break` only when non-heading `editorial` runs appear on both sides and `blocks[i + 1].type != "heading"` so post-letter `OBSERVATIONS.` headings attach exclusively to `prev_lu.following_editorial_block_ids`.
  5. **Backmatter `"Page N."` Endnotes, Early-Modern Superscripts, Header Fallback & Glued-Digit Stripping (`core/tags.py`, `core/unicode_norm.py`, `epistolary/compiler.py`, `epistolary/metadata.py`):** Backfill opening folio `"1"` before `"2"`, route backmatter `Page N.` endnotes via `folio_to_pnum[N]`, split single- and double-spaced two-column footnotes, link volume-wide `*` legends and sub-footnote symbols (`*`, `||`), recognize `margin_note` callouts, merge unlabelled adjacent cross-page continuations, strip redundant `(1)` prefixes, exclude early-modern accounting/abbreviation superscripts (`d<sup>o</sup>`, `537<sup>li</sup>`, `3/.<sup>s</sup>`, `2<sub>2</sub><sup>1</sup>`, `26<sup>en</sup>`, `a<sup>o</sup>`, `Sig<sup>r</sup>`, `Geograph<sup>l</sup>`, `Estab<sup>t</sup>`, `wors<sup>m</sup>`, `I<sup>s</sup>`, multi-word glosses) from callout extraction, bound `is_binder_signature` length to `<= 12` chars (blocking British Library shelfmarks), strip glued footnote digits (`strip_glued_footnote_digits`), and fall back to `parse_header_metadata_lines` (`_COMMA_DATE_RE` / `_PERIOD_DATE_RE`).
  6. **Witness Dehyphenation, Cross-Page Catchwords, TEI `<closer><dateline>` & Honest `scan_check` Scoping (`extraction/line_wraps.py`, `epistolary/compiler.py`, `renderers/render_markdown_tei.py`, `validation/validators.py`):** Ingest `witness_dir/*.txt` into `count_corpus_word_forms`, recover inline soft-wraps (`_resolve_inline_soft_wraps`), prune ambiguous syllable prefixes from `_PRODUCTIVE_COMPOUND_PREFIXES`, deduplicate cross-page catchwords (`dedup_or_join_cross_page_tagged` with inline tag stripping and a `>=4`-char guard that preserves grammatical `if I had | had none`), emit TEI `<closer><dateline>` on bottom datelines and `<pb/>` before `<list>`/`<table>`, and restrict `footnote_parity` suppression strictly to human-protected pages (`human_only=True`).
- **Why:** Whole-corpus audit across the 25 compiled editions and an independent post-hardening zero-trust review (`Findings A-12`–`A-17` in `docs/ADVERSARIAL_REVIEW_FRAMEWORK.md`) uncovered multiline tag-escape leaks (`145` files -> `0`), Page 13 snapshot wipe, Archive.org URL/JSON bundling bugs, `107` misattached Tipu `OBSERVATIONS.`, `624` unlinked `eic-vol-3` backmatter endnotes, and inflated rubric scores under machine `scan_check` confirmations.
- **Rejected:** Leaving machine `scan_check` IDs to mask unresolved `footnote_parity` warnings; stripping grammatical duplicate prose words (`had | had`) without structural catchword guards; re-extracting already-valid pages (`$0.00` API spend achieved).

---

## D19. Zero-Override Corpus Ablation, Evidence-Driven Superscript/Boundary Cleanup & Two-Model Cross-Era Verification (2026-11-18)

- **Decision:** Replace heuristic gaps exposed by an independent two-agent falsification audit and zero-`letter_map.json` ablation across all `25` canonical editions (`8,949` pages, `2,816` letters, `6,193` footnotes) and validate across `5` uncompiled cross-era volumes (`16th–20th` centuries) with independent `anthropic/claude-sonnet-5-5` vs. `gemini/*` extractions:
  1. **Leader-Dot & Digit-Attached Non-Callout Superscripts (`core/tags.py`):** Include `"m"` (`50<sup>m</sup>`) in `_ORDINAL_SUP_SUFFIXES`, allow leader-dot stems (`....d<sup>o</sup>`) and multi-letter attached contractions (`len(low) >= 2`) in `_is_non_callout_superscript` (eliminating `16` false-positive `unmatched_callout` warnings across `tipu-sultan-select-letters-1811` p. 644 and `eic-letters-received-vol-6-1617b` p. 151 while preserving single-letter callout detection when a footnote is missing).
  2. **Margin-Note Callout Parity (`validation/validators.py`):** Extract `_page_margin_labels` and include same-page `margin_note` labels in `footnote_parity` (matching `compiler.py` line `370` and clearing `eic-letters-received-vol-4-1616` p. 211 `13th<sup>*</sup>`, keeping `footnote_parity` McCabe complexity `<= 18`).
  3. **Complete Cross-Page Prose Dehyphenation & Catchwords (`epistolary/compiler.py`, `extraction/line_wraps.py`):** Expand `CONTINUABLE_PROSE_TYPES` with `postscript`, `list_item`, `index_entry`, and `salutation` (eliminating all `6` remaining lowercase-following cross-page broken hyphens across the 25 books), and support leading running quotation marks (`“ `) and space-separated trailing punctuation on cross-page catchwords (`1165;` / `1165 ;`) in `dedup_or_join_cross_page_tagged`.
  4. **Simplified Bottom-Dateline, Post-Closer Postscript & Plate Handling (`epistolary/segmentation.py`):** Collapse `_is_bottom_dateline` into a single boolean expression (reducing `epistolary/` AST branch count from `303` to `301`), treat `illustration`/`caption` as post-letter boundary bridges in `_editorial_run_precedes_boundary` and `is_post_head`, keep single-block post-closer `body`/`verse` postscripts in the active letter, and prevent `postscript` blocks tagged `starts_new_letter` from splitting active letters.
  5. **Header Recipient Precedence & EIC Metadata Cleanup (`epistolary/metadata.py`, `books/eic-letters-received-vol-{1,3,4,6}-*/letter_map.json`):** Prioritize `hdr_recipient` over `address_block` docketing endorsements in `extract_epistolary_metadata` and clean `83` noisy script-generated `sender_display`/`recipient_display` overrides across the EIC volumes.
- **Why:** Zero-`letter_map.json` ablation proved that primary VLM extraction already achieves `99.8%` letter-start recall (`2,811/2,816`) and `0` validation warnings stem from cross-page seam myopia (`16/22` came from `tags.py` superscript contractions, `1/22` from `validators.py` missing `margin_note` labels, and `5/22` are pixel-verified historical printer errata). Meanwhile, `2-model` verification across `Erasmus`, `Goethe–Zelter`, `Faraday`, `Bapu–Mira`, and `Gandhi–Patel` (`$0.3505` experiment spend) confirmed strong cross-family agreement while surfacing exact model-specific edge cases (such as `bapu-mira-letters` p. 26 unnumbered post-signature `B.` block and `faraday-letters` p. 88 `1813` shoulder note labelling).
- **Rejected:** Suppressing `word<sup>alpha</sup>` callouts unconditionally when no same-page footnote matches (which would hide genuinely dropped alphabetic footnotes); adding a separate VLM page-turn seam pass when deterministic `CONTINUABLE_PROSE_TYPES` + `dedup_or_join_cross_page_tagged` resolved all `6` remaining cross-page broken words at `$0.00` spend.

---

## D20. v3 Phase 0 Security, Provenance Split, Archive.org BookReader & Documentation Consolidation (2026-11-20)

- **Decision:** Superseding `D7`, `D8`, and `D10` on specific operational details:
  1. **Strict CSP, Partial `--pages` Conservation & Relay Lease Enforcement:** Ship `<meta http-equiv="Content-Security-Policy">` on Proofing Studio, merge partial `--pages` runs into existing `ir/pages.json` + `ir/blocks.json` without wiping untouched pages, enforce matching `lease_token` on `P1` relay submissions, and prohibit `P1` overwrites of existing `p1_proofed`/`verified` rows in `workers/proofing_relay/worker.js`.
  2. **Model & Provenance Hygiene:** Retire `gemini-4-argon` from all active profiles (`gemini/gemini-4-hydrogen` Batch + symmetric `anthropic/claude-sonnet-5-5` fallback, reserving `[L01]` strictly for Tier-2 `RECITATION`/content-filter rescue), split full-page Wire overrides (`books/<id>/scan_overrides/page_NNNN.json`) from append-only audit logs (`books/<id>/audit_checks.jsonl`), and switch Archive.org scan URLs to BookReader `/page/n{k}_w{width}.jpg` (`0` leaf drift across `38/38` IA books vs. broken IIIF `${leaf_index}`).
  3. **Single-Owner Documentation Consolidation (`ops/doctor.py`):** Consolidate `docs/` to 3 core files (`FOUNDER_INTENT_AND_MANIFESTO.md`, unified `ARCHITECTURE.md`, and cross-book R&D-only `LAB_NOTEBOOK.md` + `docs/reference/{gemini-api,claude-api}/`) and forbid `.agents/rules/*.md` so `AGENTS.md` is the sole normative constitution.
- **Why:** Pre-v3 adversarial audit and two-session Gemini 4 Carbon falsification (`$1.2392` lab spend) exposed silent partial-run wipes, IIIF leaf drift on `34/38` IA volumes, mixed `scan_checks/` schemas, and `52%` documentation duplication.
- **Rejected:** DualWitness `3.8-flash + haiku-5-5` (`E3` falsified: `39.24%` block disagreement and correlated paragraph-collapse errors); padding static prompts `> 4,096` tokens (`E4a` falsified); global `2,500` visual-token cap on Sonnet (`E4b` falsified: corrupted `Evêque -> Évêque`).

---

## D21. v3 Phase 1 `<fnref>` vs `<sup>` Wire Separation, Conserved `StructuralUnit` AST & 3-Tier Structure Pass (2026-11-20)

- **Decision:** Superseding `D2` and `D6`:
  1. **Wire `<fnref>` vs `<sup>` + `facsimile_plate`:** Add `<fnref>` for footnote/endnote callouts and `facsimile_plate` for photographed manuscript leaves on `PageExtractWire`; delete `_ABBREV_SUP_PAIRS` and `_ORDINAL_SUP_SUFFIXES` from `core/tags.py` (which mutilated `Robᵗ -> Rob`), retaining a deterministic attested-page-footnote `<sup>` fallback in `epistolary/compiler.py` for legacy runs.
  2. **Dual Conserved `StructuralUnit` + `ChildSpan` AST & `BoundaryAnchor` Rebaser:** Extend `CollectionAST` with `BookSection.units` (`letter`, `letter_excerpt`, `narrative`, `editorial_bridge`, `document`, `apparatus`), `ChildSpan` (`enclosure`, `postscript`, `quoted_verse`, `attachment`, `endorsement`), typed `CorrespondentRef` (`person` | `org`), `language`/`text_direction`/`series_id`/`volume_number`, and `rebase_boundary_anchor` (`(page_number, block_id, bbox_y0, anchor_text_prefix)` surviving single-page re-extractions and block splits/merges). Enforce 100% block conservation across both `sec.items` and `sec.units` (`39/39` Wave-1 books conserved at `$0.00`). Only standalone `unit.kind == "letter"` projects into `ast.letters`, keeping inline *Life & Letters* `letter_excerpt` quotes in-place inside `sec.units`.
  3. **Three-Tier Whole-Book Structure Pass (`extraction/structure_pass.py`):** Implement `lanterns structure` executing Pass 2A (`gemini-3.8-flash` `SectionPlan`), Pass 2B (parallel `60`-page sub-batched `gemini-3.8-flash` compact 10-tuples preserving quoted/`:`-preceded body blocks, Flex -> Standard timeout fallback), and Pass 2C (`gemini-decision-1` `v1beta` `criteria` dict over 450-DPI cropped boundary strips, escalating `< 0.85` confidence to `gemini-4-hydrogen`), keeping `epistolary/` 100% VLM-free (`epistolary: 158 <= 160` branches).
- **Why:** Verified live across `4` adversarial gate volumes (`1,704` pages: `toru-dutt`, `fifty-famous`, `bapu-mira`, `tipu-sultan`) with `0` coverage blockers, `max_call_output_tokens <= 6,440 < 65,536` on 670p `tipu-sultan`, autonomous separation of Mira's Orissa report (`document` `unit-0382`), Socrates's biography (`editorial_bridge` `unit-0007`), and `toru-dutt` p. 348 bereavement quotes (`letter_excerpt`).
- **Rejected:** Monolithic whole-book JSON output (overflows `65,536` output tokens on `400+` letter books); `110`-page unanchored sliding windows; promoting short `letter_excerpt` quotes into standalone `LetterUnit`s.

---

## D22. v3 Phase 2 Standards-Valid TEI P5, EPUB 3.3, DPUB-ARIA, WCAG & `compiled_gate` Enforcement (2026-11-20)

- **Decision:** Overhaul `src/lanterns/renderers/` (`199 <= 230` branches, `McCabe <= 18`) and `src/lanterns/validation/compiled_gate.py`:
  1. **TEI P5 (`tei_all.rng`) + CMIF `<correspDesc>` (`render_markdown_tei.py`):** Enforce strict `<div>` tessellation across `sec.units`, unified `<opener>` and `<closer>` (including post-body `<dateline>` and `<address><addrLine>`), multi-paragraph/signed `<postscript>`, per-line `<lg><l>` (zero `<lb/>` inside `<l>`), `<floatingText type="enclosure">` for `ChildSpan`, multi-paragraph `<note><p>...</p></note>`, dynamic `xml:lang`, and CMIF `<correspDesc>` (`<persName>`/`<orgName>`, `<placeName>`, validated W3C `@when`, zero literal `"Unknown"`).
  2. **EPUB 3.3, DPUB-ARIA 1.1, WCAG & `NAV-011` (`html_utils.py`, `render_epub.py`, `render_book_web.py`, `render_letters.py`):** Emit intermediate float-page `[[FOLIO:...]]` markers in `coalesce_continued_blocks` plus page-turn anchors inside multi-page `<li>` and `<tr>` cells and extract `nav.xhtml` `page-list` in exact DOM order (eliminating `NAV-011` inversions); preserve mid-table `table_role="header"` subheaders inside `<tbody>`; emit `<h2>` apparatus headings, clamped `<h1> -> <h2> -> <h3>` hierarchy, multi-paragraph footnotes, and per-citation `role="doc-backlink"` links (`↩¹`, `↩²`) without invalid `<li role="doc-footnote">`; ship dark-mode-safe `EDITORIAL_EPUB_CSS` (zero hardcoded `#faf7f2`), OPF `schema:accessibility*` + `belongs-to-collection` + RTL `dir="rtl"`/`page-progression-direction="rtl"`, diplomatic roman `.block-verse`/`.block-salutation`/`.block-signature` CSS, and full `sec.units` Web search indexing.
  3. **Automated `compiled_gate.py` Enforcement:** Gate v3 editions (`renderer_version == "3.0.0"`) on deterministic TEI tessellation/`divTop`/`divBottom`, EPUB `NAV-011`/OPF a11y/dark-theme CSS, and HTML WCAG/ARIA rules, plus subprocess `xmllint --relaxng tei_all.rng` and `EPUBCheck v5.1.0` via `--external-tools`.
- **Why:** Verified with **`0` errors and `0` warnings** across all `5` compiled flagship volumes (`toru-dutt-life-letters-1921`, `newton-bentley-1756`, `tipu-sultan-select-letters-1811`, `bapu-mira-letters`, `mill-letters-vol1-1910` — `1,900` pages, `1,402` units, `1,070` letters, `1,639` footnotes) under official `tei_all.rng` and `EPUBCheck v5.1.0`.
- **Rejected:** Regex scraping of `#page-N` IDs inside `renderers/`; hoisting mid-table subheaders into `<thead>`; shipping hardcoded day-theme `#faf7f2` backgrounds inside EPUB `OEBPS/styles.css`.





---

## D23. Hugo Website Content Renderer (`render_hugo.py`, `lanterns render-hugo`) (2026-11-21)

- **Decision:** Add an offline, `$0` renderer that projects a compiled `collection_ast.json` into Hugo content for the new Paper Lanterns website (`library/<collection>/<book_id>/hugo/`): one book `_index.md` and one `<letter.slug>.md` per standalone letter, each with JSON front matter and an empty body, plus `manifest.json` (page list and EPUB/Markdown/TEI download files with byte sizes and SHA-256) for the site's thin sync script.
  1. **Runs, never HTML:** text travels as lines of `{t, c, tag, fn}` style runs built from `tokenize_tagged_text`; the Hugo templates escape every run, so the site needs no `unsafe` Markdown and inserts no raw HTML. Every block keeps `page`, `leaf` (`page_number - 1`, the BookReader `/page/n{leaf}` index of D20) and `bbox` so the letter page can light a block on its scan.
  2. **Attested callouts only:** a `<fnref>` or legacy `<sup>` links to a note only when that block is listed in the note's `referenced_in_block_ids`; anything else stays an unlinked superscript (nothing dropped, nothing guessed).
  3. **Life periods are book state with a citation:** optional `[[life_periods]]` tables in `books/<id>/book.toml` (`label`, ISO `start` inclusive, `end` exclusive, `source`) group letters on the website; each must cite where the dates come from (for Dostoevsky, the book's own Chronological Table, pp. xi-xvi). Malformed, overlapping or unsourced periods and non-ISO letter dates stop the run.
  4. **Separate command:** `lanterns render-hugo <book_id>` reads the compiled library edition; `compile` is unchanged, so existing editions need no recompile.
- **Why:** The website (Hugo, in its own repository) must hold design only and take every word and number from pipeline output, mirroring Akshara's render-then-sync split.
- **Rejected:** Pre-rendering letter HTML into the Markdown body (would need Hugo `unsafe = true` and raw-HTML insertion on the site); copying the EPUB/Markdown/TEI files into `hugo/` (duplicates tracked bytes; the manifest points at them instead); deriving life periods inside the renderer from prose (violates the Conveyor-Belt Law).

---

## D24. Public Repository: MIT Code, CC BY 4.0 Content & gitleaks Secret Gate (2026-11-21)

- **Decision:** The repository will be public.
  1. **Licences:** code MIT (`LICENSE`, matching `pyproject.toml`); transcriptions, `library/` editions and data CC BY 4.0 (`LICENSE-CONTENT` with the official legal code and a credit line), in the owner's words "MIT for code, CC BY 4 for letters" (CC0 was considered and rejected the same day).
  2. **Secrets:** keys only in `.env` (ignored together with every `.env.*` except the empty-valued `.env.example`) or a host secret store. gitleaks `8.30.1` (`.gitleaks-version`) runs as a pre-commit hook on staged changes (`.githooks/pre-commit`, enabled with `git config core.hooksPath .githooks`), over the full history as step 1 of `./verify`, and in CI on every push (`.github/workflows/secrets.yml`, checksum-verified binary). Response steps live in `.github/SECURITY.md` (kept out of the root to respect the four-file Markdown allowlist enforced by `lanterns doctor`).
  3. **History:** scanned in full before publishing (`19` commits, `~958 MB`, `0` findings); no rewrite.
- **Why:** The owner's first concern about going public is leaked API keys; licences make the corpus freely reusable.
- **Rejected:** `gitleaks dir` over the working tree (would read the real local `.env`); rewriting history (nothing found); running the full `./verify` in CI for now (needs local run data and tools).

---

## D25. Website Letter Identity, Display Text & `edition.toml` Overlay (2026-11-21)

- **Decision:** Extends D23.
  1. **Numbered pages & stable ids:** `render-hugo` writes each letter as `<sequence_index>.md`, so the website address is `/collections/<book_id>/<n>/` (frozen once published; the site keeps a ledger). Each page carries `stable_id` (the letter's first printed block id, e.g. `p0079-b0002`), `anchor_text` and `pipeline_slug`, so a future re-split that renumbers letters can be mapped to redirects.
  2. **Display text without invention (`core/display_text.py`):** `heading` is the printed letter heading (callouts stripped); `title` is the letter's own opening words cut at a sentence end, else a clause break, within ~90 characters (a full stop after a word of under three letters, such as `Mme.` or an initial, never ends the sentence); `description` is the opening clipped to ~155 characters; `page_title` is "Sender to recipient, date" with graceful fallbacks.
  3. **`books/<id>/edition.toml` (`core/edition_overlay.py`):** cited editorial data for the website: `[[life_periods]]` (moved from book.toml), `[[correspondents]]` full forms of printed names, `[default_sender]` (applied only inside the `epistolary_part` section where no writer is printed), and `[edition]` translators and publisher. Only forms the book itself gives are used.
- **Why:** The website needs short addresses that never break, search-friendly titles, and structured data, while the page shows only printed text.
- **Bug fixed:** D23 stored `[[life_periods]]` in `book.toml`, but `BookConfig.save()` (run by `compile --set-active` and `fetch-archive`) rewrites that file from its own fields and would have dropped them silently; `tests/test_display_text_and_overlay.py::test_overlay_survives_book_config_save` guards the move.
- **Rejected:** Slug addresses (`letter-0020-f-dostoevsky`) that change when sender metadata improves; extending `BookConfig` with presentation-only fields.

---

## D26. Phase A Structural Fidelity, Standard Ebooks EPUB 3.3 Craft, Guard Integrity & Relay Hardening (2026-11-22)

- **Decision:** Superseding `D22`'s shared `renderers <= 230` branch sum and eliminating all identified `$0` offline compiler, validator, renderer, and proofing-relay defects across the 44-book corpus:
  1. **Honest AST Guard Budgets (`validation/architecture_guard.py`):** Ban value-yielding `(cond and val) or fallback` `BoolOp` evasions (`ternary_boolop_evasion`), retain strict `McCabe <= 18` per function, enforce per-module branch caps (`epistolary <= 95`, `renderers <= 110` with `html_utils.py <= 145` & `render_markdown_tei.py <= 115`, `ops <= 65`), cap `renderers/` at `<= 12` modules, and keep subsystem caps `epistolary <= 230` and `ops <= 100` while decoupling `renderers/` from an artificial cross-format sum.
  2. **Sacred Overlay, Coalescing & Generalizable Compilation (`core/`, `extraction/`, `epistolary/`, `validation/`):** Strip `/home/...` local paths from `core/env.py`, tracked `book.toml`, docs, and `edition_manifest.json`; enforce calendar-valid `is_valid_calendar_date_iso` (`core/display_text.py`); make `protected_pages` strictly immutable across normalization/wrap/symbol passes; handle sparse & mixed-axis transposed bboxes, monotonic folio outlier anchors, column-internal divider folding, Romance/English ordinal `<sup>` protection, torn run-in salutation healing, transitive sub-footnote closures, and multi-cell `<fnref>` resolution without `book_id` branching.
  3. **Standard Ebooks Tier EPUB 3.3, Zero Inline Style, CC BY 4.0 & TEI/Hugo Parity (`renderers/`):** Enforce `style-src 'self'` (zero `style="..."` attrs); align EPUB and TEI rights under `CC BY 4.0` (eliminating `CC0 1.0`); generate `1400×2100` serif `OEBPS/cover.png` (`epub_cover.py`), `cover.xhtml`, `titlepage.xhtml`, `colophon.xhtml`, `<nav epub:type="landmarks">`, nested TOC letters, rich OPF metadata, and TTS-safe empty `epub:type="pagebreak"` spans split outside `<td>`; emit TEI `<front>`/`<body>`/`<back>`, `<encodingDesc>`, table `@cols`/`@rows`/`@role="label"`, stanza `<lg>`, and `<floatingText>` enclosure metadata; coalesce Hugo letter paragraphs and preserve framing editorial, enclosures, cells, heading levels, and FIFO callouts.
  4. **Relay & Studio Integrity (`workers/proofing_relay/worker.js`, `renderers/proofing_studio.py`):** Add `GET /api/page`, cursor pagination on `GET /api/export`, Bearer-gated `GET /api/flags`, DB-backed case-insensitive `P1 != P2`, verified-page lock against non-maintainer P1 overwrites, dwell/lease checks before quota increments, optimistic D1 versioning (`changes === 1`), live P1 hydration, dirty-state `beforeunload` guard, and Safe-DOM `split_block`/`merge_with_next`/`drop_residue` UI controls.
- **Why:** De-obfuscating all `75` boolean-short-circuit evasions proved that artificial cross-format branch caps penalized clean helpers; tightening structural fidelity across all formats at `$0.00` spend brings all 44 existing volumes cleanly up to archival publication craft before Wave-2 VLM work.
- **Rejected:** Packing multiple branches into nested `BoolOp` ternary chains to game `architecture_guard.py`; shipping `CC0 1.0` strings in EPUB/TEI after `D24` adopted `CC BY 4.0`; weak fallback defaults masking unverified P1 states in the Cloudflare Worker.

---

## D27. Phase B Pre-Wave-2 Hardening: Optical Ingest, Lossless Providers, Crash-Safe Batch & Pass-2/Hotspot Precision (2026-11-22)

- **Decision:** Harden the entire pre-Wave-2 extraction, structure, verification, and compilation pipeline at `$0.00` API spend without adding schema churn or `epistolary/`/`renderers/` branch bloat (`epistolary = 214/230`, `McCabe <= 18`):
  1. **Optical Ingest, `.originals.pdf`, Upright Foldouts & 2-Page Spreads (`source/archive_org.py`, `extraction/pdf_ingest.py`, `extraction/pipeline.py`):** Close all 4 JBIG2 bypasses (pipeline filter arrays, `/SMask` + `/Mask` xrefs, multi-layer underlying images, `< 45%` strip/tiled scan union coverage); build clean `.originals.pdf` pages from `_jp2.zip`/`_tif.zip` (`keep_proportion=True`, zero leftover derivative JBIG2/MRC xrefs, zero double-rotation on rotated MediaBoxes, sorted `TextWriter` Unicode OCR witness, `Color Card`/`Calibration Card`/`Delete` exclusion, 3–6 digit numerical leaf sort, honest `preserved_ocr_witness`); protect sparse `FINIS`/half-title pages via `32×32` fine peak-ink tile check; preserve the 1:1 BookReader invariant (`PageIR.page_number == PDF leaf`) by auto-uprighting rotated leaves with inverse bbox projection and splitting 2-page landscape spreads across detected central gutters (`14-15` dual folios).
  2. **Lossless Multimodal Encoding, 2-Band Whitespace Seams & Per-Page Batch Resume (`providers/`, `extraction/batch_runner.py`):** Encode Anthropic images as lossless WebP (`1.000x` pixel fidelity, falling back to `quality=95` only above the `10 MB` base64 cap), pool clients by timeout, and enable 5-min ephemeral `cache_control` on async Anthropic batches by default via `enable_context_cache` (with explicit `enable_batch_context_cache=False` opt-out, after audit of 10,275 historical Sonnet 5.5 batch rows proved a 91.0% cache hit rate); strip `[L01]` markers before `merge_two_band_wires()` seam deduplication and cut 2-band splits along inter-line whitespace valleys; preserve `service_tier="flex"` on Gemini retries, short-circuit `AUTH`, detect degenerate `MAX_TOKENS` repetition loops, and retry synchronous primary on expired/failed async batch items; checkpoint HTTP 413 sub-chunks immediately, match `--resume` per-page, pre-resolve `$0` `scan_overrides`, and align explicit Gemini cache TTL (`8100s`) with batch job lifetimes.
  3. **Single-Source Table Wire, Pass 2A/2B/2C, Dual-Stream Footnote Reconciliation & Sacred Hotspot Verifier (`prompts/`, `extraction/normalize.py`, `extraction/structure_pass.py`, `extraction/hotspot_verifier.py`, `epistolary/`):** Stop duplicating `table_row.cells` into pipe-joined `text` (`~50%` table token reduction); attach header/opener `[fn ...]` glosses to Pass-2 skeletons without adding footnotes to unit spans; forbid sub-batch splits inside enclosures while propagating prior-section year hints and removing `prefixItems` tuples from `_PASS2B_OBJECT_SCHEMA`; stitch 2-page seam strips and multi-block opener enclosures in Pass 2C; enforce `<fnref>`, line-break preservation, non-increasing `<unclear>` counts, `proof_ledger` sacred-page skips, Unicode/short-digit/`rn↔m` triggers, and full `CostLedger` tracking in `hotspot_verifier.py`; reconcile bottom-zone footnote continuations and unruled multi-page dual-stream footnote spills (`reconcile_dual_stream_footnotes`), and coalesce cross-page `postscript`s, dash-clause run-in salutations, cross-section severed `letter_header`s, illustrated headnotes, `M. de ...` initials vs Roman numerals, and bracketed multi-page folio outliers (`0` phantom letters across all `44` compiled library volumes).
- **Why:** Eliminates silent data/geometry corruption, double-billing on batch crashes, lossy glyph compression, and structural truncation across all pre-Wave-2 surfaces using strictly generalizable geometry and type invariants.
- **Rejected:** Emitting `2` `PageIR` items per 2-page spread leaf (breaks BookReader `/page/n{leaf}` & `proof_ledger` leaf indexing); keeping lossy `quality=94` WebP on Claude scans; adding presentation `<del>`/`<u>` inline tags or book-specific heuristics.

---

## D28. Tightened `letter_header` Correspondent Fallback Under Pass-2 Plans (2026-11-24)

- **Decision:** Keep `extract_epistolary_metadata(..., trust_header_correspondents=False)` for prose/heading/salutation blocks, while permitting `structure_compile.py` to backfill ONLY empty `senders` or `recipients` strictly from `letter_header` blocks via structurally filtered `parse_header_metadata_lines` (`is_valid_header_person_fragment`: rejecting prose clauses, `s_to_r` lowercase-ending fragments like `"Overland route"`, and over-long ALL-CAPS titles) alongside unambiguous `parse_explicit_date_iso` (`core/display_text.py`) when Pass 2B/2C omits `date_iso`.
- **Why:** Pass 2B/2C frequently omits printed `letter_header` addressees (`Sir Henry Middleton to Lawrence Femell.`) and explicit Gregorian dates (`13th of May, 1611.`) across existing compiled volumes (`A3-15`, `A3-16`), while unvalidated `s_to_r` matching over non-header headings caused false positives (`"THE ARYANS COME"`, `"Overland route"`).
- **Rejected:** Blindly setting `trust_header_correspondents=True` (leaks prose heading subtitles) or inferring correspondents from salutation/body prose.

---

## D29. Pre-Publication Editorial Context in `edition.toml` (`[about]`, `[[people]]`, `[[links]]`) & No IA Iframes (2026-11-27)

- **Decision:** Extends `D25` by making `books/<book_id>/edition.toml` the canonical Plane-2 home for pre-publication editorial context:
  1. `[about]` (`paragraphs`: concise archival introduction to the book / letter collection and its editorial history),
  2. `[[people]]` (`name`, optional `dates`, `bio`, optional HTTPS `wikipedia`/`wikisource` URLs covering correspondents and editors), and
  3. `[[links]]` (external HTTPS reference links),
  validated strictly in `core/edition_overlay.py` and projected into `hugo/_index.md` by `renderers/render_hugo.py`.
- **No Internet Archive `<iframe>` Embeds:** We explicitly reject embedding `archive.org` BookReader `<iframe>` players on edition pages. The website already serves direct BookReader page scans beside each letter (`scan-img.html`) with click-to-highlight SVG bounding boxes plus `"Open the full scan"` and title/frontispiece links, matching sister project Akshara v2's strict CSP (`default-src 'none'`, zero `frame-src`, zero third-party JS/cookies).
- **Rejected:** Storing book/people essays only in a separate site repository JSON (`book-notes.json`) disconnected from Plane-2 book state, or relaxing CSP `frame-src` for external BookReader iframes.

---

## D30. *Life and Letters* Coalescing, Post-Compile Unit Validators & Companion-Edition Copyright Isolation (2026-11-27)

- **Decision:** Close three structural blind spots across *Life and Letters* biographies and editorial-headnote anthologies (`epistolary` branches unchanged at `227/230`, `McCabe <= 18`):
  1. **Severed Bridge Headers & Mislabelled Complete Letters (`extraction/structure_pass.py`):** Extend `coalesce_phantom_plan_units` to (a) rescue complete signed letters mislabelled `editorial_bridge` (`['letter_header', 'body', 'signature'|'valediction']` with zero `editorial`), (b) split leading commentary/breaks ahead of a `letter_header` in `editorial_bridge` and reunite `[letter_header + headnote]` into the following `letter` unit when not closed by `ornamental_break` and when the follower does not open with its own numbered `letter_header` (protecting `12/12` calendared EIC `[Missing]`/`(Duplicate)` stubs), and (c) promote `letter_excerpt` units carrying both a structural opener (`starts_new_letter` / `letter_header` / `salutation`) and a signed closer (`signature` / `valediction`) with no internal `heading`.
  2. **Pass 2C Biographical Candidates & Post-Compile Unit Detectors (`extraction/structure_pass.py`, `validation/validators.py`, `validation/rubric.py`):** Queue mid-unit `salutation`/`dateline`/signed-`blockquote` starts inside `narrative`/`editorial_bridge` and chapter/multi-page `editorial` exits inside `letter_excerpt` for Pass 2C visual adjudication (`_apply_boundary_verdict` splitting mid-unit `narrative_or_document` tails), and add four `$0` post-compile unit detectors (`severed_letter_header_in_bridge`, `complete_letter_in_editorial_bridge`, `unpromoted_signed_letter_excerpt`, `runaway_letter_excerpt_span`) with rubric deductions so `sec.units` defects never pass silently.
  3. **Companion-Volume Isolation for Post-PD Editorial Apparatus:** Where an expanded modern edition (such as the 1962 Sadharan Brahmo Samaj 3rd ed. of Collet's *Raja Rammohun Roy*, edited by D. K. Biswas, d. 2003) mixes public-domain 19th-century appendices with still-copyrighted editorial notes and overlaps an existing public-domain biography (`rammohun-roy-life-letters-1914`), publish the newly added public-domain primary letters and memorials as a zero-overlap companion volume (`rammohun-roy-letters-and-petitions`) with modern `— Editors` notes excluded, preserving 100% diplomatic integrity on both editions without `CC BY 4.0` copyright contamination or duplicate `/people/` counts.
- **Rejected:** Naive merging of all `editorial_bridge` headers (corrupts `12` EIC calendared stubs); promoting `postscript`-only `letter_excerpt` tails without `signature`/`valediction` (falsely promotes partial excerpts); `$0` non-visual splitting of `letter_excerpt` on single `editorial` tags (tears mislabelled cross-page letter continuations); publishing a bowdlerized whole-book 1962 biography with holes excised per chapter.

---

## D31. Three-Layer Cross-Page Paragraph Seam Remediation & `correction-v2` Continuation Overrides (2026-11-29)

- **Decision:** Close single-page Batch extraction's cross-page paragraph-merge blind spot (`566 / 1,172` = `48.3%` confirmed false merges across `65 / 74` shelf editions) across three upstream layers while keeping `epistolary` branches unchanged (`230 / 230`, `McCabe <= 18`):
  1. **Layer A — Upstream Pass-1 Geometric Contract (`prompts/extract_epistolary_v1.md`, `schemas/page_extract_wire.schema.json`):** Require Pass-1 to compare line 1's left ink edge against line 2's left ink edge on the first prose block of every page (`alignment: "indented"`, `continues_from_prev: false` when indented) and forbid `continues_to_next: true` when a bottom paragraph's final line ends short of the right margin (`5/6` historical false merges eliminated upstream, `6/6` flush continuations preserved at `$0` extra token cost).
  2. **Layer B — Two-Stage Rail-Aligned Seam Verification in `lanterns structure` (`extraction/page_seam_verifier.py`, `extraction/structure_pass.py`, `extraction/pipeline.py`):** During `run_structure_pass`, crop width-normalized (`960px`), running-header-free and footnote-free two-page seam strips across terminal-punctuation prose joins (`0 < gap <= 4`, supporting Loeb recto slices), evaluate Stage 1 with `gemini-3.8-flash` (`100.0%` recall on `60`-pair 3-collection benchmark) and confirm `new_paragraph` hits with Stage 2 `gemini-4-hydrogen` (`96.7%` F1), writing `<run_dir>/ir/seam_breaks_auto.json` applied in `resolve_compile_pages` prior to Plane-2 corrections and sacred human `proof_ledger` snapshots.
  3. **Layer C — First-Class Continuation Overrides (`schemas/correction_v2.schema.json`, `extraction/proof_overlay.py`):** Add `op: "set_continuation"` (`replacement_continues_from_prev`, `replacement_continues_to_next`) and preserve explicit continuation booleans on `split_block` parts so non-indented cross-page breaks never require whole-page `scan_overrides`.
- **Rejected:** Flipping `_is_bridgeable_pair` from `OR` to `AND` in `line_wraps.py` (falsely splits `257` genuine `FLUSH_CONTINUATION` paragraphs while missing `71` `both_true` false merges); raw grayscale pixel-indent thresholds (`31.2%` recall due to gutter shadows, bleed-through, and pencil marginalia); `gemini-decision-1` on typographic paragraph indents (`83.3%` false-positive rate on flush continuations); unaligned full-page seam strips (`26.7%` false positives from recto/verso margin shifts and running headers).

---

## D32. Wave-2 Pipeline Hardening, Structural Script-Anomaly Rescue & Negative-Example Prompt Priming Falsification (2026-11-30)

- **Decision:** Land six deterministic/structural upstream safeguards after Wave 2 while preserving `epistolary` (`229/230` branches, `McCabe <= 18`) and keeping `prompts/extract_epistolary_v1.md` free of negative glyph examples:
  1. **Proportional Coordinate Normalization (`providers/base.py`, `providers/anthropic.py`, `extraction/normalize.py`):** Rescale overflowing bbox axes (`coord > 1000`) proportionally onto `[0, 1000]` before per-coordinate clamping so tall-page/wide-page provider overflow does not crush bottom/edge blocks into `degenerate_bbox`.
  2. **Long-`ſ` Exclusion, Shared Compound Footnotes & Backmatter Endnote Targets (`core/tags.py`, `extraction/normalize.py`, `epistolary/compiler.py`, `validation/validators.py`):** Map `U+017F` (`ſ` -> `s`) inside `_detect_diacritic_drift` rather than penalizing historical print as diacritic drift; strip leading `<fnref>` echoes on `footnote` blocks into `note_label`; resolve comma, space-consolidated, and bounded numeric range `note_label` values (`split_note_label_markers`) plus `<label>. (...; p. <folio>) <text>` and `<folio>. <label>. <text>` backmatter endnote rows (`resolve_endnote_row_target`) uniformly across normalization, AST linking, and `footnote_parity`.
  3. **`editorial -> body` Isolation & Page-Top Headpiece Snapping (`extraction/line_wraps.py`, `extraction/structure_pass.py`):** Prevent `editorial` block styling from harmonizing across `continues_to_next` onto continuing `body`/`blockquote` prose, and align section starts onto preceding page-top (`above == []`) `illustration`/`ornamental_break` chapter headpieces without moving mid-page tailpieces.
  4. **Structural Single-Page Script/Token Anomaly Rescue (`providers/base.py`, `providers/router.py`, `extraction/batch_runner.py`):** Detect extended-Latin character bursts (`U+0175`, etc.) and pathological standalone/boundary `ſ` cluster corruptions via `detect_page_wire_corruption` (zero false positives across `27,909` audited pages) and automatically trigger `[L01]` scanline / Tier-2 / cross-family (`Gemini <-> Anthropic`) rescue, falling back with `"script_anomaly_unrescued"` if exhausted.
  5. **Bounded Pass-2B Enclosure Subbatch State Reset (`extraction/structure_pass.py`):** Reset leaked `in_enclosure` state in `_split_section_subbatches` (`_enter_subbatch_block`) on top-level `letter_header` (`starts_new_letter`) boundaries or `> 12`-page unclosed spans after `4 / 4` independent Sonnet-batch collections emitted `starts_enclosure > ends_enclosure`, preventing 200+ page Pass-2B timeouts while still keeping genuine bounded enclosures intact.
  6. **Honoring `"human_mapped"` Boundary Confidence on Oversized Letter Spans (`validation/validators.py`):** Include `"human_mapped"` alongside `"adjudicated"` (`_ADJUDICATED_BOUNDARY_CONFIDENCES`) when downgrading `oversized_letter_unit` to `"info"` (while keeping `multiple_signatures_without_enclosure` active unless `enclosure_spans` or Pass-2C `"adjudicated"` applies), so `structure_overrides.json` `force_unit_starts` anchors on genuine `> 25`-page letters are respected consistently across compilation and validation.
- **Rejected (Falsified):** Adding negative glyph warnings (`ŵ`, `ſst`, `⅜`) to `prompts/extract_epistolary_v1.md` during bounded `--kind experiment` A/B runs (`$0.43615` total across 3 collections) — mentioning forbidden glyphs primed `gemini-4-hydrogen` into emitting `22x ŵ` on Constable p. 11 and coincided with `15 maunds ⅜` regressing to `¾` on `eic-letters-received-vol-1-1602-1613` p. 79; held out coupled §3 editorial-bridge prompt wording pending an isolated 3-collection canary.




---

## D33. Gold-Standard Accuracy Measurement Against Hand-Checked Transcriptions (2026-12-01)

- **Decision:** Measure extraction accuracy directly, character by character, against gold transcriptions stored beside the exam scans (`benchmarks/epistolary_exam/gold/<page_id>.json`), scored by the pure, offline `validation/gold_standard.py` (`lanterns gold-score`, `lanterns gold-draft`). Metrics: CER/WER over reading text (furniture excluded; only NFC, whitespace runs, and the period printer's thin space before `; : ! ?` normalized, since that space is typesetting rather than text; text inside `<sc>` is compared upper-cased because which letters are full vs small capitals is recorded inconsistently), diplomatic-character recall (non-ASCII letters and marks surviving in aligned text), block-type accuracy with confusions, letter-start, `<fnref>` and continuation agreement, micro-averaged per tuning/held-out split. Every gold file carries `verification.status` (`draft` → `model_checked` → `human_verified`); results are flagged `provisional` until all scored gold is `human_verified`. Seeded with the 12 exam pages, drafted from `_exam_live_v1` Gemini outputs and visually checked against the scans.
- **Why:** The 100-point rubric and the exam's `must_preserve_verbatim` spot checks only see what automated checks can detect; a plausible wrong word, a modernized spelling outside the spot list, or a dropped clause scores 100. The 2026-11-29 bake-off's "gold CER" was built by picking the best model output per page plus patches (23 of 32 pages from `gemini-4-carbon`), which biases scores toward the base model and was never stored as a reusable artifact.
- **Rejected:** Treating the rubric as accuracy; gold assembled silently from model outputs; a `rapidfuzz`/`Levenshtein` dependency (stdlib `difflib` anchoring plus exact dynamic programming inside mismatched regions is exact on realistic pages and needs no new package); a separate `benchmarks/gold/` tree (gold belongs with the exam pages, splits and scans it describes).

---

## D34. Gold Set Grown to 39 Pages, Gold-Only Pages and Typesetting-Neutral Scoring (2026-12-01)

- **Decision:** Grow the D33 gold set from 12 to 39 pages by adding the 27 non-overlapping pages of the 2026-11-29 bake-off panel as `gold_pages` in `benchmarks/epistolary_exam/manifest.json`. These are scored only against gold; they have no structural expectation file, so `lanterns benchmark` is unchanged. Their scans are stored as grayscale PNGs at most 2400 px tall. The scorer now checks each scan against its manifest `page_sha256`, because gold text is only meaningful for the exact scan it was checked against. Drafts came from `gemini-4-hydrogen` (25 pages), `gemini-4-carbon` and `claude-opus-5-5`; reviewers checked them against the scans with a per-page list of every span where five other models disagreed. Scoring now ignores recording conventions that are typesetting rather than text, applying the same rule to gold and prediction alike. These are: spaces before `, ; : ! ? ।`; spaces just inside curly quotes; letter case inside `<sc>`; a footnote repeating its own marker (which lives in `note_label`); bracketed callout labels (`(1)` = `1`); and dot leaders inside `table_row` blocks. Prose ellipses still count.
- **Why:** Twelve pages could not separate the top models. Each normalization came from a convention the independent page reviewers recorded differently. Symmetric normalization can only make the scorer less sensitive; it never invents an error, whereas leaving these in let gold-file conventions decide model rankings. Checking against the scans also overturned several readings that the bake-off had adjudicated as "scan truth": the 1848 Hooker footnote really prints `speeies`/`eependant`/`Scville` (a c/e type mix-up that the Claude models transcribed faithfully and Gemini Flash silently corrected), Colville prints `lieutenantis`, and the Aurangzeb page prints `Bahádūr`/`Firūz`.
- **Rejected:** Adding the 27 pages to the structural exam (every case would need a hand-written expectation file and predictions from every run); committing the 350-dpi colour originals (up to 14 MB each); a single canonical encoding for the multi-barred `f` on the Euler page (one page; recorded as an open question in its gold notes).

---

## D35. Local Gold Review Page and Checked Review Intake (2026-12-01)

- **Decision:** Human verification of gold pages uses `lanterns gold-review` to build a static local page (`renderers/gold_review.py`), optionally served at `127.0.0.1` with the standard library's HTTP server. It shows each scan with zoom beside the gold text rendered as printed, with editable text, labels, footnote markers, letter starts and continuation flags, block insert/delete/reorder, the AI checker's notes, and a special-character highlight. Progress is kept in the browser's local storage, keyed to each gold file's sha256 so stale work is discarded. The reviewer downloads one `gold-review-v1` file, and `lanterns gold-intake` applies it all-or-nothing: every page must validate, be NFC-normalized and still match the sha256 it was reviewed against. Only pages explicitly marked verified become `human_verified`, recording the reviewer's name and date. Edits without verification are applied but keep their status.
- **Why:** Scores stay provisional until people verify gold, and the founder reviews by eye, not by editing JSON. A downloaded file plus a checking intake keeps the page incapable of writing to the repository, and keeps every change reviewable in git. The sha256 check stops a stale review from overwriting newer gold.
- **Rejected:** Reusing the P1→P2 Proofing Studio (it proofs compiled `CollectionAST` books, not standalone gold pages, and is coupled to the relay); a hosted page or Artifact (scans and review state would leave the machine, and it still could not write the repo); editing JSON by hand; letting the page save straight to disk through a local server endpoint (that is a write surface for any local process).

---

## D36. Book-Attested Curly-Quote Harmonization at Compile Time (2026-12-01)

- **Decision:** `extraction/quote_glyphs.py` restores curly quotation marks that a reader flattened to straight `'`/`"`. It runs in `resolve_compile_pages`, after `seam_breaks_auto` and before Plane-2 corrections and human proof snapshots. It acts only when the book attests curly typesetting (at least 20 curly glyphs in prose blocks); otherwise the book is untouched. Context rules decide each mark:
  - an apostrophe inside a word, or before a digit (`’40`), becomes `’`;
  - a mark after a word, a closing punctuation mark or an inline closing tag closes;
  - a mark before a word, an opening tag or a quote opens;
  - a mark with spaces on both sides is decided by what follows the spaces;
  - a mark after a digit (feet, minutes, ditto) stays straight.
  Table rows (ditto marks) and page furniture are never touched. The change is length- and tag-preserving, and `plain_text` is re-derived from `tagged_text`, so spans stay valid.
- **Why:** `claude-sonnet-5-5` emits straight or curly quotes at random from page to page in the same book. Goethe–Zelter had 336 straight, 41 curly and 128 mixed pages, so published editions switch quote styles mid-book. `gemini-4-hydrogen` is almost always curly. This is a structural glyph-form invariant routed on punctuation context, with no content words and no `book_id`. Evidence:
  1. Straightening and re-curling `gemini-4-hydrogen`'s curly text restores 98.81% of 23,908 quotes across 16 collections (the worst book is 96.5%).
  2. On the 39-page gold set it lowers CER for every model and worsens no page (`claude-sonnet-5-5` 0.519% → 0.404%, `claude-opus-5-5` 0.297% → 0.170%, `gemini-4-hydrogen` 0.208% → 0.160%).
  3. It would change about 56,600 marks across 100 of 103 canonical runs.
  The known residual error is elisions (`’tis`, `’cello`) read as opening `‘`, which no content-free rule can separate.
- **Rejected:** A percentage threshold for attestation (EIC vol. 6 is curly-typeset, per its gold pages, yet only 2.9% of its read marks were curly); pairing open and close marks across a block (95.6%, because printers' running line-start quotes break the parity); an elision word list (content-word rule, banned by AGENTS §3.1); re-extracting the books (costs money for a deterministic, measured repair). A prompt rule asking readers to keep printed quote shapes still needs a paid ≥3-collection canary and is not part of this decision.

---

## D37. Letter-Number Continuity as Boundary Ground Truth (2026-12-01)

- **Decision:** Use the editor's own letter numbering as ground truth for letter boundaries. `validation/validators.py` (`_check_letter_number_continuity`, called from `_check_unit_level_structure_anomalies`) reads each unit's numeric label: Roman or Arabic; personal initials such as `L. Lucceius` and four-digit years are ignored. It raises two findings:
  1. **`severed_letter_header_in_bridge`** (existing code, wider rule): an `editorial_bridge`, `narrative` or `letter_excerpt` unit carries number n right after letter n−1 while the next *letter* unit, even several units later, is unnumbered. It is deduplicated against the existing immediate-neighbour rule.
  2. **`merged_numbered_letter`** (new; rubric −3.0 each, cap −9.0): a `letter_header` numbered n+1 sits inside letter n and outside any enclosure child span. Its evidence says whether letter n+1 still has its own unit (the boundary landed a block late) or not (two letters merged).
  `document` and `apparatus` units are excluded, because the EIC calendars number documents legitimately, and appendices restart numbering.
- **Why:** The founder asked for a free check of letter boundaries against printed letter lists. The 39-page gold set showed boundaries are `claude-sonnet-5-5`'s weakest point, and it is per page, so it cannot judge whole books. Run over all 103 compiled editions, the check raised 10 findings, all hand-checked against the extracted pages: **9 real**. The real ones are Voltaire XXV and LXV, Goethe–Zelter 92 (heading left inside 91), Newton III, Carlyle 10, *Fifty Famous Letters* 2 and 7, Aurangzeb CLXXX and Tipu Sultan CCCLXXVII. The 1 false is Ralegh's "Prefatory Note to Letter CXVII". The existing rule already caught 2 more (Voltaire LXXXIV, Warren Hastings XXVII), so 11 boundary errors in 9 books are now visible. It is numbers and unit kinds only: no content words and no `book_id`.
- **Rejected:**
  - Reconciling against printed lists of letters or contents pages (`TOC entries ↔ letter start folios`): only about 17 books have a list that aligns, ±1-page matching is near chance in dense books (chance 0.74–0.88), and of 33 "listed but missing" numbers, 29 had no matching heading anywhere (non-letter entries, partial lists, misread years). It surfaced the Voltaire cases first, but numbering continuity finds them without a list.
  - Raw sequence gaps (n → n+2): 207 hits, mostly selections that skip numbers by design and EIC documents.
  - Excluding headings whose number already has a unit: that hid the Goethe 92 boundary error.

---

## D38. Letter-Number Continuity Judged on Published Letters; D37 Counts Corrected; Six Boundaries Fixed (2026-12-01)

- **Decision:** Supersede D37's unit-level rule. `_check_letter_number_continuity` (called from `epistolary_boundary_anomalies`) now judges the **published letters** readers see. A letter's number is its label, else a numbered heading in its first blocks. A short heading line may carry the numeral second (`LETTER III.`). A lone capital counts only when nothing but punctuation follows it. It flags:
  - **`merged_numbered_letter`**: a heading numbered n (n−1 and n+1 published, n not) sits inside another published letter, or published letter n holds heading n+1.
  - **`unpublished_numbered_letter`**: such a heading sits outside every letter while the next letter starts headless, or inside a `letter_excerpt` unit.
  Headings in `document`/`apparatus` units and in enclosure child spans are exempt. The older immediate-neighbour `severed_letter_header_in_bridge` rule is unchanged.
- **Correction to D37:** its "9 real of 10" counted internal unit-label artefacts that readers never see. A unit label sitting on a decorative rule before a letter that carries its own numbered heading turned out correct in the published letter: Newton III, Aurangzeb CLXXX, *Fifty Famous Letters* 2 and 7, and Carlyle 10, whose published letter carries the number. Judged on published letters, the shelf has **8 findings: 6 real, 2 false**. The real ones are Voltaire XXV and LXV (headings cut off before headnote, plate and body), Goethe–Zelter 92 (heading left in 91), Tipu Sultan CV and CLXXVIII (merged into the next letter) and Blake 11 (misread as `II.`). The 2 false are numbered items inside an EIC digest document.
- **Fixes:** the six are corrected as Plane-2 `structure_overrides.json` entries: `force_unit_starts` at the printed heading with its label, and `forbid_unit_splits` across the headnote, plate and body. They are model-sourced anchors and say so in `notes`. After rebuilding Voltaire, Goethe–Zelter, Tipu Sultan and Blake, the check is silent for all four, no override is unanchored, and `validate-edition` passes. Tipu Sultan goes from 436 to 438 letters.
- **Why Plane-2 rather than an `epistolary/` repair:** the subsystem sits at 229 of its 230 branch budget, and the six errors come from three different mechanisms (classifier bridge, late boundary, numeral misread). The general upstream fix belongs in the Pass-2B plan: a numbered `letter_header` should open a letter unit. It needs its own ≥3-collection canary.
