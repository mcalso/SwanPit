#pragma once

#include "types.hpp"

#include <cassert>
#include <cstdint>
#include <cstring>
#include <memory>

namespace swanpit {

// ============================================================================
// Pre-Allocated Zero-Alloc OrderPool (Slab + Intrusive O(1) Freelist)
// Theatre profile: 65,536 nodes = 4 MB
// Bench profile: 1,048,576 nodes = 64 MB
// ============================================================================

class OrderPool {
public:
  explicit OrderPool(uint32_t capacity = 65'536) { init(capacity); }

  void init(uint32_t capacity) {
    assert(capacity > 0 && capacity < kInvalidIdx);
    capacity_ = capacity;
    nodes_ = std::make_unique<OrderNode[]>(capacity_);
    acct_links_ = std::make_unique<AccountOrderLink[]>(capacity_);
    reset();
  }

  void reset() noexcept {
    for (uint32_t i = 0; i + 1 < capacity_; ++i) {
      nodes_[i].next_idx = i + 1;
      nodes_[i].flags = 0;
      acct_links_[i] = {};
    }
    nodes_[capacity_ - 1].next_idx = kInvalidIdx;
    nodes_[capacity_ - 1].flags = 0;
    acct_links_[capacity_ - 1] = {};
    free_head_ = 0;
    active_count_ = 0;
  }

  [[nodiscard]] uint32_t allocate() noexcept {
    if (free_head_ == kInvalidIdx) {
      return kInvalidIdx;
    }
    const uint32_t idx = free_head_;
    free_head_ = nodes_[idx].next_idx;
    nodes_[idx].prev_idx = kInvalidIdx;
    nodes_[idx].next_idx = kInvalidIdx;
    nodes_[idx].level_idx = kInvalidIdx;
    acct_links_[idx].prev_idx = kInvalidIdx;
    acct_links_[idx].next_idx = kInvalidIdx;
    ++active_count_;
    return idx;
  }

  void release(uint32_t idx) noexcept {
    assert(idx < capacity_);
    nodes_[idx].flags = 0;
    nodes_[idx].next_idx = free_head_;
    free_head_ = idx;
    --active_count_;
  }

  [[nodiscard]] OrderNode& get(uint32_t idx) noexcept { return nodes_[idx]; }
  [[nodiscard]] const OrderNode& get(uint32_t idx) const noexcept { return nodes_[idx]; }

  [[nodiscard]] AccountOrderLink& acct_link(uint32_t idx) noexcept { return acct_links_[idx]; }
  [[nodiscard]] const AccountOrderLink& acct_link(uint32_t idx) const noexcept {
    return acct_links_[idx];
  }

  [[nodiscard]] uint32_t capacity() const noexcept { return capacity_; }
  [[nodiscard]] uint32_t active_count() const noexcept { return active_count_; }

private:
  uint32_t capacity_ = 0;
  uint32_t free_head_ = kInvalidIdx;
  uint32_t active_count_ = 0;
  std::unique_ptr<OrderNode[]> nodes_;
  std::unique_ptr<AccountOrderLink[]> acct_links_;
};

// ============================================================================
// Flat Open-Addressing OrderIndex (OrderId -> pool_idx)
// Uses backward-shift deletion so tombstones never accumulate on hot path.
// Zero dynamic allocation after init().
// ============================================================================

class OrderIndex {
public:
  struct Entry {
    OrderId key = 0; // 0 denotes empty slot (valid OrderId >= 1)
    uint32_t value = kInvalidIdx;
    uint32_t pad = 0;
  };
  static_assert(sizeof(Entry) == 16);

  explicit OrderIndex(uint32_t max_orders = 65'536) { init(max_orders); }

  void init(uint32_t max_orders) {
    // Power of 2 >= 2 * max_orders (ensures load factor <= 0.5)
    uint32_t cap = 16;
    while (cap < max_orders * 2U) {
      cap <<= 1U;
    }
    capacity_ = cap;
    mask_ = cap - 1U;
    table_ = std::make_unique<Entry[]>(capacity_);
    reset();
  }

  void reset() noexcept {
    std::memset(table_.get(), 0, sizeof(Entry) * capacity_);
    size_ = 0;
  }

  bool insert(OrderId key, uint32_t pool_idx) noexcept {
    assert(key != 0);
    if (size_ >= capacity_ - 1U) {
      return false;
    }
    uint32_t slot = hash_slot(key);
    while (table_[slot].key != 0) {
      if (table_[slot].key == key) {
        table_[slot].value = pool_idx;
        return true;
      }
      slot = (slot + 1U) & mask_;
    }
    table_[slot].key = key;
    table_[slot].value = pool_idx;
    ++size_;
    return true;
  }

  [[nodiscard]] uint32_t find(OrderId key) const noexcept {
    if (key == 0) return kInvalidIdx;
    uint32_t slot = hash_slot(key);
    while (true) {
      const OrderId k = table_[slot].key;
      if (k == key) {
        return table_[slot].value;
      }
      if (k == 0) {
        return kInvalidIdx;
      }
      slot = (slot + 1U) & mask_;
    }
  }

  // O(1) amortized erase with backward-shift deletion (tombstone-free).
  bool erase(OrderId key) noexcept {
    if (key == 0) return false;
    uint32_t slot = hash_slot(key);
    while (true) {
      const OrderId k = table_[slot].key;
      if (k == 0) {
        return false;
      }
      if (k == key) {
        break;
      }
      slot = (slot + 1U) & mask_;
    }

    --size_;
    uint32_t hole = slot;
    uint32_t curr = (hole + 1U) & mask_;
    while (table_[curr].key != 0) {
      const uint32_t natural = hash_slot(table_[curr].key);
      // Check whether `natural` lies cyclically outside (hole, curr] -> i.e. curr can move back to hole.
      const uint32_t dist_curr = (curr - natural) & mask_;
      const uint32_t dist_hole = (hole - natural) & mask_;
      if (dist_hole < dist_curr) {
        table_[hole] = table_[curr];
        hole = curr;
      }
      curr = (curr + 1U) & mask_;
    }
    table_[hole].key = 0;
    table_[hole].value = kInvalidIdx;
    return true;
  }

  [[nodiscard]] uint32_t size() const noexcept { return size_; }
  [[nodiscard]] uint32_t capacity() const noexcept { return capacity_; }

private:
  [[nodiscard]] uint32_t hash_slot(OrderId x) const noexcept {
    // Fast SplitMix64 finalizer
    x ^= x >> 30U;
    x *= 0xbf58476d1ce4e5b9ULL;
    x ^= x >> 27U;
    return static_cast<uint32_t>(x) & mask_;
  }

  uint32_t capacity_ = 0;
  uint32_t mask_ = 0;
  uint32_t size_ = 0;
  std::unique_ptr<Entry[]> table_;
};

} // namespace swanpit
