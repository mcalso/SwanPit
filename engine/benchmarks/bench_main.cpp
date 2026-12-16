#include "swanpit/order_book.hpp"
#include "swanpit/sequencer.hpp"
#include "swanpit/spsc_ring.hpp"
#include "swanpit_bots/flow_bots.hpp"

#include <algorithm>
#include <cstdio>
#include <iomanip>
#include <iostream>
#include <unistd.h>
#include <vector>

namespace {

using namespace swanpit;
using namespace swanpit::bots;

struct LatencySummary {
  double p50_ns = 0;
  double p95_ns = 0;
  double p99_ns = 0;
  double p999_ns = 0;
  double max_ns = 0;
};

LatencySummary summarize_latencies(std::vector<uint64_t>& samples) {
  LatencySummary s{};
  if (samples.empty()) return s;
  std::sort(samples.begin(), samples.end());
  auto pct = [&](double p) -> double {
    const size_t idx = std::min(samples.size() - 1,
                                static_cast<size_t>(p * static_cast<double>(samples.size())));
    return static_cast<double>(samples[idx]);
  };
  s.p50_ns = pct(0.50);
  s.p95_ns = pct(0.95);
  s.p99_ns = pct(0.99);
  s.p999_ns = pct(0.999);
  s.max_ns = static_cast<double>(samples.back());
  return s;
}

void bench_pure_l3_orderbook() {
  constexpr size_t kNumOrders = 1'000'000;
  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Bench, PollMode::BusySpin);
  OrderBook book(cfg);

  // Pre-generate deterministic workload (zero RNG overhead inside timed region)
  struct Op {
    AccountId acct;
    Side side;
    PriceTick price;
    QtyLot qty;
  };
  std::vector<Op> ops(kNumOrders);
  FastRng rng(0x5357414E0001ULL);
  for (size_t i = 0; i < kNumOrders; ++i) {
    const Side s = (rng.next_u64() & 1U) ? Side::Buy : Side::Sell;
    const int64_t offset = static_cast<int64_t>(rng.next_u64() % 121) - 60;
    ops[i] = Op{
        static_cast<AccountId>((rng.next_u64() % 64) + 1),
        s,
        1'000'000 + offset,
        1'000,
    };
  }

  // Warmup
  uint64_t trades = 0;
  uint64_t stp = 0;
  auto on_trade = [&](const OrderNode&, PriceTick, QtyLot) noexcept { ++trades; };
  auto on_stp = [&](const OrderNode&) noexcept { ++stp; };

  for (size_t i = 0; i < 10'000; ++i) {
    book.match_and_rest(i + 1, ops[i].acct, ops[i].side, OrderType::Limit, TimeInForce::GTC,
                        ops[i].price, ops[i].qty, 0, i * 1000, on_trade, on_stp);
  }
  book.reset(cfg.initial_ref_price);
  trades = 0;
  stp = 0;

  // Throughput run (1,000,000 L3 orders)
  const uint64_t t0 = steady_now_ns();
  for (size_t i = 0; i < kNumOrders; ++i) {
    book.match_and_rest(i + 1, ops[i].acct, ops[i].side, OrderType::Limit, TimeInForce::GTC,
                        ops[i].price, ops[i].qty, 0, i * 1000, on_trade, on_stp);
  }
  const uint64_t elapsed_ns = steady_now_ns() - t0;
  const double ops_per_sec =
      static_cast<double>(kNumOrders) / (static_cast<double>(elapsed_ns) / 1e9);

  // Per-order latency distribution (batched 64-op sampling to avoid clock overhead bias)
  book.reset(cfg.initial_ref_price);
  constexpr size_t kBatch = 64;
  constexpr size_t kSamples = 10'000;
  std::vector<uint64_t> latencies;
  latencies.reserve(kSamples);
  for (size_t s = 0; s < kSamples; ++s) {
    const uint64_t b0 = steady_now_ns();
    for (size_t k = 0; k < kBatch; ++k) {
      const size_t idx = (s * kBatch + k) % kNumOrders;
      book.match_and_rest(s * kBatch + k + 1, ops[idx].acct, ops[idx].side, OrderType::Limit,
                          TimeInForce::GTC, ops[idx].price, ops[idx].qty, 0, idx * 1000, on_trade,
                          on_stp);
    }
    const uint64_t b1 = steady_now_ns();
    latencies.push_back((b1 - b0) / kBatch);
  }
  const LatencySummary ls = summarize_latencies(latencies);

  std::cout << "[Bench 1] Pure L3 OrderBook Matching (1,000,000 orders)\n"
            << "  Throughput: " << std::fixed << std::setprecision(2) << (ops_per_sec / 1e6)
            << " M orders/sec (" << trades << " trades, " << stp << " STP)\n"
            << "  Latency:    p50=" << ls.p50_ns << "ns  p95=" << ls.p95_ns
            << "ns  p99=" << ls.p99_ns << "ns  p999=" << ls.p999_ns << "ns\n\n";
}

void bench_full_sequencer_hotpath() {
  constexpr size_t kNumOrders = 500'000;
  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Bench, PollMode::BusySpin);
  Sequencer seq(cfg);

  for (AccountId a = 1; a <= 64; ++a) {
    RegisterAccountReq r{};
    r.account_id = a;
    r.max_leverage = 5;
    r.initial_balance = 100'000'000LL * kQuoteScale;
    r.mmr_ppm = 10'000;
    r.maker_fee_ppm = -50;
    r.taker_fee_ppm = 400;
    seq.process_command(IngressCommand::from_pod(MsgType::RegisterAccountReq, r), false);
  }

  std::vector<IngressCommand> cmds(kNumOrders);
  FastRng rng(0x5357414E0002ULL);
  for (size_t i = 0; i < kNumOrders; ++i) {
    NewOrderReq ord{};
    ord.client_order_id = i + 1;
    ord.account_id = static_cast<AccountId>((rng.next_u64() % 64) + 1);
    ord.side = (rng.next_u64() & 1U) ? Side::Buy : Side::Sell;
    ord.order_type = OrderType::Limit;
    ord.tif = TimeInForce::GTC;
    ord.price = 1'000'000 + static_cast<PriceTick>(rng.next_u64() % 101) - 50;
    ord.qty = 1'000;
    cmds[i] = IngressCommand::from_pod(MsgType::NewOrderReq, ord);
  }

  const uint64_t t0 = steady_now_ns();
  for (size_t i = 0; i < kNumOrders; ++i) {
    seq.process_command(cmds[i], false);
  }
  const uint64_t elapsed_ns = steady_now_ns() - t0;
  const double ops_per_sec =
      static_cast<double>(kNumOrders) / (static_cast<double>(elapsed_ns) / 1e9);

  // Sample per-order latencies
  constexpr size_t kBatch = 32;
  constexpr size_t kSamples = 5'000;
  std::vector<uint64_t> latencies;
  latencies.reserve(kSamples);
  for (size_t s = 0; s < kSamples; ++s) {
    const uint64_t b0 = steady_now_ns();
    for (size_t k = 0; k < kBatch; ++k) {
      seq.process_command(cmds[(s * kBatch + k) % kNumOrders], false);
    }
    const uint64_t b1 = steady_now_ns();
    latencies.push_back((b1 - b0) / kBatch);
  }
  const LatencySummary ls = summarize_latencies(latencies);

  std::cout << "[Bench 2] Full Sequencer Hot Path (Risk + Margin + L3 + STP + MarkPrice + LiqHeap)\n"
            << "  Throughput: " << std::fixed << std::setprecision(2) << (ops_per_sec / 1e6)
            << " M orders/sec (" << seq.total_trades() << " trades)\n"
            << "  Latency:    p50=" << ls.p50_ns << "ns  p95=" << ls.p95_ns
            << "ns  p99=" << ls.p99_ns << "ns  p999=" << ls.p999_ns << "ns\n\n";
}

void bench_guardrail_latency() {
  constexpr size_t kTrials = 1'000;
  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Theatre, PollMode::BusySpin);
  cfg.mark_ema_alpha_1024 = 1024;
  Sequencer seq(cfg);

  std::vector<uint64_t> trigger_latencies;
  trigger_latencies.reserve(kTrials);

  seq.set_event_sink(
      [](void* ctx, const EgressEvent& ev) noexcept {
        if (ev.msg_type == MsgType::GuardrailTriggeredEvent) {
          GuardrailTriggeredEvent ge{};
          std::memcpy(&ge, ev.payload, sizeof(ge));
          static_cast<std::vector<uint64_t>*>(ctx)->push_back(ge.trigger_latency_ns);
        }
      },
      &trigger_latencies);

  for (size_t t = 0; t < kTrials; ++t) {
    seq.reset();
    for (AccountId a = 1; a <= 3; ++a) {
      RegisterAccountReq r{};
      r.account_id = a;
      r.max_leverage = 10;
      r.initial_balance = 10'000'000LL * kQuoteScale;
      r.mmr_ppm = 10'000;
      r.maker_fee_ppm = -50;
      r.taker_fee_ppm = 400;
      seq.process_command(IngressCommand::from_pod(MsgType::RegisterAccountReq, r), false);
    }

    // Seed bid/ask ladder (10 levels + deep exit bid at $9,940 for guardrail exit fill)
    for (int l = 0; l < 10; ++l) {
      NewOrderReq b{};
      b.account_id = 1;
      b.side = Side::Buy;
      b.order_type = OrderType::Limit;
      b.tif = TimeInForce::GTC;
      b.price = 999'500 - l * 500;
      b.qty = 5'000;
      seq.process_command(IngressCommand::from_pod(MsgType::NewOrderReq, b), false);

      NewOrderReq a{};
      a.account_id = 1;
      a.side = Side::Sell;
      a.order_type = OrderType::Limit;
      a.tif = TimeInForce::GTC;
      a.price = 1'000'500 + l * 500;
      a.qty = 5'000;
      seq.process_command(IngressCommand::from_pod(MsgType::NewOrderReq, a), false);
    }
    NewOrderReq deep_bid{};
    deep_bid.account_id = 1;
    deep_bid.side = Side::Buy;
    deep_bid.order_type = OrderType::Limit;
    deep_bid.tif = TimeInForce::GTC;
    deep_bid.price = 994'000;
    deep_bid.qty = 5'000;
    seq.process_command(IngressCommand::from_pod(MsgType::NewOrderReq, deep_bid), false);

    // Acct 2 opens long and arms stop-loss guardrail
    NewOrderReq open{};
    open.account_id = 2;
    open.side = Side::Buy;
    open.order_type = OrderType::Market;
    open.tif = TimeInForce::IOC;
    open.qty = 2'000;
    seq.process_command(IngressCommand::from_pod(MsgType::NewOrderReq, open), false);

    SetGuardrailReq gr{};
    gr.account_id = 2;
    gr.enabled = 1;
    gr.cancel_open_on_trip = 1;
    gr.stop_loss_tick = 996'000;
    gr.exit_ratio_ppm = kRateScale;
    seq.process_command(IngressCommand::from_pod(MsgType::SetGuardrailReq, gr), false);

    // Whale dump sweeps all 10 top bid levels & sets ask at $9,950 -> triggers stop_loss ($9,960)!
    NewOrderReq dump{};
    dump.account_id = 3;
    dump.side = Side::Sell;
    dump.order_type = OrderType::Limit;
    dump.tif = TimeInForce::GTC;
    dump.price = 995'000;
    dump.qty = 52'000;
    seq.process_command(IngressCommand::from_pod(MsgType::NewOrderReq, dump), false);
  }

  const LatencySummary ls = summarize_latencies(trigger_latencies);
  std::cout << "[Bench 3] Standing Guardrail Trigger-to-Exit Latency (" << trigger_latencies.size()
            << " trips)\n"
            << "  Latency:    p50=" << std::fixed << std::setprecision(1) << ls.p50_ns
            << "ns  p95=" << ls.p95_ns << "ns  p99=" << ls.p99_ns
            << "ns  max=" << ls.max_ns << "ns  (target: < 10,000ns)\n\n";
}

void bench_shm_broadcast_ring() {
  const std::string shm_name = "/swanpit_b_" + std::to_string(::getpid());
  ShmBroadcastWriter writer;
  ShmBroadcastReader reader;
  if (!writer.open(shm_name.c_str()) || !reader.open(shm_name.c_str(), false)) {
    std::cerr << "[Bench 4] Failed to open SHM ring\n";
    return;
  }

  constexpr size_t kMsgs = 500'000;
  TradeEvent te{};
  te.price = 1'000'000;
  te.qty = 1'000;
  uint8_t out_buf[kMaxWirePayloadBytes]{};
  MsgType out_type{};
  uint32_t out_len = 0;

  const uint64_t t0 = steady_now_ns();
  for (size_t i = 0; i < kMsgs; ++i) {
    te.trade_id = i + 1;
    writer.publish_pod(MsgType::TradeEvent, te);
    (void)reader.try_read(out_type, out_buf, out_len);
  }
  const uint64_t elapsed_ns = steady_now_ns() - t0;
  const double mps = static_cast<double>(kMsgs) / (static_cast<double>(elapsed_ns) / 1e9);
  const double avg_ns = static_cast<double>(elapsed_ns) / static_cast<double>(kMsgs);

  std::cout << "[Bench 4] POSIX SHM Broadcast Ring (500,000 publish+read round-trips)\n"
            << "  Throughput: " << std::fixed << std::setprecision(2) << (mps / 1e6)
            << " M msgs/sec  (avg=" << avg_ns << "ns/msg, target < 2,000ns)\n\n";

  reader.close();
  writer.close();
}

} // namespace

int main() {
  std::cout << "=== SwanPit C++20 Performance Benchmark Suite ===\n\n";
  bench_pure_l3_orderbook();
  bench_full_sequencer_hotpath();
  bench_guardrail_latency();
  bench_shm_broadcast_ring();
  return 0;
}
