"""Hugo website content renderer: deterministic, escape-safe runs, block bboxes, periods, and loud failures."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lanterns.core.edition_overlay import EditionOverlay, LifePeriod
from lanterns.core.models import (
    ChildSpan,
    CorrespondentRef,
    FootnoteItem,
    RubricBreakdown,
    TableCell,
    make_boundary_anchor,
)
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.renderers.render_hugo import (
    HugoEditionMeta,
    HugoRenderError,
    build_hugo_bundle,
    collect_download_files,
    format_letter_date,
    page_kind_strip,
    render_hugo_edition,
    tagged_to_lines,
)
from tests.conftest import make_block, make_page


def _two_letter_ast():
    pages = [
        make_page(1, [make_block("p0001-b0001", 1, "heading", "THE LETTERS", heading_level=1)]),
        make_page(
            2,
            [
                make_block("p0002-b0001", 2, "letter_header", "I\n<i>To his Brother</i>", epistolary_transition="starts_new_letter"),
                make_block(
                    "p0002-b0002",
                    2,
                    "dateline",
                    "[<sc>From the Fortress</sc>],\n<i>December</i> 22, 1849.",
                    alignment="right",
                    line_breaks_preserved=True,
                    bbox=[440, 165, 780, 198],
                ),
                make_block("p0002-b0003", 2, "body", "A <b>bold</b> line & <script>x</script>.<sup>1</sup>", bbox=[40, 205, 800, 718]),
                make_block("p0002-b0004", 2, "signature", "F. <sc>D.</sc>", alignment="right"),
            ],
            printed_folio="53",
        ),
        make_page(
            3,
            [
                make_block("p0003-b0001", 3, "letter_header", "II", epistolary_transition="starts_new_letter"),
                make_block("p0003-b0002", 3, "body", "Second letter body."),
            ],
            printed_folio="54",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="hugo-test", title="Hugo Test Letters")
    ast.archive_id = "hugotestarchive"
    ast.letters[0].metadata.date_iso = "1849-12-22"
    ast.letters[1].metadata.date_iso = "1854"
    ast.letters[1].metadata.header_tagged = "II\n<i>To Mme. N. D. Fonvisin</i><sup>2</sup>"
    ast.letters[0].metadata.salutation_tagged = "<sc>My dear Alexander Ivanovitch</sc><sup>2</sup>,"
    ast.footnotes["fn-p0002-1"] = FootnoteItem(
        footnote_id="fn-p0002-1",
        label="1",
        origin_page=2,
        block_ids=["p0002-b0009"],
        tagged_text="A <i>note</i>.",
        plain_text="A note.",
        referenced_in_block_ids=["p0002-b0003"],
        referenced_in_letter_ids=[ast.letters[0].letter_id],
    )
    ast.letters[0].footnote_ids = ["fn-p0002-1"]
    return ast


PERIODS = (
    LifePeriod(label="Petersburg", start="1837", end="1849-04-23", source="Table, p. xi"),
    LifePeriod(label="The Fortress", start="1849-04-23", end="1849-12-25", source="Table, p. xiii"),
)
OVERLAY = EditionOverlay(
    periods=PERIODS,
    name_forms={"F. D.": "Fyodor Dostoevsky", "his Brother": "his brother"},
    default_sender="Fyodor Dostoevsky",
    default_sender_source="Title page",
    translators=("Ethel Colburn Mayne",),
)


def test_bundle_letter_front_matter_carries_runs_bboxes_dates_and_linked_callouts() -> None:
    ast = _two_letter_ast()
    files = build_hugo_bundle(ast, HugoEditionMeta(overlay=OVERLAY))
    first = json.loads(files["1.md"])

    assert first["layout"] == "letter"
    assert first["heading"] == "I · To his Brother"
    assert first["title"] == "A bold line & <script>x</script>."
    assert first["stable_id"] == "p0002-b0001"
    assert first["pipeline_slug"] == ast.letters[0].slug
    assert first["letter_date"] == {"iso": "1849-12-22", "display": "22 December 1849", "short": "22 · XII · 1849"}
    assert first["period"] == "The Fortress"
    assert first["pages"] == [{"page": 2, "leaf": 1, "folio": "53"}]

    dateline = next(b for b in first["blocks"] if b["type"] == "dateline")
    assert dateline["bbox"] == [440, 165, 780, 198]
    assert dateline["lines"] == [
        [{"t": "["}, {"t": "From the Fortress", "c": "sc"}, {"t": "],"}],
        [{"t": "December", "c": "i"}, {"t": " 22, 1849."}],
    ]
    body = next(b for b in first["blocks"] if b["type"] == "body")
    runs = body["lines"][0]
    # Raw angle brackets stay literal text for the template to escape; no HTML is pre-rendered.
    assert "".join(r["t"] for r in runs) == "A bold line & <script>x</script>.1"
    assert {"t": "bold", "c": "b"} in runs
    assert runs[-1] == {"t": "1", "tag": "sup", "fn": "fn-p0002-1"}
    assert first["footnotes"][0]["lines"] == [[{"t": "A "}, {"t": "note", "c": "i"}, {"t": "."}]]

    assert first["salutation"] == "My dear Alexander Ivanovitch,"

    second = json.loads(files["2.md"])
    assert second["period"] == ""
    assert second["letter_date"]["display"] == "1854"
    assert second["heading"] == "II · To Mme. N. D. Fonvisin"


def test_book_front_matter_counts_periods_and_page_strip() -> None:
    ast = _two_letter_ast()
    book = json.loads(build_hugo_bundle(ast, HugoEditionMeta(overlay=OVERLAY))["_index.md"])
    assert book["layout"] == "book"
    assert book["counts"]["letters"] == 2
    assert book["year_counts"] == [[1849, 1], [1854, 1]]
    assert [(p["label"], p["count"]) for p in book["periods"]] == [("Petersburg", 0), ("The Fortress", 1)]
    assert book["unperiodised_count"] == 1
    assert book["page_kinds"] == page_kind_strip(ast)
    assert book["page_kinds"][1:] == "LL"
    assert sum(n for _, n in book["page_runs"]) == len(book["page_kinds"])
    assert book["page_runs"][-1] == ["L", 2]
    assert book["scan_base"] == "https://archive.org/download/hugotestarchive/page/"


def test_book_front_matter_carries_the_rubric_score_with_each_pillar_maximum() -> None:
    ast = _two_letter_ast()
    meta = HugoEditionMeta(overlay=OVERLAY)
    assert json.loads(build_hugo_bundle(ast, meta)["_index.md"])["quality"] is None
    ast.rubric = RubricBreakdown(
        total_score=76.0,
        text_and_diacritic_fidelity=26.0,
        epistolary_structure_and_layout=10.0,
        apparatus_and_footnote_integrity=15.0,
        completeness_and_page_coverage=15.0,
        compiled_output_validity=10.0,
        provenance_tier="community",
        blocker_count=0,
        hotspot_count=101,
    )
    quality = json.loads(build_hugo_bundle(ast, meta)["_index.md"])["quality"]
    assert (quality["score"], quality["out_of"], quality["flagged"]) == (76.0, 100.0, 101)
    assert [(p["key"], p["score"], p["out_of"]) for p in quality["pillars"]][:2] == [("text", 26.0, 30.0), ("structure", 10.0, 25.0)]
    assert sum(p["score"] for p in quality["pillars"]) == quality["score"]


def test_unattested_sup_is_not_linked_and_build_is_deterministic() -> None:
    assert tagged_to_lines("x<sup>e</sup>", keep_line_breaks=False) == [[{"t": "x"}, {"t": "e", "tag": "sup"}]]
    ast = _two_letter_ast()
    meta = HugoEditionMeta(overlay=OVERLAY)
    assert build_hugo_bundle(ast, meta) == build_hugo_bundle(ast, meta)


@pytest.mark.parametrize("bad", ["22/12/1849", "1849-13-01", "1849-12-32"])
def test_malformed_dates_stop_the_run(bad: str) -> None:
    with pytest.raises(HugoRenderError):
        format_letter_date(bad)


def test_render_writes_fresh_bundle_and_manifest(tmp_path: Path) -> None:
    ast = _two_letter_ast()
    ed = tmp_path / "edition"
    for sub, name in (("epub", "hugo-test.epub"), ("markdown", "hugo-test.md"), ("tei", "hugo-test.tei.xml")):
        (ed / sub).mkdir(parents=True)
        (ed / sub / name).write_text(sub, encoding="utf-8")
    stale = ed / "hugo" / "letter-9999-stale.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("{}", encoding="utf-8")

    meta = HugoEditionMeta(downloads=collect_download_files(ed, "hugo-test"))
    info = render_hugo_edition(ast, ed, meta)

    assert info["page_count"] == 3
    assert not stale.exists()
    manifest = json.loads((ed / "hugo" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["pages"] == ["1.md", "2.md", "_index.md"]
    assert [d["to"] for d in manifest["downloads"]] == ["hugo-test.epub", "hugo-test.md", "hugo-test.tei.xml"]


def test_missing_download_file_stops_the_run(tmp_path: Path) -> None:
    with pytest.raises(HugoRenderError):
        collect_download_files(tmp_path, "hugo-test")


def test_page_title_uses_full_names_and_default_writer_only_in_the_letters_section() -> None:
    ast = _two_letter_ast()
    ast.letters[0].metadata.sender_display = "F. D."
    ast.letters[0].metadata.recipient_display = "his Brother"
    ast.letters[1].metadata.sender_display = None
    ast.letters[1].metadata.recipient_display = None
    files = build_hugo_bundle(ast, HugoEditionMeta(overlay=OVERLAY))
    first, second = json.loads(files["1.md"]), json.loads(files["2.md"])
    assert first["page_title"] == "Fyodor Dostoevsky to his brother, 22 December 1849"
    assert first["sender"] == "F. D."  # the printed form is kept for the page itself
    in_letters_part = any(s.section_id == ast.letters[1].section_id and s.kind == "epistolary_part" for s in ast.sections)
    assert second["page_title"] == ("Fyodor Dostoevsky, 1854" if in_letters_part else "Letter, 1854")
    book = json.loads(files["_index.md"])
    assert book["translators"] == ["Ethel Colburn Mayne"]


def test_phase_a5_hugo_coalescing_framing_enclosures_cells_and_dates() -> None:
    """Stage A5a: Hugo coalesces continued blocks, rejects Feb 30, emits framing/children/cells/levels & FIFO callouts."""
    with pytest.raises(HugoRenderError):
        format_letter_date("1849-02-30")

    pages = [
        make_page(
            1,
            [
                make_block("p0001-b0001", 1, "heading", "LETTERS", heading_level=1),
                make_block("p0001-b0002", 1, "editorial", "Editorial preface before Letter I."),
                make_block("p0001-b0003", 1, "letter_header", "I", epistolary_transition="starts_new_letter"),
                make_block(
                    "p0001-b0004",
                    1,
                    "dateline",
                    "Petersburg,\n22 Dec. 1849.",
                    alignment="right",
                    line_breaks_preserved=False,
                ),
                make_block(
                    "p0001-b0005",
                    1,
                    "body",
                    "First half continues",
                    continues_to_next=True,
                ),
            ],
            printed_folio="10",
        ),
        make_page(
            2,
            [
                make_block(
                    "p0002-b0001",
                    2,
                    "body",
                    "second half with two callouts.<fnref>1</fnref> Repeat:<fnref>1</fnref> Typo 2<sup>e</sup>.",
                    continues_from_prev=True,
                    continues_to_next=False,
                ),
                make_block("p0002-b0002", 2, "heading", "Subhead inside enclosure", heading_level=2),
                make_block(
                    "p0002-b0003",
                    2,
                    "table_row",
                    "Col A | Col B",
                    table_role="header",
                    cells=[TableCell(text="Col A"), TableCell(text="Col B")],
                ),
                make_block("p0002-b0004", 2, "footnote", "1 First note.", note_label="1"),
                make_block("p0002-b0005", 2, "footnote", "1 Second note.", note_label="1"),
                make_block("p0002-b0006", 2, "footnote", "e Unrelated note.", note_label="e"),
                make_block("p0002-b0007", 2, "editorial", "Editorial bridge after Letter I."),
            ],
            printed_folio="11",
        ),
    ]
    ast = compile_collection_ast(pages, book_id="hugo-a5", title="Hugo A5 Test")
    ltr = ast.letters[0]
    ltr.preceding_editorial_block_ids = ["p0001-b0002"]
    ltr.following_editorial_block_ids = ["p0002-b0007"]
    b_sub = next(b for b in ltr.blocks if b.block_id == "p0002-b0002")
    b_tbl = next(b for b in ltr.blocks if b.block_id == "p0002-b0003")
    ltr.children.append(
        ChildSpan(
            child_id="enc-h1",
            kind="enclosure",
            start_anchor=make_boundary_anchor(b_sub),
            end_anchor=make_boundary_anchor(b_tbl),
            block_ids=["p0002-b0002", "p0002-b0003"],
            title="Enclosed Table",
            senders=[CorrespondentRef(name="Clerk", kind="person")],
        )
    )
    ast.footnotes = {
        "fn-p0002-1a": FootnoteItem(
            footnote_id="fn-p0002-1a",
            label="1",
            origin_page=2,
            block_ids=["p0002-b0004"],
            tagged_text="First note.",
            plain_text="First note.",
            referenced_in_block_ids=["p0002-b0001"],
            referenced_in_letter_ids=[ltr.letter_id],
        ),
        "fn-p0002-1b": FootnoteItem(
            footnote_id="fn-p0002-1b",
            label="1",
            origin_page=2,
            block_ids=["p0002-b0005"],
            tagged_text="Second note.",
            plain_text="Second note.",
            referenced_in_block_ids=["p0002-b0001"],
            referenced_in_letter_ids=[ltr.letter_id],
        ),
        "fn-p0002-e": FootnoteItem(
            footnote_id="fn-p0002-e",
            label="e",
            origin_page=2,
            block_ids=["p0002-b0006"],
            tagged_text="Unrelated note.",
            plain_text="Unrelated note.",
            referenced_in_block_ids=["p0002-b0001"],
            referenced_in_letter_ids=[ltr.letter_id],
        ),
    }
    ltr.footnote_ids = ["fn-p0002-1a", "fn-p0002-1b", "fn-p0002-e"]

    files = build_hugo_bundle(ast, HugoEditionMeta(overlay=OVERLAY))
    doc = json.loads(files["1.md"])

    # Cross-page body coalesced into 1 block & 1 paragraph, opening uses full coalesced sentence
    body_blocks = [b for b in doc["blocks"] if b["type"] == "body"]
    assert len(body_blocks) == 1
    assert doc["paragraphs"] == 1
    assert "continues second half" in doc["description"]

    # FIFO footnote callouts & typographic <sup> left unlinked in numeric-<fnref> book
    body_runs = [r for ln in body_blocks[0]["lines"] for r in ln]
    fn_links = [r["fn"] for r in body_runs if "fn" in r]
    assert fn_links == ["fn-p0002-1a", "fn-p0002-1b"]

    # Implicit dateline line breaks preserved even when line_breaks_preserved=False
    dl = next(b for b in doc["blocks"] if b["type"] == "dateline")
    assert len(dl["lines"]) == 2

    # Structured block fields, framing editorial, and enclosure metadata preserved
    sub = next(b for b in doc["blocks"] if b["id"] == "p0002-b0002")
    assert sub["heading_level"] == 2
    tbl = next(b for b in doc["blocks"] if b["type"] == "table_row")
    assert len(tbl["cells"]) == 2
    assert doc["preceding_editorial"] and "Editorial preface" in doc["preceding_editorial"][0]["lines"][0][0]["t"]
    assert doc["following_editorial"] and "Editorial bridge" in doc["following_editorial"][0]["lines"][0][0]["t"]
    assert doc["children"] and doc["children"][0]["title"] == "Enclosed Table"


def test_book_front_matter_emits_about_people_and_links() -> None:
    from lanterns.core.edition_overlay import PersonBio, ReferenceLink
    from lanterns.renderers.render_hugo import build_book_front_matter

    ast = _two_letter_ast()
    plain_fm = build_book_front_matter(ast, HugoEditionMeta())
    assert plain_fm["about"] == []
    assert plain_fm["people"] == []
    assert plain_fm["links"] == []

    overlay = EditionOverlay(
        about=("Intro about the collection.", "Editorial history."),
        people=(
            PersonBio(
                name="John Adams",
                dates="1735–1826",
                bio="Second President of the United States.",
                wikipedia="https://en.wikipedia.org/wiki/John_Adams",
            ),
        ),
        links=(ReferenceLink(label="John Adams on Wikipedia", url="https://en.wikipedia.org/wiki/John_Adams"),),
    )
    rich_fm = build_book_front_matter(ast, HugoEditionMeta(overlay=overlay))
    assert rich_fm["about"] == ["Intro about the collection.", "Editorial history."]
    assert rich_fm["people"] == [
        {
            "name": "John Adams",
            "bio": "Second President of the United States.",
            "dates": "1735–1826",
            "wikipedia": "https://en.wikipedia.org/wiki/John_Adams",
        }
    ]
    assert rich_fm["links"] == [
        {"label": "John Adams on Wikipedia", "url": "https://en.wikipedia.org/wiki/John_Adams"}
    ]


def test_hugo_bundle_handles_signed_bc_year_counts_and_life_periods() -> None:
    pages = [
        make_page(1, [make_block("p0001-b0001", 1, "heading", "LETTERS", heading_level=1)]),
        make_page(2, [make_block("p0002-b0001", 2, "letter_header", "I", epistolary_transition="starts_new_letter"), make_block("p0002-b0002", 2, "body", "One.")]),
        make_page(3, [make_block("p0003-b0001", 3, "letter_header", "II", epistolary_transition="starts_new_letter"), make_block("p0003-b0002", 3, "body", "Two.")]),
        make_page(4, [make_block("p0004-b0001", 4, "letter_header", "III", epistolary_transition="starts_new_letter"), make_block("p0004-b0002", 4, "body", "Three.")]),
        make_page(5, [make_block("p0005-b0001", 5, "letter_header", "IV", epistolary_transition="starts_new_letter"), make_block("p0005-b0002", 5, "body", "Four.")]),
    ]
    ast = compile_collection_ast(pages, book_id="cicero-bc-test", title="Cicero Test")
    for idx, iso in enumerate(["-0067-11", "-0058-04-29", "-0056-01", "-0052"]):
        ast.letters[idx].metadata.date_iso = iso
    bc_overlay = EditionOverlay(
        periods=(LifePeriod(label="Early & Exile", start="-0067", end="-0057", source="Shuckburgh"),)
    )
    files = build_hugo_bundle(ast, HugoEditionMeta(overlay=bc_overlay))
    book = json.loads(files["_index.md"])
    assert book["year_counts"] == [[-67, 1], [-58, 1], [-56, 1], [-52, 1]]
    assert book["periods"] == [
        {"label": "Early & Exile", "start": "-0067", "end": "-0057", "source": "Shuckburgh", "count": 2}
    ]
    assert json.loads(files["2.md"])["period"] == "Early & Exile"
    assert json.loads(files["3.md"])["period"] == ""

