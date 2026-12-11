"""One shared ledger: which deployments exist, and what they have agreed to.

`paths.platform_state()` has carried the sentence "shared cross-platform truth is
M3" since the folder layout was written: every deployment's own db, queue, logs
and lock live beside each other and nowhere else, and nothing above them existed.
This file is that "above", and it is deliberately small, because the failure mode
it has to avoid is the one where a shared table quietly becomes a second source of
truth for a number that already has one.

What it stores, and what it refuses to store:

* identities — one row per deployment, keyed by the folder that holds its config.
  A deployment IS a folder (that is what `paths` says), so the folder is the key,
  and the ledger does not invent its own definition of a deployment. Two
  deployments may share an identity name; two machines may register the same
  folder path without sharing anything else. `last_seen_at` is what makes a moved
  or deleted folder visible instead of silently stale: nobody deletes rows here.
* the consent index — the settings hash each deployment last agreed to, so a
  cross-deployment view can answer the operator's real question (does every
  deployment on this machine agree to the settings it is currently running with?)
  without opening four config files and four state databases.
* NOT spend. A day's spend is a `COUNT(*)` over each deployment's own `spends`
  table, and that count is already what decides whether a send may leave. Copying
  it in here would create two numbers for one fact, and whichever code path asked
  last would appear to win. `day_totals()` therefore reads each registered
  deployment's own database on demand, and reports a database it could not read as
  a note rather than as a zero — a zero that hides an unreadable database
  understates spend, and understating spend is how a soft cap starts lying.

Every write here is best-effort, in the same shape as `consent._append_ledger`.
A deployment must not stop working because a shared file was locked, missing, or
refused by the filesystem under it. The difference is that a failure here is
REPORTED rather than swallowed: other deployments read this file, and a shared
thing that fails silently is how "this machine runs four deployments" turns into
"this machine runs one".
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from . import paths as _paths

# 1.0s, not the 30s the deployment's own database asks for. This file is optional
# and shared; several deployments can be running at once, and an optional file
# must never be the reason a verb is standing still.
_TIMEOUT_S = 1.0

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS identities(deployment TEXT PRIMARY KEY,"
    " platform TEXT, identity TEXT, name TEXT, db_path TEXT, config_path TEXT,"
    " registered_at REAL, last_seen_at REAL)",
    "CREATE TABLE IF NOT EXISTS consent_index(deployment TEXT PRIMARY KEY,"
    " hash TEXT, granted_at REAL, current_hash TEXT, noted_at REAL)",
)


def _spend_counts(con, identity, day):
    """One place for the question "how much did this identity spend today".

    `Budget` answers it to decide whether a send may leave; the shared day total
    and the cross-deployment view answer it to report. Left as three copies, the
    three drift the first time any one of them grows a filter of its own — which
    is exactly how an earlier draft of this file came to disagree with a
    deployment's own headroom, and the check that pins their agreement is the
    reason the copy is not allowed back.
    """
    cur = con.execute("SELECT kind, COUNT(*) FROM spends WHERE day=?"
                      " AND identity=? GROUP BY kind ORDER BY kind",
                      (str(day), str(identity or "")))
    kinds = {}
    total = 0
    for kind, n in cur.fetchall():
        kinds[str(kind or "")] = int(n)
        total += int(n)
    return kinds, total


def deployment_key(cfg):
    """The folder that holds this deployment's config, resolved.

    `paths` locates a deployment by that folder, so the ledger uses the same
    thing as its key instead of inventing a second identity for the same object.
    """
    return str(Path(cfg.paths.config).expanduser().resolve().parent)


def shared_path():
    """Where the shared ledger lives — above every deployment, on purpose.

    It is NOT under `state/<platform>/`: that folder is one platform's own
    (`paths.platform_state`) and holds its db, queue, logs and lock. The rule is
    two steps, not three: `$SOC_LEDGER` names the file outright (the container,
    CI and shared-volume cases), otherwise `~/.soc/ledger.db`. Nothing here
    consults `[platform] id`, because the ledger is what tells you how many
    platforms a machine runs.
    """
    import os

    env = os.environ.get("SOC_LEDGER")
    if env:
        return Path(env).expanduser().resolve()
    return Path("~/.soc/ledger.db").expanduser().resolve()


class Ledger:
    """The shared file's own connection. Best-effort by contract, not by luck."""

    def __init__(self, db_path, now_fn=time.time):
        p = Path(db_path).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        self.path = str(p)
        self._now = now_fn
        self._db = sqlite3.connect(self.path, timeout=_TIMEOUT_S)
        for stmt in SCHEMA:
            self._db.execute(stmt)
        self._db.commit()

    # ------------------------------------------------------------- registration
    def register(self, cfg):
        """Say "this deployment was used on this machine", once per process."""
        key = deployment_key(cfg)
        now = float(self._now())
        ident = str(cfg.identity or "")
        name = ""
        try:
            name = str((cfg.identity_cfg() or {}).get("name") or "")
        except Exception:
            pass
        db_path = str(cfg.paths.db)
        # One deployment, one database: a registration whose db_path is
        # already bound to a DIFFERENT deployment must not steal it. That
        # pairing happens when a caller passes --config from one deployment
        # with a state dir resolved from somewhere else (the old paths
        # default sent it to the repo's state/): the upsert below used to
        # cross-wire the two rows, and every cross-deployment view then
        # showed one deployment's config beside the other's database. The
        # seen-touch still lands; only the pairing is refused. A first
        # registration claiming another deployment's db is recorded with no
        # db_path (readable=false downstream) instead of pointing at it.
        clash = any(
            dep != key and dbp and _norm(dbp) == _norm(db_path)
            for dep, dbp in self._db.execute(
                "SELECT deployment, db_path FROM identities"))
        if clash:
            cur = self._db.execute(
                "SELECT deployment FROM identities WHERE deployment=?",
                (key,))
            if cur.fetchone():
                self._db.execute(
                    "UPDATE identities SET last_seen_at=? WHERE deployment=?",
                    (now, key))
            else:
                self._db.execute(
                    "INSERT INTO identities(deployment, platform, identity,"
                    " name, db_path, config_path, registered_at, last_seen_at)"
                    " VALUES(?,?,?,?,?,?,?,?)",
                    (key, str(cfg.platform or ""), ident, name, "",
                     str(cfg.paths.config), now, now))
            self._db.commit()
            return key
        self._db.execute(
            "INSERT INTO identities(deployment, platform, identity, name,"
            " db_path, config_path, registered_at, last_seen_at)"
            " VALUES(?,?,?,?,?,?,?,?)"
            " ON CONFLICT(deployment) DO UPDATE SET platform=excluded.platform,"
            " identity=excluded.identity, name=excluded.name,"
            " db_path=excluded.db_path, config_path=excluded.config_path,"
            " last_seen_at=excluded.last_seen_at",
            (key, str(cfg.platform or ""), ident, name,
             db_path, str(cfg.paths.config), now, now))
        self._db.commit()
        return key

    def consent_note(self, cfg, settings_hash, granted_at=0.0):
        """Record what this deployment agreed to, beside its own consent file.

        The deployment's own state row is what gates a send; this is the index
        that lets a cross-deployment view ask the same question without reading
        every deployment. `current_hash` is filled in by the reader, not the
        writer, so a settings change made after the grant still shows up.
        """
        self._db.execute(
            "INSERT INTO consent_index(deployment, hash, granted_at,"
            " current_hash, noted_at) VALUES(?,?,?,?,?)"
            " ON CONFLICT(deployment) DO UPDATE SET hash=excluded.hash,"
            " granted_at=excluded.granted_at, current_hash=excluded.current_hash,"
            " noted_at=excluded.noted_at",
            (deployment_key(cfg), str(settings_hash or ""), float(granted_at),
             "", float(self._now())))
        self._db.commit()

    # --------------------------------------------------------------- reading
    def identities(self):
        cur = self._db.execute(
            "SELECT deployment, platform, identity, name, db_path, config_path,"
            " registered_at, last_seen_at FROM identities"
            " ORDER BY platform, identity, deployment")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def consent_for(self, deployment):
        cur = self._db.execute(
            "SELECT hash, granted_at, noted_at FROM consent_index"
            " WHERE deployment=?", (str(deployment),))
        r = cur.fetchone()
        if not r:
            return None
        return {"hash": r[0] or "", "granted_at": float(r[1] or 0.0),
                "noted_at": float(r[2] or 0.0)}

    def consent_rows(self):
        """Every consent-index row, newest agreement first.

        Sorted by `noted_at` and then by deployment, because two agreements can
        carry the same timestamp and a caller still needs one order to diff against.
        """
        cur = self._db.execute(
            "SELECT deployment, hash, granted_at, noted_at FROM consent_index"
            " ORDER BY noted_at DESC, deployment")
        cols = [d[0] for d in cur.description]
        return [dict(zip(cols, r)) for r in cur.fetchall()]

    def forget(self, deployment):
        """Delete one deployment's identity row and its consent-index row."""
        cur = self._db.execute(
            "DELETE FROM consent_index WHERE deployment=?", (deployment,))
        consents = int(cur.rowcount or 0)
        cur = self._db.execute(
            "DELETE FROM identities WHERE deployment=?", (deployment,))
        self._db.commit()
        return {"existed": bool(cur.rowcount), "consents_pruned": consents}

    def prune_stale(self, cutoff, me="", dry_run=True):
        """Rows whose folder is gone and whose last use is past `cutoff`.

        Staleness is the shipped design (a moved folder stays visible), and
        this is the one sanctioned way to retire it: folder gone AND idle
        longer than the caller's window, never the deployment asking, never a
        folder that still exists. Consent rows of a pruned deployment go
        with it; consent rows no identity backs (orphans) go when their own
        `noted_at` is past the cutoff. Dry-run (the default) only reports.
        """
        rows = self.identities()
        seen = {r["deployment"] for r in rows}
        candidates = []
        for r in rows:
            dep = r["deployment"]
            if dep == me:
                continue
            folder_gone = not (r["config_path"]
                               and Path(r["config_path"]).exists())
            if folder_gone and float(r["last_seen_at"] or 0) <= cutoff:
                candidates.append(dep)
        orphans = []
        for c in self.consent_rows():
            dep = c["deployment"]
            if dep in seen or dep in candidates:
                continue
            if float(c["noted_at"] or 0) <= cutoff:
                orphans.append(dep)
        pruned, consents_pruned = [], 0
        if not dry_run:
            for dep in candidates:
                cur = self._db.execute(
                    "DELETE FROM consent_index WHERE deployment=?", (dep,))
                consents_pruned += int(cur.rowcount or 0)
                self._db.execute(
                    "DELETE FROM identities WHERE deployment=?", (dep,))
                pruned.append(dep)
            for dep in orphans:
                cur = self._db.execute(
                    "DELETE FROM consent_index WHERE deployment=?", (dep,))
                consents_pruned += int(cur.rowcount or 0)
            self._db.commit()
        return {"candidates": candidates, "orphan_candidates": orphans,
                "pruned": pruned, "consents_pruned": consents_pruned}

    def day_totals(self, day=None):
        """Today's spend, summed from each registered deployment's OWN database.

        Two things are deliberately coarse here, and both are stated rather than
        smoothed over. `day` is a "YYYY-MM-DD" string belonging to whoever asked
        (`Budget` computes its own day in the deployment's own timezone, so two
        deployments on different clocks have different "todays"); and a database
        that could not be read is reported as a note, never as a zero. The `kind`
        names are each platform's own vocabulary — the ledger reports them, it
        does not interpret them, because interpreting them is the pack's job.

        The count is that identity's count, filtered with the same
        `WHERE identity=? AND day=?` shape `Budget` uses, so the shared view and a
        deployment's own headroom cannot drift apart: an earlier run of this code
        counted the whole database and answered a different number than `Budget`
        did for the same rows, which is the drift this module exists to avoid.
        Identities inside that database that were never registered are simply not
        counted, and `identities()` is what says which ones were.
        """
        if day is None:
            day = time.strftime("%Y-%m-%d", time.localtime(self._now()))
        out = {"day": day, "total": 0, "by_deployment": [], "notes": [],
               "unknown": 0}
        for row in self.identities():
            entry = {"deployment": row["deployment"], "platform": row["platform"],
                     "identity": row["identity"], "day": day, "kinds": {},
                     "count": 0}
            db = Path(row["db_path"] or "")
            if not row["db_path"]:
                out["unknown"] += 1
                entry["unknown"] = True
                out["notes"].append(
                    f"{row['deployment']}: registered without a database path")
                out["by_deployment"].append(entry)
                continue
            if not db.exists():
                out["unknown"] += 1
                entry["unknown"] = True
                out["notes"].append(
                    f"{row['deployment']}: its database ({db}) is not here, so"
                    " its spend is unknown, not zero")
                out["by_deployment"].append(entry)
                continue
            try:
                con = sqlite3.connect(f"file:{db}?mode=ro", uri=True,
                                      timeout=_TIMEOUT_S)
                try:
                    entry["kinds"], entry["count"] = _spend_counts(
                        con, row["identity"], day)
                finally:
                    con.close()
            except sqlite3.Error as e:
                out["unknown"] += 1
                entry["unknown"] = True
                out["notes"].append(
                    f"{row['deployment']}: cannot read its spend ({e}), so its"
                    " spend is unknown, not zero")
            out["by_deployment"].append(entry)
            out["total"] += entry["count"]
        return out

    def close(self):
        try:
            self._db.close()
        except sqlite3.Error:
            pass


def open_shared(write=True, path=None):
    """Open the shared file without ever raising: `(ledger, path, problem)`.

    `write=False` never creates a database — reading must not leave a file behind
    as a side effect — so a machine that has never registered anything reports
    "nothing registered yet", which is an answer, not a failure.
    """
    p = Path(path) if path else shared_path()
    if not write and not Path(p).exists():
        return None, str(p), ""
    try:
        return Ledger(p), str(p), ""
    except (sqlite3.Error, OSError) as e:
        return None, str(p), f"{type(e).__name__}: {e}"


def maybe_register(cfg):
    """Best-effort registration, called where the App is built.

    Returns `{"path", "registered", "deployment", "note"}` so the caller can
    show what happened instead of guessing. A deployment that cannot register is
    still a working deployment; what it must not do is pretend to be the only one.
    """
    led, path, problem = open_shared(write=True)
    out = {"path": path, "registered": False, "deployment": deployment_key(cfg),
           "note": ""}
    if led is None:
        out["note"] = (f"shared ledger unavailable ({problem or 'unknown'});"
                       " this deployment continued without it")
        return out
    try:
        led.register(cfg)
        out["registered"] = True
    except (sqlite3.Error, OSError) as e:
        out["note"] = (f"could not register in the shared ledger"
                       f" ({type(e).__name__}: {e}); this deployment continued"
                       " without it")
    finally:
        led.close()
    return out


def shared_view(cfg):
    """What this deployment can say about the shared file — without creating it.

    `status` runs on every verb, so a read that left a database file behind would
    turn an observation into a side effect. A machine where nothing has ever been
    registered is reported as "nothing registered yet": that is an answer, not a
    failure, and it is a different answer from "the file exists but I could not
    read it", which is a finding.
    """
    led, path, problem = open_shared(write=False)
    key = deployment_key(cfg)
    out = {"path": path, "present": led is not None,
           "registered": False, "deployments": [], "consent": None, "note": ""}
    if led is None:
        out["note"] = ("nothing registered yet; the shared view only knows about"
                       " deployments that have run on this machine"
                       if not problem else
                       f"shared ledger unreadable ({problem}); this deployment's"
                       " own answers stay authoritative")
        return out
    try:
        rows = led.identities()
        out["deployments"] = [{"deployment": r["deployment"],
                               "platform": r["platform"],
                               "identity": r["identity"],
                               "name": r["name"],
                               "last_seen_at": r["last_seen_at"]} for r in rows]
        out["registered"] = any(r["deployment"] == key for r in rows)
        out["consent"] = led.consent_for(key)
    except (sqlite3.Error, OSError) as e:
        out["note"] = (f"shared ledger unreadable"
                       f" ({type(e).__name__}: {e}); this deployment's own"
                       " answers stay authoritative")
    finally:
        led.close()
    return out


def note_consent(cfg, settings_hash, granted_at=0.0):
    """Best-effort consent-index write; returns "" when it worked, else a note.

    The caller decides whether to surface the note, because a successful grant
    should not grow a payload key nobody has to read — while a failed shared write
    must not turn an agreed consent into an error: the deployment's own state row
    is what gates a send, and it was written before this ran.
    """
    led, _path, problem = open_shared(write=True)
    if led is None:
        return (f"shared ledger unavailable ({problem or 'unknown'}); the"
                " consent index was not updated")
    try:
        led.consent_note(cfg, settings_hash, granted_at)
        return ""
    except (sqlite3.Error, OSError) as e:
        return (f"could not update the shared consent index"
                f" ({type(e).__name__}: {e})")
    finally:
        led.close()


def cross_status(cfg, day=None):
    """Every registered deployment, read from its OWN state. No copying.

    `docs/DEFERRED-NEXT-ROUND.md` (D3) is the shipped contract for this verb, and
    it says what it is allowed to be: 輪讀輪寫各平台再彙整 — read each platform in
    turn and aggregate — with no second store of todos. So nothing here lifts a
    todo list or a spend total into the shared file: a second store would be a
    second truth, and the central inbox mirror (D3) was explicitly not chosen.
    What the aggregation does carry is the cross-check only this position can
    see: a deployment's own consent record beside the hash the shared index
    remembers, so a divergence between them is reported instead of being resolved
    by whoever asked last.

    Two coarsenesses, stated rather than smoothed: `day` is a machine-local
    "YYYY-MM-DD" string, and a deployment living under another timezone has its
    own today (`Budget` computes that one, per identity, in the deployment's tz);
    and `pending_drafts` is counted with the same predicate the core's own
    `State.drafts(status="pending")` uses, so the number is what `status` would
    have listed — not a new definition of waiting.
    """
    from . consent import RECORD_KEY        # late: consent already imports us

    if day is None:
        day = time.strftime("%Y-%m-%d", time.localtime())
    led, path, problem = open_shared(write=False)
    out = {"day": day, "ledger_path": path, "deployments": [], "notes": [],
           "total_spend": 0, "unreadable": 0, "me": deployment_key(cfg),
           "ledger_present": Path(path).exists(),
           "ledger_unreadable": bool(problem)}
    if problem:
        out["notes"].append(f"the shared ledger could not be opened"
                            f" ({problem}); the list below is only what this"
                            " deployment knows on its own")
    if led is None:
        out["registered"] = False
        return out
    out["registered"] = True
    try:
        rows = led.identities()
        index = {r["deployment"]: led.consent_for(r["deployment"]) for r in rows}
    finally:
        led.close()

    for row in rows:
        dep = row["deployment"]
        entry = {"deployment": dep, "platform": row["platform"],
                 "identity": row["identity"], "name": row["name"],
                 "me": dep == out["me"], "last_seen_at": row["last_seen_at"],
                 "config_path": row["config_path"],
                 "db_path": row["db_path"],
                 "readable": False, "spend_kinds": {}, "spend": 0,
                 "pending_drafts": 0, "consent_own": None,
                 "consent_index": index.get(dep), "index_diverged": False}
        out["deployments"].append(entry)
        db = Path(row["db_path"] or "")
        if not row["db_path"] or not db.exists():
            out["unreadable"] += 1
            out["notes"].append(
                f"{dep}: its database ({db or '(no path)'}) is not here, so its"
                " spend, consent and drafts are unknown, not zero")
            continue
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True,
                                  timeout=_TIMEOUT_S)
            try:
                entry["spend_kinds"], entry["spend"] = _spend_counts(
                    con, row["identity"], day)
                cur = con.execute("SELECT value FROM kv WHERE key=?",
                                  (RECORD_KEY,))
                raw = cur.fetchone()
                if raw and raw[0]:
                    rec = json.loads(str(raw[0]))
                    entry["consent_own"] = {"hash": str(rec.get("hash") or ""),
                                            "granted_at": float(
                                                rec.get("granted_at") or 0.0)}
                cur = con.execute("SELECT COUNT(*) FROM drafts"
                                  " WHERE status='pending'")
                entry["pending_drafts"] = int(cur.fetchone()[0] or 0)
            finally:
                con.close()
            entry["readable"] = True
            out["total_spend"] += entry["spend"]
        except (sqlite3.Error, ValueError) as e:
            out["unreadable"] += 1
            out["notes"].append(
                f"{dep}: its state could not be read ({type(e).__name__}: {e})"
                ", so its numbers are unknown, not zero")
            continue
        own = (entry["consent_own"] or {}).get("hash", "")
        noted = (entry["consent_index"] or {}).get("hash")
        if noted is not None and noted != own:
            entry["index_diverged"] = True
            out["notes"].append(
                f"{dep}: its own consent record says"
                f" {'(nothing agreed)' if not own else 'hash ' + own[:12]}"
                f" while the shared index remembers"
                f" {'(nothing noted)' if not noted else 'hash ' + str(noted)[:12]}"
                " — the deployment's own record is what gates its sends")
    return out


def forget(cfg, target, dry_run=True):
    """Unregister one deployment by key or config path (dry-run default).

    `prune` only retires rows whose folder is gone; a retired workspace or a
    demo config whose folder still exists needs this: exactly one row must
    match, and the deployment asking can never forget itself (a machine
    whose own record vanished mid-run would re-register on the next verb
    anyway, but silently — so the refusal is stated, not implied).
    """
    led, path, problem = open_shared(write=True)
    out = {"path": path, "target": str(target), "dry_run": bool(dry_run),
           "deployment": "", "existed": False, "consents_pruned": 0,
           "problem": problem or ""}
    if led is None:
        return out
    try:
        matches = [r for r in led.identities()
                   if str(target) in (r["deployment"], r["config_path"])]
        if len(matches) != 1:
            out["problem"] = (
                f"{len(matches)} ledger row(s) match {target!r}; "
                "--forget needs exactly one deployment key or config path")
            return out
        dep = matches[0]["deployment"]
        out["deployment"] = dep
        if dep == deployment_key(cfg):
            out["problem"] = ("refusing to forget this deployment itself; "
                              "standing somewhere else (`soc` from another "
                              "deployment) and forgetting this key works")
            return out
        if dry_run:
            out["existed"] = True
        else:
            got = led.forget(dep)
            out["existed"] = got["existed"]
            out["consents_pruned"] = got["consents_pruned"]
    except (sqlite3.Error, OSError) as e:
        out["problem"] = f"{type(e).__name__}: {e}"
    finally:
        led.close()
    return out


def prune(cfg, older_than_days=30, dry_run=True, now=None):
    """Retire long-gone ledger rows (see `Ledger.prune_stale` for the rules).

    Dry-run is the default and reports the candidates; `--apply` at the verb
    is the second word, the same shape as `scope discover`. The deployment
    asking is never a candidate, however stale its own recorded paths look.
    """
    led, path, problem = open_shared(write=True)
    out = {"path": path, "older_than_days": int(older_than_days),
           "dry_run": bool(dry_run), "candidates": [],
           "orphan_candidates": [], "pruned": [], "consents_pruned": 0,
           "problem": problem or ""}
    if led is None:
        return out
    try:
        cutoff = float(now or time.time()) \
            - max(0, int(older_than_days)) * 86400
        out.update(led.prune_stale(cutoff, me=deployment_key(cfg),
                                  dry_run=bool(dry_run)))
    except (sqlite3.Error, OSError) as e:
        out["problem"] = f"{type(e).__name__}: {e}"
    finally:
        led.close()
    return out


def describe(cfg):
    """What the shared record itself knows about this machine, and what of it
    is stale.

    It is a COUNT, and it is called `stale_count` for that reason: the first draft of
    the `doctor` check reached for `len(rec["stale"])` from memory and died on an
    integer. `cross_status` does not answer staleness at all (it reads deployments as
    configured, not as remembered), so a name that says which kind of answer this is
    costs one word and saves the next caller the same call to `len()`.


    This answers a different question from `cross_status`, and the two payloads stay
    different on purpose. `cross_status` reports what each deployment is doing today,
    read out of that deployment's own database. `describe` reports the record: which
    folders the machine has seen, when each was last used, what each last agreed to,
    and which of those rows refer to something that is no longer on disk. It opens no
    other deployment's database at all, so it cannot become a second source for
    anything a deployment counts.

    Staleness is the point. `register` never deletes a row and `consent_note` never
    deletes one either — a folder that has moved away stays visible rather than
    vanishing, which is the shipped design (`docs/deploy.md`). Until now nothing ever
    showed that staleness to a person: the record was designed to keep the corpse and
    no verb was willing to point at it. So each row here carries `folder_gone` and
    `db_gone`, and an index row that no identity row backs is reported as an orphan
    agreement — an agreement the machine remembers for a deployment it has never
    registered under that key.
    """
    led, path, problem = open_shared(write=False)
    key = deployment_key(cfg)
    out = {"path": path, "present": Path(path).exists(), "registered": False,
           "me": key, "rows": [], "consents": [], "notes": [],
           "stale_count": 0,
           "orphan_agreements": 0, "unreadable": False}
    if not led:
        if not problem:
            out["notes"].append("nothing registered yet; the record only knows"
                                " about deployments that have run on this machine")
        else:
            out["unreadable"] = True
            out["notes"].append(f"the shared record at {path} could not be opened"
                                f" ({problem}); it may need a person, because"
                                " waiting does not fix a file that is not a"
                                " database")
        return out
    try:
        rows = led.identities()
        consents = led.consent_rows()
    finally:
        led.close()
    seen = {r["deployment"] for r in rows}
    out["registered"] = key in seen
    for row in rows:
        dep = row["deployment"]
        folder_ok = bool(row["config_path"]) and Path(row["config_path"]).exists()
        db_ok = bool(row["db_path"]) and Path(row["db_path"]).exists()
        gone = not folder_ok
        if gone:
            out["stale_count"] += 1
        out["rows"].append({"deployment": dep, "platform": row["platform"],
                            "identity": row["identity"], "name": row["name"],
                            "me": dep == key, "last_seen_at": row["last_seen_at"],
                            "folder_gone": gone, "db_gone": (not db_ok),
                            "config_path": row["config_path"]})
    for c in consents:
        orphan = c["deployment"] not in seen
        if orphan:
            out["orphan_agreements"] += 1
        out["consents"].append({"deployment": c["deployment"],
                                "hash": c["hash"] or "",
                                "granted_at": float(c["granted_at"] or 0.0),
                                "noted_at": float(c["noted_at"] or 0.0),
                                "me": c["deployment"] == key,
                                "orphan_agreement": orphan})
    if out["stale_count"]:
        out["notes"].append(
            f"{out['stale_count']} of {len(rows)} registered folder(s)"
                            " are no longer on disk; the record keeps them as"
                            " staleness until `ledger --prune --apply` removes "
                            "rows gone longer than --older-than-days")
    if out["orphan_agreements"]:
        out["notes"].append(f"{out['orphan_agreements']} consent row(s) have no"
                            " identity row behind them: the machine remembers an"
                            " agreement for a deployment key it has never"
                            " registered")
    return out


def _norm(path):
    """One way to say "the same file", so a deployment is never counted twice."""
    try:
        return str(Path(str(path)).expanduser().resolve())
    except OSError:
        return str(path)


def _own_spend(cfg, day):
    """Count THIS deployment's own rows, from its own table, read-only.

    Used when the shared record does not list this deployment — a registration that
    failed, or a deployment that has not run a verb since the ledger existed. The
    alternative would be to understate the machine by exactly the deployment asking
    the question, and an understated spend is how a cap starts lying.
    """
    db = Path(str(getattr(getattr(cfg, "paths", None), "db", "") or ""))
    if not str(db) or not db.exists():
        return {}, 0, "this deployment has no database yet"
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=_TIMEOUT_S)
        try:
            kinds, count = _spend_counts(con, str(getattr(cfg, "identity", "") or ""),
                                         day)
        finally:
            con.close()
    except sqlite3.Error as e:
        return {}, 0, f"its own spend could not be read ({type(e).__name__}: {e})"
    return kinds, count, ""


def _soft_cap_from_env():
    """The machine's soft cap: one number about the machine, from the machine.

    `$SOC_SOFT_CAP` is the source — not a `[limits]` key. A machine-level fact
    written into N deployment configs is N sources for one fact, which is the shape
    of bug this tree has been bitten by twice already (the read/write bind
    vocabulary, and the shared day total); deployments whose caps disagreed would
    each enforce a different total while each believed it was enforcing the shared
    one. The number lives where the shared record lives, in the machine's
    environment, and it is documented in `docs/deploy.md` and PROTOCOL §12.

    Three shapes, and only the first two are answers about the cap:
      absent or empty -> `(None, "")`  no shared cap at all, which is what the tree
                                   shipped until an operator asked for one;
      `0`             -> `(0, "")`     a real cap, not "off": nothing may be sent
                                   without a person;
      garbage         -> `(None, why)` the number is unknown — and unknown is not
                                   "under the cap" (see `soft_state`).
    """
    import os       # local, like `shared_path` above: this module reads the two
                    # machine-level variables it owns, the same way, in one place
    raw = str(os.environ.get("SOC_SOFT_CAP", "")).strip()
    if not raw:
        return None, ""
    try:
        value = int(raw)
    except ValueError:
        return None, (f"$SOC_SOFT_CAP is {raw!r}, which is not a whole number;"
                      " the shared day total cannot be judged against it")
    if value < 0:
        return None, (f"$SOC_SOFT_CAP is {raw!r}, a negative cap: every send would"
                      " be over it, which is almost certainly a typo")
    return value, ""


def soft_state(cfg, day=None):
    """Can this deployment send without a person right now, machine-wide?

    Four answers, not two: `off` (no shared cap set), `under`, `over`, and
    `unknown`. The total is read fresh at the moment the question is asked — from
    each registered deployment's own `spends` table, with the same
    `identity + day + kind` shape `Budget` uses — because a total frozen when the
    `Pacer` was built would be quietly understated by this deployment's own sends
    during the same round.

    `unknown` is not folded into `under`. It happens when a registered
    deployment's spend cannot be read, when the cap itself is not a number, or when
    the shared record exists but cannot be opened (a corrupt record may still have
    other deployments behind it). What the machine can see in those cases is a
    floor, not the total, so an unapproved send is parked and the reason names what
    made the answer unknown. `docs/KNOWN-FLAKINESS.md`'s rule — an unavailable thing
    is not green — is why.

    One distinction the code refuses to collapse: a shared record that is simply
    ABSENT means nothing else is registered, so the total really is this
    deployment's own count; a record that is PRESENT but unreadable may have
    neighbours behind it, and that is unknown, not "just me".
    """
    cap, cap_problem = _soft_cap_from_env()
    if day is None:
        day = time.strftime("%Y-%m-%d", time.localtime())
    out = {"cap": cap, "cap_problem": cap_problem, "day": day, "total": 0,
           "unknown": 0, "answer": "off", "over": False,
           "park_unapproved": False, "notes": [], "deployments": [],
           "path": str(shared_path()),
           "present": Path(str(shared_path())).exists(),
           "unreadable": False, "registered": False}
    if cap is None and not cap_problem:
        # No cap has been set, so the question was never asked and the ledger is
        # not opened at all. Two reasons that ordering is right rather than a
        # micro-optimisation: every `Pacer.waiting()` call would otherwise open a
        # second database beside the one the round is already using, and a
        # deployment with no shared cap keeps behaving exactly as it did before any
        # of this existed, which is a stronger guard than a promise that the
        # feature is off by default. Showing the shared total anyway, with no cap
        # in force, is `status-all`'s and `ledger`'s job; this answer is about the
        # cap, and the name says so.
        return out
    led, path, problem = open_shared(write=False)
    totals = None
    if led is not None:
        out["present"] = True
        try:
            totals = led.day_totals(day=day)
            out["registered"] = any(
                _norm(r["db_path"] or "") == _norm(
                    getattr(getattr(cfg, "paths", None), "db", "") or "")
                for r in led.identities())
        finally:
            led.close()
    elif problem:
        # present but unreadable: neighbours may exist and are unknown. The flag
        # and the note have to move together: the last time they did not, the note
        # said "could not be opened" while `unreadable` stayed False, and an
        # automated reader trusts the flag.
        out["unreadable"] = True
        out["unknown"] += 1
        out["notes"].append(f"the shared record at {path} could not be opened"
                            f" ({problem}); other deployments may be behind it")
    if totals is not None:
        out["total"] = int(totals["total"])
        out["unknown"] += int(totals["unknown"])
        out["deployments"] = totals["by_deployment"]
        out["notes"].extend(totals["notes"])
    own_kinds, own_count, own_problem = _own_spend(cfg, day)
    seen = {(_norm(d["deployment"]), str(d["identity"])) for d in out["deployments"]}
    mine_here = any(str(d["identity"]) == str(getattr(cfg, "identity", "") or "")
                    for d in out["deployments"])
    if not mine_here or own_problem:
        out["total"] += own_count
        if own_problem:
            out["unknown"] += 1
            out["notes"].append(f"this deployment: {own_problem}; its own spend is"
                                " unknown, not zero")
        else:
            out["notes"].append("this deployment is not listed in the shared"
                                " record, so its own count was read directly")
        out["deployments"].append({"deployment": _norm(
            getattr(getattr(cfg, "paths", None), "db", "") or ""),
            "platform": getattr(cfg, "platform", ""),
            "identity": getattr(cfg, "identity", ""), "day": day,
            "kinds": own_kinds, "count": own_count, "own": True})
    del seen
    if cap is not None:
        if out["unknown"]:
            out["answer"] = "unknown"
            out["park_unapproved"] = True
            out["over"] = out["total"] >= int(cap)
        elif out["total"] >= int(cap):
            out["answer"] = "over"
            out["over"] = True
            out["park_unapproved"] = True
        else:
            out["answer"] = "under"
    elif cap_problem:
        out["answer"] = "unknown"
        out["unknown"] += 1
        out["park_unapproved"] = True
        out["notes"].append(cap_problem)
    return out
