# 已知會擲硬幣的驗收( inherit 自舊 fb2,不是本輪造成的)

## 事實
`tests/test_acceptance.py::test_send_gaps_are_uneven_and_nothing_blocks` 內含一條
宣稱型斷言:`gap_audit_cv > 0.5`(發太快平均 = 机器人文定)。這條**在舊 repo 就會
擲硬幣**,舊 repo 還有兩個 commit 處理過同一件事
(`a14cd88 "pacing acceptance: split the two claims, then the flakiness goes away"`、
`b851e43 "... the pacing scale was a coin flip"`),但臨界跳動仍在。

本輪用取樣判斷,不放寬門檻:

| 樹 | 指令 | n | 過(>0.5) | median | mean | min | max |
|---|---|---|---|---|---|---|---|
| 舊 `D:/fb-tools-2`(fb2 v2.0.0) | `FB2_PACING_DEBUG=1 python -m pytest -q -s "tests/test_acceptance.py::test_send_gaps_are_uneven_and_nothing_blocks"` | 8 | **4/8** | 0.510 | 0.508 | 0.312 | 0.706 |
| 新 `D:/social-core`(M0.1 port) | 同上,`SOC_PACING_DEBUG=1` | 8 | **7/8** | 0.620 | 0.586 | 0.385 | 0.710 |

兩邊取值範圍几乎重疊(舊 0.312-0.706、新 0.385-0.710),per-round 成本也一致
(舊 ≈0.21 s、新 ≈0.18-0.21 s)→ **沒有證據顯示 port 讓節奏變整,也没有證據說它
永遠過**。所以:這不是回歸,是 inherit 的測量缺陷。

## 為什麼會跳
測試設定的 `median_gap_s` 很小(測試用 0.9 s、上一輪甚至 effective 0.05),
而每一轮的**固定開銷(≈0.2 s)與 lognormal 抽樣同一個數量級**。
CV 是拿「實測牆鐘間隔」去算的,於是:
- 一輪要空轉幾次(spins)取決於取樣與排程,20 次發送只產生 ~20 個間隔;
- 樣本小到足以讓 0.5 這條線剛好落在分布中間 → 一半機率翻車。
舊 repo 用「拆成兩條宣稱」減輕了它,但取樣基頭沒換,所以還是會跳。

## 本輪不做(已列入 M0.2)
不在這一輪動斷言的語意,因為 M0.1 的目標是「同驗收、新名字」,
把測量的**基頭**換掉屬於 M0.2 的範圍(`docs/PLAN-v3.md` 的 M0.2 項已加這條):
1. **注入,不要靠牆鐘**:`Scout(..., sleep_fn=time.sleep, rng=None)` 與 queue
   runner 本來就接受 `sleep_fn`/`rng` → 驗收改用手動推進的假鐘與固定 seed,
   讓「pacer 決定要等多久」變成可重現的斷言。
2. **兩條宣稱分開斷言**:①(pacer 行為)佇列在「未到時」不回頭阻塞、會回傳
   `waiting_for`;②(分布形狀)直接對 pacer **抽到的間隔樣本**算 CV,
   而不是對 20 個實測牆鐘差值算 CV。
3. 保留 `SOC_PACING_DEBUG=1` 印數字的能力(舊名 `FB2_PACING_DEBUG`;本輪已把
   變數名與**印出來的標籤**一起改名 —— port 之前標籤跟變數名不一致,印出來會
   騙人说變數叫 FB2_)。

## 現在該怎麼解讀紅燈
跑整份 suite 時若只有這一條紅、且其他全綠 → 先重跑兩次確認,
再用上面的指令看實際 CV:多半是擲硬幣,不是行為壞了。
**但若同時有其他條紅,就要認真查**,不要假設是同一條硬幣。

## 這是 inherit 的,不要以為已修好
舊 repo `fb2-project-report.md` §9 也記過同一件事的另一個面:
`gap_audit_cv` 從 1.2 掉到 0.27 是因為「一轮開始做更多觀測工作」之後,
發送的實際間隔变成了迴圈成本的主導 — 也就是**節奏被工具自己的速度綁架**。
本輪搬完之後 per-round 成本沒變(0.2 s 級),但共用層/平台 pack 變多時
(M1/M3)這件事會再次發生,所以 M0.2 的「注入假鐘」不只是消風,是把宣稱
跟機器速度脫勾。
