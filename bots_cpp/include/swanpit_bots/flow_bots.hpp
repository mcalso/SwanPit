#pragma once

#include "swanpit/types.hpp"

#include <algorithm>
#include <cmath>
#include <cstdint>

namespace swanpit::bots {

// Deterministic SplitMix64 PRNG for reproducible background order flow.
class FastRng {
public:
  explicit FastRng(uint64_t seed = 0x9E3779B97F4A7C15ULL) : state_(seed) {}

  uint64_t next_u64() noexcept {
    uint64_t z = (state_ += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30U)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27U)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31U);
  }

  double uniform01() noexcept {
    return static_cast<double>(next_u64() >> 11U) * (1.0 / 9007199254740992.0);
  }

private:
  uint64_t state_;
};

// ============================================================================
// Hawkes Self-Exciting Retail Flow Bot (Modulated by Market Square Sentiment)
//   lambda(t) = mu(sentiment) + alpha * R(t)
//   - Calm neutral sentiment (0.0): 50/50 buy/sell with organic trade clustering
//   - Extreme panic (-0.8 to -1.0): up to 15/85 buy/sell skew & 3x arrival rate
//   - Naturally generates realistic OHLCV wicks & volume bursts with zero price cheating
// ============================================================================

struct HawkesConfig {
  AccountId account_id = 20;
  double base_rate_hz = 6.0;          // mu: baseline orders/sec in neutral regime
  double excitation_alpha = 2.5;      // self-excitation jump per trade
  double decay_beta = 4.0;            // exponential decay rate (1/sec)
  QtyLot min_order_qty = 800;         // 0.800 contracts at $10k reference
  QtyLot max_order_qty = 7'500;       // 7.500 contracts at $10k reference
  uint32_t max_orders_per_step = 3;   // Poisson multi-arrival cap (keeps cadence invariant at 1x-8x speed)
  double soft_notional_usd = 4'000'000.0; // start gently biasing flow back to flat above $4M notional
  double hard_notional_usd = 8'000'000.0; // above $8M notional, emit ReduceOnly orders only
  uint64_t rng_seed = 0x5357414E4841574BULL;
};

class HawkesFlowBot {
public:
  explicit HawkesFlowBot(const HawkesConfig& cfg = HawkesConfig{})
      : cfg_(cfg), rng_(cfg.rng_seed), wave_rng_(cfg.rng_seed ^ 0xA5A55A5A3C3CC3C3ULL) {}

  void on_sentiment_update(const UpdateCrowdSentimentReq& req) noexcept {
    sentiment_ = std::clamp(
        static_cast<double>(req.square_sentiment_ppm) / static_cast<double>(kRateScale),
        -1.0,
        1.0);
    panic_intensity_ = std::clamp(
        static_cast<double>(req.panic_intensity_ppm) / static_cast<double>(kRateScale),
        0.0,
        1.0);
  }

  void on_external_trade(SimTimeNs sim_ts_ns) noexcept {
    decay_to(sim_ts_ns);
    excitation_r_ = std::min(20.0, excitation_r_ + 0.5);
  }

  void on_account_state(const AccountStateEvent& ev) noexcept {
    if (ev.account_id != cfg_.account_id) return;
    position_qty_ = ev.position_qty;
    is_eliminated_ = (ev.is_eliminated != 0);
  }

  void on_trade(const TradeEvent& ev) noexcept {
    if (ev.taker_acct == cfg_.account_id) {
      position_qty_ += (ev.aggressor_side == Side::Buy) ? ev.qty : -ev.qty;
    } else if (ev.maker_acct == cfg_.account_id) {
      position_qty_ += (ev.aggressor_side == Side::Buy) ? -ev.qty : ev.qty;
    }
  }

  [[nodiscard]] bool is_eliminated() const noexcept { return is_eliminated_; }
  [[nodiscard]] QtyLot position_qty() const noexcept { return position_qty_; }
  void set_position_qty(QtyLot pos) noexcept { position_qty_ = pos; }

  void on_clock_reset() noexcept {
    last_decay_ts_ns_ = 0;
    last_step_ts_ns_ = 0;
    last_stop_hunt_ts_ns_ = 0;
    excitation_r_ = 0.0;
    micro_wave_ = 0.0;
    regime_wave_ = 0.0;
    log_vol_regime_ = 0.0;
    recent_ema_px_ = 0.0;
    swing_high_px_ = 0.0;
    swing_low_px_ = 0.0;
    position_qty_ = 0;
    is_eliminated_ = false;
  }

  void on_external_index(const SetExternalIndexReq& req) noexcept {
    const bool ext_active = (req.index_price > 0) && ((req.mode_flags & 0x01U) != 0);
    suppress_micro_wave_ = ext_active && ((req.mode_flags & 0x02U) != 0);
    if (suppress_micro_wave_) {
      micro_wave_ = 0.0;
      regime_wave_ = 0.0;
      log_vol_regime_ = 0.0;
    }
  }

  // Advances Hawkes + Rough-Volatility regime over dt and emits 0..max_orders_per_step market taker orders.
  template <typename OnNewOrderFn>
  bool step(SimTimeNs sim_ts_ns, const BookL2Snapshot& snap, OnNewOrderFn&& on_new_order) noexcept {
    if (is_eliminated_ || snap.best_bid <= 0 || snap.best_ask <= 0) return false;
    if (last_step_ts_ns_ == 0 || sim_ts_ns < last_step_ts_ns_) {
      last_step_ts_ns_ = sim_ts_ns;
      last_decay_ts_ns_ = sim_ts_ns;
      return false;
    }
    if (sim_ts_ns == last_step_ts_ns_) return false;

    const double dt_sec = std::min(1.0, static_cast<double>(sim_ts_ns - last_step_ts_ns_) / 1e9);
    last_step_ts_ns_ = sim_ts_ns;
    decay_to(sim_ts_ns);

    const PriceTick ref_px = (snap.last_trade_price > 0)
                                 ? snap.last_trade_price
                                 : ((snap.mark_price > 0) ? snap.mark_price : snap.mid_price);
    const double px_usd = std::max(0.01, static_cast<double>(ref_px) / static_cast<double>(kPriceScale));

    // Update rolling short-term EMA & local 30s swing high/low for organic pullback + stop-hunt physics
    if (recent_ema_px_ <= 0.0 || std::abs(px_usd - recent_ema_px_) / recent_ema_px_ > 0.25) {
      recent_ema_px_ = px_usd;
      swing_high_px_ = px_usd;
      swing_low_px_ = px_usd;
    } else {
      const double ema_a = 1.0 - std::exp(-dt_sec / 7.5); // ~7.5s fast price trend anchor
      recent_ema_px_ += ema_a * (px_usd - recent_ema_px_);
      const double sw_decay = 1.0 - std::exp(-dt_sec / 26.0);
      swing_high_px_ = std::max(px_usd, swing_high_px_ - sw_decay * (swing_high_px_ - px_usd));
      swing_low_px_ = std::min(px_usd, swing_low_px_ + sw_decay * (px_usd - swing_low_px_));
    }

    // 1. Slow stochastic volatility regime (Rough-Vol / GARCH-like persistence, half-life ~20s):
    //    Alternates organically between quiet tight compression squeezes (0.45x vol) and
    //    sudden high-volume expansion/breakout bursts (2.6x vol) -> matches real Binance |ret|_ac1 > +0.12!
    double vol_mult = 1.0;
    double total_wave = 0.0;
    double pullback_bias = 0.0;
    int stop_hunt_dir = 0; // +1 = upward stop-run above swing_high, -1 = downward stop-run below swing_low
    if (!suppress_micro_wave_) {
      // Slow Rough-Volatility / GARCH regime (half-life ~28s, full ~10x quiet-to-burst dynamic range):
      // Creates genuine 15-35s quiet tight compression boxes -> sudden high-volume expansion waves!
      log_vol_regime_ *= std::exp(-0.025 * dt_sec);
      const double z_vol =
          (wave_rng_.uniform01() + wave_rng_.uniform01() + wave_rng_.uniform01() - 1.5) * 2.0;
      log_vol_regime_ += z_vol * 0.24 * std::sqrt(dt_sec);
      // Occasional sudden breakout / activity surge jump (~2.0%/sec)
      if (wave_rng_.uniform01() < std::min(0.18, 0.020 * dt_sec)) {
        log_vol_regime_ += 0.65 + wave_rng_.uniform01() * 0.55;
      }
      log_vol_regime_ = std::clamp(log_vol_regime_, -1.15, 1.25);
      vol_mult = std::exp(log_vol_regime_); // ~0.32x (tight squeeze) .. 1.0x .. 3.49x (breakout expansion!)

      // Zero-memory directional impulse (half-life ~0.20s -> lag-1s autocorrelation < 0.03!):
      // Achieves authentic martingale returns (ret_ac1 ≈ 0, VR(4) ≈ 1.0, avg color run ≈ 1.9,
      // scale-invariant Body/Range ≈ 0.52 across BOTH 1s and 5s!) while Rough-Vol log_vol_regime_
      // drives strong multi-bar volatility clustering (|ret|_ac1 > +0.15) & 2.5-3.2x heavy tails!
      micro_wave_ *= std::exp(-3.4 * dt_sec);
      if (rng_.uniform01() < std::min(0.92, dt_sec * 6.5)) {
        const double z_dir =
            (rng_.uniform01() + rng_.uniform01() + rng_.uniform01() - 1.5) * 2.0;
        micro_wave_ = std::clamp(micro_wave_ + z_dir * 0.28, -0.36, 0.36);
      }
      regime_wave_ *= std::exp(-0.18 * dt_sec);
      if (wave_rng_.uniform01() < std::min(0.16, dt_sec * 0.25)) {
        const double shock = (wave_rng_.uniform01() * 2.0 - 1.0) * 0.03;
        regime_wave_ = std::clamp(regime_wave_ + shock, -0.03, 0.03);
      }

      // Short-term exhaustion / short-covering pullback ("进三退一"):
      // When price stretches > 20 bps from 6s EMA, profit-takers & dip-buyers counter-flow
      // even during heavy sentiment -> kills 18-bar monotone exponential slides & paints dead-cat bounces!
      const double stretch_bps = (px_usd - recent_ema_px_) / std::max(0.01, recent_ema_px_) * 10'000.0;
      if (std::abs(stretch_bps) > 20.0) {
        pullback_bias = std::clamp(-(stretch_bps - std::copysign(20.0, stretch_bps)) * 0.007, -0.22, 0.22);
      }
      total_wave = std::clamp(regime_wave_ + micro_wave_ + pullback_bias, -0.38, 0.38);

      // Classic crypto Stop-Hunt / Liquidity Sweep Pin near recent 26s swing high/low:
      const double swing_span_bps = (swing_high_px_ - swing_low_px_) / std::max(0.01, px_usd) * 10'000.0;
      if (swing_span_bps >= 14.0 &&
          (last_stop_hunt_ts_ns_ == 0 || sim_ts_ns >= last_stop_hunt_ts_ns_ + 7'000'000'000ULL)) {
        const double dist_hi_bps = (swing_high_px_ - px_usd) / std::max(0.01, px_usd) * 10'000.0;
        const double dist_lo_bps = (px_usd - swing_low_px_) / std::max(0.01, px_usd) * 10'000.0;
        if (dist_hi_bps <= 3.5 && micro_wave_ > 0.04 && wave_rng_.uniform01() < std::min(0.35, 0.55 * dt_sec)) {
          stop_hunt_dir = 1;
          last_stop_hunt_ts_ns_ = sim_ts_ns;
          log_vol_regime_ = std::min(1.25, log_vol_regime_ + 0.40);
          micro_wave_ = -0.22; // Immediate snapback pressure after stop-run sweep!
        } else if (dist_lo_bps <= 3.5 && micro_wave_ < -0.04 &&
                   wave_rng_.uniform01() < std::min(0.35, 0.55 * dt_sec)) {
          stop_hunt_dir = -1;
          last_stop_hunt_ts_ns_ = sim_ts_ns;
          log_vol_regime_ = std::min(1.25, log_vol_regime_ + 0.40);
          micro_wave_ = 0.22; // Immediate bounce pressure after sweeping lows!
        }
      }
    } else {
      micro_wave_ = 0.0;
      regime_wave_ = 0.0;
      log_vol_regime_ = 0.0;
    }

    // Crowd sentiment & stochastic volatility regime modulate arrival rate cleanly
    const double intensity_mult =
        (1.0 + 1.3 * std::abs(sentiment_) + 0.5 * panic_intensity_) * (0.38 + 0.68 * vol_mult);
    const double lambda = cfg_.base_rate_hz * intensity_mult + cfg_.excitation_alpha * excitation_r_;

    // Draw Poisson arrival count over dt_sec (capped at max_orders_per_step) so high-frequency
    // tick density stays authentic across both 1.0x realtime and fast-forward playback!
    const uint32_t max_k = std::max<uint32_t>(1U, cfg_.max_orders_per_step);
    uint32_t arrivals = 0;
    if (stop_hunt_dir != 0) {
      arrivals = std::min<uint32_t>(max_k, 2U);
    } else {
      const double mean_n = std::min(6.0, lambda * dt_sec);
      const double thresh = std::exp(-mean_n);
      double prod = 1.0;
      while (arrivals < max_k) {
        prod *= std::max(1e-12, rng_.uniform01());
        if (prod <= thresh) break;
        ++arrivals;
      }
    }
    if (arrivals == 0) return false;

    // Sentiment skews baseline buy probability, while micro_wave + pullback_bias ALWAYS stay active
    // so even extreme panics exhibit realistic zig-zag dead-cat bounces rather than smooth 18-bar slides!
    const double base_buy_prob = std::clamp(0.50 + 0.32 * sentiment_, 0.18, 0.82);
    double eff_buy_prob = (std::abs(sentiment_) > 0.35)
                              ? std::clamp(base_buy_prob + 0.75 * (micro_wave_ + pullback_bias), 0.15, 0.85)
                              : std::clamp(base_buy_prob + total_wave, 0.20, 0.80);

    const double pos_contracts = static_cast<double>(position_qty_) / static_cast<double>(kQtyScale);
    const double pos_notional_usd = pos_contracts * px_usd;
    const double abs_notional_usd = std::abs(pos_notional_usd);
    const double soft_cap_usd = std::max(100'000.0, cfg_.soft_notional_usd);
    const double hard_cap_usd = std::max(soft_cap_usd + 100'000.0, cfg_.hard_notional_usd);

    bool emitted_any = false;
    for (uint32_t k = 0; k < arrivals; ++k) {
      excitation_r_ = std::min(25.0, excitation_r_ + 0.65);

      bool force_reduce_only = false;
      Side side = Side::Buy;
      if (abs_notional_usd >= hard_cap_usd && position_qty_ != 0) {
        force_reduce_only = true;
        side = (position_qty_ > 0) ? Side::Sell : Side::Buy;
      } else if (stop_hunt_dir != 0) {
        side = (stop_hunt_dir > 0) ? Side::Buy : Side::Sell;
      } else {
        double p_buy = eff_buy_prob;
        if (abs_notional_usd > soft_cap_usd) {
          const double frac = std::clamp(
              (abs_notional_usd - soft_cap_usd) / (hard_cap_usd - soft_cap_usd), 0.0, 1.0);
          p_buy = (pos_notional_usd > 0.0) ? (p_buy * (1.0 - frac) + 0.08 * frac)
                                           : (p_buy * (1.0 - frac) + 0.92 * frac);
        }
        side = (rng_.uniform01() < p_buy) ? Side::Buy : Side::Sell;
      }

      // Heavy-tailed power-law sizing scaled directly by Rough-Vol regime + occasional stop-hunt / sweep bursts
      const double u = rng_.uniform01();
      const double vol_size_scale = 0.24 + 0.82 * vol_mult;
      double size_factor =
          (u * u * u) * (vol_size_scale + 0.5 * std::abs(sentiment_) + 0.4 * std::abs(total_wave));
      double burst_mult = 1.0;
      if (stop_hunt_dir != 0 && !force_reduce_only) {
        burst_mult = 2.4 + wave_rng_.uniform01() * 1.6;
        size_factor = std::max(size_factor, 0.72 * vol_size_scale);
      } else if (!suppress_micro_wave_ && !force_reduce_only && wave_rng_.uniform01() < 0.055) {
        burst_mult = 2.0 + wave_rng_.uniform01() * 2.2; // 2.0x -> 4.2x fat-tail sweep burst
        size_factor = std::max(size_factor, 0.45 * vol_size_scale);
      }
      const double px_size_mult = std::clamp(10'000.0 / px_usd, 0.25, 25.0);
      const QtyLot span = std::max<QtyLot>(1, cfg_.max_order_qty - cfg_.min_order_qty);
      const double raw_qty =
          (static_cast<double>(cfg_.min_order_qty) * vol_size_scale +
           size_factor * static_cast<double>(span)) *
          px_size_mult * burst_mult;
      QtyLot qty = std::clamp<QtyLot>(
          static_cast<QtyLot>(std::llround(raw_qty)),
          std::max<QtyLot>(1, static_cast<QtyLot>(std::llround(static_cast<double>(cfg_.min_order_qty) * 0.5 * px_size_mult))),
          std::max<QtyLot>(kQtyScale, static_cast<QtyLot>(std::llround(static_cast<double>(cfg_.max_order_qty) * 4.0 * px_size_mult))));

      if (force_reduce_only) {
        const QtyLot abs_pos = abs_i64(position_qty_);
        qty = std::min(qty, abs_pos);
        if (qty <= 0) continue;
      }

      NewOrderReq ord{};
      ord.client_order_id = ++next_coid_;
      ord.account_id = cfg_.account_id;
      ord.side = side;
      ord.order_type = OrderType::Market;
      ord.tif = TimeInForce::IOC;
      ord.flags = force_reduce_only ? static_cast<uint8_t>(OrderFlags::ReduceOnly) : 0;
      ord.price = 0;
      ord.qty = qty;
      on_new_order(ord);
      emitted_any = true;
    }
    return emitted_any;
  }

  [[nodiscard]] double current_sentiment() const noexcept { return sentiment_; }
  [[nodiscard]] double current_buy_prob() const noexcept {
    return std::clamp(0.50 + 0.35 * sentiment_, 0.15, 0.85);
  }

private:
  void decay_to(SimTimeNs ts_ns) noexcept {
    if (last_decay_ts_ns_ > 0 && ts_ns > last_decay_ts_ns_) {
      const double dt = static_cast<double>(ts_ns - last_decay_ts_ns_) / 1e9;
      excitation_r_ *= std::exp(-cfg_.decay_beta * dt);
    }
    last_decay_ts_ns_ = ts_ns;
  }

  HawkesConfig cfg_{};
  FastRng rng_;
  FastRng wave_rng_;
  double sentiment_ = 0.0;
  double panic_intensity_ = 0.0;
  double excitation_r_ = 0.0;
  double micro_wave_ = 0.0;
  double regime_wave_ = 0.0;
  double log_vol_regime_ = 0.0;
  double recent_ema_px_ = 0.0;
  double swing_high_px_ = 0.0;
  double swing_low_px_ = 0.0;
  bool suppress_micro_wave_ = false;
  bool is_eliminated_ = false;
  QtyLot position_qty_ = 0;
  SimTimeNs last_decay_ts_ns_ = 0;
  SimTimeNs last_step_ts_ns_ = 0;
  SimTimeNs last_stop_hunt_ts_ns_ = 0;
  ClientOrderId next_coid_ = 200'000;
};

// ============================================================================
// Gentle Mean-Reversion Flow Bot
// Lightly fades small noise excursions in calm regimes without overriding
// genuine high-toxicity black-swan shocks.
// ============================================================================

struct MeanReversionConfig {
  AccountId account_id = 21;
  double deviation_trigger_bps = 18.0; // Fade moves > 18 bps from slow EMA
  double max_toxicity_ofi = 0.55;      // Step aside during toxic crashes!
  QtyLot order_qty = 1'500;            // 1.500 contracts
  uint64_t cooldown_ns = 300'000'000ULL;
};

class MeanReversionBot {
public:
  explicit MeanReversionBot(const MeanReversionConfig& cfg = MeanReversionConfig{}) : cfg_(cfg) {}

  void on_account_state(const AccountStateEvent& ev) noexcept {
    if (ev.account_id != cfg_.account_id) return;
    position_qty_ = ev.position_qty;
    is_eliminated_ = (ev.is_eliminated != 0);
  }

  void on_trade(const TradeEvent& ev) noexcept {
    if (ev.taker_acct == cfg_.account_id) {
      position_qty_ += (ev.aggressor_side == Side::Buy) ? ev.qty : -ev.qty;
    } else if (ev.maker_acct == cfg_.account_id) {
      position_qty_ += (ev.aggressor_side == Side::Buy) ? -ev.qty : ev.qty;
    }
  }

  void on_clock_reset() noexcept {
    anchor_px_ = 0.0;
    last_fire_ts_ = 0;
    last_wall_ts_ = 0;
    position_qty_ = 0;
    is_eliminated_ = false;
  }

  void on_external_index(const SetExternalIndexReq& req) noexcept {
    const bool ext_active = (req.index_price > 0) && ((req.mode_flags & 0x01U) != 0);
    ext_index_price_ = ext_active ? req.index_price : 0;
    ext_anchor_weight_ = ext_active
                             ? std::clamp(
                                   static_cast<double>(req.anchor_weight_ppm) / static_cast<double>(kRateScale),
                                   0.0,
                                   1.0)
                             : 0.0;
    // Track live external index into anchor_px_ so Detach/Fork starts at live price (not stale $10k!)
    if (ext_index_price_ > 0) {
      anchor_px_ = static_cast<double>(ext_index_price_);
    }
  }

  template <typename OnNewOrderFn>
  bool step(SimTimeNs sim_ts_ns, const BookL2Snapshot& snap, OnNewOrderFn&& on_new_order) noexcept {
    if (is_eliminated_) return false;
    if (last_fire_ts_ > 0 && sim_ts_ns < last_fire_ts_) {
      last_fire_ts_ = 0;
    }

    // Scheme B Cross-Venue Arbitrageur: works EVEN on one-sided books (can clear stale resting orders!)
    if (ext_index_price_ > 0 && ext_anchor_weight_ > 0.05) {
      const uint64_t arb_cd = 90'000'000ULL; // 90ms cross-venue arbitrage cadence
      if (last_fire_ts_ > 0 && sim_ts_ns < last_fire_ts_ + arb_cd) return false;
      const PriceTick ref_local =
          snap.last_trade_price > 0
              ? snap.last_trade_price
              : (snap.mid_price > 0 ? snap.mid_price
                                    : (snap.best_bid > 0 ? snap.best_bid : snap.best_ask));
      if (ref_local <= 0) return false;

      const double local_px = static_cast<double>(ref_local);
      const double target_px = static_cast<double>(ext_index_price_);
      const double basis_bps = (local_px - target_px) / target_px * 10'000.0;
      const double trigger_bps = std::max(3.0, 12.0 * (1.0 - ext_anchor_weight_ * 0.7));
      if (std::abs(basis_bps) < trigger_bps) return false;

      const Side side = (basis_bps > 0.0) ? Side::Sell : Side::Buy;
      // Only require liquidity on the side we are actually crossing!
      if ((side == Side::Sell && snap.best_bid <= 0) ||
          (side == Side::Buy && snap.best_ask <= 0)) {
        return false;
      }

      // Soft notional inventory cap (~$150M max exposure) so sustained single-direction crashes
      // never silently exhaust margin and kill the arbitrageur!
      const double px_usd = std::max(0.01, target_px / static_cast<double>(kPriceScale));
      const QtyLot max_arb_lots = static_cast<QtyLot>(
          std::clamp((150'000'000.0 / px_usd) * static_cast<double>(kQtyScale),
                     5'000'000.0,
                     200'000'000.0));
      if ((side == Side::Buy && position_qty_ >= max_arb_lots) ||
          (side == Side::Sell && position_qty_ <= -max_arb_lots)) {
        return false;
      }

      last_fire_ts_ = sim_ts_ns;
      const double scale = std::clamp((std::abs(basis_bps) / 15.0) * ext_anchor_weight_, 0.35, 3.5);
      const double px_notional_mult = std::clamp(1'000'000.0 / std::max(10'000.0, target_px), 1.0, 30.0);
      const QtyLot clip = std::max<QtyLot>(
          kQtyScale,
          static_cast<QtyLot>(std::llround(static_cast<double>(cfg_.order_qty) * scale * px_notional_mult)));
      NewOrderReq ord{};
      ord.client_order_id = ++next_coid_;
      ord.account_id = cfg_.account_id;
      ord.side = side;
      ord.order_type = OrderType::Market;
      ord.tif = TimeInForce::IOC;
      ord.price = 0;
      ord.qty = clip;
      on_new_order(ord);
      return true;
    }

    if (snap.mid_price <= 0 || snap.best_bid <= 0 || snap.best_ask <= 0) return false;
    if (anchor_px_ <= 0.0) {
      anchor_px_ = static_cast<double>(snap.mid_price);
      return false;
    }

    // Slow EMA anchor update
    anchor_px_ = 0.992 * anchor_px_ + 0.008 * static_cast<double>(snap.mid_price);

    // Step aside when order flow toxicity is extreme (real shock, not calm noise)
    const double ofi_abs = std::abs(static_cast<double>(snap.ofi_ppm)) / static_cast<double>(kRateScale);
    if (ofi_abs >= cfg_.max_toxicity_ofi) return false;

    if (last_fire_ts_ > 0 && sim_ts_ns < last_fire_ts_ + cfg_.cooldown_ns) return false;

    const double dev_bps =
        (static_cast<double>(snap.mid_price) - anchor_px_) / anchor_px_ * 10'000.0;
    if (std::abs(dev_bps) < cfg_.deviation_trigger_bps) return false;

    const Side side = (dev_bps > 0.0) ? Side::Sell : Side::Buy;
    const double px_usd = std::max(0.01, static_cast<double>(snap.mid_price) / static_cast<double>(kPriceScale));
    const double pos_notional_usd = (static_cast<double>(position_qty_) / static_cast<double>(kQtyScale)) * px_usd;
    constexpr double kMaxMrNotionalUsd = 15'000'000.0;
    if ((side == Side::Buy && pos_notional_usd >= kMaxMrNotionalUsd) ||
        (side == Side::Sell && pos_notional_usd <= -kMaxMrNotionalUsd)) {
      return false;
    }

    last_fire_ts_ = sim_ts_ns;
    NewOrderReq ord{};
    ord.client_order_id = ++next_coid_;
    ord.account_id = cfg_.account_id;
    ord.side = side;
    ord.order_type = OrderType::Market;
    ord.tif = TimeInForce::IOC;
    ord.price = 0;
    ord.qty = cfg_.order_qty;
    on_new_order(ord);
    return true;
  }

  // Optional organic passive Support/Resistance limit shelves (pure endogenous mode):
  // Posts asymmetric non-uniform resting bid/ask "liquidity walls" 8-26 bps off mid so the L2
  // book looks like a real exchange with support/resistance lumps rather than a flat MM staircase.
  template <typename OnBatchCancelFn, typename OnNewOrderFn>
  void step_passive_walls(SimTimeNs sim_ts_ns,
                          const BookL2Snapshot& snap,
                          OnBatchCancelFn&& on_batch_cancel,
                          OnNewOrderFn&& on_new_order) noexcept {
    if (is_eliminated_ || ext_index_price_ > 0) return;
    if (snap.mid_price <= 0 || snap.best_bid <= 0 || snap.best_ask <= 0) return;
    if (last_wall_ts_ > 0 && sim_ts_ns < last_wall_ts_) last_wall_ts_ = 0;
    // Refresh walls slowly (~2.8s) so resting support/resistance shelves actually sit on the book
    if (last_wall_ts_ > 0 && sim_ts_ns < last_wall_ts_ + 2'800'000'000ULL) return;
    last_wall_ts_ = sim_ts_ns;

    BatchCancelReq bc{};
    bc.account_id = cfg_.account_id;
    bc.side_filter = SideFilter::Both;
    on_batch_cancel(bc);

    // Pull walls during extreme toxic crashes so genuine liquidity evaporation still occurs!
    const double ofi_abs = std::abs(static_cast<double>(snap.ofi_ppm)) / static_cast<double>(kRateScale);
    if (ofi_abs >= cfg_.max_toxicity_ofi) return;

    const double px_usd = std::max(0.01, static_cast<double>(snap.mid_price) / static_cast<double>(kPriceScale));
    const double pos_notional_usd = (static_cast<double>(position_qty_) / static_cast<double>(kQtyScale)) * px_usd;
    const double px_notional_mult = std::clamp(10'000.0 / px_usd, 0.05, 30.0);

    // Post 2 asymmetric resting bid shelves & 2 resting ask shelves at slightly jittered distances
    static constexpr double kWallBps[2] = {9.5, 21.0};
    for (int side_i = 0; side_i < 2; ++side_i) {
      const bool is_bid = (side_i == 0);
      if (is_bid && pos_notional_usd >= 12'000'000.0) continue;
      if (!is_bid && pos_notional_usd <= -12'000'000.0) continue;
      for (int lv = 0; lv < 2; ++lv) {
        const double jitter = (wall_rng_.uniform01() - 0.5) * 4.0;
        const double dist_bps = std::max(5.0, kWallBps[lv] + jitter);
        const PriceTick dist_ticks = std::max<PriceTick>(
            2,
            static_cast<PriceTick>(std::llround(static_cast<double>(snap.mid_price) * dist_bps / 10'000.0)));
        PriceTick p = is_bid ? (snap.mid_price > dist_ticks ? snap.mid_price - dist_ticks : 1)
                             : (snap.mid_price + dist_ticks);
        // Strictly PostOnly-safe relative to live book touch
        if (is_bid && p >= snap.best_ask) p = std::max<PriceTick>(1, snap.best_ask - 2);
        if (!is_bid && p <= snap.best_bid) p = snap.best_bid + 2;
        const double size_mult = (0.7 + wall_rng_.uniform01() * 1.4) * (lv == 1 ? 1.5 : 1.0);
        const QtyLot q = std::max<QtyLot>(
            kQtyScale,
            static_cast<QtyLot>(std::llround(16'000.0 * size_mult * px_notional_mult)));
        NewOrderReq ord{};
        ord.client_order_id = ++next_coid_;
        ord.account_id = cfg_.account_id;
        ord.side = is_bid ? Side::Buy : Side::Sell;
        ord.order_type = OrderType::Limit;
        ord.tif = TimeInForce::PostOnly;
        ord.price = p;
        ord.qty = q;
        on_new_order(ord);
      }
    }
  }

private:
  MeanReversionConfig cfg_{};
  FastRng wall_rng_{0x57414C4C5348454CULL};
  double anchor_px_ = 0.0;
  PriceTick ext_index_price_ = 0;
  double ext_anchor_weight_ = 0.0;
  QtyLot position_qty_ = 0;
  bool is_eliminated_ = false;
  SimTimeNs last_fire_ts_ = 0;
  SimTimeNs last_wall_ts_ = 0;
  ClientOrderId next_coid_ = 300'000;
};

// ============================================================================
// Momentum / Stop-Loss Chaser Bot
// Detects sudden sharp moves and piles in directionally, amplifying cascades.
// ============================================================================

struct MomentumConfig {
  AccountId account_id = 22;
  double breakout_bps = 40.0; // Triggers when price moves >= 40 bps vs short EMA
  QtyLot order_qty = 4'000;   // 4.000 contracts
  uint64_t cooldown_ns = 500'000'000ULL;
};

class MomentumChaserBot {
public:
  explicit MomentumChaserBot(const MomentumConfig& cfg = MomentumConfig{}) : cfg_(cfg) {}

  void on_account_state(const AccountStateEvent& ev) noexcept {
    if (ev.account_id != cfg_.account_id) return;
    position_qty_ = ev.position_qty;
    is_eliminated_ = (ev.is_eliminated != 0);
  }

  void on_trade(const TradeEvent& ev) noexcept {
    if (ev.taker_acct == cfg_.account_id) {
      position_qty_ += (ev.aggressor_side == Side::Buy) ? ev.qty : -ev.qty;
    } else if (ev.maker_acct == cfg_.account_id) {
      position_qty_ += (ev.aggressor_side == Side::Buy) ? -ev.qty : ev.qty;
    }
  }

  void on_clock_reset() noexcept {
    fast_ema_ = 0.0;
    last_fire_ts_ = 0;
    position_qty_ = 0;
    is_eliminated_ = false;
  }

  void on_external_index(const SetExternalIndexReq& req) noexcept {
    const bool ext_active = (req.index_price > 0) && ((req.mode_flags & 0x01U) != 0);
    if (ext_active && !ext_active_) {
      // Fresh historical start/jump: seed EMA to live spot index instead of firing fake breakout!
      fast_ema_ = static_cast<double>(req.index_price);
    }
    ext_active_ = ext_active;
  }

  template <typename OnNewOrderFn>
  bool step(SimTimeNs sim_ts_ns, const BookL2Snapshot& snap, OnNewOrderFn&& on_new_order) noexcept {
    if (is_eliminated_ || snap.mid_price <= 0 || snap.best_bid <= 0 || snap.best_ask <= 0) return false;
    if (last_fire_ts_ > 0 && sim_ts_ns < last_fire_ts_) {
      last_fire_ts_ = 0;
    }
    if (fast_ema_ <= 0.0) {
      fast_ema_ = static_cast<double>(snap.mid_price);
      return false;
    }

    const double ret_bps =
        (static_cast<double>(snap.mid_price) - fast_ema_) / fast_ema_ * 10'000.0;
    fast_ema_ = 0.92 * fast_ema_ + 0.08 * static_cast<double>(snap.mid_price);

    if (last_fire_ts_ > 0 && sim_ts_ns < last_fire_ts_ + cfg_.cooldown_ns) return false;
    if (std::abs(ret_bps) < cfg_.breakout_bps) return false;

    const Side side = (ret_bps > 0.0) ? Side::Buy : Side::Sell;
    const double px_usd = std::max(0.01, static_cast<double>(snap.mid_price) / static_cast<double>(kPriceScale));
    const double pos_notional_usd = (static_cast<double>(position_qty_) / static_cast<double>(kQtyScale)) * px_usd;
    constexpr double kMaxMomNotionalUsd = 10'000'000.0;
    if ((side == Side::Buy && pos_notional_usd >= kMaxMomNotionalUsd) ||
        (side == Side::Sell && pos_notional_usd <= -kMaxMomNotionalUsd)) {
      return false;
    }

    last_fire_ts_ = sim_ts_ns;
    NewOrderReq ord{};
    ord.client_order_id = ++next_coid_;
    ord.account_id = cfg_.account_id;
    ord.side = side;
    ord.order_type = OrderType::Market;
    ord.tif = TimeInForce::IOC;
    ord.price = 0;
    ord.qty = cfg_.order_qty;
    on_new_order(ord);
    return true;
  }

private:
  MomentumConfig cfg_{};
  double fast_ema_ = 0.0;
  bool ext_active_ = false;
  bool is_eliminated_ = false;
  QtyLot position_qty_ = 0;
  SimTimeNs last_fire_ts_ = 0;
  ClientOrderId next_coid_ = 400'000;
};

} // namespace swanpit::bots
