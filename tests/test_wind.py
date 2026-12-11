"""Stock-topic heat watch (`soc/core/wind.py`, branch feature/market-wind).

The feature's whole design bet is that the core counts and the brain judges.
What is nailed down here:

1. **Config is typed at load**: an unknown [wind] key, a duplicate
   [[wind.symbol]], or a "3" spelled as text fails while the file is read,
   not mid-scan.
2. **Matching is deterministic**: fullwidth digits and case folds; ASCII
   aliases need word boundaries so `202330` is not 2330; CJK aliases match
   as substrings (「開發金」 needs no boundary). No NLP — ever.
3. **ts=0 rows never get an invented day**: they count as unknown_ts and
   stay out of the daily buckets, the baseline, and every ratio.
4. **Rising is arithmetic with three independent guards** (absolute floor,
   multiple of baseline, >= 2 distinct authors) and a symbol with no
   history is reported honestly, never flagged.
5. **The wind order is a risk-shaped global ticket**: at most one open,
   refreshed by the next scan instead of stacked; answering records the
   judgement and changes nothing else (no draft, no action, no notify).
"""

import json
import time

import pytest

from conftest import cfg_text
from soc.core import config as cfg_mod
from soc.core import flow, wind
from soc.core.state import State
from soc.core.util import day_str

TZ = "Asia/Taipei"

WIND_TOML = '''
[wind]
enabled = true
refresh_every_s = 3600
lookback_days = 7
baseline_days = 28
min_events = 3
min_ratio = 2.0

[[wind.symbol]]
symbol = "2330"
aliases = ["台積電", "TSMC"]
'''


def _cfg(tmp_path, extra=WIND_TOML):
    p = tmp_path / "config.toml"
    p.write_text(cfg_text() + extra, encoding="utf-8")
    cfg = cfg_mod.load(config=str(p), state=str(tmp_path / "state"),
                       data=str(tmp_path / "data"))
    return cfg, State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)


def _ev(author, text, ts, kind="post"):
    tag = abs(hash(text + author + str(ts)))
    return {"kind": kind, "author": author, "text": text, "ts": ts,
            "url": f"https://example.com/{tag}",
            "external_id": f"x{tag}"}


# ------------------------------------------------------------------ config
def test_wind_defaults_are_off_and_typed(tmp_path):
    cfg, _st = _cfg(tmp_path, "")
    assert cfg.wind["enabled"] is False
    assert cfg.wind["symbol"] == []
    assert cfg.wind["min_ratio"] == 2.0


def test_unknown_wind_key_refused(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, "[wind]\nenables = true\n")


def test_string_number_refused(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, "[wind]\nenabled = true\nmin_events = \"3\"\n")


def test_duplicate_symbol_refused(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, '[[wind.symbol]]\nsymbol = "2330"\n'
                       '[[wind.symbol]]\nsymbol = "2330"\n')


def test_aliases_comma_string_splits(tmp_path):
    cfg, _st = _cfg(tmp_path, '[[wind.symbol]]\nsymbol = "2408"\n'
                              'aliases = "南亞科, nanya"\n')
    assert cfg.wind["symbol"][0]["aliases"] == ["南亞科", "nanya"]


def test_knobs_registry_knows_every_wind_key():
    from soc.core import knobs
    for key in cfg_mod.DEFAULT_WIND:
        assert knobs.current.__name__ == "current"
        assert key in knobs.allowed("wind"), f"[wind] {key} not allowed"


# ---------------------------------------------------------------- matching
def test_parse_symbols_folds_case_and_width():
    parsed = wind.parse_symbols(
        {"symbol": [{"symbol": "２３３０", "aliases": ["台積電", "TSMC"]}]})
    names = [n for n, _rx in parsed[0]["aliases"]]
    assert "2330" in names and "tsmc" in names and "台積電" in names


def test_ascii_alias_needs_boundaries():
    rows = [{"id": 1, "kind": "post", "author_norm": "a", "ts": 100,
             "container_id": None, "text": "今天買 2330 好嗎"},
            {"id": 2, "kind": "post", "author_norm": "b", "ts": 100,
             "container_id": None, "text": "單號 202330 不是股票"},
            {"id": 3, "kind": "post", "author_norm": "c", "ts": 100,
             "container_id": None, "text": "ＴＳＭＣ 全形也能中"}]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "2330",
                                              "aliases": ["tsmc"]}]})
    per = wind.scan_events(rows, symbols, TZ)
    hit_ids = []
    for d in per["2330"]["days"].values():
        hit_ids += d["sample_ids"]
    assert 2 not in hit_ids
    assert 1 in hit_ids and 3 in hit_ids


def test_cjk_alias_substring_matches():
    rows = [{"id": 9, "kind": "post", "author_norm": "a", "ts": 100,
             "container_id": None, "text": "開發金庫房租了"}]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "開發金",
                                              "aliases": []}]})
    per = wind.scan_events(rows, symbols, TZ)
    total = sum(d["events_n"] for d in per["開發金"]["days"].values())
    assert total == 1                       # CJK: plain substring, no boundary


def test_unknown_ts_counted_not_dated():
    rows = [{"id": 1, "kind": "post", "author_norm": "a", "ts": 0,
             "container_id": None, "text": "没有時間的 2330"}]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "2330"}]})
    per = wind.scan_events(rows, symbols, TZ)
    assert per["2330"]["days"] == {}
    assert per["2330"]["unknown_ts"] == 1


def test_comment_and_author_counts():
    now = time.time()
    rows = [
        {"id": 1, "kind": "post", "author_norm": "alice", "ts": now,
         "container_id": 1, "text": "買 2330"},
        {"id": 2, "kind": "comment", "author_norm": "bob", "ts": now,
         "container_id": 1, "text": "2330 我也"},
        {"id": 3, "kind": "comment", "author_norm": "bob", "ts": now,
         "container_id": 2, "text": "再談 tsmc"},
    ]
    symbols = wind.parse_symbols({"symbol": [{"symbol": "2330",
                                              "aliases": ["tsmc"]}]})
    per = wind.scan_events(rows, symbols, TZ)
    d = per["2330"]["days"][day_str(now, TZ)]
    assert d["events_n"] == 3
    assert d["comments_n"] == 2
    assert d["authors_n"] == 2
    assert d["containers_n"] == 2


# -------------------------------------------------------------------- heat
def test_no_history_never_flags():
    r = wind.heat_for("2330", {"events_n": 99, "comments_n": 0,
                               "authors_n": 9, "containers_n": 1,
                               "sample_ids": []}, [],
                      {"min_events": 3, "min_ratio": 2.0})
    assert r["no_baseline"] and not r["rising"]


def test_three_guards_and_zero_baseline():
    cfgw = {"min_events": 3, "min_ratio": 2.0}
    base = [0, 0, 0, 0]
    row = {"events_n": 3, "comments_n": 1, "authors_n": 2,
           "containers_n": 1, "sample_ids": []}
    assert wind.heat_for("2330", row, base, cfgw)["rising"]  # 3 >= 2*(0+1)
    one_author = dict(row, authors_n=1)
    assert not wind.heat_for("2330", one_author, base, cfgw)["rising"]
    too_few = dict(row, events_n=2)
    assert not wind.heat_for("2330", too_few, base, cfgw)["rising"]
    cold = {"events_n": 4, "comments_n": 0, "authors_n": 4,
            "containers_n": 1, "sample_ids": []}
    assert not wind.heat_for("2330", cold, [10] * 10, cfgw)["rising"]


# ------------------------------------------------------------------ scan
def test_scan_disabled_is_honest(tmp_path):
    cfg, st = _cfg(tmp_path, "")
    out = wind.scan_if_due(cfg, st, force=True)
    assert out == {"enabled": False, "scanned": False, "skipped": "off"}


def test_scan_no_symbols(tmp_path):
    cfg, st = _cfg(tmp_path, "[wind]\nenabled = true\n")
    out = wind.scan_if_due(cfg, st, force=True)
    assert out["skipped"] == "no [[wind.symbol]] configured"


def test_scan_paces_on_refresh_every_s(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    assert wind.scan_if_due(cfg, st, now=now, force=True)["scanned"]
    nxt = wind.scan_if_due(cfg, st, now=now + 60)
    assert nxt["skipped"] == "not due" and nxt["next_due_s"] > 0
    assert wind.scan_if_due(cfg, st, now=now + 3700)["scanned"]


def test_scan_rising_opens_one_refreshed_order(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    today = st.today_str(now)
    # twenty days of quiet history: one mention a day, never rising alone
    for back in range(1, 21):
        st.upsert_wind_obs("2330", wind._shift_day(today, -back),
                           events_n=1, comments_n=0, authors_n=1,
                           containers_n=1, samples=[], scanned_at=now)
    ids = []
    for author in ["alice", "bob", "carol", "dave"]:
        eid, _c = st.add_event(_ev(author, f"2330 討論 {author}", now - 30))
        ids.append(eid)
    out = wind.scan_if_due(cfg, st, now=now)
    assert out["scanned"] and out["rising"] == ["2330"]
    row = next(b for b in out["board"] if b["symbol"] == "2330")
    assert row["events_n"] == 4 and row["authors_n"] >= 2
    assert row["baseline_mean"] == 1.0 and row["ratio"] == 2.0
    assert set(row["samples"]) <= set(ids)
    open_orders = st.orders(kind="wind", status="open")
    assert len(open_orders) == 1
    # the ledger row exists for the dashboard and the next baseline
    led = st.wind_observations(symbol="2330", since_day=today,
                               until_day=today)
    assert len(led) == 1 and led[0]["events_n"] == 4
    # a second scan refreshes the SAME order, never stacks
    st.add_event(_ev("erin", "2330 又一家", now - 10))
    out2 = wind.scan_if_due(cfg, st, now=now + 3700)
    assert out2["order_created"] is False
    assert out2["order_id"] == open_orders[0]["id"]
    assert len(st.orders(kind="wind", status="open")) == 1


def _seed_quiet_history(st, now, back=20):
    """A symbol with NO history is honestly never flagged (that is its own
    test), so tests that want a rising board seed a quiet baseline."""
    today = st.today_str(now)
    for i in range(1, back + 1):
        st.upsert_wind_obs("2330", wind._shift_day(today, -i), events_n=1,
                           comments_n=0, authors_n=1, containers_n=1,
                           samples=[], scanned_at=now)


def test_answer_records_judgement_and_sends_nothing(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    _seed_quiet_history(st, now)
    for author in ["a1", "a2", "a3", "a4"]:
        st.add_event(_ev(author, "買進 2330 看多", now - 20))
    out = wind.scan_if_due(cfg, st, now=now)
    oid = out["order_id"]
    rc = flow.answer(st, cfg, None, oid, reason="同名誤入，多數在講小吃攤")
    assert rc.ok and rc.rc == 0
    order = st.order(oid)
    assert order["status"] == "done"
    assert "同名誤入" in order["result"]
    # nothing else moved: no draft, no queued action, no notification
    assert st.orders(status="open") == []
    assert st._all("SELECT * FROM drafts") == []
    assert st._all("SELECT * FROM notifications") == []


def test_answer_needs_reason(tmp_path):
    cfg, st = _cfg(tmp_path)
    now = time.time()
    _seed_quiet_history(st, now)
    for author in ["a1", "a2", "a3", "a4"]:
        st.add_event(_ev(author, "2330 升溫", now - 20))
    oid = wind.scan_if_due(cfg, st, now=now)["order_id"]
    rc = flow.answer(st, cfg, None, oid)
    assert not rc.ok and rc.rc == 1


# ------------------------------------------------------------- cli wiring
def test_wind_verb_exists_on_every_voice(live):
    # the live fixture's config leaves [wind] off: scan says so and exits 0
    for args in [("wind", "scan"), ("wind", "show"), ("wind", "list")]:
        r = live(*args, json=True)
        assert r.rc == 0, r
    # tasks --kind wind is a legal filter (ORDER_KINDS drives the choices)
    assert live("tasks", "--kind", "wind", json=True).rc == 0
