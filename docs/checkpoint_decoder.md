# Checkpoint / block 解讀表

這份是 Facebook 的風控研究筆記（研究 §5、§7），用來**判斷擋住你的是哪一層**。
Facebook 的強制執行像是「分數越過一個會移動的門檻」，而且常常是事後回溯的：
如果同一類症狀同時出現在一群帳號上，問題多半在網路層，不在你身上。

工具這邊的偵測集中在 Facebook pack 的 browser provider
（`soc/platforms/facebook/browser/driver/session.py` 的 `guard_page()`）。
如果線上顯示的文字跟下表不同，要改的是那裡的判斷，不是降低上限。
`doctor --online` 與 `x-probe` 是用量測來找這種漂移。

| 症狀 | 觸發的層 | 該怎麼做 |
|---|---|---|
| 要求證件照片 | 身分分群（重複／假帳號） | 通常對該帳號是終局；同一份證件跨帳號提交會永久把它們連在一起 |
| SMS / email 確認 | 登入異常（新裝置／地點／IP） | 可回復；若環境沒變卻一直出現，懷疑代理不穩 |
| 「確認你的身分」＋朋友照片題 | 軟驗證檢查 | 新帳號常過不了；代表要慢慢養 |
| 暫時不能留言／發訊息／發文（「你動作太快」） | 行為速度 | 減速、等它過去，然後用更低的速率恢復 |
| 廣告帳號停用但個人 profile 還在 | 付款／Business Manager 關聯 | 檢查共用卡片、pixel、粉絲頁 |
| 全新帳號立刻被 ban | 註冊篩選 | 已被標記：IP 段、電話歷史、email 網域、已知指紋 |
| 留言「看到的比較少」／被隱藏／排名低 | 協同假互動或 spam 分類器 | 減量、增加具體性、停止模板句 |
| 觸及／變現默默消失 | spam 打擊 | 砍 hashtag 牆、不相關說明、重複媒體 |
| API `368` deemed abusive | 反濫用頻率 | 立刻降速（daemon：1 小時 cooldown） |
| API `459` session invalid / checkpointed | checkpoint | needs_human：先解 checkpoint 再繼續 |
| API `506` duplicate post | 重複內容 | needs_human：改寫，絕不原樣重送 |
| API `613` sub `1996` | 請求量不一致 | 穩定請求型態（daemon：30 分鐘 cooldown） |
| API `80001` / `80006` / `613` / `4` / `17` / `32` | 被限速 | 停止呼叫、讀 usage headers、批次化 |
| API `283` missing permission | App 權限 | needs_human：補權限 / PPCA |
| API `190` invalid token | token 過期 | needs_human：更新 token |

## 養號時程（研究 §5：Meta 把偵測集中在註冊前後）

| 期間 | 做 | 不要做 |
|---|---|---|
| 第 1–3 天 | 登入、瀏覽、滑動；每天兩次短 session | 改 profile、加好友、加社團、發文 |
| 第 4–7 天 | 慢慢補完 profile；幾個好友；幾個反應 | 商業行為 |
| 第 2 週 | 加入 2–3 個社團；偶爾留言；也許發一篇 | 任何批量操作 |
| 第 3 週起 | 開始真正用途，慢慢提高 | — |
