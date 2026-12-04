# Paper Lanterns — Empirical R&D & Falsification Lab Notebook

> **Scope Rule (`AGENTS.md` §6):** This notebook records **only** cross-cutting R&D experiments, model evaluations, and architectural falsification benchmarks. Routine per-book canonical extraction counts, rubric scores, and USD spend live strictly in machine-readable `books/*/`, `library/*/*/edition_manifest.json`, and auto-generated [CATALOG_STATUS.md](../CATALOG_STATUS.md).

---

## 1. Cross-Era 9-Model VLM Benchmark & Optical Witness Law (`2026-11-16`, `D12–D14`)

- **Optical Triage Law (`triage-pdf` & `fetch-archive`):** Audit across Internet Archive derivatives revealed `86.5%` bitonal `/JBIG2Decode` or heavy MRC mask risk (causing silent glyph substitutions on faded 16th–18th c. type). Streaming raw `*_jp2.zip` + `scandata.xml` into JBIG2-free `.originals.pdf` (`300–600 PPI` continuous-tone `/JPXDecode`) eliminated compression-induced OCR hallucinations at `$0` extra API cost.
- **9-Model × 4-Archetype Bake-Off (`newton-bentley-1756` 18c long-s `ſ`, `erasmus` polyglot Latin/Greek, `hooker-1848` foxed botanical, `tolstoy-1903` Russian acutes/TOC; `$1.84` total):**
  - **All-Era / Pre-1800 Long-s (`ſ`) & Polyglot Leaders:** `gemini/gemini-4-hydrogen` and `anthropic/claude-opus-5-5` achieved `17/17` exact medial `ſ`, `Labiatæ`, and polytonic Greek preservation.
  - **Post-1800 Workhorse:** `anthropic/claude-sonnet-5-5` Batch (`~$0.011–$0.012/page`) preserved European/Russian diacritics and two-column indices cleanly (with Tier-2 `[L01]` scanline rescue recovering `100%` of HTTP 400 content-filtered pages), but drops medial `ſ` on pre-1800 texts.
  - **Disqualified Routes:** `claude-haiku-5-5` dropped Russian tonic acutes and collapsed `CONTENTS` tables; `qwen3.7-plus` (`0/4` valid wire JSON) and `qwen3.8-flash` (`1/4` valid wire JSON) failed structured-output reliability.

---

## 2. 25-Book Zero-Override Ablation & Cross-Family Verification (`2026-11-18`, `D18–D19`)

- **Zero-`letter_map.json` Corpus Ablation (`25` books, `8,949` pages, `2,816` letters, `6,193` footnotes, `$0.00` spend):**
  - Raw Pass-1 VLM extraction achieved **`99.8%` letter-start recall (`2,811/2,816`)** and **`0` cross-page seam footnote drops** once `CONTINUABLE_PROSE_TYPES` + `dedup_or_join_cross_page_tagged` + `Page N.` backmatter endnotes were wired.
  - Exposed why v2 still needed heavy manual `chapter_map.json`/`letter_map.json` curation on full 39-book expansion (`13,385` pages, `5,048` letters, `$168.70` historical canonical spend): `42.4%` raw missing senders came from volume-implicit correspondent omission, and anthology/*Life & Letters* books swallowed 3rd-person biographies or enclosed reports into adjacent letters.

---

## 3. Gemini 4 Carbon Two-Session Falsification Lab (`2026-11-20`, `83` Calls, `$1.239225`)

Reproducible scripts, raw wires, crop PNGs, and `cost_ledger.jsonl` preserved in gitignored `workspace/experiments/_carbon_falsification/`:

### 3.1 Blind 12-Page Uncorrected Pixel Audit (`random.Random(20261120)`)
- Across `12` uncorrected pages (`51` non-furniture blocks, `3,299` words, `17,640` chars): **Lexical WER = `0 / 3,299 (0.00%)`**, **Alphanumeric/Diacritic CER = `0.000%`**, strict punctuation/thin-space CER = `0.266%` (`47 / 17,640`), proving Pass-1 OCR is already `99.73–100%` glyph-accurate while structural/renderer compliance held `33.3%` page-level defects.

### 3.2 Hypothesis Falsification Matrix (`E1–E4`)

| Exp | Hypothesis Tested | Calls / Spend | Verdict & Binding v3 Design Constraint |
| :--- | :--- | ---: | :--- |
| **E1** | Pointer-only whole-book LLM structure pass (`gemini-3.8-flash`) vs. raw Python | `9` / `$0.3677` | **HARDENED -> ADOPTED:** Jumped autonomous metadata `0–55% -> 98.6–100%`, `0.967–0.993` `IoU>=0.5` F1, `0` hallucinated IDs, and beat human `letter_map.json` on `bapu-mira` `#357/#358` (Orissa report) & `fifty-famous` p. 29 (Socrates bio). **Killed monolithic JSON** (`52,309 / 65,536` out-tokens at 390 letters) and `110p` sliding windows (`0.8889 -> 0.8387` F1) -> split **Pass 2A** (`SectionPlan`) from parallel section-aligned **Pass 2B** compact 10-tuples (`~31` tok/unit) and never compress quoted or `:`-preceded `body` blocks (`toru-dutt` p. 348). |
| **E2** | Wire `<fnref>` vs. `<sup>` separation without `_ABBREV_SUP_PAIRS` (`8` hardest pages: `17` callouts, `23` abbrevs `yᵉ`, `Sʳ`, `dº`, `ˡⁱ`) | `24` / `$0.5447` | **HARDENED -> ADOPTED:** `0 / 23 (0.0%)` abbreviation false positives across all models; `gemini-4-hydrogen` hit **`17/17 (100% F1)`**, whereas `claude-sonnet-5-5` hit `82.35%` recall (`14/17`). Deleted name-mutilating `_ABBREV_SUP_PAIRS` (`Robᵗ -> Rob`) while keeping a 10-line attested-page-footnote `<sup>` fallback in `compiler.py`. |
| **E3** | Dual-witness (`3.8-flash [L01]` + `haiku-5-5` + 450-DPI crops) for `$1.55/350p` | `28` / `$0.1734` | **KILLED:** Haiku paragraph merges drove `39.24%` block disagreement (`$12.05/350p` crop explosion), correlated false consensus collapsed Sydney Smith's 3 paragraphs on `nineteenth_c_p60` (which single-pass `gemini-4-hydrogen` split cleanly), and `2027-01-01` Flash pricing (`$1.50/$7.50`) equals `gemini-4-hydrogen` (`~$4.35/350p` Batch, no 2027 hike). |
| **E4a** | Padding static prompt `> 4,096` tokens for `gemini-4-hydrogen` Implicit Caching | `5` / `$0.1347` | **KILLED:** `0/2` cache hits on `5,222`-token padded prompt (`+22.2%` input cost), while canonical Batch logs proved unpadded `3,881`-token prompts already cache when total input `>= 4,096`. Keep prompts lean. |
| **E4b** | Global `2,500` visual-token cap on `claude-sonnet-5-5` | `4` / `$0.0170` | **KILLED GLOBALLY:** Saved `$0.80/350p` Batch but corrupted diplomatic cap-accent fidelity on `toru_p75` (`Evêque -> Évêque`). Keep `4,784` vt default. |
| **E4c** | Multimodal `gemini-decision-1` (`v1beta`, `0` out-tokens) + cropped boundary strips | `12` / `$0.0018` | **PROVEN (`12/12 = 100%`):** `$0.000146`/boundary (`1.5¢` / 100 seams); wire `< 0.85` confidence (`2/12` cases) to escalate to `gemini-4-hydrogen`. |
| **IA** | Archive.org BookReader `/page/n{k}` vs. IIIF `${leaf_index}` across `38/38` IA books | `$0.0000` | **BookReader PROVEN (`0` leaf drift, pixel MAD `0.3–2.2`); IIIF `${leaf_index}` BROKEN** (`+1..+11` leaf drift on `34/38` books, HTTP 500 on `11/38` `_0001.jp2` books). |

---

## 4. v3 Phase 1 & Phase 2 Architecture Verification Benchmarks (`2026-11-20`, `D21–D22`)

Artifacts preserved in gitignored `workspace/experiments/_phase1_gate_canary/` (`cost_ledger*.jsonl`, `phase1_canary_summary.json`, `_boundary_strips/`) and `workspace/builds/previews/_phase2_flagship/`:

1. **`$0` 39-Book Offline Block Conservation Gate (`13,385` pages):** `39/39` canonical runs compiled into `CollectionAST` v3 (`sec.items` + `sec.units` + `ChildSpan`) with `0` `source_block_coverage` blockers and `100%` `collection_ast.schema.json` validity at `$0.00` API spend.
2. **Live 4-Book Pass 2A/2B/2C Canary (`1,704` pages; `$0.898520` across the 4 completed plans, `$1.202216` total including initial Flex-timeout diagnostic retries before adding `75s -> 90s` Flex-to-Standard fallback):**

| Archetype Volume | Pages | Sections / Units | Standalone Letters | Max Sub-Batch Out-Tokens | Pass 2C (`decision-1` / Escalated) | Plan Spend | Structural Trap Verified (`0` Blockers) |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: | :--- |
| `toru-dutt-life-letters-1921` (*Life & Letters*) | `408` | `15` / `153` | `75` (+`19` `letter_excerpt`) | `2,842` | `12` / `12` | `$0.098896` | p. `348` bereavement quotes separated into `letter_excerpt`s (`unit-0121/0123/0125`) interleaved with `narrative`; `42` `ChildSpan`s |
| `fifty-famous-letters-1930` (*Anthology*) | `220` | `3` / `126` | `62` (+`56` `editorial_bridge`) | `4,942` | `8` / `2` | `$0.078712` | `56` 3rd-person biographies separated from letters (incl. p. `29` Socrates bio `unit-0007` vs. letter `unit-0008`) |
| `bapu-mira-letters` (*394-letter enclosures*) | `406` | `4` / `419` | `394` (+`4` `document`) | `4,842` | `8` / `5` | `$0.298325` | p. `367` Mira's Orissa flood report separated cleanly as `document` `unit-0382` (`24` blocks) after `9`-block letter `unit-0381` |
| `tipu-sultan-select-letters-1811` (*670p scale*) | `670` | `5` / `638` | `434` (+`174` `editorial_bridge`, `14` `document`) | `6,440` (`<10%` of `65,536`) | `1` / `0` | `$0.422587` | Zero output-token truncation on 670-page volume via `60`-page section sub-batching |

3. **5-Flagship Official `tei_all.rng` + `EPUBCheck v5.1.0` + `DPUB-ARIA` + `WCAG` + `NAV-011` Gate (`$0.00` compile spend):** Across `toru-dutt-life-letters-1921` (`408`p), `newton-bentley-1756` (`38`p), `tipu-sultan-select-letters-1811` (`670`p, `1,300` footnotes), `bapu-mira-letters` (`406`p), and `mill-letters-vol1-1910` (`378`p) — **`1,900` pages, `1,402` units, `1,070` letters, `1,639` footnotes**: **`5/5` passed `xmllint --noout --relaxng tei_all.rng` and W3C `EPUBCheck v5.1.0` (`0 fatals / 0 errors / 0 warnings`)**.

---

## 5. Phase B Pre-Wave-2 Hardening Canary (`2026-11-22`, `11` Calls, `$0.275240`, `D27`)

Experiment runs, raw wires, `ir/structure_auto.json`, and `cost_ledger.jsonl` preserved in gitignored `workspace/experiments/{rammohun-roy-life-letters-1914,anandabai-joshee-life-letters-1888,emily-dickinson-letters-1894}/phase-b-canary-v{1,2}/`:

| Target Archetype & Pages | Route(s) Tested | Calls / Spend | Verified Architectural Invariant |
| :--- | :--- | ---: | :--- |
| `rammohun-roy-life-letters-1914` pp. `72, 73, 135` (`v1` + `v2`) | `gemini/gemini-4-hydrogen` (`MEDIA_RESOLUTION_ULTRA_HIGH`) | `5` / `$0.168663` | **Single-source `table_row.cells` (`p. 135`):** 6-division, 15-column Suttee ledger emitted `"text": ""` on every row (`~50%` table wire token savings) with `colspan: 5` headers intact and lossless `normalize.py` `plain_text`/`tagged_text` derivation. **Unruled 4-page dual-stream footnote (`pp. 72–75`):** `v2` prompt sharpening typed all 5 quoted-letter blocks on `p. 72` (`p0072-b0004..b0008`) as `footnote`, while `p. 73` exposed the single-page VLM horizon limit on unruled continuation pages—resolved deterministically by `reconcile_dual_stream_footnotes` (`13/13` blocks stitched into `fn-p0072-1`, `0` false positives across all `44` canonical volumes). |
| `anandabai-joshee-life-letters-1888` p. `123` (`v1`) | `anthropic/claude-sonnet-5-5` (lossless WebP) | `1` / `$0.055214` | **Lossless WebP + Claude `table_row.cells`:** Confirmed `1.000x` lossless pixel intensity round-trip and `"text": ""` wire compliance on subscription ledger tables under `claude-sonnet-5-5`. |
| `emily-dickinson-letters-1894` pp. `155–156` (`v1` + Pass 2) | `claude-sonnet-5-5` + `gemini-3.8-flash` / `gemini-decision-1` | `5` / `$0.051363` | **Per-page `--resume`, inline run-in salutations & stepped verse:** `--resume` skipped `p. 155` and extracted only `p. 156`; `"Mr Bowdoin,—If all these leaves were altars..."` stayed unified in `body`; alternating 4-space verse indentation (`\n    hopeless swain,`) and tuple-free Pass-2 `ChildSpan(kind="verse_insert")` verified cleanly. |

---

## 6. Whole-Corpus Deep Audit, Paid Micro-Canaries & Phase 4 Hardening (`2026-11-25`, `14` Calls, `$0.04013405`)

Artifact ledgers and `cost_ledger.jsonl` files live strictly in gitignored `workspace/experiments/_audit_canaries/`:

| Exp | Hypothesis Tested | Calls / Spend | Verdict & Empirical Finding |
| :--- | :--- | ---: | :--- |
| **`E_DS`** | Text-only `deepseek/deepseek-flash` Third-Eye Audit on assembled text (no scan vision) across `tuning` (`newton` pp. `17–18`, `poe-whitman` p. `32`, `eic-vol-3` p. `188`) + `held_out` (`rammohun` pp. `118–119`, `tipu` pp. `605, 625`, `faraday` pp. `25–26`) | `12` (`5` truncated at `1500` tok, `7` complete at `8192` tok) / **`$0.01694255`** | **VIABLE OPTIONAL TEXT DIAGNOSTIC:** Caught `3/3` OCR glyph slips (`Paratogiſm` ×2, `Paralogjſms`) on `newton` pp. `17–18`, stray apostrophe on `poe-whitman` p. `32`, and unmatched `*` + duplicate quote on `tipu` pp. `605, 625` — with **`0` false modernization alarms** on archaic `ſ`/spelling (`newton`, `faraday` control, `rammohun`). Note: thinking tokens require `max_output_tokens >= 8192`. |
| **`E_P2B`** | `WS-05` `prompts/structure_pass_v1.md` Pass-2B `(Extract.)` rule on `tuning` (`tipu` `sec-02` pp. `368–379`, `129` blocks) vs. `held_out` (`toru-dutt` `sec-10` pp. `346–355`, `56` blocks) via `gemini-3.8-flash` | `2` / **`$0.02319150`** | **VERIFIED (`0` regressions):** Kept headed `(Extract.)` correspondence (`LETTER CCLXXXIII.`, `LETTER CCXCV.`) as `"letter"` while preserving `toru-dutt` p. `348` inline bereavement quotes (`p0348-b0007..0008`, `p0348-b0010..`) strictly as `"letter_excerpt"` (no false letter promotion). |

- **10 Offline Hardening Workstreams (`WS-01`..`WS-10` + `WS-09b`):** Resolved all `111` blind-verified `CONFIRMED_PIPELINE_BUG` defects (`15,927` pages, `5,718` letters, `8,436` footnotes, `47/47` Hugo manifests, `47/47` `validate-edition --external-tools --require-hugo` green, `0` invalid script `lang="Latin"` attributes across all HTML/EPUB/TEI outputs after blind pixel audit catch `WS-09b`).
- **Two-Stage 20-Page Blind Pixel Audits (`12` Phase-1 unflagged + `8` Phase-4 end-to-end across all 6 formats):** Surfaced zero hidden text omissions while isolating remaining Plane-2 / baseline OCR/layout items (`bapu-mira` p. `36` multi-line table cell `\n` & 2-col total row, `tipu` p. `61` heading italic wrap, `literature-in-letters-1870` p. `25` Book I opener unit bound, `toru-dutt` p. `348` cross-plate `continues_to_next`, `tolstoy` p. `120` single-block blockquote correction, `newton` p. `13` `.align-indented` first-line indent CSS).

---

## 7. Anthropic Schema & Batch Optimization A/B (`E5`, `2026-11-26`, `18` Calls, `$0.5275`)

Artifacts and `cost_ledger.jsonl` preserved in gitignored `workspace/experiments/_anthropic_schema_ab/`:

- **Hypothesis (`E5`):** Keeping optional properties optional in `claude_clean_schema()` (instead of forcing all 12 block properties into `required` as nullable `anyOf`) reduces Sonnet 5.5 output JSON tokens without hurting diplomatic or structural accuracy.
- **Arms Tested across `6` diverse hard pages (`anandabai` pp. `123, 153`, `emily-dickinson` pp. `218, 240`, `dostoevsky` pp. `277, 299`):**
  - **Arm A (Control — all-required `claude_clean_schema`):** `10,809` output tokens (`$0.1697` across `6` sync calls).
  - **Arm B (All 9 optional block fields optional + omit hint):** Cut output tokens by **`47.84%`** (`5,638` out-tokens, `$0.1517`), **but degraded spatial/structural fidelity** (dropped `alignment="indented"`/`"right"` to `"left"`, dropped `line_breaks_preserved=True` to `False`, merged `running_header` + `folio` on `dostoevsky` p. `277`, and misread `LXXXVII` as `LXXVII` on `dostoevsky` p. `299`).
  - **Arm C (Hybrid — 5 structural flags required, only 4 nullable sparse fields optional + omit hint):** Cut output tokens by `16.8%` (`8,993` out-tokens, `$0.1684`), **but still introduced layout/block regressions** (`alignment="indented"`/`"right"` dropped on `anandabai` p. `123`, `verse`/`footnote` boundary drift on `emily-dickinson` p. `218`, `+6.7%` token growth on `p. 218`).
- **Verdict (`KILLED` for schema relaxation; transport optimizations retained):** Keep `claude_clean_schema()` all-required as the invariant control for maximum spatial/structural fidelity. Retain only zero-semantics transport wins: per-book `LANTERNS_ANTHROPIC_KEY_SLOT` (`ANTHROPIC_API_KEY_2`) throughput scaling and 50%-discounted Wave-2 batched `[L01]` scanline rescue (`tier2_scanline_batch`) in `batch_runner.py`.

---

## 8. 51-Book *Life and Letters* & Severed-Header Multi-Loop Falsification (`2026-11-27`, `$0.00` Sim + `$0.1227` Canary, `D30`)

Five-loop in-memory `compile_collection_ast()` + `run_ast_validators()` + `score_collection_rubric()` evaluation across all `51` active canonical volumes before modifying `src/lanterns/`:

| Loop & Hypothesis Tested | Scope | Result & Falsified Edge Cases |
| :--- | :--- | :--- |
| **L1–L2:** Merge `editorial_bridge` containing `letter_header` into following `letter` | `51` books (`161` bridges) | **FALSIFIED NAIVE MERGE -> TIGHTENED:** Naive merge corrupted `12/161` genuine calendared missing/duplicate stubs in `eic-letters-received-vol-1..5` (`98 [Missing] -> 99`, `160 (Duplicate of 159) -> 161`) and missed `14` bridges with prior-letter commentary fused ahead of `letter_header` (`fifty-famous` `12`, `adams-jefferson` `2`) plus `1` complete signed letter mislabelled `editorial_bridge` (`bapu-mira` `#174`, `p. 222`). Pre-splitting bridge commentary + guarding against trailing `ornamental_break` and numbered follower `letter_header` reunited **`148/148` true severed headers** (`voltaire` `37`, `fifty-famous` `44`, `selected-english` `30`, `old-love-letters` `24`, `bapu-mira` `8` + `#174` rescued, `adams-jefferson` `2`, `emily-dickinson` `2`, `mill` `1`) with **`0/12` EIC false merges**. |
| **L3–L4:** Promote `letter_excerpt` with opener + closer; `$0` split of `letter_excerpt` on internal `editorial` | `51` books (`98` excerpts) | **FALSIFIED TWO TRAPS -> TIGHTENED:** (1) Allowing `postscript` (`P.S.`) without `signature`/`valediction` falsely promoted `2` mid-letter partial excerpts (`rammohun-roy-1914` pp. `294, 304`); restricting closers to `{signature, valediction}` promoted `3/3` genuine complete signed letters (`rammohun-roy-1914` pp. `301–302`, `toru-dutt` p. `348`, `nietzsche-wagner` p. `82`) with `0` false promotions. (2) Non-visual `$0` splitting of `letter_excerpt` on `editorial` tore a mislabelled cross-page quoted continuation in `nietzsche-wagner` `unit-0150` (`pp. 231–232`, `+1` warning); moved mid-unit exit splitting to Pass 2C visual adjudication + `runaway_letter_excerpt_span` validator (`2/2` true positives on `anandabai-joshee` `15p` `unit-0052` and `nietzsche-wagner` `CHAPTER II` spill `unit-0008`, `0` false alarms across `51` books). |
| **L5 + Canary:** End-to-end recompile (`12` changed, `39` byte-identical) + `lifelettersofraj00coll` 4-page JP2 canary (`pp. 501, 507, 532, 539`) | `51` books + `4` canary pages (`$0.122655`) | **ADOPTED (`0` new warnings, `0` blockers, `12/12` `EPUBCheck 5.1.0` + `tei_all.rng` green):** `gemini-4-hydrogen` on unblotted `300`-DPI JP2 assembly preserved dense Bengali conjuncts (`p. 507`), `untill (sic,)` (`p. 539`), and Bentham/Amherst correspondence (`99.5/100` preview rubric). |

---

## 9. 74-Book Cross-Page Paragraph Seam Census & Two-Stage Remediation Benchmark (`2026-11-29`, `$0.9943`, `D31`)

Reproducible scripts, seam strips, and `cost_ledger*.jsonl` preserved in gitignored `workspace/experiments/para_seam_benchmark/`:

- **100% Pixel-Verified Shelf Census (`1,172` terminal-punctuation cross-page prose joins across all `74` editions; `25/25` blind agreement):**
  - Single-page Batch extraction lacks cross-page sightlines: on the top prose block of page `N`, VLMs frequently mis-tag first-line-indented openings as `alignment="left", continues_from_prev=True` (`51.4%` false-merge rate on `claude-sonnet-5-5`, `29.3%` on `gemini-4-hydrogen`), bypassing `_is_completed_paragraph_break`.
  - Confirmed **`566 / 1,172` (`48.3%`) false paragraph merges** (`545` `INDENTED_NEW_PARA` + `21` `OTHER_BREAK` vs. `606` valid `FLUSH_CONTINUATION`) across **`65 / 74` books (`87.8%`)** spanning all 3 collections (`curr_only` `485/742 = 65.4%`, `prev_only` `10/24 = 41.7%`, `both_true` `71/406 = 17.5%`). Across all `485` pairs where `p_curr`'s final line ended short of the right margin, **`485 / 485` (`100.0%`) were false merges** (`0` genuine continuations); all `566` shelf defects were remediated in Plane-2 (`3a62029b2`).
- **3-Collection Benchmark (`seed=20261129`, `60` stratified pairs across `30` books in 3 collections + `12` full Pass-1 canary pages):**

| Candidate / Arm | Scope | Accuracy / Precision / Recall / F1 | Verdict & Binding Design Constraint |
| :--- | :--- | :--- | :--- |
| **Grayscale pixel-indent threshold** | `25` ground-truth pairs (`$0.00`) | `56.0%` acc / `100%` P / `31.2%` R (`5/16`) | **KILLED:** Gutter shadows, verso bleed-through, and reader pencil marks corrupt raw row-left pixel coordinates. |
| **`B1a–c`: `gemini-decision-1` (+ `<0.85` esc)** | `60` pairs (`3` collections) | `56.7%` (`73.3–76.7%` esc) / `25` FPs | **KILLED FOR TYPOGRAPHIC INDENTS:** `83.3%` false-positive rate on flush continuations with uncalibrated confidence (`0.854–0.986`). |
| **`B2-raw`: `gemini-3.8-flash` unaligned strips** | `60` pairs (`3` collections) | `85.0%` acc / `78.4%` P / `96.7%` R (`8` FPs) | **FALSIFIED UNALIGNED CROPS:** Recto-to-verso left-margin shifts and uncropped `running_header` lines triggered false indent calls. |
| **`B2-tight` → `B4-tight`: Rail-aligned `3.8-flash` → `4-hydrogen`** | `60` pairs (`3` collections) | **`96.7%` acc / `96.7%` P / `96.7%` R / `96.7%` F1** (`58/60`: `indian` `20/20`, `scientific` `20/20`, `world` `18/20`) | **ADOPTED (`extraction/page_seam_verifier.py`):** Width-normalized (`960px`), header-free/footnote-free strips hit **`100.0%` Stage-1 Flash recall (`30/30`)**, and Stage-2 Hydrogen confirmation on `new_paragraph` hits cut Flash FPs `5 -> 1` at half the Hydrogen call count (with footnote-ceiling + `min(ly0-80, eff_y1-240)` fixing both remaining tight-crop bbox drifts). |
| **Layer A: Tightened `extract_epistolary_v1` prompt** | `12` Pass-1 pages (`3` collections) | **`5/6` (`83.3%`) defects fixed upstream; `6/6` (`100%`) controls kept** | **ADOPTED (`$0` runtime cost):** Explicit top-block line-1 vs. line-2 left-edge comparison fixed `4/4` `claude-sonnet-5-5` and `1/2` `gemini-4-hydrogen` pages upstream with `0` false splits. |




## 10. First Gold-Standard Accuracy Baseline (`2026-12-01`, `$0.00`, `D33`)

**Setup:** The 12 exam pages were drafted from `_exam_live_v1` (`gemini-3.8-flash` / `gemini-4-hydrogen`) and checked line by line against the scans by AI reviewers (status `model_checked`, **not** `human_verified`, so every number below is provisional). About 55 corrections were made across the 12 drafts. Typical fixes: line-end hyphens left in words, `<sup>` used where a footnote callout `<fnref>` was needed, merged paragraphs, mistyped blocks, and guessed words under ink blots. Model outputs from the 2026-11-29 bake-off were re-scored on the 5 pages they share with the exam (`exam_01, 02, 07, 08, 09` ↔ bake-off `p09, p15, p11, p04, p08`) with `lanterns gold-score --predictions-dir <arm dir of <exam_id>.json wire files>`.

| Model (bake-off arm) | Pages | CER | WER | Diplomatic-char recall | Block-type acc. |
|---|---:|---:|---:|---:|---:|
| `gemini-4-carbon` (`G4`) | 5 | **0.027%** | 0.15% | 100% | 0.96 |
| `claude-opus-5-5` (`A4`) | 5 | 0.066% | 0.37% | 100% | 1.00 |
| `claude-sonnet-5-5` (`A2`) | 5 | 0.186% | 0.74% | 100% | 0.89 |
| `gemini-4-hydrogen` (`G3`) | 5 | 0.199% | 0.44% | 100% | 1.00 |
| `gemini-3.8-flash` (`G2`) | 5 | 0.398% | 0.59% | 100% | 0.96 |
| `claude-haiku-5-5` (`A1`) | 5 | 0.890% | 3.01% | **8.7%** | 0.84 |
| `gemini-3.5-flash-lite` (`G1`) | 5 | 1.647% | 2.87% | 95.7% | 0.85 |
| Drafting models (`_exam_live_v1`, biased: gold started from their output) | 12 | 0.256% | 1.00% | 100% | 0.92 |

**Findings:** (1) `claude-haiku-5-5` turned every long-`ſ` on both Newton pages into `s` (0/21 kept), so it is unfit as a Pass-1 reader for pre-1800 print. (2) The audit hybrids `H1_auto`/`H2_auto` scored identically to their base readers on these 5 pages; the audit layer made no difference here. (3) 5 pages is far too few to rank the top models: one or two words decide the order. Grow the gold set before acting on rankings. (4) For 3 pages (`exam_01`, `exam_05`, `exam_06`), the expectation files' `continues_from_prev_page` / `continues_to_next_page` (meaning "the letter carries over") disagree with the gold's Pass-1 paragraph rule (meaning "a paragraph is split across the page"); this needs reconciling.

## 11. Gold Set Grown to 39 Pages: Re-Scored Bake-Off (`2026-12-01`, `$0.00`, `D34`)

**Setup:** The 27 non-overlapping bake-off pages were added as gold-only pages, drafted (mostly from `gemini-4-hydrogen`), and checked against full-resolution scans by AI reviewers. Each reviewer had a list of every span where five other models disagreed with the draft. All 39 gold pages are `model_checked`; none is `human_verified`, so these numbers are **provisional**. The bake-off outputs were then re-scored with the D34 typesetting-neutral rules. The table uses the **29 pages every listed model completed**; RECITATION or schema failures are excluded, not scored as zero. Median page CER and the count of pages with zero character errors are shown because one catastrophic page dominates the overall CER (Flash emitted raw `<span style=…>` HTML on the Euler page, 69% CER on that page).

| Model (bake-off arm) | CER | Median page CER | Zero-error pages /29 | WER | Diplomatic-char recall | Block-type acc. | Letter starts exact | Continuations ok |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini-4-carbon` (`G4`) | **0.158%** | 0.043% | 14 | **0.63%** | 98.1% | 0.972 | 28 | **28** |
| `gemini-4-hydrogen` (`G3`) | 0.202% | **0.000%** | **16** | 0.85% | **99.6%** | **1.000** | **29** | **28** |
| `claude-opus-5-5` (`A4`) | 0.304% | 0.102% | 11 | 1.28% | 97.9% | 0.949 | 26 | 25 |
| Sonnet + Hydrogen audit (`H1_auto`) | 0.389% | 0.337% | 7 | 1.68% | 98.6% | 0.910 | 23 | 23 |
| `claude-sonnet-5-5` (`A2`) | 0.557% | 0.339% | 7 | 1.79% | 95.4% | 0.908 | 23 | 23 |
| `claude-haiku-5-5` (`A1`) | 1.088% | 0.565% | 3 | 4.04% | 89.0% | 0.787 | 19 | 20 |
| `gemini-3.8-flash` (`G2`) | 2.706% | 0.223% | 8 | 1.76% | 97.6% | 0.958 | 27 | 25 |
| Flash + Hydrogen audit (`H2_auto`) | 2.681% | 0.130% | 7 | 1.65% | 97.8% | 0.958 | 27 | 25 |
| `gemini-3.5-flash-lite` (`G1`, 28 pp.) | 7.992% | 1.555% | 3 | 9.53% | 96.3% | 0.814 | 14 | 18 |

**Findings (provisional):**
1. **Hydrogen remains the right production reader.** Carbon has the lowest overall CER, but Hydrogen has the most error-free pages, the best special-character survival and perfect block types and letter starts, at lower cost. Their gap (0.04 points CER) is within what a handful of pages can swing.
2. **Claude, ranked:** Opus is a close third on text and is the best Claude reader. Sonnet makes about 2.8× Hydrogen's character errors, keeps fewer special characters (95.4%) and misses 6 of 29 letter-start pages. The Hydrogen diff-audit lifts Sonnet's text (CER 0.557% → 0.389%, special characters 95.4% → 98.6%) but cannot fix its structure. Haiku is unfit as a Pass-1 reader: it modernizes long-s, scores 0.787 on block types, and collapsed the 26-row 1615 invoice table (38% CER on that page).
3. **The bake-off's "scan truth" was wrong in at least three places** (Hooker c/e mix-up, Colville `lieutenantis`, Aurangzeb `Bahádūr`/`Firūz`). On Hooker the Claude models were the faithful ones and Gemini Flash had silently corrected the printer. Gold built from "the best model plus patches" inherits such errors, which is why D33 requires gold checked against the scan.
4. **Biggest remaining error sources** (across models): multi-barred `f` notation (Euler), worn type in Latin astronomy tables (Newton–Cotes), table rows, Perso-Arabic footnotes (Tipu) and polytonic Greek. These are the page types to add next.

## 12. Curly-Quote Harmonization Benchmark (`2026-12-01`, `$0.00`, `D36`)

| Test | Data | Result |
|---|---|---|
| Straighten and re-curl `gemini-4-hydrogen`'s curly prose | 23,908 marks, 16 collections | **98.81%** restored; worst book 96.5% (Tagore *Glimpses* 1921) |
| Rule variant: pairing open and close marks across a block | same | 95.6% (running line-start quotes in Tipu Sultan 1811 break parity); rejected |
| Rule variant: look behind past spaces | same | 91.6% (an opening quote often follows a full stop); rejected |
| Apply to bake-off outputs on the 39 gold pages | 6 models | CER lower for every model, 0 pages worse: Sonnet 0.519→0.404%, Opus 0.297→0.170%, Hydrogen 0.208→0.160%, Carbon 0.176→0.166% |
| Corpus reach | 103 canonical runs | ≈56,600 marks changed in 100 runs; not attested (left as read): Newton–Bentley 1756, Tagore 1917 |

Side finding: the Bacon 1861 gold page (`exam_09`) had kept straight apostrophes from its draft; at full zoom the print shows the same comma shape as its commas, so they were corrected to `’`.

## 13. Letter-Boundary Checks From the Editor's Own Numbering (`2026-12-01`, `$0.00`, `D37`–`D38`)

| Signal | Corpus hits | Verdict after hand check |
|---|---:|---|
| Printed list or contents page vs. compiled letter start pages (±1 page) | 17 books aligned | Weak: chance match 0.74–0.88 in dense books; mismatches mostly non-letter entries (Notes, Index, illustrations) |
| Printed list numbers missing from compiled labels | 33 | 29 have no heading anywhere: list noise |
| Raw numbering gaps (n → n+2/n+3) | 207 | Mostly deliberate selections and EIC documents |
| Numbered heading inside the previous letter (any) | 4 | 3 were genuine enclosures, so enclosures are excluded |
| Continuity on internal units (D37, superseded) | 10 | 4–5 were internal label artefacts invisible to readers |
| **Continuity on published letters (D38)** | **8** | **6 real, 2 false (numbered items inside an EIC digest)** |

Real errors (4 books), all fixed by Plane-2 overrides and rebuilt: Voltaire XXV and LXV, Goethe–Zelter 92 (heading left in 91), Tipu Sultan CV and CLXXVIII (merged into the next letter), Blake 11 (labelled `II.`). Lesson: judge structure checks on what readers see (published letters), not on internal units; the first count (D37) overstated real errors by about 2×.

## 14. Letter-Boundary Accuracy in Unnumbered Sonnet Books (`2026-12-01`, `$0.00`)

**Setup:** 15 random pages from the letter range of each of 4 unnumbered `claude-sonnet-5-5` editions (seed 20261201): Toru Dutt 1921, Christina Rossetti 1908, Conrad vol. 2 1927, Dalhousie 1910. Each page's scan was compared with the edition's letter starts by an AI reviewer, and the disputed and two-start pages were re-checked by eye.

| Book | Letter starts in print | Found by edition | Missed | False splits |
|---|---:|---:|---:|---:|
| Toru Dutt | 5 | 5 | 0 | 0 |
| Christina Rossetti | 14 | 14 | 0 | 0 |
| Conrad vol. 2 | 12 | 12 | 0 | 0 |
| Dalhousie | 10 | 10 | 0 | 1 |
| **Total (60 pages)** | **41** | **41** | **0** | **1** |

**Findings:**
1. Boundaries in ordinary unnumbered Sonnet books are good: no missed letter in 41, and one false split. The hard-page gold set (`§11`, Sonnet exact on 23/29 pages) over-represents difficult layouts and should not be read as the shelf-wide boundary error rate.
2. The one false-split class is **dated additions to a letter in progress** (journal-style letters: an italic date, often without place or year, then an ordinary-type paragraph) split off as new letters. A sweep of Dalhousie's 20 letters that open without small capitals found 6 such splits, all confirmed on the scans and fixed by Plane-2 `forbid_unit_splits` (266 → 260 letters). The other 14 were genuine letters.
3. A yearless opening dateline alone does not identify the class: Ruskin–Norton vol. 2 has 44 such openings but a printed list of 130 letters for 135 compiled, so at most about 5 can be false splits. Candidate books to check on scans next: Ruskin–Norton vols. 1–2, Emily Dickinson 1894, Tagore *Letters to a Friend* 1928, Warren Hastings 1905.
4. Side findings (not boundaries): letter-0129 in Conrad vol. 2 has the valediction "Yours gratefully." as its sender; Rossetti letter-0153's last paragraph is typed `editorial`.
5. **Follow-up sweep of the five candidate books (`2026-12-01`, `$0.00`):** every letter that opens with a yearless dateline or with no heading at all (plain text, verse, an editorial note or a postscript) was checked against its scan: 81 suspects (Ruskin–Norton vol. 1: 6, vol. 2: 15, Dickinson: 43, Tagore: 8, Hastings: 9). 77 were genuine letters. In these books a separate letter shows a visible break (a closing before it, extra space, a new salutation), not just a new date. Three were real errors, each of a different kind from Dalhousie's dated additions: a translated poem the letter introduces ("the following translation") split off as a letter (Tagore p. 181); LETTER XV's body split from its own heading and dateline (Hastings p. 294); and postscripts the editor prints after the signature, merged with the *next* real letter, which was therefore never started (Dickinson pp. 41–42). One "continuation" verdict was rejected: Dickinson p. 240 is a separate note after a signed poem, already pinned by an earlier scan check. All fixed by Plane-2 overrides and rebuilt (Tagore 115 → 114, Hastings 60 → 59, Dickinson 160 unchanged: one false split and one missed start). Lesson: a "false start" verdict must be checked against the whole compiled letter, not just its first block. Forbidding the Dickinson split alone would have pushed a real letter out of the letters.
6. **Legacy letter maps reconciled (`2026-12-01`, `$0.00`):** 37 books carry a legacy `letter_map.json` whose `explicit_letters` are labelled `human_mapped`. In fact every entry was written by an AI check (`native-vision-*-scan-check`, `visual-audit`). All 37 active runs compile from their structure plans, so the maps are never applied. Their block ids mostly still match current text: for 3,080 of the 3,757 entries that carry a dateline (82%), it is found at or just after the listed block. Differences that were just neighbouring blocks (115) were set aside. The remaining 185 disagreements in 24 books were each judged on the scan:

   | Outcome | Count |
   |---|---:|
   | Edition right, old list wrong (consultations, commissions, invoices, journals, lists, `[Missing]` stubs, quoted extracts, cross-references counted as letters) | ~160 |
   | Edition wrong, now fixed: false letters | 13 |
   | Edition wrong, now fixed: missed letters | 4 |
   | Judgement calls left as they are (numbered letters printed "enclosed in the above", kept as enclosures; an unnumbered second note with its own greeting and signature; an epigraph at a letter's head) | ~8 |

   The 17 fixes, all Plane-2 overrides in 9 books:
   - False letters: five closing verse quotations in *Letters from Famous People*; two quoted passages in the two Dostoevsky books; Poirson's note quoted inside a Hugo letter; two digest abstracts and a second consultation in EIC vols. 2–3; continuations after a plate in Bapu–Mira and Toru Dutt.
   - Dated additions: EIC No. 251 "kept till the 10th March", and No. 358, which was split in three.
   - Missed letters: EIC No. 291 and No. 346, printed in full but classed as documents, and two Bapu postcards merged into the editor's narrative.

   Lesson: a forbidden split joins the *preceding unit*, whatever its kind. After a plate the preceding unit is the plate's apparatus, so the plate must be kept in the letter as well. Every repair was checked as a whole compiled letter after the rebuild.

## 15. What a Hydrogen Re-read of the Sonnet Shelf Would Buy (`2026-12-01`, `$0.00`)

**Question:** 79 books (25,866 pages) were read by `claude-sonnet-5-5`. How much better would a `gemini-4-hydrogen` re-read make them, and what would it cost?

**1. The gold set cannot answer this fairly.** 29 of its 39 pages were drafted from a Hydrogen reading (25 from the bake-off arm `G3` itself) and then checked by Opus. Any Hydrogen slip the checker missed counts as correct, so Hydrogen's gold CER is flattering. Re-scored with D36 quote harmonization applied, on the 30 pages all arms completed, the raw figures are:

| Reader | Char errors | CER |
|---|---:|---:|
| Sonnet | 213 | 0.43% |
| Sonnet + Hydrogen diff-audit | 132 | 0.26% |
| Hydrogen | 80 | 0.16% |

On the only 3 such pages drafted from another model, Sonnet (9) and Hydrogen (10) are level. Lesson: gold pages used to compare models must not be drafted from one of the compared models. Future gold growth should draft from a model outside the comparison, or adjudicate disagreements instead.

**2. The fair measure is the bake-off's scan-adjudicated disagreement ledger** (`_bakeoff_epistolary_models_20261129/adjudication_ledger.json`, 64 clusters on 32 hard pages; each disagreement was judged on the scan, independent of who drafted what):

| Reader | Serious (S0+S1) | Minor (S2) |
|---|---:|---:|
| Sonnet | 16 | 10 |
| Sonnet + Hydrogen diff-audit (H1) | 13 | 7 |
| Hydrogen | 2 | 7 |

The diff-audit fixes only 3 of Sonnet's 16 serious errors: Arabic-script placeholders, transliteration slips and table fractions. The rest are page structure, which a text audit does not touch: paragraph seams across pages (3), footnotes merged into one block (2), letter starts (2), a dropped header, plus word and number slips. **A full re-read, not an audit, is what removes them.**

**3. How much of that risk the Sonnet shelf carries.** Measured from the current readings:
- No Sonnet book has medial long-s, and none uses Arabic or Indic script beyond Toru Dutt. Sonnet's worst panel failures (long-s collapse, `[Arabic]` placeholders) are therefore largely absent. The two `[Persian]`/`[Greek]` brackets found are printed text.
- 21 books (7,368 pages) carry the features where Sonnet's serious errors clustered: Greek (Cicero ×4, Fronto ×2, Augustine ×2, Julian, Synesius, Plato, Horace, Ruskin–Norton), dense footnotes (EIC vols 3–6), tables (Rossetti, R. C. Dutt), Indic (Toru Dutt). The other 58 books (18,498 pages) are mostly 19th–20th-century English prose, where the panel shows Sonnet close to Hydrogen.
- Letter boundaries on ordinary Sonnet books were already measured as good (§14: 41/41 starts on random pages).

**4. Cost at Hydrogen's actual batch rate on this shelf** (16 canonical Hydrogen runs: $0.0087–$0.0145 per page, about $0.0124 on average):

| Scope | Pages | Estimate |
|---|---:|---:|
| 21 risk-flagged books | 7,368 | ≈ $91 |
| All 79 Sonnet books | 25,866 | ≈ $320 |

Re-reads must rebase Plane-2 anchors (`BoundaryAnchor` rebasing exists). They never overwrite `p1_proofed`/`verified` pages.

**5. Open question.** The 16 → 2 gap was measured on deliberately hard pages, so the gain on these 21 books is unmeasured. A pilot would measure it: Hydrogen batch re-reads of 60 random pages from the flagged books (about $0.75), with Sonnet–Hydrogen disagreements adjudicated on the scans at $0. Run in §16: on these books there is no gain.

## 16. Hydrogen Re-read Pilot on the Risk-Flagged Sonnet Books (`2026-12-01`, `$0.96`)

**Question:** do the 21 risk-flagged Sonnet books of §15 get better if Hydrogen re-reads them?

**Method:**
- **Sample:** 60 pages drawn at random (seed `20261201`) from the 6,856 Sonnet-read pages of the 21 books that hold at least two content blocks.
- **Re-read:** `gemini/gemini-4-hydrogen` re-read the sample in batch, as `--kind experiment` runs `pilot-hydrogen-20261201` with a per-book cost ceiling. 59 pages came back; one Cicero page hit its ceiling and failed closed.
- **Comparison:** each page was compared with the canonical Sonnet reading word by word, ignoring whitespace and quote shape.
- **Judging:** 555 disagreements came out. The 215 that differ only in inline style were not judged; most are small caps on numerals. Six reviewers judged the other 340 on the scans, blind to which reader was which.
- **Artifact removed:** 30 apparent "lost footnote numbers" were a schema artifact, not errors. Hydrogen keeps the number in `note_label`, not inline, so they are counted as equal.

**Result (59 pages, 20,790 words):**

| | Serious | Minor |
|---|---:|---:|
| Sonnet wrong | 9 (on 7 pages) | 81 |
| Hydrogen wrong | 12 (11 distinct, on 11 pages) | 60 |
| Both wrong | 1 | 6 |
| Equivalent | 171 | — |

**1. No net gain.** On these books Hydrogen is no better on serious errors (Sonnet 9, Hydrogen 12). The 16 → 2 gap of §15 came from features this shelf lacks (long-s, Arabic script, page seams), so it does not transfer here.

**2. The two readers fail differently:**
- **Sonnet:** Greek accents and breathings (3); old-style figure 1 read as the letter i (3); a misspelt name and a wrong diacritic; a wrong fraction. Two footnotes run into one block were first scored serious too. They are minor: the compiler already publishes notes printed side by side as separate notes, by their own labels (see the sweep below).
- **Hydrogen:** it silently drops or changes words.
  - Dropped: "one", "not" (reversing the sense), "regard to", "my", "iterum".
  - Changed: was → is; flattering → flattening.
  - Other: running-header dates promoted into the text as margin notes (2); an index cross-reference moved to the page foot.

  These dropped words are the most dangerous failure seen in either reader, because nothing in the text looks wrong.

**3. Every serious error by either reader showed up as a disagreement.**
- All 22 were in the word-level class, which is 61 of the 555 hunks (about one per page).
- A second reading is therefore worth paying for only as a cross-check: read twice, then judge the word-level disagreements on the scan. Replacing one reading with the other gains nothing.
- A merged reading of these 59 pages, with only those 61 hunks judged, has 1 known serious error instead of 9 or 12.

**4. Cost was higher than estimated:** $0.0162 per page against §15's $0.0124 shelf average, since these pages are denser. At that rate:
- the 21 books would cost ≈ $120 to read a second time;
- all 79 Sonnet books ≈ $420.

**Rate estimate:** Sonnet leaves about 0.15 serious errors per page on these books, roughly 1,100 across the 7,368 pages. The sample is small (9 errors), so read that as an order of magnitude.

**Decision:** no wholesale Hydrogen re-read. The 10 serious errors this found in the published editions (Sonnet's 9 plus the shared one) were then checked against the corrected editions:
- 4 had already been fixed by earlier corrections: the Fronto Greek and the three Cicero Greek slips.
- 1 sits on a duplicate photographed leaf that the edition already drops.
- The other 5 were confirmed on the scan and fixed as `corrections/z_reread_pilot.json` in 4 books. A sixth correction there splits the Augustine footnote block. It is cosmetic, as explained below.

The pilot's "old-style figure 1 read as i" error then led to a sweep of all four Cicero volumes. Letter references use Arabic numbers, as in "(A XIV, 21)", so a lone i there is always a 1. The sweep fixed 14 more (letter references and datelines, one spot-checked on the scan), for 20 corrections in 7 books in all. The rebuilds also landed the pending D36 curly-quote repair in these books. Artifacts: `workspace/experiments/<book>/pilot-hydrogen-20261201/` (gitignored).

**Merged-footnote sweep: no reader-visible defect.**
- *Hypothesis:* the side-by-side footnote merge (Augustine p. 436) was a shelf-wide defect.
- *What was found:* a search for footnote blocks opening two or more labelled notes found 81 such blocks in 8 books, 68 of them in Augustine. All 81 were confirmed on the scans as separate printed notes.
- *What it showed:* rebuilding with the blocks split left every published footnote identical, in id, label and text. The compiler already splits a block's notes by their inline labels. Because a check for these blocks would warn only about correct output, none was added.
- *What was kept:* the splits, as `corrections/z_split_merged_footnotes.json`. They make the stored page blocks match the print, which proofreaders see, and change nothing for readers. The rebuilds also landed the D36 quote repair in those books.


## 17. Dropped-Word Check on the Hydrogen Shelf (`2026-12-02`, `$0.85`)

**Question:** §16 found that Hydrogen sometimes drops or changes words without leaving a trace. How often does that happen in the 16 Hydrogen-read books (5,866 pages)?

**Method:**
- **Sample:** 60 pages drawn at random (seed `20261202`) from the 16 books. Each book's share is proportional to its page count.
- **Second reader:** `anthropic/claude-sonnet-5-5` read the pages in batch, as experiment run `pilot-sonnet-20261202`. All 60 came back from Sonnet itself; no fallback was used.
- **Comparison:** the Sonnet reading was set against the *published* text, with all Plane-2 corrections applied, word by word. Before comparing, the script ignored punctuation, case, quote shape, inline tags and footnote labels kept in `note_label`. It also treated long-s as s, and an f misread for a long-s as the same letter. That left 101 word-level disagreements on 32 pages; the other 28 pages agreed word for word. Long-s alone accounted for 85 more disagreements, all of them on the 1845 Constable pages.
- **Judging:** four reviewers judged all 101 on the scans. They saw the readings as A and B, with the order shuffled on each page. Every error charged to Hydrogen was then checked on the scan again.

**Result (60 pages, 16,404 words):**

| | Serious | Minor |
|---|---:|---:|
| Sonnet wrong | 24 | 28 |
| Hydrogen wrong | 3 | 7 |
| Both wrong | 0 | 1 |
| Equivalent | 38 | — |

The reviewers marked three disagreements on Tipu pages "both wrong / serious"; above they count as Sonnet errors, since Sonnet's reading was wrong in all three. Two were wrong for Hydrogen only because the comparison repeated a footnote label that the edition stores separately. The third is also counted under Hydrogen: one Persian word printed مُلبّب was read as ملّب.

**1. Hydrogen makes about one serious error for every eight of Sonnet's on these books:** 3 on 60 pages, or ≈ 0.05 per page, which is ≈ 300 across the shelf. That is an order-of-magnitude estimate from a small sample.

**2. The Hydrogen errors are all of one kind: words that look plausible but were changed.**
- A changed word: "ſo exceedingly well" was read as "exceeding".
- **A normalised name.** The 1913 Michelangelo translation prints "Lionardo" throughout, including "Lionardo da Vinci". Hydrogen wrote "Leonardo" in 18 places: letter headings, a running header, a salutation and two footnotes. Pass 2 then copied the wrong spelling into the recipients of 13 letters. All 18 were checked on the scans.
- **Silently corrected printer's errors.** The print has "princibles", "Nollekins" and "sufficent", and Hydrogen modernised all three. That breaks diplomatic fidelity, though no reader is misled.

**3. Sonnet is the weaker reader on this shelf.** It replaced Persian and Arabic words with `[unclear]` 12 times, and dropped or changed diacritics, such as the macron in Gūjarát, the circumflex in Ghûlâm and the dot in ṇ. It also dropped a signature and a facsimile caption. Sonnet did keep the printer's errors that Hydrogen had corrected.

**4. As in §16, every Hydrogen error surfaced as a word-level disagreement.** Reading twice and judging only the disagreements remains the cheapest way to catch errors that leave no trace in the text. At $0.014 per page, cross-reading the whole Hydrogen shelf would cost ≈ $83.

**Decision:** no shelf-wide cross-read for now.
- **Fixed:** the 6 confirmed misreads and all 18 "Lionardo" places, as `corrections/zz_hydrogen_check.json` in 5 books. The 13 recipients were fixed as Michelangelo `structure_overrides.json` entries.
- **Unchanged:** letter boundaries in all 5 books. The rebuilds also landed the pending D36 curly-quote repair.
- **Open question:** the name normalisation suggests a cheap targeted check. Compare each recipient or heading name with the salutation or body spelling of the same name in that letter. That check is not yet built.

---

## 18. Historical Diaries Wave 1 + Fugger 5-Vector Cross-Family Pixel Audit & Failure Ledger (`2026-12-04`, `D41`)

**Setup:** Across `6` newly digitized `claude-sonnet-5-5` Batch volumes (`2,548` PDF leaves: `nelson-last-diary-1917`, `william-allingham-diary-1907`, `caroline-fox-journals-1882`, `russell-diary-india-vol1-1860`, `gideon-welles-diary-vol1-1911`, and `fugger-news-letters-second-series-1926`), five specialist reviewers (`@audit-boundaries`, `@audit-apparatus`, `@audit-layout` on `gemini-4-hydrogen`, `@audit-glyphs` on `gemini-4-neon`, and `@audit-philology` on `claude-opus-5-5`) plus `@coordinator` (`gemini-4-carbon`) audited `130+` full-resolution `.png` scan leaves alongside whole-book IA OCR-witness divergence and `125`-book shelf simulations.

| Failure Pattern Observed | Upstream Stage & Root Cause | Empirical Reach | Strict Triage Verdict (`D41`) |
|---|---|---|---|
| **Non-`table_row` wire `cells` text wipe (`empty_content_block`)** | `extraction/normalize.py:_normalize_cells` dropped `raw["cells"]` when `type != "table_row"` before checking `text == ""` | **`3` collections / `3` books / `41` blocks** (`Allingham` `8`, `Ruskin` `23`, `Seneca Vol. 2` `10`) | **Bucket A (`P-01` landed):** Synthesize space-joined `tagged_text` from `raw["cells"]` when `text == ""` on non-`table_row` blocks (`0` `table_column_mismatch` regressions). |
| **TEI P5 `tei_all.rng` failure on plate `<unclear>`** | `renderers/render_markdown_tei.py:390` placed `<unclear>` (`model.pPart.transcriptional`) inside `<figDesc>` (`macro.limitedContent`) | **`1 / 796` shelf `<figDesc>`** (`Fugger` p. `141` Campion engraving `<unclear>occisus</unclear>`) | **Bucket A (`P-02` landed — Always-True TEI Standards Invariant):** Emit `<figDesc>{fallback}</figDesc><ab>{inner}</ab>` when `<unclear>` is present (`+1` branch, `110 <= 115`). |
| **Mid-sentence unit splits across bound-in plates** | `extraction/structure_pass.py` omitted `"imprint"`/`"ornamental_break"` on plate apparatus, rejected `continues_from_prev` tails carrying inherited `date_iso` (`date_raw=None`), and skipped tails mistyped `editorial_bridge`/`narrative`/`document` | **`4` collections / `13` books / `35` torn units** (`100.0%` precision across all `125` runs; `0` signed-letter false merges) | **Bucket A (`P-03` landed):** Reunited automatically at `$0` compile time via `coalesce_phantom_plan_units`; `4` non-`continues_from_prev` indented post-plate paragraphs handled in Plane-2 `forbid_unit_splits`. |
| **`StructuralUnit.date_iso` vs. `LetterUnit` drift** | `epistolary/structure_compile.py:532` populated `StructuralUnit.date_iso` prior to `eff_date_iso` (`parse_explicit_date_iso`) | Structural AST contract (`Fugger` `#639` p. `439`) | **Bucket A (`P-04` landed, `+0` branches):** Sync `StructuralUnit.date_iso` with `eff_date_iso`. |
| **Semicolon `authors` & interrogative `"X to Y ?"` headers** | `core/display_text.py` left `;` unsplit inside `authors` items and accepted `?`/`!` in `is_valid_header_person_fragment` | `4` books (`Fugger`, `Clara Schumann` ×2, `Nietzsche`); `1 / 125` books with `?` (`Fugger` `#137`) | **Bucket A (`P-05` landed, `0` shelf regressions)** + Plane-2 `senders/recipients: []` overrides for Fugger's non-interrogative editorial `"X to Y"` headlines. |
| **TEI `diaryEntry` dropping validated `date_iso`** | `renderers/render_markdown_tei.py` omitted `<correspDesc>` per `D40` without emitting `@when` inside `<div type="diaryEntry">` | **`10 / 10` diary volumes (`~4,000+` `diaryEntry` divs)** | **Bucket A (`P-06` landed — Always-True TEI Data Conservation):** Prepend `<dateline><date when="..."/></dateline>` (`render_markdown_tei.py <= 115` branches). |
| **Large-bbox silent VLM paragraph truncation** | `claude-sonnet-5-5` Batch emitted `bbox=[48,175,855,935]` (`76%` height) with `77` chars on `Fox` p. `385` (`ocr=2569`, `delta=-2337`) | **`1 / 2,548` pages (`0.039%`)**; `11/12` other low-density bbox flags had `ext ≈ ocr` | **Plane-2 (`split_block` `10` paragraphs); deferred from `src/lanterns/`** until `>= 3` collections confirm joint `(bbox_density_collapse ∧ ocr_witness_drop)` threshold. |
| **Mirrored blank-verso ink show-through** | VLM mentally flipped faint mirror-reversed bleed-through on blank tissue/verso leaves (`ocr=0`, `Welles` pp. `20, 22, 60, 632`) | Flagged `4/4` (`100%`) by existing `_check_duplicate_page_showthrough` (`jaccard >= 0.60`) | **Plane-2 (`drop_residue` `29` blocks):** Existing validator caught `100%` of cases without false positives. |
| **Unruled multi-page two-tier footnote (`MY FRIEND MR. B.`) & uncalled post-letter notes** | `Fox` pp. `382–384` terminal period blocked `_page_has_dual_open_streams`; `Fugger` `122` uncalled post-letter historical notes typed `footnote` | `1` book each (`Fox` `25` blocks; `Fugger` `123` blocks) | **Plane-2 (`set_type` -> `footnote` / `editorial`):** Eliminated `56/56` false `[Unlinked note]` orphans and healed `6` cross-page editorial continuations. |
| **Yearless chapter-run diary dates (`Jan. 7th.—`)** | `Russell` Vol. I prints `"1858–9"` on title page only, omitting years from `15/24` chapter & running headers (`64/113` entries) | `1` book (`Russell`; `Welles`, `Fox`, `Allingham`, `Nelson` print running-header/entry years) | **Plane-2 (`structure_overrides.json`) now;** cross-chapter monotonic month/day carry-forward logged for future `>= 3`-diary benchmark. |

---

## 19. Qwen 4 / 3.8 / 3.7 Archival & Modern English Diaries/Letters Benchmark (`2026-12-04`, `$2.42`)

**Question:** Can QwenCloud's latest multimodal models (`qwen4-max`, `qwen4-35b-a3b`, `qwen3.8-max`, `qwen3.8-flash`, plus `qwen3.7-plus`/`qwen3.7-flash` for comparison; `qwen3.7-max` confirmed pure-text only) serve as a low-cost Pass-1 reader for bulk digitization of modern English PD letters and diaries?

**Setup (Plane 3a isolated, official Singapore endpoint `ap-southeast-1.maas.qwencloudapi.com`, `vl_high_resolution_images=True`, `json_schema` on `page_extract_wire.schema.json`, explicit `ephemeral` prefix caching on Qwen 4):**
1. **Part A — 32-Page All-Era Gold Bake-Off (`workspace/experiments/_qwen_bakeoff_20261204/`, `8` arms × `32` pages = `256` calls, `$1.93`):** Scored head-to-head against all `7` existing Nov 29 baseline arms (`§11`) via `lanterns.validation.gold_standard.score_gold_set()`, stratified by Modern English PD (`8p`), Archaic/Long-s (`8p`), Diacritics/Polyglot/Classical (`12p`), and Tables/Footnotes/Degraded (`4p`).
2. **Part B — Broad 14-Book Modern English Diaries & Letters Eval (`workspace/experiments/_qwen_modern_en_broad_20261204/`, `3` arms × `56` pages = `168` calls, `$0.49`):** `4` random body pages (`seed=20261204`) from each of `6` diaries (`Thoreau 1906`, `Emerson 1909`, `Welles 1911`, `Allingham 1907`, `Caroline Fox 1882`, `Russell India 1860`), `6` modern English letter books (`Adams–Jefferson 1925`, `Dickinson 1894`, `Carlyle–Welsh 1909`, `Emma Darwin 1915`, `Conrad 1927`, `Rossetti 1908`) diffed word-by-word against canonical runs (`14,268` words), plus `2` unseen books (`Edward Lear 1909`, `Clara Schumann 1913`), with key disagreements pixel-verified on 300-DPI scan PNGs.

| Arm (`ap-southeast-1` RT) | 32p OK | All-32p CER | Modern EN (8p) CER | Broad 48p Hunks (`14,268`w) | Broad 48p Confirmed Errors | Est. `350p` Book (RT) | Verdict |
| :--- | :---: | ---: | ---: | ---: | :--- | ---: | :--- |
| **`qwen4-max` (no-think)** | `32/32` | `0.724%` | **`0.055%`** | **`17` (`1.19/1kW`, `0` drops)** | **`0` confirmed** (`13` hdr dates, `2` `<fnref>`, `2` broken-type fixes) | **`$2.58`** | **ADOPTABLE FOR MODERN ENGLISH PD:** Half the cost of Hydrogen/Sonnet Batch, real-time, `0` word errors across 12 books; preserves puns (`a Neasel`), brackets (`N[ewcastle]`), dialect, and printer typos. |
| **`qwen4-max` (thinking=low)** | `32/32` | **`0.456%`** | **`0.039%`** | — | — | `$7.50` | Beat `claude-sonnet-5-5` (`0.519%`) on all-32p panel, but real-time SG cost exceeds Hydrogen Batch (`~$4.35`) and confused `ſ -> f` on 16c Scots (`Colville`). Useful as cross-family peer/fallback. |
| **`qwen3.8-flash` (no-think)** | `32/32` | `1.145%` | **`0.079%`** | `34` (`2.38/1kW`, `0` drops) | `~24` (`11` `s->f` on 1860 Russell p. 58; `7` comma-spaces on Fox p. 69; `2` `<span>` leaks on Rossetti p. 91; `~5` typos) | **`$0.33`** | **GATED EXPERIMENTAL ONLY:** `19/24` zero-diff letter pages at 1/15th cost, but requires deterministic anomaly gate (`<span`, `s->f`, missing space) before bulk use; avoid on 1860s/worn serif print. |
| **`qwen4-35b-a3b` (no-think)** | `32/32` | `1.271%` | `0.158%` | `161` (`11.28/1kW`, `2` drops) | **Severe prompt-induced `ſ` hallucination** on 3 books (`Emerson`, `Allingham`, `Conrad`) + modernized `Leipsic -> Leipzig` | `$0.17` | **DISQUALIFIED:** Even with `enable_thinking=False`, hallucinates medial `ſ` onto 1907–1927 modern print; with `enable_thinking=True`, modern EN CER quadrupled to `0.639%`. |
| **`qwen3.8-max` / `3.7-plus` / `3.7-flash`** | `32` / `31` / `22` | `1.06%` / `0.94%` / `1.20%` | `0.095%` / `0.197%` / `0.112%` | — | `3.7-flash` failed JSON/schema on `10/32` pages; `3.8-max` pricier and worse than `qwen4-max` | `$1.35`–`$6.00` | **DISQUALIFIED / SUPERSEDED:** All outperformed by `qwen4-max` or `qwen3.8-flash`. |

**API & Structural Takeaways:** (1) All Qwen 4 & 3.8 arms achieved `100%` (`360/360`) `json_schema` compliance on `page_extract_wire.schema.json` (resolving the Nov 16 `§1` structured-output failure). (2) `vl_high_resolution_images=True` works on Qwen 4 as well as Qwen 3.8/3.7; Singapore Batch (50% off) for vision currently covers `qwen4-35b-a3b`, `qwen3.8-max`, and `qwen3.7-plus` (not `qwen4-max` or `qwen3.8-flash`). (3) Keep `gemini-4-hydrogen` / `claude-sonnet-5-5` for pre-1800 print, medial `ſ`, Indic/Hunterian/Bengali/Perso-Arabic/Greek scripts, and dense multi-column tables.
