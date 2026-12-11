"""What one machine knows about the deployments it runs, and what it refuses to.

`soc/core/ledger.py` is the first thing above the deployments themselves, so the
checks here are about the two ways a shared file goes wrong: it turns into a
second source of truth for a number that already has one, or it fails quietly and
everybody reads a smaller world than the machine actually holds.

Two details of how these checks are built, because both were traps while writing
them:

* `DAY` is a fixed string, and the rows are inserted with the same string.
  `tests/conftest.py::fake_clock` moves the clock the queue is decided on (it
  patches `Runner.__init__.__kwdefaults__` and `Pacer.__init__.__defaults__`,
  because a `now_fn=time.time` default is evaluated once at import and cannot be
  reached by patching the module afterwards). Nothing in this file should depend
  on which "today" the harness happens to be standing in, so the day is named
  rather than asked for.
* `shared_ledger_in_tmp` is autouse for this file only. Without it, running the
  suite would register a test deployment in whoever's real `~/.soc/ledger.db`,
  and that person's own `facebook status` would quietly say "more deployments" after
  every pytest run — a side effect nobody asked for and nobody would trace back.
"""
from __future__ import annotations

import conftest

import sqlite3
from pathlib import Path

import pytest

from soc.core import config as config_mod
from soc.core import ledger as L
from soc.core import observe
from soc.core.step import App

REPO_CFG = Path(__file__).resolve().parents[1] / "config" / "config.toml"
DAY = "2026-01-02"


@pytest.fixture(autouse=True)
def shared_ledger_in_tmp(tmp_path, monkeypatch):
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "shared" / "ledger.db"))
    yield


def _deployment(tmp_path, name, state=None):
    """A second deployment is a second folder holding its own config.

    That folder is what the ledger uses as a key, so making rows in the shared
    file means making folders — which is also the point: the ledger does not
    invent a definition of a deployment, it borrows the one `paths` already uses.
    """
    folder = tmp_path / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "config.toml").write_text(REPO_CFG.read_text(encoding="utf-8"),
                                        encoding="utf-8")
    return App(config=str(folder / "config.toml"),
               state=str(state or (tmp_path / f"st-{name}")))


def _rows(led):
    rows = led.identities()
    return rows


def _fake_cfg(config_path, db_path):
    from types import SimpleNamespace

    return SimpleNamespace(
        identity="personal-1", platform="facebook",
        identity_cfg=lambda: {},
        paths=SimpleNamespace(config=Path(config_path), db=Path(db_path)))


def test_register_refuses_to_bind_another_deployments_database(tmp_path):
    """Regression (live 2026-12-11): a run pairing deployment A's config
    with deployment B's state dir (the old paths default sent a bare
    --config to the repo's state/) re-pointed A's ledger row at B's
    database, so cross-deployment views showed B's state under A's name.
    One deployment, one database: the seen-touch lands, the pairing does
    not change."""
    clock = [1000.0]
    led = L.Ledger(tmp_path / "ledger.db", now_fn=lambda: clock[0])
    cfg_a = _fake_cfg(tmp_path / "alpha" / "config" / "config.toml",
                      tmp_path / "alpha-state" / "facebook.db")
    cfg_b = _fake_cfg(tmp_path / "beta" / "config" / "config.toml",
                      tmp_path / "beta-state" / "facebook.db")
    led.register(cfg_a)
    led.register(cfg_b)
    key_a, key_b = L.deployment_key(cfg_a), L.deployment_key(cfg_b)

    clock[0] = 2000.0
    mixed = _fake_cfg(cfg_a.paths.config, cfg_b.paths.db)
    led.register(mixed)
    rows = {r["deployment"]: r for r in led.identities()}
    assert rows[key_a]["db_path"] == str(cfg_a.paths.db)
    assert rows[key_a]["last_seen_at"] == 2000.0

    # A first registration claiming another deployment's db is recorded
    # with no db_path (unreadable downstream), never pointing at the db.
    clock[0] = 3000.0
    cfg_c = _fake_cfg(tmp_path / "gamma" / "config" / "config.toml",
                      cfg_b.paths.db)
    led.register(cfg_c)
    rows = {r["deployment"]: r for r in led.identities()}
    assert rows[L.deployment_key(cfg_c)]["db_path"] == ""
    assert rows[key_b]["db_path"] == str(cfg_b.paths.db)
    led.close()


def test_registering_is_not_something_only_init_does(tmp_path):
    """Opening the App is enough, so a deployment created before this file
    existed still shows up instead of staying invisible forever."""
    app = App(config=str(REPO_CFG), state=str(tmp_path / "stA"))
    reg = app.ledger_registration
    assert reg["registered"] is True, reg
    assert reg["note"] == "", reg
    assert reg["deployment"] == str(REPO_CFG.resolve().parent), reg

    led, path, problem = L.open_shared()
    assert problem == "", (led, path, problem)
    rows = _rows(led)
    led.close()
    assert [r["identity"] for r in rows] == [app.cfg.identity], rows
    assert rows[0]["platform"] == app.cfg.platform, rows
    # last_seen_at is a fact, not a promise: the check only asks that it exists,
    # because the harness owns a clock and this file does not
    assert rows[0]["last_seen_at"] > 0, rows


def test_the_same_identity_name_in_two_folders_stays_two_deployments(tmp_path):
    """Identity names collide constantly. The folder is what tells them apart."""
    a = _deployment(tmp_path, "A")
    b = _deployment(tmp_path, "B")
    assert a.cfg.identity == b.cfg.identity, (
        "this check is only meaningful if the names really do match")

    led, _path, _problem = L.open_shared()
    rows = _rows(led)
    led.close()
    keys = sorted(r["deployment"] for r in rows)
    assert len(keys) == 2 == len(set(keys)), keys
    assert {Path(k).name for k in keys} == {"A", "B"}, keys
    assert len({r["identity"] for r in rows}) == 1, (
        "one name, two rows: the key is the folder, and nothing about the name")


def test_the_shared_day_total_is_the_number_the_deployment_itself_counts(tmp_path):
    """No second source: the shared total is read out of the deployment's own rows.

    The `WHERE` shape below is deliberately the one `Budget` uses
    (`identity = ? AND day = ?`), because a total that counts a whole database
    answers a different question than the headroom that decides whether a send may
    leave — that drift is exactly what this module exists to prevent, and it was
    real in an earlier draft of the code.
    """
    app = _deployment(tmp_path, "spend")
    conftest.spend(app, ["comment"], DAY, count=2, ts=1000.0)
    # an identity that was never registered: the shared view does not get to
    # claim credit for spend it never saw a deployment for
    conftest.spend(app, ["push"], DAY, count=2,
                   identity="someone-else", ts=1000.0)

    led, _path, _problem = L.open_shared()
    dt = led.day_totals(day=DAY)
    led.close()

    mine = [e for e in dt["by_deployment"] if e["identity"] == app.cfg.identity]
    assert len(mine) == 1, dt["by_deployment"]
    assert mine[0]["count"] == 2, mine
    assert mine[0]["kinds"] == {"comment": 2}, mine
    assert dt["total"] == 2, dt
    assert dt["notes"] == [], dt

    own = sqlite3.connect(str(app.cfg.paths.db)).execute(
        "SELECT COUNT(*) FROM spends WHERE identity=? AND day=?",
        (app.cfg.identity, DAY)).fetchone()[0]
    assert dt["total"] == own, (
        "the shared number and the deployment's own count must be the same "
        "rows counted the same way")

    # `kind` is the platform's vocabulary: the ledger echoes what the table says
    # and never maps it. `push` is a PTT word and it appears here untouched, in a
    # facebook deployment, because nothing in the core gets to interpret it.
    led2, _p, _q = L.open_shared()
    other = led2.day_totals(day=DAY)
    led2.close()
    assert other["total"] == 2, other


def test_a_database_that_cannot_be_read_is_a_note_and_never_a_zero(tmp_path):
    """A zero would look identical to "this deployment spent nothing today".

    Understating spend is how a soft cap starts lying, so an unreadable database
    has to arrive as a sentence rather than as a number.
    """
    app = _deployment(tmp_path, "moved")
    db = Path(app.cfg.paths.db)
    assert db.exists(), db

    # A registered database that has gone missing is what a moved or deleted
    # folder looks like from the shared view. The row is rewritten by SQL here
    # because there is no public setter for that path, and inventing one purely so
    # a test could call it would be production surface nobody else uses. Renaming
    # the file instead would work on POSIX and fail on Windows (the App still
    # holds the connection, and Windows will not move an open file) — a check that
    # passes on one platform and dies on another is measuring its own environment.
    led, _path, _problem = L.open_shared()
    led._db.execute("UPDATE identities SET db_path=? WHERE deployment=?",
                    (str(db.parent / "gone.db"), L.deployment_key(app.cfg)))
    led._db.commit()
    dt = led.day_totals(day=DAY)
    led.close()

    entry = [e for e in dt["by_deployment"] if e["deployment"].endswith("moved")]
    assert entry, dt["by_deployment"]
    assert entry[0]["count"] == 0, entry
    assert any("moved" in n and "not zero" in n for n in dt["notes"]), dt["notes"]
    assert dt["total"] == 0, dt


def test_a_deployment_still_works_when_the_shared_file_cannot_be_written(
        tmp_path, monkeypatch):
    """A shared file must never be the reason a deployment cannot open."""
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setenv("SOC_LEDGER", str(blocker / "ledger.db"))

    app = _deployment(tmp_path, "unwritable")      # construction itself survived
    reg = app.ledger_registration
    assert reg["registered"] is False, reg
    assert reg["note"].startswith("shared ledger unavailable"), reg
    assert "continued without it" in reg["note"], reg
    assert reg["path"].endswith(str(Path("blocker") / "ledger.db")), reg

    view = observe.status(app.cfg, app.st)["shared_ledger"]
    assert view["present"] is False, view
    assert "nothing registered yet" in view["note"], view
    assert "registration" not in view, (
        "observe.status has no App in hand, so it can only report what the file "
        "itself says. The reason a registration failed is merged in by "
        "`cmd_status`, which is where the App's note lives — pinning the absence "
        "here is what keeps the two layers honest about what each one knows")
    # the deployment's own answers are still its own: a missing shared file must
    # not cost the operator anything they could already see
    assert view["deployments"] == [], view
    assert app.st.stats() is not None


def test_status_shows_the_reason_and_not_only_the_absence(tmp_path, monkeypatch,
                                                          fb):
    """`shared_view` can only report "nothing registered yet".

    True, but not enough: the reason lives in the registration, and an operator
    who is told only that the file is absent will go looking for a bug in the
    shared view instead of reading the sentence that says the file could not be
    opened.
    """
    blocker = tmp_path / "nope"
    blocker.write_text("not a folder", encoding="utf-8")
    monkeypatch.setenv("SOC_LEDGER", str(blocker / "ledger.db"))

    body = fb("status", json=True).json["shared_ledger"]
    assert body["registration"]["registered"] is False, body
    assert "shared ledger unavailable" in body["note"], body


def test_the_consent_index_shows_the_hash_and_a_revoke_clears_it(tmp_path, fb):
    """Three answers, not one: never noted, agreed to this, and no agreement.

    The shared index has to quote the same hash the deployment itself holds, or a
    cross-deployment view answers a different question than the consent gate does.
    A revoke that left the old hash behind would tell another view that this
    deployment may still send.
    """
    before = fb("status", json=True).json["shared_ledger"]
    assert before["consent"] is None, before      # never noted at all

    g = fb("consent", "grant", "--note", "looked it over", json=True)
    assert g.rc == 0, g
    body = fb("status", json=True).json
    mine = body["consent"]["hash"]
    shared = body["shared_ledger"]["consent"]
    assert mine, body["consent"]
    assert shared and shared["hash"] == mine, (shared, mine)
    assert shared["granted_at"] > 0, shared

    # a revoke with no note is itself refused (rc 1), which is why the note is
    # here: the index must be cleared by the revoke, not left quoting a hash that
    # is no longer agreed to
    rv = fb("consent", "revoke", "--note", "changed my mind", json=True)
    assert rv.rc == 0, rv
    after = fb("status", json=True).json["shared_ledger"]["consent"]
    assert after is not None and after["hash"] == "", after


def test_reading_the_shared_view_never_creates_the_file(tmp_path):
    """`status` runs on every verb; observation may not leave a database behind.

    A missing file is also a different finding from an unreadable one: "nothing
    has ever registered here" is an answer, while "the file exists and I could not
    read it" is a fault.
    """
    cfg = config_mod.load(str(REPO_CFG), state=str(tmp_path / "st-read"))
    assert not Path(L.shared_path()).exists(), L.shared_path()

    led, path, problem = L.open_shared(write=False)
    assert led is None and problem == "", (led, path, problem)

    view = L.shared_view(cfg)
    assert view["present"] is False, view
    assert view["registered"] is False, view
    assert "nothing registered yet" in view["note"], view
    assert not Path(path).exists(), (
        "the shared file is written by registering, not by looking")


def _ghost(led, dep, config_path, last_seen, noted=None, consent_hash=""):
    led._db.execute(
        "INSERT INTO identities(deployment, platform, identity, name,"
        " db_path, config_path, registered_at, last_seen_at)"
        " VALUES(?,?,?,?,?,?,?,?)",
        (dep, "facebook", "ghost", "", str(Path(config_path) / "state.db"),
         str(config_path), last_seen, last_seen))
    if noted is not None:
        led._db.execute(
            "INSERT INTO consent_index(deployment, hash, granted_at,"
            " current_hash, noted_at) VALUES(?,?,?,?,?)",
            (dep, consent_hash, noted, "", noted))
    led._db.commit()


def test_prune_retires_only_long_gone_rows(tmp_path):
    """Staleness is the design; prune is the one sanctioned way to end it:
    folder gone AND idle past the window, never the asker, never a folder
    that still exists, never a recently-used ghost."""
    import time as _time

    app = _deployment(tmp_path, "me")
    now = _time.time()
    day = 86400
    led, _p, _q = L.open_shared()
    _ghost(led, "ghost-old", tmp_path / "gone-old" / "config.toml",
           now - 90 * day, noted=now - 90 * day, consent_hash="abc")
    _ghost(led, "ghost-recent", tmp_path / "gone-new" / "config.toml",
           now - 1 * day)
    alive = tmp_path / "alive" / "config.toml"
    alive.parent.mkdir(parents=True)
    alive.write_text("x", encoding="utf-8")
    _ghost(led, "ghost-alive", alive, now - 90 * day)
    led._db.execute(
        "INSERT INTO consent_index(deployment, hash, granted_at,"
        " current_hash, noted_at) VALUES(?,?,?,?,?)",
        ("orphan-old", "def", now - 90 * day, "", now - 90 * day))
    led._db.execute(
        "INSERT INTO consent_index(deployment, hash, granted_at,"
        " current_hash, noted_at) VALUES(?,?,?,?,?)",
        ("orphan-new", "def", now, "", now))
    led._db.commit()
    led.close()

    dry = L.prune(app.cfg, older_than_days=30, dry_run=True, now=now)
    assert dry["problem"] == "", dry
    assert dry["candidates"] == ["ghost-old"], dry
    assert dry["orphan_candidates"] == ["orphan-old"], dry
    assert dry["pruned"] == [], dry

    led, _p, _q = L.open_shared()
    assert {r["deployment"] for r in led.identities()} >= {
        "ghost-old", "ghost-recent", "ghost-alive"}
    led.close()

    done = L.prune(app.cfg, older_than_days=30, dry_run=False, now=now)
    assert done["pruned"] == ["ghost-old"], done
    assert done["consents_pruned"] == 2, done     # ghost-old's + orphan-old

    led, _p, _q = L.open_shared()
    deps = {r["deployment"] for r in led.identities()}
    cons = {c["deployment"] for c in led.consent_rows()}
    led.close()
    assert "ghost-old" not in deps and "ghost-old" not in cons
    assert "orphan-old" not in cons
    assert "ghost-recent" in deps        # gone but recently used: kept
    assert "ghost-alive" in deps         # folder exists: kept
    assert "orphan-new" in cons          # orphan but fresh: kept
    assert L.deployment_key(app.cfg) in deps   # the asker: never pruned


def test_forget_removes_one_row_and_never_the_asker(tmp_path):
    """`--forget` is for rows prune cannot touch (the folder still exists):
    exactly one match by key or config path, dry-run first, and the asking
    deployment refusing itself out loud."""
    import time as _time

    app = _deployment(tmp_path, "me")
    now = _time.time()
    alive = tmp_path / "alive" / "config.toml"
    alive.parent.mkdir(parents=True)
    alive.write_text("x", encoding="utf-8")
    led, _p, _q = L.open_shared()
    _ghost(led, "ghost-alive", alive, now - 90 * 86400,
           noted=now - 90 * 86400, consent_hash="abc")
    led.close()

    dry = L.forget(app.cfg, "ghost-alive", dry_run=True)
    assert dry["problem"] == "" and dry["existed"] is True, dry
    led, _p, _q = L.open_shared()
    assert "ghost-alive" in {r["deployment"] for r in led.identities()}
    led.close()

    # the config path matches too, exactly once
    done = L.forget(app.cfg, str(alive), dry_run=False)
    assert done["deployment"] == "ghost-alive", done
    assert done["existed"] is True and done["consents_pruned"] == 1, done
    led, _p, _q = L.open_shared()
    assert "ghost-alive" not in {r["deployment"] for r in led.identities()}
    assert "ghost-alive" not in {c["deployment"] for c in led.consent_rows()}
    led.close()

    mine = L.forget(app.cfg, L.deployment_key(app.cfg), dry_run=False)
    assert "refusing" in mine["problem"], mine
    none = L.forget(app.cfg, "no-such-deployment", dry_run=False)
    assert "0 ledger row(s)" in none["problem"], none
