"""Substat (詞條) rating engine — four orthogonal axes, 0~5 stars each.

The whole point of keeping the axes separate is that they genuinely disagree:

* **詞條好 ≠ 屬性好** — an item can roll every line to its cap and still be
  useless, because the class does not use those stats.  ``roll`` is high, ``value``
  is low.
* **屬性好 ≠ 詞條好** — an item can carry exactly the right stats for the class and
  have rolled badly on all of them.  ``value`` is high, ``roll`` is low.
* **好 ≠ 稀有** — a maxed ``Str +2~3`` is 滿素質 but only a 1-in-2 event; three of
  them is 1-in-8.  ``roll`` is 100%, ``rarity`` is near the floor.
* **稀有 ≠ 值錢** — rarity is physics, demand is a market.  They are read from
  completely different data.

Collapsing these into one number is what makes gear tools lie, so an
:class:`ItemRating` reports all four, plus an ``overall`` for sorting.

Equipment and artifacts roll substats; **cards and gems do not** — their lines are
fixed.  For those the ``roll`` axis is reported as unavailable and ``overall``
renormalises over the remaining axes rather than scoring them zero.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from enum import StrEnum

from .classes import ClassTable, get_class_table
from .config import get_settings
from .demand import MarketSnapshot, demand_score
from .pools import Pool, get_pool_table, main_stat_probability
from .potential import QualityBand, display_range, distinct_display_steps, quality_from_value
from .rarity import (
    DEFAULT_TARGET_ODDS,
    REFINE_TARGET_ODDS,
    LineOdds,
    SourceRarity,
    best_possible_probability,
    combine_line_odds,
    format_odds,
    odds_to_score,
    quality_odds,
    refine_odds,
    source_rarity,
    substat_odds,
)
from .stats import stat_def

_EPS = 1e-9

#: Item kinds whose substats are randomly rolled.
ROLLED_KINDS: frozenset[str] = frozenset({"equipment", "artifacts"})
#: Item kinds with fixed lines — rated on stat value, rarity and demand only.
FIXED_KINDS: frozenset[str] = frozenset({"cards", "gems", "consumables", "materials"})


class ScoreMode(StrEnum):
    """How a single substat's *quality* term is derived."""

    DISPLAY = "display"  # 滿素質: 1.0 when the shown value sits at the cap
    ROLL = "roll"  # internal 0~100 percentile
    BLEND = "blend"  # half each — rewards maxed lines but still ranks them


class Axis(StrEnum):
    ROLL = "roll"  # 詞條品質
    VALUE = "value"  # 屬性價值 (class-dependent)
    RARITY = "rarity"  # 稀有度
    DEMAND = "demand"  # 熱門程度


#: How much each axis contributes to ``overall``.  Missing axes are dropped and
#: the remainder renormalised, so a card (no rolls) or an item with no price data
#: is not punished for what we cannot measure.
DEFAULT_AXIS_WEIGHTS: dict[Axis, float] = {
    Axis.ROLL: 0.30,
    Axis.VALUE: 0.35,
    Axis.RARITY: 0.20,
    Axis.DEMAND: 0.15,
}

#: 0~5.  Index i is the minimum score for (i+1) stars.
DEFAULT_STAR_CUTS: tuple[float, float, float, float, float] = (0.30, 0.50, 0.68, 0.84, 0.95)

TIER_STYLE: dict[int, tuple[str, str, str]] = {
    5: ("★★★★★", "rainbow", "極品"),
    4: ("★★★★", "gold", "頂級"),
    3: ("★★★", "orange", "優秀"),
    2: ("★★", "purple", "不錯"),
    1: ("★", "blue", "堪用"),
    0: ("", "none", "未達標"),
}


@dataclass(frozen=True, slots=True)
class Thresholds:
    """Score -> star-count cuts, shared by every axis."""

    cuts: tuple[float, float, float, float, float] = DEFAULT_STAR_CUTS

    def tier(self, score: float) -> int:
        stars = 0
        for index, cut in enumerate(self.cuts, start=1):
            if score >= cut - _EPS:
                stars = index
        return stars

    @classmethod
    def from_settings(cls) -> Thresholds:
        s = get_settings()
        return cls(cuts=(s.star1_cut, s.star2_cut, s.star3_cut, s.star4_cut, s.star5_cut))


# ---------------------------------------------------------------------------
# inputs
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SubstatInput:
    """One line off a piece of gear, a card or a gem.

    Supply *either* ``min_value``/``max_value`` (the ALT tooltip range) *or*
    ``roll`` (the internal 0~100 percentile), or both.  ``value`` is the number
    the game prints.  Fixed lines on cards/gems just carry ``value``.
    """

    stat: str
    value: float | None = None
    min_value: float | None = None
    max_value: float | None = None
    roll: float | None = None


@dataclass(slots=True)
class ItemContext:
    """Non-substat facts about the item, used by the rarity and demand axes."""

    name: str = ""
    kind: str = "equipment"
    #: Sword / Dagger / Staff ... — used to find the potential pool
    equipment_type: str | None = None
    #: armour slot (頭飾 / 胸甲 / 飾品 ...) when the item is not a weapon
    slot: str | None = None
    refine: int = 0
    drop_chance_pct: float | None = None
    is_boss_drop: bool = False
    craft_only: bool = False
    market: MarketSnapshot | None = None

    @property
    def has_rolls(self) -> bool:
        return self.kind in ROLLED_KINDS

    def pool(self) -> Pool | None:
        """The potential pool this item draws from, if it can be resolved.

        Resolved per *item*, not per weapon type — kunai are daggers that draw
        from the ranged pool, so the item name takes precedence.
        """
        table = get_pool_table()
        if table is None:
            return None
        return table.pool_for(
            equipment_type=self.equipment_type, slot=self.slot, item_name=self.name
        )


# ---------------------------------------------------------------------------
# outputs
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class SubstatScore:
    stat: str
    label: str
    value: float | None
    min_value: float | None
    max_value: float | None
    roll_pct: float | None
    #: quality range consistent with the displayed value (rounding is lossy)
    quality_low: float | None
    quality_high: float | None
    #: how many different numbers this line can print — 2 means "maxed" is a coin flip
    display_steps: int | None
    is_maxed: bool
    weight: float
    weight_norm: float
    #: 0~1, how well it rolled — class-independent (詞條好不好)
    roll_quality: float
    #: 0~1, how much this class cares about the stat (屬性好不好)
    stat_value: float
    roll_stars: int
    value_stars: int
    #: 0~5, roll_quality x stat_value — "is this line good *for me*"
    stars: int
    odds: float
    odds_label: str
    odds_method: str
    relevant: bool
    note: str | None = None

    @property
    def mark(self) -> str:
        return TIER_STYLE[self.stars][0]


@dataclass(slots=True)
class AxisScore:
    axis: Axis
    label: str
    score: float | None
    stars: int | None
    confidence: str
    detail: dict[str, object] = field(default_factory=dict)

    @property
    def available(self) -> bool:
        return self.score is not None

    @property
    def mark(self) -> str:
        return TIER_STYLE[self.stars][0] if self.stars is not None else "—"


@dataclass(slots=True)
class ItemRating:
    item_name: str
    kind: str
    class_name: str | None
    mode: ScoreMode
    #: 詞條品質 — how well it rolled (None for cards/gems)
    roll: AxisScore
    #: 屬性價值 — how much the class wants these stats
    value: AxisScore
    #: 稀有度 — probability of this roll + acquisition difficulty
    rarity: AxisScore
    #: 熱門程度 — market demand
    demand: AxisScore
    #: weighted blend of the available axes, and the headline star count
    overall_score: float
    stars: int
    mark: str
    color: str
    tier_label: str
    maxed_count: int
    substat_count: int
    roll_avg: float | None
    class_fit: float
    off_class: bool
    substats: list[SubstatScore] = field(default_factory=list)
    axis_weights: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def axes(self) -> list[AxisScore]:
        return [self.roll, self.value, self.rarity, self.demand]

    def summary_line(self) -> str:
        """One-liner in roughly the shape the in-game mod prints."""
        parts = [f"{self.mark} {self.tier_label}".strip()]
        if self.roll.available:
            parts.append(f"詞條 {self.roll.mark or '-'}")
        parts.append(f"屬性 {self.value.mark or '-'}")
        parts.append(f"稀有 {self.rarity.mark or '-'}")
        parts.append(f"熱門 {self.demand.mark or '-'}")
        if self.substat_count:
            parts.append(f"滿素質 {self.maxed_count}/{self.substat_count}")
        if self.roll_avg is not None:
            parts.append(f"Roll {self.roll_avg:.0f}%")
        if self.class_name:
            parts.append(f"{self.class_name} 適配 {self.class_fit * 100:.0f}%")
        return "   ".join(parts)


# ---------------------------------------------------------------------------
# per-substat maths
# ---------------------------------------------------------------------------


def compute_quality(sub: SubstatInput) -> tuple[float | None, QualityBand | None]:
    """Recover 0~100 quality, preferring the game's own formula.

    Three sources, best first:

    1. ``sub.roll`` — the internal percentile: exact, nothing to infer.
    2. ``sub.value`` + ``sub.max_value`` — invert
       ``value = max x (2/3 + 1/3 x q/100)``.  The display is rounded, so this
       yields a *band*; its midpoint is the point estimate and the band travels
       alongside so callers can see how much that estimate is worth.
    3. ``value`` + an explicitly supplied ``min``/``max`` — plain interpolation,
       kept for data that did not come from this game's formula.
    """
    if sub.roll is not None:
        point = _clamp01(float(sub.roll) / 100.0) * 100.0
        return point, QualityBand(point, point, exact=True)

    if sub.value is not None and sub.max_value is not None:
        band = quality_from_value(float(sub.value), float(sub.max_value))
        return band.midpoint, band

    if sub.value is None or sub.min_value is None or sub.max_value is None:
        return None, None

    span = float(sub.max_value) - float(sub.min_value)
    if abs(span) < _EPS:
        point = 100.0 if math.isclose(float(sub.value), float(sub.min_value), abs_tol=1e-6) else 0.0
        return point, QualityBand(point, point, exact=True)
    point = _clamp01((float(sub.value) - float(sub.min_value)) / span) * 100.0
    return point, QualityBand(point, point, exact=True)


def compute_roll_pct(sub: SubstatInput) -> float | None:
    """Point estimate of quality — see :func:`compute_quality` for the band."""
    return compute_quality(sub)[0]


def compute_is_maxed(sub: SubstatInput, roll_pct: float | None) -> bool:
    """滿素質: does the *shown* value already sit at the cap?"""
    if sub.value is not None and sub.max_value is not None:
        _, printed_max = display_range(float(sub.max_value))
        return math.isclose(float(sub.value), printed_max, rel_tol=1e-6, abs_tol=0.5 - 1e-9)
    if roll_pct is not None:
        return roll_pct >= 100.0 - 1e-6
    return False


def _quality(mode: ScoreMode, roll_pct: float | None, is_maxed: bool) -> tuple[float, str | None]:
    roll_unit = None if roll_pct is None else roll_pct / 100.0
    if mode is ScoreMode.DISPLAY:
        return (1.0 if is_maxed else 0.0), None
    if mode is ScoreMode.ROLL:
        if roll_unit is None:
            return (1.0 if is_maxed else 0.0), "no roll data, fell back to display-max"
        return roll_unit, None
    if roll_unit is None:
        return (1.0 if is_maxed else 0.0), "no roll data, fell back to display-max"
    return 0.5 * (1.0 if is_maxed else 0.0) + 0.5 * roll_unit, None


def score_substat(
    sub: SubstatInput,
    *,
    class_name: str | None = None,
    mode: ScoreMode = ScoreMode.DISPLAY,
    table: ClassTable | None = None,
    thresholds: Thresholds | None = None,
) -> SubstatScore:
    """Score one line on both axes that apply to a single line.

    ``roll_stars`` is how well it rolled, ``value_stars`` is how much the class
    cares, and ``stars`` is the product — "is this line good *for me*".  A maxed
    ``Int`` gets ``roll_stars=5`` for everyone, ``value_stars=5`` for a Wizard and
    ``value_stars=0`` for a Berserker.
    """
    table = table or get_class_table()
    thresholds = thresholds or Thresholds.from_settings()

    definition = stat_def(sub.stat)
    roll_pct, band = compute_quality(sub)
    is_maxed = compute_is_maxed(sub, roll_pct)
    roll_quality, note = _quality(mode, roll_pct, is_maxed)

    steps = distinct_display_steps(sub.max_value) if sub.max_value is not None else None
    if note is None and steps is not None and steps <= 2 and is_maxed and band is not None:
        note = (
            f"\u5340\u9593\u53ea\u6709 {steps} \u7a2e\u986f\u793a\u503c\uff0c"
            f"\u300c\u6eff\u300d\u7684\u542b\u91d1\u91cf\u4f4e"
            f"\uff08\u54c1\u8cea {band.low:.0f}~{band.high:.0f}%\uff09"
        )

    weight = table.weight_for(class_name, definition.key)
    weight_norm = _clamp01(weight / table.star_reference_weight)

    odds = substat_odds(
        value=sub.value,
        min_value=sub.min_value,
        max_value=sub.max_value,
        roll_pct=roll_pct,
    )

    return SubstatScore(
        stat=definition.key,
        label=definition.label,
        value=None if sub.value is None else float(sub.value),
        min_value=None if sub.min_value is None else float(sub.min_value),
        max_value=None if sub.max_value is None else float(sub.max_value),
        roll_pct=roll_pct,
        quality_low=band.low if band else None,
        quality_high=band.high if band else None,
        display_steps=steps,
        is_maxed=is_maxed,
        weight=weight,
        weight_norm=weight_norm,
        roll_quality=roll_quality,
        stat_value=weight_norm,
        roll_stars=thresholds.tier(roll_quality),
        value_stars=thresholds.tier(weight_norm),
        stars=thresholds.tier(roll_quality * weight_norm),
        odds=odds.probability,
        odds_label=format_odds(odds.probability),
        odds_method=odds.method,
        relevant=weight > _EPS,
        note=note,
    )


# ---------------------------------------------------------------------------
# whole-item rating
# ---------------------------------------------------------------------------


def rate_item(
    substats: list[SubstatInput],
    *,
    context: ItemContext | None = None,
    class_name: str | None = None,
    mode: ScoreMode | str | None = None,
    table: ClassTable | None = None,
    thresholds: Thresholds | None = None,
    axis_weights: dict[Axis, float] | None = None,
    target_odds: float = DEFAULT_TARGET_ODDS,
) -> ItemRating:
    """Rate one item on all four axes.

    Works for equipment, artifacts, cards and gems — ``context.kind`` decides
    whether the roll axis applies at all.
    """
    table = table or get_class_table()
    thresholds = thresholds or Thresholds.from_settings()
    mode = _coerce_mode(mode)
    context = context or ItemContext()
    axis_weights = dict(axis_weights or DEFAULT_AXIS_WEIGHTS)
    notes: list[str] = []

    # ``None`` means "rate without a class" and is supported; a name that does not
    # exist is a mistake, and silently treating it as None would hide it.
    if class_name is not None and table.get(class_name) is None:
        table.require(class_name)

    scored = [
        score_substat(s, class_name=class_name, mode=mode, table=table, thresholds=thresholds)
        for s in substats
    ]

    # -- 詞條品質 -----------------------------------------------------------
    if not scored:
        roll_axis = AxisScore(Axis.ROLL, "詞條品質", None, None, "unknown", {"reason": "no substats"})
        notes.append("no substats supplied")
    elif not context.has_rolls:
        roll_axis = AxisScore(
            Axis.ROLL,
            "詞條品質",
            None,
            None,
            "not_applicable",
            {"reason": f"{context.kind} lines are fixed, not rolled"},
        )
    else:
        roll_mean = sum(s.roll_quality for s in scored) / len(scored)
        roll_axis = AxisScore(
            Axis.ROLL,
            "詞條品質",
            roll_mean,
            thresholds.tier(roll_mean),
            "high" if all(s.roll_pct is not None for s in scored) else "medium",
            {
                "mode": mode.value,
                "maxed": sum(1 for s in scored if s.is_maxed),
                "count": len(scored),
            },
        )

    # -- 屬性價值 (class) ---------------------------------------------------
    weight_sum = sum(s.weight for s in scored)
    class_fit = _clamp01(weight_sum / (len(scored) * table.reference_weight)) if scored else 0.0
    off_class = class_name is not None and class_fit < 0.35
    if off_class:
        notes.append(f"class fit {class_fit * 100:.0f}% — 這件基本上不是 {class_name} 在穿的")

    if not scored:
        value_axis = AxisScore(Axis.VALUE, "屬性價值", None, None, "unknown", {})
    else:
        value_mean = sum(s.stat_value for s in scored) / len(scored)
        value_axis = AxisScore(
            Axis.VALUE,
            "屬性價值",
            value_mean,
            thresholds.tier(value_mean),
            "high" if class_name else "low",
            {
                "class": class_name,
                "class_fit": round(class_fit, 4),
                "best_line": max(scored, key=lambda s: s.stat_value).label,
                "dead_lines": [s.label for s in scored if not s.relevant],
            },
        )
        if class_name is None:
            notes.append("no class given — 屬性價值 assumes every stat is equally useful")

    # -- 稀有度 -------------------------------------------------------------
    rarity_axis = _rarity_axis(
        scored, context=context, thresholds=thresholds, target_odds=target_odds
    )

    off_pool = rarity_axis.detail.get("not_in_pool")
    if off_pool:
        pool_name = rarity_axis.detail.get("pool")
        notes.append(
            f"{'、'.join(str(x) for x in off_pool)} 不在「{pool_name}」池裡 — "
            "這件洗不出這條，請確認詞條或裝備型別填對了"
        )

    # -- 熱門程度 -----------------------------------------------------------
    demand = demand_score(context.market or MarketSnapshot())
    demand_axis = AxisScore(
        Axis.DEMAND,
        "熱門程度",
        None if demand.confidence == "unknown" else demand.score,
        None if demand.confidence == "unknown" else thresholds.tier(demand.score),
        demand.confidence,
        {"signals": demand.signals, **demand.detail},
    )
    if demand.confidence == "unknown":
        notes.append("no market data for this item yet — 熱門程度 unavailable")

    # -- overall ------------------------------------------------------------
    axes = {Axis.ROLL: roll_axis, Axis.VALUE: value_axis, Axis.RARITY: rarity_axis, Axis.DEMAND: demand_axis}
    usable = {a: axes[a] for a in axes if axes[a].score is not None}
    if usable:
        total_weight = sum(axis_weights.get(a, 0.0) for a in usable) or 1.0
        overall = sum(axis_weights.get(a, 0.0) * axes[a].score for a in usable) / total_weight  # type: ignore[operator]
        applied = {a.value: round(axis_weights.get(a, 0.0) / total_weight, 4) for a in usable}
    else:
        overall = 0.0
        applied = {}

    stars = thresholds.tier(overall)
    mark, color, tier_label = TIER_STYLE[stars]
    rolls = [s.roll_pct for s in scored if s.roll_pct is not None]

    return ItemRating(
        item_name=context.name,
        kind=context.kind,
        class_name=class_name,
        mode=mode,
        roll=roll_axis,
        value=value_axis,
        rarity=rarity_axis,
        demand=demand_axis,
        overall_score=overall,
        stars=stars,
        mark=mark,
        color=color,
        tier_label=tier_label,
        maxed_count=sum(1 for s in scored if s.is_maxed),
        substat_count=len(scored),
        roll_avg=sum(rolls) / len(rolls) if rolls else None,
        class_fit=class_fit,
        off_class=off_class,
        substats=scored,
        axis_weights=applied,
        notes=notes,
    )


def _rarity_axis(
    scored: list[SubstatScore],
    *,
    context: ItemContext,
    thresholds: Thresholds,
    target_odds: float,
) -> AxisScore:
    """Blend roll rarity with acquisition rarity."""
    detail: dict[str, object] = {}
    parts: list[tuple[float, float]] = []  # (weight, score)

    if scored and context.has_rolls:
        pool = context.pool()
        lines: list[LineOdds] = []
        for index, sub in enumerate(scored):
            value_probability = (
                quality_odds(sub.quality_low).probability
                if sub.quality_low is not None
                else sub.odds
            )
            # Line 1 is always one of the six main stats and never comes from the
            # pool, so it gets a flat 1/6 rather than a pool lookup.
            main = main_stat_probability(sub.stat)
            if index == 0 and main is not None:
                type_probability: float | None = main
                impossible = False
            elif pool is not None:
                type_probability = pool.line_probability(sub.stat)
                impossible = type_probability is None
            else:
                type_probability = None
                impossible = False
            # The yardstick: the rarest this same line could possibly have been.
            if index == 0 and main is not None:
                best_type = main_stat_probability(sub.stat)
            elif pool is not None:
                best_type = pool.rarest_line_probability()
            else:
                best_type = None

            lines.append(
                LineOdds(
                    stat=sub.stat,
                    type_probability=type_probability,
                    value_probability=value_probability,
                    best_type_probability=best_type,
                    impossible=impossible,
                )
            )

        type_joint, value_joint, joint = combine_line_odds(lines)

        # Score against the theoretical best for THIS pool and line count, so an
        # item is judged on how close to perfect it got rather than on how many
        # substats it happens to have.  More lines raise the ceiling as well as
        # the roll, which is the honest treatment: a perfect 5-line weapon really
        # is rarer than a perfect 3-line one, just not by orders of magnitude.
        best = best_possible_probability(lines)
        scale = 1.0 / best if best else target_odds
        roll_rarity = odds_to_score(joint, target_odds=scale)
        parts.append((0.55, roll_rarity))
        detail["roll_probability"] = joint
        detail["roll_odds"] = format_odds(joint)
        detail["roll_rarity_score"] = round(roll_rarity, 4)
        if best:
            detail["best_possible_odds"] = format_odds(best)
        # Reported apart because a player can act on the type (reroll it with
        # 毀滅精華, or pick a weapon in a different pool) but not on the value.
        detail["type_odds"] = format_odds(type_joint)
        detail["value_odds"] = format_odds(value_joint)
        if pool is not None:
            detail["pool"] = pool.name_zh
            detail["pool_groups"] = pool.group_count
            off_pool = [line.stat for line in lines if line.impossible]
            if off_pool:
                detail["not_in_pool"] = off_pool
        else:
            detail["pool"] = None

    # Refine is its own probability — 成功率 = (10 − 等級) × 10% — and belongs
    # beside the roll rather than multiplied into it, so a high refine cannot
    # carry a badly rolled item and a perfect roll is not punished for being +0.
    if context.refine:
        refine = refine_odds(context.refine)
        refine_score = odds_to_score(refine.probability, target_odds=REFINE_TARGET_ODDS)
        parts.append((0.20, refine_score))
        detail["refine"] = context.refine
        detail["refine_odds"] = format_odds(refine.probability)
        detail["refine_rarity_score"] = round(refine_score, 4)

    listing_count = context.market.listing_count if context.market else None
    source: SourceRarity = source_rarity(
        drop_chance_pct=context.drop_chance_pct,
        is_boss_drop=context.is_boss_drop,
        craft_only=context.craft_only,
        listing_count=listing_count,
    )
    if source.confidence != "unknown":
        parts.append((0.25, source.score))
        detail["source"] = source.detail
        detail["source_rarity_score"] = round(source.score, 4)

    if not parts:
        return AxisScore(Axis.RARITY, "稀有度", None, None, "unknown", detail)

    weight_sum = sum(w for w, _ in parts)
    score = _clamp01(sum(w * s for w, s in parts) / weight_sum)
    confidence = "high" if len(parts) == 2 else "medium"
    return AxisScore(Axis.RARITY, "稀有度", score, thresholds.tier(score), confidence, detail)


def rate_for_all_classes(
    substats: list[SubstatInput],
    *,
    context: ItemContext | None = None,
    mode: ScoreMode | str | None = None,
    table: ClassTable | None = None,
    thresholds: Thresholds | None = None,
) -> list[ItemRating]:
    """Rate the same item once per class, best first — 'who should wear this?'

    Only the 屬性價值 axis moves between classes; roll, rarity and demand are
    physical facts about the item and stay put.
    """
    table = table or get_class_table()
    ratings = [
        rate_item(
            substats,
            context=context,
            class_name=name,
            mode=mode,
            table=table,
            thresholds=thresholds,
        )
        for name in table.class_names
    ]
    ratings.sort(key=lambda r: (r.value.score or 0.0, r.overall_score), reverse=True)
    return ratings


def _coerce_mode(mode: ScoreMode | str | None) -> ScoreMode:
    if isinstance(mode, ScoreMode):
        return mode
    raw = (mode or get_settings().default_mode or "display").strip().lower()
    try:
        return ScoreMode(raw)
    except ValueError as exc:
        allowed = ", ".join(m.value for m in ScoreMode)
        raise ValueError(f"unknown score mode {raw!r}; expected one of: {allowed}") from exc


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else min(x, 1.0)
