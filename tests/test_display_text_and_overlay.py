"""Headlines, descriptions and page titles cut from printed text; the edition.toml overlay loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from lanterns.core.display_text import clip_words, letter_page_title, opening_headline
from lanterns.core.edition_overlay import EditionOverlayError, load_edition_overlay, parse_edition_overlay

XX = (
    "To-day, the 22nd of December, we were all taken to Semjonovsky Square. There the death-sentence was read "
    "to us, we were given the Cross to kiss, the dagger was broken over our heads."
)


def test_headline_is_the_first_sentence_when_it_fits() -> None:
    assert opening_headline(XX) == "To-day, the 22nd of December, we were all taken to Semjonovsky Square."


def test_headline_does_not_cut_at_initials_and_falls_back_to_a_clause_break() -> None:
    text = "I wrote to Mme. N. D. Fonvisin yesterday about the books, the money and the parcel that never came, and she answered."
    head = opening_headline(text)
    assert head.endswith("…") and "Mme. N. D. Fonvisin" in head and len(head) <= 91
    assert not head.startswith("I wrote to Mme.…")


def test_headline_without_punctuation_cuts_at_a_word() -> None:
    head = opening_headline("word " * 40)
    assert head.endswith("…") and len(head) <= 91 and not head[:-1].endswith(" ")


def test_short_text_is_returned_whole_and_description_clips_at_155() -> None:
    assert opening_headline("Dearest Brother,") == "Dearest Brother,"
    desc = clip_words(XX + " " + XX, 155)
    assert desc.endswith("…") and len(desc) <= 156


@pytest.mark.parametrize(
    ("sender", "recipient", "date", "want"),
    [
        ("Fyodor Dostoevsky", "his brother Michael", "22 December 1849", "Fyodor Dostoevsky to his brother Michael, 22 December 1849"),
        ("Fyodor Dostoevsky", "", "1854", "Fyodor Dostoevsky, 1854"),
        ("", "Maikov", "", "Letter to Maikov"),
        ("", "", "", "Letter"),
    ],
)
def test_page_title_degrades_gracefully(sender: str, recipient: str, date: str, want: str) -> None:
    assert letter_page_title(sender, recipient, date) == want


def test_overlay_maps_printed_names_and_rejects_conflicts_and_bad_periods(tmp_path: Path) -> None:
    overlay = parse_edition_overlay({"correspondents": [{"name": "Fyodor Dostoevsky", "printed": ["F. Dostoevsky"]}]})
    assert overlay.full_name("F. Dostoevsky") == "Fyodor Dostoevsky"
    assert overlay.full_name("Turgenev") == "Turgenev"
    with pytest.raises(EditionOverlayError):
        parse_edition_overlay({"correspondents": [{"name": "A", "printed": ["X"]}, {"name": "B", "printed": ["X"]}]})
    with pytest.raises(EditionOverlayError):
        parse_edition_overlay({"life_periods": [{"label": "A", "start": "1837", "end": "1849"}]})
    good = {"label": "A", "start": "1837", "end": "1849", "source": "p. xi"}
    with pytest.raises(EditionOverlayError):
        parse_edition_overlay({"life_periods": [good, {**good, "label": "B", "start": "1840", "end": "1850"}]})
    assert load_edition_overlay(tmp_path / "missing.toml").periods == ()


def test_overlay_survives_book_config_save(tmp_path: Path) -> None:
    """Regression: BookConfig.save() rewrites book.toml, so editorial data must live in edition.toml."""
    from lanterns.core.config import BookConfig
    from lanterns.core.paths import RepoPaths

    repo = RepoPaths.from_root(str(tmp_path))
    book_dir = repo.book_dir("save-test-1900")
    book_dir.mkdir(parents=True)
    (book_dir / "book.toml").write_text('[book]\nbook_id = "save-test-1900"\ntitle = "T"\n\n[[life_periods]]\nlabel = "X"\n', encoding="utf-8")
    (book_dir / "edition.toml").write_text(
        '[[life_periods]]\nlabel = "A"\nstart = "1837"\nend = "1849"\nsource = "p. xi"\n', encoding="utf-8"
    )
    BookConfig.load("save-test-1900", paths=repo).save(paths=repo)
    assert "life_periods" not in (book_dir / "book.toml").read_text(encoding="utf-8")
    assert load_edition_overlay(book_dir / "edition.toml").periods[0].label == "A"


def test_headline_does_not_cut_at_three_letter_titles_and_supports_unicode_capitals() -> None:
    text = "Yesterday I visited Mme. Stael in Geneva and we talked for hours about the future of Europe."
    head = opening_headline(text)
    assert head != "Yesterday I visited Mme."
    assert "Mme. Stael" in head

    fr = "Il écrivit la lettre. À Paris tout le monde parlait déjà de cette affaire très importante pour l'avenir."
    assert opening_headline(fr) == "Il écrivit la lettre."


def test_overlay_parses_about_people_and_links_and_rejects_bad_inputs() -> None:
    from lanterns.core.edition_overlay import PersonBio

    overlay = parse_edition_overlay(
        {
            "about": {"paragraphs": ["First intro paragraph.", "  Second paragraph.  "]},
            "people": [
                {
                    "name": "John Adams",
                    "dates": "1735–1826",
                    "bio": "Second President of the United States.",
                    "wikipedia": "https://en.wikipedia.org/wiki/John_Adams",
                },
                {"name": "Benjamin Rush", "bio": "Physician and signer of the Declaration."},
            ],
            "links": [{"label": "John Adams on Wikipedia", "url": "https://en.wikipedia.org/wiki/John_Adams"}],
        }
    )
    assert overlay.about == ("First intro paragraph.", "Second paragraph.")
    assert len(overlay.people) == 2
    assert isinstance(overlay.people[0], PersonBio)
    assert overlay.people[0].to_dict() == {
        "name": "John Adams",
        "bio": "Second President of the United States.",
        "dates": "1735–1826",
        "wikipedia": "https://en.wikipedia.org/wiki/John_Adams",
    }
    assert overlay.people[1].to_dict() == {
        "name": "Benjamin Rush",
        "bio": "Physician and signer of the Declaration.",
    }
    assert overlay.links[0].label == "John Adams on Wikipedia"
    assert overlay.links[0].url == "https://en.wikipedia.org/wiki/John_Adams"

    for bad in (
        {"about": "not a table"},
        {"about": {"paragraphs": "not a list"}},
        {"about": {"paragraphs": ["   "]}},
        {"people": "not a list"},
        {"people": [{"name": "A"}]},
        {"people": [{"name": "A", "bio": "B"}, {"name": "A", "bio": "B2"}]},
        {"people": [{"name": "A", "bio": "B", "wikipedia": "http://en.wikipedia.org/wiki/A"}]},
        {"links": [{"label": "Wiki", "url": "http://example.org"}]},
        {"links": [{"label": "", "url": "https://example.org"}]},
    ):
        with pytest.raises(EditionOverlayError):
            parse_edition_overlay(bad)


def test_bc_iso_date_sort_key_life_periods_and_header_paren_balance() -> None:
    from lanterns.core.display_text import is_valid_header_person_fragment
    from lanterns.core.edition_overlay import iso_date_sort_key

    assert iso_date_sort_key("-0067") < iso_date_sort_key("-0058-04") < iso_date_sort_key("-0056-08-04") < iso_date_sort_key("0386")

    bc_overlay = parse_edition_overlay(
        {
            "life_periods": [
                {"label": "Early Letters", "start": "-0067", "end": "-0058-04", "source": "Shuckburgh"},
                {"label": "Exile", "start": "-0058-04", "end": "-0056-08-04", "source": "Shuckburgh"},
            ]
        }
    )
    assert [p.label for p in bc_overlay.periods] == ["Early Letters", "Exile"]

    for bad_periods in (
        [{"label": "Reversed B.C.", "start": "-0052", "end": "-0067", "source": "p. i"}],
        [
            {"label": "First", "start": "-0067", "end": "-0057", "source": "p. i"},
            {"label": "Overlap", "start": "-0058-04", "end": "-0052", "source": "p. ii"},
        ],
        [{"label": "Negative Year Zero", "start": "-0000", "end": "0010", "source": "p. i"}],
    ):
        with pytest.raises(EditionOverlayError):
            parse_edition_overlay({"life_periods": bad_periods})

    assert is_valid_header_person_fragment("Atticus (at Athens)") is True
    assert is_valid_header_person_fragment("EPIRUS)", allow_all_caps=True) is False
    assert is_valid_header_person_fragment("EXILE)", allow_all_caps=True) is False
    assert is_valid_header_person_fragment("(AT ROME", allow_all_caps=True) is False


