"""Find the containers this account already belongs to, from the account itself.

The first run of a deployment should not begin with a person pasting URLs one
at a time: the account knows which groups it joined and which Pages it manages,
and both are just lists on a page. This module opens the SAME persistent profile
the read side uses (mode A: the read profile under its own lock; mode C: the
writer's, under the round lock), reads the lists, and returns candidates.

It never adds them. `scope` is the operator's decision, so the verb prints the
list and `--apply` is the second, explicit word.

The DOM reading is deliberately dumb - anchors from the page's main
content only, then filtered by the pack's own container grammar AND by
the shape the source list actually contains (a groups list yields
`groups/<numeric id>` or nothing) - because Facebook renames its
wrappers, and the grammar is the part this tree already trusts. Reading
the whole document instead measured badly in the first live run
(2026-12-10): every site-chrome link (settings, privacy, careers...)
became a `page/<segment>` candidate, nine menu links and no groups.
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
#:
#: The third source is measured (2026-12-11): the profile Following tab
#: (`/me/following` -> `profile.php?id=<self>&sk=following`) is the one list
#: Facebook still serves with its rows in the main landmark. It mixes people
#: and Pages with no type label in the row text, so only vanity-shaped
#: candidates (`page/<handle>`) are proposed there, tagged membership
#: "followed" — a reviewer confirms each really is a Page before --apply.
#: The managed-Pages hub URL above served an empty shell in the same probes
#: (even headed, valid session); it stays because other accounts/locales may
#: still render it, and its failure is now a per-source note, not a lost run.
SOURCES = (
    ("groups", "https://www.facebook.com/groups/joins/", "joined"),
    ("pages", "https://www.facebook.com/pages/?category=your_pages", "owned"),
    ("following", "https://www.facebook.com/me/following", "followed"),
)

#: Links with visible text inside the main content landmark only. The site
#: chrome (top bar, footer, side nav) is where a whole-document sweep picks
#: up menu links that pass the vanity heuristic (`/settings` -> page/settings);
#: scoping to <main> removes them before the grammar ever sees them, and the
#: header/footer/nav exclusion covers chrome nested inside main. No class
#: names: those are the wrappers that change.
#:
#: When the page has no <main> (the profile Following tab is one), the
#: fallback is the largest <ul>/<ol> group of candidate anchors instead of
#: the whole body: the left rail's suggestion cards ("People you may know")
#: are their own small list, and measured live (2026-12-11) they, not the
#: followed rows, were what a body-wide sweep harvested as phantom follows.
JS_ANCHORS = """() => {
  const root = document.querySelector('main')
    || document.querySelector('[role="main"]') || document.body;
  const items = [...root.querySelectorAll('a[href]')]
    .filter(a => !a.closest('header, footer, nav, [role="navigation"], '
                            + '[role="banner"], [role="complementary"], '
                            + '[role="dialog"]'))
    .map(a => ({a, href: a.href || "",
                text: (a.innerText || "").trim()}))
    .filter(x => x.href && x.text);
  const groups = new Map();
  for (const x of items) {
    const li = x.a.closest('ul, ol');
    if (!li) continue;
    if (!groups.has(li)) groups.set(li, []);
    groups.get(li).push(x);
  }
  let best = [];
  for (const g of groups.values()) if (g.length > best.length) best = g;
  const chosen = (best.length >= 3 && best.length * 2 >= items.length)
    ? best : items;
  return chosen.map(x => ({href: x.href, text: x.text}));
}"""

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


def _source_loaded(page, source_name):
    """Did this source's page actually load, vs serving a shell/wall?

    An account that manages no Pages legitimately yields an empty list —
    that is success, not an error (measured live 2026-12-11: the pages hub
    renders with no <main> landmark and an empty "Pages you manage"
    section). Loaded signals, in order: a main landmark; the following
    tab's own redirect (`sk=following` in the final URL, which only a
    rendered profile tab carries); the hub headings FB itself renders.
    Anything else after the polls is a shell page, reported per-source.
    """
    try:
        info = page.evaluate(
            "() => ({main: !!document.querySelector('main') "
            "|| !!document.querySelector('[role=\"main\"]'), "
            "url: location.href, "
            "text: (document.body.innerText || '').slice(0, 4000)})")
    except Exception:
        return False
    if not isinstance(info, dict):
        # Offline fakes answer every script with their anchor list: a
        # non-empty list there means content was served.
        return bool(info)
    if info.get("main"):
        return True
    text = str(info.get("text") or "")
    url = str(info.get("url") or "")
    if source_name == "following":
        return "sk=following" in url
    if source_name == "pages":
        return any(m in text for m in (
            "你管理的粉絲專頁", "建立粉絲專頁",
            "Pages you manage", "Create Page", "Create a Page"))
    if source_name == "groups":
        return any(m in text for m in (
            "你加入的社團", "加入的社團", "Your groups",
            "Groups you joined", "社團動態", "Group feed"))
    return False


def _accepted(source_name, key, cls):
    """Does this candidate have the shape this source list actually holds?

    The grammar alone is not enough on a live page: a worked example from
    the first real run is `/groups/joins/` itself (a section that collapses
    to `groups/joins`, numeric tail or not), and site-chrome vanities that
    slipped past RESERVED. A groups list contains groups, so: numeric tail
    or it did not come from the list. The pages list holds Pages/profiles.
    An unknown future source falls back to the grammar's addressable bit.
    """
    if not cls.get("addressable"):
        return False
    kind = cls.get("kind") or ""
    tail = key.split("/", 1)[-1] if "/" in key else ""
    if source_name == "groups":
        return kind == "group" and tail.isdigit()
    if source_name == "pages":
        return kind in ("page", "profile")
    if source_name == "following":
        # The Following tab mixes people and Pages with no type label in
        # the row text. Vanity-shaped candidates (`page/<handle>`) are the
        # ones a reviewer can recognise as Pages by name; numeric-profile
        # rows are overwhelmingly people, so they stay out — a followed
        # Page without a vanity is missed here and added manually.
        return kind == "page"
    return True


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
            # One source failing must not discard the other's results
            # (measured live 2026-12-11: the groups list rendered and
            # yielded its group, then the pages shell threw the whole run
            # away). Walls and shells are per-source errors; the run only
            # fails outright when every source failed.
            found, seen, errors = [], set(), []
            for name, url, membership in SOURCES:
                page.goto(url, wait_until="domcontentloaded")
                kind = sess_mod.classify_url(str(getattr(page, "url", "") or ""))
                if kind in ("logged_out", "checkpoint"):
                    errors.append({"source": name,
                                   "error": f"{kind} while reading {name}"})
                    continue
                for _ in range(SCROLLS):    # the lists lazy-load on scroll
                    sleep(0.5)
                    page.mouse.wheel(0, 2500)
                # The lists are SPA-rendered: what `domcontentloaded` handed
                # us can be chrome-only for a beat. Poll scrolling rounds
                # until the candidate set stops growing (bounded): an empty
                # list stays an honest empty, never a menu-link harvest.
                accepted_here = 0
                stable = 0
                for attempt in range(24):
                    if attempt:
                        sleep(0.75)
                        page.mouse.wheel(0, 2500)
                    before = len(seen)
                    for anchor in page.evaluate(JS_ANCHORS) or []:
                        href = str(anchor.get("href") or "")
                        key = str(pack.container_key(href) or "")
                        if not key or key in seen:
                            continue
                        cls = pack.classify_container(key)
                        if not _accepted(name, key, cls):
                            continue         # chrome or a section, not a row
                        seen.add(key)
                        accepted_here += 1
                        found.append({"key": key,
                                      "kind": cls.get("kind") or "",
                                      "url": href.split("?")[0],
                                      "name": anchor.get("text") or "",
                                      "membership": membership,
                                      "found_on": name})
                    # Stop only once the list stops growing: the old
                    # break-on-first-found stopped above the fold, which
                    # measured live as capturing the suggestion rows and
                    # missing the followed Page further down (2026-12-12).
                    if len(seen) > before:
                        stable = 0
                    else:
                        stable += 1
                    if attempt >= 2 and stable >= 3:
                        break
                if not accepted_here:
                    # A shell page (no <main> landmark at all) is Facebook
                    # not serving the list — measured live 2026-12-10 on
                    # /groups/joins/ in a profile whose session the server
                    # did not honour. Harvesting its chrome links would be
                    # the menu-link failure again, so note it for this
                    # source and let the other one speak.
                    if not _source_loaded(page, name):
                        errors.append(
                            {"source": name,
                             "error": "no main content served (the list "
                                      "may have moved, or the profile is "
                                      "not logged in server-side)"})
            if not found and len(errors) >= len(SOURCES):
                detail = "; ".join(f"{e['source']}: {e['error']}"
                                   for e in errors)
                raise ReadUnavailable(
                    f"every discover source failed ({detail}): "
                    f"{_login_advice(plan)}; if login is current, add "
                    f"containers manually with `scope add`")
            return {"found": found, "errors": errors}
        finally:
            browser.stop()
    finally:
        lock_mod.release(lock_path)
