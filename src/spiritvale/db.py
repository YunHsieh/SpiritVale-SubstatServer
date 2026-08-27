"""SQLAlchemy models + session handling.

SQLite by default so the whole thing runs with no infrastructure; point
``SVSUB_DATABASE_URL`` at Postgres and nothing else changes.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
    sessionmaker,
)

from .config import get_settings


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Item(Base):
    """A catalog entry, mirrored from ``/api/catalog``."""

    __tablename__ = "items"
    __table_args__ = (UniqueConstraint("kind", "name", name="uq_items_kind_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    name: Mapped[str] = mapped_column(String(160), index=True)
    slug: Mapped[str | None] = mapped_column(String(160), index=True)
    icon: Mapped[str | None] = mapped_column(String(160))
    equipment_type: Mapped[str | None] = mapped_column(String(64), index=True)
    is_boss: Mapped[bool] = mapped_column(Boolean, default=False)
    slots: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    #: best drop chance across all sources, in percent
    best_drop_chance: Mapped[float | None] = mapped_column(Float)
    craft_only: Mapped[bool] = mapped_column(Boolean, default=False)
    stats_primary: Mapped[list[Any]] = mapped_column(JSON, default=list)
    stats_secondary: Mapped[list[Any]] = mapped_column(JSON, default=list)
    stats_full_set: Mapped[list[Any]] = mapped_column(JSON, default=list)
    parsed_stats: Mapped[list[Any]] = mapped_column(JSON, default=list)
    raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PriceSnapshot(Base):
    """One vending-stall listing observed at a point in time."""

    __tablename__ = "price_snapshots"
    __table_args__ = (
        Index("ix_price_snapshots_item_time", "item_name", "kind", "observed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    item_name: Mapped[str] = mapped_column(String(160), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    price: Mapped[int] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer, default=1)
    refine: Mapped[int] = mapped_column(Integer, default=0)
    shop: Mapped[str | None] = mapped_column(String(160))
    character_name: Mapped[str | None] = mapped_column(String(160))
    map_name: Mapped[str | None] = mapped_column(String(120))
    server: Mapped[str | None] = mapped_column(String(64), index=True)
    source: Mapped[str] = mapped_column(String(32), default="vending")
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class PricePoint(Base):
    """An upstream price-history row (hourly sample or daily low)."""

    __tablename__ = "price_points"
    __table_args__ = (
        UniqueConstraint("item_name", "kind", "period", "sampled_at", name="uq_price_point"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    item_name: Mapped[str] = mapped_column(String(160), index=True)
    kind: Mapped[str] = mapped_column(String(32), index=True)
    period: Mapped[str] = mapped_column(String(16))
    lowest_price: Mapped[int] = mapped_column(Integer)
    listing_count: Mapped[int] = mapped_column(Integer, default=0)
    sampled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Gear(Base):
    """A recorded piece of gear / card / gem, with its rating cached."""

    __tablename__ = "gear"
    __table_args__ = (Index("ix_gear_owner_class", "owner", "class_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    external_id: Mapped[str | None] = mapped_column(String(120), index=True, unique=True)
    owner: Mapped[str | None] = mapped_column(String(120), index=True)
    class_name: Mapped[str | None] = mapped_column(String(48), index=True)
    kind: Mapped[str] = mapped_column(String(32), default="equipment", index=True)
    item_name: Mapped[str] = mapped_column(String(160), index=True)
    refine: Mapped[int] = mapped_column(Integer, default=0)
    mode: Mapped[str] = mapped_column(String(16), default="display")
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)

    # --- cached rating (recomputed on write, and on demand) ---------------
    stars: Mapped[int] = mapped_column(Integer, default=0, index=True)
    overall_score: Mapped[float] = mapped_column(Float, default=0.0, index=True)
    roll_score: Mapped[float | None] = mapped_column(Float)
    value_score: Mapped[float | None] = mapped_column(Float)
    rarity_score: Mapped[float | None] = mapped_column(Float)
    demand_score: Mapped[float | None] = mapped_column(Float)
    roll_stars: Mapped[int | None] = mapped_column(Integer)
    value_stars: Mapped[int | None] = mapped_column(Integer)
    rarity_stars: Mapped[int | None] = mapped_column(Integer)
    demand_stars: Mapped[int | None] = mapped_column(Integer)
    maxed_count: Mapped[int] = mapped_column(Integer, default=0)
    substat_count: Mapped[int] = mapped_column(Integer, default=0)
    roll_avg: Mapped[float | None] = mapped_column(Float)
    class_fit: Mapped[float] = mapped_column(Float, default=0.0)
    rating_json: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    substats: Mapped[list[Substat]] = relationship(
        back_populates="gear", cascade="all, delete-orphan", lazy="selectin"
    )


class Substat(Base):
    """One rolled (or fixed) line belonging to a :class:`Gear`."""

    __tablename__ = "substats"

    id: Mapped[int] = mapped_column(primary_key=True)
    gear_id: Mapped[int] = mapped_column(ForeignKey("gear.id", ondelete="CASCADE"), index=True)
    stat: Mapped[str] = mapped_column(String(48), index=True)
    label: Mapped[str] = mapped_column(String(64))
    value: Mapped[float | None] = mapped_column(Float)
    min_value: Mapped[float | None] = mapped_column(Float)
    max_value: Mapped[float | None] = mapped_column(Float)
    roll_pct: Mapped[float | None] = mapped_column(Float)
    is_maxed: Mapped[bool] = mapped_column(Boolean, default=False)
    weight: Mapped[float] = mapped_column(Float, default=0.0)
    roll_quality: Mapped[float] = mapped_column(Float, default=0.0)
    stat_value: Mapped[float] = mapped_column(Float, default=0.0)
    stars: Mapped[int] = mapped_column(Integer, default=0)
    roll_stars: Mapped[int] = mapped_column(Integer, default=0)
    value_stars: Mapped[int] = mapped_column(Integer, default=0)
    odds: Mapped[float | None] = mapped_column(Float)

    gear: Mapped[Gear] = relationship(back_populates="substats")


class SyncRun(Base):
    """Audit trail for catalog syncs and price polls."""

    __tablename__ = "sync_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    job: Mapped[str] = mapped_column(String(48), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    records: Mapped[int] = mapped_column(Integer, default=0)
    message: Mapped[str | None] = mapped_column(Text)


_engine = None
_SessionFactory: sessionmaker[Session] | None = None


def get_engine():
    global _engine
    if _engine is None:
        settings = get_settings()
        path = settings.sqlite_path
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
        _engine = create_engine(
            settings.database_url,
            future=True,
            pool_pre_ping=True,
            connect_args={"check_same_thread": False} if path is not None else {},
        )
    return _engine


def get_session_factory() -> sessionmaker[Session]:
    global _SessionFactory
    if _SessionFactory is None:
        _SessionFactory = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    return _SessionFactory


def init_db() -> None:
    Base.metadata.create_all(get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope: commits on success, rolls back on error."""
    session = get_session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_engine() -> None:
    """Drop cached engine/session factory — used by tests after changing the URL."""
    global _engine, _SessionFactory
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionFactory = None
