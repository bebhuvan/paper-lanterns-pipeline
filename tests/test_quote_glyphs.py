"""Book-attested quote-glyph harmonization (D36): straight quotes in curly-typeset books become curly."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lanterns.core.tags import strip_constrained_tags
from lanterns.extraction.pipeline import resolve_compile_pages
from lanterns.extraction.quote_glyphs import (
    CURLY_ATTESTATION_MIN,
    book_prints_curly_quotes,
    curl_straight_quotes,
    harmonize_quote_glyphs,
)
from tests.conftest import make_block, make_page


@pytest.mark.parametrize(
    ("straight", "curly"),
    [
        ("don't and Dostoevsky's", "don’t and Dostoevsky’s"),
        ("the boys' books", "the boys’ books"),
        ('He said "Thus the scribe" and left.', "He said “Thus the scribe” and left."),
        ('the same logic "?', "the same logic ”?"),
        ('saying that " a rocket" rose', "saying that “ a rocket” rose"),
        ('Sippar "; in that case', "Sippar ”; in that case"),
        ('way of working<sup>1</sup>". I had', "way of working<sup>1</sup>”. I had"),
        ("the second \"<i>Dewán</i>\"", "the second “<i>Dewán</i>”"),
        ("He wrote 'O Goddess' and '40", "He wrote ‘O Goddess’ and ’40"),
        ("'\"Now,\" he said,'", "‘“Now,” he said,’"),
        ('a wall 5\' 3" high', 'a wall 5\' 3" high'),
        ("But 't is very possible", "But ’t is very possible"),
        ("'T were well and 't was fitting", "’T were well and ’t was fitting"),
        ("<i>'Tis</i> likely and I 'm sure, I 'll see, I 've gone, Thou 'rt", "<i>’Tis</i> likely and I ’m sure, I ’ll see, I ’ve gone, Thou ’rt"),
        ("There 's General ——'s conduct and ship ['s] lading", "There ’s General ——’s conduct and ship [’s] lading"),
        ("we 're ready 'mid shadows vs 're puro,' and 'd——d Scotsmen.' and 'M. V.,'", "we ’re ready ’mid shadows vs ‘re puro,’ and ‘d——d Scotsmen.’ and ‘M. V.,’"),
    ],
)
def test_curl_straight_quotes_by_context(straight: str, curly: str) -> None:
    assert curl_straight_quotes(straight) == curly


def test_curling_never_changes_length_or_tags() -> None:
    text = "<i>'Tis</i> \"strange\"<fnref>2</fnref> — 'very' so"
    out = curl_straight_quotes(text)
    assert len(out) == len(text)
    assert strip_constrained_tags(out).replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"') == strip_constrained_tags(text)


def _curly_page(n: int, count: int) -> object:
    return make_page(n, [make_block(f"c{n}", n, "body", "“a”" * (count // 2), reading_order=0)])


def test_book_needs_enough_curly_glyphs_to_be_attested() -> None:
    few = [_curly_page(1, CURLY_ATTESTATION_MIN - 2)]
    many = [_curly_page(1, CURLY_ATTESTATION_MIN)]
    assert not book_prints_curly_quotes(few)
    assert book_prints_curly_quotes(many)


def test_harmonize_curls_prose_but_leaves_tables_furniture_and_unattested_books() -> None:
    straight = make_page(
        2,
        [
            make_block("b1", 2, "body", "It's \"done\".", reading_order=0),
            make_block("b2", 2, "table_row", 'Cloves " " 115', reading_order=1),
            make_block("b3", 2, "running_header", "SMITH'S LETTERS", reading_order=2),
        ],
    )
    out = harmonize_quote_glyphs([_curly_page(1, CURLY_ATTESTATION_MIN), straight])
    blocks = out[1].blocks
    assert blocks[0].tagged_text == "It’s “done”."
    assert blocks[0].plain_text == "It’s “done”."
    assert blocks[1].tagged_text == 'Cloves " " 115'
    assert blocks[2].tagged_text == "SMITH'S LETTERS"
    unattested = harmonize_quote_glyphs([straight])
    assert unattested[0].blocks[0].tagged_text == "It's \"done\"."


def test_compile_pages_from_a_run_are_harmonized(tmp_path: Path) -> None:
    run_dir = tmp_path / "run"
    (run_dir / "ir").mkdir(parents=True)
    pages = [_curly_page(1, CURLY_ATTESTATION_MIN), make_page(2, [make_block("b", 2, "body", "Toru's letter", reading_order=0)])]
    (run_dir / "ir" / "pages.json").write_text(json.dumps([p.model_dump() for p in pages]), encoding="utf-8")
    resolved, _ = resolve_compile_pages(None, run_dir, "b", "r", tmp_path)
    assert resolved[1].blocks[0].tagged_text == "Toru’s letter"
