#pragma once

#include "journal.hpp"
#include "order_book.hpp"
#include "risk_engine.hpp"
#include "spsc_ring.hpp"
#include "telemetry.hpp"
#include "types.hpp"

#include <algorithm>
#include <cstdint>
#include <cstring>

namespace swanpit {

// ============================================================================
// Sequencer Envelopes (Zero-Alloc Fixed POD Frames)
// ============================================================================

struct IngressCommand {
  MsgType msg_type = MsgType::NewOrderReq;
  uint32_t payload_len = 0;
  SimTimeNs replay_ts_ns = 0; // Non-zero only in DeterministicReplay mode
  uint8_t payload[kMaxWirePayloadBytes]{};

  template <typename T>
  static IngressCommand from_pod(MsgType type, const T& pod) noexcept {
    static_assert(std::is_trivially_copyable_v<T>);
    static_assert(sizeof(T) <= kMaxWirePayloadBytes);
    IngressCommand cmd{};
    cmd.msg_type = type;
    cmd.payload_len = static_cast<uint32_t>(sizeof(T));
    std::memcpy(cmd.payload, &pod, sizeof(T));
    return cmd;
  }
};

struct EgressEvent {
  MsgType msg_type = MsgType::OrderAck;
  uint32_t payload_len = 0;
  uint8_t payload[kMaxWirePayloadBytes]{};

  template <typename T>
  static EgressEvent from_pod(MsgType type, const T& pod) noexcept {
    static_assert(std::is_trivially_copyable_v<T>);
    static_assert(sizeof(T) <= kMaxWirePayloadBytes);
    EgressEvent ev{};
    ev.msg_type = type;
    ev.payload_len = static_cast<uint32_t>(sizeof(T));
    std::memcpy(ev.payload, &pod, sizeof(T));
    return ev;
  }
};

using EventSinkFn = void (*)(void* ctx, const EgressEvent& ev) noexcept;

// ============================================================================
// Single-Writer Hot-Path Sequencer
//   1. Monotonic seq_no & three-mode virtual clock (Realtime / Barrier / Replay)
//   2. Pre-trade cross-margin risk check
//   3. L3 Price-Time Priority matching + built-in Cancel-Resting STP
//   4. Endogenous Mark Price + <10us Standing Guardrails + O(log N) Liq Cascade
//   5. Zero heap allocation, zero locks, zero floating-point on hot path
// ============================================================================

class Sequencer {
public:
  static constexpr size_t kMaxBarrierQueue = 1024;

  explicit Sequencer(const ExchangeConfig& cfg = ExchangeConfig{}) { init(cfg); }

  void init(const ExchangeConfig& cfg) {
    cfg_ = cfg;
    book_.init(cfg);
    risk_.init(cfg);
    telemetry_.init(cfg.max_accounts);
    barrier_queue_ = std::make_unique<BarrierItem[]>(kMaxBarrierQueue);
    reset();
  }

  void reset() noexcept {
    book_.reset(cfg_.initial_ref_price);
    risk_.reset();
    telemetry_.reset();

    seq_no_ = 0;
    next_order_id_ = 1;
    next_trade_id_ = 1;
    next_wire_id_ = 1;

    clock_mode_ = cfg_.clock_mode;
    is_paused_ = false;
    barrier_active_ = false;
    active_barrier_id_ = 0;
    barrier_base_ts_ns_ = 0;
    barrier_arrival_seq_ = 0;
    barrier_count_ = 0;
    speed_ppm_ = kRateScale; // 1.0x
    sim_ts_ns_ = 0;
    last_wall_ns_ = 0;
    sim_wall_rem_ppm_ = 0;

    last_trade_price_ = cfg_.initial_ref_price;
    mark_price_ = cfg_.initial_ref_price;
    mid_price_ = cfg_.initial_ref_price;
    prev_best_bid_ = 0;
    prev_best_ask_ = 0;
    external_index_price_ = 0;
    external_anchor_weight_ppm_ = 0;

    total_orders_ = 0;
    total_trades_ = 0;
    total_liquidations_ = 0;
    total_guardrail_triggers_ = 0;
    total_stp_cancels_ = 0;
    max_guardrail_latency_ns_ = 0;
    in_guardrail_eval_ = false;

    trade_hash_ = Fnv1a64{};
    liq_hash_ = Fnv1a64{};
    guardrail_hash_ = Fnv1a64{};
  }

  void set_egress_ring(SpscRing<EgressEvent>* ring) noexcept { egress_ring_ = ring; }
  void set_journal(AsyncJournalWriter* journal) noexcept { journal_ = journal; }
  void set_event_sink(EventSinkFn fn, void* ctx) noexcept {
    sink_fn_ = fn;
    sink_ctx_ = ctx;
  }

  // Advances virtual clock in REALTIME_THEATRE / ELASTIC_BARRIER (when barrier inactive).
  void advance_realtime_clock(uint64_t wall_now_ns) noexcept {
    if (clock_mode_ == ClockMode::DeterministicReplay) return;
    if (last_wall_ns_ == 0) {
      last_wall_ns_ = wall_now_ns;
      return;
    }
    const uint64_t wall_delta = (wall_now_ns > last_wall_ns_) ? (wall_now_ns - last_wall_ns_) : 0;
    last_wall_ns_ = wall_now_ns;

    if (is_paused_ || barrier_active_ || wall_delta == 0) {
      return;
    }
    // Accumulate fractional ppm nanoseconds so < 1.0x speeds never stall in BusySpin loops!
    const __int128 scaled =
        static_cast<__int128>(wall_delta) * static_cast<__int128>(speed_ppm_) +
        static_cast<__int128>(sim_wall_rem_ppm_);
    const uint64_t sim_delta = static_cast<uint64_t>(scaled / static_cast<__int128>(kRateScale));
    sim_wall_rem_ppm_ = static_cast<uint64_t>(scaled % static_cast<__int128>(kRateScale));
    if (sim_delta > 0) {
      sim_ts_ns_ += sim_delta;
      telemetry_.advance_markouts(sim_ts_ns_, current_mid_or_mark());
      telemetry_.update_depth_baseline(sim_ts_ns_, book_.top5_total_depth());
    }
  }

  // Deterministic virtual clock step (for tests, benchmarks, or StepSimNs commands).
  void step_sim_time(uint64_t delta_ns) noexcept {
    sim_ts_ns_ += delta_ns;
    telemetry_.advance_markouts(sim_ts_ns_, current_mid_or_mark());
    telemetry_.update_depth_baseline(sim_ts_ns_, book_.top5_total_depth());
  }

  void set_sim_time(SimTimeNs ts_ns) noexcept {
    if (ts_ns > sim_ts_ns_) {
      sim_ts_ns_ = ts_ns;
    }
    telemetry_.advance_markouts(sim_ts_ns_, current_mid_or_mark());
    telemetry_.update_depth_baseline(sim_ts_ns_, book_.top5_total_depth());
  }

  // Main hot-path entry point for live / simulated commands.
  void process_command(const IngressCommand& cmd, bool from_replay = false) noexcept {
    if (clock_mode_ == ClockMode::DeterministicReplay && !from_replay) {
      if (cmd.msg_type == MsgType::NewOrderReq && cmd.payload_len == sizeof(NewOrderReq)) {
        NewOrderReq req{};
        std::memcpy(&req, cmd.payload, sizeof(req));
        emit_reject(req.client_order_id, 0, req.account_id, RejectReason::ReplayModeReadOnly);
      }
      return;
    }

    if (from_replay && cmd.replay_ts_ns > sim_ts_ns_) {
      set_sim_time(cmd.replay_ts_ns);
    }

    // In ELASTIC_BARRIER mode while barrier is active, buffer order commands by virtual_delay_ns
    if (barrier_active_ && !from_replay && cmd.msg_type == MsgType::NewOrderReq &&
        cmd.payload_len == sizeof(NewOrderReq)) {
      if (barrier_count_ < kMaxBarrierQueue) {
        NewOrderReq req{};
        std::memcpy(&req, cmd.payload, sizeof(req));
        constexpr uint64_t kMaxVirtualDelayNs = 30'000'000'000ULL; // 30s safety cap
        const uint64_t capped_delay = std::min<uint64_t>(req.virtual_delay_ns, kMaxVirtualDelayNs);
        barrier_queue_[barrier_count_++] = BarrierItem{
            capped_delay, ++barrier_arrival_seq_, cmd};
      }
      return;
    }

    const uint64_t wall_entry_ns =
        (risk_.armed_guardrail_count() > 0) ? steady_now_ns() : 0ULL;

    in_replay_cmd_ = from_replay;
    ++seq_no_;

    // Record every ingress command into .swanreplay (except during replay itself)
    if (!from_replay && journal_ != nullptr && journal_->is_running()) {
      journal_->enqueue(seq_no_,
                        sim_ts_ns_,
                        static_cast<uint16_t>(cmd.msg_type),
                        cmd.payload,
                        cmd.payload_len);
    }

    switch (cmd.msg_type) {
      case MsgType::RegisterAccountReq:
        if (cmd.payload_len == sizeof(RegisterAccountReq)) {
          RegisterAccountReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          handle_register_account(req);
        }
        break;
      case MsgType::NewOrderReq:
        if (cmd.payload_len == sizeof(NewOrderReq)) {
          NewOrderReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          handle_new_order(req, wall_entry_ns);
        }
        break;
      case MsgType::CancelOrderReq:
        if (cmd.payload_len == sizeof(CancelOrderReq)) {
          CancelOrderReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          handle_cancel_order(req, wall_entry_ns);
        }
        break;
      case MsgType::BatchCancelReq:
        if (cmd.payload_len == sizeof(BatchCancelReq)) {
          BatchCancelReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          handle_batch_cancel(req, wall_entry_ns);
        }
        break;
      case MsgType::ModifyOrderReq:
        if (cmd.payload_len == sizeof(ModifyOrderReq)) {
          ModifyOrderReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          handle_modify_order(req, wall_entry_ns);
        }
        break;
      case MsgType::SetGuardrailReq:
        if (cmd.payload_len == sizeof(SetGuardrailReq)) {
          SetGuardrailReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          risk_.set_guardrail(req);
        }
        break;
      case MsgType::UpdateMMParamsReq:
        if (cmd.payload_len == sizeof(UpdateMMParamsReq)) {
          UpdateMMParamsReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          MMParamsBroadcast bc{};
          bc.seq_no = seq_no_;
          bc.sim_ts_ns = sim_ts_ns_;
          bc.params = req;
          emit_event(MsgType::MMParamsBroadcast, bc);
        }
        break;
      case MsgType::UpdateCrowdSentimentReq:
        if (cmd.payload_len == sizeof(UpdateCrowdSentimentReq)) {
          UpdateCrowdSentimentReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          CrowdSentimentBroadcast bc{};
          bc.seq_no = seq_no_;
          bc.sim_ts_ns = sim_ts_ns_;
          bc.sentiment = req;
          emit_event(MsgType::CrowdSentimentBroadcast, bc);
        }
        break;
      case MsgType::InjectShockReq:
        if (cmd.payload_len == sizeof(InjectShockReq)) {
          InjectShockReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          handle_inject_shock(req);
        }
        break;
      case MsgType::ClockControlReq:
        if (cmd.payload_len == sizeof(ClockControlReq)) {
          ClockControlReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          handle_clock_control(req, from_replay);
        }
        break;
      case MsgType::SetExternalIndexReq:
        if (cmd.payload_len == sizeof(SetExternalIndexReq)) {
          SetExternalIndexReq req{};
          std::memcpy(&req, cmd.payload, sizeof(req));
          const bool ext_active = (req.index_price > 0) && ((req.mode_flags & 0x01U) != 0);
          external_index_price_ = ext_active ? req.index_price : 0;
          external_anchor_weight_ppm_ = static_cast<int32_t>(
              clamp_i64(req.anchor_weight_ppm, 0, kRateScale));
          ExternalIndexBroadcast bc{};
          bc.seq_no = seq_no_;
          bc.sim_ts_ns = sim_ts_ns_;
          bc.index = req;
          emit_event(MsgType::ExternalIndexBroadcast, bc);
          if (external_index_price_ > 0) {
            if (total_trades_ == 0 && book_.active_order_count() == 0) {
              // Fresh or just-reset empty book: snap reference/window directly to the
              // scenario's opening price so Historical Arena starts with zero cliff teleport.
              book_.reset(external_index_price_);
              last_trade_price_ = external_index_price_;
              mid_price_ = external_index_price_;
              mark_price_ = external_index_price_;
              telemetry_.on_price_sample(sim_ts_ns_, mark_price_);
            } else {
              update_mark_price();
              telemetry_.on_price_sample(sim_ts_ns_, mark_price_);
              check_and_fire_guardrails(wall_entry_ns);
              run_liquidation_cascade(wall_entry_ns);
            }
          }
        }
        break;
      default:
        break;
    }
  }

  // Emits a fresh L2 book snapshot to egress subscribers.
  BookL2Snapshot build_l2_snapshot() const noexcept {
    BookL2Snapshot snap{};
    snap.seq_no = seq_no_;
    snap.sim_ts_ns = sim_ts_ns_;
    book_.fill_l2_snapshot(snap);
    snap.mid_price = current_mid_or_mark();
    snap.mark_price = mark_price_;
    snap.last_trade_price = last_trade_price_;
    snap.spread_bps_x100 = compute_spread_bps_x100(snap.best_bid, snap.best_ask);
    snap.obi_ppm = book_.compute_obi_ppm(5);
    snap.ofi_ppm = telemetry_.ofi_ppm();
    snap.liq_evap_ppm = telemetry_.liq_evap_ppm();
    return snap;
  }

  void emit_l2_snapshot() noexcept {
    const BookL2Snapshot snap = build_l2_snapshot();
    emit_event(MsgType::BookL2Snapshot, snap);
  }

  void emit_telemetry(AccountId acct_id = 0, int32_t mm_uptime_ppm = 0) noexcept {
    TelemetryEvent ev{};
    ev.seq_no = seq_no_;
    ev.sim_ts_ns = sim_ts_ns_;
    ev.account_id = acct_id;
    if (acct_id > 0) {
      const AccountMarkoutStats& ms = telemetry_.markout_stats(acct_id);
      ev.markout_1s_quote = ms.markout_1s_quote;
      ev.markout_5s_quote = ms.markout_5s_quote;
      ev.markout_15s_quote = ms.markout_15s_quote;
    }
    ev.ofi_ppm = telemetry_.ofi_ppm();
    ev.liq_evap_ppm = telemetry_.liq_evap_ppm();
    ev.mm_uptime_ppm = mm_uptime_ppm;
    ev.backstop_total_quote = risk_.total_backstop_loss_quote();
    ev.total_trades = total_trades_;
    ev.total_liquidations = total_liquidations_;
    emit_event(MsgType::TelemetryEvent, ev);
  }

  void emit_account_state(AccountId acct_id) noexcept {
    if (!risk_.has_account(acct_id)) return;
    const Account& a = risk_.account(acct_id);
    AccountStateEvent ev{};
    ev.seq_no = seq_no_;
    ev.sim_ts_ns = sim_ts_ns_;
    ev.account_id = a.account_id;
    ev.is_eliminated = a.is_eliminated ? 1 : 0;
    ev.role_flags = a.role_flags;
    ev.wallet_balance = a.wallet_balance;
    ev.position_qty = a.position_qty;
    ev.entry_notional = a.entry_notional;
    ev.unrealized_pnl = risk_.unrealized_pnl(a, mark_price_);
    ev.open_order_margin = risk_.open_order_margin(a);
    ev.liq_price = a.liq_price;
    ev.realized_fee_total = a.realized_fee_total;
    emit_event(MsgType::AccountStateEvent, ev);
  }

  void emit_all_registered_account_states() noexcept {
    const uint32_t n = risk_.registered_account_count();
    for (uint32_t i = 0; i < n; ++i) {
      emit_account_state(risk_.registered_account_at(i));
    }
  }

  // Replays a .swanreplay file into this Sequencer in DeterministicReplay mode.
  // Returns number of ingress commands replayed, or 0 on open failure.
  uint64_t replay_file(const std::string& path) {
    ReplayReader reader;
    if (!reader.open(path)) {
      return 0;
    }
    if (reader.header().initial_ref_price > 0) {
      cfg_.initial_ref_price = reader.header().initial_ref_price;
    }
    reset();
    clock_mode_ = ClockMode::DeterministicReplay;

    uint64_t replayed = 0;
    ReplayRecordHeader hdr{};
    uint8_t buf[kMaxWirePayloadBytes]{};
    while (reader.next_record(hdr, buf, sizeof(buf))) {
      // Re-feed ingress commands (0x01xx); advance virtual clock on egress checkpoints (0x02xx)
      // so idle tail markouts & depth baselines match live runs bit-for-bit!
      if ((hdr.record_type & 0xFF00U) == 0x0100U) {
        IngressCommand cmd{};
        cmd.msg_type = static_cast<MsgType>(hdr.record_type);
        cmd.payload_len = hdr.payload_len;
        cmd.replay_ts_ns = hdr.sim_ts_ns;
        if (hdr.payload_len > 0) {
          std::memcpy(cmd.payload, buf, hdr.payload_len);
        }
        process_command(cmd, true);
        ++replayed;
      } else if (hdr.sim_ts_ns > sim_ts_ns_) {
        set_sim_time(hdr.sim_ts_ns);
      }
    }
    return replayed;
  }

  // Deterministic bit-for-bit state digest for replay verification.
  [[nodiscard]] uint64_t compute_state_hash() const noexcept {
    Fnv1a64 h;
    h.update_pod(trade_hash_.digest());
    h.update_pod(liq_hash_.digest());
    h.update_pod(guardrail_hash_.digest());
    h.update_pod(total_trades_);
    h.update_pod(total_liquidations_);
    h.update_pod(total_guardrail_triggers_);
    h.update_pod(total_stp_cancels_);
    h.update_pod(mark_price_);
    h.update_pod(last_trade_price_);
    h.update_pod(risk_.total_backstop_loss_quote());
    h.update_pod(risk_.total_backstop_notional());

    for (uint32_t id = 1; id < risk_.max_accounts(); ++id) {
      if (!risk_.has_account(id)) continue;
      const Account& a = risk_.account(id);
      h.update_pod(a.account_id);
      h.update_pod(a.wallet_balance);
      h.update_pod(a.position_qty);
      h.update_pod(a.entry_notional);
      h.update_pod(a.realized_fee_total);
      h.update_pod(a.is_eliminated);
      const AccountMarkoutStats& ms = telemetry_.markout_stats(id);
      h.update_pod(ms.markout_1s_quote);
      h.update_pod(ms.markout_5s_quote);
      h.update_pod(ms.markout_15s_quote);
    }
    return h.digest();
  }

  // Accessors
  [[nodiscard]] const OrderBook& book() const noexcept { return book_; }
  [[nodiscard]] OrderBook& book() noexcept { return book_; }
  [[nodiscard]] const RiskEngine& risk() const noexcept { return risk_; }
  [[nodiscard]] RiskEngine& risk() noexcept { return risk_; }
  [[nodiscard]] const TelemetryEngine& telemetry() const noexcept { return telemetry_; }
  [[nodiscard]] const ExchangeConfig& config() const noexcept { return cfg_; }

  [[nodiscard]] SeqNo seq_no() const noexcept { return seq_no_; }
  [[nodiscard]] SimTimeNs sim_ts_ns() const noexcept { return sim_ts_ns_; }
  [[nodiscard]] PriceTick mark_price() const noexcept { return mark_price_; }
  [[nodiscard]] PriceTick mid_price() const noexcept { return mid_price_; }
  [[nodiscard]] PriceTick last_trade_price() const noexcept { return last_trade_price_; }
  [[nodiscard]] ClockMode clock_mode() const noexcept { return clock_mode_; }
  [[nodiscard]] bool is_paused() const noexcept { return is_paused_; }
  [[nodiscard]] bool barrier_active() const noexcept { return barrier_active_; }
  [[nodiscard]] uint64_t total_orders() const noexcept { return total_orders_; }
  [[nodiscard]] uint64_t total_trades() const noexcept { return total_trades_; }
  [[nodiscard]] uint64_t total_liquidations() const noexcept { return total_liquidations_; }
  [[nodiscard]] uint64_t total_guardrail_triggers() const noexcept {
    return total_guardrail_triggers_;
  }
  [[nodiscard]] uint64_t total_stp_cancels() const noexcept { return total_stp_cancels_; }
  [[nodiscard]] uint64_t max_guardrail_latency_ns() const noexcept {
    return max_guardrail_latency_ns_;
  }
  [[nodiscard]] uint64_t trade_stream_hash() const noexcept { return trade_hash_.digest(); }

private:
  struct BarrierItem {
    uint64_t virtual_delay_ns = 0;
    uint64_t arrival_seq = 0;
    IngressCommand cmd{};
  };

  void handle_register_account(const RegisterAccountReq& req) noexcept {
    if (risk_.register_account(req)) {
      emit_account_state(req.account_id);
    }
  }

  void handle_new_order(const NewOrderReq& req, uint64_t wall_entry_ns) noexcept {
    ++total_orders_;
    const PriceTick ref_exec = (req.side == Side::Buy)
                                   ? (book_.best_ask() > 0 ? book_.best_ask() : mark_price_)
                                   : (book_.best_bid() > 0 ? book_.best_bid() : mark_price_);
    const RejectReason rej = risk_.check_new_order(req, mark_price_, ref_exec);
    if (rej != RejectReason::None) {
      emit_reject(req.client_order_id, 0, req.account_id, rej);
      return;
    }

    const OrderId oid = next_order_id_++;
    const MatchResult mr = execute_order_internal(
        oid, req, static_cast<uint8_t>(TradeFlags::None));
    if (mr.reject_reason != RejectReason::None) {
      emit_reject(req.client_order_id, oid, req.account_id, mr.reject_reason);
      return;
    }

    AckStatus st = AckStatus::Accepted;
    if (mr.leaves_qty == 0) {
      st = AckStatus::Filled;
    } else if (mr.filled_qty > 0 && mr.rested) {
      st = AckStatus::PartiallyFilled;
    } else if (!mr.rested) {
      st = (mr.filled_qty > 0) ? AckStatus::PartiallyFilled : AckStatus::Canceled;
    }

    emit_ack(req.client_order_id, oid, req.account_id, st, mr.leaves_qty, req.price);

    const bool top_touched = (mr.fill_count > 0) ||
                             (book_.best_bid() != prev_best_bid_) ||
                             (book_.best_ask() != prev_best_ask_);
    post_book_update_checks(wall_entry_ns, top_touched, mr.fill_count > 0);
  }

  MatchResult execute_order_internal(OrderId oid,
                                     const NewOrderReq& req,
                                     uint8_t trade_flags) noexcept {
    const MatchResult mr = book_.match_and_rest(
        oid,
        req.account_id,
        req.side,
        req.order_type,
        req.tif,
        req.price,
        req.qty,
        req.flags,
        sim_ts_ns_,
        [&](const OrderNode& maker, PriceTick exec_price, QtyLot fill_qty) noexcept {
          // Release filled maker open-order margin
          risk_.on_order_released(maker.account_id, maker.side, maker.price, fill_qty);
          // Settle maker & taker positions and fees
          risk_.apply_fill(maker.account_id, maker.side, exec_price, fill_qty, true);
          risk_.apply_fill(req.account_id, req.side, exec_price, fill_qty, false);

          last_trade_price_ = exec_price;
          ++total_trades_;

          telemetry_.on_trade(sim_ts_ns_, maker.account_id, maker.side, req.side, exec_price, fill_qty);

          TradeEvent te{};
          te.seq_no = seq_no_;
          te.sim_ts_ns = sim_ts_ns_;
          te.trade_id = next_trade_id_++;
          te.price = exec_price;
          te.qty = fill_qty;
          te.maker_order_id = maker.order_id;
          te.taker_order_id = oid;
          te.maker_acct = maker.account_id;
          te.taker_acct = req.account_id;
          te.aggressor_side = req.side;
          te.flags = trade_flags;

          trade_hash_.update_pod(te.trade_id);
          trade_hash_.update_pod(te.price);
          trade_hash_.update_pod(te.qty);
          trade_hash_.update_pod(te.maker_acct);
          trade_hash_.update_pod(te.taker_acct);

          emit_event(MsgType::TradeEvent, te);
        },
        [&](const OrderNode& stp_maker) noexcept {
          risk_.on_order_released(
              stp_maker.account_id, stp_maker.side, stp_maker.price, stp_maker.leaves_qty);
          if (stp_maker.account_id == req.account_id) {
            ++total_stp_cancels_;
            emit_ack(0, stp_maker.order_id, stp_maker.account_id, AckStatus::StpCanceled, 0,
                     stp_maker.price);
          } else {
            emit_ack(0, stp_maker.order_id, stp_maker.account_id, AckStatus::Canceled, 0,
                     stp_maker.price);
          }
        },
        [&](const OrderNode& ro_maker) noexcept -> QtyLot {
          if (!risk_.has_account(ro_maker.account_id)) return 0;
          const QtyLot pos = risk_.account(ro_maker.account_id).position_qty;
          if (ro_maker.side == Side::Sell && pos > 0) return pos;
          if (ro_maker.side == Side::Buy && pos < 0) return -pos;
          return 0;
        });

    if (mr.rested && mr.leaves_qty > 0) {
      risk_.on_order_rested(req.account_id, req.side, req.price, mr.leaves_qty);
    }
    // Trim/cancel any resting ReduceOnly orders owned by taker that exceed post-fill position
    if (mr.fill_count > 0 && risk_.has_account(req.account_id)) {
      const Account& taker = risk_.account(req.account_id);
      if (taker.open_buy_qty > 0 || taker.open_sell_qty > 0) {
        book_.enforce_reduce_only(
            req.account_id, taker.position_qty, [&](const OrderNode& rel) noexcept {
              risk_.on_order_released(rel.account_id, rel.side, rel.price, rel.leaves_qty);
              emit_ack(0, rel.order_id, rel.account_id, AckStatus::Canceled, 0, rel.price);
            });
      }
    }
    return mr;
  }

  void handle_cancel_order(const CancelOrderReq& req, uint64_t wall_entry_ns) noexcept {
    OrderNode canceled{};
    if (!book_.cancel_order(req.order_id, req.account_id, false, canceled)) {
      emit_reject(0, req.order_id, req.account_id, RejectReason::OrderNotFound);
      return;
    }
    risk_.on_order_released(canceled.account_id, canceled.side, canceled.price, canceled.leaves_qty);
    emit_ack(0, canceled.order_id, canceled.account_id, AckStatus::Canceled, 0, canceled.price);
    post_book_update_checks(wall_entry_ns, true, true);
  }

  void handle_batch_cancel(const BatchCancelReq& req, uint64_t wall_entry_ns) noexcept {
    const uint32_t canceled_cnt = book_.batch_cancel(
        req.account_id, req.side_filter, [&](const OrderNode& c) noexcept {
          risk_.on_order_released(c.account_id, c.side, c.price, c.leaves_qty);
        });
    emit_ack(0, 0, req.account_id, AckStatus::Canceled, static_cast<QtyLot>(canceled_cnt), 0);
    if (canceled_cnt > 0) {
      post_book_update_checks(wall_entry_ns, true, true);
    }
  }

  void handle_modify_order(const ModifyOrderReq& req, uint64_t wall_entry_ns) noexcept {
    const OrderNode* existing = book_.find_order(req.order_id);
    if (existing == nullptr) {
      emit_reject(0, req.order_id, req.account_id, RejectReason::OrderNotFound);
      return;
    }
    if (existing->account_id != req.account_id) {
      emit_reject(0, req.order_id, req.account_id, RejectReason::UnauthorizedOrder);
      return;
    }
    if (req.new_price <= 0 || req.new_qty <= 0) {
      emit_reject(0, req.order_id, req.account_id, RejectReason::InvalidPriceOrQty);
      return;
    }

    // Same price & smaller qty -> in-place priority-preserving reduction
    if (req.new_price == existing->price && req.new_qty < existing->leaves_qty) {
      OrderNode updated{};
      QtyLot delta = 0;
      if (book_.reduce_order_qty_in_place(req.order_id, req.account_id, req.new_qty, updated, delta)) {
        risk_.on_order_released(updated.account_id, updated.side, updated.price, delta);
        emit_ack(0, updated.order_id, updated.account_id, AckStatus::Modified, updated.leaves_qty,
                 updated.price);
        post_book_update_checks(wall_entry_ns, true, true);
      }
      return;
    }

    // Price change or qty increase -> cancel & re-submit (loses time priority)
    OrderNode old_node{};
    if (!book_.cancel_order(req.order_id, req.account_id, false, old_node)) {
      emit_reject(0, req.order_id, req.account_id, RejectReason::OrderNotFound);
      return;
    }
    risk_.on_order_released(old_node.account_id, old_node.side, old_node.price, old_node.leaves_qty);

    NewOrderReq replacement{};
    replacement.client_order_id = 0;
    replacement.account_id = req.account_id;
    replacement.side = old_node.side;
    replacement.order_type = old_node.type;
    replacement.tif = old_node.tif;
    replacement.flags = old_node.flags & static_cast<uint8_t>(OrderFlags::ReduceOnly);
    replacement.price = req.new_price;
    replacement.qty = req.new_qty;

    const PriceTick ref_exec = (replacement.side == Side::Buy)
                                   ? (book_.best_ask() > 0 ? book_.best_ask() : mark_price_)
                                   : (book_.best_bid() > 0 ? book_.best_bid() : mark_price_);
    const RejectReason rej = risk_.check_new_order(replacement, mark_price_, ref_exec);
    if (rej != RejectReason::None) {
      emit_ack(0, old_node.order_id, old_node.account_id, AckStatus::Canceled, 0, old_node.price);
      emit_reject(0, req.order_id, req.account_id, rej);
      post_book_update_checks(wall_entry_ns, true, true);
      return;
    }
    handle_new_order(replacement, wall_entry_ns);
  }

  void handle_inject_shock(const InjectShockReq& req) noexcept {
    // Strip shock_id/meta framing; broadcast as standardized cold wire message
    ShockBroadcast bc{};
    bc.seq_no = seq_no_;
    bc.sim_ts_ns = sim_ts_ns_;
    bc.wire_id = next_wire_id_++;
    bc.headline_len = std::min<uint16_t>(req.headline_len, static_cast<uint16_t>(kMaxHeadlineBytes));
    std::memcpy(bc.headline_utf8, req.headline_utf8, bc.headline_len);
    emit_event(MsgType::ShockBroadcast, bc);
  }

  void handle_clock_control(const ClockControlReq& req, bool from_replay) noexcept {
    switch (req.command) {
      case ClockCommand::Pause:
        is_paused_ = true;
        break;
      case ClockCommand::Resume:
        is_paused_ = false;
        break;
      case ClockCommand::SetSpeed:
        speed_ppm_ = static_cast<int32_t>(clamp_i64(req.speed_ppm, 50'000, 100'000'000));
        break;
      case ClockCommand::SetMode:
        if (!from_replay) {
          if (barrier_active_ && req.clock_mode != ClockMode::ElasticBarrier) {
            barrier_active_ = false;
            flush_barrier_queue();
          }
          clock_mode_ = req.clock_mode;
        }
        break;
      case ClockCommand::Reset: {
        const bool keep_replay = (clock_mode_ == ClockMode::DeterministicReplay);
        reset();
        if (keep_replay) {
          clock_mode_ = ClockMode::DeterministicReplay;
        }
        break;
      }
      case ClockCommand::BarrierEnter:
        if (clock_mode_ == ClockMode::ElasticBarrier) {
          barrier_active_ = true;
          active_barrier_id_ = req.barrier_id;
          barrier_base_ts_ns_ = sim_ts_ns_;
          barrier_count_ = 0;
          barrier_arrival_seq_ = 0;
        }
        break;
      case ClockCommand::BarrierRelease:
        if (barrier_active_) {
          barrier_active_ = false;
          flush_barrier_queue();
        }
        break;
      case ClockCommand::StepSimNs:
        step_sim_time(req.step_ns);
        break;
    }

    ClockStateEvent ev{};
    ev.seq_no = seq_no_;
    ev.sim_ts_ns = sim_ts_ns_;
    ev.clock_mode = clock_mode_;
    ev.is_paused = is_paused_ ? 1 : 0;
    ev.barrier_active = barrier_active_ ? 1 : 0;
    ev.speed_ppm = speed_ppm_;
    ev.active_barrier_id = active_barrier_id_;
    emit_event(MsgType::ClockStateEvent, ev);
  }

  void flush_barrier_queue() noexcept {
    if (barrier_count_ == 0) return;
    // Deterministic insertion sort by (virtual_delay_ns, arrival_seq) — zero alloc!
    for (size_t i = 1; i < barrier_count_; ++i) {
      const BarrierItem key = barrier_queue_[i];
      size_t j = i;
      while (j > 0 &&
             (barrier_queue_[j - 1].virtual_delay_ns > key.virtual_delay_ns ||
              (barrier_queue_[j - 1].virtual_delay_ns == key.virtual_delay_ns &&
               barrier_queue_[j - 1].arrival_seq > key.arrival_seq))) {
        barrier_queue_[j] = barrier_queue_[j - 1];
        --j;
      }
      barrier_queue_[j] = key;
    }

    const size_t count = barrier_count_;
    barrier_count_ = 0;
    for (size_t i = 0; i < count; ++i) {
      const SimTimeNs target_ts = barrier_base_ts_ns_ + barrier_queue_[i].virtual_delay_ns;
      if (target_ts > sim_ts_ns_) {
        set_sim_time(target_ts);
      }
      process_command(barrier_queue_[i].cmd, false);
    }
  }

  void post_book_update_checks(uint64_t wall_entry_ns,
                               bool top_touched = true,
                               bool refresh_depth = true) noexcept {
    if (top_touched) {
      update_mark_price();
      telemetry_.on_price_sample(sim_ts_ns_, mark_price_);
      telemetry_.advance_markouts(sim_ts_ns_, current_mid_or_mark());
    }
    if (refresh_depth || telemetry_.needs_depth_sample(sim_ts_ns_)) {
      telemetry_.update_depth_baseline(sim_ts_ns_, book_.top5_total_depth());
    }

    bool guardrails_tripped = false;
    if (top_touched || risk_.armed_guardrail_count() > 0) {
      guardrails_tripped = check_and_fire_guardrails(wall_entry_ns);
    }
    if (top_touched || guardrails_tripped) {
      run_liquidation_cascade(wall_entry_ns);
    }
  }

  // Endogenous Mark Price: EMA(median(best_bid, best_ask, impact_mid))
  void update_mark_price() noexcept {
    const PriceTick bb = book_.best_bid();
    const PriceTick ba = book_.best_ask();
    prev_best_bid_ = bb;
    prev_best_ask_ = ba;
    PriceTick target = last_trade_price_;

    if (bb > 0 && ba > 0) {
      mid_price_ = (bb + ba) / 2;
      const PriceTick imp = book_.compute_impact_mid(cfg_.impact_notional_quote);
      target = (imp > 0) ? median3_i64(bb, ba, imp) : mid_price_;
    } else if (bb > 0) {
      // Single-sided vacuum: degrade to last_trade_price (prevents spoofed single-side mark drag)
      mid_price_ = last_trade_price_ > 0 ? last_trade_price_ : bb;
      target = mid_price_;
    } else if (ba > 0) {
      mid_price_ = last_trade_price_ > 0 ? last_trade_price_ : ba;
      target = mid_price_;
    }

    if (target <= 0) {
      if (external_index_price_ > 0) {
        target = external_index_price_;
      } else {
        return;
      }
    } else if (external_index_price_ > 0) {
      // Scheme B (Historical Arena): single-step rounded blend (zero truncation bias!)
      const int64_t ext_w = clamp_i64(external_anchor_weight_ppm_ * 65 / 100, 0, 750'000);
      const __int128 num =
          static_cast<__int128>(external_index_price_) * static_cast<__int128>(ext_w) +
          static_cast<__int128>(target) * static_cast<__int128>(kRateScale - ext_w) +
          static_cast<__int128>(kRateScale / 2);
      target = std::max<PriceTick>(1, static_cast<PriceTick>(num / kRateScale));
    }
    if (mark_price_ <= 0) {
      mark_price_ = target;
      return;
    }

    // Single-step rounded EMA (eliminates double-truncation systematic downward drift!)
    const int64_t alpha = clamp_i64(cfg_.mark_ema_alpha_1024, 1, 1024);
    const __int128 ema_num = static_cast<__int128>(target) * static_cast<__int128>(alpha) +
                             static_cast<__int128>(mark_price_) * static_cast<__int128>(1024 - alpha) +
                             512;
    const PriceTick next_mark = static_cast<PriceTick>(ema_num / 1024);
    mark_price_ = std::max<PriceTick>(1, next_mark);
  }

  [[nodiscard]] PriceTick current_mid_or_mark() const noexcept {
    const PriceTick bb = book_.best_bid();
    const PriceTick ba = book_.best_ask();
    if (bb > 0 && ba > 0) return (bb + ba) / 2;
    return mark_price_ > 0 ? mark_price_ : last_trade_price_;
  }

  [[nodiscard]] static int32_t compute_spread_bps_x100(PriceTick bb, PriceTick ba) noexcept {
    if (bb <= 0 || ba <= 0 || ba < bb) return 0;
    const PriceTick mid = (bb + ba) / 2;
    if (mid <= 0) return 0;
    return static_cast<int32_t>(mul_div_trunc(ba - bb, kRateScale, mid));
  }

  // Hot-path microsecond Standing Guardrails (< 10us trigger-to-exit).
  bool check_and_fire_guardrails(uint64_t wall_entry_ns) noexcept {
    if (risk_.armed_guardrail_count() == 0 || in_guardrail_eval_) return false;

    in_guardrail_eval_ = true;
    bool any_tripped = false;

    struct Trip {
      AccountId acct;
      GuardrailReason reason;
    };
    Trip trips[256];

    // Up to 4 chained passes so downstream guardrails tripped by a guardrail exit fire immediately
    for (int pass = 0; pass < 4; ++pass) {
      const uint32_t armed = risk_.armed_guardrail_count();
      if (armed == 0) break;

      uint32_t trip_count = 0;
      const PriceTick bb = book_.best_bid();
      const PriceTick ba = book_.best_ask();
      const bool one_sided_vacuum = (bb == 0) != (ba == 0);
      const int32_t spread_bps =
          one_sided_vacuum ? 100'000 : (compute_spread_bps_x100(bb, ba) / 100);
      const int32_t move_bps_1s = telemetry_.price_move_bps_1s(sim_ts_ns_, mark_price_);

      for (uint32_t i = 0; i < armed && trip_count < 256; ++i) {
        const AccountId acct_id = risk_.armed_guardrail_account(i);
        const Account& a = risk_.account(acct_id);
        const GuardrailRule& g = a.guardrail;
        if (!g.enabled || a.is_eliminated) continue;
        if (g.cooldown_ns > 0 && g.has_triggered &&
            sim_ts_ns_ < g.last_trigger_ts_ns + g.cooldown_ns) {
          continue;
        }

        GuardrailReason reason = GuardrailReason::None;

        if (a.position_qty > 0) {
          if (g.stop_loss_tick > 0 && mark_price_ <= g.stop_loss_tick) {
            reason = GuardrailReason::StopLoss;
          } else if (g.take_profit_tick > 0 && mark_price_ >= g.take_profit_tick) {
            reason = GuardrailReason::TakeProfit;
          } else if (g.panic_drop_bps_1s > 0 && (-move_bps_1s) >= g.panic_drop_bps_1s) {
            reason = GuardrailReason::PanicDrop1s;
          }
        } else if (a.position_qty < 0) {
          if (g.stop_loss_tick > 0 && mark_price_ >= g.stop_loss_tick) {
            reason = GuardrailReason::StopLoss;
          } else if (g.take_profit_tick > 0 && mark_price_ <= g.take_profit_tick) {
            reason = GuardrailReason::TakeProfit;
          } else if (g.panic_drop_bps_1s > 0 && move_bps_1s >= g.panic_drop_bps_1s) {
            reason = GuardrailReason::PanicDrop1s;
          }
        }

        if (reason == GuardrailReason::None && g.pull_if_spread_bps_gt > 0 &&
            spread_bps > g.pull_if_spread_bps_gt &&
            (a.open_buy_qty > 0 || a.open_sell_qty > 0)) {
          reason = GuardrailReason::SpreadWiden;
        }

        if (reason != GuardrailReason::None) {
          trips[trip_count++] = Trip{acct_id, reason};
        }
      }

      if (trip_count == 0) break;
      any_tripped = true;

      for (uint32_t i = 0; i < trip_count; ++i) {
        const AccountId acct_id = trips[i].acct;
        const GuardrailReason reason = trips[i].reason;
        Account& a = risk_.account(acct_id);
        if (a.is_eliminated || !a.guardrail.enabled) continue;

        const GuardrailRule rule = a.guardrail;
        a.guardrail.has_triggered = true;
        a.guardrail.last_trigger_ts_ns = sim_ts_ns_;
        // Disarm one-shot stop/take-profit/panic guardrails after trip (spread-pull respects cooldown)
        if (reason != GuardrailReason::SpreadWiden || rule.cooldown_ns == 0) {
          risk_.disarm_guardrail(acct_id);
        }

        uint32_t canceled_cnt = 0;
        if (rule.cancel_open_on_trip || reason == GuardrailReason::SpreadWiden) {
          canceled_cnt = book_.batch_cancel(acct_id, SideFilter::Both, [&](const OrderNode& c) noexcept {
            risk_.on_order_released(c.account_id, c.side, c.price, c.leaves_qty);
          });
        }

        QtyLot exec_qty = 0;
        if (reason != GuardrailReason::SpreadWiden && a.position_qty != 0 && rule.exit_ratio_ppm > 0) {
          const QtyLot abs_pos = abs_i64(a.position_qty);
          QtyLot exit_qty = mul_div_ceil(abs_pos, rule.exit_ratio_ppm, kRateScale);
          exit_qty = std::min(exit_qty, abs_pos);
          if (exit_qty > 0) {
            NewOrderReq exit_req{};
            exit_req.account_id = acct_id;
            exit_req.side = (a.position_qty > 0) ? Side::Sell : Side::Buy;
            exit_req.order_type = OrderType::Market;
            exit_req.tif = TimeInForce::IOC;
            exit_req.flags = static_cast<uint8_t>(OrderFlags::ReduceOnly);
            exit_req.price = 0;
            exit_req.qty = exit_qty;

            const OrderId exit_oid = next_order_id_++;
            const MatchResult mr = execute_order_internal(
                exit_oid, exit_req, static_cast<uint8_t>(TradeFlags::GuardrailExit));
            exec_qty = mr.filled_qty;
          }
        }

        const uint64_t wall_now = steady_now_ns();
        const uint64_t latency_ns =
            (wall_entry_ns > 0 && wall_now >= wall_entry_ns) ? (wall_now - wall_entry_ns) : 0ULL;
        if (latency_ns > max_guardrail_latency_ns_) {
          max_guardrail_latency_ns_ = latency_ns;
        }

        ++total_guardrail_triggers_;
        GuardrailTriggeredEvent ev{};
        ev.seq_no = seq_no_;
        ev.sim_ts_ns = sim_ts_ns_;
        ev.account_id = acct_id;
        ev.reason = reason;
        ev.trigger_price = mark_price_;
        ev.exec_qty = exec_qty;
        ev.canceled_orders = canceled_cnt;
        ev.trigger_latency_ns = latency_ns;

        // Note: do NOT hash wall-clock trigger_latency_ns into deterministic state hash!
        guardrail_hash_.update_pod(ev.account_id);
        guardrail_hash_.update_pod(ev.reason);
        guardrail_hash_.update_pod(ev.trigger_price);
        guardrail_hash_.update_pod(ev.exec_qty);
        guardrail_hash_.update_pod(ev.canceled_orders);

        emit_event(MsgType::GuardrailTriggeredEvent, ev);
        update_mark_price();
      }
    }

    in_guardrail_eval_ = false;
    return any_tripped;
  }

  // Deterministic O(log N) Liquidation Cascade Loop + Infinite Backstop Pool
  void run_liquidation_cascade(uint64_t wall_entry_ns) noexcept {
    uint32_t depth = 0;
    uint32_t stale_skips = 0;
    AccountId target_acct = 0;
    Side pos_side = Side::Buy;

    while (depth < cfg_.max_cascade_depth && stale_skips < cfg_.max_accounts &&
           risk_.peek_triggered_liquidation(mark_price_, target_acct, pos_side)) {
      Account& a = risk_.account(target_acct);

      // Step 1: Verify maintenance margin BEFORE canceling open orders (protects solvent accounts
      // and avoids Head-of-Line deadlocking insolvent accounts behind a stale heap entry!)
      if (!risk_.is_below_maintenance(target_acct, mark_price_)) {
        risk_.update_liquidation_state(a);
        // Ensure a non-liquidatable entry never loops indefinitely at heap top
        if (!risk_.is_below_maintenance(target_acct, mark_price_)) {
          AccountId next_top = 0;
          Side next_side = Side::Buy;
          if (risk_.peek_triggered_liquidation(mark_price_, next_top, next_side) &&
              next_top == target_acct) {
            risk_.remove_from_liq_heaps(target_acct);
          }
        }
        ++stale_skips;
        continue;
      }

      // Step 2: Cancel all open orders for the truly insolvent account (drains liquidity further!)
      book_.batch_cancel(target_acct, SideFilter::Both, [&](const OrderNode& c) noexcept {
        risk_.on_order_released(c.account_id, c.side, c.price, c.leaves_qty);
      });

      ++depth;
      const QtyLot orig_pos_abs = abs_i64(a.position_qty);
      const QuoteAmount pre_liq_equity = risk_.account_equity(a, mark_price_);
      const PriceTick bankruptcy_px = a.bankruptcy_price;
      // Step 3: Compute clamped protective liquidation IOC limit price
      const PriceTick liq_limit_px = risk_.compute_liq_limit_price(a, mark_price_);

      // Step 4: Sweep book with LiquidationMarket IOC order
      NewOrderReq liq_req{};
      liq_req.account_id = target_acct;
      liq_req.side = (pos_side == Side::Buy) ? Side::Sell : Side::Buy;
      liq_req.order_type = OrderType::LiquidationMarket;
      liq_req.tif = TimeInForce::IOC;
      liq_req.flags = static_cast<uint8_t>(OrderFlags::ReduceOnly);
      liq_req.price = liq_limit_px;
      liq_req.qty = orig_pos_abs;

      const OrderId liq_oid = next_order_id_++;
      const MatchResult mr = execute_order_internal(
          liq_oid, liq_req, static_cast<uint8_t>(TradeFlags::Liquidation));

      // Step 5: Absorb any unfilled remainder via Infinite Backstop Pool & eliminate account
      const BackstopSettlement bs =
          risk_.finalize_liquidation_with_backstop(target_acct, liq_limit_px, pre_liq_equity);

      ++total_liquidations_;
      LiquidationEvent ev{};
      ev.seq_no = seq_no_;
      ev.sim_ts_ns = sim_ts_ns_;
      ev.account_id = target_acct;
      ev.liquidated_pos_side = pos_side;
      ev.cascade_depth = static_cast<uint8_t>(std::min<uint32_t>(depth, 255));
      ev.is_bankrupt = bs.is_bankrupt ? 1 : 0;
      ev.qty = orig_pos_abs;
      ev.exec_price = mr.last_fill_price > 0 ? mr.last_fill_price : liq_limit_px;
      ev.bankruptcy_price = bankruptcy_px;
      ev.loss_quote = bs.account_loss_quote;
      ev.backstop_absorbed_quote = bs.bad_debt_quote;
      ev.total_backstop_loss_quote = risk_.total_backstop_loss_quote();

      liq_hash_.update_pod(ev.account_id);
      liq_hash_.update_pod(ev.qty);
      liq_hash_.update_pod(ev.exec_price);
      liq_hash_.update_pod(ev.backstop_absorbed_quote);

      emit_event(MsgType::LiquidationEvent, ev);
      emit_account_state(target_acct);

      // Update mark price and check if downstream guardrails or more liquidations trigger
      update_mark_price();
      telemetry_.on_price_sample(sim_ts_ns_, mark_price_);
      check_and_fire_guardrails(wall_entry_ns);
    }
  }

  void emit_ack(ClientOrderId client_oid,
                OrderId oid,
                AccountId acct,
                AckStatus status,
                QtyLot leaves_qty,
                PriceTick price) noexcept {
    OrderAck ack{};
    ack.seq_no = seq_no_;
    ack.sim_ts_ns = sim_ts_ns_;
    ack.client_order_id = client_oid;
    ack.order_id = oid;
    ack.account_id = acct;
    ack.status = status;
    ack.leaves_qty = leaves_qty;
    ack.price = price;
    emit_event(MsgType::OrderAck, ack);
  }

  void emit_reject(ClientOrderId client_oid,
                   OrderId oid,
                   AccountId acct,
                   RejectReason reason) noexcept {
    OrderReject rej{};
    rej.seq_no = seq_no_;
    rej.sim_ts_ns = sim_ts_ns_;
    rej.client_order_id = client_oid;
    rej.order_id = oid;
    rej.account_id = acct;
    rej.reason = reason;
    emit_event(MsgType::OrderReject, rej);
  }

  template <typename T>
  void emit_event(MsgType type, const T& pod) noexcept {
    if (!in_replay_cmd_ && journal_ != nullptr && journal_->is_running()) {
      if (type == MsgType::TradeEvent || type == MsgType::LiquidationEvent ||
          type == MsgType::ShockBroadcast || type == MsgType::GuardrailTriggeredEvent ||
          type == MsgType::BookL2Snapshot || type == MsgType::TelemetryEvent ||
          type == MsgType::ExternalIndexBroadcast) {
        journal_->enqueue(seq_no_, sim_ts_ns_, static_cast<uint16_t>(type), &pod,
                          static_cast<uint32_t>(sizeof(T)));
      }
    }
    if (egress_ring_ != nullptr || sink_fn_ != nullptr) {
      const EgressEvent ev = EgressEvent::from_pod(type, pod);
      if (egress_ring_ != nullptr) {
        (void)egress_ring_->try_push(ev);
      }
      if (sink_fn_ != nullptr) {
        sink_fn_(sink_ctx_, ev);
      }
    }
  }

  ExchangeConfig cfg_{};
  OrderBook book_;
  RiskEngine risk_;
  TelemetryEngine telemetry_;

  SpscRing<EgressEvent>* egress_ring_ = nullptr;
  AsyncJournalWriter* journal_ = nullptr;
  EventSinkFn sink_fn_ = nullptr;
  void* sink_ctx_ = nullptr;

  SeqNo seq_no_ = 0;
  OrderId next_order_id_ = 1;
  TradeId next_trade_id_ = 1;
  uint64_t next_wire_id_ = 1;

  ClockMode clock_mode_ = ClockMode::RealtimeTheatre;
  bool is_paused_ = false;
  bool barrier_active_ = false;
  uint64_t active_barrier_id_ = 0;
  SimTimeNs barrier_base_ts_ns_ = 0;
  uint64_t barrier_arrival_seq_ = 0;
  size_t barrier_count_ = 0;
  std::unique_ptr<BarrierItem[]> barrier_queue_;

  int32_t speed_ppm_ = kRateScale;
  SimTimeNs sim_ts_ns_ = 0;
  uint64_t last_wall_ns_ = 0;
  uint64_t sim_wall_rem_ppm_ = 0;

  PriceTick last_trade_price_ = 0;
  PriceTick mark_price_ = 0;
  PriceTick mid_price_ = 0;
  PriceTick prev_best_bid_ = 0;
  PriceTick prev_best_ask_ = 0;
  PriceTick external_index_price_ = 0;
  int32_t external_anchor_weight_ppm_ = 0;

  uint64_t total_orders_ = 0;
  uint64_t total_trades_ = 0;
  uint64_t total_liquidations_ = 0;
  uint64_t total_guardrail_triggers_ = 0;
  uint64_t total_stp_cancels_ = 0;
  uint64_t max_guardrail_latency_ns_ = 0;
  bool in_guardrail_eval_ = false;
  bool in_replay_cmd_ = false;

  Fnv1a64 trade_hash_{};
  Fnv1a64 liq_hash_{};
  Fnv1a64 guardrail_hash_{};
};

} // namespace swanpit
