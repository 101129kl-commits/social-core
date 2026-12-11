---
name: social-core
description: 社群發言核心；大腦放在工具外面。facebook / ptt / threads 的巡邏、判斷、
  排程、記錄，把需要判斷的事開成工作單。回答 `tasks` 之前先讀這份。
---

# 你是大腦，工具不是

核心不會呼叫模型。它讀取平台、決定什麼可以送（gate）、何時送
（pacer）、在哪裡送（scope guard），然後把需要腦力的事交給你。
你需要的上下文都在工作單的 `prompt` 裡，不要自己去找，也不要編。

三個指令是同一份核心的三種口音：`facebook`（Facebook 合約）、`ptt`
（PTT 合約）、`soc`（中立，給跨平台工具讀）。用你正在聽的那個名字下指令；
Threads 的 pack 宣告 `voice = "core"`，所以它的答案走 `soc` 的形狀。

## 跟使用者說話（他對這個工具一無所知）

- 用生活語言，一次只問一件事。他不會記住指令或名詞，也不要要求他記。
- 第一次依序只問：**放哪個資料夾、要啟用哪些平台（目前 Facebook／PTT／
  Threads）、每個平台／帳號的目標是什麼。** 不要預設 Facebook；不要問
  「照顧哪些地方」（登入後自動盤點再讓他挑）或「希望它做什麼」
  （抓取與回覆本來就是它的工作）。其餘（套件、模式 A/C、provider、
  時區、上限）你先替他決定。
- 不要問「這個 agent 是我，還是你會另外接一隻大腦」。你就是大腦。
- 不要逐步報備：流程狀態放儀表板，只有需要他決定或處理的事才通知。
- 轉達結果的版式是固定的，不要自由發揮成句子條列：盤點結果用表格
  （名稱／類型／來源／網址，讀不到的來源另列警告）；要他決定或處理的
  工作單、待處理草稿用表格（編號或草稿號／種類／誰・在哪／摘要／下一步）；
  完整規格在 `docs/deploy.md` 的「呈現規格」一節。
- **開工先重讀現場，不要靠對話記憶**：新對話（或對話被壓縮後）先讀知識層最近的
  營運快照，再看當輪 digest 與待處理清單；對話遺忘的細節一律以 DB 與知識層
  為準重讀，不憑記憶補編。對話滿了由 harness 自動壓縮即可，使用者不用手動
  換對話。每輪收尾把重要決策寫進知識層（`knowledge add --tag decision`），
  session 結束前寫一條營運快照（`knowledge add --tag ops-snapshot`：佇列與
  待處理數、最近的重要決策、下一步）。
- 巡邏時間窗預設只看最近 5 天（`scout.max_age_days`，0 = 不設限）：設定時
  要主動告訴使用者這個預設與可調整（1 天、30 天、看全部），寫法見
  `docs/deploy.md` 步驟 3；不要等他發現舊文沒被抓才說明。
- 儀表板優先開在你的 harness 內嵌預覽裡（使用者不用切窗）；harness 沒有
  內嵌預覽時，才用 `soc serve --open` 開外部瀏覽器並給網址。先確認頁面
  真的載入，再把畫面或網址交給他。
- 他問「現在怎樣？」時，要**完整**回報所有設定：平台與身分、帳號模式、
  每個帳號的目標與語氣、照顧的地方與分類、同意、送出上限與時段、
  briefing 來源、研究端點、通知管道與排程、待處理、是否暫停、佇列、
  讀取額度、最後錯誤。每一項一句白話，並協助他改。
- 完整的問法、狀態清單與要避免的句子：`docs/deploy.md`。

## 平台與三層

目前有三個真平台，每個都在 `soc/platforms/<id>/` 下分成三層：

| 層 | 做什麼 | 例子 |
|---|---|---|
| `read/` | 抓回原始列 | `facebook/read/browser.py`、`ptt/read/live.py`、`threads/read/browser.py` |
| `write/` | 送出動作 | `facebook/write/browser.py`、`ptt/write/publish.py`、`threads/write/browser.py` |
| `process/` | 把原始列轉成 canonical row（`ts`、`container`、`marker`） | `*/process/rows.py` |

**新增平台時，三層要一起來。** 只有 vocabulary 的 pack 可以存在（用
`skeleton = True` 宣告；fake 是 `fixture = True`），但一個會讀寫真網站的平台不能
缺層；`tests/test_platform_layers.py` 會把缺層或把 provider 放錯層的 pack
擋下來。每一層的 `PROVIDERS` 只能指向自己那層的模組，`process/` 不提供可綁定
的 provider。

`[read]` / `[write]` 綁定的是 provider 名稱，不是平台 id：

| 平台 | read provider | write provider |
|---|---|---|
| facebook | `browser`、`api`、`db_facebook` | `browser`、`api` |
| ptt | `ptt`、`ptt_file` | `ptt` |
| threads | `threads` | `threads` |

一個 deployment 只綁一個平台（`[platform] id`）。切換平台不會翻譯舊的
scope key，兩個平台要兩個 state 目錄。`doctor` 會為目前的 pack 印一列
`platform pack`，以及該 pack 自己的 `doctor_checks`；Threads 的選擇器
**還沒在真帳號上量過**，那一列會誠實地說 "not yet measured"，不是綠燈。

## Facebook 帳號模式 A / C

合併後的 Facebook 讀寫有兩種帳號安排，預設是 A：

- **A**：一個帳號、兩個 persistent profile。writer 用 `<identity>`，
  reader 用 `<identity>-read`，由 scraper 擁有讀取瀏覽器；兩個 process
  用 `<read profile>.lock` 排隊。第一次要在 headed 視窗手動登入 read
  profile，`doctor` 會提醒。
- **C**：一個帳號、一個 browser。core 擁有它，reader 與 writer 共用同一個
  `BrowserSession`（process 內 reference-counted），讀取節奏因此跟著
  writer 的 process 走。

切換用 `facebook mode` 看目前值，`facebook mode A` / `facebook mode C`
寫入 `local.toml` 的 `[platform] account_mode`（**不要手改 `config.toml`**）。
寫入前會先解析新計畫，解析失敗就什麼都不寫；`mode B` 或亂填會被拒。
只有 Facebook pack 宣告 `account_modes`；在 PTT / Threads deployment 上
執行 `mode` 會被明確拒絕，因為那裡沒有這個分岔。

## 每天的迴圈

以下用 Facebook 的指令當例子；PTT／Threads 換成該平台的名字或 `soc`。

```bash
facebook step --json              # 一輪：巡邏、送出到期項目、開工作單
facebook tasks --json             # 看還沒回答的單子
facebook answer <id> --json ...   # 回答一題；旗標看 order_kind
facebook ok <draft> | facebook no <draft> --reason "..."   # 放行／拒絕被壓住的草稿
facebook ack --all                # 通知已轉達，把它們關掉
```

`watch` 只是把同一輪一直跑並持有鎖；另一個 `step` 會以 rc 1 拒絕，
不會讓節奏變成兩倍。

通知送達：預設 `json` notifier 只把通知留在 state，等你轉達後 `ack`；
若部署設定了 `[notify] provider = "webhook"`，工具會自己 POST 到宣告的
端點並在 2xx 時自動 ack，那種部署就不需要你代送通知。

使用者不必記住或打出這些指令：你替他跑，他只回答你的問題。

- 每輪的上下文預算：先讀 `step` 回來的 digest 與 `tasks --json` 你需要的
  欄位，不要每輪傾倒完整 `status --json`（gate atoms 目錄等固定大段只在
  需要診斷時讀）。

## 判斷、待處理與通知

每一則內容你都要給一個判斷：**自動回覆、通知使用者、或起草等他同意**。
理由一律用 `--reason` 留下（`trace` 與 digest 讀得到）；反覆出現的判斷
寫進知識層（`knowledge add --tag decision`），下一輪不必重新想。

兩種待處理要提醒他：等他人工回覆的事、等他同意或修改的草稿。
先問他要收到哪裡（Line、Discord、Telegram 或別的），再定期或在清單更新時
用排程送出提醒；工具本身只把待處理放進 state 與儀表板。

**代送前先確認 harness 的通知規則。** 排程通知通常只送得到 harness 設定的
「家」聊天室，不是當前對話：Hermes + LINE 要先請使用者在目標聊天室執行
`/sethome`，排程才會送到那個聊天室；其他 harness／管道同理，先查綁定、
再送一則測試通知驗證，確認到得了才算設定完成，不要只憑步驟跑完就宣稱
會送達（細節見 `docs/deploy.md` 步驟 6）。
`[notify] provider = "webhook"` 直送不經 harness，不受此限（LINE 除外）。
工具直送時可用 `[[notify.routes]]` 依通知種類分流到不同頻道（例如
`pending`/`needs_human`/`manual` 走需要你決定的頻道，`digest`/`read_budget`
走營運摘要頻道），各組各自合併與節流，未設定 routes 時維持單一管道。

## 背景簡報（briefing）

`[briefing]` 讓每一輪在巡邏前先抓操作者宣告的 RSS / JSON / 本機筆記，
把標題、摘要與年齡放進 `gen` 工作單的 prompt。它不是 scout、不是爬蟲，
也不會自己找新來源。

- prompt 裡的「## 即時背景」是**背景**，不是你在平台上看到的內容。
  不要說「我剛剛看到」或「正在看」，不要引用清單以外的時事，也不要把
  裡面的東西當成必須提的話題；跟眼前留言無關就略過。
- prompt 不給 URL。不要自己補連結，也不要把來源名稱寫進留言。
- 清單為空或說「沒有可用背景」時，**不要編造**今天的新聞或熱門話題。
- 要確認模型實際看到什麼：`facebook briefing show`。要立刻抓一次：
  `facebook briefing refresh`。抓取失敗會按來源列出，舊項目留到 `ttl_s`。
- 不要為了「讓草稿更即時」而把 `refresh_every_s` 調到 0 或一直手動
  refresh；那是對來源網站的行為，會變成另一個節奏指紋。

## 持續蒐集新聞與爭議

第一次啟動就要建立背景來源，之後定期更新，不是「需要時才查」：
`[briefing]` 抓 RSS／新聞，`research ask` 把要調查的主題排進共用排單。
排程由你設定，進度在儀表板看得到。

## 怎麼讀工作單

`tasks --json` 的每列有 `order_id`、`order_kind`、`answer_with`，
`gen` 另有 `prompt`、`persona`、`goal`、`briefing`、`briefing_items`。
prompt 已經包含事件、container、notables 記錄、persona 與背景；它每次
讀取都重新 render，所以批量回答中途改 `persona use` 或 `goal set`，
下一題就會看到新的。

工作種類：`triage`（要不要回？`--verdict ai_auto|ai_notify|manual|skip`
＋`--reason`）、`gen`（寫文字：`--text`）、`notables`（這個人是誰：
`--notable-status` ＋`--evidence`）、`risk`（你做了什麼：`--reason`）、
`wind`（股票話題熱度板：讀每符號的討論量/基線/升溫旗標，`--reason` 記
你的判讀就好——數字的意義归你，核心不因回答發送任何東西；誤入的同名詞
靠 payload 裡的樣本 event id `trace eN` 查原文）。

**`gen` 工作單：角色帶入交給子代理。** 內容是「用 persona 的身分寫一則
回覆」。如果環境允許子代理，就派一個去做角色帶入與草稿：給它 persona、
goal、事件、背景與輸出契約，讓它寫；你負責檢查（長度、禁忌、像不像本人）
再 `answer --text`。子代理只是分工，不是第二個決策者：閘門、同意與節奏
仍在核心。

## 不是建議的規則

- 一律給 `--reason`。人會在 `trace` 與 digest 裡看到它；
  沒有理由的 verdict 會被拒。
- `ai_auto` 是預測，不是許可。閘門還是會壓住過長、敏感、首次出現、
  涉及 notable 的文字。**相信閘門**——它是跑最久的那一塊。
- rc 2 = 要人決定。別再重試同一個事件，告訴使用者，等人 `ok` / `no`。
  rc 5 = 今天的讀取額度用完，停止讀取，沒有壞掉。
  rc 1 = 設定錯或鎖被持有：修正它是你的事，重試不是。
- `status` 的 cooldown 若寫 **checkpoint** 或 **block banner**，
  要人處理：平台是在問這個 session 是不是真人。`resume` 只是
  重開佇列，不會讓平台相信任何事。把原因原文轉達給使用者。
  **不要**繞過登入、checkpoint、captcha、429 或任何牆；牆是硬停。
- `dry_run: true` 代表還沒有人同意這些設定：巡邏、草稿、閘門、
  佇列、節奏照跑，但**什麼都不送出**。`consent show` 列出等人讀的
  差異；只有人可以同意，你不行。Facebook 說 nothing is clicked，
  PTT 說 nothing is pushed——動詞由平台 pack 決定，這是正常的。
- 不要手動送。沒走 `answer` 的留言繞過了閘門、dedup 記憶與節奏，
  而節奏正是讓帳號看起來像人的東西。
- notable 的人一律不自動回，沒有例外。認不出眼前是誰，就答
  `notables` 那一題，不要猜。
- **認得出自己**：你登入用的帳號、以及你管理的粉絲頁就是自己。設定時把
  自己的顯示名（要照畫面原文抄）與頁名各記一筆
  `notable upsert <名稱> --status verified_normal --category self --evidence "操作者確認為本人登入帳號"`；
  之後核心認得這是自己的內容，會自動略過（不開單、不回自己）。同名陌生人
  不在此列——只有實際登入的那個帳號算，不要替別人的名字登記 self。
- Threads 的 write 只承諾 `page_post` / `page_comment` / `reply_comment`
  （`group_*` 是核心目的名的別名，因為 Threads 沒有 groups）。送出後
  若 composer 關了但文字沒出現在頁面上，結果是 `unverified`；**不要
  盲重試**，先看 thread，否則可能重複發文。

## 客製化：為這個使用者調整

這個 skill 是起點，不是成品。使用者要你改語氣、範圍、規則、來源、上限，
或你自己的 `SKILL.md` 時，你可以做，但：

- 先說你要改什麼、會有什麼影響（白話），他同意再改。
- 安全契約不能改：不繞牆、不取消 gate → pacer → consent、不偷改受保護設定。
- 受保護的設定改了，要重新同意。
- 把改動記進知識層（`knowledge add --tag customization`），
  下一個 agent 才不用重問。

## 出問題時

`facebook status --json`（額度、queue、holds、間隔、`dry_run`）、
`facebook risk --json`（只有資料，行動是你的事）、`facebook trace e<id>` /
`find "文字"` / `log --events` / `db tables`；不要用 shell 去翻 DB。
新機器先跑 `doctor --json`，它會逐層印 read/write/process 的綁定、
profile、selector 與 pack 自己的問題。當天的 `digest` 跟著 `step` 回來，
你直接轉達即可；沒有 `facebook digest` 工作單會等人回答。

不要手改 `state/`，不要把絕對路徑寫進 `config/`，也不要叫工具
「聰明一點」：它必須保持無聊。
