"""Drain runner: pulls due actions from the queue, applies pacing/budget/
window, calls the project's executor, and maps failures onto the status
machine (research §4: on limits, STOP calling; continuing increases call
count and delays recovery)."""

import random
import time

from .store import (DONE, DROPPED, NEEDS_HUMAN, RETRYING, RUNNING)


class RetryLater(Exception):
    def __init__(self, delay_s, message=""):
        super().__init__(message or f"retry in {delay_s:.0f}s")
        self.delay_s = float(delay_s)


class Blocked(Exception):
    """Identity-level cooldown: nothing may run until until_ts."""

    def __init__(self, until_ts, message=""):
        super().__init__(message or f"blocked until {until_ts}")
        self.until_ts = float(until_ts)


class NeedsHuman(Exception):
    pass


class Permanent(Exception):
    pass


def next_pace_time(now, sample, floor_s=0.0, immediate=False):
    """When the next send may go, given the ruler's sample and the pack's floor.

    Kept as a plain function because it is the whole decision and it must be
    testable without a database, a provider or a clock: three lines inline in a
    loop are where a rule like this hides.

    The floor only ever raises the wait — facebook's ruler stays facebook's ruler, and a
    pack that names no floor changes nothing at all. `immediate` drops the
    lognormal sample (a pack saying "this act does not ride the random clock",
    which is PTT's answer for a 發文) but keeps the floor: a site interval is not
    a preference a random gap can happen to satisfy.
    """
    base = float(now)
    if immediate:
        return base + max(0.0, float(floor_s or 0.0))
    return base + max(float(sample), float(floor_s or 0.0))


class Runner:
    def __init__(self, store, identity, executor, *, audit, sampler=None,
                 budget=None, window=None, max_attempts=3, rng=None,
                 now_fn=time.time, pace_floor=None, soft_cap=None):
        self.store = store
        self.identity = identity
        self.executor = executor
        self.audit = audit
        self.sampler = sampler
        self.budget = budget
        self.window = window
        self.max_attempts = max_attempts
        # separate rng for scheduling noise: the pacing sampler must stay
        # reproducible on its own seed, window jitter must not steal it
        self.rng = rng or random.Random()
        self._now = now_fn
        # the platform pack's answer, asked per action kind: (floor_seconds,
        # immediate). None keeps the old behaviour exactly, which is what facebook and
        # every pack without pace classes gets; passing a callable is the pack
        # speaking, not the queue deciding for it.
        self.pace_floor = pace_floor
        # the MACHINE (not a platform) hands this callable in: given one action it
        # returns None when the send may go without a person, or a reason string
        # when it may not. `None` keeps every existing caller exactly as it was,
        # including both facebook deployments and every test that never heard of a
        # shared cap. It is asked per action because the answer depends on that
        # action's own payload: a send a person has approved outruns the machine's
        # soft cap, an AI-initiated one does not.
        self.soft_cap = soft_cap
        # what this Runner parked, so whoever built it can say so: id, kind, why
        self.soft_parked = []

    def _log(self, event, action, **kw):
        self.audit.write({"event": event, "id": action.id,
                          "kind": action.kind, "identity": self.identity,
                          **kw})

    def run_once(self):
        """Process at most one due action. True if an action was attempted."""
        now = self._now()
        st = self.store
        ident = self.identity
        if st.is_paused(ident):
            return False
        cd = st.cooldown_until(ident)
        if cd and now < cd:
            return False
        pace = st.pace_until(ident)
        if pace and now < pace:
            return False
        action = st.due(ident, now)
        if action is None:
            return False

        if self.window and not self.window.allowed(now):
            # Two ways to be outside the window, and they are not the same
            # decision. facebook waits (the work is still its own to do later);
            # PTT quiet hours hand it to a person, because PTT writes are
            # irreversible and "it is late" is exactly when a human should
            # choose. Either way the action is not marked as failed.
            if getattr(self.window, "action", "wait") == "require_human":
                why = (f"outside the sending window "
                       f"({getattr(self.window, 'describe', lambda: '?')()}): "
                       f"this platform asks a person rather than waiting for "
                       f"the window to open")
                st.needs_human(action.id, why)
                self._log("needs_human", action, error=why)
                return False
            # next_open + 1 second would land the first send of the day at
            # 10:00:01 sharp, every day, forever — a clockwork tell of its
            # own. A person who opens the app at 10:00 does not post at
            # 10:00:01; scatter the wake-up over the first half hour.
            open_at = self.window.next_open(now)
            # bump_attempt=False: waiting for the window is not a failure.
            # With max_send_attempts = 2, a draft queued on Friday would be
            # DELETED by the weekend rest, not carried to Monday.
            st.reschedule(action.id, open_at + self.rng.uniform(60, 1800),
                          "outside active window", bump_attempt=False)
            return False
        if self.soft_cap is not None:
            # The machine asks once per action, BEFORE anything is spent. The
            # order is not interchangeable: a send the shared cap defers has to be
            # back in the queue untouched, so putting this after `try_consume`
            # would pay for a send that never happened and then report a day total
            # inflated by its own deferrals. Approved sends get `None` here and go
            # on to face this platform's own hard cap below, which is the whole
            # point of the shared cap being soft rather than hard.
            #
            # Like the window check above, this is a decision and not a failure:
            # no attempt is burned and nothing is marked failed. Like that check's
            # require_human branch, it ends this pass instead of scanning the rest
            # of the queue, so a queued send a person has approved waits for the
            # next pass — that is exactly how PTT quiet hours already behaves, so
            # the shape is inherited rather than invented here.
            why = self.soft_cap(action)
            if why:
                st.needs_human(action.id, why)
                self._log("soft_cap", action, error=why)
                self.soft_parked.append({"id": action.id, "kind": action.kind,
                                         "why": why})
                return False
        if self.budget and not self.budget.try_consume(now, action.kind):
            # name the cap that stopped it: with per-kind caps and a platform
            # total, "budget exhausted" in `status` tells an operator nothing
            # they could act on (wait for morning? or is just this kind spent?)
            why = "budget exhausted"
            for probe in (getattr(self.budget, "block_reason", None), None):
                if probe:
                    why = probe(now, action.kind) or why
                    break
            until = (self.window.next_open(now) if self.window
                     else now + 3600.0)
            st.reschedule(action.id, max(until, now + 900.0)
                          + self.rng.uniform(0, 600),
                          why, bump_attempt=False)
            return False

        st.set_status(action.id, RUNNING)
        try:
            result = self.executor(action)
        except RetryLater as e:
            self._retry(action, e, e.delay_s)
        except Blocked as e:
            # an identity-level pause is an ENVIRONMENT condition, not a
            # failure of this action. Burning a retry attempt on it means
            # "FB said slow down for four hours" deletes a draft that would
            # otherwise have gone out by itself after `facebook resume`. Same for a
            # security checkpoint: park the account, keep the work.
            until = max(e.until_ts, self._now() + 60.0)
            st.set_cooldown(self.identity, until, str(e))
            st.reschedule(action.id, until, str(e), bump_attempt=False)
            self._log("cooldown", action,
                      until_s=round(until - self._now()), error=str(e))
        except NeedsHuman as e:
            st.needs_human(action.id, str(e))
            self._log("needs_human", action, error=str(e))
        except Permanent as e:
            st.drop(action.id, str(e))
            self._log("dropped", action, error=str(e))
        except Exception as e:  # unexpected: back off, keep attempts
            self._retry(action, e, 300.0)
        else:
            st.finish(action.id, result)
            self._log("done", action, result=str(result))
            if self.sampler:
                gap = float(self.sampler.sample())
                floor_s, immediate = 0.0, False
                if self.pace_floor is not None:
                    pair = self.pace_floor(action.kind)
                    floor_s, immediate = (float(pair[0]), bool(pair[1]))
                self.store.set_pace_until(
                    self.identity,
                    next_pace_time(self._now(), gap, floor_s, immediate))
            return True
        return False

    def _retry(self, action, exc, delay):
        attempts = action.attempts + 1
        if attempts >= self.max_attempts:
            self.store.drop(action.id, f"max attempts reached: {exc}")
            self._log("dropped", action, error=f"max attempts: {exc}")
        else:
            self.store.reschedule(action.id, self._now() + delay, str(exc))
            self._log("retry", action, delay_s=round(delay, 1),
                      error=str(exc))
