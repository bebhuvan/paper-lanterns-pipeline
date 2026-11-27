"""Phase 1 regression tests for <fnref> vs <sup>, facsimile_plate, structural AST, Pass 2A/2B/2C, and rebaser."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema

from lanterns.core.config import BookConfig, load_schema
from lanterns.core.models import (
    BookSection,
    BoundaryAnchor,
    ChildSpan,
    CollectionAST,
    CorrespondentRef,
    EpistolaryMetadata,
    LetterUnit,
    PageExtractWire,
    SectionItem,
    StructuralUnit,
)
from lanterns.core.paths import RepoPaths
from lanterns.core.tags import (
    extract_inline_markers,
    parse_tagged_text,
    strip_footnote_callouts_plain,
    strip_glued_footnote_digits,
)
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.extraction.normalize import normalize_wire_to_page_ir
from lanterns.renderers.html_utils import footnotes_by_block_map, render_block_stream_html
from lanterns.validation.validators import source_block_coverage
from tests.conftest import make_block, make_page


def test_fnref_vs_sup_preserves_abbreviations_and_glued_formula_tokens() -> None:
    # Typographic contractions must NEVER be treated or stripped as footnote callouts
    abbr_line = (
        "L<sup>d</sup> Cecil, Rob<sup>t</sup> Harley, Tho<sup>s</sup> More, "
        "Ja<sup>s</sup> Watt, Jn<sup>o</sup> Roe, Esq<sup>r</sup>, "
        "Capt<sup>n</sup> Drake, Gen<sup>l</sup> Wolfe wrote.<fnref>a</fnref>"
    )
    assert extract_inline_markers(abbr_line) == ["a"]
    assert strip_footnote_callouts_plain(abbr_line) == (
        "Ld Cecil, Robt Harley, Thos More, Jas Watt, Jno Roe, Esqr, Captⁿ Drake, Genˡ Wolfe wrote.".replace(
            "ⁿ", "n"
        ).replace("ˡ", "l")
    )

    # Unattested alphabetic <sup> (philological determinatives, math variables) must never become callouts
    unattested_sup = "<i><sup>m</sup></i> <i>Alpha</i> and <sup>n</sup><i>x</i> noted.<fnref>a</fnref>"
    assert extract_inline_markers(unattested_sup) == ["a"]
    _, plain_sup, spans_sup = parse_tagged_text(unattested_sup)
    assert any(sp.tag == "sup" and plain_sup[sp.start : sp.end] == "m" for sp in spans_sup)
    assert any(sp.tag == "sup" and plain_sup[sp.start : sp.end] == "n" for sp in spans_sup)

    # `<fnref>` always extracts even after punctuation/letters where `<sup>` is ambiguous
    tagged = "folio 48v<fnref>1</fnref> and variant<sup>1</sup><fnref>a</fnref>"
    assert extract_inline_markers(tagged) == ["1", "1", "a"]
    _, plain, spans = parse_tagged_text(tagged)
    assert plain == "folio 48v1 and variant1a"
    assert any(sp.tag == "fnref" and plain[sp.start : sp.end] == "a" for sp in spans)

    # Uppercase postal/chemical/shelfmark tokens must stay intact while prose callouts clean cleanly
    sample = "CO2, SO4, H2O, S.W.1, W.C.2, EC1, MS2, B12, John Tucker3, Sackea1 in 1616.1, I610"
    assert strip_glued_footnote_digits(sample) == (
        "CO2, SO4, H2O, S.W.1, W.C.2, EC1, MS2, B12, John Tucker, Sackea in 1616., I610"
    )


def test_facsimile_plate_schema_wire_rendering_and_legacy_sup_fallback() -> None:
    wire_payload = {
        "printed_folio": "58",
        "page_orientation": "upright",
        "warning_codes": ["mixed_scripts"],
        "blocks": [
            {
                "type": "letter_header",
                "bbox": [100, 40, 900, 90],
                "text": "XI.<fnref>*</fnref> To Miss Martin.",
                "epistolary_transition": "starts_new_letter",
            },
            {
                "type": "facsimile_plate",
                "bbox": [120, 120, 880, 620],
                "text": "[Holograph Bengali MS leaf signed Sri Torulata.]",
            },
            {
                "type": "caption",
                "bbox": [180, 630, 820, 680],
                "text": "<i>Facsimile of Autograph Letter.</i>",
            },
            {
                "type": "body",
                "bbox": [100, 700, 900, 820],
                "text": "Note this legacy variant<sup>a</sup> reading.",
            },
            {
                "type": "footnote",
                "bbox": [100, 850, 900, 910],
                "text": "* Communicated by Mrs. Baker.",
                "note_label": "*",
            },
            {
                "type": "footnote",
                "bbox": [100, 915, 900, 960],
                "text": "a MS reads <i>mon amie</i>.",
                "note_label": "a",
            },
        ],
    }
    wire = PageExtractWire.model_validate(wire_payload)
    assert wire.blocks[1].type == "facsimile_plate"

    p58 = normalize_wire_to_page_ir(json.loads(wire.model_dump_json()), page_number=58)
    ast = compile_collection_ast([p58], book_id="facsimile-fallback-book")
    assert len(ast.footnotes) == 2
    assert all(not fn.is_orphan for fn in ast.footnotes.values())
    assert [b.type for b in ast.letters[0].blocks] == ["letter_header", "facsimile_plate", "caption", "body"]

    # Ensure facsimile_plate + caption remain in section flow as <figure class="... block-facsimile-plate">
    p_blocks = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "facsimile_plate", "MS Autograph Leaf"),
            make_block("p0001-b0002", 1, "caption", "<i>Plate I</i>"),
        ],
        printed_folio="1",
    )
    html_out = render_block_stream_html(
        p_blocks.blocks,
        fn_by_block=footnotes_by_block_map(ast.footnotes),
        available_footnotes=ast.footnotes,
        ref_registry={},
        seen_page_ids=set(),
        folio_to_page={p58.printed_folio or "58": 58},
    )
    assert '<figure id="p0001-b0001" class="archival-block block-facsimile-plate align-left">' in html_out


def test_structural_unit_ast_schema_book_config_and_units_conservation(tmp_path: Path) -> None:
    repo = RepoPaths.from_root(tmp_path)
    assert repo.structure_overrides_path("demo") == tmp_path / "books" / "demo" / "structure_overrides.json"
    assert repo.structure_auto_path(tmp_path / "run1") == tmp_path / "run1" / "ir" / "structure_auto.json"

    cfg = BookConfig(
        book_id="urdu-letters-vol2",
        title="Ghalib's Urdu Letters",
        language="ur",
        text_direction="rtl",
        series_id="ghalib-collected",
        volume_number=2,
    )
    cfg.save(paths=repo)
    loaded = BookConfig.load("urdu-letters-vol2", paths=repo)
    assert loaded.language == "ur"
    assert loaded.text_direction == "rtl"
    assert loaded.series_id == "ghalib-collected"
    assert loaded.volume_number == 2

    b1 = make_block("p0001-b0001", 1, "editorial", "Biographer context.")
    b2 = make_block("p0001-b0002", 1, "body", "Outer letter text.", epistolary_transition="starts_new_letter")
    b3 = make_block("p0001-b0003", 1, "blockquote", "Enclosed note.", epistolary_transition="starts_enclosure")
    page = make_page(1, [b1, b2, b3], printed_folio="1")

    a1 = BoundaryAnchor(page_number=1, block_id="p0001-b0001", bbox_y0=100.0, anchor_text_prefix="Biographer")
    a2 = BoundaryAnchor(page_number=1, block_id="p0001-b0002", bbox_y0=140.0, anchor_text_prefix="Outer")
    a3 = BoundaryAnchor(page_number=1, block_id="p0001-b0003", bbox_y0=180.0, anchor_text_prefix="Enclosed")

    child = ChildSpan(
        child_id="child-0001",
        kind="enclosure",
        start_anchor=a3,
        end_anchor=a3,
        block_ids=["p0001-b0003"],
        senders=[CorrespondentRef(name="East India Company", kind="org", role="sender")],
    )
    u_narr = StructuralUnit(
        unit_id="unit-0001",
        kind="narrative",
        start_anchor=a1,
        end_anchor=a1,
        block_ids=["p0001-b0001"],
    )
    u_let = StructuralUnit(
        unit_id="unit-0002",
        kind="letter",
        start_anchor=a2,
        end_anchor=a3,
        block_ids=["p0001-b0002", "p0001-b0003"],
        children=[child],
        senders=[CorrespondentRef(name="Mirza Ghalib", kind="person", role="sender")],
        place="Delhi",
        date_iso="1858-05-01",
    )
    lu = LetterUnit(
        letter_id="letter-0001",
        slug="letter-0001-ghalib",
        sequence_index=1,
        section_id="sec-01",
        start_page=1,
        end_page=1,
        block_ids=["p0001-b0002", "p0001-b0003"],
        blocks=[b2, b3],
        children=[child],
        metadata=EpistolaryMetadata(
            senders=u_let.senders,
            place="Delhi",
            date_iso="1858-05-01",
            has_enclosure=True,
        ),
    )
    sec = BookSection(
        section_id="sec-01",
        kind="chapter",
        title_tagged="Chapter I",
        title_plain="Chapter I",
        start_page=1,
        end_page=1,
        items=[SectionItem(kind="blocks", blocks=[b1]), SectionItem(kind="letter", letter_id="letter-0001", blocks=[b2, b3])],
        units=[u_narr, u_let],
    )
    ast_obj = CollectionAST(
        book_id="urdu-letters-vol2",
        title="Ghalib's Urdu Letters",
        language="ur",
        text_direction="rtl",
        series_id="ghalib-collected",
        volume_number=2,
        active_run_id="exp-01",
        total_pages=1,
        pages=[page],
        sections=[sec],
        letters=[lu],
        footnotes={},
    )
    jsonschema.validate(instance=ast_obj.model_dump(mode="json"), schema=load_schema("collection_ast"))
    assert source_block_coverage(ast_obj) == []

    # Missing block in sec.units or child block outside parent triggers blocker
    bad_ast = ast_obj.model_copy(deep=True)
    bad_ast.sections[0].units[1].block_ids = ["p0001-b0002"]
    codes = {f.code for f in source_block_coverage(bad_ast)}
    assert "structural_child_out_of_bounds" in codes and "source_block_dropped" in codes


def test_pass2b_skeleton_never_compresses_quoted_or_colon_preceded_body_blocks() -> None:
    from lanterns.extraction.structure_pass import build_unit_skeleton

    blocks = [
        make_block("p0001-b0001", 1, "editorial", "In her bereavement she wrote as follows:"),
        make_block("p0001-b0002", 1, "body", "We are all overwhelmed by sorrow today."),
        make_block("p0001-b0003", 1, "body", "Paragraph one of plain letter prose."),
        make_block("p0001-b0004", 1, "body", "Paragraph two of plain letter prose."),
        make_block("p0001-b0005", 1, "body", "Paragraph three of plain letter prose."),
        make_block("p0001-b0006", 1, "body", "Paragraph four of plain letter prose."),
        make_block("p0001-b0007", 1, "body", "“Yes, I still hope to meet you soon,” wrote the sister."),
        make_block("p0001-b0008", 1, "signature", "Yours ever, Toru."),
    ]
    skel = "\n".join(build_unit_skeleton(blocks))
    # Block following trailing colon and quoted block MUST remain explicit in skeleton
    assert "p0001-b0002" in skel
    assert "p0001-b0007" in skel
    # Interior compressible run b3..b6 (4 eligible blocks) keeps b3 and b6 and compresses b4..b5
    assert "p0001-b0003" in skel
    assert "p0001-b0006" in skel
    assert "interior body paragraphs omitted (p0001-b0004..p0001-b0005)" in skel


def test_structure_pass_2a_2b_2c_with_starts_enclosure_and_hydrogen_escalation(tmp_path: Path) -> None:
    from lanterns.core.atomic import atomic_write_json
    from lanterns.core.cost import CostLedger
    from lanterns.extraction.structure_pass import (
        DEFAULT_ESCALATION_MODEL,
        DEFAULT_PASS2A_MODEL,
        DEFAULT_PASS2B_MODEL,
        run_structure_pass,
    )
    from lanterns.providers.base import DecisionAnswer, DecisionBatchResult, ProviderRequest, ProviderSuccess

    repo = RepoPaths.from_root(tmp_path)
    for d in ("prompts", "schemas", "config"):
        import shutil

        shutil.copytree(Path(__file__).resolve().parents[1] / d, tmp_path / d)
    BookConfig(book_id="canary-mock", title="Canary Mock", active_run_id="exp-01").save(paths=repo)

    pages = [
        make_page(1, [make_block("p0001-b0001", 1, "heading", "CHAPTER I", heading_level=1)]),
        make_page(
            2,
            [
                make_block("p0002-b0001", 2, "letter_header", "From A to B", epistolary_transition="starts_new_letter"),
                make_block("p0002-b0002", 2, "body", "Outer prose opening."),
                make_block("p0002-b0003", 2, "blockquote", "Enclosed petition from Bombay.", epistolary_transition="starts_enclosure"),
                make_block("p0002-b0004", 2, "body", "Petition closing.", epistolary_transition="ends_enclosure"),
                make_block("p0002-b0005", 2, "signature", "Yours faithfully, A."),
                make_block("p0002-b0006", 2, "dateline", "Calcutta, 4 June 1880.", epistolary_transition="starts_new_letter"),
                make_block("p0002-b0007", 2, "body", "Second letter missed by coarse pass."),
            ],
        ),
        make_page(3, [make_block("p0003-b0001", 3, "body", "Second letter continues here.")]),
    ]
    run_dir = repo.run_dir("canary-mock", "exp-01", kind="experiment")
    run_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(run_dir / "ir" / "pages.json", {"pages": [p.model_dump(mode="json") for p in pages]})

    calls: list[tuple[str, str]] = []

    class _FakeRouterProvider:
        name = "mock"

        def __init__(self, route: str) -> None:
            self.route = route

        def generate(self, request: ProviderRequest) -> ProviderSuccess:
            calls.append(("generate", self.route))
            if "## Task: Pass 2A" in request.dynamic_suffix:
                assert self.route == DEFAULT_PASS2A_MODEL
                data = {
                    "sections": [
                        {
                            "kind": "chapter",
                            "title_plain": "CHAPTER I",
                            "start_block_id": "p0001-b0001",
                            "end_block_id": "p0003-b0001",
                        }
                    ]
                }
            elif "## Task: Pass 2B" in request.dynamic_suffix:
                assert self.route == DEFAULT_PASS2B_MODEL
                # Returns compact 10-element tuples; leaves p0002-b0003 unsplit (no child) & merges p0002-b0006 inside
                data = {
                    "units": [
                        ["apparatus", "p0001-b0001", "p0001-b0001", "CHAPTER I", [], [], None, None, None, []],
                        [
                            "letter",
                            "p0002-b0001",
                            "p0003-b0001",
                            "Letter 1",
                            [["A", "person"]],
                            [["B", "person"]],
                            "Calcutta",
                            None,
                            None,
                            [],
                        ],
                    ]
                }
            else:
                # Pass 2C escalation on low-confidence p0002-b0006 boundary
                assert self.route == DEFAULT_ESCALATION_MODEL
                data = {"verdict": "starts_new_letter", "confidence": 0.96, "rationale": "New dateline opener."}
            return ProviderSuccess(
                data=data,
                raw_response={},
                provenance={"provider": "gemini", "model": self.route.split("/")[-1], "input_tokens": 200, "output_tokens": 80, "cost_estimate_usd": 0.001},
            )

        def evaluate_decisions(
            self,
            input_text: str,
            questions: dict[str, dict[str, object]],
            *,
            image_paths: list[str] | None = None,
            model: str = "gemini-decision-1",
        ) -> DecisionBatchResult:
            calls.append(("decision", self.route))
            if "p0002-b0003" in input_text:
                ans = DecisionAnswer("boundary", "choice", "starts_enclosure", 0.94, 0.94)
            else:
                ans = DecisionAnswer("boundary", "choice", "continuation", 0.61, 0.61)  # < 0.85 triggers Hydrogen escalation!
            return DecisionBatchResult(
                answers={"boundary": ans},
                provenance={"model": model, "input_tokens": 50, "cost_estimate_usd": 0.00014},
            )

    ledger = CostLedger(run_dir / "cost_ledger.jsonl", ceiling_usd=0.25)
    plan = run_structure_pass(
        book_id="canary-mock",
        active_run_id="exp-01",
        run_dir=run_dir,
        repo_root=tmp_path,
        cost_ceiling_usd=0.25,
        ledger=ledger,
        provider_factory=lambda route: _FakeRouterProvider(route),
    )

    jsonschema.validate(instance=plan, schema=load_schema("structure_plan"))
    assert plan["decisions_verified"] == 2
    assert plan["escalated_count"] == 1
    assert any(c == ("generate", DEFAULT_ESCALATION_MODEL) for c in calls)
    units = plan["sections"][0]["units"]
    assert [u["kind"] for u in units] == ["apparatus", "letter", "letter"]
    assert units[1]["children"] and units[1]["children"][0]["kind"] == "enclosure"
    assert units[1]["children"][0]["block_ids"] == ["p0002-b0003", "p0002-b0004"]
    assert units[2]["block_ids"] == ["p0002-b0006", "p0002-b0007", "p0003-b0001"]


def test_boundary_anchor_rebaser_survives_split_merge_and_single_page_reextract() -> None:
    from lanterns.core.models import make_boundary_anchor
    from lanterns.epistolary.corrections import rebase_boundary_anchor

    orig_blk = make_block("p0002-b0003", 2, "body", "From Bombay we sailed eastward toward Surat.", bbox=[80, 680, 900, 740])
    anchor = make_boundary_anchor(orig_blk, source="human")

    # 1. Exact ID + page match
    assert rebase_boundary_anchor(anchor, [orig_blk]) == "p0002-b0003"

    # 2. After split_block (`p0002-b0003-s1`, `p0002-b0003-s2`) -> prefix matches -s1
    split_blocks = [
        make_block("p0002-b0003-s1", 2, "letter_header", "From Bombay we sailed", bbox=[80, 680, 900, 705]),
        make_block("p0002-b0003-s2", 2, "body", "eastward toward Surat.", bbox=[80, 706, 900, 740]),
    ]
    assert rebase_boundary_anchor(anchor, split_blocks) == "p0002-b0003-s1"

    # 3. After merge_with_next / page re-extract with duplicate prefix at two y-positions -> bbox_y0 breaks tie
    reextracted_blocks = [
        make_block("p0002-x0001", 2, "body", "From Bombay we sailed eastward toward Surat.", bbox=[80, 120, 900, 170]),
        make_block("p0002-x0009", 2, "body", "From Bombay we sailed eastward toward Surat.", bbox=[80, 685, 900, 735]),
    ]
    assert rebase_boundary_anchor(anchor, reextracted_blocks) == "p0002-x0009"


def test_compile_collection_ast_from_structure_plan_offline_fallback_and_cli(
    tmp_path: Path,
    monkeypatch: object,
) -> None:
    from lanterns.cli import main
    from lanterns.core.atomic import atomic_write_json
    from lanterns.core.models import make_boundary_anchor

    repo = RepoPaths.from_root(tmp_path)
    for d in ("prompts", "schemas", "config"):
        import shutil

        shutil.copytree(Path(__file__).resolve().parents[1] / d, tmp_path / d)
    BookConfig(book_id="plan-book", title="Plan Test", language="en", series_id="pl-series", volume_number=3, active_run_id="exp-02").save(paths=repo)

    b1 = make_block("p0001-b0001", 1, "editorial", "Biographical note.")
    b2 = make_block("p0001-b0002", 1, "body", "My dear friend, I write.<fnref>1</fnref>", epistolary_transition="starts_new_letter")
    b3 = make_block("p0001-b0003", 1, "blockquote", "Enclosed memorandum.", epistolary_transition="starts_enclosure")
    b4 = make_block("p0001-b0004", 1, "signature", "Yours ever, R.", epistolary_transition="ends_enclosure")
    f1 = make_block("p0001-b0005", 1, "footnote", "Footnote one.", note_label="1")
    pages = [make_page(1, [b1, b2, b3, b4, f1], printed_folio="1")]

    # A. Offline fallback ($0) builds sec.units + derives ChildSpan(enclosure) + full conservation
    ast_offline = compile_collection_ast(pages, book_id="plan-book", repo_root=tmp_path)
    assert source_block_coverage(ast_offline) == []
    assert [u.kind for u in ast_offline.sections[0].units] == ["editorial_bridge", "letter"]
    assert ast_offline.sections[0].units[1].footnote_ids == ["fn-p0001-1"]
    assert ast_offline.series_id == "pl-series" and ast_offline.volume_number == 3

    # B. Explicit structure_plan + sparse structure_overrides rebase (split b3..b4 or override unit start on b1)
    plan = {
        "schema_version": "1.0.0",
        "book_id": "plan-book",
        "decisions_verified": 0,
        "escalated_count": 0,
        "max_call_output_tokens": 50,
        "models_used": {"pass2a": "mock", "pass2b": "mock"},
        "total_cost_usd": 0.0,
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "chapter",
                "title_plain": "Chapter I",
                "start_block_id": "p0001-b0001",
                "end_block_id": "p0001-b0004",
                "start_anchor": make_boundary_anchor(b1).model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(b4).model_dump(mode="json"),
                "units": [
                    {
                        "unit_id": "unit-0001",
                        "kind": "narrative",
                        "start_block_id": "p0001-b0001",
                        "end_block_id": "p0001-b0001",
                        "start_anchor": make_boundary_anchor(b1).model_dump(mode="json"),
                        "end_anchor": make_boundary_anchor(b1).model_dump(mode="json"),
                        "block_ids": ["p0001-b0001"],
                        "children": [],
                    },
                    {
                        "unit_id": "unit-0002",
                        "kind": "letter",
                        "start_block_id": "p0001-b0002",
                        "end_block_id": "p0001-b0004",
                        "start_anchor": make_boundary_anchor(b2).model_dump(mode="json"),
                        "end_anchor": make_boundary_anchor(b4).model_dump(mode="json"),
                        "block_ids": ["p0001-b0002", "p0001-b0003", "p0001-b0004"],
                        "senders": [{"name": "R.", "kind": "person"}],
                        "recipients": [{"name": "Friend", "kind": "person"}],
                        "place": "London",
                        "date_iso": "1881-03-04",
                        "children": [
                            {
                                "child_id": "child-0001",
                                "kind": "enclosure",
                                "start_block_id": "p0001-b0003",
                                "end_block_id": "p0001-b0003",
                                "start_anchor": make_boundary_anchor(b3).model_dump(mode="json"),
                                "end_anchor": make_boundary_anchor(b3).model_dump(mode="json"),
                                "block_ids": ["p0001-b0003"],
                            }
                        ],
                    },
                ],
            }
        ],
    }
    ast_plan = compile_collection_ast(pages, book_id="plan-book", repo_root=tmp_path, structure_plan=plan, structure_overrides={})
    assert source_block_coverage(ast_plan) == []
    assert [u.kind for u in ast_plan.sections[0].units] == ["narrative", "letter"]
    assert ast_plan.letters[0].metadata.place == "London"
    assert ast_plan.letters[0].metadata.date_iso == "1881-03-04"
    assert ast_plan.letters[0].children[0].block_ids == ["p0001-b0003"]
    assert ast_plan.sections[0].units[1].footnote_ids == ["fn-p0001-1"]

    # C. CLI `lanterns structure` smoke test using mock provider
    run_dir = repo.run_dir("plan-book", "exp-02", kind="experiment")
    run_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(run_dir / "ir" / "pages.json", {"pages": [p.model_dump(mode="json") for p in pages]})
    import lanterns.extraction.structure_pass as sp_mod

    class _TrivialProvider:
        name = "mock"

        def generate(self, request: object) -> object:
            from lanterns.providers.base import ProviderSuccess

            return ProviderSuccess(
                data={"units": [["narrative", "p0001-b0001", "p0001-b0001", None, [], [], None, None, None, []]]},
                raw_response={},
                provenance={"provider": "mock", "model": "mock", "output_tokens": 12},
            )

    monkeypatch.setattr(sp_mod, "build_provider", lambda *_a, **_k: _TrivialProvider())  # type: ignore[attr-defined]
    out_file = run_dir / "ir" / "structure_auto.json"
    rc = main(["--root", str(tmp_path), "structure", "plan-book", "--run-id", "exp-02", "--skip-decisions", "--out", str(out_file)])
    assert rc == 0 and out_file.is_file()
    loaded_plan = json.loads(out_file.read_text(encoding="utf-8"))
    assert sum(len(s["units"]) for s in loaded_plan["sections"]) >= 1


def test_explicit_letter_missing_end_block_preserves_full_span_and_units(tmp_path: Path) -> None:
    """Explicit letter with present start_block_id and dropped end_block_id must not truncate at block 1."""
    from lanterns.epistolary.compiler import compile_collection_ast
    from lanterns.validation.validators import source_block_coverage

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "letter_header", "No. I.", epistolary_transition="starts_new_letter"),
                make_block("p0001-b0002", 1, "salutation", "Worshipfull,"),
                make_block("p0001-b0003", 1, "body", "First paragraph of the letter."),
                make_block("p0001-b0004", 1, "body", "Second paragraph that must remain inside letter 1."),
                make_block("p0001-b0005", 1, "signature", "Your servant, John.", alignment="right"),
            ],
            printed_folio="1",
        )
    ]
    letter_map = {
        "schema_version": "1.0.0",
        "book_id": "eic-span-test",
        "explicit_letters": [
            {
                "letter_id": "letter-0001",
                "sequence_index": 1,
                "start_block_id": "p0001-b0001",
                "end_block_id": "p0001-b0099-dropped",
            }
        ],
    }
    ast = compile_collection_ast(pages, book_id="eic-span-test", letter_map=letter_map, structure_plan={})
    assert source_block_coverage(ast) == []
    assert len(ast.letters) == 1
    assert ast.letters[0].block_ids == [f"p0001-b000{i}" for i in range(1, 6)]
    assert len(ast.sections[0].units) == 1
    assert ast.sections[0].units[0].kind == "letter"
    assert ast.sections[0].units[0].block_ids == [f"p0001-b000{i}" for i in range(1, 6)]


def test_table_integrity_flags_unsplit_data_rows_while_allowing_banner_headers() -> None:
    """Data rows narrower than sibling rows in the same table trigger `table_column_mismatch`."""
    from lanterns.core.models import TableCell
    from lanterns.epistolary.compiler import compile_collection_ast
    from lanterns.validation.validators import table_integrity

    bad_pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "table_row", "Col A | Col B | Col C", table_role="header"),
                make_block("p0001-b0002", 1, "table_row", "Alpha 10 20", table_role="data"),
                make_block(
                    "p0001-b0003",
                    1,
                    "table_row",
                    "Beta | 30 | 40",
                    table_role="data",
                    cells=[TableCell(text="Beta"), TableCell(text="30"), TableCell(text="40")],
                ),
            ],
            printed_folio="1",
        )
    ]
    bad_ast = compile_collection_ast(bad_pages, book_id="table-bad-test", structure_plan={})
    findings = table_integrity(bad_ast)
    assert len(findings) == 1
    assert findings[0].code == "table_column_mismatch"
    assert findings[0].block_id == "p0001-b0002"

    good_pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "table_row", "Section Banner", table_role="subheader"),
                make_block(
                    "p0001-b0002",
                    1,
                    "table_row",
                    "Alpha | 10 | 20",
                    table_role="data",
                    cells=[TableCell(text="Alpha"), TableCell(text="10"), TableCell(text="20")],
                ),
                make_block(
                    "p0001-b0003",
                    1,
                    "table_row",
                    "Beta | 30 | 40",
                    table_role="data",
                    cells=[TableCell(text="Beta"), TableCell(text="30"), TableCell(text="40")],
                ),
            ],
            printed_folio="1",
        )
    ]
    good_ast = compile_collection_ast(good_pages, book_id="table-good-test", structure_plan={})
    assert table_integrity(good_ast) == []


def test_pass2c_anti_phantom_invariants_and_bilingual_context() -> None:
    """Pass 2C suppresses opener-only phantom splits, allows 1-line postcards, and includes unit context."""
    from lanterns.extraction.structure_pass import (
        _apply_boundary_verdict,
        _build_boundary_context,
        _find_boundary_candidates,
    )

    p = make_page(
        10,
        [
            make_block("p0010-b0001", 10, "letter_header", "XX."),
            make_block("p0010-b0002", 10, "dateline", "From Rome, [May 1532]."),
            make_block("p0010-b0003", 10, "salutation", "Dear brother,", epistolary_transition="starts_new_letter"),
            make_block("p0010-b0004", 10, "body", "First real letter body."),
            make_block("p0010-b0005", 10, "heading", "Translation."),
            make_block("p0010-b0006", 10, "salutation", "Unto him say:—", epistolary_transition="starts_new_letter"),
            make_block("p0010-b0007", 10, "body", "Translated prose."),
            make_block("p0010-b0008", 10, "dateline", "Calcutta, May 1.", epistolary_transition="starts_new_letter"),
            make_block("p0010-b0009", 10, "body", "One-line postcard text."),
        ],
        printed_folio="10",
    )
    blks = p.blocks
    unit = {
        "unit_id": "unit-0001",
        "kind": "letter",
        "label": "XX.",
        "start_block_id": "p0010-b0001",
        "end_block_id": "p0010-b0009",
        "block_ids": [b.block_id for b in blks],
        "children": [],
    }

    cands = _find_boundary_candidates(blks, [unit], max_boundaries=10)
    cand_bids = [c["block"].block_id for c in cands]
    # p0010-b0003 has only opener blocks (letter_header + dateline) before it -> suppressed!
    assert "p0010-b0003" not in cand_bids
    # p0010-b0006 (Translation.) and p0010-b0008 (postcard) DO have substantive preceding content -> kept!
    assert "p0010-b0006" in cand_bids
    assert "p0010-b0008" in cand_bids

    trans_cand = next(c for c in cands if c["block"].block_id == "p0010-b0006")
    ctx = _build_boundary_context(trans_cand, blks)
    assert "Enclosing Unit: kind=letter label='XX.'" in ctx
    assert "p0010-b0001" in ctx
    assert "Translation." in ctx

    # Opener-only verdict rejection: splitting on p0010-b0003 (leaving opener-only left) is refused!
    unchanged = _apply_boundary_verdict([unit], blks, "p0010-b0003", "starts_new_letter")
    assert len(unchanged) == 1

    # Splitting on p0010-b0008 (genuine 1-line postcard dateline + body) succeeds!
    split_units = _apply_boundary_verdict([unit], blks, "p0010-b0008", "starts_new_letter")
    assert len(split_units) == 2
    assert split_units[1]["block_ids"] == ["p0010-b0008", "p0010-b0009"]


def test_coalesce_phantom_plan_units_forward_backward_and_negatives() -> None:
    """Zero-body framing units coalesce forward (openers) / backward (closing address) without swallowing plates or postcards."""
    from lanterns.extraction.structure_pass import coalesce_phantom_plan_units

    blks = [
        make_block("b1", 1, "margin_note", "[Æt. 40"),
        make_block("b2", 1, "letter_header", "To Miss Mitford"),
        make_block("b3", 1, "letter_header", "[an appreciative butcher]"),
        make_block("b4", 1, "body", "Main letter prose."),
        make_block("b5", 1, "address_block", "Mr. John Allan\nRichmond, Va."),
        make_block("b6", 1, "dateline", "Amherst."),
        make_block("b7", 1, "body", "Short genuine postcard."),
        make_block("b8", 1, "letter_header", "Facsimile Letter."),
        make_block("b9", 1, "facsimile_plate", "[MS Plate]"),
    ]
    plan = {
        "schema_version": "1.0.0",
        "book_id": "coalesce-plan-test",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "epistolary_part",
                "title_plain": "Letters",
                "start_block_id": "b1",
                "end_block_id": "b9",
                "units": [
                    {"unit_id": "u1", "kind": "letter", "start_block_id": "b1", "end_block_id": "b2", "block_ids": ["b1", "b2"], "label": "Letter 10", "senders": [["Haydon", "person"]], "children": []},
                    {"unit_id": "u2", "kind": "letter", "start_block_id": "b3", "end_block_id": "b4", "block_ids": ["b3", "b4"], "label": None, "senders": [], "children": []},
                    {"unit_id": "u3", "kind": "letter", "start_block_id": "b5", "end_block_id": "b5", "block_ids": ["b5"], "children": []},
                    {"unit_id": "u4", "kind": "letter", "start_block_id": "b6", "end_block_id": "b7", "block_ids": ["b6", "b7"], "label": "Postcard", "children": []},
                    {"unit_id": "u5", "kind": "letter", "start_block_id": "b8", "end_block_id": "b9", "block_ids": ["b8", "b9"], "label": "Plate", "children": []},
                ],
            }
        ],
    }
    out = coalesce_phantom_plan_units(plan, blks)
    units = out["sections"][0]["units"]
    assert len(units) == 3
    # u1 merged forward into u2 AND u3 (closing address_block) merged backward into u1+u2!
    assert units[0]["block_ids"] == ["b1", "b2", "b3", "b4", "b5"]
    assert units[0]["label"] == "Letter 10"
    assert units[0]["senders"] == [["Haydon", "person"]]
    # Negative 1: 1-line postcard u4 untouched!
    assert units[1]["block_ids"] == ["b6", "b7"]
    # Negative 2: facsimile-plate letter u5 untouched (never swallowed)!
    assert units[2]["block_ids"] == ["b8", "b9"]


def test_phase_a3_rebase_intake_sync_and_override_precedence(tmp_path: Path) -> None:
    from lanterns.core.models import ValidationFinding, make_boundary_anchor
    from lanterns.epistolary.corrections import intake_proposal, load_structure_overrides, rebase_boundary_anchor
    from lanterns.epistolary.structure_compile import compile_from_structure_plan

    # 1. Rebase refuses unrelated pool[0] on empty prefix and does not let -s1 beat actual text match in -s2
    empty_anc = BoundaryAnchor(page_number=2, block_id="p0002-b0999", bbox_y0=100.0, anchor_text_prefix="", source="human")
    live = [
        make_block("p0002-b0001", 2, "body", "Unrelated paragraph one."),
        make_block("p0002-b0002", 2, "body", "Another paragraph two."),
    ]
    assert rebase_boundary_anchor(empty_anc, live) is None

    split_anc = BoundaryAnchor(
        page_number=2,
        block_id="p0002-b0003",
        bbox_y0=200.0,
        anchor_text_prefix="Exact second half opens Letter XV",
        source="human",
    )
    split_live = [
        make_block("p0002-b0003-s1", 2, "body", "Trailing words of prior letter."),
        make_block("p0002-b0003-s2", 2, "letter_header", "Exact second half opens Letter XV."),
    ]
    assert rebase_boundary_anchor(split_anc, split_live) == "p0002-b0003-s2"

    # 2. intake_proposal syncs letter_map_patch into structure_overrides.json when pages are provided
    repo = RepoPaths.from_root(tmp_path)
    BookConfig(book_id="sync-ovr-book", title="Sync Ovr", active_run_id="r1").save(paths=repo)
    p1 = make_page(
        1,
        [
            make_block("p0001-b0001", 1, "letter_header", "I. Opening", epistolary_transition="starts_new_letter"),
            make_block("p0001-b0002", 1, "body", "Body paragraph one."),
            make_block("p0001-b0003", 1, "blockquote", "Enclosed note."),
            make_block("p0001-b0004", 1, "signature", "Yours, A."),
        ],
        printed_folio="1",
    )
    prop = {
        "version": "correction-v2",
        "book_id": "sync-ovr-book",
        "reviewer": "alice",
        "corrections": [],
        "letter_map_patch": {
            "force_split_before_block_ids": ["p0001-b0002"],
            "forbid_split_before_block_ids": ["p0001-b0004"],
            "enclosure_block_ranges": [{"start_block_id": "p0001-b0003", "end_block_id": "p0001-b0003"}],
        },
    }
    prop_path = tmp_path / "sync_prop.json"
    prop_path.write_text(json.dumps(prop), encoding="utf-8")
    intake_proposal("sync-ovr-book", prop_path, repo_root=tmp_path, pages=[p1])
    ovr = load_structure_overrides("sync-ovr-book", repo_root=tmp_path)
    assert any(fs["anchor"]["block_id"] == "p0001-b0002" for fs in ovr.get("force_unit_starts", []))
    assert any(fa["block_id"] == "p0001-b0004" for fa in ovr.get("forbid_unit_splits", []))
    assert any(es["start_anchor"]["block_id"] == "p0001-b0003" for es in ovr.get("enclosure_spans", []))

    # 3. Override precedence: force_unit_starts beats AI unit at same start, human enclosure_spans beats overlapping AI child,
    # single section_overrides patches without deleting other sections & honors end_anchor, and unanchored emits warning.
    blks = [
        make_block("b1", 1, "editorial", "Preface prose."),
        make_block("b2", 1, "body", "Letter body starts here."),
        make_block("b3", 1, "blockquote", "Human enclosure line."),
        make_block("b4", 1, "signature", "Signed X."),
        make_block("b5", 2, "heading", "Appendix Docs"),
        make_block("b6", 2, "body", "Appendix body text."),
    ]
    plan = {
        "schema_version": "1.0.0",
        "book_id": "ovr-prec-book",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "frontmatter",
                "title_plain": "Introduction",
                "start_block_id": "b1",
                "end_block_id": "b4",
                "start_anchor": make_boundary_anchor(blks[0]).model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(blks[3]).model_dump(mode="json"),
                "units": [
                    {"unit_id": "u1", "kind": "narrative", "start_block_id": "b1", "end_block_id": "b1", "block_ids": ["b1"], "children": []},
                    {
                        "unit_id": "u2",
                        "kind": "narrative",
                        "start_block_id": "b2",
                        "end_block_id": "b4",
                        "block_ids": ["b2", "b3", "b4"],
                        "children": [
                            {"child_id": "c-ai", "kind": "verse_insert", "start_block_id": "b3", "end_block_id": "b4", "block_ids": ["b3", "b4"]}
                        ],
                    },
                ],
            },
            {
                "section_id": "sec-02",
                "kind": "appendix",
                "title_plain": "Appendix",
                "start_block_id": "b5",
                "end_block_id": "b6",
                "start_anchor": make_boundary_anchor(blks[4]).model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(blks[5]).model_dump(mode="json"),
                "units": [
                    {"unit_id": "u3", "kind": "document", "start_block_id": "b5", "end_block_id": "b6", "block_ids": ["b5", "b6"], "children": []},
                ],
            },
        ],
    }
    human_ovr = {
        "schema_version": "1.0.0",
        "book_id": "ovr-prec-book",
        "force_unit_starts": [
            {
                "anchor": make_boundary_anchor(blks[1], source="human").model_dump(mode="json"),
                "kind": "letter",
                "label": "Human Letter I",
                "senders": [{"name": "Alice", "kind": "person"}],
            },
            {
                "anchor": {"page_number": 99, "block_id": "p0099-missing", "anchor_text_prefix": "Nonexistent text", "source": "human"},
                "kind": "letter",
            },
        ],
        "enclosure_spans": [
            {
                "kind": "enclosure",
                "start_anchor": make_boundary_anchor(blks[2], source="human").model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(blks[2], source="human").model_dump(mode="json"),
            }
        ],
        "section_overrides": [
            {
                "kind": "epistolary_part",
                "title_plain": "Letters Part",
                "start_anchor": make_boundary_anchor(blks[1], source="human").model_dump(mode="json"),
                "end_anchor": make_boundary_anchor(blks[3], source="human").model_dump(mode="json"),
            }
        ],
    }
    findings: list[ValidationFinding] = []
    secs, ltrs = compile_from_structure_plan(
        blks,
        book_title="Ovr Prec",
        all_page_numbers=[1, 2],
        failed_pages=set(),
        structure_plan=plan,
        structure_overrides=human_ovr,
        findings_out=findings,
    )
    assert len(ltrs) == 1
    assert ltrs[0].metadata.letter_number_label == "Human Letter I"
    assert ltrs[0].children[0].block_ids == ["b3"]
    assert ltrs[0].children[0].kind == "enclosure"
    assert [(s.kind, s.title_plain) for s in secs] == [
        ("frontmatter", "Introduction"),
        ("epistolary_part", "Letters Part"),
        ("appendix", "Appendix"),
    ]
    assert any(f.code == "unanchored_structure_override" for f in findings)


def test_phase_a3_coalesce_hygiene_and_torn_runin_salutations() -> None:
    from lanterns.extraction.structure_pass import coalesce_phantom_plan_units

    blks = [
        # Frontmatter non-epistolary intro wrongly tagged letter -> demotes to narrative
        make_block("p0001-b0001", 1, "editorial", "Biographical introduction by the editor."),
        make_block("p0001-b0002", 1, "body", "In his youth he wrote extensively on reform."),
        # Frontmatter genuine dedicatory letter (has salutation + signature) -> stays letter
        make_block("p0002-b0001", 2, "salutation", "My Lord Marquis,"),
        make_block("p0002-b0002", 2, "body", "I dedicate these volumes to your Lordship."),
        make_block("p0002-b0003", 2, "signature", "The Translator."),
        # Pure editorial wrongly tagged letter in epistolary part -> demotes to editorial_bridge
        make_block("p0003-b0001", 3, "editorial", "Here begins the correspondence with Voltaire."),
        # Voltaire-style [editorial, letter_header] stub + headerless follower -> splits editorial, merges header forward
        make_block("p0003-b0002", 3, "editorial", "Editorial note before Letter VII."),
        make_block("p0003-b0003", 3, "letter_header", "VII. TO M. THIRIOT"),
        make_block("p0003-b0004", 3, "body", "First paragraph without header block."),
        # Human-mapped unit never touched
        make_block("p0004-b0001", 4, "editorial", "Human mapped brief."),
        # Torn run-in salutation followed by lowercase continuation vs standalone comma salutation
        make_block("p0005-b0001", 5, "letter_header", "VIII.", epistolary_transition="starts_new_letter"),
        make_block("p0005-b0002", 5, "salutation", "My dear Lytton,—You have very much over-"),
        make_block("p0005-b0003", 5, "body", "praised my rather ambitious attempt."),
        make_block("p0006-b0001", 6, "letter_header", "IX.", epistolary_transition="starts_new_letter"),
        make_block("p0006-b0002", 6, "salutation", "ચિ. મીરા,"),
        make_block("p0006-b0003", 6, "body", "your note. All anxiety is over."),
    ]
    plan = {
        "schema_version": "1.0.0",
        "book_id": "hygiene-test",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "frontmatter",
                "title_plain": "Introduction",
                "start_block_id": "p0001-b0001",
                "end_block_id": "p0002-b0003",
                "units": [
                    {"unit_id": "u1", "kind": "letter", "start_block_id": "p0001-b0001", "end_block_id": "p0001-b0002", "block_ids": ["p0001-b0001", "p0001-b0002"], "children": []},
                    {"unit_id": "u2", "kind": "letter", "start_block_id": "p0002-b0001", "end_block_id": "p0002-b0003", "block_ids": ["p0002-b0001", "p0002-b0002", "p0002-b0003"], "children": []},
                ],
            },
            {
                "section_id": "sec-02",
                "kind": "epistolary_part",
                "title_plain": "Letters",
                "start_block_id": "p0003-b0001",
                "end_block_id": "p0006-b0003",
                "units": [
                    {"unit_id": "u3", "kind": "letter", "start_block_id": "p0003-b0001", "end_block_id": "p0003-b0001", "block_ids": ["p0003-b0001"], "children": []},
                    {"unit_id": "u4", "kind": "letter", "start_block_id": "p0003-b0002", "end_block_id": "p0003-b0003", "block_ids": ["p0003-b0002", "p0003-b0003"], "label": "VII", "children": []},
                    {"unit_id": "u5", "kind": "letter", "start_block_id": "p0003-b0004", "end_block_id": "p0003-b0004", "block_ids": ["p0003-b0004"], "children": []},
                    {"unit_id": "u6", "kind": "letter", "start_block_id": "p0004-b0001", "end_block_id": "p0004-b0001", "block_ids": ["p0004-b0001"], "boundary_confidence": "human_mapped", "children": []},
                    {"unit_id": "u7", "kind": "letter", "start_block_id": "p0005-b0001", "end_block_id": "p0005-b0003", "block_ids": ["p0005-b0001", "p0005-b0002", "p0005-b0003"], "children": []},
                    {"unit_id": "u8", "kind": "letter", "start_block_id": "p0006-b0001", "end_block_id": "p0006-b0003", "block_ids": ["p0006-b0001", "p0006-b0002", "p0006-b0003"], "children": []},
                ],
            },
        ],
    }
    cleaned = coalesce_phantom_plan_units(plan, blks)
    s1_u = cleaned["sections"][0]["units"]
    s2_u = cleaned["sections"][1]["units"]
    assert [u["kind"] for u in s1_u] == ["narrative", "letter"]
    assert [u["kind"] for u in s2_u[:4]] == ["editorial_bridge", "editorial_bridge", "letter", "letter"]
    assert s2_u[1]["block_ids"] == ["p0003-b0002"]
    assert s2_u[2]["block_ids"] == ["p0003-b0003", "p0003-b0004"]
    assert s2_u[2]["label"] == "VII"

    pages = [
        make_page(p, [b for b in blks if b.page_number == p], printed_folio=str(p))
        for p in range(1, 7)
    ]
    ast = compile_collection_ast(pages, book_id="hygiene-test", structure_plan=plan, structure_overrides={})
    assert source_block_coverage(ast) == []
    ltr_viii = ast.letters[-2]
    assert ltr_viii.blocks[1].type == "body"
    assert ltr_viii.blocks[1].line_breaks_preserved is False
    assert ltr_viii.blocks[1].continues_to_next is True
    assert "overpraised" in (ltr_viii.blocks[1].plain_text + ltr_viii.blocks[2].plain_text)
    ltr_ix = ast.letters[-1]
    assert ltr_ix.blocks[1].type == "salutation"


def test_life_and_letters_coalesce_severed_headers_and_signed_excerpts() -> None:
    from lanterns.extraction.structure_pass import coalesce_phantom_plan_units

    blks = [
        # 1. Fused editorial_bridge: prior post-note + severed header + headnote w/ verse before headerless letter
        make_block("p0010-b0001", 10, "editorial", "Prior letter commentary."),
        make_block("p0010-b0002", 10, "letter_header", "43\nLONGFELLOW TO A CHILD"),
        make_block("p0010-b0003", 10, "editorial", "Headnote introducing the poet."),
        make_block("p0010-b0004", 10, "verse", "What would the world be to us?"),
        make_block("p0011-b0001", 11, "dateline", "Cambridge, March 1880."),
        make_block("p0011-b0002", 11, "body", "Thank you for your kind greeting."),
        make_block("p0011-b0003", 11, "signature", "H. W. L."),
        # 2. Calendared EIC missing-document stub with ornamental_break before numbered letter 99 -> MUST stay bridge
        make_block("p0012-b0001", 12, "letter_header", "98", epistolary_transition="starts_new_letter"),
        make_block("p0012-b0002", 12, "editorial", "[This document is missing from the collection.]"),
        make_block("p0012-b0003", 12, "ornamental_break", "* * *"),
        make_block("p0012-b0004", 12, "letter_header", "99", epistolary_transition="starts_new_letter"),
        make_block("p0012-b0005", 12, "body", "Right Worshipful Sirs, we arrived safely."),
        # 3. Complete numbered signed note misclassified as editorial_bridge (Bapu-Mira #174) -> rescued to letter
        make_block("p0013-b0001", 13, "letter_header", "174", epistolary_transition="starts_new_letter"),
        make_block("p0013-b0002", 13, "body", "Letter of 25th I never received."),
        make_block("p0013-b0003", 13, "signature", "M."),
        # 4. Chapter complete signed letter_excerpt -> promoted to standalone letter
        make_block("p0020-b0001", 20, "editorial", "In London the reformer replied as follows:"),
        make_block("p0020-b0002", 20, "body", "I had on the 27th the pleasure of your note.", epistolary_transition="starts_new_letter"),
        make_block("p0020-b0003", 20, "signature", "Rammohun Roy."),
        # 5. Chapter partial excerpt ending only in postscript without signature/valediction -> stays letter_excerpt
        make_block("p0021-b0001", 21, "body", "But (he adds) urgent business detained me here.", epistolary_transition="starts_new_letter"),
        make_block("p0021-b0002", 21, "postscript", "P.S.—I hope you escaped the influenza."),
    ]
    plan = {
        "schema_version": "1.0.0",
        "book_id": "life-letters-coalesce-test",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "epistolary_part",
                "title_plain": "Anthology",
                "start_block_id": "p0010-b0001",
                "end_block_id": "p0013-b0003",
                "units": [
                    {
                        "unit_id": "u1",
                        "kind": "editorial_bridge",
                        "start_block_id": "p0010-b0001",
                        "end_block_id": "p0010-b0004",
                        "block_ids": ["p0010-b0001", "p0010-b0002", "p0010-b0003", "p0010-b0004"],
                        "children": [],
                    },
                    {
                        "unit_id": "u2",
                        "kind": "letter",
                        "start_block_id": "p0011-b0001",
                        "end_block_id": "p0011-b0003",
                        "block_ids": ["p0011-b0001", "p0011-b0002", "p0011-b0003"],
                        "children": [],
                    },
                    {
                        "unit_id": "u3",
                        "kind": "editorial_bridge",
                        "start_block_id": "p0012-b0001",
                        "end_block_id": "p0012-b0003",
                        "block_ids": ["p0012-b0001", "p0012-b0002", "p0012-b0003"],
                        "children": [],
                    },
                    {
                        "unit_id": "u4",
                        "kind": "letter",
                        "start_block_id": "p0012-b0004",
                        "end_block_id": "p0012-b0005",
                        "block_ids": ["p0012-b0004", "p0012-b0005"],
                        "children": [],
                    },
                    {
                        "unit_id": "u5",
                        "kind": "editorial_bridge",
                        "start_block_id": "p0013-b0001",
                        "end_block_id": "p0013-b0003",
                        "block_ids": ["p0013-b0001", "p0013-b0002", "p0013-b0003"],
                        "children": [],
                    },
                ],
            },
            {
                "section_id": "sec-02",
                "kind": "chapter",
                "title_plain": "Chapter IX",
                "start_block_id": "p0020-b0001",
                "end_block_id": "p0021-b0002",
                "units": [
                    {
                        "unit_id": "u6",
                        "kind": "narrative",
                        "start_block_id": "p0020-b0001",
                        "end_block_id": "p0020-b0001",
                        "block_ids": ["p0020-b0001"],
                        "children": [],
                    },
                    {
                        "unit_id": "u7",
                        "kind": "letter_excerpt",
                        "start_block_id": "p0020-b0002",
                        "end_block_id": "p0020-b0003",
                        "block_ids": ["p0020-b0002", "p0020-b0003"],
                        "children": [],
                    },
                    {
                        "unit_id": "u8",
                        "kind": "letter_excerpt",
                        "start_block_id": "p0021-b0001",
                        "end_block_id": "p0021-b0002",
                        "block_ids": ["p0021-b0001", "p0021-b0002"],
                        "children": [],
                    },
                ],
            },
        ],
    }
    cleaned = coalesce_phantom_plan_units(plan, blks)
    s1 = cleaned["sections"][0]["units"]
    s2 = cleaned["sections"][1]["units"]
    assert [u["kind"] for u in s1] == ["editorial_bridge", "letter", "editorial_bridge", "letter", "letter"]
    assert s1[0]["block_ids"] == ["p0010-b0001"]
    assert s1[1]["block_ids"] == [
        "p0010-b0002",
        "p0010-b0003",
        "p0010-b0004",
        "p0011-b0001",
        "p0011-b0002",
        "p0011-b0003",
    ]
    assert s1[2]["block_ids"] == ["p0012-b0001", "p0012-b0002", "p0012-b0003"]
    assert s1[3]["block_ids"] == ["p0012-b0004", "p0012-b0005"]
    assert s1[4]["block_ids"] == ["p0013-b0001", "p0013-b0002", "p0013-b0003"]
    assert [u["kind"] for u in s2] == ["narrative", "letter", "letter_excerpt"]


def test_pass2c_biographical_boundary_candidates_and_mid_unit_narrative_split() -> None:
    from lanterns.extraction.structure_pass import _apply_boundary_verdict, _find_boundary_candidates

    blocks = [
        make_block("p0001-b0001", 1, "editorial", "He wrote from Bedford Square:"),
        make_block("p0001-b0002", 1, "salutation", "Sir,"),
        make_block("p0001-b0003", 1, "body", "I beg to acknowledge your favour."),
        make_block("p0001-b0004", 1, "signature", "Rammohun Roy."),
        make_block("p0002-b0001", 2, "blockquote", "Quoted excerpt from her letter."),
        make_block("p0002-b0002", 2, "editorial", "In the letters I have quoted, three traits stand out."),
        make_block("p0003-b0001", 3, "body", "Of her voyage to America we know very little."),
        make_block("p0004-b0001", 4, "body", "She arrived in New York in the summer."),
    ]
    units = [
        {
            "unit_id": "u1",
            "kind": "narrative",
            "start_block_id": "p0001-b0001",
            "end_block_id": "p0001-b0004",
            "block_ids": ["p0001-b0001", "p0001-b0002", "p0001-b0003", "p0001-b0004"],
            "children": [],
        },
        {
            "unit_id": "u2",
            "kind": "letter_excerpt",
            "start_block_id": "p0002-b0001",
            "end_block_id": "p0004-b0001",
            "block_ids": ["p0002-b0001", "p0002-b0002", "p0003-b0001", "p0004-b0001"],
            "children": [],
        },
    ]
    cands = _find_boundary_candidates(blocks, units, max_boundaries=20)
    cand_bids = {c["block"].block_id for c in cands}
    assert "p0001-b0002" in cand_bids
    assert "p0002-b0002" in cand_bids

    split_units = _apply_boundary_verdict(units, blocks, "p0002-b0002", "narrative_or_document")
    assert len(split_units) == 3
    assert split_units[1]["kind"] == "letter_excerpt"
    assert split_units[1]["block_ids"] == ["p0002-b0001"]
    assert split_units[2]["kind"] == "narrative"
    assert split_units[2]["block_ids"] == ["p0002-b0002", "p0003-b0001", "p0004-b0001"]


