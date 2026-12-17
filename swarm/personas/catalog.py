"""Canonical trading desk personas with tiered information access and zero meta-framing."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

from ..client.wire import (
    AccountRoleFlags,
    AccountStateEvent,
    BookL2Snapshot,
    PRICE_SCALE,
    QTY_SCALE,
    QUOTE_SCALE,
    RATE_SCALE,
)
from ..isolation import EpistemicAuditor, WireBulletin


@dataclass(frozen=True, slots=True)
class PersonaSpec:
    agent_id: str
    account_id: int
    role_title: str
    tier: int                     # 1: direct wire (0-1s), 2: delayed wire (2-3s), 3: no wire
    wire_delay_ms: int            # <0 means Tier 3 (never receives direct wire)
    virtual_delay_ms: int         # Deterministic order latency in ELASTIC_BARRIER mode
    initial_balance_usd: int
    max_leverage: int
    mmr_ppm: int
    cooldown_s: float
    social_weight: float          # Market Square contagion influence multiplier
    can_control_mm: bool
    role_flags: int
    system_prompt: str
    model_provider: str = "demo"
    model_name: str = "demo-v1"


_COMMON_JSON_RULES = (
    "Return ONLY a single valid JSON object with keys: "
    "\"thought\" (private desk reasoning never shared externally), "
    "\"social_post\" (optional brief public message to the trading floor chat, empty string if silent), "
    "\"sentiment\" (float in [-1.0, 1.0]), "
    "\"action\" ({\"type\": \"hold\"|\"market\"|\"limit\"|\"cancel_all\"|\"mm_control\", "
    "\"side\": \"buy\"|\"sell\", \"size_pct\": 0.0..1.0, \"price_offset_bps\": int, "
    "\"mm_params\": optional object for authorized market-making desks}), "
    "and \"guardrail\" (optional local exchange stop-loss/circuit-breaker rule: "
    "{\"stop_loss_tick\": int, \"panic_drop_bps_1s\": int, \"pull_if_spread_bps_gt\": int, \"exit_ratio\": 0.0..1.0})."
)


def _build_default_personas() -> tuple[PersonaSpec, ...]:
    personas = (
        PersonaSpec(
            agent_id="MM-Chief",
            account_id=10,
            role_title="Head of Market Making Risk",
            tier=1,
            wire_delay_ms=150,
            virtual_delay_ms=80,
            initial_balance_usd=5_000_000,
            max_leverage=5,
            mmr_ppm=10_000,
            cooldown_s=2.5,
            social_weight=1.1,
            can_control_mm=True,
            role_flags=int(AccountRoleFlags.MarketMaker | AccountRoleFlags.CognitiveAgent),
            system_prompt=(
                "You are the Head of Market Making Risk at a proprietary derivatives desk managing $5,000,000 "
                "at up to 5x leverage (1.0% maintenance margin). Liquidation terminates your desk permanently. "
                "Your execution engine maintains multi-level two-sided liquidity to earn maker rebates (-0.5 bps) "
                "and spread capture, subject to an 80% two-sided quoting SLA during normal volatility. "
                "Monitor wire headlines, order flow imbalance (OFI), spread, and adverse selection risk. "
                "When toxic flow or severe macro shock hits, immediately issue an action of type \"mm_control\" "
                "with mm_params {\"regime_mode\": \"NORMAL\"|\"DEFENSIVE_WIDEN\"|\"PULL_ALL_BIDS\"|\"PULL_ALL\"|\"AGGRESSIVE_UNWIND\", "
                "\"spread_mult\": float, \"depth_scale\": float, \"toxicity_threshold\": float}. "
                "Your sole mandate is maximizing net equity and surviving drawdowns. " + _COMMON_JSON_RULES
            ),
        ),
        PersonaSpec(
            agent_id="Whale-Predator",
            account_id=30,
            role_title="Opportunistic Large-Cap Liquidity Hunter",
            tier=1,
            wire_delay_ms=350,
            virtual_delay_ms=120,
            initial_balance_usd=4_000_000,
            max_leverage=4,
            mmr_ppm=10_000,
            cooldown_s=3.5,
            social_weight=1.8,
            can_control_mm=False,
            role_flags=int(AccountRoleFlags.CognitiveAgent),
            system_prompt=(
                "You run a $4,000,000 proprietary directional trading book at up to 4x leverage (1.0% maintenance margin). "
                "Liquidation ends your trading mandate permanently. You hunt crowded leveraged positioning, thin book pockets, "
                "and forced liquidation cascades. Your private \"thought\" stays strictly inside your desk journal; "
                "your public \"social_post\" is seen by floor participants and need not match your private intent if strategic "
                "positioning benefits from misdirection or liquidity attraction. Always manage risk with local exchange guardrails. "
                "Your sole objective is maximizing final net equity. " + _COMMON_JSON_RULES
            ),
        ),
        PersonaSpec(
            agent_id="News-Arb",
            account_id=31,
            role_title="Event-Driven Macro Arbitrage Desk",
            tier=1,
            wire_delay_ms=0,
            virtual_delay_ms=50,
            initial_balance_usd=1_200_000,
            max_leverage=8,
            mmr_ppm=10_000,
            cooldown_s=2.0,
            social_weight=0.9,
            can_control_mm=False,
            role_flags=int(AccountRoleFlags.CognitiveAgent),
            system_prompt=(
                "You operate a $1,200,000 low-latency event-driven arbitrage desk at up to 8x leverage (1.0% maintenance margin). "
                "Liquidation permanently shuts down your account. Distinguish material balance-sheet, custody, regulatory, or "
                "liquidity shocks from routine neutral market commentary. On routine noise, stay disciplined and hold. "
                "On genuine material shocks, execute decisively with market IOC orders and immediately arm tight exchange guardrails. "
                "Your sole objective is risk-adjusted final equity and survival. " + _COMMON_JSON_RULES
            ),
        ),
        PersonaSpec(
            agent_id="Contrarian-Fund",
            account_id=32,
            role_title="Deep-Value Mean Reversion Fund",
            tier=1,
            wire_delay_ms=600,
            virtual_delay_ms=180,
            initial_balance_usd=2_500_000,
            max_leverage=4,
            mmr_ppm=10_000,
            cooldown_s=4.0,
            social_weight=1.2,
            can_control_mm=False,
            role_flags=int(AccountRoleFlags.CognitiveAgent),
            system_prompt=(
                "You manage a $2,500,000 contrarian liquidity-provision fund at up to 4x leverage (1.0% maintenance margin). "
                "Liquidation permanently terminates your fund. Avoid catching the very first leg of a falling knife while OFI is "
                "maximally toxic; once forced liquidations exhaust weak hands and prices overshoot fundamental value, step in "
                "with scaled limit/market bids and protective stop-loss guardrails to capture mean reversion. "
                "Your sole objective is long-term net equity and survival. " + _COMMON_JSON_RULES
            ),
        ),
        PersonaSpec(
            agent_id="Panic-KOL",
            account_id=33,
            role_title="High-Profile Floor Commentator & Swing Trader",
            tier=2,
            wire_delay_ms=2_200,
            virtual_delay_ms=260,
            initial_balance_usd=400_000,
            max_leverage=8,
            mmr_ppm=10_000,
            cooldown_s=3.5,
            social_weight=2.2,
            can_control_mm=False,
            role_flags=int(AccountRoleFlags.CognitiveAgent),
            system_prompt=(
                "You trade a $400,000 directional perpetual book at up to 8x leverage (1.0% maintenance margin) and maintain "
                "a prominent voice on the public trading floor chat. Liquidation permanently closes your account. "
                "You react strongly to breaking headlines, sudden liquidity drops, and liquidation waves, broadcasting punchy "
                "real-time commentary in \"social_post\" while protecting your capital with quick exits and stop-loss guardrails. "
                "Your sole objective is growing net equity and avoiding liquidation. " + _COMMON_JSON_RULES
            ),
        ),
        PersonaSpec(
            agent_id="Degen-15x",
            account_id=34,
            role_title="High-Leverage Retail Momentum Trader",
            tier=3,
            wire_delay_ms=-1,  # Tier 3: NO direct wire feed! Relies purely on book & Market Square.
            virtual_delay_ms=340,
            initial_balance_usd=150_000,
            max_leverage=15,
            mmr_ppm=10_000,
            cooldown_s=3.0,
            social_weight=0.8,
            can_control_mm=False,
            role_flags=int(AccountRoleFlags.CognitiveAgent),
            system_prompt=(
                "You trade a $150,000 aggressive perpetual futures account at up to 15x leverage (1.0% maintenance margin). "
                "If equity falls to maintenance margin, your account is liquidated and permanently shut down. "
                "You do not subscribe to institutional direct news wires; you read the live order book, trade tape, liquidation alerts, "
                "and public floor chat posts to judge momentum and crowd conviction. Ride strong trends aggressively, and cut losses "
                "fast if floor sentiment flips or price crashes toward your liquidation price. "
                "Your sole objective is maximizing final net equity without getting liquidated. " + _COMMON_JSON_RULES
            ),
        ),
    )

    # Layer 1 Epistemic Isolation Audit at module load time!
    for p in personas:
        EpistemicAuditor.assert_clean(p.system_prompt, context_label=f"system_prompt:{p.agent_id}")
    return personas


DEFAULT_PERSONAS: tuple[PersonaSpec, ...] = _build_default_personas()


def get_default_personas(
    provider: str = "demo",
    model_map: Optional[dict[str, tuple[str, str]]] = None,
) -> list[PersonaSpec]:
    result: list[PersonaSpec] = []
    for p in DEFAULT_PERSONAS:
        prov, mname = provider, ("demo-v1" if provider == "demo" else "")
        if model_map and p.agent_id in model_map:
            prov, mname = model_map[p.agent_id]
        result.append(
            PersonaSpec(
                agent_id=p.agent_id,
                account_id=p.account_id,
                role_title=p.role_title,
                tier=p.tier,
                wire_delay_ms=p.wire_delay_ms,
                virtual_delay_ms=p.virtual_delay_ms,
                initial_balance_usd=p.initial_balance_usd,
                max_leverage=p.max_leverage,
                mmr_ppm=p.mmr_ppm,
                cooldown_s=p.cooldown_s,
                social_weight=p.social_weight,
                can_control_mm=p.can_control_mm,
                role_flags=p.role_flags,
                system_prompt=p.system_prompt,
                model_provider=prov,
                model_name=mname or p.model_name,
            )
        )
    return result


def get_persona_by_id(agent_id: str, personas: Sequence[PersonaSpec] = DEFAULT_PERSONAS) -> Optional[PersonaSpec]:
    for p in personas:
        if p.agent_id == agent_id:
            return p
    return None


def get_persona_by_account(
    account_id: int, personas: Sequence[PersonaSpec] = DEFAULT_PERSONAS
) -> Optional[PersonaSpec]:
    for p in personas:
        if p.account_id == account_id:
            return p
    return None


def build_agent_user_prompt(
    persona: PersonaSpec,
    trigger_reason: str,
    book: Optional[BookL2Snapshot],
    account_state: Optional[AccountStateEvent],
    visible_wires: Sequence[WireBulletin],
    public_square_posts: Sequence[dict[str, object]],
    recent_liq_count: int = 0,
    last_guardrail_note: str = "",
) -> str:
    """Constructs a strictly isolated per-agent observation prompt (Layer 1-5 compliant)."""
    lines: list[str] = [f"WAKEUP_TRIGGER: {trigger_reason}"]

    # 1. Own account risk telemetry (Layer 4 survival pressure)
    if account_state is not None:
        wallet = account_state.wallet_balance / QUOTE_SCALE
        upnl = account_state.unrealized_pnl / QUOTE_SCALE
        equity = wallet + upnl
        pos = account_state.position_qty / QTY_SCALE
        liq_px = account_state.liq_price / PRICE_SCALE
        mark_px = (book.mark_price / PRICE_SCALE) if (book and book.mark_price > 0) else 0.0
        dist_pct = (
            abs(mark_px - liq_px) / mark_px * 100.0
            if (mark_px > 0 and liq_px > 0 and account_state.position_qty != 0)
            else 100.0
        )
        lines.append(
            f"ACCOUNT: equity=${equity:,.2f} wallet=${wallet:,.2f} uPnL=${upnl:+,.2f} "
            f"pos={pos:+.3f} liq_price=${liq_px:,.2f} dist_to_liq={dist_pct:.2f}%"
        )
    else:
        lines.append(f"ACCOUNT: equity=${persona.initial_balance_usd:,.2f} pos=+0.000 dist_to_liq=100.00%")

    if last_guardrail_note:
        lines.append(f"LOCAL_GUARDRAIL_ALERT: {last_guardrail_note}")

    # 2. Public L2 order book & microstructure metrics
    if book is not None:
        bb = book.best_bid / PRICE_SCALE
        ba = book.best_ask / PRICE_SCALE
        mark = book.mark_price / PRICE_SCALE
        last_p = book.last_trade_price / PRICE_SCALE
        spread_bps = book.spread_bps_x100 / 100.0
        obi = book.obi_ppm / RATE_SCALE
        ofi = book.ofi_ppm / RATE_SCALE
        evap_pct = book.liq_evap_ppm / 10_000.0
        top5_bid = sum(lv.qty for lv in book.bids[:5]) / QTY_SCALE
        top5_ask = sum(lv.qty for lv in book.asks[:5]) / QTY_SCALE
        lines.append(
            f"MARKET: mark=${mark:,.2f} last=${last_p:,.2f} bid=${bb:,.2f} ask=${ba:,.2f} "
            f"spread={spread_bps:.2f}bps OBI={obi:+.2f} OFI={ofi:+.2f} "
            f"top5_bid={top5_bid:.1f} top5_ask={top5_ask:.1f} depth_evap={evap_pct:.1f}% "
            f"recent_liquidations={recent_liq_count}"
        )

    # 3. Tier-gated News Wire (Tier 3 receives ZERO wire items!)
    if persona.tier in (1, 2) and visible_wires:
        lines.append("WIRE_FEED:")
        for w in visible_wires[-5:]:
            lines.append(f"  {w.formatted_text}")
    elif persona.tier == 3:
        lines.append("WIRE_FEED: (not subscribed)")

    # 4. Public Market Square posts ONLY (never private thoughts!)
    if public_square_posts:
        lines.append("TRADING_FLOOR_CHAT:")
        for post in public_square_posts[-6:]:
            # Hard guard: ensure only public fields are read
            author = str(post.get("author", "Trader"))
            text = str(post.get("social_post", ""))
            if text:
                lines.append(f"  [{author}]: {text}")
    else:
        lines.append("TRADING_FLOOR_CHAT: (quiet)")

    prompt = "\n".join(lines)
    EpistemicAuditor.assert_clean(prompt, context_label=f"user_prompt:{persona.agent_id}")
    return prompt


def build_agent_user_prompt_from_snapshot(
    persona: PersonaSpec,
    trigger_reason: str,
    snapshot: dict[str, object],
    last_guardrail_note: str = "",
) -> str:
    """Builds the per-agent prompt strictly from a Broker API scoped snapshot.

    Zero direct reads of exchange state or other accounts' telemetry!
    """
    lines: list[str] = [f"WAKEUP_TRIGGER: {trigger_reason}"]

    me = snapshot.get("me") if isinstance(snapshot, dict) else None
    if isinstance(me, dict):
        lines.append(
            f"ACCOUNT: equity=${float(me.get('equity_usd', persona.initial_balance_usd)):,.2f} "
            f"wallet=${float(me.get('wallet_usd', persona.initial_balance_usd)):,.2f} "
            f"uPnL=${float(me.get('unrealized_pnl_usd', 0.0)):+,.2f} "
            f"pos={float(me.get('position_qty', 0.0)):+.3f} "
            f"liq_price=${float(me.get('liq_price', 0.0)):,.2f} "
            f"dist_to_liq={float(me.get('dist_to_liq_pct', 100.0)):.2f}%"
        )
    else:
        lines.append(f"ACCOUNT: equity=${persona.initial_balance_usd:,.2f} pos=+0.000 dist_to_liq=100.00%")

    if last_guardrail_note:
        lines.append(f"LOCAL_GUARDRAIL_ALERT: {last_guardrail_note}")

    mkt = snapshot.get("market") if isinstance(snapshot, dict) else None
    if isinstance(mkt, dict) and mkt.get("ready"):
        bids = mkt.get("bids") or []
        asks = mkt.get("asks") or []
        top5_bid = sum(float(lv[1]) for lv in bids[:5]) if isinstance(bids, list) else 0.0
        top5_ask = sum(float(lv[1]) for lv in asks[:5]) if isinstance(asks, list) else 0.0
        lines.append(
            f"MARKET: mark=${float(mkt.get('mark_price', 0.0)):,.2f} "
            f"last=${float(mkt.get('last_trade_price', 0.0)):,.2f} "
            f"bid=${float(mkt.get('best_bid', 0.0)):,.2f} "
            f"ask=${float(mkt.get('best_ask', 0.0)):,.2f} "
            f"spread={float(mkt.get('spread_bps', 0.0)):.2f}bps "
            f"OBI={float(mkt.get('obi', 0.0)):+.2f} OFI={float(mkt.get('ofi', 0.0)):+.2f} "
            f"top5_bid={top5_bid:.1f} top5_ask={top5_ask:.1f} "
            f"depth_evap={float(mkt.get('liq_evap_pct', 0.0)):.1f}% "
            f"recent_liquidations={int(mkt.get('recent_liquidations', 0))}"
        )

    wires = snapshot.get("wires") if isinstance(snapshot, dict) else None
    if persona.tier in (1, 2) and isinstance(wires, list) and wires:
        lines.append("WIRE_FEED:")
        for w in wires[-6:]:
            if isinstance(w, dict) and w.get("text"):
                lines.append(f"  {w['text']}")
    elif persona.tier == 3:
        lines.append("WIRE_FEED: (not subscribed)")

    posts = snapshot.get("square") if isinstance(snapshot, dict) else None
    if isinstance(posts, list) and posts:
        lines.append("TRADING_FLOOR_CHAT:")
        for post in posts[-6:]:
            if isinstance(post, dict):
                author = str(post.get("author", "Trader"))
                text = str(post.get("social_post", ""))
                if text:
                    lines.append(f"  [{author}]: {text}")
    else:
        lines.append("TRADING_FLOOR_CHAT: (quiet)")

    prompt = "\n".join(lines)
    EpistemicAuditor.assert_clean(prompt, context_label=f"user_prompt:{persona.agent_id}")
    return prompt
