"""職業 (class) definitions and the class × substat weight table.

A weight answers one question: *how much does this substat matter to this
class?*  ``1.0`` is a core stat, ``0.0`` is dead weight (a maxed roll earns no
stars), ``>1.3`` is a jackpot line.  Weights resolve through three layers so the
YAML stays short:

    shared  ->  inherits chain (e.g. Wizard -> Mage)  ->  the class's own block
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .config import get_settings
from .stats import normalize_stat_key

MIN_WEIGHT = 0.0
MAX_WEIGHT = 2.0


class ClassTableError(RuntimeError):
    """Raised when the weight YAML is malformed or references an unknown parent."""


@dataclass(frozen=True, slots=True)
class ClassProfile:
    name: str
    role: str
    base_class: str
    is_advanced: bool
    weights: dict[str, float] = field(default_factory=dict)

    def weight(self, stat_key: str, default: float) -> float:
        return self.weights.get(normalize_stat_key(stat_key), default)


@dataclass(frozen=True, slots=True)
class ClassTable:
    version: int
    default_weight: float
    #: full-credit weight when measuring how well an item fits a class
    reference_weight: float
    #: full-credit weight when starring a *single* substat
    star_reference_weight: float
    #: class_fit at or above this counts as "this class's gear" (no penalty)
    fit_target: float
    profiles: dict[str, ClassProfile]
    source_path: Path | None = None

    # -- lookup ------------------------------------------------------------
    def get(self, class_name: str | None) -> ClassProfile | None:
        if not class_name:
            return None
        return self.profiles.get(_canon_class(class_name))

    def require(self, class_name: str) -> ClassProfile:
        profile = self.get(class_name)
        if profile is None:
            known = ", ".join(sorted(self.profiles))
            raise KeyError(f"unknown class {class_name!r}; known classes: {known}")
        return profile

    def weight_for(self, class_name: str | None, stat_key: str) -> float:
        """Weight of ``stat_key`` for ``class_name``.

        With no class given every substat weighs the same (1.0), which reproduces
        the original mod's class-agnostic behaviour.
        """
        profile = self.get(class_name)
        if profile is None:
            return 1.0
        return profile.weight(stat_key, self.default_weight)

    @property
    def class_names(self) -> list[str]:
        return sorted(self.profiles)


def _canon_class(name: str) -> str:
    return (name or "").strip().replace("_", " ").title().replace(" ", "")


def _clamp_weight(value: object, *, where: str) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ClassTableError(f"{where}: weight {value!r} is not a number") from exc
    return max(MIN_WEIGHT, min(MAX_WEIGHT, number))


def _normalize_block(raw: dict | None, *, where: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for stat, value in (raw or {}).items():
        key = normalize_stat_key(str(stat))
        if not key:
            continue
        out[key] = _clamp_weight(value, where=f"{where}.{stat}")
    return out


def load_class_table(path: Path | str | None = None) -> ClassTable:
    """Parse the YAML weight table, resolving ``shared`` and ``inherits``."""
    settings = get_settings()
    resolved = Path(path or settings.class_weights_path)
    if not resolved.exists():
        raise ClassTableError(f"class weight table not found: {resolved}")

    doc = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
    shared = _normalize_block(doc.get("shared"), where="shared")
    default_weight = _clamp_weight(doc.get("default_weight", 0.25), where="default_weight")
    reference_weight = _clamp_weight(doc.get("reference_weight", 1.5), where="reference_weight")
    star_reference_weight = _clamp_weight(
        doc.get("star_reference_weight", 1.2), where="star_reference_weight"
    )
    fit_target = float(doc.get("fit_target", 0.60))
    if reference_weight <= 0 or star_reference_weight <= 0:
        raise ClassTableError("reference_weight and star_reference_weight must be > 0")
    if not 0.0 < fit_target <= 1.0:
        raise ClassTableError("fit_target must be in (0, 1]")

    advanced: dict[str, str] = {
        _canon_class(k): _canon_class(v) for k, v in (doc.get("advanced_classes") or {}).items()
    }
    raw_classes: dict[str, dict] = {
        _canon_class(k): (v or {}) for k, v in (doc.get("classes") or {}).items()
    }
    if not raw_classes:
        raise ClassTableError("class weight table defines no classes")

    resolved_weights: dict[str, dict[str, float]] = {}

    def resolve(name: str, seen: tuple[str, ...] = ()) -> dict[str, float]:
        if name in resolved_weights:
            return resolved_weights[name]
        if name in seen:
            raise ClassTableError(f"circular inherits chain: {' -> '.join((*seen, name))}")
        block = raw_classes.get(name)
        if block is None:
            raise ClassTableError(f"class {name!r} inherits from a class that is not defined")
        parent = block.get("inherits")
        merged = dict(shared)
        if parent:
            merged.update(resolve(_canon_class(str(parent)), (*seen, name)))
        merged.update(_normalize_block(block.get("weights"), where=f"classes.{name}.weights"))
        resolved_weights[name] = merged
        return merged

    profiles: dict[str, ClassProfile] = {}
    for name, block in raw_classes.items():
        weights = resolve(name)
        parent = _canon_class(str(block.get("inherits"))) if block.get("inherits") else None
        base = advanced.get(name) or parent or name
        profiles[name] = ClassProfile(
            name=name,
            role=str(block.get("role") or "unspecified"),
            base_class=base,
            is_advanced=name in advanced or bool(parent),
            weights=weights,
        )

    return ClassTable(
        version=int(doc.get("version", 1)),
        default_weight=default_weight,
        reference_weight=reference_weight,
        star_reference_weight=star_reference_weight,
        fit_target=fit_target,
        profiles=profiles,
        source_path=resolved,
    )


_cache_lock = threading.Lock()
_cached_table: ClassTable | None = None


def get_class_table() -> ClassTable:
    """Process-wide cached table.  Call :func:`reload_class_table` after editing."""
    global _cached_table
    if _cached_table is None:
        with _cache_lock:
            if _cached_table is None:
                _cached_table = load_class_table()
    return _cached_table


def reload_class_table(path: Path | str | None = None) -> ClassTable:
    global _cached_table
    with _cache_lock:
        _cached_table = load_class_table(path)
    return _cached_table
