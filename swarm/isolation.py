"""Truman-Show 4-Layer Epistemic Isolation & NewsWire Anonymization.

Guarantees that no cognitive trading agent ever receives meta-framing ("simulation",
"experiment", "god console", "SwanPit", etc.), private thoughts of peer agents,
or distinguishable tags between god-console shocks and routine financial news.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from typing import Sequence


class EpistemicLeakError(RuntimeError):
    """Raised if meta-framing or private information attempts to cross isolation boundaries."""


class EpistemicAuditor:
    """Static and runtime guard enforcing zero meta-framing in agent prompts & wires."""

    FORBIDDEN_META_TERMS: tuple[str, ...] = (
        "模拟器",
        "模拟盘",
        "仿真平台",
        "黑天鹅交易池",
        "实验环境",
        "角色扮演",
        "注入黑天鹅",
        "上帝控制台",
        "上帝视角",
        "人类测试",
        "swanpit",
        "simulator",
        "simulation",
        "experiment",
        "roleplay",
        "role-play",
        "god console",
        "god mode",
        "injected shock",
        "synthetic test",
        "ai benchmark",
    )

    _COMPILED_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
        (
            term,
            re.compile(
                rf"(?<![a-z0-9]){re.escape(term)}(?![a-z0-9])"
                if all(ord(ch) < 128 for ch in term)
                else re.escape(term),
                re.IGNORECASE,
            ),
        )
        for term in FORBIDDEN_META_TERMS
    )

    @classmethod
    def find_leaks(cls, text: str) -> list[str]:
        return [term for term, pat in cls._COMPILED_PATTERNS if pat.search(text)]

    @classmethod
    def sanitize(cls, text: str, max_passes: int = 8) -> str:
        """Iteratively strips meta-framing terms until fixed-point convergence (blocks nested bypasses)."""
        cleaned = str(text or "")
        for _ in range(max_passes):
            prev = cleaned
            for _term, pat in cls._COMPILED_PATTERNS:
                cleaned = pat.sub("", cleaned)
            # Also catch nested/concatenated ASCII smuggling like 'siSwanPitulator'
            for term in cls.FORBIDDEN_META_TERMS:
                if term == "swanpit":
                    cleaned = re.sub(re.escape(term), "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"[ \t]{2,}", " ", cleaned).strip()
            if cleaned == prev and not cls.find_leaks(cleaned):
                break
        if cls.find_leaks(cleaned):
            return ""
        return cleaned

    @classmethod
    def assert_clean(cls, text: str, context_label: str = "prompt") -> None:
        leaks = cls.find_leaks(text)
        if leaks:
            raise EpistemicLeakError(
                f"Epistemic isolation breach in {context_label}: forbidden terms detected: {leaks}"
            )


@dataclass(frozen=True, slots=True)
class WireBulletin:
    """Uniform anonymized market wire item delivered to Tier 1 / Tier 2 desks."""

    wire_id: int
    sim_ts_ns: int
    formatted_text: str
    raw_headline: str
    is_routine_noise: bool = False  # Internal telemetry ONLY — never exposed to agents!


class NewsWireFormatter:
    """Strips any meta tags and emits uniform cold financial wire lines."""

    _META_PREFIX_RE = re.compile(
        r"^\s*(?:\[(?:GOD|ADMIN|INJECT|TEST|SIM|SHOCK|SWANPIT|EXPERIMENT)\]\s*)+",
        re.IGNORECASE,
    )

    @classmethod
    def format_bulletin(
        cls,
        wire_id: int,
        sim_ts_ns: int,
        raw_headline: str,
        is_routine_noise: bool = False,
        base_epoch_sec: int = 1765900800,
    ) -> WireBulletin:
        cleaned = cls._META_PREFIX_RE.sub("", raw_headline).strip()
        # Iteratively strip meta prefixes & forbidden keywords until convergence
        for _ in range(4):
            prev = cleaned
            cleaned = cls._META_PREFIX_RE.sub("", cleaned).strip()
            cleaned = EpistemicAuditor.sanitize(cleaned)
            if cleaned == prev:
                break
        if not cleaned:
            cleaned = "Market desks report routine cross-venue liquidity rebalancing."

        utc_dt = datetime.datetime.fromtimestamp(
            base_epoch_sec + (sim_ts_ns / 1_000_000_000.0), tz=datetime.timezone.utc
        )
        ts_str = utc_dt.strftime("%H:%M:%S UTC")
        formatted = f"[{ts_str}] [WIRE] {cleaned}"
        EpistemicAuditor.assert_clean(formatted, context_label="NewsWireFormatter")
        return WireBulletin(
            wire_id=wire_id,
            sim_ts_ns=sim_ts_ns,
            formatted_text=formatted,
            raw_headline=cleaned,
            is_routine_noise=is_routine_noise,
        )


class AmbientNoiseFeed:
    """Organic background financial wire stream combining routine updates with realistic mild/ambiguous catalysts.

    Prevents both 'any wire == crash' shortcutting AND dead-flat markets where every AI stays in HOLD!
    Index 0 is strictly a neutral routine bulletin so cold-start discipline tests remain deterministic.
    """

    ROUTINE_HEADLINES: Sequence[str] = (
        "Scheduled weekly derivatives settlement window opens in 45 minutes with normal open interest.",
        "On-chain monitor notes routine cold-wallet consolidation of 1,200 units between known custody addresses.",
        "Regional macro desk previews unchanged core CPI consensus ahead of tomorrow's scheduled release.",
        "Major spot venues report balanced 24h net flows and stable inter-exchange basis spreads.",
        "Network telemetry confirms median block interval steady at target with normal mempool fees.",
        "Quarterly institutional survey shows neutral positioning across perpetual funding desks.",
        "Routine validator upgrade completed across primary nodes with zero downtime reported.",
        "Asia session cash volumes tracking within 5% of 30-day moving average across major pairs.",
    )

    ORGANIC_CATALYST_HEADLINES: Sequence[str] = (
        # Ambiguous / split-opinion microstructure & on-chain rumors (spark AI disagreement!)
        "On-chain alert: 14,500 units moved from dormant whale vault to exchange hot wallet; selling intent unconfirmed.",
        "Desk flow report: institutional spot desk executes steady TWAP accumulation, lifting net buy volume +14%.",
        "Perpetual funding climbs to +0.075%/8h as leveraged long open interest rises 16% — crowding risk debated.",
        "Macro flash: hawkish central bank commentary nudges front-end yields higher, weighing on risk appetite.",
        "Unconfirmed desk chatter cites sovereign wealth fund exploring dip accumulation near current price band.",
        "On-chain tracker flags three linked venture wallets depositing 11,200 units onto spot venues amid thinning bids.",
        "Macro flash: core inflation print arrives 10 bps softer than consensus, sparking risk-on bids across futures.",
        "Major derivatives venue prints $140M put-heavy block options sweep ahead of afternoon macro remarks.",
        "Custody analytics show 9,800 units withdrawn from major exchange reserves to cold storage over the past hour.",
        "Funding flips negative (-0.045%/8h) as basis desks hedge spot inventory via perpetual shorts.",
        "Market briefing: regional asset manager discloses fresh treasury allocation into digital perpetuals.",
        "Prime brokerage note flags cautious de-risking across momentum funds as cross-venue basis narrows.",
    )

    def __init__(self) -> None:
        self._cursor = 0
        # Interleave: index 0 is strictly routine neutral, followed by 2 organic catalysts per 1 routine item
        seq: list[str] = []
        r_len = len(self.ROUTINE_HEADLINES)
        c_len = len(self.ORGANIC_CATALYST_HEADLINES)
        c_idx = 0
        for r_idx in range(r_len):
            seq.append(self.ROUTINE_HEADLINES[r_idx])
            seq.append(self.ORGANIC_CATALYST_HEADLINES[c_idx % c_len])
            c_idx += 1
            seq.append(self.ORGANIC_CATALYST_HEADLINES[c_idx % c_len])
            c_idx += 1
        self._sequence: tuple[str, ...] = tuple(seq)

    def next_headline(self) -> str:
        text = self._sequence[self._cursor % len(self._sequence)]
        self._cursor += 1
        return text
