"""Batch AI Bot Roster Config Loader (JSON + ${ENV_VAR} expansion)."""

from __future__ import annotations

import json
import os
import re
from typing import Any

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")

_ALLOWED_ENV_PREFIXES: tuple[str, ...] = (
    "DEEPSEEK_",
    "OPENAI_",
    "GEMINI_",
    "GOOGLE_API_KEY",
    "ANTHROPIC_",
    "CLAUDE_",
    "OLLAMA_",
    "SWANPIT_",
)


def _is_allowed_env_var(name: str) -> bool:
    upper = name.upper()
    return any(upper == p or upper.startswith(p) for p in _ALLOWED_ENV_PREFIXES)


def _expand_env(val: Any, *, allow_env: bool = True) -> str:
    s = str(val or "").strip()
    if not s or not allow_env:
        return s
    return _ENV_RE.sub(
        lambda m: os.environ.get(m.group(1), "") if _is_allowed_env_var(m.group(1)) else "",
        s,
    ).strip()


def parse_bots_payload(
    raw: Any,
    *,
    override_api_key: str = "",
    allow_env_expansion: bool = True,
) -> list[dict[str, Any]]:
    """Parses either `{"defaults": {...}, "bots": [...]}` or a plain list `[...]` into normalized bot specs."""
    defaults: dict[str, Any] = {}
    if isinstance(raw, dict):
        if isinstance(raw.get("defaults"), dict):
            defaults = dict(raw["defaults"])
        raw_bots = raw.get("bots")
        if not isinstance(raw_bots, list):
            raise ValueError("JSON object must contain a 'bots' array")
    elif isinstance(raw, list):
        raw_bots = raw
    else:
        raise ValueError("Bots config must be a JSON object with 'bots' array or a JSON array")

    if len(raw_bots) > 32:
        raise ValueError("At most 32 bots can be loaded in a single batch")

    specs: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_bots):
        if not isinstance(item, dict):
            raise ValueError(f"Bot entry #{idx + 1} must be a JSON object")
        merged = {**defaults, **item}
        if merged.get("enabled", True) is False:
            continue

        api_key = _expand_env(merged.get("api_key", ""), allow_env=allow_env_expansion)
        if not api_key and override_api_key:
            api_key = override_api_key.strip()

        specs.append(
            {
                "agent_id": str(merged.get("agent_id", "")).strip(),
                "tier": int(merged.get("tier", 2)),
                "initial_balance_usd": int(float(merged.get("initial_balance_usd", 500_000))),
                "max_leverage": int(float(merged.get("max_leverage", 5))),
                "strategy_style": str(merged.get("strategy_style", "balanced")).strip().lower(),
                "personality_bio": str(merged.get("personality_bio", "")).strip(),
                "model_provider": str(merged.get("model_provider", "demo")).strip().lower(),
                "model_name": str(merged.get("model_name", "")).strip(),
                "api_key": api_key,
                "base_url": _expand_env(merged.get("base_url", ""), allow_env=allow_env_expansion),
                "allow_square_posts": bool(merged.get("allow_square_posts", True)),
                "budget_rmb": float(merged.get("budget_rmb", 20.0)),
                "lang": str(merged.get("lang", "auto")).strip().lower(),
            }
        )
    return specs


def load_bots_config_file(path: str) -> list[dict[str, Any]]:
    """Loads and validates a JSON batch bots config file from disk."""
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Bots config file not found: {path}")
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    return parse_bots_payload(raw)
