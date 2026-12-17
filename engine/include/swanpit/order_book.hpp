#pragma once

#include "order_pool.hpp"
#include "types.hpp"

#include <bit>
#include <cassert>
#include <cstdint>
#include <cstring>
#include <memory>

namespace swanpit {

// ============================================================================
// 3-Level 64-bit Hierarchical Bitset (up to 2^19 = 524,288 active price ticks)
// O(1) set / clear / highest_set / lowest_set / prev_set / next_set (< 2ns).
// ============================================================================

class HierarchicalBitset {
public:
  explicit HierarchicalBitset(uint32_t num_bits = 524'288) { init(num_bits); }

  void init(uint32_t num_bits) {
    assert(num_bits > 0 && (num_bits % 64U) == 0);
    num_bits_ = num_bits;
    l2_words_ = num_bits / 64U;
    l1_words_ = (l2_words_ + 63U) / 64U;
    l0_words_ = (l1_words_ + 63U) / 64U;
    assert(l0_words_ <= 64U);

    l2_ = std::make_unique<uint64_t[]>(l2_words_);
    l1_ = std::make_unique<uint64_t[]>(l1_words_);
    reset();
  }

  void reset() noexcept {
    std::memset(l2_.get(), 0, sizeof(uint64_t) * l2_words_);
    std::memset(l1_.get(), 0, sizeof(uint64_t) * l1_words_);
    std::memset(l0_, 0, sizeof(l0_));
  }

  void set(uint32_t idx) noexcept {
    assert(idx < num_bits_);
    const uint32_t w2 = idx >> 6U;
    const uint32_t b2 = idx & 63U;
    l2_[w2] |= (1ULL << b2);
    const uint32_t w1 = w2 >> 6U;
    const uint32_t b1 = w2 & 63U;
    l1_[w1] |= (1ULL << b1);
    l0_[w1 >> 6U] |= (1ULL << (w1 & 63U));
  }

  void clear(uint32_t idx) noexcept {
    assert(idx < num_bits_);
    const uint32_t w2 = idx >> 6U;
    l2_[w2] &= ~(1ULL << (idx & 63U));
    if (l2_[w2] == 0ULL) {
      const uint32_t w1 = w2 >> 6U;
      l1_[w1] &= ~(1ULL << (w2 & 63U));
      if (l1_[w1] == 0ULL) {
        l0_[w1 >> 6U] &= ~(1ULL << (w1 & 63U));
      }
    }
  }

  [[nodiscard]] bool test(uint32_t idx) const noexcept {
    return (l2_[idx >> 6U] & (1ULL << (idx & 63U))) != 0ULL;
  }

  // Returns index of highest set bit, or -1 if empty.
  [[nodiscard]] int32_t highest_set() const noexcept {
    for (int32_t i0 = static_cast<int32_t>(l0_words_) - 1; i0 >= 0; --i0) {
      const uint64_t m0 = l0_[i0];
      if (m0 != 0ULL) {
        const uint32_t b0 = 63U - static_cast<uint32_t>(std::countl_zero(m0));
        const uint32_t w1 = (static_cast<uint32_t>(i0) << 6U) | b0;
        const uint32_t b1 = 63U - static_cast<uint32_t>(std::countl_zero(l1_[w1]));
        const uint32_t w2 = (w1 << 6U) | b1;
        const uint32_t b2 = 63U - static_cast<uint32_t>(std::countl_zero(l2_[w2]));
        return static_cast<int32_t>((w2 << 6U) | b2);
      }
    }
    return -1;
  }

  // Returns index of lowest set bit, or -1 if empty.
  [[nodiscard]] int32_t lowest_set() const noexcept {
    for (uint32_t i0 = 0; i0 < l0_words_; ++i0) {
      const uint64_t m0 = l0_[i0];
      if (m0 != 0ULL) {
        const uint32_t b0 = static_cast<uint32_t>(std::countr_zero(m0));
        const uint32_t w1 = (i0 << 6U) | b0;
        const uint32_t b1 = static_cast<uint32_t>(std::countr_zero(l1_[w1]));
        const uint32_t w2 = (w1 << 6U) | b1;
        const uint32_t b2 = static_cast<uint32_t>(std::countr_zero(l2_[w2]));
        return static_cast<int32_t>((w2 << 6U) | b2);
      }
    }
    return -1;
  }

  // Returns highest set bit strictly less than `idx`, or -1 if none.
  [[nodiscard]] int32_t prev_set(uint32_t idx) const noexcept {
    if (idx == 0) return -1;
    uint32_t target = idx - 1U;
    uint32_t w2 = target >> 6U;
    uint32_t b2 = target & 63U;

    const uint64_t mask2 = (b2 == 63U) ? ~0ULL : ((1ULL << (b2 + 1U)) - 1ULL);
    uint64_t m2 = l2_[w2] & mask2;
    if (m2 != 0ULL) {
      return static_cast<int32_t>((w2 << 6U) | (63U - static_cast<uint32_t>(std::countl_zero(m2))));
    }

    uint32_t w1 = w2 >> 6U;
    uint32_t b1 = w2 & 63U;
    if (b1 > 0) {
      const uint64_t m1 = l1_[w1] & ((1ULL << b1) - 1ULL);
      if (m1 != 0ULL) {
        const uint32_t nb1 = 63U - static_cast<uint32_t>(std::countl_zero(m1));
        const uint32_t nw2 = (w1 << 6U) | nb1;
        return static_cast<int32_t>((nw2 << 6U) |
                                    (63U - static_cast<uint32_t>(std::countl_zero(l2_[nw2]))));
      }
    }

    int32_t i0 = static_cast<int32_t>(w1 >> 6U);
    uint32_t b0 = w1 & 63U;
    if (b0 > 0) {
      const uint64_t m0 = l0_[i0] & ((1ULL << b0) - 1ULL);
      if (m0 != 0ULL) {
        const uint32_t nb0 = 63U - static_cast<uint32_t>(std::countl_zero(m0));
        const uint32_t nw1 = (static_cast<uint32_t>(i0) << 6U) | nb0;
        const uint32_t nb1 = 63U - static_cast<uint32_t>(std::countl_zero(l1_[nw1]));
        const uint32_t nw2 = (nw1 << 6U) | nb1;
        return static_cast<int32_t>((nw2 << 6U) |
                                    (63U - static_cast<uint32_t>(std::countl_zero(l2_[nw2]))));
      }
    }

    for (int32_t prev_i0 = i0 - 1; prev_i0 >= 0; --prev_i0) {
      const uint64_t m0 = l0_[prev_i0];
      if (m0 != 0ULL) {
        const uint32_t nb0 = 63U - static_cast<uint32_t>(std::countl_zero(m0));
        const uint32_t nw1 = (static_cast<uint32_t>(prev_i0) << 6U) | nb0;
        const uint32_t nb1 = 63U - static_cast<uint32_t>(std::countl_zero(l1_[nw1]));
        const uint32_t nw2 = (nw1 << 6U) | nb1;
        return static_cast<int32_t>((nw2 << 6U) |
                                    (63U - static_cast<uint32_t>(std::countl_zero(l2_[nw2]))));
      }
    }
    return -1;
  }

  // Returns lowest set bit strictly greater than `idx`, or -1 if none.
  [[nodiscard]] int32_t next_set(uint32_t idx) const noexcept {
    uint32_t target = idx + 1U;
    if (target >= num_bits_) return -1;
    uint32_t w2 = target >> 6U;
    uint32_t b2 = target & 63U;

    const uint64_t m2 = l2_[w2] & (~0ULL << b2);
    if (m2 != 0ULL) {
      return static_cast<int32_t>((w2 << 6U) | static_cast<uint32_t>(std::countr_zero(m2)));
    }

    uint32_t w1 = w2 >> 6U;
    uint32_t b1 = w2 & 63U;
    if (b1 < 63U) {
      const uint64_t m1 = l1_[w1] & (~0ULL << (b1 + 1U));
      if (m1 != 0ULL) {
        const uint32_t nb1 = static_cast<uint32_t>(std::countr_zero(m1));
        const uint32_t nw2 = (w1 << 6U) | nb1;
        return static_cast<int32_t>((nw2 << 6U) | static_cast<uint32_t>(std::countr_zero(l2_[nw2])));
      }
    }

    uint32_t i0 = w1 >> 6U;
    uint32_t b0 = w1 & 63U;
    if (b0 < 63U) {
      const uint64_t m0 = l0_[i0] & (~0ULL << (b0 + 1U));
      if (m0 != 0ULL) {
        const uint32_t nb0 = static_cast<uint32_t>(std::countr_zero(m0));
        const uint32_t nw1 = (i0 << 6U) | nb0;
        const uint32_t nb1 = static_cast<uint32_t>(std::countr_zero(l1_[nw1]));
        const uint32_t nw2 = (nw1 << 6U) | nb1;
        return static_cast<int32_t>((nw2 << 6U) | static_cast<uint32_t>(std::countr_zero(l2_[nw2])));
      }
    }

    for (uint32_t next_i0 = i0 + 1U; next_i0 < l0_words_; ++next_i0) {
      const uint64_t m0 = l0_[next_i0];
      if (m0 != 0ULL) {
        const uint32_t nb0 = static_cast<uint32_t>(std::countr_zero(m0));
        const uint32_t nw1 = (next_i0 << 6U) | nb0;
        const uint32_t nb1 = static_cast<uint32_t>(std::countr_zero(l1_[nw1]));
        const uint32_t nw2 = (nw1 << 6U) | nb1;
        return static_cast<int32_t>((nw2 << 6U) | static_cast<uint32_t>(std::countr_zero(l2_[nw2])));
      }
    }
    return -1;
  }

private:
  uint32_t num_bits_ = 0;
  uint32_t l2_words_ = 0;
  uint32_t l1_words_ = 0;
  uint32_t l0_words_ = 0;
  std::unique_ptr<uint64_t[]> l2_;
  std::unique_ptr<uint64_t[]> l1_;
  uint64_t l0_[64]{};
};

// ============================================================================
// L3 Price-Time Priority OrderBook (Zero-Alloc Hot Path + Built-in STP)
// - Active window: O(1) indexed PriceLevel array + 3-level 64-bit Bitset
// - Overflow levels: Pre-allocated sorted intrusive doubly-linked lists for
//   extreme crash prices outside active window (still 100% zero heap alloc!)
// - Per-account order lists: O(k) BatchCancel without scanning the book
// ============================================================================

struct PriceLevel {
  uint32_t head_idx = kInvalidIdx;
  uint32_t tail_idx = kInvalidIdx;
  QtyLot total_qty = 0;
};
static_assert(sizeof(PriceLevel) == 16);

struct OverflowLevel {
  PriceTick price = 0;
  QtyLot total_qty = 0;
  uint32_t head_idx = kInvalidIdx;
  uint32_t tail_idx = kInvalidIdx;
  uint32_t prev_lvl = kInvalidIdx;
  uint32_t next_lvl = kInvalidIdx;
  Side side = Side::Buy;
  uint8_t region = 0; // 0 = below window, 1 = above window
  uint8_t pad[6]{};
};

struct MatchResult {
  OrderId assigned_order_id = 0;
  QtyLot filled_qty = 0;
  QtyLot leaves_qty = 0;
  PriceTick last_fill_price = 0;
  uint32_t fill_count = 0;
  uint32_t stp_cancel_count = 0;
  bool rested = false;
  RejectReason reject_reason = RejectReason::None;
};

class OrderBook {
public:
  explicit OrderBook(const ExchangeConfig& cfg = ExchangeConfig{}) { init(cfg); }

  void init(const ExchangeConfig& cfg) {
    window_size_ = cfg.price_window_size;
    window_base_ = std::max<PriceTick>(1, cfg.initial_ref_price - static_cast<PriceTick>(window_size_ / 2));
    max_accounts_ = cfg.max_accounts;
    max_overflow_ = cfg.max_overflow_levels;

    pool_.init(cfg.max_orders);
    index_.init(cfg.max_orders);
    levels_ = std::make_unique<PriceLevel[]>(window_size_);
    bid_bits_.init(window_size_);
    ask_bits_.init(window_size_);

    ovf_pool_ = std::make_unique<OverflowLevel[]>(max_overflow_);
    acct_order_heads_ = std::make_unique<uint32_t[]>(max_accounts_);
    reset(cfg.initial_ref_price);
  }

  void reset(PriceTick ref_price = 0) noexcept {
    if (ref_price > 0) {
      window_base_ = std::max<PriceTick>(1, ref_price - static_cast<PriceTick>(window_size_ / 2));
    }
    pool_.reset();
    index_.reset();
    for (uint32_t i = 0; i < window_size_; ++i) {
      levels_[i] = PriceLevel{};
    }
    bid_bits_.reset();
    ask_bits_.reset();

    for (uint32_t i = 0; i + 1 < max_overflow_; ++i) {
      ovf_pool_[i].next_lvl = i + 1;
    }
    ovf_pool_[max_overflow_ - 1].next_lvl = kInvalidIdx;
    ovf_free_head_ = 0;

    bid_ovf_high_head_ = kInvalidIdx;
    bid_ovf_low_head_ = kInvalidIdx;
    ask_ovf_low_head_ = kInvalidIdx;
    ask_ovf_high_head_ = kInvalidIdx;

    for (uint32_t i = 0; i < max_accounts_; ++i) {
      acct_order_heads_[i] = kInvalidIdx;
    }
  }

  [[nodiscard]] PriceTick best_bid() const noexcept {
    if (bid_ovf_high_head_ != kInvalidIdx) {
      return ovf_pool_[bid_ovf_high_head_].price;
    }
    const int32_t bit = bid_bits_.highest_set();
    if (bit >= 0) {
      return window_base_ + static_cast<PriceTick>(bit);
    }
    if (bid_ovf_low_head_ != kInvalidIdx) {
      return ovf_pool_[bid_ovf_low_head_].price;
    }
    return 0;
  }

  [[nodiscard]] PriceTick best_ask() const noexcept {
    if (ask_ovf_low_head_ != kInvalidIdx) {
      return ovf_pool_[ask_ovf_low_head_].price;
    }
    const int32_t bit = ask_bits_.lowest_set();
    if (bit >= 0) {
      return window_base_ + static_cast<PriceTick>(bit);
    }
    if (ask_ovf_high_head_ != kInvalidIdx) {
      return ovf_pool_[ask_ovf_high_head_].price;
    }
    return 0;
  }

  [[nodiscard]] bool has_bid() const noexcept { return best_bid() > 0; }
  [[nodiscard]] bool has_ask() const noexcept { return best_ask() > 0; }

  [[nodiscard]] uint32_t active_order_count() const noexcept { return pool_.active_count(); }

  [[nodiscard]] const OrderNode* find_order(OrderId order_id) const noexcept {
    const uint32_t idx = index_.find(order_id);
    if (idx == kInvalidIdx) return nullptr;
    return &pool_.get(idx);
  }

  // Matches an incoming order with Price-Time Priority and built-in Cancel-Resting STP.
  // Callbacks:
  //   on_trade(const OrderNode& maker, PriceTick exec_price, QtyLot exec_qty)
  //   on_stp_cancel(const OrderNode& canceled_maker)
  struct DefaultMakerCap {
    QtyLot operator()(const OrderNode& maker) const noexcept { return maker.leaves_qty; }
  };

  template <typename OnTradeFn, typename OnStpCancelFn, typename MakerCapFn = DefaultMakerCap>
  MatchResult match_and_rest(OrderId order_id,
                             AccountId account_id,
                             Side side,
                             OrderType type,
                             TimeInForce tif,
                             PriceTick limit_price,
                             QtyLot qty,
                             uint8_t flags,
                             SimTimeNs sim_ts_ns,
                             OnTradeFn&& on_trade,
                             OnStpCancelFn&& on_stp_cancel,
                             MakerCapFn&& maker_cap = DefaultMakerCap{}) noexcept {
    MatchResult res{};
    res.assigned_order_id = order_id;
    res.leaves_qty = qty;

    if (qty <= 0 || (type == OrderType::Limit && limit_price <= 0)) {
      res.reject_reason = RejectReason::InvalidPriceOrQty;
      return res;
    }

    // PostOnly check: reject immediately if order would cross best opposite level
    if (type == OrderType::Limit && tif == TimeInForce::PostOnly) {
      if (side == Side::Buy) {
        const PriceTick ba = best_ask();
        if (ba > 0 && limit_price >= ba) {
          res.reject_reason = RejectReason::PostOnlyWouldCross;
          return res;
        }
      } else {
        const PriceTick bb = best_bid();
        if (bb > 0 && limit_price <= bb) {
          res.reject_reason = RejectReason::PostOnlyWouldCross;
          return res;
        }
      }
    }

    // FOK pre-check: ensure total non-self opposite liquidity within price limit >= qty
    if (tif == TimeInForce::FOK) {
      if (!can_fill_fok(side, account_id, type, limit_price, qty)) {
        res.reject_reason = RejectReason::FokUnfillable;
        return res;
      }
    }

    // Execute matching loop against opposite book
    const bool has_price_limit = (type == OrderType::Limit) ||
                                 (type == OrderType::LiquidationMarket && limit_price > 0) ||
                                 (type == OrderType::Market && limit_price > 0);
    QtyLot remaining = qty;

    while (remaining > 0) {
      uint32_t level_ref = kInvalidIdx;
      PriceTick level_price = 0;
      if (side == Side::Buy) {
        if (!peek_best_ask_level(level_ref, level_price)) break;
        if (has_price_limit && level_price > limit_price) break;
      } else {
        if (!peek_best_bid_level(level_ref, level_price)) break;
        if (has_price_limit && level_price < limit_price) break;
      }

      uint32_t maker_idx = level_head(level_ref);
      while (remaining > 0 && maker_idx != kInvalidIdx) {
        OrderNode& maker = pool_.get(maker_idx);
        const uint32_t next_maker_idx = maker.next_idx;

        // Built-in Cancel-Resting Self-Trade Prevention (STP)
        if (maker.account_id == account_id) {
          on_stp_cancel(maker);
          unlink_and_free_order(maker_idx);
          ++res.stp_cancel_count;
          maker_idx = next_maker_idx;
          continue;
        }

        // Fill-time ReduceOnly enforcement for resting maker orders:
        // guarantees a resting ReduceOnly order can never flip its owner's position.
        if (maker.is_reduce_only()) {
          const QtyLot allowed = maker_cap(maker);
          if (allowed <= 0) {
            on_stp_cancel(maker);
            unlink_and_free_order(maker_idx);
            maker_idx = next_maker_idx;
            continue;
          }
          if (allowed < maker.leaves_qty) {
            const QtyLot trim = maker.leaves_qty - allowed;
            OrderNode trimmed = maker;
            trimmed.leaves_qty = trim;
            maker.leaves_qty = allowed;
            subtract_level_qty(level_ref, trim);
            on_stp_cancel(trimmed);
          }
        }

        const QtyLot fill_qty = std::min(remaining, maker.leaves_qty);
        remaining -= fill_qty;
        maker.leaves_qty -= fill_qty;
        subtract_level_qty(level_ref, fill_qty);

        res.filled_qty += fill_qty;
        res.last_fill_price = level_price;
        ++res.fill_count;

        on_trade(maker, level_price, fill_qty);

        if (maker.leaves_qty == 0) {
          unlink_and_free_order(maker_idx);
        }
        maker_idx = next_maker_idx;
      }
    }

    res.leaves_qty = remaining;

    // Rest remaining quantity on the book if GTC or PostOnly Limit order
    if (remaining > 0 && type == OrderType::Limit &&
        (tif == TimeInForce::GTC || tif == TimeInForce::PostOnly)) {
      // Dynamic O(1) window re-anchor when book is empty and price drifted outside active window
      // (keeps LUNA $1.00 crashes on the fast bitmap path instead of overflow linked lists!)
      if (active_order_count() == 0 &&
          (limit_price < window_base_ ||
           limit_price >= window_base_ + static_cast<PriceTick>(window_size_))) {
        window_base_ = std::max<PriceTick>(1, limit_price - static_cast<PriceTick>(window_size_ / 2));
      }
      const uint32_t node_idx = pool_.allocate();
      if (node_idx == kInvalidIdx) {
        if (res.filled_qty == 0) {
          res.reject_reason = RejectReason::PoolExhausted;
        }
        return res;
      }
      OrderNode& node = pool_.get(node_idx);
      node.order_id = order_id;
      node.account_id = account_id;
      node.price = limit_price;
      node.orig_qty = qty;
      node.leaves_qty = remaining;
      node.timestamp_ns = sim_ts_ns;
      node.side = side;
      node.type = type;
      node.tif = tif;
      node.flags = flags;
      node.set_active(true);

      if (!insert_resting_order(node_idx)) {
        pool_.release(node_idx);
        if (res.filled_qty == 0) {
          res.reject_reason = RejectReason::PoolExhausted;
        }
        return res;
      }
      res.rested = true;
    }

    return res;
  }

  // O(1) cancel by OrderId. Populates `out_canceled` if found and authorized.
  bool cancel_order(OrderId order_id,
                    AccountId account_id,
                    bool bypass_owner_check,
                    OrderNode& out_canceled) noexcept {
    const uint32_t idx = index_.find(order_id);
    if (idx == kInvalidIdx) return false;
    OrderNode& node = pool_.get(idx);
    if (!bypass_owner_check && node.account_id != account_id) {
      return false;
    }
    out_canceled = node;
    unlink_and_free_order(idx);
    return true;
  }

  // O(k) batch cancel for a single account (k = number of resting orders owned by account).
  template <typename OnCancelFn>
  uint32_t batch_cancel(AccountId account_id,
                        SideFilter filter,
                        OnCancelFn&& on_cancel) noexcept {
    if (account_id >= max_accounts_) return 0;
    uint32_t count = 0;
    uint32_t idx = acct_order_heads_[account_id];
    while (idx != kInvalidIdx) {
      const uint32_t next_idx = pool_.acct_link(idx).next_idx;
      const OrderNode& node = pool_.get(idx);
      const bool match_side = (filter == SideFilter::Both) ||
                              (filter == SideFilter::BuyOnly && node.side == Side::Buy) ||
                              (filter == SideFilter::SellOnly && node.side == Side::Sell);
      if (match_side) {
        OrderNode copy = node;
        unlink_and_free_order(idx);
        on_cancel(copy);
        ++count;
      }
      idx = next_idx;
    }
    return count;
  }

  // Enforces ReduceOnly invariants for an account's resting orders after a position reduction/flip.
  template <typename OnReleaseFn>
  uint32_t enforce_reduce_only(AccountId account_id,
                               QtyLot position_qty,
                               OnReleaseFn&& on_release) noexcept {
    if (account_id >= max_accounts_) return 0;
    uint32_t touched = 0;
    QtyLot rem_budget = abs_i64(position_qty);
    uint32_t idx = acct_order_heads_[account_id];
    while (idx != kInvalidIdx) {
      const uint32_t next_idx = pool_.acct_link(idx).next_idx;
      OrderNode& node = pool_.get(idx);
      if (node.is_reduce_only()) {
        const bool reduces =
            (position_qty > 0 && node.side == Side::Sell) ||
            (position_qty < 0 && node.side == Side::Buy);
        if (!reduces || rem_budget <= 0) {
          OrderNode copy = node;
          unlink_and_free_order(idx);
          on_release(copy);
          ++touched;
        } else if (node.leaves_qty > rem_budget) {
          const QtyLot excess = node.leaves_qty - rem_budget;
          OrderNode copy = node;
          copy.leaves_qty = excess;
          node.leaves_qty = rem_budget;
          subtract_level_qty(node.level_idx, excess);
          on_release(copy);
          rem_budget = 0;
          ++touched;
        } else {
          rem_budget -= node.leaves_qty;
        }
      }
      idx = next_idx;
    }
    return touched;
  }

  // O(1) in-place quantity reduction preserving time priority.
  bool reduce_order_qty_in_place(OrderId order_id,
                                 AccountId account_id,
                                 QtyLot new_leaves_qty,
                                 OrderNode& out_updated,
                                 QtyLot& out_delta_reduced) noexcept {
    const uint32_t idx = index_.find(order_id);
    if (idx == kInvalidIdx) return false;
    OrderNode& node = pool_.get(idx);
    if (node.account_id != account_id) return false;
    if (new_leaves_qty <= 0 || new_leaves_qty >= node.leaves_qty) return false;

    const QtyLot delta = node.leaves_qty - new_leaves_qty;
    node.leaves_qty = new_leaves_qty;
    subtract_level_qty(node.level_idx, delta);
    out_updated = node;
    out_delta_reduced = delta;
    return true;
  }

  // Extracts top-N L2 snapshot levels (default up to kBookSnapshotLevels = 20).
  void fill_l2_snapshot(BookL2Snapshot& snap) const noexcept {
    uint8_t nb = 0;
    walk_bids([&](PriceTick p, QtyLot q) -> bool {
      snap.bids[nb].price = p;
      snap.bids[nb].qty = q;
      return ++nb < kBookSnapshotLevels;
    });
    snap.bid_levels_count = nb;
    for (uint8_t i = nb; i < kBookSnapshotLevels; ++i) {
      snap.bids[i] = PriceLevelSnapshot{0, 0};
    }

    uint8_t na = 0;
    walk_asks([&](PriceTick p, QtyLot q) -> bool {
      snap.asks[na].price = p;
      snap.asks[na].qty = q;
      return ++na < kBookSnapshotLevels;
    });
    snap.ask_levels_count = na;
    for (uint8_t i = na; i < kBookSnapshotLevels; ++i) {
      snap.asks[i] = PriceLevelSnapshot{0, 0};
    }

    snap.best_bid = nb > 0 ? snap.bids[0].price : 0;
    snap.best_ask = na > 0 ? snap.asks[0].price : 0;
  }

  // Computes total top-5 quantity across both sides (for Liquidity Evaporation telemetry).
  [[nodiscard]] QtyLot top5_total_depth() const noexcept {
    QtyLot total = 0;
    uint32_t n = 0;
    walk_bids([&](PriceTick, QtyLot q) -> bool {
      total += q;
      return ++n < 5;
    });
    n = 0;
    walk_asks([&](PriceTick, QtyLot q) -> bool {
      total += q;
      return ++n < 5;
    });
    return total;
  }

  // Computes volume-weighted impact mid price for a target notional on each side.
  [[nodiscard]] PriceTick compute_impact_mid(QuoteAmount impact_notional) const noexcept {
    const PriceTick impact_bid = compute_impact_side(true, impact_notional);
    const PriceTick impact_ask = compute_impact_side(false, impact_notional);
    if (impact_bid > 0 && impact_ask > 0) {
      return (impact_bid + impact_ask) / 2;
    }
    if (impact_bid > 0) return impact_bid;
    return impact_ask;
  }

  // Computes Order Book Imbalance across top 5 levels in ppm [-1,000,000, +1,000,000].
  [[nodiscard]] int32_t compute_obi_ppm(uint32_t depth_levels = 5) const noexcept {
    QtyLot bid_q = 0;
    QtyLot ask_q = 0;
    uint32_t n = 0;
    walk_bids([&](PriceTick, QtyLot q) -> bool {
      bid_q += q;
      return ++n < depth_levels;
    });
    n = 0;
    walk_asks([&](PriceTick, QtyLot q) -> bool {
      ask_q += q;
      return ++n < depth_levels;
    });
    const QtyLot sum = bid_q + ask_q;
    if (sum <= 0) return 0;
    return static_cast<int32_t>(mul_div_trunc(bid_q - ask_q, kRateScale, sum));
  }

private:
  [[nodiscard]] bool in_window(PriceTick price) const noexcept {
    return price >= window_base_ &&
           price < window_base_ + static_cast<PriceTick>(window_size_);
  }

  [[nodiscard]] uint32_t window_index(PriceTick price) const noexcept {
    return static_cast<uint32_t>(price - window_base_);
  }

  [[nodiscard]] bool peek_best_bid_level(uint32_t& out_level_ref,
                                         PriceTick& out_price) const noexcept {
    if (bid_ovf_high_head_ != kInvalidIdx) {
      out_level_ref = kOverflowLevelTag | bid_ovf_high_head_;
      out_price = ovf_pool_[bid_ovf_high_head_].price;
      return true;
    }
    const int32_t bit = bid_bits_.highest_set();
    if (bit >= 0) {
      out_level_ref = static_cast<uint32_t>(bit);
      out_price = window_base_ + static_cast<PriceTick>(bit);
      return true;
    }
    if (bid_ovf_low_head_ != kInvalidIdx) {
      out_level_ref = kOverflowLevelTag | bid_ovf_low_head_;
      out_price = ovf_pool_[bid_ovf_low_head_].price;
      return true;
    }
    return false;
  }

  [[nodiscard]] bool peek_best_ask_level(uint32_t& out_level_ref,
                                         PriceTick& out_price) const noexcept {
    if (ask_ovf_low_head_ != kInvalidIdx) {
      out_level_ref = kOverflowLevelTag | ask_ovf_low_head_;
      out_price = ovf_pool_[ask_ovf_low_head_].price;
      return true;
    }
    const int32_t bit = ask_bits_.lowest_set();
    if (bit >= 0) {
      out_level_ref = static_cast<uint32_t>(bit);
      out_price = window_base_ + static_cast<PriceTick>(bit);
      return true;
    }
    if (ask_ovf_high_head_ != kInvalidIdx) {
      out_level_ref = kOverflowLevelTag | ask_ovf_high_head_;
      out_price = ovf_pool_[ask_ovf_high_head_].price;
      return true;
    }
    return false;
  }

  [[nodiscard]] uint32_t level_head(uint32_t level_ref) const noexcept {
    if ((level_ref & kOverflowLevelTag) != 0U) {
      return ovf_pool_[level_ref & kOverflowIdxMask].head_idx;
    }
    return levels_[level_ref].head_idx;
  }

  void subtract_level_qty(uint32_t level_ref, QtyLot qty) noexcept {
    if ((level_ref & kOverflowLevelTag) != 0U) {
      ovf_pool_[level_ref & kOverflowIdxMask].total_qty -= qty;
    } else {
      levels_[level_ref].total_qty -= qty;
    }
  }

  [[nodiscard]] bool can_fill_fok(Side taker_side,
                                  AccountId taker_acct,
                                  OrderType type,
                                  PriceTick limit_price,
                                  QtyLot needed_qty) const noexcept {
    const bool has_limit = (type == OrderType::Limit) || (limit_price > 0);
    QtyLot available = 0;

    auto scan_level_orders = [&](uint32_t head_idx) noexcept {
      uint32_t idx = head_idx;
      while (idx != kInvalidIdx && available < needed_qty) {
        const OrderNode& m = pool_.get(idx);
        if (m.account_id != taker_acct) {
          available += m.leaves_qty;
        }
        idx = m.next_idx;
      }
    };

    if (taker_side == Side::Buy) {
      // Walk asks ascending
      uint32_t ovf = ask_ovf_low_head_;
      while (ovf != kInvalidIdx && available < needed_qty) {
        if (has_limit && ovf_pool_[ovf].price > limit_price) return false;
        scan_level_orders(ovf_pool_[ovf].head_idx);
        ovf = ovf_pool_[ovf].next_lvl;
      }
      int32_t bit = ask_bits_.lowest_set();
      while (bit >= 0 && available < needed_qty) {
        const PriceTick p = window_base_ + static_cast<PriceTick>(bit);
        if (has_limit && p > limit_price) return false;
        scan_level_orders(levels_[static_cast<size_t>(bit)].head_idx);
        bit = ask_bits_.next_set(static_cast<uint32_t>(bit));
      }
      ovf = ask_ovf_high_head_;
      while (ovf != kInvalidIdx && available < needed_qty) {
        if (has_limit && ovf_pool_[ovf].price > limit_price) return false;
        scan_level_orders(ovf_pool_[ovf].head_idx);
        ovf = ovf_pool_[ovf].next_lvl;
      }
    } else {
      // Walk bids descending
      uint32_t ovf = bid_ovf_high_head_;
      while (ovf != kInvalidIdx && available < needed_qty) {
        if (has_limit && ovf_pool_[ovf].price < limit_price) return false;
        scan_level_orders(ovf_pool_[ovf].head_idx);
        ovf = ovf_pool_[ovf].next_lvl;
      }
      int32_t bit = bid_bits_.highest_set();
      while (bit >= 0 && available < needed_qty) {
        const PriceTick p = window_base_ + static_cast<PriceTick>(bit);
        if (has_limit && p < limit_price) return false;
        scan_level_orders(levels_[static_cast<size_t>(bit)].head_idx);
        bit = bid_bits_.prev_set(static_cast<uint32_t>(bit));
      }
      ovf = bid_ovf_low_head_;
      while (ovf != kInvalidIdx && available < needed_qty) {
        if (has_limit && ovf_pool_[ovf].price < limit_price) return false;
        scan_level_orders(ovf_pool_[ovf].head_idx);
        ovf = ovf_pool_[ovf].next_lvl;
      }
    }
    return available >= needed_qty;
  }

  bool insert_resting_order(uint32_t node_idx) noexcept {
    OrderNode& node = pool_.get(node_idx);
    if (!index_.insert(node.order_id, node_idx)) {
      return false;
    }

    if (in_window(node.price)) {
      const uint32_t widx = window_index(node.price);
      PriceLevel& lvl = levels_[widx];
      node.level_idx = widx;
      node.prev_idx = lvl.tail_idx;
      node.next_idx = kInvalidIdx;
      if (lvl.tail_idx != kInvalidIdx) {
        pool_.get(lvl.tail_idx).next_idx = node_idx;
      } else {
        lvl.head_idx = node_idx;
        if (node.side == Side::Buy) {
          bid_bits_.set(widx);
        } else {
          ask_bits_.set(widx);
        }
      }
      lvl.tail_idx = node_idx;
      lvl.total_qty += node.leaves_qty;
    } else {
      const uint32_t ovf_idx = find_or_create_overflow_level(node.side, node.price);
      if (ovf_idx == kInvalidIdx) {
        index_.erase(node.order_id);
        return false;
      }
      OverflowLevel& lvl = ovf_pool_[ovf_idx];
      node.level_idx = kOverflowLevelTag | ovf_idx;
      node.prev_idx = lvl.tail_idx;
      node.next_idx = kInvalidIdx;
      if (lvl.tail_idx != kInvalidIdx) {
        pool_.get(lvl.tail_idx).next_idx = node_idx;
      } else {
        lvl.head_idx = node_idx;
      }
      lvl.tail_idx = node_idx;
      lvl.total_qty += node.leaves_qty;
    }

    // Link into per-account doubly-linked list for O(k) BatchCancel
    if (node.account_id < max_accounts_) {
      const uint32_t old_head = acct_order_heads_[node.account_id];
      AccountOrderLink& link = pool_.acct_link(node_idx);
      link.prev_idx = kInvalidIdx;
      link.next_idx = old_head;
      if (old_head != kInvalidIdx) {
        pool_.acct_link(old_head).prev_idx = node_idx;
      }
      acct_order_heads_[node.account_id] = node_idx;
    }
    return true;
  }

  void unlink_and_free_order(uint32_t node_idx) noexcept {
    OrderNode& node = pool_.get(node_idx);
    index_.erase(node.order_id);

    // Unlink from per-account list
    if (node.account_id < max_accounts_) {
      const AccountOrderLink& link = pool_.acct_link(node_idx);
      if (link.prev_idx != kInvalidIdx) {
        pool_.acct_link(link.prev_idx).next_idx = link.next_idx;
      } else {
        acct_order_heads_[node.account_id] = link.next_idx;
      }
      if (link.next_idx != kInvalidIdx) {
        pool_.acct_link(link.next_idx).prev_idx = link.prev_idx;
      }
    }

    // Unlink from price level
    if ((node.level_idx & kOverflowLevelTag) != 0U) {
      const uint32_t ovf_idx = node.level_idx & kOverflowIdxMask;
      OverflowLevel& lvl = ovf_pool_[ovf_idx];
      if (node.leaves_qty > 0) {
        lvl.total_qty -= node.leaves_qty;
      }
      if (node.prev_idx != kInvalidIdx) {
        pool_.get(node.prev_idx).next_idx = node.next_idx;
      } else {
        lvl.head_idx = node.next_idx;
      }
      if (node.next_idx != kInvalidIdx) {
        pool_.get(node.next_idx).prev_idx = node.prev_idx;
      } else {
        lvl.tail_idx = node.prev_idx;
      }
      if (lvl.head_idx == kInvalidIdx) {
        remove_overflow_level(ovf_idx);
      }
    } else {
      const uint32_t widx = node.level_idx;
      PriceLevel& lvl = levels_[widx];
      if (node.leaves_qty > 0) {
        lvl.total_qty -= node.leaves_qty;
      }
      if (node.prev_idx != kInvalidIdx) {
        pool_.get(node.prev_idx).next_idx = node.next_idx;
      } else {
        lvl.head_idx = node.next_idx;
      }
      if (node.next_idx != kInvalidIdx) {
        pool_.get(node.next_idx).prev_idx = node.prev_idx;
      } else {
        lvl.tail_idx = node.prev_idx;
      }
      if (lvl.head_idx == kInvalidIdx) {
        lvl.total_qty = 0;
        if (node.side == Side::Buy) {
          bid_bits_.clear(widx);
        } else {
          ask_bits_.clear(widx);
        }
      }
    }

    pool_.release(node_idx);
  }

  uint32_t& overflow_list_head(Side side, uint8_t region) noexcept {
    if (side == Side::Buy) {
      return region == 1 ? bid_ovf_high_head_ : bid_ovf_low_head_;
    }
    return region == 0 ? ask_ovf_low_head_ : ask_ovf_high_head_;
  }

  uint32_t find_or_create_overflow_level(Side side, PriceTick price) noexcept {
    const uint8_t region = (price >= window_base_ + static_cast<PriceTick>(window_size_)) ? 1 : 0;
    const bool descending = (side == Side::Buy);
    uint32_t& head = overflow_list_head(side, region);

    uint32_t prev = kInvalidIdx;
    uint32_t curr = head;
    while (curr != kInvalidIdx) {
      const PriceTick cp = ovf_pool_[curr].price;
      if (cp == price) return curr;
      if (descending ? (price > cp) : (price < cp)) break;
      prev = curr;
      curr = ovf_pool_[curr].next_lvl;
    }

    if (ovf_free_head_ == kInvalidIdx) return kInvalidIdx;
    const uint32_t idx = ovf_free_head_;
    ovf_free_head_ = ovf_pool_[idx].next_lvl;

    OverflowLevel& lvl = ovf_pool_[idx];
    lvl.price = price;
    lvl.total_qty = 0;
    lvl.head_idx = kInvalidIdx;
    lvl.tail_idx = kInvalidIdx;
    lvl.side = side;
    lvl.region = region;
    lvl.prev_lvl = prev;
    lvl.next_lvl = curr;

    if (prev != kInvalidIdx) {
      ovf_pool_[prev].next_lvl = idx;
    } else {
      head = idx;
    }
    if (curr != kInvalidIdx) {
      ovf_pool_[curr].prev_lvl = idx;
    }
    return idx;
  }

  void remove_overflow_level(uint32_t idx) noexcept {
    OverflowLevel& lvl = ovf_pool_[idx];
    uint32_t& head = overflow_list_head(lvl.side, lvl.region);
    if (lvl.prev_lvl != kInvalidIdx) {
      ovf_pool_[lvl.prev_lvl].next_lvl = lvl.next_lvl;
    } else {
      head = lvl.next_lvl;
    }
    if (lvl.next_lvl != kInvalidIdx) {
      ovf_pool_[lvl.next_lvl].prev_lvl = lvl.prev_lvl;
    }
    lvl.next_lvl = ovf_free_head_;
    ovf_free_head_ = idx;
  }

  template <typename Fn>
  void walk_bids(Fn&& fn) const noexcept {
    uint32_t ovf = bid_ovf_high_head_;
    while (ovf != kInvalidIdx) {
      if (!fn(ovf_pool_[ovf].price, ovf_pool_[ovf].total_qty)) return;
      ovf = ovf_pool_[ovf].next_lvl;
    }
    int32_t bit = bid_bits_.highest_set();
    while (bit >= 0) {
      if (!fn(window_base_ + static_cast<PriceTick>(bit),
              levels_[static_cast<size_t>(bit)].total_qty)) {
        return;
      }
      bit = bid_bits_.prev_set(static_cast<uint32_t>(bit));
    }
    ovf = bid_ovf_low_head_;
    while (ovf != kInvalidIdx) {
      if (!fn(ovf_pool_[ovf].price, ovf_pool_[ovf].total_qty)) return;
      ovf = ovf_pool_[ovf].next_lvl;
    }
  }

  template <typename Fn>
  void walk_asks(Fn&& fn) const noexcept {
    uint32_t ovf = ask_ovf_low_head_;
    while (ovf != kInvalidIdx) {
      if (!fn(ovf_pool_[ovf].price, ovf_pool_[ovf].total_qty)) return;
      ovf = ovf_pool_[ovf].next_lvl;
    }
    int32_t bit = ask_bits_.lowest_set();
    while (bit >= 0) {
      if (!fn(window_base_ + static_cast<PriceTick>(bit),
              levels_[static_cast<size_t>(bit)].total_qty)) {
        return;
      }
      bit = ask_bits_.next_set(static_cast<uint32_t>(bit));
    }
    ovf = ask_ovf_high_head_;
    while (ovf != kInvalidIdx) {
      if (!fn(ovf_pool_[ovf].price, ovf_pool_[ovf].total_qty)) return;
      ovf = ovf_pool_[ovf].next_lvl;
    }
  }

  [[nodiscard]] PriceTick compute_impact_side(bool is_bid, QuoteAmount target_notional) const noexcept {
    if (target_notional <= 0) return is_bid ? best_bid() : best_ask();
    __int128 accum_notional = 0;
    __int128 accum_qty = 0;
    auto accumulate = [&](PriceTick p, QtyLot q) -> bool {
      if (q <= 0 || p <= 0) return true;
      const __int128 lvl_notional = static_cast<__int128>(p) * static_cast<__int128>(q);
      if (accum_notional + lvl_notional >= static_cast<__int128>(target_notional)) {
        const __int128 rem_notional = static_cast<__int128>(target_notional) - accum_notional;
        const __int128 take_qty = (rem_notional + p - 1) / p;
        accum_notional += take_qty * static_cast<__int128>(p);
        accum_qty += take_qty;
        return false;
      }
      accum_notional += lvl_notional;
      accum_qty += q;
      return true;
    };
    if (is_bid) {
      walk_bids(accumulate);
    } else {
      walk_asks(accumulate);
    }
    if (accum_qty == 0) return 0;
    return static_cast<PriceTick>(accum_notional / accum_qty);
  }

  uint32_t window_size_ = 0;
  PriceTick window_base_ = 1;
  uint32_t max_accounts_ = 0;
  uint32_t max_overflow_ = 0;

  OrderPool pool_;
  OrderIndex index_;
  std::unique_ptr<PriceLevel[]> levels_;
  HierarchicalBitset bid_bits_;
  HierarchicalBitset ask_bits_;

  std::unique_ptr<OverflowLevel[]> ovf_pool_;
  uint32_t ovf_free_head_ = kInvalidIdx;
  uint32_t bid_ovf_high_head_ = kInvalidIdx;
  uint32_t bid_ovf_low_head_ = kInvalidIdx;
  uint32_t ask_ovf_low_head_ = kInvalidIdx;
  uint32_t ask_ovf_high_head_ = kInvalidIdx;

  std::unique_ptr<uint32_t[]> acct_order_heads_;
};

} // namespace swanpit
