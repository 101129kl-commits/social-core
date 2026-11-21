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
`fb2 login` is the only setup command that needs hands on the keyboard.
"""

import json
import random
import tomllib
from pathlib import Path
from types import SimpleNamespace

from soc.core.providers.base import (Blocked, NeedsHuman, Permanent, ProviderError,
                    ReadUnavailable, RetryLater, SelectorDrift, SendResult,
                    Target, WriteUnsupported)
from soc.core.providers.rowmap import to_canonical_many
from soc.core.util import trunc
from . import fetcher
from . import selectors_default as SD
from .actions import group_post, page_comment, reply_to_comment
from .driver import session as sess
from .driver.browser import BrowserSession
from .driver.selectors import SelectorMissing

CAP_WRITE = {"page_comment", "group_comment", "reply_comment", "group_post"}
CAP_READ = {"feed", "comments", "replies", "profile"}
KIND_ACTION = {"page_comment": page_comment, "group_comment": page_comment,
               "reply_comment": reply_to_comment, "group_post": group_post}
NOTIF_URL = "https://www.facebook.com/notifications"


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

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = dict(ctx.opts or {})
        self.ident = dict(self.opts.get("identity_cfg") or {})
        self.sel, self.unknown_selectors = merged_selectors(ctx.paths)
        self._sess = None
        self._rng = random.Random()
        self._last_problem = ""

    # ---------------------------------------------------------------- glue
    @property
    def profile_dir(self):
        return Path(self.ident.get("user_data_dir")
                    or self.ctx.paths.profile(self.ctx.identity))

    def _headless(self):
        if self.ctx.headless is not None:
            return bool(self.ctx.headless)
        return bool(self.ident.get("headless", True))

    def _session(self):
        if self._sess is None:
            if not self.profile_dir.exists() or not any(
                    self.profile_dir.iterdir()):
                raise NeedsHuman(
                    f"no browser profile at {self.profile_dir}: run "
                    f"`fb2 login` once (headed window, manual login)")
            cfg = SimpleNamespace(
                user_data_dir=str(self.profile_dir),
                headless=self._headless(),
                locale=self.ident.get("locale") or self.ctx.opts.get(
                    "locale") or "zh-TW",
                timezone=self.ident.get("timezone") or self.ctx.tz,
                channel=self.ident.get("channel") or "")
            try:
                self._sess = BrowserSession(cfg, headless=self._headless()
                                            ).start()
            except Exception as e:
                raise ReadUnavailable(
                    f"cannot start Chromium for {self.profile_dir.name}: "
                    f"{type(e).__name__}: {trunc(str(e), 140)} "
                    f"(python -m playwright install chromium?)") from e
        return self._sess

    def _page(self):
        return self._session().page()

    def close(self):
        if self._sess is not None:
            self._sess.stop()
            self._sess = None

    def _guard_after_nav(self, page):
        """Checkpoint / logout / temporary-block detection."""
        kind = sess.classify_url(page.url)
        if kind == "checkpoint":
            raise NeedsHuman("security checkpoint page: clear it manually in "
                             "a browser (see docs/checkpoint_decoder.md), "
                             "then fb2 resume")
        if kind == "logged_out":
            raise NeedsHuman("session logged out: run `fb2 login` again")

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
                f"{what}: {e} — run `fb2 doctor`, then `fb2 x-probe`") from e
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

    def _rows(self, raw_rows, kind, container=""):
        out = to_canonical_many(raw_rows, kind=kind, tz=self.ctx.tz)
        if container:
            for r in out:
                r["container"] = r.get("container") or container
        return out

    def health(self, online=False):
        problems, notes = SD.problems(self.sel)
        if self.unknown_selectors:
            problems.append("config/selectors.toml has keys the provider "
                            f"does not know (typos?): {self.unknown_selectors}")
        login = self.profile_dir.exists() and bool(
            list(self.profile_dir.glob("Default*")))
        if not login:
            problems.append(f"no logged-in profile in {self.profile_dir} "
                            f"— run `fb2 login`")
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
                "logged_in_profile": login,
                "selectors_from": str(self.ctx.paths.selectors)
                if Path(self.ctx.paths.selectors).exists() else "defaults",
                "last_problem": self._last_problem}


class BrowserReader(_Browser):
    def capabilities(self):
        return set(CAP_READ)

    def read_feed(self, target, limit=20, cursor=None):
        if not (target and target.url):
            raise ReadUnavailable("read.feed needs the container URL")
        scrolls = int(self.opts.get("scrolls", 3))

        def go():
            page = self._page()
            rows = fetcher.fetch_feed(page, self.sel, self._rng,
                                      target.url, limit=limit,
                                      scrolls=scrolls)
            self._guard_after_nav(page)
            self._body_cache = ""
            return rows
        rows = self._rows(self._call(go, "read.feed"), "post",
                          target.container)
        return rows, ""          # browser reads have no server cursor

    def read_comments(self, target, limit=40):
        if not (target and target.url):
            raise ReadUnavailable("read.comments needs the post URL")

        def go():
            page = self._page()
            rows = fetcher.fetch_comments(page, self.sel, self._rng,
                                          target.url, limit=limit,
                                          more_rounds=int(
                                              self.opts.get("more_rounds", 2)))
            self._guard_after_nav(page)
            return rows
        rows = self._rows(self._call(go, "read.comments"), "comment",
                          target.container)
        # the first card on a permalink page is the post itself, and the
        # sidebar can carry recommendations; the scout dedups, the core
        # drops rows with neither text nor url.
        return rows

    def read_replies(self, limit=25):
        url = self.opts.get("notifications_url") or NOTIF_URL

        def go():
            page = self._page()
            rows = fetcher.fetch_notifications(page, self.sel, self._rng,
                                               url, limit=limit)
            self._guard_after_nav(page)
            return rows
        return self._rows(self._call(go, "read.replies"), "notification")

    def read_profile(self, target):
        if not (target and (target.url or target.person_url)):
            raise ReadUnavailable("read.profile needs the person's URL")

        def go():
            page = self._page()
            rows = fetcher.fetch_profile(page, self.sel, self._rng,
                                         target.url or target.person_url)
            self._guard_after_nav(page)
            return rows
        return self._rows(self._call(go, "read.profile"), "person")


class BrowserWriter(_Browser):
    def capabilities(self):
        return set(CAP_WRITE)

    def send(self, action):
        mod = KIND_ACTION.get(action.kind)
        if mod is None:
            raise WriteUnsupported(
                f"browser writer cannot send {action.kind!r} "
                f"(capabilities: {', '.join(sorted(CAP_WRITE))})")
        if not action.target or not action.target.url:
            raise NeedsHuman(f"{action.kind} needs a target URL")
        payload = {"url": action.target.url, "text": action.text,
                   "reply_marker": action.target.marker}

        def go():
            page = self._page()
            self._body_cache = ""
            result = mod.run(page, payload, self.sel, self._rng)
            self._guard_after_nav(page)
            self._body_cache = ""
            return result
        result = self._call(go, f"send.{action.kind}",
                            timeout_action="raise_human")
        if result == "unverified":
            # research: text sent but not visible = check by hand before
            # retrying, or a retry becomes a double post
            raise NeedsHuman(
                f"{action.kind}: typed but not visible in the DOM — open "
                f"the profile and check before retrying (a blind retry "
                f"duplicates the post)")
        return SendResult(status=result or "ok", ref=action.target.url,
                          note="verified in DOM")


def login(ctx, headed=True, url="https://www.facebook.com/", input_fn=None):
    """One-time interactive login into the persistent profile (the only step
    of a fresh deploy that needs a human and a screen). We open a headed
    Chromium on your own profile dir, you log in and solve any checkpoint,
    then press Enter here; the profile under state/profiles/<identity> keeps
    the session for every later round. Deliberately NOT automatic: an
    auto-login bot types passwords on a schedule, which is its own tell.
    """
    ident = dict((ctx.opts or {}).get("identity_cfg") or {})
    profile = Path(ident.get("user_data_dir") or ctx.paths.profile(ctx.identity))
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
        print(f"fb2 login: a Chromium window is open on {profile.name}. "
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


def probe(cfg, ctx, url, out_path=None):
    """Candidate dump for one URL (fb2 x-probe): counts each required
    selector plus a text sample, written to state/probe_report.json.
    Drift is diagnosed by measurement, not by guessing."""
    reader = BrowserReader(ctx)
    report = {"url": url, "selectors": {}}
    try:
        page = reader._page()
        reader._call(lambda: page.goto(url, wait_until="domcontentloaded")
                     and page.wait_for_timeout(12000), "x-probe.goto")
        keys = list(SD.REQUIRED_KEYS) + list(SD.OPTIONAL_KEYS) \
            + [k for k, v in SD.DEFAULT_SELECTORS.items()
               if k.startswith("fetch_") and k not in SD.REQUIRED_KEYS
               and k not in SD.OPTIONAL_KEYS]
        for key in keys:
            sel = reader.sel.get(key) or ""
            if not sel:
                report["selectors"][key] = {"configured": False}
                continue
            def _count(sel=sel, key=key):
                loc = page.locator(sel)
                first = loc.first
                return {"configured": True, "locator": sel,
                        "count": int(loc.count()),
                        "sample": trunc(first.inner_text(timeout=3000)
                                        if loc.count() else "", 160),
                        "href": trunc(first.get_attribute("href")
                                      if loc.count() else "", 160)}
            try:
                report["selectors"][key] = reader._call(_count,
                                                        f"x-probe.{key}")
            except Exception as e:
                report["selectors"][key] = {"configured": True, "locator":
                                            sel, "error": str(e)[:160]}
        report["page_url_after"] = page.url
        report["logged_in"] = bool(sess.looks_logged_in(page))
    finally:
        reader.close()
    path = Path(out_path or (cfg.paths.state / "probe_report.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    return report, str(path)
