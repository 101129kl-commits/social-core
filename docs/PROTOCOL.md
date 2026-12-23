# facebook protocol — 核心與外部大腦之間的契約

版本 2.0，加上後續長出的跨平台層。最重要的規則只有一條：
**核心裡沒有模型。** 所有判斷都從外面以「工作單的答案」進來；
所有動作都從排程佇列出去。看起來很聰明的部分，不是閘門就是 pacer，
兩者都是可讀的確定性程式。

這份文件講的是**行為**：呼叫端可以指望什麼、遇到各種結果該怎麼做。
設計理由與里程碑在 `docs/PLAN-v3.md`。

## 1. 一輪（round）

`step` 持有 `state/.lock`，照這個順序做完一輪：

1. **背景 (briefing)**：到期的 `[[briefing.source]]` 各抓一次（RSS / JSON /
   本機檔案），存進 `briefing_items`。這不是巡邏：來源由操作者宣告，
   節奏由 `[briefing] refresh_every_s` 決定；一個來源失敗只記一筆，
   不影響這一輪。抓完才進 scout，所以本輪開出的 gen 工作單看到的是
   今天的背景（`--no-briefing` 可跳過）。
2. **巡邏 (scout)**：到期的 container 各讀一次，正規成事件，
   每個新事件開一張 `triage` 工作單。每個 container 有自己的
   lognormal 計時器，抓取之間有抖動，還要通過活躍時段視窗。
3. **對帳**：有事件但沒有工作單的補開。巡邏中途死掉或匯入的列
   不能在這裡無聲地永遠沒人讀。
4. **過期**：超過 `[gate] reply_window_h` 的事件連同工作單一起關掉。
5. **排水 (drain)**：pacer 送出到期的動作。沒有東西到期就**回傳**
   `waiting_for`，不在輪裡睡覺。
6. **同步**：佇列結果折回草稿與事件。只有**成功的送出**才寫入 dedup 記憶。
7. **風險與每日摘要**：risk 只列 findings，不會自己改上限或 resume。
   摘要一天一次，附在輪次的 `digest` 欄位；`digest` 動詞只是再印一次，
   它不是工作單，等工作單的 agent 永遠不會轉達它。
8. **通知**：寫進 state 後交給 notifier——`json` 只存待 agent 轉達、
   `stdout` 印出 `NOTIFY|` 行、`webhook` POST 到操作者宣告的端點並在 2xx
   時由 emit 自行 ack；在有人 `ack`（或 webhook 已送達）之前一直是 pending。
9. **工作單**：這一輪的 payload 就是還沒回答的單子。

背景的完整契約（來源格式、prompt 規則、失敗處理）在
`docs/BRIEFING.md`；`briefing show` 印出的就是模型會看到的那一段。

`watch` 是同一輪的迴圈。沒有 daemon、沒有第二個排程器：pacer 的狀態
住在 queue 的 DB 裡，新的行程接手會沿用同一個節奏。

## 2. 動詞

頂層動詞的清單以 `--help` 為準（文件不複製一份，免得又漂）。原本 facebook 的
動詞保留原義；後來增加了 `status-all`、`ledger`、`briefing`、`mode`、`serve`、
`knowledge` 與 `campaign`。`scope`、`persona`、`goal`、`notable`、`db`、
`config`、`consent`、`briefing` 下面還有子命令。

每天會用到的熱路徑只有五個：

| 動詞 | 用途 |
|---|---|
| `step [--json] [--no-scout] [--no-drain] [--no-briefing] [--max N] [--no-lock]` | 跑一輪 |
| `tasks [--kind K] [--limit N]` | 列出還開著的工作單 |
| `answer <id> ...` | 外部大腦唯一寫回核心的方式 |
| `pending` / `ok <draft>` / `no <draft> --reason ...` | 核准與拒絕 |
| `ack [ids…] [--all]` | 確認通知已轉達 |

觀察用 `status`、`trace`、`risk`、`digest`、`briefing show`、`pause`、`resume`。
設定用 `init`、`doctor`、`login`、`x-probe`、`scope`、`persona`、`goal`、
`notable`、`config`、`consent`、`onboard`。
冷動詞（輪與輪之間才用）有 `find`、`log`、`db`、`config`、`consent`、
`briefing refresh`、`status-all`、`ledger`、`serve`、`knowledge`、`research`、
`campaign`。
如果 agent 每輪都在摸
冷動詞，
抽象就設計錯了。

所有動詞都接受 `--json`，以及部署旗標 `--config` / `--state` / `--data` /
`--no-send` 與語音旗標 `--dialect facebook|ptt|core`。各動詞自己的旗標以
`<動詞> --help` 為準；本文件釘住的是語意，不是兩打 flag 的清單。
`step --watch --cycles N` 會在 N 輪後停，`--cycle-cap S` 限制一次等待
最長幾秒（預設 900），避免停住的 watch 睡掉一整天。

### 2a. 設定層

`config/config.toml` 是人擁有、帶註解的檔案；同目錄的 `config/local.toml`
只包含工具自己用動詞寫下的值。`tomllib` 不能寫檔，所以「動詞改設定」
不是重寫原檔，而是在上面疊一層；刪掉 `local.toml` 是安全的。
`config explain <key>` 會回答四個問題：這個旋鈕做什麼、哪個模組讀它、
目前的值從哪一層來、改它是否需要重新同意。

`soc/core/knobs.py` 是唯一的 registry；隨附範例、`doctor`、`explain` 與
同意快照都從那裡問答案。平台 pack 也可以貢獻自己的旋鈕，section 就是
pack 的 id（例如 `[ptt] min_push_gap_s`）。它用同一套 `explain` / `set` /
`show` / 型別檢查 / consent，核心不必知道平台名字。

寫進設定但載入器不能用的值會在**載入時**停下，並點名欄位，例如
`[limits]: daily_comment_cap = 'lots' is not a whole number`。原因是
`ConfigError`（不是 `SystemExit`），由 CLI 依語音渲染；呼叫端拿到的是
可解析的 envelope，也不會把設定錯誤當成限流一直重試。

`[[briefing.source]]` 是 array of tables，`config explain` 看得到、但
`config set` 會拒絕：一個逗號分隔的字串表達不了一個來源的 name / kind /
url / weight，硬寫只會產生一個「看起來設好了、其實什麼都沒抓」的來源。
來源清單是 `config.toml` 裡手寫的宣告，不是工具自己發現的。

### 2b. 同意：誰說可以送出

`[consent] require = true` 是操作者的煞車，實行在核心，不在 prompt 裡。
沒有同意紀錄時，部署處於**排練**：巡邏、閘門、草稿、佇列、節奏全部照跑，
每個動作的結果記成 `no-send(dry run):<provider>:<kind>`，什麼都不送出。
`step`、`status`、`doctor` 都會明說正在排練，`risk` 也列成 finding。
動作用哪個詞，由平台 pack 的 `nouns()` 決定：Facebook 是
`nothing is clicked`，PTT 是 `nothing is pushed`，沒宣告的 pack 拿到
中性的 `nothing is sent`。沉默不會被贈送預設平台的用語。

`consent show` 會印出同意的內容；若受 protection 的設定在同意之後被改過，
它會印出差異，例如 `limits.daily_comment_cap: 40 -> 400  GUARDED`，
而不是含糊地說「設定變了，再同意一次？」受 protection 的東西是會決定
**送出什麼、何時送、可以碰誰**的設定：額度、間隔、時段、綁定、scope、
persona、goal、`no_send`、consent policy。摘要小時、通知合併、保留天數
不會擋住送出——動不動就喊 wolf 的帳本會被人反射動作放行，那就失去意義。

「點擊」這個動詞已經交給 pack；`PROTOCOL` 舊標題裡的 clicked 只是歷史。
核心所有對外句子都問 `packs.nouns()` 的 `send_past` / `send_gerund`。

### 2c. 保存多久

`state/` 預設只會長大，除非 `[retention]` 另有設定。輪次每天最多清一次，
把清掉的東西寫進 `work.jsonl`。清理很保守：超過 `events_days` 的事件
只丟原始 payload，保留骨架（誰、在哪、何時、什麼文字），所以幾個月後
`find` 與 `trace e<id>` 仍能回答；草稿結案後才刪；`audit.jsonl`（節奏
證據）最後才修剪。`db tables` 看大小，`db prune --dry-run` 先看代價，
`db sql` 是唯讀門（只能用 SELECT / WITH / PRAGMA，單句，拒絕
`PRAGMA x=y`）。`db backup` 是出口不是入口：還原就是複製資料夾。

## 3. Exit codes 與它們的口音

核心只回答一件事：**發生了什麼**。數字由 `soc/core/dialect.py::TABLE`
這張表決定，因為各平台自己的契約對數字的定義不一致。
`facebook status --json` 會把這張表印在 `output.rc_table`；
`tests/test_core_result.py` 直接拿文件裡的表格跟程式比對。
少了任何一列或任何一種語音，程式要拋錯，不能回答 0。

| core rc | 意義 | facebook | PTT | core | 呼叫端該做什麼 |
|---:|---|---:|---:|---:|---|
| 0 | 成功；`answer` 對已答過的單子是 idempotent，回同一份資料，不會再產生草稿 | 0 | 0 | 0 | 繼續 |
| 1 | 軟失敗：設定／前提不合，或鎖被另一輪持有 | 1 | 1 | 1 | 修正它；不要盲目重試 |
| 2 | 需要人決定：閘門 hold、scope 拒絕、平台 block、provider 停住 | 2 | 2 | 2 | 找人，別再重試同一個對象 |
| 3 | 短暫問題：網路、5xx、被限速 | 1（帶 backoff_hint_s） | 3 | 3 | 同一件事在兩邊一個是「放棄找人」、一個是「退化後退避重試」 |
| 4 | 問錯了：不知道的動詞／旗標／key、值不在允許清單 | 1 | 4 | 4 | 修正問法；原樣重試只會再失敗一次 |
| 5 | 今天的讀取額度用完了 | 5 | 1（帶 next_action） | 5 | 今天別再讀；sending 不受影響 |

`--dialect core` 表示**不做映射**（no mapping）：核心的 rc 就是行程的
退出碼，payload 的 `mapping` 會寫明這一點。`--dialect` 打錯字直接拒絕；
寫在 config 或環境裡的錯值會降階到下一個可用語音，並在四個地方報告。
facebook 的 0/1/2/5 是舊契約，identity 列與 rc 3、4 的映射讓既有 skill、
測試、cron 全部繼續可用。

### The rc language layer（三種口音，同一個答案）

`result.CoreResult` 帶著 core rc、來自封閉字彙的 reason code
（`result.REASONS`）、訊息、結構化 `next_action`、`warnings`、
`backoff_hint_s`，以及 `retryable` / `human_job`。reason code 決定 core rc；
呼叫點不能自己改數字，不一致會 `ValueError` 把兩邊唸出來。
只有 `dialect.exit_code()` 依語音選行程退出碼。

三種語音：facebook 直接印動詞原本的 payload，不重新包（重新包會弄死
`json["pending_drafts"]` 的既有讀者）；PTT 用
`{ok, command, meta, data, warning, next_action}` 的 envelope，rc 只當
退出碼、不放進內容；core 是中立形狀，有 `reason_code`、未映射的 rc
與 `mapping: none`。失敗的 verdict 仍帶自己的 `data`：換語音不該拿到
更少的事實。

誰決定語音，順序是：`--dialect` → `$SOC_DIALECT` → `[output] dialect`
→ 指令名（`facebook` / `ptt` / `soc`）→ pack 的 `voice` → facebook。
`python -m soc.core` 刻意不帶自己的語音，所以 pack 的宣告才有事做。
`status.output.chosen_by` 會明說是誰贏的。

**envelope 與 exit code 是同一個決定。** 從前 `status` 可以印一個看起來
健康的 payload 然後 exit 1。現在 `doctor`、`status`、`pending`、`step`
都回 verdict，同一個值同時產生印出的文件與行程數字；其他動詞要嘛印完
成功，要嘛經 `die()` 依當下語音失敗。

**用法錯誤不再戴人的碼。** argparse 自己會用 rc 2，而 2 在 facebook 的意思是
「要人決定」：照文件寫的呼叫端會為了錯字找人，非 0 就重試的呼叫端會把
錯字重試到永遠。現在壞動詞／壞旗標在 facebook 是 1、PTT 是 4，用
`usage_verb` / `usage_parse` / `usage_argument` 區分；`-h`、`--version`
仍是 rc 0。argparse 在語音階梯讀到設定之前就退出，所以 `main` 只用
旗標、環境與指令名這幾層決定抱怨的數字與格式。

核心推薦你打什麼指令時，句子裡寫 `%PROG%` 或 `@PROG@`，由
`dialect.expand()` 在**列印那一刻**填入目前語音的程式名；字串常數在模組
載入時還不知道語音，提早填入就會把 `facebook` 凍進 PTT 的答覆。
argparse 自己印的 `--help` 吃不到 `%`（那是它自己的格式化字元），
所以 help literal 用 `@PROG@`，由 `build_parser(prog)` 在建立 parser
後遞迴填入。`step` 自己有 printer，也要先 expand 再印。
`tests/test_platform_packs.py` 的 `PROG_CLEAN` / `PROG_DEBT` 是這件事的
雙向帳簿；現在 `PROG_DEBT` 是空的，掃描線連 argparse help 都查。

## 4. 工作單

`triage` → `gen` 是主線；`notables`、`risk` 是旁支。同一個
`(kind, event_id)` 最多一張開著的單子，回答就關掉。`no`（拒絕草稿）
會重開 `gen` 單，把操作者的原因當成改寫指示，並把 `attempt` 加一；
UI 失敗超過 `[work] max_send_attempts` 之後，對象變成 `dropped`，
不會永遠刷新。`refusals.py` 認得中英文的「我是 AI／機器人」系列回覆，
會往上爬一階指示，而不是重送同一句。

payload 帶 `order_id`、`order_kind`、`answer_with`；`gen` 另有當場
render 出來的 `prompt`、`persona`、`goal`、`notable_status`，以及
`briefing`（排程蒐集的背景區塊原文）與 `briefing_items`（來源、標題、
年齡；不含 URL）。宣告了 campaign 的部署，`gen` 也帶 `campaign`
（共用敘事區塊原文：目前階段、這個部署負責的角度、每個角度的飽和
度額度、紅線詞——定義自己的紅線詞加上轄區法源基線詞表，與 gate 的
`campaign.redline` 讀同一份名單；沒宣告就是空字串）。prompt 每次讀取
都重新 render，所以批量回答中途改 persona、goal 或背景，下一題就會看到。

prompt 會大聲說出平台的名詞：「你看到一則 {post}（來自 {place}）」、
「只輸出 {comment} 本身」。這些字由 `packs.nouns()` 回答，也就是由
平台 pack 提供。沒宣告的 pack 拿到通用詞（`發言` / `發文`、`display_name`）
而不是預設平台的詞。核心的可執行字串不允許再長出 Facebook 的名詞，
`tests/test_platform_packs.py` 這條掃描線會擋。

## 5. 事件、雙參考與 providers

每個 read provider 回 canonical row：`kind, author, text, url,
external_id, container, person_url, ts, time_label, marker, respond_to, raw`，
其中 `kind` 是 `post|comment|reply_to_self|notification|person`。

**雙參考**：一列同時帶 `url` 與 `external_id`。瀏覽器寫手需要 URL，
API 寫手需要 id；provider 做不到就要明說，不能偷偷拿另一個欄位代替。
`container` 把深層 permalink 摺到 container 本身；工具頁（`story.php`、
`photo.php`）刻意不是 container。

這整套文法是**平台的答案，不是引擎的**。從 M0.2 ③ 起，綁定的 pack
回答「target 怎麼變成 key」、「scope 可以命名什麼」、「key 是哪一類」、
「URL 的 id 在哪裡」。核心不再猜。用 Facebook 的文法讀 PTT 網址會得到
`other/host:ptt.cc`：整個 site 被塞進一個 container，scope 不能再說
「只限這個板」，每個板的巡邏計時與讀取額度也瞎了。正因為如此，
pack 自己的 `container_samples()` 會在載入時跑不動點法則。

pack 也擁有自己的**設定**，section 就是 pack id。`knobs.pack_knob(...)`
產生的 entry 會被載入時檢查：section 必須等於 pack id（所以不能把東西
塞進 `[limits]`）、key 不能有點、型別必須是 registry 認得的、pack 的
預設值必須過自己的型別、`source` 必須指向 pack 自己的目錄。
其餘（explain / set / show / 型別驗證 / doctor / status / consent）
全部由核心免費提供。

**能力沒在 manifest 上就等於不存在。** `packs.resolve` 會檢查模組層
寫了 optional hook 但 manifest 沒掛的情況；當初 `text_limits()` 被寫在
兩個 pack 的模組層，核心從沒看過，測試還全綠。現在這種情況在載入時
就會被拒。

PTT pack 是目前第二個正式平台：`board/<name>`、`user/<u>`、
`other/aid:…` 的文法、Big5 位元組上限、七顆 `[ptt]` 旋鈕（其中四顆
受 protection）、`pace_class()`（發文 `immediate`、不可逆動作從 `hold`
開始），以及自己的 PTT envelope。核心只多了一行通用的
`"pace_class"` 註冊；`soc/core/` 裡沒有板名、big5 或 42。

綁定是**依 purpose**，不是全域：

```toml
[read]   feed = "browser"  comments = "browser"  replies = "browser"
[write]  comment = "browser"  reply = "browser"  post = "api"
```

provider 是 entry-point。內建 reader 有 `browser`、`api`、`file_import`、
`fake`、`ptt_file`、`ptt`、`threads`、`db_facebook`；writer 有 `browser`、
`api`、`fake`、`ptt`、`threads`。
PTT 的兩個 reader 只認 `feed`、`comments`，把 `replies` 或 `profile`
綁給它們是 doctor 的紅線，不是「安靜地什麼都沒讀到」。
寫入端若只是 purpose 部分覆蓋（provider 能做同 purpose 的另一種 kind、
做不到這一種，如 `[write] post = "browser"` 能社團發文但不能粉絲頁貼文），
doctor 是警告並指名被拒的 kind，不算綁定錯誤；明確把某個 kind 綁到做不到
它的 provider 才保持紅線。

## 6. 閘門

`evaluate()` 有三種答案。它們不是同一個旋鈕的三個強度，而是問三個
不同的對象：

| 答案 | 誰說的 | 結果 |
|---|---|---|
| `tier` | 操作者的偏好：這則可以自己出門 | 入佇列，事後通知 |
| `hold` | 操作者的煞車：我要先看 | 進 `pending`，等 `ok` / `no` |
| `block` | **站方的物理**：它不會接受這段文字 | 草稿存 `needs_human` + `gate=block`、事件記 `decision=platform_block`、發另一種通知、回 rc 2，而且**不入佇列** |

`block` 不花 attempt、不標記帳號、不會被當成已回覆——這就是它存在的
經濟理由。atoms 住在 `soc/core/atoms.py`，是唯一知道這套字彙的地方；
`[[rule]] when` 只能點名註冊過的 atom，打錯字是設定問題，不是一條
永遠不開火的規則。

核心內建的 hold 不能用規則取消：草稿過長、敏感詞、確認過的 notable、
首次出現的作者、被 `watch` 的作者。notable 永不自動回覆。宣告了
campaign 的部署另兩條：草稿踩到紅線詞（`campaign.redline:`，定義的
紅線詞＋轄區法源基線）或交易日誌顯示同標的本日／昨日反向賣出
（`campaign.near_trade:`，金永榮案認定標準）；沒宣告就是沉默，
日誌讀不了時點名「check could not run」而不是當綠燈。

**規則可以取消操作者的煞車，不能取消站方。** `then.gate = "tier"`
能把 `hold` 提升成 tier，但規則命中時閘門仍會再問一次平台，
理由多一行「規則要求 tier；平台拒絕這段文字，規則不能取消量測」。
規則永遠不能貢獻 `block`。`block` 只從 pack 的 `text_limits()` 與
`gate_atoms()` 來；atom 一律加 `<platform>.` 前綴，pack 不能改核心的
規則。Facebook 刻意不宣告文字上限（它的真實上限遠高於 `max_draft_len`，
一個永遠不開火的限制只會佔畫面並誤導 agent）；PTT 的上限用 Big5
bytes 量，push/comment 是 42 bytes。Facebook 另宣告 `facebook.ai_tell`
（hold）：草稿自我揭露 AI 身分或拒答套話（「我是AI」「超出我的範圍」）
時壓下等人改寫——站方會接受這段文字，所以是煞車不是物理。

檢查跑不起來（缺編碼、atom 拋錯、ctx 回答不了）一律變成 `hold`，
而且只能往 stricter 的方向改，絕不當成綠燈。人可以 `ok --force`
越過 `block`，除非 `[gate] allow_block_override = false`；覆寫會被
寫進 draft note、ok payload、通知、pending 與 trace。平台會被問**兩次**：
答案進來前一次，人核准或 `--edit` 後、真的要送出前再問一次。

`then.gate` 接受 `tier` / `hold`，也接受操作者自然會寫的同義詞
（`approval`→`hold`、`auto`→`tier` 等）。從前寫 `approval` 落到
「照閘門判斷」，操作者要人工、工具卻自動送；現在打錯或自創
`maybe` 是設定問題。

## 7. Pacer

一個 queue、一個 pacer、一個 identity。間隔是 lognormal
（`median_gap_s`、`gap_sigma`、`gap_floor_s`），在 `active_hours`
視窗內，有每小時與每日上限，Blocked 有 cooldown，還有 `weekend_rest`。
視窗**包含你寫的那一分**：`09:00-17:00` 接受 17:00:30、17:01 關；
`00:00-23:59` 真的是整天。從前用嚴格 `<` 讓每天最後一分鐘是關的，
工作被無聲推到明天。provider 的 `send()` 不睡覺；節奏在送出前決定。

`gap_audit_cv` 是 `audit.jsonl` 裡 `done` 之間隔的變異係數，是
**生產 instrument**：低於 0.5 時 risk 會用文字說明。它不適合拿 n≈19
去統計斷言；分佈宣稱住在 `tests/test_pacing_distribution.py`
（20,000 次取樣），端到端驗收只問 pacer 自己那把鐘能否回答的事
（全都送出、文字不重複、把可送工作按住、間隔不均勻、不快過 floor、
每輪成本有界）。門檻一個都沒放寬。

`[limits.send_caps]` 放 per-kind 上限，`total` 是平台當日總量，
比舊的 `daily_comment_cap` 優先。擋下時要寫明是哪一顆上限：
`kind cap for 'push' (20/day)` 與 `daily total (30/day) reached` 對人
是兩件不同的事。`status` 對每個 kind 報 `left`（真的發得出的量）與
`own_left`（kind 自己的空間）；只報一個會要嘛承諾不會發生的送出，
要嘛怪錯上限。

`[limits] out_of_window_action` 有兩種：`wait` 把工作留到下次開窗，
不燒 attempt（Facebook 的規則）；`require_human` 把決定交給人
（PTT 的安靜時段——推文不能改也不能刪）。registry 的 `choices`
是會執行的：`config set` 拒絕未列的值，doctor 標出已經寫在檔案裡的
壞值。

每天的邊界與小時都按 `[tz]` 算，不按機器的時區。視窗打開時的第一個
wake-up 散在前半小時；巡邏用打亂的順序；**等待不是失敗**，被視窗、
預算或 cooldown 推遲不會消耗 retry attempt。`--no-send` 是真的乾跑：
巡邏、判斷、閘門、佇列、節奏照跑，executor 只記 `no-send(...)`。

## 8. Scope

guard 實行兩次：入佇列時擋一次，送出前再擋一次。被拒是 rc 2，
對象既不入佇列也不 dropped，而是等人處理。巡邏 replies/mentions
**不受 container 過濾**（別人可以在任何地方提到你）；只有送出被管。
key 的文法與 container 的 `kind` 都是 pack 的；核心只把 `container_kind`
這個詞帶進工作單，不解釋它。

容器可以帶一份分類：`scope classify <id> --topic … --tag …` 寫進
`container_notes`（與 allow-list 分開的資料，重新 `scope add` 不會弄丟）。
主題與標籤會出現在 `status --json` 的 scope 列、triage／gen 的 payload，
以及寫草稿的 prompt（「出處: group:groups/1（主題 爬山揪團；標籤 戶外/北部）」）。
`scope discover` 讀帳號自己的容器清單（需要已登入的 profile），列出候選；
預設什麼都不寫，`--apply` 才加入 scope。

`[platform] id` 本身是**受 protection 的旋鈕**：一個 identity = 一次
登入 = 一個 queue = 一個平台。換平台不翻譯既有 scope；`doctor` 會在
沒有一個舊 container 被新 pack 認得時警告。建議做法是兩個平台兩個
state 資料夾，不是一個 queue 混兩套文法。

## 9. 核准與通知都是資料

被壓住的草稿是一列 row，不是聊天訊息。`pending` 列出**所有**還在等人
的草稿：管線拒絕、送出層拒絕、平台 block 都算，並附 `blocked`、
`block_atoms`、`block_fix` 與對應動詞。承諾「不丟答案」的系統仍可能
因為沒列出來而丟掉一條，所以改的是列表，不是新增狀態。

通知住在 DB 裡直到 `ack`；agent 離線不會漏掉。
`[notify] merge_after` 以上的 pending 會合併成一行摘要。三種拒絕各有
自己的名字：`pipeline`（自己的管線說不）、`pending`（閘門緊張）、
`platform_block`（站方不接受這段文字）。

`no <id> --reason ...` 會把事件標成 `skipped`，寫 audit，並**重開**
原本產生那段文字的 `gen` 單，而不是再疊一張。重開的單子帶的是量測，
不是「改寫一下」：`--reason` 與平台的修法（哪條規則、哪個數字、
要砍多少）會進 `work_orders.style_hint` 與 payload 的 `rewrite_hint`，
也就是 agent 從 `tasks --json` 讀到的那段話。只說「改寫」等於叫寫手
再猜一次——42 byte 的事故就是這樣矇過去的。

## 10. 觀測取代 dashboard

`status --json` 是唯一的表面：綁定、額度、queue 計數、holds、
provider 健康、gaps CV、設定問題、現在的 pack、`output` 區塊（語音、
誰選的、pack 本來要什麼、哪些值被拒、rc 對照表），以及 `gate` 快照
（有哪些層級、哪些 atoms 能答 block、平台宣告的上限、哪些核心 hold
被開關關掉）。`trace e123|d123|a123` 把事件 → 工作單 → 草稿 → 動作
→ 通知串起來，平台 block 在那裡是 `draft_blocked`。`risk --json` 只列
findings，不行動。宣告了 campaign 的部署另有三條 campaign findings——
疲勞（角度超過飽和度預算）、樣板簽名（同 campaign 不同部署近期發文
兩兩太像）、bot 佔比（矩陣發文佔基線討論量超過上限，門檻在定義的
`[pollution]`）——同樣乘同一張 risk 工作單。歸因表由
`soc campaign effect` 輸出：發帖引用×價格觀測×情緒樣本，純算術，
隨算隨棄。`soc campaign matrix` 從定義生成 N 個部署資料夾：每個一份
config.toml（tier、錯開的 active_hours 與 caps、同一個 campaign id、
錯開的 `created`），外加一份定義複製到 state/campaigns/ 讓它自己過得了
`doctor`；純檔案生成、綁 fake provider，整個陣列可全程排練。年齡小於
7 天（`campaign.RAMP_DAYS`）的帳號是「養成中」：triage 照過、sentiment
照取，但不開 gen 工作單——升等＝操作者把 `created` 往前填（第一律唯一
允許的拉杆）。caps 依 tier 權重切束縛數字，總和永不超過 `$SOC_SOFT_CAP`。
`digest` 是今天的摘要。dashboard 只是 `status` 的
renderer，不准有自己的迴圈。

`doctor` 的列數依部署而定（本樹的範例設定：Facebook 30、PTT 30、
Threads 29；`browser selectors` 由 pack 自己決定要不要問，`briefing`
每個部署一列，宣告了 campaign 的部署另三欄——`campaign`、
`campaign redlines` 與 `campaign volume`）。最新兩項問的是**這台機器**：共用帳本與 `$SOC_SOFT_CAP`；
它們只轉述 `ledger.describe` 與 `ledger.soft_state`，不自己重判。
「不存在」與「讀不到」是兩個句子；過期是 note 不是 problem，所以
doctor 與 `soc ledger` 對同一列的 rc 說法一致。

## 11. 選擇器與漂移

預設 selector 隨程式碼出貨（`selectors_default.py`），
`config/selectors.toml` 是唯一的覆寫檔。`doctor` 會比對兩者，
把未知的 overriding key 報成錯字；DOM 改變要靠量測
（`x-probe <url>`、`doctor --online`），不是凌晨兩點手改 CSS。

Facebook 自己的牆在 `actions/base.navigate()` 統一偵測，所有讀寫都
經過它。security checkpoint 變成 identity 層的 24 小時 cooldown，
暫時性 block banner 是同一形狀但較短；login wall 是 `NeedsHuman`，
因為等待不會讓已登出的 session 回來。cooldown 會連**原因**一起存，
`status` / `risk` / `digest` 都讀得到；沒有原因的 cooldown 只是
「你發太快」，無法分辨這是 checkpoint 還是板上的 block。

## 12. 部署不變式

程式碼與設定裡不准有絕對路徑；repo 自己找自己。全新安裝就是
`init`，刻意不從舊的 `army.db` 遷移——需要轉換的狀態會被無聲弄壞。
`state/` 可以丟：複製資料夾就是搬部署，刪掉就是重來。
`$SOC_LEDGER` 移動的是部署**之上**的唯一共用紀錄（預設
`~/.soc/ledger.db`）：這台機器跑過哪些資料夾、各自最後同意的 hash、
最後使用時間。它不存花費；花費永遠從各部署自己的 `spends` 讀。
schema 只准加法：新表，或由 `State` 從 SCHEMA 推導、在開啟 DB 時補齊
舊 DB 缺的欄位；不改名、不刪欄、不做破壞性 migration。
`ledger --prune`（預設 dry-run，`--apply` 才刪）只清除資料夾已不存在、
且閒置超過 `--older-than-days` 的列與孤兒同意列，永不刪正在問的部署。

Persona 定義也有一層部署**之上**的共用池：`~/.soc/personas`，由
`SOC_PERSONAS` 覆蓋，不看 `[platform] id`。讀的順序是 repo presets →
部署自己的 `state/personas` → 共用池，同名以前面的為準；
`persona new --shared` 才寫進共用池，其餘 `persona new` 仍寫在部署裡。
`persona list/show`、`status`、`doctor` 都會報 `source`（repo / custom /
shared）。**共用的是定義，不是選擇**：`persona use` 的激活與
`goal set` 的覆寫留在各部署自己的 state，所以 A 部署改目的不會
改到 B 部署的 brief。這是同一條老規矩——共用身分與定義，
花費與覆寫留在各自部署。

M4 曾加入一個 `mastodon` 骨架 pack（只宣告容器文法、prompt 名詞、可綁定的
purpose 與 voice，沒有 reader / writer / 帳號），已於 2026-12-09 依指示移除；
`skeleton` 這個 registry 能力本身仍保留給只有 vocabulary 的 pack。

第三個**真**平台是 `threads`：它有自己的 persistent profile、session
registry，以及 `read/`、`write/`、`process/` 三層。它的 selector 是 shipped
defaults，還沒在真帳號上量過，`doctor` 會直接寫 "not yet measured"。
新增平台的驗收因此分成兩段：骨架階段只證明 registry 與文法；要成為真平台，
三層都要有，`tests/test_platform_layers.py` 會把缺層或把 provider 放錯層的
pack 擋下來（守則見 `docs/PLATFORM-LAYERS.md`）。

`$SOC_SOFT_CAP` 是另一個**機器級**數字，所以是環境變數而不是
`[limits]` key：寫進 N 份部署設定就是 N 個來源。缺少代表沒有限制；
`0` 是真正的上限（沒有任何人核准的送出可以走）；不是整數或負值是
`unknown`，未批准的送出會被停住，並點名那個值。它算的是這台機器
所有部署的送出，各平台自己的硬上限仍然疊在上面。

`doctor` 預設離線，只有 `--online` 會開 Chromium。一個部署一個
identity；兩個帳號是兩個 `FACEBOOK_HOME`，不是同一個 queue 的兩列。

## 13. 測試守住什麼

1. 全新部署離線 `doctor` 通過，且沒有存絕對路徑。
2. 複製 `state/` 到別的資料夾得到同樣的 `status`。
3. `step` → `answer triage` → `answer gen` → gate tier → queue →
   fake send → `sent`；`trace` 串得起事件、草稿、動作。
4. 閘門壓住該壓的：長草稿、敏感詞、首次作者、notable、高風險容器；
   `ok --edit` 會改文字並重新檢查。
5. 拒答會往上爬指示，而不是重送同一句。
6. 同一行程 ≥20 次送出、文字不重複、輪次**回傳**而非睡覺；
   pacer 把可送工作按住 ≥15 輪；它自己那把鐘上的間隔不均勻
   （`CV > 0.2`、`max/min ≥ 2`），不快過 floor，每輪成本有界。
   分佈宣稱搬到 n=20,000 的測試；視窗邊界在 :00/:30/:59 測。
7. 讀取額度用盡停讀並回 rc 5，不影響 sending。
8. `watch` 持鎖，並行 `step` 以 rc 1 拒絕。
9. scope 在入佇列與送出前都擋（rc 2）；中途 `scope off` 讓動作變
   `needs_human`。
10. providers 可互換；同一份 fixture 經 `fake` 與 `file_import`
    得到相同的事件；對已關單子的 `answer` 是 idempotent。
11. 節奏不成為自己的指紋：巡邏順序會變、每天第一次喚醒會散開、
    延遲不消耗 attempt。
12. consent：沒有紀錄就排練、grant 放行、受 protection 的改動
    （40 → 400）重新上鎖、`revoke` 再停；不影響送出的旋鈕不擋。
13. `onboard` 一次套用收集到的答案，且不會自己開啟 sending。
14. 冷動詞回答從前 dashboard 畫的東西；`find` 宣告它沒套用的過濾、
    `log` 讀 streams、`db` 防止寫入 SQL 門、`config` 抓錯 key 與錯型別、
    `notable export/import` 保留證據。
15. 分層不再互相滲漏：per-kind 上限與平台當日總量分開顯示；
    跨午夜視窗有 `wait` / `require_human` 兩種；容器文法與閘門的
    第三個答案只從 pack 來；`block` 不花 attempt、規則不能取消站方、
    核准前再問一次、所有等人處理的草稿都列得出來。
16. 一個結果語言、三種口音：封閉 reason 表決定 core rc；對照表逐列
    比對文件與程式；語音階梯六層；三個指令的壞動詞各回 1/4/4 且
    沒有 traceback；`--json` 下 wrapping 語音有可解析的失敗 envelope，
    facebook 仍保持空 stdout。
17. 平台的旋鈕只由 pack 宣告：section、預設、reader 路徑都在載入時
    驗證；`fake` 與 `ptt` 的旋鈕在 status / explain / show / doctor /
    consent 都看得見。
18. 核心不點名 PTT 的旋鈕、板名或 byte 規則，也不 import 平台模組；
    債務白名單是雙向檢查，已還的債留著作為條目也會紅。
19. PTT 的 reader 把 PTT 形狀的列轉成事件，失敗翻譯成核心已有的
    reason words，輪內不睡覺、不 prompt；寫入端回讀後給
    `landed / cannot tell / not there` 三口答案，不知道就交給人，
    絕不盲重試。
