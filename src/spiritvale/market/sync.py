"""Pull upstream data into the local database, and read market context back out.

Two write jobs:

``sync_catalog``
    Mirror ``/api/catalog`` into :class:`~spiritvale.db.Item`, pre-parsing the
    HTML stat strings and folding drop tables down to a best drop chance.

``poll_prices``
    Sweep the vending API and append :class:`~spiritvale.db.PriceSnapshot` rows,
    plus whatever upstream price history exists for the watchlist.

One read path, :func:`market_snapshot_for`, which assembles the
:class:`~spiritvale.demand.MarketSnapshot` the demand axis needs — using our own
accumulated rows, so it keeps working even while upstream history is empty.
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import PROJECT_ROOT
from ..db import Item, PricePoint, PriceSnapshot, SyncRun, session_scope, utcnow
from ..demand import MarketSnapshot, median, pct_change
from .client import ITEM_KINDS, SpiritValeClient
from .parser import parse_stat_lines

log = logging.getLogger(__name__)

#: Vending listings older than this are ignored when building a snapshot.
LISTING_FRESHNESS = timedelta(hours=24)


@dataclass(slots=True)
class SyncResult:
    job: str
    ok: bool
    records: int
    message: str = ""


# ---------------------------------------------------------------------------
# catalog
# ---------------------------------------------------------------------------


async def sync_catalog(client: SpiritValeClient | None = None) -> SyncResult:
    """Mirror the upstream catalog into the local ``items`` table."""
    owns = client is None
    client = client or SpiritValeClient()
    started = utcnow()
    try:
        catalog = await client.catalog()
    except Exception as exc:
        _record_run("sync_catalog", started, ok=False, records=0, message=str(exc))
        return SyncResult("sync_catalog", ok=False, records=0, message=str(exc))
    finally:
        if owns:
            await client.aclose()

    written = 0
    with session_scope() as session:
        existing = {
            (item.kind, item.name): item
            for item in session.scalars(select(Item)).all()
        }
        for kind in ITEM_KINDS:
            for entry in catalog.get(kind, []):
                name = str(entry.get("name") or "").strip()
                if not name:
                    continue
                row = existing.get((kind, name)) or Item(kind=kind, name=name)
                _apply_catalog_entry(row, entry, kind=kind)
                session.add(row)
                written += 1

    _record_run("sync_catalog", started, ok=True, records=written)
    return SyncResult("sync_catalog", ok=True, records=written, message=f"{written} items")


def _apply_catalog_entry(row: Item, entry: dict[str, Any], *, kind: str) -> None:
    stats_primary = list(entry.get("statsPrimary") or [])
    stats_secondary = list(entry.get("statsSecondary") or [])
    stats_full_set = list(entry.get("statsFullSet") or [])
    drops = entry.get("drops") or []

    chances = [
        float(d.get("chance"))
        for d in drops
        if isinstance(d, dict) and _is_number(d.get("chance"))
    ]
    boss = bool(entry.get("isBoss")) or any(
        (d.get("monster") or {}).get("isBoss") for d in drops if isinstance(d, dict)
    )

    row.slug = entry.get("slug")
    row.icon = entry.get("icon")
    row.equipment_type = entry.get("equipmentType")
    row.is_boss = boss
    row.slots = entry.get("slots")
    row.description = entry.get("description")
    row.best_drop_chance = max(chances) if chances else None
    row.craft_only = bool(entry.get("crafting")) and not drops
    row.stats_primary = stats_primary
    row.stats_secondary = stats_secondary
    row.stats_full_set = stats_full_set
    row.parsed_stats = [
        {
            "stat": p.stat,
            "label": p.label,
            "value": p.value,
            "min_value": p.min_value,
            "max_value": p.max_value,
            "percent": p.percent,
            "per_refine": p.per_refine,
            "known": p.known,
            "text": p.text,
        }
        for p in parse_stat_lines(stats_primary + stats_secondary)
    ]
    row.raw = entry
    row.kind = kind
    row.updated_at = utcnow()


# ---------------------------------------------------------------------------
# prices
# ---------------------------------------------------------------------------


async def poll_prices(
    client: SpiritValeClient | None = None,
    *,
    kinds: tuple[str, ...] = ITEM_KINDS,
    watchlist: list[tuple[str, str]] | None = None,
    concurrency: int | None = None,
) -> SyncResult:
    """Append current vending listings, and refresh history for the watchlist.

    A single sweep per ``kind`` (empty ``filterName``) is enough to capture every
    stall in that category, which keeps the poll to a handful of requests instead
    of one per item.  ``watchlist`` entries are ``(item_name, kind)`` pairs that
    additionally get their upstream price history pulled.
    """
    from ..config import get_settings

    owns = client is None
    client = client or SpiritValeClient()
    limit = concurrency or get_settings().poll_concurrency
    semaphore = asyncio.Semaphore(max(1, limit))
    started = utcnow()
    written = 0
    problems: list[str] = []

    async def sweep(kind: str) -> list:
        async with semaphore:
            try:
                return await client.vending(kind=kind, use_cache=False)
            except Exception as exc:
                problems.append(f"vending[{kind}]: {exc}")
                return []

    async def history(item_name: str, kind: str) -> list:
        async with semaphore:
            try:
                return await client.price_history(item_name, kind)
            except Exception as exc:
                problems.append(f"history[{item_name}]: {exc}")
                return []

    try:
        listing_batches = await asyncio.gather(*(sweep(kind) for kind in kinds))
        history_batches: list[list] = []
        if watchlist:
            history_batches = await asyncio.gather(
                *(history(name, kind) for name, kind in watchlist)
            )
    finally:
        if owns:
            await client.aclose()

    with session_scope() as session:
        for batch in listing_batches:
            for listing in batch:
                if not listing.item_name:
                    continue
                session.add(
                    PriceSnapshot(
                        item_name=listing.item_name,
                        kind=listing.kind,
                        price=listing.price,
                        count=listing.count,
                        refine=listing.refine,
                        shop=listing.shop,
                        character_name=listing.character_name,
                        map_name=listing.map_name,
                        server=listing.server,
                        source="vending",
                        observed_at=listing.observed_at or utcnow(),
                    )
                )
                written += 1

        for batch in history_batches:
            for point in batch:
                if point.sampled_at is None:
                    continue
                exists = session.scalar(
                    select(PricePoint.id).where(
                        PricePoint.item_name == point.item_name,
                        PricePoint.kind == point.kind,
                        PricePoint.period == point.period,
                        PricePoint.sampled_at == point.sampled_at,
                    )
                )
                if exists:
                    continue
                session.add(
                    PricePoint(
                        item_name=point.item_name,
                        kind=point.kind,
                        period=point.period,
                        lowest_price=point.lowest_price,
                        listing_count=point.listing_count,
                        sampled_at=point.sampled_at,
                    )
                )
                written += 1

    ok = not problems
    message = "; ".join(problems) if problems else f"{written} rows"
    _record_run("poll_prices", started, ok=ok, records=written, message=message)
    return SyncResult("poll_prices", ok=ok, records=written, message=message)


NPC_PRICES_PATH = PROJECT_ROOT / "data" / "npc_prices.json"


def record_observed_prices(session: Session, rows: list[dict[str, Any]]) -> tuple[int, int, list[str]]:
    """Store hand-entered sightings as ``source="manual"`` snapshots.

    They land in the same table as scraped listings, so the demand axis, the
    price history and the category medians all pick them up with no special
    casing — a manually recorded price is just a price.

    Duplicates (same item, price, refine and shop within the freshness window)
    are skipped, so re-submitting a page of the exchange you already logged does
    not inflate the listing count and skew scarcity.
    """
    accepted = 0
    skipped = 0
    touched: set[str] = set()
    cutoff = utcnow() - LISTING_FRESHNESS

    for row in rows:
        name = str(row.get("item_name") or "").strip()
        price = int(row.get("price") or 0)
        if not name or price <= 0:
            skipped += 1
            continue

        kind = str(row.get("kind") or "equipment")
        refine = int(row.get("refine") or 0)
        shop = row.get("shop")
        duplicate = session.scalar(
            select(PriceSnapshot.id).where(
                PriceSnapshot.item_name == name,
                PriceSnapshot.kind == kind,
                PriceSnapshot.price == price,
                PriceSnapshot.refine == refine,
                PriceSnapshot.shop == shop,
                PriceSnapshot.observed_at >= cutoff,
            )
        )
        if duplicate:
            skipped += 1
            continue

        session.add(
            PriceSnapshot(
                item_name=name,
                kind=kind,
                price=price,
                count=int(row.get("count") or 1),
                refine=refine,
                shop=shop,
                character_name=row.get("character_name"),
                map_name=row.get("map_name"),
                server=row.get("server"),
                source="manual",
                observed_at=row.get("observed_at") or utcnow(),
            )
        )
        accepted += 1
        touched.add(name)

    return accepted, skipped, sorted(touched)


def seed_npc_prices(path: Path | None = None) -> SyncResult:
    """Load the fixed NPC vendor prices as a price floor.

    These are the only real numbers available while the player market is empty.
    An NPC price is a hard floor — nobody sells below what a vendor charges — so
    it anchors the demand axis instead of leaving it with nothing at all.
    """
    resolved = path or NPC_PRICES_PATH
    started = utcnow()
    if not resolved.exists():
        message = f"{resolved} not found"
        _record_run("seed_npc_prices", started, ok=False, records=0, message=message)
        return SyncResult("seed_npc_prices", ok=False, records=0, message=message)

    rows = json.loads(resolved.read_text(encoding="utf-8"))
    written = 0
    with session_scope() as session:
        for row in rows:
            name = str(row.get("name_en") or "").strip()
            price = int(row.get("price") or 0)
            if not name or price <= 0:
                continue
            kind = f"{row.get('category', 'material')}s".replace("ss", "s")
            already = session.scalar(
                select(PriceSnapshot.id).where(
                    PriceSnapshot.item_name == name,
                    PriceSnapshot.source == "npc",
                )
            )
            if already:
                continue
            session.add(
                PriceSnapshot(
                    item_name=name,
                    kind=kind,
                    price=price,
                    count=1,
                    refine=0,
                    shop=str(row.get("vendor") or "NPC"),
                    map_name=", ".join(row.get("towns") or []),
                    source="npc",
                    observed_at=utcnow(),
                )
            )
            written += 1

    _record_run("seed_npc_prices", started, ok=True, records=written)
    return SyncResult("seed_npc_prices", ok=True, records=written, message=f"{written} NPC prices")


# ---------------------------------------------------------------------------
# read path for the demand axis
# ---------------------------------------------------------------------------


def market_snapshot_for(
    session: Session,
    item_name: str,
    kind: str,
    *,
    refine: int | None = None,
) -> MarketSnapshot:
    """Assemble the demand model's inputs from locally recorded rows.

    Returns an empty snapshot (which the demand axis reports as
    ``confidence="unknown"``) when nothing has been collected yet — that is the
    honest answer, not a zero score.
    """
    cutoff = utcnow() - LISTING_FRESHNESS
    stmt = select(PriceSnapshot).where(
        PriceSnapshot.item_name == item_name,
        PriceSnapshot.kind == kind,
        PriceSnapshot.observed_at >= cutoff,
    )
    if refine is not None:
        stmt = stmt.where(PriceSnapshot.refine == refine)
    listings = list(session.scalars(stmt).all())

    prices = [float(row.price) for row in listings if row.price > 0]
    snapshot = MarketSnapshot(
        price=min(prices) if prices else None,
        listing_count=len(listings) if listings else None,
        distinct_sellers=len({row.character_name for row in listings if row.character_name}) or None,
    )

    category = _category_medians(session, kind, cutoff)
    snapshot.category_median_price = category[0]
    snapshot.category_median_listings = category[1]

    points = list(
        session.scalars(
            select(PricePoint)
            .where(PricePoint.item_name == item_name, PricePoint.kind == kind)
            .order_by(PricePoint.sampled_at)
        ).all()
    )
    daily = [p for p in points if p.period == "daily"]
    hourly = [p for p in points if p.period == "hourly"]

    if snapshot.price is None and hourly:
        snapshot.price = float(hourly[-1].lowest_price)
    if len(daily) >= 2:
        snapshot.change_30d_pct = pct_change(
            float(daily[0].lowest_price), float(daily[-1].lowest_price)
        )
    if hourly:
        window_start = utcnow() - timedelta(days=7)
        in_window = [p for p in hourly if _aware(p.sampled_at) >= window_start]
        snapshot.active_samples = sum(1 for p in in_window if p.listing_count > 0) or len(in_window)
        snapshot.total_samples = 7 * 24

    return snapshot


def _category_medians(
    session: Session, kind: str, cutoff: datetime
) -> tuple[float | None, float | None]:
    """Median price and median listing-count across the item's own category."""
    rows = session.execute(
        select(
            PriceSnapshot.item_name,
            func.min(PriceSnapshot.price),
            func.count(PriceSnapshot.id),
        )
        .where(PriceSnapshot.kind == kind, PriceSnapshot.observed_at >= cutoff)
        .group_by(PriceSnapshot.item_name)
    ).all()
    if not rows:
        return None, None
    return (
        median([float(price) for _, price, _ in rows if price]),
        median([float(count) for _, _, count in rows]),
    )


def _record_run(job: str, started: datetime, *, ok: bool, records: int, message: str = "") -> None:
    with session_scope() as session:
        session.add(
            SyncRun(
                job=job,
                started_at=started,
                finished_at=utcnow(),
                ok=ok,
                records=records,
                message=message[:2000] or None,
            )
        )


def _is_number(value: Any) -> bool:
    try:
        float(value)
    except (TypeError, ValueError):
        return False
    return True


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)
