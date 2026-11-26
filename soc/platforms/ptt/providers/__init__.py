"""PTT providers (M1-b read, M1-c write): one session, one failure language.

    file_import.py  ptt_file — offline rows in PTT's own shape (the suite's
                    reader, and the one that proves the ingest mapping)
    live.py         ptt      — PyPtt for reads, imported inside the call,
                    never at module import (it is an optional extra)
    publish.py      ptt      — PyPtt for writes, same session, plus the
                    read-back that decides whether a send may be retried

The row mapping is the pack's business: PTT's own keys (`board`, `aid`, `date`,
`content`, `type`, `ip`) are unknown to `soc/core/providers/rowmap.py`, and the
container is the pack's grammar, not Facebook's prefixes. See `file_import.py`
for what that means per row.

The failure language is the other half, and it lives here on purpose. Each
provider used to carry its own `except` ladder; the two ladders were on their
way to drifting apart, and the one that forgets an exception class ends up
raising a bare traceback out of a round that was supposed to survive it. So
the tables below are the only classification, and a direction label
(`_direction`) is the only thing that changes the wording — which matters
because "read.push" in an answer is how an agent ends up retrying the wrong
half of a session.

`PttSession` is also where credentials are resolved. `Ctx` (see
`soc/core/providers/base.py:61`) is handed to providers *instead of* the Config
object, "they must not reach into app config" — so a provider reads operator
settings from `ctx.opts` (`[providers.<name>]`), never from `[ptt]`. The pack's
own `[ptt]` knobs stay on the core side, and where a provider default matches a
knob default a test keeps the two from drifting.
"""

from soc.core.providers.base import ProviderError, ReadUnavailable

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


class PttSession:
    """Credentials, one PyPtt call wrapper, and the board name a container
    stands for — shared by `ptt`'s reader and writer.

    A writer that copies this block instead of using it drifts the first time
    one of the tables gains a class, and the drift shows up as a bare
    traceback in whichever half forgot.
    """

    _direction = "read"                    # the writer sets "write"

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
            if key not in self.allowed():
                raise ProviderError(
                    f"[providers.{ctx.name}] unknown key {key!r} "
                    f"(this provider takes: {', '.join(self.allowed())})")

    @classmethod
    def allowed(cls):
        return ("secret_env",)

    # ------------------------------------------------------------- session
    def _pyptt(self):
        if self._mod is None:
            try:
                import PyPtt
            except ImportError as e:
                raise ProviderError(
                    f"precondition: the PTT {self._direction} provider needs "
                    'PyPtt, which is an optional extra here — install it with '
                    '`pip install \'social-core[ptt]\'`. This deployment bound '
                    f"a {self._direction} purpose to `{self.ctx.name}`, so on "
                    "this box it is not optional.") from e
            self._mod = PyPtt
        return self._mod

    def _api(self):
        if self._api_obj is not None:
            return self._api_obj
        mod = self._pyptt()
        declared = sorted((self.ctx.secrets or {}).keys())
        if not declared:
            raise ProviderError(
                f"needs_credentials: [providers.{self.ctx.name}] declares no "
                "`secret_env`, so there is nothing to log in with — name the "
                "environment variables to read, e.g. secret_env = "
                "{ptt_id = \"SOC_PTT_ID\", ptt_pw = \"SOC_PTT_PW\"}. PTT "
                "credentials never live in config.toml.")
        missing = sorted(k for k, v in (self.ctx.secrets or {}).items()
                         if not v)
        if missing:
            raise ProviderError(
                f"needs_credentials: {self._direction}:{self.ctx.name} is "
                f"missing {', '.join(missing)}; a human has to supply them "
                "(they come from the environment, and doctor lists them by "
                "name rather than crashing the round)")
        creds = self.ctx.secrets
        api = mod.API()
        self._call("login", lambda: api.login(
            ptt_id=creds.get("ptt_id", ""), ptt_pw=creds.get("ptt_pw", "")))
        self._api_obj = api
        return api

    def _call(self, what, fn):
        """One PyPtt call, its failures translated.

        `what` names the operation ("feed", "push"), and `_direction` says
        which half of the session it belongs to, so the answer reads
        "read.feed" or "write.push" and nothing else.
        """
        mod = self._pyptt()          # not dead code: this is where the lazy
        # import happens, so a box without the extra gets a ProviderError that
        # names the install command instead of an ImportError mid-round.
        label = f"{self._direction}.{what}"
        try:
            return fn()
        except Exception as e:
            cls = type(e).__name__
            if cls in TRANSIENT:
                raise ReadUnavailable(
                    f"{TRANSIENT[cls]}: PTT answered {cls} to {label}; "
                    "this attempt stops here instead of hammering the site — "
                    "the next one comes back on its own, and the wait "
                    "belongs to the pacing, not to a sleep here"
                ) from e
            if cls in NEEDS_CREDENTIALS:
                raise ProviderError(
                    f"needs_credentials: PTT refused {label} with {cls}; the "
                    "session this deployment logs in with has to be fixed by "
                    "a human (`ptt login`)") from e
            if cls in NEEDS_HUMAN:
                raise ProviderError(
                    f"needs_human: PTT refused {label} with {cls}: {e}; this "
                    "account needs a person — two-factor, a contact e-mail "
                    "step, a ban, a mailbox or another live session cannot be "
                    "answered by the tool, and it will not prompt") from e
            if cls in BOARD_MISSING:
                raise ProviderError(
                    f"out_of_scope: PTT has no such board for {label}: {e}; "
                    "the scope names a place that does not exist here") from e
            ver = getattr(mod, "__version__", "version unknown")
            raise ProviderError(
                f"{cls}: PTT {label} failed: {e} — nobody knows yet what this "
                f"answer means, so it is reported rather than guessed at "
                f"(PyPtt {ver})") from e

    # ---------------------------------------------------------------- board
    def _board(self, target):
        """The board to act on, out of the container key the core hands over."""
        key = str(getattr(target, "container", "") or "")
        if key.startswith("board/"):
            return key.split("/", 1)[1]
        name = str(getattr(target, "name", "") or "").strip()
        if name:
            return name
        hint = key or getattr(target, "url", "") or "(nothing)"
        raise ProviderError(
            f"out_of_scope: the PTT {self._direction} provider was asked to "
            f"name a board for a container it cannot resolve ({hint}); scope a "
            "board, e.g. `scope add gossiping`")
