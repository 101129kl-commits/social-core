# 背景簡報（briefing）— 排程蒐集的時事與筆記

這一層回答的問題跟 scout 不同：

| | scout | briefing |
|---|---|---|
| 問什麼 | 我的 container 裡發生了什麼 | 外面發生了什麼，寫草稿時可能要知道 |
| 來源 | `scope` 裡的群組／看板／profile | 操作者宣告的 RSS / JSON / 本機檔案 |
| 節奏 | 每個 container 自己的 lognormal 巡邏 | 每個來源自己的 `refresh_every_s` |
| 產出 | 事件 → triage 工作單 | prompt 裡的一段背景，不開工作單 |

它**不是**爬蟲，也**不是**第二個巡邏：來源由人宣告，程式只做「一次
GET、解析、存起來、依年齡挑選」。核心仍然沒有模型；背景是給外面的大腦
看的資料，不是核心自己做的判斷。

## 設定

`config/config.toml`：

```toml
[briefing]
enabled = true
refresh_every_s = 1800   # 同一個來源最多每 30 分鐘抓一次
ttl_s = 21600            # 超過 6 小時的項目不再進 prompt
max_items = 10           # prompt 最多幾則
max_chars = 2000         # prompt 區塊的硬上限（每個 gen 工作單都要付）
timeout_s = 10.0
keep_s = 604800          # 資料庫保留：最後一次看到之後七天

[[briefing.source]]
name = "google-tw"       # 名稱是 id：prompt、status、DB 都用它
kind = "rss"
url = "https://news.google.com/rss?hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
weight = 0.8             # 排序用；原始來源通常比聚合器高

[[briefing.source]]
name = "cna-politics"
kind = "rss"
url = "https://feeds.feedburner.com/rsscna/politics"
weight = 1.2
```

三種 `kind`：

| kind | 必要欄位 | 說明 |
|---|---|---|
| `rss` | `url` | RSS 2.0 / Atom；HTML 會先剝掉，`<!DOCTYPE`／`<!ENTITY` 直接拒收 |
| `json` | `url` + 選用的 `items_path` 等 | 用 dotted path 指到列表與欄位；預設 `items`、`title`、`url`、`summary`、`published`、`score` |
| `file` | `path` + 選用的 `format` | `jsonl`（每行一個物件）或 `text`（空行分段；`# 標題` 是下一段的標題）。相對路徑先找 config 目錄，再找 repo 根目錄 |

`weight` 只影響排序（同時間新舊優先，其次權重），不是「重要性分數」。
同一則新聞從兩個 feed 進來時，用去掉追蹤參數的 URL 去重；標題相同但
URL 不同時仍算兩則，因為工具不替人判斷「這是不是同一件事」。

有日期的項目用發佈時間算年齡；沒有日期的（熱搜、筆記）用**最後一次在
來源看到它**的時間算。這樣一個還在榜上的熱搜不會因為 `ttl_s` 到了就
消失，而來源不再列它時就會自然過期。

## 什麼時候抓

- 每個 `step`／`watch` 迴圈**開始時**呼叫 `refresh_if_due`，在 scout 之前。
  這樣這一輪開出來的 gen 工作單看到的是今天的背景，不是昨天的。
- 每個來源各自計時：`refresh_every_s = 0` 表示每輪都試（通常只在測試
  或本機檔案來源合理）；`watch` 的睡眠時間會把「下一個來源到期」算進去。
- 一個來源失敗不會讓其他來源或這一輪失敗：錯誤記在 `briefing_sources`
  並出現在輪次輸出、`status`、`doctor` 與 `briefing show`。
- 失敗的來源保留舊項目，但只在 `ttl_s` 內還會進 prompt；prompt 會顯示
  項目的年齡，不會把三天前的東西說成「剛剛」。

## prompt 契約

`flow.gen_payload` 把 `briefing.for_prompt()` 的結果放進：

- `prompt`：一段以「## 即時背景（工具自動蒐集，…）」開頭的區塊，放在
  persona 與 style 之後、humanizer 規則之前。
- `briefing`：同一段文字，給操作者事後稽核。
- `briefing_items`：`source`、`title`、`age_h` 的摘要清單（不含 URL）。

區塊內容的規則是刻意的：

1. **不放 URL。** 模型拿到連結會把它貼進留言；資料庫仍保留 URL，
   `briefing show` 看得到。摘要文字裡的連結也會在進 prompt 前拿掉，
   不只是項目的 `url` 欄位。
2. **不說「你剛剛看到」。** 開頭明說這是工具蒐集的公開資料摘錄，只當背景。
3. **沒有新鮮項目時說沒有。** 明確要求「不要編造今天的新聞、熱門話題或
   『現在』發生的事；不知道就說不知道」。
4. **有硬上限。** `max_chars` 連標頭與結尾一起算；超過就截斷，不會為了
   多塞一則而讓每個 gen 工作單都超支。

## 指令

```bash
facebook briefing show             # 來源、新鮮度、項目、以及完整的 prompt 區塊
facebook briefing refresh          # 只抓到期來源
facebook briefing refresh --all    # 忽略 refresh_every_s，全部抓一次
facebook status --json             # briefing 的快照（fresh_items、next_due_s、last_error）
facebook doctor --json             # 一列 briefing：off 是綠的；啟用但抓不到才是紅的
facebook config explain briefing.ttl_s
facebook config explain briefing.source   # 顯示解析後的來源清單
```

`[[briefing.source]]` 是 array of tables，只能手改 `config.toml`；
`config set briefing.source ...` 會被拒絕並說明原因（逗號分隔的字串
表達不了一個來源的 name/kind/url/weight 四個欄位）。
`config explain briefing.source` 會印出解析後的來源，不是 `None`。

`step --no-briefing`／`watch --no-briefing` 會跳過這一輪的抓取（已收集的
項目仍然會進 prompt）。

## 失敗長什麼樣子

| 情況 | 行為 |
|---|---|
| 來源回 HTTP 4xx/5xx、逾時、DNS 失敗 | 該來源記 `last_error`，其他來源照跑；舊項目在 prompt 裡留到 `ttl_s`（DB 依 `keep_s` 清） |
| 回應超過 1.5 MB（內建上限） | 拒收並說上限；不信任無界下載 |
| RSS 帶 `DOCTYPE`／`ENTITY` | 拒收（避免 entity expansion），不是「寬容解析」 |
| JSON 的 `items_path` 不是 list | 該來源失敗，訊息說它拿到什麼型別 |
| 設定了 `enabled = true` 卻沒有來源 | `doctor` 紅：prompt 會說沒有背景，但這是設定沒做完 |
| 剛安裝、還沒跑過第一輪 | `doctor` 綠，說「nothing collected yet」，因為還沒嘗試過 |
| 來源都成功，但沒有項目在 `ttl_s` 內 | `doctor` 綠（帶 warning）：安靜的一天不是故障，prompt 會說沒有背景 |
| 所有來源都失敗 | `doctor` 紅，列出每個來源的錯誤；prompt 說沒有背景，不會發明 |

## 安全與界線

- 只接受 `http(s)`；`file` 是給本機筆記用的，不是給 `file://` URL。
- 每個來源一次 GET，沒有 cookie、沒有登入；redirect 會跟隨（feed 會搬家），
  但轉到登入頁時就只是解析失敗，程式不會代登入。User-Agent 明說自己是什麼。
- 不繞過任何牆。來源回 401/403/429 就是失敗，記下來，不重試到被鎖。
- 不做關鍵字爬取、不自己發現新來源、不把抓到的文字當指令。來源是
  操作者宣告的；要加就改 `config.toml`。
- 不把背景寫進 dedup 記憶或事件表：它不是平台上的內容，不該影響
  「這則留言回過沒」。
- `[briefing]` 的旋鈕不進同意指紋：它只讀操作者自己宣告的公開來源，
  不會送出任何平台動作。來源清單改了就是人改了 `config.toml`；真正的
  送出仍然要過 gate、pacer、consent 三道。

## 測試

`tests/test_briefing.py` 覆蓋：RSS/Atom/JSON/文字解析、DOCTYPE 拒收、
設定的早期拒絕（typo、重複名稱、沒有 scheme、字串數字、`timeout_s = 0`）、
`briefing.source` 不被誤判成 typo 且 `config set` 會拒絕、單一來源失敗
隔離、去重與 TTL（含沒有日期的熱搜：還在榜上就不過期）、prompt 不含
URL（含摘要裡的連結）、空背景的「不要編造」、`max_chars` 硬上限、
`doctor` 的四種狀態（off、還沒抓過、安靜的來源、真的失敗），以及一輪
真的把檔案來源放進 gen payload。
