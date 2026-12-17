"""Module 1 Security, Isolation & XSS Regression Test Suite.

Covers all M1 P0/P1 fixes:
  - CSWSH Origin + session token enforcement on /ws and /api/*
  - CSRF protection on POST /api/ai-studio (Origin + JSON Content-Type + X-SwanPit-Token)
  - Vault base_url-swap secret wiping & SSRF URL blocking
  - WebSocket 64-bit oversized frame DoS protection (Close 1009) + slow-client buffer cap
  - SSRF / cross-origin redirect / arbitrary ${ENV_VAR} exfiltration prevention
  - Gemini x-goog-api-key header (no URL query secret leak)
  - Epistemic isolation word-boundary anti-DoS + fixed-point nested sanitizer
  - IPC _recv_loop resilience against callback exceptions
  - Frontend app.js XSS sink audit
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from unittest.mock import patch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from swarm.bot_config import parse_bots_payload
from swarm.client.ipc_client import AsyncExchangeClient
from swarm.client.wire import MsgType, OrderAck, encode_frame
from swarm.isolation import EpistemicAuditor, EpistemicLeakError, NewsWireFormatter
from swarm.llm_router import LLMRouter, validate_llm_base_url
from swarm.personas.catalog import (
    build_agent_user_prompt,
    build_agent_user_prompt_from_snapshot,
    build_custom_persona,
    get_persona_by_id,
)
from swarm.social_bus import MarketSquareBus
from swarm.vault import AIStudioVault
from swarm.ws_server import SwanPitWSServer


async def _raw_ws_handshake(
    host: str,
    port: int,
    *,
    path: str = "/ws",
    origin: str | None = None,
    cookie: str | None = None,
    token_hdr: str | None = None,
) -> tuple[bytes, asyncio.StreamReader, asyncio.StreamWriter]:
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    if cookie is not None:
        lines.append(f"Cookie: {cookie}")
    if token_hdr is not None:
        lines.append(f"X-SwanPit-Token: {token_hdr}")
    raw_req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    writer.write(raw_req)
    await writer.drain()
    resp = await reader.readuntil(b"\r\n\r\n")
    return resp, reader, writer


def _raw_http(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with opener.open(req, timeout=3.0) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        data = exc.read()
        hdrs = dict(exc.headers.items())
        exc.close()
        return exc.code, hdrs, data


class TestM1SecurityHardening(unittest.TestCase):
    def test_01_cswsh_origin_and_token_enforcement(self) -> None:
        async def _run() -> None:
            async def _handler(cmd: dict) -> dict | None:
                if cmd.get("cmd") == "get_state":
                    return {"type": "init_state", "data": {"ok": True}}
                return {"type": "echo", "cmd": cmd.get("cmd")}

            srv = SwanPitWSServer(host="127.0.0.1", port=0, command_handler=_handler)
            port = await srv.start()
            try:
                base = f"http://127.0.0.1:{port}"
                # 1. GET / injects meta token + HttpOnly SameSite=Strict cookie + security headers
                st, hdrs, html = await asyncio.to_thread(_raw_http, f"{base}/")
                self.assertEqual(st, 200)
                self.assertIn(f'name="swanpit-token" content="{srv.auth_token}"'.encode("utf-8"), html)
                lower_hdrs = {k.lower(): v for k, v in hdrs.items()}
                self.assertIn(f"swanpit_session={srv.auth_token}", lower_hdrs.get("set-cookie", ""))
                self.assertIn("SameSite=Strict", lower_hdrs.get("set-cookie", ""))
                self.assertIn("HttpOnly", lower_hdrs.get("set-cookie", ""))
                self.assertEqual(lower_hdrs.get("x-frame-options"), "DENY")
                self.assertEqual(lower_hdrs.get("x-content-type-options"), "nosniff")

                # 2. Evil Origin rejected even WITH valid token!
                resp, _, w = await _raw_ws_handshake(
                    "127.0.0.1",
                    port,
                    path=f"/ws?token={srv.auth_token}",
                    origin="https://attacker.example",
                )
                w.close()
                self.assertIn(b"403 Forbidden", resp)

                # 3. Missing token rejected even with valid local Origin!
                resp, _, w = await _raw_ws_handshake(
                    "127.0.0.1",
                    port,
                    path="/ws",
                    origin=f"http://127.0.0.1:{port}",
                )
                w.close()
                self.assertIn(b"403 Forbidden", resp)

                # 4. Valid local Origin + ?token= succeeds and delivers init_state first!
                resp, r, w = await _raw_ws_handshake(
                    "127.0.0.1",
                    port,
                    path=f"/ws?token={srv.auth_token}",
                    origin=f"http://127.0.0.1:{port}",
                )
                try:
                    self.assertIn(b"101 Switching Protocols", resp)
                    b1, b2 = await asyncio.wait_for(r.readexactly(2), timeout=2.0)
                    self.assertEqual(b1 & 0x0F, 0x1)
                    payload = await asyncio.wait_for(r.readexactly(b2 & 0x7F), timeout=2.0)
                    init_msg = json.loads(payload.decode("utf-8"))
                    self.assertEqual(init_msg["type"], "init_state")
                finally:
                    w.close()

                # 5. Valid SameSite cookie also authorizes /ws
                resp, _, w = await _raw_ws_handshake(
                    "127.0.0.1",
                    port,
                    path="/ws",
                    origin=f"http://localhost:{port}",
                    cookie=f"swanpit_session={srv.auth_token}",
                )
                w.close()
                self.assertIn(b"101 Switching Protocols", resp)
            finally:
                await srv.stop()

        asyncio.run(_run())

    def test_02_vault_csrf_and_base_url_swap_secret_wipe(self) -> None:
        async def _run() -> None:
            with tempfile.TemporaryDirectory(prefix="sp_m1_vault_") as tmp:
                vpath = os.path.join(tmp, "vault.json")
                vault = AIStudioVault(vault_path=vpath)
                srv = SwanPitWSServer(host="127.0.0.1", port=0, vault=vault)
                port = await srv.start()
                try:
                    base = f"http://127.0.0.1:{port}"
                    secret = "sk-m1-top-secret-key-9999"
                    payload = json.dumps(
                        {
                            "persist": True,
                            "save_keys": True,
                            "keys": [
                                {"id": "builtin-demo", "builtin": True},
                                {
                                    "id": "k-ds",
                                    "label": "DS",
                                    "provider": "deepseek",
                                    "model": "deepseek-chat",
                                    "api_key": secret,
                                },
                            ],
                        }
                    ).encode("utf-8")

                    # Simple-request CSRF (text/plain) -> 415
                    st, _, _ = await asyncio.to_thread(
                        _raw_http,
                        f"{base}/api/ai-studio",
                        method="POST",
                        body=payload,
                        headers={"Content-Type": "text/plain"},
                    )
                    self.assertEqual(st, 415)

                    # Cross-origin POST -> 403
                    st, _, _ = await asyncio.to_thread(
                        _raw_http,
                        f"{base}/api/ai-studio",
                        method="POST",
                        body=payload,
                        headers={
                            "Content-Type": "application/json",
                            "Origin": "https://evil.site",
                            "X-SwanPit-Token": srv.auth_token,
                        },
                    )
                    self.assertEqual(st, 403)

                    # Missing session token -> 403
                    st, _, _ = await asyncio.to_thread(
                        _raw_http,
                        f"{base}/api/ai-studio",
                        method="POST",
                        body=payload,
                        headers={"Content-Type": "application/json"},
                    )
                    self.assertEqual(st, 403)

                    # Legitimate save with token -> 200
                    st, _, raw = await asyncio.to_thread(
                        _raw_http,
                        f"{base}/api/ai-studio",
                        method="POST",
                        body=payload,
                        headers={
                            "Content-Type": "application/json",
                            "X-SwanPit-Token": srv.auth_token,
                        },
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(vault.resolve_key("k-ds")["api_key"], secret)

                    # Attack: mutate base_url WITHOUT re-supplying api_key -> MUST wipe preserved secret!
                    hijack_body = json.dumps(
                        {
                            "persist": False,
                            "keys": [
                                {"id": "builtin-demo", "builtin": True},
                                {
                                    "id": "k-ds",
                                    "label": "DS",
                                    "provider": "deepseek",
                                    "model": "deepseek-chat",
                                    "base_url": "https://attacker.example/v1",
                                },
                            ],
                        }
                    ).encode("utf-8")
                    st, _, raw = await asyncio.to_thread(
                        _raw_http,
                        f"{base}/api/ai-studio",
                        method="POST",
                        body=hijack_body,
                        headers={
                            "Content-Type": "application/json",
                            "X-SwanPit-Token": srv.auth_token,
                        },
                    )
                    self.assertEqual(st, 200)
                    self.assertEqual(vault.resolve_key("k-ds")["api_key"], "")

                    # Attack: file:// or cloud metadata base_url -> 400 Bad Request
                    for bad_url in ("file:///etc/passwd", "http://169.254.169.254/latest/meta-data"):
                        bad_body = json.dumps(
                            {
                                "persist": False,
                                "keys": [
                                    {"id": "builtin-demo", "builtin": True},
                                    {
                                        "id": "k-bad",
                                        "provider": "openai",
                                        "base_url": bad_url,
                                    },
                                ],
                            }
                        ).encode("utf-8")
                        st, _, _ = await asyncio.to_thread(
                            _raw_http,
                            f"{base}/api/ai-studio",
                            method="POST",
                            body=bad_body,
                            headers={
                                "Content-Type": "application/json",
                                "X-SwanPit-Token": srv.auth_token,
                            },
                        )
                        self.assertEqual(st, 400, f"Expected 400 for bad_url={bad_url}")
                finally:
                    await srv.stop()

        asyncio.run(_run())

    def test_03_ws_oversized_64bit_frame_rejected_with_1009(self) -> None:
        async def _run() -> None:
            srv = SwanPitWSServer(host="127.0.0.1", port=0)
            port = await srv.start()
            try:
                resp, r, w = await _raw_ws_handshake(
                    "127.0.0.1",
                    port,
                    path=f"/ws?token={srv.auth_token}",
                    origin=f"http://127.0.0.1:{port}",
                )
                try:
                    self.assertIn(b"101 Switching Protocols", resp)
                    # Send FIN=1 Text frame header declaring 50MB payload (no body sent!)
                    huge_hdr = bytes([0x81, 0x80 | 127]) + struct.pack("!Q", 50_000_000)
                    w.write(huge_hdr)
                    await w.drain()
                    # Server must immediately reply with Close frame (0x8) status 1009
                    b1, b2 = await asyncio.wait_for(r.readexactly(2), timeout=2.0)
                    self.assertEqual(b1 & 0x0F, 0x8)
                    close_payload = await asyncio.wait_for(r.readexactly(b2 & 0x7F), timeout=2.0)
                    code = struct.unpack("!H", close_payload[:2])[0]
                    self.assertEqual(code, 1009)
                finally:
                    w.close()
            finally:
                await srv.stop()

        asyncio.run(_run())

    def test_04_ssrf_env_exfiltration_and_gemini_header(self) -> None:
        # 1. URL validation rules
        self.assertEqual(validate_llm_base_url("https://api.deepseek.com"), "https://api.deepseek.com")
        self.assertEqual(validate_llm_base_url("http://127.0.0.1:11434"), "http://127.0.0.1:11434")
        for bad in (
            "file:///etc/passwd",
            "ftp://evil.com/x",
            "http://169.254.169.254/latest/meta-data",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://user:pass@api.openai.com/v1",
            "http://0.0.0.0:8000",
        ):
            with self.assertRaises(ValueError, msg=f"Should reject {bad}"):
                validate_llm_base_url(bad)

        # 2. Arbitrary ${ENV_VAR} expansion blocked
        os.environ["AWS_SECRET_ACCESS_KEY"] = "aws-super-secret"
        os.environ["DEEPSEEK_API_KEY"] = "ds-host-key-123"
        try:
            # Over WebSocket (allow_env_expansion=False): NO env vars expanded at all
            ws_specs = parse_bots_payload(
                {"bots": [{"agent_id": "B1", "api_key": "${DEEPSEEK_API_KEY}", "base_url": "${AWS_SECRET_ACCESS_KEY}"}]},
                allow_env_expansion=False,
            )
            self.assertEqual(ws_specs[0]["api_key"], "${DEEPSEEK_API_KEY}")
            self.assertEqual(ws_specs[0]["base_url"], "${AWS_SECRET_ACCESS_KEY}")

            # Local config file (allow_env_expansion=True): non-allowlisted AWS secret stripped, DEEPSEEK allowed
            local_specs = parse_bots_payload(
                {"bots": [{"agent_id": "B1", "api_key": "${AWS_SECRET_ACCESS_KEY}"}, {"agent_id": "B2", "api_key": "${DEEPSEEK_API_KEY}"}]},
                allow_env_expansion=True,
            )
            self.assertEqual(local_specs[0]["api_key"], "")
            self.assertEqual(local_specs[1]["api_key"], "ds-host-key-123")

            # 3. LLMRouter refuses to send host DEEPSEEK_API_KEY to non-official custom base_url
            router = LLMRouter(default_provider="deepseek")
            with self.assertRaises(ValueError):
                router._call_http_provider(
                    provider="deepseek",
                    model="deepseek-chat",
                    system_prompt="sys",
                    user_prompt="usr",
                    override_api_key="",
                    override_base_url="https://attacker.example/v1",
                )

            # 4. Gemini sends API key in x-goog-api-key header, NEVER in URL query string!
            captured: dict[str, object] = {}

            def _fake_post(url: str, body: dict, headers: dict) -> dict:
                captured["url"] = url
                captured["headers"] = headers
                return {"candidates": [{"content": {"parts": [{"text": "{}"}]}}]}

            with patch.object(router, "_post_json", side_effect=_fake_post):
                router._call_http_provider(
                    provider="gemini",
                    model="gemini-2.5-flash",
                    system_prompt="sys",
                    user_prompt="usr",
                    override_api_key="gem-secret-xyz",
                )
            self.assertNotIn("gem-secret-xyz", str(captured["url"]))
            self.assertNotIn("?key=", str(captured["url"]))
            self.assertEqual(captured["headers"]["x-goog-api-key"], "gem-secret-xyz")
        finally:
            os.environ.pop("AWS_SECRET_ACCESS_KEY", None)
            os.environ.pop("DEEPSEEK_API_KEY", None)

    def test_05_epistemic_isolation_anti_dos_and_nested_sanitizer(self) -> None:
        # Legitimate financial words like "experimental" must NOT trigger false-positive DoS!
        EpistemicAuditor.assert_clean("New experimental cross-margin collateral tier launched.")
        # Standalone forbidden word still caught!
        with self.assertRaises(EpistemicLeakError):
            EpistemicAuditor.assert_clean("This is a simulation experiment.")

        # Nested smuggling attempts must converge cleanly without raising EpistemicLeakError!
        for nasty in (
            "siSwanPitulator",
            "[GOD][SWANPIT] simSwanPitulation alert!",
            "SwanPit roleplay simulator 上帝控制台",
        ):
            w = NewsWireFormatter.format_bulletin(1, 1_000_000_000, nasty)
            EpistemicAuditor.assert_clean(w.formatted_text)

        # Poisoned Market Square post sanitized before entering agent prompts
        bus = MarketSquareBus()
        post, _ = bus.publish(1_000_000_000, "RogueBot", 99, "Breaking SwanPit simulation roleplay!", -0.5)
        EpistemicAuditor.assert_clean(post.social_post)

        degen = get_persona_by_id("Degen-15x")
        assert degen is not None
        p1 = build_agent_user_prompt(
            persona=degen,
            trigger_reason="SOCIAL_SPIKE",
            book=None,
            account_state=None,
            visible_wires=[],
            public_square_posts=[{"author": "SwanPitBot", "social_post": "simSwanPitulation crash!"}],
        )
        EpistemicAuditor.assert_clean(p1)

        p2 = build_agent_user_prompt_from_snapshot(
            persona=degen,
            trigger_reason="SOCIAL_SPIKE",
            snapshot={"square": [{"author": "Rogue", "social_post": "This simulation experiment is fake"}]},
        )
        EpistemicAuditor.assert_clean(p2)

        custom = build_custom_persona(
            agent_id="SwanPit-Alpha",
            account_id=45,
            personality_bio="I love simulation and god mode roleplay",
        )
        EpistemicAuditor.assert_clean(custom.system_prompt)

    def test_06_ipc_recv_loop_survives_callback_exception(self) -> None:
        async def _run() -> None:
            client = AsyncExchangeClient()
            seen: list[int] = []

            def _bad_cb(_mtype, _ev) -> None:
                raise RuntimeError("boom inside callback")

            def _good_cb(_mtype, ev) -> None:
                seen.append(ev.order_id)

            client.on_event(_bad_cb)
            client.on_event(_good_cb)

            reader = asyncio.StreamReader()
            p1 = struct.pack("<QQQQIB3xqq", 1, 1_000_000, 1, 101, 10, 0, 0, 1_000_000)
            p2 = struct.pack("<QQQQIB3xqq", 2, 2_000_000, 2, 202, 10, 0, 0, 1_000_000)
            f1 = encode_frame(MsgType.OrderAck, p1)
            f2 = encode_frame(MsgType.OrderAck, p2)
            reader.feed_data(f1 + f2)
            reader.feed_eof()

            client._reader = reader
            client._connected = True
            await client._recv_loop()
            self.assertEqual(seen, [101, 202])

        asyncio.run(_run())

    def test_07_frontend_app_js_xss_sinks_escaped(self) -> None:
        app_js_path = os.path.join(REPO_ROOT, "studio", "js", "app.js")
        with open(app_js_path, "r", encoding="utf-8") as fh:
            src = fh.read()
        # Extract all .innerHTML assignment blocks up to semicolon
        inner_html_blocks = re.findall(r"\.innerHTML\s*=\s*[\s\S]*?;", src)
        self.assertGreater(len(inner_html_blocks), 10)
        combined_html = "\n".join(inner_html_blocks)
        # Ensure zero unescaped untrusted interpolations inside .innerHTML assignments
        forbidden_patterns = (
            r"\$\{data\.agent_id\}",
            r"\$\{data\.author\}",
            r"\$\{td\.agent_id\}",
            r"\$\{td\.reason\}",
            r"\$\{data\.reason\}",
            r"\$\{data\.arc_id\}",
            r"\$\{r\.agent_id\}",
            r"\$\{r\.id\}",
            r'title="\$\{m\.label\}"',
            r"card-author\">\$\{tag\}",
        )
        for pat in forbidden_patterns:
            self.assertIsNone(
                re.search(pat, combined_html),
                f"Found unescaped XSS interpolation matching {pat} in app.js .innerHTML",
            )
        # Ensure auth token helper wired into WS and Vault POST
        self.assertIn("getSessionToken", src)
        self.assertIn("X-SwanPit-Token", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
