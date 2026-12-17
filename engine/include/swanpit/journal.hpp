#pragma once

#include "spsc_ring.hpp"
#include "types.hpp"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <string>
#include <thread>

namespace swanpit {

// ============================================================================
// Append-Only Deterministic Replay Format (.swanreplay)
//   - File Header: 64 bytes (magic "SWANRPL1", version, config hash, rng seed)
//   - Record Stream: [seq_no(8)][sim_ts_ns(8)][record_type(2)][len(4)][payload]
//   - Async Writer Thread drains SPSC ring without blocking hot path.
// ============================================================================

inline constexpr char kReplayMagic[8] = {'S', 'W', 'A', 'N', 'R', 'P', 'L', '1'};
inline constexpr uint32_t kReplayVersion = 1U;

#pragma pack(push, 1)

struct ReplayFileHeader {
  char magic[8];
  uint32_t version;
  uint32_t flags;
  uint64_t config_hash;
  uint64_t rng_seed;
  int64_t price_scale;
  int64_t qty_scale;
  PriceTick initial_ref_price;
  int32_t default_mmr_ppm;
  uint32_t reserved;
};

struct ReplayRecordHeader {
  SeqNo seq_no;
  SimTimeNs sim_ts_ns;
  uint16_t record_type; // MsgType (0x01xx ingress, 0x02xx egress, 0x03xx cognitive)
  uint32_t payload_len;
};

#pragma pack(pop)

static_assert(sizeof(ReplayFileHeader) == 64, "ReplayFileHeader must be exactly 64 bytes");
static_assert(sizeof(ReplayRecordHeader) == 22, "ReplayRecordHeader must be 22 bytes");

struct JournalRecord {
  ReplayRecordHeader hdr{};
  uint8_t payload[kMaxWirePayloadBytes]{};
};

inline uint64_t compute_config_hash(const ExchangeConfig& cfg) noexcept {
  Fnv1a64 h;
  h.update_pod(cfg.initial_ref_price);
  h.update_pod(cfg.max_cascade_depth);
  h.update_pod(cfg.max_liq_slippage_ppm);
  h.update_pod(cfg.min_liq_sweep_ppm);
  h.update_pod(cfg.impact_notional_quote);
  h.update_pod(cfg.mark_ema_alpha_1024);
  h.update_pod(cfg.rng_seed);
  return h.digest();
}

inline ReplayFileHeader make_replay_header(const ExchangeConfig& cfg) noexcept {
  ReplayFileHeader hdr{};
  std::memcpy(hdr.magic, kReplayMagic, sizeof(kReplayMagic));
  hdr.version = kReplayVersion;
  hdr.flags = 0;
  hdr.config_hash = compute_config_hash(cfg);
  hdr.rng_seed = cfg.rng_seed;
  hdr.price_scale = kPriceScale;
  hdr.qty_scale = kQtyScale;
  hdr.initial_ref_price = cfg.initial_ref_price;
  hdr.default_mmr_ppm = 10'000;
  hdr.reserved = 0;
  return hdr;
}

class AsyncJournalWriter {
public:
  explicit AsyncJournalWriter(size_t ring_capacity_pow2 = 32'768) : ring_(ring_capacity_pow2) {}

  ~AsyncJournalWriter() { stop(); }

  AsyncJournalWriter(const AsyncJournalWriter&) = delete;
  AsyncJournalWriter& operator=(const AsyncJournalWriter&) = delete;

  bool start(const std::string& path, const ExchangeConfig& cfg) {
    stop();
    file_ = std::fopen(path.c_str(), "wb");
    if (file_ == nullptr) {
      return false;
    }
    const ReplayFileHeader hdr = make_replay_header(cfg);
    if (std::fwrite(&hdr, sizeof(hdr), 1, file_) != 1) {
      std::fclose(file_);
      file_ = nullptr;
      return false;
    }
    std::fflush(file_);
    written_records_.store(0, std::memory_order_relaxed);
    dropped_records_.store(0, std::memory_order_relaxed);
    write_errors_.store(0, std::memory_order_relaxed);
    running_.store(true, std::memory_order_release);
    writer_thread_ = std::thread(&AsyncJournalWriter::writer_loop, this);
    return true;
  }

  void stop() {
    if (running_.exchange(false, std::memory_order_acq_rel)) {
      if (writer_thread_.joinable()) {
        writer_thread_.join();
      }
    }
    if (file_ != nullptr) {
      std::fflush(file_);
      std::fclose(file_);
      file_ = nullptr;
    }
  }

  // Non-blocking enqueue called by the Sequencer hot path (zero heap alloc, zero syscalls).
  bool enqueue(SeqNo seq_no,
               SimTimeNs sim_ts_ns,
               uint16_t record_type,
               const void* payload,
               uint32_t payload_len) noexcept {
    if (!running_.load(std::memory_order_relaxed) || payload_len > kMaxWirePayloadBytes) {
      return false;
    }
    JournalRecord rec{};
    rec.hdr.seq_no = seq_no;
    rec.hdr.sim_ts_ns = sim_ts_ns;
    rec.hdr.record_type = record_type;
    rec.hdr.payload_len = payload_len;
    if (payload_len > 0 && payload != nullptr) {
      std::memcpy(rec.payload, payload, payload_len);
    }
    if (!ring_.try_push(rec)) {
      dropped_records_.fetch_add(1, std::memory_order_relaxed);
      return false;
    }
    return true;
  }

  [[nodiscard]] bool is_running() const noexcept {
    return running_.load(std::memory_order_relaxed);
  }
  [[nodiscard]] uint64_t written_records() const noexcept {
    return written_records_.load(std::memory_order_relaxed);
  }
  [[nodiscard]] uint64_t dropped_records() const noexcept {
    return dropped_records_.load(std::memory_order_relaxed);
  }
  [[nodiscard]] uint64_t write_errors() const noexcept {
    return write_errors_.load(std::memory_order_relaxed);
  }

private:
  void writer_loop() {
    JournalRecord rec{};
    uint64_t batch_since_flush = 0;
    while (running_.load(std::memory_order_acquire) || !ring_.empty()) {
      if (ring_.try_pop(rec)) {
        write_record(rec);
        ++batch_since_flush;
        if (batch_since_flush >= 256) {
          std::fflush(file_);
          batch_since_flush = 0;
        }
      } else {
        if (batch_since_flush > 0) {
          std::fflush(file_);
          batch_since_flush = 0;
        }
        std::this_thread::sleep_for(std::chrono::microseconds(200));
      }
    }
    if (file_ != nullptr) {
      std::fflush(file_);
    }
  }

  void write_record(const JournalRecord& rec) noexcept {
    if (file_ == nullptr) return;
    const bool hdr_ok = (std::fwrite(&rec.hdr, sizeof(rec.hdr), 1, file_) == 1);
    bool body_ok = true;
    if (hdr_ok && rec.hdr.payload_len > 0) {
      body_ok = (std::fwrite(rec.payload, rec.hdr.payload_len, 1, file_) == 1);
    }
    if (!hdr_ok || !body_ok) {
      write_errors_.fetch_add(1, std::memory_order_relaxed);
      return;
    }
    written_records_.fetch_add(1, std::memory_order_relaxed);
  }

  SpscRing<JournalRecord> ring_;
  std::FILE* file_ = nullptr;
  std::atomic<bool> running_{false};
  std::atomic<uint64_t> written_records_{0};
  std::atomic<uint64_t> dropped_records_{0};
  std::atomic<uint64_t> write_errors_{0};
  std::thread writer_thread_;
};

class ReplayReader {
public:
  ReplayReader() = default;
  ~ReplayReader() { close(); }

  ReplayReader(const ReplayReader&) = delete;
  ReplayReader& operator=(const ReplayReader&) = delete;

  bool open(const std::string& path) {
    close();
    file_ = std::fopen(path.c_str(), "rb");
    if (file_ == nullptr) return false;
    if (std::fread(&header_, sizeof(header_), 1, file_) != 1) {
      close();
      return false;
    }
    if (std::memcmp(header_.magic, kReplayMagic, sizeof(kReplayMagic)) != 0 ||
        header_.version != kReplayVersion) {
      close();
      return false;
    }
    return true;
  }

  void close() {
    if (file_ != nullptr) {
      std::fclose(file_);
      file_ = nullptr;
    }
  }

  [[nodiscard]] const ReplayFileHeader& header() const noexcept { return header_; }

  bool next_record(ReplayRecordHeader& out_hdr, void* payload_buf, size_t buf_cap) noexcept {
    if (file_ == nullptr) return false;
    if (std::fread(&out_hdr, sizeof(out_hdr), 1, file_) != 1) {
      return false;
    }
    if (out_hdr.payload_len > buf_cap) {
      return false;
    }
    if (out_hdr.payload_len > 0) {
      if (std::fread(payload_buf, out_hdr.payload_len, 1, file_) != 1) {
        return false;
      }
    }
    return true;
  }

private:
  std::FILE* file_ = nullptr;
  ReplayFileHeader header_{};
};

} // namespace swanpit
