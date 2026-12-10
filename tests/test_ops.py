"""The cold verbs: everything an operator or an outside agent does between rounds.

The hot path is five commands (`step`, `answer`, `ok`, `no`, `ack`). Everything
in this file is what makes a deployment *answerable* without a dashboard,
without grepping log files by hand, and without editing a text file to change a
number: searching what was seen, reading the append-only streams as data,
sizing and pruning the one database, and changing a setting while the knob
registry checks the spelling and the type.

Each check asserts something an operator would actually feel, not an internal:
that `facebook find` points at a command that works; that a filter it cannot apply
is announced instead of silently mixing in unfiltered rows; that the SQL door
cannot write; that a prune throws away the scraped blob but keeps the thread
traceable; and that no tool ever rewrites the commented config file a human
owns.
"""

import csv
import json
import sqlite3
import time
from pathlib import Path

from soc.core import observe
from soc.core.step import App

# Short enough to auto-send (gate.max_auto_len is 40 in the harness config),
# and varied enough that the near-duplicate memory does not eat them.
SENTENCES = [
    "讓我幫你看看,週六我在場,可以在門口發水果。",
    "我帶水果去,三點到,需要幫忙搬桌子嗎?",
    "週六見,記得帶水果,桌子我來搬。",
    "聚會地點我幫你問,有人要帶甜點嗎?",
    "我可以在門口分水果,需要幾張桌子?",
    "芋圓聽起來很棒,我帶水果來配。",
]


def _answer_the_round(f, texts):
    """The agent half of the loop: step, then answer what it handed over.

    The tests drive the tool the way `docs/PROTOCOL.md` tells an agent to, so a
    passing suite is evidence about the real workflow and not about an internal
    shortcut: triage -> verdict -> gen -> text -> gate -> queue.
    """
    r = f.json("step")
    for order in r["orders"]:
        if not texts.__length_hint__():
            break
        kind, oid = order.get("order_kind"), order.get("order_id")
        if kind == "triage":
            got = f.answer(oid, verdict="ai_auto",
                           reason="a plain question in a group I joined")
            gid = (got.json.get("data") or {}).get("gen_order")
            if gid and texts.__length_hint__():
                f.answer(gid, text=next(texts))
        elif kind == "gen":
            f.answer(oid, text=next(texts))
    return r


def _drive(f, rounds=3):
    """Run the hot path a few times so there is real work in the streams."""
    texts = iter(SENTENCES)
    for _ in range(rounds):
        _answer_the_round(f, texts)
    return f


# ------------------------------------------------------- finding what was seen
def test_searching_finds_the_sentence_and_points_at_a_command_that_works(live):
    live.round()
    row = live.db().execute(
        "SELECT id, text, url FROM events WHERE text <> '' ORDER BY id "
        "LIMIT 1").fetchone()
    assert row, "the fake feed should have left events behind"
    word = row["text"].strip()[:6]

    r = live.json("find", word)
    assert r["count"] >= 1, r
    hits = [h for h in r["hits"] if h["source"] == "event" and h["id"] == row["id"]]
    assert hits, r
    hit = hits[0]
    assert word in hit["text"]
    # the row shape is stable and machine-readable, because the agent reading
    # it is a program and not a person with eyes
    assert {"source", "id", "kind", "author", "container", "text", "url", "ts",
            "status", "follow"} <= set(hit), hit
    # every hit says what the next click should be, and that click works
    assert hit["follow"] == f"facebook trace e{row['id']}", hit
    t = live("trace", f"e{row['id']}", json=True)
    assert t.rc == 0, t
    assert t.json["found"] and t.json["event"]["id"] == row["id"], t.json

    # the human view names the same id, so a person and an agent reading the
    # same screen get to the same place
    h = live("find", word)
    assert f"e{row['id']}" in h.out, h

    # reverse lookup: you have a link and want to know whether facebook has ever
    # seen it. The canonical row shape carries a url for exactly this.
    assert hit["url"], "events must carry a url — that is the read contract"
    again = live.json("find", hit["url"])
    assert any(x["source"] == "event" and x["id"] == row["id"]
               for x in again["hits"]), again


def test_a_filter_it_cannot_apply_is_said_out_loud_not_quietly_dropped(live):
    live.round()
    row = live.db().execute(
        "SELECT e.id AS id, c.key AS container, e.text AS text FROM events e "
        "JOIN containers c ON c.id = e.container_id WHERE e.text <> '' "
        "ORDER BY e.id LIMIT 1").fetchone()
    assert row, "expected an event inside a container"
    word = row["text"].strip()[:6]

    r = live.json("find", word, "--container", row["container"])
    assert r["filters"]["container"] == row["container"], r
    events = [x for x in r["hits"] if x["source"] == "event"]
    assert any(x["id"] == row["id"] for x in events), r
    # the filter really narrowed the events, it was not decoration
    for hit in events:
        assert hit["container"] == row["container"], hit
    # ...and it admitted that a draft has no container column, rather than
    # showing you unfiltered drafts as if they had matched your scope. A result
    # list that quietly ignores one of your conditions is more dangerous than
    # no result at all, because you act on it.
    assert r["skipped"], r
    assert "container" in " ".join(r["skipped"]), r

    # a search that matches nothing says so, and does not make it an error:
    # "did this ever happen?" is a legitimate question with an empty answer
    empty = live("find", "zzzz-no-such-phrase")
    assert empty.rc == 0, empty
    # zero hits is only useful if it says why and what to do next: either
    # nothing has been read yet, or it has, and this needle is simply not in it
    again = live("find", "zzzz-no-such-phrase", json=True)
    assert again.json["next"], again
    assert any("facebook " in x for x in again.json["next"]), again
    assert "no" in empty.out.lower()


def test_the_send_stream_is_queryable_rather_than_greppable(live_no_first_seen):
    f = live_no_first_seen
    _drive(f, 3)
    assert f.audit('"event": "done"') >= 1, "expected sends on the wire"

    v = f.json("log", "--event", "done")
    assert v["count"] >= 1 and v["records"], v
    assert all(rec["event"] == "done" for rec in v["records"]), v

    # the vocabulary is printed so you never have to guess event names or
    # remember which stream they live in
    w = f.json("log", "--events")
    assert w["vocabulary"].get("audit/done", 0) >= 1, w

    # an id narrows it to that one thing, across every stream at once
    ident = next((str(rec[k]) for rec in v["records"] for k in
                  ("id", "action_id", "draft_id", "event_id")
                  if rec.get(k) not in (None, "")), "")
    assert ident, v
    narrowed = f.json("log", "--stream", "all", "--id", ident)
    assert narrowed["records"], narrowed
    assert all(ident in json.dumps(rec) for rec in narrowed["records"]), narrowed

    # chronological, oldest first: the same order the file was written in
    everything = f.json("log", "--stream", "all")
    stamps = [float(rec.get("ts") or 0) for rec in everything["records"]]
    assert stamps == sorted(stamps), everything
    assert set(everything["streams"]) >= {"audit", "work", "consent"}, everything

    # a filter that matches nothing is not an emergency
    miss = f("log", "--grep", "zzzz-no-such-thing")
    assert miss.rc == 0, miss
    assert "(nothing matched)" in miss.out, miss


def test_the_agreement_lives_in_the_same_queryable_trail_as_the_sends(live):
    live.round()
    r = live.json("log", "--stream", "consent")
    assert any(rec["event"] == "consent_granted" for rec in r["records"]), r
    granted = next(rec for rec in r["records"]
                   if rec["event"] == "consent_granted")
    assert "test harness" in granted.get("note", ""), granted
    assert granted.get("hash"), granted
    # reachable from the catch-all stream too, next to the sends it authorized
    everything = live.json("log", "--stream", "all")
    assert "consent/consent_granted" in everything["vocabulary"], everything


# ------------------------------------------------------ the one database, sized
def test_db_tables_shows_the_cost_and_a_prune_keeps_the_thread_traceable(live):
    live.round()
    info = live.json("db", "tables")
    assert info["path"].endswith("facebook.db"), info
    assert info["size_bytes"] > 0 and info["rows"] > 0, info
    assert info["tables"]["events"] >= 1, info
    assert info["events_with_raw"] >= 1, "the raw payload should still be kept"
    assert {"events_raw_rows", "draft_rows", "payload_bytes"} <= set(
        info["prunable"]), info
    assert {"events_days", "audit_days", "drafts_days", "max_db_mb"} <= set(
        info["retention"]), info

    # the bill before the purchase: --dry-run shows what would go, changes nothing
    dry = live.json("db", "prune", "--dry-run")
    assert dry["dry_run"] is True and dry["cleared_payloads"] >= 0, dry
    assert (live.db().execute("SELECT COUNT(*) n FROM events WHERE raw_json "
                              "<> ''").fetchone()["n"]
            == info["events_with_raw"]), "a dry run must not have cleared anything"

    # make the data old. The sweep is about age, and a test that waited 30 days
    # for it would not be a test.
    victim = live.db().execute("SELECT id, author, url FROM events WHERE "
                               "raw_json <> '' ORDER BY id LIMIT 1").fetchone()
    live.db().execute("UPDATE events SET ts = ts - 400*86400")
    live.db().commit()

    r = live("db", "prune", "--events-days", "1", json=True)
    assert r.rc == 0, r
    assert r.json["cleared_payloads"] >= 1, r
    assert r.json["payload_bytes"] > 0, r
    assert r.json["forced_by_size"] is False, r      # 200 MiB limit, a few KB used

    # the row is still there with its skeleton: who said it, where, when. This
    # is the whole point of a conservative prune — the disk wins, the history
    # stays searchable.
    after = live.db().execute("SELECT raw_json, text, author, url, ts FROM "
                              "events WHERE id = ?", (victim["id"],)).fetchone()
    assert (after["raw_json"] or "") == "", after
    assert after["text"], "the text must survive: it is what find and trace show"
    assert after["author"] and after["ts"], after
    t = live("trace", f"e{victim['id']}", json=True)
    assert t.rc == 0, t
    assert t.json["event"]["text"], t.json
    found = live.json("find", (victim["url"] or "").split("/")[-1][:12])
    assert any(x["source"] == "event" and x["id"] == victim["id"]
               for x in found["hits"]), found

    # what was thrown away is itself in the audit trail, with a timestamp:
    # "why is March missing" must have an answer
    assert live.audit('"event": "prune"') >= 1
    # a second sweep has nothing left to clear, and says so
    again = live("db", "prune", "--events-days", "1", json=True)
    assert again.json["cleared_payloads"] == 0, again


def test_the_sql_door_cannot_write_and_the_backup_is_a_real_database(live):
    live.round()
    q = live.json("db", "sql", "SELECT COUNT(*) AS n FROM events")
    assert q["columns"] == ["n"] and q["count"] == 1, q
    assert q["rows"][0]["n"] != "0", q

    before = live.json("db", "sql", "SELECT COUNT(*) AS n FROM drafts")["rows"][0]["n"]
    for bad in ("UPDATE events SET text = 'x'",
                "DELETE FROM events",
                "INSERT INTO kv (k, v) VALUES ('a', 'b')",
                "DROP TABLE events",
                "PRAGMA journal_mode = wal",
                "SELECT 1; SELECT 2"):
        r = live("db", "sql", bad)
        assert r.rc == 1, (bad, r)
        blob = (r.out + r.err).lower()
        assert ("read-only" in blob or "guard" in blob
                or "one statement" in blob), (bad, r)
    after = live.json("db", "sql", "SELECT COUNT(*) AS n FROM drafts")["rows"][0]["n"]
    assert after == before, "a refused statement must not have touched anything"

    # a PRAGMA that only reads is fine — this door is for looking hard, not for
    # being unusable
    ok = live.json("db", "sql", "PRAGMA integrity_check")
    assert ok["rows"], ok

    dest = live.tmp / "copy-before-round.db"
    b = live.json("db", "backup", str(dest))
    assert Path(b["backup"]) == dest and dest.exists(), b
    assert b["size_bytes"] == dest.stat().st_size, b
    con = sqlite3.connect(str(dest))
    try:
        n = con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    finally:
        con.close()
    assert n == int(q["rows"][0]["n"]), "the copy must hold the same events"


# --------------------------------------------------------- changing a setting
def test_config_set_catches_the_typo_the_wrong_type_and_the_invented_key(fb):
    f = fb
    assert f("init").rc == 0

    # a key that does not exist is refused, and the real key is named out loud.
    # This is the failure class where a setting silently does nothing for a
    # week and everybody keeps talking about the value they think is set.
    r = f("config", "set", "limits.daily_comment_s", "35")
    assert r.rc == 1, r
    assert "daily_comment_cap" in (r.out + r.err), r

    for path, value in (("limits.daily_comment_cap", "forty"),
                        ("tz", "Asia/Taipeh"),
                        ("limits.active_hours", "10-23"),
                        ("read.feed", "browzer"),
                        ("write.no_send", "maybe"),
                        ("consent.require", "perhaps"),
                        ("retention.events_days", "soon")):
        bad = f("config", "set", path, value)
        assert bad.rc == 1, (path, value, bad)

    good = f("config", "set", "limits.daily_comment_cap", "35", json=True)
    assert good.rc == 0, good
    assert good.json["after"] == 35, good
    assert good.json["guarded"] is True, good
    assert good.json["next"] == "facebook consent grant", good   # the brake, named

    # the value went into the machine-written layer, and the human file with
    # all its comments was not rewritten by anybody
    local = f.home / "local.toml"
    assert local.exists() and "daily_comment_cap" in local.read_text(encoding="utf-8")
    text = f.config.read_text(encoding="utf-8")
    assert "daily_comment_cap = 35" not in text, "the commented file is human-owned"

    shown = f.json("config", "show", "limits.daily_comment_cap")
    assert shown["value"] == 35 and "local" in shown["layer"], shown
    diff = f.json("config", "diff")
    assert any(x["key"] == "limits.daily_comment_cap"
               for x in diff["changed"]), diff

    gone = f("config", "unset", "limits.daily_comment_cap", json=True)
    assert gone.rc == 0, gone
    assert gone.json["now_from"] and "local" not in gone.json["now_from"], gone
    back = f.json("config", "explain", "limits.daily_comment_cap")
    assert back["value"] != 35, back


def test_changing_a_setting_never_rewrites_the_file_a_human_owns(live):
    # tomllib is read-only, so "edit the config for me" used to mean "lose the
    # comments that explain the config". The layer model keeps both.
    original = live.config.read_text(encoding="utf-8")
    for path, value in (("limits.daily_comment_cap", "31"),
                        ("digest.hour", "5"),
                        ("retention.events_days", "7")):
        got = live("config", "set", path, value, json=True)
        assert got.rc == 0, (path, got)
    assert live.config.read_text(encoding="utf-8") == original, \
        "the human layer must not be touched by a verb"
    local = (live.home / "local.toml").read_text(encoding="utf-8")
    assert "daily_comment_cap" in local and "events_days" in local

    # and the next round honours it, which is the only proof that matters
    s = live.json("config", "show")
    values = {x["key"]: x["value"] for x in s["all"]}
    assert values["limits.daily_comment_cap"] == "31", s
    assert values["digest.hour"] == "5", s
    assert values["retention.events_days"] == "7", s
    assert any("local" in str(x["from"]) for x in s["all"]), s
    # the guarded one is the only one that asks for agreement again
    live("config", "unset", "digest.hour", json=True)
    live("config", "unset", "retention.events_days", json=True)
    c = live.json("consent", "show")
    assert any(x["key"] == "limits.daily_comment_cap" and x["guarded"]
               for x in c["changed"]), c
    assert c["dry_run"] is True, c          # a guarded change holds sends


def test_config_explain_answers_without_anybody_reading_the_source(live):
    for path in ("limits.median_gap_s", "scout.inter_fetch_s",
                 "gate.max_auto_len", "write.no_send", "digest.hour",
                 "retention.events_days"):
        x = live.json("config", "explain", path)
        assert x["key"] == path, x
        assert len(x["why"]) > 20, (path, x)          # a sentence, not a label
        assert x["type"], (path, x)
        assert x["readers"].startswith("soc/"), (path, x)   # who reads it
        assert x["set_command"] == f"facebook config set {path} <value>", x
        assert x["layer"], (path, x)
    # a knob that is documented but not wired says so, instead of letting
    # somebody turn a dial that is attached to nothing
    unwired = live("config", "explain", "limits.react_mix_rate")
    assert "NOT WIRED" in unwired.out, unwired
    # and a binding explains which provider it resolves to
    binding = live.json("config", "explain", "write.comment")
    assert binding["effective"] == "fake", binding


def test_notables_arrive_with_their_evidence_and_survive_a_round_trip(live,
                                                                      tmp_path):
    rows = live.json("notable", "list")["notables"]
    assert len(rows) >= 20, f"the shipped seed should have landed: {len(rows)}"
    missing = [r for r in rows if not (r.get("evidence") or "").strip()]
    assert not missing, ("a notable without evidence is a name with no reason "
                         "behind it: " + json.dumps(
                             [r["name"] for r in missing], ensure_ascii=False))
    assert all(r.get("confidence") for r in rows), rows

    export = tmp_path / "circle.csv"
    r = live("notable", "export", str(export), json=True)
    assert r.rc == 0 and export.exists(), r
    assert r.json["rows"] == len(rows), r
    lines = export.read_text(encoding="utf-8").splitlines()
    # the header matches data/notables_seed.csv, which is what makes
    # export -> edit in a spreadsheet -> import round-trip instead of losing
    # the evidence on the way out
    assert lines[0] == ("name,profile_url,status,category,confidence,"
                        "evidence_urls,notes"), lines[0]

    back = live("notable", "import", str(export), json=True)
    assert back.rc == 0, back
    assert back.json["added"] == 0 and back.json["bad"] == [], back
    assert back.json["unchanged"] >= 20, back

    # editing the copy updates in place instead of duplicating the person, and
    # the round trip does not invent a second row for the same name
    text = export.read_text(encoding="utf-8")
    copied = list(csv.DictReader(text.splitlines()))
    assert copied, export
    target = next(r for r in copied if r["status"] == "notable")
    target["status"] = "watch"
    with open(str(export), "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(copied[0].keys()))
        writer.writeheader()
        writer.writerows(copied)
    second = live("notable", "import", str(export), json=True)
    assert second.json["updated"] == 1 and second.json["added"] == 0, second
    assert second.json["unchanged"] == len(rows) - 1, second

    # a row with an invented status is refused, and nothing else about the
    # import is lost: you find out which line was wrong, not that the file
    # failed as a whole
    count_before = live.db().execute("SELECT COUNT(*) n FROM notables").fetchone()["n"]
    mixed = tmp_path / "mixed.csv"
    mixed.write_text("name,profile_url,status,category,confidence,evidence_urls,"
                     "notes\n"
                     "測試演員,https://www.facebook.com/test.actor,banana,actor,"
                     "5,saw it on a poster,\n"
                     "好讀博主,https://www.facebook.com/good.reader,watch,blogger,"
                     "3,posts about kids twice a week,\n", encoding="utf-8",
                     newline="\n")
    got = live("notable", "import", str(mixed), json=True)
    assert got.json["added"] == 1, got
    assert got.json["bad"], got
    assert "banana" in json.dumps(got.json["bad"], ensure_ascii=False), got
    assert not live.db().execute("SELECT 1 FROM notables WHERE name = "
                                 "'測試演員'").fetchone(),         "the refused row must not have landed under a made-up status"
    now = live.db().execute("SELECT COUNT(*) n FROM notables").fetchone()["n"]
    assert now == count_before + 1, (count_before, now, got)


def test_notable_suggest_counts_and_quotes_but_leaves_the_verdict_to_you(live):
    for _ in range(2):
        live.round()
    s = live.json("notable", "suggest", "--days", "900", "--min-hits", "1",
                  "--include-known")
    assert s["candidates"], s
    top = s["candidates"][0]
    assert top["events"] >= 1 and top["sample"], top
    assert top["first_seen"] and top["last_seen"] >= top["first_seen"], top
    assert "you decide" in s["note"], s
    # the human view offers a command instead of a mystery, and the command it
    # offers starts at `watch` — never at the verdict that forces a hold
    h = live("notable", "suggest", "--days", "900", "--min-hits", "1",
             "--include-known")
    assert "facebook notable upsert" in h.out, h
    assert "--status watch" in h.out, h
    assert "your call" in h.out, h


def test_handover_names_paths_that_exist():
    """`docs/HANDOVER.md` is the file a newcomer trusts first, so every repo
    path it prints has to exist. The check is dumb on purpose: it scans for
    `soc/...`, `config/...`, `docs/...` and `tools/...` tokens and asks the
    filesystem. It is this test that would have caught the handover claiming a
    pack that was never written.
    """
    import re

    root = Path(__file__).resolve().parents[1]
    text = (root / "docs" / "HANDOVER.md").read_text(encoding="utf-8")
    named = set(re.findall(
        r"((?:soc|config|docs|tools)/[A-Za-z0-9_./-]+)", text))
    missing = sorted(p for p in named
                     if not (root / p.rstrip(".,)")).exists()
                     and not (root / (p.rstrip(".,)") + ".py")).exists())
    assert missing == [], missing


def test_round_stall_is_none_until_a_round_completes_then_a_duration(fb):
    """D5's watchdog line: `status` answers how long since a round last
    finished, so a cron can alert on a stalled loop without a daemon."""
    app = App(config=str(fb.config), state=str(fb.state))
    fresh = observe.status(app.cfg, app.st)
    assert fresh["last_round_at"] == 0, fresh
    assert fresh["round_stall_s"] is None, fresh

    app.st.kv_set("last_round_at", str(time.time() - 120))
    stalled = observe.status(app.cfg, app.st)
    assert stalled["last_round_at"] > 0, stalled
    assert 60 < stalled["round_stall_s"] < 600, stalled


def test_a_database_from_an_older_build_gains_the_new_columns(tmp_path):
    """Additive-only migration: a table created by an older schema gains the
    columns the current SCHEMA declares, derived from SCHEMA itself — so
    schema growth no longer assumes every existing database is new."""
    from soc.core.state import State

    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE events(id INTEGER PRIMARY KEY, kind TEXT,"
                " author TEXT)")
    con.commit()
    con.close()

    st = State(str(db))
    try:
        cols = {r["name"] for r in st._all("PRAGMA table_info(events)")}
        assert {"dedup", "decision_reason", "handled_at", "updated_at"} \
            <= cols, cols
        eid, created = st.add_event(
            {"kind": "post", "author": "阿珠", "text": "有人嗎",
             "url": "https://example.test/old"})
        assert created and eid, eid
    finally:
        st.close()
