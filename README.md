# SpiritVale 詞條評分伺服器

> 用 Python 重做《SpiritVale》詞條（副屬性）品質判定，但把「好」拆成**四個互不干擾的軸**，
> 並把稀有度從估算改成**用遊戲公式算出來的機率**。

靈感來自 [SpiritVale-SubstatHUD](https://github.com/sky919247us/SpiritVale-SubstatHUD)
（BepInEx C# mod，遊戲內背包直接標星號）。這個專案不是它的移植版 ——
Python 沒辦法 hook IL2CPP 遊戲畫面，所以改成**後端服務**：
記錄裝備、算星級、收集擺攤價格，並開放 REST API 給任何前端／腳本／Discord bot 使用。

---

## 為什麼要拆成四個軸

原版 mod 只給一個星級，判準是「滿素質」——有幾條詞條頂到區間上限。
它的 README 自己就點出這個判準會自我矛盾：

> roll 50 → 顯示 +3　／　roll 100 → 顯示 +3　← 兩者看起來完全一樣

問題不只在這裡。實際上有四個獨立的問題被壓成了一個數字：

| 陳述 | 反例 |
|---|---|
| 詞條好 ⇒ 這件好 | 每條都滿值，但全是狂戰士用不到的智力 |
| 屬性對 ⇒ 這件好 | 詞條全是對的類型，但每條都滾在下限 |
| 滿值 ⇒ 稀有 | `力量 +2~3` 滾到 3 的機率是 **1/2**，三條全滿只有 1/8 |
| 稀有 ⇒ 值錢 | 稀有是機率，值錢是市場，兩者資料來源完全不同 |

所以這裡給**四個軸，各自 0~5 星**：

| 軸 | 問的問題 | 資料來源 | 隨職業變動 |
|---|---|---|---|
| **詞條品質** | 在自己的區間裡滾得好不好 | 顯示值 + 上限，或內部 roll | ❌ |
| **屬性價值** | 這些屬性對這個職業有沒有用 | 職業權重表 | ✅ |
| **稀有度** | 這一組結果出現的機率多低 | 潛力池機率 × 品質分佈 × 掉落率 | ❌ |
| **熱門程度** | 市場上多少人要 | 擺攤掛單／價格趨勢 | ❌ |

`overall` 是四軸加權後的總分，只用來排序；**要做決策請看個別軸**。
某個軸沒資料時它會誠實回報 `confidence: "unknown"` 並把權重重新分配給其他軸，
而不是給 0 分拖低總分。

---

## 這個專案憑什麼算得比較準

### 官方公式：min 不是獨立的

從[繁中資料站](https://spiritvale-zhtw.pages.dev/#t=mech)挖到遊戲真正的公式：

```
實際值 = 屬性上限 × (0.667 + 0.333 × 品質% ÷ 100)
```

也就是**下限永遠是上限的 2/3**，洗再爛都有 2/3。而且「品質」是 **0~100 的 101 種等機率整數**。

這條公式可以拿實際觀察到的區間反覆驗證：

| 遊戲裡看到的區間 | `上限 × 2/3` | 相符 |
|---|---|---|
| `力量 +2~3` | 3 × 2/3 = 2 | ✅ |
| 神器 `1~2%` | 2 × 2/3 = 1.33 → 1 | ✅ |
| `魔力消耗 -7~-10` | −10 × 2/3 = −6.67 → −7 | ✅ |
| `暴擊 +7~10` | 10 × 2/3 = 6.67 → 7 | ✅ |
| `命中 +13~20` | 20 × 2/3 = 13.3 → 13 | ✅ |
| `攻擊 +3~5` | 5 × 2/3 = 3.33 → 3 | ✅ |

原版 mod 1.2.0 修過一個 bug：`MpCost` 的區間是 `min=-7, max=-10`，上限比下限小，
比較式會誤判成滿值。那不是遊戲的例外設計，**就是同一條公式代入負數上限的結果**，
所以這裡不需要為減益詞條寫特例，只需要有號數運算。

### 因此「滿素質」的含金量差很多

因為顯示值是連續品質**四捨五入**後的結果，同樣一個「滿」代表的資訊量完全不同：

| 顯示 | 上限 | 反推品質 | 「滿」的意義 |
|---|---|---|---|
| `力量 +3` | 3 | **50 ~ 100%** | 一半機率就滿，幾乎沒資訊 |
| `命中 +20` | 20 | **97.5 ~ 100%** | 真的稀有 |

所以 API 回的每一條詞條都附上 `quality_low` / `quality_high` 這個**區間**，
而不是假裝知道確切的 roll。`display_steps ≤ 2` 時還會額外加警語。

### 稀有度 = 類型機率 × 數值機率

最大的發現是**潛力池**（`window.SV_DB.subpools`）。遊戲不是從一大包詞條裡均勻抽：

- 第 1 條**永遠**是六個主屬性之一（力敏體智靈幸），不從池裡抽 → 特定主屬性 = 1/6
- 其餘每條：先抽一個「組」，再在組內均勻抽

近戰池有 4 組 13 條。`暴擊` 在一個 5 人組裡 → `1/4 × 1/5 = 5%`；
`攻擊%` 在一個 2 人組裡 → `12.5%`。**想要特定那一條，難度差 2.5 倍**，
而這件事光看滾出來的數值是完全看不出來的。

於是稀有度可以分開報告，這才有可操作性：

```
一把近戰武器滾出「暴擊滿值 + 攻擊%滿值」
  類型都對:   1 / 160
  數值都滿:   1 / 21
  兩者同時:   1 / 3,291
```

**類型比數值難 8 倍** —— 所以該先用毀滅精華洗類型，而不是狂點流動精華洗數值。

精煉也是真實機率，不是拍腦袋的加分。`成功率 = (10 − 目前等級) × 10%`：

| 精煉 | 無保底 | 用安全精煉材料 |
|---|---|---|
| +5 | 1 / 3.3 | — |
| +7 | 1 / 17 | 1 / 2.5（塊保 +1~+6） |
| +10 | **1 / 2,756** | 1 / 10（水晶保 +7~+9） |

### 稀有度怎麼歸一

「這件裝備的確切樣子」機率永遠極小，直接拿絕對機率當分數會全部擠在底部。
所以分數是**跟「同一個池、同樣條數的裝備，理論上最好能滾成什麼」比**
（每條都是該池最難抽的類型，且品質 ≥ 90）。

這樣做順便解決兩件事：

- **條數不會灌水** —— 5 條的聯合機率必然低於 3 條，但基準也跟著升高，
  所以同樣的每條運氣會得到接近的分數（測試 `test_rarity_is_not_inflated_by_substat_count` 鎖住這點）
- **窄區間不會偽裝成稀有** —— 神器全滿是 1/21，基準 1/4,644

實際跑出來的分佈：

| 情境 | 詞條品質 | 稀有度 | 為什麼 |
|---|---|---|---|
| 神器全滿 | ★★★ | ★ | 看起來完美，但只有 1/21 |
| 垃圾 +0 | （無） | ★★ | 數值爛，但這組**類型組合**本身難湊 |
| 好貨 +7（3 條） | ★★★★ | ★★ | 值滿了，但精煉與類型還不極端 |
| 神裝 +10（4 條） | ★★★★ | ★★★★ | 兩邊都硬 |
| **鞋子全滿** | ★★★★ | ★ | 鞋子池 4 組各只有 1 條 → **必定命中**，設計上就不可能稀有 |

最後那列是個意外的驗算：鞋子在遊戲設計上就洗不出稀有組合，模型自己算出了這件事。

### 而且池不是看武器種類

```
匕首（近戰 18／遠程 10）走遠程池的是：苦無、利刃苦無、…、風魔手裏劍
釘錘（近戰 8／魔法 10）走魔法池的是：光輝權杖、…、黃金錘
```

所以「同樣是匕首」洗得到的東西可能完全不同，池是綁在**單一物品**上的：

```
Abyss Shard  -> 近戰池   （洗得到 連鎖，洗不到 射程）
Kunai        -> 遠程池   （洗得到 射程，洗不到 連鎖）
```

伺服器會據此驗證輸入：填了一條該池根本產不出來的詞條，它會直接告訴你。

---

## 發布給 Windows 玩家

打包成便攜版 zip，玩家不需要裝 Python，也**不會安裝任何東西到遊戲資料夾**。

在 **Windows** 上執行（PyInstaller 不能跨平台編譯，macOS/Linux 上建不出 .exe）：

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

會產出 `dist\SpiritVale詞條評分_便攜版.zip`，裡面是：

```
SpiritValeSubstat.exe      主程式（含 Python runtime）
一鍵啟動.bat               玩家雙擊這個
一鍵移除.bat               說明「直接刪資料夾」
使用說明.txt               完整中文說明
LICENSE.txt
data/
  class_weights.yaml       玩家可以自己調權重
  potential_pools.yaml
  spiritvale.db            首次啟動後產生，存玩家記錄
```

玩家流程：解壓縮 → 雙擊「一鍵啟動.bat」→ 瀏覽器自動打開 `http://127.0.0.1:8770/`。

### 打包上的幾個決定

- **one-folder 而非 one-file**：one-file 每次啟動都要解壓到暫存目錄，慢，而且更容易被防毒誤判。
- **不用 UPX 壓縮**：UPX 壓過的 exe 被防毒攔截的機率高很多。
- **保留主控台視窗**：啟動失敗時玩家看得到完整錯誤訊息可以回報，
  否則只會看到黑框一閃而過。
- **資料放在 exe 旁邊**：PyInstaller 的解壓目錄關掉程式就被清空，
  資料庫放那裡會導致玩家記錄消失。`launcher.py` 明確處理了這件事。
- **自動找空 port**：8770 被佔用就往後找，避免和其他程式打架。

### 發布前一定要做

`build_windows.ps1` 會先跑測試才打包，但 zip **必須在一台乾淨的 Windows 上實測**
（解壓縮 → 雙擊 → 確認瀏覽器打得開、評分算得出來）再發布。
開發機上有 Python 和一堆 DLL，測不出缺件的問題。

---

## 安裝（開發用）

給自己跑或改程式用；玩家請看上面的便攜版。

```bash
git clone <this repo> && cd spiritvale-substat-server
python3 -m venv .venv && .venv/bin/pip install -e ".[dev]"
cp .env.example .env          # 可選，預設值就能跑
.venv/bin/svsub initdb
```

需要 Python 3.11+。預設 SQLite，把 `SVSUB_DATABASE_URL` 指向 Postgres 也可以，其他都不用改。

---

## 快速開始

```bash
# 1. 把上游 952 件物品目錄抓下來（約 2 秒）
svsub market sync-catalog

# 2. 評一件裝備
cat > sword.json <<'EOF'
{
  "item_name": "Abyss Shard",
  "equipment_type": "Dagger",
  "refine": 7,
  "substats": [
    {"stat": "Agi",  "value": 3,  "max": 3},
    {"stat": "Crit", "value": 11, "max": 12},
    {"stat": "Atk",  "value": 15, "max": 20}
  ]
}
EOF
svsub rate sword.json --class Shinobi --mode blend

# 3. 這件到底誰該用
svsub rate sword.json --all-classes

# 4. 開伺服器 —— 網頁介面在 /，API 文件在 /docs
svsub serve
```

`svsub rate` 的輸出：

```
★★★ 優秀   詞條 ★★   屬性 ★★★   稀有 ★★★   熱門 —   滿素質 2/4   Roll 70%   Shinobi 適配 72%

  詞條品質      ★★        0.60   (high)
  屬性價值      ★★★       0.75   (high)
  稀有度       ★★★       0.68   (high)
  熱門程度      —          —     (unknown)

  ★★★★★   Agi             滿  品質  81~100%  權重 1.60  1 / 4.0
  ★       Crit                品質  63~ 88%  權重 1.50  1 / 2.5
  -       Atk                 品質  18~ 33%  權重 1.20  1 / 1.3
```

---

## 商城價格：目前的真實狀況

**SpiritVale 沒有官方公開 API。** 社群站 `spiritvalemarket.com` 是唯一可行來源，
它自己提供物品目錄，並代理 `spiritvale.info` 的擺攤掛單。

| Endpoint | 內容 | 2026-08-27 狀態 |
|---|---|---|
| `GET /api/catalog` | 全物品資料庫（952 件） | ✅ 有資料，1.5 MB |
| `GET /api/world` | 地圖／怪物／掉落表 | ✅ 有資料 |
| `GET /api/vending?filterType=&filterName=` | 擺攤即時掛單 | ⚠️ **回空** |
| `GET /api/price-history?item=&type=` | 7 日時價 + 30 日日低 | ⚠️ **回空** |
| `GET /api/debug/health?debug=1` | 上游健康度 | ✅（回報 `shops: 0`） |

掛單的 schema（從該站 `app.js` 反推）：

```jsonc
{ "props": { "vending": { "shops": [
  { "name": "攤位名", "characterName": "角色", "map": "地圖", "server": "伺服器",
    "itemInfo": { "price": 250000, "count": 2, "refine": 7 } }
]}}}
```

> ⚠️ 空的時候 `props.vending` 是 `[]`，有資料時是 `{"shops": [...]}` —— 型別會變，client 兩種都處理了。

價格現在是空的（遊戲交易系統改版重寫），所以：

- **熱門程度軸誠實回報 `unknown`**，不會拿 0 分假裝有答案
- `svsub market poll-prices` 現在跑起來是 0 筆，但一有資料就會開始累積
- 歷史資料存在**自己的表**裡（欄位名刻意對齊上游的 `lowestPrice` / `sampledAt` / `listingCount`，
  以後上游活了可以無痛切換）
- 唯一現在就有的真實數字是 6 筆 NPC 固定價（`data/npc_prices.json`），可當套利地板

完整的 21 個 endpoint 清單與收集策略在 [`docs/price-sources.md`](docs/price-sources.md)。

### 為什麼是空的（2026-08-27 覆查）

不是爬蟲壞掉，四個獨立證據指向同一件事：

| 檢查 | 結果 |
|---|---|
| `/api/debug/health` | `shops: 0`、7 個類別全空、`lastSampledAt: null` |
| 上游自己回報來源狀態 | `Vending API ok: **true**` —— 來源有回應，只是回空 |
| [社群 2026-08-10 問同樣問題](https://forum.gamer.com.tw/C.php?bsn=85861&snA=650) | 唯一回覆：「直接遊戲內交易所搜尋就好啦」，沒人給得出網站 |
| `spiritvalemarket.com` 公告 | 「等待官方 API 或可靠來源」 |

而且[遊戲內建的搜尋本身也不完整](https://forum.gamer.com.tw/C.php?bsn=85861&snA=566) ——
有玩家找不到自己知道存在的斧頭，全名搜不到、打前半段英文才找得到。

**唯一有即時價的地方是遊戲自己的後端**，但那要攔截你帳號的已驗證封包。
遊戲規章第 2 條明文禁止第三方工具修改遊戲，原版 mod 也刻意停在「不送封包」這條線上，
所以這個專案**不做**，也不會提供做法。

### 三條實際可行的路

**1. 手動記錄（現在唯一拿得到真實價格的方式）**

```bash
# CSV：item_name 與 price 必填，其餘選填
cat > prices.csv <<'EOF'
item_name,kind,price,refine,shop,server
Abyss Shard,equipment,4200000,7,狂戰士專賣,Asia
Abyss Shard,equipment,3800000,7,便宜賣,Asia
EOF
svsub market import-prices prices.csv
```

或用 API（適合接 Discord bot／自動化）：

```bash
curl -s localhost:8000/market/prices -H 'content-type: application/json' -d '[
  {"item_name":"Abyss Shard","kind":"equipment","price":4200000,"refine":7}
]'
```

手動記的價格存進**同一張表**、標記 `source="manual"`，
所以熱門程度軸、價格歷史、同類中位數全部照常吃得到，沒有特例分支。
同一件（同價、同精煉、同攤位、24 小時內）會自動去重，
重複貼同一頁交易所不會灌高掛單數而扭曲稀缺度。

> 熱門程度需要**同類別多個物品**才算得出中位數。只記一件的話，
> 那件自己就是中位數，`price_level` 會固定是 0.5 —— 記越多才越準。

**2. 讓 poller 等著**

已經寫好了，用上游健康度當閘門，一有 `shops > 0` 就開始累積，不用改任何東西：

```bash
svsub market status                      # 先看上游活了沒
svsub market poll-prices --interval 900  # 每類別掃一次，5 個請求涵蓋整個交易所
```

歷史表的欄位刻意對齊上游命名（`lowestPrice` / `sampledAt` / `listingCount`），
上游活過來可以無痛切換。

**3. NPC 固定價當地板**

```bash
svsub market seed-npc-prices    # 6 筆，精煉材料
```

沒人會賣得比 NPC 便宜，所以這是套利的下界。

---

## 擺攤交易所手續費

商城收兩次錢，都是遊戲明文常數：

```
上架費   = 單價 × 數量 × 5%      掛上去當下就扣，不退
成交手續費 = 成交金額 × 10%
攤位租金  = 200,000 金 / 48 小時
上限     = 同時 60 件，單價 1 ~ 1,000,000,000
```

上架費**不退**這件事讓開高價變得真的很貴：

```bash
$ svsub sale-price 1000000 --stall-listings 1
開價 1,000,000 x1 = 1,000,000｜上架費 -50,000｜成交費 -100,000｜攤位分攤 -200,000｜實收 650,000（65.0%）

$ svsub sale-price 1000000 --stall-listings 60
開價 1,000,000 x1 = 1,000,000｜上架費 -50,000｜成交費 -100,000｜攤位分攤 -3,333｜實收 846,667（84.7%）
```

只掛一件就租攤位，實收只有 65%。另外重掛五次沒賣掉 = 白燒 25 萬。

---

## 潛力與精華

每件裝備撿到時就決定一份**潛力點數**，用完就不能再洗：

| | 潛力 | 詞條上限 |
|---|---|---|
| 武器 | 17 ~ 20 | 5 條（成長精華後 6） |
| 防具 | 9 ~ 12 | 4 條（成長精華後 5） |
| 神器 | — | 固定 3 條，不能洗 |
| 魔導書 | 有數字但沒有池 | 0 條 |

| 精華 | 作用 | 潛力 | 金幣 |
|---|---|---|---|
| 流動 | 洗選定那條的**數值** | 2 | 25,000 |
| 成長 | **加一條**隨機詞條 | 3 | 35,000 |
| 毀滅 | 洗選定那條的**類型** | 4 | 45,000 |
| 重生 | 鎖一條，洗其他全部 | 5 | 55,000 |
| 混沌 | 燒光剩餘潛力 | 全部 | 100,000 |

> 表上的潛力是**最低值**，實際平均再多 0.5 點 —— 估算用的是平均值，不會過度樂觀。

```bash
$ svsub reroll-plan --type Sword --current 3 --wrong-type 1 --low-value 2
毀滅精華 x1、流動精華 x2、成長精華 x2｜潛力 16.5｜165,000 金
可行: 是   剩餘潛力: 2.0

$ svsub reroll-plan --type Chest --current 2 --wrong-type 2 --low-value 2
毀滅精華 x2、流動精華 x2、成長精華 x2｜潛力 21.0｜210,000 金
可行: 否
  * 潛力不夠：需要 21.0，只有 10.5（差 10.5 點）
```

防具的潛力連 4 條上限都摸不到 —— 這就是為什麼只有武器值得砸精華。

---

## HTTP API

`svsub serve` 之後在 <http://127.0.0.1:8000/docs> 有完整互動文件。

### 評分

| Method | Path | 說明 |
|---|---|---|
| `POST` | `/rate` | 評一件，不存 |
| `POST` | `/rate/all-classes` | 15 個職業各評一次，排序 |
| `POST` | `/rate/reroll-plan` | 精華重鑄成本 |
| `GET` | `/rate/sale-price` | 擺攤手續費／該開多少價 |
| `GET` | `/rate/socket-removal-cost` | 拆卡片／寶石費用 |

```bash
curl -s localhost:8000/rate -H 'content-type: application/json' -d '{
  "item_name": "Abyss Shard",
  "equipment_type": "Dagger",
  "class_name": "Shinobi",
  "refine": 7,
  "substats": [
    {"stat": "Agi",  "value": 3,  "max": 3},
    {"stat": "Crit", "value": 11, "max": 12}
  ]
}' | jq '{stars, summary, rarity: .rarity.detail}'
```

### 紀錄

| Method | Path | 說明 |
|---|---|---|
| `POST` | `/gear` | 記錄一件並存下評分（帶 `external_id` 則為 idempotent） |
| `GET` | `/gear` | 列表，可用 `owner` / `class_name` / `min_stars` 篩 |
| `GET` | `/gear/export.csv` | 匯出 CSV |
| `POST` | `/gear/{id}/rescore` | 換職業／換模式重算 |
| `DELETE` | `/gear/{id}` | 刪除 |

### 目錄與價格

| Method | Path | 說明 |
|---|---|---|
| `GET` | `/items?q=&kind=&equipment_type=` | 搜尋物品 |
| `GET` | `/items/{kind}/{name}/prices` | 已收集的掛單與歷史 |
| `POST` | `/market/sync-catalog` | 同步目錄 |
| `POST` | `/market/prices` | **手動提交你看到的價格** |
| `POST` | `/market/poll-prices` | 收集掛單 |
| `GET` | `/market/status` | 本機統計 + 上游健康度 |

### Meta

| Method | Path | 說明 |
|---|---|---|
| `GET` | `/meta/classes` | 15 個職業與其核心詞條 |
| `GET` | `/meta/classes/{name}/weights` | 完整權重表 |
| `GET` | `/meta/stats` | 詞條字典（65 條） |
| `GET` | `/meta/mechanics` | 這個伺服器依據的遊戲常數 |
| `POST` | `/admin/reload-weights` | 改完 YAML 免重啟 |

---

## 判定模式

`mode` 決定「詞條品質」怎麼算單條的分數：

| mode | 算法 | 什麼時候用 |
|---|---|---|
| `display` | 滿值 = 1.0，否則 0.0 | 對齊原版 mod 的行為 |
| `roll` | 直接用品質百分位 | 想比較兩件都「全滿」的東西 |
| `blend` | 兩者各半（**建議**） | 獎勵滿值，但仍然分得出高低 |

不指定 `class_name` 時，每條詞條權重都是 1.0 —— 也就是**完全複製原版 mod 的職業無關行為**，
方便對照。

---

## 職業權重

15 個職業（8 個一轉 + 7 個二轉）定義在 [`data/class_weights.yaml`](data/class_weights.yaml)，
解析順序是 `shared` → `inherits` 鏈 → 該職業自己的覆寫，所以 Wizard 只需要寫和 Mage 不同的部分。

```yaml
Wizard:
  inherits: Mage
  weights:
    int: 1.70        # 核心，滿值直接五星
    matk: 1.60
    atk: 0.00        # 從 Mage 繼承：滿值也不給星
```

權重 `0.0` 表示這條對這個職業毫無用處 —— 滾滿也不給星。

> ⚠️ **這份是可調的啟發式預設值，不是官方數據。**
> 改完 YAML 打 `POST /admin/reload-weights` 就生效，不用重啟。

### 用公式交叉驗證權重

`data/game_mechanics.yaml` 有 85 條真正的遊戲公式（傷害流程、屬性縮放、命中暴擊格擋），
`scripts/derive_weights.py` 用它們對每個職業做**有限差分**（在基準能力值上 +1 點，看目標函數變多少），
產出 `data/class_weights_derived.yaml`。

推導表**沒有取代**手調表 —— 它有 26/65 條詞條因為公式不足而回退成手調值，
而且部分結果依賴未載明的假設（見下方「未解問題」）。
但它抓到手調表**三個真實錯誤**，都已修進預設值：

| 詞條 | 原本 | 修正後 | 依據 |
|---|---|---|---|
| `攻擊%` / `魔法攻擊%` | 0.25（漏了，吃預設值） | 1.7 ~ 1.8 | 它們是**每個武器池 group 1 的成員（組內各 50%）**，最常出現；5% 乘在 500 攻擊上是 +25，遠勝「攻擊 +3~5」的平砍 |
| `吸血` / `吸魔` / `生命虹吸`（法系） | 0.25 ~ 1.10 | **0.00** | 遊戲明文：「法師的法術傷害…**一律不吸**」「法師堆吸魔%跟堆吸血%一樣沒用」 |
| `雙重攻擊`（近戰） | 0.50 | 1.10 ~ 1.30 | `雙重攻擊率% = 雙重攻擊屬性值`，直接的第二次命中機率，沒有遞減 |

第二條特別值得一提：它同時牽連四條詞條，而且**方向是反的** ——
`生命虹吸 = 值 × (等級 + 體力) ÷ 50`，等級 100、體力 170 時是 5.4 倍，
所以它對近戰是頂級詞條（騎士 1.35），對法系是完全的 0。
同一條詞條在不同職業之間的差距，比我原本手調的任何一條都大。

另外兩個知道但沒直接照搬的推導結果：

- `物理攻擊力 ≈ (⌊力量÷5⌋ + ⌊幸運÷5⌋ + 武器攻擊) × 1.5`
  → **5 點力量才等於 1 點攻擊**（力量另有 `× (1 + 攻擊屬性÷100)` 那一項，所以沒有照搬）
- `治療量 = round(係數 × (100 + 智力 + 體力) × 2.5)`
  → **體力對治療量的貢獻和智力完全相同**，牧師堆體力不只是為了肉

### 未解問題

這三件事資料裡沒寫清楚，權重**刻意留在手調值**而不是猜一個：

| 問題 | 影響 | 現況 |
|---|---|---|
| 法術能不能暴擊？ | 法系的 `crit` / `crit_damage` 差距 1.14 vs 0.10 | 傷害流程無條件套用暴擊步驟，但沒說法術適不適用 |
| `DefPierce +15` 是「減 15% 有效防禦」還是「減 15 點」？ | 前者會讓它變成全法系最強詞條 | 資料站 `grep 穿透` 完全沒有條目 |
| 格擋擋下來減多少傷？ | 坦系 `block` 權重 | 只寫「可**大幅**減傷」，沒有數字 |

`data/class_weights_derived.yaml` 的 `derivation_notes:` 有完整的推導依據、
每條的 `source: derived / manual`、以及 11 條明列的假設，可以逐條稽核。

---

## 專案結構

```
src/spiritvale/
  launcher.py     Windows 便攜版進入點：起服務、開瀏覽器、錯誤留在畫面上
  web/index.html  玩家用的網頁介面（伺服器根路徑 /）
  stats.py        詞條字典：65 條 + 別名正規化（"ASPD" / "Atk Spd" / "atk_spd" → atk_spd）
  potential.py    官方數值公式、品質反推、潛力預算、精華成本
  pools.py        潛力池：類型機率、逐物品的池歸屬
  rarity.py       機率計算：101 步品質分佈、類型×數值、掉落難度
  demand.py       市場需求：價格水位、流通性、趨勢、稀缺度
  economics.py    擺攤交易所手續費、該開多少價
  classes.py      職業權重表載入與繼承解析
  scoring.py      四軸評分引擎 ← 核心
  db.py           SQLAlchemy models
  schemas.py      Pydantic API 契約
  market/         上游 client、目錄同步、價格收集
  api/            FastAPI routes
  cli.py          svsub 指令

data/
  class_weights.yaml     職業 × 詞條權重（可調）
  game_mechanics.yaml    85 條遊戲公式（自動抽取）
  potential_pools.yaml   9 個潛力池與組內機率（自動抽取）
  class_weights_derived.yaml  用公式推導的權重（交叉驗證用，非預設）
  npc_prices.json        6 筆 NPC 固定價

packaging/
  SpiritValeSubstat.spec  PyInstaller 設定
  build_windows.ps1       在 Windows 上一鍵建置便攜版
portable/
  一鍵啟動.bat / 一鍵移除.bat / 使用說明.txt / LICENSE.txt

scripts/
  extract_mechanics.py   從繁中資料站重抽公式（改版後重跑）
  extract_pools.py       從繁中資料站重抽潛力池
  derive_weights.py      用遊戲公式推導權重，交叉驗證手調表
```

`data/` 底下的 YAML 是抽取出來的，不是手打的 —— 遊戲改版後重跑 `scripts/` 就能比對差異。

---

## 開發

```bash
.venv/bin/python -m pytest -q          # 104 個測試
.venv/bin/ruff check src tests
```

測試裡刻意包含幾個「守門」用例，防止改壞已知的陷阱：

- `test_perfect_roll_on_the_wrong_class_does_not_earn_five_stars`
  —— 全滿但職業用不到，不能給五星（這是我第一版真的寫錯的地方）
- `test_debuff_line_maxes_at_the_negative_end`
  —— `魔力消耗 -10` 是最好的 roll，不是最差的
- `test_maxed_narrow_range_is_not_rare`
  —— 窄區間的「全滿」稀有度必須低於寬區間的「全滿」
- `test_impossible_substat_is_flagged_against_the_pool`
  —— 近戰匕首不可能有射程
- `test_single_value_substats_do_not_divide_by_zero`
  —— `連鎖 +1` 上限就是 1，跨距為零
- `test_rarity_is_not_inflated_by_substat_count`
  —— 5 條不能只因為條數多就比 3 條稀有
- `test_artifact_looks_perfect_but_is_not_rare`
  —— 原版 mod 描述的那個矛盾，這裡變成可斷言的數字
- `test_magic_classes_get_no_credit_for_leech`
  —— 法術不觸發吸血，純法系這四條必須是 0

---

## 資料來源與致謝

- [SpiritVale-SubstatHUD](https://github.com/sky919247us/SpiritVale-SubstatHUD)（sky919247us）—— 原始想法、滿素質 vs Roll 的洞察
- [巴哈姆特討論串](https://forum.gamer.com.tw/C.php?bsn=85861&snA=543)
- [SpiritVale 繁中資料站](https://spiritvale-zhtw.pages.dev/#t=mech) —— 遊戲公式、潛力池、精華成本
- [SpiritValeMarket](https://spiritvalemarket.com/) —— 物品目錄與擺攤代理

### 關於使用非官方工具

這個專案是**純外部服務**：不修改遊戲檔案、不注入程序、不送遊戲封包、不碰存檔。
它只讀取公開的社群網站 API，以及你自己手動輸入的裝備數值。

不過遊戲規章第 2 條明文禁止「使用第三方工具修改遊戲」。
官方團隊 2026 年 8 月在 Discord 回覆過玩家詢問，大意是目前允許使用非官方工具但不提供任何保證，
出事玩家自負 —— 那是即時問答，不是正式公告，立場可能改變。**風險請自行評估。**

MIT License。與《SpiritVale》開發商及發行商無任何關聯。
