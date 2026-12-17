"""M4 regression & adversarial tests: Historical Arena full reset, Scheduler concurrency,
Tier-2 delay enforcement, LLM cost calibration, Broker numeric hardening & Replay fidelity."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from typing import Any

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarm.autopsy import generate_crash_autopsy
from swarm.broker import BrokerError, MAX_EXTERNAL_AGENTS
from swarm.client.wire import (
    AccountStateEvent,
    BookL2Snapshot,
    ClockMode,
    MsgType,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    RATE_SCALE,
    SetExternalIndexReq,
    Side,
    TradeEvent,
)
from swarm.evolution import MMEvolutionLoop, MMGenerationParams, MMRoundMetrics
from swarm.historical import HistoricalScenarioRunner
from swarm.isolation import NewsWireFormatter
from swarm.llm_router import CostTracker, LLMCallResult, LLMRouter
from swarm.personas.catalog import get_default_personas, get_persona_by_id
from swarm.replay_reader import REPLAY_MAGIC, _FILE_HDR_STRUCT, _REC_HDR_STRUCT, load_replay_bundle
from swarm.runtime import SwarmRuntime
from swarm.scheduler import SwarmScheduler
from swarm.social_bus import MarketSquareBus
from swarm.validator import validate_decision

EXCHANGE_BIN = os.path.join(REPO_ROOT, "build", "swanpit-exchange")
BOTS_BIN = os.path.join(REPO_ROOT, "build", "swanpit-bots")


class _MockExchangeClient:
    """Minimal async exchange client stub for unit-testing Historical/Scheduler/Broker."""

    def __init__(self) -> None:
        self.is_connected = True
        self.index_pushes: list[tuple[int, int, int, int]] = []
        self.clock_cmds: list[tuple[Any, Any]] = []
        self.orders: list[dict[str, Any]] = []
        self.registered_accounts: list[int] = []
        self._coid = 1

    async def register_account(self, account_id: int, **kwargs: Any) -> None:
        self.registered_accounts.append(account_id)

    async def set_external_index(
        self, index_price: int, anchor_weight_ppm: int, volatility_bps: int, mode_flags: int
    ) -> None:
        self.index_pushes.append((index_price, anchor_weight_ppm, volatility_bps, mode_flags))

    async def clock_control(self, command: Any, clock_mode: Any = ClockMode.RealtimeTheatre, **kwargs: Any) -> None:
        self.clock_cmds.append((command, clock_mode))

    async def submit_order(self, **kwargs: Any) -> int:
        self._coid += 1
        self.orders.append(kwargs)
        return self._coid

    async def batch_cancel(self, account_id: int, **kwargs: Any) -> None:
        pass

    async def set_guardrail(self, req: Any) -> None:
        pass

    async def update_mm_params(self, req: Any) -> None:
        pass

    async def update_crowd_sentiment(self, *args: Any) -> None:
        pass

    async def inject_shock(self, shock_id: int, headline: str) -> None:
        pass


class TestM4SwarmAndHistorical(unittest.TestCase):
    def test_01_live_e2e_luna_to_ftx_full_session_reset_and_pause_sync(self) -> None:
        self.assertTrue(os.path.isfile(EXCHANGE_BIN), "Build swanpit-exchange first")
        self.assertTrue(os.path.isfile(BOTS_BIN), "Build swanpit-bots first")

        async def _run() -> None:
            with tempfile.TemporaryDirectory(prefix="sp_m4_hist_") as tmp:
                uds = os.path.join(tmp, "ex.sock")
                shm = f"/sp_m4_hist_{os.getpid()}"
                cog_path = os.path.join(tmp, "session.swancog.jsonl")
                ex_proc = subprocess.Popen(
                    [EXCHANGE_BIN, "--eco", "--profile", "theatre", "--uds", uds, "--shm", shm],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                bots_proc = subprocess.Popen(
                    [BOTS_BIN, "--eco", "--uds", uds, "--shm", shm],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                runtime = SwarmRuntime(
                    uds_path=uds,
                    shm_name=shm,
                    provider="demo",
                    clock_mode=ClockMode.RealtimeTheatre,
                    ws_host="127.0.0.1",
                    ws_port=0,
                    enable_ws=False,
                    ambient_noise_interval_s=0.0,
                    record_cog_path=cog_path,
                    vault_path=os.path.join(tmp, "vault.json"),
                )
                try:
                    await asyncio.sleep(0.35)
                    ok = await runtime.start(enable_ambient_noise=False)
                    self.assertTrue(ok, "SwarmRuntime failed to connect")
                    await asyncio.sleep(0.35)

                    # 1. Start LUNA at aftermath (~$1.00), dirty state (eliminated agent, post, active arc)
                    res_luna = await runtime.handle_god_command(
                        {
                            "cmd": "start_historical",
                            "scenario_id": "crisis_02_2022_luna",
                            "start_offset": "aftermath",
                            "speed": 1.0,
                            "anchor_weight": 0.85,
                            "blind_mode": True,
                        }
                    )
                    self.assertEqual(res_luna["type"], "historical_state")
                    self.assertTrue(runtime.historical.active)
                    await asyncio.sleep(0.35)

                    # Verify LUNA aftermath snapped low (NOT stuck near $10,000!)
                    self.assertIsNotNone(runtime.scheduler.latest_book)
                    luna_mark = runtime.scheduler.latest_book.mark_price / PRICE_SCALE
                    self.assertLess(luna_mark, 500.0, f"LUNA aftermath should snap low, got ${luna_mark}")

                    # Pollute session state: eliminate an AI desk, publish a square post, start a live arc
                    runtime.scheduler.agents["Degen-15x"].eliminated = True
                    runtime.social_bus.publish(
                        runtime.scheduler._sim_ts_ns, "Degen-15x", 34, "LUNA stale post", -0.8
                    )
                    await runtime.handle_god_command(
                        {"cmd": "start_event_arc", "arc_id": "custodian_halt", "auto_advance": False}
                    )
                    self.assertGreater(len(runtime._active_arcs), 0)

                    # 2. Verify bidirectional pause sync: Live clock_control pause MUST pause historical!
                    ack_p = await runtime.handle_god_command({"cmd": "clock_control", "action": "pause"})
                    self.assertTrue(ack_p["is_paused"])
                    self.assertTrue(runtime.scheduler.is_paused)
                    self.assertTrue(runtime.historical.paused)
                    trades_before_pause = runtime._total_trades
                    await asyncio.sleep(0.25)
                    trades_after_pause = runtime._total_trades
                    # At most 1-2 in-flight trades already in pipe, then frozen!
                    await asyncio.sleep(0.25)
                    self.assertEqual(
                        runtime._total_trades,
                        trades_after_pause,
                        f"Trades continued while paused ({trades_before_pause} -> {trades_after_pause} -> {runtime._total_trades})",
                    )

                    ack_r = await runtime.handle_god_command({"cmd": "clock_control", "action": "resume"})
                    self.assertFalse(ack_r["is_paused"])
                    self.assertFalse(runtime.historical.paused)

                    # 3. Switch live from LUNA (~$1) -> FTX pre_shock (~$9,380)!
                    res_ftx = await runtime.handle_god_command(
                        {
                            "cmd": "start_historical",
                            "scenario_id": "crisis_03_2022_ftx",
                            "start_offset": "pre_shock",
                            "speed": 1.0,
                            "anchor_weight": 0.85,
                            "blind_mode": True,
                        }
                    )
                    self.assertEqual(res_ftx["type"], "historical_state")
                    self.assertEqual(res_ftx["data"]["scenario_id"], "crisis_03_2022_ftx")

                    # Eliminated flag, stale square posts, and old arcs MUST all be cleanly wiped!
                    self.assertFalse(runtime.scheduler.agents["Degen-15x"].eliminated)
                    self.assertEqual(len(runtime.social_bus.all_posts), 0)
                    self.assertEqual(len(runtime._active_arcs), 0)

                    # Wait briefly for bots to quote on the freshly reset exchange
                    await asyncio.sleep(0.45)
                    book = runtime.scheduler.latest_book
                    self.assertIsNotNone(book)
                    ftx_mark = book.mark_price / PRICE_SCALE
                    # FTX pre_shock opens around $9,379.88 — must be cleanly near it (no $1 carry-over, no -$35% cliff)
                    self.assertGreater(ftx_mark, 8500.0, f"FTX pre_shock mark too low: ${ftx_mark}")
                    self.assertLess(ftx_mark, 9900.0, f"FTX pre_shock mark stuck at $10k: ${ftx_mark}")
                    self.assertGreater(book.best_bid, 0, "Bots failed to re-quote bids after full reset")
                    self.assertGreater(book.best_ask, 0, "Bots failed to re-quote asks after full reset")

                    # Zero stale positions carried over on built-in AI accounts!
                    for p in runtime.scheduler.personas:
                        acct = runtime.scheduler.account_states.get(p.account_id)
                        if acct is not None:
                            self.assertFalse(acct.is_eliminated)

                    # 4. Stop runtime while historical is active -> autopsy in .swancog.jsonl MUST retain reveal!
                    await runtime.stop()
                    with open(cog_path, "r", encoding="utf-8") as fh:
                        records = [json.loads(ln) for ln in fh if ln.strip()]
                    autopsy_recs = [r for r in records if r.get("type") == "autopsy"]
                    self.assertEqual(len(autopsy_recs), 1)
                    rev = autopsy_recs[0]["data"].get("historical_reveal")
                    self.assertIsNotNone(rev, "Shutdown autopsy lost historical_reveal!")
                    self.assertEqual(rev["scenario_id"], "crisis_03_2022_ftx")
                finally:
                    await runtime.stop()
                    for proc in (bots_proc, ex_proc):
                        try:
                            proc.terminate()
                            proc.wait(timeout=3.0)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass

        asyncio.run(_run())

    def test_02_historical_jump_epoch_aborts_stale_subprices_and_concurrent_start_lock(self) -> None:
        async def _run() -> None:
            client = _MockExchangeClient()
            runner = HistoricalScenarioRunner(client=client)  # type: ignore[arg-type]
            try:
                # Start LUNA at full (~$10,000) with slow speed so driver is mid-bar during jump
                await runner.start("crisis_02_2022_luna", start_offset_key="full", speed=0.5, auto_slowmo=False)
                await asyncio.sleep(0.08)

                # Jump to aftermath (~$1-$300); record push count right before jump
                pre_jump_len = len(client.index_pushes)
                st = await runner.control("jump", "aftermath")
                self.assertEqual(st["scenario_id"], "crisis_02_2022_luna")
                after_jump_start = len(client.index_pushes)
                await asyncio.sleep(0.25)

                # Every single price pushed from the jump onward MUST be low aftermath price (NO $10,000 whipsaw!)
                post_jump_prices = [p[0] / PRICE_SCALE for p in client.index_pushes[pre_jump_len:]]
                self.assertGreater(len(post_jump_prices), 0)
                self.assertTrue(
                    all(px < 500.0 for px in post_jump_prices),
                    f"Stale pre-jump bar sub-price leaked after jump: {post_jump_prices}",
                )
                self.assertGreaterEqual(len(client.index_pushes), after_jump_start)

                # Concurrent start() calls must serialize cleanly via asyncio.Lock with 1 active task
                await asyncio.gather(
                    runner.start("crisis_02_2022_luna", start_offset_key="pre_shock", speed=2.0),
                    runner.start("crisis_03_2022_ftx", start_offset_key="pre_shock", speed=2.0),
                )
                self.assertTrue(runner.active)
                self.assertIsNotNone(runner._task)
                self.assertFalse(runner._task.done())
            finally:
                await runner.stop()
                self.assertIsNone(runner._task)

        asyncio.run(_run())

    def test_03_scheduler_tier2_delay_no_peek_pause_guard_and_wire_queue(self) -> None:
        async def _run() -> None:
            client = _MockExchangeClient()
            personas = get_default_personas("demo")
            router = LLMRouter(default_provider="demo")
            bus = MarketSquareBus()
            sched = SwarmScheduler(
                client=client,  # type: ignore[arg-type]
                personas=personas,
                router=router,
                social_bus=bus,
                clock_mode=ClockMode.RealtimeTheatre,
                delay_scale=1.0,
            )

            # 1. Tier-2 wire delay enforcement on non-wire wakeups (respect_wire_delay=True)
            t0 = 10_000_000_000  # 10.0s
            sched._sim_ts_ns = t0 + 100_000_000  # only 100ms elapsed (< 2200ms Tier-2 wire_delay_ms)
            sched.wire_history.append(
                NewsWireFormatter.format_bulletin(1, t0, "FLASH: Major custodian halts all withdrawals")
            )
            kol_scaffold = sched.scaffolds["Panic-KOL"]
            snap_early = kol_scaffold.fetch_scoped_snapshot()  # default MUST be respect_wire_delay=True!
            self.assertEqual(len(snap_early["wires"]), 0, "Tier-2 peeked delayed wire before wire_delay_ms!")

            sched._sim_ts_ns = t0 + 2_300_000_000  # 2.3s elapsed (> 2.2s)
            snap_ready = kol_scaffold.fetch_scoped_snapshot()
            self.assertEqual(len(snap_ready["wires"]), 1, "Tier-2 should see wire after delay elapsed")

            # 2. Pending wakeup queues incoming WIRE_NEWS instead of dropping it
            triggers_seen: list[str] = []
            release_first = asyncio.Event()

            async def _slow_complete(persona, sys_p, usr_p):
                if "WIRE_NEWS" in usr_p:
                    triggers_seen.append("WIRE_NEWS")
                else:
                    triggers_seen.append("FIRST")
                    await release_first.wait()
                return LLMCallResult(
                    raw_text=json.dumps(
                        {
                            "thought": "holding",
                            "social_post": "",
                            "sentiment": 0.0,
                            "action": {"type": "hold", "side": "buy", "size_pct": 0.0},
                        }
                    ),
                    provider="demo",
                    model="demo-v1",
                    prompt_tokens=10,
                    completion_tokens=10,
                    latency_ms=1.0,
                    cost_usd=0.0,
                    projected_flash_cost_usd=0.0,
                )

            router.complete = _slow_complete  # type: ignore[method-assign]
            t1 = asyncio.create_task(sched._wake_batch(["News-Arb"], "PRICE_MOVE_PCT:1.0%", bypass_cooldown=True))
            await asyncio.sleep(0.02)
            # While News-Arb is busy (pending_wake=True), fire WIRE_NEWS!
            await sched._wake_batch(["News-Arb"], "WIRE_NEWS", bypass_cooldown=True)
            self.assertEqual(sched.agents["News-Arb"].queued_trigger_reason, "WIRE_NEWS")
            release_first.set()
            await t1
            await sched.wait_pending_wakeups(timeout_s=2.0)
            self.assertIn("WIRE_NEWS", triggers_seen, "Queued WIRE_NEWS was dropped instead of executed!")

            # 3. Pause during in-flight LLM call MUST block order submission when LLM returns!
            client.orders.clear()
            pause_gate = asyncio.Event()

            async def _order_after_pause(persona, sys_p, usr_p):
                await pause_gate.wait()
                return LLMCallResult(
                    raw_text=json.dumps(
                        {
                            "thought": "sell now",
                            "social_post": "",
                            "sentiment": -0.5,
                            "action": {"type": "market", "side": "sell", "size_pct": 0.5},
                        }
                    ),
                    provider="demo",
                    model="demo-v1",
                    prompt_tokens=10,
                    completion_tokens=10,
                    latency_ms=1.0,
                    cost_usd=0.0,
                    projected_flash_cost_usd=0.0,
                )

            router.complete = _order_after_pause  # type: ignore[method-assign]
            t_ord = asyncio.create_task(sched._wake_batch(["News-Arb"], "WIRE_NEWS", bypass_cooldown=True))
            await asyncio.sleep(0.02)
            sched.is_paused = True
            pause_gate.set()
            await t_ord
            self.assertEqual(len(client.orders), 0, "Order was submitted after scheduler paused mid-LLM call!")
            sched.is_paused = False

            # 4. Failing sibling agent does not crash gather or skip BarrierRelease!
            sched.clock_mode = ClockMode.ElasticBarrier
            client.clock_cmds.clear()

            async def _boom_for_one(persona, sys_p, usr_p):
                if persona.agent_id == "News-Arb":
                    raise RuntimeError("simulated provider crash")
                return LLMCallResult(
                    raw_text=json.dumps(
                        {
                            "thought": "ok",
                            "social_post": "",
                            "sentiment": 0.0,
                            "action": {"type": "hold", "side": "buy", "size_pct": 0.0},
                        }
                    ),
                    provider="demo",
                    model="demo-v1",
                    prompt_tokens=10,
                    completion_tokens=10,
                    latency_ms=1.0,
                    cost_usd=0.0,
                    projected_flash_cost_usd=0.0,
                )

            router.complete = _boom_for_one  # type: ignore[method-assign]
            await sched._wake_batch(["News-Arb", "Whale-Predator"], "WIRE_NEWS", bypass_cooldown=True)
            cmds = [c[0].name for c in client.clock_cmds]
            self.assertIn("BarrierEnter", cmds)
            self.assertIn("BarrierRelease", cmds)
            self.assertGreaterEqual(sched.agents["Whale-Predator"].wakeup_count, 1)

            # 5. Custom account ID allocation MUST skip 99 (HumanWhale) and 200..999 (External Broker)!
            allocated = [sched._alloc_custom_account_id() for _ in range(170)]
            self.assertNotIn(99, allocated, "Custom account ID collided with HUMAN_WHALE_ACCOUNT_ID=99!")
            self.assertFalse(any(200 <= aid < 1000 for aid in allocated), "Collided with external broker range!")
            self.assertEqual(len(set(allocated)), len(allocated))

        asyncio.run(_run())

    def test_04_llm_cost_tracker_calibration_free_providers_and_budget_lock(self) -> None:
        async def _run() -> None:
            # 1. Pricing calibration & zero-cost local/fallback providers
            self.assertEqual(CostTracker.compute_cost("qwen2.5:7b", 100_000, 50_000, provider="ollama"), 0.0)
            self.assertEqual(CostTracker.compute_cost("gpt-4o", 100_000, 50_000, provider="openai->demo-fallback"), 0.0)
            self.assertAlmostEqual(
                CostTracker.compute_cost("gpt-4o", 1_000_000, 1_000_000, provider="openai"),
                12.50,
                places=4,
            )
            self.assertAlmostEqual(
                CostTracker.compute_cost("gpt-4o-2024-11-20", 1_000_000, 0, provider="openai"),
                2.50,
                places=4,
            )
            self.assertAlmostEqual(
                CostTracker.compute_cost("claude-3-5-sonnet-latest", 1_000_000, 1_000_000, provider="claude"),
                18.00,
                places=4,
            )
            # Unknown paid model must NOT use tiny $0.15/$0.60 rate!
            unk_cost = CostTracker.compute_cost("future-frontier-x", 1_000_000, 1_000_000, provider="openai")
            self.assertGreaterEqual(unk_cost, 7.0)

            # 2. Failed paid provider fallback MUST bill $0.00!
            router = LLMRouter(default_provider="openai", default_model="gpt-4o", max_budget_usd=1.0)
            router._call_http_provider = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("network down"))  # type: ignore[method-assign]
            p = dataclasses.replace(
                get_persona_by_id("News-Arb"),
                model_provider="openai",
                model_name="gpt-4o",
            )
            res = await router.complete(p, "sys", "usr")
            self.assertEqual(res.provider, "openai->demo-fallback")
            self.assertEqual(res.cost_usd, 0.0)
            self.assertEqual(router.cost.total_cost_usd, 0.0)

            # 3. Concurrent global + per-bot reservation prevents TOCTOU budget overshoot
            router2 = LLMRouter(
                default_provider="openai",
                default_model="gpt-4o",
                max_budget_usd=0.004,
                global_max_budget_usd=0.004,
            )
            p1 = dataclasses.replace(
                get_persona_by_id("News-Arb"),
                model_provider="openai",
                model_name="gpt-4o",
                budget_usd=0.004,
            )

            def _slow_paid(*args: Any):
                import time
                time.sleep(0.05)
                return ('{"thought":"ok","social_post":"","sentiment":0,"action":{"type":"hold"}}', 200, 300)

            router2._call_http_provider = _slow_paid  # type: ignore[method-assign]
            # 1 call reserves ~200*2.5/1e6 + 320*10/1e6 = ~$0.0037 -> 2nd concurrent call MUST be blocked!
            r_a, r_b = await asyncio.gather(
                router2.complete(p1, "sys", "usr"),
                router2.complete(p1, "sys", "usr"),
            )
            providers = sorted([r_a.provider, r_b.provider])
            self.assertEqual(providers, ["budget-guard", "openai"])

        asyncio.run(_run())

    def test_05_broker_numeric_validation_luna_sizing_and_validator_inf(self) -> None:
        async def _run() -> None:
            client = _MockExchangeClient()
            personas = get_default_personas("demo")
            router = LLMRouter(default_provider="demo")
            sched = SwarmScheduler(client=client, personas=personas, router=router, social_bus=MarketSquareBus())  # type: ignore[arg-type]
            broker = sched.broker
            whale_key = broker.get_key_for_agent("Whale-Predator")
            assert whale_key is not None

            # 1. NaN / Inf / <= 0 rejection on submit_order & post_square
            for bad_kwargs in (
                {"side": "buy", "qty": float("nan")},
                {"side": "buy", "qty": float("inf")},
                {"side": "buy", "qty": -1.0},
                {"side": "buy", "size_pct": float("nan")},
                {"side": "buy", "size_pct": 0.0},
                {"side": "buy", "order_type": "limit", "qty": 1.0, "price": float("inf")},
                {"side": "buy", "order_type": "limit", "qty": 1.0, "price": -5.0},
                {"side": "buy", "order_type": "limit", "qty": 1.0, "price_offset_bps": float("nan")},
            ):
                with self.assertRaises(BrokerError) as ctx:
                    await broker.submit_order(whale_key, **bad_kwargs)
                self.assertEqual(ctx.exception.status_code, 400)

            with self.assertRaises(BrokerError):
                await broker.post_square(whale_key, text="test", sentiment=float("nan"))

            # 2. Zero-equity account MUST NOT force 0.5-lot order!
            whale_p = get_persona_by_id("Whale-Predator")
            sched.account_states[whale_p.account_id] = AccountStateEvent(
                seq_no=1,
                sim_ts_ns=1,
                account_id=whale_p.account_id,
                is_eliminated=False,
                role_flags=0,
                wallet_balance=0,
                position_qty=0,
                entry_notional=0,
                unrealized_pnl=0,
                open_order_margin=0,
                liq_price=0,
                realized_fee_total=0,
            )
            res_zero = await broker.submit_order(whale_key, side="buy", size_pct=0.5)
            self.assertFalse(res_zero["accepted"])
            self.assertEqual(res_zero["reason"], "zero_order_qty")

            # 3. LUNA $1.00 dynamic notional scaling (whale NOT capped at $180!)
            sched.account_states[whale_p.account_id].wallet_balance = 4_000_000 * QUOTE_SCALE
            sched.latest_book = BookL2Snapshot(
                seq_no=2,
                sim_ts_ns=2,
                best_bid=99,
                best_ask=101,
                mid_price=100,
                mark_price=100,  # $1.00
                last_trade_price=100,
                spread_bps_x100=20000,
                obi_ppm=0,
                ofi_ppm=0,
                liq_evap_ppm=0,
                bids=[],
                asks=[],
            )
            res_luna = await broker.submit_order(whale_key, side="buy", size_pct=0.5)
            self.assertTrue(res_luna["accepted"])
            self.assertGreater(res_luna["qty"], 10_000.0, f"LUNA $1 sizing paralyzed at {res_luna['qty']} lots")

            # 4. Validator _safe_int must NOT raise OverflowError on Infinity/NaN!
            dec = validate_decision(
                json.dumps(
                    {
                        "thought": "edge",
                        "social_post": "",
                        "sentiment": float("nan"),
                        "action": {"type": "limit", "side": "buy", "size_pct": 0.2, "price_offset_bps": "Infinity"},
                        "guardrail": {"stop_loss_tick": "inf", "panic_drop_bps_1s": "NaN"},
                    }
                ),
                whale_p,
            )
            self.assertEqual(dec.action.price_offset_bps, 0)
            self.assertTrue(math.isfinite(dec.sentiment))

            # 5. Concurrent duplicate external registration + MAX_EXTERNAL_AGENTS cap
            res_dup = await asyncio.gather(
                broker.register_external_agent("ExtDupBot"),
                broker.register_external_agent("ExtDupBot"),
                return_exceptions=True,
            )
            ok_cnt = sum(1 for r in res_dup if isinstance(r, dict))
            err_cnt = sum(1 for r in res_dup if isinstance(r, BrokerError) and r.status_code == 409)
            self.assertEqual(ok_cnt, 1)
            self.assertEqual(err_cnt, 1)

            for i in range(MAX_EXTERNAL_AGENTS - 1):
                await broker.register_external_agent(f"ExtFill-{i}")
            with self.assertRaises(BrokerError) as cap_ctx:
                await broker.register_external_agent("ExtOverflow")
            self.assertEqual(cap_ctx.exception.status_code, 429)

        asyncio.run(_run())

    def test_06_replay_reader_external_index_oom_cap_autopsy_and_evolution_fences(self) -> None:
        async def _run() -> None:
            # 1. .swanreplay with ExternalIndexBroadcast + malformed TradeEvent + OOM plen guard
            with tempfile.TemporaryDirectory(prefix="sp_m4_rpl_") as tmp:
                rpl_path = os.path.join(tmp, "sample.swanreplay")
                hdr = _FILE_HDR_STRUCT.pack(
                    REPLAY_MAGIC, 1, 0, 0xCAFE, 42, PRICE_SCALE, QTY_SCALE, 1_000_000, 10_000, 0
                )
                ext_bc_payload = struct.pack("<QQqiiB7x", 1, 1_000_000_000, 880_000, 850_000, 45, 0x03)
                rec_ext = _REC_HDR_STRUCT.pack(1, 1_000_000_000, int(MsgType.ExternalIndexBroadcast), len(ext_bc_payload)) + ext_bc_payload
                # Malformed truncated TradeEvent payload (3 bytes instead of 68)
                rec_bad = _REC_HDR_STRUCT.pack(2, 2_000_000_000, int(MsgType.TradeEvent), 3) + b"\x01\x02\x03"
                # Malicious huge plen (500 MB) -> must break safely without OOM!
                rec_oom = _REC_HDR_STRUCT.pack(3, 3_000_000_000, int(MsgType.TradeEvent), 500_000_000)

                with open(rpl_path, "wb") as fh:
                    fh.write(hdr + rec_ext + rec_bad + rec_oom)

                bundle = load_replay_bundle(rpl_path)
                self.assertEqual(bundle["summary"]["total_external_index"], 1)
                ext_evs = [e for e in bundle["events"] if e["type"] == "external_index"]
                self.assertEqual(len(ext_evs), 1)
                self.assertAlmostEqual(ext_evs[0]["data"]["index_price_usd"], 8800.0, places=2)

                # Pre-M2 fallback replay with ONLY SetExternalIndexReq (0x0112)
                rpl_old = os.path.join(tmp, "legacy.swanreplay")
                req_payload = SetExternalIndexReq(750_000, 800_000, 30, 0x03).pack()
                rec_req = _REC_HDR_STRUCT.pack(1, 1_000_000_000, int(MsgType.SetExternalIndexReq), len(req_payload)) + req_payload
                with open(rpl_old, "wb") as fh:
                    fh.write(hdr + rec_req)
                bundle_old = load_replay_bundle(rpl_old)
                self.assertEqual(bundle_old["summary"]["total_external_index"], 1)
                self.assertAlmostEqual(bundle_old["events"][0]["data"]["index_price_usd"], 7500.0, places=2)

                # 2. Autopsy total_trades_observed NOT truncated at 200!
                client = _MockExchangeClient()
                sched = SwarmScheduler(
                    client=client,  # type: ignore[arg-type]
                    personas=get_default_personas("demo"),
                    router=LLMRouter(default_provider="demo"),
                    social_bus=MarketSquareBus(),
                )
                for i in range(250):
                    await sched.handle_exchange_event(
                        MsgType.TradeEvent,
                        TradeEvent(i + 1, (i + 1) * 1000, i + 1, 1_000_000, 1000, 1, 2, 10, 20, Side.Buy, 0),
                    )
                self.assertEqual(len(sched.recent_trades), 200)
                autopsy = generate_crash_autopsy(sched)
                self.assertEqual(autopsy["summary"]["total_trades_observed"], 250)

                # 3. Ongoing crisis wire dedup even when C++ wire_id differs from runtime shock_id
                sched._sim_ts_ns = 5_000_000_000
                headline = "FLASH: Major prime custodian halts all withdrawals amid emergency insolvency audit"
                sched.wire_history.append(NewsWireFormatter.format_bulletin(42, 4_000_000_000, headline))
                sched.ongoing_crises_provider = lambda: [
                    NewsWireFormatter.format_bulletin(999, 4_000_000_000, f"ONGOING: {headline}")
                ]
                t1_key = sched.broker.get_key_for_agent("News-Arb")
                wires = sched.broker.get_wire_feed(t1_key)["wires"]
                self.assertEqual(len(wires), 1, f"Duplicate ongoing crisis leaked: {wires}")

                # 4. Evolution loop parses Markdown ```json ... ``` fenced LLM responses cleanly!
                evo = MMEvolutionLoop(output_dir=tmp)
                mm_p = dataclasses.replace(get_persona_by_id("MM-Chief"), model_provider="deepseek")
                router = LLMRouter(default_provider="deepseek")

                async def _fenced_complete(*args: Any):
                    return LLMCallResult(
                        raw_text='Here is my revision:\n```json\n{"mm_params":{"base_spread_bps":11.5,"spread_mult":1.3,"gamma":0.25,"depth_scale":0.85,"toxicity_threshold":0.52},"rationale":"fenced-ok"}\n```',
                        provider="deepseek",
                        model="deepseek-chat",
                        prompt_tokens=10,
                        completion_tokens=10,
                        latency_ms=1.0,
                        cost_usd=0.0,
                        projected_flash_cost_usd=0.0,
                    )

                router.complete = _fenced_complete  # type: ignore[method-assign]
                evolved = await evo.evolve_next(
                    MMGenerationParams(generation=1),
                    MMRoundMetrics(1, -500.0, 200.0, -400.0, -600.0, -800.0, 92.0, 1200.0, 3),
                    mm_p,
                    router=router,
                )
                self.assertEqual(evolved.rationale, "fenced-ok")
                self.assertAlmostEqual(evolved.base_spread_bps, 11.5, places=2)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
