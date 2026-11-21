"""Small shared helpers (no third-party deps)."""

import json
import re
import sys
import time
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

_BADGE = ("未讀", "未读", "上線", "上线", "上綫", "在線", "在线", "離線",
          "available for calls", "active now", "new message", "限動")
_NOISE = re.compile(r"[\s\W_]+", re.UNICODE)

_TIME_LABEL = re.compile(
    r"(秒|分鐘|小時|天|週|星期|个月|个月|min|minute|hour|day|week|h|m|d)\s*(前|ago)?")
_REL_EN = {"s": 60, "min": 60, "m": 60, "minute": 60, "h": 3600, "hr": 3600,
           "hour": 3600, "d": 86400, "day": 86400, "w": 604800,
           "week": 604800}
_REL_ZH = {"秒": 1, "秒鐘": 1, "秒钟": 1, "分鐘": 60, "分钟": 60, "分": 60, "小時": 3600, "钟": 3600,
           "小时": 3600, "天": 86400, "週": 604800, "周": 604800,
           "星期": 604800, "個月": 2592000, "个月": 2592000, "月": 2592000,
           "年": 31536000}


def norm_name(s):
    """Normalise an author display name.

    FB dirties the author field with badge text (unread dot, online
    status), so two sightings of the same person arrive as different
    strings — that would break both dedup and the notables lookup.
    """
    if not s:
        return ""
    out = unicodedata.normalize("NFKC", str(s))
    low = out.lower()
    for badge in _BADGE:
        if badge.lower() in low:
            for part in badge.lower().split(" "):
                out = out.replace(part, " ")
            out = out.replace(badge, " ").replace(badge.lower(), " ")
    return _NOISE.sub("", out).lower()


def parse_ts(label, tz="Asia/Taipei", now=None):
    """FB time label -> epoch seconds (0 = unknown, i.e. no freshness
    judgement can be made). Never invent a timestamp: a wrong ts silently
    expires a live event or keeps a stale one, and both directions cost a
    day of patrolling."""
    if label is None:
        return 0.0
    s = str(label).strip()
    if not s:
        return 0.0
    if re.fullmatch(r"\d{9,11}(\.\d+)?", s):
        return float(s)
    try:                                     # ISO 8601 (API rows, exports)
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        pass
    now = now or time.time()
    tzinfo = ZoneInfo(tz)
    year = datetime.now(tzinfo).year
    text = s.split(" at ")[0].split(" 於 ")[0].split(" · ")[0].strip()
    # absolute first: "2024年11月5日" is a date, not "2024 years ago", and
    # "11月5日" is a date, not "11 months ago" — the relative heuristic must
    # lose to a real calendar match.
    for fmt in ("%Y年%m月%d日", "%Y/%m/%d", "%Y-%m-%d", "%Y.%m.%d",
                "%m/%d/%Y", "%d/%m/%Y", "%B %d, %Y", "%b %d, %Y",
                "%d %B %Y", "%Y年%m月%d日 %H:%M"):
        try:
            dt = datetime.strptime(text, fmt)
        except ValueError:
            continue
        return dt.replace(tzinfo=tzinfo).timestamp()
    # no year in the label ("11月5日", "Nov 5"): supply it explicitly.
    # strptime's silent 1900 default is what makes a November post look 55
    # years old, and Python 3.15 turns that into an exception outright.
    for fmt in ("%m月%d日", "%b %d", "%B %d", "%m/%d", "%d %b", "%d %B"):
        try:
            dt = datetime.strptime(f"{text} {year}", fmt + " %Y")
        except ValueError:
            continue                        # e.g. "2月29日" in a non-leap year
        aware = dt.replace(tzinfo=tzinfo)
        if aware > datetime.now(tzinfo) + timedelta(days=31):
            aware = aware.replace(year=year - 1)   # "Feb 3" means last February
        return aware.timestamp()
    low = s.lower()
    if any(k in low for k in ("剛剛", "刚刚", "just now", "right now")):
        return now
    if "昨天" in s or "yesterday" in low:
        return now - 86400
    if "前天" in s:
        return now - 2 * 86400
    # "3 分鐘前" / "5 min ago" / "3h": the label FB puts on every card.
    # The unit has to be cut free of the past marker first — "分鐘前" is not
    # a dictionary key, and a miss stamps the event with ts=0, which then
    # silently expires everything the moment it is ingested.
    rel = re.search(r"(\d+)\s*([^\d\s]{1,10}|[a-z]{1,10})", s, re.I)
    if rel:
        n = int(rel.group(1))
        unit = rel.group(2).lower().strip("。.!，,!；; ")
        for marker in ("前", " ago", "ago"):
            if unit.endswith(marker):
                unit = unit[: -len(marker)] or unit
                break
        mult = _REL_ZH.get(unit) or _REL_EN.get(unit)
        if mult:
            return max(0.0, now - n * mult)   # FB labels are always in the past
    return 0.0


def parse_range(spec, default=(20.0, 75.0)):
    """'20-75' -> (20.0, 75.0); single number -> (n, n)."""
    if isinstance(spec, (int, float)):
        return float(spec), float(spec)
    s = str(spec or "").strip()
    if not s:
        return default
    parts = [p.strip() for p in re.split(r"[,\-–~]", s) if p.strip()]
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        return default
    if len(nums) == 1:
        return nums[0], nums[0]
    lo, hi = nums[0], nums[1]
    return (lo, hi) if lo <= hi else (hi, lo)


def human_ts(ts, tz="Asia/Taipei"):
    if not ts:
        return "-"
    try:
        return datetime.fromtimestamp(float(ts),
                                      ZoneInfo(tz)).strftime(
                                          "%Y-%m-%d %H:%M")
    except Exception:
        return datetime.fromtimestamp(float(ts)).strftime(
            "%Y-%m-%d %H:%M")


def day_str(ts=None, tz=""):
    """The calendar day an instant falls in, in the zone you name.

    Every "once per day" decision in fb2 goes through here. The configured
    `[tz]` and the machine's zone are not the same thing: the deployment model
    is copying the whole folder onto another box (a UTC VM is the usual case),
    and active hours plus the digest hour are already computed with the
    configured zone. If the daily caps rolled on the host clock instead, the
    operator's day and the tool's day would sit hours apart: the cap would
    refill in the middle of the send window, and `status`/`digest` would report
    counts for a different day than the pacer is spending them on.
    """
    ts = float(ts if ts is not None else time.time())
    try:
        return datetime.fromtimestamp(
            ts, ZoneInfo(tz) if tz else None).strftime("%Y-%m-%d")
    except Exception:                       # a bad [tz] string must not kill a round
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d")


def trunc(text, n=140):
    s = " ".join(str(text or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def one_line(text):
    """Newlines would break the NOTIFY| line protocol and JSONL rows."""
    return " | ".join(" ".join(str(text or "").split()).split("\n"))


def jread(text, default=None):
    try:
        return json.loads(text or "")
    except (TypeError, ValueError):
        return {} if default is None else default


def rnd_range(rng, spec, default=(20.0, 75.0)):
    lo, hi = parse_range(spec, default)
    return rng.uniform(lo, hi) if hi > lo else lo


def pick(rng, seq, default=None):
    return rng.choice(seq) if seq else default


def fmt_table(rows, headers=None):
    """Minimal fixed-width table for human CLI output (no rich dependency).
    Accepts a list of dicts (keys become the header) or of sequences."""
    if rows and isinstance(rows[0], dict):
        headers = list(headers or rows[0].keys())
        rows = [[r.get(h, "") for h in headers] for r in rows]
    rows = [[str(c) for c in r] for r in rows]
    if not rows:
        return ""
    headers = [str(h) for h in (headers or [""] * len(rows[0]))]
    ncol = max(len(r) for r in rows + [headers])
    widths = []
    for i in range(ncol):
        cell = [len(r[i]) if i < len(r) else 0 for r in rows]
        cell.append(len(headers[i]) if i < len(headers) else 0)
        widths.append(max(cell))
    out = []
    if any(headers):
        out.append("  ".join(headers[i].ljust(widths[i])
                             for i in range(ncol)).rstrip())
    for r in rows:
        out.append("  ".join((r[i] if i < len(r) else "").ljust(widths[i])
                             for i in range(ncol)).rstrip())
    return "\n".join(out)




def die(message, code=1):
    """Exit with one line of instruction, never a traceback: an operator (or
    an agent) reading a failure should get "what to do next", not a stack.
    Raises SystemExit, so callers must not assume it returns."""
    text = message if isinstance(message, str) else json.dumps(
        message, ensure_ascii=False, default=str)
    print(text, file=sys.stderr, flush=True)
    raise SystemExit(int(code))
