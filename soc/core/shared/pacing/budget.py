"""Daily / hourly action budgets, sqlite-backed (research §5 caps)."""

import sqlite3
import time
from datetime import datetime


def _localdate(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


class Budget:
    def __init__(self, db_path, identity, daily_cap=60, hourly_soft_cap=None,
                 day_fn=None):
        # a "day" is the operator's calendar day, not the host clock's. fb2
        # passes its configured [tz]; the default keeps the upstream behaviour
        # for anything that does not care. Rolling on the host clock while the
        # send window rolls on the configured zone splits the daily allowance
        # in half on a box whose clock zone differs (a UTC VM, typically).
        self.day_fn = day_fn or _localdate
        self.identity = identity
        self.daily_cap = daily_cap
        self.hourly_soft_cap = hourly_soft_cap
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

    def used_today(self, now=None):
        now = now or time.time()
        return self._db.execute(
            "SELECT COUNT(*) FROM spends WHERE identity=? AND day=?",
            (self.identity, self.day_fn(now))).fetchone()[0]

    def remaining_today(self, now=None):
        return max(self.daily_cap - self.used_today(now), 0)

    def _used_last_hour(self, now):
        return self._db.execute(
            "SELECT COUNT(*) FROM spends WHERE identity=? AND ts>?",
            (self.identity, now - 3600)).fetchone()[0]

    def try_consume(self, now=None, kind="comment"):
        """Consume one unit; False means the action must be postponed."""
        now = now or time.time()
        if self.used_today(now) >= self.daily_cap:
            return False
        if (self.hourly_soft_cap is not None
                and self._used_last_hour(now) >= self.hourly_soft_cap):
            return False
        self._db.execute(
            "INSERT INTO spends(identity, kind, day, ts) VALUES (?,?,?,?)",
            (self.identity, kind, self.day_fn(now), now))
        self._db.commit()
        return True
