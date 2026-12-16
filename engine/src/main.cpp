#include "swanpit/ipc_gateway.hpp"

#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>
#include <thread>

namespace {

std::atomic<bool> g_stop_requested{false};

void handle_signal(int) {
  g_stop_requested.store(true, std::memory_order_release);
}

void print_usage(const char* argv0) {
  std::cout
      << "SwanPit Standalone Perpetual Exchange Daemon (C++20)\n"
      << "Usage: " << argv0 << " [options]\n\n"
      << "Options:\n"
      << "  --eco                 Event-driven low-CPU mode (default, <5% CPU)\n"
      << "  --busy-spin           Busy-spin ultra-low-latency mode\n"
      << "  --profile theatre     65,536 order slots (~4 MB pool, default)\n"
      << "  --profile bench       1,048,576 order slots (~64 MB pool)\n"
      << "  --uds <path>          Unix Domain Socket path (default: /tmp/swanpit/exchange.sock)\n"
      << "  --shm <name>          POSIX SHM broadcast name (default: /swanpit_md_ring)\n"
      << "  --tcp-port <port>     Enable loopback 127.0.0.1 TCP fallback port\n"
      << "  --record <file>       Record append-only .swanreplay journal\n"
      << "  --replay <file>       Run deterministic offline replay of a .swanreplay file\n"
      << "  --ref-price <ticks>   Initial reference price in ticks (default: 1000000 = $10,000.00)\n"
      << "  --help                Show this message\n";
}

} // namespace

int main(int argc, char** argv) {
  using namespace swanpit;

  EngineProfile profile = EngineProfile::Theatre;
  PollMode poll_mode = PollMode::Eco;
  std::string uds_path = "/tmp/swanpit/exchange.sock";
  std::string shm_name = "/swanpit_md_ring";
  std::string record_path;
  std::string replay_path;
  uint16_t tcp_port = 0;
  PriceTick ref_price = 1'000'000;

  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    if (arg == "--eco") {
      poll_mode = PollMode::Eco;
    } else if (arg == "--busy-spin") {
      poll_mode = PollMode::BusySpin;
    } else if (arg == "--profile" && i + 1 < argc) {
      const std::string p = argv[++i];
      if (p == "bench") {
        profile = EngineProfile::Bench;
      } else {
        profile = EngineProfile::Theatre;
      }
    } else if (arg == "--uds" && i + 1 < argc) {
      uds_path = argv[++i];
    } else if (arg == "--shm" && i + 1 < argc) {
      shm_name = argv[++i];
    } else if (arg == "--tcp-port" && i + 1 < argc) {
      tcp_port = static_cast<uint16_t>(std::atoi(argv[++i]));
    } else if (arg == "--record" && i + 1 < argc) {
      record_path = argv[++i];
    } else if (arg == "--replay" && i + 1 < argc) {
      replay_path = argv[++i];
    } else if (arg == "--ref-price" && i + 1 < argc) {
      ref_price = std::atoll(argv[++i]);
    } else if (arg == "--help" || arg == "-h") {
      print_usage(argv[0]);
      return 0;
    } else {
      std::cerr << "Unknown argument: " << arg << "\n";
      print_usage(argv[0]);
      return 1;
    }
  }

  ExchangeConfig cfg = ExchangeConfig::for_profile(profile, poll_mode);
  cfg.initial_ref_price = ref_price;
  cfg.uds_path = uds_path.c_str();
  cfg.shm_name = shm_name.c_str();
  cfg.tcp_port = tcp_port;

  // Offline Deterministic Replay Mode
  if (!replay_path.empty()) {
    cfg.clock_mode = ClockMode::DeterministicReplay;
    Sequencer seq(cfg);
    const uint64_t t0 = steady_now_ns();
    const uint64_t cmds = seq.replay_file(replay_path);
    const uint64_t elapsed_ns = steady_now_ns() - t0;
    if (cmds == 0) {
      std::cerr << "[swanpit-exchange] Failed to open or replay file: " << replay_path << "\n";
      return 1;
    }
    std::cout << "[swanpit-exchange] Deterministic Replay Complete\n"
              << "  file:              " << replay_path << "\n"
              << "  commands_replayed: " << cmds << "\n"
              << "  total_trades:      " << seq.total_trades() << "\n"
              << "  total_liqs:        " << seq.total_liquidations() << "\n"
              << "  guardrail_trips:   " << seq.total_guardrail_triggers() << "\n"
              << "  final_mark_price:  $" << (static_cast<double>(seq.mark_price()) / kPriceScale) << "\n"
              << "  backstop_loss:     $"
              << (static_cast<double>(seq.risk().total_backstop_loss_quote()) / kQuoteScale) << "\n"
              << "  state_hash_fnv64:  0x" << std::hex << seq.compute_state_hash() << std::dec << "\n"
              << "  elapsed_us:        " << (elapsed_ns / 1000.0) << "\n";
    return 0;
  }

  std::signal(SIGINT, handle_signal);
  std::signal(SIGTERM, handle_signal);
  std::signal(SIGPIPE, SIG_IGN);

  ExchangeDaemon daemon(cfg);
  if (!daemon.start(record_path)) {
    std::cerr << "[swanpit-exchange] Failed to start IPC gateway (uds=" << uds_path
              << ", shm=" << shm_name << ")\n";
    return 1;
  }

  std::cout << "[swanpit-exchange] Running ("
            << (profile == EngineProfile::Bench ? "bench" : "theatre") << ", "
            << (poll_mode == PollMode::BusySpin ? "busy-spin" : "eco") << ")\n"
            << "  UDS: " << uds_path << "\n"
            << "  SHM: " << shm_name << "\n";
  if (tcp_port > 0) {
    std::cout << "  TCP: 127.0.0.1:" << tcp_port << "\n";
  }
  if (!record_path.empty()) {
    std::cout << "  WAL: " << record_path << "\n";
  }

  while (!g_stop_requested.load(std::memory_order_acquire)) {
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }

  std::cout << "\n[swanpit-exchange] Shutting down...\n";
  daemon.stop();
  std::cout << "[swanpit-exchange] Stopped cleanly. trades=" << daemon.sequencer().total_trades()
            << " liqs=" << daemon.sequencer().total_liquidations()
            << " state_hash=0x" << std::hex << daemon.sequencer().compute_state_hash() << std::dec
            << "\n";
  return 0;
}
