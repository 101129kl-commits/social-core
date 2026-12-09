"""Active-hours window + optional weekend rest (research §6.2: give accounts
weekends; vary session shapes).

Two additions for the platform packs:

  * A window may **wrap past midnight** (`22:00-02:00`). The old code raised
    when end <= start, which meant a night-shaped platform could not express
    its own day; a window that ends before it starts is simply "from start
    until tomorrow's end".
  * `action` says what the pacer does with work that falls outside the window:
    `wait` (facebook: postpone to the next opening, never burn a retry) or
    `require_human` (PTT quiet hours: 23:30-09:00 means a person decides, not
    that the tool sleeps). The runner reads it; the window only states it, so
    the choice is visible in one place instead of being guessed per platform.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

ACTIONS = ("wait", "require_human")


class ActiveWindow:
    def __init__(self, hours="09:00-23:00", tz="Asia/Taipei",
                 weekend_rest=False, action="wait"):
        start_s, end_s = str(hours).split("-")
        self.start = self._parse(start_s)
        self.end = self._parse(end_s)
        # start == end is a 24-hour window, not a contradiction; start > end
        # wraps into tomorrow. Only a malformed string is an error.
        self.all_day = self.end == self.start
        self.wraps = self.end < self.start
        self.tz = ZoneInfo(tz)
        self.weekend_rest = weekend_rest
        if action not in ACTIONS:
            raise ValueError(
                f"action must be one of {'|'.join(ACTIONS)}, got {action!r}")
        self.action = action

    @staticmethod
    def _parse(s):
        h, m = str(s).strip().split(":")
        h, m = int(h), int(m)
        if not (0 <= h < 24 and 0 <= m < 60):
            raise ValueError(f"{s!r} is not a clock time (HH:MM, 00:00-23:59)")
        return timedelta(hours=h, minutes=m)

    def _local(self, ts):
        return datetime.fromtimestamp(ts, tz=self.tz)

    def describe(self):
        return (f"{self.start.total_seconds() // 3600:02.0f}:"
                f"{(self.start.total_seconds() % 3600) // 60:02.0f}-"
                f"{self.end.total_seconds() // 3600:02.0f}:"
                f"{(self.end.total_seconds() % 3600) // 60:02.0f}"
                f"{' (wraps past midnight)' if self.wraps else ''} "
                f"{self.tz}")

    def _in_range(self, dt):
        if self.all_day:
            return True
        tod = dt.hour * 3600 + dt.minute * 60 + dt.second
        start = self.start.total_seconds()
        # The minute you wrote is inside. A strict `<` against 23:59:00 made
        # the shipped `00:00-23:59` all day except its last minute, and work
        # due in that minute was postponed to tomorrow's opening plus
        # 60-1800 s of jitter — a silent deferral an operator could watch
        # forever without learning why. `09:00-17:00` therefore admits
        # 17:00:30 and closes at 17:01, exactly as `daily_comment_cap = 40`
        # admits the 40th send rather than refusing it.
        end = self.end.total_seconds() + 59
        if self.wraps:      # e.g. 22:00-02:00: late tonight or early morning
            return tod >= start or tod <= end
        return start <= tod <= end

    def allowed(self, now_ts):
        dt = self._local(now_ts)
        if self.weekend_rest and dt.weekday() >= 5:
            return False
        return self._in_range(dt)

    def next_open(self, now_ts):
        """Timestamp of the next allowed moment >= now_ts."""
        dt = self._local(now_ts)
        if self.allowed(now_ts):
            return now_ts
        for day in range(0, 8):
            midnight = (dt + timedelta(days=day)).replace(
                hour=0, minute=0, second=0, microsecond=0)
            if self.weekend_rest and midnight.weekday() >= 5:
                continue
            open_dt = midnight + self.start
            if open_dt > dt:
                return open_dt.timestamp()
        # fallback (should not happen): next day's window opening
        nxt = (dt + timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0) + self.start
        return nxt.timestamp()
