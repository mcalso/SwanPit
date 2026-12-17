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
import hmac
import json
import mimetypes
import os
import secrets
import struct
import time
import urllib.parse
from typing import Any, Awaitable, Callable, Optional

from .broker import AgentBrokerGateway, BrokerError
from .historical import DEFAULT_SCENARIOS_DIR, list_scenarios
from .replay_reader import list_replay_files, load_replay_bundle, resolve_replay_path
from .vault import AIStudioVault

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_MAX_WS_FRAME_BYTES = 1_048_576          # 1 MiB max incoming WS frame
_MAX_WS_WRITE_BUFFER_BYTES = 2_097_152   # 2 MiB max queued bytes per slow WS client
_MAX_HTTP_HEADER_BYTES = 32_768          # 32 KiB max HTTP header block
_HTTP_IO_TIMEOUT_S = 10.0                # Prevent Slowloris header/body stalls


class _WSFrameTooLargeError(Exception):
    """Raised when an incoming WebSocket frame exceeds _MAX_WS_FRAME_BYTES."""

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


async def _ws_read_frame(
    reader: asyncio.StreamReader, max_bytes: int = _MAX_WS_FRAME_BYTES
) -> tuple[int, bytes]:
    b1, b2 = await reader.readexactly(2)
    opcode = b1 & 0x0F
    masked = (b2 & 0x80) != 0
    length = b2 & 0x7F
    if length == 126:
        length = struct.unpack("!H", await reader.readexactly(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", await reader.readexactly(8))[0]
    if length > max_bytes:
        raise _WSFrameTooLargeError(f"WebSocket frame length {length} exceeds limit {max_bytes}")
    mask_key = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length) if length > 0 else b""
    if masked and payload:
        n = len(payload)
        full_mask = (mask_key * ((n + 3) // 4))[:n]
        payload = (int.from_bytes(payload, "big") ^ int.from_bytes(full_mask, "big")).to_bytes(n, "big")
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
        broker: Optional[AgentBrokerGateway] = None,
        vault: Optional[AIStudioVault] = None,
    ) -> None:
        self.host = host
        self.port = port
        self.snapshot_interval_s = 1.0 / max(1.0, snapshot_hz)
        self.command_handler = command_handler
        self.studio_dir = studio_dir
        self.replays_dir = replays_dir
        self.live_mode = live_mode
        self.broker = broker
        self.vault = vault
        self.session_id = f"sp-{int(time.time() * 1000)}"
        self.auth_token: str = secrets.token_urlsafe(32)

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
                transport = w.transport
                if (
                    transport is None
                    or transport.is_closing()
                    or transport.get_write_buffer_size() > _MAX_WS_WRITE_BUFFER_BYTES
                ):
                    dead.append(w)
                    continue
                w.write(frame)
            except (OSError, RuntimeError):
                dead.append(w)
        for w in dead:
            self._clients.discard(w)
            try:
                w.close()
                if w.transport is not None:
                    w.transport.abort()
            except (OSError, RuntimeError):
                pass

    def _is_allowed_origin(self, origin: str) -> bool:
        raw = (origin or "").strip()
        if not raw or raw.lower() == "null":
            return False
        try:
            parsed = urllib.parse.urlsplit(raw)
        except ValueError:
            return False
        if parsed.scheme not in ("http", "https"):
            return False
        host = (parsed.hostname or "").lower()
        allowed_hosts = {"127.0.0.1", "localhost", "::1", self.host.lower()}
        if host not in allowed_hosts:
            return False
        port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
        return port == self.bound_port

    @staticmethod
    def _extract_cookie(headers: dict[str, str], name: str) -> str:
        raw = headers.get("cookie", "")
        if not raw:
            return ""
        for part in raw.split(";"):
            k, sep, v = part.strip().partition("=")
            if sep and k.strip() == name:
                return v.strip()
        return ""

    def _verify_session_token(
        self, headers: dict[str, str], query: dict[str, list[str]]
    ) -> bool:
        candidates = (
            headers.get("x-swanpit-token", "").strip(),
            (query.get("token") or [""])[0].strip(),
            self._extract_cookie(headers, "swanpit_session"),
        )
        for cand in candidates:
            if cand and hmac.compare_digest(cand, self.auth_token):
                return True
        return False

    async def _handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            raw_hdr = await asyncio.wait_for(
                reader.readuntil(b"\r\n\r\n"), timeout=_HTTP_IO_TIMEOUT_S
            )
            if len(raw_hdr) > _MAX_HTTP_HEADER_BYTES:
                await self._send_http(
                    writer, "431 Request Header Fields Too Large", "text/plain", b"Headers too large"
                )
                return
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

            parsed_target = urllib.parse.urlsplit(target)
            target_query = urllib.parse.parse_qs(parsed_target.query)

            # Check if client is requesting a WebSocket upgrade (enforce Origin + session token!)
            ws_key = headers.get("sec-websocket-key")
            if ws_key and headers.get("upgrade", "").lower() == "websocket":
                origin = headers.get("origin")
                if origin is not None and not self._is_allowed_origin(origin):
                    await self._send_http(
                        writer,
                        "403 Forbidden",
                        "application/json; charset=utf-8",
                        b'{"error":"Cross-origin WebSocket rejected"}',
                    )
                    return
                if not self._verify_session_token(headers, target_query):
                    await self._send_http(
                        writer,
                        "403 Forbidden",
                        "application/json; charset=utf-8",
                        b'{"error":"Missing or invalid SwanPit session token"}',
                    )
                    return
                await self._serve_websocket(reader, writer, ws_key)
                return

            body_bytes = b""
            raw_cl = headers.get("content-length", "0") or "0"
            try:
                content_len = int(raw_cl)
            except ValueError:
                await self._send_http(
                    writer, "400 Bad Request", "application/json", b'{"error":"Invalid Content-Length"}'
                )
                return
            if content_len < 0:
                await self._send_http(
                    writer, "400 Bad Request", "application/json", b'{"error":"Invalid Content-Length"}'
                )
                return
            if content_len > 0:
                if content_len > 262_144:
                    await self._send_http(
                        writer, "413 Payload Too Large", "application/json", b'{"error":"Body too large"}'
                    )
                    return
                body_bytes = await asyncio.wait_for(
                    reader.readexactly(content_len), timeout=_HTTP_IO_TIMEOUT_S
                )

            # Serve Studio HTTP static assets, REST replay APIs, and /v1/* Agent Broker Gateway
            await self._serve_http(writer, method, target, headers, body_bytes)
        except asyncio.LimitOverrunError:
            try:
                await self._send_http(
                    writer, "431 Request Header Fields Too Large", "text/plain", b"Headers too large"
                )
            except (OSError, RuntimeError):
                pass
        except (
            asyncio.IncompleteReadError,
            asyncio.TimeoutError,
            ConnectionError,
            OSError,
            asyncio.CancelledError,
        ):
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

        # Immediately push initial snapshot/state BEFORE registering in self._clients
        # so init_state never races or interleaves with concurrent live broadcasts!
        if self.command_handler is not None:
            init_reply = await self.command_handler({"cmd": "get_state"})
            if init_reply is not None:
                raw = json.dumps(init_reply, ensure_ascii=False).encode("utf-8")
                writer.write(_ws_encode_frame(0x1, raw))
                await writer.drain()

        self._clients.add(writer)

        while True:
            try:
                opcode, payload = await _ws_read_frame(reader)
            except _WSFrameTooLargeError:
                try:
                    writer.write(_ws_encode_frame(0x8, struct.pack("!H", 1009)))
                    await writer.drain()
                except (OSError, RuntimeError):
                    pass
                break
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
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if self.command_handler is not None and isinstance(cmd, dict):
                    reply = await self.command_handler(cmd)
                    if reply is not None:
                        raw = json.dumps(reply, ensure_ascii=False).encode("utf-8")
                        writer.write(_ws_encode_frame(0x1, raw))
                        await writer.drain()

    async def _serve_http(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        target: str,
        headers: dict[str, str],
        body_bytes: bytes,
    ) -> None:
        parsed = urllib.parse.urlsplit(target)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # ---- Per-Account Isolated Broker API Gateway (/v1/*) ----
        if path.startswith("/v1/"):
            await self._serve_broker_api(writer, method, path, query, headers, body_bytes)
            return

        # Reject cross-origin browser requests to local management APIs
        origin = headers.get("origin")
        if path.startswith("/api/") and origin is not None and not self._is_allowed_origin(origin):
            await self._send_http(
                writer,
                "403 Forbidden",
                "application/json; charset=utf-8",
                b'{"error":"Cross-origin API request rejected"}',
            )
            return

        # ---- Local AI Studio Vault API (/api/ai-studio) ----
        if path == "/api/ai-studio":
            await self._serve_vault_api(writer, method, headers, query, body_bytes)
            return

        if method != "GET":
            await self._send_http(writer, "405 Method Not Allowed", "text/plain", b"Method Not Allowed")
            return

        if path == "/api/health":
            payload: dict[str, Any] = {
                "status": "ok",
                "live_mode": self.live_mode,
                "ws_clients": self.client_count,
                "session_id": self.session_id,
                "broker_enabled": self.broker is not None,
            }
            if self.broker is not None:
                payload["broker"] = self.broker.stats()
            body = json.dumps(payload).encode("utf-8")
            await self._send_http(writer, "200 OK", "application/json; charset=utf-8", body)
            return

        if path == "/api/replays":
            replays = list_replay_files(self.replays_dir)
            body = json.dumps({"replays": replays}, ensure_ascii=False).encode("utf-8")
            await self._send_http(writer, "200 OK", "application/json; charset=utf-8", body)
            return

        if path == "/api/scenarios":
            scenarios = list_scenarios(DEFAULT_SCENARIOS_DIR)
            body = json.dumps({"scenarios": scenarios}, ensure_ascii=False).encode("utf-8")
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
        try:
            in_studio = os.path.commonpath([base_dir, file_path]) == base_dir
        except ValueError:
            in_studio = False
        if not in_studio or not os.path.isfile(file_path):
            await self._send_http(writer, "404 Not Found", "text/plain", b"Not Found")
            return

        ctype, _ = mimetypes.guess_type(file_path)
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "application/json"):
            ctype = f"{ctype}; charset=utf-8"

        with open(file_path, "rb") as fh:
            data = fh.read()

        extra_headers: list[str] = []
        if rel_asset == "index.html":
            meta_tag = f'  <meta name="swanpit-token" content="{self.auth_token}" />\n</head>'.encode("utf-8")
            if b"</head>" in data:
                data = data.replace(b"</head>", meta_tag, 1)
            extra_headers.append(
                f"Set-Cookie: swanpit_session={self.auth_token}; HttpOnly; SameSite=Strict; Path=/"
            )
        await self._send_http(writer, "200 OK", ctype, data, extra_headers=extra_headers)

    async def _serve_vault_api(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        headers: dict[str, str],
        query: dict[str, list[str]],
        body_bytes: bytes,
    ) -> None:
        if self.vault is None:
            await self._send_http(
                writer,
                "503 Service Unavailable",
                "application/json; charset=utf-8",
                b'{"error":"AI Studio vault unavailable in offline replay mode"}',
            )
            return

        if method == "GET":
            body = json.dumps(self.vault.public_state(), ensure_ascii=False).encode("utf-8")
            await self._send_http(writer, "200 OK", "application/json; charset=utf-8", body)
            return

        if method == "POST":
            ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                await self._send_http(
                    writer,
                    "415 Unsupported Media Type",
                    "application/json; charset=utf-8",
                    b'{"ok":false,"error":"Content-Type must be application/json"}',
                )
                return
            if not self._verify_session_token(headers, query):
                await self._send_http(
                    writer,
                    "403 Forbidden",
                    "application/json; charset=utf-8",
                    b'{"ok":false,"error":"Missing or invalid SwanPit session token"}',
                )
                return
            try:
                req_json = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}
                if not isinstance(req_json, dict):
                    raise ValueError("Request body must be a JSON object")
                persist = bool(req_json.get("persist", True))
                save_keys = req_json.get("save_keys") if "save_keys" in req_json else None
                updated = self.vault.update_state(req_json, persist=persist, save_keys=save_keys)
                resp = json.dumps(
                    {"ok": True, "persisted": persist, "state": updated},
                    ensure_ascii=False,
                ).encode("utf-8")
                await self._send_http(writer, "200 OK", "application/json; charset=utf-8", resp)
            except (json.JSONDecodeError, ValueError, TypeError, OSError) as exc:
                err = json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False).encode("utf-8")
                await self._send_http(writer, "400 Bad Request", "application/json; charset=utf-8", err)
            return

        await self._send_http(writer, "405 Method Not Allowed", "application/json", b'{"error":"Method Not Allowed"}')

    async def _serve_broker_api(
        self,
        writer: asyncio.StreamWriter,
        method: str,
        path: str,
        query: dict[str, list[str]],
        headers: dict[str, str],
        body_bytes: bytes,
    ) -> None:
        status_text_map = {
            200: "200 OK",
            400: "400 Bad Request",
            401: "401 Unauthorized",
            403: "403 Forbidden",
            404: "404 Not Found",
            405: "405 Method Not Allowed",
            409: "409 Conflict",
            503: "503 Service Unavailable",
        }
        if self.broker is None:
            await self._send_http(
                writer,
                "503 Service Unavailable",
                "application/json; charset=utf-8",
                b'{"error":"Broker API unavailable in offline replay mode"}',
            )
            return

        auth = headers.get("authorization") or headers.get("x-api-key")
        req_json: dict[str, Any] = {}
        if body_bytes:
            try:
                parsed_body = json.loads(body_bytes.decode("utf-8"))
                if isinstance(parsed_body, dict):
                    req_json = parsed_body
            except json.JSONDecodeError:
                await self._send_http(
                    writer,
                    "400 Bad Request",
                    "application/json; charset=utf-8",
                    b'{"error":"Invalid JSON request body"}',
                )
                return

        try:
            res: dict[str, Any]
            if method == "GET" and path == "/v1/me":
                res = self.broker.get_my_account(auth)
            elif method == "GET" and path == "/v1/market":
                res = self.broker.get_public_market(auth)
            elif method == "GET" and path == "/v1/wire":
                res = self.broker.get_wire_feed(auth, respect_delay=True)
            elif method == "GET" and path == "/v1/square":
                limit = int((query.get("limit") or ["6"])[0])
                res = self.broker.get_square(auth, limit=limit)
            elif method == "GET" and path == "/v1/snapshot":
                res = self.broker.get_scoped_snapshot(auth, respect_wire_delay=True)
            elif method == "POST" and path == "/v1/arena/register":
                res = await self.broker.register_external_agent(
                    agent_id=str(req_json.get("agent_id", "")),
                    tier=int(req_json.get("tier", 2)),
                    initial_balance_usd=int(req_json.get("initial_balance_usd", 500_000)),
                    max_leverage=int(req_json.get("max_leverage", 5)),
                )
            elif method == "POST" and path == "/v1/orders":
                # NOTE: Any client-supplied account_id in req_json is completely ignored!
                res = await self.broker.submit_order(
                    auth,
                    side=str(req_json.get("side", "")),
                    order_type=str(req_json.get("order_type", "market")),
                    qty=req_json.get("qty"),
                    size_pct=req_json.get("size_pct"),
                    price=req_json.get("price"),
                    price_offset_bps=float(req_json.get("price_offset_bps", 0.0)),
                    reduce_only=bool(req_json.get("reduce_only", False)),
                )
            elif method == "POST" and path == "/v1/cancel_all":
                res = await self.broker.cancel_all(auth)
            elif method == "POST" and path == "/v1/guardrail":
                res = await self.broker.set_guardrail(
                    auth,
                    stop_loss_tick=int(req_json.get("stop_loss_tick", 0)),
                    take_profit_tick=int(req_json.get("take_profit_tick", 0)),
                    panic_drop_bps_1s=int(req_json.get("panic_drop_bps_1s", 0)),
                    pull_if_spread_bps_gt=int(req_json.get("pull_if_spread_bps_gt", 0)),
                    exit_ratio_ppm=int(round(float(req_json.get("exit_ratio", 1.0)) * 1_000_000)),
                    cooldown_ms=int(req_json.get("cooldown_ms", 1000)),
                )
            elif method == "POST" and path == "/v1/mm/params":
                res = await self.broker.update_mm_params(
                    auth,
                    regime_mode=str(req_json.get("regime_mode", "NORMAL")),
                    base_spread_bps_x100=int(round(float(req_json.get("base_spread_bps", 2.5)) * 100)),
                    spread_mult_ppm=int(round(float(req_json.get("spread_mult", 1.0)) * 1_000_000)),
                    inventory_skew_gamma_ppm=int(round(float(req_json.get("gamma", 0.15)) * 1_000_000)),
                    depth_scale_ppm=int(round(float(req_json.get("depth_scale", 1.0)) * 1_000_000)),
                    toxicity_threshold_ppm=int(round(float(req_json.get("toxicity_threshold", 0.7)) * 1_000_000)),
                )
            elif method == "POST" and path == "/v1/square":
                res = await self.broker.post_square(
                    auth,
                    text=str(req_json.get("text", "")),
                    sentiment=float(req_json.get("sentiment", 0.0)),
                )
            else:
                await self._send_http(
                    writer,
                    "404 Not Found",
                    "application/json; charset=utf-8",
                    b'{"error":"Unknown /v1 broker route or method"}',
                )
                return

            payload = json.dumps(res, ensure_ascii=False).encode("utf-8")
            await self._send_http(writer, "200 OK", "application/json; charset=utf-8", payload)
        except BrokerError as exc:
            st_line = status_text_map.get(exc.status_code, f"{exc.status_code} Error")
            err = json.dumps({"error": exc.message, "status": exc.status_code}, ensure_ascii=False).encode("utf-8")
            await self._send_http(writer, st_line, "application/json; charset=utf-8", err)
        except (ValueError, TypeError) as exc:
            err = json.dumps({"error": str(exc), "status": 400}, ensure_ascii=False).encode("utf-8")
            await self._send_http(writer, "400 Bad Request", "application/json; charset=utf-8", err)

    @staticmethod
    async def _send_http(
        writer: asyncio.StreamWriter,
        status: str,
        content_type: str,
        body: bytes,
        *,
        extra_headers: Optional[list[str]] = None,
    ) -> None:
        extra_block = "".join(f"{h}\r\n" for h in (extra_headers or ()))
        hdr = (
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "X-Content-Type-Options: nosniff\r\n"
            "X-Frame-Options: DENY\r\n"
            "Cache-Control: no-store, no-cache, must-revalidate\r\n"
            f"{extra_block}"
            "Connection: close\r\n\r\n"
        ).encode("ascii")
        writer.write(hdr + body)
        await writer.drain()
