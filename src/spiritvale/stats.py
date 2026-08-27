"""Canonical substat (詞條) vocabulary.

The stat names below were harvested from the live SpiritVale catalog
(``/api/catalog`` -> ``statsPrimary`` / ``statsSecondary``), so the alias table
mirrors what the game actually prints.  ``lower_is_better`` matters a lot: some
substats roll toward a *smaller* number (``Mp Cost: -7 ~ -10``), which means the
game's own range has ``min > max`` and a naive comparison flags the wrong end as
"maxed".  That was bug 1.2.0 in the original C# mod; we encode direction instead.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class StatDef:
    key: str
    label: str
    lower_is_better: bool = False
    percent: bool = False


def _s(key: str, label: str, *, lower: bool = False, percent: bool = False) -> StatDef:
    return StatDef(key=key, label=label, lower_is_better=lower, percent=percent)


STAT_DEFS: tuple[StatDef, ...] = (
    # --- primary attributes -------------------------------------------------
    _s("str", "Str"),
    _s("agi", "Agi"),
    _s("vit", "Vit"),
    _s("int", "Int"),
    _s("dex", "Dex"),
    _s("luk", "Luk"),
    _s("all_stats", "All Stats"),
    # --- offence ------------------------------------------------------------
    _s("atk", "Atk"),
    _s("matk", "Matk"),
    _s("matk_per_str", "Matk per Str"),
    _s("crit", "Crit", percent=True),
    _s("crit_damage", "Crit Damage", percent=True),
    _s("total_crit_rate", "Total Critical Rate", percent=True),
    _s("double_attack", "Double Attack", percent=True),
    _s("def_pierce", "DefPierce", percent=True),
    _s("damage_melee", "Damage Melee", percent=True),
    _s("damage_ranged", "Damage Ranged", percent=True),
    _s("damage_magic", "Damage Magic", percent=True),
    _s("status_damage", "Status Damage", percent=True),
    _s("chain", "Chain"),
    _s("skill_chains", "SkillChains"),
    _s("splash", "Splash", percent=True),
    _s("skill_splash", "Skill Splash", percent=True),
    _s("skill_charges", "Skill charges"),
    _s("range", "Range"),
    _s("hit", "Hit"),
    _s("total_hit", "Total Hit"),
    _s("atk_spd", "Atk Spd", percent=True),
    _s("cast_spd", "Cast Spd", percent=True),
    # --- elemental / typed damage ------------------------------------------
    _s("fire_damage", "Fire Damage", percent=True),
    _s("water_damage", "Water Damage", percent=True),
    _s("wind_damage", "Wind Damage", percent=True),
    _s("earth_damage", "Earth Damage", percent=True),
    _s("shadow_damage", "Shadow Damage", percent=True),
    _s("holy_damage", "Holy Damage", percent=True),
    _s("undead_damage", "Undead Damage", percent=True),
    # --- defence / sustain --------------------------------------------------
    _s("hp", "Hp"),
    _s("mp", "Mp"),
    _s("def", "Def"),
    _s("mdef", "Mdef"),
    _s("block", "Block", percent=True),
    _s("flee", "Flee"),
    _s("perfect_dodge", "Perfect Dodge", percent=True),
    _s("all_resist", "All Resist", percent=True),
    _s("damage_from_magic", "Damage From Magic", percent=True, lower=True),
    _s("reflect_damage", "Reflect Damage", percent=True),
    _s("hp_regen", "Hp Regen"),
    _s("mp_regen", "Mp Regen"),
    _s("health_on_hit", "Health on hit"),
    _s("siphon_hp", "Siphon Hp", percent=True),
    _s("siphon_mp", "Siphon Mp", percent=True),
    _s("healing", "Healing", percent=True),
    _s("healing_received", "Healing Received", percent=True),
    _s("immune_to_knockback", "Immune to Knockback"),
    # --- potential-pool lines --------------------------------------------
    # These come from window.SV_DB.subpools rather than the catalog's rendered
    # stat strings, so they only show up on *rolled* substats.
    _s("atk_mult", "Atk %", percent=True),
    _s("matk_mult", "Matk %", percent=True),
    _s("hp_mult", "Hp %", percent=True),
    _s("mp_mult", "Mp %", percent=True),
    _s("leech", "Leech", percent=True),
    _s("cooldown_recovery", "Cooldown Recovery", percent=True),
    _s("cast_range", "Cast Range"),
    # --- utility ------------------------------------------------------------
    _s("mp_cost", "Mp Cost", percent=True, lower=True),
    _s("move_spd", "Move Spd", percent=True),
    _s("weight_limit", "Weight Limit"),
    _s("buff_duration", "BuffDuration", percent=True),
)

STAT_BY_KEY: dict[str, StatDef] = {d.key: d for d in STAT_DEFS}

#: Free-text spellings seen in the wild -> canonical key.
STAT_ALIASES: dict[str, str] = {
    "strength": "str",
    "agility": "agi",
    "vitality": "vit",
    "intelligence": "int",
    "dexterity": "dex",
    "luck": "luk",
    "allstats": "all_stats",
    "all_stat": "all_stats",
    "attack": "atk",
    "matk_": "matk",
    "m_atk": "matk",
    "magic_atk": "matk",
    "magic_attack": "matk",
    "defense": "def",
    "defence": "def",
    "m_def": "mdef",
    "magic_def": "mdef",
    "magic_defense": "mdef",
    "aspd": "atk_spd",
    "attack_speed": "atk_spd",
    "cspd": "cast_spd",
    "cast_speed": "cast_spd",
    "casting_speed": "cast_spd",
    "movement_speed": "move_spd",
    "move_speed": "move_spd",
    "movespd": "move_spd",
    "critical": "crit",
    "crit_rate": "crit",
    "critical_rate": "crit",
    "critical_damage": "crit_damage",
    "critdamage": "crit_damage",
    "def_pierce_": "def_pierce",
    "defpierce": "def_pierce",
    "armor_pierce": "def_pierce",
    "mpcost": "mp_cost",
    "mp_consumption": "mp_cost",
    "sp_cost": "mp_cost",
    "hpregen": "hp_regen",
    "mpregen": "mp_regen",
    "hp_recovery": "hp_regen",
    "mp_recovery": "mp_regen",
    "life_steal": "siphon_hp",
    "lifesteal": "siphon_hp",
    "hp_on_hit": "health_on_hit",
    "heal": "healing",
    "heal_power": "healing",
    "heal_received": "healing_received",
    "buff_duration_": "buff_duration",
    "buffduration": "buff_duration",
    "weightlimit": "weight_limit",
    "carry_weight": "weight_limit",
    "perfectdodge": "perfect_dodge",
    "resist": "all_resist",
    "all_resistance": "all_resist",
    "melee_damage": "damage_melee",
    "ranged_damage": "damage_ranged",
    "magic_damage": "damage_magic",
    "skillchains": "skill_chains",
    "skillsplash": "skill_splash",
    # internal keys as printed by the game / potential pools
    "atkmult": "atk_mult",
    "matkmult": "matk_mult",
    "hpmult": "hp_mult",
    "mpmult": "mp_mult",
    "atk_percent": "atk_mult",
    "matk_percent": "matk_mult",
    "hp_percent": "hp_mult",
    "mp_percent": "mp_mult",
    "damagemelee": "damage_melee",
    "damageranged": "damage_ranged",
    "damagemagic": "damage_magic",
    "damagefrommagic": "damage_from_magic",
    "doubleattack": "double_attack",
    "atkspd": "atk_spd",
    "castspd": "cast_spd",
    "cooldownrecovery": "cooldown_recovery",
    "cooldown": "cooldown_recovery",
    "castrange": "cast_range",
    "allresist": "all_resist",
    "statusdamage": "status_damage",
    "totalhit": "total_hit",
    "totalcriticalrate": "total_crit_rate",
    "siphonhp": "siphon_hp",
    "siphonmp": "siphon_mp",
    "healingreceived": "healing_received",
    "healthonhit": "health_on_hit",
    "reflectdamage": "reflect_damage",
    "skillcharges": "skill_charges",
    "immunetoknockback": "immune_to_knockback",
}

_NON_WORD = re.compile(r"[^a-z0-9]+")


def normalize_stat_key(raw: str) -> str:
    """Fold any spelling of a substat name into its canonical key.

    ``"Atk Spd"`` / ``"ASPD"`` / ``"atk_spd"`` / ``"Attack Speed:"`` all land on
    ``"atk_spd"``.  Unknown names are still normalised (lowercase snake_case) and
    returned as-is so the scorer degrades instead of throwing.
    """
    text = _NON_WORD.sub("_", (raw or "").strip().lower()).strip("_")
    if not text:
        return ""
    if text in STAT_BY_KEY:
        return text
    if text in STAT_ALIASES:
        return STAT_ALIASES[text]
    # "atk_spd_percent" / "hp_flat" -> drop trailing qualifiers
    for suffix in ("_percent", "_pct", "_flat", "_bonus", "_up"):
        if text.endswith(suffix):
            trimmed = text[: -len(suffix)]
            if trimmed in STAT_BY_KEY:
                return trimmed
            if trimmed in STAT_ALIASES:
                return STAT_ALIASES[trimmed]
    return text


def stat_def(key: str) -> StatDef:
    """Return the definition for a canonical key, synthesising one if unknown."""
    canonical = normalize_stat_key(key)
    known = STAT_BY_KEY.get(canonical)
    if known is not None:
        return known
    label = canonical.replace("_", " ").title() if canonical else "Unknown"
    return StatDef(key=canonical, label=label)


def is_known_stat(key: str) -> bool:
    return normalize_stat_key(key) in STAT_BY_KEY
