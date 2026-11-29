# 本輪明確不做、開發完本輪(M0–M5)之後再處理的事

> 記錄日期:2026-01(本輪開始時)。來源:本輪計畫 `docs/PLAN-v3.md` 的
> 「不在這輪範圍」一段,加上兩份舊報告的既有結論。
> 每項都寫了「做什麼 / 為什麼留 / 什麼時候該做 / 驗收口徑」,
> 目的是讓下一个人不必重新 discover。

## D1 新平台的「完整功能」(本輪 `mastodon` 只當擴充性證明的骨架)
- **本輪做到**:`mastodon` pack 只需證明「新增平台不動核心一行」能通過
  conformance suite(rows 雙參考、`send()` 不 sleep、能力老實申報、
  per-kind caps、視窗行為、dialect+rc 映射、consent 排練、persons 詞表),
  並用 `git diff` 證明 `soc/core/` 沒被動。
- **本輪不做**:完整讀寫、媒體、hashtag 巡迴、限流退避细节、名人查證。
- **啟動條件**:conformance 綠掉之後,若要真的上第二個社群平台,才把
  `mastodon` 從骨架升級;否則維持骨架(它已經買到 90% 的價值:介面不被發明的機會)。
- **驗收**:`ptt`/`facebook` 之外第三個 pack 通過同一組 conformance,且
  `git log` 顯示該平台是「只新增檔案」。

## D2 dashboard
- **為什麼留**:舊 fb2 的教訓是「看板是主介面」→ 人要盯畫面才知道系统在幹嘛。
  新設計的原則:`status` 是表面,dashboard 只是 `status` 的一個 renderer,
  **不給自己一個獨立的 loop**(PROTOCOL §10)。
- **啟動條件**:當 `soc status-all` + `soc digest` 的終端輸出已經不夠看
  (例如平台數 ≥3,或有多個人要批待辦)才做。
- **做法**:`soc serve` 讀各平台 `status --json` 彙整成一個只讀頁面,
  **不得**新增排程器、不得新增第二套狀態。
- **驗收**:關掉頁面後 `step/status/queue` 行為完全不變;頁面掛掉不影響任何發送。

## D3 跨平台集中待辦鏡像
- **這是本輪問卷 Q2 的「選項 4(軟上限 + 跨平台集中待辦鏡像)」,明確沒選**。
  本輪共用層只有:`identities`、`consent_index`、當日跨平台發送總量(軟上限)。
- **本輪的做法已成為檔案 ✓**:`soc status-all` 已實作(M3-b ✓),它正是
  **輪讀輪寫各平台** ✓ 再彙整 — 把每個部署自己的資料庫**唯讀** ✓ 什麼都不往上搬,
  所以沒有第二份待辦資料 ✓ 也就不存在兩處狀態不一致的問題 ✓(`soc ack --all` 那個
  形式從未出現 ✓,`ack` 仍是單一部署的動詞 ✓)。`soc ledger` 也已補上(M3-b 下 ✓):
  帳本自己的過期與孤兒同意從此看得見 ✓。跨部署軟上限的**執行**也已落地 ✓(2026-07-30 ✓ M3-c ✓):超過共享當日總量時 ✓新的 AI 自主發送被停成需要人 ✓人已批准的仍可走 ✓但仍受平台自己的硬上限管 ✓、停下的那筆不扣當日預算 ✓;`doctor` 也已把共用記錄與 `$SOC_SOFT_CAP` 列成檢查項 ✓——**本項的五個動詞與兩個讀面到這裡收齊 ✓**下待做的只有 `doctor` 的帳本檢查項 ✓(同屬 M3-c ✓)
- **啟動條件**:當 agent 或人要同時盯 ≥3 平台的待辦,或開始出現
  「同一件事在 A 平台被批過、在 B 平台又出現」的重複疲勞時。
- **做法**:鏡像寫進共用 DB 的 `inbox` 表,**真相仍在各平台 DB**;
  鏡像必須可丟可重建(`soc inbox rebuild`),每輪 sync 對帳,
  各平台批完(`ok|no|answer`)就消列。
- **驗收**:刪掉 `inbox` 表後 rebuild 的內容等於当场重讀各平台 `pending`。

## D4 fb2 的三項既有債(舊報告附錄 C「被 filter 過的大腦」那輪的結論)
原始結論(出處:舊 `fb2-project-report.md` 附錄 C,讀 `skill/SKILL.md` +
`fb2/flow.py:triage_payload` + `fb2/persona.py:render_gen_prompt` +
`data/presets/gentle_auntie.toml` 之後的判斷;舊報告 §12 也列了同一組):
- 判斷:**hard refusal 便宜、soft refusal 才貴**。拒答會留 `--reason`、會被
  `trace`/digest 抓到、閘門還會壓長稿;但「我是 AI」「建議妳去看醫生」
  「不加錯字的書面語」「把祝福中性化」會照樣發出去,讀起來像新聞稿 —
  那正是人一眼認出機器人、也是受眾一眼認出「不像本人」的地方。
- **C1 `ai_tell` gate atom**:語域沒有閘門。目前「AI 自曝 / 免責句 / 建議就醫 /
  不加錯字後的書面語」會直接發出去(只比對長度與 sensitive words)。
  提議:用現成的 `text_contains` atom 加一條 `[[rule]]`(`gate="hold"`),
  詞表放 `data/ai_tell_words.txt`。→ 本輪把 gate 升為三档後,atom 已是
  registry,C1 只需新增一條規則包,不必再動 `gate.py`。
- **C2 verdict-inflation 的 risk finding**:一個開始拒答的大腦在工具端
  **沒有形狀** — 全部改答 `manual`/`skip` 看起來跟「今天剛好都要人工」一模一樣。
  提議:按 verdict 混合比例出 finding,並直接引用最常見的 `--reason` 當證據。
  三档 gate + 共用 `inbox` 之後更好做(分母從各平台取)。
- **C3 prompt 措辭**:gen/triage prompt 加「你只是提案,決定的人是使用者,
  猜錯不會發送任何東西」;persona taboo 加「不加錯字」這類明確禁令。
  本輪 personas 搬到共用層(`data/presets/` + `state/shared/personas/`)之後,
  C3 是**一次改到所有平台**的編輯,所以更不該在結構還動的這一輪做。
- **驗收(C1)**:一段自評為 `ai_auto` 但含 AI 自曝句的草稿會被 `hold` 並留下
  `rule:ai_tell` 的 `rule_hit`;`fb2 trace` 看得到是哪條規則壓的。
- **驗收(C2)**:連續 15 筆全部 `manual/skip` 時,`risk` 會出一条
  "verdict inflation" 並引用最常見的 reason 原文。

## D5 watchdog(舊報告 §11C 已降級成文件,本輪維持不做)
- **理由**:推薦路線沒有常駐程序可死,加 watchdog 只是多養一個東西。
- **現行警報線(寫進 `docs/deploy-<platform>.md`)**:沒有人在盯 `watch`;
  `status` 裡 `next_patrol_at` 遠超期、且 queue 計數長時間不動,就是警報。
- **啟動條件**:若部署變成「沒有 agent 每輪來收,但期望它自己跑整天」,
  才需要外部警報(那時候也是先寫一條 cron 去 call `status` 並比對,
  而不是在 core 裡長出一個 daemon)。
- **驗收**:`status --json` 有 `round_stall_s` 之類可判讀欄位, cron 一句 `jq` 就能報警。

## D6 FTS5(以及 tomlkit)
- 舊報告 §12.9 原話:沒有 FTS5、沒有 tomlkit;搜尋是全表 scan + `LIKE ESCAPE`
  (有 escape helper),設定覆蓋是 stdlib `tomllib` 分層。「規模不大時這是賺的,
  資料長大了要重新評估。」
- **本輪不做**:`find`/`trace` 保持現行實作;設定仍 `tomllib` + `local.toml` 分層
  (這層分層是 consent 與 `config explain` 的地基,換 tomlkit 要重想 guarded diff)。
- **啟動條件**:`events` 長到數百萬列、且 `fb2 find "text"` 明顯變慢
  (`status` 的 DB 大小/`db tables` 先看)。注意既有行為契約:
  30 天後原始全文會老化(只留 skeleton),所以全文索引的價值有時間窗。
- **驗收**:`db tables` 顯示 FTS 索引體積可接受;`find` 對照 `db sql` 的手工查詢
  結果一致;`db sql` 仍是唯讀門(只能 SELECT/WITH/PRAGMA,單条,拒 `PRAGMA x=y`)。

## D7 PTT 寫入端的實機驗證(計畫裡列在 verification 清單的一項)
本機實測過的事實(本輪開始前):`ptt policy test` 62/62 綠、
`ptt selftest` 69/69 綠(含 live index/article/atom/search),
`doctor` = `read: ok` / `write_network: ok`(`wss://ws.ptt.cc/bbs` 可達)/
`write: needs_credentials`;egress `60.248.51.154`(TW 非雲端 IP)。
**從未跑過的只有:登入、推、發文。**
- **需要**:一個 PTT 帳號(`PTT_ID`/`PTT_PW`,只走 env 或 keychain,不入 repo)
  + 人從同一個 egress IP 手动過一次 2FA。
- **要注意的站方規則**(寫進 pack 的 policy atoms,已在本輪設計內):
  每個板看**累計每日登入次數**(一天最多算一次,150-login 的板要幾個月的每日登入)、
  PTT 是**單工作業**(同帳號第二個 session 會互踢)、
  推/噓/→ **不可撤銷**(作者不能改也不能删)、`two_factor_auth_required`/
  `login_too_often` 時**停止重試**(重試會燒登入額度)。
- **順序(必須照這個順序驗,不要在第一個失敗後 continue)**:
  `ptt doctor`(write 應變 `ok`)→ `ptt whoami Test`(看 login count/認證狀態)→
  `ptt rules Test` → `ptt comment Test --aid … --kind push --body-file msg.txt
  --confidence 0.95`(preview,看 verdict)→ 同條加 `--commit --approved-by`(
  真的發,並**回讀確認 push_count +1**)→ 才輪到 `post/reply/mail/money`。
- **驗收**:回讀驗證必須在同一個命令的輸出裡出現(`verified: true`),
  不能只看「登入成功」;若回讀失敗 → `unverified` → `NeedsHuman`,
  **不得**自動重發(避免雙推)。

---

## D8 本輪順帶記下的兩筆小債(不是沒做完 ✓ 是刻意留到下輪順手處理)

1. `step --json` 在**三種口音都把輪次 dict 攤平印出** ✓ payload 裡沒有 `rc`/`error`/
   `reason_code` ✓,而 `ledger`、`status-all` 在包殼的兩種口音裡會被包 ✓ ——同一個專案裡
   兩種信封 ✓ 已由 `tests/test_soft_cap.py` 釘住實態 ✓(那條斷言寫明「若將來信封統一了 ✓
   這條要重讀 ✓」)。統一屬於 M2 的動詞信封那一項 ✓,本輪沒有在軟上限這刀裡順手改它 ✓。
2. `_second_deployment()` 與 `_spend()` 這兩個測試輔助現在有**三個檔案**在用 ✓
   (`test_status_all.py` ✓ `test_ledger_verb.py` ✓ `test_soft_cap.py` ✓),各留一份複製 ✓。
   `test_status_all.py` 的檔頭註解原本的理由是「恰好兩個檔案用 ✓ 所以不放到共用面上 ✓」——
   第三個使用者出現 ✓ 那個理由自己失效了 ✓ 下輪應上提到 `tests/conftest.py` ✓
   (本輪不动 ✓:那個搬動會碰到三個檔案與它們的斷言 ✓ 與軟上限這刀無關 ✓)。

## D9 口音的尾巴:由 argparse 自己印的文字 ✓、以及「點擊 ✓」這個動詞

M2 第四刀前半把「核心叫你去打什麼指令 ✓」改成跟著語氣走 ✓(`%PROG% ✓` 在列印那一刻展開 ✓)✓
但有兩類文字吃不到這個機制 ✓,都是**出口不是 `dialect.show` ✓**:
1. `--help` 與各動詞的 help ✓:argparse ✓ 自己印 ✓,而 parser 在語氣綁定之前就建好了 ✓ →
   那些字串要從 `build_parser(prog ✓)` 的 `prog` 參數合成 ✓(值已在 `cli.py ✓` 算好 ✓ 與口音同源 ✓)✓
   現況登記在 `tests/test_platform_packs.py` 的 `PROG_DEBT ✓`(11 檔 ✓ 95 句 ✓ 逐檔帶數量與理由 ✓)✓
   其中 `verbs_data.py ✓` 29 句 ✓、`verbs_setup.py ✓` 18 句 ✓ 是大頭 ✓。
2. `knobs.py ✓` 的旋鈕說明 ✓(7 句 ✓):在讀旋鈕表那裡合成 ✓ 也是同一類 ✓。

另外一件事已量到但還沒修 ✓:**動作動詞是平台事實 ✓**。`consent ✓`/`doctor ✓`/`status ✓` 都說
「nothing is **clicked** ✓」✓ 而 PTT ✓ 的發送是 API 推送 ✓ 沒有點擊 ✓;甚至 `PROTOCOL §2b ✓` 的標題
本身也寫著 clicked ✓。這跟 M2 第二刀(名詞 ✓)同一形狀 ✓:動詞也該是 pack 的詞 ✓(facebook ✓ 给
clicked/clicking ✓、PTT ✓ 给 pushed/pushing ✓、不宣告的 pack ✓ 拿 sent/sending ✓ 而不是預設那家 ✓)。

## 附錄:本輪順帶處理掉的兩個小尾巴(所以下輪不必再查)
1. `ptt` 的狀態目錄原本在 `%LOCALAPPDATA%\pi-ptt`,實測只有 `ledger.json` +
   `probe.json`,**沒有 config/autonomy** → `doctor` 報
   `uses_shipped_example: true`,等於 repo 裡的範例檔冒充正式契約。
   本輪改成「部署=一個資料夾」(`state/ptt/`),一個版本期間仍尊重
   `PTT_STATE_DIR`,首次執行自動從 `%LOCALAPPDATA%\pi-ptt` 匯入
   (匯入動作寫進 stdout 的 `warning`)。
2. 舊 `fb-tools-2/state/fb2.db` 實測 **10 張表全部 0 rows**,舊 `D:/fb-tools-2`
   與 `D:/ptt-skill` 依計畫**凍結不改**;`fb2-project-report.md`(717 行,
   舊 repo 裡未進 git 且落后五個 commit)的可用結論已搬進本 repo 的文件,
   舊檔留在原處當歷史紀錄。
