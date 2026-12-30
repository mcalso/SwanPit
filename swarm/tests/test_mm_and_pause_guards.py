"""Regression tests for Market Maker Pro upgrades & Pause State UX/backend guards."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import unittest

from swarm.broker import AgentBrokerGateway
from swarm.client.wire import (
    AccountStateEvent,
    ClockCommand,
    ClockMode,
    GuardrailReason,
    GuardrailTriggeredEvent,
    MMRegimeMode,
    MsgType,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    RATE_SCALE,
    SetGuardrailReq,
    Side,
    TradeEvent,
)
from swarm.isolation import AmbientNoiseFeed, EpistemicAuditor, NewsWireFormatter
from swarm.llm_router import DemoCognitiveEngine
from swarm.personas.catalog import get_default_personas, get_persona_by_id
from swarm.runtime import DIRECTOR_SHOCK_PRESETS, EVENT_ARCS, SwarmRuntime
from swarm.validator import validate_decision

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeClient:
    def __init__(self) -> None:
        self.is_connected = True
        self.guardrails: list[SetGuardrailReq] = []
        self.orders: list[dict] = []
        self.batch_cancels: list[tuple[int, object]] = []
        self.shocks: list[tuple[int, str]] = []
        self.clock_cmds: list[tuple[ClockCommand, ClockMode]] = []

    async def set_guardrail(self, req: SetGuardrailReq) -> None:
        self.guardrails.append(req)

    async def submit_order(self, **kwargs) -> int:
        self.orders.append(kwargs)
        return len(self.orders)

    async def batch_cancel(self, account_id: int, side_filter: object = None) -> None:
        self.batch_cancels.append((account_id, side_filter))

    async def inject_shock(self, shock_id: int, headline: str) -> None:
        self.shocks.append((shock_id, headline))

    async def clock_control(
        self, command: ClockCommand = ClockCommand.Resume, clock_mode: ClockMode = ClockMode.RealtimeTheatre, **kwargs
    ) -> None:
        self.clock_cmds.append((command, clock_mode))

    async def register_account(self, *args, **kwargs) -> None:
        pass

    async def set_external_index(self, *args, **kwargs) -> None:
        pass


class _FakeSchedulerForBroker:
    def __init__(self) -> None:
        self.client = _FakeClient()
        self.account_states = {}
        self.agents = {}
        self._sim_ts_ns = 1_000_000_000
        self.manual_mm_override_until_ns = 0
        self.mm_control_history = []


class TestMarketMakerProAndPauseGuards(unittest.TestCase):
    def test_broker_allows_zero_exit_ratio_cancel_only_guardrail(self) -> None:
        sched = _FakeSchedulerForBroker()
        broker = AgentBrokerGateway(sched)
        mm_persona = get_persona_by_id("MM-Chief", get_default_personas("demo"))
        assert mm_persona is not None
        api_key = broker.issue_credential_for_persona(mm_persona)

        res = asyncio.run(
            broker.set_guardrail(
                api_key,
                pull_if_spread_bps_gt=250,
                exit_ratio_ppm=0,
            )
        )
        self.assertTrue(res["ok"])
        self.assertEqual(len(sched.client.guardrails), 1)
        self.assertEqual(sched.client.guardrails[0].pull_if_spread_bps_gt, 250)
        self.assertEqual(sched.client.guardrails[0].exit_ratio_ppm, 0)
        self.assertEqual(sched.client.guardrails[0].cancel_open_on_trip, 1)

    def test_mm_chief_demo_cancel_only_guardrail_and_inventory_awareness(self) -> None:
        engine = DemoCognitiveEngine()
        mm = get_persona_by_id("MM-Chief", get_default_personas("demo"))
        assert mm is not None

        # Ensure updated MM-Chief system prompt stays 100% epistemically clean
        EpistemicAuditor.assert_clean(mm.system_prompt, context_label="MM-Chief")

        # 1. Calm normal regime uses tight competitive ~2.0 bps spread & gamma 0.25 (eliminates bid-ask bounce gaps!)
        calm_prompt = (
            "TRIGGER: PERIODIC\n"
            "BOOK: mark=$10,000.00 spread=2.40bps OFI=+0.05 depth_evap=0.0%\n"
            "ACCOUNT: pos=+10.00 recent_liquidations=0\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(none)\n"
        )
        d_calm = validate_decision(engine.infer(mm, calm_prompt), mm)
        self.assertEqual(d_calm.action.action_type, "mm_control")
        assert d_calm.action.mm_params is not None
        self.assertEqual(d_calm.action.mm_params.regime_mode, MMRegimeMode.Normal)
        self.assertGreaterEqual(d_calm.action.mm_params.base_spread_bps_x100, 180)
        self.assertLessEqual(d_calm.action.mm_params.base_spread_bps_x100, 350)
        self.assertGreaterEqual(d_calm.action.mm_params.inventory_skew_gamma_ppm, 220_000)

        # 2. Severe shock with DEFENSIVE_WIDEN arms cancel-only guardrail (exit_ratio_ppm == 0!)
        widen_prompt = (
            "TRIGGER: WIRE_NEWS\n"
            "BOOK: mark=$9,800.00 spread=18.00bps OFI=-0.65 depth_evap=25.0%\n"
            "ACCOUNT: pos=+50.00 recent_liquidations=2\n"
            "WIRE_FEED:\n[WIRE #1]: Exchange reports elevated outflows\nTRADING_FLOOR_CHAT:\n(none)\n"
        )
        d_widen = validate_decision(engine.infer(mm, widen_prompt), mm)
        assert d_widen.action.mm_params is not None
        self.assertEqual(d_widen.action.mm_params.regime_mode, MMRegimeMode.DefensiveWiden)
        self.assertIsNotNone(d_widen.guardrail)
        assert d_widen.guardrail is not None
        self.assertEqual(d_widen.guardrail.exit_ratio_ppm, 0)
        self.assertGreaterEqual(d_widen.guardrail.pull_if_spread_bps_gt, 200)

        # 3. Severe shock with PULL_ALL_BIDS does NOT arm self-tripping SpreadWiden guardrail!
        pull_prompt = (
            "TRIGGER: WIRE_NEWS\n"
            "BOOK: mark=$9,500.00 spread=45.00bps OFI=-0.92 depth_evap=65.0%\n"
            "ACCOUNT: pos=+80.00 recent_liquidations=3\n"
            "WIRE_FEED:\n[WIRE #2]: FLASH: Major prime custodian halts all withdrawals amid insolvency\n"
            "TRADING_FLOOR_CHAT:\n(none)\n"
        )
        d_pull = validate_decision(engine.infer(mm, pull_prompt), mm)
        assert d_pull.action.mm_params is not None
        self.assertEqual(d_pull.action.mm_params.regime_mode, MMRegimeMode.PullAllBids)
        self.assertIsNone(d_pull.guardrail)

        # 4. Elevated one-sided inventory ($6M short = -600 lots @ $10k) raises gamma strongly in NORMAL mode
        inv_prompt = (
            "TRIGGER: PRICE_MOVE_PCT\n"
            "BOOK: mark=$10,000.00 spread=6.00bps OFI=+0.10 depth_evap=0.0%\n"
            "ACCOUNT: pos=-600.00 recent_liquidations=0\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(none)\n"
        )
        d_inv = validate_decision(engine.infer(mm, inv_prompt), mm)
        assert d_inv.action.mm_params is not None
        self.assertEqual(d_inv.action.mm_params.regime_mode, MMRegimeMode.Normal)
        self.assertGreaterEqual(d_inv.action.mm_params.inventory_skew_gamma_ppm, 500_000)

        # 5. Extreme inventory ($13M short) unwinds ONLY when spread is healthy (<= 20 bps), NEVER in wide vacuum!
        ext_healthy = (
            "TRIGGER: PRICE_MOVE_PCT\n"
            "BOOK: mark=$10,000.00 spread=8.00bps OFI=+0.05 depth_evap=0.0%\n"
            "ACCOUNT: pos=-1300.00 recent_liquidations=0\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(none)\n"
        )
        d_unwind = validate_decision(engine.infer(mm, ext_healthy), mm)
        assert d_unwind.action.mm_params is not None
        self.assertEqual(d_unwind.action.mm_params.regime_mode, MMRegimeMode.AggressiveUnwind)

        ext_vacuum = (
            "TRIGGER: PRICE_MOVE_PCT\n"
            "BOOK: mark=$10,000.00 spread=85.00bps OFI=+0.05 depth_evap=70.0%\n"
            "ACCOUNT: pos=-1300.00 recent_liquidations=0\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(none)\n"
        )
        d_no_vac_unwind = validate_decision(engine.infer(mm, ext_vacuum), mm)
        assert d_no_vac_unwind.action.mm_params is not None
        self.assertNotEqual(d_no_vac_unwind.action.mm_params.regime_mode, MMRegimeMode.AggressiveUnwind)

    def test_runtime_blocks_whale_orders_and_shocks_while_paused(self) -> None:
        rt = SwarmRuntime(provider="demo", enable_ws=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]
        rt._human_whale_registered = True

        async def _run() -> None:
            # Pause via clock_control
            ack = await rt.handle_god_command({"cmd": "clock_control", "action": "pause"})
            self.assertIsNotNone(ack)
            assert ack is not None
            self.assertTrue(ack["is_paused"])
            self.assertTrue(rt.scheduler.is_paused)

            # Whale order, custom wire, event arc start & advance MUST all be rejected while paused!
            for blocked_cmd in (
                {"cmd": "human_whale_order", "side": "sell", "qty": 200},
                {"cmd": "inject_shock", "headline": "FLASH: test shock"},
                {"cmd": "start_event_arc", "arc_id": "custodian_halt"},
                {"cmd": "advance_event_arc", "arc_id": "custodian_halt"},
            ):
                err = await rt.handle_god_command(blocked_cmd)
                self.assertIsNotNone(err)
                assert err is not None
                self.assertEqual(err.get("type"), "cmd_error")
                self.assertEqual(err.get("code"), "PAUSED")

            self.assertEqual(len(fake.orders), 0)
            self.assertEqual(len(fake.shocks), 0)

            # Resume via clock_control -> whale order & shock now execute cleanly!
            ack2 = await rt.handle_god_command({"cmd": "clock_control", "action": "resume"})
            assert ack2 is not None
            self.assertFalse(ack2["is_paused"])

            ok_whale = await rt.handle_god_command({"cmd": "human_whale_order", "side": "sell", "qty": 200})
            assert ok_whale is not None
            self.assertEqual(ok_whale.get("type"), "cmd_ack")
            self.assertEqual(len(fake.orders), 1)

            ok_shock = await rt.handle_god_command({"cmd": "inject_shock", "headline": "FLASH: resumed"})
            assert ok_shock is not None
            self.assertEqual(ok_shock.get("type"), "cmd_ack")
            self.assertEqual(len(fake.shocks), 1)

        asyncio.run(_run())

    def test_studio_pause_banner_and_guard_markup_present(self) -> None:
        html = (REPO_ROOT / "studio" / "index.html").read_text(encoding="utf-8")
        css = (REPO_ROOT / "studio" / "styles.css").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "studio" / "js" / "app.js").read_text(encoding="utf-8")
        i18n_js = (REPO_ROOT / "studio" / "js" / "i18n.js").read_text(encoding="utf-8")

        self.assertIn('id="pausedPill"', html)
        self.assertIn('id="studioToast"', html)
        self.assertIn(".pill-paused", css)
        self.assertIn(".prov-pill", css)
        self.assertIn("syncPauseUI", app_js)
        self.assertIn("formatProviderTag", app_js)
        self.assertIn('selectedKeyId: ""', app_js)
        self.assertIn("autoBoundSquad", app_js)
        self.assertIn('type === "cmd_error"', app_js)
        self.assertIn('type === "clock_state"', app_js)
        self.assertIn("pillPaused", i18n_js)
        self.assertIn("msgPausedBlocked", i18n_js)
        self.assertIn("msgKeyAutoBound", i18n_js)

    def test_launch_ai_group_routes_saved_deepseek_key_to_personas(self) -> None:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            vpath = str(Path(td) / "vault.json")
            rt = SwarmRuntime(provider="demo", enable_ws=False, vault_path=vpath)
            fake = _FakeClient()
            rt.client = fake  # type: ignore[assignment]
            rt.scheduler.client = fake  # type: ignore[assignment]
            rt.scheduler.is_paused = True  # prevent background real HTTP call during unit test

            # Save a DeepSeek key profile + group bound to it in isolated temp vault
            rt.vault.update_state(
                {
                    "save_keys": True,
                    "keys": [
                        {
                            "id": "key-ds-test",
                            "label": "My DeepSeek",
                            "provider": "deepseek",
                            "model": "deepseek-chat",
                            "api_key": "sk-test-fake-deepseek-key-1234567890",
                        }
                    ],
                    "groups": [
                        {
                            "id": "grp-ds",
                            "name": "DS Squad",
                            "bots": [
                                {
                                    "id": "b1",
                                    "agent_id": "DS-Trend",
                                    "key_id": "key-ds-test",
                                    "strategy_style": "momentum",
                                    "tier": 2,
                                    "initial_balance_usd": 500_000,
                                    "max_leverage": 5,
                                    "budget_rmb": 20.0,
                                    "enabled": True,
                                }
                            ],
                        }
                    ],
                },
                persist=True,
            )

            async def _launch() -> dict:
                res = await rt.handle_god_command(
                    {"cmd": "launch_ai_group", "group_id": "grp-ds", "lang": "zh"}
                )
                assert res is not None
                return res

            ack = asyncio.run(_launch())
            self.assertTrue(ack["ok"])
            self.assertEqual(len(ack["added"]), 1)
            desk_meta = ack["added"][0]["desk"]
            self.assertEqual(desk_meta["agent_id"], "DS-Trend")
            self.assertEqual(desk_meta["model_provider"], "deepseek")
            self.assertEqual(desk_meta["model_name"], "deepseek-chat")
            self.assertNotIn("api_key", desk_meta)

            # Verify live mounted PersonaSpec holds the resolved DeepSeek credentials!
            mounted = get_persona_by_id("DS-Trend", rt.scheduler.personas)
            self.assertIsNotNone(mounted)
            assert mounted is not None
            self.assertEqual(mounted.model_provider, "deepseek")
            self.assertEqual(mounted.model_name, "deepseek-chat")
            self.assertEqual(mounted.api_key, "sk-test-fake-deepseek-key-1234567890")

    def test_desk_detail_tracks_volume_win_rate_drawdown_and_equity_curve(self) -> None:
        rt = SwarmRuntime(provider="demo", enable_ws=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]

        # Simulate fills for Whale-Predator (account_id=30, initial $4M):
        # 1. Buy 10 lots @ $10,000 ($100,000 notional)
        # 2. Sell 10 lots @ $10,500 ($105,000 notional -> +$5,000 win!)
        # 3. Buy 10 lots @ $10,500 ($105,000 notional)
        # 4. Sell 10 lots @ $10,200 ($102,000 notional -> -$3,000 loss!)
        trades = [
            TradeEvent(1, 1_000_000_000, 1, 10_000 * PRICE_SCALE, 10 * QTY_SCALE, 1, 2, 10, 30, Side.Buy, 0),
            TradeEvent(2, 2_000_000_000, 2, 10_500 * PRICE_SCALE, 10 * QTY_SCALE, 3, 4, 10, 30, Side.Sell, 0),
            TradeEvent(3, 3_000_000_000, 3, 10_500 * PRICE_SCALE, 10 * QTY_SCALE, 5, 6, 10, 30, Side.Buy, 0),
            TradeEvent(4, 4_000_000_000, 4, 10_200 * PRICE_SCALE, 10 * QTY_SCALE, 7, 8, 10, 30, Side.Sell, 0),
        ]
        # Account equity peaks at $4,500,000 then drops to $4,050,000 -> 10.0% max drawdown!
        accts = [
            AccountStateEvent(5, 1_000_000_000, 30, 0, 0, 4_500_000 * QUOTE_SCALE, 0, 0, 0, 0, 0, 150 * QUOTE_SCALE),
            AccountStateEvent(6, 3_000_000_000, 30, 0, 0, 4_050_000 * QUOTE_SCALE, 0, 0, 0, 0, 0, 300 * QUOTE_SCALE),
        ]

        async def _run() -> dict:
            for te in trades:
                await rt.scheduler.handle_exchange_event(MsgType.TradeEvent, te)
            for ae in accts:
                await rt.scheduler.handle_exchange_event(MsgType.AccountStateEvent, ae)
            res = await rt.handle_god_command({"cmd": "get_desk_detail", "account_id": 30})
            assert res is not None
            return res

        resp = asyncio.run(_run())
        self.assertEqual(resp["type"], "desk_detail")
        d = resp["data"]
        self.assertEqual(d["agent_id"], "Whale-Predator")
        self.assertEqual(d["fills"], 4)
        self.assertAlmostEqual(d["volume_contracts"], 40.0, places=2)
        self.assertAlmostEqual(d["volume_usd"], 412_000.0, places=1)
        self.assertEqual(d["closed_trades"], 2)
        self.assertEqual(d["winning_trades"], 1)
        self.assertEqual(d["losing_trades"], 1)
        self.assertAlmostEqual(d["win_rate_pct"], 50.0, places=1)
        self.assertAlmostEqual(d["realized_pnl_usd"], 2_000.0, places=1)
        self.assertAlmostEqual(d["profit_factor"], 5000.0 / 3000.0, places=2)
        self.assertAlmostEqual(d["max_drawdown_pct"], 10.0, places=2)
        self.assertGreaterEqual(len(d["equity_curve"]), 2)
        self.assertEqual(len(d["recent_fills"]), 4)

        # Malformed non-numeric account_id returns clean cmd_error instead of raising ValueError
        bad = asyncio.run(rt.handle_god_command({"cmd": "get_desk_detail", "account_id": "not-a-number"}))
        assert bad is not None
        self.assertEqual(bad.get("type"), "cmd_error")

    def test_studio_filters_and_equity_curve_chart_render(self) -> None:
        import subprocess

        html = (REPO_ROOT / "studio" / "index.html").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "studio" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="selSquareFilter"', html)
        self.assertIn('id="selThoughtFilter"', html)
        self.assertIn('id="deskDetailModal"', html)
        self.assertIn('id="deskEquityCanvas"', html)
        self.assertIn("openDeskDetailModal", app_js)
        self.assertIn("syncFeedFilterOptions", app_js)

        # Headless Node.js smoke test for EquityCurveChart rendering (no NaN / exceptions!)
        import shutil
        node_bin = shutil.which("node") or "/opt/homebrew/bin/node"
        charts_url = "file://" + str(REPO_ROOT / "studio" / "js" / "charts.js")
        node_script = f"""
globalThis.localStorage = {{ getItem: () => "en", setItem: () => {{}} }};
globalThis.window = {{ devicePixelRatio: 1, addEventListener: () => {{}} }};
globalThis.document = {{ documentElement: {{ lang: "en" }}, title: "", querySelectorAll: () => [] }};
const {{ EquityCurveChart }} = await import({json.dumps(charts_url)});
const ops = [];
const mockCtx = {{
  setTransform() {{}}, scale() {{}}, save() {{}}, restore() {{}}, clearRect() {{}},
  fillRect() {{ ops.push('fillRect'); }}, strokeRect() {{}}, beginPath() {{}},
  moveTo() {{}}, lineTo() {{}}, closePath() {{}}, stroke() {{ ops.push('stroke'); }},
  fill() {{ ops.push('fill'); }}, arc() {{}}, setLineDash() {{}},
  fillText(txt) {{ ops.push('text:' + txt); }},
  measureText(txt) {{ return {{ width: String(txt).length * 6 }}; }},
  createLinearGradient() {{ return {{ addColorStop() {{}} }}; }},
}};
const mockCanvas = {{
  width: 600, height: 180, style: {{}},
  getContext() {{ return mockCtx; }},
  getBoundingClientRect() {{ return {{ left: 0, top: 0, width: 600, height: 180 }}; }},
  addEventListener() {{}},
}};
const chart = new EquityCurveChart(mockCanvas);
chart.setData([
  [1000000000, 1000000, 0],
  [5000000000, 1150000, 25],
  [9000000000, 1080000, 10],
], 1000000, 1000000000);
if (!ops.includes('stroke') || !ops.includes('fill')) {{
  throw new Error('EquityCurveChart did not draw polyline & area');
}}
console.log('EQUITY_CHART_OK', ops.length);
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", node_script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("EQUITY_CHART_OK", proc.stdout)

    def test_mm_chief_empty_book_recovery_and_short_squeeze_defense(self) -> None:
        engine = DemoCognitiveEngine()
        mm = get_persona_by_id("MM-Chief", get_default_personas("demo"))
        assert mm is not None

        # 1. Exact live incident repro: empty book (bid=$0, ask=$0, spread=0.00bps) with $13.8M inventory
        #    MUST NEVER enter AGGRESSIVE_UNWIND — must immediately recover NORMAL quoting!
        empty_book_prompt = (
            "WAKEUP_TRIGGER: WIRE_NEWS\n"
            "ACCOUNT: equity=$2,870,402.00 pos=+264.700\n"
            "MARKET: mark=$52,382.64 last=$52,387.20 bid=$0.00 ask=$0.00 spread=0.00bps "
            "OBI=+0.00 OFI=+0.00 top5_bid=0.0 lots ($0.00M) top5_ask=0.0 lots ($0.00M) "
            "depth_evap=0.0% recent_liquidations=0\n"
            "WIRE_FEED:\n[WIRE]: Routine check\nTRADING_FLOOR_CHAT:\n(quiet)\n"
        )
        d_rec = validate_decision(engine.infer(mm, empty_book_prompt), mm)
        assert d_rec.action.mm_params is not None
        self.assertEqual(d_rec.action.mm_params.regime_mode, MMRegimeMode.Normal)
        self.assertGreaterEqual(d_rec.action.mm_params.inventory_skew_gamma_ppm, 500_000)

        # 2. Major relief/resumption wire with heavy inventory MUST restore NORMAL (never AGGRESSIVE_UNWIND!)
        relief_prompt = (
            "WAKEUP_TRIGGER: WIRE_NEWS\n"
            "ACCOUNT: equity=$2,870,402.00 pos=+264.700\n"
            "MARKET: mark=$52,382.64 bid=$52,370.00 ask=$52,395.00 spread=4.77bps "
            "OBI=+0.05 OFI=+0.05 depth_evap=0.0% recent_liquidations=0\n"
            "WIRE_FEED:\n[WIRE]: RESOLVED: withdrawals officially RESUMED across all liquidity pools\n"
            "TRADING_FLOOR_CHAT:\n(quiet)\n"
        )
        d_relief = validate_decision(engine.infer(mm, relief_prompt), mm)
        assert d_relief.action.mm_params is not None
        self.assertEqual(d_relief.action.mm_params.regime_mode, MMRegimeMode.Normal)

        # 3. Violent upward short squeeze (OFI >= +0.85, evap >= 40%) -> DEFENSIVE_WIDEN + cancel-only guardrail!
        squeeze_prompt = (
            "WAKEUP_TRIGGER: PRICE_MOVE_PCT\n"
            "ACCOUNT: equity=$25,000,000.00 pos=-120.000\n"
            "MARKET: mark=$14,500.00 bid=$14,480.00 ask=$14,520.00 spread=27.59bps "
            "OBI=+0.82 OFI=+0.91 depth_evap=55.0% recent_liquidations=0\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(quiet)\n"
        )
        d_sq = validate_decision(engine.infer(mm, squeeze_prompt), mm)
        assert d_sq.action.mm_params is not None
        self.assertEqual(d_sq.action.mm_params.regime_mode, MMRegimeMode.DefensiveWiden)
        self.assertIsNotNone(d_sq.guardrail)
        assert d_sq.guardrail is not None
        self.assertEqual(d_sq.guardrail.exit_ratio_ppm, 0)

    def test_organic_ambient_wire_feed_catalysts_and_epistemic_hygiene(self) -> None:
        feed = AmbientNoiseFeed()
        engine = DemoCognitiveEngine()
        mm = get_persona_by_id("MM-Chief", get_default_personas("demo"))
        whale = get_persona_by_id("Whale-Predator", get_default_personas("demo"))
        assert mm is not None and whale is not None

        # Index 0 MUST stay strictly neutral for cold-start discipline
        first = feed.next_headline()
        self.assertEqual(engine._score_text(first), 0.0)

        mild_bull_seen = 0
        mild_bear_seen = 0
        for i in range(18):
            h = feed.next_headline()
            EpistemicAuditor.assert_clean(h, context_label=f"ambient_{i}")
            w = NewsWireFormatter.format_bulletin(900_000 + i, (i + 1) * 1_000_000_000, h)
            sc = engine._score_text(w.formatted_text)
            if 0.25 <= sc < 0.60:
                mild_bull_seen += 1
            elif -0.60 < sc <= -0.25:
                mild_bear_seen += 1
            # Mild organic catalysts MUST NEVER panic MM-Chief into PULL_ALL_BIDS!
            mm_prompt = (
                "WAKEUP_TRIGGER: WIRE_NEWS\n"
                "ACCOUNT: equity=$30,000,000.00 pos=+10.000\n"
                "MARKET: mark=$10,000.00 bid=$9,997.50 ask=$10,002.50 spread=5.00bps "
                "OBI=+0.02 OFI=+0.05 depth_evap=0.0% recent_liquidations=0\n"
                f"WIRE_FEED:\n  {w.formatted_text}\nTRADING_FLOOR_CHAT:\n(quiet)\n"
            )
            d_mm = validate_decision(engine.infer(mm, mm_prompt), mm)
            assert d_mm.action.mm_params is not None
            self.assertEqual(d_mm.action.mm_params.regime_mode, MMRegimeMode.Normal)

        self.assertGreaterEqual(mild_bull_seen, 2)
        self.assertGreaterEqual(mild_bear_seen, 2)

        # Whale-Predator tactically engages on a mild bearish organic catalyst instead of always holding!
        bear_h = next(h for h in AmbientNoiseFeed.ORGANIC_CATALYST_HEADLINES if engine._score_text(h) < 0)
        whale_prompt = (
            "WAKEUP_TRIGGER: WIRE_NEWS\n"
            "ACCOUNT: equity=$4,000,000.00 pos=+0.000\n"
            "MARKET: mark=$10,000.00 bid=$9,997.50 ask=$10,002.50 spread=5.00bps "
            "OBI=-0.10 OFI=-0.15 depth_evap=0.0% recent_liquidations=0\n"
            f"WIRE_FEED:\n  [00:01:00 UTC] [WIRE] {bear_h}\nTRADING_FLOOR_CHAT:\n(quiet)\n"
        )
        d_whale = validate_decision(engine.infer(whale, whale_prompt), whale)
        self.assertEqual(d_whale.action.action_type, "market")
        self.assertEqual(d_whale.action.side, "sell")

    def test_system_pools_tracking_respawn_and_desk_inspector(self) -> None:
        rt = SwarmRuntime(provider="demo", enable_ws=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]

        async def _run() -> tuple[dict, dict, dict]:
            # Simulate fills + liquidation + respawn on MM-2 Passive (acct 11) and a fill on Human-Whale (acct 99)
            t1 = TradeEvent(1, 1_000_000_000, 1, 10_000 * PRICE_SCALE, 20 * QTY_SCALE, 1, 2, 11, 99, Side.Buy, 0)
            await rt.scheduler.handle_exchange_event(MsgType.TradeEvent, t1)
            a_elim = AccountStateEvent(
                seq_no=2, sim_ts_ns=2_000_000_000, account_id=11, is_eliminated=True, role_flags=1,
                wallet_balance=0, position_qty=0, entry_notional=0, unrealized_pnl=0,
                open_order_margin=0, liq_price=0, realized_fee_total=0,
            )
            await rt.scheduler.handle_exchange_event(MsgType.AccountStateEvent, a_elim)
            a_respawn = AccountStateEvent(
                seq_no=3, sim_ts_ns=8_000_000_000, account_id=11, is_eliminated=False, role_flags=1,
                wallet_balance=20_000_000 * QUOTE_SCALE, position_qty=0, entry_notional=0,
                unrealized_pnl=0, open_order_margin=0, liq_price=0, realized_fee_total=0,
            )
            await rt.scheduler.handle_exchange_event(MsgType.AccountStateEvent, a_respawn)
            a_human = AccountStateEvent(
                seq_no=4, sim_ts_ns=9_000_000_000, account_id=99, is_eliminated=False, role_flags=0,
                wallet_balance=25_000_000 * QUOTE_SCALE, position_qty=20 * QTY_SCALE,
                entry_notional=200_000 * QUOTE_SCALE, unrealized_pnl=5_000 * QUOTE_SCALE,
                open_order_margin=0, liq_price=0, realized_fee_total=80 * QUOTE_SCALE,
            )
            await rt.scheduler.handle_exchange_event(MsgType.AccountStateEvent, a_human)

            init_resp = await rt.handle_god_command({"cmd": "get_state"})
            mm2_detail = await rt.handle_god_command({"cmd": "get_desk_detail", "account_id": 11})
            human_detail = await rt.handle_god_command({"cmd": "get_desk_detail", "account_id": 99})
            assert init_resp and mm2_detail and human_detail
            return init_resp, mm2_detail, human_detail

        init_resp, mm2_detail, human_detail = asyncio.run(_run())
        pools = init_resp["data"]["system_pools"]
        self.assertEqual(len(pools), 5)
        mm2_row = next(p for p in pools if p["account_id"] == 11)
        self.assertEqual(mm2_row["agent_id"], "MM-2 Passive")
        self.assertEqual(mm2_row["status"], "ALIVE")
        self.assertEqual(mm2_row["respawn_count"], 1)
        self.assertEqual(mm2_row["fills"], 1)

        self.assertEqual(mm2_detail["type"], "desk_detail")
        self.assertTrue(mm2_detail["data"]["is_system_pool"])
        self.assertEqual(mm2_detail["data"]["respawn_count"], 1)
        self.assertEqual(len(mm2_detail["data"]["recent_fills"]), 1)

        self.assertEqual(human_detail["type"], "desk_detail")
        self.assertEqual(human_detail["data"]["agent_id"], "Human-Whale")
        self.assertEqual(human_detail["data"]["initial_balance_usd"], 25_000_000)
        self.assertAlmostEqual(human_detail["data"]["pnl_pct"], 0.02, places=2)
        self.assertAlmostEqual(human_detail["data"]["position_qty"], 20.0, places=2)
        self.assertAlmostEqual(human_detail["data"]["volume_usd"], 200_000.0, places=1)

        # Studio UI exposes the AI / POOLS leaderboard toggle & INITIAL_SYSTEM_POOLS
        html = (REPO_ROOT / "studio" / "index.html").read_text(encoding="utf-8")
        app_js = (REPO_ROOT / "studio" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="lbViewTabs"', html)
        self.assertIn('data-lb-view="pools"', html)
        self.assertIn("INITIAL_SYSTEM_POOLS", app_js)

    def test_whale_desk_flatten_cancel_twap_and_bart_combo(self) -> None:
        from swarm.client.wire import OrderFlags

        rt = SwarmRuntime(provider="demo", enable_ws=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]
        rt._human_registered = True

        async def _run() -> None:
            # 1. Flatten when already flat -> no order submitted
            flat0 = await rt.handle_god_command({"cmd": "human_whale_flatten"})
            assert flat0 is not None
            self.assertFalse(flat0["flattened"])
            self.assertEqual(len(fake.orders), 0)

            # 2. Seed +150 lot long on Human Whale (#99) -> flatten submits ReduceOnly Sell for 150 lots
            a99 = AccountStateEvent(
                seq_no=1, sim_ts_ns=1_000_000_000, account_id=99, is_eliminated=False, role_flags=0,
                wallet_balance=25_000_000 * QUOTE_SCALE, position_qty=150 * QTY_SCALE,
                entry_notional=1_500_000 * QUOTE_SCALE, unrealized_pnl=0,
                open_order_margin=0, liq_price=0, realized_fee_total=0,
            )
            await rt.scheduler.handle_exchange_event(MsgType.AccountStateEvent, a99)
            flat1 = await rt.handle_god_command({"cmd": "human_whale_flatten"})
            assert flat1 is not None
            self.assertTrue(flat1["flattened"])
            self.assertEqual(flat1["side"], "sell")
            self.assertAlmostEqual(flat1["qty"], 150.0, places=2)
            self.assertEqual(len(fake.orders), 1)
            self.assertEqual(fake.orders[0]["side"], Side.Sell)
            self.assertEqual(fake.orders[0]["qty"], 150 * QTY_SCALE)
            self.assertTrue(fake.orders[0]["flags"] & int(OrderFlags.ReduceOnly))

            # 3. Start TWAP Buy program (4 slices over 1.5s) -> executes slices summing to 120 lots
            fake.orders.clear()
            ack_twap = await rt.handle_god_command(
                {"cmd": "human_whale_program", "mode": "twap_buy", "qty": 120, "slices": 4, "duration_s": 1.5}
            )
            assert ack_twap is not None
            self.assertEqual(ack_twap["type"], "cmd_ack")
            await asyncio.sleep(1.85)
            self.assertEqual(len(fake.orders), 4)
            total_lots = sum(o["qty"] for o in fake.orders)
            self.assertAlmostEqual(total_lots / QTY_SCALE, 120.0, places=1)
            self.assertTrue(all(o["side"] == Side.Buy for o in fake.orders))
            self.assertFalse(rt._whale_prog_state["active"])

            # 4. Start Bart combo -> cancel cleanly via human_whale_cancel_all (sends BatchCancelReq!)
            fake.orders.clear()
            fake.batch_cancels.clear()
            ack_combo = await rt.handle_god_command(
                {"cmd": "human_whale_program", "mode": "combo_pump_dump", "qty": 100}
            )
            assert ack_combo is not None
            self.assertTrue(rt._whale_prog_state["active"])
            await asyncio.sleep(0.05)
            cxl = await rt.handle_god_command({"cmd": "human_whale_cancel_all"})
            assert cxl is not None
            self.assertTrue(cxl["stopped_program"])
            self.assertFalse(rt._whale_prog_state["active"])
            self.assertEqual(len(fake.batch_cancels), 1)
            self.assertEqual(fake.batch_cancels[0][0], 99)

            # 5. While paused, flatten/program/random are blocked with PAUSED, but cancel & ambient freq still work!
            rt.scheduler.is_paused = True
            for blocked in (
                {"cmd": "human_whale_flatten"},
                {"cmd": "human_whale_program", "mode": "twap_sell", "qty": 50},
                {"cmd": "trigger_random_event"},
            ):
                err = await rt.handle_god_command(blocked)
                assert err is not None
                self.assertEqual(err.get("code"), "PAUSED")
            ok_cxl = await rt.handle_god_command({"cmd": "human_whale_cancel_all"})
            assert ok_cxl is not None
            self.assertEqual(ok_cxl["type"], "cmd_ack")
            ok_amb = await rt.handle_god_command({"cmd": "set_ambient_interval", "interval_s": 0})
            assert ok_amb is not None
            self.assertEqual(ok_amb["ambient_interval_s"], 0.0)

        asyncio.run(_run())

    def test_wire_director_arcs_presets_random_and_ambient_interval(self) -> None:
        engine = DemoCognitiveEngine()
        # 1. Every staged arc & single-shot preset MUST be 100% epistemically clean
        self.assertIn("fake_hack_whipsaw", EVENT_ARCS)
        self.assertIn("sec_lawsuit", EVENT_ARCS)
        for arc_id, spec in EVENT_ARCS.items():
            stages = spec["stages"]
            self.assertEqual(len(stages), 3)
            for idx, stg in enumerate(stages):
                EpistemicAuditor.assert_clean(stg["headline"], context_label=f"arc:{arc_id}:{idx}")
            # Verify bear -> stabilize -> bull polarity progression!
            self.assertLessEqual(engine._score_text(stages[0]["headline"]), -0.6)
            self.assertGreaterEqual(engine._score_text(stages[1]["headline"]), 0.25)
            self.assertGreaterEqual(engine._score_text(stages[2]["headline"]), 0.6)

        for key, preset in DIRECTOR_SHOCK_PRESETS.items():
            EpistemicAuditor.assert_clean(preset["headline"], context_label=f"preset:{key}")

        rt = SwarmRuntime(provider="demo", enable_ws=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]

        async def _run() -> None:
            # 2. Manual rhythm arc does not auto-advance and advances cleanly on demand
            ack = await rt.handle_god_command(
                {"cmd": "start_event_arc", "arc_id": "fake_hack_whipsaw", "auto_advance": False}
            )
            assert ack is not None
            self.assertFalse(rt._active_arcs["fake_hack_whipsaw"]["auto_advance"])
            await rt.handle_god_command({"cmd": "advance_event_arc", "arc_id": "fake_hack_whipsaw"})
            self.assertEqual(rt._active_arcs["fake_hack_whipsaw"]["current_idx"], 1)

            # 3. Single-shot preset_id injection works directly
            ack_s = await rt.handle_god_command({"cmd": "inject_shock", "preset_id": "fed_cut"})
            assert ack_s is not None
            self.assertEqual(ack_s["type"], "cmd_ack")
            self.assertIn("50bps emergency rate cut", fake.shocks[-1][1])

            # 4. Random event trigger avoids consecutive duplicates
            r1 = await rt.handle_god_command({"cmd": "trigger_random_event", "auto_advance": False})
            r2 = await rt.handle_god_command({"cmd": "trigger_random_event", "auto_advance": False})
            assert r1 is not None and r2 is not None
            self.assertNotEqual(f"{r1['kind']}:{r1['key']}", f"{r2['kind']}:{r2['key']}")

            # 5. Hot ambient interval update (0 = muted, 12 = fast, 60 = slow) + exposed in get_state
            a12 = await rt.handle_god_command({"cmd": "set_ambient_interval", "interval_s": 12})
            assert a12 is not None
            self.assertEqual(a12["ambient_interval_s"], 12.0)
            self.assertEqual(rt.scheduler.ambient_noise_interval_s, 12.0)
            st = await rt.handle_god_command({"cmd": "get_state"})
            assert st is not None
            self.assertEqual(st["data"]["ambient_interval_s"], 12.0)
            self.assertIn("whale_program", st["data"])

        asyncio.run(_run())

        # 6. Verify upgraded Studio DOM markup exists
        html = (REPO_ROOT / "studio" / "index.html").read_text(encoding="utf-8")
        for elem_id in (
            "selDirectorScript",
            "btnFireScript",
            "btnRandomEvent",
            "btnArcRhythm",
            "selAmbientFreq",
            "whalePosChip",
            "whaleQtyInput",
            "btnWhaleFlatten",
            "btnWhaleCancel",
            "btnComboPumpDump",
            "btnComboDumpPump",
            "whaleProgBar",
        ):
            self.assertIn(f'id="{elem_id}"', html)

    def test_kol_contrarian_liquidation_polarity_and_cancel_only_guardrail_markers(self) -> None:
        engine = DemoCognitiveEngine()
        personas = get_default_personas("demo")
        kol = get_persona_by_id("Panic-KOL", personas)
        ctr = get_persona_by_id("Contrarian-Fund", personas)
        assert kol is not None and ctr is not None

        # 1. Short-squeeze liquidation (liqs=2, OFI=+0.55, evap=0.0%, spread=5bps):
        #    Panic-KOL MUST go bullish FOMO buy (never bearish crash warning with "0% / 0bps"!)
        #    Contrarian-Fund MUST fade upward squeeze with limit SELL (never buy phantom crash!)
        squeeze_liq_prompt = (
            "WAKEUP_TRIGGER: PRICE_MOVE_PCT\n"
            "ACCOUNT: equity=$500,000.00 pos=+0.000\n"
            "MARKET: mark=$18,400.00 bid=$18,395.00 ask=$18,405.00 spread=5.43bps "
            "OBI=+0.42 OFI=+0.55 depth_evap=0.0% recent_liquidations=2\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(quiet)\n"
        )
        d_kol_sq = validate_decision(engine.infer(kol, squeeze_liq_prompt), kol)
        self.assertEqual(d_kol_sq.action.action_type, "market")
        self.assertEqual(d_kol_sq.action.side, "buy")
        self.assertGreater(d_kol_sq.sentiment, 0.5)
        self.assertNotIn("深度蒸发 0%", d_kol_sq.social_post)
        self.assertNotIn("0bps", d_kol_sq.social_post)

        d_ctr_sq = validate_decision(engine.infer(ctr, squeeze_liq_prompt), ctr)
        self.assertEqual(d_ctr_sq.action.action_type, "limit")
        self.assertEqual(d_ctr_sq.action.side, "sell")
        self.assertNotIn("深度蒸发 0.0%", d_ctr_sq.thought)

        # 2. Downward crash liquidation with intact book (evap=0.0%, spread=5bps):
        #    Panic-KOL sells & warns truthfully WITHOUT printing "深度蒸发 0%、点差飙到 0bps"!
        crash_liq_prompt = (
            "WAKEUP_TRIGGER: PRICE_MOVE_PCT\n"
            "ACCOUNT: equity=$500,000.00 pos=+10.000\n"
            "MARKET: mark=$9,400.00 bid=$9,397.50 ask=$9,402.50 spread=5.32bps "
            "OBI=-0.45 OFI=-0.55 depth_evap=0.0% recent_liquidations=2\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(quiet)\n"
        )
        d_kol_cr = validate_decision(engine.infer(kol, crash_liq_prompt), kol)
        self.assertEqual(d_kol_cr.action.action_type, "market")
        self.assertEqual(d_kol_cr.action.side, "sell")
        self.assertLess(d_kol_cr.sentiment, -0.5)
        self.assertNotIn("深度蒸发 0%", d_kol_cr.social_post)
        self.assertNotIn("点差飙到 0bps", d_kol_cr.social_post)

        # 3. Genuine vacuum crash (evap=48%, spread=32bps): metrics ARE reported accurately
        vac_crash_prompt = (
            "WAKEUP_TRIGGER: PRICE_MOVE_PCT\n"
            "ACCOUNT: equity=$500,000.00 pos=+10.000\n"
            "MARKET: mark=$9,100.00 bid=$9,085.00 ask=$9,115.00 spread=32.97bps "
            "OBI=-0.70 OFI=-0.65 depth_evap=48.0% recent_liquidations=1\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(quiet)\n"
        )
        d_kol_vac = validate_decision(engine.infer(kol, vac_crash_prompt), kol)
        self.assertEqual(d_kol_vac.action.side, "sell")
        self.assertIn("48%", d_kol_vac.social_post)
        self.assertIn("33bps", d_kol_vac.social_post)

        # 4. Stale liquidation window when OFI already calmed (+0.05) -> Contrarian & KOL HOLD!
        calm_stale_prompt = (
            "WAKEUP_TRIGGER: PERIODIC_HEARTBEAT\n"
            "ACCOUNT: equity=$500,000.00 pos=+0.000\n"
            "MARKET: mark=$10,000.00 bid=$9,997.00 ask=$10,003.00 spread=6.00bps "
            "OBI=+0.02 OFI=+0.05 depth_evap=0.0% recent_liquidations=1\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(quiet)\n"
        )
        self.assertEqual(validate_decision(engine.infer(kol, calm_stale_prompt), kol).action.action_type, "hold")
        self.assertEqual(validate_decision(engine.infer(ctr, calm_stale_prompt), ctr).action.action_type, "hold")

        # 5. GuardrailTriggeredEvent K-line declutter: exec_qty==0 (cancel-only SpreadWiden) MUST NOT
        #    pollute K-line markers, while exec_qty>0 (real stop-loss exit) DOES record a K-line marker!
        rt = SwarmRuntime(provider="demo", enable_ws=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]

        async def _run_guards() -> None:
            g_cancel_only = GuardrailTriggeredEvent(
                seq_no=1,
                sim_ts_ns=10_000_000_000,
                account_id=10,
                reason=GuardrailReason.SpreadWiden,
                trigger_price=10_000 * PRICE_SCALE,
                exec_qty=0,
                canceled_orders=8,
                trigger_latency_ns=5_000,
            )
            await rt._on_exchange_event(MsgType.GuardrailTriggeredEvent, g_cancel_only)
            self.assertEqual(len([m for m in rt._kline_markers if m["kind"] == "guardrail"]), 0)
            self.assertEqual(len([t for t in rt._recent_tape if t["kind"] == "guardrail"]), 1)

            g_real_stop = GuardrailTriggeredEvent(
                seq_no=2,
                sim_ts_ns=11_000_000_000,
                account_id=101,
                reason=GuardrailReason.StopLoss,
                trigger_price=9_950 * PRICE_SCALE,
                exec_qty=25 * QTY_SCALE,
                canceled_orders=2,
                trigger_latency_ns=4_200,
            )
            await rt._on_exchange_event(MsgType.GuardrailTriggeredEvent, g_real_stop)
            self.assertEqual(len([m for m in rt._kline_markers if m["kind"] == "guardrail"]), 1)
            self.assertEqual(len([t for t in rt._recent_tape if t["kind"] == "guardrail"]), 2)

        asyncio.run(_run_guards())

    def test_runtime_two_tier_kline_history_retains_zero_minute_over_45m(self) -> None:
        rt = SwarmRuntime(provider="demo", enable_ws=False)
        t0 = 1_000_000_000
        # Record 45 simulated minutes (5,400 x 0.5s bars) -> exceeds 30m 0.5s tail so archive rolls over!
        for idx in range(5400):
            ts = t0 + idx * 500_000_000
            px = 10_000.0 + (idx % 100) * 0.5
            rt._record_kline_trade(ts, px, 2.0, "buy" if idx % 2 == 0 else "sell")

        self.assertGreater(len(rt._kline_archive_5s), 150)
        self.assertLessEqual(len(rt._kline_bars), 3720)
        resp = asyncio.run(rt.handle_god_command({"cmd": "get_state"}))
        assert resp is not None
        bars = resp["data"]["kline_bars"]
        # 00:00 bar is STILL preserved AND timestamps are strictly increasing with zero overlap!
        self.assertEqual(bars[0][0], t0)
        self.assertEqual(bars[-1][0], t0 + 5399 * 500_000_000)
        for i in range(1, len(bars)):
            self.assertGreater(bars[i][0], bars[i - 1][0])
        self.assertLess(len(bars), 4200)

    def test_historical_dual_track_timelines_and_human_ai_blind_decoupling(self) -> None:
        import re

        from swarm.autopsy import render_autopsy_markdown
        from swarm.historical import HistoricalScenarioRunner, list_scenarios
        from swarm.isolation import EpistemicAuditor

        scenarios = list_scenarios()
        self.assertEqual(len(scenarios), 5)

        leak_re = re.compile(
            r"\b("
            r"btc|bitcoin|eth|ethereum|luna|ust|terra|ftx|ftt|alameda|usdc|circle|svb|silicon valley|"
            r"silvergate|signature|binance|coinbase|bitmex|okx|bybit|coindesk|trump|cz|zhao|sbf|bankman|"
            r"do kwon|kwon|fed|federal reserve|fdic|sec|usde|wbeth|bnsol|curve|anchor|lfg|"
            r"2019|2020|2021|2022|2023|2024|2025|2026"
            r")\b",
            re.IGNORECASE,
        )

        total_wires = 0
        for sc in scenarios:
            self.assertTrue(sc.get("summary_zh"), f"{sc['id']} missing summary_zh")
            self.assertTrue(sc.get("summary_en"), f"{sc['id']} missing summary_en")
            self.assertTrue(sc.get("microstructure_lesson_zh"), f"{sc['id']} missing microstructure_lesson_zh")
            self.assertTrue(sc.get("microstructure_lesson_en"), f"{sc['id']} missing microstructure_lesson_en")
            wires = sc.get("wires") or []
            self.assertGreaterEqual(len(wires), 14, f"{sc['id']} should have >=14 dual-track wires")
            self.assertEqual(sc.get("wire_count"), len(wires))
            total_wires += len(wires)

            prev_bar = -1
            for w in wires:
                self.assertGreaterEqual(int(w["bar_idx"]), prev_bar, f"{sc['id']} wires not sorted")
                prev_bar = int(w["bar_idx"])
                self.assertTrue(w.get("utc_iso"), f"{sc['id']} wire missing utc_iso")
                self.assertTrue(w.get("fact_zh"), f"{sc['id']} wire missing fact_zh")
                self.assertTrue(w.get("fact_en"), f"{sc['id']} wire missing fact_en")
                # AI-facing headline MUST be 100% Truman-clean & anti-memorization-clean!
                EpistemicAuditor.assert_clean(w["headline"])
                m = leak_re.search(w["headline"])
                self.assertIsNone(
                    m,
                    f"{sc['id']} AI headline leaked historical identifier '{m.group(0) if m else ''}': {w['headline']}",
                )
        self.assertGreaterEqual(total_wires, 70)

        # Verify Human/AI blind-test decoupling in HistoricalScenarioRunner:
        #   - defaults to blind_mode=False (human UI shows real title & summary)
        #   - on_wire_inject ONLY receives anonymized AI headline (NEVER fact_zh / real event names!)
        #   - on_wire_fact receives human-only fact & populates autopsy reveal + markdown!
        async def _run_runner() -> None:
            fake = _FakeClient()
            ai_wires: list[str] = []
            human_facts: list[dict] = []

            async def _on_wire(headline: str) -> None:
                ai_wires.append(headline)

            async def _on_fact(fact: dict) -> None:
                human_facts.append(fact)

            runner = HistoricalScenarioRunner(
                client=fake,  # type: ignore[arg-type]
                on_wire_inject=_on_wire,
                on_wire_fact=_on_fact,
            )
            self.assertFalse(runner.blind_mode)

            # Start at exact bar_idx of crisis_05_2025_1011's peak tariff shock wire (bar 826)
            st = await runner.start(
                "crisis_05_2025_1011",
                start_offset_key="826",
                speed=12.0,
                auto_slowmo=False,
            )
            self.assertTrue(st["active"])
            self.assertFalse(st["blind_mode"])
            self.assertTrue(st["revealed"])
            self.assertIn("2025-10-11", st["real_title_zh"])
            self.assertTrue(st.get("summary_zh"))

            # Let driver loop fire the wire at bar 826
            for _ in range(25):
                if ai_wires and human_facts:
                    break
                await asyncio.sleep(0.02)

            self.assertGreaterEqual(len(ai_wires), 1)
            self.assertGreaterEqual(len(human_facts), 1)
            for hw in ai_wires:
                EpistemicAuditor.assert_clean(hw)
                self.assertIsNone(leak_re.search(hw), f"AI wire leaked real entity: {hw}")
            self.assertTrue(human_facts[0].get("fact_zh"))
            self.assertTrue(human_facts[0].get("utc_iso"))

            reveal = runner.autopsy_reveal_summary()
            self.assertIsNotNone(reveal)
            assert reveal is not None
            self.assertGreaterEqual(len(reveal.get("fired_timeline", [])), 1)

            md = render_autopsy_markdown(
                {
                    "summary": {
                        "final_mark_price_usd": 9800.0,
                        "final_spread_bps": 12.0,
                        "peak_spread_bps": 85.0,
                        "final_ofi": -0.45,
                        "peak_liq_evap_pct": 42.0,
                        "mm_regime_switches": 2,
                        "total_liquidations": 1,
                        "backstop_absorbed_usd": 0.0,
                        "guardrail_triggers": 1,
                        "max_guardrail_latency_us": 4.5,
                    },
                    "llm_cost": {
                        "total_calls": 0,
                        "actual_cost_usd": 0.0,
                        "projected_deepseek_usd": 0.0,
                        "projected_gemini_flash_usd": 0.0,
                    },
                    "leaderboard": [],
                    "deception_events": [],
                    "historical_reveal": reveal,
                }
            )
            self.assertIn("Triggered Real-World Timeline Milestones", md)
            utc_short = str(human_facts[0]["utc_iso"])[:16].replace("T", " ")
            self.assertIn(utc_short, md)

            await runner.stop()

        asyncio.run(_run_runner())

        # Frontend DOM check: human UI defaults to non-blind (chkHistBlind unchecked) + Dossier modal exists
        html = (REPO_ROOT / "studio" / "index.html").read_text(encoding="utf-8")
        self.assertIn('<input id="chkHistBlind" type="checkbox" />', html)
        self.assertIn('id="histBriefStrip"', html)
        self.assertIn('id="histDossierModal"', html)
        self.assertIn('id="histDossierTimeline"', html)
        self.assertIn('id="histLiveSavedPill"', html)
        self.assertIn('id="chkReplayAutoPause"', html)

    def test_avg_entry_price_atomic_no_tearing_on_partial_unwind_and_flip(self) -> None:
        rt = SwarmRuntime(provider="demo", enable_ws=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]

        async def _run() -> None:
            # 1. Seed atomic AccountStateEvent for MM-Chief (#10): +28.0 lots @ $10,000 ($280k notional)
            await rt.scheduler.handle_exchange_event(
                MsgType.AccountStateEvent,
                AccountStateEvent(
                    seq_no=1,
                    sim_ts_ns=1_000_000_000,
                    account_id=10,
                    is_eliminated=False,
                    role_flags=1,
                    wallet_balance=30_000_000 * QUOTE_SCALE,
                    position_qty=28 * QTY_SCALE,
                    entry_notional=280_000 * QUOTE_SCALE,
                    unrealized_pnl=0,
                    open_order_margin=0,
                    liq_price=0,
                    realized_fee_total=0,
                ),
            )
            # 2. High-frequency partial unwind: sell 18.0 lots @ $10,005 BEFORE next AccountStateEvent
            #    Previously entry_notional stayed $280k / 10 lots = $28,000 (torn!). Now MUST remain $10,000!
            await rt.scheduler.handle_exchange_event(
                MsgType.TradeEvent,
                TradeEvent(
                    seq_no=2,
                    sim_ts_ns=1_050_000_000,
                    trade_id=1,
                    price=10_005 * PRICE_SCALE,
                    qty=18 * QTY_SCALE,
                    maker_order_id=1,
                    taker_order_id=2,
                    maker_acct=10,
                    taker_acct=20,
                    aggressor_side=Side.Buy,  # taker buys -> maker (acct 10) sells 18 lots!
                    flags=0,
                ),
            )
            d1 = rt.scheduler.build_desk_detail(account_id=10)
            assert d1 is not None
            self.assertAlmostEqual(d1["position_qty"], 10.0, places=3)
            self.assertAlmostEqual(d1["avg_entry_price"], 10_000.0, places=1)

            # 3. Flip position across zero: sell 15.0 lots @ $10,020 -> net -5.0 lots @ AVG $10,020
            await rt.scheduler.handle_exchange_event(
                MsgType.TradeEvent,
                TradeEvent(
                    seq_no=3,
                    sim_ts_ns=1_100_000_000,
                    trade_id=2,
                    price=10_020 * PRICE_SCALE,
                    qty=15 * QTY_SCALE,
                    maker_order_id=3,
                    taker_order_id=4,
                    maker_acct=10,
                    taker_acct=20,
                    aggressor_side=Side.Buy,
                    flags=0,
                ),
            )
            d2 = rt.scheduler.build_desk_detail(account_id=10)
            assert d2 is not None
            self.assertAlmostEqual(d2["position_qty"], -5.0, places=3)
            self.assertAlmostEqual(d2["avg_entry_price"], 10_020.0, places=1)

            # 4. Close completely to flat: buy 5.0 lots @ $10,010 -> net 0.0 lots, AVG MUST be 0.0!
            await rt.scheduler.handle_exchange_event(
                MsgType.TradeEvent,
                TradeEvent(
                    seq_no=4,
                    sim_ts_ns=1_150_000_000,
                    trade_id=3,
                    price=10_010 * PRICE_SCALE,
                    qty=5 * QTY_SCALE,
                    maker_order_id=5,
                    taker_order_id=6,
                    maker_acct=10,
                    taker_acct=20,
                    aggressor_side=Side.Sell,  # taker sells -> maker (acct 10) buys 5 lots!
                    flags=0,
                ),
            )
            d3 = rt.scheduler.build_desk_detail(account_id=10)
            assert d3 is not None
            self.assertAlmostEqual(d3["position_qty"], 0.0, places=3)
            self.assertEqual(d3["avg_entry_price"], 0.0)

            # 5. Zero-qty TradeEvent MUST be ignored (never corrupts fills or closed_trades!)
            fills_before = d3["fills"]
            closed_before = d3["closed_trades"]
            await rt.scheduler.handle_exchange_event(
                MsgType.TradeEvent,
                TradeEvent(
                    seq_no=5, sim_ts_ns=1_200_000_000, trade_id=4,
                    price=10_010 * PRICE_SCALE, qty=0,
                    maker_order_id=7, taker_order_id=8,
                    maker_acct=10, taker_acct=20, aggressor_side=Side.Buy, flags=0,
                ),
            )
            d4 = rt.scheduler.build_desk_detail(account_id=10)
            assert d4 is not None
            self.assertEqual(d4["fills"], fills_before)
            self.assertEqual(d4["closed_trades"], closed_before)

            # 6. System pool (_build_system_pool_detail) flat position MUST return avg_entry_price == 0.0
            hw = rt.scheduler.system_pools[99]
            hw._sim_avg_entry = 12_345.0
            await rt.scheduler.handle_exchange_event(
                MsgType.AccountStateEvent,
                AccountStateEvent(
                    seq_no=6, sim_ts_ns=1_250_000_000, account_id=99, is_eliminated=False, role_flags=0,
                    wallet_balance=25_000_000 * QUOTE_SCALE, position_qty=0, entry_notional=0,
                    unrealized_pnl=0, open_order_margin=0, liq_price=0, realized_fee_total=0,
                ),
            )
            d_hw = rt.scheduler.build_desk_detail(account_id=99)
            assert d_hw is not None
            self.assertEqual(d_hw["avg_entry_price"], 0.0)

        asyncio.run(_run())

    def test_live_historical_sandbox_lossless_isolation_and_replay_autopause(self) -> None:
        import os
        import subprocess
        import tempfile

        ex_bin = REPO_ROOT / "build" / "swanpit-exchange"
        bots_bin = REPO_ROOT / "build" / "swanpit-bots"
        self.assertTrue(ex_bin.is_file(), "Build swanpit-exchange first")
        self.assertTrue(bots_bin.is_file(), "Build swanpit-bots first")

        async def _run() -> None:
            with tempfile.TemporaryDirectory(prefix="sp_iso_e2e_") as tmp:
                uds = str(Path(tmp) / "live.sock")
                shm = f"/sp_iso_{os.getpid() % 10000}"
                ex_proc = subprocess.Popen(
                    [str(ex_bin), "--eco", "--profile", "theatre", "--uds", uds, "--shm", shm],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                bots_proc = subprocess.Popen(
                    [str(bots_bin), "--eco", "--uds", uds, "--shm", shm],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                rt = SwarmRuntime(
                    uds_path=uds,
                    shm_name=shm,
                    provider="demo",
                    clock_mode=ClockMode.RealtimeTheatre,
                    ws_host="127.0.0.1",
                    ws_port=0,
                    enable_ws=False,
                    ambient_noise_interval_s=0.0,
                    vault_path=str(Path(tmp) / "vault.json"),
                    isolate_historical_sandbox=True,
                )
                try:
                    await asyncio.sleep(0.35)
                    self.assertTrue(await rt.start(enable_ambient_noise=False))
                    # Let Live Theatre trade & produce K-line bars near $10,000
                    for _ in range(30):
                        if rt._kline_bars and rt._total_trades >= 3:
                            break
                        await asyncio.sleep(0.08)
                    self.assertGreater(len(rt._kline_bars), 0, "Live Theatre produced no K-line bars")
                    live_first_ts = rt._kline_bars[0][0]
                    live_bars_before = len(rt._kline_bars)
                    live_trades_before = rt._total_trades
                    self.assertGreater(rt._last_mark_usd, 7000.0)

                    # Seed a unique marker post on Live Market Square
                    rt.social_bus.publish(
                        rt.scheduler._sim_ts_ns, "Whale-Predator", 30, "LIVE_MARKER_POST", 0.4
                    )

                    # Enter Historical Arena LUNA aftermath (~$1) in isolated sandbox!
                    res = await rt.handle_god_command(
                        {
                            "cmd": "start_historical",
                            "scenario_id": "crisis_02_2022_luna",
                            "start_offset": "aftermath",
                            "speed": 1.5,
                            "anchor_weight": 0.85,
                            "blind_mode": False,
                        }
                    )
                    assert res is not None
                    self.assertEqual(res["type"], "historical_state")
                    self.assertTrue(res["data"]["live_preserved"])
                    self.assertTrue(rt._in_historical_sandbox)
                    sb = rt._hist_sandbox
                    assert sb is not None
                    sb_tmp_dir = sb.tmp_dir
                    sb_ex_proc = sb.ex_proc
                    sb_bots_proc = sb.bots_proc

                    await asyncio.sleep(0.40)
                    # Sandbox MUST snap to LUNA low price (<$500) & NOT contain Live Square post!
                    self.assertIsNotNone(rt.scheduler.latest_book)
                    assert rt.scheduler.latest_book is not None
                    self.assertLess(rt.scheduler.latest_book.mark_price / PRICE_SCALE, 500.0)
                    self.assertFalse(
                        any("LIVE_MARKER_POST" in p.social_post for p in rt.social_bus.all_posts)
                    )
                    # Backed-up Live Theatre MUST remain completely frozen!
                    assert rt._live_backup is not None
                    frozen_live_trades = rt._live_backup.total_trades
                    await asyncio.sleep(0.25)
                    self.assertEqual(rt._live_backup.total_trades, frozen_live_trades)

                    # Stop Historical Arena -> sandbox destroyed, Live Theatre restored 100% losslessly!
                    res_stop = await rt.handle_god_command(
                        {"cmd": "historical_control", "action": "stop"}
                    )
                    assert res_stop is not None
                    self.assertFalse(res_stop["data"]["active"])
                    self.assertFalse(rt._in_historical_sandbox)
                    self.assertIsNone(rt._hist_sandbox)
                    self.assertIsNotNone(sb_ex_proc.poll(), "Sandbox exchange process leaked!")
                    self.assertIsNotNone(sb_bots_proc.poll(), "Sandbox bots process leaked!")
                    self.assertFalse(os.path.exists(sb_tmp_dir), "Sandbox temp dir leaked!")

                    # Verify Live Theatre state is 100% intact (00:00 K-line, marker post, ~$10k price!)
                    self.assertEqual(rt._kline_bars[0][0], live_first_ts)
                    self.assertGreaterEqual(len(rt._kline_bars), live_bars_before)
                    self.assertGreaterEqual(rt._total_trades, live_trades_before)
                    self.assertTrue(
                        any("LIVE_MARKER_POST" in p.social_post for p in rt.social_bus.all_posts)
                    )
                    self.assertGreater(rt._last_mark_usd, 7000.0, "LUNA price contaminated Live Theatre!")
                    self.assertFalse(rt.scheduler.is_paused)

                    # Verify Replay Auto-Pause & Auto-Resume!
                    ack_p = await rt.handle_god_command({"cmd": "enter_replay_pause"})
                    assert ack_p is not None
                    self.assertTrue(ack_p["is_paused"])
                    self.assertTrue(ack_p["paused_for_replay"])
                    await asyncio.sleep(0.20)
                    t_frozen = rt._total_trades
                    await asyncio.sleep(0.25)
                    self.assertEqual(rt._total_trades, t_frozen, "Live trades kept running during Replay pause")

                    ack_r = await rt.handle_god_command({"cmd": "exit_replay_resume"})
                    assert ack_r is not None
                    self.assertTrue(ack_r["resumed"])
                    self.assertFalse(ack_r["is_paused"])
                finally:
                    await rt.stop()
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

    def test_multi_bot_equity_race_snapshot_and_canvas_render(self) -> None:
        import shutil
        import subprocess

        rt = SwarmRuntime(provider="demo", enable_ws=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]

        async def _run() -> dict:
            # Record equity samples for Whale-Predator (#30, profitable) and Degen-15x (#34, liquidated)
            await rt.scheduler.handle_exchange_event(
                MsgType.AccountStateEvent,
                AccountStateEvent(
                    seq_no=1, sim_ts_ns=1_000_000_000, account_id=30, is_eliminated=False, role_flags=0,
                    wallet_balance=4_000_000 * QUOTE_SCALE, position_qty=10 * QTY_SCALE,
                    entry_notional=100_000 * QUOTE_SCALE, unrealized_pnl=0,
                    open_order_margin=0, liq_price=0, realized_fee_total=0,
                ),
            )
            await rt.scheduler.handle_exchange_event(
                MsgType.AccountStateEvent,
                AccountStateEvent(
                    seq_no=2, sim_ts_ns=3_000_000_000, account_id=30, is_eliminated=False, role_flags=0,
                    wallet_balance=4_000_000 * QUOTE_SCALE, position_qty=10 * QTY_SCALE,
                    entry_notional=100_000 * QUOTE_SCALE, unrealized_pnl=240_000 * QUOTE_SCALE,
                    open_order_margin=0, liq_price=0, realized_fee_total=0,
                ),
            )
            await rt.scheduler.handle_exchange_event(
                MsgType.AccountStateEvent,
                AccountStateEvent(
                    seq_no=3, sim_ts_ns=2_500_000_000, account_id=34, is_eliminated=True, role_flags=0,
                    wallet_balance=0, position_qty=0, entry_notional=0, unrealized_pnl=0,
                    open_order_margin=0, liq_price=0, realized_fee_total=0,
                ),
            )
            await rt.scheduler.handle_exchange_event(
                MsgType.AccountStateEvent,
                AccountStateEvent(
                    seq_no=4, sim_ts_ns=2_800_000_000, account_id=99, is_eliminated=True, role_flags=0,
                    wallet_balance=0, position_qty=0, entry_notional=0, unrealized_pnl=0,
                    open_order_margin=0, liq_price=0, realized_fee_total=0,
                ),
            )
            resp = await rt.handle_god_command({"cmd": "get_state"})
            assert resp is not None
            return resp["data"]

        init_data = asyncio.run(_run())
        curves = init_data.get("equity_curves") or {}
        self.assertIn("30", curves)
        self.assertIn("34", curves)
        self.assertIn("99", curves)
        self.assertGreaterEqual(len(curves["30"]["points"]), 2)
        self.assertEqual(curves["34"]["eliminated_ts_ns"], 2_500_000_000)
        self.assertEqual(curves["99"]["eliminated_ts_ns"], 2_800_000_000)

        # Verify DOM markup + headless Node.js EquityRaceChart multi-series rendering + collision-free hitboxes
        html = (REPO_ROOT / "studio" / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-depth="race"', html)
        self.assertIn('id="raceCanvas"', html)
        self.assertIn('id="raceModal"', html)
        self.assertIn('id="raceModalCanvas"', html)

        node_bin = shutil.which("node") or "/opt/homebrew/bin/node"
        charts_url = "file://" + str(REPO_ROOT / "studio" / "js" / "charts.js")
        node_script = f"""
globalThis.localStorage = {{ getItem: () => "zh", setItem: () => {{}} }};
globalThis.window = {{ devicePixelRatio: 1, addEventListener: () => {{}} }};
globalThis.document = {{ documentElement: {{ lang: "zh" }}, title: "", querySelectorAll: () => [] }};
const {{ EquityRaceChart, getRaceColor }} = await import({json.dumps(charts_url)});
const ops = [];
const mockCtx = {{
  setTransform() {{}}, scale() {{}}, save() {{}}, restore() {{}}, clearRect() {{}},
  fillRect() {{ ops.push('fillRect'); }}, strokeRect() {{ ops.push('strokeRect'); }},
  beginPath() {{}}, moveTo() {{}}, lineTo() {{}}, closePath() {{}},
  stroke() {{ ops.push('stroke'); }}, fill() {{ ops.push('fill'); }},
  arc() {{ ops.push('arc'); }}, setLineDash() {{}},
  fillText(txt) {{ ops.push('text:' + txt); }},
  measureText(txt) {{ return {{ width: String(txt).length * 6 }}; }},
}};
const mockCanvas = {{
  width: 720, height: 220, style: {{}},
  getContext() {{ return mockCtx; }},
  getBoundingClientRect() {{ return {{ left: 0, top: 0, width: 720, height: 220 }}; }},
  addEventListener() {{}},
}};
const sharedHidden = new Set();
const race = new EquityRaceChart(mockCanvas, {{ compact: true, hiddenAccounts: sharedHidden }});
const raceModal = new EquityRaceChart(mockCanvas, {{ compact: false, hiddenAccounts: sharedHidden }});
race.setSeries([
  {{ accountId: 30, label: "Whale-Predator", shortTag: "", color: getRaceColor(30), initial: 4000000, points: [[0, 4000000, 0], [1e9, 4000000, 0], [5e9, 4240000, 10]], latestPnlPct: null, eliminated: false, eliminatedTsNs: 0, isCustom: false }},
  {{ accountId: 40, label: "DeepSeek-1", shortTag: "DS", color: getRaceColor(40, true), initial: NaN, points: [[1e9, 500000, 0], [5e9, 499900, 0]], latestPnlPct: -0.02, eliminated: false, eliminatedTsNs: 0, isCustom: true }},
  {{ accountId: 34, label: "Degen-15x", shortTag: "", color: getRaceColor(34), initial: 150000, points: [[1e9, 150000, 0], [3e9, 0, 0]], latestPnlPct: -100.0, eliminated: true, eliminatedTsNs: 3e9, isCustom: false }},
], 1e9, 5e9);
race.hoverX = 300;
race.render(true);
if (race._labelHitboxes.length !== 3) throw new Error('Expected 3 label hitboxes, got ' + race._labelHitboxes.length);
if (!ops.some(o => o.includes('LIQ'))) throw new Error('Missing LIQ tag in race chart');
if (ops.some(o => o.includes('-0.0%'))) throw new Error('Found ugly -0.0% label');
if (!ops.some(o => o.includes('+6.0%'))) throw new Error('latestPnlPct:null should fall back to +6.0% curve tail');
// Verify shared hiddenAccounts syncs across inline & modal charts, and reset(true) clears it!
raceModal.toggleAccount(34);
race.render(true);
if (race._labelHitboxes.length !== 2) throw new Error('Shared hiddenAccounts toggle failed');
race.reset(true);
if (sharedHidden.size !== 0) throw new Error('reset(true) did not clear shared hiddenAccounts');
console.log('EQUITY_RACE_OK', ops.length);
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", node_script],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("EQUITY_RACE_OK", proc.stdout)

    def test_review_hardening_sandbox_rollback_reset_order_and_replay_epoch(self) -> None:
        from unittest.mock import AsyncMock, patch

        # 1. Verify P0 #3 fix (no undefined `arch` variable) & crisis_05 wire[3] bar alignment
        app_js = (REPO_ROOT / "studio" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn("lesson || arch}", app_js)
        self.assertIn("lesson || archFull}", app_js)
        c5 = json.loads((REPO_ROOT / "scenarios" / "crisis_05_2025_1011.json").read_text(encoding="utf-8"))
        self.assertEqual(c5["wires"][3]["bar_idx"], 755)
        self.assertEqual(c5["wires"][3]["rel_min"], 3775.0)

        # 2. Verify P1 #4 (historical_reset emitted BEFORE opening-bar wire/fact) & P1 #5 (replay_epoch + non-sandbox pause)
        rt = SwarmRuntime(provider="demo", enable_ws=False, isolate_historical_sandbox=False)
        fake = _FakeClient()
        rt.client = fake  # type: ignore[assignment]
        rt.scheduler.client = fake  # type: ignore[assignment]
        rt.historical.client = fake  # type: ignore[assignment]
        events_order: list[str] = []

        orig_broadcast = rt._broadcast_ui

        async def _capture_ui(ev_type: str, data: dict) -> None:
            events_order.append(ev_type)
            await orig_broadcast(ev_type, data)

        rt._broadcast_ui = _capture_ui  # type: ignore[method-assign]

        orig_fact = rt._broadcast_historical_wire_fact

        async def _capture_fact(fact: dict) -> None:
            events_order.append("historical_wire_fact")
            await orig_fact(fact)

        rt.historical._on_wire_fact = _capture_fact  # type: ignore[assignment]

        async def _run() -> None:
            res = await rt.handle_god_command(
                {
                    "cmd": "start_historical",
                    "scenario_id": "crisis_05_2025_1011",
                    "start_offset": "826",
                    "speed": 12.0,
                    "auto_slowmo": False,
                }
            )
            assert res is not None and res["type"] == "historical_state"
            for _ in range(25):
                if "historical_wire_fact" in events_order:
                    break
                await asyncio.sleep(0.02)
            self.assertIn("historical_reset", events_order)
            self.assertIn("historical_wire_fact", events_order)
            self.assertLess(
                events_order.index("historical_reset"),
                events_order.index("historical_wire_fact"),
                f"historical_reset fired AFTER opening bar fact! order={events_order}",
            )

            # Non-sandbox enter_replay_pause while historical is active MUST stop historical AND pause Live!
            ack_p = await rt.handle_god_command({"cmd": "enter_replay_pause", "replay_epoch": 1})
            assert ack_p is not None
            self.assertTrue(ack_p["is_paused"])
            self.assertTrue(ack_p["paused_for_replay"])
            self.assertFalse(rt.historical.active)

            # Exit replay resume with epoch=2 -> resumes Live!
            ack_r = await rt.handle_god_command({"cmd": "exit_replay_resume", "replay_epoch": 2})
            assert ack_r is not None
            self.assertTrue(ack_r["resumed"])
            self.assertFalse(ack_r["is_paused"])

            # Stale late enter_replay_pause from old socket (epoch=1 < 2) MUST be ignored!
            ack_stale = await rt.handle_god_command({"cmd": "enter_replay_pause", "replay_epoch": 1})
            assert ack_stale is not None
            self.assertTrue(ack_stale.get("stale"))
            self.assertFalse(rt.scheduler.is_paused)

            # 3. Verify P0 #1 rollback: if historical.start() fails after sandbox creation, rollback runs!
            teardown_called = False

            async def _fake_ensure() -> bool:
                rt._hist_sandbox = object()  # type: ignore[assignment]
                rt._in_historical_sandbox = True
                return True

            async def _fake_teardown(**_kw) -> tuple[bool, bool]:
                nonlocal teardown_called
                teardown_called = True
                rt._hist_sandbox = None
                rt._in_historical_sandbox = False
                return True, False

            with (
                patch.object(rt, "_ensure_historical_sandbox_locked", side_effect=_fake_ensure),
                patch.object(rt, "_teardown_historical_sandbox_locked", side_effect=_fake_teardown),
                patch.object(rt.historical, "start", new=AsyncMock(side_effect=OSError("sandbox pipe broke"))),
            ):
                err_res = await rt.handle_god_command(
                    {"cmd": "start_historical", "scenario_id": "crisis_05_2025_1011"}
                )
            assert err_res is not None
            self.assertEqual(err_res["type"], "cmd_error")
            self.assertTrue(teardown_called, "Failed historical.start() did not roll back newly created sandbox!")
            self.assertFalse(rt._in_historical_sandbox)
            self.assertIsNone(rt._hist_sandbox)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
