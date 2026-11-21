"""Active-hours window + optional weekend rest (research §6.2: give accounts
weekends; vary session shapes)."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo


class ActiveWindow:
    def __init__(self, hours="09:00-23:00", tz="Asia/Taipei",
                 weekend_rest=False):
        start_s, end_s = hours.split("-")
        self.start = self._parse(start_s)
        self.end = self._parse(end_s)
        if self.end <= self.start:
            raise ValueError("window end must be after start")
        self.tz = ZoneInfo(tz)
        self.weekend_rest = weekend_rest

    @staticmethod
    def _parse(s):
        h, m = s.strip().split(":")
        return timedelta(hours=int(h), minutes=int(m))

    def _local(self, ts):
        return datetime.fromtimestamp(ts, tz=self.tz)

    def _in_range(self, dt):
        tod = dt.hour * 3600 + dt.minute * 60 + dt.second
        return self.start.total_seconds() <= tod < self.end.total_seconds()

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
