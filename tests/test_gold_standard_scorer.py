"""Gold-standard transcription scorer (D33): character accuracy, diplomatic-character survival and structure."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lanterns.validation.gold_standard import (
    GoldPage,
    GoldScoringError,
    anchored_edit_distance,
    draft_gold_from_prediction,
    load_gold_pages,
    score_gold_page,
    score_gold_set,
)
from tests.conftest import REPO_ROOT, make_block, make_page


def _gold(blocks: list[dict], **extra: object) -> GoldPage:
    doc = {
        "schema_version": "1.0.0",
        "page_id": "g1",
        "verification": {"status": "human_verified", "drafted_from": "test", "checked_by": ["tester"]},
        "continues_from_prev": False,
        "continues_to_next": False,
        "blocks": blocks,
    }
    doc.update(extra)
    return GoldPage.model_validate(doc)


NEWTON_GOLD = [
    {"type": "folio", "text": "[ 11 ]"},
    {"type": "body", "text": "I take it to be a very ſtrong one, but more adviſable to let it ſleep."},
    {"type": "valediction", "text": "Your moſt humble Servant,"},
    {"type": "signature", "text": "<sc>Is. Newton</sc>"},
]


def test_edit_distance_is_exact_on_small_cases() -> None:
    assert anchored_edit_distance("kitten", "sitting") == 3
    assert anchored_edit_distance("", "abc") == 3
    assert anchored_edit_distance("abc", "abc") == 0
    assert anchored_edit_distance(["a", "b"], ["a", "c", "b"]) == 1


def test_perfect_prediction_scores_zero_error_and_full_recall() -> None:
    gold = _gold(NEWTON_GOLD)
    pred = make_page(
        13,
        [
            make_block(f"b{i}", 13, b["type"], b["text"], reading_order=i)  # type: ignore[arg-type]
            for i, b in enumerate(NEWTON_GOLD)
        ],
    )
    s = score_gold_page(gold, pred.model_dump())
    assert s["cer"] == 0.0
    assert s["wer"] == 0.0
    assert s["diplomatic_char_recall"] == 1.0
    assert s["block_type_accuracy"] == 1.0


def test_modernized_long_s_is_counted_as_character_errors_and_lost_diplomatic_chars() -> None:
    gold = _gold(NEWTON_GOLD)
    modern = [dict(b) for b in NEWTON_GOLD]
    modern[1]["text"] = modern[1]["text"].replace("ſ", "s")
    pred = make_page(13, [make_block(f"b{i}", 13, b["type"], b["text"], reading_order=i) for i, b in enumerate(modern)])  # type: ignore[arg-type]
    s = score_gold_page(gold, pred.model_dump())
    assert s["char_errors"] == 3
    assert s["diplomatic_chars_total"] == 4  # three in body + one in valediction
    assert s["diplomatic_chars_kept"] == 1
    assert s["cer"] > 0


def test_furniture_is_excluded_but_leaked_furniture_counts_as_insertion() -> None:
    gold = _gold(NEWTON_GOLD)
    leaked = [dict(b) for b in NEWTON_GOLD]
    leaked[0]["type"] = "body"  # folio leaked into reading text
    pred = make_page(13, [make_block(f"b{i}", 13, b["type"], b["text"], reading_order=i) for i, b in enumerate(leaked)])  # type: ignore[arg-type]
    s = score_gold_page(gold, pred.model_dump())
    assert s["char_errors"] == len("[ 11 ]") + 1  # text plus the joining separator


def test_wrong_block_type_lowers_structure_accuracy_and_reports_confusion() -> None:
    gold = _gold(NEWTON_GOLD)
    wrong = [dict(b) for b in NEWTON_GOLD]
    wrong[2]["type"] = "body"  # valediction merged-as-body
    pred = make_page(13, [make_block(f"b{i}", 13, b["type"], b["text"], reading_order=i) for i, b in enumerate(wrong)])  # type: ignore[arg-type]
    s = score_gold_page(gold, pred.model_dump())
    assert s["block_type_accuracy"] == pytest.approx(2 / 3, abs=1e-4)
    assert s["type_confusions"] == [{"gold": "valediction", "predicted": "body", "text_prefix": "Your moſt humble Servant,"}]


def test_letter_starts_footnote_callouts_and_continuations_are_scored() -> None:
    gold = _gold(
        [
            {"type": "letter_header", "text": "II.", "epistolary_transition": "starts_new_letter"},
            {"type": "body", "text": "As I said<fnref>1</fnref> before<fnref>2</fnref>."},
            {"type": "footnote", "text": "A note.", "note_label": "1"},
            {"type": "footnote", "text": "Another.", "note_label": "2"},
        ],
        continues_from_prev=False,
        continues_to_next=True,
    )
    pred = make_page(
        5,
        [
            make_block("b0", 5, "letter_header", "II.", reading_order=0),
            make_block("b1", 5, "body", "As I said<fnref>1</fnref> before<sup>2</sup>.", reading_order=1, continues_to_next=False),
            make_block("b2", 5, "footnote", "A note.", reading_order=2, note_label="1"),
            make_block("b3", 5, "footnote", "Another.", reading_order=3, note_label="2"),
        ],
    )
    s = score_gold_page(gold, pred.model_dump())
    assert s["letter_starts"] == {"gold": 1, "predicted": 0, "matched": 0}
    assert s["fnref"] == {"gold": 2, "predicted": 1, "matched": 1}
    assert s["continues_from_prev_ok"] is True
    assert s["continues_to_next_ok"] is False


def test_wire_format_predictions_are_accepted() -> None:
    gold = _gold(NEWTON_GOLD)
    wire = {"blocks": [{"type": b["type"], "text": b["text"], "bbox": [0, 0, 1, 1]} for b in NEWTON_GOLD]}
    assert score_gold_page(gold, wire)["cer"] == 0.0


def test_gold_set_micro_averages_and_flags_unverified_gold(tmp_path: Path) -> None:
    exam = tmp_path / "exam"
    (exam / "gold").mkdir(parents=True)
    (exam / "manifest.json").write_text(
        json.dumps({"pages": [{"exam_id": "t1", "split": "tuning"}, {"exam_id": "h1", "split": "held_out"}]}),
        encoding="utf-8",
    )
    for pid, status in (("t1", "human_verified"), ("h1", "model_checked")):
        doc = _gold(NEWTON_GOLD).model_dump()
        doc["page_id"] = pid
        doc["verification"]["status"] = status
        (exam / "gold" / f"{pid}.json").write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    preds = tmp_path / "preds"
    preds.mkdir()
    perfect = make_page(13, [make_block(f"b{i}", 13, b["type"], b["text"], reading_order=i) for i, b in enumerate(NEWTON_GOLD)])  # type: ignore[arg-type]
    (preds / "t1.json").write_text(perfect.model_dump_json(), encoding="utf-8")
    res = score_gold_set(exam, preds)
    assert res["pages_scored"] == 1
    assert res["missing_predictions"] == ["h1"]
    assert res["provisional"] is True
    assert res["verification_counts"] == {"human_verified": 1, "model_checked": 1}
    assert res["splits"]["tuning"]["cer"] == 0.0
    assert res["splits"]["held_out"]["pages"] == 0


def test_gold_file_must_match_its_filename_and_manifest(tmp_path: Path) -> None:
    exam = tmp_path / "exam"
    (exam / "gold").mkdir(parents=True)
    (exam / "manifest.json").write_text(json.dumps({"pages": [{"exam_id": "t1", "split": "tuning"}]}), encoding="utf-8")
    doc = _gold(NEWTON_GOLD).model_dump()
    doc["page_id"] = "other"
    (exam / "gold" / "t1.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(GoldScoringError):
        load_gold_pages(exam)


def test_draft_from_prediction_is_marked_draft_and_keeps_text() -> None:
    pred = make_page(13, [make_block(f"b{i}", 13, b["type"], b["text"], reading_order=i) for i, b in enumerate(NEWTON_GOLD)])  # type: ignore[arg-type]
    draft = draft_gold_from_prediction("t1", pred.model_dump(), drafted_from="mock-v1")
    assert draft.verification.status == "draft"
    assert [b.text for b in draft.blocks] == [b["text"] for b in NEWTON_GOLD]


def test_repository_gold_files_are_valid() -> None:
    exam = REPO_ROOT / "benchmarks" / "epistolary_exam"
    for page in load_gold_pages(exam).values():
        assert page.blocks, page.page_id


def test_gold_draft_command_writes_draft_and_refuses_to_overwrite(tmp_path: Path) -> None:
    from lanterns.cli import main

    exam = tmp_path / "exam"
    exam.mkdir()
    pred = make_page(13, [make_block(f"b{i}", 13, b["type"], b["text"], reading_order=i) for i, b in enumerate(NEWTON_GOLD)])  # type: ignore[arg-type]
    pred_path = tmp_path / "pred.json"
    pred_path.write_text(pred.model_dump_json(), encoding="utf-8")
    args = ["--root", str(tmp_path), "gold-draft", "t1", "--from-prediction", str(pred_path), "--exam-dir", str(exam)]
    assert main(args) == 0
    written = json.loads((exam / "gold" / "t1.json").read_text(encoding="utf-8"))
    assert written["verification"]["status"] == "draft"
    assert main(args) == 1


def test_printers_space_before_punctuation_is_not_an_error() -> None:
    gold = _gold([{"type": "body", "text": "What days! he adds: so it is; is it? করেন।"}])
    pred = {"blocks": [{"type": "body", "text": "What days ! he adds : so it is ; is it ? করেন ।"}]}
    assert score_gold_page(gold, pred)["char_errors"] == 0


def test_letter_case_inside_small_caps_is_not_an_error_but_lost_small_caps_case_is() -> None:
    gold = _gold([{"type": "letter_header", "text": "[18.] <sc>Napoleon to Joseph.</sc>"}])
    same = {"blocks": [{"type": "letter_header", "text": "[18.] <sc>NAPOLEON TO JOSEPH.</sc>"}]}
    untagged = {"blocks": [{"type": "letter_header", "text": "[18.] Napoleon to Joseph."}]}
    assert score_gold_page(gold, same)["char_errors"] == 0
    assert score_gold_page(gold, untagged)["char_errors"] > 0


def test_gold_only_pages_are_listed_and_their_scan_hash_is_checked(tmp_path: Path) -> None:
    exam = tmp_path / "exam"
    (exam / "gold").mkdir(parents=True)
    (exam / "pages").mkdir()
    (exam / "pages" / "g9.png").write_bytes(b"scan")
    manifest = {
        "pages": [],
        "gold_pages": [{"page_id": "g9", "split": "held_out", "page_image": "pages/g9.png", "page_sha256": "0" * 64}],
    }
    (exam / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    doc = _gold(NEWTON_GOLD).model_dump()
    doc["page_id"] = "g9"
    (exam / "gold" / "g9.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(GoldScoringError, match="sha256"):
        load_gold_pages(exam)
    import hashlib

    manifest["gold_pages"][0]["page_sha256"] = hashlib.sha256(b"scan").hexdigest()
    (exam / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert list(load_gold_pages(exam)) == ["g9"]


def test_spaces_inside_curly_quotes_are_typesetting_not_text() -> None:
    gold = _gold([{"type": "body", "text": "He said “Thus the scribe” and ‘Gaj Pati’ left."}])
    pred = {"blocks": [{"type": "body", "text": "He said “ Thus the scribe ” and ‘ Gaj Pati ’ left."}]}
    assert score_gold_page(gold, pred)["char_errors"] == 0


def test_a_footnote_repeating_its_own_marker_is_not_an_error() -> None:
    gold = _gold([{"type": "footnote", "text": "It was his custom.", "note_label": "*"}])
    for text in ("* It was his custom.", "<sup>*</sup> It was his custom.", "It was his custom."):
        pred = {"blocks": [{"type": "footnote", "text": text, "note_label": "*"}]}
        assert score_gold_page(gold, pred)["char_errors"] == 0, text


def test_space_before_comma_and_bracketed_callout_labels_are_normalized() -> None:
    gold = _gold([{"type": "body", "text": "Il fut surpris, que<fnref>(1)</fnref> non."}])
    pred = {"blocks": [{"type": "body", "text": "Il fut surpris , que<fnref>1</fnref> non."}]}
    s = score_gold_page(gold, pred)
    assert s["fnref"] == {"gold": 1, "predicted": 1, "matched": 1}
    assert s["char_errors"] == 2  # only the parentheses printed around the callout differ


def test_dot_leaders_in_table_rows_are_ignored_but_prose_ellipses_count() -> None:
    gold = _gold(
        [
            {"type": "table_row", "text": "Cloves . . . . . . 115⅜"},
            {"type": "body", "text": "He went away. . . . But"},
        ]
    )
    pred = {
        "blocks": [
            {"type": "table_row", "text": "Cloves 115⅜"},
            {"type": "body", "text": "He went away. But"},
        ]
    }
    assert score_gold_page(gold, pred)["char_errors"] == len(" . . .")
