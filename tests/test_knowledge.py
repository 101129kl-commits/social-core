"""`knowledge`: durable tagged notes, and the two rules that keep them bounded.

The store is the half of the picture `briefing` leaves out: briefing is
background that expires, knowledge is what someone decided to keep. These
checks pin the rules a caller depends on - a URL is one claim, a superseded row
is hidden but not gone, and `forget` never runs with no selector.
"""
from soc.core import knowledge
from soc.core.state import State


def add(fb, *args, **kw):
    r = fb("knowledge", "add", *args, **kw)
    assert r.rc == 0, r
    return r


def notes(fb, *args, **kw):
    r = fb("knowledge", "list", *args, json=True, **kw)
    assert r.rc == 0, r
    return r.json["rows"]


def test_a_note_is_added_and_listed(fb):
    add(fb, "--title", "群組版規很嚴", "--tag", "rule", "--topic", "groups/1")
    rows = notes(fb)
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == "群組版規很嚴"
    assert row["tag"] == "rule" and row["topic"] == "groups/1"


def test_a_url_is_one_claim_updated_not_two_rows(fb):
    """The same page seen twice must not become two notes: the second sighting
    fills the summary the first one lacked."""
    add(fb, "--title", "價格表", "--url", "https://example.com/prices")
    add(fb, "--title", "價格表", "--url", "https://example.com/prices",
        "--summary", "基本方案 300 元")
    rows = notes(fb)
    assert len(rows) == 1, rows
    assert rows[0]["summary"] == "基本方案 300 元"
    assert rows[0]["title"] == "價格表", "the later sighting does not rename it"


def test_list_narrows_by_tag_and_topic(fb):
    add(fb, "--title", "A", "--tag", "rule", "--topic", "t1")
    add(fb, "--title", "B", "--tag", "person", "--topic", "t1")
    add(fb, "--title", "C", "--tag", "rule", "--topic", "t2")
    assert [r["title"] for r in notes(fb, "--tag", "rule")] == ["C", "A"]
    assert [r["title"] for r in notes(fb, "--topic", "t1")] == ["B", "A"]
    assert len(notes(fb)) == 3


def test_a_superseded_row_is_hidden_unless_asked(fb):
    add(fb, "--title", "同一件事", "--tag", "rule")
    add(fb, "--title", "同一件事。", "--tag", "rule")     # punctuation only differs
    r = fb("knowledge", "compact", json=True)
    assert r.rc == 0 and r.json["merged"] == 1, r
    assert len(notes(fb)) == 1
    assert len(notes(fb, "--all")) == 2


def test_compact_dry_run_changes_nothing(fb):
    add(fb, "--title", "dup", "--tag", "x")
    add(fb, "--title", "dup", "--tag", "x")
    r = fb("knowledge", "compact", "--dry-run", json=True)
    assert r.rc == 0 and r.json["merged"] == 1, r
    assert len(notes(fb, "--all")) == 2, "the dry run wrote after all"


def test_forget_needs_a_selector(fb):
    add(fb, "--title", "keep me")
    r = fb("knowledge", "forget")
    assert r.rc != 0, r
    assert len(notes(fb)) == 1


def test_forget_by_tag_deletes_only_that_tag(fb):
    add(fb, "--title", "A", "--tag", "tmp")
    add(fb, "--title", "B", "--tag", "tmp")
    add(fb, "--title", "C", "--tag", "keep")
    r = fb("knowledge", "forget", "--tag", "tmp", json=True)
    assert r.rc == 0 and r.json["forgotten"] == 2, r
    assert [x["title"] for x in notes(fb)] == ["C"]


def test_tag_changes_classification(fb):
    add(fb, "--title", "moved", "--tag", "old")
    kid = notes(fb)[0]["id"]
    r = fb("knowledge", "tag", str(kid), "new")
    assert r.rc == 0, r
    assert [x["title"] for x in notes(fb, "--tag", "new")] == ["moved"]
    assert notes(fb, "--tag", "old") == []


def test_show_names_the_row_and_an_unknown_id_is_refused(fb):
    add(fb, "--title", "one", "--summary", "the long story")
    kid = notes(fb)[0]["id"]
    r = fb("knowledge", "show", str(kid), json=True)
    assert r.rc == 0 and r.json["summary"] == "the long story"
    assert fb("knowledge", "show", "9999").rc != 0


def test_a_note_needs_a_title_or_a_url(fb):
    r = fb("knowledge", "add", "--summary", "no anchor")
    assert r.rc != 0, r


def test_compaction_can_drop_superseded_history_older_than_a_window(fb):
    """Age is the only thing `compact --older-than-days` may delete on, and it
    never touches a live row."""
    st = State(fb.state / "facebook.db")
    old = knowledge.add(st, title="old claim", tag="t", now=1000.0)
    new = knowledge.add(st, title="old claim", tag="t", now=2000.0)
    live = knowledge.add(st, title="still live", tag="t", now=1000.0)
    out = knowledge.compact(st, older_than_days=1, now=2000.0 + 2 * 86400)
    assert out["merged"] == 1 and out["pruned"] == 1, out
    left = {r["id"] for r in knowledge.rows(st, include_superseded=True)}
    assert old["id"] not in left, "the superseded row was inside the window"
    assert {new["id"], live["id"]} <= left
