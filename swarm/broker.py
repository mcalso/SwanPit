"""Per-Account Broker API Gateway & Thin Agent Scaffold.

Enforces hard server-side epistemic & permission boundaries for BOTH built-in
theatre AI desks (via AgentScaffoldClient) and external autonomous AI agents /
MCP tools / strategy bots (via HTTP `/v1/*` with `Authorization: Bearer <api_key>`):

  - Every participant receives a unique `API_KEY` permanently bound to a single
    `(account_id, agent_id, tier, can_control_mm)` capability record.
  - Caller-supplied `account_id` fields are NEVER trusted; the gateway derives
    the acting account strictly from the Bearer token.
  - Tier 3 accounts receive `403 Forbidden` on `/v1/wire` (physical wire block).
  - Tier 2 accounts have institutional wire bulletins delayed by `wire_delay_ms`.
  - Non-MM accounts receive `403 Forbidden` on `/v1/mm/params`.
  - Public `/v1/market` strips all `maker_acct` / `taker_acct` identifiers.
  - Private inner monologues (`private_thoughts`) are NEVER exposed by any route.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from .isolation import EpistemicAuditor
from .client.wire import (
    AccountRoleFlags,
    MMRegimeMode,
    OrderFlags,
    OrderType,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    RATE_SCALE,
    SetGuardrailReq,
    Side,
    TimeInForce,
    UpdateMMParamsReq,
)
from .isolation import WireBulletin

if TYPE_CHECKING:
    from .scheduler import SwarmScheduler


class BrokerError(Exception):
    """Structured HTTP-compatible error raised by AgentBrokerGateway."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class BrokerAuthError(BrokerError):
    def __init__(self, message: str = "Missing or invalid Bearer API key") -> None:
        super().__init__(401, message)


class BrokerPermissionError(BrokerError):
    def __init__(self, message: str = "Forbidden for this account tier or role") -> None:
        super().__init__(403, message)


@dataclass(frozen=True)
class AgentCredential:
    api_key: str
    agent_id: str
    account_id: int
    tier: int
    wire_delay_ms: int
    can_control_mm: bool
    max_leverage: int
    initial_balance_usd: int
    role_flags: int
    social_weight: float = 0.5
    is_external: bool = False


class AgentBrokerGateway:
    """Hard-isolated broker boundary sitting between AI agents and C++ swanpit-exchange."""

    def __init__(self, scheduler: "SwarmScheduler") -> None:
        self._sched = scheduler
        self._creds_by_key: dict[str, AgentCredential] = {}
        self._key_by_agent: dict[str, str] = {}
        self._next_external_acct: int = 200

        # Security & access audit counters
        self.total_requests: int = 0
        self.auth_denied_401: int = 0
        self.permission_denied_403: int = 0

    def issue_credential_for_persona(self, persona: Any) -> str:
        """Issues (or returns existing) unique Broker API key for a single persona."""
        if persona.agent_id in self._key_by_agent:
            return self._key_by_agent[persona.agent_id]
        slug = "".join(ch for ch in persona.agent_id.lower() if ch.isascii() and ch.isalnum())[:12] or "desk"
        key = f"sk-sp-{slug}-{secrets.token_hex(12)}"
        cred = AgentCredential(
            api_key=key,
            agent_id=persona.agent_id,
            account_id=persona.account_id,
            tier=persona.tier,
            wire_delay_ms=persona.wire_delay_ms,
            can_control_mm=persona.can_control_mm,
            max_leverage=persona.max_leverage,
            initial_balance_usd=persona.initial_balance_usd,
            role_flags=persona.role_flags,
            social_weight=persona.social_weight,
            is_external=bool(getattr(persona, "is_custom", False)),
        )
        self._creds_by_key[key] = cred
        self._key_by_agent[persona.agent_id] = key
        return key

    def issue_builtin_credentials(self) -> dict[str, str]:
        """Issues unique per-desk API keys for all built-in personas."""
        issued: dict[str, str] = {}
        for p in self._sched.personas:
            issued[p.agent_id] = self.issue_credential_for_persona(p)
        return issued

    def get_key_for_agent(self, agent_id: str) -> Optional[str]:
        return self._key_by_agent.get(agent_id)

    async def register_external_agent(
        self,
        agent_id: str,
        tier: int = 2,
        initial_balance_usd: int = 500_000,
        max_leverage: int = 5,
    ) -> dict[str, Any]:
        """Enrolls an external AI agent / strategy bot into the live Arena with its own API key.

        External agents are NEVER granted God Console or MM-control privileges.
        """
        clean_id = "".join(ch for ch in str(agent_id).strip() if ch.isalnum() or ch in ("-", "_"))[:28]
        if not clean_id:
            raise BrokerError(400, "agent_id is required (alphanumeric, '-', '_')")
        if clean_id in self._key_by_agent:
            raise BrokerError(409, f"agent_id '{clean_id}' is already registered")

        eff_tier = 3 if int(tier) >= 3 else (2 if int(tier) == 2 else 1)
        eff_balance = max(10_000, min(5_000_000, int(initial_balance_usd)))
        eff_lev = max(1, min(15, int(max_leverage)))
        wire_delay = -1 if eff_tier == 3 else (1500 if eff_tier == 2 else 0)

        acct_id = self._next_external_acct
        self._next_external_acct += 1

        role_flags = int(AccountRoleFlags.CognitiveAgent)
        await self._sched.client.register_account(
            account_id=acct_id,
            initial_balance_quote=eff_balance * QUOTE_SCALE,
            max_leverage=eff_lev,
            mmr_ppm=50_000 if eff_lev >= 10 else 10_000,
            maker_fee_ppm=-50,
            taker_fee_ppm=400,
            role_flags=role_flags,
        )
        self._sched.acct_to_agent[acct_id] = clean_id

        key = f"sk-sp-ext-{secrets.token_hex(14)}"
        cred = AgentCredential(
            api_key=key,
            agent_id=clean_id,
            account_id=acct_id,
            tier=eff_tier,
            wire_delay_ms=wire_delay,
            can_control_mm=False,
            max_leverage=eff_lev,
            initial_balance_usd=eff_balance,
            role_flags=role_flags,
            social_weight=0.45,
            is_external=True,
        )
        self._creds_by_key[key] = cred
        self._key_by_agent[clean_id] = key
        return {
            "agent_id": clean_id,
            "account_id": acct_id,
            "api_key": key,
            "tier": eff_tier,
            "wire_access": eff_tier in (1, 2),
            "wire_delay_ms": wire_delay,
            "can_control_mm": False,
            "initial_balance_usd": eff_balance,
            "max_leverage": eff_lev,
        }

    def authenticate(self, api_key: Optional[str]) -> AgentCredential:
        self.total_requests += 1
        if not api_key:
            self.auth_denied_401 += 1
            raise BrokerAuthError()
        token = api_key.strip()
        if token.lower().startswith("bearer "):
            token = token[7:].strip()
        cred = self._creds_by_key.get(token)
        if cred is None:
            self.auth_denied_401 += 1
            raise BrokerAuthError("Invalid API key")
        return cred

    def _check_not_eliminated(self, cred: AgentCredential) -> None:
        st = self._sched.agents.get(cred.agent_id)
        acct = self._sched.account_states.get(cred.account_id)
        if (st is not None and st.eliminated) or (acct is not None and acct.is_eliminated):
            self.permission_denied_403 += 1
            raise BrokerPermissionError("Account has been liquidated/eliminated")

    def stats(self) -> dict[str, Any]:
        return {
            "active_tokens": len(self._creds_by_key),
            "external_agents": sum(1 for c in self._creds_by_key.values() if c.is_external),
            "total_requests": self.total_requests,
            "auth_denied_401": self.auth_denied_401,
            "permission_denied_403": self.permission_denied_403,
        }

    # ---------------- Strictly Scoped Read Endpoints ----------------

    def get_my_account(self, api_key: Optional[str]) -> dict[str, Any]:
        """GET /v1/me — returns ONLY the caller's own account telemetry."""
        cred = self.authenticate(api_key)
        acct = self._sched.account_states.get(cred.account_id)
        book = self._sched.latest_book
        mark_usd = (book.mark_price / PRICE_SCALE) if (book and book.mark_price > 0) else 10_000.0
        if acct is None:
            return {
                "agent_id": cred.agent_id,
                "account_id": cred.account_id,
                "tier": cred.tier,
                "can_control_mm": cred.can_control_mm,
                "wallet_usd": float(cred.initial_balance_usd),
                "unrealized_pnl_usd": 0.0,
                "equity_usd": float(cred.initial_balance_usd),
                "position_qty": 0.0,
                "liq_price": 0.0,
                "dist_to_liq_pct": 100.0,
                "is_eliminated": False,
                "max_leverage": cred.max_leverage,
            }

        wallet = acct.wallet_balance / QUOTE_SCALE
        upnl = acct.unrealized_pnl / QUOTE_SCALE
        equity = wallet + upnl
        pos = acct.position_qty / QTY_SCALE
        liq_px = acct.liq_price / PRICE_SCALE
        dist_pct = (
            abs(mark_usd - liq_px) / mark_usd * 100.0
            if (mark_usd > 0 and liq_px > 0 and acct.position_qty != 0)
            else 100.0
        )
        return {
            "agent_id": cred.agent_id,
            "account_id": cred.account_id,
            "tier": cred.tier,
            "can_control_mm": cred.can_control_mm,
            "wallet_usd": round(wallet, 2),
            "unrealized_pnl_usd": round(upnl, 2),
            "equity_usd": round(equity, 2),
            "position_qty": round(pos, 4),
            "liq_price": round(liq_px, 2),
            "dist_to_liq_pct": round(dist_pct, 2),
            "is_eliminated": bool(acct.is_eliminated),
            "max_leverage": cred.max_leverage,
        }

    def get_public_market(self, api_key: Optional[str]) -> dict[str, Any]:
        """GET /v1/market — strictly anonymized public L2 book & recent fills."""
        self.authenticate(api_key)
        book = self._sched.latest_book
        now_ns = self._sched._sim_ts_ns
        fresh_cutoff_ns = now_ns - 15_000_000_000
        recent_liqs = sum(1 for l in self._sched.liquidation_events if l.sim_ts_ns >= fresh_cutoff_ns)

        # Strip ALL maker_acct / taker_acct fields so counterparty identity never leaks!
        anon_trades = [
            {
                "sim_ts_ns": tr.sim_ts_ns,
                "price": tr.price / PRICE_SCALE,
                "qty": tr.qty / QTY_SCALE,
                "side": "buy" if tr.aggressor_side == Side.Buy else "sell",
            }
            for tr in self._sched.recent_trades[-20:]
        ]

        if book is None:
            return {
                "sim_ts_ns": now_ns,
                "ready": False,
                "recent_liquidations": recent_liqs,
                "recent_trades": anon_trades,
            }

        return {
            "sim_ts_ns": book.sim_ts_ns,
            "ready": True,
            "best_bid": book.best_bid / PRICE_SCALE,
            "best_ask": book.best_ask / PRICE_SCALE,
            "mid_price": book.mid_price / PRICE_SCALE,
            "mark_price": book.mark_price / PRICE_SCALE,
            "last_trade_price": book.last_trade_price / PRICE_SCALE,
            "spread_bps": book.spread_bps_x100 / 100.0,
            "obi": book.obi_ppm / RATE_SCALE,
            "ofi": book.ofi_ppm / RATE_SCALE,
            "liq_evap_pct": book.liq_evap_ppm / 10_000.0,
            "bids": [[lv.price / PRICE_SCALE, lv.qty / QTY_SCALE] for lv in book.bids[:8]],
            "asks": [[lv.price / PRICE_SCALE, lv.qty / QTY_SCALE] for lv in book.asks[:8]],
            "recent_liquidations": recent_liqs,
            "recent_trades": anon_trades,
        }

    def get_wire_feed(
        self,
        api_key: Optional[str],
        *,
        respect_delay: bool = True,
        max_age_s: float = 15.0,
    ) -> dict[str, Any]:
        """GET /v1/wire — hard tier-gated institutional wire feed.

        - Tier 3: ALWAYS `403 Forbidden`.
        - Tier 2: enforces server-side `wire_delay_ms` visibility lag.
        - Tier 1: real-time anonymized wire bulletins (fresh within `max_age_s`).
        """
        cred = self.authenticate(api_key)
        if cred.tier >= 3 or cred.wire_delay_ms < 0:
            self.permission_denied_403 += 1
            raise BrokerPermissionError("Tier 3 accounts do not have institutional wire feed access")

        now_ns = self._sched._sim_ts_ns
        fresh_cutoff_ns = now_ns - int(max_age_s * 1e9)
        delay_ns = int(cred.wire_delay_ms * 1_000_000) if (respect_delay and cred.wire_delay_ms > 0) else 0

        visible: list[dict[str, Any]] = []
        for w in self._sched.wire_history[-10:]:
            if w.sim_ts_ns < fresh_cutoff_ns:
                continue
            if delay_ns > 0 and now_ns > 0 and (now_ns - w.sim_ts_ns) < delay_ns:
                continue
            visible.append(
                {
                    "wire_id": w.wire_id,
                    "sim_ts_ns": w.sim_ts_ns,
                    "text": w.formatted_text,
                }
            )
        # Also include brief reminder of any still-unresolved multi-stage crises if aged past 15s
        ongoing = self._sched.get_ongoing_crisis_bulletins()
        existing_ids = {item["wire_id"] for item in visible}
        for ow in ongoing:
            if ow.wire_id in existing_ids:
                continue
            if delay_ns > 0 and now_ns > 0 and (now_ns - ow.sim_ts_ns) < delay_ns:
                continue
            visible.append(
                {
                    "wire_id": ow.wire_id,
                    "sim_ts_ns": ow.sim_ts_ns,
                    "text": ow.formatted_text,
                }
            )
        visible.sort(key=lambda x: x["sim_ts_ns"])
        return {"tier": cred.tier, "wire_delay_ms": cred.wire_delay_ms, "wires": visible}

    def get_square(self, api_key: Optional[str], limit: int = 6, max_age_s: float = 15.0) -> dict[str, Any]:
        """GET /v1/square — strictly PUBLIC Market Square posts (never private thoughts)."""
        self.authenticate(api_key)
        posts = self._sched.social_bus.recent_public_posts(
            limit=max(1, min(20, int(limit))),
            now_sim_ts_ns=self._sched._sim_ts_ns,
            max_age_s=max_age_s,
        )
        return {"posts": posts}

    def get_scoped_snapshot(
        self, api_key: Optional[str], *, respect_wire_delay: bool = True
    ) -> dict[str, Any]:
        """GET /v1/snapshot — single-call scoped observation bundle for thin scaffolds & bots."""
        cred = self.authenticate(api_key)
        me = self.get_my_account(api_key)
        market = self.get_public_market(api_key)
        square = self.get_square(api_key)
        wires: list[dict[str, Any]] = []
        if cred.tier in (1, 2) and cred.wire_delay_ms >= 0:
            wires = self.get_wire_feed(api_key, respect_delay=respect_wire_delay)["wires"]
        return {
            "me": me,
            "market": market,
            "square": square["posts"],
            "wires": wires,
        }

    # ---------------- Strictly Scoped Action Endpoints ----------------

    async def submit_order(
        self,
        api_key: Optional[str],
        *,
        side: str,
        order_type: str = "market",
        qty: Optional[float] = None,
        size_pct: Optional[float] = None,
        price: Optional[float] = None,
        price_offset_bps: float = 0.0,
        reduce_only: bool = False,
        virtual_delay_ns: int = 0,
    ) -> dict[str, Any]:
        """POST /v1/orders — executes strictly under `cred.account_id` (anti-spoof)."""
        cred = self.authenticate(api_key)
        self._check_not_eliminated(cred)

        side_norm = str(side).strip().lower()
        if side_norm not in ("buy", "sell"):
            raise BrokerError(400, "side must be 'buy' or 'sell'")
        side_enum = Side.Buy if side_norm == "buy" else Side.Sell

        otype_norm = str(order_type).strip().lower()
        if otype_norm not in ("market", "limit"):
            raise BrokerError(400, "order_type must be 'market' or 'limit'")

        mark_tick = (
            self._sched.latest_book.mark_price
            if (self._sched.latest_book and self._sched.latest_book.mark_price > 0)
            else 1_000_000
        )

        if qty is not None:
            qty_f = max(0.0, min(500.0, float(qty)))
            if qty_f <= 0.0:
                raise BrokerError(400, "qty must be > 0")
            qty_lots = max(QTY_SCALE // 10, int(round(qty_f * QTY_SCALE)))
        elif size_pct is not None:
            pct = max(0.0, min(1.0, float(size_pct)))
            qty_lots = self._compute_qty_lots_for_cred(cred, pct, mark_tick, bool(reduce_only), side_enum)
            if qty_lots <= 0:
                return {"accepted": False, "reason": "zero_reduce_only_qty", "account_id": cred.account_id}
        else:
            raise BrokerError(400, "Either qty or size_pct is required")

        flags = int(OrderFlags.ReduceOnly) if reduce_only else 0
        if otype_norm == "market":
            coid = await self._sched.client.submit_order(
                account_id=cred.account_id,
                side=side_enum,
                order_type=OrderType.Market,
                tif=TimeInForce.IOC,
                price=0,
                qty=qty_lots,
                flags=flags,
                virtual_delay_ns=virtual_delay_ns,
            )
            px_out = 0.0
        else:
            if price is not None and float(price) > 0:
                px_tick = max(1, int(round(float(price) * PRICE_SCALE)))
            else:
                off_bps = max(-500.0, min(500.0, float(price_offset_bps)))
                px_tick = max(1, int(round(mark_tick * (1.0 + off_bps / 10_000.0))))
            coid = await self._sched.client.submit_order(
                account_id=cred.account_id,
                side=side_enum,
                order_type=OrderType.Limit,
                tif=TimeInForce.GTC,
                price=px_tick,
                qty=qty_lots,
                flags=flags,
                virtual_delay_ns=virtual_delay_ns,
            )
            px_out = px_tick / PRICE_SCALE

        st = self._sched.agents.get(cred.agent_id)
        if st is not None:
            st.orders_submitted += 1

        return {
            "accepted": True,
            "client_order_id": coid,
            "account_id": cred.account_id,
            "agent_id": cred.agent_id,
            "side": side_norm,
            "order_type": otype_norm,
            "qty": qty_lots / QTY_SCALE,
            "price": px_out,
        }

    async def cancel_all(self, api_key: Optional[str]) -> dict[str, Any]:
        """POST /v1/cancel_all — cancels ONLY the caller's open orders."""
        cred = self.authenticate(api_key)
        self._check_not_eliminated(cred)
        await self._sched.client.batch_cancel(cred.account_id)
        return {"ok": True, "account_id": cred.account_id}

    async def set_guardrail(
        self,
        api_key: Optional[str],
        *,
        stop_loss_tick: int = 0,
        take_profit_tick: int = 0,
        panic_drop_bps_1s: int = 0,
        pull_if_spread_bps_gt: int = 0,
        exit_ratio_ppm: int = RATE_SCALE,
        cooldown_ms: int = 1000,
    ) -> dict[str, Any]:
        """POST /v1/guardrail — arms exchange-side <10us guardrail ONLY for `cred.account_id`."""
        cred = self.authenticate(api_key)
        self._check_not_eliminated(cred)
        await self._sched.client.set_guardrail(
            SetGuardrailReq(
                account_id=cred.account_id,
                enabled=1,
                cancel_open_on_trip=1,
                stop_loss_tick=max(0, int(stop_loss_tick)),
                take_profit_tick=max(0, int(take_profit_tick)),
                panic_drop_bps_1s=max(0, min(5000, int(panic_drop_bps_1s))),
                pull_if_spread_bps_gt=max(0, min(5000, int(pull_if_spread_bps_gt))),
                exit_ratio_ppm=max(100_000, min(RATE_SCALE, int(exit_ratio_ppm))),
                cooldown_ms=max(200, min(60_000, int(cooldown_ms))),
            )
        )
        return {"ok": True, "account_id": cred.account_id}

    async def update_mm_params(
        self,
        api_key: Optional[str],
        *,
        regime_mode: str = "NORMAL",
        base_spread_bps_x100: int = 250,
        spread_mult_ppm: int = RATE_SCALE,
        inventory_skew_gamma_ppm: int = 150_000,
        depth_scale_ppm: int = RATE_SCALE,
        toxicity_threshold_ppm: int = 700_000,
    ) -> dict[str, Any]:
        """POST /v1/mm/params — hard RBAC check: strictly MM-authorized accounts only."""
        cred = self.authenticate(api_key)
        if not cred.can_control_mm:
            self.permission_denied_403 += 1
            raise BrokerPermissionError("MM control privilege required (403 Forbidden)")
        self._check_not_eliminated(cred)

        if self._sched._sim_ts_ns < self._sched.manual_mm_override_until_ns:
            return {"ok": True, "skipped": "manual_override_active", "account_id": cred.account_id}

        mode_map = {
            "NORMAL": MMRegimeMode.Normal,
            "DEFENSIVE_WIDEN": MMRegimeMode.DefensiveWiden,
            "DEFENSIVEWIDEN": MMRegimeMode.DefensiveWiden,
            "PULL_ALL_BIDS": MMRegimeMode.PullAllBids,
            "PULLALLBIDS": MMRegimeMode.PullAllBids,
            "PULL_ALL": MMRegimeMode.PullAll,
            "PULLALL": MMRegimeMode.PullAll,
            "AGGRESSIVE_UNWIND": MMRegimeMode.AggressiveUnwind,
            "AGGRESSIVEUNWIND": MMRegimeMode.AggressiveUnwind,
        }
        raw_mode = str(regime_mode.name if isinstance(regime_mode, MMRegimeMode) else regime_mode).upper()
        mode_enum = mode_map.get(raw_mode, MMRegimeMode.Normal)
        req = UpdateMMParamsReq(
            account_id=cred.account_id,
            regime_mode=mode_enum,
            base_spread_bps_x100=max(50, min(50_000, int(base_spread_bps_x100))),
            spread_mult_ppm=max(500_000, min(10_000_000, int(spread_mult_ppm))),
            inventory_skew_gamma_ppm=max(10_000, min(2_000_000, int(inventory_skew_gamma_ppm))),
            depth_scale_ppm=max(100_000, min(3_000_000, int(depth_scale_ppm))),
            toxicity_threshold_ppm=max(200_000, min(980_000, int(toxicity_threshold_ppm))),
        )
        await self._sched.client.update_mm_params(req)
        rec = {
            "sim_ts_ns": self._sched._sim_ts_ns,
            "agent_id": cred.agent_id,
            "regime_mode": req.regime_mode.name,
            "spread_mult": req.spread_mult_ppm / RATE_SCALE,
            "depth_scale": req.depth_scale_ppm / RATE_SCALE,
            "toxicity_threshold": req.toxicity_threshold_ppm / RATE_SCALE,
        }
        self._sched.mm_control_history.append(rec)
        await self._sched._emit_ui("mm_control", rec)
        return {"ok": True, "account_id": cred.account_id, "regime_mode": req.regime_mode.name}

    async def post_square(
        self, api_key: Optional[str], *, text: str, sentiment: float = 0.0
    ) -> dict[str, Any]:
        """POST /v1/square — publishes a public Market Square message signed as `cred.agent_id`."""
        cred = self.authenticate(api_key)
        self._check_not_eliminated(cred)
        msg = EpistemicAuditor.sanitize(str(text or "").strip()[:280])
        if not msg:
            raise BrokerError(400, "text is required")
        sent = max(-1.0, min(1.0, float(sentiment)))
        post, is_spike = self._sched.social_bus.publish(
            sim_ts_ns=self._sched._sim_ts_ns,
            author=cred.agent_id,
            account_id=cred.account_id,
            social_post=msg,
            sentiment=sent,
            weight=cred.social_weight,
        )
        await self._sched._emit_ui(
            "square_post",
            {
                "post_id": post.post_id,
                "sim_ts_ns": post.sim_ts_ns,
                "author": post.author,
                "social_post": post.social_post,
                "sentiment": post.sentiment,
            },
        )
        sent_ppm, panic_ppm, cnt = self._sched.social_bus.aggregate_ppm(self._sched._sim_ts_ns)
        await self._sched.client.update_crowd_sentiment(sent_ppm, panic_ppm, cnt)
        return {"ok": True, "post_id": post.post_id, "author": cred.agent_id, "is_spike": is_spike}

    def _compute_qty_lots_for_cred(
        self,
        cred: AgentCredential,
        size_pct: float,
        mark_tick: int,
        reduce_only: bool,
        side: Side,
    ) -> int:
        acct = self._sched.account_states.get(cred.account_id)
        if reduce_only and acct is not None:
            if (side == Side.Sell and acct.position_qty > 0) or (
                side == Side.Buy and acct.position_qty < 0
            ):
                return max(QTY_SCALE // 10, int(round(abs(acct.position_qty) * size_pct)))
            return 0

        if acct is not None:
            equity_usd = max(0.0, (acct.wallet_balance + acct.unrealized_pnl) / QUOTE_SCALE)
        else:
            equity_usd = float(cred.initial_balance_usd)

        mark_usd = max(1.0, mark_tick / PRICE_SCALE)
        # Calibrated institutional order sizing: normal desks sweep 1-2 levels (20-110 lots),
        # large whale desks sweep 3-4 levels (up to 180 lots) without single-handedly zeroing a 750-lot book.
        target_notional_usd = equity_usd * cred.max_leverage * 0.35 * size_pct
        contracts = target_notional_usd / mark_usd
        max_wave = 180.0 if cred.initial_balance_usd >= 3_000_000 else 110.0
        contracts = min(contracts, max_wave)
        return max(QTY_SCALE // 2, int(round(contracts * QTY_SCALE)))


class AgentScaffoldClient:
    """Thin per-agent client holding ONLY a single desk's API_KEY.

    Built-in theatre desks use this exact scaffold so they NEVER bypass the
    AgentBrokerGateway or touch raw exchange IPC / other accounts' state.
    """

    def __init__(self, broker: AgentBrokerGateway, api_key: str) -> None:
        self._broker = broker
        self._api_key = api_key

    def fetch_scoped_snapshot(self, *, respect_wire_delay: bool = False) -> dict[str, Any]:
        return self._broker.get_scoped_snapshot(
            self._api_key, respect_wire_delay=respect_wire_delay
        )

    async def submit_order(self, **kwargs: Any) -> dict[str, Any]:
        return await self._broker.submit_order(self._api_key, **kwargs)

    async def cancel_all(self) -> dict[str, Any]:
        return await self._broker.cancel_all(self._api_key)

    async def set_guardrail(self, **kwargs: Any) -> dict[str, Any]:
        return await self._broker.set_guardrail(self._api_key, **kwargs)

    async def update_mm_params(self, **kwargs: Any) -> dict[str, Any]:
        return await self._broker.update_mm_params(self._api_key, **kwargs)

    async def post_square(self, *, text: str, sentiment: float = 0.0) -> dict[str, Any]:
        return await self._broker.post_square(self._api_key, text=text, sentiment=sentiment)
