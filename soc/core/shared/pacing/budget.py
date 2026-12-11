"""Daily / hourly action budgets, sqlite-backed (research §5 caps).

The table already carried an action `kind` on every spend row long before
per-kind caps existed; what was missing was counting by it. `used_today()` used
to add every kind together and compare against one `daily_cap`, which is fine
for a tool that only comments and wrong for a platform with
`push 20 / post 3 / mail 5 / total 30`.

Three rules this keeps:
  * `caps` empty + no `total_cap`  -> exactly the old single-cap behaviour, so
    every caller and every inherited check still means the same thing.
  * hitting a cap is a *wait*, not a failure: the caller postpones and does not
    burn a send attempt (see queue/runner.py, which passes kind through).
  * a blocked action is told **which** cap stopped it, because "budget
    exhausted" in `status` is useless when there are three caps and the
    operator needs to know whether to wait for morning or drop the kind.
"""

import sqlite3
import time
from datetime import datetime


def _localdate(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


class Budget:
    def __init__(self, db_path, identity, daily_cap=60, hourly_soft_cap=None,
                 day_fn=None, caps=None, total_cap=None, exclude_kinds=()):
        # a "day" is the operator's calendar day, not the host clock's. facebook
        # passes its configured [tz]; the default keeps the upstream behaviour
        # for anything that does not care. Rolling on the host clock while the
        # send window rolls on the configured zone splits the daily allowance
        # in half on a box whose clock zone differs (a UTC VM, typically).
        self.day_fn = day_fn or _localdate
        self.identity = identity
        self.daily_cap = int(daily_cap)
        # the platform-wide total: `total_cap` when a pack states one,
        # otherwise the legacy scalar, so an old config changes nothing
        self.total_cap = int(total_cap) if total_cap else self.daily_cap
        self.caps = _clean(caps)
        self.hourly_soft_cap = hourly_soft_cap
        # Kinds this instance's TOTAL counters ignore. The send budget
        # shares one spends table with the read budget, whose rows carry
        # kind="read": without the exclusion, patrol reads ate the send
        # daily/hourly allowances and parked due sends for tens of minutes
        # (measured live 2026-12-11). Per-kind counts are unaffected.
        self._exclude = tuple(str(k) for k in (exclude_kinds or ()))
        self._db = sqlite3.connect(db_path, timeout=30.0,
                                   isolation_level=None)
        self._db.execute("PRAGMA busy_timeout=30000")
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS spends("
            "id INTEGER PRIMARY KEY, identity TEXT, kind TEXT, "
            "day TEXT, ts REAL)")
        self._db.execute(
            "CREATE INDEX IF NOT EXISTS idx_spend "
            "ON spends(identity, day, ts)")
        self._db.commit()

    # ---- counting ---------------------------------------------------------
    def _kind_sql(self):
        if not self._exclude:
            return "", []
        marks = ",".join("?" * len(self._exclude))
        return f" AND kind NOT IN ({marks})", list(self._exclude)

    def used_today(self, now=None, kind=None):
        """Spend rows for today. `kind=None` counts every non-excluded kind
        together, which is what the platform-wide total is measured against."""
        now = now or time.time()
        if kind is None:
            frag, params = self._kind_sql()
            return self._db.execute(
                f"SELECT COUNT(*) FROM spends WHERE identity=? AND day=?"
                f"{frag}", (self.identity, self.day_fn(now), *params)
            ).fetchone()[0]
        return self._db.execute(
            "SELECT COUNT(*) FROM spends WHERE identity=? AND day=? "
            "AND kind=?", (self.identity, self.day_fn(now),
                           str(kind))).fetchone()[0]

    def remaining_today(self, now=None, kind="comment"):
        """What is left for that kind: the smaller of its own cap and the
        platform total. Without a kind cap this is the old number."""
        now = now or time.time()
        left = max(self.total_cap - self.used_today(now), 0)
        cap = self.caps.get(str(kind))
        if cap:
            left = min(left, max(int(cap) - self.used_today(now, kind), 0))
        return int(left)

    def caps_remaining(self, now=None):
        """Per-kind numbers, for `status`: an operator reading
        "push: 12/20, post: 3/3" can decide, one reading "0" cannot.

        `left` is **effective** - what could actually go out, i.e. the smaller
        of the kind's own headroom and the platform total - because a viewer
        that showed 1 next to a spent total would promise a send that never
        happens. `own_left` keeps the kind's own number visible, so "1 of 3 on
        this kind, but the day is spent" is a sentence the surface can say.
        """
        now = now or time.time()
        total_used = self.used_today(now)
        total_left = max(int(self.total_cap) - total_used, 0)
        out = {}
        for kind, cap in sorted(self.caps.items()):
            used_k = self.used_today(now, kind)
            own = max(int(cap) - used_k, 0)
            out[kind] = {"cap": int(cap), "used": used_k,
                         "left": min(own, total_left), "own_left": own}
        if out:
            out["total"] = {"cap": int(self.total_cap), "left": total_left,
                            "used": total_used}
        return out

    # ---- consume ----------------------------------------------------------
    def block_reason(self, now=None, kind="comment"):
        """"", or a quotable reason naming which limit was hit. The runner
        puts this in the queue's error column and the audit trail, so `facebook
        trace` can say why an action sat there."""
        now = now or time.time()
        cap = self.caps.get(str(kind))
        if cap and self.used_today(now, kind) >= int(cap):
            return (f"kind cap for '{kind}' ({cap}/day) reached — this kind "
                    f"is spent today, other kinds still have room")
        if self.used_today(now) >= int(self.total_cap):
            return (f"daily total for this platform ({self.total_cap}/day) "
                    f"reached")
        if (self.hourly_soft_cap is not None
                and self._used_last_hour(now) >= int(self.hourly_soft_cap)):
            return (f"hourly soft cap ({self.hourly_soft_cap}/h) reached")
        return ""

    def try_consume(self, now=None, kind="comment"):
        """Consume one unit; False means the action must be postponed."""
        now = now or time.time()
        if self.block_reason(now, kind):
            return False
        self._db.execute(
            "INSERT INTO spends(identity, kind, day, ts) VALUES (?,?,?,?)",
            (self.identity, kind, self.day_fn(now), now))
        self._db.commit()
        return True

    def _used_last_hour(self, now):
        frag, params = self._kind_sql()
        return self._db.execute(
            f"SELECT COUNT(*) FROM spends WHERE identity=? AND ts>?"
            f"{frag}", (self.identity, now - 3600, *params)).fetchone()[0]


def _clean(caps):
    """Caps arrive from config already validated by Limits.from_mapping; this
    is the belt so a direct caller (a test, another project) cannot hand a
    string to a comparison and lose an evening to it."""
    if not caps:
        return {}
    if not isinstance(caps, dict):
        raise ValueError(f"caps must be a table of kind = count, got "
                         f"{type(caps).__name__}")
    out = {}
    for key, value in caps.items():
        kind = str(key).strip()
        if not kind:
            raise ValueError("caps has an empty kind name")
        try:
            n = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"caps.{key!r} wants a whole number, got "
                             f"{value!r}")
        if n <= 0:
            raise ValueError(f"caps.{kind} = {n}: a cap must be at least 1")
        out[kind] = n
    return out
