#pragma once

#include "journal.hpp"
#include "sequencer.hpp"
#include "spsc_ring.hpp"
#include "types.hpp"

#include <arpa/inet.h>
#include <cerrno>
#include <csignal>
#include <cstring>
#include <fcntl.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#if defined(__APPLE__) || defined(__FreeBSD__)
#include <sys/event.h>
#define SWANPIT_USE_KQUEUE 1
#else
#include <sys/epoll.h>
#define SWANPIT_USE_KQUEUE 0
#endif

#include <atomic>
#include <chrono>
#include <cstdio>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace swanpit {

// ============================================================================
// Socket Helpers (Non-Blocking UDS + Local Loopback TCP Transport)
// ============================================================================

inline bool set_nonblocking(int fd) noexcept {
  const int flags = ::fcntl(fd, F_GETFL, 0);
  if (flags < 0) return false;
  return ::fcntl(fd, F_SETFL, flags | O_NONBLOCK) == 0;
}

inline void ensure_parent_dir(const std::string& path) {
  const size_t slash = path.find_last_of('/');
  if (slash == std::string::npos || slash == 0) return;
  const std::string dir = path.substr(0, slash);
  ::mkdir(dir.c_str(), 0755);
}

inline void configure_socket_nosigpipe(int fd) noexcept {
#if defined(__APPLE__) && defined(SO_NOSIGPIPE)
  int one = 1;
  ::setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
#else
  (void)fd;
#endif
}

inline ssize_t send_nonblocking(int fd, const void* data, size_t len) noexcept {
#if defined(MSG_NOSIGNAL)
  return ::send(fd, data, len, MSG_NOSIGNAL | MSG_DONTWAIT);
#else
  return ::send(fd, data, len, MSG_DONTWAIT);
#endif
}

// ============================================================================
// Process 1 Gateway I/O + 3-Thread Exchange Runtime
//   Thread 1: Sequencer / Matching Hot Path (Single-Writer, Zero-Alloc)
//   Thread 2: Gateway I/O (kqueue/epoll UDS + TCP + POSIX SHM Broadcaster)
//   Thread 3: Async Journal Writer (.swanreplay WAL)
// ============================================================================

class ExchangeDaemon {
public:
  explicit ExchangeDaemon(const ExchangeConfig& cfg = ExchangeConfig{})
      : cfg_(cfg),
        sequencer_(cfg),
        ingress_ring_(65'536),
        local_ingress_ring_(4'096),
        egress_ring_(65'536),
        journal_(32'768) {
    sequencer_.set_egress_ring(&egress_ring_);
  }

  ~ExchangeDaemon() { stop(); }

  ExchangeDaemon(const ExchangeDaemon&) = delete;
  ExchangeDaemon& operator=(const ExchangeDaemon&) = delete;

  bool start(const std::string& record_path = "") {
    if (running_.load(std::memory_order_acquire)) return false;

    uds_path_ = cfg_.uds_path != nullptr ? cfg_.uds_path : "/tmp/swanpit/exchange.sock";
    shm_name_ = cfg_.shm_name != nullptr ? cfg_.shm_name : "/swanpit_md_ring";

    // Open SHM broadcast ring
    if (!shm_writer_.open(shm_name_.c_str())) {
      return false;
    }

    // Open UDS listening socket
    if (!open_uds_listener()) {
      shm_writer_.close();
      return false;
    }

    // Optional loopback TCP listener (127.0.0.1)
    if (cfg_.tcp_port > 0) {
      if (!open_tcp_listener(cfg_.tcp_port)) {
        close_listeners();
        shm_writer_.close();
        return false;
      }
    }

    // Optional .swanreplay recorder (fail loudly if requested path cannot be opened!)
    if (!record_path.empty()) {
      ensure_parent_dir(record_path);
      if (!journal_.start(record_path, cfg_)) {
        std::fprintf(stderr, "[swanpit-exchange] Failed to open replay journal: %s\n",
                     record_path.c_str());
        close_listeners();
        shm_writer_.close();
        return false;
      }
      sequencer_.set_journal(&journal_);
    }

    running_.store(true, std::memory_order_release);
    seq_thread_ = std::thread(&ExchangeDaemon::sequencer_loop, this);
    io_thread_ = std::thread(&ExchangeDaemon::gateway_io_loop, this);
    return true;
  }

  void stop() {
    if (!running_.exchange(false, std::memory_order_acq_rel)) {
      return;
    }
    if (io_thread_.joinable()) io_thread_.join();
    if (seq_thread_.joinable()) seq_thread_.join();
    sequencer_.set_journal(nullptr);
    journal_.stop();
    close_listeners();
    shm_writer_.close();
  }

  // Thread-safe local command injection (separate ring from gateway_io_loop to preserve SPSC!).
  bool enqueue_local(const IngressCommand& cmd) noexcept {
    std::lock_guard<std::mutex> lk(local_ingress_mu_);
    return local_ingress_ring_.try_push(cmd);
  }

  [[nodiscard]] bool is_running() const noexcept {
    return running_.load(std::memory_order_acquire);
  }
  [[nodiscard]] uint64_t connected_clients() const noexcept {
    return connected_clients_.load(std::memory_order_relaxed);
  }
  [[nodiscard]] const Sequencer& sequencer() const noexcept { return sequencer_; }

private:
  struct ClientConn {
    int fd = -1;
    uint32_t stream_mask = 0xFFFFFFFFU;
    AccountId account_filter = 0;
    std::vector<uint8_t> rx_buf;
    std::vector<uint8_t> tx_buf;
    size_t tx_offset = 0;

    explicit ClientConn(int f) : fd(f) {
      rx_buf.reserve(8192);
      tx_buf.reserve(32768);
    }
  };

  bool open_uds_listener() {
    ensure_parent_dir(uds_path_);
    ::unlink(uds_path_.c_str());

    uds_listen_fd_ = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (uds_listen_fd_ < 0) return false;
    set_nonblocking(uds_listen_fd_);

    struct sockaddr_un addr {};
    addr.sun_family = AF_UNIX;
    if (uds_path_.size() >= sizeof(addr.sun_path)) {
      ::close(uds_listen_fd_);
      uds_listen_fd_ = -1;
      return false;
    }
    std::strncpy(addr.sun_path, uds_path_.c_str(), sizeof(addr.sun_path) - 1);

    if (::bind(uds_listen_fd_, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) != 0 ||
        ::listen(uds_listen_fd_, 64) != 0) {
      ::close(uds_listen_fd_);
      uds_listen_fd_ = -1;
      return false;
    }
    return true;
  }

  bool open_tcp_listener(uint16_t port) {
    tcp_listen_fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
    if (tcp_listen_fd_ < 0) return false;
    int one = 1;
    ::setsockopt(tcp_listen_fd_, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    set_nonblocking(tcp_listen_fd_);

    struct sockaddr_in addr {};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);

    if (::bind(tcp_listen_fd_, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) != 0 ||
        ::listen(tcp_listen_fd_, 64) != 0) {
      ::close(tcp_listen_fd_);
      tcp_listen_fd_ = -1;
      return false;
    }
    return true;
  }

  void close_listeners() {
    if (uds_listen_fd_ >= 0) {
      ::close(uds_listen_fd_);
      uds_listen_fd_ = -1;
      ::unlink(uds_path_.c_str());
    }
    if (tcp_listen_fd_ >= 0) {
      ::close(tcp_listen_fd_);
      tcp_listen_fd_ = -1;
    }
  }

  // Thread 1: Hot-path Single-Writer Sequencer Loop
  void sequencer_loop() {
    uint64_t last_snap_wall = steady_now_ns();
    uint64_t last_tel_wall = last_snap_wall;
    constexpr uint64_t kSnapIntervalNs = 33'000'000ULL;  // ~30 Hz L2 snapshot
    constexpr uint64_t kTelIntervalNs = 250'000'000ULL;  // 4 Hz telemetry summary

    IngressCommand cmd{};
    while (running_.load(std::memory_order_acquire)) {
      uint32_t processed = 0;
      while (processed < 256 && local_ingress_ring_.try_pop(cmd)) {
        sequencer_.advance_realtime_clock(steady_now_ns());
        sequencer_.process_command(cmd, false);
        ++processed;
      }
      while (processed < 1024 && ingress_ring_.try_pop(cmd)) {
        sequencer_.advance_realtime_clock(steady_now_ns());
        sequencer_.process_command(cmd, false);
        ++processed;
      }

      const uint64_t now_wall = steady_now_ns();
      sequencer_.advance_realtime_clock(now_wall);

      if (now_wall - last_snap_wall >= kSnapIntervalNs) {
        sequencer_.emit_l2_snapshot();
        last_snap_wall = now_wall;
      }
      if (now_wall - last_tel_wall >= kTelIntervalNs) {
        sequencer_.emit_telemetry(0, 0);
        sequencer_.emit_all_registered_account_states();
        last_tel_wall = now_wall;
      }

      if (processed == 0 && cfg_.poll_mode == PollMode::Eco) {
        std::this_thread::sleep_for(std::chrono::microseconds(100));
      }
    }
    // Emit final clock sync checkpoint so live shutdown state matches .swanreplay bit-for-bit
    sequencer_.emit_telemetry(0, 0);
  }

  // Thread 2: Event-driven kqueue/epoll I/O + SHM Broadcast Loop
  void gateway_io_loop() {
    std::vector<ClientConn> clients;
    clients.reserve(64);

#if SWANPIT_USE_KQUEUE
    const int kq = ::kqueue();
    if (kq < 0) return;
    auto register_fd = [&](int fd) {
      struct kevent ev {};
      EV_SET(&ev, fd, EVFILT_READ, EV_ADD | EV_ENABLE, 0, 0, nullptr);
      ::kevent(kq, &ev, 1, nullptr, 0, nullptr);
    };
    if (uds_listen_fd_ >= 0) register_fd(uds_listen_fd_);
    if (tcp_listen_fd_ >= 0) register_fd(tcp_listen_fd_);
    struct kevent events[64];
#else
    const int ep = ::epoll_create1(0);
    if (ep < 0) return;
    auto register_fd = [&](int fd) {
      struct epoll_event ev {};
      ev.events = EPOLLIN;
      ev.data.fd = fd;
      ::epoll_ctl(ep, EPOLL_CTL_ADD, fd, &ev);
    };
    if (uds_listen_fd_ >= 0) register_fd(uds_listen_fd_);
    if (tcp_listen_fd_ >= 0) register_fd(tcp_listen_fd_);
    struct epoll_event events[64];
#endif

    auto accept_from = [&](int listen_fd, bool is_tcp) {
      while (true) {
        int cfd = ::accept(listen_fd, nullptr, nullptr);
        if (cfd < 0) break;
        set_nonblocking(cfd);
        configure_socket_nosigpipe(cfd);
        if (is_tcp) {
          int one = 1;
          ::setsockopt(cfd, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));
        }
        register_fd(cfd);
        clients.emplace_back(cfd);
        connected_clients_.store(clients.size(), std::memory_order_relaxed);
      }
    };

    auto remove_client_at = [&](size_t idx) {
      ::close(clients[idx].fd);
      clients.erase(clients.begin() + static_cast<std::ptrdiff_t>(idx));
      connected_clients_.store(clients.size(), std::memory_order_relaxed);
    };

    auto handle_client_read = [&](size_t idx) -> bool {
      constexpr size_t kMaxClientRxBuf = 4U * 1024U * 1024U; // 4 MiB RX cap against OOM DoS
      ClientConn& c = clients[idx];
      bool peer_closed = false;
      uint8_t tmp[4096];
      while (c.rx_buf.size() < kMaxClientRxBuf) {
        const ssize_t n = ::recv(c.fd, tmp, sizeof(tmp), 0);
        if (n > 0) {
          if (c.rx_buf.size() + static_cast<size_t>(n) > kMaxClientRxBuf) {
            return false; // Abusive oversized RX buffer
          }
          c.rx_buf.insert(c.rx_buf.end(), tmp, tmp + n);
        } else if (n == 0) {
          peer_closed = true; // Drain any frames already buffered BEFORE closing!
          break;
        } else {
          if (errno == EINTR) continue;
          if (errno == EAGAIN || errno == EWOULDBLOCK) break;
          return false;
        }
      }

      // Parse complete wire frames
      size_t consumed = 0;
      while (c.rx_buf.size() - consumed >= sizeof(WireHeader)) {
        WireHeader hdr{};
        std::memcpy(&hdr, c.rx_buf.data() + consumed, sizeof(WireHeader));
        if (hdr.magic != kWireMagic || hdr.version != kWireVersion ||
            hdr.payload_len > kMaxWirePayloadBytes) {
          return false; // Protocol violation
        }
        const size_t frame_len = sizeof(WireHeader) + hdr.payload_len;
        if (c.rx_buf.size() - consumed < frame_len) {
          break; // Wait for more bytes
        }
        const uint8_t* payload_ptr = c.rx_buf.data() + consumed + sizeof(WireHeader);
        if (hdr.crc32 != 0 && compute_crc32(payload_ptr, hdr.payload_len) != hdr.crc32) {
          return false; // Checksum mismatch
        }

        const MsgType mt = static_cast<MsgType>(hdr.msg_type);
        if (mt == MsgType::SubscribeReq && hdr.payload_len == sizeof(SubscribeReq)) {
          SubscribeReq sub{};
          std::memcpy(&sub, payload_ptr, sizeof(sub));
          c.stream_mask = sub.stream_mask;
          c.account_filter = sub.account_filter;
        } else {
          IngressCommand cmd{};
          cmd.msg_type = mt;
          cmd.payload_len = hdr.payload_len;
          if (hdr.payload_len > 0) {
            std::memcpy(cmd.payload, payload_ptr, hdr.payload_len);
          }
          // Spin briefly if ingress ring is momentarily full; on persistent backpressure,
          // retain unconsumed frame in rx_buf instead of silently dropping!
          int retries = 0;
          bool pushed = false;
          while (running_.load(std::memory_order_relaxed)) {
            if (ingress_ring_.try_push(cmd)) {
              pushed = true;
              break;
            }
            if (++retries >= 1000) break;
            std::this_thread::yield();
          }
          if (!pushed) {
            break;
          }
        }
        consumed += frame_len;
      }

      if (consumed > 0) {
        c.rx_buf.erase(c.rx_buf.begin(), c.rx_buf.begin() + static_cast<std::ptrdiff_t>(consumed));
      }
      return !peer_closed;
    };

    auto flush_egress_to_shm_and_clients = [&]() {
      EgressEvent ev{};
      uint32_t drained = 0;
      while (drained < 512 && egress_ring_.try_pop(ev)) {
        // 1. Publish to POSIX SHM broadcast ring (< 2us lock-free for C++ clients)
        shm_writer_.publish(ev.msg_type, ev.payload, ev.payload_len);

        // 2. Mirror to connected UDS/TCP clients
        if (!clients.empty()) {
          WireHeader hdr{};
          hdr.magic = kWireMagic;
          hdr.version = kWireVersion;
          hdr.msg_type = static_cast<uint16_t>(ev.msg_type);
          hdr.payload_len = ev.payload_len;
          hdr.crc32 = 0;
          const auto* hdr_bytes = reinterpret_cast<const uint8_t*>(&hdr);

          for (auto& c : clients) {
            if (c.stream_mask == 0) continue;
            // Drop backpressure cap per socket (2 MB) so slow UI clients never stall exchange
            if (c.tx_buf.size() - c.tx_offset > 2 * 1024 * 1024) continue;
            c.tx_buf.insert(c.tx_buf.end(), hdr_bytes, hdr_bytes + sizeof(WireHeader));
            if (ev.payload_len > 0) {
              c.tx_buf.insert(c.tx_buf.end(), ev.payload, ev.payload + ev.payload_len);
            }
          }
        }
        ++drained;
      }

      // Non-blocking flush of client TX buffers
      for (size_t i = 0; i < clients.size();) {
        ClientConn& c = clients[i];
        bool ok = true;
        while (c.tx_offset < c.tx_buf.size()) {
          const ssize_t sent = send_nonblocking(
              c.fd, c.tx_buf.data() + c.tx_offset, c.tx_buf.size() - c.tx_offset);
          if (sent > 0) {
            c.tx_offset += static_cast<size_t>(sent);
          } else if (sent < 0 && errno == EINTR) {
            continue;
          } else if (sent < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            break;
          } else {
            ok = false;
            break;
          }
        }
        if (c.tx_offset == c.tx_buf.size()) {
          c.tx_buf.clear();
          c.tx_offset = 0;
        } else if (c.tx_offset > 65536) {
          c.tx_buf.erase(c.tx_buf.begin(),
                         c.tx_buf.begin() + static_cast<std::ptrdiff_t>(c.tx_offset));
          c.tx_offset = 0;
        }
        if (!ok) {
          remove_client_at(i);
        } else {
          ++i;
        }
      }
    };

    while (running_.load(std::memory_order_acquire)) {
#if SWANPIT_USE_KQUEUE
      struct timespec timeout {};
      timeout.tv_sec = 0;
      timeout.tv_nsec = (cfg_.poll_mode == PollMode::Eco) ? 500'000L : 0L; // 0.5ms eco, 0ns spin
      const int nev = ::kevent(kq, nullptr, 0, events, 64, &timeout);
      if (nev < 0 && errno == EINTR) {
        flush_egress_to_shm_and_clients();
        continue;
      }
      for (int i = 0; i < nev; ++i) {
        const int fd = static_cast<int>(events[i].ident);
        if (fd == uds_listen_fd_) {
          accept_from(uds_listen_fd_, false);
        } else if (fd == tcp_listen_fd_) {
          accept_from(tcp_listen_fd_, true);
        } else {
          for (size_t ci = 0; ci < clients.size(); ++ci) {
            if (clients[ci].fd == fd) {
              // Drain remaining buffered RX bytes BEFORE acting on EV_EOF!
              const bool alive = handle_client_read(ci);
              if (!alive || (events[i].flags & EV_EOF) != 0) {
                remove_client_at(ci);
              }
              break;
            }
          }
        }
      }
#else
      const int timeout_ms = (cfg_.poll_mode == PollMode::Eco) ? 1 : 0;
      const int nev = ::epoll_wait(ep, events, 64, timeout_ms);
      if (nev < 0 && errno == EINTR) {
        flush_egress_to_shm_and_clients();
        continue;
      }
      for (int i = 0; i < nev; ++i) {
        const int fd = events[i].data.fd;
        if (fd == uds_listen_fd_) {
          accept_from(uds_listen_fd_, false);
        } else if (fd == tcp_listen_fd_) {
          accept_from(tcp_listen_fd_, true);
        } else {
          for (size_t ci = 0; ci < clients.size(); ++ci) {
            if (clients[ci].fd == fd) {
              const bool alive = handle_client_read(ci);
              if (!alive || (events[i].events & (EPOLLHUP | EPOLLERR)) != 0) {
                remove_client_at(ci);
              }
              break;
            }
          }
        }
      }
#endif
      flush_egress_to_shm_and_clients();
    }

    for (auto& c : clients) {
      ::close(c.fd);
    }
    clients.clear();
    connected_clients_.store(0, std::memory_order_relaxed);
#if SWANPIT_USE_KQUEUE
    if (kq >= 0) ::close(kq);
#else
    if (ep >= 0) ::close(ep);
#endif
  }

  ExchangeConfig cfg_{};
  Sequencer sequencer_;
  SpscRing<IngressCommand> ingress_ring_;
  std::mutex local_ingress_mu_;
  SpscRing<IngressCommand> local_ingress_ring_;
  SpscRing<EgressEvent> egress_ring_;
  AsyncJournalWriter journal_;
  ShmBroadcastWriter shm_writer_;

  std::string uds_path_;
  std::string shm_name_;
  int uds_listen_fd_ = -1;
  int tcp_listen_fd_ = -1;

  std::atomic<bool> running_{false};
  std::atomic<uint64_t> connected_clients_{0};
  std::thread seq_thread_;
  std::thread io_thread_;
};

// ============================================================================
// Thin Standard IPC Client (UDS / Loopback TCP Order Ingress + SHM/UDS Egress)
// Used by Process 2 (swanpit-bots), Process 3 bridges, and integration tests.
// ============================================================================

class IpcClient {
public:
  IpcClient() = default;
  ~IpcClient() { disconnect(); }

  IpcClient(const IpcClient&) = delete;
  IpcClient& operator=(const IpcClient&) = delete;

  bool connect_uds(const std::string& uds_path,
                   const std::string& shm_name = "",
                   bool shm_start_from_latest = false) {
    disconnect();
    fd_ = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd_ < 0) return false;
    configure_socket_nosigpipe(fd_);

    struct sockaddr_un addr {};
    addr.sun_family = AF_UNIX;
    if (uds_path.size() >= sizeof(addr.sun_path)) {
      disconnect();
      return false;
    }
    std::strncpy(addr.sun_path, uds_path.c_str(), sizeof(addr.sun_path) - 1);

    if (::connect(fd_, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) != 0) {
      disconnect();
      return false;
    }
    set_nonblocking(fd_);
    if (!shm_name.empty()) {
      if (shm_reader_.open(shm_name.c_str(), shm_start_from_latest)) {
        // Unsubscribe from redundant UDS egress mirror (avoids pinning 2 MB server tx_buf)
        SubscribeReq sub{};
        sub.stream_mask = 0;
        sub.account_filter = 0;
        (void)send_pod(MsgType::SubscribeReq, sub);
      }
    }
    return true;
  }

  bool connect_tcp(const std::string& host, uint16_t port) {
    disconnect();
    fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
    if (fd_ < 0) return false;
    configure_socket_nosigpipe(fd_);
    int one = 1;
    ::setsockopt(fd_, IPPROTO_TCP, TCP_NODELAY, &one, sizeof(one));

    struct sockaddr_in addr {};
    addr.sin_family = AF_INET;
    addr.sin_port = htons(port);
    if (::inet_pton(AF_INET, host.c_str(), &addr.sin_addr) != 1) {
      disconnect();
      return false;
    }
    if (::connect(fd_, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) != 0) {
      disconnect();
      return false;
    }
    set_nonblocking(fd_);
    return true;
  }

  void disconnect() {
    shm_reader_.close();
    if (fd_ >= 0) {
      ::close(fd_);
      fd_ = -1;
    }
    rx_buf_.clear();
  }

  [[nodiscard]] bool is_connected() const noexcept { return fd_ >= 0; }
  [[nodiscard]] bool has_shm() const noexcept { return shm_reader_.is_open(); }

  // Non-blocking peer-liveness check (detects exchange shutdown even when reading via SHM).
  bool check_socket_alive() noexcept {
    if (fd_ < 0) return false;
    uint8_t b = 0;
    const ssize_t n = ::recv(fd_, &b, 1, MSG_PEEK | MSG_DONTWAIT);
    if (n == 0) {
      disconnect();
      return false;
    }
    if (n < 0 && errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
      disconnect();
      return false;
    }
    return true;
  }

  template <typename T>
  bool send_pod(MsgType type, const T& pod, bool with_crc = false) noexcept {
    if (fd_ < 0) return false;
    uint8_t frame[sizeof(WireHeader) + sizeof(T)];
    const WireHeader hdr = make_header(type, &pod, with_crc);
    std::memcpy(frame, &hdr, sizeof(WireHeader));
    std::memcpy(frame + sizeof(WireHeader), &pod, sizeof(T));

    size_t sent_total = 0;
    while (sent_total < sizeof(frame)) {
      const ssize_t n = send_nonblocking(fd_, frame + sent_total, sizeof(frame) - sent_total);
      if (n > 0) {
        sent_total += static_cast<size_t>(n);
      } else if (n < 0 && errno == EINTR) {
        continue;
      } else if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
        std::this_thread::yield();
      } else {
        return false;
      }
    }
    return true;
  }

  // Prefer zero-copy POSIX SHM market data if attached; otherwise parse UDS/TCP stream.
  bool poll_event(EgressEvent& out_ev) {
    if (shm_reader_.is_open()) {
      bool lagged = false;
      if (shm_reader_.try_read(out_ev.msg_type, out_ev.payload, out_ev.payload_len, &lagged)) {
        return true;
      }
      return false;
    }
    return poll_socket_event(out_ev);
  }

  bool poll_socket_event(EgressEvent& out_ev) {
    if (fd_ < 0) return false;
    uint8_t tmp[4096];
    while (true) {
      const ssize_t n = ::recv(fd_, tmp, sizeof(tmp), 0);
      if (n > 0) {
        rx_buf_.insert(rx_buf_.end(), tmp, tmp + n);
      } else if (n == 0) {
        disconnect();
        return false;
      } else {
        if (errno == EINTR) continue;
        if (errno == EAGAIN || errno == EWOULDBLOCK) break;
        disconnect();
        return false;
      }
    }
    if (rx_buf_.size() < sizeof(WireHeader)) return false;
    WireHeader hdr{};
    std::memcpy(&hdr, rx_buf_.data(), sizeof(WireHeader));
    if (hdr.magic != kWireMagic || hdr.version != kWireVersion ||
        hdr.payload_len > kMaxWirePayloadBytes) {
      disconnect();
      return false;
    }
    const size_t frame_len = sizeof(WireHeader) + hdr.payload_len;
    if (rx_buf_.size() < frame_len) return false;

    const uint8_t* payload_ptr = rx_buf_.data() + sizeof(WireHeader);
    if (hdr.crc32 != 0 && compute_crc32(payload_ptr, hdr.payload_len) != hdr.crc32) {
      disconnect();
      return false;
    }

    out_ev.msg_type = static_cast<MsgType>(hdr.msg_type);
    out_ev.payload_len = hdr.payload_len;
    if (hdr.payload_len > 0) {
      std::memcpy(out_ev.payload, payload_ptr, hdr.payload_len);
    }
    rx_buf_.erase(rx_buf_.begin(), rx_buf_.begin() + static_cast<std::ptrdiff_t>(frame_len));
    return true;
  }

private:
  int fd_ = -1;
  ShmBroadcastReader shm_reader_;
  std::vector<uint8_t> rx_buf_;
};

} // namespace swanpit
