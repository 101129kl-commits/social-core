# 規劃：wind（股票話題熱度監測）里程碑

> 依據 `docs/wind/analysis.md`。原則：核心無聊、判斷歸外層、schema 只准加法、
> 送出鏈不動。每個里程碑可獨立跑 `PYTHONUTF8=1 python -m pytest -q tests/` 驗證。

## M1 — 掃描核心（純確定性）

1. `soc/core/wind.py`（新檔）：
   - `parse_symbols(wind_cfg)` → `[{symbol, aliases[]}]`（別名正規化：小寫、
     全形轉半形由呼叫端做；四碼代號加邊界 regex）。
   - `scan_events(rows, symbols, days, cfg, today)` → 每 symbol×day 統計
     `{events_n, comments_n, authors_n, containers_n, unknown_ts_n, sample_ids[]}`。
   - `heat(observations, cfg)` → 對比 baseline 的升溫標記（倍數＋絕對門檻）。
   - `scan_if_due(cfg, st, now)` → 依 `[wind] refresh_every_s`（kv 記
     `wind_last_scan_at`）決定要不要掃；例外回 dict 不拋。
2. `state.py`：SCHEMA 加表 `wind_observations(symbol, day, events_n,
   comments_n, authors_n, containers_n, unknown_ts_n, sample_json,
   scanned_at, PRIMARY KEY(symbol, day))`；`upsert_wind_obs()`、
   `wind_observations(symbol=None, since_day=None)`。
3. 設定五件套：`config.py`（DEFAULT_WIND＋Config.wind＋`_wind_settings`）、
   `knobs.py`（TABLE["wind"]，全 guarded=False；`[[wind.symbol]]` 比照
   `[[briefing.source]]` 處理）、`default_of/allowed` 補列、
   `config/config.toml` 加註解節。
4. `tests/test_wind.py` 單元部分：tmp State 直灌 events（抄
   test_briefing._cfg）→ 掃出正確計數；別名比對（大小寫/全半形）；
   ts=0 不入分母；baseline 窗口 tz 分日；升溫倍數邊界。

## M2 — 接進一輪與工作單

1. `step.py`：reconcile 之後、drain 之前呼叫 `wind.scan_if_due`，結果放
   `out["wind"]`（升溫清單或 off/quiet/skipped 四態，比照 briefing 誠實風格）。
2. `flow.py`：`ORDER_KINDS += ("wind",)`；`open_wind(st, payload)` 全域一張
   單（學 risk：每輪刷新 payload，規避 expire_stale）；`order_payload`
   wind 分支（統計表＋samples＋`answer_with="--reason <判讀>"`）；
   `order_line` wind 分支；`answer()` wind 分派 → `answer_wind`
   （記錄判讀、mirror task_done，核心不做事）。
3. 整合測試：`live` fixture 走 `wind scan`→`tasks --kind wind`→
   `answer <id> --reason`；確認 wind 單不產生 draft、不觸碰 queue。

## M3 — 介面

1. `verbs_data.py`：`wind` 動詞（`scan` 手動掃一次／`show` 最新快照與升溫
   ／`list` 歷日觀測），三個指令名自動共用。
2. `dashboard.py`：ACTIONS 加 `"wind show": {}`；`dashboard_page.html`
   比照 knowledge pane 加一個 tab（lazy load）。

## M4 — 文件同步（HANDOVER 鐵律 6）

- `docs/PROTOCOL.md` §4：登記 wind 工作單。
- `skill/SKILL.md` 工作種類清單：補 `wind`。
- `docs/wind/` 留本三檔（research-domain / analysis / plan）。

## 第二階段（明確排後，先不做）

- 真互動量：各平台 `process/rows.py` 正規化讚/推數進 raw scalar，wind 再讀；
  逐平台量測才敢宣告。
- 股價對照：yfinance/twstock 拉日 K，只做「話題桶 vs 成交量」展示列。
- wind 升溫訊號以 briefing 契約（無 URL、硬上限）進 gen prompt 背景塊。

## 驗收定義（M1–M4）

- 全套 pytest 綠；`wind scan` 在 fake/真部署都能跑；升溫時 `tasks` 出現
  wind 單、回答只留判讀；doctor 無新紅燈；儀表板 wind tab 顯示最新快照。
- 紅線自查：輸出無漲幅預測字樣；consent/gate/pacer 測試全部未改仍綠。
