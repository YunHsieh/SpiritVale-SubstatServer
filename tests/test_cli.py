"""The `svsub` command line — what a person actually types."""

from __future__ import annotations

import json

import httpx
import respx
from typer.testing import CliRunner

from spiritvale.cli import app

runner = CliRunner()
BASE = "https://spiritvalemarket.com"

ITEM = {
    "item_name": "Test Rod",
    "kind": "equipment",
    "equipment_type": "Staff",
    "refine": 7,
    "substats": [
        {"stat": "Int", "value": 12, "max": 12},
        {"stat": "Matk", "value": 9, "max": 10},
    ],
}


def _write(tmp_path, payload, name="item.json"):
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_version_reports_the_resolved_settings():
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert "spiritvale-substat-server" in result.stdout
    assert "database:" in result.stdout


def test_initdb():
    assert runner.invoke(app, ["initdb"]).exit_code == 0


def test_rate_prints_all_four_axes(tmp_path):
    result = runner.invoke(app, ["rate", str(_write(tmp_path, ITEM)), "--class", "Wizard"])
    assert result.exit_code == 0
    for axis in ("詞條品質", "屬性價值", "稀有度", "熱門程度"):
        assert axis in result.stdout


def test_rate_json_output_is_parseable(tmp_path):
    result = runner.invoke(
        app, ["rate", str(_write(tmp_path, ITEM)), "--class", "Wizard", "--json"]
    )
    assert result.exit_code == 0
    payload = json.loads(result.stdout)
    assert payload["class_name"] == "Wizard"
    assert payload["rarity"]["detail"]["pool"] == "魔法"


def test_rate_all_classes_lists_every_class(tmp_path):
    result = runner.invoke(app, ["rate", str(_write(tmp_path, ITEM)), "--all-classes", "--json"])
    assert result.exit_code == 0
    assert len(json.loads(result.stdout)) == 15


def test_rate_rejects_an_unknown_mode(tmp_path):
    result = runner.invoke(
        app, ["rate", str(_write(tmp_path, ITEM)), "--mode", "nonsense"]
    )
    assert result.exit_code != 0


def test_weights_shows_the_top_stats():
    result = runner.invoke(app, ["weights", "Wizard"])
    assert result.exit_code == 0
    assert "Wizard" in result.stdout
    assert "int" in result.stdout


def test_weights_rejects_an_unknown_class():
    result = runner.invoke(app, ["weights", "Necromage"])
    assert result.exit_code != 0


def test_reroll_plan_reports_infeasibility():
    """Armour genuinely cannot afford a full rework — the CLI must say so."""
    result = runner.invoke(
        app,
        ["reroll-plan", "--type", "Chest", "--current", "2", "--wrong-type", "2", "--low-value", "2"],
    )
    assert result.exit_code == 0
    assert "可行: 否" in result.stdout
    assert "潛力不夠" in result.stdout


def test_sale_price_shows_the_fee_breakdown():
    result = runner.invoke(app, ["sale-price", "1000000", "--stall-listings", "60"])
    assert result.exit_code == 0
    assert "上架費" in result.stdout
    assert "實收" in result.stdout


def test_sale_price_works_backwards_from_a_target():
    result = runner.invoke(app, ["sale-price", "1000000", "--target-net", "1000000"])
    assert result.exit_code == 0
    assert "要淨賺" in result.stdout


def test_import_prices_from_csv(tmp_path):
    csv_path = tmp_path / "p.csv"
    csv_path.write_text(
        "item_name,kind,price,refine\nCli Blade,equipment,4200000,7\n", encoding="utf-8"
    )
    result = runner.invoke(app, ["market", "import-prices", str(csv_path)])
    assert result.exit_code == 0
    assert "匯入 1 筆" in result.stdout


def test_import_prices_from_json(tmp_path):
    json_path = tmp_path / "p.json"
    json_path.write_text(
        json.dumps([{"item_name": "Cli Rod", "kind": "equipment", "price": 999}]),
        encoding="utf-8",
    )
    result = runner.invoke(app, ["market", "import-prices", str(json_path)])
    assert result.exit_code == 0
    assert "匯入 1 筆" in result.stdout


@respx.mock
def test_sync_catalog_command():
    respx.get(f"{BASE}/api/catalog").mock(
        return_value=httpx.Response(200, json={"equipment": [{"name": "Cli Item"}]})
    )
    result = runner.invoke(app, ["market", "sync-catalog"])
    assert result.exit_code == 0
    assert "1 items" in result.stdout


@respx.mock
def test_sync_catalog_exits_nonzero_when_upstream_fails():
    respx.get(f"{BASE}/api/catalog").mock(return_value=httpx.Response(500))
    result = runner.invoke(app, ["market", "sync-catalog"])
    assert result.exit_code == 1


@respx.mock
def test_poll_prices_command_handles_an_empty_upstream():
    respx.get(f"{BASE}/api/vending").mock(
        return_value=httpx.Response(200, json={"props": {"vending": []}})
    )
    result = runner.invoke(app, ["market", "poll-prices", "--kind", "equipment"])
    assert result.exit_code == 0
    assert "0 rows" in result.stdout
