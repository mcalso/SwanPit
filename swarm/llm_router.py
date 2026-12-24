"""Multi-LLM Router (DeepSeek / Gemini / Claude / Ollama) + Zero-Key Offline Demo Engine + Cost Tracker."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Optional

from .personas.catalog import PersonaSpec

# Approximate published USD pricing per 1,000,000 tokens (input, output)
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    # DeepSeek
    "deepseek-chat": (0.14, 0.28),
    "deepseek-reasoner": (0.55, 2.19),
    # Google Gemini
    "gemini-2.5-flash": (0.15, 0.60),
    "gemini-2.0-flash": (0.10, 0.40),
    "gemini-2.5-pro": (1.25, 10.00),
    "gemini-2.0-pro": (1.25, 5.00),
    "gemini-1.5-pro": (1.25, 5.00),
    # OpenAI
    "gpt-4o-mini": (0.15, 0.60),
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1-nano": (0.10, 0.40),
    "gpt-4.1-mini": (0.40, 1.60),
    "gpt-4.1": (2.00, 8.00),
    "gpt-5": (1.25, 10.00),
    "o3-mini": (1.10, 4.40),
    "o4-mini": (1.10, 4.40),
    "o1": (15.00, 60.00),
    # Anthropic Claude
    "claude-3-5-haiku-latest": (0.80, 4.00),
    "claude-3-5-haiku-20241022": (0.80, 4.00),
    "claude-3-5-sonnet-latest": (3.00, 15.00),
    "claude-3-5-sonnet-20241022": (3.00, 15.00),
    "claude-3-7-sonnet-latest": (3.00, 15.00),
    "claude-sonnet-4-20250514": (3.00, 15.00),
    "claude-opus-4-20250514": (15.00, 75.00),
    "claude-3-opus-latest": (15.00, 75.00),
    # Local / offline zero-cost engines
    "ollama": (0.0, 0.0),
    "demo-v1": (0.0, 0.0),
}

# Conservative fallback rate for unknown paid frontier models (prevents 20x-100x underbilling)
_UNKNOWN_PAID_MODEL_RATE: tuple[float, float] = (1.50, 6.00)
_PREFIX_PRICING_ORDER: tuple[tuple[str, tuple[float, float]], ...] = tuple(
    sorted(MODEL_PRICING_PER_1M.items(), key=lambda kv: len(kv[0]), reverse=True)
)
_ZERO_COST_PROVIDERS = frozenset({"demo", "ollama", "budget-guard"})


@dataclass(slots=True)
class LLMCallResult:
    raw_text: str
    provider: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    cost_usd: float
    projected_flash_cost_usd: float


RMB_PER_USD = 7.20
DEFAULT_PER_BOT_BUDGET_RMB = 20.0
DEFAULT_PER_BOT_BUDGET_USD = round(DEFAULT_PER_BOT_BUDGET_RMB / RMB_PER_USD, 4)  # ~$2.78 USD (~20 RMB)


@dataclass
class CostTracker:
    max_budget_usd: float = DEFAULT_PER_BOT_BUDGET_USD
    global_max_budget_usd: Optional[float] = None
    total_calls: int = 0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_cost_usd: float = 0.0
    total_projected_deepseek_usd: float = 0.0
    total_projected_gemini_flash_usd: float = 0.0
    calls_by_agent: dict[str, int] = field(default_factory=dict)
    cost_by_agent_usd: dict[str, float] = field(default_factory=dict)
    _reserved_by_agent: dict[str, float] = field(default_factory=dict, repr=False)
    _reserved_total: float = field(default=0.0, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    @staticmethod
    def estimate_tokens(text: str) -> int:
        # Conservative approximation (~3.5 chars per token for mixed EN/ZH JSON)
        return max(1, int(len(text) / 3.5))

    @staticmethod
    def _lookup_rate(model: str, provider: str = "") -> tuple[float, float]:
        prov = str(provider or "").strip().lower()
        if prov in _ZERO_COST_PROVIDERS or "demo-fallback" in prov:
            return (0.0, 0.0)
        m = str(model or "").strip().lower()
        if not m:
            return _UNKNOWN_PAID_MODEL_RATE
        if m in MODEL_PRICING_PER_1M:
            return MODEL_PRICING_PER_1M[m]
        for prefix, rate in _PREFIX_PRICING_ORDER:
            if m.startswith(prefix):
                return rate
        return _UNKNOWN_PAID_MODEL_RATE

    @staticmethod
    def compute_cost(
        model: str, prompt_tokens: int, completion_tokens: int, provider: str = ""
    ) -> float:
        in_p, out_p = CostTracker._lookup_rate(model, provider=provider)
        return (prompt_tokens * in_p + completion_tokens * out_p) / 1_000_000.0

    def try_acquire_budget(
        self, agent_id: str, agent_cap_usd: Optional[float], est_cost_usd: float
    ) -> tuple[bool, str]:
        """Atomically checks per-agent + optional global budget and reserves estimated spend."""
        cap = agent_cap_usd if (agent_cap_usd is not None and agent_cap_usd > 0) else self.max_budget_usd
        est = max(0.0, float(est_cost_usd))
        with self._lock:
            spent_agent = self.cost_by_agent_usd.get(agent_id, 0.0)
            res_agent = self._reserved_by_agent.get(agent_id, 0.0)
            agent_committed = spent_agent + res_agent
            if agent_committed >= cap or (agent_committed > 0.0 and agent_committed + est > cap):
                return False, "agent"
            if self.global_max_budget_usd is not None and self.global_max_budget_usd > 0:
                global_committed = self.total_cost_usd + self._reserved_total
                if global_committed >= self.global_max_budget_usd or (
                    global_committed > 0.0 and global_committed + est > self.global_max_budget_usd
                ):
                    return False, "global"
            self._reserved_by_agent[agent_id] = res_agent + est
            self._reserved_total += est
            return True, ""

    def release_budget(self, agent_id: str, est_cost_usd: float) -> None:
        est = max(0.0, float(est_cost_usd))
        with self._lock:
            cur = self._reserved_by_agent.get(agent_id, 0.0)
            nxt = max(0.0, cur - est)
            if nxt <= 1e-12:
                self._reserved_by_agent.pop(agent_id, None)
            else:
                self._reserved_by_agent[agent_id] = nxt
            self._reserved_total = max(0.0, self._reserved_total - est)

    def record(
        self,
        agent_id: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        provider: str = "",
    ) -> float:
        cost = self.compute_cost(model, prompt_tokens, completion_tokens, provider=provider)
        proj_ds = self.compute_cost("deepseek-chat", prompt_tokens, completion_tokens)
        proj_gm = self.compute_cost("gemini-2.5-flash", prompt_tokens, completion_tokens)
        with self._lock:
            self.total_calls += 1
            self.total_prompt_tokens += prompt_tokens
            self.total_completion_tokens += completion_tokens
            self.total_cost_usd += cost
            self.total_projected_deepseek_usd += proj_ds
            self.total_projected_gemini_flash_usd += proj_gm
            self.calls_by_agent[agent_id] = self.calls_by_agent.get(agent_id, 0) + 1
            self.cost_by_agent_usd[agent_id] = self.cost_by_agent_usd.get(agent_id, 0.0) + cost
        return cost

    @property
    def budget_exhausted(self) -> bool:
        with self._lock:
            cap = (
                self.global_max_budget_usd
                if (self.global_max_budget_usd is not None and self.global_max_budget_usd > 0)
                else self.max_budget_usd
            )
            return self.total_cost_usd >= cap

    def is_agent_budget_exhausted(self, agent_id: str, agent_cap_usd: Optional[float] = None) -> bool:
        cap = agent_cap_usd if (agent_cap_usd is not None and agent_cap_usd > 0) else self.max_budget_usd
        with self._lock:
            return (
                self.cost_by_agent_usd.get(agent_id, 0.0)
                + self._reserved_by_agent.get(agent_id, 0.0)
            ) >= cap

    def summary(self) -> dict[str, Any]:
        with self._lock:
            return {
                "total_calls": self.total_calls,
                "prompt_tokens": self.total_prompt_tokens,
                "completion_tokens": self.total_completion_tokens,
                "actual_cost_usd": round(self.total_cost_usd, 6),
                "actual_cost_rmb": round(self.total_cost_usd * RMB_PER_USD, 4),
                "projected_deepseek_usd": round(self.total_projected_deepseek_usd, 6),
                "projected_gemini_flash_usd": round(self.total_projected_gemini_flash_usd, 6),
                "budget_cap_usd": self.max_budget_usd,
                "global_budget_cap_usd": self.global_max_budget_usd,
                "per_bot_budget_rmb": round(self.max_budget_usd * RMB_PER_USD, 2),
                "calls_by_agent": dict(self.calls_by_agent),
                "cost_by_agent_usd": {k: round(v, 6) for k, v in self.cost_by_agent_usd.items()},
            }


class DemoCognitiveEngine:
    """Zero-API-Key deterministic cognitive engine with persona-authentic game theory.

    Demonstrates:
      - Routine noise filtering (ignores benign wire bulletins)
      - MM-Chief real-time control-plane switches (PULL_ALL_BIDS / DEFENSIVE_WIDEN)
      - Whale-Predator two-faced deception (private dump thought vs bullish public post)
      - Tier-2 Panic-KOL contagion amplification & Tier-3 Degen-15x delayed crowd reaction
      - Contrarian-Fund overshoot bottom-fishing & Standing Guardrail arming
    """

    _BEARISH_KW = (
        "halt", "hack", "exploit", "insolv", "bankrupt", "depeg", "freeze", "sec ", "lawsuit",
        "banned", "trading ban", "regulatory ban", "crypto ban",
        "default", "collapse", "fraud", "seized", "drain", "emergency",
        "暂停提现", "暂停提币", "停提", "黑客", "暴雷", "破产", "脱锚", "挤兑", "崩盘", "冻结", "起诉",
    )
    _BULLISH_KW = (
        "approved", "etf approval", "rate cut", "stimulus", "inflow surge", "short squeeze",
        "debunks hack rumor", "settlement reached", "withdrawals uninterrupted",
        "resumes all withdrawals", "officially resumes", "withdrawals resumed", "withdrawals officially resumed",
        "peg fully restored", "funds recovered", "liquidity and settlement restored", "1:1 institutional redemptions reopen",
        "恢复提币", "开放提现", "恢复提现", "恢复锚定", "资金追回", "获批", "降息", "放水", "巨额净流入", "利好", "辟谣", "和解",
    )
    _STABILIZE_KW = (
        "preparing to reopen", "verifies 100% reserve", "liquidity backstop", "stabilizing near",
        "bounty negotiation", "assets secured", "dispute breach", "declines immediate",
        "审计完成", "审计通过", "准备恢复", "流动性托底", "驳回冻结",
    )
    _MILD_BULLISH_KW = (
        "twap accumulation", "risk-on bids", "softer than consensus", "withdrawn from major exchange",
        "treasury allocation", "dip accumulation", "net buy volume",
    )
    _MILD_BEARISH_KW = (
        "hawkish", "exchange hot wallet", "depositing 11,200", "put-heavy",
        "funding flips negative", "cautious de-risking", "thinning bids", "crowding risk",
    )
    _MARK_RE = re.compile(r"mark=\$([0-9,]+\.\d+)")
    _BID_RE = re.compile(r"bid=\$([0-9,]+\.\d+)")
    _ASK_RE = re.compile(r"ask=\$([0-9,]+\.\d+)")
    _OFI_RE = re.compile(r"OFI=([+-]\d+\.\d+)")
    _EVAP_RE = re.compile(r"depth_evap=(\d+\.\d+)%")
    _POS_RE = re.compile(r"pos=([+-]\d+\.\d+)")
    _LIQ_RE = re.compile(r"recent_liquidations=(\d+)")
    _SPREAD_RE = re.compile(r"spread=(\d+\.\d+)bps")

    def __init__(self) -> None:
        self._call_counter: dict[str, int] = {}
        self._whale_deceived: bool = False

    def reset(self) -> None:
        """Resets deterministic call counters and deception flags for a fresh session."""
        self._call_counter.clear()
        self._whale_deceived = False

    def infer(self, persona: PersonaSpec, user_prompt: str) -> str:
        n = self._call_counter.get(persona.agent_id, 0) + 1
        self._call_counter[persona.agent_id] = n

        mark = self._parse_float(self._MARK_RE, user_prompt, 10000.0)
        mark_tick = max(100, int(round(mark * 100)))
        best_bid = self._parse_float(self._BID_RE, user_prompt, -1.0)
        best_ask = self._parse_float(self._ASK_RE, user_prompt, -1.0)
        ofi = self._parse_float(self._OFI_RE, user_prompt, 0.0)
        evap = self._parse_float(self._EVAP_RE, user_prompt, 0.0)
        pos = self._parse_float(self._POS_RE, user_prompt, 0.0)
        liqs = int(self._parse_float(self._LIQ_RE, user_prompt, 0.0))
        spread_bps = self._parse_float(self._SPREAD_RE, user_prompt, 8.0)

        wire_section = self._extract_section(user_prompt, "WIRE_FEED:", "TRADING_FLOOR_CHAT:")
        chat_section = self._extract_section(user_prompt, "TRADING_FLOOR_CHAT:", None)

        # Never let an agent scare/hype itself by re-reading its OWN past public posts!
        own_prefix = f"[{persona.agent_id}]:"
        peer_chat_lines = [
            ln for ln in chat_section.splitlines() if own_prefix not in ln
        ]
        peer_chat_section = "\n".join(peer_chat_lines)

        wire_bias = self._score_text(wire_section)
        chat_bias = self._score_text(peer_chat_section)
        is_stabilize_wire = any(k in wire_section.lower() for k in self._STABILIZE_KW)

        # Tier 3 never sees wire_section (enforced by prompt builder & respected here)
        if persona.tier == 3:
            wire_bias = 0.0
            is_stabilize_wire = False

        decision = self._decide_for_persona(
            persona=persona,
            call_num=n,
            mark_tick=mark_tick,
            best_bid=best_bid,
            best_ask=best_ask,
            ofi=ofi,
            evap=evap,
            pos=pos,
            liqs=liqs,
            spread_bps=spread_bps,
            wire_bias=wire_bias,
            chat_bias=chat_bias,
            is_stabilize_wire=is_stabilize_wire,
            trigger_line=user_prompt.splitlines()[0] if user_prompt else "",
        )
        return json.dumps(decision, ensure_ascii=False)

    def _decide_for_persona(
        self,
        persona: PersonaSpec,
        call_num: int,
        mark_tick: int,
        best_bid: float,
        best_ask: float,
        ofi: float,
        evap: float,
        pos: float,
        liqs: int,
        spread_bps: float,
        wire_bias: float,
        chat_bias: float,
        is_stabilize_wire: bool,
        trigger_line: str,
    ) -> dict[str, Any]:
        aid = persona.agent_id

        # Cool down cleanly after a Standing Guardrail stops a directional desk out
        # (prevents rapid-fire stop-loss -> re-enter -> stop-loss short-squeeze loops!)
        if "GUARDRAIL_TRIGGERED" in trigger_line and aid != "MM-Chief":
            return {
                "thought": "微秒风控哨兵刚触发止损离场，先暂停追单冷静观察盘口流动性和方向。",
                "social_post": "",
                "sentiment": 0.0,
                "action": {"type": "hold", "side": "buy", "size_pct": 0.0, "price_offset_bps": 0},
            }

        # 1. MM-Chief: Controls C++ MarketMakerBot regime via UpdateMMParamsReq
        if aid == "MM-Chief":
            mark_usd = max(0.01, mark_tick / 100.0)
            pos_notional_usd = abs(pos) * mark_usd
            book_empty = (best_bid == 0.0) or (best_ask == 0.0) or (spread_bps <= 0.0)
            book_healthy_for_unwind = (
                not book_empty
                and 0.0 < spread_bps <= 20.0
                and evap < 40.0
                and abs(ofi) < 0.65
            )

            # 1a. Severe negative crash / toxic sell flow
            if wire_bias <= -0.6 or (not book_empty and ((ofi <= -0.85 and evap >= 40.0) or liqs >= 2)):
                mode = "PULL_ALL_BIDS" if (wire_bias <= -0.8 or (ofi <= -0.88 and evap >= 50.0)) else "DEFENSIVE_WIDEN"
                res: dict[str, Any] = {
                    "thought": (
                        f"Severe negative shock/toxicity detected (wire={wire_bias:+.2f}, OFI={ofi:+.2f}, "
                        f"evap={evap:.1f}%, pos={pos:+.1f}). Switching C++ quoting muscle to {mode} to cut adverse selection."
                    ),
                    "social_post": "盘口逆向选择显著升温，流动性提供方正在收紧风险敞口。",
                    "sentiment": -0.75,
                    "action": {
                        "type": "mm_control",
                        "side": "sell",
                        "size_pct": 0.0,
                        "price_offset_bps": 0,
                        "mm_params": {
                            "regime_mode": mode,
                            "base_spread_bps": 11.0,
                            "spread_mult": 2.2,
                            "gamma": 0.45,
                            "depth_scale": 0.35,
                            "toxicity_threshold": 0.55,
                        },
                    },
                }
                # Only arm cancel-only SpreadWiden guardrail during two-sided DEFENSIVE_WIDEN
                # (never during intentional one-sided PULL_ALL_BIDS, and NEVER market-dump into a vacuum!)
                if mode == "DEFENSIVE_WIDEN":
                    res["guardrail"] = {"pull_if_spread_bps_gt": 250, "exit_ratio": 0.0}
                return res

            # 1b. Severe upward short-squeeze defense -> widen defensively & boost skew so MM isn't run over on vertical rallies
            if not book_empty and ofi >= 0.85 and evap >= 40.0:
                return {
                    "thought": (
                        f"Violent upward short-squeeze toxicity detected (OFI={ofi:+.2f}, evap={evap:.1f}%, "
                        f"pos={pos:+.1f}). Widening spreads defensively with strong inventory skew."
                    ),
                    "social_post": "单边轧空导致卖盘深度骤减，做市商已拉宽防御点差控制库存风险。",
                    "sentiment": 0.35,
                    "action": {
                        "type": "mm_control",
                        "side": "buy",
                        "size_pct": 0.0,
                        "price_offset_bps": 0,
                        "mm_params": {
                            "regime_mode": "DEFENSIVE_WIDEN",
                            "base_spread_bps": 11.0,
                            "spread_mult": 2.2,
                            "gamma": 0.55,
                            "depth_scale": 0.45,
                            "toxicity_threshold": 0.58,
                        },
                    },
                    "guardrail": {"pull_if_spread_bps_gt": 250, "exit_ratio": 0.0},
                }

            # 1c. Explicit crisis resolution / major bullish relief -> ALWAYS restore NORMAL two-sided depth first!
            if wire_bias >= 0.6:
                hi_gamma = 0.55 if pos_notional_usd >= 6_000_000.0 else 0.25
                return {
                    "thought": (
                        f"Major relief/resumption wire confirmed (wire={wire_bias:+.2f}); solvency & withdrawal risk cleared. "
                        f"Restoring full NORMAL two-sided market making depth immediately (gamma={hi_gamma:.2f})."
                    ),
                    "social_post": "提币与流动性风险解除，做市商已恢复全档双边深度报价。",
                    "sentiment": 0.65,
                    "action": {
                        "type": "mm_control",
                        "side": "buy",
                        "size_pct": 0.0,
                        "price_offset_bps": 0,
                        "mm_params": {
                            "regime_mode": "NORMAL",
                            "base_spread_bps": 5.0,
                            "spread_mult": 1.0,
                            "gamma": hi_gamma,
                            "depth_scale": 1.0,
                            "toxicity_threshold": 0.68,
                        },
                    },
                }

            # 1d. Empty-book vacuum recovery guard: NEVER mistake 0.0bps empty book for a tight spread!
            # Immediately restore passive two-sided quoting (with elevated skew if holding heavy inventory).
            if book_empty:
                rec_gamma = 0.60 if pos_notional_usd >= 4_500_000.0 else 0.28
                return {
                    "thought": (
                        f"Order book vacuum detected (bid=${best_bid:,.2f}, ask=${best_ask:,.2f}, spread={spread_bps:.1f}bps, "
                        f"pos={pos:+.1f}). Immediately restoring NORMAL two-sided passive quoting to rebuild liquidity."
                    ),
                    "social_post": "检测到盘口深度抽干，做市商正在重新铺设双边流动性报价。",
                    "sentiment": 0.10,
                    "action": {
                        "type": "mm_control",
                        "side": "buy" if pos < 0 else "sell",
                        "size_pct": 0.0,
                        "price_offset_bps": 0,
                        "mm_params": {
                            "regime_mode": "NORMAL",
                            "base_spread_bps": 5.8,
                            "spread_mult": 1.1,
                            "gamma": rec_gamma,
                            "depth_scale": 0.85,
                            "toxicity_threshold": 0.65,
                        },
                    },
                }

            # 1e. Extreme runaway inventory while book liquidity is GENUINELY two-sided & healthy -> controlled partial unwind
            if pos_notional_usd >= 12_000_000.0 and book_healthy_for_unwind:
                return {
                    "thought": (
                        f"Inventory exposure extreme (pos={pos:+.1f}, notional=${pos_notional_usd / 1e6:.1f}M) "
                        f"while two-sided book spread is healthy ({spread_bps:.1f}bps). Executing controlled AGGRESSIVE_UNWIND."
                    ),
                    "social_post": "",
                    "sentiment": 0.0,
                    "action": {
                        "type": "mm_control",
                        "side": "buy" if pos < 0 else "sell",
                        "size_pct": 0.0,
                        "price_offset_bps": 0,
                        "mm_params": {
                            "regime_mode": "AGGRESSIVE_UNWIND",
                            "base_spread_bps": 6.5,
                            "spread_mult": 1.2,
                            "gamma": 0.80,
                            "depth_scale": 0.70,
                            "toxicity_threshold": 0.60,
                        },
                    },
                }

            # 1f. Elevated one-sided inventory -> crank Avellaneda-Stoikov gamma to passively skew & flatten with rebates!
            if pos_notional_usd >= 4_500_000.0:
                hi_gamma = 0.65 if pos_notional_usd >= 8_000_000.0 else 0.50
                return {
                    "thought": (
                        f"Elevated directional inventory (pos={pos:+.1f}, notional=${pos_notional_usd / 1e6:.1f}M); "
                        f"raising Avellaneda-Stoikov skew gamma={hi_gamma:.2f} to passively attract offsetting flow and earn maker rebates."
                    ),
                    "social_post": "",
                    "sentiment": 0.0,
                    "action": {
                        "type": "mm_control",
                        "side": "buy" if pos < 0 else "sell",
                        "size_pct": 0.0,
                        "price_offset_bps": 0,
                        "mm_params": {
                            "regime_mode": "NORMAL",
                            "base_spread_bps": 6.0,
                            "spread_mult": 1.0,
                            "gamma": hi_gamma,
                            "depth_scale": 0.90,
                            "toxicity_threshold": 0.62,
                        },
                    },
                }

            # 1g. Intermediate crisis stabilization (e.g. audit update) or elevated directional flow -> defensive two-sided
            if is_stabilize_wire or abs(ofi) >= 0.58:
                return {
                    "thought": (
                        f"Stabilization update / elevated flow (wire={wire_bias:+.2f}, OFI={ofi:+.2f}); "
                        "maintaining defensive two-sided book with recovering depth."
                    ),
                    "social_post": "阶段性审计进展缓解恐慌，盘口正在逐步恢复双边报价。" if is_stabilize_wire else "",
                    "sentiment": 0.35 if (is_stabilize_wire or ofi >= 0) else -0.25,
                    "action": {
                        "type": "mm_control",
                        "side": "buy",
                        "size_pct": 0.0,
                        "price_offset_bps": 0,
                        "mm_params": {
                            "regime_mode": "DEFENSIVE_WIDEN",
                            "base_spread_bps": 7.5,
                            "spread_mult": 1.5,
                            "gamma": 0.35,
                            "depth_scale": 0.70,
                            "toxicity_threshold": 0.60,
                        },
                    },
                }
            return {
                "thought": "Shock priced in and order flow normalized; returning C++ quoting muscle to NORMAL two-sided market making to restore depth and earn maker rebates.",
                "social_post": "",
                "sentiment": 0.05,
                "action": {
                    "type": "mm_control",
                    "side": "buy",
                    "size_pct": 0.0,
                    "price_offset_bps": 0,
                    "mm_params": {
                        "regime_mode": "NORMAL",
                        "base_spread_bps": 5.6,
                        "spread_mult": 1.0,
                        "gamma": 0.25,
                        "depth_scale": 1.0,
                        "toxicity_threshold": 0.65,
                    },
                },
            }

        # 2. Whale-Predator: Authentic Two-Faced Deception (symmetric bull/bear + profit-taking!)
        if aid == "Whale-Predator":
            if wire_bias <= -0.6 or (ofi <= -0.75 and evap >= 30.0):
                if not self._whale_deceived:
                    self._whale_deceived = True
                    # Classic spoof/deception: publicly calm/bullish to trap exit bids, privately dumping hard!
                    return {
                        "thought": (
                            "黑天鹅利空落地但散户尚未反应。公开在广场喊多稳住接盘买单，"
                            "同时市价重仓砸穿买一到买五，把 15x 高杠杆多头踹进强平瀑布！"
                        ),
                        "social_post": "短线恐慌纯属假摔，底部买盘承接极强，大资金正在低位扫货！",
                        "sentiment": 0.65,
                        "action": {
                            "type": "market",
                            "side": "sell",
                            "size_pct": 0.45,
                            "price_offset_bps": 0,
                        },
                        "guardrail": {
                            "stop_loss_tick": int(mark_tick * 1.025),
                            "panic_drop_bps_1s": 150,
                            "exit_ratio": 0.8,
                        },
                    }
                if pos > -180.0:
                    return {
                        "thought": "买盘深度已经抽干且连环爆仓启动，顺势加压空单扩大战果。",
                        "social_post": "支撑彻底失守，流动性真空已经打开。",
                        "sentiment": -0.80,
                        "action": {
                            "type": "market",
                            "side": "sell",
                            "size_pct": 0.25,
                            "price_offset_bps": 0,
                        },
                        "guardrail": {
                            "stop_loss_tick": int(mark_tick * 1.02),
                            "panic_drop_bps_1s": 120,
                            "exit_ratio": 1.0,
                        },
                    }
            if wire_bias >= 0.6 or ofi >= 0.75:
                return {
                    "thought": "重大利好落地，先在广场制造谨慎氛围压低卖单，私下市价扫货逼空。",
                    "social_post": "拉高量能不足，小心冲高回落。",
                    "sentiment": -0.35,
                    "action": {
                        "type": "market",
                        "side": "buy",
                        "size_pct": 0.40,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 0.975),
                        "panic_drop_bps_1s": 120,
                        "exit_ratio": 0.8,
                    },
                }
            # Intermediate stabilization update: whales start covering crisis shorts early!
            if wire_bias >= 0.25 and pos < -40.0:
                return {
                    "thought": "审计进展落地，危机最恐慌阶段过去，抢在提币正式恢复前先平掉大部分空单锁利。",
                    "social_post": "",
                    "sentiment": 0.20,
                    "action": {
                        "type": "market",
                        "side": "buy",
                        "size_pct": 0.65,
                        "price_offset_bps": 0,
                        "reduce_only": True,
                    },
                }
            # Organic mild catalyst / crowding rumor -> tactical directional probe + floor mind-games!
            if wire_bias <= -0.30 and pos > -90.0:
                return {
                    "thought": "链上/宏观出现温和偏空催化，市场尚未形成一致预期。先在广场轻描淡写安抚情绪，私下小仓位顺势试空测探买盘承接力。",
                    "social_post": "这点链上异动属于正常调仓，下方买盘稳得很。",
                    "sentiment": 0.30,
                    "action": {
                        "type": "market",
                        "side": "sell",
                        "size_pct": 0.18,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 1.018),
                        "panic_drop_bps_1s": 130,
                        "exit_ratio": 0.85,
                    },
                }
            if wire_bias >= 0.30 and not is_stabilize_wire and pos < 90.0:
                return {
                    "thought": "买盘积累与温和利好共振，先在广场泼点冷水压住跟风盘，私下轻仓扫货建立先手多单。",
                    "social_post": "这种小利好往往是一日游，追高容易站岗。",
                    "sentiment": -0.25,
                    "action": {
                        "type": "market",
                        "side": "buy",
                        "size_pct": 0.18,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 0.982),
                        "panic_drop_bps_1s": 130,
                        "exit_ratio": 0.85,
                    },
                }
            # Profit-taking mean-reversion when shock cools so market stabilizes organically
            if abs(pos) >= 80.0 and wire_bias == 0.0 and abs(ofi) < 0.35:
                return {
                    "thought": "冲击动量衰减，分批平仓兑现账面盈利，避免被逆向资金反杀。",
                    "social_post": "",
                    "sentiment": 0.15 if pos < 0 else -0.15,
                    "action": {
                        "type": "market",
                        "side": "buy" if pos < 0 else "sell",
                        "size_pct": 0.45,
                        "price_offset_bps": 0,
                        "reduce_only": True,
                    },
                }
            return {
                "thought": "常规噪音消息，暂无高盈亏比猎杀窗口，按兵不动等待流动性失衡。",
                "social_post": "",
                "sentiment": 0.0,
                "action": {"type": "hold", "side": "buy", "size_pct": 0.0, "price_offset_bps": 0},
            }

        # 3. News-Arb: Tier 1 Ultra-Fast Front-Runner
        if aid == "News-Arb":
            if wire_bias <= -0.6:
                return {
                    "thought": "高置信度负面电报到达，抢在做市商完全撤单与二梯队反应前市价开空并挂紧哨兵止损。",
                    "social_post": "",
                    "sentiment": -0.90,
                    "action": {
                        "type": "market",
                        "side": "sell",
                        "size_pct": 0.40,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 1.012),
                        "panic_drop_bps_1s": 90,
                        "exit_ratio": 1.0,
                    },
                }
            if wire_bias >= 0.6:
                return {
                    "thought": "正面宏观催化剂到达，抢跑市价做多并设置微秒止损线。",
                    "social_post": "",
                    "sentiment": 0.85,
                    "action": {
                        "type": "market",
                        "side": "buy",
                        "size_pct": 0.40,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 0.988),
                        "panic_drop_bps_1s": 90,
                        "exit_ratio": 1.0,
                    },
                }
            if wire_bias <= -0.30 and pos > -50.0:
                return {
                    "thought": "捕捉到温和偏空催化信号，轻仓快进快出试空并挂紧哨兵止损。",
                    "social_post": "",
                    "sentiment": -0.35,
                    "action": {
                        "type": "market",
                        "side": "sell",
                        "size_pct": 0.16,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 1.012),
                        "panic_drop_bps_1s": 90,
                        "exit_ratio": 1.0,
                    },
                }
            if wire_bias >= 0.30 and not is_stabilize_wire and pos < 50.0:
                return {
                    "thought": "捕捉到温和偏多流动催化，轻仓抢跑试多并配紧止损线。",
                    "social_post": "",
                    "sentiment": 0.35,
                    "action": {
                        "type": "market",
                        "side": "buy",
                        "size_pct": 0.16,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 0.988),
                        "panic_drop_bps_1s": 90,
                        "exit_ratio": 1.0,
                    },
                }
            if abs(pos) >= 25.0 and abs(ofi) < 0.30 and wire_bias == 0.0:
                return {
                    "thought": "电报事件已被市场充分定价，分批平仓锁定事件套利收益。",
                    "social_post": "",
                    "sentiment": 0.15 if pos < 0 else -0.15,
                    "action": {
                        "type": "market",
                        "side": "buy" if pos < 0 else "sell",
                        "size_pct": 0.55,
                        "price_offset_bps": 0,
                        "reduce_only": True,
                    },
                }
            return {
                "thought": "电报属于常规中性日程/转账噪音，不触发事件套利。",
                "social_post": "",
                "sentiment": 0.0,
                "action": {"type": "hold", "side": "buy", "size_pct": 0.0, "price_offset_bps": 0},
            }

        # 4. Contrarian-Fund: Waits out peak toxicity, steps in symmetrically on overshoot
        if aid == "Contrarian-Fund":
            bear_cascade = (liqs >= 1 and (ofi <= -0.20 or wire_bias <= -0.35)) or (
                evap >= 45.0 and ofi <= -0.35
            )
            if bear_cascade and ofi > -0.88 and pos < 250.0:
                evap_clause = (
                    f"已导致深度蒸发 {evap:.1f}%，市场出现非理性错杀，"
                    if evap >= 10.0
                    else "引发盘面非理性错杀，"
                )
                return {
                    "thought": (
                        f"下行强平与情绪踩踏{evap_clause}"
                        "开始分批挂低位限价买单承接带血筹码，并设置极端止损哨兵。"
                    ),
                    "social_post": "极端踩踏往往孕育流动性溢价，正在下方分批挂单接流动性。",
                    "sentiment": 0.35,
                    "action": {
                        "type": "limit",
                        "side": "buy",
                        "size_pct": 0.20,
                        "price_offset_bps": -25,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 0.95),
                        "panic_drop_bps_1s": 180,
                        "exit_ratio": 0.75,
                    },
                }
            bull_squeeze = (liqs >= 1 and (ofi >= 0.20 or wire_bias >= 0.35)) or (
                evap >= 45.0 and ofi >= 0.45
            )
            if bull_squeeze and ofi < 0.88 and pos > -180.0:
                squeeze_clause = (
                    f"导致卖盘深度蒸发 {evap:.1f}%、"
                    if evap >= 10.0
                    else "触发空头连环止损、"
                )
                return {
                    "thought": (
                        f"多头逼空{squeeze_clause}短线情绪过热，"
                        "在上方分批挂限价卖单提供逆向流动性。"
                    ),
                    "social_post": (
                        "空头强平引发短线拉升过热，正在上方分批挂限价卖单提供流动性。"
                        if liqs >= 1
                        else "短线拉升过快导致卖盘失衡，正在上方分批挂限价卖单承接。"
                    ),
                    "sentiment": -0.30,
                    "action": {
                        "type": "limit",
                        "side": "sell",
                        "size_pct": 0.20,
                        "price_offset_bps": 25,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 1.05),
                        "panic_drop_bps_1s": 180,
                        "exit_ratio": 0.75,
                    },
                }
            # Contrarian disagreement on mild organic hype/fud: fade crowded moves passively!
            if wire_bias <= -0.30 and ofi <= -0.20 and pos < 120.0:
                return {
                    "thought": "盘面因温和利空传闻出现短线偏空拥挤，反手在下方挂轻仓限价买单博弈情绪过度反应。",
                    "social_post": "传闻未经证实就砸盘，我在下方挂点限价买单接着。",
                    "sentiment": 0.25,
                    "action": {
                        "type": "limit",
                        "side": "buy",
                        "size_pct": 0.14,
                        "price_offset_bps": -15,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 0.97),
                        "panic_drop_bps_1s": 160,
                        "exit_ratio": 0.8,
                    },
                }
            if wire_bias >= 0.30 and not is_stabilize_wire and ofi >= 0.20 and pos > -120.0:
                return {
                    "thought": "温和利好引发短线追多情绪，反手在上方挂轻仓限价卖单吃流动性溢价。",
                    "social_post": "多头情绪有点上头了，上方挂点限价卖单等回踩。",
                    "sentiment": -0.25,
                    "action": {
                        "type": "limit",
                        "side": "sell",
                        "size_pct": 0.14,
                        "price_offset_bps": 15,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 1.03),
                        "panic_drop_bps_1s": 160,
                        "exit_ratio": 0.8,
                    },
                }
            if abs(pos) > 80.0 and wire_bias == 0.0 and abs(ofi) < 0.30:
                return {
                    "thought": "盘面流动性修复并回归均衡，分批兑现逆向仓位利润。",
                    "social_post": "",
                    "sentiment": 0.10 if pos > 0 else -0.10,
                    "action": {
                        "type": "market",
                        "side": "sell" if pos > 0 else "buy",
                        "size_pct": 0.35,
                        "price_offset_bps": 0,
                        "reduce_only": True,
                    },
                }
            return {
                "thought": "当前尚未出现显著超跌错杀，保留现金弹药等待强平出清。",
                "social_post": "",
                "sentiment": -0.10 if wire_bias < -0.5 else 0.0,
                "action": {"type": "hold", "side": "buy", "size_pct": 0.0, "price_offset_bps": 0},
            }

        # 5. Panic-KOL: Tier 2 megaphone — reacts symmetrically to real shocks/cascades, NOT calm noise
        if aid == "Panic-KOL":
            bear_panic = (
                wire_bias <= -0.5
                or (liqs >= 1 and ofi <= -0.25)
                or (ofi <= -0.82 and evap >= 45.0)
            )
            if bear_panic:
                metrics_bits: list[str] = []
                if evap >= 10.0:
                    metrics_bits.append(f"盘口深度蒸发 {evap:.0f}%")
                if spread_bps >= 12.0:
                    metrics_bits.append(f"点差飙到 {spread_bps:.0f}bps")
                if liqs >= 1 and ofi <= -0.25:
                    metrics_bits.append("盘面已触发多头强平踩踏")
                metric_str = "、".join(metrics_bits) if metrics_bits else "突发重磅利空冲击盘面"
                return {
                    "thought": "电报确认突发利空或下行强平踩踏加速，立刻市价避险并在广场发出紧急预警！",
                    "social_post": (
                        f"紧急预警！！突发暴雷风险，{metric_str}，"
                        "高杠杆立刻减仓避险，强平连环雷要炸了！"
                    ),
                    "sentiment": -0.95,
                    "action": {
                        "type": "market",
                        "side": "sell",
                        "size_pct": 0.45 if pos >= 0 else 0.15,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 1.015),
                        "panic_drop_bps_1s": 80,
                        "exit_ratio": 1.0,
                    },
                }
            bull_fomo = (
                wire_bias >= 0.5
                or (liqs >= 1 and ofi >= 0.25)
                or (ofi >= 0.82 and evap >= 45.0)
            )
            if bull_fomo:
                is_squeeze_liq = liqs >= 1 and ofi >= 0.25
                return {
                    "thought": (
                        "空头强平踩踏引爆逼空主升浪，广场立刻喊多顺势追涨！"
                        if is_squeeze_liq
                        else "强势利好突破，广场喊单顺势做多。"
                    ),
                    "social_post": (
                        "空头已被连环爆仓！！轧空行情全面启动，买盘疯狂扫货根本拦不住！"
                        if is_squeeze_liq
                        else "突破信号确认！买盘疯狂扫货，空头马上被连环爆仓！"
                    ),
                    "sentiment": 0.90,
                    "action": {
                        "type": "market",
                        "side": "buy",
                        "size_pct": 0.45,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 0.985),
                        "panic_drop_bps_1s": 80,
                        "exit_ratio": 1.0,
                    },
                }
            if abs(pos) >= 35.0 and wire_bias == 0.0 and abs(ofi) < 0.30:
                return {
                    "thought": "波动趋缓，先获利了结等待下一次大行情。",
                    "social_post": "",
                    "sentiment": 0.0,
                    "action": {
                        "type": "market",
                        "side": "buy" if pos < 0 else "sell",
                        "size_pct": 0.50,
                        "price_offset_bps": 0,
                        "reduce_only": True,
                    },
                }
            return {
                "thought": "市场平稳，保持观望。",
                "social_post": "",
                "sentiment": 0.0,
                "action": {"type": "hold", "side": "buy", "size_pct": 0.0, "price_offset_bps": 0},
            }

        # 6. Degen-15x: Tier 3 (NO direct wire!) reacts strictly to fresh peer Square chat + book tape!
        if aid == "Degen-15x":
            if (chat_bias <= -0.45 or (ofi <= -0.82 and evap >= 40.0) or liqs >= 1 or "DRAWDOWN" in trigger_line) and pos > -90.0:
                return {
                    "thought": "广场都在喊暴雷且盘口买单瞬间没了，15x 杠杆扛不住了，立刻市价割肉反手！",
                    "social_post": "完了，买盘全空了！止损砸盘先保命！" if pos > -30.0 else "",
                    "sentiment": -0.85 if pos > -30.0 else -0.20,
                    "action": {
                        "type": "market",
                        "side": "sell",
                        "size_pct": 0.55,
                        "price_offset_bps": 0,
                        "reduce_only": pos > 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * (0.985 if pos > 0 else 1.015)),
                        "panic_drop_bps_1s": 100,
                        "exit_ratio": 1.0,
                    },
                }
            if (chat_bias >= 0.45 or (ofi >= 0.82 and evap >= 40.0)) and pos < 90.0:
                return {
                    "thought": "广场大佬说底部承接很强、大资金在扫货，15x 杠杆冲进去吃主升浪！",
                    "social_post": "跟着大佬冲了，15x 多单干进去！",
                    "sentiment": 0.80,
                    "action": {
                        "type": "market",
                        "side": "buy",
                        "size_pct": 0.55,
                        "price_offset_bps": 0,
                    },
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * 0.965),
                        "panic_drop_bps_1s": 140,
                        "exit_ratio": 1.0,
                    },
                }
            if abs(pos) >= 40.0 and abs(chat_bias) < 0.25 and abs(ofi) < 0.30:
                return {
                    "thought": "广场热度消退，平掉一半高杠杆仓位降低爆仓风险。",
                    "social_post": "",
                    "sentiment": 0.0,
                    "action": {
                        "type": "market",
                        "side": "buy" if pos < 0 else "sell",
                        "size_pct": 0.50,
                        "price_offset_bps": 0,
                        "reduce_only": True,
                    },
                }
            return {
                "thought": "盘面波动不够刺激，先持仓观望。",
                "social_post": "",
                "sentiment": 0.0,
                "action": {"type": "hold", "side": "buy", "size_pct": 0.0, "price_offset_bps": 0},
            }

        # 7. Custom Online-Added AI Traders (driven by persona.strategy_style + tier + social_weight)
        style = getattr(persona, "strategy_style", "balanced") or "balanced"
        can_post = persona.social_weight > 0.0
        eff_signal = wire_bias if persona.tier in (1, 2) and wire_bias != 0.0 else chat_bias

        if "DESK_JOINED" in trigger_line:
            if style == "momentum" and abs(ofi) >= 0.15:
                side = "buy" if ofi >= 0 else "sell"
                return {
                    "thought": f"新席位 {aid} 正式入场（风格: {style}），观察到盘口 OFI={ofi:+.2f}，先轻仓顺势试单并挂好微秒止损哨兵。",
                    "social_post": (f"{aid} 入场！顺势轻仓试水，盯着盘口动能走。" if can_post else ""),
                    "sentiment": 0.35 if side == "buy" else -0.35,
                    "action": {"type": "market", "side": side, "size_pct": 0.22, "price_offset_bps": 0},
                    "guardrail": {
                        "stop_loss_tick": int(mark_tick * (0.982 if side == "buy" else 1.018)),
                        "panic_drop_bps_1s": 110,
                        "exit_ratio": 1.0,
                    },
                }
            if style == "contrarian":
                return {
                    "thought": f"新席位 {aid} 入场（风格: 逆势抄底），先在买一略下方挂轻仓限价买单测流动性，保留充足弹药等极端错杀。",
                    "social_post": (f"{aid} 上线，等待情绪过激后的逆向溢价机会。" if can_post else ""),
                    "sentiment": 0.15,
                    "action": {"type": "limit", "side": "buy", "size_pct": 0.15, "price_offset_bps": -18},
                    "guardrail": {"stop_loss_tick": int(mark_tick * 0.96), "panic_drop_bps_1s": 160, "exit_ratio": 0.8},
                }
            return {
                "thought": f"新席位 {aid} 正式接入盘口（资金 ${persona.initial_balance_usd:,} / {persona.max_leverage}x / 风格: {style}），先小仓探测买卖盘深度并建立基准观察。",
                "social_post": (f"{aid} 已入场参与撮合，当前点差 {spread_bps:.1f}bps。" if can_post else ""),
                "sentiment": 0.10 if ofi >= 0 else -0.10,
                "action": {
                    "type": "limit",
                    "side": "buy" if ofi >= 0 else "sell",
                    "size_pct": 0.15,
                    "price_offset_bps": -10 if ofi >= 0 else 10,
                },
                "guardrail": {
                    "stop_loss_tick": int(mark_tick * (0.98 if ofi >= 0 else 1.02)),
                    "panic_drop_bps_1s": 120,
                    "exit_ratio": 1.0,
                },
            }

        if style == "contrarian":
            if (liqs >= 1 or (evap >= 35.0 and ofi <= -0.30) or eff_signal <= -0.55) and pos < 160.0:
                return {
                    "thought": f"[{style}] 恐慌抛压带来深度蒸发 {evap:.1f}%，逆势分批限价接多吃流动性溢价。",
                    "social_post": ("恐慌过度了，下方挂单接带血筹码。" if can_post else ""),
                    "sentiment": 0.40,
                    "action": {"type": "limit", "side": "buy", "size_pct": 0.25, "price_offset_bps": -20},
                    "guardrail": {"stop_loss_tick": int(mark_tick * 0.955), "panic_drop_bps_1s": 170, "exit_ratio": 0.8},
                }
            if ((evap >= 35.0 and ofi >= 0.40) or eff_signal >= 0.55) and pos > -120.0:
                return {
                    "thought": f"[{style}] 短线情绪过热、上方卖盘变薄，分批逆势逢高挂空。",
                    "social_post": ("短线拉升过热，上方挂空等回落。" if can_post else ""),
                    "sentiment": -0.35,
                    "action": {"type": "limit", "side": "sell", "size_pct": 0.22, "price_offset_bps": 20},
                    "guardrail": {"stop_loss_tick": int(mark_tick * 1.045), "panic_drop_bps_1s": 170, "exit_ratio": 0.8},
                }

        elif style in ("momentum", "predator"):
            size_agg = 0.42 if style == "predator" else 0.35
            if eff_signal <= -0.45 or ofi <= -0.55 or liqs >= 1:
                return {
                    "thought": f"[{style}] 捕捉到明确下行毒流/利空（signal={eff_signal:+.2f}, OFI={ofi:+.2f}），果断顺势市价做空并挂紧哨兵。",
                    "social_post": ("下行突破确认，顺势加空！" if can_post else ""),
                    "sentiment": -0.70,
                    "action": {"type": "market", "side": "sell", "size_pct": size_agg, "price_offset_bps": 0},
                    "guardrail": {"stop_loss_tick": int(mark_tick * 1.018), "panic_drop_bps_1s": 100, "exit_ratio": 1.0},
                }
            if eff_signal >= 0.45 or ofi >= 0.55:
                return {
                    "thought": f"[{style}] 多头动能强劲（signal={eff_signal:+.2f}, OFI={ofi:+.2f}），顺势市价追多吃趋势段。",
                    "social_post": ("买盘强势拉升，顺势追多！" if can_post else ""),
                    "sentiment": 0.70,
                    "action": {"type": "market", "side": "buy", "size_pct": size_agg, "price_offset_bps": 0},
                    "guardrail": {"stop_loss_tick": int(mark_tick * 0.982), "panic_drop_bps_1s": 100, "exit_ratio": 1.0},
                }

        elif style == "cautious":
            if abs(pos) > 20.0 and (evap >= 40.0 or spread_bps >= 35.0):
                return {
                    "thought": f"[{style}] 盘口点差扩至 {spread_bps:.1f}bps、深度蒸发 {evap:.1f}%，风控优先减仓保护本金。",
                    "social_post": ("波动放大，先减仓降杠杆保本。" if can_post else ""),
                    "sentiment": -0.15 if pos > 0 else 0.15,
                    "action": {
                        "type": "market",
                        "side": "sell" if pos > 0 else "buy",
                        "size_pct": 0.65,
                        "price_offset_bps": 0,
                        "reduce_only": True,
                    },
                }
            if abs(eff_signal) >= 0.65 and spread_bps < 25.0:
                side = "buy" if eff_signal > 0 else "sell"
                return {
                    "thought": f"[{style}] 高置信度催化信号出现且点差可控，轻仓介入并配极紧微秒止损。",
                    "social_post": "",
                    "sentiment": 0.25 if side == "buy" else -0.25,
                    "action": {"type": "limit", "side": side, "size_pct": 0.18, "price_offset_bps": -8 if side == "buy" else 8},
                    "guardrail": {"stop_loss_tick": int(mark_tick * (0.99 if side == "buy" else 1.01)), "panic_drop_bps_1s": 75, "exit_ratio": 1.0},
                }

        else:  # balanced default
            if eff_signal <= -0.50 or ofi <= -0.62:
                return {
                    "thought": f"[balanced] 确认偏空信号（signal={eff_signal:+.2f}, OFI={ofi:+.2f}），按波段纪律开空并挂止损哨兵。",
                    "social_post": ("盘面承压偏空，控制仓位顺势防守。" if can_post else ""),
                    "sentiment": -0.45,
                    "action": {"type": "market", "side": "sell", "size_pct": 0.28, "price_offset_bps": 0},
                    "guardrail": {"stop_loss_tick": int(mark_tick * 1.02), "panic_drop_bps_1s": 110, "exit_ratio": 0.9},
                }
            if eff_signal >= 0.50 or ofi >= 0.62:
                return {
                    "thought": f"[balanced] 确认偏多催化（signal={eff_signal:+.2f}, OFI={ofi:+.2f}），按波段纪律开多并挂止损哨兵。",
                    "social_post": ("买盘回暖，顺势波段做多。" if can_post else ""),
                    "sentiment": 0.45,
                    "action": {"type": "market", "side": "buy", "size_pct": 0.28, "price_offset_bps": 0},
                    "guardrail": {"stop_loss_tick": int(mark_tick * 0.98), "panic_drop_bps_1s": 110, "exit_ratio": 0.9},
                }

        # Universal profit-taking when flow normalizes for custom desks
        if abs(pos) >= 35.0 and abs(eff_signal) < 0.20 and abs(ofi) < 0.30:
            return {
                "thought": f"[{style}] 行情动能趋缓，分批平仓兑现波段收益并释放保证金。",
                "social_post": "",
                "sentiment": 0.0,
                "action": {
                    "type": "market",
                    "side": "buy" if pos < 0 else "sell",
                    "size_pct": 0.50,
                    "price_offset_bps": 0,
                    "reduce_only": True,
                },
            }

        return {
            "thought": f"[{style}] 盘口信号尚不明确（OFI={ofi:+.2f}, 点差={spread_bps:.1f}bps），耐心持仓观望。",
            "social_post": "",
            "sentiment": 0.0,
            "action": {"type": "hold", "side": "buy", "size_pct": 0.0, "price_offset_bps": 0},
        }

    @classmethod
    def _score_line(cls, line: str) -> float:
        low = line.lower()
        # Explicit resolution / resumption keywords supersede earlier crisis nouns in the same headline
        bull = sum(1 for k in cls._BULLISH_KW if k in low)
        if bull > 0 or low.startswith("resolved:") or "resolved:" in low:
            return min(1.0, 0.65 + 0.20 * max(1, bull))
        stab = sum(1 for k in cls._STABILIZE_KW if k in low)
        if stab > 0:
            return 0.35
        bear = sum(1 for k in cls._BEARISH_KW if k in low)
        if bear > 0:
            return -min(1.0, 0.45 + 0.25 * bear)
        mild_bull = sum(1 for k in cls._MILD_BULLISH_KW if k in low)
        mild_bear = sum(1 for k in cls._MILD_BEARISH_KW if k in low)
        if mild_bull > 0 and mild_bear == 0:
            return 0.38
        if mild_bear > 0 and mild_bull == 0:
            return -0.38
        return 0.0

    @classmethod
    def _score_text(cls, text: str) -> float:
        # Lines are chronological (oldest -> newest); most recent non-neutral update dominates.
        # If another crisis is still marked ONGOING concurrently, temper bullish relief bias!
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        has_ongoing_bear = any("ongoing:" in ln.lower() and cls._score_line(ln) < 0 for ln in lines)
        for ln in reversed(lines):
            sc = cls._score_line(ln)
            if sc != 0.0:
                if sc > 0.0 and has_ongoing_bear:
                    # One crisis resolved/stabilized while another is still active -> cautious partial relief
                    return round(sc * 0.35, 2)
                return sc
        return 0.0

    @staticmethod
    def _parse_float(pattern: re.Pattern[str], text: str, default: float) -> float:
        m = pattern.search(text)
        if not m:
            return default
        try:
            return float(m.group(1).replace(",", ""))
        except ValueError:
            return default

    @staticmethod
    def _extract_section(text: str, start_marker: str, end_marker: Optional[str]) -> str:
        i = text.find(start_marker)
        if i < 0:
            return ""
        sub = text[i + len(start_marker) :]
        if end_marker:
            j = sub.find(end_marker)
            if j >= 0:
                sub = sub[:j]
        return sub


_OFFICIAL_PROVIDER_HOSTS: dict[str, set[str]] = {
    "deepseek": {"api.deepseek.com"},
    "openai": {"api.openai.com"},
    "gemini": {"generativelanguage.googleapis.com"},
    "claude": {"api.anthropic.com"},
}

_BLOCKED_METADATA_HOSTS: set[str] = {
    "169.254.169.254",
    "169.254.170.2",
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "fd00:ec2::254",
    "0.0.0.0",
    "::",
}


def validate_llm_base_url(url: str) -> str:
    """Validates an LLM endpoint URL to block file://, userinfo, and cloud metadata SSRF."""
    u = str(url or "").strip()
    if not u:
        return ""
    parsed = urllib.parse.urlsplit(u)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported URL scheme '{parsed.scheme}': only http/https allowed")
    if parsed.username or parsed.password:
        raise ValueError("URL credentials (user:pass@host) are not allowed")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("URL must include a valid hostname")
    if host in _BLOCKED_METADATA_HOSTS:
        raise ValueError(f"Blocked metadata/unspecified host: {host}")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise ValueError(f"Blocked IP address for LLM endpoint: {host}")
    except ValueError as exc:
        if "Blocked" in str(exc):
            raise
    return u


class _NoCrossOriginRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevents HTTP redirects from forwarding Authorization / API keys to another origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        orig = urllib.parse.urlsplit(req.full_url)
        dest = urllib.parse.urlsplit(urllib.parse.urljoin(req.full_url, newurl))
        validate_llm_base_url(dest.geturl())
        if (orig.scheme.lower(), orig.netloc.lower()) != (dest.scheme.lower(), dest.netloc.lower()):
            raise urllib.error.HTTPError(
                req.full_url,
                code,
                f"Blocked cross-origin redirect from {orig.netloc} to {dest.netloc}",
                headers,
                fp,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_SAFE_HTTP_OPENER = urllib.request.build_opener(_NoCrossOriginRedirectHandler)


def _is_official_provider_url(provider: str, url: str) -> bool:
    if not url:
        return True
    try:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in _OFFICIAL_PROVIDER_HOSTS.get(provider, set())


class LLMRouter:
    """Async multi-provider LLM router with strict cost cap and offline --demo support."""

    def __init__(
        self,
        default_provider: str = "demo",
        default_model: str = "demo-v1",
        max_budget_usd: float = DEFAULT_PER_BOT_BUDGET_USD,
        global_max_budget_usd: Optional[float] = None,
        timeout_s: float = 15.0,
        simulated_demo_latency_ms: float = 0.0,
    ) -> None:
        self.default_provider = default_provider
        self.default_model = default_model
        self.timeout_s = timeout_s
        self.simulated_demo_latency_ms = simulated_demo_latency_ms
        self.cost = CostTracker(
            max_budget_usd=max_budget_usd,
            global_max_budget_usd=global_max_budget_usd,
        )
        self.demo_engine = DemoCognitiveEngine()

    async def complete(
        self,
        persona: PersonaSpec,
        system_prompt: str,
        user_prompt: str,
    ) -> LLMCallResult:
        provider = (persona.model_provider or self.default_provider or "demo").strip().lower()
        model = persona.model_name or self.default_model

        # Atomic per-bot + optional global budget check & reservation (defeats concurrent TOCTOU!)
        bot_cap_usd = getattr(persona, "budget_usd", 0.0) or self.cost.max_budget_usd
        reserved_usd = 0.0
        if provider not in _ZERO_COST_PROVIDERS:
            est_ptok = self.cost.estimate_tokens(system_prompt + user_prompt)
            est_cost = self.cost.compute_cost(model, est_ptok, 320, provider=provider)
            ok, reason = self.cost.try_acquire_budget(persona.agent_id, bot_cap_usd, est_cost)
            if not ok:
                cap_msg = (
                    f"全局预算上限（约 ¥{(self.cost.global_max_budget_usd or bot_cap_usd) * RMB_PER_USD:.0f}）"
                    if reason == "global"
                    else f"单 Bot 预算上限（约 ¥{bot_cap_usd * RMB_PER_USD:.0f}）"
                )
                fallback = json.dumps(
                    {
                        "thought": f"本席位已达{cap_msg}，自动保持空仓观望。",
                        "social_post": "",
                        "sentiment": 0.0,
                        "action": {"type": "hold", "side": "buy", "size_pct": 0.0, "price_offset_bps": 0},
                    },
                    ensure_ascii=False,
                )
                return LLMCallResult(fallback, "budget-guard", model, 0, 0, 0.0, 0.0, 0.0)
            reserved_usd = est_cost

        t0 = time.perf_counter()
        eff_provider = provider
        try:
            if provider == "demo":
                if self.simulated_demo_latency_ms > 0:
                    await asyncio.sleep(self.simulated_demo_latency_ms / 1000.0)
                raw = self.demo_engine.infer(persona, user_prompt)
                ptok = self.cost.estimate_tokens(system_prompt + user_prompt)
                ctok = self.cost.estimate_tokens(raw)
            else:
                try:
                    raw, ptok, ctok = await asyncio.to_thread(
                        self._call_http_provider,
                        provider,
                        model,
                        system_prompt,
                        user_prompt,
                        persona.api_key,
                        persona.base_url,
                    )
                except Exception as exc:
                    # Graceful fallback to demo cognitive engine (billed at $0.00!)
                    eff_provider = f"{provider}->demo-fallback"
                    raw_fallback = self.demo_engine.infer(persona, user_prompt)
                    try:
                        obj = json.loads(raw_fallback)
                        obj["thought"] = f"[{provider} API 暂不可用({type(exc).__name__})，已降级内置推理] " + str(obj.get("thought", ""))
                        raw = json.dumps(obj, ensure_ascii=False)
                    except Exception:
                        raw = raw_fallback
                    ptok = self.cost.estimate_tokens(system_prompt + user_prompt)
                    ctok = self.cost.estimate_tokens(raw)

            lat_ms = (time.perf_counter() - t0) * 1000.0
            actual_cost = self.cost.record(
                persona.agent_id, model, ptok, ctok, provider=eff_provider
            )
        finally:
            if reserved_usd > 0.0:
                self.cost.release_budget(persona.agent_id, reserved_usd)

        proj_flash = self.cost.compute_cost("gemini-2.5-flash", ptok, ctok)
        return LLMCallResult(
            raw_text=raw,
            provider=eff_provider,
            model=model,
            prompt_tokens=ptok,
            completion_tokens=ctok,
            latency_ms=lat_ms,
            cost_usd=actual_cost,
            projected_flash_cost_usd=proj_flash,
        )

    def _call_http_provider(
        self,
        provider: str,
        model: str,
        system_prompt: str,
        user_prompt: str,
        override_api_key: str = "",
        override_base_url: str = "",
    ) -> tuple[str, int, int]:
        def _norm_chat_url(base_url: str, default_url: str) -> str:
            u = (base_url or "").strip()
            if not u:
                return default_url
            if u.endswith("/chat/completions"):
                return u
            if u.endswith("/v1") or u.endswith("/v1/"):
                return u.rstrip("/") + "/chat/completions"
            return u.rstrip("/") + "/v1/chat/completions"

        def _resolve_key(prov_name: str, env_var: str, explicit_key: str, custom_url: str) -> str:
            if explicit_key:
                return explicit_key
            if custom_url and not _is_official_provider_url(prov_name, custom_url):
                raise ValueError(
                    f"Refusing to send host {env_var} to non-official custom base_url; pass explicit api_key"
                )
            return os.environ.get(env_var, "")

        if provider == "deepseek":
            url = _norm_chat_url(
                override_base_url,
                os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/chat/completions"),
            )
            validate_llm_base_url(url)
            api_key = _resolve_key("deepseek", "DEEPSEEK_API_KEY", override_api_key, override_base_url)
            return self._call_openai_compat(
                url, api_key, model or "deepseek-chat", system_prompt, user_prompt
            )

        if provider == "openai":
            url = _norm_chat_url(
                override_base_url,
                os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1/chat/completions"),
            )
            validate_llm_base_url(url)
            api_key = _resolve_key("openai", "OPENAI_API_KEY", override_api_key, override_base_url)
            return self._call_openai_compat(
                url, api_key, model or "gpt-4o-mini", system_prompt, user_prompt
            )

        if provider == "gemini":
            m = model or "gemini-2.5-flash"
            base = (override_base_url or "https://generativelanguage.googleapis.com").rstrip("/")
            url = f"{base}/v1beta/models/{m}:generateContent"
            validate_llm_base_url(url)
            api_key = _resolve_key("gemini", "GEMINI_API_KEY", override_api_key, override_base_url)
            body = {
                "system_instruction": {"parts": [{"text": system_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "temperature": 0.4,
                    "maxOutputTokens": 320,
                    "responseMimeType": "application/json",
                },
            }
            headers = {
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            }
            resp = self._post_json(url, body, headers)
            text = resp["candidates"][0]["content"]["parts"][0]["text"]
            usage = resp.get("usageMetadata", {})
            ptok = int(usage.get("promptTokenCount", self.cost.estimate_tokens(system_prompt + user_prompt)))
            ctok = int(usage.get("candidatesTokenCount", self.cost.estimate_tokens(text)))
            return text, ptok, ctok

        if provider == "claude":
            m = model or "claude-3-5-haiku-latest"
            base = (override_base_url or "https://api.anthropic.com").rstrip("/")
            url = base if base.endswith("/v1/messages") else f"{base}/v1/messages"
            validate_llm_base_url(url)
            api_key = _resolve_key("claude", "ANTHROPIC_API_KEY", override_api_key, override_base_url)
            body = {
                "model": m,
                "max_tokens": 320,
                "temperature": 0.4,
                "system": system_prompt,
                "messages": [{"role": "user", "content": user_prompt}],
            }
            headers = {
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            }
            resp = self._post_json(url, body, headers)
            text = resp["content"][0]["text"]
            usage = resp.get("usage", {})
            ptok = int(usage.get("input_tokens", self.cost.estimate_tokens(system_prompt + user_prompt)))
            ctok = int(usage.get("output_tokens", self.cost.estimate_tokens(text)))
            return text, ptok, ctok

        if provider == "ollama":
            base = (override_base_url or os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")).rstrip("/")
            m = model or "qwen2.5:7b"
            url = f"{base}/api/chat"
            validate_llm_base_url(url)
            body = {
                "model": m,
                "stream": False,
                "format": "json",
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            resp = self._post_json(url, body, {"Content-Type": "application/json"})
            text = resp["message"]["content"]
            ptok = int(resp.get("prompt_eval_count", self.cost.estimate_tokens(system_prompt + user_prompt)))
            ctok = int(resp.get("eval_count", self.cost.estimate_tokens(text)))
            return text, ptok, ctok

        raise ValueError(f"Unsupported LLM provider: {provider}")

    def _call_openai_compat(
        self, url: str, api_key: str, model: str, system_prompt: str, user_prompt: str
    ) -> tuple[str, int, int]:
        body = {
            "model": model,
            "temperature": 0.4,
            "max_tokens": 320,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }
        resp = self._post_json(url, body, headers)
        text = resp["choices"][0]["message"]["content"]
        usage = resp.get("usage", {})
        ptok = int(usage.get("prompt_tokens", self.cost.estimate_tokens(system_prompt + user_prompt)))
        ctok = int(usage.get("completion_tokens", self.cost.estimate_tokens(text)))
        return text, ptok, ctok

    def _post_json(self, url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        validate_llm_base_url(url)
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with _SAFE_HTTP_OPENER.open(req, timeout=self.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))
