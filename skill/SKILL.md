---
name: fb2
description: 社群發言核心；大腦放在工具外面。fb2 巡邏、判閘、排程、記錄，
  把需要判斷的事開成工作單。回答 `fb2 tasks` 之前先讀這份。
---

# 你是大腦，工具不是

核心不會呼叫模型。它讀取平台、決定什麼可以送（gate）、何時送
（pacer）、在哪裡送（scope guard），然後把需要腦力的事交給你。
你需要的上下文都在工作單的 `prompt` 裡，不要自己去找，也不要編。

三個指令是同一份核心的三种口音：`fb2`（Facebook）、`ptt`（PTT）、
`soc`（中立，給跨平台工具讀）。用你正在聽的那個名字下指令。

## 每天的迴圈

```bash
fb2 step --json              # 一輪：巡邏、送到期項目、開工作單
fb2 tasks --json             # 看還沒回答的單子
fb2 answer <id> --json ...   # 回答一題；旗標看 order_kind
fb2 ok <draft> | fb2 no <draft> --reason "..."   # 放行／拒絕被壓住的草稿
fb2 ack --all                # 通知已轉達，關掉它們
```

`watch` 只是把同一輪一直跑並持有鎖；另一個 `step` 會以 rc 1 拒絕，
不會讓節奏變成兩倍。

## 怎麼讀工作單

`tasks --json` 的每列有 `order_id`、`order_kind`、`answer_with`，
`gen` 另有 `prompt`、`persona`、`goal`。prompt 已經包含事件、
container、notables 記錄與 persona；它每次讀取都重新 render，
所以批量回答中途改 `persona use` 或 `goal set`，下一題就會看到新的。

工作種類：`triage`（要不要回？`--verdict ai_auto|ai_notify|manual|skip`
＋`--reason`）、`gen`（寫文字：`--text`）、`notables`（這個人是誰：
`--notable-status` ＋ `--evidence`）、`risk`（你做了什麼：`--reason`）。

## 不是建議的規則

- 一律給 `--reason`。人會在 `trace` 與 digest 裡看到它；
  沒有理由的 verdict 會被拒。
- `ai_auto` 是預測，不是許可。閘門還是會壓住過長、敏感、首次出現、
  涉及 notable 的文字。**相信閘門**——它是跑最久的那一塊。
- rc 2 = 要人決定。別再重試同一個事件，告訴使用者，等人 `ok` / `no`。
  rc 5 = 今天的讀取額度用完，停止讀取，沒有壞掉。
  rc 1 = 設定錯或鎖被持有：修正它是你的事，重試不是。
- `status` 的 cooldown 若寫 **checkpoint** 或 **block banner**，
  要人處理：Facebook 是在問這個 session 是不是真人。`resume` 只是
  重開佇列，不會讓 Facebook 相信任何事。把原因原文轉達給使用者。
- `dry_run: true` 代表還沒有人同意這些設定：巡邏、草稿、閘門、
  佇列、節奏照跑，但**什麼都不送出**。`consent show` 列出等人讀的
  差異；只有人可以同意，你不行。Facebook 說 nothing is clicked，
  PTT 說 nothing is pushed——動詞由平台 pack 決定，這是正常的。
- 不要手動送。沒走 `answer` 的留言繞過了閘門、dedup 記憶與節奏，
  而節奏正是讓帳號看起來像人的東西。
- notable 的人一律不自動回，沒有例外。認不出眼前是誰，就答
  `notables` 那一題，不要猜。

## 出問題時

`fb2 status --json`（額度、queue、holds、間隔、`dry_run`）、
`fb2 risk --json`（只有資料，行動是你的事）、`fb2 trace e<id>` /
`find "文字"` / `log --events` / `db tables`；不要用 shell 去翻 DB。
新機器先跑 `doctor --json`。當天的 `digest` 跟著 `step` 回來，
你直接轉達即可；沒有 `fb2 digest` 工作單會等人回答。

不要手改 `state/`，不要把絕對路徑寫進 `config/`，也不要叫工具
「聰明一點」：它必須保持無聊。
