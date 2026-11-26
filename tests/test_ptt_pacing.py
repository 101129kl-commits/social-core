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
runner in the commit after this one; until that commit exists, no check here
claims the pacer obeys a floor.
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

    fb2's shipped deployment sets its caps in `[limits]`, and the facebook pack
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
