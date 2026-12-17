"""Exact byte-for-byte Python mirror of proto/wire.hpp (little-endian packed POD)."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Tuple

WIRE_MAGIC = 0x5357414E  # "SWAN"
WIRE_VERSION = 0x0001
MAX_HEADLINE_BYTES = 256
BOOK_SNAPSHOT_LEVELS = 20

PRICE_SCALE = 100
QTY_SCALE = 1000
QUOTE_SCALE = PRICE_SCALE * QTY_SCALE  # 100,000 = $1.00
RATE_SCALE = 1_000_000                 # ppm: 1 bps = 100, 1% = 10,000


class MsgType(IntEnum):
    # Client -> Exchange (0x01xx)
    NewOrderReq = 0x0101
    CancelOrderReq = 0x0102
    BatchCancelReq = 0x0103
    ModifyOrderReq = 0x0104
    SetGuardrailReq = 0x0105
    UpdateMMParamsReq = 0x0106
    UpdateCrowdSentimentReq = 0x0107
    RegisterAccountReq = 0x0108
    SubscribeReq = 0x0109
    InjectShockReq = 0x0110
    ClockControlReq = 0x0111
    SetExternalIndexReq = 0x0112

    # Exchange -> Client (0x02xx)
    OrderAck = 0x0201
    OrderReject = 0x0202
    TradeEvent = 0x0203
    BookL2Snapshot = 0x0204
    LiquidationEvent = 0x0205
    AccountStateEvent = 0x0206
    ShockBroadcast = 0x0207
    GuardrailTriggeredEvent = 0x0208
    TelemetryEvent = 0x0209
    MMParamsBroadcast = 0x020A
    CrowdSentimentBroadcast = 0x020B
    ClockStateEvent = 0x020C
    ExternalIndexBroadcast = 0x020D


class Side(IntEnum):
    Buy = 0
    Sell = 1


class SideFilter(IntEnum):
    BuyOnly = 0
    SellOnly = 1
    Both = 2


class OrderType(IntEnum):
    Limit = 0
    Market = 1
    LiquidationMarket = 2


class TimeInForce(IntEnum):
    GTC = 0
    IOC = 1
    FOK = 2
    PostOnly = 3


class OrderFlags(IntEnum):
    None_ = 0
    ReduceOnly = 1 << 0
    Active = 1 << 1


class AckStatus(IntEnum):
    Accepted = 0
    PartiallyFilled = 1
    Filled = 2
    Canceled = 3
    Modified = 4
    StpCanceled = 5


class RejectReason(IntEnum):
    None_ = 0
    InvalidPriceOrQty = 1
    UnknownAccount = 2
    AccountEliminated = 3
    InsufficientMargin = 4
    PostOnlyWouldCross = 5
    FokUnfillable = 6
    OrderNotFound = 7
    PoolExhausted = 8
    ReduceOnlyRejected = 9
    UnauthorizedOrder = 10
    ReplayModeReadOnly = 11


class MMRegimeMode(IntEnum):
    Normal = 0
    DefensiveWiden = 1
    PullAllBids = 2
    PullAll = 3
    AggressiveUnwind = 4


class GuardrailReason(IntEnum):
    None_ = 0
    StopLoss = 1
    TakeProfit = 2
    PanicDrop1s = 3
    SpreadWiden = 4


class ClockMode(IntEnum):
    RealtimeTheatre = 0
    ElasticBarrier = 1
    DeterministicReplay = 2


class ClockCommand(IntEnum):
    Pause = 0
    Resume = 1
    SetSpeed = 2
    SetMode = 3
    Reset = 4
    BarrierEnter = 5
    BarrierRelease = 6
    StepSimNs = 7


class TradeFlags(IntEnum):
    None_ = 0
    Liquidation = 1 << 0
    Backstop = 1 << 1
    GuardrailExit = 1 << 2


class AccountRoleFlags(IntEnum):
    Normal = 0
    MarketMaker = 1 << 0
    BotFlow = 1 << 1
    CognitiveAgent = 1 << 2
    HumanWhale = 1 << 3


# Compiled little-endian packed structs matching #pragma pack(push, 1) in proto/wire.hpp
_HDR_STRUCT = struct.Struct("<IHHII")
WIRE_HEADER_SIZE = _HDR_STRUCT.size
assert WIRE_HEADER_SIZE == 16

_NEW_ORDER_STRUCT = struct.Struct("<QIBBBBqqQ")
_CANCEL_ORDER_STRUCT = struct.Struct("<IIQ")
_BATCH_CANCEL_STRUCT = struct.Struct("<IB3x")
_MODIFY_ORDER_STRUCT = struct.Struct("<IIQqq")
_SET_GUARDRAIL_STRUCT = struct.Struct("<IBB2xqqiiiI")
_UPDATE_MM_STRUCT = struct.Struct("<IB3xiiiii")
_UPDATE_SENTIMENT_STRUCT = struct.Struct("<iiII")
_REGISTER_ACCT_STRUCT = struct.Struct("<IIqiiiB3x")
_SUBSCRIBE_STRUCT = struct.Struct("<II")
_INJECT_SHOCK_STRUCT = struct.Struct(f"<QHH{MAX_HEADLINE_BYTES}s")
_CLOCK_CTRL_STRUCT = struct.Struct("<BB2xiQQ")
_SET_EXT_INDEX_STRUCT = struct.Struct("<qiiB7x")

_ORDER_ACK_STRUCT = struct.Struct("<QQQQIB3xqq")
_ORDER_REJECT_STRUCT = struct.Struct("<QQQQIB3x")
_TRADE_EVENT_STRUCT = struct.Struct("<QQQqqQQIIBB6x")
_LEVEL_STRUCT = struct.Struct("<qq")
_BOOK_HDR_STRUCT = struct.Struct("<QQqqqqqiiiiBB6x")
_BOOK_SNAP_SIZE = _BOOK_HDR_STRUCT.size + 2 * BOOK_SNAPSHOT_LEVELS * _LEVEL_STRUCT.size
# In proto/wire.hpp LiquidationEvent:
#   SeqNo(Q) SimTimeNs(Q) AccountId(I) Side(B) cascade_depth(B) is_bankrupt(B) reserved(B)
#   QtyLot(q) PriceTick(q) PriceTick(q) QuoteAmount(q) QuoteAmount(q) QuoteAmount(q)
_LIQ_EVENT_STRUCT = struct.Struct("<QQIBBBBqqqqqq")
_ACCT_STATE_STRUCT = struct.Struct("<QQIBB2xqqqqqqq")
_SHOCK_BC_STRUCT = struct.Struct(f"<QQQHH{MAX_HEADLINE_BYTES}s")
_GUARDRAIL_EV_STRUCT = struct.Struct("<QQIB3xqqIIQ")
_TELEMETRY_EV_STRUCT = struct.Struct("<QQIIqqqiiiiqQQ")
_MM_PARAMS_BC_STRUCT = struct.Struct("<QQ" + _UPDATE_MM_STRUCT.format[1:])
_SENTIMENT_BC_STRUCT = struct.Struct("<QQ" + _UPDATE_SENTIMENT_STRUCT.format[1:])
_CLOCK_STATE_STRUCT = struct.Struct("<QQBBBBiQ")
_EXT_INDEX_BC_STRUCT = struct.Struct("<QQ" + _SET_EXT_INDEX_STRUCT.format[1:])


# ---------------- Client -> Exchange POD dataclasses ----------------

@dataclass(slots=True)
class NewOrderReq:
    client_order_id: int
    account_id: int
    side: Side
    order_type: OrderType
    tif: TimeInForce
    price: int
    qty: int
    flags: int = 0
    virtual_delay_ns: int = 0

    def pack(self) -> bytes:
        return _NEW_ORDER_STRUCT.pack(
            self.client_order_id,
            self.account_id,
            int(self.side),
            int(self.order_type),
            int(self.tif),
            int(self.flags),
            self.price,
            self.qty,
            self.virtual_delay_ns,
        )


@dataclass(slots=True)
class CancelOrderReq:
    account_id: int
    order_id: int

    def pack(self) -> bytes:
        return _CANCEL_ORDER_STRUCT.pack(self.account_id, 0, self.order_id)


@dataclass(slots=True)
class BatchCancelReq:
    account_id: int
    side_filter: SideFilter = SideFilter.Both

    def pack(self) -> bytes:
        return _BATCH_CANCEL_STRUCT.pack(self.account_id, int(self.side_filter))


@dataclass(slots=True)
class ModifyOrderReq:
    account_id: int
    order_id: int
    new_price: int
    new_qty: int

    def pack(self) -> bytes:
        return _MODIFY_ORDER_STRUCT.pack(
            self.account_id, 0, self.order_id, self.new_price, self.new_qty
        )


@dataclass(slots=True)
class SetGuardrailReq:
    account_id: int
    enabled: int = 1
    cancel_open_on_trip: int = 1
    stop_loss_tick: int = 0
    take_profit_tick: int = 0
    panic_drop_bps_1s: int = 0
    pull_if_spread_bps_gt: int = 0
    exit_ratio_ppm: int = RATE_SCALE
    cooldown_ms: int = 0

    def pack(self) -> bytes:
        return _SET_GUARDRAIL_STRUCT.pack(
            self.account_id,
            self.enabled,
            self.cancel_open_on_trip,
            self.stop_loss_tick,
            self.take_profit_tick,
            self.panic_drop_bps_1s,
            self.pull_if_spread_bps_gt,
            self.exit_ratio_ppm,
            self.cooldown_ms,
        )


@dataclass(slots=True)
class UpdateMMParamsReq:
    account_id: int
    regime_mode: MMRegimeMode = MMRegimeMode.Normal
    base_spread_bps_x100: int = 800
    spread_mult_ppm: int = RATE_SCALE
    inventory_skew_gamma_ppm: int = 150_000
    depth_scale_ppm: int = RATE_SCALE
    toxicity_threshold_ppm: int = 600_000

    def pack(self) -> bytes:
        return _UPDATE_MM_STRUCT.pack(
            self.account_id,
            int(self.regime_mode),
            self.base_spread_bps_x100,
            self.spread_mult_ppm,
            self.inventory_skew_gamma_ppm,
            self.depth_scale_ppm,
            self.toxicity_threshold_ppm,
        )


@dataclass(slots=True)
class UpdateCrowdSentimentReq:
    square_sentiment_ppm: int
    panic_intensity_ppm: int
    active_posts_count: int

    def pack(self) -> bytes:
        return _UPDATE_SENTIMENT_STRUCT.pack(
            self.square_sentiment_ppm,
            self.panic_intensity_ppm,
            self.active_posts_count,
            0,
        )


@dataclass(slots=True)
class RegisterAccountReq:
    account_id: int
    max_leverage: int
    initial_balance: int
    mmr_ppm: int = 10_000
    maker_fee_ppm: int = -50
    taker_fee_ppm: int = 400
    role_flags: int = 0

    def pack(self) -> bytes:
        return _REGISTER_ACCT_STRUCT.pack(
            self.account_id,
            self.max_leverage,
            self.initial_balance,
            self.mmr_ppm,
            self.maker_fee_ppm,
            self.taker_fee_ppm,
            self.role_flags,
        )


@dataclass(slots=True)
class SubscribeReq:
    stream_mask: int = 0xFFFFFFFF
    account_filter: int = 0

    def pack(self) -> bytes:
        return _SUBSCRIBE_STRUCT.pack(self.stream_mask, self.account_filter)


@dataclass(slots=True)
class InjectShockReq:
    shock_id: int
    headline: str

    def pack(self) -> bytes:
        raw = self.headline.encode("utf-8")[:MAX_HEADLINE_BYTES]
        padded = raw.ljust(MAX_HEADLINE_BYTES, b"\x00")
        return _INJECT_SHOCK_STRUCT.pack(self.shock_id, len(raw), 0, padded)


@dataclass(slots=True)
class ClockControlReq:
    command: ClockCommand
    clock_mode: ClockMode = ClockMode.RealtimeTheatre
    speed_ppm: int = RATE_SCALE
    barrier_id: int = 0
    step_ns: int = 0

    def pack(self) -> bytes:
        return _CLOCK_CTRL_STRUCT.pack(
            int(self.command),
            int(self.clock_mode),
            self.speed_ppm,
            self.barrier_id,
            self.step_ns,
        )


@dataclass(slots=True)
class SetExternalIndexReq:
    index_price: int = 0
    anchor_weight_ppm: int = 850_000
    volatility_bps: int = 0
    mode_flags: int = 0x03

    def pack(self) -> bytes:
        return _SET_EXT_INDEX_STRUCT.pack(
            self.index_price,
            self.anchor_weight_ppm,
            self.volatility_bps,
            self.mode_flags,
        )

    @classmethod
    def unpack(cls, payload: bytes) -> "SetExternalIndexReq":
        idx_px, weight, vol, flags = _SET_EXT_INDEX_STRUCT.unpack_from(payload)
        return cls(
            index_price=idx_px,
            anchor_weight_ppm=weight,
            volatility_bps=vol,
            mode_flags=flags,
        )


@dataclass(slots=True)
class ExternalIndexBroadcast:
    seq_no: int
    sim_ts_ns: int
    index: SetExternalIndexReq


# ---------------- Exchange -> Client POD dataclasses ----------------

@dataclass(slots=True)
class OrderAck:
    seq_no: int
    sim_ts_ns: int
    client_order_id: int
    order_id: int
    account_id: int
    status: AckStatus
    leaves_qty: int
    price: int


@dataclass(slots=True)
class OrderReject:
    seq_no: int
    sim_ts_ns: int
    client_order_id: int
    order_id: int
    account_id: int
    reason: RejectReason


@dataclass(slots=True)
class TradeEvent:
    seq_no: int
    sim_ts_ns: int
    trade_id: int
    price: int
    qty: int
    maker_order_id: int
    taker_order_id: int
    maker_acct: int
    taker_acct: int
    aggressor_side: Side
    flags: int


@dataclass(slots=True)
class PriceLevelSnapshot:
    price: int
    qty: int


@dataclass(slots=True)
class BookL2Snapshot:
    seq_no: int
    sim_ts_ns: int
    best_bid: int
    best_ask: int
    mid_price: int
    mark_price: int
    last_trade_price: int
    spread_bps_x100: int
    obi_ppm: int
    ofi_ppm: int
    liq_evap_ppm: int
    bids: list[PriceLevelSnapshot] = field(default_factory=list)
    asks: list[PriceLevelSnapshot] = field(default_factory=list)


@dataclass(slots=True)
class LiquidationEvent:
    seq_no: int
    sim_ts_ns: int
    account_id: int
    liquidated_pos_side: Side
    cascade_depth: int
    is_bankrupt: bool
    qty: int
    exec_price: int
    bankruptcy_price: int
    loss_quote: int
    backstop_absorbed_quote: int
    total_backstop_loss_quote: int


@dataclass(slots=True)
class AccountStateEvent:
    seq_no: int
    sim_ts_ns: int
    account_id: int
    is_eliminated: bool
    role_flags: int
    wallet_balance: int
    position_qty: int
    entry_notional: int
    unrealized_pnl: int
    open_order_margin: int
    liq_price: int
    realized_fee_total: int


@dataclass(slots=True)
class ShockBroadcast:
    seq_no: int
    sim_ts_ns: int
    wire_id: int
    headline: str


@dataclass(slots=True)
class GuardrailTriggeredEvent:
    seq_no: int
    sim_ts_ns: int
    account_id: int
    reason: GuardrailReason
    trigger_price: int
    exec_qty: int
    canceled_orders: int
    trigger_latency_ns: int


@dataclass(slots=True)
class TelemetryEvent:
    seq_no: int
    sim_ts_ns: int
    account_id: int
    markout_1s_quote: int
    markout_5s_quote: int
    markout_15s_quote: int
    ofi_ppm: int
    liq_evap_ppm: int
    mm_uptime_ppm: int
    backstop_total_quote: int
    total_trades: int
    total_liquidations: int


@dataclass(slots=True)
class MMParamsBroadcast:
    seq_no: int
    sim_ts_ns: int
    params: UpdateMMParamsReq


@dataclass(slots=True)
class CrowdSentimentBroadcast:
    seq_no: int
    sim_ts_ns: int
    sentiment: UpdateCrowdSentimentReq


@dataclass(slots=True)
class ClockStateEvent:
    seq_no: int
    sim_ts_ns: int
    clock_mode: ClockMode
    is_paused: bool
    barrier_active: bool
    speed_ppm: int
    active_barrier_id: int


def encode_frame(msg_type: MsgType, req: Any, with_crc: bool = False) -> bytes:
    payload = req.pack() if hasattr(req, "pack") else bytes(req)
    crc = (zlib.crc32(payload) & 0xFFFFFFFF) if with_crc else 0
    hdr = _HDR_STRUCT.pack(WIRE_MAGIC, WIRE_VERSION, int(msg_type), len(payload), crc)
    return hdr + payload


def decode_header(buf: bytes | memoryview) -> Tuple[int, int, MsgType, int, int]:
    magic, version, raw_type, payload_len, crc = _HDR_STRUCT.unpack_from(buf, 0)
    if magic != WIRE_MAGIC or version != WIRE_VERSION:
        raise ValueError(f"Invalid wire header magic=0x{magic:08x} version={version}")
    return magic, version, MsgType(raw_type), payload_len, crc


def decode_event(msg_type: MsgType, payload: bytes | memoryview) -> Any:
    if msg_type == MsgType.OrderAck:
        seq, ts, coid, oid, acct, st, leaves, px = _ORDER_ACK_STRUCT.unpack_from(payload)
        return OrderAck(seq, ts, coid, oid, acct, AckStatus(st), leaves, px)

    if msg_type == MsgType.OrderReject:
        seq, ts, coid, oid, acct, reason = _ORDER_REJECT_STRUCT.unpack_from(payload)
        return OrderReject(seq, ts, coid, oid, acct, RejectReason(reason))

    if msg_type == MsgType.TradeEvent:
        seq, ts, tid, px, qty, moid, toid, macct, tacct, side, flags = (
            _TRADE_EVENT_STRUCT.unpack_from(payload)
        )
        return TradeEvent(seq, ts, tid, px, qty, moid, toid, macct, tacct, Side(side), flags)

    if msg_type == MsgType.BookL2Snapshot:
        (
            seq, ts, bb, ba, mid, mark, last_px, spread_x100, obi, ofi, evap, nb, na
        ) = _BOOK_HDR_STRUCT.unpack_from(payload)
        offset = _BOOK_HDR_STRUCT.size
        bids: list[PriceLevelSnapshot] = []
        for i in range(BOOK_SNAPSHOT_LEVELS):
            p, q = _LEVEL_STRUCT.unpack_from(payload, offset + i * _LEVEL_STRUCT.size)
            if i < nb:
                bids.append(PriceLevelSnapshot(p, q))
        offset += BOOK_SNAPSHOT_LEVELS * _LEVEL_STRUCT.size
        asks: list[PriceLevelSnapshot] = []
        for i in range(BOOK_SNAPSHOT_LEVELS):
            p, q = _LEVEL_STRUCT.unpack_from(payload, offset + i * _LEVEL_STRUCT.size)
            if i < na:
                asks.append(PriceLevelSnapshot(p, q))
        return BookL2Snapshot(seq, ts, bb, ba, mid, mark, last_px, spread_x100, obi, ofi, evap, bids, asks)

    if msg_type == MsgType.LiquidationEvent:
        (
            seq, ts, acct, side, depth, bankrupt, _res, qty, exec_px, bp, loss, bs_abs, total_bs
        ) = _LIQ_EVENT_STRUCT.unpack_from(payload)
        return LiquidationEvent(
            seq, ts, acct, Side(side), depth, bool(bankrupt), qty, exec_px, bp, loss, bs_abs, total_bs
        )

    if msg_type == MsgType.AccountStateEvent:
        (
            seq, ts, acct, elim, role, wb, pos, entry, upnl, oom, liq_px, fees
        ) = _ACCT_STATE_STRUCT.unpack_from(payload)
        return AccountStateEvent(
            seq, ts, acct, bool(elim), role, wb, pos, entry, upnl, oom, liq_px, fees
        )

    if msg_type == MsgType.ShockBroadcast:
        seq, ts, wid, hlen, _res, raw_text = _SHOCK_BC_STRUCT.unpack_from(payload)
        headline = raw_text[: min(hlen, MAX_HEADLINE_BYTES)].decode("utf-8", errors="replace")
        return ShockBroadcast(seq, ts, wid, headline)

    if msg_type == MsgType.GuardrailTriggeredEvent:
        seq, ts, acct, reason, trig_px, eqty, canc, _r2, lat_ns = (
            _GUARDRAIL_EV_STRUCT.unpack_from(payload)
        )
        return GuardrailTriggeredEvent(
            seq, ts, acct, GuardrailReason(reason), trig_px, eqty, canc, lat_ns
        )

    if msg_type == MsgType.TelemetryEvent:
        (
            seq, ts, acct, _r1, m1, m5, m15, ofi, evap, uptime, _r2, bs_tot, trades, liqs
        ) = _TELEMETRY_EV_STRUCT.unpack_from(payload)
        return TelemetryEvent(seq, ts, acct, m1, m5, m15, ofi, evap, uptime, bs_tot, trades, liqs)

    if msg_type == MsgType.MMParamsBroadcast:
        seq, ts, acct, mode, base_sp, mult, gamma, dscale, tox = (
            _MM_PARAMS_BC_STRUCT.unpack_from(payload)
        )
        return MMParamsBroadcast(
            seq,
            ts,
            UpdateMMParamsReq(acct, MMRegimeMode(mode), base_sp, mult, gamma, dscale, tox),
        )

    if msg_type == MsgType.CrowdSentimentBroadcast:
        seq, ts, sent, panic, posts, _res = _SENTIMENT_BC_STRUCT.unpack_from(payload)
        return CrowdSentimentBroadcast(seq, ts, UpdateCrowdSentimentReq(sent, panic, posts))

    if msg_type == MsgType.ClockStateEvent:
        seq, ts, mode, paused, barrier, _res, speed, bid = _CLOCK_STATE_STRUCT.unpack_from(payload)
        return ClockStateEvent(seq, ts, ClockMode(mode), bool(paused), bool(barrier), speed, bid)

    if msg_type == MsgType.ExternalIndexBroadcast:
        seq, ts, idx_px, weight, vol, flags = _EXT_INDEX_BC_STRUCT.unpack_from(payload)
        return ExternalIndexBroadcast(seq, ts, SetExternalIndexReq(idx_px, weight, vol, flags))

    return None


# Exact struct size map for cross-language parity tests against C++ proto/wire.hpp
STRUCT_SIZES = {
    "WireHeader": WIRE_HEADER_SIZE,
    "NewOrderReq": _NEW_ORDER_STRUCT.size,
    "CancelOrderReq": _CANCEL_ORDER_STRUCT.size,
    "BatchCancelReq": _BATCH_CANCEL_STRUCT.size,
    "ModifyOrderReq": _MODIFY_ORDER_STRUCT.size,
    "SetGuardrailReq": _SET_GUARDRAIL_STRUCT.size,
    "UpdateMMParamsReq": _UPDATE_MM_STRUCT.size,
    "UpdateCrowdSentimentReq": _UPDATE_SENTIMENT_STRUCT.size,
    "RegisterAccountReq": _REGISTER_ACCT_STRUCT.size,
    "SubscribeReq": _SUBSCRIBE_STRUCT.size,
    "InjectShockReq": _INJECT_SHOCK_STRUCT.size,
    "ClockControlReq": _CLOCK_CTRL_STRUCT.size,
    "SetExternalIndexReq": _SET_EXT_INDEX_STRUCT.size,
    "ExternalIndexBroadcast": _EXT_INDEX_BC_STRUCT.size,
    "OrderAck": _ORDER_ACK_STRUCT.size,
    "OrderReject": _ORDER_REJECT_STRUCT.size,
    "TradeEvent": _TRADE_EVENT_STRUCT.size,
    "BookL2Snapshot": _BOOK_SNAP_SIZE,
    "LiquidationEvent": _LIQ_EVENT_STRUCT.size,
    "AccountStateEvent": _ACCT_STATE_STRUCT.size,
    "ShockBroadcast": _SHOCK_BC_STRUCT.size,
    "GuardrailTriggeredEvent": _GUARDRAIL_EV_STRUCT.size,
    "TelemetryEvent": _TELEMETRY_EV_STRUCT.size,
}
