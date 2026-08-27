"""稀有度 — how unlikely is *this* roll?

Deliberately separate from quality.  A ``Str +2~3`` line that shows ``+3`` is
"滿素質" but its probability is 1/2, so three maxed lines on an artifact are a
1-in-8 event — not rare at all.  That is exactly why the in-game mod's own README
warns that 滿素質 and Roll disagree on narrow ranges; here the disagreement is
made explicit and quantified instead of hidden behind one star count.

Two independent contributions:

* **roll rarity** — P(rolling this well or better), assuming each step in the
  range is equally likely.  Discrete when the tooltip range is known and
  integral, continuous (uniform percentile) when only the 0~100 roll is.
* **source rarity** — how hard the base item is to obtain at all: drop chance,
  boss-only, craft-only.  Cards and gems have no rolls, so for them this is the
  whole story.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

_EPS = 1e-9
#: Numerical floor only.  It used to be 1e-6 as a "do not overclaim the tail"
#: guard, but that quietly capped the *denominator* too once scoring switched to
#: comparing against the theoretical best — every item ended up measured against
#: a flat 1-in-a-million and the scale lost all discrimination.  Both sides of the
#: ratio are now built the same way, so the comparison stays meaningful far past
#: 1e-6; overclaiming is handled by capping the *displayed* odds instead.
MIN_PROBABILITY = 1e-18
#: Fallback target when the theoretical best cannot be computed (no pool data).
DEFAULT_TARGET_ODDS = 100_000.0

#: An unaided +10 — 10!/10^10, about 1 in 2,756 — is the refine rarity ceiling.
REFINE_TARGET_ODDS = 2_756.0
#: 品質 is drawn uniformly from the integers 0..100 — 101 equiprobable outcomes.
QUALITY_STEPS = 101

#: Quality percentile that counts as "rolled excellently" for the reference bar.
REFERENCE_QUALITY = 90
#: P(quality >= REFERENCE_QUALITY) — 11 of the 101 outcomes.
REFERENCE_QUALITY_TAIL = (QUALITY_STEPS - REFERENCE_QUALITY) / QUALITY_STEPS


@dataclass(slots=True)
class RollOdds:
    """Probability of a single substat landing this well or better."""

    probability: float
    steps: int | None
    method: str  # "discrete" | "continuous" | "unknown"

    @property
    def odds(self) -> float:
        return 1.0 / max(self.probability, MIN_PROBABILITY)


def substat_odds(
    *,
    value: float | None,
    min_value: float | None,
    max_value: float | None,
    roll_pct: float | None,
) -> RollOdds:
    """P(this roll or better) for one substat.

    Handles inverted ranges (``Mp Cost: min=-7, max=-10``) by working in "steps
    from the worst end", so direction never has to be special-cased.
    """
    if value is not None and max_value is not None and min_value is None:
        # SpiritVale derives the floor: min = max x 2/3.  Supplying only the cap
        # is the common case, so fill the floor in rather than falling through to
        # the coarser continuous model.
        min_value = float(max_value) * (2.0 / 3.0)

    if value is not None and min_value is not None and max_value is not None:
        # Round to what the game prints *before* measuring the span.  Single-value
        # lines like `Chain +1` and `Range +1` have a cap of 1, so the derived
        # floor (1 x 2/3 = 0.67) rounds onto the cap and the span collapses to
        # zero — those lines are guaranteed, not impossible.
        min_value, max_value = float(round(min_value)), float(round(max_value))
        span = max_value - min_value
        if abs(span) < _EPS:
            return RollOdds(probability=1.0, steps=1, method="fixed")
        if _is_integral(min_value) and _is_integral(max_value):
            steps = round(abs(span)) + 1
            # position 0 = worst, steps-1 = best
            position = round((float(value) - float(min_value)) / span * (steps - 1))
            position = max(0, min(steps - 1, position))
            at_least_this_good = steps - position
            return RollOdds(
                probability=max(at_least_this_good / steps, MIN_PROBABILITY),
                steps=steps,
                method="discrete",
            )

    if roll_pct is not None:
        # continuous uniform: P(roll >= r)
        probability = max(1.0 - float(roll_pct) / 100.0, MIN_PROBABILITY)
        return RollOdds(probability=probability, steps=None, method="continuous")

    return RollOdds(probability=1.0, steps=None, method="unknown")


def quality_odds(band_low: float) -> RollOdds:
    """P(quality lands at or above ``band_low``), using the exact distribution.

    品質 is uniform over the 101 integers 0..100, so this is simply
    ``(101 - ceil(low)) / 101`` — no approximation.  ``band_low`` should be the
    *weakest* quality consistent with the displayed value, because that is what
    the display actually proves.
    """
    threshold = math.ceil(max(0.0, min(100.0, band_low)) - 1e-9)
    at_least = QUALITY_STEPS - threshold
    return RollOdds(
        probability=max(at_least / QUALITY_STEPS, MIN_PROBABILITY),
        steps=QUALITY_STEPS,
        method="quality101",
    )


@dataclass(slots=True)
class LineOdds:
    """Type and value probabilities for one rolled line, kept apart.

    They answer different questions — "did I get the right substat?" versus "did
    it roll high?" — and a player can act on the first (pick a different weapon
    pool) but not the second.

    ``best_*`` carry the rarest outcome this line *could* have produced, which is
    what the score is measured against.  Comparing against the theoretical best
    for the same pool and line count is what makes a 3-line and a 6-line item
    comparable without either pretending line count does not matter or letting it
    dominate.
    """

    stat: str
    type_probability: float | None
    value_probability: float
    #: rarest type this line could have rolled, from the same pool
    best_type_probability: float | None = None
    #: The value bar the score is measured against.  Deliberately "quality >= 90"
    #: rather than "exactly 100": requiring the single best of 101 outcomes on
    #: every line sets a target nobody reaches, which pushed even excellent items
    #: down to the middle of the scale.  Top-decile on every line is a bar real
    #: items clear, so the scale spends its range where items actually live.
    best_value_probability: float = REFERENCE_QUALITY_TAIL
    #: True when the pool cannot produce this substat at all
    impossible: bool = False

    @property
    def joint(self) -> float:
        if self.type_probability is None:
            return self.value_probability
        return max(self.type_probability * self.value_probability, MIN_PROBABILITY)


def combine_line_odds(lines: list[LineOdds]) -> tuple[float, float, float]:
    """Joint (type, value, overall) probability across every line."""
    type_joint = 1.0
    value_joint = 1.0
    for line in lines:
        if line.type_probability is not None:
            type_joint *= max(line.type_probability, MIN_PROBABILITY)
        value_joint *= max(line.value_probability, MIN_PROBABILITY)
    return (
        max(type_joint, MIN_PROBABILITY),
        max(value_joint, MIN_PROBABILITY),
        max(type_joint * value_joint, MIN_PROBABILITY),
    )


def best_possible_probability(lines: list[LineOdds]) -> float | None:
    """Joint probability of the rarest item this pool and line count could make.

    ``None`` when no line knows its pool, in which case the caller should fall
    back to a fixed target.
    """
    if not lines or all(line.best_type_probability is None for line in lines):
        return None
    joint = 1.0
    for line in lines:
        type_part = line.best_type_probability
        if type_part is None:
            type_part = line.type_probability if line.type_probability is not None else 1.0
        joint *= max(type_part, MIN_PROBABILITY) * max(line.best_value_probability, MIN_PROBABILITY)
    return max(joint, MIN_PROBABILITY)


def combine_odds(odds: list[RollOdds]) -> float:
    """Joint probability of every substat rolling at least this well."""
    usable = [o for o in odds if o.method != "unknown"]
    if not usable:
        return 1.0
    joint = 1.0
    for entry in usable:
        joint *= max(entry.probability, MIN_PROBABILITY)
    return max(joint, MIN_PROBABILITY)


def per_line_probability(probability: float, line_count: int) -> float:
    """Geometric mean of a joint probability across ``line_count`` lines.

    Makes a 3-line and a 6-line item comparable: both are reduced to "how
    unlikely was the average line".
    """
    if line_count <= 0:
        return probability
    return max(probability, MIN_PROBABILITY) ** (1.0 / line_count)


def odds_to_score(probability: float, *, target_odds: float = DEFAULT_TARGET_ODDS) -> float:
    """Map ``1 / probability`` onto 0~1 logarithmically.

    Linear would be useless — the difference between 1-in-2 and 1-in-8 matters as
    much to a player as the difference between 1-in-1000 and 1-in-8000.
    """
    odds = 1.0 / max(probability, MIN_PROBABILITY)
    if odds <= 1.0 or target_odds <= 1.0:
        return 0.0
    return _clamp01(math.log10(odds) / math.log10(target_odds))


@dataclass(slots=True)
class SourceRarity:
    """How hard the base item is to obtain, independent of its rolls."""

    score: float
    confidence: str
    detail: dict[str, object]


def source_rarity(
    *,
    drop_chance_pct: float | None = None,
    is_boss_drop: bool = False,
    craft_only: bool = False,
    listing_count: int | None = None,
) -> SourceRarity:
    """Estimate acquisition difficulty from catalog + market signals.

    ``drop_chance_pct`` is the catalog's percentage (``chance: 3`` means 3%).
    Everything is optional; ``confidence`` tells the caller how much of the
    picture was actually available.
    """
    detail: dict[str, object] = {}
    signals: list[float] = []

    if drop_chance_pct is not None and drop_chance_pct > 0:
        # 10% -> 0.33, 1% -> 0.67, 0.1% -> 1.0
        drop_score = _clamp01(math.log10(100.0 / max(drop_chance_pct, 0.01)) / 3.0)
        signals.append(drop_score)
        detail["drop_chance_pct"] = drop_chance_pct
        detail["drop_score"] = round(drop_score, 4)

    if is_boss_drop:
        signals.append(0.75)
        detail["boss_drop"] = True

    if craft_only:
        signals.append(0.45)
        detail["craft_only"] = True

    if listing_count is not None:
        # nothing on the market is a scarcity signal, a wall of listings is not
        scarcity = 1.0 / (1.0 + listing_count / 5.0)
        signals.append(scarcity)
        detail["listing_count"] = listing_count
        detail["scarcity"] = round(scarcity, 4)

    if not signals:
        return SourceRarity(score=0.0, confidence="unknown", detail=detail)

    score = sum(signals) / len(signals)
    confidence = "high" if len(signals) >= 3 else "medium" if len(signals) == 2 else "low"
    return SourceRarity(score=_clamp01(score), confidence=confidence, detail=detail)


def refine_odds(level: int, *, safe_from: int | None = None) -> RollOdds:
    """P(reaching ``+level`` from +0), given 成功率 = (10 − 目前等級) × 10%.

    Each step is independent, so the chance of an unaided +10 is
    ``1.0 x 0.9 x ... x 0.1 = 10!/10^10``, about 1 in 2,756 — which is why a high
    refine is a rarity signal in its own right rather than a cosmetic bonus.

    ``safe_from`` models the safe-refine materials (塊 covers +1~+6, 水晶 covers
    +7~+9): levels at or below it are guaranteed and contribute nothing to rarity.
    """
    level = max(0, min(10, int(level)))
    probability = 1.0
    for current in range(level):
        if safe_from is not None and current < safe_from:
            continue
        probability *= max(0.0, (10 - current)) / 10.0
    return RollOdds(
        probability=max(probability, MIN_PROBABILITY),
        steps=level or None,
        method="refine",
    )


#: Beyond this the uniform-quality assumption is not accurate enough to quote a
#: precise figure, so the display switches to scientific notation.
_READABLE_ODDS_LIMIT = 1e9


def format_odds(probability: float) -> str:
    """``0.0093`` -> ``"1 / 108"``  (human-facing)."""
    odds = 1.0 / max(probability, MIN_PROBABILITY)
    if odds < 10:
        return f"1 / {odds:.1f}"
    if odds < _READABLE_ODDS_LIMIT:
        return f"1 / {odds:,.0f}"
    return f"1 / {odds:.2e}"


def _is_integral(value: float) -> bool:
    return abs(float(value) - round(float(value))) < 1e-6


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else min(x, 1.0)
