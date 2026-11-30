# PTT-API：這台機器上的 PyPtt 能做什麼

這是對**已安裝**的 PyPtt 2.3.19 的盤點，不是上游 README 的改寫。
每條結論都有 `檔案:行號`。它的用途是讓 PTT pack 的決定有證據，
而不是讓人猜「也許可以」。

- Distribution：`PyPtt` 2.3.19（`PyPtt/__init__.py:1`）；import 名稱是
  大寫 `P`，`import pyptt` 會失敗。
- 根目錄：`C:/Users/1696/AppData/Roaming/Python/Python314/site-packages/PyPtt/`
  （36 個模組；`PTT.py` 1229 行、`_api_util.py` 795、
  `connect_core.py` 612、`screens.py` 652、`exceptions.py` 303）。
- 原始碼是 UTF-8；Windows 主控台用 cp950 讀會亂碼，所以引用都用
  `PYTHONUTF8=1` + `utf-8-sig` 解碼。

## 1. 怎麼建立實例，需要什麼

`PyPtt.PTT` 不是 class，是模組；要建立的是 `PyPtt.API`
（`PTT.py:41`），從 package root re-export（`__init__.py:5`）。

```python
import PyPtt
api = PyPtt.API(host=..., connect_mode=...)   # 關鍵字限定，無位置參數
api.login(ptt_id="...", ptt_pw="...")          # PTT.py:220
```

重要預設：`language='zh_TW'`、host `PTT1`、port 23、
`connect_mode=WEBSOCKETS`（PTT1/PTT2 直接拒 TELNET）、
`verify_ssl=True`、`screen_height=24`、`check_update=False`。
`True` 會在**建立時**打 GitHub，所以預設是關的。

PyPtt 2.x **沒有設定檔**：`config.py` 只是一堆 class 預設，
建構子會全部覆寫。部署要讓旋鈕進檔案，是這個 repo 的 `[ptt]` 的
工作，不是 PyPtt 的。

帳號密碼不是建構子參數，只能從 `login()` 進：
id 截到 12 字、password 只 strip 不截；`api.ptt_id` 的長度會影響
推文可用位元組（第 3 節）。本 repo 只把環境變數的**名字**寫進
`[providers.ptt.secret_env]`。

**2FA 無法由程式回答。** 整個 package 只有一個 `'兩階段'` 的
screen target，它拋 `TwoFactorAuthRequired` 然後停
（`_api_loginout.py:101`）；沒有 totp / otp / passcode / sms 任何
參數。必須由人從同一個出口 IP 手動完成一次，詳見
`docs/DEFERRED-NEXT-ROUND.md` D7。

`api.base_uri` 在 2.3.19 **不存在**（那是 1.x 的 HTTP web 層）。
WebSocket endpoint 由 `connect_core._websocket_endpoint()` 決定：
PTT1 → `wss://ws.ptt.cc/bbs`、PTT2 → `wss://ws.ptt2.cc/bbs`、
LOCALHOST → `ws://localhost:<port or 48763>/bbs`；wire encoding
固定 `big5uao`。建構子不開 socket，網路從 `login()` 才開始。

## 2. 讀取動詞

`get_time()` 不用登入；下面其他都要登入，否則拋 `RequireLogin`。
尚未註冊完成的帳號另外拋 `UnregisteredUser`。

| 動詞 | 位置 | 回什麼 |
|---|---|---|
| `get_time()` | `PTT.py:285` | 站台時間字串 |
| `get_newest_index(...)` | `PTT.py:377` | int；前面有 2 秒 `TimedDict` cache |
| `get_post(board, aid=None, index=None, ...)` | `PTT.py:308` | dict，key 是 `PostField`；`aid` xor `index`，兩個都給或都不給都是 `ParameterError` |
| `get_post_list(board, limit=20, offset=0)` | `PTT.py:1195` | `PostField` rows |
| `get_bottom_post_list(board)` | `PTT.py:1115` | 業問／bottom list |
| `get_board_info(board, get_post_types=False)` | `PTT.py:912` | 板規；**`post_kind_list` 只有在 `get_post_types=True` 時保證填入** |
| `get_all_boards()` / `get_favourite_boards()` | `PTT.py:647` / `:819` | 板名／我的最愛 |
| `get_user(user_id)` | `PTT.py:536` | `UserField`，含 `money`、`login_count`、`account_verified` |
| `search_user` / `get_mail` / `get_waterball` | `PTT.py:881` / `:943` / `:1028` | 搜尋、信件、水球 |

**留言不是獨立動詞。** 沒有 `get_comments`；`get_post` 自己解析
推／噓／→，放進 `PostField.comments`，每列是
`{type, author, content, ip, time}`（`_api_get_post.py:396-442`）。
所以「回讀驗證」只要一次 `get_post`，不需要第二次 API 呼叫。
`publish.py::_find_text` 刻意掃 comment row 裡**任何**字串值，
不猜某個 key 名字——那些 key 還沒在真机器上讀過（D7）；
猜錯會讓每一則都回報「不在」，把所有送出變成人的工作。

`PostField.is_lock` 是站台回報的結案狀態；write path 把同一種情況
變成 `CantResponse`，所以若 reader 保留這個欄位，可以在送出前看出來。

## 3. 寫入動詞

全部先拋 `RequireLogin`，再拋 `UnregisteredUser`。**沒有一個會回收據**：
要嘛成功要嘛拋錯，所以「commit 後回讀」是必要規則。

| 動詞 | 位置 | 是什麼 |
|---|---|---|
| `comment(board, comment_type, content, aid=None, index=0)` | `PTT.py:495` | 推／噓／→；三種都是同一個原語，`CommentType.PUSH/BOO/ARROW`，沒有分開的 vote/like |
| `reply_post(reply_to, board, content, ...)` | `PTT.py:673` | 回文；`ReplyTo.BOARD/MAIL/BOARD_MAIL` |
| `post(board, title_index, title, content, ...)` | `PTT.py:445` | 發文；`title_index` 是登入後才拿得到的板類別編號 |
| `del_post(...)` | `PTT.py:1145` | 刪除；`reason` 與 `bad_post_type` 二選一 |
| `mail(ptt_id, title, content, ...)` | `PTT.py:611` | 站內信；標題上限 58 bytes |
| `give_money(...)` | `PTT.py:569` | P 幣／紅包，不可逆且動到餘額 |
| `set_board_title`、`mark_post`、`bucket`、`change_pw` | `PTT.py:716` 等 | 板主或帳號管理 |
| `fast_post_step0/1` | `PTT.py:1225`/`:1228` | 兩段式發文，中間 crashed 會把站台留在編輯器；**不要用** |

**推文長度是算出來的，不是常數。** `_api_comment.py:157-174`
依板上的 flag 與我們自己的 id 長度推 `max_push_length`：

| 板記錄 IP | 板對齊 | 預算 |
|---|---|---|
| 是 | 是 | 32 bytes |
| 是 | 否 | `43 - len(api.ptt_id)` |
| 否 | 是 | 46 bytes |
| 否 | 否 | `58 - len(api.ptt_id)` |

用 `len(text.encode('big5uao','replace'))` 量（`:183`）。超過時
PyPtt **不會拒絕**：它會把文字切到最長可容納的前綴，剩下的拆成
更多則推文（`:176-201`）。一則意圖因此可能變成兩三則不可逆的
推文——這正是 pack 的 42-byte atom 要在上線前擋下的東西。
`post` 是唯一會拒的：標題超過 44 bytes 拋 `ParameterError`。
不可編碼字元在標題會被拒、在推文會被悄悄替換，這個不對稱由
`big5_unencodable` atom 補。

板自己的最小推文間隔是 `min_interval_between_comments`。被站台
回 `NoFastComment` 時，PyPtt 自己在 `_api_comment.py:207-214`
睡 5.2 s 重試一次；**一次之後就放棄**。這是站台規則，不是偏好，
所以 pack 的 `pace_class` 只抬高等待，不縮短它。

## 4. 例外：每一種是什麼失敗

全部在 `PyPtt/exceptions.py`，根類別是 `Error(Exception)`（`exceptions.py:5`），
都能從 package root import。**本 repo 依 class 名字分類，不依 i18n 訊息**
（`soc/platforms/ptt/providers/__init__.py` 的 reader 與 writer 共用
同一張表）；訊息會隨 `language` 參數變，class 不會。

需要登入／憑證狀態（重試沒有用，站台沒問題，是我們沒準備好）：

| class | 行 | 意義 |
|---|---|---|
| `RequireLogin` | `:17` | 所有需要 session 的讀寫 |
| `LoginError` / `WrongIDorPassword` / `WrongPassword` | `:33` / `:145` / `:153` | 登入失敗 |
| `TwoFactorAuthRequired` | `:43` | 只偵測，見第 1 節 |
| `UnregisteredUser` | `:129` | 註冊尚未通過 |
| `MailboxFull` / `NoMoney` / `SetContactMailFirst` | `:248` / `:91` / `:274` | 信箱滿、餘額不足、未設聯絡信箱 |

限流／負載／session 互踢（有些要等，有些要直接停）：

| class | 行 | 意義 |
|---|---|---|
| `LoginTooOften` | `:161` | 登入太頻繁；站台一天只算一次登入，**不要重試** |
| `UseTooManyResources` | `:169` | 站台負載調節 |
| `NoFastComment` | `:51` | 板的推文間隔；PyPtt 只重試一次 |
| `ConnectionClosed` / `ConnectError` | `:121` / `:209` | transport 問題 |
| `MultiThreadOperated` | `:137` | 同帳號已有第二個 session；PTT 是單作業 |

內容或權限被站台拒絕（重送同一段文字只是浪費 attempt）：

| class | 行 | 意義 |
|---|---|---|
| `NoPermission` / `NeedModeratorPermission` | `:25` / `:201` | 沒有權限 |
| `CantComment` / `CantResponse` | `:185` / `:193` | 這篇不能推／不能回 |
| `NoSuchBoard` / `NoSuchPost` / `NoSuchUser` / `NoSuchMail` | `:99` / `:217` / `:59` / `:67` | 找不到 |
| `BadPostNotRecorded` | `:298` | 板主刪除已發生但 PTT 沒記錄 |
| `UnknownError` | `:9` | parser 放棄通常是**站台改版**，不是拒絕 |

程式錯誤（是我們自己的 bug，不是站台的）：`ParameterError`（`:290`）由
argument check 拋出，包括標題／推文的本地 validator；
`check_type` 拋裸 `TypeError`。`ParameterError` 在上線前就把文字
擋下來，正是 pack 的上限想要的位置。

## 5. 這裡能測什麼，不能測什麼

這台機器**沒有 PTT 帳號**，所以下列「需要登入」的事全部是記錄，
不是執行過。

| 離線可驗 | 方法 |
|---|---|
| pack 的容器文法、旋鈕、文字上限、atoms、pace classes | `tests/test_ptt_pack.py`，用 entry point 同一個 spec in-process 註冊 |
| Big5 物理 | `big5` / `big5uao` 在所有 CPython 裡；byte 上限可以真的被量 |
| API 表面 | `import PyPtt` + `inspect.signature` 不開 socket |
| 本地拒絕 | `ParameterError('title must not exceed 44 bytes')` 在任何 I/O 前發生 |

| 需要帳號（＋人手的 2FA） | 動作 |
|---|---|
| 任何超過建構子的操作 | `login()` 才開 socket |
| 板規、最新索引、文章、留言、使用者、信件 | `get_board_info` / `get_newest_index` / `get_post` / `get_user` / `get_mail` |
| 推／噓／→、發文、回文、刪除、站內信、P 幣 | `comment` / `post` / `reply_post` / `del_post` / `mail` / `give_money` |
| 回讀驗證、窄板的 42-byte 切分行為、`NoFastComment`、`TwoFactorAuthRequired` | 全部是站台形狀，沒有 session 就重現不了 |

本 repo 已經履行兩條義務：**依 class 不依訊息**、
**不假設 42 bytes 以上仍是一則推文**（上限在上線前變成 `block`）。
仍缺的是把站台回應（`min_interval_between_comments`、結案的文章）
從 wire 的 reason words 變成送出前的 gate 檢查——一張站台回應表
還不是政策，除非有東西在送出前讀它。
