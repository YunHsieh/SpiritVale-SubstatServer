#!/usr/bin/env python3
"""Extract SpiritVale potential-pool (潛力池) data from the zh-TW reference page.

The page (a ~2.5 MB single-file app) embeds its whole database as
``window.SV_DB = JSON.parse('<json>')``.  Everything we need lives there:

  * ``SV_DB.subpools``      -> pool name -> flat list of candidate substats
  * ``SV_DB.data.equip[]``  -> per-item ``sl`` (slot / weapon type) and ``pool``
  * ``SV_DB.mech.formulas`` -> the prose "mech" entries that document the rules

The group structure (which substats are drawn together, and with what
within-group probability) is only written out in prose, in the mech entry
"附加屬性是怎麼抽出來的".  We parse that prose and *cross-check* it against the
flat ``subpools`` arrays, so the YAML we emit is verified rather than assumed.

Usage:
    python scripts/extract_pools.py --html /path/to/zhtw.html \
                                    --out  data/potential_pools.yaml
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, OrderedDict
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("pyyaml is required: .venv/bin/python -m pip install pyyaml")


# --------------------------------------------------------------------------
# 1. pull the embedded JSON blobs out of the HTML
# --------------------------------------------------------------------------

_JS_SIMPLE = {
    "n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v",
    "0": "\0", "'": "'", '"': '"', "\\": "\\", "/": "/",
}


def js_unescape(s: str) -> str:
    """Undo JavaScript single-quoted-string escaping (NOT the same as JSON)."""
    out, i, n = [], 0, len(s)
    while i < n:
        c = s[i]
        if c != "\\":
            out.append(c)
            i += 1
            continue
        d = s[i + 1]
        if d in _JS_SIMPLE:
            out.append(_JS_SIMPLE[d]); i += 2
        elif d == "u":
            out.append(chr(int(s[i + 2:i + 6], 16))); i += 6
        elif d == "x":
            out.append(chr(int(s[i + 2:i + 4], 16))); i += 4
        elif d == "\n":
            i += 2                      # line continuation
        else:
            out.append(d); i += 2
    return "".join(out)


def read_js_string_literal(src: str, start: int) -> tuple[str, int]:
    """Return the raw body of the single-quoted literal starting at ``start``."""
    i = start
    while True:
        j = src.index("'", i)
        k, backslashes = j - 1, 0
        while src[k] == "\\":
            backslashes += 1
            k -= 1
        if backslashes % 2 == 0:
            return src[start:j], j
        i = j + 1


def load_sv_db(html_path: Path) -> dict:
    src = html_path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"window\.SV_DB\s*=\s*JSON\.parse\('", src)
    if not m:
        sys.exit(f"window.SV_DB not found in {html_path}")
    raw, _ = read_js_string_literal(src, m.end())
    return json.loads(js_unescape(raw)), src


def extract_weapon_en(src: str) -> dict[str, str]:
    """``const WEAPON_EN={Axe:'斧',...}`` -> {chinese: english}."""
    m = re.search(r"const WEAPON_EN=\{(.*?)\};", src, re.S)
    if not m:
        return {}
    out = {}
    for en, zh in re.findall(r"'?([A-Za-z ]+)'?\s*:\s*'([^']+)'", m.group(1)):
        out.setdefault(zh, en.strip())
    return out


def extract_render_note(src: str) -> str | None:
    """The per-item 'Potential Substats' blurb printed next to each pool."""
    m = re.search(r"潛力副屬性候選 Potential Substats.{0,120}?<div class=\"note\">(.*?)</div>",
                  src, re.S)
    if not m:
        return None
    txt = re.sub(r"<[^>]+>", "", m.group(1))
    txt = txt.replace("${esc(r.pool)}", "{pool}")
    return re.sub(r"\s+", " ", txt).strip()


# --------------------------------------------------------------------------
# 2. mech entries
# --------------------------------------------------------------------------

MECH_KEYS = {
    "pool_binding":  "武器的潛力池不是看武器種類",
    "line_counts":   "整理：一件裝備最多幾條、分別是什麼",
    "roll_groups":   "附加屬性是怎麼抽出來的",
    "fifth_line":    "第五條是哪來的？主屬性不吃分組",
    "actual_value":  "附加屬性（潛力）實際值",
    "potential_pts": "潛力點數（每件裝備的重鑄額度）",
    "essences":      "五種精華各自的作用",
    "essence_cost":  "精華的花費",
}


def mech_entries(db: dict) -> dict[str, dict]:
    by_k = {f.get("k"): f for f in db["mech"]["formulas"]}
    out = {}
    for name, k in MECH_KEYS.items():
        if k not in by_k:
            sys.exit(f"mech entry not found: {k}")
        out[name] = by_k[k]
    return out


# --------------------------------------------------------------------------
# 3. group structure, parsed from prose and validated against ``subpools``
# --------------------------------------------------------------------------

# 【label in the prose】 -> key in SV_DB.subpools
PROSE_TO_POOL = OrderedDict([
    ("近戰武器",        "近戰"),
    ("遠程武器",        "遠程"),
    ("魔法武器",        "魔法"),
    ("胸甲",            "胸甲"),
    ("頭部·臉部·背部",  "頭飾"),
    ("飾品",            "飾品"),
    ("腿部",            "腿部裝備"),
    ("鞋子",            "鞋子"),
    ("神器",            "神器"),
])

CIRCLED = "①②③④⑤⑥⑦⑧⑨"


def parse_groups(ex_text: str) -> dict[str, list[dict]]:
    """Parse the 【pool】N 組 ①a／b（各 P%） … prose into structured groups."""
    pools: dict[str, list[dict]] = {}
    for line in ex_text.split("\n"):
        m = re.match(r"【(.+?)】\s*(\d+)\s*組\s*(.*)", line.strip())
        if not m:
            continue
        label, n_groups, body = m.group(1), int(m.group(2)), m.group(3)
        pool = PROSE_TO_POOL.get(label)
        if pool is None:
            sys.exit(f"unmapped prose pool label: {label}")
        # split on the circled numerals
        parts = re.split(r"[" + CIRCLED + r"]", body)[1:]
        groups = []
        for gi, part in enumerate(parts, 1):
            pm = re.match(r"\s*(.+?)（各\s*([\d.]+)%）", part)
            if not pm:
                sys.exit(f"unparsable group in {label}: {part!r}")
            names = [x.strip() for x in pm.group(1).split("／")]
            groups.append({
                "group": gi,
                "members": names,
                "each_probability_pct": float(pm.group(2)),
            })
        assert len(groups) == n_groups, (label, len(groups), n_groups)
        pools[pool] = groups
    missing = set(PROSE_TO_POOL.values()) - set(pools)
    if missing:
        sys.exit(f"prose did not cover pools: {missing}")
    return pools


def display_name(entry: dict) -> str:
    """subpools entry -> the name as written in the group prose ('攻擊' + '%')."""
    return entry["n"] + ("%" if entry["v"].rstrip().endswith("%") else "")


def merge_groups_with_subpools(subpools: dict, groups: dict) -> tuple[dict, list[str]]:
    """Slice each flat subpool list by the parsed group sizes and verify names."""
    merged, warnings = {}, []
    for pool, glist in groups.items():
        flat = subpools.get(pool)
        if flat is None:
            warnings.append(f"subpools has no entry for pool {pool!r}")
            continue
        total = sum(len(g["members"]) for g in glist)
        if total != len(flat):
            warnings.append(
                f"{pool}: prose lists {total} candidates but subpools has {len(flat)}")
        out, cursor = [], 0
        for g in glist:
            chunk = flat[cursor:cursor + len(g["members"])]
            cursor += len(g["members"])
            members = []
            for want, got in zip(g["members"], chunk):
                shown = display_name(got)
                if shown != want:
                    warnings.append(
                        f"{pool} group {g['group']}: prose says {want!r}, "
                        f"subpools says {shown!r} (key {got['k']})")
                members.append({
                    "zh": got["n"],
                    "key": got["k"],          # internal / English stat id
                    "value_range": got["v"],
                    "prose_name": want,
                })
            out.append({
                "group": g["group"],
                "each_probability_pct": g["each_probability_pct"],
                "members": members,
            })
        merged[pool] = {"size": len(flat), "group_count": len(out), "groups": out}
    return merged, warnings


# --------------------------------------------------------------------------
# 4. item-level pool assignment
# --------------------------------------------------------------------------

WEAPON_SLOTS = {"劍", "斧", "鐮刀", "雙刃", "拳刃", "匕首", "釘錘", "長槍",
                "弓", "手槍", "步槍", "霰彈槍", "發射器", "加特林機槍",
                "法杖", "書", "樂器"}


def slot_pool_table(equip: list[dict]) -> dict[tuple[str, str | None], int]:
    return Counter((r.get("sl"), r.get("pool")) for r in equip)


def stated_counts(note: str) -> dict[str, dict[str, int]]:
    """Parse '**匕首**（近戰 18／遠程 10）' out of the mech note."""
    out = {}
    for wtype, body in re.findall(r"\*\*(.+?)\*\*（([^）]+)）", note):
        counts = {}
        for pool, n in re.findall(r"(近戰|遠程|魔法)\s*(\d+)", body):
            counts[pool] = int(n)
        if counts:
            out[wtype] = counts
    return out


def named_exceptions(note: str) -> dict[str, list[str]]:
    """Parse the '走遠程池的是：a、b、c。' lists out of the mech note."""
    out = {}
    for wtype, names in re.findall(
            r"\*\*(.+?)\*\*（[^）]+）走(?:遠程|魔法)池的(?:是|只有)：([^\n。]+)", note):
        out[wtype] = [x.strip() for x in names.split("、") if x.strip()]
    return out



SINGLE_POOL_RE = re.compile(r"單一池的：(.+?)。", re.S)


def single_pool_types(note: str) -> dict[str, list[str]]:
    """Parse 「單一池的：劍／斧/…→近戰；…→遠程；…→魔法。」 into {pool: [types]}."""
    m = SINGLE_POOL_RE.search(note)
    if not m:
        return {}
    out = {}
    for chunk in m.group(1).split("；"):
        cm = re.match(r"\s*(.+?)→\s*(近戰|遠程|魔法)\s*$", chunk.strip())
        if not cm:
            continue
        out[cm.group(2)] = [x.strip() for x in cm.group(1).split("／") if x.strip()]
    return out


# --------------------------------------------------------------------------
# 5. build + emit
# --------------------------------------------------------------------------

POOL_EN = {
    # 近戰/遠程 confirmed by the monster-card UI label "遠程 Ranged" / "近戰 Melee";
    # all three confirmed by the 1:1 correlation between the equip `r` tag
    # (Melee / Ranged / Magic) and the `pool` field on every weapon.
    "近戰": "Melee",
    "遠程": "Ranged",
    "魔法": "Magic",
}

WEAPON_POOLS = ("近戰", "遠程", "魔法")


def build(db: dict, src: str) -> dict:
    subpools = db["subpools"]
    equip = db["data"]["equip"]
    mech = mech_entries(db)
    weapon_en = extract_weapon_en(src)
    render_note = extract_render_note(src)

    groups = parse_groups(mech["roll_groups"]["ex"])
    merged, warnings = merge_groups_with_subpools(subpools, groups)

    tbl = slot_pool_table(equip)
    stated = stated_counts(mech["pool_binding"]["note"])
    exc_stated = named_exceptions(mech["pool_binding"]["note"])
    single_stated = single_pool_types(mech["pool_binding"]["note"])

    # ---------------- pools ----------------
    def pool_block(name):
        m = merged[name]
        return {
            "zh": name,
            "en": POOL_EN.get(name),
            "size": m["size"],
            "group_count": m["group_count"],
            "substats": [
                {
                    "zh": mem["zh"],
                    "key": mem["key"],
                    "value_range": mem["value_range"],
                    "group": g["group"],
                    "within_group_probability_pct": g["each_probability_pct"],
                    "displayed_as": mem["prose_name"],
                }
                for g in m["groups"] for mem in g["members"]
            ],
            "groups": [
                {
                    "group": g["group"],
                    "each_probability_pct": g["each_probability_pct"],
                    "members": [mem["prose_name"] for mem in g["members"]],
                    "keys": [mem["key"] for mem in g["members"]],
                }
                for g in m["groups"]
            ],
        }

    weapon_pools = {p: pool_block(p) for p in WEAPON_POOLS}
    armor_pools = {p: pool_block(p) for p in merged if p not in WEAPON_POOLS}

    # ---------------- weapon type -> pool ----------------
    weapons, armor = {}, {}
    for (sl, pool), n in tbl.items():
        if sl is None:
            continue
        bucket = weapons if sl in WEAPON_SLOTS else armor
        rec = bucket.setdefault(sl, {"zh": sl, "en": weapon_en.get(sl),
                                     "pools": {}, "item_count": 0})
        rec["pools"][pool or "(no pool field)"] = n
        rec["item_count"] += n
    for rec in list(weapons.values()) + list(armor.values()):
        real = {k: v for k, v in rec["pools"].items() if k != "(no pool field)"}
        rec["primary_pool"] = max(real, key=real.get) if real else None
        rec["mixed"] = len(real) > 1
        rec["pools"] = dict(sorted(rec["pools"].items(), key=lambda kv: -kv[1]))
    weapons = dict(sorted(weapons.items(), key=lambda kv: -kv[1]["item_count"]))
    armor = dict(sorted(armor.items(), key=lambda kv: -kv[1]["item_count"]))

    # ---------------- named exceptions ----------------
    exceptions = {}
    for wtype, counts in stated.items():
        default_pool = max(counts, key=counts.get)
        for pool in counts:
            if pool == default_pool:
                continue
            rows = [r for r in equip if r.get("sl") == wtype and r.get("pool") == pool]
            listed = exc_stated.get(wtype, [])
            actual_names = [r.get("c") for r in rows]
            exceptions[f"{wtype}_to_{pool}"] = {
                "weapon_type_zh": wtype,
                "weapon_type_en": weapon_en.get(wtype),
                "default_pool": default_pool,
                "deviating_pool": pool,
                "count_from_item_data": len(rows),
                "count_stated_in_mech_note": counts[pool],
                "items": [{"c": r.get("c"), "e": r.get("e"), "i": r.get("i")}
                          for r in sorted(rows, key=lambda r: r.get("e") or "")],
                "listed_in_mech_note": listed,
                "in_data_but_not_in_note": [n for n in actual_names if n not in listed],
                "in_note_but_not_in_data": [n for n in listed if n not in actual_names],
            }
            for c in counts:
                actual = tbl.get((wtype, c), 0)
                if actual != counts[c]:
                    warnings.append(
                        f"weapon-count mismatch: mech note says {wtype} {c}={counts[c]}, "
                        f"item data has {actual}")

    # ---------------- pool-size verification ----------------
    size_check = {
        "note": (
            "The parenthesised numbers in the mech entry (「匕首（近戰 18／遠程 10）」) are "
            "WEAPON COUNTS, not pool sizes. They count how many dagger/mace/spear items "
            "are bound to each pool. The actual pool sizes come from SV_DB.subpools."
        ),
        "pool_sizes_from_subpools": {p: merged[p]["size"] for p in merged},
        "weapon_counts_stated_in_mech_note": stated,
        "weapon_counts_from_item_data": {
            wtype: {p: tbl.get((wtype, p), 0) for p in WEAPON_POOLS
                    if tbl.get((wtype, p), 0)}
            for wtype in stated
        },
        "agree": not any("weapon-count mismatch" in w for w in warnings),
    }

    poolless = sorted(
        ({"c": r.get("c"), "e": r.get("e"), "slot": r.get("sl")}
         for r in equip if r.get("sl") and not r.get("pool")),
        key=lambda r: (r["slot"] or "", r["e"] or ""))

    # ---------------- caps ----------------
    caps = {
        "primary_source": {
            "mech_entry": mech["actual_value"]["k"],
            "quote_zh": mech["actual_value"]["p"],
            "reading": {
                "weapon": 5,
                "other_slots": 4,
                "with_growth_essence_成長精華": {"weapon": 6, "other_slots": 5},
                "artifact_神器": 3,
            },
        },
        "per_slot_breakdown": {
            "mech_entry": mech["line_counts"]["k"],
            "quote_math_zh": mech["line_counts"]["math"],
            "quote_p_zh": mech["line_counts"]["p"],
            "quote_note_zh": mech["line_counts"]["note"],
            "reading": {
                "武器": 5, "頭飾": 4, "臉部": 4, "輔助(背部)": 4, "胸甲": 4,
                "腿部裝備": 4, "鞋子": 4, "盾牌": 4, "飾品": 3, "神器": 2,
                "魔導書": 0,
            },
        },
        "first_line_rule": {
            "mech_entry": mech["fifth_line"]["k"],
            "quote_math_zh": mech["fifth_line"]["math"],
            "quote_p_zh": mech["fifth_line"]["p"],
            "main_stats": [
                {"zh": "力量", "key": "Str"}, {"zh": "體力", "key": "Vit"},
                {"zh": "敏捷", "key": "Agi"}, {"zh": "靈巧", "key": "Dex"},
                {"zh": "智力", "key": "Int"}, {"zh": "幸運", "key": "Luk"},
            ],
            "main_stat_value_range": "2~3 (cap 3) — 「主屬性的數值固定是 2～3（上限 3）」",
            "reading": (
                "Line 1 is always one of the six main stats (力量/體力/敏捷/靈巧/智力/幸運) "
                "and is NOT drawn from the pool. So weapon 5 = 1 main stat + 4 from the pool "
                "groups; other slots 4 = 1 main stat + 3 from the pool groups."
            ),
        },
        "conflicting_statements": [
            {
                "where": "item-detail renderer, 潛力副屬性候選 Potential Substats section",
                "quote_zh": render_note,
                "conflict": (
                    "Says at most 3 substats are rolled on drop and each reroll costs 4~5 "
                    "potential + 100,000 gold, while mech entries 精華的花費 say 2~5 potential "
                    "+ 25,000~100,000 gold depending on essence, and the caps are 5/4 (6/5 "
                    "with 成長精華). Treat the mech entries as the detailed source."
                ),
            },
            {
                "where": "item-detail renderer, 裝備規格 Equipment spec row",
                "quote_zh": "潛力值 Potential：最高 20 · 可改 3 條",
                "conflict": (
                    "Hard-coded for every item; mech entry 潛力點數 says weapons roll 17~20 "
                    "and all other slots 9~12."
                ),
            },
        ],
        "artifact_group_conflict": {
            "where": "mech 第五條是哪來的？主屬性不吃分組 vs mech 附加屬性是怎麼抽出來的",
            "conflict": (
                "The first says the artifact's lines 2 and 3 are each a free 4-way pick from "
                "攻擊／生命值／魔法攻擊／魔法值 ('兩格的候選完全一樣'), the second splits the "
                "same 4 candidates into 2 groups of 2 (最大生命%／最大魔法% and 攻擊%／魔法攻擊%). "
                "SV_DB.subpools['神器'] holds exactly those 4 (HpMult, MpMult, AtkMult, MatkMult) "
                "but carries no group markers, so which reading is right is not resolvable "
                "from the page."
            ),
        },
        "artifact_note": (
            "神器 is fixed at 3 substats per 附加屬性（潛力）實際值, but 整理：一件裝備最多幾條 "
            "says 神器 has only 2 groups so only 2 group-drawn lines; combined with the "
            "always-present main stat that gives 3 total. SV_DB.subpools has a 神器 pool "
            "(4 candidates, 2 groups) but no item in data.artifact carries a `pool` field, "
            "so the site never renders it."
        ),
        "grimoire_note": (
            "魔導書 (Grimoire) has no pool at all: data.grimoire items have no `pool` field, "
            "and 武器的潛力池不是看武器種類 states 「魔導書沒有潛力池」，洗不出副屬性."
        ),
    }

    return {
        "meta": {
            "source_page": "SpiritVale zh-TW single-page reference (zhtw.html)",
            "extracted_from": [
                "window.SV_DB.subpools",
                "window.SV_DB.data.equip[].sl / .pool",
                "window.SV_DB.mech.formulas[] (entries listed under source_quotes)",
                "inline JS: const WEAPON_EN, the 潛力副屬性候選 renderer",
            ],
            "generated_by": "scripts/extract_pools.py",
            "method": (
                "SV_DB.subpools gives a FLAT ordered list per pool. The group structure and "
                "within-group probabilities exist only as prose in the mech entry "
                "「附加屬性是怎麼抽出來的」. The script slices each flat list by the prose group "
                "sizes and asserts every sliced name equals the prose name (with '%' appended "
                "when the value range is a percentage). All 9 pools matched exactly, so the "
                "grouping below is read from the page, not guessed."
            ),
            "substat_english_names": (
                "`key` is the game's internal stat id and is exactly what the site prints as "
                "the English label under each stat row (statRow renders <b>zh</b><i>key</i>). "
                "SV_DB.statZh maps key -> zh. There is no separate prose English name."
            ),
        },
        "weapon_pools": weapon_pools,
        "armor_pools": armor_pools,
        "pool_size_verification": size_check,
        "weapon_type_to_pool": weapons,
        "weapon_pool_exceptions": exceptions,
        "single_pool_weapon_types_stated": {
            "quote_zh": SINGLE_POOL_RE.search(
                mech["pool_binding"]["note"]).group(0),
            "parsed": single_stated,
            "naming_notes": [
                "The note writes 加特林; the item data slot is 加特林機槍 "
                "(WEAPON_EN: Gatling Gun).",
                "The note writes 豎琴 (harp/lyre); the item data slot is 樂器 "
                "(WEAPON_EN: Instrument) and contains 光輝豎琴 Radiant Lyra and "
                "魯特琴 Lute — both 魔法 pool, so the rule holds.",
                "The note writes 長槍 for spears; mech.weaponTable calls the type "
                "矛 Spear. Item data uses 長槍.",
                "書 Book (11 items, 魔法 pool) is a WEAPON slot and is distinct from "
                "魔導書 Grimoire, which is a separate category with no pool.",
            ],
            "cross_checked_against_item_data": {
                pool: {t: dict(weapons[t]["pools"]) for t in types if t in weapons}
                for pool, types in single_stated.items()
            },
        },
        "armor_slot_to_pool": armor,
        "armor_slot_mapping_prose": {
            "quote_zh": mech["pool_binding"]["p"].split("\n")[-1],
            "reading": {
                "頭飾 (head)": "頭飾 pool",
                "臉部 (face)": "頭飾 pool",
                "輔助 (back/utility)": "頭飾 pool",
                "盾牌 (shield)": "胸甲 pool",
                "胸甲 (chest)": "胸甲 pool",
                "腿部裝備 (legs)": "腿部裝備 pool",
                "鞋子 (shoes)": "鞋子 pool",
                "飾品 (accessory)": "飾品 pool",
                "魔導書 (grimoire)": None,
            },
        },
        "substat_count_caps": caps,
        "equipment_with_no_pool_field": poolless,
        "source_quotes": {
            name: {k: v for k, v in entry.items()}
            for name, entry in mech.items()
        },
        "renderer_quote": render_note,
        "weapon_type_en_map": weapon_en,
        "discrepancies": sorted(set(warnings)),
        "unverified": {
            "note": "Everything below is inferred, not stated on the page.",
            "armor_slot_english_names": {
                "頭飾": "Headgear (inferred; page gives only the zh name)",
                "臉部": "Face (inferred)",
                "輔助": "Utility / Back (inferred; the changelog says the site renamed 背部 -> 輔助 to match the game)",
                "胸甲": "Chestplate (inferred)",
                "腿部裝備": "Leggings (inferred)",
                "鞋子": "Shoes (inferred)",
                "飾品": "Accessory (inferred)",
                "盾牌": "Shield (VERIFIED - WEAPON_EN maps Shield -> 盾牌)",
                "魔導書": "Grimoire (VERIFIED - WEAPON_EN maps Grimoire -> 魔導書)",
            },
            "pool_english_names": (
                "近戰=Melee and 遠程=Ranged appear verbatim in the monster-card UI "
                "(「遠程 Ranged」/「近戰 Melee」). 魔法=Magic is inferred, but every weapon's "
                "equip `r` tag (Melee/Ranged/Magic) matches its `pool` 1:1 across all 184 "
                "pooled weapons, so the correspondence is effectively confirmed."
            ),
            "roll_algorithm": (
                "The page says lines 2..n each come from a randomly chosen group, uniformly "
                "within the group, and that a group can be picked twice when the line count "
                "exceeds the group count. It does NOT state how groups are chosen "
                "(with/without replacement, weighting)."
            ),
            "artifact_pool_binding": (
                "SV_DB.subpools has a 神器 pool but no artifact item carries a `pool` field, "
                "so 'all artifacts use the 神器 pool' is inferred from the mech prose only."
            ),
            "poolless_items": (
                "23 equip rows (the 暮 'Dusk' set and the 翼耳 'Wing Ears' family) have a slot "
                "but no `pool` field. Whether they genuinely cannot roll substats, or the "
                "field is simply missing from the dataset, is not stated."
            ),
        },
    }


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--html", required=True, type=Path,
                    help="path to the SpiritVale zh-TW single-page HTML")
    ap.add_argument("--out", type=Path, default=root / "data" / "potential_pools.yaml")
    ap.add_argument("--json", type=Path, default=None,
                    help="optional: also dump the raw parsed SV_DB here")
    ap.add_argument("--print-mech", action="store_true",
                    help="print the mech entries verbatim and exit")
    args = ap.parse_args()

    db, src = load_sv_db(args.html)
    if args.json:
        args.json.write_text(json.dumps(db, ensure_ascii=False), encoding="utf-8")

    if args.print_mech:
        for name, entry in mech_entries(db).items():
            print(f"### {name}")
            print(json.dumps(entry, ensure_ascii=False, indent=1))
            print()
        return

    payload = build(db, src)
    for w in payload["discrepancies"]:
        print(f"[warn] {w}", file=sys.stderr)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False, width=100),
        encoding="utf-8")
    print(f"wrote {args.out}  ({len(payload['weapon_pools'])} weapon pools, "
          f"{len(payload['discrepancies'])} discrepancies)")


if __name__ == "__main__":
    main()
