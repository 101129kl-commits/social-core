"""`soc ledger`: the record above the deployments, and the staleness it keeps.

D3 lists five cross-deployment verbs; `status-all` answers what each deployment is
doing today, and this one answers a question nobody could ask before: what does the
machine's shared record know about me, and which of those rows refer to something
that is no longer on disk? The split is deliberate and the payloads do not overlap —
this verb never opens another deployment's database and reports no spend, so it
cannot drift into being a second source for a number a deployment already owns.

Every asserted value below came from running the verb first, including the two notes
that are quoted verbatim. The prose assertions are checked in the human mode (no
`--json`), where that prose actually exists — a lesson this round learned the hard
way when a check looked for a human sentence inside `r.out` while running in JSON
mode, where that field is the JSON.
"""
from __future__ import annotations

import conftest
import pytest

from soc.core import cli
from soc.core import ledger as L
from soc.core.step import App


@pytest.fixture(autouse=True)
def shared_ledger_per_test(tmp_path, monkeypatch):
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "one" / "ledger.db"))
    yield


def _second_deployment(fb, name="B"):
    """Another folder, its own config, the same identity name — and its record key."""
    folder = fb.home.parent / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text(conftest.cfg_text(), encoding="utf-8")
    app = App(config=str(folder / "config.toml"),
              state=str(fb.home.parent / f"st-{name}"))
    return app, L.deployment_key(app.cfg)


def _relocate(key):
    """Point one registered row at paths that are not there, without deleting it."""
    led, _p, _prob = L.open_shared()
    led._db.execute("UPDATE identities SET config_path=?, db_path=?"
                    " WHERE deployment=?", ("/nowhere/config.toml",
                                            "/nowhere/facebook.db", key))
    led._db.commit()
    led.close()


def test_the_record_is_the_subject_and_it_reports_no_spend_at_all(fb):
    """The two verbs must not both own the same number.

    `status-all` reads each deployment's own database for spend and drafts; this one
    reads only the record, so its payload has neither key. If a future edit copied
    spend up here, this check is what would notice the second source appearing.
    """
    _b, _key = conftest.deployment(fb.home.parent, with_key=True)
    r = fb("ledger", json=True)
    assert r.rc == 0, r
    d = r.json
    assert d["present"] is True, d
    assert d["registered"] is True, d            # running a verb registers this one
    assert "spend" not in str(sorted(d)), d
    assert len(d["rows"]) == 2, d["rows"]
    assert sum(1 for row in d["rows"] if row["me"]) == 1, d["rows"]
    mine = next(row for row in d["rows"] if row["me"])
    other = next(row for row in d["rows"] if not row["me"])
    assert mine["identity"] == other["identity"], (
        "same identity name, two folders — the keying law of the record, visible "
        "from the position above both of them")
    assert d["stale_count"] == 0 and d["unreadable"] is False, d


def test_a_moved_folder_is_staleness_and_not_a_failure(fb):
    """The record keeps a folder that has moved away, and says so without failing.

    `docs/deploy.md` promises that nobody deletes rows, and the design says a moved
    folder stays visible as staleness rather than vanishing. That promise was true
    of the file and invisible to a person until this verb; the note's wording is
    quoted from the run, and the `*` legend and `FOLDER GONE` marker are checked in
    the human output where they exist.
    """
    _b, key = conftest.deployment(fb.home.parent, with_key=True)
    _relocate(key)

    r = fb("ledger", json=True)
    assert r.rc == 0, r
    d = r.json
    assert d["stale_count"] == 1, d
    row = next(x for x in d["rows"] if x["deployment"] == key)
    assert row["folder_gone"] is True and row["db_gone"] is True, row
    assert row["config_path"] == "/nowhere/config.toml", row
    assert any("are no longer on disk" in n and "ledger --prune --apply" in n
               for n in d["notes"]), d["notes"]

    human = fb("ledger")
    assert human.rc == 0, human
    assert "FOLDER GONE" in human.out, human.out
    assert "/nowhere/config.toml" in human.out, human.out
    assert "ledger --prune --apply" in human.out, human.out


def test_ledger_prune_is_dry_run_until_apply_says_so(fb):
    """The verb proposes before it deletes, like `scope discover`: --prune
    alone lists the long-gone rows, --apply is the second word that removes
    them. The deployment asking is never a candidate."""
    _b, key = conftest.deployment(fb.home.parent, with_key=True)
    _relocate(key)

    dry = fb("ledger", "--prune", "--older-than-days", "0", json=True)
    assert dry.rc == 0, dry
    assert dry.json["dry_run"] is True, dry.json
    assert dry.json["candidates"] == [key], dry.json
    assert dry.json["pruned"] == [], dry.json
    still = fb("ledger", json=True).json
    assert any(r["deployment"] == key for r in still["rows"]), still

    done = fb("ledger", "--prune", "--apply", "--older-than-days", "0",
              json=True)
    assert done.rc == 0, done
    assert done.json["pruned"] == [key], done.json
    after = fb("ledger", json=True).json
    assert not any(r["deployment"] == key for r in after["rows"]), after
    assert any(r["me"] for r in after["rows"]), after


def test_ledger_forget_unregisters_a_row_whose_folder_still_exists(fb):
    """Prune only retires gone folders; forget is the verb for the retired
    workspace whose folder is still on disk. Dry-run first, --apply second,
    and forgetting yourself is refused out loud."""
    _b, key = _second_deployment(fb, "B")

    dry = fb("ledger", "--forget", key, json=True)
    assert dry.rc == 0, dry
    assert dry.json["dry_run"] is True and dry.json["deployment"] == key, \
        dry.json
    rows = fb("ledger", json=True).json["rows"]
    assert any(r["deployment"] == key for r in rows), rows

    done = fb("ledger", "--forget", key, "--apply", json=True)
    assert done.rc == 0, done
    assert done.json["existed"] is True, done.json
    rows = fb("ledger", json=True).json["rows"]
    assert not any(r["deployment"] == key for r in rows), rows

    mine = fb("ledger", json=True).json["me"]
    refused = fb("ledger", "--forget", mine, "--apply", json=True)
    assert refused.rc != 0, refused
    assert "refusing" in str(refused.json.get("problem") or refused.out), \
        refused.json


def test_an_agreement_with_no_identity_row_behind_it_is_named(fb):
    """`consent_note` writes an index row without registering anything.

    So the record can hold an agreement for a deployment key it has never seen.
    That is not an error to resolve — it is a fact a person should be able to see,
    and the verb reports it as one row plus one note.
    """
    led, _p, _prob = L.open_shared()
    led.consent_note(_GhostCfg(str(fb.home.parent / "never-registered")),
                     "deadbeefcafe", 1234.0)
    led.close()

    r = fb("ledger", json=True)
    assert r.rc == 0, r
    d = r.json
    assert d["orphan_agreements"] == 1, d
    row = next(c for c in d["consents"] if c["orphan_agreement"])
    assert row["hash"] == "deadbeefcafe", row
    assert "never-registered" in row["deployment"], row
    assert any("no identity row behind them" in n for n in d["notes"]), d["notes"]

    human = fb("ledger")
    assert "ORPHAN" in human.out, human.out


def test_a_record_that_is_not_a_database_costs_rc_one_and_a_person(fb, tmp_path,
                                                                   monkeypatch):
    """No partial answer is left, because the record IS the subject of this verb.

    `deployment_broken` with `retryable` false and no `next_action`: no verb clears
    this, and pointing at `doctor` would promise a ledger check booked for M3-c. And
    the prose must not say nobody has ever registered here — an unreadable record
    also leaves the list empty, and the two are not the same condition.
    """
    bad = tmp_path / "broken" / "ledger.db"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"not a database at all")
    monkeypatch.setenv("SOC_LEDGER", str(bad))

    r = fb("ledger", json=True)
    assert r.rc == 1, r
    d = r.json
    # presence and readability are separate facts: this file IS there, and it
    # will not open. Calling it absent would tell an operator who knows they
    # registered that the machine has never heard of them, which is the third
    # time this session the two states were collapsed into one - the payload now
    # carries both flags, and the human line has to say the third state too,
    # because a flag nobody can see is the same bug wearing a different coat.
    assert d["present"] is True and d["unreadable"] is True, d
    H = fb("ledger").out
    assert "it is there, but it will not open" in H, H[:200]
    assert d["rows"] == [], d
    assert any("could not be opened" in n for n in d["notes"]), d["notes"]
    assert any("shared ledger unavailable" in n for n in d["notes"]), d["notes"]

    pt = fb("ledger", json=True, entry=cli.main_ptt)
    assert pt.rc == 1, pt
    err = pt.json["error"]
    assert err["code"] == "deployment_broken", err
    assert err["retryable"] is False, err
    assert not (pt.json.get("next_action") or err.get("next_action")), (
        "no verb clears a file that is not a database, so offering a next verb "
        "would be an instruction nobody can follow")

    so = fb("ledger", json=True, entry=cli.main_soc)
    assert so.rc == 1, so
    assert so.json["reason_code"] == "deployment_broken", so.json
    assert so.json["human_job"] is True, so.json

    human = fb("ledger")
    assert human.rc == 1, human
    assert "no deployment has ever registered" not in human.out, human.out


def test_the_three_voices_answer_and_only_the_record_is_wrapped(fb):
    """One JSON document per run, and `facebook` re-wraps nothing."""
    fb_ = fb("ledger", json=True)
    assert fb_.rc == 0, fb_
    assert "ok" not in fb_.json and "command" not in fb_.json, fb_.json

    pt = fb("ledger", json=True, entry=cli.main_ptt)
    assert pt.rc == 0, pt
    assert pt.json["ok"] is True and pt.json["command"] == "ledger", pt.json
    assert "rc" not in pt.json, "PTT takes the number from the exit code"

    so = fb("ledger", json=True, entry=cli.main_soc)
    assert so.rc == 0, so
    assert so.json["reason_code"] == "done", so.json
    assert so.json["mapping"].startswith("none"), so.json


def test_an_absent_record_is_an_answer_and_not_a_fault(fb, tmp_path, monkeypatch):
    """The library's side of the same law: nothing registered yet is an answer.

    At the verb surface this branch is normally unreachable — building the App
    registers the deployment you are standing in — so the empty-list claim is
    checked where it can be observed, against a config that has never run.
    """
    from soc.core import config as config_mod
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "never" / "ledger.db"))
    cfg = config_mod.load(str(fb.config), state=str(fb.home.parent / "st-quiet"))
    d = L.describe(cfg)
    assert d["present"] is False, d
    assert d["unreadable"] is False, d
    assert d["registered"] is False, d
    assert any("nothing registered yet" in n for n in d["notes"]), d["notes"]
    assert not L.shared_path().exists(), L.shared_path()


class _GhostCfg:
    """Enough of a config for `consent_note`: it reads `identity` and the paths.

    A real `App` would register itself here and destroy the case being built, which
    is exactly the point: an agreement can exist for a key nothing has registered.
    """

    def __init__(self, folder):
        from pathlib import Path
        self.folder = folder

        class _P:
            config = str(Path(folder) / "config.toml")
            db = str(Path(folder) / "state" / "facebook.db")
        self.paths = _P()
        self.identity = "ghost"
