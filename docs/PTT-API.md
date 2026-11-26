# PTT-API — what the installed PyPtt can actually do (M1-a inventory)

Inventory of the **installed** PyPtt, written for M1-c, whose push path is now built (the other kinds still wait on a login or a chosen ReplyTo), not a
paraphrase of the upstream README. Everything below was read out of the package
that `pip` put on this box, and every claim carries a `file:line`.

- Distribution: `PyPtt` **2.3.19** (`PyPtt/__init__.py:1`), author CodingMan
  (`__init__.py:2-3`). Pinned by `pyproject.toml` (`[project.optional-dependencies]
  ptt = ["PyPtt==2.3.19"]`) and by the frozen reference skill
  (`D:/ptt-skill/skills/ptt/assets/config.example.json:41` `"pinned_pyppt":
  "PyPtt==2.3.19"`).
- Import name is **`PyPtt`** (capital P). `import pyptt` and `from pyptt import
  …` both fail; there is no lowercase module.
- Root read for this document:
  `C:/Users/1696/AppData/Roaming/Python/Python314/site-packages/PyPtt/`
  (36 modules, ~9.4k lines; `PTT.py` 1229, `_api_util.py` 795,
  `connect_core.py` 612, `screens.py` 652, `exceptions.py` 303).
- The sources are UTF-8 with Chinese comments; on this box a plain read in
  cp950 shows mojibake, so every quote here came from
  `PYTHONUTF8=1 python` decoding with `utf-8-sig` first.

## 1. How an instance is built, and what it needs

`PyPtt.PTT` is **not a class**: it is the module `PyPtt/PTT.py`, which is why
`dir(PyPtt.PTT)` shows `connect_core`, `config`, `exceptions`, `i18n`,
`lib_util`, `log`, `data_type` (its imported sub-modules) and
`PyPtt.models` does not exist. The class to build is `PyPtt.API`
(`PyPtt/PTT.py:41`), re-exported at the package root (`__init__.py:5`).
Everything else the package exports is data (`data_type`, `exceptions`) or a
`Service` wrapper for running it as an HTTP server (`__init__.py:9`,
`service.py`).

```python
import PyPtt
bot = PyPtt.API(**kwargs)          # PTT.py:42 — keyword-only, no positional args
bot.login(ptt_id="…", ptt_pw="…")  # PTT.py:220
```

Constructor keywords, with the default the code actually applies:

| kwarg | default | line | note |
|---|---|---|---|
| `log_level` | `log.INFO` | `PTT.py:89` | a `SingleLog` level; anything else is `TypeError` (`:91`) |
| `logger_callback` | `None` | `PTT.py:93` | lets a host capture PyPtt's own log lines |
| `language` | `data_type.Language.MANDARIN` (`'zh_TW'`) | `PTT.py:96`, `data_type.py:8-10` | `en_US` is the only other locale (`i18n.py:8-11`); the messages PyPtt *matches against the site* are Chinese either way (see §4) |
| `host` | `data_type.HOST.PTT1` | `PTT.py:117,134` | `PTT1`/`PTT2`/`LOCALHOST` (`data_type.py:144-151`) |
| `port` | `23` | `PTT.py:137-141` | range-checked `1..65534` (`check_value.py:18-31`) |
| `connect_mode` | `ConnectMode.WEBSOCKETS` | `PTT.py:143-148` | `TELNET` is refused outright on PTT1/PTT2 (`PTT.py:147`) |
| `verify_ssl` | `True` | `PTT.py:150-152` | `ssl_config.py` explains why the handshake fails behind some middleboxes |
| `screen_timeout` / `screen_long_timeout` / `screen_post_timeout` | `3.0` / `10.0` / `60.0` | `PTT.py:118-132`, `config.py:10-19` | how long a screen may stay unrecognised before PyPtt gives up |
| `screen_height` | `24` | `PTT.py:154-157` | range `24..254` — the width/alignment maths in §3 depends on it |
| `check_update` | `False` | `PTT.py:200-214` | `True` fetches `raw.githubusercontent.com` (`lib_util.py:101`), i.e. it touches the network at construction |

**What it does *not* need: a config file.** PyPtt 2.x has no `config.json`, no
`~/.pyptrc`, nothing on disk: `PyPtt/config.py:5-47` is a *class of defaults*
(`retry_wait_time`, `screen_*`, `language`, `log_level`,
`kick_other_session`, `host`, `connect_mode`, `port`, `screen_height`,
`verify_ssl`, `logger_callback`), all of which the constructor overwrites. So a
deployment that wants its knobs in a file is the core's job (`[ptt]`, M1-a) —
not PyPtt's. The reference repo's `config.json`
(`D:/ptt-skill/skills/ptt/assets/config.example.json`) is the **skill's** file,
not PyPtt's, and its `ptt` block is a faithful map onto the keywords above
(`host`, `port`, `connect_mode`, `verify_ssl`, `kick_other_session`,
`screen_timeout`, `screen_post_timeout`, `local_ws_url`).

- **id / password.** Not constructor keywords. Credentials enter only through
  `login(ptt_id, ptt_pw, kick_other_session=False)` (`PTT.py:220`), which stores
  them on the instance (`_api_loginout.py:75-76`): the id is truncated to 12
  characters and stripped (`_api_loginout.py:70`), the password is stripped but
  deliberately **not** truncated (`_api_loginout.py:71-73`, because pttbbs
  #112/bcrypt accepts 72 while old PTT ignored everything past 8). The
  reference keeps them in the environment (`config.example.json:26-29`
  `account.default = {"id_env": "PTT_ID", "password_env": "PTT_PW"}`), which is
  what `docs/PTT-API.md`'s "never in argv" rule in the frozen skill requires.
  `api.ptt_id` is readable after login and PyPtt **uses its length** when it
  computes the push-line budget (§3), so the credential is not just an access
  key — it changes what fits.
- **2FA.** `login()` cannot answer a second factor. The only handling in the
  whole package is a screen target `'兩階段'` that raises
  `TwoFactorAuthRequired` and stops (`_api_loginout.py:101`, with the ordering
  note at `:100` that it must precede the catch-all `'任意鍵'` or it never
  fires). There is no `totp`, `otp`, `passcode` or `sms` argument, keyword, or
  screen handler anywhere in the package (grep over all 36 modules). So an
  account with two-factor login enabled can be *detected* by PyPtt and nothing
  else: a human must clear it interactively, exactly as the frozen skill's
  failure playbook says (`SKILL.md`: "a human must log in once by hand from the
  same egress IP (and answer the 2FA prompt)").
- **`api.base_uri` does not exist in 2.3.19.** `base_uri` is a 1.x (HTTP web
  layer) attribute; grep for the literal `base_uri` across the installed package
  returns **no hits**. 2.x talks the BBS terminal protocol over WebSocket, and
  the URL pair comes from `connect_core.API._websocket_endpoint()`
  (`connect_core.py:182-195`): PTT1 → `wss://ws.ptt.cc/bbs` + origin
  `https://term.ptt.cc`; PTT2 → `wss://ws.ptt2.cc/bbs` + `https://term.ptt2.cc`;
  `LOCALHOST` → `ws://localhost:<port or 48763>/bbs` (`connect_core.py:189-194`,
  the imagePTT container); anything else → `wss://<host>`. The wire encoding is
  fixed at `big5uao` (`connect_core.py:159`). The trailing-slash bug that
  motivated the current form is recorded in place (`connect_core.py:183-184`).
  The **only** place a `www.ptt.cc` article URL appears in the API surface is
  `get_aid_from_url(url)` (`PTT.py:1094`, `lru_cache`d at `:1093`), which parses
  `(board, aid)` out of it with the regex at `lib_util.py:51`
  (`https://www.ptt.cc/bbs/[-.\w]+/M.[\d]+.A[.\w]*.html`) and raises
  `ParameterError('wrong parameter url must be www.ptt.cc post url')`
  (`lib_util.py:54`) otherwise. That is the pack's job in this repo
  (`soc/platforms/ptt/__init__.py::container_key/permalink_ids`), and it is why
  the pack — not the core — owns the URL grammar (M0.2 ③).
- Construction opens no socket: `connect_core.API(self)` (`PTT.py:159`) only
  builds the object, its queue and an SSL context (`connect_core.py:159-167`).
  The network starts at `login()` (`_api_loginout.py:78`).

## 2. Read verbs

`get_time` works before login; everything below **that is not marked
otherwise requires login**, and PyPtt says so by raising `RequireLogin`
(e.g. `_api_get_post.py:30`, `_api_get_board_info.py:21`, `_api_post.py:141`),
plus `UnregisteredUser` when the account is still a pending registration
(`_api_post.py:143-144`, `_api_comment.py:124-125`, `_api_mail.py:31`).

| verb | line | shape |
|---|---|---|
| `get_time()` | `PTT.py:285` | `-> str`, the site's clock (useful as the authority for "did my push land yet") |
| `get_newest_index(index_type, board=None, search_type=None, search_condition=None, search_list=None)` | `PTT.py:377` | `-> int`; `NewIndex.BOARD`/`MAIL` (`data_type.py:135-142`). The cache in front of it is a 2-second `TimedDict` (`PTT.py:168`, `data_type.py:229-267`) |
| `get_post(board, aid=None, index=None, search_type=None, search_condition=None, search_list=None, query=False)` | `PTT.py:308` | `-> Dict`, keyed by `PostField` (`data_type.py:79-99`: `board, aid, index, author, date, title, content, money, url, ip, comments, post_status, list_date, has_control_code, pass_format_check, location, push_number, is_lock, full_content, is_unconfirmed`). `aid` **xor** `index`: passing both is `ParameterError` (`_api_get_post.py:55`), passing neither is `ParameterError('post_aid and post_index cannot be None at the same time')` (`_api_get_post.py:113`). Retries twice on `UnknownError`/`NoSuchBoard` (`_api_get_post.py:72-91`) and returns the JSON round-trip (`:93-94`) |
| `get_post_list(board, limit=20, offset=0)` | `PTT.py:1195` | `-> list[dict]` of the same `PostField` rows. Newest page walk, no search |
| `get_bottom_post_list(board)` | `PTT.py:1115` | `-> List[str]`, the 业问/bottom list |
| `get_board_info(board, get_post_types=False)` | `PTT.py:912` | `-> Dict`, the board's own rules. Keys at `_api_get_board_info.py:301-324`: `board, online_user, mandarin_des, moderators, open_status, into_top_ten_when_hide, can_non_board_members_post, can_reply_post, self_del_post, can_comment_post, can_boo_post, can_fast_push, min_interval_between_comments, is_comment_record_ip, is_comment_aligned, can_moderators_del_illegal_content, does_tran_post_auto_recorded_and_require_post_permissions, is_cool_mode, is_require18, require_login_time, require_illegal_post, post_kind_list`. The interval is parsed at `_api_get_board_info.py:153,200-206` (0 when the board prints nothing) and `can_fast_push` at `:151,193-196`. **Ambiguity to be honest about:** the returned dict always carries `post_kind_list` (`:323`), but the parser that fills it is gated on `get_post_types` (`PTT.py:912`), and the two source branches (`:151`/`:193`) disagree in how they detect the flags, so *whether `post_kind_list` is populated when `get_post_types=False` is not decidable from the source*. M1-c must call `get_board_info(board, get_post_types=True)` and treat an empty list as "unknown", never as "this board has no categories" — that is why the pack's prefix atom answers `hold` rather than `allow` when the list is missing |
| `get_all_boards()` | `PTT.py:647` | `-> List[str]` |
| `get_favourite_boards()` | `PTT.py:819` | `-> List[dict]`, `FavouriteBoardField` (`data_type.py:179-183`) |
| `get_user(user_id)` | `PTT.py:536` | `-> Dict`, `UserField` (`data_type.py:48-62`, incl. `money`, `login_count`, `account_verified`, `mail`) — this is where the login-count gate the reference cares about is readable |
| `search_user(ptt_id, min_page=None, max_page=None)` | `PTT.py:881` | `-> List[str]` |
| `get_mail(index, search_type=None, search_condition=None, search_list=None)` | `PTT.py:943` | `-> Dict`, `MailField` (`data_type.py:185-193`) |
| `get_waterball(post_action=KEEP)` | `PTT.py:1028` | `-> List[Dict]`, `WaterballField` |

**Comments are not a separate verb.** There is no `get_comments`:
`get_post` parses the 推/噓/→ block itself and puts the list in
`PostField.comments`, each row a `CommentField` dict
(`type, author, content, ip, time`) built at `_api_get_post.py:436-442` from
lines that start with `推 ` / `噓 ` / `→ ` (`:396-403`). For M1-c that is a
design constraint, not a detail: **one read gets the article and its pushes**,
so a read-back verification (`require_read_back`) costs one `get_post`, and that
is exactly what M1-c's writer does. What it compares is still the sent text, not
`PostField.push_number`: the comment rows' key names have never been read by this
box (`get_post` needs a login, D7), so `publish.py::_find_text` scans any string
value of a comment row instead of keying on one guessed name — a narrower match
today would report "not there" every single time and turn every send into a
human's job. Narrowing to these prefixes and to `push_number` is a live-box job;
the looseness is a decision with its reason written in the code, not an
oversight.

`PostField.is_lock` (`data_type.py:97`) is what the site reports for a closed
article, and the write path turns the same situation into `CantResponse`
(`_api_reply_post.py:83-84,90`), so a locked thread is detectable before the
attempt *if* the reader kept the field.

## 3. Write verbs

All of them raise `RequireLogin` first (`_api_post.py:141`,
`_api_comment.py:128`, `_api_reply_post.py:17`, `_api_give_money.py:15`,
`_api_mail.py:29`, `_api_del_post.py:156`, `_api_bucket.py:25`) and
`UnregisteredUser` next (`:143-144` etc.). None of them returns a receipt:
they either finish or raise, which is why the reference's
"commit then read back" rule is load-bearing (`autonomy.example.json:78`
`require_read_back_verification: true`).

| verb | line | what it is |
|---|---|---|
| `comment(board, comment_type, content, aid=None, index=0)` | `PTT.py:495` | 推 / 噓 / →. `comment_type` is `data_type.CommentType.PUSH` / `BOO` / `ARROW` (`data_type.py:42-45`). There is **no separate vote/arrow/like verb** — the arrow (`→`) is `CommentType.ARROW`, and 推 and 噓 differ only by that enum. `aid` xor `index` (`_api_comment.py:144-147`) |
| `reply_post(reply_to, board, content, sign_file=0, aid=None, index=0, backup=True)` | `PTT.py:673` | 回文 (quote reply). `reply_to` ∈ `ReplyTo.BOARD` (`F`) / `MAIL` (`M`) / `BOARD_MAIL` (`B`) (`data_type.py:34-39`, `_api_reply_post.py:67-77`), sent after `r` (`:64`). A board that refuses replies, or a closed-and-marked article, raises `CantResponse` (`:83-84`, `:90`) |
| `post(board, title_index, title, content, sign_file=0, anonymous=False, display_id=None)` | `PTT.py:445` | 發文. `title_index` is the *category row number* the editor offers, `title` the text after it. `display_id` requires `anonymous=True` and must not start with `-` (`_api_post.py:121-129`) |
| `del_post(board, aid=None, index=0, reason=None, bad_post_type=None, bad_post_reason=None)` | `PTT.py:1145` | 刪除. Exactly one of `reason` / `bad_post_type` (`_api_del_post.py:82-141`); `BadPostType.AD`/`BAD_LANGUAGE`/`PERSONAL_ATTACK`/`OTHER` (`data_type.py:166-176`); a `bad_post_reason` longer than 50 bytes is refused (`PTT.py:1171`), and a moderator delete that PTT did not record raises `BadPostNotRecorded` (`_api_del_post.py:375`) |
| `mail(ptt_id, title, content, sign_file=0, backup=True)` | `PTT.py:611` | 寄站內信. **Its own limit: title ≤ 58 bytes** (`_api_mail.py:46`). A full target mailbox surfaces as `MailboxFull` only via `api.is_mailbox_full`, which login sets (`_api_loginout.py:64,148,151`, `_api_mail.py:345-347`) |
| `give_money(ptt_id, money, red_bag_title=None, red_bag_content=None)` | `PTT.py:569` | 轉 P 幣 / 紅包 — irreversible and it moves a balance |
| `set_board_title(board, new_title)` | `PTT.py:716` | moderator-only |
| `set_signature_file(content)` | `PTT.py:749` | |
| `mark_post(mark_type, board, aid=None, index=0, search_type=0, search_condition=None)` | `PTT.py:781` | `MarkType S/D/DELETE_D/M/UNCONFIRMED` (`data_type.py:153-163`) |
| `bucket(board, bucket_days, reason, ptt_id)` | `PTT.py:845` | moderator ban; `bucket_days` int in `1..max` (`_api_bucket.py:37`), and an already-banned user raises `UserHasPreviouslyBeenBanned` (`_api_bucket.py:62-65`) |
| `change_pw(new_password)` | `PTT.py:1062` | needs a contact mail first (`_api_change_pw.py:27`) |
| `fast_post_step0(board, title, content, post_type)` / `fast_post_step1(sign_file)` | `PTT.py:1225`, `:1228` | a two-step 發文 with no return value between them — split-state, so a crash between the two leaves the site in an editor. Untested by the reference; M1-c should not use it |
| `login` / `logout` | `PTT.py:220`, `:263` | `login` calls `logout` first if already logged in (`_api_loginout.py:55-57`) |

**The push byte budget is computed, not constant** — this is the single most
important line for M1-a's `text_limits`. `_api_comment.py:157-174` derives
`max_push_length` from the *board's* flags and the *length of our own id*:

| board records IP | board aligned (`is_comment_aligned`) | budget |
|---|---|---|
| yes | yes | **32** bytes (`_api_comment.py:163`) |
| yes | no | `43 - len(api.ptt_id)` (`:166`) |
| no | yes | **46** bytes (`:171`) |
| no | no | `58 - len(api.ptt_id)` (`:174`) |

…measured as `len(text.encode('big5uao', 'replace'))` (`:183`). And above that
budget PyPtt does **not** refuse: it walks the text down to the longest fitting
prefix and *splits the rest into further pushes* (`:176-201`). One intent can
therefore become two or three irreversible pushes, which is precisely what the
reference policy was written to prevent
(`autonomy.example.json:84` `max_push_bytes: 42`, and
`SKILL.md`: "Title ≤ **44 Big5 bytes**, 推/噓/→ text ≤ **42 Big5 bytes**";
`_byte_notes` explains that 42 is the number that survives the narrowest
plausible board). `post` is the one place PyPtt *does* refuse:
`title.encode('big5uao')` over 44 bytes raises
`ParameterError('title must not exceed 44 bytes')`, and `_api_post.py:152-155`
spells out why it is 44 and not 45 (`DISP_TTLEN=46` minus the byte
`vkey_purge()` eats). An unencodable character is refused for the title with
`ParameterError('title contains a character that cannot be encoded in Big5: …')`
(`_api_post.py:156-160`) but silently replaced with `big5uao` `'replace'` for a
push (`:183`) — the asymmetry the pack's `big5_unencodable` atom exists to
close. The board's own minimum gap between pushes is
`min_interval_between_comments` (`_api_get_board_info.py:314`); PyPtt's own
response to being told "too fast" is `NoFastComment`
(`_api_comment.py:50-52`) caught, logged and retried **once after `sleep(5.2)`**
inside a loop of two (`_api_comment.py:207-214`) — one retry, then the push is
simply gone.

## 4. Exceptions, and which kind of failure each one is

`PyPtt/exceptions.py`, all rooted at `class Error(Exception)`
(`exceptions.py:5`). Everything is importable as `PyPtt.<Name>`
(`__init__.py:7`). Messages come from `lang_zh_TW.py` / `lang_en_US.py` through
`i18n.init` (`i18n.py:28-56`), so the *text* depends on the `language`
constructor keyword while the *class* does not — and M1-c did branch on the
class, never on the sentence: the tables in
`soc/platforms/ptt/providers/__init__.py` classify by `type(e).__name__`, for the
reader and the writer alike (the lesson ⑥ already recorded for a "spelling that
meant the opposite"). The keyword/class split itself is untouched by the push
path, whose login passes only `ptt_id`/`ptt_pw`; it stays open for `post` and
`mail`, which do take sign-file and anonymous keywords.

**Needs login / credential state (never a retry; the site is fine, we are not):**

| class | line | raised where |
|---|---|---|
| `RequireLogin` | `:17` | `_api_get_post.py:30`, `_api_get_board_info.py:21`, `_api_post.py:141`, `_api_comment.py:128`, `_api_reply_post.py:17`, `_api_mail.py:29,145,308`, `_api_give_money.py:15`, `_api_del_post.py:156`, `_api_bucket.py:25` |
| `LoginError` | `:33` | `_api_loginout.py:171` |
| `TwoFactorAuthRequired` | `:43` (subclass of `LoginError`) | `_api_loginout.py:101` — see §1: detection only, no way to answer it |
| `WrongIDorPassword` | `:145` | `_api_loginout.py:88-89` |
| `WrongPassword` | `:153` | (login path) |
| `UnregisteredUser` | `:129` | every write verb, e.g. `_api_post.py:143` |
| `SetContactMailFirst` | `:274` | `_api_change_pw.py:27` |
| `ResetYourContactEmail` | `:282` | `_api_loginout.py:96` |
| `UserHasPreviouslyBeenBanned` | `:240` | `_api_bucket.py:65` |
| `NoMoney` | `:91` | `give_money` when the balance cannot cover it |
| `MailboxFull` | `:248` | `_api_mail.py:347`, driven by `api.is_mailbox_full` |

**Rate-limited / load-shed / session-thrash (retryable only with waiting, and
several should stop the run):**

| class | line | meaning |
|---|---|---|
| `LoginTooOften` | `:161` | PTT's `登入太頻繁`. Note that login answers it with a bare space (`_api_loginout.py:90`) rather than raising, so this class is raised only by the paths that treat it as a screen; the *site* counts at most one login per day, which is why the reference says "stop writing, do not retry" (`autonomy.example.json:88-96` `escalate_on_error`) |
| `UseTooManyResources` | `:169` | the site's `資源使用量過大` load-shed. Registered as a target on **every** screen walk (`connect_core.py:163-164,457-458`) and raised at `:281,384,425,446` |
| `NoFastComment` | `:51` | the board's minimum push interval (`no_fast_comment`); `_api_comment.py:50-52`, and the 5.2 s single retry at `:207-214` |
| `ConnectionClosed` | `:121` | transport shed: `connect_core.py:360,385,486,579`, `_api_util.py:105,542,637,668,690,733,741` |
| `ConnectError` | `:209` | could not connect at all (`connect_core.py:265`) |
| `MultiThreadOperated` | `:137` | another session of the same account is live (`_api_util.py:772`); PTT is single-session, and `kick_other_session` (`PTT.py:220`, `_api_loginout.py:59-62,98`) decides whether we kick it |

**Content or permission rejected by the site (a retry of the same text is a
wasted attempt — material M1-c has partly handled at the wire, and which still
waits to become gate `block`/`hold` checks):**

| class | line | meaning |
|---|---|---|
| `NoPermission` | `:25` | the board/account may not do this: `_api_comment.py:54`, `_api_get_board_info.py:270`, `_api_post.py:38,88,189`, `_api_del_post.py:245,357` |
| `CantComment` | `:185` | `_api_comment.py:56` — this article will not take a push at all |
| `CantResponse` | `:193` | `_api_reply_post.py:84,90` — 已結案並標記, or a `BRD_NOREPLY` board |
| `NoSuchBoard` | `:99` | `_api_get_board_info.py:51,59,65,108,114`, `_api_util.py:675,743` |
| `NoSuchPost` | `:217` | the aid/index is gone (deleted, or the id was wrong) |
| `NoSuchUser` | `:59`, `NoSuchMail` `:67`, `NoSearchResult` `:256` | nothing there — PTT answers a typo and a deletion the same way, which the frozen skill's playbook records as `not_found` rc 1 |
| `NeedModeratorPermission` | `:201` | `_api_util.py:793` |
| `BadPostNotRecorded` | `:298` | `_api_del_post.py:375` — the moderator delete PTT did not record; the delete still happened |
| `CanNotUseSearchPostCode` | `:228`, `HostNotSupport` `:177`, `OnlySecureConnection` `:266` | this host/build will not do that call |
| `UnknownError` | `:9` | the parser gave up: `_api_comment.py:64`, `_api_post.py:36,54,86,186,226`, `_api_get_post.py:210`, `_api_util.py:107,141`, `_api_reply_post.py:111`, `_api_del_post.py:377`. This is **PTT's HTML/screen moving**, not a refusal, and it is the failure the reference's `selftest --record` exists for |

**Programming errors (our bug, not the site's):** `ParameterError` (`:290`) —
raised by argument checks throughout (`check_value.py:25,31,37,43,51-64`,
`_api_comment.py:38,141,144,147`, `_api_post.py:121-165`, `_api_get_post.py:52,
55,62,113`) — and bare `TypeError` from `check_value.check_type`
(`check_value.py:9-15`). A `ParameterError` on a title/push is *not* a site
refusal; it is our validator firing before the wire, which is exactly where the
pack's own limits want to be.

## 5. What can be tested offline, and what cannot

This box has **no PTT account** (no `PTT_ID`/`PTT_PW`, and 2FA would need a
human at a prompt anyway), so everything below the line in the second table is
recorded, not executed — and the live-write case stays open in
`docs/DEFERRED-NEXT-ROUND.md` exactly as it was before this document.

Offline, today, in this repo:

| can be checked here | how |
|---|---|
| the pack's container grammar, knobs, text limits, gate atoms, pace classes | `tests/test_ptt_pack.py`, the pack registered in-process by its spec string (`soc.platforms.ptt:Pack`), which also runs ④'s shadowed-hook law against the real manifest |
| the Big5 physics | `big5`/`big5uao` are in every CPython; `atoms._bytes_per_wide_char('big5')` answers 2, so a byte limit is measurable and `block` is a real answer here (`atoms.limits_report()` → `measurable_here`) |
| the API surface itself | `import PyPtt` + `inspect.signature(PyPtt.API.comment)` needs no network: construction opens no socket (§1) |
| PyPtt's own refusals | `ParameterError('title must not exceed 44 bytes')` fires before any I/O (`_api_post.py:161`), so a writer's pre-check can be compared against it offline |

| needs an account (+ 2FA a human must clear by hand) | verb |
|---|---|
| anything at all past construction | `login()` starts the socket (`_api_loginout.py:78`) |
| board rules, newest index, article list/content, comments, user, mail | `get_board_info`, `get_newest_index`, `get_post`, `get_post_list`, `get_user`, `get_mail` all raise `RequireLogin` first (§2) |
| 推/噓/→, 發文, 回文, 刪除, 站內信, P 幣 | `comment`, `post`, `reply_post`, `del_post`, `mail`, `give_money` (§3) |
| read-back verification, the 42-byte split behaviour on a real narrow board, `min_interval_between_comments` for a real board, `NoFastComment`, `UseTooManyResources`, `TwoFactorAuthRequired` | all site-shaped; none reproducible without a session |

Two obligations from this inventory are now met; one half of a third is not.
**Branch on exception classes, not on i18n text** (§4): the tables in
`soc/platforms/ptt/providers/__init__.py` classify by `type(e).__name__`, and the
reader and the writer share that one classification. **Never assume a push of
over 42 bytes is one push** (§3): enforced upstream of the writer, because the
pack's byte atom answers `block` and an over-limit draft never reaches
`publish.py` — the writer says so in its own docstring instead of re-deriving a
budget that is the pack's to own. What is still open is the middle of that
promise: the site answers listed below (a board's minimum interval, a locked
thread) become reason words at the wire — `rate_limited:`, `needs_human:` — and
are not yet gate checks run before the draft is queued. A table of site answers is
not a policy until something reads it before the wire. Both obligations are still
encoded as pack knobs/atoms in `soc/platforms/ptt/__init__.py` so the engine can
hold the draft before it
costs an attempt.
