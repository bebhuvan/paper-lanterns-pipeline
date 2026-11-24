"""Test-first regression suite for Phase B (Pre-Wave-2 Hardening, Stages B1-B4)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pymupdf as fitz
import pytest
from PIL import Image, ImageDraw

from lanterns.core.models import PageExtractWire, WireBlock
from lanterns.core.unicode_norm import is_valid_printed_folio
from lanterns.extraction.pdf_ingest import (
    bundle_local_scans,
    collect_existing_local_scans,
    detect_two_page_spread_gutter,
    inspect_and_render_page,
    inspect_page_optical_dpi,
)
from lanterns.extraction.pipeline import run_extraction
from lanterns.providers.base import ProviderRequest, ProviderResult, ProviderSuccess
from lanterns.source.archive_org import (
    _leaf_number,
    access_leaves,
    build_originals_pdf_from_jp2_zip,
    parse_scandata_leaves,
)


class TestStageB1OpticalIngestAndOriginals:
    def test_jbig2_detection_catches_array_pipeline_underlying_layer_mask_and_strips(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pdf_path = tmp_path / "jbig2_traps.pdf"
        doc = fitz.open()
        # Page 1: 4 horizontal strip tiles (each ~22% of page area, < 45% single-image gate)
        p1 = doc.new_page(width=400, height=600)
        strip_buf = io.BytesIO()
        Image.new("L", (1600, 540), 230).save(strip_buf, format="PNG")
        strip_bytes = strip_buf.getvalue()
        for i in range(4):
            y0 = 30 + i * 135
            p1.insert_image(fitz.Rect(20, y0, 380, y0 + 132), stream=strip_bytes)

        # Page 2: Two full-page layers where underlying layer [0] has JBIG2 array filter and top [1] is sharp Flate
        p2 = doc.new_page(width=400, height=600)
        bg_buf = io.BytesIO()
        Image.new("L", (1800, 2700), 240).save(bg_buf, format="PNG")
        p2.insert_image(fitz.Rect(0, 0, 400, 600), stream=bg_buf.getvalue())
        fg_buf = io.BytesIO()
        Image.new("RGB", (1800, 2700), (245, 245, 245)).save(fg_buf, format="PNG")
        p2.insert_image(fitz.Rect(0, 0, 400, 600), stream=fg_buf.getvalue())
        doc.save(pdf_path)
        doc.close()

        # Verify strip scan optical DPI + JBIG2 via pipeline array [/FlateDecode /JBIG2Decode] on strip 2
        with fitz.open(pdf_path) as check_doc:
            pg1 = check_doc[0]
            p1_xrefs = [info["xref"] for info in pg1.get_image_info(xrefs=True)]
            assert len(p1_xrefs) == 4

            orig_get_key = check_doc.xref_get_key

            def _mock_xref_get_key(xref: int, key: str) -> tuple[str, str]:
                if xref == p1_xrefs[1] and key == "Filter":
                    return ("array", "[/FlateDecode /JBIG2Decode]")
                return orig_get_key(xref, key)

            monkeypatch.setattr(check_doc, "xref_get_key", _mock_xref_get_key)
            opt1 = inspect_page_optical_dpi(pg1)
            assert opt1["has_full_page_scan"] is True
            assert opt1["optical_dpi"] is not None and opt1["optical_dpi"] >= 280.0
            assert opt1["uses_jbig2"] is True

            # Verify underlying layer [0] with 1-bit /Mask stencil stream using [/JBIG2Decode]
            pg2 = check_doc[1]
            p2_xrefs = [info["xref"] for info in pg2.get_image_info(xrefs=True)]
            assert len(p2_xrefs) == 2

            def _mock_mask_xref(xref: int, key: str) -> tuple[str, str]:
                if xref == p2_xrefs[0] and key == "Mask":
                    return ("xref", "9999 0 R")
                if xref == 9999 and key == "Filter":
                    return ("array", "[/JBIG2Decode]")
                return orig_get_key(xref, key)

            monkeypatch.setattr(check_doc, "xref_get_key", _mock_mask_xref)
            opt2 = inspect_page_optical_dpi(pg2)
            assert opt2["uses_jbig2"] is True

    def test_originals_pdf_strips_derivative_xrefs_preserves_proportion_no_double_rotation_and_honest_witness_flag(
        self, tmp_path: Path
    ) -> None:
        # Build upright portrait image (200x300) with dark header bar at top (y=10..40)
        img = Image.new("RGB", (200, 300), (242, 242, 242))
        ImageDraw.Draw(img).rectangle([20, 10, 180, 35], fill=(15, 15, 15))
        jp2_buf = io.BytesIO()
        img.save(jp2_buf, format="TIFF")

        zip_path = tmp_path / "rot_item_tif.zip"
        with zipfile.ZipFile(zip_path, "w") as zf:
            zf.writestr("rot_item_tif/rot_item_001.tif", jp2_buf.getvalue())

        # Derivative PDF has landscape MediaBox (320x200) rotated 90 deg -> visual portrait (200x320, slightly taller crop)
        # PLUS an old background raster image xref that MUST NOT survive into .originals.pdf
        deriv_pdf = tmp_path / "rot_item.pdf"
        deriv = fitz.open()
        dp = deriv.new_page(width=320, height=200)
        old_img = io.BytesIO()
        Image.new("L", (160, 100), 120).save(old_img, format="PNG")
        dp.insert_image(dp.rect, stream=old_img.getvalue())
        dp.set_rotation(90)
        dp.remove_rotation()
        dp.set_rotation(90)
        # Rebuild clean rotated derivative page with MediaBox 320x200 and rotation=90
        deriv.close()

        deriv = fitz.open()
        dp = deriv.new_page(width=320, height=200)
        dp.insert_image(dp.rect, stream=old_img.getvalue())
        dp.set_rotation(90)
        tw = fitz.TextWriter(dp.rect)
        tw.append((25, 60), "Upright rotated witness line", font=fitz.Font("helv"), fontsize=10)
        tw.write_text(dp, render_mode=3)
        deriv.save(deriv_pdf)
        deriv.close()

        out_pdf = tmp_path / "rot_item.originals.pdf"
        res = build_originals_pdf_from_jp2_zip(zip_path, out_pdf, ppi=100, derivative_pdf_path=deriv_pdf)
        assert res["preserved_ocr_witness"] is True

        with fitz.open(out_pdf) as out_doc:
            pg = out_doc[0]
            imgs = pg.get_images(full=True)
            assert len(imgs) == 1, f"Expected single clean camera image xref, got {imgs}"
            assert "Upright rotated witness line" in pg.get_text("text", sort=True)
            pix = pg.get_pixmap()
            rendered = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
            assert rendered.height > rendered.width, f"Expected upright portrait render, got {rendered.size}"
            # Top bar must still be at the top (not double-rotated to right/left edge!)
            top_px = rendered.getpixel((rendered.width // 2, int(rendered.height * 0.08)))
            assert max(top_px) < 60, f"Expected dark top bar upright, got pixel {top_px}"

        # Mismatched derivative page count (2 pages vs 1 JP2) must report preserved_ocr_witness=False!
        mismatch_deriv = tmp_path / "mismatch.pdf"
        d2 = fitz.open()
        d2.new_page(width=200, height=300)
        d2.new_page(width=200, height=300)
        d2.save(mismatch_deriv)
        d2.close()
        out_mismatch = tmp_path / "mismatch.originals.pdf"
        res_mis = build_originals_pdf_from_jp2_zip(zip_path, out_mismatch, ppi=100, derivative_pdf_path=mismatch_deriv)
        assert res_mis["preserved_ocr_witness"] is False

    def test_scandata_filters_color_cards_and_sorts_three_digit_leaves_numerically(self) -> None:
        assert _leaf_number("book_001.jp2") == 1
        assert _leaf_number("book_0099.jp2") == 99
        assert _leaf_number("book_10000.jp2") == 10000

        scandata_xml = """
        <bookData><pageData>
          <page leafNum="1"><pageType>Title</pageType></page>
          <page leafNum="2"><pageType>Normal</pageType></page>
          <page leafNum="10"><pageType>Color Card</pageType></page>
          <page leafNum="11"><pageType>Delete</pageType></page>
        </pageData></bookData>
        """
        parsed = dict(parse_scandata_leaves(scandata_xml))
        assert parsed[1] is True
        assert parsed[10] is False
        assert parsed[11] is False

        # Numeric sort must put _9.jp2 / _009.jp2 before _0010.jp2 and _10000.jp2 after _9999.jp2
        unsorted = ["vol_10000.jp2", "vol_002.jp2", "vol_001.jp2", "vol_010.jp2", "vol_011.jp2", "vol_9999.jp2"]
        scandata_large = """
        <bookData><pageData>
          <page leafNum="1"><pageType>Title</pageType></page>
          <page leafNum="2"><pageType>Normal</pageType></page>
          <page leafNum="10"><pageType>Color Card</pageType></page>
          <page leafNum="11"><pageType>White Card</pageType></page>
          <page leafNum="9999"><pageType>Normal</pageType></page>
          <page leafNum="10000"><pageType>Normal</pageType></page>
        </pageData></bookData>
        """
        ordered = access_leaves(unsorted, scandata_large)
        assert ordered == ["vol_001.jp2", "vol_002.jp2", "vol_9999.jp2", "vol_10000.jp2"]

    def test_sparse_half_title_not_dropped_as_blank_and_dpi_change_invalidates_cached_png(
        self, tmp_path: Path
    ) -> None:
        # Image-only PDF (0 OCR witness chars) with tiny centered "FINIS." word on faint sepia paper
        img = Image.new("RGB", (1200, 1800), (235, 228, 210))
        draw = ImageDraw.Draw(img)
        # Draw 5 tiny character strokes near center (~36x14 px total -> global ink ~0.0002, 8x8 tile ~0.007!)
        for i in range(5):
            x = 575 + i * 10
            draw.rectangle([x, 880, x + 5, 896], fill=(85, 78, 68))
        img_buf = io.BytesIO()
        img.save(img_buf, format="PNG")

        pdf_path = tmp_path / "sparse_finis.pdf"
        doc = fitz.open()
        pg = doc.new_page(width=288, height=432)  # 300 DPI native = 1200x1800
        pg.insert_image(pg.rect, stream=img_buf.getvalue())
        doc.save(pdf_path)
        doc.close()

        out_png = tmp_path / "renders" / "page_0001.png"
        # First write a tiny stale 150-DPI PNG so reuse_existing must invalidate it when dpi=300!
        out_png.parent.mkdir(parents=True, exist_ok=True)
        Image.new("L", (600, 900), 230).save(out_png)

        pf = inspect_and_render_page(pdf_path, 1, out_png, dpi=300, reuse_existing=True)
        assert pf.render_px == (1200, 1800), f"Stale 600x900 PNG was not invalidated: {pf.render_px}"
        assert pf.is_blank_or_tissue is False, "Sparse FINIS leaf on image-only PDF was falsely marked blank!"

    def test_sorted_witness_text_non_destructive_scan_collection_and_partial_bundle_fill(
        self, tmp_path: Path
    ) -> None:
        pdf_path = tmp_path / "two_col_witness.pdf"
        doc = fitz.open()
        p1 = doc.new_page(width=400, height=600)
        # Insert out-of-order stream blocks (bottom line written before top line in PDF stream)
        p1.insert_text((40, 500), "Bottom witness line", fontsize=11)
        p1.insert_text((40, 80), "Top witness line", fontsize=11)
        doc.new_page(width=400, height=600)
        doc.save(pdf_path)
        doc.close()

        wit_txt = tmp_path / "wit_p1.txt"
        inspect_and_render_page(pdf_path, 1, tmp_path / "p1.png", out_witness_txt=wit_txt)
        txt = wit_txt.read_text(encoding="utf-8")
        assert txt.index("Top witness line") < txt.index("Bottom witness line")

        # collect_existing_local_scans must NOT delete .json files in scans_dir
        scans_dir = tmp_path / "scans"
        scans_dir.mkdir()
        keep_json = scans_dir / "manifest.json"
        keep_json.write_text('{"keep": true}', encoding="utf-8")
        Image.new("L", (100, 150), 240).save(scans_dir / "page_0001.png")

        found = collect_existing_local_scans(scans_dir)
        assert keep_json.is_file(), "collect_existing_local_scans destructively unlinked manifest.json!"
        assert found == {1: "scans/page_0001.png"}

        # bundle_local_scans must still render missing page 2 even though page 1 already exists!
        bundled = bundle_local_scans({1, 2}, 2, scans_dir, run_dir=None, source_pdf=pdf_path)
        assert 1 in bundled and 2 in bundled
        assert (scans_dir / "page_0002.png").is_file()

    def test_upright_rerender_and_two_page_spread_split_preserve_leaf_invariant(self, tmp_path: Path) -> None:
        assert is_valid_printed_folio("14-15", 8) is True
        assert is_valid_printed_folio("xiv-xv", 8) is True

        # Create a 2-page landscape spread (2400x1600) with left page ink, central gutter valley, right page ink
        spread = Image.new("L", (1600, 1100), 245)
        sdraw = ImageDraw.Draw(spread)
        for y in range(180, 920, 36):
            sdraw.rectangle([140, y, 680, y + 12], fill=35)
            sdraw.rectangle([920, y, 1460, y + 12], fill=35)
        gutter = detect_two_page_spread_gutter(spread)
        assert gutter is not None and 450 <= gutter <= 550

        # End-to-end pipeline test: Page 1 is rotated_cw_90, Page 2 is a 2-page landscape spread
        repo_root = tmp_path / "repo"
        for sub in ("books/spread-test", "schemas", "config", "prompts"):
            (repo_root / sub).mkdir(parents=True, exist_ok=True)
        real_root = Path(__file__).resolve().parents[1]
        for sf in (real_root / "schemas").glob("*.json"):
            (repo_root / "schemas" / sf.name).write_text(sf.read_text(encoding="utf-8"), encoding="utf-8")
        for cf in ("pricing.json", "profiles.json"):
            (repo_root / "config" / cf).write_text((real_root / "config" / cf).read_text(encoding="utf-8"), encoding="utf-8")
        for pf_md in (real_root / "prompts").glob("*.md"):
            (repo_root / "prompts" / pf_md.name).write_text(pf_md.read_text(encoding="utf-8"), encoding="utf-8")

        pdf_path = repo_root / "sources" / "test.pdf"
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        doc = fitz.open()
        # Page 1: portrait leaf with sideways content
        p1 = doc.new_page(width=300, height=450)
        p1_img = Image.new("L", (1200, 1800), 242)
        ImageDraw.Draw(p1_img).rectangle([200, 200, 1000, 1600], fill=40)
        b1 = io.BytesIO()
        p1_img.save(b1, format="PNG")
        p1.insert_image(p1.rect, stream=b1.getvalue())
        # Page 2: landscape 2-page spread
        p2 = doc.new_page(width=640, height=440)
        b2 = io.BytesIO()
        spread.save(b2, format="PNG")
        p2.insert_image(p2.rect, stream=b2.getvalue())
        doc.save(pdf_path)
        doc.close()

        (repo_root / "books" / "spread-test" / "book.toml").write_text(
            'book_id = "spread-test"\ntitle = "Spread Test"\nsource_pdf = "sources/test.pdf"\n',
            encoding="utf-8",
        )

        class _OrientAndSpreadMock:
            name = "mock"
            model = "mock-v1"
            harness = "mock"

            def __init__(self) -> None:
                self.calls: list[ProviderRequest] = []

            def generate(self, req: ProviderRequest) -> ProviderResult:
                self.calls.append(req)
                img_name = Path(req.image_paths[0]).name
                prov = {"provider": "mock", "model": "mock-v1", "harness": "mock", "cost_estimate_usd": 0.0}
                if "upright" in img_name:
                    wire = PageExtractWire(
                        printed_folio="1",
                        page_orientation="upright",
                        blocks=[WireBlock(type="body", bbox=[100, 100, 900, 300], text="Upright foldout table text.")],
                    ).model_dump()
                    return ProviderSuccess(data=wire, raw_response={}, provenance=prov)
                if req.settings.get("page_number") == 1:
                    wire = PageExtractWire(
                        printed_folio=None,
                        page_orientation="rotated_cw_90",
                        blocks=[WireBlock(type="body", bbox=[100, 100, 900, 900], text="Sideways pass.")],
                    ).model_dump()
                    return ProviderSuccess(data=wire, raw_response={}, provenance=prov)
                if "spread_left" in img_name:
                    wire = PageExtractWire(
                        printed_folio="2",
                        blocks=[WireBlock(type="body", bbox=[100, 120, 900, 800], text="Verso left page prose.")],
                    ).model_dump()
                    return ProviderSuccess(data=wire, raw_response={}, provenance=prov)
                if "spread_right" in img_name:
                    wire = PageExtractWire(
                        printed_folio="3",
                        blocks=[WireBlock(type="body", bbox=[100, 120, 900, 800], text="Recto right page prose.")],
                    ).model_dump()
                    return ProviderSuccess(data=wire, raw_response={}, provenance=prov)
                return ProviderSuccess(
                    data=PageExtractWire(printed_folio="2", blocks=[]).model_dump(),
                    raw_response={},
                    provenance=prov,
                )

        mock_prov = _OrientAndSpreadMock()
        res = run_extraction(
            "spread-test",
            kind="experiment",
            run_id="exp-b1",
            primary_provider_override=mock_prov,
            repo_root=repo_root,
            resume=False,
        )
        assert res["ok"] is True
        pages_out: list[dict[str, Any]] = res["pages"]
        assert [p["page_number"] for p in pages_out] == [1, 2]
        # Page 1 re-extracted upright and inverse-projected bbox back to original leaf coordinates:
        # upright [100, 100, 900, 300] from rotated_cw_90 -> orig_x = [1000-300, 1000-100] = [700, 900], orig_y = [100, 900]
        p1_ir = pages_out[0]
        assert p1_ir["blocks"][0]["plain_text"] == "Upright foldout table text."
        assert p1_ir["blocks"][0]["bbox"] == [700, 100, 900, 900]
        assert "auto_uprighted:rotated_cw_90" in p1_ir["warning_codes"]

        # Page 2 split into left + right halves while keeping page_number=2 and mapping x into left/right halves
        p2_ir = pages_out[1]
        assert [b["plain_text"] for b in p2_ir["blocks"]] == ["Verso left page prose.", "Recto right page prose."]
        assert p2_ir["blocks"][0]["bbox"][2] <= 560
        assert p2_ir["blocks"][1]["bbox"][0] >= 440
        assert p2_ir["printed_folio"] == "2-3"
        assert "two_page_spread" in p2_ir["warning_codes"]


class TestStageB2ProvidersRouterAndBatch:
    def test_two_band_split_strips_scanline_prefixes_before_dedup_and_finds_whitespace_seams(
        self, tmp_path: Path
    ) -> None:
        from lanterns.providers.router import (
            find_two_band_split_seams,
            merge_two_band_wires,
        )

        # Top band ends with [L14] overlap block; bottom band begins with [L01] of the identical block
        top_wire = {
            "printed_folio": "42",
            "page_orientation": "upright",
            "warning_codes": [],
            "blocks": [
                {"type": "body", "bbox": [100, 150, 900, 420], "text": "[L01] Opening paragraph."},
                {"type": "body", "bbox": [100, 880, 900, 970], "text": "[L14] Shared seam paragraph across bands."},
            ],
        }
        bot_wire = {
            "printed_folio": None,
            "page_orientation": "upright",
            "warning_codes": [],
            "blocks": [
                {"type": "body", "bbox": [100, 30, 900, 150], "text": "[L01] Shared seam paragraph across bands."},
                {"type": "signature", "bbox": [600, 700, 900, 780], "text": "[L08] Yours, M."},
            ],
        }
        merged = merge_two_band_wires(top_wire, bot_wire)
        texts = [b["text"] for b in merged["blocks"]]
        assert texts == [
            "Opening paragraph.",
            "Shared seam paragraph across bands.",
            "Yours, M.",
        ], f"Scanline-prefixed seam block was duplicated or unstripped: {texts}"

        # Dynamic whitespace seam finder avoids slicing through thick dark ink bars placed right at y=460 and y=540
        img = Image.new("L", (800, 1000), 245)
        draw = ImageDraw.Draw(img)
        draw.rectangle([80, 452, 720, 468], fill=20)  # Dark text line right at default 460!
        draw.rectangle([80, 532, 720, 548], fill=20)  # Dark text line right at default 540!
        top_y1, bot_y0 = find_two_band_split_seams(img)
        assert not (452 <= bot_y0 <= 468), f"bottom_y0={bot_y0} sliced directly through dark text line 452..468!"
        assert not (532 <= top_y1 <= 548), f"top_y1={top_y1} sliced directly through dark text line 532..548!"
        assert bot_y0 < top_y1

    def test_router_preserves_flex_tier_short_circuits_auth_and_skips_repetition_loops(
        self, tmp_path: Path
    ) -> None:
        from lanterns.providers.base import ProviderError, ProviderErrorKind
        from lanterns.providers.router import FallbackRouter

        img_p = tmp_path / "p.png"
        Image.new("L", (400, 600), 245).save(img_p)

        # 1. Gemini Tier-2 scanline retry MUST preserve service_tier="flex"
        seen_tiers: list[str | None] = []

        class _FlexGeminiStub:
            name = "gemini"
            model = "gemini-4-hydrogen"
            harness = "sdk"

            def __init__(self) -> None:
                self.n = 0

            def generate(self, req: ProviderRequest) -> ProviderResult:
                seen_tiers.append((req.settings or {}).get("service_tier"))
                self.n += 1
                if self.n == 1:
                    return ProviderError(ProviderErrorKind.RECITATION, "recitation")
                return ProviderSuccess(
                    data=PageExtractWire(printed_folio="1", blocks=[]).model_dump(),
                    raw_response={},
                    provenance={"provider": "gemini", "model": self.model, "cost_estimate_usd": 0.001},
                )

        r_flex = FallbackRouter(_FlexGeminiStub(), prompt_fallback_text="Prompt")
        out_flex = r_flex.execute_page(
            ProviderRequest(prompt="", schema_name="page_extract_wire", image_paths=[str(img_p)], settings={"service_tier": "flex", "cached_content": "caches/1"}),
            page_number=1,
        )
        assert not out_flex.failed_closed
        assert seen_tiers == ["flex", "flex"], f"service_tier='flex' was stripped on Gemini retry: {seen_tiers}"

        # 2. AUTH error on Gemini primary MUST short-circuit same-family alt and go straight to cross-family
        class _AuthStub:
            def __init__(self, name: str, model: str, ok: bool = False) -> None:
                self.name = name
                self.model = model
                self.harness = "sdk"
                self.ok = ok
                self.called = 0

            def generate(self, req: ProviderRequest) -> ProviderResult:
                self.called += 1
                if not self.ok:
                    return ProviderError(ProviderErrorKind.AUTH, "bad key")
                return ProviderSuccess(
                    data=PageExtractWire(printed_folio="1", blocks=[]).model_dump(),
                    raw_response={},
                    provenance={"provider": self.name, "model": self.model, "cost_estimate_usd": 0.001},
                )

        g_prim = _AuthStub("gemini", "gemini-4-hydrogen", ok=False)
        g_alt = _AuthStub("gemini", "gemini-3.8-flash", ok=False)
        c_back = _AuthStub("anthropic", "claude-sonnet-5-5", ok=True)
        r_auth = FallbackRouter(g_prim, fallback_providers=[g_alt, c_back])
        out_auth = r_auth.execute_page(ProviderRequest(prompt="P", schema_name="page_extract_wire"), page_number=2)
        assert not out_auth.failed_closed
        assert g_alt.called == 0, "Same-family Gemini alt was called despite AUTH failure on Gemini primary!"
        assert c_back.called == 1

        # 3. Degenerate repetition loop on MAX_TOKENS skips 32k/65k token-burn and jumps straight to 2-band split
        loop_text = '{"blocks": [{"text": "' + ("the same repeated phrase again " * 25)
        loop_calls: list[tuple[int, str]] = []

        class _LoopStub:
            name = "gemini"
            model = "gemini-4-hydrogen"
            harness = "sdk"

            def generate(self, req: ProviderRequest) -> ProviderResult:
                mx = int((req.settings or {}).get("max_output_tokens") or 16384)
                im = Path(req.image_paths[0]).name
                loop_calls.append((mx, im))
                if "band_" not in im:
                    return ProviderError(
                        ProviderErrorKind.MAX_TOKENS,
                        "max_tokens",
                        raw_response={"candidates": [{"content": {"parts": [{"text": loop_text}]}}]},
                    )
                return ProviderSuccess(
                    data=PageExtractWire(printed_folio="5", blocks=[]).model_dump(),
                    raw_response={},
                    provenance={"provider": "gemini", "model": self.model, "cost_estimate_usd": 0.001},
                )

        r_loop = FallbackRouter(_LoopStub(), band_split_dir=tmp_path / "loop_bands")
        out_loop = r_loop.execute_page(
            ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img_p)], settings={"max_output_tokens": 16384}),
            page_number=5,
        )
        assert not out_loop.failed_closed
        assert [c[0] for c in loop_calls] == [16384, 16384, 16384], f"Repetition loop burned 32k/65k retries: {loop_calls}"

    def test_batch_runner_per_page_resume_413_bisect_checkpoint_failed_gemini_and_scan_override(
        self, tmp_path: Path
    ) -> None:
        from lanterns.core.cost import CostLedger
        from lanterns.core.models import PageIR
        from lanterns.extraction.batch_runner import execute_batch_candidate_pages
        from lanterns.extraction.pdf_ingest import PagePreflight
        from lanterns.providers.gemini_cli_harness import save_native_scan_check
        from lanterns.providers.router import FallbackRouter

        run_root = tmp_path / "batch_b2"
        raw_dir = run_root / "raw_wire"
        pages_dir = run_root / "pages"
        book_dir = tmp_path / "books" / "b2-book"
        raw_dir.mkdir(parents=True)
        pages_dir.mkdir(parents=True)

        # Page 1 has a committed $0 scan_override -> must NEVER be submitted to batch!
        save_native_scan_check(
            book_dir,
            1,
            PageExtractWire(
                printed_folio="1",
                blocks=[WireBlock(type="body", bbox=[10, 10, 900, 200], text="From committed scan override.")],
            ).model_dump(),
        )

        # Pages 2 & 3 were previously bisected into chunk_001a ([2]) and chunk_001b ([3], which expired!)
        # Page 4 & 5 are new; submitting [4, 5] together triggers HTTP 413 once, bisecting into [4] (succeeds) and [5] (succeeds)
        manifest_path = run_root / "batch_jobs.json"
        manifest_path.write_text(
            json.dumps(
                {
                    "version": "batch-jobs-v1",
                    "chunks": {
                        "chunk_001a": {
                            "backend": "gemini",
                            "job_id": "batches/ok_2",
                            "pages": [2],
                            "status": "submitted",
                        },
                        "chunk_001b": {
                            "backend": "gemini",
                            "job_id": "batches/expired_3",
                            "pages": [3],
                            "status": "submitted",
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        class _GeminiBatchB2Stub:
            name = "gemini"
            model = "gemini-3.8-flash"
            harness = "sdk"

            def __init__(self) -> None:
                self.submitted_keys: list[list[str]] = []
                self.manifest_snapshots_on_submit: list[dict[str, Any]] = []

            def submit_batch_job(self, items: list[Any], *_args: Any, **_kwargs: Any) -> str:
                keys = [it.key for it in items]
                if len(keys) > 1:
                    raise RuntimeError("HTTP 413 request_too_large")
                self.submitted_keys.append(keys)
                self.manifest_snapshots_on_submit.append(json.loads(manifest_path.read_text(encoding="utf-8")))
                # Verify scanline prefix was applied when router.use_scanline_prefix=True
                assert "ANTI-RECITATION SCANLINE MODE" in (items[0].request.dynamic_suffix or "")
                return f"batches/new_{keys[0]}"

            def retrieve_batch_job(self, job_name: str) -> dict[str, Any]:
                if "expired" in job_name:
                    return {"id": job_name, "state": "JOB_STATE_EXPIRED", "dest_file": None}
                return {"id": job_name, "state": "JOB_STATE_SUCCEEDED", "dest_file": f"files/{job_name}"}

            def collect_batch_job_results(self, job_name: str, reqs: dict[str, ProviderRequest]) -> dict[str, ProviderResult]:
                if "expired" in job_name:
                    from lanterns.providers.gemini import _classify_batch_job_failure

                    return _classify_batch_job_failure(job_name, "JOB_STATE_EXPIRED", reqs)
                return {
                    cid: ProviderSuccess(
                        data=PageExtractWire(
                            printed_folio=cid.split("-")[1],
                            blocks=[WireBlock(type="body", bbox=[10, 10, 900, 200], text=f"Batch ok {cid}")],
                        ).model_dump(),
                        raw_response={},
                        provenance={"provider": "gemini", "model": "gemini-3.8-flash", "is_batch": True, "cost_estimate_usd": 0.004},
                    )
                    for cid in reqs
                }

            def generate(self, req: ProviderRequest) -> ProviderResult:
                return ProviderSuccess(
                    data=PageExtractWire(
                        printed_folio="3",
                        blocks=[WireBlock(type="body", bbox=[10, 10, 900, 200], text="Rescued expired page 3.")],
                    ).model_dump(),
                    raw_response={},
                    provenance={"provider": "gemini", "model": "gemini-3.8-flash", "cost_estimate_usd": 0.008},
                )

        stub = _GeminiBatchB2Stub()
        router = FallbackRouter(stub, book_dir=book_dir, prefer_scan_checks=True, use_scanline_prefix=True)
        ledger = CostLedger(run_root / "cost_ledger.jsonl", ceiling_usd=2.0, default_reservation_usd=0.02)
        preflights = {
            p: PagePreflight(
                page_number=p,
                width_pt=400.0,
                height_pt=600.0,
                witness_text="",
                witness_char_count=0,
                global_ink_ratio=0.1,
                max_tile_ink_ratio=0.2,
                is_blank_or_tissue=False,
                uses_jbig2=False,
                is_mrc_derivative=False,
                source_page_sha256=f"sha-{p}",
            )
            for p in (1, 2, 3, 4, 5)
        }
        page_map: dict[int, PageIR] = {}
        execute_batch_candidate_pages(
            to_extract=[1, 2, 3, 4, 5],
            primary_provider=stub,
            build_request_fn=lambda p: ProviderRequest(
                prompt="Extract", schema_name="page_extract_wire", settings={"page_number": p}
            ),
            router=router,
            ledger=ledger,
            preflights=preflights,
            run_root=run_root,
            raw_wire_dir=raw_dir,
            pages_out_dir=pages_dir,
            page_map=page_map,
            resume=True,
            chunk_size=25,  # Different chunk size from prior bisected [2] and [3]!
            poll_interval_s=0.01,
        )
        # Page 1 resolved via scan_override; Pages 2 & 3 resumed without resubmission; only [4] and [5] submitted!
        assert stub.submitted_keys == [["page-0004"], ["page-0005"]]
        # Before [5] was submitted, [4]'s bisected sub-chunk MUST already have been checkpointed to batch_jobs.json!
        second_snap_chunks = stub.manifest_snapshots_on_submit[1]["chunks"]
        assert any(c.get("pages") == [4] for c in second_snap_chunks.values())
        assert page_map[1].blocks[0].plain_text == "From committed scan override."
        assert "Batch ok page-0002" in page_map[2].blocks[0].plain_text
        assert page_map[3].rescued is True and "Rescued expired page 3." in page_map[3].blocks[0].plain_text
        assert ledger._reserved_usd == pytest.approx(0.0)

    def test_anthropic_lossless_webp_client_reuse_batch_no_ephemeral_cache_and_gemini_openai_retries(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import httpx

        from lanterns.providers.anthropic import AnthropicProvider, encode_claude_page_image
        from lanterns.providers.gemini import GeminiProvider, _classify_batch_row_error
        from lanterns.providers.openai_compat import OpenAICompatProvider

        # 1. Anthropic lossless WebP encoding (zero lossy compression artifacts!)
        src_img = Image.new("L", (400, 600), 242)
        ImageDraw.Draw(src_img).rectangle([50, 50, 55, 70], fill=17)
        img_file = tmp_path / "sharp.png"
        src_img.save(img_file)
        blk, meta = encode_claude_page_image(str(img_file))
        assert meta.get("lossless") is True
        import base64

        decoded = Image.open(io.BytesIO(base64.b64decode(blk["source"]["data"]))).convert("L")
        assert decoded.getpixel((52, 60)) == 17, "Lossy WebP altered exact pixel intensity!"

        # 2. Anthropic client reuse + batch inherits enable_context_cache and respects enable_batch_context_cache=False
        ap = AnthropicProvider(model="claude-sonnet-5-5", api_key="sk-ant-test")
        c1 = ap._get_client(60.0)
        c2 = ap._get_client(60.0)
        assert c1 is c2, "AnthropicProvider leaked a new client instance on identical timeout!"
        ap.close()

        req = ProviderRequest(prompt="Prompt text", schema_name="page_extract_wire", image_paths=[str(img_file)])
        sync_kwargs, _ = ap.build_payload(req)
        batch_kwargs, _ = ap.build_payload(req, is_batch=True)
        req_opt_out = ProviderRequest(
            prompt="Prompt text",
            schema_name="page_extract_wire",
            image_paths=[str(img_file)],
            settings={"enable_batch_context_cache": False},
        )
        batch_opt_out_kwargs, _ = ap.build_payload(req_opt_out, is_batch=True)
        assert "cache_control" in sync_kwargs["messages"][0]["content"][0]
        assert "cache_control" in batch_kwargs["messages"][0]["content"][0]
        assert "cache_control" not in batch_opt_out_kwargs["messages"][0]["content"][0]

        # 3. Gemini structured batch row error classification + configurable timeout_ms + evaluate_decisions retry
        assert _classify_batch_row_error({"code": 429, "message": "Resource exhausted"}).kind.value == "rate_limited"
        assert _classify_batch_row_error({"code": 503, "message": "Unavailable"}).kind.value == "provider_unavailable"

        gp = GeminiProvider(model="gemini-decision-1", api_key="gm-test", max_retries=2, base_backoff_s=0.01)
        dec_attempts = 0

        class _FakeDecisions:
            def create(self, **_kw: Any) -> Any:
                nonlocal dec_attempts
                dec_attempts += 1
                if dec_attempts == 1:
                    raise TimeoutError("Read timed out")

                class _FakeResp:
                    def model_dump(self, mode: str = "json") -> dict[str, Any]:
                        return {
                            "answers": {"q1": {"type": "noul", "noul": 0.9, "confidence": 0.95}},
                            "usage": {"input_tokens": 100},
                        }

                return _FakeResp()

        class _FakeGenAIClient:
            decisions = _FakeDecisions()

        seen_client_timeouts: list[int] = []
        monkeypatch.setattr(
            gp,
            "_get_client",
            lambda _g, _ver, timeout_ms=180_000: seen_client_timeouts.append(timeout_ms) or _FakeGenAIClient(),
        )
        dec_res = gp.evaluate_decisions("ctx", {"q1": {"type": "noul"}}, timeout_ms=45_000)
        assert dec_attempts == 2
        assert seen_client_timeouts[-1] == 45_000
        assert not hasattr(dec_res, "kind") and dec_res.answers["q1"].verdict == "yes"

        # 4. OpenAI-compat omits redundant raw schema prompt when using structured json_schema AND retries httpx.HTTPError
        oa = OpenAICompatProvider(provider_name="openrouter", model="qwen/qwen3-vl-235b-a22b-instruct", api_key="or-test", max_retries=2)
        monkeypatch.setattr("time.sleep", lambda _s: None)
        body_struct = oa._build_payload(req, response_mode="json_schema")
        assert body_struct["response_format"]["type"] == "json_schema"
        assert "Return ONLY a single valid JSON object matching this schema:" not in body_struct["messages"][0]["content"][0]["text"]

        post_calls = 0

        class _TransportFlakyClient:
            def post(self, *_a: Any, **_kw: Any) -> httpx.Response:
                nonlocal post_calls
                post_calls += 1
                if post_calls == 1:
                    raise httpx.ConnectError("TLS reset")
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "stop", "message": {"content": '{"printed_folio":"1","warning_codes":[],"blocks":[]}'}}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 10},
                    },
                )

        oa._http_client = _TransportFlakyClient()  # type: ignore[assignment]
        oa_res = oa.generate(ProviderRequest(prompt="P", schema_name="page_extract_wire"))
        assert post_calls == 2
        assert isinstance(oa_res, ProviderSuccess)


class TestStageB3PromptsStructureAndHotspots:
    def test_prompts_enforce_single_source_table_cells_unruled_footnotes_and_fnref_crop_parity(self) -> None:
        real_root = Path(__file__).resolve().parents[1]
        extract_md = (real_root / "prompts" / "extract_epistolary_v1.md").read_text(encoding="utf-8")
        crop_md = (real_root / "prompts" / "hotspot_crop_verify_v1.md").read_text(encoding="utf-8")

        # Single-source table_row: must NOT instruct joining cells with " | " in text
        assert 'join column texts with `" | "` in `text`' not in extract_md
        assert 'leave `text` empty (`""`)' in extract_md or 'set `text` to `""`' in extract_md
        # Unruled multi-page continuing footnotes + run-in inline salutations
        assert "without a horizontal" in extract_md or "without a dividing rule" in extract_md
        assert "mid-sentence into `salutation`" in extract_md or "single `body` block" in extract_md

        # Hotspot crop prompt must use <fnref> for footnote callouts, matching Pass-1 wire contract
        assert "<fnref>" in crop_md

    def test_structure_pass_preserves_header_footnotes_enclosure_subbatching_snap_recovery_and_claude_schema(
        self,
    ) -> None:
        from lanterns.core.models import BlockIR, PageIR
        from lanterns.extraction.structure_pass import (
            _PASS2B_OBJECT_SCHEMA,
            _snap_contiguous_spans,
            _split_section_subbatches,
            prepare_structure_blocks_with_glosses,
        )

        # 1. Header footnote glosses survive into skeleton formatting without polluting content_blocks
        p1 = PageIR(
            page_number=10,
            blocks=[
                BlockIR(
                    block_id="p0010-b0001",
                    page_number=10,
                    reading_order=0,
                    type="letter_header",
                    bbox=[100, 100, 900, 150],
                    tagged_text="LETTER XII.<fnref>*</fnref>",
                    plain_text="LETTER XII.*",
                ),
                BlockIR(
                    block_id="p0010-b0002",
                    page_number=10,
                    reading_order=1,
                    type="body",
                    bbox=[100, 170, 900, 600],
                    tagged_text="I arrived safely yesterday.",
                    plain_text="I arrived safely yesterday.",
                ),
                BlockIR(
                    block_id="p0010-b0003",
                    page_number=10,
                    reading_order=2,
                    type="footnote",
                    note_label="*",
                    bbox=[100, 820, 900, 900],
                    tagged_text="* Addressed to Lady Holland from Venice, June 4, 1818.",
                    plain_text="* Addressed to Lady Holland from Venice, June 4, 1818.",
                ),
            ],
        )
        c_blocks, _, glosses = prepare_structure_blocks_with_glosses([p1])
        assert [b.block_id for b in c_blocks] == ["p0010-b0001", "p0010-b0002"]
        assert "Lady Holland" in glosses.get("p0010-b0001", "")

        # 2. _split_section_subbatches must NOT split on an enclosed letter_header AND must split giant non-letter sections
        enc_blocks: list[BlockIR] = []
        for i in range(1, 360):
            btype = "body"
            trans = "none"
            if i == 1:
                btype, trans = "letter_header", "starts_new_letter"
            elif i == 330:
                btype, trans = "letter_header", "starts_enclosure"
            elif i == 345:
                btype, trans = "signature", "ends_enclosure"
            elif i == 350:
                btype, trans = "letter_header", "starts_new_letter"
            enc_blocks.append(
                BlockIR(
                    block_id=f"p0001-b{i:04d}",
                    page_number=1,
                    reading_order=i,
                    type=btype,  # type: ignore[arg-type]
                    epistolary_transition=trans,  # type: ignore[arg-type]
                    bbox=[100, 100, 900, 150],
                    tagged_text=f"“Line {i} quoted text”",
                    plain_text=f"“Line {i} quoted text”",
                )
            )
        batches = _split_section_subbatches(enc_blocks, max_openers=50, max_lines=300)
        assert len(batches) == 2
        assert batches[1][0].block_id == "p0001-b0350", (
            f"Subbatch split tore parent letter at enclosed header {batches[1][0].block_id}!"
        )

        # Giant non-letter narrative section (> 420 skeleton lines, zero letter_headers) splits on heading boundary
        narr_blocks = [
            BlockIR(
                block_id=f"p0002-b{i:04d}",
                page_number=2,
                reading_order=i,
                type="heading" if i in {1, 340} else "editorial",
                heading_level=2 if i in {1, 340} else None,
                bbox=[100, 100, 900, 150],
                tagged_text=f"Paragraph {i}",
                plain_text=f"Paragraph {i}",
            )
            for i in range(1, 500)
        ]
        narr_batches = _split_section_subbatches(narr_blocks, max_openers=160, max_lines=420)
        assert len(narr_batches) == 2 and narr_batches[1][0].block_id == "p0002-b0340"

        # 3. _snap_contiguous_spans recovers missing/typo start_block_id from previous end + valid end_block_id
        three_blks = [
            BlockIR(block_id=f"p0001-b000{i}", page_number=1, reading_order=i, type="body", bbox=[0, 0, 10, 10], tagged_text="x", plain_text="x")
            for i in (1, 2, 3)
        ]
        snapped = _snap_contiguous_spans(
            [
                {"kind": "letter", "start_block_id": "p0001-b0001", "end_block_id": "p0001-b0001"},
                {"kind": "letter", "start_block_id": "TYPO-ID", "end_block_id": "p0001-b0002"},
                {"kind": "letter", "start_block_id": " P0001-B0003 ", "end_block_id": "p0001-b0003"},
            ],
            three_blks,
            default_kind="letter",
            default_title="T",
        )
        assert [(s["start_idx"], s["end_idx"]) for s in snapped] == [(0, 0), (1, 1), (2, 2)]

        # 4. _PASS2B_OBJECT_SCHEMA has zero tuple `prefixItems` anywhere so Anthropic output_config accepts it
        schema_json = json.dumps(_PASS2B_OBJECT_SCHEMA)
        assert "prefixItems" not in schema_json

    def test_pass2c_two_page_seam_strip_multi_block_enclosure_and_escalation_resilience(
        self, tmp_path: Path
    ) -> None:
        from lanterns.core.models import BlockIR
        from lanterns.extraction.structure_pass import (
            _apply_enclosure_verdict,
            _crop_boundary_strip,
        )

        # 1. Cross-page boundary stitches bottom of page 1 + top of page 2 into one strip image
        renders = tmp_path / "renders"
        renders.mkdir()
        Image.new("L", (600, 900), 235).save(renders / "page_0001.png")
        Image.new("L", (600, 900), 245).save(renders / "page_0002.png")
        prev_b = BlockIR(
            block_id="p0001-b0009", page_number=1, reading_order=9, type="signature", bbox=[500, 820, 880, 890], tagged_text="A.", plain_text="A."
        )
        curr_b = BlockIR(
            block_id="p0002-b0001", page_number=2, reading_order=1, type="salutation", bbox=[100, 110, 500, 160], tagged_text="Sir,", plain_text="Sir,"
        )
        strip_out = _crop_boundary_strip(
            curr_b, prev_blk=prev_b, run_dir=tmp_path, source_pdf=None, crop_dir=tmp_path / "strips"
        )
        assert strip_out is not None and Path(strip_out).is_file()
        with Image.open(strip_out) as st_im:
            # Combined height should include both bottom of p1 and top of p2 (> single top strip ~270px)
            assert st_im.height >= 360

        # 2. Unclosed opener enclosure (`letter_header`) spans enclosed body + signature, stopping before outer postscript
        sec_blocks = [
            BlockIR(block_id="p1-b1", page_number=1, reading_order=1, type="salutation", bbox=[0, 0, 10, 10], tagged_text="Dear X,", plain_text="Dear X,"),
            BlockIR(block_id="p1-b2", page_number=1, reading_order=2, type="body", bbox=[0, 0, 10, 10], tagged_text="I enclose copy:", plain_text="I enclose copy:"),
            BlockIR(block_id="p1-b3", page_number=1, reading_order=3, type="letter_header", epistolary_transition="starts_enclosure", bbox=[0, 0, 10, 10], tagged_text="COPY.", plain_text="COPY."),
            BlockIR(block_id="p1-b4", page_number=1, reading_order=4, type="salutation", bbox=[0, 0, 10, 10], tagged_text="My Lord,", plain_text="My Lord,"),
            BlockIR(block_id="p1-b5", page_number=1, reading_order=5, type="body", bbox=[0, 0, 10, 10], tagged_text="Enclosed prose.", plain_text="Enclosed prose."),
            BlockIR(block_id="p1-b6", page_number=1, reading_order=6, type="signature", bbox=[0, 0, 10, 10], tagged_text="B.", plain_text="B."),
            BlockIR(block_id="p1-b7", page_number=1, reading_order=7, type="body", bbox=[0, 0, 10, 10], tagged_text="Outer resume.", plain_text="Outer resume."),
            BlockIR(block_id="p1-b8", page_number=1, reading_order=8, type="signature", bbox=[0, 0, 10, 10], tagged_text="Outer Sig.", plain_text="Outer Sig."),
        ]
        unit = {
            "unit_id": "unit-0001",
            "kind": "letter",
            "start_block_id": "p1-b1",
            "end_block_id": "p1-b8",
            "block_ids": [b.block_id for b in sec_blocks],
            "children": [],
        }
        updated_units = _apply_enclosure_verdict([unit], sec_blocks, 0, "p1-b3")
        child_ids = updated_units[0]["children"][0]["block_ids"]
        assert child_ids == ["p1-b3", "p1-b4", "p1-b5", "p1-b6"], f"Enclosure truncated early or bled into outer resume: {child_ids}"

    def test_hotspot_verifier_preserves_line_breaks_fixes_unclear_guard_and_protects_sacred_pages(
        self, tmp_path: Path
    ) -> None:
        from lanterns.core.models import BlockIR, PageIR
        from lanterns.extraction.hotspot_verifier import (
            _apply_zoom_comparison,
            collect_epistolary_hotspots,
        )

        # 1. _apply_zoom_comparison: preserves \n on line_breaks_preserved=True, rejects NEW <unclear> over clean text,
        #    and ALLOWS partial <unclear> resolution (2 <unclear> -> 1 <unclear>)!
        clean_verse = BlockIR(
            block_id="p0003-b0002",
            page_number=3,
            reading_order=2,
            type="verse",
            line_breaks_preserved=True,
            bbox=[100, 200, 800, 350],
            tagged_text="First verse line,\nSecond verse line.",
            plain_text="First verse line,\nSecond verse line.",
        )
        corrs: list[dict[str, Any]] = []
        verifs: list[dict[str, Any]] = []
        # Attempt to introduce <unclear> onto clean text MUST be rejected!
        _apply_zoom_comparison(
            clean_verse,
            3,
            ["witness_proper_noun_diff:First"],
            {"blocks": [{"type": "verse", "text": "First <unclear>verse</unclear> line,\nSecond verse line."}]},
            verify_id="v1",
            reviewer_id="rev",
            now_iso="2026-11-22T00:00:00Z",
            corrections=corrs,
            verifications=verifs,
        )
        assert corrs == [], "Hotspot verifier degraded clean text by introducing a new <unclear>!"

        # Legitimate multi-line verse correction MUST preserve \n!
        _apply_zoom_comparison(
            clean_verse,
            3,
            ["witness_proper_noun_diff:First"],
            {"blocks": [{"type": "verse", "text": "Firſt verse line,\nSecond verse line."}]},
            verify_id="v1",
            reviewer_id="rev",
            now_iso="2026-11-22T00:00:00Z",
            corrections=corrs,
            verifications=verifs,
        )
        assert len(corrs) == 1
        assert "\n" in corrs[0]["replacement_tagged_text"]

        # Partial <unclear> resolution (2 <unclear> -> 1 <unclear>) MUST be accepted!
        two_unclear = BlockIR(
            block_id="p0004-b0001",
            page_number=4,
            reading_order=1,
            type="body",
            bbox=[100, 200, 800, 350],
            tagged_text="We reached <unclear>Calcutta</unclear> on <unclear>14th</unclear> May.",
            plain_text="We reached Calcutta on 14th May.",
        )
        corrs2: list[dict[str, Any]] = []
        verifs2: list[dict[str, Any]] = []
        _apply_zoom_comparison(
            two_unclear,
            4,
            ["unclear_span"],
            {"blocks": [{"type": "body", "text": "We reached Calcutta on <unclear>14th</unclear> May."}]},
            verify_id="v1",
            reviewer_id="rev",
            now_iso="2026-11-22T00:00:00Z",
            corrections=corrs2,
            verifications=verifs2,
        )
        assert len(corrs2) == 1, "Partial <unclear> resolution (2 -> 1) was falsely blocked!"

        # 2. Sacred protected pages skipped + Unicode/short proper noun + rn<->m confusion + dateline 1-2 digit diff caught!
        p_sacred = PageIR(
            page_number=1,
            blocks=[
                BlockIR(
                    block_id="p0001-b0001",
                    page_number=1,
                    reading_order=1,
                    type="body",
                    bbox=[100, 100, 800, 200],
                    tagged_text="<unclear>Sacred</unclear>",
                    plain_text="Sacred",
                )
            ],
        )
        p_hot = PageIR(
            page_number=2,
            blocks=[
                BlockIR(
                    block_id="p0002-b0001",
                    page_number=2,
                    reading_order=1,
                    type="dateline",
                    bbox=[400, 100, 880, 140],
                    tagged_text="Rájput, May 4, 1819.",
                    plain_text="Rájput, May 4, 1819.",
                ),
                BlockIR(
                    block_id="p0002-b0002",
                    page_number=2,
                    reading_order=2,
                    type="body",
                    bbox=[100, 160, 880, 300],
                    tagged_text="He met Pomfret yesterday.",
                    plain_text="He met Pomfret yesterday.",
                ),
            ],
        )
        hs = collect_epistolary_hotspots(
            [p_sacred, p_hot],
            {1: "Sacred", 2: "Rājput, May 14, 1819.\nHe met Pornfret yesterday."},
            protected_pages={1},
        )
        flagged_ids = {t["block"].block_id for t in hs["crop_targets"]}
        assert "p0001-b0001" not in flagged_ids, "Sacred human-proofed page 1 was not skipped!"
        assert "p0002-b0001" in flagged_ids, "Dateline Unicode/short-digit diff on p0002-b0001 was missed!"
        assert "p0002-b0002" in flagged_ids, "Length-changing rn<->m proper-noun confusion (Pomfret vs Pornfret) was missed!"


class TestStageB4ResidualGeneralizableFixes:
    def test_cross_page_postscript_coalescing_and_ordinal_starts_lowercase_guard(self) -> None:
        from lanterns.core.models import BlockIR
        from lanterns.extraction.line_wraps import starts_lowercase
        from lanterns.renderers.html_utils import coalesce_continued_blocks

        # Ordinal numbers ("28th", "2d.", "1st") must NOT be misclassified as starting with a lowercase word!
        assert starts_lowercase("28th A clear weather storm.") is False
        assert starts_lowercase("2d. To pay distinction.") is False
        assert starts_lowercase("“to think calmly.”") is True

        # Cross-page continued postscripts coalesce cleanly with inline folio marker
        ps1 = BlockIR(
            block_id="p0010-b0005",
            page_number=10,
            reading_order=5,
            printed_folio="10",
            type="postscript",
            continues_to_next=True,
            bbox=[100, 820, 900, 920],
            tagged_text="<i>P.S.</i>—Please dispatch the",
            plain_text="P.S.—Please dispatch the",
        )
        ps2 = BlockIR(
            block_id="p0011-b0001",
            page_number=11,
            reading_order=1,
            printed_folio="11",
            type="postscript",
            continues_from_prev=True,
            bbox=[100, 120, 900, 220],
            tagged_text="enclosed packet immediately.",
            plain_text="enclosed packet immediately.",
        )
        merged, _ = coalesce_continued_blocks([ps1, ps2], {})
        assert len(merged) == 1
        assert merged[0].type == "postscript"
        assert "[[FOLIO:11:11]] enclosed packet immediately." in merged[0].tagged_text

    def test_roman_numeral_vs_personal_initial_and_dash_clause_runin_salutation_healing(self) -> None:
        from collections import Counter

        from lanterns.core.models import BlockIR
        from lanterns.epistolary.compiler import _heal_torn_runin_salutations
        from lanterns.epistolary.metadata import extract_epistolary_metadata
        from lanterns.extraction.normalize import repair_pages_for_compile

        # 1. "M. de Voltaire to M. Thieriot" and "C. G. Leland to R. W. Griswold" keep full sender & no bogus Roman number
        hdr_fr = BlockIR(
            block_id="p1-b1",
            page_number=1,
            reading_order=1,
            type="letter_header",
            bbox=[100, 100, 900, 150],
            tagged_text="M. de Voltaire to M. Thieriot.",
            plain_text="M. de Voltaire to M. Thieriot.",
        )
        meta_fr = extract_epistolary_metadata([hdr_fr])
        assert meta_fr.letter_number_label is None
        assert meta_fr.sender_display == "M. de Voltaire"
        assert meta_fr.recipient_display == "M. Thieriot"

        hdr_init = BlockIR(
            block_id="p1-b2",
            page_number=1,
            reading_order=2,
            type="letter_header",
            bbox=[100, 100, 900, 150],
            tagged_text="C. G. Leland to R. W. Griswold.",
            plain_text="C. G. Leland to R. W. Griswold.",
        )
        meta_init = extract_epistolary_metadata([hdr_init])
        assert meta_init.letter_number_label is None
        assert meta_init.sender_display == "C. G. Leland"

        # True Roman numeral prefix ("V. To Gustave Flaubert", "XII. M. de Voltaire to M. Thieriot") still extracts!
        hdr_rom = BlockIR(
            block_id="p1-b3",
            page_number=1,
            reading_order=3,
            type="letter_header",
            bbox=[100, 100, 900, 150],
            tagged_text="XII. M. de Voltaire to M. Thieriot.",
            plain_text="XII. M. de Voltaire to M. Thieriot.",
        )
        meta_rom = extract_epistolary_metadata([hdr_rom])
        assert meta_rom.letter_number_label == "XII"
        assert meta_rom.sender_display == "M. de Voltaire"

        # 2. Dash-clause torn run-in salutation ending in comma heals into body + continues_to_next,
        #    AND standalone 1-sentence note tagged salutation before valediction reclassifies to body!
        sal_dash = BlockIR(
            block_id="p2-b1",
            page_number=2,
            reading_order=1,
            type="salutation",
            bbox=[100, 800, 900, 900],
            tagged_text="My dear Friend,—I will endeavour, as you advise,",
            plain_text="My dear Friend,—I will endeavour, as you advise,",
        )
        body_cont = BlockIR(
            block_id="p3-b1",
            page_number=3,
            reading_order=1,
            type="body",
            bbox=[100, 100, 900, 200],
            tagged_text="to think no more of the matter.",
            plain_text="to think no more of the matter.",
        )
        healed = _heal_torn_runin_salutations([sal_dash, body_cont], Counter(), Counter())
        assert healed[0].type == "body" and healed[0].continues_to_next is True
        assert healed[1].continues_from_prev is True

        # Complete 1-sentence note tagged salutation before valediction + signature becomes body
        from tests.conftest import make_block, make_page

        p_note = make_page(
            89,
            [
                make_block("p0089-b0007", 89, "letter_header", "The Same to the Same."),
                make_block("p0089-b0008", 89, "dateline", "Sept. 21, 1708."),
                make_block(
                    "p0089-b0009",
                    89,
                    "salutation",
                    " Madam, —Your pretty letter, with so much good-nature and kindness, came safe to hand.",
                ),
                make_block("p0089-b0010", 89, "valediction", "Ever yours,"),
                make_block("p0089-b0012", 89, "signature", "Rich. Steele."),
            ],
        )
        repaired_note = repair_pages_for_compile([p_note])[0]
        assert repaired_note.blocks[2].type == "body"

    def test_phantom_unit_coalescing_handles_illustrated_headnotes_cross_section_headers_and_address_covers(
        self,
    ) -> None:
        from lanterns.extraction.structure_pass import coalesce_phantom_plan_units
        from tests.conftest import make_block

        blks = [
            make_block("b1", 1, "editorial", "End of Chapter I."),
            make_block("b2", 2, "letter_header", "XXIV."),
            make_block("b3", 2, "letter_header", "LETTER ON EDUCATION"),
            make_block("b4", 2, "body", "Opening prose of letter 24."),
            make_block("b5", 3, "letter_header", "IV\nTo the Lieutenant"),
            make_block("b6", 3, "illustration", "Portrait"),
            make_block("b7", 3, "caption", "Portrait Caption"),
            make_block("b8", 4, "body", "Opening prose of letter IV."),
            make_block("b9", 5, "facsimile_plate", "[Envelope facsimile]"),
            make_block("b10", 5, "address_block", "Mr. John Allan\nRichmond\nVa."),
            make_block("b11", 6, "facsimile_plate", "[Next plate]"),
        ]
        plan = {
            "schema_version": "1.0.0",
            "book_id": "b4-phantom",
            "sections": [
                {
                    "section_id": "sec-01",
                    "kind": "chapter",
                    "title_plain": "Ch 1",
                    "start_block_id": "b1",
                    "end_block_id": "b2",
                    "units": [
                        {"unit_id": "u1", "kind": "narrative", "start_block_id": "b1", "end_block_id": "b1", "block_ids": ["b1"], "children": []},
                        {"unit_id": "u2", "kind": "letter", "start_block_id": "b2", "end_block_id": "b2", "block_ids": ["b2"], "label": "XXIV.", "children": []},
                    ],
                },
                {
                    "section_id": "sec-02",
                    "kind": "epistolary_part",
                    "title_plain": "Ch 2",
                    "start_block_id": "b3",
                    "end_block_id": "b11",
                    "units": [
                        {"unit_id": "u3", "kind": "letter", "start_block_id": "b3", "end_block_id": "b4", "block_ids": ["b3", "b4"], "children": []},
                        {"unit_id": "u4", "kind": "letter", "start_block_id": "b5", "end_block_id": "b7", "block_ids": ["b5", "b6", "b7"], "label": "IV", "children": []},
                        {"unit_id": "u5", "kind": "letter", "start_block_id": "b8", "end_block_id": "b8", "block_ids": ["b8"], "children": []},
                        {"unit_id": "u6", "kind": "apparatus", "start_block_id": "b9", "end_block_id": "b9", "block_ids": ["b9"], "children": []},
                        {"unit_id": "u7", "kind": "letter", "start_block_id": "b10", "end_block_id": "b10", "block_ids": ["b10"], "children": []},
                        {"unit_id": "u8", "kind": "apparatus", "start_block_id": "b11", "end_block_id": "b11", "block_ids": ["b11"], "children": []},
                    ],
                },
            ],
        }
        cleaned = coalesce_phantom_plan_units(plan, blks)
        assert cleaned["sections"][0]["end_block_id"] == "b1"
        sec2_units = cleaned["sections"][1]["units"]
        # b2 moved across section seam into b3..b4!
        assert sec2_units[0]["block_ids"] == ["b2", "b3", "b4"]
        assert sec2_units[0]["label"] == "XXIV."
        # Illustrated headnote b5..b7 merged forward into b8!
        assert sec2_units[1]["block_ids"] == ["b5", "b6", "b7", "b8"]
        # Standalone postal cover b10 between apparatus plates reclassified to document (zero bodyless letters)!
        assert sec2_units[3]["kind"] == "document" and sec2_units[3]["block_ids"] == ["b10"]

    def test_consecutive_two_page_folio_outliers_rejected_by_monotonic_solver(self) -> None:
        from lanterns.extraction.normalize import solve_monotonic_folios
        from tests.conftest import make_block, make_page

        # A. Consecutive grounded printer-errata folios (422, 423) stay preserved on their own pages per diplomatic law,
        #    AND are detected as outliers so unnumbered page 14 still interpolates cleanly as "24"!
        pages_grounded = [
            make_page(10, [make_block("p0010-b1", 10, "folio", "20"), make_block("p0010-b2", 10, "body", "A")], printed_folio="20"),
            make_page(11, [make_block("p0011-b1", 11, "folio", "21"), make_block("p0011-b2", 11, "body", "B")], printed_folio="21"),
            make_page(12, [make_block("p0012-b1", 12, "folio", "422"), make_block("p0012-b2", 12, "body", "C")], printed_folio="422"),
            make_page(13, [make_block("p0013-b1", 13, "folio", "423"), make_block("p0013-b2", 13, "body", "D")], printed_folio="423"),
            make_page(14, [make_block("p0014-b1", 14, "body", "E")]).model_copy(update={"printed_folio": None}),
            make_page(15, [make_block("p0015-b1", 15, "folio", "25"), make_block("p0015-b2", 15, "body", "F")], printed_folio="25"),
        ]
        solved_g = solve_monotonic_folios(pages_grounded)
        assert [p.printed_folio for p in solved_g] == ["20", "21", "422", "423", "24", "25"]

        # B. Consecutive ungrounded folio hallucinations (no `folio` block on p12, p13) are cleared and interpolated!
        pages_ungrounded = [
            make_page(10, [make_block("p0010-b1", 10, "folio", "20"), make_block("p0010-b2", 10, "body", "A")], printed_folio="20"),
            make_page(11, [make_block("p0011-b1", 11, "folio", "21"), make_block("p0011-b2", 11, "body", "B")], printed_folio="21"),
            make_page(12, [make_block("p0012-b1", 12, "body", "C")], printed_folio="422"),
            make_page(13, [make_block("p0013-b1", 13, "body", "D")], printed_folio="423"),
            make_page(14, [make_block("p0014-b1", 14, "folio", "24"), make_block("p0014-b2", 14, "body", "E")], printed_folio="24"),
            make_page(15, [make_block("p0015-b1", 15, "folio", "25"), make_block("p0015-b2", 15, "body", "F")], printed_folio="25"),
        ]
        solved_u = solve_monotonic_folios(pages_ungrounded)
        assert [p.printed_folio for p in solved_u] == ["20", "21", "22", "23", "24", "25"]

    def test_dual_stream_footnote_spill_reconciles_same_page_and_multi_page_unruled_apparatus(self) -> None:
        from lanterns.epistolary.compiler import _stitch_footnotes
        from lanterns.extraction.normalize import repair_pages_for_compile
        from tests.conftest import make_block, make_page

        p1 = make_page(
            72,
            [
                make_block(
                    "p0072-b1",
                    72,
                    "editorial",
                    "Boot wrote in a letter<fnref>*</fnref> to Estlin: “To me he stood alone in, I had almost said,",
                    bbox=[50, 88, 970, 134],
                    continues_from_prev=True,
                    continues_to_next=True,
                ),
                make_block(
                    "p0072-b2",
                    72,
                    "footnote",
                    "* The letter is worth reproduction in its entirety:—",
                    bbox=[50, 160, 970, 200],
                    note_label="*",
                ),
                make_block(
                    "p0072-b3",
                    72,
                    "dateline",
                    "24, Gower Street,\n27th November 1833.",
                    bbox=[545, 205, 969, 243],
                    line_breaks_preserved=True,
                ),
                make_block(
                    "p0072-b4",
                    72,
                    "body",
                    "My dear Sir,—I have often talked with him on religious subjects,",
                    bbox=[52, 248, 971, 922],
                    continues_to_next=True,
                ),
            ],
            printed_folio="lxiv",
        )
        p2 = make_page(
            73,
            [
                make_block(
                    "p0073-b1",
                    73,
                    "body",
                    "perfect humanity. No one ever came before my judgment clothed in such wisdom, grace",
                    bbox=[48, 86, 973, 134],
                    continues_from_prev=True,
                    continues_to_next=False,  # Missing terminal punctuation mid-sentence!
                ),
                make_block(
                    "p0073-b2",
                    73,
                    "body",
                    "and have seen him among sceptics.",
                    bbox=[48, 160, 973, 735],
                    continues_from_prev=False,
                    continues_to_next=False,
                ),
                make_block(
                    "p0073-b3",
                    73,
                    "body",
                    "A lady whom he loved sat by me, and said",
                    bbox=[48, 745, 973, 935],
                    continues_from_prev=False,
                    continues_to_next=True,
                ),
            ],
            printed_folio="lxv",
        )
        p3 = make_page(
            74,
            [
                make_block(
                    "p0074-b1",
                    74,
                    "body",
                    "and humanity.”",
                    bbox=[48, 86, 973, 134],
                    continues_from_prev=True,
                    continues_to_next=False,
                ),
                make_block(
                    "p0074-b2",
                    74,
                    "body",
                    "in an under tone to me: ‘Peace to his memory.’",
                    bbox=[48, 168, 973, 575],
                    continues_from_prev=True,
                    continues_to_next=False,
                ),
                make_block(
                    "p0074-b3",
                    74,
                    "signature",
                    "T. BOOT.",
                    bbox=[788, 919, 932, 936],
                ),
            ],
            printed_folio="lxvi",
        )
        repaired = repair_pages_for_compile([p1, p2, p3])
        assert [b.type for b in repaired[0].blocks] == ["editorial", "footnote", "footnote", "footnote"]
        assert [b.type for b in repaired[1].blocks] == ["body", "footnote", "footnote"]
        assert repaired[1].blocks[0].continues_to_next is True
        assert repaired[1].blocks[1].continues_from_prev is True
        assert [b.type for b in repaired[2].blocks] == ["body", "footnote", "footnote"]

        stitched = _stitch_footnotes(repaired)
        assert len(stitched) == 1
        fn = next(iter(stitched.values()))
        assert fn.label == "*"
        assert "religious subjects, and have seen him among sceptics." in fn.plain_text
        assert "and said in an under tone to me:" in fn.plain_text
        assert fn.plain_text.endswith("T. BOOT.")

        # Sacred human page protection: protected_pages={72, 73} leaves pages untouched
        prot_repaired = repair_pages_for_compile([p1, p2, p3], protected_pages={72, 73})
        assert prot_repaired[0].blocks[2].type == "dateline"
        assert prot_repaired[1].blocks[1].type == "body"


def test_inspect_and_render_page_recovers_truncated_cached_png(tmp_path: Path) -> None:
    """Interrupted PNG writes leave valid headers with truncated bodies; preflight must re-render cleanly."""
    pdf_path = tmp_path / "sample.pdf"
    doc = fitz.open()
    page = doc.new_page(width=300, height=450)
    page.insert_text((36, 72), "Glimpses of Bengal, 1885 to 1895.", fontsize=14)
    doc.save(pdf_path)
    doc.close()

    out_png = tmp_path / "renders" / "page_0001.png"
    pf1 = inspect_and_render_page(pdf_path, 1, out_png, dpi=150)
    full_bytes = out_png.read_bytes()
    assert len(full_bytes) > 100

    # Truncate the PNG body while keeping the IHDR header intact (dimensions still readable by Image.open)
    out_png.write_bytes(full_bytes[: max(64, len(full_bytes) // 2)])

    pf2 = inspect_and_render_page(pdf_path, 1, out_png, dpi=150, reuse_existing=True)
    assert pf2.source_page_sha256 == pf1.source_page_sha256
    assert pf2.render_px == pf1.render_px
    with Image.open(out_png) as img:
        img.load()
        assert img.size == pf1.render_px


def test_normalize_half_bracketed_folios_strips_ornaments_and_preserves_block_ink() -> None:
    """Half-bracketed/ornamental folios (`vi]`, `2 ]`, `[ 5`, `[ 121`) canonicalize in printed_folio while preserving block ink."""
    from lanterns.extraction.normalize import normalize_wire_to_page_ir, solve_monotonic_folios

    p7 = normalize_wire_to_page_ir(
        {
            "printed_folio": "vi]",
            "page_orientation": "upright",
            "warning_codes": [],
            "blocks": [
                {"type": "toc_entry", "bbox": [100, 100, 800, 140], "text": "17. <i>The Patriarch becomes a King</i>"},
                {"type": "folio", "bbox": [90, 900, 140, 930], "text": "vi]"},
            ],
        },
        page_number=7,
    )
    assert p7.printed_folio == "vi"
    assert p7.blocks[1].plain_text == "vi]"

    p15 = normalize_wire_to_page_ir(
        {
            "printed_folio": None,
            "page_orientation": "upright",
            "warning_codes": [],
            "blocks": [
                {"type": "body", "bbox": [100, 100, 900, 400], "text": "Our earth is very, very old."},
                {"type": "folio", "bbox": [90, 900, 150, 930], "text": "2 ]"},
            ],
        },
        page_number=15,
    )
    assert p15.printed_folio == "2"
    assert p15.blocks[1].plain_text == "2 ]"

    # Existing legacy PageIRs with bracketed printed_folio also normalize cleanly during solve_monotonic_folios
    dirty = p15.model_copy(update={"printed_folio": "[ 5"})
    solved = solve_monotonic_folios([dirty])
    assert solved[0].printed_folio == "5"


def test_coalesce_hoists_trailing_arabic_folio_letter_from_frontmatter_into_epistolary_part() -> None:
    """Pass 2A off-by-one frontmatter boundary trapping an Arabic-folio Letter 1 must hoist into epistolary_part."""
    from lanterns.core.models import BlockIR
    from lanterns.extraction.structure_pass import coalesce_phantom_plan_units

    def _blk(bid: str, pnum: int, folio: str | None, btype: str, text: str) -> BlockIR:
        return BlockIR(
            block_id=bid,
            page_number=pnum,
            reading_order=0,
            printed_folio=folio,
            type=btype,
            bbox=[100, 100, 900, 200],
            tagged_text=text,
            plain_text=text,
            spans=[],
        )

    b_intro = _blk("p0009-b0001", 9, "v", "body", "The letters translated in this book.")
    b_l1_d = _blk("p0013-b0002", 13, "1", "dateline", "Bandora, October 1885.")
    b_l1_b = _blk("p0013-b0003", 13, "1", "body", "The unsheltered sea heaves and heaves.")
    b_l2_d = _blk("p0014-b0004", 14, "2", "dateline", "July 1887.")
    b_l2_b = _blk("p0014-b0005", 14, "2", "body", "It has ceased to be possible.")
    blks = [b_intro, b_l1_d, b_l1_b, b_l2_d, b_l2_b]

    plan = {
        "sections": [
            {
                "section_id": "sec-01",
                "kind": "frontmatter",
                "title_plain": "Introduction",
                "start_block_id": "p0009-b0001",
                "end_block_id": "p0013-b0003",
                "units": [
                    {
                        "unit_id": "unit-0001",
                        "kind": "document",
                        "start_block_id": "p0009-b0001",
                        "end_block_id": "p0009-b0001",
                        "block_ids": ["p0009-b0001"],
                        "boundary_confidence": "high",
                    },
                    {
                        "unit_id": "unit-0002",
                        "kind": "letter",
                        "start_block_id": "p0013-b0002",
                        "end_block_id": "p0013-b0003",
                        "block_ids": ["p0013-b0002", "p0013-b0003"],
                        "boundary_confidence": "high",
                    },
                ],
            },
            {
                "section_id": "sec-02",
                "kind": "epistolary_part",
                "title_plain": "Letters",
                "start_block_id": "p0014-b0004",
                "end_block_id": "p0014-b0005",
                "units": [
                    {
                        "unit_id": "unit-0003",
                        "kind": "letter",
                        "start_block_id": "p0014-b0004",
                        "end_block_id": "p0014-b0005",
                        "block_ids": ["p0014-b0004", "p0014-b0005"],
                        "boundary_confidence": "high",
                    },
                ],
            },
        ]
    }
    out = coalesce_phantom_plan_units(plan, blks)
    assert [u["unit_id"] for u in out["sections"][0]["units"]] == ["unit-0001"]
    assert out["sections"][0]["end_block_id"] == "p0009-b0001"
    assert [u["unit_id"] for u in out["sections"][1]["units"]] == ["unit-0002", "unit-0003"]
    assert out["sections"][1]["start_block_id"] == "p0013-b0002"







