"""Adversarial tests for cross-page footnotes, resetting symbols, dual projection, and 100% block conservation."""

from __future__ import annotations

from lanterns.core.models import CollectionAST, PageIR, ValidationFinding
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.validation.rubric import score_collection_rubric
from lanterns.validation.validators import run_ast_validators
from tests.conftest import make_block, make_page


def _compile_pages(pages: list[PageIR], *, book_id: str = "fn-test") -> CollectionAST:
    return compile_collection_ast(
        pages,
        book_id=book_id,
        title="Footnote Apparatus Test",
        active_run_id="exp-fn",
    )


def _run_validators(ast: CollectionAST) -> list[ValidationFinding]:
    return run_ast_validators(ast)


class TestFootnotesAndCompiler:
    def test_cross_page_split_footnote_stitching(self) -> None:
        pages = [
            make_page(
                10,
                [
                    make_block("p0010-b0001", 10, "letter_header", "Epistle 12.", epistolary_transition="starts_new_letter"),
                    make_block("p0010-b0002", 10, "body", "Erasmus wrote from Louvain<sup>1</sup> to Bishop Fisher."),
                    make_block(
                        "p0010-b0003",
                        10,
                        "footnote",
                        "<sup>1</sup> See Allen, <i>Opus Epistolarum</i>, vol. iii, where the manuscript breaks-",
                        note_label="1",
                        continues_to_next=True,
                    ),
                ],
                printed_folio="10",
            ),
            make_page(
                11,
                [
                    make_block("p0011-b0001", 11, "body", "He remained there until autumn."),
                    make_block("p0011-b0002", 11, "signature", "ERASMUS.", alignment="right"),
                    make_block(
                        "p0011-b0003",
                        11,
                        "footnote",
                        "off after folio 48v and resumes in the Basel codex.",
                        note_label=None,
                        continues_from_prev=True,
                    ),
                ],
                printed_folio="11",
            ),
        ]
        ast = _compile_pages(pages)
        assert len(ast.footnotes) == 1
        fn = next(iter(ast.footnotes.values()))
        assert fn.origin_page == 10
        assert "Basel codex" in fn.plain_text
        assert "p0010-b0003" in fn.block_ids
        assert "p0011-b0003" in fn.block_ids
        assert fn.is_orphan is False

    def test_per_page_resetting_symbols_and_dual_footnote_projection(self) -> None:
        # Both page 5 (Letter 1) and page 6 (Letter 2) reuse '*' and '†' inside the SAME chapter!
        pages = [
            make_page(
                5,
                [
                    make_block("p0005-b0001", 5, "heading", "CHAPTER I.", heading_level=1),
                    make_block("p0005-b0002", 5, "letter_header", "Letter I.", epistolary_transition="starts_new_letter"),
                    make_block(
                        "p0005-b0003",
                        5,
                        "body",
                        "First letter cites star<sup>*</sup> and dagger<sup>†</sup>.",
                    ),
                    make_block("p0005-b0004", 5, "signature", "NEWTON.", alignment="right"),
                    make_block("p0005-b0005", 5, "footnote", "* Page 5 star note.", note_label="*"),
                    make_block("p0005-b0006", 5, "footnote", "† Page 5 dagger note.", note_label="†"),
                ],
                printed_folio="5",
            ),
            make_page(
                6,
                [
                    make_block("p0006-b0001", 6, "letter_header", "Letter II.", epistolary_transition="starts_new_letter"),
                    make_block(
                        "p0006-b0002",
                        6,
                        "body",
                        "Second letter also cites resetting star<sup>*</sup> and variant<sup>a</sup>.",
                    ),
                    make_block("p0006-b0003", 6, "signature", "BENTLEY.", alignment="right"),
                    make_block("p0006-b0004", 6, "footnote", "* Page 6 star note (distinct!).", note_label="*"),
                    make_block("p0006-b0005", 6, "footnote", "a Textual variant in MS.", note_label="a"),
                ],
                printed_folio="6",
            ),
        ]
        ast = _compile_pages(pages)
        assert len(ast.footnotes) == 4, f"Expected 4 distinct footnotes without symbol collision, got {len(ast.footnotes)}"
        assert len(ast.letters) == 2

        l1_fns = [ast.footnotes[fid] for fid in ast.letters[0].footnote_ids]
        l2_fns = [ast.footnotes[fid] for fid in ast.letters[1].footnote_ids]

        # Standalone Letter 1 gets ONLY page 5 notes; Standalone Letter 2 gets ONLY page 6 notes
        assert len(l1_fns) == 2
        assert len(l2_fns) == 2
        assert set(ast.letters[0].footnote_ids).isdisjoint(set(ast.letters[1].footnote_ids))
        assert any("Page 5 star note" in f.plain_text for f in l1_fns)
        assert any("Page 6 star note" in f.plain_text for f in l2_fns)

        # Complete Book Chapter gets ALL 4 footnotes in order!
        chapter = next(s for s in ast.sections if s.kind == "chapter")
        assert len(chapter.footnote_ids) == 4
        assert chapter.footnote_ids[:2] == ast.letters[0].footnote_ids
        assert chapter.footnote_ids[2:] == ast.letters[1].footnote_ids

    def test_orphan_footnote_preserved_and_flagged_not_dropped(self) -> None:
        page = make_page(
            8,
            [
                make_block("p0008-b0001", 8, "letter_header", "Letter III.", epistolary_transition="starts_new_letter"),
                make_block("p0008-b0002", 8, "body", "Body text where OCR missed superscript marker."),
                make_block("p0008-b0003", 8, "signature", "G.", alignment="right"),
                make_block("p0008-b0004", 8, "footnote", "‡ Orphan note at foot of page 8.", note_label="‡"),
            ],
            printed_folio="8",
        )
        ast = _compile_pages([page])
        assert len(ast.footnotes) == 1
        fn = next(iter(ast.footnotes.values()))
        assert fn.is_orphan is True
        # Must still be attached to section apparatus so zero printed words vanish!
        assert any(fn.footnote_id in sec.footnote_ids for sec in ast.sections)
        findings = ast.findings or _run_validators(ast)
        assert any("footnote" in f.code or "orphan" in f.code or "unlinked" in f.code for f in findings)

    def test_failed_closed_page_records_unavailable_page_and_blocks_provenance(self) -> None:
        pages = [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "body", "Opening page."),
                ],
                printed_folio="1",
            ),
            make_page(2, [], printed_folio=None, failed_closed=True, failure_reason="Persistent RECITATION across all 3 tiers"),
        ]
        ast = _compile_pages(pages)
        all_unavail = [p for sec in ast.sections for p in sec.unavailable_pages]
        assert 2 in all_unavail
        rubric = ast.rubric or score_collection_rubric(ast)
        assert rubric.provenance_tier == "blocked"

    def test_source_block_coverage_validator_catches_single_dropped_block(self) -> None:
        page = make_page(
            3,
            [
                make_block("p0003-b0001", 3, "editorial", "Biographical bridge paragraph that MUST NOT be dropped."),
                make_block("p0003-b0002", 3, "salutation", "Dear Zelter,", epistolary_transition="starts_new_letter"),
                make_block("p0003-b0003", 3, "body", "Your setting of the poem arrived safely."),
                make_block("p0003-b0004", 3, "signature", "GOETHE", alignment="right"),
            ],
            printed_folio="3",
        )
        ast = _compile_pages([page])
        # Verify intact AST has 0 coverage blockers
        clean_findings = _run_validators(ast)
        assert not any(f.severity == "blocker" and "coverage" in f.code for f in clean_findings)

        # Adversarially drop the editorial block from BookSection.items!
        corrupted = ast.model_copy(deep=True)
        for sec in corrupted.sections:
            sec.items = [it for it in sec.items if it.kind != "blocks"]

        findings = _run_validators(corrupted)
        blockers = [f for f in findings if f.severity == "blocker" and ("coverage" in f.code or "p0003-b0001" in f.message)]
        assert len(blockers) >= 1, f"Expected blocker when editorial block dropped, got: {findings}"

    def test_bare_inline_symbol_callout_and_postscript_initialed_signature(self) -> None:
        # Regression A-04 (Napoleon p.33): full-height inline asterisk 'Chiapé*' without <sup>*</sup>
        # and spaced '; * ' callouts when page has matching footnote note_label='*' MUST link cleanly!
        nap_page = make_page(
            33,
            [
                make_block("p0033-b0001", 33, "letter_header", "[20.] Napoleon to Joseph.", epistolary_transition="starts_new_letter"),
                make_block("p0033-b0002", 33, "body", "Chiapé* is to join the army of the Alps."),
                make_block("p0033-b0003", 33, "footnote", "* Afterwards Director-General of the Telegraph.", note_label="*"),
            ],
            printed_folio="25",
        )
        ast_nap = _compile_pages([nap_page], book_id="napoleon-inline-sym")
        assert len(ast_nap.footnotes) == 1
        fn = next(iter(ast_nap.footnotes.values()))
        assert fn.is_orphan is False, "Bare word-attached 'Chiapé*' failed to link to same-page '*' footnote!"
        assert fn.footnote_id in ast_nap.letters[0].footnote_ids

        from lanterns.extraction.normalize import normalize_wire_to_page_ir

        spaced_page = normalize_wire_to_page_ir(
            {
                "printed_folio": "312",
                "blocks": [
                    {"type": "body", "bbox": [100, 100, 900, 200], "text": "“Therefore, let us have faith in our stellar friendship; * even though doomed.”"},
                    {"type": "footnote", "bbox": [100, 220, 900, 260], "text": "* From Joyful Wisdom.", "note_label": "*"},
                ],
            },
            page_number=336,
        )
        ast_spaced = _compile_pages([spaced_page], book_id="spaced-star-sym")
        assert len(ast_spaced.footnotes) == 1
        assert next(iter(ast_spaced.footnotes.values())).is_orphan is False

        # Regression A-03 (Bapu-Mira p.26): letter with main signature 'Bapu' + postscript + initialed 'B.'
        # must NOT trigger false `multiple_signatures_without_enclosure` warning!
        bapu_page = make_page(
            26,
            [
                make_block("p0026-b0001", 26, "letter_header", "7", epistolary_transition="starts_new_letter"),
                make_block("p0026-b0002", 26, "body", "You cannot complain of any brevity about this letter."),
                make_block("p0026-b0003", 26, "signature", "<sc>Bapu</sc>", alignment="right"),
                make_block("p0026-b0004", 26, "postscript", "I was uncertain about Rolland's passage."),
                make_block("p0026-b0005", 26, "signature", "B.", alignment="right"),
            ],
            printed_folio="16",
        )
        ast_bapu = _compile_pages([bapu_page], book_id="bapu-ps-sig")
        bapu_findings = _run_validators(ast_bapu)
        assert not any(f.code == "multiple_signatures_without_enclosure" for f in bapu_findings), (
            f"Initialed postscript signature falsely triggered multiple_signatures_without_enclosure: {bapu_findings}"
        )

    def test_same_page_multiparagraph_footnote_and_toc_legend_asterisk(self) -> None:
        toc_page = make_page(
            12,
            [
                make_block("p0012-b0001", 12, "toc_entry", "<sc>xvi.</sc><sup>*</sup><sc>Letters on Henry George</sc> . . 213"),
                make_block("p0012-b0002", 12, "editorial", "The articles marked with (*) were prohibited."),
            ],
            printed_folio="viii",
        )
        body_page = make_page(
            45,
            [
                make_block("p0045-b0001", 45, "letter_header", "X", epistolary_transition="starts_new_letter"),
                make_block("p0045-b0002", 45, "body", "People who take alcoholic drink<sup>*</sup> every day."),
                make_block("p0045-b0003", 45, "footnote", "* First paragraph of note.", note_label="*"),
                make_block("p0045-b0004", 45, "footnote", "Second paragraph of the same note.", note_label=None),
            ],
            printed_folio="33",
        )
        ast = _compile_pages([toc_page, body_page], book_id="multipar-fn")
        assert len(ast.footnotes) == 1
        fn = next(iter(ast.footnotes.values()))
        assert fn.is_orphan is False
        assert "Second paragraph" in fn.plain_text
        assert not any(f.code in {"unmatched_callout", "unlinked_footnote"} for f in ast.findings)
        assert not any(f.code in {"unmatched_callout", "unlinked_footnote"} for f in _run_validators(ast))

    def test_facing_page_sequential_shared_notes_and_negative_anti_masking(self) -> None:
        # Facing-page spread (p.10 {1,2,3} notes <-> p.11 {1,2,3} callouts),
        # sequential overflow (p.11 '8' -> p.12 '8' note + callout; p.13 '29' -> p.12 '29' while p.13 has '30'),
        # shared adjacent symbol (p.14 '*' empty footnotes -> p.15 '*' footnote), and (*) parenthesized label
        pages = [
            make_page(
                10,
                [
                    make_block("p0010-b0001", 10, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                    make_block("p0010-b0002", 10, "body", "A<fnref>1</fnref> B<fnref>2</fnref> C<fnref>3</fnref>."),
                    make_block("p0010-b0003", 10, "footnote", "Note one.", note_label="1"),
                    make_block("p0010-b0004", 10, "footnote", "Note two.", note_label="2"),
                    make_block("p0010-b0005", 10, "footnote", "Note three.", note_label="3"),
                ],
                printed_folio="10",
            ),
            make_page(
                11,
                [
                    make_block("p0011-b0001", 11, "body", "Trans<fnref>1</fnref> two<fnref>2</fnref> three<fnref>3</fnref> and<fnref>8</fnref>."),
                ],
                printed_folio="11",
            ),
            make_page(
                12,
                [
                    make_block("p0012-b0001", 12, "body", "Eight<fnref>8</fnref> and twenty-nine<fnref>29</fnref>."),
                    make_block("p0012-b0002", 12, "footnote", "Note eight.", note_label="8"),
                    make_block("p0012-b0003", 12, "footnote", "Note twenty-nine.", note_label="29"),
                ],
                printed_folio="12",
            ),
            make_page(
                13,
                [
                    make_block("p0013-b0001", 13, "body", "Still twenty-nine<fnref>29</fnref> and thirty<fnref>30</fnref>."),
                    make_block("p0013-b0002", 13, "footnote", "Note thirty.", note_label="30"),
                ],
                printed_folio="13",
            ),
            make_page(
                14,
                [
                    make_block("p0014-b0001", 14, "body", "Shared star<fnref>*</fnref>."),
                ],
                printed_folio="14",
            ),
            make_page(
                15,
                [
                    make_block("p0015-b0001", 15, "body", "Another ref<fnref>*</fnref> and Pope (<fnref>*</fnref>) and<fnref>31</fnref>."),
                    make_block("p0015-b0002", 15, "footnote", "(*) Shared star note."),
                    make_block("p0015-b0003", 15, "footnote", "* Genuine fn 31 starting with star.", note_label="31"),
                ],
                printed_folio="15",
            ),
        ]
        ast = _compile_pages(pages, book_id="facing-shared-test")
        warns = [f for f in _run_validators(ast) if f.code in {"unmatched_callout", "unlinked_footnote"}]
        assert warns == []
        # Negative check inside p.15: genuine fn '31' starting with '* ' KEPT note_label='31' because callout '31' exists!
        fn31 = next(fn for fn in ast.footnotes.values() if fn.origin_page == 15 and fn.label == "31")
        assert fn31.label == "31"

        # Adversarial negative 1 & 2: dropped single footnote '1' (or dropped '2' in per-page resetting book) MUST NOT be masked!
        resetting_pages = [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "body", "One<sup>1</sup> and two<sup>2</sup>."),
                    make_block("p0001-b0003", 1, "footnote", "First p.1 note.", note_label="1"),
                    make_block("p0001-b0004", 1, "footnote", "Second p.1 note.", note_label="2"),
                ],
                printed_folio="1",
            ),
            make_page(
                2,
                [
                    make_block("p0002-b0001", 2, "body", "Dropped note one<sup>1</sup> here."),
                ],
                printed_folio="2",
            ),
            make_page(
                3,
                [
                    make_block("p0003-b0001", 3, "body", "Reset one<sup>1</sup> and dropped two<sup>2</sup>."),
                    make_block("p0003-b0002", 3, "footnote", "Page 3 note 1.", note_label="1"),
                ],
                printed_folio="3",
            ),
            make_page(
                4,
                [
                    make_block("p0004-b0001", 4, "body", "Ref one<sup>1</sup> and two<sup>2</sup>."),
                    make_block("p0004-b0002", 4, "footnote", "Page 4 note 1.", note_label="1"),
                    make_block("p0004-b0003", 4, "footnote", "Page 4 note 2.", note_label="2"),
                ],
                printed_folio="4",
            ),
        ]
        ast_neg = _compile_pages(resetting_pages, book_id="anti-mask-test")
        unmatched_pages = {f.page_number for f in _run_validators(ast_neg) if f.code == "unmatched_callout"}
        assert unmatched_pages == {2, 3}

        # Wrong numeric note_label on '* text' overrides to '*' ONLY when digit absent & '*' present in page callouts
        override_page = make_page(
            5,
            [
                make_block("p0005-b0001", 5, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                make_block("p0005-b0002", 5, "body", "Text with star<fnref>*</fnref>."),
                make_block("p0005-b0003", 5, "footnote", "* Mislabelled star note.", note_label="4"),
            ],
            printed_folio="5",
        )
        ast_ovr = _compile_pages([override_page], book_id="star-override-test")
        assert [f for f in _run_validators(ast_ovr) if f.code in {"unmatched_callout", "unlinked_footnote"}] == []

        # Sacred human provenance + sub-marker preservation: explicit set_note_label=None and '*<sub>*</sub> ...'
        # second paragraph stays unlabelled and coalesces onto fn-1 without re-creating an unlinked '**' note
        coalesce_page = make_page(
            6,
            [
                make_block("p0006-b0001", 6, "letter_header", "XII.", epistolary_transition="starts_new_letter"),
                make_block("p0006-b0002", 6, "body", "Main argument<sup>*</sup> here."),
                make_block("p0006-b0003", 6, "footnote", "French Editor's note.", note_label="*"),
                make_block("p0006-b0004", 6, "footnote", "*<sub>*</sub> Translator's added remark.", note_label="*,*"),
            ],
            printed_folio="236",
        )
        corrs = [
            {
                "correction_id": "corr-p6",
                "page_number": 6,
                "op": "set_note_label",
                "block_id": "p0006-b0004",
                "anchor_text": "Translator's added remark",
                "replacement_note_label": None,
                "source": "human",
            }
        ]
        ast_coal = compile_collection_ast([coalesce_page], book_id="coalesce-substar", corrections=corrs, structure_plan={})
        assert len(ast_coal.footnotes) == 1
        assert "Translator's added remark" in next(iter(ast_coal.footnotes.values())).plain_text
        assert [f for f in _run_validators(ast_coal) if f.code in {"unmatched_callout", "unlinked_footnote"}] == []

    def test_phase_a3_callout_resolution_long_footnotes_tables_legend_and_sacred_protection(self) -> None:
        from lanterns.core.models import FootnoteItem, TableCell
        from lanterns.epistolary.compiler import resolve_block_callout_targets

        # 1. resolve_block_callout_targets respects allow_legacy_sup=False in <fnref> book
        tblk = make_block("p0001-b0002", 1, "body", "2<sup>1</sup> squared and claim<fnref>1</fnref>.")
        fn1 = FootnoteItem(
            footnote_id="fn-p0001-1",
            label="1",
            origin_page=1,
            tagged_text="Ref.",
            plain_text="Ref.",
            referenced_in_block_ids=["p0001-b0002"],
        )
        assert resolve_block_callout_targets(tblk, {"fn-p0001-1": fn1}, allow_legacy_sup=False) == [
            ("1", "fn-p0001-1")
        ]

        # 2. Multi-page footnote >4p, N+1 unlabelled guard, table_row.cells, scoped legend_by_sym, transitive sub-footnotes, sacred p1_proofed immunity
        pages = [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "dateline", "1849.<fnref>*</fnref>", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "body", "Human sac-red\ntext stays untouched.<fnref>1</fnref>"),
                    make_block("p0001-b0003", 1, "footnote", "* Dateline legend.", note_label="*"),
                    make_block("p0001-b0004", 1, "footnote", "Start long note.", note_label="1"),
                ],
                printed_folio="1",
            ),
            make_page(2, [make_block("p0002-b0001", 2, "footnote", "cont p2.", continues_from_prev=True)], printed_folio="2"),
            make_page(3, [make_block("p0003-b0001", 3, "footnote", "cont p3.", continues_from_prev=True)], printed_folio="3"),
            make_page(4, [make_block("p0004-b0001", 4, "footnote", "cont p4.", continues_from_prev=True)], printed_folio="4"),
            make_page(5, [make_block("p0005-b0001", 5, "footnote", "cont p5.", continues_from_prev=True)], printed_folio="5"),
            make_page(6, [make_block("p0006-b0001", 6, "footnote", "cont p6<fnref>2</fnref>.", continues_from_prev=True)], printed_folio="6"),
            make_page(7, [make_block("p0007-b0001", 7, "footnote", "Sub-note two<fnref>3</fnref>.", note_label="2")], printed_folio="7"),
            make_page(8, [make_block("p0008-b0001", 8, "footnote", "Transitive hop-3 note.", note_label="3")], printed_folio="8"),
            make_page(
                20,
                [
                    make_block("p0020-b0001", 20, "letter_header", "XX.", epistolary_transition="starts_new_letter"),
                    make_block("p0020-b0002", 20, "dateline", "Far later letter<fnref>*</fnref>"),
                    make_block(
                        "p0020-b0003",
                        20,
                        "table_row",
                        "Item",
                        cells=[TableCell(text="Ledger entry<fnref>4</fnref>")],
                    ),
                    make_block("p0020-b0004", 20, "footnote", "Table cell note.", note_label="4"),
                    make_block("p0020-b0005", 20, "footnote", "5. Unlabelled N+1 separate note.", note_label=None),
                ],
                printed_folio="20",
            ),
        ]
        # Page 1 is human P1 protected with an accepted_blocks snapshot; wrap/repair must NOT rewrite it
        snap = [b.model_dump(mode="json") for b in pages[0].blocks]
        ledger = {
            "version": "proof-ledger-v2",
            "book_id": "a3-fn-book",
            "pages": {
                "1": {
                    "page_number": 1,
                    "status": "p1_proofed",
                    "signoff_method": "human",
                    "p1_reviewer_id": "alice",
                    "source_page_sha256": pages[0].source_page_sha256,
                    "attestation": {"accepted_blocks": snap, "applied_correction_ids": []},
                }
            },
        }
        ast = compile_collection_ast(pages, book_id="a3-fn-book", proof_ledger=ledger, structure_plan={})
        # Sacred page 1 preserved verbatim including literal newline / hyphenated 'sac-red'
        assert ast.pages[0].blocks[1].plain_text == "Human sac-red\ntext stays untouched.1"
        # Long footnote stitched across p.1..p.6
        long_fn = ast.footnotes["fn-p0001-2"]
        assert "cont p6" in long_fn.plain_text and len(long_fn.block_ids) == 6
        # Transitive 2-hop sub-footnote projected onto letter-0001 and section
        assert "fn-p0008-1" in ast.letters[0].footnote_ids
        assert "fn-p0008-1" in ast.sections[0].footnote_ids
        # Scoped legend_by_sym: p.20 '*' must NOT silently reuse p.1 '*'!
        assert any(f.code == "unmatched_callout" and f.page_number == 20 for f in ast.findings)
        # Table cell fnref 4 linked (not orphan)
        assert ast.footnotes["fn-p0020-1"].is_orphan is False
        # Unlabelled N+1 note '5. Unlabelled...' was NOT glued onto note 4!
        assert "Unlabelled" not in ast.footnotes["fn-p0020-1"].plain_text
        assert len([fn for fn in ast.footnotes.values() if fn.origin_page == 20]) == 2

    def test_cross_page_symbolic_footnote_collision(self) -> None:
        from lanterns.core.models import FootnoteItem
        from lanterns.validation.validators import footnote_parity

        # 1. Brahms p.281 pattern: dropped note_label on p.2 footnote (so note absorbed into p.1 '§')
        # MUST NOT allow p.2 '<fnref>*</fnref>' to greedily steal p.3's '* Refers to Fritzsch.' footnote!
        sym_pages = [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "body", "First note<fnref>§</fnref>."),
                    make_block("p0001-b0003", 1, "footnote", "§ Meaning her family.", note_label="§"),
                ],
                printed_folio="1",
            ),
            make_page(
                2,
                [
                    make_block("p0002-b0001", 2, "body", "Like Mozart<fnref>*</fnref>."),
                    make_block("p0002-b0002", 2, "footnote", "When Mozart was at Leipzig.", note_label=None),
                ],
                printed_folio="2",
            ),
            make_page(
                3,
                [
                    make_block("p0003-b0001", 3, "body", "Other passage<fnref>*</fnref>."),
                    make_block("p0003-b0002", 3, "footnote", "* Refers to Fritzsch.", note_label="*"),
                ],
                printed_folio="3",
            ),
        ]
        ast_sym = _compile_pages(sym_pages, book_id="sym-collision")
        fn3 = ast_sym.footnotes["fn-p0003-1"]
        assert fn3.referenced_in_block_ids == ["p0003-b0001"]
        assert any(f.code == "unmatched_callout" and f.page_number == 2 for f in ast_sym.findings)

        # 2. Tolstoy p.12->13 pattern: toc_entry '*' legend on p.12 MUST NOT bind cross-page to p.13's '*' footnote
        toc_adj_pages = [
            make_page(
                12,
                [make_block("p0012-b0001", 12, "toc_entry", "<sc>xvi.</sc><sup>*</sup><sc>Letters</sc> . . 213")],
                printed_folio="viii",
            ),
            make_page(
                13,
                [
                    make_block("p0013-b0001", 13, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                    make_block("p0013-b0002", 13, "body", "Bóndaref<sup>*</sup> here."),
                    make_block("p0013-b0003", 13, "footnote", "* Biographical note.", note_label="*"),
                ],
                printed_folio="1",
            ),
        ]
        ast_toc = _compile_pages(toc_adj_pages, book_id="tolstoy-toc-adj")
        fn13 = ast_toc.footnotes["fn-p0013-1"]
        assert fn13.referenced_in_block_ids == ["p0013-b0002"]
        assert [f for f in _run_validators(ast_toc) if f.code in {"unmatched_callout", "cross_page_symbolic_footnote_collision"}] == []

        # 3. Defense-in-depth validator catches any AST where symbolic footnote spans 2 pages,
        # while numeric facing-page footnotes remain exempt.
        ast_sym.footnotes["fn-p0003-1"] = FootnoteItem(
            footnote_id="fn-p0003-1",
            label="*",
            origin_page=3,
            block_ids=["p0003-b0002"],
            tagged_text="Refers to Fritzsch.",
            plain_text="Refers to Fritzsch.",
            referenced_in_block_ids=["p0002-b0001", "p0003-b0001"],
        )
        col_hits = [f for f in footnote_parity(ast_sym) if f.code == "cross_page_symbolic_footnote_collision"]
        assert len(col_hits) == 1
        assert col_hits[0].severity == "warning"
        assert col_hits[0].evidence["ref_pages"] == [2, 3]

        num_pages = [
            make_page(
                1,
                [
                    make_block("p0001-b0001", 1, "letter_header", "I.", epistolary_transition="starts_new_letter"),
                    make_block("p0001-b0002", 1, "body", "Edition note<fnref>1</fnref>."),
                    make_block("p0001-b0003", 1, "footnote", "1 Critical note.", note_label="1"),
                ],
                printed_folio="1",
            ),
            make_page(
                2,
                [make_block("p0002-b0001", 2, "body", "Facing apparatus<fnref>1</fnref>.")],
                printed_folio="2",
            ),
        ]
        ast_num = _compile_pages(num_pages, book_id="num-facing")
        assert [f for f in _run_validators(ast_num) if f.code == "cross_page_symbolic_footnote_collision"] == []


def test_reconcile_sandwiched_verse_inside_footnote() -> None:
    pages = [
        make_page(
            33,
            [
                make_block("p0033-b0001", 33, "letter_header", "LETTER V", epistolary_transition="starts_new_letter"),
                make_block("p0033-b0002", 33, "body", "Consider his early lines<fnref>*</fnref> carefully."),
                make_block("p0033-b0003", 33, "signature", "BYSSHE.", alignment="right"),
                make_block("p0033-b0004", 33, "footnote", "* Compare the stanza below:", note_label="*"),
                make_block("p0033-b0005", 33, "verse", "Line 1\nLine 2", line_breaks_preserved=True),
                make_block("p0033-b0006", 33, "footnote", "So printed in the pamphlet.", note_label=None),
            ],
            printed_folio="33",
        )
    ]
    ast = _compile_pages(pages, book_id="sandwiched-fn-verse")
    assert len(ast.footnotes) == 1
    fn = next(iter(ast.footnotes.values()))
    assert fn.is_orphan is False
    assert fn.block_ids == ["p0033-b0004", "p0033-b0005", "p0033-b0006"]
    assert "Line 1\nLine 2" in fn.tagged_text
    assert "So printed in the pamphlet." in fn.tagged_text
    assert len(ast.letters) == 1
    assert "p0033-b0005" not in [b.block_id for b in ast.letters[0].blocks]
