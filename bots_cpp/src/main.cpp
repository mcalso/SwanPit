#include "swanpit/ipc_gateway.hpp"
#include "swanpit_bots/flow_bots.hpp"
#include "swanpit_bots/market_maker.hpp"

#include <atomic>
#include <chrono>
#include <csignal>
#include <cstring>
#include <iostream>
#include <random>
#include <string>
#include <thread>

namespace {

std::atomic<bool> g_stop{false};

void on_signal(int) {
  g_stop.store(true, std::memory_order_release);
}

void print_usage(const char* argv0) {
  std::cout << "SwanPit C++20 Algorithmic Clients (Process 2: Market Makers + Background Flow)\n"
            << "Usage: " << argv0 << " [options]\n\n"
            << "Options:\n"
            << "  --uds <path>      Exchange Unix Domain Socket (default: /tmp/swanpit/exchange.sock)\n"
            << "  --shm <name>      Exchange POSIX SHM ring (default: /swanpit_md_ring)\n"
            << "  --eco             Low-CPU adaptive polling (default)\n"
            << "  --busy-spin       Busy-spin SHM polling\n"
            << "  --seed <n>        Deterministic RNG seed for background flows\n"
            << "  --help            Show this message\n";
}

} // namespace

int main(int argc, char** argv) {
  using namespace swanpit;
  using namespace swanpit::bots;

  std::string uds_path = "/tmp/swanpit/exchange.sock";
  std::string shm_name = "/swanpit_md_ring";
  bool busy_spin = false;
  bool has_explicit_seed = false;
  uint64_t seed = 0x5357414E424F5453ULL;

  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    if (arg == "--uds" && i + 1 < argc) {
      uds_path = argv[++i];
    } else if (arg == "--shm" && i + 1 < argc) {
      shm_name = argv[++i];
    } else if (arg == "--eco") {
      busy_spin = false;
    } else if (arg == "--busy-spin") {
      busy_spin = true;
    } else if (arg == "--seed" && i + 1 < argc) {
      seed = static_cast<uint64_t>(std::strtoull(argv[++i], nullptr, 10));
      has_explicit_seed = true;
    } else if (arg == "--help" || arg == "-h") {
      print_usage(argv[0]);
      return 0;
    } else {
      std::cerr << "[swanpit-bots] Unknown or incomplete argument: " << arg << "\n";
      print_usage(argv[0]);
      return 2;
    }
  }
  if (!has_explicit_seed) {
    std::random_device rd;
    const uint64_t t_ns = static_cast<uint64_t>(
        std::chrono::high_resolution_clock::now().time_since_epoch().count());
    seed = (static_cast<uint64_t>(rd()) << 32U) ^ static_cast<uint64_t>(rd()) ^ t_ns;
  }

  std::signal(SIGINT, on_signal);
  std::signal(SIGTERM, on_signal);
  std::signal(SIGPIPE, SIG_IGN);

  IpcClient client;
  for (int attempt = 0; attempt < 50 && !g_stop.load(); ++attempt) {
    if (client.connect_uds(uds_path, shm_name, /*shm_start_from_latest=*/true)) break;
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
  }
  if (!client.is_connected()) {
    std::cerr << "[swanpit-bots] Failed to connect to exchange UDS: " << uds_path << "\n";
    return 1;
  }

  // Register standard bot accounts with realistic mid-cap perpetual bankrolls
  auto register_acct = [&](AccountId id, QuoteAmount usd, uint32_t lev, uint8_t role) {
    RegisterAccountReq req{};
    req.account_id = id;
    req.max_leverage = lev;
    req.initial_balance = usd * kQuoteScale;
    req.mmr_ppm = 10'000;      // 1.0% MMR
    req.maker_fee_ppm = -50;   // -0.5 bps maker rebate
    req.taker_fee_ppm = 400;   // +4.0 bps taker fee
    req.role_flags = role;
    client.send_pod(MsgType::RegisterAccountReq, req);
  };

  auto register_all_bot_accounts = [&]() {
    register_acct(10, 30'000'000, 5, static_cast<uint8_t>(AccountRoleFlags::MarketMaker));
    register_acct(11, 20'000'000, 5, static_cast<uint8_t>(AccountRoleFlags::MarketMaker));
    // Aggregate retail crowd pool (large bankroll + auto-respawn safety net so market heartbeat never stalls!)
    register_acct(20, 100'000'000, 5, static_cast<uint8_t>(AccountRoleFlags::BotFlow));
    // Cross-venue Scheme B arbitrageur carries deeper bankroll for multi-day crisis sweeps
    register_acct(21, 50'000'000, 5, static_cast<uint8_t>(AccountRoleFlags::BotFlow));
    register_acct(22, 30'000'000, 5, static_cast<uint8_t>(AccountRoleFlags::BotFlow));
  };
  register_all_bot_accounts();

  // Suppress noisy UDS echo if SHM broadcast is attached
  if (client.has_shm()) {
    SubscribeReq sub{};
    sub.stream_mask = 0; // Read exclusively from zero-copy SHM ring!
    client.send_pod(MsgType::SubscribeReq, sub);
  }

  MMConfig mm1_cfg{};
  mm1_cfg.account_id = 10;
  mm1_cfg.base_spread_bps_x100 = 190;         // 1.9 bps tight institutional spread (eliminates bid-ask bounce gaps!)
  mm1_cfg.inventory_skew_gamma_ppm = 250'000; // gamma = 0.25 non-crossing A-S inventory skew
  mm1_cfg.level_step_bps_x100 = 130;          // 1.3 bps crisp ladder step -> smooth continuous price discovery
  mm1_cfg.num_levels = 8;
  mm1_cfg.base_level_qty = 10'000;            // 10 lots (~$100k) agile touch, growing to ~$1.65M/side deeper
  mm1_cfg.max_inventory_qty = 400'000;        // 400 lots (~$4M) soft inventory cap (scales symmetrically with price!)
  mm1_cfg.imr_ppm = 200'000;                  // 5x leverage (20% IMR)
  mm1_cfg.toxicity_threshold_ppm = 780'000;   // Only auto-widen on genuine directional toxicity, not normal ripples
  mm1_cfg.enable_emergency_rebalance = true;  // gentle healthy-book trim only if |pos| > 2x soft_cap

  MMConfig mm2_cfg{};
  mm2_cfg.account_id = 11;
  mm2_cfg.base_spread_bps_x100 = 320;         // 3.2 bps secondary deeper passive liquidity cushion
  mm2_cfg.inventory_skew_gamma_ppm = 220'000; // gamma = 0.22
  mm2_cfg.level_step_bps_x100 = 200;
  mm2_cfg.num_levels = 6;
  mm2_cfg.base_level_qty = 14'000;            // ~155 lots (~$1.55M) deeper passive cushion -> ~$3.2M/side total
  mm2_cfg.max_inventory_qty = 350'000;        // 350 lots soft inventory cap (scales symmetrically with price!)
  mm2_cfg.imr_ppm = 200'000;                  // 5x leverage (20% IMR)
  mm2_cfg.toxicity_threshold_ppm = 800'000;
  mm2_cfg.allow_auto_bid_pull = false;        // Widens defensively during shocks rather than leaving 0-bid vacuum
  mm2_cfg.enable_emergency_rebalance = false; // Pure passive cushion (never ping-pongs taker fees with MM1)

  MarketMakerBot mm1(mm1_cfg);
  MarketMakerBot mm2(mm2_cfg);

  HawkesConfig hk_cfg{};
  hk_cfg.account_id = 20;
  hk_cfg.base_rate_hz = 16.0;            // High-frequency continuous retail flow (~15-22 fills/sec -> zero barcode!)
  hk_cfg.excitation_alpha = 2.0;         // Sub-critical branching (2.0 / 4.8 < 0.45) -> authentic bursts, no blowup
  hk_cfg.decay_beta = 4.8;
  hk_cfg.min_order_qty = 600;            // 0.6 lots ($6k) calm micro-print
  hk_cfg.max_order_qty = 11'000;         // 11.0 lots normal sweep (up to ~40 lots on rough-vol / stop-hunt bursts)
  hk_cfg.max_orders_per_step = 3;
  hk_cfg.soft_notional_usd = 8'000'000.0;
  hk_cfg.hard_notional_usd = 16'000'000.0;
  hk_cfg.rng_seed = seed;
  HawkesFlowBot hawkes(hk_cfg);

  MeanReversionConfig mr_cfg{};
  mr_cfg.deviation_trigger_bps = 55.0;   // Allow organic +-0.55%+ calm swings instead of pinning price flat!
  mr_cfg.max_toxicity_ofi = 0.65;        // Steps aside immediately during genuine black-swan crashes
  mr_cfg.order_qty = 8'000;              // 8 lots gentle calm-regime fade
  mr_cfg.cooldown_ns = 600'000'000ULL;   // 600ms cooldown so natural trends can breathe
  MeanReversionBot mean_rev(mr_cfg);

  MomentumConfig mom_cfg{};
  mom_cfg.breakout_bps = 65.0;           // Only chases genuine breakouts/shocks, not calm ripples
  mom_cfg.order_qty = 16'000;            // 16 lots breakout chaser
  MomentumChaserBot momentum(mom_cfg);

  auto send_bc = [&](const BatchCancelReq& r) { client.send_pod(MsgType::BatchCancelReq, r); };
  auto send_ord = [&](const NewOrderReq& r) { client.send_pod(MsgType::NewOrderReq, r); };

  std::cout << "[swanpit-bots] Connected to " << uds_path
            << " (shm=" << (client.has_shm() ? shm_name : "disabled") << ")\n";

  EgressEvent ev{};
  uint64_t snapshots_seen = 0;
  SimTimeNs last_sim_ts_ns = 0;
  SimTimeNs last_flow_respawn_ns[3] = {0, 0, 0}; // cooldown for acct 20, 21, 22 auto-respawn
  SimTimeNs mm2_elim_since_ns = 0;               // 5s delayed respawn for off-leaderboard passive cushion MM-2 (acct 11)
  SimTimeNs last_mm2_respawn_ns = 0;
  uint64_t retail_respawns = 0;
  uint64_t mm2_respawns = 0;
  bool engine_paused = false;
  bool barrier_active = false;
  uint64_t last_liveness_wall_ns = steady_now_ns();

  auto handle_clock_reset = [&]() {
    mm1.on_clock_reset();
    mm2.on_clock_reset();
    hawkes.on_clock_reset();
    mean_rev.on_clock_reset();
    momentum.on_clock_reset();
    register_all_bot_accounts();
    last_sim_ts_ns = 0;
    last_flow_respawn_ns[0] = 0;
    last_flow_respawn_ns[1] = 0;
    last_flow_respawn_ns[2] = 0;
    mm2_elim_since_ns = 0;
    last_mm2_respawn_ns = 0;
  };

  while (!g_stop.load(std::memory_order_acquire) && client.is_connected()) {
    bool did_work = false;
    while (client.poll_event(ev)) {
      did_work = true;
      switch (ev.msg_type) {
        case MsgType::BookL2Snapshot:
          if (ev.payload_len == sizeof(BookL2Snapshot)) {
            BookL2Snapshot snap{};
            std::memcpy(&snap, ev.payload, sizeof(snap));
            if (last_sim_ts_ns > 0 && snap.sim_ts_ns < last_sim_ts_ns) {
              handle_clock_reset();
            }
            last_sim_ts_ns = snap.sim_ts_ns;
            ++snapshots_seen;
            // Freeze quoting & flow while paused OR inside ElasticBarrier (prevents BatchCancel book wipe!)
            if (!engine_paused && !barrier_active) {
              // Check delayed 5s respawn for off-leaderboard passive cushion MM-2 (acct 11)
              if (mm2_elim_since_ns > 0 &&
                  snap.sim_ts_ns >= mm2_elim_since_ns + 5'000'000'000ULL &&
                  (last_mm2_respawn_ns == 0 || snap.sim_ts_ns >= last_mm2_respawn_ns + 5'000'000'000ULL)) {
                last_mm2_respawn_ns = snap.sim_ts_ns;
                mm2_elim_since_ns = 0;
                register_acct(11, 20'000'000, 5, static_cast<uint8_t>(AccountRoleFlags::MarketMaker));
                ++mm2_respawns;
                std::cout << "[swanpit-bots] Respawned passive cushion MM-2 acct=11"
                          << " (total_mm2_respawns=" << mm2_respawns << ")\n";
              }
              mm1.on_book_snapshot(snap, send_bc, send_ord);
              mm2.on_book_snapshot(snap, send_bc, send_ord);
              mean_rev.step_passive_walls(snap.sim_ts_ns, snap, send_bc, send_ord);
              hawkes.step(snap.sim_ts_ns, snap, send_ord);
              mean_rev.step(snap.sim_ts_ns, snap, send_ord);
              momentum.step(snap.sim_ts_ns, snap, send_ord);
            }
          }
          break;
        case MsgType::ClockStateEvent:
          if (ev.payload_len == sizeof(ClockStateEvent)) {
            ClockStateEvent cs{};
            std::memcpy(&cs, ev.payload, sizeof(cs));
            engine_paused = (cs.is_paused != 0);
            barrier_active = (cs.barrier_active != 0);
            // seq_no == 0 is emitted exclusively by ClockCommand::Reset (even on back-to-back resets at t=0)
            if (cs.seq_no == 0 || (cs.sim_ts_ns == 0 && last_sim_ts_ns > 0)) {
              handle_clock_reset();
            }
          }
          break;
        case MsgType::TradeEvent:
          if (ev.payload_len == sizeof(TradeEvent)) {
            TradeEvent te{};
            std::memcpy(&te, ev.payload, sizeof(te));
            mm1.on_trade(te);
            mm2.on_trade(te);
            hawkes.on_trade(te);
            mean_rev.on_trade(te);
            momentum.on_trade(te);
            // Only excite Hawkes on truly EXTERNAL aggressor trades (avoid double-counting own fills!)
            if (te.taker_acct != hk_cfg.account_id) {
              hawkes.on_external_trade(te.sim_ts_ns);
            }
          }
          break;
        case MsgType::AccountStateEvent:
          if (ev.payload_len == sizeof(AccountStateEvent)) {
            AccountStateEvent ae{};
            std::memcpy(&ae, ev.payload, sizeof(ae));
            mm1.on_account_state(ae);
            mm2.on_account_state(ae);
            hawkes.on_account_state(ae);
            mean_rev.on_account_state(ae);
            momentum.on_account_state(ae);

            // Track elimination timestamp for passive cushion MM-2 (acct 11) so a fresh institutional LP
            // enters after a 5s cooldown (ranked MM-Chief acct 10 NEVER auto-respawns!).
            if (ae.account_id == 11) {
              if (ae.is_eliminated != 0) {
                const SimTimeNs now_sim = ae.sim_ts_ns > 0 ? ae.sim_ts_ns : last_sim_ts_ns;
                if (mm2_elim_since_ns == 0 || now_sim < mm2_elim_since_ns) {
                  mm2_elim_since_ns = now_sim > 0 ? now_sim : 1ULL;
                }
              } else {
                mm2_elim_since_ns = 0;
              }
            }

            // Auto-respawn background BotFlow pools (acct 20/21/22) if an extreme 10x rally/crash
            // ever liquidates them ("new retail cohort enters") — NEVER respawns ranked MM/AI desks!
            if (ae.is_eliminated != 0 && (ae.account_id == 20 || ae.account_id == 21 || ae.account_id == 22)) {
              const size_t idx = static_cast<size_t>(ae.account_id - 20);
              const SimTimeNs now_sim = ae.sim_ts_ns > 0 ? ae.sim_ts_ns : last_sim_ts_ns;
              if (last_flow_respawn_ns[idx] == 0 ||
                  now_sim < last_flow_respawn_ns[idx] ||
                  now_sim >= last_flow_respawn_ns[idx] + 1'000'000'000ULL) {
                last_flow_respawn_ns[idx] = now_sim > 0 ? now_sim : 1ULL;
                const QuoteAmount bankroll =
                    (ae.account_id == 20) ? 100'000'000 : (ae.account_id == 21 ? 50'000'000 : 30'000'000);
                register_acct(ae.account_id, bankroll, 5, static_cast<uint8_t>(AccountRoleFlags::BotFlow));
                ++retail_respawns;
                std::cout << "[swanpit-bots] Respawned background flow pool acct=" << ae.account_id
                          << " (total_respawns=" << retail_respawns << ")\n";
              }
            }
          }
          break;
        case MsgType::MMParamsBroadcast:
          if (ev.payload_len == sizeof(MMParamsBroadcast)) {
            MMParamsBroadcast mb{};
            std::memcpy(&mb, ev.payload, sizeof(mb));
            mm1.on_params_update(mb.params);
            mm2.on_params_update(mb.params);
          }
          break;
        case MsgType::CrowdSentimentBroadcast:
          if (ev.payload_len == sizeof(CrowdSentimentBroadcast)) {
            CrowdSentimentBroadcast sb{};
            std::memcpy(&sb, ev.payload, sizeof(sb));
            hawkes.on_sentiment_update(sb.sentiment);
          }
          break;
        case MsgType::ExternalIndexBroadcast:
          if (ev.payload_len == sizeof(ExternalIndexBroadcast)) {
            ExternalIndexBroadcast eb{};
            std::memcpy(&eb, ev.payload, sizeof(eb));
            mm1.on_external_index(eb.index);
            mm2.on_external_index(eb.index);
            hawkes.on_external_index(eb.index);
            mean_rev.on_external_index(eb.index);
            momentum.on_external_index(eb.index);
          }
          break;
        default:
          break;
      }
    }

    const uint64_t now_wall = steady_now_ns();
    if (now_wall - last_liveness_wall_ns >= 250'000'000ULL) {
      last_liveness_wall_ns = now_wall;
      if (!client.check_socket_alive()) {
        break;
      }
    }

    if (!did_work && !busy_spin) {
      std::this_thread::sleep_for(std::chrono::microseconds(250));
    }
  }

  std::cout << "\n[swanpit-bots] Shutting down. snapshots=" << snapshots_seen
            << " mm1_sla_uptime=" << (mm1.sla().uptime_ppm() / 10'000.0) << "%"
            << " mm1_pulls=" << mm1.toxicity_pull_count() << "\n";
  return 0;
}
