"""Gold review page and human-review intake (D35)."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from lanterns.renderers.gold_review import render_gold_review
from lanterns.validation.gold_standard import GoldScoringError, apply_gold_review, load_gold_pages

SCAN = b"\x89PNG fake scan"


def _exam(tmp_path: Path, text: str = "I am, Sir, your moſt humble Servant.") -> Path:
    exam = tmp_path / "exam"
    (exam / "gold").mkdir(parents=True)
    (exam / "pages").mkdir()
    (exam / "pages" / "g1.png").write_bytes(SCAN)
    manifest = {
        "pages": [],
        "gold_pages": [
            {
                "page_id": "g1",
                "split": "tuning",
                "page_image": "pages/g1.png",
                "page_sha256": hashlib.sha256(SCAN).hexdigest(),
                "book_id": "b1",
                "year": 1756,
            }
        ],
    }
    (exam / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    gold = {
        "schema_version": "1.0.0",
        "page_id": "g1",
        "verification": {"status": "model_checked", "drafted_from": "m", "checked_by": ["ai"], "notes": "Uncertain: 'moſt'."},
        "continues_from_prev": False,
        "continues_to_next": False,
        "blocks": [{"type": "body", "text": text}, {"type": "signature", "text": "<sc>Newton</sc>"}],
    }
    (exam / "gold" / "g1.json").write_text(json.dumps(gold, ensure_ascii=False), encoding="utf-8")
    return exam


def _base_sha(exam: Path) -> str:
    return hashlib.sha256((exam / "gold" / "g1.json").read_bytes()).hexdigest()


def _review(exam: Path, *, verified: bool, blocks: list[dict] | None = None, base: str | None = None) -> dict:
    page = json.loads((exam / "gold" / "g1.json").read_text(encoding="utf-8"))
    if blocks is not None:
        page["blocks"] = blocks
    return {
        "schema": "gold-review-v1",
        "pages": [{"page_id": "g1", "base_sha256": base or _base_sha(exam), "verified": verified, "page": page, "comment": ""}],
    }


def test_review_page_is_safe_dom_with_strict_csp_and_copies_scans(tmp_path: Path) -> None:
    exam = _exam(tmp_path, text="Hostile </script><img src=x onerror=alert(1)> text")
    out = tmp_path / "review"
    render_gold_review(exam, out)
    html = (out / "index.html").read_text(encoding="utf-8")
    js = (out / "review.js").read_text(encoding="utf-8")
    assert "Content-Security-Policy" in html
    assert "script-src 'self'" in html and "default-src 'none'" in html
    assert (out / "pages" / "g1.png").read_bytes() == SCAN
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert banned not in js
    data = re.search(r'<script type="application/json" id="gold-data">(.*?)</script>', html, re.DOTALL)
    assert data is not None
    assert "</script>" not in data.group(1)
    payload = json.loads(data.group(1))
    assert payload["pages"][0]["page"]["blocks"][0]["text"].startswith("Hostile </script>")
    assert payload["pages"][0]["base_sha256"] == _base_sha(exam)
    assert "signature" in payload["block_types"]


def test_verified_review_marks_page_human_verified_and_records_reviewer(tmp_path: Path) -> None:
    exam = _exam(tmp_path)
    summary = apply_gold_review(exam, _review(exam, verified=True), reviewer="Bhuvan", today="2026-12-02")
    page = load_gold_pages(exam)["g1"]
    assert page.verification.status == "human_verified"
    assert page.verification.checked_by == ["ai", "Bhuvan"]
    assert page.verification.checked_on == "2026-12-02"
    assert summary == [{"page_id": "g1", "verified": True, "blocks_changed": 0}]


def test_edits_without_verification_are_applied_but_status_is_kept(tmp_path: Path) -> None:
    exam = _exam(tmp_path)
    new_blocks = [{"type": "body", "text": "I am, Sir, your moſt humble Servant,"}, {"type": "signature", "text": "<sc>Newton</sc>"}]
    summary = apply_gold_review(exam, _review(exam, verified=False, blocks=new_blocks), reviewer="Bhuvan", today="2026-12-02")
    page = load_gold_pages(exam)["g1"]
    assert page.verification.status == "model_checked"
    assert page.blocks[0].text.endswith("Servant,")
    assert "Human review by Bhuvan on 2026-12-02: 1 block(s) changed" in page.verification.notes
    assert summary[0]["blocks_changed"] == 1


def test_review_refuses_when_gold_changed_since_export(tmp_path: Path) -> None:
    exam = _exam(tmp_path)
    with pytest.raises(GoldScoringError, match="changed since"):
        apply_gold_review(exam, _review(exam, verified=True, base="0" * 64), reviewer="Bhuvan", today="2026-12-02")
    assert load_gold_pages(exam)["g1"].verification.status == "model_checked"


def test_review_requires_reviewer_and_valid_blocks_and_normalizes_text(tmp_path: Path) -> None:
    exam = _exam(tmp_path)
    with pytest.raises(GoldScoringError, match="reviewer"):
        apply_gold_review(exam, _review(exam, verified=True), reviewer="  ", today="2026-12-02")
    with pytest.raises(GoldScoringError):
        apply_gold_review(exam, _review(exam, verified=True, blocks=[{"type": "nonsense", "text": "x"}]), reviewer="B", today="2026-12-02")
    decomposed = "Café"
    apply_gold_review(exam, _review(exam, verified=False, blocks=[{"type": "body", "text": decomposed}]), reviewer="B", today="2026-12-02")
    assert load_gold_pages(exam)["g1"].blocks[0].text == "Café"


def test_a_failing_page_leaves_every_page_untouched(tmp_path: Path) -> None:
    exam = _exam(tmp_path)
    good = _review(exam, verified=True)["pages"][0]
    bad = dict(good, page_id="missing")
    with pytest.raises(GoldScoringError):
        apply_gold_review(exam, {"schema": "gold-review-v1", "pages": [good, bad]}, reviewer="B", today="2026-12-02")
    assert load_gold_pages(exam)["g1"].verification.status == "model_checked"


def test_gold_intake_command_round_trip(tmp_path: Path) -> None:
    from lanterns.cli import main

    exam = _exam(tmp_path)
    review_path = tmp_path / "review.json"
    review_path.write_text(json.dumps(_review(exam, verified=True), ensure_ascii=False), encoding="utf-8")
    assert main(["--root", str(tmp_path), "gold-intake", str(review_path), "--reviewer", "Bhuvan", "--exam-dir", str(exam)]) == 0
    assert load_gold_pages(exam)["g1"].verification.status == "human_verified"
