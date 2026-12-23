"""M7.5: feedback — the attribution table, the fatigue finding, and the two
deterministic self-pollution checks. Pure arithmetic over declared sources:
post references in the shared db, price observations in the declared journal,
sentiment in each deployment's own database. Nothing here calls a model (the
acceptance's "no LLM in the loop" is true by construction).

The shared campaign db and the shared ledger are fenced off the machine by
conftest's module-scoped fixtures, so these checks read the files the suite
wrote, not the operator's. Every test carries its own campaign id: the fence
is module-scoped, so a shared id would leak one test's posts into another's
table (the lesson the prompt-module flake taught).
"""

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

from conftest import Facebook, cfg_text
from soc.core import campaign, ledger, util
from soc.core.step import App

SAME = "台積電今天外資大買，法人都在掃貨，明天繼續加碼，訊號很明確"
OTHER = "週末打算去河邊散步，空氣很好，順便買個晚餐回家吃"


def _app(fb):
    """A cfg object for the module-level campaign calls, pointed at the
    harness deployment's own folder and state."""
    return App(config=str(fb.config), state=str(fb.state))


def _declare(fb, cid, journal=None, extra=""):
    """Declare a campaign, then rewrite its definition so this test owns
    every field: budget, and (when asked) a journal path and extra tables.
    Top-level keys stay above the first [table] header, the TOML rule the
    template itself states."""
    assert fb("campaign", "new", cid).rc == 0, fb
    def_path = Path(fb.state) / "campaigns" / f"{cid}.toml"
    lines = ['ticker = "2330"',
             'thesis = "test campaign: the effect reads numbers, not stories"',
             "[budget]\nper_angle = 2"]
    if journal is not None:
        slash = str(journal).replace(chr(92), "/")
        lines.insert(2, f'journal_path = "{slash}"')
    if extra:
        lines.append(extra)
    def_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    r = fb("consent", "grant", "--note", "joined the campaign", json=True)
    assert r.rc == 0, r
    return fb


def _refs(cid, deployment, posts, angle="", ts=None):
    """Fake sent-post references in the shared db — the shape `record_sends`
    writes, minus the drafts they point at (the effect counts references).
    `ts` pins the post time when a test needs one exact instant (the minute
    windows read the clock, so an implicit time.time() would race the
    fixture's fake clock)."""
    db, path, problem = campaign._open(write=True)
    assert db is not None, problem
    when = time.time() if ts is None else float(ts)
    try:
        for i in range(posts):
            db.execute(
                "INSERT OR IGNORE INTO post_refs(campaign, deployment,"
                " platform, identity, event_id, draft_id, phase, angle, ts)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (cid, deployment, "facebook", "tester", i, i, "quiet", angle,
                 when))
        db.commit()
    finally:
        db.close()

def test_the_effect_table_carries_the_day_windows(tmp_path, capsys):
    """The M7.5 acceptance: fixture price data plus three fake posts produce
    an effect table with the +1-day and +20-day columns filled. The baseline
    is the close BEFORE the post day, so +0 is the post day's own move and
    +20 is where the reversal shows (ARMY-EVIDENCE F1)."""
    f = Facebook(tmp_path, capsys, cfg_text())
    f.setup()
    journal = tmp_path / "journal.json"
    _declare(f, "eff1", journal=journal)
    app = _app(f)
    today = util.day_str(None, app.cfg.tz)
    d = datetime.strptime(today, "%Y-%m-%d")

    def day(n):
        return (d + timedelta(days=n)).strftime("%Y-%m-%d")

    # close before the post: 100; post day: 110 (+10%); +1: 121 (+21%);
    # +5: 132 (+32%); +20: 99 (-1%, the reversal the window exists to catch)
    journal.write_text(json.dumps([{
        "ticker": "2330",
        "history": [{"date": day(-1), "close": 100.0},
                    {"date": day(0), "close": 110.0},
                    {"date": day(1), "close": 121.0},
                    {"date": day(5), "close": 132.0},
                    {"date": day(20), "close": 99.0}],
    }], ensure_ascii=False), encoding="utf-8")
    # three fake posts today under two angles, as recorded references: two
    # under fundamental, one under technical (the A/B split the table shows)
    _refs("eff1", "dep-eff1", 2, angle="fundamental")
    _refs("eff1", "dep-eff1b", 1, angle="technical")
    out = campaign.effect(app.cfg, "eff1")
    assert out["problems"] == [], out["problems"]
    assert out["posts"] == 3, out
    groups = {(g["angle"], g["variant"]): g for g in out["groups"]}
    fund = groups[("fundamental", -1)]
    assert fund["posts"] == 2, fund
    assert abs(fund["lift"]["+0"]["mean_pct"] - 10.0) < 1e-6, fund
    assert abs(fund["lift"]["+1"]["mean_pct"] - 21.0) < 1e-6, fund
    assert abs(fund["lift"]["+5"]["mean_pct"] - 32.0) < 1e-6, fund
    assert abs(fund["lift"]["+20"]["mean_pct"] - (-1.0)) < 1e-6, fund
    assert fund["lift"]["+20"]["n"] == 2, fund
    tech = groups[("technical", -1)]
    assert tech["posts"] == 1, tech
    assert abs(tech["lift"]["+1"]["mean_pct"] - 21.0) < 1e-6, tech
    # the verb runs end to end and prints the same table
    r = f("campaign", "effect", json=True)
    assert r.rc == 0, r
    assert "+20" in r.out, r.out[:400]

def test_effect_without_price_history_says_so(tmp_path, capsys):
    """A journal row with no `history` has no prices to attribute: the post
    count is still reported, every lift cell stays None, and the note names
    the gap — never a fake zero."""
    f = Facebook(tmp_path / "b", capsys, cfg_text())
    f.setup()
    journal = tmp_path / "journal2.json"
    _declare(f, "eff2", journal=journal)
    journal.write_text(json.dumps([{"ticker": "2330"}]), encoding="utf-8")
    app = _app(f)
    _refs("eff2", "dep-eff2", 1)
    out = campaign.effect(app.cfg, "eff2")
    assert out["posts"] == 1, out
    g = out["groups"][0]
    assert all(cell["mean_pct"] is None for cell in g["lift"].values()), g
    assert all(cell["mean_pct"] is None for cell in g["minutes"].values()), g
    assert any("history" in n for n in out["notes"]), out["notes"]


def test_the_minute_windows_read_timestamps(tmp_path, capsys):
    """The intraday windows only mean anything with timestamps: one history
    entry per minute mark gives the 5/30/60-minute lifts, and the day cells
    stay None because no dated close exists."""
    f = Facebook(tmp_path / "m", capsys, cfg_text())
    f.setup()
    journal = tmp_path / "journal3.json"
    _declare(f, "eff3", journal=journal)
    now = time.time()
    journal.write_text(json.dumps([{
        "ticker": "2330",
        "history": [{"ts": now, "close": 100.0},
                    {"ts": now + 5 * 60, "close": 102.0},
                    {"ts": now + 30 * 60, "close": 105.0},
                    {"ts": now + 60 * 60, "close": 108.0}],
    }]), encoding="utf-8")
    app = _app(f)
    # the post sits exactly on the first observation, so each minute window
    # lands exactly on the observation N minutes later (an exact pair)
    _refs("eff3", "dep-eff3", 1, ts=now)
    out = campaign.effect(app.cfg, "eff3")
    g = out["groups"][0]
    assert abs(g["minutes"]["5m"]["mean_pct"] - 2.0) < 1e-6, g
    assert abs(g["minutes"]["30m"]["mean_pct"] - 5.0) < 1e-6, g
    assert abs(g["minutes"]["60m"]["mean_pct"] - 8.0) < 1e-6, g

def test_fatigue_finding_appears_past_the_budget_and_rides_a_risk_order(
        tmp_path, capsys):
    """Budget is 2 per angle; three posts under one angle is past it. The
    finding names the angle and the count (verdict-inflation shape), and the
    `risk` verb turns it into the one open risk work order the outside brain
    answers."""
    f = Facebook(tmp_path / "fat", capsys, cfg_text())
    f.setup()
    _declare(f, "fat1")
    app = _app(f)
    _refs("fat1", "dep-fat", 3, angle="fundamental")
    found = app.findings()
    hits = [x for x in found if "campaign fatigue" in x]
    assert hits, found
    assert "'fundamental'" in hits[0] and "3" in hits[0], hits
    r = f("risk", json=True)
    assert r.rc == 0, r
    orders = [o for o in app.st.orders(kind="risk", status="open", limit=5)]
    assert orders, "the risk verb must leave one open work order"
    assert any("campaign fatigue" in x
               for x in json.loads(orders[0]["payload_json"] or "{}")
               .get("findings") or []), orders

def test_two_similar_posts_trigger_the_template_finding(tmp_path, capsys):
    """Two deployments of one campaign posting near-identical text is the
    matrix sounding like one voice (AIMM 2025 scores coordination at
    pairwise similarity above 0.8). The text is read from each deployment's
    own database, read-only; a deployment that repeats ITSELF is the
    humanizer's guard's job, not this check's."""
    a = Facebook(tmp_path / "a", capsys, cfg_text())
    b = Facebook(tmp_path / "b", capsys, cfg_text())
    a.setup()
    b.setup()
    _declare(a, "pol1")
    _declare(b, "pol1")
    key_a = ledger.deployment_key(_app(a).cfg)
    key_b = ledger.deployment_key(_app(b).cfg)

    def _posted(fb, key, draft_id):
        db, path, problem = campaign._open(write=True)
        assert db is not None, problem
        try:
            db.execute(
                "INSERT OR IGNORE INTO post_refs(campaign, deployment,"
                " platform, identity, event_id, draft_id, phase, angle, ts)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                ("pol1", key, "facebook", "tester", 0, draft_id, "quiet", "",
                 time.time()))
            db.commit()
        finally:
            db.close()

    def _draft(fb, text):
        cur = fb.db().execute(
            "INSERT INTO drafts(event_id, text, gate, status, created_at,"
            " updated_at) VALUES(?,?,?,?,?,?)",
            (0, text, "tier", "sent", time.time(), time.time()))
        did = int(cur.lastrowid)
        fb.db().commit()
        return did

    id_a = _draft(a, SAME)
    id_b = _draft(b, SAME)
    _posted(a, key_a, id_a)
    _posted(b, key_b, id_b)
    app_a = _app(a)
    poll = campaign.pollution(app_a.cfg, "pol1")
    assert poll["template_hit"], poll
    assert poll["pairs"][0]["sim"] > 0.8, poll
    found = app_a.findings()
    assert any("template signature" in x for x in found), found
    # a different text breaks the pair: the check reads what was posted,
    # not what the campaign intends
    b.db().execute("UPDATE drafts SET text=? WHERE id=?", (OTHER, id_b))
    b.db().commit()
    poll = campaign.pollution(app_a.cfg, "pol1")
    assert not poll["template_hit"], poll
    found = app_a.findings()
    assert not any("template signature" in x for x in found), found

def test_bot_share_finding_when_the_matrix_outruns_the_baseline(
        tmp_path, capsys):
    """Three posts against a declared baseline of 2 is 150% of the baseline
    discussion — over any sane ceiling. The denominator is the one declared
    [penetration] baseline (one fact, one source); the ceiling is this
    definition's [pollution] max_share."""
    f = Facebook(tmp_path / "shr", capsys, cfg_text())
    f.setup()
    _declare(f, "shr1", extra="[penetration]\nbaseline = 2\ncritical = 0.2\n"
                              "[pollution]\nmax_sim = 0.8\nmax_share = 0.2\n")
    app = _app(f)
    _refs("shr1", "dep-shr", 3)
    poll = campaign.pollution(app.cfg, "shr1")
    assert poll["share_over"], poll
    assert abs(poll["share"] - 1.5) < 1e-6, poll
    found = app.findings()
    assert any("bot share" in x for x in found), found


def test_the_pollution_checks_are_quiet_without_a_baseline(tmp_path, capsys):
    """No declared baseline means no denominator: the share stays unknown
    and only a note says so — the matrix is never told it is 0% of nothing."""
    f = Facebook(tmp_path / "qb", capsys, cfg_text())
    f.setup()
    _declare(f, "polq")
    app = _app(f)
    _refs("polq", "dep-polq", 2)
    poll = campaign.pollution(app.cfg, "polq")
    assert not poll["share_over"], poll
    assert poll["share"] == 0.0, poll
    assert any("denominator" in n for n in poll["notes"]), poll["notes"]
    assert not any("bot share" in x for x in app.findings()), app.findings()

def test_record_sends_stamps_the_variant(tmp_path, capsys):
    """The A/B column of the effect table needs the variant a post was
    recorded under: `record_sends` stamps the deployment's current
    assignment (additive column, law 4). A deployment with no assignment
    stamps -1, which readers fall back from."""
    f = Facebook(tmp_path / "v", capsys, cfg_text())
    f.setup()
    _declare(f, "stamp1")
    app = _app(f)
    db, path, problem = campaign._open(write=True)
    assert db is not None, problem
    try:
        db.execute("INSERT INTO variant_assignments(campaign, deployment,"
                   " angle, variant, assigned_at) VALUES(?,?,?,?,?)",
                   ("stamp1", ledger.deployment_key(app.cfg), "chips", 1,
                    time.time()))
        db.commit()
    finally:
        db.close()
    cur = f.db().execute(
        "INSERT INTO drafts(event_id, text, gate, status, created_at,"
        " updated_at) VALUES(?,?,?,?,?,?)",
        (0, "這檔的法人持股比例最近很低，籌碼集中在少數人身上", "tier",
         "sent", time.time(), time.time()))
    did = int(cur.lastrowid)
    f.db().commit()
    out = campaign.record_sends(app.cfg, app.st)
    assert out.get("recorded") == 1, out
    db, path, problem = campaign._open(write=False)
    try:
        row = db.execute("SELECT angle, variant FROM post_refs"
                         " WHERE campaign=? AND draft_id=?",
                         ("stamp1", did)).fetchone()
    finally:
        db.close()
    assert row is not None, "record_sends must reference the sent draft"
    assert row["angle"] == "chips", dict(row)
    assert row["variant"] == 1, dict(row)