"""Event-Driven Cognitive Wakeup Scheduler with REALTIME_THEATRE & ELASTIC_BARRIER support."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Optional, Sequence

from .client.ipc_client import AsyncExchangeClient
from .client.wire import (
    AccountStateEvent,
    BookL2Snapshot,
    ClockCommand,
    ClockMode,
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
from .isolation import AmbientNoiseFeed, NewsWireFormatter, WireBulletin
from .llm_router import LLMRouter
from .personas.catalog import PersonaSpec, build_agent_user_prompt
from .social_bus import MarketSquareBus
from .validator import ValidatedDecision, validate_decision

BroadcastFn = Callable[[str, dict[str, Any]], Awaitable[None] | None]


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
        self.liquidation_events: list[LiquidationEvent] = []
        self.guardrail_events: list[GuardrailTriggeredEvent] = []
        self.mm_control_history: list[dict[str, Any]] = []
        self.peak_liq_evap_pct: float = 0.0
        self.peak_spread_bps: float = 0.0
        self.manual_mm_override_until_ns: int = 0

        self._sim_ts_ns: int = 0
        self._barrier_seq: int = 0
        self._barrier_lock = asyncio.Lock()
        self._noise_feed = AmbientNoiseFeed()
        self._noise_shock_id = 900_000
        self._bg_tasks: list[asyncio.Task[None]] = []
        self._pending_tasks: set[asyncio.Task[None]] = set()
        self._running = False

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
            is_ambient = ev.wire_id >= 900_000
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
            self._spawn(self._delayed_wake([aid], delay_s, "WIRE_NEWS", True))

    async def _on_liquidation_wave(self, ev: LiquidationEvent) -> None:
        survivors = [
            p.agent_id
            for p in self.personas
            if not self.agents[p.agent_id].eliminated and self._cooldown_ready(p.agent_id)
        ]
        if survivors:
            self._spawn(self._wake_batch(survivors, "LIQUIDATION_WAVE", bypass_cooldown=False))

    async def _check_price_and_drawdown_triggers(self, snap: BookL2Snapshot) -> None:
        if snap.mark_price <= 0:
            return
        to_wake: list[str] = []
        reason_map: dict[str, str] = {}

        for p in self.personas:
            st = self.agents[p.agent_id]
            if st.eliminated or st.pending_wake:
                continue
            if not self._cooldown_ready(p.agent_id):
                continue

            if st.last_mark_at_wakeup == 0:
                st.last_mark_at_wakeup = snap.mark_price
                continue

            move_pct = abs(snap.mark_price - st.last_mark_at_wakeup) / float(st.last_mark_at_wakeup)
            if move_pct >= 0.005:  # >= 0.5% price move
                to_wake.append(p.agent_id)
                reason_map[p.agent_id] = f"PRICE_MOVE_PCT:{move_pct * 100:.2f}%"
                continue

            acct = self.account_states.get(p.account_id)
            if acct and acct.position_qty != 0 and acct.liq_price > 0:
                dist = abs(snap.mark_price - acct.liq_price) / float(snap.mark_price)
                if dist < 0.04:
                    to_wake.append(p.agent_id)
                    reason_map[p.agent_id] = f"DRAWDOWN_ALERT:dist={dist * 100:.1f}%"

        if to_wake:
            self._spawn(
                self._wake_batch(
                    to_wake,
                    reason_map.get(to_wake[0], "PRICE_MOVE_PCT"),
                    bypass_cooldown=False,
                )
            )

    async def _delayed_wake(
        self, agent_ids: list[str], delay_s: float, reason: str, bypass_cooldown: bool
    ) -> None:
        if delay_s > 0:
            await asyncio.sleep(delay_s)
        await self._wake_batch(agent_ids, reason, bypass_cooldown=bypass_cooldown)

    def _cooldown_ready(self, agent_id: str) -> bool:
        st = self.agents[agent_id]
        if st.last_wakeup_sim_ns == 0:
            return True
        elapsed_s = (self._sim_ts_ns - st.last_wakeup_sim_ns) / 1_000_000_000.0
        return elapsed_s >= st.persona.cooldown_s

    async def _wake_batch(
        self, agent_ids: list[str], trigger_reason: str, bypass_cooldown: bool = False
    ) -> None:
        eligible: list[PersonaSpec] = []
        for aid in agent_ids:
            st = self.agents.get(aid)
            if st is None or st.eliminated or st.pending_wake:
                continue
            if not bypass_cooldown and not self._cooldown_ready(aid):
                continue
            # Hard Layer 5 guard: Tier 3 NEVER wakes on WIRE_NEWS!
            if trigger_reason == "WIRE_NEWS" and st.persona.tier == 3:
                continue
            st.pending_wake = True
            eligible.append(st.persona)

        if not eligible:
            return

        if self.clock_mode == ClockMode.ElasticBarrier:
            async with self._barrier_lock:
                await self._execute_barrier_batch(eligible, trigger_reason)
        else:
            await asyncio.gather(
                *(self._run_single_agent(p, trigger_reason, virtual_delay_ns=0) for p in eligible)
            )

    async def _execute_barrier_batch(
        self, personas: list[PersonaSpec], trigger_reason: str
    ) -> None:
        self._barrier_seq += 1
        bid = self._barrier_seq
        await self.client.clock_control(
            command=ClockCommand.BarrierEnter,
            clock_mode=ClockMode.ElasticBarrier,
            barrier_id=bid,
        )
        try:
            await asyncio.gather(
                *(
                    self._run_single_agent(
                        p,
                        trigger_reason,
                        virtual_delay_ns=(
                            (self.fair_play_delay_ms if self.fair_play_delay_ms is not None else p.virtual_delay_ms)
                            * 1_000_000
                        ),
                    )
                    for p in personas
                )
            )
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
        try:
            if st.eliminated:
                return
            # Only surface FRESH wires (<= 15s old) so old shocks are treated as priced-in
            # and desks don't endlessly re-short stale headlines into a perpetual death spiral!
            fresh_cutoff_ns = self._sim_ts_ns - 15_000_000_000
            visible_wires = (
                [w for w in self.wire_history[-8:] if w.sim_ts_ns >= fresh_cutoff_ns]
                if persona.tier in (1, 2)
                else ()
            )
            recent_liqs = sum(1 for l in self.liquidation_events if l.sim_ts_ns >= fresh_cutoff_ns)
            user_prompt = build_agent_user_prompt(
                persona=persona,
                trigger_reason=trigger_reason,
                book=self.latest_book,
                account_state=self.account_states.get(persona.account_id),
                visible_wires=visible_wires,
                public_square_posts=self.social_bus.recent_public_posts(
                    limit=6, now_sim_ts_ns=self._sim_ts_ns, max_age_s=15.0
                ),
                recent_liq_count=recent_liqs,
                last_guardrail_note=st.last_guardrail_note,
            )
            st.last_guardrail_note = ""

            llm_res = await self.router.complete(persona, persona.system_prompt, user_prompt)
            decision = validate_decision(llm_res.raw_text, persona)

            st.last_wakeup_sim_ns = self._sim_ts_ns
            if self.latest_book and self.latest_book.mark_price > 0:
                st.last_mark_at_wakeup = self.latest_book.mark_price
            st.wakeup_count += 1

            # Layer 3 Isolation: private thought goes ONLY to God-View / Autopsy log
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

            # Execute validated exchange action & optional Standing Guardrail
            await self._execute_decision_on_exchange(persona, decision, virtual_delay_ns)

            # Publish ONLY public social_post to Market Square
            if decision.social_post:
                post, is_spike = self.social_bus.publish(
                    sim_ts_ns=self._sim_ts_ns,
                    author=persona.agent_id,
                    account_id=persona.account_id,
                    social_post=decision.social_post,
                    sentiment=decision.sentiment,
                    weight=persona.social_weight,
                )
                await self._emit_ui(
                    "square_post",
                    {
                        "post_id": post.post_id,
                        "sim_ts_ns": post.sim_ts_ns,
                        "author": post.author,
                        "social_post": post.social_post,
                        "sentiment": post.sentiment,
                    },
                )
                # Push crowd sentiment immediately to C++ Hawkes flow on significant posts
                sent_ppm, panic_ppm, cnt = self.social_bus.aggregate_ppm(self._sim_ts_ns)
                await self.client.update_crowd_sentiment(sent_ppm, panic_ppm, cnt)

                if is_spike:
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

    async def _execute_decision_on_exchange(
        self,
        persona: PersonaSpec,
        decision: ValidatedDecision,
        virtual_delay_ns: int,
    ) -> None:
        st = self.agents[persona.agent_id]
        act = decision.action
        mark_tick = (
            self.latest_book.mark_price
            if (self.latest_book and self.latest_book.mark_price > 0)
            else 1_000_000
        )

        # 1. Arm / update Standing Guardrail first (<10us C++ exchange-side circuit breaker)
        if decision.guardrail is not None and decision.guardrail.enabled:
            gr = decision.guardrail
            await self.client.set_guardrail(
                SetGuardrailReq(
                    account_id=persona.account_id,
                    enabled=1,
                    cancel_open_on_trip=1,
                    stop_loss_tick=gr.stop_loss_tick,
                    take_profit_tick=gr.take_profit_tick,
                    panic_drop_bps_1s=gr.panic_drop_bps_1s,
                    pull_if_spread_bps_gt=gr.pull_if_spread_bps_gt,
                    exit_ratio_ppm=gr.exit_ratio_ppm,
                    cooldown_ms=1000,
                )
            )

        # 2. Execute primary action
        if act.action_type == "mm_control" and persona.can_control_mm and act.mm_params is not None:
            if self._sim_ts_ns < self.manual_mm_override_until_ns:
                return
            mp = act.mm_params
            req = UpdateMMParamsReq(
                account_id=persona.account_id,
                regime_mode=mp.regime_mode,
                base_spread_bps_x100=mp.base_spread_bps_x100,
                spread_mult_ppm=mp.spread_mult_ppm,
                inventory_skew_gamma_ppm=mp.inventory_skew_gamma_ppm,
                depth_scale_ppm=mp.depth_scale_ppm,
                toxicity_threshold_ppm=mp.toxicity_threshold_ppm,
            )
            await self.client.update_mm_params(req)
            rec = {
                "sim_ts_ns": self._sim_ts_ns,
                "agent_id": persona.agent_id,
                "regime_mode": mp.regime_mode.name,
                "spread_mult": mp.spread_mult_ppm / RATE_SCALE,
                "depth_scale": mp.depth_scale_ppm / RATE_SCALE,
                "toxicity_threshold": mp.toxicity_threshold_ppm / RATE_SCALE,
            }
            self.mm_control_history.append(rec)
            await self._emit_ui("mm_control", rec)
            return

        if act.action_type == "cancel_all":
            await self.client.batch_cancel(persona.account_id)
            return

        if act.action_type in ("market", "limit") and act.size_pct > 0.0:
            side = Side.Buy if act.side == "buy" else Side.Sell
            qty_lots = self._compute_order_qty_lots(persona, act.size_pct, mark_tick, act.reduce_only, side)
            if qty_lots <= 0:
                return
            flags = int(OrderFlags.ReduceOnly) if act.reduce_only else 0
            if act.action_type == "market":
                await self.client.submit_order(
                    account_id=persona.account_id,
                    side=side,
                    order_type=OrderType.Market,
                    tif=TimeInForce.IOC,
                    price=0,
                    qty=qty_lots,
                    flags=flags,
                    virtual_delay_ns=virtual_delay_ns,
                )
            else:
                px = max(1, int(round(mark_tick * (1.0 + act.price_offset_bps / 10_000.0))))
                await self.client.submit_order(
                    account_id=persona.account_id,
                    side=side,
                    order_type=OrderType.Limit,
                    tif=TimeInForce.GTC,
                    price=px,
                    qty=qty_lots,
                    flags=flags,
                    virtual_delay_ns=virtual_delay_ns,
                )
            st.orders_submitted += 1

    def _compute_order_qty_lots(
        self,
        persona: PersonaSpec,
        size_pct: float,
        mark_tick: int,
        reduce_only: bool,
        side: Side,
    ) -> int:
        acct = self.account_states.get(persona.account_id)
        if reduce_only and acct is not None:
            if (side == Side.Sell and acct.position_qty > 0) or (
                side == Side.Buy and acct.position_qty < 0
            ):
                return max(QTY_SCALE // 10, int(round(abs(acct.position_qty) * size_pct)))
            return 0

        if acct is not None:
            equity_usd = max(0.0, (acct.wallet_balance + acct.unrealized_pnl) / QUOTE_SCALE)
        else:
            equity_usd = float(persona.initial_balance_usd)

        # Conservative 65% of max buying power so order passes IMR + taker fee reserve cleanly
        mark_usd = max(1.0, mark_tick / PRICE_SCALE)
        target_notional_usd = equity_usd * persona.max_leverage * 0.65 * size_pct
        contracts = target_notional_usd / mark_usd
        # Cap single order to realistic mid-cap impact (up to 150 contracts per wave)
        contracts = min(contracts, 150.0)
        return max(QTY_SCALE // 2, int(round(contracts * QTY_SCALE)))

    async def _sentiment_sync_loop(self) -> None:
        while self._running:
            await asyncio.sleep(0.5)
            if not self.client.is_connected:
                continue
            sent_ppm, panic_ppm, cnt = self.social_bus.aggregate_ppm(self._sim_ts_ns)
            try:
                await self.client.update_crowd_sentiment(sent_ppm, panic_ppm, cnt)
            except OSError:
                break

    async def _ambient_noise_loop(self) -> None:
        while self._running:
            await asyncio.sleep(self.ambient_noise_interval_s)
            if not self.client.is_connected:
                continue
            self._noise_shock_id += 1
            headline = self._noise_feed.next_headline()
            try:
                await self.client.inject_shock(self._noise_shock_id, headline)
            except OSError:
                break

    async def _emit_ui(self, event_name: str, payload: dict[str, Any]) -> None:
        if self.on_broadcast is not None:
            res = self.on_broadcast(event_name, payload)
            if asyncio.iscoroutine(res):
                await res
