"""Contract v1 read side: `db_facebook` reads the DB `db_writer` wrote.

Everything here is offline: no Chromium, no live account, no network. The
fixture DBs are built by calling `db_writer.write_db` rather than by hand-writing
SQL, because the whole point of the two modules is that they agree — a suite that
invents its own schema would pass while the pair stayed broken.

Harness facts this file depends on:

  * The reader is registered by hand (`_wired`). This box reads entry-point
    metadata from a stale egg-info, so `pyproject.toml`'s fresh `db_facebook`
    line is invisible to the in-process registry until that metadata
    regenerates (the same trap `tests/test_ptt_ingest.py:41-60` documents). The
    installed wiring is checked separately, by reading the files.
  * The clock is a holder, not `time.time`: `Ctx.now_fn` is what `DbReader`
    calls for "now", so the reply-window boundary is a number a test pins
    instead of a race. The writer's `collected_at` is the real wall clock, which
    is what it is in production too, and the two are seconds apart here.
  * `not_ready` and "red" are different answers and `tests/test_account_mode.py:79-88`
    pins the rule: an empty `runs` table is yellow, a DB that cannot prove its
    mode is red. Both are checked here against a real writer-made DB, because a
    reader is where the distinction is actually drawn.
"""

import json
import re
import sqlite3
import time
from pathlib import Path

import pytest

from soc.core import account_mode
from soc.core import config as core_config
from soc.core import providers as providers_mod
from soc.core.providers.base import Ctx, ProviderError, Target, canonical
from soc.platforms.facebook.process.rows import rows_for
from soc.platforms.facebook.read import PROVIDERS
from soc.platforms.facebook.read.scraper import db_reader, db_writer

SPEC = "soc.platforms.facebook.read.scraper.db_reader:DbReader"
IDENT = "personal-1"
#: A fixed clock for the reader. Freshness is a boundary, and a boundary test
#: that re-reads the wall clock every assertion is a flake with extra steps.
NOW = time.time()
CLOCK = {"t": NOW}
CANON_KEYS = sorted(canonical(kind="post").keys())


@pytest.fixture(autouse=True)
def _wired(monkeypatch):
    """`db_facebook` resolvable for every check in this module, undone after.

    Two checks construct the reader directly and never ask the registry, so a
    registration that lived only on the registry fixture would have left the
    others asking for a provider that was never registered here.
    """
    monkeypatch.setitem(providers_mod.BUILTIN["read"], "db_facebook", SPEC)
    yield


# --------------------------------------------------------------- the fixtures
def _post(n, ts, *, depth=2, comments=1, group="777"):
    """One engine-shaped post, in the shape `collect()` returns.

    `meta.ts` is an absolute epoch (the engine's `read_post_ts` capture), so the
    writer keeps the post row instead of refusing it with `no_absolute_ts`.
    Comments carry only a relative label, which is exactly what the platform
    gives for a comment — the writer resolves it against the crawl clock.
    """
    return {
        "id": f"101{n}", "url": f"https://www.facebook.com/groups/{group}"
                                f"/posts/101{n}/",
        "author": f"作者{n}", "content": f"這是完整內文 {n}，很長所以不會被去重吃掉。",
        "text": "", "group_id": group, "group_name": "測試社團",
        "topics": ["內文"], "hashtags": [], "depth_done": depth,
        "meta": {"ts": ts, "ts_source": "platform_absolute"},
        "comments": [{"id": f"c{n}{i}", "parent": "", "level": 0,
                      "author": f"留言者{n}{i}", "time": "3 分鐘前",
                      "text": f"留言 {n}-{i}", "hashtags": []}
                     for i in range(1, comments + 1)],
    }


def _ctx(tmp_path, db, *, opts=None, identity=IDENT, now=None):
    """A provider `Ctx` pointing at one tmp DB, with a pinned clock."""
    return Ctx(identity=identity, kind="read", name="db_facebook",
               opts={"db": str(db), **(opts or {})},
               paths=__import__("types").SimpleNamespace(
                   state=tmp_path / "state", repo=tmp_path),
               limits=None, kv=None, tz="Asia/Taipei",
               now_fn=lambda: CLOCK["t"])


def _rw(db):
    """A read-write connection, for the mutations only a test makes (deleting a
    `meta` row, emptying `runs`, planting a shallow row)."""
    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    return con


def _wired_db(tmp_path, posts, **kw):
    """Write one run with `db_writer` and return `(db_path, summary)`."""
    db = tmp_path / "state" / "facebook" / "scraper.db"
    kw.setdefault("mode", "A")
    kw.setdefault("identity", IDENT)
    return db, db_writer.write_db(posts, db, **kw)


# ---------------------------------------------------------------- round trip
def test_the_reader_hands_back_what_the_writer_kept(tmp_path):
    """Round trip: same posts and comments out as in, no silent loss.

    Compared against the `observations` table itself, not against the input:
    the writer is allowed to refuse rows (`no_absolute_ts`, `shallow_only`), and
    the promise is that the reader returns *what it kept*, in the canonical
    shape, with the same ids and bodies.
    """
    posts = [_post(1, NOW - 60, comments=2), _post(2, NOW - 300)]
    db, summary = _wired_db(tmp_path, posts)
    assert summary["rows_kept"] == 5 and not summary["reason_counts"], summary
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    feed, cursor = reader.read_feed(Target(), limit=20)
    comments = []
    for post in posts:      # every post's comments, or a kept row looks lost
        comments += reader.read_comments(Target(external_id=post["id"]),
                                         limit=20)
    got = {(r["kind"], r["external_id"]): r["text"] for r in feed + comments}

    con = _rw(db)
    kept = {(r["kind"], r["external_id"]): r["text"] for r in con.execute(
        "SELECT kind, external_id, text FROM observations")}
    con.close()
    assert got == kept, "a row the writer kept is a row the reader returned"
    assert {r["external_id"] for r in feed} == {"1011", "1012"}
    assert {r["external_id"] for r in comments} == {"c11", "c12", "c21"}
    assert cursor == "", "the feed is exhausted, so there is nothing to resume"


def test_rows_are_exactly_canonical_shaped(tmp_path):
    """No DB column leaks into a row, and `ts` stays a float.

    The field list is `providers/base.py:canonical()`'s, and `state.add_event`
    reads only those keys — an extra top-level key is how a reader's private
    bookkeeping becomes a column someone later assumes is the core's.
    """
    db, _ = _wired_db(tmp_path, [_post(1, NOW - 60)])
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    rows, _ = reader.read_feed(Target(), limit=5)
    assert rows and all(sorted(r.keys()) == CANON_KEYS for r in rows)
    row = rows[0]
    assert isinstance(row["ts"], float) and row["ts"] > 0
    assert isinstance(row["raw"], dict)
    # §1: crawl time and post time are different facts, and `raw` is where the
    # reader can show both without inventing a canonical field for either.
    assert row["raw"]["collected_at"] > 0 and row["raw"]["ts_source"]
    assert row["raw"]["text_completeness"] == "full"


def test_container_is_backfilled_from_the_target(tmp_path):
    """A scraper that found a post with no group of its own still lands in the
    patrolled container — the back-fill `read/browser.py:91-97` does, or a
    container-less row gets filed wherever the patrol happened to be."""
    posts = [_post(1, NOW - 60, group="")]
    posts[0]["group_id"] = posts[0]["group_name"] = ""
    db, summary = _wired_db(tmp_path, posts)
    assert summary["rows_kept"] == 2
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    con = _rw(db)
    assert con.execute("SELECT container FROM observations").fetchone()[0] == ""
    con.close()
    rows, _ = reader.read_feed(Target(container="page/some_page"), limit=5)
    assert {r["container"] for r in rows} == {"page/some_page"}


def test_comments_carry_their_parent_and_respond_to(tmp_path):
    """Contract §3: `parent_external_id` is a DB column *and* rides in `raw`,
    because `canonical()` has no parent field — `fb2 trace` reads `raw`."""
    db, _ = _wired_db(tmp_path, [_post(7, NOW - 60, comments=1)])
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    row = reader.read_comments(Target(external_id="1017"), limit=5)[0]
    assert row["kind"] == "comment" and row["respond_to"] == "comment"
    assert row["marker"] == "1017"
    assert row["raw"]["parent_external_id"] == "1017"
    assert row["raw"]["post_external_id"] == "1017"
    assert row["url"].startswith("https://www.facebook.com/groups/777/posts/1017/")


# ------------------------------------------------------------- capabilities
def test_all_four_purposes_are_declared_and_pass_the_cap_check(tmp_path):
    """§4: four capabilities even though two of them raise.

    `Readers.health()` capability-checks every bound purpose, so a reader that
    declared two of four turns doctor red on a row an operator cannot read. The
    cap check here is the one the core itself runs.
    """
    db, _ = _wired_db(tmp_path, [_post(1, NOW - 60)])
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    assert reader.capabilities() == {"feed", "comments", "replies", "profile"}
    for purpose in ("feed", "comments", "replies", "profile"):
        providers_mod.check_capability("read", reader, purpose,
                                       f"read.{purpose}")


def test_the_two_unanswerable_purposes_raise_loudly(tmp_path):
    """A question this DB cannot ask is an error, never an empty list.

    An empty list says "nobody replied", which is a claim about the account the
    scraper never made; `PttFileReader` refuses the same way for the same
    reason. The capability stays declared either way.
    """
    db, _ = _wired_db(tmp_path, [_post(1, NOW - 60)])
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    with pytest.raises(ProviderError) as e:
        reader.read_replies(limit=25)
    assert "cannot answer read.replies" in str(e.value)
    with pytest.raises(ProviderError) as e:
        reader.read_profile(Target(url="https://facebook.com/someone"))
    assert "cannot answer read.profile" in str(e.value)
    assert reader.capabilities() == {"feed", "comments", "replies", "profile"}


def test_unknown_option_is_a_startup_error(tmp_path):
    """A typo in `[providers.db_facebook]` fails at construction, the way
    `PttFileReader` does, instead of reading some other file."""
    with pytest.raises(ProviderError) as e:
        db_reader.DbReader(_ctx(tmp_path, tmp_path / "x.db",
                                 opts={"database": "oops"}))
    assert "unknown key 'database'" in str(e.value)


# ---------------------------------------------------------------- freshness
def test_the_reply_window_boundary_is_exact(tmp_path):
    """`now - ts > reply_window_h` is not new work; `≤` is.

    One row at window-minus-a-minute, one at window-plus-a-minute, under a 6 h
    window: the first is returned, the second is excluded **and counted**. The
    counting is the contract's "never silently dropped", and it is asserted
    three ways — the returned rows, the per-call bookkeeping, and `health()`.
    """
    window = 6.0
    posts = [_post(1, CLOCK["t"] - window * 3600 + 60),
             _post(2, CLOCK["t"] - window * 3600 - 60)]
    db, _ = _wired_db(tmp_path, posts)
    reader = db_reader.DbReader(_ctx(tmp_path, db,
                                     opts={"reply_window_h": window}))
    rows, _ = reader.read_feed(Target(), limit=10)
    assert [r["external_id"] for r in rows] == ["1011"]
    assert reader.skipped_stale == 1
    assert reader.last_call["skipped_stale"] == 1
    assert reader.last_call["skipped_kinds"] == {"post": 1}

    h = reader.health()
    assert h["skipped_stale"] == 1
    assert h["stale_rows_in_db"] == 1, "the DB-side count, independent of how " \
                                       "many patrols this process ran"
    assert h["stale_kinds"] == {"post": 1}
    assert h["reply_window_h"] == window


def test_stale_rows_are_still_counted_after_the_clock_moves(tmp_path):
    """The same DB read later is stale work, reported as stale rather than as
    an empty container."""
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    reader = db_reader.DbReader(_ctx(tmp_path, db,
                                     opts={"reply_window_h": 1.0}))
    assert len(reader.read_feed(Target(), limit=5)[0]) == 1
    CLOCK["t"] = NOW + 3 * 3600
    try:
        rows, cursor = reader.read_feed(Target(), limit=5)
        assert rows == [] and reader.skipped_stale == 1
        h = reader.health()
        assert h["ok"] and h["skipped_stale"] == 1 and h["rows_total"] == 2
        assert h["stale_rows_in_db"] == 2, "both rows are outside the window now"
    finally:
        CLOCK["t"] = NOW


def test_cadence_is_not_a_freshness_filter(tmp_path):
    """§2: `cadence_s` is the scraper's crawl promise, doubled for the red
    light — never an age filter. A row two hours old under a 60 s cadence and a
    48 h window is still new work."""
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 7200)],
                      cadence_s=60.0)
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    rows, _ = reader.read_feed(Target(), limit=5)
    assert len(rows) == 1 and reader.skipped_stale == 0
    assert reader.health()["cadence_s"] == 60.0


def test_the_window_is_the_core_number_not_one_invented_here(tmp_path):
    """No threshold of its own: the number comes from `[gate] reply_window_h`,
    and the only fallback is the core's own default, imported."""
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    h = reader.health()
    cfg = core_config.load()
    expected = float(cfg.gate.get("reply_window_h")
                     or core_config.DEFAULT_GATE["reply_window_h"])
    assert h["reply_window_h"] == expected
    assert h["freshness_source"] in ("config [gate] reply_window_h",
                                     "config.DEFAULT_GATE (core's default)")

    src = Path(db_reader.__file__).read_text(encoding="utf-8")
    code = re.sub(r'"""[\s\S]*?"""', "", src)      # docstrings may narrate numbers
    assert not re.search(r"\b48(\.0+)?\b", code), \
        "a literal 48 in the code is a second source for one fact"
    assert "DEFAULT_GATE" in src, "the fallback is the core's default, not a number"

    # And an override that cannot be a window is refused rather than guessed.
    with pytest.raises(ProviderError):
        db_reader.DbReader(_ctx(tmp_path, db,
                                opts={"reply_window_h": "yesterday"})).health()


def test_feed_paging_resumes_on_the_cursor(tmp_path):
    """The cursor is the plain observation id the scout stores verbatim; page 2
    must not repeat page 1 and must stop when the feed does."""
    db, _ = _wired_db(tmp_path, [_post(n, CLOCK["t"] - 60 - n) for n in (1, 2, 3)])
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    page1, cur1 = reader.read_feed(Target(), limit=2)
    assert len(page1) == 2 and cur1
    page2, cur2 = reader.read_feed(Target(), limit=2, cursor=cur1)
    assert [r["external_id"] for r in page2] == ["1013"] and cur2 == ""
    ids = [r["external_id"] for r in page1 + page2]
    assert len(ids) == len(set(ids)) == 3


def test_a_shallow_post_row_is_skipped_and_named(tmp_path):
    """The deep-row rule is asserted, not trusted.

    `db_writer` refuses a `depth_done < 1` post row, so one in the DB means
    something wrote it that did not honour §3. Handing it over would let the
    shallow twin win the core's first-write-wins dedup and eat the body, so it
    is skipped, counted, and named in `health()` — a defect with a name.
    """
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    con = _rw(db)
    deep = con.execute("SELECT * FROM observations WHERE kind='post'").fetchone()
    con.execute(
        "INSERT INTO observations(dedup,kind,external_id,url,author,text,"
        "text_completeness,ts,ts_source,collected_at,container,respond_to,"
        "raw_json,depth_done,run_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (f"post|shallow{deep['id']}", "post", "1019", deep["url"], "標題黨",
         "只有標題", "excerpt", deep["ts"], deep["ts_source"], deep["collected_at"],
         deep["container"], "post", "{}", 0, deep["run_id"]))
    con.commit()
    con.close()

    reader = db_reader.DbReader(_ctx(tmp_path, db))
    rows, _ = reader.read_feed(Target(), limit=10)
    assert [r["external_id"] for r in rows] == ["1011"], "the deep row wins"
    assert reader.skipped_shallow == 1
    h = reader.health()
    assert h["skipped_shallow"] == 1
    assert any("shallow post row" in p for p in h["problems"])


# --------------------------------------------------------------- provenance
def test_provenance_drift_refuses_reads_and_cannot_fall_back(tmp_path):
    """Mode drift is red, rows are refused, and nothing else answers.

    The refusal is a `ProviderError`, which is how `readers.py` records an
    error string on that one binding — there is no `except: use the browser`
    anywhere in `DbReader`, and the message says so, because "the DB disagreed
    so let's open a browser" is how a second Chromium appears on the account.
    """
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)], mode="C")
    reader = db_reader.DbReader(_ctx(tmp_path, db, opts={"account_mode": "A"}))
    for call in (lambda: reader.read_feed(Target()),
                 lambda: reader.read_comments(Target(external_id="1011")),
                 lambda: reader.read_replies(),
                 lambda: reader.read_profile(Target(name="x"))):
        with pytest.raises(ProviderError) as e:
            call()
        assert "mode drift" in str(e.value) and "no fallback" in str(e.value)
    h = reader.health()
    assert h["ok"] is False and h["mode_ok"] is False
    assert any("mode drift" in p for p in h["problems"])
    assert reader.capabilities() == {"feed", "comments", "replies", "profile"}


def test_missing_meta_account_mode_is_red_not_not_ready(tmp_path):
    """`test_account_mode.py:79-88`'s distinction, enforced by the reader.

    The DB exists, `runs` is not empty, and `meta` cannot say which browser
    identity wrote it: that is red, and it is not `not_ready` — yellow would
    tell the operator to run a scrape that already ran.
    """
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    con = _rw(db)
    con.execute("DELETE FROM meta WHERE key='account_mode'")
    con.commit()
    con.close()
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    with pytest.raises(ProviderError) as e:
        reader.read_feed(Target())
    assert "account_mode is missing" in str(e.value)
    h = reader.health()
    assert h["ok"] is False and h["not_ready"] is False and h["mode_ok"] is False


def test_missing_meta_identity_is_a_problem_too(tmp_path):
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    con = _rw(db)
    con.execute("DELETE FROM meta WHERE key='identity'")
    con.commit()
    con.close()
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    h = reader.health()
    assert h["ok"] is False and any("identity is missing" in p
                                    for p in h["problems"])


def test_schema_mismatch_is_red_and_refuses_rows(tmp_path):
    """An unreadable schema is guessed at by nobody: a column this reader does
    not know becomes a row it invents."""
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    con = _rw(db)
    con.execute("UPDATE meta SET value='99' WHERE key='schema_version'")
    con.commit()
    con.close()
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    h = reader.health()
    assert h["ok"] is False and h["schema_version"] == 99
    assert h["schema_version"] != db_writer.SCHEMA_VERSION
    assert any("schema_version" in p for p in h["problems"])
    with pytest.raises(ProviderError) as e:
        reader.read_feed(Target())
    assert "schema_version" in str(e.value)


def test_a_clean_db_is_green_with_the_v1_booleans(tmp_path):
    """The happy path: green, and the three v1 fields present and earned."""
    state = tmp_path / "state"
    posts = [_post(1, CLOCK["t"] - 60)]
    db = state / "facebook" / "scraper.db"
    db_writer.write_db(posts, db, mode="A", identity=IDENT)
    # Mode A's setup step (`doctor.py:303-308`): the read profile has to exist
    # before `profile_ok` can be true, and a reader must not claim it is.
    (state / "profiles" / f"{IDENT}-read" / "Default").mkdir(parents=True)
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    h = reader.health()
    assert h["ok"] is True and h["not_ready"] is False, h["problems"]
    assert h["mode_ok"] is True and h["profile_ok"] is True and h["lock_ok"] is True
    for key in ("rows_total", "newest_collected_at", "oldest_unseen_age_h",
                "skipped_stale", "schema_version", "scraper_version",
                "identity", "last_wall"):
        assert key in h, key
    assert h["rows_total"] == 2 and h["identity"] == IDENT
    assert h["schema_version"] == db_writer.SCHEMA_VERSION
    assert h["scraper_version"] == db_writer.SCRAPER_VERSION
    assert h["last_wall"] > 0 and h["newest_collected_at"] > 0
    assert 0 <= h["oldest_unseen_age_h"] < 1


def test_no_run_yet_is_yellow_not_red(tmp_path):
    """`not_ready` comes from the scraper's own empty `runs` table.

    The core cannot tell "never ran" from "ran and wrote nothing"; the DB can,
    and this is the one state where an empty answer is not a fault — the
    operator just has not scraped yet, and red would send them to `doctor` for a
    job that needs a crawl.
    """
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    con = _rw(db)
    con.execute("DELETE FROM runs")
    con.commit()
    con.close()
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    h = reader.health()
    assert h["not_ready"] is True and h["ok"] is False
    assert len(h["problems"]) == 1 and "no scrape has completed yet" in h["problems"][0]
    assert h["mode_ok"] is True, "provenance checks out: nothing is broken"
    # not_ready is a health state, not a refusal: a genuinely fresh install has
    # no `observations` either, so a patrol there answers "nothing yet" on its
    # own. Rows that really are in the DB are still handed out, because yellow
    # means "go scrape", not "the data is untrustworthy".
    assert len(reader.read_feed(Target(), limit=5)[0]) == 1


def test_a_missing_db_is_a_problem_not_a_zero(tmp_path):
    db = tmp_path / "state" / "facebook" / "never-written.db"
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    h = reader.health()
    assert h["ok"] is False and h["not_ready"] is False
    assert any("does not exist" in p for p in h["problems"])
    with pytest.raises(ProviderError):
        reader.read_feed(Target())


def test_a_stale_crawl_goes_red_on_the_scraper_own_cadence(tmp_path):
    """Red after `cadence_s * 2`, the scraper's number doubled, no new constant."""
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)], cadence_s=3600.0)
    con = _rw(db)
    old = CLOCK["t"] - 10 * 3600
    con.execute("UPDATE observations SET collected_at=?", (old,))
    con.execute("UPDATE runs SET last_wall=?, finished_at=?, started_at=?",
                (old, old, old))
    con.execute("UPDATE meta SET value=? WHERE key='last_wall'",
                (f"{old:.6f}",))
    con.commit()
    con.close()
    reader = db_reader.DbReader(_ctx(tmp_path, db,
                                     opts={"reply_window_h": 48.0}))
    h = reader.health()
    assert h["ok"] is False and h["not_ready"] is False
    assert any("stale" in p for p in h["problems"]), h["problems"]
    assert h["cadence_s"] == 3600.0


# ------------------------------------------------------------- the two files
def test_read_only_open_leaves_the_writer_writing(tmp_path):
    """F.3: the patrol never blocks the scrape.

    Asserted as an effect, not as a prayer: after a reader has read and
    health-checked the DB, another run is written into the same file, and the
    next reader sees it. `mode=ro` is also checked where it is visible — the
    connection's own journal mode, which proves the reader is on the writer's
    WAL DB rather than on a copy it made.
    """
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    before = Path(db).stat().st_mtime_ns
    assert len(reader.read_feed(Target(), limit=5)[0]) == 1
    reader.health()
    assert Path(db).stat().st_mtime_ns == before, "a read must not touch the file"
    assert reader._db().execute("PRAGMA journal_mode").fetchone()[0] == "wal"

    again = db_writer.write_db([_post(2, CLOCK["t"] - 10)], db, mode="A",
                               identity=IDENT)
    assert again["rows_kept"] == 2
    fresh = db_reader.DbReader(_ctx(tmp_path, db))
    assert len(fresh.read_feed(Target(), limit=5)[0]) == 2, \
        "the writer's second run is visible to the next patrol"


def test_the_reader_never_opens_the_core_db(tmp_path):
    """Two SQLite files, never one: the core's WAL DB is not in the reader's
    world, so a scrape and a patrol cannot contend."""
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    core_db = tmp_path / "state" / "facebook.db"
    core_db.write_bytes(b"not really sqlite, and it stays untouched")
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    reader.read_feed(Target(), limit=5)
    reader.read_comments(Target(external_id="1011"), limit=5)
    reader.health()
    assert core_db.read_bytes() == b"not really sqlite, and it stays untouched"
    assert Path(reader.db_path).name == db_writer.DB_NAME
    assert reader.db_path.parent != core_db.parent


def test_close_is_idempotent(tmp_path):
    """`Readers.close()` calls it, and a caller that closed by hand then lets
    the round end must not see an error."""
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    reader.read_feed(Target(), limit=5)
    reader.close()
    reader.close()
    assert reader._conn is None
    assert len(reader.read_feed(Target(), limit=5)[0]) == 1, \
        "a closed reader reopens: a closed connection is not a broken provider"


# ------------------------------------------------------------- registration
def test_the_pack_table_and_pyproject_publish_the_name():
    """`test_platform_layers.py`'s rule, satisfied rather than discovered late."""
    assert "db_facebook" in PROVIDERS
    spec = PROVIDERS["db_facebook"]
    assert spec.startswith("soc.platforms.facebook.read.")
    module, _, attr = spec.partition(":")
    assert getattr(__import__(module, fromlist=[attr]), attr) is db_reader.DbReader
    text = (Path(db_writer.__file__).parents[5] / "pyproject.toml").read_text(
        encoding="utf-8")
    assert 'db_facebook = "soc.platforms.facebook.read.scraper.db_reader:DbReader"' \
        in text


def test_the_registry_builds_a_working_reader(tmp_path):
    """Registered name -> a provider that reads, through `providers.build`."""
    db, _ = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)])
    assert "db_facebook" in providers_mod.names("read")
    obj = providers_mod.build("read", "db_facebook", _ctx(tmp_path, db))
    assert isinstance(obj, db_reader.DbReader)
    assert len(obj.read_feed(Target(), limit=5)[0]) == 1


# ---------------------------------------------------------------- parity
def test_the_db_reader_describes_the_same_reality_as_the_file_reader(tmp_path):
    """Event parity, in the shape of `test_acceptance.py:779-800`.

    The same fixture rows go in twice — once as engine rows through
    `db_writer`/`DbReader`, once as mapped rows through `file_import` — and the
    set of `(author, external_id)` events the core would file must come out the
    same. A reader that quietly loses a row, or renames an author, or files a
    comment as a post, fails here rather than three days into a deployment.
    """
    posts = [_post(1, CLOCK["t"] - 60, comments=2), _post(2, CLOCK["t"] - 300)]
    db, summary = _wired_db(tmp_path, posts)

    def ident(rows):
        return sorted({(r["author"], r["external_id"]) for r in rows
                       if r.get("external_id")})

    # Path A: the scraper DB.
    reader = db_reader.DbReader(_ctx(tmp_path, db))
    feed = reader.read_feed(Target(), limit=50)[0]
    comments = []
    for post in posts:
        comments += reader.read_comments(Target(external_id=post["id"]),
                                         limit=50)
    assert summary["rows_kept"] == len(feed) + len(comments), \
        "every kept row reached a reader"

    # Path B: the same rows as a file someone else fetched.
    jsonl = tmp_path / "canonical_rows.jsonl"
    # `container` is dropped on the file side on purpose: the mapper re-derives
    # it from the url with the pack's grammar, and this check is about which
    # events arrive, not about who spelled the container.
    jsonl.write_text("\n".join(
        json.dumps({k: v for k, v in r.items() if k != "container"},
                   ensure_ascii=False) for r in rows_for(posts)),
        encoding="utf-8")
    from soc.platforms.fake.file_import import FileImportReader
    filer = FileImportReader(Ctx(identity=IDENT, kind="read",
                                 name="file_import",
                                 opts={"file": str(jsonl)},
                                 paths=__import__("types").SimpleNamespace(
                                     state=tmp_path / "state", repo=tmp_path),
                                 limits=None, kv=None, tz="Asia/Taipei",
                                 now_fn=lambda: CLOCK["t"]))
    file_rows = filer.read_feed(Target(), limit=50)[0]

    expected = {(p["author"], p["id"]) for p in posts} | {
        (c["author"], c["id"]) for p in posts for c in p["comments"]}
    assert len(expected) == 5
    assert set(ident(feed + comments)) == expected, "the DB reader lost nothing"
    assert set(ident(file_rows)) == expected, "the file reader lost nothing"
    assert ident(feed + comments) == ident(file_rows)
    kinds_db = sorted(r["kind"] for r in feed + comments)
    kinds_file = sorted(r["kind"] for r in file_rows)
    assert kinds_db == kinds_file == sorted(["post"] * 2 + ["comment"] * 3)


def test_the_provenance_check_is_the_one_the_core_owns(tmp_path):
    """Not a private comparison: `check_meta()` is the only allowed spelling, and
    a DB the plan accepts is the DB that answers."""
    db, summary = _wired_db(tmp_path, [_post(1, CLOCK["t"] - 60)],
                            mode="A", identity=IDENT)
    plan = account_mode.resolve("A", state_root=tmp_path / "state",
                                identity=IDENT)
    meta = db_writer.read_meta(db)
    assert account_mode.check_meta(plan, meta) == []
    reader = db_reader.DbReader(_ctx(tmp_path, db,
                                     opts={"account_mode": plan.mode}))
    assert reader.provenance_problems() == []
    assert reader.read_feed(Target(), limit=5)[0]
    assert summary["mode"] == meta["account_mode"] == plan.mode
