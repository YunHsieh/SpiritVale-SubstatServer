"""The four axes, and the ways they are meant to disagree."""

from __future__ import annotations

import math

import pytest

from spiritvale.scoring import (
    ItemContext,
    ScoreMode,
    SubstatInput,
    compute_is_maxed,
    compute_quality,
    rate_for_all_classes,
    rate_item,
    score_substat,
)

MAGE_LINES = [
    SubstatInput("Int", value=12, max_value=12),
    SubstatInput("Matk", value=10, max_value=10),
    SubstatInput("Cast Spd", value=5, max_value=5),
]
WARRIOR_LINES = [
    SubstatInput("Str", value=12, max_value=12),
    SubstatInput("Atk", value=20, max_value=20),
    SubstatInput("Hp", value=60, max_value=60),
]


def test_debuff_line_maxes_at_the_negative_end():
    """Mp Cost -10 out of a -10 cap is the BEST roll, not the worst.

    The displayed -10 is rounded, so the honest answer is the band 85~100% rather
    than a flat 100 — but it must sit at the top of the range and count as maxed.
    """
    sub = SubstatInput("Mp Cost", value=-10, min_value=-7, max_value=-10)
    quality, band = compute_quality(sub)
    assert band.high == pytest.approx(100.0)
    assert quality > 90.0
    assert compute_is_maxed(sub, quality)


def test_debuff_line_at_the_shallow_end_scores_low():
    """The other end of the same inverted range must not also read as good."""
    sub = SubstatInput("Mp Cost", value=-7, min_value=-7, max_value=-10)
    quality, _ = compute_quality(sub)
    assert quality < 20.0
    assert not compute_is_maxed(sub, quality)


def test_roll_axis_is_class_independent():
    """詞條好不好 is a fact about the item, not about who holds it."""
    wizard = rate_item(MAGE_LINES, class_name="Wizard", mode=ScoreMode.BLEND)
    berserker = rate_item(MAGE_LINES, class_name="Berserker", mode=ScoreMode.BLEND)
    assert wizard.roll.score == berserker.roll.score
    assert wizard.rarity.score == berserker.rarity.score


def test_value_axis_separates_classes():
    """屬性好不好 is the only axis that moves — and it must move a lot."""
    wizard = rate_item(MAGE_LINES, class_name="Wizard")
    berserker = rate_item(MAGE_LINES, class_name="Berserker")
    assert wizard.value.score > 0.9
    assert berserker.value.score < 0.2
    assert wizard.stars > berserker.stars


def test_perfect_roll_on_the_wrong_class_does_not_earn_five_stars():
    """The bug this test guards: an all-maxed item scoring 5 stars for everyone."""
    rating = rate_item(WARRIOR_LINES, class_name="Wizard", mode=ScoreMode.DISPLAY)
    assert rating.roll.score == pytest.approx(1.0)
    assert rating.stars <= 2


def test_maxed_narrow_range_is_not_rare():
    """滿素質 on a 2-step line is a coin flip; the rarity axis must say so."""
    narrow = rate_item(
        [SubstatInput("Int", value=3, max_value=3) for _ in range(3)],
        context=ItemContext(kind="equipment"),
        class_name="Wizard",
    )
    wide = rate_item(MAGE_LINES, context=ItemContext(kind="equipment"), class_name="Wizard")
    assert narrow.maxed_count == wide.maxed_count == 3
    assert narrow.rarity.score < wide.rarity.score


def test_narrow_maxed_line_carries_a_warning():
    scored = score_substat(SubstatInput("Int", value=3, max_value=3), class_name="Wizard")
    assert scored.is_maxed
    assert scored.display_steps == 2
    assert scored.note is not None


def test_cards_have_no_roll_axis():
    """Cards and gems have fixed lines — the roll axis must abstain, not score 0."""
    rating = rate_item(
        [SubstatInput("Crit", value=10), SubstatInput("Agi", value=3)],
        context=ItemContext(kind="cards"),
        class_name="Shinobi",
    )
    assert rating.roll.score is None
    assert rating.roll.confidence == "not_applicable"
    assert "roll" not in rating.axis_weights
    assert rating.stars > 0


def test_demand_axis_abstains_without_market_data():
    rating = rate_item(MAGE_LINES, class_name="Wizard")
    assert rating.demand.score is None
    assert rating.demand.confidence == "unknown"


def test_axis_weights_renormalise_over_available_axes():
    rating = rate_item(MAGE_LINES, class_name="Wizard")
    assert sum(rating.axis_weights.values()) == pytest.approx(1.0)


def test_no_class_reproduces_class_agnostic_behaviour():
    rating = rate_item(MAGE_LINES, class_name=None, mode=ScoreMode.DISPLAY)
    assert rating.value.confidence == "low"
    assert all(s.weight == 1.0 for s in rating.substats)


def test_rate_for_all_classes_ranks_the_right_class_first():
    ranked = rate_for_all_classes(WARRIOR_LINES, context=ItemContext(kind="equipment"))
    assert ranked[0].class_name in {"Warrior", "Berserker", "Knight"}
    assert ranked[-1].value.score < ranked[0].value.score


def test_unknown_mode_is_rejected():
    with pytest.raises(ValueError, match="unknown score mode"):
        rate_item(MAGE_LINES, mode="nonsense")


def test_empty_substats_do_not_crash():
    rating = rate_item([], class_name="Wizard")
    assert rating.stars == 0
    assert rating.substat_count == 0


def test_impossible_substat_is_flagged_against_the_pool():
    """Range only exists in the ranged pool — a melee dagger cannot roll it."""
    rating = rate_item(
        [SubstatInput("Range", value=1, max_value=1)],
        context=ItemContext(name="Abyss Shard", kind="equipment", equipment_type="Dagger"),
        class_name="Shinobi",
    )
    assert rating.rarity.detail.get("not_in_pool") == ["range"]
    assert any("不在" in note for note in rating.notes)


def test_pool_is_resolved_per_item_not_per_weapon_type():
    """Kunai are daggers, but they draw from the ranged pool."""
    melee = ItemContext(name="Abyss Shard", kind="equipment", equipment_type="Dagger").pool()
    ranged = ItemContext(name="Kunai", kind="equipment", equipment_type="Dagger").pool()
    assert melee is not None and ranged is not None
    assert melee.name_zh != ranged.name_zh


def test_single_value_substats_do_not_divide_by_zero():
    """Chain +1 has a cap of 1, so its derived floor collapses onto the cap."""
    rating = rate_item(
        [SubstatInput("Chain", value=1, max_value=1)],
        context=ItemContext(kind="equipment", equipment_type="Sword"),
        class_name="Warrior",
    )
    assert rating.substats[0].odds == pytest.approx(1.0)


def test_type_and_value_odds_are_reported_separately():
    """Getting the right substat type is a different problem from rolling it high."""
    rating = rate_item(
        [SubstatInput("Crit", value=10, max_value=10), SubstatInput("Atk %", value=5, max_value=5)],
        context=ItemContext(kind="equipment", equipment_type="Sword"),
        class_name="Rogue",
    )
    detail = rating.rarity.detail
    assert "type_odds" in detail and "value_odds" in detail


def _sword(subs, refine=0):
    return rate_item(
        [SubstatInput(s, value=v, max_value=m) for s, v, m in subs],
        context=ItemContext(name="T", kind="equipment", equipment_type="Sword", refine=refine),
        class_name="Rogue",
        mode=ScoreMode.BLEND,
    )


def test_rarity_is_not_inflated_by_substat_count():
    """Same per-line luck must score alike whether it is 3 lines or 5."""
    three = _sword([("Agi", 3, 3), ("Crit", 10, 10), ("Atk", 5, 5)], refine=7)
    five = _sword(
        [("Agi", 3, 3), ("Crit", 10, 10), ("Atk", 5, 5), ("Atk %", 5, 5), ("Crit Damage", 10, 10)],
        refine=7,
    )
    assert abs(three.rarity.score - five.rarity.score) < 0.10


def test_rarity_rises_with_roll_and_refine():
    junk = _sword([("Agi", 2, 3), ("Crit", 8, 10), ("Atk", 4, 5)])
    good = _sword([("Agi", 3, 3), ("Crit", 10, 10), ("Atk", 5, 5)], refine=7)
    godly = _sword([("Agi", 3, 3), ("Crit", 10, 10), ("Atk", 5, 5)], refine=10)
    assert junk.rarity.score < good.rarity.score < godly.rarity.score


def test_shoes_cannot_roll_a_rare_combination():
    """The shoe pool has one substat per group, so every line is guaranteed."""
    shoes = rate_item(
        [SubstatInput("Vit", value=3, max_value=3), SubstatInput("Hp", value=5, max_value=5)],
        context=ItemContext(name="T", kind="equipment", slot="鞋子"),
        class_name="Knight",
        mode=ScoreMode.BLEND,
    )
    assert shoes.roll.score > 0.8
    assert shoes.rarity.score < 0.55


def test_artifact_looks_perfect_but_is_not_rare():
    """The exact disagreement the original mod described, now quantified."""
    artifact = rate_item(
        [
            SubstatInput("Int", value=3, max_value=3),
            SubstatInput("Matk", value=2, max_value=2),
            SubstatInput("Cast Spd", value=2, max_value=2),
        ],
        context=ItemContext(name="T", kind="artifacts"),
        class_name="Wizard",
        mode=ScoreMode.BLEND,
    )
    assert artifact.maxed_count == 3
    assert artifact.roll.score > 0.8
    assert artifact.rarity.score < 0.5


def test_refine_probability_matches_the_stated_formula():
    """成功率 = (10 − 等級) × 10%, so an unaided +10 is 10!/10^10."""
    from spiritvale.rarity import refine_odds

    assert refine_odds(10).probability == pytest.approx(math.factorial(10) / 10**10)
    assert refine_odds(0).probability == 1.0
    assert refine_odds(7, safe_from=6).probability > refine_odds(7).probability


def test_unknown_class_raises_rather_than_scoring_as_classless():
    with pytest.raises(KeyError, match="known classes"):
        rate_item(MAGE_LINES, class_name="Wizzard")
