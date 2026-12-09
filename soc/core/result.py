"""One internal result language, so a platform can have its own exit dialect.

Until M0.2 ⑤ the core spoke `facebook`'s exit-code language directly: a verb
returned an int, `flow.R` carried an int, `die()` only ever knew about one,
and `docs/PLAN-v3.md` had to carry a dialect table (`core 3 -> facebook 1 with a
backoff hint`, `core 5 -> ptt 1 with next_action`) that nothing in the code
implemented. That arrangement fails in both directions at once: a second
platform cannot reuse the core's numbers because the numbers already mean
something Facebook-specific, and a caller cannot tell *why* a command stopped —
today "the argument was wrong", "the deployment is not set up", "the platform
refuses this text" and "another round holds the lock" are all rc 1 or rc 2,
which is exactly how an agent ends up retrying a human's problem forever, or
treating a typo as a signal that a person must be called.

So the core gets one language and the platforms keep their accents:

    core rc 0  fine                                  (reason: `done`)
    core rc 1  soft failure, change what you do      (30+ distinct reasons)
    core rc 2  a human has to decide or act          
    core rc 3  the network/site is degraded: back off and retry
    core rc 4  usage: bad argument, bad value, bad verb
    core rc 5  today's read budget is spent (sends unaffected)

A number is not enough, so every result also carries a **reason code** from a
closed table (`REASONS`). The table — not the call site — decides which rc a
reason produces, and a reason code that is not in the table is a fault raised
at the place it was written, not a payload that quietly defaults to rc 0. That
matters more than it sounds: `dialect.rc_for` refuses to invent a number for a
row it does not have, and a hole in a mapping table that defaults to 0 turns
"the tool could not do anything" into "the tool succeeded", which is the worst
failure mode an automated caller can be given.

Two shapes a result can carry are deliberately first-class, because both were
being hidden before:

* `human_job` — the command succeeded (rc 0) and something is *still* waiting
  for a person: a gate hold, a platform block, an idempotent `already answered`
  reply. In `facebook` these print at rc 0 because that is what a human typing at a
  terminal needs; in a cross-platform orchestrator they have to be visible
  without reading six different payload shapes, and `status` already keeps
  counters for them, so the result says it out loud too.
* `backoff_hint_s` / `retryable` — the only structured "come back later" data
  the system had was `RetryLater(delay_s)` inside the queue and a number buried
  in a provider's message string. The dialect table needs the number as a
  field: `ptt` turns core rc 3 into its own rc 3, `facebook` into rc 1 *plus*
  `backoff_hint_s`, and neither of them can do that by parsing prose.

Nothing here knows what a Facebook, a PTT board, or an argument is: reason
codes are named for the *shape* of the failure (`no_such_object`,
`usage_value`, `read_budget_spent`, `platform_refuses_text`), and the
vocabulary a platform uses for them lives in its own dialect.
"""

from dataclasses import dataclass, field

# The core's six answers. Names, not bare numbers, so a call site reads like
# what it means and a grep can find every place one is produced.
OK = 0
SOFT = 1        # do not proceed as planned; something about this object changed
HUMAN = 2       # a person has to decide, approve, log in, or agree to settings
TRANSIENT = 3   # degraded: back off and retry later
USAGE = 4       # the caller asked wrong: unknown verb, bad value, bad shape
BUDGET = 5      # today's reading allowance is gone; sending is unaffected

CORE_RCS = (OK, SOFT, HUMAN, TRANSIENT, USAGE, BUDGET)

# reason code -> (core rc, retryable, human_job). A closed vocabulary on
# purpose: `status`/`doctor`/digests can group by it, an agent can branch on it,
# and adding one means writing it down here where someone will read it, rather
# than inventing a private string at a call site that half the surfaces will
# then fail to recognise.
#
# `retryable` means "the same call may be worth making again with nothing
# changed by a human" — the honest answer for most of these is no, and the ones
# that are yes are mostly the network-shaped ones. `human_job` marks the rc 0
# cases where a person is still owed something; those are rc 0 because the
# command itself did its job, not because the thread is settled.
REASONS = {
    # success
    "done": (OK, False, False),
    "done_idempotent": (OK, False, False),        # `answer` on an answered order
    "done_needs_human": (OK, False, True),        # gate hold, nothing failed
    "done_blocked": (OK, False, True),            # platform refused; a human
    #                                              # still has the draft
    "done_listed": (OK, False, True),             # `pending`: a listing whose
    #                                              # whole point is that people
    #                                              # are owed something

    # soft: the object is not what the caller assumed, changing strategy helps
    "empty_result": (SOFT, False, False),
    "not_found": (SOFT, False, False),
    "object_moved": (SOFT, False, False),         # the board really changed
    "precondition": (SOFT, False, False),         # deployment not ready
    "deployment_broken": (SOFT, False, False),    # doctor/status found problems
    "lock_held": (SOFT, False, False),            # another round is running
    "platform_refuses_text": (SOFT, False, True),  # ④'s block: physics, but a
    #                                              # human may force it, so both
    #                                              # flags matter
    "send_layer_refused": (SOFT, False, True),
    "check_did_not_run": (SOFT, False, True),     # ④: a hold nobody tested
    "state_changed": (SOFT, False, False),        # scope went off mid-flight
    "already_answered_elsewhere": (SOFT, False, False),
    "pack_cannot_load": (SOFT, False, True),      # the platform itself is
    #                                              # unusable: an operator fixes
    #                                              # the settings, the agent
    #                                              # cannot answer this
    "interrupted": (SOFT, False, False),          # ctrl-C: nothing was decided

    # a person has to act
    "needs_human": (HUMAN, False, True),
    "needs_credentials": (HUMAN, False, True),
    "needs_2fa": (HUMAN, False, True),
    "needs_consent": (HUMAN, False, True),
    "needs_settings": (HUMAN, False, True),       # a guarded knob changed
    "soft_cap_reached": (HUMAN, False, True),     # cross-platform daily total
    "out_of_window_human": (HUMAN, False, True),  # window says "ask a human"
    "force_disabled": (HUMAN, False, True),       # allow_block_override=false
    "irreversible_action": (HUMAN, False, True),  # push/delete defaults to hold
    "out_of_scope": (HUMAN, False, True),

    # degraded: come back later, with the number the site gave us
    "rate_limited": (TRANSIENT, True, False),
    "network": (TRANSIENT, True, False),
    "server_error": (TRANSIENT, True, False),
    "selector_drift": (TRANSIENT, False, False),  # needs a re-probe, not a retry
    "provider_unavailable": (TRANSIENT, False, False),

    # the caller asked wrong
    "usage_verb": (USAGE, False, False),          # unknown verb / unknown action
    "usage_parse": (USAGE, False, False),         # argparse got there first: a
    #                                              # verb or flag that does not
    #                                              # exist, a missing positional
    "usage_value": (USAGE, False, False),         # value outside its choices
    "usage_argument": (USAGE, False, False),      # missing/extra argument
    "usage_flag": (USAGE, False, False),          # unknown or malformed flag
    "config_key_unknown": (USAGE, False, False),  # asked for a knob that does not
    # exist, on the command line: fix the ask, and the same ask fails identically
    # — which is rc 4 in a platform whose contract has a code for that.
    "config_type": (SOFT, False, False),          # a value WRITTEN in the config
    # file that fails its declared type or choices. Not a usage error: nobody is
    # asking anything with a command line, the deployment is misconfigured, and
    # re-typing the same command changes nothing. rc 1 in both contracts, because
    # "go fix the file" is the instruction, and a caller that retried this the way
    # it retries a rate limit would be retrying a person's job forever.
    #
    # The pair is the distinction ⑤ exists to make: facebook has one number (1) for
    # both, so the difference was invisible to a caller; a second platform has two
    # codes, and mapping them both to facebook's habit would make its caller retry a
    # configuration fault and give up on a typo indistinguishably.

    # today's allowance
    "read_budget_spent": (BUDGET, False, False),
}

# The reasons whose core answer is "a human owes this thread a decision", used
# by `status` and by any caller that asks "is anything waiting?" without
# wanting to know which verb listed it.
HUMAN_REASONS = frozenset(r for r, v in REASONS.items() if v[2])


class Fault(Exception):
    """A failure that already knows its place in the core's language.

    Deep code (guards, registries, providers) can stop guessing exit codes and
    raise one of these instead: `cli.main` turns it into the right number for
    whichever dialect the deployment speaks, so a precondition failure stops
    being one of the two rc numbers the old `die()` knew about.
    """

    def __init__(self, reason, message="", rc=None, *, retryable=None,
                 human_job=None, next_action=None, backoff_hint_s=None,
                 data=None, warnings=None):
        self.result = build(reason, message, rc=rc, retryable=retryable,
                            human_job=human_job, next_action=next_action,
                            backoff_hint_s=backoff_hint_s, data=data,
                            warnings=warnings)
        super().__init__(message or reason)


class Usage(Fault):
    """The caller asked wrong: unknown verb, unknown action, value out of
    range. `facebook` has always exited 1 for this (and its own PROTOCOL says so);
    a dialect whose language has a usage code uses it instead. rc 2 is
    deliberately not allowed to come from here — that number means "a human
    must decide", and a typo cannot summon one."""

    def __init__(self, message="", *, reason="usage_value", **kw):
        super().__init__(reason, message, **kw)


@dataclass
class CoreResult:
    """What a verb actually answered — before any platform's accent is applied."""
    rc: int = OK
    reason: str = "done"
    msg: str = ""
    data: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    next_action: dict = field(default_factory=dict)
    backoff_hint_s: float = None
    retryable: bool = False
    human_job: bool = False
    verb: str = ""

    def __post_init__(self):
        if self.data is None:
            self.data = {}
        if self.reason not in REASONS:
            # Not "default to rc 0 and hope": an unregistered reason means some
            # code invented a private vocabulary that nothing else can decode,
            # and the surfaces that group by reason would render it as blank.
            raise KeyError(f"unknown reason code {self.reason!r}; add it to "
                           f"result.REASONS (it is the table that decides "
                           f"which core rc a failure gets)")
        want = REASONS[self.reason][0]
        if self.rc not in CORE_RCS:
            raise ValueError(f"core rc {self.rc!r} is not one of {CORE_RCS}")
        if self.rc != want:
            raise ValueError(
                f"reason {self.reason!r} belongs to core rc {want}, not "
                f"{self.rc}: the table decides, a call site does not get to "
                f"pick a number for a reason it reuses")
        self.retryable = (REASONS[self.reason][1] if self.retryable is None
                          else bool(self.retryable))
        self.human_job = (REASONS[self.reason][2] if self.human_job is None
                          else bool(self.human_job))

    @property
    def ok(self) -> bool:
        # `ok` is derived, never stored: the 31 `R(True, ...)`/`R(False, ...)`
        # call sites used to be able to disagree with their own rc, and did
        # (an `rc 2` marked ok=True is the sort of thing a dashboard renders as
        # a green light). rc says everything a reason already implies.
        return self.rc == OK

    def human_waiting(self) -> bool:
        """True when a person owes this something — whether or not rc says so."""
        return bool(self.human_job)

    def add_warning(self, text):
        self.warnings.append(text)
        return self


def build(reason, message="", *, rc=None, retryable=None, human_job=None,
          next_action=None, backoff_hint_s=None, data=None, warnings=None,
          verb=""):
    """The one constructor: reason first, so the number cannot wander."""
    if reason not in REASONS:
        # Checked here rather than left to the dict subscript: a typo'd reason is
        # written by a human in a call site, and a bare KeyError naming only the
        # word would send them to the traceback instead of to the vocabulary
        # that has to contain it.
        raise KeyError(f"unknown reason code {reason!r}: result.REASONS is the "
                       f"closed vocabulary ({len(REASONS)} entries). Add it "
                       f"there with its core rc and its retry/human flags "
                       f"rather than inventing a word at the call site, or the "
                       f"surfaces that group by reason and the dialect table "
                       f"stop describing the same event")
    core_rc, _retry_default, _human_default = REASONS[reason]
    return CoreResult(rc=core_rc if rc is None else rc,
                      reason=reason, msg=message or "",
                      data=dict(data or {}),
                      warnings=list(warnings or []),
                      next_action=dict(next_action or {}),
                      backoff_hint_s=backoff_hint_s,
                      retryable=(None if retryable is None else bool(retryable)),
                      human_job=(None if human_job is None
                                 else bool(human_job)),
                      verb=verb or "")


def next_action(verb, *args, why=""):
    """A next action as data, not as a sentence an agent has to re-parse.

    facebook's payloads already carry pseudo-next-actions as prose
    (`facebook no 7 --reason "..."` sitting in a `retry` field), which works only
    for a reader that wants to string-match it back apart. The dialect layer
    renders this into whichever shape its voice promised: a paste-able line
    for facebook, an object for PTT's envelope, both fields for the neutral voice.
    """
    return {"verb": verb, "args": [str(a) for a in args], "why": why or ""}


# ----------------------------------------------------------------- bridges
def from_flow(obj, *, verb="", reason=""):
    """Adapt the older verb result (`flow.R`: ok/rc/msg/data) into the core's
    language.

    Deliberately duck-typed instead of importing `flow`: `flow` imports this
    module, so an import back would turn a tidy layering into a cycle, and
    because the bridge wants to keep working for any other object with the same
    four fields (M1's pack verbs, M4's skeleton). rc 0/1/2 on the old scale map
    to 0/1/2 here only because facebook's numbers for those three were already the
    core's: rc 1 covered both "wrong argument" and "deployment not ready", and
    this is where the two get separated — a caller may pass the reason, and
    without one the older, broader reading is kept and *said* (reason
    `precondition`), rather than silently pretending to be more precise than it
    is.
    """
    if isinstance(obj, CoreResult):
        return obj if not verb or obj.verb == verb else _with_verb(obj, verb)
    if isinstance(obj, Fault):
        res = obj.result
        return _with_verb(res, verb) if verb else res
    rc = int(getattr(obj, "rc", 0) or 0)
    data = dict(getattr(obj, "data", None) or {})
    ok = bool(getattr(obj, "ok", rc == 0))
    reason = (getattr(obj, "reason", "") or "").strip()
    if rc == 0 and ok and not reason:
        reason = "done"
    if rc in (0, 1, 2) and not reason:
        reason = {0: "done", 1: "precondition", 2: "needs_human"}[rc]
    if not reason:
        # An rc outside the old three is somebody's dialect number, not a core
        # one; keeping it would let a platform's accent leak into the core's
        # language in exactly the way ⑤ exists to stop.
        raise ValueError(f"cannot classify rc {rc} from a verb result without "
                         f"a reason code (give one, or return a CoreResult)")
    # A payload that says a human is owed something outranks the table's
    # default, because the table cannot see the payload: `needs_human` in data
    # is how the older verbs already told the truth about themselves.
    human_job = True if data.get("needs_human") else None
    return build(reason, getattr(obj, "msg", "") or "",
                 data=data, verb=verb,
                 next_action=dict(data.get("next_action") or {}),
                 warnings=list(data.get("warnings") or []),
                 backoff_hint_s=data.get("backoff_hint_s"),
                 human_job=human_job)


def normalize(out, *, verb="", reason=""):
    """Whatever a verb returned (`int` | `flow.R`-like | `CoreResult` | None).

    A bare int is still how 30 verbs report today, so this is the seam that
    lets ⑤ land verb by verb instead of all at once. An int is read as facebook's
    language — the only exit language the core has ever had — and translated to
    the matching core rc with the broadest honest reason, which the neutral
    voice then reports as `precondition`/`usage_verb`/`needs_human` rather than
    dressing it up as precision the verb never had.
    """
    if out is None:
        return build("done", verb=verb)
    if isinstance(out, CoreResult):
        return _with_verb(out, verb) if verb else out
    if isinstance(out, Fault):
        res = out.result
        return _with_verb(res, verb) if verb else res
    if hasattr(out, "rc") and hasattr(out, "msg"):
        return from_flow(out, verb=verb, reason=reason)
    rc = int(out or 0)
    if rc == 0:
        return build("done", verb=verb)
    if rc == 1:
        return build("precondition", verb=verb)
    if rc == 2:
        return build("needs_human", verb=verb)
    if rc == 5:
        return build("read_budget_spent", verb=verb)
    if rc in (3, 4):
        # 3/4 are not facebook numbers; if a verb starts returning them it has
        # already made the core's reading itself, so honour it.
        return build("network" if rc == 3 else "usage_verb", verb=verb, rc=rc)
    raise ValueError(f"unclassifiable exit code {rc!r} from verb {verb!r}")


def _with_verb(res, verb):
    if not res.verb:
        res.verb = verb
    return res


# ---------------------------------------------------------------- shortcuts
def ok(msg="", *, data=None, reason="done", next_action=None, verb="",
       warnings=None, human_job=None):
    """Success, including the success that still owes a person something."""
    return build(reason, msg, data=data, next_action=next_action, verb=verb,
                 warnings=warnings, human_job=human_job)


def soft(reason, msg="", **kw):
    """A failure the caller can act on, with the reason named first.

    The asymmetry with `ok()` is deliberate: a soft failure is never meaningful
    without saying *which* soft failure it is (rc 1 covers a wrong argument, a
    deployment that is not set up, and a lock held by another round, and those
    three want different responses), while success has a default answer. So the
    reason is the first positional argument here and cannot be left out; the
    message can.
    """
    return build(reason, msg, **kw)


def needs_human(msg="", *, reason="needs_human", **kw):
    return build(reason, msg, **kw)


def usage(msg="", *, reason="usage_value", **kw):
    return build(reason, msg, **kw)


def transient(msg="", *, backoff_hint_s=None, reason="network", **kw):
    return build(reason, msg, backoff_hint_s=backoff_hint_s, **kw)


def budget_spent(msg="", *, backoff_hint_s=None, **kw):
    return build("read_budget_spent", msg, backoff_hint_s=backoff_hint_s, **kw)
