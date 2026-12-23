# 接手指南

這份是給第一天接手的人看的。它不重複契約：行為在 `docs/PROTOCOL.md`，
設計在 `docs/PLAN-v3.md`，明確不做的在 `docs/DEFERRED-NEXT-ROUND.md`。
這裡只回答四件事：現在在哪、怎麼確認、哪些東西不能碰、下一刀切哪裡。

## 0. 三十秒版

這是一套幫一個人經營自己在社群平台上的發言的工具。核心是**確定性的、
模型不在裡面**：它巡邏、判斷、排程、記錄；需要腦力的地方開工作單交給外面的
agent，答案回來再走管線。送出前要過四道：gate → pacer → consent →
status / trace。

一個 repo、三個指令名：`facebook`（Facebook 口音）、`ptt`（PTT envelope）、
`soc`（中立形狀）。平台自己的事實由 `soc/platforms/<平台>/` 的 pack
交回來；核心不准寫死任何一家。

## 1. 現在在哪裡

| 里程碑 | 現況 |
|---|---|
| M0 / M0.2 | 完成 |
| M1 | 抓取、工作單、推播寫入與回讀離線完成；實機寫入待 D7 |
| M2 | 完成：檢查行、prompt 名詞、工具動詞、程式名與動作動詞、共用 personas |
| M3 | 完成，含 `doctor` 的機器級檢查與共享軟上限執行 |
| M4 | 2026-12-09 依指示移除：原為 mastodon 骨架 pack |
| M5 | 文件已重寫 |
| M6 | 完成：Facebook scraper 合併、A/C 模式、Threads pack、三平台 read/write/process 分層 |
| M6.1 | 完成：排程背景簡報（`briefing`）：RSS / JSON / 本機筆記、每來源節奏、prompt 區塊、`briefing show|refresh`、`doctor` 四態 |
| M6.2 | 完成：視覺儀表板（`soc serve`）：共用帳本裡的每個部署一個分頁，控制項走同一個 CLI 動詞 |
| M6.3 | 完成：D4 三項債（`facebook.ai_tell` hold atom、verdict 膨脹檢查、prompt 提案措辭）、webhook 通知送達、`ledger --prune`、`status` 的 `round_stall_s`；DuckDuckGo 端點實機驗證（瀏覽器 UA） |
| M6.4 | 完成：結構收尾——schema 加法補欄位、版本單一來源（`soc.__version__`）、儀表板頁面拆至 `soc/core/dashboard_page.html`、GitHub Actions CI |
| M7.1 | 完成（分支 `army-stock-narrative`）：campaign 層——定義檔、共用 DB（預設在 `~/.soc` 下的 `campaign.db`，以 `$SOC_CAMPAIGN` 覆蓋）、`soc campaign` 的 new/show/status/phase 四個動詞、輪末記錄發文引用、階段移動經同意快照重新對齊各部署；設計契約見 `docs/PLAN-army.md` |
| M7.0 | 完成（分支 `army-stock-narrative`）：`soc campaign screen` 確定性目標篩選——讀價量 JSON 快照，以流通比、成交額、價格與討論基線四條門檻淘汰，給出「易動」與「不顯眼」兩個分數，依槓桿排序；門檻寫在定義的 `[screen]`，`campaign show` 會把它們印出來 |
| M7.2 | 完成（分支 `army-stock-narrative`）：敘事注入＋persona 分層——gen prompt 帶共用敘事區塊（與 briefing 同層：目前階段、這個部署負責的角度與變體、每個角度的飽和度額度、紅線詞）；變體指派在共用 DB 的 `variant_assignments`（每個部署取一個還沒有人用的角度），`post_refs` 加 `angle` 欄位並在發帖當下烙印（加法遷移）；persona 多了可選的 `tier` 與 `campaign` 欄位；設計契約見 `docs/PLAN-army.md` |
| M7.3 | 完成（分支 `army-stock-narrative`）：情緒雷達——triage 答案加可選 `--sentiment`／`--intensity`，關閉時寫進部署 DB 新表 `sentiment_samples`（event 引用＋時間戳，加法遷移）；`soc campaign status` 唯讀輪詢各部署彙成每容器風向曲線（與 status-all 同形，不做跨 DB JOIN），並疊滲透率（campaign 貼文佔基線討論量的比例，門檻寫進定義的 `[penetration]`，同時報絕對量與佔比）；notables 加 `reply_count`／`replier_count` 加法欄位，巡邏回覆計入作為影響力的確定性證據，command（hub 觸及）與 amplify（外圍放大）兩層各自量；設計契約見 `docs/PLAN-army.md` |
| M7.4 | 完成（分支 `army-stock-narrative`）：gate 的兩條 campaign 煞車——核心 atom `campaign_redline`（定義的紅線詞＋轄區法源基線詞表，同一個字在不同轄區可能是紅線也可能不是；只在宣告 `[campaign]` 時生效，prompt 與 gate 讀同一份名單）與 `campaign_near_trade`（交易日誌加法欄位 `trades`，同標的本日或昨日反向賣出時今日草稿被壓，金永榮案認定標準）；hold 理由含 `campaign.redline:`／`campaign.near_trade:`，`trace d<id>` 看得到是哪個 atom 壓的；`doctor` 多兩列（紅線詞與 `sensitive_words.txt` 的重疊警告、宣告目標量 vs `$SOC_SOFT_CAP` 的預覽）；日誌缺檔沉默、讀不了則點名「check could not run」；設計契約見 `docs/PLAN-army.md` |
| M7.5 | 完成（分支 `army-stock-narrative`）：回饋層——`soc campaign effect` 把發帖引用×價格觀測×情緒樣本接起來，依（角度、變體）輸出提升量（+0/+1/+5/+20 日與 5/30/60 分鐘盤中窗；基線是發帖日前一日收盤，缺值是缺口不是零）；`post_refs` 加 `variant` 加法欄位並在發帖當下烙印；三條 finding——疲勞（角度超過飽和度預算）、樣板簽名（同 campaign 不同部署近期發文兩兩相似）、bot 佔比（矩陣發文佔基線討論量，分母讀宣告的 `[penetration] baseline`）——進 `observe.findings` 並乘 risk 工作單；門檻寫進定義的 `[pollution]`（預設 0.8／0.30）；設計契約見 `docs/PLAN-army.md` |
| M7.6 | 完成（分支 `army-stock-narrative`）：矩陣腳手架與信任階梯——`soc campaign matrix --personas N --platform p --days D` 從 campaign 定義生成 N 個部署資料夾：每個一份 config.toml（persona tier、錯開的 active_hours 與 caps、同一個 campaign id、錯開的 `created`），外加一份定義複製到 state/campaigns/ 讓它自己過得了 `doctor`；純檔案生成、綁 fake provider，整個陣列可全程排練；信任階梯（ARMY-EVIDENCE F5/F7）：年齡小於 7 天（`campaign.RAMP_DAYS`）的帳號是「養成中」——triage 照過、sentiment 照取，但不開 gen 工作單，升等＝操作者把 `created` 往前填（第一律唯一允許的拉杆）；caps 依 tier 權重（command 1／amplify 2／cannon 3）切束縛數字，總和永不超過 `$SOC_SOFT_CAP`；設計契約見 `docs/PLAN-army.md` |

今日實測（可直接重跑）：**613 passed / 0 failed**（616 項收集），另有 3 項 skipped
（它們需要只在合併工作區才有的備份／樣本檔）；
`doctor` 在本樹的範例設定上是 Facebook 30 項、PTT 30 項、Threads 29 項
（含 `briefing` 一列與 campaign 三列：`campaign`、`campaign redlines`、
`campaign volume`；數字隨 scope、persona、provider 增減）。
剛 checkout 的樹上有 5 項紅（persona、browser ×2、scope、consent），
那是「尚未部署」，不是壞了。Threads 的 selector 尚未在真帳號上量過，
`doctor` 會誠實地寫 "not yet measured"。

這個 repo 是 `social-core`，遠端是
`https://github.com/101129kl-commits/social-core`（private）。

## 2. 開工先跑這三條

在 repo 根目錄：

```bash
PYTHONUTF8=1 python -m pytest -q -p no:cacheprovider tests/
python -m compileall -q soc tests tools
python -m soc.core doctor --json
```

在 Windows 上，處理中文一律帶 `PYTHONUTF8=1`；讀檔用 `encoding="utf-8"`。
`pytest -q` 不印總數；要精確計數用：

```bash
PYTHONUTF8=1 python -m pytest -q -rA -p no:cacheprovider tests/ > log 2>&1
```

然後數 `^PASSED` / `^FAILED` / `^ERROR` / `^SKIPPED` 行。
`ERROR: file or directory not found: X` 是檔名打錯，不是測試失敗。

## 3. 六條不能碰的法律

1. **節奏數字不准動**：`MEDIAN` / `FLOOR` / sigma / caps / windows /
   rng / `BASELINE_ROUNDS` / `ROUND_COST_MULTIPLE` 一動，實機行為就跟著變。
2. **`gap_audit_cv > 0.5` 不放寬**：它是 inherit 的擲硬幣；
   紅燈先問儀器，不要改門檻。見 `docs/KNOWN-FLAKINESS.md`。
3. **新增程式／設定行不超過 88 字元**（Markdown 不受此限）。
4. **schema 只准加法**：新表，或新欄位由 `State._add_missing_columns` 從
   SCHEMA 推導、在開啟 DB 時補齊（型別-only，不帶 NOT NULL/UNIQUE）；
   不改名、不刪欄、不做破壞性 migration。「已批准」放在 action 的 JSON
   payload，不是新欄位。
5. **一個事實一個來源**：有權威生產者的數字不准複製；共用帳本不複製
   花費、doctor 的軟上限不自定門檻、旋鈕說明只從旋鈕表取。
6. **shipped 文件必須是同一個故事**：改了對外行為就同步
   `docs/PROTOCOL.md`、`docs/PLAN-v3.md`、`docs/deploy.md`、
   `docs/DEFERRED-NEXT-ROUND.md`、`README.md`。文件講錯就修文件，
   不是放寬測試。

流程律：**針對性測試 → 全量 → 文件 → commit**，commit 後工作樹要乾淨。
commit 訊息先寫在 `state/commitmsg.txt`，再：
`git -c user.name=dev -c user.email=dev@local commit -q -F state/commitmsg.txt`
（這個 repo 的歷史作者是 `dev <dev@local>`；用 `-c` 只在這次提交生效，
不會改你的 git 設定）。

## 4. 地圖與測試怎麼建部署

```text
soc/core/             核心（round、gate、pacer、consent、ledger、knobs、
                      dialect、doctor、observe、briefing、result、writers 等）
soc/core/shared/      pacing、queue、humanizer、audit
soc/platforms/        facebook / ptt / threads / fake 等 pack
config/               config.toml、ptt.example.toml
docs/                 契約、接手、部署、實機清單、API 盤點、歷史
skill/SKILL.md        給外部 agent 的每日守則
tests/                離線驗收；conftest.py 有 Facebook driver 與 cfg_text()
tools/                m0_port.py、pacing_bounds_sim.py
```

一個部署 = 一個 config 資料夾（`ledger.deployment_key()` 按資料夾分身份），
所以每個部署要自己的資料夾。測試裡用 `conftest.cfg_text(...)` 產生設定，
`_deploy(tmp_path, name, '[platform]\nid = "ptt"\n')` 是現成寫法。

## 5. pack 契約現況

`soc/core/packs.py` 的 `OPTIONAL_CALLABLES` 有十三項：
`permalink_ids`、`container_samples`、`text_limits`、`gate_atoms`、
`knobs`、`pace_class`、`bind_names`、`doctor_checks`、`nouns`、
`tool_verbs`、`account_modes`、`collect_phase`、`discover_containers`；另有
字串欄 `OPTIONAL_STRS = ("voice",)`。
`nouns()` 的槽現在是 `place`、`comment`、`post`、`send_past`、
`send_gerund`（D9 前半）。

每一個 hook 的規矩都一樣：**沉默不等於別人的事實**。不宣告的 pack
拿到中性降階（通用詞、通用限制、不增加檢查），不會被獎賞成預設平台的
詞、限制或檢查行。宣告得難用只紅一條（`doctor` 的
`pack doctor checks`、gate 的 hold / block、名詞降階），不會炸掉整輪。
讀不到的東西不准答 0 或答 OK。

Facebook 刻意不宣告 `pace_class` / `knobs`：`pacer.py` 實測記錄過，
硬塞宣告會改掉 facebook 的實機節奏，那是第 3 節第 1 條不准的事。

## 6. 三張債簿

| 債簿 | 位置 | 現況 |
|---|---|---|
| 核心不准 import 平台模組 | `tests/test_platform_packs.py` 的 `CORE_IMPORT_ALLOW` | 0 條；雙向檢查 |
| 核心不准寫死一家的詞 | 同檔 `CORE_STRING_ALLOW` | 3 條（humanizer 的 FB 連結特徵、兩條 help） |
| 核心不准寫死指令名 | 同檔 `PROG_CLEAN` / `PROG_DEBT` | 全部乾淨；`PROG_DEBT = {}`，掃描線含 argparse help |

加債要寫理由；還債要刪行並跑全量。三張都是**雙向**的：已還的債留著，
等於給下一次犯規發通行證——本 repo 實測過它會咬人。

## 7. 環境變數

| 變數 | 用途 |
|---|---|
| `SOC_HOME` | 一台機器放各部署的地方 |
| `SOC_DIALECT` | `facebook` / `ptt` / `core`；寫錯會降階並說明 |
| `SOC_SOFT_CAP` | 機器級共用當日總量；只寫在環境，不進 `[limits]` |
| `SOC_RESEARCH` | 共用研究排單的路徑（預設在 `~/.soc` 下的 `research.db`）；測試用它隔開真的排單 |
| `SOC_PLATFORM` | 選 pack |
| `SOC_LEDGER` | 共用帳本路徑；測試用它隔開真帳本 |
| `SOC_PERSONAS` | 共用 persona 池的資料夾（預設 `~/.soc` 下的 `personas/`）；測試用它隔開真正的共用 persona |
| `SOC_PTT_ID` / `SOC_PTT_PW` | 憑證的**名字**，不是值 |
| `PTT_ARTICLE_URL` | PTT 文章網址 |
| `SOC_PACING_DEBUG` | 只有測試讀，印節奏數字 |

`0` 是「未批准的送出一個都不准」，`-1` 或非整數是 `unknown`，
不是關掉。憑證一律只以環境變數名進設定，repo 裡不存值。

## 8. 下一刀切哪裡

1. **D7 的 PTT 實機寫入**：需要帳號與人從同一出口 IP 手動過 2FA；
   這是目前唯一被外部條件卡住的里程碑，不是程式缺口。
2. **Facebook read profile 的人工登入（Task A1）與第一次真 Chromium 一輪**：
   write profile 已就緒，read profile 還沒建立（`login --check --read` rc=2）；
   登入被新裝置風控擋過，恢復程序見 `docs/deploy.md`，恢復前不要連續重試。
   同批：Threads selector 實機量測、`scope discover` 的清單網址實測。
3. **PTT／Threads 的 `scope discover`**：目前只有 facebook 會自動盤點自己的
   群組；要嘛補上（PTT 我的最愛分類、Threads 參加中的群組），要嘛定案不做並
   在 deploy.md 維持「請使用者貼目錄」。二選一，不要懸著。
4. **D9 的 briefing 下一輪**：登入型來源、OPML、全文抓取、語意去重都還
   沒做；現在的邊界是「一次 GET、feed 給的摘要、操作者宣告的來源」。
   啟動條件與驗收寫在 `docs/DEFERRED-NEXT-ROUND.md`。
5. 其餘 D1–D3、D6 仍照 `docs/DEFERRED-NEXT-ROUND.md` 的啟動條件，
   沒有新的「現在就該做」項目。

## 9. 實機還卡什麼（D7）

PTT 的**寫入**沒有實機驗證：要帳號，以及人從同一個出口 IP 手動
完成 2FA。`post_kind_list` 是登入後才看得到的板內事實，所以
`post` 等五個 kind 誠實標成未接線：它們回 `precondition:` 並明說
「NOT been sent」。驗證順序見 `docs/DEFERRED-NEXT-ROUND.md` 的 D7。

## 10. 工作環境的陷阱

- 轉義會被吞：`\n` / `\b` / `\uXXXX` 透過某些管道可能落地成真實
  換行、backspace 或 mojibake。用真字元；需要反斜線就用 `chr(92)`。
- 一個編輯寫一次檔；同一批若後面 assert 失敗，前面的修改可能一起不見。
- `sed -i` 會弄壞含 CJK 的檔案；改檔用 Python 或編輯器。
- Python 3.14：`ast.Constant.s` 已移除，只剩 `.value`。
- Windows + SQLite：測試用 pytest 的 `tmp_path`，不要用
  `tempfile.TemporaryDirectory()`（連線還開著會 `PermissionError`）。
- 探針腳本建 `App` 前先設 `SOC_LEDGER`（以及 `SOC_RESEARCH`）指向暫存檔：
  App 一建立就自動登記進共用帳本，沒隔離的探針會把臨時部署（tester、
  brokn、fake 之類）寫進真帳本，儀表板就會長出一堆假卡片。事後可用
  `ledger --prune`（資料夾已不在的列）與 `ledger --forget <key>`
  （資料夾還在但要註銷的列）清理；2026-12-10 曾清掉 48 列這樣的殘留。
- 顯示截斷不等於內容截斷：不要只看 `head` / `[:N]` 就下結論。
- 別信記住的 API 名字：`packs.active_id()` 不是 `platform_id()`；
  `describe()` 的計數欄是 `stale_count`（整數），不是 list；
  `cross_status()` 沒有 `stale` key。先用探針量。

歷史上四次「綠了其實是錯的」都寫在舊版接手文件裡；共同結論是：
**綠要問它是靠什麼綠的。紅的測試比我對「改好了」的感覺可靠。**
