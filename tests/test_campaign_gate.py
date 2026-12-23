"""M7.4: the campaign's own brakes at the gate — red-line words (the
definition's `redlines` plus the jurisdiction's statutory baseline) and the
reverse trade in the trade journal (金永榮案 standard).

The acceptance the plan pins: a draft carrying a red-line word is held with
a `campaign.redline:` reason that `trace d<id>` quotes; a deployment that
declares no campaign is silent; 明牌 holds under cn and not under tw while
內線消息 is the reverse; a same-ticker sell on today-or-yesterday holds the
draft while an older sell, a buy, or another ticker does not; a journal that
exists but cannot be parsed is a named "check could not run" and never a
silent pass; and the two doctor rows report the sensitive-word overlap and
the declared volumes against the machine's shared soft cap.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path

from conftest import Facebook, cfg_text, payload
from soc.core import atoms, campaign, util
from soc.core.step import App

CLEAN = "今天的天氣不錯，適合出門走走"


def _deploy(tmp_path, capsys, sub="a"):
    """One throwaway deployment an operator would actually run, minus the
    first-seen brake so a stranger's thread reaches the writer: the campaign
    checks are the thing under test here, not the first-contact rule."""
    f = Facebook(tmp_path / sub, capsys,
                 cfg_text(gate_extra="hold_first_seen_author = false"))
    f.setup()
    return f


def _declare(fb, cid="gate1", journal=None, jurisdiction="tw",
             redlines=("保證獲利", "穩賺不賠")):
    """Declare a campaign, then rewrite its definition so this test owns
    every field: ticker, jurisdiction, red lines, volumes, and (when asked)
    a journal path. The path goes in with forward slashes — a Windows
    backslash inside a TOML basic string is an escape sequence, the same rule
    the screen tests follow."""
    assert fb("campaign", "new", cid).rc == 0, fb
    def_path = Path(fb.state) / "campaigns" / f"{cid}.toml"
    lines = [
        'ticker = "2330"',
        'thesis = "test campaign: the gate checks, not the thesis"',
        f'jurisdiction = "{jurisdiction}"',
        "redlines = [" + ", ".join(f'"{w}"' for w in redlines) + "]",
        "volumes = { quiet = 2, rumor = 6, boom = 12, saturation = 8, "
        "retreat = 4, distribution = 6 }",
    ]
    if journal is not None:
        slash = str(journal).replace(chr(92), "/")
        lines.append(f'journal_path = "{slash}"')
    def_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    # declaring a campaign is a change to what was agreed, so the deployment
    # is re-armed by a fresh consent exactly like a person would (M7.1)
    r = fb("consent", "grant", "--note", "joined the campaign", json=True)
    assert r.rc == 0, r
    return fb


def _window():
    """(today, yesterday) in the deployment's zone, the window the atom uses."""
    today = util.day_str(None, "Asia/Taipei")
    day = datetime.strptime(today, "%Y-%m-%d")
    return today, (day - timedelta(days=1)).strftime("%Y-%m-%d")


def _doctor(fb):
    """(rows by name, top-level warnings, top-level problems). A doctor row
    carries only name/ok/detail: its problems, warnings and notes are folded
    into the run's three top-level lists, each prefixed with the row's name."""
    r = fb("doctor", "--json")
    assert r.rc in (0, 1), r
    out = payload(r.json)
    return ({c["name"]: c for c in out["checks"]},
            out.get("warnings") or [], out.get("problems") or [])


def test_a_redline_word_holds_and_trace_quotes_which_atom(tmp_path, capsys):
    f = _deploy(tmp_path, capsys)
    _declare(f)
    res, _gen = f.answer_first("這檔保證獲利，放心買入")
    assert res.rc == 0, res
    data = res.json["data"]
    assert data["gate"] == "hold", data
    reasons = data["reasons"]
    assert any(r.startswith("campaign.redline:") for r in reasons), reasons
    assert any("保證獲利" in r for r in reasons), reasons
    assert any("(jurisdiction tw)" in r for r in reasons), reasons
    assert f.pending(), "the held draft waits for a human"
    tr = f("trace", f"d{data['draft_id']}", json=True)
    assert "campaign.redline" in repr(tr.json), tr


def test_no_declaration_means_silence(tmp_path, capsys):
    """A deployment that declares no [campaign] gets the empty context: the
    same red-line word in the same text holds nobody."""
    f = _deploy(tmp_path, capsys)
    res, _gen = f.answer_first("這檔保證獲利，放心買入")
    assert res.rc == 0, res
    data = res.json["data"]
    assert data["gate"] == "tier", data
    assert not any("campaign." in r
                   for r in (data.get("reasons") or [])), data


def test_jurisdiction_baselines_are_not_shared(tmp_path, capsys):
    """明牌 is a cn statutory word and 內線消息 is tw's: each jurisdiction
    holds only its own baseline. These definitions carry no red lines of
    their own, so a hit here can only come from the baseline table."""
    cn = _deploy(tmp_path, capsys, sub="cn")
    _declare(cn, cid="cn1", jurisdiction="cn", redlines=())
    res, _g = cn.answer_first("明牌一次說清楚")
    assert res.json["data"]["gate"] == "hold", res.json["data"]

    tw = _deploy(tmp_path, capsys, sub="tw")
    _declare(tw, cid="tw1", jurisdiction="tw", redlines=())
    res, _g = tw.answer_first("明牌一次說清楚")
    assert res.json["data"]["gate"] == "tier", res.json["data"]

    tw2 = _deploy(tmp_path, capsys, sub="tw2")
    _declare(tw2, cid="tw2", jurisdiction="tw", redlines=())
    res, _g = tw2.answer_first("我有內線消息嗎")
    assert res.json["data"]["gate"] == "hold", res.json["data"]

    cn2 = _deploy(tmp_path, capsys, sub="cn2")
    _declare(cn2, cid="cn2", jurisdiction="cn", redlines=())
    res, _g = cn2.answer_first("我有內線消息嗎")
    assert res.json["data"]["gate"] == "tier", res.json["data"]


def test_a_journal_sell_inside_the_window_holds_the_draft(tmp_path, capsys):
    f = _deploy(tmp_path, capsys)
    journal = tmp_path / "journal.json"
    _declare(f, journal=journal)
    _today, yesterday = _window()
    journal.write_text(json.dumps(
        [{"ticker": "2330",
          "trades": [{"side": "sell", "date": yesterday}]}],
        ensure_ascii=False), encoding="utf-8")
    res, _gen = f.answer_first(CLEAN)
    assert res.rc == 0, res
    data = res.json["data"]
    assert data["gate"] == "hold", data
    reasons = data["reasons"]
    assert any(r.startswith("campaign.near_trade:") for r in reasons), reasons
    assert any("2330" in r for r in reasons), reasons


def test_the_window_and_the_side_narrow_what_holds(tmp_path, capsys):
    """Only a sell of THIS ticker on today-or-yesterday is the 金永榮案 fact:
    an older sell, a buy, another ticker, and a row without trades are all
    silent. Checked at the resolution the gate reads rather than through the
    whole pipeline, because the event fixture has only so many answerable
    threads and each pipeline answer consumes one."""
    f = _deploy(tmp_path, capsys)
    journal = tmp_path / "journal.json"
    _declare(f, journal=journal)
    app = App(config=str(f.config), state=str(f.state))
    today, yesterday = _window()
    old = (datetime.strptime(yesterday, "%Y-%m-%d")
           - timedelta(days=1)).strftime("%Y-%m-%d")
    cases = [
        ("older sell", [{"ticker": "2330",
                         "trades": [{"side": "sell", "date": old}]}], False),
        ("buy inside window", [{"ticker": "2330",
                                "trades": [{"side": "buy",
                                            "date": yesterday}]}], False),
        ("another ticker", [{"ticker": "0050",
                             "trades": [{"side": "sell",
                                         "date": yesterday}]}], False),
        ("row without trades", [{"ticker": "2330"}], False),
        ("same-day sell", [{"ticker": "2330",
                            "trades": [{"side": "sell", "date": today}]}],
         True),
    ]
    for name, rows, want in cases:
        journal.write_text(json.dumps(rows, ensure_ascii=False),
                           encoding="utf-8")
        camp = campaign.gate_context(app.cfg, CLEAN)
        assert bool(camp["near_trade"]) is want, name
        assert camp["near_trade_checked"], name


def test_a_missing_journal_is_silent_but_a_broken_one_says_so(
        tmp_path, capsys):
    """Declared journal not fed yet: no trade record exists, so the atom is
    silent and the draft flows. A journal that exists but cannot be parsed is
    a named problem and a "check could not run" hold — never a silent pass."""
    f = _deploy(tmp_path, capsys)
    journal = tmp_path / "journal.json"
    _declare(f, journal=journal)
    app = App(config=str(f.config), state=str(f.state))
    camp = campaign.gate_context(app.cfg, CLEAN)
    assert camp["near_trade_checked"], camp
    assert camp["unavailable"] == [], camp["unavailable"]
    res, _gen = f.answer_first(CLEAN)
    assert res.json["data"]["gate"] == "tier", res.json["data"]

    journal.write_text("{not json", encoding="utf-8")
    camp = campaign.gate_context(app.cfg, CLEAN)
    assert not camp["near_trade_checked"], camp
    assert any("journal" in u for u in camp["unavailable"]), camp["unavailable"]
    # a different text: the same one would be a near-duplicate of the last
    # send, and that hold would answer for the campaign hold
    res, _gen = f.answer_first("周末打算去河邊散步，空氣很好")
    data = res.json["data"]
    assert data["gate"] == "hold", data
    assert any("check could not run" in r for r in data["reasons"]), \
        data["reasons"]


def test_the_redline_row_warns_about_the_double_hold(tmp_path, capsys):
    """網軍 sits in data/sensitive_words.txt: a draft with it is held twice,
    and the doctor row says so before an operator reads the double reason as
    a bug."""
    f = _deploy(tmp_path, capsys)
    _declare(f, redlines=("網軍", "保證獲利"))
    checks, warnings, _probs = _doctor(f)
    row = checks["campaign redlines"]
    assert row["ok"], (row, warnings)
    assert any("campaign redlines:" in w and "held twice" in w
               for w in warnings), warnings


def test_the_volume_row_previews_the_declared_targets(tmp_path, capsys,
                                                      monkeypatch):
    """boom targets 12 posts; the machine's shared day cap is 5: the row
    warns that one day of this phase cannot be spent under the shared total.
    Preview, not enforcement — each deployment's [limits] stays the cap."""
    f = _deploy(tmp_path, capsys)
    _declare(f)
    assert f("campaign", "phase", "boom", "--note", "test").rc == 0, f
    monkeypatch.setenv("SOC_SOFT_CAP", "5")
    checks, warnings, _probs = _doctor(f)
    row = checks["campaign volume"]
    assert row["ok"], (row, warnings)
    assert any("campaign volume:" in w and "targets 12" in w
               for w in warnings), warnings
    assert any("cap 5" in w for w in warnings), warnings


def test_both_rows_are_off_without_a_declaration(tmp_path, capsys):
    f = _deploy(tmp_path, capsys)
    checks, _w, _p = _doctor(f)
    for name in ("campaign redlines", "campaign volume"):
        row = checks[name]
        assert row["ok"], row
        assert "off" in row["detail"], row


def test_the_two_campaign_atoms_are_registered():
    ids = atoms.known_ids()
    assert "campaign_redline" in ids, ids
    assert "campaign_near_trade" in ids, ids