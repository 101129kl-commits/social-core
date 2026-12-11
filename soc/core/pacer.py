"""One queue, one pacer, one tempo — the pacing/anti-detection layer.

fb-tools spread this across three places: the shared queue+daemon inside
each route CLI (its own queue.db, its own daemon), plus fbarmy's `sync`
reading the route's DB back, plus two prose warnings ("daemon and drain
must not run at the same time"). Here it is one object with one SQLite
queue and one clock:

  * log-normal gaps (median/sigma/floor) between *actual* sends,
  * daily comment cap + hourly soft cap (a spend budget),
  * active-hours window and optional weekend rest — an action outside the
    window is postponed (never a blocking wait: a round that blocks for
    six hours is a round that never returns),
  * identity-level cooldown on a rate/abuse signal: the tool stops calling
    while limited, because research says pushing more only delays recovery,
  * pause/resume with a reason,
  * an append-only audit trail, and `audit_cv()` — the acceptance metric
    for "your gaps actually look human" (CV > 0.5 over >= 20 sends).

Sends go through soc.core.writers.Writers.executor, which never sleeps: the
provider does one action now, and *when* is decided here.
"""

import time

from . import humanize, ledger, notify
from .shared.audit import AuditLog, intervals_cv
from .shared.pacing.budget import Budget
from .shared.pacing.config import Limits
from .shared.pacing.lognormal import LogNormalInterval
from .shared.pacing.windows import ActiveWindow
from .shared.queue.runner import Runner


def merge_caps(core_caps, core_total, pack_caps, pack_id=""):
    """One number per kind, from the human's `[limits]` and the platform's pack.

    The tighter of the two wins, and that direction is a decision with two
    reasons rather than a habit. A site ceiling a platform needs (its own daily
    ceiling on the act it counts most) must not be erased by a human writing a
    bigger number for a kind they were thinking about for some other reason; and
    a limit somebody deliberately wrote down must not be loosened by a platform
    stating a smaller
    one it never meant as a limit. Neither direction alone is safe, so both are
    checked, and every kind keeps the provenance of whichever number won: when a
    send stops, `status` can say whose number it was answering, which is the
    difference between "budget exhausted" and a sentence an operator can act on.

    Zero and unparseable values are skipped, not guessed at. The knob law and
    the limits law have each already complained about such a value in their own
    words; coercing junk into "no cap" here would make those two messages and
    this behaviour disagree.
    """
    caps, origin = {}, {}
    for kind, value in (core_caps or {}).items():
        try:
            caps[str(kind)] = int(value)
            origin[str(kind)] = "[limits]"
        except (TypeError, ValueError):
            continue
    try:
        total = int(core_total) if core_total else None
    except (TypeError, ValueError):
        total = None
    if total is not None:
        origin["total"] = "[limits]"
    label = f"[{pack_id}]" if pack_id else "[pack]"
    for kind, value in sorted((pack_caps or {}).items()):
        try:
            pv = int(value)
        except (TypeError, ValueError):
            continue
        if pv <= 0:
            continue
        if kind == "total":
            if not total or pv < total:
                total = pv
                origin["total"] = label
            continue
        have = caps.get(str(kind))
        if have is None or pv < have:
            caps[str(kind)] = pv
            origin[str(kind)] = label
    return caps, total, origin
from .shared.queue.store import Store
from .util import day_str, jread

SENT_STATES = {"done": "sent", "needs_human": "needs_human",
               "dropped": "failed"}


class Pacer:
    # `now_fn`/`sampler`/`rng` are a seam, not a feature flag: a clock and an
    # rng that only the real deployment leaves unseeded are something the test
    # suite cannot use — every "did the pacer wait long enough?" assertion
    # turns into a wall-clock race against this machine's speed, which is what
    # docs/KNOWN-FLAKINESS.md spent three rounds documenting. Injecting them
    # makes "when may the next send leave" a fact a check can read. Production
    # leaves all four at these defaults, so nothing here changes what a real
    # deployment does: same wall clock, same unseeded sampler, same tempo.
    def __init__(self, cfg, st, writers=None, store=None, sleep_fn=time.sleep,
                 now_fn=time.time, sampler=None, rng=None):
        self.cfg = cfg
        self.st = st
        self.identity = cfg.identity
        self.writers = writers
        self.store = store or Store(str(st.path))
        self.audit = AuditLog(str(cfg.paths.audit_log))
        self.limits: Limits = cfg.limits
        self._sleep_fn = sleep_fn      # drain() never sleeps; kept for parity
        self._now_fn = now_fn          # the one clock this object answers on
        self._rng = rng                # scheduling noise; None -> unseeded
        self.sampler = sampler or LogNormalInterval(
            float(self.limits.median_gap_s), float(self.limits.gap_sigma),
            floor_s=float(self.limits.gap_floor_s))
        # per-kind caps arrive as [limits.send_caps]; a `total` key inside it
        # is the platform-wide day, otherwise the legacy scalar is. The kind
        # names are the pack's vocabulary, not the core's — which is also why
        # the pack's own ceilings are folded in here instead of being consulted
        # by the platform somewhere else: one place decides the operative
        # number, and `merge_caps` says whose number it was.
        written = dict(self.limits.send_caps or {})
        core_total = written.pop("total", 0)
        from . import packs                # late, for the reason config.py and
        # knobs.py give too: the registry reads entry points, and a pack can only
        # be resolved while this process can see them. The deployment's own
        # platform is named explicitly, because the process-wide active pack can
        # be somebody else's in a test that bound one earlier.
        # A platform this deployment does not recognise contributes nothing
        # here. The one place that judges a mistyped `[platform] id` stays the
        # place that already says so (`config set`, and `doctor`); making the
        # pacer a second judge would put a second copy of that answer, in a
        # second spelling, in front of a round — which is exactly how the
        # vocabulary law drifted two slices ago. An operator whose platform name
        # is wrong gets one diagnostic, not a traceback from pacing.
        pack_vals = {}
        if cfg.platform in set(packs.known()):
            pack_vals = packs.knob_values(cfg.platform, cfg)
        pack_caps = pack_vals.get("send_caps") or {}
        caps, total, self.cap_origin = merge_caps(written, core_total,
                                                  pack_caps, cfg.platform)
        # The pack's pace classes and the dial values they name are read once per
        # deployment, not once per action: an operator's `[ptt] min_push_gap_s =
        # 45` must mean the same thing to every send in this run, and reading it
        # per action would let one send answer to a half-edited file.
        self._pace = packs.pace_classes(cfg.platform)
        self._pace_vals = pack_vals
        self.budget = Budget(str(st.path), self.identity,
                             daily_cap=int(self.limits.daily_comment_cap),
                             hourly_soft_cap=int(self.limits.hourly_soft_cap),
                             day_fn=lambda ts: day_str(ts, cfg.tz),
                             caps=caps, total_cap=total,
                             exclude_kinds=("read",))
        self.window = ActiveWindow(hours=self.limits.active_hours,
                                   tz=cfg.tz,
                                   weekend_rest=bool(
                                       self.limits.weekend_rest),
                                   action=str(getattr(
                                       self.limits, "out_of_window_action",
                                       "wait") or "wait"))
        self.max_attempts = int(cfg.work.get("max_send_attempts", 2) or 2)
        self._runner = None

    # ---------------------------------------------------------------- wiring
    def build_runner(self):
        if self._runner is None:
            if self.writers is None:
                raise RuntimeError("Pacer needs a Writers instance")
            self._runner = Runner(
                self.store, self.identity, self.writers.executor,
                audit=self.audit, sampler=self.sampler, budget=self.budget,
                window=self.window, max_attempts=self.max_attempts,
                now_fn=self._now_fn, rng=self._rng,
                pace_floor=self.pace_floor,
                # the machine's question, asked per action: see Runner.__init__.
                # Built here rather than passed in from outside, because the total
                # has to be re-read at the moment of each decision (see
                # `soft_verdict`), and this object is what owns the clock.
                soft_cap=self.soft_verdict)
        return self._runner

    # --------------------------------------------------------------- pacing
    def pace_floor(self, kind):
        """`(floor_seconds, immediate)` for one action kind, the pack's answer.

        facebook ships no pace classes and the facebook pack declares no knobs, so a
        facebook deployment gets `(0.0, False)` and paces exactly as it did
        before any of this existed: a pack's floor is an addition to facebook's
        lognormal ruler, never a replacement for it, and the pacing guardians
        (test_pacing_layers, test_pacing_distribution) are the evidence that
        nothing was retuned here.

        `immediate` comes from the pack saying "this act does not ride the
        lognormal clock"; the floor still applies, because a site interval is not
        a preference a random gap can satisfy.

        The coarseness is stated rather than hidden. One identity is one login
        and one clock, so a floor raised for one class also defers every other
        class on this identity, while PTT's real intervals are per board. The
        core cannot model that with a single timestamp, and splitting the clock
        would let one account push twenty boards at once and still claim it is
        inside its own pacing — so the coarse answer is the honest one, and the
        limit belongs in the sentence, not in a silent optimisation.
        """
        row = self._pace.get(str(kind or "")) or {}
        if not row:
            return 0.0, False
        floor_s = float(row.get("gap_s") or 0.0)
        knob = str(row.get("gap_knob") or "")
        if knob:
            # the dial wins when it exists; the class number is what the dial's
            # default was built from, and a check keeps the two from drifting
            floor_s = float(self._pace_vals.get(knob, floor_s))
        return floor_s, str(row.get("mode") or "") == "immediate"

    # ----------------------------------------------------------------- drain
    def drain(self, max_actions=None):
        """Send whatever is due *now*. Never blocks: outside-window actions
        are postponed to the next open, and the round reports what it is
        waiting for so `facebook watch` can sleep sensibly."""
        runner = self.build_runner()
        before = self.store.counts(self.identity)
        sent = 0
        passes = 0
        while passes < 12:
            passes += 1
            if max_actions is not None and sent >= int(max_actions):
                break
            if not runner.run_once():
                break
            sent += 1
        after = self.store.counts(self.identity)
        delta = {k: after.get(k, 0) - before.get(k, 0)
                 for k in set(before) | set(after)}
        out = {"sent": sent, "queue_delta": {k: v for k, v in delta.items()
                                             if v}}
        out.update(self.snapshot())
        out["soft_cap_parked"] = runner.soft_parked
        out["waiting_for"] = self.waiting()
        return out

    def _pending(self, limit=50):
        return self.store.list_actions(self.identity, ["queued", "retrying"],
                                       limit)

    def waiting(self):
        # the queue's pace_until was decided on this object's clock, so the
        # screen that answers "what is it waiting for, and for how long" must
        # read that clock too — otherwise a deployment with an injected clock
        # (a test) reports a wait that never ends
        now = self._now_fn()
        if self.store.is_paused(self.identity):
            return {"state": "paused", "reason": self.pause_reason(),
                    "until": 0}
        cd = self.store.cooldown_until(self.identity)
        if cd:
            return {"state": "cooldown", "until": cd,
                    "reason": self.store.cooldown_reason(self.identity),
                    "wait_s": int(max(0, cd - now))}
        pace = self.store.pace_until(self.identity)
        if pace:
            return {"state": "gap", "until": pace,
                    "wait_s": int(max(0, pace - now))}
        pend = self._pending()
        if not pend:
            return {"state": "idle", "until": 0}
        if not self.window.allowed(now):
            if getattr(self.window, "action", "wait") == "require_human":
                # nothing is waiting for a morning: the decision already went
                # to a person, so promising a future `until` here would lie
                return {"state": "outside_hours_needs_human", "until": 0,
                        "wait_s": 0,
                        "reason": f"sending window "
                                  f"{self.window.describe()} is closed and "
                                  f"this platform asks a person, not the "
                                  f"clock"}
            return {"state": "outside_active_hours",
                    "until": self.window.next_open(now),
                    "wait_s": int(max(0, self.window.next_open(now) - now))}
        if self.budget.remaining_today(now) <= 0:
            return {"state": "daily_cap_reached",
                    "until": self.window.next_open(now)}
        if any(not (getattr(a, "payload", None) or {}).get("approved")
               for a in pend):
            # Only an unapproved send is affected by the shared cap, and the order
            # of the two reads is not arbitrary: the queue is local while the
            # shared total is not, so the cheap question is asked first and the
            # ledger is opened only if something could actually be parked by it.
            soft = ledger.soft_state(self.cfg)
            if soft["park_unapproved"]:
                floor = (" — the total could not be established, so this"
                         " number is a floor, not the total"
                         if soft["answer"] == "unknown" else "")
                # The platform's own cap answered first above: it is the harder
                # fact, and it names a number this deployment set for itself. No
                # `until` here either, because the decision has gone to a person
                # and promising a future time would be a lie — the same
                # reasoning the window branch uses for
                # `outside_hours_needs_human`. `watch` sleeps on whatever this dict
                # hands it, and the total is re-read every round.
                return {"state": "soft_cap_reached", "until": 0, "wait_s": 0,
                        "reason": f"shared day total {soft['total']} of"
                                  f" {soft['cap']} send(s) across"
                                  f" {len(soft['deployments'])} registered"
                                  " deployment(s); only a send a person has"
                                  f" approved may continue{floor}"}
        due = min(a.scheduled_for for a in pend)
        if due > now:
            return {"state": "scheduled", "until": due,
                    "wait_s": int(max(0, due - now))}
        return {"state": "stuck", "until": due}

    # ------------------------------------------------------- the shared soft cap
    def soft_verdict(self, action):
        """May this action go out without a person? `None` says yes, a string is
        the reason it does not, and the reason belongs to the machine, not to this
        platform.

        The shared day total is read here, at the moment of the decision, and is
        deliberately not cached on this object. The total is the sum of what every
        registered deployment has spent today, and most of those spends are not
        this deployment's — a number frozen when the `Pacer` was built would be
        quietly understated by this deployment's own sends during the same round,
        and an understated spend is how a cap starts lying. `ledger.soft_state`
        also distinguishes `unknown` from `under`, and unknown parks an
        AI-initiated send: what is visible is a floor, not the total.

        A send a person has already approved is allowed through, which is the
        escape the soft cap is required to leave open: `Writers.enqueue` marks the
        approve path in `flow.py` with `payload["approved"]` (the `actions` table
        has no approval column and this project takes no schema migrations), and an
        approved send then faces this platform's own hard cap, enforced separately
        by `Runner.run_once`, which nothing here has loosened. An action written
        before that key existed reads as unapproved, which is what it was: the
        queue's history predates a human's yes.
        """
        state = ledger.soft_state(self.cfg)
        if not state["park_unapproved"]:
            return None
        payload = getattr(action, "payload", None) or {}
        if payload.get("approved"):
            return None
        draft = payload.get("draft_id")
        tail = f"; a person can still approve it with `ok {draft}`" if draft else ""
        if state["answer"] == "unknown":
            return (
                f"this machine's shared day total cannot be established"
                f" ({'; '.join(state['notes'][:2])}), so what is visible"
                f" ({state['total']} send(s)) is a floor rather than the total,"
                " and this send was never approved by a person" + tail)
        n = len(state["deployments"])
        return (
            f"this machine's shared day total is {state['total']} of"
            f" {state['cap']} send(s) across {n} registered deployment(s),"
            " this send was never approved by a person, and over the soft cap"
            " only an approved send may go — this platform's own hard cap still"
            " applies on top of it" + tail)

    # ------------------------------------------------------------------ sync
    def sync(self):
        """Fold queue outcomes back into drafts and events (same DB — one
        query, no cross-project queue.db peeking). Sent texts enter the
        near-duplicate memory only once the send really succeeded."""
        counts = {"sent": 0, "needs_human": 0, "failed": 0, "waiting": 0}
        for d in self.st.drafts_for_sync():
            a = self.st.action_status(d["action_id"])
            if not a:
                self.st.set_draft(d["id"], None,
                                  note="action row vanished from the queue")
                continue
            status = a["status"]
            if status in ("queued", "retrying", "scheduled", "running"):
                counts["waiting"] += 1
                continue
            mapped = SENT_STATES.get(status)
            if not mapped:
                continue
            payload = a["payload"]
            if isinstance(payload, str):
                payload = jread(payload, {})
            sent_text = payload.get("text") or d["text"]
            if mapped == "sent":
                mem = humanize.memory(self.st.path, self.identity)
                mem.record(sent_text)
            self.st.set_draft(d["id"], mapped,
                              note=(a["error"] or a["result"] or "")[:300])
            if d["event_id"]:
                self.st.set_event(d["event_id"],
                                  "sent" if mapped == "sent"
                                  else ("needs_human" if mapped ==
                                        "needs_human" else "drafted"))
            counts[mapped] = counts.get(mapped, 0) + 1
            if mapped == "sent":
                if int(d["notify"] or 0):
                    notify.queue(
                        self.st, "sent",
                        f"Sent to {payload.get('container') or d['url'] or d['event_id']}: "
                        f"{sent_text[:80]}", d["event_id"])
            else:
                ev = self.st.event(d["event_id"] or 0) or {}
                why = a["error"] or status
                notify.queue(
                    self.st, mapped,
                    f"Draft #{d['id']} ({d['gate']}) "
                    f"{mapped}: {why} — event #{d['event_id']} "
                    f"{(ev.get('author') or '')[:30]}", d["event_id"])
        return counts

    # ------------------------------------------------------------- control
    def pause(self, reason=""):
        self.store.pause(self.identity, reason or "paused by operator")

    def resume(self):
        self.store.resume(self.identity)

    def recover_stale_running(self, older_than_s=600.0):
        """Park actions a dead round left in RUNNING (see the store method):
        the action goes to needs_human, its draft flips to needs_human to
        match (so `ok` can re-queue it after a human checks the platform),
        and a notification says why. Returns the recovered actions."""
        actions = self.store.recover_stale_running(
            self.identity, self._now_fn() - float(older_than_s))
        for a in actions:
            p = a.payload or {}
            did = p.get("draft_id")
            if did:
                try:
                    self.st.set_draft(
                        did, "needs_human",
                        note="round died mid-send; recovered stale running")
                except Exception:
                    pass
            notify.queue(
                self.st, "needs_human",
                f"action {a.id} ({a.kind}) was recovered from a dead round "
                f"mid-send — check the platform before approving a retry",
                p.get("event_id"))
        return actions

    def cooldown(self, seconds, reason=""):
        self.store.set_cooldown(self.identity, self._now_fn() + float(seconds),
                                reason)

    def pause_reason(self):
        return str(self.store._meta_get(f"{self.identity}:paused") or "")

    # ------------------------------------------------------------ reporting
    def audit_cv(self):
        try:
            cv = intervals_cv(str(cfg_path(self.cfg, "audit_log")))
        except Exception:
            cv = None
        return cv

    def snapshot(self):
        now = self._now_fn()
        cd = self.store.cooldown_until(self.identity)
        pace = self.store.pace_until(self.identity)
        L = self.limits
        return {
            "identity": self.identity,
            "paused": self.store.is_paused(self.identity),
            "pause_reason": self.pause_reason(),
            "cooldown_until": cd or 0,
            "cooldown_reason": self.store.cooldown_reason(self.identity),
            "pace_until": pace or 0,
            "in_active_hours": bool(self.window.allowed(now)),
            "active_hours": L.active_hours,
            "active_hours_described": self.window.describe(),
            "out_of_window_action": getattr(self.window, "action", "wait"),
            "weekend_rest": bool(L.weekend_rest),
            "budget_left_today": int(self.budget.remaining_today(now)),
            "daily_comment_cap": int(L.daily_comment_cap),
            # the platform-wide day cap actually in force: with
            # [limits.send_caps] total = 30 set, daily_comment_cap (40) is no
            # longer the number that stops a send, and status must not claim
            # it is
            "total_daily_cap": int(self.budget.total_cap),
            "send_caps": dict(getattr(self.budget, "caps", {}) or {}),
            "cap_origins": dict(getattr(self, "cap_origin", {}) or {}),
            "pace_floors": {k: float(v.get("gap_s") or 0.0)
                            for k, v in (getattr(self, "_pace", {}) or {}).items()},
            "pace_immediate": sorted(k for k, v
                                     in (getattr(self, "_pace", {}) or {}).items()
                                     if str(v.get("mode") or "") == "immediate"),
            "caps_left_today": self.budget.caps_remaining(now),
            "hourly_soft_cap": int(L.hourly_soft_cap),
            "median_gap_s": float(L.median_gap_s),
            "queue": self.store.counts(self.identity),
            "gap_audit_cv": self.audit_cv(),
        }


def cfg_path(cfg, which):
    return getattr(cfg.paths, which)
