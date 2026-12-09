# 實機驗收清單：機器、瀏覽器、帳號

離線測試證明的是工具邏輯。它不能證明**這個** Chromium profile 讀得到
**這個**社團，也不能證明 Facebook 的 checkpoint 用語還和程式的判斷
相符。那些要在部署機器上照順序做。

兩個人參與：agent 跑下面編號的檢查並回報結果；人只做三件事——在瀏覽器
視窗輸入密碼、決定 scope、給同意。步驟 1–9 都不會送出，因為那時
還沒有同意紀錄。

## 0. 先做免費的檢查

```bash
python -m soc.core doctor --json
```

離線、不用安裝、不用 venv、不用網路。Python 3.11+ 就夠。
新資料夾上 doctor 是紅的，這是**故意的**：它列出還缺什麼，
NEXT 清單的順序是「做完前一步才能解開下一步」。

- [ ] `python -m soc.core --version` 印出版本，rc 0。
- [ ] 讀過 NEXT 清單，知道第一步是什麼。

## 1. 安裝

```bash
python -m venv .venv && .venv/Scripts/activate   # Windows
pip install -e ".[facebook]"                    # PTT 部署用 ".[ptt]"
playwright install chromium                     # 只有 browser provider 需要
```

- [ ] `doctor` 不再抱怨缺少 playwright。

新 profile 沒裝 Chromium 是 `read:browser` 紅燈最常見的原因，
先查這個再怪 login。

## 2. init 與設定

```bash
facebook init
facebook config show
facebook doctor
```

- [ ] init 印出有順序的設定步驟，並說同意是其中一步。
- [ ] `config show` 會標明每個值由誰寫的（動詞 / config.toml /
      built-in default）。
- [ ] `[tz]` 與 `identity` 已確定。送出視窗、每日上限、摘要小時
      都跟 `[tz]`，不跟 host clock。

## 3. 登入（由人做）

```bash
facebook login            # 開一個有畫面的視窗；人登入後按 Enter
```

- [ ] profile 落在**這個部署的 `state/`**：`state/profiles/<identity>/`。
      寫到別處代表有第二份登入，工具會一直說沒有登入 profile。
- [ ] `doctor` 不再報告 `read:browser` / `write:browser` 缺 profile。

視窗開著時順便看頁面：如果 Facebook 顯示 checkpoint、異常活動
或手機確認，就**在那個視窗裡**處理，並記下確切文字；
第 7 步會拿它比對 `docs/checkpoint_decoder.md`。

## 4. Scope 與 persona（由人決定 scope）

```bash
facebook scope add https://www.facebook.com/groups/<gid>/
facebook persona use gentle_auntie
facebook goal set "一句話說明這個 persona 在做什麼"
facebook scope list
```

- [ ] `scope list` 只有你想要的 container。scope 是空的時候，
      **送出 guard 是關閉的**：工具可能在任何地方行動。這是要問人的
      問題，不是要猜的。
- [ ] `status --json` 有 persona，goal 不是空字串。

一次做完的版本見 `docs/deploy.md` 的 `onboard` 段落。

## 5. 一輪讀取，什麼都不送出

```bash
facebook step --json
facebook trace e<最新的 id>
facebook find "你看到的一句話" --json
```

- [ ] step rc 是 0（或 2，代表需要人；理由在 payload，不是 stack trace），
      輸出有 `DRY RUN` 那一行。
- [ ] 讀取失敗時，訊息會點名 provider 與下一步（`run facebook login`），
      risk 也會列；失敗不能長得像「這個社團是空的」。
- [ ] `find` 找得到剛看到的事件。若它宣告有 filter 沒套用，
      讀那段說明：某個來源沒有那個欄位，工具選擇說出來而不是忽略。

rc 對照：`0` 正常、`1` 設定／前提或鎖被持有、`2` 要人看、
`5` 今天讀取額度用完（讀停止，sending 不受影響）。

## 6. 選擇器漂移：量，不要猜

```bash
facebook x-probe <社團網址或permalink>
```

- [ ] 印出瀏覽器最後落在哪（`page after: ...`）與每個 selector 的命中數，
      並點出命中 0 的項目。
- [ ] 若它什麼都沒找到，但畫面上明明有文章，就是 DOM 改了。這時才
      建立 `config/selectors.toml`；預設值隨程式碼出貨，這個檔只拿來
      覆寫。`doctor` 會把不認識的 key 報成錯字。

不要把 selector 放寬到命中就好：一個連廣告、留言輸入框、側欄都
吃進去的 root，會把根本不在討論串裡的文字送去給模型。用眼睛數一數
再比對。

## 7. Facebook 今天到底顯示什麼

用同一個登入 profile，打開一個你知道在 scope 內的網址，照工具的讀法
看頁面：

- [ ] checkpoint / block / login 的字串列在
      `docs/checkpoint_decoder.md`。如果 live 文字不同，要改**程式碼**
      （browser provider 的 `guard_page` 字串）並記在這裡——被工具
      誤認成一般頁面的牆，就會被點進去。
- [ ] checkpoint 會把身份停成 `blocked`（大約一天），而不是只讓
      一個動作失敗。`status --json` 會同時有 `cooldown_until` 與
      **原因文字**。只有 cooldown 沒有原因就是 bug：操作者該被
      告訴發生什麼，而不是只被叫「降低上限」。

另外做一次人工指紋檢查（離線測不到）：同一個 profile 開指紋測試頁，
確認 user agent、`navigator.webdriver`、plugin list、viewport、
timezone、locale 彼此一致。launch 設定已經關掉自動化旗標並固定
一種 locale/timezone；要看的是**組合**，不是任何單一欄位。

## 8. 真正排練幾天，然後再決定

```bash
facebook consent show
facebook status --json
facebook risk --json
facebook log --stream audit --since 24h
facebook db tables
```

排練是直到有人同意前的預設：巡邏、閘門、草稿、佇列、節奏都跑，
每個動作記 `no-send(dry run):<provider>:<kind>`。Facebook 說
clicked，PTT 說 pushed，都不真的送出。

- [ ] 輪次還在跑：`status` 裡沒有 container 的 `next_patrol_at`
      遠遠落後，兩次檢查之間 queue 數字會動。輪次停了沒人告警，
      這行就是警報。
- [ ] 有幾個送出之後 `pacer.gap_audit_cv` 大於 0.5。排練期間沒有
      送出間隔，早先是 `null` 是正常的。
- [ ] `read_budget_left` 會下降，用完時 rc 5，且 sending 不受影響。
- [ ] `db.exact` 在 `status` 中是 false，這是故意的：保留期的精確
      統計在 `db tables` 做，不在 agent 每輪都叫的 status 裡。

## 9. 同意並上線（由人做）

```bash
facebook consent show
facebook consent grant --note "上限讀過；只限 A 與 B 兩個 container"
facebook step --json
```

`consent grant` 是一個人對著印出來的設定同意；背後沒有模型也沒有
session。之後改到受 protection 的設定（上限、間隔、時段、週末休息、
綁定、scope、persona、goal、`no_send`、consent policy）會再上鎖，
並顯示 `limits.daily_comment_cap: 40 -> 400` 這類差異。
摘要小時與通知合併不會擋住送出。

- [ ] grant 後 `consent show` 的 track record 與
      `select count(*) c from actions where status='done' and result not like 'no-send%'`
      的數量一致。排練也會以 finished action 收尾，所以**只有 result
      上的標記**能分辨「真的送出」與「本來會送出」。
- [ ] 真送出後 `trace e<id>` 串得起事件 → 工作單 → 草稿 → 動作 →
      送出時間，且文字不是另一則的近乎拷貝。

## 10. 上線後頭 48 小時

```bash
facebook status --json
facebook risk --json
facebook log --stream audit --since 6h --grep done
facebook pending && facebook ack --all
```

盯三件事就好：**cooldown**（why 在 finding 裡）、**unverified send**
（工具停下來問，不盲重試；`retry` audit 保持 0）、**scope 拒發**
（guard 在送出前以 rc 2 擋下）。節奏不對就改造成它的設定，
讓 consent 再問一次；先 `config explain limits.median_gap_s`。

## 11. PTT 的實機寫入

這一節**還不能打勾**：需要 PTT 帳號與同出口 IP 的人手 2FA。
順序與驗收（尤其是回讀 `verified: true`、失敗不重發）寫在
`docs/DEFERRED-NEXT-ROUND.md` 的 D7。在此之前，任何 PTT 的
「醫生說 OK」都不能讀成「PTT 可以送」。

## 這份清單不能證明什麼

它不能證明 Facebook / PTT 明天還是一樣、不能證明某個帳號不會被
站台風控、也不能證明外面的模型每次都判斷正確。它只證明這台機器、
這個瀏覽器、這個帳號在**今天**照預期運作。
