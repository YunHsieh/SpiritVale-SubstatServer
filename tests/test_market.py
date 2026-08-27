"""Market client: endpoint shapes, retries, and the empty-upstream reality."""

from __future__ import annotations

import httpx
import pytest
import respx

from spiritvale.market.client import ITEM_KINDS, SpiritValeClient, UpstreamError

BASE = "https://spiritvalemarket.com"
INFO = "https://spiritvale.info"


@respx.mock
async def test_catalog_returns_every_kind():
    respx.get(f"{BASE}/api/catalog").mock(
        return_value=httpx.Response(200, json={"equipment": [{"name": "Sword"}], "cards": []})
    )
    async with SpiritValeClient() as client:
        catalog = await client.catalog()
    assert set(catalog) == set(ITEM_KINDS)
    assert catalog["equipment"][0]["name"] == "Sword"
    assert catalog["gems"] == []


@respx.mock
async def test_vending_unwraps_the_inertia_envelope():
    """The real payload sits at props.vending.shops[]."""
    respx.get(f"{BASE}/api/vending").mock(
        return_value=httpx.Response(
            200,
            json={
                "component": "game/VendingPage",
                "props": {
                    "vending": {
                        "shops": [
                            {
                                "name": "Bob's stall",
                                "characterName": "Bob",
                                "map": "Nevaris",
                                "server": "Asia",
                                "itemInfo": {"price": 250000, "count": 2, "refine": 7},
                            }
                        ]
                    }
                },
            },
        )
    )
    async with SpiritValeClient() as client:
        listings = await client.vending(kind="equipment", item_name="Knife")
    assert len(listings) == 1
    assert listings[0].price == 250000
    assert listings[0].refine == 7
    assert listings[0].item_name == "Knife"


@respx.mock
async def test_vending_tolerates_the_empty_list_shape():
    """Upstream sends `vending: []` when empty and `{shops: [...]}` when not."""
    respx.get(f"{BASE}/api/vending").mock(
        return_value=httpx.Response(200, json={"props": {"vending": []}})
    )
    async with SpiritValeClient() as client:
        assert await client.vending() == []


@respx.mock
async def test_zero_price_listings_are_dropped():
    respx.get(f"{BASE}/api/vending").mock(
        return_value=httpx.Response(
            200,
            json={"props": {"vending": {"shops": [{"name": "x", "itemInfo": {"price": 0}}]}}},
        )
    )
    async with SpiritValeClient() as client:
        assert await client.vending() == []


@respx.mock
async def test_vending_falls_back_to_the_origin_when_the_proxy_fails():
    respx.get(f"{BASE}/api/vending").mock(return_value=httpx.Response(503))
    respx.get(f"{INFO}/game/vending").mock(
        return_value=httpx.Response(
            200,
            json={"props": {"vending": {"shops": [{"name": "s", "itemInfo": {"price": 10}}]}}},
        )
    )
    async with SpiritValeClient(retries=1) as client:
        listings = await client.vending(kind="equipment")
    assert len(listings) == 1


@respx.mock
async def test_price_history_accepts_both_field_spellings():
    respx.get(f"{BASE}/api/price-history").mock(
        return_value=httpx.Response(
            200,
            json={
                "rows": [{"lowestPrice": 100, "sampledAt": "2026-08-27T00:00:00Z", "listingCount": 3}],
                "dailyRows": [{"lowest_price": 90, "sampled_at": "2026-08-26 00:00:00", "listing_count": 1}],
            },
        )
    )
    async with SpiritValeClient() as client:
        points = await client.price_history("Knife", "equipment")
    assert {p.period for p in points} == {"hourly", "daily"}
    assert all(p.sampled_at is not None and p.sampled_at.tzinfo is not None for p in points)


@respx.mock
async def test_retries_then_raises_upstream_error():
    route = respx.get(f"{BASE}/api/catalog").mock(return_value=httpx.Response(500))
    async with SpiritValeClient(retries=2) as client:
        with pytest.raises(UpstreamError):
            await client.catalog()
    assert route.call_count == 2


@respx.mock
async def test_non_json_is_reported_as_an_upstream_error():
    respx.get(f"{BASE}/api/catalog").mock(return_value=httpx.Response(200, text="<html>nope"))
    async with SpiritValeClient(retries=1) as client:
        with pytest.raises(UpstreamError, match="non-JSON"):
            await client.catalog()


@respx.mock
async def test_vending_results_are_cached_briefly():
    route = respx.get(f"{BASE}/api/vending").mock(
        return_value=httpx.Response(200, json={"props": {"vending": []}})
    )
    async with SpiritValeClient() as client:
        await client.vending(kind="equipment")
        await client.vending(kind="equipment")
        await client.vending(kind="equipment", use_cache=False)
    assert route.call_count == 2
