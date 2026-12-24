# social-core

平台中立的社群發言核心。工具本身**不含模型**：它負責巡邏、判斷、排程與記錄；
需要思考的地方，它開一張「工作單」交給外面的 agent，答案回來後再走後續管線。

## 這套工具在做什麼

第一次使用？把 `docs/deploy.md` 交給你的 agent：它會用白話帶你完成設定，
只問你三件事：放在哪個資料夾、要啟用哪些平台（Facebook／PTT／Threads）、
每個平台／帳號的目標是什麼。

每個平台都走同一個三步流程：

1. **取得內容**：平台的 pack 用 reader 把文章、留言、通知轉成統一的事件。
2. **準備回覆**：核心開出 `triage`、`gen` 等工作單，由外面的模型回答。
3. **送回平台**：答案通過閘門、節奏與同意檢查後，由 pacer 在排定的時間送出。

任何送出之前，永遠要過四道關卡：**閘門（gate）→ 節奏（pacer）→ 同意
（consent）→ 追蹤（status / trace）**。任何一道擋下來，都不會被偷偷略過。

寫草稿時，模型還會拿到一段**排程蒐集的背景資料**：`[briefing]` 宣告的
RSS、JSON 或本機筆記，每一輪開始時依 `refresh_every_s` 抓取。prompt 會標明
這是背景、附上年齡，而且不給 URL；沒有新資料時，它會明說「不要編造」。
briefing 不開工作單，也不是第二套巡邏；來源永遠由人宣告（詳見
`docs/BRIEFING.md`）。

**多個部署也能在同一個敘事下發聲**，那是 campaign 層。「網軍」不是新的
發送系統，而是 N 個既有部署（每個就是一個現有帳號）加上一層共用層
（共享的敘事、節奏、紅線、量測）。部署永遠是唯一發送者；campaign 層只
新增三個事實（campaign 定義、共用狀態 DB、歸因結果）與一道煞車（gate 的
紅線詞與反向交易日誌），四道關卡一條都不動。設計契約見
`docs/PLAN-army.md`，外部證據見 `docs/ARMY-EVIDENCE.md`。

## 快速開始

需要 Python 3.11 以上。在 repo 根目錄，還沒安裝也能先做離線檢查：

```bash
python -m soc.core doctor --json
```

這會列出這個部署還缺什麼，並給出有先後順序的處理清單。接著：

```bash
pip install -e .                 # 可選：pip install -e ".[facebook]"、".[ptt]" 或 ".[threads]"
python -m soc.core init
python -m soc.core status --json
python -m pytest -q
```

安裝後會有三個指令：`facebook`、`ptt`、`soc`。它們共用同一份核心，差別只在
**輸出的口音**（payload 的形狀與退出碼）。平台自己的事實（容器文法、用詞、
字數、節奏、旋鈕、檢查項目）全部由 `soc/platforms/<平台>/` 的 pack 提供。
Threads 的 pack 宣告 `voice = "core"`，所以它的結果要用 `soc` 來讀。

## 每天的五個指令

外面的 agent 只要記住這個循環：

```bash
facebook step --json                  # 跑一輪：巡邏、送出到期項目、開工作單
facebook tasks --json                 # 看還沒回答的工作單
facebook answer <id> --json ...       # 回答（旗標依 order_kind 而定）
facebook ok <draft> | facebook no <draft> --reason "..."   # 放行或拒絕被壓住的草稿
facebook ack --all                    # 通知已轉達，把它們關掉
```

`facebook watch` 只是把同一輪持續執行並持有鎖；另一個 `step` 會以 rc 1 拒絕，
不會讓節奏變成兩倍。詳細規則見 `skill/SKILL.md` 與 `docs/PROTOCOL.md`。

想看整個機器的狀況（而不是一個部署）：`soc serve` 開一個本機網頁儀表板，
每個平台一個分頁，附上與終端機相同的動詞按鈕。預設只聽 `127.0.0.1`。

## 程式碼地圖

```text
soc/core/            平台中立核心：round、gate、pacer、consent、ledger、
                     dialect、doctor、observe、briefing、campaign、work order、
                     knobs 等
soc/core/shared/     共用實作：pacing（額度／視窗／取樣）、
                     queue（store／runner）、humanizer、audit
soc/platforms/       每個平台一個 pack：facebook、ptt、threads、fake；
                     每個真平台都分成 read/、write/、process/ 三層
                     （守則見 docs/PLATFORM-LAYERS.md）
config/              config.toml（Facebook 範例）、ptt.example.toml（PTT 範例）
data/                persona presets、campaign 定義模板、敏感詞表、notables 種子
tests/               離線驗收；不需要瀏覽器或網路
tools/               搬遷與節奏定價用的腳本
```

## 部署隔離

**一個部署就是一個資料夾。** 每個平台有自己的 DB、queue、節奏、閘門規則與
同意紀錄；`state/shared/` 只放共用帳本（身分登記、同意索引、當日跨平台總量）。
跨平台總量是「第二個 Budget 指向共用 DB」，不是新的抽象。

campaign 層在部署之上：共用 DB 放在 `~/.soc` 下（`$SOC_CAMPAIGN` 可覆蓋，
與 ledger、research 同一個兩步規則）；`soc campaign matrix` 為陣列的每個
槽位生成資料夾，既有部署的位元組原封不動。

## 目前進度

| 里程碑 | 內容 | 現況 |
|---|---|---|
| M0 | 把 facebook 搬成平台中立核心，補上縫隙 | 完成 |
| M1 | PTT pack：抓取 → 工作單 → PyPtt 推播與回讀 | 離線完成；實機寫入仍待 D7 |
| M2 | Facebook pack 的各項 fact 交回 pack | 完成 |
| M3 | 共用層：身分登記、同意索引、跨平台軟上限 | 完成 |
| M4 | mastodon 骨架 pack，證明新增平台不必改核心 | 2026-12-09 依指示移除 |
| M5 | skill 與文件 | 已重寫為可讀的繁體中文文件 |
| M6 | 合併 pySocialMediaScrapper 的 Facebook 讀取引擎；Facebook 帳號模式 A/C；Threads pack；三平台 read/write/process 分層 | 完成（瀏覽器行為仍待實機） |
| M7 | campaign 層：N 個部署共享敘事、節奏與歸因（網軍矩陣） | M7.0 至 M7.6 完成，見下段 |

M7 是 campaign 層，拆成七個子里程碑，全部在 `army-stock-narrative` 分支完成。
說白話：這一層讓 N 個部署在同一個敘事下發聲——建立 campaign 定義，把已送出
貼文的引用記進共用 DB（只記引用，不複製文字）；`phase` 移動階段，各部署下一輪
經同意快照重新對齊；`screen` 從價量快照挑目標；寫草稿時模型拿到共用敘事區塊，
每個部署從自己的角度寫，不會寫成同一個樣板；情緒樣本彙成每容器風向曲線，
疊上滲透率與 notables 兩層影響力；gate 有兩條煞車——紅線詞與反向交易日誌；
`effect` 把發帖引用、價格觀測與情緒樣本接成歸因表，並把疲勞、樣板簽名、
bot 佔比三條 finding 餵進 risk 工作單；`matrix` 生成 N 個槽位的部署資料夾，
年齡小於 7 天的帳號是旁觀型，不寫草稿。設計契約見 `docs/PLAN-army.md`；
剩下的只有真實帳號與實機寫入（仍等 D7）。

今日實測（可直接重跑）：`pytest -q` 為 **613 通過、0 失敗**（共 616 項；3 項
跳過：它們需要只在合併工作區才有的備份／樣本檔）；`python -m soc.core doctor`
在本樹的範例設定上是 **Facebook 30 項、PTT 30 項、Threads 29 項**（含 `briefing`
一列與 campaign 三列；檢查數會隨 scope、persona、provider 增減，重點是紅的那
幾項）。剛 checkout 的樹上有 5 項紅是「尚未部署」，不是程式壞了。

## 文件導覽

- `docs/PROTOCOL.md`：行為契約——一輪的步驟、動詞、退出碼、工作單、閘門、
  節奏、scope、同意與追蹤。
- `docs/PLAN-v3.md`：設計與實作契約——為什麼這樣拆、pack 的介面、里程碑。
- `docs/HANDOVER.md`：接手指南——現況、驗證指令、不能碰的規則、下一刀。
- `docs/DEFERRED-NEXT-ROUND.md`：本輪刻意不做的項目與啟動條件。
- `docs/deploy.md`、`docs/live-check.md`：部署與實機驗收清單。
- `docs/SIMULATION.md`：模擬步驟——從使用者椅子把 skill 丟給 agent，需要
  你動手的地方用【你】標記。
- `docs/BRIEFING.md`：排程背景簡報——來源格式、prompt 契約、失敗處理。
- `docs/KNOWLEDGE.md`：知識層——耐久筆記、標籤、合併與精簡。
- `docs/RESEARCH.md`：研究流程——共用排單、搜尋端點、結果寫回知識層。
- `docs/PLAN-army.md`：M7 規劃——campaign 層如何把既有部署組成一個陣列。
- `docs/ARMY-EVIDENCE.md`：M7 的外部證據——網路研究（論文、處分、案例）
  對能力清單的修正（目標、交易時鐘、轄區）。
- `docs/PLATFORM-LAYERS.md`：新增平台的三層守則（read / write / process）。
- `docs/KNOWN-FLAKINESS.md`：節奏驗收的歷史問題，以及現在該怎麼讀紅燈。
- `docs/PTT-API.md`：PyPtt 2.3.19 的實際能力與離線／實機界線。
- `docs/PACKAGING.md`：打包成 wheel／sdist 與 agent skill。
- `skill/SKILL.md`：給外面 agent 的每日操作守則。

## 還不能當成已證明的事

PTT 的**實機寫入**沒有驗證過：需要帳號，以及人從同一個出口 IP 手動完成
2FA。離線測試只證明巡邏、工作單、推播路徑與回讀判斷的邏輯；五個尚未
接線的寫入 kind（`reply`、`post`、`mail`、`delete`、`money`）會明確回
`precondition:` 並說「NOT been sent」，不會假裝送出。

Facebook 的 **Task A1** 也還沒完成：模式 A 需要一次人工登入
`<identity>-read` 這個 persistent profile，而目前只登入過 writer profile。
Threads 的 selector 是 shipped defaults，**沒有在真帳號上量過**；`doctor`
會直接寫 "not yet measured"，第一次 live run 才是 selector 的驗收。
這棵樹沒有在這一輪啟動 Chromium。

campaign 層同樣全部在離線證明：矩陣生成的陣列全程跑 fake provider 與
`--no-send`；真實帳號、出口 IP 與 2FA 是上線那天才面對的事（仍等 D7）。