"""Test-first WS-02 regression suite covering A1-01..03 and A1-06..13."""

from __future__ import annotations

import io
import json
import unicodedata
import zipfile
from pathlib import Path

import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw

from lanterns.core.config import BookConfig, RepoPaths
from lanterns.core.hashes import sha256_bytes
from lanterns.epistolary.compiler import compile_collection_ast
from lanterns.extraction.batch_runner import _maybe_upright_batch_success
from lanterns.extraction.pdf_ingest import (
    _extract_page_rasters,
    bundle_local_scans,
    detect_two_page_spread_gutter,
    inspect_and_render_page,
    inspect_page_optical_dpi,
    inverse_project_upright_wire_bboxes,
)
from lanterns.extraction.pipeline import _execute_spread_page, _maybe_reextract_upright, _preflight_and_resume_pages
from lanterns.providers.base import ProviderRequest, ProviderSuccess
from lanterns.providers.router import FallbackRouter, RouterOutcome
from lanterns.renderers.proofing_studio import render_proofing_studio
from lanterns.renderers.render_book_web import READER_JS, render_book_web
from lanterns.renderers.render_hugo import HugoEditionMeta, build_hugo_bundle
from lanterns.renderers.render_letters import render_letters_edition
from lanterns.source.archive_org import (
    _cached_originals_pdf,
    build_originals_pdf_from_jp2_zip,
    parse_scandata_leaves,
    search_archive_correspondence,
)
from tests.conftest import make_block, make_page

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_a1_01_jp2_sideways_rotations_90_270_180_render_upright(tmp_path: Path) -> None:
    # Camera stream 300x200 landscape: LEFT strip dark -> /Rotate=90 CW makes dark strip TOP; /Rotate=270 CW makes RIGHT strip TOP; /Rotate=180 flips TOP<->BOTTOM
    cases = [
        (90, [0, 0, 45, 200], (15, 15, 15)),   # left dark becomes top after 90 CW
        (270, [255, 0, 300, 200], (15, 15, 15)),  # right dark becomes top after 270 CW
    ]
    for rot_deg, dark_box, fill in cases:
        im = Image.new("RGB", (300, 200), (242, 242, 242))
        ImageDraw.Draw(im).rectangle(dark_box, fill=fill)
        buf = io.BytesIO()
        im.save(buf, format="TIFF")
        zpath = tmp_path / f"rot_{rot_deg}.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr(f"rot_{rot_deg}_001.tif", buf.getvalue())

        deriv_pdf = tmp_path / f"deriv_{rot_deg}.pdf"
        d = fitz.open()
        dp = d.new_page(width=300, height=200)
        dp.insert_image(dp.rect, stream=buf.getvalue())
        dp.set_rotation(rot_deg)
        d.save(deriv_pdf)
        d.close()

        out_pdf = tmp_path / f"rot_{rot_deg}.originals.pdf"
        build_originals_pdf_from_jp2_zip(zpath, out_pdf, ppi=100, derivative_pdf_path=deriv_pdf)
        with fitz.open(out_pdf) as od:
            pix = od[0].get_pixmap()
            out = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            assert out.height > out.width, f"rot={rot_deg} failed to output portrait: {out.size}"
            top_px = out.getpixel((out.width // 2, int(out.height * 0.06)))
            assert max(top_px) < 60, f"rot={rot_deg} rendered upside down! top_px={top_px}"

    # 180-degree case: portrait 200x300 with dark strip at BOTTOM + deriv /Rotate=180 -> becomes TOP!
    im180 = Image.new("RGB", (200, 300), (242, 242, 242))
    ImageDraw.Draw(im180).rectangle([20, 260, 180, 295], fill=(15, 15, 15))
    b180 = io.BytesIO()
    im180.save(b180, format="TIFF")
    z180 = tmp_path / "rot_180.zip"
    with zipfile.ZipFile(z180, "w") as zf:
        zf.writestr("rot_180_001.tif", b180.getvalue())
    d180_pdf = tmp_path / "deriv_180.pdf"
    d180 = fitz.open()
    dp180 = d180.new_page(width=200, height=300)
    dp180.insert_image(dp180.rect, stream=b180.getvalue())
    dp180.set_rotation(180)
    d180.save(d180_pdf)
    d180.close()
    o180 = tmp_path / "rot_180.originals.pdf"
    build_originals_pdf_from_jp2_zip(z180, o180, ppi=100, derivative_pdf_path=d180_pdf)
    with fitz.open(o180) as od180:
        pix180 = od180[0].get_pixmap()
        out180 = Image.frombytes("RGB", (pix180.width, pix180.height), pix180.samples)
        top180 = out180.getpixel((out180.width // 2, int(out180.height * 0.06)))
        assert max(top180) < 60, f"rot=180 did not flip upright! top180={top180}"


def test_a1_02_originals_cache_invalidates_stale_pre_v2_builder(tmp_path: Path) -> None:
    from lanterns.source import archive_org

    assert getattr(archive_org, "ORIGINALS_BUILDER_VERSION", 1) >= 2
    orig_pdf = tmp_path / "book.originals.pdf"
    orig_pdf.write_bytes(b"%PDF-1.4\nstale\n")
    from lanterns.core.hashes import sha256_file

    dig = sha256_file(orig_pdf)
    sidecar = orig_pdf.with_suffix(orig_pdf.suffix + ".sha256.json")
    sidecar.write_text(
        json.dumps(
            {
                "file": orig_pdf.name,
                "sha256": dig,
                "size_bytes": orig_pdf.stat().st_size,
                "page_count": 10,
                "optical_dpi": 300,
                "source_zip_sha256": "abc123",
            }
        ),
        encoding="utf-8",
    )
    assert _cached_originals_pdf(orig_pdf, sidecar, source_zip_sha256="abc123") is None


def test_a1_03_mrc_detection_catches_200dpi_bg_and_tiled_1bit_mask(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = fitz.open()
    pg = doc.new_page(width=400, height=600)  # bg=200 DPI (>190 DPI threshold!), fg=8-bit with 1-bit SMask
    bg_buf = io.BytesIO()
    Image.new("RGB", (1111, 1667), (240, 235, 220)).save(bg_buf, format="PNG")
    fg_buf = io.BytesIO()
    Image.new("RGB", (1111, 1667), (20, 20, 20)).save(fg_buf, format="PNG")
    mask_buf = io.BytesIO()
    Image.new("1", (1111, 1667), 1).save(mask_buf, format="PNG")
    pg.insert_image(pg.rect, stream=bg_buf.getvalue())
    pg.insert_image(pg.rect, stream=fg_buf.getvalue(), mask=mask_buf.getvalue())
    opt = inspect_page_optical_dpi(pg)
    assert opt["is_mrc_derivative"] is True, f"Failed to flag 200-DPI bg + 1-bit SMask as MRC: {opt}"

    # Tiled MRC with 2 strips + 1-bit mask
    doc2 = fitz.open()
    pg2 = doc2.new_page(width=400, height=600)
    top_buf = io.BytesIO()
    Image.new("RGB", (800, 600), (240, 235, 220)).save(top_buf, format="PNG")
    fg_top = io.BytesIO()
    Image.new("RGB", (800, 600), (20, 20, 20)).save(fg_top, format="PNG")
    mask_top = io.BytesIO()
    Image.new("1", (800, 600), 1).save(mask_top, format="PNG")
    pg2.insert_image(fitz.Rect(0, 0, 400, 300), stream=top_buf.getvalue())
    pg2.insert_image(fitz.Rect(0, 0, 400, 300), stream=fg_top.getvalue(), mask=mask_top.getvalue())
    pg2.insert_image(fitz.Rect(0, 300, 400, 600), stream=top_buf.getvalue())
    opt2 = inspect_page_optical_dpi(pg2)
    assert opt2["is_mrc_derivative"] is True, f"Failed to flag tiled MRC derivative: {opt2}"

    # Clean 300-DPI full-page scan + small 40pt 1-bit stamp must NOT false-positive MRC
    doc3 = fitz.open()
    pg3 = doc3.new_page(width=400, height=600)
    full_buf = io.BytesIO()
    Image.new("RGB", (1667, 2500), (240, 235, 220)).save(full_buf, format="PNG")
    stamp_fg = io.BytesIO()
    Image.new("RGB", (160, 160), (20, 20, 20)).save(stamp_fg, format="PNG")
    stamp_m = io.BytesIO()
    Image.new("1", (160, 160), 1).save(stamp_m, format="PNG")
    pg3.insert_image(pg3.rect, stream=full_buf.getvalue())
    pg3.insert_image(fitz.Rect(10, 10, 50, 50), stream=stamp_fg.getvalue(), mask=stamp_m.getvalue())
    assert inspect_page_optical_dpi(pg3)["is_mrc_derivative"] is False


def test_a1_06_pdf_replacement_invalidates_cached_png_and_resume_page_ir(tmp_path: Path) -> None:
    def _make_pdf(path: Path, *, with_ink: bool) -> None:
        d = fitz.open()
        p = d.new_page(width=288, height=432)
        im = Image.new("RGB", (1200, 1800), (245, 243, 238))
        if with_ink:
            drw = ImageDraw.Draw(im)
            for y in range(200, 1400, 50):
                drw.rectangle([150, y, 1050, y + 18], fill=(20, 20, 20))
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        p.insert_image(p.rect, stream=buf.getvalue())
        d.save(path)
        d.close()

    pdf_a = tmp_path / "src.pdf"
    renders_dir = tmp_path / "renders"
    wit_dir = tmp_path / "wit"
    pages_dir = tmp_path / "pages"
    pages_dir.mkdir(parents=True, exist_ok=True)
    png_1 = renders_dir / "page_0001.png"

    _make_pdf(pdf_a, with_ink=False)
    pf_blank = inspect_and_render_page(pdf_a, 1, png_1, dpi=300, out_witness_txt=wit_dir / "page_0001.txt", reuse_existing=True)
    assert pf_blank.is_blank_or_tissue is True
    # Seed cached blank_preflight PageIR matching pf_blank
    from lanterns.extraction.pipeline import _make_blank_page_ir

    blank_ir = _make_blank_page_ir(1, pf_blank.source_page_sha256)
    (pages_dir / "page_0001.json").write_text(blank_ir.model_dump_json(indent=2), encoding="utf-8")

    # Replace same-path PDF with inked page of IDENTICAL dimensions -> cached PNG & cached blank PageIR MUST invalidate!
    _make_pdf(pdf_a, with_ink=True)
    pf_inked = inspect_and_render_page(pdf_a, 1, png_1, dpi=300, out_witness_txt=wit_dir / "page_0001.txt", reuse_existing=True)
    assert pf_inked.source_page_sha256 != pf_blank.source_page_sha256
    assert pf_inked.is_blank_or_tissue is False

    _, ready, to_ext = _preflight_and_resume_pages(
        pdf_path=pdf_a,
        target_pages=[1],
        render_dpi=300,
        renders_dir=renders_dir,
        witness_dir=wit_dir,
        pages_out_dir=pages_dir,
        resume=True,
    )
    assert to_ext == [1], f"Stale cached blank/hash PageIR was reused on resume=True! ready={ready}"

    # Legacy cached PNG (no .sig sidecar) with matching PageIR sha256 MUST reuse unchanged at $0 cost
    sig_file = renders_dir / ".page_0001.sig"
    assert sig_file.is_file()
    sig_file.unlink()
    legacy_sha = sha256_bytes(png_1.read_bytes())
    from lanterns.core.models import PageIR

    legacy_ir = PageIR(page_number=1, printed_folio="1", blocks=[], source_page_sha256=legacy_sha, model="legacy")
    (pages_dir / "page_0001.json").write_text(legacy_ir.model_dump_json(indent=2), encoding="utf-8")
    _, ready2, to_ext2 = _preflight_and_resume_pages(
        pdf_path=pdf_a,
        target_pages=[1],
        render_dpi=300,
        renders_dir=renders_dir,
        witness_dir=wit_dir,
        pages_out_dir=pages_dir,
        resume=True,
    )
    assert to_ext2 == [], f"Legacy PNG without sidecar forced re-extraction: {to_ext2}"
    assert sha256_bytes(png_1.read_bytes()) == legacy_sha


def test_a1_07_sideways_table_guard_failed_retry_cost_and_retry_orient(tmp_path: Path) -> None:
    from lanterns.core.cost import CostLedger
    from lanterns.extraction.pdf_ingest import should_reextract_upright

    png_p = tmp_path / "p.png"
    Image.new("L", (400, 600), 235).save(png_p)
    bands_dir = tmp_path / "bands"
    ledger = CostLedger(tmp_path / "cost.jsonl")

    # 1. Upright page containing sideways_table warning + upright header/folio MUST NOT trigger whole-page rotation
    sideways_wire = {
        "printed_folio": "xlii",
        "page_orientation": "rotated_ccw_90",
        "warning_codes": ["sideways_table", "dense_apparatus"],
        "blocks": [
            {"type": "running_header", "bbox": [110, 60, 770, 85], "text": "EAST INDIA COMPANY'S RECORDS"},
            {"type": "folio", "bbox": [110, 60, 160, 85], "text": "xlii"},
            {"type": "table_caption", "bbox": [70, 115, 115, 880], "text": "THE VOYAGES"},
            {"type": "table_row", "bbox": [130, 115, 880, 880], "text": "Col1 | Col2"},
        ],
    }

    # Truly rotated plate with sideways_table warning but NO upright header/folio MUST still trigger upright retry
    plate_wire = {
        "printed_folio": None,
        "page_orientation": "rotated_ccw_90",
        "warning_codes": ["sideways_table"],
        "blocks": [{"type": "illustration", "bbox": [100, 100, 900, 900], "text": "Map"}],
    }
    assert should_reextract_upright(plate_wire) == "rotated_ccw_90"

    class _FailStub:
        name = "mock"
        model = "mock-m"

        def generate(self, req):
            raise AssertionError("Should not re-extract upright page with sideways_table")

    router = FallbackRouter(_FailStub(), band_split_dir=bands_dir)
    base_req = ProviderRequest(prompt="p", schema_name="page_extract_wire", image_paths=[str(png_p)], settings={"page_number": 46})
    out0 = RouterOutcome(success=ProviderSuccess(data=sideways_wire, raw_response={}, provenance={"provider": "m"}), failed_closed=False, total_cost_usd=0.01)
    res0 = _maybe_reextract_upright(out0, base_req=base_req, png_path=png_p, bands_dir=bands_dir, pnum=46, router=router, ledger=ledger)
    assert res0.success is not None and res0.total_cost_usd == 0.01

    # 2. Failed second-pass upright retry STILL accounts up_out.total_cost_usd
    rot_wire = {"printed_folio": "1", "page_orientation": "rotated_cw_90", "blocks": [{"type": "body", "bbox": [100, 100, 800, 800], "text": "Txt"}]}

    class _ErrProv:
        name = "mock"
        model = "mock-m"

        def generate(self, req):
            from lanterns.providers.base import ProviderError, ProviderErrorKind

            return ProviderError(ProviderErrorKind.TIMEOUT, "timeout", provenance={"cost_estimate_usd": 0.025})

    out1 = RouterOutcome(success=ProviderSuccess(data=rot_wire, raw_response={}, provenance={}), failed_closed=False, total_cost_usd=0.01)
    r_err = FallbackRouter(_ErrProv(), band_split_dir=bands_dir)
    res_err = _maybe_reextract_upright(out1, base_req=base_req, png_path=png_p, bands_dir=bands_dir, pnum=1, router=r_err, ledger=ledger)
    assert res_err.total_cost_usd > 0.01

    _, b_extra, _ = _maybe_upright_batch_success(
        1, ProviderSuccess(data=rot_wire, raw_response={}, provenance={}), base_req, r_err, ledger
    )
    assert b_extra > 0.0

    # 3. inverse_project_upright_wire_bboxes composes original + 2nd pass orientation in original leaf frame
    projected_bad = inverse_project_upright_wire_bboxes({"page_orientation": "upside_down", "blocks": [{"bbox": [100, 100, 300, 200]}]}, "rotated_cw_90")
    assert projected_bad["page_orientation"] == "rotated_ccw_90"
    assert any(str(w).startswith("upright_retry_non_upright:") for w in projected_bad["warning_codes"])


def test_a1_08_sparse_spread_gutter_and_spread_halves_upright_retry(tmp_path: Path) -> None:
    from lanterns.core.cost import CostLedger

    # Spread (1600x1000) with dense left page + sparse 4-line right page (right_mean ~0.004 < 0.015) + foldout still None
    spread = Image.new("L", (1600, 1000), 245)
    sdraw = ImageDraw.Draw(spread)
    for y in range(150, 860, 32):
        sdraw.rectangle([120, y, 660, y + 12], fill=25)
    for y in (220, 255, 290, 325):
        sdraw.rectangle([940, y, 1250, y + 10], fill=25)
    assert detect_two_page_spread_gutter(spread) is not None

    # Wide continuous foldout map spanning the middle spine MUST still return None
    foldout = Image.new("L", (1600, 1000), 245)
    fdraw = ImageDraw.Draw(foldout)
    for y in range(200, 800, 40):
        fdraw.rectangle([120, y, 1480, y + 16], fill=25)
    assert detect_two_page_spread_gutter(foldout) is None

    # Spread halves run _maybe_reextract_upright cleanly
    sp_path = tmp_path / "spread.png"
    spread.save(sp_path)
    calls: list[str] = []

    class _SpreadStub:
        name = "mock"
        model = "mock-m"

        def generate(self, req):
            img_name = Path(req.image_paths[0]).name
            calls.append(img_name)
            orient = "rotated_cw_90" if "spread_left" in img_name else "upright"
            return ProviderSuccess(
                data={"printed_folio": "1", "page_orientation": orient, "blocks": [{"type": "body", "bbox": [100, 100, 800, 800], "text": "Half"}]},
                raw_response={},
                provenance={"provider": "mock", "model": "mock-m", "cost_estimate_usd": 0.01},
            )

    out_sp = _execute_spread_page(
        base_req=ProviderRequest(prompt="p", schema_name="page_extract_wire", image_paths=[str(sp_path)], settings={"page_number": 2}),
        png_path=sp_path,
        gutter_x=500,
        bands_dir=tmp_path / "bands",
        book_dir=tmp_path,
        prefer_scan_checks=False,
        pnum=2,
        router=FallbackRouter(_SpreadStub(), band_split_dir=tmp_path / "bands"),
        ledger=CostLedger(tmp_path / "cost.jsonl"),
    )
    assert "p0002_L_upright.png" in calls, f"Spread half did not trigger upright re-extraction! calls={calls}"
    assert not out_sp.failed_closed


def test_a1_09_rotated_pdf_ctm_no_dpi_inflation() -> None:
    im = Image.new("RGB", (900, 300), (240, 240, 240))  # 3:1 aspect -> 100 DPI if mapped onto 216x648pt rotated
    buf = io.BytesIO()
    im.save(buf, format="PNG")
    doc = fitz.open()
    pg = doc.new_page(width=216, height=648)
    pg.insert_image(pg.rect, stream=buf.getvalue(), keep_proportion=False, rotate=90)
    rasters, _ = _extract_page_rasters(pg)
    assert len(rasters) == 1
    assert abs(rasters[0]["optical_dpi"] - 100.0) < 5.0, f"Rotated CTM inflated DPI: {rasters[0]['optical_dpi']}"

    # /Rotate=90 page rotation case: 1800x1200 on 432x288pt page rotated 90 deg -> 300 DPI (not 450 DPI)
    im2 = Image.new("RGB", (1800, 1200), (240, 240, 240))
    buf2 = io.BytesIO()
    im2.save(buf2, format="PNG")
    d2 = fitz.open()
    pg2 = d2.new_page(width=432, height=288)
    pg2.insert_image(pg2.rect, stream=buf2.getvalue())
    pdf_b = io.BytesIO()
    d2.save(pdf_b)
    d2.close()
    d3 = fitz.open(stream=pdf_b.getvalue(), filetype="pdf")
    pg3 = d3[0]
    pg3.set_rotation(90)
    rasters3, _ = _extract_page_rasters(pg3)
    assert len(rasters3) == 1
    assert abs(rasters3[0]["optical_dpi"] - 300.0) < 5.0, f"/Rotate=90 inflated DPI: {rasters3[0]['optical_dpi']}"


def test_a1_10_11_12_13_renderers_config_hugo_scandata_rtl_and_bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A1-10: READER_JS probes .jpeg and binds keyboard Enter/Space drawer open
    assert '".jpeg"' in READER_JS and "keydown" in READER_JS

    # A1-11: Hugo scan_base URL-quotes archive_id & search_archive uses leaf 0
    ast_q = compile_collection_ast([make_page(1, [make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter")])], book_id="q-book", title="Q", archive_id="id with space")
    fm = json.loads(build_hugo_bundle(ast_q, HugoEditionMeta())["_index.md"])
    assert fm["scan_base"] == "https://archive.org/download/id%20with%20space/page/"

    fake_res = {
        "response": {"docs": [{"identifier": "sample_item", "title": "Letters", "creator": "Author", "year": 1890, "mediatype": "texts", "imagecount": 50, "language": "eng"}]}
    }

    class _FakeResp:
        status_code = 200

        def raise_for_status(self): pass
        def json(self): return fake_res

    class _FakeClient:
        def get(self, *a, **kw): return _FakeResp()
        def close(self): pass

    hits = search_archive_correspondence("letters", client=_FakeClient())
    assert hits[0]["sample_iiif_url"].endswith("/page/n0_w1600.jpg")

    # A1-12: BookConfig.save() preserves page_count + scandata omits 'blank tissue' + Arabic RTL OCR witness
    repo = RepoPaths.from_root(tmp_path)
    cfg = BookConfig(book_id="cfg-pc", title="T", author_or_editor="A", page_count=321)
    cfg.save(paths=repo)
    reloaded = BookConfig.load("cfg-pc", paths=repo)
    assert reloaded.page_count == 321

    sd_xml = '<bookData><pageData><page leafNum="0"><pageType>Title</pageType><addToAccessFormats>true</addToAccessFormats></page><page leafNum="1"><pageType>Blank Tissue</pageType></page></pageData></bookData>'
    assert parse_scandata_leaves(sd_xml) == [(0, True), (1, False)]

    from lanterns.source.archive_org import _copy_invisible_ocr_witness

    s_doc = fitz.open()
    s_pg = s_doc.new_page(width=600, height=400)
    s_pg.insert_htmlbox((50, 50, 550, 150), '<div dir="rtl">رقعات ورسائل</div>')
    s_pg.insert_htmlbox((50, 180, 550, 280), '<div>The Persian word رقعات means letters</div>')
    d_doc = fitz.open()
    d_pg = d_doc.new_page(width=600, height=400)
    _copy_invisible_ocr_witness(s_pg, d_pg, fitz.Font("cjk"))
    extracted_nfkc = unicodedata.normalize("NFKC", d_pg.get_text("text")).strip()
    assert "رقعات ورسائل" in extracted_nfkc, f"Arabic reversed into {extracted_nfkc!r}!"
    assert "The Persian word" in extracted_nfkc and "means letters" in extracted_nfkc and "رقعات" in extracted_nfkc, f"Mixed script corrupted: {extracted_nfkc!r}"

    # A1-13: bundle_local_scans(overwrite=True), render_proofing_studio(bundle_scans=False, archive_id=...) skips stale scans,
    # and web/letters keep scan drawer working even with has_proofing=False / has_book_web=False
    scans_dir = tmp_path / "bscans"
    scans_dir.mkdir()
    stale = scans_dir / "page_0001.png"
    Image.new("L", (40, 40), 10).save(stale)
    new_pdf = tmp_path / "new.pdf"
    nd = fitz.open()
    np = nd.new_page(width=200, height=300)
    np.draw_rect(np.rect, fill=(0.95, 0.95, 0.95))
    nd.save(new_pdf)
    nd.close()
    bundle_local_scans({1}, 1, scans_dir, run_dir=None, source_pdf=new_pdf, overwrite=True)
    with Image.open(stale) as fresh_im:
        assert fresh_im.width > 100

    ed_dir = tmp_path / "ed13"
    (ed_dir / "proofing" / "scans").mkdir(parents=True)
    Image.new("L", (50, 50), 200).save(ed_dir / "proofing" / "scans" / "page_0001.png")
    ast_ia = compile_collection_ast([make_page(1, [make_block("p0001-b0001", 1, "letter_header", "I", epistolary_transition="starts_new_letter"), make_block("p0001-b0002", 1, "body", "Hi")])], book_id="ia-s", title="IA", archive_id="ia_id")
    render_proofing_studio(ast_ia, ed_dir, bundle_scans=False)
    sh1 = json.loads((ed_dir / "proofing" / "pages" / "p0001.json").read_text(encoding="utf-8"))
    assert "archive.org/download/ia_id" in sh1["scan_url"]

    render_book_web(ast_ia, ed_dir, has_proofing=False, has_local_scans=False)
    sec_html = next((ed_dir / "web" / "sections").glob("*.html")).read_text(encoding="utf-8")
    assert 'data-page="1"' in sec_html and 'role="button" tabindex="0"' in sec_html
    assert 'querySelectorAll(".folio-marker[data-page]")' in (ed_dir / "web" / "reader.js").read_text(encoding="utf-8")

    ed_ltr_only = tmp_path / "ed_ltr"
    render_letters_edition(ast_ia, ed_ltr_only, has_book_web=False, has_proofing=False, has_local_scans=False)
    ltr_html = (ed_ltr_only / "letters" / f"{ast_ia.letters[0].slug}.html").read_text(encoding="utf-8")
    assert 'id="scan-drawer"' in ltr_html and 'src="reader.js"' in ltr_html
    assert (ed_ltr_only / "letters" / "reader.js").is_file()
