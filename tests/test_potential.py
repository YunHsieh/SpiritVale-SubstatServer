"""The official value formula, checked against ranges observed in the game."""

from __future__ import annotations

import pytest

from spiritvale.potential import (
    ARMOR_BUDGET,
    WEAPON_BUDGET,
    display_range,
    distinct_display_steps,
    min_value_for,
    plan_reroll,
    quality_from_value,
    socket_removal_cost,
    value_from_quality,
)


@pytest.mark.parametrize(
    ("cap", "expected"),
    [
        (3, (2.0, 3.0)),  # Str +2~3, seen in the game tooltip
        (2, (1.0, 2.0)),  # artifact 1~2%
        (-10, (-7.0, -10.0)),  # Mp Cost -7~-10, the inverted range
        (12, (8.0, 12.0)),
    ],
)
def test_display_range_reproduces_observed_tooltips(cap, expected):
    """min = max x 2/3 — including for debuff lines with a negative cap."""
    assert display_range(cap) == expected


def test_min_is_two_thirds_of_max():
    assert min_value_for(30) == pytest.approx(20.0)
    assert min_value_for(-30) == pytest.approx(-20.0)


def test_value_from_quality_spans_the_floor_to_the_cap():
    assert value_from_quality(30, 0) == pytest.approx(20.0)
    assert value_from_quality(30, 100) == pytest.approx(30.0)
    assert value_from_quality(30, 50) == pytest.approx(25.0)


def test_quality_band_is_wide_on_narrow_ranges():
    """A 2-step line tells you almost nothing; a 5-step line tells you a lot."""
    narrow = quality_from_value(3, 3)
    wide = quality_from_value(12, 12)
    assert narrow.width > wide.width
    assert narrow.low == pytest.approx(50.0)
    assert wide.low == pytest.approx(87.5)
    assert narrow.high == wide.high == 100.0


def test_quality_band_is_exact_when_display_is_not_rounded():
    band = quality_from_value(25, 30, rounds_to_integer=False)
    assert band.exact
    assert band.low == band.high == pytest.approx(50.0)


def test_distinct_display_steps():
    assert distinct_display_steps(3) == 2
    assert distinct_display_steps(12) == 5


def test_weapon_budget_is_double_the_armour_budget():
    assert WEAPON_BUDGET.average > ARMOR_BUDGET.average * 1.5


def test_reroll_plan_respects_the_potential_budget():
    """Armour cannot afford what a weapon can — the whole point of the budget."""
    weapon = plan_reroll(equipment_type="Sword", current_substats=3, low_value_lines=2)
    armour = plan_reroll(
        equipment_type="Chest", current_substats=2, wrong_type_lines=2, low_value_lines=2
    )
    assert weapon.feasible
    assert not armour.feasible
    assert armour.remaining_potential < 0


def test_artifacts_cannot_be_rerolled():
    plan = plan_reroll(equipment_type=None, kind="artifacts", current_substats=3)
    assert not plan.feasible
    assert plan.gold == 0


def test_spellbook_has_no_potential():
    plan = plan_reroll(equipment_type="Book", current_substats=0, low_value_lines=1)
    assert not plan.feasible


def test_socket_removal_cost():
    assert socket_removal_cost(0) == 20_000
    assert socket_removal_cost(6) == 50_000
