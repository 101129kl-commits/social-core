"""Scheduled background briefings (`soc/core/briefing.py`).

The feature exists because a drafting model with no idea what day it is will
either write something generic or invent "today's news". What is asserted here
is the set of decisions that keep that from happening, not that RSS parses:

1. **A source that lies about being configured is refused at load.** A typo in
   `kind`, a URL without a scheme, a duplicate name — each is a `ConfigError`
   while the file is read, not a red `doctor` row weeks later.
2. **One failing source does not take the others down**, and its old items are
   kept until `ttl_s` (the prompt shows their age instead of pretending they
   are new).
3. **The prompt says what it is.** No URLs, no "you just saw", and when there
   is nothing fresh it tells the model not to invent anything.
4. **The payload can be audited.** `tasks --json` carries the same background
   the prompt used, so an operator can ask afterwards what the model was told.
5. **A round refreshes on schedule without a second process**, and `doctor`
   distinguishes off (green) from enabled-but-empty (red only after an attempt).
"""

import json

import pytest

from conftest import Facebook, cfg_text
from soc.core import briefing
from soc.core import config as cfg_mod
from soc.core.state import State

RSS = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>測試新聞</title>
<item>
  <title>颱風外圍環流接近</title>
  <link>https://example.com/news/a?utm_source=rss&amp;fbclid=x</link>
  <description>&lt;p&gt;北部山區留意&lt;b&gt;豪雨&lt;/b&gt;。&lt;/p&gt;</description>
  <pubDate>Tue, 01 Dec 2026 10:00:00 +0800</pubDate>
</item>
<item>
  <title>沒有日期的一則</title>
  <link>https://example.com/news/b</link>
  <description>只有摘要</description>
</item>
</channel></rss>
"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"><title>atom</title>
<entry><title>Atom 一則</title>
<link rel="alternate" href="https://example.com/atom/1"/>
<summary>摘要文字</summary>
<updated>2026-12-01T09:30:00+08:00</updated></entry>
</feed>
"""


def _cfg(tmp_path, extra):
    p = tmp_path / "config.toml"
    p.write_text(cfg_text() + extra, encoding="utf-8")
    cfg = cfg_mod.load(config=str(p), state=str(tmp_path / "state"),
                       data=str(tmp_path / "data"))
    return cfg, State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)


def _source(name="feed", kind="rss", **kw):
    lines = ["[[briefing.source]]", f"name = {json.dumps(name)}",
             f"kind = {json.dumps(kind)}"]
    for key, value in kw.items():
        lines.append(f"{key} = {json.dumps(str(value), ensure_ascii=False)}")
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ parsers
def test_rss_parses_items_and_strips_markup():
    items = briefing.parse_rss(RSS.encode("utf-8"))
    assert [i["title"] for i in items] == ["颱風外圍環流接近", "沒有日期的一則"]
    assert items[0]["summary"] == "北部山區留意豪雨。"
    assert items[0]["published_at"] > 0
    assert items[1]["published_at"] == 0
    assert briefing.norm_url(items[0]["url"]) == "https://example.com/news/a"


def test_atom_is_the_same_shape():
    items = briefing.parse_rss(ATOM.encode("utf-8"))
    assert len(items) == 1
    assert items[0]["title"] == "Atom 一則"
    assert items[0]["url"] == "https://example.com/atom/1"
    assert items[0]["published_at"] > 0


def test_rss_refuses_a_doctype():
    with pytest.raises(briefing.SourceError):
        briefing.parse_rss(b'<!DOCTYPE rss [<!ENTITY x "y">]><rss/>')


def test_json_uses_the_configured_dotted_paths():
    doc = {"result": {"rows": [
        {"headline": "一", "link": "https://example.com/1",
         "body": "摘要一", "when": 1764550000, "rank": "3"},
        {"headline": "二", "link": "https://example.com/2"}]}}
    source = {"items_path": "result.rows", "title_path": "headline",
              "url_path": "link", "summary_path": "body",
              "published_path": "when", "score_path": "rank"}
    items = briefing.parse_json(json.dumps(doc).encode(), source)
    assert [i["title"] for i in items] == ["一", "二"]
    assert items[0]["summary"] == "摘要一"
    assert items[0]["score"] == 3.0
    assert items[0]["published_at"] == 1764550000
    bare = briefing.parse_json(json.dumps([{"title": "三"}]).encode(), {})
    assert [i["title"] for i in bare] == ["三"], "a bare array is a list too"


def test_text_file_is_one_item_per_paragraph(tmp_path):
    p = tmp_path / "notes.md"
    p.write_text("# 這個月的社群話題\n\n大家在吵停車位。\n\n"
                 "# 另一個標題\n\n第二段說明。\n", encoding="utf-8")
    items = briefing.parse_file(p, {"format": "text"})
    assert [i["title"] for i in items] == ["這個月的社群話題", "另一個標題"]
    assert items[0]["summary"] == "大家在吵停車位。"


def test_a_new_heading_ends_a_title_only_section(tmp_path):
    p = tmp_path / "notes.md"
    p.write_text("# 只有標題\n\n# 下一個\n內容就在同一段。\n", encoding="utf-8")
    items = briefing.parse_file(p, {"format": "text"})
    assert [i["title"] for i in items] == ["只有標題", "下一個"]
    assert items[0]["summary"] == ""
    assert items[1]["summary"] == "內容就在同一段。"


# ------------------------------------------------------------------- config
def test_a_bad_source_is_refused_while_reading_the_file(tmp_path):
    bad = _source(url="example.com/no-scheme")
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, "[briefing]\nenabled = true\n" + bad)


def test_a_duplicate_source_name_is_refused(tmp_path):
    text = ("[briefing]\nenabled = true\n"
            + _source(url="https://example.com/a")
            + _source(url="https://example.com/b"))
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, text)


def test_a_typo_in_briefing_or_a_source_is_refused(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, "[briefing]\nrefresh_every = 60\n")
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, "[briefing]\nenabled = true\n"
                       + _source(kind="rsss", url="https://example.com/a"))


def test_a_string_where_a_number_belongs_is_refused(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, '[briefing]\nrefresh_every_s = "1800"\n')


def test_a_zero_timeout_is_refused_because_it_is_not_no_timeout(tmp_path):
    with pytest.raises(cfg_mod.ConfigError):
        _cfg(tmp_path, "[briefing]\ntimeout_s = 0\n")


def test_the_shipped_defaults_are_off_and_empty():
    """A fresh install must not make outbound requests because it installed."""
    from soc.core.config import DEFAULT_BRIEFING
    assert DEFAULT_BRIEFING["enabled"] is False


# ------------------------------------------------------------------ refresh
def test_refresh_survives_one_failing_source_and_keeps_the_other(tmp_path):
    calls = []

    def fetch(url, timeout_s, max_bytes):
        calls.append(url)
        if "broken" in url:
            raise briefing.SourceError("HTTP 503")
        return RSS.encode("utf-8")

    text = ("[briefing]\nenabled = true\nrefresh_every_s = 60\nttl_s = 3600\n"
            + _source(name="good", url="https://example.com/good")
            + _source(name="bad", url="https://example.com/broken"))
    cfg, st = _cfg(tmp_path, text)
    out = briefing.refresh(cfg, st, now=1000.0, fetch=fetch)
    assert out["refreshed"] == ["good"]
    assert out["errors"] and "bad" in out["errors"][0]
    assert out["new_items"] == 2
    assert sorted(calls) == ["https://example.com/broken",
                             "https://example.com/good"]
    assert out["next_due_s"] == pytest.approx(60.0)

    # the second call is paced: nothing is due yet, so no GET happens
    again = briefing.refresh(cfg, st, now=1010.0, fetch=fetch)
    assert again["refreshed"] == [] and len(calls) == 2
    # ...and the failure was remembered by name
    snap = briefing.snapshot(cfg, st, now=1010.0)
    by = {s["name"]: s for s in snap["sources"]}
    assert by["bad"]["last_error"].startswith("bad: HTTP 503")
    assert by["good"]["last_ok"] == 1000.0


def test_items_dedupe_and_old_items_leave_the_prompt(tmp_path):
    text = ("[briefing]\nenabled = true\nrefresh_every_s = 0\nttl_s = 100\n"
            + _source(url="https://example.com/good"))
    cfg, st = _cfg(tmp_path, text)

    def fetch(url, timeout_s, max_bytes):
        return RSS.encode("utf-8")

    briefing.refresh(cfg, st, now=1000.0, fetch=fetch)
    briefing.refresh(cfg, st, now=1001.0, fetch=fetch)
    snap = briefing.snapshot(cfg, st, now=1001.0)
    assert snap["fresh_items"] == 2, "a repeated item is one row, not a new one"
    assert len(briefing.select(cfg, st, now=1050.0)) == 2
    assert briefing.select(cfg, st, now=1200.0) == [], \
        "past ttl_s the prompt must not show stale items as current"


def test_an_undated_item_stays_while_the_feed_still_lists_it(tmp_path):
    undated = ("<?xml version='1.0' encoding='utf-8'?>"
               "<rss version='2.0'><channel><item><title>還在榜上</title>"
               "<link>https://example.com/u</link>"
               "<description></description></item></channel></rss>"
               ).encode("utf-8")
    text = ("[briefing]\nenabled = true\nrefresh_every_s = 0\nttl_s = 100\n"
            + _source(url="https://example.com/u"))
    cfg, st = _cfg(tmp_path, text)
    fetch = lambda u, t, m: undated
    briefing.refresh(cfg, st, now=1000.0, fetch=fetch)
    assert len(briefing.select(cfg, st, now=1050.0)) == 1
    assert briefing.select(cfg, st, now=1200.0) == [], \
        "a source that stops listing it lets it expire"
    briefing.refresh(cfg, st, now=1300.0, fetch=fetch)
    items = briefing.select(cfg, st, now=1301.0)
    assert len(items) == 1, "still listed means still current"
    assert items[0]["age_s"] < 5.0, "its age is the latest sighting"


# ------------------------------------------------------------------- prompt
def test_the_prompt_never_carries_urls_and_labels_its_own_age(tmp_path):
    text = ("[briefing]\nenabled = true\nrefresh_every_s = 0\nttl_s = 3600\n"
            "max_chars = 4000\n" + _source(url="https://example.com/good"))
    cfg, st = _cfg(tmp_path, text)
    briefing.refresh(cfg, st, now=1000.0,
                     fetch=lambda u, t, m: RSS.encode("utf-8"))
    block, used = briefing.for_prompt(cfg, st, now=1100.0)
    assert "颱風外圍環流接近" in block
    assert "example.com" not in block and "http" not in block
    assert "背景" in block and "不要說你" in block
    assert "分鐘前" in block
    assert len(used) == 2


def test_a_link_inside_a_summary_never_reaches_the_prompt(tmp_path):
    feed = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><item>
  <title>有連結的一則</title>
  <link>https://example.com/news/c</link>
  <description>詳見https://example.com/hidden的說明。</description>
</item></channel></rss>
"""
    text = ("[briefing]\nenabled = true\nrefresh_every_s = 0\nttl_s = 3600\n"
            "max_chars = 4000\n" + _source(url="https://example.com/good"))
    cfg, st = _cfg(tmp_path, text)
    briefing.refresh(cfg, st, now=1000.0,
                     fetch=lambda u, t, m: feed.encode("utf-8"))
    # the stored row keeps the link: `briefing show` is how a person audits it
    assert "example.com/hidden" in briefing.select(cfg, st, now=1000.0)[0][
        "summary"]
    block, _used = briefing.for_prompt(cfg, st, now=1000.0)
    assert "example.com" not in block and "http" not in block
    # CJK text often has no spaces around a link: dropping the URL must not
    # swallow the sentence that follows it
    assert "的說明" in block


def test_an_empty_briefing_tells_the_model_not_to_invent_anything(tmp_path):
    text = "[briefing]\nenabled = true\nrefresh_every_s = 0\n"
    cfg, st = _cfg(tmp_path, text + _source(url="https://example.com/x"))
    block, used = briefing.for_prompt(cfg, st, now=1000.0)
    assert used == []
    assert "不要編造" in block


def test_max_chars_is_a_hard_cap(tmp_path):
    text = ("[briefing]\nenabled = true\nrefresh_every_s = 0\nttl_s = 3600\n"
            "max_chars = 190\n" + _source(url="https://example.com/good"))
    cfg, st = _cfg(tmp_path, text)
    briefing.refresh(cfg, st, now=1000.0,
                     fetch=lambda u, t, m: RSS.encode("utf-8"))
    block, used = briefing.for_prompt(cfg, st, now=1100.0)
    assert len(block) <= 190
    assert len(used) == 1, "the second item would have broken the cap"


def test_the_registry_reads_briefing_values(tmp_path):
    """`config explain briefing.ttl_s` must print the file's number, not None.

    This is the "one list forgot itself" failure the repo keeps paying for:
    `current()` had a hand-maintained tuple of dict-shaped sections, and the
    new section was not in it.
    """
    from soc.core import knobs
    cfg, _st = _cfg(tmp_path, "[briefing]\nttl_s = 123\n")
    assert knobs.current(cfg, "briefing", "ttl_s") == 123.0
    assert knobs.describe("briefing", "ttl_s")["default"] == 21600.0


def test_a_configured_source_is_not_a_typo_and_config_set_refuses_it(tmp_path):
    """`source` is an array of tables, so it is legal but not a `config set` key.

    The first version added the section to the registry without the key, and
    every valid `[[briefing.source]]` was reported by `doctor` as an unknown
    key — a red row on a correct file, which is how people learn to ignore red.
    """
    from soc.core import knobs
    cfg, _st = _cfg(tmp_path, "[briefing]\nenabled = true\n"
                              + _source(name="feed",
                                        url="https://example.com/x"))
    assert not [p for p in cfg.problems() if "briefing" in p]
    assert knobs.current(cfg, "briefing", "source")[0]["name"] == "feed"
    with pytest.raises(ValueError):
        knobs.coerce(cfg, "briefing", "source", "feed")


def test_briefing_refresh_says_why_nothing_was_fetched(tmp_path, capsys):
    f = Facebook(tmp_path, capsys, cfg_text() + "[briefing]\nenabled = true\n")
    r = f("briefing", "refresh")
    assert r.rc == 0, r
    assert "no [[briefing.source]]" in r.out

    f2 = Facebook(tmp_path / "off", capsys,
                  cfg_text() + "[briefing]\nenabled = false\n")
    r2 = f2("briefing", "refresh")
    assert r2.rc == 0, r2
    assert "enabled = false" in r2.out
    assert "nothing was fetched" in r2.out


# ------------------------------------------------------------------- doctor
def test_doctor_is_green_when_off_and_red_only_after_a_failed_attempt(tmp_path):
    cfg, st = _cfg(tmp_path, "")
    row = briefing.doctor_row(cfg, st)
    assert row["ok"] and "off" in row["detail"]

    text = ("[briefing]\nenabled = true\nrefresh_every_s = 60\n"
            + _source(url="https://example.com/x"))
    cfg, st = _cfg(tmp_path, text)
    row = briefing.doctor_row(cfg, st)
    assert row["ok"] and "nothing collected yet" in row["detail"], \
        "a deployment that has not run its first round is not broken"

    # a successful fetch that returns nothing is a quiet feed, not a fault
    quiet = tmp_path / "quiet"
    quiet.mkdir()
    text = ("[briefing]\nenabled = true\nrefresh_every_s = 60\n"
            + _source(url="https://example.com/quiet"))
    cfg2, st2 = _cfg(quiet, text)
    briefing.refresh(cfg2, st2, now=1000.0,
                     fetch=lambda u, t, m: b"<rss version='2.0'><channel/>"
                                           b"</rss>")
    row2 = briefing.doctor_row(cfg2, st2, now=1001.0)
    assert row2["ok"] and "no item is inside ttl_s" in row2["detail"], row2

    briefing.refresh(cfg, st, now=1000.0,
                     fetch=lambda u, t, m: (_ for _ in ()).throw(
                         briefing.SourceError("HTTP 500")))
    row = briefing.doctor_row(cfg, st, now=1001.0)
    assert not row["ok"] and any("HTTP 500" in p for p in row["problems"])


# ------------------------------------------------------------------ the wire
def test_a_round_refreshes_and_the_gen_payload_carries_the_same_block(
        tmp_path, capsys):
    notes = tmp_path / "notes.md"
    notes.write_text("# 停車位 https://example.com/x\n\n大家都在討論週末的停車位。\n",
                     encoding="utf-8")
    text = cfg_text(gate_extra="hold_first_seen_author = false") + (
        "[briefing]\nenabled = true\nrefresh_every_s = 3600\nttl_s = 3600\n"
        + _source(name="notes", kind="file", path=str(notes), format="text"))
    f = Facebook(tmp_path, capsys, text)
    f.setup()
    r = f.round()
    assert r.rc == 0, r
    assert r.json["briefing"]["refreshed"] == ["notes"], r.json["briefing"]
    triage = next(t for t in f.tasks() if t["order_kind"] == "triage"
                  and t["author"] == "陳小美")
    a = f.answer(triage["order_id"], verdict="ai_auto",
                 reason="a plain question")
    assert a.rc == 0, a
    gen = f("tasks", "--kind", "gen", json=True).json["tasks"][0]
    assert "停車位" in gen["prompt"]
    assert gen["briefing"].startswith("## 即時背景")
    assert gen["briefing"] in gen["prompt"]
    assert "example.com" not in gen["prompt"]
    assert "example.com" not in gen["briefing"]
    assert "example.com" not in gen["briefing_items"][0]["title"]
    assert [i["source"] for i in gen["briefing_items"]] == ["notes"]
    # the human `tasks` view prints the prompt, so the block is visible there too
    assert "停車位" in f("tasks", "--kind", "gen").out

    # a later round inside refresh_every_s does not fetch again
    r2 = f.round()
    assert r2.json["briefing"]["refreshed"] == []
    assert r2.json["briefing"]["items"] == 1

    # the flag skips collection without hiding what was already collected
    r3 = f("step", "--no-briefing", json=True)
    assert r3.json["briefing"]["skipped"] == ["--no-briefing"]
    assert "停車位" in next(t for t in f.tasks("gen"))["prompt"]
