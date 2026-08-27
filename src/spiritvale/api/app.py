"""FastAPI application: rating, gear records, catalog and prices."""

from __future__ import annotations

import csv
import io
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path as _Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import __version__
from ..classes import get_class_table, reload_class_table
from ..config import get_settings
from ..db import Gear, Item, PricePoint, PriceSnapshot, Substat, init_db
from ..economics import ask_price_for_target, sale_breakdown
from ..market.client import ITEM_KINDS, SpiritValeClient
from ..market.sync import (
    market_snapshot_for,
    poll_prices,
    record_observed_prices,
    sync_catalog,
)
from ..potential import ESSENCE_COSTS, budget_for, plan_reroll, socket_removal_cost
from ..schemas import (
    ClassRatingOut,
    GearCreate,
    GearDetail,
    GearOut,
    HealthOut,
    ItemDetail,
    ItemOut,
    ObservedPriceIn,
    PriceHistoryOut,
    PriceIngestOut,
    PriceListing,
    PricesOut,
    RateRequest,
    RatingOut,
    RerollOut,
    RerollRequest,
    SyncOut,
)
from ..scoring import rate_for_all_classes, rate_item
from ..stats import STAT_DEFS
from .deps import build_context, get_db, rating_to_schema, to_substat_inputs

log = logging.getLogger(__name__)

DB = Annotated[Session, Depends(get_db)]


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Create the schema and warm the weight table before serving traffic."""
    init_db()
    get_class_table()
    yield


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="SpiritVale Substat Server",
        version=__version__,
        description=(
            "詞條星級評分（五星，四個正交軸：詞條品質 / 屬性價值 / 稀有度 / 熱門程度）"
            "＋ 擺攤交易所價格收集。"
        ),
        lifespan=lifespan,
    )

    # -- player-facing UI --------------------------------------------------

    web_index = _Path(__file__).resolve().parent.parent / "web" / "index.html"

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        """The page a player actually uses; the JSON API lives under /docs."""
        if not web_index.exists():  # pragma: no cover - packaging guard
            raise HTTPException(status_code=404, detail="web UI not bundled")
        return FileResponse(web_index, media_type="text/html; charset=utf-8")

    # -- meta --------------------------------------------------------------

    @app.get("/health", response_model=HealthOut, tags=["meta"])
    def health(db: DB) -> HealthOut:
        table = get_class_table()
        return HealthOut(
            status="ok",
            version=__version__,
            database=settings.database_url,
            items=db.scalar(select(func.count()).select_from(Item)) or 0,
            gear=db.scalar(select(func.count()).select_from(Gear)) or 0,
            price_snapshots=db.scalar(select(func.count()).select_from(PriceSnapshot)) or 0,
            classes=len(table.profiles),
            class_table_version=table.version,
        )

    @app.get("/meta/classes", tags=["meta"])
    def list_classes() -> list[dict[str, Any]]:
        table = get_class_table()
        return [
            {
                "name": p.name,
                "role": p.role,
                "base_class": p.base_class,
                "is_advanced": p.is_advanced,
                "top_stats": sorted(p.weights.items(), key=lambda kv: -kv[1])[:8],
            }
            for p in sorted(table.profiles.values(), key=lambda p: (p.base_class, p.name))
        ]

    @app.get("/meta/classes/{class_name}/weights", tags=["meta"])
    def class_weights(class_name: str) -> dict[str, Any]:
        table = get_class_table()
        try:
            profile = table.require(class_name)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {
            "class": profile.name,
            "role": profile.role,
            "base_class": profile.base_class,
            "reference_weight": table.reference_weight,
            "star_reference_weight": table.star_reference_weight,
            "fit_target": table.fit_target,
            "weights": dict(sorted(profile.weights.items(), key=lambda kv: -kv[1])),
        }

    @app.get("/meta/stats", tags=["meta"])
    def list_stats() -> list[dict[str, Any]]:
        return [
            {
                "key": d.key,
                "label": d.label,
                "percent": d.percent,
                "lower_is_better": d.lower_is_better,
            }
            for d in STAT_DEFS
        ]

    @app.get("/meta/mechanics", tags=["meta"])
    def mechanics() -> dict[str, Any]:
        """The stated game constants this server's maths relies on."""
        return {
            "quality_formula": "實際值 = 屬性上限 × (0.667 + 0.333 × 品質% ÷ 100)",
            "quality_distribution": "品質為 0~100 的 101 種等機率整數",
            "potential_budget": {
                "weapon": [17, 20],
                "armor": [9, 12],
                "note": "撿到那一刻隨機決定，之後不會變；魔導書沒有可洗的副屬性",
            },
            "essences": {
                e.value: {
                    "label": c.label_zh,
                    "potential_min": c.potential_min,
                    "potential_avg": c.potential_avg,
                    "gold": c.gold,
                    "effect": c.effect,
                }
                for e, c in ESSENCE_COSTS.items()
            },
            "refine": {
                "success_rate": "成功率 = (10 − 目前精煉等級) × 10%",
                "socket_removal_cost": "(精煉等級 + 4) × 5000",
            },
            "stall_exchange": {
                "listing_fee": "單價 × 數量 × 5%（掛上去就扣，不退）",
                "sale_fee": "成交金額 × 10%",
                "rent": "200,000 金 / 48 小時",
                "limits": "同時上架 60 件；單價 1 ~ 1,000,000,000",
            },
        }

    @app.post("/admin/reload-weights", tags=["meta"])
    def reload_weights() -> dict[str, Any]:
        table = reload_class_table()
        return {"reloaded": True, "classes": len(table.profiles), "version": table.version}

    # -- rating ------------------------------------------------------------

    @app.post("/rate", response_model=RatingOut, tags=["rating"])
    def rate(request: RateRequest, db: DB) -> RatingOut:
        """Rate an item without storing it."""
        return rating_to_schema(_rate(request, db))

    @app.post("/rate/all-classes", response_model=list[ClassRatingOut], tags=["rating"])
    def rate_all_classes(request: RateRequest, db: DB) -> list[ClassRatingOut]:
        """Who should actually use this? Only 屬性價值 moves between classes."""
        context = build_context(request, db)
        ratings = rate_for_all_classes(
            to_substat_inputs(request.substats), context=context, mode=request.mode
        )
        return [
            ClassRatingOut(
                class_name=r.class_name or "",
                stars=r.stars,
                mark=r.mark,
                overall_score=r.overall_score,
                value_score=r.value.score,
                class_fit=r.class_fit,
            )
            for r in ratings
        ]

    @app.post("/rate/reroll-plan", response_model=RerollOut, tags=["rating"])
    def reroll_plan(request: RerollRequest) -> RerollOut:
        """潛力 + 金幣 cost of fixing an item with essences."""
        plan = plan_reroll(
            equipment_type=request.equipment_type,
            kind=request.kind,
            current_substats=request.current_substats,
            wrong_type_lines=request.wrong_type_lines,
            low_value_lines=request.low_value_lines,
            target_substats=request.target_substats,
            potential_remaining=request.potential_remaining,
        )
        return RerollOut(
            feasible=plan.feasible,
            potential_spent=plan.potential_spent,
            gold=plan.gold,
            remaining_potential=plan.remaining_potential,
            steps=[
                {"essence": e.value, "label": ESSENCE_COSTS[e].label_zh, "count": n}
                for e, n in plan.steps
            ],
            summary=plan.summary,
            notes=plan.notes,
        )

    @app.get("/rate/sale-price", tags=["rating"])
    def sale_price(
        unit_price: int = Query(gt=0),
        quantity: int = Query(default=1, ge=1),
        listings_sharing_stall: int = Query(default=1, ge=1, le=60),
        target_net: int | None = Query(default=None, ge=0),
    ) -> dict[str, Any]:
        """擺攤交易所 net proceeds, and the ask price for a target take-home."""
        breakdown = sale_breakdown(
            unit_price, quantity, listings_sharing_stall=listings_sharing_stall
        )
        out: dict[str, Any] = {
            "unit_price": breakdown.unit_price,
            "quantity": breakdown.quantity,
            "gross": breakdown.gross,
            "listing_fee": breakdown.listing_fee,
            "sale_fee": breakdown.sale_fee,
            "rent_share": breakdown.rent_share,
            "net": breakdown.net,
            "take_home_rate": breakdown.take_home_rate,
            "summary": breakdown.summary,
        }
        if target_net is not None:
            out["ask_price_for_target"] = ask_price_for_target(
                target_net, quantity, listings_sharing_stall=listings_sharing_stall
            )
        return out

    @app.get("/rate/socket-removal-cost", tags=["rating"])
    def removal_cost(refine: int = Query(default=0, ge=0, le=10)) -> dict[str, int]:
        return {"refine": refine, "gold": socket_removal_cost(refine)}

    # -- gear records ------------------------------------------------------

    @app.post("/gear", response_model=GearDetail, status_code=201, tags=["gear"])
    def create_gear(payload: GearCreate, db: DB) -> GearDetail:
        """Record a piece of gear and store its rating.

        ``external_id`` makes the write idempotent: posting the same id again
        replaces the record rather than duplicating it.
        """
        rating = _rate(payload, db)

        row: Gear | None = None
        if payload.external_id:
            row = db.scalar(select(Gear).where(Gear.external_id == payload.external_id))
        if row is None:
            row = Gear(external_id=payload.external_id)
            db.add(row)
        else:
            row.substats.clear()

        row.owner = payload.owner
        row.class_name = payload.class_name
        row.kind = payload.kind
        row.item_name = payload.item_name or "(unnamed)"
        row.refine = payload.refine
        row.mode = rating.mode.value
        row.note = payload.note
        _apply_rating(row, rating)
        db.flush()

        for scored in rating.substats:
            db.add(
                Substat(
                    gear_id=row.id,
                    stat=scored.stat,
                    label=scored.label,
                    value=scored.value,
                    min_value=scored.min_value,
                    max_value=scored.max_value,
                    roll_pct=scored.roll_pct,
                    is_maxed=scored.is_maxed,
                    weight=scored.weight,
                    roll_quality=scored.roll_quality,
                    stat_value=scored.stat_value,
                    stars=scored.stars,
                    roll_stars=scored.roll_stars,
                    value_stars=scored.value_stars,
                    odds=scored.odds,
                )
            )
        db.commit()
        db.refresh(row)
        return GearDetail(**GearOut.model_validate(row).model_dump(), rating=rating_to_schema(rating))

    @app.get("/gear", response_model=list[GearOut], tags=["gear"])
    def list_gear(
        db: DB,
        owner: str | None = None,
        class_name: str | None = None,
        kind: str | None = None,
        min_stars: int = Query(default=0, ge=0, le=5),
        limit: int = Query(default=100, ge=1, le=1000),
        offset: int = Query(default=0, ge=0),
    ) -> list[GearOut]:
        stmt = select(Gear).where(Gear.stars >= min_stars)
        if owner:
            stmt = stmt.where(Gear.owner == owner)
        if class_name:
            stmt = stmt.where(Gear.class_name == class_name)
        if kind:
            stmt = stmt.where(Gear.kind == kind)
        stmt = stmt.order_by(Gear.overall_score.desc(), Gear.id.desc()).limit(limit).offset(offset)
        return [GearOut.model_validate(row) for row in db.scalars(stmt).all()]

    @app.get("/gear/export.csv", tags=["gear"])
    def export_gear(db: DB, owner: str | None = None) -> StreamingResponse:
        stmt = select(Gear).order_by(Gear.overall_score.desc())
        if owner:
            stmt = stmt.where(Gear.owner == owner)
        rows = db.scalars(stmt).all()

        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(
            [
                "id", "owner", "class", "kind", "item", "refine", "stars", "overall",
                "roll", "value", "rarity", "demand", "maxed", "substats", "class_fit",
            ]
        )
        for row in rows:
            writer.writerow(
                [
                    row.id, row.owner or "", row.class_name or "", row.kind, row.item_name,
                    row.refine, row.stars, f"{row.overall_score:.4f}",
                    _fmt(row.roll_score), _fmt(row.value_score),
                    _fmt(row.rarity_score), _fmt(row.demand_score),
                    f"{row.maxed_count}/{row.substat_count}", row.substat_count,
                    f"{row.class_fit:.4f}",
                ]
            )
        buffer.seek(0)
        return StreamingResponse(
            iter([buffer.getvalue()]),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="gear.csv"'},
        )

    @app.get("/gear/{gear_id}", response_model=GearDetail, tags=["gear"])
    def get_gear(gear_id: int, db: DB) -> GearDetail:
        row = db.get(Gear, gear_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"gear {gear_id} not found")
        return GearDetail(
            **GearOut.model_validate(row).model_dump(),
            rating=RatingOut.model_validate(row.rating_json) if row.rating_json else None,
        )

    @app.post("/gear/{gear_id}/rescore", response_model=GearDetail, tags=["gear"])
    def rescore_gear(
        gear_id: int,
        db: DB,
        class_name: str | None = None,
        mode: str | None = None,
    ) -> GearDetail:
        """Re-rate a stored item, optionally for a different 職業 or mode."""
        row = db.get(Gear, gear_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"gear {gear_id} not found")

        request = RateRequest(
            substats=[
                {  # type: ignore[list-item]
                    "stat": s.stat,
                    "value": s.value,
                    "min": s.min_value,
                    "max": s.max_value,
                }
                for s in row.substats
            ],
            item_name=row.item_name,
            kind=row.kind,  # type: ignore[arg-type]
            class_name=class_name if class_name is not None else row.class_name,
            refine=row.refine,
            mode=mode or row.mode,  # type: ignore[arg-type]
        )
        rating = _rate(request, db)
        row.class_name = request.class_name
        row.mode = rating.mode.value
        _apply_rating(row, rating)
        db.commit()
        db.refresh(row)
        return GearDetail(**GearOut.model_validate(row).model_dump(), rating=rating_to_schema(rating))

    @app.delete("/gear/{gear_id}", status_code=204, tags=["gear"])
    def delete_gear(gear_id: int, db: DB) -> None:
        row = db.get(Gear, gear_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"gear {gear_id} not found")
        db.delete(row)
        db.commit()

    # -- catalog + prices --------------------------------------------------

    @app.get("/items", response_model=list[ItemOut], tags=["catalog"])
    def list_items(
        db: DB,
        q: str | None = Query(default=None, description="Substring match on the item name"),
        kind: str | None = None,
        equipment_type: str | None = None,
        boss_only: bool = False,
        limit: int = Query(default=50, ge=1, le=500),
    ) -> list[ItemOut]:
        stmt = select(Item)
        if q:
            stmt = stmt.where(Item.name.ilike(f"%{q}%"))
        if kind:
            stmt = stmt.where(Item.kind == kind)
        if equipment_type:
            stmt = stmt.where(Item.equipment_type == equipment_type)
        if boss_only:
            stmt = stmt.where(Item.is_boss.is_(True))
        return [
            ItemOut.model_validate(row)
            for row in db.scalars(stmt.order_by(Item.name).limit(limit)).all()
        ]

    @app.get("/items/{kind}/{name}", response_model=ItemDetail, tags=["catalog"])
    def get_item(kind: str, name: str, db: DB) -> ItemDetail:
        row = _require_item(db, kind, name)
        return ItemDetail.model_validate(row)

    @app.get("/items/{kind}/{name}/prices", response_model=PricesOut, tags=["catalog"])
    def item_prices(
        kind: str,
        name: str,
        db: DB,
        refine: int | None = Query(default=None, ge=0, le=10),
        limit: int = Query(default=50, ge=1, le=500),
    ) -> PricesOut:
        """Recorded stall listings and price history for one item."""
        stmt = (
            select(PriceSnapshot)
            .where(PriceSnapshot.item_name == name, PriceSnapshot.kind == kind)
            .order_by(PriceSnapshot.observed_at.desc())
            .limit(limit)
        )
        if refine is not None:
            stmt = stmt.where(PriceSnapshot.refine == refine)
        listings = list(db.scalars(stmt).all())

        history = list(
            db.scalars(
                select(PricePoint)
                .where(PricePoint.item_name == name, PricePoint.kind == kind)
                .order_by(PricePoint.sampled_at.desc())
                .limit(limit)
            ).all()
        )

        snapshot = market_snapshot_for(db, name, kind, refine=refine)
        rating = rate_item([], context=_ctx_for_market(name, kind, snapshot))
        prices = [row.price for row in listings]

        note = (
            "本機已收集的擺攤資料"
            if listings or history
            else "尚未收集到價格。上游 /api/vending 目前為空，跑 `svsub poll-prices` 會在有資料時開始累積。"
        )
        return PricesOut(
            item_name=name,
            kind=kind,
            listings=[PriceListing.model_validate(row) for row in listings],
            history=[PriceHistoryOut.model_validate(row) for row in history],
            lowest_price=min(prices) if prices else None,
            listing_count=len(listings),
            demand=rating_to_schema(rating).demand,
            source_note=note,
        )

    @app.post("/market/prices", response_model=PriceIngestOut, status_code=201, tags=["market"])
    def submit_prices(rows: list[ObservedPriceIn], db: DB) -> PriceIngestOut:
        """Record prices you saw yourself in the 交易所 or at a stall.

        Every public feed has been empty since the trading rebuild, so this is
        currently the only route to real numbers.  Submitted rows are stored
        exactly like scraped ones, which means the 熱門程度 axis starts working
        for an item the moment you log a couple of sightings for it.
        """
        accepted, skipped, touched = record_observed_prices(
            db, [row.model_dump() for row in rows]
        )
        db.commit()
        notes: list[str] = []
        if skipped:
            notes.append(f"{skipped} 筆略過（重複或無效）")
        if accepted:
            notes.append("熱門程度需要同類別多個物品才能算出中位數，記越多越準")
        return PriceIngestOut(
            accepted=accepted, skipped=skipped, items_touched=touched, notes=notes
        )

    # -- market jobs -------------------------------------------------------

    @app.post("/market/sync-catalog", response_model=SyncOut, tags=["market"])
    async def trigger_sync_catalog() -> SyncOut:
        result = await sync_catalog()
        return SyncOut(job=result.job, ok=result.ok, records=result.records, message=result.message)

    @app.post("/market/poll-prices", response_model=SyncOut, tags=["market"])
    async def trigger_poll_prices(
        kinds: list[str] | None = Query(default=None),
    ) -> SyncOut:
        selected = tuple(kinds) if kinds else ITEM_KINDS
        result = await poll_prices(kinds=selected)
        return SyncOut(job=result.job, ok=result.ok, records=result.records, message=result.message)

    @app.get("/market/status", tags=["market"])
    async def market_status(db: DB) -> dict[str, Any]:
        """Local counts plus a live upstream health probe."""
        local = {
            "items": db.scalar(select(func.count()).select_from(Item)) or 0,
            "price_snapshots": db.scalar(select(func.count()).select_from(PriceSnapshot)) or 0,
            "price_points": db.scalar(select(func.count()).select_from(PricePoint)) or 0,
        }
        try:
            async with SpiritValeClient() as client:
                upstream: Any = await client.health()
        except Exception as exc:
            upstream = {"error": str(exc)}
        return {"local": local, "upstream": upstream}

    return app


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _rate(request: RateRequest, db: Session):
    # A typo'd class must not silently fall through to the class-agnostic path:
    # the response would look class-specific while every weight was really 1.0.
    if request.class_name:
        table = get_class_table()
        if table.get(request.class_name) is None:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"unknown class {request.class_name!r}; "
                    f"known classes: {', '.join(table.class_names)}"
                ),
            )

    context = build_context(request, db)
    if request.equipment_type and budget_for(request.equipment_type, kind=request.kind) is None:
        log.debug("%s has no potential pool", request.equipment_type)
    try:
        return rate_item(
            to_substat_inputs(request.substats),
            context=context,
            class_name=request.class_name,
            mode=request.mode,
        )
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _apply_rating(row: Gear, rating) -> None:
    row.stars = rating.stars
    row.overall_score = rating.overall_score
    row.roll_score = rating.roll.score
    row.value_score = rating.value.score
    row.rarity_score = rating.rarity.score
    row.demand_score = rating.demand.score
    row.roll_stars = rating.roll.stars
    row.value_stars = rating.value.stars
    row.rarity_stars = rating.rarity.stars
    row.demand_stars = rating.demand.stars
    row.maxed_count = rating.maxed_count
    row.substat_count = rating.substat_count
    row.roll_avg = rating.roll_avg
    row.class_fit = rating.class_fit
    row.rating_json = rating_to_schema(rating).model_dump(mode="json")


def _ctx_for_market(name: str, kind: str, snapshot):
    from ..scoring import ItemContext

    return ItemContext(name=name, kind=kind, market=snapshot)


def _require_item(db: Session, kind: str, name: str) -> Item:
    row = db.scalar(select(Item).where(Item.kind == kind, Item.name == name))
    if row is None:
        raise HTTPException(status_code=404, detail=f"{kind}/{name} not in local catalog")
    return row


def _fmt(value: float | None) -> str:
    return "" if value is None else f"{value:.4f}"


app = create_app()
