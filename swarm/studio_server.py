"""Standalone Offline SwanPit Studio & .swanreplay Player HTTP Server."""

from __future__ import annotations

import argparse
import asyncio
import signal

from .ws_server import SwanPitWSServer


async def _serve(host: str, port: int, replays_dir: str | None) -> None:
    kwargs = {"host": host, "port": port, "live_mode": False}
    if replays_dir:
        kwargs["replays_dir"] = replays_dir
    srv = SwanPitWSServer(**kwargs)
    bound = await srv.start()
    print(f"[swanpit-studio] Offline Replay Theatre ready -> http://{host}:{bound}")

    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass
    await stop_ev.wait()
    await srv.stop()


def main() -> int:
    p = argparse.ArgumentParser(description="SwanPit Studio Offline Replay Server")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--replays-dir", default=None)
    args = p.parse_args()
    try:
        asyncio.run(_serve(args.host, args.port, args.replays_dir))
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
