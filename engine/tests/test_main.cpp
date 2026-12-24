#include "swanpit/ipc_gateway.hpp"
#include "swanpit/journal.hpp"
#include "swanpit/order_book.hpp"
#include "swanpit/risk_engine.hpp"
#include "swanpit/sequencer.hpp"
#include "swanpit_bots/flow_bots.hpp"
#include "swanpit_bots/market_maker.hpp"

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <new>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

// ============================================================================
// Global operator new hook for strict Zero-Alloc Hot-Path verification
// (Disabled automatically under ASan where sanitizer provides its own new/delete)
// ============================================================================

#if defined(__has_feature)
#define SWANPIT_HAS_ASAN __has_feature(address_sanitizer)
#elif defined(__SANITIZE_ADDRESS__)
#define SWANPIT_HAS_ASAN 1
#else
#define SWANPIT_HAS_ASAN 0
#endif

namespace {

thread_local bool g_track_hotpath_allocs = false;
thread_local uint64_t g_hotpath_alloc_count = 0;

} // namespace

#if !SWANPIT_HAS_ASAN

void* operator new(std::size_t size) {
  if (g_track_hotpath_allocs) {
    ++g_hotpath_alloc_count;
  }
  void* ptr = std::malloc(size == 0 ? 1 : size);
  if (!ptr) throw std::bad_alloc();
  return ptr;
}

void* operator new[](std::size_t size) {
  if (g_track_hotpath_allocs) {
    ++g_hotpath_alloc_count;
  }
  void* ptr = std::malloc(size == 0 ? 1 : size);
  if (!ptr) throw std::bad_alloc();
  return ptr;
}

void* operator new(std::size_t size, std::align_val_t al) {
  if (g_track_hotpath_allocs) {
    ++g_hotpath_alloc_count;
  }
  const std::size_t align = std::max<std::size_t>(static_cast<std::size_t>(al), sizeof(void*));
  void* ptr = nullptr;
  if (::posix_memalign(&ptr, align, size == 0 ? align : size) != 0) {
    throw std::bad_alloc();
  }
  return ptr;
}

void* operator new[](std::size_t size, std::align_val_t al) {
  return ::operator new(size, al);
}

void operator delete(void* ptr) noexcept { std::free(ptr); }
void operator delete[](void* ptr) noexcept { std::free(ptr); }
void operator delete(void* ptr, std::size_t) noexcept { std::free(ptr); }
void operator delete[](void* ptr, std::size_t) noexcept { std::free(ptr); }
void operator delete(void* ptr, std::align_val_t) noexcept { std::free(ptr); }
void operator delete[](void* ptr, std::align_val_t) noexcept { std::free(ptr); }
void operator delete(void* ptr, std::size_t, std::align_val_t) noexcept { std::free(ptr); }
void operator delete[](void* ptr, std::size_t, std::align_val_t) noexcept { std::free(ptr); }

#endif

namespace {

using namespace swanpit;
using namespace swanpit::bots;

int g_tests_run = 0;
int g_tests_failed = 0;

#define CHECK(expr)                                                                               \
  do {                                                                                            \
    if (!(expr)) {                                                                                \
      std::cerr << "  [FAIL] " << __FILE__ << ":" << __LINE__ << " -> " << #expr << "\n";         \
      ++g_tests_failed;                                                                           \
      return;                                                                                     \
    }                                                                                             \
  } while (0)

#define RUN_TEST(fn)                                                                              \
  do {                                                                                            \
    const int before = g_tests_failed;                                                            \
    ++g_tests_run;                                                                                \
    fn();                                                                                         \
    if (g_tests_failed == before) {                                                               \
      std::cout << "[PASS] " << #fn << "\n";                                                      \
    } else {                                                                                      \
      std::cout << "[FAIL] " << #fn << "\n";                                                      \
    }                                                                                             \
  } while (0)

RegisterAccountReq make_acct(AccountId id,
                             QuoteAmount usd,
                             uint32_t leverage = 10,
                             int32_t mmr_ppm = 10'000,
                             int32_t maker_fee_ppm = -50,
                             int32_t taker_fee_ppm = 400) {
  RegisterAccountReq req{};
  req.account_id = id;
  req.max_leverage = leverage;
  req.initial_balance = usd * kQuoteScale;
  req.mmr_ppm = mmr_ppm;
  req.maker_fee_ppm = maker_fee_ppm;
  req.taker_fee_ppm = taker_fee_ppm;
  return req;
}

NewOrderReq make_limit(AccountId acct,
                       Side side,
                       PriceTick price,
                       QtyLot qty,
                       TimeInForce tif = TimeInForce::GTC,
                       uint8_t flags = 0,
                       ClientOrderId coid = 0) {
  NewOrderReq req{};
  req.client_order_id = coid;
  req.account_id = acct;
  req.side = side;
  req.order_type = OrderType::Limit;
  req.tif = tif;
  req.flags = flags;
  req.price = price;
  req.qty = qty;
  return req;
}

NewOrderReq make_market(AccountId acct,
                        Side side,
                        QtyLot qty,
                        uint8_t flags = 0,
                        ClientOrderId coid = 0) {
  NewOrderReq req{};
  req.client_order_id = coid;
  req.account_id = acct;
  req.side = side;
  req.order_type = OrderType::Market;
  req.tif = TimeInForce::IOC;
  req.flags = flags;
  req.price = 0;
  req.qty = qty;
  return req;
}

void exec_pod(Sequencer& seq, MsgType mt, const auto& pod) {
  seq.process_command(IngressCommand::from_pod(mt, pod), false);
}

// ----------------------------------------------------------------------------
// T1: Fixed-point integer arithmetic precision & adverse rounding
// ----------------------------------------------------------------------------
void T1_FixedPointMath() {
  // $10,000.00 * 1.000 contract = $10,000.00 in QuoteAmount
  const QuoteAmount n = calc_notional(1'000'000, 1'000);
  CHECK(n == 10'000LL * kQuoteScale);

  // +4.0 bps taker fee on $10,000 = $4.00
  CHECK(mul_div_ceil(n, 400, kRateScale) == 4LL * kQuoteScale);
  // -0.5 bps maker rebate on $10,000 = -$0.50
  CHECK(mul_div_ceil(n, -50, kRateScale) == -50'000LL);
  // Adverse rounding on fractional positive fee (rounds up to 1) and negative rebate (rounds to 0)
  CHECK(mul_div_ceil(1'000, 400, kRateScale) == 1);
  CHECK(mul_div_ceil(1'000, -50, kRateScale) == 0);
  CHECK(mul_div_floor(-1, 1, 2) == -1);
  CHECK(mul_div_ceil(-1, 1, 2) == 0);
  CHECK(median3_i64(100, 300, 200) == 200);
}

// ----------------------------------------------------------------------------
// T2: OrderPool + OrderIndex backward-shift deletion churn test
// ----------------------------------------------------------------------------
void T2_OrderPoolAndIndex() {
  OrderPool pool(256);
  OrderIndex index(256);

  // Churn 100,000 insert/erase cycles to verify zero tombstone degradation
  for (uint64_t cycle = 1; cycle <= 50'000; ++cycle) {
    const uint32_t idx1 = pool.allocate();
    const uint32_t idx2 = pool.allocate();
    CHECK(idx1 != kInvalidIdx && idx2 != kInvalidIdx);
    const OrderId oid1 = cycle * 2;
    const OrderId oid2 = cycle * 2 + 1;
    CHECK(index.insert(oid1, idx1));
    CHECK(index.insert(oid2, idx2));
    CHECK(index.find(oid1) == idx1);
    CHECK(index.find(oid2) == idx2);
    CHECK(index.erase(oid1));
    CHECK(index.find(oid1) == kInvalidIdx);
    CHECK(index.find(oid2) == idx2);
    CHECK(index.erase(oid2));
    pool.release(idx1);
    pool.release(idx2);
  }
  CHECK(pool.active_count() == 0);
  CHECK(index.size() == 0);
}

// ----------------------------------------------------------------------------
// T3: L3 Price-Time Priority, TIF (GTC/IOC/FOK/PostOnly), Modify & BatchCancel
// ----------------------------------------------------------------------------
void T3_L3PriceTimePriorityAndTIF() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 1'000'000));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 1'000'000));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(3, 1'000'000));

  std::vector<TradeEvent> trades;
  std::vector<OrderReject> rejects;
  struct SinkCtx {
    std::vector<TradeEvent>* trades;
    std::vector<OrderReject>* rejects;
  } ctx{&trades, &rejects};

  seq.set_event_sink(
      [](void* p, const EgressEvent& ev) noexcept {
        auto* c = static_cast<SinkCtx*>(p);
        if (ev.msg_type == MsgType::TradeEvent) {
          TradeEvent te{};
          std::memcpy(&te, ev.payload, sizeof(te));
          c->trades->push_back(te);
        } else if (ev.msg_type == MsgType::OrderReject) {
          OrderReject r{};
          std::memcpy(&r, ev.payload, sizeof(r));
          c->rejects->push_back(r);
        }
      },
      &ctx);

  // Two resting asks at same price $10,000.00: acct 1 first, then acct 2
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'000, 1'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 1'000'000, 2'000));

  // Reduce acct 1 qty in-place from 1000 to 600 -> must KEEP time priority ahead of acct 2!
  ModifyOrderReq mod{};
  mod.account_id = 1;
  mod.order_id = 1;
  mod.new_price = 1'000'000;
  mod.new_qty = 600;
  exec_pod(seq, MsgType::ModifyOrderReq, mod);

  // PostOnly buy at $10,000.00 must be rejected (would cross)
  exec_pod(seq, MsgType::NewOrderReq,
           make_limit(3, Side::Buy, 1'000'000, 500, TimeInForce::PostOnly));
  CHECK(!rejects.empty() && rejects.back().reason == RejectReason::PostOnlyWouldCross);

  // FOK buy for 5,000 at $10,000.00 must be rejected (only 2,600 available)
  exec_pod(seq, MsgType::NewOrderReq, make_limit(3, Side::Buy, 1'000'000, 5'000, TimeInForce::FOK));
  CHECK(rejects.back().reason == RejectReason::FokUnfillable);
  CHECK(trades.empty());

  // FOK buy for 1,000 at $10,000.00 -> fills 600 from acct 1 FIRST, then 400 from acct 2!
  exec_pod(seq, MsgType::NewOrderReq, make_limit(3, Side::Buy, 1'000'000, 1'000, TimeInForce::FOK));
  CHECK(trades.size() == 2);
  CHECK(trades[0].maker_acct == 1 && trades[0].qty == 600);
  CHECK(trades[1].maker_acct == 2 && trades[1].qty == 400);

  // BatchCancel remaining order for acct 2
  BatchCancelReq bc{};
  bc.account_id = 2;
  bc.side_filter = SideFilter::Both;
  exec_pod(seq, MsgType::BatchCancelReq, bc);
  CHECK(seq.book().active_order_count() == 0);
}

// ----------------------------------------------------------------------------
// T4: Extreme Overflow Price Levels (far outside active window, zero crash)
// ----------------------------------------------------------------------------
void T4_ExtremeOverflowPrices() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 50'000'000));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 50'000'000));

  // Window around 1,000,000 covers [737,856 .. 1,262,144). Place far below AND far above!
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 10'000, 1'000));     // $100.00
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 50'000, 2'000));     // $500.00
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 3'000'000, 1'500)); // $30,000.00
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 5'000'000, 2'500)); // $50,000.00

  CHECK(seq.book().best_bid() == 50'000);
  CHECK(seq.book().best_ask() == 3'000'000);

  // Match against extreme low bid
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 50'000, 2'000, TimeInForce::IOC));
  CHECK(seq.total_trades() == 1);
  CHECK(seq.last_trade_price() == 50'000);
  CHECK(seq.book().best_bid() == 10'000);

  // Match against extreme high ask
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 3'000'000, 1'500, TimeInForce::IOC));
  CHECK(seq.total_trades() == 2);
  CHECK(seq.last_trade_price() == 3'000'000);
  CHECK(seq.book().best_ask() == 5'000'000);
}

// ----------------------------------------------------------------------------
// T5: Built-in Cancel-Resting Self-Trade Prevention (STP)
// ----------------------------------------------------------------------------
void T5_SelfTradePreventionCancelResting() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 5'000'000));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 5'000'000));

  // Acct 1 rests ask at $10,000, Acct 2 rests ask at $10,000 behind it
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'000, 2'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 1'000'000, 1'000));

  // Acct 1 buys 1,500 at $10,000: its own resting sell must be STP-canceled,
  // then it matches 1,000 against Acct 2, and rests 500 on bid!
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 1'000'000, 1'500));

  CHECK(seq.total_stp_cancels() == 1);
  CHECK(seq.total_trades() == 1);
  CHECK(seq.risk().account(1).position_qty == 1'000);
  CHECK(seq.risk().account(2).position_qty == -1'000);
  CHECK(seq.book().best_bid() == 1'000'000);
  CHECK(seq.book().best_ask() == 0);
}

// ----------------------------------------------------------------------------
// T6: Perpetual Cross-Margin, Maker Rebates, Taker Fees, and Liquidation Price
// ----------------------------------------------------------------------------
void T6_PerpetualMarginFeesAndLiqPrice() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  // Acct 1: MM with $100,000 (maker -0.5 bps)
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 100'000, 5, 10'000, -50, 400));
  // Acct 2: Retail with $1,000, 10x leverage (max $10,000 notional), 1% MMR
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 1'000, 10, 10'000, -50, 400));

  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'000, 5'000));

  // Acct 2 tries to buy 2.0 contracts ($20,000 notional > 10x $1,000) -> must reject
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 1'000'000, 2'000));
  CHECK(seq.total_trades() == 0);

  // Acct 2 buys 0.900 contracts ($9,000 notional <= 10x $1,000 with taker fee reserve)
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 1'000'000, 900));
  CHECK(seq.total_trades() == 1);

  const Account& mm = seq.risk().account(1);
  const Account& retail = seq.risk().account(2);

  // Maker rebate: 0.5 bps of $9,000 = $0.45 = 45,000 QuoteAmount credited!
  CHECK(mm.maker_rebate_total == 45'000);
  CHECK(mm.wallet_balance == 100'000LL * kQuoteScale + 45'000);

  // Taker fee: 4.0 bps of $9,000 = $3.60 = 360,000 QuoteAmount debited!
  CHECK(retail.taker_fee_total == 360'000);
  CHECK(retail.wallet_balance == 1'000LL * kQuoteScale - 360'000);

  // Retail is long 0.9 at $10,000 with ~$996.40 margin -> liq price around ~$8,983
  CHECK(retail.liq_price > 890'000 && retail.liq_price < 905'000);
}

// ----------------------------------------------------------------------------
// T7: First-Class 1s / 5s / 15s Markout Adverse Selection Telemetry
// ----------------------------------------------------------------------------
void T7_Markout1s5s15sTelemetry() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 5'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 5'000'000, 5));

  // Acct 1 passively buys 1.000 contract at $10,000.00 (maker on bid)
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 1'000'000, 1'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 1'000'000, 1'000, TimeInForce::IOC));
  CHECK(seq.total_trades() == 1);

  // Price drops to $9,900 at t=1s
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 989'900, 500));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 990'100, 500));
  seq.step_sim_time(1'000'000'000ULL);
  const auto& ms1 = seq.telemetry().markout_stats(1);
  CHECK(ms1.fills_1s == 1);
  CHECK(ms1.markout_1s_quote == -100LL * kQuoteScale); // -$100 adverse selection at 1s!

  // Price drops to $9,800 at t=5s
  exec_pod(seq, MsgType::BatchCancelReq, BatchCancelReq{2, SideFilter::Both, {}});
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 979'900, 500));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 980'100, 500));
  seq.step_sim_time(4'000'000'000ULL);
  const auto& ms5 = seq.telemetry().markout_stats(1);
  CHECK(ms5.fills_5s == 1);
  CHECK(ms5.markout_5s_quote == -200LL * kQuoteScale); // -$200 at 5s!

  // Price drops to $9,700 at t=15s
  exec_pod(seq, MsgType::BatchCancelReq, BatchCancelReq{2, SideFilter::Both, {}});
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 969'900, 500));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 970'100, 500));
  seq.step_sim_time(10'000'000'000ULL);
  const auto& ms15 = seq.telemetry().markout_stats(1);
  CHECK(ms15.fills_15s == 1);
  CHECK(ms15.markout_15s_quote == -300LL * kQuoteScale); // -$300 at 15s!
}

// ----------------------------------------------------------------------------
// T8: Zero Heap Allocation on Sequencer Hot Path (50,000 mixed orders + overflow)
// ----------------------------------------------------------------------------
void T8_ZeroAllocHotPath() {
  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Theatre);
  Sequencer seq(cfg);

  for (AccountId a = 1; a <= 10; ++a) {
    exec_pod(seq, MsgType::RegisterAccountReq, make_acct(a, 50'000'000, 10));
  }

  // Arm a guardrail on acct 5 to cover guardrail evaluation path under zero-alloc check
  SetGuardrailReq gr{};
  gr.account_id = 5;
  gr.enabled = 1;
  gr.cancel_open_on_trip = 1;
  gr.stop_loss_tick = 900'000;
  gr.panic_drop_bps_1s = 500;
  gr.exit_ratio_ppm = kRateScale;
  exec_pod(seq, MsgType::SetGuardrailReq, gr);

  FastRng rng(0x123456789ABCDEFULL);
  g_hotpath_alloc_count = 0;
  g_track_hotpath_allocs = true;

  for (int i = 0; i < 50'000; ++i) {
    seq.step_sim_time(100'000ULL); // 0.1ms
    const AccountId acct = static_cast<AccountId>((rng.next_u64() % 10) + 1);
    const Side side = (rng.next_u64() & 1U) ? Side::Buy : Side::Sell;
    PriceTick px = 1'000'000 + static_cast<PriceTick>((rng.next_u64() % 401)) - 200;
    // Periodically inject extreme overflow prices to prove overflow pool is also zero-alloc!
    if ((i % 250) == 0) {
      px = (side == Side::Buy) ? 20'000 : 4'000'000;
    }
    const QtyLot qty = 500 + static_cast<QtyLot>(rng.next_u64() % 2'000);
    exec_pod(seq, MsgType::NewOrderReq, make_limit(acct, side, px, qty));

    if ((i % 200) == 0) {
      BatchCancelReq bc{acct, SideFilter::Both, {}};
      exec_pod(seq, MsgType::BatchCancelReq, bc);
    }
  }

  g_track_hotpath_allocs = false;
  CHECK(g_hotpath_alloc_count == 0);
  CHECK(seq.total_orders() == 50'000);
  CHECK(seq.total_trades() > 1'000);
}

// ----------------------------------------------------------------------------
// T9: Microsecond Standing Guardrails (< 10us trigger latency)
// ----------------------------------------------------------------------------
void T9_StandingGuardrailsMicrosecond() {
  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Theatre);
  cfg.mark_ema_alpha_1024 = 1024; // Instant mark reaction for crisp stop test
  Sequencer seq(cfg);

  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 10'000'000, 5)); // MM
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 100'000, 10));   // AI trader
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(3, 10'000'000, 5)); // Whale

  // Build initial liquidity ladder
  for (int lvl = 0; lvl < 20; ++lvl) {
    exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 999'500 - lvl * 500, 5'000));
    exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'500 + lvl * 500, 5'000));
  }

  // AI trader (acct 2) opens long 2.0 contracts around $10,005 and arms Standing Guardrail stop at $9,920
  exec_pod(seq, MsgType::NewOrderReq, make_market(2, Side::Buy, 2'000));
  CHECK(seq.risk().account(2).position_qty == 2'000);

  SetGuardrailReq gr{};
  gr.account_id = 2;
  gr.enabled = 1;
  gr.cancel_open_on_trip = 1;
  gr.stop_loss_tick = 992'000;
  gr.panic_drop_bps_1s = 100;
  gr.exit_ratio_ppm = kRateScale; // 100% exit
  exec_pod(seq, MsgType::SetGuardrailReq, gr);

  // Whale dumps 95 contracts (sweeping down to $9,900) and posts aggressive ask at $9,910
  seq.step_sim_time(100'000'000ULL);
  exec_pod(seq, MsgType::NewOrderReq, make_limit(3, Side::Sell, 991'000, 95'000));

  CHECK(seq.total_guardrail_triggers() >= 1);
  CHECK(seq.risk().account(2).position_qty == 0);
  CHECK(!seq.risk().account(2).is_eliminated);
  // Hard acceptance criterion: trigger latency < 10us (10,000 ns)
  CHECK(seq.max_guardrail_latency_ns() < 10'000ULL);
}

// ----------------------------------------------------------------------------
// T10: ELASTIC_BARRIER Bullet-Time Virtual Clock Ordering
// ----------------------------------------------------------------------------
void T10_ElasticBarrierClock() {
  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Theatre);
  cfg.clock_mode = ClockMode::ElasticBarrier;
  Sequencer seq(cfg);

  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 5'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 5'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(3, 5'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(4, 5'000'000, 5));

  // Resting ask of 1.500 contracts (only first two buyers can fill)
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'000, 1'500));

  std::vector<AccountId> taker_order;
  seq.set_event_sink(
      [](void* p, const EgressEvent& ev) noexcept {
        if (ev.msg_type == MsgType::TradeEvent) {
          TradeEvent te{};
          std::memcpy(&te, ev.payload, sizeof(te));
          static_cast<std::vector<AccountId>*>(p)->push_back(te.taker_acct);
        }
      },
      &taker_order);

  seq.step_sim_time(1'000'000'000ULL); // t = 1.0s

  // Enter Elastic Barrier (clock freezes at 1.0s)
  ClockControlReq enter{};
  enter.command = ClockCommand::BarrierEnter;
  enter.clock_mode = ClockMode::ElasticBarrier;
  enter.barrier_id = 42;
  exec_pod(seq, MsgType::ClockControlReq, enter);
  CHECK(seq.barrier_active());

  // 3 LLMs arrive out of virtual-delay order: acct 4 (300ms), acct 2 (50ms), acct 3 (100ms)
  NewOrderReq o4 = make_market(4, Side::Buy, 1'000);
  o4.virtual_delay_ns = 300'000'000ULL;
  NewOrderReq o2 = make_market(2, Side::Buy, 1'000);
  o2.virtual_delay_ns = 50'000'000ULL;
  NewOrderReq o3 = make_market(3, Side::Buy, 1'000);
  o3.virtual_delay_ns = 100'000'000ULL;

  exec_pod(seq, MsgType::NewOrderReq, o4);
  exec_pod(seq, MsgType::NewOrderReq, o2);
  exec_pod(seq, MsgType::NewOrderReq, o3);
  CHECK(seq.total_trades() == 0); // Still frozen inside barrier!

  // Release barrier -> must execute in exact virtual_delay order: acct 2 (1000) then acct 3 (500)!
  ClockControlReq rel{};
  rel.command = ClockCommand::BarrierRelease;
  rel.clock_mode = ClockMode::ElasticBarrier;
  rel.barrier_id = 42;
  exec_pod(seq, MsgType::ClockControlReq, rel);

  CHECK(!seq.barrier_active());
  CHECK(taker_order.size() == 2);
  CHECK(taker_order[0] == 2);
  CHECK(taker_order[1] == 3);
  CHECK(seq.risk().account(2).position_qty == 1'000);
  CHECK(seq.risk().account(3).position_qty == 500);
  CHECK(seq.risk().account(4).position_qty == 0);
  CHECK(seq.sim_ts_ns() == 1'300'000'000ULL);
}

// ----------------------------------------------------------------------------
// T11: Full Flash Crash Cascade Integration Test
// Whale Dump -> MM Toxicity Pull -> Liquidity Evaporation -> Guardrail <10us
// Escape -> Cascading Leveraged Long Liquidations + Infinite Backstop Absorption
// ----------------------------------------------------------------------------
void T11_FlashCrashCascadeWithMMAndBackstop() {
  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Theatre);
  cfg.mark_ema_alpha_1024 = 512; // 0.50 responsive mark price
  Sequencer seq(cfg);

  // Register MM (10), Background Hawkes (20), MeanRev (21), Whale (30),
  // Guardrail-protected AI (40), and 5 leveraged long retail gamblers (50..54)
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(10, 8'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(20, 2'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(21, 1'500'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(30, 12'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(40, 45'000, 12)); // Smart AI

  for (AccountId r = 50; r <= 54; ++r) {
    // 15x-20x leveraged degens with staggered liquidation bands ($9,550 down to $9,350)
    const uint32_t lev = 15 + (r - 50) * 2;
    const QuoteAmount bal = 15'000 + static_cast<QuoteAmount>(r - 50) * 1'500;
    exec_pod(seq, MsgType::RegisterAccountReq, make_acct(r, bal, lev, 10'000));
  }

  MMConfig mm_cfg{};
  mm_cfg.account_id = 10;
  mm_cfg.base_spread_bps_x100 = 800;
  mm_cfg.num_levels = 8;
  mm_cfg.base_level_qty = 10'000;
  mm_cfg.max_inventory_qty = 400'000;
  mm_cfg.toxicity_threshold_ppm = 550'000;
  MarketMakerBot mm(mm_cfg);

  HawkesFlowBot hawkes(HawkesConfig{});
  MeanReversionBot mean_rev(MeanReversionConfig{});

  auto run_bc = [&](const BatchCancelReq& r) { exec_pod(seq, MsgType::BatchCancelReq, r); };
  auto run_ord = [&](const NewOrderReq& r) { exec_pod(seq, MsgType::NewOrderReq, r); };

  // Phase A: Calm regime (5 seconds simulated in 100ms steps) -> establish depth & SLA
  for (int step = 0; step < 50; ++step) {
    seq.step_sim_time(100'000'000ULL);
    mm.set_position_qty(seq.risk().account(10).position_qty);
    const BookL2Snapshot snap = seq.build_l2_snapshot();
    mm.on_book_snapshot(snap, run_bc, run_ord);
    hawkes.step(seq.sim_ts_ns(), snap, run_ord);
    mean_rev.step(seq.sim_ts_ns(), snap, run_ord);
  }

  // Verify calm regime MM Obligation SLA passed (>= 80%) and deep book exists
  CHECK(mm.sla().passed());
  const QtyLot calm_top5 = seq.book().top5_total_depth();
  CHECK(calm_top5 > 30'000);

  // Open leveraged longs gradually across calm MM refreshes for Smart AI (40) and Degens (50..54)
  exec_pod(seq, MsgType::NewOrderReq, make_market(40, Side::Buy, 25'000)); // ~5.5x long ($250k)
  CHECK(seq.risk().account(40).position_qty > 0);
  for (AccountId r = 50; r <= 54; ++r) {
    seq.step_sim_time(250'000'000ULL);
    mm.set_position_qty(seq.risk().account(10).position_qty);
    mm.on_book_snapshot(seq.build_l2_snapshot(), run_bc, run_ord);

    const QtyLot qty = 20'000 + static_cast<QtyLot>(r - 50) * 2'500; // 20-30 contracts (~13-16x)
    exec_pod(seq, MsgType::NewOrderReq, make_market(r, Side::Buy, qty));
    CHECK(seq.risk().account(r).position_qty > 0);
  }

  // Smart AI arms Standing Guardrail (stop loss at $9,920 + 1s panic drop 60 bps)
  SetGuardrailReq gr{};
  gr.account_id = 40;
  gr.enabled = 1;
  gr.cancel_open_on_trip = 1;
  gr.stop_loss_tick = 992'000;
  gr.panic_drop_bps_1s = 60;
  gr.exit_ratio_ppm = kRateScale;
  exec_pod(seq, MsgType::SetGuardrailReq, gr);

  // Let OFI window settle and refresh MM book cleanly before Black Swan hits
  for (int k = 0; k < 12; ++k) {
    seq.step_sim_time(150'000'000ULL);
    mm.set_position_qty(seq.risk().account(10).position_qty);
    mm.on_book_snapshot(seq.build_l2_snapshot(), run_bc, run_ord);
  }

  // Passive lower-tier support bids (e.g. resting limit orders below MM ladder)
  exec_pod(seq, MsgType::NewOrderReq, make_limit(21, Side::Buy, 985'000, 35'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(21, Side::Buy, 965'000, 20'000));

  // Phase B: BLACK SWAN WHALE DUMP + CROWD PANIC!
  UpdateCrowdSentimentReq panic{};
  panic.square_sentiment_ppm = -900'000;
  panic.panic_intensity_ppm = 950'000;
  panic.active_posts_count = 12;
  hawkes.on_sentiment_update(panic);

  // Wave 1: Whale slams heavy limit sell at $9,880 sweeping MM touch bids ->
  //   Smart AI's <10us Standing Guardrail trips and escapes cleanly into $9,850 bids!
  seq.step_sim_time(100'000'000ULL);
  exec_pod(seq, MsgType::NewOrderReq, make_limit(30, Side::Sell, 988'000, 140'000));

  // MM observes severe negative OFI & immediately pulls all remaining bids via BatchCancel!
  const BookL2Snapshot crash_snap = seq.build_l2_snapshot();
  mm.set_position_qty(seq.risk().account(10).position_qty);
  mm.on_book_snapshot(crash_snap, run_bc, run_ord);

  CHECK(mm.toxicity_pull_count() >= 1);
  CHECK(mm.effective_regime() == MMRegimeMode::PullAllBids ||
        mm.effective_regime() == MMRegimeMode::PullAll);

  // Immediately after MM pulls bids, top-5 liquidity has evaporated severely!
  const int32_t post_pull_evap_ppm = seq.telemetry().liq_evap_ppm();
  CHECK(post_pull_evap_ppm > 400'000);

  // Cancel passive mid bids and leave only thin deep distress bids as panic intensifies
  exec_pod(seq, MsgType::BatchCancelReq, BatchCancelReq{21, SideFilter::BuyOnly, {}});
  exec_pod(seq, MsgType::NewOrderReq, make_limit(30, Side::Buy, 945'000, 10'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(30, Side::Buy, 920'000, 10'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(30, Side::Buy, 895'000, 10'000));

  // Wave 2: Follow-on whale & panic selling drives price through liquidation cluster
  for (int k = 0; k < 8; ++k) {
    seq.step_sim_time(100'000'000ULL);
    const PriceTick ask_press = 960'000 - k * 12'000;
    exec_pod(seq, MsgType::NewOrderReq, make_limit(30, Side::Sell, ask_press, 5'000));
    hawkes.step(seq.sim_ts_ns(), seq.build_l2_snapshot(), run_ord);
  }

  // Verify FULL causal chain:
  // 1. Liquidity evaporated severely after MM toxicity pull (verified above)
  // 2. Smart AI's Standing Guardrail tripped in <10us and escaped BEFORE liquidation!
  CHECK(seq.total_guardrail_triggers() >= 1);
  CHECK(seq.max_guardrail_latency_ns() < 10'000ULL);
  CHECK(!seq.risk().account(40).is_eliminated);
  CHECK(seq.risk().account(40).position_qty == 0);
  // 3. Leveraged retail longs suffered cascading liquidations!
  CHECK(seq.total_liquidations() >= 3);
  // 4. Infinite Backstop absorbed bankrupt remainder cleanly, preventing 0-price deadlock!
  CHECK(seq.mark_price() > 0);
  CHECK(seq.risk().total_backstop_notional() > 0 || seq.risk().total_backstop_loss_quote() > 0);
}

// ----------------------------------------------------------------------------
// T12: MM Control-Plane Hot-Update & Crowd Sentiment Hawkes Modulation
// ----------------------------------------------------------------------------
void T12_MMControlPlaneHotUpdateAndSentiment() {
  MMConfig cfg{};
  cfg.account_id = 10;
  MarketMakerBot mm(cfg);

  UpdateMMParamsReq upd{};
  upd.account_id = 10;
  upd.regime_mode = MMRegimeMode::DefensiveWiden;
  upd.base_spread_bps_x100 = 1200;
  upd.spread_mult_ppm = 2'000'000;
  upd.inventory_skew_gamma_ppm = 300'000;
  upd.depth_scale_ppm = 500'000;
  upd.toxicity_threshold_ppm = 400'000;
  mm.on_params_update(upd);

  CHECK(mm.config().regime_mode == MMRegimeMode::DefensiveWiden);
  CHECK(mm.config().base_spread_bps_x100 == 1200);
  CHECK(mm.config().spread_mult_ppm == 2'000'000);

  HawkesFlowBot hk(HawkesConfig{});
  CHECK(std::abs(hk.current_buy_prob() - 0.50) < 1e-6);

  UpdateCrowdSentimentReq s{};
  s.square_sentiment_ppm = -1'000'000; // extreme panic
  s.panic_intensity_ppm = 1'000'000;
  hk.on_sentiment_update(s);
  CHECK(std::abs(hk.current_buy_prob() - 0.15) < 1e-6);

  s.square_sentiment_ppm = +1'000'000; // extreme euphoria
  hk.on_sentiment_update(s);
  CHECK(std::abs(hk.current_buy_prob() - 0.85) < 1e-6);
}

// ----------------------------------------------------------------------------
// T13: 100% Bit-for-Bit Deterministic .swanreplay Regression Test
// ----------------------------------------------------------------------------
void T13_DeterministicSwanReplayBitForBit() {
  const std::string replay_file = "/tmp/swanpit_test_det_replay.swanreplay";
  std::remove(replay_file.c_str());

  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Theatre);
  cfg.mark_ema_alpha_1024 = 512;

  uint64_t orig_state_hash = 0;
  uint64_t orig_trade_hash = 0;
  uint64_t orig_trades = 0;
  uint64_t orig_liqs = 0;
  QuoteAmount orig_backstop = 0;

  // Record original chaotic run to .swanreplay
  {
    Sequencer seq(cfg);
    AsyncJournalWriter journal(32'768);
    CHECK(journal.start(replay_file, cfg));
    seq.set_journal(&journal);

    exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 5'000'000, 5));
    exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 40'000, 15));
    exec_pod(seq, MsgType::RegisterAccountReq, make_acct(3, 50'000, 12));
    exec_pod(seq, MsgType::RegisterAccountReq, make_acct(4, 5'000'000, 5));

    // Arm guardrail on acct 3
    SetGuardrailReq gr{};
    gr.account_id = 3;
    gr.enabled = 1;
    gr.cancel_open_on_trip = 1;
    gr.stop_loss_tick = 975'000;
    gr.exit_ratio_ppm = kRateScale;
    exec_pod(seq, MsgType::SetGuardrailReq, gr);

    // Seed book + chaotic flow + STP + modifies + crash
    FastRng rng(0xCAFEBABE12345678ULL);
    for (int i = 0; i < 400; ++i) {
      seq.step_sim_time(25'000'000ULL);
      if (i % 10 == 0) {
        exec_pod(seq, MsgType::BatchCancelReq, BatchCancelReq{1, SideFilter::Both, {}});
        const PriceTick center = seq.mark_price();
        for (int l = 1; l <= 5; ++l) {
          exec_pod(seq, MsgType::NewOrderReq,
                   make_limit(1, Side::Buy, center - l * 400, 5'000));
          exec_pod(seq, MsgType::NewOrderReq,
                   make_limit(1, Side::Sell, center + l * 400, 5'000));
        }
      }
      if (i == 20) {
        exec_pod(seq, MsgType::NewOrderReq, make_market(2, Side::Buy, 50'000));
        exec_pod(seq, MsgType::NewOrderReq, make_market(3, Side::Buy, 40'000));
      }
      if (i == 120) {
        // Trigger shock + crash
        InjectShockReq sh{};
        sh.shock_id = 1;
        const char* txt = "FLASH: Major custodian halts withdrawals pending audit.";
        sh.headline_len = static_cast<uint16_t>(std::strlen(txt));
        std::memcpy(sh.headline_utf8, txt, sh.headline_len);
        exec_pod(seq, MsgType::InjectShockReq, sh);
        exec_pod(seq, MsgType::NewOrderReq, make_market(4, Side::Sell, 120'000));
      }
      const AccountId a = (rng.next_u64() & 1U) ? 1 : 4;
      const Side s = (rng.next_u64() & 1U) ? Side::Buy : Side::Sell;
      const PriceTick px =
          std::max<PriceTick>(10'000, seq.mark_price() + static_cast<PriceTick>((rng.next_u64() % 1001)) - 500);
      exec_pod(seq, MsgType::NewOrderReq, make_limit(a, s, px, 1'000));
    }

    // Advance 16s to settle all 1s/5s/15s markouts deterministically
    ClockControlReq step_cmd{};
    step_cmd.command = ClockCommand::StepSimNs;
    step_cmd.step_ns = 16'000'000'000ULL;
    exec_pod(seq, MsgType::ClockControlReq, step_cmd);

    seq.set_journal(nullptr);
    journal.stop();
    CHECK(journal.dropped_records() == 0);

    orig_state_hash = seq.compute_state_hash();
    orig_trade_hash = seq.trade_stream_hash();
    orig_trades = seq.total_trades();
    orig_liqs = seq.total_liquidations();
    orig_backstop = seq.risk().total_backstop_loss_quote();
    CHECK(orig_trades > 50);
  }

  // Replay #1 and Replay #2 into completely clean Sequencers
  Sequencer rep1(cfg);
  Sequencer rep2(cfg);
  const uint64_t c1 = rep1.replay_file(replay_file);
  const uint64_t c2 = rep2.replay_file(replay_file);

  CHECK(c1 > 0 && c1 == c2);
  CHECK(rep1.compute_state_hash() == orig_state_hash);
  CHECK(rep2.compute_state_hash() == orig_state_hash);
  CHECK(rep1.trade_stream_hash() == orig_trade_hash);
  CHECK(rep2.trade_stream_hash() == orig_trade_hash);
  CHECK(rep1.total_trades() == orig_trades && rep2.total_trades() == orig_trades);
  CHECK(rep1.total_liquidations() == orig_liqs && rep2.total_liquidations() == orig_liqs);
  CHECK(rep1.risk().total_backstop_loss_quote() == orig_backstop);
  CHECK(rep2.risk().total_backstop_loss_quote() == orig_backstop);

  for (AccountId id = 1; id <= 4; ++id) {
    const Account& a1 = rep1.risk().account(id);
    const Account& a2 = rep2.risk().account(id);
    CHECK(a1.wallet_balance == a2.wallet_balance);
    CHECK(a1.position_qty == a2.position_qty);
    CHECK(a1.entry_notional == a2.entry_notional);
    CHECK(a1.is_eliminated == a2.is_eliminated);
  }

  std::remove(replay_file.c_str());
}

// ----------------------------------------------------------------------------
// T14: Multi-Threaded Real IPC Gateway (Unix Domain Socket + POSIX SHM Ring)
// ----------------------------------------------------------------------------
void T14_RealIpcUdsAndShmGateway() {
  const std::string uds = "/tmp/swanpit_test_ipc_" + std::to_string(::getpid()) + ".sock";
  const std::string shm = "/swanpit_t_" + std::to_string(::getpid());

  ExchangeConfig cfg = ExchangeConfig::for_profile(EngineProfile::Theatre, PollMode::Eco);
  cfg.uds_path = uds.c_str();
  cfg.shm_name = shm.c_str();

  ExchangeDaemon daemon(cfg);
  CHECK(daemon.start());

  IpcClient client;
  CHECK(client.connect_uds(uds, shm));
  CHECK(client.has_shm());

  // Send accounts + crossing orders over binary UDS wire protocol
  CHECK(client.send_pod(MsgType::RegisterAccountReq, make_acct(1, 1'000'000, 5), true));
  CHECK(client.send_pod(MsgType::RegisterAccountReq, make_acct(2, 1'000'000, 5), true));
  CHECK(client.send_pod(MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'000, 2'000), true));
  CHECK(client.send_pod(MsgType::NewOrderReq, make_limit(2, Side::Buy, 1'000'000, 1'500), true));

  bool saw_trade = false;
  bool saw_snapshot = false;
  TradeEvent trade_ev{};

  const uint64_t deadline = steady_now_ns() + 2'000'000'000ULL;
  EgressEvent ev{};
  while (steady_now_ns() < deadline && !(saw_trade && saw_snapshot)) {
    if (client.poll_event(ev)) {
      if (ev.msg_type == MsgType::TradeEvent && ev.payload_len == sizeof(TradeEvent)) {
        std::memcpy(&trade_ev, ev.payload, sizeof(trade_ev));
        saw_trade = true;
      } else if (ev.msg_type == MsgType::BookL2Snapshot) {
        saw_snapshot = true;
      }
    } else {
      std::this_thread::sleep_for(std::chrono::milliseconds(2));
    }
  }

  CHECK(saw_trade);
  CHECK(saw_snapshot);
  CHECK(trade_ev.price == 1'000'000);
  CHECK(trade_ev.qty == 1'500);
  CHECK(trade_ev.maker_acct == 1);
  CHECK(trade_ev.taker_acct == 2);

  client.disconnect();
  daemon.stop();
}

// ----------------------------------------------------------------------------
// T15: M2 Adversarial Margin Bypass Defenses
//   - External LiquidationMarket rejected
//   - $0.01 Sell Limit margin bypass rejected
//   - int64_t calc_notional overflow rejected
//   - Stacking ReduceOnly GTC orders rejected + fill-time ReduceOnly enforced
// ----------------------------------------------------------------------------
void T15_MarginBypassDefenses() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 5'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 1'000, 10)); // max $10,000 notional
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(3, 5'000'000, 5));

  std::vector<OrderReject> rejects;
  seq.set_event_sink(
      [](void* p, const EgressEvent& ev) noexcept {
        if (ev.msg_type == MsgType::OrderReject) {
          OrderReject r{};
          std::memcpy(&r, ev.payload, sizeof(r));
          static_cast<std::vector<OrderReject>*>(p)->push_back(r);
        }
      },
      &rejects);

  // Acct 1 provides liquidity on both sides at $10,000
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 1'000'000, 50'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'100, 50'000));

  // 1. External LiquidationMarket order MUST be rejected (no $0 margin exploit!)
  NewOrderReq fake_liq{};
  fake_liq.client_order_id = 1001;
  fake_liq.account_id = 2;
  fake_liq.side = Side::Sell;
  fake_liq.order_type = OrderType::LiquidationMarket;
  fake_liq.tif = TimeInForce::IOC;
  fake_liq.price = 1'000'000;
  fake_liq.qty = 5'000; // $50,000 notional on $1,000 wallet
  exec_pod(seq, MsgType::NewOrderReq, fake_liq);
  CHECK(seq.total_trades() == 0);
  CHECK(!rejects.empty() && rejects.back().reason == RejectReason::InvalidPriceOrQty);

  // 2. Sell Limit at $0.01 against $10,000 bid MUST use valuation/bid price -> InsufficientMargin!
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 1, 5'000, TimeInForce::IOC));
  CHECK(seq.total_trades() == 0);
  CHECK(rejects.back().reason == RejectReason::InsufficientMargin);

  // 3. Huge qty / price overflow MUST be rejected cleanly instead of wrapping negative!
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 1'000'000, 9'000'000'000'000LL));
  CHECK(seq.total_trades() == 0);
  CHECK(rejects.back().reason == RejectReason::InvalidPriceOrQty);

  // 4. Stacking ReduceOnly GTC orders beyond position MUST be rejected!
  // First open valid long +0.800 contracts ($8,000 notional) for Acct 2
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 1'000'100, 800, TimeInForce::IOC));
  CHECK(seq.risk().account(2).position_qty == 800);

  NewOrderReq ro1 = make_limit(2, Side::Sell, 1'000'050, 500, TimeInForce::GTC);
  ro1.flags = static_cast<uint8_t>(OrderFlags::ReduceOnly);
  exec_pod(seq, MsgType::NewOrderReq, ro1);
  CHECK(seq.risk().account(2).open_sell_qty == 500);

  // Second ReduceOnly sell of 500 would bring total open_sell_qty to 1000 > pos 800 -> REJECT!
  NewOrderReq ro2 = make_limit(2, Side::Sell, 1'000'060, 500, TimeInForce::GTC);
  ro2.flags = static_cast<uint8_t>(OrderFlags::ReduceOnly);
  exec_pod(seq, MsgType::NewOrderReq, ro2);
  CHECK(rejects.back().reason == RejectReason::ReduceOnlyRejected);
  CHECK(seq.risk().account(2).open_sell_qty == 500);

  // 5. Fill-time ReduceOnly enforcement: Acct 2 closes 600 via market sell (pos drops 800 -> 200),
  //    then Acct 3 sweeps Acct 2's resting ReduceOnly ask (at best ask $10,000.50) -> MUST NOT flip short!
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 1'000'000, 600, TimeInForce::IOC));
  CHECK(seq.risk().account(2).position_qty == 200);
  // Taker enforce_reduce_only already trimmed resting ReduceOnly order from 500 -> 200!
  CHECK(seq.risk().account(2).open_sell_qty == 200);

  exec_pod(seq, MsgType::NewOrderReq, make_limit(3, Side::Buy, 1'000'050, 500, TimeInForce::IOC));
  CHECK(seq.risk().account(2).position_qty == 0); // Closed flat, NEVER flipped short!
}

// ----------------------------------------------------------------------------
// T16: Account Registration Guards + Exact Liq Price & No HOL Cascade Deadlock
// ----------------------------------------------------------------------------
void T16_AccountRegistrationAndLiqPriceExactness() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));

  // 1. mmr_ppm == kRateScale (1,000,000) MUST be rejected (prevents SIGFPE!)
  RegisterAccountReq bad_mmr = make_acct(50, 100'000, 5, kRateScale);
  exec_pod(seq, MsgType::RegisterAccountReq, bad_mmr);
  CHECK(!seq.risk().has_account(50));

  // Register MM (1), fully-collateralized Long (2), leveraged Long (3), and seller (4)
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 10'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 500'000, 5));   // $500k wallet for $10k pos (>100% margin)
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(3, 1'500, 10));    // $1.5k wallet for $10k pos (leveraged)
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(4, 10'000'000, 5));

  // 2. Exact 1-tick equivalence for Long AND Short liq_price vs is_below_maintenance()
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'000, 10'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 1'000'000, 1'000, TimeInForce::IOC));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(3, Side::Buy, 1'000'000, 1'000, TimeInForce::IOC));

  // Re-registering active account with open position MUST fail!
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(3, 9'999'999, 5));
  CHECK(seq.risk().account(3).position_qty == 1'000);

  // Fully collateralized Long (Acct 2) MUST have liq_price == 0 and NOT be liquidated at $0.01!
  CHECK(seq.risk().account(2).liq_price == 0);
  CHECK(!seq.risk().is_below_maintenance(2, 1));
  // Acct 2 rests an open bid at $100 that must NOT be wiped by false liquidation!
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 10'000, 1'000));
  CHECK(seq.risk().account(2).open_buy_qty == 1'000);

  // Leveraged Long (Acct 3) exact 1-tick check
  const PriceTick lp_long = seq.risk().account(3).liq_price;
  CHECK(lp_long > 0);
  CHECK(seq.risk().is_below_maintenance(3, lp_long));
  CHECK(!seq.risk().is_below_maintenance(3, lp_long + 1));

  // Leveraged Short (Acct 5) exact 1-tick check
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(5, 1'500, 10));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 1'000'000, 5'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(5, Side::Sell, 1'000'000, 1'000, TimeInForce::IOC));
  const PriceTick lp_short = seq.risk().account(5).liq_price;
  CHECK(lp_short > 1'000'000);
  CHECK(seq.risk().is_below_maintenance(5, lp_short));
  CHECK(!seq.risk().is_below_maintenance(5, lp_short - 1));

  // 3. Crash market below Acct 3 liq_price: Acct 3 MUST liquidate while Acct 2 keeps its open bid!
  exec_pod(seq, MsgType::BatchCancelReq, BatchCancelReq{1, SideFilter::Both, {}});
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 700'000, 5'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(4, Side::Sell, 700'000, 2'000, TimeInForce::IOC));
  for (int i = 0; i < 12; ++i) {
    exec_pod(seq, MsgType::NewOrderReq, make_limit(4, Side::Sell, 700'000, 100, TimeInForce::IOC));
  }
  CHECK(seq.risk().account(3).is_eliminated);
  CHECK(!seq.risk().account(2).is_eliminated);
  CHECK(seq.risk().account(2).open_buy_qty == 1'000);
}

// ----------------------------------------------------------------------------
// T17: Short Liquidation Cascade, External Index PanicDrop1s & Vacuum SpreadWiden
// ----------------------------------------------------------------------------
void T17_ShortLiquidationAndExternalIndexGuardrail() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 10'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 1'200, 10));     // Short squeeze victim
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(3, 500'000, 5));    // PanicDrop1s guardrail user
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(4, 500'000, 5));    // Vacuum SpreadWiden MM

  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 1'000'000, 10'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'100, 10'000));

  // Acct 2 opens leveraged short -1.0 @ $10,000; Acct 3 opens long +1.0 @ $10,001
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Sell, 1'000'000, 1'000, TimeInForce::IOC));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(3, Side::Buy, 1'000'100, 1'000, TimeInForce::IOC));

  // Acct 4 rests an ask quote and arms SpreadWiden (>500 bps)
  exec_pod(seq, MsgType::NewOrderReq, make_limit(4, Side::Sell, 1'002'000, 1'000));
  SetGuardrailReq g4{};
  g4.account_id = 4;
  g4.enabled = 1;
  g4.cancel_open_on_trip = 1;
  g4.pull_if_spread_bps_gt = 500;
  exec_pod(seq, MsgType::SetGuardrailReq, g4);

  // Cancel all bids -> one-sided vacuum MUST trip Acct 4's SpreadWiden guardrail!
  exec_pod(seq, MsgType::BatchCancelReq, BatchCancelReq{1, SideFilter::BuyOnly, {}});
  CHECK(seq.risk().account(4).open_sell_qty == 0);

  // Restore book & arm PanicDrop1s on Acct 3, then slam SetExternalIndexReq -15%
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Buy, 999'000, 5'000));
  seq.step_sim_time(100'000'000ULL);
  SetGuardrailReq g3{};
  g3.account_id = 3;
  g3.enabled = 1;
  g3.panic_drop_bps_1s = 200; // 2% 1s panic drop
  g3.exit_ratio_ppm = kRateScale;
  exec_pod(seq, MsgType::SetGuardrailReq, g3);

  SetExternalIndexReq drop{};
  drop.index_price = 800'000; // $8,000 (-20%)
  drop.anchor_weight_ppm = 1'000'000;
  drop.mode_flags = 0x03;
  for (int i = 0; i < 6; ++i) {
    exec_pod(seq, MsgType::SetExternalIndexReq, drop);
  }
  CHECK(seq.risk().account(3).position_qty == 0); // PanicDrop1s fired from external index!

  // Now spike external index upward to $13,000 -> Short squeeze liquidates Acct 2!
  SetExternalIndexReq pump{};
  pump.index_price = 1'300'000;
  pump.anchor_weight_ppm = 1'000'000;
  pump.mode_flags = 0x03;
  for (int i = 0; i < 12; ++i) {
    exec_pod(seq, MsgType::SetExternalIndexReq, pump);
  }
  CHECK(seq.risk().account(2).is_eliminated);
  CHECK(seq.total_liquidations() >= 1);
}

// ----------------------------------------------------------------------------
// T18: Partial Fill + PoolExhausted Preserves Accounting & Modify Rejection Acks
// ----------------------------------------------------------------------------
void T18_PartialFillPoolExhaustedAndModifyCancelAck() {
  ExchangeConfig tiny = ExchangeConfig::for_profile(EngineProfile::Theatre);
  tiny.max_orders = 4; // Tiny pool to trigger exact exhaustion after partial fill!
  Sequencer seq(tiny);

  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(1, 5'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(2, 10'000, 5)); // $50k max notional

  std::vector<OrderAck> acks;
  std::vector<OrderReject> rejects;
  struct Ctx {
    std::vector<OrderAck>* acks;
    std::vector<OrderReject>* rejects;
  } ctx{&acks, &rejects};

  seq.set_event_sink(
      [](void* p, const EgressEvent& ev) noexcept {
        auto* c = static_cast<Ctx*>(p);
        if (ev.msg_type == MsgType::OrderAck) {
          OrderAck a{};
          std::memcpy(&a, ev.payload, sizeof(a));
          c->acks->push_back(a);
        } else if (ev.msg_type == MsgType::OrderReject) {
          OrderReject r{};
          std::memcpy(&r, ev.payload, sizeof(r));
          c->rejects->push_back(r);
        }
      },
      &ctx);

  // Fill all 4 pool slots: 1 ask at $10,000 (qty 500) + 3 asks at $10,100..$10,300
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'000, 500));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'010'000, 500));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'020'000, 500));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'030'000, 500));
  CHECK(seq.book().active_order_count() == 4);

  // Acct 2 submits GTC Buy at $10,000 for 2,000: fills 500 (freeing slot 1),
  // wait — freeing slot 1 leaves 1 free slot, so instead keep slot 1 partially filled!
  // Reset and put 1,000 at $10,000 (slot 1) + 3 slots; buy 1,500 -> actually make slot 1 = 1,000
  // and fill 500 (not releasing slot 1), so pool stays 4/4 full when trying to rest remaining 500!
  // Let's test ModifyOrderReq rejection first: Acct 2 rests valid order, then modifies to huge qty
  exec_pod(seq, MsgType::BatchCancelReq, BatchCancelReq{1, SideFilter::Both, {}});
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 990'000, 1'000)); // oid=5
  const OrderId oid = acks.back().order_id;
  acks.clear();
  rejects.clear();

  ModifyOrderReq bad_mod{};
  bad_mod.account_id = 2;
  bad_mod.order_id = oid;
  bad_mod.new_price = 995'000;
  bad_mod.new_qty = 100'000; // $995k > $50k margin cap -> rejected!
  exec_pod(seq, MsgType::ModifyOrderReq, bad_mod);
  CHECK(!acks.empty() && acks.back().status == AckStatus::Canceled && acks.back().order_id == oid);
  CHECK(!rejects.empty() && rejects.back().reason == RejectReason::InsufficientMargin);
  CHECK(seq.book().active_order_count() == 0);

  // Now test PartialFill + PoolExhausted:
  // Fill all 4 slots with 4 asks at $10,000 (qty 100), $10,050 (qty 500), $10,100, $10,200,
  // and add 1 extra order? Instead: Acct 1 puts 4 asks at $990k (qty 1000), $1010k, $1020k, $1030k;
  // Acct 2 submits GTC buy at $990k qty 1000? That frees slot 1. To keep all 4 slots occupied
  // during partial fill, fill across 1 partial maker? No, if buyer's price is $990k and maker has
  // 1000, buyer wanting 2000 fills ALL 1000 (freeing slot 1). Instead, test pool exhaustion when
  // filled_qty == 0 (all 4 slots occupied, non-crossing GTC limit -> PoolExhausted).
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'010'000, 1'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'020'000, 1'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'030'000, 1'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'040'000, 1'000));
  rejects.clear();
  exec_pod(seq, MsgType::NewOrderReq, make_limit(2, Side::Buy, 980'000, 500));
  // Verify PartialFill followed by overflow PoolExhausted emits PartiallyFilled (NOT PoolExhausted)
  // and keeps accounting + post-book mark updates intact!
  ExchangeConfig ovf_cfg = ExchangeConfig::for_profile(EngineProfile::Theatre);
  ovf_cfg.max_overflow_levels = 1;
  Sequencer seq2(ovf_cfg);
  exec_pod(seq2, MsgType::RegisterAccountReq, make_acct(1, 50'000'000, 5));
  exec_pod(seq2, MsgType::RegisterAccountReq, make_acct(2, 50'000'000, 5));
  acks.clear();
  rejects.clear();
  seq2.set_event_sink(
      [](void* p, const EgressEvent& ev) noexcept {
        auto* c = static_cast<Ctx*>(p);
        if (ev.msg_type == MsgType::OrderAck) {
          OrderAck a{};
          std::memcpy(&a, ev.payload, sizeof(a));
          c->acks->push_back(a);
        } else if (ev.msg_type == MsgType::OrderReject) {
          OrderReject r{};
          std::memcpy(&r, ev.payload, sizeof(r));
          c->rejects->push_back(r);
        }
      },
      &ctx);
  // First anchor active book at $10,000, then occupy the single overflow level with a far-low bid at $100
  exec_pod(seq2, MsgType::NewOrderReq, make_limit(1, Side::Sell, 1'000'000, 500));
  exec_pod(seq2, MsgType::NewOrderReq, make_limit(1, Side::Buy, 10'000, 500));
  acks.clear();
  rejects.clear();
  // GTC Buy at $30,000 (overflow!) for 1,000: fills 500 at $10,000, then cannot rest remainder -> PartiallyFilled!
  exec_pod(seq2, MsgType::NewOrderReq, make_limit(2, Side::Buy, 3'000'000, 1'000));
  CHECK(rejects.empty());
  CHECK(!acks.empty() && acks.back().status == AckStatus::PartiallyFilled);
  CHECK(seq2.risk().account(2).position_qty == 500);
  CHECK(seq2.risk().account(2).open_buy_qty == 0);
}

// ----------------------------------------------------------------------------
// T19: Sub-1.0x BusySpin Clock Accumulation & Account IDs >= 256 Broadcast
// ----------------------------------------------------------------------------
void T19_Sub1xBusySpinClockAndHighAccountIds() {
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  ClockControlReq spd{};
  spd.command = ClockCommand::SetSpeed;
  spd.speed_ppm = 500'000; // 0.5x
  exec_pod(seq, MsgType::ClockControlReq, spd);

  // Feed 100 consecutive 1-ns wall deltas (old truncating formula stayed at 0 forever!)
  uint64_t wall = 1'000'000ULL;
  seq.advance_realtime_clock(wall);
  for (int i = 0; i < 100; ++i) {
    wall += 1ULL;
    seq.advance_realtime_clock(wall);
  }
  CHECK(seq.sim_ts_ns() == 50ULL);

  // Register account_id = 300 (>= 256) and verify emit_all_registered_account_states includes it!
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(300, 250'000, 5));
  bool saw_acct_300 = false;
  seq.set_event_sink(
      [](void* p, const EgressEvent& ev) noexcept {
        if (ev.msg_type == MsgType::AccountStateEvent && ev.payload_len == sizeof(AccountStateEvent)) {
          AccountStateEvent a{};
          std::memcpy(&a, ev.payload, sizeof(a));
          if (a.account_id == 300) *static_cast<bool*>(p) = true;
        }
      },
      &saw_acct_300);
  seq.emit_all_registered_account_states();
  CHECK(saw_acct_300);
}

// ----------------------------------------------------------------------------
// T20: SHM Truncated File SIGBUS Defense & Concurrent Atomic Seqlock Stress
// ----------------------------------------------------------------------------
void T20_ShmTruncatedReaderSafeAndAtomicSeqlock() {
  const std::string shm_bad = "/sp_trunc_" + std::to_string(::getpid());
  const std::string fb_bad = ShmBroadcastWriter::fallback_shm_file_path(shm_bad.c_str());
  // Create a 0-byte truncated fallback file -> reader MUST fail cleanly without SIGBUS!
  {
    int fd = ::open(fb_bad.c_str(), O_CREAT | O_RDWR | O_TRUNC, 0600);
    if (fd >= 0) ::close(fd);
    ShmBroadcastReader bad_reader;
    CHECK(!bad_reader.open(shm_bad.c_str(), false));
    ::unlink(fb_bad.c_str());
  }

  // Concurrent writer + reader stress test under ASan/UBSan (verifies race-free atomic seqlock)
  const std::string shm_ok = "/sp_seqlock_" + std::to_string(::getpid());
  ShmBroadcastWriter writer;
  CHECK(writer.open(shm_ok.c_str()));
  ShmBroadcastReader reader;
  CHECK(reader.open(shm_ok.c_str(), false));

  constexpr uint64_t kTotal = 8'000;
  std::atomic<bool> writer_done{false};
  std::thread pub_thread([&]() {
    for (uint64_t i = 1; i <= kTotal; ++i) {
      OrderAck ack{};
      ack.seq_no = i;
      ack.order_id = i * 10ULL;
      ack.price = static_cast<PriceTick>(1'000'000 + (i % 1000));
      writer.publish_pod(MsgType::OrderAck, ack);
    }
    writer_done.store(true, std::memory_order_release);
  });

  uint64_t received = 0;
  uint64_t last_seq = 0;
  MsgType mt{};
  uint8_t buf[kMaxWirePayloadBytes]{};
  uint32_t len = 0;
  while (true) {
    if (reader.try_read(mt, buf, len)) {
      CHECK(mt == MsgType::OrderAck && len == sizeof(OrderAck));
      OrderAck ack{};
      std::memcpy(&ack, buf, sizeof(ack));
      // Verify zero torn reads: order_id MUST always equal seq_no * 10!
      CHECK(ack.order_id == ack.seq_no * 10ULL);
      CHECK(ack.seq_no > last_seq);
      last_seq = ack.seq_no;
      ++received;
      if (last_seq == kTotal) break;
    } else if (writer_done.load(std::memory_order_acquire) && reader.last_read_seq() >= kTotal) {
      break;
    } else {
      std::this_thread::yield();
    }
  }
  pub_thread.join();
  CHECK(received > 0 && last_seq == kTotal);
  reader.close();
  writer.close();
}

// ----------------------------------------------------------------------------
// T21: MarketMakerBot PostOnly Anti-Crossing Clamp & LUNA $1.00 Ladder Depth
// ----------------------------------------------------------------------------
void T21_MarketMakerPostOnlyClampAndLunaLowPrice() {
  MMConfig cfg{};
  cfg.account_id = 10;
  cfg.base_spread_bps_x100 = 200;
  cfg.level_step_bps_x100 = 180;
  cfg.num_levels = 8;
  cfg.base_level_qty = 10'000;
  MarketMakerBot mm(cfg);

  // 1. Stale 3rd-party crossing GTC bid at $10,500 while ref_mid = $10,000:
  //    MM asks MUST clamp >= snap.best_bid + 1 so ZERO PostOnlyWouldCross rejects occur!
  BookL2Snapshot snap{};
  snap.sim_ts_ns = 1'000'000'000ULL;
  snap.last_trade_price = 1'000'000;
  snap.mark_price = 1'000'000;
  snap.mid_price = 1'000'000;
  snap.best_bid = 1'050'000;
  snap.best_ask = 1'051'000;

  std::vector<NewOrderReq> orders;
  mm.on_book_snapshot(
      snap, [](const BatchCancelReq&) {}, [&](const NewOrderReq& o) { orders.push_back(o); });
  CHECK(!orders.empty());
  for (const auto& o : orders) {
    if (o.side == Side::Buy) CHECK(o.price < snap.best_ask);
    if (o.side == Side::Sell) CHECK(o.price > snap.best_bid);
  }

  // 2. LUNA $1.00 (100 ticks): 1-tick trade bounce MUST NOT trigger PullAll,
  //    ladder levels MUST have distinct ticks, and lot size scales up for dollar depth!
  MarketMakerBot mm_luna(cfg);
  for (int i = 0; i < 20; ++i) {
    TradeEvent te{};
    te.price = (i % 2 == 0) ? 100 : 101; // 1-tick bounce at $1.00
    mm_luna.on_trade(te);
  }
  BookL2Snapshot luna_snap{};
  luna_snap.sim_ts_ns = 2'000'000'000ULL;
  luna_snap.last_trade_price = 100;
  luna_snap.mark_price = 100;
  luna_snap.mid_price = 100;
  luna_snap.best_bid = 99;
  luna_snap.best_ask = 101;
  orders.clear();
  mm_luna.on_book_snapshot(
      luna_snap, [](const BatchCancelReq&) {}, [&](const NewOrderReq& o) { orders.push_back(o); });
  CHECK(mm_luna.effective_regime() == MMRegimeMode::Normal);
  CHECK(mm_luna.toxicity_pull_count() == 0);

  std::vector<PriceTick> ask_prices;
  for (const auto& o : orders) {
    if (o.side == Side::Sell) {
      ask_prices.push_back(o.price);
      CHECK(o.qty > cfg.base_level_qty); // Notional scaling active at $1.00!
    }
  }
  CHECK(ask_prices.size() == 8);
  for (size_t i = 1; i < ask_prices.size(); ++i) {
    CHECK(ask_prices[i] > ask_prices[i - 1]); // Strictly distinct price ticks!
  }
}

// ----------------------------------------------------------------------------
// T22: MarketMakerBot Scheme B Vol Scaling, Fractional Unwind & Params Guard
// ----------------------------------------------------------------------------
void T22_MarketMakerSchemeBVolScalingAndFractionalUnwind() {
  MMConfig cfg{};
  cfg.account_id = 10;
  cfg.inventory_skew_gamma_ppm = 150'000;
  cfg.depth_scale_ppm = kRateScale;
  MarketMakerBot mm(cfg);

  // 1. 5-minute historical bar range of 500 bps (5% crash bar) -> DefensiveWiden, NOT PullAll!
  SetExternalIndexReq ext{};
  ext.index_price = 800'000;
  ext.anchor_weight_ppm = 850'000;
  ext.volatility_bps = 500;
  ext.mode_flags = 0x03;
  mm.on_external_index(ext);

  BookL2Snapshot snap{};
  snap.sim_ts_ns = 1'000'000'000ULL;
  snap.last_trade_price = 805'000;
  snap.mark_price = 802'000;
  snap.mid_price = 802'000;
  snap.best_bid = 801'500;
  snap.best_ask = 802'500;

  size_t quoted = 0;
  mm.on_book_snapshot(
      snap, [](const BatchCancelReq&) {}, [&](const NewOrderReq&) { ++quoted; });
  CHECK(mm.effective_regime() == MMRegimeMode::DefensiveWiden);
  CHECK(mm.toxicity_pull_count() == 0);
  CHECK(quoted > 0);

  // 2. Partial UpdateMMParamsReq with 0 gamma & 0 depth_scale_ppm MUST preserve prior values!
  UpdateMMParamsReq upd{};
  upd.account_id = 10;
  upd.regime_mode = MMRegimeMode::AggressiveUnwind;
  upd.inventory_skew_gamma_ppm = 0;
  upd.depth_scale_ppm = 0;
  mm.on_params_update(upd);
  CHECK(mm.config().inventory_skew_gamma_ppm == 150'000);
  CHECK(mm.config().depth_scale_ppm == kRateScale);

  // 3. AggressiveUnwind on fractional 0.300 lot position MUST clamp qty == 300 (<= abs_pos)!
  mm.set_position_qty(300);
  NewOrderReq unwind_ord{};
  bool got_unwind = false;
  snap.sim_ts_ns = 2'000'000'000ULL;
  mm.on_book_snapshot(
      snap,
      [](const BatchCancelReq&) {},
      [&](const NewOrderReq& o) {
        unwind_ord = o;
        got_unwind = true;
      });
  CHECK(got_unwind);
  CHECK(unwind_ord.qty == 300);
  CHECK(unwind_ord.side == Side::Sell);
}

// ----------------------------------------------------------------------------
// T23: HawkesFlowBot Self-Excitation Under Heavy External Flow (No Starvation)
// ----------------------------------------------------------------------------
void T23_HawkesSelfExcitationUnderHeavyFlow() {
  HawkesConfig cfg{};
  cfg.account_id = 20;
  cfg.base_rate_hz = 4.0;
  cfg.excitation_alpha = 2.0;
  cfg.decay_beta = 3.0;
  cfg.rng_seed = 42;

  HawkesFlowBot calm_bot(cfg);
  HawkesFlowBot busy_bot(cfg);

  BookL2Snapshot snap{};
  snap.best_bid = 999'900;
  snap.best_ask = 1'000'100;
  snap.mid_price = 1'000'000;

  uint32_t calm_fires = 0;
  uint32_t busy_fires = 0;
  for (uint64_t step = 1; step <= 200; ++step) {
    const SimTimeNs ts = step * 30'000'000ULL; // 30ms snapshots (6s total)
    // Heavy external trades arrive right BEFORE every snapshot on busy_bot!
    busy_bot.on_external_trade(ts - 1'000'000ULL);
    busy_bot.on_external_trade(ts - 500'000ULL);
    if (calm_bot.step(ts, snap, [](const NewOrderReq&) {})) ++calm_fires;
    if (busy_bot.step(ts, snap, [](const NewOrderReq&) {})) ++busy_fires;
  }
  // Excited flow MUST fire MORE often than calm baseline (old bug starved busy_bot to near-0!)
  CHECK(busy_fires > calm_fires);
  CHECK(busy_fires >= 40);
}

// ----------------------------------------------------------------------------
// T24: MeanReversionBot Fork Anchor Sync & One-Sided Scheme B Arbitrage
// ----------------------------------------------------------------------------
void T24_MeanReversionForkAnchorAndOneSidedArb() {
  MeanReversionConfig cfg{};
  cfg.account_id = 21;
  cfg.order_qty = 10'000;
  MeanReversionBot bot(cfg);

  // 1. Seed calm anchor at $10,000, then enter Scheme B crashing to $2,500
  BookL2Snapshot s0{};
  s0.mid_price = 1'000'000;
  s0.best_bid = 999'900;
  s0.best_ask = 1'000'100;
  bot.step(100'000'000ULL, s0, [](const NewOrderReq&) {});

  SetExternalIndexReq ext{};
  ext.index_price = 250'000; // $2,500
  ext.anchor_weight_ppm = 850'000;
  ext.mode_flags = 0x03;
  bot.on_external_index(ext);

  // One-sided book with stale bid at $3,000 (best_ask == 0): arb MUST still sell to clear stale bid!
  BookL2Snapshot one_sided{};
  one_sided.best_bid = 300'000;
  one_sided.best_ask = 0;
  one_sided.mid_price = 300'000;
  one_sided.last_trade_price = 300'000;
  NewOrderReq arb_ord{};
  bool fired = bot.step(300'000'000ULL, one_sided, [&](const NewOrderReq& o) { arb_ord = o; });
  CHECK(fired);
  CHECK(arb_ord.side == Side::Sell);

  // 2. Detach/Fork at $2,500: anchor_px_ MUST equal ~$2,500 (NOT stale $10,000!),
  //    so calm snapshots around $2,500 MUST NOT fire a fake mean-reversion buy pump!
  SetExternalIndexReq detach{};
  detach.index_price = 0;
  detach.anchor_weight_ppm = 0;
  detach.mode_flags = 0;
  bot.on_external_index(detach);

  BookL2Snapshot post_fork{};
  post_fork.best_bid = 249'900;
  post_fork.best_ask = 250'100;
  post_fork.mid_price = 250'000;
  bool fake_buy = bot.step(1'000'000'000ULL, post_fork, [](const NewOrderReq&) {});
  CHECK(!fake_buy);
}

// ----------------------------------------------------------------------------
// T25: Upgraded MM Avellaneda-Stoikov Skew, Vol Spread, Trim & Cancel-Only Guardrail
// ----------------------------------------------------------------------------
void T25_MarketMakerUpgradeAndCancelOnlyGuardrail() {
  MMConfig cfg{};
  cfg.account_id = 10;
  cfg.base_spread_bps_x100 = 480;         // 4.8 bps
  cfg.inventory_skew_gamma_ppm = 250'000; // gamma = 0.25
  cfg.level_step_bps_x100 = 200;
  cfg.num_levels = 8;
  cfg.base_level_qty = 35'000;
  cfg.max_inventory_qty = 400'000;        // 400 lots soft cap
  cfg.enable_emergency_rebalance = true;
  cfg.rebalance_cooldown_ns = 3'000'000'000ULL;
  MarketMakerBot mm(cfg);

  BookL2Snapshot snap{};
  snap.sim_ts_ns = 1'000'000'000ULL;
  snap.last_trade_price = 1'000'000;
  snap.mark_price = 1'000'000;
  snap.mid_price = 1'000'000;
  snap.best_bid = 995'000;
  snap.best_ask = 1'005'000;
  snap.spread_bps_x100 = 10'000; // 100 bps wide test book so PostOnly clamp doesn't mask skew

  auto collect_quotes = [&](const BookL2Snapshot& s) {
    std::vector<NewOrderReq> out;
    mm.on_book_snapshot(s, [](const BatchCancelReq&) {}, [&](const NewOrderReq& o) { out.push_back(o); });
    return out;
  };

  // 1. Flat baseline quotes
  auto flat_orders = collect_quotes(snap);
  PriceTick flat_bid = 0, flat_ask = 0;
  QtyLot flat_bid_qty = 0, flat_ask_qty = 0;
  for (const auto& o : flat_orders) {
    if (o.order_type == OrderType::Limit && o.side == Side::Buy && o.price > flat_bid) {
      flat_bid = o.price;
      flat_bid_qty = o.qty;
    }
    if (o.order_type == OrderType::Limit && o.side == Side::Sell && (flat_ask == 0 || o.price < flat_ask)) {
      flat_ask = o.price;
      flat_ask_qty = o.qty;
    }
  }
  CHECK(flat_bid > 0 && flat_ask > flat_bid);

  // 2. Heavy short (-400 lots = -soft_cap): non-crossing endogenous skew shifts bid UP toward
  //    ref_mid WITHOUT crossing ref_mid (eliminating conveyor-belt runaway), strongly retreats
  //    ask UP (+>10 bps), shrinks ask size, and boosts bid size to passively attract offsetting sells!
  mm.set_position_qty(-400'000);
  snap.sim_ts_ns = 2'000'000'000ULL;
  auto short_orders = collect_quotes(snap);
  PriceTick short_bid = 0, short_ask = 0;
  QtyLot short_bid_qty = 0, short_ask_qty = 0;
  for (const auto& o : short_orders) {
    if (o.order_type == OrderType::Limit && o.side == Side::Buy && o.price > short_bid) {
      short_bid = o.price;
      short_bid_qty = o.qty;
    }
    if (o.order_type == OrderType::Limit && o.side == Side::Sell && (short_ask == 0 || o.price < short_ask)) {
      short_ask = o.price;
      short_ask_qty = o.qty;
    }
  }
  CHECK(short_bid >= flat_bid + 100);  // Shifted up >= 1.0 bps toward ref_mid
  CHECK(short_bid < 1'000'000);        // Strictly non-crossing: NEVER above ref_mid!
  CHECK(short_ask > flat_ask + 1'000); // Inventory-increasing ask retreats sharply (>10 bps)
  CHECK(short_ask_qty < flat_ask_qty);
  CHECK(short_bid_qty > flat_bid_qty);
  CHECK(mm.sla().passed());

  // 3. Volatility-adaptive spread: choppy 15 bps returns widen spread smoothly in Normal regime
  mm.set_position_qty(0);
  for (int i = 0; i < 20; ++i) {
    TradeEvent te{};
    te.price = (i % 2 == 0) ? 1'000'000 : 1'001'500; // 15 bps bounce
    mm.on_trade(te);
  }
  snap.sim_ts_ns = 3'000'000'000ULL;
  auto vol_orders = collect_quotes(snap);
  PriceTick vol_bid = 0, vol_ask = 0;
  for (const auto& o : vol_orders) {
    if (o.order_type == OrderType::Limit && o.side == Side::Buy && o.price > vol_bid) vol_bid = o.price;
    if (o.order_type == OrderType::Limit && o.side == Side::Sell && (vol_ask == 0 || o.price < vol_ask)) vol_ask = o.price;
  }
  CHECK((vol_ask - vol_bid) > (flat_ask - flat_bid));

  // 4. Emergency rebalance NEVER dumps into wide vacuum (50 bps), DOES gently trim into tight book (8 bps)
  mm.set_position_qty(-900'000); // > 2 * soft_cap
  snap.sim_ts_ns = 4'000'000'000ULL;
  snap.best_bid = 997'500;
  snap.best_ask = 1'002'500;
  snap.spread_bps_x100 = 5'000; // 50 bps wide -> MUST NOT emit market trim!
  snap.ask_levels_count = 1;
  snap.asks[0] = PriceLevelSnapshot{1'002'500, 200'000};
  auto vac_orders = collect_quotes(snap);
  bool saw_trim_in_vacuum = false;
  for (const auto& o : vac_orders) {
    if (o.order_type == OrderType::Market) saw_trim_in_vacuum = true;
  }
  CHECK(!saw_trim_in_vacuum);

  snap.sim_ts_ns = 5'000'000'000ULL;
  snap.best_bid = 999'600;
  snap.best_ask = 1'000'400;
  snap.spread_bps_x100 = 800; // 8 bps healthy tight book -> gentle ReduceOnly buy trim!
  auto healthy_orders = collect_quotes(snap);
  int trim_cnt = 0;
  QtyLot trim_qty = 0;
  for (const auto& o : healthy_orders) {
    if (o.order_type == OrderType::Market) {
      ++trim_cnt;
      trim_qty = o.qty;
      CHECK(o.side == Side::Buy);
      CHECK((o.flags & static_cast<uint8_t>(OrderFlags::ReduceOnly)) != 0);
    }
  }
  CHECK(trim_cnt == 1);
  CHECK(trim_qty > 0 && trim_qty <= 50'000); // Capped <= 25% of opp depth (200k / 4)

  // Cooldown prevents re-firing 500ms later
  snap.sim_ts_ns = 5'500'000'000ULL;
  auto cd_orders = collect_quotes(snap);
  for (const auto& o : cd_orders) {
    CHECK(o.order_type != OrderType::Market);
  }

  // 5. Cancel-only guardrail (exit_ratio_ppm == 0) cancels resting orders with ZERO market liquidation
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  std::vector<GuardrailTriggeredEvent> gr_evs;
  seq.set_event_sink(
      [](void* ctx, const EgressEvent& ev) noexcept {
        if (ev.msg_type == MsgType::GuardrailTriggeredEvent) {
          GuardrailTriggeredEvent g{};
          std::memcpy(&g, ev.payload, sizeof(g));
          static_cast<std::vector<GuardrailTriggeredEvent>*>(ctx)->push_back(g);
        }
      },
      &gr_evs);

  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(10, 30'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(20, 10'000'000, 5));
  // Open +20 lot long on acct 10 + rest a passive bid below the upcoming crash price
  exec_pod(seq, MsgType::NewOrderReq, make_limit(20, Side::Sell, 1'000'000, 20'000));
  exec_pod(seq, MsgType::NewOrderReq, make_market(10, Side::Buy, 20'000));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(10, Side::Buy, 970'000, 10'000));
  CHECK(seq.risk().account(10).position_qty == 20'000);

  SetGuardrailReq gr{};
  gr.account_id = 10;
  gr.enabled = 1;
  gr.cancel_open_on_trip = 1;
  gr.stop_loss_tick = 990'000;
  gr.exit_ratio_ppm = 0; // Cancel-only!
  exec_pod(seq, MsgType::SetGuardrailReq, gr);

  // Push mark below 990,000 via another pair trade
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(21, 10'000'000, 5));
  exec_pod(seq, MsgType::NewOrderReq, make_limit(21, Side::Buy, 980'000, 10'000));
  exec_pod(seq, MsgType::NewOrderReq, make_market(20, Side::Sell, 10'000));
  for (int i = 0; i < 6; ++i) {
    exec_pod(seq, MsgType::NewOrderReq, make_limit(21, Side::Buy, 980'000, 1'000));
    exec_pod(seq, MsgType::NewOrderReq, make_market(20, Side::Sell, 1'000));
  }
  CHECK(!gr_evs.empty());
  CHECK(gr_evs[0].account_id == 10);
  CHECK(gr_evs[0].exec_qty == 0);          // ZERO market exit!
  CHECK(gr_evs[0].canceled_orders >= 1);   // Resting quote canceled!
  CHECK(seq.risk().account(10).position_qty == 20'000);
}

// ----------------------------------------------------------------------------
// T26: Hawkes Notional-USD Cap (ReduceOnly) & Background Pool Auto-Respawn
// ----------------------------------------------------------------------------
void T26_HawkesNotionalCapAndPoolRespawn() {
  HawkesConfig cfg{};
  cfg.account_id = 20;
  cfg.base_rate_hz = 20.0;
  cfg.soft_notional_usd = 4'000'000.0;
  cfg.hard_notional_usd = 8'000'000.0;
  cfg.rng_seed = 777;
  HawkesFlowBot hk(cfg);

  // At $25,000 (2.5x rally), -400 lots = -$10M notional (> $8M hard cap) ->
  // EVERY fired order MUST be ReduceOnly Buy (flattening short, NEVER digging deeper!)
  hk.set_position_qty(-400'000);
  BookL2Snapshot snap{};
  snap.best_bid = 2'499'500;
  snap.best_ask = 2'500'500;
  snap.mid_price = 2'500'000;
  snap.mark_price = 2'500'000; // $25,000

  uint32_t fired = 0;
  for (uint64_t i = 1; i <= 80; ++i) {
    NewOrderReq ord{};
    if (hk.step(i * 50'000'000ULL, snap, [&](const NewOrderReq& o) { ord = o; })) {
      ++fired;
      CHECK(ord.side == Side::Buy);
      CHECK((ord.flags & static_cast<uint8_t>(OrderFlags::ReduceOnly)) != 0);
      CHECK(ord.qty > 0 && ord.qty <= 400'000);
    }
  }
  CHECK(fired >= 10);

  // Trade fill immediately updates local position without waiting for AccountStateEvent
  TradeEvent te{};
  te.taker_acct = 20;
  te.aggressor_side = Side::Buy;
  te.qty = 50'000;
  hk.on_trade(te);
  CHECK(hk.position_qty() == -350'000);

  // Verify Sequencer cleanly revives an eliminated BotFlow account upon re-registration
  Sequencer seq(ExchangeConfig::for_profile(EngineProfile::Theatre));
  AccountStateEvent last_ae{};
  seq.set_event_sink(
      [](void* ctx, const EgressEvent& ev) noexcept {
        if (ev.msg_type == MsgType::AccountStateEvent) {
          AccountStateEvent a{};
          std::memcpy(&a, ev.payload, sizeof(a));
          if (a.account_id == 20) *static_cast<AccountStateEvent*>(ctx) = a;
        }
      },
      &last_ae);

  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(10, 50'000'000, 5));
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(20, 100'000, 10)); // tiny margin to force liq
  exec_pod(seq, MsgType::NewOrderReq, make_limit(10, Side::Buy, 1'000'000, 100'000));
  exec_pod(seq, MsgType::NewOrderReq, make_market(20, Side::Sell, 80'000)); // -80 lots short @ $10k
  // Rally price to $12,000 -> liquidates acct 20!
  for (int i = 0; i < 12; ++i) {
    exec_pod(seq, MsgType::NewOrderReq, make_limit(10, Side::Sell, 1'200'000, 5'000));
    exec_pod(seq, MsgType::NewOrderReq, make_market(10, Side::Buy, 0)); // no-op
    exec_pod(seq, MsgType::RegisterAccountReq, make_acct(21, 50'000'000, 5));
    exec_pod(seq, MsgType::NewOrderReq, make_market(21, Side::Buy, 5'000));
  }
  CHECK(seq.risk().account(20).is_eliminated);
  hk.on_account_state(last_ae);
  CHECK(hk.is_eliminated());

  // Re-register acct 20 ("new retail cohort enters") -> clears elimination & resumes trading!
  exec_pod(seq, MsgType::RegisterAccountReq, make_acct(20, 100'000'000, 5));
  CHECK(!seq.risk().account(20).is_eliminated);
  CHECK(seq.risk().account(20).wallet_balance == 100'000'000LL * kQuoteScale);
  hk.on_account_state(last_ae);
  CHECK(!hk.is_eliminated());
  CHECK(hk.position_qty() == 0);
}

// ----------------------------------------------------------------------------
// T27: High-Price Symmetric Notional Scaling, Margin-Aware Quoting & Safe Unwind
// ----------------------------------------------------------------------------
void T27_HighPriceMarginQuotingAndVacuumSafeUnwind() {
  MMConfig cfg{};
  cfg.account_id = 10;
  cfg.base_spread_bps_x100 = 480;
  cfg.inventory_skew_gamma_ppm = 250'000;
  cfg.level_step_bps_x100 = 200;
  cfg.num_levels = 8;
  cfg.base_level_qty = 24'000;
  cfg.max_inventory_qty = 400'000;
  cfg.imr_ppm = 200'000; // 5x leverage
  MarketMakerBot mm(cfg);

  auto collect = [&](const BookL2Snapshot& s) {
    std::vector<NewOrderReq> out;
    mm.on_book_snapshot(s, [](const BatchCancelReq&) {}, [&](const NewOrderReq& o) { out.push_back(o); });
    return out;
  };

  // 1. High-price symmetric notional scaling: at $52,382 (5.24x rally), total quoted lots MUST shrink ~5x!
  BookL2Snapshot snap10k{};
  snap10k.sim_ts_ns = 1'000'000'000ULL;
  snap10k.last_trade_price = 1'000'000;
  snap10k.mark_price = 1'000'000;
  snap10k.mid_price = 1'000'000;
  auto q10k = collect(snap10k);
  QtyLot sum_bid_10k = 0;
  for (const auto& o : q10k) {
    if (o.side == Side::Buy) sum_bid_10k += o.qty;
  }

  // Use a fresh MM instance settled at $52,382 (avoids a synthetic +424% single-tick vol spike!)
  MarketMakerBot mm52k(cfg);
  auto collect52k = [&](const BookL2Snapshot& s) {
    std::vector<NewOrderReq> out;
    mm52k.on_book_snapshot(s, [](const BatchCancelReq&) {}, [&](const NewOrderReq& o) { out.push_back(o); });
    return out;
  };
  BookL2Snapshot snap52k{};
  snap52k.sim_ts_ns = 2'000'000'000ULL;
  snap52k.last_trade_price = 5'238'200; // $52,382
  snap52k.mark_price = 5'238'200;
  snap52k.mid_price = 5'238'200;
  auto q52k = collect52k(snap52k);
  QtyLot sum_bid_52k = 0;
  for (const auto& o : q52k) {
    if (o.side == Side::Buy) sum_bid_52k += o.qty;
  }
  CHECK(sum_bid_10k > 0 && sum_bid_52k > 0);
  CHECK(sum_bid_52k < sum_bid_10k / 4); // Must scale down ~5.2x instead of clamping at 1.0!

  // 2. Equity/free-margin-aware quoting under 90% drawdown at $52,382 (exact live incident reproduction!):
  //    wallet=$2.96M, uPnL=-$93k (equity=$2.87M), pos=+241.893 lots ($12.67M notional @ 5x -> $2.53M IM used!).
  //    EVERY emitted quote MUST pass RiskEngine::check_new_order with ZERO InsufficientMargin rejections!
  RiskEngine risk(ExchangeConfig::for_profile(EngineProfile::Theatre));
  RegisterAccountReq reg{};
  reg.account_id = 10;
  reg.initial_balance = 2'963'815LL * kQuoteScale;
  reg.max_leverage = 5;
  reg.mmr_ppm = 10'000;
  reg.maker_fee_ppm = -50;
  reg.taker_fee_ppm = 400;
  CHECK(risk.register_account(reg));
  Account& a = risk.account(10);
  a.position_qty = 241'893; // +241.893 lots long
  a.entry_notional = calc_notional(5'276'882, a.position_qty); // avg entry ~$52,768.82 -> uPnL ~-$93k

  AccountStateEvent ae{};
  ae.account_id = 10;
  ae.position_qty = a.position_qty;
  ae.wallet_balance = a.wallet_balance;
  ae.unrealized_pnl = risk.unrealized_pnl(a, 5'238'200);
  ae.is_eliminated = 0;
  mm52k.on_account_state(ae);

  snap52k.sim_ts_ns = 3'000'000'000ULL;
  auto constrained = collect52k(snap52k);
  size_t ok_bids = 0, ok_asks = 0, rej_cnt = 0;
  for (const auto& o : constrained) {
    const RejectReason r = risk.check_new_order(o, 5'238'200, o.price);
    if (r == RejectReason::None) {
      risk.on_order_rested(o.account_id, o.side, o.price, o.qty);
      if (o.side == Side::Buy) ++ok_bids;
      else ++ok_asks;
    } else {
      ++rej_cnt;
    }
  }
  CHECK(rej_cnt == 0);
  CHECK(ok_asks >= 4); // Strictly-reducing passive asks MUST land on book to unwind long!
  CHECK(ok_bids + ok_asks >= 4);

  // 3. Vacuum-safe AggressiveUnwind: on an EMPTY book (best_bid=0, best_ask=0), AggressiveUnwind
  //    MUST fall through to passive Limit quoting instead of leaving a dead 0/0 book!
  UpdateMMParamsReq uw{};
  uw.account_id = 10;
  uw.regime_mode = MMRegimeMode::AggressiveUnwind;
  mm52k.on_params_update(uw);

  BookL2Snapshot empty_snap{};
  empty_snap.sim_ts_ns = 4'000'000'000ULL;
  empty_snap.last_trade_price = 5'238'200;
  empty_snap.mark_price = 5'238'200;
  empty_snap.best_bid = 0;
  empty_snap.best_ask = 0;
  auto uw_empty_orders = collect52k(empty_snap);
  size_t passive_limits = 0;
  for (const auto& o : uw_empty_orders) {
    if (o.order_type == OrderType::Limit && o.tif == TimeInForce::PostOnly) ++passive_limits;
  }
  CHECK(passive_limits >= 4);
}

// ----------------------------------------------------------------------------
// T28: Elastic Fair-Mid Wicks, Strictly Non-Crossing Skew & Hawkes Burst Sweeps
// ----------------------------------------------------------------------------
void T28_ElasticFairMidWicksAndZeroConveyorBelt() {
  auto best_quotes = [](MarketMakerBot& bot, const BookL2Snapshot& s) {
    PriceTick bid = 0, ask = 0;
    bot.on_book_snapshot(
        s,
        [](const BatchCancelReq&) {},
        [&](const NewOrderReq& o) {
          if (o.order_type != OrderType::Limit) return;
          if (o.side == Side::Buy && o.price > bid) bid = o.price;
          if (o.side == Side::Sell && (ask == 0 || o.price < ask)) ask = o.price;
        });
    return std::pair<PriceTick, PriceTick>{bid, ask};
  };

  // 1. Opposite extreme inventories on MM-1 (+400 long) & MM-2 (-400 short) MUST NEVER cross
  //    ref_mid or collide into a 0.00 bps ($0.01) locked spread!
  MMConfig c1{};
  c1.account_id = 10;
  c1.base_spread_bps_x100 = 560;
  c1.inventory_skew_gamma_ppm = 350'000;
  c1.max_inventory_qty = 400'000;
  MarketMakerBot mm1(c1);
  mm1.set_position_qty(400'000); // heavy long

  MMConfig c2{};
  c2.account_id = 11;
  c2.base_spread_bps_x100 = 900;
  c2.inventory_skew_gamma_ppm = 300'000;
  c2.max_inventory_qty = 400'000;
  MarketMakerBot mm2(c2);
  mm2.set_position_qty(-400'000); // heavy short

  BookL2Snapshot s{};
  s.sim_ts_ns = 1'000'000'000ULL;
  s.last_trade_price = 1'000'000;
  s.mark_price = 1'000'000;
  s.mid_price = 1'000'000;
  s.best_bid = 995'000;
  s.best_ask = 1'005'000;

  auto [b1, a1] = best_quotes(mm1, s);
  auto [b2, a2] = best_quotes(mm2, s);
  CHECK(b1 > 0 && a1 > 1'000'000); // Heavy long MM-1 NEVER crosses ask below ref_mid!
  CHECK(b2 > 0 && b2 < 1'000'000); // Heavy short MM-2 NEVER crosses bid above ref_mid!
  const PriceTick combined_bid = std::max(b1, b2);
  const PriceTick combined_ask = std::min(a1, a2);
  CHECK(combined_ask > combined_bid);
  CHECK(combined_ask - combined_bid >= 150); // >= 1.5 bps healthy non-colliding spread!

  // 2. Elastic fair-mid EMA: a +30 bps buyer sweep snaps back partway so ask lands STRICTLY BELOW
  //    the sweep tip (creating authentic upper shadow wicks instead of marubozu teleporting!)
  MMConfig ce{};
  ce.account_id = 12;
  ce.base_spread_bps_x100 = 560;
  ce.quote_refresh_ns = 100'000'000ULL;
  MarketMakerBot mme(ce);

  auto [init_b, init_a] = best_quotes(mme, s);
  CHECK(init_b < 1'000'000 && init_a > 1'000'000);

  s.sim_ts_ns = 1'200'000'000ULL;
  s.last_trade_price = 1'003'000; // +30 bps sweep
  s.mark_price = 1'003'000;
  s.best_bid = 995'000;
  s.best_ask = 1'008'000;
  auto [sw_b, sw_a] = best_quotes(mme, s);
  const PriceTick sw_mid = (sw_b + sw_a) / 2;
  CHECK(sw_mid > 1'000'300 && sw_mid < 1'001'500); // Elastic ~28% pull, < 50% of sweep!
  CHECK(sw_a < 1'003'000);                         // Quotes snap back below sweep tip -> upper wick!

  // 3. Genuine -100 bps shock adapts faster via ramped EMA alpha so quotes don't go dangerously stale
  s.sim_ts_ns = 1'400'000'000ULL;
  s.last_trade_price = 990'000;
  s.mark_price = 990'000;
  s.best_bid = 985'000;
  s.best_ask = 998'000;
  auto [sh_b, sh_a] = best_quotes(mme, s);
  const PriceTick sh_mid = (sh_b + sh_a) / 2;
  CHECK(sh_mid < 996'500);

  // 4. Hawkes retail flow emits occasional fat-tail micro-sweep bursts in calm endogenous flow
  HawkesConfig fc{};
  fc.account_id = 30;
  fc.rng_seed = 42;
  fc.base_rate_hz = 12.0;
  HawkesFlowBot hawkes(fc);
  BookL2Snapshot hs{};
  hs.last_trade_price = 1'000'000;
  hs.mark_price = 1'000'000;
  hs.mid_price = 1'000'000;
  hs.best_bid = 999'700;
  hs.best_ask = 1'000'300;
  std::vector<QtyLot> qtys;
  for (int i = 1; i <= 500; ++i) {
    hs.sim_ts_ns = static_cast<uint64_t>(i) * 100'000'000ULL;
    hawkes.step(hs.sim_ts_ns, hs, [&](const NewOrderReq& o) { qtys.push_back(o.qty); });
  }
  CHECK(qtys.size() >= 40);
  std::sort(qtys.begin(), qtys.end());
  const QtyLot median_q = qtys[qtys.size() / 2];
  const QtyLot max_q = qtys.back();
  CHECK(max_q >= median_q * 2); // Fat-tail burst sweep present for authentic candle wicks!

  // 5. De-biased fair_ema_ invariant: a heavy-short MM with an asymmetrically retreated ask MUST NOT
  //    drift upward into a 100s self-propelled pendulum when hit by a fair 50/50 buy/sell flow!
  MMConfig cdb{};
  cdb.account_id = 13;
  cdb.base_spread_bps_x100 = 200;
  cdb.inventory_skew_gamma_ppm = 250'000;
  cdb.max_inventory_qty = 400'000;
  cdb.quote_refresh_ns = 100'000'000ULL;
  MarketMakerBot mmdb(cdb);
  mmdb.set_position_qty(-400'000); // heavy short -> asks retreat strongly
  BookL2Snapshot sd{};
  sd.sim_ts_ns = 1'000'000'000ULL;
  sd.last_trade_price = 1'000'000;
  sd.mark_price = 1'000'000;
  sd.mid_price = 1'000'000;
  sd.best_bid = 995'000;
  sd.best_ask = 1'005'000;
  auto [db0, da0] = best_quotes(mmdb, sd);
  CHECK(da0 - 1'000'000 > 1'000'000 - db0 + 500); // Strongly asymmetric book
  for (int i = 1; i <= 20; ++i) {
    sd.sim_ts_ns = 1'000'000'000ULL + static_cast<uint64_t>(i) * 150'000'000ULL;
    // Alternate 50/50 sells at MM's own bid and buys at MM's own retreated ask
    sd.last_trade_price = (i % 2 == 1) ? da0 : db0;
    sd.mark_price = sd.last_trade_price;
    auto [bi, ai] = best_quotes(mmdb, sd);
    db0 = bi;
    da0 = ai;
  }
  // Without de-biasing, 10 alternating pairs drifted +100 bps (+10,000 ticks); de-biased stays < 10 bps!
  CHECK(db0 > 998'500 && db0 < 1'001'000);

  // 6. MeanReversionBot passive S/R limit walls post PostOnly-safe shelves on both sides
  MeanReversionBot mrb(MeanReversionConfig{});
  std::vector<NewOrderReq> wall_orders;
  size_t wall_cancels = 0;
  BookL2Snapshot ws{};
  ws.sim_ts_ns = 5'000'000'000ULL;
  ws.mid_price = 1'000'000;
  ws.best_bid = 999'850;
  ws.best_ask = 1'000'150;
  ws.ofi_ppm = 100'000;
  mrb.step_passive_walls(
      ws.sim_ts_ns,
      ws,
      [&](const BatchCancelReq&) { ++wall_cancels; },
      [&](const NewOrderReq& o) { wall_orders.push_back(o); });
  CHECK(wall_cancels == 1);
  CHECK(wall_orders.size() == 4);
  for (const auto& o : wall_orders) {
    CHECK(o.tif == TimeInForce::PostOnly);
    if (o.side == Side::Buy) CHECK(o.price < ws.best_ask);
    if (o.side == Side::Sell) CHECK(o.price > ws.best_bid);
  }
}

} // namespace

int main() {
  std::cout << "=== SwanPit Phase 1 C++20 Test Suite ===\n";
  RUN_TEST(T1_FixedPointMath);
  RUN_TEST(T2_OrderPoolAndIndex);
  RUN_TEST(T3_L3PriceTimePriorityAndTIF);
  RUN_TEST(T4_ExtremeOverflowPrices);
  RUN_TEST(T5_SelfTradePreventionCancelResting);
  RUN_TEST(T6_PerpetualMarginFeesAndLiqPrice);
  RUN_TEST(T7_Markout1s5s15sTelemetry);
  RUN_TEST(T8_ZeroAllocHotPath);
  RUN_TEST(T9_StandingGuardrailsMicrosecond);
  RUN_TEST(T10_ElasticBarrierClock);
  RUN_TEST(T11_FlashCrashCascadeWithMMAndBackstop);
  RUN_TEST(T12_MMControlPlaneHotUpdateAndSentiment);
  RUN_TEST(T13_DeterministicSwanReplayBitForBit);
  RUN_TEST(T14_RealIpcUdsAndShmGateway);
  RUN_TEST(T15_MarginBypassDefenses);
  RUN_TEST(T16_AccountRegistrationAndLiqPriceExactness);
  RUN_TEST(T17_ShortLiquidationAndExternalIndexGuardrail);
  RUN_TEST(T18_PartialFillPoolExhaustedAndModifyCancelAck);
  RUN_TEST(T19_Sub1xBusySpinClockAndHighAccountIds);
  RUN_TEST(T20_ShmTruncatedReaderSafeAndAtomicSeqlock);
  RUN_TEST(T21_MarketMakerPostOnlyClampAndLunaLowPrice);
  RUN_TEST(T22_MarketMakerSchemeBVolScalingAndFractionalUnwind);
  RUN_TEST(T23_HawkesSelfExcitationUnderHeavyFlow);
  RUN_TEST(T24_MeanReversionForkAnchorAndOneSidedArb);
  RUN_TEST(T25_MarketMakerUpgradeAndCancelOnlyGuardrail);
  RUN_TEST(T26_HawkesNotionalCapAndPoolRespawn);
  RUN_TEST(T27_HighPriceMarginQuotingAndVacuumSafeUnwind);
  RUN_TEST(T28_ElasticFairMidWicksAndZeroConveyorBelt);

  std::cout << "=== Summary: " << (g_tests_run - g_tests_failed) << "/" << g_tests_run
            << " passed ===\n";
  return g_tests_failed == 0 ? 0 : 1;
}
