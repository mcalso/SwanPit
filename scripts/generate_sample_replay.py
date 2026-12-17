#!/usr/bin/env python3
"""Generates an authentic pre-recorded Black Swan flash crash (.swanreplay + .swancog.jsonl)
using the real C++20 swanpit-exchange, C++20 swanpit-bots, and Python swanpit-swarm."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarm.autopsy import generate_crash_autopsy
from swarm.client.wire import ClockMode, OrderType, PRICE_SCALE, QTY_SCALE, QUOTE_SCALE, Side, TimeInForce
from swarm.replay_reader import load_replay_bundle
from swarm.runtime import SwarmRuntime

EXCHANGE_BIN = os.path.join(REPO_ROOT, "build", "swanpit-exchange")
BOTS_BIN = os.path.join(REPO_ROOT, "build", "swanpit-bots")
OUT_DIR = os.path.join(REPO_ROOT, "replays", "samples")
REPLAY_PATH = os.path.join(OUT_DIR, "flash_crash_001.swanreplay")
COG_PATH = os.path.join(OUT_DIR, "flash_crash_001.swancog.jsonl")


async def generate() -> None:
    # Verify binaries exist BEFORE deleting any existing sample replay files!
    for bin_path in (EXCHANGE_BIN, BOTS_BIN):
        if not os.path.isfile(bin_path) or not os.access(bin_path, os.X_OK):
            raise RuntimeError(f"Required binary missing or not executable: {bin_path} (run `make release` first)")

    os.makedirs(OUT_DIR, exist_ok=True)
    for p in (REPLAY_PATH, COG_PATH):
        if os.path.exists(p):
            os.remove(p)

    pid = os.getpid()
    uds = f"/tmp/swanpit_gen_{pid}.sock"
    shm = f"/swanpit_gen_{pid}"
    ex_log_path = f"/tmp/swanpit_gen_{pid}.log"
    ex_log_fh = open(ex_log_path, "w+", encoding="utf-8")

    ex = subprocess.Popen(
        [
            EXCHANGE_BIN,
            "--eco",
            "--profile",
            "theatre",
            "--uds",
            uds,
            "--shm",
            shm,
            "--record",
            REPLAY_PATH,
        ],
        stdout=ex_log_fh,
        stderr=subprocess.STDOUT,
    )
    bots = subprocess.Popen(
        [BOTS_BIN, "--eco", "--uds", uds, "--shm", shm, "--seed", "20261216"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    rt = SwarmRuntime(
        uds_path=uds,
        shm_name=shm,
        provider="demo",
        clock_mode=ClockMode.RealtimeTheatre,
        enable_ws=False,
        ambient_noise_interval_s=0.0,
        delay_scale=0.35,
        record_cog_path=COG_PATH,
    )

    try:
        await asyncio.sleep(0.4)
        ok = await rt.start(enable_ambient_noise=False)
        if not ok:
            raise RuntimeError("Failed to connect SwarmRuntime to swanpit-exchange")

        # Register 3 leveraged retail accounts (18x-22x) to demonstrate real liquidation cascades
        for acct_id, bal_usd, lev in ((61, 14_000, 18), (62, 12_000, 20), (63, 10_000, 22)):
            await rt.client.register_account(acct_id, bal_usd * QUOTE_SCALE, max_leverage=lev, mmr_ppm=10_000)

        # Phase 1: Calm organic trading (~4.5s) + routine neutral wire + leveraged FOMO longs
        await asyncio.sleep(2.2)
        await rt.client.inject_shock(
            901,
            "On-chain monitor notes routine cold-wallet consolidation between known custody addresses.",
        )
        await asyncio.sleep(1.2)
        for acct_id, qty_c in ((61, 22), (62, 20), (63, 18)):
            await rt.client.submit_order(
                acct_id, Side.Buy, OrderType.Market, TimeInForce.IOC, 0, qty_c * QTY_SCALE
            )
            await asyncio.sleep(0.45)

        # Phase 2: Black Swan shock injected (anonymized by NewsWireFormatter)
        await rt.client.inject_shock(
            1,
            "[GOD] FLASH: Major prime custodian halts all withdrawals amid emergency insolvency audit",
        )
        await asyncio.sleep(0.7)

        # Thin staggered distress support bids + aggressive whale limit-sell cascade
        # drives mark price cleanly through the 18x-22x leveraged long liquidation cluster!
        await rt.client.submit_order(99, Side.Buy, OrderType.Limit, TimeInForce.GTC, 965_000, 14 * QTY_SCALE)
        await rt.client.submit_order(99, Side.Buy, OrderType.Limit, TimeInForce.GTC, 940_000, 12 * QTY_SCALE)
        await rt.client.submit_order(99, Side.Buy, OrderType.Limit, TimeInForce.GTC, 915_000, 10 * QTY_SCALE)

        for sell_px, sell_qty in ((982_000, 120), (955_000, 95), (928_000, 85), (908_000, 60)):
            await rt.client.submit_order(
                99, Side.Sell, OrderType.Limit, TimeInForce.GTC, sell_px, sell_qty * QTY_SCALE
            )
            await asyncio.sleep(0.6)

        # Late contrarian relief bid prints a realistic bounce wick after liquidation flush
        await rt.client.submit_order(99, Side.Buy, OrderType.Market, TimeInForce.IOC, 0, 45 * QTY_SCALE)
        await asyncio.sleep(1.8)
        await rt.scheduler.wait_pending_wakeups(timeout_s=3.0)
        autopsy = generate_crash_autopsy(rt.scheduler)
        print(autopsy["markdown"])
    finally:
        try:
            await rt.stop()
        except Exception:
            pass
        for proc in (bots, ex):
            try:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                    proc.wait(timeout=2)
                except Exception:
                    pass
            except (ProcessLookupError, OSError):
                pass
        try:
            ex_log_fh.seek(0)
            out_txt = ex_log_fh.read().strip()
            if out_txt:
                print(out_txt)
        finally:
            ex_log_fh.close()
            try:
                os.remove(ex_log_path)
            except OSError:
                pass

    # Verify offline C++ deterministic replay and Python Studio bundle parsing
    r1 = subprocess.run([EXCHANGE_BIN, "--replay", REPLAY_PATH], capture_output=True, text=True, check=True)
    print("\n--- C++ CLI Replay Verification ---")
    print(r1.stdout.strip())
    bundle = load_replay_bundle(REPLAY_PATH)
    print(
        f"\n[OK] Sample replay ready: {REPLAY_PATH} ({os.path.getsize(REPLAY_PATH) / 1024:.1f} KB), "
        f"duration={bundle['duration_s']}s, events={bundle['summary']['total_events']}, "
        f"trades={bundle['summary']['total_trades']}, liqs={bundle['summary']['total_liquidations']}, "
        f"peak_evap={bundle['summary']['peak_liq_evap_pct']}%"
    )


if __name__ == "__main__":
    asyncio.run(generate())
