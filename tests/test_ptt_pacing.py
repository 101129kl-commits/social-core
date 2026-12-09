"""PTT's pacing numbers have to reach the engine, not just the pack.

M1-a declared them, M1-c's writer and the atoms read the byte budgets, and both
PROTOCOL and the pack's own docstring said plainly that `pace_class()` and the
`[ptt]` intervals were declared but not consumed. A number nobody reads is a
promise nobody can keep, so this file is where those numbers start being
obeyed — one step at a time, with each step's claim stated at its size:

* the daily ceilings: `merge_caps` picks the operative number per kind from the
  human's `[limits.send_caps]` and the platform pack's `send_caps`, and keeps
  the provenance so a stopped send can name whose number it answered;
* one source per number: a pace class that names a dial must state the same
  number the dial declares (checked below, because a floor and its dial
  disagreeing is two sources for one quantity, and which one wins would depend
  on which code path asked).

The per-kind interval floors and the `immediate` class are wired through the
runner, and here the machine is run rather than sampled: the last check builds
its runner out of `Pacer.build_runner()` so the seam itself is proven wired, then
asks the queue what it does with the answer — a second send waits, is never
charged an attempt for waiting, and goes once the wait has passed. A number
nobody reads is a promise nobody can keep; the checks above are about the
number, this one is about the reading.
"""
from __future__ import annotations

from soc.core import packs
from soc.core.pacer import merge_caps


def test_the_tighter_number_wins_and_keeps_its_provenance():
    caps, total, origin = merge_caps({"push": 5, "post": 9}, 40,
                                     {"push": 20, "post": 3, "total": 30},
                                     "ptt")
    # the human is tighter on push, the platform is tighter on post, and each
    # keeps the name of whoever set it
    assert caps == {"push": 5, "post": 3}, caps
    assert total == 30, "the pack's platform-wide day is the tighter total"
    assert origin == {"push": "[limits]", "post": "[ptt]", "total": "[ptt]"}, origin

    # a human's tighter total is not erased by a bigger pack total
    caps2, total2, origin2 = merge_caps({}, 25, {"total": 30}, "ptt")
    assert total2 == 25 and origin2["total"] == "[limits]", (total2, origin2)

    # and a kind nobody capped stays uncapped: adding a platform ceiling for the
    # kinds a platform names must not invent ceilings for the ones it does not
    caps3, total3, _o = merge_caps({"comment": 12}, None, {"push": 20}, "ptt")
    assert caps3 == {"comment": 12, "push": 20}, caps3
    assert total3 is None


def test_a_facebook_deployment_gains_no_caps_because_its_pack_declares_none():
    """The no-op half of the same law, pinned so it cannot rot quietly.

    facebook's shipped deployment sets its caps in `[limits]`, and the facebook pack
    declares no knobs at all — so folding the pack's ceilings into the pacer
    changes nothing for it. If somebody later gives that pack a `send_caps`,
    this check goes red on purpose: the shipped deployment's daily behaviour
    would then be coming from a table nobody was shown, and that has to be a
    decision someone makes in the open, not a side effect of a refactor here.
    """
    table = packs.knob_table("facebook")
    assert table in ({}, None), (
        f"the facebook pack now declares knobs {sorted(table)} — the no-op "
        "claim below has to be re-read, not re-asserted")
    vals = packs.knob_values("facebook", None)
    caps, total, origin = merge_caps({"comment": 12}, 40,
                                     vals.get("send_caps") or {}, "facebook")
    assert caps == {"comment": 12}, caps
    assert total == 40
    assert origin == {"comment": "[limits]", "total": "[limits]"}, origin


def test_zero_and_junk_from_either_side_are_skipped_not_coerced():
    caps, total, _origin = merge_caps({"push": "five"}, "x",
                                      {"push": 0, "post": "", "mail": 4},
                                      "ptt")
    assert caps == {"mail": 4}, caps
    assert total is None, (
        "an unreadable human total must become no total, not zero — a zero read "
        "as a cap would stop every send in the name of a number nobody wrote")


def test_a_pace_class_floor_and_the_dial_it_names_are_one_number():
    """`gap_knob` names where the floor's number comes from; the floor may not
    then carry a different number of its own.

    A row with an empty `gap_knob` is the pack saying: this floor was justified
    by the reference, but the pack has no dial for it yet, so the number lives
    in the class only. That is recorded, not silently allowed — adding a dial is
    a decision about what an operator may turn, not a cleanup.
    """
    from soc.platforms import ptt as ptt_pack

    knobs = ptt_pack.Pack.knobs()["ptt"]
    rows = ptt_pack.Pack.pace_class()
    dialless = []
    for kind, row in sorted(rows.items()):
        knob = str(row.get("gap_knob") or "")
        if not knob:
            dialless.append(kind)
            continue
        assert knob in knobs, (
            f"{kind}: pace_class names a dial {knob!r} the pack never declares")
        assert int(row["gap_s"]) == int(knobs[knob]["default"]), (
            f"{kind}: floor {row['gap_s']} disagrees with [{knob}] = "
            f"{knobs[knob]['default']} — two sources, one number")
    assert dialless == ["mail", "money", "reply"], (
        f"which kinds still have a floor with no dial is a claim about the pack; "
        f"got {dialless}")

def test_the_pack_answer_reaches_the_pacer_and_the_runner(tmp_path):
    """A dial an operator can turn, and a floor the engine can be shown to know.

    Two halves are checked together because the law is one sentence: the pack
    answers, the pacer asks. Checking only one of them leaves a gap where a
    declared number and an ignored number look identical from the file.
    """
    from pathlib import Path

    from soc.core import config as config_mod
    from soc.core.pacer import Pacer
    from soc.core.packs import pace_classes
    from soc.core.state import State

    root = Path(__file__).resolve().parents[1]

    # the accessor's own law: no classes is a real answer, an unknown pack is a
    # silence that must not raise, and the core reads modes literally
    assert pace_classes("facebook") == {}, (
        "facebook must still ship no pace classes, or facebook's ruler is no longer "
        "the whole rule for it")
    assert pace_classes("nosuchpack") == {}, (
        "an unknown platform contributes nothing here; the one place that "
        "judges a typo stays the place that already says so")
    pc = pace_classes("ptt")
    assert pc["push"]["gap_knob"] == "min_push_gap_s", pc["push"]
    assert pc["post"]["mode"] == "immediate", pc["post"]

    cfg = config_mod.load(str(root / "config" / "ptt.example.toml"),
                          state=str(tmp_path / "st"))
    st = State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
    p = Pacer(cfg, st)
    assert p.pace_floor("push") == (30.0, False), p.pace_floor("push")
    assert p.pace_floor("comment") == (30.0, False), (
        "the core's own spelling of the same act must not be told 'unknown'")
    assert p.pace_floor("post") == (600.0, True), p.pace_floor("post")
    assert p.pace_floor("nosuchkind") == (0.0, False)
    assert p.pace_floor("") == (0.0, False)

    # the dial, not the class, is what an operator turns: the shipped example
    # plus one extra line has to change the floor it answers, or the file is
    # decoration
    text = (root / "config" / "ptt.example.toml").read_text(encoding="utf-8")
    text = text.replace("require_read_back = true",
                        "require_read_back = true" + chr(10) + "min_push_gap_s = 45",
                        1)
    (tmp_path / "c.toml").write_text(text, encoding="utf-8")
    cfg2 = config_mod.load(str(tmp_path / "c.toml"), state=str(tmp_path / "st2"))
    p2 = Pacer(cfg2, State(cfg2.paths.db, tz=cfg2.tz, platform=cfg2.platform))
    assert p2.pace_floor("push") == (45.0, False), p2.pace_floor("push")
    assert p2.pace_floor("post") == (600.0, True), (
        "the push dial must not leak onto the 發文 floor")


def test_the_floor_only_ever_raises_the_wait_and_immediate_keeps_it():
    """The whole scheduling decision, asked without a database or a provider.

    Three lines inline in a send loop is where a rule like this hides, so the
    rule is a function and the loop calls it.
    """
    from soc.core.shared.queue.runner import next_pace_time as nxt

    # 100 + max(42, 0): an earlier draft of this line expected 140, which was my
    # arithmetic, not the code's — the failure was in the test, so the test was
    # fixed and the function was left alone
    assert nxt(100.0, 42.0) == 142.0, "facebook's ruler alone: nothing was added"
    assert nxt(100.0, 42.0, 30.0) == 142.0, (
        "a floor lower than the ruler must not shorten facebook's wait")
    assert nxt(100.0, 5.0, 30.0) == 130.0, (
        "a site interval the ruler happened to roll under is not a licence")
    assert nxt(100.0, 900.0, 600.0, True) == 700.0, (
        "an immediate act drops the random sample, never the floor")
    assert nxt(100.0, 1500.0, 30.0, False) == 1600.0

    # and the wiring stays a wiring: the queue's own answer when no pack speaks
    from soc.core.shared.queue.runner import Runner

    assert "pace_floor" in Runner.__init__.__code__.co_varnames, (
        "the runner must keep a pack floor as an optional seam; without it facebook "
        "and every packless platform take the old path unchanged")


def test_the_queue_itself_waits_for_the_floor_and_then_lets_the_work_go(
        tmp_path):
    """The floor is not an answer the pacer gives only when asked nicely.

    Every check above this one samples a function. This one runs the machine: a
    runner built by `Pacer.build_runner()` (so the seam is proven wired, not
    merely available), a sampler whose draw is known, a clock that does not move,
    and a writer that only records. Three claims, none of which was verifiable
    before this commit — the floor raises the stored wait when the ruler rolled
    under it; the queue refuses a second send before that wait has passed; and
    the wait is a delay, not a deletion, so the work goes once it has elapsed.

    Two clocks had to be pinned, not one, and the check learned that by going red
    rather than by reading: `Store` keeps its own `_now_fn`, and `pace_until`
    deletes whatever it judges expired. A frozen runner clock sitting on a live
    store clock made the stored wait look as if it had already ended — the exact
    shape of mistake this check exists to make impossible. In production both
    objects receive the wall clock, so nothing here changes what a real
    deployment does; a test that injects one clock has to inject it everywhere.
    """
    from pathlib import Path
    from types import SimpleNamespace

    from soc.core import config as config_mod
    from soc.core.pacer import Pacer
    from soc.core.shared.queue.store import DONE, Store
    from soc.core.state import State

    root = Path(__file__).resolve().parents[1]
    cfg = config_mod.load(str(root / "config" / "ptt.example.toml"),
                          state=str(tmp_path / "st"))
    st = State(cfg.paths.db, tz=cfg.tz, platform=cfg.platform)
    clock = {"t": 1700000000.0}
    sent = []

    def executor(action):
        sent.append(action.kind)
        return "sent"

    store = Store(str(cfg.paths.db), now_fn=lambda: clock["t"])
    pac = Pacer(cfg, st, writers=SimpleNamespace(executor=executor), store=store,
                now_fn=lambda: clock["t"],
                sampler=SimpleNamespace(sample=lambda: 10.0))
    # The deployment's active-hours window is a different rule with its own
    # checks (test_pacing_layers), and a fixed epoch from 2023 is neither inside
    # nor outside it in a way this file wants to depend on. Neutralising it
    # keeps a red result pointing at exactly one thing: the floor.
    pac.window = None
    runner = pac.build_runner()
    assert runner.pace_floor == pac.pace_floor, (
        "the pack floor must reach the runner that was built, not merely the "
        "Pacer that could build it")

    assert pac.store is store, (
        "one queue, one database: the wait the runner writes and the wait the "
        "queue reads must be the same object's answer, not two objects that "
        "happen to share a file")
    a1 = store.enqueue(cfg.identity, "push", {"text": "greeting"})
    a2 = store.enqueue(cfg.identity, "push", {"text": "second greeting"})
    # enqueue stamps "due now" from the real wall clock; this check answers to a
    # fixed one, so both rows are made due by hand — the same move test_wiring.py
    # already makes for its window check
    store.reschedule(a1, 0.0, bump_attempt=False)
    store.reschedule(a2, 0.0, bump_attempt=False)

    assert runner.run_once() is True, "the first send goes"
    assert sent == ["push"], sent
    until = store.pace_until(cfg.identity)
    assert abs(until - (1700000000.0 + 30.0)) < 0.01, (
        "the site floor (30) beats the drawn sample (10): a floor that only ever "
        "raises is exactly what a site interval has to be")

    assert runner.run_once() is False, (
        "the same instant, the floor not reached: the queue must not send")
    row = store.get(a2)
    assert row.attempts == 0, (
        "waiting for a pacing floor must not burn an attempt — the same law "
        "test_wiring.py defends for the active-hours window, and a refactor "
        "that moved the pace check after dispatch would silently charge one")
    assert store.get(a1).status == DONE, (
        "the first send is not unmade by the second one waiting")

    clock["t"] = until + 1.0
    assert runner.run_once() is True, (
        "the wait ends and the work was never dropped; that difference is the "
        "whole reason a pacing hold is not a deletion")
    assert sent == ["push", "push"], sent
