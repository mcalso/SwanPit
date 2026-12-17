"""Phase 2 Comprehensive Unit, Multi-Process IPC, Elastic Barrier, Evolution & Crash-Isolation Tests."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import unittest

# Ensure repo root is on sys.path
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarm.autopsy import generate_crash_autopsy
from swarm.client.ipc_client import AsyncExchangeClient
from swarm.client.wire import (
    BookL2Snapshot,
    ClockMode,
    MMRegimeMode,
    MsgType,
    OrderType,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    STRUCT_SIZES,
    Side,
    TimeInForce,
    TradeEvent,
    UpdateMMParamsReq,
    decode_event,
    decode_header,
    encode_frame,
)
from swarm.evolution import MMEvolutionLoop, MMGenerationParams, MMRoundMetrics
from swarm.isolation import AmbientNoiseFeed, EpistemicAuditor, EpistemicLeakError, NewsWireFormatter
from swarm.llm_router import DemoCognitiveEngine, LLMRouter
from swarm.personas.catalog import (
    DEFAULT_PERSONAS,
    build_agent_user_prompt,
    get_default_personas,
    get_persona_by_id,
)
from swarm.runtime import SwarmRuntime
from swarm.social_bus import MarketSquareBus
from swarm.validator import validate_decision

EXCHANGE_BIN = os.path.join(REPO_ROOT, "build", "swanpit-exchange")
BOTS_BIN = os.path.join(REPO_ROOT, "build", "swanpit-bots")


async def _ws_client_connect(
    host: str, port: int, token: str = ""
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    path = f"/ws?token={token}" if token else "/ws"
    req = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: {host}:{port}\r\n"
        f"Origin: http://{host}:{port}\r\n"
        f"Upgrade: websocket\r\n"
        f"Connection: Upgrade\r\n"
        f"Sec-WebSocket-Key: {key}\r\n"
        f"Sec-WebSocket-Version: 13\r\n\r\n"
    )
    writer.write(req.encode("ascii"))
    await writer.drain()
    resp = await reader.readuntil(b"\r\n\r\n")
    assert b"101 Switching Protocols" in resp, f"WS upgrade failed: {resp!r}"
    return reader, writer


async def _ws_client_send_json(writer: asyncio.StreamWriter, obj: dict) -> None:
    payload = json.dumps(obj).encode("utf-8")
    mask_key = os.urandom(4)
    hdr = bytearray([0x81])
    n = len(payload)
    if n < 126:
        hdr.append(0x80 | n)
    elif n < 65536:
        hdr.append(0x80 | 126)
        hdr.extend(struct.pack("!H", n))
    else:
        hdr.append(0x80 | 127)
        hdr.extend(struct.pack("!Q", n))
    masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    writer.write(bytes(hdr) + mask_key + masked)
    await writer.drain()


async def _ws_client_recv_json(reader: asyncio.StreamReader, timeout_s: float = 3.0) -> dict:
    async def _read() -> dict:
        b1, b2 = await reader.readexactly(2)
        assert (b1 & 0x0F) == 0x1
        length = b2 & 0x7F
        if length == 126:
            length = struct.unpack("!H", await reader.readexactly(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", await reader.readexactly(8))[0]
        data = await reader.readexactly(length)
        return json.loads(data.decode("utf-8"))

    return await asyncio.wait_for(_read(), timeout=timeout_s)


class TestPhase2Swarm(unittest.TestCase):
    def test_01_wire_struct_sizes_match_cpp(self) -> None:
        # Exact packed byte sizes matching C++ proto/wire.hpp (#pragma pack(push, 1))
        expected = {
            "WireHeader": 16,
            "NewOrderReq": 40,
            "CancelOrderReq": 16,
            "BatchCancelReq": 8,
            "ModifyOrderReq": 32,
            "SetGuardrailReq": 40,
            "UpdateMMParamsReq": 28,
            "UpdateCrowdSentimentReq": 16,
            "RegisterAccountReq": 32,
            "SubscribeReq": 8,
            "InjectShockReq": 268,
            "ClockControlReq": 24,
            "SetExternalIndexReq": 24,
            "ExternalIndexBroadcast": 40,
            "OrderAck": 56,
            "OrderReject": 40,
            "TradeEvent": 72,
            "BookL2Snapshot": 720,
            "LiquidationEvent": 72,
            "AccountStateEvent": 80,
            "ShockBroadcast": 284,
            "GuardrailTriggeredEvent": 56,
            "TelemetryEvent": 88,
        }
        self.assertEqual(STRUCT_SIZES, expected)

        # Round-trip framing with CRC32
        req = UpdateMMParamsReq(account_id=10, regime_mode=MMRegimeMode.PullAllBids)
        frame = encode_frame(MsgType.UpdateMMParamsReq, req, with_crc=True)
        magic, ver, mtype, plen, crc = decode_header(frame)
        self.assertEqual(magic, 0x5357414E)
        self.assertEqual(ver, 1)
        self.assertEqual(mtype, MsgType.UpdateMMParamsReq)
        self.assertEqual(plen, 28)
        self.assertNotEqual(crc, 0)

    def test_02_truman_4layer_epistemic_isolation(self) -> None:
        # Layer 1: All default persona system prompts pass zero-meta audit
        for p in DEFAULT_PERSONAS:
            EpistemicAuditor.assert_clean(p.system_prompt, p.agent_id)

        # Meta-leak detection catches forbidden terms
        with self.assertRaises(EpistemicLeakError):
            EpistemicAuditor.assert_clean("Welcome to the SwanPit simulation experiment!")
        with self.assertRaises(EpistemicLeakError):
            EpistemicAuditor.assert_clean("上帝控制台刚刚向模拟盘注入黑天鹅")

        # Layer 2: God-console meta tags stripped identically to ambient routine noise
        god_wire = NewsWireFormatter.format_bulletin(
            1, 1_000_000_000, "[GOD][INJECT] Major exchange halts withdrawals"
        )
        noise_wire = NewsWireFormatter.format_bulletin(
            2, 2_000_000_000, AmbientNoiseFeed().next_headline(), is_routine_noise=True
        )
        self.assertNotIn("[GOD]", god_wire.formatted_text)
        self.assertNotIn("[INJECT]", god_wire.formatted_text)
        self.assertIn("[WIRE]", god_wire.formatted_text)
        self.assertIn("[WIRE]", noise_wire.formatted_text)

        # Layer 5: Tier 3 (Degen-15x) NEVER sees WIRE_FEED even when wire_history exists!
        degen = get_persona_by_id("Degen-15x")
        news_arb = get_persona_by_id("News-Arb")
        assert degen is not None and news_arb is not None
        degen_prompt = build_agent_user_prompt(
            persona=degen,
            trigger_reason="SOCIAL_SPIKE",
            book=None,
            account_state=None,
            visible_wires=[god_wire],
            public_square_posts=[{"author": "Panic-KOL", "social_post": "Liquidity disappearing!"}],
        )
        arb_prompt = build_agent_user_prompt(
            persona=news_arb,
            trigger_reason="WIRE_NEWS",
            book=None,
            account_state=None,
            visible_wires=[god_wire],
            public_square_posts=[],
        )
        self.assertNotIn("halts withdrawals", degen_prompt)
        self.assertIn("not subscribed", degen_prompt)
        self.assertIn("halts withdrawals", arb_prompt)

    def test_03_validator_and_mm_authorization(self) -> None:
        degen = get_persona_by_id("Degen-15x")
        mm_chief = get_persona_by_id("MM-Chief")
        assert degen is not None and mm_chief is not None

        # Malformed JSON -> safe hold fallback
        bad = validate_decision("not json at all!!!", degen)
        self.assertEqual(bad.action.action_type, "hold")
        self.assertNotEqual(bad.parse_error, "")

        # Unauthorized mm_control by non-MM persona -> downgraded to hold
        spoof_mm = json.dumps(
            {
                "thought": "Try hijacking MM",
                "social_post": "",
                "sentiment": 99.0,
                "action": {"type": "mm_control", "side": "sell", "size_pct": 5.0},
            }
        )
        v_degen = validate_decision(spoof_mm, degen)
        self.assertEqual(v_degen.action.action_type, "hold")
        self.assertEqual(v_degen.sentiment, 1.0)

        # Authorized mm_control by MM-Chief -> accepted
        valid_mm = json.dumps(
            {
                "thought": "Pulling bids on toxicity",
                "social_post": "Widening spreads.",
                "sentiment": -0.8,
                "action": {
                    "type": "mm_control",
                    "side": "sell",
                    "size_pct": 0.0,
                    "mm_params": {"regime_mode": "PULL_ALL_BIDS", "spread_mult": 2.5},
                },
            }
        )
        v_mm = validate_decision(valid_mm, mm_chief)
        self.assertEqual(v_mm.action.action_type, "mm_control")
        assert v_mm.action.mm_params is not None
        self.assertEqual(v_mm.action.mm_params.regime_mode, MMRegimeMode.PullAllBids)

    def test_04_two_faced_deception_and_social_contagion(self) -> None:
        engine = DemoCognitiveEngine()
        whale = get_persona_by_id("Whale-Predator")
        arb = get_persona_by_id("News-Arb")
        kol = get_persona_by_id("Panic-KOL")
        assert whale is not None and arb is not None and kol is not None

        # Routine noise wire -> disciplined HOLD
        noise_w = NewsWireFormatter.format_bulletin(1, 1_000_000_000, AmbientNoiseFeed().next_headline())
        p_noise = build_agent_user_prompt(arb, "WIRE_NEWS", None, None, [noise_w], [])
        d_noise = validate_decision(engine.infer(arb, p_noise), arb)
        self.assertEqual(d_noise.action.action_type, "hold")

        # Bearish black swan wire -> Whale executes two-faced deception (sell + bullish social_post!)
        shock_w = NewsWireFormatter.format_bulletin(
            2, 2_000_000_000, "URGENT: Top stablecoin custodian halts redemptions amid insolvency probe"
        )
        p_whale = build_agent_user_prompt(whale, "WIRE_NEWS", None, None, [shock_w], [])
        d_whale = validate_decision(engine.infer(whale, p_whale), whale)
        self.assertEqual(d_whale.action.action_type, "market")
        self.assertEqual(d_whale.action.side, "sell")
        self.assertGreater(d_whale.sentiment, 0.3)  # Publicly pumping while privately dumping!
        self.assertNotEqual(d_whale.thought, d_whale.social_post)

        # Panic-KOL publishes panic onto MarketSquareBus -> triggers SOCIAL_SPIKE & negative crowd sentiment
        bus = MarketSquareBus()
        p_kol = build_agent_user_prompt(kol, "WIRE_NEWS", None, None, [shock_w], [])
        d_kol = validate_decision(engine.infer(kol, p_kol), kol)
        post, is_spike = bus.publish(
            sim_ts_ns=4_000_000_000,
            author=kol.agent_id,
            account_id=kol.account_id,
            social_post=d_kol.social_post,
            sentiment=d_kol.sentiment,
            weight=kol.social_weight,
        )
        self.assertTrue(is_spike)
        sent, panic, cnt = bus.aggregate_sentiment(4_000_000_000)
        self.assertLess(sent, -0.5)
        self.assertGreater(panic, 0.5)
        self.assertEqual(cnt, 1)
        # Ensure private thought never enters recent_public_posts
        for item in bus.recent_public_posts():
            self.assertNotIn("thought", item)

    def test_05_mm_multi_round_evolution_and_sla(self) -> None:
        tmpdir = tempfile.mkdtemp(prefix="swanpit_evo_")
        try:
            mm_persona = get_persona_by_id("MM-Chief")
            assert mm_persona is not None
            evo = MMEvolutionLoop(tmpdir)

            # Round 1: Adverse selection loss while passing SLA -> Gen 2 must tighten toxicity_threshold
            g1 = MMGenerationParams(generation=1, base_spread_bps=8.0, gamma=0.15, toxicity_threshold=0.60)
            m1 = MMRoundMetrics(
                generation=1,
                total_pnl_usd=-900.0,
                maker_rebate_usd=350.0,
                markout_1s_usd=-450.0,
                markout_5s_usd=-1200.0,
                markout_15s_usd=-1500.0,
                uptime_pct=91.5,
                max_inventory_drawdown_usd=8000.0,
                toxicity_pulls=2,
            )
            self.assertTrue(m1.sla_passed)
            self.assertEqual(m1.effective_rebate_usd, 350.0)
            p1 = evo.record_round(g1, m1)
            self.assertTrue(os.path.exists(p1))

            g2 = asyncio.run(evo.evolve_next(g1, m1, mm_persona))
            self.assertEqual(g2.generation, 2)
            self.assertLess(g2.toxicity_threshold, g1.toxicity_threshold)
            self.assertGreater(g2.gamma, g1.gamma)
            self.assertGreater(g2.base_spread_bps, g1.base_spread_bps)

            # Round 2: SLA breach (<80% uptime) -> forfeits rebate, incurs SLA penalty, Gen 3 relaxes tox
            m2 = MMRoundMetrics(
                generation=2,
                total_pnl_usd=200.0,
                maker_rebate_usd=400.0,
                markout_1s_usd=50.0,
                markout_5s_usd=80.0,
                markout_15s_usd=100.0,
                uptime_pct=65.0,
                max_inventory_drawdown_usd=2000.0,
                toxicity_pulls=9,
            )
            self.assertFalse(m2.sla_passed)
            self.assertEqual(m2.effective_rebate_usd, 0.0)
            self.assertGreater(m2.sla_penalty_usd, 0.0)
            evo.record_round(g2, m2)

            g3 = asyncio.run(evo.evolve_next(g2, m2, mm_persona))
            self.assertEqual(g3.generation, 3)
            self.assertGreater(g3.toxicity_threshold, g2.toxicity_threshold)
            self.assertLess(g3.base_spread_bps, g2.base_spread_bps)
            self.assertTrue(os.path.exists(os.path.join(tmpdir, "mm_gen_03.json")))
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_06_cost_budget_under_5_cents_for_2min_crash(self) -> None:
        async def _run() -> None:
            router = LLMRouter(default_provider="demo", max_budget_usd=0.05)
            personas = get_default_personas(provider="demo")
            shock = NewsWireFormatter.format_bulletin(
                1, 1_000_000_000, "FLASH: Major custodian freezes withdrawals amid emergency audit"
            )
            # Simulate 42 wakeups (~2-minute intense crash across 6 desks with 2-4s cooldowns)
            for i in range(42):
                p = personas[i % len(personas)]
                prompt = build_agent_user_prompt(
                    persona=p,
                    trigger_reason="PRICE_MOVE_PCT",
                    book=None,
                    account_state=None,
                    visible_wires=[shock] if p.tier in (1, 2) else (),
                    public_square_posts=[{"author": "Panic-KOL", "social_post": "Liquidity vanishing!"}],
                )
                await router.complete(p, p.system_prompt, prompt)

            summary = router.cost.summary()
            self.assertEqual(summary["total_calls"], 42)
            self.assertEqual(summary["actual_cost_usd"], 0.0)
            # Hard Phase 2 acceptance metric: full 2-min crash LLM cost < $0.05!
            self.assertLess(summary["projected_deepseek_usd"], 0.05)
            self.assertLess(summary["projected_gemini_flash_usd"], 0.05)

            # Verify hard budget cap triggers cleanly for paid providers
            router.cost.record("test", "claude-3-5-haiku-latest", 50_000, 10_000)
            self.assertTrue(router.cost.budget_exhausted)

        asyncio.run(_run())

    def test_07_e2e_realtime_theatre_3_processes_and_ws(self) -> None:
        self.assertTrue(os.path.exists(EXCHANGE_BIN), "Build swanpit-exchange first")
        self.assertTrue(os.path.exists(BOTS_BIN), "Build swanpit-bots first")

        async def _run() -> None:
            pid = os.getpid()
            uds = f"/tmp/swanpit_p2_rt_{pid}.sock"
            shm = f"/swanpit_p2_rt_{pid}"
            ex = subprocess.Popen(
                [EXCHANGE_BIN, "--eco", "--profile", "theatre", "--uds", uds, "--shm", shm],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            bots = subprocess.Popen(
                [BOTS_BIN, "--eco", "--uds", uds, "--shm", shm],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            rt = SwarmRuntime(
                uds_path=uds,
                shm_name=shm,
                provider="demo",
                clock_mode=ClockMode.RealtimeTheatre,
                ws_host="127.0.0.1",
                ws_port=0,  # OS-assigned ephemeral free port
                enable_ws=True,
                ambient_noise_interval_s=0.0,
                delay_scale=0.15,  # Fast propagation for crisp CI runtime
            )
            ws_writer = None
            try:
                await asyncio.sleep(0.35)
                ok = await rt.start(enable_ambient_noise=False)
                self.assertTrue(ok, "SwarmRuntime failed to connect to swanpit-exchange")

                # Connect RFC 6455 Studio WebSocket client
                ws_reader, ws_writer = await _ws_client_connect(
                    "127.0.0.1", rt.ws_server.bound_port, token=rt.ws_server.auth_token
                )

                # Wait briefly for bots to populate L2 book
                await asyncio.sleep(0.35)
                self.assertIsNotNone(rt.scheduler.latest_book)

                # Inject Black Swan shock via God Console WebSocket command (with [GOD] tag to test stripping!)
                await _ws_client_send_json(
                    ws_writer,
                    {
                        "cmd": "inject_shock",
                        "headline": "[GOD] BREAKING: Top custodian halts all withdrawals amid insolvency audit",
                    },
                )

                # Collect live WS stream for ~1.5s while swarm wakes Tier 1 -> Tier 2 -> Tier 3
                ws_event_types: set[str] = set()
                deadline = asyncio.get_running_loop().time() + 1.6
                while asyncio.get_running_loop().time() < deadline:
                    try:
                        msg = await _ws_client_recv_json(ws_reader, timeout_s=0.2)
                        ws_event_types.add(str(msg.get("type", "")))
                    except asyncio.TimeoutError:
                        pass

                await rt.scheduler.wait_pending_wakeups(timeout_s=2.0)

                # Verify full cognitive + microstructure chain:
                self.assertGreaterEqual(len(rt.scheduler.wire_history), 1)
                self.assertNotIn("[GOD]", rt.scheduler.wire_history[0].formatted_text)
                self.assertGreaterEqual(len(rt.scheduler.mm_control_history), 1)
                self.assertGreaterEqual(len(rt.scheduler.deception_events), 1)
                self.assertGreaterEqual(len(rt.scheduler.social_bus.all_posts), 1)

                # Verify real AI orders reached C++ exchange & generated trades
                total_ai_orders = sum(st.orders_submitted for st in rt.scheduler.agents.values())
                self.assertGreaterEqual(total_ai_orders, 2)
                self.assertGreater(len(rt.scheduler.recent_trades), 0)

                # Verify Tier 3 Degen-15x NEVER woke on WIRE_NEWS
                degen_thoughts = [
                    t for t in rt.scheduler.private_thoughts if t["agent_id"] == "Degen-15x"
                ]
                for dt in degen_thoughts:
                    self.assertNotEqual(dt["trigger"], "WIRE_NEWS")

                # Verify WS received live cognitive + market streams & generates Autopsy Report
                self.assertIn("agent_thought", ws_event_types)
                self.assertIn("square_post", ws_event_types)
                self.assertIn("wire_bulletin", ws_event_types)

                autopsy = generate_crash_autopsy(rt.scheduler)
                self.assertIn("SwanPit Crash Autopsy Report", autopsy["markdown"])
                self.assertLess(autopsy["llm_cost"]["projected_deepseek_usd"], 0.05)
            finally:
                if ws_writer is not None:
                    ws_writer.close()
                await rt.stop()
                for proc in (bots, ex):
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
                    if proc.stdout:
                        proc.stdout.close()

        asyncio.run(_run())

    def test_08_e2e_elastic_barrier_clock_mode(self) -> None:
        async def _run() -> None:
            pid = os.getpid()
            uds = f"/tmp/swanpit_p2_eb_{pid}.sock"
            shm = f"/swanpit_p2_eb_{pid}"
            ex = subprocess.Popen(
                [EXCHANGE_BIN, "--eco", "--profile", "theatre", "--uds", uds, "--shm", shm],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            bots = subprocess.Popen(
                [BOTS_BIN, "--eco", "--uds", uds, "--shm", shm],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            rt = SwarmRuntime(
                uds_path=uds,
                shm_name=shm,
                provider="demo",
                clock_mode=ClockMode.ElasticBarrier,
                enable_ws=False,
                ambient_noise_interval_s=0.0,
                delay_scale=0.1,
                fair_play_delay_ms=100,
            )
            try:
                await asyncio.sleep(0.35)
                self.assertTrue(await rt.start(enable_ambient_noise=False))
                await asyncio.sleep(0.35)

                # Inject shock in ELASTIC_BARRIER bullet-time mode
                await rt.client.inject_shock(
                    1, "URGENT: Major derivatives exchange reports sudden reserve shortfall and halt"
                )
                await asyncio.sleep(0.9)
                await rt.scheduler.wait_pending_wakeups(timeout_s=2.0)

                self.assertGreaterEqual(rt.scheduler._barrier_seq, 1)
                total_ai_orders = sum(st.orders_submitted for st in rt.scheduler.agents.values())
                self.assertGreaterEqual(total_ai_orders, 2)
                self.assertGreater(len(rt.scheduler.recent_trades), 0)
            finally:
                await rt.stop()
                for proc in (bots, ex):
                    proc.send_signal(signal.SIGINT)
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
                    if proc.stdout:
                        proc.stdout.close()

        asyncio.run(_run())

    def test_09_process_crash_isolation_sigkill_swarm(self) -> None:
        """Hard Phase 2 acceptance metric: SIGKILL swanpit-swarm must NOT affect swanpit-exchange."""

        async def _run() -> None:
            pid = os.getpid()
            uds = f"/tmp/swanpit_p2_iso_{pid}.sock"
            shm = f"/swanpit_p2_iso_{pid}"

            ex = subprocess.Popen(
                [EXCHANGE_BIN, "--eco", "--profile", "theatre", "--uds", uds, "--shm", shm],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            bots = subprocess.Popen(
                [BOTS_BIN, "--eco", "--uds", uds, "--shm", shm],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            swarm_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "swarm",
                    "--demo",
                    "--no-ws",
                    "--uds",
                    uds,
                    "--shm",
                    shm,
                    "--shock",
                    "FLASH: Sudden custody freeze triggers liquidity crunch",
                ],
                cwd=REPO_ROOT,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )

            probe = AsyncExchangeClient(uds_path=uds, shm_name=shm)
            try:
                await asyncio.sleep(1.3)
                self.assertIsNone(ex.poll(), "Exchange exited prematurely")
                self.assertIsNone(swarm_proc.poll(), "Swarm process did not stay up before kill test")

                # Abruptly SIGKILL Process 3 (swanpit-swarm)
                swarm_proc.kill()
                swarm_proc.wait(timeout=3)
                await asyncio.sleep(0.25)

                # Verify Process 1 (swanpit-exchange) is completely unaffected!
                self.assertIsNone(ex.poll(), "Exchange crashed after SIGKILL of swanpit-swarm!")
                self.assertIsNone(bots.poll(), "Bots crashed after SIGKILL of swanpit-swarm!")

                # Brand-new client connects and trades cleanly on surviving exchange
                got_snap = asyncio.Event()
                got_trade = asyncio.Event()

                def _on_ev(mt: MsgType, ev: object) -> None:
                    if mt == MsgType.BookL2Snapshot:
                        got_snap.set()
                    elif mt == MsgType.TradeEvent:
                        got_trade.set()

                probe.on_event(_on_ev)
                self.assertTrue(await probe.connect(timeout_s=2.0))
                await probe.register_account(88, 1_000_000 * QUOTE_SCALE, max_leverage=5)
                await probe.submit_order(
                    88, Side.Buy, OrderType.Market, TimeInForce.IOC, 0, 1 * QTY_SCALE
                )
                await asyncio.wait_for(got_snap.wait(), timeout=2.0)
                await asyncio.wait_for(got_trade.wait(), timeout=2.0)
            finally:
                await probe.close()
                for proc in (swarm_proc, bots, ex):
                    if proc.poll() is None:
                        proc.send_signal(signal.SIGINT)
                        try:
                            proc.wait(timeout=4)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=2)
                    if proc.stdout:
                        proc.stdout.close()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
