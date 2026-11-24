"""Test-first WS-07 regression suite covering A7-18 (exam scorer) & A7-19 (multi-page/geometry/packaging)."""

from __future__ import annotations

import json
from pathlib import Path

from lanterns.core.models import PageIR
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.renderers import render_complete_edition
from lanterns.validation.architecture_guard import _score_single_exam_case, evaluate_epistolary_exam
from lanterns.validation.compiled_gate import validate_compiled_edition
from tests.conftest import make_block, make_page


def _write_exam(tmp_path: Path, exp_t: dict, exp_h: dict, pred_t: object, pred_h: object) -> tuple[Path, Path]:
    edir = tmp_path / "exam"
    (edir / "expectations").mkdir(parents=True)
    pdir = tmp_path / "preds"
    pdir.mkdir(parents=True)
    (edir / "manifest.json").write_text(
        json.dumps(
            {
                "cases": [
                    {"case_id": "t1", "split": "tuning", "book_id": "b1", "expectation_file": "expectations/t1.json"},
                    {"case_id": "h1", "split": "held_out", "book_id": "b2", "expectation_file": "expectations/h1.json"},
                ]
            }
        ),
        encoding="utf-8",
    )
    (edir / "expectations" / "t1.json").write_text(json.dumps(exp_t), encoding="utf-8")
    (edir / "expectations" / "h1.json").write_text(json.dumps(exp_h), encoding="utf-8")
    (pdir / "t1.json").write_text(
        pred_t.model_dump_json() if isinstance(pred_t, PageIR) else json.dumps(pred_t),
        encoding="utf-8",
    )
    (pdir / "h1.json").write_text(
        pred_h.model_dump_json() if isinstance(pred_h, PageIR) else json.dumps(pred_h),
        encoding="utf-8",
    )
    return edir, pdir


def test_a7_18_exam_scorer_enforces_leaks_block_types_transitions_and_flags(tmp_path: Path) -> None:
    # Mimics exam_01 with subtle bugs: leaked running header in body, modernized 'strong', missing valediction/dateline/signature,
    # wrong continues_from_prev_page, spurious postscript, plus curly-quote/dash leak equivalence.
    bad_page = make_page(
        13,
        [
            make_block("p0013-b0001", 13, "running_header", "LET-"),
            make_block("p0013-b0002", 13, "body", "It is ſtrong and strong in GOETHE'S LETTERS — G.C.-4. NEWTON Decemb. 10, 1692 Your moſt humble Servant"),
            make_block("p0013-b0003", 13, "postscript", "Spurious PS"),
            make_block("p0013-b0004", 13, "body", "Unclosed trailing body"),
        ],
        printed_folio="11",
    )
    exp = {
        "expected_printed_folio": "11",
        "expected_letter_count": 1,
        "expected_new_letter_starts": 1,  # bug: page has 0 starts_new_letter
        "continues_from_prev_page": True,
        "continues_to_next_page": False,
        "has_postscript": False,
        "has_address_block": True,
        "has_enclosure": True,
        "expected_block_types_present": ["body", "valediction", "dateline", "signature"],
        "must_contain_exact": ["ſtrong", "NEWTON", "Decemb. 10, 1692", "Your moſt humble Servant"],
        "must_not_modernize_or_leak": ["strong", "LET-", "GOETHE’S LETTERS", "G.C.–4"],
    }
    passed, reasons = _score_single_exam_case({"book_id": "newton"}, exp, bad_page, cid="exam_01", require_prediction=True)
    assert passed is False
    joined = " | ".join(reasons)
    assert "strong" in joined  # must_not_modernize_or_leak detected
    assert "GOETHE’S LETTERS" in joined
    assert "G.C.–4" in joined
    assert "valediction" in joined
    assert "expected_new_letter_starts" in joined or "new_letter_starts" in joined
    assert "continues_to_next=True != False" in joined
    assert "has_postscript" in joined or "postscript" in joined
    assert "has_address_block" in joined or "address_block" in joined
    assert "has_enclosure" in joined or "enclosure" in joined

    # Realistic letter-level continuation (exam_01 / exam_05 semantics):
    # - exam_01 style: starts with indented new paragraph (continues_from_prev=False on block, True for letter!),
    #   ends cleanly at valediction -> dateline -> signature (continues_to_next_page=False).
    exam01_real = make_page(
        13,
        [
            make_block("p0013-b0001", 13, "running_header", "LET-"),
            make_block("p0013-b0002", 13, "body", "There is yet another Argument, not ſtrong.", continues_from_prev=False),
            make_block("p0013-b0003", 13, "valediction", "Your moſt humble Servant"),
            make_block("p0013-b0004", 13, "dateline", "Decemb. 10, 1692"),
            make_block("p0013-b0005", 13, "signature", "NEWTON"),
        ],
        printed_folio="11",
    )
    exp_01 = {
        "expected_printed_folio": "11",
        "expected_letter_count": 1,
        "expected_new_letter_starts": 0,
        "continues_from_prev_page": True,
        "continues_to_next_page": False,
        "has_postscript": False,
        "has_address_block": False,
        "has_enclosure": False,
        "expected_block_types_present": ["body", "valediction", "dateline", "signature"],
        "must_contain_exact": ["ſtrong", "NEWTON", "Decemb. 10, 1692", "Your moſt humble Servant"],
        "must_not_modernize_or_leak": ["strong", "LET-"],
    }
    ok_01, r_01 = _score_single_exam_case({"book_id": "newton"}, exp_01, exam01_real, cid="exam_01", require_prediction=True)
    assert ok_01 is True, r_01

    # - exam_05 style: starts with verse (continues_from_prev=False on block, True for letter!),
    #   ends on list_item before a continuing footnote -> continues_to_next_page=True WITHOUT relying on footnote flag.
    exam05_real = make_page(
        22,
        [
            make_block("p0022-b0001", 22, "verse", "Satyakāma verse.", continues_from_prev=False),
            make_block("p0022-b0002", 22, "letter_header", "II", epistolary_transition="starts_new_letter"),
            make_block("p0022-b0003", 22, "body", "Closing body item", continues_to_next=False),
            make_block("p0022-b0004", 22, "footnote", "explana-", note_label="2", continues_to_next=True),
        ],
        printed_folio="22",
    )
    exp_05 = {
        "expected_printed_folio": "22",
        "expected_new_letter_starts": 1,
        "continues_from_prev_page": True,
        "continues_to_next_page": True,
        "expected_footnote_labels": ["2"],
    }
    ok_05, r_05 = _score_single_exam_case({"book_id": "vivek"}, exp_05, exam05_real, cid="exam_05", require_prediction=True)
    assert ok_05 is True, r_05

    # - enclosure + address_block + starts_new_letter page
    good_enc = make_page(
        26,
        [
            make_block("p0026-b0001", 26, "letter_header", "II.", epistolary_transition="starts_new_letter"),
            make_block("p0026-b0002", 26, "address_block", "For Dr. Bentley"),
            make_block("p0026-b0003", 26, "body", "Enclosed copy.", epistolary_transition="starts_enclosure", continues_to_next=True),
        ],
        printed_folio="26",
    )
    exp_enc = {
        "expected_printed_folio": "26",
        "expected_new_letter_starts": 1,
        "continues_from_prev_page": False,
        "continues_to_next_page": True,
        "has_address_block": True,
        "has_enclosure": True,
    }
    ok_enc, r_enc = _score_single_exam_case({"book_id": "goethe"}, exp_enc, good_enc, cid="exam_04", require_prediction=True)
    assert ok_enc is True, r_enc

    # Malformed prediction JSON must fail only that case instead of crashing evaluate_epistolary_exam
    edir, pdir = _write_exam(tmp_path, exp_01, exp_05, "{bad json", [])
    (pdir / "t1.json").write_text("{bad json", encoding="utf-8")
    mal_res = evaluate_epistolary_exam(tmp_path, exam_dir=edir, predictions_dir=pdir, require_predictions=True)
    assert mal_res["ok"] is False
    msgs = {f["case_id"]: f["message"] for f in mal_res["failures"]}
    assert "invalid prediction" in msgs["t1"]
    assert "empty prediction" in msgs["h1"]

    # Verbatim check must NOT fold redaction dashes (B2: "Dear A--" must fail must_contain_exact ["Dear A——"])
    dash_bad = make_page(88, [make_block("p0088-b0001", 88, "salutation", "Dear A--")])
    d_ok, d_reasons = _score_single_exam_case(
        {"book_id": "faraday"},
        {"must_contain_exact": ["Dear A——"]},
        dash_bad,
        cid="exam_03",
        require_prediction=True,
    )
    assert d_ok is False
    assert any("Dear A——" in r for r in d_reasons)


def test_a7_19_multi_page_seam_bbox_geometry_and_full_packaging_regression(tmp_path: Path) -> None:
    # 1) Multi-page exam prediction catches transposed & clamped degenerate bboxes
    p_good_1 = make_page(
        85,
        [
            make_block("p0085-b0001", 85, "letter_header", "LETTER X.", epistolary_transition="starts_new_letter"),
            make_block("p0085-b0002", 85, "body", "First half ending in", continues_to_next=True, bbox=[100, 120, 880, 420]),
            make_block("p0085-b0003", 85, "footnote", "Editorial note.", note_label="*", bbox=[100, 760, 880, 840]),
        ],
    )
    p_good_2 = make_page(
        86,
        [
            make_block("p0086-b0001", 86, "body", "continuation sentence.", continues_from_prev=True, bbox=[100, 120, 880, 260]),
        ],
    )
    p_bad_geom = make_page(
        86,
        [
            # Transposed and clamped edge degenerate bbox [158, 999, 1000, 1000]
            make_block("p0086-b0005", 86, "body", "Clamped text", bbox=[158, 999, 1000, 1000]),
        ],
    )
    exp_multi = {
        "expected_letter_count": 1,
        "must_contain_exact": ["First half ending in", "continuation sentence."],
        "expect_no_transposed_bbox": True,
        "expect_no_clamped_bbox": True,
    }
    exp_single = {
        "expected_letter_count": 1,
        "must_contain_exact": ["First half ending in"],
    }
    edir, pdir = _write_exam(
        tmp_path,
        exp_single,
        exp_multi,
        p_good_1,
        {"pages": [p_good_1.model_dump(mode="json"), p_bad_geom.model_dump(mode="json")]},
    )
    bad_res = evaluate_epistolary_exam(tmp_path, exam_dir=edir, predictions_dir=pdir, require_predictions=True)
    assert bad_res["ok"] is False
    assert any("clamped" in f["message"].lower() or "bbox" in f["message"].lower() for f in bad_res["failures"])

    (pdir / "h1.json").write_text(
        json.dumps({"pages": [p_good_1.model_dump(mode="json"), p_good_2.model_dump(mode="json")]}),
        encoding="utf-8",
    )
    good_res = evaluate_epistolary_exam(tmp_path, exam_dir=edir, predictions_dir=pdir, require_predictions=True)
    assert good_res["ok"] is True, good_res["failures"]

    # 2) Pass-2 StructurePlan -> compiler -> 6-surface compiled_gate regression on multi-page seam
    plan = {
        "schema_version": "1.0",
        "book_id": "seam-regression",
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "epistolary_part",
                "title_plain": "Letters",
                "start_block_id": "p0085-b0001",
                "end_block_id": "p0086-b0001",
                "units": [
                    {
                        "unit_id": "u1",
                        "kind": "letter",
                        "start_block_id": "p0085-b0001",
                        "end_block_id": "p0086-b0001",
                        "block_ids": ["p0085-b0001", "p0085-b0002", "p0086-b0001"],
                        "label": "LETTER X.",
                    }
                ],
            }
        ],
    }
    ast = compile_collection_ast([p_good_1, p_good_2], book_id="seam-regression", title="Seam Regression", structure_plan=plan)
    assert len(ast.letters) == 1
    assert [b.block_id for b in ast.letters[0].blocks] == ["p0085-b0001", "p0085-b0002", "p0086-b0001"]

    ed_dir = tmp_path / "library" / "world-correspondence" / "seam-regression"
    render_complete_edition(ast, ed_dir, include_proofing=True)
    (ed_dir / "collection_ast.json").write_text(ast.model_dump_json(indent=2), encoding="utf-8")
    gate = validate_compiled_edition(ed_dir, ast, require_proofing=True)
    assert gate["ok"] is True, gate["errors"]
