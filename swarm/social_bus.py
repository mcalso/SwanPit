"""Market Square & Social Contagion Bus (strictly public posts ONLY; private thoughts forbidden)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from .client.wire import RATE_SCALE
from .isolation import EpistemicAuditor


@dataclass(frozen=True, slots=True)
class SquarePost:
    post_id: int
    sim_ts_ns: int
    author: str
    account_id: int
    social_post: str
    sentiment: float
    weight: float


class MarketSquareBus:
    """Public trading floor chat with exponential time-decay sentiment contagion.

    Enforces Layer 3 isolation physically: only `social_post` is ever accepted or stored.
    Private `thought` strings cannot enter this bus.
    """

    def __init__(self, half_life_s: float = 15.0, max_posts: int = 200, spike_cooldown_s: float = 3.0) -> None:
        self.half_life_s = max(1.0, half_life_s)
        self.max_posts = max_posts
        self.spike_cooldown_s = max(0.5, spike_cooldown_s)
        self._posts: list[SquarePost] = []
        self._next_id = 1
        self._last_sentiment = 0.0
        self._last_spike_sim_ns = -10_000_000_000

    def reset(self) -> None:
        """Clears all public square posts and contagion state for a fresh session."""
        self._posts.clear()
        self._next_id = 1
        self._last_sentiment = 0.0
        self._last_spike_sim_ns = -10_000_000_000

    def publish(
        self,
        sim_ts_ns: int,
        author: str,
        account_id: int,
        social_post: str,
        sentiment: float,
        weight: float = 1.0,
    ) -> tuple[SquarePost, bool]:
        """Publishes a public message and returns (post, is_social_spike)."""
        clean_text = EpistemicAuditor.sanitize(social_post.strip()[:240])
        clamped_sent = max(-1.0, min(1.0, float(sentiment)))
        post = SquarePost(
            post_id=self._next_id,
            sim_ts_ns=sim_ts_ns,
            author=author,
            account_id=account_id,
            social_post=clean_text,
            sentiment=clamped_sent,
            weight=max(0.1, float(weight)),
        )
        self._next_id += 1
        self._posts.append(post)
        if len(self._posts) > self.max_posts:
            self._posts = self._posts[-self.max_posts :]

        new_sent, panic, _ = self.aggregate_sentiment(sim_ts_ns)
        delta = abs(new_sent - self._last_sentiment)
        since_last_spike_s = (sim_ts_ns - self._last_spike_sim_ns) / 1_000_000_000.0
        raw_spike = (delta >= 0.30) or (panic >= 0.60 and abs(clamped_sent) >= 0.65)
        is_spike = raw_spike and (since_last_spike_s >= self.spike_cooldown_s)
        if is_spike:
            self._last_spike_sim_ns = sim_ts_ns
        self._last_sentiment = new_sent
        return post, is_spike

    def aggregate_sentiment(self, now_sim_ts_ns: int) -> tuple[float, float, int]:
        """Returns (sentiment in [-1, 1], panic_intensity in [0, 1], active_posts_count)."""
        if not self._posts:
            return 0.0, 0.0, 0

        ln2 = math.log(2.0)
        weighted_sum = 0.0
        weight_total = 0.0
        panic_sum = 0.0
        active_count = 0

        for p in self._posts:
            age_s = max(0.0, (now_sim_ts_ns - p.sim_ts_ns) / 1_000_000_000.0)
            if age_s > self.half_life_s * 5.0:
                continue
            decay = math.exp(-ln2 * age_s / self.half_life_s)
            eff_w = p.weight * decay
            weighted_sum += p.sentiment * eff_w
            weight_total += eff_w
            if p.sentiment < 0.0:
                panic_sum += (-p.sentiment) * eff_w
            active_count += 1

        if weight_total <= 1e-9:
            return 0.0, 0.0, 0

        # Slight prior (0.6) avoids a single weak whisper maxing out crowd sentiment
        sentiment = max(-1.0, min(1.0, weighted_sum / (weight_total + 0.6)))
        panic = max(0.0, min(1.0, panic_sum / (weight_total + 0.6)))
        return sentiment, panic, active_count

    def aggregate_ppm(self, now_sim_ts_ns: int) -> tuple[int, int, int]:
        sent, panic, count = self.aggregate_sentiment(now_sim_ts_ns)
        return int(round(sent * RATE_SCALE)), int(round(panic * RATE_SCALE)), count

    def recent_public_posts(
        self,
        limit: int = 6,
        now_sim_ts_ns: int | None = None,
        max_age_s: float | None = None,
    ) -> list[dict[str, Any]]:
        posts = self._posts
        if now_sim_ts_ns is not None and max_age_s is not None:
            cutoff = now_sim_ts_ns - int(max_age_s * 1_000_000_000)
            posts = [p for p in posts if p.sim_ts_ns >= cutoff]
        return [
            {
                "post_id": p.post_id,
                "sim_ts_ns": p.sim_ts_ns,
                "author": p.author,
                "account_id": p.account_id,
                "social_post": p.social_post,
                "sentiment": round(p.sentiment, 3),
            }
            for p in posts[-limit:]
        ]

    @property
    def all_posts(self) -> list[SquarePost]:
        return list(self._posts)
