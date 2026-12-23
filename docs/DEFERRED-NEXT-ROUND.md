# 本輪刻意不做、留到下一輪的事

每項都寫清楚：要做什麼、為什麼留、什麼時候啟動、怎麼驗收。
目的是讓接手的人不必重新摸索。

## D1 新平台的「完整功能」

- **2026-12-09 更新：M4 的 `mastodon` 骨架 pack 已依指示移除。** 它曾宣告
  自己的容器文法、prompt 名詞、可綁定的 purpose（含核心沒有的 `toot`）、
  醫生檢查行與中性 voice，並證明骨架走的是既有 registry 大門、核心不包含
  它的 import。
- **仍不做**：reader / writer / provider、rows 雙參考、`send()` 不睡、
  per-kind caps、視窗行為、媒體、hashtag 巡迴、限流退避、名人查證。
  這些是「升級成完整平台」時的工作，不是骨架的驗收條件。
- **啟動**：真的要上第二個社群平台時，再從 skeleton pack 開始。
  骨架本身已經買到最重要的價值：介面不被發明的機會。
- **驗收（已過）**：第三個 pack 通過同一組 registry / 文法 / 部署
  conformance，核心只多一條 generic registry 項目，沒有平台邏輯。

## D2 dashboard（2026-12-10 完成）

- **為什麼留（歷史）**：舊 facebook 的教訓是「看板是主介面」，人要盯畫面才知道
  系統在幹嘛。新設計的原則是：`status` 是表面，dashboard 只是它的一個
  renderer，**不准有自己的迴圈**。
- **已做（2026-12-10）**：`soc serve`（`soc/core/dashboard.py`）。一頁列出共用
  帳本裡的每個部署，每個平台一個分頁；資料就是 `status-all` 讀的那些列
  （各部署自己的 DB，唯讀）。控制項（`status`、`pending`、`tasks`、`digest`、
  `pause`、`resume`、`ack --all`、`ok`、`no`、`step`）一律以子程序執行同一個
  CLI 對該部署的 `--config`／`--state`，所以鎖、閘門、同意與節奏都還是同一套，
  沒有第二套狀態。預設只聽 `127.0.0.1`；非本地位址要明說 `--allow-remote`，
  寫入請求帶 per-process token 並檢查 Host／Origin。
- **仍不做**：把待辦鏡像或花費搬進另一個儲存（D3 的選項 4 仍然沒選）、
  在頁面裡新增排程器、或讓頁面自己決定要做什麼。
- **2026-12-10 v2**：頁面改版。`/api/detail` 現在解開三種口音（facebook 直出、
  ptt／core 的 `{ok, data}` 包裝；以前非 facebook 部署的詳細狀態是空的）、
  帶回待批草稿／未確認通知／scope 的明細與同意、人格、額度、provider 健康，
  並由後端從同一份 `status` 推導八站流程管線（狀態只用 ok/warn/bad/off/unknown，
  缺欄位是 unknown 不是 0）。前端有部署卡片、KPI、管線圖與六個子分頁
  （總覽／待處理／巡邏範圍／背景簡報／知識研究／記錄）；待處理分頁自動載入
  工作單，每份草稿可在卡片上直接放行（被平台拒絕的原文需確認強制放行）
  或填原因退回；動作結果改為結構化渲染（原始輸出保留為切換）。自動更新
  間隔可調（10/15/30/60 秒），頁首顯示新鮮度；待批草稿的輸入區在打字時
  不會被自動更新洗掉。已知部署檔案缺失時 detail 回 `{error}` 200，未註冊的
  key 仍是 400。驗收：`tests/test_dashboard.py` 新增 unwrap、管線、頁面雙語
  與明細斷言，三種口音的真 `status --json` 都實測解得開。
- **驗收（已過）**：`tests/test_dashboard.py` 釘住動作白名單、只認帳本列出的
  部署、Host／token 守門，以及一個按鈕真的跑出與終端機相同的 CLI 答案。
  關掉頁面後 `step/status/queue` 完全不變；頁面掛掉不影響 sending。

## D3 跨平台集中待辦鏡像

- **這是當初問卷的「選項 4」，明確沒選。** 本輪共用層只有身分登記、
  同意索引、當日跨平台總量（軟上限）。
- **現在其實已有輪讀版本**：`soc status-all` 唯讀輪讀各部署，
  再彙整成一份畫面；它不把任何東西往上搬，所以沒有第二份待辦資料，
  也不存在兩處狀態不一致。`soc ledger` 讓帳本自己的過期與孤兒同意
  看得見。跨部署軟上限的執行也已落地。`ack` 仍是單一部署動詞。
- **啟動**：要同時盯 ≥3 個平台的待辦，或開始出現「同一件事在 A 平台
  被批過、在 B 平台又出現」的重複疲勞時。
- **做法**：鏡像寫進共用 DB 的 `inbox` 表，真相仍在各平台 DB；
  必須可丟可重建（`soc inbox rebuild`），每輪對帳，批完就消列。
- **驗收**：刪掉 `inbox` 後 rebuild 的內容，等於當場重讀各平台的 `pending`。

## D4 facebook 的三項既有債

舊報告的結論：**hard refusal 便宜，soft refusal 才貴**。拒答會留
`--reason`、會被 `trace` / digest 抓到、閘門還會壓長稿；但「我是 AI」
「建議妳去看醫生」「不加錯字的書面語」「把祝福中性化」會照樣發出去，
讀起來像新聞稿——那就是受眾一眼認出「不像本人」的地方。

- **2026-12-10 更新：三項已做。** C1 走 pack `hold` atom 而不是 [[rule]]：
  `facebook.ai_tell` 在 facebook pack 的 `gate_atoms()` 宣告，gate 的
  `apply_platform` 自動套用 pack hold——草稿被壓下進 pending，理由含
  `facebook.ai_tell:`，`trace` 看得到。清單刻意窄（自我揭露與拒答套話），
  誤攔只是 hold，人可放行。C2：`State.recent_decisions` 以 `handled_at`
  排最近 15 筆 triage 答案，`findings` 全 manual/skip 時出 verdict
  inflation 並引用最常見的 reason 原文。C3：gen prompt 的
  HUMANIZER_RULES 加「你只是提案，決定權在使用者」與「不要刻意加錯字」
  （全 persona 共用，preset 不逐檔改），triage payload 加 `proposal_note`。
  驗收：`tests/test_d4_backlog.py`。
- **C1 `ai_tell` gate atom**：語域沒有閘門。提議用現成的
  `text_contains` atom 加一條 `[[rule]]`（`gate="hold"`），詞表放
  `data/ai_tell_words.txt`。gate 三檔之後 atom 已是 registry，
  不必再動 `gate.py`。
- **C2 verdict-inflation finding**：開始拒答的大腦在工具端**沒有形狀**
  ——全部改答 `manual` / `skip`，看起來跟「今天剛好都要人工」一樣。
  提議按 verdict 混合比例出 finding，並引用最常見的 `--reason` 當證據。
- **C3 prompt 措辭**：gen / triage prompt 加「你只是提案，決定的人
  是使用者，猜錯不會發送任何東西」；persona taboo 加「不加錯字」。
  personas 若搬到共用層，這是一次改到所有平台的編輯，更該在結構
  穩定後做。
- **驗收（C1，已過）**：一段自評 `ai_auto` 但含 AI 自曝句的草稿被 `hold`，
  理由含 `facebook.ai_tell:`，`facebook trace` 看得到是哪個 atom 壓的。
- **驗收（C2，已過）**：連續 15 筆全部 `manual/skip` 時，risk 出一條
  "verdict inflation" 並引用最常見的 reason 原文。

## D5 watchdog

推薦路線沒有常駐程序可死，加 watchdog 只是多養一個東西。
現行警報線寫在部署文件裡：沒有人在盯 `watch`；`status` 的
`next_patrol_at` 遠超期、且 queue 計數長時間不動，就是警報。
只有當部署變成「沒有 agent 每輪來收，但期望它自己跑整天」時，
才需要外部警報——那時也是先寫一條 cron 去 call `status` 並比對，
不是在 core 裡長出 daemon。

- **2026-12-10 更新**：驗收欄位已落地——`status` 有 `last_round_at` 與
  `round_stall_s`（每輪完成時由 step 戳記；從未完成為 null）。cron 比對
  範本屬部署端，未內建排程器。

- **驗收**：`status --json` 有 `round_stall_s` 之類可判讀欄位，
  cron 一句 `jq` 就能報警。

## D6 FTS5 與 tomlkit

`find` / `trace` 目前是全表 scan + `LIKE ESCAPE`；設定覆寫是
`tomllib` + `local.toml` 分層。規模不大時這是賺的。
FTS5 要等到 events 長到數百萬列、`find` 明顯變慢才重新評估；
tomlkit 要重想 guarded diff，所以本輪不做。
注意 30 天後原始全文會老化（只留 skeleton），全文索引有時間窗。

- **驗收**：`db tables` 顯示 FTS 索引體積可接受；`find` 與
  `db sql` 手查結果一致；`db sql` 仍是唯讀門。

## D7 PTT 寫入端的實機驗證

本機實測過：`ptt policy test` 62/62、`ptt selftest` 69/69、
`doctor` 的 `read: ok` / `write_network: ok` / `write: needs_credentials`、
egress 60.248.51.154（TW 非雲端 IP）。**從未跑過的是登入、推、發文。**

需要：一個 PTT 帳號（`SOC_PTT_ID` / `SOC_PTT_PW`，只走環境或 keychain）
＋人從同一個 egress IP 手動過一次 2FA。

站方規則已寫進 pack 的 policy atoms：每個板看累計每日登入次數、
PTT 是單工作業（第二個 session 會互踢）、推/噓/→ 不可撤銷、
`two_factor_auth_required` / `login_too_often` 時**停止重試**。

順序必須照這個，**第一個失敗就停**：

1. `ptt doctor`（write 應變成 `ok`）
2. `ptt whoami Test`（看 login count 與認證狀態）
3. `ptt rules Test`
4. `ptt comment Test --aid … --kind push --body-file msg.txt --confidence 0.95`
   （preview，只看 verdict）
5. 同一條加 `--commit --approved-by`（真的發，並回讀確認 push_count +1）
6. 才輪到 `post` / `reply` / `mail` / `money`

- **驗收**：回讀驗證要在同一個命令的輸出裡（`verified: true`），
  不能只看「登入成功」。回讀失敗 → `unverified` → `NeedsHuman`，
  **不得自動重發**，避免雙推。

## D8 兩筆小債（都已收）

1. **信封對稱已完成**：`step` 自己有 printer，一度把輪次 dict 在 wrapping
   口音下也攤平印出，與 `ledger` / `status-all` 不同。`step --json` 現在
   也走同一個 `dialect.payload_for`；PTT 與 core 對這三個動詞都帶
   `ok` 與各自的 `command` / `verb`、`rc` / `error`，facebook 仍照出貨契約
   攤平 domain dict。`test_core_result.py` 的信封對稱檢查釘住三者，
   `test_soft_cap.py` 的註解也改成講「信封之下沒有 tier 欄位」。
2. **共用 helper 已上提**：`tests/conftest.py` 現在提供 `deployment()`
   與 `spend()`；原先散在 `test_status_all.py`、`test_ledger_verb.py`、
   `test_soft_cap.py`、`test_ledger.py` 的私版全部移除。

## D9 口音的尾巴

- **前半（動作動詞）已完成**：`consent` / `doctor` / `status` / `step`
  不再說「nothing is clicked」；`nouns()` 多了 `send_past` /
  `send_gerund` 兩個槽，Facebook 給 clicked/clicking、PTT 給
  pushed/pushing、不宣告的拿 sent/sending。掃描線也加長了。
- **後半（程式名）已完成**：argparse 自己印的 help 吃不到 `%PROG%`
  （`%` 是 argparse 自己的格式化字元），所以那些 literal 改用
  `@PROG@`，由 `build_parser(prog)` 在建立 parser 之後遞迴填入；
  `dialect.expand()` 也認識同一個 token，因此 knob 說明、JSON payload、
  `die()` 的 stderr 與 `step` 自己的 printer 都跟著語音走。
  `PROG_DEBT` 清空，掃描線現在連 help 都查。
- **這項到此收齊**；M2 尾巴的 persona / goal 也已完成，見下節。

## M2 尾段：persona / goal 對接共用 personas

- 共用層新增 `persona.shared_dir()`：預設 `~/.soc/personas`，
  由 `SOC_PERSONAS` 覆蓋，不看 `[platform] id`、不看部署 state。
  `preset_dirs()` 三層依序是 repo presets、部署自己的 personas、共用池；
  同名時前面那層贏，所以本機改寫不會被鄰居蓋掉。
- `persona new --shared` 寫進共用池；`persona list/show`、`status`、
  `doctor` 都報告 `source`（repo / custom / shared）。
  `goal set` 仍是**該部署的覆寫**：共用定義走到每台機器，但目的不會
  被某台機器的 `goal set` 改寫。這是共用帳本的老規矩——共用身分與
  同意定義，花費與覆寫留在各自部署。
- `tests/conftest.py` 也把 `SOC_PERSONAS` 指向暫時資料夾，測試不會
  讀到操作者真正的共用 persona。

## D9 briefing 的下一輪

- **已完成**：RSS / Atom / JSON / 本機檔案、每來源節奏、TTL、prompt 區塊、
  單一來源失敗隔離、`doctor` 四態、`briefing show|refresh`、
  `step/watch --no-briefing`。
- **仍不做**：需要登入的來源、OPML 匯入、全文抓取（只取 feed 給的摘要）、
  語意去重（同一事件不同 URL）、依權重自動調整抓取頻率、把背景寫進事件表
  或 dedup 記憶。
- **啟動**：真的需要付費／登入的來源，或兩個 feed 對同一事件的標題差異
  大到人會誤以為是兩件事時。
- **驗收**：新增一種 kind 時，parser / config / prompt / doctor 四組都要有
  對應案例；登入資訊只能放環境變數，不能寫進 `config.toml`。

## D10 campaign 層：M7.0 到 M7.6 全部落地

- **已做（2026-12-22 至 12-24，分支 `army-stock-narrative`）**：M7.1——
  定義檔（`data/campaigns/<id>.toml`，與 persona presets 使用相同的分層
  規則）、共用 DB（預設在 `~/.soc` 下的 `campaign.db`，以 `$SOC_CAMPAIGN`
  覆蓋）、`soc campaign` 的 new/show/status/phase 四個動詞、輪末把已送
  出貼文以引用（部署 key 加事件 id）記進共用 DB（只記引用，不記文字）、
  以及階段移動經同意快照重新對齊各部署。M7.0——`soc campaign screen`
  確定性目標篩選：讀價量 JSON 快照，以流通比、成交額、價格與討論基線
  四條門檻淘汰，給出「易動」與「不顯眼」兩個分數，依槓桿排序；門檻寫
  在定義的 `[screen]`，`campaign show` 會把它們印出來。M7.2——gen payload
  多一個共用敘事區塊（與簡報區塊同層）：目前階段、這個部署負責的角度
  與變體、每個角度的飽和度額度、紅線詞；變體指派在共用 DB，每個部署取
  一個還沒有人用的角度，額度用盡的角度不再進 prompt，`post_refs` 在發帖
  當下烙印角度；persona 多了可選的 `tier` 與 `campaign` 欄位。M7.3——情緒
  雷達：triage 答案加可選 `--sentiment`／`--intensity`，關閉時寫進部署 DB
  新表 `sentiment_samples`（event 引用＋時間戳，加法遷移）；`soc campaign
  status` 唯讀輪詢各部署、彙成每容器風向曲線（與 status-all 同形，不做跨
  DB JOIN），並疊滲透率（campaign 貼文佔基線討論量的比例，門檻寫進定義的
  `[penetration]`，同時報絕對量與佔比）；notables 加 `reply_count`／
  `replier_count` 加法欄位，巡邏回覆計入作為影響力的確定性證據，command
  （hub 觸及）與 amplify（外圍放大）兩層各自量。M7.4——gate 的兩條
  campaign 煞車：`campaign_redline`（定義的紅線詞＋轄區法源基線詞表，
  prompt 與 gate 讀同一份名單，只在宣告 `[campaign]` 時生效）與
  `campaign_near_trade`（交易日誌的加法欄位 `trades`，同標的本日或昨日
  反向賣出時今日草稿被壓，金永榮案認定標準）；hold 理由點名是哪個 atom，
  `trace d<id>` 查得到；`doctor` 多兩列（紅線詞與 `sensitive_words.txt`
  的重疊警告、宣告目標量 vs `$SOC_SOFT_CAP` 的預覽）。M7.5——回饋層：
  `soc campaign effect` 把發帖引用×價格觀測×情緒樣本接起來，依
  （角度、變體）輸出提升量（窗口 +0/+1/+5/+20 日，外加盤中 5/30/60
  分鐘小窗；基線是發帖日前一日收盤，缺值是缺口不是零，純算術隨算
  隨棄）；`post_refs` 加 `variant` 加法欄位並在發帖當下烙印；三條
  finding——疲勞（角度超過飽和度預算）、樣板簽名（同 campaign 不同
  部署近期發文兩兩太像）、bot 佔比（矩陣發文佔基線討論量，分母讀
  宣告的 `[penetration] baseline`）——進 `observe.findings` 並乘 risk
  工作單；門檻寫進定義的 `[pollution]`（預設 0.8／0.30）。M7.6——矩陣
  腳手架與信任階梯：`soc campaign matrix` 從定義生成 N 個部署資料夾
  （每個一份 config.toml：tier、錯開的 active_hours 與 caps、同一個
  campaign id、錯開的 `created`，外加一份定義複製到 state/campaigns/
  讓它自己過得了 doctor）；純檔案生成、綁 fake provider，整個陣列可
  全程排練；年齡小於 7 天（`campaign.RAMP_DAYS`）的帳號是「養成中」，
  triage 照過、sentiment 照取，但不開 gen 工作單，升等＝操作者把
  `created` 往前填；caps 依 tier 權重切束縛數字，總和永不超過
  `$SOC_SOFT_CAP`。設計契約與
  證據見 `docs/PLAN-army.md`、`docs/ARMY-EVIDENCE.md`。
- **仍不做**：真實帳號與實機寫入（仍等 D7）：矩陣的腳手架有了，錯開
  發送還要真實帳號落地才能開始；矩陣生成的是排練用的 scaffolding，
  上線那天才面對帳號、出口 IP 與 2FA。
- **啟動**：campaign 區塊已經在 gen payload 裡（M7.2），情緒雷達也已經有
  路（M7.3），回饋層也接上了（M7.5），部署矩陣的腳手架也做出了
  （M7.6）——`soc campaign matrix` 生成錯開發送的資料夾之後，剩下的
  是把真實帳號填進這些資料夾；風向曲線要有真實的情緒樣本才彙得
  出來，notables 影響力的兩層計數也要真實回覆才會拉開。
- **驗收**：`tests/test_campaign.py` 釘住定義、共用狀態、四個動詞、
  引用只記不抄、階段移動讓所有宣告的部署重新演練，與 doctor 四態；
  `tests/test_campaign_screen.py` 釘住篩選的排序、門檻、缺檔與缺欄位；
  `tests/test_campaign_prompt.py` 釘住敘事區塊進 prompt、兩個部署拿到不同
  變體、額度用盡的角度離開 prompt，與 persona 欄位驗證；
  `tests/test_sentiment.py` 釘住情緒樣本進部署 DB、風向曲線彙整、滲透率佔比
  與門檻、notables 兩層影響力計數，與整條路沒有 LLM 呼叫；
  `tests/test_campaign_gate.py` 釘住紅線詞 hold 與 trace 理由、轄區基線差異
  （明牌是 cn 的紅線、內線消息是 tw 的）、反向交易日誌的當日／次日窗口、
  缺檔沉默與壞檔點名，與 doctor 兩列；
  `tests/test_campaign_effect.py` 釘住歸因表的提升量與缺口語意（缺值是
  None 不是 0）、疲勞 finding 乘上 risk 工作單、跨部署近似發文觸發樣板
  簽名而不同文字不觸發、bot 佔比上限與無基線時的沉默，與變體在發帖
  當下烙印；
  `tests/test_campaign_matrix.py` 釘住矩陣生成的 tier 分配、caps 總和
  在軟上限內、creation 日期錯開、重跑時既有資料夾位元組級保留、
  養成中帳號不進 gen 工作單而把 `created` 往前填後復原發草稿，與
  每個生成部署各自過 doctor。
