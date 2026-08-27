"""Catalog mirroring and price snapshot collection."""

from __future__ import annotations

import httpx
import respx
from sqlalchemy import select

from spiritvale.db import Item, PriceSnapshot, session_scope
from spiritvale.market.sync import market_snapshot_for, poll_prices, sync_catalog

BASE = "https://spiritvalemarket.com"

CATALOG = {
    "equipment": [
        {
            "name": "Test Blade",
            "slug": "test-blade",
            "equipmentType": "Sword",
            "isBoss": 0,
            "slots": 2,
            "description": "A blade for tests.",
            "statsPrimary": ['Atk: <span>+20</span> <span>+2 per refine</span>'],
            "statsSecondary": ["Crit: <span>+10%</span>"],
            "drops": [{"chance": 3, "monster": {"name": "Slime", "isBoss": 0}}],
        }
    ],
    "cards": [],
}


@respx.mock
async def test_sync_catalog_parses_and_persists_stats():
    respx.get(f"{BASE}/api/catalog").mock(return_value=httpx.Response(200, json=CATALOG))
    result = await sync_catalog()
    assert result.ok
    assert result.records == 1

    with session_scope() as session:
        item = session.scalar(select(Item).where(Item.name == "Test Blade"))
        assert item is not None
        assert item.equipment_type == "Sword"
        assert item.best_drop_chance == 3.0
        keys = {p["stat"] for p in item.parsed_stats}
        assert {"atk", "crit"} <= keys


@respx.mock
async def test_sync_catalog_is_idempotent():
    respx.get(f"{BASE}/api/catalog").mock(return_value=httpx.Response(200, json=CATALOG))
    await sync_catalog()
    await sync_catalog()
    with session_scope() as session:
        count = len(session.scalars(select(Item).where(Item.name == "Test Blade")).all())
    assert count == 1


@respx.mock
async def test_sync_catalog_records_upstream_failure_without_raising():
    respx.get(f"{BASE}/api/catalog").mock(return_value=httpx.Response(500))
    result = await sync_catalog()
    assert not result.ok
    assert result.records == 0


@respx.mock
async def test_poll_prices_stores_listings():
    respx.get(f"{BASE}/api/vending").mock(
        return_value=httpx.Response(
            200,
            json={
                "props": {
                    "vending": {
                        "shops": [
                            {
                                "name": "stall",
                                "characterName": "Seller",
                                "map": "Nevaris",
                                "server": "Asia",
                                "itemName": "Test Blade",
                                "itemInfo": {"price": 500000, "count": 1, "refine": 4},
                            }
                        ]
                    }
                }
            },
        )
    )
    result = await poll_prices(kinds=("equipment",))
    assert result.ok
    assert result.records == 1

    with session_scope() as session:
        row = session.scalar(
            select(PriceSnapshot).where(PriceSnapshot.item_name == "Test Blade")
        )
        assert row is not None and row.price == 500000

        snapshot = market_snapshot_for(session, "Test Blade", "equipment")
        assert snapshot.price == 500000
        assert snapshot.listing_count == 1


@respx.mock
async def test_poll_prices_survives_an_empty_upstream():
    """The normal case today: everything responds, nothing has data."""
    respx.get(f"{BASE}/api/vending").mock(
        return_value=httpx.Response(200, json={"props": {"vending": []}})
    )
    result = await poll_prices(kinds=("equipment", "cards"))
    assert result.ok
    assert result.records == 0


def test_market_snapshot_is_empty_for_an_unknown_item():
    with session_scope() as session:
        snapshot = market_snapshot_for(session, "Nothing Here", "equipment")
    assert snapshot.price is None
    assert snapshot.listing_count is None


def test_seed_npc_prices_is_idempotent(tmp_path):
    """NPC prices are a fixed floor — seeding twice must not double them."""
    import json

    from spiritvale.market.sync import seed_npc_prices

    source = tmp_path / "npc.json"
    source.write_text(
        json.dumps(
            [{"name_en": "Gravion Shard", "price": 1000, "vendor": "Material Merchant",
              "category": "material", "towns": ["Nevaris"]}]
        ),
        encoding="utf-8",
    )
    first = seed_npc_prices(source)
    second = seed_npc_prices(source)
    assert first.records == 1
    assert second.records == 0


def test_seed_npc_prices_reports_a_missing_file(tmp_path):
    from spiritvale.market.sync import seed_npc_prices

    result = seed_npc_prices(tmp_path / "nope.json")
    assert not result.ok


def test_manual_prices_feed_the_demand_axis():
    """Hand-entered sightings are the only route to real prices right now."""
    from spiritvale.market.sync import record_observed_prices
    from spiritvale.scoring import ItemContext, SubstatInput, rate_item

    rows = [
        {"item_name": "Hand Logged Blade", "kind": "equipment", "price": 4_200_000, "refine": 7},
        {"item_name": "Hand Logged Blade", "kind": "equipment", "price": 3_800_000, "refine": 7},
        {"item_name": "Some Other Blade", "kind": "equipment", "price": 250_000, "refine": 0},
    ]
    with session_scope() as session:
        accepted, skipped, touched = record_observed_prices(session, rows)
    assert accepted == 3
    assert skipped == 0
    assert len(touched) == 2

    with session_scope() as session:
        snapshot = market_snapshot_for(session, "Hand Logged Blade", "equipment")
    assert snapshot.price == 3_800_000
    assert snapshot.listing_count == 2

    rating = rate_item(
        [SubstatInput("Agi", value=3, max_value=3)],
        context=ItemContext(
            name="Hand Logged Blade", kind="equipment", equipment_type="Sword", market=snapshot
        ),
        class_name="Rogue",
    )
    assert rating.demand.score is not None
    assert rating.demand.confidence != "unknown"


def test_manual_prices_skip_duplicates():
    """Re-logging the same exchange page must not inflate the listing count."""
    from spiritvale.market.sync import record_observed_prices

    row = {"item_name": "Dupe Test", "kind": "equipment", "price": 999, "shop": "s"}
    with session_scope() as session:
        first, _, _ = record_observed_prices(session, [row])
    with session_scope() as session:
        second, skipped, _ = record_observed_prices(session, [row])
    assert first == 1
    assert second == 0 and skipped == 1


def test_manual_prices_reject_invalid_rows():
    from spiritvale.market.sync import record_observed_prices

    with session_scope() as session:
        accepted, skipped, _ = record_observed_prices(
            session, [{"item_name": "", "price": 100}, {"item_name": "X", "price": 0}]
        )
    assert accepted == 0 and skipped == 2
