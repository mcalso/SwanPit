"""M5 regression tests: Canvas LUNA low-price axis, 2m gap retention, vacuum heatmap,
Vault dirty/clear-key sync, run_demo.sh CLI/syntax, and docs parity."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarm.vault import AIStudioVault

NODE_BIN = shutil.which("node") or "/opt/homebrew/bin/node"


class TestM5StudioScriptsAndDocs(unittest.TestCase):
    def test_01_canvas_charts_luna_axis_gap_preservation_eviction_and_vacuum(self) -> None:
        self.assertTrue(os.path.isfile(NODE_BIN), f"node binary required at {NODE_BIN}")
        charts_url = "file://" + os.path.join(REPO_ROOT, "studio", "js", "charts.js")

        # Execute real studio/js/charts.js ESM module inside Node with minimal Canvas2D/DOM stubs
        js_harness = f"""
globalThis.localStorage = {{ getItem: () => "en", setItem: () => {{}} }};
globalThis.window = {{
  devicePixelRatio: 1,
  addEventListener: () => {{}},
}};
globalThis.document = {{
  documentElement: {{ lang: "en" }},
  title: "",
  querySelectorAll: () => [],
}};

function makeMockCanvas(w = 640, h = 240) {{
  const drawnTexts = [];
  const ctx = {{
    save() {{}}, restore() {{}}, scale() {{}}, fillRect() {{}}, strokeRect() {{}}, rect() {{}},
    beginPath() {{}}, moveTo() {{}}, lineTo() {{}}, closePath() {{}}, stroke() {{}},
    fill() {{}}, clip() {{}}, setLineDash() {{}},
    createLinearGradient() {{ return {{ addColorStop() {{}} }}; }},
    measureText(s) {{ return {{ width: String(s).length * 6 }}; }},
    fillText(txt, x, y) {{ drawnTexts.push({{ txt: String(txt), x, y }}); }},
  }};
  return {{
    width: w, height: h, style: {{}},
    drawnTexts,
    getContext: () => ctx,
    getBoundingClientRect: () => ({{ width: w, height: h, left: 0, top: 0 }}),
    addEventListener: () => {{}},
  }};
}}

const mod = await import({json.dumps(charts_url)});
const {{ KlineChart, CumulativeDepthChart, DepthHeatmapChart, fmtAdaptivePrice, fmtNotionalUsd }} = mod;

// 1. LUNA $1.00 and $0.05 adaptive price formatting & non-negative Y-axis
if (fmtAdaptivePrice(1.0) !== "1.000") throw new Error("Expected 3 decimals for $1.00, got " + fmtAdaptivePrice(1.0));
if (fmtAdaptivePrice(0.052) !== "0.0520") throw new Error("Expected 4 decimals for $0.052, got " + fmtAdaptivePrice(0.052));
if (fmtNotionalUsd(-100) !== "$0") throw new Error("Negative notional must clamp to $0");

const kc = makeMockCanvas();
const kline = new KlineChart(kc);
// Pre-clock sim_ts_ns=0 must NOT lock baseTsNs = 0!
kline.onTrade({{ sim_ts_ns: 0, price: 1.00, qty: 10, side: "buy" }});
if (kline.baseTsNs !== null) throw new Error("baseTsNs locked to 0 on pre-clock tick!");
kline.onTrade({{ sim_ts_ns: 10_000_000_000, price: 1.00, qty: 10, side: "buy" }});
kline.onTrade({{ sim_ts_ns: 11_000_000_000, price: 1.02, qty: 15, side: "buy" }});
// Out-of-order fill into bucket 0 (t=10s) must update bucket 0 high instead of being dropped!
kline.onTrade({{ sim_ts_ns: 10_200_000_000, price: 1.05, qty: 5, side: "buy" }});
if (kline.candles[0].high < 1.049) throw new Error("Out-of-order fill dropped: high=" + kline.candles[0].high);

// Long 500s silence gap (> maxGapFill=240) MUST preserve prior candles (NEVER wipe to [])!
kline.onTrade({{ sim_ts_ns: 520_000_000_000, price: 0.98, qty: 8, side: "sell" }});
if (kline.candles.length < 3) throw new Error("2-min silence gap wiped prior candles! len=" + kline.candles.length);

kc.drawnTexts.length = 0;
kline.render(true);
const negKlineLabels = kc.drawnTexts.filter((d) => d.txt.includes("$-") || d.txt.startsWith("-"));
if (negKlineLabels.length > 0) throw new Error("Negative LUNA K-line axis labels: " + JSON.stringify(negKlineLabels));

// 2. CumulativeDepthChart at LUNA $1.00: zero negative X-axis ticks or hover notional
const dc = makeMockCanvas();
const depth = new CumulativeDepthChart(dc);
depth.hoverX = 120;
depth.onBookSnapshot({{
  mid_price: 1.00,
  mark_price: 1.00,
  liq_evap_pct: 10,
  bids: [[0.99, 500], [0.98, 600]],
  asks: [[1.01, 500], [1.02, 600]],
}});
depth.render(true);
const negDepth = dc.drawnTexts.filter((d) => d.txt.includes("$-"));
if (negDepth.length > 0) throw new Error("Negative LUNA depth labels: " + JSON.stringify(negDepth));

// 3. DepthHeatmapChart renders vacuum snapshot (mid_price=0, empty book) using last valid mid!
const hc = makeMockCanvas();
const hm = new DepthHeatmapChart(hc);
hm.onBookSnapshot({{ mid_price: 1.00, bids: [[0.99, 100]], asks: [[1.01, 100]] }});
hm.onBookSnapshot({{ mid_price: 0, mark_price: 0, bids: [], asks: [] }});
if (hm.columns.length !== 2) throw new Error("Vacuum heatmap column was dropped! len=" + hm.columns.length);
hm.render(true);
const negHm = hc.drawnTexts.filter((d) => d.txt.includes("$-"));
if (negHm.length > 0) throw new Error("Negative LUNA heatmap labels: " + JSON.stringify(negHm));

// 4. markByBucket eviction bounds memory on long runs (beyond maxCandles)
const kLong = new KlineChart(makeMockCanvas());
kLong.maxCandles = 400;
for (let i = 0; i < 900; i++) {{
  kLong.onMarkPrice((i + 1) * 1_000_000_000, 10000 + (i % 5));
}}
if (kLong.markByBucket.size > kLong.maxCandles + 200) {{
  throw new Error("markByBucket leaked unbounded entries: " + kLong.markByBucket.size);
}}

// 5. High-frequency 40-minute session (60,000 live fills!) MUST retain 00:00 history across 1S <-> 15S switches
const kHiFreq = new KlineChart(makeMockCanvas());
const t0 = 1_000_000_000;
for (let sec = 0; sec < 2400; sec++) {{
  for (let j = 0; j < 25; j++) {{
    kHiFreq.onTrade({{
      sim_ts_ns: t0 + sec * 1_000_000_000 + j * 40_000_000,
      price: 10000 + Math.sin(sec / 60) * 120 + (j % 3) - 1,
      qty: 1.5,
      side: j % 2 === 0 ? "buy" : "sell",
    }});
  }}
}}
if (kHiFreq.baseBars.length > 5000) {{
  throw new Error("baseBars should stay O(time) ~4800, got " + kHiFreq.baseBars.length);
}}
kHiFreq.setTimeframe(15);
if (kHiFreq.candles[0].bucket !== 0 || kHiFreq.candles.length < 155) {{
  throw new Error("15S lost 00:00 history after 60k fills! firstBucket=" + kHiFreq.candles[0]?.bucket + " len=" + kHiFreq.candles.length);
}}
kHiFreq.setTimeframe(1);
if (kHiFreq.candles[0].bucket !== 0 || kHiFreq.candles.length < 2390) {{
  throw new Error("1S lost 00:00 history after 60k fills! firstBucket=" + kHiFreq.candles[0]?.bucket + " len=" + kHiFreq.candles.length);
}}

// 6. hydrateFromBars restores 2-tier (5s archive + 0.5s live) 50-minute curve cleanly from 00:00
const kHyd = new KlineChart(makeMockCanvas());
const twoTier = [];
for (let s = 0; s < 1200; s += 5) {{
  twoTier.push([t0 + s * 1e9, 10000, 10010, 9990, 10005, 50, 25, 10005]);
}}
for (let s = 1200; s < 3000; s += 0.5) {{
  twoTier.push([t0 + Math.round(s * 1e9), 10005, 10015, 9995, 10010, 5, 3, 10010]);
}}
kHyd.setTimeframe(15);
kHyd.hydrateFromBars(t0, t0 + 2999.5e9, twoTier, []);
if (kHyd.candles[0].bucket !== 0 || kHyd.candles.length < 199) {{
  throw new Error("hydrateFromBars dropped 2-tier 00:00 history! first=" + kHyd.candles[0]?.bucket + " len=" + kHyd.candles.length);
}}
console.log("CHARTS_M5_OK");
"""
        proc = subprocess.run(
            [NODE_BIN, "--input-type=module", "-e", js_harness],
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, f"Node charts test failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("CHARTS_M5_OK", proc.stdout)

    def test_02_vault_unsaved_dirty_flag_and_disk_clear_key(self) -> None:
        with tempfile.TemporaryDirectory(prefix="sp_m5_vault_") as tmp:
            vpath = os.path.join(tmp, "vault.json")
            vault = AIStudioVault(vault_path=vpath)
            st1 = vault.update_state(
                {
                    "keys": [
                        {"id": "k1", "label": "My DS", "provider": "deepseek", "model": "deepseek-chat", "api_key": "sk-live-secret-999"}
                    ]
                },
                persist=True,
                save_keys=True,
            )
            self.assertTrue(st1["saved_on_disk"])
            self.assertFalse(st1["has_unsaved_changes"])
            k1 = [k for k in st1["keys"] if k["id"] == "k1"][0]
            self.assertTrue(k1["persisted_on_disk"])

            # In-memory edit marks has_unsaved_changes=True
            st2 = vault.update_state({"keys": [{"id": "k1", "label": "My DS Renamed", "provider": "deepseek", "model": "deepseek-chat"}]}, persist=False)
            self.assertTrue(st2["has_unsaved_changes"])

            # Clear key with persist=True scrubs secret from BOTH RAM and disk JSON!
            st3 = vault.update_state(
                {"keys": [{"id": "k1", "label": "My DS Renamed", "provider": "deepseek", "model": "deepseek-chat", "clear_key": True}]},
                persist=True,
                save_keys=True,
            )
            self.assertFalse(st3["has_unsaved_changes"])
            k1_after = [k for k in st3["keys"] if k["id"] == "k1"][0]
            self.assertFalse(k1_after["has_key"])
            self.assertFalse(k1_after["persisted_on_disk"])
            with open(vpath, "r", encoding="utf-8") as fh:
                raw = fh.read()
            self.assertNotIn("sk-live-secret-999", raw)

    def test_03_scripts_build_gitignore_and_docs_parity(self) -> None:
        run_demo = os.path.join(REPO_ROOT, "scripts", "run_demo.sh")
        # 1. Bash syntax check + --help + missing option value guard
        r_syn = subprocess.run(["bash", "-n", run_demo], capture_output=True, text=True)
        self.assertEqual(r_syn.returncode, 0, r_syn.stderr)

        r_help = subprocess.run(["bash", run_demo, "--help"], capture_output=True, text=True)
        self.assertEqual(r_help.returncode, 0, r_help.stderr)

        r_miss = subprocess.run(["bash", run_demo, "--port"], capture_output=True, text=True)
        self.assertNotEqual(r_miss.returncode, 0)
        self.assertIn("requires a value", r_miss.stderr)

        # 2. All Studio JS files pass Node syntax check
        for js_name in ("app.js", "charts.js", "i18n.js", "replay.js"):
            js_path = os.path.join(REPO_ROOT, "studio", "js", js_name)
            r_js = subprocess.run([NODE_BIN, "--check", js_path], capture_output=True, text=True)
            self.assertEqual(r_js.returncode, 0, f"{js_name} syntax error: {r_js.stderr}")

        # 3. .gitignore covers *.swancog.jsonl while preserving sample replay
        with open(os.path.join(REPO_ROOT, ".gitignore"), "r", encoding="utf-8") as fh:
            gi = fh.read()
        self.assertIn("*.swancog.jsonl", gi)
        self.assertIn("!replays/samples/*.swancog.jsonl", gi)

        # 4. Docs parity: no personal path in ARCHITECTURE.md, Go WireHeader fixed in SDK.md
        with open(os.path.join(REPO_ROOT, "ARCHITECTURE.md"), "r", encoding="utf-8") as fh:
            arch = fh.read()
        self.assertNotIn("/Users/darryl", arch)
        self.assertNotIn("Zstd", arch)
        self.assertNotIn("WebGL", arch)

        with open(os.path.join(REPO_ROOT, "SDK.md"), "r", encoding="utf-8") as fh:
            sdk = fh.read()
        self.assertIn("0x0112", sdk)
        self.assertIn("0x020D", sdk)
        self.assertLess(
            sdk.index("Version    uint16"),
            sdk.index("PayloadLen uint32"),
            "Go WireHeader field order in SDK.md must match proto/wire.hpp!",
        )


if __name__ == "__main__":
    unittest.main()
