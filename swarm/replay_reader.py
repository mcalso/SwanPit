"""Binary .swanreplay Reader & Cognitive Sidecar Merger for SwanPit Studio Timeline Player."""

from __future__ import annotations

import json
import os
import struct
from dataclasses import dataclass
from typing import Any, Optional

from .client.wire import (
    BookL2Snapshot,
    ExternalIndexBroadcast,
    GuardrailTriggeredEvent,
    LiquidationEvent,
    MsgType,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    RATE_SCALE,
    SetExternalIndexReq,
    ShockBroadcast,
    Side,
    TelemetryEvent,
    TradeEvent,
    decode_event,
)
from .isolation import NewsWireFormatter

REPLAY_MAGIC = b"SWANRPL1"
MAX_REPLAY_RECORD_BYTES = 65_536  # 64 KiB cap blocks corrupt/crafted OOM
_FILE_HDR_STRUCT = struct.Struct("<8sIIQQqqqiI")
_REC_HDR_STRUCT = struct.Struct("<QQHI")

assert _FILE_HDR_STRUCT.size == 64
assert _REC_HDR_STRUCT.size == 22


@dataclass(slots=True)
class ReplayHeader:
    version: int
    flags: int
    config_hash: int
    rng_seed: int
    price_scale: int
    qty_scale: int
    initial_ref_price: int
    default_mmr_ppm: int


def list_replay_files(replays_dir: str) -> list[dict[str, Any]]:
    """Discovers .swanreplay files under replays_dir safely."""
    results: list[dict[str, Any]] = []
    if not os.path.isdir(replays_dir):
        return results
    for root, _dirs, files in os.walk(replays_dir):
        for fname in sorted(files):
            if not fname.endswith(".swanreplay"):
                continue
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, replays_dir).replace("\\", "/")
            size_bytes = os.path.getsize(full)
            has_cog = os.path.exists(full + ".swancog.jsonl") or os.path.exists(
                full[:-11] + ".swancog.jsonl"
            )
            results.append(
                {
                    "id": rel,
                    "name": fname,
                    "size_bytes": size_bytes,
                    "has_cognitive_track": has_cog,
                }
            )
    return results


def resolve_replay_path(replays_dir: str, rel_id: str) -> Optional[str]:
    """Resolves a relative replay ID safely within replays_dir (blocks path traversal)."""
    if not rel_id or ".." in rel_id or rel_id.startswith("/"):
        return None
    base = os.path.realpath(replays_dir)
    candidate = os.path.realpath(os.path.join(base, rel_id))
    if not candidate.startswith(base + os.sep):
        return None
    if not os.path.isfile(candidate) or not candidate.endswith(".swanreplay"):
        return None
    return candidate


def _find_cognitive_sidecar(replay_path: str) -> Optional[str]:
    for cand in (replay_path + ".swancog.jsonl", replay_path[:-11] + ".swancog.jsonl"):
        if os.path.isfile(cand):
            return cand
    return None


def load_replay_bundle(replay_path: str, max_snapshots: int = 1200) -> dict[str, Any]:
    """Parses a binary .swanreplay file (+ optional .swancog.jsonl) into a Studio timeline bundle."""
    with open(replay_path, "rb") as f:
        raw_hdr = f.read(_FILE_HDR_STRUCT.size)
        if len(raw_hdr) != _FILE_HDR_STRUCT.size:
            raise ValueError("Truncated .swanreplay header")
        magic, ver, flags, cfg_hash, seed, pscale, qscale, ref_px, mmr, _res = (
            _FILE_HDR_STRUCT.unpack(raw_hdr)
        )
        if magic != REPLAY_MAGIC or ver != 1:
            raise ValueError(f"Unsupported .swanreplay magic={magic!r} version={ver}")

        header = ReplayHeader(ver, flags, cfg_hash, seed, pscale, qscale, ref_px, mmr)
        timeline: list[dict[str, Any]] = []
        raw_snapshots: list[dict[str, Any]] = []
        markers: list[dict[str, Any]] = []

        total_trades = 0
        total_liqs = 0
        total_guardrails = 0
        total_shocks = 0
        total_ext_index = 0
        ext_req_fallback: list[dict[str, Any]] = []
        peak_evap_pct = 0.0
        peak_spread_bps = 0.0
        max_backstop_usd = 0.0
        min_ts: Optional[int] = None
        max_ts = 0

        while True:
            rh = f.read(_REC_HDR_STRUCT.size)
            if len(rh) < _REC_HDR_STRUCT.size:
                break
            seq_no, sim_ts_ns, rec_type, plen = _REC_HDR_STRUCT.unpack(rh)
            if plen > MAX_REPLAY_RECORD_BYTES:
                # Corrupt or malicious record length -> stop safely instead of OOM
                break
            payload = f.read(plen) if plen > 0 else b""
            if len(payload) < plen:
                break

            if min_ts is None:
                min_ts = sim_ts_ns
            if sim_ts_ns > max_ts:
                max_ts = sim_ts_ns

            # Capture ingress SetExternalIndexReq (0x0112) as fallback for pre-0x020D recordings
            if rec_type == int(MsgType.SetExternalIndexReq):
                try:
                    req = SetExternalIndexReq.unpack(payload)
                    ext_req_fallback.append(
                        {
                            "sim_ts_ns": sim_ts_ns,
                            "type": "external_index",
                            "data": {
                                "sim_ts_ns": sim_ts_ns,
                                "index_price_usd": req.index_price / PRICE_SCALE,
                                "anchor_weight": round(req.anchor_weight_ppm / RATE_SCALE, 3),
                                "volatility_bps": req.volatility_bps,
                                "mode_flags": req.mode_flags,
                            },
                        }
                    )
                except (struct.error, ValueError):
                    pass
                continue

            # Only decode egress events (0x02xx) for UI playback
            if (rec_type & 0xFF00) != 0x0200:
                continue
            try:
                mt = MsgType(rec_type)
            except ValueError:
                continue
            try:
                ev = decode_event(mt, payload)
            except (struct.error, ValueError, UnicodeDecodeError):
                continue
            if ev is None:
                continue

            if mt == MsgType.BookL2Snapshot:
                assert isinstance(ev, BookL2Snapshot)
                evap_pct = ev.liq_evap_ppm / 10_000.0
                sp_bps = ev.spread_bps_x100 / 100.0
                if evap_pct > peak_evap_pct:
                    peak_evap_pct = evap_pct
                if sp_bps > peak_spread_bps:
                    peak_spread_bps = sp_bps
                raw_snapshots.append(
                    {
                        "sim_ts_ns": ev.sim_ts_ns,
                        "type": "book_l2",
                        "data": {
                            "seq_no": ev.seq_no,
                            "sim_ts_ns": ev.sim_ts_ns,
                            "best_bid": ev.best_bid / PRICE_SCALE,
                            "best_ask": ev.best_ask / PRICE_SCALE,
                            "mid_price": ev.mid_price / PRICE_SCALE,
                            "mark_price": ev.mark_price / PRICE_SCALE,
                            "last_trade_price": ev.last_trade_price / PRICE_SCALE,
                            "spread_bps": round(sp_bps, 2),
                            "obi": round(ev.obi_ppm / RATE_SCALE, 3),
                            "ofi": round(ev.ofi_ppm / RATE_SCALE, 3),
                            "liq_evap_pct": round(evap_pct, 2),
                            "bids": [[lv.price / PRICE_SCALE, lv.qty / QTY_SCALE] for lv in ev.bids[:12]],
                            "asks": [[lv.price / PRICE_SCALE, lv.qty / QTY_SCALE] for lv in ev.asks[:12]],
                        },
                    }
                )
            elif mt == MsgType.TradeEvent:
                assert isinstance(ev, TradeEvent)
                total_trades += 1
                timeline.append(
                    {
                        "sim_ts_ns": ev.sim_ts_ns,
                        "type": "trade",
                        "data": {
                            "trade_id": ev.trade_id,
                            "sim_ts_ns": ev.sim_ts_ns,
                            "price": ev.price / PRICE_SCALE,
                            "qty": ev.qty / QTY_SCALE,
                            "maker_acct": ev.maker_acct,
                            "taker_acct": ev.taker_acct,
                            "side": "buy" if ev.aggressor_side == Side.Buy else "sell",
                            "flags": ev.flags,
                        },
                    }
                )
            elif mt == MsgType.LiquidationEvent:
                assert isinstance(ev, LiquidationEvent)
                total_liqs += 1
                bs_tot = ev.total_backstop_loss_quote / QUOTE_SCALE
                if bs_tot > max_backstop_usd:
                    max_backstop_usd = bs_tot
                liq_data = {
                    "sim_ts_ns": ev.sim_ts_ns,
                    "account_id": ev.account_id,
                    "agent_id": f"Acct-{ev.account_id}",
                    "side": "long" if ev.liquidated_pos_side == Side.Buy else "short",
                    "qty": ev.qty / QTY_SCALE,
                    "exec_price": ev.exec_price / PRICE_SCALE,
                    "loss_usd": round(ev.loss_quote / QUOTE_SCALE, 2),
                    "backstop_absorbed_usd": round(ev.backstop_absorbed_quote / QUOTE_SCALE, 2),
                    "total_backstop_usd": round(bs_tot, 2),
                    "cascade_depth": ev.cascade_depth,
                }
                timeline.append({"sim_ts_ns": ev.sim_ts_ns, "type": "liquidation", "data": liq_data})
                markers.append({"sim_ts_ns": ev.sim_ts_ns, "kind": "liquidation", "label": f"LIQ #{ev.account_id}"})
            elif mt == MsgType.GuardrailTriggeredEvent:
                assert isinstance(ev, GuardrailTriggeredEvent)
                total_guardrails += 1
                gr_data = {
                    "sim_ts_ns": ev.sim_ts_ns,
                    "account_id": ev.account_id,
                    "agent_id": f"Acct-{ev.account_id}",
                    "reason": ev.reason.name,
                    "trigger_price": ev.trigger_price / PRICE_SCALE,
                    "exec_qty": ev.exec_qty / QTY_SCALE,
                    "latency_us": round(ev.trigger_latency_ns / 1000.0, 2),
                }
                timeline.append({"sim_ts_ns": ev.sim_ts_ns, "type": "guardrail", "data": gr_data})
                markers.append({"sim_ts_ns": ev.sim_ts_ns, "kind": "guardrail", "label": f"GUARD #{ev.account_id}"})
            elif mt == MsgType.ShockBroadcast:
                assert isinstance(ev, ShockBroadcast)
                total_shocks += 1
                b = NewsWireFormatter.format_bulletin(ev.wire_id, ev.sim_ts_ns, ev.headline)
                timeline.append(
                    {
                        "sim_ts_ns": ev.sim_ts_ns,
                        "type": "wire_bulletin",
                        "data": {"wire_id": b.wire_id, "sim_ts_ns": b.sim_ts_ns, "text": b.formatted_text},
                    }
                )
                markers.append({"sim_ts_ns": ev.sim_ts_ns, "kind": "shock", "label": b.raw_headline[:48]})
            elif mt == MsgType.TelemetryEvent:
                assert isinstance(ev, TelemetryEvent)
                bs_tot = ev.backstop_total_quote / QUOTE_SCALE
                if bs_tot > max_backstop_usd:
                    max_backstop_usd = bs_tot
                timeline.append(
                    {
                        "sim_ts_ns": ev.sim_ts_ns,
                        "type": "telemetry",
                        "data": {
                            "sim_ts_ns": ev.sim_ts_ns,
                            "ofi": round(ev.ofi_ppm / RATE_SCALE, 3),
                            "liq_evap_pct": round(ev.liq_evap_ppm / 10_000.0, 2),
                            "backstop_total_usd": round(bs_tot, 2),
                            "total_trades": ev.total_trades,
                            "total_liquidations": ev.total_liquidations,
                        },
                    }
                )
            elif mt == MsgType.ExternalIndexBroadcast:
                assert isinstance(ev, ExternalIndexBroadcast)
                total_ext_index += 1
                timeline.append(
                    {
                        "sim_ts_ns": ev.sim_ts_ns,
                        "type": "external_index",
                        "data": {
                            "sim_ts_ns": ev.sim_ts_ns,
                            "index_price_usd": ev.index.index_price / PRICE_SCALE,
                            "anchor_weight": round(ev.index.anchor_weight_ppm / RATE_SCALE, 3),
                            "volatility_bps": ev.index.volatility_bps,
                            "mode_flags": ev.index.mode_flags,
                        },
                    }
                )

    if total_ext_index == 0 and ext_req_fallback:
        timeline.extend(ext_req_fallback)
        total_ext_index = len(ext_req_fallback)

    # Downsample book snapshots evenly if huge while always keeping first & last
    if len(raw_snapshots) > max_snapshots:
        step = len(raw_snapshots) / float(max_snapshots)
        sampled = [raw_snapshots[int(i * step)] for i in range(max_snapshots - 1)]
        sampled.append(raw_snapshots[-1])
        timeline.extend(sampled)
    else:
        timeline.extend(raw_snapshots)

    # Merge optional companion cognitive sidecar (.swancog.jsonl)
    cog_path = _find_cognitive_sidecar(replay_path)
    autopsy_data: Optional[dict[str, Any]] = None
    if cog_path is not None:
        with open(cog_path, "r", encoding="utf-8") as cf:
            for line in cf:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError:
                    continue
                rtype = rec.get("type", "")
                if rtype == "autopsy":
                    autopsy_data = rec.get("data")
                    continue
                if rtype == "wire_bulletin":
                    # Avoid duplicating wire already decoded from .swanreplay
                    continue
                ts = int(rec.get("sim_ts_ns", rec.get("data", {}).get("sim_ts_ns", 0)))
                if ts > max_ts:
                    max_ts = ts
                timeline.append({"sim_ts_ns": ts, "type": rtype, "data": rec.get("data", {})})

    timeline.sort(key=lambda item: item["sim_ts_ns"])
    base_ts = min_ts if min_ts is not None else 0
    duration_ns = max(1, max_ts - base_ts)

    return {
        "file": os.path.basename(replay_path),
        "header": {
            "version": header.version,
            "config_hash": f"0x{header.config_hash:016x}",
            "rng_seed": f"0x{header.rng_seed:016x}",
            "initial_ref_price": header.initial_ref_price / PRICE_SCALE,
        },
        "base_ts_ns": base_ts,
        "end_ts_ns": max_ts,
        "duration_s": round(duration_ns / 1_000_000_000.0, 3),
        "summary": {
            "total_trades": total_trades,
            "total_liquidations": total_liqs,
            "total_guardrails": total_guardrails,
            "total_shocks": total_shocks,
            "total_external_index": total_ext_index,
            "peak_liq_evap_pct": round(peak_evap_pct, 2),
            "peak_spread_bps": round(peak_spread_bps, 2),
            "backstop_absorbed_usd": round(max_backstop_usd, 2),
            "total_events": len(timeline),
        },
        "markers": markers,
        "events": timeline,
        "autopsy": autopsy_data,
    }
