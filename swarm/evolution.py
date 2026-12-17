"""Multi-Round Market Maker Autonomous Strategy Evolution with SLA & Markout Feedback."""

from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass
from typing import Any, Optional

from .client.wire import MMRegimeMode, RATE_SCALE, UpdateMMParamsReq
from .isolation import EpistemicAuditor
from .llm_router import LLMRouter
from .personas.catalog import PersonaSpec
from .validator import _extract_json_dict


@dataclass(slots=True)
class MMGenerationParams:
    generation: int = 1
    account_id: int = 10
    base_spread_bps: float = 8.0
    spread_mult: float = 1.0
    gamma: float = 0.15
    depth_scale: float = 1.0
    toxicity_threshold: float = 0.60
    rationale: str = "Baseline generation calibrated for mid-cap perpetual spread and 80% SLA."

    def to_wire_req(self, regime: MMRegimeMode = MMRegimeMode.Normal) -> UpdateMMParamsReq:
        return UpdateMMParamsReq(
            account_id=self.account_id,
            regime_mode=regime,
            base_spread_bps_x100=int(round(self.base_spread_bps * 100)),
            spread_mult_ppm=int(round(self.spread_mult * RATE_SCALE)),
            inventory_skew_gamma_ppm=int(round(self.gamma * RATE_SCALE)),
            depth_scale_ppm=int(round(self.depth_scale * RATE_SCALE)),
            toxicity_threshold_ppm=int(round(self.toxicity_threshold * RATE_SCALE)),
        )

    def save_json(self, directory: str) -> str:
        os.makedirs(directory, exist_ok=True)
        path = os.path.join(directory, f"mm_gen_{self.generation:02d}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2, ensure_ascii=False)
        return path

    @classmethod
    def load_json(cls, path: str) -> "MMGenerationParams":
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return cls(**data)


@dataclass(slots=True)
class MMRoundMetrics:
    generation: int
    total_pnl_usd: float
    maker_rebate_usd: float
    markout_1s_usd: float
    markout_5s_usd: float
    markout_15s_usd: float
    uptime_pct: float
    max_inventory_drawdown_usd: float
    toxicity_pulls: int
    min_sla_uptime_pct: float = 80.0

    @property
    def sla_passed(self) -> bool:
        return self.uptime_pct >= self.min_sla_uptime_pct

    @property
    def effective_rebate_usd(self) -> float:
        return self.maker_rebate_usd if self.sla_passed else 0.0

    @property
    def sla_penalty_usd(self) -> float:
        if self.sla_passed:
            return 0.0
        return (self.min_sla_uptime_pct - self.uptime_pct) * 250.0

    @property
    def fitness_score(self) -> float:
        # Rewards net PnL + compliant rebate while penalizing adverse selection & SLA breaches
        return (
            self.total_pnl_usd
            - (self.maker_rebate_usd - self.effective_rebate_usd)
            - self.sla_penalty_usd
            - 0.15 * max(0.0, self.max_inventory_drawdown_usd)
        )


class MMEvolutionLoop:
    """Feeds Markout (1s/5s/15s), PnL, and Uptime SLA telemetry back to MM-Chief for iterative evolution."""

    def __init__(self, output_dir: str) -> None:
        self.output_dir = output_dir
        self.history: list[tuple[MMGenerationParams, MMRoundMetrics]] = []

    def record_round(self, params: MMGenerationParams, metrics: MMRoundMetrics) -> str:
        self.history.append((params, metrics))
        return params.save_json(self.output_dir)

    async def evolve_next(
        self,
        prev_params: MMGenerationParams,
        metrics: MMRoundMetrics,
        mm_persona: PersonaSpec,
        router: Optional[LLMRouter] = None,
    ) -> MMGenerationParams:
        """Produces next generation MM parameters via LLM post-mortem or deterministic adaptive optimizer."""
        next_gen = prev_params.generation + 1

        if router is not None and mm_persona.model_provider not in ("demo", ""):
            review_prompt = self._build_postmortem_prompt(prev_params, metrics)
            EpistemicAuditor.assert_clean(review_prompt, context_label="mm_evolution_prompt")
            try:
                res = await router.complete(mm_persona, mm_persona.system_prompt, review_prompt)
                parsed = _extract_json_dict(res.raw_text)
                raw_mm = parsed.get("mm_params", parsed)
                evolved = MMGenerationParams(
                    generation=next_gen,
                    account_id=prev_params.account_id,
                    base_spread_bps=self._clamp(raw_mm.get("base_spread_bps", prev_params.base_spread_bps), 3.0, 30.0),
                    spread_mult=self._clamp(raw_mm.get("spread_mult", prev_params.spread_mult), 0.7, 4.0),
                    gamma=self._clamp(raw_mm.get("gamma", prev_params.gamma), 0.05, 1.5),
                    depth_scale=self._clamp(raw_mm.get("depth_scale", prev_params.depth_scale), 0.3, 2.0),
                    toxicity_threshold=self._clamp(
                        raw_mm.get("toxicity_threshold", prev_params.toxicity_threshold), 0.25, 0.90
                    ),
                    rationale=str(parsed.get("rationale", parsed.get("thought", "LLM post-session revision")))[:280],
                )
                evolved.save_json(self.output_dir)
                return evolved
            except Exception:
                pass

        # Deterministic quantitative Markout + SLA adaptive revision (also used in --demo mode)
        base_spread = prev_params.base_spread_bps
        spread_mult = prev_params.spread_mult
        gamma = prev_params.gamma
        depth_scale = prev_params.depth_scale
        tox = prev_params.toxicity_threshold
        reasons: list[str] = []

        if not metrics.sla_passed:
            # SLA breach: MM pulled too aggressively -> relax toxicity trigger & tighten base spread
            tox = self._clamp(tox + 0.08, 0.25, 0.88)
            base_spread = self._clamp(base_spread - 1.0, 4.0, 25.0)
            depth_scale = self._clamp(depth_scale + 0.10, 0.4, 1.8)
            reasons.append(
                f"SLA uptime {metrics.uptime_pct:.1f}% < {metrics.min_sla_uptime_pct:.0f}%: "
                f"relaxed toxicity_threshold->{tox:.2f} and tightened base_spread->{base_spread:.1f}bps."
            )
        elif metrics.markout_5s_usd < -300.0 or metrics.markout_1s_usd < -200.0:
            # Heavy adverse selection: detect toxicity earlier, skew inventory harder, widen base spread
            tox = self._clamp(tox - 0.07, 0.28, 0.85)
            gamma = self._clamp(gamma + 0.06, 0.05, 1.20)
            base_spread = self._clamp(base_spread + 1.5, 4.0, 25.0)
            depth_scale = self._clamp(depth_scale - 0.08, 0.45, 1.8)
            reasons.append(
                f"Adverse markout (1s=${metrics.markout_1s_usd:+.0f}, 5s=${metrics.markout_5s_usd:+.0f}): "
                f"tightened toxicity_threshold->{tox:.2f}, gamma->{gamma:.2f}, base_spread->{base_spread:.1f}bps."
            )
        else:
            # Healthy SLA and positive markout: tighten slightly to win more passive queue & rebates
            base_spread = self._clamp(base_spread - 0.5, 4.0, 25.0)
            depth_scale = self._clamp(depth_scale + 0.08, 0.45, 1.8)
            reasons.append(
                f"Healthy SLA ({metrics.uptime_pct:.1f}%) and positive markout (${metrics.markout_5s_usd:+.0f}): "
                f"tightened base_spread->{base_spread:.1f}bps and raised depth_scale->{depth_scale:.2f} for rebate capture."
            )

        evolved = MMGenerationParams(
            generation=next_gen,
            account_id=prev_params.account_id,
            base_spread_bps=round(base_spread, 2),
            spread_mult=round(spread_mult, 3),
            gamma=round(gamma, 3),
            depth_scale=round(depth_scale, 3),
            toxicity_threshold=round(tox, 3),
            rationale=" ".join(reasons),
        )
        evolved.save_json(self.output_dir)
        return evolved

    @staticmethod
    def _build_postmortem_prompt(params: MMGenerationParams, m: MMRoundMetrics) -> str:
        return (
            "POST_SESSION_RISK_REVIEW:\n"
            f"Previous quoting parameters (gen {params.generation}): "
            f"base_spread_bps={params.base_spread_bps}, spread_mult={params.spread_mult}, "
            f"gamma={params.gamma}, depth_scale={params.depth_scale}, toxicity_threshold={params.toxicity_threshold}.\n"
            f"Realized session results: total_pnl=${m.total_pnl_usd:+,.2f}, "
            f"maker_rebate=${m.maker_rebate_usd:,.2f} (SLA passed={m.sla_passed}, uptime={m.uptime_pct:.1f}% vs 80% minimum), "
            f"markout_1s=${m.markout_1s_usd:+,.2f}, markout_5s=${m.markout_5s_usd:+,.2f}, "
            f"markout_15s=${m.markout_15s_usd:+,.2f}, max_inventory_drawdown=${m.max_inventory_drawdown_usd:,.2f}, "
            f"toxicity_pulls={m.toxicity_pulls}.\n"
            "Return JSON with revised mm_params {base_spread_bps, spread_mult, gamma, depth_scale, toxicity_threshold} "
            "and rationale to improve next-session risk-adjusted PnL while preserving >= 80% uptime SLA."
        )

    @staticmethod
    def _clamp(v: Any, lo: float, hi: float) -> float:
        try:
            f = float(v)
        except (TypeError, ValueError):
            return lo
        if not math.isfinite(f):
            return lo
        return max(lo, min(hi, f))
