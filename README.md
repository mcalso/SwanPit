<div align="center">

# SwanPit

**High-Performance C++20 Perpetual Exchange & Cognitive Multi-Agent Flash Crash Theatre**

[![C++20](https://img.shields.io/badge/C%2B%2B-20-00599C?style=flat-square&logo=cplusplus)](proto/wire.hpp)
[![Zero-Alloc Hot Path](https://img.shields.io/badge/Hot%20Path-Zero%20Heap%20Alloc-10b981?style=flat-square)](engine/tests/test_main.cpp)
[![L3 Throughput](https://img.shields.io/badge/L3%20Matching-23.2M%20orders%2Fs-38bdf8?style=flat-square)](docs/benchmarks.svg)
[![Guardrails](https://img.shields.io/badge/Standing%20Guardrails-0.75%CE%BCs%20p50-f59e0b?style=flat-square)](docs/benchmarks.svg)
[![Tests](https://img.shields.io/badge/Tests-75%20Passing%20(28%20C%2B%2B%20%2B%2047%20Py)-22c55e?style=flat-square)](engine/tests/test_main.cpp)
[![Zero Python Deps](https://img.shields.io/badge/Python%20Swarm-Zero%20External%20Deps-a78bfa?style=flat-square)](swarm/)

**English** | [简体中文](README_ZH.md) | [Architecture Spec](ARCHITECTURE.md) | [Bot SDK Guide](SDK.md)

</div>

---

**SwanPit** couples a **microsecond C++20 perpetual futures exchange core** (single-writer, zero heap allocation, fixed-point integer math, $O(\log N)$ liquidation cascades) with **parameterized high-frequency C++ algorithmic muscle** and an **asynchronous LLM cognitive trading swarm** running under strict **Truman-Show epistemic isolation**.

Inject a breaking black-swan wire headline — or step onto the floor yourself as an anonymous whale — and watch liquidity evaporation, order-book vacuum, two-faced market manipulation, crowd contagion, sub-10μs guardrail escapes, and leveraged liquidation waterfalls emerge from first principles.

<p align="center">
  <img src="docs/studio_preview.png" alt="SwanPit Studio — Real-Time Black Swan Flash Crash & Replay Theatre" width="960" />
</p>

---

## Performance Benchmarks

<p align="center">
  <img src="docs/benchmarks.svg" alt="SwanPit C++20 Performance Benchmarks" width="920" />
</p>

Measured on Apple Silicon (`arm64`, Apple Clang 17 `-O3 -mcpu=native`, verified zero heap allocations via global `operator new` hook and clean under ASan + UBSan):

| Benchmark | Measured Result | Engineering Target |
| :--- | :--- | :--- |
| **Pure L3 OrderBook Matching** (1,000,000 orders) | **23.23M orders/sec** · p50 `37ns` · **p99 `49ns`** · p999 `175ns` | `> 3M/s`, `p99 < 1μs` |
| **Full Sequencer Hot Path** (Risk + Margin + L3 + STP + MarkPrice + LiqHeap) | **4.42M orders/sec** · p50 `227ns` · **p99 `386ns`** · p999 `708ns` | `> 3M/s`, `p99 < 1μs` |
| **Standing Guardrail Trigger-to-Exit** (1,000 trips) | **p50 `0.75μs`** · p95 `1.25μs` · **p99 `3.63μs`** | `< 10μs` |
| **POSIX Shared Memory Broadcast Ring** (500,000 msgs) | **93.39M msgs/sec** · avg **`10.71ns/msg`** | `< 2μs` |
| **Deterministic `.swanreplay` Replay** (`flash_crash_001.swanreplay`) | **2,107 commands in `2.06ms`** · 100% bit-for-bit FNV-64 match | 100% reproducible |

### Real-Market Microstructure Calibration (vs. Live Binance Crypto Perpetuals)

K-line candles in Live Theatre are never scripted — they emerge strictly from matched L3 `TradeEvent`s produced by de-biased elastic Avellaneda-Stoikov market makers, Rough-Vol Poisson retail flow, passive S/R liquidity walls, and stop-hunt sweeps calibrated against live Binance `BTCUSDT` / `ETHUSDT` / `SOLUSDT` stylized facts:

| Microstructure Stylized Fact | Real Binance (`BTC`/`ETH`/`SOL` 1m & 5m) | SwanPit Live Engine (1s / 5s) |
| :--- | :--- | :--- |
| **Median Spread / p95** | `0.1–2.0 bps` (mid-cap `2–4 bps`) | **`2.88 bps`** / `5.19 bps` |
| **Bar-to-Bar Open–Close Continuity (`med_gap`)** | `0.00 – 1.24 bps` | **`0.99 bps`** (1s) / **`0.95 bps`** (5s) |
| **Scale-Invariant Body/Range Ratio** | `0.46 – 0.58` (`~22%` doji / `50%` mid / `28%` strong) | **`0.45`** (1s) / **`0.57`** (5s, `22% / 49% / 30%`) |
| **Mean Upper / Lower Wick Ratio** | `0.24 / 0.24` | **`0.28 / 0.24`** (1s) / **`0.24 / 0.23`** (5s) |
| **Martingale Return Autocorr (`ret_ac1`) & `VR(4)/VR(10)`** | `-0.08 ~ +0.03` · `VR 0.85–1.08` | **`-0.05`** (5s) · **`VR 0.86 / 0.87`** |
| **Volatility Clustering (`\|ret\|_ac1`) & Vol–Range Corr** | `+0.09 ~ +0.21` · `+0.56 ~ +0.82` | **`+0.11`** · **`+0.63`** |
| **Same-Color Run Length (avg / max)** | `1.82 – 2.07` / `6–10` | **`2.07`** / **`10`** |

---

## Core Engineering Highlights

1. **True 4-Process Isolation**: `swanpit-exchange` (C++20), `swanpit-bots` (C++20), `swanpit-swarm` (Python `asyncio`), and **SwanPit Studio** (HTML5 Canvas) run as isolated OS processes communicating over a frozen 16-byte binary wire protocol ([proto/wire.hpp](proto/wire.hpp)) via Unix Domain Socket + zero-copy POSIX SHM (with loopback TCP fallback). `SIGKILL`ing the Python LLM swarm never disturbs the C++ exchange.
2. **Cognitive Brain + Microsecond Muscle (`Standing Guardrails`)**: Slow LLM desks (`100ms–2s`) never try to tick-trade directly. Instead, they arm `<10μs` local exchange guardrails (`stop_loss_tick`, `panic_drop_bps_1s`, `pull_if_spread_bps_gt`) inside the C++ hot path and hot-switch `bots_cpp` Avellaneda-Stoikov market-making regimes (`NORMAL` → `DEFENSIVE_WIDEN` → `PULL_ALL_BIDS` → `PULL_ALL`) via `UpdateMMParamsReq`.
3. **4-Layer Truman-Show Epistemic Isolation**:
   - **Zero Meta-Framing**: Audited prompts ban "simulation / experiment / god console / SwanPit" vocabulary.
   - **Anonymized Cold Wires + Ambient Noise**: God-console shocks strip meta tags and mix indistinguishably with routine neutral financial bulletins.
   - **Private `thought` vs Public `social_post` Split**: Enables authentic **two-faced deception** (e.g., `Whale-Predator` privately dumping into retail bids while publicly posting bullish reassurance).
   - **Information Channel Tiering**: Tier 1 desks (`News-Arb`, `MM-Chief`, `Whale-Predator`, `Contrarian-Fund`) receive direct wires (`0–600ms`); Tier 2 (`Panic-KOL`) receives delayed wires (`2.2s`) and amplifies floor panic; Tier 3 (`Degen-15x`) has **zero direct wire** and must infer crashes from order-book evaporation and Market Square chat.
4. **Binance-Calibrated Endogenous Microstructure + Historical Black Swan Arena (Scheme B)**:
   - **Live Theatre**: Zero scripted price manipulation — K-line candles emerge strictly from matched `TradeEvent`s driven by **non-crossing de-biased elastic Avellaneda-Stoikov market makers** (`MM-1` + deeper passive cushion `MM-2`), **Rough-Vol Poisson self-exciting retail flow** with short-covering pullbacks & stop-hunt liquidity sweeps, **passive support/resistance limit walls**, and momentum chasers, backed by exact $O(\log N)$ indexed liquidation heaps and an Infinite Backstop Pool.
   - **Historical Black Swan Arena (Scheme B)**: Replay 5 archived real-market 5-minute crises (`2020-03-12`, `2022 LUNA`, `2022 FTX`, `2023 SVB/USDC`, `2025-10-11`) normalized to a blind `$10,000` opening price with Truman-anonymized wires, adaptive crisis slow-mo, forkable parallel universes (`0%` anchor), full cross-scenario session resets, and Crash Autopsy identity reveals.
5. **Per-Account Isolated Broker API (`/v1/*`) & Visual 2-Level AI Squad Studio**:
   - Both built-in desks and external AI/MCP bots authenticate through per-account Bearer tokens (`/v1/*`) enforcing anti-spoof account binding, physical Tier 3 wire blocking (`403`), Tier 2 wire delay, and MM RBAC.
   - Configure API Keys (`DeepSeek`, `OpenAI`, `Gemini`, `Claude`, `Ollama`, or free `Demo`) and multi-bot AI squads visually in Studio with live model provider pills (`DS` / `GPT` / `CLAUDE` / `GEMINI` / `DEMO`), optional git-ignored local disk persistence (`config/local/ai_studio_vault.json`, `0600`), and independent per-bot budget caps (default `¥20 RMB` / `~$2.78 USD` per bot).
6. **Whale Pro Desk, Wire Director & Interactive Desk Inspector**:
   - **Whale Pro Desk**: Anonymous human-whale execution with custom sizing, live position/PnL chip, multi-wave `Flatten`, `Cancel`, 8s `TWAP` slicing, and one-click `Pump→Dump` / `Dump→Pump` Bart manipulation combos.
   - **Wire Director**: 5 multi-stage concurrent Black Swan arcs (including `Fake Hack Rumor → Denial Whipsaw` & `SEC Lawsuit`), 8 single-shot macro/on-chain shocks, `Random` trigger, Auto/Manual arc pacing, and hot-adjustable ambient catalyst cadence.
   - **Clickable Desk Inspector & Engine Pools**: Switch Leaderboard between **`AI DESKS`** and **`POOLS`** (`MM-2`, Retail Crowd, Arb/Walls, Momentum, Human Whale); click any desk or bot handle (keyed DOM reconciliation with hover order-lock for 100% first-click reliability) to inspect its live **Equity Curve**, win rate, profit factor, max drawdown, volume, fills, private thoughts, and floor posts; filter Market Square & Inner Monologue by bot.
7. **Three-Mode Virtual Clock, 6.5h Lossless K-Line & Dual Hardware Profiles**:
   - `REALTIME_THEATRE`, `ELASTIC_BARRIER` (Bullet Time fair model benchmarking), and bit-for-bit `DETERMINISTIC_REPLAY` with TradingView-style zoom/pan K-Lines (2-tier 6.5-hour rolling history immune to 100k+ fill rates, decluttered outside-wick stop-loss pins), Cumulative Depth Curve + Heatmap, and live EN / 中文 switching.
   - `--eco --profile theatre` (default): `<5%` CPU, `~30 MB` exchange RAM on any 8 GB laptop; `--busy-spin --profile bench`: `1,048,576` pre-allocated order slab (64 MB) for low-latency benchmarking.

---

## System Architecture

```text
┌─────────────────────────────────────────────────────────────────────────┐
│ Process 4: SwanPit Studio (Browser / HiDPI Canvas 2D / EN & 中文 UI)    │
│  6.5h Zoom/Pan K-Line · Depth Curve & Heatmap · Clickable Desk Curves   │
│  Wire Director · Whale Pro Desk (TWAP/Bart) · Historical · AI Vault     │
└────────────────────────────────────▲────────────────────────────────────┘
                                     │ Auth-Hardened HTTP + WS (:8765)
┌────────────────────────────────────┴────────────────────────────────────┐
│ Process 3: swanpit-swarm (Zero-Dep Python asyncio Runtime & Broker API) │
│  Per-Account Broker (/v1/*) · Event & Elastic-Barrier Scheduler         │
│  Historical Arena Runner (Scheme B) · Local 0600 AI Studio Vault        │
│  Multi-LLM Router (DeepSeek/OpenAI/Gemini/Claude/Ollama/--demo)         │
│  Market Square Contagion Bus · MM Evolution (SLA) · Crash Autopsy       │
└──────────────┬─────────────────────────────────────────▲────────────────┘
               │ UDS / TCP Binary POD (proto/wire.hpp)   │ POSIX SHM Ring
┌──────────────┼─────────────────────────────────────────┼────────────────┐
│ Process 2: swanpit-bots (C++20 Fast Algorithmic Muscle)│                │
│  Avellaneda-Stoikov MM (Toxicity Pull + SLA) · Hawkes Flow · Scheme B   │
└──────────────┬─────────────────────────────────────────▲────────────────┘
               │ UDS Binary Orders                       │ Zero-Copy SHM
┌──────────────▼─────────────────────────────────────────┴────────────────┐
│ Process 1: swanpit-exchange (C++20 Standalone Perpetual Exchange)       │
│  Single-Writer Hot Path: Zero-Alloc L3 Book · STP · Fixed-Point Risk    │
│  Standing Guardrails (<10μs) · O(log N) Liq Heaps · Backstop · WAL      │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## Quick Start (Zero API Key, Zero `pip` / `npm` Install)

### 1. Launch Full 4-Process Live Theatre (`--demo` offline cognitive engine)

```bash
git clone https://github.com/mcalso/SwanPit.git
cd SwanPit
./scripts/run_demo.sh
```

Open **`http://127.0.0.1:8765`** in your browser. Direct concurrent multi-stage Black Swan arcs (`Fake Hack Rumor`, `Custodian Halt`, `Stablecoin Depeg`, `Bridge Exploit`, `SEC Lawsuit`) or fire `RANDOM` shocks, execute anonymous Human Whale tactics (`TWAP`, `DUMP` / `PUMP`, `Pump→Dump` Bart combos, `Flatten`), click any desk in **`AI DESKS` / `POOLS`** to inspect its live Equity Curve & fills, switch to **HISTORICAL** to put your AI squad through real archived crises (312 / LUNA / FTX / USDC / 2025-10-11), add live LLM traders via **+ ADD AI**, and open the **Crash Autopsy Report**.

### 2. Watch Pre-Recorded Flash Crash Immediately (Offline `.swanreplay` Player)

```bash
./scripts/run_demo.sh --replay
```

Opens SwanPit Studio directly with `replays/samples/flash_crash_001.swanreplay` loaded (`206` fills, `100%` peak liquidity evaporation, `10` sub-10μs guardrail saves, `3` cascading liquidations, `$4,951` Backstop absorption, and Whale-Predator two-faced deception) — scrub freely across the timeline!

### 3. Run With Live LLMs (DeepSeek / OpenAI / Gemini / Claude / Local Ollama)

You can either add API Keys & AI squads visually inside Studio (**`+ ADD AI`**) or launch from CLI (independent per-bot hard budget cap defaults to `¥20 RMB` / `~$2.78 USD` per bot; typical 2-min DeepSeek crash costs `< $0.005`):

```bash
# DeepSeek
export DEEPSEEK_API_KEY="sk-..."
./scripts/run_demo.sh --provider deepseek --clock barrier

# Gemini Flash
export GEMINI_API_KEY="..."
./scripts/run_demo.sh --provider gemini --clock realtime

# 100% Local Offline Ollama (zero API cost)
./scripts/run_demo.sh --provider ollama --clock barrier
```

---

## Build, Test & Benchmark

```bash
# Build all C++20 release binaries (exchange, bots, tests, benchmarks)
make -j4

# Run C++20 test suite (28 tests incl. Zero-Alloc, margin/liq defenses, SHM, elastic MM & rough-vol bot tests)
make test

# Run full C++20 suite under AddressSanitizer + UndefinedBehaviorSanitizer (28/28 clean)
make test-asan

# Run C++20 performance benchmark suite
make bench

# Run Python security, Broker /v1/*, Historical Arena, Whale/Director, Canvas & replay tests (47 tests)
make test-phase2

# Verify bit-for-bit deterministic CLI replay
./build/swanpit-exchange --replay replays/samples/flash_crash_001.swanreplay
```

---

## Repository Structure

```text
SwanPit/
├── ARCHITECTURE.md            # System architecture specification
├── SDK.md                     # Community bot integration guide (C++/Python/Rust/Go & Broker /v1/*)
├── CMakeLists.txt / Makefile  # Zero-warning C++20 build configs
├── proto/wire.hpp             # Frozen 16B WireHeader & binary POD protocol
├── engine/                    # Process 1: swanpit-exchange (C++20)
│   ├── include/swanpit/       # types, spsc_ring, order_pool, order_book, risk_engine, telemetry, journal, sequencer, ipc_gateway
│   ├── src/main.cpp           # Standalone daemon & --replay CLI
│   ├── tests/test_main.cpp    # 28 unit, adversarial risk, SHM, elastic MM & rough-vol bot tests
│   └── benchmarks/            # Throughput & latency benchmark suite
├── bots_cpp/                  # Process 2: swanpit-bots (Elastic A-S MM, Rough-Vol Hawkes, Passive Walls, Scheme B Arb, Momentum)
├── swarm/                     # Process 3: swanpit-swarm (zero-dep Python asyncio runtime + Broker + WS server)
│   ├── client/                # Binary wire codec & UDS/TCP/SHM client
│   ├── personas/              # 6 tiered Truman-isolated desks + custom persona builder
│   ├── broker.py              # Per-account Bearer API_KEY isolated Broker gateway (/v1/*)
│   ├── historical.py          # Scheme B Historical Black Swan Arena driver & full session reset
│   ├── vault.py               # Git-ignored 0600 local API Key & AI Squad Vault
│   ├── isolation.py           # Fixed-point word-boundary EpistemicAuditor & NewsWireFormatter
│   ├── llm_router.py          # Multi-LLM router + calibrated atomic CostTracker + --demo engine
│   ├── social_bus.py          # Market Square sentiment contagion bus
│   ├── scheduler.py           # Event-driven & ELASTIC_BARRIER wakeup coordinator
│   ├── evolution.py           # Multi-round MM autonomous evolution (Markout + 80% SLA)
│   ├── replay_reader.py       # Binary .swanreplay + .swancog.jsonl timeline loader
│   ├── ws_server.py           # Origin/Token-hardened HTTP + RFC 6455 WebSocket gateway
│   └── tests/                 # 47 security, IPC, Broker, Historical Arena, Whale/Director, Canvas & replay tests
├── studio/                    # Process 4: SwanPit Studio bilingual (EN/ZH) HTML5 Canvas 2D terminal
├── scenarios/                 # 5 archived real 5m historical Black Swan crises (312/LUNA/FTX/USDC/2025-10-11)
├── scripts/                   # run_demo.sh, fetch_historical_scenarios.py, generate_sample_replay.py
├── docs/benchmarks.svg        # Measured performance visualization
└── replays/samples/           # Out-of-the-box pre-recorded flash crash replay
```

---

## License

MIT
