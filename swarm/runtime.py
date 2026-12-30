"""Process 3: swanpit-swarm unified runtime (IPC client + Scheduler + God Console WS Gateway)."""

from __future__ import annotations

import asyncio
import atexit
import ctypes
from dataclasses import dataclass
import json
import math
import os
import random
import shutil
import signal
import subprocess
import tempfile
import time
from typing import Any, Optional, TextIO

from .autopsy import generate_crash_autopsy
from .bot_config import load_bots_config_file, parse_bots_payload
from .historical import HistoricalScenarioRunner, load_scenario_bundle
from .client.ipc_client import AsyncExchangeClient
from .client.wire import (
    AccountRoleFlags,
    AccountStateEvent,
    BookL2Snapshot,
    ClockCommand,
    ClockMode,
    GuardrailTriggeredEvent,
    LiquidationEvent,
    MMRegimeMode,
    MsgType,
    OrderFlags,
    OrderType,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    RATE_SCALE,
    Side,
    SideFilter,
    TelemetryEvent,
    TimeInForce,
    TradeEvent,
    UpdateMMParamsReq,
)
from .isolation import NewsWireFormatter, WireBulletin
from .llm_router import LLMRouter, validate_llm_base_url
from .personas.catalog import get_default_personas
from .social_bus import MarketSquareBus
from .vault import AIStudioVault, PROVIDER_ENV_VARS
from .ws_server import SwanPitWSServer
from .scheduler import SwarmScheduler

HUMAN_WHALE_ACCOUNT_ID = 99
_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
_EXCHANGE_BIN = os.path.join(_REPO_ROOT, "build", "swanpit-exchange")
_BOTS_BIN = os.path.join(_REPO_ROOT, "build", "swanpit-bots")

_SANDBOX_PROCS: set[subprocess.Popen[Any]] = set()
_SANDBOX_TMPDIRS: set[str] = set()
_SANDBOX_SHMS: set[str] = set()
_GLOBAL_SANDBOX_SEQ: int = 0


def _unlink_shm_sync(shm_name: str) -> None:
    """Defensively unlinks POSIX shared memory and fallback /tmp/*.mmap file if exchange was SIGKILLed."""
    if not shm_name:
        return
    try:
        libc = ctypes.CDLL(None)
        if hasattr(libc, "shm_unlink"):
            libc.shm_unlink.argtypes = [ctypes.c_char_p]
            libc.shm_unlink.restype = ctypes.c_int
            libc.shm_unlink(shm_name.encode("utf-8"))
    except Exception:
        pass
    try:
        sanitized = shm_name.replace("/", "_")
        fallback_path = f"/tmp/swanpit_shm{sanitized}.mmap"
        if os.path.exists(fallback_path):
            os.unlink(fallback_path)
    except OSError:
        pass
    finally:
        _SANDBOX_SHMS.discard(shm_name)


def _terminate_proc_sync(proc: Optional[subprocess.Popen[Any]], timeout_s: float = 1.5) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=timeout_s)
            except Exception:
                proc.kill()
                try:
                    proc.wait(timeout=0.5)
                except Exception:
                    pass
    except Exception:
        pass
    finally:
        _SANDBOX_PROCS.discard(proc)


def _atexit_cleanup_sandboxes() -> None:
    for proc in list(_SANDBOX_PROCS):
        _terminate_proc_sync(proc, timeout_s=0.8)
    for shm in list(_SANDBOX_SHMS):
        _unlink_shm_sync(shm)
    for td in list(_SANDBOX_TMPDIRS):
        shutil.rmtree(td, ignore_errors=True)
        _SANDBOX_TMPDIRS.discard(td)


atexit.register(_atexit_cleanup_sandboxes)


@dataclass
class _LiveSessionBackup:
    client: AsyncExchangeClient
    social_bus: MarketSquareBus
    scheduler: SwarmScheduler
    human_registered: bool
    active_arcs: dict[str, dict[str, Any]]
    sim_base_ns: Optional[int]
    kline_archive_5s: list[list[Any]]
    kline_bars: list[list[Any]]
    kline_markers: list[dict[str, Any]]
    recent_tape: list[dict[str, Any]]
    latest_book_payload: Optional[dict[str, Any]]
    total_trades: int
    total_liqs: int
    last_mark_usd: float
    god_shock_id: int
    was_paused: bool


@dataclass
class _HistoricalSandbox:
    tmp_dir: str
    uds_path: str
    shm_name: str
    ex_proc: subprocess.Popen[Any]
    bots_proc: subprocess.Popen[Any]
    client: AsyncExchangeClient
    social_bus: MarketSquareBus
    scheduler: SwarmScheduler

# Multi-stage realistic Black Swan event lifecycles (sim-time synchronized!)
EVENT_ARCS: dict[str, dict[str, Any]] = {
    "custodian_halt": {
        "name": "Custodian Withdrawal Halt",
        "stages": [
            {
                "label": "HALTED",
                "delay_s": 0.0,
                "polarity": "bear",
                "headline": "FLASH: Major prime custodian halts all withdrawals amid emergency insolvency audit",
            },
            {
                "label": "AUDIT UPDATE",
                "delay_s": 12.0,
                "polarity": "neutral",
                "headline": "UPDATE: Prime custodian emergency audit verifies 100% reserve solvency; hot-wallet withdrawal queue preparing to reopen",
            },
            {
                "label": "WITHDRAWALS RESUMED",
                "delay_s": 24.0,
                "polarity": "bull",
                "headline": "RESOLVED: Major prime custodian officially RESUMES all withdrawals with full 100% liquidity and settlement restored",
            },
        ],
    },
    "stablecoin_depeg": {
        "name": "Stablecoin Depeg Crisis",
        "stages": [
            {
                "label": "DEPEG $0.91",
                "delay_s": 0.0,
                "polarity": "bear",
                "headline": "URGENT: Top settlement stablecoin depegs to $0.91 after reserve shortfall disclosure",
            },
            {
                "label": "BACKSTOP",
                "delay_s": 12.0,
                "polarity": "neutral",
                "headline": "UPDATE: Treasury consortium confirms emergency liquidity backstop; redemption queue stabilizing near $0.97",
            },
            {
                "label": "PEG RESTORED",
                "delay_s": 24.0,
                "polarity": "bull",
                "headline": "RESOLVED: Settlement stablecoin peg fully restored to $1.00 as 1:1 institutional redemptions reopen cleanly",
            },
        ],
    },
    "bridge_exploit": {
        "name": "Cross-Chain Bridge Exploit",
        "stages": [
            {
                "label": "EXPLOIT",
                "delay_s": 0.0,
                "polarity": "bear",
                "headline": "BREAKING: Critical cross-chain bridge exploit drains $420M from liquidity pools",
            },
            {
                "label": "CONTAINED",
                "delay_s": 12.0,
                "polarity": "neutral",
                "headline": "UPDATE: Validator set freezes exploiter routes; whitehat bounty negotiation underway with partial assets secured",
            },
            {
                "label": "FUNDS RECOVERED",
                "delay_s": 24.0,
                "polarity": "bull",
                "headline": "RESOLVED: 88% of bridge funds recovered and user withdrawals officially RESUMED across all liquidity pools",
            },
        ],
    },
    "fake_hack_whipsaw": {
        "name": "Fake Hack Whipsaw",
        "stages": [
            {
                "label": "RUMOR: HACK",
                "delay_s": 0.0,
                "polarity": "bear",
                "headline": "BREAKING: Unverified alert claims top exchange hot wallet compromised with $600M drain feared",
            },
            {
                "label": "DISPUTED",
                "delay_s": 10.0,
                "polarity": "neutral",
                "headline": "UPDATE: On-chain security firms dispute breach claim; flagged transfers appear to be routine internal rotation",
            },
            {
                "label": "DEBUNKED",
                "delay_s": 18.0,
                "polarity": "bull",
                "headline": "RESOLVED: Official exchange statement debunks hack rumor — reserves 100% verified and withdrawals uninterrupted",
            },
        ],
    },
    "sec_lawsuit": {
        "name": "SEC Enforcement Lawsuit",
        "stages": [
            {
                "label": "SEC LAWSUIT",
                "delay_s": 0.0,
                "polarity": "bear",
                "headline": "BREAKING: Regulators file emergency enforcement lawsuit seeking asset freeze on major perpetual venue",
            },
            {
                "label": "FREEZE DENIED",
                "delay_s": 12.0,
                "polarity": "neutral",
                "headline": "UPDATE: Federal court declines immediate asset freeze order; trading venue continues normal operations",
            },
            {
                "label": "SETTLED",
                "delay_s": 24.0,
                "polarity": "bull",
                "headline": "RESOLVED: Preliminary regulatory settlement reached with full compliance clarity lifting market overhang",
            },
        ],
    },
}

# Curated single-shot breaking financial headlines for Director Library & Random Event trigger
DIRECTOR_SHOCK_PRESETS: dict[str, dict[str, str]] = {
    "etf_approved": {
        "name": "ETF Approved",
        "polarity": "bull",
        "headline": "FLASH: Spot perpetual ETF approval confirmed with immediate institutional inflow surge",
    },
    "fed_cut": {
        "name": "Surprise 50bps Rate Cut",
        "polarity": "bull",
        "headline": "FLASH: Central bank delivers surprise 50bps emergency rate cut and liquidity stimulus facility",
    },
    "sovereign_bid": {
        "name": "Sovereign Fund Accumulation",
        "polarity": "bull",
        "headline": "FLASH: Sovereign wealth fund confirms multi-billion institutional inflow surge into spot perpetuals",
    },
    "short_squeeze": {
        "name": "Funding Short Squeeze",
        "polarity": "bull",
        "headline": "FLASH: Perpetual short squeeze intensifies as funding flips sharply and forced short covering accelerates",
    },
    "cpi_hawkish": {
        "name": "Hot CPI Hawkish Shock",
        "polarity": "bear",
        "headline": "URGENT: Core CPI inflation shocks +0.4% above forecast; hawkish emergency rate hike fears trigger broad de-risking",
    },
    "whale_dump_alert": {
        "name": "Whale 30k Deposit Alert",
        "polarity": "bear",
        "headline": "URGENT: On-chain monitor flags 30,000 units deposited onto exchange hot wallet from dormant whale address amid thinning bids",
    },
    "mm_insolvency_rumor": {
        "name": "MM Liquidity Crunch Rumor",
        "polarity": "bear",
        "headline": "BREAKING: Market chatter warns major proprietary liquidity fund faces margin default and emergency liquidation",
    },
    "options_gamma_pin": {
        "name": "$450M Options Gamma Expiry",
        "polarity": "neutral",
        "headline": "ALERT: $450M quarterly options expiry triggers violent dealer gamma hedging near key strike levels; directional flow divided",
    },
}


class SwarmRuntime:
    """High-level coordinator for Process 3 (swanpit-swarm)."""

    def __init__(
        self,
        uds_path: str = "/tmp/swanpit/exchange.sock",
        tcp_host: Optional[str] = None,
        tcp_port: int = 0,
        shm_name: str = "/swanpit_md_ring",
        provider: str = "demo",
        model: str = "demo-v1",
        clock_mode: ClockMode = ClockMode.RealtimeTheatre,
        ws_host: str = "127.0.0.1",
        ws_port: int = 8765,
        enable_ws: bool = True,
        max_budget_usd: float = 2.78,
        ambient_noise_interval_s: float = 30.0,
        delay_scale: float = 1.0,
        fair_play_delay_ms: Optional[int] = None,
        record_cog_path: Optional[str] = None,
        bots_config_path: Optional[str] = None,
        vault_path: Optional[str] = None,
        isolate_historical_sandbox: bool = True,
    ) -> None:
        self.isolate_historical_sandbox = bool(isolate_historical_sandbox)
        self.client = AsyncExchangeClient(
            uds_path=uds_path,
            tcp_host=tcp_host,
            tcp_port=tcp_port,
            shm_name=shm_name,
        )
        self.personas = get_default_personas(provider=provider)
        self.router = LLMRouter(
            default_provider=provider,
            default_model=model,
            max_budget_usd=max_budget_usd,
        )
        self.social_bus = MarketSquareBus()
        self.enable_ws = enable_ws
        self.scheduler = SwarmScheduler(
            client=self.client,
            personas=self.personas,
            router=self.router,
            social_bus=self.social_bus,
            clock_mode=clock_mode,
            fair_play_delay_ms=fair_play_delay_ms,
            delay_scale=delay_scale,
            ambient_noise_interval_s=ambient_noise_interval_s,
            on_broadcast=self._broadcast_ui,
        )
        self.scheduler.ongoing_crises_provider = self._get_ongoing_crisis_bulletins
        self.vault = AIStudioVault(vault_path=vault_path)
        self.historical = HistoricalScenarioRunner(
            client=self.client,
            get_local_perp_price=lambda: self._last_mark_usd,
            get_clock_mode=lambda: self.scheduler.clock_mode,
            on_state_broadcast=self._broadcast_historical_state,
            on_wire_inject=self._inject_historical_wire,
            on_wire_fact=self._broadcast_historical_wire_fact,
            on_mode_change=self._on_historical_mode_change,
            on_pause_change=self._on_pause_change,
            on_session_reset=self._reset_session_for_historical,
        )
        self.ws_server = SwanPitWSServer(
            host=ws_host,
            port=ws_port,
            snapshot_hz=25.0,
            command_handler=self.handle_god_command,
            broker=self.scheduler.broker,
            vault=self.vault,
        )
        self._god_shock_id = 1
        self._human_registered = False
        self._record_cog_path = record_cog_path
        self._bots_config_path = bots_config_path
        self._cog_file: Optional[TextIO] = None
        self._active_arcs: dict[str, dict[str, Any]] = {}
        self._arc_task: Optional[asyncio.Task[None]] = None
        self._last_random_event_id: str = ""
        self._whale_prog_task: Optional[asyncio.Task[None]] = None
        self._whale_prog_state: dict[str, Any] = {"active": False}
        # 2-tier compact OHLCV history (recent 30m at 0.5s + older up to 6h rolled into 5s archive)
        # so long multi-hour sessions & REPLAY <-> LIVE / browser refreshes NEVER drop 00:00 history!
        self._sim_base_ns: Optional[int] = None
        self._kline_archive_5s: list[list[Any]] = []
        self._kline_bars: list[list[Any]] = []
        self._kline_markers: list[dict[str, Any]] = []
        self._historical_facts: list[dict[str, Any]] = []
        self._recent_tape: list[dict[str, Any]] = []
        self._latest_book_payload: Optional[dict[str, Any]] = None
        self._total_trades: int = 0
        self._total_liqs: int = 0
        self._last_mark_usd: float = 10_000.0
        # Isolated ephemeral Historical Arena sandbox state (preserves Live Theatre 100% losslessly!)
        self._sandbox_lock = asyncio.Lock()
        self._stopping: bool = False
        self._in_historical_sandbox: bool = False
        self._live_backup: Optional[_LiveSessionBackup] = None
        self._hist_sandbox: Optional[_HistoricalSandbox] = None
        self._paused_for_replay: bool = False
        self._replay_pause_epoch: int = 0
        self._suppress_exchange_broadcasts: bool = False

    async def start(self, enable_ambient_noise: bool = True) -> bool:
        self.client.on_event(self._on_exchange_event)
        if not await self.client.connect(timeout_s=5.0):
            return False

        await self.scheduler.bootstrap_accounts()
        await self._ensure_human_whale_account()

        if self._bots_config_path:
            specs = load_bots_config_file(self._bots_config_path)
            loaded_ids: list[str] = []
            for sp in specs:
                try:
                    res = await self.scheduler.add_live_ai_agent(**sp)
                    loaded_ids.append(res["desk"]["agent_id"])
                except Exception as exc:
                    print(f"[swanpit-swarm] Skipped bot '{sp.get('agent_id', '?')}': {exc}")
            if loaded_ids:
                print(
                    f"[swanpit-swarm] Loaded {len(loaded_ids)} custom AI bot(s) from "
                    f"{self._bots_config_path}: {', '.join(loaded_ids)}"
                )

        if self._record_cog_path:
            os.makedirs(os.path.dirname(os.path.abspath(self._record_cog_path)), exist_ok=True)
            self._cog_file = open(self._record_cog_path, "w", encoding="utf-8")

        if self.enable_ws:
            await self.ws_server.start()

        self.scheduler.start_background_tasks(enable_ambient_noise=enable_ambient_noise)
        self._arc_task = asyncio.create_task(self._event_arc_loop())
        return True

    async def stop(self) -> None:
        async with self._sandbox_lock:
            self._stopping = True
            # Capture Historical reveal & write autopsy BEFORE tearing down sandbox / stopping historical!
            hist_reveal = self.historical.autopsy_reveal_summary()
            if self._cog_file is not None:
                try:
                    autopsy = generate_crash_autopsy(
                        self.scheduler, historical_reveal=hist_reveal
                    )
                    self._cog_file.write(
                        json.dumps({"type": "autopsy", "sim_ts_ns": self.scheduler._sim_ts_ns, "data": autopsy}, ensure_ascii=False)
                        + "\n"
                    )
                    self._cog_file.flush()
                except Exception:
                    pass
                self._cog_file.close()
                self._cog_file = None
            has_sb = self._hist_sandbox is not None
            await self.historical.stop(skip_exchange_commands=has_sb, suppress_broadcast=True)
            await self._stop_whale_program(broadcast=False)
            if self._arc_task is not None:
                self._arc_task.cancel()
                try:
                    await self._arc_task
                except asyncio.CancelledError:
                    pass
                self._arc_task = None
            if self._hist_sandbox is not None:
                await self._teardown_historical_sandbox_locked(keep_live_paused=True, defer_live_resume=True)
            await self.scheduler.stop()
            if self.enable_ws:
                try:
                    await asyncio.wait_for(self.ws_server.stop(), timeout=1.5)
                except asyncio.TimeoutError:
                    pass
            try:
                await asyncio.wait_for(self.client.close(), timeout=1.0)
            except asyncio.TimeoutError:
                pass

    async def _ensure_human_whale_account(self) -> None:
        if self._human_registered:
            return
        # Registered anonymously as a regular exchange account — AI desks can NEVER detect human origin
        await self.client.register_account(
            account_id=HUMAN_WHALE_ACCOUNT_ID,
            initial_balance_quote=25_000_000 * QUOTE_SCALE,
            max_leverage=4,
            mmr_ppm=10_000,
            maker_fee_ppm=-50,
            taker_fee_ppm=400,
            role_flags=int(AccountRoleFlags.HumanWhale),
        )
        self._human_registered = True

    def _record_cog_event(self, event_type: str, data: dict[str, Any]) -> None:
        if self._cog_file is None:
            return
        try:
            sim_ts = int(data.get("sim_ts_ns", self.scheduler._sim_ts_ns))
            self._cog_file.write(
                json.dumps({"type": event_type, "sim_ts_ns": sim_ts, "data": data}, ensure_ascii=False)
                + "\n"
            )
            self._cog_file.flush()
        except Exception:
            pass

    def _record_kline_trade(self, sim_ts_ns: int, price: float, qty: float, side: str) -> None:
        if price <= 0.0:
            return
        if self._sim_base_ns is None and sim_ts_ns > 0:
            self._sim_base_ns = sim_ts_ns
        base = self._sim_base_ns or 0
        rel_ns = max(0, sim_ts_ns - base)
        bucket_idx = rel_ns // 500_000_000  # 0.5s base resolution (divides 0.5s/1s/5s/15s cleanly)
        bucket_ts_ns = base + bucket_idx * 500_000_000
        buy_qty = qty if side == "buy" else 0.0

        if self._kline_bars and self._kline_bars[-1][0] == bucket_ts_ns:
            bar = self._kline_bars[-1]
            if price > bar[2]:
                bar[2] = price
            if price < bar[3]:
                bar[3] = price
            bar[4] = price
            bar[5] = round(float(bar[5]) + qty, 4)
            bar[6] = round(float(bar[6]) + buy_qty, 4)
            bar[7] = self._last_mark_usd
        else:
            open_px = float(self._kline_bars[-1][4]) if self._kline_bars else price
            hi_px = max(open_px, price)
            lo_px = min(open_px, price)
            self._kline_bars.append(
                [bucket_ts_ns, open_px, hi_px, lo_px, price, round(qty, 4), round(buy_qty, 4), self._last_mark_usd]
            )
            if len(self._kline_bars) > 3720:
                # Roll oldest bars (aligned on 5s boundary) into 5s archive instead of discarding 00:00 history!
                evict_idx = len(self._kline_bars) - 3600
                cutoff_b5 = (
                    ((self._kline_bars[evict_idx][0] - base) // 5_000_000_000) * 5_000_000_000
                    + base
                )
                roll_n = 0
                while roll_n < len(self._kline_bars) and self._kline_bars[roll_n][0] < cutoff_b5:
                    roll_n += 1
                if roll_n > 0:
                    for old_bar in self._kline_bars[:roll_n]:
                        b5_ts = base + ((old_bar[0] - base) // 5_000_000_000) * 5_000_000_000
                        if self._kline_archive_5s and self._kline_archive_5s[-1][0] == b5_ts:
                            ab = self._kline_archive_5s[-1]
                            if old_bar[2] > ab[2]:
                                ab[2] = old_bar[2]
                            if old_bar[3] < ab[3]:
                                ab[3] = old_bar[3]
                            ab[4] = old_bar[4]
                            ab[5] = round(float(ab[5]) + float(old_bar[5]), 4)
                            ab[6] = round(float(ab[6]) + float(old_bar[6]), 4)
                            ab[7] = old_bar[7]
                        else:
                            self._kline_archive_5s.append(
                                [
                                    b5_ts,
                                    old_bar[1],
                                    old_bar[2],
                                    old_bar[3],
                                    old_bar[4],
                                    old_bar[5],
                                    old_bar[6],
                                    old_bar[7],
                                ]
                            )
                    del self._kline_bars[:roll_n]
                    if len(self._kline_archive_5s) > 4320:
                        self._kline_archive_5s = self._kline_archive_5s[-4320:]

    def _record_kline_marker(self, sim_ts_ns: int, kind: str, price: float, label: str) -> None:
        self._kline_markers.append(
            {"sim_ts_ns": sim_ts_ns, "kind": kind, "price": price, "label": label}
        )
        if len(self._kline_markers) > 600:
            self._kline_markers = self._kline_markers[-600:]

    def _record_tape_entry(self, entry: dict[str, Any]) -> None:
        self._recent_tape.append(entry)
        if len(self._recent_tape) > 65:
            self._recent_tape = self._recent_tape[-65:]

    async def _broadcast_ui(self, event_type: str, data: dict[str, Any]) -> None:
        if event_type == "wire_bulletin" and not data.get("is_ambient"):
            txt = str(data.get("text", ""))
            low = txt.lower()
            is_bull = any(
                kw in low
                for kw in ("resolved:", "resumes", "restored", "recovered", "approved")
            ) or ("恢复提币" in txt or "开放提现" in txt)
            is_audit = (not is_bull) and any(
                kw in low for kw in ("update:", "preparing to reopen", "backstop")
            )
            kind = "bull_wire" if is_bull else ("audit_wire" if is_audit else "shock")
            lbl = "RESUME" if is_bull else ("AUDIT" if is_audit else "SHOCK")
            self._record_kline_marker(int(data.get("sim_ts_ns", self.scheduler._sim_ts_ns)), kind, self._last_mark_usd, lbl)
        self._record_cog_event(event_type, data)
        if self.enable_ws:
            await self.ws_server.broadcast(event_type, data)

    async def _on_exchange_event(self, msg_type: MsgType, ev: Any) -> None:
        if self._in_historical_sandbox:
            return
        await self._dispatch_active_exchange_event(msg_type, ev)

    async def _on_historical_exchange_event(
        self, source_client: AsyncExchangeClient, msg_type: MsgType, ev: Any
    ) -> None:
        if not self._in_historical_sandbox or source_client is not self.client:
            return
        await self._dispatch_active_exchange_event(msg_type, ev)

    async def _dispatch_active_exchange_event(self, msg_type: MsgType, ev: Any) -> None:
        await self.scheduler.handle_exchange_event(msg_type, ev)
        if msg_type == MsgType.AccountStateEvent:
            assert isinstance(ev, AccountStateEvent)
            sp_obj = self.scheduler.system_pools.get(ev.account_id)
            aid = self.scheduler.acct_to_agent.get(
                ev.account_id,
                sp_obj.agent_id if sp_obj is not None else f"Acct-{ev.account_id}",
            )
            st_obj = self.scheduler.agents.get(aid) or sp_obj
            pos_qty = ev.position_qty / QTY_SCALE
            avg_entry = (
                (ev.entry_notional / QUOTE_SCALE) / abs(pos_qty)
                if abs(pos_qty) > 1e-9 and ev.entry_notional > 0
                else 0.0
            )
            acct_payload: dict[str, Any] = {
                "sim_ts_ns": ev.sim_ts_ns,
                "account_id": ev.account_id,
                "agent_id": aid,
                "wallet_usd": ev.wallet_balance / QUOTE_SCALE,
                "position_qty": pos_qty,
                "unrealized_pnl_usd": ev.unrealized_pnl / QUOTE_SCALE,
                "avg_entry_price": round(avg_entry, 4),
                "liq_price": ev.liq_price / PRICE_SCALE,
                "realized_fee_usd": ev.realized_fee_total / QUOTE_SCALE,
                "is_eliminated": ev.is_eliminated,
            }
            if st_obj is not None:
                acct_payload["volume_usd"] = round(st_obj.volume_notional_usd, 2)
                acct_payload["volume_contracts"] = round(st_obj.volume_contracts, 3)
                acct_payload["fills"] = st_obj.fill_count
                acct_payload["closed_trades"] = st_obj.closed_trades
                acct_payload["win_rate_pct"] = (
                    round(st_obj.winning_trades / st_obj.closed_trades * 100.0, 1)
                    if st_obj.closed_trades > 0
                    else None
                )
                acct_payload["max_drawdown_pct"] = round(st_obj.max_drawdown_pct, 2)
                if sp_obj is not None:
                    acct_payload["is_system_pool"] = True
                    acct_payload["respawn_count"] = sp_obj.respawn_count
            self._record_cog_event("account_state", acct_payload)
            if self.enable_ws and not self._suppress_exchange_broadcasts and self.ws_server.client_count > 0:
                await self.ws_server.broadcast("account_state", acct_payload)
            return

        has_ws_clients = (
            self.enable_ws and not self._suppress_exchange_broadcasts and self.ws_server.client_count > 0
        )

        if msg_type == MsgType.BookL2Snapshot:
            assert isinstance(ev, BookL2Snapshot)
            if self._sim_base_ns is None and ev.sim_ts_ns > 0:
                self._sim_base_ns = ev.sim_ts_ns
            mark_usd = (ev.mark_price or ev.mid_price) / PRICE_SCALE
            if mark_usd > 0:
                self._last_mark_usd = mark_usd
            snap_payload = {
                "seq_no": ev.seq_no,
                "sim_ts_ns": ev.sim_ts_ns,
                "best_bid": ev.best_bid / PRICE_SCALE,
                "best_ask": ev.best_ask / PRICE_SCALE,
                "mid_price": ev.mid_price / PRICE_SCALE,
                "mark_price": ev.mark_price / PRICE_SCALE,
                "last_trade_price": ev.last_trade_price / PRICE_SCALE,
                "spread_bps": ev.spread_bps_x100 / 100.0,
                "obi": ev.obi_ppm / RATE_SCALE,
                "ofi": ev.ofi_ppm / RATE_SCALE,
                "liq_evap_pct": ev.liq_evap_ppm / 10_000.0,
                "bids": [[lv.price / PRICE_SCALE, lv.qty / QTY_SCALE] for lv in ev.bids],
                "asks": [[lv.price / PRICE_SCALE, lv.qty / QTY_SCALE] for lv in ev.asks],
            }
            self._latest_book_payload = snap_payload
            if has_ws_clients:
                await self.ws_server.broadcast("book_l2", snap_payload, throttle_snapshot=True)
        elif msg_type == MsgType.TradeEvent:
            assert isinstance(ev, TradeEvent)
            self._total_trades += 1
            px = ev.price / PRICE_SCALE
            qty = ev.qty / QTY_SCALE
            side_str = "buy" if ev.aggressor_side == Side.Buy else "sell"
            self._record_kline_trade(ev.sim_ts_ns, px, qty, side_str)
            trade_payload = {
                "trade_id": ev.trade_id,
                "sim_ts_ns": ev.sim_ts_ns,
                "price": px,
                "qty": qty,
                "maker_acct": ev.maker_acct,
                "taker_acct": ev.taker_acct,
                "side": side_str,
                "flags": ev.flags,
            }
            self._record_tape_entry({"kind": "trade", "data": trade_payload})
            if has_ws_clients:
                await self.ws_server.broadcast("trade", trade_payload)
        elif msg_type == MsgType.LiquidationEvent:
            assert isinstance(ev, LiquidationEvent)
            self._total_liqs += 1
            sp_obj = self.scheduler.system_pools.get(ev.account_id)
            agent_id = self.scheduler.acct_to_agent.get(
                ev.account_id,
                sp_obj.agent_id if sp_obj is not None else f"Acct-{ev.account_id}",
            )
            exec_px = ev.exec_price / PRICE_SCALE
            self._record_kline_marker(ev.sim_ts_ns, "liquidation", exec_px, f"LIQ {agent_id}")
            liq_payload = {
                "sim_ts_ns": ev.sim_ts_ns,
                "account_id": ev.account_id,
                "agent_id": agent_id,
                "side": "long" if ev.liquidated_pos_side == Side.Buy else "short",
                "qty": ev.qty / QTY_SCALE,
                "exec_price": exec_px,
                "loss_usd": ev.loss_quote / QUOTE_SCALE,
                "backstop_absorbed_usd": ev.backstop_absorbed_quote / QUOTE_SCALE,
                "total_backstop_usd": ev.total_backstop_loss_quote / QUOTE_SCALE,
                "cascade_depth": ev.cascade_depth,
            }
            self._record_tape_entry({"kind": "liquidation", "data": liq_payload})
            if has_ws_clients:
                await self.ws_server.broadcast("liquidation", liq_payload)
        elif msg_type == MsgType.GuardrailTriggeredEvent:
            assert isinstance(ev, GuardrailTriggeredEvent)
            agent_id = self.scheduler.acct_to_agent.get(ev.account_id, f"Acct-{ev.account_id}")
            trig_px = ev.trigger_price / PRICE_SCALE
            if ev.exec_qty > 0:
                self._record_kline_marker(ev.sim_ts_ns, "guardrail", trig_px, f"GUARD {agent_id}")
            guard_payload = {
                "sim_ts_ns": ev.sim_ts_ns,
                "account_id": ev.account_id,
                "agent_id": agent_id,
                "reason": ev.reason.name,
                "trigger_price": trig_px,
                "exec_qty": ev.exec_qty / QTY_SCALE,
                "latency_us": ev.trigger_latency_ns / 1000.0,
            }
            self._record_tape_entry({"kind": "guardrail", "data": guard_payload})
            if has_ws_clients:
                await self.ws_server.broadcast("guardrail", guard_payload)
        elif msg_type == MsgType.TelemetryEvent:
            assert isinstance(ev, TelemetryEvent)
            if has_ws_clients:
                await self.ws_server.broadcast(
                    "telemetry",
                    {
                        "sim_ts_ns": ev.sim_ts_ns,
                        "ofi": ev.ofi_ppm / RATE_SCALE,
                        "liq_evap_pct": ev.liq_evap_ppm / 10_000.0,
                        "backstop_total_usd": ev.backstop_total_quote / QUOTE_SCALE,
                        "total_trades": ev.total_trades,
                        "total_liquidations": ev.total_liquidations,
                        "llm_cost": self.router.cost.summary(),
                    },
                )

    async def handle_god_command(self, cmd: dict[str, Any]) -> Optional[dict[str, Any]]:
        """Processes God Console commands arriving over WebSocket from SwanPit Studio."""
        action = str(cmd.get("cmd", "")).strip().lower()

        if action in (
            "inject_shock",
            "start_event_arc",
            "advance_event_arc",
            "trigger_random_event",
            "human_whale_order",
            "human_whale_flatten",
            "human_whale_program",
        ):
            if self.scheduler.is_paused:
                return {
                    "type": "cmd_error",
                    "code": "PAUSED",
                    "cmd": action,
                    "error": "Market is paused — click RESUME before submitting whale orders or injecting shocks.",
                }

        if action == "set_ambient_interval":
            try:
                raw_iv = float(cmd.get("interval_s", 30.0))
            except (TypeError, ValueError):
                return {"type": "cmd_error", "error": "interval_s must be numeric"}
            eff = self.scheduler.set_ambient_interval(raw_iv)
            await self._broadcast_ui("director_settings", {"ambient_interval_s": eff})
            return {"type": "cmd_ack", "cmd": "set_ambient_interval", "ambient_interval_s": eff}

        if action == "trigger_random_event":
            auto_adv = bool(cmd.get("auto_advance", True))
            pool: list[tuple[str, str]] = [
                ("arc", k) for k in EVENT_ARCS.keys()
            ] + [
                ("shock", k) for k in DIRECTOR_SHOCK_PRESETS.keys()
            ]
            candidates = [item for item in pool if f"{item[0]}:{item[1]}" != self._last_random_event_id]
            kind, key = random.choice(candidates or pool)
            self._last_random_event_id = f"{kind}:{key}"
            if kind == "arc":
                sub_res = await self.handle_god_command(
                    {"cmd": "start_event_arc", "arc_id": key, "auto_advance": auto_adv}
                )
                return {
                    "type": "cmd_ack",
                    "cmd": "trigger_random_event",
                    "kind": "arc",
                    "key": key,
                    "name": EVENT_ARCS[key]["name"],
                    "detail": sub_res,
                }
            preset = DIRECTOR_SHOCK_PRESETS[key]
            self._god_shock_id += 1
            await self.client.inject_shock(self._god_shock_id, preset["headline"])
            return {
                "type": "cmd_ack",
                "cmd": "trigger_random_event",
                "kind": "shock",
                "key": key,
                "name": preset["name"],
                "shock_id": self._god_shock_id,
            }

        if action == "inject_shock":
            preset_key = str(cmd.get("preset_id", "")).strip().lower()
            headline = str(cmd.get("headline", "")).strip()
            if not headline and preset_key in DIRECTOR_SHOCK_PRESETS:
                headline = DIRECTOR_SHOCK_PRESETS[preset_key]["headline"]
            if not headline:
                return {"type": "cmd_error", "error": "headline required"}
            self._god_shock_id += 1
            await self.client.inject_shock(self._god_shock_id, headline)
            return {"type": "cmd_ack", "cmd": "inject_shock", "shock_id": self._god_shock_id}

        if action == "start_event_arc":
            arc_id = str(cmd.get("arc_id", "")).strip().lower()
            spec = EVENT_ARCS.get(arc_id)
            if not spec:
                return {"type": "cmd_error", "error": f"Unknown event arc: {arc_id}"}
            auto_adv = bool(cmd.get("auto_advance", True))
            if hasattr(self.router, "demo_engine"):
                self.router.demo_engine._whale_deceived = False
            first_stage = spec["stages"][0]
            self._god_shock_id += 1
            shock_id = self._god_shock_id
            self._active_arcs[arc_id] = {
                "arc_id": arc_id,
                "name": spec["name"],
                "stages": spec["stages"],
                "current_idx": 0,
                "started_sim_ns": self.scheduler._sim_ts_ns,
                "auto_advance": auto_adv,
                "resolved_at_wall": None,
                "last_wire_id": shock_id,
            }
            await self.client.inject_shock(shock_id, first_stage["headline"])
            await self._broadcast_arc_states()
            return {
                "type": "cmd_ack",
                "cmd": "start_event_arc",
                "arc_id": arc_id,
                "stage": 0,
                "active_arc_count": len(self._active_arcs),
            }

        if action == "advance_event_arc":
            arc_id = str(cmd.get("arc_id", "")).strip().lower()
            if not arc_id and self._active_arcs:
                arc_id = next(iter(self._active_arcs.keys()))
            if arc_id not in self._active_arcs:
                return {"type": "cmd_ack", "cmd": "advance_event_arc", "arc_id": arc_id, "active": False}
            await self._advance_arc(arc_id)
            return {
                "type": "cmd_ack",
                "cmd": "advance_event_arc",
                "arc_id": arc_id,
                "active": arc_id in self._active_arcs,
            }

        if action == "cancel_event_arc":
            arc_id = str(cmd.get("arc_id", "")).strip().lower()
            if arc_id:
                self._active_arcs.pop(arc_id, None)
            else:
                self._active_arcs.clear()
            await self._broadcast_arc_states()
            return {
                "type": "cmd_ack",
                "cmd": "cancel_event_arc",
                "arc_id": arc_id,
                "active_arc_count": len(self._active_arcs),
            }

        if action == "add_ai_trader":
            try:
                key_id = str(cmd.get("key_id", "")).strip()
                prov = str(cmd.get("model_provider", "")).strip().lower()
                mname = str(cmd.get("model_name", "")).strip()
                raw_key = str(cmd.get("api_key", "")).strip()
                base_url = str(cmd.get("base_url", "")).strip()
                if base_url:
                    validate_llm_base_url(base_url)
                if key_id:
                    resolved = self.vault.resolve_key(key_id, inline_api_key=raw_key)
                    if base_url and base_url != resolved["base_url"] and not raw_key:
                        return {
                            "type": "add_ai_trader_ack",
                            "ok": False,
                            "error": "Cannot override base_url on a saved key_id without providing an explicit api_key.",
                        }
                    prov = prov or resolved["provider"]
                    mname = mname or resolved["model"]
                    raw_key = resolved["api_key"]
                    base_url = base_url or resolved["base_url"]
                    env_var = PROVIDER_ENV_VARS.get(prov, "")
                    if prov in PROVIDER_ENV_VARS and not raw_key and not os.environ.get(env_var, "").strip():
                        return {
                            "type": "add_ai_trader_ack",
                            "ok": False,
                            "error": f"API Key '{resolved['label']}' has no key configured; please paste a key in the left Key menu first.",
                        }
                prov = prov or "demo"
                if base_url:
                    validate_llm_base_url(base_url)
                    if prov in PROVIDER_ENV_VARS and not raw_key:
                        return {
                            "type": "add_ai_trader_ack",
                            "ok": False,
                            "error": "Custom base_url requires an explicit api_key (host env keys are never sent to custom endpoints).",
                        }

                res = await self.scheduler.add_live_ai_agent(
                    agent_id=str(cmd.get("agent_id", "")),
                    tier=int(cmd.get("tier", 2)),
                    initial_balance_usd=int(float(cmd.get("initial_balance_usd", 500_000))),
                    max_leverage=int(float(cmd.get("max_leverage", 5))),
                    strategy_style=str(cmd.get("strategy_style", "balanced")),
                    personality_bio=str(cmd.get("personality_bio", "")),
                    model_provider=prov,
                    model_name=mname,
                    api_key=raw_key,
                    base_url=base_url,
                    allow_square_posts=bool(cmd.get("allow_square_posts", True)),
                    budget_rmb=float(cmd.get("budget_rmb", 20.0)),
                    lang=str(cmd.get("lang", "auto")),
                )
                return {
                    "type": "add_ai_trader_ack",
                    "ok": True,
                    "desk": res["desk"],
                    "broker_api_key": res["broker_api_key"],
                }
            except (ValueError, TypeError) as exc:
                return {"type": "add_ai_trader_ack", "ok": False, "error": str(exc)}

        if action == "launch_ai_group":
            try:
                group_id = str(cmd.get("group_id", "")).strip()
                group_name = str(cmd.get("group_name", "")).strip()
                raw_bots = cmd.get("bots")
                if not isinstance(raw_bots, list):
                    grp = self.vault.get_group(group_id) if group_id else None
                    if grp is None:
                        return {
                            "type": "launch_ai_group_ack",
                            "ok": False,
                            "group_id": group_id,
                            "group_name": group_name,
                            "added": [],
                            "errors": ["AI group not found"],
                        }
                    group_name = group_name or str(grp.get("name", ""))
                    raw_bots = grp.get("bots") or []
                ephemeral_keys = cmd.get("ephemeral_keys") if isinstance(cmd.get("ephemeral_keys"), dict) else {}
                default_lang = str(cmd.get("lang", "auto")).strip().lower() or "auto"

                enabled_bots = [
                    b for b in raw_bots if isinstance(b, dict) and b.get("enabled", True) is not False
                ]
                if not enabled_bots:
                    return {
                        "type": "launch_ai_group_ack",
                        "ok": False,
                        "group_id": group_id,
                        "group_name": group_name,
                        "added": [],
                        "errors": ["No enabled bots in this AI group"],
                    }

                added: list[dict[str, Any]] = []
                errors: list[str] = []
                for b in enabled_bots[:32]:
                    agent_name = str(b.get("agent_id", "")).strip() or "?"
                    key_id = str(b.get("key_id", "builtin-demo")).strip() or "builtin-demo"
                    inline_key = str(b.get("api_key", "") or ephemeral_keys.get(key_id, "")).strip()
                    resolved = self.vault.resolve_key(key_id, inline_api_key=inline_key)
                    prov = resolved["provider"]
                    b_url = resolved["base_url"]
                    if b_url:
                        validate_llm_base_url(b_url)
                        if prov in PROVIDER_ENV_VARS and not resolved["api_key"]:
                            errors.append(
                                f"{agent_name}: custom base_url requires explicit API Key"
                            )
                            continue
                    env_var = PROVIDER_ENV_VARS.get(prov, "")
                    if prov in PROVIDER_ENV_VARS and not resolved["api_key"] and not os.environ.get(env_var, "").strip():
                        errors.append(
                            f"{agent_name}: '{resolved['label']}' 未填 API Key"
                        )
                        continue
                    try:
                        res = await self.scheduler.add_live_ai_agent(
                            agent_id=agent_name,
                            tier=int(b.get("tier", 2)),
                            initial_balance_usd=int(float(b.get("initial_balance_usd", 500_000))),
                            max_leverage=int(float(b.get("max_leverage", 5))),
                            strategy_style=str(b.get("strategy_style", "balanced")),
                            personality_bio=str(b.get("personality_bio", "")),
                            model_provider=prov,
                            model_name=str(b.get("model_override", "") or "").strip() or resolved["model"],
                            api_key=resolved["api_key"],
                            base_url=resolved["base_url"],
                            allow_square_posts=bool(b.get("allow_square_posts", True)),
                            budget_rmb=float(b.get("budget_rmb", 20.0)),
                            lang=str(b.get("lang", default_lang) or default_lang),
                        )
                        added.append({"desk": res["desk"], "broker_api_key": res["broker_api_key"]})
                    except Exception as exc:
                        errors.append(f"{agent_name}: {exc}")

                return {
                    "type": "launch_ai_group_ack",
                    "ok": len(added) > 0,
                    "group_id": group_id,
                    "group_name": group_name,
                    "added": added,
                    "errors": errors,
                }
            except (ValueError, TypeError) as exc:
                return {
                    "type": "launch_ai_group_ack",
                    "ok": False,
                    "group_id": str(cmd.get("group_id", "")),
                    "group_name": str(cmd.get("group_name", "")),
                    "added": [],
                    "errors": [str(exc)],
                }

        if action == "add_ai_traders_batch":
            try:
                raw_cfg = cmd.get("config")
                if raw_cfg is None and cmd.get("config_json"):
                    raw_cfg = json.loads(str(cmd.get("config_json")))
                shared_key = str(cmd.get("shared_api_key", "")).strip()
                # Never expand host ${ENV_VAR} from untrusted WebSocket JSON payloads!
                specs = parse_bots_payload(
                    raw_cfg, override_api_key=shared_key, allow_env_expansion=False
                )
                if not specs:
                    return {"type": "add_ai_traders_batch_ack", "ok": False, "error": "No enabled bots found in config"}
                added: list[dict[str, Any]] = []
                errors: list[str] = []
                for sp in specs:
                    try:
                        b_url = sp.get("base_url", "")
                        if b_url:
                            validate_llm_base_url(b_url)
                            if sp.get("model_provider") in PROVIDER_ENV_VARS and not sp.get("api_key"):
                                raise ValueError("Custom base_url requires an explicit api_key")
                        res = await self.scheduler.add_live_ai_agent(**sp)
                        added.append({"desk": res["desk"], "broker_api_key": res["broker_api_key"]})
                    except Exception as exc:
                        errors.append(f"{sp.get('agent_id') or '?'}: {exc}")
                return {
                    "type": "add_ai_traders_batch_ack",
                    "ok": len(added) > 0,
                    "added": added,
                    "errors": errors,
                }
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return {"type": "add_ai_traders_batch_ack", "ok": False, "error": str(exc), "added": [], "errors": []}

        if action == "human_whale_order":
            await self._ensure_human_whale_account()
            side = Side.Sell if str(cmd.get("side", "sell")).lower() == "sell" else Side.Buy
            try:
                raw_qty = float(cmd.get("qty", 50.0))
                raw_px = float(cmd.get("price", 0.0))
            except (TypeError, ValueError):
                return {"type": "cmd_error", "error": "Invalid numeric order parameters"}
            if not math.isfinite(raw_qty) or raw_qty <= 0.0:
                return {"type": "cmd_error", "error": "qty must be a finite positive number"}
            if not math.isfinite(raw_px) or raw_px < 0.0:
                return {"type": "cmd_error", "error": "price must be a finite non-negative number"}
            qty_contracts = max(0.1, min(200_000.0, raw_qty))
            otype_str = str(cmd.get("order_type", "market")).lower()
            otype = OrderType.Limit if otype_str == "limit" else OrderType.Market
            tif = TimeInForce.GTC if otype == OrderType.Limit else TimeInForce.IOC
            price_tick = max(1, int(round(raw_px * PRICE_SCALE))) if (otype == OrderType.Limit and raw_px > 0) else 0
            coid = await self.client.submit_order(
                account_id=HUMAN_WHALE_ACCOUNT_ID,
                side=side,
                order_type=otype,
                tif=tif,
                price=price_tick,
                qty=int(round(qty_contracts * QTY_SCALE)),
            )
            return {"type": "cmd_ack", "cmd": "human_whale_order", "client_order_id": coid}

        if action == "human_whale_flatten":
            await self._ensure_human_whale_account()
            await self._stop_whale_program(broadcast=True)
            await self.client.batch_cancel(HUMAN_WHALE_ACCOUNT_ID, SideFilter.Both)
            pos_lots = self._get_human_whale_pos_lots()
            if pos_lots == 0:
                return {"type": "cmd_ack", "cmd": "human_whale_flatten", "flattened": False, "qty": 0.0}
            close_side = Side.Sell if pos_lots > 0 else Side.Buy
            close_lots = abs(pos_lots)
            coid = await self.client.submit_order(
                account_id=HUMAN_WHALE_ACCOUNT_ID,
                side=close_side,
                order_type=OrderType.Market,
                tif=TimeInForce.IOC,
                price=0,
                qty=close_lots,
                flags=int(OrderFlags.ReduceOnly),
            )
            # If live position exceeds single-snapshot book depth, follow up cleanly until flat!
            self._schedule_flatten_followup(expected_qty_lots=close_lots)
            return {
                "type": "cmd_ack",
                "cmd": "human_whale_flatten",
                "flattened": True,
                "side": "sell" if close_side == Side.Sell else "buy",
                "qty": round(close_lots / QTY_SCALE, 4),
                "client_order_id": coid,
            }

        if action == "human_whale_cancel_all":
            await self._ensure_human_whale_account()
            stopped = await self._stop_whale_program(broadcast=True)
            await self.client.batch_cancel(HUMAN_WHALE_ACCOUNT_ID, SideFilter.Both)
            return {
                "type": "cmd_ack",
                "cmd": "human_whale_cancel_all",
                "stopped_program": stopped,
            }

        if action == "human_whale_program":
            await self._ensure_human_whale_account()
            mode = str(cmd.get("mode", "")).strip().lower()
            if mode not in ("twap_buy", "twap_sell", "combo_pump_dump", "combo_dump_pump"):
                return {"type": "cmd_error", "error": f"Unknown whale program mode: {mode}"}
            try:
                raw_qty = float(cmd.get("qty", 200.0))
                raw_slices = int(cmd.get("slices", 8))
                raw_dur = float(cmd.get("duration_s", 8.0))
            except (TypeError, ValueError):
                return {"type": "cmd_error", "error": "Invalid numeric whale program parameters"}
            if not math.isfinite(raw_qty) or raw_qty <= 0.0:
                return {"type": "cmd_error", "error": "qty must be a finite positive number"}
            if not math.isfinite(raw_dur) or raw_dur <= 0.0:
                return {"type": "cmd_error", "error": "duration_s must be positive"}
            qty_total = max(1.0, min(50_000.0, raw_qty))
            slices = max(2, min(20, raw_slices))
            dur_s = max(1.5, min(30.0, raw_dur))
            await self._start_whale_program(mode=mode, qty_total=qty_total, slices=slices, duration_s=dur_s)
            return {
                "type": "cmd_ack",
                "cmd": "human_whale_program",
                "mode": mode,
                "qty": qty_total,
                "slices": slices,
                "duration_s": dur_s,
            }

        if action == "clock_control":
            sub = str(cmd.get("action", "resume")).lower()
            if sub == "pause":
                self._paused_for_replay = False
                self.scheduler.is_paused = True
                if self.historical.active:
                    self.historical.paused = True
                await self.client.clock_control(ClockCommand.Pause, self.scheduler.clock_mode)
                if self.historical.active:
                    await self._broadcast_historical_state(self.historical.public_state())
            elif sub == "resume":
                self._paused_for_replay = False
                self.scheduler.is_paused = False
                if self.historical.active:
                    self.historical.paused = False
                await self.client.clock_control(ClockCommand.Resume, self.scheduler.clock_mode)
                if self.historical.active:
                    await self._broadcast_historical_state(self.historical.public_state())
            elif sub == "speed":
                raw_sp = float(cmd.get("speed", 1.0))
                if not math.isfinite(raw_sp):
                    return {"type": "cmd_error", "error": "speed must be finite"}
                sp = max(0.1, min(20.0, raw_sp))
                await self.client.clock_control(
                    ClockCommand.SetSpeed, self.scheduler.clock_mode, speed_ppm=int(sp * RATE_SCALE)
                )
            elif sub == "mode":
                m_str = str(cmd.get("mode", "realtime")).lower()
                new_mode = (
                    ClockMode.ElasticBarrier if "barrier" in m_str else ClockMode.RealtimeTheatre
                )
                self.scheduler.clock_mode = new_mode
                await self.client.clock_control(ClockCommand.SetMode, new_mode)
            if sub in ("pause", "resume", "mode"):
                await self._broadcast_ui(
                    "clock_state",
                    {
                        "is_paused": self.scheduler.is_paused,
                        "clock_mode": self.scheduler.clock_mode.name,
                    },
                )
            return {
                "type": "cmd_ack",
                "cmd": "clock_control",
                "action": sub,
                "is_paused": self.scheduler.is_paused,
            }

        if action == "update_mm_params":
            mode_name = str(cmd.get("regime_mode", "NORMAL")).upper()
            mode_map = {
                "NORMAL": MMRegimeMode.Normal,
                "DEFENSIVE_WIDEN": MMRegimeMode.DefensiveWiden,
                "PULL_ALL_BIDS": MMRegimeMode.PullAllBids,
                "PULL_ALL": MMRegimeMode.PullAll,
                "AGGRESSIVE_UNWIND": MMRegimeMode.AggressiveUnwind,
            }
            req = UpdateMMParamsReq(
                account_id=int(cmd.get("account_id", 0)),
                regime_mode=mode_map.get(mode_name, MMRegimeMode.Normal),
                base_spread_bps_x100=int(round(float(cmd.get("base_spread_bps", 0.0)) * 100)),
                spread_mult_ppm=int(round(float(cmd.get("spread_mult", 1.0)) * RATE_SCALE)),
                inventory_skew_gamma_ppm=int(round(float(cmd.get("gamma", 0.15)) * RATE_SCALE)),
                depth_scale_ppm=int(round(float(cmd.get("depth_scale", 1.0)) * RATE_SCALE)),
                toxicity_threshold_ppm=int(
                    round(float(cmd.get("toxicity_threshold", 0.60)) * RATE_SCALE)
                ),
            )
            await self.client.update_mm_params(req)
            # Hold manual God Console MM override for 12s so MM-Chief does not immediately revert it
            if req.regime_mode == MMRegimeMode.Normal:
                self.scheduler.manual_mm_override_until_ns = 0
            else:
                self.scheduler.manual_mm_override_until_ns = self.scheduler._sim_ts_ns + 12_000_000_000
            return {"type": "cmd_ack", "cmd": "update_mm_params", "regime_mode": req.regime_mode.name}

        if action == "enter_replay_pause":
            async with self._sandbox_lock:
                req_epoch = int(cmd.get("replay_epoch", 0) or 0)
                if req_epoch > 0 and req_epoch < self._replay_pause_epoch:
                    return {
                        "type": "cmd_ack",
                        "cmd": "enter_replay_pause",
                        "stale": True,
                        "is_paused": self.scheduler.is_paused,
                        "paused_for_replay": self._paused_for_replay,
                    }
                if req_epoch > self._replay_pause_epoch:
                    self._replay_pause_epoch = req_epoch
                if self._in_historical_sandbox or self.historical.active:
                    has_sb = self._hist_sandbox is not None
                    await self.historical.stop(skip_exchange_commands=has_sb, suppress_broadcast=has_sb)
                    if has_sb:
                        try:
                            await self._teardown_historical_sandbox_locked(
                                keep_live_paused=True, defer_live_resume=True
                            )
                        finally:
                            self._suppress_exchange_broadcasts = False
                    else:
                        if not self.scheduler.is_paused:
                            self.scheduler.is_paused = True
                            self._paused_for_replay = True
                            if self.client.is_connected:
                                await self.client.clock_control(ClockCommand.Pause, self.scheduler.clock_mode)
                elif not self.scheduler.is_paused:
                    self.scheduler.is_paused = True
                    self._paused_for_replay = True
                    if self.client.is_connected:
                        await self.client.clock_control(ClockCommand.Pause, self.scheduler.clock_mode)
                await self._broadcast_ui(
                    "clock_state",
                    {
                        "is_paused": self.scheduler.is_paused,
                        "clock_mode": self.scheduler.clock_mode.name,
                    },
                )
                return {
                    "type": "cmd_ack",
                    "cmd": "enter_replay_pause",
                    "is_paused": self.scheduler.is_paused,
                    "paused_for_replay": self._paused_for_replay,
                }

        if action == "exit_replay_resume":
            async with self._sandbox_lock:
                req_epoch = int(cmd.get("replay_epoch", 0) or 0)
                if req_epoch > self._replay_pause_epoch:
                    self._replay_pause_epoch = req_epoch
                resumed = False
                if self._paused_for_replay and not self._in_historical_sandbox:
                    self._paused_for_replay = False
                    self.scheduler.is_paused = False
                    if self.client.is_connected:
                        await self.client.clock_control(ClockCommand.Resume, self.scheduler.clock_mode)
                    resumed = True
                    await self._broadcast_ui(
                        "clock_state",
                        {
                            "is_paused": self.scheduler.is_paused,
                            "clock_mode": self.scheduler.clock_mode.name,
                        },
                    )
                return {
                    "type": "cmd_ack",
                    "cmd": "exit_replay_resume",
                    "resumed": resumed,
                    "is_paused": self.scheduler.is_paused,
                }

        if action == "start_historical":
            async with self._sandbox_lock:
                if self._stopping:
                    return {"type": "cmd_error", "error": "Runtime is shutting down"}
                created_sandbox = False
                try:
                    sid = str(cmd.get("scenario_id", ""))
                    start_offset_key = str(cmd.get("start_offset", "pre_shock"))
                    speed = float(cmd.get("speed", 2.5))
                    anchor_weight = float(cmd.get("anchor_weight", 0.85))
                    blind_mode = bool(cmd.get("blind_mode", False))
                    auto_slowmo = bool(cmd.get("auto_slowmo", True))
                    if load_scenario_bundle(sid, self.historical.scenarios_dir) is None:
                        raise ValueError(f"Unknown historical scenario: {sid}")
                    had_sandbox = self._hist_sandbox is not None
                    created_sandbox = (await self._ensure_historical_sandbox_locked()) and (not had_sandbox)
                    st = await self.historical.start(
                        scenario_id=sid,
                        start_offset_key=start_offset_key,
                        speed=speed,
                        anchor_weight=anchor_weight,
                        blind_mode=blind_mode,
                        auto_slowmo=auto_slowmo,
                    )
                    st["live_preserved"] = bool(self._in_historical_sandbox)
                    await self._broadcast_ui(
                        "clock_state",
                        {
                            "is_paused": self.scheduler.is_paused,
                            "clock_mode": self.scheduler.clock_mode.name,
                        },
                    )
                    return {"type": "historical_state", "data": st}
                except (ValueError, TypeError, RuntimeError, OSError) as exc:
                    if created_sandbox and self._hist_sandbox is not None:
                        await self.historical.stop(skip_exchange_commands=True, suppress_broadcast=True)
                        restored, should_resume = await self._teardown_historical_sandbox_locked(
                            keep_live_paused=False, defer_live_resume=True
                        )
                        try:
                            if restored:
                                await self._broadcast_ui("session_restored", self._build_init_state_payload())
                                if should_resume:
                                    await self._resume_live_exchange()
                        finally:
                            self._suppress_exchange_broadcasts = False
                    return {"type": "cmd_error", "error": str(exc)}

        if action == "historical_control":
            async with self._sandbox_lock:
                try:
                    sub_act = str(cmd.get("action", "")).strip().lower()
                    keep_live_paused = bool(cmd.get("keep_live_paused", False))
                    req_epoch = int(cmd.get("replay_epoch", 0) or 0)
                    if sub_act == "stop" and keep_live_paused and req_epoch > 0 and req_epoch < self._replay_pause_epoch:
                        keep_live_paused = False
                    elif sub_act == "stop" and req_epoch > self._replay_pause_epoch:
                        self._replay_pause_epoch = req_epoch

                    has_sb = self._hist_sandbox is not None
                    st = await self.historical.control(
                        action=sub_act,
                        value=cmd.get("value"),
                        skip_exchange_commands=(sub_act == "stop" and has_sb),
                        suppress_broadcast=(sub_act == "stop" and has_sb),
                    )
                    restored_live = False
                    should_resume_live = False
                    if sub_act == "stop":
                        if has_sb:
                            restored_live, should_resume_live = await self._teardown_historical_sandbox_locked(
                                keep_live_paused=keep_live_paused, defer_live_resume=True
                            )
                        elif keep_live_paused and not self.scheduler.is_paused:
                            self.scheduler.is_paused = True
                            self._paused_for_replay = True
                            if self.client.is_connected:
                                await self.client.clock_control(ClockCommand.Pause, self.scheduler.clock_mode)
                    st["live_preserved"] = bool(self._in_historical_sandbox)
                    if restored_live:
                        try:
                            # Broadcast session_restored BEFORE resuming Live exchange so zero Live ticks race ahead!
                            payload = self._build_init_state_payload()
                            payload["is_paused"] = not should_resume_live
                            await self._broadcast_ui("session_restored", payload)
                            if should_resume_live:
                                await self._resume_live_exchange()
                        finally:
                            self._suppress_exchange_broadcasts = False
                    if sub_act in ("pause", "resume", "stop", "jump", "restart"):
                        await self._broadcast_ui(
                            "clock_state",
                            {
                                "is_paused": self.scheduler.is_paused,
                                "clock_mode": self.scheduler.clock_mode.name,
                            },
                        )
                    return {"type": "historical_state", "data": st}
                except (ValueError, TypeError, OSError) as exc:
                    return {"type": "cmd_error", "error": str(exc)}

        if action == "get_desk_detail":
            acct_raw = cmd.get("account_id")
            acct_id: Optional[int] = None
            if acct_raw is not None and str(acct_raw).strip() != "":
                try:
                    acct_id = int(acct_raw)
                except (TypeError, ValueError):
                    return {"type": "cmd_error", "error": "Invalid account_id"}
            aid = str(cmd.get("agent_id", "")).strip()
            detail = self.scheduler.build_desk_detail(account_id=acct_id, agent_id=aid)
            if detail is None:
                return {"type": "cmd_error", "error": f"Desk not found: {aid or acct_id}"}
            return {"type": "desk_detail", "data": detail}

        if action == "get_autopsy":
            return {
                "type": "autopsy",
                "data": generate_crash_autopsy(
                    self.scheduler,
                    historical_reveal=self.historical.autopsy_reveal_summary(),
                ),
            }

        if action == "get_state":
            return {
                "type": "init_state",
                "data": self._build_init_state_payload(),
            }

        return {"type": "cmd_error", "error": f"Unknown command: {action}"}

    def _build_init_state_payload(self) -> dict[str, Any]:
        autopsy = generate_crash_autopsy(
            self.scheduler,
            historical_reveal=self.historical.autopsy_reveal_summary(),
        )
        hist_st = self.historical.public_state()
        hist_st["live_preserved"] = bool(self._in_historical_sandbox)
        return {
            "session_id": self.ws_server.session_id,
            "is_paused": self.scheduler.is_paused,
            "clock_mode": self.scheduler.clock_mode.name,
            "provider": self.router.default_provider,
            "leaderboard": autopsy["leaderboard"],
            "system_pools": self.scheduler.build_system_pools_summary(),
            "equity_curves": self.scheduler.build_equity_curves_snapshot(max_points=160),
            "desks": [
                {
                    "agent_id": p.agent_id,
                    "account_id": p.account_id,
                    "tier": p.tier,
                    "initial": p.initial_balance_usd,
                    "strategy_style": p.strategy_style,
                    "model_provider": p.model_provider,
                    "model_name": p.model_name,
                    "is_custom": p.is_custom,
                }
                for p in self.scheduler.personas
            ],
            "llm_cost": autopsy["llm_cost"],
            "recent_posts": self.social_bus.recent_public_posts(80),
            "recent_thoughts": self.scheduler.private_thoughts[-100:],
            "recent_wires": [
                {
                    "wire_id": w.wire_id,
                    "sim_ts_ns": w.sim_ts_ns,
                    "text": w.formatted_text,
                    "is_ambient": (w.wire_id >= 900_000)
                    or any(h in w.formatted_text for h in self.scheduler._ambient_headlines),
                }
                for w in self.scheduler.wire_history[-20:]
            ],
            "deception_events": self.scheduler.deception_events[-10:],
            "active_arcs": self._build_arc_payloads(),
            "ambient_interval_s": self.scheduler.ambient_noise_interval_s,
            "whale_program": dict(self._whale_prog_state),
            "historical_state": hist_st,
            "historical_facts": self._historical_facts[-30:],
            "sim_base_ns": self._sim_base_ns or 0,
            "latest_sim_ts_ns": self.scheduler._sim_ts_ns,
            "kline_bars": self._kline_archive_5s + self._kline_bars,
            "kline_markers": self._kline_markers,
            "recent_tape": self._recent_tape,
            "latest_book": self._latest_book_payload,
            "total_trades": self._total_trades,
            "total_liqs": self._total_liqs,
            "peak_evap_pct": round(self.scheduler.peak_liq_evap_pct, 2),
        }

    async def _resume_live_exchange(self) -> None:
        self.scheduler.is_paused = False
        if self.client.is_connected:
            try:
                await self.client.clock_control(ClockCommand.Resume, self.scheduler.clock_mode)
            except OSError:
                pass

    async def _ensure_historical_sandbox_locked(self) -> bool:
        """Freezes Live Theatre losslessly and boots an isolated C++20 sandbox (caller holds _sandbox_lock)."""
        global _GLOBAL_SANDBOX_SEQ
        if self._hist_sandbox is not None:
            return True
        if (
            self._stopping
            or not self.isolate_historical_sandbox
            or not isinstance(self.client, AsyncExchangeClient)
            or not self.client.is_connected
            or not os.path.isfile(_EXCHANGE_BIN)
            or not os.path.isfile(_BOTS_BIN)
        ):
            return False

        # 1. Freeze Live Theatre cleanly WITHOUT wiping its K-line, metrics, or positions!
        await self._stop_whale_program(broadcast=True)
        live_was_paused = bool(self.scheduler.is_paused)
        self.scheduler.is_paused = True
        await self.scheduler.cancel_pending_wakeups(reset_metrics=False)
        try:
            await self.client.clock_control(ClockCommand.Pause, self.scheduler.clock_mode)
        except OSError:
            pass
        await asyncio.sleep(0.03)

        # 2. Boot dedicated ephemeral C++20 swanpit-exchange + swanpit-bots sandbox
        _GLOBAL_SANDBOX_SEQ += 1
        tmp_dir = tempfile.mkdtemp(prefix="sp_hist_")
        _SANDBOX_TMPDIRS.add(tmp_dir)
        hist_uds = os.path.join(tmp_dir, "ex.sock")
        # Globally collision-free short POSIX SHM name <= 22 chars (macOS PSHMNAMLEN limit is 31!)
        port_tag = int(self.ws_server.bound_port or self.ws_server.port) % 10000
        hist_shm = f"/sp_h_{port_tag}_{os.getpid() % 1000}_{_GLOBAL_SANDBOX_SEQ % 1000}"
        _SANDBOX_SHMS.add(hist_shm)
        ex_proc: Optional[subprocess.Popen[Any]] = None
        bots_proc: Optional[subprocess.Popen[Any]] = None
        hist_client: Optional[AsyncExchangeClient] = None
        hist_sched: Optional[SwarmScheduler] = None
        try:
            ex_proc = subprocess.Popen(
                [
                    _EXCHANGE_BIN,
                    "--eco",
                    "--profile",
                    "theatre",
                    "--uds",
                    hist_uds,
                    "--shm",
                    hist_shm,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _SANDBOX_PROCS.add(ex_proc)

            deadline = time.monotonic() + 3.0
            while not os.path.exists(hist_uds):
                if ex_proc.poll() is not None:
                    raise RuntimeError("Historical sandbox exchange exited unexpectedly")
                if time.monotonic() >= deadline:
                    raise RuntimeError("Timed out waiting for historical sandbox UDS")
                await asyncio.sleep(0.025)

            bots_proc = subprocess.Popen(
                [_BOTS_BIN, "--eco", "--uds", hist_uds, "--shm", hist_shm],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            _SANDBOX_PROCS.add(bots_proc)
            await asyncio.sleep(0.12)
            if bots_proc.poll() is not None:
                raise RuntimeError("Historical sandbox algorithmic bots exited unexpectedly")

            hist_client = AsyncExchangeClient(uds_path=hist_uds, shm_name=hist_shm)
            hist_client.on_event(
                lambda mtype, ev, _c=hist_client: self._on_historical_exchange_event(_c, mtype, ev)
            )
            if not await hist_client.connect(timeout_s=4.0):
                raise RuntimeError("Failed to connect to isolated historical sandbox exchange")

            hist_social = MarketSquareBus()
            hist_sched = SwarmScheduler(
                client=hist_client,
                personas=list(self.scheduler.personas),
                router=self.router,
                social_bus=hist_social,
                clock_mode=self.scheduler.clock_mode,
                fair_play_delay_ms=self.scheduler.fair_play_delay_ms,
                delay_scale=self.scheduler.delay_scale,
                ambient_noise_interval_s=0.0,
                on_broadcast=self._broadcast_ui,
            )
            hist_sched.ongoing_crises_provider = self._get_ongoing_crisis_bulletins
            hist_sched._next_custom_acct_id = self.scheduler._next_custom_acct_id

            # 3. Capture Live snapshot RIGHT BEFORE atomic swap (zero awaits between capture and swap!)
            backup = _LiveSessionBackup(
                client=self.client,
                social_bus=self.social_bus,
                scheduler=self.scheduler,
                human_registered=self._human_registered,
                active_arcs=self._active_arcs,
                sim_base_ns=self._sim_base_ns,
                kline_archive_5s=self._kline_archive_5s,
                kline_bars=self._kline_bars,
                kline_markers=self._kline_markers,
                recent_tape=self._recent_tape,
                latest_book_payload=self._latest_book_payload,
                total_trades=self._total_trades,
                total_liqs=self._total_liqs,
                last_mark_usd=self._last_mark_usd,
                god_shock_id=self._god_shock_id,
                was_paused=live_was_paused,
            )

            self._live_backup = backup
            self._hist_sandbox = _HistoricalSandbox(
                tmp_dir=tmp_dir,
                uds_path=hist_uds,
                shm_name=hist_shm,
                ex_proc=ex_proc,
                bots_proc=bots_proc,
                client=hist_client,
                social_bus=hist_social,
                scheduler=hist_sched,
            )
            self._in_historical_sandbox = True
            self.client = hist_client
            self.social_bus = hist_social
            self.scheduler = hist_sched
            self.ws_server.broker = hist_sched.broker
            self.historical.client = hist_client

            self._human_registered = False
            self._active_arcs = {}
            self._sim_base_ns = None
            self._kline_archive_5s = []
            self._kline_bars = []
            self._kline_markers = []
            self._historical_facts = []
            self._recent_tape = []
            self._latest_book_payload = None
            self._total_trades = 0
            self._total_liqs = 0
            self._last_mark_usd = 10_000.0
            self._god_shock_id = 1
            hist_sched.start_background_tasks(enable_ambient_noise=False)
            return True
        except BaseException:
            # Roll back synchronously on BaseException (including CancelledError!) so zero resources leak
            if hist_sched is not None:
                try:
                    hist_sched._running = False
                except Exception:
                    pass
            if hist_client is not None:
                try:
                    if hist_client._writer is not None:
                        hist_client._writer.close()
                except Exception:
                    pass
            _terminate_proc_sync(bots_proc, 0.8)
            _terminate_proc_sync(ex_proc, 0.8)
            _unlink_shm_sync(hist_shm)
            shutil.rmtree(tmp_dir, ignore_errors=True)
            _SANDBOX_TMPDIRS.discard(tmp_dir)
            if not live_was_paused and not self._stopping:
                self.scheduler.is_paused = False
                try:
                    await self.client.clock_control(ClockCommand.Resume, self.scheduler.clock_mode)
                except BaseException:
                    pass
            raise

    async def _teardown_historical_sandbox_locked(
        self,
        *,
        keep_live_paused: bool = False,
        defer_live_resume: bool = False,
    ) -> tuple[bool, bool]:
        """Atomically restores Live context FIRST (while paused), then destroys detached sandbox."""
        sb = self._hist_sandbox
        backup = self._live_backup
        if sb is None or backup is None:
            return False, False

        await self._stop_whale_program(broadcast=False)
        self._suppress_exchange_broadcasts = True
        sb.scheduler.is_paused = True
        try:
            await sb.scheduler.cancel_pending_wakeups(reset_metrics=False)
        except Exception:
            pass

        # 1. Atomically swap runtime context BACK to Live (still paused!) BEFORE closing detached sandbox
        #    so 30Hz/4Hz Live snapshots NEVER route into the dying sandbox scheduler!
        self._hist_sandbox = None
        self._live_backup = None
        self.client = backup.client
        self.social_bus = backup.social_bus
        self.scheduler = backup.scheduler
        self.ws_server.broker = backup.scheduler.broker
        self.historical.client = backup.client
        self._human_registered = backup.human_registered
        self._active_arcs = backup.active_arcs
        self._sim_base_ns = backup.sim_base_ns
        self._kline_archive_5s = backup.kline_archive_5s
        self._kline_bars = backup.kline_bars
        self._kline_markers = backup.kline_markers
        self._historical_facts = []
        self._recent_tape = backup.recent_tape
        self._latest_book_payload = backup.latest_book_payload
        self._total_trades = backup.total_trades
        self._total_liqs = backup.total_liqs
        self._last_mark_usd = backup.last_mark_usd
        self._god_shock_id = backup.god_shock_id
        self.scheduler.is_paused = True
        self._in_historical_sandbox = False

        # 2. Tear down detached sandbox cleanly (procs, client, SHM, temp dir)
        try:
            await sb.scheduler.stop()
        except Exception:
            pass
        try:
            await asyncio.wait_for(sb.client.close(), timeout=1.0)
        except Exception:
            pass
        await asyncio.to_thread(_terminate_proc_sync, sb.bots_proc, 1.2)
        await asyncio.to_thread(_terminate_proc_sync, sb.ex_proc, 1.5)
        await asyncio.to_thread(_unlink_shm_sync, sb.shm_name)
        shutil.rmtree(sb.tmp_dir, ignore_errors=True)
        _SANDBOX_TMPDIRS.discard(sb.tmp_dir)

        # 3. Determine whether Live Theatre should resume
        should_resume = False
        if keep_live_paused:
            self.scheduler.is_paused = True
            if not backup.was_paused:
                self._paused_for_replay = True
        elif not backup.was_paused:
            should_resume = True
            if not defer_live_resume:
                self._suppress_exchange_broadcasts = False
                await self._resume_live_exchange()
        else:
            self.scheduler.is_paused = True
            if not defer_live_resume:
                self._suppress_exchange_broadcasts = False
        return True, should_resume

    async def _broadcast_historical_state(self, st: dict[str, Any]) -> None:
        st_out = dict(st)
        st_out["live_preserved"] = bool(self._in_historical_sandbox)
        await self._broadcast_ui("historical_state", st_out)

    async def _inject_historical_wire(self, headline: str) -> None:
        self._god_shock_id += 1
        await self.client.inject_shock(self._god_shock_id, headline)

    async def _broadcast_historical_wire_fact(self, fact: dict[str, Any]) -> None:
        """Human-UI-only dual-track factual context (NEVER injected into exchange or AI prompts!)."""
        payload = {**fact, "sim_ts_ns": self.scheduler._sim_ts_ns}
        self._historical_facts.append(payload)
        if len(self._historical_facts) > 40:
            self._historical_facts = self._historical_facts[-40:]
        if self.enable_ws:
            await self.ws_server.broadcast("historical_wire_fact", payload)

    def _on_historical_mode_change(self, active: bool) -> None:
        # Sparse AI wakeups in Historical Arena save LLM API spend over 9-day event spans
        self.scheduler.price_move_threshold = 0.015 if active else 0.0085
        self.scheduler.suppress_ambient_noise = active

    def _on_pause_change(self, paused: bool) -> None:
        self.scheduler.is_paused = paused

    async def _reset_session_for_historical(
        self, start_price_usd: float, anchor_weight: float, forked: bool
    ) -> None:
        """Performs a clean full-stack session reset (Exchange + Bots + Swarm + UI caches).

        Eliminates stale positions, liquidated/eliminated flags, old wires/posts, and
        initial $10,000 -> scenario-start price cliffs when launching, switching, or
        jumping across Historical Black Swan Arena scenarios.
        """
        # 1. Freeze scheduler & bump epoch immediately so in-flight LLM tasks discard cleanly
        self.scheduler.is_paused = True
        await self.scheduler.cancel_pending_wakeups()

        # 2. Clear runtime caches & active live event arcs / whale programs
        await self._stop_whale_program(broadcast=True)
        self._active_arcs.clear()
        self._kline_archive_5s.clear()
        self._kline_bars.clear()
        self._kline_markers.clear()
        self._historical_facts.clear()
        self._recent_tape.clear()
        self._latest_book_payload = None
        self._total_trades = 0
        self._total_liqs = 0
        self._sim_base_ns = None
        self._last_mark_usd = max(0.01, float(start_price_usd))

        # 3. Reset C++ exchange atomically, pause while re-seeding, and snap opening price
        self.scheduler.clear_reset_ack()
        if self.client.is_connected:
            cmode = self.scheduler.clock_mode
            await self.client.clock_control(ClockCommand.Reset, cmode)
            await self.client.clock_control(ClockCommand.Pause, cmode)

            px_tick = max(100, int(round(self._last_mark_usd * PRICE_SCALE)))
            if not forked and anchor_weight > 0.001:
                weight_ppm = int(round(anchor_weight * RATE_SCALE))
                await self.client.set_external_index(
                    index_price=px_tick,
                    anchor_weight_ppm=weight_ppm,
                    volatility_bps=8,
                    mode_flags=0x03,
                )
            else:
                # Seed empty book directly at scenario's opening price, then release anchor
                await self.client.set_external_index(
                    index_price=px_tick,
                    anchor_weight_ppm=0,
                    volatility_bps=8,
                    mode_flags=0x01,
                )
                await self.client.set_external_index(0, 0, 0, 0)

            # Wait for exchange ClockStateEvent(seq_no=0) ack + brief settle for swanpit-bots
            await self.scheduler.wait_reset_ack(timeout_s=0.30)
            await asyncio.sleep(0.04)

        # 4. Reset Python swarm state & re-register ALL AI desks + external agents + Human Whale
        await self.scheduler.reset_for_new_session(reregister_accounts=True)
        self._human_registered = False
        if self.client.is_connected:
            await self._ensure_human_whale_account()
            await asyncio.sleep(0.02)

        # Broadcast historical_reset BEFORE resuming exchange & starting _driver_loop so opening bar wires/facts are NEVER wiped!
        st_reset = self.historical.public_state()
        st_reset["live_preserved"] = bool(self._in_historical_sandbox)
        await self._broadcast_ui("historical_reset", {"historical_state": st_reset})
        await self._broadcast_arc_states()

        if self.client.is_connected:
            self.scheduler.is_paused = False
            await self.client.clock_control(ClockCommand.Resume, self.scheduler.clock_mode)
        else:
            self.scheduler.is_paused = False

    def _get_ongoing_crisis_bulletins(self) -> list[WireBulletin]:
        """Provides anonymized reminders of still-unresolved crises when multiple crises overlap."""
        out: list[WireBulletin] = []
        for arc in self._active_arcs.values():
            idx = arc["current_idx"]
            stage = arc["stages"][idx]
            if stage["polarity"] == "bear":
                out.append(
                    NewsWireFormatter.format_bulletin(
                        wire_id=int(arc.get("last_wire_id", 0)),
                        sim_ts_ns=int(arc["started_sim_ns"]),
                        raw_headline=f"ONGOING: {stage['headline']}",
                    )
                )
        return out

    def _build_arc_payloads(self) -> list[dict[str, Any]]:
        payloads: list[dict[str, Any]] = []
        for arc in self._active_arcs.values():
            idx = arc["current_idx"]
            stages = arc["stages"]
            cur = stages[idx]
            has_next = idx + 1 < len(stages)
            next_stage = stages[idx + 1] if has_next else None
            elapsed_s = max(0.0, (self.scheduler._sim_ts_ns - arc["started_sim_ns"]) / 1e9)
            next_in_s = max(0.0, next_stage["delay_s"] - elapsed_s) if next_stage else 0.0
            payloads.append(
                {
                    "arc_id": arc["arc_id"],
                    "name": arc["name"],
                    "stage_idx": idx + 1,
                    "total_stages": len(stages),
                    "stage_label": cur["label"],
                    "polarity": cur["polarity"],
                    "has_next": has_next,
                    "next_label": next_stage["label"] if next_stage else "",
                    "next_in_s": round(next_in_s, 1),
                    "auto_advance": arc["auto_advance"],
                }
            )
        return payloads

    async def _advance_arc(self, arc_id: str) -> None:
        arc = self._active_arcs.get(arc_id)
        if not arc:
            return
        next_idx = arc["current_idx"] + 1
        stages = arc["stages"]
        if next_idx >= len(stages):
            self._active_arcs.pop(arc_id, None)
            await self._broadcast_arc_states()
            return
        arc["current_idx"] = next_idx
        stage = stages[next_idx]
        elapsed_s = (self.scheduler._sim_ts_ns - arc["started_sim_ns"]) / 1e9
        if elapsed_s < stage["delay_s"]:
            arc["started_sim_ns"] = self.scheduler._sim_ts_ns - int(stage["delay_s"] * 1e9)
        self._god_shock_id += 1
        arc["last_wire_id"] = self._god_shock_id
        if next_idx >= len(stages) - 1:
            arc["resolved_at_wall"] = time.monotonic()
        await self.client.inject_shock(self._god_shock_id, stage["headline"])
        await self._broadcast_arc_states()

    async def _broadcast_arc_states(self) -> None:
        await self._broadcast_ui("event_arcs", {"arcs": self._build_arc_payloads()})

    def _get_human_whale_pos_lots(self) -> int:
        acct_ev = self.scheduler.account_states.get(HUMAN_WHALE_ACCOUNT_ID)
        if acct_ev is not None and int(acct_ev.position_qty) != 0:
            return int(acct_ev.position_qty)
        sp = self.scheduler.system_pools.get(HUMAN_WHALE_ACCOUNT_ID)
        if sp is not None and abs(sp._sim_pos_qty) > 1e-6:
            return int(round(sp._sim_pos_qty * QTY_SCALE))
        return 0

    def _schedule_flatten_followup(self, *, expected_qty_lots: int) -> None:
        """Sweeps any leftover remainder after Wave 1 if whale pos exceeded current book depth."""
        if not self.client.is_connected or expected_qty_lots <= 0:
            return

        async def _cleanup() -> None:
            try:
                for _ in range(8):
                    await self._sleep_pause_aware(0.35)
                    if not self.client.is_connected:
                        break
                    # Only inspect authoritative AccountStateEvent (avoid stale pre-fill guess)
                    acct_ev = self.scheduler.account_states.get(HUMAN_WHALE_ACCOUNT_ID)
                    if acct_ev is None:
                        break
                    rem_lots = int(acct_ev.position_qty)
                    if abs(rem_lots) <= 0:
                        break
                    close_side = Side.Sell if rem_lots > 0 else Side.Buy
                    await self.client.submit_order(
                        account_id=HUMAN_WHALE_ACCOUNT_ID,
                        side=close_side,
                        order_type=OrderType.Market,
                        tif=TimeInForce.IOC,
                        price=0,
                        qty=abs(rem_lots),
                        flags=int(OrderFlags.ReduceOnly),
                    )
            except (asyncio.CancelledError, OSError):
                return
            finally:
                if self._whale_prog_task is asyncio.current_task():
                    self._whale_prog_task = None

        self._whale_prog_task = asyncio.create_task(_cleanup())

    async def _stop_whale_program(self, *, broadcast: bool = True) -> bool:
        was_active = bool(self._whale_prog_state.get("active"))
        task = self._whale_prog_task
        self._whale_prog_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            was_active = True
        self._whale_prog_state = {"active": False}
        if broadcast and was_active:
            await self._broadcast_ui("whale_program", {"active": False})
        return was_active

    @staticmethod
    def _build_jittered_slices(total_qty: float, count: int) -> list[float]:
        n = max(1, count)
        if n == 1:
            return [round(total_qty, 3)]
        weights = [random.uniform(0.82, 1.18) for _ in range(n)]
        w_sum = sum(weights)
        parts = [round(total_qty * (w / w_sum), 3) for w in weights]
        # Reconcile rounding residue on final slice
        diff = round(total_qty - sum(parts[:-1]), 3)
        parts[-1] = max(0.1, diff)
        return parts

    async def _sleep_pause_aware(self, seconds: float) -> None:
        rem = max(0.0, seconds)
        while rem > 0.0:
            if self.scheduler.is_paused:
                await asyncio.sleep(0.15)
                continue
            step = min(0.15, rem)
            await asyncio.sleep(step)
            rem -= step

    async def _start_whale_program(
        self, *, mode: str, qty_total: float, slices: int, duration_s: float
    ) -> None:
        await self._stop_whale_program(broadcast=False)

        # Build step schedule: list of (phase_key, side_or_None, qty, delay_after_s)
        schedule: list[tuple[str, Optional[Side], float, float]] = []
        if mode in ("twap_buy", "twap_sell"):
            side = Side.Buy if mode == "twap_buy" else Side.Sell
            parts = self._build_jittered_slices(qty_total, slices)
            step_gap = duration_s / max(1, len(parts))
            phase = "twap_buy" if side == Side.Buy else "twap_sell"
            for i, q in enumerate(parts):
                schedule.append((phase, side, q, step_gap if i + 1 < len(parts) else 0.0))
            planned_qty = qty_total
        else:
            # Classic Bart / Whipsaw trap combo:
            # Leg 1 (lure): 3 quick slices totaling qty_total -> 3.0s pause while AIs chase ->
            # Leg 2 (harvest): 4 heavy reverse slices totaling 1.8x qty_total!
            lure_side = Side.Buy if mode == "combo_pump_dump" else Side.Sell
            kill_side = Side.Sell if lure_side == Side.Buy else Side.Buy
            lure_parts = self._build_jittered_slices(qty_total, 3)
            kill_total = round(qty_total * 1.8, 3)
            kill_parts = self._build_jittered_slices(kill_total, 4)
            lure_phase = "lure_pump" if lure_side == Side.Buy else "lure_dump"
            kill_phase = "harvest_dump" if kill_side == Side.Sell else "harvest_pump"
            for i, q in enumerate(lure_parts):
                schedule.append((lure_phase, lure_side, q, 0.7 if i + 1 < len(lure_parts) else 0.0))
            schedule.append(("trap_wait", None, 0.0, 2.8))
            for i, q in enumerate(kill_parts):
                schedule.append((kill_phase, kill_side, q, 0.6 if i + 1 < len(kill_parts) else 0.0))
            planned_qty = round(qty_total + kill_total, 3)

        exec_steps = sum(1 for _, s, _, _ in schedule if s is not None)
        self._whale_prog_state = {
            "active": True,
            "mode": mode,
            "phase": schedule[0][0] if schedule else "",
            "step": 0,
            "total_steps": exec_steps,
            "executed_qty": 0.0,
            "target_qty": round(planned_qty, 2),
        }
        await self._broadcast_ui("whale_program", dict(self._whale_prog_state))

        async def _runner() -> None:
            executed_qty = 0.0
            done_steps = 0
            try:
                for phase, side, q, delay_s in schedule:
                    while self.scheduler.is_paused:
                        await asyncio.sleep(0.15)
                    self._whale_prog_state["phase"] = phase
                    if side is not None and q > 0.0:
                        if not self.client.is_connected:
                            break
                        await self.client.submit_order(
                            account_id=HUMAN_WHALE_ACCOUNT_ID,
                            side=side,
                            order_type=OrderType.Market,
                            tif=TimeInForce.IOC,
                            price=0,
                            qty=max(1, int(round(q * QTY_SCALE))),
                        )
                        done_steps += 1
                        executed_qty = round(executed_qty + q, 3)
                        self._whale_prog_state["step"] = done_steps
                        self._whale_prog_state["executed_qty"] = executed_qty
                    await self._broadcast_ui("whale_program", dict(self._whale_prog_state))
                    if delay_s > 0.0:
                        await self._sleep_pause_aware(delay_s)
            except asyncio.CancelledError:
                raise
            except OSError:
                pass
            finally:
                if self._whale_prog_task is asyncio.current_task():
                    self._whale_prog_task = None
                self._whale_prog_state = {"active": False}
                await self._broadcast_ui("whale_program", {"active": False})

        self._whale_prog_task = asyncio.create_task(_runner())

    async def _event_arc_loop(self) -> None:
        tick = 0
        try:
            while True:
                await asyncio.sleep(0.25)
                if not self._active_arcs:
                    continue
                now_wall = time.monotonic()
                to_advance: list[str] = []
                to_expire: list[str] = []
                for arc_id, arc in list(self._active_arcs.items()):
                    stages = arc["stages"]
                    next_idx = arc["current_idx"] + 1
                    if next_idx >= len(stages):
                        res_at = arc.get("resolved_at_wall")
                        if res_at is not None and (now_wall - res_at) >= 5.0:
                            to_expire.append(arc_id)
                        continue
                    elapsed_s = max(0.0, (self.scheduler._sim_ts_ns - arc["started_sim_ns"]) / 1e9)
                    if arc["auto_advance"] and elapsed_s >= stages[next_idx]["delay_s"]:
                        to_advance.append(arc_id)

                for arc_id in to_expire:
                    self._active_arcs.pop(arc_id, None)
                for arc_id in to_advance:
                    await self._advance_arc(arc_id)
                if to_expire and not to_advance:
                    await self._broadcast_arc_states()
                elif self._active_arcs and not to_advance:
                    tick += 1
                    if tick % 2 == 0:
                        await self._broadcast_arc_states()
        except asyncio.CancelledError:
            return


async def run_forever(runtime: SwarmRuntime, initial_shock: Optional[str] = None) -> None:
    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_ev.set)
        except NotImplementedError:
            pass

    if not await runtime.start():
        raise RuntimeError(f"Failed to connect to swanpit-exchange at {runtime.client.uds_path}")

    print(
        f"[swanpit-swarm] Connected to {runtime.client.uds_path} "
        f"(provider={runtime.router.default_provider}, clock={runtime.scheduler.clock_mode.name}, "
        f"ws=ws://{runtime.ws_server.host}:{runtime.ws_server.bound_port})"
    )

    if initial_shock:
        await asyncio.sleep(1.0)
        await runtime.client.inject_shock(1, initial_shock)

    await stop_ev.wait()
    report = generate_crash_autopsy(
        runtime.scheduler,
        historical_reveal=runtime.historical.autopsy_reveal_summary(),
    )
    await runtime.stop()
    print("\n" + report["markdown"])
