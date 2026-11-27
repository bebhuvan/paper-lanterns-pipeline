"""Dependency-free .env loader with optional donor fallback and zero secret logging."""

from __future__ import annotations

import os
from pathlib import Path

from lanterns.core.paths import repo_root

ALLOWED_FALLBACK_KEYS: frozenset[str] = frozenset(
    {
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "OPENROUTER_API_KEY",
        "DASHSCOPE_API_KEY",
        "QWEN_CLOUD_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_API_KEY_2",
        "OPENAI_API_KEY",
        "DEEPSEEK_API_KEY",
    }
)


def _strip_dotenv_value(raw_value: str) -> str:
    val = raw_value.strip()
    if len(val) >= 2 and val[0] in {"'", '"'} and val[0] in val[1:]:
        quote = val[0]
        end_idx = val.find(quote, 1)
        while end_idx > 1 and val[end_idx - 1] == "\\":
            end_idx = val.find(quote, end_idx + 1)
        if end_idx != -1:
            trailing = val[end_idx + 1 :].strip()
            if not trailing or trailing.startswith("#"):
                return val[1:end_idx]
    if " #" in val:
        val = val.split(" #", 1)[0].rstrip()
    return val


def _parse_dotenv_file(path: Path) -> dict[str, str]:
    parsed: dict[str, str] = {}
    if not path.is_file():
        return parsed
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        clean_key = key.strip()
        clean_val = _strip_dotenv_value(value)
        if clean_key and clean_val:
            parsed[clean_key] = clean_val
    return parsed


def _bridge_provider_key_aliases() -> None:
    if not os.environ.get("GEMINI_API_KEY") and os.environ.get("GOOGLE_API_KEY"):
        os.environ["GEMINI_API_KEY"] = os.environ["GOOGLE_API_KEY"]
    if not os.environ.get("DASHSCOPE_API_KEY") and os.environ.get("QWEN_CLOUD_API_KEY"):
        os.environ["DASHSCOPE_API_KEY"] = os.environ["QWEN_CLOUD_API_KEY"]
    if not os.environ.get("QWEN_CLOUD_API_KEY") and os.environ.get("DASHSCOPE_API_KEY"):
        os.environ["QWEN_CLOUD_API_KEY"] = os.environ["DASHSCOPE_API_KEY"]


def _resolve_env_ref(raw_path: str, base_dir: Path) -> Path:
    cand = Path(raw_path)
    return cand if cand.is_absolute() else (base_dir / cand).resolve()


def load_env(dotenv_path: str | Path | None = None, *, include_donor_fallback: bool = True) -> dict[str, str]:
    """Load `<repo>/.env`, `LANTERNS_ENV_FILE`, and optional `LANTERNS_DONOR_ENV_FILE` for unset API keys."""
    applied: dict[str, str] = {}
    candidates: list[tuple[Path, bool]] = []
    root_dir = repo_root()
    local_vals: dict[str, str] = {}

    if dotenv_path is not None:
        p = Path(dotenv_path)
        env_file = p / ".env" if p.is_dir() else p
        candidates.append((env_file, False))
        local_vals = _parse_dotenv_file(env_file)
    else:
        env_override = os.environ.get("LANTERNS_ENV_FILE", "").strip()
        if env_override:
            candidates.append((_resolve_env_ref(env_override, root_dir), False))
        local_env = root_dir / ".env"
        candidates.append((local_env, False))
        local_vals = _parse_dotenv_file(local_env)
        if local_vals.get("LANTERNS_ENV_FILE") and not env_override:
            candidates.append((_resolve_env_ref(local_vals["LANTERNS_ENV_FILE"], root_dir), False))

    if include_donor_fallback:
        donor_env = (
            os.environ.get("LANTERNS_DONOR_ENV_FILE", "").strip()
            or local_vals.get("LANTERNS_DONOR_ENV_FILE", "").strip()
        )
        if donor_env:
            candidates.append((_resolve_env_ref(donor_env, root_dir), True))

    for candidate, restrict_keys in candidates:
        for key, value in _parse_dotenv_file(candidate).items():
            if restrict_keys and key not in ALLOWED_FALLBACK_KEYS:
                continue
            if not os.environ.get(key):
                os.environ[key] = value
                applied[key] = str(candidate)

    _bridge_provider_key_aliases()
    return applied
