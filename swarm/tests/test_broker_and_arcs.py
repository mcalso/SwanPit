"""End-to-end verification of Per-Account Broker API Gateway isolation and concurrent event arcs."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarm.bot_config import load_bots_config_file, parse_bots_payload
from swarm.client.wire import ClockMode
from swarm.llm_router import DemoCognitiveEngine
from swarm.runtime import SwarmRuntime
from swarm.vault import AIStudioVault

EXCHANGE_BIN = os.path.join(REPO_ROOT, "build", "swanpit-exchange")
BOTS_BIN = os.path.join(REPO_ROOT, "build", "swanpit-bots")


def _http_json(
    url: str,
    method: str = "GET",
    body: dict | None = None,
    api_key: str | None = None,
    session_token: str | None = None,
) -> tuple[int, dict]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if api_key is not None:
        headers["Authorization"] = f"Bearer {api_key}"
    if session_token is not None:
        headers["X-SwanPit-Token"] = session_token
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with opener.open(req, timeout=4.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8")
        err.close()
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"raw": raw}
        return err.code, payload


class TestBrokerAndConcurrentArcs(unittest.TestCase):
    def test_01_broker_isolation_external_arena_and_concurrent_arcs(self) -> None:
        self.assertTrue(os.path.isfile(EXCHANGE_BIN), "Build swanpit-exchange first")
        self.assertTrue(os.path.isfile(BOTS_BIN), "Build swanpit-bots first")

        async def _run() -> None:
            with tempfile.TemporaryDirectory(prefix="sp_broker_") as tmp:
                uds = os.path.join(tmp, "ex.sock")
                shm = f"/sp_broker_{os.getpid()}"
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
                    enable_ws=True,
                    ambient_noise_interval_s=0.0,
                    vault_path=os.path.join(tmp, "ai_studio_vault.json"),
                )
                try:
                    await asyncio.sleep(0.35)
                    ok = await runtime.start(enable_ambient_noise=False)
                    self.assertTrue(ok, "SwarmRuntime failed to connect to exchange")
                    await asyncio.sleep(0.4)

                    base = f"http://127.0.0.1:{runtime.ws_server.bound_port}"
                    broker = runtime.scheduler.broker

                    # 1. Health reports broker stats WITHOUT leaking any API keys
                    st, health = await asyncio.to_thread(_http_json, f"{base}/api/health")
                    self.assertEqual(st, 200)
                    self.assertTrue(health["broker_enabled"])
                    self.assertEqual(health["broker"]["active_tokens"], 6)
                    self.assertNotIn("sk-sp-", json.dumps(health))

                    # 2. Unauthenticated request -> 401 Unauthorized
                    st, _ = await asyncio.to_thread(_http_json, f"{base}/v1/me")
                    self.assertEqual(st, 401)
                    st, _ = await asyncio.to_thread(_http_json, f"{base}/v1/me", api_key="sk-fake-key")
                    self.assertEqual(st, 401)

                    mm_key = broker.get_key_for_agent("MM-Chief")
                    whale_key = broker.get_key_for_agent("Whale-Predator")
                    degen_key = broker.get_key_for_agent("Degen-15x")
                    self.assertIsNotNone(mm_key)
                    self.assertIsNotNone(whale_key)
                    self.assertIsNotNone(degen_key)

                    # 3. Tier 3 physical wire block: Degen-15x calling /v1/wire -> 403 Forbidden!
                    st, err = await asyncio.to_thread(_http_json, f"{base}/v1/wire", api_key=degen_key)
                    self.assertEqual(st, 403, f"Expected 403 for Tier 3 /v1/wire, got {st}: {err}")

                    # 4. Hard RBAC: Whale-Predator calling /v1/mm/params -> 403 Forbidden!
                    st, err = await asyncio.to_thread(
                        _http_json,
                        f"{base}/v1/mm/params",
                        method="POST",
                        body={"regime_mode": "PULL_ALL_BIDS"},
                        api_key=whale_key,
                    )
                    self.assertEqual(st, 403, f"Expected 403 for non-MM /v1/mm/params, got {st}: {err}")

                    # MM-Chief calling /v1/mm/params -> 200 OK!
                    st, mm_res = await asyncio.to_thread(
                        _http_json,
                        f"{base}/v1/mm/params",
                        method="POST",
                        body={"regime_mode": "DEFENSIVE_WIDEN", "spread_mult": 1.6},
                        api_key=mm_key,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(mm_res["account_id"], 10)

                    # 5. Anti-spoof: Whale-Predator passing account_id=10 STILL executes as acct 30!
                    st, me = await asyncio.to_thread(_http_json, f"{base}/v1/me", api_key=whale_key)
                    self.assertEqual(st, 200)
                    self.assertEqual(me["account_id"], 30)

                    st, ord_res = await asyncio.to_thread(
                        _http_json,
                        f"{base}/v1/orders",
                        method="POST",
                        body={"account_id": 10, "side": "buy", "order_type": "market", "qty": 2.0},
                        api_key=whale_key,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(ord_res["account_id"], 30)
                    self.assertTrue(ord_res["accepted"])

                    # 6. Public market strips maker_acct / taker_acct and never exposes private thoughts
                    st, mkt = await asyncio.to_thread(_http_json, f"{base}/v1/market", api_key=degen_key)
                    self.assertEqual(st, 200)
                    self.assertTrue(mkt["ready"])
                    mkt_dump = json.dumps(mkt)
                    self.assertNotIn("maker_acct", mkt_dump)
                    self.assertNotIn("taker_acct", mkt_dump)
                    self.assertNotIn("private_thought", mkt_dump)

                    # 7. External Arena agent enrollment & isolated live trading
                    st, reg = await asyncio.to_thread(
                        _http_json,
                        f"{base}/v1/arena/register",
                        method="POST",
                        body={"agent_id": "External-Alpha", "tier": 3, "initial_balance_usd": 300_000, "max_leverage": 4},
                    )
                    self.assertEqual(st, 200)
                    ext_key = reg["api_key"]
                    self.assertGreaterEqual(reg["account_id"], 200)
                    self.assertFalse(reg["wire_access"])
                    self.assertFalse(reg["can_control_mm"])

                    # External T3 agent blocked from /v1/wire & /v1/mm/params, allowed /v1/snapshot & /v1/orders
                    st, _ = await asyncio.to_thread(_http_json, f"{base}/v1/wire", api_key=ext_key)
                    self.assertEqual(st, 403)
                    st, _ = await asyncio.to_thread(
                        _http_json, f"{base}/v1/mm/params", method="POST", body={"regime_mode": "PULL_ALL"}, api_key=ext_key
                    )
                    self.assertEqual(st, 403)
                    st, snap = await asyncio.to_thread(_http_json, f"{base}/v1/snapshot", api_key=ext_key)
                    self.assertEqual(st, 200)
                    self.assertEqual(snap["me"]["agent_id"], "External-Alpha")
                    self.assertEqual(snap["wires"], [])
                    st, ext_ord = await asyncio.to_thread(
                        _http_json,
                        f"{base}/v1/orders",
                        method="POST",
                        body={"side": "sell", "order_type": "market", "qty": 1.5},
                        api_key=ext_key,
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(ext_ord["account_id"], reg["account_id"])

                    # 8. Concurrent Multi-Stage Black Swan Event Arcs (NO overwrite!)
                    ack1 = await runtime.handle_god_command(
                        {"cmd": "start_event_arc", "arc_id": "custodian_halt", "auto_advance": False}
                    )
                    ack2 = await runtime.handle_god_command(
                        {"cmd": "start_event_arc", "arc_id": "bridge_exploit", "auto_advance": False}
                    )
                    self.assertEqual(ack1["active_arc_count"], 1)
                    self.assertEqual(ack2["active_arc_count"], 2)
                    self.assertIn("custodian_halt", runtime._active_arcs)
                    self.assertIn("bridge_exploit", runtime._active_arcs)

                    # Advancing custodian_halt must NOT disturb bridge_exploit!
                    await runtime.handle_god_command({"cmd": "advance_event_arc", "arc_id": "custodian_halt"})
                    self.assertEqual(runtime._active_arcs["custodian_halt"]["current_idx"], 1)
                    self.assertEqual(runtime._active_arcs["bridge_exploit"]["current_idx"], 0)

                    # Compound crisis scoring: resolving one while another is ONGOING tempers euphoria!
                    compound_wire = (
                        "ONGOING: BREAKING: Critical cross-chain bridge exploit drains $420M from liquidity pools\n"
                        "RESOLVED: Major prime custodian officially RESUMES all withdrawals with full 100% liquidity"
                    )
                    solo_resolved = (
                        "RESOLVED: Major prime custodian officially RESUMES all withdrawals with full 100% liquidity"
                    )
                    self.assertLess(
                        DemoCognitiveEngine._score_text(compound_wire),
                        DemoCognitiveEngine._score_text(solo_resolved) * 0.5,
                    )

                    # Canceling custodian_halt leaves bridge_exploit intact!
                    await runtime.handle_god_command({"cmd": "cancel_event_arc", "arc_id": "custodian_halt"})
                    self.assertNotIn("custodian_halt", runtime._active_arcs)
                    self.assertIn("bridge_exploit", runtime._active_arcs)

                    # 9. Online Add Live AI Trader via God Console WS command (with defaults & secret key isolation)
                    secret_llm_key = "sk-super-secret-llm-key-never-leak"
                    add_ack = await runtime.handle_god_command(
                        {
                            "cmd": "add_ai_trader",
                            "agent_id": "Custom-Swing-1",
                            "initial_balance_usd": 600_000,
                            "max_leverage": 6,
                            "tier": 3,
                            "strategy_style": "momentum",
                            "model_provider": "demo",
                            "api_key": secret_llm_key,
                            "allow_square_posts": True,
                        }
                    )
                    self.assertTrue(add_ack["ok"])
                    self.assertEqual(add_ack["desk"]["agent_id"], "Custom-Swing-1")
                    self.assertEqual(add_ack["desk"]["account_id"], 40)
                    self.assertTrue(add_ack["broker_api_key"].startswith("sk-sp-"))
                    self.assertNotIn(secret_llm_key, json.dumps(add_ack))

                    # Duplicate name cleanly rejected
                    dup_ack = await runtime.handle_god_command(
                        {"cmd": "add_ai_trader", "agent_id": "Custom-Swing-1"}
                    )
                    self.assertFalse(dup_ack["ok"])

                    # Wait briefly for onboarding DESK_JOINED wakeup & live order execution
                    await asyncio.sleep(0.45)
                    self.assertGreaterEqual(runtime.scheduler.agents["Custom-Swing-1"].wakeup_count, 1)
                    # New T3 custom desk is strictly wire-blocked via its Broker API key!
                    st, _ = await asyncio.to_thread(
                        _http_json, f"{base}/v1/wire", api_key=add_ack["broker_api_key"]
                    )
                    self.assertEqual(st, 403)
                    # init_state includes the custom desk, live K-line history bars, and NEVER leaks its LLM API key
                    init_st = await runtime.handle_god_command({"cmd": "get_state"})
                    init_dump = json.dumps(init_st)
                    self.assertIn("Custom-Swing-1", init_dump)
                    self.assertNotIn(secret_llm_key, init_dump)
                    self.assertGreater(len(init_st["data"]["kline_bars"]), 0)
                    self.assertGreater(init_st["data"]["total_trades"], 0)
                    self.assertIsNotNone(init_st["data"]["latest_book"])

                    # 10. Per-bot independent budget isolation (default ¥20 / ~$2.78 per bot)
                    ct = runtime.router.cost
                    self.assertAlmostEqual(ct.max_budget_usd, 2.78, places=2)
                    ct.cost_by_agent_usd["Bot-A"] = 2.80
                    ct.cost_by_agent_usd["Bot-B"] = 0.01
                    self.assertTrue(ct.is_agent_budget_exhausted("Bot-A", 2.78))
                    self.assertFalse(ct.is_agent_budget_exhausted("Bot-B", 2.78))

                    # 11. Batch bots config loader (example JSON + env expansion + enabled=False skip + live WS batch)
                    example_path = os.path.join(REPO_ROOT, "config", "bots.example.json")
                    loaded = load_bots_config_file(example_path)
                    self.assertEqual(len(loaded), 4)

                    os.environ["SWANPIT_TEST_SHARED_KEY"] = "sk-env-shared-test-key"
                    try:
                        parsed = parse_bots_payload(
                            {
                                "defaults": {"model_provider": "demo", "api_key": "${SWANPIT_TEST_SHARED_KEY}", "budget_rmb": 20},
                                "bots": [
                                    {"agent_id": "Batch-Bot-1", "tier": 2, "strategy_style": "balanced"},
                                    {"agent_id": "Batch-Disabled", "enabled": False},
                                    {"agent_id": "Batch-Bot-2", "tier": 3, "strategy_style": "contrarian"},
                                ],
                            }
                        )
                    finally:
                        os.environ.pop("SWANPIT_TEST_SHARED_KEY", None)
                    self.assertEqual([b["agent_id"] for b in parsed], ["Batch-Bot-1", "Batch-Bot-2"])
                    self.assertEqual(parsed[0]["api_key"], "sk-env-shared-test-key")

                    batch_ack = await runtime.handle_god_command(
                        {
                            "cmd": "add_ai_traders_batch",
                            "config": {
                                "defaults": {"model_provider": "demo", "budget_rmb": 20},
                                "bots": [
                                    {"agent_id": "Squad-Alpha", "tier": 2, "strategy_style": "momentum"},
                                    {"agent_id": "Squad-Beta", "tier": 1, "strategy_style": "contrarian"},
                                ],
                            },
                            "shared_api_key": "sk-batch-secret-never-leak",
                        }
                    )
                    self.assertTrue(batch_ack["ok"])
                    self.assertEqual(len(batch_ack["added"]), 2)
                    self.assertIn("Squad-Alpha", runtime.scheduler.agents)
                    self.assertIn("Squad-Beta", runtime.scheduler.agents)
                    self.assertNotIn("sk-batch-secret-never-leak", json.dumps(batch_ack))

                    # 12. Visual 2-Level AI Studio Vault REST API (/api/ai-studio) + launch_ai_group
                    st, vault_init = await asyncio.to_thread(_http_json, f"{base}/api/ai-studio")
                    self.assertEqual(st, 200)
                    self.assertFalse(vault_init["saved_on_disk"])
                    self.assertEqual(vault_init["keys"][0]["id"], "builtin-demo")

                    secret_vault_key = "sk-vault-super-secret-9988"
                    st, save_res = await asyncio.to_thread(
                        _http_json,
                        f"{base}/api/ai-studio",
                        method="POST",
                        session_token=runtime.ws_server.auth_token,
                        body={
                            "persist": True,
                            "save_keys": True,
                            "keys": [
                                {"id": "builtin-demo", "builtin": True},
                                {
                                    "id": "key-my-ds",
                                    "label": "My DeepSeek",
                                    "provider": "deepseek",
                                    "model": "deepseek-chat",
                                    "api_key": secret_vault_key,
                                },
                                {
                                    "id": "key-empty-oa",
                                    "label": "Empty OpenAI",
                                    "provider": "openai",
                                    "model": "gpt-4o-mini",
                                    "api_key": "",
                                },
                            ],
                            "groups": [
                                {
                                    "id": "grp-live-test",
                                    "name": "Live Squad",
                                    "bots": [
                                        {
                                            "id": "b1",
                                            "agent_id": "Vault-Bot-1",
                                            "key_id": "builtin-demo",
                                            "strategy_style": "balanced",
                                            "tier": 2,
                                            "initial_balance_usd": 500_000,
                                            "max_leverage": 5,
                                            "budget_rmb": 20,
                                            "enabled": True,
                                        },
                                        {
                                            "id": "b2",
                                            "agent_id": "Vault-Bot-Disabled",
                                            "key_id": "builtin-demo",
                                            "enabled": False,
                                        },
                                        {
                                            "id": "b3",
                                            "agent_id": "Vault-Bot-MissingKey",
                                            "key_id": "key-empty-oa",
                                            "enabled": True,
                                        },
                                    ],
                                }
                            ],
                        },
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(save_res["ok"])
                    # Raw secret MUST NEVER appear in HTTP response!
                    self.assertNotIn(secret_vault_key, json.dumps(save_res))
                    ds_pub = [k for k in save_res["state"]["keys"] if k["id"] == "key-my-ds"][0]
                    self.assertTrue(ds_pub["has_key"])
                    self.assertTrue(ds_pub["persisted_on_disk"])
                    self.assertTrue(ds_pub["key_masked"].endswith("9988"))

                    # One-click launch_ai_group resolves vault group & key_id server-side
                    grp_ack = await runtime.handle_god_command(
                        {"cmd": "launch_ai_group", "group_id": "grp-live-test"}
                    )
                    self.assertTrue(grp_ack["ok"])
                    self.assertEqual(len(grp_ack["added"]), 1)
                    self.assertEqual(grp_ack["added"][0]["desk"]["agent_id"], "Vault-Bot-1")
                    self.assertIn("Vault-Bot-1", runtime.scheduler.agents)
                    self.assertNotIn("Vault-Bot-Disabled", runtime.scheduler.agents)
                    self.assertEqual(len(grp_ack["errors"]), 1)
                    self.assertIn("Vault-Bot-MissingKey", grp_ack["errors"][0])
                    self.assertNotIn(secret_vault_key, json.dumps(grp_ack))
                finally:
                    await runtime.stop()
                    for p in (bots_proc, ex_proc):
                        p.terminate()
                        try:
                            p.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            p.kill()

        asyncio.run(_run())

    def test_02_vault_persistence_save_keys_toggle_and_gitignore(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sp_vault_") as tmp:
            vpath = os.path.join(tmp, "local", "ai_studio_vault.json")
            secret_a = "sk-deepseek-secret-alpha-1234"
            v1 = AIStudioVault(vault_path=vpath)
            self.assertFalse(v1.saved_on_disk)

            # 1. Save with save_keys=False -> strips key on disk, retains key in RAM for current session
            v1.update_state(
                {
                    "keys": [
                        {"id": "builtin-demo", "builtin": True},
                        {"id": "k-ds", "label": "DS Main", "provider": "deepseek", "model": "deepseek-chat", "api_key": secret_a},
                    ],
                    "groups": [
                        {
                            "id": "g1",
                            "name": "Alpha Team",
                            "bots": [{"id": "b1", "agent_id": "DS-Hunter", "key_id": "k-ds", "strategy_style": "predator"}],
                        }
                    ],
                },
                persist=True,
                save_keys=False,
            )
            self.assertEqual(os.stat(vpath).st_mode & 0o777, 0o600)
            with open(vpath, "r", encoding="utf-8") as fh:
                raw_disk = fh.read()
            self.assertNotIn(secret_a, raw_disk)
            # Still usable in RAM during same session
            self.assertEqual(v1.resolve_key("k-ds")["api_key"], secret_a)

            # Simulated restart -> key is empty on disk, group & key metadata preserved
            v_restarted_nokey = AIStudioVault(vault_path=vpath)
            self.assertTrue(v_restarted_nokey.saved_on_disk)
            self.assertEqual(v_restarted_nokey.resolve_key("k-ds")["api_key"], "")
            self.assertEqual(v_restarted_nokey.get_group("g1")["bots"][0]["agent_id"], "DS-Hunter")

            # 2. Save with save_keys=True -> persists raw key with chmod 0600, survives restart
            v1.update_state(
                {
                    "keys": [
                        {"id": "builtin-demo", "builtin": True},
                        {"id": "k-ds", "label": "DS Main", "provider": "deepseek", "model": "deepseek-chat"},
                    ],
                },
                persist=True,
                save_keys=True,
            )
            v_restarted_withkey = AIStudioVault(vault_path=vpath)
            self.assertTrue(v_restarted_withkey.save_keys)
            self.assertEqual(v_restarted_withkey.resolve_key("k-ds")["api_key"], secret_a)
            pub_dump = json.dumps(v_restarted_withkey.public_state())
            self.assertNotIn(secret_a, pub_dump)
            self.assertIn("1234", pub_dump)

        # 3. Verify git strictly ignores config/local/ai_studio_vault.json
        chk = subprocess.run(
            ["git", "check-ignore", "config/local/ai_studio_vault.json"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        self.assertEqual(chk.returncode, 0, "config/local/ai_studio_vault.json MUST be git-ignored!")

    def test_03_demo_engine_ignores_own_past_posts_no_self_panic_loop(self) -> None:
        from swarm.personas.catalog import build_agent_user_prompt, get_persona_by_id

        engine = DemoCognitiveEngine()
        degen = get_persona_by_id("Degen-15x")
        kol = get_persona_by_id("Panic-KOL")
        assert degen is not None and kol is not None

        # Own stale panic post in TRADING_FLOOR_CHAT must NOT scare Degen-15x into selling again!
        prompt_own = build_agent_user_prompt(
            persona=degen,
            trigger_reason="PRICE_MOVE_PCT:0.90%",
            book=None,
            account_state=None,
            visible_wires=[],
            public_square_posts=[
                {"author": "Degen-15x", "social_post": "完了，买盘全空了！止损砸盘先保命！暴雷崩盘！"}
            ],
        )
        dec_own = json.loads(engine.infer(degen, prompt_own))
        self.assertEqual(dec_own["action"]["type"], "hold")

        # Peer panic post (from Panic-KOL) SHOULD still trigger authentic contagion!
        prompt_peer = build_agent_user_prompt(
            persona=degen,
            trigger_reason="SOCIAL_SPIKE:Panic-KOL",
            book=None,
            account_state=None,
            visible_wires=[],
            public_square_posts=[
                {"author": "Panic-KOL", "social_post": "紧急预警！！突发暴雷风险，强平连环雷要炸了！"}
            ],
        )
        dec_peer = json.loads(engine.infer(degen, prompt_peer))
        self.assertEqual(dec_peer["action"]["type"], "market")
        self.assertEqual(dec_peer["action"]["side"], "sell")

    def test_04_historical_arena_scheme_b_and_reveal(self) -> None:
        from swarm.historical import list_scenarios, load_scenario_bundle
        from swarm.isolation import EpistemicAuditor

        scenarios = list_scenarios()
        ids = [s["id"] for s in scenarios]
        for expected in (
            "crisis_01_2020_312",
            "crisis_02_2022_luna",
            "crisis_03_2022_ftx",
            "crisis_04_2023_usdc",
            "crisis_05_2025_1011",
        ):
            self.assertIn(expected, ids)
            bundle = load_scenario_bundle(expected)
            self.assertIsNotNone(bundle)
            assert bundle is not None
            self.assertGreaterEqual(len(bundle["bars"]), 1800)
            self.assertAlmostEqual(bundle["bars"][0][1], 10_000.0, delta=5.0)
            for w in bundle["wires"]:
                EpistemicAuditor.assert_clean(w["headline"], context_label=expected)

        async def _run() -> None:
            with tempfile.TemporaryDirectory(prefix="sp_hist_") as tmp:
                uds = os.path.join(tmp, "ex.sock")
                shm = f"/sp_hist_{os.getpid()}"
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
                    enable_ws=True,
                    ambient_noise_interval_s=0.0,
                    vault_path=os.path.join(tmp, "vault.json"),
                )
                try:
                    await asyncio.sleep(0.35)
                    ok = await runtime.start(enable_ambient_noise=False)
                    self.assertTrue(ok)
                    base = f"http://127.0.0.1:{runtime.ws_server.bound_port}"

                    st, sc_resp = await asyncio.to_thread(_http_json, f"{base}/api/scenarios")
                    self.assertEqual(st, 200)
                    self.assertEqual(len(sc_resp["scenarios"]), 5)

                    # Start 2025-10-11 in Blind Mode at peak crash window (Scheme B anchor=0.85)
                    h_ack = await runtime.handle_god_command(
                        {
                            "cmd": "start_historical",
                            "scenario_id": "crisis_05_2025_1011",
                            "start_offset": "peak",
                            "speed": 6.0,
                            "anchor_weight": 0.85,
                            "blind_mode": True,
                            "auto_slowmo": False,
                        }
                    )
                    self.assertEqual(h_ack["type"], "historical_state")
                    self.assertTrue(h_ack["data"]["active"])
                    self.assertEqual(h_ack["data"]["real_title_zh"], "")  # Blind hides real name!
                    self.assertTrue(runtime.scheduler.suppress_ambient_noise)

                    await asyncio.sleep(1.5)
                    cur_st = runtime.historical.public_state()
                    self.assertGreater(cur_st["bar_idx"], cur_st["key_indices"]["peak_start"])
                    self.assertGreater(runtime._total_trades, 0)

                    # Pausing Historical Arena MUST freeze BOTH timeline AND C++ order matching (0 trades)!
                    p_ack = await runtime.handle_god_command(
                        {"cmd": "historical_control", "action": "pause"}
                    )
                    self.assertTrue(p_ack["data"]["paused"])
                    await asyncio.sleep(0.20)  # allow in-flight orders to drain
                    trades_at_pause = runtime._total_trades
                    bar_at_pause = runtime.historical.bar_idx
                    await asyncio.sleep(0.75)
                    self.assertEqual(runtime._total_trades, trades_at_pause, "Orders must freeze when paused!")
                    self.assertEqual(runtime.historical.bar_idx, bar_at_pause)

                    # Resume immediately restores matching!
                    r_ack = await runtime.handle_god_command(
                        {"cmd": "historical_control", "action": "resume"}
                    )
                    self.assertFalse(r_ack["data"]["paused"])
                    await asyncio.sleep(0.8)
                    self.assertGreater(runtime._total_trades, trades_at_pause)

                    # Autopsy MUST reveal real historical event title & Scheme B basis metrics!
                    autopsy = await runtime.handle_god_command({"cmd": "get_autopsy"})
                    md = autopsy["data"]["markdown"]
                    self.assertIn("2025-10-11", md)
                    self.assertIn("Scheme B", md)

                    # Fork parallel universe & then stop cleanly
                    f_ack = await runtime.handle_god_command(
                        {"cmd": "historical_control", "action": "detach_fork"}
                    )
                    self.assertTrue(f_ack["data"]["forked"])
                    self.assertEqual(f_ack["data"]["anchor_weight"], 0.0)

                    s_ack = await runtime.handle_god_command(
                        {"cmd": "historical_control", "action": "stop"}
                    )
                    self.assertFalse(s_ack["data"]["active"])
                    self.assertFalse(runtime.scheduler.suppress_ambient_noise)
                finally:
                    await runtime.stop()
                    for p in (bots_proc, ex_proc):
                        p.terminate()
                        try:
                            p.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            p.kill()

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main(verbosity=2)
