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

SYSTEM_POOL_SPECS: tuple[dict[str, Any], ...] = (
    {
        "account_id": 11,
        "agent_id": "MM-2 Passive",
        "role_title": "Secondary Passive Cushion MM (C++20)",
        "pool_kind": "mm",
        "initial_balance_usd": 20_000_000,
        "max_leverage": 5,
    },
    {
        "account_id": 20,
        "agent_id": "Retail-Hawkes",
        "role_title": "Hawkes Self-Exciting Retail Flow Pool (C++20)",
        "pool_kind": "flow",
        "initial_balance_usd": 100_000_000,
        "max_leverage": 5,
    },
    {
        "account_id": 21,
        "agent_id": "Arb-MeanRev",
        "role_title": "Mean-Reversion / Cross-Venue Arbitrage Pool (C++20)",
        "pool_kind": "flow",
        "initial_balance_usd": 50_000_000,
        "max_leverage": 5,
    },
    {
        "account_id": 22,
        "agent_id": "Momentum-Chaser",
        "role_title": "Breakout Momentum Chaser Pool (C++20)",
        "pool_kind": "flow",
        "initial_balance_usd": 30_000_000,
        "max_leverage": 5,
    },
    {
        "account_id": 99,
        "agent_id": "Human-Whale",
        "role_title": "Human Whale Console Account",
        "pool_kind": "human",
        "initial_balance_usd": 25_000_000,
        "max_leverage": 4,
    },
)


@dataclass
class SystemPoolRuntimeState:
    account_id: int
    agent_id: str
    role_title: str
    pool_kind: str
    initial_balance_usd: int
    max_leverage: int = 5
    eliminated: bool = False
    eliminated_ts_ns: int = 0
    respawn_count: int = 0
    fill_count: int = 0
    maker_fill_count: int = 0
    taker_fill_count: int = 0
    volume_contracts: float = 0.0
    volume_notional_usd: float = 0.0
    buy_volume_usd: float = 0.0
    sell_volume_usd: float = 0.0
    closed_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    gross_profit_usd: float = 0.0
    gross_loss_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    peak_equity_usd: float = 0.0
    max_drawdown_pct: float = 0.0
    _sim_pos_qty: float = 0.0
    _sim_avg_entry: float = 0.0
    equity_curve: list[list[float]] = field(default_factory=list)
    recent_fills: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.peak_equity_usd <= 0.0:
            self.peak_equity_usd = float(self.initial_balance_usd)

    def reset_metrics(self) -> None:
        self.eliminated = False
        self.eliminated_ts_ns = 0
        self.respawn_count = 0
        self.fill_count = 0
        self.maker_fill_count = 0
        self.taker_fill_count = 0
        self.volume_contracts = 0.0
        self.volume_notional_usd = 0.0
        self.buy_volume_usd = 0.0
        self.sell_volume_usd = 0.0
        self.closed_trades = 0
        self.winning_trades = 0
        self.losing_trades = 0
        self.gross_profit_usd = 0.0
        self.gross_loss_usd = 0.0
        self.realized_pnl_usd = 0.0
        self.peak_equity_usd = float(self.initial_balance_usd)
        self.max_drawdown_pct = 0.0
        self._sim_pos_qty = 0.0
        self._sim_avg_entry = 0.0
        self.equity_curve.clear()
        self.recent_fills.clear()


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
    eliminated_ts_ns: int = 0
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
    # Per-desk execution & quant performance metrics
    fill_count: int = 0
    maker_fill_count: int = 0
    taker_fill_count: int = 0
    volume_contracts: float = 0.0
    volume_notional_usd: float = 0.0
    buy_volume_usd: float = 0.0
    sell_volume_usd: float = 0.0
    closed_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    gross_profit_usd: float = 0.0
    gross_loss_usd: float = 0.0
    realized_pnl_usd: float = 0.0
    peak_equity_usd: float = 0.0
    max_drawdown_pct: float = 0.0
    _sim_pos_qty: float = 0.0
    _sim_avg_entry: float = 0.0
    equity_curve: list[list[float]] = field(default_factory=list)
    recent_fills: list[dict[str, Any]] = field(default_factory=list)
    recent_thoughts: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if self.peak_equity_usd <= 0.0:
            self.peak_equity_usd = float(self.persona.initial_balance_usd)

    def reset_metrics(self) -> None:
        self.fill_count = 0
        self.maker_fill_count = 0
        self.taker_fill_count = 0
        self.volume_contracts = 0.0
        self.volume_notional_usd = 0.0
        self.buy_volume_usd = 0.0
        self.sell_volume_usd = 0.0
        self.closed_trades = 0
        self.winning_trades = 0
        self.losing_trades = 0
        self.gross_profit_usd = 0.0
        self.gross_loss_usd = 0.0
        self.realized_pnl_usd = 0.0
        self.peak_equity_usd = float(self.persona.initial_balance_usd)
        self.max_drawdown_pct = 0.0
        self._sim_pos_qty = 0.0
        self._sim_avg_entry = 0.0
        self.equity_curve.clear()
        self.recent_fills.clear()
        self.recent_thoughts.clear()
        self.eliminated_ts_ns = 0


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
        self.system_pools: dict[int, SystemPoolRuntimeState] = {
            int(sp["account_id"]): SystemPoolRuntimeState(**sp) for sp in SYSTEM_POOL_SPECS
        }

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
        self._ambient_wake_event = asyncio.Event()
        self._ambient_task: Optional[asyncio.Task[None]] = None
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

    async def cancel_pending_wakeups(self, *, reset_metrics: bool = True) -> None:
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
            if reset_metrics:
                st.reset_metrics()
        if reset_metrics:
            for sp in self.system_pools.values():
                sp.reset_metrics()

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
            st.reset_metrics()
        for sp in self.system_pools.values():
            sp.reset_metrics()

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
            self._ambient_task = asyncio.create_task(self._ambient_noise_loop())
            self._bg_tasks.append(self._ambient_task)

    def set_ambient_interval(self, interval_s: float) -> float:
        """Hot-updates the organic ambient wire cadence (0 = muted, else 5..300s)."""
        val = float(interval_s)
        if not math.isfinite(val) or val <= 0.0:
            val = 0.0
        else:
            val = max(5.0, min(300.0, val))
        self.ambient_noise_interval_s = val
        self._ambient_wake_event.set()
        if val > 0.0 and self._running and (self._ambient_task is None or self._ambient_task.done()):
            self._ambient_task = asyncio.create_task(self._ambient_noise_loop())
            self._bg_tasks.append(self._ambient_task)
        return val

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
            aid = self.acct_to_agent.get(ev.account_id)
            if aid and aid in self.agents:
                st = self.agents[aid]
                if ev.is_eliminated:
                    if not st.eliminated:
                        st.eliminated_ts_ns = int(ev.sim_ts_ns or self._sim_ts_ns)
                    st.eliminated = True
                    st._sim_pos_qty = 0.0
                    st._sim_avg_entry = 0.0
                elif ev.position_qty == 0 and abs(st._sim_pos_qty) > 1e-6:
                    st._sim_pos_qty = 0.0
                    st._sim_avg_entry = 0.0
                self._record_account_equity_sample(st, ev, float(st.persona.initial_balance_usd))
            elif ev.account_id in self.system_pools:
                sp = self.system_pools[ev.account_id]
                if ev.is_eliminated:
                    if not sp.eliminated:
                        sp.eliminated_ts_ns = int(ev.sim_ts_ns or self._sim_ts_ns)
                    sp.eliminated = True
                    sp._sim_pos_qty = 0.0
                    sp._sim_avg_entry = 0.0
                else:
                    if sp.eliminated:
                        sp.eliminated = False
                        sp.eliminated_ts_ns = 0
                        sp.respawn_count += 1
                    if ev.position_qty == 0 and abs(sp._sim_pos_qty) > 1e-6:
                        sp._sim_pos_qty = 0.0
                        sp._sim_avg_entry = 0.0
                self._record_account_equity_sample(sp, ev, float(sp.initial_balance_usd))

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
                st_liq = self.agents[aid]
                if not st_liq.eliminated_ts_ns:
                    st_liq.eliminated_ts_ns = int(ev.sim_ts_ns or self._sim_ts_ns)
                st_liq.eliminated = True
            elif ev.account_id in self.system_pools:
                sp_liq = self.system_pools[ev.account_id]
                if not sp_liq.eliminated_ts_ns:
                    sp_liq.eliminated_ts_ns = int(ev.sim_ts_ns or self._sim_ts_ns)
                sp_liq.eliminated = True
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

    def _record_account_equity_sample(
        self,
        st: AgentRuntimeState | SystemPoolRuntimeState,
        ev: AccountStateEvent,
        initial_balance_usd: float,
    ) -> None:
        equity = (ev.wallet_balance + ev.unrealized_pnl) / QUOTE_SCALE
        pos = ev.position_qty / QTY_SCALE
        if st.peak_equity_usd <= 0.0:
            st.peak_equity_usd = max(initial_balance_usd, equity)
        if equity > st.peak_equity_usd:
            st.peak_equity_usd = equity
        if st.peak_equity_usd > 0.0:
            dd = max(0.0, (st.peak_equity_usd - equity) / st.peak_equity_usd * 100.0)
            if dd > st.max_drawdown_pct:
                st.max_drawdown_pct = dd
        ts = int(ev.sim_ts_ns or self._sim_ts_ns)
        curve = st.equity_curve
        should_append = False
        if not curve:
            should_append = True
        else:
            last_ts, last_eq, _ = curve[-1]
            if ts < last_ts:
                curve.clear()
                should_append = True
            elif ts - last_ts >= 1_000_000_000:
                should_append = True
            elif abs(equity - last_eq) >= max(1.0, abs(last_eq) * 0.005):
                should_append = True
        if should_append:
            curve.append([ts, round(equity, 2), round(pos, 3)])
            if len(curve) > 600:
                # Preserve origin + decimate older half while keeping recent tail high-res
                head = curve[:300:2]
                st.equity_curve = head + curve[300:]

    def _apply_local_trade_position(self, te: TradeEvent) -> None:
        """Keeps local position cache and per-desk/system-pool volume & win-rate metrics synchronized."""
        if te.qty <= 0 or te.price <= 0:
            return
        px = te.price / PRICE_SCALE
        qty = te.qty / QTY_SCALE
        notional = px * qty
        # Exact fixed-point notional (QUOTE_SCALE == PRICE_SCALE * QTY_SCALE, matches C++ calc_notional)
        exec_notional_q = int(te.price) * int(te.qty)
        for acct_id, side_mult, is_maker in (
            (te.taker_acct, 1 if te.aggressor_side == Side.Buy else -1, False),
            (te.maker_acct, -1 if te.aggressor_side == Side.Buy else 1, True),
        ):
            st_ev = self.account_states.get(acct_id)
            if st_ev is not None:
                # Keep entry_notional atomically synchronized with position_qty on every fill
                # (mirrors C++ risk_engine.hpp weighted-average accounting so AVG never tears!)
                old_pos = st_ev.position_qty
                delta = side_mult * te.qty
                new_pos = old_pos + delta
                if old_pos == 0 or (old_pos > 0 and delta > 0) or (old_pos < 0 and delta < 0):
                    st_ev.entry_notional += exec_notional_q
                else:
                    old_abs = abs(old_pos)
                    fill_abs = abs(delta)
                    if fill_abs < old_abs:
                        closed_entry = (st_ev.entry_notional * fill_abs) // old_abs
                        st_ev.entry_notional = max(0, st_ev.entry_notional - closed_entry)
                    elif fill_abs == old_abs:
                        st_ev.entry_notional = 0
                    else:
                        rem_abs = fill_abs - old_abs
                        st_ev.entry_notional = int(te.price) * int(rem_abs)
                st_ev.position_qty = new_pos

            st: Optional[AgentRuntimeState | SystemPoolRuntimeState] = None
            aid = self.acct_to_agent.get(acct_id)
            if aid and aid in self.agents:
                st = self.agents[aid]
            elif acct_id in self.system_pools:
                st = self.system_pools[acct_id]
            if st is None:
                continue
            st.fill_count += 1
            if is_maker:
                st.maker_fill_count += 1
            else:
                st.taker_fill_count += 1
            st.volume_contracts += qty
            st.volume_notional_usd += notional
            if side_mult > 0:
                st.buy_volume_usd += notional
            else:
                st.sell_volume_usd += notional

            prev_pos = st._sim_pos_qty
            signed_qty = float(side_mult) * qty
            closing = False
            realized_pnl = 0.0
            if prev_pos == 0.0 or (prev_pos > 0.0 and signed_qty > 0.0) or (prev_pos < 0.0 and signed_qty < 0.0):
                new_abs = abs(prev_pos) + qty
                st._sim_avg_entry = (
                    (abs(prev_pos) * st._sim_avg_entry + qty * px) / new_abs if new_abs > 1e-12 else 0.0
                )
                st._sim_pos_qty = prev_pos + signed_qty
            else:
                closing = True
                close_qty = min(abs(prev_pos), qty)
                if prev_pos > 0.0:
                    realized_pnl = (px - st._sim_avg_entry) * close_qty
                else:
                    realized_pnl = (st._sim_avg_entry - px) * close_qty
                st.realized_pnl_usd += realized_pnl
                st.closed_trades += 1
                if realized_pnl > 1e-6:
                    st.winning_trades += 1
                    st.gross_profit_usd += realized_pnl
                elif realized_pnl < -1e-6:
                    st.losing_trades += 1
                    st.gross_loss_usd += abs(realized_pnl)

                rem = prev_pos + signed_qty
                if abs(rem) <= 1e-9:
                    st._sim_pos_qty = 0.0
                    st._sim_avg_entry = 0.0
                elif (prev_pos > 0.0 and rem < 0.0) or (prev_pos < 0.0 and rem > 0.0):
                    st._sim_pos_qty = rem
                    st._sim_avg_entry = px
                else:
                    st._sim_pos_qty = rem

            st.recent_fills.append(
                {
                    "sim_ts_ns": te.sim_ts_ns,
                    "side": "buy" if side_mult > 0 else "sell",
                    "role": "maker" if is_maker else "taker",
                    "price": round(px, 4),
                    "qty": round(qty, 4),
                    "notional_usd": round(notional, 2),
                    "realized_pnl_usd": round(realized_pnl, 2) if closing else None,
                }
            )
            if len(st.recent_fills) > 80:
                st.recent_fills = st.recent_fills[-80:]

    def build_system_pools_summary(self) -> list[dict[str, Any]]:
        """Builds a compact live leaderboard snapshot for off-leaderboard system/engine pools."""
        rows: list[dict[str, Any]] = []
        for sp in self.system_pools.values():
            acct = self.account_states.get(sp.account_id)
            if acct is not None:
                wallet_usd = acct.wallet_balance / QUOTE_SCALE
                upnl_usd = acct.unrealized_pnl / QUOTE_SCALE
                equity_usd = wallet_usd + upnl_usd
                pos_qty = acct.position_qty / QTY_SCALE
                liq_price = acct.liq_price / PRICE_SCALE
                realized_fee_usd = acct.realized_fee_total / QUOTE_SCALE
                avg_entry = (
                    (acct.entry_notional / QUOTE_SCALE) / abs(pos_qty)
                    if abs(pos_qty) > 1e-9 and acct.entry_notional > 0
                    else (sp._sim_avg_entry if abs(pos_qty) > 1e-9 else 0.0)
                )
            else:
                wallet_usd = float(sp.initial_balance_usd)
                upnl_usd = 0.0
                equity_usd = wallet_usd
                pos_qty = sp._sim_pos_qty
                liq_price = 0.0
                realized_fee_usd = 0.0
                avg_entry = sp._sim_avg_entry
            pnl_pct = (
                (equity_usd - float(sp.initial_balance_usd)) / float(sp.initial_balance_usd) * 100.0
                if sp.initial_balance_usd > 0
                else 0.0
            )
            rows.append(
                {
                    "account_id": sp.account_id,
                    "agent_id": sp.agent_id,
                    "role_title": sp.role_title,
                    "pool_kind": sp.pool_kind,
                    "initial": sp.initial_balance_usd,
                    "max_leverage": sp.max_leverage,
                    "wallet_usd": round(wallet_usd, 2),
                    "unrealized_pnl_usd": round(upnl_usd, 2),
                    "equity_usd": round(equity_usd, 2),
                    "pnl_pct": round(pnl_pct, 2),
                    "position_qty": round(pos_qty, 4),
                    "avg_entry_price": round(avg_entry, 4),
                    "liq_price": round(liq_price, 4),
                    "realized_fee_usd": round(realized_fee_usd, 2),
                    "volume_usd": round(sp.volume_notional_usd, 2),
                    "volume_contracts": round(sp.volume_contracts, 3),
                    "fills": sp.fill_count,
                    "closed_trades": sp.closed_trades,
                    "win_rate_pct": (
                        round(sp.winning_trades / sp.closed_trades * 100.0, 1)
                        if sp.closed_trades > 0
                        else None
                    ),
                    "max_drawdown_pct": round(sp.max_drawdown_pct, 2),
                    "status": "ELIMINATED" if sp.eliminated else "ALIVE",
                    "respawn_count": sp.respawn_count,
                    "is_system_pool": True,
                }
            )
        return rows

    def build_equity_curves_snapshot(self, max_points: int = 160) -> dict[str, dict[str, Any]]:
        """Compact per-desk equity curves (AI desks + Human Whale) for Multi-Bot Equity Race hydration."""
        limit = max(20, int(max_points))
        out: dict[str, dict[str, Any]] = {}

        def _downsample(pts: list[list[float]]) -> list[list[float]]:
            n = len(pts)
            if n <= limit:
                return [list(p) for p in pts]
            step = (n - 1) / float(limit - 1)
            picked = [list(pts[int(round(i * step))]) for i in range(limit - 1)]
            picked.append(list(pts[-1]))
            return picked

        for st in self.agents.values():
            out[str(st.persona.account_id)] = {
                "points": _downsample(st.equity_curve),
                "eliminated_ts_ns": int(st.eliminated_ts_ns),
            }
        hw = self.system_pools.get(99)
        if hw is not None:
            out["99"] = {
                "points": _downsample(hw.equity_curve),
                "eliminated_ts_ns": int(hw.eliminated_ts_ns),
            }
        return out

    def build_desk_detail(
        self,
        *,
        account_id: Optional[int] = None,
        agent_id: str = "",
    ) -> Optional[dict[str, Any]]:
        """Builds a complete quantitative profile & history payload for an AI desk or system engine pool."""
        target_aid = agent_id.strip()
        if not target_aid and account_id is not None:
            target_aid = self.acct_to_agent.get(int(account_id), "")
        st = self.agents.get(target_aid)
        if st is None:
            # Check off-leaderboard system engine pools (MM-2, Hawkes, MeanRev, Momentum, Human-Whale)
            sp: Optional[SystemPoolRuntimeState] = None
            if account_id is not None and int(account_id) in self.system_pools:
                sp = self.system_pools[int(account_id)]
            elif target_aid:
                for cand in self.system_pools.values():
                    if cand.agent_id == target_aid:
                        sp = cand
                        break
            if sp is None:
                return None
            return self._build_system_pool_detail(sp)
        p = st.persona
        acct = self.account_states.get(p.account_id)
        if acct is not None:
            wallet_usd = acct.wallet_balance / QUOTE_SCALE
            upnl_usd = acct.unrealized_pnl / QUOTE_SCALE
            equity_usd = wallet_usd + upnl_usd
            pos_qty = acct.position_qty / QTY_SCALE
            liq_price = acct.liq_price / PRICE_SCALE
            realized_fee_usd = acct.realized_fee_total / QUOTE_SCALE
            avg_entry = (
                (acct.entry_notional / QUOTE_SCALE) / abs(pos_qty)
                if abs(pos_qty) > 1e-9 and acct.entry_notional > 0
                else (st._sim_avg_entry if abs(pos_qty) > 1e-9 else 0.0)
            )
        else:
            wallet_usd = float(p.initial_balance_usd)
            upnl_usd = 0.0
            equity_usd = wallet_usd
            pos_qty = st._sim_pos_qty
            liq_price = 0.0
            realized_fee_usd = 0.0
            avg_entry = st._sim_avg_entry

        pnl_usd = equity_usd - float(p.initial_balance_usd)
        pnl_pct = (pnl_usd / float(p.initial_balance_usd) * 100.0) if p.initial_balance_usd > 0 else 0.0
        win_rate_pct = (
            round(st.winning_trades / st.closed_trades * 100.0, 1)
            if st.closed_trades > 0
            else None
        )
        profit_factor: Optional[float] | str = (
            round(st.gross_profit_usd / st.gross_loss_usd, 2)
            if st.gross_loss_usd > 1e-6
            else ("inf" if st.gross_profit_usd > 1e-6 else None)
        )
        cost_summary = self.router.cost.summary()
        llm_cost_usd = float((cost_summary.get("cost_by_agent_usd") or {}).get(p.agent_id, 0.0))
        llm_calls = int((cost_summary.get("calls_by_agent") or {}).get(p.agent_id, 0))

        curve = list(st.equity_curve)
        if not curve:
            curve = [[self._sim_ts_ns, round(equity_usd, 2), round(pos_qty, 3)]]
        elif abs(curve[-1][1] - round(equity_usd, 2)) >= 0.01:
            curve.append([self._sim_ts_ns, round(equity_usd, 2), round(pos_qty, 3)])

        posts = [
            {
                "post_id": post.post_id,
                "sim_ts_ns": post.sim_ts_ns,
                "author": post.author,
                "account_id": post.account_id,
                "social_post": post.social_post,
                "sentiment": round(post.sentiment, 3),
            }
            for post in self.social_bus.all_posts
            if post.author == p.agent_id
        ][-60:]

        return {
            "agent_id": p.agent_id,
            "account_id": p.account_id,
            "role_title": p.role_title,
            "tier": p.tier,
            "strategy_style": p.strategy_style,
            "model_provider": p.model_provider,
            "model_name": p.model_name,
            "is_custom": p.is_custom,
            "max_leverage": p.max_leverage,
            "initial_balance_usd": p.initial_balance_usd,
            "budget_rmb": round(p.budget_usd * 7.2, 2),
            "status": "ELIMINATED" if st.eliminated else "ALIVE",
            "wallet_usd": round(wallet_usd, 2),
            "unrealized_pnl_usd": round(upnl_usd, 2),
            "realized_pnl_usd": round(st.realized_pnl_usd, 2),
            "equity_usd": round(equity_usd, 2),
            "pnl_usd": round(pnl_usd, 2),
            "pnl_pct": round(pnl_pct, 2),
            "peak_equity_usd": round(st.peak_equity_usd, 2),
            "max_drawdown_pct": round(st.max_drawdown_pct, 2),
            "position_qty": round(pos_qty, 4),
            "avg_entry_price": round(avg_entry, 4),
            "liq_price": round(liq_price, 4),
            "realized_fee_usd": round(realized_fee_usd, 2),
            "fills": st.fill_count,
            "maker_fills": st.maker_fill_count,
            "taker_fills": st.taker_fill_count,
            "volume_contracts": round(st.volume_contracts, 3),
            "volume_usd": round(st.volume_notional_usd, 2),
            "buy_volume_usd": round(st.buy_volume_usd, 2),
            "sell_volume_usd": round(st.sell_volume_usd, 2),
            "closed_trades": st.closed_trades,
            "winning_trades": st.winning_trades,
            "losing_trades": st.losing_trades,
            "win_rate_pct": win_rate_pct,
            "profit_factor": profit_factor,
            "wakeups": st.wakeup_count,
            "orders_submitted": st.orders_submitted,
            "guardrail_trips": st.guardrail_trips,
            "llm_calls": llm_calls,
            "llm_cost_usd": round(llm_cost_usd, 6),
            "llm_cost_rmb": round(llm_cost_usd * 7.2, 4),
            "equity_curve": curve,
            "recent_fills": list(st.recent_fills),
            "recent_thoughts": list(st.recent_thoughts),
            "recent_posts": posts,
            "is_system_pool": False,
        }

    def _build_system_pool_detail(self, sp: SystemPoolRuntimeState) -> dict[str, Any]:
        acct = self.account_states.get(sp.account_id)
        if acct is not None:
            wallet_usd = acct.wallet_balance / QUOTE_SCALE
            upnl_usd = acct.unrealized_pnl / QUOTE_SCALE
            equity_usd = wallet_usd + upnl_usd
            pos_qty = acct.position_qty / QTY_SCALE
            liq_price = acct.liq_price / PRICE_SCALE
            realized_fee_usd = acct.realized_fee_total / QUOTE_SCALE
            avg_entry = (
                (acct.entry_notional / QUOTE_SCALE) / abs(pos_qty)
                if abs(pos_qty) > 1e-9 and acct.entry_notional > 0
                else (sp._sim_avg_entry if abs(pos_qty) > 1e-9 else 0.0)
            )
        else:
            wallet_usd = float(sp.initial_balance_usd)
            upnl_usd = 0.0
            equity_usd = wallet_usd
            pos_qty = sp._sim_pos_qty
            liq_price = 0.0
            realized_fee_usd = 0.0
            avg_entry = sp._sim_avg_entry

        pnl_usd = equity_usd - float(sp.initial_balance_usd)
        pnl_pct = (pnl_usd / float(sp.initial_balance_usd) * 100.0) if sp.initial_balance_usd > 0 else 0.0
        win_rate_pct = (
            round(sp.winning_trades / sp.closed_trades * 100.0, 1)
            if sp.closed_trades > 0
            else None
        )
        profit_factor: Optional[float] | str = (
            round(sp.gross_profit_usd / sp.gross_loss_usd, 2)
            if sp.gross_loss_usd > 1e-6
            else ("inf" if sp.gross_profit_usd > 1e-6 else None)
        )
        curve = list(sp.equity_curve)
        if not curve:
            curve = [[self._sim_ts_ns, round(equity_usd, 2), round(pos_qty, 3)]]
        elif abs(curve[-1][1] - round(equity_usd, 2)) >= 0.01:
            curve.append([self._sim_ts_ns, round(equity_usd, 2), round(pos_qty, 3)])

        return {
            "agent_id": sp.agent_id,
            "account_id": sp.account_id,
            "role_title": sp.role_title,
            "tier": 0,
            "pool_kind": sp.pool_kind,
            "strategy_style": sp.pool_kind,
            "model_provider": "cpp20" if sp.pool_kind != "human" else "human",
            "model_name": "engine-bot" if sp.pool_kind != "human" else "console",
            "is_custom": False,
            "is_system_pool": True,
            "respawn_count": sp.respawn_count,
            "max_leverage": sp.max_leverage,
            "initial_balance_usd": sp.initial_balance_usd,
            "budget_rmb": 0.0,
            "status": "ELIMINATED" if sp.eliminated else "ALIVE",
            "wallet_usd": round(wallet_usd, 2),
            "unrealized_pnl_usd": round(upnl_usd, 2),
            "realized_pnl_usd": round(sp.realized_pnl_usd, 2),
            "equity_usd": round(equity_usd, 2),
            "pnl_usd": round(pnl_usd, 2),
            "pnl_pct": round(pnl_pct, 2),
            "peak_equity_usd": round(sp.peak_equity_usd, 2),
            "max_drawdown_pct": round(sp.max_drawdown_pct, 2),
            "position_qty": round(pos_qty, 4),
            "avg_entry_price": round(avg_entry, 4),
            "liq_price": round(liq_price, 4),
            "realized_fee_usd": round(realized_fee_usd, 2),
            "fills": sp.fill_count,
            "maker_fills": sp.maker_fill_count,
            "taker_fills": sp.taker_fill_count,
            "volume_contracts": round(sp.volume_contracts, 3),
            "volume_usd": round(sp.volume_notional_usd, 2),
            "buy_volume_usd": round(sp.buy_volume_usd, 2),
            "sell_volume_usd": round(sp.sell_volume_usd, 2),
            "closed_trades": sp.closed_trades,
            "winning_trades": sp.winning_trades,
            "losing_trades": sp.losing_trades,
            "win_rate_pct": win_rate_pct,
            "profit_factor": profit_factor,
            "wakeups": 0,
            "orders_submitted": sp.fill_count,
            "guardrail_trips": 0,
            "llm_calls": 0,
            "llm_cost_usd": 0.0,
            "llm_cost_rmb": 0.0,
            "equity_curve": curve,
            "recent_fills": list(sp.recent_fills),
            "recent_thoughts": [],
            "recent_posts": [],
        }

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
            if len(self.private_thoughts) > 600:
                self.private_thoughts = self.private_thoughts[-600:]
            st.recent_thoughts.append(thought_record)
            if len(st.recent_thoughts) > 80:
                st.recent_thoughts = st.recent_thoughts[-80:]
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
            self._ambient_wake_event.clear()
            interval = float(self.ambient_noise_interval_s)
            if interval <= 0.0:
                await self._ambient_wake_event.wait()
                continue
            try:
                await asyncio.wait_for(self._ambient_wake_event.wait(), timeout=interval)
                # Interval changed dynamically — restart sleep with updated cadence
                continue
            except asyncio.TimeoutError:
                pass
            if not self._running or self.ambient_noise_interval_s <= 0.0:
                continue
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
