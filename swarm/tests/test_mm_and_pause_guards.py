"""Regression tests for Market Maker Pro upgrades & Pause State UX/backend guards."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import unittest

from swarm.broker import AgentBrokerGateway
from swarm.client.wire import ClockCommand, ClockMode, MMRegimeMode, RATE_SCALE, SetGuardrailReq
from swarm.isolation import EpistemicAuditor
from swarm.llm_router import DemoCognitiveEngine
from swarm.personas.catalog import get_default_personas, get_persona_by_id
from swarm.runtime import SwarmRuntime
from swarm.validator import validate_decision

REPO_ROOT = Path(__file__).resolve().parents[2]


class _FakeClient:
    def __init__(self) -> None:
        self.is_connected = True
        self.guardrails: list[SetGuardrailReq] = []
        self.orders: list[dict] = []
        self.shocks: list[tuple[int, str]] = []
        self.clock_cmds: list[tuple[ClockCommand, ClockMode]] = []

    async def set_guardrail(self, req: SetGuardrailReq) -> None:
        self.guardrails.append(req)

    async def submit_order(self, **kwargs) -> int:
        self.orders.append(kwargs)
        return len(self.orders)

    async def inject_shock(self, shock_id: int, headline: str) -> None:
        self.shocks.append((shock_id, headline))

    async def clock_control(self, cmd: ClockCommand, mode: ClockMode, **kwargs) -> None:
        self.clock_cmds.append((cmd, mode))

    async def register_account(self, *args, **kwargs) -> None:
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

        # 1. Calm normal regime uses calibrated 4.8 bps spread & gamma 0.25 (not old 2.2 bps / 0.15!)
        calm_prompt = (
            "TRIGGER: PERIODIC\n"
            "BOOK: mark=$10,000.00 spread=5.00bps OFI=+0.05 depth_evap=0.0%\n"
            "ACCOUNT: pos=+10.00 recent_liquidations=0\n"
            "WIRE_FEED:\n(none)\nTRADING_FLOOR_CHAT:\n(none)\n"
        )
        d_calm = validate_decision(engine.infer(mm, calm_prompt), mm)
        self.assertEqual(d_calm.action.action_type, "mm_control")
        assert d_calm.action.mm_params is not None
        self.assertEqual(d_calm.action.mm_params.regime_mode, MMRegimeMode.Normal)
        self.assertGreaterEqual(d_calm.action.mm_params.base_spread_bps_x100, 450)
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


if __name__ == "__main__":
    unittest.main()
