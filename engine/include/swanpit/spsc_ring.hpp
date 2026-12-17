#pragma once

#include "types.hpp"

#include <atomic>
#include <cerrno>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <memory>
#include <new>
#include <string>

#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace swanpit {

// ============================================================================
// In-Process Lock-Free Single-Producer Single-Consumer Ring Buffer
// Zero heap allocation after construction; cache-line separated head & tail.
// ============================================================================

template <typename T>
class SpscRing {
public:
  explicit SpscRing(size_t capacity_pow2 = 65536) {
    init(capacity_pow2);
  }

  void init(size_t capacity_pow2) {
    assert(capacity_pow2 >= 2 && (capacity_pow2 & (capacity_pow2 - 1)) == 0);
    capacity_ = capacity_pow2;
    mask_ = capacity_pow2 - 1;
    storage_ = std::make_unique<T[]>(capacity_pow2);
    head_.store(0, std::memory_order_relaxed);
    tail_.store(0, std::memory_order_relaxed);
  }

  [[nodiscard]] bool try_push(const T& item) noexcept {
    const size_t tail = tail_.load(std::memory_order_relaxed);
    const size_t next_tail = tail + 1;
    if (next_tail - head_.load(std::memory_order_acquire) > capacity_) {
      return false;
    }
    storage_[tail & mask_] = item;
    tail_.store(next_tail, std::memory_order_release);
    return true;
  }

  [[nodiscard]] bool try_pop(T& out) noexcept {
    const size_t head = head_.load(std::memory_order_relaxed);
    if (head == tail_.load(std::memory_order_acquire)) {
      return false;
    }
    out = storage_[head & mask_];
    head_.store(head + 1, std::memory_order_release);
    return true;
  }

  [[nodiscard]] bool empty() const noexcept {
    return head_.load(std::memory_order_acquire) == tail_.load(std::memory_order_acquire);
  }

  [[nodiscard]] size_t size_approx() const noexcept {
    const size_t t = tail_.load(std::memory_order_acquire);
    const size_t h = head_.load(std::memory_order_acquire);
    return t >= h ? (t - h) : 0;
  }

  [[nodiscard]] size_t capacity() const noexcept { return capacity_; }

private:
  size_t capacity_ = 0;
  size_t mask_ = 0;
  std::unique_ptr<T[]> storage_;
  alignas(64) std::atomic<size_t> head_{0};
  alignas(64) std::atomic<size_t> tail_{0};
};

// ============================================================================
// Cross-Process POSIX Shared Memory Lock-Free Broadcast Ring (1 Writer -> N Readers)
// Uses per-slot seqlock counter so readers never block the exchange hot path
// and slow/crashed readers cannot stall the writer.
// ============================================================================

inline constexpr uint32_t kShmRingMagic = 0x53574D44U; // "SWMD"
inline constexpr uint32_t kShmRingVersion = 1U;
inline constexpr size_t kShmSlotCount = 4096; // Power of 2 (~3 MB total SHM)
inline constexpr size_t kShmPayloadWords = (kMaxWirePayloadBytes + 7U) / 8U;

struct alignas(64) ShmSlot {
  std::atomic<uint64_t> seq; // odd = writing, even = committed (seq == 2 * msg_seq)
  std::atomic<uint16_t> msg_type;
  uint16_t reserved;
  std::atomic<uint32_t> payload_len;
  std::atomic<uint64_t> payload_words[kShmPayloadWords];
};

static_assert(sizeof(std::atomic<uint64_t>) == 8 && std::atomic<uint64_t>::is_always_lock_free,
              "ShmSlot requires 8-byte lock-free atomic<uint64_t>");
static_assert(sizeof(std::atomic<uint32_t>) == 4 && sizeof(std::atomic<uint16_t>) == 2,
              "ShmSlot atomic header fields must preserve exact wire layout");

struct alignas(64) ShmBroadcastLayout {
  std::atomic<uint32_t> magic; // Published LAST with memory_order_release!
  uint32_t version;
  uint32_t slot_count;
  uint32_t slot_stride;
  uint64_t created_ts_ns;
  uint8_t pad0[40];

  alignas(64) std::atomic<uint64_t> write_seq; // monotonic 1-based sequence of latest committed msg
  uint8_t pad1[56];

  ShmSlot slots[kShmSlotCount];
};

class ShmBroadcastWriter {
public:
  ShmBroadcastWriter() = default;
  ~ShmBroadcastWriter() { close(); }

  ShmBroadcastWriter(const ShmBroadcastWriter&) = delete;
  ShmBroadcastWriter& operator=(const ShmBroadcastWriter&) = delete;

  static std::string fallback_shm_file_path(const char* shm_name) {
    std::string sanitized = (shm_name != nullptr) ? shm_name : "swanpit_md_ring";
    for (char& ch : sanitized) {
      if (ch == '/') ch = '_';
    }
    return "/tmp/swanpit_shm" + sanitized + ".mmap";
  }

  bool open(const char* shm_name) {
    close();
    shm_name_ = shm_name != nullptr ? shm_name : "/swanpit_md_ring";
    use_file_fallback_ = false;
    // Try POSIX shm_open first (0600 owner-only); if restricted by container/sandbox policy,
    // fall back to file-backed MAP_SHARED mmap in /tmp (identical zero-copy semantics).
    ::shm_unlink(shm_name_.c_str());
    fd_ = ::shm_open(shm_name_.c_str(), O_CREAT | O_RDWR, 0600);
    if (fd_ < 0 && (errno == EPERM || errno == EACCES)) {
      use_file_fallback_ = true;
      fallback_path_ = fallback_shm_file_path(shm_name_.c_str());
      ::unlink(fallback_path_.c_str());
      fd_ = ::open(fallback_path_.c_str(), O_CREAT | O_RDWR | O_TRUNC, 0600);
    }
    if (fd_ < 0) {
      return false;
    }
    const size_t total_size = sizeof(ShmBroadcastLayout);
    if (::ftruncate(fd_, static_cast<off_t>(total_size)) != 0) {
      ::close(fd_);
      fd_ = -1;
      if (use_file_fallback_) {
        ::unlink(fallback_path_.c_str());
      } else {
        ::shm_unlink(shm_name_.c_str());
      }
      return false;
    }
    void* ptr = ::mmap(nullptr, total_size, PROT_READ | PROT_WRITE, MAP_SHARED, fd_, 0);
    if (ptr == MAP_FAILED) {
      ::close(fd_);
      fd_ = -1;
      if (use_file_fallback_) {
        ::unlink(fallback_path_.c_str());
      } else {
        ::shm_unlink(shm_name_.c_str());
      }
      return false;
    }
    // Zero raw storage BEFORE placement-new constructs std::atomic subobjects (zero UB!)
    std::memset(ptr, 0, total_size);
    layout_ = new (ptr) ShmBroadcastLayout{};
    layout_->magic.store(0U, std::memory_order_relaxed);
    layout_->version = kShmRingVersion;
    layout_->slot_count = static_cast<uint32_t>(kShmSlotCount);
    layout_->slot_stride = static_cast<uint32_t>(sizeof(ShmSlot));
    layout_->created_ts_ns = steady_now_ns();
    layout_->write_seq.store(0, std::memory_order_relaxed);
    for (size_t i = 0; i < kShmSlotCount; ++i) {
      layout_->slots[i].seq.store(0, std::memory_order_relaxed);
      layout_->slots[i].msg_type.store(0, std::memory_order_relaxed);
      layout_->slots[i].payload_len.store(0, std::memory_order_relaxed);
    }
    // Publish magic LAST with release ordering so readers never observe half-initialized metadata!
    layout_->magic.store(kShmRingMagic, std::memory_order_release);
    local_seq_ = 0;
    return true;
  }

  void close() {
    if (layout_ != nullptr) {
      ::munmap(layout_, sizeof(ShmBroadcastLayout));
      layout_ = nullptr;
    }
    if (fd_ >= 0) {
      ::close(fd_);
      fd_ = -1;
    }
    if (!shm_name_.empty()) {
      if (use_file_fallback_) {
        ::unlink(fallback_path_.c_str());
      } else {
        ::shm_unlink(shm_name_.c_str());
      }
      shm_name_.clear();
      fallback_path_.clear();
      use_file_fallback_ = false;
    }
  }

  [[nodiscard]] bool is_open() const noexcept { return layout_ != nullptr; }

  void publish(MsgType type, const void* payload, uint32_t payload_len) noexcept {
    if (layout_ == nullptr || payload_len > kMaxWirePayloadBytes) {
      return;
    }
    const uint64_t next_seq = ++local_seq_;
    ShmSlot& slot = layout_->slots[next_seq & (kShmSlotCount - 1)];
    // Mark slot as actively being written (odd sequence) before touching payload words
    slot.seq.store(next_seq * 2ULL - 1ULL, std::memory_order_relaxed);
    std::atomic_thread_fence(std::memory_order_release);

    slot.msg_type.store(static_cast<uint16_t>(type), std::memory_order_relaxed);
    slot.payload_len.store(payload_len, std::memory_order_relaxed);
    if (payload_len > 0 && payload != nullptr) {
      const auto* src = static_cast<const uint8_t*>(payload);
      const size_t full_words = payload_len / 8U;
      for (size_t i = 0; i < full_words; ++i) {
        uint64_t w = 0;
        std::memcpy(&w, src + i * 8U, 8U);
        slot.payload_words[i].store(w, std::memory_order_relaxed);
      }
      const size_t rem = payload_len & 7U;
      if (rem > 0) {
        uint64_t w = 0;
        std::memcpy(&w, src + full_words * 8U, rem);
        slot.payload_words[full_words].store(w, std::memory_order_relaxed);
      }
    }

    // Commit slot (even sequence) and publish global write_seq with release fence
    std::atomic_thread_fence(std::memory_order_release);
    slot.seq.store(next_seq * 2ULL, std::memory_order_release);
    layout_->write_seq.store(next_seq, std::memory_order_release);
  }

  template <typename T>
  void publish_pod(MsgType type, const T& pod) noexcept {
    static_assert(std::is_trivially_copyable_v<T>);
    static_assert(sizeof(T) <= kMaxWirePayloadBytes);
    publish(type, &pod, static_cast<uint32_t>(sizeof(T)));
  }

private:
  std::string shm_name_;
  std::string fallback_path_;
  bool use_file_fallback_ = false;
  int fd_ = -1;
  ShmBroadcastLayout* layout_ = nullptr;
  uint64_t local_seq_ = 0;
};

class ShmBroadcastReader {
public:
  ShmBroadcastReader() = default;
  ~ShmBroadcastReader() { close(); }

  ShmBroadcastReader(const ShmBroadcastReader&) = delete;
  ShmBroadcastReader& operator=(const ShmBroadcastReader&) = delete;

  bool open(const char* shm_name, bool start_from_latest = true) {
    close();
    fd_ = ::shm_open(shm_name, O_RDONLY, 0);
    if (fd_ < 0) {
      const std::string fb = ShmBroadcastWriter::fallback_shm_file_path(shm_name);
      fd_ = ::open(fb.c_str(), O_RDONLY, 0);
    }
    if (fd_ < 0) {
      return false;
    }
    // Verify file size BEFORE mmap to prevent SIGBUS if attaching during writer startup!
    struct stat st {};
    if (::fstat(fd_, &st) != 0 ||
        st.st_size < static_cast<off_t>(sizeof(ShmBroadcastLayout))) {
      ::close(fd_);
      fd_ = -1;
      return false;
    }
    void* ptr = ::mmap(nullptr, sizeof(ShmBroadcastLayout), PROT_READ, MAP_SHARED, fd_, 0);
    if (ptr == MAP_FAILED) {
      ::close(fd_);
      fd_ = -1;
      return false;
    }
    const auto* candidate = static_cast<const ShmBroadcastLayout*>(ptr);
    if (candidate->magic.load(std::memory_order_acquire) != kShmRingMagic ||
        candidate->version != kShmRingVersion ||
        candidate->slot_count != kShmSlotCount ||
        candidate->slot_stride != sizeof(ShmSlot)) {
      ::munmap(ptr, sizeof(ShmBroadcastLayout));
      ::close(fd_);
      fd_ = -1;
      return false;
    }
    layout_ = candidate;
    read_seq_ = start_from_latest ? layout_->write_seq.load(std::memory_order_acquire) : 0ULL;
    return true;
  }

  void close() {
    if (layout_ != nullptr) {
      ::munmap(const_cast<ShmBroadcastLayout*>(layout_), sizeof(ShmBroadcastLayout));
      layout_ = nullptr;
    }
    if (fd_ >= 0) {
      ::close(fd_);
      fd_ = -1;
    }
  }

  [[nodiscard]] bool is_open() const noexcept { return layout_ != nullptr; }

  // Attempts to read the next available message without blocking.
  bool try_read(MsgType& out_type, void* out_buf, uint32_t& out_len, bool* out_lagged = nullptr) noexcept {
    if (out_lagged) *out_lagged = false;
    if (layout_ == nullptr) return false;

    for (int attempts = 0; attempts < 4; ++attempts) {
      const uint64_t latest = layout_->write_seq.load(std::memory_order_acquire);
      if (read_seq_ >= latest) {
        return false;
      }
      if (latest - read_seq_ >= kShmSlotCount) {
        if (out_lagged) *out_lagged = true;
        read_seq_ = latest - (kShmSlotCount / 2);
      }

      const uint64_t next_seq = read_seq_ + 1;
      const ShmSlot& slot = layout_->slots[next_seq & (kShmSlotCount - 1)];

      const uint64_t s1 = slot.seq.load(std::memory_order_acquire);
      if (s1 != next_seq * 2ULL) {
        // Slot is being overwritten or not yet committed; retry
        continue;
      }

      // C++20 race-free atomic seqlock read into local scratch buffer before validating s2 == s1
      const uint16_t type_raw = slot.msg_type.load(std::memory_order_relaxed);
      const uint32_t len = slot.payload_len.load(std::memory_order_relaxed);
      if (len > kMaxWirePayloadBytes) {
        continue;
      }
      uint64_t scratch[kShmPayloadWords];
      const size_t words = (len + 7U) / 8U;
      for (size_t i = 0; i < words; ++i) {
        scratch[i] = slot.payload_words[i].load(std::memory_order_relaxed);
      }
      std::atomic_thread_fence(std::memory_order_acquire);

      const uint64_t s2 = slot.seq.load(std::memory_order_acquire);
      if (s2 != s1) {
        // Torn read due to ring wrap; retry
        continue;
      }

      if (len > 0 && out_buf != nullptr) {
        std::memcpy(out_buf, scratch, len);
      }
      out_type = static_cast<MsgType>(type_raw);
      out_len = len;
      read_seq_ = next_seq;
      return true;
    }
    return false;
  }

  [[nodiscard]] uint64_t last_read_seq() const noexcept { return read_seq_; }

private:
  int fd_ = -1;
  const ShmBroadcastLayout* layout_ = nullptr;
  uint64_t read_seq_ = 0;
};

} // namespace swanpit
