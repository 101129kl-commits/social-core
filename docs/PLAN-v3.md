# 計畫 v3：一個核心，三個平台的 pack

這份是**設計與實作契約**：為什麼這樣拆、哪些東西歸誰、目前做到哪裡。
行為契約（動詞、退出碼、一輪的步驟）在 `docs/PROTOCOL.md`；
明確留到下一輪的事在 `docs/DEFERRED-NEXT-ROUND.md`。

來源是兩個凍結不改的舊 repo：`D:/fb-tools-2`（facebook v2.0.0）與
`D:/ptt-skill`（pi-ptt-skill 0.1.0）。這輪把它們拆成一個 distribution、
一個平台中立核心，以及 N 個 platform pack。

## 一句話的目標

讓「新增一個平台」等於**新增檔案**，而不是改核心。
核心只問通用的問題；所有平台自己的事實由 pack 回答。

## 架構

```text
一個 distribution = soc（package）
  ├─ soc/core/              平台中立：queue / pacer / budget / window /
  │                        gate / consent / knobs / work order / observe /
  │                        briefing / doctor / dialect / result
  ├─ soc/core/shared/       pacing（額度、視窗、取樣）、queue、humanizer、audit
  └─ soc/platforms/<id>/    每個平台一個 pack：facebook、ptt、threads、fake
```

三個入口是同一份核心的三種口音：`facebook`、`ptt`、`soc`。
`python -m soc.core` 不帶自己的口音，讓 pack 的宣告有機會說話。

每個平台都走同一個三段式：

1. ingest / patrol：抓內容，轉成 canonical events；
2. reply：核心開工作單，外面的大腦回答；
3. publish：通過 gate、pacer、consent 後，由 writer 送回平台。

三段式之外，核心還有一個**平台中立**的排程背景層（`soc/core/briefing.py`）：
操作者在 `[briefing]` 宣告 RSS / JSON / 本機筆記，每輪開始時按
`refresh_every_s` 抓取，`gen` 工作單的 prompt 會拿到一段標明來源與年齡的
背景。它不屬於任何 pack、不開工作單、不自己發現來源；詳見
`docs/BRIEFING.md`。

## 隔離模型

```text
state/<platform>/  自己的 db / queue / audit / work / lock / profiles
state/shared/      ledger.db（身分登記、同意索引、當日跨平台總量）、personas/
config/<platform>/ config.toml（人擁有）+ local.toml（工具寫）
data/              presets、敏感詞表、notables 種子、fixtures
```

- 一個 identity = 一次登入 = 一個 queue = 一個平台。
- 跨平台總量是「第二個 Budget 實例指向共用 DB」，不是新抽象。
- 共用 DB 用 WAL + `busy_timeout`；跨平台扣額是單條 atomic INSERT，
  所以不加共用鎖。
- `soc status-all` 只**唯讀**輪流讀各部署，從不做跨表 JOIN，
  也不把任何東西往上搬。
- `soc watch-all` 在同一行程輪流跑各平台一輪，不起 thread。

## Pack 介面

核心只認下面這些問題。凡是核心需要的平台事實，都必須由 pack 回答；
沉默拿到的是通用降階，不是預設平台的答案。

| 類別 | 核心會問什麼 |
|---|---|
| 必要 | `id`、`display_name`、`container_key(raw)`、`container_prefixes()`、`classify_container(key)` |
| 抓取 | `permalink_ids(url)`、`container_samples()` |
| 閘門 | `text_limits()`、`gate_atoms()` |
| 設定 | `knobs()`（section 必須是 pack id） |
| 節奏 | `pace_class()` |
| 綁定 | `bind_names()`（准許的 `[read]` / `[write]` 名字） |
| 健檢 | `doctor_checks(cfg)` |
| 用語 | `nouns()`（`place` / `comment` / `post` / `send_past` / `send_gerund`） |
| 工具動詞 | `tool_verbs()`（`login`、`x-probe` 等） |
| 帳號模式 | `account_modes()`（Facebook 的 A/C 分岔由 pack 宣告） |
| 採集 | `collect_phase(spec)`（mode C 在核心的瀏覽器上跑 pack 自己的讀取迴圈） |
| presentation | `voice`（facebook / ptt / core） |

核心提供、pack 不准自己實作：patrol 計時器、洗亂順序、讀取額度、
視窗、dedup、style profile、prompt render、queue、pacer、gate 三檔、
consent、persons 表、`trace` / `status` / `risk` / `digest`、retention、lock。

載入時就跑的法則：

- `container_key("") == ""`；`classify_container("")["addressable"] is False`；
  有 `container_samples()` 的話要過不動點檢查。
- manifest 宣告的 hook 必須真的掛在 manifest 上；寫在模組層的
  optional hook 會讓 pack 在載入時被拒。
- pack 的 atom 一律加 `<platform>.` 前綴，不能改核心的 atom。
- pack 的 knob section 必須等於 pack id，type / default / source 都要
  過驗證；type 與 guard 只有一份來源。

## 已註冊的 pack

- **facebook**：核心從小就在講的平台。container grammar、provider
  （browser + Graph API + scraper 的 `db_facebook`）、工具動詞、doctor 的
  selector 檢查、prompt 名詞都在 pack 裡。它刻意不宣告 `pace_class` 與
  `knobs`：facebook 的節奏已經被驗收釘住，硬塞宣告會改掉實機行為。
- **ptt**：第二個真正被註冊的平台。它帶進 board/user/other 文法、
  PTT envelope、七顆 `[ptt]` 旋鈕、Big5 byte 上限、`gate_atoms()`、
  `pace_class()`、reader（`ptt_file`、`ptt`）與 writer（`ptt`）。
  實機寫入仍待 D7。
- **threads**：第三個真平台。browser provider 同時負責讀與寫
  （profile / tags / posts、發文 / 留言 / 回覆），有自己的 session registry
  與三層結構；selector 是 shipped defaults，尚未在真帳號上量過。
- **fake**：測試骨架，用來在沒有真平台的情況下走完整條管線。

## 額度、視窗與節奏

1. `[limits.send_caps]` 是 per-kind 上限；裡面的 `total` 是平台當日
   總量，優先於舊的 `daily_comment_cap`。上限擋下時要把**是哪一顆**
   寫進 queue 列與 audit；`status` 對每個 kind 報 `left` 與 `own_left`。
2. `ActiveWindow` 支援跨午夜與 `start == end`（全日）。
   `out_of_window_action = wait | require_human`：Facebook 用前者，
   PTT 的安靜時段用後者。registry 的 `choices` 會執行。
3. 跨平台軟上限：`ledger.soft_state()` 有四種答案
   `off` / `under` / `over` / `unknown`。超過時，**未經人批准的送出**
   被停成 `needs_human`，不消耗 attempt、不扣當日預算；人已批准的
   可以越過軟上限，但仍受平台自己的硬上限管。
   `$SOC_SOFT_CAP` 是環境變數而不是 `[limits]` key，因為它描述的是
   **這台機器**，寫進 N 份部署設定就會變成 N 個來源。
4. pace class 的數字只會**抬高**等待，不會縮短 facebook 的 lognormal 尺；
   `immediate` 丟掉隨機取樣但保留 site floor。
   兩張上限表取較緊者，並留下 `cap_origin` 說明哪個數字生效。
5. 節奏測試用可注入的 `now_fn` / `sampler` / `rng`；統計宣稱搬到
   n=20,000，端到端驗收改問 pacer 自己的鐘。門檻、rng 與出貨數字
   一個都沒動。細節與紅燈讀法在 `docs/KNOWN-FLAKINESS.md`。

## 閘門、結果與口音

- gate 從 `tier|hold` 升成 `tier|hold|block`。`hold` 是操作者的煞車，
  規則可以 lift；`block` 是站方的物理，規則不能取消，只能由 pack
  提供。`block` 不進 queue、不花 attempt、不把草稿當成已回覆。
- `result.CoreResult` 是統一的內部答案：core rc、`result.REASONS`
  裡的 reason code、訊息、`next_action`、`warnings`、
  `backoff_hint_s`、`retryable`、`human_job`。reason 決定 core rc；
  只有 `dialect.exit_code()` 決定行程退出碼。
- 語音順序：`--dialect` → `$SOC_DIALECT` → `[output] dialect` →
  指令名 → pack 的 `voice` → facebook。`facebook` 不重新包 payload；
  `ptt` 與 `core` 包 envelope。envelope 與 exit code 是同一個決定。
- 核心推薦的指令用 `%PROG%` 佔位，由列印那一刻展開；
  argparse 自己印的 help 要從 `build_parser(prog)` 合成。

## 里程碑

| 里程碑 | 內容 | 狀態 |
|---|---|---|
| M0.1 | facebook 搬進 `soc/core`，providers 進 packs，路徑與 entry points 改掉 | 完成 |
| M0.2 | per-kind 額度、跨午夜視窗、容器文法外化、gate 三檔、CoreResult + 三口音、pack 旋鈕、可重現節奏驗收 | 完成 |
| M1 | PTT pack：文法、口音、旋鈕、byte 上限、reader、writer + 回讀、範例部署 | 離線完成；實機寫入待 D7 |
| M2 | Facebook pack 的事實交回 pack；consent、persona、scope 等既有能力 | 完成 |
| M3 | 共用帳本、身分登記、同意索引、跨平台軟上限、`status-all`、`ledger`、`doctor` 的機器級檢查 | 完成 |
| M4 | mastodon 骨架 pack，用 conformance 證明新增平台不改核心 | 2026-12-09 依指示移除 |
| M5 | skill 與文件 | 已重寫為可讀文件 |
| M6 | Facebook scraper 合併、帳號模式 A/C、Threads pack、三平台 read/write/process 分層 | 完成（瀏覽器行為待實機） |
| M6.1 | 排程背景簡報：RSS / JSON / 本機筆記、每來源節奏、prompt 區塊、`briefing show|refresh`、`doctor` 四態 | 完成 |
| M7.1 | campaign 層第一步：定義檔、共用 DB、`soc campaign` 的 new/show/status/phase 四個動詞、發文引用、階段經同意快照重新對齊（設計契約見 `docs/PLAN-army.md`） | 完成（分支 `army-stock-narrative`） |
| M7.0 | `soc campaign screen`：價量快照的確定性目標篩選——四條門檻帶、「易動」與「不顯眼」兩個分數、槓桿排序 | 完成（分支 `army-stock-narrative`） |
| M7.2 | 敘事注入＋persona 分層：gen prompt 的共用敘事區塊（與 briefing 同層）、變體指派在共用 DB、飽和度預算與發帖當下烙印角度、persona 的 `tier`／`campaign` 欄位（設計契約見 `docs/PLAN-army.md`） | 完成（分支 `army-stock-narrative`） |
| M7.3 | 情緒雷達：triage 的可選 `--sentiment`／`--intensity` 寫進 `sentiment_samples`、`campaign status` 的每容器風向曲線與滲透率（`[penetration]` 門檻）、notables 的 `reply_count`／`replier_count` 兩層影響力（設計契約見 `docs/PLAN-army.md`） | 完成（分支 `army-stock-narrative`） |
| M7.4 | gate 的兩條 campaign 煞車：`campaign_redline`（定義紅線詞＋轄區法源基線，prompt 與 gate 同一份名單）與 `campaign_near_trade`（日誌 `trades` 加法欄位、當日／次日反向賣出壓住今日草稿）；`doctor` 多兩列（重疊警告、目標量 vs 軟上限預覽）（設計契約見 `docs/PLAN-army.md`） | 完成（分支 `army-stock-narrative`） |
| M7.5 | 回饋層：`soc campaign effect` 歸因表（發帖引用×價格觀測×情緒樣本，+0/+1/+5/+20 日與盤中 5/30/60 分鐘窗）、`post_refs` 的 `variant` 加法欄位、疲勞／樣板簽名／bot 佔比三條 finding 乘 risk 工作單（門檻在 `[pollution]`）（設計契約見 `docs/PLAN-army.md`） | 完成（分支 `army-stock-narrative`） |
| M7.6 | 矩陣腳手架與信任階梯：`soc campaign matrix` 從定義生成 N 個部署資料夾（tier、錯開的 active_hours／caps／`created`、定義複製讓它自己過 doctor）、養成中帳號不進 gen 工作單、caps 依 tier 權重切束縛數字且總和不會超過 `$SOC_SOFT_CAP`（設計契約見 `docs/PLAN-army.md`） | 完成（分支 `army-stock-narrative`） |

今日實測：613 項離線檢查全綠；本樹範例設定上 Facebook 30 項 doctor 檢查、
PTT 30 項、Threads 29 項（含 `briefing` 一列與 campaign 三列）；
`soc/core/` 不 import 任何平台模組。

## 驗證策略

測試是契約，不是裝飾。離線為主：fixture provider、假時鐘、
in-process 註冊的 pack，不需要瀏覽器、網路或 PTT 帳號。
新增平台時要證明的是「核心一行都沒改」，不是「我覺得接上了」。

結構掃描（白名單都附理由、雙向檢查）擋住三類復發：核心裡長出平台的
容器文法／名詞、核心 import 平台模組、核心在建議裡寫死某個指令名。
已還的債留在白名單上是犯規，不是成就。

## 反覆出現的教訓

- **一個事實只能有一個來源。** registry、驗證、同意、CLI 各留一份
  清單，就一定會漂；而且漂的方向通常是很安靜的錯。
- **沉默不是許可，也不是別人的事實。** pack 不宣告就降階成通用詞、
  通用限制、不增加檢查；不能被當成「和預設平台一樣」。
- **宣告等於遵守，要寫出來。** 檔案裡有數字但沒人讀，等於沒有；
  為此 `pace_class()` 之類的 hook 的現況必須明講。
- **加長掃描線勝過「我改完了」。** 本輪多次靠更寬的字串掃描抓到
  自己只改了一半；測試比作者對「改乾淨了」的感覺可靠。
- **payload 的形狀要量，不要憑記憶。** 把 `stale_count` 當成 list、
  把 `cross_status` 想成有 `stale`，都讓一個正確的拒絕看起來像故障。
- **不要用放寬門檻換綠燈。** 節奏的紅先問儀器的底線與負荷。
