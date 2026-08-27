"""Class weight table loading and inheritance."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from spiritvale.classes import ClassTableError, load_class_table

TABLE = Path(__file__).resolve().parents[1] / "data" / "class_weights.yaml"


def test_all_fifteen_classes_load():
    table = load_class_table(TABLE)
    assert len(table.class_names) == 15
    assert "Wizard" in table.class_names


def test_advanced_class_inherits_from_its_base():
    table = load_class_table(TABLE)
    wizard = table.require("Wizard")
    mage = table.require("Mage")
    # Wizard overrides Int upward but keeps Mage's zeroed physical stats
    assert wizard.weights["int"] > mage.weights["int"]
    assert wizard.weights["atk"] == mage.weights["atk"] == 0.0
    assert wizard.base_class == "Mage"


def test_shared_block_reaches_every_class():
    table = load_class_table(TABLE)
    for profile in table.profiles.values():
        assert "move_spd" in profile.weights


def test_class_names_are_case_insensitive():
    table = load_class_table(TABLE)
    assert table.get("wizard") is not None
    assert table.get("WIZARD") is not None


def test_unknown_class_raises_with_a_helpful_message():
    table = load_class_table(TABLE)
    with pytest.raises(KeyError, match="known classes"):
        table.require("Necromage")


def test_no_class_means_every_stat_weighs_the_same():
    table = load_class_table(TABLE)
    assert table.weight_for(None, "int") == table.weight_for(None, "str") == 1.0


def test_circular_inheritance_is_rejected(tmp_path: Path):
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        textwrap.dedent(
            """
            version: 1
            classes:
              A:
                inherits: B
                weights: {str: 1.0}
              B:
                inherits: A
                weights: {str: 1.0}
            """
        ),
        encoding="utf-8",
    )
    with pytest.raises(ClassTableError, match="circular"):
        load_class_table(bad)


def test_weights_are_clamped_to_the_allowed_range(tmp_path: Path):
    table_file = tmp_path / "clamp.yaml"
    table_file.write_text(
        textwrap.dedent(
            """
            version: 1
            classes:
              A:
                weights: {str: 99.0, agi: -5.0}
            """
        ),
        encoding="utf-8",
    )
    profile = load_class_table(table_file).require("A")
    assert profile.weights["str"] == 2.0
    assert profile.weights["agi"] == 0.0


def test_magic_classes_get_no_credit_for_leech():
    """遊戲明文：法術傷害一律不吸血、不吸魔、不觸發虹吸。

    Pure casters must therefore weigh those lines at zero, while melee classes —
    whose 生命虹吸 scales as (等級 + 體力) / 50 — must weigh them highly.
    """
    table = load_class_table(TABLE)
    for caster in ("Mage", "Wizard", "Summoner", "Necromancer"):
        weights = table.require(caster).weights
        assert weights["siphon_hp"] == 0.0
        assert weights["siphon_mp"] == 0.0
        assert weights["leech"] == 0.0
        assert weights["health_on_hit"] == 0.0

    for melee in ("Berserker", "Knight", "Shinobi"):
        assert table.require(melee).weights["leech"] > 0.8


def test_percentage_multiplier_lines_outrank_their_flat_twins():
    """攻擊% multiplies the whole panel; 攻擊 adds a few points to it."""
    table = load_class_table(TABLE)
    berserker = table.require("Berserker").weights
    wizard = table.require("Wizard").weights
    assert berserker["atk_mult"] > berserker["atk"]
    assert wizard["matk_mult"] > wizard["matk"]
    assert wizard["atk_mult"] == 0.0
