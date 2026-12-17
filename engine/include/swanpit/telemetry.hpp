#pragma once

#include "types.hpp"

#include <algorithm>
#include <cstdint>
#include <memory>

namespace swanpit {

// ============================================================================
// First-Class Microstructure Telemetry (Zero-Alloc, Fixed-Point Integer Math)
//  - Markout PnL (1s / 5s / 15s) per passive maker account
//  - Liquidity Evaporation % (top-5 depth vs 30s rolling baseline)
//  - Order Flow Imbalance (OFI) over rolling 1s trade window
//  - 1-second price history ring for Standing Guardrail panic-drop detection
// ============================================================================

struct AccountMarkoutStats {
  QuoteAmount markout_1s_quote = 0;
  QuoteAmount markout_5s_quote = 0;
  QuoteAmount markout_15s_quote = 0;
  uint64_t fills_1s = 0;
  uint64_t fills_5s = 0;
  uint64_t fills_15s = 0;
};

class TelemetryEngine {
public:
  static constexpr uint64_t kNs1s = 1'000'000'000ULL;
  static constexpr uint64_t kNs5s = 5'000'000'000ULL;
  static constexpr uint64_t kNs15s = 15'000'000'000ULL;
  static constexpr uint64_t kDepthBucketNs = 100'000'000ULL; // 100ms per bucket -> 300 buckets = 30s
  static constexpr size_t kDepthBuckets = 300;
  static constexpr size_t kPendingMarkoutCap = 65'536; // Power of 2
  static constexpr size_t kOfiRingCap = 4'096;         // Power of 2
  static constexpr size_t kPriceHistCap = 8'192;       // Power of 2 (handles >8k ticks/s bursts)

  explicit TelemetryEngine(uint32_t max_accounts = 4'096) { init(max_accounts); }

  void init(uint32_t max_accounts) {
    max_accounts_ = max_accounts;
    acct_stats_ = std::make_unique<AccountMarkoutStats[]>(max_accounts_);
    pending_markouts_ = std::make_unique<PendingMarkout[]>(kPendingMarkoutCap);
    ofi_ring_ = std::make_unique<OfiSample[]>(kOfiRingCap);
    price_hist_ = std::make_unique<PriceSample[]>(kPriceHistCap);
    reset();
  }

  void reset() noexcept {
    for (uint32_t i = 0; i < max_accounts_; ++i) {
      acct_stats_[i] = AccountMarkoutStats{};
    }
    mk_write_ = 0;
    mk_c1_ = 0;
    mk_c5_ = 0;
    mk_c15_ = 0;

    ofi_head_ = 0;
    ofi_tail_ = 0;
    ofi_buy_vol_ = 0;
    ofi_sell_vol_ = 0;
    cached_ofi_ppm_ = 0;

    depth_write_idx_ = 0;
    depth_count_ = 0;
    depth_sum_ = 0;
    last_depth_sample_ts_ = 0;
    cached_liq_evap_ppm_ = 0;
    for (size_t i = 0; i < kDepthBuckets; ++i) {
      depth_ring_[i] = 0;
    }

    ph_head_ = 0;
    ph_tail_ = 0;
  }

  void on_trade(SimTimeNs sim_ts_ns,
                AccountId maker_acct,
                Side maker_side,
                Side aggressor_side,
                PriceTick exec_price,
                QtyLot qty) noexcept {
    // 1. Record pending markout entry for passive maker
    if (maker_acct > 0 && maker_acct < max_accounts_) {
      if (mk_write_ - mk_c15_ >= kPendingMarkoutCap) {
        // Ring full: advance stale cursors to avoid overwriting un-aged entries
        mk_c15_ = mk_write_ - kPendingMarkoutCap + 1;
        if (mk_c5_ < mk_c15_) mk_c5_ = mk_c15_;
        if (mk_c1_ < mk_c15_) mk_c1_ = mk_c15_;
      }
      pending_markouts_[mk_write_ & (kPendingMarkoutCap - 1)] = PendingMarkout{
          sim_ts_ns, maker_acct, exec_price, qty, maker_side};
      ++mk_write_;
    }

    // 2. Push into rolling 1s OFI window
    if (ofi_tail_ - ofi_head_ >= kOfiRingCap) {
      const OfiSample& old = ofi_ring_[ofi_head_ & (kOfiRingCap - 1)];
      if (old.aggressor_side == Side::Buy) {
        ofi_buy_vol_ -= old.qty;
      } else {
        ofi_sell_vol_ -= old.qty;
      }
      ++ofi_head_;
    }
    ofi_ring_[ofi_tail_ & (kOfiRingCap - 1)] = OfiSample{sim_ts_ns, qty, aggressor_side};
    ++ofi_tail_;
    if (aggressor_side == Side::Buy) {
      ofi_buy_vol_ += qty;
    } else {
      ofi_sell_vol_ += qty;
    }
    expire_ofi(sim_ts_ns);
  }

  void on_price_sample(SimTimeNs sim_ts_ns, PriceTick price) noexcept {
    if (price <= 0) return;
    if (ph_tail_ - ph_head_ >= kPriceHistCap) {
      ++ph_head_;
    }
    price_hist_[ph_tail_ & (kPriceHistCap - 1)] = PriceSample{sim_ts_ns, price};
    ++ph_tail_;
    // Expire samples older than 1.5s while keeping at least the most recent sample <= now - 1s
    while (ph_tail_ - ph_head_ > 2) {
      const PriceSample& next_oldest = price_hist_[(ph_head_ + 1) & (kPriceHistCap - 1)];
      if (sim_ts_ns > next_oldest.ts_ns + kNs1s) {
        ++ph_head_;
      } else {
        break;
      }
    }
  }

  void advance_markouts(SimTimeNs sim_ts_ns, PriceTick current_mid) noexcept {
    if (current_mid <= 0) return;

    auto eval_cursor = [&](uint64_t& cursor, uint64_t horizon_ns, int bucket) noexcept {
      while (cursor < mk_write_) {
        const PendingMarkout& pm = pending_markouts_[cursor & (kPendingMarkoutCap - 1)];
        if (sim_ts_ns < pm.ts_ns + horizon_ns) {
          break;
        }
        const PriceTick diff =
            (pm.maker_side == Side::Buy) ? (current_mid - pm.exec_price) : (pm.exec_price - current_mid);
        const QuoteAmount pnl = calc_notional(diff, pm.qty);
        AccountMarkoutStats& st = acct_stats_[pm.maker_acct];
        if (bucket == 1) {
          st.markout_1s_quote += pnl;
          ++st.fills_1s;
        } else if (bucket == 5) {
          st.markout_5s_quote += pnl;
          ++st.fills_5s;
        } else {
          st.markout_15s_quote += pnl;
          ++st.fills_15s;
        }
        ++cursor;
      }
    };

    eval_cursor(mk_c1_, kNs1s, 1);
    eval_cursor(mk_c5_, kNs5s, 5);
    eval_cursor(mk_c15_, kNs15s, 15);
    expire_ofi(sim_ts_ns);
  }

  [[nodiscard]] bool needs_depth_sample(SimTimeNs sim_ts_ns) const noexcept {
    return depth_count_ == 0 || sim_ts_ns >= last_depth_sample_ts_ + kDepthBucketNs;
  }

  void update_depth_baseline(SimTimeNs sim_ts_ns, QtyLot current_top5_depth) noexcept {
    if (depth_count_ == 0 || sim_ts_ns >= last_depth_sample_ts_ + kDepthBucketNs) {
      if (depth_count_ == kDepthBuckets) {
        depth_sum_ -= depth_ring_[depth_write_idx_];
      } else {
        ++depth_count_;
      }
      depth_ring_[depth_write_idx_] = current_top5_depth;
      depth_sum_ += current_top5_depth;
      depth_write_idx_ = (depth_write_idx_ + 1) % kDepthBuckets;
      last_depth_sample_ts_ = sim_ts_ns;
    }

    if (depth_count_ > 0 && depth_sum_ > 0) {
      const QtyLot baseline = depth_sum_ / static_cast<QtyLot>(depth_count_);
      if (baseline > 0 && current_top5_depth < baseline) {
        cached_liq_evap_ppm_ = static_cast<int32_t>(
            clamp_i64(mul_div_trunc(baseline - current_top5_depth, kRateScale, baseline),
                      0,
                      kRateScale));
      } else {
        cached_liq_evap_ppm_ = 0;
      }
    } else {
      cached_liq_evap_ppm_ = 0;
    }
  }

  // Returns signed 1-second price change in basis points (positive = up, negative = drop).
  [[nodiscard]] int32_t price_move_bps_1s(SimTimeNs now_ns, PriceTick now_price) const noexcept {
    if (now_price <= 0 || ph_head_ == ph_tail_) return 0;
    uint64_t idx = ph_head_;
    while (ph_tail_ - idx > 1) {
      const PriceSample& next_s = price_hist_[(idx + 1) & (kPriceHistCap - 1)];
      if (now_ns > next_s.ts_ns + kNs1s) {
        ++idx;
      } else {
        break;
      }
    }
    const PriceSample& ref = price_hist_[idx & (kPriceHistCap - 1)];
    if (ref.price <= 0) return 0;
    // Ignore stale reference samples older than 2s (e.g. across long idle pauses)
    if (now_ns > ref.ts_ns + 2ULL * kNs1s) return 0;
    const int64_t bps = mul_div_trunc(now_price - ref.price, 10'000, ref.price);
    return static_cast<int32_t>(clamp_i64(bps, -100'000'000LL, 100'000'000LL));
  }

  [[nodiscard]] int32_t ofi_ppm() const noexcept { return cached_ofi_ppm_; }
  [[nodiscard]] int32_t liq_evap_ppm() const noexcept { return cached_liq_evap_ppm_; }

  [[nodiscard]] const AccountMarkoutStats& markout_stats(AccountId acct) const noexcept {
    static const AccountMarkoutStats kEmpty{};
    if (acct == 0 || acct >= max_accounts_) return kEmpty;
    return acct_stats_[acct];
  }

private:
  struct PendingMarkout {
    SimTimeNs ts_ns = 0;
    AccountId maker_acct = 0;
    PriceTick exec_price = 0;
    QtyLot qty = 0;
    Side maker_side = Side::Buy;
  };

  struct OfiSample {
    SimTimeNs ts_ns = 0;
    QtyLot qty = 0;
    Side aggressor_side = Side::Buy;
  };

  struct PriceSample {
    SimTimeNs ts_ns = 0;
    PriceTick price = 0;
  };

  void expire_ofi(SimTimeNs now_ns) noexcept {
    while (ofi_head_ < ofi_tail_) {
      const OfiSample& s = ofi_ring_[ofi_head_ & (kOfiRingCap - 1)];
      if (now_ns > s.ts_ns + kNs1s) {
        if (s.aggressor_side == Side::Buy) {
          ofi_buy_vol_ -= s.qty;
        } else {
          ofi_sell_vol_ -= s.qty;
        }
        ++ofi_head_;
      } else {
        break;
      }
    }
    const QtyLot total = ofi_buy_vol_ + ofi_sell_vol_;
    if (total > 0) {
      // Empirical-Bayes volume prior (15 contracts) prevents single tiny retail fills
      // from reading as 100% toxic imbalance in calm regimes.
      constexpr QtyLot kOfiPriorQty = 15 * kQtyScale;
      cached_ofi_ppm_ = static_cast<int32_t>(
          mul_div_trunc(ofi_buy_vol_ - ofi_sell_vol_, kRateScale, total + kOfiPriorQty));
    } else {
      cached_ofi_ppm_ = 0;
    }
  }

  uint32_t max_accounts_ = 0;
  std::unique_ptr<AccountMarkoutStats[]> acct_stats_;

  std::unique_ptr<PendingMarkout[]> pending_markouts_;
  uint64_t mk_write_ = 0;
  uint64_t mk_c1_ = 0;
  uint64_t mk_c5_ = 0;
  uint64_t mk_c15_ = 0;

  std::unique_ptr<OfiSample[]> ofi_ring_;
  uint64_t ofi_head_ = 0;
  uint64_t ofi_tail_ = 0;
  QtyLot ofi_buy_vol_ = 0;
  QtyLot ofi_sell_vol_ = 0;
  int32_t cached_ofi_ppm_ = 0;

  QtyLot depth_ring_[kDepthBuckets]{};
  size_t depth_write_idx_ = 0;
  size_t depth_count_ = 0;
  QtyLot depth_sum_ = 0;
  SimTimeNs last_depth_sample_ts_ = 0;
  int32_t cached_liq_evap_ppm_ = 0;

  std::unique_ptr<PriceSample[]> price_hist_;
  uint64_t ph_head_ = 0;
  uint64_t ph_tail_ = 0;
};

} // namespace swanpit
