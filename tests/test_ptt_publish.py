"""M1-c: a PTT send, and the read-back that decides whether it may be retried.

Provider-level checks against a stub PyPtt — no network, no credentials, no
2FA. What they pin down is the one promise that matters on the write side: the
answer distinguishes *landed* from *cannot tell*, and "cannot tell" is its own
answer rather than a synonym for either other one.

What is deliberately NOT proven here, and must not be read as proven:

* the deployment seam. `writers.py:211` turns an unverified send into
  needs_human with a warning against blind retry — that branch is real, and
  facebook's scripted fake writer exercises it today — but no PTT deployment has
  been run through it end to end. That link is the first thing the next round
  adds, and until it exists the claim "a PTT send that cannot be confirmed
  becomes a human's job" is proven at the provider seam plus the core branch,
  not at the deployment seam.
* any live write at all, 2FA included (`docs/DEFERRED-NEXT-ROUND.md` D7).
  Nothing here contacted PTT; the stub's exception classes are local, and the
  class NAMES are pinned to the installed package by
  `tests/test_ptt_live.py::_exc_names`, which reads them off the real thing —
  a list here that drifted from PTT's actual answers would still translate,
  which is exactly why that guard lives there and not in this file.
"""

import soc.platforms.ptt
from conftest import cfg_text
from soc.core import packs
from soc.core import config as cfg_mod
from soc.core import providers as providers_mod
from soc.core.providers.base import (Action, Ctx, NeedsHuman, ProviderError,
                                     SendResult, Target)
from soc.core.state import State
from soc.core.shared.queue.store import Store
from soc.core.writers import Writers
from soc.platforms.ptt.write import publish
from soc.platforms.ptt.write.publish import PttWriter

# `PTT_TABLES` is imported inside the check that needs it, not here: importing
# that module pulls PyPtt into this process, and tests/test_ptt_ingest.py
# asserts the ingest path never touched PyPtt — a property of the whole process's
# sys.modules, so a file-scope import here made the two files order-dependent
# against each other (green in one order, red in another). Also note that the two
# pack test files define a `ptt_pack` fixture of the same name that answer to
# different types, and at least one registers a synthetic pack under the real id
# — so this file uses its own fixture below instead of borrowing that name.
import pytest


@pytest.fixture
def ptt_registered():
    """The shipped PTT pack, registered for this check only, then removed."""
    packs.register("ptt", "soc.platforms.ptt:Pack", replace=True)
    yield
    packs.unregister("ptt")

# Local stand-ins named exactly as PTT answers. The names are what the shared
# translation keys on (`type(e).__name__`), and they are verified against the
# installed package over in test_ptt_live.py.
class NoFastComment(Exception):
    pass


class WrongIDorPassword(Exception):
    pass


class TwoFactorAuthRequired(Exception):
    pass


class CommentTypeStub:
    PUSH, BOO, ARROW = "PUSH-type", "BOO-type", "ARROW-type"


class ModuleStub:
    API = staticmethod(lambda: None)
    CommentType = CommentTypeStub()
    __version__ = "stub"


class ApiStub:
    """Records what the writer asked PTT to do, and scripts the two answers
    that decide everything: whether `get_post` works, and what it returns."""

    def __init__(self, comments=None, get_raises=None, comment_raises=None,
                 login_raises=None):
        self.comments = comments
        self.get_raises = get_raises
        self.comment_raises = comment_raises
        self.login_raises = login_raises
        self.pushed = []          # (board, ctype, content, aid, index)
        self.gets = 0             # read-back calls

    def login(self, **kw):
        if self.login_raises:
            raise self.login_raises

    def comment(self, board, comment_type, content, aid=None, index=0):
        if self.comment_raises:
            raise self.comment_raises
        self.pushed.append((board, comment_type, content, aid, index))

    def get_post(self, board, aid=None, index=None):
        self.gets += 1
        if self.get_raises:
            raise self.get_raises
        return {"board": board, "aid": aid, "comments": self.comments or []}


def writer(api, **opts):
    ctx = Ctx(identity="personal-1", kind="write", name="ptt",
              opts=dict(opts), secrets={"ptt_id": "someone",
                                        "ptt_pw": "hunter2"})
    w = PttWriter(ctx)
    mod = ModuleStub()
    mod.API = lambda: api
    w._mod = mod                  # the lazy import seam: no PyPtt, no network
    return w


TARGET = Target(url="https://www.ptt.cc/bbs/Gossiping/M.1750000000.AAA.html",
                external_id="M.1750000000.AAA", container="board/gossiping")


def action(kind="push", text="推 這個我真的有讀過", aid=None):
    return Action(id=7, kind=kind, text=text, reaction="LIKE",
                  target=Target(url=TARGET.url, container=TARGET.container,
                                external_id=aid if aid is not None
                                else TARGET.external_id),
                  identity="mysent")


# ------------------------------------------------------------------ the wire
def test_the_push_path_is_pyttts_single_push_primitive():
    """One call, and the right one: `comment(board, CommentType, text, aid,
    index)` — PTT's 推 / 嗆 / single arrow are the same primitive."""
    landed = [{"content": "推 這個我真的有讀過", "ip": "1.2.3.4"}]
    api = ApiStub(comments=landed)
    res = writer(api).send(action())
    assert api.pushed == [("gossiping", CommentTypeStub.PUSH,
                           "推 這個我真的有讀過", "M.1750000000.AAA", 0)], \
        api.pushed
    assert res.status == "ok", res.note
    assert res.ref == "M.1750000000.AAA"
    assert api.gets == 1, "a confirmed answer must have come from a re-read"


def test_a_send_that_cannot_be_read_back_is_unverified_never_ok():
    """The write returned. That is NOT the same as the comment existing.

    This is the check the whole file exists for: PyPtt's write methods report
    success by returning None, so "it did not raise" is exactly where an
    unconfirmed send hides. A failed read-back must not be turned into an
    exception either, because the queue would then put the same line on the
    wire a second time.
    """
    api = ApiStub(get_raises=OSError("board page would not load"))
    res = writer(api).send(action())
    assert res.status == "unverified", res.note
    assert res.ref == "M.1750000000.AAA"
    assert "already" in res.note and "resend" in res.note, res.note


def test_a_read_back_that_finds_nothing_is_unverified_too():
    """The list came back and the text is absent: not a failure, and not a
    licence to resend. It may have landed in a shape this box has never read."""
    api = ApiStub(comments=[{"content": "推 別人早就講過的", "ip": "9.9.9.9"}])
    res = writer(api).send(action())
    assert res.status == "unverified", res.note
    assert "field names" in res.note, res.note


def test_a_comment_row_we_can_read_is_enough_to_call_it_landed():
    """The scan is deliberately loose — PTT's comment field names have never
    been read by this box (`get_post` needs a login). Keying on one guessed
    name would report "not there" every single time, which would turn every
    send into a human's job. The looseness is a decision, not an oversight."""
    api = ApiStub(comments=[
        {"author": "someone", "text": "嗆 先講好的在後頭"},
        {"author": "other", "text": "推 這個我真的有讀過"},
    ])
    res = writer(api).send(action())
    assert res.status == "ok", res.note
    assert "position 1" in res.note, res.note


def test_turning_read_back_off_is_the_operators_own_risk_and_says_so():
    """The first `[ptt]`-declared behavior this distribution actually obeys.

    The switch lives in `[providers.ptt]` because `Ctx` is handed to providers
    *instead of* the Config object (`providers/base.py:61`: "they must not
    reach into app config") — so a provider that read `[ptt]` directly would be
    reaching past its own contract. What is asserted here is both halves: the
    board is never re-read, and the answer says the unconfirmed risk is the
    operator's chosen one.
    """
    api = ApiStub(comments=[{"content": "推 這個我真的有讀過"}])
    res = writer(api, require_read_back=False).send(action())
    assert api.gets == 0, "read-back off means the board is not re-read"
    assert res.status == "ok"
    assert "require_read_back" in res.note and "false" in res.note, res.note


def test_the_provider_default_is_the_knob_the_pack_declared():
    """Two doors, one number: read-back defaults to on at the writer AND
    `[ptt] require_read_back` defaults to on for the operator, and nothing
    but this check keeps them from drifting — `config explain` would promise
    one thing while the writer did another, and both would print a green tick.

    The lookup is direct because the pack's shape is direct: `Pack.knobs()`
    returns {section: {key: entry}}, read off this pack, not guessed. An
    earlier version of this check scanned recursively for a shape the pack
    never had, found nothing, and its message blamed the pack for "no longer
    declaring" a knob that was sitting right there — a clever helper plus a
    confident message is how a reader ends up in the wrong file.
    """
    entries = soc.platforms.ptt.Pack.knobs()
    assert "ptt" in entries, sorted(entries)
    declared = entries["ptt"]["require_read_back"]["default"]
    assert declared is True, declared
    assert publish.READ_BACK_DEFAULT == declared, \
        "the provider default and the knob default drifted"

def test_kinds_this_round_does_not_send_are_refused_as_not_sent():
    """A kind nobody has agreed to is worse than a send that waits, so the
    answer must name the kind, say why, and — above all — say it was NOT sent.

    `post` needs the board's `[類別]` title_index, which needs a logged-in
    post_kind_list this box cannot reach; `give_money` takes a person, not an
    article. Inventing those calls offline would have produced a write nobody
    signed off on, and a message that merely failed would have read as if a
    partial write had happened.
    """
    api = ApiStub()
    for kind in publish.NOT_YET:
        assert kind not in PttWriter(Ctx(identity="i", name="ptt",
                                         secrets={})).capabilities()
    try:
        writer(api).send(action(kind="post"))
    except ProviderError as e:
        assert str(e).startswith("precondition:"), str(e)
        assert "NOT been sent" in str(e), str(e)
        assert api.pushed == [], "a refused kind must not reach the wire"
    else:
        raise AssertionError("a declared-but-unwired kind sent anyway")


def test_a_rate_limit_on_a_push_is_rate_limited_and_nobody_sleeps(monkeypatch):
    """The board's minimum push interval is PTT's own `NoFastComment`.

    Sleeping here would move pacing into the wrong layer: the queue already
    decides when to come back, and a provider that naps inside a round holds
    the round open and hides how long it waited. The assertion is measured —
    `time.sleep` is patched and counted — not an intention.
    """
    import soc.core.pacer as pacer_mod
    slept = []
    monkeypatch.setattr(pacer_mod.time, "sleep", lambda s: slept.append(s))
    monkeypatch.setattr("time.sleep", lambda s: slept.append(s))
    api = ApiStub(comment_raises=NoFastComment("太快了"))
    try:
        writer(api).send(action())
    except ProviderError as e:
        assert str(e).startswith("rate_limited:"), str(e)
    else:
        raise AssertionError("a rate limit came back as a claim of success")
    assert slept == [], "the writer slept inside the call: " + repr(slept)


def test_wrong_credentials_on_a_write_are_a_human_job_not_a_retry():
    """`WrongIDorPassword` must not be translated as "try again later".

    An agent that reads a retry hint will hammer the login endpoint until PTT
    answers `LoginTooOften`, and then the log shows a rate-limit problem that
    was never the actual one. The reason word is the fix, and the direction
    word tells which half of the session broke: a failure during a *write*
    says so, or a reader would go fix the read path.
    """
    api = ApiStub(login_raises=WrongIDorPassword("密碼不對"))
    try:
        writer(api).send(action())
    except ProviderError as e:
        assert str(e).startswith("needs_credentials:"), str(e)
        assert "write.login" in str(e), str(e)
        assert "read.login" not in str(e), str(e)
    else:
        raise AssertionError("bad credentials were reported as a successful send")


def test_two_factor_on_a_write_is_never_a_prompt(monkeypatch):
    """A scheduled round has nobody at a keyboard, and PTT only detects 2FA —
    the code comes from a human. `input()` is rigged to explode here: a
    provider that prompted would otherwise hang an unattended round silently,
    which is the worst possible failure mode for a queue."""
    def boom(*a, **k):
        raise AssertionError("a provider must never wait for input mid-round")

    monkeypatch.setattr("builtins.input", boom)
    api = ApiStub(login_raises=TwoFactorAuthRequired("兩步驟驗證"))
    try:
        writer(api).send(action())
    except ProviderError as e:
        assert str(e).startswith("needs_human:"), str(e)
    else:
        raise AssertionError("two-factor was treated as a retryable failure")


def test_a_push_without_an_article_id_is_refused_before_the_wire():
    """PTT pushes are attached to one article; there is no "push to a board".

    The core would happily hand over a row whose source had no URL, and the
    old facebook mapper gives such a row an empty external id — so the writer
    refuses and says which half to fix (the ingest, or send it by hand) rather
    than pushing at an empty id and letting PyPtt guess which article to pick.
    """
    api = ApiStub()
    try:
        writer(api).send(action(aid=""))
    except ProviderError as e:
        assert str(e).startswith("precondition:"), str(e)
        assert "aid" in str(e), str(e)
        assert api.pushed == []
    else:
        raise AssertionError("a push with no article id reached PTT")


def test_the_writer_and_reader_share_one_session_and_one_language():
    """The DRY proof, behavioural rather than a sentence in a docstring.

    M1-b half 2 removed 66 duplicated lines and said so; M1-c moves the
    credential plumbing and the failure translation to one base class
    (`providers/__init__.py:PttSession`) because two ladders drift the first
    time one gains an exception class. If either side had copied the block,
    these attribute identities would differ and the copy would drift in silence.
    """
    from soc.platforms.ptt.session import PttSession
    from soc.platforms.ptt.read import live
    for hook in ("_api", "_call", "_pyptt", "_board"):
        assert getattr(PttWriter, hook) is getattr(PttSession, hook), hook
        got = getattr(publish.PttWriter, hook), getattr(live.PttReader, hook)
        assert got[0] is got[1], hook
    assert PttWriter._direction == "write"
    assert live.PttReader._direction == "read"


def test_the_registered_writer_is_a_writer_and_the_readers_stay_readers():
    """Registration is `pyproject.toml`'s business, checked where the truth
    lives. The M1-b lesson: asserting about a substring of prose here would
    only prove the prose. And the writers block is exactly one entry — claiming
    a writer for `post`/`mail`/`delete` would advertise a promise this round
    did not build.
    """
    from pathlib import Path
    text = Path("pyproject.toml").read_text(encoding="utf-8")
    assert ('ptt = "soc.platforms.ptt.write.publish:PttWriter"'
            in text), "the PTT writer is not registered"
    assert 'soc.platforms.ptt.read.file_import:PttFileReader' \
        in text, "the offline reader lost its registration"
    assert 'ptt = "soc.platforms.ptt.read.live:PttReader"' in text
    writers = text.split('[project.entry-points."soc.writers"]')[1]
    ptt_lines = [ln for ln in writers.splitlines()
                 if ln.strip().startswith("ptt =")]
    assert len(ptt_lines) == 1, ptt_lines   # exactly one PTT writer


def test_an_unconfirmed_send_becomes_a_human_job_in_the_send_path(tmp_path,
                                                                  monkeypatch,
                                                                  ptt_registered):
    """The link the 2026-07 incident actually needed: the PTT provider's
    `unverified` answer reaches the core branch that refuses a blind retry.

    Proven at the send path, because that is where the decision is made — and
    deliberately NOT as a whole CLI round. `Writers` is built directly, which
    bypasses consent on purpose: consent belongs to the round (`step` ORs it
    into `no_send`, soc/core/step.py:56-60), and a bypassed consent must never
    be mistaken for a deployment that has one. No shipped config binds a PTT
    writer to a kind yet either. So the wide claim "a scheduled PTT round will
    do this" is NOT made here — it becomes true when a PTT deployment ships
    `[write] push = "ptt"`, which is the next slice. What is claimed here is
    narrower and true: the provider's three-way answer reaches the branch, the
    action becomes a human's job, and the provider's own words travel with it.

    Those words matter. The core's old sentence said "in the DOM" and told the
    reader to "look at the profile" — Facebook's platform speaking through a
    PTT answer, which would have sent a human to open a Facebook profile
    instead of the article. Where to look is the provider's sentence to write,
    exactly as the byte budget and the container grammar are the pack's, and
    that removal is asserted here rather than trusted: no facebook writer ever
    produced `unverified` (grep shows browser/api always answer "ok"), so
    nothing loses the hint by moving it down a layer.
    """
    home = tmp_path / "ptt-send"
    home.mkdir()
    from test_ptt_pack import PTT_TABLES          # see the note at the top
    # In-process registration of the writer, for the same reason the two readers
    # are registered in tests/test_ptt_live.py and test_ptt_ingest.py: on this
    # box entry-point metadata can come from a stale egg-info, so a name added to
    # pyproject.toml is not automatically visible to this process. The
    # registration itself is asserted separately, from the file's text, by the
    # check above — patching BUILTIN here is plumbing, not the claim.
    monkeypatch.setitem(
        providers_mod.BUILTIN["write"], "ptt",
        "soc.platforms.ptt.write.publish:PttWriter")
    conf = home / "config.toml"
    conf.write_text(cfg_text(tables_extra=PTT_TABLES,
                             write_extra='push = "ptt"\n'),
                    encoding="utf-8")
    cfg = cfg_mod.load(config=str(conf), state=str(home / "state"))
    st = State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
    store = Store(str(cfg.paths.db))
    hub = Writers(cfg, st, store=store, no_send=False)

    api = ApiStub(get_raises=OSError("the board page would not load"))
    monkeypatch.setattr(PttWriter, "_api", lambda self: api)

    action_id = hub.enqueue(kind="push", text="推 這個我真的有讀過",
                            target={"url": TARGET.url,
                                    "external_id": TARGET.external_id,
                                    "container": TARGET.container})
    row = store.get(action_id)
    assert row is not None and row.kind == "push", row
    try:
        hub.executor(row)()
    except NeedsHuman as e:
        assert "double-post" in str(e), str(e)
        assert "could not verify" in str(e), str(e)
        assert "already" in str(e), \
            "the provider's own explanation must travel to the human: " + str(e)
        assert "profile" not in str(e), \
            "a PTT answer must not send a human to a Facebook profile: " + str(e)
    else:
        raise AssertionError("an unconfirmed send came back as a success")
    assert api.pushed, "the send has to have reached the wire before the doubt"
    assert api.gets == 1, "and it has to have tried to read the board back"
    hub.close()
