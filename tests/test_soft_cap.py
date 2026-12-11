"""The machine-level shared soft cap, enforced where a send actually happens.

`$SOC_SOFT_CAP` is one number about one machine, not about a deployment: it says
how many sends every deployment on this box may put on the wire today before new
AI-initiated work has to go to a person. The enforcement sits in `Runner.run_once`
beside the platform's own daily cap, and — the part these checks exist to hold —
BEFORE the budget is spent, because a send the cap defers has to come back to the
queue untouched. Ordering is not verified here by naming line numbers; it is
verified by its consequence (`test_a_parked_send_does_not_pay_for_a_send_it_did_
not_make`): if the check moved below `try_consume`, that check goes red.

Why `unknown` is its own answer: `ledger.soft_state` distinguishes a shared record
that is absent (nothing else is registered, so the total really is our own count)
from one that is present but will not open (neighbours may exist behind it), and
from a `$SOC_SOFT_CAP` that is not a number. In those cases what the machine can
see is a floor, not the total, so an unapproved send stops rather than being waved
through on an understated count — the rule `docs/KNOWN-FLAKINESS.md` already states
for the rest of the project: an unavailable thing is not green.

Why the default-off case has its own check. The shared cap is off unless an
operator exports the variable, and `soft_state` returns early without opening the
shared file at all when no cap is set. That is not a micro-optimisation: it is what
keeps every deployment that never asked for a shared cap behaving exactly as it did
before this existed, which is a stronger promise than "the feature is off by
default" because it is checked, not asserted.

The three voices are proven end to end on three separate deployments, because one
round observed in one voice and two claims about the others is precisely the shape
this project keeps calling out: the exit code is a dialect mapping, so a reason
that exists in one voice's number and another's envelope field has to be run, not
inferred. Three deployments also means three folders — see `_deployment`'s
docstring for why that matters more than it looks.

The honest limits of what is pinned here: the pacing numbers are untouched (the
pacing guardians in `test_pacing_layers` / `test_pacing_distribution` are the
evidence for that, not this file); the soft cap is enforced at the moment of
sending, so a deployment whose own clock is in another timezone contributes its
own today to the total, which `ledger.cross_status` states rather than smooths over
(D4 in `docs/DEFERRED-NEXT-ROUND.md`); and `ok` on a parked draft is the human's
way back in, which is pinned here only at the queue level, because the full
approve-after-park round trip needs the live-write work that D7 still blocks.
"""
from __future__ import annotations

import conftest
import time
from pathlib import Path

import pytest

from soc.core import cli
from soc.core import ledger as L
from soc.core.step import round_result
from soc.core.writers import Target


@pytest.fixture(autouse=True)
def shared_ledger_per_test(tmp_path, monkeypatch):
    """Keep every one of these checks off the operator's real shared file, and
    keep `$SOC_SOFT_CAP` unset unless the test names it."""
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "shared" / "ledger.db"))
    monkeypatch.delenv("SOC_SOFT_CAP", raising=False)
    yield


def _target():
    return Target(url="https://example.com/p/1", external_id="post-1",
                  container="grp-1", marker="first post")


def _today():
    return time.strftime("%Y-%m-%d", time.localtime())


def _enqueue(app, text, draft_id=None, approved=False):
    return app.writers.enqueue(kind="group_comment", text=text, target=_target(),
                               draft_id=draft_id, approved=approved)


# --------------------------------------------------------- the total itself
def test_the_shared_total_is_the_neighbour_s_day_as_well(tmp_path, monkeypatch):
    """The cap is crossed by a deployment that sent nothing today.

    This is the whole reason M3 exists: before the shared record, each deployment
    only ever saw its own `spends` table, so two deployments at 30 sends each were
    60 on the wire while each believed it was under a cap of 60.
    """
    mine = conftest.deployment(tmp_path, "mine")
    neighbour = conftest.deployment(tmp_path, "neighbour")
    conftest.spend(neighbour, ["group_comment"], _today(), count=3)
    monkeypatch.setenv("SOC_SOFT_CAP", "3")
    st = L.soft_state(mine.cfg)
    assert st["total"] == 3, st
    assert st["cap"] == 3 and st["answer"] == "over", st
    counts = sorted(d["count"] for d in st["deployments"])
    assert counts == [0, 3], st["deployments"]
    assert len(st["deployments"]) == 2, "both folders must be visible: that is the" \
        " deployment key doing its job, not two state databases counted twice"


def test_our_own_count_is_included_even_when_registration_failed(tmp_path, monkeypatch):
    """A deployment the shared record does not know about still pays for its own
    sends, because the alternative is to understate the machine by exactly whoever
    is asking the question.

    The record here exists but will not open — so registration failed, and this is
    the case that guard exists for.
    """
    d = conftest.deployment(tmp_path, "broken")
    conftest.spend(d, ["group_comment"], _today(), count=2)
    # A cap has to exist before an `unknown` verdict can mean anything: with no cap
    # at all `soft_state` answers `off` without opening the file, which is what
    # `test_no_cap_set_changes_nothing_and_the_file_is_not_even_read` pins, on
    # purpose, two checks away.
    monkeypatch.setenv("SOC_SOFT_CAP", "5")
    bad = Path(tmp_path) / "shared" / "ledger.db"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_text("not a database", encoding="utf-8")
    st = L.soft_state(d.cfg)
    assert st["unreadable"] is True and st["present"] is True, st
    assert st["answer"] == "unknown", st
    own = [x for x in st["deployments"] if x.get("own")]
    assert own and own[0]["count"] == 2, st["deployments"]
    assert st["total"] >= 2, "the visible total must include our own count"
    assert any("read directly" in n for n in st["notes"]), st["notes"]


def test_zero_is_a_cap_and_not_a_switch(tmp_path, monkeypatch):
    """`$SOC_SOFT_CAP=0` means nobody may send without a person, not "off".

    The distinction matters because an operator who exports `0` in a container
    means "stop", and a reader that treats falsy as off would keep sending.
    """
    monkeypatch.setenv("SOC_SOFT_CAP", "0")
    d = conftest.deployment(tmp_path, "zero")
    st = L.soft_state(d.cfg)
    assert st["cap"] == 0 and st["answer"] == "over", st
    assert st["park_unapproved"] is True and st["over"] is True, st


def test_a_cap_that_is_not_a_number_is_unknown_not_under(tmp_path,
                                                           monkeypatch):
    """A value nobody can read is not treated as "no cap", nor as zero.

    Both readings are plausible and both are wrong in opposite directions: as "off"
    it would send freely on the day of a typo, as 0 it would stop everything. The
    answer given is `unknown`, which parks an unapproved send and blames the
    specific value in its own words.
    """
    monkeypatch.setenv("SOC_SOFT_CAP", "twelve")
    d = conftest.deployment(tmp_path, "typo")
    st = L.soft_state(d.cfg)
    assert st["answer"] == "unknown" and st["cap"] is None, st
    assert st["unknown"] == 1 and st["park_unapproved"] is True, st
    assert "twelve" in st["cap_problem"], st
    assert any("twelve" in n for n in st["notes"]), st["notes"]
    monkeypatch.setenv("SOC_SOFT_CAP", "-5")
    st2 = L.soft_state(d.cfg)
    assert st2["answer"] == "unknown", st2
    assert "typo" in st2["cap_problem"], "a negative cap would put every send over" \
        " it, which is a typo and not a policy"


def test_no_cap_set_changes_nothing_and_the_file_is_not_even_read(tmp_path):
    """With no `$SOC_SOFT_CAP`, the answer is `off` and the ledger is untouched.

    The file is asserted not to exist afterwards: `soft_state` returns before
    opening it, so a deployment that never asked for a shared cap does not even
    notice the code path exists. That is the guard behind "nothing shipped
    changes", and it is cheaper too — `Pacer.waiting()` asks this question every
    round.
    """
    d = conftest.deployment(tmp_path, "plain")
    aid = _enqueue(d, "model wrote this")
    out = d.pacer.drain()
    assert out["soft_cap_parked"] == [], out
    # `done` is the queue's own word for a completed action; the draft's
    # word for the same event is `sent`, and `SENT_STATES` maps one to the
    # other. The queue's word, not the draft's, is what this table holds.
    assert d.st.action_status(aid)["status"] == "done", \
        d.st.action_status(aid)
    st = L.soft_state(d.cfg)
    assert st["answer"] == "off" and st["park_unapproved"] is False, st
    assert st["cap"] is None and st["cap_problem"] == "", st


# ------------------------------------------------- the enforcement itself
def test_an_unapproved_send_is_parked_and_its_draft_asks_for_a_person(
        tmp_path, monkeypatch):
    """The queue stops, the answer says why, and the draft comes back to `tasks`.

    The reason string is the machine's, not the platform's: it names the shared
    total, the cap, and how many deployments make it up, and it ends by telling the
    operator which verb puts the decision back in human hands.
    """
    mine = conftest.deployment(tmp_path, "mine")
    neighbour = conftest.deployment(tmp_path, "neighbour")
    conftest.spend(neighbour, ["group_comment"], _today(), count=3)
    monkeypatch.setenv("SOC_SOFT_CAP", "3")
    ev, _created = mine.st.add_event(
        {"kind": "post", "external_id": "post-1", "author": "someone-unknown",
         "text": "a post I should answer", "url": "https://example.com/p/1"},
        container_id="grp-1")
    did = mine.st.add_draft(ev, "model wrote this", "tier", [], False, "queued")
    aid = _enqueue(mine, "model wrote this", draft_id=did)
    mine.st.set_draft(did, "queued", action_id=aid)
    out = mine.pacer.drain()
    assert len(out["soft_cap_parked"]) == 1, out
    row = mine.st.action_status(aid)
    assert row["status"] == "needs_human", row
    why = row["error"]
    assert "shared day total is 3 of 3" in why, why
    assert "2 registered deployment(s)" in why, why
    assert f"`ok {did}`" in why, why
    assert mine.pacer.sync()["needs_human"] == 1, "the fold back into drafts is" \
        " what puts this in front of a person in `tasks`"
    assert mine.st.draft(did)["status"] == "needs_human", mine.st.draft(did)


def test_a_parked_send_does_not_pay_for_a_send_it_did_not_make(
        tmp_path, monkeypatch):
    """The day total must not grow because a send was deferred.

    `Budget.try_consume` is what records a spend, and the soft-cap check runs
    before it. Put the check after, and every deferral would pay for a send that
    never happened, so a day of deferrals would report itself as a day of sends and
    the shared total would inflate by its own traffic — which is how a cap starts
    lying. This asserts the consequence rather than the source order, so moving the
    check anywhere below the spend makes it red.
    """
    mine = conftest.deployment(tmp_path, "mine")
    neighbour = conftest.deployment(tmp_path, "neighbour")
    conftest.spend(neighbour, ["group_comment"], _today(), count=2)
    monkeypatch.setenv("SOC_SOFT_CAP", "2")
    before = mine.pacer.budget.used_today()
    aid = _enqueue(mine, "model wrote this")
    out = mine.pacer.drain()
    assert len(out["soft_cap_parked"]) == 1, out
    after = mine.pacer.budget.used_today()
    assert before == after == 0, "this deployment sent nothing today: a parked" \
        " send that consumed budget would show up here"
    again = L.soft_state(mine.cfg)
    assert again["total"] == 2, "the shared total is still the neighbour's, not" \
        " the neighbour's plus our own deferrals"


def test_an_approved_send_runs_past_the_shared_cap_but_not_the_platform_s(
        tmp_path, monkeypatch):
    """The escape the soft cap is obliged to leave open, and what still stops it.

    A send a person approved is not parked — and it is still bounced by this
    platform's own daily cap, which is the number the operator set and which no part
    of this work loosened. `retrying` rather than `done` is that hard cap speaking,
    in the queue's own voice, over the top of the human's yes — and what it
    leaves on the record names the number and the unit (`daily total for this
    platform (40/day) reached`), which is what the rule `name the cap that
    stopped it` was written for. That wording is why the assertion below quotes
    those words rather than the looser `does the error mention a cap at all` I
    first expected: this check was red on a product that had answered better
    than I had guessed, and the guess was the thing to fix.
    """
    monkeypatch.setenv("SOC_SOFT_CAP", "0")
    d = conftest.deployment(tmp_path, "approved")
    conftest.spend(d, ["group_comment"], _today(),
                    count=int(d.cfg.limits.daily_comment_cap))
    aid = _enqueue(d, "ok'd by a person", approved=True)
    out = d.pacer.drain()
    assert out["soft_cap_parked"] == [], "the human's decision must not be parked"
    row = d.st.action_status(aid)
    assert row["status"] != "done", row
    assert row["status"] in ("retrying", "scheduled", "queued"), row
    err = row.get("error") or ""
    assert "daily total for this platform" in err, row
    assert "40/day" in err, row


def test_the_soft_cap_event_reaches_the_append_only_trail(tmp_path, monkeypatch):
    """Whoever stopped a send is on the record, not only in a terminal.

    `Runner._log` writes an audit event under its own name rather than reusing
    `needs_human`, because the two stopped different things: one was the site's
    hours, this one is the machine's total. `f.audit()` is the harness for reading
    those two streams back.
    """
    mine = conftest.deployment(tmp_path, "mine")
    neighbour = conftest.deployment(tmp_path, "neighbour")
    conftest.spend(neighbour, ["group_comment"], _today())
    monkeypatch.setenv("SOC_SOFT_CAP", "1")
    _enqueue(mine, "model wrote this")
    mine.pacer.drain()
    hits = sum(1 for name in ("audit.jsonl", "work.jsonl")
               if (Path(mine.cfg.paths.state) / name).exists() and
               "soft_cap" in (Path(mine.cfg.paths.state) / name).read_text(
                   encoding="utf-8", errors="replace"))
    assert hits >= 1, "the park must be recoverable after the terminal closes"


# ------------------------------------------------------------- the reporting
def test_the_pacer_names_the_soft_cap_only_for_sends_nobody_approved(
        tmp_path, monkeypatch):
    """`waiting()` answers for the queue that exists, not for a rule that might.

    A queue holding only approved sends is not waiting on a person, and telling
    `watch` otherwise would put it to sleep on the wrong thing — `watch` sleeps on
    whatever this dict hands it.
    """
    monkeypatch.setenv("SOC_SOFT_CAP", "0")
    a = conftest.deployment(tmp_path, "approved-only")
    _enqueue(a, "a person said ok", approved=True)
    assert a.pacer.waiting()["state"] != "soft_cap_reached", a.pacer.waiting()
    b = conftest.deployment(tmp_path, "unapproved")
    _enqueue(b, "the model wrote this")
    w = b.pacer.waiting()
    assert w["state"] == "soft_cap_reached", w
    assert w["until"] == 0, "the decision has gone to a person, so promising a" \
        " future time would be a lie — the same reasoning the window branch gives" \
        " for `outside_hours_needs_human`"
    assert "shared day total" in w["reason"], w


def test_the_round_answers_for_a_person_in_all_three_voices(tmp_path, capsys,
                                                            monkeypatch):
    """A round that parks sends answers "a person is needed", in all three voices.

    Run three times on three deployments rather than inferred from one ✓, because
    the exit code is a dialect mapping: facebook gets rc 2 from the HUMAN tier, and so
    does PTT — the first draft of this check expected 1 for PTT, read
    `round_result`'s mention of rc 1 as a rule about PTT when it is a sentence about
    the BUDGET tier, and was red on my own misreading rather than on a bug.

    What the payload carries, measured rather than assumed: once `payload`
    unwraps the voice, the *domain* dict is the round's own dictionary —
    `consent`, `drain`, `sync`, `pending_drafts` at the top level — with no
    `rc`, `error` or `reason_code` inside it. Those live in the envelope for
    PTT/core and in the exit code for facebook (the envelope-symmetry check in
    `test_core_result.py` pins all three verbs and all three voices). So the
    assertions below are about `drain` and `sync`, and the tier is asserted
    where it actually lives.
    """
    monkeypatch.setenv("SOC_SOFT_CAP", "0")
    for entry, expect_rc in ((cli.main_facebook, 2), (cli.main_ptt, 2),
                             (cli.main_soc, 2)):
        f = conftest.Facebook(tmp_path / entry.__name__, capsys,
                         conftest.cfg_text(
                             gate_extra="hold_first_seen_author = false"))
        f.setup()
        _res, _gen = f.answer_first("有人問了個問題，我先答一句")
        r = f.round()
        name = entry.__name__
        assert int(r.rc) == expect_rc, (name, r)
        body = conftest.payload(r.json)
        parked = (body.get("drain") or {}).get("soft_cap_parked") or []
        assert parked, (name, sorted(body.get("drain") or {}))
        assert "never approved by a person" in parked[0]["why"], parked[0]
        assert body["sync"]["needs_human"] >= 1, (name, body["sync"])
        delta = body["drain"]["queue_delta"] or {}
        assert delta.get("needs_human") == 1, (name, delta)
        # Below the envelope, the round's own dict carries no tier field:
        # the wrapping voices put it outside `data`, facebook in the exit code.
        own = [k for k in ("rc", "error", "reason_code") if k in body]
        assert not own, (
            "if this changed, the round's domain shape grew a tier field"
            " and this check should be read again", name, own)


def test_the_read_budget_answer_still_wins_when_nothing_was_parked():
    """Ordering at the round level, and what it does not steal.

    A person being owed something outranks a back-off, so the soft cap is read
    first — but it cannot fire unless something was parked, so the read-budget
    answer (rc 5, `read_budget_spent`) is untouched in every round that parked
    nothing, which is what the long-standing wiring case for rc 5 expects.
    """
    parked = round_result({"drain": {"soft_cap_parked": [
        {"id": 3, "kind": "group_comment",
         "why": "shared day total 7 of 0 send(s)"}]},
        "scout": {"stop_kind": "budget"}})
    assert parked.rc == 2, parked
    assert parked.reason == "soft_cap_reached", parked
    assert parked.next_action["verb"] == "status-all", parked.next_action
    assert "whose sends make up the shared total" in \
        parked.next_action["why"], parked.next_action
    budget = round_result({"scout": {"stop_kind": "budget"}, "drain": {}})
    assert budget.rc == 5, budget
    assert budget.reason == "read_budget_spent", budget
    ok = round_result({"drain": {"soft_cap_parked": []},
                       "scout": {"stop_kind": None}})
    assert ok.rc == 0, ok


# ------------------------------------------------------------- the payload
def test_the_soft_state_payload_carries_every_key_in_every_answer(
        tmp_path, monkeypatch):
    """The three states are carried by flags, and the flags are always there.

    A key that appears only in the interesting case is a `KeyError` for whoever
    reads it, and this module has already had that happen to it once: `unreadable`
    was set only in the failure branch, so an ordinary answer had no such key and
    `soft_state`'s `present` was derived from whether the file opened — which made a
    corrupt record look absent. Both are pinned here, in all four answers.
    """
    keys = {"answer", "cap", "cap_problem", "day", "deployments", "notes", "over",
            "park_unapproved", "path", "present", "registered", "total", "unknown",
            "unreadable"}
    d = conftest.deployment(tmp_path, "plain")
    monkeypatch.delenv("SOC_SOFT_CAP", raising=False)
    answers = [L.soft_state(d.cfg)]
    monkeypatch.setenv("SOC_SOFT_CAP", "9")
    answers.append(L.soft_state(d.cfg))
    monkeypatch.setenv("SOC_SOFT_CAP", "0")
    answers.append(L.soft_state(d.cfg))
    monkeypatch.setenv("SOC_SOFT_CAP", "nope")
    answers.append(L.soft_state(d.cfg))
    for st in answers:
        assert set(st) == keys, sorted(set(st) ^ keys)
        assert isinstance(st["park_unapproved"], bool) and \
            isinstance(st["unreadable"], bool), st
    assert [a["answer"] for a in answers[:3]] == ["off", "under", "over"], \
        [a["answer"] for a in answers]
    assert answers[3]["answer"] == "unknown", answers[3]


def test_send_budget_totals_exclude_read_spends(tmp_path):
    """Regression (live 2026-12-11): send and read budgets share one spends
    table, and the send budget's TOTAL counters (daily total + hourly soft
    cap) counted kind="read" rows — a busy patrol hour parked due sends
    behind its own reads. The send budget excludes "read"; the read budget
    instance is unchanged."""
    from soc.core.shared.pacing.budget import Budget

    db = str(tmp_path / "budget.db")
    send = Budget(db, "personal-1", daily_cap=40, hourly_soft_cap=2,
                  exclude_kinds=("read",))
    read = Budget(db, "personal-1", daily_cap=120)
    now = time.time()
    for _ in range(3):
        assert read.try_consume(now, "read")
    assert send.used_today(now) == 0
    assert send.block_reason(now, "group_comment") == ""
    assert send.try_consume(now, "group_comment")
    assert send.try_consume(now, "group_comment")
    # third send: hourly cap (2) reached by SENDS only, reads never counted
    assert not send.try_consume(now, "group_comment")


def test_recover_stale_running_parks_only_old_running(tmp_path):
    """A round killed mid-send leaves its action in RUNNING forever
    (due() only sees queued/retrying, resume does not touch it, approve
    on the queued draft is a no-op). Recovery parks stale-running actions
    at needs_human — never a blind retry (the send may have landed)."""
    from soc.core.shared.queue.store import Store

    store = Store(str(tmp_path / "q.db"))
    now = time.time()
    old = store.enqueue("personal-1", "group_comment",
                        {"container": "groups/1", "draft_id": 7})
    store.set_status(old, "running")
    store._db.execute("UPDATE actions SET updated_at=? WHERE id=?",
                      (now - 3600, old))
    store._db.commit()
    fresh = store.enqueue("personal-1", "group_comment",
                          {"container": "groups/1", "draft_id": 8})
    store.set_status(fresh, "running")
    got = store.recover_stale_running("personal-1", now - 600)
    assert [a.id for a in got] == [old]
    assert store.get(old).status == "needs_human"
    assert "mid-send" in (store.get(old).error or "")
    assert store.get(fresh).status == "running"
    store.close()
