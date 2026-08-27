"""Command line entry point: ``svsub <command>``."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Annotated

import typer

from . import __version__
from .classes import load_class_table
from .config import get_settings
from .db import init_db, session_scope
from .economics import ask_price_for_target, sale_breakdown
from .market.client import ITEM_KINDS, SpiritValeClient
from .market.sync import (
    poll_prices,
    record_observed_prices,
    seed_npc_prices,
    sync_catalog,
)
from .potential import plan_reroll
from .scoring import ItemContext, SubstatInput, rate_for_all_classes, rate_item

app = typer.Typer(add_completion=False, help="SpiritVale 詞條星級評分 / 商城價格收集")
market_app = typer.Typer(help="Catalog and price collection")
app.add_typer(market_app, name="market")


@app.callback()
def _main(verbose: bool = typer.Option(False, "--verbose", "-v")) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )


@app.command()
def version() -> None:
    """Print the version and the resolved settings."""
    settings = get_settings()
    typer.echo(f"spiritvale-substat-server {__version__}")
    typer.echo(f"  database:      {settings.database_url}")
    typer.echo(f"  market api:    {settings.market_base_url}")
    typer.echo(f"  class weights: {settings.class_weights_path}")


@app.command()
def initdb() -> None:
    """Create the database tables."""
    init_db()
    typer.echo(f"schema ready at {get_settings().database_url}")


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    reload: bool = False,
) -> None:
    """Run the HTTP server."""
    import uvicorn

    init_db()
    uvicorn.run("spiritvale.api.app:app", host=host, port=port, reload=reload)


@app.command()
def weights(
    class_name: Annotated[str, typer.Argument(help="職業名稱, e.g. Wizard")],
    path: Path | None = typer.Option(None, help="Alternative weight YAML"),
    top: int = typer.Option(20, help="How many stats to show"),
) -> None:
    """Show a class's substat weights, highest first."""
    table = load_class_table(path)
    try:
        profile = table.require(class_name)
    except KeyError as exc:
        raise typer.BadParameter(str(exc)) from exc

    typer.echo(f"{profile.name}  ({profile.role}, base {profile.base_class})")
    for stat, weight in sorted(profile.weights.items(), key=lambda kv: -kv[1])[:top]:
        bar = "█" * round(weight * 12)
        typer.echo(f"  {stat:<22} {weight:5.2f}  {bar}")


@app.command()
def rate(
    file: Annotated[Path, typer.Argument(help="JSON file with the item to rate")],
    class_name: str | None = typer.Option(None, "--class", help="職業"),
    mode: str | None = typer.Option(None, help="display | roll | blend"),
    all_classes: bool = typer.Option(False, "--all-classes", help="Rank every class"),
    as_json: bool = typer.Option(False, "--json", help="Emit JSON instead of a table"),
) -> None:
    """Rate an item described in a JSON file.

    The file looks like::

        {
          "item_name": "Sage Rod",
          "kind": "equipment",
          "refine": 7,
          "substats": [
            {"stat": "Int",  "value": 12, "max": 12},
            {"stat": "Matk", "value": 9,  "max": 10}
          ]
        }
    """
    payload = json.loads(file.read_text(encoding="utf-8"))
    substats = [
        SubstatInput(
            stat=s["stat"],
            value=s.get("value"),
            min_value=s.get("min", s.get("min_value")),
            max_value=s.get("max", s.get("max_value")),
            roll=s.get("roll"),
        )
        for s in payload.get("substats", [])
    ]
    context = ItemContext(
        name=payload.get("item_name", ""),
        kind=payload.get("kind", "equipment"),
        equipment_type=payload.get("equipment_type"),
        slot=payload.get("slot"),
        refine=int(payload.get("refine", 0)),
        drop_chance_pct=payload.get("drop_chance_pct"),
        is_boss_drop=bool(payload.get("is_boss_drop", False)),
        craft_only=bool(payload.get("craft_only", False)),
    )

    if all_classes:
        ratings = rate_for_all_classes(substats, context=context, mode=mode)
        if as_json:
            typer.echo(
                json.dumps(
                    [
                        {
                            "class": r.class_name,
                            "stars": r.stars,
                            "overall": round(r.overall_score, 4),
                            "value": None if r.value.score is None else round(r.value.score, 4),
                            "class_fit": round(r.class_fit, 4),
                        }
                        for r in ratings
                    ],
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return
        typer.echo(f"{'職業':<14}{'星級':<9}{'總分':>7}{'屬性':>8}{'適配':>8}")
        for r in ratings:
            value = "  —  " if r.value.score is None else f"{r.value.score:6.2f}"
            typer.echo(
                f"{r.class_name or '':<14}{r.mark or '-':<9}"
                f"{r.overall_score:7.2f}{value:>8}{r.class_fit:8.2f}"
            )
        return

    rating = rate_item(substats, context=context, class_name=class_name, mode=mode)
    if as_json:
        from .api.deps import rating_to_schema

        typer.echo(json.dumps(rating_to_schema(rating).model_dump(mode="json"), ensure_ascii=False, indent=2))
        return

    typer.echo(rating.summary_line())
    typer.echo()
    for axis in rating.axes:
        score = "   —  " if axis.score is None else f"{axis.score:6.2f}"
        typer.echo(f"  {axis.label:<10}{axis.mark or '-':<8}{score}   ({axis.confidence})")
    typer.echo()
    for s in rating.substats:
        band = (
            f"品質 {s.quality_low:3.0f}~{s.quality_high:3.0f}%"
            if s.quality_low is not None
            else "品質 未知"
        )
        typer.echo(
            f"  {s.mark or '-':<8}{s.label:<16}{'滿' if s.is_maxed else '  '}  "
            f"{band}  權重 {s.weight:.2f}  {s.odds_label}"
        )
        if s.note:
            typer.echo(f"          ! {s.note}")
    for note in rating.notes:
        typer.echo(f"  * {note}")


@app.command("reroll-plan")
def reroll_plan_cmd(
    equipment_type: str = typer.Option("Sword", "--type", help="Sword / Chest / Staff ..."),
    kind: str = typer.Option("equipment"),
    current: int = typer.Option(3, help="How many substats it has now"),
    wrong_type: int = typer.Option(0, help="Lines whose TYPE is wrong (毀滅精華)"),
    low_value: int = typer.Option(0, help="Lines whose VALUE is too low (流動精華)"),
    target: int | None = typer.Option(None, help="Desired substat count"),
    potential: float | None = typer.Option(None, help="Potential points left"),
) -> None:
    """Cost out fixing an item with essences."""
    plan = plan_reroll(
        equipment_type=equipment_type,
        kind=kind,
        current_substats=current,
        wrong_type_lines=wrong_type,
        low_value_lines=low_value,
        target_substats=target,
        potential_remaining=potential,
    )
    typer.echo(plan.summary)
    typer.echo(f"可行: {'是' if plan.feasible else '否'}   剩餘潛力: {plan.remaining_potential:.1f}")
    for note in plan.notes:
        typer.echo(f"  * {note}")


@app.command("sale-price")
def sale_price_cmd(
    unit_price: int = typer.Argument(..., help="Your asking price per unit"),
    quantity: int = typer.Option(1, "--qty"),
    stall_listings: int = typer.Option(1, help="How many items share the stall rent"),
    target_net: int | None = typer.Option(None, help="Work backwards from a take-home target"),
) -> None:
    """擺攤交易所 fees: what you actually take home."""
    breakdown = sale_breakdown(unit_price, quantity, listings_sharing_stall=stall_listings)
    typer.echo(breakdown.summary)
    if target_net is not None:
        ask = ask_price_for_target(target_net, quantity, listings_sharing_stall=stall_listings)
        typer.echo(f"要淨賺 {target_net:,}，單價要開 {ask:,}")


@market_app.command("sync-catalog")
def sync_catalog_cmd() -> None:
    """Mirror the upstream item catalog into the local database."""
    init_db()
    result = asyncio.run(sync_catalog())
    style = typer.colors.GREEN if result.ok else typer.colors.RED
    typer.secho(f"{result.job}: {result.message}", fg=style)
    raise typer.Exit(code=0 if result.ok else 1)


@market_app.command("poll-prices")
def poll_prices_cmd(
    kinds: list[str] = typer.Option(list(ITEM_KINDS), "--kind", help="Repeatable"),
    interval: int = typer.Option(0, help="Seconds between polls; 0 runs once"),
) -> None:
    """Collect current stall listings; optionally loop forever."""
    init_db()

    async def run_once() -> bool:
        result = await poll_prices(kinds=tuple(kinds))
        style = typer.colors.GREEN if result.ok else typer.colors.YELLOW
        typer.secho(f"{result.job}: {result.message}", fg=style)
        return result.ok

    if interval <= 0:
        raise typer.Exit(code=0 if asyncio.run(run_once()) else 1)

    async def loop() -> None:
        while True:
            await run_once()
            await asyncio.sleep(interval)

    try:
        asyncio.run(loop())
    except KeyboardInterrupt:
        typer.echo("stopped")


@market_app.command("seed-npc-prices")
def seed_npc_prices_cmd() -> None:
    """Load the 6 fixed NPC vendor prices as a price floor."""
    init_db()
    result = seed_npc_prices()
    style = typer.colors.GREEN if result.ok else typer.colors.RED
    typer.secho(f"{result.job}: {result.message}", fg=style)
    raise typer.Exit(code=0 if result.ok else 1)


@market_app.command("import-prices")
def import_prices_cmd(
    file: Annotated[Path, typer.Argument(help="CSV or JSON of prices you saw in game")],
) -> None:
    """Bulk-load prices you recorded by hand.

    CSV needs a header row; ``item_name`` and ``price`` are required, everything
    else (``kind``, ``refine``, ``count``, ``shop``, ``server``) is optional::

        item_name,kind,price,refine
        Abyss Shard,equipment,4200000,7
        Gravion Chunk,materials,18000,0
    """
    import csv as _csv

    init_db()
    text = file.read_text(encoding="utf-8")
    if file.suffix.lower() == ".json":
        rows = json.loads(text)
    else:
        rows = list(_csv.DictReader(text.splitlines()))

    cleaned: list[dict] = []
    for row in rows:
        entry = {k: v for k, v in row.items() if v not in ("", None)}
        for field in ("price", "count", "refine"):
            if field in entry:
                entry[field] = int(float(entry[field]))
        cleaned.append(entry)

    with session_scope() as session:
        accepted, skipped, touched = record_observed_prices(session, cleaned)

    typer.secho(f"匯入 {accepted} 筆，略過 {skipped} 筆", fg=typer.colors.GREEN)
    if touched:
        typer.echo(f"  涵蓋 {len(touched)} 個物品: {', '.join(touched[:8])}"
                   + (" …" if len(touched) > 8 else ""))


@market_app.command("status")
def market_status_cmd() -> None:
    """Local row counts plus a live upstream health probe."""
    from sqlalchemy import func, select

    from .db import Item, PricePoint, PriceSnapshot

    init_db()
    with session_scope() as session:
        typer.echo("local:")
        typer.echo(f"  items:           {session.scalar(select(func.count()).select_from(Item))}")
        typer.echo(f"  price snapshots: {session.scalar(select(func.count()).select_from(PriceSnapshot))}")
        typer.echo(f"  price points:    {session.scalar(select(func.count()).select_from(PricePoint))}")

    async def probe() -> dict:
        async with SpiritValeClient() as client:
            return await client.health()

    try:
        typer.echo("upstream:")
        typer.echo(json.dumps(asyncio.run(probe()), ensure_ascii=False, indent=2))
    except Exception as exc:
        typer.secho(f"  upstream unreachable: {exc}", fg=typer.colors.YELLOW)


if __name__ == "__main__":
    app()
