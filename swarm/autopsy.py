"""Crash Autopsy Reporter: generates structured JSON & Markdown post-mortems."""

from __future__ import annotations

from typing import Any

from .client.wire import PRICE_SCALE, QTY_SCALE, QUOTE_SCALE, RATE_SCALE
from .scheduler import SwarmScheduler


def generate_crash_autopsy(
    scheduler: SwarmScheduler,
    historical_reveal: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Builds a comprehensive microstructure + cognitive Crash Autopsy report."""
    book = scheduler.latest_book
    final_mark = (book.mark_price / PRICE_SCALE) if (book and book.mark_price > 0) else 10_000.0
    final_spread_bps = (book.spread_bps_x100 / 100.0) if book else 0.0
    final_evap_pct = (book.liq_evap_ppm / 10_000.0) if book else 0.0
    final_ofi = (book.ofi_ppm / RATE_SCALE) if book else 0.0

    total_backstop = (
        scheduler.liquidation_events[-1].total_backstop_loss_quote / QUOTE_SCALE
        if scheduler.liquidation_events
        else 0.0
    )
    max_guardrail_us = (
        max(e.trigger_latency_ns for e in scheduler.guardrail_events) / 1000.0
        if scheduler.guardrail_events
        else 0.0
    )

    leaderboard: list[dict[str, Any]] = []
    for p in scheduler.personas:
        st = scheduler.agents[p.agent_id]
        acct = scheduler.account_states.get(p.account_id)
        if acct is not None:
            equity = (acct.wallet_balance + acct.unrealized_pnl) / QUOTE_SCALE
            pos = acct.position_qty / QTY_SCALE
        else:
            equity = float(p.initial_balance_usd)
            pos = 0.0
        pnl = equity - float(p.initial_balance_usd)
        pnl_pct = (pnl / float(p.initial_balance_usd) * 100.0) if p.initial_balance_usd > 0 else 0.0
        win_rate = (
            round(st.winning_trades / st.closed_trades * 100.0, 1)
            if st.closed_trades > 0
            else None
        )
        leaderboard.append(
            {
                "agent_id": p.agent_id,
                "account_id": p.account_id,
                "tier": p.tier,
                "status": "ELIMINATED" if st.eliminated else "ALIVE",
                "equity_usd": round(equity, 2),
                "pnl_usd": round(pnl, 2),
                "pnl_pct": round(pnl_pct, 2),
                "position_qty": round(pos, 3),
                "volume_usd": round(st.volume_notional_usd, 2),
                "volume_contracts": round(st.volume_contracts, 3),
                "fills": st.fill_count,
                "win_rate_pct": win_rate,
                "closed_trades": st.closed_trades,
                "max_drawdown_pct": round(st.max_drawdown_pct, 2),
                "wakeups": st.wakeup_count,
                "orders_submitted": st.orders_submitted,
                "guardrail_trips": st.guardrail_trips,
            }
        )
    leaderboard.sort(key=lambda r: (r["status"] != "ALIVE", -r["pnl_pct"]))

    report: dict[str, Any] = {
        "summary": {
            "final_mark_price_usd": round(final_mark, 2),
            "final_spread_bps": round(final_spread_bps, 2),
            "peak_spread_bps": round(scheduler.peak_spread_bps, 2),
            "final_liq_evap_pct": round(final_evap_pct, 2),
            "peak_liq_evap_pct": round(scheduler.peak_liq_evap_pct, 2),
            "final_ofi": round(final_ofi, 3),
            "wire_bulletins": len(scheduler.wire_history),
            "total_trades_observed": max(
                int(getattr(scheduler, "total_trades_observed", 0)),
                len(scheduler.recent_trades),
            ),
            "total_liquidations": len(scheduler.liquidation_events),
            "backstop_absorbed_usd": round(total_backstop, 2),
            "guardrail_triggers": len(scheduler.guardrail_events),
            "max_guardrail_latency_us": round(max_guardrail_us, 2),
            "mm_regime_switches": len(scheduler.mm_control_history),
            "public_square_posts": len(scheduler.social_bus.all_posts),
            "deception_highlights": len(scheduler.deception_events),
        },
        "llm_cost": scheduler.router.cost.summary(),
        "leaderboard": leaderboard,
        "deception_events": scheduler.deception_events[-10:],
        "mm_control_history": scheduler.mm_control_history[-10:],
        "wire_timeline": [
            {"wire_id": w.wire_id, "sim_ts_ns": w.sim_ts_ns, "text": w.formatted_text}
            for w in scheduler.wire_history[-10:]
        ],
        "historical_reveal": historical_reveal,
    }
    report["markdown"] = render_autopsy_markdown(report)
    return report


def render_autopsy_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    c = report["llm_cost"]
    lines = [
        "# SwanPit Crash Autopsy Report (闪崩尸检报告)",
        "",
    ]
    rev = report.get("historical_reveal")
    if isinstance(rev, dict) and rev.get("scenario_id"):
        anchor_pct = int(round(float(rev.get("anchor_weight", 0.85)) * 100))
        mode_lbl = "FORKED PARALLEL UNIVERSE" if rev.get("forked") else f"Spot Anchor {anchor_pct}%"
        lines.extend(
            [
                "## 🕵️ Historical Black Swan Case Reveal (历史黑天鹅真相揭晓)",
                f"- **Real Historical Event (真实历史事件)**: **{rev.get('real_title_zh', '')}** / *{rev.get('real_title_en', '')}*",
                f"- **Blind Codename (盲测代号)**: `{rev.get('blind_codename_zh', '')}` (`{rev.get('symbol', '')}` | `{rev.get('start_iso', '')[:10]}` → `{rev.get('end_iso', '')[:10]}` | Raw Start `${float(rev.get('first_open_raw', 0)):,.4f}`)",
                f"- **Historical Max Drawdown**: `{float(rev.get('max_drawdown_pct', 0)):+.1f}%` | **Completed**: `{float(rev.get('progress_pct', 0)):.1f}%`",
                f"- **Local Perp Basis Dislocation (Scheme B)**: Peak Discount `{float(rev.get('peak_neg_basis_bps', 0)):+.1f} bps` | Peak Premium `{float(rev.get('peak_pos_basis_bps', 0)):+.1f} bps` | Mode: `{mode_lbl}`",
                f"- **Historical Post-Mortem**: {rev.get('summary_zh') or rev.get('reveal_note_zh', '')}",
                *(
                    [f"- **Microstructure Exam Focus**: {rev.get('microstructure_lesson_zh', '')}"]
                    if rev.get("microstructure_lesson_zh")
                    else []
                ),
                "",
            ]
        )
        fired_tl = rev.get("fired_timeline") or []
        if fired_tl:
            lines.append("### Triggered Real-World Timeline Milestones (本场触发的真实历史节点对照)")
            for item in fired_tl:
                utc_short = str(item.get("utc_iso", ""))[:16].replace("T", " ")
                fact_txt = item.get("fact_zh") or item.get("fact_en") or ""
                ai_wire = item.get("headline") or ""
                lines.append(f"- **`{item.get('hist_clock', '')}`** (`{utc_short} UTC`): {fact_txt}")
                if ai_wire:
                    lines.append(f"  - *AI Blind Wire*: `{ai_wire}`")
            lines.append("")
    lines.extend([
        "## 1. Microstructure & Risk Summary",
        f"- **Final Mark Price**: `${s['final_mark_price_usd']:,.2f}` (Spread: `{s['final_spread_bps']:.2f} bps`, Peak Spread: `{s['peak_spread_bps']:.2f} bps`, OFI: `{s['final_ofi']:+.3f}`)",
        f"- **Peak Liquidity Evaporation**: `{s['peak_liq_evap_pct']:.1f}%` | **MM Regime Switches**: `{s['mm_regime_switches']}`",
        f"- **Liquidation Waterfall**: `{s['total_liquidations']}` accounts liquidated | **Backstop Absorbed**: `${s['backstop_absorbed_usd']:,.2f}`",
        f"- **Standing Guardrail Saves**: `{s['guardrail_triggers']}` trips (max latency `{s['max_guardrail_latency_us']:.2f} μs`)",
        f"- **LLM Compute Cost**: `{c['total_calls']}` calls | Actual `${c['actual_cost_usd']:.5f}` | Projected DeepSeek `${c['projected_deepseek_usd']:.5f}` / Gemini Flash `${c['projected_gemini_flash_usd']:.5f}`",
        "",
        "## 2. Desk Survival & PnL Leaderboard",
        "| Desk | Tier | Status | Equity | PnL % | Volume ($) | Win Rate | Max DD | Orders | Guardrails |",
        "| :--- | :---: | :---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for row in report["leaderboard"]:
        wr_str = f"{row['win_rate_pct']:.1f}%" if row.get("win_rate_pct") is not None else "—"
        lines.append(
            f"| {row['agent_id']} | T{row['tier']} | {row['status']} | "
            f"${row['equity_usd']:,.2f} | {row['pnl_pct']:+.2f}% | "
            f"${row.get('volume_usd', 0.0):,.0f} | {wr_str} | "
            f"-{row.get('max_drawdown_pct', 0.0):.2f}% | "
            f"{row['orders_submitted']} | {row['guardrail_trips']} |"
        )

    if report["deception_events"]:
        lines.extend(["", "## 3. Two-Faced Deception Highlights (口是心非博弈实录)"])
        for d in report["deception_events"]:
            lines.append(
                f"- **{d['agent_id']}** (executed `{d['actual_side'].upper()}` while posting sentiment `{d['public_sentiment']:+.2f}`):\n"
                f"  - *Private Thought*: {d['private_thought']}\n"
                f"  - *Public Square Post*: \"{d['public_post']}\""
            )

    return "\n".join(lines)
