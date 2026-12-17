#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <type_traits>

namespace swanpit::proto {

// ============================================================================
// SwanPit Frozen Binary IPC Wire Protocol (v1)
// All multi-byte fields are little-endian POD structs (1-byte packed).
// Shared across Process 1 (swanpit-exchange), Process 2 (swanpit-bots),
// Process 3 (swanpit-swarm), and any external C++/Rust/Go/Python client.
// ============================================================================

inline constexpr uint32_t kWireMagic = 0x5357414EU; // "SWAN"
inline constexpr uint16_t kWireVersion = 0x0001U;
inline constexpr size_t kMaxHeadlineBytes = 256;
inline constexpr size_t kBookSnapshotLevels = 20;

// Fixed-point scaling constants (canonical across wire & engine)
inline constexpr int64_t kPriceScale = 100;             // 1 tick = $0.01
inline constexpr int64_t kQtyScale = 1000;              // 1 lot  = 0.001 contract
inline constexpr int64_t kQuoteScale = kPriceScale * kQtyScale; // 100,000 = $1.00 (price * qty exact)
inline constexpr int64_t kRateScale = 1'000'000;        // parts per million (1 bps = 100, 1% = 10,000)

using OrderId = uint64_t;
using ClientOrderId = uint64_t;
using TradeId = uint64_t;
using AccountId = uint32_t;
using SeqNo = uint64_t;
using SimTimeNs = uint64_t;
using PriceTick = int64_t;
using QtyLot = int64_t;
using QuoteAmount = int64_t;

enum class MsgType : uint16_t {
  // Client -> Exchange (0x01xx)
  NewOrderReq = 0x0101,
  CancelOrderReq = 0x0102,
  BatchCancelReq = 0x0103,
  ModifyOrderReq = 0x0104,
  SetGuardrailReq = 0x0105,
  UpdateMMParamsReq = 0x0106,
  UpdateCrowdSentimentReq = 0x0107,
  RegisterAccountReq = 0x0108,
  SubscribeReq = 0x0109,
  InjectShockReq = 0x0110,
  ClockControlReq = 0x0111,
  SetExternalIndexReq = 0x0112,

  // Exchange -> Client (0x02xx)
  OrderAck = 0x0201,
  OrderReject = 0x0202,
  TradeEvent = 0x0203,
  BookL2Snapshot = 0x0204,
  LiquidationEvent = 0x0205,
  AccountStateEvent = 0x0206,
  ShockBroadcast = 0x0207,
  GuardrailTriggeredEvent = 0x0208,
  TelemetryEvent = 0x0209,
  MMParamsBroadcast = 0x020A,
  CrowdSentimentBroadcast = 0x020B,
  ClockStateEvent = 0x020C,
  ExternalIndexBroadcast = 0x020D,
};

enum class Side : uint8_t {
  Buy = 0,
  Sell = 1,
};

enum class SideFilter : uint8_t {
  BuyOnly = 0,
  SellOnly = 1,
  Both = 2,
};

enum class OrderType : uint8_t {
  Limit = 0,
  Market = 1,
  LiquidationMarket = 2,
};

enum class TimeInForce : uint8_t {
  GTC = 0,
  IOC = 1,
  FOK = 2,
  PostOnly = 3,
};

enum class OrderFlags : uint8_t {
  None = 0,
  ReduceOnly = 1 << 0,
  Active = 1 << 1,
};

enum class AckStatus : uint8_t {
  Accepted = 0,
  PartiallyFilled = 1,
  Filled = 2,
  Canceled = 3,
  Modified = 4,
  StpCanceled = 5,
};

enum class RejectReason : uint8_t {
  None = 0,
  InvalidPriceOrQty = 1,
  UnknownAccount = 2,
  AccountEliminated = 3,
  InsufficientMargin = 4,
  PostOnlyWouldCross = 5,
  FokUnfillable = 6,
  OrderNotFound = 7,
  PoolExhausted = 8,
  ReduceOnlyRejected = 9,
  UnauthorizedOrder = 10,
  ReplayModeReadOnly = 11,
};

enum class MMRegimeMode : uint8_t {
  Normal = 0,
  DefensiveWiden = 1,
  PullAllBids = 2,
  PullAll = 3,
  AggressiveUnwind = 4,
};

enum class GuardrailReason : uint8_t {
  None = 0,
  StopLoss = 1,
  TakeProfit = 2,
  PanicDrop1s = 3,
  SpreadWiden = 4,
};

enum class ClockMode : uint8_t {
  RealtimeTheatre = 0,
  ElasticBarrier = 1,
  DeterministicReplay = 2,
};

enum class ClockCommand : uint8_t {
  Pause = 0,
  Resume = 1,
  SetSpeed = 2,
  SetMode = 3,
  Reset = 4,
  BarrierEnter = 5,
  BarrierRelease = 6,
  StepSimNs = 7,
};

enum class TradeFlags : uint8_t {
  None = 0,
  Liquidation = 1 << 0,
  Backstop = 1 << 1,
  GuardrailExit = 1 << 2,
};

enum class AccountRoleFlags : uint8_t {
  Normal = 0,
  MarketMaker = 1 << 0,
  BotFlow = 1 << 1,
  CognitiveAgent = 1 << 2,
  HumanWhale = 1 << 3,
};

#pragma pack(push, 1)

struct WireHeader {
  uint32_t magic;       // kWireMagic ("SWAN")
  uint16_t version;     // kWireVersion (0x0001)
  uint16_t msg_type;    // MsgType
  uint32_t payload_len; // byte length of POD payload immediately following
  uint32_t crc32;       // 0 = skip on local trusted IPC, non-zero = verify CRC32
};

// ---------------- Client -> Exchange (0x01xx) ----------------

struct NewOrderReq {
  ClientOrderId client_order_id;
  AccountId account_id;
  Side side;
  OrderType order_type;
  TimeInForce tif;
  uint8_t flags;        // bit0: ReduceOnly
  PriceTick price;      // 0 for unconstrained Market; limit price for Limit/LiquidationMarket
  QtyLot qty;
  uint64_t virtual_delay_ns; // Used in ELASTIC_BARRIER mode (0 otherwise)
};

struct CancelOrderReq {
  AccountId account_id;
  uint32_t reserved;
  OrderId order_id;
};

struct BatchCancelReq {
  AccountId account_id;
  SideFilter side_filter;
  uint8_t reserved[3];
};

struct ModifyOrderReq {
  AccountId account_id;
  uint32_t reserved;
  OrderId order_id;
  PriceTick new_price;
  QtyLot new_qty;
};

struct SetGuardrailReq {
  AccountId account_id;
  uint8_t enabled;             // 0 = disable, 1 = arm/update
  uint8_t cancel_open_on_trip; // 1 = cancel resting orders when tripped
  uint8_t reserved[2];
  PriceTick stop_loss_tick;    // 0 = disabled
  PriceTick take_profit_tick;  // 0 = disabled
  int32_t panic_drop_bps_1s;   // >0: adverse 1s move in bps (1 bps = 1, e.g. 80 = 0.80%)
  int32_t pull_if_spread_bps_gt; // >0: spread threshold in bps to pull resting quotes
  int32_t exit_ratio_ppm;      // 0..1,000,000 (fraction of position to market-exit on trip)
  uint32_t cooldown_ms;        // minimum ms between triggers
};

struct UpdateMMParamsReq {
  AccountId account_id;
  MMRegimeMode regime_mode;
  uint8_t reserved[3];
  int32_t base_spread_bps_x100;    // e.g. 400 = 4.00 bps
  int32_t spread_mult_ppm;         // 1,000,000 = 1.0x
  int32_t inventory_skew_gamma_ppm; // Avellaneda-Stoikov gamma in ppm
  int32_t depth_scale_ppm;         // 1,000,000 = 1.0x normal depth
  int32_t toxicity_threshold_ppm;  // OFI / toxicity trigger threshold in ppm
};

struct UpdateCrowdSentimentReq {
  int32_t square_sentiment_ppm; // [-1,000,000, +1,000,000]
  int32_t panic_intensity_ppm;  // [0, 1,000,000]
  uint32_t active_posts_count;
  uint32_t reserved;
};

struct RegisterAccountReq {
  AccountId account_id;
  uint32_t max_leverage;    // e.g. 5, 10, 15, 25
  QuoteAmount initial_balance; // in QuoteAmount (kQuoteScale per $1)
  int32_t mmr_ppm;          // e.g. 10,000 = 1.0%
  int32_t maker_fee_ppm;    // e.g. -50 = -0.5 bps rebate
  int32_t taker_fee_ppm;    // e.g. +400 = +4.0 bps fee
  uint8_t role_flags;       // AccountRoleFlags
  uint8_t reserved[3];
};

struct SubscribeReq {
  uint32_t stream_mask;     // bitmask of subscribed event streams (0xFFFFFFFF = all)
  AccountId account_filter; // 0 = all accounts
};

struct InjectShockReq {
  uint64_t shock_id;
  uint16_t headline_len;
  uint16_t reserved;
  char headline_utf8[kMaxHeadlineBytes];
};

struct ClockControlReq {
  ClockCommand command;
  ClockMode clock_mode;
  uint8_t reserved[2];
  int32_t speed_ppm;        // 1,000,000 = 1.0x, 500,000 = 0.5x, 5,000,000 = 5.0x
  uint64_t barrier_id;
  uint64_t step_ns;         // Used by StepSimNs
};

// External Spot Index Anchor (Scheme B Historical Black Swan Arena)
// index_price == 0 disables external anchoring (pure endogenous mode).
struct SetExternalIndexReq {
  PriceTick index_price;     // External spot index price tick (0 = disabled)
  int32_t anchor_weight_ppm; // 0..1,000,000 weight toward external spot index in MM quoting
  int32_t volatility_bps;    // Optional bar realized volatility hint in bps
  uint8_t mode_flags;        // bit0: active, bit1: suppress random micro-wave drift
  uint8_t reserved[7];
};

// ---------------- Exchange -> Client (0x02xx) ----------------

struct OrderAck {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  ClientOrderId client_order_id;
  OrderId order_id;
  AccountId account_id;
  AckStatus status;
  uint8_t reserved[3];
  QtyLot leaves_qty;
  PriceTick price;
};

struct OrderReject {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  ClientOrderId client_order_id;
  OrderId order_id;
  AccountId account_id;
  RejectReason reason;
  uint8_t reserved[3];
};

struct TradeEvent {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  TradeId trade_id;
  PriceTick price;
  QtyLot qty;
  OrderId maker_order_id;
  OrderId taker_order_id;
  AccountId maker_acct;
  AccountId taker_acct;
  Side aggressor_side;
  uint8_t flags;            // TradeFlags
  uint8_t reserved[6];
};

struct PriceLevelSnapshot {
  PriceTick price;
  QtyLot qty;
};

struct BookL2Snapshot {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  PriceTick best_bid;
  PriceTick best_ask;
  PriceTick mid_price;
  PriceTick mark_price;
  PriceTick last_trade_price;
  int32_t spread_bps_x100;  // e.g. 250 = 2.50 bps
  int32_t obi_ppm;          // Order Book Imbalance [-1,000,000, +1,000,000]
  int32_t ofi_ppm;          // Order Flow Imbalance [-1,000,000, +1,000,000]
  int32_t liq_evap_ppm;     // Top-5 Liquidity Evaporation [0, 1,000,000]
  uint8_t bid_levels_count;
  uint8_t ask_levels_count;
  uint8_t reserved[6];
  PriceLevelSnapshot bids[kBookSnapshotLevels];
  PriceLevelSnapshot asks[kBookSnapshotLevels];
};

struct LiquidationEvent {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  AccountId account_id;
  Side liquidated_pos_side; // Buy = long liquidated, Sell = short liquidated
  uint8_t cascade_depth;
  uint8_t is_bankrupt;
  uint8_t reserved;
  QtyLot qty;
  PriceTick exec_price;
  PriceTick bankruptcy_price;
  QuoteAmount loss_quote;
  QuoteAmount backstop_absorbed_quote;
  QuoteAmount total_backstop_loss_quote;
};

struct AccountStateEvent {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  AccountId account_id;
  uint8_t is_eliminated;
  uint8_t role_flags;
  uint8_t reserved[2];
  QuoteAmount wallet_balance;
  QtyLot position_qty;
  QuoteAmount entry_notional;
  QuoteAmount unrealized_pnl;
  QuoteAmount open_order_margin;
  PriceTick liq_price;
  QuoteAmount realized_fee_total;
};

struct ShockBroadcast {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  uint64_t wire_id;
  uint16_t headline_len;
  uint16_t reserved;
  char headline_utf8[kMaxHeadlineBytes];
};

struct GuardrailTriggeredEvent {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  AccountId account_id;
  GuardrailReason reason;
  uint8_t reserved[3];
  PriceTick trigger_price;
  QtyLot exec_qty;
  uint32_t canceled_orders;
  uint32_t reserved2;
  uint64_t trigger_latency_ns;
};

struct TelemetryEvent {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  AccountId account_id;     // 0 = global summary, >0 = specific account markout
  uint32_t reserved;
  QuoteAmount markout_1s_quote;
  QuoteAmount markout_5s_quote;
  QuoteAmount markout_15s_quote;
  int32_t ofi_ppm;
  int32_t liq_evap_ppm;
  int32_t mm_uptime_ppm;
  int32_t reserved2;
  QuoteAmount backstop_total_quote;
  uint64_t total_trades;
  uint64_t total_liquidations;
};

struct MMParamsBroadcast {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  UpdateMMParamsReq params;
};

struct CrowdSentimentBroadcast {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  UpdateCrowdSentimentReq sentiment;
};

struct ClockStateEvent {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  ClockMode clock_mode;
  uint8_t is_paused;
  uint8_t barrier_active;
  uint8_t reserved;
  int32_t speed_ppm;
  uint64_t active_barrier_id;
};

struct ExternalIndexBroadcast {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  SetExternalIndexReq index;
};

#pragma pack(pop)

// Compile-time invariants
static_assert(sizeof(WireHeader) == 16, "WireHeader must be exactly 16 bytes");
static_assert(sizeof(SetExternalIndexReq) == 24, "SetExternalIndexReq must be 24 bytes");
static_assert(sizeof(ExternalIndexBroadcast) == 40, "ExternalIndexBroadcast must be 40 bytes");
static_assert(std::is_trivially_copyable_v<WireHeader>);
static_assert(std::is_trivially_copyable_v<NewOrderReq>);
static_assert(std::is_trivially_copyable_v<CancelOrderReq>);
static_assert(std::is_trivially_copyable_v<BatchCancelReq>);
static_assert(std::is_trivially_copyable_v<ModifyOrderReq>);
static_assert(std::is_trivially_copyable_v<SetGuardrailReq>);
static_assert(std::is_trivially_copyable_v<UpdateMMParamsReq>);
static_assert(std::is_trivially_copyable_v<UpdateCrowdSentimentReq>);
static_assert(std::is_trivially_copyable_v<RegisterAccountReq>);
static_assert(std::is_trivially_copyable_v<InjectShockReq>);
static_assert(std::is_trivially_copyable_v<ClockControlReq>);
static_assert(std::is_trivially_copyable_v<OrderAck>);
static_assert(std::is_trivially_copyable_v<OrderReject>);
static_assert(std::is_trivially_copyable_v<TradeEvent>);
static_assert(std::is_trivially_copyable_v<BookL2Snapshot>);
static_assert(std::is_trivially_copyable_v<LiquidationEvent>);
static_assert(std::is_trivially_copyable_v<AccountStateEvent>);
static_assert(std::is_trivially_copyable_v<ShockBroadcast>);
static_assert(std::is_trivially_copyable_v<GuardrailTriggeredEvent>);
static_assert(std::is_trivially_copyable_v<TelemetryEvent>);

inline constexpr size_t kMaxWirePayloadBytes = sizeof(BookL2Snapshot) > sizeof(ShockBroadcast)
                                                   ? sizeof(BookL2Snapshot)
                                                   : sizeof(ShockBroadcast);
inline constexpr size_t kMaxWireFrameBytes = sizeof(WireHeader) + kMaxWirePayloadBytes;

// Standard IEEE 802.3 CRC32 (table-free compact helper for optional frame integrity check)
inline uint32_t compute_crc32(const void* data, size_t len) noexcept {
  const auto* bytes = static_cast<const uint8_t*>(data);
  uint32_t crc = 0xFFFFFFFFU;
  for (size_t i = 0; i < len; ++i) {
    crc ^= bytes[i];
    for (int bit = 0; bit < 8; ++bit) {
      const uint32_t mask = static_cast<uint32_t>(-(static_cast<int32_t>(crc & 1U)));
      crc = (crc >> 1U) ^ (0xEDB88320U & mask);
    }
  }
  return ~crc;
}

template <typename T>
inline WireHeader make_header(MsgType type, const T* payload = nullptr, bool with_crc = false) noexcept {
  static_assert(std::is_trivially_copyable_v<T>);
  WireHeader h{};
  h.magic = kWireMagic;
  h.version = kWireVersion;
  h.msg_type = static_cast<uint16_t>(type);
  h.payload_len = static_cast<uint32_t>(sizeof(T));
  h.crc32 = (with_crc && payload != nullptr) ? compute_crc32(payload, sizeof(T)) : 0U;
  return h;
}

} // namespace swanpit::proto
