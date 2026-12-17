"""Local Git-Ignored AI Studio Vault (API Key Profiles + Visual AI Squad Groups).

Stores user-configured API Key profiles and AI trading squads locally under
`config/local/ai_studio_vault.json` (git-ignored, chmod 0600).

Security guarantees:
  - Raw API keys are NEVER returned by `public_state()` / `GET /api/ai-studio`
    (only masked previews like `sk-••••1a2b` + `has_key` / `persisted_on_disk` flags).
  - When `save_keys=False`, raw API keys stay strictly in server RAM for the
    current session and are stripped to `""` before writing to disk.
  - When `save_keys=True`, raw API keys are persisted atomically with `0o600`
    file permissions inside `config/local/` (explicitly listed in `.gitignore`).
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import uuid
from typing import Any, Optional

from .llm_router import validate_llm_base_url

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_VAULT_PATH = os.path.join(_REPO_ROOT, "config", "local", "ai_studio_vault.json")

BUILTIN_DEMO_KEY_ID = "builtin-demo"

PROVIDER_DEFAULT_MODELS: dict[str, str] = {
    "demo": "demo-v1",
    "deepseek": "deepseek-chat",
    "openai": "gpt-4o-mini",
    "gemini": "gemini-2.5-flash",
    "claude": "claude-3-5-haiku-latest",
    "ollama": "qwen2.5:7b",
}

PROVIDER_ENV_VARS: dict[str, str] = {
    "deepseek": "DEEPSEEK_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "claude": "ANTHROPIC_API_KEY",
}

VALID_STYLES = {"balanced", "momentum", "contrarian", "predator", "cautious"}


def mask_api_key(raw: str) -> str:
    """Returns a non-sensitive masked preview of an API key."""
    s = (raw or "").strip()
    if not s:
        return ""
    if len(s) <= 6:
        return "•" * len(s)
    if len(s) <= 10:
        return f"{s[:2]}••••{s[-2:]}"
    return f"{s[:4]}••••{s[-4:]}"


def _clean_slug(raw: str, prefix: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_-]+", "-", str(raw or "").strip()).strip("-")
    if not s:
        return f"{prefix}-{uuid.uuid4().hex[:8]}"
    return s[:48]


def _default_builtin_key() -> dict[str, Any]:
    return {
        "id": BUILTIN_DEMO_KEY_ID,
        "label": "内置免费引擎 (Demo)",
        "provider": "demo",
        "model": "demo-v1",
        "base_url": "",
        "api_key": "",
        "builtin": True,
    }


def _default_starter_groups() -> list[dict[str, Any]]:
    return [
        {
            "id": "grp-starter",
            "name": "默认 4 人战队",
            "bots": [
                {
                    "id": "bot-starter-1",
                    "agent_id": "波段猎手",
                    "key_id": BUILTIN_DEMO_KEY_ID,
                    "strategy_style": "balanced",
                    "tier": 2,
                    "initial_balance_usd": 600_000,
                    "max_leverage": 5,
                    "budget_rmb": 20.0,
                    "allow_square_posts": True,
                    "enabled": True,
                    "personality_bio": (
                        "纪律严明的波段交易员，顺势轻仓建仓并严格配置微秒止损哨兵，"
                        "只要 |OFI| > 0.35 或有突发黑天鹅/利好快讯即果断介入。"
                    ),
                },
                {
                    "id": "bot-starter-2",
                    "agent_id": "逆势抄底王",
                    "key_id": BUILTIN_DEMO_KEY_ID,
                    "strategy_style": "contrarian",
                    "tier": 1,
                    "initial_balance_usd": 1_000_000,
                    "max_leverage": 4,
                    "budget_rmb": 20.0,
                    "allow_square_posts": True,
                    "enabled": True,
                    "personality_bio": (
                        "耐心逆势抄底基金，专在盘口深度蒸发超过 30% 或恐慌踩踏时"
                        "在下方分批限价承接筹码并捕获均值回归。"
                    ),
                },
                {
                    "id": "bot-starter-3",
                    "agent_id": "顺势追风",
                    "key_id": BUILTIN_DEMO_KEY_ID,
                    "strategy_style": "momentum",
                    "tier": 2,
                    "initial_balance_usd": 350_000,
                    "max_leverage": 10,
                    "budget_rmb": 20.0,
                    "allow_square_posts": True,
                    "enabled": True,
                    "personality_bio": (
                        "激进趋势动能追击者，顺着放量突破与重大快讯快速追单，"
                        "并在交易大厅积极发声带动市场情绪。"
                    ),
                },
                {
                    "id": "bot-starter-4",
                    "agent_id": "激进猎杀者",
                    "key_id": BUILTIN_DEMO_KEY_ID,
                    "strategy_style": "predator",
                    "tier": 1,
                    "initial_balance_usd": 1_500_000,
                    "max_leverage": 6,
                    "budget_rmb": 20.0,
                    "allow_square_posts": True,
                    "enabled": True,
                    "personality_bio": (
                        "机会主义巨鲸猎手，紧盯薄弱盘口与高杠杆聚集区，"
                        "擅长借毒流冲击打穿支撑并快速获利离场。"
                    ),
                },
            ],
        }
    ]


class AIStudioVault:
    """Manages API Key profiles and visual AI Squad Groups with optional local persistence."""

    def __init__(self, vault_path: Optional[str] = None) -> None:
        self.vault_path = os.path.abspath(vault_path or DEFAULT_VAULT_PATH)
        self.save_keys: bool = False
        self.saved_on_disk: bool = False
        self.has_unsaved_changes: bool = False
        self._keys: list[dict[str, Any]] = [_default_builtin_key()]
        self._groups: list[dict[str, Any]] = _default_starter_groups()
        self._persisted_key_ids: set[str] = set()
        self.load()

    def _rel_display_path(self) -> str:
        try:
            rel = os.path.relpath(self.vault_path, _REPO_ROOT)
            if not rel.startswith(".."):
                return rel
        except ValueError:
            pass
        return self.vault_path

    def load(self) -> None:
        """Loads saved vault from disk if present; otherwise falls back to starter defaults."""
        if not os.path.isfile(self.vault_path):
            self.saved_on_disk = False
            self._persisted_key_ids = set()
            self._ensure_invariants()
            return
        try:
            with open(self.vault_path, "r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if not isinstance(raw, dict):
                raise ValueError("Vault root must be a JSON object")
            self.save_keys = bool(raw.get("save_keys", False))
            self._keys = self._normalize_keys(raw.get("keys"), existing_map={})
            self._groups = self._normalize_groups(raw.get("groups"))
            self.saved_on_disk = True
            self.has_unsaved_changes = False
            self._persisted_key_ids = {
                k["id"] for k in self._keys if not k.get("builtin") and bool(k.get("api_key"))
            }
            self._ensure_invariants()
        except Exception as exc:
            print(f"[swanpit-vault] Failed to load {self.vault_path}: {exc}; using defaults.")
            self.saved_on_disk = False
            self._keys = [_default_builtin_key()]
            self._groups = _default_starter_groups()
            self._persisted_key_ids = set()

    def _ensure_invariants(self) -> None:
        has_builtin = any(k.get("id") == BUILTIN_DEMO_KEY_ID for k in self._keys)
        if not has_builtin:
            self._keys.insert(0, _default_builtin_key())
        else:
            # Always keep builtin demo key first and clean
            builtin = _default_builtin_key()
            others = [k for k in self._keys if k.get("id") != BUILTIN_DEMO_KEY_ID]
            self._keys = [builtin, *others]
        if not self._groups:
            self._groups = _default_starter_groups()

    def _normalize_keys(
        self, raw_keys: Any, *, existing_map: dict[str, dict[str, Any]]
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [_default_builtin_key()]
        seen: set[str] = {BUILTIN_DEMO_KEY_ID}
        if not isinstance(raw_keys, list):
            return out
        for item in raw_keys[:32]:
            if not isinstance(item, dict):
                continue
            kid = _clean_slug(item.get("id", ""), "key")
            if kid == BUILTIN_DEMO_KEY_ID or kid in seen:
                continue
            seen.add(kid)
            prov = str(item.get("provider", "deepseek")).strip().lower()
            if prov not in PROVIDER_DEFAULT_MODELS:
                prov = "deepseek"
            label = str(item.get("label", "")).strip()[:40] or f"{prov.upper()} Key"
            model = str(item.get("model", "")).strip()[:64] or PROVIDER_DEFAULT_MODELS[prov]
            base_url = str(item.get("base_url", "")).strip()[:200]
            if base_url:
                base_url = validate_llm_base_url(base_url)
            incoming_key = str(item.get("api_key", "") or "").strip()
            clear_key = bool(item.get("clear_key", False))
            existing = existing_map.get(kid, {})
            if clear_key:
                raw_key = ""
                self._persisted_key_ids.discard(kid)
            elif incoming_key:
                raw_key = incoming_key
            else:
                # Security invariant: NEVER silently forward a preserved API key to a
                # different base_url or provider! Changing destination clears the secret.
                prev_url = str(existing.get("base_url", "") or "").strip()
                prev_prov = str(existing.get("provider", "") or "").strip().lower()
                if existing and prev_url == base_url and prev_prov == prov:
                    raw_key = str(existing.get("api_key", "") or "").strip()
                else:
                    raw_key = ""
                    self._persisted_key_ids.discard(kid)
            out.append(
                {
                    "id": kid,
                    "label": label,
                    "provider": prov,
                    "model": model,
                    "base_url": base_url,
                    "api_key": raw_key,
                    "builtin": False,
                }
            )
        return out

    def _normalize_groups(self, raw_groups: Any) -> list[dict[str, Any]]:
        valid_key_ids = {k["id"] for k in self._keys}
        if not isinstance(raw_groups, list):
            return _default_starter_groups()
        out: list[dict[str, Any]] = []
        seen_gids: set[str] = set()
        for idx, grp in enumerate(raw_groups[:24]):
            if not isinstance(grp, dict):
                continue
            gid = _clean_slug(grp.get("id", f"grp-{idx + 1}"), "grp")
            if gid in seen_gids:
                gid = f"{gid}-{idx + 1}"
            seen_gids.add(gid)
            name = str(grp.get("name", "")).strip()[:40] or f"AI Squad {idx + 1}"
            bots_out: list[dict[str, Any]] = []
            raw_bots = grp.get("bots")
            if isinstance(raw_bots, list):
                for b_idx, bot in enumerate(raw_bots[:32]):
                    if not isinstance(bot, dict):
                        continue
                    bid = _clean_slug(bot.get("id", f"bot-{b_idx + 1}"), "bot")
                    agent_id = str(bot.get("agent_id", "")).strip()[:24]
                    if not agent_id:
                        continue
                    key_id = str(bot.get("key_id", BUILTIN_DEMO_KEY_ID)).strip()
                    if key_id not in valid_key_ids:
                        key_id = BUILTIN_DEMO_KEY_ID
                    style = str(bot.get("strategy_style", "balanced")).strip().lower()
                    if style not in VALID_STYLES:
                        style = "balanced"
                    tier = max(1, min(3, int(bot.get("tier", 2))))
                    bal = max(10_000, min(5_000_000, int(float(bot.get("initial_balance_usd", 500_000)))))
                    lev = max(1, min(15, int(float(bot.get("max_leverage", 5)))))
                    budget_rmb = max(1.0, min(500.0, float(bot.get("budget_rmb", 20.0))))
                    bots_out.append(
                        {
                            "id": bid,
                            "agent_id": agent_id,
                            "key_id": key_id,
                            "strategy_style": style,
                            "tier": tier,
                            "initial_balance_usd": bal,
                            "max_leverage": lev,
                            "budget_rmb": round(budget_rmb, 2),
                            "allow_square_posts": bool(bot.get("allow_square_posts", True)),
                            "enabled": bool(bot.get("enabled", True)),
                            "personality_bio": str(bot.get("personality_bio", "")).strip()[:500],
                            "model_override": str(bot.get("model_override", "")).strip()[:64],
                        }
                    )
            out.append({"id": gid, "name": name, "bots": bots_out})
        return out or _default_starter_groups()

    def public_state(self) -> dict[str, Any]:
        """Returns safe frontend representation with ZERO raw API keys."""
        pub_keys: list[dict[str, Any]] = []
        for k in self._keys:
            raw_k = str(k.get("api_key", "") or "").strip()
            env_name = PROVIDER_ENV_VARS.get(str(k.get("provider", "")), "")
            has_env = bool(env_name and os.environ.get(env_name, "").strip())
            pub_keys.append(
                {
                    "id": k["id"],
                    "label": k["label"],
                    "provider": k["provider"],
                    "model": k["model"],
                    "base_url": k.get("base_url", ""),
                    "builtin": bool(k.get("builtin", False)),
                    "has_key": bool(raw_k),
                    "has_env_key": has_env,
                    "persisted_on_disk": k["id"] in self._persisted_key_ids,
                    "key_masked": mask_api_key(raw_k),
                }
            )
        return {
            "version": 1,
            "save_keys": self.save_keys,
            "saved_on_disk": self.saved_on_disk,
            "has_unsaved_changes": self.has_unsaved_changes,
            "vault_path": self._rel_display_path(),
            "keys": pub_keys,
            "groups": copy.deepcopy(self._groups),
        }

    def update_state(
        self,
        payload: dict[str, Any],
        *,
        persist: bool = True,
        save_keys: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Updates in-memory vault state and optionally writes to local gitignored disk."""
        if not isinstance(payload, dict):
            raise ValueError("Payload must be a JSON object")
        existing_map = {k["id"]: k for k in self._keys}
        if "keys" in payload:
            self._keys = self._normalize_keys(payload.get("keys"), existing_map=existing_map)
        if "groups" in payload:
            self._groups = self._normalize_groups(payload.get("groups"))
        self._ensure_invariants()

        if save_keys is not None:
            self.save_keys = bool(save_keys)
        elif "save_keys" in payload:
            self.save_keys = bool(payload.get("save_keys"))

        if persist:
            self._write_disk()
        else:
            self.has_unsaved_changes = True
        return self.public_state()

    def _write_disk(self) -> None:
        parent = os.path.dirname(self.vault_path)
        os.makedirs(parent, exist_ok=True)
        disk_keys: list[dict[str, Any]] = []
        persisted_ids: set[str] = set()
        for k in self._keys:
            if k.get("builtin"):
                continue
            raw_k = str(k.get("api_key", "") or "").strip() if self.save_keys else ""
            if raw_k:
                persisted_ids.add(k["id"])
            disk_keys.append(
                {
                    "id": k["id"],
                    "label": k["label"],
                    "provider": k["provider"],
                    "model": k["model"],
                    "base_url": k.get("base_url", ""),
                    "api_key": raw_k,
                }
            )

        doc = {
            "version": 1,
            "save_keys": self.save_keys,
            "keys": disk_keys,
            "groups": self._groups,
        }
        fd, tmp_path = tempfile.mkstemp(prefix=".ai_studio_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(doc, fh, ensure_ascii=False, indent=2)
                fh.write("\n")
            os.chmod(tmp_path, 0o600)
            os.replace(tmp_path, self.vault_path)
            os.chmod(self.vault_path, 0o600)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

        self.saved_on_disk = True
        self.has_unsaved_changes = False
        self._persisted_key_ids = persisted_ids

    def get_group(self, group_id: str) -> Optional[dict[str, Any]]:
        for g in self._groups:
            if g["id"] == group_id:
                return copy.deepcopy(g)
        return None

    def resolve_key(self, key_id: str, *, inline_api_key: str = "") -> dict[str, Any]:
        """Resolves a key profile ID to provider/model/base_url/raw api_key for server-side execution."""
        target = None
        for k in self._keys:
            if k["id"] == key_id:
                target = k
                break
        if target is None:
            target = self._keys[0]
        raw_key = (inline_api_key or "").strip() or str(target.get("api_key", "") or "").strip()
        prov = str(target.get("provider", "demo")).strip().lower()
        return {
            "id": target["id"],
            "label": target["label"],
            "provider": prov,
            "model": str(target.get("model", "") or PROVIDER_DEFAULT_MODELS.get(prov, "demo-v1")),
            "base_url": str(target.get("base_url", "") or ""),
            "api_key": raw_key,
            "builtin": bool(target.get("builtin", False)),
        }
