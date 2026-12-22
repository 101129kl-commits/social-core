"""M7.1: the campaign layer — definition, shared state, verbs, and the one
thing that makes it a layer and not a second system: the deployment stays
the only sender, and a phase move re-arms every deployment's dry run
through the consent snapshot it already has.

Everything runs offline: fake pack, throwaway deployment, fake clock. The
shared campaign db is fenced off the machine by conftest's module-scoped
`shared_campaign_off_the_machine` (the same fence as the ledger), so these
checks read the shared file the suite wrote, not the operator's.
"""

import sqlite3
from pathlib import Path

from conftest import Facebook, cfg_text, payload
from soc.core import campaign


def _checks(fb):
    r = fb("doctor", "--json")
    assert r.rc in (0, 1), r
    return {c["name"]: c for c in payload(r.json)["checks"]}


def _warns(fb):
    return payload(fb("doctor", "--json").json)["warnings"]


def test_new_creates_definition_declares_and_enters(fb):
    assert fb("init").rc == 0, fb
    r = fb("campaign", "new", "mycamp", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    assert out["id"] == "mycamp", out
    assert out["phase"] == "quiet", out
    def_path = Path(fb.state) / "campaigns" / "mycamp.toml"
    assert def_path.exists(), def_path
    # declared in the machine-written layer, not the human-owned file
    local = (fb.home / "local.toml").read_text(encoding="utf-8")
    assert 'id = "mycamp"' in local, local
    # and the shared db has the state row plus the creation history line
    state = campaign.get_state("mycamp")
    assert state and state["phase"] == "quiet", state
    hist = campaign.history("mycamp")
    assert len(hist) == 1 and hist[0]["note"] == "campaign created", hist


def test_new_refuses_to_overwrite(fb):
    assert fb("init").rc == 0, fb
    assert fb("campaign", "new", "mycamp").rc == 0, fb
    r = fb("campaign", "new", "mycamp", json=True)
    assert r.rc == 1, r
    assert "already exists" in (r.out + r.err), r


def test_show_lists_what_exists_when_nothing_is_declared(fb):
    assert fb("init").rc == 0, fb
    # a definition written by hand, without declaring it in any config
    d = Path(fb.state) / "campaigns" / "hand.toml"
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_text('ticker = "0050"\nthesis = "hand-written"\n',
                 encoding="utf-8")
    r = fb("campaign", "show", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    ids = [row["id"] for row in out["definitions"]]
    assert "hand" in ids, ids


def test_show_reads_definition_phase_and_history(fb):
    assert fb("init").rc == 0, fb
    assert fb("campaign", "new", "mycamp").rc == 0, fb
    assert fb("campaign", "phase", "boom", "--note", "testing").rc == 0, fb
    r = fb("campaign", "show", "mycamp", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    assert out["definition"]["ticker"] == "2330", out["definition"]
    assert out["state"]["phase"] == "boom", out["state"]
    assert len(out["history"]) == 2, out["history"]
    assert out["history"][0]["phase"] == "boom", out["history"]


def test_phase_rejects_a_name_outside_the_script(fb):
    # a fresh id: the shared db is module-scoped, so an earlier test may
    # already have moved another campaign's phase — this test only owes the
    # proof that a bad name changes nothing
    assert fb("init").rc == 0, fb
    assert fb("campaign", "new", "reject1").rc == 0, fb
    before = campaign.get_state("reject1")["phase"]
    r = fb("campaign", "phase", "nonsense", json=True)
    assert r.rc == 1, r
    assert campaign.get_state("reject1")["phase"] == before


def test_round_records_post_references_as_references_only(live_no_first_seen):
    """The M7.1 acceptance: a full offline round with a real send, and the
    shared db holding the reference — deployment key + event id, never the
    post text (law 5: the post's truth stays in the deployment's own db)."""
    fb = live_no_first_seen   # setup() done; strangers may auto-send
    assert fb("campaign", "new", "camp1").rc == 0, fb
    # declaring a campaign is a change to what was agreed, so the next
    # round re-arms once: grant again, like a person would
    r = fb("consent", "grant", "--note", "joined the campaign", json=True)
    assert r.rc == 0, r
    _res, gen = fb.answer_first("有人問了個問題，我先答一句")
    assert gen, "no gen order opened: the fixture flow changed"
    r = fb.round()
    assert r.rc == 0, r
    assert fb.spool(), "nothing was sent: the rehearsal flow changed"
    db = sqlite3.connect(str(campaign.shared_path()))
    db.row_factory = sqlite3.Row
    try:
        rows = [dict(x) for x in db.execute(
            "SELECT * FROM post_refs WHERE campaign='camp1'")]
    finally:
        db.close()
    assert len(rows) == 1, rows
    row = rows[0]
    assert row["deployment"] == str(Path(fb.home).resolve()), row
    assert row["platform"] == "facebook", row
    assert row["identity"] == "tester", row
    assert row["event_id"] > 0, row
    # references only: no column holds the text, and the text is nowhere
    # in the shared file (its WAL included)
    assert "text" not in row, sorted(row)
    blob = b""
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(campaign.shared_path()) + suffix)
        if p.exists():
            blob += p.read_bytes()
    assert fb.spool()[0]["text"].encode("utf-8") not in blob
    # and the verb reports it: last post time and reference count
    r = fb("campaign", "status", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    c = next(x for x in out["campaigns"] if x["id"] == "camp1")
    assert c["refs"] == 1, c
    assert len(c["deployments"]) == 1, c
    assert c["deployments"][0]["last_post_at"] > 0, c


def test_a_phase_move_rearms_every_deployment(tmp_path, capsys):
    """§3's brake: a human types the move once, and every deployment that
    declared the campaign is back to rehearsing on its next round — the
    phase rides in the consent snapshot like persona does, so the shared
    db is what notifies them."""
    a = Facebook(tmp_path / "a", capsys, cfg_text())
    b = Facebook(tmp_path / "b", capsys, cfg_text())
    a.setup()
    b.setup()
    assert a("campaign", "new", "camp1").rc == 0, a
    # b joins the same campaign by declaring it by hand
    assert b("config", "set", "campaign.id", "camp1").rc == 0, b
    # both re-arm once because the campaign key appeared after they agreed
    assert payload(a.round().json)["consent"]["dry_run"] is True
    assert payload(b.round().json)["consent"]["dry_run"] is True
    assert a("consent", "grant", "--note", "joined").rc == 0, a
    assert b("consent", "grant", "--note", "joined").rc == 0, b
    # both send-ready at quiet
    assert payload(a.round().json)["consent"]["dry_run"] is False
    assert payload(b.round().json)["consent"]["dry_run"] is False
    # a human moves the phase from a; b types nothing
    assert a("campaign", "phase", "boom", "--note", "move").rc == 0, a
    ra = payload(a.round().json)
    rb = payload(b.round().json)
    assert ra["consent"]["dry_run"] is True, ra["consent"]
    assert rb["consent"]["dry_run"] is True, rb["consent"]
    shown = b.json("consent", "show")
    keys = [c["key"] for c in shown["changed"]]
    assert "state.campaign_phase" in keys, keys
    # and a fresh grant carries it through
    assert a("consent", "grant", "--note", "boom ok").rc == 0, a
    assert payload(a.round().json)["consent"]["dry_run"] is False


def test_doctor_reports_the_four_states(fb):
    assert fb("init").rc == 0, fb
    # off: honest and green
    row = _checks(fb)["campaign"]
    assert row["ok"] is True and "off" in row["detail"], row
    # declared, definition missing: red
    assert fb("config", "set", "campaign.id", "ghost").rc == 0, fb
    row = _checks(fb)["campaign"]
    assert row["ok"] is False, row
    # declared, definition present, never entered: green with a warning
    d = Path(fb.state) / "campaigns" / "hand.toml"
    d.parent.mkdir(parents=True, exist_ok=True)
    d.write_text('ticker = "0050"\nthesis = "hand-written"\n',
                 encoding="utf-8")
    assert fb("config", "set", "campaign.id", "hand").rc == 0, fb
    row = _checks(fb)["campaign"]
    assert row["ok"] is True, row
    assert any("not entered" in w for w in _warns(fb)), row
    # entered: green, and the phase is named
    assert fb("campaign", "new", "camp1").rc == 0, fb
    assert fb("campaign", "phase", "boom").rc == 0, fb
    row = _checks(fb)["campaign"]
    assert row["ok"] is True and "boom" in row["detail"], row