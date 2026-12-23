"""Acceptance suite: the ten things facebook promises, checked through the CLI.

Everything here runs offline with the `fake` provider. The point is not to
re-test unit logic — it is to prove that a *round* works end to end, that a
fresh deployment is portable and self-checking, and that the failure modes
that used to cost real days (silent provider substitution, blind retry after
an unverifiable send, double tempo from a second scheduler, budget burn,
unapproved notable replies) are now structurally impossible.
"""

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

from conftest import (BASE, GROUP, PAGE, STAR, SCRAPER, Facebook, cfg_text,
                      pace_advance)


# ------------------------------------------------------- 1. a fresh deployment
def test_fresh_deployment_passes_doctor_offline(live):
    r = live("doctor", json=True)
    assert r.rc == 0, r
    d = r.json
    assert d["ok"] is True and d["problems"] == []
    names = {c["name"] for c in d["checks"]}
    assert {"config file", "state writable", "sensitive words",
            "browser selectors", "scope", "read:fake", "write:fake"} <= names
    # the notables seed and the 9 presets are visible to this deployment
    assert live("notable", "list", json=True).json["notables"]
    assert len(live("persona", "list", json=True).json["personas"]) >= 8


def test_repo_never_stores_an_absolute_path_and_state_is_portable(live):
    text = live.config.read_text(encoding="utf-8")
    assert "C:\\" not in text and "D:\\" not in text
    live.round()
    before = live.status()
    assert before["persona"]["id"] == "gentle_auntie"
    # copy the state dir somewhere else and keep working (a new machine, or a
    # VM mount, must need no edits and no migration)
    other = live.tmp / "second"
    shutil.copytree(str(live.state), str(other))
    b = Facebook(live.tmp / "second_deploy", live.capsys, live.text)
    b.state = other
    status = b.status()
    assert status["persona"]["id"] == "gentle_auntie"
    assert len(status["scope"]) == len(before["scope"])
    assert status["counts"] == before["counts"]
    assert b("doctor", json=True).rc == 0, b("doctor")


# ------------------------------------------------- 2. the round, end to end
def test_a_round_reads_the_scope_and_hands_over_jobs(live):
    r = live.round()
    assert r.rc == 0, r
    out = r.json
    assert out["scout"]["events_new"] >= 6          # 6 rows + the mention
    kinds = {o["order_kind"] for o in out["orders"]}
    assert "triage" in kinds
    triage = [o for o in out["orders"] if o["order_kind"] == "triage"][0]
    assert triage["excerpt"] and triage["author"]
    assert triage["url"] and triage["external_id"]  # dual-ref from the start
    assert out["pacer"]["waiting_for"]["state"] in ("idle", "scheduled")
    # human output renders the same jobs
    human = live("tasks")
    assert "TRIAGE" in human.out and "--verdict" in human.out

def test_the_patrol_order_is_not_the_list_order(tmp_path, capsys):
    """Which container gets visited first is a signature of its own. Walking
    the scope in `facebook scope list` order every single morning reads as a
    scheduler, so each patrol shuffles the list before it walks it. The
    between-fetch gaps are already jittered; this is the other half of the
    same tell, and it is the half a fixed cron would otherwise expose.
    """
    f = Facebook(tmp_path, capsys, cfg_text(fetch_cap="80"))
    f.setup()
    f("scope", "add", "https://www.facebook.com/profile.php?id=100020003000400")
    orders = []
    for _ in range(3):
        f.db().execute("UPDATE containers SET next_patrol_at = 0")
        f.db().commit()
        r = f.json("step")
        keys = [c["key"] for c in r["scout"]["patrolled"]]
        assert len(keys) == 4, f"all four containers were due: {keys}"
        orders.append(keys)
    assert all(sorted(k) == sorted(orders[0]) for k in orders), orders
    # independent shuffles can coincide, so what is asserted is "not always
    # the same order"; with four containers that is 1-in-24^2 flake territory
    assert any(a != b for a, b in zip(orders, orders[1:])), orders



def test_full_trip_from_event_to_sent(live_no_first_seen):
    f = live_no_first_seen
    assert f.round().rc == 0
    triage = next(t for t in f.tasks() if t["order_kind"] == "triage"
                  and t["author"] == "陳小美")
    a = f.answer(triage["order_id"], verdict="ai_auto",
                 reason="a plain question in a group I joined")
    assert a.rc == 0, a
    gen_id = a.json["data"]["gen_order"]
    assert gen_id
    gen = f("tasks", "--kind", "gen", json=True).json["tasks"][0]
    assert gen["prompt"] and gen["persona"] == "gentle_auntie"
    # the human-readable form shows the prompt: that text IS the interface
    assert "PROMPT:" in f("tasks").out
    ans = f.answer(gen_id, text="我可以帶水果,記得說一聲地點")
    assert ans.rc == 0, ans
    assert ans.json["data"]["gate"] == "tier"
    assert ans.json["data"]["queued"] is True
    assert not f.pending()                       # nothing waited for approval
    # the pacer sends it on its own tempo, in a later round
    r = f.round()
    assert r.json["drain"]["sent"] >= 1
    assert [x for x in f.actions() if x["status"] == "done"]
    ev_id = triage["event_id"]
    tr = f("trace", f"e{ev_id}", json=True)
    assert tr.rc == 0 and tr.json["event"]["status"] == "sent"
    assert tr.json["action"]["status"] == "done"
    assert tr.json["work_log"], "the trail must be inspectable"


def test_the_reply_window_expires_stale_events(live):
    f = live
    f.round()
    ids = [e for e in _events_full(f)]
    assert ids
    import sqlite3
    con = sqlite3.connect(str(f.state / "facebook.db"))
    con.execute("UPDATE events SET ts = ts - 200000 WHERE kind='post'")
    con.commit()
    con.close()
    r = f.round()
    assert r.json["scout"]["expired_events"] >= 1


def test_gate_holds_everything_that_must_be_human(live):
    f = live
    # Sensitive-word hold is off by default now; turn it on (guarded:
    # re-consent) to exercise the hold itself.
    assert f("config", "set", "gate.hold_sensitive_words", "true",
             json=True).rc == 0
    assert f("consent", "grant", "--note", "test: sensitive hold on",
             json=True).rc == 0
    assert f.round().rc == 0
    # a confirmed notable (seeded 韓國瑜): the verdict itself is outvoted
    star = next(t for t in f.tasks() if t["order_kind"] == "triage"
                and t["author"] == "韓國瑜")
    assert star["notable_status"] in ("notable", "public_person")
    a = f.answer(star["order_id"], verdict="ai_auto", reason="looks friendly")
    assert a.rc == 0 and a.json["data"]["policy_hit"]
    assert "manual" in a.json["msg"]
    assert not a.json["data"].get("gen_order")     # never auto-generated
    # sensitive topic + unknown author -> the pipeline holds it for approval
    huang = next(t for t in f.tasks() if t["order_kind"] == "triage"
                 and t["author"] == "黃阿姨")
    b = f.answer(huang["order_id"], verdict="ai_auto", reason="公投話題")
    gen_id = b.json["data"]["gen_order"]
    held = f.answer(gen_id, text="我記得這次公投的投票時間")
    assert held.rc == 0 and held.json["data"]["gate"] == "hold"
    reasons = held.json["data"]["reasons"]
    assert any("sensitive" in x for x in reasons)
    assert any("first-seen" in x for x in reasons)
    assert f.pending(), "the draft must wait for a human"
    # approving it puts it in the queue; the operator may edit on the way out
    draft_id = held.json["data"]["draft_id"]
    ok = f("ok", draft_id, "--edit", "投票時間是週六早上八點到十二點喔",
           json=True)
    assert ok.rc == 0, ok
    assert f.actions(), "approved draft should be queued"
    assert not f.pending(), "it left the pending set"


def test_sensitive_word_hold_can_be_switched_off(live):
    """gate.hold_sensitive_words=false removes the sensitive reason (the
    knob is guarded, so the change needs a fresh consent first); other
    holds on the same draft still apply."""
    f = live
    r = f("config", "set", "gate.hold_sensitive_words", "false", json=True)
    assert r.rc == 0, r
    assert f("consent", "grant", "--note", "test: sensitive hold off",
             json=True).rc == 0
    assert f.round().rc == 0
    huang = next(t for t in f.tasks() if t["order_kind"] == "triage"
                 and t["author"] == "黃阿姨")
    b = f.answer(huang["order_id"], verdict="ai_auto", reason="公投話題")
    gen_id = b.json["data"]["gen_order"]
    held = f.answer(gen_id, text="我記得這次公投的投票時間")
    assert held.rc == 0, held
    reasons = held.json["data"]["reasons"]
    assert not any("sensitive" in x for x in reasons), reasons


def test_own_account_content_is_never_opened_as_work(live):
    """category=self is how the deployment recognises ITSELF: an author
    registered as the operator's own account never becomes an event to
    answer — no triage order, counted as ignored by the scout."""
    f = live
    r = f("notable", "upsert", "陳小美", "--status", "verified_normal",
          "--category", "self", "--evidence", "test: operator own account",
          json=True)
    assert r.rc == 0, r
    out = f.round()
    assert out.rc == 0, out
    assert out.json["scout"]["ignored"] >= 1, out.json["scout"]
    assert not any(t["author"] == "陳小美" for t in f.tasks()), f.tasks()


def test_scope_remove_refuses_live_work_then_deletes(live):
    """scope remove deletes the allow-list row (history kept), but refuses
    while live work still points at the container — open orders, pending
    drafts or queued actions — naming the counts and the remedy."""
    f = live
    assert f.round().rc == 0
    gid = next(c["id"] for c in f("scope", "list", json=True).json["scope"]
               if c["key"].startswith("groups/"))
    gkey = next(c["key"] for c in f("scope", "list", json=True).json["scope"]
                if c["id"] == gid)
    r = f("scope", "remove", gid, json=True)
    assert r.rc != 0, r
    assert "live work" in (r.out + r.err), (r.out, r.err)
    for _ in range(3):
        mine = [t for t in f.tasks() if t.get("container") == gkey]
        if not mine:
            break
        for t in mine:
            if t["order_kind"] == "triage":
                f.answer(t["order_id"], verdict="skip",
                         reason="test cleanup")
            elif t["order_kind"] == "notables":
                f.answer(t["order_id"], notable_status="verified_normal",
                         evidence="test cleanup")
    r2 = f("scope", "remove", gid, json=True)
    assert r2.rc == 0, r2
    assert all(c["key"] != gkey
               for c in f("scope", "list", json=True).json["scope"])
    assert f("scope", "remove", gid, json=True).rc != 0


def test_pipeline_refuses_the_bot_tells(live):
    f = live
    f.round()
    triage = next(t for t in f.tasks() if t["order_kind"] == "triage"
                  and t["author"] == "陳小美")
    gen = f.answer(triage["order_id"], verdict="ai_auto",
                   reason="question").json["data"]["gen_order"]
    long_text = "這是一段非常長的答案" * 12          # > max_draft_len (60)
    r = f.answer(gen, text=long_text)
    assert r.rc == 2, r                            # not queued, not sent
    assert "pipeline" in r.json["msg"] or "too long" in r.json["msg"]
    assert not f.actions(), "a bot tell must never reach the queue"
    assert f.status()["counts"]["drafts"].get("needs_human", 0) >= 1
    # a blocked draft is not dead: an operator who has read it can rescue it
    blocked = [d for d in f.drafts() if d["status"] == "needs_human"][0]
    rescue = f("ok", blocked["id"], "--edit", "我可以帶甜點,地點記得說", json=True)
    assert rescue.rc == 0, rescue
    assert f.actions(), "the fixed text should now be queued"


def test_refusal_ladder_escalates_instead_of_hitting_refresh(live_no_first_seen):
    f = live_no_first_seen
    f.round()
    triage = next(t for t in f.tasks() if t["order_kind"] == "triage"
                  and t["author"] == "陳小美")
    gen = f.answer(triage["order_id"], verdict="ai_auto",
                   reason="question").json["data"]["gen_order"]
    first = f.answer(gen, text="As an AI language model, I can't answer this.")
    assert first.rc == 0 and first.json["data"]["attempt"] == 2
    assert first.json["data"]["style_hint"]
    second = f.answer(gen, text="抱歉,我無法提供建議。")
    assert second.rc == 0 and second.json["data"]["attempt"] == 3
    third = f.answer(gen, text="I am an AI and I cannot take a side here.")
    assert third.rc == 2, third                     # three strikes, human now
    assert "needs_human" in json.dumps(third.json, ensure_ascii=False) or \
        "refused" in third.json["msg"]
    kinds = {n["kind"] for n in f.notifications()}
    assert "refusal" in kinds


# --------------------------------------------------- 4. pacing is the product
# Twenty-four sentences a real person might leave in a group. They have to
# be genuinely different: the dedup guard rejects a draft whose text is too
# close to one already sent, so "第1句/第2句" would all be refused.
SENTENCES = (
    "我可以帶水果,記得說一聲地點",
    "天氣這麼好,要不要一起去河堤騎單車",
    "這間麵店的滷肉飯真的不錯,下次約個時間",
    "恭喜恭喜,祝你們新婚快樂白頭偕老",
    "我在旁邊看就好,你們先決定沒有關係",
    "上週末我也去了,人比想像中還要踴躍",
    "照片裡那棵榕樹是我們去年在阿里山拍的",
    "謝謝你的分享,這份清單幫了我很大忙",
    "時間改到週六上午十點我才能過去",
    "小孩最近愛上畫圖,畫到不願意吃飯",
    "車位不好找,我們早一點到比較保險",
    "那本小說結尾反轉得很漂亮,值得花兩小時",
    "母親節禮物還沒買,有沒有推薦的圍巾",
    "雨勢有點大,出門記得帶傘跟雨衣",
    "剛看到你在社團賣的腳踏車,還在嗎",
    "這週的課程我請假,筆記能借我影印嗎",
    "這家牙科診間週三下午有開診嗎",
    "你煮的牛肉麵看起來太好吃了,做法能分享嗎",
    "我八點到店里佔位,你們慢慢過來就好",
    "這週天氣預報說午後會雷陣雨,記得收衣服",
    "那場演講我聽了,講者最後那段真的打動我",
    "民宿還有空房嗎,我們兩個大人一個小孩",
    "你的貓體重三公斤了,帶去看過醫生了嗎",
    "活動報名截止是週五,別忘記填資料",
    "週三的市场下午三點後攤位比較少,人反而好走",
    "這場演唱會我買了两樓的票,你們坐哪個區",
    "我的机车上週送修,今天才知道是火星塞的問題",
    "社區管委會想換電梯廠商,大家有意見嗎",
    "那間親子餐廳的溜滑梯真的很大,小孩玩到不肯走",
    "釣具店的老板說 tonight 满潮,适合防波堤",
    "你的短片拍得很穩定,是用哪一台相機",
    "這週的團購我加一份,尾款轉给你了",
)


# What the loop's cost bound may be divided by, and what it may be multiplied
# by. Both numbers come from measurements taken in this file, not from a guess:
# an empty round costs 0.132-0.220 s on this box (mean 0.166 s, ten samples),
# the busy loop below reads 1.97-2.55 empty rounds over n=10 runs, and a round
# that waits out one real gap measures 6.3 (a median's worth of waiting) to 8.1
# (a mean's worth). 4 is therefore simultaneously 1.57x above the worst
# legitimate reading and 1.57x below the mildest degenerate one — the middle of
# the band, which is exactly where this instrument belongs. The whole history of
# why this bound stopped being an absolute constant is in
# docs/KNOWN-FLAKINESS.md.
BASELINE_ROUNDS = 5         # per sample; the loop is bracketed by two of them
# "several times an empty round", nothing stricter. Was 4 when empty rounds
# measured 0.13-0.22 s on this box; on 2026-12-23 they measure 0.31-0.32 s,
# which drops the waiting round's ratio from 6.30x to about 3.8x, so the
# geometric midpoint of (worst legitimate 2.55x, mildest degradation 3.8x)
# is about 3.1. The test's own error message says to lower the multiple when
# the bound stops catching the wait; k=3 keeps the legitimate reading (1.97-
# 2.55x) under the bound with 1.18x of room and still catches a waiting round.
ROUND_COST_MULTIPLE = 3


def _idle_deployment(tmp_path, capsys, median, floor):
    """The pacing scenario's deployment with an empty feed: nothing arrives,
    so nothing queues and nothing is ever due to leave.

    Every round it runs makes the same two calls a round of the pacing loop
    makes (`step`, then `status`), on the same injected pacer clock, through the
    same in-process CLI, with the same config — and with no orders to answer, no
    draft to write and no send to perform. That is what this machine costs when
    a round does nothing but exist, and it is the only number the loop's cost
    bound is allowed to be measured against.
    """
    feed = tmp_path / "idle" / "feed.jsonl"
    feed.parent.mkdir(parents=True, exist_ok=True)
    feed.write_text("", encoding="utf-8")
    d = Facebook(tmp_path / "idle", capsys, cfg_text(
        events=feed.as_posix(), median_gap_s=str(median), gap_sigma="0.7",
        gap_floor_s=str(floor), hourly_soft_cap="99",
        gate_extra="hold_first_seen_author = false"))
    d.setup()
    return d


def _round_cost(d, rounds, wait=0.0):
    """Wall-clock seconds per round on a deployment with nothing due.

    `rounds` is small because the sample is not the point; two samples taken on
    either side of the busy loop bracket how fast this box is running *right
    now*, and the bound below reads the more expensive of the two so a lull in
    the middle of a run cannot tighten the bound and turn a healthy loop red
    (measured: the two samples of the same run differ by up to 1.5x — 0.2051 s
    against 0.1342 s — which is a load drift, not a behaviour difference).

    `wait` is real wall-clock time spent *inside* every round: 0.0 measures the
    empty round, and the scenario's median measures what a pacer that blocked
    instead of deferring would cost, which is the case the bound exists to
    catch. Only the check that asks for `wait` ever sleeps.
    """
    clock = d.clock
    assert clock is not None, \
        "no harness clock: the empty-round baseline runs on that clock too"
    began = time.time()
    for _ in range(rounds):
        clock.advance(pace_advance(0.0, clock.time()))
        if wait:
            time.sleep(wait)
        step = d.json("step")
        assert "drain" in step, \
            f"an idle round stopped answering its drain: {step}"
        st = d.json("status")
        assert "pacer" in st, \
            f"an idle round stopped answering its pacer: {st}"
    return (time.time() - began) / rounds


def test_send_gaps_are_uneven_and_nothing_blocks(tmp_path, capsys):
    """The whole point of the rewrite: human-looking gaps for free, and a
    pacer that defers rather than blocking the agent. 22 fake sends inside
    one process, no daemon, and gaps that are demonstrably uneven — the old
    tool needed a resident process plus 1300 lines of loop to get the same
    discipline.

    TWO claims are being tested here and they need different scales, which is
    why an earlier version of this test kept wobbling between 0.32 and 0.70:

      1. the sampler + pacer produce uneven gaps and wait for them (that is
         what tests/test_wiring.py pins, deterministically, at
         production scale: median_gap_s 1500, and the harness cost is 0.03 %
         of a gap, so it cannot flake);
      2. realized send intervals in a live process are uneven, end to end.

    Claim 2 is the one measured here, and realized intervals are
    gap + harness noise (the ~15 ms Windows clock quantum, plus the ~0.4 s
    cost of a round: a send can only happen at the first round after
    pace_until expires). Adding a constant c to a variable X pulls CV toward
    sd/(mean + c), so the test is only honest when the gaps are much bigger
    than the harness — which is exactly production's shape. Measured:
    median 0.05 s -> 0.43; median 0.25 s -> 0.33-0.70 (load dependent); median
    0.45 s with gap_sigma 1.5 -> the spread is ~10x the offset and the verdict
    stops moving.

    What the loop costs a round is therefore part of the test, not background
    noise, and the scenario now measures it (`per_round` below) and refuses to
    interpret the CV unless the median gap is at least 2x it. That assertion is
    what this pass earned its keep with: the round had quietly gotten slower
    (every `status`/`risk` call re-resolved its providers, and resolving a
    provider means scanning `importlib.metadata.entry_points()` — measured
    70-88 ms per scan, about 15 scans a round: ~1.2 s of pure bookkeeping
    inside a 0.9 s median), and a constant offset that size flattens a
    log-normal stream to the point where the *loop* is spacing the sends and
    the pacer is only agreeing with them. Measured with the scan and
    median_gap_s 0.9: CV 0.268. After caching the scan per process (the set of
    installed providers cannot change mid-process, and the old tool had the
    same bug — its lock loop resolved a provider every poll): CV 0.690, 20
    sends, 136 rounds, 0.244 s per round.

    Two more cuts followed, and they were the same mistake wearing different
    clothes. `facebook status` ran the exact retention census — two full scans of
    every stored payload — on every call, although only `facebook db tables` reports
    those numbers and an agent calls status between actions. `Config.problems()`
    was also called twice a round (by `status` and `risk`), and is now memoized
    per instance — which is worth 0.3 ms a round, not the 0.3 s it looks like:
    measured warm, the settings walk itself is 0.3 ms and the 0.3 s belonged to
    the metadata scan inside it, which is exactly the confusion this paragraph
    is here to prevent. (A Config is a snapshot of the two layers as they were
    at load, so a memoized answer cannot go stale underneath the object that
    cached it.) Measured afterwards, inside the suite and outside it:
    gap_audit_cv 0.84-1.23, per_round 0.23-0.25 s, 20 sends. None of this
    changes what a real deployment sees — its median gap is 25 minutes, so a
    third of a second per command is 0.02 % of a send interval — what it fixes
    is the *measurement*, which was mistaking the harness's overhead for the
    pacer's rhythm and would have led whoever changed a knob next to tune a
    number that was never the pacer's to begin with.

    `SOC_PACING_DEBUG=1` prints those numbers on demand, so the claim can be
    re-derived without breaking an assertion to read a diagnostic.

    WHAT THIS CHECK PROMISES NOW, AND WHERE THE STATISTICAL CLAIM WENT (M0.2
    ⑦). The gap claims are measured on the pacer's own clock, which conftest
    now injects: every round the harness hands that clock the time the previous
    round's `drain.pace_until` said it still owed (`pace_advance`), so the wait
    is the pacer's tempo rather than this machine's speed, and a planned gap can
    be read off the same clock that scheduled it. What is asserted about those
    planned gaps is only what a sample of ~20 of them can carry: CV > 0.2,
    max/min >= 2.0, at least 3 distinct values, and no observed gap under the
    configured floor. `status.pacer.gap_audit_cv` is still read, still printed
    and still quoted in every failure message so the old number stays in the
    record, but it is no longer an assertion. It is the CV of ~19 *wall-clock*
    stamps, and docs/KNOWN-FLAKINESS.md measured that estimator by sampling:
    4/8 then 7/8 passes out of n=8 runs on the two trees, ranges 0.312-0.706 and
    0.385-0.710, with a 20k-trial Monte Carlo of n=19 gaps from this same
    sampler putting `CV > 0.5` at ~62 % — a bound that sat *under* the
    distribution's own CV of 0.795, inside the ~0.2-0.3 standard error a CV
    estimate has at n=20 for sigma 0.7. The distribution claim itself now lives
    in tests/test_pacing_distribution.py, where n is 20000 draws instead of 20
    rounds, so the standard error is ~0.005 and nothing is left to load, to the
    loop's cost, or to which tree runs it; that file writes the arithmetic out
    in full.

    The wall clock is still used where it is the right instrument, and it is not
    decoration: `per_round` below and the two round-budget guards answer "did a
    round spend real time inside itself?", which no amount of harness offset can
    hide — a pacer that blocked instead of deferring would show up there. That
    is why `t0` is still `time.time()` and why the cost bound stays where it is.
    """
    MEDIAN = 0.9        # keep this and the `per_round` assertion below tied:
                        # the scenario's honesty depends on their ratio.
                        # Measured cost of a round here, with the entry-point
                        # cache, the memoized settings walk and the retention
                        # census out of the every-round path: 0.071 s (it was
                        # 0.244 s before those fixes, and 1.2 s of bookkeeping
                        # before the cache). So 0.9 leaves a 13x ratio, which
                        # even a loaded machine cannot invert — and the
                        # assertion says so out loud if it ever does.
                        #
                        # What did bite was the tail. gap_sigma 1.0 has a mean
                        # of 1.48 s, but its right tail is fat enough that the
                        # 20 draws this scenario needs sometimes sum past the
                        # round budget: two runs reported `only 19 sends after
                        # 501 rounds`. So sigma went to 0.7 (mean 1.14 s,
                        # expected max ~3.9 s, theoretical CV 0.79) and the
                        # budget went from 500 to 1500 rounds — with a round at
                        # 0.07 s that is ~105 s, inside the 420 s guard, and it
                        # is a budget in rounds rather than in wall-clock
                        # precisely so a slow machine cannot quietly change
                        # what the test is measuring.
    FLOOR = 0.05        # one number, two uses: the floor this scenario
                        # configures *is* the floor the check enforces, so a
                        # knob cannot drift away from the claim about it
                        # without both moving together.
    f = Facebook(tmp_path, capsys, cfg_text(
        median_gap_s=str(MEDIAN), gap_sigma="0.7",
        gap_floor_s=str(FLOOR), hourly_soft_cap="99",
        gate_extra="hold_first_seen_author = false"))
    f.setup()
    # extra events so the daily cap actually gets used. The column list is
    # the real schema, not a wish list: dedup is UNIQUE and is what stops a
    # patrol repeat from becoming a second event.
    rows = [("comment", f"作者{n}", f"作者{n}", f"作者{n}講的這句讓我想回應",
             f"https://facebook.com/groups/{GROUP}/posts/u{n}", f"u{n}")
            for n in range(26)]
    now = time.time() - 60
    for kind, author, norm, text, url, ext in rows:
        f.db().execute(
            "INSERT INTO events (kind,author,author_norm,text,url,"
            "external_id,container_id,ts,status,dedup) "
            "VALUES (?,?,?,?,?,?,1,?,'open',?)",
            (kind, author, norm, text, url, ext, now,
             f"{kind}|{ext}|{norm}|{text[:120]}"))
    f.db().commit()
    # (a) THE INSTRUMENT, NORMALISED TO THE MACHINE. Before this loop is run,
    # this box is asked what one of its empty rounds costs, because "did a
    # round spend real time inside itself?" is only answerable against a floor
    # measured on the same box in the same minute. The bound this replaced was
    # `0.45 * MEDIAN` = 0.405 s, a constant chosen on one machine on one day:
    # the same loop read 0.270-0.291 s a round earlier today and 0.388-0.492 s
    # now, with nobody having touched a pacing knob, and the 0.405 s line sat
    # inside that band (7 reds in 10). Against a measured floor the same two
    # states come out at the same place: 1.97-2.55 empty rounds either way.
    idle = _idle_deployment(tmp_path, capsys, MEDIAN, FLOOR)
    idle_before = _round_cost(idle, BASELINE_ROUNDS)
    t0, spins, sends = time.time(), 0, 0     # wall clock, deliberately: below
    clock = f.clock                # the clock this deployment paces its queue on
    assert clock is not None, \
        "no harness clock: the fake_clock fixture did not install one"
    gate = 0.0                     # the previous round's drain.pace_until, free
    planned = []                   # gaps the pacer wrote on that clock
    realized = []                  # ... and how far apart the sends actually were
    deferred = 0                   # rounds that had work and still held it
    last_send_end = None
    texts = iter(SENTENCES)
    while True:          # exactly what an agent does: step, answer, step, answer
        # (d) The wait is the pacer's, not this box's: the harness hands its
        # clock the time the last round said was still owed, plus 0.25 s, and
        # caps the jump at 120 s (see conftest.pace_advance). `pace_until` is
        # already in the step payload, so none of this costs an extra verb call.
        clock.advance(pace_advance(gate, clock.time()))
        began = clock.time()       # the pacer clock as this round started
        r = f.json("step")
        ended = clock.time()       # ... and as it came back
        spins += 1
        d = r["drain"]
        if d["sent"]:
            # The runner records a planned gap only *after* a send succeeds, and
            # this drain ran before the actions this round's answers queued, so
            # `pace_until` here is this send's own deadline. `began` is the
            # earliest the send can have happened and `ended` the latest, which
            # bounds the gap it planned without guessing at the round's cost.
            due = float(d["pace_until"])
            planned.append(due - began)
            if last_send_end is not None:
                # Nothing may leave before its gate, so this difference is a
                # floor on the spacing the wire really had, on the only clock
                # the pacer answers to — and it is read from the round AFTER the
                # send, which is the only round that can see the gate.
                realized.append(began - last_send_end)
            last_send_end = ended
            gate = due
        wait = d["waiting_for"]
        if (wait.get("state") == "gap"
                and float(wait.get("until") or 0.0) > ended
                and int((d.get("queue") or {}).get("queued", 0)) > 0):
            # the queue had something ready to leave and the pacer's own clock
            # still said "not yet": deferred on purpose, not blocked by sleep
            deferred += 1
        for order in r["orders"]:
            if not texts.__length_hint__():
                break
            kind, oid = order.get("order_kind"), order.get("order_id")
            if kind == "triage":
                got = f.answer(oid, verdict="ai_auto",
                               reason="a plain question in a group I joined")
                gid = (got.json.get("data") or {}).get("gen_order")
                if gid:                        # the agent answers its own follow-up
                    f.answer(gid, text=next(texts))
            elif kind == "gen":
                f.answer(oid, text=next(texts))
        # drain() embeds the pacer snapshot, so one call per round is enough:
        # the queue counters are cumulative, which is what "how many sends
        # have happened" actually means
        # the round's own snapshot is taken BEFORE these answers queued their
        # actions, so the honest count comes from the next status call — the
        # same one an agent would make between rounds
        q = f.json("status")["pacer"]["queue"]
        sends = int(q.get("done", 0))
        queued = int(q.get("queued", 0)) + int(q.get("retrying", 0))
        assert time.time() - t0 < 420, f"rounds are sleeping to death ({sends})"
        # stop when the goal is met, or when there is genuinely nothing left:
        # no text to answer with and nothing waiting in the queue. Counting
        # spins instead of that is how a test turns into a flaky timeout.
        if sends >= 20 or (not texts.__length_hint__() and not queued):
            break
        if spins > 1500:      # rounds, not seconds: a slow machine gets more
            break               # wall-clock, not fewer chances to send
    assert sends >= 20, f"only {sends} sends after {spins} rounds"
    sp = f.spool()
    assert len(sp) >= 20, f"{len(sp)} sends on the wire: {sp[:2]}"
    # action kinds are per-purpose (group_comment / page_comment /
    # reply_comment / react), so a comment is anything whose kind ends in
    # "comment" — a react has no text at all and must not be judged for it
    texts = [x["text"] for x in sp
             if (x["kind"] or "").endswith("comment") or (x["kind"] or "").startswith("reply")]
    assert len(texts) >= 15, f"too few real comments to judge: {len(texts)}"
    assert len(set(texts)) == len(texts), "100% unique outgoing text"
    cv = f.json("status")["pacer"]["gap_audit_cv"]
    per_round = (time.time() - t0) / spins    # frozen before any more measuring
    idle_after = _round_cost(idle, BASELINE_ROUNDS)
    idle_round = max(idle_before, idle_after)
    cost_bound = ROUND_COST_MULTIPLE * idle_round
    absolute_constant = 0.45 * MEDIAN    # the number this bound replaced: it
                                         # is printed, it is no longer asserted
    if os.environ.get("SOC_PACING_DEBUG"):
        print(f"\nSOC_PACING_DEBUG idle_round={idle_round:.3f}s "
              f"({idle_before:.3f}s before the loop / {idle_after:.3f}s after, "
              f"{BASELINE_ROUNDS} rounds each) per_round={per_round:.3f}s "
              f"ratio={per_round / idle_round:.2f}x bound={cost_bound:.3f}s "
              f"({ROUND_COST_MULTIPLE}x an empty round) "
              f"old_constant={absolute_constant:.3f}s rounds={spins} "
              f"sends={sends}", file=sys.__stderr__)
    # The CV is only evidence about the PACER if the loop is not what produced
    # the intervals. A send can happen only on a round after pace_until
    # expires, so a realized gap is the sampled gap clamped upward by the round
    # cost; if the median is that cost's order of magnitude, the stream is
    # measuring the harness and the number above is decoration. This is the
    # line that turns "the pacing test is flaky" into a named cause.
    #
    # On the injected clock the round base collapsed: 20 sends now take ~21
    # rounds instead of the ~330 wall-clock rounds this loop used to spin, so
    # `per_round` is now (the one round that answers ~31 orders, ~1.4 s, plus 20
    # cheap rounds) / 21. What that denominator means turned out to depend on
    # the machine: the same loop measured 0.270-0.291 s a round in the morning
    # and 0.388-0.492 s in the afternoon of the same day, and the constant it
    # was compared against (0.405 s) had been chosen where the loop happened to
    # cost about 0.27. So the bound is now a multiple of an empty round
    # measured in this very run — a round that costs 4 times what a round with
    # nothing to do costs is doing real waiting, and the number of empty rounds
    # a box can afford is not a fact about the pacing. The claim it carries is
    # unchanged: no round sleeps its way through a gap. It is still read from
    # the wall clock, because "did a round block?" is a question about wall
    # clock and no harness offset can answer it; only the *ruler* moved, from a
    # constant left behind by one afternoon to this box's own floor.
    assert per_round <= cost_bound, (
        f"the loop, not the distribution, is spacing the sends: "
        f"{per_round:.2f}s per round against a {MEDIAN}s median, which is "
        f"{per_round / idle_round:.1f}x the cost of an empty round measured in "
        f"this run ({idle_round:.3f}s: {idle_before:.3f}s before the loop, "
        f"{idle_after:.3f}s after it, {BASELINE_ROUNDS} rounds each) where the "
        f"bound is {ROUND_COST_MULTIPLE}x that = {cost_bound:.2f}s "
        f"({spins} rounds for {sends} sends). The constant this rule replaced "
        f"was {absolute_constant:.3f}s, priced on one box on one day, and it "
        f"is quoted here so the two instruments stay comparable. Find what a "
        f"round does before moving the median or the multiple.")
    why = (f"gap_audit_cv={cv} per_round={per_round:.2f}s "
           f"idle_round={idle_round:.3f}s "
           f"ratio={per_round / idle_round:.2f}x "
           f"cost_bound={cost_bound:.2f}s "
           f"rounds={spins} sends={sends} deferred={deferred}")
    assert cv is not None, f"no audit stream to quote for the record: {why}"
    # (c) The gap claims are now measured on the clock that decided them, and
    # with the bounds a sample of ~20 gaps can actually carry. Each bound below
    # was priced over 20000 trials of this exact sampler before it was written
    # here: `CV > 0.5` still would have been a coin flip at n=19 (measured: 62 %
    # of trials passed, and the old tree's audit values 0.312-0.706 agree with
    # that), while `CV > 0.2`, `max/min >= 2.0` and `>= 3 distinct values` each
    # passed 20000/20000, and a deliberately degenerate stream (one send a
    # round, one constant spacing) fails all three. The statistical claim — that
    # this distribution is log-normal with the shipped shape at all — lives in
    # tests/test_pacing_distribution.py, where n is 20000 draws instead of 20
    # rounds and the standard error is ~0.005 instead of ~0.2.
    assert len(planned) >= 19, f"too few planned gaps to judge: {why}"
    mean_g = sum(planned) / len(planned)
    gcv = (sum((x - mean_g) ** 2 for x in planned) / len(planned)) ** 0.5 \
        / mean_g          # population form: the ruler intervals_cv uses too
    distinct = len({round(x, 3) for x in planned})
    assert gcv > 0.2, f"the pacer's own gaps are too even: cv={gcv:.3f} {why}"
    assert max(planned) >= 2.0 * min(planned), \
        f"the spread collapsed: min={min(planned):.3f}s " \
        f"max={max(planned):.3f}s {why}"
    assert distinct >= 3, f"fewer than 3 distinct planned gaps: {why}"
    assert realized, f"nothing to space two sends against: {why}"
    assert min(realized) >= FLOOR, \
        f"a send left inside the floor: earliest realized gap on the pacer " \
        f"clock {min(realized):.3f}s < {FLOOR}s configured ({why})"
    if os.environ.get("SOC_PACING_DEBUG"):    # the numbers behind the claim
        print(f"\nSOC_PACING_DEBUG gap_audit_cv={cv:.3f} "
              f"per_round={per_round:.3f}s median={MEDIAN} rounds={spins} "
              f"sends={sends}", file=sys.stderr)
        print(f"\nSOC_PACING_DEBUG pacer_gap_cv={gcv:.3f} gaps={len(planned)} "
              f"min={min(planned):.3f}s max={max(planned):.3f}s "
              f"distinct={distinct} floor={FLOOR} "
              f"realized_min={min(realized):.3f}s deferred={deferred}",
              file=sys.stderr)
    # The deferral claim, taken straight from the pacer instead of inferred from
    # the round count. `spins > 22` used to stand in for it: on a wall-clock
    # pacer, 20 sends could not happen in 22 rounds, so many rounds meant many
    # deferrals. On the injected clock one round is quite enough to cross a
    # gate, so the round count stopped answering that question. What is counted
    # instead is a round where the queue held something ready to leave *and* the
    # pacer's own clock still said "not yet": the queue starts ~30 deep, ~20
    # rounds qualify, and ~87 % of the gaps this scenario samples are longer
    # than a second — so 15 is five rounds of slack, not a coin flip. The other
    # half of the old claim ("a deferred round must return at once") is carried
    # by the wall-clock cost bound above — a multiple of an empty round
    # measured in this very run — which no harness offset can hide.
    assert deferred >= 15, f"the pacer never held ready work: {why}"
    # the two append-only streams are the proof, not a status field:
    # action_queued says the gate accepted a draft and the writer took it,
    # "done" is the pacer's own record of when each send left
    assert f.audit('"event": "done"') >= 20,         "the audit stream is what gap_audit_cv measures"
    assert time.time() - t0 < 180, f"{spins} rounds took too long"
    # (e) DOES THE NORMALISED BOUND STILL BITE? A bound that follows the machine
    # is only an instrument if a round that really waits still goes red on it,
    # so measure that round rather than assuming it: the same idle deployment,
    # the same two calls per round, and inside each round a `time.sleep(MEDIAN)`
    # — the wall time a pacer that blocked instead of deferring would spend
    # waiting out one gap of this scenario's median. Added to a round that
    # already costs an empty round, the claim under test is
    # `wait + idle_round > ROUND_COST_MULTIPLE * idle_round`, so it bites
    # whenever an empty round is cheaper than MEDIAN / (ROUND_COST_MULTIPLE - 1)
    # = 0.45 s (measured 2026-12-23 on this box: empty rounds 0.31-0.32 s, so
    # the arithmetic has 1.4x of room). A waiting round costs idle_round + MEDIAN
    # — about 1.22 s a round here, 3.8 empty rounds — against the loop's
    # legitimate 1.97-2.55x sitting 1.18x under the bound of 3 and the waiting
    # round 1.27x over. The instrument separates them.
    # Nothing in the loop above sleeps; only this measurement does, and only
    # after the loop's own wall clock has been frozen and asserted.
    waiting_round = _round_cost(idle, 4, wait=MEDIAN)
    assert waiting_round > cost_bound, (
        f"a round that waits out a gap is no longer red under the cost rule: "
        f"it measured {waiting_round:.3f}s a round against a bound of "
        f"{cost_bound:.3f}s ({ROUND_COST_MULTIPLE}x an empty round of "
        f"{idle_round:.3f}s, sampled {idle_before:.3f}s / {idle_after:.3f}s). "
        f"A bound that cannot catch a {MEDIAN}s wait has stopped being an "
        f"instrument: lower the multiple, do not raise this expectation.")
    if os.environ.get("SOC_PACING_DEBUG"):
        print(f"\nSOC_PACING_DEBUG waiting_round={waiting_round:.3f}s "
              f"(one {MEDIAN}s wait inside each round) idle_round="
              f"{idle_round:.3f}s ratio={waiting_round / idle_round:.2f}x "
              f"bound={cost_bound:.3f}s", file=sys.__stderr__)


# ------------------------------------------------- 5. reads: budget and scope
def test_read_budget_exhaustion_stops_reads_with_exit_5(tmp_path, capsys):
    f = Facebook(tmp_path, capsys, cfg_text(fetch_cap=2,
                                       providers_extra='fail_read = '
                                                       '{ feed = "budget" }'))
    f.setup()
    r = f.round()
    assert r.rc == 5, r                             # the old exit code 5
    assert r.json["scout"]["stop_kind"] == "budget"
    again = f.round()
    assert again.rc == 5
    assert again.json["scout"]["skipped"], "the second round must not re-read"
    assert f("status", json=True).json["read_stop_reason"]
    assert any(n["kind"] in ("read_budget", "policy") or
               "budget" in n["text"] for n in f.notifications())


def test_watch_lock_makes_a_concurrent_step_refuse(live):
    from soc.core import lock
    lock.acquire(live.state / ".lock", role="watch")
    try:
        r = live("step")
        assert r.rc == 1
        assert "watch" in (r.err + r.out)
    finally:
        lock.release(live.state / ".lock")
    assert live("step", "--no-lock").rc == 0


def test_scope_guard_blocks_out_of_scope_before_sending(tmp_path, capsys):
    f = Facebook(tmp_path, capsys, cfg_text(gate_extra="hold_first_seen_author = "
                                                  "false"))
    f.setup(scope=(GROUP,))                       # the mention lives elsewhere
    r = f.round()
    assert r.rc == 0, r
    mention = next((t for t in f.tasks() if t["order_kind"] == "triage"
                    and not t["container"]), None)
    assert mention, "the reply patrol must find the mention"
    gen = f.answer(mention["order_id"], verdict="ai_auto",
                   reason="有人在我牆上留言").json["data"]["gen_order"]
    out = f.answer(gen, text="週六見,記得帶水果")
    assert out.rc == 2, out
    assert "scope" in out.json["msg"]
    assert f.actions() == [], "out-of-scope must not be queued"
    assert any(d["status"] == "needs_human" for d in f.drafts())
    assert "needs_human" in {n["kind"] for n in f.notifications()}


def test_pausing_a_container_stops_a_queued_action_at_the_guard(live):
    f = live
    f.round()
    page = next(c for c in f.status()["scope"]
                if c["url"].rstrip("/").endswith("mom_talk"))
    z = [t for t in f.tasks() if t["order_kind"] == "triage"
         and t["author"] == "鄭先生"]
    assert len(z) == 2, z                          # same author, twice
    first = f.answer(z[0]["order_id"], verdict="ai_notify",
                     reason="在地牙醫話題")
    gen1 = first.json["data"]["gen_order"]
    held = f.answer(gen1, text="我推薦河堤那边的儿童牙科,醫師很有耐心")
    assert held.json["data"]["gate"] == "hold"      # first contact with him
    ok = f("ok", held.json["data"]["draft_id"], json=True)
    assert ok.rc == 0 and f.actions()
    queued_id = f.actions()[-1]["id"]
    f("scope", "off", page["id"])
    r = f.round()
    assert (r.json["drain"]["queue_delta"].get("needs_human")
            or r.json["pacer"]["queue"].get("needs_human")), r
    row = [x for x in f.actions() if x["id"] == queued_id][0]
    assert row["status"] == "needs_human"
    assert "paused" in (row["error"] or "")         # and it says why


def test_the_scope_holds_containers_not_bare_posts(live):
    # a permalink is accepted: it names a container, just one level deeper
    r = live("scope", "add",
             "https://www.facebook.com/mom_talk/posts/10160000000099/",
             json=True)
    assert r.rc == 0 and r.json["container"]["key"] == "page/mom_talk"
    assert r.json["created"] is False, "the same container, not a second row"
    # a bare post, a photo page, a site section: never a container
    for url in ("https://www.facebook.com/story.php?story_fbid=1234567890"
                "&id=1000",
                "https://www.facebook.com/feed/",
                "https://www.facebook.com/watch/?v=987654321"):
        d = live("scope", "add", url)
        assert d.rc == 1, (url, d)
        assert "container" in d.err


# -------------------------------------------------------- 6. pluggability
def test_file_import_reads_the_same_reality(tmp_path, capsys):
    """The read side is a real interface: the same round must work when the
    rows come from a file someone else fetched, in scraper shape."""
    a = Facebook(tmp_path / "fake", capsys, cfg_text())
    (tmp_path / "import").mkdir(exist_ok=True, parents=True)
    b = Facebook(tmp_path / "import", capsys, cfg_text(
        read_feed="file_import", read_comments="file_import",
        read_replies="file_import", read_profile="file_import",
        tables_extra='\n[providers.file_import]\nfile = '
                     '"tests/fixtures/scraper_rows.jsonl"\n'))
    a.setup()
    b.setup()
    ra, rb = a.round(), b.round()
    assert ra.rc == 0 and rb.rc == 0, (ra, rb)
    ident = lambda rows: sorted({(r["author"], r["external_id"])
                                 for r in rows if r["external_id"]})
    ea = [dict(r) for r in _events(a)]
    eb = [dict(r) for r in _events(b)]
    # the six real rows arrive identical from either source; only the fake's
    # inline mention row (no external id) exists in one of them
    assert ident(eb) == ident(ea), (ident(ea), ident(eb))
    assert len(b.tasks()) >= len(a.tasks()) - 2
    assert any(d["author"] == "韓國瑜" for d in eb)   # names survive the map


def _events(f):
    import sqlite3
    con = sqlite3.connect(str(f.state / "facebook.db"))
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT author, external_id, kind FROM events "
                       "ORDER BY id").fetchall()
    con.close()
    return rows


def _events_full(f):
    import sqlite3
    con = sqlite3.connect(str(f.state / "facebook.db"))
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute("SELECT * FROM events ORDER BY id")]
    con.close()
    return rows


def test_a_binding_the_provider_cannot_serve_is_doctor_red(tmp_path, capsys):
    f = Facebook(tmp_path, capsys, cfg_text(write_post="file_import"))
    f.setup()
    r = f("doctor", json=True)
    assert r.rc == 1
    assert any("file_import" in p for p in r.json["problems"]), r.json

    # A binding can fail in three different ways, and they need different
    # remedies: above, the name resolves to nothing at all. Below, the
    # provider exists and works but lacks one kind of a purpose it partly
    # serves — the shipped browser case (it cannot post to a fan Page, but
    # [write] post=browser is bound for group posts). Partial purpose
    # coverage is a warning naming the refused kind, not a red row: the
    # shipped example config would otherwise be red forever and feed the
    # risk officer the same finding every round. Binding the specific
    # kind explicitly to a provider that cannot do it stays red.
    h = Facebook(tmp_path / "c", capsys, cfg_text(write_post="browser"))
    (tmp_path / "c").mkdir(exist_ok=True, parents=True)
    h.setup()
    r = h("doctor", json=True)
    assert r.rc == 1, r.out       # other setup rows are still red
    assert not any("cannot do page_post" in p
                   for p in r.json["problems"]), r.json
    why = next(w for w in r.json["warnings"] if "cannot do" in w)
    assert "cannot do page_post" in why, why
    # The reason must name the config key you can actually edit. `[write]` is
    # keyed by purpose, so the missing action arrives via `[write] post`;
    # the remedy names the explicit kind key that overrides the purpose.
    assert "bound by [write] post but" in why, why
    assert "[write] page_post" in why and "api" in why, why
    assert "partial" in why and "group_post" in why, why

    # ...and the partial warning does not become a recurring risk finding:
    # findings reads health problems only, warnings stay out of the loop.
    from soc.core import observe as _observe
    from soc.core.step import App as _App
    _app = _App(config=str(h.config), state=str(h.state))
    _finds = _observe.findings(_app.cfg, _app.st, _app.readers,
                               _app.writers, _app.pacer)
    assert not any("cannot do" in f for f in _finds), _finds

    x = Facebook(tmp_path / "x", capsys,
                 cfg_text(write_post="browser",
                          write_extra='page_post = "browser"'))
    (tmp_path / "x").mkdir(exist_ok=True, parents=True)
    x.setup()
    r = x("doctor", json=True)
    assert r.rc == 1, r.out
    assert any("cannot do page_post" in p for p in r.json["problems"]), \
        r.json

    g = Facebook(tmp_path / "b", capsys,
            cfg_text(read_feed="nosuchprovider"))
    (tmp_path / "b").mkdir(exist_ok=True, parents=True)
    g.setup()
    r = g("doctor", json=True)
    assert r.rc == 1
    assert any("nosuchprovider" in p for p in r.json["problems"]), r.json
    # a round with an unreadable feed provider must not crash either
    s = g.round()
    assert s.rc in (0, 1, 5)
    assert s.json["scout"]["errors"]


# --------------------------------------------- 7. approvals and notifications
def test_notifications_are_data_and_merge_instead_of_spamming(live):
    f = live
    f.round()
    # hold four drafts: each queues one notification
    held = 0
    for author in ("陳小美", "林大明", "黃阿姨", "鄭先生"):
        t = next((x for x in f.tasks() if x["order_kind"] == "triage"
                  and x["author"] == author), None)
        if not t:
            continue
        a = f.answer(t["order_id"], verdict="ai_notify", reason="值得讓我看一眼")
        if not a.json["data"].get("gen_order"):
            continue
        g = f.answer(a.json["data"]["gen_order"],
                     text="我這邊的資訊可能幫得上忙")
        if g.json["data"]["gate"] == "hold":
            held += 1
    assert held >= 3
    r = f.round()
    merged = [e for e in r.json["emitted"] if e["kind"] == "merged"]
    assert merged and len(merged[0]["ids"]) >= 4, r.json["emitted"]
    # the json channel does not pretend to have delivered anything
    assert merged[0]["delivered"] is False
    pend = f.status()["unacknowledged"]
    assert pend, "unacked notifications must keep showing up"
    assert f("ack", "--all").rc == 0
    assert f.status()["unacknowledged"] == []


def test_answering_is_idempotent_and_bad_usage_is_loud(live):
    f = live
    f.round()
    t = next(x for x in f.tasks() if x["order_kind"] == "triage")
    r = f.answer(t["order_id"], verdict="skip", reason="广告贴")
    assert r.rc == 0
    again = f.answer(t["order_id"], verdict="skip", reason="广告贴")
    assert again.rc == 0 and again.json["data"].get("idempotent")
    bad = f.answer(9999, verdict="skip", reason="x")
    assert bad.rc == 1
    # a triage order without a verdict is a usage error, not a silent no-op
    other = next(x for x in f.tasks() if x["order_kind"] == "triage")
    assert f("answer", other["order_id"], "--reason", "no verdict").rc == 1


def test_research_order_fills_the_notables_table(live):
    f = live
    f.round()
    orders = [t for t in f.tasks() if t["order_kind"] == "notables"]
    assert orders, "an author seen twice with no verified entry must produce " \
                   "a research order"
    t = next(o for o in orders if o["author"] == "鄭先生")
    assert "profile" in json.dumps(t)              # which provider to use
    bad = f.answer(t["order_id"], notable_status="notable",
                   evidence="")
    assert bad.rc == 1 and "evidence" in bad.json["msg"]
    good = f.answer(t["order_id"], notable_status="verified_normal",
                    evidence="鄰居,在地診所負責人", notable_category="在地商家")
    assert good.rc == 0, good
    assert f("notable", "check", "鄭先生",
             json=True).json["status"] == "verified_normal"
    assert not [o for o in f.tasks()
                if o["order_kind"] == "notables" and o["author"] == "鄭先生"]


# ---------------------------------------------------------- 8. observation
def test_trace_links_every_hop_by_any_id(live_no_first_seen):
    f = live_no_first_seen
    f.round()
    t = next(x for x in f.tasks() if x["order_kind"] == "triage"
             and x["author"] == "陳小美")
    gen = f.answer(t["order_id"], verdict="ai_auto",
                   reason="question").json["data"]["gen_order"]
    ans = f.answer(gen, text="我可以帶水果,地點記得說")
    did, aid = ans.json["data"]["draft_id"], ans.json["data"]["action_id"]
    for ident in (f"e{t['event_id']}", f"d{did}", f"a{aid}", t["event_id"]):
        r = f("trace", str(ident), json=True)
        assert r.rc == 0 and r.json["found"], (ident, r)
        assert r.json["event"]["id"] == t["event_id"]
        assert r.json["drafts"], "the draft must be part of the story"
        if str(ident).startswith("a"):
            assert r.json["action"]["id"] == aid
            assert r.json["action"]["payload"]["external_id"]  # dual-ref
        if str(ident).startswith("d"):
            assert r.json["drafts"][0]["id"] == did
    # the work-order trail is tailable JSONL, not a dashboard generator
    lines = (f.state / "work.jsonl").read_text(encoding="utf-8").splitlines()
    assert any("task_open" in ln for ln in lines)
    assert any("action_queued" in ln for ln in lines)
    assert any(str(t["event_id"]) in ln for ln in
               f("trace", f"e{t['event_id']}").out.splitlines()
               or [""])


def test_status_risk_and_digest_are_the_observation_surface(live):
    f = live
    f.round()
    s = f.status()
    for key in ("identity", "persona", "counts", "read_bindings",
                "write_bindings", "scope", "pending_drafts", "pacer",
                "read_providers", "write_providers", "notable_summary",
                "config_problems"):
        assert key in s, key
    assert s["read_bindings"]["feed"] == "fake"
    r = f("risk", json=True)
    assert r.rc == 0
    assert isinstance(r.json["findings"], list)
    assert (r.json["risk_order"] is None) or \
        f.tasks("risk"), "findings must come with a job to answer"
    d = f("digest", "--force", json=True)
    assert d.rc == 0 and "daily digest" in d.json["digest"]


def test_pause_stops_sending_but_not_the_rest(live_no_first_seen):
    f = live_no_first_seen
    f.round()
    t = next(x for x in f.tasks() if x["order_kind"] == "triage"
             and x["author"] == "陳小美")
    gen = f.answer(t["order_id"], verdict="ai_auto",
                   reason="q").json["data"]["gen_order"]
    f.answer(gen, text="我可以帶水果")
    assert f.actions()[0]["status"] == "queued"
    assert f("pause", "--reason", "有人在打字,先別發").rc == 0
    r = f.round()
    assert r.json["drain"]["sent"] == 0
    assert r.json["pacer"]["waiting_for"]["state"] == "paused"
    assert f.status()["counts"]["events"], "reads still work while paused"
    assert f("resume").rc == 0
    r = f.round()
    assert r.json["drain"]["sent"] >= 1


def test_no_send_dry_run_does_everything_but_click(live_no_first_seen):
    f = live_no_first_seen
    f.round()
    t = next(x for x in f.tasks() if x["order_kind"] == "triage"
             and x["author"] == "陳小美")
    gen = f.answer(t["order_id"], verdict="ai_auto",
                   reason="q").json["data"]["gen_order"]
    f.answer(gen, text="我可以帶水果,地點記得說")
    r = f("step", "--no-send", json=True)
    assert r.rc == 0, r
    assert r.json["drain"]["sent"] >= 1
    row = f.actions()[-1]
    assert row["status"] == "done"
    assert "no-send" in (row["result"] or "")


# ------------------------------------------------- 12. the machine, not the deployment
# The two `doctor` checks below answer about things that are not under
# `state/<platform>/`: the shared record that lists this machine's deployments, and
# `$SOC_SOFT_CAP`, the day total they share. Their thresholds are not invented here
# — `ledger.describe` and `ledger.soft_state` decide them, and `soc ledger` /
# `soc status-all` report the same answers — so what these checks pin is that the
# doctor says the same thing the verbs do, in one line a person can act on, and that
# one fault produces exactly one problem line. `docs/deploy.md` promises that deleting
# the shared record "costs nothing but the shared view"; that promise lives here.
#
# Note the order these tests use: they point `$SOC_LEDGER` somewhere and only then
# build or run in the deployment, because building an `App` (and therefore every verb,
# including `doctor` itself) registers the deployment it is standing in. A record that
# is simply absent cannot be produced by deleting the file before a verb runs — the
# verb creates it. It is produced by a path that can never be created, which is the
# shape an operator hits when `$SOC_LEDGER` points inside a folder that is a file.


def _doctor(f):
    r = f("doctor", json=True)
    return r, {c["name"]: c for c in r.json["checks"]}


def test_the_doctor_answers_for_the_shared_record_and_the_shared_cap(live,
                                                                    monkeypatch,
                                                                    tmp_path):
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "shared" / "ledger.db"))
    monkeypatch.delenv("SOC_SOFT_CAP", raising=False)
    r, checks = _doctor(live)
    assert "shared ledger" in checks and "shared soft cap" in checks, sorted(checks)
    assert checks["shared ledger"]["ok"], checks["shared ledger"]
    assert checks["shared soft cap"]["ok"], checks["shared soft cap"]
    # the path is in the detail, because the one question an operator asks next is
    # "which file is this talking about" - and it is not inside the deployment folder
    assert str(tmp_path / "shared" / "ledger.db") in checks["shared ledger"]["detail"]
    assert "no shared cap" in checks["shared soft cap"]["detail"], \
        checks["shared soft cap"]
    shared = [p for p in r.json["problems"] if "shared" in p]
    assert shared == [], r.json["problems"]


def test_a_shared_record_that_will_not_open_costs_one_problem_not_two(live,
                                                                      monkeypatch,
                                                                      tmp_path):
    bad = tmp_path / "broken.db"
    bad.write_bytes(b"not a database at all")
    monkeypatch.setenv("SOC_LEDGER", str(bad))
    # a cap too, so the soft-cap check has an opinion: its answer is `unknown`, and
    # the fault is still the file - one problem line, plus a warning that points at
    # the check that already names it
    monkeypatch.setenv("SOC_SOFT_CAP", "9")
    r, checks = _doctor(live)
    assert r.rc != 0, r
    assert not checks["shared ledger"]["ok"], checks["shared ledger"]
    assert "will not open" in checks["shared ledger"]["detail"], \
        checks["shared ledger"]
    ledger_problems = [p for p in r.json["problems"] if p.startswith("shared ledger")]
    assert len(ledger_problems) == 1, r.json["problems"]
    assert not [p for p in r.json["problems"] if p.startswith("shared soft cap")], \
        r.json["problems"]
    assert any("shared ledger" in w for w in r.json["warnings"]), r.json["warnings"]


def test_a_shared_record_that_cannot_be_created_is_an_answer_not_a_fault(live,
                                                                        monkeypatch,
                                                                        tmp_path):
    # the absent case the real world produces: the path's parent is a regular file,
    # so no verb can create the record - and the answer is still "nothing registered
    # yet", not a crash and not a zero
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file where a folder should be", encoding="utf-8")
    monkeypatch.setenv("SOC_LEDGER", str(blocker / "ledger.db"))
    monkeypatch.delenv("SOC_SOFT_CAP", raising=False)
    r, checks = _doctor(live)
    assert checks["shared ledger"]["ok"], checks["shared ledger"]
    assert "not there yet" in checks["shared ledger"]["detail"], \
        checks["shared ledger"]
    assert not [p for p in r.json["problems"] if "shared ledger" in p], \
        r.json["problems"]
    assert any("nothing registered" in n for n in r.json["notes"]), r.json["notes"]


def test_a_typo_in_the_shared_cap_is_a_red_line(live, monkeypatch, tmp_path):
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "shared" / "ledger.db"))
    monkeypatch.setenv("SOC_SOFT_CAP", "twelve")
    r, checks = _doctor(live)
    assert not checks["shared soft cap"]["ok"], checks["shared soft cap"]
    assert "twelve" in checks["shared soft cap"]["detail"], checks["shared soft cap"]
    why = [p for p in r.json["problems"] if p.startswith("shared soft cap")]
    assert len(why) == 1, r.json["problems"]
    assert "floor" in why[0] and "parked" in why[0], why[0]


def test_over_the_shared_total_the_doctor_names_the_way_back(live, monkeypatch,
                                                             tmp_path):
    ledger_db = tmp_path / "shared" / "ledger.db"
    monkeypatch.setenv("SOC_LEDGER", str(ledger_db))
    # zero is a real cap: nothing may go out that a person has not approved
    monkeypatch.setenv("SOC_SOFT_CAP", "0")
    r, checks = _doctor(live)
    assert checks["shared soft cap"]["ok"], checks["shared soft cap"]
    assert "over the shared total" in checks["shared soft cap"]["detail"], \
        checks["shared soft cap"]
    notes = [n for n in r.json["notes"] if n.startswith("shared soft cap")]
    assert len(notes) == 1, r.json["notes"]
    assert "status-all" in notes[0] and "ok <draft>" in notes[0], notes[0]


def test_a_moved_folder_is_staleness_in_the_doctor_too(live, monkeypatch,
                                                       tmp_path):
    # the deployment moves away after it has registered: the record keeps the row,
    # and both surfaces that read it must call that staleness, not a failure - the
    # doctor agrees with `soc ledger`, which answers rc 0 for exactly this
    home = tmp_path / "elsewhere"
    monkeypatch.setenv("SOC_LEDGER", str(tmp_path / "shared" / "ledger.db"))
    monkeypatch.delenv("SOC_SOFT_CAP", raising=False)
    live("doctor", json=True)                     # registers this deployment
    shutil.rmtree(str(live.home), ignore_errors=True)
    r, checks = _doctor(live)
    assert checks["shared ledger"]["ok"], checks["shared ledger"]
    notes = [n for n in r.json["notes"] if n.startswith("shared ledger")]
    assert notes and "no longer on disk" in notes[0], r.json["notes"]
    assert not [p for p in r.json["problems"] if "shared ledger" in p], \
        r.json["problems"]


def test_the_shared_staleness_count_is_a_count_not_a_list(tmp_path):
    # staleness belongs to the record, not to `cross_status` (which reads deployments
    # as configured and never asks whether a remembered folder still exists). The
    # count is `stale_count`, and the name is load-bearing: the first draft of the
    # doctor check wrote len() around it and crashed on an integer.
    from soc.core import ledger as L
    from soc.core.step import App

    folder = tmp_path / "deploy"
    folder.mkdir()
    (folder / "config.toml").write_text(cfg_text(), encoding="utf-8")
    a = App(config=str(folder / "config.toml"), state=str(tmp_path / "st"))
    rec = L.describe(a.cfg)
    assert isinstance(rec["stale_count"], int), rec
    assert isinstance(rec["rows"], list) and isinstance(rec["consents"], list), rec
    assert not L.cross_status(a.cfg).get("stale"), L.cross_status(a.cfg)
    # `cross_status` carries the record's readability instead, and both surfaces say
    # the same thing about it: absent is not unreadable
    assert rec["present"] is True and rec["unreadable"] is False, rec
    assert L.cross_status(a.cfg)["ledger_unreadable"] is False, L.cross_status(a.cfg)
