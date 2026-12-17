"""Zero-dependency stdlib asyncio Unified HTTP + RFC 6455 WebSocket Server for SwanPit Studio.

Serves:
  - Static Studio assets from `studio/` (GET /, /styles.css, /js/*.js)
  - REST Replay APIs (GET /api/replays, /api/replay?file=..., /api/health)
  - RFC 6455 WebSocket upgrade (GET /ws or GET / with Upgrade: websocket)
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import os
import struct
import time
import urllib.parse
from typing import Any, Awaitable, Callable, Optional

from .replay_reader import list_replay_files, load_replay_bundle, resolve_replay_path

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

CommandHandler = Callable[[dict[str, Any]], Awaitable[Optional[dict[str, Any]]]]

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_DEFAULT_STUDIO_DIR = os.path.join(_REPO_ROOT, "studio")
_DEFAULT_REPLAYS_DIR = os.path.join(_REPO_ROOT, "replays")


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
    """Unified HTTP static/REST + 25Hz RFC 6455 WebSocket Gateway for SwanPit Studio."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        snapshot_hz: float = 25.0,
        command_handler: Optional[CommandHandler] = None,
        studio_dir: str = _DEFAULT_STUDIO_DIR,
        replays_dir: str = _DEFAULT_REPLAYS_DIR,
        live_mode: bool = True,
    ) -> None:
        self.host = host
        self.port = port
        self.snapshot_interval_s = 1.0 / max(1.0, snapshot_hz)
        self.command_handler = command_handler
        self.studio_dir = studio_dir
        self.replays_dir = replays_dir
        self.live_mode = live_mode
        self.session_id = f"sp-{int(time.time() * 1000)}"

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
                if w.transport is not None:
                    w.transport.abort()
            except Exception:
                pass
        self._clients.clear()
        if self._server is not None:
            self._server.close()
            # Python 3.12+: wait_closed() blocks until all active client handlers finish;
            # abort any lingering keep-alive / WS sockets and bound the wait cleanly.
            if hasattr(self._server, "abort_clients"):
                try:
                    self._server.abort_clients()
                except Exception:
                    pass
            try:
                await asyncio.wait_for(self._server.wait_closed(), timeout=1.0)
            except asyncio.TimeoutError:
                pass
            self._server = None

    @property
    def client_count(self) -> int:
        return len(self._clients)

    async def broadcast(
        self, event_type: str, data: dict[str, Any], throttle_snapshot: bool = False
    ) -> None:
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
            raw_hdr = await reader.readuntil(b"\r\n\r\n")
            lines = raw_hdr.decode("latin-1").split("\r\n")
            if not lines:
                writer.close()
                return
            req_parts = lines[0].split(" ")
            method = req_parts[0] if len(req_parts) >= 1 else "GET"
            target = req_parts[1] if len(req_parts) >= 2 else "/"

            headers: dict[str, str] = {}
            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    headers[k.strip().lower()] = v.strip()

            # Check if client is requesting a WebSocket upgrade
            ws_key = headers.get("sec-websocket-key")
            if ws_key and headers.get("upgrade", "").lower() == "websocket":
                await self._serve_websocket(reader, writer, ws_key)
                return

            # Otherwise serve Studio HTTP static assets & REST replay APIs
            await self._serve_http(writer, method, target)
        except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.CancelledError):
            pass
        finally:
            self._clients.discard(writer)
            try:
                writer.close()
            except OSError:
                pass

    async def _serve_websocket(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, ws_key: str
    ) -> None:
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

        # Immediately push initial snapshot/state if command handler supports get_state
        if self.command_handler is not None:
            init_reply = await self.command_handler({"cmd": "get_state"})
            if init_reply is not None:
                raw = json.dumps(init_reply, ensure_ascii=False).encode("utf-8")
                writer.write(_ws_encode_frame(0x1, raw))
                await writer.drain()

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
            if opcode == 0x1:  # Text JSON command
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

    async def _serve_http(self, writer: asyncio.StreamWriter, method: str, target: str) -> None:
        if method != "GET":
            await self._send_http(writer, "405 Method Not Allowed", "text/plain", b"Method Not Allowed")
            return

        parsed = urllib.parse.urlsplit(target)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            body = json.dumps(
                {
                    "status": "ok",
                    "live_mode": self.live_mode,
                    "ws_clients": self.client_count,
                    "session_id": self.session_id,
                }
            ).encode("utf-8")
            await self._send_http(writer, "200 OK", "application/json; charset=utf-8", body)
            return

        if path == "/api/replays":
            replays = list_replay_files(self.replays_dir)
            body = json.dumps({"replays": replays}, ensure_ascii=False).encode("utf-8")
            await self._send_http(writer, "200 OK", "application/json; charset=utf-8", body)
            return

        if path == "/api/replay":
            rel_id = (query.get("file") or [""])[0]
            resolved = resolve_replay_path(self.replays_dir, rel_id)
            if resolved is None:
                await self._send_http(
                    writer, "404 Not Found", "application/json", b'{"error":"Replay file not found"}'
                )
                return
            try:
                bundle = await asyncio.to_thread(load_replay_bundle, resolved)
                body = json.dumps(bundle, ensure_ascii=False).encode("utf-8")
                await self._send_http(writer, "200 OK", "application/json; charset=utf-8", body)
            except Exception as exc:
                err = json.dumps({"error": str(exc)}).encode("utf-8")
                await self._send_http(writer, "500 Internal Server Error", "application/json", err)
            return

        # Static file serving from studio/
        rel_asset = "index.html" if path in ("/", "") else path.lstrip("/")
        if ".." in rel_asset:
            await self._send_http(writer, "403 Forbidden", "text/plain", b"Forbidden")
            return
        base_dir = os.path.realpath(self.studio_dir)
        file_path = os.path.realpath(os.path.join(base_dir, rel_asset))
        if not file_path.startswith(base_dir) or not os.path.isfile(file_path):
            await self._send_http(writer, "404 Not Found", "text/plain", b"Not Found")
            return

        ctype, _ = mimetypes.guess_type(file_path)
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"

        with open(file_path, "rb") as fh:
            data = fh.read()
        await self._send_http(writer, "200 OK", ctype, data)

    @staticmethod
    async def _send_http(
        writer: asyncio.StreamWriter, status: str, content_type: str, body: bytes
    ) -> None:
        hdr = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store, no-cache, must-revalidate\r\n"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(hdr + body)
        await writer.drain()
