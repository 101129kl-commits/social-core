# 分析：在 social-core 上做「股票話題熱度監測」（wind）

> 輸入：`docs/wind/research-domain.md`（領域調查）＋ repo 架構調查（2026-12-12，
> 行號對照本 worktree）。本檔是支線 `feature/market-wind` 的分析結論。

## 1. 要解決的問題

使用者想在社群「帶風向炒股」，但本工具的定位不是投資系統，而是
**社群讀寫管線**。因此 wind 的定位定錨在：

> 從已經抓回的社群貼文/留言中，數出「哪些股票被討論、討論量與互動代理量
> 怎麼變」，把升溫/降溫的**數字與樣本**開成一張工作單給外層 agent 判斷。
> 核心不語意、不預測、不建議；發不發文仍走既有 consent→gate→pacer 鏈。

這與 repo 哲學（「你是大腦，工具不是」）完全同構，最接近的現成範例是
`State.author_stats()`（state.py:1096-1127）：「工具只計數、你來判斷」。

## 2. 領域調查的可執行結論

- **互動量比內容更能預測影響**（Cookson & Niessner、SEC Reply Guy）→ wind
  的主指標必須含互動代理量，不只是貼文數。
- **升溫偵測用 robust z-score**（28–60 日 baseline、log1p、中位數/MAD、
  討論量與參與人數同步升才算）→ 全部做成數字 knob。
- **中文辨識要防假訊號**：四碼代號要有符號邊界、公司名與日常詞重疊
  （「統一」「開發金」）需語境共現 → 探**操作者宣告 symbol+alias 清單**，
  core 只做確定性字串比對，不內建 NLP。模糊的交由 wind 工作單上 harness 判。
- **合規界線**（證交法 155 條「散布訊息」、陸證監會「立帖為證」罚則）：
  系統輸出只講熱度，**不輸出確定性漲幅話術**；persona 發文不因 wind
  訊号繞過任何閘門。這是產品紅線，寫進契約。

## 3. 架構調查的關鍵事實（決定設計）

1. **原料已在 DB**：`events.text` 永久保留（retention 只清 raw_json），
   wind 直接掃主 DB 即涵蓋三平台，無需動 read/process 層。
2. **缺口：canonical row 無讚數欄位**（providers/base.py 12 鍵無互動量）。
   → 第一版互動量以「留言/push 列數＋不重複作者數＋container 數」代理；
   真讚數是第二階段（要逐平台動 process 層，且受「not yet measured」誠實律約束）。
3. **工作單協定現成**：`work_orders.kind` 是自由 TEXT，新增 kind 只需改
   flow.py 五處＋SKILL.md 登記。非事件型全域單的正確先例是 risk 單
   （observe.py:574-589），**陷阱**：`expire_stale` 對 `event_id IS NULL`
   的單 4 小時自動過期（state.py:622-625）→ wind 單每輪 scan 時刷新 payload。
4. **排程抄 briefing 不抄 research**：wind 掃本機 DB，無機器級稀缺資源，
   用 `refresh_if_due`＋kv 記上次掃描時間；插在 round 的 reconcile 之後、
   drain 之前（掃到本輪新抓的行）。失敗只記一筆、不炸輪。
5. **pack 不能掛新功能模組**（OPTIONAL_CALLABLES 是封閉清單）→ wind 做在
   core，平台差異放操作者設定的 alias。正確。
6. **設定節是「五份清單」儀式**：config DEFAULT＋loader、Config dataclass、
   knobs.TABLE、default_of/allowed 表、config.toml 註解節。少一处 doctor 紅。
7. **儀表板走 ACTIONS 白名單路徑 A**（`"wind show": {}` 一行＋頁面 tab），
   不動被測試釘死的八站 pipeline。
8. **schema 只准加法**：新表 `wind_observations` 進 SCHEMA 即自動在舊 DB 建出。
9. **送出鏈不可動**：wind 的判讀最多餵給 triage，任何發文意向仍走
   answer→gen→gate→enqueue→pacer。wind 不得新增 block 源。

## 4. 設計決策摘要

| 決策 | 結論 | 理由 |
|---|---|---|
| 資料來源 | 只讀主 DB `events`（text/ts/container/kind/author） | 三平台統一、免動 pack |
| 股票辨識 | 操作者宣告 `[[wind.symbol]]`（symbol＋aliases），字串/regex 確定性比對 | 假訊號交人判，core 保持無聊 |
| 指標 | events_n、comments_n（互動代理）、authors_n、containers_n、升溫倍數 | 無讚數欄位，用代理 |
| 分日 | 按 `[tz]`（`State.today_str` 口徑）；ts=0 列計入 `unknown_ts_n` 不入分母 | 誠實律 |
| 升溫 | 對比 baseline_days 均值，倍數 > min_ratio 且绝对量 > min_events | robust、數字化 |
| 落盤 | 新表 `wind_observations`（UNIQUE(symbol,day) upsert） | 供 baseline/儀表板 SQL 查 |
| 工作單 | kind=`wind`，全域一張、每輪刷新，payload=統計表＋樣本 event_id（可 trace） | 抄 risk 單 |
| 回答 | `answer <id> --reason "判讀"`，核心不因此做任何事 | 判斷歸 harness |
| 儀表板 | ACTIONS 加 `wind show`＋新 tab | 路徑 A，成本最低 |
| 紅線 | 輸出無漲幅預測、無確定性話術；不繞 consent/gate/pacer | 合規＋契約 |

## 5. 風險與明確不做（第一版）

- **不做**：真讚數、單帖熱度（marker 語意因平台而異）、股價對照（第二版再接
  yfinance/twstock，只做话题桶 vs 成交量對齊展示）、自動進 gen prompt、
  任何語意/情緒分類。
- **風險**：alias 重疊日常詞→靠 wind 單上 harness 標記降置信；
  掃描成本（events 全表 range scan）→ 視窗限定 lookback_days，先求正確再優化。
