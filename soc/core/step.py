"""`facebook step` — one round, and `facebook watch` — the loop that keeps running it.

The whole daily protocol is ONE command per round, because every extra step
is one more way for a long-running agent to lose the plot (the old
PROTOCOL.md had a numbered "round ritual" precisely because the tool needed
six). A round is:

    consent check -> background briefing -> patrol -> drain the one queue
           -> sync outcomes -> risk findings -> daily digest (once) -> upkeep
           (once) -> emit notifications -> collect jobs

and it ends by printing the work orders the outside brain has to answer,
plus the drafts waiting for the operator. It never sleeps mid-round and
never generates anything itself.

Consent is re-read every round rather than once at startup, because `facebook
watch` may run for hours while a person changes their mind: a grant or a
revocation takes effect on the next round, and a change to what was agreed to
re-arms the dry run on its own.

`facebook watch` is the same code path in a loop for people who prefer a daemon;
it holds the lock the whole time, so `facebook step` refuses to run alongside it
(exit 1) instead of quietly doubling the tempo.
"""

import time

from . import account_mode
from . import briefing, campaign, consent, dialect, flow, ledger, notify
from . import observe, packs
from . import result, upkeep, writers as writers_mod
from .config import load as load_config
from .lock import LockHeld, acquire, release
from .pacer import Pacer
from .providers.base import NeedsHuman, ProviderError, ReadUnavailable
from .readers import Readers
from .scout import Scout
from .shared.queue.store import Store
from .state import State
from .util import die

DAY_CAP_S = 6 * 3600.0

# ---- mode C round guards (MERGE-PLAN §4.3 step 3) --------------------------
# `collect` shares the round with `drain`, and sends own the tempo: the
# engine's own caps (max_scrolls x min_delay plus max_posts enrichments,
# ~1-4 min per topic at the shipped defaults) bound ONE topic, but nothing
# in the engine bounds the NUMBER of topics a round may ask for. These two
# numbers live here rather than inside the CRLF engine file so the engine
# stays what the standalone (mode A) run drives: at most COLLECT_MAX_TOPICS
# containers per round, and the rest are listed under `deferred` and pick up
# the next round — a scope of forty groups cannot starve the send queue.
# COLLECT_MAX_S is the wall marker written into the round output; a phase
# that passed it stays visible (and `watch`'s next_sleep keeps the cadence).
COLLECT_MAX_TOPICS = 3
COLLECT_MAX_S = 900.0

#: The output keys `_collect_phase` publishes; a failure record carries the
#: same shape so consumers never branch on which kind of dict they got.
COLLECT_KEYS = ("mode", "reader", "db", "out_dir", "topics", "deferred",
                "posts", "groups", "rows_in", "rows_kept", "rows_rejected",
                "refusal_rate", "reason_counts", "run_id", "stopped",
                "duration_s", "wall_budget_s", "error", "error_kind",
                "skipped")


def _collect_record(**kw):
    """One `collect` output dict: the same keys on every path (phase ran,
    phase failed, phase skipped), so `round_result` and `_print_round` read
    one shape."""
    rec = {k: "" for k in ("mode", "reader", "db", "out_dir")}
    rec.update({"topics": [], "deferred": [], "posts": 0, "groups": 0,
                "rows_in": 0, "rows_kept": 0, "rows_rejected": 0,
                "refusal_rate": 0.0, "reason_counts": {}, "run_id": 0,
                "stopped": "", "duration_s": 0.0, "skipped": [],
                "wall_budget_s": COLLECT_MAX_S, "error": "",
                "error_kind": ""})
    rec.update(kw)
    return rec


class App:
    """One object holding config + state + providers + queue, built the same
    way for every verb, so `step`, `answer`, `status` and `watch` cannot
    disagree about what "the current configuration" means."""

    #: Offline seam for the mode C collect phase: set (on the class or the
    #: instance) to a scraper engine object to drive `collect()` without
    #: Chromium — tests and playtest harnesses do exactly this. None means
    #: the real FacebookEngine. Class-level on purpose: a deployment built
    #: inside `cli.main` has no instance a test could reach, and mode A never
    #: reads it at all.
    collect_engine = None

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
        # ---- mode C (MERGE-PLAN §4.3): the resolved plan decides whether a
        # round grows a `collect` phase in front of `patrol`. Everything here
        # is gated on the SHARED mode further down, so a mode-A App is
        # byte-for-byte the App it was: the plan is resolved for reporting,
        # and a resolution failure must not stop a deployment from opening
        # (doctor already turns it red).
        self.account_plan = None
        try:
            self.account_plan = account_mode.resolve_for(
                self.cfg, self.cfg.account_mode)
        except Exception:
            pass
        # Mode C's patrol must read what collect just wrote, and the tree
        # already has one mechanism for "which provider answers read.feed":
        # the config `[read]` table (`Readers.read` re-reads it every call).
        # The plan resolves that binding — `browser` (mode C's default) becomes
        # `db_facebook` for this process — instead of forking the reader
        # registry or teaching Scout a mode. A binding the operator set to
        # anything else (`fake` in the harness, `db_facebook` written by hand)
        # is left exactly where they put it: the no-silent-substitution rule
        # cuts both ways.
        if self.cfg.account_mode == account_mode.SHARED and \
                self.cfg.read.get("feed") == "browser":
            self.cfg.read["feed"] = "db_facebook"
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
              quiet=False, no_print=False, risk=True, briefing_on=True):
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
        # ---- background before the patrol: a gen order opened this round is
        # answered with today's background, not yesterday's. Paced by
        # [briefing] refresh_every_s, so a watch loop refreshes on schedule
        # without a second process, and a failing source is a line in the
        # round, never a failed round.
        out["briefing"] = (briefing.refresh_if_due(self.cfg, self.st)
                           if briefing_on else
                           {"skipped": ["--no-briefing"]})
        # ---- mode C only, and only HERE (MERGE-PLAN §4.3 step 3): the round
        # becomes collect -> patrol -> drain. `collect` runs the scraper's
        # read loop in-process on the core's own browser session and writes
        # `scraper.db`; the patrol below reads that DB through the
        # `db_facebook` binding resolved from the plan (see App.__init__).
        # A mode-A round never enters this branch and grows no new key: same
        # round, same output keys, same exit-code contract. A collect that
        # raises is RECORDED, never propagated — `watch` must survive it the
        # way it survives a bad row, and `round_result` turns the recorded
        # error into a non-zero round, so "collect failed" can never read as
        # success. `drain` keeps its place: collect is capped (COLLECT_MAX_*)
        # and spends no action budget, so it cannot starve the sends.
        if self.cfg.account_mode == account_mode.SHARED:
            try:
                out["collect"] = self._collect_phase()
            except Exception as e:
                out["collect"] = _collect_record(
                    mode=self.cfg.account_mode,
                    reader=self.cfg.read.get("feed", ""),
                    error=str(e)[:400], error_kind=type(e).__name__)
        out["scout"] = (self.scout.patrol() if scout else
                        {"skipped": [{"why": "scout skipped for this round"}]})
        # an event with no job is a hole, not a detail: the patrol that found
        # it may have died halfway, or the row may predate this deployment
        out["reconciled"] = flow.reconcile(self.st, self.cfg)
        # A previous round killed mid-send leaves its action in RUNNING
        # forever without this sweep (due() only sees queued/retrying);
        # recover before draining so the queue can never wedge silently.
        out["recovered"] = len(self.pacer.recover_stale_running())
        out["drain"] = (self.pacer.drain(max_actions=max_actions) if drain
                        else {"skipped": [{"why": "--no-drain"}]})
        out["sync"] = self.pacer.sync()
        # campaign layer (M7.1): reference this deployment's sent posts in
        # the shared campaign db — references only, never text (law 5). Only
        # when this deployment declares a campaign, so a plain deployment's
        # round grows no new key. A campaign db that cannot be opened is a
        # line in the record, never a failed round.
        if campaign.declared_id(self.cfg):
            out["campaign"] = campaign.record_sends(self.cfg, self.st)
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
        # D5: the watchdog line a cron can alert on — a completed round is
        # the only thing that stamps this, so `status` can answer "how long
        # since a round last finished" without a second process watching.
        self.st.kv_set("last_round_at", str(time.time()))
        if not no_print:
            _print_round(out, json_out=json_out, quiet=quiet)
        return out

    # ------------------------------------------------------- mode C collect
    def _collect_targets(self):
        """What to collect: the containers this deployment patrols.

        One search per container per round (the container's own URL is the
        query the merged engine types into Facebook's search page; whether
        that returns the group feed or a ranked result page is a live-browser
        question, not a wiring one). Scope order is stable; `deferred` tails
        into the next round.
        """
        topics = {}
        for c in self.st.containers(enabled_only=True):
            q = str(c.get("url") or "").strip()
            if q:
                topics.setdefault(str(c.get("key") or q), []).append(q)
        return topics

    def _collect_browser(self):
        """The core's one browser session, or a `ReadUnavailable` that names
        the missing prerequisite.

        Collect never launches a browser of its own: it borrows the core's
        through the browser provider, which takes it from the process-wide
        `SessionRegistry` in `soc/core/browser_session.py` — the same registry
        the Writers use, so collect-then-drain is one Chromium on the writer's
        profile, refcounted, never a second identity. When that one session
        cannot be had (no logged-in profile, launch failed, the writer owns
        the singleton), the honest answer is `ReadUnavailable` naming the
        prerequisite (MERGE-PLAN §4.3 step 4 and §7's no-silent-fallback row):
        the round records it and no second browser is ever opened.
        """
        why = ("mode C needs the core browser: the shared BrowserSession of "
               f"the writer's profile ({getattr(self.account_plan, 'write_profile', '') or 'state/profiles/<identity>'}), "
               "started by this process through soc/core/browser_session.py "
               "(one interactive `@PROG@ login`) and held until the round "
               "ends")
        try:
            prov = self.readers.provider("browser")
            page = prov._page()
        except (ReadUnavailable, NeedsHuman, ProviderError) as e:
            raise ReadUnavailable(f"{why}: unavailable ({e})") from e
        ctx = getattr(prov, "context", None) or getattr(page, "context", None)
        if page is None or ctx is None:
            raise ReadUnavailable(f"{why}: the provider handed back no "
                                  "page or context to collect on")
        return ctx, page

    def _collect_phase(self):
        """One mode C collect pass, run by the pack that owns the crawler.

        Returns the round-output dict (raises on failure; `round` records).
        The engine, the DB path and the row accounting are the platform's:
        `packs.collect_phase` asks the pack in force to run its own read loop
        on the shared session, which is the direction the layering allows and
        the reason this file imports no `soc.platforms.*` module at all. What
        stays here is the engine's business: which containers to ask for, at
        most `COLLECT_MAX_TOPICS` of them per round, and what the round and
        `round_result` report. The pack is handed `self.collect_engine` (the
        offline seam) and `self.account_plan` (so the writer publishes this
        run's provenance — mode, identity, `collected_by`), and its kept /
        refused accounting comes back verbatim, refusals included, so a round
        that kept nothing says so instead of reporting peace.
        """
        started = time.time()
        topics = self._collect_targets()
        names = sorted(topics)
        chosen = names[:COLLECT_MAX_TOPICS]
        deferred = names[COLLECT_MAX_TOPICS:]
        out = _collect_record(mode=self.cfg.account_mode,
                              reader=self.cfg.read.get("feed", ""))
        out["topics"], out["deferred"] = chosen, deferred
        if not chosen:
            out["skipped"] = [{"why": "scope is empty: no container to "
                                      "collect — `@PROG@ scope add <url>`"}]
            return out
        ctx, page = self._collect_browser()
        res = packs.collect_phase({"ctx": ctx, "page": page,
                                   "topics": {k: topics[k] for k in chosen},
                                   "state_root": self.cfg.paths.state,
                                   "plan": self.account_plan,
                                   "started_at": started,
                                   "engine": self.collect_engine})
        if not isinstance(res, dict):
            # No silent substitute: the engine has no crawler of its own to
            # borrow, and inventing one is how "nothing to collect" becomes a
            # green round that collected nothing.
            raise ReadUnavailable(
                f"the {packs.active_id()!r} pack ships no collect phase, so "
                f"account_mode C has nothing to run: this platform has no "
                f"crawler to collect with — set [platform] account_mode back "
                f"to A, or use a pack that provides a collect phase")
        out["db"] = str(res.get("db") or "")
        out["out_dir"] = str(res.get("out_dir") or "")
        out["posts"] = int(res.get("posts") or 0)
        out["groups"] = int(res.get("groups") or 0)
        for key in ("rows_in", "rows_kept", "rows_rejected", "run_id"):
            out[key] = int(res.get(key) or 0)
        out["refusal_rate"] = float(res.get("refusal_rate") or 0.0)
        out["reason_counts"] = dict(res.get("reason_counts") or {})
        if deferred:
            out["stopped"] = "wall"   # topic cap hit: the rest wait for the
                                      # next round, drain is not starved
        out["duration_s"] = round(time.time() - started, 3)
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
              sleep_fn=time.sleep, should_stop=None, scout=True,
              briefing_on=True):
        """Same code path as `facebook step`, in a loop, holding the lock the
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
                                     json_out=json_lines,
                                     briefing_on=briefing_on)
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
    brief = out.get("briefing") or {}
    if brief.get("enabled") and brief.get("next_due_s") is not None:
        cands.append((max(0.0, float(brief["next_due_s"])),
                      "briefing refresh is due"))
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
    printer and `facebook step`'s exit code.

    Before ⑤ this decision lived inside `cmd_step` as a read of a nested field
    (`out["scout"]["stop_kind"] == "budget"` → return 5), which meant the number
    was invented by the entry point, the payload never said why the round had
    stopped, and a rename anywhere in `scout` would silently turn rc 5 into rc 0.
    Now the round reports the core's reason (`read_budget_spent`) and the dialect
    table decides what number that becomes for the voice in force — 5 for facebook, rc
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
    col = out.get("collect") or {}
    # A collect that raised is reported in the language the contract already
    # speaks: `provider_unavailable` is an existing reason (core rc 3, facebook
    # rc 1 plus a back-off hint — the same row the dialect table already maps
    # for a degraded read side), not a new exit code. The mode-A payload has
    # no `collect` key, so neither branch exists for it and its rc contract is
    # untouched; and because the parked and budget branches above ran first,
    # a round whose reads are spent still answers rc 5 exactly as before —
    # collect can only ever change the answer away from "success", never
    # away from a spent budget or an owed human.
    if col.get("error"):
        return result.transient(
            f"mode C collect did not run: {col['error']}"[:400],
            reason="provider_unavailable", backoff_hint_s=600.0,
            next_action=result.next_action(
                dialect.prog(), "doctor",
                why="the collect phase needed the core browser (or the "
                    "scraper engine) and did not get one"),
            data={"collect_error": col.get("error_kind") or "error",
                  "collect": _collect_summary(col)})
    if col:
        # the phase ran: put its bookkeeping in the same payload the printer
        # reads, so `facebook step --json` answers "what did collect keep?"
        # without re-opening scraper.db
        return result.ok(verb=verb, data={"collect": _collect_summary(col)})
    return result.ok(verb=verb)


def _collect_summary(col):
    """The `collect` phase, small enough to ride inside a result payload."""
    return {k: col.get(k) for k in
            ("mode", "reader", "db", "rows_in", "rows_kept", "rows_rejected",
             "reason_counts", "topics", "deferred", "stopped", "duration_s",
             "error", "error_kind")
            if col.get(k) not in (None, "", [], {})}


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
        c = out.get("collect") or {}
        if c:
            # one line, mode C only: "collect ran before the patrol and this
            # is what the writer kept/refused" is the first question a mode C
            # operator asks, and the DB path is the answer to "which file did
            # patrol just read"
            _say(f"collect: mode {c.get('mode') or '?'} "
                 f"(reader {c.get('reader') or '?'}) topics "
                 f"{len(c.get('topics') or [])}"
                 + (f", deferred {len(c.get('deferred') or [])}"
                    if c.get("deferred") else "")
                 + f", rows kept {c.get('rows_kept', 0)}"
                   f"/refused {c.get('rows_rejected', 0)}"
                 + f" in {float(c.get('duration_s') or 0):.1f}s"
                 + (f" [{c['skipped'][0]['why']}]"
                    if c.get("skipped") else "")
                 + (f", db {c['db']}" if c.get("db") else "")
                 + (f"; error {c['error']}" if c.get("error") else ""))
        b = out.get("briefing") or {}
        if b.get("refreshed") or b.get("errors"):
            _say(f"briefing: refreshed {', '.join(b['refreshed']) or 'none'}"
                  f", {b.get('new_items', 0)} new item(s)"
                  + (f"; errors {'; '.join(b['errors'])}"
                     if b.get("errors") else ""))
    d = out.get("drain") or {}
    if s.get("stopped"):
        # The number quoted here is the voice's, not the core's: a PTT caller
        # reading "exit 5" and branching on it would be branching on a code that
        # does not exist in its own contract, which is the mistake ⑤'s table
        # exists to prevent. facebook still hears "exit 5", which is what its docs and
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
