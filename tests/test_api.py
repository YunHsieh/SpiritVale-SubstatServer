"""HTTP surface: rating, gear records, catalog."""

from __future__ import annotations

MAGE_ITEM = {
    "item_name": "Sage Rod",
    "kind": "equipment",
    "equipment_type": "Staff",
    "refine": 7,
    "use_local_data": False,
    "substats": [
        {"stat": "Int", "value": 12, "max": 12},
        {"stat": "Matk", "value": 9, "max": 10},
        {"stat": "Cast Spd", "value": 4, "max": 5},
    ],
}


def test_health(client):
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["classes"] == 15


def test_meta_endpoints(client):
    assert len(client.get("/meta/classes").json()) == 15
    assert client.get("/meta/classes/Wizard/weights").json()["weights"]["int"] > 1.0
    assert client.get("/meta/classes/Nope/weights").status_code == 404
    assert any(s["key"] == "atk_spd" for s in client.get("/meta/stats").json())
    assert "quality_formula" in client.get("/meta/mechanics").json()


def test_rate_is_class_sensitive(client):
    wizard = client.post("/rate", json={**MAGE_ITEM, "class_name": "Wizard"}).json()
    berserker = client.post("/rate", json={**MAGE_ITEM, "class_name": "Berserker"}).json()

    assert wizard["stars"] > berserker["stars"]
    # only the value axis may differ — roll and rarity are facts about the item
    assert wizard["roll"]["score"] == berserker["roll"]["score"]
    assert wizard["rarity"]["score"] == berserker["rarity"]["score"]
    assert wizard["value"]["score"] > berserker["value"]["score"]


def test_rate_rejects_a_substat_with_no_numbers(client):
    response = client.post(
        "/rate", json={**MAGE_ITEM, "substats": [{"stat": "Int"}]}
    )
    assert response.status_code == 422


def test_rate_rejects_an_unknown_mode(client):
    response = client.post("/rate", json={**MAGE_ITEM, "mode": "wat"})
    assert response.status_code == 422


def test_rate_all_classes_is_sorted_and_complete(client):
    rows = client.post("/rate/all-classes", json=MAGE_ITEM).json()
    assert len(rows) == 15
    assert rows[0]["class_name"] in {"Wizard", "Mage"}
    scores = [r["value_score"] for r in rows]
    assert scores == sorted(scores, reverse=True)


def test_reroll_plan(client):
    body = client.post(
        "/rate/reroll-plan",
        json={"equipment_type": "Sword", "current_substats": 3, "low_value_lines": 2},
    ).json()
    assert body["feasible"]
    assert body["gold"] > 0

    armour = client.post(
        "/rate/reroll-plan",
        json={
            "equipment_type": "Chest",
            "current_substats": 2,
            "wrong_type_lines": 2,
            "low_value_lines": 2,
        },
    ).json()
    assert not armour["feasible"]


def test_sale_price_endpoint(client):
    body = client.get(
        "/rate/sale-price",
        params={"unit_price": 1_000_000, "listings_sharing_stall": 60, "target_net": 1_000_000},
    ).json()
    assert body["listing_fee"] == 50_000
    assert body["sale_fee"] == 100_000
    assert body["ask_price_for_target"] > 1_000_000


def test_socket_removal_cost_endpoint(client):
    assert client.get("/rate/socket-removal-cost", params={"refine": 6}).json()["gold"] == 50_000


def test_gear_roundtrip(client):
    created = client.post(
        "/gear",
        json={**MAGE_ITEM, "class_name": "Wizard", "owner": "tester", "external_id": "gear-1"},
    )
    assert created.status_code == 201
    gear = created.json()
    assert gear["stars"] >= 1
    assert gear["rating"]["substats"][0]["stat"] == "int"

    gear_id = gear["id"]
    assert client.get(f"/gear/{gear_id}").json()["id"] == gear_id

    listed = client.get("/gear", params={"owner": "tester"}).json()
    assert any(row["id"] == gear_id for row in listed)

    # posting the same external_id must replace, not duplicate
    again = client.post(
        "/gear",
        json={**MAGE_ITEM, "class_name": "Wizard", "owner": "tester", "external_id": "gear-1"},
    )
    assert again.json()["id"] == gear_id
    assert len(client.get("/gear", params={"owner": "tester"}).json()) == 1

    rescored = client.post(f"/gear/{gear_id}/rescore", params={"class_name": "Berserker"}).json()
    assert rescored["class_name"] == "Berserker"
    assert rescored["stars"] <= gear["stars"]

    assert client.delete(f"/gear/{gear_id}").status_code == 204
    assert client.get(f"/gear/{gear_id}").status_code == 404


def test_gear_export_csv_is_not_shadowed_by_the_id_route(client):
    client.post("/gear", json={**MAGE_ITEM, "class_name": "Wizard", "external_id": "csv-1"})
    response = client.get("/gear/export.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "Sage Rod" in response.text


def test_missing_gear_is_404(client):
    assert client.get("/gear/999999").status_code == 404


def test_items_endpoints_report_missing_catalog_entries(client):
    assert client.get("/items", params={"q": "nothing-matches-this"}).json() == []
    assert client.get("/items/equipment/Nope").status_code == 404


def test_prices_endpoint_is_honest_when_empty(client):
    body = client.get("/items/equipment/Sage Rod/prices").json()
    assert body["listing_count"] == 0
    assert body["lowest_price"] is None
    assert body["demand"]["confidence"] == "unknown"
    assert "尚未收集到價格" in body["source_note"]


def test_submit_prices_endpoint(client):
    response = client.post(
        "/market/prices",
        json=[
            {"item_name": "Api Logged Rod", "kind": "equipment", "price": 1_500_000, "refine": 5},
            {"item_name": "Api Logged Rod", "kind": "equipment", "price": 1_200_000, "refine": 5},
        ],
    )
    assert response.status_code == 201
    body = response.json()
    assert body["accepted"] == 2
    assert body["items_touched"] == ["Api Logged Rod"]

    prices = client.get("/items/equipment/Api Logged Rod/prices").json()
    assert prices["lowest_price"] == 1_200_000
    assert prices["listing_count"] == 2
    assert prices["demand"]["confidence"] != "unknown"


def test_submit_prices_validates_the_payload(client):
    assert client.post("/market/prices", json=[{"item_name": "X", "price": -5}]).status_code == 422
    assert client.post("/market/prices", json=[{"price": 100}]).status_code == 422


def test_web_ui_is_served_at_root(client):
    """Players get a page, not Swagger — the bundled HTML must actually ship."""
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "SpiritVale" in response.text
    # the page drives itself off these endpoints; a rename must break this test
    for endpoint in ("/rate", "/rate/all-classes", "/meta/classes", "/market/prices"):
        assert endpoint in response.text


def test_misspelled_class_is_rejected_not_silently_ignored(client):
    """A typo used to return a 200 that looked class-specific but was not."""
    response = client.post(
        "/rate", json={**MAGE_ITEM, "class_name": "Wizzard"}
    )
    assert response.status_code == 422
    assert "known classes" in response.json()["detail"]


def test_rating_without_a_class_is_still_allowed(client):
    body = client.post("/rate", json={**MAGE_ITEM, "class_name": None}).json()
    assert body["class_name"] is None
    assert body["value"]["confidence"] == "low"
