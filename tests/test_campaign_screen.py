"""M7.0: the deterministic screener over the declared price/volume journal."""

import json
from pathlib import Path

from conftest import payload

"""M7.0: the deterministic screener over the declared price/volume journal.

No model, only thresholds and ranking (PLAN-army §4): four hard bands
(float, turnover, price, baseline) gate every row, and the survivors get
two scores in [0, 1] — `easy_move` (float scarcity, CEPR 2018's 4-6x) and
`quiet` (discussion-baseline scarcity, the Korea SG case's low-attention
pick). `leverage` is the product, and the ranking is by it. The thresholds
live in the campaign definition's [screen] table, and `campaign show`
prints them.
"""

import json
from pathlib import Path

from conftest import payload


def _declare(fb, journal, rows):
    """A campaign whose journal_path points at the fixture file, plus the
    journal itself. The path goes into the TOML with forward slashes: a
    Windows backslash path in a TOML basic string is an escape sequence."""
    assert fb("init").rc == 0, fb
    assert fb("campaign", "new", "screen1").rc == 0, fb
    def_path = Path(fb.state) / "campaigns" / "screen1.toml"
    text = def_path.read_text(encoding="utf-8")
    assert 'journal_path = "state/trades.json"' in text, text
    slash = str(journal).replace(chr(92), "/")
    text = text.replace('journal_path = "state/trades.json"',
                        f'journal_path = "{slash}"')
    def_path.write_text(text, encoding="utf-8")
    Path(journal).write_text(json.dumps(rows, ensure_ascii=False),
                             encoding="utf-8")
    return fb


def test_screen_ranks_candidates_by_leverage(fb, tmp_path):
    """The acceptance: the fixture journal produces a ranked candidate
    list. Scores are hand-computed here — the screen must not drift from
    the arithmetic the evidence asked for."""
    journal = tmp_path / "trades.json"
    rows = [
        # the most float-scarce name is ALSO the loudest: leverage 0
        {"ticker": "AAA", "name": "loud", "price": 20, "float_ratio": 0.10,
         "avg_turnover": 80_000_000, "baseline_posts_day": 100},
        {"ticker": "BBB", "name": "mid", "price": 50, "float_ratio": 0.20,
         "avg_turnover": 60_000_000, "baseline_posts_day": 40},
        # scarce float AND quiet baseline: the pick
        {"ticker": "CCC", "name": "pick", "price": 10, "float_ratio": 0.07,
         "avg_turnover": 90_000_000, "baseline_posts_day": 60},
    ]
    _declare(fb, journal, rows)
    r = fb("campaign", "screen", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    assert out["problem"] == "", out
    cands = out["candidates"]
    assert [c["ticker"] for c in cands] == ["CCC", "BBB", "AAA"], cands
    # template defaults: float band [0.05, 0.30]; quiet ceiling = the
    # snapshot's own max baseline (100) because max_baseline = 0
    ccc, bbb, aaa = cands
    assert ccc["easy_move"] == 0.92 and ccc["quiet"] == 0.5, ccc
    assert ccc["leverage"] == 0.46, ccc
    assert bbb["easy_move"] == 0.4 and bbb["quiet"] == 0.75, bbb
    assert bbb["leverage"] == 0.3, bbb
    assert aaa["easy_move"] == 0.8 and aaa["quiet"] == 0.0, aaa
    assert aaa["leverage"] == 0.0, aaa
    assert out["thresholds"]["min_float"] == 0.05, out["thresholds"]


def test_screen_gates_exclude_and_name_why(fb, tmp_path):
    """A row outside any band is excluded with the dimension named — a
    human sees what the screen threw away and why."""
    journal = tmp_path / "trades.json"
    good = {"ticker": "OK", "price": 20, "float_ratio": 0.10,
            "avg_turnover": 80_000_000, "baseline_posts_day": 50}
    rows = [
        dict(good, ticker="HIGHFLOAT", float_ratio=0.50),
        dict(good, ticker="THIN", avg_turnover=10_000_000),
        dict(good, ticker="CHEAP", price=2),
        dict(good, ticker="DEAD", baseline_posts_day=5),
        good,
    ]
    _declare(fb, journal, rows)
    r = fb("campaign", "screen", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    assert [c["ticker"] for c in out["candidates"]] == ["OK"], out
    why = {s["ticker"]: s["why"] for s in out["skipped"]}
    assert "float 0.500 outside" in why["HIGHFLOAT"], why
    assert "turnover 10000000 below floor" in why["THIN"], why
    assert "price 2.00 outside" in why["CHEAP"], why
    assert "baseline 5 below floor 20" in why["DEAD"], why


def test_screen_names_a_missing_or_broken_journal(fb, tmp_path):
    """The question is still answered when the input is not there: rc 0
    with the problem named, never a silent empty list."""
    assert fb("init").rc == 0, fb
    assert fb("campaign", "new", "screen1").rc == 0, fb
    def_path = Path(fb.state) / "campaigns" / "screen1.toml"
    text = def_path.read_text(encoding="utf-8")
    slash = str(tmp_path / "nope.json").replace(chr(92), "/")
    text = text.replace('journal_path = "state/trades.json"',
                        f'journal_path = "{slash}"')
    def_path.write_text(text, encoding="utf-8")
    r = fb("campaign", "screen", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    assert "does not exist" in out["problem"], out
    assert out["candidates"] == [], out
    # now a file that is not JSON at all
    journal = tmp_path / "broken.json"
    journal.write_text("{not json", encoding="utf-8")
    broken = slash.replace("nope", "broken")
    def_path.write_text(text.replace(slash, broken), encoding="utf-8")
    r = fb("campaign", "screen", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    assert "not valid JSON" in out["problem"], out


def test_screen_skips_rows_that_lack_the_numbers(fb, tmp_path):
    """A row missing one of the required numbers is skipped with the field
    named — the screen never guesses a value."""
    journal = tmp_path / "trades.json"
    good = {"ticker": "OK", "price": 20, "float_ratio": 0.10,
            "avg_turnover": 80_000_000, "baseline_posts_day": 50}
    no_price = dict(good, ticker="NOPRICE")
    del no_price["price"]
    _declare(fb, journal, [no_price, "not a table", {"name": "no ticker"}])
    r = fb("campaign", "screen", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    assert out["candidates"] == [], out
    why = {s["ticker"]: s["why"] for s in out["skipped"]}
    assert why["NOPRICE"] == "price missing or not a number", why
    assert any(w == "row is not a table" for w in why.values()), why
    assert any(w == "no ticker" for w in why.values()), why


def test_screen_needs_a_declared_campaign(fb):
    assert fb("init").rc == 0, fb
    r = fb("campaign", "screen", json=True)
    assert r.rc == 1, r
    assert "declares no campaign" in (r.out + r.err), r


def test_show_prints_the_screen_thresholds(fb, tmp_path):
    """M7.0 acceptance: the thresholds live in the definition, and
    `campaign show` prints them — a human can read what the screen will
    apply without opening the file. The machine reads the payload's
    `screen_thresholds`; the person reads the rendered line."""
    journal = tmp_path / "trades.json"
    _declare(fb, journal, [])
    r = fb("campaign", "show", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    th = out["screen_thresholds"]
    assert th["min_float"] == 0.05 and th["max_float"] == 0.30, th
    assert th["min_turnover"] == 50_000_000.0, th
    assert th["min_price"] == 5.0 and th["max_price"] == 300.0, th
    assert th["min_baseline"] == 20.0, th
    # the human rendering: same numbers, in the verb's own words
    human = fb("campaign", "show")
    assert human.rc == 0, human
    assert "float [0.050, 0.300]" in human.out, human.out
    assert "baseline >= 20" in human.out, human.out


def test_quiet_band_collapses_when_nothing_sits_above_the_floor(fb, tmp_path):
    """When every candidate's baseline sits exactly on the audience floor,
    the quiet ceiling collapses onto the floor: there is no contrast to
    rank on, so quiet scores 1.0 for everyone and the ranking is carried
    by easy_move alone. No zero-division, no silent 0."""
    journal = tmp_path / "trades.json"
    _declare(fb, journal, [
        {"ticker": "FLOOR-HI", "price": 20, "float_ratio": 0.07,
         "avg_turnover": 80_000_000, "baseline_posts_day": 20},
        {"ticker": "FLOOR-LO", "price": 20, "float_ratio": 0.20,
         "avg_turnover": 80_000_000, "baseline_posts_day": 20},
    ])
    r = fb("campaign", "screen", json=True)
    assert r.rc == 0, r
    out = payload(r.json)
    cands = out["candidates"]
    # both quiet 1.0; order is by easy_move (scarcer float first)
    assert [c["ticker"] for c in cands] == ["FLOOR-HI", "FLOOR-LO"], cands
    assert all(c["quiet"] == 1.0 for c in cands), cands
    hi, lo = cands
    assert hi["easy_move"] == 0.92 and hi["leverage"] == 0.92, hi
    assert lo["easy_move"] == 0.4 and lo["leverage"] == 0.4, lo