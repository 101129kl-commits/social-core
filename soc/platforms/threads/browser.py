"""Shared Threads browser mechanics: one persistent profile, one session.

Threads is a separate site from Facebook, so this pack does not import the
Facebook driver: a pack owns its own launch, its own profile and its own
selectors. What it does share with the rest of the system is the process-wide
session registry (`soc.core.browser_session`), so a read and a write in one
round open Chromium once, not twice.

Honesty note, repeated from the pack docstring because this is the module a
live run will have to correct first: **the selectors below are not measured
against the live site.** They are Threads' documented/observable DOM shapes as
of writing, and `doctor` prints that sentence instead of a green tick. A
selector that matches nothing raises `SelectorDrift`, never an empty success.
"""

from __future__ import annotations

import random
from pathlib import Path

from soc.core import browser_session
from soc.core.providers.base import (Blocked, NeedsHuman, ProviderError,
                                     ReadUnavailable, RetryLater,
                                     SelectorDrift)
from soc.core.util import trunc

BASE = "https://www.threads.net"
LOGIN_URL = "https://www.threads.net/login"

#: One table so a live correction is one line, and so `doctor` can print what
#: is configured without importing Playwright.
SELECTORS = {
    "post": 'div[role="article"]',
    "author": 'a[href^="/@"]',
    "time": "time[datetime]",
    "text": 'div[dir="auto"]',
    "post_link": 'a[href*="/post/"]',
    "reply_box": 'div[contenteditable="true"][role="textbox"]',
    "submit": 'div[role="button"]:has-text("Post")',
    "composer_open": 'div[role="button"]:has-text("Start a thread")',
}

REQUIRED = ("post", "author", "text")
OPTIONAL = ("time", "post_link", "reply_box", "submit", "composer_open")


def problems(selectors=None):
    """(problems, notes) for the selector table, same shape as Facebook's."""
    sel = dict(selectors or SELECTORS)
    missing = [k for k in REQUIRED if not str(sel.get(k) or "").strip()]
    notes = []
    if missing:
        notes.append("required selectors unset: " + ", ".join(missing))
    return ([f"selector {k!r} is empty" for k in missing], notes)


class ThreadsSession:
    """One Playwright persistent context, kept alive between calls."""

    def __init__(self, profile_dir, *, headless=True, locale="zh-TW",
                 timezone="Asia/Taipei"):
        self.profile_dir = Path(profile_dir)
        self.headless = headless
        self.locale = locale
        self.timezone = timezone
        self._pw = None
        self.context = None
        self._rng = random.Random()

    def start(self):
        from playwright.sync_api import sync_playwright
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        self.context = self._pw.chromium.launch_persistent_context(
            user_data_dir=str(self.profile_dir),
            headless=self.headless,
            locale=self.locale,
            timezone_id=self.timezone,
            viewport={"width": 1366, "height": 768},
            ignore_default_args=["--enable-automation"],
            # cap the persistent profile's disk cache (see facebook driver)
            args=["--disk-cache-size=268435456"],
        )
        return self

    def page(self):
        pages = self.context.pages
        return pages[0] if pages else self.context.new_page()

    def stop(self):
        try:
            if self.context is not None:
                self.context.close()
        finally:
            self.context = None
            if self._pw is not None:
                self._pw.stop()
                self._pw = None


def profile_for(ctx, opts=None):
    """The persistent profile this deployment uses for Threads.

    `[providers.threads] profile_dir` wins, then the identity's own row, then
    the core's per-identity profile path. No account-mode split here: Threads
    has no separate scraper process, so one profile is the whole story.
    """
    opts = dict(opts or {})
    ident = dict((ctx.opts or {}).get("identity_cfg") or {})
    raw = (opts.get("profile_dir") or ident.get("user_data_dir")
           or ident.get("profile_dir"))
    if raw:
        return Path(ctx.resolve(raw))
    return Path(ctx.paths.profile(ctx.identity))


def session_for(ctx, opts=None, *, headless=None):
    """Acquire the process-wide session for this deployment's profile."""
    opts = dict(opts or {})
    ident = dict((ctx.opts or {}).get("identity_cfg") or {})
    profile = profile_for(ctx, opts)
    if not profile.exists() or not any(profile.iterdir()):
        raise NeedsHuman(
            f"no Threads browser profile at {profile}: run `soc login` once "
            f"(headed window, manual login)")
    headless = (bool(opts.get("headless", True)) if headless is None
                else bool(headless))
    locale = str(opts.get("locale") or ident.get("locale") or "zh-TW")
    tz = str(opts.get("timezone") or ident.get("timezone") or ctx.tz)

    def make(_key):
        try:
            return ThreadsSession(profile, headless=headless, locale=locale,
                                  timezone=tz).start()
        except Exception as e:
            raise ReadUnavailable(
                f"cannot start Chromium for {profile.name}: "
                f"{type(e).__name__}: {trunc(str(e), 140)} "
                f"(python -m playwright install chromium?)") from e

    return browser_session.get_session(profile, make), profile


def release(ctx, opts=None):
    profile = profile_for(ctx, opts)
    return browser_session.release_session(profile)


def login(ctx, headed=True, url=LOGIN_URL, input_fn=None):
    """One-time interactive login into the persistent profile.

    The same rule as the Facebook pack: the tool opens a headed window on your
    own profile and you log in there. It never types a password on a schedule,
    and it never touches a checkpoint for you.
    """
    profile = profile_for(ctx)
    profile.mkdir(parents=True, exist_ok=True)
    sess_obj = ThreadsSession(profile, headless=not bool(headed),
                              locale=str((ctx.opts or {}).get("locale")
                                         or "zh-TW"),
                              timezone=ctx.tz).start()
    report = {"profile": str(profile), "headed": bool(headed), "url": url}
    try:
        page = sess_obj.page()
        page.goto(url, wait_until="domcontentloaded")
        print(f"threads login: a Chromium window is open on {profile.name}. "
              f"Log in there, then press Enter here. Nothing is typed for you "
              f"on purpose.", flush=True)
        if input_fn is not None:
            input_fn(">>> press Enter after logging in ")
        report["url_after"] = page.url
        report["kind"] = classify_url(page.url)
        report["logged_in"] = bool(looks_logged_in(page))
        report["block_text"] = find_block_text(page.content())
    finally:
        sess_obj.stop()
    return report


def looks_logged_in(page):
    """A cookie check, not a DOM guess: Threads sets `sessionid` on login."""
    try:
        names = {c.get("name") for c in page.context.cookies()}
    except Exception:
        return False
    return "sessionid" in names


def classify_url(url):
    u = str(url or "")
    if "/login" in u or "/accounts/login" in u:
        return "logged_out"
    if "checkpoint" in u or "/challenge" in u:
        return "checkpoint"
    return "ok"


def guard(page):
    """The walls: login and checkpoint are a hard stop, never bypassed."""
    kind = classify_url(getattr(page, "url", ""))
    if kind == "checkpoint":
        raise NeedsHuman(
            "Threads checkpoint/challenge page: clear it manually in a "
            "browser, then retry. Nothing here solves it for you.")
    if kind == "logged_out":
        raise NeedsHuman("Threads session logged out: run the pack's login "
                         "verb again")


def find_block_text(body):
    """Threads' own rate-limit wording, when it appears in a page body."""
    text = str(body or "").lower()
    for phrase in ("you're temporarily blocked", "try again later",
                   "we limit how often", "rate limit"):
        if phrase in text:
            return phrase
    return ""


def type_text(page, locator, text, *, rng=None, min_ms=45, max_ms=110):
    """Type at a human pace. No biometric imitation: just a delay per key."""
    rng = rng or random.Random()
    locator.click()
    for ch in str(text):
        page.keyboard.type(ch)
        page.wait_for_timeout(rng.randint(min_ms, max_ms))


class _Base:
    """The half both providers share: options, session, failure language."""

    name = "threads"
    role = "read"
    ALLOWED = ("profile_dir", "headless", "locale", "timezone", "base_url",
               "max_posts", "scrolls")

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = dict(ctx.opts or {})
        self._sess = None
        self._profile = None
        self._rng = random.Random()
        self._last_problem = ""
        for key in list(self.opts):
            if key.startswith("_"):
                continue
            if key not in self.ALLOWED:
                raise ProviderError(
                    f"[providers.{self.name}] unknown key {key!r} "
                    f"({', '.join(self.ALLOWED)})")

    @property
    def profile_dir(self):
        return profile_for(self.ctx, self.opts)

    def _session(self):
        if self._sess is None:
            self._sess, self._profile = session_for(self.ctx, self.opts)
        return self._sess

    def _page(self):
        return self._session().page()

    @property
    def context(self):
        return self._session().context

    def close(self):
        if self._sess is not None:
            browser_session.release_session(self._profile or self.profile_dir)
            self._sess = None

    def _call(self, fn, what, timeout_action="retry"):
        try:
            return fn()
        except (NeedsHuman, Blocked, RetryLater, SelectorDrift,
                ReadUnavailable, ProviderError):
            raise
        except Exception as e:
            self._last_problem = f"{what}: {type(e).__name__}: {e}"
            msg = f"{what}: {type(e).__name__}: {trunc(str(e), 140)}"
            if "Timeout" in type(e).__name__ or "Timeout" in str(e):
                if timeout_action == "raise_human":
                    raise NeedsHuman(msg + " (composer never appeared)")
                raise RetryLater(600, msg + " - DOM drift or slow load")
            if timeout_action == "raise_human":
                raise NeedsHuman(msg)
            raise ReadUnavailable(msg) from e

    def health(self, online=False):
        probs, notes = problems()
        login = self.profile_dir.exists() and any(self.profile_dir.iterdir())
        if not login:
            probs.append(f"no browser profile in {self.profile_dir} - run the "
                         f"pack's login verb once")
        if online:
            try:
                page = self._page()
                page.goto(self.opts.get("base_url") or BASE,
                          wait_until="domcontentloaded")
                guard(page)
                if not looks_logged_in(page):
                    probs.append("logged-in check failed on threads.net")
                block = find_block_text(page.content())
                if block:
                    probs.append(f"temporary block text present: {block}")
            except (NeedsHuman, ReadUnavailable, RetryLater,
                    SelectorDrift) as e:
                probs.append(f"online probe: {e}")
            except Exception as e:
                probs.append(f"online probe: {type(e).__name__}: {e}")
        return {"provider": self.name, "ok": not probs, "problems": probs,
                "notes": notes, "role": self.role,
                "profile_dir": str(self.profile_dir),
                "shared_session": True,
                "logged_in_profile": login,
                "selectors_from": "shipped defaults (unverified on the live "
                                  "site)",
                "last_problem": self._last_problem}
