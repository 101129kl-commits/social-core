"""Stock-topic heat watch (the `wind` feature, branch feature/market-wind).

The outside brain talks about steering discussion; this module only counts
it. It re-reads the rows patrol has ALREADY stored (events.text), matches
them against the operator's declared `[[wind.symbol]]` list, aggregates
per symbol per day, and opens at most one `wind` work order when a symbol's
discussion rises against its own baseline. It never fetches, never sends,
never interprets a word: "is this heat real or is 統一 just talking about
convenience stores?" is a `wind` order question for the brain, not a
guess baked into the store. Same shape as State.author_stats — count, cite
sample event ids, let the reader judge.

Three contracts inherited on purpose:
  * briefing.py's scheduling: `scan_if_due` paces itself on
    [wind] refresh_every_s and a broken scan is a line in the round,
    never a failed round;
  * observe.open_risk_order's job ticket: one open `wind` order at a
    time, refreshed in place rather than stacked;
  * the honesty rule: a row with ts=0 has no day to sit in, so it is
    counted as `unknown_ts` and kept out of every daily bucket and the
    baseline — the scan never invents a clock it does not have.
"""

import json
import re
import time
from unicodedata import normalize

from . import flow
from .util import day_str

#: kv key holding the last scan stamp (one per deployment, like briefing's
#: per-source last_attempt — the schedule lives with the scanner, not the file).
KV_SCAN_KEY = "wind_last_scan_at"

_ASCII_RE = re.compile(r"^[\x00-\x7f]+$")


def normalize_text(text):
    """NFKC + lower: fullwidth digits (２３３０) meet their ASCII twins, and
    `TSMC` meets `tsmc`. CJK is untouched by either, so Chinese aliases match
    exactly as they appear."""
    return normalize("NFKC", str(text or "")).lower()


def _compile_alias(alias):
    """A symbol alias becomes one compiled matcher.

    ASCII aliases (a 4-digit code, `tsmc`, `2330.tw`) need boundaries or
    `202330` reports 2330 and a bare `2024` year reads like a ticker: look-
    arounds over [0-9a-z] give word edges without eating the neighbour. A
    CJK alias needs no boundary — the name IS the substring — and demanding
    one is how 「開發金」 silently matched nothing.
    """
    esc = re.escape(alias)
    if _ASCII_RE.match(alias):
        return re.compile(r"(?<![0-9a-z])" + esc + r"(?![0-9a-z])")
    return re.compile(esc)


def parse_symbols(wind_cfg):
    """`cfg.wind["symbol"]` rows -> [{symbol, aliases(normalized, compiled)}].

    The symbol itself is always an alias of itself; declared aliases ride
    along after NFKC+lower. Deterministic and dumb: no NLP, no entity
    spotting. Ambiguity is the brain's share of the work (the wind order).
    """
    out = []
    for row in wind_cfg.get("symbol") or []:
        sym = str(row.get("symbol") or "").strip()
        if not sym:
            continue
        names = [sym] + [str(a).strip() for a in (row.get("aliases") or [])]
        seen, matchers = set(), []
        for name in names:
            n = normalize_text(name)
            if n and n not in seen:
                seen.add(n)
                matchers.append((n, _compile_alias(n)))
        out.append({"symbol": sym, "aliases": matchers})
    return out


def _day_of(ts, tz):
    return day_str(float(ts), tz)


def scan_events(rows, symbols, tz, max_samples=3, now=None):
    """Pure count: stored event rows x declared symbols -> per symbol/day.

    rows are read-from-store dicts (id, kind, author_norm, text, ts,
    container_id); one row may feed several symbols but counts once per
    symbol per day. A row whose ts is 0 (the process layers' `ts_missing`
    case) joins `unknown_ts` instead of a day — counting it "today" would
    be inventing a date.
    """
    max_samples = max(1, int(max_samples or 3))
    per = {}
    for s in symbols:
        per[s["symbol"]] = {"days": {}, "unknown_ts": 0}
    for row in rows:
        text = normalize_text(row.get("text") or "")
        if not text:
            continue
        ts = float(row.get("ts") or 0)
        day = None
        if ts > 0:
            day = _day_of(ts, tz)
        is_comment = str(row.get("kind") or "") not in ("post", "")
        author = str(row.get("author_norm") or "") or "?"
        for s in symbols:
            if not any(rx.search(text) for _name, rx in s["aliases"]):
                continue
            agg = per[s["symbol"]]
            if day is None:
                agg["unknown_ts"] += 1
                continue
            d = agg["days"].get(day)
            if d is None:
                d = {"events_n": 0, "comments_n": 0, "authors": set(),
                     "containers": set(), "samples": [], "_last_ts": -1.0}
                agg["days"][day] = d
            d["events_n"] += 1
            if is_comment:
                d["comments_n"] += 1
            d["authors"].add(author)
            cid = row.get("container_id")
            if cid:
                d["containers"].add(cid)
            if len(d["samples"]) < max_samples or ts > d["_last_ts"]:
                pair = (float(ts), int(row.get("id") or 0))
                if pair[1] and pair not in [(float(t), int(i)) for t, i
                                            in d["samples"]]:
                    d["samples"].append(pair)
                    d["samples"].sort(key=lambda p: -p[0])
                    d["samples"] = d["samples"][:max_samples]
                    d["_last_ts"] = d["samples"][0][0]
    for agg in per.values():
        for d in agg["days"].values():
            d["authors_n"] = len(d["authors"])
            d["containers_n"] = len(d["containers"])
            d["sample_ids"] = [i for _t, i in d["samples"]]
            del d["authors"], d["containers"], d["samples"], d["_last_ts"]
    return per


def _shift_day(day, delta):
    from datetime import date, timedelta
    d = date.fromisoformat(str(day))
    return (d + timedelta(days=delta)).isoformat()


def heat_for(symbol, today_row, baseline_counts, wind_cfg):
    """One symbol's verdict, all numbers. Rising requires BOTH the absolute
    floor and the multiple of its own baseline (and at least two distinct
    authors — one person repeating themselves is not a topic). Baseline is
    the mean of stored daily counts BEFORE today; a symbol with no history
    is reported honestly, never flagged."""
    min_events = int(wind_cfg.get("min_events", 3) or 3)
    min_ratio = float(wind_cfg.get("min_ratio", 2.0) or 2.0)
    today_row = today_row or {"events_n": 0, "comments_n": 0, "authors_n": 0,
                              "containers_n": 0, "sample_ids": []}
    out = {"symbol": symbol, "events_n": int(today_row.get("events_n") or 0),
           "comments_n": int(today_row.get("comments_n") or 0),
           "authors_n": int(today_row.get("authors_n") or 0),
           "containers_n": int(today_row.get("containers_n") or 0),
           "samples": list(today_row.get("sample_ids") or []),
           "baseline_days": len(baseline_counts), "baseline_mean": None,
           "ratio": None, "rising": False, "no_baseline": False}
    if not baseline_counts:
        out["no_baseline"] = True
        return out
    mean = sum(baseline_counts) / float(len(baseline_counts))
    ratio = out["events_n"] / (mean + 1.0)   # +1 keeps a zero baseline sane
    out["baseline_mean"] = round(mean, 2)
    out["ratio"] = round(ratio, 2)
    out["rising"] = bool(out["events_n"] >= min_events
                         and ratio >= min_ratio
                         and out["authors_n"] >= 2)
    return out


def scan_if_due(cfg, st, now=None, force=False):
    """Round hook (briefing's pattern): scan at most every
    [wind] refresh_every_s, stamp the attempt BEFORE scanning, and swallow
    every failure into the returned dict — wind never fails a round."""
    wind_cfg = getattr(cfg, "wind", None) or {}
    if not wind_cfg.get("enabled", False):
        return {"enabled": False, "scanned": False, "skipped": "off"}
    now = float(now or time.time())
    every = float(wind_cfg.get("refresh_every_s", 3600.0) or 0.0)
    last = st.kv_float(KV_SCAN_KEY, 0.0)
    if not force and every > 0 and now - last < every:
        return {"enabled": True, "scanned": False, "skipped": "not due",
                "next_due_s": round(every - (now - last), 1)}
    st.kv_set(KV_SCAN_KEY, str(now))
    try:
        return _scan(cfg, st, wind_cfg, now)
    except Exception as e:            # the briefing contract, verbatim
        return {"enabled": True, "scanned": False,
                "error": f"{type(e).__name__}: {e}"[:300]}


def _scan(cfg, st, wind_cfg, now):
    symbols = parse_symbols(wind_cfg)
    if not symbols:
        return {"enabled": True, "scanned": False,
                "skipped": "no [[wind.symbol]] configured"}
    lookback = int(wind_cfg.get("lookback_days", 7) or 7)
    baseline_days = int(wind_cfg.get("baseline_days", 28) or 28)
    cut = now - lookback * 86400.0
    rows = st.wind_events(cut)
    today = st.today_str(now)
    per = scan_events(rows, symbols, st.tz,
                      int(wind_cfg.get("max_samples", 3) or 3))
    unknown_ts = sum(a["unknown_ts"] for a in per.values())
    for sym, agg in per.items():
        for day, d in agg["days"].items():
            st.upsert_wind_obs(
                sym, day, events_n=d["events_n"], comments_n=d["comments_n"],
                authors_n=d["authors_n"], containers_n=d["containers_n"],
                samples=d["sample_ids"], scanned_at=now)
    board = []
    for sym, agg in per.items():
        base_from = _shift_day(today, -baseline_days)
        base_until = _shift_day(today, -1)
        hist = [o["events_n"] for o in
                st.wind_observations(symbol=sym, since_day=base_from,
                                     until_day=base_until)
                if o["day"] != today]
        board.append(heat_for(sym, agg["days"].get(today), hist, wind_cfg))
    board.sort(key=lambda r: (not r["rising"], -r["events_n"], r["symbol"]))
    rising = [r for r in board if r["rising"]]
    out = {"enabled": True, "scanned": True, "day": today,
           "scanned_rows": len(rows), "unknown_ts": unknown_ts,
           "symbols_n": len(symbols), "rising": [r["symbol"] for r in rising],
           "board": board}
    if rising:
        oid, created = flow.open_wind(st, cfg, {
            "day": today, "scanned_rows": len(rows),
            "unknown_ts": unknown_ts,
            "note": ("熱度數字與樣本 event id 都在這裡；數字是工具算的，"
                     "「真話題還是同名誤入」是你的判斷。回答不會發送任何東西。"),
            "symbols": board})
        out["order_id"] = oid
        out["order_created"] = created
    return out
