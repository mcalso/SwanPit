"""CLI entry point for Process 3: python3 -m swarm [options]."""

from __future__ import annotations

import argparse
import asyncio
import sys

from .client.wire import ClockMode
from .runtime import SwarmRuntime, run_forever


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="SwanPit Asynchronous Cognitive Swarm Runtime (Process 3)")
    p.add_argument("--uds", default="/tmp/swanpit/exchange.sock", help="Exchange Unix Domain Socket")
    p.add_argument("--tcp-host", default=None, help="Optional loopback TCP host (e.g. 127.0.0.1)")
    p.add_argument("--tcp-port", type=int, default=0, help="Optional loopback TCP port")
    p.add_argument("--shm", default="/swanpit_md_ring", help="Exchange POSIX SHM broadcast name")
    p.add_argument("--demo", action="store_true", help="Zero-API-key offline deterministic cognitive engine")
    p.add_argument(
        "--provider",
        default="demo",
        choices=["demo", "deepseek", "gemini", "claude", "ollama", "openai"],
        help="Default LLM provider for trading personas",
    )
    p.add_argument("--model", default="demo-v1", help="Default model name")
    p.add_argument(
        "--clock",
        default="realtime",
        choices=["realtime", "barrier"],
        help="Virtual clock mode: realtime (REALTIME_THEATRE) or barrier (ELASTIC_BARRIER)",
    )
    p.add_argument("--ws-host", default="127.0.0.1", help="WebSocket server bind host")
    p.add_argument("--ws-port", type=int, default=8765, help="WebSocket server bind port")
    p.add_argument("--no-ws", action="store_true", help="Disable WebSocket gateway")
    p.add_argument("--budget", type=float, default=2.78, help="Per-bot LLM API cost cap in USD (~¥20 RMB default)")
    p.add_argument("--shock", default=None, help="Optional black swan headline injected 1s after start")
    p.add_argument("--noise-interval", type=float, default=30.0, help="Organic ambient wire interval (s)")
    p.add_argument("--record-cog", default=None, help="Optional .swancog.jsonl path for cognitive replay track")
    p.add_argument("--bots-config", default=None, help="Optional JSON roster file to pre-launch a batch of custom AI bots")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    provider = "demo" if args.demo else args.provider
    clock_mode = (
        ClockMode.ElasticBarrier if args.clock == "barrier" else ClockMode.RealtimeTheatre
    )
    rt = SwarmRuntime(
        uds_path=args.uds,
        tcp_host=args.tcp_host,
        tcp_port=args.tcp_port,
        shm_name=args.shm,
        provider=provider,
        model=args.model,
        clock_mode=clock_mode,
        ws_host=args.ws_host,
        ws_port=args.ws_port,
        enable_ws=not args.no_ws,
        max_budget_usd=args.budget,
        ambient_noise_interval_s=args.noise_interval,
        record_cog_path=args.record_cog,
        bots_config_path=args.bots_config,
    )
    try:
        asyncio.run(run_forever(rt, initial_shock=args.shock))
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"[swanpit-swarm] Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
