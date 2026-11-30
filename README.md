# social-core — 平台中立核心 + 三段式平台 pack（开發中）

把 `D:/fb-tools-2`（fb2 v2.0.0）与 `D:/ptt-skill`（PTT skill 0.1.0）拆成
**一個確定性核心**加 **N 個平台 pack**。每個平台只負責三件事:
**① 抓內容 → ② 用 work order 準備回覆(大脑在工具外面)→ ③ 透過排程佇列傳回平台**。

已註冊的 pack(`[platform] id` 的三個備選項):`facebook`(providers 已在 pack 裡)、
`fake`(測試骨架,自報旋鈕與 byte 上限)、`ptt`（**M1-a pack、M1-b 兩個 read provider、M1-c push 寫入端、PTT 部署範例配置、PTT 部署巡邏/讀取已跑通 CLI（發送未證）**:文法、
口音、`[ptt]` 旋鈕、big5 byte 上限、命名空間原子、`pace_class` 全部由它宣告;
讀取端與 push 寫入端都已接 ✓,核心也聽得懂 `ptt` 這個口音 ✓;
未證的只有**實機發送** ✓(要帳號 + 同出口 IP 的手動 2FA ✓,見 `docs/DEFERRED-NEXT-ROUND.md` 的 D7 ✓)

- 實作契約:`docs/PLAN-v3.md`（decision-complete;範圍外的東西在
  `docs/DEFERRED-NEXT-ROUND.md`）
- 繼承下來的行為契約:`docs/PROTOCOL.md`（fb2 的 8 步一輪、28 動詞、rc 0/1/2/5）；本核心其後長出 `status-all` 與 `ledger`（M3-b 兩半 ✓），所以今天是 30 個 ✓——那個 28 是繼承下來的那一組 ✓ 不是現在的數 ✓,兩件事分開寫 ✓免得讀者以為契約被改 ✓
- 接手文件:`docs/HANDOVER.md`（現在在哪、怎麼驗證、哪些法律不能碰、下一刀切哪裡）
- 舊的兩顆樹(`D:/fb-tools-2`、`D:/ptt-skill`)依計畫**凍結不改**,只当參考。

## 目前進度（`python -c "import soc.platforms as p; print(p.MILESTONES['M0.1'])"`）
| 里程碑 | 內容 | 狀態 |
|---|---|---|
| M0.1 | fb2 引擎搬進 `soc/core`、providers 進 packs、import/entry-points 改路徑 | **完成**（59/59 連兩跑全綠；全樹 byte-compile 通過；`soc.core doctor` 離線可跑、rc=1 與舊樹同因:未部署）|
| M0.2 | 縫隙:per-kind 額度、跨午夜視窗、`container_key()` 外化、gate 三檔、`CoreResult`+dialect、config 命名空間 | **部分完成**:① per-kind 額度 + 平台總量、② 跨午夜視窗 + `out_of_window_action`、③ 容器文法整包搬到 pack(`soc/core/packs.py` + `[platform] id`)、④ 閘門 `tier|hold|block` + 原子註冊表(`soc/core/atoms.py`,平台規則改由 pack 宣告)、⑤ 一套內部答案 `CoreResult` + 原因詞表 + **一张 rc 對照表**決定三種口音(`soc/core/result.py`、`soc/core/dialect.py`;pack 自報 `voice`,`--dialect`/`$SOC_DIALECT`/`[output] dialect`/script 覆寫;用法錯誤不再借 argparse 的 2;順帶把 config 的 `raise SystemExit` 改成載入時點名欄位的 `ConfigError`、補齊 `[limits]` 數字的載入時驗證、以及 `allowed()`/`config show` 兩份各自為政的清單)已做;⑥ pack 自己的旋鈕(`knobs()`,section 就是 pack id;`[fake] min_push_gap_s` 之類的東西部過同一套 `explain`/`set`/`show`/驗證/consent/`doctor`/`status`,核心不必認識平台名;載入時法則順帶抓到 ④ 寫在模組層、引擎從沒讀過的 `text_limits()`)已做;⑦ 節奏驗收改可重現(`Pacer` 可注入 `now_fn`/`sampler`/`rng`;統計斷言搬到 n=20,000 的 `tests/test_pacing_distribution.py`;驗收改問 pacer 自己那把鐘,`round(advance=…)` 讓排程鐘前進而不是花壁鐘等;順帶抓到**生產蟲**:`00:00-23:59` 的 `_in_range` 用嚴格 `<`,害每天最後一分钟是關的、工作被無聲推到明天)已做。細節見 `docs/PLAN-v3.md` |
| M1 | PTT pack(抓取 → triage/gen → PyPtt 寫入 + 回讀驗證) | **抓取與 push 發布完成**(M1-a pack 骨架 + M1-b 抓取 + M1-c push 寫入、回讀驗證、`[write]` 綁定詞去平台化):PTT pack 已註冊(`[platform] id` 的備選項現在是 `facebook`/`fake`/`ptt`),由它自己帶進容器文法(3,15 個 samples 全過不動點法則,外站 host 回「不能放的地方」)、PTT 口音(5)、七顆 `[ptt]` 旋鈕(6,前四顆 guarded,數字全抄自凍結的 `D:/ptt-skill`)、big5 byte 上限(4:push/comment 42、default 20000)與 7 顆 `ptt.*` 原子(PTT 部署上共 18 顆 = core 11 + pack 7,6 顆能答 `block`),以及 `pace_class()`(9 種動作,發文 `immediate`,irreversible 一律 `hold`)--**`pace_class` 與 `[ptt]` 的數字目前是「宣告、尚未被核心 consumption」**;核心的唯一改變是 `packs.OPTIONAL_CALLABLES` 多一行通用的 `"pace_class"`,`soc/core/` 沒學任何平台名。抓取(ingest)與發布(PyPtt writers + 回讀)、PTT 的動詞、實機寫入與 2FA 未做(抓取已由 M1-b 兩刀做完:離線 `ptt_file` 把 PTT 形状的行寫成事件、線上 `ptt` 走 PyPtt 並把失敗翻譯成核心已有的詞——`rate_limited`/`network`/`needs_credentials`/`needs_human`/`out_of_scope`/`precondition`;兩個 reader 共用同一份 mapping,共 23 條檢查);取樣與計數見 `docs/PLAN-v3.md` 的 M1 段與 `docs/KNOWN-FLAKINESS.md`,可測邊界見 `docs/PTT-API.md` |
| M2 | Facebook pack（providers/scope/notables/consent/persona） | **部分完成**(盤點更正 ✓providers 與 scope/notables/refusals 早就在 ✓M2 欠的其實是 pack 那側四件事 ✓;pack doctor checks ✓已落地 ✓——檢查行改由 pack 自報 ✓核心不再 import 任何平台模組 ✓PTT 部署不再被問 Facebook 的選擇器 ✓) |
| M3 | 共用層(identities、consent 索引、跨平台當日軟上限) | **部分完成**(M3-a:身份登記 + consent 索引 + 跨部署當日總量已讀得到 ✓;M3-b:兩個跨部署動詞都已實作 ✓——`status-all`(三個口音各只印一份 JSON ✓、讀別的部署時唯讀 ✓、讀不到是一個原因不是一個零 ✓)與 `ledger`(帳本自己的過期與孤兒同意看得見 ✓、花費仍只在部署那邊 ✓)✓;軟上限的**執行**已落地 ✓(超過共享當日總量時 ✓新的 AI 自主發送被停成需要人 ✓人已批准的仍可走 ✓但仍受平台自己的硬上限管 ✓停下的那筆**不扣當日預算** ✓)✓;`doctor` 的帳本檢查項也補上了 ✓(共用記錄本身讀不讀得到 ✓`$SOC_SOFT_CAP` 是什麼狀態 ✓)——**M3 到這裡收齊 ✓**✓剩下的只有實機 PTT 寫入仍卡 D7 ✓那不在 M3 範圍內 ✓) |
| M4 | `mastodon` 骨架 pack 用 conformance 證明「新增平台不動核心」 | 待做 |
| M5 | SKILL.md 與文件 | 待做 |

## 跑測試
```bash
python -m pytest -q            # 246 項離線檢查(59 項自 fb2 原封搬來 + M0.2 的分層額度/視窗、pack 容器法、閘門三檔、結果語音三口音、pack 旋鈕、節奏分布與可重現排程 + M1-a 的 PTT pack:容器文法與口音、七顆 `[ptt]` 旋鈕與 consent、big5 byte 上限與命名空間原子、`pace_class` 的載入時驗證,以及節奏尺改成「對照同一跑的空白輪」後的那組取樣控制、M1-b 的離線/線上讀取器與共用映射、M1-c 的 push 寫入端與「 landed / cannot tell / not there 」三口回答、把 `[read]/[write]` 可綁的名字交給 pack、M1-d 的 PTT 部署範例與透過真的 CLI 跑的整輪巡邏 + M1-d B 段把 pack 的上限與間隔底接進發送時鐘(哪個數生效 ✓ 留了出處 ✓) + M3-a 的共享帳本(身份登記、consent 索引、跨部署當日總量) ✓ + M3-b 的 `status-all`(三個口音各只印一份 JSON ✓、讀別的部署絕不寫別的部署 ✓、讀不到就是一個原因不是一個零 ✓) + M3-b 下 `ledger`(帳本自己的過期 ✓ 孤兒同意 ✓ 讀不到的記錄是原因 ✓) + M3-c 的共享軟上限執行(未批准的發送被**鄰居**的當日總量停成需要人 ✓人已批准的仍要過平台自己的硬上限 ✓停下的那筆不扣預算 ✓三種口音的離開碼各自跑過 ✓) + M3-c 尾段 `doctor` 的兩項機器級檢查(共用記錄在不在與開不開是分開的事 ✓軟上限是設了、超過、打錯還是讀不到 ✓門檻來自 `ledger` 自己 ✓不在 doctor 裡重發一次 ✓ + M2 首刀 pack 自報檢查行(選擇器那行歸 Facebook pack 問 ✓PTT 部署不再被問 ✓宣告得難用只紅一條 ✓)第二刀連 prompt 大聲說出的名詞也交給 pack ✓(PTT 不再被告知「粉絲團/社團 ✓」或「留言紀律 ✓」✓不宣告就拿通用詞 ✓不會被獎賞成預設平台的詞 ✓;第三刀把 `login` 與 `x-probe` 也交給 pack ✓(`packs.tool_verbs ✓`)✓核心最後一筆平台 import 清空 ✓ `CORE_IMPORT_ALLOW = {} ✓`✓PTT 部署打 `fb2 login` 不再被開一台 Chromium 去登 Facebook ✓;第四刀前半讓核心建议你打什麼指令時改用你正在聽的口音 ✓(`%PROG% ✓` 在列印時才展開 ✓;PTT ✓ 部署不再被叫去跑 `fb2 persona use ✓` ✓ 10 次 ✓)))
python -m soc.core doctor --json   # 免安裝、離線:缺什麼列什麼(含可執行順序的 punch list)
pip install -e .                   # 装完出現三個指令:`fb2`(Facebook 口音)、`ptt`(PTT 的 envelope)、`soc`(中立形状,給跨平台工具讀)
                                   # 注意:user install 的 Scripts 目錄常常不在 PATH 上(pip 會警告),
                                   # 那時就用全路徑叫它,或把它加進 PATH;測試裡的 shim 守則兩處都會找
SOC_PACING_DEBUG=1 python -m pytest -q -s tests/test_acceptance.py::test_send_gaps_are_uneven_and_nothing_blocks
```

> `gap_audit_cv > 0.5` 這條是 **inherit 的擲硬幣**(舊樹 n=8 過 4/8、
> 新樹 n=8 過 7/8,取值區間幾乎重疊)。④ 之後 n=12 過 7/12,同機同鐘點另用乾淨
> worktree 測 ③ 的基線 n=12 過 11/12——差異在這點樣本裡還不能當結論(兩邊失败值都
> 卡在 0.44~0.49),但方向與 ④ 新增的工作一致:每次 answer/approve 現在多問平台兩次,
> 輪次內的變慢會讓抽樣間隔看起來較均勻。教學與 M0.2 的改法見 `docs/KNOWN-FLAKINESS.md`;
> **不要**為了變綠去放寬門檻。

## 隔離模型（已定,勿動）
每平台 `state/<platform>/`(自己的 DB / queue / 節奏 / gate 規則 / 同意紀錄)
＋ `state/shared/`(identity 登記、同意索引、當日跨平台發送總量=軟上限)。
跨平台總量是「第二個 `Budget` 實例指向共用 DB」,不是新抽象。
