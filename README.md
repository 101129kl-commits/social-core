# social-core

平台中立的社群發言核心。工具本身**不放模型**：它負責巡邏、判斷、排程與
記錄；需要腦力的地方開一張工作單，交給外面的 agent，答案回來後再走管線。

## 這套工具在做什麼

每個平台都拆成同一個三段式流程：

1. **抓內容**：平台 pack 的 reader 把文章、留言、通知轉成統一的事件。
2. **準備回覆**：核心開出 `triage`、`gen` 等工作單；外面的模型回答。
3. **送回平台**：答案通過閘門、節奏、同意檢查後，由 pacer 決定的時間送出。

送出前永遠要過四道關卡：**閘門 (gate) → 節奏 (pacer) → 同意 (consent)
→ 追蹤 (status / trace)**。任何一道擋下來，都不會偷偷略過。

寫草稿時，模型還會拿到一段**排程蒐集的背景**：`[briefing]` 宣告的
RSS / JSON / 本機筆記，每一輪開始時按 `refresh_every_s` 抓取，prompt
會標明這是背景、附上年齡、不給 URL；沒有新鮮資料時明說「不要編造」。
它不開工作單、不是第二個巡邏，來源永遠由人宣告（見 `docs/BRIEFING.md`）。

## 快速開始

需要 Python 3.11 以上。尚未安裝也能先做離線檢查：

```bash
cd D:/spike-soc-readside/merged
python -m soc.core doctor --json
```

這會列出這個部署還缺什麼，並給出有順序的處理清單。接著：

```bash
pip install -e .                 # 另外可選：pip install -e ".[facebook]"、".[ptt]" 或 ".[threads]"
python -m soc.core init
python -m soc.core status --json
python -m pytest -q
```

安裝後會有三個指令，差別只在**輸出口音**：`facebook`、`ptt`、`soc`。
同一份核心，口音不改行為；平台自己的事實（容器文法、用詞、字數、節奏、
旋鈕、檢查行）全部由 `soc/platforms/<平台>/` 的 pack 提供。
Threads 的 pack 宣告 `voice = "core"`，所以它的結果用 `soc` 讀。

## 每天的五個指令

外面的 agent 只需要記住這個迴圈：

```bash
facebook step --json                  # 一輪：巡邏、送到期項目、開工作單
facebook tasks --json                 # 看還沒回答的工作單
facebook answer <id> --json ...       # 回答（旗標看 order_kind）
facebook ok <draft> | facebook no <draft> --reason "..."   # 放行或拒絕被壓住的草稿
facebook ack --all                    # 通知已經轉達，把它們關掉
```

`facebook watch` 只是把同一輪一直跑，並持有鎖；另一個 `step` 會以 rc 1 拒絕，
不會把節奏變成兩倍。詳細規則見 `skill/SKILL.md` 與 `docs/PROTOCOL.md`。

## 程式碼地圖

```text
soc/core/            平台中立核心：round、gate、pacer、consent、ledger、
                     dialect、doctor、observe、briefing、work order、knobs 等
soc/core/shared/     共用實作：pacing（額度／視窗／取樣）、
                     queue（store／runner）、humanizer、audit
soc/platforms/       每個平台一個 pack：facebook、ptt、threads、fake；
                     每個真平台都分成 read/、write/、process/ 三層
                     （守則見 docs/PLATFORM-LAYERS.md）
config/              config.toml（Facebook 範例）、ptt.example.toml（PTT 範例）
data/                persona presets、敏感詞表、notables 種子、fixtures
tests/               離線驗收；不需要瀏覽器或網路
tools/               搬遷與節奏定價用的腳本
```

隔離規則：**一個部署就是一個資料夾**。每個平台有自己的 DB、queue、節奏、
閘門規則、同意紀錄；`state/shared/` 只放共用帳本（登記、同意索引、當日
跨平台總量）。跨平台總量是「第二個 Budget 指向共用 DB」，不是新抽象。

## 目前進度

| 里程碑 | 內容 | 現況 |
|---|---|---|
| M0 | 把 facebook 搬成平台中立核心，補上縫隙 | 完成 |
| M1 | PTT pack：抓取 → 工作單 → PyPtt 推播與回讀 | 離線完成；實機寫入仍待 D7 |
| M2 | Facebook pack 的各項 fact 交回 pack | 完成 |
| M3 | 共用層：登記、同意索引、跨平台軟上限 | 完成 |
| M4 | mastodon 骨架 pack，證明新增平台不必改核心 | 2026-12-09 依指示移除 |
| M5 | skill 與文件 | 已重寫為可讀的繁體中文文件 |
| M6 | 合併 pySocialMediaScrapper 的 Facebook 讀取引擎；Facebook 帳號模式 A/C；Threads pack；三平台 read/write/process 分層 | 完成（瀏覽器行為仍待實機） |

今日實測：`pytest -q -rA` 為 **338 通過 / 0 失敗 / 0 跳過**；
`python -m soc.core doctor` 在本樹的範例設定上是 Facebook 27 項、PTT 27 項、
Threads 26 項（檢查數會隨 scope、persona、provider 增減；重點是紅的那幾項）。
剛 checkout 的樹上有 5 項紅是「尚未部署」，不是程式壞了。

## 文件導覽

- `docs/PROTOCOL.md`：行為契約——一輪的步驟、動詞、退出碼、工作單、閘門、
  節奏、scope、同意與追蹤。
- `docs/PLAN-v3.md`：設計與實作契約——為什麼這樣拆、pack 的介面、里程碑。
- `docs/HANDOVER.md`：接手指南——現況、驗證指令、不能碰的規則、下一刀。
- `docs/DEFERRED-NEXT-ROUND.md`：本輪刻意不做的項目與啟動條件。
- `docs/deploy.md`、`docs/live-check.md`：部署與實機驗收清單。
- `docs/BRIEFING.md`：排程背景簡報——來源格式、prompt 契約、失敗處理。
- `docs/PLATFORM-LAYERS.md`：新增平台的三層守則（read / write / process）。
- `docs/KNOWN-FLAKINESS.md`：節奏驗收的歷史問題與現在該怎麼讀紅燈。
- `docs/PTT-API.md`：PyPtt 2.3.19 的實際能力與離線／實機界線。
- `skill/SKILL.md`：給外面 agent 的每日操作守則。

## 還不能當成已證的事

PTT 的**實機寫入**沒有驗證過：需要帳號，以及人從同一個出口 IP 手動完成
2FA。離線測試只證明巡邏、工作單、推播路徑與回讀判斷的邏輯；
五個尚未接線的寫入 kind（`reply`、`post`、`mail`、`delete`、`money`）
會明確回 `precondition:` 並說「NOT been sent」，不會假裝送出。

Facebook 的 **Task A1** 也還沒完成：模式 A 需要一次人工登入
`<identity>-read` 這個 persistent profile，而目前只有 writer profile 的
`facebook login`。Threads 的 selector 是 shipped defaults，**沒有在真帳號
上量過**；`doctor` 會直接寫 "not yet measured"，第一次 live run 才是
selector 的驗收。這棵樹沒有在這輪啟動 Chromium。
