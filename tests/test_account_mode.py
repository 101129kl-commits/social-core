"""The merge's two new facts: the A/C account mode, and the merged scraper.

Everything here is offline: no Playwright, no browser, no repo writes. What is
under test is the *decision* (which profile, who owns the browser) and the
plumbing that carries it, not Chromium's behaviour — that needs one human login
and one headed run, and MERGE-PLAN.md §7 says so.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest

from soc.core import account_mode
from soc.core.browser_session import SessionRegistry


# ------------------------------------------------------------------ the verb
def test_default_is_mode_a_with_two_profiles(fb):
    body = fb("mode", json=True).json
    assert body["mode"] == "A"
    plan = body["plan"]
    assert plan["source"] == "default"
    assert plan["read_profile"] != plan["write_profile"]
    assert plan["browser_owner"] == "scraper"
    assert plan["shared_browser"] is False


def test_switching_to_c_writes_one_key_and_reloads_as_c(fb):
    assert fb("mode", "C").rc == 0
    local = fb.home / "local.toml"
    assert 'account_mode = "C"' in local.read_text(encoding="utf-8")

    body = fb("mode", json=True).json
    assert body["mode"] == "C"
    plan = body["plan"]
    assert plan["source"] == "config"
    assert plan["read_profile"] == plan["write_profile"]
    assert plan["browser_owner"] == "core"
    assert plan["shared_browser"] is True


def test_switching_back_to_a_restores_the_read_profile(fb):
    assert fb("mode", "C").rc == 0
    assert fb("mode", "A").rc == 0
    body = fb("mode", json=True).json
    assert body["mode"] == "A"
    assert body["plan"]["read_profile"].endswith("-read")


def test_a_bad_mode_is_refused_and_writes_nothing(fb):
    r = fb("mode", "Z")
    assert r.rc != 0
    assert not (fb.home / "local.toml").exists()
    assert fb("mode", json=True).json["mode"] == "A"


def test_cannot_switch_to_c_with_a_separate_read_profile_configured():
    # `resolve_for` is what the verb calls before writing: a deployment that
    # pinned `read_profile_dir` must not be told "C" while keeping a second
    # profile. The error is raised, not repaired.
    cfg = SimpleNamespace(
        identity="personal-1",
        paths=SimpleNamespace(state=Path("D:/state")),
        identity_cfg=lambda ident=None: {"user_data_dir": "D:/state/profiles/p",
                                         "read_profile_dir": "D:/state/profiles/p-read"},
    )
    with pytest.raises(account_mode.ModeError) as e:
        account_mode.resolve_for(cfg, "C")
    assert "read_profile must equal write_profile" in str(e.value)


# ----------------------------------------------------------------- the plan
def test_mode_drift_is_reported_not_averaged():
    plan = account_mode.resolve("A", state_root="D:/state",
                                identity="personal-1")
    problems = account_mode.check_meta(plan, {"account_mode": "C",
                                              "identity": "personal-1"})
    assert any("mode drift" in p for p in problems)
    assert account_mode.check_meta(
        plan, {"account_mode": "A", "identity": "personal-1"}) == []


def test_missing_meta_is_red_not_yellow():
    # not_ready (empty runs) is yellow; a DB that cannot say which mode wrote
    # it is red, because the core would otherwise read an identity it does
    # not own.
    plan = account_mode.resolve("A", state_root="D:/state",
                                identity="personal-1")
    problems = account_mode.check_meta(plan, {})
    assert any("account_mode is missing" in p for p in problems)
    assert any("identity is missing" in p for p in problems)


# ------------------------------------------------- the provider's two paths
def _provider(cls, plan, ident, profile_dir="W"):
    obj = object.__new__(cls)
    obj.role = cls.role
    obj.plan = plan
    obj.ident = ident
    obj.ctx = SimpleNamespace(identity="personal-1",
                              paths=SimpleNamespace(
                                  profile=lambda i: Path(profile_dir)))
    return obj


def test_mode_a_gives_the_reader_the_read_profile_and_the_writer_the_write_one():
    from soc.platforms.facebook.read.browser import BrowserReader
    from soc.platforms.facebook.write.browser import BrowserWriter
    plan = {"mode": "A", "read_profile": "D:/state/profiles/p-read",
            "write_profile": "D:/state/profiles/p"}
    reader = _provider(BrowserReader, plan, {})
    writer = _provider(BrowserWriter, plan, {})
    assert str(reader.profile_dir) == "D:\\state\\profiles\\p-read"
    assert str(writer.profile_dir) == "D:\\state\\profiles\\p"


def test_mode_c_gives_both_the_same_profile():
    from soc.platforms.facebook.read.browser import BrowserReader
    from soc.platforms.facebook.write.browser import BrowserWriter
    plan = {"mode": "C", "read_profile": "D:/state/profiles/p",
            "write_profile": "D:/state/profiles/p"}
    reader = _provider(BrowserReader, plan, {})
    writer = _provider(BrowserWriter, plan, {})
    assert reader.profile_dir == writer.profile_dir


# ------------------------------------------------------------ the registry
class FakeSession:
    def __init__(self, key):
        self.key = key
        self.stopped = 0

    def stop(self):
        self.stopped += 1


def test_one_session_per_profile_until_the_last_release():
    made = []
    reg = SessionRegistry(lambda key: made.append(FakeSession(key)) or made[-1])
    a = reg.acquire("D:/state/profiles/p")
    b = reg.acquire("D:/state/profiles/p")
    assert a is b and len(made) == 1
    assert reg.release("D:/state/profiles/p") is False
    assert reg.release("D:/state/profiles/p") is True
    assert a.stopped == 1


# --------------------------------------------------------- the merged package
def test_the_mode_choice_belongs_to_the_facebook_pack():
    from soc.core import packs
    from soc.platforms.facebook import Pack
    assert Pack.account_modes() == ("A", "C")
    assert "account_modes" in packs.OPTIONAL_CALLABLES


def test_only_facebook_is_registered_in_the_merged_scraper():
    from soc.platforms.facebook.read.scraper import sites
    from soc.platforms.facebook.read.scraper.sites.facebook import FacebookEngine
    assert list(sites.SITES) == ["facebook"]
    assert sites.get_engine("facebook") is FacebookEngine


def test_scraper_options_refuse_an_unknown_key():
    from soc.platforms.facebook.read.scraper import collect
    with pytest.raises(TypeError) as e:
        collect.options(nope=1)
    assert "nope" in str(e.value)


def test_scraper_options_keep_the_shipped_defaults():
    from soc.platforms.facebook.read.scraper import collect
    opts = collect.options(max_depth=3)
    assert opts.max_depth == 3
    assert opts.min_delay == 6.0          # the read floor, not a knob to zero
    assert opts.search_url.startswith("https://www.facebook.com/search/")
