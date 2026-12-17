<div align="center">

# SwanPit（黑天鹅交易池）

**微秒级 C++20 永续合约交易所核心 × 高频算法肌肉 × 异步 LLM 认知博弈剧场**

[English](README.md) | **简体中文** | [系统架构规范](ARCHITECTURE.md) | [社区 Bot 接入指南](SDK.md)

</div>

---

**SwanPit（黑天鹅交易池）** 是一个面向微观市场结构与群体智能的高性能开源仿真平台：将 **微秒级、零堆分配、全定点数 C++20 永续合约交易所核心** 与 **参数化高频 C++ 做市肌肉 + 严格“楚门的世界”认知隔离下的异步 LLM 交易员群** 解耦连接。

你可以随时向池中注入黑天鹅财经电报，或亲自匿名化身为巨鲸砸盘/拉盘，实时观测 **做市商毒性撤单、盘口深度蒸发、口是心非博弈、市场广场恐慌传染、微秒级条件哨兵抢跑脱险与 $O(\log N)$ 杠杆连环强平瀑布** 如何从第一性原理自然涌现。

<p align="center">
  <img src="docs/studio_preview.png" alt="SwanPit Studio 实时黑天鹅闪崩剧场与回放终端" width="960" />
</p>

---

## 实测性能基准

<p align="center">
  <img src="docs/benchmarks.svg" alt="SwanPit C++20 Performance Benchmarks" width="920" />
</p>

本机 Apple Silicon（`arm64`，Apple Clang 17 `-O3 -mcpu=native`）实测，并经全局 `operator new` hook 验证热路径 **0 堆分配**、ASan + UBSan 全量零报错通过：

| 压测项 | 实测指标 | 工程验收目标 |
| :--- | :--- | :--- |
| **纯 L3 订单簿撮合**（100 万单） | **23.23M orders/sec** · p50 `37ns` · **p99 `49ns`** · p999 `175ns` | `> 3M/s`，`p99 < 1μs` |
| **全链路 Sequencer 热路径**（风控+保证金+L3+STP+标记价+强平堆） | **4.42M orders/sec** · p50 `227ns` · **p99 `386ns`** · p999 `708ns` | `> 3M/s`，`p99 < 1μs` |
| **微秒条件哨兵触发延迟**（Standing Guardrails，1,000 次） | **p50 `0.75μs`** · p95 `1.25μs` · **p99 `3.63μs`** | `< 10μs` |
| **POSIX 共享内存行情广播环**（50 万次收发） | **93.39M msgs/sec** · 平均 **`10.71ns/msg`** | `< 2μs` |
| **`.swanreplay` 离线确定性回放**（`flash_crash_001.swanreplay`） | **2,107 条指令耗时 `2.06ms`** · 64-bit 状态哈希 100% 一致 | 100% bit-for-bit 可复现 |

---

## 核心特性

1. **真·四进程隔离与标准二进制协议**：`swanpit-exchange`（C++20）、`swanpit-bots`（C++20）、`swanpit-swarm`（Python `asyncio`）与 **SwanPit Studio** 彻底进程解耦，统一通过冻结的 16 字节二进制帧协议（[proto/wire.hpp](proto/wire.hpp)）经 Unix Domain Socket + 零拷贝共享内存通信。强杀（`SIGKILL`）AI 进程绝不影响 C++ 交易所运行，社区可用 C++/Python/Rust/Go 自由接入参赛机器人（详见 [SDK.md](SDK.md)）。
2. **大脑定防线、肌肉微秒执行**：慢速 LLM 大脑（百毫秒～秒级）不直接微秒盯盘，而是在 C++ 交易所热路径预置 `<10μs` **条件哨兵单（Standing Guardrails）**，同时 `MM-Chief` 实时通过 `UpdateMMParamsReq` 热切 `bots_cpp` 的 Avellaneda-Stoikov 做市档位（`NORMAL` / `DEFENSIVE_WIDEN` / `PULL_ALL_BIDS` / `PULL_ALL` / `AGGRESSIVE_UNWIND`），并结合 80% 双边挂单 `Uptime SLA` 与 `1s/5s/15s` Markout 逆向选择亏损实现盘后多轮自主演化。
3. **楚门的世界 4 层认知隔离 + 信息分层**：
   - 提示词零元语境审计（严禁泄露“模拟/实验/上帝/SwanPit”等元词）；
   - 上帝黑天鹅与日常中性财经噪音经 `NewsWireFormatter` 同源匿名化为冷电报；
   - 私密内心独白（`thought`）与公开广场帖（`social_post`）物理隔离，原生涌现 **口是心非博弈**（如 `Whale-Predator` 嘴上喊抄底、手里砸盘）；
   - Tier 1（直连电报 `0–600ms`）/ Tier 2（`Panic-KOL` 延迟电报 + 广场放大器）/ Tier 3（`Degen-15x` 无直连电报，只能看盘口异动与广场帖子）。
4. **内生微结构剧场 + 历史黑天鹅大考（方案 B）**：
   - **实时剧场**：零脚本改价，K 线完全由真实 `TradeEvent` 内生聚合，搭配受广场情绪调制的 **Hawkes 自激背景散户流**、并发三阶段黑天鹅剧本（暂停提币/稳定币脱锚/跨链桥被盗）、`Cancel-Resting` 防自成交（STP）与 **限价保护 + 无限保险基金兜底** 的精确 $O(\log N)$ 连环强平瀑布。
   - **历史黑天鹅大考（方案 B）**：内置 5 场真实 5 分钟历史危机档案（`312` / `LUNA` / `FTX` / `SVB-USDC` / `2025-10-11`），统一盲测归一化至 `$10,000` 起跑、电报二次脱敏防大模型背题、暴跌自适应慢放、一键断开分叉平行宇宙、跨场次全量交易所与账户复位，并在《闪崩尸检报告》中揭晓真实历史身份。
5. **账户级 Broker 隔离网关（`/v1/*`）+ 二级可视化 AI 战队工作室**：
   - 所有内置席位与外部 AI/MCP 机器人统一经每账号独立 `Bearer API_KEY` 访问 `/v1/*` 网关，服务端强制防伪造账户、物理封禁 Tier 3 电报（`403`）、严守 Tier 2 延迟并限制做市控制面权限；
   - 前端弹窗内置二级菜单可视化管理 API Key（`DeepSeek` / `OpenAI` / `Gemini` / `Claude` / `Ollama` / 免费 `Demo`）与 AI 战队组，可选将配置按 `0600` 权限落盘至 `.gitignore` 保护的本地文件（`config/local/ai_studio_vault.json`），重启后一键上线整组 AI；单 Bot 独立预算上限默认 `¥20 RMB`（`~$2.78 USD`）。
6. **三模式虚拟时钟、中英双语交互式终端与双硬件档位**：支持 `REALTIME_THEATRE`、`ELASTIC_BARRIER`（子弹时间公平打榜）与 `DETERMINISTIC_REPLAY`；Studio 内置原生中英文一键切换、类 TradingView 滚轮定点缩放/拖拽 K 线及自适应低价坐标轴（LUNA `$1.00` 清晰可读）、累计深度曲线与热力图；默认 `--eco --profile theatre` 在普通 8 GB 笔记本上 CPU 占用 `<5%`、内存约 30 MB。

---

## 一键启动（零 API Key、零 `pip`/`npm` 依赖）

### 1. 启动完整 4 进程实时剧场（内置 `--demo` 离线认知引擎）

```bash
git clone https://github.com/mcalso/SwanPit.git
cd SwanPit
./scripts/run_demo.sh
```

浏览器打开 **`http://127.0.0.1:8765`** 即可进入 SwanPit Studio（支持右上角中/英切换）：可同时触发多阶段黑天鹅剧本、按下人类巨鲸砸盘/拉盘按钮（`砸盘 200` / `核弹砸 500` / `拉盘 200`）、切至 **历史大考** 让 AI 战队接受 312/LUNA/FTX/USDC/20251011 实战检验、点击 **`+ 加入 AI`** 可视化编排真实大模型战队，并一键导出《闪崩尸检报告》。

### 2. 直接播放预录闪崩案例（离线 `.swanreplay` 时间轴回放）

```bash
./scripts/run_demo.sh --replay
```

自动加载内置预录案例 `replays/samples/flash_crash_001.swanreplay`（206 笔成交、100% 峰值深度蒸发、10 次 `<10μs` 条件哨兵触发、3 账户连环爆仓、`$4,951` 保险基金吸收与巨鲸口是心非实录），支持时间轴任意拖拽与慢放。

### 3. 接入真实大模型（DeepSeek / OpenAI / Gemini / Claude / 本机 Ollama）

可直接在 Studio 页面点击 **`+ 加入 AI`** 可视化添加 API Key 并编排 AI 组（每 Bot 独立硬上限默认 `¥20 RMB`，单场 2 分钟 DeepSeek 估算花费 `< $0.005`），也可从命令行一键启动：

```bash
# DeepSeek
export DEEPSEEK_API_KEY="sk-..."
./scripts/run_demo.sh --provider deepseek --clock barrier

# 本机 100% 离线 Ollama（零费用）
./scripts/run_demo.sh --provider ollama --clock barrier
```

---

## 构建、测试与压测

```bash
make -j4          # 编译全部 C++20 Release 二进制
make test         # 运行 24 项 C++20 单测与风控/SHM/机器人集成测试（含零堆分配验证）
make test-asan    # ASan + UBSan 内存与未定义行为全量回归
make bench        # 运行 C++20 吞吐与微秒延迟压测套件
make test-phase2  # 运行 30 项 Python 安全、Broker /v1/*、历史大考、多进程 IPC 与回放测试
```

---

## 开源协议

MIT
