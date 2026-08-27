"""潛力池 — which substats an item can roll, and with what probability.

This is what turns rarity from an estimate into arithmetic.  The game does not
roll a substat uniformly out of one big list; it draws from the *pool* bound to
that item, and the pool is divided into groups:

* Line 1 is **always** one of the six main stats (Str/Vit/Agi/Dex/Int/Luk),
  never drawn from the pool.
* Each remaining line picks a group, then picks uniformly inside that group.

So a melee weapon has 4 groups; ``Crit`` sits in a 5-member group, giving
``1/4 x 1/5 = 5%`` per line — while ``Atk %`` sits in a 2-member group and lands
at ``12.5%``.  Wanting a specific line is *2.5x harder* than wanting another, and
no amount of looking at the rolled value tells you that.

Which pool an item uses is **not** its weapon type: kunai count as daggers but
draw from the ranged pool, scepter-type maces draw from the magic pool.  Picking
a weapon for the substats you want means checking the pool, not the icon.

Data source: ``window.SV_DB.subpools`` on https://spiritvale-zhtw.pages.dev/,
extracted to ``data/potential_pools.yaml`` by ``scripts/extract_pools.py``.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .config import PROJECT_ROOT
from .stats import normalize_stat_key

DEFAULT_POOLS_PATH = PROJECT_ROOT / "data" / "potential_pools.yaml"

#: The catalog and the pool table disagree on English names, because they were
#: written by different people from different sources.  Left is what
#: ``/api/catalog`` puts in ``equipmentType``; right is what the pool table calls
#: it.  Without this every 法杖 and every piece of armour silently failed to
#: resolve a pool, which quietly downgraded their rarity to the fallback model.
CATALOG_TYPE_ALIASES: dict[str, str] = {
    # weapons whose English names differ
    "Staff": "法杖",
    "Wand": "法杖",
    "Harp": "樂器",
    "Instrument": "樂器",
    "Gatling": "加特林機槍",
    "Gatling Gun": "加特林機槍",
    "Ranged": "弓",  # the catalog files bows (Longbow, Master Bow) under this
    "Bow": "弓",
    # armour: the catalog puts the SLOT in equipmentType, not in a slot field
    "Headgear": "頭飾",
    "Face": "臉部",
    "Utility": "輔助",  # back slot (Backpack, familiars); shares the 頭飾 pool
    "Chest": "胸甲",
    "Legwear": "腿部裝備",
    "Shoes": "鞋子",
    "Accessory": "飾品",
    "Shield": "盾牌",
}

#: Line 1 of every rolled item is one of these, uniformly.
MAIN_STATS: tuple[str, ...] = ("str", "vit", "agi", "dex", "int", "luk")
#: ...and it always rolls in 2~3, i.e. a cap of 3.
MAIN_STAT_CAP = 3.0

_RANGE_RE = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*~\s*([+-]?\d+(?:\.\d+)?)|([+-]?\d+(?:\.\d+)?)")


class PoolError(RuntimeError):
    """The pool table is missing or malformed."""


@dataclass(frozen=True, slots=True)
class PoolEntry:
    """One substat a pool can produce."""

    stat: str
    raw_key: str
    label_zh: str
    group: int
    within_group_probability: float
    min_value: float | None
    max_value: float | None
    percent: bool


@dataclass(frozen=True, slots=True)
class Pool:
    name_zh: str
    name_en: str
    group_count: int
    entries: tuple[PoolEntry, ...]

    @property
    def size(self) -> int:
        return len(self.entries)

    def entry_for(self, stat: str) -> PoolEntry | None:
        key = normalize_stat_key(stat)
        for entry in self.entries:
            if entry.stat == key:
                return entry
        return None

    def line_probability(self, stat: str) -> float | None:
        """P(one pool line turns out to be ``stat``).

        ``None`` when this pool cannot produce that substat at all — which is a
        much stronger statement than "unlikely", and worth surfacing differently.
        """
        entry = self.entry_for(stat)
        if entry is None:
            return None
        if self.group_count <= 0:
            return None
        return (1.0 / self.group_count) * entry.within_group_probability

    def group_members(self, group: int) -> tuple[PoolEntry, ...]:
        return tuple(e for e in self.entries if e.group == group)

    def rarest_line_probability(self) -> float | None:
        """P of the single hardest substat to draw from this pool.

        Used as the yardstick for "how close to the best possible roll is this",
        which is what keeps items with different line counts comparable.
        """
        probabilities = [
            p for p in (self.line_probability(e.stat) for e in self.entries) if p is not None
        ]
        return min(probabilities) if probabilities else None


@dataclass(frozen=True, slots=True)
class PoolTable:
    weapon_pools: dict[str, Pool]
    armor_pools: dict[str, Pool]
    weapon_type_to_pool: dict[str, str]
    armor_slot_to_pool: dict[str, str]
    #: item name (any of zh/en/internal) -> pool name, for the documented exceptions
    item_exceptions: dict[str, str] = field(default_factory=dict)
    source_path: Path | None = None

    @property
    def pools(self) -> dict[str, Pool]:
        return {**self.weapon_pools, **self.armor_pools}

    def get_pool(self, name: str | None) -> Pool | None:
        if not name:
            return None
        return self.pools.get(name)

    def pool_for(
        self,
        *,
        equipment_type: str | None = None,
        slot: str | None = None,
        item_name: str | None = None,
    ) -> Pool | None:
        """Resolve an item to its pool.

        Checks the documented per-item exceptions first, because that is the
        whole point: the exceptions are why the weapon type alone is not enough.
        """
        if item_name:
            override = self.item_exceptions.get(item_name.strip().lower())
            if override:
                return self.get_pool(override)
        for candidate in self._candidates(equipment_type):
            name = self.weapon_type_to_pool.get(candidate) or self.armor_slot_to_pool.get(candidate)
            if name:
                return self.get_pool(name)
        for candidate in self._candidates(slot):
            name = self.armor_slot_to_pool.get(candidate) or self.weapon_type_to_pool.get(candidate)
            if name:
                return self.get_pool(name)
        return None

    @staticmethod
    def _candidates(value: str | None) -> list[str]:
        """Spellings to try for one type/slot name, most specific first."""
        if not value:
            return []
        value = value.strip()
        out = [value, value.title()]
        alias = CATALOG_TYPE_ALIASES.get(value) or CATALOG_TYPE_ALIASES.get(value.title())
        if alias:
            out.insert(0, alias)
        return list(dict.fromkeys(out))


def _parse_range(text: str | None) -> tuple[float | None, float | None, bool]:
    """``"+7~10"`` -> ``(7, 10, False)``; ``"+3~5%"`` -> ``(3, 5, True)``."""
    if not text:
        return None, None, False
    percent = "%" in text
    match = _RANGE_RE.search(text)
    if match is None:
        return None, None, percent
    if match.group(1) is not None:
        return float(match.group(1)), float(match.group(2)), percent
    single = float(match.group(3))
    return single, single, percent


def _build_pool(name: str, block: dict) -> Pool:
    entries: list[PoolEntry] = []
    for raw in block.get("substats") or []:
        raw_key = str(raw.get("key") or raw.get("zh") or "")
        stat = normalize_stat_key(raw_key)
        if not stat:
            continue
        low, high, percent = _parse_range(raw.get("value_range"))
        entries.append(
            PoolEntry(
                stat=stat,
                raw_key=raw_key,
                label_zh=str(raw.get("displayed_as") or raw.get("zh") or raw_key),
                group=int(raw.get("group") or 0),
                within_group_probability=float(raw.get("within_group_probability_pct") or 0.0) / 100.0,
                min_value=low,
                max_value=high,
                percent=percent,
            )
        )
    groups = {e.group for e in entries if e.group}
    return Pool(
        name_zh=str(block.get("zh") or name),
        name_en=str(block.get("en") or name),
        group_count=int(block.get("group_count") or len(groups) or 1),
        entries=tuple(entries),
    )


def _mapping_from(block: dict | None) -> dict[str, str]:
    """Flatten a ``{zh: {en, primary_pool, ...}}`` mapping to ``{name: pool}``.

    Both the Chinese and English names are registered as keys, so ``"Dagger"``
    and ``"\u5315\u9996"`` resolve the same way.
    """
    out: dict[str, str] = {}
    for name, value in (block or {}).items():
        if isinstance(value, dict):
            pool_name = value.get("primary_pool") or value.get("pool")
            english = value.get("en")
        else:
            pool_name, english = value, None
        if not pool_name or pool_name == "(no pool field)":
            continue
        out[str(name)] = str(pool_name)
        if english:
            out[str(english)] = str(pool_name)
    return out


def load_pool_table(path: Path | str | None = None) -> PoolTable:
    resolved = Path(path or DEFAULT_POOLS_PATH)
    if not resolved.exists():
        raise PoolError(f"potential pool table not found: {resolved}")

    doc = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    weapon_pools = {name: _build_pool(name, block) for name, block in (doc.get("weapon_pools") or {}).items()}
    armor_pools = {name: _build_pool(name, block) for name, block in (doc.get("armor_pools") or {}).items()}
    if not weapon_pools and not armor_pools:
        raise PoolError(f"{resolved} defines no pools")

    # Each mapping row is keyed by the Chinese type/slot name and carries the
    # English name plus a per-pool item count; ``primary_pool`` is the majority
    # binding.  Register both spellings so callers can use either.
    weapon_type_to_pool = _mapping_from(doc.get("weapon_type_to_pool"))
    armor_slot_to_pool = _mapping_from(doc.get("armor_slot_to_pool"))

    # Per-item deviations are the reason type alone is not enough: kunai are
    # daggers that draw from the ranged pool, scepter maces from the magic pool.
    item_exceptions: dict[str, str] = {}
    for block in (doc.get("weapon_pool_exceptions") or {}).values():
        if not isinstance(block, dict):
            continue
        pool_name = block.get("deviating_pool") or block.get("pool")
        if not pool_name:
            continue
        for item in block.get("items") or []:
            names = (
                [item.get("c"), item.get("e"), item.get("i")]
                if isinstance(item, dict)
                else [item]
            )
            for name in names:
                if name:
                    item_exceptions[str(name).strip().lower()] = str(pool_name)

    return PoolTable(
        weapon_pools=weapon_pools,
        armor_pools=armor_pools,
        weapon_type_to_pool=weapon_type_to_pool,
        armor_slot_to_pool=armor_slot_to_pool,
        item_exceptions=item_exceptions,
        source_path=resolved,
    )


_lock = threading.Lock()
_cached: PoolTable | None = None


def get_pool_table() -> PoolTable | None:
    """Cached pool table, or ``None`` when the data file is absent.

    Absence is tolerated on purpose: the rarity axis degrades to the value-only
    model rather than the server refusing to start.
    """
    global _cached
    if _cached is None:
        with _lock:
            if _cached is None:
                try:
                    _cached = load_pool_table()
                except PoolError:
                    return None
    return _cached


def reload_pool_table(path: Path | str | None = None) -> PoolTable:
    global _cached
    with _lock:
        _cached = load_pool_table(path)
    return _cached


def main_stat_probability(stat: str) -> float | None:
    """P(line 1 is this main stat) — a flat 1/6, or ``None`` if not a main stat."""
    return 1.0 / len(MAIN_STATS) if normalize_stat_key(stat) in MAIN_STATS else None
