# Paper Lanterns — Unified Architecture, Standards & Proofing Specification

Paper Lanterns is an **evidence-backed archival correspondence compiler**. Rather than cleaning raw OCR strings with prose heuristics, it enforces a unidirectional pipeline:

> **Scans -> Pass-1 Wire (`<fnref>`, `facsimile_plate`) -> Normalized `PageIR`/`BlockIR` + Sacred Proof Overlay -> Pass 2A/2B/2C `BookStructurePlan` + Anchored Overrides -> Deterministic Epistolary Compiler -> Validated `CollectionAST` -> Multi-Format Editions & `P1 -> P2` Proofing Studio**

---

## 1. End-to-End Pipeline & Strict Acyclic Layering

```mermaid
flowchart TD
    subgraph Plane1["Plane 1: Sources (sources/)"]
        PDF["Raw PDF / JBIG2-Free .originals.pdf JP2 Assembly"]
    end

    subgraph Extract["Extraction & Structure Passes (providers/ + extraction/)"]
        P1["Pass 1 Batch/Sync: gemini-4-hydrogen <-> claude-sonnet-5-5 ([L01] Tier-2 Rescue)"]
        P2["Pass 2A Sections -> Pass 2B Compact Tuples (gemini-3.8-flash) -> Pass 2C Strips (gemini-decision-1 -> hydrogen)"]
        HOT["hotspot_verifier.py (450-DPI Crop + gemini-decision-1 / gemini-4-hydrogen / claude-opus-5-5)"]
    end

    subgraph Plane2["Plane 2: Tracked Book State (books/<book_id>/)"]
        PROOF["corrections/*.json + proof_ledger.json + scan_overrides/page_NNNN.json"]
        SOVR["structure_overrides.json (BoundaryAnchor Rebase) + Legacy letter_map/chapter_map"]
    end

    subgraph Compile["Offline Compiler & Gates (epistolary/ + validation/, $0 Spend)"]
        AST["CollectionAST (BookSection.units + LetterUnit.children + Dual Footnotes)"]
        GATE["validators.py + rubric.py + compiled_gate.py (tei_all.rng + EPUBCheck 3.3 + DPUB-ARIA + WCAG)"]
    end

    subgraph Plane4["Plane 4: Published Library (library/<collection>/<book_id>/)"]
        OUT["Book Web + Individual Letters + EPUB 3.3 + Scholarly Markdown + TEI P5 XML + Zero-innerHTML Proofing Studio"]
    end

    PDF --> P1 --> P2
    P1 --> HOT --> AST
    P2 --> AST
    PROOF --> AST
    SOVR --> AST
    AST --> GATE --> OUT
```

### Acyclic Layer DAG (`validation/architecture_guard.py`)
`core -> source -> providers -> extraction -> epistolary -> validation -> renderers -> ops -> cli`

- **`core/`**: Pure leaf models (`BlockIR`, `StructuralUnit`, `ChildSpan`, `CorrespondentRef`, `BoundaryAnchor`, `CollectionAST`), paths, pricing, `CostLedger`, inline tags (`<fnref>`, `<sup>`, `split_tagged_lines_balanced`), and NFC Unicode normalization.
- **`source/`**: Internet Archive `_jp2.zip`/`_tif.zip` + `scandata.xml` clean `.originals.pdf` assembly (`keep_proportion=True`, `Color Card`/`Delete` filtering, 3–6 digit numerical leaf sort, sorted `TextWriter` OCR witness without derivative xrefs or double-rotation) and BookReader `/page/n{k}_w{W}.jpg` leaf scaling.
- **`providers/`**: **Only** subsystem importing `google.genai`, `anthropic`, or external HTTP clients (lossless WebP Claude encoding, pooled HTTP/SDK clients, configurable `timeout_ms`, whitespace-valley 2-band splits with pre-dedup `[L01]` stripping, repetition-loop detection, and sync-primary rescue on expired/failed batch rows).
- **`extraction/`**: Optical/JBIG2 PDF triage (array/pipeline filters, `/SMask`+`/Mask`, multi-layer & strip scans, `32×32` sparse-ink protection, upright foldout re-extraction with inverse bbox projection, 2-page spread gutter split), wire normalization (single-source `table_row.cells`, dual-stream multi-page footnote spill reconciliation, bracketed multi-page folio outlier solver), witness-backed dehyphenation & catchword deduplication, `proof_overlay.py`, per-page resumable `batch_runner.py` (`413` sub-chunk checkpointing, `$0` `scan_overrides` pre-resolution, `8100s` batch cache lifecycle), sacred-aware `hotspot_verifier.py` (`<fnref>`, Unicode/`rn↔m`/short-digit triggers, non-increasing `<unclear>` guard), and whole-book `structure_pass.py` (`Pass 2A -> Pass 2B -> Pass 2C` with header-footnote glosses, enclosure-safe sub-batching, 2-page seam strips, and cross-section header reunion).
- **`epistolary/`**: `100%` pure, `$0` offline compiler (`<= 230` subsystem branches, `<= 95`/module, zero VLM imports, zero `ternary_boolop_evasion`, zero content-word regexes). Rebases `BoundaryAnchor`s (`(page_number, anchor_text_prefix, bbox_y0)`), materializes `BookSection.units` + `LetterUnit`s, heals torn run-in salutations, and links transitive dual footnotes.
- **`validation/`**: AST validators, 100-Point Rubric, `architecture_guard.py`, and `compiled_gate.py` (`tei_all.rng` RelaxNG, `EPUBCheck 5.1.0`, DPUB-ARIA 1.1, WCAG heading hierarchy, `NAV-011` monotone page order, Hugo & JS DOM sink checks).
- **`renderers/`**: Pure structural projection (`<= 12` modules, `<= 110`/module with `html_utils.py <= 145` and `render_markdown_tei.py <= 115`, zero `innerHTML`, zero inline `style=`, `style-src 'self'`) into Web HTML, Standalone Letters, EPUB 3.3 (`cover.png`/`cover.xhtml`/`titlepage.xhtml`/`colophon.xhtml`, `landmarks`, nested TOC, `CC BY 4.0`, TTS-safe pagebreaks, dark-mode-safe `EDITORIAL_EPUB_CSS`), Hugo runs, Scholarly Markdown, TEI P5 XML (`<front>`/`<body>`/`<back>`, `<encodingDesc>`, `CC BY 4.0`), and Proofing Studio.
- **`ops/`**: Repository health & anti-sprawl gate (`doctor.py`) and workspace GC / ledger reporting (`catalog_status.py`, `<= 100` AST branches).

### Model Routing & Tier Selection (`config/profiles.json`, `LAB_NOTEBOOK.md §11, §16, §19`)

| Stage / Book Archetype | Primary Route | Typical Cost (`350p` book) | Constraints & Verified Guardrails |
| :--- | :--- | :---: | :--- |
| **Pass 1 — Pre-1800, Long-s (`ſ`), Polyglot, Indic/Arabic/Greek, Heavy Tables, Degraded Scans** | `gemini/gemini-4-hydrogen` Batch (`MEDIA_RESOLUTION_ULTRA_HIGH`, `thinking_level="low"`) | `~$4.35`–`$5.30` (Batch) | Best all-era diplomatic-char recall (`99.6%`) and structural fidelity (`1.000` block-type acc); cross-family fallback `claude-sonnet-5-5`. |
| **Pass 1 — General 19th–20th c. Archival Correspondence & Diaries (Dense Apparatus / Mixed Scripts)** | `anthropic/claude-sonnet-5-5` Batch (lossless WebP, `4,784` vt) | `~$4.20`–`$5.35` (Batch) | Parity with Hydrogen on post-1800 shelf (`LAB_NOTEBOOK §16`); Tier-2 `[L01]` scanline rescue on HTTP 400 content-filtered pages. |
| **Pass 1 — Clean Post-1820 Modern English Letters & Diaries (Cost-Optimized Real-Time)** | `qwen_cloud/qwen4-max` (`enable_thinking=False`, `vl_high_resolution_images=True`, `ephemeral` prefix cache, SG `ap-southeast-1`) | **`~$2.58`** (RT) | `0` confirmed word errors across `14,268` words in 12 modern English diary/letter books (`LAB_NOTEBOOK §19`); preserves puns, dialect, and printer typos. Watch running-header year/date promotion (same quirk as Hydrogen). |
| **Pass 1 — Ultra-Cheap Bulk Clean 1890–1940 Modern English (Gated Experimental Only)** | `qwen_cloud/qwen3.8-flash` (`enable_thinking=False`, `vl_high_resolution_images=True`, SG `ap-southeast-1`) | **`~$0.33`** (RT) | `19/24` zero-diff letter pages, `0` dropped words, **but** requires deterministic post-check for raw `<span` HTML leaks and `s->f`/missing-space anomalies (route flagged pages to `qwen4-max` or Hydrogen). Never use blind on 1860s/worn serif print. |
| **Pass 2A / 2B — Whole-Book Structure & Unit Boundaries** | `gemini/gemini-3.8-flash` | `~$0.08`–`$0.30` | Pointer-only section/unit plans; absorbs Pass-1 `letter_header`/`epistolary_transition` variance downstream. |
| **Pass 2C / Seam Verifier — Visual Boundary & Paragraph-Seam Adjudication** | `gemini/gemini-decision-1` (`v1beta`, esc `< 0.85` to `gemini-4-hydrogen`) / rail-aligned `3.8-flash -> 4-hydrogen` | `~$0.02`–`$0.10` | `100%` Pass-2C boundary accuracy; `96.7%` F1 on cross-page paragraph seams (`LAB_NOTEBOOK §9`). |
| **Disqualified Pass-1 Routes** | `qwen4-35b-a3b`, `qwen3.7-plus`, `qwen3.7-flash`, `qwen3.7-max` (text-only), `claude-haiku-5-5`, `gemini-3.5-flash-lite` | — | `qwen4-35b-a3b` hallucinates medial `ſ` onto 1907–1927 print (worse with thinking ON) and modernizes spellings (`Leipsic -> Leipzig`); `qwen3.7-flash` fails JSON on `10/32` pages; `claude-haiku-5-5` collapses long-s & tables. |

---

## 2. Five-Plane Storage Contract

1. **`sources/` (Plane 1 — Gitignored):** Raw PDFs and `.originals.pdf` JP2 camera assemblies verified by `source_pdf_sha256`.
2. **`collections/` & `books/<book_id>/` (Plane 2 — Tracked):**
   - `book.toml`: Provenance, `language`, `text_direction` (`ltr`/`rtl`), `series_id`, `volume_number`, `archive_id`, `active_run_id`.
   - `structure_overrides.json`: Sparse human `BoundaryAnchor` overrides (`rebases` cleanly across `split_block` / page re-runs); legacy `letter_map.json` & `chapter_map.json` supported via compatibility adapter.
   - `corrections/*.json`, `proof_ledger.json`, `scan_overrides/page_NNNN.json` (wire block overrides only), and consolidated `audit_checks.jsonl`.
3. **`workspace/` (Plane 3 — Gitignored):** `experiments/<book>/<exp>/` vs. `runs/<book>/<run>/` (`ir/pages.json`, `ir/structure_auto.json`, `cost_ledger.jsonl`) vs. `builds/previews/` vs. `tools/` (`tei_all.rng`, `epubcheck`).
4. **`library/<collection>/<book_id>/` (Plane 4 — Tracked):** Compiled multi-format shelf editions (`edition_manifest.json`, `collection_ast.json`, `rubric_score.json`, `EDITION_REPORT.md`, `web/`, `letters/` or `entries/`, `epub/`, `markdown/`, `tei/`, `proofing/`).
5. **`workers/proofing_relay/` (Plane 5 — Tracked):** Stateless Cloudflare Worker (`worker.js`, `wrangler.toml.example`) + D1 (`schema.sql`).

### 2.1 Sister Shelf: Historical Diaries & Mixed Volumes (`genre = "diary" | "mixed"`)

Diaries share the exact same 5-plane compiler without forking or duplicating code, separated cleanly by collection and genre config (`D40`):
- **Shelf & Queue Separation:** Diary collection defaults live in `collections/historical-diaries.toml` (`genre = "diary"`), curated diary candidates live in `config/diary_wishlist.json` (separate from letter `config/wishlist.json`), and compiled diary editions land strictly under `library/historical-diaries/<book_id>/`.
- **Genre Routing (`core/genre_ui.py`):** `BookConfig.genre` inherits from its collection (`epistolary` | `diary` | `mixed`, defaulting to `epistolary`). Pure `diary` volumes emit standalone `entries/index.{html,json}` and `entries/entry-NNNN-YYYY-MM-DD.{html,md,json}` plus TEI `<div type="diaryEntry">` (omitting `<correspDesc>`); `mixed` volumes (*Diary & Letters*) support both `diary_entry` and `letter` units in one AST.
- **Pass-1 & Pass-2 Diary Contracts:** Pass-1 keeps run-in inline datelines (e.g., `<i>September</i> 8, <i>Monday.</i> ...`) inside their single printed `body` paragraph; Pass-2B preserves styled run-in openers (`_is_compressible_body`) and attaches `[hdr: ...]` glosses from any page `running_header` containing a 4-digit year so yearless daily dates resolve cleanly to ISO `YYYY-MM-DD` while keeping sub-day additions (`Evening.`, `Later.`) unified in one `diary_entry`.

---

## 3. Diplomatic Standards, Correspondence Taxonomy & 100-Point Rubric

### 3.1 Diplomatic Transcription Rules
- **Verbatim Period Ink:** Preserve archaic spellings (`shew`, `publick`), compositor errata, `[sic]`, editorial square brackets (`[? 1848]`, `[torn]`), and cipher dashes (`M——`, `Count ***`). Rejoin soft line-wrap hyphens diplomatically (`line_wraps.py`) and deduplicate cross-page catchwords (`Points. Points.`) while preserving short grammatical pairs (`if I had | had none`).
- **Unicode & Scripts (`core/unicode_norm.py`):** Store canonical `NFC`. Decompose **only** presentation ligatures `U+FB00..U+FB06` (`ﬀ`, `ﬁ`, `ﬂ`, `ﬃ`, `ﬄ`). Preserve `æ`, `œ`, `Æ`, `Œ`, medial long-s `ſ` (`U+017F`), exact Hunterian (`Rájput`) vs. Geneva IAST (`Rājput`, `Śiva`, `ṛ`, `ṣ`, `ṃ`, `ḥ`), European accents as printed (`depôt` vs. `dépôt`), polytonic Greek, Cyrillic, Perso-Arabic, and Indic scripts.
- **Seven Constrained Inline Tags (`core/tags.py`):** `<i>`, `<b>`, `<sc>`, `<fnref>` (footnote/endnote callouts exclusively), `<sup>` (typographic superscripts `yᵉ`, `Sʳ`, `dº`, `ˡⁱ`, ordinals, formulas), `<sub>`, and `<unclear>`. Multiline tags balance per line via `split_tagged_lines_balanced`.

### 3.2 Historical Printed Correspondence Peculiarities Taxonomy

| # | Archival Peculiarity | Wire / AST Representation | Compiler & Renderer Behavior |
| :--- | :--- | :--- | :--- |
| **1** | **Multi-Letter Pages & Salutation-Free Notes** | `epistolary_transition="starts_new_letter"` / `StructuralUnit(kind="letter")` | Splits cleanly at exact `BlockIR` spans (`p0014-b0001..b0004`, `b0005..b0008`) |
| **2** | **Outer-Margin Chronology & Shoulder Notes** | `type="margin_note"` with left/right outer `bbox` | Preserved in reading order (`.margin-left`/`.margin-right`, TEI `<note place="margin">`, MD `> *[Margin: ...]*`) |
| **3** | **Bottom-Placed Datelines & Dual-Calendar Dates** | `type="dateline"` after `body`/`signature` | Never reordered; emits unified `<closer><dateline>` in TEI P5 |
| **4** | **Cascading Polite Valedictions & Co-Signatures** | `valediction`/`signature`, `alignment="cascading"`, `line_breaks_preserved=True` | Stepped `.align-cascading` lines; no forced italic on salutations or forced small-caps on signatures |
| **5** | **Postscripts (`P.S.`), Superscriptions & Endorsements** | `type="postscript"` / `"address_block"` | Post-body addresses join `<closer><address>`; multi-paragraph/signed P.S. tails stay inside `<postscript>` |
| **6** | **Mid-Letter Enclosures & Quoted Sub-Letters** | `ChildSpan(kind="enclosure" \| "letter_excerpt" \| "verse_insert")` | 1-level nesting inside parent `StructuralUnit`/`LetterUnit` without splitting parent letter |
| **7** | ***Life & Letters* Interleaved Biography & Reports** | `StructuralUnit(kind="narrative" \| "editorial_bridge" \| "document")` | Tessellated `<div type="narrative\|editorial\|document">` in TEI; uniform prose flow + full-book search in Web |
| **8** | **Two-Tier Apparatus, Backmatter Endnotes & Multi-Paragraph Notes** | `<fnref>` + `type="footnote"` (`note_label`, `continues_from_prev`) | Dual projection to `BookSection`, `StructuralUnit`, & `LetterUnit`; multi-`<p>` HTML/EPUB/TEI & 4-space MD continuations; backlinks for all citations |
| **9** | **Centered Letter Numbers vs. Folios, Gatherings & Blank Endpapers** | Furniture = `running_header`, `folio`, `scanner_residue`, `noise` | Monotonic folio solver bounded by `[first_arabic, last_arabic]` + blank guard (`0` fake endpaper folios) |
| **10** | **Manuscript Autograph & Collotype Plates** | `type="facsimile_plate"` / `"illustration"` + `"caption"` | Clean `<figure>` representation without garbled forced cursive OCR; monotone `#page-N` order across float coalescing |
| **11** | **Multi-Page Ledger Tables with Mid-Table Subheaders** | `table_caption` + `table_row` (`table_role="header" \| "body"`) | Leading header rows in `<thead>`; mid-table subheaders preserved in source order inside `<tbody>` |
| **12** | **Polyglot & Right-to-Left (`rtl`) Series Volumes** | `language`, `text_direction`, `series_id`, `volume_number` | Dynamic `lang`/`xml:lang`, `dir="rtl"`, OPF `page-progression-direction="rtl"` & `belongs-to-collection` |

### 3.3 The 100-Point Quality Rubric & Four Provenance Tiers (`validation/rubric.py`)
1. **Text & Diacritic Fidelity (`30` pts):** Zero `U+FFFD`/C0/PUA/`[L01]` leaks (blocker); NFC, homoglyph, case-aware diacritic drift, and `<unclear>` density checks.
2. **Epistolary Structure & Layout (`25` pts):** Boundary confidence, spatial alignment preservation, enclosure integrity, and un-silenced oversized/multi-signature anomaly checks.
3. **Apparatus & Footnote Parity (`20` pts):** 1-to-1 `<fnref>` <-> `FootnoteItem` parity (`human_only=True` suppression only) and verified dual section/letter projection.
4. **Completeness & Conservation (`15` pts):** `100%` `source_block_coverage` across `items` and `units` (any dropped block or `failed_closed` page = blocker) + all-block `furniture_leak` checks.
5. **Compiled Multi-Format Validity (`10` pts):** `compiled_gate.py` verification across Web, Letters, EPUB 3.3, Markdown, TEI P5, and Proofing Studio.

**Provenance Tiers:** `blocked` (any blocker or `< 70`) -> `community` (`0` blockers, `>= 70`) -> `machine_checked` (`0` blockers, `0` hotspots, `>= 95`) -> `source_certified` (`>= 96` AND `100%` pages `verified` in `proof_ledger.json` with `p2_verifier_id != p1_reviewer_id`).

**The rubric is not an accuracy measure.** It counts what automatic checks can see (leaks, lost blocks, broken footnote links, invalid files). It cannot see a wrong word that looks plausible. Character-level accuracy is measured separately against hand-checked gold transcriptions (§3.5).

### 3.4 Quality North Star, Living Failure-Class Taxonomy & Model Strategy

**Quality North Star:** Approach **Project Gutenberg** and **Standard Ebooks** publication craft across **extraction** (as close to 100% diplomatic fidelity as possible), **assembly** (clean boundaries, apparatus, and metadata), and **packaging** (world-class EPUB 3.3, full-book HTML, Individual Online Letters, Scholarly Markdown, Hugo content, and TEI P5 XML), leaving only a small, well-flagged residual tail for community proofreading.

**Multi-Collection Generalization Law (`AGENTS.md §0`):** A proposed pipeline fix for any behavioral, layout, or prompt failure class **must be verified across several (`>= 3`) independent collections** (and pass tuning vs. held-out regression checks) before merging into `src/lanterns/` or `prompts/`. Only always-true structural, standards, or security invariants (e.g., RelaxNG/EPUBCheck compliance, block conservation, XSS elimination) may land on first verified reproduction. If a fix does not generalize cleanly, it stays out of the core—collection-specific patches and brittle one-off heuristics pile up like fat in an artery until the pipeline chokes.

**Living Failure-Class Taxonomy (append newly discovered classes here and link empirical runs to [LAB_NOTEBOOK.md](LAB_NOTEBOOK.md)):**

1. **Letter Boundaries & Structure**
   - Missed letter boundaries: two letters merged into one, or one letter split in two at a page or column break.
   - Wrong or incomplete letter headers: editor's letter number, `"From X to Y"`, date line, or place/address line.
   - Salutations (`"My dear Friend,"`) and valedictions/signatures (`"Yours ever, —"`) merged into body prose or lost.
   - Postscripts (`P.S.`, `P.P.S.`), cross-written additions, and enclosures detached from their parent letter or attached to the next one.
   - Dated additions to a letter in progress (journal-style letters: a later date line and an ordinary-type paragraph) (including calendar letters "kept till" a later date) split off as separate letters ([LAB_NOTEBOOK.md §14](LAB_NOTEBOOK.md)).
   - Material that belongs inside a letter published as a letter of its own: a closing verse quotation with the writer's signature, a note quoted inside the letter, appended postscripts, or the continuation after a mid-letter plate. The plate case can also strand the continuation in the plate's apparatus unit, so the fix must keep the plate inside the letter too ([LAB_NOTEBOOK.md §14](LAB_NOTEBOOK.md)).
   - In calendar volumes, a printed letter classed as a `document`, or a digest's abstract entries and a second consultation classed as letters ([LAB_NOTEBOOK.md §14](LAB_NOTEBOOK.md)).
   - Letters quoted inside other letters, or replies printed inline, not marked as nested (`ChildSpan`).
   - Fragments, drafts, and `"unsent"` letters not distinguished from complete sent letters.
   - Telegrams, notes, cards, and memoranda forced into a normal letter structure.
   - Broken letter numbering sequences: skipped, duplicated, or silently renumbered numbers. The editor's own numbering is used as boundary ground truth: a numbered heading whose letter is missing from the published letters, because it was merged into another letter, published headless or classed as an excerpt, is flagged (`merged_numbered_letter`, `unpublished_numbered_letter`, D38).
   - Inconsistent letter metadata schema (sender, recipient, date, place, source archive) preventing clean indexing, sorting, or linking.
2. **Dates, Names & Places**
   - Dates mis-read or silently `"corrected"`: archaic formats, dual Old Style/New Style dates, Hindu/Islamic/regnal calendar dates, or editor-bracketed guesses (`[1857?]`, `[c. March]`).
   - Letters re-ordered by a model when the historical editor's order was deliberate.
   - Place names and personal names modernized or normalized instead of preserved verbatim as printed.
   - Redacted or suppressed names (`Mr. ——`, `Lady * * *`, initials only) `"filled in"`, dropped, or turned into stray punctuation.
   - Variant spellings of names across body text, notes, and index silently harmonized instead of kept as printed.
3. **Editorial Apparatus**
   - Editor's notes, headnotes, and connecting biographical narrative between letters mixed into letter text.
   - Editorial brackets and scholarly conventions lost: `[illegible]`, `[torn]`, `[sic]`, `[word missing]`, conjectural readings, angle brackets for insertions, or ellipses marking omissions.
   - Struck-through/deleted words and interlinear insertions flattened, lost, or silently merged.
   - Footnote failures: orphan notes with no markers, notes bleeding into letter text, notes linked to the wrong letter, cross-page footnotes split in two, or broken apparatus schemas (empirical findings in [LAB_NOTEBOOK.md](LAB_NOTEBOOK.md) §§2–5).
   - Cross-references (`"see Letter 47"`, `"vide supra"`) no longer resolving or pointing anywhere.
   - Printed errata lists ignored, or applied silently without provenance.
   - Front and back matter (introductions, lists of correspondents, chronologies, indexes) wrongly structured or mixed into letters.
4. **Fidelity to the Original**
   - Original spelling, punctuation, capitalization, and grammar `"fixed"` or modernized.
   - Period abbreviations and contractions (`yr`, `wch`, `&c.`, superscript forms like `Mʳ`, `recᵈ`) expanded or garbled (see `<fnref>` vs. `<sup>` falsification in [LAB_NOTEBOOK.md §3.2 E2](LAB_NOTEBOOK.md)).
   - Long-s (`ſ`), ligatures (`æ`, `œ`), and archaic characters mis-read (`ſ` as `f` and similar glyph confusions; see [LAB_NOTEBOOK.md §1](LAB_NOTEBOOK.md)).
   - Underlining, double underlining, small caps, italics, and other printed emphasis lost.
   - Meaningful line breaks (addresses, cascading signature blocks, quoted verse, lists) collapsed into prose.
   - End-of-line hyphenation mishandled: genuine hyphenated compounds joined, or soft-wrapped broken words left split.
   - Sanskritized and romanized words modernized, or Hunterian/IAST/European diacritics lost or altered.
   - Non-English or non-Latin-script passages garbled, silently translated, or transliterated.
   - Facing-page originals and translations mixed together or placed out of order.
   - Model `"smoothing"` an awkward or broken sentence the historical writer actually wrote.
   - Curly quotation marks flattened to straight `'`/`"` at random from page to page (`claude-sonnet-5-5`); restored at compile time when the book attests curly type (`extraction/quote_glyphs.py`, D36).
5. **Layout & Images**
   - Plates (portraits, handwritten letter facsimiles, envelopes, seals, postmarks) misplaced, misaligned, or missing illustration markers/captions.
   - Running heads, page numbers, catchwords, or marginal dates/letter numbers leaking into body text.
   - Two-column layouts read across columns instead of down each column.
   - Paragraphs wrongly joined or split across page breaks.
   - Multi-volume collections failing to join cross-volume letters or failing to reconcile numbering and indexes across volumes.
6. **Silent Model Failures (Highest Risk)**
   - Hallucinated words or lines filling in faint/damaged print instead of flagging `<unclear>`.
   - Silently dropped lines or whole passages with zero warning emitted.
   - Nondeterministic run-to-run divergence on the same scan with no automated signal indicating which reading is right.
7. **Ingest Geometry, Compiler Contracts & Proofing Intake** *(Verified Phase 2–4 Hardening)*
   - Rotated `.originals.pdf` JP2 embedding direction mismatch (`90°`/`270°` CW PDF `/Rotate` vs. CCW PyMuPDF `insert_image`) and `JPEG`/`JBIG2` mask detection (`WS-02`).
   - Sequential `letter_id` drift between compiled `CollectionAST` and legacy `letter_map.json` overwriting unrelated human entries unless `explicit_letters` merges primarily on `start_block_id` with `sequence_index` fallback (`WS-10`).
   - Script/orthography descriptors (`"Latin"`, `"Devanagari"`) leaking into `lang`/`xml:lang` attributes if unit language renderers do not enforce strict BCP-47 primary subtags (`WS-09b`).
   - Unseparated stacked line breaks inside multi-line `table_row.cells` (`\n` collapsing to inline spaces in HTML/EPUB/TEI without `<br />`/`<lb/>`) and cross-plate `continues_to_next` splits (`letter_excerpt` separated by an interleaved `apparatus` illustration page).

**Resources, Constraints & Current Model View:**
- **Solo, Salary-Funded Reality:** Paper Lanterns is self-funded by one non-technical solo founder (Bhuvan) with no institutional backing; every VLM API call must earn its keep via bounded micro-canaries (`workspace/experiments/`) and explicit `--cost-ceiling-usd` caps before scaling.
- **Gemini (Primary Frontier Backbone):** Strongest all-era archival model in both founder experience and empirical benchmarks (`gemini-4-hydrogen` Batch for primary extraction across archaic long-s, polyglot, Indic, and modern print; `gemini-3.8-flash` for Pass 2A/2B structure; `gemini-decision-1` for zero-output-token Pass 2C boundary checks; see [LAB_NOTEBOOK.md §§1, 3–5](LAB_NOTEBOOK.md)).
- **DeepSeek (Candidate Low-Cost Bulk & Text Third-Eye Route):** Reserved as a low-cost candidate for bulk text-layer verification (e.g., cross-checking assembled prose for abrupt page-turn drops, broken cross-references, sequence skips, and name/spelling anomalies) and third-eye auditing—**must** pass pixel-/ground-truth-scored canaries in [LAB_NOTEBOOK.md](LAB_NOTEBOOK.md) before assuming any vision-OCR role.
- **Claude (Opus/Sonnet — Cross-Family Fallback & Selective Witness):** Founder's early tests found Claude weaker on archaic historical material—consistent with [LAB_NOTEBOOK.md §§1, 3.2](LAB_NOTEBOOK.md), where `claude-sonnet-5-5` dropped pre-1800 medial `ſ` and trailed `gemini-4-hydrogen` on `<fnref>` recall (`82.4%` vs. `100%`), while `claude-haiku-5-5` dropped Russian acutes. At the same time, `claude-opus-5-5` matched `17/17` long-s fidelity and `claude-sonnet-5-5` Batch reliably extracted post-1800 volumes and rescued `RECITATION`/content-filtered pages, making Claude valuable strictly as a targeted cross-family fallback and verification witness rather than an across-the-board primary reader on archaic volumes.

### 3.5 Gold-Standard Accuracy (`validation/gold_standard.py`, D33)
- **Gold pages** live in `benchmarks/epistolary_exam/gold/<page_id>.json`, beside the scan in `pages/`. The 12 exam pages also carry structural expectations; the further `gold_pages` listed in `manifest.json` are scored only against gold. Each gold file must match its scan's manifest `page_sha256`. Each holds the exact diplomatic reading text, block types, letter starts, footnote labels and page continuation flags.
- **Verification status is mandatory:** `draft` (a model's output, unchecked) → `model_checked` (checked against the scan by an AI reviewer) → `human_verified` (checked by a person). Any score against gold that is not all `human_verified` is reported as `provisional`.
- **Metrics** (`lanterns gold-score --predictions-dir DIR`): character error rate and word error rate over reading text (furniture excluded; whitespace collapsed; typesetting conventions neutralized identically on both sides: spaces before `, ; : ! ? ।` and just inside curly quotes, letter case inside `<sc>`, a footnote's repeated leading marker, bracketed callout labels, and dot leaders inside table rows (D34); nothing else folded), diplomatic-character recall (share of non-ASCII letters and marks such as `ſ`, `æ`, `ā`, Devanagari that survive), block-type accuracy with a list of confusions, letter-start, `<fnref>` and continuation agreement. Rates are micro-averaged per split.
- **Human verification** (D35): `lanterns gold-review --serve` builds a local page (`workspace/builds/previews/gold_review/`, safe DOM, strict CSP) showing each scan beside its editable gold text, with the AI checker's notes and special characters highlighted. Work is kept in the browser until the reviewer downloads one review file; `lanterns gold-intake <file>` checks every page (schema, NFC, unchanged since export) before writing any, and only pages the reviewer marked become `human_verified`, with their name and date recorded.
- **Growing the set:** `lanterns gold-draft <page_id> --from-prediction FILE` writes a `draft`; correct it against the scan and raise its status. Never score a model against gold drafted from that same model's output without saying so, because unchecked errors it shares with the draft go uncounted.

---

## 4. Distributed Community Proofing (`P1 -> P2`) & Edge Relay

- **State Machine:** `unproofed / machine_reread -> p1_proofed` (human P1 save; `machine_reread` never leaks into `p1_reviewer`) -> `verified` (human `P2 != P1` confirms zero edits; if P2 edits text, P2 becomes new P1).
- **Zero-`innerHTML` Studio (`renderers/proofing_studio.py`):** Pure `createElement`/`textContent` DOM, strict CSP (`style-src 'self'`; `connect-src` restricted to `'self'` + configured relay origin), dynamic `html_lang_dir_attrs`, WebCrypto SHA-256 fail-closed check, live `GET /api/page` P1 hydration, per-page `forceSplits`/`forbidSplits`/`note_label`, Safe-DOM `split_block`/`merge_with_next`/`drop_residue` actions, dirty `beforeunload` guard, local scan flag (`data-has-local-scans`), and `POST /api/claim` lease acquisition before save/verify.
- **Cloudflare Worker + D1 Relay (`workers/proofing_relay/`):** Exposes `GET /api/page`, `GET /api/status`, cursor-paginated `GET /api/export`, and Bearer-gated `GET /api/flags`; mandates valid `lease_token` and dwell before quota increments, enforces DB-backed case-insensitive `p2_verifier_id != p1_reviewer_id`, protects `verified` pages against non-maintainer P1 overwrites, preserves `p1_proposal_json`, enforces optimistic D1 versioning (`WHERE version = ?`), and exports verified batches daily to Git (`lanterns intake` -> `$0` `lanterns compile`).

### 4.1 Targeted Human Proofreading Goals (Review Without Reading Every Page)

Human eyes are the scarcest resource in archival digitization. The Proofing Studio must evolve beyond page-by-page linear reading toward high-leverage **targeted verification queues** so volunteers can certify volumes without reading every clean page:
- **Risk-Ranked Queues:** Separate queues for (1) blockers & unlinked footnotes, (2) letter boundaries, TOC mismatches, & low-confidence metadata, (3) silent-error flags (unmasked scan ink residuals, OCR witness length divergence, `<unclear>` spans, diacritic/modernization outliers), (4) statistical random spot-checks, and (5) `P2` verification diffs showing only what `P1` changed.
- **Tight Hotspot Micro-Review & Model/Witness Diffs:** Pair side-by-side full-leaf scan viewing (with auto-scroll to active `bbox`) with tight 450-DPI line crops and word-level diffs between model runs or the Archive.org OCR witness so reviewers jump straight to disagreements.
- **Book-Level Structural Workbenches:** Complement leaf-by-leaf editing with a whole-book **Letters Table** (number, sender, recipient, date, start/end folio, warnings) and **Footnotes Audit** table so broken numbering, merged letters, or mislinked notes surface at a glance.

---

## 5. Six-Vector Adversarial Audit Checklist

Before certifying any release or edition, verify against real rendered `.png` scans via native vision (`read_file`):
1. **Pixel-to-Glyph Fidelity:** Inspect `>= 6` rendered page PNGs across hard leaves; confirm `0` modernizations, intact `ſ`/`æ`/`œ`, exact Hunterian/IAST/European/Indic/Greek glyphs, and verbatim `[sic]`/cipher dashes.
2. **Epistolary & *Life & Letters* Structure:** Confirm multi-letter pages, cross-page split paragraphs, `ChildSpan` enclosures, bottom datelines, postscripts, shoulder `margin_note`s, and interleaved narrative/documents segment cleanly in exact source order.
3. **100% Conservation & Dual Footnotes:** Confirm `source_block_coverage == []`, cross-page/multi-paragraph/endnote stitching, multi-citation backlinks, and bidirectional `#fnref-*` <-> `#fn-*` anchors in both section and standalone-letter views.
4. **Standards-Compliant Multi-Format Gates:** Confirm `0` `tei_all.rng` RelaxNG errors (tessellated `<div>`, unified `<opener>`/`<closer>`, per-line `<lg><l>`, CMIF `<correspDesc>`), `0` `EPUBCheck 3.3` / `NAV-011` / DPUB-ARIA / WCAG heading-skip errors, dark-mode-safe `EDITORIAL_EPUB_CSS`, and mid-table subheader preservation.
5. **Security & Sacred Human Text:** Confirm `0` `innerHTML`/`outerHTML`/`insertAdjacentHTML`, strict CSP on `web/`, `letters/`, and `proofing/`, non-zero CLI exit on gate failure, and P1/P2 human text immunity across re-extractions.
6. **AST Guard & Plane Isolation:** Confirm `./verify`, `uv run lanterns doctor`, and `uv run lanterns benchmark` pass under ratcheted branch/complexity caps with clean `git status`.
7. **Website Editorial Overlay (Pre-Publish Gate):** Before publishing any edition to the main website, confirm `books/<book_id>/edition.toml` (`D25`/`D29`) contains: (a) `[edition]` publisher/translators cited to the title/copyright scans; (b) canonical `[[correspondents]]` (plus `[default_sender]` for single-author volumes) using only forms attested in the book; (c) `[about]` (`paragraphs` introducing the book / letter collection, its historical context, and editorial provenance); and (d) `[[people]]` (concise bios and HTTPS reference links for the key correspondents and editors), projected into `hugo/_index.md` via `lanterns render-hugo <book_id>` and verified with `lanterns validate-edition <book_id> --external-tools --require-hugo`.
