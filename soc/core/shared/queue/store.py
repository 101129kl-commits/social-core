"""SQLite action queue with identity scoping, cooldown/pace/pause meta,
and a sent-text table (research §5: stop calling when limited).

Status machine: queued -> running -> done | retrying | blocked | needs_human
| dropped. `scheduled` is used transiently by claim(); blocking is stored as
identity-level cooldown meta, not per-action status.
"""

import json
import sqlite3
import time

QUEUED = "queued"
SCHEDULED = "scheduled"
RUNNING = "running"
DONE = "done"
RETRYING = "retrying"
BLOCKED = "blocked"
NEEDS_HUMAN = "needs_human"
DROPPED = "dropped"

TERMINAL = (DONE, DROPPED, NEEDS_HUMAN)


class Action:
    __slots__ = ("id", "identity", "kind", "payload", "status",
                 "scheduled_for", "attempts", "error", "result")

    def __init__(self, id, identity, kind, payload, status, scheduled_for,
                 attempts, error, result):
        self.id = id
        self.identity = identity
        self.kind = kind
        self.payload = payload
        self.status = status
        self.scheduled_for = scheduled_for
        self.attempts = attempts
        self.error = error
        self.result = result

    @classmethod
    def from_row(cls, row):
        return cls(row[0], row[1], row[2],
                   json.loads(row[3]), row[4], row[5], row[6], row[7], row[8])


_COLS = ("id, identity, kind, payload, status, scheduled_for, attempts, "
         "error, result")


class Store:
    def __init__(self, db_path, now_fn=time.time):
        self._now_fn = now_fn
        # same file as the app state: the queue is one database, not two
        self._db = sqlite3.connect(db_path, timeout=30.0,
                                   isolation_level=None)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=30000")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS actions("
            "id INTEGER PRIMARY KEY, identity TEXT, kind TEXT, payload TEXT, "
            "status TEXT, scheduled_for REAL, attempts INTEGER, "
            "created_at REAL, updated_at REAL, error TEXT, result TEXT)")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_due ON actions(identity, status, "
            "scheduled_for)")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS meta("
            "key TEXT PRIMARY KEY, value TEXT)")
        self._db.commit()

    # ---- enqueue / fetch -------------------------------------------------
    def enqueue(self, identity, kind, payload, scheduled_for=0.0):
        now = time.time()
        cur = self._db.execute(
            "INSERT INTO actions(identity, kind, payload, status, "
            "scheduled_for, attempts, created_at, updated_at) "
            "VALUES (?,?,?,?,?,0,?,?)",
            (identity, kind, json.dumps(payload, ensure_ascii=False),
             QUEUED, scheduled_for, now, now))
        self._db.commit()
        return cur.lastrowid

    def get(self, action_id):
        row = self._db.execute(
            f"SELECT {_COLS} FROM actions WHERE id=?", (action_id,)).fetchone()
        return Action.from_row(row) if row else None

    def due(self, identity, now):
        cur = self._db.execute(
            f"SELECT {_COLS} FROM actions WHERE identity=? "
            "AND status IN (?,?) AND scheduled_for<=? ORDER BY id LIMIT 1",
            (identity, QUEUED, RETRYING, now))
        row = cur.fetchone()
        return Action.from_row(row) if row else None

    # ---- transitions -----------------------------------------------------
    def _touch(self, action_id, status, scheduled_for=None, error=None,
               result=None):
        sets, vals = ["status=?", "updated_at=?"], [status, time.time()]
        if scheduled_for is not None:
            sets.append("scheduled_for=?")
            vals.append(scheduled_for)
        if error is not None:
            sets.append("error=?")
            vals.append(error)
        if result is not None:
            sets.append("result=?")
            vals.append(result)
        vals.append(action_id)
        self._db.execute(
            f"UPDATE actions SET {', '.join(sets)} WHERE id=?", vals)
        self._db.commit()

    def set_status(self, action_id, status, error=None, result=None):
        self._touch(action_id, status, error=error, result=result)

    def finish(self, action_id, result):
        self._touch(action_id, DONE, result=str(result))

    def reschedule(self, action_id, when, error=None, bump_attempt=True):
        if bump_attempt:
            self._db.execute(
                "UPDATE actions SET attempts=attempts+1 WHERE id=?",
                (action_id,))
        self._touch(action_id, RETRYING, scheduled_for=when, error=error)

    def needs_human(self, action_id, error):
        self._touch(action_id, NEEDS_HUMAN, error=error)

    def recover_stale_running(self, identity, cutoff_ts):
        """RUNNING actions untouched since cutoff -> needs_human.

        A send attempt lasts seconds; one still marked running long after
        means its round died mid-send (kill, crash, power loss). The
        outcome is unknowable — the send may have landed — so recovery
        parks at needs_human (never a blind retry that could double-post);
        the caller flips the draft to match, and `ok` can re-queue it
        after a human checks the platform. Returns the recovered actions.
        """
        cur = self._db.execute(
            f"SELECT {_COLS} FROM actions WHERE identity=? AND status=? "
            "AND updated_at < ? ORDER BY id",
            (identity, RUNNING, float(cutoff_ts)))
        rows = [Action.from_row(r) for r in cur.fetchall()]
        for a in rows:
            self.needs_human(
                a.id, "round died mid-send (recovered stale running); "
                      "check the platform whether it landed before "
                      "retrying")
        return rows

    def drop(self, action_id, error):
        self._touch(action_id, DROPPED, error=error)

    # ---- identity-level meta (pause / cooldown / pacing) ------------------
    def _meta_get(self, key):
        row = self._db.execute(
            "SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def _meta_set(self, key, value):
        self._db.execute(
            "INSERT INTO meta(key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, json.dumps(value)))
        self._db.commit()

    def _meta_del(self, key):
        self._db.execute("DELETE FROM meta WHERE key=?", (key,))
        self._db.commit()

    def pause(self, identity, reason=""):
        self._meta_set(f"{identity}:paused", reason or "paused")

    def resume(self, identity):
        self._meta_del(f"{identity}:paused")

    def is_paused(self, identity):
        return self._meta_get(f"{identity}:paused") is not None

    def set_cooldown(self, identity, until_ts, reason=""):
        self._meta_set(f"{identity}:cooldown", [until_ts, reason])

    def cooldown_until(self, identity):
        v = self._meta_get(f"{identity}:cooldown")
        if v and v[0] > self._now_fn():
            return v[0]
        if v:
            self._meta_del(f"{identity}:cooldown")
        return None

    def cooldown_reason(self, identity):
        """WHY the identity is parked. set_cooldown keeps [until, reason];
        without this accessor the reason is written and then thrown away, and
        `facebook status` can only say "cooldown until <ts>" — which cannot tell a
        block banner apart from a security checkpoint, and those two need
        different human actions."""
        v = self._meta_get(f"{identity}:cooldown")
        return str(v[1]) if v and len(v) > 1 else ""

    def set_pace_until(self, identity, until_ts):
        self._meta_set(f"{identity}:pace_until", until_ts)

    def pace_until(self, identity):
        v = self._meta_get(f"{identity}:pace_until")
        if v and v > self._now_fn():
            return v
        if v:
            self._meta_del(f"{identity}:pace_until")
        return None

    # ---- reporting ---------------------------------------------------------
    def close(self):
        try:
            self._db.close()
        except sqlite3.Error:
            pass

    def counts(self, identity):
        cur = self._db.execute(
            "SELECT status, COUNT(*) FROM actions WHERE identity=? "
            "GROUP BY status", (identity,))
        return dict(cur.fetchall())

    def list_actions(self, identity, statuses=None, limit=50):
        q = f"SELECT {_COLS} FROM actions WHERE identity=?"
        vals = [identity]
        if statuses:
            q += " AND status IN (%s)" % ",".join("?" * len(statuses))
            vals += list(statuses)
        q += " ORDER BY id DESC LIMIT ?"
        vals.append(limit)
        return [Action.from_row(r) for r in
                self._db.execute(q, vals).fetchall()]
