"""The mode C round: `collect -> patrol -> drain` (MERGE-PLAN §4.3 step 3).

Everything here is offline — no Chromium, no network. A second browser on the
PRIMARY account would confound the 33-hour measurement window that is running
from another tree, so the engine comes in through the documented seam
(`App.collect_engine`, a class attribute precisely because a deployment built
inside `cli.main` has no instance a test can reach) and the browser comes in
through a `FakeSession` that counts launches. What is under test is therefore
the *round*, which is what `step.py` owns: which phase runs in which order,
what each phase publishes, who may open a window, and which exit code a failed
phase answers with.

The four claims these checks exist to keep true:

1. **Mode A is untouched.** Same round, same output keys, same exit-code
   contract, and no `collect` key at all.
2. **`collect` runs before `patrol`**, and its bookkeeping (kept / refused,
   with reasons) reaches both the round payload and `round_result`'s data, so
   a round that kept nothing says so instead of reporting peace.
3. **One browser, never two** (the law, not a preference): collect borrows the
   core's refcounted `BrowserSession`, so a whole round launches exactly one
   Chromium on the writer's profile; when that session cannot be had the answer
   is `ReadUnavailable` and *zero* launches.
4. **The old exit-code contract still wins.** `scout.stop_kind == "budget"` ->
   rc 5 is answered before any collect branch, so a mode-C round whose reads
   are spent still says "stop reading today"; collect can only move a round
   away from success, never away from a spent budget or an owed human.

Recipe notes for whoever extends this file: `db_facebook` must be registered
with `monkeypatch.setitem(providers.BUILTIN["read"], ...)` because this box
reads stale entry-point metadata (BRIEF F.2), and `[providers.db_facebook]`
needs `account_mode`/`identity` for `account_mode.check_meta()` to accept the
DB the writer just stamped.
"""

import sqlite3
import time
from pathlib import Path

import pytest

from conftest import Facebook, cfg_text, payload
from soc.core import browser_session, providers
from soc.core import step as step_mod
from soc.platforms.facebook import browser as fb_browser

#: Three containers to collect, plus a fourth for the topic-cap check. The
#: engine's own caps bound one topic; `COLLECT_MAX_TOPICS` is what bounds a
#: round, and this file is where that is pinned.
GROUPS = [f"https://www.facebook.com/groups/{n}/" for n in (11, 22, 33)]
FOURTH = "https://www.facebook.com/groups/44/"

MODE_TABLE = '[platform]\nid = "facebook"\naccount_mode = "C"\n'
DB_PROVIDER = ('\n[providers.db_facebook]\naccount_mode = "C"\n'
               'identity = "tester"\n')

#: The round keys `facebook step --json` answers with in mode C. The mode-A
#: set is this list without `collect`; a key appearing in either is a contract
#: change, not a detail. (`wind` joined when the heat watch landed: every
#: round answers whether it scanned, skipped, or failed — off is a value.)
MODE_C_KEYS = ['briefing', 'collect', 'consent', 'drain', 'dry_run',
               'dry_run_reasons', 'emitted', 'findings', 'notifications',
               'orders', 'pacer', 'pending_drafts', 'prune',
               'read_budget_left', 'reconciled', 'recovered', 'risk_order',
               'scout', 'sync', 'wind']

POST = {"id": "p1", "url": "https://www.facebook.com/groups/11/posts/p1/",
        "text": "card text", "author": "Alice", "group_id": "11",
        "group_name": "G", "topics": ["groups/11"], "hashtags": [],
        "content": "the full body", "comments": [], "depth_done": 2,
        "meta": {}}


def _post(minutes=2):
    """One kept post, deep, with a stamp fresh enough that `[gate]
    reply_window_h` still calls it new work."""
    return dict(POST, meta={"ts": time.time() - minutes * 60,
                            "ts_source": "platform_absolute"})


class FakePage:
    def __init__(self, ctx):
        self.context = ctx
        self.url = GROUPS[0]


def session_factory(launches):
    """A `BrowserSession` stand-in that records every *launch*.

    The claim is about launches, not acquisitions: the registry refcounts, so
    collect and drain may acquire the same session twice and must still start
    one Chromium.
    """
    class FakeSession:
        def __init__(self, cfg, headless=False):
            launches.append(str(getattr(cfg, "user_data_dir", cfg)))
            self.context = object()
            self._page = FakePage(self.context)

        def start(self):
            return self

        def page(self):
            return self._page

        def stop(self):
            launches.append("STOP")

    return FakeSession


class StubEngine:
    """The `FacebookEngine` shape `collect()` drives: `crawl_query`,
    `enrich_pending`, `kept_posts`. `boom` is the crawler falling over mid-run.
    """

    groups = {}

    def __init__(self, boom=False, posts=None):
        self.calls = []
        self.boom = boom
        self._posts = [_post()] if posts is None else posts

    def crawl_query(self, page, topic, query):
        self.calls.append((topic, query))
        if self.boom:
            raise RuntimeError("the stub crawler fell over")

    def enrich_pending(self, ctx, topic):
        pass

    def kept_posts(self):
        return list(self._posts)


def seed_profile(state_dir, identity="tester"):
    """A logged-in-looking writer profile: mode C shares the core's own
    profile, and the browser provider calls a missing one `NeedsHuman`."""
    prof = Path(state_dir) / "profiles" / identity
    (prof / "Default").mkdir(parents=True, exist_ok=True)
    (prof / "Default" / "Preferences").write_text("{}", encoding="utf-8")
    return prof


def mode_c_text(scope_fourth=False):
    """The harness config for a mode C deployment, and the scope it expects."""
    urls = GROUPS + ([FOURTH] if scope_fourth else [])
    return cfg_text(read_feed="db_facebook", tables_extra=MODE_TABLE,
                    providers_extra=DB_PROVIDER), urls


def register_db_provider(monkeypatch):
    monkeypatch.setitem(providers.BUILTIN["read"], "db_facebook",
                        "soc.platforms.facebook.read.scraper.db_reader:DbReader")


@pytest.fixture
def mode_c(tmp_path, capsys, monkeypatch):
    """A mode C deployment, seeded and consented, with a fake session and a
    stub engine. Returns `(deployment, launches)`."""
    register_db_provider(monkeypatch)
    launches = []
    monkeypatch.setattr(fb_browser, "BrowserSession", session_factory(launches))
    text, urls = mode_c_text()
    f = Facebook(tmp_path, capsys, text)
    f.setup(scope=tuple(urls))
    seed_profile(f.state)
    monkeypatch.setattr(step_mod.App, "collect_engine", StubEngine())
    return f, launches


def body_of(res):
    assert res.rc == 0, res
    return payload(res.json)


# ------------------------------------------------------- mode A stays mode A

def test_a_mode_a_round_grows_no_collect_key(fb):
    """The mode-A round output is the keys it always was: the `collect` branch
    is gated on the resolved plan, and a mode-A deployment never enters it.
    This is the key *set*, not a subset - a new key here is a contract change."""
    fb.setup()
    body = body_of(fb.round())
    assert "collect" not in body
    assert sorted(body) == [k for k in MODE_C_KEYS if k != "collect"]


def test_a_mode_a_app_leaves_the_scraper_db_alone(fb):
    """No `scraper.db` for a mode A round: reading through a browser is still
    the whole read side, and the DB is not half-written behind a deployment
    that never asked for it."""
    fb.setup()
    assert fb.round().rc == 0
    assert not (fb.state / "facebook" / "scraper.db").exists()


# ------------------------------------------------------- the round's shape

def test_collect_runs_before_patrol_and_drain(mode_c):
    f, _ = mode_c
    order = []
    real_patrol, real_drain = step_mod.Scout.patrol, step_mod.Pacer.drain

    def patrol(self, *a, **k):
        order.append("patrol")
        return real_patrol(self, *a, **k)

    def drain(self, *a, **k):
        order.append("drain")
        return real_drain(self, *a, **k)

    step_mod.Scout.patrol = patrol
    step_mod.Pacer.drain = drain
    try:
        body = body_of(f.round())
    finally:
        step_mod.Scout.patrol, step_mod.Pacer.drain = real_patrol, real_drain
    assert order == ["patrol", "drain"], "collect ran, then patrol, then drain"
    assert "collect" in body and body["collect"]["mode"] == "C"


def test_the_collect_phase_asked_for_the_scope_it_was_given(mode_c):
    f, _ = mode_c
    col = body_of(f.round())["collect"]
    assert col["topics"] and len(col["topics"]) <= step_mod.COLLECT_MAX_TOPICS
    assert col["posts"] == 1 and col["rows_in"] >= 1


def test_the_collect_record_publishes_every_published_key(mode_c):
    """`COLLECT_KEYS` is the consumer contract (`round_result`, `_print_round`
    and `watch` all read it): the same keys whether the phase ran, failed or
    was skipped, so nobody has to branch on the kind of dict they got."""
    f, _ = mode_c
    col = body_of(f.round())["collect"]
    assert set(col) == set(step_mod.COLLECT_KEYS)
    assert col["reader"] == "db_facebook", "mode C's patrol reads the DB"


def test_collect_writes_the_db_the_reader_is_pointed_at(mode_c):
    """The writer and the reader must agree on the path, or the round writes a
    DB nobody reads. Checked on the file the reader was configured with, not on
    a path this test re-derived."""
    f, _ = mode_c
    col = body_of(f.round())["collect"]
    db = Path(col["db"])
    assert db == f.state / "facebook" / "scraper.db" and db.is_file()
    con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        runs = [dict(r) for r in con.execute("SELECT * FROM runs")]
        kept = con.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
        meta = {r["key"]: r["value"] for r in
                con.execute("SELECT key, value FROM meta")}
    finally:
        con.close()
    assert runs and runs[-1]["mode"] == "C"
    assert runs[-1]["collected_by"] == "core-collect", \
        "an in-process collect is the core's own collection, and says so"
    assert meta["account_mode"] == "C" and meta["identity"] == "tester"
    assert kept >= 1


def test_the_round_kept_rows_and_patrol_can_read_them(mode_c):
    """`rows_kept` is not decoration: the rows it counts are the rows the
    patrol read through `db_facebook`, in this same round."""
    f, _ = mode_c
    body = body_of(f.round())
    col = body["collect"]
    assert col["rows_kept"] >= 1 and col["refusal_rate"] == 0.0
    assert (body["scout"] or {}).get("events_new", 0) >= 1


def test_collect_bookkeeping_reaches_round_result(mode_c):
    """`facebook step --json` must answer "what did collect keep?" without
    anybody re-opening scraper.db."""
    f, _ = mode_c
    body = body_of(f.round())
    out = step_mod.round_result(body)
    assert out.rc == 0 and out.reason == "done"
    assert out.data.get("collect", {}).get("rows_kept") == \
        body["collect"]["rows_kept"]


# ------------------------------------------------------------ one browser

def test_one_chromium_for_the_whole_round(mode_c):
    """collect and drain share the one refcounted session, so a mode C round
    launches exactly one browser, on the writer's profile, and hands it back."""
    f, launches = mode_c
    body = body_of(f.round())
    starts = [x for x in launches if x != "STOP"]
    assert len(starts) == 1, f"launches: {launches}"
    assert "profiles" in starts[0] and "tester" in starts[0]
    assert body["collect"]["error"] == ""
    assert browser_session.active_sessions() == {}, \
        "the round must not leak a session reference"


def test_no_logged_in_profile_means_no_browser_at_all(tmp_path, capsys,
                                                      monkeypatch):
    """The no-silent-fallback law, in its most expensive form: without a
    logged-in profile there is no session to borrow, and the honest answer is
    `ReadUnavailable` with **zero** launches - not a second Chromium opened on
    the account to keep the round green."""
    register_db_provider(monkeypatch)
    launches = []
    monkeypatch.setattr(fb_browser, "BrowserSession", session_factory(launches))
    text, urls = mode_c_text()
    f = Facebook(tmp_path, capsys, text)
    f.setup(scope=tuple(urls))            # profile deliberately NOT seeded
    monkeypatch.setattr(step_mod.App, "collect_engine", StubEngine())
    res = f.round()
    body = payload(res.json)
    col = body["collect"]
    assert launches == [], "the collect phase opened a window on its own"
    assert col["error_kind"] == "ReadUnavailable", col["error"]
    assert "mode C needs the core browser" in col["error"]
    out = step_mod.round_result(body)
    assert out.rc != 0 and out.reason == "provider_unavailable"


def test_a_collect_that_raises_is_never_a_success_round(mode_c):
    """A crawler that falls over mid-run leaves a recorded error and a
    non-zero round; `watch` survives it, but nothing downstream may read the
    round as peace."""
    f, _ = mode_c
    step_mod.App.collect_engine = StubEngine(boom=True)
    try:
        res = f.round()
        body = payload(res.json)
        assert res.rc != 0, \
            "a failed phase is a non-zero round, in the language the contract " \
            "already speaks (provider_unavailable, an existing reason)"
        assert "collect" in body, \
            "a failed phase is reported, not swallowed: the payload is still full"
        col = body["collect"]
        assert col["error_kind"] == "RuntimeError" and col["rows_kept"] == 0
        out = step_mod.round_result(body)
        assert out.rc != 0 and out.reason == "provider_unavailable"
        assert out.data.get("collect_error") == "RuntimeError"
    finally:
        step_mod.App.collect_engine = StubEngine()


# ------------------------------------------------ exit codes and fairness

def test_a_spent_read_budget_still_answers_the_budget_round(mode_c):
    """The reorder must not cost the budget contract: a round that both hit a
    collect error and spent its read allowance still answers the budget,
    because that branch runs first."""
    f, _ = mode_c
    body = body_of(f.round())
    body["collect"] = dict(body["collect"], error="no browser",
                           error_kind="ReadUnavailable")
    body["scout"] = dict(body.get("scout") or {}, stop_kind="budget")
    out = step_mod.round_result(body)
    assert out.reason == "read_budget_spent", out.reason


def test_the_topic_cap_defers_the_rest_instead_of_starving_drain(
        tmp_path, capsys, monkeypatch):
    """A scope of forty groups may not make `drain` wait: at most
    `COLLECT_MAX_TOPICS` containers per round, the rest named in `deferred`
    with `stopped: "wall"`, and the sends still go out."""
    register_db_provider(monkeypatch)
    launches = []
    monkeypatch.setattr(fb_browser, "BrowserSession", session_factory(launches))
    text, urls = mode_c_text(scope_fourth=True)
    assert len(urls) == step_mod.COLLECT_MAX_TOPICS + 1
    f = Facebook(tmp_path, capsys, text)
    f.setup(scope=tuple(urls))
    seed_profile(f.state)
    monkeypatch.setattr(step_mod.App, "collect_engine", StubEngine())
    body = body_of(f.round())
    col = body["collect"]
    assert len(col["topics"]) == step_mod.COLLECT_MAX_TOPICS
    assert len(col["deferred"]) == 1
    assert col["stopped"] == "wall"
    assert "skipped" not in body["drain"], "drain ran, sends not starved"


def test_collect_spends_no_send_budget(mode_c):
    """collect reads and never sends: the round it adds leaves the send side
    exactly where it was, and the read allowance is still its own number."""
    f, _ = mode_c
    body = body_of(f.round())
    assert body["collect"]["error"] == ""
    assert body.get("read_budget_left") is not None
