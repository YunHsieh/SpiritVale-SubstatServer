"""Pydantic request/response models for the HTTP API."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

ItemKind = Literal["equipment", "artifacts", "cards", "gems", "consumables", "materials"]
Mode = Literal["display", "roll", "blend"]


class SubstatIn(BaseModel):
    """One line off an item.

    Give ``max_value`` and let the server derive the floor (``min = max x 2/3``,
    the game's own formula), or give an explicit ``min_value``/``max_value`` pair,
    or give ``roll`` directly if you read the internal percentile.
    """

    model_config = ConfigDict(populate_by_name=True)

    stat: str = Field(description="Stat name in any spelling, e.g. 'Atk Spd', 'ASPD', 'atk_spd'")
    value: float | None = Field(default=None, description="The number the game prints")
    min_value: float | None = Field(default=None, alias="min")
    max_value: float | None = Field(default=None, alias="max")
    roll: float | None = Field(default=None, ge=0, le=100, description="Internal 0~100 percentile")

    @model_validator(mode="after")
    def _needs_something(self) -> SubstatIn:
        if self.value is None and self.roll is None:
            raise ValueError(f"substat {self.stat!r} needs at least one of: value, roll")
        return self


class MarketIn(BaseModel):
    """Optional market context; omit and the demand axis reports 'unknown'."""

    price: float | None = None
    listing_count: int | None = None
    category_median_price: float | None = None
    category_median_listings: float | None = None
    change_30d_pct: float | None = None
    active_samples: int | None = None
    total_samples: int | None = None


class RateRequest(BaseModel):
    substats: list[SubstatIn] = Field(default_factory=list)
    item_name: str = ""
    kind: ItemKind = "equipment"
    equipment_type: str | None = Field(default=None, description="Sword, Dagger, Staff, ...")
    slot: str | None = Field(default=None, description="Armour slot: 頭飾 / 胸甲 / 飾品 / 鞋子 ...")
    class_name: str | None = Field(default=None, description="職業; omit for a class-agnostic rating")
    refine: int = Field(default=0, ge=0, le=10)
    mode: Mode | None = None
    drop_chance_pct: float | None = None
    is_boss_drop: bool = False
    craft_only: bool = False
    market: MarketIn | None = None
    #: look the item up in the local catalog + price tables to fill the blanks
    use_local_data: bool = True


class SubstatOut(BaseModel):
    stat: str
    label: str
    value: float | None
    min_value: float | None
    max_value: float | None
    roll_pct: float | None
    quality_low: float | None
    quality_high: float | None
    display_steps: int | None
    is_maxed: bool
    weight: float
    roll_quality: float
    stat_value: float
    stars: int
    roll_stars: int
    value_stars: int
    mark: str
    odds: float
    odds_label: str
    relevant: bool
    note: str | None = None


class AxisOut(BaseModel):
    axis: str
    label: str
    score: float | None
    stars: int | None
    mark: str
    confidence: str
    detail: dict[str, Any] = Field(default_factory=dict)


class RatingOut(BaseModel):
    item_name: str
    kind: str
    class_name: str | None
    mode: str
    stars: int
    mark: str
    color: str
    tier_label: str
    overall_score: float
    summary: str
    roll: AxisOut
    value: AxisOut
    rarity: AxisOut
    demand: AxisOut
    maxed_count: int
    substat_count: int
    roll_avg: float | None
    class_fit: float
    off_class: bool
    axis_weights: dict[str, float]
    substats: list[SubstatOut]
    notes: list[str]


class ClassRatingOut(BaseModel):
    class_name: str
    stars: int
    mark: str
    overall_score: float
    value_score: float | None
    class_fit: float


class GearCreate(RateRequest):
    owner: str | None = None
    external_id: str | None = Field(default=None, description="Your own id; makes writes idempotent")
    note: str | None = None


class GearOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    external_id: str | None
    owner: str | None
    class_name: str | None
    kind: str
    item_name: str
    refine: int
    mode: str
    note: str | None
    created_at: datetime
    stars: int
    overall_score: float
    roll_score: float | None
    value_score: float | None
    rarity_score: float | None
    demand_score: float | None
    roll_stars: int | None
    value_stars: int | None
    rarity_stars: int | None
    demand_stars: int | None
    maxed_count: int
    substat_count: int
    roll_avg: float | None
    class_fit: float


class GearDetail(GearOut):
    rating: RatingOut | None = None


class RerollRequest(BaseModel):
    equipment_type: str | None = None
    kind: ItemKind = "equipment"
    current_substats: int = Field(ge=0, le=6)
    wrong_type_lines: int = Field(default=0, ge=0, le=6)
    low_value_lines: int = Field(default=0, ge=0, le=6)
    target_substats: int | None = Field(default=None, ge=0, le=6)
    potential_remaining: float | None = Field(default=None, ge=0)


class RerollOut(BaseModel):
    feasible: bool
    potential_spent: float
    gold: int
    remaining_potential: float
    steps: list[dict[str, Any]]
    summary: str
    notes: list[str]


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    kind: str
    name: str
    slug: str | None
    equipment_type: str | None
    is_boss: bool
    slots: int | None
    description: str | None
    best_drop_chance: float | None
    craft_only: bool
    updated_at: datetime


class ItemDetail(ItemOut):
    stats_primary: list[Any]
    stats_secondary: list[Any]
    parsed_stats: list[Any]


class PriceListing(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    price: int
    count: int
    refine: int
    shop: str | None
    character_name: str | None
    map_name: str | None
    server: str | None
    observed_at: datetime


class PriceHistoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    period: str
    lowest_price: int
    listing_count: int
    sampled_at: datetime


class PricesOut(BaseModel):
    item_name: str
    kind: str
    listings: list[PriceListing]
    history: list[PriceHistoryOut]
    lowest_price: int | None
    listing_count: int
    demand: AxisOut | None
    source_note: str


class ObservedPriceIn(BaseModel):
    """A price you saw yourself, in the in-game 交易所 or at a stall.

    This is the only way to get real numbers while every public feed is empty.
    ``observed_at`` defaults to now; pass it when back-filling older sightings.
    """

    item_name: str = Field(min_length=1)
    kind: ItemKind = "equipment"
    price: int = Field(gt=0, le=1_000_000_000)
    count: int = Field(default=1, ge=1)
    refine: int = Field(default=0, ge=0, le=10)
    shop: str | None = None
    character_name: str | None = None
    map_name: str | None = None
    server: str | None = None
    observed_at: datetime | None = None


class PriceIngestOut(BaseModel):
    accepted: int
    skipped: int
    items_touched: list[str]
    notes: list[str] = Field(default_factory=list)


class SyncOut(BaseModel):
    job: str
    ok: bool
    records: int
    message: str


class HealthOut(BaseModel):
    status: str
    version: str
    database: str
    items: int
    gear: int
    price_snapshots: int
    classes: int
    class_table_version: int
