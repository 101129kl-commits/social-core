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


def test_health_reports_logged_in_profile_as_a_real_bool(tmp_path):
    h = _health_browser(tmp_path, logged_in=False).health()
    assert h["logged_in_profile"] is False
    h = _health_browser(tmp_path, logged_in=True).health()
    assert h["logged_in_profile"] is True
