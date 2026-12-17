#pragma once

#include "types.hpp"

#include <algorithm>
#include <cassert>
#include <cstdint>
#include <memory>

namespace swanpit {

// ============================================================================
// Fixed-Capacity Indexed Binary Heap for O(log N) Liquidation Triggers
// IsMaxHeap == true  -> long_liq_heap  (highest liq_price at root)
// IsMaxHeap == false -> short_liq_heap (lowest  liq_price at root)
// Deterministic tie-break on smaller AccountId. Zero heap alloc after init().
// ============================================================================

template <bool IsMaxHeap>
class IndexedLiqHeap {
public:
  struct Entry {
    PriceTick liq_price = 0;
    AccountId account_id = 0;
  };

  explicit IndexedLiqHeap(uint32_t max_accounts = 4'096) { init(max_accounts); }

  void init(uint32_t max_accounts) {
    max_accounts_ = max_accounts;
    heap_ = std::make_unique<Entry[]>(max_accounts_);
    pos_ = std::make_unique<uint32_t[]>(max_accounts_);
    reset();
  }

  void reset() noexcept {
    size_ = 0;
    for (uint32_t i = 0; i < max_accounts_; ++i) {
      pos_[i] = kInvalidIdx;
    }
  }

  [[nodiscard]] bool empty() const noexcept { return size_ == 0; }
  [[nodiscard]] uint32_t size() const noexcept { return size_; }

  [[nodiscard]] bool peek(AccountId& out_acct, PriceTick& out_price) const noexcept {
    if (size_ == 0) return false;
    out_acct = heap_[0].account_id;
    out_price = heap_[0].liq_price;
    return true;
  }

  void upsert(AccountId acct, PriceTick liq_price) noexcept {
    if (acct >= max_accounts_) return;
    const uint32_t existing = pos_[acct];
    if (existing == kInvalidIdx) {
      const uint32_t idx = size_++;
      heap_[idx] = Entry{liq_price, acct};
      pos_[acct] = idx;
      sift_up(idx);
    } else {
      const PriceTick old_price = heap_[existing].liq_price;
      heap_[existing].liq_price = liq_price;
      if (old_price != liq_price) {
        sift_up(existing);
        sift_down(pos_[acct]);
      }
    }
  }

  void remove(AccountId acct) noexcept {
    if (acct >= max_accounts_) return;
    const uint32_t idx = pos_[acct];
    if (idx == kInvalidIdx) return;

    const uint32_t last = --size_;
    pos_[acct] = kInvalidIdx;
    if (idx != last) {
      heap_[idx] = heap_[last];
      pos_[heap_[idx].account_id] = idx;
      sift_up(idx);
      sift_down(pos_[heap_[idx].account_id]);
    }
  }

private:
  [[nodiscard]] static bool higher_priority(const Entry& a, const Entry& b) noexcept {
    if (a.liq_price != b.liq_price) {
      return IsMaxHeap ? (a.liq_price > b.liq_price) : (a.liq_price < b.liq_price);
    }
    return a.account_id < b.account_id; // deterministic tie-breaking
  }

  void swap_nodes(uint32_t i, uint32_t j) noexcept {
    std::swap(heap_[i], heap_[j]);
    pos_[heap_[i].account_id] = i;
    pos_[heap_[j].account_id] = j;
  }

  void sift_up(uint32_t idx) noexcept {
    while (idx > 0) {
      const uint32_t parent = (idx - 1U) >> 1U;
      if (!higher_priority(heap_[idx], heap_[parent])) break;
      swap_nodes(idx, parent);
      idx = parent;
    }
  }

  void sift_down(uint32_t idx) noexcept {
    while (true) {
      const uint32_t left = (idx << 1U) + 1U;
      if (left >= size_) break;
      const uint32_t right = left + 1U;
      uint32_t best = left;
      if (right < size_ && higher_priority(heap_[right], heap_[left])) {
        best = right;
      }
      if (!higher_priority(heap_[best], heap_[idx])) break;
      swap_nodes(idx, best);
      idx = best;
    }
  }

  uint32_t max_accounts_ = 0;
  uint32_t size_ = 0;
  std::unique_ptr<Entry[]> heap_;
  std::unique_ptr<uint32_t[]> pos_;
};

// ============================================================================
// Account State, Standing Guardrail Rule, and Cross-Margin Risk Engine
// ============================================================================

struct GuardrailRule {
  bool enabled = false;
  bool cancel_open_on_trip = true;
  bool has_triggered = false;
  PriceTick stop_loss_tick = 0;
  PriceTick take_profit_tick = 0;
  int32_t panic_drop_bps_1s = 0;
  int32_t pull_if_spread_bps_gt = 0;
  int32_t exit_ratio_ppm = kRateScale;
  uint64_t cooldown_ns = 0;
  SimTimeNs last_trigger_ts_ns = 0;
};

struct Account {
  AccountId account_id = 0;
  bool registered = false;
  bool is_eliminated = false;
  uint8_t role_flags = 0;

  uint32_t max_leverage = 10;
  int32_t imr_ppm = 100'000;     // 10% (10x)
  int32_t mmr_ppm = 10'000;      // 1.0%
  int32_t maker_fee_ppm = -50;   // -0.5 bps rebate
  int32_t taker_fee_ppm = 400;   // +4.0 bps fee

  QuoteAmount wallet_balance = 0;
  QtyLot position_qty = 0;       // >0 long, <0 short
  QuoteAmount entry_notional = 0; // >=0, equals |position_qty| * avg_entry

  QtyLot open_buy_qty = 0;
  QtyLot open_sell_qty = 0;
  QuoteAmount open_buy_notional = 0;
  QuoteAmount open_sell_notional = 0;

  QuoteAmount realized_fee_total = 0;
  QuoteAmount maker_rebate_total = 0;
  QuoteAmount taker_fee_total = 0;

  PriceTick liq_price = 0;
  PriceTick bankruptcy_price = 0;

  GuardrailRule guardrail{};
};

struct BackstopSettlement {
  QtyLot absorbed_qty = 0;
  QuoteAmount absorbed_notional = 0;
  QuoteAmount bad_debt_quote = 0;
  QuoteAmount account_loss_quote = 0;
  bool is_bankrupt = false;
};

class RiskEngine {
public:
  explicit RiskEngine(const ExchangeConfig& cfg = ExchangeConfig{}) { init(cfg); }

  void init(const ExchangeConfig& cfg) {
    cfg_ = cfg;
    max_accounts_ = cfg.max_accounts;
    accounts_ = std::make_unique<Account[]>(max_accounts_);
    long_liq_heap_.init(max_accounts_);
    short_liq_heap_.init(max_accounts_);
    armed_guardrails_ = std::make_unique<AccountId[]>(max_accounts_);
    guardrail_slot_ = std::make_unique<uint32_t[]>(max_accounts_);
    registered_accounts_ = std::make_unique<AccountId[]>(max_accounts_);
    reset();
  }

  void reset() noexcept {
    for (uint32_t i = 0; i < max_accounts_; ++i) {
      accounts_[i] = Account{};
      accounts_[i].account_id = i;
      guardrail_slot_[i] = kInvalidIdx;
    }
    long_liq_heap_.reset();
    short_liq_heap_.reset();
    armed_guardrail_count_ = 0;
    registered_count_ = 0;
    total_backstop_loss_quote_ = 0;
    total_backstop_notional_ = 0;
    insurance_surplus_quote_ = 0;
  }

  bool register_account(const RegisterAccountReq& req) noexcept {
    if (req.account_id == 0 || req.account_id >= max_accounts_) return false;
    if (req.initial_balance < 0) return false;
    const uint32_t lev = req.max_leverage == 0 ? 1U : req.max_leverage;
    if (lev > 100U) return false;
    const int32_t imr = static_cast<int32_t>(kRateScale / lev);
    // Reject mmr_ppm >= kRateScale (prevents SIGFPE division-by-zero in long liq price!)
    if (req.mmr_ppm < 0 || req.mmr_ppm >= kRateScale) return false;
    const int32_t mmr = req.mmr_ppm > 0 ? req.mmr_ppm : std::min<int32_t>(10'000, imr);
    if (mmr >= kRateScale) return false;

    Account& a = accounts_[req.account_id];
    const bool was_registered = a.registered;
    // Do not allow silent overwrite of an already-active account with open exposure/orders
    if (was_registered && !a.is_eliminated &&
        (a.position_qty != 0 || a.open_buy_qty > 0 || a.open_sell_qty > 0)) {
      return false;
    }

    a = Account{};
    a.account_id = req.account_id;
    a.registered = true;
    a.is_eliminated = false;
    a.role_flags = req.role_flags;
    a.max_leverage = lev;
    a.imr_ppm = imr;
    a.mmr_ppm = mmr;
    a.maker_fee_ppm = req.maker_fee_ppm;
    a.taker_fee_ppm = req.taker_fee_ppm;
    a.wallet_balance = req.initial_balance;
    long_liq_heap_.remove(req.account_id);
    short_liq_heap_.remove(req.account_id);
    disarm_guardrail_list(req.account_id);
    if (!was_registered) {
      registered_accounts_[registered_count_++] = req.account_id;
    }
    return true;
  }

  [[nodiscard]] bool has_account(AccountId id) const noexcept {
    return id > 0 && id < max_accounts_ && accounts_[id].registered;
  }

  [[nodiscard]] Account& account(AccountId id) noexcept { return accounts_[id]; }
  [[nodiscard]] const Account& account(AccountId id) const noexcept { return accounts_[id]; }
  [[nodiscard]] uint32_t max_accounts() const noexcept { return max_accounts_; }

  [[nodiscard]] QuoteAmount unrealized_pnl(const Account& a, PriceTick mark_price) const noexcept {
    if (a.position_qty == 0 || mark_price <= 0) return 0;
    const QuoteAmount mark_notional = calc_notional(mark_price, abs_i64(a.position_qty));
    return a.position_qty > 0 ? (mark_notional - a.entry_notional)
                              : (a.entry_notional - mark_notional);
  }

  [[nodiscard]] QuoteAmount account_equity(const Account& a, PriceTick mark_price) const noexcept {
    return a.wallet_balance + unrealized_pnl(a, mark_price);
  }

  [[nodiscard]] QuoteAmount maintenance_margin(const Account& a, PriceTick mark_price) const noexcept {
    if (a.position_qty == 0 || mark_price <= 0) return 0;
    const QuoteAmount notional = calc_notional(mark_price, abs_i64(a.position_qty));
    return mul_div_ceil(notional, a.mmr_ppm, kRateScale);
  }

  [[nodiscard]] QuoteAmount open_order_margin(const Account& a) const noexcept {
    const QuoteAmount max_open = std::max(a.open_buy_notional, a.open_sell_notional);
    return mul_div_ceil(max_open, a.imr_ppm, kRateScale);
  }

  // Pre-trade risk & cross-margin check.
  [[nodiscard]] RejectReason check_new_order(const NewOrderReq& req,
                                             PriceTick mark_price,
                                             PriceTick ref_exec_price) const noexcept {
    if (!has_account(req.account_id)) {
      return RejectReason::UnknownAccount;
    }
    const Account& a = accounts_[req.account_id];
    if (a.is_eliminated) {
      return RejectReason::AccountEliminated;
    }
    // External clients may NEVER submit internal LiquidationMarket orders.
    if (req.order_type == OrderType::LiquidationMarket) {
      return RejectReason::InvalidPriceOrQty;
    }
    if (req.qty <= 0 || req.qty > kMaxOrderQty) {
      return RejectReason::InvalidPriceOrQty;
    }
    if (req.order_type == OrderType::Limit && (req.price <= 0 || req.price > kMaxOrderPrice)) {
      return RejectReason::InvalidPriceOrQty;
    }

    const bool reduce_only = (req.flags & static_cast<uint8_t>(OrderFlags::ReduceOnly)) != 0;
    // Account for ALREADY-RESTING same-side open orders so stacking ReduceOnly orders
    // can never bypass initial margin or flip the position!
    const __int128 buy_total_qty =
        static_cast<__int128>(a.open_buy_qty) + static_cast<__int128>(req.qty);
    const __int128 sell_total_qty =
        static_cast<__int128>(a.open_sell_qty) + static_cast<__int128>(req.qty);
    const bool strictly_reducing =
        (req.side == Side::Buy && a.position_qty < 0 &&
         buy_total_qty <= static_cast<__int128>(-a.position_qty)) ||
        (req.side == Side::Sell && a.position_qty > 0 &&
         sell_total_qty <= static_cast<__int128>(a.position_qty));

    if (reduce_only) {
      if (!strictly_reducing) {
        return RejectReason::ReduceOnlyRejected;
      }
      return RejectReason::None;
    }

    // Always allow orders that purely reduce current position exposure (including open orders).
    if (strictly_reducing) {
      return RejectReason::None;
    }

    const PriceTick valuation_price =
        mark_price > 0 ? mark_price : (ref_exec_price > 0 ? ref_exec_price : req.price);
    PriceTick eff_price = 0;
    if (req.order_type == OrderType::Limit && req.price > 0) {
      if (req.side == Side::Buy) {
        eff_price = std::max(req.price, ref_exec_price);
      } else {
        // Conservative upper bound for Sell Limit: prevents $0.01 Sell Limit from matching
        // $10,000 bids on 1,000,000x understated margin!
        eff_price = std::max(req.price, std::max(ref_exec_price, valuation_price));
      }
    } else {
      eff_price = std::max(ref_exec_price, valuation_price);
    }
    if (eff_price <= 0 || eff_price > kMaxOrderPrice || valuation_price <= 0) {
      return RejectReason::InvalidPriceOrQty;
    }

    QuoteAmount order_notional = 0;
    if (!calc_notional_checked(eff_price, req.qty, order_notional)) {
      return RejectReason::InvalidPriceOrQty;
    }
    QuoteAmount pos_notional = 0;
    if (!calc_notional_checked(valuation_price, abs_i64(a.position_qty), pos_notional)) {
      return RejectReason::InsufficientMargin;
    }

    const __int128 buy_add_128 = static_cast<__int128>(a.open_buy_notional) +
                                 (req.side == Side::Buy ? static_cast<__int128>(order_notional) : 0);
    const __int128 sell_add_128 = static_cast<__int128>(a.open_sell_notional) +
                                  (req.side == Side::Sell ? static_cast<__int128>(order_notional) : 0);
    if (buy_add_128 > kMaxSafeNotional || sell_add_128 > kMaxSafeNotional) {
      return RejectReason::InsufficientMargin;
    }
    const QuoteAmount buy_add = static_cast<QuoteAmount>(buy_add_128);
    const QuoteAmount sell_add = static_cast<QuoteAmount>(sell_add_128);

    const QuoteAmount equity = account_equity(a, valuation_price);
    const QuoteAmount signed_pos_notional = (a.position_qty >= 0) ? pos_notional : -pos_notional;
    const QuoteAmount worst_long = std::max<QuoteAmount>(0, signed_pos_notional + buy_add);
    const QuoteAmount worst_short = std::max<QuoteAmount>(0, -signed_pos_notional + sell_add);
    const QuoteAmount worst_notional = std::max(worst_long, worst_short);

    const QuoteAmount req_im = mul_div_ceil(worst_notional, a.imr_ppm, kRateScale);
    const QuoteAmount fee_reserve =
        a.taker_fee_ppm > 0 ? mul_div_ceil(order_notional, a.taker_fee_ppm, kRateScale) : 0;

    if (equity < req_im + fee_reserve) {
      return RejectReason::InsufficientMargin;
    }
    return RejectReason::None;
  }

  // Open-order notional tracking when orders rest, cancel, or fill.
  void on_order_rested(AccountId acct_id, Side side, PriceTick price, QtyLot qty) noexcept {
    if (!has_account(acct_id) || qty <= 0) return;
    Account& a = accounts_[acct_id];
    const QuoteAmount notional = calc_notional(price, qty);
    if (side == Side::Buy) {
      a.open_buy_qty += qty;
      a.open_buy_notional += notional;
    } else {
      a.open_sell_qty += qty;
      a.open_sell_notional += notional;
    }
  }

  void on_order_released(AccountId acct_id, Side side, PriceTick price, QtyLot qty) noexcept {
    if (!has_account(acct_id) || qty <= 0) return;
    Account& a = accounts_[acct_id];
    const QuoteAmount notional = calc_notional(price, qty);
    if (side == Side::Buy) {
      a.open_buy_qty = std::max<QtyLot>(0, a.open_buy_qty - qty);
      a.open_buy_notional = std::max<QuoteAmount>(0, a.open_buy_notional - notional);
    } else {
      a.open_sell_qty = std::max<QtyLot>(0, a.open_sell_qty - qty);
      a.open_sell_notional = std::max<QuoteAmount>(0, a.open_sell_notional - notional);
    }
  }

  // Settles a fill (maker or taker), applies maker rebate / taker fee, updates position
  // and O(log N) liquidation heap.
  void apply_fill(AccountId acct_id,
                  Side fill_side,
                  PriceTick exec_price,
                  QtyLot fill_qty,
                  bool is_maker) noexcept {
    if (!has_account(acct_id) || fill_qty <= 0) return;
    Account& a = accounts_[acct_id];

    const QuoteAmount exec_notional = calc_notional(exec_price, fill_qty);
    const int32_t fee_ppm = is_maker ? a.maker_fee_ppm : a.taker_fee_ppm;
    // Adverse deterministic rounding: positive fees round up, negative rebates round toward zero.
    const QuoteAmount fee = mul_div_ceil(exec_notional, fee_ppm, kRateScale);

    a.wallet_balance -= fee;
    a.realized_fee_total += fee;
    if (fee < 0) {
      a.maker_rebate_total += (-fee);
    } else {
      a.taker_fee_total += fee;
    }

    const QtyLot signed_delta = (fill_side == Side::Buy) ? fill_qty : -fill_qty;
    const QtyLot old_pos = a.position_qty;

    if (old_pos == 0 || (old_pos > 0 && signed_delta > 0) || (old_pos < 0 && signed_delta < 0)) {
      // Opening or increasing existing direction
      a.position_qty = old_pos + signed_delta;
      a.entry_notional += exec_notional;
    } else {
      // Reducing, closing, or flipping position
      const QtyLot old_abs = abs_i64(old_pos);
      if (fill_qty < old_abs) {
        // Partial close
        const QuoteAmount closed_entry = mul_div_trunc(a.entry_notional, fill_qty, old_abs);
        const QuoteAmount rpnl =
            (old_pos > 0) ? (exec_notional - closed_entry) : (closed_entry - exec_notional);
        a.wallet_balance += rpnl;
        a.entry_notional -= closed_entry;
        a.position_qty = old_pos + signed_delta;
      } else if (fill_qty == old_abs) {
        // Exact full close
        const QuoteAmount rpnl =
            (old_pos > 0) ? (exec_notional - a.entry_notional) : (a.entry_notional - exec_notional);
        a.wallet_balance += rpnl;
        a.entry_notional = 0;
        a.position_qty = 0;
      } else {
        // Close existing position and flip into opposite direction
        const QuoteAmount close_exec_notional = calc_notional(exec_price, old_abs);
        const QuoteAmount rpnl = (old_pos > 0) ? (close_exec_notional - a.entry_notional)
                                               : (a.entry_notional - close_exec_notional);
        a.wallet_balance += rpnl;

        const QtyLot rem_open_qty = fill_qty - old_abs;
        a.position_qty = (signed_delta > 0) ? rem_open_qty : -rem_open_qty;
        a.entry_notional = calc_notional(exec_price, rem_open_qty);
      }
    }

    update_liquidation_state(a);
  }

  // Computes liquidation & bankruptcy prices and updates the indexed heaps in O(log N).
  void update_liquidation_state(Account& a) noexcept {
    if (a.position_qty == 0 || a.is_eliminated) {
      a.liq_price = 0;
      a.bankruptcy_price = 0;
      long_liq_heap_.remove(a.account_id);
      short_liq_heap_.remove(a.account_id);
      return;
    }

    if (a.position_qty > 0) {
      short_liq_heap_.remove(a.account_id);
      const QtyLot q = a.position_qty;
      const QuoteAmount deficit = a.entry_notional - a.wallet_balance;
      const __int128 num = static_cast<__int128>(deficit) * static_cast<__int128>(kRateScale) +
                           static_cast<__int128>(kRateScale - 1);
      const __int128 den =
          static_cast<__int128>(q) * static_cast<__int128>(kRateScale - a.mmr_ppm);
      if (num <= 0 || den <= 0 || num < den) {
        // Fully collateralized (>100% margin): cannot trigger maintenance liquidation at any P >= 1.
        // Do NOT insert into long_liq_heap_ (avoids canceling healthy open orders & HOL deadlock!).
        a.bankruptcy_price = 0;
        a.liq_price = 0;
        long_liq_heap_.remove(a.account_id);
      } else {
        const __int128 bp =
            deficit > 0 ? (static_cast<__int128>(deficit) / static_cast<__int128>(q)) : 0;
        a.bankruptcy_price = std::max<PriceTick>(1, static_cast<PriceTick>(bp));
        // Exact integer threshold matching is_below_maintenance(P):
        //   P*q - deficit <= ceil(P*q*mmr/R)  <=>  P <= floor((deficit*R + R - 1) / (q*(R - mmr)))
        const __int128 lp = num / den;
        a.liq_price = std::max<PriceTick>(1, static_cast<PriceTick>(lp));
        long_liq_heap_.upsert(a.account_id, a.liq_price);
      }
    } else {
      long_liq_heap_.remove(a.account_id);
      const QtyLot q = -a.position_qty;
      const QuoteAmount cap = a.wallet_balance + a.entry_notional;
      const __int128 num = static_cast<__int128>(cap) * static_cast<__int128>(kRateScale) -
                           static_cast<__int128>(kRateScale - 1);
      const __int128 den =
          static_cast<__int128>(q) * static_cast<__int128>(kRateScale + a.mmr_ppm);
      if (num <= 0 || den <= 0) {
        a.bankruptcy_price = 1;
        a.liq_price = 1;
      } else {
        const __int128 bp =
            cap > 0 ? (static_cast<__int128>(cap) / static_cast<__int128>(q)) : 1;
        a.bankruptcy_price = std::max<PriceTick>(1, static_cast<PriceTick>(bp));
        // Exact integer threshold matching is_below_maintenance(P):
        //   cap - P*q <= ceil(P*q*mmr/R)  <=>  P >= ceil((cap*R - R + 1) / (q*(R + mmr)))
        const __int128 lp = (num + den - 1) / den;
        a.liq_price = std::max<PriceTick>(1, static_cast<PriceTick>(lp));
      }
      short_liq_heap_.upsert(a.account_id, a.liq_price);
    }
  }

  // O(1) check whether any account is triggered for liquidation at `mark_price`.
  [[nodiscard]] bool peek_triggered_liquidation(PriceTick mark_price,
                                                AccountId& out_acct,
                                                Side& out_pos_side) const noexcept {
    if (mark_price <= 0) return false;

    AccountId long_acct = 0;
    PriceTick long_lp = 0;
    const bool long_hit = long_liq_heap_.peek(long_acct, long_lp) && (mark_price <= long_lp);

    AccountId short_acct = 0;
    PriceTick short_lp = 0;
    const bool short_hit = short_liq_heap_.peek(short_acct, short_lp) && (mark_price >= short_lp);

    if (long_hit && short_hit) {
      if (long_acct < short_acct) {
        out_acct = long_acct;
        out_pos_side = Side::Buy;
      } else {
        out_acct = short_acct;
        out_pos_side = Side::Sell;
      }
      return true;
    }
    if (long_hit) {
      out_acct = long_acct;
      out_pos_side = Side::Buy;
      return true;
    }
    if (short_hit) {
      out_acct = short_acct;
      out_pos_side = Side::Sell;
      return true;
    }
    return false;
  }

  [[nodiscard]] bool is_below_maintenance(AccountId acct_id, PriceTick mark_price) const noexcept {
    if (!has_account(acct_id) || mark_price <= 0) return false;
    const Account& a = accounts_[acct_id];
    if (a.is_eliminated || a.position_qty == 0) return false;
    return account_equity(a, mark_price) <= maintenance_margin(a, mark_price);
  }

  // Computes clamped protective liquidation IOC limit price (prevents 0-price deadlock).
  [[nodiscard]] PriceTick compute_liq_limit_price(const Account& a,
                                                  PriceTick mark_price) const noexcept {
    if (a.position_qty > 0) {
      // Selling to close a Long
      const PriceTick floor_px = std::max<PriceTick>(
          1, mul_div_floor(mark_price, kRateScale - cfg_.max_liq_slippage_ppm, kRateScale));
      const PriceTick ceil_px = std::max<PriceTick>(
          floor_px, mul_div_floor(mark_price, kRateScale - cfg_.min_liq_sweep_ppm, kRateScale));
      return clamp_i64(a.bankruptcy_price, floor_px, ceil_px);
    }
    // Buying to close a Short
    const PriceTick floor_px = std::max<PriceTick>(
        1, mul_div_ceil(mark_price, kRateScale + cfg_.min_liq_sweep_ppm, kRateScale));
    const PriceTick ceil_px = std::max<PriceTick>(
        floor_px, mul_div_ceil(mark_price, kRateScale + cfg_.max_liq_slippage_ppm, kRateScale));
    return clamp_i64(a.bankruptcy_price, floor_px, ceil_px);
  }

  // Absorbs any remaining unfilled liquidation position via Infinite Backstop Pool
  // and permanently eliminates the account.
  BackstopSettlement finalize_liquidation_with_backstop(AccountId acct_id,
                                                        PriceTick liq_limit_price,
                                                        QuoteAmount pre_liq_equity) noexcept {
    BackstopSettlement res{};
    Account& a = accounts_[acct_id];

    if (a.position_qty != 0) {
      const Side close_side = (a.position_qty > 0) ? Side::Sell : Side::Buy;
      const QtyLot rem_qty = abs_i64(a.position_qty);
      res.absorbed_qty = rem_qty;
      res.absorbed_notional = calc_notional(liq_limit_price, rem_qty);
      // Settle remaining bankrupt position against infinite backstop (no fee charged on backstop)
      const int32_t saved_taker_fee = a.taker_fee_ppm;
      a.taker_fee_ppm = 0;
      apply_fill(acct_id, close_side, liq_limit_price, rem_qty, false);
      a.taker_fee_ppm = saved_taker_fee;
      total_backstop_notional_ += res.absorbed_notional;
    }

    if (a.wallet_balance < 0) {
      res.bad_debt_quote = -a.wallet_balance;
      res.is_bankrupt = true;
      total_backstop_loss_quote_ += res.bad_debt_quote;
    } else if (a.wallet_balance > 0) {
      insurance_surplus_quote_ += a.wallet_balance;
    }

    res.account_loss_quote = std::max<QuoteAmount>(0, pre_liq_equity) + res.bad_debt_quote;

    a.wallet_balance = 0;
    a.position_qty = 0;
    a.entry_notional = 0;
    a.open_buy_qty = 0;
    a.open_sell_qty = 0;
    a.open_buy_notional = 0;
    a.open_sell_notional = 0;
    a.liq_price = 0;
    a.bankruptcy_price = 0;
    a.is_eliminated = true;

    long_liq_heap_.remove(acct_id);
    short_liq_heap_.remove(acct_id);
    disarm_guardrail_list(acct_id);
    return res;
  }

  // Arm / update / disarm microsecond Standing Guardrail for an account.
  bool set_guardrail(const SetGuardrailReq& req) noexcept {
    if (!has_account(req.account_id)) return false;
    Account& a = accounts_[req.account_id];
    if (a.is_eliminated) return false;

    GuardrailRule& g = a.guardrail;
    g.enabled = (req.enabled != 0);
    g.cancel_open_on_trip = (req.cancel_open_on_trip != 0);
    g.stop_loss_tick = req.stop_loss_tick;
    g.take_profit_tick = req.take_profit_tick;
    g.panic_drop_bps_1s = req.panic_drop_bps_1s;
    g.pull_if_spread_bps_gt = req.pull_if_spread_bps_gt;
    g.exit_ratio_ppm = static_cast<int32_t>(clamp_i64(req.exit_ratio_ppm, 0, kRateScale));
    g.cooldown_ns = static_cast<uint64_t>(req.cooldown_ms) * 1'000'000ULL;
    g.has_triggered = false;
    g.last_trigger_ts_ns = 0;

    if (g.enabled) {
      arm_guardrail_list(req.account_id);
    } else {
      disarm_guardrail_list(req.account_id);
    }
    return true;
  }

  [[nodiscard]] uint32_t armed_guardrail_count() const noexcept { return armed_guardrail_count_; }
  [[nodiscard]] AccountId armed_guardrail_account(uint32_t idx) const noexcept {
    return armed_guardrails_[idx];
  }

  void disarm_guardrail(AccountId acct_id) noexcept {
    if (acct_id < max_accounts_) {
      accounts_[acct_id].guardrail.enabled = false;
      disarm_guardrail_list(acct_id);
    }
  }

  [[nodiscard]] QuoteAmount total_backstop_loss_quote() const noexcept {
    return total_backstop_loss_quote_;
  }
  [[nodiscard]] QuoteAmount total_backstop_notional() const noexcept {
    return total_backstop_notional_;
  }
  [[nodiscard]] QuoteAmount insurance_surplus_quote() const noexcept {
    return insurance_surplus_quote_;
  }
  [[nodiscard]] uint32_t registered_account_count() const noexcept { return registered_count_; }
  [[nodiscard]] AccountId registered_account_at(uint32_t idx) const noexcept {
    return registered_accounts_[idx];
  }

  void remove_from_liq_heaps(AccountId acct_id) noexcept {
    long_liq_heap_.remove(acct_id);
    short_liq_heap_.remove(acct_id);
  }

private:
  void arm_guardrail_list(AccountId acct_id) noexcept {
    if (guardrail_slot_[acct_id] != kInvalidIdx) return;
    const uint32_t slot = armed_guardrail_count_++;
    armed_guardrails_[slot] = acct_id;
    guardrail_slot_[acct_id] = slot;
  }

  void disarm_guardrail_list(AccountId acct_id) noexcept {
    const uint32_t slot = guardrail_slot_[acct_id];
    if (slot == kInvalidIdx) return;
    const uint32_t last = --armed_guardrail_count_;
    guardrail_slot_[acct_id] = kInvalidIdx;
    if (slot != last) {
      const AccountId moved = armed_guardrails_[last];
      armed_guardrails_[slot] = moved;
      guardrail_slot_[moved] = slot;
    }
  }

  ExchangeConfig cfg_{};
  uint32_t max_accounts_ = 0;
  uint32_t registered_count_ = 0;
  std::unique_ptr<Account[]> accounts_;
  IndexedLiqHeap<true> long_liq_heap_;
  IndexedLiqHeap<false> short_liq_heap_;

  std::unique_ptr<AccountId[]> armed_guardrails_;
  std::unique_ptr<uint32_t[]> guardrail_slot_;
  std::unique_ptr<AccountId[]> registered_accounts_;
  uint32_t armed_guardrail_count_ = 0;

  QuoteAmount total_backstop_loss_quote_ = 0;
  QuoteAmount total_backstop_notional_ = 0;
  QuoteAmount insurance_surplus_quote_ = 0;
};

} // namespace swanpit
