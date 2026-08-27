#!/usr/bin/env python3
# ruff: noqa: E501
#   DERIVED_FORMULAS / MANUAL_REASONS quote game_mechanics.yaml verbatim, and ruff
#   counts full-width CJK as two columns, so those quotes cannot fit in 110 without
#   being broken mid-formula.  A formula you have to reassemble from three string
#   literals is a formula nobody will audit, so the quotes stay on one line.
# ---------------------------------------------------------------------------
# derive_weights.py — build data/class_weights_derived.yaml from the game's own
#                     stat-scaling formulas instead of from taste.
# ---------------------------------------------------------------------------
"""Derive 職業 × 詞條 weights by *differentiating the game's formulas*.

WHY THIS EXISTS
---------------
``data/class_weights.yaml`` is hand-tuned: somebody decided a Warrior wants
``str: 1.50`` and a Wizard wants ``matk: 1.60``.  Those numbers encode intuition
about roles, not the arithmetic the game actually runs.  This script replaces the
intuition with a measurement: for a concrete level-100 character of each class we
evaluate the real damage/EHP/healing pipeline at its baseline, evaluate it again
with one substat line added, and read off how much the objective moved.

Everything the pipeline does comes out of ``data/game_mechanics.yaml`` (85
formulas scraped from the zh-TW reference site) — quoted inline next to each
implementation so a reader can audit the translation.

HOW A WEIGHT IS COMPUTED
------------------------
1. **Baselines.**  Each class gets an *archetype*: level 100, a stat spread, and
   a plausible mid-game gear block.  This is the load-bearing assumption of the
   whole exercise — marginal value is a derivative, so it only means anything
   *at a point*.  A Shinobi sitting at 迴避 272 gets almost nothing from another
   Flee line; a Warrior at 迴避 160 is already capped out of the mechanic
   entirely.  Same formula, opposite answers, because the baselines differ.

2. **Objectives.**  A "marginal value" needs one scalar to be marginal *in*.  We
   model four, and blend them per class (``Archetype.mix``):

   * ``offense``  — expected damage per second through the full ``damage_flow``
     pipeline, averaged over an encounter mix (ordinary mob + evasive boss).
   * ``survival`` — time-to-die = 最大生命 ÷ (incoming DPS − recovery).
   * ``healing``  — healing thrown per second (治療量 × casts/sec).

   A pure single-objective model would price ``def`` at exactly 0.0 for every DPS
   class, which is obviously wrong, so every archetype carries some survival
   weight and tanks carry some offense weight.

3. **Finite differences.**  ``marginal = O(baseline + h·line) / O(baseline) − 1``.
   No hand-algebra: the pipeline is evaluated twice and divided.  The step ``h``
   is *one typical line* of that substat rather than a single point, for two
   reasons:

   * The formulas are riddled with ⌊x÷2⌋, ⌊x÷3⌋, ⌊x÷5⌋, ⌊x÷10⌋, ⌊x÷30⌋ and
     ``round(...)``.  A +1 step either lands on a floor boundary or misses it,
     so a per-point difference is pure quantisation noise.  Stepping a whole line
     and dividing by its size averages the staircase into its slope.
   * ``scoring.py`` multiplies the weight by a **0~1 roll fraction**
     (``stat_value = weight / star_reference_weight``), so a weight prices *one
     maxed line*, not one point.  Comparing "+1 Atk" against "+1% Damage Magic"
     per point would misrank by an order of magnitude; comparing "+35 Atk"
     against "+10% Damage Magic" — the sizes those lines actually roll at — is
     the comparison the scorer needs.  Per-point marginals are still reported in
     ``derivation_notes`` for transparency.

   Line sizes come from ``LINE_SIZE`` below: measured out of the 952-item catalog
   in ``data/spiritvale.db`` where the game gives us samples, assumed otherwise.

4. **Normalisation.**  Per class: ``weight = 1.5 × (m / m_best) ** GAMMA``,
   clamped to [0.0, 2.0].  ``GAMMA = 0.5`` compresses the ranking, because the
   raw marginals span two orders of magnitude (a Double Attack line is worth
   ~40× an Hp line in raw DPS terms) while the target band is 0.0~2.0 and
   ``scoring.py`` divides the weight *sum* by ``len × reference_weight`` for
   ``class_fit``.  Uncompressed, every stat but the top three would round to 0.0
   and ``class_fit`` would collapse to "nothing fits anything".  This is the one
   step that is a presentation choice rather than a formula; it is monotone, so
   it never reorders anything.

5. **Gaps.**  Substats the formulas genuinely do not price (carry weight, buff
   duration, move speed, elemental %, AoE lines, anything MP-gated) keep their
   hand-tuned value and are tagged ``source: manual`` in ``derivation_notes``.

Usage:
    .venv/bin/python scripts/derive_weights.py [OUTPUT_YAML]
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from spiritvale.classes import load_class_table  # noqa: E402
from spiritvale.stats import STAT_BY_KEY, STAT_DEFS  # noqa: E402

HAND_TABLE_PATH = ROOT / "data" / "class_weights.yaml"
DEFAULT_OUTPUT = ROOT / "data" / "class_weights_derived.yaml"
MECHANICS_PATH = ROOT / "data" / "game_mechanics.yaml"
GENERATED_AT = "2026-08-27"

# 0.0 ~ 2.0 band and the "best stat lands here" target, matching class_weights.yaml.
WEIGHT_MIN, WEIGHT_MAX = 0.0, 2.0
BEST_STAT_WEIGHT = 1.5
#: See step 4 in the module docstring.  1.0 = raw proportional, 0.5 = sqrt.
#: 0.55 is the point where a Knight's `def` (worth 1/14th of its `block` in raw
#: time-to-die) still reads as 0.3 rather than rounding to 0.0, without a Wizard's
#: incidental lines climbing past its real ones.
GAMMA = 0.55
#: `fit_target` is recomputed from the derived weights instead of inherited from
#: class_weights.yaml: these weights average lower than the hand-tuned ones, so
#: the old 0.60 would have marked genuinely on-class gear as off-class.  We set it
#: to this fraction of what a perfectly on-class 4-line item scores.
FIT_TARGET_HEADROOM = 0.80


# ===========================================================================
# SECTION 1 — the formulas
#
# Each function is a direct transcription of one entry in game_mechanics.yaml.
# The 'math:' line from that file is quoted verbatim above the implementation so
# the translation can be checked by eye.
# ===========================================================================


def fdiv(x: float, d: int) -> int:
    """``⌊x ÷ d⌋`` — the game floors, it does not round (「⌊ ⌋ = 無條件捨去小數」)."""
    return math.floor(x / d)


# 物理攻擊力: 攻擊力 ≈ ( ⌊力量 ÷ 5⌋ + ⌊幸運 ÷ 5⌋ + 武器攻擊 ) × 約 1.5
#             note: 遠程武器改吃「靈巧」
PHYS_ATK_FACTOR = 1.5

# 魔法攻擊力: 魔攻 ≈ 智力 + ⌊靈巧 ÷ 5⌋ + ⌊幸運 ÷ 5⌋ + 武器魔攻
#
# ASSUMPTION (matk_per_str): the catalog prints this line as "Matk per Str: +1"
# with no scaling stated anywhere in game_mechanics.yaml.  We read it through the
# 屬性縮放（每10點） convention ("+X% 每 10 點某屬性") as +1 魔攻 per 10 力量.
MATK_PER_STR_DIVISOR = 10.0

# 暴擊率: 暴擊率% = round( (暴擊屬性 + ⌊幸運÷3⌋ + ⌊幸運÷10⌋) × (1 + 暴擊加成%÷100) )
#         -> 暴擊屬性 = `crit`, 暴擊加成% = `total_crit_rate` ("Total Critical Rate")
CRIT_RATE_CAP = 100.0

# 暴擊傷害: 暴擊傷害% = 120 + 暴擊傷害屬性 + ⌊幸運 ÷ 5⌋
CRIT_DAMAGE_BASE = 120.0

# 命中值: 命中值 = round( (⌊靈巧÷2⌋ + 命中屬性 + 100) × (1 + 命中加成%÷100) )
#         -> 命中屬性 = `hit`, 命中加成% = `total_hit` ("Total Hit")
# 迴避值: 迴避值 = round( (⌊敏捷÷2⌋ + 迴避屬性 + 100) × (1 + 迴避加成%÷100) )
#         -> 迴避屬性 = `flee`; nothing in STAT_DEFS maps to 迴避加成%, so it stays 0
HIT_FLEE_BASE = 100.0

# 命中率: 命中率% = 100 + 命中 − 對方迴避 （最低 5%、最高 100%）
HIT_RATE_FLOOR, HIT_RATE_CEIL = 5.0, 100.0

# 攻速上限: 攻速上限 = min( 185 + 攻速上限加值 + ⌊敏捷÷30⌋ , 193 )
ASPD_SOFT_CAP, ASPD_HARD_CAP = 185.0, 193.0
# 攻擊間隔（秒）: 攻擊間隔 = (200 − 攻速) ÷ 50
ASPD_INTERVAL_CONST, ASPD_INTERVAL_DIV = 200.0, 50.0

# 施法速度: 施法時間 ≈ 基礎時間 ÷ (1 + 施法速度/100)；總縮減上限 90%
CAST_TIME_FLOOR_FRACTION = 0.10

# 冷卻恢復: 實際等待 = 冷卻時間 ÷ (1 + 冷卻恢復%÷100)
# 同一招的最短間隔 0.3 秒 / 技能冷卻時間 ...（最低 0.3 秒）
COOLDOWN_FLOOR_SECONDS = 0.3

# 最大生命: ( (1 + 體力/100) × (職業每級HP成長 + 等級×10 + 200) + 生命屬性 ) × (1 + 生命%加成/100)
HP_PER_LEVEL, HP_BASE = 10.0, 200.0
# 最大魔力: ( (1 + 智力/100) × (等級×5 + 45) + 魔力屬性 ) × (1 + 魔力%加成/100)
MP_PER_LEVEL, MP_BASE = 5.0, 45.0

# 固定防禦: (⌊基礎值÷2⌋ + 體力 + ⌊敏捷÷5⌋ + ⌊體力÷5⌋ + 固定防禦屬性) × (1 + 防禦%加成÷100)
FLAT_DEF_BASE_VALUE = 100.0

# 格擋率: 格擋率% = 格擋 + 盾牌格擋 （最高 75%）
BLOCK_CAP = 75.0
# ASSUMPTION: 「擋下可大幅減傷」 — the file states the *rate* but never the size of
# the reduction, so a blocked hit is modelled as taking 40% less damage.
BLOCK_MITIGATION = 0.40

# 完美迴避: 完美迴避% = 完美迴避屬性值 （上限 100%）
PERFECT_DODGE_CAP = 100.0
# 元素抗性上限: 單一元素抗性最多抵 75%
RESIST_CAP = 75.0

# 生命吸取（吸血）: 回復HP = 造成傷害 × 吸血% ÷ 100 × 0.2 × 治療加成
#   治療加成 = max(0, 1 + 受到治療% ÷ 100)
#   「裝備上的吸血%，只有『近戰』和『遠程』的攻擊吃得到，法術吃不到」
LEECH_HIDDEN_FACTOR = 0.2
# 生命虹吸: 回復HP = 生命虹吸值 × (等級 + 體力) ÷ 50  — 觸發條件跟吸血一樣
SIPHON_DIVISOR = 50.0

# 治療量: 治療量 = round( 技能治療係數 × (100 + 智力 + 體力) × 2.5 )
HEAL_BASE, HEAL_FACTOR = 100.0, 2.5

# 有效防禦: 有效防禦 = 防禦屬性 × (1 + 防禦%加成 ÷ 100)
# 防禦減傷: 受到傷害 = 原傷害 × 100 ÷ (防禦 + 100)
DEF_MITIGATION_CONST = 100.0
# game_mechanics.yaml has no 防禦穿透 entry, so `def_pierce` is a MANUAL stat.  The
# term stays in the pipeline (baselines all carry 0) so that a future entry can be
# wired in by moving one key, but nothing perturbs it.
DEF_PIERCE_CAP = 90.0

# 屬性縮放 / damage_flow: 六個主屬性的百分比加成 — 「全屬性加成」is a FLAT add to all
# six attributes (該項屬性 = Round((基礎值 + 全屬性加成) × (1 + 百分比加成÷100)))
ALL_STATS_MEMBERS = ("str", "agi", "vit", "int", "dex", "luk")

# 傷害隨機浮動: × 隨機(0.95 ~ 1.05) — expectation 1.0, so it drops out.
# 元素相剋 / 目標元素抗性 / 距離加成: neutral (1.0) — they depend on the encounter,
# not on any substat we are pricing.


# ===========================================================================
# SECTION 2 — line sizes (the finite-difference step)
#
# "One typical line" per substat.  Measured from the 952-item catalog in
# data/spiritvale.db with:
#
#   select parsed_stats from items    ->  json  ->  per stat, p90 of |value|
#
# p90 rather than the median because a weight prices a *maxed* roll, i.e. a
# strong line, and the median is dragged down by the +1/+3 accessory chaff.
# Stats with no catalog samples (the window.SV_DB.subpools-only lines) are marked
# ASSUMED and given the size of their pool neighbours.
# ===========================================================================

LINE_SIZE: dict[str, float] = {
    # --- main attributes (measured: p90 = 10 for all six) ------------------
    "str": 10, "agi": 10, "vit": 10, "int": 10, "dex": 10, "luk": 10,
    "all_stats": 5,          # measured p90 5 — and +5 to all six is a huge line
    # --- offence ----------------------------------------------------------
    "atk": 35, "matk": 25,
    "matk_per_str": 1,       # every sample in the catalog is exactly +1
    "crit": 10, "crit_damage": 10,
    "total_crit_rate": 10,   # ASSUMED (no samples) — sized like `crit`
    "double_attack": 50,     # measured: median AND p90 are both 50
    "def_pierce": 15,
    "damage_melee": 10, "damage_ranged": 10, "damage_magic": 10,
    "status_damage": 25, "chain": 1, "skill_chains": 1,
    "splash": 3, "skill_splash": 3, "skill_charges": 2, "range": 10,
    "hit": 20, "total_hit": 20,
    "atk_spd": 20, "cast_spd": 15,
    # --- elemental --------------------------------------------------------
    "fire_damage": 10, "water_damage": 10, "wind_damage": 10,
    "earth_damage": 10, "shadow_damage": 10, "holy_damage": 10,
    "undead_damage": 10,
    # --- defence / sustain ------------------------------------------------
    "hp": 100, "mp": 30, "def": 15, "mdef": 15,
    "block": 30, "flee": 20,
    "perfect_dodge": 10,     # ASSUMED — sized like `crit`
    "all_resist": 15,
    "damage_from_magic": 10, "reflect_damage": 15,
    "hp_regen": 25, "mp_regen": 25,
    "health_on_hit": 5, "siphon_hp": 10, "siphon_mp": 3,
    "healing": 15, "healing_received": 20,
    "immune_to_knockback": 1,  # ASSUMED — the line is effectively a flag
    # --- potential-pool-only lines (no catalog samples: all ASSUMED) -------
    "atk_mult": 10, "matk_mult": 10, "hp_mult": 10, "mp_mult": 10,
    "leech": 10, "cooldown_recovery": 10, "cast_range": 3,
    # --- utility ----------------------------------------------------------
    "mp_cost": 20, "move_spd": 10, "weight_limit": 1000, "buff_duration": 15,
}


# ===========================================================================
# SECTION 3 — what the formulas can and cannot price
# ===========================================================================

#: substat -> the game_mechanics.yaml formula(s) the derivation runs it through.
DERIVED_FORMULAS: dict[str, str] = {
    "str": "攻擊力 ≈ ( ⌊力量÷5⌋ + ⌊幸運÷5⌋ + 武器攻擊 ) × 約 1.5 ; damage_flow × (1 + 攻擊屬性÷100) ; 固定防禦 …",
    "agi": "迴避值 = round( (⌊敏捷÷2⌋ + 迴避屬性 + 100) × … ) ; 攻速上限 = min( 185 + ⌊敏捷÷30⌋ , 193 ) ; 固定防禦 … + ⌊敏捷÷5⌋ …",
    "vit": "最大生命 = ( (1 + 體力/100) × (職業每級HP成長 + 等級×10 + 200) + 生命屬性 ) × … ; 治療量 = round( 係數 × (100 + 智力 + 體力) × 2.5 ) ; 固定防禦 … + 體力 + ⌊體力÷5⌋ … ; 虹吸倍率 = (等級 + 體力) ÷ 50",
    "int": "魔攻 ≈ 智力 + ⌊靈巧÷5⌋ + ⌊幸運÷5⌋ + 武器魔攻 ; damage_flow × (1 + 攻擊屬性÷100) ; 治療量 = round( 係數 × (100 + 智力 + 體力) × 2.5 ) ; 最大魔力 = ( (1 + 智力/100) × (等級×5 + 45) + 魔力屬性 ) × …",
    "dex": "命中值 = round( (⌊靈巧÷2⌋ + 命中屬性 + 100) × … ) ; 魔攻 ≈ … + ⌊靈巧÷5⌋ + … ; 物理攻擊力（遠程武器改吃「靈巧」）",
    "luk": "物理攻擊力 … + ⌊幸運÷5⌋ … ; 暴擊率% = round( (暴擊屬性 + ⌊幸運÷3⌋ + ⌊幸運÷10⌋) × … ) ; 暴擊傷害% = 120 + 暴擊傷害屬性 + ⌊幸運÷5⌋",
    "all_stats": "六個主屬性的百分比加成: 該項屬性 = Round((基礎值 + 全屬性加成) × …) — 全屬性加成 is a flat +N to all six, so this is the sum of the six attribute derivations",
    "atk": "攻擊力 ≈ ( ⌊力量÷5⌋ + ⌊幸運÷5⌋ + 武器攻擊 ) × 約 1.5",
    "atk_mult": "有效防禦 = 防禦屬性 × (1 + 防禦%加成÷100) applied to 攻擊力 (the 攻擊% pool line)",
    "matk": "魔攻 ≈ 智力 + ⌊靈巧÷5⌋ + ⌊幸運÷5⌋ + 武器魔攻",
    "matk_mult": "same 有效值 = 值 × (1 + %加成÷100) shape applied to 魔攻 (the 魔法攻擊% pool line)",
    "matk_per_str": "魔攻 ≈ 智力 + … + 武器魔攻, extended by 屬性縮放（每10點）: +X 每 10 點某屬性",
    "crit": "暴擊率% = round( (暴擊屬性 + ⌊幸運÷3⌋ + ⌊幸運÷10⌋) × (1 + 暴擊加成%÷100) )",
    "crit_damage": "暴擊傷害% = 120 + 暴擊傷害屬性 + ⌊幸運÷5⌋",
    "total_crit_rate": "暴擊率% = round( (暴擊屬性 + …) × (1 + 暴擊加成%÷100) ) — this stat is the 暴擊加成% factor",
    "double_attack": "雙重攻擊率% = 雙重攻擊屬性值 (「一次攻擊有機率連打兩下」)",
    "damage_melee": "damage_flow × (1 + 近戰/魔法傷害加成%)",
    "damage_ranged": "damage_flow × (1 + 近戰/魔法傷害加成%) (ranged branch)",
    "damage_magic": "damage_flow × (1 + 近戰/魔法傷害加成%)",
    "hit": "命中值 = round( (⌊靈巧÷2⌋ + 命中屬性 + 100) × (1 + 命中加成%÷100) ) ; 命中率% = 100 + 命中 − 對方迴避 (5~100)",
    "total_hit": "命中值 = round( (…) × (1 + 命中加成%÷100) ) — this stat is the 命中加成% factor",
    "atk_spd": "攻擊間隔 = (200 − 攻速) ÷ 50 ; 攻速上限 = min( 185 + 攻速上限加值 + ⌊敏捷÷30⌋ , 193 ). The % line is applied to the delay term (200 − 攻速), i.e. +N% = N% shorter 攻擊間隔 — see assumptions.",
    "cast_spd": "施法時間 ≈ 基礎時間 ÷ (1 + 施法速度/100)；總縮減上限 90%",
    "cooldown_recovery": "實際等待 = 冷卻時間 ÷ (1 + 冷卻恢復%÷100)，最低 0.3 秒",
    "hp": "最大生命 = ( (1 + 體力/100) × (職業每級HP成長 + 等級×10 + 200) + 生命屬性 ) × (1 + 生命%加成/100)",
    "hp_mult": "最大生命 = ( … ) × (1 + 生命%加成/100)",
    "def": "受到傷害 = 原傷害 × 100 ÷ (防禦 + 100) ; 有效防禦 = 防禦屬性 × (1 + 防禦%加成÷100)",
    "mdef": "受到傷害 = 原傷害 × 100 ÷ (防禦 + 100)（魔法傷害改用「魔防」代入，公式相同）",
    "block": "格擋率% = 格擋 + 盾牌格擋 （最高 75%）",
    "flee": "迴避值 = round( (⌊敏捷÷2⌋ + 迴避屬性 + 100) × … ) ; 命中率% = 100 + 命中 − 對方迴避 (5~100)",
    "perfect_dodge": "完美迴避% = 完美迴避屬性值 （上限 100%）",
    "all_resist": "元素抗性上限: 單一元素抗性最多抵 75% ; damage_flow × (1 − 目標元素抗性%)",
    "damage_from_magic": "damage_flow 受到魔法傷害 modifier on the incoming side (胸甲 pool 「受到近戰傷害／受到魔法傷害」)",
    "reflect_damage": "反射傷害 = 受到的傷害 × 反射傷害% ÷ 100",
    "health_on_hit": "生命虹吸: 回復HP = 生命虹吸值 × 虹吸倍率, 虹吸倍率 = (等級 + 體力) ÷ 50",
    "siphon_hp": "生命吸取（吸血）: 回復HP = 造成傷害 × 吸血% ÷ 100 × 0.2 × 治療加成",
    "leech": "生命吸取（吸血）: 回復HP = 造成傷害 × 吸血% ÷ 100 × 0.2 × 治療加成",
    "healing": "治療量 = round( 技能治療係數 × (100 + 智力 + 體力) × 2.5 ), scaled by the 治療量% line",
    "healing_received": "治療接收倍率: 受到的治療 = 治療量 × (1 + 治療接收%÷100) ; 治療加成 = max(0, 1 + 受到治療%÷100) inside 吸血",
}

#: substat -> why the formulas cannot price it, so it keeps its hand-tuned value.
MANUAL_REASONS: dict[str, str] = {
    "def_pierce": "game_mechanics.yaml has no 防禦穿透 entry at all — grep finds nothing. 「DefPierce: +15」 could be 15% off the target's 有效防禦 (worth ~+12% damage against 防禦 300) or a flat −15 (worth ~+4%), and the file never says which. Deriving it would be pricing a guess: at the 15% reading it comes out as the single best line for every magic class, which is exactly the kind of confident wrong answer this script is supposed to avoid.",
    "status_damage": "「狀態傷害: 每跳傷害 ∝ 力量 + 敏捷 + 智力」 is a proportionality with no constant, and nothing states what share of a rotation is DoT — the formula cannot be evaluated.",
    "chain": "「連鎖: 命中數 = 彈射次數 + 1」 prices extra *targets*; all four objectives here are single-target and the file gives no encounter density (怪物生成 needs an area and a 密度係數 it never supplies).",
    "skill_chains": "Same as `chain` — multi-target only, no pack-size data in game_mechanics.yaml.",
    "splash": "「技能濺射: 濺射到的敵人受到與主要目標相同的傷害」 is pure AoE value; single-target objectives price it at exactly 0, which would be a lie rather than a measurement.",
    "skill_splash": "Same as `splash`.",
    "skill_charges": "「充能: 可用次數 = 技能本身的充能 + 裝備給的充能 + 1」 plus 「冷卻轉完時一次補滿全部充能」 would imply a +1 line nearly doubles skill throughput — but only for the one skill it is attached to, and the file never says which. Modelling it against the whole rotation would over-price it by design.",
    "range": "「Range」 is attack distance. damage_flow's × (1 + 距離加成%) is a different stat (「近戰距離傷害／遠程距離傷害」), and nothing converts reach into damage.",
    "cast_range": "Cast distance, same gap as `range` — no formula turns reach into any modelled objective.",
    "fire_damage": "damage_flow × (1 + 屬性傷害加成%) exists, but it only fires when the skill's element matches; an archetype has no single element, so deriving it would over-credit whichever element we picked.",
    "water_damage": "See `fire_damage`.",
    "wind_damage": "See `fire_damage`.",
    "earth_damage": "See `fire_damage`.",
    "shadow_damage": "See `fire_damage`.",
    "holy_damage": "See `fire_damage`.",
    "undead_damage": "Race-conditional multiplier; game_mechanics.yaml has no 種族相剋 formula at all (only 元素相剋).",
    "mp": "「最大魔力 = ( (1 + 智力/100) × (等級×5 + 45) + 魔力屬性 ) × …」 is fully known, but no objective consumes MP: pricing a mana pool needs per-skill MP costs, which the file does not contain.",
    "mp_mult": "See `mp` — the 魔力%加成 factor is in the formula, the objective is not.",
    "mp_regen": "「魔力回復 = 由 智力 + 魔力回復屬性 組成；受上限封頂，再 ×(1 + 加成%)」 — 「逐項係數混合」, the coefficients and the cap value are both withheld.",
    "hp_regen": "「生命回復 = 由 最大生命 + 體力 + 生命回復屬性 組成；受生命回復上限封頂」 — same problem: no coefficients, no cap value.",
    "mp_cost": "Reduces MP spent; with no MP model (see `mp`) there is nothing for it to move.",
    "siphon_mp": "「法力吸取: 回復MP = 造成傷害 × 吸魔% ÷ 100 × 0.02」 is fully known and *is* evaluated — but it returns MP, and no objective consumes MP.",
    "immune_to_knockback": "No formula anywhere in the 85 entries.",
    "move_spd": "No formula. It appears only as a 鞋子 potential-pool entry.",
    "weight_limit": "「負重上限 = 2000 + 負重上限加成 + 角色數值 × 30」 exists, but carry capacity is not an input to damage, EHP or healing.",
    "buff_duration": "No formula. 互斥技能 and 連擊終結 describe buff *rules*, never a duration multiplier.",
}


# ===========================================================================
# SECTION 4 — the encounter
#
# Marginal value is relative to something that hits back.  A level-100-ish field
# monster, plus an evasive boss, because 命中率% = 100 + 命中 − 對方迴避 saturates
# at 100% against ordinary mobs and `hit`/`total_hit` would otherwise be priced
# at exactly zero for everyone.
# ===========================================================================


@dataclass(frozen=True)
class Target:
    name: str
    share: float          # how much of the encounter mix this target is
    defence: float        # 防禦
    mdefence: float       # 魔防
    flat_def: float       # 固定防禦 — 「多數普通怪為 0」
    flee: float           # 迴避值


TARGETS: tuple[Target, ...] = (
    Target("field mob", 0.70, defence=300.0, mdefence=260.0, flat_def=0.0, flee=120.0),
    Target("evasive boss", 0.30, defence=420.0, mdefence=380.0, flat_def=0.0, flee=200.0),
)

#: 怪物攻擊力 ≈ (15 + 0.25 × 怪物等級) × 1.5 × (1 + 武器攻擊 ÷ 200) is per-swing and
#: tiny; real incoming damage at level 100 is dominated by skills.  We use a flat
#: pre-mitigation hit instead and say so.
INCOMING_RAW_PER_HIT = 1100.0
INCOMING_HITS_PER_SEC = 1.2
INCOMING_PHYSICAL_SHARE = 0.65     # rest is magic -> goes through 魔防
INCOMING_ELEMENTAL_SHARE = 0.50    # share of incoming that 全元素抗性 applies to
#: 怪物 命中值.  Players start at 命中 100 + ⌊靈巧÷2⌋; monsters are not tabulated,
#: so this is picked so that a 敏捷-stacking class is meaningfully harder to hit
#: and a 力量/智力 class is not.
TARGET_HIT_VALUE = 200.0
#: 「迴避遞減（連續被打）」 + 「被控時迴避會歸零」: dodge is not worth its face value.
FLEE_RELIABILITY = 0.70
#: Party healing landing on the character, as a share of the gross incoming DPS it
#: is soaking.  Expressed relative to incoming rather than to 最大生命 so that a
#: squishy class does not accidentally become unkillable; held constant while
#: perturbing so `healing_received` has something to amplify without letting `hp`
#: or `def` be credited for it twice.
EXTERNAL_HEAL_SHARE = 0.25
#: Recovery can never make you immortal in the model; net incoming DPS floors at
#: this fraction of gross incoming DPS.
NET_INCOMING_FLOOR = 0.10


# ===========================================================================
# SECTION 5 — the archetypes
#
# THE ASSUMPTION THAT MATTERS.  Every number below is a judgement call about
# where a level-100 character of that class actually stands.  Marginal value is a
# derivative, so these baselines *are* the answer as much as the formulas are:
# move a Shinobi's 敏捷 from 155 to 40 and Flee stops being a top-three line.
#
#   * level 100 throughout, with ~400 points spread over the six attributes
#     (the game's own 屬性 examples sit at 100~200 per stat at that level).
#   * `class_hp_growth` is 職業每級HP成長 from the 最大生命 formula — 「依職業不同
#     （坦系高、法系低）」.  The formula's own worked example uses 3000.
#   * gear is a coherent mid-game set for the role, not a best-in-slot fantasy.
#   * `auto_uptime` splits the rotation between 普通攻擊 and skills.  It decides
#     how much 攻速 / 雙重攻擊 / 吸血 matter, since all three are auto-attack-side.
#   * `skill_cast_time` = 0 for physical classes (instant skills), so 施法速度 is
#     genuinely worth nothing to them; their skill rate moves on 冷卻恢復 instead.
# ===========================================================================

GEAR_DEFAULTS: dict[str, float] = {
    "atk": 90, "atk_mult": 0, "matk": 40, "matk_mult": 0, "matk_per_str": 0,
    "crit": 20, "crit_damage": 30, "total_crit_rate": 0, "double_attack": 0,
    "def_pierce": 0, "damage_melee": 0, "damage_ranged": 0, "damage_magic": 0,
    "hit": 40, "total_hit": 0, "flee": 30,
    "atk_spd": 0, "atk_spd_cap_bonus": 0, "cast_spd": 20, "cooldown_recovery": 15,
    "hp": 600, "hp_mult": 0, "mp": 200, "mp_mult": 0,
    "def": 180, "mdef": 140, "block": 0, "perfect_dodge": 0, "all_resist": 0,
    "damage_from_magic": 0, "reflect_damage": 0,
    "health_on_hit": 0, "siphon_hp": 0, "leech": 0,
    "healing": 0, "healing_received": 0,
}


@dataclass
class Archetype:
    name: str
    role: str                        # copied through to the YAML
    inherits: str | None
    damage_kind: str                 # physical | magic | healing | tank
    weapon_style: str                # melee | ranged | magic
    class_hp_growth: float
    auto_uptime: float               # rest of the time is skills
    skill_cast_time: float           # 基礎施法時間, seconds (0 = instant)
    skill_cooldown: float            # 基礎冷卻, seconds
    base_aspd: float                 # 攻速 from the weapon + passives, pre-substat
    heal_coeff: float                # 技能治療係數 (0 = does not heal)
    mix: dict[str, float]            # objective -> share
    #: share of enemy attacks aimed at this character.  Only 反射傷害 uses it —
    #: 「反射傷害 = 受到的傷害 × 反射傷害% ÷ 100」 needs you to be the one taking the
    #: hit, so it is worth a great deal to a Knight and very little to a Wizard.
    #: The survival objective deliberately ignores it: time-to-die is already
    #: conditional on being focused.
    aggro_share: float = 0.25
    level: int = 100
    attrs: dict[str, float] = field(default_factory=dict)
    gear: dict[str, float] = field(default_factory=dict)
    skill_flat_base: float = 200.0   # see SKILL_BASE note below
    skill_atk_coeff: float = 1.0

    def state(self) -> dict[str, float]:
        """Flat, perturbable snapshot of everything a substat can move."""
        s: dict[str, float] = {**GEAR_DEFAULTS, **self.gear, **self.attrs}
        s["level"] = float(self.level)
        return s


# NOTE (skill base damage) — the two sources contradict each other:
#   damage_flow step 1: 「每個技能有自己的傷害值 … 用普通攻擊的話，這裡改用你的
#                        『攻擊力』」  -> skills do NOT scale off Atk/Matk
#   物理攻擊力 note:     「最終傷害再乘技能倍率與元素相剋」                -> they do
# We split the difference: a skill's pre-multiplier damage is
# `skill_flat_base + skill_atk_coeff × 攻擊力/魔攻`, i.e. roughly half flat and
# half stat-scaled at these baselines.  Reported as an unresolved formula.


def _attrs(st: float, ag: float, vi: float, it: float, dx: float, lk: float) -> dict[str, float]:
    return {"str": st, "agi": ag, "vit": vi, "int": it, "dex": dx, "luk": lk}


# How much each role cares about each objective.  A DPS class is not indifferent
# to dying, but its currency is damage — a 0.25 survival share was enough to float
# Block and Perfect Dodge above Int on a Wizard, which is not a finding, it is a
# mis-specified objective.
PHYSICAL_MIX = {"offense": 0.85, "survival": 0.15}
RANGED_MIX = {"offense": 0.88, "survival": 0.12}
MAGIC_MIX = {"offense": 0.85, "survival": 0.15}
TANK_MIX = {"offense": 0.28, "survival": 0.72}
HEALER_MIX = {"offense": 0.15, "survival": 0.30, "healing": 0.55}
PALADIN_MIX = {"offense": 0.20, "survival": 0.55, "healing": 0.25}

ARCHETYPES: tuple[Archetype, ...] = (
    Archetype(
        name="Warrior", role="melee-dps", inherits=None,
        damage_kind="physical", weapon_style="melee",
        attrs=_attrs(150, 60, 100, 10, 50, 30),
        gear={"atk": 140, "matk": 10, "damage_melee": 15, "def": 220, "hp": 700},
        class_hp_growth=3200, auto_uptime=0.55,
        skill_cast_time=0.0, skill_cooldown=2.5, base_aspd=168, heal_coeff=0.0,
        aggro_share=0.35,
        mix=PHYSICAL_MIX,
    ),
    Archetype(
        name="Berserker", role="melee-dps", inherits="Warrior",
        damage_kind="physical", weapon_style="melee",
        attrs=_attrs(170, 70, 80, 10, 45, 25),
        gear={"atk": 165, "damage_melee": 25, "crit": 30, "crit_damage": 60,
              "siphon_hp": 8, "def": 190, "hp": 750, "health_on_hit": 5},
        class_hp_growth=3400, auto_uptime=0.60,
        skill_cast_time=0.0, skill_cooldown=2.5, base_aspd=172, heal_coeff=0.0,
        aggro_share=0.3,
        mix=PHYSICAL_MIX,
    ),
    Archetype(
        name="Knight", role="tank", inherits=None,
        damage_kind="tank", weapon_style="melee",
        attrs=_attrs(90, 50, 170, 20, 45, 25),
        gear={"atk": 105, "def": 320, "mdef": 230, "block": 30, "hp": 1000,
              "reflect_damage": 10, "all_resist": 5, "damage_melee": 8},
        class_hp_growth=4200, auto_uptime=0.60,
        skill_cast_time=0.0, skill_cooldown=3.0, base_aspd=162, heal_coeff=0.0,
        aggro_share=1.0,
        mix=TANK_MIX,
    ),
    Archetype(
        name="Paladin", role="tank-support", inherits="Knight",
        damage_kind="tank", weapon_style="melee",
        attrs=_attrs(70, 45, 160, 70, 35, 20),
        gear={"atk": 95, "matk": 70, "def": 330, "mdef": 270, "block": 40,
              "hp": 1000, "all_resist": 10, "healing": 10, "healing_received": 15},
        class_hp_growth=4200, auto_uptime=0.55,
        skill_cast_time=0.8, skill_cooldown=3.0, base_aspd=160, heal_coeff=0.8,
        aggro_share=0.85,
        mix=PALADIN_MIX,
    ),
    Archetype(
        name="Scout", role="ranged-dps", inherits=None,
        damage_kind="physical", weapon_style="ranged",
        attrs=_attrs(50, 110, 70, 10, 130, 30),
        gear={"atk": 130, "damage_ranged": 15, "crit": 35, "crit_damage": 50,
              "hit": 60, "flee": 60, "double_attack": 25},
        class_hp_growth=2600, auto_uptime=0.50,
        skill_cast_time=0.0, skill_cooldown=2.5, base_aspd=162, heal_coeff=0.0,
        aggro_share=0.15,
        mix=RANGED_MIX,
    ),
    Archetype(
        name="Gunslinger", role="ranged-dps", inherits="Scout",
        damage_kind="physical", weapon_style="ranged",
        attrs=_attrs(40, 100, 60, 10, 140, 50),
        gear={"atk": 150, "damage_ranged": 25, "crit": 45, "crit_damage": 70,
              "total_crit_rate": 10, "hit": 60, "flee": 50},
        class_hp_growth=2500, auto_uptime=0.50,
        skill_cast_time=0.0, skill_cooldown=2.5, base_aspd=158, heal_coeff=0.0,
        aggro_share=0.15,
        mix=RANGED_MIX,
    ),
    Archetype(
        name="Mage", role="magic-dps", inherits=None,
        damage_kind="magic", weapon_style="magic",
        attrs=_attrs(10, 40, 70, 180, 80, 20),
        gear={"atk": 25, "matk": 150, "damage_magic": 20, "cast_spd": 45,
              "mdef": 180, "mp": 350},
        class_hp_growth=1800, auto_uptime=0.10,
        skill_cast_time=1.2, skill_cooldown=0.5, base_aspd=145, heal_coeff=0.0,
        aggro_share=0.12,
        mix=MAGIC_MIX,
    ),
    Archetype(
        name="Wizard", role="magic-dps", inherits="Mage",
        damage_kind="magic", weapon_style="magic",
        attrs=_attrs(10, 35, 60, 200, 75, 20),
        gear={"atk": 25, "matk": 185, "damage_magic": 30, "cast_spd": 55,
              "mdef": 180, "mp": 400},
        class_hp_growth=1700, auto_uptime=0.10,
        skill_cast_time=1.2, skill_cooldown=0.5, base_aspd=145, heal_coeff=0.0,
        aggro_share=0.12,
        mix=MAGIC_MIX,
    ),
    Archetype(
        name="Acolyte", role="healer", inherits=None,
        damage_kind="healing", weapon_style="magic",
        attrs=_attrs(20, 40, 110, 150, 60, 20),
        gear={"atk": 30, "matk": 110, "healing": 20, "cast_spd": 40,
              "mdef": 200, "mp": 350, "healing_received": 10},
        class_hp_growth=2400, auto_uptime=0.15,
        skill_cast_time=1.4, skill_cooldown=0.6, base_aspd=150, heal_coeff=1.0,
        aggro_share=0.15,
        mix=HEALER_MIX,
    ),
    Archetype(
        name="Priest", role="healer", inherits="Acolyte",
        damage_kind="healing", weapon_style="magic",
        attrs=_attrs(15, 35, 115, 165, 55, 15),
        gear={"atk": 30, "matk": 125, "healing": 35, "cast_spd": 50,
              "mdef": 230, "mp": 400, "all_resist": 10, "healing_received": 10},
        class_hp_growth=2400, auto_uptime=0.15,
        skill_cast_time=1.4, skill_cooldown=0.6, base_aspd=150, heal_coeff=1.2,
        aggro_share=0.15,
        mix=HEALER_MIX,
    ),
    Archetype(
        name="Rogue", role="crit-dps", inherits=None,
        damage_kind="physical", weapon_style="melee",
        attrs=_attrs(70, 140, 65, 10, 55, 60),
        gear={"atk": 125, "crit": 45, "crit_damage": 70, "double_attack": 25,
              "flee": 80, "perfect_dodge": 5, "damage_melee": 15},
        class_hp_growth=2600, auto_uptime=0.60,
        skill_cast_time=0.0, skill_cooldown=2.2, base_aspd=178, heal_coeff=0.0,
        aggro_share=0.25,
        mix=PHYSICAL_MIX,
    ),
    Archetype(
        name="Shinobi", role="crit-dps", inherits="Rogue",
        damage_kind="physical", weapon_style="melee",
        attrs=_attrs(70, 155, 60, 10, 50, 55),
        gear={"atk": 130, "crit": 55, "crit_damage": 85, "flee": 95,
              "perfect_dodge": 10, "damage_melee": 20, "double_attack": 25},
        class_hp_growth=2500, auto_uptime=0.60,
        skill_cast_time=0.0, skill_cooldown=2.2, base_aspd=182, heal_coeff=0.0,
        aggro_share=0.25,
        mix=PHYSICAL_MIX,
    ),
    Archetype(
        name="Summoner", role="pet-magic", inherits=None,
        damage_kind="magic", weapon_style="magic",
        attrs=_attrs(10, 45, 90, 165, 70, 20),
        gear={"atk": 25, "matk": 130, "damage_magic": 15, "cast_spd": 35,
              "mdef": 170, "mp": 350},
        class_hp_growth=2200, auto_uptime=0.10,
        skill_cast_time=1.2, skill_cooldown=0.9, base_aspd=148, heal_coeff=0.5,
        aggro_share=0.15,
        mix=MAGIC_MIX,
    ),
    Archetype(
        name="Necromancer", role="pet-magic", inherits="Summoner",
        damage_kind="magic", weapon_style="magic",
        attrs=_attrs(10, 40, 85, 180, 65, 20),
        gear={"atk": 25, "matk": 155, "damage_magic": 25, "cast_spd": 40,
              "mdef": 170, "mp": 400},
        class_hp_growth=2100, auto_uptime=0.10,
        skill_cast_time=1.2, skill_cooldown=0.9, base_aspd=148, heal_coeff=0.0,
        aggro_share=0.15,
        mix=MAGIC_MIX,
    ),
    Archetype(
        name="Weaver", role="support-debuff", inherits=None,
        damage_kind="magic", weapon_style="magic",
        attrs=_attrs(15, 55, 90, 150, 70, 20),
        gear={"atk": 25, "matk": 120, "damage_magic": 15, "cast_spd": 40,
              "mdef": 180, "mp": 350},
        class_hp_growth=2300, auto_uptime=0.10,
        skill_cast_time=1.2, skill_cooldown=0.9, base_aspd=148, heal_coeff=0.6,
        aggro_share=0.15,
        mix=MAGIC_MIX,
    ),
)


# ===========================================================================
# SECTION 6 — panel values (the character sheet, straight from the formulas)
# ===========================================================================


def physical_attack(a: Archetype, s: dict[str, float]) -> float:
    """攻擊力 ≈ ( ⌊力量÷5⌋ + ⌊幸運÷5⌋ + 武器攻擊 ) × 約 1.5 — 遠程武器改吃「靈巧」.

    The `atk` substat is treated as part of 武器攻擊, i.e. it sits *inside* the
    parenthesis and therefore also gets the × 1.5.  That is what makes 5 points
    of 力量 worth exactly 1 point of Atk in this formula.
    """
    scaling = s["dex"] if a.weapon_style == "ranged" else s["str"]
    raw = (fdiv(scaling, 5) + fdiv(s["luk"], 5) + s["atk"]) * PHYS_ATK_FACTOR
    return raw * (1.0 + s["atk_mult"] / 100.0)


def magic_attack(a: Archetype, s: dict[str, float]) -> float:
    """魔攻 ≈ 智力 + ⌊靈巧÷5⌋ + ⌊幸運÷5⌋ + 武器魔攻 (+ the Matk-per-Str line)."""
    raw = (
        s["int"]
        + fdiv(s["dex"], 5)
        + fdiv(s["luk"], 5)
        + s["matk"]
        + s["matk_per_str"] * s["str"] / MATK_PER_STR_DIVISOR
    )
    return raw * (1.0 + s["matk_mult"] / 100.0)


def attack_power(a: Archetype, s: dict[str, float]) -> float:
    return magic_attack(a, s) if a.weapon_style == "magic" else physical_attack(a, s)


def attack_attribute(a: Archetype, s: dict[str, float]) -> float:
    """damage_flow: × (1 + 攻擊屬性 ÷ 100) — 「物理技能吃力量、魔法技能吃智力」."""
    return s["int"] if a.weapon_style == "magic" else s["str"]


def type_damage_bonus(a: Archetype, s: dict[str, float]) -> float:
    """damage_flow: × (1 + 近戰/魔法傷害加成%)."""
    return {
        "melee": s["damage_melee"],
        "ranged": s["damage_ranged"],
        "magic": s["damage_magic"],
    }[a.weapon_style]


def crit_rate(s: dict[str, float]) -> float:
    """暴擊率% = round( (暴擊屬性 + ⌊幸運÷3⌋ + ⌊幸運÷10⌋) × (1 + 暴擊加成%÷100) )."""
    raw = (s["crit"] + fdiv(s["luk"], 3) + fdiv(s["luk"], 10)) * (
        1.0 + s["total_crit_rate"] / 100.0
    )
    return min(CRIT_RATE_CAP, round(raw))


def crit_damage(s: dict[str, float]) -> float:
    """暴擊傷害% = 120 + 暴擊傷害屬性 + ⌊幸運÷5⌋."""
    return CRIT_DAMAGE_BASE + s["crit_damage"] + fdiv(s["luk"], 5)


def crit_expectation(s: dict[str, float]) -> float:
    """Expected multiplier from the 【暴擊】 step: (1−p) + p × 暴擊傷害%÷100."""
    p = crit_rate(s) / 100.0
    return (1.0 - p) + p * crit_damage(s) / 100.0


def hit_value(s: dict[str, float]) -> float:
    """命中值 = round( (⌊靈巧÷2⌋ + 命中屬性 + 100) × (1 + 命中加成%÷100) )."""
    return round(
        (fdiv(s["dex"], 2) + s["hit"] + HIT_FLEE_BASE) * (1.0 + s["total_hit"] / 100.0)
    )


def flee_value(s: dict[str, float]) -> float:
    """迴避值 = round( (⌊敏捷÷2⌋ + 迴避屬性 + 100) × (1 + 迴避加成%÷100) )."""
    return round(fdiv(s["agi"], 2) + s["flee"] + HIT_FLEE_BASE)


def hit_rate(s: dict[str, float], t: Target) -> float:
    """命中率% = 100 + 命中 − 對方迴避 （最低 5%、最高 100%）."""
    raw = 100.0 + hit_value(s) - t.flee
    return max(HIT_RATE_FLOOR, min(HIT_RATE_CEIL, raw))


def aspd_cap(s: dict[str, float]) -> float:
    """攻速上限 = min( 185 + 攻速上限加值 + ⌊敏捷÷30⌋ , 193 )."""
    return min(ASPD_SOFT_CAP + s["atk_spd_cap_bonus"] + fdiv(s["agi"], 30), ASPD_HARD_CAP)


def aspd(a: Archetype, s: dict[str, float]) -> float:
    """攻速 = 武器基礎延遲 … + 攻速%屬性(AtkSpd) …, capped by 攻速上限.

    ASSUMPTION.  The formula is written 「攻速 = 200 − (武器基礎延遲相關) × … +
    攻速%屬性(AtkSpd) + 固定攻速(AtkSpdFlat)」 with the scaling elided, and the
    catalog prints the line as a percentage ("Atk Spd: +10%").  Adding the raw
    number to 攻速 would make it by far the strongest line in the game, because
    攻擊間隔 = (200 − 攻速) ÷ 50 blows up as 攻速 approaches 200: +20 points at
    攻速 168 is +146% attack rate.  We instead apply the percentage to the delay
    term, so "+10%" means 10% shorter 攻擊間隔 — which is what the label says and
    what leaves 攻速上限 (not the substat) as the thing that actually binds.
    """
    delay = (ASPD_INTERVAL_CONST - a.base_aspd) / (1.0 + s["atk_spd"] / 100.0)
    return min(ASPD_INTERVAL_CONST - delay, aspd_cap(s))


def attack_interval(a: Archetype, s: dict[str, float]) -> float:
    """攻擊間隔 = (200 − 攻速) ÷ 50."""
    return max(0.01, (ASPD_INTERVAL_CONST - aspd(a, s)) / ASPD_INTERVAL_DIV)


def cast_time(a: Archetype, s: dict[str, float]) -> float:
    """施法時間 ≈ 基礎時間 ÷ (1 + 施法速度/100)；總縮減上限 90%."""
    if a.skill_cast_time <= 0.0:
        return 0.0
    reduced = a.skill_cast_time / (1.0 + s["cast_spd"] / 100.0)
    return max(a.skill_cast_time * CAST_TIME_FLOOR_FRACTION, reduced)


def cooldown_wait(a: Archetype, s: dict[str, float]) -> float:
    """實際等待 = 冷卻時間 ÷ (1 + 冷卻恢復%÷100)，並受 0.3 秒下限."""
    return max(COOLDOWN_FLOOR_SECONDS, a.skill_cooldown / (1.0 + s["cooldown_recovery"] / 100.0))


def skill_casts_per_sec(a: Archetype, s: dict[str, float]) -> float:
    return 1.0 / max(0.05, cast_time(a, s) + cooldown_wait(a, s))


def max_hp(a: Archetype, s: dict[str, float]) -> float:
    """最大生命 = ( (1 + 體力/100) × (職業每級HP成長 + 等級×10 + 200) + 生命屬性 ) × (1 + 生命%加成/100)."""
    skeleton = a.class_hp_growth + a.level * HP_PER_LEVEL + HP_BASE
    return ((1.0 + s["vit"] / 100.0) * skeleton + s["hp"]) * (1.0 + s["hp_mult"] / 100.0)


def max_mp(a: Archetype, s: dict[str, float]) -> float:
    """最大魔力 = ( (1 + 智力/100) × (等級×5 + 45) + 魔力屬性 ) × (1 + 魔力%加成/100).

    Computed for the printed panel only — nothing consumes MP, see MANUAL_REASONS.
    """
    return ((1.0 + s["int"] / 100.0) * (a.level * MP_PER_LEVEL + MP_BASE) + s["mp"]) * (
        1.0 + s["mp_mult"] / 100.0
    )


def flat_defence(s: dict[str, float]) -> float:
    """固定防禦 = (⌊基礎值÷2⌋ + 體力 + ⌊敏捷÷5⌋ + ⌊體力÷5⌋ + 固定防禦屬性) × (1 + 防禦%加成÷100)."""
    return (
        fdiv(FLAT_DEF_BASE_VALUE, 2) + s["vit"] + fdiv(s["agi"], 5) + fdiv(s["vit"], 5)
    )


def heal_per_cast(a: Archetype, s: dict[str, float]) -> float:
    """治療量 = round( 技能治療係數 × (100 + 智力 + 體力) × 2.5 ), × the 治療量% line."""
    if a.heal_coeff <= 0.0:
        return 0.0
    base = round(a.heal_coeff * (HEAL_BASE + s["int"] + s["vit"]) * HEAL_FACTOR)
    return base * (1.0 + s["healing"] / 100.0)


# ===========================================================================
# SECTION 7 — the objectives
# ===========================================================================


def _mitigate(raw: float, effective_def: float, flat: float) -> float:
    """damage_flow: − 固定防禦, then × 100 ÷ (有效防禦 + 100)."""
    return max(0.0, raw - flat) * DEF_MITIGATION_CONST / (effective_def + DEF_MITIGATION_CONST)


def _hit_damage(a: Archetype, s: dict[str, float], base: float, t: Target) -> float:
    """One landed hit, walked through damage_flow in order.

    Steps intentionally left at 1.0 because no substat moves them: 元素相剋,
    × (1 − 目標元素抗性%), × (1 + 距離加成%), 格擋 (the *monster's* shield) and the
    final × 隨機(0.95~1.05) whose expectation is 1.
    """
    x = base
    x *= 1.0 + attack_attribute(a, s) / 100.0          # × (1 + 攻擊屬性 ÷ 100)
    x *= 1.0 + type_damage_bonus(a, s) / 100.0         # × (1 + 近戰/魔法傷害加成%)
    x *= crit_expectation(s)                            # 【暴擊】× 暴擊傷害% ÷ 100
    pierce = min(DEF_PIERCE_CAP, s["def_pierce"]) / 100.0
    if a.weapon_style == "magic":
        eff_def, flat = t.mdefence * (1.0 - pierce), t.flat_def
    else:
        eff_def, flat = t.defence * (1.0 - pierce), t.flat_def
    return _mitigate(x, eff_def, flat)


def weapon_hits_per_sec(a: Archetype, s: dict[str, float]) -> float:
    """Auto-attack swings per second, including 雙重攻擊率.

    「一次攻擊有機率連打兩下」 — Double Attack is an *attack* mechanic, so it is
    modelled on the auto-attack channel only, not on skills.
    """
    return (1.0 / attack_interval(a, s)) * (1.0 + s["double_attack"] / 100.0)


def offense_objective(a: Archetype, s: dict[str, float]) -> float:
    """Expected DPS through the full damage_flow, averaged over the encounter mix."""
    panel = attack_power(a, s)
    auto_base = panel                                   # 「用普通攻擊 … 改用你的攻擊力」
    skill_base = a.skill_flat_base + a.skill_atk_coeff * panel
    auto_rate = weapon_hits_per_sec(a, s) * a.auto_uptime
    skill_rate = skill_casts_per_sec(a, s) * (1.0 - a.auto_uptime)

    total = 0.0
    for t in TARGETS:
        gate = hit_rate(s, t) / 100.0                   # 【命中判定】命中 vs 迴避
        per_target = (
            _hit_damage(a, s, auto_base, t) * auto_rate
            + _hit_damage(a, s, skill_base, t) * skill_rate
        ) * gate
        total += t.share * per_target

    # 反射傷害 = 受到的傷害 × 反射傷害% ÷ 100 — damage you deal by being hit, so it
    # only pays out for the share of enemy attacks actually aimed at you.
    if s["reflect_damage"] > 0.0:
        total += incoming_dps(a, s) * a.aggro_share * s["reflect_damage"] / 100.0
    return total


def incoming_damage_per_attack(a: Archetype, s: dict[str, float]) -> float:
    """Expected damage taken from one enemy attack, after every defensive layer."""
    phys_raw = INCOMING_RAW_PER_HIT * INCOMING_PHYSICAL_SHARE
    magic_raw = INCOMING_RAW_PER_HIT * (1.0 - INCOMING_PHYSICAL_SHARE)

    phys = _mitigate(phys_raw, s["def"], flat_defence(s))
    # 「受到魔法傷害」 rolls negative (lower_is_better), so this multiplier shrinks it.
    magic = _mitigate(magic_raw, s["mdef"], 0.0) * (1.0 + s["damage_from_magic"] / 100.0)
    taken = phys + magic

    # 元素抗性 applies to whatever share of the incoming damage is elemental.
    taken *= 1.0 - min(RESIST_CAP, s["all_resist"]) / 100.0 * INCOMING_ELEMENTAL_SHARE

    # 命中率% = 100 + 命中 − 對方迴避 from the *defender's* side, discounted because
    # 「迴避遞減（連續被打）」 and 「被控時迴避會歸零」.
    enemy_hit_rate = max(
        HIT_RATE_FLOOR, min(HIT_RATE_CEIL, 100.0 + TARGET_HIT_VALUE - flee_value(s))
    ) / 100.0
    p_hit = 1.0 - FLEE_RELIABILITY * (1.0 - enemy_hit_rate)

    p_dodge = min(PERFECT_DODGE_CAP, s["perfect_dodge"]) / 100.0   # 完美迴避%
    p_block = min(BLOCK_CAP, s["block"]) / 100.0                   # 格擋率%
    return taken * p_hit * (1.0 - p_dodge) * (1.0 - p_block * BLOCK_MITIGATION)


def incoming_dps(a: Archetype, s: dict[str, float]) -> float:
    return INCOMING_HITS_PER_SEC * incoming_damage_per_attack(a, s)


def recovery_per_sec(a: Archetype, s: dict[str, float], external_heal: float) -> float:
    """HP restored per second: 吸血 + 生命虹吸 + party healing.

    「裝備上的吸血%，只有『近戰』和『遠程』的攻擊吃得到，法術吃不到」 — and 生命虹吸
    carries the same restriction ("觸發條件跟吸血一樣").  So both are worth exactly
    zero to a magic-weapon archetype.
    """
    heal_mult = max(0.0, 1.0 + s["healing_received"] / 100.0)      # 治療加成
    total = external_heal * heal_mult                              # 受到的治療 × (1 + 治療接收%)

    if a.weapon_style in ("melee", "ranged"):
        # Damage-proportional leech, on weapon hits only.
        leech_pct = s["siphon_hp"] + s["leech"]
        hits = weapon_hits_per_sec(a, s) * a.auto_uptime + skill_casts_per_sec(a, s) * (
            1.0 - a.auto_uptime
        )
        if leech_pct > 0.0:
            avg_hit = sum(
                t.share
                * _hit_damage(a, s, a.skill_flat_base + a.skill_atk_coeff * attack_power(a, s), t)
                * hit_rate(s, t)
                / 100.0
                for t in TARGETS
            )
            total += avg_hit * leech_pct / 100.0 * LEECH_HIDDEN_FACTOR * heal_mult
        if s["health_on_hit"] > 0.0:
            # 回復HP = 生命虹吸值 × (等級 + 體力) ÷ 50
            total += hits * s["health_on_hit"] * (a.level + s["vit"]) / SIPHON_DIVISOR
    return total


def survival_objective(a: Archetype, s: dict[str, float], external_heal: float) -> float:
    """Time-to-die: 最大生命 ÷ (incoming DPS − recovery)."""
    gross = incoming_dps(a, s)
    net = max(gross * NET_INCOMING_FLOOR, gross - recovery_per_sec(a, s, external_heal))
    return max_hp(a, s) / net


def healing_objective(a: Archetype, s: dict[str, float]) -> float:
    """治療量 per cast × casts per second."""
    if a.heal_coeff <= 0.0:
        return 0.0
    return heal_per_cast(a, s) * skill_casts_per_sec(a, s)


def evaluate(a: Archetype, s: dict[str, float], external_heal: float) -> dict[str, float]:
    return {
        "offense": offense_objective(a, s),
        "survival": survival_objective(a, s, external_heal),
        "healing": healing_objective(a, s),
    }


# ===========================================================================
# SECTION 8 — finite differences and normalisation
# ===========================================================================

#: How a substat key maps onto the state dict.  Anything not listed here shares
#: its own name with a state key.
STATE_ALIASES: dict[str, str] = {}


def perturb(state: dict[str, float], key: str, step: float) -> dict[str, float]:
    """Return a copy of ``state`` with one substat line added.

    ``all_stats`` is the only fan-out: 「全屬性加成」 is a flat +N to all six
    attributes, per 六個主屬性的百分比加成.
    """
    out = dict(state)
    if key == "all_stats":
        for member in ALL_STATS_MEMBERS:
            out[member] += step
        return out
    target = STATE_ALIASES.get(key, key)
    if target in out:
        out[target] += step
    return out


def marginals(a: Archetype) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """Per-line and per-point marginal value of every derivable substat.

    Returns ``(blended, per_line_relgain, per_point_relgain)``.  ``blended`` is
    what the weights are built from: the mix-weighted sum of each objective's
    relative gain from one line of the stat.
    """
    base_state = a.state()
    # Party healing is pinned at baseline so `healing_received` has something to
    # amplify and `hp`/`def` do not get credited for it twice.
    external_heal = EXTERNAL_HEAL_SHARE * incoming_dps(a, base_state)
    base = evaluate(a, base_state, external_heal)

    blended: dict[str, float] = {}
    per_line: dict[str, float] = {}
    per_point: dict[str, float] = {}

    for key in DERIVED_FORMULAS:
        step = LINE_SIZE[key]
        # A line that improves by getting smaller (Mp Cost, Damage From Magic)
        # steps in the direction that helps.
        if STAT_BY_KEY[key].lower_is_better:
            step = -step
        moved = evaluate(a, perturb(base_state, key, step), external_heal)

        total = 0.0
        for objective, share in a.mix.items():
            if base[objective] <= 0.0:
                continue
            total += share * (moved[objective] / base[objective] - 1.0)
        blended[key] = max(0.0, total)
        per_line[key] = blended[key]
        per_point[key] = blended[key] / abs(step)

    return blended, per_line, per_point


def normalise(raw: dict[str, float]) -> dict[str, float]:
    """Scale so the class's best stat lands on 1.5, then clamp to [0.0, 2.0].

    ``GAMMA`` compresses the ordering — see step 4 of the module docstring.
    """
    best = max(raw.values()) if raw else 0.0
    if best <= 0.0:
        return {k: 0.0 for k in raw}
    out: dict[str, float] = {}
    for key, value in raw.items():
        scaled = BEST_STAT_WEIGHT * (value / best) ** GAMMA if value > 0.0 else 0.0
        out[key] = round(max(WEIGHT_MIN, min(WEIGHT_MAX, scaled)), 2)
    return out


def panel(a: Archetype) -> dict[str, float]:
    """The character sheet the derivation is differentiating around."""
    s = a.state()
    return {
        "atk": round(physical_attack(a, s), 1),
        "matk": round(magic_attack(a, s), 1),
        "crit_rate_pct": crit_rate(s),
        "crit_damage_pct": crit_damage(s),
        "hit": hit_value(s),
        "flee": flee_value(s),
        "aspd": aspd(a, s),
        "aspd_cap": aspd_cap(s),
        "attack_interval_s": round(attack_interval(a, s), 3),
        "max_hp": round(max_hp(a, s)),
        "max_mp": round(max_mp(a, s)),
        "flat_def": round(flat_defence(s)),
        "heal_per_cast": round(heal_per_cast(a, s)),
        "skill_casts_per_sec": round(skill_casts_per_sec(a, s), 3),
    }


# ===========================================================================
# SECTION 9 — emit the YAML
# ===========================================================================

HEADER = """\
# ---------------------------------------------------------------------------
# SpiritVale 職業 × 詞條 權重表 —— DERIVED, not hand-tuned
# ---------------------------------------------------------------------------
# Generated by scripts/derive_weights.py.  Do not edit by hand: re-run the
# script, or edit the archetype baselines inside it and re-run.
#
# Every `source: derived` weight below is a finite difference taken over the
# formulas in data/game_mechanics.yaml: the class's archetype is evaluated at its
# level-100 baseline, then again with one substat line added, and the weight is
# how much the class's blended objective (DPS / time-to-die / healing throughput)
# moved.  `source: manual` weights are copied from data/class_weights.yaml
# because no formula in the file prices them — see `derivation_notes.stats`.
#
# Same schema and same 0.0~2.0 band as data/class_weights.yaml, so this file is a
# drop-in replacement:  SV_CLASS_WEIGHTS_PATH=data/class_weights_derived.yaml
# ---------------------------------------------------------------------------
"""


def build_document() -> tuple[dict, dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    hand = load_class_table(HAND_TABLE_PATH)

    derived_weights: dict[str, dict[str, float]] = {}
    manual_weights: dict[str, dict[str, float]] = {}
    per_point_report: dict[str, dict[str, float]] = {}
    panels: dict[str, dict[str, float]] = {}

    for a in ARCHETYPES:
        blended, _per_line, per_point = marginals(a)
        derived_weights[a.name] = normalise(blended)
        per_point_report[a.name] = {k: round(v * 100.0, 5) for k, v in per_point.items()}
        panels[a.name] = panel(a)
        manual_weights[a.name] = {
            key: round(hand.weight_for(a.name, key), 2) for key in MANUAL_REASONS
        }

    # Final per-class blocks: derived where we can, hand-tuned where we cannot.
    blocks: dict[str, dict[str, float]] = {}
    for a in ARCHETYPES:
        merged = {**derived_weights[a.name], **manual_weights[a.name]}
        blocks[a.name] = {d.key: merged[d.key] for d in STAT_DEFS if d.key in merged}

    # `shared` is the class-agnostic fallback for any stat a class block omits.
    # Every block above is complete, so it never actually fires; we publish the
    # cross-class mean anyway because it is the honest "average class" answer.
    shared = {
        d.key: round(sum(blocks[a.name][d.key] for a in ARCHETYPES) / len(ARCHETYPES), 2)
        for d in STAT_DEFS
        if d.key in blocks[ARCHETYPES[0].name]
    }

    # A perfectly on-class item is four of the class's best lines; class_fit
    # divides the weight sum by len x reference_weight, so that item scores
    # mean(top 4) / 1.5.  fit_target sits just under it.
    reference_weight = 1.5
    on_class_fit = sum(
        sum(sorted(blocks[a.name].values(), reverse=True)[:4]) / 4.0 / reference_weight
        for a in ARCHETYPES
    ) / len(ARCHETYPES)
    fit_target = round(on_class_fit * FIT_TARGET_HEADROOM, 2)

    classes: dict[str, dict] = {}
    for a in ARCHETYPES:
        entry: dict = {"role": a.role}
        if a.inherits:
            entry["inherits"] = a.inherits
        entry["weights"] = blocks[a.name]
        classes[a.name] = entry

    stat_notes: dict[str, dict] = {}
    for d in STAT_DEFS:
        if d.key in DERIVED_FORMULAS:
            note: dict = {
                "source": "derived",
                "formula": DERIVED_FORMULAS[d.key],
                "line_size": LINE_SIZE[d.key],
            }
            if d.lower_is_better:
                note["direction"] = "lower is better — the finite difference steps downward"
        else:
            note = {"source": "manual", "reason": MANUAL_REASONS[d.key]}
        stat_notes[d.key] = note

    doc: dict = {
        "version": 2,
        "default_weight": 0.25,
        "reference_weight": reference_weight,
        "star_reference_weight": 1.2,
        "fit_target": fit_target,
        "base_classes": [a.name for a in ARCHETYPES if a.inherits is None],
        "advanced_classes": {a.name: a.inherits for a in ARCHETYPES if a.inherits},
        "shared": shared,
        "classes": classes,
        "derivation_notes": {
            "generated_by": "scripts/derive_weights.py",
            "generated_at": GENERATED_AT,
            "mechanics_source": str(MECHANICS_PATH.relative_to(ROOT)),
            "manual_fallback_source": str(HAND_TABLE_PATH.relative_to(ROOT)),
            "method": (
                f"weight = 1.5 × (m / m_best) ** {GAMMA}, clamped to [0.0, 2.0], where "
                "m is the mix-weighted relative gain in the class's objectives from adding "
                "one typical line of the substat. m is a finite difference: the archetype's "
                "pipeline is evaluated at baseline and at baseline+line, then divided. "
                "The step is one line rather than one point because (a) the formulas floor "
                "and round constantly (⌊x÷2⌋, ⌊x÷3⌋, ⌊x÷5⌋, ⌊x÷10⌋, ⌊x÷30⌋), so a +1 step is "
                "quantisation noise, and (b) scoring.py multiplies the weight by a 0~1 roll "
                "fraction, so a weight prices one maxed line."
            ),
            "gamma": GAMMA,
            "fit_target_note": (
                "Recomputed, not inherited from class_weights.yaml. A perfectly on-class "
                f"4-line item scores {on_class_fit:.3f} under these weights; fit_target is "
                f"{FIT_TARGET_HEADROOM:.0%} of that. The hand-tuned 0.60 was calibrated against "
                "weights that average higher."
            ),
            "objectives": {
                "offense": "damage_flow end to end (基礎傷害 → ×(1+攻擊屬性÷100) → 傷害加成% → 暴擊 → 命中判定 → −固定防禦 → ×100÷(有效防禦+100)), auto-attack and skill channels, averaged over a 70/30 mob/evasive-boss mix, plus 反射傷害",
                "survival": "time-to-die = 最大生命 ÷ (incoming DPS − 吸血/生命虹吸/party healing)",
                "healing": "治療量 = round(係數 × (100 + 智力 + 體力) × 2.5) × (1 + 治療量%) × casts per second",
            },
            "encounter": {
                "targets": [
                    {
                        "name": t.name,
                        "share": t.share,
                        "def": t.defence,
                        "mdef": t.mdefence,
                        "flat_def": t.flat_def,
                        "flee": t.flee,
                    }
                    for t in TARGETS
                ],
                "incoming_raw_per_hit": INCOMING_RAW_PER_HIT,
                "incoming_hits_per_sec": INCOMING_HITS_PER_SEC,
                "incoming_physical_share": INCOMING_PHYSICAL_SHARE,
                "target_hit_value": TARGET_HIT_VALUE,
                "flee_reliability": FLEE_RELIABILITY,
            },
            "assumptions": [
                "damage_flow step 1 says a skill uses its own damage value while 物理攻擊力's note says 「最終傷害再乘技能倍率」; we split it as skill_base = 200 + 1.0 × 攻擊力/魔攻.",
                "The `Atk`/`Matk` substat is treated as part of 武器攻擊/武器魔攻, i.e. inside the × 1.5 of the 物理攻擊力 formula.",
                "`DefPierce` has no entry in game_mechanics.yaml, so it is NOT derived — see derivation_notes.stats.def_pierce.",
                "`Total Hit` is mapped to 命中加成% and `Total Critical Rate` to 暴擊加成%, the two multiplier slots the 命中值 / 暴擊率 formulas leave open.",
                "格擋率% gives the rate but never the size of the reduction (「擋下可大幅減傷」); a blocked hit is modelled as half damage.",
                "`Siphon Hp` and `Leech` both feed 吸血% (回復HP = 傷害 × 吸血%÷100 × 0.2 × 治療加成); `Health on hit` is 生命虹吸 (值 × (等級+體力)÷50). Both are melee/ranged only, so both are worth 0 to a magic-weapon class.",
                "`Matk per Str` is read through 屬性縮放（每10點） as +1 魔攻 per 10 力量.",
                "迴避 is discounted to 70% of face value because of 「迴避遞減（連續被打）」 and 「被控時迴避會歸零」.",
                "元素相剋, 目標元素抗性, 距離加成 and the final × 隨機(0.95~1.05) are held at 1.0 — no substat moves them.",
                "「攻速 = 200 − (武器基礎延遲相關) × … + 攻速%屬性(AtkSpd)」 elides the scaling. Adding the raw number to 攻速 makes Atk Spd the best line in the game by far (攻擊間隔 = (200 − 攻速) ÷ 50 explodes near 200), so the percentage is applied to the delay term instead: +10% = 10% shorter interval.",
                "damage_flow applies the 【暴擊】 step unconditionally, so spells are modelled as able to crit. The file never says whether 法術 can crit; if they cannot, `crit`/`crit_damage`/`total_crit_rate` should be zeroed for the magic archetypes.",
                "施法速度's extra 靈巧/智力 contribution is dropped: 「再加上 靈巧／智力／施法時間縮減 屬性 的額外縮短」 states no coefficients.",
            ],
            "archetypes": {
                a.name: {
                    "damage_kind": a.damage_kind,
                    "weapon_style": a.weapon_style,
                    "level": a.level,
                    "attributes": {k: int(v) for k, v in a.attrs.items()},
                    "class_hp_growth": a.class_hp_growth,
                    "auto_uptime": a.auto_uptime,
                    "skill_cast_time_s": a.skill_cast_time,
                    "skill_cooldown_s": a.skill_cooldown,
                    "objective_mix": a.mix,
                    "panel": panels[a.name],
                }
                for a in ARCHETYPES
            },
            "stats": stat_notes,
            "marginal_pct_per_point": per_point_report,
        },
    }
    return doc, blocks, {a.name: dict(derived_weights[a.name]) for a in ARCHETYPES}


def main(argv: list[str]) -> int:
    out_path = Path(argv[1]) if len(argv) > 1 else DEFAULT_OUTPUT
    doc, blocks, _derived = build_document()

    body = yaml.safe_dump(doc, allow_unicode=True, sort_keys=False, width=120, default_flow_style=False)
    out_path.write_text(HEADER + body, encoding="utf-8")

    # ---- diagnostics: how far the derivation moved from the hand table ----
    hand = load_class_table(HAND_TABLE_PATH)
    diffs: list[tuple[float, str, str, float, float]] = []
    for a in ARCHETYPES:
        for key, new in blocks[a.name].items():
            if key not in DERIVED_FORMULAS:
                continue
            old = round(hand.weight_for(a.name, key), 2)
            diffs.append((abs(new - old), a.name, key, old, new))
    diffs.sort(reverse=True)

    print(f"wrote {out_path}")
    print(f"\n{len(DERIVED_FORMULAS)} derived stats, {len(MANUAL_REASONS)} manual, "
          f"{len(STAT_DEFS)} total in STAT_DEFS")
    print("\n--- top 20 disagreements with data/class_weights.yaml -------------")
    print(f"{'class':13s} {'stat':20s} {'old':>6s} {'new':>6s} {'delta':>7s}")
    for _delta, cls, key, old, new in diffs[:20]:
        print(f"{cls:13s} {key:20s} {old:6.2f} {new:6.2f} {new - old:+7.2f}")

    print("\n--- top 8 derived stats per class ---------------------------------")
    for a in ARCHETYPES:
        top = sorted(
            ((k, v) for k, v in blocks[a.name].items() if k in DERIVED_FORMULAS),
            key=lambda kv: -kv[1],
        )[:8]
        print(f"{a.name:13s} " + "  ".join(f"{k}={v:.2f}" for k, v in top))

    print("\n--- panels --------------------------------------------------------")
    for a in ARCHETYPES:
        p = panel(a)
        print(
            f"{a.name:13s} atk={p['atk']:7.1f} matk={p['matk']:7.1f} "
            f"crit={p['crit_rate_pct']:5.0f}% cdmg={p['crit_damage_pct']:5.0f}% "
            f"hit={p['hit']:5.0f} flee={p['flee']:5.0f} "
            f"aspd={p['aspd']:5.0f}/{p['aspd_cap']:.0f} hp={p['max_hp']:7.0f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
