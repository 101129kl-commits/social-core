"""M1-b half 2: the live PTT reader, tested against a stand-in PyPtt.

No network, no PTT account: the module in `sys.modules` is a hand-built fake
whose classes are the real ones' names (verified against the installed PyPtt —
the top-level `PyPtt` re-exports its exception classes, `API.__init__` takes
`**kwargs`, `get_post_list(board, limit, offset)` pages by offset, and pushes
ride inside `get_post` as `PostField.comments`).

Three promises the provider exists to keep, each pinned by a check that would
fail loudly if the rule were broken:

  * a rate limit ends the read instead of sleeping through it — pacing and the
    read budget belong to `soc/core/readers.py`, and a provider that sleeps
    holds the round hostage while spending that budget standing still;
  * two-factor is a human job and never a prompt — an interactive `input()`
    inside a scheduled round hangs the tool with nobody watching, and PyPtt's
    `login` cannot answer 2FA at all (`docs/PTT-API.md` §1);
  * a failure arrives in words the core already owns (`rate_limited`,
    `network`, `needs_credentials`, `needs_human`, `out_of_scope`,
    `precondition` from `soc/core/result.py::REASONS`), because `Readers` sorts
    a failed read into four kinds and a provider cannot invent a fifth.

The mapping itself is tested in `tests/test_ptt_ingest.py`; what is pinned here
is that the live reader goes through that same single mapper, rather than
carrying a second copy that can drift.
"""

import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from soc.core import packs as packs_mod, providers as providers_mod
from soc.core.providers.base import (Ctx, ProviderError, ReadUnavailable,
                                     Target)
from soc.platforms.ptt.providers import rows as rows_mod

SPEC = "soc.platforms.ptt.providers.live:PttReader"
PACK_SPEC = "soc.platforms.ptt:Pack"
BOARD = "board/gossiping"
ROOT = Path(__file__).resolve().parents[1]


def _exc_names():
    """The exception classes the provider names, read off the installed PyPtt
    so this file cannot quietly invent a class PTT does not have.

    The tables moved to `providers/__init__.py` in M1-c: one classification for
    both directions, so a reader and a writer cannot drift into two different
    vocabularies. The test follows the tables to wherever they live — that is
    the point of reading them from the module instead of restating them here.
    """
    from soc.platforms.ptt.providers import (BOARD_MISSING, NEEDS_CREDENTIALS,
                                             NEEDS_HUMAN, TRANSIENT)
    return (sorted(TRANSIENT) + sorted(NEEDS_CREDENTIALS) + sorted(NEEDS_HUMAN)
            + sorted(BOARD_MISSING))


@pytest.fixture
def fake_pyptt(monkeypatch):
    """A stand-in `PyPtt` module: right names, right shapes, no network."""
    mod = types.ModuleType("PyPtt")
    mod.__version__ = "0-fake"

    class Err(Exception):
        pass

    for name in _exc_names():
        setattr(mod, name, type(name, (Err,), {}))

    class API:
        def __init__(self, **kwargs):
            pass

        def login(self, ptt_id="", ptt_pw="", kick_other_session=False):
            if ptt_pw == "2fa":
                raise mod.TwoFactorAuthRequired("two factor needed")
            if ptt_pw == "fast":
                raise mod.LoginTooOften("登入太頻繁")
            if ptt_pw == "wrong":
                raise mod.WrongIDorPassword("no such account")
            if ptt_pw == "gone":
                raise mod.ConnectionClosed("transport shed")

        def get_post_list(self, board, limit=20, offset=0):
            if board == "nowhere":
                raise mod.NoSuchBoard("board does not exist")
            return [{
                "board": board, "aid": "M.1700000000.A12.A0F.html",
                "author": "老王", "date": "2023-11-14",
                "title": "[问卦] 週六見面記得帶水果",
                "content": ["有沒有人要一起"],
                "url": "https://www.ptt.cc/bbs/Gossiping/"
                       "M.1700000000.A12.A0F.html",
                "comments": [
                    {"type": "→", "author": "老王", "content": "支持",
                     "ip": "1.2.3.4", "time": "10:31"},
                    {"type": "↓", "author": "㑮", "content": "噓",
                     "ip": "1.2.3.5", "time": "10:32"}],
            }][:limit]

        def get_post(self, board=None, aid=None, **kwargs):
            return self.get_post_list(board, 1, 0)[0]

    mod.API = API
    monkeypatch.setitem(sys.modules, "PyPtt", mod)
    monkeypatch.setitem(providers_mod.BUILTIN["read"], "ptt", SPEC)
    packs_mod.register("ptt", PACK_SPEC, replace=True)
    yield mod
    packs_mod.unregister("ptt")


def _reader(secrets=None, opts=None):
    ctx = Ctx(identity="tester", kind="read", name="ptt", opts=opts or {},
              secrets=secrets if secrets is not None else {}, paths=None,
              limits=None, kv=None, tz="Asia/Taipei")
    return providers_mod.build("read", "ptt", ctx)


def test_importing_the_live_reader_does_not_import_pyptt():
    """Module-import purity, measured in a fresh process. In this test session
    `sys.modules` already holds a fake PyPtt by the time other checks run, so
    an in-process assertion here would pass for reasons that have nothing to do
    with this file — the subprocess is what makes it mean something."""
    code = ("import sys, soc.platforms.ptt.providers.live as m; "
            "print('PyPtt' in sys.modules, bool(m.PttReader))")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                         capture_output=True, text=True, encoding="utf-8",
                         timeout=60).stdout.strip()
    assert out == "False True", out


def test_the_live_reader_maps_a_board_page_into_the_board(fake_pyptt):
    """Same container law as the offline reader, reached through PyPtt's own
    row shape: `PostField` carries `board`, so the container is the board and
    the article id never becomes one."""
    rows, _cur = _reader({"ptt_id": "u", "ptt_pw": "pw"}).read_feed(
        Target(container=BOARD), limit=5)
    assert [r["kind"] for r in rows] == ["post"], rows
    assert rows[0]["container"] == BOARD, rows
    assert rows[0]["external_id"] == "m.1700000000.a12.a0f.html", rows
    assert float(rows[0]["ts"]) > 1_500_000_000, rows


def test_pushes_under_an_article_are_two_events_in_the_live_reader_too(
        fake_pyptt):
    """PTT hangs pushes inside the article (`PostField.comments`), so the board
    and aid have to be copied down onto each one. Two pushes two minutes apart
    are two events here exactly as in the offline reader, because the id rule
    lives in one shared mapper — that is the point of checking it twice."""
    reader = _reader({"ptt_id": "u", "ptt_pw": "pw"})
    rows, _ = reader.read_feed(Target(container=BOARD), limit=5)
    pushes = reader.read_comments(Target(container=BOARD,
                                         external_id=rows[0]["external_id"]),
                                   limit=9)
    assert [p["kind"] for p in pushes] == ["comment", "comment"], pushes
    assert {p["author"] for p in pushes} == {"老王", "㑮"}, pushes
    assert len({p["external_id"] for p in pushes}) == 2, pushes
    assert all(p["container"] == BOARD for p in pushes), pushes


def test_a_rate_limit_ends_the_read_without_any_sleeping(fake_pyptt,
                                                         monkeypatch):
    """`LoginTooOften` / `UseTooManyResources` mean "not now". The answer is to
    stop this read and let the next round come back — not to sleep here, which
    would hold the round hostage and spend the read budget standing still. The
    check patches `time.sleep` and asserts it was never called, because
    "probably doesn't sleep" is not the same as measured not-sleeping."""
    calls = []
    monkeypatch.setattr(time, "sleep", lambda s: calls.append(s))
    reader = _reader({"ptt_id": "u", "ptt_pw": "fast"})
    with pytest.raises(ReadUnavailable) as e:
        reader.read_feed(Target(container=BOARD), limit=5)
    assert str(e.value).startswith("rate_limited"), str(e.value)
    assert "LoginTooOften" in str(e.value), str(e.value)
    assert not calls, f"the provider slept inside the read: {calls}"


def test_a_transport_shed_is_reported_as_network_not_a_mystery(fake_pyptt):
    """`ConnectionClosed` is PTT dropping the transport, not a bug in this
    reader. It has to arrive as `network` (retry later): a shed reported as an
    unknown failure teaches the operator nothing, and reported as a credential
    problem sends them to re-login for no reason at all."""
    reader = _reader({"ptt_id": "u", "ptt_pw": "gone"})
    with pytest.raises(ReadUnavailable) as e:
        reader.read_feed(Target(container=BOARD), limit=5)
    assert str(e.value).startswith("network"), str(e.value)
    assert "ConnectionClosed" in str(e.value), str(e.value)


def test_two_factor_is_a_human_job_and_never_a_prompt(fake_pyptt,
                                                      monkeypatch):
    """PyPtt detects 2FA and cannot answer it; and a scheduled round has nobody
    at a keyboard, so an `input()` here would hang forever. Both halves are
    asserted: the answer is `needs_human`, and prompting is made to blow up."""
    def boom(*a, **k):
        raise AssertionError("the provider prompted a human who is not there")

    monkeypatch.setattr("builtins.input", boom)
    reader = _reader({"ptt_id": "u", "ptt_pw": "2fa"})
    with pytest.raises(ProviderError) as e:
        reader.read_feed(Target(container=BOARD), limit=5)
    assert str(e.value).startswith("needs_human"), str(e.value)
    assert "TwoFactorAuthRequired" in str(e.value), str(e.value)


def test_credentials_are_named_not_assumed(fake_pyptt):
    """Credentials come from environment variables the operator names in
    `[providers.ptt] secret_env`, and the provider must say which name is
    missing rather than guessing a variable nobody declared. Guessing is how a
    deployment ends up reading an unrelated secret."""
    with pytest.raises(ProviderError) as e:
        _reader(None).read_feed(Target(container=BOARD), limit=5)
    assert "secret_env" in str(e.value), str(e.value)
    with pytest.raises(ProviderError) as e2:
        _reader({"ptt_id": "u", "ptt_pw": ""}).read_feed(
            Target(container=BOARD), limit=5)
    assert "needs_credentials" in str(e2.value), str(e2.value)
    assert "ptt_pw" in str(e2.value), str(e2.value)


def test_a_board_ptt_does_not_have_is_reported_as_scope(fake_pyptt):
    """A scope naming a board that does not exist is a deployment mistake, not
    a read failure to retry: retrying a board that is not there is how a
    patrol burns its budget forever on the same typo."""
    reader = _reader({"ptt_id": "u", "ptt_pw": "pw"})
    with pytest.raises(ProviderError) as e:
        reader.read_feed(Target(container="board/nowhere"), limit=5)
    assert str(e.value).startswith("out_of_scope"), str(e.value)


def test_wrong_credentials_are_a_human_job(fake_pyptt):
    """`WrongIDorPassword` is not something the tool can fix by trying again,
    and it must not be reported as a transient network answer — an agent that
    reads "retry later" will hammer the login endpoint until PTT starts
    answering `LoginTooOften`, which then looks like a different problem."""
    reader = _reader({"ptt_id": "u", "ptt_pw": "wrong"})
    with pytest.raises(ProviderError) as e:
        reader.read_feed(Target(container=BOARD), limit=5)
    assert str(e.value).startswith("needs_credentials"), str(e.value)


def test_a_box_without_the_extra_gets_an_install_command_not_a_traceback(
        fake_pyptt):
    """PyPtt is an optional extra. When a deployment binds a read purpose to
    `ptt` and the box has no PyPtt, the answer is a deployment finding naming
    the install command — an ImportError out of a round would break the rule
    that a read failure never breaks the round."""
    monkey = pytest.MonkeyPatch()
    monkey.setitem(sys.modules, "PyPtt", None)     # `import PyPtt` -> ImportError
    try:
        with pytest.raises(ProviderError) as e:
            _reader({"ptt_id": "u", "ptt_pw": "pw"}).read_feed(
                Target(container=BOARD), limit=5)
    finally:
        monkey.undo()
    assert "social-core[ptt]" in str(e.value), str(e.value)
    assert str(e.value).startswith("precondition"), str(e.value)


def test_the_live_reader_claims_only_what_it_can_answer(fake_pyptt):
    """Binding a purpose it has not earned is a visible finding, never a quiet
    fallback — and its offline `health()` says plainly that it did not probe
    the network, so a green `ok` here is never read as "PTT is reachable"."""
    reader = _reader({"ptt_id": "u", "ptt_pw": "pw"})
    assert reader.capabilities() == {"feed", "comments"}, \
        reader.capabilities()
    with pytest.raises(ProviderError) as e:
        reader.read_replies(limit=5)
    assert str(e.value).startswith("precondition"), str(e.value)
    with pytest.raises(ProviderError) as e:
        reader.read_profile(Target(name="user/x"))
    assert str(e.value).startswith("precondition"), str(e.value)
    h = reader.health()
    assert h["ok"] is True and "not probed" in h["note"], h


def test_both_readers_route_through_the_one_mapper(fake_pyptt, monkeypatch):
    """The single-home claim, tested rather than asserted in a docstring: both
    readers call through `providers/rows.py`, so a fix cannot land in one and
    leave the other misfiling rows. A spy makes the claim observable; without
    it, "they share a mapper" would be a sentence about the source, not a
    behaviour anyone checks."""
    seen = []
    real = rows_mod.map_row

    def spy(pack, raw):
        seen.append(str(raw.get("kind") or "?"))
        return real(pack, raw)

    monkeypatch.setattr(rows_mod, "map_row", spy)
    monkeypatch.setitem(providers_mod.BUILTIN["read"], "ptt_file",
                        "soc.platforms.ptt.providers.file_import:"
                        "PttFileReader")
    off = providers_mod.build("read", "ptt_file", Ctx(
        identity="tester", kind="read", name="ptt_file",
        opts={"file": (ROOT / "tests" / "fixtures" /
                       "ptt_rows.jsonl").as_posix()},
        secrets={}, paths=None, limits=None, kv=None, tz="Asia/Taipei"))

    # Each reader proven on its own, so an empty list means that reader grew a
    # copy of the mapping rather than "both readers called it, probably".
    del seen[:]
    off.read_feed(Target(container=BOARD), limit=4)
    offline = list(seen)
    assert offline, "ptt_file read rows without the shared mapper"

    del seen[:]
    _reader({"ptt_id": "u", "ptt_pw": "pw"}).read_feed(
        Target(container=BOARD), limit=5)
    assert seen, "ptt read rows without the shared mapper"
