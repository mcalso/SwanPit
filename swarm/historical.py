"""Historical Black Swan Arena Runner (Scheme B: External Spot Index Anchor + Endogenous Perp).

Loads archived offline real-market 5m OHLCV scenarios from `scenarios/*.json` and drives
`swanpit-exchange` & `swanpit-bots` via `SetExternalIndexReq` while firing chronologically
aligned Truman-anonymized historical wires.

Design highlights:
  - Anti-memorization Truman blindness: normalized $10,000 base price, relative Day/Hour clock,
    and anonymized historical headlines (zero real dates/coin names/person names in AI prompts).
  - Adaptive Crisis Slow-Mo: glides briskly over calm pre/post-event days and automatically slows
    down during peak crash windows so AI desks have room to debate, trade, and battle.
  - Real Endogenous Basis Tracking: continuously records perp-vs-spot basis blowout caused by
    AI panic dumps, Human Whale orders, and MM bid-pulls for the Crash Autopsy reveal!
"""

from __future__ import annotations

import asyncio
import json
import math
import os
from typing import Any, Awaitable, Callable, Optional

from .client.ipc_client import AsyncExchangeClient
from .client.wire import ClockCommand, ClockMode, PRICE_SCALE, RATE_SCALE

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
DEFAULT_SCENARIOS_DIR = os.path.join(_REPO_ROOT, "scenarios")


def list_scenarios(scenarios_dir: str = DEFAULT_SCENARIOS_DIR) -> list[dict[str, Any]]:
    """Lists all archived historical Black Swan scenarios with summary metadata."""
    if not os.path.isdir(scenarios_dir):
        return []
    out: list[dict[str, Any]] = []
    for fname in sorted(os.listdir(scenarios_dir)):
        if not fname.endswith(".json"):
            continue
        fpath = os.path.join(scenarios_dir, fname)
        if not os.path.isfile(fpath):
            continue
        try:
            with open(fpath, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            if not isinstance(doc, dict) or not doc.get("id") or not doc.get("bars"):
                continue
            raw_wires = doc.get("wires") or []
            wires_meta = [
                {
                    "bar_idx": int(w.get("bar_idx", 0)),
                    "rel_min": float(w.get("rel_min", 0.0)),
                    "hist_clock": format_relative_hist_clock(float(w.get("rel_min", 0.0))),
                    "utc_iso": str(w.get("utc_iso", "")),
                    "stage": str(w.get("stage", "warn")),
                    "headline": str(w.get("headline", "")),
                    "fact_zh": str(w.get("fact_zh", "")),
                    "fact_en": str(w.get("fact_en", "")),
                }
                for w in raw_wires
                if isinstance(w, dict) and w.get("headline")
            ]
            out.append(
                {
                    "id": doc["id"],
                    "symbol": doc.get("symbol", ""),
                    "interval_min": int(doc.get("interval_min", 5)),
                    "start_iso": doc.get("start_iso", ""),
                    "end_iso": doc.get("end_iso", ""),
                    "first_open_raw": float(doc.get("first_open_raw", 10_000.0)),
                    "blind_codename_zh": doc.get("blind_codename_zh", doc["id"]),
                    "blind_codename_en": doc.get("blind_codename_en", doc["id"]),
                    "real_title_zh": doc.get("real_title_zh", doc["id"]),
                    "real_title_en": doc.get("real_title_en", doc["id"]),
                    "archetype_zh": doc.get("archetype_zh", ""),
                    "archetype_en": doc.get("archetype_en", ""),
                    "summary_zh": doc.get("summary_zh", doc.get("reveal_note_zh", "")),
                    "summary_en": doc.get("summary_en", doc.get("reveal_note_en", "")),
                    "microstructure_lesson_zh": doc.get("microstructure_lesson_zh", ""),
                    "microstructure_lesson_en": doc.get("microstructure_lesson_en", ""),
                    "difficulty": doc.get("difficulty", "★★★★☆"),
                    "reveal_note_zh": doc.get("reveal_note_zh", ""),
                    "reveal_note_en": doc.get("reveal_note_en", ""),
                    "stats": doc.get("stats", {}),
                    "key_indices": doc.get("key_indices", {}),
                    "wire_count": len(wires_meta),
                    "wires": wires_meta,
                }
            )
        except Exception:
            continue
    return out


def load_scenario_bundle(
    scenario_id: str, scenarios_dir: str = DEFAULT_SCENARIOS_DIR
) -> Optional[dict[str, Any]]:
    """Loads a full archived historical scenario bundle safely by ID."""
    clean_id = os.path.basename(str(scenario_id or "").strip())
    if not clean_id or ".." in clean_id or "/" in clean_id:
        return None
    path = os.path.join(scenarios_dir, f"{clean_id}.json")
    if not os.path.isfile(path):
        return None
    with open(path, "r", encoding="utf-8") as fh:
        doc = json.load(fh)
    return doc if isinstance(doc, dict) else None


def format_relative_hist_clock(rel_min: float) -> str:
    """Formats relative elapsed minutes into a Truman-clean clock ('Day 2 · 14:55 UTC')."""
    total_m = max(0, int(round(rel_min)))
    day = (total_m // 1440) + 1
    rem = total_m % 1440
    hh = rem // 60
    mm = rem % 60
    return f"Day {day} · {hh:02d}:{mm:02d} UTC"


class HistoricalScenarioRunner:
    """Drives Scheme B historical scenarios against the live C++20 exchange."""

    def __init__(
        self,
        client: AsyncExchangeClient,
        *,
        scenarios_dir: str = DEFAULT_SCENARIOS_DIR,
        get_local_perp_price: Optional[Callable[[], float]] = None,
        get_clock_mode: Optional[Callable[[], ClockMode]] = None,
        on_state_broadcast: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
        on_wire_inject: Optional[Callable[[str], Awaitable[None]]] = None,
        on_wire_fact: Optional[Callable[[dict[str, Any]], Awaitable[None]]] = None,
        on_mode_change: Optional[Callable[[bool], None]] = None,
        on_pause_change: Optional[Callable[[bool], None]] = None,
        on_session_reset: Optional[Callable[[float, float, bool], Awaitable[None]]] = None,
    ) -> None:
        self.client = client
        self.scenarios_dir = scenarios_dir
        self._get_local_perp_price = get_local_perp_price
        self._get_clock_mode = get_clock_mode
        self._on_state_broadcast = on_state_broadcast
        self._on_wire_inject = on_wire_inject
        self._on_wire_fact = on_wire_fact
        self._on_mode_change = on_mode_change
        self._on_pause_change = on_pause_change
        self._on_session_reset = on_session_reset

        self.active: bool = False
        self.bundle: Optional[dict[str, Any]] = None
        self.blind_mode: bool = False    # Human UI blind toggle ONLY; AI desks are ALWAYS 100% Truman-blind!
        self.bar_idx: int = 0
        self.paused: bool = False
        self.speed: float = 2.5          # 5m bars per wall-clock second (calm pace)
        self.auto_slowmo: bool = True    # slows smoothly during peak crisis window
        self.anchor_weight: float = 0.85 # Scheme B MM external spot anchor weight
        self.forked: bool = False        # True when user cuts anchor -> parallel universe!
        self.finished: bool = False
        self._start_offset_key: str = "pre_shock"

        self.spot_index_usd: float = 10_000.0
        self.peak_neg_basis_bps: float = 0.0
        self.peak_pos_basis_bps: float = 0.0
        self._fired_wire_indices: set[int] = set()
        self._fired_facts: list[dict[str, Any]] = []
        self._task: Optional[asyncio.Task[None]] = None
        self._lock = asyncio.Lock()
        self._jump_epoch: int = 0

    def public_state(self) -> dict[str, Any]:
        if not self.active or self.bundle is None:
            return {
                "active": False,
                "scenario_id": "",
                "blind_mode": self.blind_mode,
            }
        bars = self.bundle.get("bars") or []
        total = len(bars)
        idx = max(0, min(self.bar_idx, max(0, total - 1)))
        cur_bar = bars[idx] if bars else [0.0, 10_000.0, 10_000.0, 10_000.0, 10_000.0, 0.0]
        rel_min = float(cur_bar[0])
        local_px = self._get_local_perp_price() if self._get_local_perp_price else self.spot_index_usd
        spot_px = self.spot_index_usd if self.spot_index_usd > 0 else float(cur_bar[4])
        basis_bps = ((local_px - spot_px) / spot_px * 10_000.0) if (spot_px > 0 and local_px > 0) else 0.0
        if basis_bps < self.peak_neg_basis_bps:
            self.peak_neg_basis_bps = basis_bps
        if basis_bps > self.peak_pos_basis_bps:
            self.peak_pos_basis_bps = basis_bps

        keys = self.bundle.get("key_indices") or {}
        pk_start = int(keys.get("peak_start", 0))
        pk_end = int(keys.get("peak_end", total))
        if self.forked:
            phase = "forked"
        elif self.finished:
            phase = "completed"
        elif pk_start <= idx <= pk_end:
            phase = "peak"
        elif idx < pk_start:
            phase = "pre_event"
        else:
            phase = "aftermath"

        revealed = (not self.blind_mode) or self.finished
        return {
            "active": True,
            "scenario_id": self.bundle["id"],
            "blind_mode": self.blind_mode,
            "revealed": revealed,
            "blind_codename_zh": self.bundle.get("blind_codename_zh", ""),
            "blind_codename_en": self.bundle.get("blind_codename_en", ""),
            "real_title_zh": self.bundle.get("real_title_zh", "") if revealed else "",
            "real_title_en": self.bundle.get("real_title_en", "") if revealed else "",
            "archetype_zh": self.bundle.get("archetype_zh", ""),
            "archetype_en": self.bundle.get("archetype_en", ""),
            "summary_zh": self.bundle.get("summary_zh", self.bundle.get("reveal_note_zh", "")) if revealed else "",
            "summary_en": self.bundle.get("summary_en", self.bundle.get("reveal_note_en", "")) if revealed else "",
            "microstructure_lesson_zh": self.bundle.get("microstructure_lesson_zh", ""),
            "microstructure_lesson_en": self.bundle.get("microstructure_lesson_en", ""),
            "difficulty": self.bundle.get("difficulty", "★★★★☆"),
            "fired_wire_count": len(self._fired_facts),
            "total_wires": len(self.bundle.get("wires") or []),
            "bar_idx": idx,
            "total_bars": total,
            "progress_pct": round((idx / max(1, total - 1)) * 100.0, 1),
            "rel_min": rel_min,
            "hist_clock": format_relative_hist_clock(rel_min),
            "spot_index_usd": round(spot_px, 2),
            "local_perp_usd": round(local_px, 2),
            "basis_bps": round(basis_bps, 2),
            "peak_neg_basis_bps": round(self.peak_neg_basis_bps, 2),
            "peak_pos_basis_bps": round(self.peak_pos_basis_bps, 2),
            "phase": phase,
            "paused": self.paused,
            "speed": round(self.speed, 2),
            "auto_slowmo": self.auto_slowmo,
            "anchor_weight": round(self.anchor_weight, 2),
            "forked": self.forked,
            "finished": self.finished,
            "key_indices": keys,
        }

    def autopsy_reveal_summary(self) -> Optional[dict[str, Any]]:
        """Full reveal block for Crash Autopsy (always reveals real historical event identity!)."""
        if not self.active or self.bundle is None:
            return None
        stats = self.bundle.get("stats") or {}
        return {
            "scenario_id": self.bundle["id"],
            "symbol": self.bundle.get("symbol", ""),
            "start_iso": self.bundle.get("start_iso", ""),
            "end_iso": self.bundle.get("end_iso", ""),
            "first_open_raw": self.bundle.get("first_open_raw", 10_000.0),
            "blind_codename_zh": self.bundle.get("blind_codename_zh", ""),
            "blind_codename_en": self.bundle.get("blind_codename_en", ""),
            "real_title_zh": self.bundle.get("real_title_zh", ""),
            "real_title_en": self.bundle.get("real_title_en", ""),
            "reveal_note_zh": self.bundle.get("reveal_note_zh", ""),
            "reveal_note_en": self.bundle.get("reveal_note_en", ""),
            "summary_zh": self.bundle.get("summary_zh", self.bundle.get("reveal_note_zh", "")),
            "summary_en": self.bundle.get("summary_en", self.bundle.get("reveal_note_en", "")),
            "microstructure_lesson_zh": self.bundle.get("microstructure_lesson_zh", ""),
            "microstructure_lesson_en": self.bundle.get("microstructure_lesson_en", ""),
            "fired_timeline": list(self._fired_facts[-15:]),
            "max_drawdown_pct": stats.get("max_drawdown_pct", 0.0),
            "progress_pct": round((self.bar_idx / max(1, len(self.bundle.get("bars") or []) - 1)) * 100.0, 1),
            "anchor_weight": round(self.anchor_weight, 2),
            "forked": self.forked,
            "peak_neg_basis_bps": round(self.peak_neg_basis_bps, 2),
            "peak_pos_basis_bps": round(self.peak_pos_basis_bps, 2),
        }

    @staticmethod
    def _resolve_offset_idx(bundle: dict[str, Any], offset_key: str) -> int:
        bars = bundle.get("bars") or []
        keys = bundle.get("key_indices") or {}
        k = str(offset_key or "pre_shock").strip().lower()
        if k in ("full", "start"):
            idx = 0
        elif k in ("peak", "peak_start"):
            idx = int(keys.get("peak_start", 0))
        elif k == "aftermath":
            idx = int(keys.get("peak_end", max(0, len(bars) - 1)))
        elif k.isdigit():
            idx = int(k)
        else:
            idx = int(keys.get("pre_shock", 0))
        return max(0, min(idx, max(0, len(bars) - 1)))

    async def start(
        self,
        scenario_id: str,
        *,
        start_offset_key: str = "pre_shock",
        speed: float = 2.5,
        anchor_weight: float = 0.85,
        blind_mode: bool = False,
        auto_slowmo: bool = True,
    ) -> dict[str, Any]:
        bundle = load_scenario_bundle(scenario_id, self.scenarios_dir)
        if bundle is None:
            raise ValueError(f"Unknown historical scenario: {scenario_id}")
        bars = bundle.get("bars") or []
        if not bars:
            raise ValueError(f"Scenario '{scenario_id}' contains no bars")

        sp = float(speed)
        if not math.isfinite(sp):
            sp = 2.5
        aw = float(anchor_weight)
        if not math.isfinite(aw):
            aw = 0.85

        async with self._lock:
            self._jump_epoch += 1
            await self._cancel_task()

            self.bundle = bundle
            self.active = True
            self.blind_mode = bool(blind_mode)
            self.speed = max(0.5, min(12.0, sp))
            self.anchor_weight = max(0.0, min(0.95, aw))
            self.auto_slowmo = bool(auto_slowmo)
            self.forked = self.anchor_weight <= 0.001
            self.paused = False
            self.finished = False
            self._start_offset_key = str(start_offset_key or "pre_shock")
            self.peak_neg_basis_bps = 0.0
            self.peak_pos_basis_bps = 0.0
            self._fired_wire_indices.clear()
            self._fired_facts.clear()

            self.bar_idx = self._resolve_offset_idx(bundle, self._start_offset_key)

            # Mark wires strictly BEFORE start_idx as already passed so jumping doesn't replay old wires
            for w_i, w in enumerate(bundle.get("wires") or []):
                if int(w.get("bar_idx", 0)) < self.bar_idx:
                    self._fired_wire_indices.add(w_i)

            self.spot_index_usd = float(bars[self.bar_idx][1])
            if self._on_mode_change:
                self._on_mode_change(True)

            if self._on_session_reset is not None:
                await self._on_session_reset(self.spot_index_usd, self.anchor_weight, self.forked)
            else:
                await self._set_exchange_paused(False)
                await self._push_index_tick(self.spot_index_usd, vol_bps=8)

            self._task = asyncio.create_task(self._driver_loop())
            state = self.public_state()
            if self._on_state_broadcast:
                await self._on_state_broadcast(state)
            return state

    async def stop(
        self,
        *,
        skip_exchange_commands: bool = False,
        suppress_broadcast: bool = False,
    ) -> dict[str, Any]:
        async with self._lock:
            return await self._stop_locked(
                skip_exchange_commands=skip_exchange_commands,
                suppress_broadcast=suppress_broadcast,
            )

    async def _stop_locked(
        self,
        *,
        skip_exchange_commands: bool = False,
        suppress_broadcast: bool = False,
    ) -> dict[str, Any]:
        self._jump_epoch += 1
        await self._cancel_task()
        was_active = self.active
        was_paused = self.paused
        self.active = False
        self.paused = False
        self.forked = False
        self.finished = False
        self.bundle = None
        self._fired_facts.clear()
        if self._on_mode_change:
            self._on_mode_change(False)
        if not skip_exchange_commands:
            if was_paused:
                await self._set_exchange_paused(False)
            if was_active and self.client.is_connected:
                try:
                    await self.client.set_external_index(0, 0, 0, 0)
                except OSError:
                    pass
        state = self.public_state()
        if self._on_state_broadcast and not suppress_broadcast:
            await self._on_state_broadcast(state)
        return state

    async def _set_exchange_paused(self, paused: bool) -> None:
        if self._on_pause_change:
            self._on_pause_change(paused)
        if self.client.is_connected:
            cmode = self._get_clock_mode() if self._get_clock_mode else ClockMode.RealtimeTheatre
            try:
                await self.client.clock_control(
                    ClockCommand.Pause if paused else ClockCommand.Resume,
                    cmode,
                )
            except OSError:
                pass

    async def control(
        self,
        action: str,
        value: Any = None,
        *,
        skip_exchange_commands: bool = False,
        suppress_broadcast: bool = False,
    ) -> dict[str, Any]:
        act = str(action or "").strip().lower()
        async with self._lock:
            if act == "stop":
                return await self._stop_locked(
                    skip_exchange_commands=skip_exchange_commands,
                    suppress_broadcast=suppress_broadcast,
                )
            if not self.active or self.bundle is None:
                return self.public_state()

            if act == "pause":
                self.paused = True
                await self._set_exchange_paused(True)
            elif act == "resume":
                self.paused = False
                await self._set_exchange_paused(False)
            elif act == "speed":
                sp = float(value if value is not None else 2.5)
                if math.isfinite(sp):
                    self.speed = max(0.5, min(12.0, sp))
            elif act == "auto_slowmo":
                self.auto_slowmo = bool(value)
            elif act == "blind_mode":
                self.blind_mode = bool(value)
            elif act == "anchor":
                aw = float(value)
                if not math.isfinite(aw):
                    raise ValueError("anchor must be finite")
                self.anchor_weight = max(0.0, min(0.95, aw))
                self.forked = self.anchor_weight <= 0.001
                if self.forked:
                    if self.client.is_connected:
                        await self.client.set_external_index(0, 0, 0, 0)
                else:
                    await self._push_index_tick(self.spot_index_usd, vol_bps=12)
            elif act == "detach_fork":
                self.anchor_weight = 0.0
                self.forked = True
                if self.client.is_connected:
                    await self.client.set_external_index(0, 0, 0, 0)
            elif act in ("jump", "restart"):
                bars = self.bundle.get("bars") or []
                target_key = (
                    str(value or self._start_offset_key)
                    if act == "restart"
                    else str(value or "pre_shock")
                )
                self._jump_epoch += 1
                self.bar_idx = self._resolve_offset_idx(self.bundle, target_key)
                self.finished = False
                self.peak_neg_basis_bps = 0.0
                self.peak_pos_basis_bps = 0.0
                self._fired_wire_indices = {
                    w_i
                    for w_i, w in enumerate(self.bundle.get("wires") or [])
                    if int(w.get("bar_idx", 0)) < self.bar_idx
                }
                self._fired_facts.clear()
                self.spot_index_usd = float(bars[self.bar_idx][1])
                was_paused = self.paused
                if self._on_session_reset is not None:
                    await self._on_session_reset(self.spot_index_usd, self.anchor_weight, self.forked)
                    if was_paused:
                        self.paused = True
                        await self._set_exchange_paused(True)
                elif not self.forked:
                    await self._push_index_tick(self.spot_index_usd, vol_bps=10)

            state = self.public_state()
            if self._on_state_broadcast:
                await self._on_state_broadcast(state)
            return state

    async def _cancel_task(self) -> None:
        if self._task is not None:
            task = self._task
            self._task = None
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _push_index_tick(self, price_usd: float, vol_bps: int = 8) -> None:
        if not self.client.is_connected or self.forked or self.anchor_weight <= 0.001:
            return
        px_tick = max(100, int(round(price_usd * PRICE_SCALE)))
        weight_ppm = int(round(self.anchor_weight * RATE_SCALE))
        await self.client.set_external_index(
            index_price=px_tick,
            anchor_weight_ppm=weight_ppm,
            volatility_bps=max(0, min(200, int(vol_bps))),
            mode_flags=0x03,  # active + suppress random micro-wave drift
        )

    async def _driver_loop(self) -> None:
        try:
            while self.active and self.bundle is not None:
                if self.paused or self.finished:
                    await asyncio.sleep(0.10)
                    continue

                epoch = self._jump_epoch
                bars = self.bundle.get("bars") or []
                if self.bar_idx >= len(bars):
                    self.finished = True
                    if self._on_state_broadcast:
                        await self._on_state_broadcast(self.public_state())
                    continue

                cur_idx = self.bar_idx
                bar = bars[cur_idx]
                _, o, h, l, c, _qv = bar
                range_bps = int(round(((h - l) / max(0.01, o)) * 10_000.0))

                # Fire any chronologically aligned dual-track historical wires on this bar:
                #   Track A (AI-blind): strictly anonymized `headline` -> C++ exchange -> NewsWireFormatter -> LLM
                #   Track B (Human-only): real historical fact annotation -> Studio UI ONLY (NEVER enters AI prompts!)
                for w_i, w in enumerate(self.bundle.get("wires") or []):
                    if self._jump_epoch != epoch or not self.active or self.paused:
                        break
                    if w_i not in self._fired_wire_indices and int(w.get("bar_idx", 0)) <= cur_idx:
                        self._fired_wire_indices.add(w_i)
                        if self._on_wire_inject and not self.forked:
                            try:
                                await self._on_wire_inject(str(w["headline"]))
                            except OSError:
                                break
                        if not self.forked:
                            fact_payload = {
                                "scenario_id": str(self.bundle.get("id", "")),
                                "bar_idx": int(w.get("bar_idx", cur_idx)),
                                "rel_min": float(w.get("rel_min", 0.0)),
                                "hist_clock": format_relative_hist_clock(float(w.get("rel_min", 0.0))),
                                "utc_iso": str(w.get("utc_iso", "")),
                                "stage": str(w.get("stage", "warn")),
                                "headline": str(w.get("headline", "")),
                                "fact_zh": str(w.get("fact_zh", "")),
                                "fact_en": str(w.get("fact_en", "")),
                            }
                            self._fired_facts.append(fact_payload)
                            if self._on_wire_fact:
                                await self._on_wire_fact(fact_payload)

                if self._jump_epoch != epoch or not self.active or self.paused:
                    continue

                # Adaptive Crisis Slow-Mo: smoothly decelerate during peak crash window or huge volatile bars
                keys = self.bundle.get("key_indices") or {}
                in_peak = int(keys.get("peak_start", 0)) <= cur_idx <= int(keys.get("peak_end", -1))
                eff_speed = self.speed
                if self.auto_slowmo and (in_peak or range_bps >= 140):
                    eff_speed = min(eff_speed, 0.9 if range_bps >= 200 else 1.25)

                bar_dur_s = 1.0 / max(0.25, eff_speed)
                # Drive 4 realistic intra-bar sub-ticks (capturing true historical wicks!)
                sub_prices = [o, l, h, c] if c >= o else [o, h, l, c]
                sub_sleep = bar_dur_s / 4.0

                aborted = False
                for px in sub_prices:
                    if not self.active or self.paused or self._jump_epoch != epoch:
                        aborted = True
                        break
                    self.spot_index_usd = float(px)
                    if not self.forked:
                        try:
                            await self._push_index_tick(self.spot_index_usd, vol_bps=range_bps)
                        except OSError:
                            aborted = True
                            break
                    await asyncio.sleep(sub_sleep)
                    if self._jump_epoch != epoch:
                        aborted = True
                        break

                if not self.active:
                    break
                if not aborted and not self.paused and self._jump_epoch == epoch:
                    self.bar_idx += 1
                    if self.bar_idx >= len(bars):
                        self.bar_idx = len(bars) - 1
                        self.finished = True
                    if self._on_state_broadcast:
                        await self._on_state_broadcast(self.public_state())
        except asyncio.CancelledError:
            return
