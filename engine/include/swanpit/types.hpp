#pragma once

#include "wire.hpp"

#include <algorithm>
#include <cassert>
#include <cstdint>
#include <ctime>
#include <limits>

namespace swanpit {

using namespace swanpit::proto;

inline constexpr uint32_t kInvalidIdx = 0xFFFFFFFFU;
inline constexpr uint32_t kOverflowLevelTag = 0x80000000U;
inline constexpr uint32_t kOverflowIdxMask = 0x7FFFFFFFU;

// Cache-line-aligned intrusive order node stored in pre-allocated OrderPool.
struct alignas(64) OrderNode {
  OrderId order_id;         // 8 bytes (offset 0)
  PriceTick price;          // 8 bytes (offset 8)
  QtyLot orig_qty;          // 8 bytes (offset 16)
  QtyLot leaves_qty;        // 8 bytes (offset 24)
  SimTimeNs timestamp_ns;   // 8 bytes (offset 32)
  AccountId account_id;     // 4 bytes (offset 40)
  uint32_t prev_idx;        // 4 bytes (offset 44) intrusive list within PriceLevel
  uint32_t next_idx;        // 4 bytes (offset 48)
  uint32_t level_idx;       // 4 bytes (offset 52) active window idx or (kOverflowLevelTag | ovf_idx)
  Side side;                // 1 byte  (offset 56)
  OrderType type;           // 1 byte  (offset 57)
  TimeInForce tif;          // 1 byte  (offset 58)
  uint8_t flags;            // 1 byte  (offset 59) bit0: ReduceOnly, bit1: Active
  uint32_t reserved;        // 4 bytes (offset 60)

  [[nodiscard]] bool is_reduce_only() const noexcept {
    return (flags & static_cast<uint8_t>(OrderFlags::ReduceOnly)) != 0;
  }
  [[nodiscard]] bool is_active() const noexcept {
    return (flags & static_cast<uint8_t>(OrderFlags::Active)) != 0;
  }
  void set_active(bool active) noexcept {
    if (active) {
      flags |= static_cast<uint8_t>(OrderFlags::Active);
    } else {
      flags &= static_cast<uint8_t>(~static_cast<uint8_t>(OrderFlags::Active));
    }
  }
};

static_assert(sizeof(OrderNode) == 64, "OrderNode must fit exactly in one 64-byte cache line");
static_assert(alignof(OrderNode) == 64, "OrderNode must be 64-byte aligned");

struct AccountOrderLink {
  uint32_t prev_idx = kInvalidIdx;
  uint32_t next_idx = kInvalidIdx;
};

enum class EngineProfile : uint8_t {
  Theatre = 0, // Default laptop-friendly profile: 65,536 orders (4 MB pool)
  Bench = 1,   // Benchmark profile: 1,048,576 orders (64 MB pool)
};

enum class PollMode : uint8_t {
  Eco = 0,      // Event-driven kqueue/epoll + microsecond adaptive sleep (<5% CPU)
  BusySpin = 1, // Dedicated spinning loop for ultra-low-latency benchmarks
};

struct ExchangeConfig {
  EngineProfile profile = EngineProfile::Theatre;
  PollMode poll_mode = PollMode::Eco;
  ClockMode clock_mode = ClockMode::RealtimeTheatre;

  uint32_t max_orders = 65'536;
  uint32_t price_window_size = 524'288; // 2^19 ticks -> +-26.2% around $10,000.00
  uint32_t max_overflow_levels = 8'192;
  uint32_t max_accounts = 4'096;

  PriceTick initial_ref_price = 1'000'000; // $10,000.00 (kPriceScale = 100)
  uint32_t max_cascade_depth = 64;
  int32_t max_liq_slippage_ppm = 50'000; // 5.0% max liquidation IOC sweep
  int32_t min_liq_sweep_ppm = 5'000;     // 0.5% min liquidation sweep on gap-down
  QuoteAmount impact_notional_quote = 50'000LL * kQuoteScale; // $50,000 impact mid
  int32_t mark_ema_alpha_1024 = 256;     // 0.25 smoothing factor (out of 1024)
  uint64_t rng_seed = 0x5357414E50495401ULL;

  // IPC paths (used by swanpit-exchange / swanpit-bots)
  const char* uds_path = "/tmp/swanpit/exchange.sock";
  const char* shm_name = "/swanpit_md_ring";
  uint16_t tcp_port = 0; // 0 = disabled; >0 enables 127.0.0.1 loopback TCP fallback

  static ExchangeConfig for_profile(EngineProfile p, PollMode pm = PollMode::Eco) noexcept {
    ExchangeConfig cfg{};
    cfg.profile = p;
    cfg.poll_mode = pm;
    if (p == EngineProfile::Bench) {
      cfg.max_orders = 1'048'576;
      cfg.max_accounts = 65'536;
      cfg.max_overflow_levels = 16'384;
    } else {
      cfg.max_orders = 65'536;
      cfg.max_accounts = 4'096;
      cfg.max_overflow_levels = 8'192;
    }
    return cfg;
  }
};

// ============================================================================
// Deterministic Fixed-Point Integer Math (__int128 intermediate, zero float)
// ============================================================================

[[nodiscard]] inline int64_t abs_i64(int64_t v) noexcept {
  return v < 0 ? -v : v;
}

[[nodiscard]] inline int64_t clamp_i64(int64_t v, int64_t lo, int64_t hi) noexcept {
  return v < lo ? lo : (v > hi ? hi : v);
}

[[nodiscard]] inline int64_t median3_i64(int64_t a, int64_t b, int64_t c) noexcept {
  if (a > b) std::swap(a, b);
  if (b > c) std::swap(b, c);
  if (a > b) std::swap(a, b);
  return b;
}

inline constexpr PriceTick kMaxOrderPrice = 1'000'000'000'000LL;         // $10B per contract cap
inline constexpr QtyLot kMaxOrderQty = 1'000'000'000'000LL;              // 1B contracts cap
inline constexpr QuoteAmount kMaxSafeNotional = 4'000'000'000'000'000'000LL; // < INT64_MAX / 2

[[nodiscard]] inline QuoteAmount calc_notional(PriceTick price, QtyLot qty) noexcept {
  const __int128 prod = static_cast<__int128>(price) * static_cast<__int128>(qty);
  return static_cast<QuoteAmount>(prod);
}

[[nodiscard]] inline bool calc_notional_checked(PriceTick price,
                                                QtyLot qty,
                                                QuoteAmount& out) noexcept {
  if (price < 0 || qty < 0) return false;
  const __int128 prod = static_cast<__int128>(price) * static_cast<__int128>(qty);
  if (prod > static_cast<__int128>(kMaxSafeNotional)) {
    return false;
  }
  out = static_cast<QuoteAmount>(prod);
  return true;
}

[[nodiscard]] inline int64_t mul_div_round(int64_t a, int64_t b, int64_t d) noexcept {
  assert(d > 0);
  const __int128 num = static_cast<__int128>(a) * static_cast<__int128>(b);
  const __int128 den = static_cast<__int128>(d);
  const __int128 half = den / 2;
  return static_cast<int64_t>(num >= 0 ? (num + half) / den : (num - half) / den);
}

// Exact mathematical floor((a * b) / d) for d > 0.
[[nodiscard]] inline int64_t mul_div_floor(int64_t a, int64_t b, int64_t d) noexcept {
  assert(d > 0);
  const __int128 num = static_cast<__int128>(a) * static_cast<__int128>(b);
  const __int128 den = static_cast<__int128>(d);
  __int128 q = num / den;
  const __int128 r = num % den;
  if (r < 0) {
    --q;
  }
  return static_cast<int64_t>(q);
}

// Exact mathematical ceil((a * b) / d) for d > 0.
[[nodiscard]] inline int64_t mul_div_ceil(int64_t a, int64_t b, int64_t d) noexcept {
  assert(d > 0);
  const __int128 num = static_cast<__int128>(a) * static_cast<__int128>(b);
  const __int128 den = static_cast<__int128>(d);
  __int128 q = num / den;
  const __int128 r = num % den;
  if (r > 0) {
    ++q;
  }
  return static_cast<int64_t>(q);
}

[[nodiscard]] inline int64_t mul_div_trunc(int64_t a, int64_t b, int64_t d) noexcept {
  assert(d > 0);
  const __int128 num = static_cast<__int128>(a) * static_cast<__int128>(b);
  return static_cast<int64_t>(num / static_cast<__int128>(d));
}

// Fast monotonic wall-clock timestamp in nanoseconds (used for real-time clock & latency measurement).
[[nodiscard]] inline uint64_t steady_now_ns() noexcept {
  struct timespec ts {};
#if defined(__APPLE__) && defined(CLOCK_UPTIME_RAW)
  clock_gettime(CLOCK_UPTIME_RAW, &ts);
#else
  clock_gettime(CLOCK_MONOTONIC, &ts);
#endif
  return static_cast<uint64_t>(ts.tv_sec) * 1'000'000'000ULL + static_cast<uint64_t>(ts.tv_nsec);
}

// Deterministic FNV-1a 64-bit hash helper for replay verification.
struct Fnv1a64 {
  uint64_t state = 14695981039346656037ULL;

  void update(const void* data, size_t len) noexcept {
    const auto* bytes = static_cast<const uint8_t*>(data);
    for (size_t i = 0; i < len; ++i) {
      state ^= static_cast<uint64_t>(bytes[i]);
      state *= 1099511628211ULL;
    }
  }

  template <typename T>
  void update_pod(T val) noexcept {
    static_assert(std::is_trivially_copyable_v<T>);
    update(&val, sizeof(T));
  }

  [[nodiscard]] uint64_t digest() const noexcept { return state; }
};

} // namespace swanpit
