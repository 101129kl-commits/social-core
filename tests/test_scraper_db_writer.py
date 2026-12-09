"""Contract v1, writer side: what `scraper.db` must contain before `DbReader` may read it.

Everything here is offline: no Playwright, no browser, no network. The rows are
the engine's own `Post` shape (dicts in `raw.jsonl` spelling, or `Post`
objects as `collect()` returns them), the DB is a `tmp_path` file, and every
check reads it back with plain `sqlite3` — the same way the reader will.

Each check names the contract clause it pins (`CONTRACT-v0.md` §1/§3,
`MERGE-PLAN.md` §5) and, where a clause could be satisfied by a lie, what the
lie would look like: a `ts` of crawl time (§1), a shallow twin that eats the
body under first-write-wins dedup (§3), or a `meta.account_mode` invented in
the writer instead of published from the resolved `AccountPlan` (§5).
"""

import json
import sqlite3
import time
from pathlib import Path

import pytest

from soc.core import account_mode
from soc.platforms.facebook.read.scraper import db_writer
from soc.platforms.facebook.read.scraper.collect import collect
from soc.platforms.facebook.read.scraper.models import Post

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT.parent / "snaps" / "run-1_raw.jsonl"
ABS = 1780000000.0                      # a stamp the platform could have given
ISO = "2026-01-01T00:00:00+00:00"
GROUP_URL = "https://www.facebook.com/groups/10/posts/p1/"
BODY = "the full body of the post"


def post(pid="p1", **kw):
    """One engine post in `raw.jsonl` spelling, deep by default."""
    d = {"id": pid, "url": GROUP_URL, "text": "card text", "author": "Alice",
         "group_id": "10", "group_name": "G", "topics": ["t"], "hashtags": [],
         "content": BODY, "comments": [], "depth_done": 2, "meta": {"ts": ABS}}
    d.update(kw)
    return d


def comments():
    """A top-level comment and a reply to it (`sites/facebook.py:read_comments`)."""
    return [{"id": "c1", "parent": "", "level": 1, "author": "Bob",
             "time": "5 分鐘前", "text": "top level", "hashtags": []},
            {"id": "c2", "parent": "c1", "level": 2, "author": "Cara",
             "time": "2 分鐘前", "text": "a reply", "hashtags": []}]


def rows(db, sql="SELECT * FROM observations ORDER BY id", args=()):
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in conn.execute(sql, args)]
    finally:
        conn.close()


@pytest.fixture
def db(tmp_path):
    return tmp_path / "facebook" / "scraper.db"


# ---------------------------------------------------------------- the schema
def test_schema_creation_is_idempotent(db):
    """`apply_schema` runs at the start of every write, so running it three
    times must neither fail nor add a table (and a fresh DB still has `runs`,
    which is what makes `not_ready` mean "never ran" rather than "unreadable")."""
    for _ in range(3):
        conn = db_writer.connect(db)
        names = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        conn.close()
    assert {"meta", "runs", "observations", "rejected"} <= names
    assert db_writer.read_meta(db) == {}


def test_the_unique_key_is_identity_not_text():
    """§3: re-running a scrape after an edit must not become a second post row.
    A text-keyed index (the core's own dedup folds in `text[:120]`) would let
    the same post arrive twice as new work."""
    key = db_writer.dedup_key
    assert key("post", "p1", GROUP_URL, "Alice", "body") == \
        key("post", "p1", GROUP_URL, "Alice", "edited body")
    assert key("comment", "c1", GROUP_URL, "Bob", "hi") != \
        key("comment", "c2", GROUP_URL, "Bob", "hi")
    assert key("comment", "", GROUP_URL, "Bob", "hi") != \
        key("comment", "", GROUP_URL, "Bob", "other text")


# ------------------------------------------------------------------- §1 the ts
def test_a_row_without_an_absolute_ts_is_refused_not_repaired(db):
    """§1: no resolvable stamp means no `observations` row. The row is counted
    in `rows_in`, kept out of `rows_kept`, and lands in `rejected` with the
    source id and the label that could not be parsed."""
    s = db_writer.write_db([post(id="p1", meta={}), post(id="p2")], db,
                           identity="main")
    assert [o["external_id"] for o in rows(db)] == ["p2"]
    assert (s["rows_in"], s["rows_kept"], s["rows_rejected"]) == (2, 1, 1)
    run = rows(db, "SELECT * FROM runs")[0]
    assert run["reason"] == db_writer.REASON_NO_TS
    assert json.loads(run["reason_counts"]) == {db_writer.REASON_NO_TS: 1}
    rej = rows(db, "SELECT * FROM rejected")[0]
    assert rej["reason"] == db_writer.REASON_NO_TS and rej["source_id"] == "p1"
    assert rej["run_id"] == run["id"]
    assert not [o for o in rows(db) if o["ts"] <= 0]      # no ts=0 zombie


def test_the_crawl_clock_never_becomes_the_timestamp(db):
    """`collected_at` is the crawl time, `ts` is the platform's. A relative
    label is the platform's stamp anchored to that clock, and the gap is the
    label — not zero, and not the crawl time itself."""
    s = db_writer.write_db([post(meta={"time": "2 小時前"}, comments=comments())],
                           db, identity="main")
    obs = rows(db)
    assert len(obs) == 3                                  # 1 post + 2 comments
    for o in obs:
        assert 0 < o["ts"] < o["collected_at"]
        assert s["finished_at"] == pytest.approx(o["collected_at"], abs=5)
    p = [o for o in obs if o["kind"] == "post"][0]
    assert p["collected_at"] - p["ts"] == pytest.approx(2 * 3600, abs=5)
    assert p["ts_source"] == "platform_relative" and p["ts_rank"] == 1
    assert json.loads(p["raw_json"])["ts_missing"] is False


def test_an_absolute_stamp_replaces_a_relative_one(db):
    """Trust order: a real stamp wins over a countdown, and the other
    direction must not (tested below with a stored high-rank ts)."""
    db_writer.write_db([post(meta={"time": "2 小時前"})], db, identity="main")
    before = [o for o in rows(db) if o["kind"] == "post"][0]["ts"]
    db_writer.write_db([post(meta={"created_time": ISO})], db, identity="main")
    after = [o for o in rows(db) if o["kind"] == "post"][0]
    assert after["ts"] != pytest.approx(before)
    assert after["ts"] == pytest.approx(1767225600.0)
    assert after["ts_source"] == "platform_absolute" and after["ts_rank"] == 2


def test_a_coarser_sighting_cannot_blur_a_better_timestamp_or_shrink_a_body(db):
    """The other half of the upsert: a later, coarser reading must not replace
    an absolute stamp, and a shorter body must not replace a full one."""
    db_writer.write_db([post(meta={"time": "2 小時前"}, comments=comments())],
                       db, identity="main")
    conn = sqlite3.connect(str(db))
    conn.execute("UPDATE observations SET ts=?, ts_rank=3, ts_source='url_absolute',"
                 " text='short', text_completeness='excerpt' WHERE kind='post'",
                 (ABS,))
    conn.commit()
    conn.close()
    db_writer.write_db([post(meta={"time": "13 週"}, comments=comments())], db,
                       identity="main")
    p = [o for o in rows(db) if o["kind"] == "post"][0]
    assert p["ts"] == pytest.approx(ABS)
    assert p["ts_source"] == "url_absolute"
    assert p["text"] == BODY and p["text_completeness"] == "full"


# ------------------------------- §1 with the stamp the engine now captures
# `sites/facebook.py:read_post_ts` puts the platform's own stamp in `post.meta`
# and says where it got it. These are the counterpart to the recorded sample
# below (which predates that change and therefore refuses every post row).
def test_a_post_the_engine_stamped_clears_s1_where_the_sample_could_not(db):
    """§1, the other direction: the same post shape the recorded sample refused
    (`meta` with no stamp) now clears the contract, because the engine read the
    post's `<time>`/countdown and filled `meta.ts`. Nothing about the refusal
    changed — the row is kept because a platform stamp exists, not because the
    writer grew more permissive."""
    crawl = time.time()
    s = db_writer.write_db([post(meta={"ts": crawl - 3 * 3600,
                                       "ts_source": "platform_relative",
                                       "time_label": "3 小時前"})], db,
                           identity="main")
    assert (s["rows_in"], s["rows_kept"], s["rows_rejected"]) == (1, 1, 0)
    assert s["reason"] == ""
    assert rows(db, "SELECT * FROM rejected") == []
    p = [o for o in rows(db) if o["kind"] == "post"][0]
    assert p["ts"] == pytest.approx(crawl - 3 * 3600, abs=2)
    assert 0 < p["ts"] < p["collected_at"]          # the label, not the crawl clock
    assert p["text_completeness"] == "full" and p["depth_done"] == 2
    raw = json.loads(p["raw_json"])
    assert raw["ts_missing"] is False and raw["ts_source"] == "platform_relative"


def test_the_engine_says_how_it_got_the_number_and_the_writer_books_it(db):
    """`meta.ts_source` is the one extra key the writer accepts. A countdown the
    engine anchored to the crawl clock stays `platform_relative` (rank 1); an
    absolute stamp reads as one (rank 2/3). The rank is what the upsert gates
    on, so booking a countdown as absolute would freeze it against a later,
    better sighting."""
    crawl = time.time()
    cases = [({"ts": crawl - 7200, "ts_source": "platform_relative",
               "time_label": "2 小時前"}, "platform_relative", 1),
             ({"ts": ABS, "ts_source": "platform_absolute", "time_label": ISO},
              "platform_absolute", 2),
             ({"ts": ABS, "ts_source": "url_absolute",
               "time_label": "story_ts=1780000000"}, "url_absolute", 3)]
    for i, (meta, source, rank) in enumerate(cases):
        target = db.parent / f"spelled{i}.db"    # one file per case: a first write
        db_writer.write_db([post(meta=meta)], target, identity="main")
        p = [o for o in rows(target) if o["kind"] == "post"][0]
        assert (p["ts_source"], p["ts_rank"]) == (source, rank)
        assert p["time_label"] == meta["time_label"]


def test_an_absolute_capture_replaces_a_relative_one_across_runs(db):
    """Run 1 sees only the card's countdown, run 2 reads the post view's
    absolute `datetime`: the stored row moves to the better stamp and the
    better spelling, and the label that produced the first one is kept in
    `raw_json` for tracing."""
    crawl = time.time()
    db_writer.write_db([post(meta={"ts": crawl - 4 * 3600, "ts_source": "platform_relative",
                                   "time_label": "4 小時前"})], db, identity="main")
    first = [o for o in rows(db) if o["kind"] == "post"][0]
    assert (first["ts_source"], first["ts_rank"]) == ("platform_relative", 1)
    db_writer.write_db([post(meta={"ts": ABS, "ts_source": "platform_absolute",
                                   "time_label": ISO})], db, identity="main")
    after = [o for o in rows(db) if o["kind"] == "post"][0]
    assert after["ts"] == pytest.approx(ABS)
    assert (after["ts_source"], after["ts_rank"]) == ("platform_absolute", 2)
    assert after["time_label"] == ISO


def test_a_stampless_post_is_still_refused_after_the_capture_change(db):
    """The refusal must not quietly widen: a post whose capture found nothing
    writes no `meta.ts` at all, so §1 still refuses it — and the label the
    engine could not parse is what lands in `rejected.label`."""
    s = db_writer.write_db([post(meta={"time_label": "下午 不明時間"})], db,
                           identity="main")
    assert (s["rows_in"], s["rows_kept"], s["rows_rejected"]) == (1, 0, 1)
    rej = rows(db, "SELECT * FROM rejected")[0]
    assert rej["reason"] == db_writer.REASON_NO_TS
    assert rej["label"] == "下午 不明時間"
    assert rows(db) == []


def test_an_unknown_ts_source_spelling_is_not_trusted(db):
    """A spelling the writer does not know is not a licence to invent a rank:
    the number stays what a bare numeric stamp has always been called here."""
    db_writer.write_db([post(meta={"ts": ABS, "ts_source": "crawl_clock"})], db,
                       identity="main")
    p = [o for o in rows(db) if o["kind"] == "post"][0]
    assert (p["ts_source"], p["ts_rank"]) == ("platform_absolute", 2)


# ---------------------------------------------------- §3 the row shape
def test_the_same_post_is_one_deep_row_however_often_the_engine_wrote_it(db, tmp_path):
    """The engine appends one `raw.jsonl` line per depth stage, so one post is
    three lines: the DB must fold them and emit exactly one post row, with the
    deep body and the deepest `depth_done`."""
    raw = tmp_path / "raw.jsonl"
    lines = [post(content="", depth_done=0), post(), post(comments=comments())]
    raw.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n",
                   encoding="utf-8")
    s = db_writer.write_db(raw, db, identity="main")
    posts = [o for o in rows(db) if o["kind"] == "post"]
    assert len(posts) == 1 and len(rows(db)) == 3
    assert posts[0]["text"] == BODY and posts[0]["depth_done"] == 2
    assert posts[0]["text_completeness"] == "full" and posts[0]["url_verified"] == 1
    assert s["rows_kept"] == 3 and s["rows_in"] == 3


def test_a_post_the_engine_never_entered_is_bookkeeping_not_a_second_row(db):
    """§3: a shallow list row is `depth_done` bookkeeping. Emitting it as a
    post row is the measured failure — first write wins, and the shallow twin
    is the one that survives."""
    s = db_writer.write_db([post(content="", depth_done=0)], db, identity="main")
    assert rows(db) == []
    assert (s["rows_in"], s["rows_kept"], s["rows_rejected"]) == (1, 0, 1)
    assert s["reason"] == db_writer.REASON_SHALLOW
    assert rows(db, "SELECT * FROM rejected")[0]["reason"] == db_writer.REASON_SHALLOW


def test_comments_are_flat_rows_with_the_parent_in_the_column_and_in_raw(db):
    """§3: comments are their own rows, and because `canonical()` has no parent
    field the hierarchy has to be a column *and* ride inside `raw_json`."""
    db_writer.write_db([post(comments=comments())], db, identity="main")
    cs = [o for o in rows(db) if o["kind"] == "comment"]
    assert [c["external_id"] for c in cs] == ["c1", "c2"]
    assert cs[0]["parent_external_id"] == "p1"        # top-level -> the post
    assert cs[1]["parent_external_id"] == "c1"        # a reply -> its comment
    for c in cs:
        raw = json.loads(c["raw_json"])
        assert raw["parent_external_id"] == c["parent_external_id"]
        assert raw["post_external_id"] == "p1"
        assert c["kind"] == "comment" and c["respond_to"] == "comment"
        assert c["url"] == GROUP_URL                  # url = the parent permalink
    p = [o for o in rows(db) if o["kind"] == "post"][0]
    assert json.loads(p["raw_json"])["comments_count"] == 2
    assert json.loads(p["raw_json"])["comments"] == []


# ------------------------------------------------------- §5 the provenance
@pytest.mark.parametrize("mode,collected_by",
                         [("A", "scraper-process"), ("C", "core-collect")])
def test_meta_publishes_the_v1_keys_and_survives_check_meta(tmp_path, mode,
                                                            collected_by):
    plan = account_mode.resolve(mode, state_root=tmp_path, identity="main")
    s = db_writer.write_db([post()], tmp_path / "s.db", plan=plan, cadence_s=3600)
    meta = db_writer.read_meta(tmp_path / "s.db")
    assert meta["account_mode"] == mode
    assert meta["identity"] == "main"
    assert meta["collected_by"] == collected_by
    assert meta["cadence_s"] == "3600.000000"
    assert meta["schema_version"] == str(db_writer.SCHEMA_VERSION)
    assert meta["scraper_version"] == db_writer.SCRAPER_VERSION
    assert meta["last_run_id"] == str(s["run_id"])
    assert account_mode.check_meta(plan, meta) == []      # the core's comparison


def test_mode_a_and_mode_c_publish_different_collected_by(tmp_path):
    """The whole point of the v1 delta: a window that changed mode is visible,
    never averaged — so the two modes cannot write the same stamp."""
    a = account_mode.resolve("A", state_root=tmp_path, identity="main")
    c = account_mode.resolve("C", state_root=tmp_path, identity="main")
    db_writer.write_db([post()], tmp_path / "a.db", plan=a)
    db_writer.write_db([post()], tmp_path / "c.db", plan=c)
    ma, mc = db_writer.read_meta(tmp_path / "a.db"), db_writer.read_meta(tmp_path / "c.db")
    assert (ma["account_mode"], ma["collected_by"]) == ("A", "scraper-process")
    assert (mc["account_mode"], mc["collected_by"]) == ("C", "core-collect")
    assert ma["collected_by"] != mc["collected_by"]
    assert account_mode.check_meta(a, mc) and account_mode.check_meta(c, ma)


def test_each_run_records_its_own_mode(tmp_path):
    plan_a = account_mode.resolve("A", state_root=tmp_path, identity="main")
    plan_c = account_mode.resolve("C", state_root=tmp_path, identity="main")
    db_writer.write_db([post()], tmp_path / "s.db", plan=plan_a)
    db_writer.write_db([post(id="p2")], tmp_path / "s.db", plan=plan_c)
    got = [(r["mode"], r["collected_by"], r["account_mode"])
           for r in rows(tmp_path / "s.db", "SELECT * FROM runs ORDER BY id")]
    assert got == [("A", "scraper-process", "A"), ("C", "core-collect", "C")]


def test_an_unattributed_run_is_a_check_meta_problem_not_a_guess(tmp_path):
    """No plan and no identity must not become an invented identity: the DB
    says mode A (the module's own default, the same one `resolve(None)` uses)
    with an empty identity, and `check_meta` reports it."""
    db_writer.write_db([post()], tmp_path / "s.db")
    meta = db_writer.read_meta(tmp_path / "s.db")
    assert meta["account_mode"] == account_mode.DEFAULT_MODE
    assert meta["identity"] == ""
    plan = account_mode.resolve("A", state_root=tmp_path, identity="main")
    assert any("identity" in p for p in account_mode.check_meta(plan, meta))


def test_a_mode_that_is_not_a_or_c_is_refused(tmp_path):
    """No silent fallback to A: a deployment that asks for something else has
    a broken config, and the DB must not launder it."""
    with pytest.raises(account_mode.ModeError):
        db_writer.write_db([post()], tmp_path / "s.db", mode="B")


# ---------------------------------------------------------------- bookkeeping
def test_a_run_is_recorded_with_its_window_and_its_counting(db):
    s = db_writer.write_db([post(comments=comments())], db, identity="main",
                           started_at=ABS)
    run = rows(db, "SELECT * FROM runs")[0]
    assert run["id"] == s["run_id"] == 1
    assert run["started_at"] == pytest.approx(ABS)
    assert run["finished_at"] >= run["started_at"]
    assert run["last_wall"] == pytest.approx(run["finished_at"])
    assert (run["rows_in"], run["rows_kept"], run["rows_rejected"]) == (3, 3, 0)
    assert run["reason"] == "" and run["reason_counts"] == "{}"
    assert run["identity"] == "main" and run["mode"] == "A"


def test_rerunning_the_same_scrape_is_idempotent(db):
    """Same scrape twice: one row per observation, the first sighting's
    `first_collected_at`/`first_run_id` intact, and a second `runs` row (the
    ledger grows; the observations do not)."""
    src = [post(comments=comments())]
    first = db_writer.write_db(src, db, identity="main")
    time.sleep(0.01)
    second = db_writer.write_db(src, db, identity="main")
    assert first["rows_kept"] == second["rows_kept"] == 3
    assert len(rows(db)) == 3
    book = rows(db, "SELECT dedup, first_run_id, run_id, first_collected_at,"
                    " collected_at FROM observations ORDER BY id")
    assert len({b["dedup"] for b in book}) == 3
    assert [b["first_run_id"] for b in book] == [1, 1, 1]
    assert [b["run_id"] for b in book] == [2, 2, 2]
    assert book[0]["first_collected_at"] < book[0]["collected_at"] or \
        book[0]["first_collected_at"] == pytest.approx(book[0]["collected_at"], abs=1)
    assert len(rows(db, "SELECT * FROM runs")) == 2


# --------------------------------------------------------------- two DB files
def test_the_scraper_db_is_not_the_core_database_and_leaves_it_alone(tmp_path):
    """Brief F.3: `<state>/facebook.db` (core, WAL) and
    `<state>/facebook/scraper.db` (this writer) are different files, so a
    scrape never blocks a patrol."""
    target = db_writer.default_db_path(tmp_path)
    assert target == tmp_path / "facebook" / "scraper.db"
    core = tmp_path / "facebook.db"
    assert target != core
    conn = sqlite3.connect(str(core))
    conn.execute("CREATE TABLE events (id INTEGER PRIMARY KEY, dedup TEXT UNIQUE,"
                 " raw_json TEXT)")
    conn.execute("INSERT INTO events(dedup,raw_json) VALUES('x','y')")
    conn.commit()
    conn.close()
    before = core.read_bytes()
    db_writer.write_db([post(comments=comments())], target, identity="main")
    assert core.read_bytes() == before
    w = sqlite3.connect(str(target))
    assert w.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert w.execute("SELECT count(*) FROM observations").fetchone()[0] == 3
    w.close()


# --------------------------------------------------------- the two entry points
def test_standalone_entry_point_produces_the_same_db(tmp_path, capsys):
    """Mode A: a one-shot run has no core config to ask, so it feeds the
    engine's own `raw.jsonl` to the same writer."""
    raw = tmp_path / "raw.jsonl"
    raw.write_text("\n".join(json.dumps(x, ensure_ascii=False)
                             for x in [post(), post(id="p2", meta={})]) + "\n",
                   encoding="utf-8")
    db = tmp_path / "out" / "scraper.db"
    assert db_writer.main([str(raw), "--db", str(db), "--identity", "main",
                           "--json"]) == 0
    out = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert out["rows_in"] == 2 and out["rows_kept"] == 1
    assert out["collected_by"] == "scraper-process"
    assert out["reason"] == db_writer.REASON_NO_TS
    assert len(rows(db)) == 1
    assert db_writer.read_meta(db)["identity"] == "main"


class _StubEngine:
    """The engine seam `collect()` drives: no browser, no network, fixed rows."""

    def __init__(self, opts, out):
        self.a, self.out_dir, self.groups = None, out, {}

    def crawl_query(self, page, topic, query):
        pass

    def enrich_pending(self, ctx, topic):
        pass

    def kept_posts(self):
        return [Post("p1", GROUP_URL, "card text", "Alice", "10", "G", ["t"], [],
                     content=BODY, comments=comments(), depth_done=2,
                     meta={"ts": ABS})]


def test_collect_writes_the_db_only_when_it_is_asked_to(tmp_path):
    """The mode-C write path is additive: without `db_path` the return dict is
    exactly what it was (a later agent reads `posts` and `raw.jsonl`), with it
    there is one extra key and the run is stamped `core-collect`."""
    plan = account_mode.resolve("C", state_root=tmp_path, identity="main")
    out = tmp_path / "scrape"
    r = collect(None, None, {"t": ["q"]}, out_dir=out, engine=_StubEngine(None, out))
    assert set(r) == {"posts", "groups", "out_dir", "topics"}
    assert "db" not in r and not (tmp_path / "facebook" / "scraper.db").exists()

    db = tmp_path / "facebook" / "scraper.db"
    r2 = collect(None, None, {"t": ["q"]}, out_dir=out,
                 engine=_StubEngine(None, out), db_path=db, plan=plan,
                 started_at=ABS)
    assert set(r2) == {"posts", "groups", "out_dir", "topics", "db"}
    assert r2["posts"] and r2["out_dir"] == str(out)
    assert r2["db"]["mode"] == "C" and r2["db"]["collected_by"] == "core-collect"
    assert r2["db"]["rows_kept"] == 3
    assert (out / "raw.jsonl").exists() is False     # the stub engine did not write
    assert rows(db, "SELECT kind FROM observations ORDER BY id") == \
        [{"kind": "post"}, {"kind": "comment"}, {"kind": "comment"}]


# ------------------------------------------------------- the measured sample
@pytest.mark.skipif(not SAMPLE.exists(),
                    reason="the recorded run-1 sample lives outside merged/")
def test_the_recorded_sample_refuses_every_post_because_the_engine_stamped_none():
    """The honest number, pinned as a runnable check: 45 `raw.jsonl` lines →
    24 unique posts + 150 comments = 174 candidates; all 24 posts are refused
    `no_absolute_ts` (this recording predates `sites/facebook.py:read_post_ts`,
    so the engine never filled `Post.meta`, and no permalink in the sample
    carries a time parameter), while every comment clears §1 on its own
    relative label. 24/174 = 13.8% refused, 100% of post rows. A scrape taken
    after the capture change also clears the post rows — see the §1 capture
    tests above — but this measured refusal is the sample's, and stays."""
    lines = len(SAMPLE.read_text(encoding="utf-8").splitlines())
    folded = db_writer.fold_posts(db_writer.load_source(SAMPLE))
    kept, rejected = db_writer.build_rows(folded, collected_at=time.time())
    assert (lines, len(folded)) == (45, 24)
    assert len(kept) + len(rejected) == 174
    assert len(rejected) == 24
    assert {r["reason"] for r in rejected} == {db_writer.REASON_NO_TS}
    assert {r["kind"] for r in rejected} == {"post"}
    assert len(kept) == 150 and {r["kind"] for r in kept} == {"comment"}
    assert len(rejected) / (len(kept) + len(rejected)) == pytest.approx(24 / 174)
