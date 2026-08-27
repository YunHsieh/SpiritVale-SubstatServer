"""Shared helpers for the API layer: session dependency and rating assembly."""

from __future__ import annotations

from collections.abc import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import Item, get_session_factory
from ..demand import MarketSnapshot
from ..market.sync import market_snapshot_for
from ..schemas import AxisOut, MarketIn, RateRequest, RatingOut, SubstatIn, SubstatOut
from ..scoring import ItemContext, ItemRating, SubstatInput


def get_db() -> Iterator[Session]:
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def to_substat_inputs(substats: list[SubstatIn]) -> list[SubstatInput]:
    return [
        SubstatInput(
            stat=s.stat,
            value=s.value,
            min_value=s.min_value,
            max_value=s.max_value,
            roll=s.roll,
        )
        for s in substats
    ]


def build_context(request: RateRequest, session: Session | None) -> ItemContext:
    """Assemble the rating context, enriching from local data when asked.

    A caller who already knows the drop rate and current price can pass
    everything explicitly; otherwise the catalog and price tables fill the gaps,
    which is what makes the rarity and demand axes usable from a bare substat list.
    """
    drop_chance = request.drop_chance_pct
    is_boss = request.is_boss_drop
    craft_only = request.craft_only
    equipment_type = request.equipment_type
    market = _market_from_request(request.market)

    if request.use_local_data and session is not None and request.item_name:
        item = session.scalar(
            select(Item).where(Item.kind == request.kind, Item.name == request.item_name)
        )
        if item is not None:
            if drop_chance is None:
                drop_chance = item.best_drop_chance
            if equipment_type is None:
                equipment_type = item.equipment_type
            is_boss = is_boss or item.is_boss
            craft_only = craft_only or item.craft_only
        if market is None:
            market = market_snapshot_for(
                session, request.item_name, request.kind, refine=request.refine or None
            )

    return ItemContext(
        name=request.item_name,
        kind=request.kind,
        equipment_type=equipment_type,
        slot=request.slot,
        refine=request.refine,
        drop_chance_pct=drop_chance,
        is_boss_drop=is_boss,
        craft_only=craft_only,
        market=market,
    )


def _market_from_request(market: MarketIn | None) -> MarketSnapshot | None:
    if market is None:
        return None
    return MarketSnapshot(
        price=market.price,
        listing_count=market.listing_count,
        category_median_price=market.category_median_price,
        category_median_listings=market.category_median_listings,
        change_30d_pct=market.change_30d_pct,
        active_samples=market.active_samples,
        total_samples=market.total_samples,
    )


def rating_to_schema(rating: ItemRating) -> RatingOut:
    return RatingOut(
        item_name=rating.item_name,
        kind=rating.kind,
        class_name=rating.class_name,
        mode=rating.mode.value,
        stars=rating.stars,
        mark=rating.mark,
        color=rating.color,
        tier_label=rating.tier_label,
        overall_score=rating.overall_score,
        summary=rating.summary_line(),
        roll=_axis(rating.roll),
        value=_axis(rating.value),
        rarity=_axis(rating.rarity),
        demand=_axis(rating.demand),
        maxed_count=rating.maxed_count,
        substat_count=rating.substat_count,
        roll_avg=rating.roll_avg,
        class_fit=rating.class_fit,
        off_class=rating.off_class,
        axis_weights=rating.axis_weights,
        substats=[
            SubstatOut(
                stat=s.stat,
                label=s.label,
                value=s.value,
                min_value=s.min_value,
                max_value=s.max_value,
                roll_pct=s.roll_pct,
                quality_low=s.quality_low,
                quality_high=s.quality_high,
                display_steps=s.display_steps,
                is_maxed=s.is_maxed,
                weight=s.weight,
                roll_quality=s.roll_quality,
                stat_value=s.stat_value,
                stars=s.stars,
                roll_stars=s.roll_stars,
                value_stars=s.value_stars,
                mark=s.mark,
                odds=s.odds,
                odds_label=s.odds_label,
                relevant=s.relevant,
                note=s.note,
            )
            for s in rating.substats
        ],
        notes=rating.notes,
    )


def _axis(axis) -> AxisOut:
    return AxisOut(
        axis=axis.axis.value,
        label=axis.label,
        score=axis.score,
        stars=axis.stars,
        mark=axis.mark,
        confidence=axis.confidence,
        detail=axis.detail,
    )
