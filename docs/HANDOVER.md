# 接手文件

這檔只給**第一天接手的人**看。它不重複兩份契約:行為契約在 `PROTOCOL.md`,
實作契約在 `PLAN-v3.md`。這裡只回答四件事:現在在哪裡、怎麼確認你拿到的是同一個
狀態、哪些東西不能碰、下一刀切哪裡。

檔裡每個數字都是今天量出來的(標註「實測」),不是誰記憶裡的。日期用本樹的時間軸
(2026-07-30),不是日曆日期。

---

## 0. 30 秒版

這是「幫一個人經營自己在社群平台上的發言」的工具。核心是**確定性的、模型不在裡面**:
它巡、判、排、記,需要腦子的地方就開一張**工作單**交給外面的 agent,等答案回來再走
管線。任何發送前要過四道東西:**閘(gate)→ 節奏(pacer)→ 同意(consent)→ 追蹤**
(status/trace)。

一個 repo、三個指令名:`fb2`(Facebook 口音)、`ptt`(PTT 的 envelope)、`soc`(中立
形状,給跨平台工具讀)。同一份核心,口音只是出口。平台自己的事實(容器法、詞、字數、
節奏、旋鈕、檢查行)由 `soc/platforms/<平台>/` 的 pack 交回來,核心不準寫死任何一家。

## 1. 現在在哪裡

| 里程碑 | 內容 | 現況 |
|---|---|---|
| M0.1 | fb2 搬進 `soc/core` + pack | 完成(59 項離線檢查原封搬來) |
| M0.2 | 縫:per-kind 額度、跨午夜視窗、`container_key`、gate 三檔、`CoreResult` + 口音、config 名稱空間 | 完成 |
| M1 | PTT pack:抓取 → 工作單 → 寫入 + 回讀 | 抓取與 push 離線完成;**實機寫入待 D7** |
| M2 | Facebook pack | **進行中**:providers/scope/notables/refusals 早就實作(是假缺口),已做完四刀,欠 D9 與 persona/goal 對接 |
| M3 | 共用層:登記、同意索引、跨平台軟上限 | 完成(含 doctor 的機器級檢查) |
| M4 | mastodon 骨架證明擴充性 | 待做(只準證明擴充性,不是完整功能) |
| M5 | skills + docs | 部分 |

狀態數字(今日實測):離線檢查 **246 項全綠 / 0 失敗 / 0 錯誤 / 0 跳過**;`fb2 doctor`
在 facebook 部署 **25 條檢查** ✓、PTT 部署 **24 條**(少了 `browser selectors` 那條——
pack 不該替別的平台的機器答話)。

上面那兩個數字是**寫當下的快照** ✓:現況以第 2 節那三條命令的輸出為準 ✓。

遠端:`https://github.com/101129kl-commits/social-core`(private,`master`)。
本輪五個 commit:`ccc29b9`、`6af3d9a`、`49fd38d`、`eb3b09d`、`f1c318f`。
** pushed 的 HEAD 與本地 HEAD 相同**;工作樹乾淨。

## 2. 開工先跑這三條

```bash
cd D:/social-core
PYTHONUTF8=1 python -m pytest -q -p no:cacheprovider tests/   # 應該 246 全綠
python -m compileall -q soc tests tools                       # rc 0
python -m soc.core doctor --json                              # 免安裝、離線,缺什麼列什麼
                                                              # (剛 checkout 的樹上它是
                                                              #  rc 1,那是答案不是壞了)
```

Windows 上中文探測一律帶 `PYTHONUTF8=1` ✓,讀檔帶 `encoding="utf-8"` ✓。

## 3. 測試數怎麼量(不然你會報錯)

`pytest -q` 不印數量統計 ✓。要數量必須:

```bash
PYTHONUTF8=1 python -m pytest -q -rA -p no:cacheprovider tests/ > log 2>&1
for t in PASSED FAILED ERROR SKIPPED; do printf "%s=%s\n" "$t" "$(grep -c "^$t" log)"; done
```

計數是數 `^PASSED`/`^FAILED`/`^ERROR`/`^SKIPPED` 行 ✓。另外 `ERROR: file or directory
not found: X` 不是測試失敗 ✓,是你打錯檔名 ✓。

## 4. 六條不能碰的法律(證據在哪裡)

1. **節奏數字不准動**:`MEDIAN`/`FLOOR`/sigma/caps/windows/rng/`BASELINE_ROUNDS`/
   `ROUND_COST_MULTIPLE` 一動,實機行為就變。唯一已動的例外是已經提交的節奏尺(k=4)。
2. **`gap_audit_cv > 0.5` 不放寬 ✓**:它是擲硬幣(舊樹 n=8 過 4/8、新樹 n=8 過 7/8,
   取值區間幾乎重疊)。要懂它看 `KNOWN-FLAKINESS.md`,不要為了變綠改門檻。
3. **新增 code/config 行不準超過 88 字元** ✓。量法:對 `git diff --cached -U0` 的
   `+` 行用 Python `len()`(只看 `.py`/`.toml`;Markdown 不受這條限)。
4. **不做 DB schema 遷移**:舊 DB 都是空的,要欄位就改 schema 並假設新庫。
   (也因此「已批准」這種標記放在 action 的 JSON payload 裡,不是新欄位。)
5. **一個事實一個來源**:有權威生產者的數字不准複製(共用帳本不複製額度、doctor 的
   軟上限那條不自定門檻、旋鈕說明只從旋鈕表取)。
6. ** shipped 文件必須是一個故事 ✓**:改了對外行為就同步 `PROTOCOL` / `PLAN-v3` /
   `deploy.md` / `DEFERRED-NEXT-ROUND.md` / `README.md` ✓,而且**文件講錯就修文件 ✓
   不是放寬測試** ✓。

另有兩條流程律:**每筆改動的順序 = 針對性測試 → 全量 → 文件 → commit ✓ 而且 commit
後工作樹必須乾淨 ✓**;以及 **commit 用 `state/commitmsg.txt` +
`git -c user.name=dev -c user.email=dev@local commit -q -F state/commitmsg.txt`** ✓。

## 5. 地圖

```
soc/core/            平台中立的核心(round、gate、pacer、consent、ledger、knobs、
                     dialect、doctor、observe、result、writers、step…)
soc/platforms/       每個平台一個 pack:實測三顆 — facebook/ ptt/ fake/
                     (mastodon 是 M4 的事,還沒落地)
soc/core/shared/     pacing/(額度、視窗、節奏尺)、queue/(store、runner)
config/              config.toml(Facebook 範例)、ptt.example.toml(PTT 範例)
tests/               離線為主;conftest.py 有 Fb2 驅動器與 cfg_text 建部署
tools/               m0_port.py(當初搬遷用的腳本,留檔)
```

**測試怎麼建一個部署**:一個部署 = 一個 config 資料夾 ✓(`ledger.deployment_key()`
就是按 config 資料夾分身分),所以每個部署要自己的資料夾;`conftest.cfg_text(...)`
產生 config ✓,`_deploy(tmp_path, name, '[platform]\nid = "ptt"\n')` 是現成的寫法。

## 6. pack 契約現在長這樣

`packs.OPTIONAL_CALLABLES` 實測 **10 項**(順序也是實測):`permalink_ids`(1)、
`container_samples`(2)、`text_limits`(3)、`gate_atoms`(4)、`knobs`(5)、
`pace_class`(6)、`bind_names`(7)、`doctor_checks`(8)、`nouns`(9)、`tool_verbs`(10);
另有一個字串欄 `OPTIONAL_STRS = ("voice",)`。

每個 hook 的規矩都一樣,這是這個 repo 的核心哲學,接手前務必讀懂:

- **沉默不等於別人的事實**:不宣告的 pack 拿到中性降階(通用詞、通用限制、無額外檢查),
  而**不會**被獎賞成預設平台那家的詞/限制/檢查行。
- **宣告得難用只紅一條 ✓ 不炸整輪 ✓**(`doctor` 一條紅的 `pack doctor checks` ✓、
  `gate_atoms` 被拒絕或 hold ✓、名詞降階 ✓)。
- **不可用不是綠 ✓**:讀不到的東西不准答 0 或答 ✓。
- facebook 的 `pace_class`/`knobs` 目前**刻意不宣告** —— `pacer.py` 實測記錄過:
  fb2 不帶 pace class、facebook pack 不宣告旋鈕,節奏就與從前完全相同。硬塞宣告會
  改掉實機節奏,那是第 4 節第 1 條不準的。

## 7. 三張債簿(在哪裡、怎麼加、怎麼還)

| 簿 | 位置 | 現況 |
|---|---|---|
| 核心不准 import 平台模組 | `tests/test_platform_packs.py` 的 `CORE_IMPORT_ALLOW` | 實測 **0 條 ✓**(已清空 ✓);**雙向檢查**:沒 import 卻留條目也紅 ✓ |
| 核心不准寫死一家的詞 | 同檔 `CORE_STRING_ALLOW` | 實測 **3 條 ✓**(一條 humanizer 的 FB 連結包覆特徵 ✓、兩條 help 文字 ✓) |
| 核心不准寫死一家的指令名 | 同檔 `PROG_CLEAN` / `PROG_DEBT` | `PROG_CLEAN` 6 檔(不準再寫死)、`PROG_DEBT` **11 檔 95 句**,逐檔附數量與理由;**數量不符也紅** |

加債:寫一行並附理由;還債:刪行 + 跑全量。三張都是**雙向**的——已還的債留著,
等于給下一次犯規發通行證(本 repo 實測過它會咬人)。

## 8. 環境變數(實測,全部)

| 變數 | 用途 |
|---|---|
| `SOC_HOME` | 一臺機器放各部署的地方(11 處讀) |
| `SOC_DIALECT` | 口音(9 處):`fb2` / `ptt` / `core`;寫錯會降階並說明 |
| `SOC_SOFT_CAP` | **機器級**共用當日總量(7 處)。只寫在環境,不寫進 `[limits]`:一個機器級事實寫進 N 份部署設定就會變成 N 個來源 |
| `SOC_PLATFORM` | 選 pack(5 處) |
| `SOC_LEDGER` | 共用帳本路徑(2 處);測試一律用它隔開真帳本 |
| `SOC_PTT_ID` / `SOC_PTT_PW` | PTT 憑證 ✓ 名字 ✓ 不是值 ✓ |
| `PTT_ARTICLE_URL` | PTT 文章位址(3 處) |
| `SOC_PACING_DEBUG` | 只有測試讀 ✓ 印節奏數字 ✓ |

憑證一律以**環境變數的名字**進設定(`secret_env` 表),repo 裡不存值——推上 GitHub
前掃過:兩處看著像 secret 的地方其實都是變數名 ✓(`FB_GRAPH_APP_SECRET`、`FB_PAGE_TOKEN`)。

軟上限四種答案 ✓:`off` / `under` / `over` / `unknown` ✓。超過時**只有未經人批准的發送 ✓**
被停下(park 成 `needs_human`,不扣當日額度 ✓);人已批准的仍可走,但各平台的硬上限
照樣擋。`SOC_SOFT_CAP=0` 是「一筆未批准的都不准發」✓ 不是關掉 ✓;寫錯或負值是
`unknown` ✓(會被當成可能打錯 ✓)。

## 9. 下一刀切哪裡(已經想好的順序)

1. **D9 前半:動作動詞 ✓ 交給 pack ✓**。`consent`/`doctor`/`status` 都說 "nothing is
   **clicked** ✓",而 PTT 的發送是 API 推送 ✓ 沒有點擊 ✓;`PROTOCOL §2b ✓` 的標題本身也寫
   clicked ✓。形狀跟 M2 第二刀(名詞 ✓)一樣 ✓:`nouns()` ✓ 加 `send_past`/`send_gerund` 兩個槽 ✓
   (facebook 給 clicked/clicking、PTT 給 pushed/pushing、不宣告的拿 sent/sending 而不是預設那家),
   而且**要把掃描線加長** ✓——本 repo 已經兩次證明 ✓ 加長掃描線比「我改完了 ✓」可靠 ✓。
2. **D9 後半:argparse 與 knob 的 help ✓ 用 `prog` 參數合成 ✓**(`cli.py` 已從口音算出 `prog` ✓,
   但 parser 在建的時候語氣還沒綁 ✓ 所以吃不到 `%PROG%`)。清掉 `PROG_DEBT` 裡那 11 檔。
3. **persona/goal 對接共用 personas ✓**(M2 那行的後半)+ 還 **D8** 的兩筆小債
   (三個測試檔各有一份 `_second_deployment()`/`_spend()`;`step --json` 與 `doctor --json`
   的 envelope 形状不對稱 ✓ 統一之前別單方面改一個 ✓)。
4. **M4 mastodon**: inherit 已證明的軟上限與 pack 檢查行 ✓ 別再犯「假缺口 ✓」的錯——
   本輪曾因 glob 誤讀 ✓ 把已經實作的 `providers/browser/`、`providers/api/` 當成缺 5 行 ✓。

## 10. 實機驗證還卡著什麼(D7)

PTT 的**寫入**沒有實機驗證過 ✓:要帳號 + 同出口 IP 的手動 2FA ✓。離線輪次只證明了
巡邏與工作單 ✓。`post_kind_list` 是看板事實 ✓ 登入/看板相關 ✓ 所以前綴_PASS 也只有離線證據 ✓。
五個 kind 目前誠實標為未接線:`reply`、`post`、`mail`、`delete`、`money` ✓
(清單的來源是 `PLAN-v3.md` 的 M1-c 那段 ✓:它们一律回 `precondition:` ✓ 並說「NOT been
sent ✓」✓ 這裡只抄不另立來源 ✓)。

## 11. 這個工作環境的陷阱(改檔與量測)

- **轉義會被吞 ✓**:透過這個管道寫 `\\n`/`\\b`/`\\uXXXX` ✓ 可能落地成真實換行 ✓ backspace ✓
  或錯字 ✓(本輪實測:`\b` 變成一個 backspace 字元 ✓ 讓正則永遠比不中 ✓;`\u2014` 變 mojibake ✓;
  `\u7df2` 寫成「粉緲園 ✓」)。**用真字元 ✓;需要反斜線就用 `chr(92)` ✓;比對前用 `repr()` ✓。**
- **一個編輯寫一次檔 ✓**:同一批多筆編輯 ✓ 若後面某筆 assert 失敗 ✓ 前面的就會被丟掉 ✓。
- **`sed -i` 會弄壞含 CJK 的檔案 ✓**(本輪實測把一行變成 `s    "scout.py": ...`)✓ 改檔一律用 Python ✓。
- **Python 3.14 ✓:`ast.Constant.s` 已移除 ✓** 只剩 `.value` ✓。
- **Windows + SQLite**:測試用 pytest 的 `tmp_path` ✓ 別用 `tempfile.TemporaryDirectory()` ✓
  (連線還開著時清理會 `PermissionError: [WinError 32]`)✓。
- **顯示截斷不等於內容截斷 ✓**:`head`/`cut`/`[:N]` 會讓人以為少了模組或 key ✓ 要用完整計數、
  `find`、目錄清單、import 探測確認 ✓。
- **別信記住的 API 名字 ✓**:`packs.active_id()` 不是 `packs.platform_id()` ✓、
  `describe()` 的計數欄是 `stale_count`(整數 ✓)不是清單 ✓、`cross_status()` 根本沒有
  `stale` 這個 key ✓。全部先用探測確認 ✓。
- **docstring/註解裡的計數會爛 ✓**:能量就量 ✓;要講 doctor 檢查數就講清是**哪種部署**的 ✓。

## 12. 歷史上「綠了其實是錯的」四次(今天的)

1. 共用帳本把計數欄叫 `stale` ✓ 我照記憶寫 `len(rec["stale"])` ✓ 掛在整數上 ✓——
   改名 `stale_count` ✓ 並在 docstring 寫下這件事 ✓。
2. `doctor` 的守門只朝一個方向看 ✓:已還的債留著 ✓ 就變成下一次犯規的通行證 ✓。
3. 我宣稱「改乾淨」兩次都錯 ✓ 都是**加長掃描線**抓到 ✓(漏了 prompt 第二句的「貼文 ✓」、
   藏在下文深處的「只輸出留言本身 ✓」)。
4. `test_a_clean_file_never_quotes_one_voice...` 第一版**空過 ✓**(`help_lines` 取到迴圈
   最後一檔的值 ✓),而同檔另一條測試紅了 ✓ 才讓它露餡 ✓;同一段還藏著 `\b` 變 backspace ✓
   的正則 ✓。另外我把 `out.append(...)` 整段刪成註解 ✓ 被 `test_verbs` 抓到 ✓。

結論給下一個人:**綠要問它是靠什麼綠的 ✓。紅的測試比我對「改好了 ✓」的感覺可靠 ✓。**
