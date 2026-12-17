# SwanPit — System Architecture Specification (v0.4 Final)

> **SwanPit（黑天鹅交易池）** 是一个面向微观市场结构与群体智能的高性能开源仿真平台：将 **微秒级 C++20 永续合约交易所核心** 与 **参数化高频算法肌肉 + 异步 LLM 认知大脑** 解耦连接。你可以随时向池中注入黑天鹅新闻或巨鲸冲击，实时观测流动性抽干、盘口真空、情绪传染、多轮做市演化与连环强平瀑布如何从第一性原理发生。

---

## 1. 设计原则（Engineering Invariants）

1. **热路径零堆分配与确定性（Zero-Alloc, Deterministic Hot Path）**
   - 撮合引擎核心固定在单核单线程（Single-Writer Sequencer），热路径禁止动态内存分配（预分配 Arena / Object Pool）、禁止锁竞争、禁止浮点运算（全链路定点数整数算术）。
   - 给定同一份输入事件日志（`EventJournal`），撮合结果、账户状态、强平顺序必须 **100% bit-for-bit 可复现**。
2. **真·交易所进程隔离（True Process Isolation）**
   - `swanpit-exchange` 作为独立 C++20 进程运行，不嵌入任何 Python 解释器或业务逻辑。
   - 所有客户端——无论是高频 C++ 做市商、Python 异步 LLM 交易员群、Web 剧场前端，还是未来社区用 Rust/Go 编写的参赛机器人——**全部通过同一套标准二进制 IPC 网关接入**，遵守完全一致的撮合与风控规则。
3. **大脑定防线、肌肉微秒执行（Cognitive Brain + Microsecond Muscle）**
   - **快层（微秒～毫秒级，确定性）**：C++20 撮合引擎 + 杠杆强平引擎 + **微秒级条件哨兵单（Standing Guardrails）** + 参数化做市商引擎。
   - **慢层（百毫秒～秒级，异步认知）**：LLM 交易员群不直接微秒盯盘，而是负责解读黑天鹅语义、下发趋势单、动态切换做市控制面参数、预设止损/熔断哨兵线，并在盘后复盘迭代策略。
4. **楚门的世界认知隔离（Truman-Show Epistemic Isolation）**
   - 所有接入的 AI 交易员均在严格信息隔离下运行，**严禁泄露任何“模拟/实验/上帝注入/人类测试”元信息**；内部思考（`thought`）与外部发言（`social_post`）物理隔离，确保涌现出真实市场中的信息不对称与博弈行为。
5. **原生可录像与可回放（Replay-First Design）**
   - 每一笔进出交易所的指令、成交、强平、哨兵触发与新闻冲击均落盘至 Append-Only 二进制日志（`.swanreplay`），原生支持离线微结构复盘、Benchmark 压测与前端时间轴拖拽回放。

---

## 2. 系统拓扑与进程架构

```text
┌───────────────────────────────────────────────────────────────────────────┐
│ Process 4: SwanPit Studio (Browser / HiDPI HTML5 Canvas 2D / EN & 中文)   │
│  • 交互式 K 线 + 成交带 + L2 累计深度曲线/热力图 + 点差/OBI/爆仓仪表盘      │
│  • 楚门双视角（市场广场 vs 私密独白）+ PnL/存活天梯 + 二级可视化 AI 战队窗  │
│  • 三模式切换：实时黑天鹅多阶段剧本 / 历史黑天鹅大考(方案B) / 录像时间轴回放 │
└─────────────────────────────────────▲─────────────────────────────────────┘
                                      │ 同源鉴权 HTTP + WS (25Hz 节流, :8765)
┌─────────────────────────────────────┴─────────────────────────────────────┐
│ Process 3: swanpit-swarm (Python asyncio Runtime + Broker /v1/* + Vault)  │
│  • Per-Account Broker API Gateway (/v1/* Bearer 鉴权隔离，零上帝视角权限)   │
│  • Event & Elastic-Barrier Scheduler + Historical Arena Runner (方案 B)    │
│  • Multi-LLM Router (DeepSeek/OpenAI/Gemini/Claude/Ollama/--demo) + 预算锁 │
│  • Two-Level AI Studio Vault (config/local/ai_studio_vault.json, 0600)    │
│  • Market Square 情绪传染总线 + Crash Autopsy 复盘报告 + 认知侧车落盘      │
└───────────────┬─────────────────────────────────────────▲─────────────────┘
                │ Unix Domain Socket (Binary POD Orders)  │ SHM RingBuffer / UDS
                │                                         │ (Market Data & Fills)
┌───────────────┼─────────────────────────────────────────┼─────────────────┐
│ Process 2: swanpit-bots (C++20 Fast Algorithmic Clients)│                 │
│  • Avellaneda-Stoikov MM (防交叉 PostOnly / 毒性撤单 / SLA / 低价深度缩放) │
│  • Hawkes 自激散户流 + Scheme B 套利/均值回归 + 动量追击 (全时钟暂停/复位同步)│
└───────────────┬─────────────────────────────────────────▲─────────────────┘
                │ UDS / TCP Binary Orders                 │ Zero-Copy POSIX SHM (0600)
┌───────────────▼─────────────────────────────────────────┴─────────────────┐
│ Process 1: swanpit-exchange (C++20 Standalone Perpetual Exchange Daemon)  │
│  ┌─────────────────────────────────────────────────────────────────────┐  │
│  │ Hot-Path Sequencer Thread (Single-Writer, Lock-Free, Zero-Alloc)    │  │
│  │  1. Ingress Sequencer (monotonic seq_no, sim_ts_ns, ElasticBarrier) │  │
│  │  2. Pre-Trade Risk, Checked Notional & ReduceOnly Cap Enforcement   │  │
│  │  3. L3 Price-Time Priority Book (Dynamic Window Re-Anchor + STP)    │  │
│  │  4. Mark Price + Chained Guardrails + Exact O(log N) Liq Cascade    │  │
│  └───────────────┬─────────────────────────────────────┬───────────────┘  │
│                  │ SPSC RingBuffer                     │ SPSC RingBuffer  │
│  ┌───────────────▼────────────────┐   ┌────────────────▼───────────────┐  │
│  │ Gateway I/O Thread (epoll/kqueue)│  │ Async Journal Thread (WAL)    │  │
│  │ • UDS/TCP Binary Frame Server   │  │ • Append-only .swanreplay file │  │
│  │ • Atomic Seqlock SHM Broadcast  │  │ • Zero blocking on hot path    │  │
│  └────────────────────────────────┘   └────────────────────────────────┘  │
└───────────────────────────────────────────────────────────────────────────┘
```

### 线程与进程职责边界
- **`swanpit-exchange` 内部仅 3 类线程**：
  1. **Sequencer / Matching Thread（热路径唯一写者）**：从无锁队列拉取命令 → 校验保证金与名义金额溢出 → 撮合 → 更新仓位与标记价 → 检查并级联触发条件哨兵与强平 → 向广播队列与日志队列推事件。**全程零系统调用、零互斥锁、零堆分配**。
  2. **Gateway I/O Thread（网络/IPC 边界）**：负责 `kqueue`（macOS）/ `epoll`（Linux）多路复用管理 Unix Domain Socket / 回环 TCP 连接、二进制帧与 `rx_buf` 上限校验、将指令写入 Ingress SPSC 队列，并将 Egress 事件写入原子 Seqlock Shared Memory 广播环与 UDS 订阅连接。
  3. **Journal Writer Thread（异步落盘）**：批量消费二进制事件队列，顺序写入未压缩定长帧 `.swanreplay` 录像文件（支持 100% bit-for-bit 确定性回放）。

---

## 3. 核心数据结构与内存布局（C++20 POD）

### 3.1 定点数算术规范（严禁浮点误差）
所有价格、数量、资金与保证金在引擎内部全部使用定点数整数表示：
- `PriceTick = int64_t`：最小价格变动单位（例：`PRICE_SCALE = 100`，`1000000` 表示 `$10,000.00`）。
- `QtyLot = int64_t`：最小合约数量单位（例：`QTY_SCALE = 1000`，`1000` 表示 `1.000` 张合约）。
- `QuoteAmount = int64_t`：以最小计价单位存储的保证金与 PnL（中间乘除统一使用 `__int128` 防止溢出，再确定性向不利方向取整）。

### 3.2 L3 订单簿与内存池
```cpp
using OrderId   = uint64_t;
using AccountId = uint32_t;
using SeqNo     = uint64_t;
using SimTimeNs = uint64_t;

enum class Side : uint8_t { Buy = 0, Sell = 1 };

enum class OrderType : uint8_t {
  Limit = 0,
  Market = 1,
  LiquidationMarket = 2, // 系统强平单，绕过普通开仓保证金检查
};

enum class TimeInForce : uint8_t {
  GTC = 0,
  IOC = 1,
  FOK = 2,
  PostOnly = 3,
};

struct alignas(64) OrderNode {
  OrderId     order_id;
  AccountId   account_id;
  PriceTick   price;
  QtyLot      orig_qty;
  QtyLot      leaves_qty;
  SimTimeNs   timestamp_ns;
  uint32_t    prev_idx;      // ObjectPool 侵入式链表下标（替代指针，更省缓存）
  uint32_t    next_idx;
  uint32_t    level_idx;     // 所属 PriceLevel 下标，实现 O(1) 撤单
  Side        side;
  OrderType   type;
  TimeInForce tif;
  uint8_t     flags;         // bit0: reduce_only, bit1: is_active
};
```
- **ObjectPool（分档位预分配 Slab）**：按 `--profile` 在启动时一次性预分配（默认剧场档 `theatre` 预分配 `65,536` 个 `OrderNode` 仅占 **4 MB**；压测档 `bench` 预分配 `1,048,576` 个占 **64 MB**），空闲链表 `O(1)` 分配与回收。
- **索引结构**：
  - `OrderIndex`：开放寻址扁平哈希表（`OrderId -> pool_idx`），`O(1)` 定位任意在途订单实现 `O(1)` 撤单/改单。
  - **价格档位管理**：活跃价格窗口使用定长环形/偏移数组（围绕参考价覆盖 ±20% 极速 `O(1)` 索引 + 64-bit Bitset 快速查找 `BestBid / BestAsk`），超出活跃窗口的极端挂单自动落入备用有序溢出表（保证即使发生极端闪崩也不会越界崩溃）。
- **热路径内置 STP（Self-Trade Prevention，防自成交）**：
  - 撮合循环内只需一行 `maker.account_id == taker.account_id` 判定，默认策略为 **`Cancel-Resting`（撤销旧挂单、保留新单继续撮合）**，零性能开销即可彻底杜绝做市商高频改价时自成交污染 K 线与白交手续费。

---

## 4. 永续合约机制、费率、连环强平与历史大考双模价格体系

- **实时剧场模式（Live Theatre）**：零外部预言机与资金费率，价格 100% 由本盘口真实供需内生形成；
- **历史黑天鹅大考模式（Historical Arena · 方案 B）**：加载本地归档的真实 5 分钟历史危机 K 线（`scenarios/crisis_*.json`，起始价统一归一化至 `$10,000` 并经楚门盲测脱敏），通过 `SetExternalIndexReq (0x0112)` 向 `bots_cpp` 做市商与套利者注入外部现货锚定参考价，同时保留完全内生的永续撮合、AI 踩踏引发的真实基差插针、连环强平，以及随时一键断开锚定分叉出平行宇宙（Fork Universe）与切场全量 Session Reset。

### 4.1 账户、仓位与 Maker/Taker 费率（Cross-Margin）
每个 `AccountId` 维护：
- `wallet_balance`（已实现权益，含手续费与返佣结算）
- `position_qty`（带符号净持仓：`>0` 多头，`<0` 空头）
- `entry_notional`（持仓名义成本，用于精确计算未实现盈亏）
- `open_order_margin`（挂单占用初始保证金）
- `max_leverage`（按角色配置：例如散户赌徒 `10x–25x`，做市商 `5x`，巨鲸 `3x–5x`）
- `imr`（初始保证金率 `1 / leverage`）与 `mmr`（维持保证金率，默认 `0.5%`～`2%`）
- **真实费率结构（定点数基点结算）**：默认 **Maker 返佣 `-0.5 bps` / Taker 收费 `+4.0 bps`**（按账户可配置档位），确保做市商有真实的点差+返佣盈利来源、Taker 有真实的吃单成本。

### 4.2 内生标记价格（Endogenous Mark Price）
不依赖外部指数，完全基于本盘口计算（既防单笔微针误杀，又允许真实大单扫穿推动强平）：
- `mid_price = (best_bid + best_ask) / 2`（单边盘口真空时退化为 `last_trade`）
- `impact_mid`：按固定名义金额计算的加权盘口中价
- `mark_price`：`EMA(median(best_bid, best_ask, impact_mid))`（极轻量定点数指数平滑）。

### 4.3 `O(log N)` 连环强平瀑布与无限保险基金兜底（极简防死锁规则）
**绝不在每次成交后全量扫描所有账户！** 引擎维护两个按强平触发价排序的索引堆：
- `long_liq_heap`（大顶堆：强平价最高的多头在堆顶，最先爆仓）
- `short_liq_heap`（小顶堆：强平价最低的空头在堆顶，最先爆仓）

每次撮合后若 `mark_price` 变化，立即进入确定性强平循环（**不做复杂 ADL，采用“限价保护 + 无限保险基金兜底”彻底杜绝零深度死锁与 0 价崩溃**）：
```text
while (top_account_triggered(mark_price) && cascade_depth < MAX_CASCADE_DEPTH):
  1. 撤销该账户全部未成交挂单（进一步抽干盘口流动性！）
  2. 重算保证金：若撤单释放风险后仍低于维持保证金，则确认强平
  3. 计算强平保护限价 liq_limit_price = clamp(bankruptcy_price, mark_price * (1 ± MAX_LIQ_SLIPPAGE))
  4. 注入带限价保护的 Liquidation IOC 订单扫盘口，产生真实成交与价格冲击
  5. 若遇盘口真空未能全部成交：剩余穿仓仓位按 liq_limit_price 直接由无限保险基金（BackstopPool）一次性吸收平仓，累加记录 backstop_loss_quote
  6. 账户余额清零并标记 ELIMINATED，广播 LiquidationEvent（触发下游恐慌与 UI 红色爆仓播报！）
```
> **设计亮点**：规则极简（约 30 行 C++ 状态机、绝无死循环），既真实演化出**巨鲸砸盘 → 做市商毒性撤单 → 强平单扫穿盘口 → 连环强平瀑布**，又能在前端实时展示**“本次闪崩击穿了多少保险基金”**。

### 4.4 一等公民微结构遥测（Markout & Liquidity Metrics）
引擎与统计层原生输出以下专业微观指标（供 AI 做市商盘后演化、前端监控与《闪崩尸检报告》使用）：
- **Markout PnL（`1s / 5s / 15s`）**：记录做市商每笔被动成交后 `1s / 5s / 15s` 的价格偏离，精确量化逆向选择亏损（Adverse Selection Loss）；
- **Liquidity Evaporation %**：前 5 档盘口总深度相对 30 秒基线的瞬时蒸发比例；
- **OFI（Order Flow Imbalance）**：短窗口主买/主卖不平衡毒性指标；
- **Backstop Absorption**：无限保险基金累计吸收的穿仓名义金额。

### 4.5 内生 K 线形成、资金盘缩放与情绪偏斜背景流
- **铁律（零作弊改价）**：K 线 100% 由 `swanpit-exchange` 实际撮合产生的 `TradeEvent`（OHLCV）内生聚合，引擎中**不存在任何直接修改价格的“上帝改价代码”**。
- **平静期默认 K 线的 3 股驱动力量**（由 `bots_cpp` 轻量维持）：
  1. **做市商铺盘**：按库存偏斜围绕中间价提供多层限价深度与正常点差；
  2. **Hawkes 自激噪音吃单流**：替代纯泊松白噪音，天然呈现“成交聚集效应”（单笔成交短暂提高后续到达率），在平静期 50/50 买卖概率下自然画出带影线与放量的真实 K 线；
  3. **温和均值回归流**：小额吸收偶发极端噪音插针，避免无事件时价格漫无目的漂飞。
- **中型盘口缩放与“沉默大多数”情绪调制（解决 AI 资金占比过小问题）**：
  - 全池标定为高活性中型永续盘口：常规前 10 档单边总深度约 **\$1M ～ \$2M**（AI 托管的主力做市商掌控 50%+ 深度，单个 AI 巨鲸或高杠杆散户集群本身即具备直接撬动盘口的真实定价权）；
  - `bots_cpp` 背景 Hawkes 散户流实时接收 `Market Square` 汇总的情绪分 `square_sentiment ∈ [-1, +1]`（经 `UpdateCrowdSentimentReq` 下发）：情绪中性时买卖比 `50/50`，当广场爆发群体恐慌（如 `< -0.8`）时，背景流到达频率放大且买卖比动态偏斜至 `15/85`，代表广场外成千上万“沉默散户”的集体抛压。
- **黑天鹅事件 100% 内生传导链**：
  `黑天鹅电报（纯文本）→ Tier 1 AI 抢跑 + MM-Chief 切防御撤深度 → 巨鲸顺势砸穿支撑 + 条件哨兵 <10μs 砍仓 → Tier 2/3 情绪传染 + 沉默大多数流偏斜 → 强平瀑布（穿仓由无限保险基金吸收）→ 逆向抄底基金拉出长下影`。（若 AI 群判定为假利空而集体抄底，则反手逼空——纯涌现、无剧本。）

---

## 5. 二进制 IPC 协议与 Shared Memory 规范

### 5.1 为什么采用“双通道 IPC”？
| 通道 | 传输介质 | 用途 | 目标延迟 |
| :--- | :--- | :--- | :--- |
| **Order / Control Ingress** | Unix Domain Socket（`/tmp/swanpit/exchange.sock`）+ 可选 SHM SPSC 通道 | 下单、撤单、改单、注入黑天鹅新闻、时钟控制、人类巨鲸干预 | `< 15μs`（UDS）/ `< 1μs`（SHM） |
| **Market Data Egress** | POSIX Shared Memory 广播环（`/swanpit_md_ring`）+ UDS Pub/Sub 镜像 | 逐笔成交、L2 增量/快照、标记价、强平事件、新闻广播 | `< 2μs`（SHM 无锁读） |

- **对高频 C++ 客户端（`swanpit-bots`）**：macOS / Linux 默认直接 `mmap` 共享内存行情环，零拷贝轮询/自适应休眠读取 L2/成交，通过二进制帧发送报价/撤单。
- **对 Python / Rust / Go / 社区参赛 Bot 与 Windows 兼容**：抽象极薄一层 `Transport` 接口——macOS/Linux 默认走 Unix Domain Socket，同时保留本地回环 TCP（`127.0.0.1`）回退通道，确保 Windows 用户与外部多语言 Bot 均能按公开 `proto/wire.hpp` 零痛苦接入。

### 5.2 统一二进制帧头（16 Bytes，小端序）
```cpp
#pragma pack(push, 1)
struct WireHeader {
  uint32_t magic;       // 0x5357414E ("SWAN")
  uint16_t version;     // 0x0001
  uint16_t msg_type;    // 见下方消息枚举
  uint32_t payload_len; // 紧随其后的 POD 字节数
  uint32_t crc32;       // 0 表示本地可信跳过，非 0 时校验
};
#pragma pack(pop)
```

**核心消息类型（冻结列表）**：
- **Client → Exchange（0x01xx）**：
  - `0x0101 NewOrderReq`（`client_order_id, account_id, side, order_type, tif, price, qty, flags`）
  - `0x0102 CancelOrderReq`（`account_id, order_id`）
  - `0x0103 BatchCancelReq`（做市商一键全撤，单帧完成瞬间抽干流动性！）
  - `0x0104 ModifyOrderReq`
  - `0x0105 SetGuardrailReq`（**微秒级条件哨兵单**：为指定账户注册交易所本地止损/熔断规则：`stop_loss_tick`, `panic_drop_bps_1s`, `pull_if_spread_bps_gt`, `exit_ratio`）
  - `0x0106 UpdateMMParamsReq`（**做市控制面热更新**：供 AI 做市主管实时切换 `bots_cpp` 做市引擎档位与参数：`regime_mode`, `spread_mult`, `gamma`, `depth_scale`, `toxicity_threshold`）
  - `0x0107 UpdateCrowdSentimentReq`（`swanpit-swarm` 周期性将广场综合情绪 `square_sentiment` 同步给 `bots_cpp` 调制 Hawkes 背景散户流偏斜）
  - `0x0110 InjectShockReq`（上帝视角注入黑天鹅新闻：`shock_id, headline_utf8`——**严禁携带上帝元标签下发给交易员**）
  - `0x0111 ClockControlReq`（暂停、恢复、倍速调节、切换弹性子弹时间、全量重置模拟）
  - `0x0112 SetExternalIndexReq`（历史黑天鹅大考方案 B 外部现货锚定价与权重配置）
- **Exchange → Client（0x02xx）**：
  - `0x0201 OrderAck` / `0x0202 OrderReject`
  - `0x0203 TradeEvent`（`seq_no, sim_ts_ns, trade_id, price, qty, maker_acct, taker_acct, aggressor_side`）
  - `0x0204 BookL2Snapshot`（前 20 档买卖价量 + `spread_bps` + `obi` + `mark_price`）
  - `0x0205 LiquidationEvent`（`account_id, side, qty, exec_price, loss_quote, is_bankrupt`）
  - `0x0206 AccountStateEvent`（持仓、已实现/未实现 PnL、强平价更新）
  - `0x0207 ShockBroadcast`（仅携带标准化财经电报正文与 `sim_ts_ns`，与日常噪音新闻同源同格式广播）
  - `0x0208 GuardrailTriggeredEvent`（C++ 条件哨兵在 `< 10μs` 内完成砍仓/撤单后，异步回传给对应 AI 大脑复盘）
  - `0x0209 TelemetryEvent` / `0x020A MMParamsBroadcast` / `0x020B CrowdSentimentBroadcast` / `0x020C ClockStateEvent` / `0x020D ExternalIndexBroadcast`

---

## 6. 虚拟时钟与确定性录像格式（`.swanreplay`）

### 6.1 三模式虚拟时钟（解决实时剧场 vs LLM 推理延迟矛盾）
1. **`REALTIME_THEATRE`（实时剧场模式，默认）**：
   - 交易所维护单调虚拟时钟 `sim_ts_ns`，支持 `0.5x / 1x / 2x / 5x` 实时推进；
   - LLM 交易员在独立进程异步推理，自然保留真实决策延迟（`decision_latency_ms`），逼真呈现“慢速认知大脑 vs 毫秒级高频做市商”的逆向选择与延迟套利；同时依赖 **微秒级条件哨兵（7.3 节）** 保障 AI 的瞬间风控砍仓能力。
2. **`ELASTIC_BARRIER`（子弹时间 / 弹性仿真时钟，多模型公平竞技与科研模式）**：
   - 正常微结构阶段全速推进 `sim_ts_ns`；一旦触发重大事件并唤醒一批 LLM 交易员，时钟立即进入短暂“子弹时间”（暂停推进 `sim_ts_ns`，通过 Barrier 等待所有被唤醒的 AI 返回决策），再按角色设定的拟真延迟（例如统一 `100ms` 或角色固有延迟）将订单有序注入 Sequencer。
   - **价值**：彻底消除不同大模型 API 网络抖动与推理耗时差异带来的不公平，使 DeepSeek / Gemini / Claude 能在同一微观起跑线上公平打榜。
3. **`DETERMINISTIC_REPLAY`（确定性回放模式）**：
   - `swanpit-exchange --replay crash_001.swanreplay` 关闭外部下单入口，直接从 `.swanreplay` 文件读取序列化事件流，**100% 确定性重演**撮合、盘口深度、强平瀑布与 AI 广场独白，前端支持时间轴拖拽与慢放。

### 6.2 `.swanreplay` 文件结构
- **File Header（64 Bytes）**：魔数 `SWANRPL1`、版本号、初始配置哈希、随机种子、合约规格（tick/lot/MMR）。
- **Record Stream**：`[uint64_t seq_no][uint64_t sim_ts_ns][uint16_t record_type][uint32_t len][payload]`
  - 同时记录交易所微结构事件（Order/Trade/Liq/BookCheckpoint）与认知层事件（`AgentThought`、`MarketSquarePost`、`ShockEvent`），确保一份单文件即可完整复现整场闪崩剧场！

---

## 7. 双层做市商、认知隔离与微秒级风控哨兵

### 7.1 双层做市商架构（C++ 肌肉 + AI 大脑与多轮自主演化）
做市商**不是写死的静态脚本**，而是拆分为“高频执行肌肉 + AI 风控大脑 + 盘后演化闭环”：

1. **热路径执行肌肉（`bots_cpp` 参数化做市引擎）**：
   - 基于库存偏斜定价：$r = m - \gamma \cdot q \cdot \sigma^2$，叠加实时 OFI 毒性流监测与波动率撤单；
   - 暴露完整运行时控制面参数（可通过 `UpdateMMParamsReq` 热更新，零重启）：
     - `regime_mode`：`NORMAL` / `DEFENSIVE_WIDEN` / `PULL_ALL_BIDS` / `PULL_ALL` / `AGGRESSIVE_UNWIND`
     - `base_spread_bps`、`spread_mult`、`inventory_skew_gamma`、`depth_scale`、`toxicity_threshold`
2. **盘中 AI 做市主管（`MM-Chief`）**：
   - 不直接一笔笔手敲限价单，而是监听新闻电报、广场恐慌度与自身库存/逆向选择亏损，实时向其名下的 C++ 做市引擎下发控制面切换指令（如嗅到毒性流或黑天鹅瞬间切至 `DEFENSIVE_WIDEN` 或 `PULL_ALL_BIDS`）。
3. **盘后多回合自主迭代 + 做市义务约束（Multi-Round Evolution & Uptime SLA）**：
   - **防“躺平不挂单”考核（MM Obligation SLA）**：做市商账户在常规波动期必须维持 **双边在线挂单率 ≥ 80% 且点差 ≤ 上限**；不达标将取消本轮 Maker 返佣并计入考核罚分，逼迫 AI 做市商在“必须挂单赚返佣”与“嗅到毒性流毫秒级撤单”之间走真实钢丝；
   - **基于 Markout 的策略演化**：每场演习结束后，将总 PnL、Maker 返佣收入、**`1s / 5s / 15s` Markout 逆向选择亏损**、Uptime SLA 达标率与库存最大回撤喂回 AI 做市主管，由其自主修订下一轮参数（`mm_gen_01.json` → `mm_gen_10.json`），支持多轮对比与多模型同盘口做市 PK。
4. **基础背景流**：除做市商外，`bots_cpp` 同时提供轻量趋势/止损集群与泊松噪音流，维持市场常态呼吸。

### 7.2 楚门的世界 4 层认知隔离规范（Epistemic Isolation）
为了确保 LLM 交易员展现真实博弈与恐慌涌现、而非“配合测试者演戏”，强制执行 4 层隔离：

1. **零元语境 System Prompt（No Meta-Framing）**：
   - **严禁**在任何交易员提示词中出现“模拟器、实验、测试、角色扮演、注入黑天鹅、SwanPit”等元词汇；
   - 提示词直接以真实自营交易台规范下发：明确资金规模、杠杆倍数、维持保证金率、穿仓永久停机规则，以及唯一评价目标（最终净值与存活率）。
2. **上帝操作与日常噪音同源匿名化（`NewsWireFormatter`）**：
   - 上帝控制台发出的 `InjectShockReq` 剥离全部元标签后，经 `NewsWireFormatter` 格式化为标准冷冰冰财经电报（`[HH:MM:SS UTC] [WIRE] ...`）；
   - 运行期间定时混入中性日常财经噪音（宏观数据预告、例行链上转账、常规研报摘要），使 AI 无法通过“突然来消息了=上帝要搞事”作弊预判；
   - 人类亲自下场下单进入 `swanpit-exchange` 后仅表现为普通匿名 `AccountId` 的正常订单流，AI 永远无法识别对手盘是否为人类。
3. **内心独白与公共广场物理隔离（Private vs Public Split）**：
   - 每个 Agent 输出的 `thought` 仅写入 `.swanreplay` 录像与 Studio 上帝视角面板，**严格禁止广播给任何其他 Agent**；
   - 其他 Agent 只能观测真实世界可见的两类信号：**公开盘口/成交带 + Market Square 公共帖子**——从而原生支持**“口是心非”博弈**（例如巨鲸 `thought` 为“拉高诱多后市价砸盘”，`social_post` 却高喊“利好落地马上起飞”）。
4. **不可逆生存压力（Real Liquidation Consequence）**：
   - 每次唤醒均回传账户真实净值、未实现盈亏、距强平价百分比与近期成交滑点；一旦触发强平，立即标记 `ELIMINATED` 永久禁言停机，无复活机制。
5. **信息渠道分层与传播延迟（Information Tiering，防克隆人同质化）**：
   - 不同角色拥有不同的信息入口权限与延迟，模拟真实市场的信息层级：
     - **Tier 1（直连电报，`0–1s`）**：`News-Arb`、`MM-Chief`、`Whale-Predator`、`Contrarian-Fund`；
     - **Tier 2（延迟电报 + 广场发声，`2–3s`）**：`Panic-KOL`（看到消息后加工情绪发布到市场广场）；
     - **Tier 3（无直连电报，仅看盘口异动 + 市场广场）**：`Degen-15x` 等高杠杆散户角色——只能从盘口跳水和 KOL 帖子里拼凑真相，彻底打破全员同毫秒同向砸盘的伪群体效应。

### 7.3 破解 LLM 延迟：微秒级条件哨兵（Standing Guardrails）与事件唤醒
1. **大脑定防线，肌肉微秒砍仓（Standing Guardrails）**：
   - LLM 交易员每次决策除下普通单外，均可同步提交/更新一条 `SetGuardrailReq` 驻留在 `swanpit-exchange` 热路径中（如 `stop_loss_tick`、`panic_drop_bps_1s`、`pull_if_spread_bps_gt`）；
   - 当闪崩骤起、盘口瞬间跳水时，**不等慢速 LLM 调 API，C++ 引擎在 `< 10μs` 内替该 AI 瞬间执行止损平仓或全撤挂单**，并异步推送 `GuardrailTriggeredEvent` 通知 LLM 大脑进行后续判断。
2. **事件驱动唤醒调度器（`swanpit-swarm`）**：
   - 每个角色带独立冷却期（cooldown）与唤醒条件：`WIRE_NEWS`、`PRICE_MOVE_PCT`、`LIQUIDATION_WAVE`、`GUARDRAIL_TRIGGERED`、`SOCIAL_SPIKE`、`DRAWDOWN_ALERT`；
   - 配合 6.1 节的 `ELASTIC_BARRIER` 模式，用户可自由在“拟真延迟剧场”与“零网络延迟公平打榜”之间切换。
3. **初始核心角色阵营**（支持 DeepSeek / Gemini / Claude / Ollama 混战 + 零 API Key 离线 `--demo` 模式）：
   - `MM-Chief`（做市商风控主管，操控 C++ 做市控制面并支持多轮演化）
   - `Whale-Predator`（猎杀巨鲸，专盯高杠杆强平集群，可口是心非喊单出货）
   - `Degen-15x`（高杠杆追涨赌徒）
   - `Panic-KOL`（市场广场意见领袖，放大情绪传染）
   - `Contrarian-Fund`（逆向抄底基金）
   - `News-Arb`（新闻事件抢跑量化）
4. **严格输出 Schema（防幻觉）**：
   ```json
   {
     "thought": "买一到买五深度瞬间蒸发 75%，做市商在跑，立刻市价减仓并收紧哨兵止损。",
     "social_post": "盘口深度不对劲，注意流动性风险。",
     "sentiment": -0.88,
     "action": {
       "type": "market",
       "side": "sell",
       "size_pct": 0.6,
       "price_offset_bps": 0
     },
     "guardrail": {
       "stop_loss_tick": 985000,
       "panic_drop_bps_1s": 80,
       "pull_if_spread_bps_gt": 25
     }
   }
   ```

---

## 8. 硬件门槛、资源预算与双运行档位

为避免把 HFT 机房的“单核 100% 忙等”带到普通用户笔记本上导致风扇啸叫，引擎原生提供**双运行档位**：

| 运行参数 | 默认定位 | 轮询策略 & 内存池 | 典型 CPU / 内存占用 |
| :--- | :--- | :--- | :--- |
| **`--eco --profile theatre`（默认）** | 普通笔记本 / 日常剧场演示 | 事件驱动 `kqueue/epoll` + 微秒退避休眠；预分配 `65,536` 订单槽（4 MB） | 交易所 `< 5%` CPU、~30 MB RAM；**4 进程总计 ~300–500 MB RAM、10%–20% CPU** |
| **`--busy-spin --profile bench`** | 性能压测 / 极限低延迟 Benchmark | 绑核无锁忙等轮询；预分配 `1,048,576` 订单槽（64 MB） | 单核满载，用于复现 `> 3M orders/sec, p99 < 1μs` 基准数据 |

- **云端 LLM API / 零 Key `--demo` 模式最低配置**：任意双核/4 核普通电脑、**8 GB 整机内存**、**无需独立显卡**、500 MB 硬盘即可丝滑运行。
- **100% 本机离线 Ollama 模式最低配置**：Apple Silicon **16 GB 统一内存** 或 **8 GB+ 显存独显**（建议同时活跃本地 LLM 角色 4–6 个，配合 `ELASTIC_BARRIER` 子弹时间模式运行）。

---

## 9. 仓库目录规划

```text
SwanPit/
├── ARCHITECTURE.md            # 本架构设计文档（唯一真源）
├── SDK.md                     # 社区 Bot 接入指南（C++/Python/Rust/Go & Broker /v1/* REST API）
├── CMakeLists.txt / Makefile  # 零警告 C++20 构建配置
├── proto/
│   └── wire.hpp               # 冻结的 16B 二进制 IPC 帧头与消息 POD 定义（单头文件）
├── engine/                    # Process 1: swanpit-exchange (C++20)
│   ├── include/swanpit/
│   │   ├── types.hpp          # 定点数、强类型 ID、常量
│   │   ├── spsc_ring.hpp      # 无锁 SPSC 与原子 Seqlock POSIX SHM 广播环
│   │   ├── order_pool.hpp     # 预分配无锁/零堆分配内存池
│   │   ├── order_book.hpp     # L3 Price-Time Priority 订单簿（动态重锚定窗口 + STP）
│   │   ├── risk_engine.hpp    # 永续保证金、精确强平价、O(log N) 强平堆与 ReduceOnly
│   │   ├── sequencer.hpp      # 单写者热路径核心循环与级联条件哨兵
│   │   ├── journal.hpp        # Append-Only .swanreplay 异步写入与确定性回放器
│   │   └── ipc_gateway.hpp    # Unix Socket / TCP + POSIX SHM 广播网关
│   ├── src/
│   ├── tests/                 # 24 项 C++20 核心、风控对抗、SHM 与机器人单测
│   └── benchmarks/            # 吞吐量与 p50/p99/p999 延迟压测套件
├── bots_cpp/                  # Process 2: swanpit-bots (C++20 高频做市商/Hawkes/Scheme B 套利流)
├── swarm/                     # Process 3: swanpit-swarm (零依赖 Python asyncio 运行时 + Broker/WS 网关)
│   ├── client/                # 二进制 UDS/TCP/SHM 客户端封装
│   ├── personas/              # 6 大层级化楚门交易台与自定义 AI 人设构造器
│   ├── broker.py              # 账户级 API_KEY 硬隔离 Broker 网关（/v1/*）与薄脚手架
│   ├── historical.py          # 历史黑天鹅大考驱动（方案 B + 自适应慢放 + 全量切场复位）
│   ├── vault.py               # 本地 gitignored 二级 AI Studio 密钥与战队组持久化（0600）
│   ├── isolation.py           # 词边界+定点数收敛认知隔离防火墙与冷电报匿名化
│   ├── llm_router.py          # 多模型路由 + 原子并发预算锁 + 零 Key 离线 Demo 引擎
│   ├── scheduler.py           # 事件驱动与弹性屏障唤醒调度器
│   ├── social_bus.py          # 市场广场情绪传染总线
│   ├── ws_server.py           # 同源 Origin + Token 鉴权 HTTP/WS 网关（防 CSWSH/CSRF/OOM）
│   └── tests/                 # 30+ 项安全、IPC、Broker、历史大考与回放自动化回归测试
├── studio/                    # Process 4: 暗黑彭博风双语（中/英）实时剧场、历史大考与回放前端
├── scenarios/                 # 5 场真实 5 分钟历史黑天鹅归档（312 / LUNA / FTX / USDC / 2025-10-11）
├── scripts/                   # run_demo.sh, fetch_historical_scenarios.py, generate_sample_replay.py
└── replays/samples/           # 精选预录闪崩案例（.swanreplay + .swancog.jsonl，开箱即看）
```

---

## 10. 分阶段实施路线图与验收标准

### Phase 0：架构冻结与工程脚手架（已完成）
- [x] 确定项目命名 `SwanPit`，冻结 `proto/wire.hpp`、`CMakeLists.txt` 与 `Makefile`
- [x] 完成 `ARCHITECTURE.md`（涵盖 C++20 零堆分配 L3 撮合、永续强平+无限保险基金、STP、费率与 MM SLA、Markout、内生 K 线与方案 B 历史大考、楚门 4 层隔离、微秒条件哨兵、Broker `/v1/*` 网关、三模式时钟与 `--eco/--busy-spin` 硬件档位）
- [x] 冻结 `proto/wire.hpp` 与 `CMakeLists.txt` / `Makefile`，完成全栈交付与验收

### Phase 1：C++20 交易所核心 + 参数化做市商 + 条件哨兵 + 压测（已完成）
- **交付物**：`swanpit-exchange` 独立二进制（含 `--eco / --busy-spin` 双档位、STP、Maker/Taker 费率、无限保险基金强平兜底、`Standing Guardrails` 微秒哨兵、`1s/5s/15s` Markout 遥测与三模式时钟骨架）+ `bots_cpp` 参数化做市商（含 Uptime SLA 统计与 `UpdateMMParamsReq` 热切档位）+ Hawkes 自激噪音流与均值回归背景流 + 完整单测 + Benchmark。
- **硬验收指标**：
  - [x] L3 撮合引擎热路径零堆分配（验证自定义 allocator/malloc hook 无分配）；
  - [x] 单核纯撮合吞吐 `> 3M orders/sec`（实测 `23.23M/s`），`p99 < 1μs`（实测 `49ns`），条件哨兵触发延迟 `< 10μs`（实测 `p50 0.75μs / p99 3.63μs`）；
  - [x] 集成测试可稳定复现：**大单砸盘 → 做市商毒性撤单 → 盘口深度骤降 → 条件哨兵抢跑砍仓 + 多头杠杆连环强平瀑布**；
  - [x] 同一份 `.swanreplay` 回放两次，最终账户权益、成交哈希 **100% 一致**。

### Phase 2：IPC 网关打通 + 楚门认知隔离 LLM 群 + 做市多轮演化（已完成）
- **交付物**：Unix Socket + SHM 行情广播完整打通，`swanpit-swarm` 实现 4 层楚门认知隔离（`NewsWireFormatter` + 噪音电报 + `thought/social_post` 隔离）、`ELASTIC_BARRIER` 子弹时间模式、AI 做市商盘后多轮策略演化闭环，以及零 Key `--demo` 模式。
- **硬验收指标**：
  - [x] 注入黑天鹅新闻后，在 `REALTIME_THEATRE` 和 `ELASTIC_BARRIER` 两种时钟下均能稳定触发 AI 角色响应、广场情绪传染（含口是心非博弈）并生成真实订单进入 C++ 交易所；
  - [x] 单场 2 分钟完整闪崩模拟 LLM API 成本控制在 `< $0.05`（实测 DeepSeek/Gemini Flash 约 `$0.002–$0.004`）；
  - [x] 端到端进程崩溃隔离（`SIGKILL swanpit-swarm` 不影响 `swanpit-exchange` 正常运行）。

### Phase 3：SwanPit Studio 实时剧场 & 录像回放 UI（已完成）
- [x] 交付暗黑终端风实时前端（[studio/](studio/)：内生 K 线、L2 深度热力图、交易员广场与内心独白分屏流、PnL 天梯、上帝黑天鹅控制台、人类巨鲸砸盘按钮、`.swanreplay` 时间轴回放与《闪崩尸检报告》弹窗）。

### Phase 4：开源发布打磨（已完成）
- [x] 交付中英双语高水准 `README.md` / `README_ZH.md`、C++ 性能压测图（`docs/benchmarks.svg`）、预录闪崩案例（`replays/samples/flash_crash_001.swanreplay`）、一键启动脚本（`./scripts/run_demo.sh`）、社区 Bot 接入指南（`SDK.md`）。
