"""`scope discover`: the account's own groups and Pages as candidates.

The lists belong to the account, the grammar belongs to the pack, and the
decision belongs to the operator: the verb proposes, `--apply` is the second
word. These checks pin all three without a browser.
"""
from pathlib import Path

import pytest

from soc.core import account_mode, packs
from soc.core.providers.base import ReadUnavailable
from soc.platforms.facebook import discover as disc


class FakeMouse:
    def wheel(self, x, y):
        pass


class FakePage:
    def __init__(self, by_url):
        self.by_url = by_url
        self.url = ""
        self.mouse = FakeMouse()
        self.body_text = ""

    def goto(self, url, **kw):
        self.url = url

    def evaluate(self, js):
        if "location.href" in js:      # the _source_loaded probe script
            return {"main": False, "url": self.url, "text": self.body_text}
        return self.by_url.get(self.url, [])


class FakeSession:
    def __init__(self, cfg, by_url):
        self.cfg = cfg
        self.page_obj = FakePage(by_url)

    def start(self):
        return self

    def page(self):
        return self.page_obj

    def stop(self):
        pass


def _logged_in(fb, mode="A"):
    plan = account_mode.resolve(mode, state_root=str(fb.state), identity="tester")
    (Path(plan.read_profile) / "Default").mkdir(parents=True)
    return plan


def test_discover_keeps_addressable_containers_once(fb):
    plan = _logged_in(fb)
    by_url = {
        "https://www.facebook.com/groups/joins/": [
            {"href": "https://www.facebook.com/groups/111/", "text": "爬山社"},
            # the same container seen through a post link
            {"href": "https://www.facebook.com/groups/111/posts/999",
             "text": "爬山社"},
            {"href": "https://www.facebook.com/feed/", "text": "動態"},  # section
        ],
        "https://www.facebook.com/pages/?category=your_pages": [
            {"href": "https://www.facebook.com/mypage/", "text": "我的粉專"},
        ],
        "https://www.facebook.com/me/following": [
            {"href": "https://www.facebook.com/followedpage/", "text": "追蹤的粉專"},
        ],
    }
    res = disc.discover(
        {"plan": plan, "identity_cfg": {"locale": "zh-TW"},
         "pack": packs.resolve("facebook"), "headed": False},
        session_factory=lambda cfg: FakeSession(cfg, by_url),
        sleep=lambda s: None)
    assert res["errors"] == [], res
    got = res["found"]
    assert [c["key"] for c in got] == ["groups/111", "page/mypage",
                                      "page/followedpage"], got
    assert got[0]["membership"] == "joined"
    assert got[1]["membership"] == "owned"
    assert got[2]["membership"] == "followed"
    assert got[0]["name"] == "爬山社"


def test_discover_ignores_site_chrome_and_source_sections(fb):
    """The first live run (2026-12-10) harvested nine menu links — settings,
    privacy, careers, login, recover — as Page candidates, because the
    whole-document sweep met the site chrome and single-segment vanities
    passed the grammar. Chrome and wrong-shape rows must not survive the
    per-source filter even when the anchor list contains them."""
    plan = _logged_in(fb)
    chrome = [
        {"href": "https://www.facebook.com/settings/", "text": "設定"},
        {"href": "https://www.facebook.com/privacy/", "text": "隱私權"},
        {"href": "https://www.facebook.com/careers/", "text": "徵才"},
        {"href": "https://www.facebook.com/login.php", "text": "登入"},
        {"href": "https://www.facebook.com/recover/", "text": "忘記密碼"},
    ]
    by_url = {
        "https://www.facebook.com/groups/joins/": chrome + [
            # the list page's own section link collapses to groups/joins:
            # a group-shaped key with a non-numeric tail is not a group row
            {"href": "https://www.facebook.com/groups/joins/", "text": "你加入的社團"},
            {"href": "https://www.facebook.com/groups/222/", "text": "攝影社"},
        ],
        "https://www.facebook.com/pages/?category=your_pages": chrome + [
            {"href": "https://www.facebook.com/studiopage/", "text": "工作室粉專"},
        ],
        "https://www.facebook.com/me/following": chrome + [
            {"href": "https://www.facebook.com/trackedpage/", "text": "追蹤中粉專"},
            # the create-album chrome link measured live as a false Page:
            # /media/ is a site section, reserved before it can vanity-pass
            {"href": "https://www.facebook.com/media/set/create/",
             "text": "建立相簿"},
            # a followed PERSON by numeric profile: vanity-only rule keeps
            # the following source to Page-shaped candidates
            {"href": "https://www.facebook.com/profile.php?id=615000000000001",
             "text": "某個人"},
        ],
    }
    res = disc.discover(
        {"plan": plan, "identity_cfg": {"locale": "zh-TW"},
         "pack": packs.resolve("facebook"), "headed": False},
        session_factory=lambda cfg: FakeSession(cfg, by_url),
        sleep=lambda s: None)
    assert res["errors"] == [], res
    got = res["found"]
    assert [c["key"] for c in got] == ["groups/222", "page/studiopage",
                                      "page/trackedpage"], got


def test_a_list_page_with_no_main_content_is_an_honest_error(fb):
    """Measured live (2026-12-10): the joins URL served a chrome-only shell
    (no <main>) in a profile the server treated as logged out, and the old
    code harvested its menu links instead of saying the list never loaded.
    No main content after polling must raise, naming the login and the
    manual fallback — never return chrome as candidates."""
    plan = _logged_in(fb)
    with pytest.raises(ReadUnavailable) as e:
        disc.discover(
            {"plan": plan, "identity_cfg": {"locale": "zh-TW"},
             "pack": packs.resolve("facebook"), "headed": False},
            session_factory=lambda cfg: FakeSession(cfg, {}),
            sleep=lambda s: None)
    assert "no main content" in str(e.value), str(e.value)
    assert "login --read" in str(e.value), str(e.value)


def test_one_source_failing_keeps_the_other_sources_candidates(fb):
    """Measured live (2026-12-11): the groups list rendered and yielded its
    group, then the pages shell threw the whole run away. A failed source
    is now a note in `errors`, not a lost run: groups survive, pages is
    reported, and only an all-sources failure raises."""
    plan = _logged_in(fb)
    by_url = {
        "https://www.facebook.com/groups/joins/": [
            {"href": "https://www.facebook.com/groups/333/", "text": "登山社"},
        ],
        # pages URL absent: its page serves no main content (shell)
    }
    res = disc.discover(
        {"plan": plan, "identity_cfg": {"locale": "zh-TW"},
         "pack": packs.resolve("facebook"), "headed": False},
        session_factory=lambda cfg: FakeSession(cfg, by_url),
        sleep=lambda s: None)
    assert [c["key"] for c in res["found"]] == ["groups/333"], res
    # pages and following both absent from the fake: two per-source notes,
    # sources named, groups untouched
    assert [e["source"] for e in res["errors"]] == ["pages", "following"], res


def test_a_profile_nobody_logged_into_says_which_login(fb):
    plan = account_mode.resolve("A", state_root=str(fb.state), identity="tester")
    with pytest.raises(ReadUnavailable) as e:
        disc.discover({"plan": plan, "pack": packs.resolve("facebook")})
    assert "login --read" in str(e.value), str(e.value)


def test_a_loaded_but_empty_pages_list_is_not_an_error(fb):
    """Measured live (2026-12-11): the pages hub renders with no <main>
    landmark and an empty 'Pages you manage' section when the account
    manages nothing. That is a loaded page with an empty list — success,
    not a read failure (the old no-main check conflated the two)."""
    plan = _logged_in(fb)
    by_url = {
        "https://www.facebook.com/groups/joins/": [
            {"href": "https://www.facebook.com/groups/444/", "text": "園藝社"},
        ],
        "https://www.facebook.com/pages/?category=your_pages": [
            {"href": "https://www.facebook.com/settings/", "text": "設定"},
        ],
        "https://www.facebook.com/me/following": [
            {"href": "https://www.facebook.com/trackedpage/", "text": "追蹤中粉專"},
        ],
    }

    def factory(cfg):
        s = FakeSession(cfg, by_url)
        s.page_obj.body_text = "粉絲專頁 建立粉絲專頁 Meta Business Suite 你管理的粉絲專頁"
        return s

    res = disc.discover(
        {"plan": plan, "identity_cfg": {"locale": "zh-TW"},
         "pack": packs.resolve("facebook"), "headed": False},
        session_factory=factory, sleep=lambda s: None)
    assert res["errors"] == [], res
    assert [c["key"] for c in res["found"]] == \
        ["groups/444", "page/trackedpage"], res


class _StubPage:
    def __init__(self, info):
        self.info = info

    def evaluate(self, js):
        return self.info


def test_source_loaded_signals():
    loaded = disc._source_loaded
    assert loaded(_StubPage({"main": True, "url": "", "text": ""}), "pages")
    assert loaded(_StubPage(
        {"main": False, "url": "https://x/profile.php?sk=following",
         "text": ""}), "following")
    assert loaded(_StubPage(
        {"main": False, "url": "", "text": "建立粉絲專頁 你管理的粉絲專頁"}),
        "pages")
    assert not loaded(_StubPage(
        {"main": False, "url": "", "text": "English (US) 隱私權 條款"}),
        "pages")
    assert not loaded(_StubPage(
        {"main": False, "url": "", "text": ""}), "groups")


def test_the_verb_proposes_and_apply_adds(fb, monkeypatch):
    found = [{"key": "groups/1", "kind": "group",
              "url": "https://www.facebook.com/groups/1/", "name": "G",
              "membership": "joined", "found_on": "groups"}]
    monkeypatch.setattr(packs, "discover_containers", lambda spec: found)
    r = fb("scope", "discover", json=True)
    assert r.rc == 0 and r.json["found"] == found, r
    assert r.json["applied"] == []
    assert r.json["source_errors"] == [], r.json
    assert fb("scope", "list", json=True).json["scope"] == [], \
        "the verb wrote without --apply"
    r = fb("scope", "discover", "--apply", json=True)
    assert r.rc == 0 and r.json["applied"][0]["created"] is True, r
    assert [c["key"] for c in fb("scope", "list", json=True).json["scope"]] \
        == ["groups/1"]


def test_the_verb_reports_a_partial_source_failure_without_losing_found(fb,
                                                                       monkeypatch):
    """The verb carries per-source errors in its payload and its human
    lines, while the found candidates stay apply-able: a dead pages list
    must not take the groups it did find down with it."""
    found = [{"key": "groups/9", "kind": "group",
              "url": "https://www.facebook.com/groups/9/", "name": "G9",
              "membership": "joined", "found_on": "groups"}]
    errors = [{"source": "pages", "error": "no main content served"}]
    monkeypatch.setattr(packs, "discover_containers",
                        lambda spec: {"found": found, "errors": errors})
    r = fb("scope", "discover", json=True)
    assert r.rc == 0, r
    assert r.json["found"] == found, r.json
    assert r.json["source_errors"] == errors, r.json
    human = fb("scope", "discover")
    assert "pages" in human.out and "could not be read" in human.out, \
        human.out


def test_discover_human_table_carries_the_source_column(fb, monkeypatch):
    """Fixed presentation (docs/deploy.md 呈現規格): the human table always
    shows name / kind / found_on / url so a reviewer can tell a joined
    group from a managed Page from a followed candidate at a glance —
    without it, the following source's people-shaped false positives are
    indistinguishable from real Pages in the printed list."""
    found = [{"key": "groups/5", "kind": "group",
              "url": "https://www.facebook.com/groups/5/", "name": "爬山社",
              "membership": "joined", "found_on": "groups"},
             {"key": "page/somepage", "kind": "page",
              "url": "https://www.facebook.com/somepage/", "name": "某粉專",
              "membership": "followed", "found_on": "following"}]
    monkeypatch.setattr(packs, "discover_containers", lambda spec: found)
    human = fb("scope", "discover")
    header, *rows = [ln for ln in human.out.splitlines() if ln.strip()]
    assert "found_on" in header, human.out
    assert any("爬山社" in r and "groups" in r for r in rows), human.out
    assert any("某粉專" in r and "following" in r for r in rows), human.out


def test_a_pack_without_discovery_says_so(fb, monkeypatch):
    monkeypatch.setattr(packs, "discover_containers", lambda spec: None)
    r = fb("scope", "discover")
    assert r.rc == 1, r
    assert "cannot" in (r.out + r.err), (r.out, r.err)


def test_the_anchor_script_parses(tmp_path):
    """JS_ANCHORS is the only browser-side logic discover has; a syntax
    slip there would only surface on a live page. Parse it with node when
    available (skipped where node is not installed, like the dashboard
    page check)."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("node not on PATH: JS syntax check cannot run here")
    f = tmp_path / "anchors.js"
    f.write_text("const JS_ANCHORS = " + disc.JS_ANCHORS + ";\n",
                 encoding="utf-8")
    r = subprocess.run([node, "--check", str(f)], capture_output=True,
                       text=True, timeout=60)
    assert r.returncode == 0, r.stderr
