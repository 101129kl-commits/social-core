"""The engine's own capture of the platform timestamp (`sites/facebook.py:read_post_ts`).

Everything here is offline — no Playwright import beyond the engine module
itself, no Chromium, no network. The DOM is fed as the dicts the page reads
would have returned (`JS_CARD` / `JS_VIEW_TS` shapes), because a second browser
would load the real PRIMARY account while its 33-hour measurement window runs
from another tree. What is under test is therefore the *plumbing*: which source
wins, what `post.meta` ends up holding, and that a stamp the engine could not
read produces no `ts` at all, so `CONTRACT-v0.md` §1 keeps refusing honestly.

The last check is the one that keeps the change honest in *request* terms: it
compares the live engine file against the pre-change copy in `_bak_T3c` with an
AST walk (the method of `audit_counters_patch.py`) and demands that the only
added browser call is the one DOM read of an element that is already on the
page — no new load, scroll, click, hover, pause or cap.
"""

import ast
import collections
import io
import json
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import pytest

from soc.platforms.facebook.read.scraper import db_writer
from soc.platforms.facebook.read.scraper.collect import options
from soc.platforms.facebook.read.scraper.models import Post
from soc.platforms.facebook.read.scraper.sites.facebook import (
    JS_CARD, JS_VIEW_TS, URL_TS_RE, FacebookEngine, _ts_from_text, _ts_from_url)

ROOT = Path(__file__).resolve().parents[1]
REL_PATH = Path("soc") / "platforms" / "facebook" / "read" / "scraper" / "sites" / "facebook.py"
PRISTINE = ROOT / "_bak_T3c" / REL_PATH

#: A fixed crawl clock (in the past on this box), so an anchored countdown is a
#: number a check can pin. The machine's own clock must not decide the answer.
NOW = 1780000000.0
PERMA = "https://www.facebook.com/groups/1487/posts/pfbid1/"


def iso(ts):
    """The `<time datetime="…">` spelling of an instant, i.e. what the DOM gives."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _post(url=PERMA, **kw):
    """One engine `Post` as `extract()` builds it (empty `meta` until captured)."""
    return Post("pfbid1", url, "card text", "Alice", "1487", "G", ["t"], [], **kw)


@pytest.fixture
def eng(tmp_path):
    """A real engine object with no browser: `SiteEngine.__init__` only looks at
    the out dir, and the capture path touches Playwright not at all."""
    out = tmp_path / "scrape"
    out.mkdir(parents=True, exist_ok=True)
    return FacebookEngine(options(), out)


class FakeRead:
    """The only thing `read_view_ts` / `read_comments` do with an element: read
    it once. Records the reads so a check can count them."""

    def __init__(self, result):
        self.result, self.reads = result, []

    def evaluate(self, js, arg=None):
        self.reads.append(js)
        return self.result


class FakePage:
    def __init__(self, url):
        self.url = url


# --------------------------------------------------------------- trust order
def test_an_absolute_datetime_attribute_beats_the_relative_label(eng):
    """§1 wants the platform's own absolute stamp. When the card carries both a
    `<time datetime>` and a countdown, the countdown must lose: it is hours of
    clock error, whereas the attribute is the stamp."""
    post = _post()
    assert eng.read_post_ts(post, {"dt": iso(NOW - 6 * 3600), "tl": ["3 小時前"]},
                            now=NOW) is True
    assert post.meta["ts"] == pytest.approx(NOW - 6 * 3600)
    assert post.meta["ts_source"] == "platform_absolute"
    assert post.meta["time_label"] == iso(NOW - 6 * 3600)


def test_an_epoch_millisecond_attribute_is_still_absolute(eng):
    """`data-timestamp` style epochs come in seconds or milliseconds; `parse_ts`
    reads seconds only, so the ms spelling must be converted, not refused."""
    post = _post()
    assert eng.read_post_ts(post, {"dt": f"{int(NOW - 3600)}000"}, now=NOW) is True
    assert post.meta["ts"] == pytest.approx(NOW - 3600)
    assert post.meta["ts_source"] == "platform_absolute"


def test_a_relative_label_is_anchored_to_the_crawl_clock(eng):
    """A countdown is the platform's own stamp, expressed against the moment of
    the crawl — which is why it may be stored and the crawl time may not: the
    gap it records is the label ("3 小時前"), not zero."""
    post = _post()
    assert eng.read_post_ts(post, {"tl": ["3 小時前"]}, now=NOW) is True
    assert post.meta["ts"] == pytest.approx(NOW - 3 * 3600)
    assert post.meta["ts_source"] == "platform_relative"
    assert post.meta["time_label"] == "3 小時前"


def test_the_default_anchor_is_the_clock_at_capture_time(eng):
    """No `now` argument: the crawl clock at the moment of the read is the
    anchor, exactly as a live run has it."""
    post = _post()
    eng.read_post_ts(post, {"tl": ["2 小時前"]})
    assert post.meta["ts"] == pytest.approx(time.time() - 2 * 3600, abs=5)
    assert post.meta["ts_source"] == "platform_relative"


def test_a_permalink_story_ts_param_is_an_absolute_stamp(eng):
    """The permalink hover already carried `story_ts`: an absolute stamp needs no
    clock at all, and it outranks the card's countdown."""
    post = _post()
    href = f"{PERMA}?story_ts={int(NOW - 2 * 3600)}"
    assert eng.read_post_ts(post, {"tl": ["2 小時前"]}, hrefs=[href], now=NOW) is True
    assert post.meta["ts"] == pytest.approx(NOW - 2 * 3600)
    assert post.meta["ts_source"] == "url_absolute"
    assert post.meta["time_label"] == f"story_ts={int(NOW - 2 * 3600)}"


def test_a_time_param_on_the_stored_permalink_counts_too(eng):
    """The share/permalink URL the engine keeps can itself carry `utime`; the
    writer's URL pass would find it, so the engine must not lose the fact."""
    post = _post(url=f"{PERMA}?utime={int(NOW - 86400)}")
    assert eng.read_post_ts(post, {}, now=NOW) is True
    assert post.meta["ts_source"] == "url_absolute"
    assert post.meta["ts"] == pytest.approx(NOW - 86400)


def test_a_bare_t_param_is_not_taken_for_a_stamp(eng):
    """A search URL's `?t=` is not a date. The engine deliberately reads less
    than the writer's `t` fallback rather than invent an absolute stamp."""
    post = _post()
    href = "https://www.facebook.com/search/top?q=%E9%8C%84?t=123456789"
    assert eng.read_post_ts(post, {"tl": ["5 分鐘前"]}, hrefs=[href], now=NOW) is True
    assert post.meta["ts_source"] == "platform_relative"
    assert post.meta["ts"] == pytest.approx(NOW - 300)


def test_an_absolute_date_label_is_read_as_absolute(eng):
    """Some views put a calendar date where the countdown usually is. Same text,
    two readings: a date is a stamp, a countdown is an elapsed-time guess."""
    assert _ts_from_text("2024年11月5日", now=NOW)[1] == "platform_absolute"
    assert _ts_from_text("3 小時前", now=NOW)[1] == "platform_relative"


# ------------------------------------------------------------ refuse, not repair
def test_a_stamp_nothing_can_parse_produces_no_ts(eng):
    """The law: no resolvable stamp means no `meta.ts` — not the crawl clock, not
    a zero. Only the label the engine could not read is kept, so the writer's
    refusal can say what it was looking at."""
    post = _post(content="the full body", depth_done=2)
    assert eng.read_post_ts(post, {"tl": ["下午 不明時間"]}, now=NOW) is False
    assert "ts" not in post.meta and "ts_source" not in post.meta
    assert post.meta["time_label"] == "下午 不明時間"
    kept, rejected = db_writer.build_rows([asdict(post)], collected_at=NOW)
    assert kept == [] and len(rejected) == 1
    assert rejected[0]["reason"] == db_writer.REASON_NO_TS
    assert rejected[0]["label"] == "下午 不明時間"


def test_an_empty_read_produces_no_ts_and_no_invention(eng):
    """A card that exposed nothing at all: `post.meta` stays empty, and the row
    is refused by §1 for the reason it should be."""
    post = _post(content="body", depth_done=2)
    assert eng.read_post_ts(post, {}, now=NOW) is False
    assert post.meta == {}
    kept, rejected = db_writer.build_rows([asdict(post)], collected_at=NOW)
    assert len(kept) == 0 and rejected[0]["reason"] == db_writer.REASON_NO_TS


def test_a_future_or_absurd_stamp_is_refused_rather_than_stored(eng):
    """A 16-digit id divided by 1000 lands on a plausible year, and a card read
    can hand one over. Anything past the crawl clock is a counter, not a date."""
    post = _post()
    assert eng.read_post_ts(post, {"dt": "1503851898446646"}, now=NOW) is False
    assert "ts" not in post.meta
    assert _ts_from_text("2099-01-01T00:00:00Z", now=NOW) == (0.0, "")


# ------------------------------------------------ the post view upgrades it
def test_the_view_stamp_upgrades_a_countdown_and_is_never_downgraded(eng):
    """The card only said "3 小時前"; the post page has a real `datetime`. The
    deeper sighting wins, and a later shallower one must not blur it — the same
    direction the writer's `ts_rank` gate enforces across runs."""
    post = _post()
    eng.read_post_ts(post, {"tl": ["3 小時前"]}, now=NOW)
    first = post.meta["ts"]
    assert eng.read_post_ts(post, {"dt": iso(NOW - 86400)}, now=NOW) is True
    assert post.meta["ts"] == pytest.approx(NOW - 86400)
    assert post.meta["ts_source"] == "platform_absolute"
    eng.read_post_ts(post, {"tl": ["1 小時前"]}, now=NOW)      # a weaker sighting later
    assert post.meta["ts"] == pytest.approx(NOW - 86400)
    assert post.meta["ts_source"] == "platform_absolute"
    assert post.meta["ts"] != pytest.approx(first)


def test_the_view_read_is_one_dom_read_of_the_open_page(eng):
    """Entering a post must not add a load, a scroll or a click: the stamp comes
    from the elements the view already rendered, in one read."""
    post = _post()
    root, page = FakeRead({"tl": ["3 小時前"]}), FakePage("https://www.facebook.com/posts/pfbid1/")
    eng.read_view_ts(page, post, root, now=NOW)
    assert root.reads == [JS_VIEW_TS]
    assert post.meta["ts_source"] == "platform_relative"


def test_the_view_read_is_skipped_once_an_absolute_stamp_is_known(eng):
    """Reads are the expensive thing on a real account: once the card gave an
    absolute stamp, the post view is not queried for a better one."""
    post = _post()
    eng.read_post_ts(post, {"dt": iso(NOW - 3600)}, now=NOW)
    root = FakeRead({"tl": ["1 小時前"]})
    assert eng.read_view_ts(FakePage(PERMA), post, root, now=NOW) is False
    assert root.reads == []
    assert post.meta["ts"] == pytest.approx(NOW - 3600)


def test_the_view_read_ignores_a_search_pages_time_param(eng):
    """In the dialog path `page.url` is still the search page; only a URL that is
    really a post may be read as a permalink stamp."""
    assert URL_TS_RE.search("https://www.facebook.com/groups/1487/posts/pfbid1/") is None
    post = _post()
    root = FakeRead({"tl": ["7 分鐘前"]})
    eng.read_view_ts(FakePage("https://www.facebook.com/search/top?q=x&story_ts=100000000"),
                     post, root, now=NOW)
    assert post.meta["ts_source"] == "platform_relative"


# ------------------------------------------------------------------- plumbing
def test_the_stamp_reaches_raw_jsonl_and_then_the_contract(eng, tmp_path):
    """`save()` writes `asdict(post)`, so `meta` is how the stamp survives to the
    writer: the same dict goes through `process/rows.py` and clears §1."""
    post = _post(content="the full body", depth_done=2)
    assert eng.read_post_ts(post, {"dt": iso(NOW - 3600), "tl": ["1 小時前"]},
                            now=NOW) is True
    eng.posts[post.id] = post
    eng.save(post)
    line = json.loads((tmp_path / "scrape" / "raw.jsonl").read_text(encoding="utf-8")
                      .splitlines()[0])
    assert line["meta"]["ts"] == pytest.approx(NOW - 3600)
    assert line["meta"]["ts_source"] == "platform_absolute"
    assert line["meta"]["time_label"] == iso(NOW - 3600)
    kept, rejected = db_writer.build_rows([line], collected_at=NOW)
    assert rejected == [] and len(kept) == 1
    assert kept[0]["kind"] == "post" and kept[0]["ts_source"] == "platform_absolute"
    assert kept[0]["ts"] == pytest.approx(NOW - 3600)
    assert json.loads(kept[0]["raw_json"])["ts_source"] == "platform_absolute"


def test_comment_timestamps_still_work_the_way_they_did(tmp_path):
    """`read_comments` is untouched: a comment keeps the relative label it read
    (the line has to match `TIME_LINE`, which is why these are "5 分鐘" rather
    than "5 分鐘前" — the post-level capture added by this change accepts both
    spellings, the comment path always required the bare one), and the writer
    still resolves it through `parse_ts` and books it as `platform_relative`.
    Post and comment are the two paths a change here could have broken, so both
    are checked in one run."""
    out = tmp_path / "scrape"
    out.mkdir(parents=True, exist_ok=True)
    engine = FacebookEngine(options(max_depth=3), out)
    post = _post(content="the full body", depth_done=3)
    engine.read_post_ts(post, {"dt": iso(NOW - 7200)}, now=NOW)
    rows = [{"label": "留言 by Bob", "level": 1, "author": "Bob",
             "lines": ["Bob", "5 分鐘", "top level"]},
            {"label": "回覆 by Cara", "level": 2, "author": "Cara",
             "lines": ["Cara", "1 小時", "a reply"]}]
    root = FakeRead(rows)
    engine.read_comments(root, post)
    assert root.reads and post.comments[0]["time"] == "5 分鐘"
    assert post.comments[1]["time"] == "1 小時"
    assert post.comments[1]["parent"] == post.comments[0]["id"]
    kept, rejected = db_writer.build_rows([asdict(post)], collected_at=NOW)
    assert rejected == [] and len(kept) == 3
    post_row = [r for r in kept if r["kind"] == "post"][0]
    comments = [r for r in kept if r["kind"] == "comment"]
    assert post_row["ts_source"] == "platform_absolute"
    assert [c["ts_source"] for c in comments] == ["platform_relative", "platform_relative"]
    assert comments[0]["ts"] == pytest.approx(NOW - 300)       # "5 分鐘前"
    assert comments[1]["ts"] == pytest.approx(NOW - 3600)      # "1 小時前"
    assert comments[0]["parent_external_id"] == post.id
    assert comments[1]["parent_external_id"] == comments[0]["external_id"]


def test_the_page_reads_ask_for_the_fields_the_python_reads():
    """`info["dt"] / ["tl"] / ["tu"]` is a contract between the JS and the Python
    half; a rename on one side silently loses the stamp, so pin both sides."""
    for key in ('dt:', 'tl:', 'tu:'):
        assert key in JS_CARD
    assert "story_ts" in JS_CARD and "datetime" in JS_CARD
    assert "dt:" in JS_VIEW_TS and "tl:" in JS_VIEW_TS and "datetime" in JS_VIEW_TS
    assert "closest" in JS_VIEW_TS          # a comment's <time> must not become the post's


# --------------------------------------------------- behaviour in request terms
ACTIONS = {"goto", "wheel", "hover", "click", "click_more", "click_until",
           "new_page", "go_back", "press", "scroll_into_view_if_needed",
           "wait_for_load_state", "wait_for_selector", "reload", "evaluate",
           "inner_text", "count", "locator", "launch", "new_context", "close",
           "keyboard", "mouse", "set_input_files", "screenshot"}
TIMING = {"sleep", "uniform", "randint", "random", "pause", "settle", "dwell"}


def _counts(path, names):
    tree = ast.parse(io.open(path, encoding="utf-8").read())
    out = collections.Counter()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
            if name in names:
                out[name] += 1
    return out


def _caps(path):
    """Every comparison that decides a cap or a loop bound."""
    tree = ast.parse(io.open(path, encoding="utf-8").read())
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            src = ast.unparse(node)
            if any(k in src for k in ("max_posts", "max_comments", "max_scrolls",
                                      "max_depth", "len(")):
                out.append(src)
    return sorted(out)


@pytest.mark.skipif(not PRISTINE.exists(),
                    reason="the pre-change copy of the engine lives in _bak_T3c")
def test_the_capture_adds_one_dom_read_and_no_other_browser_action():
    """The change must cost exactly one extra DOM read (the post view's `<time>`)
    and nothing else: no load, no scroll, no click, no hover, no extra wait, no
    changed cap. Any new entry in `added` is a new request, and a changed
    `TIMING` count is a changed tempo — both would confound the measurement
    window that is running against the real account elsewhere."""
    live = ROOT / REL_PATH
    before, after = _counts(PRISTINE, ACTIONS), _counts(live, ACTIONS)
    assert dict(before - after) == {}, "an action call disappeared"
    assert dict(after - before) == {"evaluate": 1}, \
        f"unexpected browser calls: {dict(after - before)}"
    assert sum(after.values()) == sum(before.values()) + 1
    assert _counts(live, TIMING) == _counts(PRISTINE, TIMING), "the tempo changed"
    assert _caps(live) == _caps(PRISTINE), "a cap or loop bound changed"


def test_the_engine_file_keeps_its_line_ending():
    """Brief F.1: the engine files arrived CRLF and the merge tree is not a git
    repo, so nothing enforced it there. Where the engine now lives inside a git
    repo (social-core), `.gitattributes` normalises to LF instead, and a CRLF
    working file is the churn this test exists to prevent. Either way the rule
    is the same: one convention, applied to every line, never half-rewritten."""
    raw = (ROOT / REL_PATH).read_bytes()
    crlf = raw.count(b"\r\n")
    lf = raw.count(b"\n") - crlf
    if (ROOT / ".git").exists():          # a git repo with eol=lf owns this file
        assert crlf == 0, f"CRLF lines in an eol=lf repo: {crlf}"
    else:                                # the bare merge tree keeps CRLF
        assert crlf > 0 and lf == 0, \
            f"the merge tree's engine file is CRLF: {crlf} CRLF, {lf} bare LF"


def test_comment_labels_with_the_past_marker_are_recognised():
    """`TIME_LINE` anchored `^…$` on the bare countdown, so the label Facebook
    actually puts on a comment — "5 分鐘前", "3 hrs ago" — never matched,
    `read_comments` left `when=""` (`sites/facebook.py:426`), and every comment
    row reached the writer with no stamp: `ts=0` and a §1 refusal, i.e. the
    whole comment side of the contract was dead on zh-TW output. `parse_ts` has
    always stripped the trailing 前/ago (`soc/core/util.py:98-105`) — the
    recognition regex simply never let it see the label. Pure string matching on
    lines that were already scraped: no extra page read, no tempo change."""
    from soc.platforms.facebook.read.scraper.sites import facebook as fb

    for label in ("5 分鐘前", "3 小時前", "2 天前", "30 秒前", "1 週前",
                  "2 個月前", "1 年前", "5 mins ago", "3 hrs ago", "12h", "5 分鐘"):
        assert fb.TIME_LINE.match(label), f"{label!r} still unrecognised"
    for not_a_time in ("5 分鐘前 我在場", "前", "分鐘", "87 則留言", "", " 5 分鐘前"):
        assert not fb.TIME_LINE.match(not_a_time), f"{not_a_time!r} wrongly matched"

    # The recognised label must become an epoch through the only allowed parser,
    # anchored to the crawl clock — not a bare countdown that expired at epoch 0.
    ts, source, label = db_writer.resolve_ts({"time": "5 分鐘前"}, now=NOW)
    assert ts > 0, "a 前-suffixed label still yields no absolute ts"
    assert abs(ts - (NOW - 300)) <= 5
    assert source == "platform_relative" and label == "5 分鐘前"

