"""潛力 / 精華 — the rerolling economy, and the official substat value formula.

Everything here is a *stated game constant*, sourced from the Traditional-Chinese
reference site's mechanics page (https://spiritvale-zhtw.pages.dev/#t=mech), not
a guess.  The headline is:

    實際值 = 屬性上限 × (0.667 + 0.333 × 品質% ÷ 100)

which means a substat's minimum is **not independent** — it is two thirds of its
maximum.  Three separate observations line up with it exactly:

    ============  ===========================  =======
    seen range    max x 2/3                    matches
    ============  ===========================  =======
    Str +2~3      3 x 2/3 = 2                  yes
    artifact 1~2% 2 x 2/3 = 1.33 -> 1          yes
    Mp Cost -7~-10  -10 x 2/3 = -6.67 -> -7    yes
    ============  ===========================  =======

The last one is the interesting case: the "inverted" range that broke the
original C# mod is just the same formula evaluated at a negative maximum.  No
special-casing needed — only signed arithmetic.

The practical consequence is that **display value and quality are not the same
thing**.  A narrow range rounds a wide band of qualities onto one printed number
(``Str`` at max 3 prints ``+3`` for every quality from ~50% up), which is exactly
why 滿素質 and Roll disagree.  :func:`quality_from_value` recovers the *band* a
displayed value implies rather than pretending to know the exact roll.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

#: 實際值 = 上限 × (QUALITY_FLOOR + QUALITY_SPAN × 品質/100).  Even the worst roll
#: keeps two thirds of the cap.
QUALITY_FLOOR = 2.0 / 3.0
QUALITY_SPAN = 1.0 / 3.0


class Essence(StrEnum):
    """The five rerolling essences (精華)."""

    FLOW = "flow"  # 流動 — reroll the VALUE of one chosen substat
    GROWTH = "growth"  # 成長 — add one new random substat
    DESTRUCTION = "destruction"  # 毀滅 — reroll the TYPE of one chosen substat
    REBIRTH = "rebirth"  # 重生 — lock one substat, reroll all the others
    CHAOS = "chaos"  # 混沌 — burn all remaining potential for one chaos transform


@dataclass(frozen=True, slots=True)
class EssenceCost:
    essence: Essence
    label_zh: str
    #: minimum potential points consumed; the real draw averages ~0.5 higher
    potential_min: int
    gold: int
    effect: str

    @property
    def potential_avg(self) -> float:
        return self.potential_min + 0.5


ESSENCE_COSTS: dict[Essence, EssenceCost] = {
    Essence.FLOW: EssenceCost(Essence.FLOW, "流動精華", 2, 25_000, "重新隨機選定副屬性的數值"),
    Essence.GROWTH: EssenceCost(Essence.GROWTH, "成長精華", 3, 35_000, "新增一條隨機副屬性"),
    Essence.DESTRUCTION: EssenceCost(
        Essence.DESTRUCTION, "毀滅精華", 4, 45_000, "重新隨機選定副屬性的類型"
    ),
    Essence.REBIRTH: EssenceCost(
        Essence.REBIRTH, "重生精華", 5, 55_000, "鎖定選定的一條，重新隨機其他所有條"
    ),
    #: chaos consumes *all* remaining potential, so ``potential_min`` is a floor only
    Essence.CHAOS: EssenceCost(Essence.CHAOS, "混沌精華", 0, 100_000, "消耗所有剩餘潛力，觸發混沌轉化"),
}


@dataclass(frozen=True, slots=True)
class PotentialBudget:
    """Rerolling budget rolled once, when the item drops, and never refunded."""

    minimum: int
    maximum: int
    substat_cap: int
    substat_cap_with_growth: int

    @property
    def average(self) -> float:
        return (self.minimum + self.maximum) / 2.0


#: Weapons get roughly double an armour piece's budget, which is why weapons are
#: the only things worth pouring essences into.
WEAPON_BUDGET = PotentialBudget(minimum=17, maximum=20, substat_cap=5, substat_cap_with_growth=6)
ARMOR_BUDGET = PotentialBudget(minimum=9, maximum=12, substat_cap=4, substat_cap_with_growth=5)
#: Artifacts always carry exactly three substats and cannot be rerolled.
ARTIFACT_SUBSTAT_COUNT = 3

#: Equipment types that count as weapons for budgeting purposes.
WEAPON_TYPES: frozenset[str] = frozenset(
    {
        "Sword", "Axe", "Scythe", "Twinblade", "Katar", "Dagger", "Spear", "Mace",
        "Bow", "Ranged", "Pistol", "Rifle", "Shotgun", "Launcher", "Gatling",
        "Staff", "Book", "Harp",
    }
)
#: 魔導書 — gets a potential number but has no rerollable substats at all.
NO_POTENTIAL_TYPES: frozenset[str] = frozenset({"Book"})


def budget_for(equipment_type: str | None, *, kind: str = "equipment") -> PotentialBudget | None:
    """Which potential budget applies, or ``None`` when the item has no substats."""
    if kind == "artifacts":
        return None
    if equipment_type and equipment_type in NO_POTENTIAL_TYPES:
        return None
    if equipment_type and equipment_type in WEAPON_TYPES:
        return WEAPON_BUDGET
    return ARMOR_BUDGET


# ---------------------------------------------------------------------------
# the value <-> quality formula
# ---------------------------------------------------------------------------


def value_from_quality(max_value: float, quality_pct: float) -> float:
    """Exact displayed value for a given quality (before the game rounds it)."""
    q = max(0.0, min(100.0, quality_pct))
    return float(max_value) * (QUALITY_FLOOR + QUALITY_SPAN * q / 100.0)


def min_value_for(max_value: float) -> float:
    """The floor of a substat's range — always two thirds of the cap."""
    return float(max_value) * QUALITY_FLOOR


@dataclass(frozen=True, slots=True)
class QualityBand:
    """The range of qualities consistent with one *displayed* value.

    Narrow ranges are lossy: ``Str`` capped at 3 prints ``+3`` for every quality
    from 50% upward, so the honest answer is a band, not a point.  ``midpoint`` is
    what to use when a single number is needed; ``width`` says how much to trust it.
    """

    low: float
    high: float
    exact: bool

    @property
    def midpoint(self) -> float:
        return (self.low + self.high) / 2.0

    @property
    def width(self) -> float:
        return self.high - self.low


def quality_from_value(
    value: float,
    max_value: float,
    *,
    rounds_to_integer: bool = True,
) -> QualityBand:
    """Recover the quality band implied by a displayed value.

    Inverts ``value = max x (2/3 + 1/3 x q/100)``.  When the game rounds the
    display to an integer (the usual case), every quality that rounds to the same
    printed number is equally consistent, so a band is returned.
    """
    cap = float(max_value)
    if abs(cap) < 1e-9:
        return QualityBand(0.0, 100.0, exact=False)

    def q_of(v: float) -> float:
        return (v / cap - QUALITY_FLOOR) / QUALITY_SPAN * 100.0

    if not rounds_to_integer:
        point = _clamp_pct(q_of(float(value)))
        return QualityBand(point, point, exact=True)

    # the displayed integer covers the half-open interval [v-0.5, v+0.5)
    edges = sorted((q_of(float(value) - 0.5), q_of(float(value) + 0.5)))
    low, high = _clamp_pct(edges[0]), _clamp_pct(edges[1])
    return QualityBand(low, high, exact=math.isclose(low, high, abs_tol=1e-9))


def display_range(max_value: float, *, rounds_to_integer: bool = True) -> tuple[float, float]:
    """The ``min~max`` pair the game's ALT tooltip will show for a cap."""
    low = min_value_for(max_value)
    if rounds_to_integer:
        return (float(round(low)), float(round(max_value)))
    return (low, float(max_value))


def distinct_display_steps(max_value: float) -> int:
    """How many different numbers a substat can actually print.

    This is what makes 滿素質 cheap on narrow lines: an artifact stat capped at 3
    has only two possible displays, so "maxed" is a coin flip.
    """
    low, high = display_range(max_value)
    return int(abs(round(high) - round(low))) + 1


# ---------------------------------------------------------------------------
# rerolling economics
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class RerollPlan:
    """What it would cost to fix an item, and whether it is even possible."""

    potential_spent: float
    gold: int
    steps: list[tuple[Essence, int]]
    feasible: bool
    remaining_potential: float
    notes: list[str]

    @property
    def summary(self) -> str:
        parts = [f"{ESSENCE_COSTS[e].label_zh} x{n}" for e, n in self.steps]
        head = "、".join(parts) if parts else "不需重鑄"
        return f"{head}｜潛力 {self.potential_spent:.1f}｜{self.gold:,} 金"


def plan_reroll(
    *,
    equipment_type: str | None,
    kind: str = "equipment",
    current_substats: int,
    wrong_type_lines: int = 0,
    low_value_lines: int = 0,
    target_substats: int | None = None,
    potential_remaining: float | None = None,
) -> RerollPlan:
    """Cost out fixing an item: wrong types, bad values, and missing lines.

    Uses ``potential_avg`` (the stated minimum plus the ~0.5 the draw actually
    averages) rather than the table minimum, so the estimate does not read
    optimistically.
    """
    notes: list[str] = []
    budget = budget_for(equipment_type, kind=kind)

    if budget is None:
        reason = (
            "神器不能重鑄，詞條固定三條"
            if kind == "artifacts"
            else f"{equipment_type} 沒有潛力池，洗不出副屬性"
        )
        return RerollPlan(0.0, 0, [], feasible=False, remaining_potential=0.0, notes=[reason])

    available = budget.average if potential_remaining is None else potential_remaining
    if potential_remaining is None:
        notes.append(f"未提供剩餘潛力，改用平均值 {budget.average:.1f}（{budget.minimum}~{budget.maximum}）")

    target = target_substats if target_substats is not None else budget.substat_cap
    target = min(target, budget.substat_cap_with_growth)
    missing = max(0, target - current_substats)

    steps: list[tuple[Essence, int]] = []
    if wrong_type_lines:
        steps.append((Essence.DESTRUCTION, wrong_type_lines))
    if low_value_lines:
        steps.append((Essence.FLOW, low_value_lines))
    if missing:
        steps.append((Essence.GROWTH, missing))

    potential_spent = sum(ESSENCE_COSTS[e].potential_avg * n for e, n in steps)
    gold = sum(ESSENCE_COSTS[e].gold * n for e, n in steps)
    remaining = available - potential_spent
    feasible = remaining >= 0

    if not feasible:
        notes.append(
            f"潛力不夠：需要 {potential_spent:.1f}，只有 {available:.1f}"
            f"（差 {abs(remaining):.1f} 點）"
        )
    if missing and target > budget.substat_cap:
        notes.append(f"超過 {budget.substat_cap} 條的部分要靠成長精華")

    return RerollPlan(
        potential_spent=potential_spent,
        gold=gold,
        steps=steps,
        feasible=feasible,
        remaining_potential=remaining,
        notes=notes,
    )


def socket_removal_cost(refine: int) -> int:
    """Cost to pull a card or gem back out: ``(精煉等級 + 4) x 5000``."""
    return (max(0, int(refine)) + 4) * 5000


def _clamp_pct(x: float) -> float:
    return 0.0 if x < 0.0 else min(x, 100.0)
