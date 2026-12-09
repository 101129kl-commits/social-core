"""M0.2 ①②: the pacing layer stops being one-number-for-every-platform.

Two claims live here, and both are things an operator would actually feel:

① **caps are per action kind.** A platform with `push 20 / post 3 / mail 5 /
   total 30` cannot be governed by one `daily_comment_cap`, and when a send is
   stopped the operator has to be told *which* cap stopped it — waiting for
   morning and "this kind is spent, the others are not" are different
   decisions. `[limits.send_caps]` is the table, `total` inside it is the
   platform-wide day, and the legacy scalar keeps working untouched.

② **being outside the window means two different things.** For Facebook-ish
   writing it means "postpone, and do not burn a send attempt" (facebook's rule,
   which once deleted a Friday draft because the weekend rest closed the
   window twice). For PTT quiet hours it means "a person decides", because a
   push cannot be edited or taken back. The window states which mode it is in;
   the runner obeys it; `status` reports it so nobody has to read code to know
   which platform they are dealing with.

Both are checked at production shape: real `Store`, real `Budget`, real
`ActiveWindow`, and a clock handed in rather than read from the wall
(`now_fn`), so none of these checks depend on how fast the machine happens to
be — which is the fix `docs/KNOWN-FLAKINESS.md` asks for.
"""

import json
import random
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

from soc.core.shared.audit import AuditLog
from soc.core.shared.pacing.budget import Budget
from soc.core.shared.pacing.config import Limits
from soc.core.shared.pacing.windows import ActiveWindow
from soc.core.shared.queue.runner import Runner
from soc.core.shared.queue.store import Store, NEEDS_HUMAN, RETRYING

TAIPEI = "Asia/Taipei"


def at(hour, minute, second=0, day=11, month=11, year=2026, tz=TAIPEI):
    """A fixed instant, so a window or a day boundary can be asserted."""
    return datetime(year, month, day, hour, minute, second,
                    tzinfo=ZoneInfo(tz)).timestamp()


def row(store, action_id):
    return store.get(action_id)


# ------------------------------------------------------------------ ① caps
def test_per_kind_caps_do_not_leak_into_each_other(tmp_path):
    """2/day on `post` must not silence `push`, and the platform total still
    has the last word: a person reading `status` sees both numbers and can
    decide instead of guessing which of the two they hit."""
    db = str(tmp_path / "caps.db")
    b = Budget(db, "ptt-1", daily_cap=100, hourly_soft_cap=99,
               caps={"post": 2, "push": 3}, total_cap=4)
    now = at(12, 0)
    assert b.try_consume(now, "post") and b.try_consume(now, "post")
    third = b.block_reason(now, "post")
    assert "post" in third and "2/day" in third, third
    assert not b.try_consume(now, "post")
    # the kind that still has room is unaffected by post being spent
    assert b.try_consume(now, "push"), "a spent post cap must not mute push"
    assert b.remaining_today(now, "push") == 1, "3 of 4 slots used, and " \
                                                "push's own cap is not what " \
                                                "is closing in"
    assert b.try_consume(now, "push"), "the last slot goes to push, not to " \
                                        "post (post's kind cap is spent)"
    why = b.block_reason(now, "push")
    assert "total" in why and "4/day" in why, \
        f"an operator must be able to tell 'kind spent' from 'the whole day " \
        f"is spent': {why}"
    assert not b.try_consume(now, "mail"), "the total caps every kind"
    assert b.remaining_today(now, "mail") == 0

    caps = b.caps_remaining(now)
    # `left` is what would actually go out (the smaller of kind headroom and
    # the platform day); `own_left` keeps the kind's own number visible. A
    # surface that showed push "1 left" next to a spent total would promise a
    # send that never happens, and a surface that hid the 1 would make the
    # operator think this kind is the problem when the day is.
    assert caps["post"] == {"cap": 2, "used": 2, "left": 0,
                            "own_left": 0}, caps
    assert caps["push"] == {"cap": 3, "used": 2, "left": 0,
                            "own_left": 1}, caps
    assert caps["total"] == {"cap": 4, "used": 4, "left": 0}, caps


def test_no_caps_at_all_is_exactly_the_old_single_cap(tmp_path):
    """Back-compat, stated as a check and not as a promise: every inherited
    config.toml has one number and no table, and adding per-kind counting must
    not have moved that number by one."""
    b = Budget(str(tmp_path / "one.db"), "personal-1", daily_cap=3,
               hourly_soft_cap=None)
    now = at(12, 0)
    assert b.try_consume(now, "page_comment")
    assert b.try_consume(now, "group_post"), "kinds are just labels here"
    assert b.try_consume(now, "reply_comment")
    assert not b.try_consume(now, "whatever_the_pack_calls_it")
    assert b.remaining_today(now) == 0
    assert b.caps_remaining(now) == {}, "no table, no invented per-kind rows"
    assert "daily total" in b.block_reason(now, "page_comment"), \
        "with one shared cap, the reason is the day, not a kind"
    # the kind column was already in the table; prove the rows are separate,
    # because a cap that ignores kind cannot be added later without a rewrite
    con = sqlite3.connect(str(tmp_path / "one.db"))
    kinds = [r[0] for r in con.execute(
        "SELECT DISTINCT kind FROM spends ORDER BY kind")]
    assert kinds == ["group_post", "page_comment", "reply_comment"], kinds


def test_a_bad_cap_table_dies_at_load_not_halfway_through_a_round():
    """`[limits.send_caps]` is where a pack states its kinds, so the core can
    only check the shape (it does not know the words). What it must never do
    is accept `post = "three"` and let the pacer compare a string."""
    ok = Limits.from_mapping({"daily_comment_cap": 40,
                              "send_caps": {"post": 3, "push": 20,
                                            "total": 30},
                              "out_of_window_action": "require_human"})
    assert ok.send_caps["post"] == 3 and ok.send_caps["total"] == 30
    assert ok.total_daily_cap() == 30, "the table's total outranks the scalar"
    assert ok.out_of_window_action == "require_human"
    plain = Limits.from_mapping({"daily_comment_cap": 40})
    assert plain.total_daily_cap() == 40, "no table = the legacy scalar, intact"
    assert plain.send_caps == {}

    for bad, needle in (({"send_caps": {"post": "three"}}, "whole number"),
                        ({"send_caps": {"post": 0}}, "at least 1"),
                        ({"send_caps": "post=3"}, "table"),
                        ({"send_caps": {"my posts": 3}}, "no spaces"),
                        ({"send_caps": {"a.b": 3}}, "no dots"),
                        ({"out_of_window_action": "maybe"}, "wait|require_human"),
                        ({"active_hours": "10-23"}, "HH:MM-HH:MM"),
                        ({"send_cap": {"post": 3}}, "unknown limits keys")):
        try:
            Limits.from_mapping(bad)
        except ValueError as e:
            assert needle in str(e), (bad, needle, str(e))
        else:
            raise AssertionError(f"{bad} was accepted; it must not be")


# ------------------------------------------------------------- ② the window
def test_a_window_that_wraps_past_midnight_is_representable():
    """The old constructor raised on `22:00-02:00`, which meant a night-shaped
    platform could not describe its own day and a pack had to lie about it.
    A window that ends before it starts simply means "until tomorrow's end"."""
    night = ActiveWindow(hours="22:00-02:00", tz=TAIPEI)
    assert night.wraps and not night.all_day
    assert night.allowed(at(22, 30)), "late tonight is inside"
    assert night.allowed(at(1, 30)), "the early hours belong to yesterday's " \
                                     "opening — they are still inside"
    assert not night.allowed(at(2, 30)), "the window closed at 02:00"
    assert not night.allowed(at(12, 0))
    opens = night.next_open(at(2, 30))
    assert datetime.fromtimestamp(opens, ZoneInfo(TAIPEI)).strftime(
        "%H:%M") == "22:00", "the next opening is tonight, not tomorrow 02:00"
    # and an ordinary window keeps its old behaviour, wrap-free
    day = ActiveWindow(hours="09:00-23:30", tz=TAIPEI)
    assert not day.wraps and day.allowed(at(10, 0)) and not day.allowed(
        at(23, 40))
    assert datetime.fromtimestamp(day.next_open(at(23, 40)),
                                  ZoneInfo(TAIPEI)).strftime("%H:%M") == "09:00"
    assert ActiveWindow(hours="00:00-00:00", tz=TAIPEI).allowed(at(3, 15)), \
        "start == end is a 24-hour window, not a contradiction"
    for junk in ("9am-5pm", "09:00", "25:00-23:00", "09:00-23:60"):
        try:
            ActiveWindow(hours=junk, tz=TAIPEI)
        except (ValueError, KeyError):
            pass
        else:
            raise AssertionError(f"{junk!r} built a window; it should not")
    try:
        ActiveWindow(hours="09:00-23:00", tz=TAIPEI, action="sometimes")
    except ValueError as e:
        assert "wait|require_human" in str(e), e
    else:
        raise AssertionError("an invented window action was accepted")


def test_the_minute_you_wrote_is_inside_the_window():
    """The shipped value for "always on" was `00:00-23:59`, and it really was
    always on except for one minute a day.

    `_in_range` compared second-of-day against `23:59:00` with a strict `<`,
    so 23:59:00-23:59:59 counted as closed, and anything due there was
    postponed to the next opening plus 60-1800 s of jitter. Under the old
    code that minute was also invisible: `describe()` printed the range the
    operator wrote, `doctor` said the window was open, and `status` reported
    the deferral as a wait for active hours that had already begun.

    The rule is now that the minute you wrote is inside: `09:00-17:00` admits
    17:00:30 and closes at 17:01, `22:00-02:00` admits 02:00:30, and
    `00:00-23:59` is the whole day without needing the `00:00-00:00`
    abbreviation. Same reading a range has everywhere else in this tool, where
    `daily_comment_cap = 40` means the 40th send is allowed, not refused."""
    all_day = ActiveWindow(hours="00:00-23:59", tz=TAIPEI)
    assert not all_day.all_day and not all_day.wraps, \
        "still the explicit range the operator wrote, not a rewrite to 24h"
    for hh, mm in ((23, 59), (0, 0), (12, 30)):
        assert all_day.allowed(at(hh, mm, 30)), \
            f"{hh:02d}:{mm:02d}:30 sits inside a window written 00:00-23:59"
    assert all_day.next_open(at(23, 59, 30)) == at(23, 59, 30), \
        "a send due at 23:59:30 waits for no opening: it is already open"

    day = ActiveWindow(hours="09:00-17:00", tz=TAIPEI)
    assert day.allowed(at(17, 0, 59)), "17:00:59 is inside the 17:00 minute"
    assert not day.allowed(at(17, 1, 0)), \
        "including a minute must not turn into including the next hour"
    assert day.next_open(at(17, 1, 0)) == day.next_open(at(20, 0, 0)), \
        "the close is a minute, not a drift into tomorrow"

    night = ActiveWindow(hours="22:00-02:00", tz=TAIPEI)
    assert night.allowed(at(2, 0, 30)), "a wrapped window closes at the end " \
                                        "of the minute it names too"
    assert not night.allowed(at(2, 1, 0)), \
        "and the extension is 59 seconds, not an hour"


def test_quiet_hours_hand_the_decision_to_a_person_instead_of_waiting(tmp_path):
    """`require_human` must park the work **with the human**, not in a queue
    until morning: PTT writes are irreversible, so 'it is late' is a reason to
    ask, not a reason to promise a send at 09:00. Either way an attempt is not
    burned — waiting is not failing, in either mode."""
    def run(action_mode, hour, minute, kind="push"):
        store = Store(str(tmp_path / f"q-{action_mode}-{hour}{minute}.db"))
        aid = store.enqueue("ptt-1", kind, {"text": "推一個"}, scheduled_for=0.0)
        runner = Runner(store, "ptt-1", lambda a: "sent",
                        audit=AuditLog(str(tmp_path / f"a-{action_mode}.jsonl")),
                        window=ActiveWindow(hours="09:00-23:30", tz=TAIPEI,
                                            action=action_mode),
                        max_attempts=2, rng=random.Random(7),
                        now_fn=lambda: at(hour, minute))
        attempted = runner.run_once()
        act = row(store, aid)
        return attempted, act, store

    attempted, act, _ = run("require_human", 23, 45)
    assert attempted is False, "nothing was sent, which is the point"
    assert act.status == NEEDS_HUMAN, act.status
    assert "window" in (act.error or "") and "person" in (act.error or ""), \
        act.error
    assert act.attempts == 0, "being handed to a human is not a failed send"

    attempted, act2, _ = run("wait", 23, 45)
    assert attempted is False
    assert act2.status == RETRYING and act2.scheduled_for > at(23, 45), \
        "in wait mode the work stays the tool's to do later, scheduled ahead"
    assert act2.attempts == 0, "postponing for the window must not cost an " \
                               "attempt (a Friday draft must survive to " \
                               "Monday)"
    lands = datetime.fromtimestamp(act2.scheduled_for, ZoneInfo(TAIPEI))
    assert lands >= datetime(2026, 11, 12, 9, 0,
                            tzinfo=ZoneInfo(TAIPEI)), \
        "the reschedule lands at or after the next opening (never inside the "\
        " closed window): " + lands.isoformat()

    # and inside the window, require_human changes nothing: it sends
    attempted, act3, _ = run("require_human", 12, 0)
    assert attempted is True
    assert act3.status == "done", act3.status


def test_a_stopped_action_is_told_which_cap_stopped_it(tmp_path):
    """The runner writes the reason into the queue row and the audit trail, so
    `facebook trace` can answer "why did this sit there" without a code read — and
    with three caps in play, 'budget exhausted' alone would be a shrug."""
    store = Store(str(tmp_path / "named.db"))
    aid = store.enqueue("ptt-1", "post", {"text": "發文"}, scheduled_for=0.0)
    budget = Budget(str(tmp_path / "named-budget.db"), "ptt-1", daily_cap=100,
                    hourly_soft_cap=None, caps={"post": 1}, total_cap=50)
    now = at(12, 0)
    assert budget.try_consume(now, "post")
    runner = Runner(store, "ptt-1", lambda a: "sent",
                    audit=AuditLog(str(tmp_path / "named-audit.jsonl")),
                    budget=budget,
                    window=ActiveWindow(hours="09:00-23:30", tz=TAIPEI),
                    max_attempts=2, rng=random.Random(3),
                    now_fn=lambda: now)
    assert runner.run_once() is False
    act = row(store, aid)
    assert "post" in (act.error or "") and "1/day" in (act.error or ""), \
        act.error
    assert act.attempts == 0, "a kind cap is a wait, not a failure"
    # a different kind is free to go right now, in the same round
    aid2 = store.enqueue("ptt-1", "push", {"text": "推"}, scheduled_for=0.0)
    assert runner.run_once() is True, "one spent kind must not stall another"
    assert row(store, aid2).status == "done"


# ------------------------------------------------------- the knobs, honestly
def test_the_two_new_knobs_are_explained_typed_and_guarded(live):
    """A knob that is not in the registry is a number the tool ignores; a knob
    whose type is not checked is a string that arrives at the pacer; and both
    of these change *what may be sent*, so consent has to notice them."""
    for path, want_default in (("limits.send_caps", {}),
                              ("limits.out_of_window_action", "wait")):
        x = live.json("config", "explain", path)
        assert x["key"] == path, x
        assert len(x["why"]) > 40, (path, x)          # a real explanation
        assert x["default"] == want_default, (path, x["default"])
        assert x["guarded"] is True, f"{path} decides what/when to send"
        assert "runner" in x["readers"] or "pacer" in x["readers"], \
            f"{path} must name the module that obeys it, got {x['readers']}"

    good = live("config", "set", "limits.send_caps", "post=3,mail=5",
                json=True)
    assert good.rc == 0, good
    assert good.json["after"] == {"post": 3, "mail": 5}, good.json
    assert good.json["written"]["layer"] == "local.toml", good.json
    # a table must survive the round trip as a table: a quoted string in
    # local.toml is how "the cap looks set but nothing enforces it" begins
    again = live.json("config", "explain", "limits.send_caps")
    assert again["effective"] == {"post": 3, "mail": 5}, again
    assert again["layer"] == "local.toml", again

    for junk in ("post=three", "post", "post=0", "my post=3"):
        bad = live("config", "set", "limits.send_caps", junk, json=True)
        assert bad.rc != 0, (junk, bad)

    mode = live("config", "set", "limits.out_of_window_action",
                "require_human", json=True)
    assert mode.rc == 0 and mode.json["guarded"] is True, mode
    wrong = live("config", "set", "limits.out_of_window_action", "sleep",
                 json=True)
    # a refused value dies on stderr (nothing was written, so stdout has no
    # JSON to parse): the message must still name the allowed list
    assert wrong.rc != 0, wrong
    assert "require_human" in (wrong.out or "") + (wrong.err or ""), wrong
    # `choices` in the registry must be enforced, not displayed: a value the
    # registry never listed would otherwise be written down and then kill every
    # later round when the window is constructed. Case is forgiven, junk isn't.
    sloppy = live("config", "set", "limits.out_of_window_action",
                  "REQUIRE_HUMAN", json=True)
    assert sloppy.rc == 0 and sloppy.json["after"] == "require_human", sloppy
    assert live.json("status")["config_problems"] == [], \
        "an accepted value must not become a config problem"

    # a guarded change must go back on hold until a person re-agrees
    held = live("config", "set", "limits.send_caps", "post=9", json=True)
    assert held.json["next"], f"a guarded knob must ask again, got {held.json}"


def test_status_shows_the_caps_and_which_window_mode_is_in_force(live):
    """`status` is the surface a dashboard renders; if it cannot say "push 12
    of 20, post spent, and the window asks a person" then an operator has to
    read code or grep the audit log to know why nothing is going out."""
    s = live("config", "set", "limits.send_caps", "comment=2,post=1,total=3",
             json=True)
    assert s.rc == 0, s
    assert live("config", "set", "limits.out_of_window_action",
                "require_human", json=True).rc == 0
    st = live.json("status")
    pace = st["pacer"]
    # `total` is folded into total_daily_cap, not repeated as a fake kind
    assert pace["send_caps"] == {"comment": 2, "post": 1}, pace
    assert pace["total_daily_cap"] == 3, \
        "status must not keep advertising daily_comment_cap as the number " \
        "that stops a send once the table states the real one"
    assert pace["caps_left_today"]["comment"]["cap"] == 2, pace["caps_left_today"]
    assert pace["out_of_window_action"] == "require_human", pace
    assert "caps_left_today" in json.dumps(st, ensure_ascii=False)
    assert st["config_problems"] == [], \
        f"the new knobs must not read as config problems: {st['config_problems']}"
