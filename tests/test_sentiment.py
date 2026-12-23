"""M7.3 radar: the sentiment time series, the wind curves it feeds, the
penetration ratio over it, and the two-layer notables influence — all
deterministic. The whole path runs on the fake pack, so nothing here calls
an LLM (the acceptance's "no model in the loop" is true by construction).

The shared campaign db and the shared ledger are fenced off the machine by
conftest's module-scoped fixtures, so these checks read the files the suite
wrote, not the operator's.
"""

import sqlite3
import time
from pathlib import Path

from conftest import Facebook, cfg_text, payload
from soc.core import campaign, notables
from soc.core.step import App


def _app(fb):
    """A cfg object for the module-level campaign calls, pointed at the
    harness deployment's own folder and state."""
    return App(config=str(fb.config), state=str(fb.state))


def _samples(fb):
    return fb.db().execute(
        "SELECT event_id, container_id, score, intensity, verdict "
        "FROM sentiment_samples ORDER BY id").fetchall()


def test_triage_answer_records_a_sentiment_sample(live_no_first_seen):
    """The M7.3 acceptance, part one: answering a triage order with a
    sentiment read writes one row into the deployment's own
    sentiment_samples table. The score and intensity are stored as given —
    the brain produced them, the tool does not reinterpret them."""
    fb = live_no_first_seen
    tris = fb.triage_orders()
    assert tris, "the fixture should open at least one triage order"
    tri = tris[0]
    r = fb.answer(tri["order_id"], verdict="ai_auto",
                  reason="a plain question", sentiment=0.6, intensity=0.8)
    assert r.rc == 0, r
    rows = _samples(fb)
    assert rows, "answering with a sentiment must leave a sample"
    row = rows[0]
    assert abs(row["score"] - 0.6) < 1e-6, row
    assert abs(row["intensity"] - 0.8) < 1e-6, row
    # answering the same triage twice does not create a second sample: the
    # unique event id is the guard (insert-or-ignore)
    fb.answer(tri["order_id"], verdict="ai_auto", reason="a plain question",
              sentiment=-0.3)
    again = fb.db().execute(
        "SELECT COUNT(*) n FROM sentiment_samples WHERE event_id=?",
        (row["event_id"],)).fetchone()
    assert again["n"] == 1, again


def test_sentiment_without_a_read_leaves_no_sample(live_no_first_seen):
    """A triage answer that carries no sentiment is still a complete answer;
    it simply leaves no radar sample. The field is optional, additive."""
    fb = live_no_first_seen
    tri = fb.triage_orders()[0]
    r = fb.answer(tri["order_id"], verdict="ai_auto", reason="a plain question")
    assert r.rc == 0, r
    assert not _samples(fb), "no sentiment, no sample"


def test_out_of_range_sentiment_is_rejected_before_writing(live_no_first_seen):
    """A bad number cannot half-close the order: validation runs before the
    event is touched, so a rejected answer leaves no sample and no verdict."""
    fb = live_no_first_seen
    tri = fb.triage_orders()[0]
    r = fb.answer(tri["order_id"], verdict="ai_auto", reason="x",
                  sentiment=1.5)
    assert r.rc == 1, r
    assert "sentiment" in (r.out + r.err), r
    assert not _samples(fb), "a rejected answer writes nothing"


def test_campaign_status_draws_the_wind_curve(live_no_first_seen):
    """The M7.3 acceptance, part two: once a deployment has a sentiment
    sample, `soc campaign status` aggregates it into a per-container wind
    curve, read-only across this machine's deployments (the same shape as
    status-all — no cross-database join, no second store)."""
    fb = live_no_first_seen
    tri = fb.triage_orders()[0]
    fb.answer(tri["order_id"], verdict="ai_auto", reason="a plain question",
              sentiment=0.4, intensity=0.5)
    r = fb("campaign", "status", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    wind = out.get("wind") or {}
    assert wind.get("containers"), out
    total = sum(int(w["n"]) for w in wind["containers"])
    assert total >= 1, wind
    # the curve carries the deployment's sample, not a zero silently
    assert any(w["n"] >= 1 for w in wind["containers"]), wind


def test_wind_curves_group_the_same_container_across_deployments(tmp_path,
                                                                 capsys):
    """Two deployments that patrolled the same container key read as one
    curve: the aggregation groups by container key, not by deployment, so a
    place seen by two accounts is one wind, not two."""
    a = Facebook(tmp_path / "a", capsys, cfg_text())
    b = Facebook(tmp_path / "b", capsys, cfg_text())
    a.setup()
    b.setup()
    app_a, app_b = _app(a), _app(b)
    # a sample in each deployment's own db, same container key. Each
    # deployment gets its own container row (different id, same key); the
    # aggregation groups by key, so the two read as one wind.
    for dep in (a, b):
        cur = dep.db().execute(
            "INSERT INTO containers(key, kind) VALUES(?, ?)",
            ("group-shared", "group"))
        cid = int(cur.lastrowid)
        dep.db().execute(
            "INSERT INTO sentiment_samples(event_id, container_id, score,"
            " intensity, verdict, ts) VALUES(?,?,?,?,?,?)",
            (1, cid, 0.5, 0.5, "ai_auto", time.time()))
        dep.db().commit()
    wind = campaign.wind_curves(app_a.cfg)
    keys = [w["container"] for w in wind["containers"]]
    assert "group-shared" in keys, wind
    one = next(w for w in wind["containers"] if w["container"] == "group-shared")
    assert one["n"] == 2, one  # both deployments' samples, one curve


def test_penetration_reports_ratio_against_the_baseline(fb):
    """Campaign posts as a share of the target's baseline discussion, with
    the threshold the definition declares (ARMY-EVIDENCE F3: the committed
    minority tips at 15-25%, and a negative contamination tips lower). The
    ratio is reported beside the absolute count, never instead of it."""
    fb("init")
    d = Path(fb.state) / "campaigns" / "pen1.toml"
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_text('ticker = "0050"\nthesis = "test"\n'
                 '[penetration]\nbaseline = 10\ncritical = 0.2\n',
                 encoding="utf-8")
    app = _app(fb)
    db, path, problem = campaign._open(write=True)
    assert db is not None, problem
    try:
        for i in range(3):
            db.execute(
                "INSERT OR IGNORE INTO post_refs(campaign, deployment,"
                " platform, identity, event_id, draft_id, phase, angle, ts)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                ("pen1", "dep-a", "facebook", "tester", i, i, "quiet", "",
                 time.time()))
        db.commit()
    finally:
        db.close()
    pen = campaign.penetration(app.cfg, "pen1")
    assert pen["posts"] == 3, pen
    assert pen["baseline"] == 10, pen
    assert abs(pen["ratio"] - 0.3) < 1e-6, pen
    assert pen["critical"] == 0.2, pen
    assert pen["tipping"] is True, pen  # 30% is over the 20% critical


def test_penetration_without_a_baseline_reports_count_only(fb):
    """No declared baseline means no ratio — the absolute count is still
    reported, and the ratio is zero rather than a misleading number."""
    fb("init")
    d = Path(fb.state) / "campaigns" / "pen2.toml"
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_text('ticker = "0050"\nthesis = "test"\n', encoding="utf-8")
    app = _app(fb)
    pen = campaign.penetration(app.cfg, "pen2")
    assert pen["baseline"] == 0, pen
    assert pen["ratio"] == 0.0, pen
    assert pen["tipping"] is False, pen


def test_notable_influence_is_two_separate_layers(fb):
    """The influence counters are deterministic evidence, not a model, and
    the two layers are measured separately (ARMY-EVIDENCE C3): reply_count
    is the hub's own reach (command), replier_count is the distinct
    amplifiers around it (amplify)."""
    fb("init")
    app = _app(fb)
    st = app.st
    notables.upsert(st, "韓國瑜", "notable", url="", category="politician",
                    confidence=0.95, evidence="test seed")
    notables.record_influence(st, "韓國瑜", "", replies=3, repliers=2)
    rows = notables.influence(st)
    han = next(r for r in rows if r["name"] == "韓國瑜")
    assert han["command"] == 3, han
    assert han["amplify"] == 2, han


def test_record_influence_does_not_promote_a_stranger(fb):
    """Being replied to does not put a stranger into the notable list: the
    counter only lands on a row that already exists."""
    fb("init")
    app = _app(fb)
    st = app.st
    changed = notables.record_influence(st, "路人不認識", "", replies=1,
                                        repliers=1)
    assert changed == 0, changed
    assert not st.notable("路人不認識"), "a stranger stayed a stranger"


def test_reply_patrol_records_notable_influence(tmp_path, capsys):
    """A reply from a seeded notable is deterministic evidence of that
    notable's reach: the reply patrol counts it into the notables table.
    The whole path is the fake pack — no LLM is called."""
    extra = ('[[providers.fake.replies]]\n'
             'author = "韓國瑜"\n'
             'text = "@tester 今天確實有來固樁"\n'
             'person_url = "https://www.facebook.com/KweilinKwt"\n'
             'time_label = "1 分鐘前"\n')
    f = Facebook(tmp_path, capsys, cfg_text(providers_extra=extra))
    f.setup()
    f.round()  # patrol: the reply is observed, influence recorded
    row = f.db().execute(
        "SELECT reply_count, replier_count FROM notables "
        "WHERE name='韓國瑜'").fetchone()
    assert row is not None, "韓國瑜 is seeded; the reply should find him"
    assert row["reply_count"] >= 1, row
    assert row["replier_count"] >= 1, row