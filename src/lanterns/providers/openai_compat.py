"""Multi-provider OpenAI-compatible vision adapter via `httpx` (`openrouter`, `qwen_cloud`, `deepseek`, `openai`).

Supports all 6 official QwenCloud regions (`ap-southeast-1` Singapore default), Qwen 4 & Qwen 3.8
high-resolution vision (`vl_high_resolution_images`, `detail="high"`, `max_pixels`), explicit
thinking mode control (`enable_thinking=False` vs `reasoning_effort`), ephemeral prompt caching
(`5m`/`1h` TTL), structured `json_schema` decoding, and geography-aware file-based Batch API.
"""

from __future__ import annotations

import base64
import io
import json
import mimetypes
import os
import random
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from PIL import Image

from lanterns.core.atomic import atomic_write_text
from lanterns.core.config import gemini_clean_schema, load_schema
from lanterns.core.env import load_env
from lanterns.core.hashes import sha256_json
from lanterns.core.pricing import estimate_cost_usd
from lanterns.providers.base import (
    BatchItemRequest,
    ProviderError,
    ProviderErrorKind,
    ProviderRequest,
    ProviderResult,
    ProviderSuccess,
    validate_wire_if_requested,
)

DEFAULT_QWEN_CLOUD_REGION = "ap-southeast-1"

QWEN_CLOUD_REGIONS: dict[str, str] = {
    "ap-southeast-1": "https://ap-southeast-1.maas.qwencloudapi.com/compatible-mode/v1",
    "cn-beijing": "https://cn-beijing.maas.qwencloudapi.com/compatible-mode/v1",
    "eu-central-1": "https://eu-central-1.maas.qwencloudapi.com/compatible-mode/v1",
    "cn-hongkong": "https://cn-hongkong.maas.qwencloudapi.com/compatible-mode/v1",
    "ap-northeast-1": "https://ap-northeast-1.maas.qwencloudapi.com/compatible-mode/v1",
    "us-east-1": "https://us-east-1.maas.qwencloudapi.com/compatible-mode/v1",
}

_QWEN_REGION_ALIASES: dict[str, str] = {
    "ap-southeast-1": "ap-southeast-1",
    "singapore": "ap-southeast-1",
    "sg": "ap-southeast-1",
    "international": "ap-southeast-1",
    "cn-beijing": "cn-beijing",
    "beijing": "cn-beijing",
    "china-north-2": "cn-beijing",
    "china": "cn-beijing",
    "cn": "cn-beijing",
    "eu-central-1": "eu-central-1",
    "frankfurt": "eu-central-1",
    "germany": "eu-central-1",
    "eu": "eu-central-1",
    "cn-hongkong": "cn-hongkong",
    "hongkong": "cn-hongkong",
    "hong-kong": "cn-hongkong",
    "hk": "cn-hongkong",
    "ap-northeast-1": "ap-northeast-1",
    "tokyo": "ap-northeast-1",
    "japan": "ap-northeast-1",
    "jp": "ap-northeast-1",
    "us-east-1": "us-east-1",
    "virginia": "us-east-1",
    "us": "us-east-1",
}

_QWEN_BATCH_VISION_MODELS: dict[str, frozenset[str]] = {
    "ap-southeast-1": frozenset({"qwen3.8-max", "qwen3.7-plus"}),
    "cn-beijing": frozenset(
        {
            "qwen4-max",
            "qwen4-35b-a3b",
            "qwen3.8-max",
            "qwen3.8-flash",
            "qwen3.7-plus",
            "qwen3.6-plus",
            "qwen3.7-flash",
            "qwen3.6-flash",
            "qwen3.5-plus",
            "qwen3.5-flash",
            "qwen3-vl-plus",
        }
    ),
}

_QWEN_BATCH_TEXT_MODELS: dict[str, frozenset[str]] = {
    "ap-southeast-1": _QWEN_BATCH_VISION_MODELS["ap-southeast-1"]
    | frozenset({"qwen-max", "qwen-plus", "qwen-flash"}),
    "cn-beijing": _QWEN_BATCH_VISION_MODELS["cn-beijing"]
    | frozenset({"qwen3.7-max", "qwen-max", "qwen-max-latest", "qwen-plus", "qwen-plus-latest", "qwen-flash"}),
}

ENDPOINTS: dict[str, tuple[str, str]] = {
    "openrouter": ("OPENROUTER_API_KEY", "https://openrouter.ai/api/v1/chat/completions"),
    "qwen_cloud": ("DASHSCOPE_API_KEY", f"{QWEN_CLOUD_REGIONS[DEFAULT_QWEN_CLOUD_REGION]}/chat/completions"),
    "deepseek": ("DEEPSEEK_API_KEY", "https://api.deepseek.com/v1/chat/completions"),
    "openai": ("OPENAI_API_KEY", "https://api.openai.com/v1/chat/completions"),
}

_QWEN4_EFFORT_MAP = {
    "minimal": "low",
    "low": "low",
    "medium": "low",
    "high": "high",
    "xhigh": "xhigh",
    "max": "xhigh",
}

_QWEN38_OMNI_EFFORT_MAP = {
    "minimal": "low",
    "low": "low",
    "medium": "medium",
    "high": "xhigh",
    "xhigh": "xhigh",
    "max": "xhigh",
}

_DISABLED_THINKING_LEVELS = frozenset({"none", "off", "false", "disabled"})
_QWEN_TTL_CAPABLE_MODELS = frozenset({"qwen4-max", "qwen4-35b-a3b"})

MAX_QWEN_BATCH_LINE_BYTES = 6 * 1024 * 1024
MAX_QWEN_BATCH_FILE_BYTES = 500 * 1024 * 1024
MAX_QWEN_BATCH_LINES_PER_FILE = 50_000

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def _canonical_qwen_model(model: str) -> str:
    return (model or "").strip().lower().removeprefix("models/").rsplit("/", 1)[-1]


def is_qwen4_model(model: str) -> bool:
    """Return True when `model` belongs to the Qwen 4 family (`qwen4-max`, `qwen4-35b-a3b`, `qwen/qwen4*`)."""
    return _canonical_qwen_model(model).startswith("qwen4")


def is_qwen38_omni_model(model: str) -> bool:
    """Return True when `model` is Qwen3.8-Omni (`qwen3.8-omni-flash`, `json_object` + `reasoning_effort`)."""
    return _canonical_qwen_model(model).startswith("qwen3.8-omni")


def normalize_qwen_cloud_region(raw: str) -> str:
    """Normalize a QwenCloud region ID or friendly alias to one of the 6 canonical region IDs."""
    key = (raw or "").strip().lower().replace("_", "-")
    resolved = _QWEN_REGION_ALIASES.get(key)
    if resolved is None:
        supported = ", ".join(QWEN_CLOUD_REGIONS)
        raise ValueError(f"Unknown QwenCloud region: {raw!r}. Expected one of: {supported}.")
    return resolved


def _infer_qwen_region_from_url(url: str) -> str | None:
    host = (urlparse(url).hostname or "").strip().lower()
    if host in {"maas.qwencloudapi.com", "global.maas.qwencloudapi.com"}:
        return DEFAULT_QWEN_CLOUD_REGION
    if host.endswith(".maas.qwencloudapi.com"):
        prefix = host.removesuffix(".maas.qwencloudapi.com")
        if prefix in QWEN_CLOUD_REGIONS:
            return prefix
    return None


def _normalize_chat_completions_url(raw_url: str) -> str:
    base = raw_url.strip().rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def resolve_qwen_cloud_endpoint(
    *,
    region: str | None = None,
    explicit_url: str | None = None,
) -> tuple[str, str]:
    """Resolve `(region_id, chat_completions_url)` for QwenCloud with documented precedence."""
    env_url = (os.getenv("QWEN_CLOUD_BASE_URL") or os.getenv("DASHSCOPE_BASE_URL") or "").strip()
    env_region = (os.getenv("QWEN_CLOUD_REGION") or os.getenv("DASHSCOPE_REGION") or "").strip()

    if explicit_url:
        chat_url = _normalize_chat_completions_url(explicit_url)
        inferred = _infer_qwen_region_from_url(chat_url)
        if region:
            return normalize_qwen_cloud_region(region), chat_url
        if inferred:
            return inferred, chat_url
        if env_region:
            return normalize_qwen_cloud_region(env_region), chat_url
        return DEFAULT_QWEN_CLOUD_REGION, chat_url

    if region:
        reg = normalize_qwen_cloud_region(region)
        return reg, f"{QWEN_CLOUD_REGIONS[reg]}/chat/completions"

    if env_url:
        chat_url = _normalize_chat_completions_url(env_url)
        inferred = _infer_qwen_region_from_url(chat_url)
        if inferred:
            return inferred, chat_url
        reg = normalize_qwen_cloud_region(env_region) if env_region else DEFAULT_QWEN_CLOUD_REGION
        return reg, chat_url

    if env_region:
        reg = normalize_qwen_cloud_region(env_region)
        return reg, f"{QWEN_CLOUD_REGIONS[reg]}/chat/completions"

    return DEFAULT_QWEN_CLOUD_REGION, f"{QWEN_CLOUD_REGIONS[DEFAULT_QWEN_CLOUD_REGION]}/chat/completions"


def qwen_cloud_supports_batch(region: str, model: str, *, multimodal: bool = True) -> tuple[bool, str]:
    """Check whether QwenCloud File Batch supports `(region, model)` for vision or text-only calls."""
    norm_region = normalize_qwen_cloud_region(region)
    norm_model = _canonical_qwen_model(model)
    table = _QWEN_BATCH_VISION_MODELS if multimodal else _QWEN_BATCH_TEXT_MODELS
    allowed = table.get(norm_region)
    if allowed is None:
        return (
            False,
            f"QwenCloud Batch API is not available in region {norm_region!r}; "
            "Batch is supported only in 'ap-southeast-1' (Singapore) and 'cn-beijing' (Beijing).",
        )
    if norm_model in allowed:
        return True, ""
    mode_label = "multimodal vision" if multimodal else "text"
    supported_list = ", ".join(sorted(allowed))
    return (
        False,
        f"QwenCloud {mode_label} Batch does not support {norm_model!r} in region {norm_region!r} "
        f"(supported here: {supported_list}). Use real-time inference or switch region to 'cn-beijing' for qwen4-max.",
    )


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    cleaned = _FENCE_RE.sub("", raw_text or "").strip()
    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if 0 <= start < end:
            parsed = json.loads(cleaned[start : end + 1])
            if isinstance(parsed, dict):
                return parsed
    raise ValueError("Response did not contain a valid JSON object")


def _resolve_api_key(provider_name: str, env_var: str, explicit_key: str | None) -> str | None:
    if explicit_key is not None:
        return explicit_key
    if provider_name == "qwen_cloud":
        return os.getenv("DASHSCOPE_API_KEY") or os.getenv("QWEN_CLOUD_API_KEY")
    return os.getenv(env_var)


def _thinking_explicitly_disabled(settings: dict[str, Any]) -> bool:
    if settings.get("enable_thinking") is False:
        return True
    level = str(settings.get("thinking_level") or "").strip().lower()
    effort = str(settings.get("reasoning_effort") or "").strip().lower()
    return level in _DISABLED_THINKING_LEVELS or effort == "none"


def _apply_qwen_cloud_params(body: dict[str, Any], model: str, settings: dict[str, Any]) -> None:
    """Configure Qwen 4, Qwen3.8-Omni, and Qwen 3.x vision resolution, completion cap, and thinking controls."""
    body["vl_high_resolution_images"] = bool(settings.get("vl_high_resolution_images", True))
    max_comp = body.pop("max_tokens", None) or settings.get("max_output_tokens")
    q4 = is_qwen4_model(model)
    omni = is_qwen38_omni_model(model)
    default_cap = 16384 if (q4 or omni) else 12288
    body["max_completion_tokens"] = int(max_comp or default_cap)

    disabled = _thinking_explicitly_disabled(settings)
    if q4 or omni:
        body.pop("thinking_budget", None)
        if disabled:
            body["enable_thinking"] = False
            body.pop("reasoning_effort", None)
            return
        effort_map = _QWEN4_EFFORT_MAP if q4 else _QWEN38_OMNI_EFFORT_MAP
        level = str(settings.get("thinking_level") or "low").strip().lower()
        body["reasoning_effort"] = str(settings.get("reasoning_effort") or effort_map.get(level, "low"))
        return

    explicit_et = settings.get("enable_thinking")
    thinking_on = bool(explicit_et) if explicit_et is not None else False
    if disabled:
        thinking_on = False
    body["enable_thinking"] = thinking_on
    if thinking_on and settings.get("thinking_budget") is not None:
        body["thinking_budget"] = int(settings["thinking_budget"])


def _qwen_cache_control(
    provider_name: str,
    model: str,
    settings: dict[str, Any],
    *,
    is_batch: bool,
) -> dict[str, str] | None:
    if (
        provider_name != "qwen_cloud"
        or is_batch
        or is_qwen38_omni_model(model)
        or not settings.get("enable_context_cache", True)
    ):
        return None
    marker: dict[str, str] = {"type": "ephemeral"}
    raw_ttl = settings.get("context_cache_ttl")
    if raw_ttl is not None:
        ttl = str(raw_ttl).strip().lower()
        if ttl not in {"5m", "1h"}:
            raise ValueError(f"Unsupported QwenCloud cache TTL {raw_ttl!r}; expected '5m' or '1h'.")
        if ttl == "1h" and _canonical_qwen_model(model) in _QWEN_TTL_CAPABLE_MODELS:
            marker["ttl"] = "1h"
    return marker


def _build_image_content_part(
    image_path: str,
    *,
    provider_name: str,
    settings: dict[str, Any],
    lossless_webp: bool = False,
) -> dict[str, Any]:
    if lossless_webp:
        buf = io.BytesIO()
        with Image.open(image_path) as im:
            im.save(buf, format="WEBP", lossless=True, method=6)
        mime = "image/webp"
        raw_bytes = buf.getvalue()
    else:
        mime = mimetypes.guess_type(image_path)[0] or "image/png"
        raw_bytes = Path(image_path).read_bytes()
    b64 = base64.b64encode(raw_bytes).decode("ascii")
    img_obj: dict[str, Any] = {"url": f"data:{mime};base64,{b64}"}
    if provider_name == "qwen_cloud":
        img_obj["detail"] = str(settings.get("image_detail") or "high")
    part: dict[str, Any] = {"type": "image_url", "image_url": img_obj}
    if provider_name == "qwen_cloud" and settings.get("max_pixels") is not None:
        part["max_pixels"] = int(settings["max_pixels"])
    return part


def _extract_error_fields(raw_json: Any) -> tuple[str, str]:
    if not isinstance(raw_json, dict):
        return "", ""
    err = raw_json.get("error")
    if isinstance(err, dict):
        code = str(err.get("code") or err.get("type") or raw_json.get("code") or "")
        msg = str(err.get("message") or raw_json.get("message") or "")
        return code, msg
    return str(raw_json.get("code") or ""), str(raw_json.get("message") or "")


def _classify_error_code(
    provider_name: str,
    code: str,
    message: str,
) -> ProviderErrorKind | None:
    low_code = code.lower()
    low_msg = message.lower()
    if any(tok in low_code for tok in ("datainspectionfailed", "contain.forbidden", "content_filter")) or (
        "inappropriate content" in low_msg or "content moderation" in low_msg
    ):
        return ProviderErrorKind.SAFETY
    if any(tok in low_code for tok in ("arrearage", "allocationquota", "invalidapikey", "invalid_api_key")):
        return ProviderErrorKind.AUTH
    if "context_length_exceeded" in low_code or "maximum context length" in low_msg:
        return ProviderErrorKind.MAX_TOKENS
    if any(tok in low_code for tok in ("throttling", "rate_limit", "ratelimit")) or (
        "quota" in low_code and provider_name == "qwen_cloud"
    ):
        return ProviderErrorKind.RATE_LIMITED
    return None


def _is_non_schema_fatal_400(code: str, message: str) -> bool:
    low_code = code.lower()
    low_msg = message.lower()
    if any(
        tok in low_code
        for tok in (
            "notsupportenablethinking",
            "image_",
            "invalidfile",
            "model_not_found",
            "invalid_image",
        )
    ):
        return True
    if "model not exist" in low_msg or "do not set reasoning_effort and thinking_budget" in low_msg:
        return True
    return False


def _retry_after_seconds(resp: httpx.Response, attempt: int) -> float:
    raw = (resp.headers.get("retry-after") or resp.headers.get("Retry-After") or "").strip()
    if raw:
        try:
            return max(0.05, min(60.0, float(raw)))
        except ValueError:
            pass
    return 1.5 * (2**attempt) + random.uniform(0.1, 0.5)


def _extract_usage_counts(usage: dict[str, Any]) -> tuple[int, int, int, int, int, int]:
    in_tok = int(usage.get("prompt_tokens") or 0)
    total_out_tok = int(usage.get("completion_tokens") or 0)
    comp_details = usage.get("completion_tokens_details") or {}
    thought_tok = int(comp_details.get("reasoning_tokens") or 0)
    visible_out_tok = max(0, total_out_tok - thought_tok)

    prompt_details = usage.get("prompt_tokens_details") or {}
    cached_tok = int(prompt_details.get("cached_tokens") or usage.get("cached_tokens") or 0)
    # Qwen4 returns both `cache_creation_input_tokens` and synonymous `cache_write_tokens`; never sum both.
    raw_write = prompt_details.get("cache_creation_input_tokens")
    if raw_write is None:
        raw_write = prompt_details.get("cache_write_tokens")
    cache_write_tok = int(raw_write or 0)

    ttl_map = prompt_details.get("cache_creation")
    write_1h_tok = int(ttl_map.get("ephemeral_1h_input_tokens") or 0) if isinstance(ttl_map, dict) else 0
    return in_tok, visible_out_tok, thought_tok, cached_tok, cache_write_tok, write_1h_tok


class OpenAICompatProvider:
    """HTTP-backed VLM provider for OpenRouter, QwenCloud (`qwen_cloud`), DeepSeek, and OpenAI."""

    harness = "httpx_openai_compat"

    def __init__(
        self,
        provider_name: str = "openrouter",
        model: str = "qwen/qwen3.8-flash",
        *,
        api_key: str | None = None,
        endpoint_url: str | None = None,
        region: str | None = None,
        max_retries: int = 3,
        http_client: httpx.Client | None = None,
    ) -> None:
        load_env()
        if provider_name not in ENDPOINTS and endpoint_url is None:
            raise ValueError(f"Unknown OpenAI-compatible provider: {provider_name!r}")
        env_var, default_url = ENDPOINTS.get(provider_name, ("OPENAI_API_KEY", ""))
        self.name = provider_name
        self.pricing_family = provider_name
        self.model = model
        self.api_key = _resolve_api_key(provider_name, env_var, api_key)
        if provider_name == "qwen_cloud":
            resolved_region, resolved_url = resolve_qwen_cloud_endpoint(region=region, explicit_url=endpoint_url)
            self.region: str | None = resolved_region
            self.endpoint_url = resolved_url
        else:
            self.region = region
            self.endpoint_url = _normalize_chat_completions_url(endpoint_url) if endpoint_url else default_url
        self.base_url = self.endpoint_url.removesuffix("/chat/completions").rstrip("/")
        self.max_retries = max_retries
        self._http_client = http_client
        self._thread_local = threading.local()
        self._clients_lock = threading.Lock()
        self._pooled_clients: list[httpx.Client] = []

    def _get_http_client(self) -> httpx.Client:
        if self._http_client is not None:
            return self._http_client
        client = getattr(self._thread_local, "client", None)
        if client is None or getattr(client, "is_closed", False):
            client = httpx.Client(timeout=240.0)
            self._thread_local.client = client
            with self._clients_lock:
                self._pooled_clients.append(client)
        return client

    def close(self) -> None:
        with self._clients_lock:
            clients = list(self._pooled_clients)
            self._pooled_clients.clear()
        for client in clients:
            try:
                client.close()
            except Exception as exc:
                if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                    raise

    def supports_batch(self, *, multimodal: bool = True) -> tuple[bool, str]:
        """Return `(True, '')` only when `(self.name, self.region, self.model)` supports QwenCloud File Batch."""
        if self.name != "qwen_cloud":
            return False, f"Provider {self.name!r} does not implement OpenAI-compatible batch."
        return qwen_cloud_supports_batch(
            self.region or DEFAULT_QWEN_CLOUD_REGION,
            self.model,
            multimodal=multimodal,
        )

    def _schema_mode_order(self, has_schema: bool) -> list[str]:
        if not has_schema:
            return ["plain"]
        if self.name == "qwen_cloud" and is_qwen38_omni_model(self.model):
            return ["json_object", "plain"]
        return ["json_schema", "json_object", "plain"]

    def generate(self, request: ProviderRequest) -> ProviderResult:
        if not self.api_key:
            return ProviderError(ProviderErrorKind.AUTH, f"API key missing for {self.name}")

        started = time.time()
        has_schema = bool(request.schema_name or request.schema_dict)
        mode_order = self._schema_mode_order(has_schema)
        mode_idx = 0
        payload = self._build_payload(request, response_mode=mode_order[mode_idx])
        headers = self._build_headers()
        timeout_s = max(30.0, float(request.settings.get("timeout_ms", 240_000)) / 1000.0)

        for attempt in range(self.max_retries + 1):
            resp_or_err = self._post_once(headers, payload, timeout_s)
            if isinstance(resp_or_err, ProviderError):
                if (
                    resp_or_err.kind in {ProviderErrorKind.TIMEOUT, ProviderErrorKind.PROVIDER_UNAVAILABLE}
                    and attempt < self.max_retries
                ):
                    time.sleep(1.5 * (2**attempt) + random.uniform(0.05, 0.35))
                    continue
                return resp_or_err

            outcome, step_down = self._handle_http_response(
                resp_or_err,
                request=request,
                started=started,
                attempt=attempt,
                can_step_down=mode_idx + 1 < len(mode_order),
            )
            if step_down:
                mode_idx += 1
                payload = self._build_payload(request, response_mode=mode_order[mode_idx])
                continue
            if outcome is None:
                continue
            return outcome

        return ProviderError(ProviderErrorKind.UNKNOWN, f"Exhausted retries for {self.name}")

    def _handle_http_response(
        self,
        resp: httpx.Response,
        *,
        request: ProviderRequest,
        started: float,
        attempt: int,
        can_step_down: bool,
    ) -> tuple[ProviderResult | None, bool]:
        if resp.status_code in {401, 403}:
            reg_hint = f" (region={self.region})" if self.region else ""
            return (
                ProviderError(
                    ProviderErrorKind.AUTH,
                    self._redact(f"{self.name} auth error ({resp.status_code}){reg_hint}: {resp.text[:240]}"),
                ),
                False,
            )
        if resp.status_code == 400:
            return self._handle_400_response(resp, can_step_down=can_step_down)
        if resp.status_code == 429 or resp.status_code >= 500:
            if attempt < self.max_retries:
                time.sleep(_retry_after_seconds(resp, attempt))
                return None, False
            kind = ProviderErrorKind.RATE_LIMITED if resp.status_code == 429 else ProviderErrorKind.PROVIDER_UNAVAILABLE
            return ProviderError(kind, self._redact(f"{self.name} HTTP {resp.status_code}: {resp.text[:240]}")), False
        if resp.status_code >= 400:
            kind = ProviderErrorKind.PROVIDER_UNAVAILABLE if resp.status_code == 404 else ProviderErrorKind.UNKNOWN
            return ProviderError(kind, self._redact(f"{self.name} HTTP {resp.status_code}: {resp.text[:300]}")), False
        return self._parse_response(request, resp.json(), started), False

    def _handle_400_response(
        self,
        resp: httpx.Response,
        *,
        can_step_down: bool,
    ) -> tuple[ProviderError | None, bool]:
        try:
            raw_json = resp.json()
        except ValueError:
            raw_json = {}
        code, msg = _extract_error_fields(raw_json)
        mapped = _classify_error_code(self.name, code, msg)
        if mapped is not None:
            return (
                ProviderError(mapped, self._redact(f"{self.name} HTTP 400 [{code or 'error'}]: {msg[:260]}")),
                False,
            )
        if can_step_down and not _is_non_schema_fatal_400(code, msg):
            return None, True
        return (
            ProviderError(ProviderErrorKind.UNKNOWN, self._redact(f"{self.name} HTTP 400 [{code}]: {resp.text[:300]}")),
            False,
        )

    def _build_headers(self, *, content_type_json: bool = True) -> dict[str, str]:
        headers = {"Authorization": f"Bearer {self.api_key}"}
        if content_type_json:
            headers["Content-Type"] = "application/json"
        if self.name == "openrouter":
            headers["HTTP-Referer"] = "https://paperlanterns.org"
            headers["X-Title"] = "Paper Lanterns v2 Archival Digitization"
        return headers

    def _post_once(
        self, headers: dict[str, str], payload: dict[str, Any], timeout_s: float
    ) -> httpx.Response | ProviderError:
        try:
            client = self._get_http_client()
            return client.post(self.endpoint_url, headers=headers, json=payload, timeout=timeout_s)
        except httpx.TimeoutException:
            return ProviderError(ProviderErrorKind.TIMEOUT, f"{self.name} request timed out")
        except httpx.HTTPError as exc:
            return ProviderError(ProviderErrorKind.PROVIDER_UNAVAILABLE, self._redact(str(exc)))

    def _request_with_retry(
        self,
        method: str,
        url: str,
        *,
        timeout_s: float = 120.0,
        **kwargs: Any,
    ) -> httpx.Response:
        client = self._get_http_client()
        fn = client.post if method == "POST" else client.get
        for attempt in range(self.max_retries + 1):
            try:
                resp = fn(url, timeout=timeout_s, **kwargs)
            except httpx.HTTPError as exc:
                if attempt < self.max_retries:
                    time.sleep(1.5 * (2**attempt) + random.uniform(0.05, 0.35))
                    continue
                raise RuntimeError(self._redact(f"{self.name} HTTP error calling {url}: {exc}")) from exc
            if (resp.status_code == 429 or resp.status_code >= 500) and attempt < self.max_retries:
                time.sleep(_retry_after_seconds(resp, attempt))
                continue
            if resp.status_code >= 400:
                raise RuntimeError(
                    self._redact(f"{self.name} HTTP {resp.status_code} at {url}: {resp.text[:300]}")
                )
            return resp
        raise RuntimeError(f"Exhausted retries calling {url}")

    def _build_payload(
        self,
        request: ProviderRequest,
        *,
        include_response_format: bool | None = None,
        response_mode: str = "json_schema",
        is_batch: bool = False,
        lossless_webp: bool = False,
    ) -> dict[str, Any]:
        eff_mode = (
            ("json_schema" if include_response_format else "plain")
            if include_response_format is not None
            else response_mode
        )
        messages: list[dict[str, Any]] = []
        sys_inst = request.settings.get("system_instruction")
        if sys_inst:
            messages.append({"role": "system", "content": str(sys_inst)})

        prompt_text = request.prompt
        schema_obj = request.schema_dict or (load_schema(request.schema_name) if request.schema_name else None)
        cleaned_schema = gemini_clean_schema(schema_obj) if schema_obj is not None else None
        if cleaned_schema is not None and eff_mode != "json_schema":
            schema_json = json.dumps(cleaned_schema, ensure_ascii=False)
            prompt_text = f"{prompt_text}\n\nReturn ONLY a single valid JSON object matching this schema:\n{schema_json}"

        text_part: dict[str, Any] = {"type": "text", "text": prompt_text}
        cc_marker = _qwen_cache_control(self.name, self.model, request.settings, is_batch=is_batch)
        if cc_marker is not None:
            text_part["cache_control"] = cc_marker
        user_parts: list[dict[str, Any]] = [text_part]

        for image_path in request.image_paths:
            user_parts.append(
                _build_image_content_part(
                    image_path,
                    provider_name=self.name,
                    settings=request.settings,
                    lossless_webp=lossless_webp,
                )
            )
        if request.dynamic_suffix:
            user_parts.append({"type": "text", "text": request.dynamic_suffix})

        messages.append({"role": "user", "content": user_parts})
        body: dict[str, Any] = {"model": self.model, "messages": messages}
        if cleaned_schema is not None and eff_mode == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": str(request.schema_name or "structured_output"),
                    "schema": cleaned_schema,
                },
            }
        elif cleaned_schema is not None and eff_mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        if "temperature" in request.settings and request.settings["temperature"] is not None:
            body["temperature"] = float(request.settings["temperature"])
        if request.settings.get("max_output_tokens"):
            body["max_tokens"] = int(request.settings["max_output_tokens"])
        if self.name == "qwen_cloud":
            _apply_qwen_cloud_params(body, self.model, request.settings)
        return body

    def build_batch_jsonl_line(self, item: BatchItemRequest) -> dict[str, Any]:
        """Build one OpenAI/QwenCloud Batch JSONL request object, enforcing the 6 MB line cap."""
        req = item.request
        body = self._build_payload(req, response_mode="json_schema", is_batch=True, lossless_webp=False)
        line_obj = {
            "custom_id": str(item.key)[:256],
            "method": "POST",
            "url": "/v1/chat/completions",
            "body": body,
        }
        raw_line = json.dumps(line_obj, ensure_ascii=False).encode("utf-8")
        if len(raw_line) <= MAX_QWEN_BATCH_LINE_BYTES:
            return line_obj
        if req.image_paths:
            compact_body = self._build_payload(req, response_mode="json_schema", is_batch=True, lossless_webp=True)
            compact_obj = {**line_obj, "body": compact_body}
            if len(json.dumps(compact_obj, ensure_ascii=False).encode("utf-8")) <= MAX_QWEN_BATCH_LINE_BYTES:
                return compact_obj
        raise ValueError(
            f"QwenCloud Batch JSONL line for {item.key!r} exceeds the 6 MB per-line limit "
            f"({len(raw_line)} > {MAX_QWEN_BATCH_LINE_BYTES} bytes)."
        )

    def upload_batch_file(self, jsonl_path: Path) -> str:
        """Upload a Batch JSONL input file via `POST /files` (`purpose='batch'`)."""
        if not self.api_key:
            raise ValueError(f"API key missing for {self.name}")
        size_bytes = jsonl_path.stat().st_size
        if size_bytes > MAX_QWEN_BATCH_FILE_BYTES:
            raise ValueError(f"413 Batch input file {jsonl_path} exceeds 500 MB QwenCloud limit ({size_bytes} bytes).")
        url = f"{self.base_url}/files"
        headers = self._build_headers(content_type_json=False)
        with jsonl_path.open("rb") as fh:
            resp = self._request_with_retry(
                "POST",
                url,
                headers=headers,
                data={"purpose": "batch"},
                files={"file": (jsonl_path.name, fh, "application/jsonl")},
                timeout_s=300.0,
            )
        file_id = str((resp.json() or {}).get("id") or "").strip()
        if not file_id:
            raise RuntimeError(f"QwenCloud /files upload succeeded without file id: {resp.text[:300]}")
        return file_id

    def submit_openai_batch(
        self,
        items: list[BatchItemRequest] | dict[str, ProviderRequest],
        jsonl_path: Path,
        *,
        metadata: dict[str, str] | None = None,
    ) -> str:
        """Validate region+model support, write JSONL, upload input file, and submit `POST /batches`."""
        item_list = (
            [BatchItemRequest(key=k, request=v) for k, v in items.items()]
            if isinstance(items, dict)
            else list(items)
        )
        has_images = any(bool(it.request.image_paths) for it in item_list)
        ok, reason = self.supports_batch(multimodal=has_images)
        if not ok:
            raise ValueError(reason)
        if len(item_list) > MAX_QWEN_BATCH_LINES_PER_FILE:
            raise ValueError(f"413 Batch chunk has {len(item_list)} requests; max is {MAX_QWEN_BATCH_LINES_PER_FILE}.")
        if not self.api_key:
            raise ValueError(f"API key missing for {self.name}")

        lines = [json.dumps(self.build_batch_jsonl_line(it), ensure_ascii=False) for it in item_list]
        content = "\n".join(lines) + "\n"
        if len(content.encode("utf-8")) > MAX_QWEN_BATCH_FILE_BYTES:
            raise ValueError(f"413 Batch JSONL payload exceeds 500 MB QwenCloud limit for {jsonl_path.name}.")
        atomic_write_text(jsonl_path, content)
        input_file_id = self.upload_batch_file(jsonl_path)

        payload: dict[str, Any] = {
            "input_file_id": input_file_id,
            "endpoint": "/v1/chat/completions",
            "completion_window": "24h",
        }
        if metadata:
            payload["metadata"] = dict(metadata)
        resp = self._request_with_retry(
            "POST",
            f"{self.base_url}/batches",
            headers=self._build_headers(),
            json=payload,
            timeout_s=120.0,
        )
        batch_id = str((resp.json() or {}).get("id") or "").strip()
        if not batch_id:
            raise RuntimeError(f"QwenCloud /batches create succeeded without batch id: {resp.text[:300]}")
        return batch_id

    def retrieve_openai_batch(self, batch_id: str) -> dict[str, Any]:
        """Poll `GET /batches/{batch_id}` for current status, counts, and output/error file IDs."""
        if not self.api_key:
            raise ValueError(f"API key missing for {self.name}")
        resp = self._request_with_retry(
            "GET",
            f"{self.base_url}/batches/{batch_id}",
            headers=self._build_headers(content_type_json=False),
            timeout_s=60.0,
        )
        return dict(resp.json() or {})

    def cancel_openai_batch(self, batch_id: str) -> dict[str, Any]:
        """Cancel an active batch via `POST /batches/{batch_id}/cancel`."""
        if not self.api_key:
            raise ValueError(f"API key missing for {self.name}")
        resp = self._request_with_retry(
            "POST",
            f"{self.base_url}/batches/{batch_id}/cancel",
            headers=self._build_headers(content_type_json=False),
            timeout_s=60.0,
        )
        return dict(resp.json() or {})

    def download_file_text(self, file_id: str) -> str:
        """Download result or error JSONL via `GET /files/{file_id}/content`."""
        if not self.api_key:
            raise ValueError(f"API key missing for {self.name}")
        resp = self._request_with_retry(
            "GET",
            f"{self.base_url}/files/{file_id}/content",
            headers=self._build_headers(content_type_json=False),
            timeout_s=300.0,
        )
        return resp.text

    def collect_openai_batch_results(
        self,
        batch_id: str,
        requests_by_custom_id: dict[str, ProviderRequest],
    ) -> dict[str, ProviderResult]:
        """Collect all output + error JSONL rows for `batch_id`, ensuring zero missing custom IDs."""
        batch_info = self.retrieve_openai_batch(batch_id)
        started = time.time()
        results: dict[str, ProviderResult] = {}

        out_id = batch_info.get("output_file_id")
        if out_id:
            for row in self._iter_jsonl_rows(self.download_file_text(str(out_id))):
                cid = str(row.get("custom_id") or "")
                req = requests_by_custom_id.get(cid)
                if req is not None:
                    results[cid] = self._parse_batch_row(req, row, started)

        err_id = batch_info.get("error_file_id")
        if err_id:
            for row in self._iter_jsonl_rows(self.download_file_text(str(err_id))):
                cid = str(row.get("custom_id") or "")
                if cid in requests_by_custom_id and cid not in results:
                    results[cid] = self._batch_row_error(row)

        batch_status = str(batch_info.get("status") or "unknown")
        top_err = json.dumps(batch_info.get("errors") or "")[:180]
        for cid in requests_by_custom_id:
            if cid not in results:
                results[cid] = ProviderError(
                    ProviderErrorKind.PROVIDER_UNAVAILABLE,
                    f"Batch {batch_id} ({batch_status}) returned no output for {cid}. {top_err}".strip(),
                )
        return results

    @staticmethod
    def _iter_jsonl_rows(raw_text: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for raw_line in raw_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                rows.append(parsed)
        return rows

    def _parse_batch_row(self, request: ProviderRequest, row: dict[str, Any], started: float) -> ProviderResult:
        err = row.get("error")
        if err:
            return self._batch_row_error(row)
        resp = row.get("response") or {}
        status = int(resp.get("status_code") or 200)
        body = resp.get("body") or {}
        if status >= 400 or (isinstance(body, dict) and body.get("error") and not body.get("choices")):
            code, msg = _extract_error_fields(body)
            kind = _classify_error_code(self.name, code, msg) or (
                ProviderErrorKind.RATE_LIMITED if status == 429 else ProviderErrorKind.UNKNOWN
            )
            return ProviderError(kind, f"Batch HTTP {status} [{code}]: {msg[:240]}")
        return self._parse_response(request, body, started, is_batch=True)

    def _batch_row_error(self, row: dict[str, Any]) -> ProviderError:
        err = row.get("error") or {}
        resp = row.get("response") or {}
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("type") or "")
            msg = str(err.get("message") or json.dumps(err)[:220])
        else:
            code, msg = "", str(err)
        if not code and isinstance(resp, dict) and isinstance(resp.get("body"), dict):
            code, b_msg = _extract_error_fields(resp["body"])
            msg = b_msg or msg
        kind = _classify_error_code(self.name, code, msg) or ProviderErrorKind.UNKNOWN
        return ProviderError(kind, f"{self.name} batch error [{code or 'failed'}]: {msg[:240]}")

    def _parse_response(
        self,
        request: ProviderRequest,
        raw: dict[str, Any],
        started: float,
        *,
        is_batch: bool = False,
    ) -> ProviderResult:
        if raw.get("error") and not raw.get("choices"):
            code, msg = _extract_error_fields(raw)
            kind = _classify_error_code(self.name, code, msg) or ProviderErrorKind.PROVIDER_UNAVAILABLE
            return ProviderError(kind, self._redact(f"{self.name} error [{code or 'api'}]: {msg[:260]}"), raw_response=raw)

        choices = raw.get("choices") or []
        finish = choices[0].get("finish_reason") if choices else None
        prov = self._build_provenance(raw, finish, started, is_batch=is_batch)
        if finish == "length":
            return ProviderError(
                ProviderErrorKind.MAX_TOKENS, f"{self.name} truncated output", raw_response=raw, provenance=prov
            )
        if finish == "content_filter":
            return ProviderError(
                ProviderErrorKind.SAFETY, f"{self.name} content filter triggered", raw_response=raw, provenance=prov
            )
        msg_content = (choices[0].get("message") or {}).get("content", "") if choices else ""
        if isinstance(msg_content, list):
            msg_content = "".join(str(p.get("text", "")) for p in msg_content if isinstance(p, dict))
        try:
            data = _extract_json_object(str(msg_content))
        except ValueError as exc:
            return ProviderError(
                ProviderErrorKind.SCHEMA_INVALID,
                f"{self.name} returned non-JSON: {exc}",
                raw_response=raw,
                provenance=prov,
            )

        err = validate_wire_if_requested(request, data, raw_response=raw, provenance=prov)
        if err is not None:
            return err
        return ProviderSuccess(data=data, raw_response=raw, provenance=prov)

    def _build_provenance(
        self,
        raw: dict[str, Any],
        finish: Any,
        started: float,
        *,
        is_batch: bool = False,
    ) -> dict[str, Any]:
        in_tok, visible_out_tok, thought_tok, cached_tok, cache_write_tok, write_1h_tok = _extract_usage_counts(
            raw.get("usage") or {}
        )
        cost = estimate_cost_usd(
            self.pricing_family,
            self.model,
            in_tok,
            visible_out_tok,
            thought_tok,
            cached_input_tokens=cached_tok,
            cache_write_input_tokens=cache_write_tok,
            cache_write_1h_tokens=write_1h_tok,
            is_batch=is_batch,
            region=self.region,
        )
        return {
            "provider": self.name,
            "model": self.model,
            "region": self.region,
            "harness": self.harness,
            "endpoint": self.endpoint_url,
            "finish_reason": finish,
            "is_batch": is_batch,
            "input_tokens": in_tok,
            "cached_input_tokens": cached_tok,
            "cache_write_input_tokens": cache_write_tok,
            "cache_write_1h_tokens": write_1h_tok,
            "output_tokens": visible_out_tok,
            "thoughts_tokens": thought_tok,
            "cost_estimate_usd": cost,
            "latency_ms": int((time.time() - started) * 1000),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "response_hash": sha256_json(raw),
        }

    def _redact(self, text: str) -> str:
        return text.replace(self.api_key, "[REDACTED]") if self.api_key else text
