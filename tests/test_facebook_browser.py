"""Facebook browser glue regressions.

Two live-found bugs, both in soc/platforms/facebook/browser/__init__.py:

1. `_call`'s except tuple named `WriteUnsupported` while the import list
   did not carry it. The tuple is only evaluated when `fn()` raises, so
   the happy path looked fine and every real failure surfaced as
   `NameError: name 'WriteUnsupported' is not defined`, masking the
   original error. (Reproduced against the installed wheel snapshot:
   module had no `WriteUnsupported` attribute and a ValueError probe
   came back as NameError.)
2. `health()` reported `"logged_in_profile": login` — the module-level
   `login` *function*, not a bool — so the row was always truthy and
   unserializable regardless of the profile state it had just computed.
"""
from types import SimpleNamespace

import pytest

from soc.core.providers.base import ReadUnavailable, WriteUnsupported
from soc.platforms.facebook.browser import _Browser
from soc.platforms.facebook import browser as browser_mod


def _bare_browser():
    b = object.__new__(_Browser)
    b._last_problem = ""
    return b


def test_call_module_imports_every_exception_it_names():
    assert hasattr(browser_mod, "WriteUnsupported")


def test_call_propagates_writeunsupported_instead_of_masking_it():
    b = _bare_browser()

    def refuse():
        raise WriteUnsupported("read side cannot send")

    with pytest.raises(WriteUnsupported):
        b._call(refuse, "probe.read")


def test_call_turns_a_generic_failure_into_readunavailable_not_nameerror():
    b = _bare_browser()

    def boom():
        raise ValueError("probe failure")

    with pytest.raises(ReadUnavailable):
        b._call(boom, "probe.read")
    assert "probe failure" in b._last_problem


def _health_browser(tmp_path, logged_in):
    profile = tmp_path / "wp"
    if logged_in:
        (profile / "Default").mkdir(parents=True)
    plan = {"mode": "C", "identity": "personal-1",
            "write_profile": str(profile), "read_profile": str(profile),
            "shared_browser": True}
    ctx = SimpleNamespace(
        opts={"identity_cfg": {}, "account_plan": plan},
        paths=SimpleNamespace(
            selectors=str(tmp_path / "selectors.toml"),
            profile=lambda ident: profile),
        headless=None, identity="personal-1", tz="Asia/Taipei")
    return _Browser(ctx)


class _FakeLocator:
    def count(self):
        return 0

    @property
    def first(self):
        return self


class _FakeMouse:
    def wheel(self, x, y):
        pass


class _FakePage:
    """Just enough surface for navigate()+collect_items on an empty feed."""

    def __init__(self):
        self.url = ""
        self.mouse = _FakeMouse()

    def goto(self, url, wait_until=None):
        self.url = url

    def wait_for_timeout(self, ms):
        pass

    def wait_for_selector(self, *a, **kw):
        pass

    def content(self):
        return ""

    def locator(self, sel):
        return _FakeLocator()


def test_fetcher_live_fetches_import_what_they_use():
    """Regression (live 2026-12-11): fetcher's live fetches lazy-imported
    `navigate` from `.actions.base`, a path the layer restructure moved to
    write/actions/base.py. Import-time walks stayed green (the import is
    deferred), so every live read.feed failed with ModuleNotFoundError:
    soc.platforms.facebook.browser.actions while offline tests passed.
    Calling fetch_feed on a fake page exercises the lazy import."""
    import random

    from soc.platforms.facebook.browser import fetcher

    sel = {fetcher.ROOT_KEYS["feed"]: "div[role=article]"}
    recs = fetcher.fetch_feed(_FakePage(), sel, random.Random(1),
                              "https://www.facebook.com/groups/1/",
                              limit=5, scrolls=1)
    assert recs == []


def test_two_browser_sessions_share_one_playwright(monkeypatch, tmp_path):
    """Regression (live 2026-12-11): a second sync_playwright().start() in
    one process fails ("Sync API inside the asyncio loop"), so a mode-A
    round — read session on <id>-read, writer on <id> — could never start
    its writer and every drain send bounced into retry. All sessions now
    share one refcounted instance; contexts stay per-profile."""
    import sys
    import types
    from types import SimpleNamespace

    from soc.platforms.facebook.browser.driver import browser as driver_mod

    starts = []
    launches = []

    class FakeContext:
        pages = []

        def set_default_timeout(self, ms):
            pass

        def close(self):
            pass

    class FakeChromium:
        def launch_persistent_context(self, **kw):
            launches.append(kw)
            return FakeContext()

    class FakePW:
        def __init__(self):
            self.chromium = FakeChromium()
            self.stopped = False

        def stop(self):
            self.stopped = True

    def fake_start():
        starts.append(1)
        return FakePW()

    fake_mod = types.ModuleType("playwright.sync_api")
    fake_mod.sync_playwright = lambda: SimpleNamespace(start=fake_start)
    pw_pkg = types.ModuleType("playwright")
    pw_pkg.sync_api = fake_mod
    monkeypatch.setitem(sys.modules, "playwright", pw_pkg)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", fake_mod)
    monkeypatch.setattr(driver_mod, "_PW", None)
    monkeypatch.setattr(driver_mod, "_PW_REFS", 0)

    def cfg(name):
        return SimpleNamespace(user_data_dir=str(tmp_path / name),
                               headless=True, locale="zh-TW",
                               timezone="Asia/Taipei", channel="")

    a = driver_mod.BrowserSession(cfg("a")).start()
    b = driver_mod.BrowserSession(cfg("b")).start()
    assert len(starts) == 1
    assert len(launches) == 2
    assert all(any("disk-cache-size" in a for a in (kw.get("args") or []))
               for kw in launches), launches
    assert a._pw is b._pw
    pw = a._pw
    a.stop()
    assert not pw.stopped          # b still holds the shared instance
    b.stop()
    assert pw.stopped
    assert driver_mod._PW is None
    b.stop()                        # idempotent: no double release
    assert driver_mod._PW_REFS == 0


class _GuardPage:
    def __init__(self, url, login_form=False, content=""):
        self.url = url
        self._login = login_form
        self._content = content

    def locator(self, sel):
        return SimpleNamespace(count=lambda: 1 if self._login else 0)

    def content(self):
        return self._content


def test_guard_page_calls_an_inline_login_wall_logged_out():
    """FB serves the login form inline on the post URL when the session
    died server-side (no redirect), so classify_url alone misses it and
    sends used to surface as 'composer never appeared' after a 30 s
    timeout. The email/pass inputs are the tell."""
    from soc.platforms.facebook.browser.driver.session import guard_page

    class NH(Exception):
        pass

    class Bl(Exception):
        pass

    url = "https://www.facebook.com/groups/1/posts/2/"
    with pytest.raises(NH):
        guard_page(_GuardPage(url, login_form=True), NH, Bl)
    guard_page(_GuardPage(url, login_form=False), NH, Bl)   # no raise


class _FakeAnchors:
    def __init__(self, hrefs):
        self._hrefs = hrefs

    def count(self):
        return len(self._hrefs)

    def nth(self, i):
        href = self._hrefs[i]
        return SimpleNamespace(get_attribute=lambda name, _h=href: _h)


class _FakeItemLocator(_FakeLocator):
    def __init__(self, text, anchors=None):
        self._text = text
        self._anchors = anchors

    def evaluate(self, js, timeout=None):
        return self._text

    def inner_text(self, timeout=None):
        return self._text

    def locator(self, sel):
        if sel == "a[href]" and self._anchors is not None:
            return _FakeAnchors(self._anchors)
        return _FakeLocator()


class _FakeRootLocator(_FakeLocator):
    def __init__(self, items):
        self._items = items

    def count(self):
        return len(self._items)

    def nth(self, i):
        return self._items[i]


class _NotifPage(_FakePage):
    def __init__(self, items):
        super().__init__()
        self._items = items

    def locator(self, sel):
        if sel == "div[role='listitem']:has(a[href])":
            return _FakeRootLocator(self._items)
        return _FakeLocator()


def test_notifications_normalize_unread_marker_and_author():
    """Regression (live 2026-12-11): one mention notification arrived as
    two rows — author "" and author "未讀" — so dedup keyed them apart and
    two triage orders opened for one reply. The unread prefix is stripped
    and the actor recovered from the sentence, collapsing both shapes."""
    import random

    from soc.platforms.facebook.browser import fetcher

    items = [
        _FakeItemLocator("未讀林佳澄在 Social test101129 的 1 則留言中提及你。\n15分鐘"),
        _FakeItemLocator("未讀\n林佳澄在 Social test101129 的 1 則留言中提及你。\n15分鐘"),
    ]
    # _FakeItemLocator.inner_text raises by design; give these items a
    # working inner_text returning the same card text (navigate's guard
    # and href heuristics do not call it on the item itself).
    for it in items:
        it.inner_text = lambda timeout=None, _t=it._text: _t
    recs = fetcher.fetch_notifications(_NotifPage(items),
                                       dict(fetcher.SD.DEFAULT_SELECTORS)
                                       if hasattr(fetcher, "SD") else
                                       {"fetch_notif_root":
                                        "div[role='listitem']:has(a[href])"},
                                       random.Random(1),
                                       "https://www.facebook.com/notifications",
                                       limit=25)
    assert len(recs) == 2
    assert [r["author"] for r in recs] == ["林佳澄", "林佳澄"]
    assert recs[0]["text"] == recs[1]["text"]
    assert not recs[0]["text"].startswith("未讀")


def test_notification_url_uses_comment_permalink():
    """Notification rows link with ?post_id=&comment_id= (not /posts/<id>/);
    the permalink markers must recognise that form or the reply event
    arrives with no target URL to answer to (measured live 2026-12-11)."""
    import random

    from soc.platforms.facebook.browser import fetcher

    href = ("https://www.facebook.com/groups/978383955135083/"
            "?post_id=978384818468330&comment_id=978885888418223"
            "&reply_comment_id=978911051749040&notif_id=1")
    items = [_FakeItemLocator(
        "未讀林佳澄在 Social test101129 的 1 則留言中提及你。\n15分鐘",
        anchors=[href])]
    recs = fetcher.fetch_notifications(
        _NotifPage(items),
        {"fetch_notif_root": "div[role='listitem']:has(a[href])"},
        random.Random(1), "https://www.facebook.com/notifications",
        limit=25)
    assert len(recs) == 1
    assert recs[0]["url"] == href
    assert recs[0]["author"] == "林佳澄"


def test_add_event_dedup_ignores_text_when_id_present(tmp_path):
    """Identity-first dedup: same external_id with changed text (a comment
    landed inside the post snapshot) is the SAME event — judged work must
    not reopen. Different ids stay different events, and id-less rows
    still key on text (the same-hand-twelve-pushes case)."""
    from soc.core.state import State

    st = State(str(tmp_path / "s.db"))
    try:
        row = {"kind": "post", "author": "甲", "text": "原始內文",
               "external_id": "123",
               "url": "https://www.facebook.com/groups/1/posts/123/"}
        id1, c1 = st.add_event(dict(row))
        id2, c2 = st.add_event({**row, "text": "原始內文（多了新留言）"})
        assert c1 and not c2 and id1 == id2
        id3, c3 = st.add_event({**row, "external_id": "124"})
        assert c3 and id3 != id1
        bare = {"kind": "comment", "author": "乙", "text": "嗨", "url": ""}
        a1, _ = st.add_event(dict(bare))
        a2, c_again = st.add_event(dict(bare))
        a3, c_new = st.add_event({**bare, "text": "嗨again"})
        assert a1 == a2 and not c_again
        assert c_new and a3 != a1
    finally:
        st.close()


def test_patrol_time_window():
    """[scout] max_age_days: rows older than the window are stale (skipped
    before storage); undated rows are kept, and 0 disables the cutoff."""
    from soc.core.scout import _is_stale

    now = 1_800_000_000.0
    day = 86400
    assert _is_stale({"ts": now - 6 * day}, 5, now)
    assert not _is_stale({"ts": now - 4 * day}, 5, now)
    assert not _is_stale({"ts": 0}, 5, now)
    assert not _is_stale({}, 5, now)
    assert not _is_stale({"ts": now - 99 * day}, 0, now)


def test_read_pace_sleep_is_capped(fb):
    """Regression (live 2026-12-11): with [read_budget] median_gap_s=900 a
    patrol sat in Readers._pace asleep between reads for most of 8.5
    minutes while the fetch itself took 14 s (A/B measured). One pace
    sleep is capped at PACE_SLEEP_CAP_S whatever the median says; a read
    whose window already passed does not sleep at all."""
    import time

    from soc.core import config as config_mod, readers as readers_mod
    from soc.core import state as state_mod

    cfg = config_mod.load(fb.config, state=fb.state)
    cfg.read_limits["median_gap_s"] = 900.0   # the fixture ships 0 (no pace)
    st = state_mod.State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
    try:
        slept = []
        readers = readers_mod.Readers(cfg, st, sleep_fn=slept.append)
        st.kv_set("read_next_at", time.time() + 900)
        readers._pace()
        assert slept and slept[0] <= readers_mod.PACE_SLEEP_CAP_S, slept
        slept.clear()
        st.kv_set("read_next_at", time.time() - 10)
        readers._pace()
        assert slept == [], slept
    finally:
        st.close()


def test_health_reports_logged_in_profile_as_a_real_bool(tmp_path):
    h = _health_browser(tmp_path, logged_in=False).health()
    assert h["logged_in_profile"] is False
    h = _health_browser(tmp_path, logged_in=True).health()
    assert h["logged_in_profile"] is True
