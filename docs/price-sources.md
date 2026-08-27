# SpiritVale item price sources — tested inventory

**Verification date:** 2026-08-27 (all probes run live on this date, ~35 requests total)
**Probe method:** `curl` with browser `User-Agent` and `Referer: https://spiritvalemarket.com/`; Inertia probes additionally sent `X-Inertia: true` and `X-Inertia-Version: 3a51cd3445b95336a4db5a6537b23476`.

## Headline finding

> **No reachable source currently returns a populated live player-market price.**
> Every live market surface (vending listings, price history, health counters) is reachable, returns HTTP 200, and is **empty**. The only *actual numeric prices* obtainable today are **6 static NPC vendor prices** (refine materials) scraped from the zh-TW fan site, plus a set of **economy formula constants** (fees, essence recast costs). See "What actually has numbers today".

---

## 1. spiritvalemarket.com (the market aggregator)

| # | URL | Method | Params | Auth | Response shape | Status 2026-08-27 | Reliability note |
|---|-----|--------|--------|------|----------------|-------------------|------------------|
| 1 | `https://spiritvalemarket.com/api/catalog` | GET | none | none | `{equipment[473], artifacts[27], cards[255], gems[129], consumables[27], materials[41]}`; item keys: `name, slug, icon, equipmentType, isBoss, slots, slot, affix, description, statsPrimary, statsSecondary, stats, statsFullSet, maps, drops, crafting, count` | **200, 1,584,739 B, LIVE** | Rock solid, but **contains no price field of any kind** (verified by exhaustive key census — `price/zeny/cost` = 0 hits). Identity/metadata source only. Cloudflare D1-backed with a `catalog:v3:last-good` cache. |
| 2 | `https://spiritvalemarket.com/api/vending` | GET | `filterType` ∈ `equipment\|cards\|gems\|materials\|consumables` (optional), `filterName` (optional substring) | none | Inertia envelope: `{component:"game/VendingPage", props:{errors, vending}, url, version, cache:{hit,key,updatedAt,ttlSeconds:60}}`. When populated `props.vending` is `{shops:[{name, characterName, map, server, itemInfo:{price, count, refine}}]}` | **200, ~300–350 B, EMPTY** (`props.vending` is `[]` for every filter tried: no filter, `equipment`, `materials`, `cards`) | **The only live player-price source that exists.** Thin 60 s-cached proxy of `https://spiritvale.info/game/vending`. Empty because the *upstream game* has zero active vending shops right now, not because of a proxy fault. Note the shape flips: `[]` when empty vs `{shops:[…]}` when populated — consumers must handle both. |
| 3 | `https://spiritvalemarket.com/api/price-history` | GET | `item` (required, display name), `type` (optional kind) | none | `{rows:[], dailyRows:[], ranges:{hourlyDays:7, dailyDays:30}}`. Row fields (per client code): `lowestPrice`/`lowest_price`, `sampledAt`/`sampled_at`/`sampleHour`, `listingCount`/`listing_count` | **200, 67 B, EMPTY** (tested `Knife/equipment` and `Lunaris Shard/materials`) | Derived table — it is populated by sampling #2, so it stays empty as long as #2 is empty. `/api/debug/health` confirms `priceHistory.rows = 0`, `lastSampledAt = null` globally, so this is empty for *all* items, not just the ones probed. |
| 4 | `https://spiritvalemarket.com/api/debug/health?debug=1` | GET | `debug=1` | none | `{generatedAt, d1:{bound,ok}, cache:{key,bytes,updated_at}, priceHistory:{rows, sampleHours, lastSampledAt, dailyRows, dailySampleDays, lastDailySampledAt}, checks:[{label, ok, ms, shops/equipment/cards/rows}]}` | **200, 486 B, LIVE** — reports `Vending API ok, shops: 0, equipment: 0, cards: 0`; `priceHistory.rows: 0`; `Equipment DB 473 rows`; `Cards DB 252 rows` | **Best single "is there any price data at all?" oracle.** One cheap request tells you whether polling #2/#3 is worth it. `cache: no-store`. Use this as the collector's gate. |
| 5 | `https://spiritvalemarket.com/api/world` | GET | none | none | `{maps[48], monsters[262]}` | **200, 977,331 B, LIVE** | No prices. Drop/map data only. |
| 6 | `https://spiritvalemarket.com/api/leaderboards` | GET | none | none | `{bossKills:[]}` | **200, 16 B, EMPTY** | No prices, and empty anyway. |
| 7 | `https://spiritvalemarket.com/api/build-simulator` | GET | none | none | `{classes[15], classSkillTrees{15}, skillMap{208}}` | **200, 141,679 B, LIVE** | No prices. `cost` fields present (397) are **skill-point** costs, not gold. |
| 8 | `https://spiritvalemarket.com/api/character` | GET | `q` (character name) | none | unknown | **HTTP 500** (`error code: 1101`, Cloudflare Worker exception) on `q=test` | Broken for arbitrary input; not a price source regardless. |
| 9 | `https://spiritvalemarket.com/api/builds` | POST / GET | POST `{build}` → `{code}`; GET `/api/builds/{code}` → `{build}` | none | short-link store | not exercised (write endpoint) | Build sharing. No prices. |
| 10 | `https://spiritvalemarket.com/assets/known-items.json` | GET | `v` cache-buster | none | array of item ids, used for "new item" badges | **200, 103,710 B, LIVE** | No prices. |
| 11 | `https://spiritvalemarket.com/assets/patch-notes.json` | GET | `v` cache-buster | none | `[{date, title, body}]` | **200, 5,043 B, LIVE** | No prices. Useful only to detect upstream schema changes. |

**Enumeration completeness:** `https://spiritvalemarket.com/app.js?v=20260718-encoding-fix-1` (258,839 B) was downloaded and every `fetch()` call site extracted. The endpoints above (#1–#11) are the **complete** set the client uses — there are no other `/api/...` paths in the bundle.

## 2. spiritvale.info (Laravel + Inertia upstream)

Inertia version string as of today: `3a51cd3445b95336a4db5a6537b23476`.

| # | URL | Method | Params / headers | Auth | Response shape | Status 2026-08-27 | Reliability note |
|---|-----|--------|------------------|------|----------------|-------------------|------------------|
| 12 | `https://spiritvale.info/game/vending` | GET | `filterType`, `filterName`; Inertia headers optional | none | HTML with `data-page` (props: `errors, filterType, filterName` — **no `vending`**, it is a *deferred* prop) or, with `X-Inertia: true`, JSON `{component, props:{errors, vending}, …}` | **200, 1,198 B HTML / 206 B partial, EMPTY** (`vending: []`) | **The true origin of all player prices.** The deferred-prop partial request (`X-Inertia-Partial-Component: game/VendingPage`, `X-Inertia-Partial-Data: vending`) works and returns the same empty array — confirming the emptiness is server-side game state, not a proxy artifact. Going direct skips spiritvalemarket's 60 s cache but adds no data today. |
| 13 | `https://spiritvale.info/game/statistics` | GET | Inertia headers | none | `{gameStats:{TotalBossKills, MaxBossKills, TotalMonsterKills, MaxMonsterKills, TotalPlaytime, MaxPlaytime, CharacterCount}}` | **200, 389 B, LIVE + populated** (e.g. `CharacterCount: 336071`) | Populated, but **no economy/price figures**. Good liveness canary for the upstream. |
| 14 | `https://spiritvale.info/equipment/{slug}` | GET | Inertia headers | none | `{equipment:{Slug, GameId, DisplayName, Description, Type, PrimaryStats, SecondaryStats, drops, …}}` | **200, 6,001 B, LIVE** (`equipment/abyss-shard`) | **No price field.** Raw stat data (richer than `/api/catalog`'s pre-rendered HTML stat strings) but price-free. |
| 15 | `https://spiritvale.info/materials/{slug}` | GET | Inertia headers | none | `{material:{Slug, GameId, DisplayName, Description, icon, drops}}` | **200, 2,990 B, LIVE** (`materials/larva`) | **No price field.** |
| 16 | `https://spiritvale.info/build/manifest.json` | GET | none | none | Vite manifest, 93 entries | **200, 45,041 B, LIVE** | Not data — used here for route discovery. |

**Route enumeration:** `https://spiritvale.info/build/assets/inertia.entrypoint-PhLF5lYY.js` (320,311 B) lists **all 74 page components**. The complete set is: `HomePage(New)`, `ClassListPage`, `BuildSimulatorPage`, `WorldMapPage`, `GameStatisticsPage`, `ServerStatusPage`, `FaqPage`, `GuidePage(s)`, `TeamPage`, `LegalPage`, `ExamplePage`, `Account/{AccountPage,KofiPage,LoginPage}`, `content/VideosPage`, `database/{Artifacts,Card,Cards,Consumable,Consumables,EquipmentList,Equipment,Gem,Gems,Map,Maps,Material,Materials,Monster,Monsters,Skill,Skills}Page`, `game/{CharacterPage,LeaderboardsPage,VendingPage}`, and 33 `wiki/*Page` prose pages.
**Only `game/VendingPage` carries any price field.** The compiled `VendingPage-1nfyltVp.js` chunk was inspected and is the sole chunk containing `price`/`itemInfo`/`shops` tokens; `EquipmentPage`, `MaterialPage`, `GameStatisticsPage`, `Non-Player_CharacterPage` chunks contain **zero** price/shop/vendor/gold tokens. `https://spiritvale.info/api/*` does not exist (404).

## 3. Third-party builders

| # | URL | Status 2026-08-27 | Finding |
|---|-----|-------------------|---------|
| 17 | `https://www.svbuildsim.com` | **HTTP 503 — "This service has been suspended by its owner."** | Dead. Remove from consideration. |
| 18 | `https://spirit-vale-builder.base44.app` | **200, 8,234 B** | Alive. Bundle `/assets/index-Bwie67fj.js` (2,029,645 B) inspected: **zero** occurrences of `price`/`Price`/`vendor`/`zeny`; the 5 `gold` hits are CSS colour-name constants. Backend is generic base44 (`/api/apps/{id}/entities/{Entity}`, `functions/shareBuild`) storing user builds only. The app *links out* to `https://spiritvalemarket.com/` for market data — i.e. it is a consumer of source #2, not an independent one. **Not a price source.** |

## 4. Static / offline: zhtw.html (繁中 fan site, 2,529,110 B)

The page embeds five `JSON.parse('…')` blobs on `window`: `SV_DB` (the item database), `SV_NPCSVC` (NPC services per town), `SV_ZM` (zone maps), `SV_ZMA` (zone name aliases), `SV_DATA` (world grid/monsters).

| # | Source | Shape | Status | Reliability note |
|---|--------|-------|--------|------------------|
| 19 | `SV_DB.data.material[].vd` | `{"w": vendor_zh, "p": gold_price}` | **6 items** | **Exhaustively verified.** A full recursive key census over all 18 `SV_DB.data` categories (equip 611, card 329, gem 129, artifact 180, grimoire 84, passive 38, skill 290, monster 332, status 187, material 282, box 31, set 113, cosmetic 587, pet 29, archetype 33, subclass 19, map 59) found `vd` **only** on `material`, exactly 6 times, and found **no other price-shaped key at any depth** — crafting recipes (`cr[].m[].n/q`, `cr[].w`) carry material quantities but **no gold cost**. The earlier "crude regex found ~6" was correct: 6 is the true total, not an undercount. |
| 20 | `SV_NPCSVC[town][].sl[]` | `{"n": name_zh, "p": gold_price, "e": name_en}` | **12 rows = the same 6 items**, sold by **Material Merchant (材料商人)** in **Nevaris** and **Port Town** | Independent corroboration of #19 with identical prices. The only 3 NPC types in the whole dataset are Craftsman (×40), Master (×14) and Material Merchant (×2); only Material Merchant has a `sl` (shop list). |
| 21 | `SV_DB.mech.formulas` | `[{g, k, math, ex, note, p}]`, 85 entries | **9 gold-bearing entries** | Static economy constants (fees and service costs), not item prices. Transcribed below. |

### Extracted → `data/npc_prices.json`

6 rows, shape `[{name_en, name_zh, vendor, price, vendor_zh, currency, category, towns, note_en, note_zh, source}]`:

| name_en | name_zh | vendor | price (gold) | towns | effect |
|---|---|---|---|---|---|
| Gravion Shard | 重石碎片 | Material Merchant | 1,000 | Nevaris, Port Town | Refines armor +1→+6 |
| Lunaris Shard | 月華碎片 | Material Merchant | 1,000 | Nevaris, Port Town | Refines artifacts +1→+6 |
| Vulkanite Shard | 火山岩碎片 | Material Merchant | 1,000 | Nevaris, Port Town | Refines weapons +1→+6 |
| Gravion Chunk | 重石塊 | Material Merchant | 15,000 | Nevaris, Port Town | Refines armor +7→+9, safe +1→+6 |
| Lunaris Chunk | 月華塊 | Material Merchant | 15,000 | Nevaris, Port Town | Refines artifacts +7→+9, safe +1→+6 |
| Vulkanite Chunk | 火山岩塊 | Material Merchant | 15,000 | Nevaris, Port Town | Refines weapons +7→+9, safe +1→+6 |

### Economy constants also present (gold, but service fees — not stored in `npc_prices.json`)

**精華 / Essence recast costs** (paid to 神器師 *Artificer*, per reroll — potential points + gold):

| Essence (zh) | Potential cost | Gold cost |
|---|---|---|
| 流動 (Flow) | 2 | 25,000 |
| 成長 (Growth) | 3 | 35,000 |
| 毀滅 (Ruin) | 4 | 45,000 |
| 重生 (Rebirth) | 5 | 55,000 |
| 混沌 (Chaos) | all remaining | 100,000 |

Listed potentials are minimums (average ≈ +0.5 more). Separately, an Artificer substat line costs **4–5 potential + 100,000 gold**; item potential pools run ~17–20 per instance.

**Vending / marketplace fees** — directly relevant to any price normalisation:
- Listing fee (charged up front, blocks listing if unaffordable): `unit_price × qty × 5%`
- Sale fee: seller nets `sale_amount × 90%` (10% cut)
- Stall rental: **200,000 gold per 48 h**
- Max 60 simultaneous listings per stall; unit price range **1 – 1,000,000,000 gold**
- Card/gem removal fee: `(refine_level + 4) × 5000 gold`
- Arena: win 20,000 gold + 2 material boxes; loss 10,000 gold + 1 box
- Waypoint teleport: free

*(Caveat: zhtw.html is a static third-party fan snapshot with no fetch endpoint and no version stamp. Treat as a manually-refreshed offline dataset; re-download and re-diff periodically.)*

---

## What actually has numbers today

| Category | Populated right now? |
|---|---|
| Live player-shop listings | **No** — 0 shops across every filter, at both the proxy and the origin |
| Historical price series | **No** — 0 hourly rows, 0 daily rows, `lastSampledAt: null` |
| NPC vendor prices | **Yes** — 6 items, static, from zhtw.html (now in `data/npc_prices.json`) |
| Economy constants (fees, essence, refine services) | **Yes** — static, from zhtw.html `SV_DB.mech.formulas` |
| Anything from svbuildsim / base44 builder | **No** — one suspended, one price-free |

## Recommended collection strategy

1. **Gate every poll on the health oracle.** Poll `GET /api/debug/health?debug=1` (486 B, ~1 request) on a **10-minute** cadence. Only when `checks[label="Vending API"].shops > 0` do you fan out to per-item vending calls. This is the cheapest way to avoid hammering a market that is currently empty, and it also surfaces `priceHistory.rows` so you know the moment the upstream starts sampling.
2. **When shops appear, sweep by `filterType`, not by item.** `GET /api/vending?filterType={equipment|cards|gems|materials|consumables}` with **no `filterName`** returns the whole board for that kind in 5 requests instead of ~950 per-item ones. Respect the server's own 60 s cache TTL — polling faster than once a minute returns identical data. Parse defensively: `props.vending` is `[]` when empty and `{shops:[…]}` when populated.
3. **Keep your own history table.** Do not rely on `/api/price-history` — it is a derived table that has never been populated (`lastSampledAt: null`). Snapshot your own `filterType` sweeps into local storage with `(item, type, price, count, refine, server, map, sampled_at)`; you will have data before the upstream does. Mirror their field names (`lowestPrice`, `sampledAt`, `listingCount`) so you can swap to their feed later without a migration.
4. **Prefer the proxy over the origin.** `spiritvalemarket.com/api/vending` adds a 60 s cache and a stable JSON contract in front of `spiritvale.info/game/vending`. Hit the origin's Inertia deferred-prop endpoint only as a fallback when the proxy errors — and pin `X-Inertia-Version` from a fresh page load, since a version mismatch triggers an Inertia redirect rather than JSON.
5. **Treat catalog and prices as separate pipelines.** `/api/catalog` (1.5 MB) is the item identity/metadata spine and changes rarely — fetch daily and cache; join prices onto it by `name`. Never re-pull it per price request.
6. **Seed the price table with the static floor.** Load `data/npc_prices.json` as an authoritative NPC-vendor floor for the 6 refine materials (a player listing below 1,000/15,000 gold is arbitrage or an error). Apply the marketplace fee constants above when computing what a seller actually nets.
7. **Set a schema tripwire.** Watch `/assets/patch-notes.json` and the `version` field in the vending envelope (`3a51cd3445b95336a4db5a6537b23476`); a change in either is the signal to re-run this endpoint audit.
