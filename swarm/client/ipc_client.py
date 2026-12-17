"""Async Unix Domain Socket / Loopback TCP + optional SHM IPC client for swanpit-exchange."""

from __future__ import annotations

import asyncio
import mmap
import os
import struct
import sys
import zlib
from typing import Any, Awaitable, Callable, Optional

from .wire import (
    BatchCancelReq,
    CancelOrderReq,
    ClockCommand,
    ClockControlReq,
    ClockMode,
    InjectShockReq,
    MMRegimeMode,
    ModifyOrderReq,
    MsgType,
    NewOrderReq,
    OrderType,
    RATE_SCALE,
    RegisterAccountReq,
    SetExternalIndexReq,
    SetGuardrailReq,
    Side,
    SideFilter,
    SubscribeReq,
    TimeInForce,
    UpdateCrowdSentimentReq,
    UpdateMMParamsReq,
    WIRE_HEADER_SIZE,
    decode_event,
    decode_header,
    encode_frame,
)

EventCallback = Callable[[MsgType, Any], Awaitable[None] | None]

_SHM_MAGIC = 0x53574D44  # "SWMD"
_SHM_HDR_STRUCT = struct.Struct("<IIIIQ")
_SHM_WRITE_SEQ_OFFSET = 64
_SHM_SLOTS_OFFSET = 128
_SHM_SLOT_HDR_STRUCT = struct.Struct("<QHHI")


class ShmMarketDataReader:
    """Zero-copy reader for swanpit-exchange's lock-free SHM broadcast ring (file fallback compatible)."""

    def __init__(self) -> None:
        self._fd: int = -1
        self._mm: Optional[mmap.mmap] = None
        self._slot_count: int = 0
        self._slot_stride: int = 0
        self._read_seq: int = 0

    @staticmethod
    def _fallback_path(shm_name: str) -> str:
        sanitized = shm_name.replace("/", "_")
        return f"/tmp/swanpit_shm{sanitized}.mmap"

    def open(self, shm_name: str, start_from_latest: bool = False) -> bool:
        self.close()
        fb_path = self._fallback_path(shm_name)
        if not os.path.exists(fb_path):
            return False
        try:
            fd = os.open(fb_path, os.O_RDONLY)
            size = os.fstat(fd).st_size
            mm = mmap.mmap(fd, size, access=mmap.ACCESS_READ)
            magic, version, slot_count, slot_stride, _created = _SHM_HDR_STRUCT.unpack_from(mm, 0)
            if magic != _SHM_MAGIC or version != 1 or slot_count == 0:
                mm.close()
                os.close(fd)
                return False
            self._fd = fd
            self._mm = mm
            self._slot_count = slot_count
            self._slot_stride = slot_stride
            if start_from_latest:
                self._read_seq = struct.unpack_from("<Q", mm, _SHM_WRITE_SEQ_OFFSET)[0]
            else:
                self._read_seq = 0
            return True
        except OSError:
            self.close()
            return False

    def close(self) -> None:
        if self._mm is not None:
            self._mm.close()
            self._mm = None
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1

    @property
    def is_open(self) -> bool:
        return self._mm is not None

    def try_read(self) -> Optional[tuple[MsgType, Any]]:
        if self._mm is None:
            return None
        mm = self._mm
        mask = self._slot_count - 1
        for _ in range(4):
            latest = struct.unpack_from("<Q", mm, _SHM_WRITE_SEQ_OFFSET)[0]
            if self._read_seq >= latest:
                return None
            if latest - self._read_seq >= self._slot_count:
                self._read_seq = latest - (self._slot_count // 2)
            next_seq = self._read_seq + 1
            slot_off = _SHM_SLOTS_OFFSET + (next_seq & mask) * self._slot_stride
            s1, raw_type, _res, plen = _SHM_SLOT_HDR_STRUCT.unpack_from(mm, slot_off)
            if s1 != next_seq * 2:
                continue
            payload_off = slot_off + _SHM_SLOT_HDR_STRUCT.size
            payload = bytes(mm[payload_off : payload_off + plen])
            s2 = struct.unpack_from("<Q", mm, slot_off)[0]
            if s2 != s1:
                continue
            self._read_seq = next_seq
            mt = MsgType(raw_type)
            return mt, decode_event(mt, payload)
        return None


class AsyncExchangeClient:
    """Async binary IPC client to Process 1 (swanpit-exchange) over UDS or loopback TCP."""

    def __init__(
        self,
        uds_path: str = "/tmp/swanpit/exchange.sock",
        tcp_host: Optional[str] = None,
        tcp_port: int = 0,
        shm_name: str = "/swanpit_md_ring",
        verify_crc: bool = False,
    ) -> None:
        self.uds_path = uds_path
        self.tcp_host = tcp_host
        self.tcp_port = tcp_port
        self.shm_name = shm_name
        self.verify_crc = verify_crc

        self._reader: Optional[asyncio.StreamReader] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._send_lock = asyncio.Lock()
        self._recv_task: Optional[asyncio.Task[None]] = None
        self._callbacks: list[EventCallback] = []
        self._connected = False
        self._client_oid_seq = 500_000

    @property
    def is_connected(self) -> bool:
        return self._connected and self._writer is not None

    def on_event(self, cb: EventCallback) -> None:
        self._callbacks.append(cb)

    def next_client_order_id(self) -> int:
        self._client_oid_seq += 1
        return self._client_oid_seq

    async def connect(self, timeout_s: float = 5.0, retry_interval_s: float = 0.1) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout_s
        while True:
            try:
                if self.tcp_host and self.tcp_port > 0:
                    reader, writer = await asyncio.open_connection(self.tcp_host, self.tcp_port)
                else:
                    reader, writer = await asyncio.open_unix_connection(self.uds_path)
                self._reader = reader
                self._writer = writer
                self._connected = True
                # Subscribe to all event streams over UDS/TCP
                await self.send(MsgType.SubscribeReq, SubscribeReq(0xFFFFFFFF, 0))
                self._recv_task = asyncio.create_task(self._recv_loop())
                return True
            except OSError:
                if asyncio.get_running_loop().time() >= deadline:
                    return False
                await asyncio.sleep(retry_interval_s)

    async def close(self) -> None:
        self._connected = False
        if self._recv_task is not None:
            task = self._recv_task
            self._recv_task = None
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        lock_acquired = False
        try:
            await asyncio.wait_for(self._send_lock.acquire(), timeout=0.5)
            lock_acquired = True
        except asyncio.TimeoutError:
            pass
        try:
            writer = self._writer
            self._writer = None
            self._reader = None
            if writer is not None:
                try:
                    writer.close()
                    await writer.wait_closed()
                except (OSError, RuntimeError):
                    pass
        finally:
            if lock_acquired:
                self._send_lock.release()

    async def send(self, msg_type: MsgType, req: Any) -> None:
        if not self._writer or not self._connected:
            raise ConnectionError("Not connected to swanpit-exchange")
        frame = encode_frame(msg_type, req, with_crc=self.verify_crc)
        async with self._send_lock:
            if not self._writer or not self._connected:
                raise ConnectionError("Not connected to swanpit-exchange")
            self._writer.write(frame)
            await self._writer.drain()

    # High-level typed IPC operations
    async def register_account(
        self,
        account_id: int,
        initial_balance_quote: int,
        max_leverage: int = 10,
        mmr_ppm: int = 10_000,
        maker_fee_ppm: int = -50,
        taker_fee_ppm: int = 400,
        role_flags: int = 0,
    ) -> None:
        await self.send(
            MsgType.RegisterAccountReq,
            RegisterAccountReq(
                account_id=account_id,
                max_leverage=max_leverage,
                initial_balance=initial_balance_quote,
                mmr_ppm=mmr_ppm,
                maker_fee_ppm=maker_fee_ppm,
                taker_fee_ppm=taker_fee_ppm,
                role_flags=role_flags,
            ),
        )

    async def submit_order(
        self,
        account_id: int,
        side: Side,
        order_type: OrderType,
        tif: TimeInForce,
        price: int,
        qty: int,
        flags: int = 0,
        virtual_delay_ns: int = 0,
    ) -> int:
        coid = self.next_client_order_id()
        await self.send(
            MsgType.NewOrderReq,
            NewOrderReq(
                client_order_id=coid,
                account_id=account_id,
                side=side,
                order_type=order_type,
                tif=tif,
                price=price,
                qty=qty,
                flags=flags,
                virtual_delay_ns=virtual_delay_ns,
            ),
        )
        return coid

    async def cancel_order(self, account_id: int, order_id: int) -> None:
        await self.send(MsgType.CancelOrderReq, CancelOrderReq(account_id, order_id))

    async def batch_cancel(self, account_id: int, side_filter: SideFilter = SideFilter.Both) -> None:
        await self.send(MsgType.BatchCancelReq, BatchCancelReq(account_id, side_filter))

    async def modify_order(
        self, account_id: int, order_id: int, new_price: int, new_qty: int
    ) -> None:
        await self.send(
            MsgType.ModifyOrderReq, ModifyOrderReq(account_id, order_id, new_price, new_qty)
        )

    async def set_guardrail(self, req: SetGuardrailReq) -> None:
        await self.send(MsgType.SetGuardrailReq, req)

    async def update_mm_params(self, req: UpdateMMParamsReq) -> None:
        await self.send(MsgType.UpdateMMParamsReq, req)

    async def update_crowd_sentiment(
        self, sentiment_ppm: int, panic_ppm: int, active_posts: int
    ) -> None:
        await self.send(
            MsgType.UpdateCrowdSentimentReq,
            UpdateCrowdSentimentReq(sentiment_ppm, panic_ppm, active_posts),
        )

    async def inject_shock(self, shock_id: int, headline: str) -> None:
        await self.send(MsgType.InjectShockReq, InjectShockReq(shock_id, headline))

    async def clock_control(
        self,
        command: ClockCommand,
        clock_mode: ClockMode = ClockMode.RealtimeTheatre,
        speed_ppm: int = RATE_SCALE,
        barrier_id: int = 0,
        step_ns: int = 0,
    ) -> None:
        await self.send(
            MsgType.ClockControlReq,
            ClockControlReq(command, clock_mode, speed_ppm, barrier_id, step_ns),
        )

    async def set_external_index(
        self,
        index_price: int,
        anchor_weight_ppm: int = 850_000,
        volatility_bps: int = 0,
        mode_flags: int = 0x03,
    ) -> None:
        await self.send(
            MsgType.SetExternalIndexReq,
            SetExternalIndexReq(
                index_price=index_price,
                anchor_weight_ppm=anchor_weight_ppm,
                volatility_bps=volatility_bps,
                mode_flags=mode_flags,
            ),
        )

    async def _recv_loop(self) -> None:
        assert self._reader is not None
        try:
            while self._connected:
                hdr_bytes = await self._reader.readexactly(WIRE_HEADER_SIZE)
                _, _, msg_type, payload_len, crc = decode_header(hdr_bytes)
                payload = await self._reader.readexactly(payload_len) if payload_len > 0 else b""
                if crc != 0 and (zlib.crc32(payload) & 0xFFFFFFFF) != crc:
                    continue
                ev = decode_event(msg_type, payload)
                if ev is None:
                    continue
                for cb in list(self._callbacks):
                    try:
                        res = cb(msg_type, ev)
                        if asyncio.iscoroutine(res):
                            await res
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        print(
                            f"[swanpit-ipc] Event callback error on msg_type=0x{int(msg_type):04x}: {exc}",
                            file=sys.stderr,
                            flush=True,
                        )
        except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.CancelledError):
            self._connected = False
