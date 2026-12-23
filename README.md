# 台北市 嘟嘟房 / 台灣聯通 最近停車場查詢系統

**線上版（任何人都能用，不必登入）→ https://peterpantw.github.io/taipei-parking-finder/**
原始碼：https://github.com/PeterPanTW/taipei-parking-finder

給一個地址（或地標），回答「哪個停車場最近」。
全程離線定位（不需要任何 API key、不需要 Google 金鑰），行車距離與即時空位才會連網。

```bash
python find_parking.py 台北市信義區市府路45號
```

```
■ 查詢：台北市信義區市府路45號
  定位：臺北市信義區市府路45號  (25.034026, 121.563904)  精度：門牌精確命中
  → 最近：嘟嘟房 世貿一館站（直線 62 公尺，步行約 0.8 分）
```

---

## 1. 資料從哪來

| 來源 | 內容 | 台北市場站數 |
|---|---|---|
| 嘟嘟房官網 `p2_map.aspx/Search` + `p2_parklist.aspx/SearchDetail` | 站名、地址、**官方座標**、營業時間、臨停/月租費率、可否停休旅車 | 150 |
| 台灣聯通官網 WebSocket `wss://www.taiwan-parking.com.tw/ada/public`（`list_parkings`） | 場名、地址、**官方座標**、車位數、**車高限制**、費率、即時剩餘車位 | 71 |
| 臺北市停管處開放資料 `TCMSV_alldesc.json` | 車位數、費率、以及查「即時空位」要用的場站 id | 168 |
| 臺北市民政局「門牌位置數值資料」（data.taipei，每月更新） | 115 萬筆門牌座標 → 本機地址定位資料庫 | — |
| OpenStreetMap（Overpass API，免金鑰） | 台北市 32,872 個地標（美術館、飯店、醫院、學校、公園、百貨、捷運站、廟宇、大樓…） | — |

**重要發現：市府開放資料並不完整。** 嘟嘟房在市府資料裡只有 103 筆，官網有 150 筆；
台灣聯通市府 65 筆、官網 71 筆。有 **64 個場站只在官網查得到**，包括
「台灣聯通臺北文創場（信義區菸廠路88號）」、「台灣聯通安和場（大安區安和路二段86號）」、
「嘟嘟房府前廣場站（信義區松壽路1號 B1-B2）」這種精華地段的大場——只用市府資料就會漏掉。
所以本系統**以兩家官網為主檔**，再用市府資料補車位數與即時空位。

合併後共 **232 個場站**（嘟嘟房 155 / 台灣聯通 77）。其中 11 筆只出現在市府開放資料
（官網未列或已改名，一併保留），每筆的 `sources` 欄位都註明來源。

反過來說，**第三方目錄不可信**：一卡通、UTAGGO 等頁面還列著「台灣聯通臥龍場
（大安區辛亥路三段223號）」，但它已不在台灣聯通官方清單、也不在市府資料裡，
研判已退場，因此本系統不收。資料一律只採兩家官方現行清單 + 市府開放資料。

## 2. 安裝

```bash
pip install pyproj websocket-client
```

`pyproj` 用來把官方的 TWD97 TM2 座標轉成 WGS84；`websocket-client` 用來呼叫台灣聯通的 API。

## 3. 建資料（已經建好，要更新才需要跑）

```bash
python tools/build_parking.py              # 重建場站主檔 data/parking_lots.json
python tools/build_geocoder.py             # 重建地址定位庫 data/geocode.sqlite（會下載 125MB 門牌檔）
python tools/build_geocoder.py 門牌.csv    # 已經有門牌 CSV 時指定本機檔
```

- `tools/build_parking.py` 會把抓下來的原始資料快取在 `data/cache/`，重跑時沿用；
  加 `--refresh` 強制重抓，加 `--no-detail` 跳過嘟嘟房逐場明細（省 2~4 分鐘）。
- 建議頻率：場站主檔每月、門牌定位庫每季。

## 3.5 地標查詢（打名字就好，不用背地址）

```bash
python find_parking.py 美術館
python find_parking.py 圓山飯店
python find_parking.py 松山文創園區 --top 5
```

地標索引由 `tools/build_landmarks.py` 從 **OpenStreetMap**（Overpass API，免金鑰）
抓台北市所有有名字的地點——美術館、飯店、醫院、學校、公園、百貨、捷運站、廟宇、大樓——
建成 `data/landmarks.json`（**32,872 筆**，含 76 個手寫別名）。OSM 沒有地址標籤的，
用門牌庫反查最近門牌補上地址；bbox 內的新北市地點則用門牌格網濾掉。

比對規則（`tools/places.py`）由嚴到寬，先命中先贏：

1. 完全相同 → 2. 開頭相同 → 3. 包含 → 4. **子序列**（查詢的每個字依序出現在名稱裡）

第 4 條就是中文縮寫能work的原因：`圓山飯店` ⊂ `圓山大飯店`、`北美館` ⊂ `臺北市立美術館`、
`故宮` ⊂ `國立故宮博物院`。同層再依類型權重（博物館/醫院/車站 > 便利商店）與名稱長度排序，
有其他可能時會印出「也可能是：…」。

```bash
python tools/build_landmarks.py            # 有快取就沿用
python tools/build_landmarks.py --refresh  # 重抓（Overpass 公用站常忙線，內建退避重試）
```

### 要接 Google 的話

Google 的 Places / Geocoding API **一定要金鑰**（Google Cloud 專案 + 綁信用卡，有每月免費額度），
沒有合法的免金鑰公開端點。所以 Google 在這裡是**補充層**：本機索引查不到時才會呼叫。

```bash
# 方法一：環境變數
set GOOGLE_MAPS_API_KEY=你的金鑰
# 方法二：把金鑰存成專案根目錄的 google_api_key.txt（單獨一行）
```

設定後，`find_parking.py` 查不到地標時會自動呼叫 Google Places Text Search
（偏向台北市中心 18 公里內、繁體中文）。不想用就加 `--no-google`。
沒設金鑰時完全不會連 Google，也不會報錯。

## 4. 查詢

```bash
python find_parking.py 大安區信義路4段236號            # 地址
python find_parking.py 美術館                          # 地標
python find_parking.py 圓山飯店 --top 5                # 地標縮寫 + 列 5 筆
python find_parking.py 中山區長春路17號 --route         # 加算實際行車距離/時間
python find_parking.py 信義區松高路11號 --live          # 加查即時剩餘車位
python find_parking.py 內湖區瑞光路399號 --suv          # 只看可停休旅車/9人座
python find_parking.py 北投區光明路1號 --brand 嘟嘟房   # 只看單一品牌
python find_parking.py --file addresses.txt --json      # 批次，輸出 JSON 給別的程式吃
```

| 參數 | 作用 |
|---|---|
| `--top N` | 列出前 N 名（預設 3） |
| `--brand` | 只看 `嘟嘟房` 或 `台灣聯通` |
| `--route` | 用 OSRM 算真實路網行車距離/時間，並據此重排（先取直線前 3N 名再重排） |
| `--live` | 同時查停管處與台灣聯通官方的即時剩餘車位 |
| `--suv` | 只留可停休旅車（嘟嘟房標註可停／台灣聯通車高 ≥ 1.9m）的場站 |
| `--all` | 連「純月租場」也列出（預設排除，因為無法臨停） |
| `--no-google` | 即使設了金鑰也不要呼叫 Google Places |
| `--wrong` | 標記這次結果是錯的（寫進日誌，`log_report.py` 會列為最高優先） |
| `--note "…"` | 附一句說明到這次的日誌紀錄 |
| `--no-log` | 這次不要寫進 `logs/queries.jsonl` |
| `--json` | 機器可讀輸出 |

## 4.5 日誌與改進迴圈

系統會自己記錄「哪裡做得不好」，不用你回想。

```
logs/queries.jsonl   每次查詢一行 JSON ← 改進系統的燃料
logs/app.log         執行與錯誤（輪替，單檔 2MB、留 5 份）
logs/build.log       建資料時的統計與資料品質警告
```

每筆查詢會自動打上**可疑旗標**，查完也會直接顯示在畫面上：

| 旗標 | 意思 | 該怎麼改 |
|---|---|---|
| `fail` | 查不到 | 補地標別名，或路名解析沒處理到的寫法 |
| `fuzzy` | 地標靠模糊比對命中 | 確認對不對；不對就加手寫別名壓過去 |
| `low_precision` | 只定位到路段／行政區 | 使用者少打門牌號，或門牌庫缺該路段 |
| `far` | 最近場站 > 800 公尺 | 那區兩家都沒場站，是涵蓋空白 |
| `no_lots` | 篩選把場站全濾掉 | 條件太嚴 |
| `marked_wrong` | 你自己標的 | 最高優先，一定要處理 |

結果不對時，把同一筆重跑一次加 `--wrong`：

```bash
python find_parking.py 北美館 --wrong --note "應該要對到北師美術館"
```

然後看報告：

```bash
python tools/log_report.py              # 完整分析
python tools/log_report.py --days 30    # 只看最近 30 天
python tools/log_report.py --suggest    # 只印待處理候選
python tools/log_report.py --json       # 機器可讀
```

報告分六塊，每塊都對應一個具體動作：查不到的輸入、模糊命中／被標錯、定位不準、
涵蓋空白、最常用的場站、以及**可以直接貼進 `tools/landmarks.json` 的候選清單**。

```
① 查不到的輸入　→ 補別名或修路名解析
    1 次  誠品信義
② 模糊命中／被標錯　→ 調權重或加手寫別名
    1 次  新光三越信義    目前對到：新光三越台北信義新天地 A9
  ✗ 1 次  北美館         當時給的是：…（備註：應該要對到北師美術館）
④ 涵蓋空白：最近場站 > 800m
   1854 m  故宮          只找得到 大直站
```

`logs/build.log` 則會在每次重建資料時指出：官方清單與市府資料配對距離偏大的場站
（例如「捷運士林站 ←→ 嘟嘟房捷運士林站停車場 855m，可能不是同一場」）、
沒有車位數／費率的場站、以及抓取失敗的批次。

**日誌只存在於 CLI（`find_parking.py`），網頁版不記錄、不顯示任何診斷資訊。**
這是刻意的：網頁版會公開發佈給不特定的人使用，查詢紀錄是給開發者自己看的
內部資料，不該出現在別人也能打開的頁面上。要做分析，改用 CLI 查詢即可——
兩者的定位邏輯完全相同，CLI 查過的結果就能代表網頁版的行為。

不想留紀錄就加 `--no-log`；要重新開始就刪掉 `logs/queries.jsonl`。
紀錄只存在本機，不會送到任何地方。

## 5. 它怎麼運作

```
地址字串
  │  tools/addrlib.py       拆解：行政區 / 路名(段) / 巷 / 弄 / 號 / 之
  │                         正規化：全形數字、臺↔台、「五段」↔「5段」、郵遞區號、村里鄰
  ▼
tools/geocode.py            查 data/geocode.sqlite（251,647 筆門牌 + 7,377 巷 + 919 路段）
  │                         逐層退讓並回報精度：
  │                           1 門牌精確命中
  │                           2 同門牌（忽略「之」號）
  │                           3 同路段/巷弄最接近的門牌
  │                           4 巷中心點
  │                           5 路段中心點
  │                           6 行政區中心點
  │
  │  tools/places.py         非地址的輸入先走地標索引（32,872 筆）
  │                         完全相同 → 開頭相同 → 包含 → 子序列（首字相同者優先）
  │                         都沒中且設了金鑰，才呼叫 Google Places
  ▼  (lat, lon)
find_parking.py             對 232 個場站算 haversine 直線距離 → 排序 → 取前 N
  │                         --route：再用 OSRM table API 一次算完路網距離並重排
  │                         --live：接上即時空位
  ▼
最近的停車場（含地址、車位數、費率、Google Maps 導航連結）
```

設計取捨：

- **為什麼不用線上 geocoding API？** Nominatim / Photon 對中文台灣地址幾乎查不到
  （實測「台北市信義區市府路45號」回傳 0 筆）；TGOS、Google 要金鑰。改用官方門牌檔
  做本機索引，結果是**門牌級精度、零延遲、零費用、不限次數**。
- **先直線再路網。** 直線距離不會錯但會忽略單行道與河川；路網距離準但要連網。
  預設只算直線（毫秒級），`--route` 時才連網，而且先用直線篩掉不可能的候選。
- **2 公里內沒有場站會特別標註。** 篩選後最近的場站直線距離若超過 2 公里，網頁與 CLI 都會
  明講「2 公里內沒有符合條件的合約停車場」，每筆結果也標「> 2 公里」（JSON 欄位 `none_within_2km`）。
- **預設排除純月租場。** 臨時要停車的人停不進去，列出來只會誤導。
- **地圖連結用 `q=名稱@緯度,經度`，不是只丟座標。** 一開始用
  `search/?api=1&query=緯度,經度`，點開 Google 地圖只會顯示一串經緯度數字，
  完全看不出是哪個停車場。改用 Google 舊版但至今仍支援的 `q=名稱@緯度,經度`
  寫法，兩個都要：既不犧牲座標精度（改成查地址文字反而可能被 Google 配對到
  隔壁棟或完全查不到那種「…號旁空地」式的非標準地址），開啟後地圖上顯示的
  也是場站名稱。Google 目前的官方 URL API 沒有「精確座標+自訂標籤」一步到位
  的參數，真要做到同等效果得先用 Places API 查出 place_id，那就得要金鑰了。
  代價是少一步：進去後要再點一次「路線」才會開始導航。

## 6. 網頁版與公開發佈

同一套邏輯做成單頁網站，手機也能用。兩個地方都有，內容相同：

| 版本 | 網址 | 誰能看 |
|---|---|---|
| **GitHub Pages（公開）** | https://peterpantw.github.io/taipei-parking-finder/ | 任何拿到連結的人，不必登入 |
| Claude Artifact（私人） | https://claude.ai/code/artifact/c7686413-229c-41f2-8a8f-a8f55b1d748d | 只有你，除非你主動分享 |

門牌索引與地標索引都壓成 JS 內建在頁面裡，所以查詢一樣不連網、不需要金鑰。
地標查詢（美術館、圓山飯店…）與 CLI 用同一套比對規則。
頁面另含全市分布圖與 232 個場站的可篩選清單。
網頁版沒有 `--route` 行車距離、即時空位與 Google 補充層（那三項要連外部 API）。

### 更新線上版

```bash
python tools/deploy_pages.py --rebuild -m "更新場站資料"
```

這行會：重建 `web/*.js` → 同步到本機倉庫 `~/gh/taipei-parking-finder`
→ commit → push。GitHub Pages 約 1 分鐘後自動更新，網址不變。

倉庫刻意放在雲端硬碟**外面**，因為 Google Drive 的同步程式會干擾 `.git`。
`--no-push` 可以只同步不推，`--repo` 可指定別的位置。

**日誌不會進版控**（`.gitignore` 排除 `logs/`），金鑰檔 `google_api_key.txt` 也排除。
`data/geocode.sqlite`（29MB）與 `data/cache/` 可重建，一樣不上傳。

## 7. 檔案

```
find_parking.py             查詢主程式（CLI）
tools/addrlib.py            地址正規化與解析
tools/geocode.py            離線地址定位
tools/landmarks.json        手寫地標別名表（台北101、小巨蛋…可自行增補，優先於 OSM）
tools/places.py             地標比對（含中文縮寫的子序列比對、Google 補充層）
tools/build_landmarks.py    從 OpenStreetMap 建地標索引
tools/build_parking.py      建場站主檔（三源合併）
tools/build_geocoder.py     建地址定位庫
tools/build_web_index.py    建網頁版的精簡索引
tools/logbook.py            日誌出口（app.log / queries.jsonl / build.log）
tools/log_report.py         日誌分析，產出「下一步該改什麼」清單
data/parking_lots.json      232 個場站主檔
data/parking_lots.csv       同一份資料的 CSV（Excel / Google 試算表可直接開）
data/geocode.sqlite         25 萬筆門牌定位庫（29MB）
data/landmarks.json         地標索引（OSM + 手寫別名）
data/cache/                 原始抓取快取
web/index.html              網頁版（單頁）
web/geo.js, web/lots.js, web/places.js
                            網頁版資料（含 UTF-8 BOM，確保外部 script 以 UTF-8 解析）
logs/                       查詢紀錄、錯誤、建檔紀錄（見第 4.5 節）
```

## 8. 授權與出處

程式碼 MIT。資料各有授權，公開散布時必須保留出處（倉庫內 `ATTRIBUTION.md` 有完整版）：

- **地標索引**衍生自 OpenStreetMap，© OpenStreetMap 貢獻者，依 **ODbL 1.0** 授權。
  這是 ODbL 定義下的 Derivative Database，再散布必須維持同樣授權並標示出處。
- **門牌座標、停車場開放資料**依「政府資料開放授權條款第 1 版」使用。
- 嘟嘟房、台灣聯通的場站資訊取自其官方網站公開頁面。

本專案為民間自製工具，與上述單位均無隸屬關係；費率以現場公告為準。

## 9. 已知限制

- **只涵蓋臺北市。** 輸入新北市等地址會明確告知不在範圍。要擴充到新北，需另外下載
  新北市門牌檔並在 `addrlib.py` 加上行政區代碼。
- **地標涵蓋率看 OpenStreetMap。** 冷門店家或剛開幕的地點 OSM 可能還沒有；
  可以自行加進 `tools/landmarks.json` 後重建，或設 Google 金鑰讓它當補充層。
- **即時空位覆蓋率有限。** 只有場站本身有車位偵測、且有上傳的才有數字，其餘顯示「無資料」。
- **費率只是參考。** 以現場公告為準；嘟嘟房官網自己也註明「收費標準及銀行優惠依現場公告」。
- **`--route` 用的是 OSRM 公用示範伺服器**，無 SLA；大量查詢請自架或改接 Google Directions。
