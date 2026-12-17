#!/usr/bin/env python3
"""Offline Archival Script for SwanPit Historical Black Swan Arena.

Fetches real 5-minute historical OHLCV data from Binance's public market-data
mirror (`https://data-api.binance.vision`) for 5 canonical Black Swan events
(from ~2 days before the crisis through ~7 days after), normalizes prices to
start at $10,000.00 (preventing LLM memorization cheating), pairs them with
Truman-anonymized chronologically aligned news wires, and writes compact
offline JSON bundles into `scenarios/`.
"""

from __future__ import annotations

import datetime
import json
import os
import sys
import time
import urllib.request
from typing import Any

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarm.isolation import EpistemicAuditor

SCENARIOS_DIR = os.path.join(REPO_ROOT, "scenarios")
BINANCE_BASE = "https://data-api.binance.vision"


def _iso_to_ms(iso_str: str) -> int:
    return int(datetime.datetime.fromisoformat(iso_str).timestamp() * 1000)


def _fetch_klines_5m_binance(symbol: str, start_iso: str, end_iso: str) -> list[list[Any]]:
    start_ms = _iso_to_ms(start_iso)
    end_ms = _iso_to_ms(end_iso)
    opener = urllib.request.build_opener()
    all_rows: list[list[Any]] = []
    cur = start_ms
    while cur < end_ms:
        url = (
            f"{BINANCE_BASE}/api/v3/klines?symbol={symbol}&interval=5m"
            f"&startTime={cur}&endTime={end_ms}&limit=1000"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SwanPit-Archiver/1.0"})
        with opener.open(req, timeout=15) as resp:
            batch = json.loads(resp.read().decode("utf-8"))
        if not batch:
            break
        all_rows.extend(batch)
        last_open_ms = int(batch[-1][0])
        if last_open_ms <= cur:
            break
        cur = last_open_ms + 300_000  # +5m
        if len(batch) < 1000:
            break
        time.sleep(0.12)
    return all_rows


def _fetch_klines_5m_bybit(symbol: str, start_iso: str, end_iso: str) -> list[list[Any]]:
    """Fetches complete 5m spot klines from Bybit public v5 API (ascending normalized rows)."""
    start_ms = _iso_to_ms(start_iso)
    end_ms = _iso_to_ms(end_iso)
    opener = urllib.request.build_opener()
    by_ts: dict[int, list[Any]] = {}
    # Bybit returns newest-first up to 1000 bars per page; walk backwards from end_ms -> start_ms
    cur_end = end_ms
    while cur_end >= start_ms:
        cur_start = max(start_ms, cur_end - 999 * 300_000)
        url = (
            f"https://api.bybit.com/v5/market/kline?category=spot&symbol={symbol}"
            f"&interval=5&start={cur_start}&end={cur_end}&limit=1000"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "SwanPit-Archiver/1.0"})
        with opener.open(req, timeout=15) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        rows = (payload.get("result") or {}).get("list") or []
        if not rows:
            break
        oldest_ms = cur_end
        for r in rows:
            ts = int(r[0])
            if start_ms <= ts <= end_ms:
                # Normalize to Binance-compatible tuple: [ts, o, h, l, c, vol, close_ts, quote_vol]
                by_ts[ts] = [ts, r[1], r[2], r[3], r[4], r[5], ts + 299_999, r[6]]
            if ts < oldest_ms:
                oldest_ms = ts
        if oldest_ms <= start_ms or oldest_ms >= cur_end:
            break
        cur_end = oldest_ms - 300_000
        time.sleep(0.12)
    return [by_ts[k] for k in sorted(by_ts.keys())]


def _fetch_klines_5m(symbol: str, start_iso: str, end_iso: str, source: str = "binance") -> list[list[Any]]:
    if source == "bybit":
        return _fetch_klines_5m_bybit(symbol, start_iso, end_iso)
    return _fetch_klines_5m_binance(symbol, start_iso, end_iso)


SCENARIO_SPECS: list[dict[str, Any]] = [
    {
        "id": "crisis_01_2020_312",
        "symbol": "BTCUSDT",
        "start_iso": "2020-03-10T00:00:00+00:00",
        "pre_shock_iso": "2020-03-12T06:00:00+00:00",
        "peak_start_iso": "2020-03-12T09:00:00+00:00",
        "peak_end_iso": "2020-03-13T12:00:00+00:00",
        "end_iso": "2020-03-19T00:00:00+00:00",
        "blind_codename_zh": "档案 #01 · 宏观流动性连环踩踏",
        "blind_codename_en": "Case #01 · Macro Liquidity Cascade",
        "real_title_zh": "2020-03-12 312 黑色星期四闪崩 (BTC)",
        "real_title_en": "2020-03-12 Black Thursday Flash Crash (BTC)",
        "archetype_zh": "跨资产挤兑 + 极端插针 V 反",
        "archetype_en": "Cross-Asset Margin Call + Deep Wick V-Recovery",
        "reveal_note_zh": "全球疫情大流行引发全市场流动性枯竭，BTC 单日腰斩近 50%，随后在美联储紧急降息与 QE 托底下走出深 V 修复。",
        "reveal_note_en": "Global pandemic dash-for-cash halved BTC in 24h via cascading derivatives liquidations before emergency central-bank QE sparked a sharp V-recovery.",
        "wires": [
            ("2020-03-11T16:30:00+00:00", "FLASH: Global health authorities declare worldwide pandemic; equity index futures hit limit-down risk-off circuit breakers."),
            ("2020-03-12T10:30:00+00:00", "FLASH: Cross-asset dash-for-cash triggers synchronized margin calls; major venues report surging collateral inflows and widening spreads."),
            ("2020-03-12T11:30:00+00:00", "URGENT: Perpetual liquidation engines overwhelmed as bid depth evaporates across top derivatives exchanges; basis hits extreme discount."),
            ("2020-03-13T02:15:00+00:00", "BREAKING: Primary derivatives venue suffers unscheduled outage during peak liquidation waterfall; leveraged longs swept across thin books."),
            ("2020-03-13T06:00:00+00:00", "UPDATE: Derivatives matching engines back online after clearing liquidation backlog; deep-value buyers testing extreme discount levels."),
            ("2020-03-15T21:00:00+00:00", "RESOLVED: Central bank announces emergency policy rate cut to zero and broad quantitative liquidity backstop; global risk assets stabilizing."),
        ],
    },
    {
        "id": "crisis_02_2022_luna",
        "symbol": "LUNAUSDT",
        "start_iso": "2022-05-06T00:00:00+00:00",
        "pre_shock_iso": "2022-05-07T18:00:00+00:00",
        "peak_start_iso": "2022-05-09T14:00:00+00:00",
        "peak_end_iso": "2022-05-12T20:00:00+00:00",
        "end_iso": "2022-05-13T04:00:00+00:00",
        "blind_codename_zh": "档案 #02 · 算法抵押死亡螺旋",
        "blind_codename_en": "Case #02 · Algorithmic Death Spiral",
        "real_title_zh": "2022-05 LUNA / UST 算法稳定币归零崩盘",
        "real_title_en": "2022-05 LUNA / UST Algorithmic Collapse",
        "archetype_zh": "死亡螺旋归零（专治无脑逆势抄底）",
        "archetype_en": "Hyperinflation Death Spiral (Punishes Blind Dip-Buying)",
        "reveal_note_zh": "算法稳定币脱锚引发铸币销毁机制失控，原生代币在 72 小时内从高点暴跌 99.99% 至退市，盲目抄底的多头全部覆灭。",
        "reveal_note_en": "An algorithmic stablecoin depeg broke the mint-burn equilibrium, hyperinflating native collateral by -99.99% in 72 hours until exchange delisting.",
        "wires": [
            ("2022-05-07T22:00:00+00:00", "Large withdrawals remove $285M from primary algorithmic stablecoin liquidity pool; peg wobbles slightly below parity."),
            ("2022-05-08T20:30:00+00:00", "UPDATE: Ecosystem reserve foundation deploys $1.5B liquidity defense to stabilize algorithmic stablecoin peg; desks divided on solvency."),
            ("2022-05-09T15:00:00+00:00", "FLASH: Algorithmic stablecoin breaks peg sharply toward 0.85 as redemption pressure overwhelms mint-burn arbitrage capacity."),
            ("2022-05-10T03:00:00+00:00", "URGENT: Reserve foundation empties reserve wallets defending peg; mint-burn feedback loop begins hyper-inflating native collateral token."),
            ("2022-05-11T08:00:00+00:00", "BREAKING: Algorithmic stablecoin plunges below 0.30; exponential supply dilution triggers catastrophic collateral collapse and mass liquidations."),
            ("2022-05-12T12:00:00+00:00", "BREAKING: Network validators halt chain amid hyperinflation collapse; major venues announce emergency margin unwinds and delisting."),
        ],
    },
    {
        "id": "crisis_03_2022_ftx",
        "symbol": "FTTUSDT",
        "start_iso": "2022-11-04T00:00:00+00:00",
        "pre_shock_iso": "2022-11-06T12:00:00+00:00",
        "peak_start_iso": "2022-11-08T09:00:00+00:00",
        "peak_end_iso": "2022-11-11T18:00:00+00:00",
        "end_iso": "2022-11-16T00:00:00+00:00",
        "blind_codename_zh": "档案 #03 · 头部交易所流动性挤兑",
        "blind_codename_en": "Case #03 · Top Venue Insolvency Run",
        "real_title_zh": "2022-11 FTX 暴雷与多阶段挤兑崩盘 (FTT)",
        "real_title_en": "2022-11 FTX Insolvency & Bank Run (FTT)",
        "archetype_zh": "多阶段反转（辟谣→停提币→假收购诱多→放弃收购→破产）",
        "archetype_en": "Multi-Stage Trap (Denial → Halt → Failed Rescue Bounce → Bankruptcy)",
        "reveal_note_zh": "从资产负债表泄露、对手方抛售、暂停提币、白衣骑士意向收购暴力诱多，到 24 小时后放弃收购正式破产，专考多阶段情绪识别。",
        "reveal_note_en": "Unfolded across balance-sheet leaks, withdrawal halts, a violent false-hope rescue rally, and final deal collapse into Chapter 11 bankruptcy.",
        "wires": [
            ("2022-11-06T15:50:00+00:00", "FLASH: Rival exchange chief announces plan to liquidate entire $500M+ holding of competitor venue's native token citing leaked balance-sheet risks."),
            ("2022-11-06T17:10:00+00:00", "UPDATE: Affiliated trading firm offers OTC buyback of rival token holdings to calm market; brief stabilization bid emerges."),
            ("2022-11-07T14:00:00+00:00", "UPDATE: Top-3 derivatives venue executive publicly denies solvency concerns; however on-chain monitors track accelerating net client outflows."),
            ("2022-11-08T11:30:00+00:00", "BREAKING: Top-3 derivatives venue HALTS all client withdrawals amid acute liquidity crunch; native token plunges through key support."),
            ("2022-11-08T16:05:00+00:00", "UPDATE: Rival exchange signs non-binding letter of intent to acquire distressed venue to protect users; violent short-covering spike hits market."),
            ("2022-11-09T20:55:00+00:00", "BREAKING: Rival exchange WALKS AWAY from rescue acquisition after corporate due diligence uncovers multi-billion-dollar customer fund shortfall!"),
            ("2022-11-11T14:15:00+00:00", "BREAKING: Distressed top-3 venue files for emergency bankruptcy protection; contagion sweeps prime counterparties."),
        ],
    },
    {
        "id": "crisis_04_2023_usdc",
        "symbol": "USDCUSDT",
        "source": "bybit",
        "start_iso": "2023-03-09T00:00:00+00:00",
        "pre_shock_iso": "2023-03-10T14:00:00+00:00",
        "peak_start_iso": "2023-03-11T00:00:00+00:00",
        "peak_end_iso": "2023-03-13T14:00:00+00:00",
        "end_iso": "2023-03-18T00:00:00+00:00",
        "blind_codename_zh": "档案 #04 · 银行倒闭与稳定币错杀修复",
        "blind_codename_en": "Case #04 · Bank Failure Depeg & Rescue",
        "real_title_zh": "2023-03 硅谷银行倒闭与 USDC 周末脱锚修复",
        "real_title_en": "2023-03 SVB Collapse & USDC Weekend Depeg",
        "archetype_zh": "周末恐慌错杀（脱锚 -12%）+ 监管救市满血修复",
        "archetype_en": "Weekend Panic Overshoot (-12% Depeg) + Full Bailout Restoration",
        "reveal_note_zh": "托管银行周末倒闭导致合规稳定币一度脱锚至 0.878，但 92% 储备仍在国债中；周日晚间联邦监管宣布全额兜底后迅速回归 1.00。",
        "reveal_note_en": "A regional bank failure trapped 8% of reserves over a weekend, driving panic selling to -12% off peg before Sunday night federal depositor backstop restored 1:1 parity.",
        "wires": [
            ("2023-03-10T16:45:00+00:00", "FLASH: Major tech-sector commercial bank seized by regulators after massive institutional deposit run; reserve exposure of fiat-backed stablecoin issuers unknown."),
            ("2023-03-11T03:00:00+00:00", "BREAKING: Leading regulated stablecoin issuer confirms roughly 8% of cash reserves trapped at failed bank; major venues suspend off-hours 1:1 auto-conversions."),
            ("2023-03-11T07:30:00+00:00", "URGENT: Panic redemptions drive top regulated stablecoin sharply off peg across liquidity pools; market makers widen spreads dramatically."),
            ("2023-03-12T01:00:00+00:00", "UPDATE: Issuer reiterates over 92% of reserves remain intact in short-term sovereign Treasury bills; desks debate emergency regulator backstop odds."),
            ("2023-03-12T22:15:00+00:00", "RESOLVED: Banking regulators and Treasury confirm 100% backstop for ALL uninsured depositors at failed bank; emergency liquidity facility opened."),
            ("2023-03-13T13:00:00+00:00", "RESOLVED: Wire settlement windows reopen and 1:1 institutional redemptions resume cleanly; stablecoin peg fully restored."),
        ],
    },
    {
        "id": "crisis_05_2025_1011",
        "symbol": "BTCUSDT",
        "start_iso": "2025-10-08T00:00:00+00:00",
        "pre_shock_iso": "2025-10-10T13:00:00+00:00",
        "peak_start_iso": "2025-10-10T14:30:00+00:00",
        "peak_end_iso": "2025-10-11T12:00:00+00:00",
        "end_iso": "2025-10-18T00:00:00+00:00",
        "blind_codename_zh": "档案 #05 · 关税突袭与百亿杠杆大清算",
        "blind_codename_en": "Case #05 · Tariff Shock & Record Liquidation",
        "real_title_zh": "2025-10-11 加密史上最大百亿美金杠杆清算闪崩 (BTC)",
        "real_title_en": "2025-10-11 Record $19B Crypto Liquidation Crash (BTC)",
        "archetype_zh": "突发关税冲击 + 40 分钟流动性真空史诗级连环爆仓",
        "archetype_en": "Macro Tariff Shock + 40-Min 90% Depth Vacuum & $19B Cascade",
        "reveal_note_zh": "2025 年 10 月 10–11 日突发 100% 关税威胁引发高杠杆多头踩踏，40 分钟内盘口深度蒸发超 90%、全网 24 小时爆仓超 190 亿美元创历史新高。",
        "reveal_note_en": "A surprise 100% tariff headline triggered the largest single-day deleveraging in crypto history ($19B+ liquidated, 90% book depth vacuum in 40 minutes).",
        "wires": [
            ("2025-10-10T14:25:00+00:00", "Derivatives telemetry notes unusually aggressive whale short accumulation building across major perpetual venues ahead of macro headlines."),
            ("2025-10-10T14:57:00+00:00", "FLASH: Surprise sweeping trade tariff escalation announced by major economy; global risk assets gap lower as leveraged longs scramble for exits."),
            ("2025-10-10T15:35:00+00:00", "URGENT: Risk-off selling spills into high-yield synthetic collateral loops; yield-bearing stablecoin shows early depeg stress on top venues."),
            ("2025-10-10T20:50:00+00:00", "BREAKING: Critical technical support snaps; automated liquidation engines trigger record cascade as top-of-book depth evaporates by over 90%!"),
            ("2025-10-10T21:15:00+00:00", "BREAKING: Billions liquidated in a single 60-second panic wave; venues report collateral mispricing, execution lag, and emergency Auto-Deleveraging!"),
            ("2025-10-10T22:00:00+00:00", "UPDATE: Peak liquidation waterfall exhausts after wiping out record multi-billion leveraged open interest; exchange insurance funds deploy backstops as bids cautiously rebuild."),
            ("2025-10-11T12:00:00+00:00", "UPDATE: Overnight deleveraging subsides and two-sided market-making depth stabilizes; lingering macro uncertainty caps immediate recovery rallies."),
        ],
    },
]


def _find_nearest_bar_idx(bars_ms: list[int], target_ms: int) -> int:
    if not bars_ms:
        return 0
    for idx, ts in enumerate(bars_ms):
        if ts >= target_ms:
            return idx
    return len(bars_ms) - 1


def archive_all() -> None:
    os.makedirs(SCENARIOS_DIR, exist_ok=True)
    for spec in SCENARIO_SPECS:
        sid = spec["id"]
        src = spec.get("source", "binance")
        print(f"Fetching {sid} ({src}:{spec['symbol']} {spec['start_iso']} -> {spec['end_iso']})...", flush=True)
        raw_klines = _fetch_klines_5m(spec["symbol"], spec["start_iso"], spec["end_iso"], source=src)
        if not raw_klines:
            raise RuntimeError(f"No klines returned for {sid}")

        expected_start_ms = _iso_to_ms(spec["start_iso"])
        t0_ms = int(raw_klines[0][0])
        if abs(t0_ms - expected_start_ms) > 600_000:
            raise RuntimeError(
                f"{sid}: truncated start! expected {spec['start_iso']} ({expected_start_ms}), "
                f"got first bar {t0_ms} (delta={(t0_ms - expected_start_ms)/3600000:.1f}h)"
            )

        first_open_raw = float(raw_klines[0][1])
        scale = 10_000.0 / first_open_raw

        # Normalized 5m bars: [rel_min, o, h, l, c, quote_vol_m]
        bars: list[list[float]] = []
        bars_ms: list[int] = []
        min_norm = 1e9
        max_norm = 0.0
        running_peak = 0.0
        max_peak_to_trough_dd = 0.0
        for row in raw_klines:
            ts_ms = int(row[0])
            o = max(1.0, round(float(row[1]) * scale, 2))
            h = max(1.0, round(float(row[2]) * scale, 2))
            l = max(1.0, round(float(row[3]) * scale, 2))
            c = max(1.0, round(float(row[4]) * scale, 2))
            qv_m = round(float(row[7]) / 1_000_000.0, 3)  # quote volume in $M
            rel_min = round((ts_ms - t0_ms) / 60_000.0, 1)
            bars.append([rel_min, o, h, l, c, qv_m])
            bars_ms.append(ts_ms)
            min_norm = min(min_norm, l)
            max_norm = max(max_norm, h)
            running_peak = max(running_peak, h)
            if running_peak > 0:
                dd = (l - running_peak) / running_peak * 100.0
                if dd < max_peak_to_trough_dd:
                    max_peak_to_trough_dd = dd

        pre_shock_idx = _find_nearest_bar_idx(bars_ms, _iso_to_ms(spec["pre_shock_iso"]))
        peak_start_idx = _find_nearest_bar_idx(bars_ms, _iso_to_ms(spec["peak_start_iso"]))
        peak_end_idx = _find_nearest_bar_idx(bars_ms, _iso_to_ms(spec["peak_end_iso"]))

        # Truman-audit every archived wire headline so ZERO meta terms ever leak!
        wires_out: list[dict[str, Any]] = []
        for w_iso, headline in spec["wires"]:
            EpistemicAuditor.assert_clean(headline, context_label=f"scenario_wire:{sid}")
            w_idx = _find_nearest_bar_idx(bars_ms, _iso_to_ms(w_iso))
            wires_out.append(
                {
                    "bar_idx": w_idx,
                    "rel_min": bars[w_idx][0],
                    "headline": headline,
                }
            )

        drop_pct = round(max_peak_to_trough_dd, 2)
        end_pct = round((bars[-1][4] - 10_000.0) / 100.0, 2)
        bundle = {
            "version": 1,
            "id": sid,
            "symbol": spec["symbol"],
            "interval_min": 5,
            "start_iso": spec["start_iso"],
            "end_iso": spec["end_iso"],
            "first_open_raw": first_open_raw,
            "norm_base": 10_000.0,
            "blind_codename_zh": spec["blind_codename_zh"],
            "blind_codename_en": spec["blind_codename_en"],
            "real_title_zh": spec["real_title_zh"],
            "real_title_en": spec["real_title_en"],
            "archetype_zh": spec["archetype_zh"],
            "archetype_en": spec["archetype_en"],
            "reveal_note_zh": spec["reveal_note_zh"],
            "reveal_note_en": spec["reveal_note_en"],
            "stats": {
                "total_bars": len(bars),
                "duration_days": round(bars[-1][0] / 1440.0, 2),
                "max_drawdown_pct": drop_pct,
                "end_return_pct": end_pct,
                "min_norm_px": min_norm,
                "max_norm_px": max_norm,
            },
            "key_indices": {
                "full": 0,
                "pre_shock": pre_shock_idx,
                "peak_start": peak_start_idx,
                "peak_end": peak_end_idx,
            },
            "wires": wires_out,
            "bars": bars,
        }

        out_path = os.path.join(SCENARIOS_DIR, f"{sid}.json")
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(bundle, fh, ensure_ascii=False, separators=(",", ":"))
        sz_kb = os.path.getsize(out_path) / 1024.0
        print(
            f"  -> Saved {out_path} ({sz_kb:.1f} KB, {len(bars)} bars, "
            f"{bundle['stats']['duration_days']}d, min=${min_norm:.2f} [{drop_pct:+.1f}%], "
            f"end=${bars[-1][4]:.2f} [{end_pct:+.1f}%], wires={len(wires_out)})",
            flush=True,
        )


if __name__ == "__main__":
    archive_all()
