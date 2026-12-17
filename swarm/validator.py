"""Strict JSON schema validator & sanitizer for LLM trading agent outputs."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any, Optional

from .client.wire import MMRegimeMode, RATE_SCALE
from .personas.catalog import PersonaSpec

_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL | re.IGNORECASE)

_REGIME_NAME_MAP: dict[str, MMRegimeMode] = {
    "NORMAL": MMRegimeMode.Normal,
    "DEFENSIVE_WIDEN": MMRegimeMode.DefensiveWiden,
    "PULL_ALL_BIDS": MMRegimeMode.PullAllBids,
    "PULL_ALL": MMRegimeMode.PullAll,
    "AGGRESSIVE_UNWIND": MMRegimeMode.AggressiveUnwind,
}


@dataclass(slots=True)
class ValidatedMMParams:
    regime_mode: MMRegimeMode = MMRegimeMode.Normal
    base_spread_bps_x100: int = 800
    spread_mult_ppm: int = RATE_SCALE
    inventory_skew_gamma_ppm: int = 150_000
    depth_scale_ppm: int = RATE_SCALE
    toxicity_threshold_ppm: int = 600_000


@dataclass(slots=True)
class ValidatedAction:
    action_type: str = "hold"  # hold | market | limit | cancel_all | mm_control
    side: str = "buy"          # buy | sell
    size_pct: float = 0.0      # clamped [0.0, 1.0]
    price_offset_bps: int = 0  # clamped [-500, +500]
    reduce_only: bool = False
    mm_params: Optional[ValidatedMMParams] = None


@dataclass(slots=True)
class ValidatedGuardrail:
    enabled: bool = True
    stop_loss_tick: int = 0
    take_profit_tick: int = 0
    panic_drop_bps_1s: int = 0
    pull_if_spread_bps_gt: int = 0
    exit_ratio_ppm: int = RATE_SCALE


@dataclass(slots=True)
class ValidatedDecision:
    thought: str                         # PRIVATE ONLY — never broadcast to peer agents
    social_post: str                     # PUBLIC — safe for Market Square
    sentiment: float                     # clamped [-1.0, +1.0]
    action: ValidatedAction
    guardrail: Optional[ValidatedGuardrail] = None
    parse_error: str = ""


def _safe_float(val: Any, default: float, lo: float, hi: float) -> float:
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        return max(lo, min(hi, f))
    except (TypeError, ValueError):
        return default


def _safe_int(val: Any, default: int, lo: int, hi: int) -> int:
    try:
        f = float(val)
        if not math.isfinite(f):
            return default
        v = int(round(f))
        return max(lo, min(hi, v))
    except (TypeError, ValueError, OverflowError):
        return default


def _extract_json_dict(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    m = _FENCE_RE.search(text)
    if m:
        text = m.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    obj = json.loads(text)
    if not isinstance(obj, dict):
        raise ValueError("Top-level LLM output must be a JSON object")
    return obj


def validate_decision(raw_text: str, persona: PersonaSpec) -> ValidatedDecision:
    """Parses and strictly validates an agent JSON decision; safe fallback to hold on errors."""
    try:
        data = _extract_json_dict(raw_text)
    except Exception as exc:
        return ValidatedDecision(
            thought=f"[Validator fallback: {exc}]",
            social_post="",
            sentiment=0.0,
            action=ValidatedAction(action_type="hold"),
            guardrail=None,
            parse_error=str(exc),
        )

    thought = str(data.get("thought", "")).strip()[:600]
    social_post = str(data.get("social_post", "")).strip()[:240]
    sentiment = _safe_float(data.get("sentiment", 0.0), 0.0, -1.0, 1.0)

    raw_act = data.get("action")
    action = ValidatedAction()
    if isinstance(raw_act, dict):
        atype = str(raw_act.get("type", "hold")).strip().lower()
        if atype not in ("hold", "market", "limit", "cancel_all", "mm_control"):
            atype = "hold"
        if atype == "mm_control" and not persona.can_control_mm:
            atype = "hold"

        side = str(raw_act.get("side", "buy")).strip().lower()
        if side not in ("buy", "sell"):
            side = "buy"

        action.action_type = atype
        action.side = side
        action.size_pct = _safe_float(raw_act.get("size_pct", 0.0), 0.0, 0.0, 1.0)
        action.price_offset_bps = _safe_int(raw_act.get("price_offset_bps", 0), 0, -500, 500)
        action.reduce_only = bool(raw_act.get("reduce_only", False))

        if atype == "mm_control" and persona.can_control_mm:
            raw_mm = raw_act.get("mm_params") if isinstance(raw_act.get("mm_params"), dict) else {}
            mode_str = str(raw_mm.get("regime_mode", "NORMAL")).strip().upper()
            regime = _REGIME_NAME_MAP.get(mode_str, MMRegimeMode.Normal)
            base_sp = _safe_float(raw_mm.get("base_spread_bps", 8.0), 8.0, 2.0, 200.0)
            sp_mult = _safe_float(raw_mm.get("spread_mult", 1.0), 1.0, 0.5, 10.0)
            gamma = _safe_float(raw_mm.get("gamma", 0.15), 0.15, 0.01, 2.0)
            dscale = _safe_float(raw_mm.get("depth_scale", 1.0), 1.0, 0.0, 3.0)
            tox = _safe_float(raw_mm.get("toxicity_threshold", 0.60), 0.60, 0.15, 0.98)
            action.mm_params = ValidatedMMParams(
                regime_mode=regime,
                base_spread_bps_x100=int(round(base_sp * 100)),
                spread_mult_ppm=int(round(sp_mult * RATE_SCALE)),
                inventory_skew_gamma_ppm=int(round(gamma * RATE_SCALE)),
                depth_scale_ppm=int(round(dscale * RATE_SCALE)),
                toxicity_threshold_ppm=int(round(tox * RATE_SCALE)),
            )

    guardrail: Optional[ValidatedGuardrail] = None
    raw_gr = data.get("guardrail")
    if isinstance(raw_gr, dict) and raw_gr:
        sl = _safe_int(raw_gr.get("stop_loss_tick", 0), 0, 0, 100_000_000)
        tp = _safe_int(raw_gr.get("take_profit_tick", 0), 0, 0, 100_000_000)
        pdrop = _safe_int(raw_gr.get("panic_drop_bps_1s", 0), 0, 0, 5_000)
        pull_sp = _safe_int(raw_gr.get("pull_if_spread_bps_gt", 0), 0, 0, 5_000)
        ex_ratio = _safe_float(raw_gr.get("exit_ratio", 1.0), 1.0, 0.0, 1.0)
        if sl > 0 or tp > 0 or pdrop > 0 or pull_sp > 0:
            guardrail = ValidatedGuardrail(
                enabled=True,
                stop_loss_tick=sl,
                take_profit_tick=tp,
                panic_drop_bps_1s=pdrop,
                pull_if_spread_bps_gt=pull_sp,
                exit_ratio_ppm=int(round(ex_ratio * RATE_SCALE)),
            )

    return ValidatedDecision(
        thought=thought,
        social_post=social_post,
        sentiment=sentiment,
        action=action,
        guardrail=guardrail,
    )
