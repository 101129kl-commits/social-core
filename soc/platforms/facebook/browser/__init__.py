"""Browser provider: the personal account (persistent Chromium profile).

The ToS-grey-zone track, and the one that can actually see what a human
sees: group/page feeds, comment threads, the notifications page, profile
lookups — and the writes (comment / reply / group post) with human input
shaping (per-character type delays, Bézier mouse path, off-centre clicks,
scroll before acting). Those input habits live here; WHEN to act is the
core pacer's decision, so `send()` never sleeps.

One identity = one profile directory, kept outside cloud-synced folders;
never a second account in the same profile. Login itself is the one
inherently human step (headed window, possibly a checkpoint), so
`facebook login` is the only setup command that needs hands on the keyboard.
"""

import random
import tomllib
from pathlib import Path
from types import SimpleNamespace

from soc.core import browser_session
from soc.core.providers.base import (Blocked, NeedsHuman, Permanent, ProviderError,
                    ReadUnavailable, RetryLater, SelectorDrift, WriteUnsupported)
from soc.core.util import trunc
from . import selectors_default as SD
from .driver import session as sess
from .driver.browser import BrowserSession
from .driver.selectors import SelectorMissing


def merged_selectors(paths):
    """Shipped defaults, overridden by config/selectors.toml if present.

    Unknown override keys are returned separately: a typo used to mean a
    silently empty selector forever, which is the single most common way
    this stack produced "alive but sending nothing".
    """
    sel = dict(SD.DEFAULT_SELECTORS)
    path = Path(paths.selectors)
    if not path.exists():
        return sel, []
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise ProviderError(f"config/selectors.toml is not valid TOML: {e}")
    over = {k: str(v) for k, v in raw.items() if isinstance(v, str)}
    unknown = sorted(k for k in over if k not in SD.DEFAULT_SELECTORS)
    sel.update({k: v for k, v in over.items()
                if k in SD.DEFAULT_SELECTORS})
    return sel, unknown


class _Browser:
    name = "browser"
    role = "read"          # overridden by BrowserWriter

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = dict(ctx.opts or {})
        self.ident = dict(self.opts.get("identity_cfg") or {})
        self.plan = dict(self.opts.get("account_plan") or {})
        self.sel, self.unknown_selectors = merged_selectors(ctx.paths)
        self._sess = None
        self._rng = random.Random()
        self._last_problem = ""

    # ---------------------------------------------------------------- glue
    def _split(self):
        """Mode A: the read side has its own persistent profile."""
        from soc.core import account_mode as _am
        return _am.is_split(self.plan.get("mode"))

    @property
    def profile_dir(self):
        # Mode A: the core's browser *reader* uses the scraper's read
        # profile; the writer always uses the write profile. Mode C: both
        # resolve to the write profile, and the registry below makes them
        # share one BrowserSession.
        if self.role == "read" and self._split():
            return Path(self.plan["read_profile"])
        return Path(self.plan.get("write_profile")
                    or self.ident.get("user_data_dir")
                    or self.ctx.paths.profile(self.ctx.identity))

    def _headless(self):
        if self.ctx.headless is not None:
            return bool(self.ctx.headless)
        return bool(self.ident.get("headless", True))

    def _session(self):
        if self._sess is None:
            if not self.profile_dir.exists() or not any(
                    self.profile_dir.iterdir()):
                # The advice names the verb that fills THIS profile: in mode A a
                # missing read profile is a different command from a missing
                # writer profile, and telling an operator `facebook login` when
                # the hole is in `<identity>-read` sends them to log into the
                # other one — they come back, the read side still has no
                # profile, and the tool has now told them the same wrong thing
                # twice. `plan` is the resolved AccountPlan (the same source the
                # profile path above is taken from), so the two cannot disagree.
                cmd = ("facebook login --read" if (self.role == "read"
                                                   and self._split())
                       else "facebook login")
                raise NeedsHuman(
                    f"no browser profile at {self.profile_dir}: run "
                    f"`{cmd}` once (headed window, manual login)")
            cfg = SimpleNamespace(
                user_data_dir=str(self.profile_dir),
                headless=self._headless(),
                locale=self.ident.get("locale") or self.ctx.opts.get(
                    "locale") or "zh-TW",
                timezone=self.ident.get("timezone") or self.ctx.tz,
                channel=self.ident.get("channel") or "")
            def make(_key):
                try:
                    return BrowserSession(cfg, headless=self._headless()
                                          ).start()
                except Exception as e:
                    raise ReadUnavailable(
                        f"cannot start Chromium for {self.profile_dir.name}: "
                        f"{type(e).__name__}: {trunc(str(e), 140)} "
                        f"(python -m playwright install chromium?)") from e

            self._sess = browser_session.get_session(self.profile_dir, make)
        return self._sess

    def _page(self):
        return self._session().page()

    @property
    def context(self):
        """The shared Chromium context (mode C: the scraper reads through it)."""
        return self._session().context

    def close(self):
        if self._sess is not None:
            browser_session.release_session(self.profile_dir)
            self._sess = None

    def _guard_after_nav(self, page):
        """Checkpoint / logout / temporary-block detection."""
        kind = sess.classify_url(page.url)
        if kind == "checkpoint":
            raise NeedsHuman("security checkpoint page: clear it manually in "
                             "a browser (see docs/checkpoint_decoder.md), "
                             "then facebook resume")
        if kind == "logged_out":
            raise NeedsHuman("session logged out: run `facebook login` again")

    def _call(self, fn, what, timeout_action="retry"):
        """Playwright chaos -> core control-flow. Nothing here is allowed to
        escape as a raw exception: the round must record and move on."""
        try:
            return fn()
        except (NeedsHuman, Blocked, RetryLater, Permanent, SelectorDrift,
                ReadUnavailable, WriteUnsupported, ProviderError):
            raise
        except SelectorMissing as e:
            self._last_problem = f"{what}: {e}"
            raise SelectorDrift(
                f"{what}: {e} — run `facebook doctor`, then `facebook x-probe`") from e
        except Exception as e:
            self._last_problem = f"{what}: {type(e).__name__}: {e}"
            msg = f"{what}: {type(e).__name__}: {trunc(str(e), 140)}"
            if "Timeout" in type(e).__name__ or "Timeout" in str(e):
                if timeout_action == "raise_human":
                    raise NeedsHuman(msg + " (composer never appeared)")
                raise RetryLater(600, msg + " — DOM drift or slow load")
            block = sess.find_block_text(getattr(self, "_body_cache", "")
                                         or "")
            if block:
                import time as _t
                raise Blocked(_t.time() + 4 * 3600,
                              f"temporary block: {block}") from e
            if timeout_action == "raise_human":
                raise NeedsHuman(msg)
            raise ReadUnavailable(msg) from e

    def health(self, online=False):
        from soc.core import account_mode as _am    # late: the core module is
        # stdlib-only, and this import is inside a method so a broken plan can
        # never stop the health row itself from being printed.
        problems, notes = SD.problems(self.sel)
        if self.unknown_selectors:
            problems.append("config/selectors.toml has keys the provider "
                            f"does not know (typos?): {self.unknown_selectors}")
        # One owner for "is this profile a real logged-in context": the same
        # `soc/core/account_mode.py` answer `login --check` gives and that
        # doctor prints, instead of a second reading of the path here. Note the
        # deliberate change: for mode C this now means "the shared profile
        # exists" (the rule the reader and the verb already use) rather than the
        # stricter "and it holds Default/" this line used to test by itself.
        st = _am.read_profile_state(self.plan) if self.role == "read" \
            else _am.write_profile_state(self.plan)
        if not st["usable"]:
            cmd = "facebook login --read" if (self.role == "read"
                                              and self._split()) \
                else "facebook login"
            problems.append(f"no logged-in profile in {self.profile_dir} "
                            f"— run `{cmd}`")
        if online:
            try:
                self._call(lambda: self._page().goto(
                    "https://www.facebook.com/", wait_until="domcontentloaded"
                ), "doctor.probe", timeout_action="give_up")
                self._body_cache = self._page().content()
                if not sess.looks_logged_in(self._page()):
                    problems.append("logged-in check failed on facebook.com")
                block = sess.find_block_text(self._body_cache)
                if block:
                    problems.append(f"temporary block text present: {block}")
            except (NeedsHuman, ReadUnavailable, RetryLater,
                    SelectorDrift) as e:
                problems.append(f"online probe: {e}")
            except Exception as e:
                problems.append(f"online probe: {type(e).__name__}: {e}")
        return {"provider": self.name, "ok": not problems,
                "problems": problems, "notes": notes,
                "account_mode": self.plan.get("mode", ""),
                "role": self.role,
                "profile_dir": str(self.profile_dir),
                "shared_session": bool(self.plan.get("shared_browser", False)),
                # NOT the module-level `login` function below: this row used
                # to name it bare, so it always reported the function object
                # (truthy, unserializable) instead of whether a profile is
                # actually logged in. `st` above already answered that.
                "logged_in_profile": bool(st.get("logged_in")),
                "selectors_from": str(self.ctx.paths.selectors)
                if Path(self.ctx.paths.selectors).exists() else "defaults",
                "last_problem": self._last_problem}


def login(ctx, headed=True, url="https://www.facebook.com/", input_fn=None,
          profile=None):
    """One-time interactive login into the persistent profile (the only step
    of a fresh deploy that needs a human and a screen). We open a headed
    Chromium on your own profile dir, you log in and solve any checkpoint,
    then press Enter here; the profile under state/profiles/<identity> keeps
    the session for every later round. Deliberately NOT automatic: an
    auto-login bot types passwords on a schedule, which is its own tell.

    `profile` is Task A1: which persistent identity to open. Mode A has two of
    them — the writer's, and the scraper's own read profile (`<identity>-read`)
    — and the old code could only ever reach the first, because the profile came
    from `user_data_dir`/`ctx.paths.profile(identity)`, which is the writer's
    path rule. So the read login is the same headed window on a different
    directory, which is what makes it a real second context rather than a
    copied cookie file; None keeps the writer's profile and the old behaviour.
    """
    ident = dict((ctx.opts or {}).get("identity_cfg") or {})
    profile = Path(str(profile)) if profile else Path(
        ident.get("user_data_dir") or ctx.paths.profile(ctx.identity))
    profile.mkdir(parents=True, exist_ok=True)
    headless = not bool(headed)
    cfg = SimpleNamespace(user_data_dir=str(profile),
                          headless=headless,
                          locale=ident.get("locale") or (ctx.opts or {}).get(
                              "locale") or "zh-TW",
                          timezone=ident.get("timezone") or ctx.tz,
                          channel=ident.get("channel") or "")
    report = {"profile": str(profile), "headed": bool(headed), "url": url}
    sess_obj = BrowserSession(cfg, headless=cfg.headless).start()
    try:
        page = sess_obj.page()
        page.goto(url, wait_until="domcontentloaded")
        print(f"facebook login: a Chromium window is open on {profile.name}. "
              f"Log in (and solve any checkpoint) there, then press Enter "
              f"here. Nothing is typed for you on purpose.", flush=True)
        if input_fn is not None:
            input_fn(">>> press Enter after logging in ")
        report["url_after"] = page.url
        report["kind"] = sess.classify_url(page.url)
        report["logged_in"] = bool(sess.looks_logged_in(page))
        report["block_text"] = sess.find_block_text(page.content())
    finally:
        sess_obj.stop()
    return report
