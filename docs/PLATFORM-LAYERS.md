# 新增一個平台：read / write / process 三層

這份文件是 `soc/platforms/` 的加入守則。它不是風格建議：`tests/test_platform_layers.py`
會把缺層、把 provider 放錯層、或把 `process/` 當成可綁定 provider 的 pack 擋下來。
Threads 是第一個照這份守則長出來的平台，可以直接拿它當模板。

## 三層各自負責什麼

```
soc/platforms/<id>/
  __init__.py      manifest：container grammar、nouns、knobs、doctor row、
                   tool_verbs（login / x-probe 之類由 pack 自己跑的動詞）
  browser.py       （或 client.py）read 與 write 共用的連線/工作階段機制
  read/            抓回原始列。只能讀，不能送。
  write/           送出動作。只能送，不能讀。
  process/         把原始列轉成 canonical row。不連網、不登入、不送出。
```

| 層 | 可以做 | 不可以做 |
|---|---|---|
| `read/` | 開頁面、呼叫 API、讀檔案、回傳 rows | 點送出、按讚、發文 |
| `write/` | 導航、填字、送出、回讀驗證 | 巡邏、抓 feed、建事件 |
| `process/` | `canonical()`、時間解析、container 對應 | 匯入 Playwright/PyPtt、登入、網路 |

`read/__init__.py` 與 `write/__init__.py` 各有一個 `PROVIDERS` 字典，值是
`soc.platforms.<id>.<layer>.<module>:<Class>`。`process/__init__.py` 的
`PROVIDERS` 必須是空的：處理不是一個可以綁定的來源。

## 新增平台的檢查清單

1. **Grammar 先寫。** `__init__.py` 的 `container_key`、`container_prefixes`、
   `classify_container` 要能回答「這個目標是哪個容器」，而且對自己的答案穩定
   （`container_key(container_key(x)) == container_key(x)`）。`container_samples()`
   放正反例；`packs` 在載入時會驗。
2. **共用連線。** 需要瀏覽器的平台把 persistent profile、session registry、
   selector 表放在 `browser.py`。read 與 write 都向它拿同一個 session，
   不要各自 `launch_persistent_context` 一次。
3. **`read/`。** 一個或多個 provider，`capabilities()` 只宣告真的做得到的
   purpose（`feed` / `comments` / `replies` / `profile`）。抓不到 selector 時
   丟 `SelectorDrift`，不要回空列表假裝「今天沒有東西」。
4. **`write/`。** `capabilities()` 只宣告真的送得出去的 kind。送出的結果要
   回讀驗證；驗不到就回 `SendResult(status="unverified")`，不要盲重試。
   不要在這裡 sleep 或看時鐘：節奏是 core pacer 的事。
5. **`process/`。** 把平台自己的 key（`board`、`aid`、`group_id`、`replies`…）
   轉成 `canonical()`。時間解析不出來就保留 `ts = 0` 並在 raw 標
   `ts_missing`，不要發明時間。
6. **註冊。** `pyproject.toml` 三個地方都要有：
   `[project.entry-points."soc.platforms"]`、`"soc.readers"`、`"soc.writers"`。
   有重型依賴就加一個 optional extra（例如 `threads = ["playwright>=1.40"]`）。
7. **測試。** 至少要有：grammar samples、`process` 的 row 形狀與
   `ts_missing`、provider 的 `capabilities()`、未知 option 會被拒、
   `pyproject` 的 entry point。`tests/test_platform_layers.py` 會自動把新
   pack 納入三層檢查。
8. **Doctor 要誠實。** `doctor_checks(cfg)` 回一列你自己的問題。選擇器還沒
   在真帳號上量過就寫 "not yet measured"，不要給綠燈。`tool_verbs()` 提供
   `login` 與 `x-probe` 讓人能量測，而不是讓 agent 猜。

## 背景簡報不用每層重做

`[briefing]` 是 core 的功能（`soc/core/briefing.py`），不是 pack 的一層：
來源由操作者在 `config.toml` 宣告，每輪開始時抓取，`gen` 工作單的 prompt
自動帶著它。新增平台時**不要**在 pack 裡加第二套背景蒐集、也不要讓 pack
自己抓新聞；新平台會直接繼承同一份背景。平台若真的需要不同的背景來源，
那是操作者改 `[[briefing.source]]`，不是 pack 寫死一份清單。

## 不要做的事

- 不要為了讓某個平台能跑而改 `soc/core/`。Core 只認 provider 名稱與
  `packs` 的 hook；平台詞彙（container、nouns、atoms、verb）都屬於 pack。
- 不要讓 `read/` 匯入 `write/`，或反過來。共用機制放 `browser.py` /
  `session.py`，不要互相 import。
- 不要用 `skeleton = True` 或 `fixture = True` 來讓一個真平台跳過三層規則。
  那兩個旗標是給 mastodon（只有 vocabulary）與 fake（腳本 fixture）用的。
- 不要 silent fallback。provider 名稱解析不到、capability 不支援、selector
  不見了，都要是看得見的錯誤或 `doctor` 紅線。
- 不要繞過登入、checkpoint、captcha、429。牆是硬停；`login` 動詞只開一個
  headed 視窗給人操作，不會代打字。
