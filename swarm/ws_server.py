"""Zero-dependency stdlib asyncio RFC 6455 WebSocket Gateway for SwanPit Studio & God Console."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import struct
import time
from typing import Any, Awaitable, Callable, Optional

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

CommandHandler = Callable[[dict[str, Any]], Awaitable[Optional[dict[str, Any]]]]


def _ws_encode_frame(opcode: int, payload: bytes) -> bytes:
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))  # FIN=1
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + payload


async def _ws_read_frame(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    b1, b2 = await reader.readexactly(2)
    opcode = b1 & 0x0F
    masked = (b2 & 0x80) != 0
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    mask_key = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length) if length > 0 else b""
    if masked and payload:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return opcode, payload


class SwanPitWSServer:
    """Broadcasts throttled 25Hz market snapshots + instant cognitive events to Studio clients."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        snapshot_hz: float = 25.0,
        command_handler: Optional[CommandHandler] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.snapshot_interval_s = 1.0 / max(1.0, snapshot_hz)
        self.command_handler = command_handler

        self._server: Optional[asyncio.base_events.Server] = None
        self._clients: set[asyncio.StreamWriter] = set()
        self._last_snapshot_wall = 0.0
        self.bound_port: int = port

    async def start(self) -> int:
        self._server = await asyncio.start_server(self._handle_client, self.host, self.port)
        socks = self._server.sockets
        if socks:
            self.bound_port = int(socks[0].getsockname()[1])
        return self.bound_port

    async def stop(self) -> None:
        for w in list(self._clients):
            try:
                w.write(_ws_encode_frame(0x8, b""))
                w.close()
            except OSError:
                pass
        self._clients.clear()
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def broadcast(self, event_type: str, data: dict[str, Any], throttle_snapshot: bool = False) -> None:
        if not self._clients:
            return
        if throttle_snapshot:
            now = time.monotonic()
            if now - self._last_snapshot_wall < self.snapshot_interval_s:
                return
            self._last_snapshot_wall = now

        msg = json.dumps({"type": event_type, "data": data}, ensure_ascii=False).encode("utf-8")
        frame = _ws_encode_frame(0x1, msg)
        dead: list[asyncio.StreamWriter] = []
        for w in list(self._clients):
            try:
                w.write(frame)
            except OSError:
                dead.append(w)
        for w in dead:
            self._clients.discard(w)
            try:
                w.close()
            except OSError:
                pass

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            # Parse HTTP WebSocket Upgrade request
            raw_hdr = await reader.readuntil(b"\r\n\r\n")
            lines = raw_hdr.decode("latin-1").split("\r\n")
            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            ws_key = headers.get("sec-websocket-key")
            if not ws_key:
                writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                writer.close()
                return

            accept = base64.b64encode(
                hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            resp = (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            )
            writer.write(resp.encode("ascii"))
            await writer.drain()
            self._clients.add(writer)

            while True:
                opcode, payload = await _ws_read_frame(reader)
                if opcode == 0x8:  # Close
                    writer.write(_ws_encode_frame(0x8, b""))
                    await writer.drain()
                    break
                if opcode == 0x9:  # Ping -> Pong
                    writer.write(_ws_encode_frame(0xA, payload))
                    await writer.drain()
                    continue
                if opcode == 0x1:  # Text command from God Console / Studio
                    try:
                        cmd = json.loads(payload.decode("utf-8"))
                    except json.JSONDecodeError:
                        continue
                    if self.command_handler is not None and isinstance(cmd, dict):
                        reply = await self.command_handler(cmd)
                        if reply is not None:
                            raw = json.dumps(reply, ensure_ascii=False).encode("utf-8")
                            writer.write(_ws_encode_frame(0x1, raw))
                            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            self._clients.discard(writer)
            try:
                writer.close()
            except OSError:
                pass
