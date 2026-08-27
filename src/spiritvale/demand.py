"""熱門程度 — market-derived popularity / demand.

Independent of how the item rolled: a perfectly rolled item nobody wants is
still worth nothing, and a mediocre roll on a meta piece still sells.  Every
signal here comes from the market APIs (or our own accumulated snapshots), and
each one is optional, so the score degrades to ``confidence="unknown"`` instead
of inventing a number.

Signals, in order of how much they say about demand:

============  ============================================================
price level   this item's price against the median of its own category —
              the strongest single demand proxy in a stall economy
turnover      how often listings actually appear and clear (sample density)
trend         30-day price direction; rising price = demand outrunning supply
scarcity      few listings while priced high = wanted and hard to find
============  ============================================================
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

_EPS = 1e-9

#: Price ratio against category median that counts as maximum heat (20x).
PRICE_SPREAD = 20.0
#: 30-day change that counts as a maximum trend signal.
TREND_FULL_SCALE_PCT = 50.0

_SIGNAL_WEIGHTS: dict[str, float] = {
    "price_level": 0.45,
    "turnover": 0.25,
    "trend": 0.20,
    "scarcity": 0.10,
}


@dataclass(slots=True)
class MarketSnapshot:
    """Everything the demand model can use about one item.

    All fields optional.  ``category_*`` values are the medians across the item's
    own category, which is what makes the price signal comparable between a
    consumable and a boss weapon.
    """

    price: float | None = None
    listing_count: int | None = None
    category_median_price: float | None = None
    category_median_listings: float | None = None
    change_30d_pct: float | None = None
    #: distinct hours in the last 7 days that had at least one listing
    active_samples: int | None = None
    total_samples: int | None = None
    distinct_sellers: int | None = None


@dataclass(slots=True)
class DemandScore:
    score: float
    confidence: str
    signals: dict[str, float] = field(default_factory=dict)
    detail: dict[str, object] = field(default_factory=dict)


def demand_score(snapshot: MarketSnapshot) -> DemandScore:
    """Blend whatever signals are present into 0~1, renormalising the weights.

    Missing signals are dropped rather than treated as zero, so an item with only
    a price still gets a usable (if low-confidence) score.
    """
    signals: dict[str, float] = {}
    detail: dict[str, object] = {}

    # -- price level -------------------------------------------------------
    if snapshot.price and snapshot.price > 0:
        median = snapshot.category_median_price
        if median and median > 0:
            ratio = snapshot.price / median
            signals["price_level"] = _clamp01(
                0.5 + math.log10(max(ratio, _EPS)) / (2.0 * math.log10(PRICE_SPREAD))
            )
            detail["price_ratio_vs_category"] = round(ratio, 3)
        else:
            # no baseline to compare against: absolute price on a log ramp,
            # 1k -> ~0.0, 100M -> ~1.0
            signals["price_level"] = _clamp01((math.log10(snapshot.price) - 3.0) / 5.0)
        detail["price"] = snapshot.price

    # -- turnover ----------------------------------------------------------
    if snapshot.total_samples and snapshot.total_samples > 0:
        active = snapshot.active_samples if snapshot.active_samples is not None else 0
        signals["turnover"] = _clamp01(active / snapshot.total_samples)
        detail["active_samples"] = active
        detail["total_samples"] = snapshot.total_samples

    # -- trend -------------------------------------------------------------
    if snapshot.change_30d_pct is not None:
        signals["trend"] = _clamp01(0.5 + snapshot.change_30d_pct / (2.0 * TREND_FULL_SCALE_PCT))
        detail["change_30d_pct"] = round(snapshot.change_30d_pct, 2)

    # -- scarcity ----------------------------------------------------------
    if snapshot.listing_count is not None:
        baseline = snapshot.category_median_listings or 5.0
        signals["scarcity"] = _clamp01(1.0 / (1.0 + snapshot.listing_count / max(baseline, 1.0)))
        detail["listing_count"] = snapshot.listing_count

    if not signals:
        return DemandScore(score=0.0, confidence="unknown", signals={}, detail=detail)

    weight_sum = sum(_SIGNAL_WEIGHTS[name] for name in signals)
    score = sum(_SIGNAL_WEIGHTS[name] * value for name, value in signals.items()) / weight_sum

    if "price_level" in signals and len(signals) >= 3:
        confidence = "high"
    elif "price_level" in signals:
        confidence = "medium"
    else:
        confidence = "low"

    return DemandScore(
        score=_clamp01(score),
        confidence=confidence,
        signals={k: round(v, 4) for k, v in signals.items()},
        detail=detail,
    )


def median(values: list[float]) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2.0


def pct_change(first: float | None, last: float | None) -> float | None:
    if not first or first <= 0 or last is None:
        return None
    return (last - first) / first * 100.0


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else min(x, 1.0)
