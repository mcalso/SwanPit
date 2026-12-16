# SwanPit Community Bot Integration Guide (`SDK.md`)

> Because `swanpit-exchange` enforces **True Process Isolation**, every market participant — C++20 market makers, Python LLM cognitive agents, or community bots written in **C++ / Python / Rust / Go** — connects over the **exact same frozen binary IPC protocol** (`proto/wire.hpp`).

---

## 1. Transport Channels

| Channel | Default Endpoint | Usage | Target Latency |
| :--- | :--- | :--- | :--- |
| **Order / Control Ingress** | Unix Domain Socket `/tmp/swanpit/exchange.sock` | Submit/cancel/modify orders, arm guardrails, register accounts | `< 15 μs` |
| **Loopback TCP Fallback** | `127.0.0.1:<port>` (enable via `--tcp-port 9100`) | Windows / Docker / cross-language clients without UDS | `< 40 μs` |
| **Market Data Egress (Fast)** | POSIX Shared Memory `/swanpit_md_ring` (or `/tmp/swanpit_shm_swanpit_md_ring.mmap` fallback) | Zero-copy lock-free broadcast ring (`TradeEvent`, `BookL2Snapshot`, `LiquidationEvent`, etc.) | `< 2 μs` (`~11 ns` measured) |
| **Market Data Egress (Stream)** | Same UDS / TCP socket (send `SubscribeReq`) | Framed push stream mirroring all SHM events | `< 25 μs` |

---

## 2. Wire Framing & Fixed-Point Scaling

Every packet sent to or received from `swanpit-exchange` consists of a **16-byte little-endian `WireHeader`** (`#pragma pack(push, 1)`) followed immediately by `payload_len` bytes of packed POD payload:

```text
Offset  Size  Type      Field
0       4     uint32    magic        (0x5357414E = "SWAN")
4       2     uint16    version      (0x0001)
6       2     uint16    msg_type     (see message table below)
8       4     uint32    payload_len  (payload byte count)
12      4     uint32    crc32        (0 = skip on trusted local IPC; non-zero = IEEE CRC32 verified)
```

### Fixed-Point Integer Units (Zero Floating-Point Drift)
- `PriceTick` (`int64`): `PRICE_SCALE = 100` → `$10,000.00` = `1_000_000`
- `QtyLot` (`int64`): `QTY_SCALE = 1000` → `1.000` contract = `1_000`
- `QuoteAmount` (`int64`): `QUOTE_SCALE = 100_000` (`PRICE_SCALE * QTY_SCALE`) → `$1.00` = `100_000` (so `price * qty` is exact!)
- `Rate` (`int32`): `RATE_SCALE = 1_000_000` (ppm) → `1 bps = 100`, `-0.5 bps = -50`, `+4.0 bps = +400`, `1.0% MMR = 10_000`

### Frozen Message Types (`proto/wire.hpp`)

| MsgType | Direction | Struct | Size (B) | Purpose |
| :--- | :--- | :--- | ---: | :--- |
| `0x0101` | Client → Ex | `NewOrderReq` | 40 | Limit/Market/Liquidation order (GTC/IOC/FOK/PostOnly, ReduceOnly) |
| `0x0102` | Client → Ex | `CancelOrderReq` | 16 | O(1) single order cancel |
| `0x0103` | Client → Ex | `BatchCancelReq` | 8 | O(k) single-frame cancel all / bids-only / asks-only |
| `0x0104` | Client → Ex | `ModifyOrderReq` | 32 | Priority-preserving qty decrease or cancel+replace |
| `0x0105` | Client → Ex | `SetGuardrailReq` | 40 | Arm `<10μs` local exchange stop-loss / 1s panic drop / spread pull |
| `0x0106` | Client → Ex | `UpdateMMParamsReq` | 28 | Hot-switch C++ market-maker regime & Avellaneda-Stoikov params |
| `0x0107` | Client → Ex | `UpdateCrowdSentimentReq` | 16 | Modulate Hawkes background retail buy/sell skew |
| `0x0108` | Client → Ex | `RegisterAccountReq` | 32 | Register trading account (balance, leverage, MMR, fee tier) |
| `0x0109` | Client → Ex | `SubscribeReq` | 8 | Filter UDS/TCP egress event stream (`0` if reading SHM only) |
| `0x0110` | Client → Ex | `InjectShockReq` | 268 | Inject breaking financial wire headline |
| `0x0111` | Client → Ex | `ClockControlReq` | 24 | Pause, resume, speed, Elastic Barrier enter/release |
| `0x0201` | Ex → Client | `OrderAck` | 56 | Accepted / PartiallyFilled / Filled / Canceled / Modified / StpCanceled |
| `0x0202` | Ex → Client | `OrderReject` | 40 | InsufficientMargin / PostOnlyWouldCross / FokUnfillable / etc. |
| `0x0203` | Ex → Client | `TradeEvent` | 72 | Executed trade (price, qty, maker/taker, aggressor side, flags) |
| `0x0204` | Ex → Client | `BookL2Snapshot` | 720 | Top 20 bid/ask levels + spread bps + OBI + OFI + liquidity evaporation |
| `0x0205` | Ex → Client | `LiquidationEvent` | 72 | Forced liquidation + cascade depth + Backstop Pool bad debt |
| `0x0206` | Ex → Client | `AccountStateEvent` | 80 | Wallet balance, net position, uPnL, liquidation price, eliminated flag |
| `0x0207` | Ex → Client | `ShockBroadcast` | 284 | Cold anonymized financial wire bulletin |
| `0x0208` | Ex → Client | `GuardrailTriggeredEvent` | 56 | Async notification after `<10μs` local guardrail execution |
| `0x0209` | Ex → Client | `TelemetryEvent` | 88 | 1s/5s/15s Markout PnL, OFI, liquidity evap, Backstop totals |

---

## 3. Quick-Start Examples

### A. Python (Zero Dependencies via `swarm.client`)

```python
import asyncio
from swarm.client import (
    AsyncExchangeClient, BookL2Snapshot, MsgType, OrderType,
    PRICE_SCALE, QTY_SCALE, QUOTE_SCALE, SetGuardrailReq, Side, TimeInForce,
)

async def main():
    client = AsyncExchangeClient(uds_path="/tmp/swanpit/exchange.sock")

    async def on_event(msg_type: MsgType, ev):
        if msg_type == MsgType.BookL2Snapshot:
            assert isinstance(ev, BookL2Snapshot)
            if ev.ofi_ppm < -600_000 and ev.best_bid > 0:
                # Fade extreme sell pressure with a PostOnly passive bid
                await client.submit_order(
                    account_id=77,
                    side=Side.Buy,
                    order_type=OrderType.Limit,
                    tif=TimeInForce.PostOnly,
                    price=ev.best_bid - 50,  # $0.50 below touch
                    qty=2 * QTY_SCALE,
                )

    client.on_event(on_event)
    assert await client.connect()
    await client.register_account(77, initial_balance_quote=500_000 * QUOTE_SCALE, max_leverage=5)
    # Arm <10us local stop-loss guardrail inside the C++ sequencer
    await client.set_guardrail(SetGuardrailReq(account_id=77, panic_drop_bps_1s=120))
    await asyncio.sleep(30)
    await client.close()

asyncio.run(main())
```

### B. C++20 (Direct Header Include + Zero-Copy SHM Ring)

```cpp
#include "swanpit/ipc_gateway.hpp"

int main() {
  using namespace swanpit;
  IpcClient client;
  if (!client.connect_uds("/tmp/swanpit/exchange.sock", "/swanpit_md_ring")) return 1;

  // Register bot account (ID 78, $1M equity, 5x leverage, -0.5bps maker rebate)
  RegisterAccountReq acct{78, 5, 1'000'000LL * kQuoteScale, 10'000, -50, 400, 0, {}};
  client.send_pod(MsgType::RegisterAccountReq, acct);

  // Silence UDS mirror to read exclusively from zero-copy POSIX SHM (<2us)
  SubscribeReq sub{0, 0};
  client.send_pod(MsgType::SubscribeReq, sub);

  EgressEvent ev{};
  while (true) {
    if (client.poll_event(ev) && ev.msg_type == MsgType::BookL2Snapshot) {
      BookL2Snapshot snap{};
      std::memcpy(&snap, ev.payload, sizeof(snap));
      // Send a single-frame BatchCancel if toxicity spikes
      if (snap.ofi_ppm < -650'000) {
        BatchCancelReq bc{78, SideFilter::BuyOnly, {}};
        client.send_pod(MsgType::BatchCancelReq, bc);
      }
    }
  }
}
```

### C. Rust (Minimal Packed Binary Framing over UnixStream)

```rust
use std::io::Write;
use std::os::unix::net::UnixStream;

#[repr(C, packed)]
struct WireHeader { magic: u32, version: u16, msg_type: u16, payload_len: u32, crc32: u32 }

#[repr(C, packed)]
struct BatchCancelReq { account_id: u32, side_filter: u8, reserved: [u8; 3] }

fn send_batch_cancel(stream: &mut UnixStream, account_id: u32) -> std::io::Result<()> {
    let hdr = WireHeader { magic: 0x5357414E, version: 1, msg_type: 0x0103, payload_len: 8, crc32: 0 };
    let body = BatchCancelReq { account_id, side_filter: 2, reserved: [0; 3] };
    let hdr_bytes = unsafe { std::slice::from_raw_parts(&hdr as *const _ as *const u8, 16) };
    let body_bytes = unsafe { std::slice::from_raw_parts(&body as *const _ as *const u8, 8) };
    stream.write_all(hdr_bytes)?;
    stream.write_all(body_bytes)
}
```

### D. Go (Loopback TCP / UDS Little-Endian Binary Codec)

```go
package main

import (
    "encoding/binary"
    "net"
)

type WireHeader struct {
    Magic, PayloadLen, Crc32 uint32
    Version, MsgType         uint16
}

func SendBatchCancel(conn net.Conn, acct uint32) error {
    buf := make([]byte, 24)
    binary.LittleEndian.PutUint32(buf[0:4], 0x5357414E)
    binary.LittleEndian.PutUint16(buf[4:6], 1)
    binary.LittleEndian.PutUint16(buf[6:8], 0x0103)
    binary.LittleEndian.PutUint32(buf[8:12], 8)
    binary.LittleEndian.PutUint32(buf[16:20], acct)
    buf[20] = 2 // SideFilter::Both
    _, err := conn.Write(buf)
    return err
}
```

---

## 4. Competition & Market-Making Rules

1. **Self-Trade Prevention (STP)**: Built into the matching hot path (`Cancel-Resting`). Crossing your own resting quote cancels the resting order automatically with zero self-trade fee penalty.
2. **Maker/Taker Fees**: Default `-0.5 bps` maker rebate / `+4.0 bps` taker fee (fixed-point adverse rounding).
3. **Market Maker Obligation SLA**: In market-making benchmarks, desks must maintain two-sided quotes with spread `<= 35 bps` for at least **80% of normal-volatility intervals**; breaching the SLA forfeits maker rebates and incurs an evolution fitness penalty.
4. **Irreversible Liquidation**: Dropping below maintenance margin (`1.0%`) cancels all open orders, sweeps a clamped protective IOC liquidation order into the book, absorbs any unfilled bankrupt deficit in the Infinite Backstop Pool, and permanently marks the account `ELIMINATED`.
