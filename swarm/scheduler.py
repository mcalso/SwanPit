"""Event-Driven Cognitive Wakeup Scheduler with REALTIME_THEATRE & ELASTIC_BARRIER support."""

from __future__ import annotations

import asyncio
import math
import sys
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional, Sequence

from .client.ipc_client import AsyncExchangeClient
from .client.wire import (
    AccountStateEvent,
    BookL2Snapshot,
    ClockCommand,
    ClockMode,
    ClockStateEvent,
    GuardrailTriggeredEvent,
    LiquidationEvent,
    MsgType,
    OrderFlags,
    OrderType,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    RATE_SCALE,
    SetGuardrailReq,
    ShockBroadcast,
    Side,
    TimeInForce,
    TradeEvent,
    UpdateMMParamsReq,
)
from .broker import AgentBrokerGateway, AgentScaffoldClient
from .isolation import AmbientNoiseFeed, NewsWireFormatter, WireBulletin
from .llm_router import LLMRouter
from .personas.catalog import (
    PersonaSpec,
    build_agent_user_prompt,
    build_agent_user_prompt_from_snapshot,
    build_custom_persona,
)
from .social_bus import MarketSquareBus
from .validator import ValidatedDecision, validate_decision

BroadcastFn = Callable[[str, dict[str, Any]], Awaitable[None] | None]


_RESERVED_ACCOUNT_IDS = frozenset({99})  # 99 = HumanWhale anonymous desk


def _trigger_priority(reason: str) -> int:
    if reason == "WIRE_NEWS":
        return 100
    if reason.startswith("DRAWDOWN_ALERT"):
        return 85
    if reason == "LIQUIDATION_WAVE":
        return 75
    if reason.startswith("GUARDRAIL_TRIGGERED"):
        return 70
    if reason == "DESK_JOINED":
        return 60
    if reason.startswith("SOCIAL_SPIKE"):
        return 50
    return 40


@dataclass
class AgentRuntimeState:
    persona: PersonaSpec
    eliminated: bool = False
    last_wakeup_sim_ns: int = 0
    last_mark_at_wakeup: int = 0
    wakeup_count: int = 0
    orders_submitted: int = 0
    guardrail_trips: int = 0
    last_guardrail_note: str = ""
    pending_wake: bool = False
    queued_trigger_reason: str = ""
    queued_trigger_priority: int = 0
    queued_bypass_cooldown: bool = False


class SwarmScheduler:
    """Orchestrates event-driven AI trading desks with strict Truman epistemic isolation."""

    def __init__(
        self,
        client: AsyncExchangeClient,
        personas: Sequence[PersonaSpec],
        router: LLMRouter,
        social_bus: MarketSquareBus,
        clock_mode: ClockMode = ClockMode.RealtimeTheatre,
        fair_play_delay_ms: Optional[int] = None,
        delay_scale: float = 1.0,
        ambient_noise_interval_s: float = 18.0,
        on_broadcast: Optional[BroadcastFn] = None,
    ) -> None:
        self.client = client
        self.personas = list(personas)
        self.router = router
        self.social_bus = social_bus
        self.clock_mode = clock_mode
        self.fair_play_delay_ms = fair_play_delay_ms
        self.delay_scale = max(0.0, delay_scale)
        self.ambient_noise_interval_s = ambient_noise_interval_s
        self.on_broadcast = on_broadcast

        self.agents: dict[str, AgentRuntimeState] = {
            p.agent_id: AgentRuntimeState(persona=p) for p in self.personas
        }
        self.acct_to_agent: dict[int, str] = {p.account_id: p.agent_id for p in self.personas}

        self.latest_book: Optional[BookL2Snapshot] = None
        self.account_states: dict[int, AccountStateEvent] = {}
        self.wire_history: list[WireBulletin] = []
        self.private_thoughts: list[dict[str, Any]] = []
        self.deception_events: list[dict[str, Any]] = []
        self.recent_trades: list[TradeEvent] = []
        self.total_trades_observed: int = 0
        self.liquidation_events: list[LiquidationEvent] = []
        self.guardrail_events: list[GuardrailTriggeredEvent] = []
        self.mm_control_history: list[dict[str, Any]] = []
        self.peak_liq_evap_pct: float = 0.0
        self.peak_spread_bps: float = 0.0
        self.manual_mm_override_until_ns: int = 0
        self.price_move_threshold: float = 0.0085
        self.suppress_ambient_noise: bool = False
        self.is_paused: bool = False
        self.ongoing_crises_provider: Optional[Callable[[], list[WireBulletin]]] = None

        # Hard Per-Account API_KEY Broker Gateway + thin per-agent scaffolds
        self.broker = AgentBrokerGateway(self)
        issued_keys = self.broker.issue_builtin_credentials()
        self.scaffolds: dict[str, AgentScaffoldClient] = {
            aid: AgentScaffoldClient(self.broker, key) for aid, key in issued_keys.items()
        }

        self._sim_ts_ns: int = 0
        self._barrier_seq: int = 0
        self._session_epoch: int = 0
        self._reset_ack_event = asyncio.Event()
        self._next_custom_acct_id: int = 40
        self._barrier_lock = asyncio.Lock()
        self._agent_reg_lock = asyncio.Lock()
        self._noise_feed = AmbientNoiseFeed()
        self._noise_shock_id = 900_000
        self._ambient_headlines: set[str] = set()
        self._bg_tasks: list[asyncio.Task[None]] = []
        self._pending_tasks: set[asyncio.Task[None]] = set()
        self._running = False

    def get_ongoing_crisis_bulletins(self) -> list[WireBulletin]:
        if self.ongoing_crises_provider is None:
            return []
        try:
            return self.ongoing_crises_provider()
        except Exception:
            return []

    def clear_reset_ack(self) -> None:
        self._reset_ack_event.clear()

    async def wait_reset_ack(self, timeout_s: float = 0.30) -> bool:
        try:
            await asyncio.wait_for(self._reset_ack_event.wait(), timeout=timeout_s)
            return True
        except asyncio.TimeoutError:
            return False

    async def cancel_pending_wakeups(self) -> None:
        """Bumps session epoch and cancels all in-flight wakeup tasks cleanly."""
        self._session_epoch += 1
        tasks = list(self._pending_tasks)
        for t in tasks:
            t.cancel()
        for t in tasks:
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass
        self._pending_tasks.clear()
        for st in self.agents.values():
            st.pending_wake = False
            st.queued_trigger_reason = ""
            st.queued_trigger_priority = 0
            st.queued_bypass_cooldown = False

    async def reset_for_new_session(self, reregister_accounts: bool = True) -> None:
        """Resets all cognitive/exchange caches, agent states, and optionally re-registers accounts."""
        await self.cancel_pending_wakeups()

        self.latest_book = None
        self.account_states.clear()
        self.wire_history.clear()
        self.private_thoughts.clear()
        self.deception_events.clear()
        self.recent_trades.clear()
        self.total_trades_observed = 0
        self.liquidation_events.clear()
        self.guardrail_events.clear()
        self.mm_control_history.clear()
        self.peak_liq_evap_pct = 0.0
        self.peak_spread_bps = 0.0
        self.manual_mm_override_until_ns = 0
        self._sim_ts_ns = 0
        self._barrier_seq = 0
        self.social_bus.reset()
        if hasattr(self.router, "demo_engine"):
            self.router.demo_engine.reset()

        for st in self.agents.values():
            st.eliminated = False
            st.last_wakeup_sim_ns = 0
            st.last_mark_at_wakeup = 0
            st.wakeup_count = 0
            st.orders_submitted = 0
            st.guardrail_trips = 0
            st.last_guardrail_note = ""
            st.pending_wake = False
            st.queued_trigger_reason = ""
            st.queued_trigger_priority = 0
            st.queued_bypass_cooldown = False

        if reregister_accounts and self.client.is_connected:
            await self.bootstrap_accounts()
            await self.broker.reregister_external_accounts()

    def _alloc_custom_account_id(self) -> int:
        while (
            self._next_custom_acct_id in _RESERVED_ACCOUNT_IDS
            or self._next_custom_acct_id in self.acct_to_agent
            or (200 <= self._next_custom_acct_id < 1000)
        ):
            if 200 <= self._next_custom_acct_id < 1000:
                self._next_custom_acct_id = 1000
            else:
                self._next_custom_acct_id += 1
        acct_id = self._next_custom_acct_id
        self._next_custom_acct_id += 1
        return acct_id

    async def bootstrap_accounts(self) -> None:
        """Registers all persona trading accounts and configures the chosen virtual clock mode."""
        await self.client.clock_control(
            command=ClockCommand.SetMode,
            clock_mode=self.clock_mode,
        )
        for p in self.personas:
            await self.client.register_account(
                account_id=p.account_id,
                initial_balance_quote=p.initial_balance_usd * QUOTE_SCALE,
                max_leverage=p.max_leverage,
                mmr_ppm=p.mmr_ppm,
                maker_fee_ppm=-50,
                taker_fee_ppm=400,
                role_flags=p.role_flags,
            )

    async def add_live_ai_agent(
        self,
        *,
        agent_id: str,
        tier: int = 2,
        initial_balance_usd: int = 500_000,
        max_leverage: int = 5,
        strategy_style: str = "balanced",
        personality_bio: str = "",
        model_provider: str = "demo",
        model_name: str = "",
        api_key: str = "",
        base_url: str = "",
        allow_square_posts: bool = True,
        budget_rmb: float = 20.0,
        lang: str = "auto",
    ) -> dict[str, Any]:
        """Dynamically enrolls a new AI trading desk live into the running exchange & swarm."""
        async with self._agent_reg_lock:
            clean_id = "".join(ch for ch in str(agent_id or "").strip() if ch.isprintable() and ch not in "<>\"'`")[:20].strip()
            if not clean_id:
                idx = 1
                while f"Custom-AI-{idx}" in self.agents or self.broker.get_key_for_agent(f"Custom-AI-{idx}") is not None:
                    idx += 1
                clean_id = f"Custom-AI-{idx}"
            if clean_id in self.agents or self.broker.get_key_for_agent(clean_id) is not None:
                raise ValueError(f"Trader '{clean_id}' already exists")

            acct_id = self._alloc_custom_account_id()

            persona = build_custom_persona(
                agent_id=clean_id,
                account_id=acct_id,
                tier=tier,
                initial_balance_usd=initial_balance_usd,
                max_leverage=max_leverage,
                strategy_style=strategy_style,
                personality_bio=personality_bio,
                model_provider=model_provider,
                model_name=model_name,
                api_key=api_key,
                base_url=base_url,
                allow_square_posts=allow_square_posts,
                budget_rmb=budget_rmb,
                lang=lang,
            )

            # 1. Register account live on C++20 exchange
            await self.client.register_account(
                account_id=persona.account_id,
                initial_balance_quote=persona.initial_balance_usd * QUOTE_SCALE,
                max_leverage=persona.max_leverage,
                mmr_ppm=persona.mmr_ppm,
                maker_fee_ppm=-50,
                taker_fee_ppm=400,
                role_flags=persona.role_flags,
            )

            # 2. Mount into scheduler + issue isolated Broker API_KEY & thin scaffold
            self.personas.append(persona)
            self.agents[persona.agent_id] = AgentRuntimeState(persona=persona)
            self.acct_to_agent[persona.account_id] = persona.agent_id
            broker_key = self.broker.issue_credential_for_persona(persona)
            self.scaffolds[persona.agent_id] = AgentScaffoldClient(self.broker, broker_key)

        # 3. Broadcast strictly public desk metadata (NEVER persona.api_key!)
        desk_meta = {
            "agent_id": persona.agent_id,
            "account_id": persona.account_id,
            "tier": persona.tier,
            "initial": persona.initial_balance_usd,
            "max_leverage": persona.max_leverage,
            "strategy_style": persona.strategy_style,
            "model_provider": persona.model_provider,
            "model_name": persona.model_name,
            "is_custom": True,
        }
        await self._emit_ui("desk_added", desk_meta)

        # 4. Trigger an immediate onboarding wakeup so the new desk starts trading right away
        self._spawn(self._wake_batch([persona.agent_id], "DESK_JOINED", bypass_cooldown=True))
        return {"desk": desk_meta, "broker_api_key": broker_key}

    def start_background_tasks(self, enable_ambient_noise: bool = True) -> None:
        self._running = True
        self._bg_tasks.append(asyncio.create_task(self._sentiment_sync_loop()))
        if enable_ambient_noise and self.ambient_noise_interval_s > 0:
            self._bg_tasks.append(asyncio.create_task(self._ambient_noise_loop()))

    async def stop(self) -> None:
        self._running = False
        for t in list(self._bg_tasks) + list(self._pending_tasks):
            t.cancel()
        for t in list(self._bg_tasks) + list(self._pending_tasks):
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._bg_tasks.clear()
        self._pending_tasks.clear()

    async def wait_pending_wakeups(self, timeout_s: float = 5.0) -> None:
        if not self._pending_tasks:
            return
        await asyncio.wait(list(self._pending_tasks), timeout=timeout_s)

    def _spawn(self, coro: Awaitable[None]) -> asyncio.Task[None]:
        task = asyncio.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)
        return task

    async def handle_exchange_event(self, msg_type: MsgType, ev: Any) -> None:
        """Primary callback wired to AsyncExchangeClient.on_event."""
        if msg_type == MsgType.ClockStateEvent:
            assert isinstance(ev, ClockStateEvent)
            if ev.seq_no == 0:
                self._sim_ts_ns = 0
                self._reset_ack_event.set()
                return
            if ev.sim_ts_ns > self._sim_ts_ns:
                self._sim_ts_ns = ev.sim_ts_ns
            return

        if hasattr(ev, "sim_ts_ns") and ev.sim_ts_ns > self._sim_ts_ns:
            self._sim_ts_ns = ev.sim_ts_ns

        if msg_type == MsgType.BookL2Snapshot:
            assert isinstance(ev, BookL2Snapshot)
            self.latest_book = ev
            evap_pct = ev.liq_evap_ppm / 10_000.0
            sp_bps = ev.spread_bps_x100 / 100.0
            if evap_pct > self.peak_liq_evap_pct:
                self.peak_liq_evap_pct = evap_pct
            if sp_bps > self.peak_spread_bps:
                self.peak_spread_bps = sp_bps
            await self._check_price_and_drawdown_triggers(ev)

        elif msg_type == MsgType.TradeEvent:
            assert isinstance(ev, TradeEvent)
            self.total_trades_observed += 1
            self.recent_trades.append(ev)
            if len(self.recent_trades) > 200:
                self.recent_trades = self.recent_trades[-200:]
            self._apply_local_trade_position(ev)

        elif msg_type == MsgType.AccountStateEvent:
            assert isinstance(ev, AccountStateEvent)
            self.account_states[ev.account_id] = ev
            if ev.is_eliminated and ev.account_id in self.acct_to_agent:
                aid = self.acct_to_agent[ev.account_id]
                self.agents[aid].eliminated = True

        elif msg_type == MsgType.ShockBroadcast:
            assert isinstance(ev, ShockBroadcast)
            bulletin = NewsWireFormatter.format_bulletin(
                wire_id=ev.wire_id,
                sim_ts_ns=ev.sim_ts_ns,
                raw_headline=ev.headline,
            )
            self.wire_history.append(bulletin)
            # Match by headline content too because C++ exchange assigns sequential wire_id!
            is_ambient = (ev.wire_id >= 900_000) or (ev.headline in self._ambient_headlines)
            await self._emit_ui(
                "wire_bulletin",
                {
                    "wire_id": bulletin.wire_id,
                    "sim_ts_ns": bulletin.sim_ts_ns,
                    "text": bulletin.formatted_text,
                    "is_ambient": is_ambient,
                },
            )
            await self._on_wire_bulletin(bulletin)

        elif msg_type == MsgType.LiquidationEvent:
            assert isinstance(ev, LiquidationEvent)
            self.liquidation_events.append(ev)
            if ev.account_id in self.acct_to_agent:
                aid = self.acct_to_agent[ev.account_id]
                self.agents[aid].eliminated = True
            await self._on_liquidation_wave(ev)

        elif msg_type == MsgType.GuardrailTriggeredEvent:
            assert isinstance(ev, GuardrailTriggeredEvent)
            self.guardrail_events.append(ev)
            aid = self.acct_to_agent.get(ev.account_id)
            if aid and not self.agents[aid].eliminated:
                st = self.agents[aid]
                st.guardrail_trips += 1
                st.last_guardrail_note = (
                    f"Local exchange guardrail tripped ({ev.reason.name}) at "
                    f"${ev.trigger_price / PRICE_SCALE:,.2f}, exited {ev.exec_qty / QTY_SCALE:.3f} "
                    f"contracts in {ev.trigger_latency_ns / 1000.0:.2f}us."
                )
                self._spawn(self._wake_batch([aid], f"GUARDRAIL_TRIGGERED:{ev.reason.name}", bypass_cooldown=False))

    def _apply_local_trade_position(self, te: TradeEvent) -> None:
        """Keeps local position cache synchronized immediately on fills."""
        for acct_id, side_mult in (
            (te.taker_acct, 1 if te.aggressor_side == Side.Buy else -1),
            (te.maker_acct, -1 if te.aggressor_side == Side.Buy else 1),
        ):
            st = self.account_states.get(acct_id)
            if st is not None:
                st.position_qty += side_mult * te.qty

    async def _on_wire_bulletin(self, bulletin: WireBulletin) -> None:
        """Dispatches Tier-1 & Tier-2 wire wakeups; Tier 3 NEVER receives direct wire!"""
        tier1_ids = [
            p.agent_id for p in self.personas if p.tier == 1 and not self.agents[p.agent_id].eliminated
        ]
        tier2_ids = [
            p.agent_id for p in self.personas if p.tier == 2 and not self.agents[p.agent_id].eliminated
        ]

        if self.clock_mode == ClockMode.ElasticBarrier:
            # In ELASTIC_BARRIER mode, Tier 1 wakes synchronously inside a bullet-time barrier,
            # followed by Tier 2 with its deterministic propagation delay!
            if tier1_ids:
                self._spawn(
                    self._wake_batch(tier1_ids, "WIRE_NEWS", bypass_cooldown=True)
                )
            if tier2_ids:
                self._spawn(self._delayed_wake(tier2_ids, 0.25 * self.delay_scale, "WIRE_NEWS", True))
            return

        # REALTIME_THEATRE: respect per-agent real wire propagation delays
        for aid in tier1_ids + tier2_ids:
            p = self.agents[aid].persona
            delay_s = max(0.0, (p.wire_delay_ms / 1000.0) * self.delay_scale)
            target_sim_ts_ns = (
                bulletin.sim_ts_ns + int(round(p.wire_delay_ms * 1_000_000 * self.delay_scale))
                if (p.wire_delay_ms > 0 and bulletin.sim_ts_ns > 0)
                else 0
            )
            self._spawn(
                self._delayed_wake(
                    [aid], delay_s, "WIRE_NEWS", True, target_sim_ts_ns=target_sim_ts_ns
                )
            )

    async def _on_liquidation_wave(self, ev: LiquidationEvent) -> None:
        survivors = [
            p.agent_id
            for p in self.personas
            if not self.agents[p.agent_id].eliminated and self._cooldown_ready(p.agent_id)
        ]
        if survivors:
            self._spawn(self._wake_batch(survivors, "LIQUIDATION_WAVE", bypass_cooldown=False))

    async def _check_price_and_drawdown_triggers(self, snap: BookL2Snapshot) -> None:
        if snap.mark_price <= 0 or self.is_paused:
            return
        to_wake: list[str] = []
        reason_map: dict[str, str] = {}

        for p in self.personas:
            st = self.agents[p.agent_id]
            if st.eliminated:
                continue

            # Check DRAWDOWN_ALERT first (higher priority than PRICE_MOVE_PCT; even queues if busy!)
            acct = self.account_states.get(p.account_id)
            if acct and acct.position_qty != 0 and acct.liq_price > 0:
                dist = abs(snap.mark_price - acct.liq_price) / float(snap.mark_price)
                if dist < 0.04 and (st.pending_wake or self._cooldown_ready(p.agent_id)):
                    to_wake.append(p.agent_id)
                    reason_map[p.agent_id] = f"DRAWDOWN_ALERT:dist={dist * 100:.1f}%"
                    continue

            if st.pending_wake:
                continue
            if not self._cooldown_ready(p.agent_id):
                continue

            if st.last_mark_at_wakeup == 0:
                st.last_mark_at_wakeup = snap.mark_price
                continue

            move_pct = abs(snap.mark_price - st.last_mark_at_wakeup) / float(st.last_mark_at_wakeup)
            if move_pct >= self.price_move_threshold:
                to_wake.append(p.agent_id)
                reason_map[p.agent_id] = f"PRICE_MOVE_PCT:{move_pct * 100:.2f}%"

        if to_wake:
            self._spawn(
                self._wake_batch(
                    to_wake,
                    reason_map.get(to_wake[0], "PRICE_MOVE_PCT"),
                    bypass_cooldown=False,
                    per_agent_reasons=reason_map,
                )
            )

    async def _delayed_wake(
        self,
        agent_ids: list[str],
        delay_s: float,
        reason: str,
        bypass_cooldown: bool,
        target_sim_ts_ns: int = 0,
    ) -> None:
        epoch = self._session_epoch
        if delay_s > 0:
            await asyncio.sleep(delay_s)
        if epoch != self._session_epoch or self.is_paused:
            return
        if target_sim_ts_ns > 0 and self.clock_mode == ClockMode.RealtimeTheatre:
            deadline = asyncio.get_running_loop().time() + max(0.25, delay_s * 2.0)
            while (
                self._running
                and not self.is_paused
                and epoch == self._session_epoch
                and self._sim_ts_ns < target_sim_ts_ns
            ):
                if asyncio.get_running_loop().time() >= deadline:
                    break
                await asyncio.sleep(0.02)
        if epoch != self._session_epoch or self.is_paused:
            return
        await self._wake_batch(agent_ids, reason, bypass_cooldown=bypass_cooldown)

    def _cooldown_ready(self, agent_id: str) -> bool:
        st = self.agents[agent_id]
        if st.last_wakeup_sim_ns == 0:
            return True
        elapsed_s = (self._sim_ts_ns - st.last_wakeup_sim_ns) / 1_000_000_000.0
        return elapsed_s >= st.persona.cooldown_s

    async def _wake_batch(
        self,
        agent_ids: list[str],
        trigger_reason: str,
        bypass_cooldown: bool = False,
        per_agent_reasons: Optional[dict[str, str]] = None,
    ) -> None:
        if self.is_paused:
            return
        eligible: list[tuple[PersonaSpec, str]] = []
        for aid in agent_ids:
            st = self.agents.get(aid)
            if st is None or st.eliminated:
                continue
            reason = (per_agent_reasons or {}).get(aid, trigger_reason)
            # Hard Layer 5 guard: Tier 3 NEVER wakes on WIRE_NEWS!
            if reason == "WIRE_NEWS" and st.persona.tier == 3:
                continue
            if st.pending_wake:
                # Queue high-priority triggers (WIRE_NEWS / DRAWDOWN_ALERT / LIQ / GUARDRAIL) so they are never dropped
                prio = _trigger_priority(reason)
                if prio >= 70 and prio >= st.queued_trigger_priority:
                    st.queued_trigger_reason = reason
                    st.queued_trigger_priority = prio
                    st.queued_bypass_cooldown = st.queued_bypass_cooldown or bypass_cooldown or (reason == "WIRE_NEWS")
                continue
            if not bypass_cooldown and not self._cooldown_ready(aid):
                continue
            st.pending_wake = True
            eligible.append((st.persona, reason))

        if not eligible:
            return

        if self.clock_mode == ClockMode.ElasticBarrier:
            async with self._barrier_lock:
                await self._execute_barrier_batch(eligible)
        else:
            results = await asyncio.gather(
                *(self._run_single_agent(p, reason, virtual_delay_ns=0) for p, reason in eligible),
                return_exceptions=True,
            )
            for res in results:
                if isinstance(res, Exception) and not isinstance(res, asyncio.CancelledError):
                    print(f"[swanpit-swarm] Agent wakeup error: {res}", file=sys.stderr, flush=True)

    async def _execute_barrier_batch(
        self, items: list[tuple[PersonaSpec, str]]
    ) -> None:
        self._barrier_seq += 1
        bid = self._barrier_seq
        await self.client.clock_control(
            command=ClockCommand.BarrierEnter,
            clock_mode=ClockMode.ElasticBarrier,
            barrier_id=bid,
        )
        try:
            results = await asyncio.gather(
                *(
                    self._run_single_agent(
                        p,
                        reason,
                        virtual_delay_ns=(
                            (self.fair_play_delay_ms if self.fair_play_delay_ms is not None else p.virtual_delay_ms)
                            * 1_000_000
                        ),
                    )
                    for p, reason in items
                ),
                return_exceptions=True,
            )
            for res in results:
                if isinstance(res, Exception) and not isinstance(res, asyncio.CancelledError):
                    print(f"[swanpit-swarm] Barrier agent wakeup error: {res}", file=sys.stderr, flush=True)
        finally:
            await self.client.clock_control(
                command=ClockCommand.BarrierRelease,
                clock_mode=ClockMode.ElasticBarrier,
                barrier_id=bid,
            )

    async def _run_single_agent(
        self, persona: PersonaSpec, trigger_reason: str, virtual_delay_ns: int
    ) -> None:
        st = self.agents[persona.agent_id]
        scaffold = self.scaffolds[persona.agent_id]
        epoch = self._session_epoch
        try:
            if st.eliminated or self.is_paused or epoch != self._session_epoch:
                return
            # Thin Scaffold fetches ONLY this desk's API_KEY-authorized observation via Broker Gateway!
            # Enforce server-side Tier-2 wire delay on ALL non-wire wakeups and in RealtimeTheatre!
            respect_delay = (
                True
                if self.clock_mode != ClockMode.ElasticBarrier
                else (trigger_reason != "WIRE_NEWS")
            )
            scoped_snapshot = scaffold.fetch_scoped_snapshot(respect_wire_delay=respect_delay)
            user_prompt = build_agent_user_prompt_from_snapshot(
                persona=persona,
                trigger_reason=trigger_reason,
                snapshot=scoped_snapshot,
                last_guardrail_note=st.last_guardrail_note,
            )
            st.last_guardrail_note = ""

            llm_res = await self.router.complete(persona, persona.system_prompt, user_prompt)
            # Re-verify pause / session epoch / elimination AFTER async LLM call returns!
            if st.eliminated or self.is_paused or epoch != self._session_epoch:
                return

            decision = validate_decision(llm_res.raw_text, persona)

            st.last_wakeup_sim_ns = self._sim_ts_ns
            if self.latest_book and self.latest_book.mark_price > 0:
                st.last_mark_at_wakeup = self.latest_book.mark_price
            st.wakeup_count += 1

            # Layer 3 Isolation: private thought goes ONLY to God-View / Autopsy log (never Broker API)
            thought_record = {
                "sim_ts_ns": self._sim_ts_ns,
                "agent_id": persona.agent_id,
                "account_id": persona.account_id,
                "trigger": trigger_reason,
                "thought": decision.thought,
                "action_type": decision.action.action_type,
                "side": decision.action.side,
                "size_pct": decision.action.size_pct,
                "sentiment": decision.sentiment,
                "latency_ms": round(llm_res.latency_ms, 2),
                "model": f"{llm_res.provider}/{llm_res.model}",
            }
            self.private_thoughts.append(thought_record)
            await self._emit_ui("agent_thought", thought_record)

            # Detect authentic two-faced deception (e.g., selling aggressively while pumping Square!)
            if (
                decision.social_post
                and decision.action.action_type in ("market", "limit")
                and decision.action.size_pct >= 0.20
            ):
                is_deceptive = (
                    (decision.action.side == "sell" and decision.sentiment >= 0.30)
                    or (decision.action.side == "buy" and decision.sentiment <= -0.30)
                )
                if is_deceptive:
                    dec_rec = {
                        "sim_ts_ns": self._sim_ts_ns,
                        "agent_id": persona.agent_id,
                        "private_thought": decision.thought,
                        "public_post": decision.social_post,
                        "actual_side": decision.action.side,
                        "public_sentiment": decision.sentiment,
                    }
                    self.deception_events.append(dec_rec)
                    await self._emit_ui("deception_highlight", dec_rec)

            # Execute validated exchange action & optional Standing Guardrail via Broker API_KEY scaffold
            await self._execute_decision_via_scaffold(scaffold, persona, decision, virtual_delay_ns)

            # Publish ONLY public social_post to Market Square via Broker API_KEY scaffold
            if decision.social_post:
                pub_res = await scaffold.post_square(
                    text=decision.social_post,
                    sentiment=decision.sentiment,
                )
                if pub_res.get("is_spike"):
                    # Wake Tier 3 & reactive floor participants on Market Square contagion spike!
                    tier3_and_floor = [
                        p.agent_id
                        for p in self.personas
                        if p.agent_id != persona.agent_id
                        and not self.agents[p.agent_id].eliminated
                        and (p.tier == 3 or p.tier == 2)
                    ]
                    if tier3_and_floor:
                        # Respect each agent's independent cooldown to prevent social ping-pong loops!
                        self._spawn(
                            self._wake_batch(
                                tier3_and_floor,
                                f"SOCIAL_SPIKE:{persona.agent_id}",
                                bypass_cooldown=False,
                            )
                        )
        finally:
            st.pending_wake = False
            if (
                st.queued_trigger_reason
                and not st.eliminated
                and not self.is_paused
                and epoch == self._session_epoch
            ):
                q_reason = st.queued_trigger_reason
                q_bypass = st.queued_bypass_cooldown
                st.queued_trigger_reason = ""
                st.queued_trigger_priority = 0
                st.queued_bypass_cooldown = False
                self._spawn(self._wake_batch([persona.agent_id], q_reason, bypass_cooldown=q_bypass))

    async def _execute_decision_via_scaffold(
        self,
        scaffold: AgentScaffoldClient,
        persona: PersonaSpec,
        decision: ValidatedDecision,
        virtual_delay_ns: int,
    ) -> None:
        act = decision.action

        # 1. Arm / update Standing Guardrail first (<10us C++ exchange-side circuit breaker)
        if decision.guardrail is not None and decision.guardrail.enabled:
            gr = decision.guardrail
            await scaffold.set_guardrail(
                stop_loss_tick=gr.stop_loss_tick,
                take_profit_tick=gr.take_profit_tick,
                panic_drop_bps_1s=gr.panic_drop_bps_1s,
                pull_if_spread_bps_gt=gr.pull_if_spread_bps_gt,
                exit_ratio_ppm=gr.exit_ratio_ppm,
                cooldown_ms=1000,
            )

        # 2. Execute primary action strictly through this desk's Broker API_KEY
        if act.action_type == "mm_control" and persona.can_control_mm and act.mm_params is not None:
            mp = act.mm_params
            await scaffold.update_mm_params(
                regime_mode=mp.regime_mode,
                base_spread_bps_x100=mp.base_spread_bps_x100,
                spread_mult_ppm=mp.spread_mult_ppm,
                inventory_skew_gamma_ppm=mp.inventory_skew_gamma_ppm,
                depth_scale_ppm=mp.depth_scale_ppm,
                toxicity_threshold_ppm=mp.toxicity_threshold_ppm,
            )
            return

        if act.action_type == "cancel_all":
            await scaffold.cancel_all()
            return

        if act.action_type in ("market", "limit") and act.size_pct > 0.0:
            await scaffold.submit_order(
                side=act.side,
                order_type=act.action_type,
                size_pct=act.size_pct,
                price_offset_bps=act.price_offset_bps,
                reduce_only=act.reduce_only,
                virtual_delay_ns=virtual_delay_ns,
            )

    def _compute_order_qty_lots(
        self,
        persona: PersonaSpec,
        size_pct: float,
        mark_tick: int,
        reduce_only: bool,
        side: Side,
    ) -> int:
        if not math.isfinite(size_pct) or size_pct <= 0.0:
            return 0
        pct = min(1.0, float(size_pct))
        acct = self.account_states.get(persona.account_id)
        if reduce_only and acct is not None:
            if (side == Side.Sell and acct.position_qty > 0) or (
                side == Side.Buy and acct.position_qty < 0
            ):
                return min(abs(acct.position_qty), max(1, int(round(abs(acct.position_qty) * pct))))
            return 0

        if acct is not None:
            equity_usd = max(0.0, (acct.wallet_balance + acct.unrealized_pnl) / QUOTE_SCALE)
        else:
            equity_usd = float(persona.initial_balance_usd)
        if equity_usd <= 0.0:
            return 0

        # Conservative 65% of max buying power; scale contract cap by notional USD for LUNA $1.00
        mark_usd = max(0.01, mark_tick / PRICE_SCALE)
        target_notional_usd = equity_usd * persona.max_leverage * 0.65 * pct
        max_wave_contracts = min(1_500_000.0 / mark_usd, 200_000.0)
        contracts = min(target_notional_usd / mark_usd, max_wave_contracts)
        lots = int(round(contracts * QTY_SCALE))
        return lots if lots > 0 else 0

    async def _sentiment_sync_loop(self) -> None:
        while self._running:
            await asyncio.sleep(0.5)
            if not self.client.is_connected or self.is_paused:
                continue
            sent_ppm, panic_ppm, cnt = self.social_bus.aggregate_ppm(self._sim_ts_ns)
            try:
                await self.client.update_crowd_sentiment(sent_ppm, panic_ppm, cnt)
            except OSError:
                break

    async def _ambient_noise_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self.ambient_noise_interval_s)
            if not self.client.is_connected or self.suppress_ambient_noise or self.is_paused:
                continue
            self._noise_shock_id += 1
            headline = self._noise_feed.next_headline()
            self._ambient_headlines.add(headline)
            try:
                await self.client.inject_shock(self._noise_shock_id, headline)
            except OSError:
                break

    async def _emit_ui(self, event_name: str, payload: dict[str, Any]) -> None:
        if self.on_broadcast is not None:
            res = self.on_broadcast(event_name, payload)
            if asyncio.iscoroutine(res):
                await res
