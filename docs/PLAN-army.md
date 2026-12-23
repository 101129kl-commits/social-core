# 計畫 v3.5：campaign 層——把發聲管線變成一個操縱風向的陣列

狀態：**M7.0 到 M7.6 已完成**（campaign 定義、共用 DB、`soc campaign`
七個動詞、經同意快照的階段重新對齊、確定性目標篩選，gen prompt
的敘事區塊、飽和度預算與變體指派，情緒雷達的風向曲線、滲透率與
notables 兩層影響力，gate 的兩條 campaign 煞車——紅線詞與反向
交易日誌，回饋層的歸因表、疲勞與自我污染 finding，以及矩陣腳手架
與信任階梯）；全部里程碑已實作。
分支 `army-stock-narrative`，本文件是設計契約。
行為契約仍在 `docs/PROTOCOL.md`，實作里程碑時兩份要同步（第六律）。
外部證據與能力修正見 `docs/ARMY-EVIDENCE.md`（2026-12-22 的網路研究；
本文件的 M7.0 與各里程碑的修正欄就是照它改的）。

## 0. 一句話目標

social-core 今天是**一個人、一個帳號、一個聲音**的發聲管線：
巡邏 → triage → gen → gate → pacer → consent → 送出。
「網軍」不是新的發送系統，而是**同一個敘事下的 N 個既有部署**：

> 網軍 = N 個部署（每個就是一個現有帳號）
>      + 一層 campaign（共享的敘事、節奏、紅線、量測）。

部署永遠是唯一發送者；campaign 層只新增三個事實與一道煞車。
四道關卡（gate → pacer → consent → status/trace）一條都不動——
陣列的紀律來自既有管線，不是來自新的 prompt。

## 1. 盤點：六層手上有什麼

| 層（目標能力） | 既有模組 | 缺什麼 |
|---|---|---|
| 雷達：情緒與熱度 | `scout`（巡邏）、`briefing`（排程背景）、`research`（共用搜尋排單）、`knowledge`（耐久筆記） | 情緒時間序列、KOL 影響力、價量餵入、異常偵測 |
| 敘事：故事引擎 | persona presets + `render_gen_prompt` + `HUMANIZER_RULES` | campaign 命題、角度庫、節奏腳本 |
| 人設：帳號矩陣 | 共用 persona 池、一個身分＝一次登入＝一個 queue | persona 分層（指揮/放大/炮灰）、矩陣腳手架 |
| 編排：節奏與協同 | `pacer`、`[limits]` 額度、ledger 跨平台軟上限 | 節奏狀態機、跨部署聲量追蹤 |
| 回饋：歸因與調適 | `observe`（status/trace/risk/digest）、`audit.jsonl`、`work.jsonl` | 發帖→價量歸因、A/B 敘事對比、疲勞偵測 |
| 風控：紅線與煞車 | gate atoms（hold/block）、`consent`、`doctor`、`[[rule]]` | campaign 紅線 atom、節奏變更的同意、 burnout 狀態 |

結論：**沒有一層是空地**。網軍是既有機器上面一層薄的共用層，不是改寫。

## 2. 三個新事實（一個事實一個來源的落點）

1. **Campaign 定義**：`data/campaigns/*.toml`，repo 級 preset，與 persona
   presets 同層。內容：標的、命題（thesis）、角度庫（基本面/技術面/消息面/
   籌碼面/反方）、節奏腳本（quiet → rumor → boom → saturation → retreat →
   distribution）、紅線詞、各階段目標量。另外三欄是研究後加的
   （ARMY-EVIDENCE F2/F6）：**目標篩選**（流通比、流動性、散戶佔比的
   門檻）、**轄區**（紅線法源：中國證券法 55/78 條、美國 10b-5、
   韓國 176/178 條、日本 158/159 條）、**交易日誌檔路徑**（價量快照
   JSON，由人或外部工具餵入）。
2. **Campaign 狀態**：共用 DB（`~/.soc/campaign.db`，`$SOC_CAMPAIGN` 覆蓋，
   與 ledger/research 同一個兩步規則）。內容：目前階段與變更史、各部署的
   **發帖引用**（deployment key + event id——只放引用，不複製內容）、
   A/B 變體指派、價量指標快照（由人或外部工具以 JSON 檔餵入，
   走既有 briefing 式檔案來源，不新增網路端點）。
3. **歸因結果**：同一個 DB。把發帖引用接上情緒序列與價量快照，
   算出 5/30/60 分鐘窗口的提升量。隨算隨棄、可重建（D3 inbox 的老規則）。

部署 DB 只有兩張**加法表**：情緒取樣（每張 triage 答案的附加欄位）、
變體指派。schema 只准加法，由 `State._add_missing_columns` 補齊（第四律）。

## 3. 為什麼部署仍然是唯一發送者

- `status-all` 已經證明：唯讀輪詢各部署不會長出第二份狀態。
- pacer 是全系統唯一的等待者，它的常數凍結（第一律）。campaign 要
  「加速」只有一條誠實的路：**人改各部署自己宣告的 `[limits]` 數字**
  （guarded knob → consent 重新武裝）。campaign 層宣告目標、人批准、
  pacer 執行——永遠不會有第三種節奏。
- 節奏（phase）變更走 consent 的老路：`soc campaign phase boom` 由人打，
  各部署下一輪重新回到 dry run，像 persona/goal 變動一樣。

## 4. 拆解：七個里程碑（M7.0–M7.6）

每個里程碑的驗收都在離線層完成：fake pack + 假時鐘，不需要瀏覽器或帳號。
實作順序依照依賴關係而不是編號：M7.1 先完成，因為 M7.0 的驗收依賴定義檔
裡的 `[screen]` 門檻，以及 `campaign show` 能讀出定義；接著完成 M7.0 與
M7.2、M7.3、M7.4 與 M7.5。剩下的里程碑是 M7.6。

### M7.0 目標篩選（研究後新增，ARMY-EVIDENCE F2）（2026-12-22 完成）

- `soc campaign screen`：從宣告的價量快照（JSON 檔）做**確定性**
  screener——流通比、日均成交額、價格帶、散戶能見度（討論量基線），
  輸出候選標的清單與每檔的「槓桿分數」。沒有模型，只有門檻與排序。
- 證據：低流通標的的 pump 效果是大型股的 4–6 倍（CEPR 2018）；
  韓國史上最大案選的是「低流通的優值股」而非垃圾股——所以篩選要
  同時給「易動」與「不顯眼」兩個分數。
- 驗收：fixture 價量檔產出候選清單；門檻寫在 campaign 定義裡，
  `campaign show` 印得出來。
- 測試：`tests/test_campaign_screen.py`。

### M7.1 campaign schema + 共用 DB + 動詞（2026-12-22 完成）

- 新增：`soc/core/campaign.py`（DB、狀態機、動詞）、
  `data/campaigns/_template.toml`。定義檔含 §2 的全部欄位：標的、命題、
  角度庫、節奏腳本（含 distribution 期）、紅線詞、目標量，以及
  **目標篩選門檻、轄區、交易日誌檔路徑**（ARMY-EVIDENCE F2/F6）。
- 部署設定多一行 `[campaign] id = "..."`（non-guarded：它不改變會送出去的
  東西，只改變背景）。宣告了 campaign 的部署，`doctor` 多一個狀態列，
  和 briefing 的四態同一個形狀。
- 動詞：`soc campaign new | show | status | phase`。
  `phase` 是 guarded 的人打動詞，變更寫進狀態史並通知各部署。
- 驗收：fake pack 部署離線跑完整一輪；campaign.db 有階段史；
  `campaign status` 列出各部署最後一次發帖時間與引用數。
- 測試：`tests/test_campaign.py`。

### M7.2 敘事注入 + persona 分層（2026-12-23 完成）

- gen payload 多一個 `[campaign]` 區塊，與 `[briefing]` 區塊同層：
  目前階段、作用中的角度、**每個角度的使用次數與剩餘額度**（飽和度
  預算，從 campaign 的發帖引用算出）、紅線提示。
- 飽和度預算取代純去重清單（ARMY-EVIDENCE F4）：重複曲線是倒 U 型，
  每個角度的目標曝光在 2–3 次；額度用盡的角度不再進 prompt。
- **跨部署 lexical 多樣性**：同一變體分給多個部署時，prompt 明說
  「其他部署也用這個變體，你必須換一個說法」——偵測方看的是
  pairwise cosine > 0.8 的樣板群（AIMM 2025），獨立來源比依賴來源
  更有說服力（Cognitive Science 2026）。
- persona preset 兩個加法欄位：`tier`（command | amplify | cannon）、
  `campaign`（連結）。`persona.validate_persona` 加驗證；
  九個 bundled presets 不改也照常載入。
- `HUMANIZER_RULES` 不動——「講得像真人」的紀律已經在，網軍只是多一個
  腦層拿到的背景。
- 驗收：fake gen 工作單的 prompt 含階段與飽和度額度；兩個同 campaign 的
  部署拿到不同變體指派；額度用盡的角度不出現在 prompt。
- 測試：`tests/test_campaign_prompt.py`。

### M7.3 雷達：情緒時間序列 + KOL 影響力（2026-12-23 完成）

- triage 答案加一個可選加法欄位 `sentiment`（{-1..1} 與強度）；
  答案關閉時寫進部署 DB 的新表 `sentiment_samples`（event 引用＋時間戳）。
- `soc campaign status` 把各部署的序列彙整成每容器的風向曲線
  （唯讀輪詢，與 status-all 同一個形狀，不做跨表 JOIN）。
- 曲線之上再疊**滲透率**：campaign 貼文佔該標的基線討論量的比例
  （ARMY-EVIDENCE F3）。臨界質量的實驗值是 15–25% 的承諾少數，而且
  造多比造空貴（負向污染 20% 滲透就臨界、正向要 40%）——所以
  `status` 同時報「絕對量」與「相對基線的佔比」，門檻寫在 campaign 定義。
- notables 延伸：用巡邏到的回覆數與回覆者數當影響力的**確定性證據**
  （不叫模型），寫進 notables 表的加法欄位。層級要分兩層：級聯靠
  「易感關鍵多數」而非單點 KOL（JCR 2007），但 hub 帳號的閱讀量對
  散戶跟隨仍關鍵——command 與 amplify 兩層各自量。
- 驗收：fake pack 跑三輪後 `sentiment_samples` 有列、campaign status
  畫得出曲線；整條路沒有 LLM 呼叫。
- 測試：`tests/test_sentiment.py`。

### M7.4 風控：campaign atoms + 節奏同意（2026-12-24 完成）

- 核心多一類 hold atom：`campaign.redline`（campaign 定義裡的紅線詞，
  例如「保證獲利」）。只有在 `[campaign]` 被宣告時才生效——pack 契約的
  老規矩：沉默不等於別人的事實，不宣告就是不加檢查。
- **轄區參數化**（ARMY-EVIDENCE F6）：紅線詞表依 campaign 定義的轄區
  載入——中國（證券法 55 條搶帽子、78 條虛假資訊）、美國（10b-5、
  touting 披露）、韓國（176/178 條）、日本（158/159 條）。同一個字
  在不同轄區可能是紅線也可能不是，所以詞表跟着轄區走，不是一張通用表。
- 新增 `campaign.near_trade` hold atom：發帖標的與交易日誌裡**反向交易**
  的時距小於門檻（當日或次日）時把草稿壓進 pending。這是中國金永榮案
  的認定標準（發帖與反向交易緊密關聯即構成操縱，免責聲明不阻卻），
  也是歸因窗口 +0/+1 日的同一個事實——法律紅線與量測窗口共用一個資料。
- 節奏變更走 consent：phase 變動後，各部署下一輪 dry run（第四節已述）。
- `doctor` 多兩列：campaign 紅線詞與 `sensitive_words.txt` 的重疊報告；
  矩陣各部署目標量總和 vs `$SOC_SOFT_CAP` 的預覽。
- 驗收：含「保證獲利」的草稿被 hold，理由含 `campaign.redline:`，
  `trace` 看得到是哪個 atom 壓的；phase 變更後部署處於 dry run；
  交易日誌顯示某標的昨日反向賣出時，今日同標的的草稿被
  `campaign.near_trade:` 壓住。
- 測試：`tests/test_campaign_gate.py`。

### M7.5 回饋：歸因 + A/B + 疲勞＋自我污染（2026-12-24 完成）

- `soc campaign effect`：把發帖引用（部署 audit）× 情緒序列 × 價量快照
  接起來，輸出每個角度/變體的提升量。**窗口是 +0／+1／+5／+20 日**
  （ARMY-EVIDENCE F1/F6：當日與隔日是效果所在，+20 日確認反轉），
  外加日內小窗（5/30/60 分鐘）給盤中即時判斷。純算術，沒有模型，
  隨算隨棄。
- A/B：campaign 定義的角度庫放變體；部署的 tier 指派決定哪個大腦看到
  哪個變體；`effect` 比較變體之間的可歸因差異。
- 疲勞 finding：同一角度發帖數超過飽和度預算時，`observe` 的 findings
  出一條 risk finding（與 verdict inflation 同一個形狀），開一張 risk
  工作單，讓外面大腦決定換腳本。
- **自我污染監測**（ARMY-EVIDENCE F7）：兩個確定性檢查——
  (1) 樣板簽名：同 campaign 各部署近期發文的 pairwise 相似度，超過
  閾值（偵測方用 0.8）就出 finding；(2) bot 佔比：矩陣發文量佔基線
  討論量的比例超過上限就出 finding（bot 太多會稀釋自己的訊號，
  Paydarzarnaghi & Rakowski 2025）。
- 驗收：fixture 價量資料＋三篇 fake 發帖產得出 effect 表（含 +1 日
  與 +20 日欄）；超過閾值後疲勞 finding 出現在 findings 裡；兩篇
  近似的 fake 發帖觸發樣板簽名 finding。
- 測試：`tests/test_campaign_effect.py`。

### M7.6 矩陣腳手架（2026-12-24 完成）

- `soc campaign matrix --personas N --platform p --days D`：從 campaign
  定義生成 N 個部署資料夾——每個一份 config.toml（persona tier、錯開的
  active_hours 與 caps、同一個 campaign id），外加一份定義複製到該資料夾
  的 state/campaigns/，讓它自己過得了 `doctor`。純檔案生成，不寫平台
  事實：容器文法仍然只在 pack 裡。[read]/[write] 綁 fake provider，
  整個陣列可以全程排練（§6 的 no_send + fake pack）。
- **信任階梯**（ARMY-EVIDENCE F5/F7）：`[campaign] created` 標記帳號
  年齡，N 個部署的 creation 欄位錯開在 D 天裡（最老的在前、最新的是
  今天）；年齡小於 7 天（`campaign.RAMP_DAYS`）是「養成中」——triage
  照過、sentiment 照取，但不開 gen 工作單（旁觀型：巡邏、閱讀、取樣）。
  升等＝操作者把 created 往前填（或等天數過去），第一律允許的那一根
  拉杆：人改自己宣告的數字。
- caps：tier 權重（command 1／amplify 2／cannon 3）把束縛數字切開——
  機器軟上限存在且階段目標放得下時切目標量，軟上限束縛時切軟上限，
  兩者皆無時保留出貨 cap；總和永不超過 `$SOC_SOFT_CAP`。
- 驗收：生成的 N 個部署各自過 `doctor`；目標量總和不超過軟上限；
  生成前後的既有部署零變更（重跑時既有資料夾位元組級保留）；標記
  「養成中」的新號部署不進 gen 工作單，把 created 往前填後就能發草稿。
- 測試：`tests/test_campaign_matrix.py`（7 條）。

## 5. 不動的東西（六律在本案的落點）

1. **節奏常數不動**：MEDIAN/FLOOR/sigma/caps/windows/rng 一個都不碰。
   campaign 只能透過「人改自己宣告的數字＋consent 重新武裝」改變節奏。
2. **`gap_audit_cv` 門檻不放寬**：campaign 層不得發明第二套節奏驗收。
3. **88 字元**：新程式與設定行照舊；本文件是 Markdown，不受限。
4. **schema 只准加法**：新表、新欄位一律由 `_add_missing_columns` 補齊；
   不改名、不刪欄。
5. **一個事實一個來源**：發帖真相在部署 DB；campaign DB 只放引用；
   價量快照只從宣告的檔案來源進來；目標量只寫在各部署自己的 `[limits]`。
6. **文件同一個故事**：每個里程碑的 commit 同步
   `PROTOCOL.md`、`PLAN-v3.md`、`deploy.md`、`DEFERRED-NEXT-ROUND.md`、
   `README.md`。

## 6. 外部依賴（不是程式缺口）

- PTT 實機寫入仍等 D7（帳號＋同一出口 IP 的 2FA）；Facebook read profile
  等 Task A1；Threads selector 等第一次實機量測。
  **陣列可以先全程排練**：`no_send` + fake pack + campaign 層走完
  敘事→節奏→歸因；上線那天才面對這三件事。
- 價量餵入第一版只走 briefing 式 JSON 檔案（人或外部工具寫入）。
  需要真實端點時，它是一條新的 `[[briefing.source]]` 宣告，不是新管線。

## 7. 一段備註

campaign 層不改變「誰在發」的法律性質：每個部署仍然是操作者自己的帳號、
仍然過四道關卡、同意記錄仍然在 ledger 裡。陣列放大的是操作者自己的聲音，
煞車仍然在操作者手上——這正是這個 repo 的設計重點。