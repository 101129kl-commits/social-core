"""`fb2 step` — one round, and `fb2 watch` — the loop that keeps running it.

The whole daily protocol is ONE command per round, because every extra step
is one more way for a long-running agent to lose the plot (the old
PROTOCOL.md had a numbered "round ritual" precisely because the tool needed
six). A round is:

    consent check -> patrol -> drain the one queue -> sync outcomes
           -> risk findings -> daily digest (once) -> upkeep (once) -> emit
           notifications -> collect jobs

and it ends by printing the work orders the outside brain has to answer,
plus the drafts waiting for the operator. It never sleeps mid-round and
never generates anything itself.

Consent is re-read every round rather than once at startup, because `fb2
watch` may run for hours while a person changes their mind: a grant or a
revocation takes effect on the next round, and a change to what was agreed to
re-arms the dry run on its own.

`fb2 watch` is the same code path in a loop for people who prefer a daemon;
it holds the lock the whole time, so `fb2 step` refuses to run alongside it
(exit 1) instead of quietly doubling the tempo.
"""

import time

from . import consent, dialect, flow, ledger, notify, observe, packs
from . import result, upkeep, writers as writers_mod
from .config import load as load_config
from .lock import LockHeld, acquire, release
from .pacer import Pacer
from .readers import Readers
from .scout import Scout
from .shared.queue.store import Store
from .state import State
from .util import die

DAY_CAP_S = 6 * 3600.0


class App:
    """One object holding config + state + providers + queue, built the same
    way for every verb, so `step`, `answer`, `status` and `watch` cannot
    disagree about what "the current configuration" means."""

    def __init__(self, config=None, state=None, data=None, sleep_fn=time.sleep,
                 no_send=None):
        self.cfg = load_config(config, state=state, data=data)
        self.cfg.paths.ensure()
        self.st = State(self.cfg.paths.db, tz=self.cfg.tz,
                        platform=getattr(self.cfg, "platform", ""))
        self.store = Store(str(self.cfg.paths.db))
        self.writers = writers_mod.Writers(self.cfg, self.st, self.store,
                                           no_send=no_send)
        # consent decides per round whether anything may be clicked, so the
        # dry run it imposes must never leak into the next round as a sticky
        # flag: remember what the operator asked for, then OR it with consent
        # each round from a clean base
        self._no_send_requested = bool(self.writers.no_send)
        self.pacer = Pacer(self.cfg, self.st, self.writers, store=self.store,
                           sleep_fn=sleep_fn)
        self.readers = Readers(self.cfg, self.st, sleep_fn=sleep_fn)
        self.scout = Scout(self.cfg, self.st, self.readers, sleep_fn=sleep_fn)
        self._notifier = None
        self._lock = None
        # Registration in the shared ledger is a courtesy to the OTHER deployments
        # on this machine, so it must never be the reason this one failed to open.
        # It happens here rather than only at `init` for two reasons: a deployment
        # created before this file existed still shows up in a shared view instead
        # of staying invisible forever, and `last_seen_at` then answers "when was
        # this deployment last used", which a one-time registration at init could
        # only answer once. `ledger_registration` is a plain dict, not an open
        # handle: `maybe_register` opens, writes and closes in one breath, so
        # `App.close()` has nothing new to clean up.
        self.ledger_registration = ledger.maybe_register(self.cfg)

    # -- notifier is lazy: doctor may run without a channel configured ------
    @property
    def notifier(self):
        if self._notifier is None:
            self._notifier = notify.build(self.cfg, self.st)
        return self._notifier

    def findings(self):
        return observe.findings(self.cfg, self.st, self.readers,
                                self.writers, self.pacer)

    def close(self):
        for closer in (getattr(self.readers, "close", None),
                       getattr(self.writers, "close", None),
                       getattr(self.store, "close", None)):
            try:
                if closer:
                    closer()
            except Exception:
                pass
        self.st.close()

    # ----------------------------------------------------------------- round
    def round(self, scout=True, drain=True, max_actions=None, json_out=False,
              quiet=False, no_print=False, risk=True):
        out = {}
        # ---- consent first: it decides whether this round may click at all.
        # Re-read every round, because a grant (or a cap change) while `watch`
        # is running has to take effect without restarting the loop.
        cs = consent.state_of(self.cfg, self.st)
        out["consent"] = {k: v for k, v in cs.items() if k != "changed"}
        out["consent"]["changed"] = len(cs.get("changed") or [])
        self.writers.no_send = bool(self._no_send_requested or cs["dry_run"])
        reasons = []
        if self._no_send_requested:
            reasons.append("--no-send / [write] no_send")
        if cs["dry_run"]:
            reasons.append(cs["why"])
        out["dry_run"], out["dry_run_reasons"] = bool(reasons), reasons
        out["scout"] = (self.scout.patrol() if scout else
                        {"skipped": [{"why": "scout skipped for this round"}]})
        # an event with no job is a hole, not a detail: the patrol that found
        # it may have died halfway, or the row may predate this deployment
        out["reconciled"] = flow.reconcile(self.st, self.cfg)
        out["drain"] = (self.pacer.drain(max_actions=max_actions) if drain
                        else {"skipped": [{"why": "--no-drain"}]})
        out["sync"] = self.pacer.sync()
        if risk:
            items = self.findings()
            out["findings"] = items
            out["risk_order"] = observe.open_risk_order(self.st, self.cfg,
                                                        items)
        if self.cfg.digest.get("enabled", True):
            out["digest"] = observe.digest_maybe(self.cfg, self.st,
                                                 self.readers, self.pacer)
        # once-a-day upkeep, on the same day boundary the caps and the digest
        # use ([tz], not the host clock). A deployment that runs for a month
        # otherwise discovers that scraped content and the audit log only
        # ever grew because nobody had decided how much that costs.
        out["prune"] = upkeep.prune_maybe(self.cfg, self.st)
        out["emitted"] = notify.emit(self.cfg, self.st, self.notifier)
        out["orders"] = [flow.order_payload(self.st, self.cfg, o)
                         for o in self.st.orders(status="open", limit=100)]
        out["pending_drafts"] = observe.pending_payload(self.st)
        out["notifications"] = notify.pending_payload(self.st)
        out["read_budget_left"] = self.readers.budget_left()
        out["pacer"] = self.pacer.snapshot()
        out["pacer"]["waiting_for"] = self.pacer.waiting()
        if not no_print:
            _print_round(out, json_out=json_out, quiet=quiet)
        return out

    # ------------------------------------------------------------------ lock
    def acquire(self, role="step", steal=True):
        self.locked_role = role if acquire(self.cfg.paths.lock, role=role,
                                           steal=steal) else ""
        return self.locked_role

    def release(self):
        if getattr(self, "locked_role", ""):
            release(self.cfg.paths.lock)
            self.locked_role = ""

    # ----------------------------------------------------------------- watch
    def watch(self, cycles=None, cycle_cap_s=900.0, json_lines=False,
              sleep_fn=time.sleep, should_stop=None, scout=True):
        """Same code path as `fb2 step`, in a loop, holding the lock the
        whole time. Exit on Ctrl-C; a round that raises is reported and the
        loop survives, because losing a day of patrolling to one bad row is
        the worst failure mode this system has."""
        try:
            self.acquire(role="watch", steal=False)
        except LockHeld as e:
            die(str(e), 1)
        n = 0
        try:
            while True:
                try:
                    out = self.round(scout=scout, no_print=not json_lines,
                                     json_out=json_lines)
                except Exception as e:
                    out = {"error": f"round failed ({e}); loop continues",
                           "orders": [flow.order_payload(self.st, self.cfg, o)
                                      for o in self.st.orders(status="open",
                                                              limit=100)],
                           "pending_drafts": observe.pending_payload(self.st),
                           "notifications": notify.pending_payload(self.st)}
                n += 1
                if should_stop and should_stop():
                    break
                if cycles and n >= int(cycles):
                    break
                sleep_s, why = next_sleep(self, out, cycle_cap_s)
                if not json_lines:
                    print(f"  (sleeping {sleep_s:.0f}s: {why})", flush=True)
                sleep_fn(sleep_s)
        except KeyboardInterrupt:
            if not json_lines:
                print("\n(watch stopped)", flush=True)
        finally:
            self.release()
        return n


# --------------------------------------------------------------------- sleep
def next_sleep(app, out, cap_s=900.0, now=None):
    """When to wake up: the sooner of "an action becomes sendable", "a
    container is due for patrol", and the active window opening — capped, so
    a clock jump or a bad timestamp can never sleep away the day."""
    now = now or time.time()
    cands = []
    wait = (out.get("pacer") or {}).get("waiting_for") or {}
    if wait.get("state") in ("cooldown", "queued", "paused", "outside_hours"):
        if wait.get("until"):
            cands.append((max(0.0, float(wait["until"]) - now + 1.0),
                          f"{wait['state']} until it ends"))
        elif wait.get("wait_s"):
            cands.append((float(wait["wait_s"]) + 1.0,
                          f"{wait['state']} gap"))
    if wait.get("state") == "idle":
        dues = [float(c.get("next_patrol_at") or 0) for c in
                app.st.containers(enabled_only=True)
                if float(c.get("next_patrol_at") or 0) > now]
        if dues:
            cands.append((min(dues) - now, "next patrol is due"))
        else:
            cands.append((float(app.cfg.scout["patrol_median_s"]) / 2.0,
                          "patrol median"))
    window = app.pacer.window
    if window and not window.allowed(now):
        cands.append((max(0.0, window.next_open(now) - now),
                      "active window opens"))
    if not cands:
        cands.append((120.0, "nothing pending"))
    sleep_s, why = min(cands, key=lambda x: x[0])
    sleep_s = min(max(sleep_s, 3.0), min(float(cap_s), DAY_CAP_S))
    return sleep_s, why


# ---------------------------------------------------------------- printing
def round_result(out, verb="step"):
    """The core answer for a finished round — one place, used by both the
    printer and `fb2 step`'s exit code.

    Before ⑤ this decision lived inside `cmd_step` as a read of a nested field
    (`out["scout"]["stop_kind"] == "budget"` → return 5), which meant the number
    was invented by the entry point, the payload never said why the round had
    stopped, and a rename anywhere in `scout` would silently turn rc 5 into rc 0.
    Now the round reports the core's reason (`read_budget_spent`) and the dialect
    table decides what number that becomes for the voice in force — 5 for fb2, rc
    1 plus a `next_action` for PTT, which is what the table always said and what
    nothing in the code used to know.
    """
    # A person being owed something outranks a back-off, so the shared soft cap
    # is read before the read-budget answer: rc 2 says "someone is needed" and an
    # operator must not miss it, while the read-budget fact survives in the payload,
    # the digest note and `status`. The branch cannot fire unless something was
    # actually parked, so a round whose reading budget is spent still answers rc 5
    # exactly as it did before — which is what test_wiring's budget case proves, and
    # the ordering is the part a reader should be able to check here rather than
    # infer from an exit code.
    parked = (out.get("drain") or {}).get("soft_cap_parked") or []
    if parked:
        first = parked[0]["why"]
        return result.soft(
            "soft_cap_reached",
            f"{len(parked)} send(s) were handed to a person: this machine's"
            " shared day total is spent, and those sends were never approved by"
            " a human. Over the soft cap only an approved send may go, and it"
            " then faces its own platform's hard cap."
            f" The first one said: {first}",
            verb=verb,
            next_action=result.next_action(
                "status-all",
                why="whose sends make up the shared total, and where each"
                    " deployment's own day begins"),
            data={"soft_cap_parked": parked,
                  "count": len(parked)})
    scout = out.get("scout") or {}
    if scout.get("stop_kind") == "budget":
        return result.budget_spent(
            "today's read allowance is spent: reading stops, sending is not "
            "affected", verb=verb,
            backoff_hint_s=scout.get("backoff_hint_s"),
            next_action=result.next_action(
                dialect.prog(), "digest",
                why="stop patrolling today; the send queue keeps draining on "
                    "its own schedule"),
            data={"stop_kind": "budget"})
    return result.ok(verb=verb)


def _say(message):
    """One rendered line: fill program-name tokens at print time.

    `step` has its own printer (one round, one document, no second verb),
    so it has to do what `dialect.show` does for every other verb.
    """
    print(dialect.expand(message))


def _print_round(out, json_out=False, quiet=False):
    import json
    if json_out:
        payload = dialect.payload_for(out, json_out=True, verb="step",
                                      res=round_result(out))
        _say(json.dumps(dialect.expand(payload), ensure_ascii=False,
                        indent=2, default=str))
        dialect.mark_printed()          # this round has now spoken: a fault
                                        # afterwards must not talk over it
        return
    s = out.get("scout") or {}
    dialect.mark_printed()              # the human rendering counts as speaking
    if not quiet:
        _say(f"scout: new events {s.get('events_new', 0)}, orders "
              f"{s.get('orders_opened', 0)}, ignored {s.get('ignored', 0)}, "
              f"errors {'; '.join(s.get('errors') or []) or 'none'}")
    d = out.get("drain") or {}
    if s.get("stopped"):
        # The number quoted here is the voice's, not the core's: a PTT caller
        # reading "exit 5" and branching on it would be branching on a code that
        # does not exist in its own contract, which is the mistake ⑤'s table
        # exists to prevent. fb2 still hears "exit 5", which is what its docs and
        # its skill file promise.
        stop_rc = dialect.exit_code(round_result(out))
        _say(f"  reads stopped: {s['stopped']} "
              f"(kind={s.get('stop_kind') or '?'}; exit {stop_rc} means stop "
              f"reading today)")
    qd = ", ".join(f"{k}={v}" for k, v in (d.get("queue_delta") or {}).items()
                   if v)
    wait = d.get("waiting_for") or {}
    state = wait.get("state") or "idle"
    more = f" (+{int(wait['wait_s'])}s)" if wait.get("wait_s") else ""
    if wait.get("reason"):
        more += f" [{wait['reason']}]"
    _say(f"drain: sent {d.get('sent', 0)}"
          + (f", queue moved: {qd}" if qd else "")
          + f"; waiting: {state}{more}")
    if out.get("dry_run"):
        # say it out loud even when there are no findings: "why did nothing
        # go out today" should never require reading a JSON payload
        _say(f"  DRY RUN, nothing was {packs.nouns()['send_past']}: "
              f"{'; '.join(out.get('dry_run_reasons') or [])[:160]}")
    for o in out.get("orders") or []:
        _say(flow.order_line(o))
    for p in out.get("pending_drafts") or []:
        _say(f"[{p['draft_id']}] DRAFT #{p['draft_id']} waiting for approval"
              f" ({p['waiting_s'] // 3600}h, {(p['reasons'] or ['?'])[0]}): "
              f"{p['text'][:70]}")
    for n in out.get("notifications") or []:
        _say(f"[{n['id']}] NOTIFY ({n['kind']}): {(n['text'] or '')[:90]}")
    if not (out.get("orders") or out.get("pending_drafts")
            or out.get("notifications")):
        _say("(nothing to do)")
    fnd = out.get("findings") or []
    if fnd:
        _say(f"risk: {len(fnd)} finding(s): {' | '.join(fnd[:5])}")
