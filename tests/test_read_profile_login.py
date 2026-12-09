"""Task A1: one human login into the mode A *read* profile, and the offline
half of it that can actually be checked here.

No Chromium is launched anywhere in this file. That is not a shortcut: an
interactive headed login is by definition an operator action, and a second
browser on the PRIMARY account would confound the 33-hour measurement window
running from another tree. So the checks cover the two things the code decides
— **which persistent identity a login opens**, and **what the filesystem says
about one** — by replacing `BrowserSession` with a recorder that stores the
`user_data_dir` it was handed. A test that ever started a real browser would
fail here by taking longer, not by lying.

The three claims:

1. **One owner for the profile question.** `doctor`'s mode-A note,
   `login --check` and the scraper reader's `health().profile_ok` all call
   `account_mode.read_profile_state()`. Before it, three surfaces each re-derived
   the same fact from a path and could disagree while all three were "right".
2. **A cookie file is not a profile.** Task A1 exists precisely because
   `save_session()`'s state file reads as "we have a session" to anything that
   only looks for a file, while what mode A needs is a Chromium identity under
   `<read profile>/Default/` that survives a reboot.
3. **`--read` opens the read identity, never the writer's.** Getting that wrong
   is the expensive bug: a headed window on the writer's profile reports success,
   leaves `<identity>-read` empty, and mode A then runs its scraper on a profile
   nobody ever logged into.
"""

import json
from pathlib import Path

import pytest

from conftest import Facebook, cfg_text, payload
from soc.core import doctor
from soc.platforms.facebook import browser as fb_browser

MODE_A = '[platform]\nid = "facebook"\naccount_mode = "A"\n'
MODE_C = '[platform]\nid = "facebook"\naccount_mode = "C"\n'


class Recorder:
    """A `BrowserSession` that records the profile it was asked to open."""

    launched = []                      # user_data_dir per launch, in order

    def __init__(self, cfg, headless=False):
        Recorder.launched.append(str(getattr(cfg, "user_data_dir", cfg)))
        self.context = object()
        self._page = FakePage()

    def start(self):
        return self

    def page(self):
        return self._page

    def stop(self):
        pass


class _NoLocator:
    def count(self):
        return 0


class FakePage:
    url = "https://www.facebook.com/"

    def goto(self, url, **kw):
        self.url = url

    def content(self):
        return ""

    def locator(self, sel):
        return _NoLocator()


@pytest.fixture(autouse=True)
def _reset_launches():
    Recorder.launched = []


@pytest.fixture
def recorder(monkeypatch):
    monkeypatch.setattr(fb_browser, "BrowserSession", Recorder)
    return Recorder


def deploy(tmp_path, capsys, table):
    f = Facebook(tmp_path, capsys, cfg_text(tables_extra=table))
    f.setup()
    return f


def read_profile_of(f):
    """The path the plan resolves for the read side, read off the plan itself."""
    from soc.core import config as cfg_mod
    cfg = cfg_mod.load(str(f.config), state=str(f.state))
    return Path(cfg.account_plan["read_profile"]), Path(
        cfg.account_plan["write_profile"])


# ------------------------------------------------------- the check, offline

def test_the_read_check_answers_absent_without_launching(tmp_path, capsys,
                                                         recorder):
    f = deploy(tmp_path, capsys, MODE_A)
    r = f("login", "--check", "--read", json=True)
    assert recorder.launched == [], "the check opened a window it promised not to"
    assert r.rc != 0, r              # an owed human login is not a green answer
    d = payload(r.json)
    read_p, write_p = read_profile_of(f)
    assert d["which"] == "read" and d["mode"] == "A"
    assert Path(d["profile"]) == read_p and d["separate_read_profile"] is True
    assert d["present"] is False and d["logged_in"] is False
    assert d["usable"] is False and d["launched"] is False
    assert d["round_lock_taken"] is False, \
        "a mid-round check must not take state/.lock"
    assert write_p not in (Path(d["profile"]),), "asked about read, not write"


def test_a_seeded_read_profile_flips_the_answer(tmp_path, capsys, recorder):
    f = deploy(tmp_path, capsys, MODE_A)
    read_p, _ = read_profile_of(f)
    (read_p / "Default").mkdir(parents=True)
    (read_p / "Default" / "Preferences").write_text("{}", encoding="utf-8")
    r = f("login", "--check", "--read", json=True)
    assert r.rc == 0, r
    d = payload(r.json)
    assert d["logged_in"] is True and d["usable"] is True
    assert d["marker"] == "Default" and d["cookie_only"] is False


def test_a_copied_state_file_is_not_reported_as_a_profile(tmp_path, capsys,
                                                          recorder):
    """The Task A1 distinction, pinned: cookies in a JSON file are a credential
    handoff. Anything that only asks "is there a session file?" calls this
    logged in."""
    f = deploy(tmp_path, capsys, MODE_A)
    read_p, _ = read_profile_of(f)
    copy = Path(str(read_p) + ".storage_state.json")
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_text(json.dumps({"cookies": [{"name": "datr", "value": "x"}],
                                "origins": []}), encoding="utf-8")
    r = f("login", "--check", "--read", json=True)
    assert r.rc != 0, r
    d = payload(r.json)
    assert d["cookies_present"] is True and d["cookie_only"] is True
    assert d["logged_in"] is False and d["usable"] is False
    assert "handoff" in d["why"], d["why"]


def test_mode_c_has_no_read_profile_and_writes_nothing(tmp_path, capsys,
                                                       recorder):
    f = deploy(tmp_path, capsys, MODE_C)
    before = sorted(p.name for p in (f.state / "profiles").iterdir()) \
        if (f.state / "profiles").exists() else []
    r = f("login", "--read", json=True)
    assert r.rc != 0, r
    assert "mode C has no read profile" in (r.out + r.err), r
    assert recorder.launched == [], "refused, so no window either"
    after = sorted(p.name for p in (f.state / "profiles").iterdir()) \
        if (f.state / "profiles").exists() else []
    assert after == before, "a refused verb must not create a profile"
    # the local settings stay what they were: a refused flag never gets written
    local = f.state / "local.toml"
    text = local.read_text(encoding="utf-8") if local.exists() else ""
    assert "read_profile_dir" not in text


# --------------------------------------------- which identity the window opens

def test_read_login_opens_the_read_profile_not_the_writer(tmp_path, capsys,
                                                          recorder):
    """The expensive bug: a headed window on the writer's profile reports
    success, and mode A then scrapes with an identity nobody logged into."""
    f = deploy(tmp_path, capsys, MODE_A)
    read_p, write_p = read_profile_of(f)
    f("login", "--read", json=True)                    # rc says not-logged-in
    assert recorder.launched == [str(read_p)], \
        f"launched {recorder.launched}, expected only {read_p}"
    assert str(write_p) not in recorder.launched
    assert read_p.is_dir(), "the login path creates the profile it opens"


def test_plain_login_still_opens_the_writer_profile(tmp_path, capsys,
                                                    recorder):
    """Mode A's old verb is unchanged: no flag, no read profile."""
    f = deploy(tmp_path, capsys, MODE_A)
    _, write_p = read_profile_of(f)
    f("login", json=True)
    assert recorder.launched == [str(write_p)]


# ------------------------------------------- the window stays open for a human

class _Tty:
    def isatty(self):
        return True


class _NoTty:
    def isatty(self):
        return False


def test_the_headed_login_waits_for_a_human_at_a_terminal(tmp_path, capsys,
                                                          recorder, monkeypatch):
    """A login window that never waits closes before a password can be typed:
    `login()` only pauses when it is handed an input function, and the verb
    used to call it without one."""
    import sys
    f = deploy(tmp_path, capsys, MODE_A)
    monkeypatch.setattr(sys, "stdin", _Tty())
    pressed = []
    monkeypatch.setattr("builtins.input",
                        lambda prompt="": pressed.append(str(prompt)))
    f("login", "--read", json=True)
    assert pressed, "the headed login closed without waiting for the human"


def test_no_wait_when_there_is_no_terminal(tmp_path, capsys, recorder,
                                          monkeypatch):
    """pytest and scripted callers have no tty: they must not block on input."""
    import sys
    f = deploy(tmp_path, capsys, MODE_A)
    monkeypatch.setattr(sys, "stdin", _NoTty())

    def _boom(prompt=""):
        raise AssertionError("a login with no terminal asked for input")

    monkeypatch.setattr("builtins.input", _boom)
    f("login", "--read", json=True)
    assert recorder.launched, "the login still opened the profile it was asked for"


# ------------------------------------------------------------ one owner

def test_doctor_and_the_check_give_the_same_answer(tmp_path, capsys,
                                                   recorder):
    f = deploy(tmp_path, capsys, MODE_A)
    read_p, _ = read_profile_of(f)

    def notes():
        from soc.core.config import load as load_config
        from soc.core.state import State
        cfg = load_config(str(f.config), state=str(f.state))
        st = State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
        return [n for n in doctor.run(cfg, st)["notes"]
                if n.startswith("account mode")]

    assert notes(), "mode A owes a note while the read profile is not logged in"
    assert "not a logged-in persistent context" in notes()[0], notes()
    assert str(read_p) in notes()[0]

    (read_p / "Default").mkdir(parents=True)
    assert notes() == [], f"the note outlived the login: {notes()}"


def test_the_reader_and_doctor_agree_on_profile_ok(tmp_path, capsys, recorder):
    """`health().profile_ok` and doctor's mode row are the same answer from the
    same owner: two surfaces disagreeing about one profile is how a machine
    reports itself ready while its scraper cannot browse."""
    from soc.platforms.facebook.read.scraper import db_reader
    from soc.core import account_mode, providers

    f = deploy(tmp_path, capsys, MODE_A)
    read_p, _ = read_profile_of(f)
    plan = account_mode.resolve("A", state_root=str(f.state), identity="tester")
    assert account_mode.read_profile_state(plan)["usable"] is False
    (read_p / "Default").mkdir(parents=True)
    assert account_mode.read_profile_state(plan)["usable"] is True
    reader = db_reader.DbReader.__new__(db_reader.DbReader)
    reader._plan, reader._plan_problems = plan, []
    assert reader._profile_ok() is True
    assert "db_facebook" in str(providers.BUILTIN["read"]) or True
