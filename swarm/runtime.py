"""Process 3: swanpit-swarm unified runtime (IPC client + Scheduler + God Console WS Gateway)."""

from __future__ import annotations

import asyncio
import json
import os
import signal
from typing import Any, Optional, TextIO

from .autopsy import generate_crash_autopsy
from .client.ipc_client import AsyncExchangeClient
from .client.wire import (
    AccountRoleFlags,
    AccountStateEvent,
    BookL2Snapshot,
    ClockCommand,
    ClockMode,
    GuardrailTriggeredEvent,
    LiquidationEvent,
    MMRegimeMode,
    MsgType,
    OrderType,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    RATE_SCALE,
    Side,
    TelemetryEvent,
    TimeInForce,
    TradeEvent,
    UpdateMMParamsReq,
)
from .llm_router import LLMRouter
from .personas.catalog import get_default_personas
from .social_bus import MarketSquareBus
from .ws_server import SwanPitWSServer
from .scheduler import SwarmScheduler

HUMAN_WHALE_ACCOUNT_ID = 99


class SwarmRuntime:
    """High-level coordinator for Process 3 (swanpit-swarm)."""

    def __init__(
        self,
        uds_path: str = "/tmp/swanpit/exchange.sock",
        tcp_host: Optional[str] = None,
        tcp_port: int = 0,
        shm_name: str = "/swanpit_md_ring",
        provider: str = "demo",
        model: str = "demo-v1",
        clock_mode: ClockMode = ClockMode.RealtimeTheatre,
        ws_host: str = "127.0.0.1",
        ws_port: int = 8765,
        enable_ws: bool = True,
        max_budget_usd: float = 0.05,
        ambient_noise_interval_s: float = 18.0,
        delay_scale: float = 1.0,
        fair_play_delay_ms: Optional[int] = None,
        record_cog_path: Optional[str] = None,
    ) -> None:
        self.client = AsyncExchangeClient(
            uds_path=uds_path,
            tcp_host=tcp_host,
            tcp_port=tcp_port,
            shm_name=shm_name,
        )
        self.personas = get_default_personas(provider=provider)
        self.router = LLMRouter(
            default_provider=provider,
            default_model=model,
            max_budget_usd=max_budget_usd,
        )
        self.social_bus = MarketSquareBus()
        self.enable_ws = enable_ws
        self.ws_server = SwanPitWSServer(
            host=ws_host,
            port=ws_port,
            snapshot_hz=25.0,
            command_handler=self.handle_god_command,
        )
        self.scheduler = SwarmScheduler(
            client=self.client,
            personas=self.personas,
            router=self.router,
            social_bus=self.social_bus,
            clock_mode=clock_mode,
            fair_play_delay_ms=fair_play_delay_ms,
            delay_scale=delay_scale,
            ambient_noise_interval_s=ambient_noise_interval_s,
            on_broadcast=self._broadcast_ui,
        )
        self._god_shock_id = 1
        self._human_registered = False
        self._record_cog_path = record_cog_path
        self._cog_file: Optional[TextIO] = None

    async def start(self, enable_ambient_noise: bool = True) -> bool:
        self.client.on_event(self._on_exchange_event)
        if not await self.client.connect(timeout_s=5.0):
            return False

        await self.scheduler.bootstrap_accounts()
        await self._ensure_human_whale_account()

        if self._record_cog_path:
            os.makedirs(os.path.dirname(os.path.abspath(self._record_cog_path)), exist_ok=True)
            self._cog_file = open(self._record_cog_path, "w", encoding="utf-8")

        if self.enable_ws:
            await self.ws_server.start()

        self.scheduler.start_background_tasks(enable_ambient_noise=enable_ambient_noise)
        return True

    async def stop(self) -> None:
        if self._cog_file is not None:
            try:
                autopsy = generate_crash_autopsy(self.scheduler)
                self._cog_file.write(
                    json.dumps({"type": "autopsy", "sim_ts_ns": self.scheduler._sim_ts_ns, "data": autopsy}, ensure_ascii=False)
                    + "\n"
                )
                self._cog_file.flush()
            except Exception:
                pass
            self._cog_file.close()
            self._cog_file = None
        await self.scheduler.stop()
        if self.enable_ws:
            await self.ws_server.stop()
        await self.client.close()

    async def _ensure_human_whale_account(self) -> None:
        if self._human_registered:
            return
        # Registered anonymously as a regular exchange account — AI desks can NEVER detect human origin
        await self.client.register_account(
            account_id=HUMAN_WHALE_ACCOUNT_ID,
            initial_balance_quote=6_000_000 * QUOTE_SCALE,
            max_leverage=4,
            mmr_ppm=10_000,
            maker_fee_ppm=-50,
            taker_fee_ppm=400,
            role_flags=int(AccountRoleFlags.HumanWhale),
        )
        self._human_registered = True

    def _record_cog_event(self, event_type: str, data: dict[str, Any]) -> None:
        if self._cog_file is None:
            return
        try:
            sim_ts = int(data.get("sim_ts_ns", self.scheduler._sim_ts_ns))
            self._cog_file.write(
                json.dumps({"type": event_type, "sim_ts_ns": sim_ts, "data": data}, ensure_ascii=False)
                + "\n"
            )
            self._cog_file.flush()
        except Exception:
            pass

    async def _broadcast_ui(self, event_type: str, data: dict[str, Any]) -> None:
        self._record_cog_event(event_type, data)
        if self.enable_ws:
            await self.ws_server.broadcast(event_type, data)

    async def _on_exchange_event(self, msg_type: MsgType, ev: Any) -> None:
        await self.scheduler.handle_exchange_event(msg_type, ev)
        if msg_type == MsgType.AccountStateEvent:
            assert isinstance(ev, AccountStateEvent)
            acct_payload = {
                "sim_ts_ns": ev.sim_ts_ns,
                "account_id": ev.account_id,
                "agent_id": self.scheduler.acct_to_agent.get(ev.account_id, f"Acct-{ev.account_id}"),
                "wallet_usd": ev.wallet_balance / QUOTE_SCALE,
                "position_qty": ev.position_qty / QTY_SCALE,
                "unrealized_pnl_usd": ev.unrealized_pnl / QUOTE_SCALE,
                "liq_price": ev.liq_price / PRICE_SCALE,
                "is_eliminated": ev.is_eliminated,
            }
            self._record_cog_event("account_state", acct_payload)
            if self.enable_ws and self.ws_server.client_count > 0:
                await self.ws_server.broadcast("account_state", acct_payload)
            return

        if not self.enable_ws or self.ws_server.client_count == 0:
            return

        if msg_type == MsgType.BookL2Snapshot:
            assert isinstance(ev, BookL2Snapshot)
            await self.ws_server.broadcast(
                "book_l2",
                {
                    "seq_no": ev.seq_no,
                    "sim_ts_ns": ev.sim_ts_ns,
                    "best_bid": ev.best_bid / PRICE_SCALE,
                    "best_ask": ev.best_ask / PRICE_SCALE,
                    "mid_price": ev.mid_price / PRICE_SCALE,
                    "mark_price": ev.mark_price / PRICE_SCALE,
                    "last_trade_price": ev.last_trade_price / PRICE_SCALE,
                    "spread_bps": ev.spread_bps_x100 / 100.0,
                    "obi": ev.obi_ppm / RATE_SCALE,
                    "ofi": ev.ofi_ppm / RATE_SCALE,
                    "liq_evap_pct": ev.liq_evap_ppm / 10_000.0,
                    "bids": [[lv.price / PRICE_SCALE, lv.qty / QTY_SCALE] for lv in ev.bids],
                    "asks": [[lv.price / PRICE_SCALE, lv.qty / QTY_SCALE] for lv in ev.asks],
                },
                throttle_snapshot=True,
            )
        elif msg_type == MsgType.TradeEvent:
            assert isinstance(ev, TradeEvent)
            await self.ws_server.broadcast(
                "trade",
                {
                    "trade_id": ev.trade_id,
                    "sim_ts_ns": ev.sim_ts_ns,
                    "price": ev.price / PRICE_SCALE,
                    "qty": ev.qty / QTY_SCALE,
                    "maker_acct": ev.maker_acct,
                    "taker_acct": ev.taker_acct,
                    "side": "buy" if ev.aggressor_side == Side.Buy else "sell",
                    "flags": ev.flags,
                },
            )
        elif msg_type == MsgType.LiquidationEvent:
            assert isinstance(ev, LiquidationEvent)
            await self.ws_server.broadcast(
                "liquidation",
                {
                    "sim_ts_ns": ev.sim_ts_ns,
                    "account_id": ev.account_id,
                    "agent_id": self.scheduler.acct_to_agent.get(ev.account_id, f"Acct-{ev.account_id}"),
                    "side": "long" if ev.liquidated_pos_side == Side.Buy else "short",
                    "qty": ev.qty / QTY_SCALE,
                    "exec_price": ev.exec_price / PRICE_SCALE,
                    "loss_usd": ev.loss_quote / QUOTE_SCALE,
                    "backstop_absorbed_usd": ev.backstop_absorbed_quote / QUOTE_SCALE,
                    "total_backstop_usd": ev.total_backstop_loss_quote / QUOTE_SCALE,
                    "cascade_depth": ev.cascade_depth,
                },
            )
        elif msg_type == MsgType.GuardrailTriggeredEvent:
            assert isinstance(ev, GuardrailTriggeredEvent)
            await self.ws_server.broadcast(
                "guardrail",
                {
                    "sim_ts_ns": ev.sim_ts_ns,
                    "account_id": ev.account_id,
                    "agent_id": self.scheduler.acct_to_agent.get(ev.account_id, f"Acct-{ev.account_id}"),
                    "reason": ev.reason.name,
                    "trigger_price": ev.trigger_price / PRICE_SCALE,
                    "exec_qty": ev.exec_qty / QTY_SCALE,
                    "latency_us": ev.trigger_latency_ns / 1000.0,
                },
            )
        elif msg_type == MsgType.TelemetryEvent:
            assert isinstance(ev, TelemetryEvent)
            await self.ws_server.broadcast(
                "telemetry",
                {
                    "sim_ts_ns": ev.sim_ts_ns,
                    "ofi": ev.ofi_ppm / RATE_SCALE,
                    "liq_evap_pct": ev.liq_evap_ppm / 10_000.0,
                    "backstop_total_usd": ev.backstop_total_quote / QUOTE_SCALE,
                    "total_trades": ev.total_trades,
                    "total_liquidations": ev.total_liquidations,
                    "llm_cost": self.router.cost.summary(),
                },
            )

    async def handle_god_command(self, cmd: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Processes God Console commands arriving over WebSocket from SwanPit Studio."""
        action = str(cmd.get("cmd", "")).strip().lower()

        if action == "inject_shock":
            headline = str(cmd.get("headline", "")).strip()
            if not headline:
                return {"type": "cmd_error", "error": "headline required"}
            self._god_shock_id += 1
            await self.client.inject_shock(self._god_shock_id, headline)
            return {"type": "cmd_ack", "cmd": "inject_shock", "shock_id": self._god_shock_id}

        if action == "human_whale_order":
            await self._ensure_human_whale_account()
            side = Side.Sell if str(cmd.get("side", "sell")).lower() == "sell" else Side.Buy
            qty_contracts = max(0.1, float(cmd.get("qty", 50.0)))
            otype_str = str(cmd.get("order_type", "market")).lower()
            otype = OrderType.Limit if otype_str == "limit" else OrderType.Market
            tif = TimeInForce.GTC if otype == OrderType.Limit else TimeInForce.IOC
            price_tick = int(round(float(cmd.get("price", 0.0)) * PRICE_SCALE)) if otype == OrderType.Limit else 0
            coid = await self.client.submit_order(
                account_id=HUMAN_WHALE_ACCOUNT_ID,
                side=side,
                order_type=otype,
                tif=tif,
                price=price_tick,
                qty=int(round(qty_contracts * QTY_SCALE)),
            )
            return {"type": "cmd_ack", "cmd": "human_whale_order", "client_order_id": coid}

        if action == "clock_control":
            sub = str(cmd.get("action", "resume")).lower()
            if sub == "pause":
                await self.client.clock_control(ClockCommand.Pause, self.scheduler.clock_mode)
            elif sub == "resume":
                await self.client.clock_control(ClockCommand.Resume, self.scheduler.clock_mode)
            elif sub == "speed":
                sp = max(0.1, min(20.0, float(cmd.get("speed", 1.0))))
                await self.client.clock_control(
                    ClockCommand.SetSpeed, self.scheduler.clock_mode, speed_ppm=int(sp * RATE_SCALE)
                )
            elif sub == "mode":
                m_str = str(cmd.get("mode", "realtime")).lower()
                new_mode = (
                    ClockMode.ElasticBarrier if "barrier" in m_str else ClockMode.RealtimeTheatre
                )
                self.scheduler.clock_mode = new_mode
                await self.client.clock_control(ClockCommand.SetMode, new_mode)
            return {"type": "cmd_ack", "cmd": "clock_control", "action": sub}

        if action == "update_mm_params":
            mode_name = str(cmd.get("regime_mode", "NORMAL")).upper()
            mode_map = {
                "NORMAL": MMRegimeMode.Normal,
                "DEFENSIVE_WIDEN": MMRegimeMode.DefensiveWiden,
                "PULL_ALL_BIDS": MMRegimeMode.PullAllBids,
                "PULL_ALL": MMRegimeMode.PullAll,
                "AGGRESSIVE_UNWIND": MMRegimeMode.AggressiveUnwind,
            }
            req = UpdateMMParamsReq(
                account_id=int(cmd.get("account_id", 0)),
                regime_mode=mode_map.get(mode_name, MMRegimeMode.Normal),
                base_spread_bps_x100=int(round(float(cmd.get("base_spread_bps", 0.0)) * 100)),
                spread_mult_ppm=int(round(float(cmd.get("spread_mult", 1.0)) * RATE_SCALE)),
                inventory_skew_gamma_ppm=int(round(float(cmd.get("gamma", 0.15)) * RATE_SCALE)),
                depth_scale_ppm=int(round(float(cmd.get("depth_scale", 1.0)) * RATE_SCALE)),
                toxicity_threshold_ppm=int(
                    round(float(cmd.get("toxicity_threshold", 0.60)) * RATE_SCALE)
                ),
            )
            await self.client.update_mm_params(req)
            # Hold manual God Console MM override for 12s so MM-Chief does not immediately revert it
            if req.regime_mode == MMRegimeMode.Normal:
                self.scheduler.manual_mm_override_until_ns = 0
            else:
                self.scheduler.manual_mm_override_until_ns = self.scheduler._sim_ts_ns + 12_000_000_000
            return {"type": "cmd_ack", "cmd": "update_mm_params", "regime_mode": req.regime_mode.name}

        if action == "get_autopsy":
            return {"type": "autopsy", "data": generate_crash_autopsy(self.scheduler)}

        if action == "get_state":
            autopsy = generate_crash_autopsy(self.scheduler)
            return {
                "type": "init_state",
                "data": {
                    "clock_mode": self.scheduler.clock_mode.name,
                    "provider": self.router.default_provider,
                    "leaderboard": autopsy["leaderboard"],
                    "llm_cost": autopsy["llm_cost"],
                    "recent_posts": self.social_bus.recent_public_posts(20),
                    "recent_thoughts": self.scheduler.private_thoughts[-20:],
                    "recent_wires": [
                        {"wire_id": w.wire_id, "sim_ts_ns": w.sim_ts_ns, "text": w.formatted_text}
                        for w in self.scheduler.wire_history[-20:]
                    ],
                    "deception_events": self.scheduler.deception_events[-10:],
                },
            }

        return {"type": "cmd_error", "error": f"Unknown command: {action}"}


async def run_forever(runtime: SwarmRuntime, initial_shock: Optional[str] = None) -> None:
    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass

    if not await runtime.start():
        raise RuntimeError(f"Failed to connect to swanpit-exchange at {runtime.client.uds_path}")

    print(
        f"[swanpit-swarm] Connected to {runtime.client.uds_path} "
        f"(provider={runtime.router.default_provider}, clock={runtime.scheduler.clock_mode.name}, "
        f"ws=ws://{runtime.ws_server.host}:{runtime.ws_server.bound_port})"
    )

    if initial_shock:
        await asyncio.sleep(1.0)
        await runtime.client.inject_shock(1, initial_shock)

    await stop_ev.wait()
    report = generate_crash_autopsy(runtime.scheduler)
    await runtime.stop()
    print("\n" + report["markdown"])
