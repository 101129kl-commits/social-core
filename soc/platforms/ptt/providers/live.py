"""ptt read provider — a PTT board through PyPtt (M1-b, live half).

Optional extra: PyPtt is imported inside the call, never at module import, so
a box without it still runs every other platform, and the absence arrives as a
deployment finding naming the install command rather than as an ImportError
halfway through a round.

    [read]
    feed = "ptt"; comments = "ptt"

    [providers.ptt]
    secret_env = {ptt_id = "SOC_PTT_ID", ptt_pw = "SOC_PTT_PW"}

Three rules this file exists to keep:

1. **Never sleeps inside a patrol.** A rate limit ends the read and is reported;
   `soc/core/readers.py` owns the pacing (`_pace`) and the daily read budget,
   and those are the places a wait belongs. A provider that sleeps here holds
   the round hostage and spends the read budget standing still.
2. **Never prompts.** `TwoFactorAuthRequired` is a human job — PyPtt's `login`
   has no way to answer 2FA at all (`docs/PTT-API.md` §1), and an interactive
   `input()` inside a scheduled round hangs the tool forever with nobody
   watching.
3. **A failure lands on words the core already has.** `Readers` sorts a failed
   read into four kinds (`budget` / `drift` / `unavailable` / `config`), and a
   provider cannot invent a fifth. So a transient class raises
   `ReadUnavailable` (retry later) and a human/config one raises
   `ProviderError` (doctor material) — and each message starts with the word
   from `soc/core/result.py::REASONS` that means the same thing
   (`rate_limited`, `network`, `needs_credentials`, `needs_human`,
   `out_of_scope`), so operator, agent and envelope all read one vocabulary
   instead of three dialects of the same failure.
"""

from soc.core import packs
from soc.core.providers.base import (ProviderError, ReadUnavailable)
from soc.core.providers.rowmap import to_canonical_many
from soc.platforms.ptt.providers import rows

# Exception classes are read off the PyPtt module by name, never imported at
# module import (they belong to the optional extra). Verified against the
# installed package: the top-level `PyPtt` re-exports them.
TRANSIENT = {
    # PTT's own answers for "not now": retry later, do not hammer.
    "LoginTooOften": "rate_limited",       # 登入太頻繁
    "UseTooManyResources": "rate_limited",  # 資源使用量過大, the site load-shed
    "NoFastComment": "rate_limited",       # the board's minimum push interval
    "ConnectionClosed": "network",         # transport shed
    "ConnectError": "network",             # could not connect at all
}
NEEDS_CREDENTIALS = ("RequireLogin", "WrongIDorPassword", "WrongPassword",
                     "UnregisteredUser")
NEEDS_HUMAN = ("TwoFactorAuthRequired",      # detection only, see the docstring
               "MultiThreadOperated",        # another session of this account
               "SetContactMailFirst", "ResetYourContactEmail",
               "UserHasPreviouslyBeenBanned", "NoMoney", "MailboxFull")
BOARD_MISSING = ("NoSuchBoard",)
ALLOWED = ("secret_env",)


class PttReader:
    """Reads a board through PyPtt. Claims feed and comments only."""

    name = "ptt"

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = dict(ctx.opts or {})
        self.problems = []
        self._mod = None
        self._api_obj = None
        self._pack = None
        for key in list(self.opts):
            if key.startswith("_"):
                continue                 # core plumbing, not operator config
            if key not in ALLOWED:
                raise ProviderError(
                    f"[providers.ptt] unknown key {key!r} (secret_env)")

    def capabilities(self):
        """feed + comments, same as the offline reader: a "who pushed on my
        article" list and a user lookup are logged-in extras this reader has
        not earned the right to claim, and an unclaimed purpose is a loud
        ProviderError rather than a table of rows nobody fetched."""
        return {"feed", "comments"}

    # ------------------------------------------------------------- session
    def _pyptt(self):
        if self._mod is None:
            try:
                import PyPtt
            except ImportError as e:
                raise ProviderError(
                    "precondition: the PTT reader needs PyPtt, which is an "
                    'optional extra here — install it with `pip install '
                    '\'social-core[ptt]\'`. This deployment bound a read '
                    "purpose to `ptt`, so on this box it is not optional.") \
                    from e
            self._mod = PyPtt
        return self._mod

    def _board(self, target):
        """The board to read, out of the container key the core hands over."""
        key = str(getattr(target, "container", "") or "")
        if key.startswith("board/"):
            return key.split("/", 1)[1]
        name = str(getattr(target, "name", "") or "").strip()
        if name:
            return name
        hint = key or getattr(target, "url", "") or "(nothing)"
        raise ProviderError(
            "out_of_scope: the PTT reader was asked to read a container it "
            f"cannot name a board for ({hint}); scope a board, e.g. "
            "`scope add gossiping`")

    def _api(self):
        if self._api_obj is not None:
            return self._api_obj
        mod = self._pyptt()
        declared = sorted((self.ctx.secrets or {}).keys())
        if not declared:
            raise ProviderError(
                "needs_credentials: [providers.ptt] declares no `secret_env`, "
                "so there is nothing to log in with — name the environment "
                "variables to read, e.g. secret_env = "
                "{ptt_id = \"SOC_PTT_ID\", ptt_pw = \"SOC_PTT_PW\"}. PTT "
                "credentials never live in config.toml.")
        missing = sorted(k for k, v in (self.ctx.secrets or {}).items()
                         if not v)
        if missing:
            raise ProviderError(
                f"needs_credentials: read:ptt is missing "
                f"{', '.join(missing)}; a human has to supply them (they come "
                "from the environment, and doctor lists them by name rather "
                "than crashing the round)")
        creds = self.ctx.secrets
        api = mod.API()
        self._call("login", lambda: api.login(
            ptt_id=creds.get("ptt_id", ""), ptt_pw=creds.get("ptt_pw", "")))
        self._api_obj = api
        return api

    def _call(self, what, fn):
        """One PyPtt call, its failures translated.

        The translation is in one place on purpose: a provider that handles
        exceptions differently at each call site drifts, and the one that
        forgets a class ends up raising a bare traceback out of a round that
        was supposed to survive it.
        """
        mod = self._pyptt()          # not dead code: this is where the lazy
        # import happens, so a box without the extra gets a ProviderError that
        # names the install command instead of an ImportError mid-round.
        try:
            return fn()
        except Exception as e:
            cls = type(e).__name__
            if cls in TRANSIENT:
                raise ReadUnavailable(
                    f"{TRANSIENT[cls]}: PTT answered {cls} to read.{what}; "
                    "this round stops here instead of hammering the site — "
                    "the next round comes back on its own, and the wait "
                    "belongs to the reader's pacing, not to a sleep here"
                ) from e
            if cls in NEEDS_CREDENTIALS:
                raise ProviderError(
                    f"needs_credentials: PTT refused read.{what} with {cls}; "
                    "the session this deployment logs in with has to be "
                    "fixed by a human (`ptt login`)") from e
            if cls in NEEDS_HUMAN:
                raise ProviderError(
                    f"needs_human: PTT refused read.{what} with {cls}: {e}; "
                    "this account needs a person — two-factor, a contact "
                    "e-mail step, a ban, a mailbox or another live session "
                    "cannot be answered by the tool, and it will not prompt")\
                    from e
            if cls in BOARD_MISSING:
                raise ProviderError(
                    f"out_of_scope: PTT has no such board for read.{what}: "
                    f"{e}; the scope names a place that does not exist here")\
                    from e
            ver = getattr(mod, "__version__", "version unknown")
            raise ProviderError(
                f"{cls}: PTT read.{what} failed: {e} — nobody knows yet what "
                "this answer means, so it is reported rather than guessed at "
                f"(PyPtt {ver})") from e

    # --------------------------------------------------------------- reads
    def read_feed(self, target, limit=20, cursor=None):
        """One page of a board, paged by offset (PyPtt's own paging).

        Like `ptt_file`, resumable when called again with the cursor it
        returned — and like it, that is the provider's promise, not the
        patrol's, which never passes a cursor at all.
        """
        board = self._board(target)
        api = self._api()
        offset = int(cursor or 0)
        got = self._call(
            "feed", lambda: api.get_post_list(board, limit=int(limit),
                                              offset=offset)) or []
        mapped = []
        for raw in got:
            row, why = rows.map_row(self.pack(), rows.article_row(raw))
            if row is None:
                self.problems.append(f"feed row on {board}: {why}")
                continue
            mapped.append(row)
        out = to_canonical_many(mapped, pack=self.pack(), tz=self.ctx.tz)
        nxt = (str(offset + len(got)) if len(got) >= int(limit) else "")
        return out, nxt

    def read_comments(self, target, limit=40):
        """The pushes under one article: PTT hangs them inside the article
        itself, so the board and aid are copied down onto each one before they
        are mapped (a push dict alone carries no article, and without one it
        could not be placed at all)."""
        board = self._board(target)
        aid = str(getattr(target, "external_id", "") or "").split("|")[0]
        api = self._api()
        post = self._call("comments", lambda: api.get_post(board=board,
                                                           aid=aid or None))
        mapped = []
        for raw in rows.comment_rows(post):
            row, why = rows.map_row(self.pack(), raw)
            if row is None:
                self.problems.append(f"push on {board}/{aid}: {why}")
                continue
            mapped.append(row)
        return to_canonical_many(mapped, pack=self.pack(),
                                 tz=self.ctx.tz)[:limit]

    def read_replies(self, limit=25):
        raise ProviderError(
            "precondition: the `ptt` reader does not claim read.replies yet "
            "(PTT's own list of who pushed on my article needs a logged-in "
            "session walk — M1-c). Bind it to a provider that can.")

    def read_profile(self, target):
        raise ProviderError(
            "precondition: the `ptt` reader does not claim read.profile yet "
            "(a user lookup needs a session — M1-c). Bind it to a provider "
            "that can.")

    # -------------------------------------------------------------- health
    def pack(self):
        """This reader's own pack, never the process-wide active one — the
        same rule and the same reason as `ptt_file`'s: a reader that borrows
        another platform's grammar files rows somewhere they cannot be found
        again, and reads back as a board with nothing in it."""
        if self._pack is None:
            try:
                self._pack = packs.resolve("ptt")
            except Exception as e:
                raise ProviderError(
                    "ptt needs the PTT pack to read a row, and it is not "
                    f"registered here: {e}") from e
        return self._pack

    def health(self, online=False):
        """Credentials and intent, not a live call — unless somebody asks."""
        problems = list(self.problems)
        declared = sorted((self.ctx.secrets or {}).keys())
        if not declared:
            problems.append(
                "needs_credentials: [providers.ptt] declares no secret_env, "
                "so this provider cannot log in and any read would stop at "
                "the first call")
        else:
            missing = sorted(k for k, v in (self.ctx.secrets or {}).items()
                             if not v)
            if missing:
                problems.append(
                    f"needs_credentials: {', '.join(missing)} not set in the "
                    "environment")
        if not online:
            return {"ok": not problems, "problems": problems,
                    "note": "not probed: a live PTT read needs network, and a "
                            "doctor run with online=True is what asks for one"}
        try:
            self._api()
        except (ProviderError, ReadUnavailable) as e:
            problems.append(str(e))
        return {"ok": not problems, "problems": problems}
