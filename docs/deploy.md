# 部署指南

repo 自己找自己：程式碼與設定裡不准有絕對路徑，什麼都寫在 `state/`。
把它複製到任何地方都應該一樣工作——這是舊部署一直做不到的性質。

## 1. 安裝與第一次檢查

Python 3.11+ 就夠跑離線檢查，不必先安裝：

```bash
cd D:/spike-soc-readside/merged
python -m soc.core doctor --json
```

它會列出缺什麼，並給出有順序的 punch list。接著依平台安裝：

```bash
python -m venv .venv
.venv/Scripts/activate                  # Windows；Unix 用 bin/activate
pip install -e ".[facebook]"            # 或 ".[ptt]" / ".[threads]"，可分開裝
playwright install chromium             # 只有 browser provider 需要
python -m soc.core init
python -m soc.core doctor
```

`facebook` / `ptt` / `soc` 三個指令會在安裝後出現；如果 Scripts 目錄不在
PATH，用完整路徑叫它，或把目錄加進 PATH。Threads 的 pack 宣告
`voice = "core"`，所以它的答案用 `soc`（或 `python -m soc.core`）讀；
`facebook` 這個指令仍然可以操作同一個核心，只是它會用 Facebook 的合約
印結果。

## 2. 一次性的人工設定

Facebook 部署：

```bash
facebook scope add https://www.facebook.com/groups/<gid>/   # 你加入的 container
facebook persona use gentle_auntie
facebook goal set "被動回應親切的阿姨"
facebook login          # 只有 [read]/[write] 綁 browser 時才需要
facebook consent show   # 讀過再同意
facebook consent grant  # 之前都不送出
facebook step --json
```

PTT 部署先從 `config/ptt.example.toml` 複製一份成
`config/config.toml`。範例刻意用離線 reader（`ptt_file`）搭配
`push = "ptt"` 的寫入綁定，所以新副本不必先有帳號就能跑骨架。
凭證只寫環境變數**名字**：

```bash
$env:SOC_PTT_ID = "你的帳號"
$env:SOC_PTT_PW = "你的密碼"
```

PTT 的 reader 只認 `feed`、`comments`；把 `replies` 或 `profile`
綁給它會得到大聲的 ProviderError，不會被偷偷換成別的讀法。
五個尚未接線的 kind（`reply`、`post`、`mail`、`delete`、`money`）
即使綁了也會回 `precondition:`，並明說 NOT been sent。

Threads 部署把 `[platform] id` 設成 `"threads"`，read/write 都綁
`threads`（它的合約是中立形狀，所以用 `soc` 讀結果）：

```toml
[platform]
id = "threads"

[read]
feed = "threads"
comments = "threads"
replies = "threads"
profile = "threads"

[write]
comment = "threads"
reply = "threads"
post = "threads"
```

```bash
soc login                    # 開 headed 視窗，手動登入 Threads
soc x-probe --url https://www.threads.net/@someone
soc doctor --json
```

Threads 的 selector 是 shipped defaults，**還沒在真帳號上量過**；
`doctor` 的 `threads selectors` 列會直接這樣寫。第一次 live run 才是
selector 的驗收，不是架構的驗收。`soc mode` 在 Threads 上會被拒絕，
因為 A/C 是 Facebook scraper 的瀏覽器安排，不是每個平台都有。

背景簡報（任何平台都可以用）在 `config/config.toml` 的 `[briefing]`
與 `[[briefing.source]]`：

```toml
[briefing]
enabled = true
refresh_every_s = 1800

[[briefing.source]]
name = "cna-politics"
kind = "rss"
url = "https://feeds.feedburner.com/rsscna/politics"
```

`briefing refresh` 先抓一次，`briefing show` 看模型會收到的完整 prompt
區塊；`doctor` 會區分「還沒跑過第一輪」與「抓不到」。來源格式與失敗
處理見 `docs/BRIEFING.md`。新機器沒有宣告來源時它是關的，不會因為
裝了套件就對外連線。

上面四到六步也可以一次做完：

```bash
facebook onboard --url <url> --persona <preset> --goal "..." \
  --set limits.daily_comment_cap=20 --consent "我讀過上限與 container 清單" --live
```

`onboard` 是 idempotent，會印出改了什麼、跳過什麼、還缺什麼；
`--live` 才會關掉 `no_send`，而且沒有同意紀錄仍然只排練。

## 3. 排練是預設，不是旗標

沒有同意紀錄時，部署照樣巡邏、開單、通過閘門、入佇列、節奏排水，
但每個動作記成 `no-send(dry run):<provider>:<kind>`。
`step` 會印 `DRY RUN`，`status` 有 `dry_run: true`，`doctor` 有一條紅的
`consent`。Facebook 說「nothing is clicked」，PTT 說
「nothing is pushed」——動詞由 pack 決定。

新的 browser 部署剛複製起來會報告這幾項，它們是待辦不是故障：
`active persona`、`scope`、`read:browser` / `write:browser` 缺少登入
profile、`consent`、`write:browser: cannot do page_post`（browser
provider 根本沒有 Page-post 動作，所以會以 rc 2 拒絕）。
`doctor` 會把它們排成有順序的 NEXT 清單，每項附可貼上的指令。

設定改動後再跑一次 `doctor`；它是漂移檢查，不是開工典禮。
被 protection 的設定（`config explain <key>` 會說）會讓 sends 再上鎖，
直到 `consent show` 被讀過、`consent grant` 再跑一次。

## 4. 外面的大腦在哪裡跑

核心不呼叫模型，所以這棵樹裡沒有 API key。大腦是你本來就在跑的 agent
（Hermes、Claude Code、脚本）；把 `skill/SKILL.md` 給它，它會跑：

```text
step --json → answer <id> … → ok|no → ack --all
```

節奏有兩種做法，刻意不做第三種：

- **cron / systemd / 工作排程**每幾分鐘跑一次 `step`。pacer 把節奏
  存在 queue DB，所以排程可以粗一點、不規則一點，不需要常駐行程。
- **`facebook watch`** 在同一個終端或服務裡一直跑，並持有鎖；
  另一個 `step` 會以 rc 1 拒絕。`--cycles N` 跑 N 輪就停，
  `--cycle-cap S` 限制一次最多睡幾秒（預設 900）。

不要同時用兩個：鎖會讓它安全，但你會納悶為什麼節奏像兩個人。
沒有人盯著 watch：輪次停了不會有人告警，只能從 `status` 發現
`next_patrol_at` 過期或 queue 數字不動。

## 5. 一台機器上的多個部署

部署之間保持分離：不同資料夾、不同 `state/`、不同 queue、不同節奏。
但一台機器在部署之上保留一個小紀錄：`~/.soc/ledger.db`，可用
`$SOC_LEDGER` 指在別處。它記：這台機器實際跑過哪些 config 資料夾
（用資料夾當 key，不用身份名，因為名字會撞）、各自最後同意的 hash、
最後使用的時間。**沒有人刪除列**；資料夾搬走會以過期形式留下。

它刻意**不存花費**。當日花費永遠從各部署自己的 `spends` 表讀，
複製一份就會變成第二個答案，而兩份會在設定改了或一天走到一半時
開始不一致——低估花費就是每日上限開始說謊的方式。

`soc status-all` 唯讀輪讀每個部署，印出：它同意了什麼（自己的 consent
紀錄與共用索引記得的 hash 並排，不一致只是 note，不由彙總裁決）、
今天送了多少、用哪些 kind 字（照抄平台的說法，不翻譯）、多少草稿
等著人、哪些部署讀不到了。讀取是嚴格唯讀，bytes 與時間戳不變。

`soc ledger` 答的是另一個問題：只講紀錄本身，不開別人的 DB、不報
花費與待辦。它讓「搬走的資料夾以過期形式留下」這件對檔案為真的事
在產品裡也看得見；孤兒同意（寫了索引但沒登記）會被點名。

## 6. 機器的共用當日上限

`$SOC_SOFT_CAP` 是這台機器今天可以送出多少則，**新的 AI 自主送出**
在超過後要經過人；它是環境變數而不是 `[limits]` key，因為它描述的
是機器，不是部署。缺少＝沒有限制；`0` 是真上限，不是開關。

- **under**：什麼都不變，共用檔案甚至不會被打開。
- **over**：未批准的送出被停成 `needs_human`，草稿回到 `tasks`，
  note 會說共用總量、上限、有幾個部署在算，`ok <draft>` 是回去的路。
  停下的那筆不扣預算，日總量也不會因為延遲而增加。
- **已批准**：可以越過軟上限（軟上限本來就該留這個逃生口），
  之後仍要過平台自己的硬上限。
- **unknown**：花費讀不到、共用檔打不開、或值不是整數。
  unknown 不是 under：能看到的只是下限，不是總量，所以未批准送出
  照樣停住，理由會點名是哪裡不能判斷。

`facebook step` 停下時回 rc 2 並帶 `drain.soft_cap_parked`；audit 也記
`soft_cap`。`doctor` 把共用紀錄與 `$SOC_SOFT_CAP` 列成兩項檢查
（本樹範例：Facebook 27 項、PTT 27 項、Threads 26 項）。它不重判，
只轉述 `ledger.describe` 與 `ledger.soft_state`。

## 7. 搬動部署

`init` 只建立 state，刻意不從舊 `army.db` 遷移。要搬：先停輪次，
複製 `state/`，在新機器跑 `doctor`。browser profile 在
`state/profiles/<id>`，會跟著走；session 死了就在新機器重新 login。
檢查新機器的 `[tz]`：上限、視窗、讀取預算、摘要小時都跟 `[tz]`，
不跟 host clock。把 `[tz]` 偷偷改成 UTC host 的時間，帳號就會在
台北時間凌晨兩點開始送、傍晚就停。

`config/config.toml` 是人擁有的註解檔；`config/local.toml` 是工具寫的
overlay。兩個都要複製；`config explain <key>` 會告訴你值從哪一層來。
`local.toml` 可以安全刪掉，一切會回落到 `config.toml`。
consent hash 把路徑**相對**於所屬資料夾記錄，所以搬 `state/` 或
整棵 repo 不會被誤判成受 protection 的設定變更。

## 8. 不要做的事

- 不要手動編輯 `state/`；`trace`、`status`、`pending`、`scope` 都知道
  schema，手改只會學到下一版會推翻的東西。
- 不要寫絕對路徑到 `config/` 或 persona 檔。
- 不要加第二個排程器（shell loop、provider 裡的 sleep、第二個 queue）。
- 不要在凌晨兩點靠放寬 selector「修好」DOM 漂移；用 `x-probe` 量、
  用 `config/selectors.toml` 覆寫、用 `doctor --online` 驗證。
- 不要手動送。沒走 `answer` 的留言跳過了閘門、dedup 與節奏。

## 9. 離線測試

```bash
python -m pytest -q
```

今日是 338 項，不需要瀏覽器、網路或 PTT 帳號。
測試就是契約：一條開始紅，是行為改變值得爭論，不是該放寬的 flaky test。
