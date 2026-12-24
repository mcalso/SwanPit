#pragma once

#include "swanpit/types.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <limits>
#include <vector>

namespace swanpit::bots {

// ============================================================================
// Market Maker Obligation SLA Tracker (Prevents "lazy no-quoting" gaming)
// Requires two-sided active quoting with spread <= max_sla_spread_bps for
// >= 80% of normal-volatility evaluation intervals.
// ============================================================================

struct MMObligationSLA {
  int32_t max_sla_spread_bps = 35;   // 35 bps max spread during calm regime
  int32_t min_uptime_ppm = 800'000;  // 80.0% minimum uptime SLA
  uint64_t normal_regime_ticks = 0;
  uint64_t compliant_ticks = 0;

  void record_sample(bool is_normal_vol_period,
                     bool has_both_sides_quoted,
                     int32_t quoted_spread_bps,
                     int32_t min_feasible_spread_bps = 0) noexcept {
    if (!is_normal_vol_period) return;
    ++normal_regime_ticks;
    const int32_t eff_max = std::max(max_sla_spread_bps, min_feasible_spread_bps);
    if (has_both_sides_quoted && quoted_spread_bps >= 0 && quoted_spread_bps <= eff_max) {
      ++compliant_ticks;
    }
  }

  [[nodiscard]] int32_t uptime_ppm() const noexcept {
    if (normal_regime_ticks == 0) return kRateScale;
    return static_cast<int32_t>(
        mul_div_trunc(static_cast<int64_t>(compliant_ticks),
                      kRateScale,
                      static_cast<int64_t>(normal_regime_ticks)));
  }

  [[nodiscard]] bool passed() const noexcept { return uptime_ppm() >= min_uptime_ppm; }
};

// ============================================================================
// Parameterized Toxicity-Aware Market Maker (Avellaneda-Stoikov + Control Plane)
// - Reservation price: r = m - gamma * q * sigma^2
// - Multi-level ladder calibrated for $1M-$2M mid-cap perpetual book depth
// - Instant single-frame BatchCancel on OFI / volatility toxicity spike
// - Live hot-update via UpdateMMParamsReq (zero restart)
// ============================================================================

struct MMConfig {
  AccountId account_id = 10;
  MMRegimeMode regime_mode = MMRegimeMode::Normal;

  // Quoting & Avellaneda-Stoikov control-plane parameters
  int32_t base_spread_bps_x100 = 800;       // 8.00 bps base full spread (4 bps half-spread)
  int32_t spread_mult_ppm = kRateScale;     // 1.0x multiplier
  int32_t inventory_skew_gamma_ppm = 150'000; // gamma = 0.15
  int32_t depth_scale_ppm = kRateScale;     // 1.0x depth scale
  int32_t toxicity_threshold_ppm = 600'000; // |OFI| >= 0.60 triggers defensive/pull

  // Ladder geometry (calibrated so 8 levels ~= 120 contracts ~= $1.2M per side at $10k)
  uint32_t num_levels = 8;
  int32_t level_step_bps_x100 = 300;        // 3.00 bps spacing between levels
  QtyLot base_level_qty = 10'000;           // 10.000 contracts at touch, grows deeper
  QtyLot max_inventory_qty = 500'000;       // 500.000 contracts max inventory limit
  int32_t imr_ppm = 200'000;                // 20% IMR (5x leverage) for equity-aware quote sizing

  // Auto-defense thresholds
  double vol_widen_threshold_bps = 18.0;    // short-term EWMA return std > 18 bps widens quotes
  double vol_pull_threshold_bps = 60.0;     // extreme shock > 60 bps triggers emergency pull
  bool allow_auto_bid_pull = true;          // false for deeper passive cushion MM2
  bool enable_emergency_rebalance = false;  // gentle healthy-book ReduceOnly trim only on primary MM1
  uint64_t rebalance_cooldown_ns = 3'000'000'000ULL; // 3s cooldown between emergency trims
  uint64_t quote_refresh_ns = 100'000'000ULL; // 100 ms normal refresh cadence
};

class MarketMakerBot {
public:
  explicit MarketMakerBot(const MMConfig& cfg = MMConfig{}) : cfg_(cfg) {}

  void on_params_update(const UpdateMMParamsReq& req) noexcept {
    if (req.account_id != 0 && req.account_id != cfg_.account_id) return;
    cfg_.regime_mode = req.regime_mode;
    if (req.base_spread_bps_x100 > 0) cfg_.base_spread_bps_x100 = req.base_spread_bps_x100;
    if (req.spread_mult_ppm > 0) cfg_.spread_mult_ppm = req.spread_mult_ppm;
    if (req.inventory_skew_gamma_ppm > 0) {
      cfg_.inventory_skew_gamma_ppm = req.inventory_skew_gamma_ppm;
    }
    if (req.depth_scale_ppm > 0) cfg_.depth_scale_ppm = req.depth_scale_ppm;
    if (req.toxicity_threshold_ppm > 0) cfg_.toxicity_threshold_ppm = req.toxicity_threshold_ppm;
    force_refresh_ = true;
  }

  void on_clock_reset() noexcept {
    last_quote_ts_ns_ = 0;
    last_rebalance_ts_ns_ = 0;
    last_price_ = 0;
    last_fair_trade_px_ = 0;
    last_bid_extra_ticks_ = 0;
    last_ask_extra_ticks_ = 0;
    fair_ema_ = 0.0;
    ewma_var_bps2_ = 4.0;
    trade_seen_since_snap_ = false;
    force_refresh_ = true;
    is_eliminated_ = false;
    position_qty_ = 0;
    wallet_balance_ = 0;
    unrealized_pnl_ = 0;
    has_account_state_ = false;
  }

  void on_account_state(const AccountStateEvent& ev) noexcept {
    if (ev.account_id != cfg_.account_id) return;
    position_qty_ = ev.position_qty;
    wallet_balance_ = ev.wallet_balance;
    unrealized_pnl_ = ev.unrealized_pnl;
    has_account_state_ = true;
    is_eliminated_ = (ev.is_eliminated != 0);
  }

  void on_external_index(const SetExternalIndexReq& req) noexcept {
    const PriceTick prev_idx = ext_index_price_;
    const bool ext_active = (req.index_price > 0) && ((req.mode_flags & 0x01U) != 0);
    ext_index_price_ = ext_active ? req.index_price : 0;
    ext_anchor_weight_ = std::clamp(
        static_cast<double>(req.anchor_weight_ppm) / static_cast<double>(kRateScale),
        0.0,
        1.0);
    ext_vol_bps_ = ext_active ? std::clamp(static_cast<double>(req.volatility_bps), 0.0, 2'000.0) : 0.0;
    if (ext_index_price_ > 0 && prev_idx > 0) {
      const double move_bps =
          std::abs(static_cast<double>(ext_index_price_ - prev_idx)) /
          static_cast<double>(prev_idx) * 10'000.0;
      if (move_bps >= 6.0) {
        force_refresh_ = true;
      }
    } else if (ext_index_price_ != prev_idx) {
      force_refresh_ = true;
    }
  }

  void set_position_qty(QtyLot pos) noexcept { position_qty_ = pos; }

  void on_trade(const TradeEvent& ev) noexcept {
    if (ev.maker_acct == cfg_.account_id) {
      // Maker filled on opposite side of aggressor
      const QtyLot delta = (ev.aggressor_side == Side::Buy) ? -ev.qty : ev.qty;
      position_qty_ += delta;
    } else if (ev.taker_acct == cfg_.account_id) {
      const QtyLot delta = (ev.aggressor_side == Side::Buy) ? ev.qty : -ev.qty;
      position_qty_ += delta;
    }
    trade_seen_since_snap_ = true;
    update_volatility(ev.price);
  }

  // Evaluates current book snapshot & toxicity; emits commands via callback:
  //   on_batch_cancel(const BatchCancelReq&)
  //   on_new_order(const NewOrderReq&)
  template <typename OnBatchCancelFn, typename OnNewOrderFn>
  void on_book_snapshot(const BookL2Snapshot& snap,
                        OnBatchCancelFn&& on_batch_cancel,
                        OnNewOrderFn&& on_new_order) {
    if (is_eliminated_) return;

    // Anchor fair mid elastically in pure endogenous mode (preventing zero-elasticity sweep teleporting
    // so aggressive sweeps naturally snap back and paint realistic upper/lower K-line wicks!),
    // or blend with external historical Spot Index Price in Scheme B Historical Arena!
    const PriceTick raw_local = snap.last_trade_price > 0
                                    ? snap.last_trade_price
                                    : (snap.mark_price > 0 ? snap.mark_price : snap.mid_price);
    PriceTick ref_mid = raw_local;
    if (ext_index_price_ > 0) {
      if (raw_local > 0) {
        ref_mid = std::max<PriceTick>(
            1,
            static_cast<PriceTick>(std::llround(
                ext_anchor_weight_ * static_cast<double>(ext_index_price_) +
                (1.0 - ext_anchor_weight_) * static_cast<double>(raw_local))));
      } else {
        ref_mid = ext_index_price_;
      }
      fair_ema_ = static_cast<double>(ref_mid);
      last_fair_trade_px_ = raw_local;
    } else if (raw_local > 0) {
      if (fair_ema_ <= 0.0 || (last_quote_ts_ns_ > 0 && snap.sim_ts_ns < last_quote_ts_ns_)) {
        fair_ema_ = static_cast<double>(raw_local);
        last_fair_trade_px_ = raw_local;
      } else if (trade_seen_since_snap_ || raw_local != last_fair_trade_px_) {
        // De-bias executed trade price by subtracting MM's OWN asymmetric inventory-retreat offset
        // so a fair 50/50 buy/sell flow hitting an asymmetric book NEVER creates a 100s self-propelled
        // pendulum drift (restores true martingale returns ret_ac1 ~ 0 & VR(k) ~ 1.0)!
        double implied_fair = static_cast<double>(raw_local);
        if (implied_fair > fair_ema_ && last_ask_extra_ticks_ > 0) {
          implied_fair = std::max(fair_ema_, implied_fair - static_cast<double>(last_ask_extra_ticks_));
        } else if (implied_fair < fair_ema_ && last_bid_extra_ticks_ > 0) {
          implied_fair = std::min(fair_ema_, implied_fair + static_cast<double>(last_bid_extra_ticks_));
        }
        // Trade-driven non-linear elastic fair value (NEVER drifts on idle empty snapshots):
        // - Small/normal drift (< 16 bps): responsive alpha=0.62 -> true martingale random walk
        // - Medium single-sweep spike (16-50 bps): elastic alpha=0.30 -> 70% snapback paints real wicks!
        // - Extreme black-swan shock (>= 50 bps): ramped alpha up to 0.70 -> tracks true crashes cleanly
        const double dev_bps =
            std::abs(implied_fair - fair_ema_) / std::max(1.0, fair_ema_) * 10'000.0;
        double alpha = 0.62;
        if (dev_bps >= 50.0) {
          alpha = std::clamp(0.35 + (dev_bps - 50.0) * 0.006, 0.35, 0.70);
        } else if (dev_bps >= 16.0) {
          alpha = 0.30;
        }
        fair_ema_ = (1.0 - alpha) * fair_ema_ + alpha * implied_fair;
        last_fair_trade_px_ = raw_local;
      }
      ref_mid = std::max<PriceTick>(1, static_cast<PriceTick>(std::llround(fair_ema_)));
    }
    if (ref_mid <= 0) return;

    // Feed ONLY executed perp trade price (snap.last_trade_price) into volatility tracker,
    // never blended ext_index_price_ -> eliminates Scheme B basis ping-pong while still
    // catching sudden local price sweeps even if caller only invokes on_book_snapshot()!
    if (snap.last_trade_price > 0 && snap.last_trade_price != last_price_) {
      update_volatility(snap.last_trade_price);
    } else if (!trade_seen_since_snap_) {
      ewma_var_bps2_ = std::max(4.0, 0.85 * ewma_var_bps2_);
    }
    trade_seen_since_snap_ = false;

    // Assess real-time toxicity from OFI and properly time-scaled volatility:
    // ext_vol_bps_ is a 5-minute (300s) bar range, so convert to ~1s equivalent (/ sqrt(300) ~= 18).
    // Only genuine local realized micro-shocks trigger PullAll; elevated 5m historical range
    // widens spreads defensively (DefensiveWiden) without evaporating the entire book!
    const int32_t ofi = snap.ofi_ppm;
    const double realized_vol_bps = std::sqrt(ewma_var_bps2_);
    const double ext_1s_vol_bps = ext_vol_bps_ / 18.0;
    const double vol_bps = std::max(realized_vol_bps, ext_1s_vol_bps);
    const int32_t pull_thresh = std::max<int32_t>(cfg_.toxicity_threshold_ppm, 850'000);
    const bool extreme_vol = (realized_vol_bps >= cfg_.vol_pull_threshold_bps);
    const bool elevated_vol = (vol_bps >= cfg_.vol_widen_threshold_bps);
    // Require BOTH extreme sell toxicity AND realized volatility jump before auto-pulling all bids
    // (prevents a calm-market 1s noise burst from creating an asymmetric downward bid vacuum!)
    const bool extreme_sell_dump = (ofi <= -pull_thresh) && elevated_vol;
    const bool moderate_toxic_flow = (std::abs(ofi) >= cfg_.toxicity_threshold_ppm);

    // Determine effective regime combining AI control plane + microsecond C++ reflex
    MMRegimeMode effective = cfg_.regime_mode;
    if (effective == MMRegimeMode::Normal) {
      if (extreme_vol) {
        effective = cfg_.allow_auto_bid_pull ? MMRegimeMode::PullAll : MMRegimeMode::DefensiveWiden;
      } else if (extreme_sell_dump && cfg_.allow_auto_bid_pull) {
        effective = MMRegimeMode::PullAllBids;
      } else if (moderate_toxic_flow || elevated_vol) {
        effective = MMRegimeMode::DefensiveWiden;
      }
    }

    const bool regime_changed = (effective != last_effective_regime_);
    const bool clock_rewound = (last_quote_ts_ns_ > 0 && snap.sim_ts_ns < last_quote_ts_ns_);
    const bool interval_elapsed =
        (last_quote_ts_ns_ == 0) || clock_rewound ||
        (snap.sim_ts_ns >= last_quote_ts_ns_ + cfg_.quote_refresh_ns);

    if (!regime_changed && !force_refresh_ && !interval_elapsed) {
      return;
    }

    last_effective_regime_ = effective;
    last_quote_ts_ns_ = snap.sim_ts_ns;
    force_refresh_ = false;

    const bool is_normal_vol = (!extreme_vol && !elevated_vol && !moderate_toxic_flow);

    // 1. Handle immediate defensive quote pulls (single-frame BatchCancel!)
    if (effective == MMRegimeMode::PullAll) {
      BatchCancelReq bc{};
      bc.account_id = cfg_.account_id;
      bc.side_filter = SideFilter::Both;
      on_batch_cancel(bc);
      ++toxicity_pull_count_;
      sla_.record_sample(is_normal_vol, false, 0);
      return;
    }

    if (effective == MMRegimeMode::AggressiveUnwind) {
      BatchCancelReq bc{};
      bc.account_id = cfg_.account_id;
      bc.side_filter = SideFilter::Both;
      on_batch_cancel(bc);
      const bool has_opp_liq =
          (position_qty_ > 0) ? (snap.best_bid > 0) : (position_qty_ < 0 ? (snap.best_ask > 0) : false);
      if (position_qty_ != 0 && has_opp_liq) {
        const QtyLot abs_pos = abs_i64(position_qty_);
        const Side uw_side = (position_qty_ > 0) ? Side::Sell : Side::Buy;
        const auto& opp_levels = (uw_side == Side::Sell) ? snap.bids : snap.asks;
        const uint32_t opp_cnt = std::min<uint32_t>(
            3U, static_cast<uint32_t>((uw_side == Side::Sell) ? snap.bid_levels_count : snap.ask_levels_count));
        QtyLot opp_depth = 0;
        for (uint32_t i = 0; i < opp_cnt; ++i) {
          opp_depth += opp_levels[i].qty;
        }
        QtyLot uw_qty = std::min(abs_pos, std::max<QtyLot>(kQtyScale, abs_pos / 2));
        // When L2 opposing depth is known, cap clip to 50% of top-3 depth so unwind doesn't wipe the book
        if (opp_depth > 0) {
          uw_qty = std::min(uw_qty, std::max<QtyLot>(kQtyScale, opp_depth / 2));
          uw_qty = std::min(uw_qty, abs_pos);
        }
        NewOrderReq unwind{};
        unwind.client_order_id = ++next_coid_;
        unwind.account_id = cfg_.account_id;
        unwind.side = uw_side;
        unwind.order_type = OrderType::Market;
        unwind.tif = TimeInForce::IOC;
        unwind.flags = static_cast<uint8_t>(OrderFlags::ReduceOnly);
        unwind.price = 0;
        unwind.qty = uw_qty;
        on_new_order(unwind);
        sla_.record_sample(is_normal_vol, false, 0);
        return;
      }
      // Vacuum safety fallback: if opposing depth is empty (or already flat), NEVER leave a 0/0 book!
      // Fall through to passive quoting (defensive if still holding inventory, normal if flat).
      effective = (position_qty_ != 0) ? MMRegimeMode::DefensiveWiden : MMRegimeMode::Normal;
    } else {
      // Cancel stale ladder before posting updated quotes
      BatchCancelReq bc{};
      bc.account_id = cfg_.account_id;
      bc.side_filter = SideFilter::Both;
      on_batch_cancel(bc);
    }

    // Preserve healthy dollar depth & inventory limits symmetrically across BOTH crashes ($1 LUNA)
    // AND multi-fold rallies ($50k-$100k short squeezes) so high prices never cause margin starvation!
    const double px_notional_mult = std::clamp(
        1'000'000.0 / static_cast<double>(std::max<PriceTick>(10'000, ref_mid)), 0.02, 40.0);
    const QtyLot soft_cap = std::max<QtyLot>(
        kQtyScale * 5,
        static_cast<QtyLot>(
            std::llround(static_cast<double>(cfg_.max_inventory_qty) * px_notional_mult)));
    const QtyLot hard_cap = soft_cap * 3;
    const QtyLot abs_pos = abs_i64(position_qty_);
    bool quote_bids = (effective != MMRegimeMode::PullAllBids) &&
                      (position_qty_ < hard_cap);
    bool quote_asks = (position_qty_ > -hard_cap);
    if (effective == MMRegimeMode::PullAllBids) {
      ++toxicity_pull_count_;
    }

    // Optional gentle healthy-book emergency inventory trim (primary MM1 only, NEVER into wide vacuum!).
    // Runs after BatchCancel so it never self-trades, and caps clip at 25% of opposing top-3 book depth.
    if (cfg_.enable_emergency_rebalance &&
        (effective == MMRegimeMode::Normal || effective == MMRegimeMode::DefensiveWiden) &&
        abs_pos > soft_cap * 2 &&
        snap.best_bid > 0 && snap.best_ask > 0 &&
        snap.spread_bps_x100 > 0 && snap.spread_bps_x100 <= 2'500) {
      if (last_rebalance_ts_ns_ > snap.sim_ts_ns) {
        last_rebalance_ts_ns_ = 0;
      }
      if (last_rebalance_ts_ns_ == 0 ||
          snap.sim_ts_ns >= last_rebalance_ts_ns_ + cfg_.rebalance_cooldown_ns) {
        const Side trim_side = (position_qty_ > 0) ? Side::Sell : Side::Buy;
        const auto& opp_levels = (trim_side == Side::Sell) ? snap.bids : snap.asks;
        const uint32_t opp_cnt = std::min<uint32_t>(
            3U, static_cast<uint32_t>((trim_side == Side::Sell) ? snap.bid_levels_count : snap.ask_levels_count));
        QtyLot opp_depth = 0;
        for (uint32_t i = 0; i < opp_cnt; ++i) {
          opp_depth += opp_levels[i].qty;
        }
        if (opp_depth >= kQtyScale * 20) {
          const QtyLot excess = abs_pos - soft_cap;
          const QtyLot desired = std::min(excess / 8, std::max<QtyLot>(kQtyScale, soft_cap / 8));
          const QtyLot clip = std::min({abs_pos, desired, opp_depth / 4});
          if (clip >= kQtyScale) {
            NewOrderReq trim{};
            trim.client_order_id = ++next_coid_;
            trim.account_id = cfg_.account_id;
            trim.side = trim_side;
            trim.order_type = OrderType::Market;
            trim.tif = TimeInForce::IOC;
            trim.flags = static_cast<uint8_t>(OrderFlags::ReduceOnly);
            trim.price = 0;
            trim.qty = clip;
            on_new_order(trim);
            last_rebalance_ts_ns_ = snap.sim_ts_ns;
          }
        }
      }
    }

    // 2. Volatility-adaptive Avellaneda-Stoikov spread & unconstrained inventory skew
    double spread_mult = static_cast<double>(cfg_.spread_mult_ppm) / kRateScale;
    double depth_scale = static_cast<double>(cfg_.depth_scale_ppm) / kRateScale;
    if (effective == MMRegimeMode::DefensiveWiden) {
      spread_mult *= 2.2;
      depth_scale *= 0.42;
    } else if (effective == MMRegimeMode::PullAllBids) {
      spread_mult *= 2.0;
      depth_scale *= 0.4;
    }

    // Smooth realized-volatility surcharge starting above 7 bps so calm trading preserves
    // competitive tight 2-4 bps spreads while real vol spikes widen smoothly within SLA.
    const double vol_markup_bps =
        std::clamp(std::max(0.0, vol_bps - 7.0) * 0.35, 0.0, 12.0);
    const double base_spread_bps = std::clamp(
        (static_cast<double>(cfg_.base_spread_bps_x100) / 100.0 + vol_markup_bps) * spread_mult,
        1.6,
        300.0);
    const double half_spread_bps = std::max(0.8, base_spread_bps * 0.5);
    const double step_bps = std::clamp(
        (static_cast<double>(cfg_.level_step_bps_x100) / 100.0) * std::max(1.0, spread_mult * 0.8),
        0.8,
        80.0);

    const double gamma = static_cast<double>(cfg_.inventory_skew_gamma_ppm) / kRateScale;
    const double q_norm = std::clamp(
        static_cast<double>(position_qty_) /
            std::max<double>(1.0, static_cast<double>(soft_cap)),
        -2.5,
        2.5);
    const double abs_q = std::abs(q_norm);
    const double sigma_bps = std::clamp(vol_bps, 3.0, 40.0);

    // Non-crossing Avellaneda-Stoikov skew (eliminates self-propelled endogenous conveyor-belt
    // rockets/slides AND prevents MM-1/MM-2 cross-inventory 0.00bps spread collisions!):
    // - In pure endogenous mode (no external anchor), reservation shift is strictly bounded within
    //   half_spread_bps so best_bid_q < ref_mid < best_ask_q ALWAYS holds!
    // - Inventory control is achieved cleanly via asymmetric retreat on the inventory-increasing
    //   side (+0 -> +18 bps wider, size 1.0x -> 0.15x) + tight touch & +45% boosted size on the
    //   inventory-reducing side so MM unwinds AT a positive spread + maker rebate without carving
    //   synthetic exponential bid caves!
    const double min_touch_bps = std::min(half_spread_bps * 0.45, 0.8);
    const double max_non_cross_skew_bps = std::max(0.0, half_spread_bps - min_touch_bps);
    const double max_skew_bps =
        (ext_index_price_ > 0)
            ? std::clamp(half_spread_bps * 1.5 + 4.0, 4.0, 24.0)
            : max_non_cross_skew_bps;
    const double raw_skew_bps = gamma * q_norm * (14.0 + (sigma_bps * sigma_bps) * 0.04);
    const double skew_bps = std::clamp(raw_skew_bps, -max_skew_bps, max_skew_bps);
    const PriceTick reservation_px = std::max<PriceTick>(
        1,
        ref_mid - static_cast<PriceTick>(std::llround(
                      static_cast<double>(ref_mid) * skew_bps / 10'000.0)));

    // Progressive asymmetric quoting starting above 35% of soft_cap:
    // - Inventory-increasing side widens (+0 -> +18 bps) & shrinks size (1.0x -> 0.15x)
    // - Inventory-reducing side tightens toward ref_mid & boosts size (1.0x -> 1.45x) for passive unwind
    const double excess_q = std::max(0.0, abs_q - 0.35);
    const double penalty_frac = std::clamp(excess_q / 1.15, 0.0, 1.0);
    const double long_penalty = (position_qty_ > 0) ? penalty_frac : 0.0;
    const double short_penalty = (position_qty_ < 0) ? penalty_frac : 0.0;
    const double bid_extra_bps = long_penalty * 18.0;
    const double ask_extra_bps = short_penalty * 18.0;
    last_bid_extra_ticks_ = static_cast<PriceTick>(
        std::llround(static_cast<double>(ref_mid) * bid_extra_bps / 10'000.0));
    last_ask_extra_ticks_ = static_cast<PriceTick>(
        std::llround(static_cast<double>(ref_mid) * ask_extra_bps / 10'000.0));
    const double bid_size_scale = (position_qty_ > 0)
                                      ? (1.0 - 0.85 * long_penalty)
                                      : (1.0 + 0.45 * short_penalty);
    const double ask_size_scale = (position_qty_ < 0)
                                      ? (1.0 - 0.85 * short_penalty)
                                      : (1.0 + 0.45 * long_penalty);

    // Center quotes directly around reservation_px while enforcing strict non-crossing around ref_mid
    // in endogenous mode (guarantees best_bid_q <= ref_mid - 1 && best_ask_q >= ref_mid + 1)
    const PriceTick bid_half_ticks = std::max<PriceTick>(
        1,
        static_cast<PriceTick>(std::llround(
            static_cast<double>(ref_mid) * (half_spread_bps + bid_extra_bps) / 10'000.0)));
    const PriceTick ask_half_ticks = std::max<PriceTick>(
        1,
        static_cast<PriceTick>(std::llround(
            static_cast<double>(ref_mid) * (half_spread_bps + ask_extra_bps) / 10'000.0)));
    PriceTick best_bid_q = (reservation_px > bid_half_ticks) ? (reservation_px - bid_half_ticks) : 1;
    PriceTick best_ask_q = std::max<PriceTick>(best_bid_q + 1, reservation_px + ask_half_ticks);
    if (ext_index_price_ == 0 && ref_mid > 2) {
      const PriceTick min_side_ticks = std::max<PriceTick>(
          1,
          static_cast<PriceTick>(std::llround(static_cast<double>(ref_mid) * min_touch_bps / 10'000.0)));
      if (best_bid_q >= ref_mid - min_side_ticks) {
        best_bid_q = std::max<PriceTick>(1, ref_mid - min_side_ticks);
      }
      if (best_ask_q <= ref_mid + min_side_ticks) {
        best_ask_q = ref_mid + min_side_ticks;
      }
    }

    // Book-aware PostOnly anti-crossing clamp: prevents permanent PostOnlyWouldCross deadlock
    // when another MM or resting 3rd-party GTC order sits across ref_mid!
    if (snap.best_ask > 0 && best_bid_q >= snap.best_ask) {
      if (snap.best_ask > 1) {
        best_bid_q = snap.best_ask - 1;
      } else {
        quote_bids = false;
      }
    }
    if (snap.best_bid > 0 && best_ask_q <= snap.best_bid) {
      best_ask_q = snap.best_bid + 1;
    }
    if (quote_bids && best_ask_q <= best_bid_q) {
      best_ask_q = best_bid_q + 1;
    }

    const int32_t quoted_spread_bps =
        static_cast<int32_t>(std::llround(static_cast<double>(best_ask_q - best_bid_q) * 10'000.0 /
                                          static_cast<double>(ref_mid)));
    const int32_t min_2tick_bps = static_cast<int32_t>(
        std::ceil(20'000.0 / static_cast<double>(std::max<PriceTick>(1, ref_mid))));

    const uint32_t levels = std::max<uint32_t>(1, cfg_.num_levels);

    // Equity & free-margin-aware ladder scaling:
    // Prevents total quote rejection (InsufficientMargin) after heavy drawdowns or 5x rallies!
    // Inventory-reducing quotes (strictly_reducing in RiskEngine) need ZERO extra initial margin
    // as long as cumulative reducing quotes <= |position_qty_|.
    double bid_margin_scale = 1.0;
    double ask_margin_scale = 1.0;
    QtyLot bid_qty_cap = std::numeric_limits<QtyLot>::max();
    QtyLot ask_qty_cap = std::numeric_limits<QtyLot>::max();
    QtyLot min_order_lot = kQtyScale;

    if (has_account_state_) {
      const double equity_usd =
          static_cast<double>(wallet_balance_ + unrealized_pnl_) / static_cast<double>(kQuoteScale);
      const double px_usd =
          std::max(0.01, static_cast<double>(ref_mid) / static_cast<double>(kPriceScale));
      const double imr = std::clamp(
          static_cast<double>(cfg_.imr_ppm) / static_cast<double>(kRateScale), 0.01, 1.0);
      // 22% safety cushion covers price ticks + taker fee reserve in RiskEngine::check_new_order
      const double max_gross_usd = std::max(0.0, (equity_usd / imr) * 0.78);
      const double pos_usd =
          (static_cast<double>(abs_pos) / static_cast<double>(kQtyScale)) * px_usd;
      const double free_notional_usd = std::max(0.0, max_gross_usd - pos_usd);
      const double free_contracts = free_notional_usd / px_usd;
      const QtyLot free_lots =
          static_cast<QtyLot>(std::floor(free_contracts * static_cast<double>(kQtyScale)));

      double planned_bid_lots = 0.0;
      double planned_ask_lots = 0.0;
      for (uint32_t lvl = 0; lvl < levels; ++lvl) {
        const double lvl_mult =
            (1.0 + 0.2 * static_cast<double>(lvl)) * depth_scale * px_notional_mult;
        if (quote_bids) {
          planned_bid_lots += static_cast<double>(cfg_.base_level_qty) * lvl_mult * bid_size_scale;
        }
        if (quote_asks) {
          planned_ask_lots += static_cast<double>(cfg_.base_level_qty) * lvl_mult * ask_size_scale;
        }
      }

      // Compute side caps: reducing side gets |pos| + free_lots (strictly_reducing uses 0 margin!)
      const QtyLot max_bid_lots = (position_qty_ < 0)
                                      ? (abs_pos + free_lots)
                                      : free_lots;
      const QtyLot max_ask_lots = (position_qty_ > 0)
                                      ? (abs_pos + free_lots)
                                      : free_lots;

      const QtyLot min_viable_lot = (px_usd >= 20'000.0) ? (kQtyScale / 10) : (kQtyScale / 4);
      if (quote_bids) {
        if (max_bid_lots < min_viable_lot) {
          quote_bids = false;
        } else if (planned_bid_lots > static_cast<double>(max_bid_lots) && planned_bid_lots > 1.0) {
          bid_margin_scale = static_cast<double>(max_bid_lots) / planned_bid_lots;
          bid_qty_cap = max_bid_lots;
          min_order_lot = std::min(min_order_lot, min_viable_lot);
        }
      }
      if (quote_asks) {
        if (max_ask_lots < min_viable_lot) {
          quote_asks = false;
        } else if (planned_ask_lots > static_cast<double>(max_ask_lots) && planned_ask_lots > 1.0) {
          ask_margin_scale = static_cast<double>(max_ask_lots) / planned_ask_lots;
          ask_qty_cap = max_ask_lots;
          min_order_lot = std::min(min_order_lot, min_viable_lot);
        }
      }
    }

    QtyLot emitted_bid_lots = 0;
    QtyLot emitted_ask_lots = 0;
    bool posted_any_bid = false;
    bool posted_any_ask = false;

    for (uint32_t lvl = 0; lvl < levels; ++lvl) {
      const PriceTick raw_offset = static_cast<PriceTick>(
          std::llround(static_cast<double>(ref_mid) * (step_bps * lvl) / 10'000.0));
      // Guarantee distinct price ticks per level even at ultra-low LUNA $1.00 prices!
      const PriceTick offset_ticks = std::max<PriceTick>(static_cast<PriceTick>(lvl), raw_offset);
      // Deeper levels carry gradually larger size (1.0x -> 2.4x)
      const double lvl_size_mult = (1.0 + 0.2 * static_cast<double>(lvl)) * depth_scale * px_notional_mult;

      if (quote_bids && best_bid_q > offset_ticks && emitted_bid_lots < bid_qty_cap) {
        QtyLot bid_qty = std::max<QtyLot>(
            min_order_lot,
            static_cast<QtyLot>(std::llround(
                static_cast<double>(cfg_.base_level_qty) * lvl_size_mult * bid_size_scale * bid_margin_scale)));
        const QtyLot rem_bid = bid_qty_cap - emitted_bid_lots;
        if (bid_qty > rem_bid) bid_qty = rem_bid;
        if (bid_qty >= min_order_lot) {
          const PriceTick bp = best_bid_q - offset_ticks;
          NewOrderReq ord{};
          ord.client_order_id = ++next_coid_;
          ord.account_id = cfg_.account_id;
          ord.side = Side::Buy;
          ord.order_type = OrderType::Limit;
          ord.tif = TimeInForce::PostOnly;
          ord.price = bp;
          ord.qty = bid_qty;
          on_new_order(ord);
          emitted_bid_lots += bid_qty;
          posted_any_bid = true;
        }
      }

      if (quote_asks && emitted_ask_lots < ask_qty_cap) {
        QtyLot ask_qty = std::max<QtyLot>(
            min_order_lot,
            static_cast<QtyLot>(std::llround(
                static_cast<double>(cfg_.base_level_qty) * lvl_size_mult * ask_size_scale * ask_margin_scale)));
        const QtyLot rem_ask = ask_qty_cap - emitted_ask_lots;
        if (ask_qty > rem_ask) ask_qty = rem_ask;
        if (ask_qty >= min_order_lot) {
          const PriceTick ap = best_ask_q + offset_ticks;
          NewOrderReq ord{};
          ord.client_order_id = ++next_coid_;
          ord.account_id = cfg_.account_id;
          ord.side = Side::Sell;
          ord.order_type = OrderType::Limit;
          ord.tif = TimeInForce::PostOnly;
          ord.price = ap;
          ord.qty = ask_qty;
          on_new_order(ord);
          emitted_ask_lots += ask_qty;
          posted_any_ask = true;
        }
      }
    }

    sla_.record_sample(is_normal_vol, posted_any_bid && posted_any_ask, quoted_spread_bps, min_2tick_bps);
  }

  [[nodiscard]] const MMConfig& config() const noexcept { return cfg_; }
  [[nodiscard]] const MMObligationSLA& sla() const noexcept { return sla_; }
  [[nodiscard]] MMRegimeMode effective_regime() const noexcept { return last_effective_regime_; }
  [[nodiscard]] uint64_t toxicity_pull_count() const noexcept { return toxicity_pull_count_; }
  [[nodiscard]] QtyLot position_qty() const noexcept { return position_qty_; }

private:
  void update_volatility(PriceTick px) noexcept {
    if (px <= 0) return;
    if (last_price_ > 0) {
      // Subtract 1 tick of quantization noise so LUNA $1.00 bid/ask bounce doesn't look like 100 bps!
      const PriceTick diff = abs_i64(px - last_price_);
      const PriceTick eff_diff = (diff > 1) ? (diff - 1) : 0;
      const double ret_bps =
          (static_cast<double>(eff_diff) / static_cast<double>(last_price_)) * 10'000.0;
      const double sq = ret_bps * ret_bps;
      // Fast EWMA variance (alpha = 0.15); quiet zero-return ticks naturally decay realized vol!
      ewma_var_bps2_ = std::max(4.0, 0.85 * ewma_var_bps2_ + 0.15 * sq);
    }
    last_price_ = px;
  }

  MMConfig cfg_{};
  MMObligationSLA sla_{};
  MMRegimeMode last_effective_regime_ = MMRegimeMode::Normal;
  QtyLot position_qty_ = 0;
  QuoteAmount wallet_balance_ = 0;
  QuoteAmount unrealized_pnl_ = 0;
  bool has_account_state_ = false;
  bool is_eliminated_ = false;
  bool force_refresh_ = true;
  bool trade_seen_since_snap_ = false;
  PriceTick last_price_ = 0;
  PriceTick last_fair_trade_px_ = 0;
  PriceTick last_bid_extra_ticks_ = 0;
  PriceTick last_ask_extra_ticks_ = 0;
  double fair_ema_ = 0.0;
  PriceTick ext_index_price_ = 0;
  double ext_anchor_weight_ = 0.0;
  double ext_vol_bps_ = 0.0;
  double ewma_var_bps2_ = 9.0; // Initial 3 bps std
  SimTimeNs last_quote_ts_ns_ = 0;
  SimTimeNs last_rebalance_ts_ns_ = 0;
  ClientOrderId next_coid_ = 100'000;
  uint64_t toxicity_pull_count_ = 0;
};

} // namespace swanpit::bots
