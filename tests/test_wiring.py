"""Anti-detection wiring checks that no acceptance round can reach.

These are not scenarios about Facebook behaviour (there is no live Facebook
here); they check that the mechanisms which are supposed to fire when Facebook
pushes back are actually WIRED into the paths every read and every write uses.

The reason this file exists: `session.guard_page()` had been sitting fully
implemented, correct, and called by nobody. A detector nobody calls is the
same as no detector, and the failure looks identical until a checkpoint shows
up — at which point the tool selector-times-out, burns its retries and drops
the action while the account is being questioned. Grep cannot find that bug;
only a test that asserts the call can.
"""

import random
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from soc.core.providers import base as pbase
from soc.platforms.facebook.providers.browser.actions import base as acts
from soc.platforms.facebook.providers.browser.driver import session as sess
from soc.core.shared.audit import AuditLog
from soc.core.shared.pacing.windows import ActiveWindow
from soc.core.shared.queue.runner import Runner
from soc.core.shared.queue.store import Store


class _Wall:
    """A page that answered something other than the feed."""

    def __init__(self, url, html="<html>fine</html>"):
        self.url = url
        self._html = html

    def content(self):
        return self._html


def test_the_three_walls_are_told_apart():
    """Checkpoint, block banner and login wall need three different answers.
    Confusing them is what turns a 4-hour speed bump into a dead account."""
    assert sess.classify_url("https://www.facebook.com/security/checkpoint/x") \
        == "checkpoint"
    assert sess.classify_url("https://www.facebook.com/login/?next=%2Fhome") \
        == "logged_out"
    assert sess.classify_url("https://www.facebook.com/groups/1234567890/") == ""

    assert sess.find_block_text("抱歉，您行動太頻繁") == "行動太頻繁"
    assert sess.find_block_text("You're Moving Too Fast") is not None
    assert sess.find_block_text("a normal feed here") is None

    # checkpoint: the whole identity is under suspicion, so the queue parks
    # the account (Blocked) instead of parking one action (NeedsHuman)
    with pytest.raises(pbase.Blocked) as exc:
        sess.guard_page(_Wall("https://www.facebook.com/security/checkpoint"),
                        pbase.NeedsHuman, pbase.Blocked)
    assert exc.value.until_ts > time.time() + 20 * 3600
    assert "human" in str(exc.value), "the reason must say what to do next"

    # block banner: hours, not a day
    with pytest.raises(pbase.Blocked) as exc:
        sess.guard_page(_Wall("https://x/g", "Please slow down"),
                        pbase.NeedsHuman, pbase.Blocked)
    assert "slow down" in str(exc.value).lower()

    # logged out: a human must log in; waiting will not fix it
    with pytest.raises(pbase.NeedsHuman):
        sess.guard_page(_Wall("https://www.facebook.com/login"),
                        pbase.NeedsHuman, pbase.Blocked)

    # and an ordinary page must NOT raise: this runs on every navigation, so a
    # false positive here would stop the tool from ever sending anything
    sess.guard_page(_Wall("https://www.facebook.com/groups/1234567890/"),
                    pbase.NeedsHuman, pbase.Blocked)


def test_navigate_stops_at_a_wall_instead_of_waiting_for_a_selector():
    """The actual regression: navigate() is the one function every read and
    every write goes through, and it used to return straight into a selector
    wait even when the page was a checkpoint."""
    class _Mouse:
        def __init__(self):
            self.moves = 0
            self.wheels = 0

        def move(self, x, y, steps=1):
            self.moves += 1

        def click(self, x=0, y=0, **kw):
            pass

        def wheel(self, dx, dy):
            self.wheels += 1

    class _Page:
        def __init__(self, url):
            self.url = url
            self.mouse = _Mouse()
            self.goto_url = ""
            self.waited = 0

        def goto(self, url, wait_until=""):
            self.goto_url = url

        def wait_for_timeout(self, ms):
            self.waited += 1

        def content(self):
            return "<html>fine</html>"

        def locator(self, selector):
            raise AssertionError(
                f"a wall page must be recognised before any selector is "
                f"waited on (asked for {selector!r})")

    page = _Page("https://www.facebook.com/security/checkpoint/abc")
    with pytest.raises(pbase.Blocked):
        acts.navigate(page, "https://www.facebook.com/groups/1234567890/"
                             "/posts/9876543210", random.Random(7))
    assert page.goto_url, "it has to navigate before it can be recognised"
    assert page.mouse.wheels, "human scroll runs before the guard, as designed"

    # a real page sails through navigate with no exception at all
    ok = _Page("https://www.facebook.com/groups/1234567890/posts/9876543210")
    acts.navigate(ok, ok.url, random.Random(11))
    assert ok.waited > 0


def _shut_window():
    """A one-hour active window that is closed right now, in the deployment's
    own timezone — so the pacer has to defer, whatever time the suite runs at."""
    now = datetime.now(ZoneInfo("Asia/Taipei"))
    hour = (now.hour + 5) % 23                 # never the current hour
    return ActiveWindow(hours=f"{hour:02d}:00-{hour + 1:02d}:00",
                        tz="Asia/Taipei")


def test_the_first_send_of_the_day_does_not_land_on_the_second_boundary(tmp_path):
    """Two tells in one path: the wake-up used to be exactly `window open + 1s`
    (so the first comment of every day went out at 10:00:01 sharp), and the
    deferral counted as a failed attempt, which deleted a draft queued on
    Friday when the weekend window closed twice."""
    store = Store(str(tmp_path / "queue.db"))
    action_id = store.enqueue("id-1", "group_comment", {"text": "t"})
    window = _shut_window()
    now = time.time()
    assert not window.allowed(now), "the window must be shut for this to mean anything"

    woke = []
    for _ in range(3):
        # make it due again: after the first deferral its own scheduled_for is
        # in the future, so a second run_once would have nothing to look at
        store.reschedule(action_id, 0.0, bump_attempt=False)
        runner = Runner(store, "id-1", lambda action: "sent",
                        audit=AuditLog(str(tmp_path / "audit.jsonl")),
                        window=window, max_attempts=2)
        assert runner.run_once() is False, "outside the window: defer, do not block"
        row = store.get(action_id)
        assert row.attempts == 0, (
            "waiting for the active window is not a failure: burning attempts "
            "here means a Friday draft is deleted by the weekend")
        woke.append(row.scheduled_for)

    open_at = window.next_open(now)
    assert all(v > open_at + 30 for v in woke), woke
    assert len(set(round(v, 3) for v in woke)) > 1, (
        f"window wake-up must be scattered, got {woke}")
    assert all(v <= open_at + 1900 for v in woke), woke


def test_a_temporary_block_keeps_the_work_it_cost_the_queue_nothing(tmp_path):
    """Blocked is an environment condition. If it consumes a retry attempt,
    'FB said slow down for four hours' deletes the draft that would otherwise
    have gone out by itself after `fb2 resume`."""
    from soc.core.providers.base import Blocked

    store = Store(str(tmp_path / "queue.db"))
    action_id = store.enqueue("id-1", "group_comment", {"text": "t"})

    def boom(action):
        raise Blocked(time.time() + 4 * 3600, "temporary block banner "
                                              "detected: 操作太快")

    runner = Runner(store, "id-1", boom,
                    audit=AuditLog(str(tmp_path / "audit.jsonl")),
                    max_attempts=2)
    assert runner.run_once() is False
    row = store.get(action_id)
    assert row.status == "retrying", row
    assert row.attempts == 0, row
    assert store.cooldown_until("id-1"), "the identity itself must pause"
    assert "操作太快" in store.cooldown_reason("id-1"), (
        "the reason has to survive the queue, or status can only offer "
        "'lower your caps' no matter what actually happened")
    lines = AuditLog(str(tmp_path / "audit.jsonl")).read("cooldown")
    assert any("操作太快" in str(rec.get("error", "")) for rec in lines), lines


def test_the_gap_sampler_itself_is_uneven_at_production_scale():
    """Claim 1, at the scale the product actually runs. Deterministic (seeded)
    and free: the pacer's whole job is to make gaps a statistician would call
    uneven, and at median 1500 s a round costs 0.03 % of a gap, so the
    harness cannot fake it either way."""
    from statistics import pstdev

    from soc.core.shared.pacing.lognormal import LogNormalInterval

    sampler = LogNormalInterval(1500.0, 0.9, floor_s=120.0, seed=20261112)
    gaps = [sampler.sample() for _ in range(600)]
    mean = sum(gaps) / len(gaps)
    cv = pstdev(gaps) / mean
    # sigma 0.9 implies CV ~1.12 for an unclamped lognormal; the observed
    # value moves with the tail you happen to draw (a CV on 600 heavy-tailed
    # samples is itself noisy) and the 120 s floor truncates the short side.
    # What must NOT happen is the bot pattern: gaps close to each other.
    assert 0.8 < cv < 3.0, f"CV {cv:.2f} is not lognormal-like at sigma 0.9"
    assert min(gaps) >= 120.0, "the floor is a hard floor, not a suggestion"
    import statistics
    assert 0.8 * 1500 <= statistics.median(gaps) <= 1.2 * 1500, (
        "median_gap_s is documented as the MEDIAN: if half the gaps are not "
        "under it, the knob does not mean what docs/PROTOCOL.md says it means")
    assert max(gaps) > 4 * min(gaps), (
        "the point of the right tail is that some gaps are ~4 minutes and "
        "some are hours; a sampler with no tail is a metronome")
    # 25 min median must mean HALF the gaps are under it, or the config knob
    # is not what the docs say it is
    under = sum(1 for g in gaps if g < 1500.0)
    assert 0.42 < under / len(gaps) < 0.58, under / len(gaps)


def test_the_metric_the_suite_trusts_is_itself_measured(tmp_path):
    """gap_audit_cv decides whether `fb2 risk` calls the account a machine, so
    the verifier needs a check too: even spacing -> small CV, uneven -> large,
    and not enough history -> None (a null that must not read as "fine")."""
    from soc.core.shared.audit import AuditLog, intervals_cv

    def write(path, gaps):
        log = AuditLog(str(path))
        ts = 1_000.0
        # every record carries its own ts: an omitted one becomes "now", and
        # one "now" among 1_000-second timestamps is a 57-year outlier that
        # makes even spacing look wildly uneven
        log.write({"event": "done", "id": 0, "ts": ts})
        for step, gap in enumerate(gaps, start=1):
            ts += gap
            log.write({"event": "done", "id": step, "ts": ts})

    even = tmp_path / "even.jsonl"
    write(even, [100.0] * 30)
    assert intervals_cv(str(even)) < 0.05

    uneven = tmp_path / "uneven.jsonl"
    write(uneven, [120.0 if i % 2 else 20.0 for i in range(30)])
    assert intervals_cv(str(uneven)) > 0.5

    one = tmp_path / "one.jsonl"
    AuditLog(str(one)).write({"event": "done", "id": 1})
    assert intervals_cv(str(one)) is None, (
        "one send is not evidence of anything; returning 0.0 here would read "
        "as 'gaps are suspiciously even' and raise a false alarm")
    assert intervals_cv(str(tmp_path / "missing.jsonl")) is None
    # only the `done` stream counts: retries and drops must not bend the gaps
    mixed = tmp_path / "mixed.jsonl"
    log = AuditLog(str(mixed))
    stamp = 1000.0
    for i in range(4):
        log.write({"event": "done", "id": i, "ts": stamp})
        stamp += 100.0
    log.write({"event": "retry", "id": 9, "ts": 90_000.0})
    assert intervals_cv(str(mixed)) < 0.05, (
        "retries, drops and needs_human rows must not bend the SEND gaps: "
        "counted as sends, a stalled retry would look like an uneven tempo "
        "and `fb2 risk` would praise a queue that never emptied")


CFG = Path(__file__).resolve().parents[1] / "config" / "config.toml"


def test_the_day_rolls_at_the_timezone_you_configured(tmp_path):
    """`[tz]` and the host clock are different things, and every "once a day"
    decision has to agree on which day it is.

    The deployment model is copying the whole folder onto another box, and a
    cloud box runs UTC. Active hours and the digest hour were already computed
    in the configured zone while the day stamps (daily caps, read budget,
    `status --today`, the digest's own once-per-day key) followed the host —
    so the day the operator counts and the day the tool counts sit hours
    apart: the daily allowance refills inside the send window, and `status`
    reports counts for a day the pacer is not spending them on.

    The assertions name their zones explicitly, so the verdict is the same
    whoever is running the suite.
    """
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    from soc.core.state import State
    from soc.core.step import App
    from soc.core.util import day_str

    # 16:30 UTC on 11 Nov is 00:30 Taipei on 12 Nov: one instant, two days
    ts = datetime(2026, 11, 11, 16, 30, tzinfo=timezone.utc).timestamp()
    assert day_str(ts, "Etc/UTC") == "2026-11-11"
    assert day_str(ts, "Asia/Taipei") == "2026-11-12"
    assert State(tmp_path / "a.db", tz="Etc/UTC").today_str(ts) == "2026-11-11"
    assert State(tmp_path / "b.db", tz="Asia/Taipei").today_str(
        ts) == "2026-11-12"
    # a typo in [tz] must cost a day stamp, not a round
    assert State(tmp_path / "c.db", tz="Mars/City").today_str(ts) == day_str(ts)

    app = App(config=str(CFG), state=str(tmp_path / "state"))
    assert app.st.tz == app.cfg.tz, "App must hand the configured zone to state"
    for label, budget in (("the write cap", app.pacer.budget),
                          ("the read cap", app.readers._budget)):
        assert budget.day_fn(ts) == day_str(ts, app.cfg.tz), (
            f"{label} still rolls on the host clock")


def test_the_daily_cap_rolls_at_the_configured_day_boundary(tmp_path):
    """30 minutes past midnight Taipei is a new allowance, even though the UTC
    date has not changed — and the counter must know that, or the last hours of
    the send window go silent for no reason."""
    from datetime import datetime

    from soc.core.shared.pacing.budget import Budget
    from soc.core.util import day_str

    night = datetime(2026, 11, 11, 21, 30,
                     tzinfo=ZoneInfo("Asia/Taipei")).timestamp()
    crossed = datetime(2026, 11, 12, 0, 30,
                       tzinfo=ZoneInfo("Asia/Taipei")).timestamp()
    assert day_str(night, "Etc/UTC") == day_str(crossed, "Etc/UTC"), (
        "the scenario depends on the two instants sharing a UTC day")

    def taipei_day(ts):
        return day_str(ts, "Asia/Taipei")

    cap = Budget(str(tmp_path / "cap.db"), "personal-1", daily_cap=2,
                 day_fn=taipei_day)
    assert cap.try_consume(night) and cap.try_consume(night)
    assert not cap.try_consume(night)
    assert cap.remaining_today(night) == 0
    assert cap.remaining_today(crossed) == 2, "the operator's day rolled over"

    # the failure mode the day_fn exists to prevent, spelled out: the same
    # spends, counted in a zone that is not the one the window uses
    late = Budget(str(tmp_path / "utc.db"), "personal-1", daily_cap=2,
                  day_fn=lambda ts: day_str(ts, "Etc/UTC"))
    assert late.try_consume(night) and late.try_consume(night)
    assert late.remaining_today(crossed) == 0, (
        "a host-clock cap is still full three Taipei hours later, so the "
        "account stops sending while FB is not looking")


def test_the_digest_is_due_at_a_wall_clock_hour_in_the_configured_zone(tmp_path):
    """`[digest] hour = 21` means 21:00 where the operator lives, and the
    once-per-day key must be that same day."""
    from datetime import datetime

    from soc.core import config as cfg_mod, observe
    from soc.core.state import State
    from soc.core.util import day_str

    def taipei(hour):
        return datetime(2026, 11, 11, hour, 30,
                        tzinfo=ZoneInfo("Asia/Taipei")).timestamp()

    cfg = cfg_mod.load(str(CFG), state=str(tmp_path / "state"))
    assert cfg.digest["hour"] == 21
    cfg.paths.ensure()
    st = State(cfg.paths.db, tz=cfg.tz)
    assert observe.digest_maybe(cfg, st, now=taipei(20)) is None, (
        "20:30 is not 21:00, whatever the host clock says")
    nid = observe.digest_maybe(cfg, st, now=taipei(21))
    assert nid, "the digest is due at 21:30 in the configured zone"
    assert st.kv_get("digest_last_day") == day_str(taipei(21), cfg.tz)
    assert day_str(taipei(21), cfg.tz) == "2026-11-11"
    assert observe.digest_maybe(cfg, st, now=taipei(22)) is None, (
        "once per day, not once per round")

    # the direction the bug used to go the wrong way: with [tz] set to UTC,
    # 21:30 Taipei is 05:30 in the morning there — nothing is due, and the
    # day key must not be spent by a gate reading the host clock
    other = cfg_mod.load(str(CFG), state=str(tmp_path / "s2"))
    other.tz = "Etc/UTC"
    other.paths.ensure()
    st2 = State(other.paths.db, tz=other.tz)
    assert observe.digest_maybe(other, st2, now=taipei(21)) is None
    assert not st2.kv_get("digest_last_day"), (
        "firing early also burns the once-per-day key, which then silently "
        "swallows the digest that was actually owed")
