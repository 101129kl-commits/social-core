"""The pacing distribution, measured where n is big enough to mean something.

M0.2 ⑦(b). `docs/KNOWN-FLAKINESS.md` spent four rounds watching
`test_acceptance.py::test_send_gaps_are_uneven_and_nothing_blocks` decide
"human or robot" by coin flip, and its last § says why: the check estimated the
CV of ~19 *realized wall-clock* send intervals, and a sample that small cannot
carry the bound it was held to. This file is where that claim lives now — the
same distribution, the same sampler object, drawn 1000x more often than the
acceptance scenario can ever run a round, plus a scheduling check that asks the
pacer's own clock whether a gap has passed instead of asking this machine how
fast it was.

Nothing here is a shipped number: `config/config.toml` states median 1500 s /
sigma 0.9 / floor 120 s for a real deployment and is untouched. The numbers
below are the ones `tests/test_acceptance.py` feeds its pacer (median 0.9 s,
sigma 0.7, floor 0.05 s), which is the distribution whose shape that file used
to assert on and still cannot measure at n=20.
"""

import math
import statistics
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from conftest import Facebook, cfg_text
from soc.core.shared.audit import AuditLog
from soc.core.shared.pacing.lognormal import LogNormalInterval

MEDIAN = 0.9          # the acceptance scenario's own parameters, so the claim
SIGMA = 0.7           # that moved here is the one that was asserted there and
FLOOR = 0.05          # could not be carried — not a friendlier one invented here
N = 20000             # draws: the standard error of the estimate goes to ~0.5 %

# Short enough to auto-queue under the harness gate (max_auto_len is 40), and
# unrelated to each other, because a draft too close to one already sent is
# refused and a refused draft would look like a pacing failure from here.
TEXTS = (
    "讓我幫你看看,週六我在場,可以在門口發水果。",
    "我帶水果去,三點到,需要幫忙搬桌子嗎?",
    "週六見,記得帶水果,桌子我來搬。",
    "聚會地點我幫你問,有人要帶甜點嗎?",
    "我可以在門口分水果,需要幾張桌子?",
    "芋圓聽起來很棒,我帶水果來配。",
    "需要幫手就說一聲,我提早到幫你搬桌。",
    "甜點我帶兩份,一份留給大家試吃。",
    "聚會照片我會貼上來,記得去看一眼。",
    "水跟冰塊我順路買,需不需要?",
)


def _threads(f, n=8, start=900):
    """Fresh threads of our own, the way an operator's feed looks to a patrol.

    The fixture's seven events are not a good stand-in for "a queue of sends
    waiting on a pacer": they include a seeded notable, a sensitive topic and an
    author the deployment has seen twice, and those three are held by policy
    before the pacer ever sees them — which is a claim about the gate, not about
    the tempo, and would leave this check short of sends for reasons that have
    nothing to do with pacing. So the rows go into the one database the way the
    consent checks put theirs in, each author seen exactly once, each text a
    plain comment, and only these threads get answered.
    """
    now = time.time() - 60
    for i in range(n):
        eid = f"z{start + i}"
        author = f"作者{start + i}"
        text = f"這句是第 {start + i} 個新留言,讓我想回應一下"
        f.db().execute(
            "INSERT INTO events (kind,author,author_norm,text,url,"
            "external_id,container_id,ts,status,dedup) "
            "VALUES (?,?,?,?,?,?,1,?,'open',?)",
            ("comment", author, author, text,
             f"https://www.facebook.com/groups/1234567890/posts/{eid}/",
             eid, now, f"comment|{eid}|{author}|{text[:120]}"))
    f.db().commit()


def _cv(xs):
    """Coefficient of variation, in the same convention as the shipped one.

    `soc.core.shared.audit.intervals_cv` divides by n (population form), so the
    number in this file and the number `facebook status` prints are the same ruler —
    two conventions in one seam is how a CV stops being comparable to the
    threshold that was priced against the other one.
    """
    mean = sum(xs) / len(xs)
    if mean <= 0:
        return 0.0
    var = sum((x - mean) ** 2 for x in xs) / len(xs)
    return math.sqrt(var) / mean


def test_the_gap_sampler_is_log_normal_with_a_heavy_tail():
    """The distribution claim, at an n where a bound is not a coin flip.

    WHY THIS CLAIM MOVED OUT OF THE ACCEPTANCE TEST. It used to be
    `gap_audit_cv > 0.5`, computed over ~19 realized send intervals. Three
    numbers say why that could not work:

      * the standard error of a CV estimate is about
        `CV * sqrt((1 + 2*sigma^2) / (2*(n-1)))`; at n=20 with sigma 0.7 that is
        ~0.2-0.3 (0.18 when the theoretical CV 0.795 is plugged in, larger if
        the observed spread is), so a sample of 20 tells you almost nothing
        about a distribution whose CV is 0.795;
      * the bound sat *under* that theoretical CV, i.e. inside one standard
        error of the value the distribution is supposed to have. So the check
        measured the sample, not the claim — and a Monte Carlo of 20000 trials
        of n=19 clean draws from this very sampler says the sample CV is
        downward-biased on top of that: its percentiles are 0.475 / 0.676 /
        1.038 (p5 / p50 / p95) against a population value of 0.795;
      * and the acceptance stream is that gap *plus the harness's own cost*,
        which pulls the estimate down again (adding a constant to a variable
        takes CV toward sd/(mean+c)). Measured over 20000 trials of n=19
        realized gaps, `CV > 0.5` passed 62 % of the time — that is the coin
        flip, and the trees agree with the arithmetic rather than with a broken
        pacer: 4/8 passes on D:/fb-tools-2 (range 0.312-0.706) and 7/8 on this
        one (range 0.385-0.710).

    The three bounds the acceptance check uses instead of that threshold —
    `CV > 0.2`, `max/min >= 2.0`, `>= 3 distinct gap values` — pass ~100 %,
    ~100 % and ~99.5 % of those same n=19 trials, and a deliberately degenerate
    stream (one send a round at one constant spacing) passes 0 % of them. So
    the bound is not decoration: it survives sampling and falls over on a
    metronome. What it cannot do is settle the *shape*, and that is what this
    test is for, at n=20000, where the standard error is ~0.005 and neither
    load nor the loop's cost has anything to say about it.
    """
    sampler = LogNormalInterval(MEDIAN, sigma=SIGMA, seed=20240607,
                                floor_s=FLOOR)
    draws = [sampler.sample() for _ in range(N)]

    empirical = _cv(draws)
    assert empirical > 0.5, f"cv={empirical:.4f} at n={N}: the gaps are not " \
        f"uneven enough to read as human, whatever the shape is"
    # the shape, stated against theory rather than against a mood: for a
    # log-normal the population CV is sqrt(exp(sigma^2) - 1). The floor is far
    # below the median here, so it barely bites and the two must agree.
    theory = math.sqrt(math.exp(SIGMA ** 2) - 1)
    assert abs(empirical - theory) < 0.05, \
        f"empirical CV {empirical:.4f} vs sigma-implied {theory:.4f}"

    assert min(draws) >= FLOOR, \
        f"a gap of {min(draws):.4f}s under the configured floor {FLOOR}"

    med = statistics.median(draws)
    assert abs(med - MEDIAN) <= 0.03 * MEDIAN, \
        f"sample median {med:.4f} drifted from the configured {MEDIAN}"

    # the heavy tail is the point of sigma, not a side effect of it: P(gap >
    # 3*median) is 5.87 % for this sigma, and the tail must be there at scale.
    over = sum(1 for x in draws if x > 3 * MEDIAN) / len(draws)
    assert 0.045 < over < 0.072, f"P(gap > 3x median) = {over:.4f}"
    assert max(draws) > 5 * MEDIAN, \
        f"nothing in {N} draws was even 5x the median: max {max(draws):.1f}s"

    # Same seed, same sequence — the reason a check can pin a schedule without
    # pinning the machine it runs on. A different seed must not be the same
    # schedule wearing a hat, or "reproducible" would be doing no work.
    again = LogNormalInterval(MEDIAN, sigma=SIGMA, seed=20240607,
                              floor_s=FLOOR)
    assert [again.sample() for _ in range(64)] == draws[:64]
    other = LogNormalInterval(MEDIAN, sigma=SIGMA, seed=20240608,
                              floor_s=FLOOR)
    assert [other.sample() for _ in range(64)] != draws[:64]


def test_the_floor_clips_a_gap_that_would_otherwise_come_too_fast():
    """`floor_s` is a floor, and it is not what makes the gaps uneven.

    At the acceptance ratio (floor 0.05 s against a 0.9 s median) the floor sits
    ~3.6 sigma below the median, so over 20000 draws it engages only a couple of
    times and `min(draws) >= FLOOR` in the test above is the weak form of the
    claim. Push the floor to half the median and the same sampler has to clip
    ~16 % of draws onto it exactly — and the stream is still uneven, which is
    the half that matters: a metronome with a floor is still a metronome.
    """
    clip = LogNormalInterval(MEDIAN, sigma=SIGMA, seed=999303,
                             floor_s=MEDIAN / 2.0)
    draws = [clip.sample() for _ in range(N)]
    floored = sum(1 for x in draws if x == MEDIAN / 2.0)
    assert min(draws) == MEDIAN / 2.0, f"min {min(draws)} broke through the " \
        f"floor instead of stopping on it"
    assert floored > 1000, f"the floor engaged {floored} times in {N}: it is " \
        f"not being applied"
    assert floored < 6000, f"the floor ate {floored / N:.1%} of the stream: " \
        f"it stopped being a floor and became the tempo"
    assert _cv(draws) > 0.5, f"floored stream cv={_cv(draws):.3f}: the clip " \
        f"flattened the distribution"
    assert max(draws) > 5 * MEDIAN, "clipping the left side also lost the tail"


def test_nothing_leaves_before_its_time_on_the_pacer_clock(tmp_path, capsys):
    """Scheduling, through the real CLI, on a clock the harness owns.

    Production's median gap is 25 minutes, so a check that asked the wall clock
    whether the gap had passed would have to spend 25 minutes. The conftest
    fixture hands `soc.core.shared.queue.runner` a clock the harness can move
    (and moves nothing else), so the same question gets asked and answered here
    in about a second of real time.

    WHY THE PACER'S CLOCK IS THE INSTRUMENT HERE. The pacer decides when an
    action may leave, and it answers `pace_until` and `waiting()` on the clock
    it was given — `runner.time` plus the `now_fn` the constructors froze. That
    is the clock that carries the promise "not before this instant", so it is
    the clock that can check it. The `audit.jsonl` stream is stamped on a
    different clock (see the check at the end of this test), and it answers a
    different question: how far apart the sends looked to somebody standing at
    this machine. Same seam, two instruments, and mixing them up is exactly the
    mistake docs/KNOWN-FLAKINESS.md spent four rounds writing down.
    """
    FLOOR_S, MED, SIG = 60.0, 900.0, 0.7      # production-shaped, not shipped
    NEED = 6                                   # sends the scenario drives: 6
    f = Facebook(tmp_path, capsys, cfg_text(
        median_gap_s=str(MED), gap_sigma=str(SIG), gap_floor_s=str(FLOOR_S),
        hourly_soft_cap="99", fetch_cap="80",
        gate_extra="hold_first_seen_author = false"))
    f.setup()
    _threads(f, n=12)
    clock = f.clock
    assert clock is not None, \
        "no harness clock: the fake_clock fixture did not install one"

    # The harness [limits] say active_hours = "00:00-23:59", and ActiveWindow
    # compares second-of-day against 23:59:00 — so 23:59:00-23:59:59 is a dead
    # minute, and work due inside it is postponed to the next opening. This
    # scenario sweeps ~1.5 h of pacer clock through that gate, so the rehearsal
    # starts the clock at local noon and can never reach the dead minute,
    # however late at night the suite happens to run.
    local = datetime.fromtimestamp(clock.time(), ZoneInfo("Asia/Taipei"))
    clock.advance((12 * 3600 - (local.hour * 3600 + local.minute * 60))
                  % 86400)

    def step(advance):
        """One `facebook step`, timestamped on the pacer clock at both ends.

        `Facebook.round(advance=)` is the documented way to hand the pacer some
        clock, but it cannot report what that clock read at the instant the
        round began — and comparing a deadline against that instant is the whole
        point of this check. Same call, one clock reading before and one after.
        """
        clock.advance(advance)
        began = clock.time()
        pay = f.json("step")
        return began, clock.time(), pay

    r = f.round()                              # one patrol: the orders open
    assert r.rc == 0, r
    mine = [o for o in r.json["orders"]
            if o["order_kind"] == "triage"
            and (o.get("author") or "").startswith("作者")]
    assert len(mine) >= NEED + 2, f"the patrol opened {len(mine)} of the 12 " \
        f"threads it should have: " \
        f"{[o['order_kind'] for o in r.json['orders']]}"
    queued = 0
    for tri in mine:
        if queued >= NEED:
            break
        res, _gen = f.answer_thread(tri, TEXTS[queued])
        if res is not None and res.json["data"].get("queued"):
            queued += 1
    # The gate holding one of these threads would not be a pacing failure, but a
    # queue that starts short would make every scheduling claim below vacuous,
    # so the scenario states what it needs instead of adapting to less.
    assert queued >= NEED, f"only {queued} of {len(mine)} threads queued " \
        f"a send: this scenario needs {NEED} to have gaps to pace"

    t_wall = time.monotonic()
    started = clock.time()
    planned = []                               # gaps the pacer itself wrote down
    realized = []                              # ... and how far apart sends were
    unready = 0                                # rounds that sent with work waiting

    began, ended, pay = step(1.0)
    d = pay["drain"]
    # The first send has nothing in front of it: no gap has been sampled yet, so
    # `pace_until` is 0 and this round is allowed to take the queue's head.
    assert d["sent"] == 1, f"the first round sent {d['sent']}: {d}"
    gate = float(d["pace_until"])
    planned.append(gate - began)
    # `began` is the earliest the send can have happened and `ended` the latest,
    # so `gate - ended` is a *floor* on the gap that was planned, measured with
    # no assumption about where inside the round the send fell.
    assert gate - ended >= FLOOR_S, \
        f"planned gap {gate - ended:.1f}s under the floor {FLOOR_S}"
    assert int(d["queue"].get("queued", 0)) == queued - 1, d["queue"]

    # Hand it half the floor. The sampler cannot draw a gap shorter than the
    # floor, so the gate is at least FLOOR_S away and nothing may leave — this
    # is the round where a wall-clock pacer would have been made to sleep.
    began, ended, pay = step(FLOOR_S / 2.0)
    d = pay["drain"]
    assert d["sent"] == 0, f"something left {FLOOR_S / 2}s into a " \
        f"{FLOOR_S}s floor: {d}"
    wait = d["waiting_for"]
    assert wait["state"] == "gap", wait
    assert abs(float(wait["until"]) - gate) < 0.001, \
        f"the screen moved the goal: {wait['until']} vs {gate}"
    assert int(wait["wait_s"]) >= 20, \
        f"the round did not say how long it was still waiting: {wait}"
    assert int(d["queue"].get("queued", 0)) == queued - 1, \
        f"the deferred round lost work: {d['queue']}"
    assert clock.time() < gate, "the harness clock reached the gate and the " \
        "round still sent nothing: it was not waiting for the gap"

    # Now hand it the rest of the way past `pace_until` and the same action
    # leaves, on this same clock, in one round: no extra round, no sleep.
    prev_end = ended
    for _ in range(5):
        began, ended, pay = step(gate - clock.time() + 1.0)
        d = pay["drain"]
        assert d["sent"] == 1, f"past pace_until the queue still would not " \
            f"leave: {d}"
        new_gate = float(d["pace_until"])
        planned.append(new_gate - began)
        assert new_gate - ended >= FLOOR_S, \
            f"planned gap {new_gate - ended:.1f}s under the floor {FLOOR_S}"
        # Nothing leaves before its gate, so the gap between this send and the
        # one before it is at least `began - prev_end` on the pacer's clock.
        realized.append(began - prev_end)
        prev_end = ended
        gate = new_gate
        if int(d["queue"].get("queued", 0)) > 0:
            unready += 1
    assert len(planned) == 6, planned
    wall = time.monotonic() - t_wall
    span = clock.time() - started

    # None of that schedule cost a sleep: the harness moved the clock in offset
    # increments, so ~1.5 hours of pacer time went past in a second or two of
    # real time. If a round ever blocks instead of deferring, `wall` is where it
    # shows, and this is the line that says so.
    assert wall < 10.0, f"{wall:.2f}s of wall clock for 6 sends: the round " \
        f"slept, it did not defer"
    free = span - wall                       # clock the harness handed over gratis
    assert free > 12 * FLOOR_S, \
        f"only {free:.0f}s of the {span:.0f}s that passed was harness clock: " \
        f"the wall clock, not the pacer's, carried this schedule"

    # The gaps are the pacer's own decisions, read off its own clock. All six
    # respect the floor twice over — once as the planned gap (`gate - ended` is
    # a floor on it, asserted inside the loop), and once as the spacing the wire
    # actually had, which cannot be shorter than the floor the gate was built
    # from. And they are not a constant: measured over 20000 Monte-Carlo trials
    # of n=6 draws from this sampler, all six came out distinct 100 % of the
    # time and `max >= 1.2 * min` also held 20000/20000, so neither bound is a
    # coin flip at this n (a stricter one would be: `max >= 2 * min` holds only
    # 98.1 %, which is how a check starts wobbling again).
    assert min(realized) >= FLOOR_S, \
        f"a send left {min(realized):.1f}s after the last one, under the " \
        f"{FLOOR_S}s floor: {realized}"
    assert len(set(planned)) == len(planned), \
        f"the pacer planned the same gap twice: {planned}"
    assert max(planned) >= 1.2 * min(planned), \
        f"the gaps it planned were all within 20 % of one length: {planned}"
    assert all(g >= FLOOR_S for g in planned), planned
    assert unready >= 4, \
        f"only {unready} rounds held a queue that was ready to leave: the " \
        f"pacer may have been emptying it rather than pacing it"

    # CHECKED AND REPORTED — which clock `audit.jsonl` stamps. It is not this
    # one. `AuditLog(path, now_fn=time.time)` froze `time.time` as an object
    # when soc/core/shared/audit/__init__.py was imported, and the conftest
    # fixture patches `runner.time`, `Runner.__init__.__kwdefaults__` and
    # `Pacer.__init__.__defaults__` — never the audit constructor's default. So
    # the append-only stream the whole acceptance metric is built on rides the
    # wall clock while the schedule rides the harness clock, and this pins how
    # far apart those two got: the pacer saw ~1.5 hours of gaps while the human
    # watching this machine saw its sends arrive about 0.05 s apart. If a later
    # seam moves the audit stream onto the pacer's clock, this check goes red on
    # purpose, and docs/KNOWN-FLAKINESS.md has to be re-written, because the
    # number `facebook status` calls `gap_audit_cv` changes what it measures.
    #
    # The other consequence of the patched clock: the spend ledger's day key is
    # `day_str(now, [tz])` where `now` is the runner's `self._now()` — the same
    # patched clock — and the hourly soft cap window is `ts > now - 3600` on it
    # too. A 90 s harness offset near local midnight therefore moves spends into
    # another bucket (a midnight crossing re-fills the daily cap and slides the
    # hour window); a large one, like the ~12 h snapped to at the top of this
    # test, can move the whole rehearsal onto another calendar day. That only
    # ever *widens* capacity, and no claim in this file depends on a cap being
    # reached: 6 sends against a 40/day cap and a 99/hour soft cap.
    stamps = sorted(x["ts"] for x in
                    AuditLog(str(f.state / "audit.jsonl")).read("done"))
    assert len(stamps) >= 6, f"the audit stream has {len(stamps)} done lines"
    audit_span = stamps[-1] - stamps[0]
    assert audit_span < 30.0, \
        f"the audit stream moved {audit_span:.1f}s for 6 sends: it is no " \
        f"longer the wall clock, and gap_audit_cv now means something else"
    assert audit_span <= wall + 5.0, \
        f"audit span {audit_span:.1f}s vs wall {wall:.1f}s: the two clocks " \
        f"stopped being the same instrument"
    assert span > 100 * audit_span, \
        f"pacer span {span:.0f}s vs audit span {audit_span:.1f}s: the gap a " \
        f"human sees and the gap the pacer waits have merged again"
