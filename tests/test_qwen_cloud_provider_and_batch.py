"""Unit tests for QwenCloud provider routing, Qwen4/3.8 contracts, pricing, and geography-gated Batch API."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image

from lanterns.core.config import BookConfig, load_profiles
from lanterns.core.cost import CostLedger
from lanterns.core.paths import RepoPaths
from lanterns.core.pricing import estimate_cost_usd, load_pricing
from lanterns.extraction.batch_runner import execute_batch_candidate_pages, supports_batch_extraction
from lanterns.extraction.pdf_ingest import PagePreflight
from lanterns.extraction.pipeline import _build_page_provider_request, run_extraction
from lanterns.providers.base import (
    BatchItemRequest,
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    ProviderSuccess,
)
from lanterns.providers.openai_compat import (
    QWEN_CLOUD_REGIONS,
    OpenAICompatProvider,
    is_qwen4_model,
    is_qwen38_omni_model,
    qwen_cloud_supports_batch,
)
from lanterns.providers.router import FallbackRouter, build_provider


def _make_sample_png(path: Path, size: tuple[int, int] = (48, 64), color: int = 235) -> Path:
    img = Image.new("L", size, color)
    img.save(path)
    return path


def _valid_page_wire_json(folio: str = "1") -> str:
    return json.dumps(
        {
            "printed_folio": folio,
            "warning_codes": [],
            "blocks": [
                {
                    "type": "body",
                    "text": "My dear friend, I received your letter yesterday.",
                    "bbox": [100, 120, 880, 190],
                }
            ],
        }
    )


class TestQwenCloudRoutingAndPayloadContracts:
    def test_six_region_routing_aliases_and_priority(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for key in ("QWEN_CLOUD_REGION", "DASHSCOPE_REGION", "QWEN_CLOUD_BASE_URL", "DASHSCOPE_BASE_URL"):
            monkeypatch.delenv(key, raising=False)

        default_p = OpenAICompatProvider(provider_name="qwen_cloud", model="qwen4-max", api_key="sk-secret")
        assert default_p.region == "ap-southeast-1"
        assert (
            default_p.endpoint_url
            == "https://ap-southeast-1.maas.qwencloudapi.com/compatible-mode/v1/chat/completions"
        )
        assert default_p.base_url == "https://ap-southeast-1.maas.qwencloudapi.com/compatible-mode/v1"

        assert set(QWEN_CLOUD_REGIONS) == {
            "ap-southeast-1",
            "cn-beijing",
            "eu-central-1",
            "cn-hongkong",
            "ap-northeast-1",
            "us-east-1",
        }
        for reg, base in QWEN_CLOUD_REGIONS.items():
            prov = OpenAICompatProvider(provider_name="qwen_cloud", model="qwen4-max", api_key="k", region=reg)
            assert prov.region == reg
            assert prov.base_url == base
            assert prov.endpoint_url == f"{base}/chat/completions"

        # Friendly alias mapping
        assert OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k", region="beijing").region == "cn-beijing"
        assert OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k", region="Frankfurt").region == "eu-central-1"

        # Env var precedence: QWEN_CLOUD_REGION > DASHSCOPE_REGION; BASE_URL overrides region
        monkeypatch.setenv("DASHSCOPE_REGION", "us-east-1")
        assert OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k").region == "us-east-1"

        monkeypatch.setenv("QWEN_CLOUD_REGION", "ap-northeast-1")
        assert OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k").region == "ap-northeast-1"

        monkeypatch.setenv("QWEN_CLOUD_BASE_URL", "https://cn-beijing.maas.qwencloudapi.com/compatible-mode/v1/")
        beijing_via_url = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k")
        assert beijing_via_url.region == "cn-beijing"
        assert (
            beijing_via_url.endpoint_url
            == "https://cn-beijing.maas.qwencloudapi.com/compatible-mode/v1/chat/completions"
        )

        # Explicit constructor endpoint_url overrides env
        explicit = OpenAICompatProvider(
            "qwen_cloud",
            "qwen4-max",
            api_key="k",
            endpoint_url="https://cn-hongkong.maas.qwencloudapi.com/compatible-mode/v1/chat/completions",
        )
        assert explicit.region == "cn-hongkong"

        # Unknown region fails fast
        with pytest.raises(ValueError, match="Unknown QwenCloud region"):
            OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k", region="mars-1")

        # build_provider forwards region
        monkeypatch.delenv("QWEN_CLOUD_BASE_URL", raising=False)
        built = build_provider("qwen_cloud/qwen4-max", api_key="k", region="cn-beijing")
        assert built.region == "cn-beijing"

    def test_qwen4_and_qwen38_multimodal_thinking_caching_and_batch_payloads(self, tmp_path: Path) -> None:
        img = _make_sample_png(tmp_path / "page.png")

        # Qwen 4 non-thinking production contract (enable_thinking=False must omit reasoning_effort & thinking_budget)
        q4_nt_req = ProviderRequest(
            prompt="Static archival instructions " * 40,
            schema_name="page_extract_wire",
            image_paths=[str(img)],
            dynamic_suffix="Page 1 of 10.",
            settings={
                "enable_thinking": False,
                "thinking_level": "low",
                "vl_high_resolution_images": True,
                "enable_context_cache": True,
                "max_output_tokens": 16384,
            },
        )
        q4 = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="test-key", region="ap-southeast-1")
        body_nt = q4._build_payload(q4_nt_req, response_mode="json_schema")
        assert body_nt["enable_thinking"] is False
        assert "reasoning_effort" not in body_nt
        assert "thinking_budget" not in body_nt
        assert body_nt["vl_high_resolution_images"] is True
        assert body_nt["max_completion_tokens"] == 16384
        assert "max_tokens" not in body_nt
        assert body_nt["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}
        assert body_nt["messages"][0]["content"][1]["image_url"]["detail"] == "high"
        assert body_nt["response_format"]["type"] == "json_schema"

        # Qwen 4 with reasoning + 1h TTL + explicit max_pixels
        q4_think_req = ProviderRequest(
            prompt="Static instructions",
            schema_name="page_extract_wire",
            image_paths=[str(img)],
            settings={
                "thinking_level": "high",
                "context_cache_ttl": "1h",
                "max_pixels": 12_000_000,
                "enable_context_cache": True,
            },
        )
        body_think = q4._build_payload(q4_think_req, response_mode="json_schema")
        assert body_think["reasoning_effort"] == "high"
        assert "thinking_budget" not in body_think
        assert body_think["vl_high_resolution_images"] is True
        assert body_think["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
        assert body_think["messages"][0]["content"][1]["max_pixels"] == 12_000_000

        # Qwen 3.8 also gets explicit ephemeral cache_control (no TTL field on 3.8!) + vl_high_resolution_images
        q38 = OpenAICompatProvider("qwen_cloud", "qwen3.8-max", api_key="test-key", region="ap-southeast-1")
        body_q38 = q38._build_payload(
            ProviderRequest(
                prompt="Static instructions",
                schema_name="page_extract_wire",
                image_paths=[str(img)],
                settings={"enable_context_cache": True, "context_cache_ttl": "1h"},
            ),
            response_mode="json_schema",
        )
        assert body_q38["vl_high_resolution_images"] is True
        assert body_q38["enable_thinking"] is False
        assert body_q38["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}

        # Batch line MUST omit cache_control (Batch & Cache do not stack) and put enable_thinking at top-level of body
        batch_line = q4.build_batch_jsonl_line(BatchItemRequest(key="page-0001", request=q4_nt_req))
        assert batch_line["custom_id"] == "page-0001"
        assert batch_line["method"] == "POST"
        assert batch_line["url"] == "/v1/chat/completions"
        assert "cache_control" not in batch_line["body"]["messages"][0]["content"][0]
        assert batch_line["body"]["enable_thinking"] is False
        assert is_qwen4_model("qwen4-max") is True

    def test_qwen38_omni_flash_wiring_thinking_json_object_implicit_cache_pricing_and_profile(
        self, tmp_path: Path
    ) -> None:
        img = _make_sample_png(tmp_path / "omni_page.png")
        assert is_qwen38_omni_model("qwen3.8-omni-flash") is True
        assert is_qwen38_omni_model("qwen3.8-flash") is False
        assert is_qwen38_omni_model("qwen4-max") is False

        omni = OpenAICompatProvider("qwen_cloud", "qwen3.8-omni-flash", api_key="test-key", region="ap-southeast-1")
        # Non-thinking mode: enable_thinking=False, no reasoning_effort/thinking_budget, no explicit cache_control
        nt_req = ProviderRequest(
            prompt="Static archival instructions",
            schema_name="page_extract_wire",
            image_paths=[str(img)],
            settings={
                "enable_thinking": False,
                "vl_high_resolution_images": True,
                "enable_context_cache": True,
            },
        )
        nt_body = omni._build_payload(nt_req, response_mode="json_object")
        assert nt_body["enable_thinking"] is False
        assert "reasoning_effort" not in nt_body
        assert "thinking_budget" not in nt_body
        assert nt_body["vl_high_resolution_images"] is True
        assert nt_body["max_completion_tokens"] == 16384
        assert "cache_control" not in nt_body["messages"][0]["content"][0]

        # Thinking mode effort mapping: low -> low, medium -> medium, high -> xhigh
        for lvl, expected_eff in (("low", "low"), ("medium", "medium"), ("high", "xhigh")):
            t_req = ProviderRequest(
                prompt="P",
                schema_name="page_extract_wire",
                image_paths=[str(img)],
                settings={"thinking_level": lvl},
            )
            t_body = omni._build_payload(t_req, response_mode="json_object")
            assert t_body["reasoning_effort"] == expected_eff
            assert "thinking_budget" not in t_body

        # generate() starts directly at json_object (skipping json_schema 400 roundtrip)
        modes_seen: list[str] = []

        class _OmniClient:
            def post(self, _url: str, *, json: dict[str, Any], **_kw: Any) -> httpx.Response:
                modes_seen.append(json.get("response_format", {}).get("type", "plain"))
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "stop", "message": {"content": _valid_page_wire_json("5")}}],
                        "usage": {
                            "prompt_tokens": 1000,
                            "completion_tokens": 200,
                            "prompt_tokens_details": {"cached_tokens": 400},
                        },
                    },
                )

        omni._http_client = _OmniClient()  # type: ignore[assignment]
        res = omni.generate(nt_req)
        assert isinstance(res, ProviderSuccess)
        assert modes_seen == ["json_object"]

        # Batch unsupported across all regions for qwen3.8-omni-flash
        for reg in QWEN_CLOUD_REGIONS:
            assert qwen_cloud_supports_batch(reg, "qwen3.8-omni-flash")[0] is False

        # Pricing: SG ($0.15/$0.47/$0.016) vs Beijing/EU/HK/Tokyo/US ($0.113/$0.382/$0.014)
        sg_cost = estimate_cost_usd(
            "qwen_cloud", "qwen3.8-omni-flash", 1_000_000, 1_000_000, region="ap-southeast-1"
        )
        assert sg_cost == pytest.approx(0.62, abs=1e-6)
        for reg in ("cn-beijing", "eu-central-1", "cn-hongkong", "ap-northeast-1", "us-east-1"):
            reg_cost = estimate_cost_usd("qwen_cloud", "qwen3.8-omni-flash", 1_000_000, 1_000_000, region=reg)
            assert reg_cost == pytest.approx(0.495, abs=1e-6)

        # Profile wired cleanly
        profiles = load_profiles()
        assert "qwen38_omni_flash" in profiles
        op = profiles["qwen38_omni_flash"]
        assert op["primary"] == "qwen_cloud/qwen3.8-omni-flash"
        assert op["enable_thinking"] is False
        assert op["vl_high_resolution_images"] is True


class TestQwenCloudErrorsRetriesAndUsage:
    def test_error_classification_no_useless_400_fallback_on_safety_or_quota(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("time.sleep", lambda _s: None)
        img = _make_sample_png(tmp_path / "p1.png")
        req = ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img)])

        for code, msg, expected_kind in [
            ("DataInspectionFailed", "Input data may contain inappropriate content.", ProviderErrorKind.SAFETY),
            ("Contain.Forbidden.Label.Error", "Forbidden content", ProviderErrorKind.SAFETY),
            ("Arrearage", "Access denied, please check account balance", ProviderErrorKind.AUTH),
            ("context_length_exceeded", "This model's maximum context length is 262144 tokens", ProviderErrorKind.MAX_TOKENS),
        ]:
            calls = 0

            class _FakeClient:
                def post(self, *_a: Any, **_kw: Any) -> httpx.Response:
                    nonlocal calls
                    calls += 1
                    return httpx.Response(400, json={"error": {"code": code, "message": msg}})

            prov = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="secret-qwen-key", http_client=_FakeClient())  # type: ignore[arg-type]
            res = prov.generate(req)
            assert calls == 1, f"Expected fail-fast in 1 call for {code}, got {calls}"
            assert isinstance(res, ProviderError)
            assert res.kind == expected_kind

        # Schema-related HTTP 400 SHOULD step down json_schema -> json_object
        modes_seen: list[str] = []

        class _SchemaFallbackClient:
            def post(self, _url: str, *, json: dict[str, Any], **_kw: Any) -> httpx.Response:
                rf = json.get("response_format", {}).get("type", "plain")
                modes_seen.append(rf)
                if rf == "json_schema":
                    return httpx.Response(
                        400,
                        json={"error": {"code": "InvalidParameter", "message": "Invalid response_format json_schema"}},
                    )
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "stop", "message": {"content": _valid_page_wire_json("2")}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                    },
                )

        prov_sf = OpenAICompatProvider(
            "qwen_cloud", "qwen4-max", api_key="secret-qwen-key", http_client=_SchemaFallbackClient()  # type: ignore[arg-type]
        )
        ok_res = prov_sf.generate(req)
        assert modes_seen == ["json_schema", "json_object"]
        assert isinstance(ok_res, ProviderSuccess)

        # Auth error redacts key and mentions region; 429 respects Retry-After and succeeds
        sleep_calls: list[float] = []
        monkeypatch.setattr("time.sleep", lambda s: sleep_calls.append(float(s)))

        class _AuthClient:
            def post(self, *_a: Any, **_kw: Any) -> httpx.Response:
                return httpx.Response(401, json={"error": {"code": "InvalidApiKey", "message": "Bad key secret-xyz"}})

        auth_res = OpenAICompatProvider(
            "qwen_cloud", "qwen4-max", api_key="secret-xyz", region="eu-central-1", http_client=_AuthClient()  # type: ignore[arg-type]
        ).generate(req)
        assert isinstance(auth_res, ProviderError)
        assert auth_res.kind == ProviderErrorKind.AUTH
        assert "secret-xyz" not in auth_res.message
        assert "eu-central-1" in auth_res.message

        attempts_429 = 0

        class _RateLimitClient:
            def post(self, *_a: Any, **_kw: Any) -> httpx.Response:
                nonlocal attempts_429
                attempts_429 += 1
                if attempts_429 == 1:
                    return httpx.Response(429, headers={"Retry-After": "1.25"}, json={"error": {"code": "Throttling"}})
                return httpx.Response(
                    200,
                    json={
                        "choices": [{"finish_reason": "stop", "message": {"content": _valid_page_wire_json("3")}}],
                        "usage": {"prompt_tokens": 50, "completion_tokens": 15},
                    },
                )

        rl_prov = OpenAICompatProvider(
            "qwen_cloud", "qwen4-max", api_key="k", max_retries=2, http_client=_RateLimitClient()  # type: ignore[arg-type]
        )
        rl_res = rl_prov.generate(req)
        assert isinstance(rl_res, ProviderSuccess)
        assert sleep_calls == [1.25]

        # HTTP 200 with embedded error object classifies cleanly rather than failing as non-JSON
        class _EmbeddedErrClient:
            def post(self, *_a: Any, **_kw: Any) -> httpx.Response:
                return httpx.Response(200, json={"error": {"code": "ModelUnavailable", "message": "Busy"}})

        emb = OpenAICompatProvider(
            "qwen_cloud", "qwen4-max", api_key="k", http_client=_EmbeddedErrClient()  # type: ignore[arg-type]
        ).generate(req)
        assert isinstance(emb, ProviderError)
        assert emb.kind == ProviderErrorKind.PROVIDER_UNAVAILABLE

        # Client pooling reuse and clean .close() shutdown
        pooled_prov = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k")
        c1 = pooled_prov._get_http_client()
        c2 = pooled_prov._get_http_client()
        assert c1 is c2
        assert not c1.is_closed
        pooled_prov.close()
        assert c1.is_closed

    def test_usage_deduplicates_cache_write_handles_1h_and_uses_region_pricing(self, tmp_path: Path) -> None:
        img = _make_sample_png(tmp_path / "p1.png")
        req = ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img)])

        raw_usage = {
            "prompt_tokens": 2_000_000,
            "completion_tokens": 1_200_000,
            "prompt_tokens_details": {
                "cached_tokens": 1_000_000,
                "cache_creation_input_tokens": 500_000,
                "cache_write_tokens": 500_000,  # duplicate synonym — must NOT double-count
                "cache_creation": {
                    "ephemeral_5m_input_tokens": 200_000,
                    "ephemeral_1h_input_tokens": 300_000,
                },
            },
            "completion_tokens_details": {"reasoning_tokens": 200_000},
        }
        payload = {
            "choices": [{"finish_reason": "stop", "message": {"content": _valid_page_wire_json("4")}}],
            "usage": raw_usage,
        }

        class _OkClient:
            def post(self, *_a: Any, **_kw: Any) -> httpx.Response:
                return httpx.Response(200, json=payload)

        sg = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k", region="ap-southeast-1", http_client=_OkClient())  # type: ignore[arg-type]
        res_sg = sg.generate(req)
        assert isinstance(res_sg, ProviderSuccess)
        prov_sg = res_sg.provenance
        assert prov_sg["input_tokens"] == 2_000_000
        assert prov_sg["cached_input_tokens"] == 1_000_000
        assert prov_sg["cache_write_input_tokens"] == 500_000
        assert prov_sg["output_tokens"] == 1_000_000
        assert prov_sg["thoughts_tokens"] == 200_000
        # SG cost: 500k uncached * $1.50 ($0.75) + 1M cached * $0.075 ($0.075)
        # + 200k 5m * $1.875 ($0.375) + 300k 1h * $3.00 ($0.90) + 1.2M total out * $4.50 ($5.40) = $7.50
        assert prov_sg["cost_estimate_usd"] == pytest.approx(7.5, abs=1e-5)

        bj = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k", region="cn-beijing", http_client=_OkClient())  # type: ignore[arg-type]
        res_bj = bj.generate(req)
        assert isinstance(res_bj, ProviderSuccess)
        # Beijing rates are lower ($1.413 / $4.24 / $0.071 / $1.767 / $2.827)
        assert res_bj.provenance["cost_estimate_usd"] < res_sg.provenance["cost_estimate_usd"]


class TestQwenCloudGeographyAwareBatchAPI:
    def test_region_and_model_batch_capability_matrix(self) -> None:
        # Singapore (ap-southeast-1): vision batch ONLY qwen3.8-max & qwen3.7-plus
        assert qwen_cloud_supports_batch("ap-southeast-1", "qwen3.8-max")[0] is True
        assert qwen_cloud_supports_batch("ap-southeast-1", "qwen3.7-plus")[0] is True
        assert qwen_cloud_supports_batch("ap-southeast-1", "qwen4-max")[0] is False
        assert qwen_cloud_supports_batch("ap-southeast-1", "qwen4-35b-a3b")[0] is False
        assert qwen_cloud_supports_batch("ap-southeast-1", "qwen3.8-flash")[0] is False
        assert qwen_cloud_supports_batch("ap-southeast-1", "qwen3.7-plus-2026-05-26")[0] is False
        # Text-only adds qwen-max / qwen-plus / qwen-flash in SG
        assert qwen_cloud_supports_batch("ap-southeast-1", "qwen-max", multimodal=False)[0] is True
        assert qwen_cloud_supports_batch("ap-southeast-1", "qwen-max", multimodal=True)[0] is False

        # Beijing (cn-beijing): vision batch includes qwen4-max, qwen4-35b-a3b, qwen3.8-max, qwen3.8-flash, qwen3.7-plus
        for m in ("qwen4-max", "qwen4-35b-a3b", "qwen3.8-max", "qwen3.8-flash", "qwen3.7-plus"):
            assert qwen_cloud_supports_batch("cn-beijing", m)[0] is True

        # Non-batch regions fail closed
        for reg in ("eu-central-1", "cn-hongkong", "ap-northeast-1", "us-east-1"):
            ok, reason = qwen_cloud_supports_batch(reg, "qwen3.8-max")
            assert ok is False
            assert reg in reason

        sg_q4 = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k", region="ap-southeast-1")
        bj_q4 = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k", region="cn-beijing")
        assert supports_batch_extraction(sg_q4) is False
        assert supports_batch_extraction(bj_q4) is True

        with pytest.raises(ValueError, match="ap-southeast-1"):
            sg_q4.submit_openai_batch(
                [BatchItemRequest(key="page-0001", request=ProviderRequest(prompt="P", schema_name="page_extract_wire"))],
                Path("/tmp/unused.jsonl"),
            )

    def test_batch_upload_create_poll_collect_with_partial_errors_and_line_guard(self, tmp_path: Path) -> None:
        img1 = _make_sample_png(tmp_path / "p1.png")
        img2 = _make_sample_png(tmp_path / "p2.png")
        img3 = _make_sample_png(tmp_path / "p3.png")

        reqs = {
            "page-0001": ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img1)]),
            "page-0002": ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img2)]),
            "page-0003": ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img3)]),
        }

        poll_count = 0
        posted_batches: list[dict[str, Any]] = []
        uploaded_jsonl: list[str] = []

        out_jsonl = "\n".join(
            [
                json.dumps(
                    {
                        "id": "batch_req_1",
                        "custom_id": "page-0001",
                        "response": {
                            "status_code": 200,
                            "body": {
                                "choices": [
                                    {"finish_reason": "stop", "message": {"content": _valid_page_wire_json("1")}}
                                ],
                                "usage": {"prompt_tokens": 1000, "completion_tokens": 500},
                            },
                        },
                        "error": None,
                    }
                )
            ]
        )
        err_jsonl = "\n".join(
            [
                json.dumps(
                    {
                        "id": "batch_req_2",
                        "custom_id": "page-0002",
                        "response": None,
                        "error": {"code": "DataInspectionFailed", "message": "Inappropriate content"},
                    }
                )
            ]
        )

        class _FakeBatchHttp:
            def post(self, url: str, **kwargs: Any) -> httpx.Response:
                if url.endswith("/files"):
                    files = kwargs.get("files") or {}
                    _fname, fobj, _ctype = files["file"]
                    uploaded_jsonl.append(fobj.read().decode("utf-8"))
                    return httpx.Response(200, json={"id": "file-batch-in-1", "status": "uploaded"})
                if url.endswith("/batches"):
                    posted_batches.append(dict(kwargs.get("json") or {}))
                    return httpx.Response(
                        200,
                        json={
                            "id": "batch_bj_1",
                            "status": "validating",
                            "endpoint": "/v1/chat/completions",
                            "input_file_id": "file-batch-in-1",
                        },
                    )
                raise AssertionError(f"Unexpected POST URL: {url}")

            def get(self, url: str, **_kwargs: Any) -> httpx.Response:
                nonlocal poll_count
                if url.endswith("/batches/batch_bj_1"):
                    poll_count += 1
                    if poll_count == 1:
                        return httpx.Response(200, json={"id": "batch_bj_1", "status": "in_progress"})
                    return httpx.Response(
                        200,
                        json={
                            "id": "batch_bj_1",
                            "status": "completed",
                            "output_file_id": "file-out-1",
                            "error_file_id": "file-err-1",
                            "request_counts": {"total": 3, "completed": 1, "failed": 1},
                        },
                    )
                if url.endswith("/files/file-out-1/content"):
                    return httpx.Response(200, text=out_jsonl)
                if url.endswith("/files/file-err-1/content"):
                    return httpx.Response(200, text=err_jsonl)
                raise AssertionError(f"Unexpected GET URL: {url}")

        bj = OpenAICompatProvider(
            "qwen_cloud", "qwen4-max", api_key="bj-key", region="cn-beijing", http_client=_FakeBatchHttp()  # type: ignore[arg-type]
        )
        items = [BatchItemRequest(key=k, request=v) for k, v in reqs.items()]
        batch_id = bj.submit_openai_batch(items, tmp_path / "chunk_1.input.jsonl")
        assert batch_id == "batch_bj_1"
        assert posted_batches[0]["endpoint"] == "/v1/chat/completions"
        assert posted_batches[0]["completion_window"] == "24h"
        assert len(uploaded_jsonl[0].strip().splitlines()) == 3

        assert bj.retrieve_openai_batch(batch_id)["status"] == "in_progress"
        assert bj.retrieve_openai_batch(batch_id)["status"] == "completed"

        results = bj.collect_openai_batch_results(batch_id, reqs)
        assert isinstance(results["page-0001"], ProviderSuccess)
        assert results["page-0001"].provenance["is_batch"] is True
        # Beijing qwen4-max 50% batch discount: (1000*1.413 + 500*4.24) * 0.5 / 1e6 = 0.0017665
        assert results["page-0001"].provenance["cost_estimate_usd"] == pytest.approx(0.0017665, abs=1e-7)
        assert isinstance(results["page-0002"], ProviderError)
        assert results["page-0002"].kind == ProviderErrorKind.SAFETY
        assert isinstance(results["page-0003"], ProviderError)
        assert results["page-0003"].kind == ProviderErrorKind.PROVIDER_UNAVAILABLE

        # Line >6 MiB guard compacts lossless WebP or raises clear size ValueError
        giant_raw_png = tmp_path / "noise_huge.png"
        noise = Image.frombytes("RGB", (2200, 1400), os.urandom(2200 * 1400 * 3))
        noise.save(giant_raw_png)
        huge_req = ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(giant_raw_png)])
        if giant_raw_png.stat().st_size > 4_600_000:
            with pytest.raises(ValueError, match="6 MB"):
                bj.build_batch_jsonl_line(BatchItemRequest(key="page-9999", request=huge_req))

    def test_batch_runner_resume_and_collect_qwen_cloud(self, tmp_path: Path) -> None:
        img = _make_sample_png(tmp_path / "p1.png")
        req = ProviderRequest(prompt="P", schema_name="page_extract_wire", image_paths=[str(img)])
        preflights = {
            1: PagePreflight(
                page_number=1,
                width_pt=600.0,
                height_pt=900.0,
                witness_text="",
                witness_char_count=0,
                global_ink_ratio=0.05,
                max_tile_ink_ratio=0.1,
                is_blank_or_tissue=False,
                uses_jbig2=False,
                is_mrc_derivative=False,
                source_page_sha256="sha-1",
            )
        }
        submit_calls = 0

        poll_calls = 0

        class _RunnerHttp:
            def post(self, url: str, **_kw: Any) -> httpx.Response:
                nonlocal submit_calls
                if url.endswith("/files"):
                    return httpx.Response(200, json={"id": "file-1"})
                if url.endswith("/batches"):
                    submit_calls += 1
                    return httpx.Response(200, json={"id": "batch_resume_1", "status": "validating"})
                raise AssertionError(url)

            def get(self, url: str, **_kw: Any) -> httpx.Response:
                nonlocal poll_calls
                if url.endswith("/batches/batch_resume_1"):
                    poll_calls += 1
                    if poll_calls == 1:
                        return httpx.Response(200, json={"id": "batch_resume_1", "status": "in_progress"})
                    return httpx.Response(
                        200, json={"id": "batch_resume_1", "status": "completed", "output_file_id": "file-out"}
                    )
                if url.endswith("/files/file-out/content"):
                    line = json.dumps(
                        {
                            "custom_id": "page-0001",
                            "response": {
                                "status_code": 200,
                                "body": {
                                    "choices": [
                                        {"finish_reason": "stop", "message": {"content": _valid_page_wire_json("1")}}
                                    ],
                                    "usage": {"prompt_tokens": 100, "completion_tokens": 40},
                                },
                            },
                        }
                    )
                    return httpx.Response(200, text=line)
                raise AssertionError(url)

        prov = OpenAICompatProvider("qwen_cloud", "qwen4-max", api_key="k", region="cn-beijing", http_client=_RunnerHttp())  # type: ignore[arg-type]
        run_root = tmp_path / "run1"
        raw_dir = run_root / "raw_wire"
        pages_dir = run_root / "pages"
        raw_dir.mkdir(parents=True)
        pages_dir.mkdir(parents=True)
        ledger = CostLedger(run_root / "cost_ledger.jsonl", ceiling_usd=1.0)
        page_map: dict[int, Any] = {}
        # First invocation stops at deadline after submitting (persist checkpoint without waiting)
        with pytest.raises(TimeoutError):
            execute_batch_candidate_pages(
                to_extract=[1],
                primary_provider=prov,
                build_request_fn=lambda _p: req,
                router=FallbackRouter(prov),
                ledger=ledger,
                preflights=preflights,
                run_root=run_root,
                raw_wire_dir=raw_dir,
                pages_out_dir=pages_dir,
                page_map=page_map,
                resume=False,
                chunk_size=10,
                poll_interval_s=0.0,
                max_wait_s=0.0,
            )
        assert submit_calls == 1
        saved_manifest = json.loads((run_root / "batch_jobs.json").read_text(encoding="utf-8"))
        assert saved_manifest["chunks"]["chunk_001_p0001_p0001"]["status"] == "submitted"

        # Resumed invocation MUST attach existing batch_id without re-submitting
        execute_batch_candidate_pages(
            to_extract=[1],
            primary_provider=prov,
            build_request_fn=lambda _p: req,
            router=FallbackRouter(prov),
            ledger=CostLedger(run_root / "cost_ledger.jsonl", ceiling_usd=1.0),
            preflights=preflights,
            run_root=run_root,
            raw_wire_dir=raw_dir,
            pages_out_dir=pages_dir,
            page_map=page_map,
            resume=True,
            chunk_size=10,
            poll_interval_s=0.0,
            max_wait_s=5.0,
        )
        assert submit_calls == 1
        manifest = json.loads((run_root / "batch_jobs.json").read_text(encoding="utf-8"))
        assert manifest["chunks"]["chunk_001_p0001_p0001"]["backend"] == "qwen_cloud"
        assert manifest["chunks"]["chunk_001_p0001_p0001"]["status"] == "completed"
        assert page_map[1].printed_folio == "1"


class TestQwenCloudPipelineIntegrationPricingAndProfiles:
    def test_build_page_provider_request_forwards_qwen4_settings(self, tmp_path: Path) -> None:
        img = _make_sample_png(tmp_path / "p1.png")
        req = _build_page_provider_request(
            png_path=img,
            pnum=1,
            total_pdf_pages=10,
            settings={
                "enable_thinking": False,
                "vl_high_resolution_images": True,
                "context_cache_ttl": "1h",
                "max_pixels": 12_000_000,
                "thinking_level": "none",
            },
            extract_prompt="Transcribe",
            cache_name=None,
            dossier_hint="",
            book_dir=tmp_path,
        )
        assert req.settings["enable_thinking"] is False
        assert req.settings["vl_high_resolution_images"] is True
        assert req.settings["context_cache_ttl"] == "1h"
        assert req.settings["max_pixels"] == 12_000_000

    def test_pipeline_batch_mode_falls_back_cleanly_to_sync_when_region_unsupported(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
    ) -> None:
        # Create minimal self-contained repo tree with a 1-page PDF & book config
        import pymupdf

        for d in ("collections", "books/test_book", "sources", "config", "prompts", "schemas", "workspace/experiments"):
            (tmp_path / d).mkdir(parents=True, exist_ok=True)
        real_root = RepoPaths.from_root().root
        for cfg in ("pricing.json", "profiles.json"):
            (tmp_path / "config" / cfg).write_text((real_root / "config" / cfg).read_text(encoding="utf-8"))
        (tmp_path / "prompts" / "extract_epistolary_v1.md").write_text("Transcribe.", encoding="utf-8")
        for sch in ("page_extract_wire.schema.json", "block_ir.schema.json"):
            (tmp_path / "schemas" / sch).write_text((real_root / "schemas" / sch).read_text(encoding="utf-8"))
        (tmp_path / "collections" / "letters.toml").write_text(
            'slug = "letters"\ntitle = "Letters"\ngenre = "epistolary"\n', encoding="utf-8"
        )
        pdf_path = tmp_path / "sources" / "test_book.pdf"
        doc = pymupdf.open()
        page = doc.new_page(width=400, height=600)
        page.insert_text((50, 80), "My dear friend,")
        doc.save(pdf_path)
        doc.close()

        BookConfig(
            book_id="test_book",
            collection="letters",
            title="Test Book",
            source_pdf="sources/test_book.pdf",
            profile="qwen4_modern_english",
        ).save(RepoPaths.from_root(tmp_path))

        monkeypatch.delenv("QWEN_CLOUD_REGION", raising=False)
        monkeypatch.delenv("QWEN_CLOUD_BASE_URL", raising=False)
        generate_calls = 0

        class _SyncOnlyClient:
            def post(self, url: str, **kwargs: Any) -> httpx.Response:
                nonlocal generate_calls
                if url.endswith("/chat/completions"):
                    generate_calls += 1
                    body = kwargs.get("json") or {}
                    assert body["enable_thinking"] is False
                    assert body["vl_high_resolution_images"] is True
                    return httpx.Response(
                        200,
                        json={
                            "choices": [{"finish_reason": "stop", "message": {"content": _valid_page_wire_json("1")}}],
                            "usage": {"prompt_tokens": 200, "completion_tokens": 30},
                        },
                    )
                raise AssertionError(f"Batch endpoint unexpectedly called: {url}")

        sg_prov = OpenAICompatProvider(
            "qwen_cloud", "qwen4-max", api_key="test-key", region="ap-southeast-1", http_client=_SyncOnlyClient()  # type: ignore[arg-type]
        )
        res = run_extraction(
            "test_book",
            kind="experiment",
            run_id="smoke_sg_fallback",
            pages="1",
            batch=True,
            repo_root=tmp_path,
            primary_provider_override=sg_prov,
        )
        assert res["ok"] is True
        assert generate_calls == 1
        assert "ap-southeast-1" in res["summary"]["batch_fallback_reason"]
        captured = capsys.readouterr()
        assert "ap-southeast-1" in (captured.err + captured.out)

    def test_pricing_table_and_qwen4_modern_english_profile(self) -> None:
        pricing = load_pricing()
        q4 = pricing["qwen_cloud/qwen4-max"]
        assert q4["input_per_million"] == pytest.approx(1.50)
        assert q4["output_per_million"] == pytest.approx(4.50)
        assert q4["cached_input_per_million"] == pytest.approx(0.075)
        assert q4["cache_write_per_million"] == pytest.approx(1.875)
        assert q4["cache_write_1h_per_million"] == pytest.approx(3.00)
        assert q4["regional_rates"]["cn-beijing"]["input_per_million"] == pytest.approx(1.413)
        assert "qwen_cloud/qwen4-35b-a3b" in pricing

        # Verify regional pricing differential cleanly
        sg_cost = estimate_cost_usd("qwen_cloud", "qwen4-max", 1_000_000, 1_000_000, region="ap-southeast-1")
        bj_cost = estimate_cost_usd("qwen_cloud", "qwen4-max", 1_000_000, 1_000_000, region="cn-beijing")
        assert sg_cost == pytest.approx(6.0, abs=1e-6)
        assert bj_cost == pytest.approx(5.653, abs=1e-6)

        profiles = load_profiles()
        assert "qwen4_modern_english" in profiles
        p = profiles["qwen4_modern_english"]
        assert p["primary"] == "qwen_cloud/qwen4-max"
        assert p["enable_thinking"] is False
        assert p["vl_high_resolution_images"] is True
        assert p["enable_context_cache"] is True
        assert p["fallback_chain"] == ["gemini/gemini-4-hydrogen", "anthropic/claude-sonnet-5-5"]
        raw_profiles = json.dumps(profiles)
        for bad in ("qwen4-35b-a3b", "qwen3.7-", "qwen3.8-flash"):
            assert bad not in raw_profiles
