"""Find the containers this account already belongs to, from the account itself.

The first run of a deployment should not begin with a person pasting URLs one
at a time: the account knows which groups it joined and which Pages it manages,
and both are just lists on a page. This module opens the SAME persistent profile
the read side uses (mode A: the read profile under its own lock; mode C: the
writer's, under the round lock), reads the lists, and returns candidates.

It never adds them. `scope` is the operator's decision, so the verb prints the
list and `--apply` is the second, explicit word.

The DOM reading is deliberately dumb - every anchor on the page, filtered by
the pack's own container grammar - because Facebook renames its wrappers, and
the grammar is the part this tree already trusts.
"""

import time
from pathlib import Path
from types import SimpleNamespace

from soc.core import account_mode, lock as lock_mod
from soc.core.providers.base import ReadUnavailable

from .browser.driver import session as sess_mod
from .browser.driver.browser import BrowserSession

#: Where the account's own lists live: (name, url, membership). One place each,
#: because both URLs are the kind of thing Facebook moves. A URL that no longer
#: works is an empty list, which the verb reports as "nothing found" rather
#: than as a successful empty scope.
SOURCES = (
    ("groups", "https://www.facebook.com/groups/joins/", "joined"),
    ("pages", "https://www.facebook.com/pages/?category=your_pages", "owned"),
)

#: Every link with visible text. No class names: those are the wrappers that
#: change; a container link is still a container link.
JS_ANCHORS = """() => [...document.querySelectorAll('a[href]')]
  .map(a => ({href: a.href || "", text: (a.innerText || "").trim()}))
  .filter(x => x.href && x.text)"""

SCROLLS = 3


def _profile_and_lock(plan):
    read = Path(str(plan.get("read_profile") or ""))
    lock = Path(str(plan.get("read_lock") or ""))
    if not str(read) or not str(lock):
        raise ReadUnavailable("the account plan has no read profile: run "
                              "`facebook mode` first")
    return read, lock


def _login_advice(plan):
    if account_mode.is_split(plan.get("mode")):
        return "run `facebook login --read` once (the read profile is its " \
               "own browser identity)"
    return "run `facebook login` once"


def discover(spec, session_factory=None, sleep=time.sleep):
    """Read the account's groups and Pages; return candidate dicts.

    `spec` is the core's: `plan` (the resolved AccountPlan), `identity_cfg`
    (locale/timezone/channel), `headed`, and `pack` (the bound pack, so the
    container grammar is the deployment's own). `session_factory` is the
    offline seam tests use: it gets the browser config and returns a session
    with `.start()`, `.page()` and `.stop()`.
    """
    raw_plan = spec.get("plan") or {}
    # The core carries `cfg.account_plan` as a dict; a caller (or a test) may
    # hand the resolved AccountPlan itself. Same normalisation as the reader's.
    plan = (raw_plan.as_dict() if hasattr(raw_plan, "as_dict")
            else dict(raw_plan))
    pack = spec.get("pack")
    ident = dict(spec.get("identity_cfg") or {})
    profile, lock_path = _profile_and_lock(plan)
    st = account_mode.profile_state(profile)
    if not st["logged_in"]:
        raise ReadUnavailable(
            f"the profile is not logged in ({profile}): "
            f"{_login_advice(plan)}")

    lock_mod.acquire(lock_path, role="discover", wait_s=0)
    try:
        cfg = SimpleNamespace(
            user_data_dir=str(profile),
            headless=not bool(spec.get("headed")),
            locale=ident.get("locale") or "zh-TW",
            timezone=ident.get("timezone") or "Asia/Taipei",
            channel=ident.get("channel") or "")
        make = session_factory or (
            lambda c: BrowserSession(c, headless=c.headless))
        browser = make(cfg).start()
        try:
            page = browser.page()
            found, seen = [], set()
            for name, url, membership in SOURCES:
                page.goto(url, wait_until="domcontentloaded")
                kind = sess_mod.classify_url(str(getattr(page, "url", "") or ""))
                if kind in ("login", "checkpoint"):
                    raise ReadUnavailable(
                        f"{kind} while reading {name}: "
                        f"{_login_advice(plan)}")
                for _ in range(SCROLLS):    # the lists lazy-load on scroll
                    sleep(0.5)
                    page.mouse.wheel(0, 2500)
                for anchor in page.evaluate(JS_ANCHORS) or []:
                    href = str(anchor.get("href") or "")
                    key = str(pack.container_key(href) or "")
                    if not key or key in seen:
                        continue
                    cls = pack.classify_container(key)
                    if not cls.get("addressable"):
                        continue             # a section, not a container
                    seen.add(key)
                    found.append({"key": key,
                                  "kind": cls.get("kind") or "",
                                  "url": href.split("?")[0],
                                  "name": anchor.get("text") or "",
                                  "membership": membership,
                                  "found_on": name})
            return found
        finally:
            browser.stop()
    finally:
        lock_mod.release(lock_path)
