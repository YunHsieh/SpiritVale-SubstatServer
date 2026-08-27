"""潛力池 resolution — including the catalog/pool naming mismatch."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from spiritvale.db import Item, session_scope
from spiritvale.pools import load_pool_table, main_stat_probability

TABLE = load_pool_table()


def test_every_pool_loads_with_groups():
    assert len(TABLE.pools) == 9
    for pool in TABLE.pools.values():
        assert pool.size > 0
        assert pool.group_count > 0


@pytest.mark.parametrize(
    ("equipment_type", "expected"),
    [
        # names the catalog and the pool table spell differently — the bug this
        # test exists for: every one of these silently resolved to None before
        ("Staff", "魔法"),
        ("Gatling", "遠程"),
        ("Ranged", "遠程"),
        # armour, where the catalog puts the SLOT in equipmentType
        ("Chest", "胸甲"),
        ("Headgear", "頭飾"),
        ("Face", "頭飾"),
        ("Utility", "頭飾"),
        ("Shield", "胸甲"),
        ("Shoes", "鞋子"),
        ("Accessory", "飾品"),
        ("Legwear", "腿部裝備"),
        # names that already matched
        ("Sword", "近戰"),
        ("Mace", "魔法"),
        ("Book", "魔法"),
    ],
)
def test_catalog_equipment_types_all_resolve(equipment_type, expected):
    pool = TABLE.pool_for(equipment_type=equipment_type)
    assert pool is not None, f"{equipment_type} resolved to no pool"
    assert pool.name_zh == expected


#: Every ``equipmentType`` the live catalog uses, captured 2026-08-27 from all
#: 952 items.  Hard-coded rather than read from the database so the guard runs
#: even in a fresh checkout with nothing synced.
CATALOG_EQUIPMENT_TYPES = [
    "Accessory", "Axe", "Book", "Chest", "Dagger", "Face", "Gatling", "Headgear",
    "Katar", "Launcher", "Legwear", "Mace", "Pistol", "Ranged", "Rifle", "Scythe",
    "Shield", "Shoes", "Shotgun", "Spear", "Staff", "Sword", "Twinblade", "Utility",
]


def test_no_catalog_equipment_type_is_left_unresolved():
    """Every type the catalog can hand us must find a pool."""
    unresolved = [t for t in CATALOG_EQUIPMENT_TYPES if TABLE.pool_for(equipment_type=t) is None]
    assert unresolved == [], f"unresolved equipment types: {unresolved}"


def test_the_hard_coded_type_list_still_matches_the_live_catalog():
    """Fails loudly when a game update introduces a type nobody has mapped."""
    with session_scope() as session:
        live = sorted(
            {row for (row,) in session.execute(select(Item.equipment_type).distinct()) if row}
        )
    if not live:
        pytest.skip("catalog not synced; the guard above still covers the known types")
    assert set(live) <= set(CATALOG_EQUIPMENT_TYPES), (
        f"new equipment types in the catalog: {sorted(set(live) - set(CATALOG_EQUIPMENT_TYPES))}"
    )


def test_item_exceptions_beat_the_weapon_type():
    """Kunai are daggers that draw from the ranged pool."""
    melee = TABLE.pool_for(equipment_type="Dagger", item_name="Abyss Shard")
    ranged = TABLE.pool_for(equipment_type="Dagger", item_name="Kunai")
    assert melee.name_zh == "近戰"
    assert ranged.name_zh == "遠程"


def test_mutually_exclusive_lines():
    """Range exists only in the ranged pool, Chain only in melee."""
    melee, ranged = TABLE.get_pool("近戰"), TABLE.get_pool("遠程")
    assert melee.line_probability("range") is None
    assert ranged.line_probability("range") is not None
    assert ranged.line_probability("chain") is None
    assert melee.line_probability("chain") is not None


def test_line_probability_reflects_group_size():
    """Crit sits in a 5-member group, Atk% in a 2-member one — 2.5x apart."""
    melee = TABLE.get_pool("近戰")
    assert melee.line_probability("crit") == pytest.approx(0.05)
    assert melee.line_probability("atk_mult") == pytest.approx(0.125)


def test_shoes_pool_is_guaranteed_per_group():
    """One substat per group means every line is certain — nothing can be rare."""
    shoes = TABLE.get_pool("鞋子")
    assert shoes.rarest_line_probability() == pytest.approx(0.25)


def test_main_stat_probability_is_one_in_six():
    assert main_stat_probability("int") == pytest.approx(1 / 6)
    assert main_stat_probability("crit") is None
