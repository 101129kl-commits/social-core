> **歷史文件**:這是 `D:/fb-tools-2`(fb2 v2.0.0)的原始 README,原樣搬進 `docs/`,只改模組路徑。現行入口與進度見 repo 根目錄的 `README.md`,實作契約見 `docs/PLAN-v3.md`。
[English](README.md) | 繁體中文

# fb2 — Facebook 互動核心，大腦放在外面

一個套件、一個 SQLite、一個佇列、一個 pacer。`fb2` 透過可插拔的 provider 讀取 Facebook，把找到的東西轉成**工作單（work orders）**，然後等待外部的 model 來回答。它自己永遠不會呼叫 model：智能來自你已經在跑的 agent，而介面就是一個 prompt 加上一個判定再加上一句話。

這種拆分的目的其實很樸實但可靠。一個會思考的工具，無法靠讀取它的狀態來除錯；一個只會*記錄*的工具則可以。在這裡，每一個決策都是一行你可以用 `fb2 trace` 查詢的紀錄。

## Agent 執行的迴圈

```bash
fb2 step --json                      # 巡邏、送出到期的項目、開啟工作單
fb2 answer <id> --verdict ai_auto --reason "..." --json    # 分類（triage）
fb2 answer <gen_id> --text "..." --json                    # 寫回覆
fb2 ok <draft> | fb2 no <draft> --reason "..."             # 它保留下來的核准
fb2 ack --all                        # 你已經送出通知
```

一輪五個指令，而決定東西何時真的發出去的是 pacer —— 不是 agent、不是 cron 腳本 —— 它採用對數常態間隔、每日與每小時上限、活躍時段、週末休息。`fb2 status --json` 會回報證據（`gap_audit_cv`），因為「我們像人一樣安排節奏」只是一個主張，不是一個指標。

## 目錄結構

```
fb2/                 核心：scout、work orders、gate、pacer、scope、observe
  providers/         browser | api | file_import | fake（進入點）
  shared/            vendored：humanizer、pacing、queue store、audit
skill/SKILL.md       外部 agent 在回答工作單前會讀的東西
docs/PROTOCOL.md     合約（動詞、rc、orders、bindings、invariants）
docs/deploy.md       新機器：安裝、init、doctor、登入、scope
docs/live-check.md   真實機器：browser、登入、selector 漂移、
                     consent、頭 48 小時
config/config.toml   bindings、limits、gate 規則、scout 節奏（附註解、
                     由人維護；任何動詞都不會改寫它）
config/local.toml    機器寫入層：只有 `fb2 config set` 和 `fb2 onboard`
                     改過的設定，逐項記錄
data/                sensitive words、notables seed、persona presets
tests/               24 個情境 + 9 wiring + 9 verbs + 11 operator/data
                     + 6 consent 檢查
```

## 從這裡開始

```bash
python -m fb2 doctor --json    # 免費、離線、還沒安裝任何東西：檢查缺什麼
python -m venv .venv && .venv/Scripts/pip install -e .      # unix 請用 bin/pip
.venv/Scripts/python -m playwright install chromium
fb2 init && fb2 doctor && fb2 scope add <url> && fb2 persona use gentle_auntie
fb2 consent grant          # 在有人同意這些設定之前，不會點擊任何東西：
                           # deployment 只會巡邏、gate、排隊並記錄 `no-send`，
                           # 而 `status` 會說明這件事
fb2 step --json
python -m pytest -q        # 59 項離線檢查，不用 browser、不用網路
```

一個收集完答案的外部 agent，可以用一次呼叫就完成 init 加上 scope、persona、goal、caps 和 consent：`fb2 onboard --url ... --persona ... --goal ... --set ... --consent "你讀到的內容"` 會印出它造成的差異以及還在等待的項目，而且只有當 `--live` 這麼說時才會開啟 sending。

`fb2` 是透過 `pip install -e .` 安裝的；`python -m fb2` 做的是同樣的事但不需要安裝，這就是為什麼上面第一個指令不需要下載任何東西：`doctor` 會從一個隨附的表格解析內建 provider，而且能容忍缺少 playwright，所以它可以在你花十分鐘下載 100 MB 的 chromium 之前，就告訴你缺什麼。

## 刻意不放在這裡的東西

沒有 dashboard generator、沒有第二個佇列、沒有個別 provider 的 sleep、沒有從舊的 `army.db` 轉移、沒有 `policy.toml` DSL（規則是 config 裡的 `[[rule]]` 表）、沒有 LINE/Discord adapter（核准就是一行行的 row；delivery channel 屬於 agent）、core 裡沒有任何 LLM、沒有絕對路徑，也沒有 silent provider fallback —— 一個無法勝任其用途的 binding，會是一行紅色的 `fb2 doctor`，而不是三週後才發現的驚喜。這裡也沒有 `db restore` 這個動詞：deployment 就是一個資料夾，所以要把它還原，就是把資料夾複製回來 —— 包含 logins、personas 和 consent ledger。
