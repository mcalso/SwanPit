"""Phase 3 & 4 Verification: Binary .swanreplay Reader, Studio HTTP/REST/WS Server & JS Checks."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import unittest
import urllib.request

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarm.replay_reader import list_replay_files, load_replay_bundle, resolve_replay_path
from swarm.ws_server import SwanPitWSServer

REPLAYS_DIR = os.path.join(REPO_ROOT, "replays")
SAMPLE_REPLAY = os.path.join(REPLAYS_DIR, "samples", "flash_crash_001.swanreplay")


class TestPhase3StudioAndReplay(unittest.TestCase):
    def test_01_sample_replay_binary_and_cognitive_bundle(self) -> None:
        self.assertTrue(os.path.isfile(SAMPLE_REPLAY), f"Missing sample replay: {SAMPLE_REPLAY}")
        replays = list_replay_files(REPLAYS_DIR)
        ids = [r["id"] for r in replays]
        self.assertIn("samples/flash_crash_001.swanreplay", ids)

        bundle = load_replay_bundle(SAMPLE_REPLAY)
        self.assertEqual(bundle["header"]["version"], 1)
        self.assertGreater(bundle["duration_s"], 2.0)
        self.assertGreaterEqual(bundle["summary"]["total_trades"], 50)
        self.assertGreaterEqual(bundle["summary"]["total_liquidations"], 3)
        self.assertGreaterEqual(bundle["summary"]["total_guardrails"], 3)
        self.assertGreaterEqual(bundle["summary"]["peak_liq_evap_pct"], 50.0)
        self.assertGreater(bundle["summary"]["backstop_absorbed_usd"], 0.0)

        ev_types = {e["type"] for e in bundle["events"]}
        self.assertIn("book_l2", ev_types)
        self.assertIn("trade", ev_types)
        self.assertIn("liquidation", ev_types)
        self.assertIn("guardrail", ev_types)
        self.assertIn("wire_bulletin", ev_types)
        self.assertIn("agent_thought", ev_types)
        self.assertIn("square_post", ev_types)
        self.assertIsNotNone(bundle["autopsy"])
        self.assertIn("SwanPit Crash Autopsy Report", bundle["autopsy"]["markdown"])

    def test_02_replay_path_traversal_blocked(self) -> None:
        self.assertIsNone(resolve_replay_path(REPLAYS_DIR, "../ARCHITECTURE.md"))
        self.assertIsNone(resolve_replay_path(REPLAYS_DIR, "/etc/passwd"))
        self.assertIsNone(resolve_replay_path(REPLAYS_DIR, "samples/../../Makefile"))
        resolved = resolve_replay_path(REPLAYS_DIR, "samples/flash_crash_001.swanreplay")
        self.assertIsNotNone(resolved)

    def test_03_studio_http_and_rest_api(self) -> None:
        async def _run() -> None:
            srv = SwanPitWSServer(host="127.0.0.1", port=0, live_mode=False)
            port = await srv.start()
            try:
                base = f"http://127.0.0.1:{port}"

                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

                def _get(path: str) -> tuple[int, str, bytes]:
                    with opener.open(base + path, timeout=3) as resp:
                        return resp.status, resp.headers.get("Content-Type", ""), resp.read()

                # Static Studio HTML / CSS / JS assets
                st, ct, body = await asyncio.to_thread(_get, "/")
                self.assertEqual(st, 200)
                self.assertIn("text/html", ct)
                self.assertIn(b"SWAN<span>PIT</span>", body)

                for asset in ("/styles.css", "/js/i18n.js", "/js/app.js", "/js/charts.js", "/js/replay.js"):
                    st, _ct, body = await asyncio.to_thread(_get, asset)
                    self.assertEqual(st, 200, f"Failed asset {asset}")
                    self.assertGreater(len(body), 200)

                # REST Health & Replay endpoints
                st, _ct, body = await asyncio.to_thread(_get, "/api/health")
                self.assertEqual(st, 200)
                health = json.loads(body.decode("utf-8"))
                self.assertEqual(health["status"], "ok")
                self.assertFalse(health["live_mode"])

                st, _ct, body = await asyncio.to_thread(_get, "/api/replays")
                self.assertEqual(st, 200)
                replays = json.loads(body.decode("utf-8"))["replays"]
                self.assertTrue(any(r["id"] == "samples/flash_crash_001.swanreplay" for r in replays))

                st, _ct, body = await asyncio.to_thread(
                    _get, "/api/replay?file=samples/flash_crash_001.swanreplay"
                )
                self.assertEqual(st, 200)
                bundle = json.loads(body.decode("utf-8"))
                self.assertGreaterEqual(bundle["summary"]["total_liquidations"], 3)
            finally:
                await srv.stop()

        asyncio.run(_run())

    def test_04_studio_js_syntax_check(self) -> None:
        node_bin = "/opt/homebrew/bin/node"
        if not os.path.exists(node_bin):
            node_bin = "node"
        for js_file in ("i18n.js", "charts.js", "replay.js", "app.js"):
            path = os.path.join(REPO_ROOT, "studio", "js", js_file)
            res = subprocess.run(
                [node_bin, "--check", path], capture_output=True, text=True, check=False
            )
            self.assertEqual(res.returncode, 0, f"JS syntax error in {js_file}: {res.stderr}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
