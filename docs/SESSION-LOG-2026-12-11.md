# social-core 開發日誌：2026-12-11 實機長對話全紀錄

這份文件紀錄這一次從「修三個使用回報」一路走到「長期營運架構」的完整過程：
每一個階段的觸發（誰發現的）、根因、修法、驗證方式與 commit。
給接手的人（另一個 agent 或未來的自己）：照這份文件的順序讀，就知道
每項改變為什麼存在、被什麼證據逼出來、怎麼驗證過。

## 前情提要（本次對話開始之前已完成）

- 合併 Facebook 讀取端、加入 dashboard／知識層／研究排單／briefing／
  `scope discover|classify`，文件全數改寫為繁體中文白話，產出 wheel/skill。
- 盤點新增第三來源「追蹤中粉專」（`/me/following`，commit `e0123d1`），
  並修好「空清單 ≠ 讀不到」（`_source_loaded` 判定，`0a066c3`）。
- 測試基線 518 通過；部署 `D:\opencode-social-core\facebook\personal-1`
  雙 profile 已登入，範圍為測試社團＋Test1 粉絲頁。

## 時間序

### 1. 使用者回報三問題 → 登入引導與盤點捲動（`633f960`）

觸發：換一個 agent 測試後回報——(a) 登入時要先告訴使用者瀏覽器通知與
「信任此裝置」怎麼選；(b) 登入兩次的說明要提另一種選擇（兩邊可登不同帳號）；
(c) 盤點把推薦追蹤抓進來、真正的追蹤粉專沒抓到。

根因：盤點找到第一批候選就提早停止捲動，真項目排在下面沒捲到；無 `<main>`
的頁面整頁掃描會把左欄推薦卡一起抓進來。

修法：捲動改為「候選集連續三輪無新增才停」；JS 無 `<main>` 時只取最大
`<ul>` 群；`deploy.md` 登入指引補兩問的建議選法與雙帳號選項。
驗證：對真帳號實跑盤點，`test1.291689` 穩定被抓到；全套 519 通過。

### 2. 四項回報 → WriteUnsupported NameError 與呈現規格（`9a0cb0d`）

觸發：使用者提出四點——盤點呈現固定用表格（其他動作後呈現也應有規格、
體驗一致）；設定通知平台時要注意 agent 平台規則（如 Hermes+LINE 要先
`/sethome`）；儀表板盡量開在 agent harness 內；以及
`facebook/browser/__init__.py` 的 `_call()` 用了沒 import 的
`WriteUnsupported`，例外時會觸發 `NameError`。

查證：repo 工作樹有一行未提交的 import 補丁；**已安裝的 wheel 快照與
`dist/` 的 wheel 都是缺 import 的舊版**，在任意 cwd 用已安裝套件重現：
一般失敗被 `NameError: name 'WriteUnsupported' is not defined` 蓋掉。
順帶發現同檔 `health()` 的 `"logged_in_profile": login` 指到模組層
`login` 函式物件（恆真且不可序列化）。

修法：補 import＋回歸測試（`WriteUnsupported` 照常傳播、一般失敗轉
`ReadUnavailable` 不被蓋掉）；`logged_in_profile` 改用已算出的 profile
狀態布林值；盤點結果呈現改固定表格（`deploy.md` 新增「呈現規格」一節：
盤點／工作單轉達／待處理草稿／動作完成／錯誤的固定版式，SKILL.md 同步）；
CLI 盤點表格補 `found_on` 來源欄；通知段落補 harness 家頻道規則；
儀表板段落補「優先開在 harness 內嵌預覽」。
驗證：重裝 wheel 後在中立 cwd 重現腳本確認兩種例外路徑都正確。

### 3. 實機陪跑巡邏：fetcher 延遲引用斷裂（`86266e0`）

觸發：用已登入的 opencode 部署實跑多輪巡邏、逐項驗證 dashboard 與工作單
（`gen` 草稿全派 Muse Ember 子代理）。第一輪巡邏時兩個啟用容器都報
`read.feed: ModuleNotFoundError: soc.platforms.facebook.browser.actions`。

根因：分層重組後 `navigate` 搬到 `write/actions/base.py`，但
`browser/fetcher.py` 四處 live fetch 仍延遲引用舊路徑 `.actions.base`。
匯入走訪全綠（引用是延遲的）、離線測試從不呼叫 live fetch，所以 524 項
測試全過、實機全滅，且該輪在重試迴圈卡了超過 25 分鐘（手動停掉）。

修法：四處改指 `..write.actions.base`；新增假頁面回歸測試真的呼叫
`fetch_feed`。驗證：真帳號巡邏恢復，粉絲頁讀到 5 列並開單。
（此後每項修復都優先找「離線測試量的到嗎、實機量的到嗎」兩邊的落差。）

### 4. 儀表板部署錯位：paths 預設與 ledger 錯配（`1b90233`）

觸發：dashboard 詳情標頭是 opencode 部署，內容卻是 repo 預設部署的
（沒登入、沒同意、0 範圍）。查 `status-all` 發現 opencode 那列的
`config_path` 正確但 `db_path` 被寫成 repo 的 `state/facebook.db`。

根因：`paths.discover` 在只給 `--config` 時把 state 預設到 **repo 的**
`state/`，任何「只帶 config」的呼叫都會把一個部署的設定與另一個部署的
資料庫配成一對並登記進帳本，跨部署視圖（dashboard）就此錯位；自己生成的
子行程還會沿用壞列自我複製。

修法：state 預設改依 config 所在資料夾的兄弟目錄（部署佈局）；ledger
`register` 加守衛——db_path 已綁定其他部署時拒絕換綁（只更新已用時間，
首次登記宣稱他人 db 則記空 db_path）。線上帳本的壞列以正確參數呼叫後修復。
驗證：新增 `test_paths` 與 register 守衛測試；實機 `status-all` 該列的
`db_path` 指回正確位置。

### 5. 敏感詞 vs 敏感人物：先誤做、回退、再做對（`f9246b9`）

觸發：使用者問「專案有包含敏感和知名人物列表的維護功能嗎？（每個平台都要，
各自獨立）」。我第一時間誤解為敏感詞，動手加了 `words` 動詞與部署本地
敏感詞檔——使用者更正：**是敏感人物（notables），不是敏感詞**。誤改立即
全數回退（當時未提交，工作樹還原），並把人物列表機制完整說明：
每部署獨立 DB、25 列種子各自累積、四條建立管道（種子、回答工作單順手
建立、人工動詞、過期提醒）、`notable`／`watch` 對 verdict 的強制力、
跨部署只能 export/import。

隨後的發展（同 commit 內）：
- 敏感詞 gate 原來沒有開關（其他 hold 都有 `gate.hold_*`），補上
  `gate.hold_sensitive_words` 並依使用者要求**預設關閉**（部署另有明確
  關閉＋重新同意）。
- **self 認識機制**：使用者指出 Hsugu Jin 就是登入帳號本身，要求不要只
  改單列證據、要讓 skill 能辨識自己。實作 `notables.is_self`（
  `category=self`）：scout 入庫前忽略自家內容、`open_triage` 不開單、
  gen 回單自動收尾。SKILL/deploy 寫入「操作者確認自己的顯示名並登記」
  的設定程序。本部署登記 Hsugu Jin 與 Test1 兩個 self 並實測生效
  （粉絲頁巡邏 5 列全被略過、零開單）。

### 6. 巡邏慢到不對勁：pace 是真因，方案 3 被 A/B 否證（`d4981d4`）

觸發：社團巡邏特別久（第三輪跑了 8.5 分鐘還沒完成被停掉）。
假設與排除：先試方案 3（`text_content` 取代 `inner_text` 避開版面計算），
寫好後用同一支量測腳本對舊版 A/B——舊版 13.7 秒、新版 14.0 秒，**無效，
已全數還原**。真因是讀取節奏：`[read_budget] median_gap_s = 900`，每個
read 之間隔中位數 15 分鐘，第三輪第一個讀取就先睡了約 6–9 分鐘；
抓取本身只要 14 秒。

修法：部署改 180 秒；程式加單次睡眠上限 180 秒（`PACE_SLEEP_CAP_S`）作
保險絲。使用者選「兩個都做」。同 commit 還包含：`[scout] max_age_days`
時間過濾（預設 5 天，太舊的列入庫前略過並計 `stale`，部署文件要求設定時
主動告知可調）；儀表板手動放行區搬到「等你決定的草稿」正下方；後端文字
截斷 200→600（警告不再切半句）；KPI 下新增額度列（下一則倒數秒跳、
今日已送/上限、每小時上限、讀取剩餘＋午夜重置）。

### 7. Playwright 雙實例死角與登入牆守衛（同 `d4981d4`）

巡邏中發現送出必失敗的結構性 bug：模式 A 一個行程要開兩個 profile 的
瀏覽器，`sync_playwright()` 第二次 `start()` 必報
「Sync API inside the asyncio loop」（最小腳本重現證實）。這意味模式 A 的
寫入側 session 此前從未成功啟動過。修法：程序級共用一個 refcount 實例，
多個 persistent context 在同一個實例上各自開（真 Playwright 雙 session
驗證通過）。

使用者重新登入寫入側後旁道實測抓到更深一層：寫入側瀏覽器看到的是
**inline 登入牆**（URL 沒跳轉，守衛只看 URL 所以沒認出來），session 已
在伺服器端失效（資料夾存在 ≠ 登入有效）。`guard_page` 補上 email/pass
登入表單偵測：之後這類故障會直接回報「已登出，請重新登入」，不再燒
30 秒逾時誤報成找不到留言框。

### 8. 草稿 #3 送出驗證與旁道送出

使用者放行草稿 #3 後，佇列因每小時額度（含讀取，後文 12）改排約 18 分鐘；
使用者急著驗證，我停掉當輪巡邏、用真的 `writers.executor` 旁道送出
（跳過 pacer 排程、送出本身走原路徑）並以讀取側獨立回讀確認留言出現在
貼文上（作者 Hsugu Jin、全文正確）。驗證後該動作標記完成，不會重複送。
期間確認：佇列「卡住了」= 排程到期未被 drain，不是當機；草稿試誤次數
只用 1/2。

### 9. Dashboard token 穩定化（`6adda7b`）

觸發：每次重啟 serve，已開分頁的工作單自動載入都跳
「the dashboard token is missing or wrong」。根因：token 每個行程隨機
生成。修法：存到帳本旁的 `dashboard-token` 檔沿用，寫不進去才退回
ephemeral；Host/Origin 檢查不變。跨行程一致性實測通過。

### 10. scope remove（`26a6d7e`）

使用者批准「增加 scope remove」待決項。實作：刪容器列與分類，歷史保留；
有活件（未結工作單／pending 草稿／佇列動作）引用時拒刪並列件數。
已用於本部署移除停用的 `page/share` 列（先前 agent 貼分享連結建立，非本次加入）。

### 11. 額度計算修正（`d05ddc9`）

觸發：使用者批准審計清單第 1 項。送出與讀取共用同一 spends 表，送出側的
每日總量與每小時上限原本把 `kind="read"` 也算進去，忙碌時段送出被自己的
讀取擋下（實測改排約 18 分鐘）。`Budget` 加 `exclude_kinds`，pacer 傳入
`("read",)`；讀取側不變。單元測試釘住「讀取不吃送出額度」。

### 12. 回覆偵測實測與通知三修（`9aaac6d`、`243d558`、`a368343`）

觸發：使用者親自回覆一則留言測試偵測。結果：通知巡邏確實抓到並開單，
但同則通知因「未讀」前綴開了兩張（作者空／作者「未讀」）。
- `9aaac6d`：`fetch_notifications` 正規化（去前綴、由句型還原作者），
  兩種列形收斂為同一筆。
- `243d558`：探測通知列 DOM 發現錨點是 `?post_id=&comment_id=&reply_comment_id=`
  完整連結，但擷取標記不認這形式—補上後回覆事件帶目標連結；去重改
  identity-first（有 id/url 時文字不入鍵），貼文快照變化與通知年齡文字
  不再重開已判工作。判過的單不會再被抓回來，除非內容真的變且無 id。
- `a368343`：待處理分頁的「未確認通知」區改為**已處理草稿永久歷史**
  （捲動窗＋狀態晶片＋相對/絕對時間標籤，含自動送出與人工放行送出，
  pending 仍在最上方活件區；ack 改用控制列按鈕）。後端唯讀 join
  drafts/events/containers/actions 排除 pending、最新優先。附帶修
  額度列把已完成數誤算成排隊中（`77914c5`，在 token 之前）。

誠實保留：通知本身不含回覆原文，自動回覆到回覆的完整迴圈還差「點進通知
讀原文」這一步；目標連結已備齊，下一則回覆進來即可驗證 writer 回覆路徑。

### 13. 長期營運四件（`d4da978`）

使用者問「能否永續運行、是否受限單一對話上下文」並指示照建議清單依序做：
- **P1 RUNNING 孤兒回收**：round 開始前掃描逾時 10 分鐘的 running 動作
  （程序被殺/當機/斷電），轉 needs_human 並翻草稿旗標通知人工——佇列
  不再無聲卡死；`ok` 可救回。round 輸出新增 `recovered` 契約鍵。
- **P2 營運手冊＋儀式**：`deploy.md` 新增營運手冊（備份/還原、session
  過期處置、定期檢查、升級）；SKILL 新增開工儀式（新對話先讀知識快照＋
  digest＋待處理）與收尾儀式（session 結束寫 ops-snapshot 知識）。
  結論先行回答使用者：**不用手動換對話**——狀態全在 DB，harness 自動
  壓縮/新 session 都能靠重讀現場接上，今天已實證多 agent 交替零遺失。
- **P3 瘦身讀法**：SKILL 明定每輪只讀 digest＋tasks 欄位，全量 status
  只在診斷時讀。
- **P4 cache 上限**：Chromium 磁碟快取 256MiB（facebook/threads 兩處）。

### 14. 通知分流路由＋排程自動化（`c930359` 系列）

使用者問「操作員放進排程、通知平台與待處理草稿通知分流、不占用對話，
可行嗎？」——答案可行（設計本來就是核心/大腦分離、每輪獨立行程），
並指示兩個都做：
- `emit()` 依 kind 分組、組內合併/節流/投遞（action=pending/needs_human/
  manual 等進要人處理的頻道，ops=digest/read_budget/收據進營運摘要頻道，
  未設定 routes 時行為不變）；建構失敗降級 state-only 不中斷該輪。
- 本機建了每 30 分鐘的 automation（獨立子代理 session、fresh context），
  prompt 寫死完整迴圈與分流報告格式，且明令不自行放行 pending 草稿、
  不 ack、登入牆就停下回報。部署本身尚未配置任何 route endpoint。
- LINE 直送依使用者決定不做（靠 harness，含 `/sethome` 家頻道規則，
  已寫進 skill）。

### 15. 模型署名核查與收尾

使用者擔心「指定 Muse Ember 污染專案」：全 repo grep 零命中（程式/文件/
設定）；唯一出現處是 automation prompt（harness 紀錄，不在 repo）與
本批 commit 的 Co-Authored-By metadata。結論：之後新 commit 不再加署名。
本次對話結束時已依使用者指示停掉 serve 與排程 automation（paused、
runCount 0），port 8765 釋放，交由其他 agent 重新安裝測試。

## 與 fb-tools 原版的比較：使用者感受得到的改變

fb-tools 是這套系統的祖先（`fb_personal_browser` 的 driver/actions、
`fb_shared` 的佇列/節奏/文字管線、`fb_army` 的任務協議幾乎原樣移植）。
下列是「使用者操作時會感覺到不同」的部分（純程式差異不列）：

| 面向 | fb-tools 原版 | 現在（social-core） |
|---|---|---|
| 平台 | Facebook 兩條路線（Graph＋個人瀏覽器）＋ army 編排 | 三平台 pack（Facebook/PTT/Threads）＋ voice 方言，同一核心 |
| 登入 | 單 profile、daemon 長駐 | 模式 A 雙 profile（同帳號登入兩次的明文引導）或模式 C 共用；登入牆守衛會明說「已登出」而非逾時誤報 |
| 範圍 | scope 手動 add（且曾有抓到範圍外的問題） | 登入後自動盤點三來源（已加入社團／管理的粉專／追蹤中粉專，僅 vanity 候選需人工確認）、空清單與讀不到分得開、巡邏時間窗（預設 5 天、可調、設定時主動告知）、`scope remove` 拒刪活件 |
| 自己人 | 無此概念 | `category=self` 自動略過自己的內容，不開單、不回自己 |
| 儀表板 | 靜態產生器（建表給人看） | 即時多部署儀表板：六格 KPI、八站管線、額度倒數列、待處理直接放行/退回、永久草稿歷史（捲動＋時間標籤）、token 穩定跨重啟 |
| 知識層 | 無（只有 persona/goal 與文字管線記憶） | 知識庫＋研究排單＋briefing 背景＋scope 分類注入 prompt（知識列不進 prompt） |
| 部署模型 | 一專案一身分、daemon 長駐 | 多部署共存於一台機器（ledger）、部署以 ledger key 定址、跨部署狀態總覽、每輪短行程＋watch/cron 排程（多個 agent 可交替接手同部署） |
| 敏感詞 | 命中就壓住（無開關） | 預設關閉（`gate.hold_sensitive_words`），需要時可開回或用自己的 `[[rule]]` |
| 通知 | LINE 直送（綁定儀式） | 核心只產資料；送達交給 harness/agent 或 webhook，`[[notify.routes]]` 可依種類分流；LINE 維持 harness 代送（含家頻道規則提醒） |
| 送出可靠度 | 單一 Playwright 實例（daemon 模型天然避開雙開問題） | 程序級共用實例 refcount（修復雙 profile 第二實例必失敗的潛伏 bug）、RUNNING 孤兒自動回收、失敗分類更細（needs_human 可經放行救回） |
| 文件 | 工程導向 README/skill | 全繁中白話部署劇本（只問三件事）、呈現規格固定版式、營運手冊 |

沒有改變的（原版就好、直接繼承）：三層 pack 結構、gate→pacer→consent
順序、文字管線（clean→validate→近似重複記憶）、log-normal 節奏與額度、
checkpoint/block 解碼、probe 量測、任務協議（tasks/answer/ack）。

## 目前狀態與已知限制（接手必讀）

- 全套測試 557 通過／559 收集（2 skipped 需 repo 外樣本）；HEAD 已推送，
  wheel/sdist/skill zip 已重打並安裝到本機 user site-packages。
- 部署：opencode 測試部署（`D:\opencode-social-core\facebook\personal-1`）
  雙 profile 登入有效，範圍 2 個（Test1、社團），今日已驗證社團留言送出
  與回覆通知偵測。排程 automation 目前 **paused**、dashboard serve 已停。
- 未驗證／受限項：Threads 選擇器未量測；PTT 實機寫入缺帳號與同 IP 的 2FA；
  回覆型通知不含原文（目標連結已備齊，完整自動回覆迴圈待下一則回覆驗證）；
  Graph `page_post` 已實作但需綁定 api＋token 且目標須為數字 ID。
- 環境提醒：專案檔案零模型名稱（僅近期 commit metadata 有署名）；
  session 過期會再發生（症狀已改為明示「已登出」），屆時一人手登入一次即可。
