"""`status-all`: what one machine can see across its deployments, in all three voices.

`soc status-all` is the verb M3-a's shared ledger exists to serve. The checks here
come from running it, not from imagining it — every shape asserted below appeared
in a probe first, including the one that matters most to a caller: exactly one JSON
document on stdout per run. A verb that prints its own payload while the wrapping
voices also print an envelope would emit two documents and `json.loads` would fail,
which is precisely how the double-print this file pins was found.

Why the second-deployment helper is repeated here instead of lifted into
`tests/conftest.py`: conftest is the harness every other file builds on, and a
helper that exactly two files use does not belong on that shared surface — the
same reason `_spend_counts` is one function but not one module.

Why the day is named in some checks and not others: the library answers for a day
the caller names (`tests/test_ledger.py` pins that arithmetic against `Budget`,
deterministically), while the verb answers for *this machine's today* — stated in
`ledger.cross_status`'s own docstring. So the checks that go through the verb insert
rows under the same today the verb will compute, and they assert the day the verb
reported, which turns a midnight rollover mid-test into a readable failure instead
of a silent zero.
"""
from __future__ import annotations

import conftest
import json
import sqlite3
import time
from pathlib import Path

import pytest

from soc.core import cli
from soc.core import ledger as L
from soc.core.step import App


@pytest.fixture(autouse=True)
def shared_ledger_per_test(tmp_path, monkeypatch):
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "one" / "ledger.db"))
    yield


def _second_deployment(parent, name="B"):
    """Another deployment: another folder, its own config file, same identity name.

    The identity name is deliberately the fixture's own (`conftest.cfg_text`), so
    the two rows can only be told apart by folder — which is the ledger's keying
    law, and the only honest way to show it at the verb surface.
    """
    folder = Path(parent) / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text(conftest.cfg_text(), encoding="utf-8")
    return App(config=str(folder / "config.toml"),
               state=str(Path(parent) / f"st-{name}"))


def _spend(app, kinds, day):
    con = sqlite3.connect(str(app.cfg.paths.db))
    for k in kinds:
        con.execute("INSERT INTO spends(identity,kind,day,ts) VALUES(?,?,?,?)",
                    (app.cfg.identity, k, day, time.time()))
    con.commit()
    con.close()


def test_the_verb_answers_for_the_machines_today_and_marks_the_one_you_are_in(fb):
    """Two deployments, two rows, exactly one of them marked `*`/`me`."""
    b = _second_deployment(fb.home.parent, "B")
    today = time.strftime("%Y-%m-%d")
    _spend(b, ["comment"], today)

    body = fb("status-all", json=True).json
    assert body["registered"] is True, body
    assert body["day"] == today, (
        "the verb reports the machine's today; if this fails while the row count "
        "looks right, the clock crossed midnight between inserting and reading")
    assert len(body["deployments"]) == 2, body["deployments"]
    assert sum(1 for e in body["deployments"] if e["me"]) == 1, body["deployments"]
    mine = next(e for e in body["deployments"] if e["me"])
    other = next(e for e in body["deployments"] if not e["me"])
    assert mine["identity"] == other["identity"], (
        "the two rows differ by folder, not by identity name — that is the whole "
        "keying law of the ledger, visible here at the verb surface")
    assert other["spend"] == 1, other
    assert body["total_spend"] == 1, body


def test_the_kinds_it_shows_are_the_platform_words_and_nobody_translates_them(fb):
    """`push` is a PTT word; it appears untouched inside a facebook deployment.

    Interpreting kind names is the pack's job, so the shared view echoes what each
    deployment's own table says.
    """
    b = _second_deployment(fb.home.parent, "K")
    today = time.strftime("%Y-%m-%d")
    _spend(b, ["push", "arrow", "comment"], today)
    body = fb("status-all", json=True).json
    row = next(e for e in body["deployments"] if not e["me"])
    assert row["spend_kinds"] == {"arrow": 1, "comment": 1, "push": 1}, row
    assert row["spend"] == 3, row


def test_the_three_consent_states_stay_three_through_the_verb(fb):
    """Never noted, agreed to a hash, and no agreement — the verb must not merge
    the first two, or a fresh deployment would look like a revoked one.

    The shared index is reported beside the deployment's own record so a
    divergence between them is visible instead of being resolved by whoever asked
    last: the deployment's own row is what gates its sends, and this verb has no
    authority to overrule it.
    """
    body = fb("status-all", json=True).json
    mine = next(e for e in body["deployments"] if e["me"])
    assert mine["consent_own"] is None, mine        # never noted
    assert mine["consent_index"] is None, mine

    g = fb("consent", "grant", "--note", "read it", json=True)
    assert g.rc == 0, g
    body = fb("status-all", json=True).json
    mine = next(e for e in body["deployments"] if e["me"])
    own = mine["consent_own"]
    assert own and own["hash"], mine
    assert own["hash"] == fb("status", json=True).json["consent"]["hash"], (
        "the shared view must quote the deployment's own hash, not its own copy")
    assert mine["index_diverged"] is False, mine

    # consent changed inside the deployment without touching the shared index:
    # exactly what happens when someone edits that deployment elsewhere, and the
    # reason the two are reported side by side
    con = sqlite3.connect(str(Path(fb.state) / "fb2.db"))
    row = con.execute("SELECT value FROM kv WHERE key='consent'").fetchone()
    rec = json.loads(row[0])
    rec["hash"] = "deadbeefcafe1234"
    con.execute("UPDATE kv SET value=? WHERE key='consent'",
                (json.dumps(rec, ensure_ascii=False),))
    con.commit()
    con.close()
    body = fb("status-all", json=True).json
    mine = next(e for e in body["deployments"] if e["me"])
    assert mine["index_diverged"] is True, mine
    assert any("while the shared index remembers" in n
               for n in body["notes"]), body["notes"]

    rv = fb("consent", "revoke", "--note", "changed my mind", json=True)
    assert rv.rc == 0, rv
    body = fb("status-all", json=True).json
    mine = next(e for e in body["deployments"] if e["me"])
    # A revoke *deletes* the deployment's own record — which is what makes the gate
    # block again — while the shared index keeps a row whose hash is empty. Same
    # state, two representations, and the verb shows both rather than picking one;
    # the deployment's own row is the one that gates its sends, and the index is
    # only a cross-check. Three states survive: never noted, agreed to a hash, and
    # no longer agreed.
    assert mine["consent_own"] is None, mine
    assert mine["consent_index"]["hash"] == "", mine
    assert mine["index_diverged"] is False, mine


def test_an_unreadable_deployment_costs_rc_never_a_quiet_zero(fb):
    """A moved folder must show up as rc 1 plus a sentence, not as "spent nothing".

    `provider_unavailable` (core rc 3) would promise a backoff that cannot help, so
    the reason is `deployment_broken` — the one `status` already uses when a
    deployment needs a person — and the PTT envelope says plainly that the answer is
    not retryable, with the folder to go and run in.
    """
    b = _second_deployment(fb.home.parent, "M")
    led, _path, _problem = L.open_shared()
    led._db.execute("UPDATE identities SET db_path=? WHERE deployment LIKE ?",
                    (str(fb.home.parent / "moved-away.db"), "%M"))
    led._db.commit()
    led.close()

    r = fb("status-all", json=True)
    assert r.rc == 1, r                             # fb2: soft failure is 1
    body = r.json
    assert body["unreadable"] == 1, body
    assert body["total_spend"] == 0, body           # unknown, and the note says so
    entry = next(e for e in body["deployments"] if not e["readable"])
    assert entry["config_path"], entry              # the thing an operator can run
    assert any("so its spend, consent and drafts are unknown, not zero" in n
               for n in body["notes"]), body["notes"]

    pt = fb("status-all", json=True, entry=cli.main_ptt)
    assert pt.rc == 1, pt
    err = pt.json["error"]
    assert err["code"] == "deployment_broken", err
    assert err["retryable"] is False, (
        "a database that is not where the shared row says it is cannot be fixed by"
        " waiting, and a retryable answer would send an agent off to sleep first")
    na = pt.json.get("next_action") or err.get("next_action")
    assert na and na.get("args"), na


def test_the_wrapping_voices_wrap_and_fb2_does_not_and_nobody_prints_twice(fb):
    """One JSON document per run, in every voice.

    `cli._show` is `dialect.show`, and a verb that prints a domain payload passes
    the `res` it is about to return so the envelope and the exit code are decided
    together. If that convention were broken in either direction the stdout below
    would hold two documents and `json.loads` would fail on the concatenation —
    which is the failure a caller sees first and the one this check exists to make
    impossible.
    """
    fb_ = fb("status-all", json=True)
    assert fb_.rc == 0, fb_
    assert "ok" not in fb_.json and "command" not in fb_.json, (
        "`fb2` re-wraps nothing: its payload stays domain-shaped, additive keys"
        " only, because the two skill files and dozens of tests read these paths")

    pt = fb("status-all", json=True, entry=cli.main_ptt)
    assert pt.rc == 0, pt
    body = pt.json
    assert body["ok"] is True and body["command"] == "status-all", body
    assert "rc" not in body, (
        "PTT takes the number from the exit code and never from a field")
    assert body["meta"]["elapsed_ms"] >= 0, body
    assert body["data"]["total_spend"] == 0, body["data"]

    so = fb("status-all", json=True, entry=cli.main_soc)
    assert so.rc == 0, so
    body = so.json
    assert body["ok"] is True and body["rc"] == 0, body
    assert body["reason_code"] in __import__("soc.core.result",
                                             fromlist=["REASONS"]).REASONS, body
    assert body["mapping"].startswith("none"), (
        "`soc` is defined as no translation, and the body has to say so")


def test_reading_another_deployment_never_writes_to_it(fb):
    """D3's promise, made measurable: 輪讀輪寫各平台再彙整, no second store.

    The foreign database is opened read-only and its bytes and timestamp are
    unchanged afterwards — a status verb that quietly created or migrated tables in
    another deployment's file would be starting a second truth, which is exactly
    what the deferral doc says this verb must not be.
    """
    b = _second_deployment(fb.home.parent, "W")
    db = Path(b.cfg.paths.db)
    before = (db.stat().st_mtime_ns, db.stat().st_size)

    r = fb("status-all", json=True)
    assert r.rc == 0, r

    after = (db.stat().st_mtime_ns, db.stat().st_size)
    assert before == after, (
        f"the read touched {db}: before={before} after={after}")
    entry = next(e for e in r.json["deployments"] if e["deployment"].endswith("W"))
    assert entry["readable"] is True, entry


def test_a_shared_ledger_it_cannot_open_is_a_note_and_still_rc_zero(fb,
                                                                    monkeypatch,
                                                                    tmp_path):
    """The shared file is a courtesy, never a dependency.

    Two shapes of "cannot use", reported differently for a reason. A path that is
    simply absent — including one that can never exist because its parent is a file
    — is what the library calls "never registered", and the App's own registration
    attempt is the only thing that can tell those two apart; a file that exists and
    is not a database is its own finding. Either way the verb still answers for the
    deployment it is standing in, and rc stays 0: the shared record is that
    deployment's condition to report, not the machine's failure.

    And in both shapes the prose must not say "nothing registered yet", because
    that sentence sends an operator to re-run verbs that cannot help.
    """
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setenv("SOC_LEDGER", str(blocker / "ledger.db"))

    r = fb("status-all", json=True)
    assert r.rc == 0, r
    body = r.json
    assert body["registered"] is False, body
    assert any("shared ledger unavailable" in n for n in body["notes"]), body

    # the same answer as an operator sees it: the JSON mode carries the payload, the
    # human mode is where the "nothing registered yet" sentence would be
    prose = fb("status-all")
    assert prose.rc == 0, prose
    assert "nothing registered yet" not in prose.out, prose.out
    assert "note: shared ledger unavailable" in prose.out, prose.out

    corrupt = tmp_path / "corrupt" / "ledger.db"
    corrupt.parent.mkdir(parents=True, exist_ok=True)
    corrupt.write_bytes(b"This is not a database, said the file.")
    monkeypatch.setenv("SOC_LEDGER", str(corrupt))

    r2 = fb("status-all", json=True)
    assert r2.rc == 0, r2
    assert any("the shared ledger could not be opened" in n
               for n in r2.json["notes"]), r2.json["notes"]
    assert any("shared ledger unavailable" in n
               for n in r2.json["notes"]), r2.json["notes"]
    assert r2.json["deployments"] == [], r2.json
    prose2 = fb("status-all")
    assert prose2.rc == 0, prose2
    assert "nothing registered yet" not in prose2.out, prose2.out
