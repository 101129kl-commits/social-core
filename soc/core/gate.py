"""The staged send gate: 分級自動 (tier) / 待批 (hold) / 擋下 (block).

Three tiers, because "may this go out?" has three genuinely different answers,
and the old two-answer version had to make one word mean two things:

    tier   we send it, and tell you afterwards. The single queue + the pacer
           decide when; nobody is waiting.
    hold   an operator's brake. A human decides, through the agent. `[[rule]]`
           with `gate = "tier"` may cancel it — that is the whole point of the
           rules engine, and those semantics are unchanged.
    block  the platform's physics. The site will refuse this text as written, so
           sending it is not "risky", it is a thrown-away attempt plus a mark
           against the account. A rule cannot cancel it, because a rule is an
           operator's preference and physics is not. A human can still force one
           send with a logged reason (`ok <id> --force`), and a deployment that
           does not even trust its own humans sets `[gate] allow_block_override =
           false`.

facebook's built-in holds — a draft longer than `[gate] max_auto_len` (long AI essays
are the bot tell), a sensitive-word hit, a confirmed notable author, an author on
watch, a first-seen author (do not auto-talk to a stranger on first contact), a
container flagged risk=high — stay core, and stay cancellable by a rule. That is
what they always were.

`block` may only come from a **pack** (M0.2 ④). The core cannot name a platform's
hard rules: PTT's 42-Big5-byte push limit and a board's required `[類別]` prefix
live in the PTT pack, which is the only thing that knows them. Before this tier
existed, that knowledge had nowhere to be written down, so it leaked into the one
place that was free: an over-broad sensitive-word list, an agent that had been
told in prose to count bytes by eye, and a `needs_human` pile whose reasons were
phrased as moods ("topic 高風險", "已讀 66+ 比例異常"). The incident that made the
distinction concrete is recorded in ptt-skill's own ledger: 2026-08-02, twelve
pushes accepted at preview and rejected on submit with `code 4`, one of which had
already been counted in that day's budget — and at 23:47:51 an edit that deleted
the old text before adding the new one left the user with neither version. The
agent had run the arithmetic, seen the result, and pushed anyway; nothing in the
system knew that 42 bytes belonged to a push, or that an accepted send and a
successful send are different claims.

Which is the honest way to read a refusal. **A block is the cheapest write this
system can make** — one SQLite write, versus a browser start, an upload, a
read-back and a real attempt against a live account that has been pushing a board
for three weeks. A refusal is not the failure mode; the failure mode is a silent
one, and every reason here is stored on the draft, printed by `pending`, quoted
by `trace`, and mirrored into the log.

One more property worth defending: `block` never discards anything. It stops a
draft, and after `--force` exactly one draft. The event stays and can be answered
again with new text, so no stranger's post is ever lost to a rule — which is the
one thing facebook's gate has always been right about, and the reason the pipeline
refusal path already returned "an answer with rc 2" rather than silence (M0's
`pipeline_reject`, same shape, same rc).
"""

from dataclasses import dataclass, field
from time import time

from . import atoms, campaign, notables, rules
from .util import parse_ts

BLOCK_PREFIX = "block:"


@dataclass
class GateResult:
    gate: str = "tier"                # tier | hold | block
    reasons: list = field(default_factory=list)
    rule_hit: str = ""
    notify_required: bool = False
    sensitive_hits: list = field(default_factory=list)
    notable_status: str = ""
    # which atoms said "the site will refuse this", e.g.
    # ["ptt.big5_over_limit", "ptt.missing_class_prefix"]. Kept beside the
    # reasons rather than buried in them because an agent needs to know which
    # check stopped it in order to fix the text, and because `trace d<id>` shows
    # this list to a human who is wondering whether to force.
    block_atoms: list = field(default_factory=list)


def build_ctx(st, cfg, event, draft_text, container, notable_status=None,
              read_budget_left=None, now=None, action_kind=None):
    event = dict(event or {})
    if notable_status is None:
        notable_status, _row = notables.check(
            st, event.get("author") or "", event.get("author_url") or "")
    words = cfg.read_words()
    hits = rules.sensitive_hits(words, event, draft_text)
    first_seen = True
    if event.get("id"):
        first_seen = not st.author_seen_before(event.get("author") or "",
                                               event["id"])
    if read_budget_left is None:
        read_budget_left = st.kv_int("read_budget_left", 10 ** 9)
    # M7.4: the campaign facts the two core campaign atoms read, resolved once
    # here so an atom never opens a file of its own — one implementation lives
    # in campaign.py, and the gate's reasons quote the same answer. A named
    # problem (missing or unreadable definition/journal) rides in as
    # `atom_unavailable`, so "nothing matched" and "nothing could be checked"
    # stay different sentences downstream.
    camp = campaign.gate_context(cfg, draft_text)
    extra = {"cfg": cfg, "campaign": camp}
    if camp.get("unavailable"):
        extra["atom_unavailable"] = list(camp["unavailable"])
    return rules.Ctx(
        event=event, draft_text=draft_text or "", container=container,
        notable_status=notable_status, sensitive_hits=hits,
        first_seen_author=first_seen, words=words,
        read_budget_left=int(read_budget_left),
        reply_window_h=float(cfg.gate.get("reply_window_h", 48.0) or 48.0),
        max_auto_len=int(cfg.gate["max_auto_len"]),
        # `cfg` travels in extra so `atoms.described()` can say which holds a knob
        # has switched off, and a pack atom never has to reach outside the ctx.
        extra=extra,
        # a platform's text limit belongs to the act (a push, a comment), not to
        # the stranger's post, so the gate says which act this draft would become
        # (M0.2 ④). "" = undecided, which is what a pack's `default` limit is for.
        action_kind=str(action_kind or ""))


def apply_platform(ctx, res, cfg, unsure=(), rule_name=""):
    """Ask the active platform about this text, and let its answer change the
    tier — but only upward, never downward.

    Shared by both of `evaluate`'s exit paths on purpose: the old short-circuit
    returned before anything else ran, which is exactly how a rule that said
    `gate = "tier"` would have walked a text past a platform rule that had already
    judged it. A rule may cancel an operator's brake; it may not cancel the site's
    refusal. The only reason it ever could is that the refusal had nowhere to live.
    """
    holds, blocks, cant_answer = atoms.pack_findings(ctx)
    for aid, why in holds:
        res.reasons.append(f"{aid}: {why}")
    cant_answer = list(cant_answer) + list(unsure or [])
    for note in cant_answer:
        # an atom that could not answer is not a pass. A check that silently
        # stopped being able to run — this Python losing the codec a byte limit is
        # written in, an atom crashing on one oddball text, or a rule condition the
        # engine had to skip — is the most dangerous kind of green, so it becomes
        # something a human sees instead of a verdict nobody tested.
        res.reasons.append(f"check could not run — {note}")
    if blocks:
        res.block_atoms = [b["atom"] for b in blocks]
        res.reasons += [f"{BLOCK_PREFIX}{b['atom']}: {b['fix']}" for b in blocks]
        if rule_name and res.gate == "tier":
            # A rule tried to wave this through and physics said no, and that has
            # to be visible in the reasons and in `trace d<id>` — not merely
            # implied by the tier coming out different from what the rule asked
            # for. The whole point of storing `rule_hit` is that an override nobody
            # can see is an override nobody chose; here the override is one an
            # operator wrote on purpose and the platform outvoted, which is the
            # single most important thing about this code path to say out loud.
            res.reasons.insert(0, f"[[rule]] {rule_name} asked for tier; the "
                                  f"platform refuses this text as written, and a "
                                  f"rule cannot cancel that")
        res.gate = "block"
    elif res.gate != "hold" and (holds or cant_answer):
        res.gate = "hold"
    if res.gate == "block" or (res.gate == "hold" and res.reasons):
        res.notify_required = True
    return res


def evaluate(st, cfg, event, draft_text, container, notable_status=None,
             read_budget_left=None, action_kind=None):
    ctx = build_ctx(st, cfg, event, draft_text, container, notable_status,
                    read_budget_left, action_kind=action_kind)
    rule_name, then = rules.evaluate(cfg.rules, ctx)
    # A rule condition that could not be tested — this Python lacks the codec a
    # platform's byte limit is written in, or a pack atom crashed on this
    # particular text — is not a pass. The rule engine already read it
    # conservatively (no match, so the operator's holds stay in force); the gate
    # reads it the same way, and both say so out loud, because "nothing matched"
    # and "nothing could be checked" look identical from where `pending` sits.
    unsure = list(ctx.extra.get("atom_unavailable") or [])
    g = cfg.gate
    # Sensitive-word review is OFF by default (gate.hold_sensitive_words):
    # hits are still computed and reported on the result, but they neither
    # hold the draft nor force a notification unless the operator turns
    # the knob on — an explicit [[rule]] on sensitive_word still holds.
    sens_hold = bool(g.get("hold_sensitive_words", False))
    reasons, notify = [], bool(then.get("notify"))
    if ctx.sensitive_hits and sens_hold:
        notify = True
    if rule_name and "gate" in then:
        if then["gate"] == "hold":
            reasons.append(f"rule:{rule_name}")
        return apply_platform(ctx, GateResult(
            gate="hold" if then["gate"] == "hold" else "tier",
            reasons=reasons, rule_hit=rule_name,
            notify_required=notify or (bool(ctx.sensitive_hits)
                                       and sens_hold),
            sensitive_hits=ctx.sensitive_hits,
            notable_status=ctx.notable_status), cfg, unsure, rule_name)
    if len(draft_text or "") > int(g["max_auto_len"]):
        reasons.append(f"draft_len {len(draft_text or '')} > "
                       f"max_auto_len {g['max_auto_len']}")
    if ctx.sensitive_hits and sens_hold:
        reasons.append("sensitive_words: " + ",".join(ctx.sensitive_hits))
    stt = ctx.notable_status
    if stt in notables.CONFIRMED:
        if g.get("hold_notable_author", True):
            reasons.append(f"author is {stt} (confirmed) — a human should send "
                           f"this one")
    elif stt == "watch":
        if g.get("hold_watch_author", True):
            reasons.append("author on watch list (unverified)")
    if ctx.first_seen_author and g.get("hold_first_seen_author", True):
        reasons.append("first-seen author (first contact)")
    if (container or {}).get("risk") == "high" and \
            str(g.get("hold_container_risk", "high")).lower() == "high":
        reasons.append("container risk=high")
    # M7.4: the campaign's own red lines, held where the operator's other
    # brakes are held — a `[[rule]]` with `gate = "tier"` may cancel them,
    # and the reason names the word or the journal row, so `trace d<id>`
    # shows which atom pressed (PLAN-army §4 M7.4 acceptance).
    camp = ctx.extra.get("campaign") or {}
    red_hits = camp.get("redline_hits") or []
    if red_hits:
        reasons.append("campaign.redline: draft hit red-line word "
                       + "、".join(red_hits) + " (jurisdiction "
                       + str(camp.get("jurisdiction") or "undeclared") + ")")
    near = camp.get("near_trade")
    if near:
        reasons.append("campaign.near_trade: "
                       + campaign.near_trade_reason(near))
    return apply_platform(ctx, GateResult(
        gate="hold" if reasons else "tier", reasons=reasons,
        rule_hit=rule_name, notify_required=notify,
        sensitive_hits=ctx.sensitive_hits,
        notable_status=ctx.notable_status), cfg, unsure, rule_name)


def is_blocked(reasons):
    """Is any of these reasons a platform refusing the text as written? Tolerates
    the joined string, because the reasons travel through a TEXT column."""
    if isinstance(reasons, str):
        reasons = [reasons]
    return any(BLOCK_PREFIX in str(r) for r in reasons or [])


def blocked_atoms(reasons):
    """Which atoms did it — so `trace d<id>` and `pending` can name the check
    rather than make a human read a sentence."""
    if isinstance(reasons, str):
        reasons = [reasons]
    out = []
    for r in reasons or []:
        r = str(r)
        if BLOCK_PREFIX in r:
            head = r.split(BLOCK_PREFIX, 1)[1].split(":", 1)[0].strip()
            if head:
                out.append(head)
    return out


def blocked_fixes(reasons):
    """The "so what do I do" half of a block: the fixes, in order, one line each.
    Printed to the human in `pending`, handed to the agent as rc 2 output, and
    mirrored into the event log — because "the site refused it" is only useful if
    whoever has to fix it is told what the site wanted instead."""
    if isinstance(reasons, str):
        reasons = [reasons]
    out = []
    for r in reasons or []:
        r = str(r)
        if BLOCK_PREFIX in r:
            out.append(r.split(BLOCK_PREFIX, 1)[1].split(": ", 1)[-1].strip())
    return out


def platform_findings(st, cfg, event, draft_text, container, action_kind=""):
    """Ask the platform about a text an operator has just written or edited.
    `approve()` uses this — it is the same question the gate asked at draft time,
    asked again of the text that is actually about to leave.

    Deliberately not `evaluate()`: a human who has decided to approve does not
    need the operator's holds re-litigated at them (that is what "ok" means), and
    re-running them would turn an explicit decision into an argument. The one
    question still worth asking is whether the site will refuse the text, because
    that answer costs a real attempt against a live account — and a human `--edit`
    can reintroduce a byte-count violation exactly as easily as it can
    reintroduce a pipeline blocker, one edit away from the same incident.

    -> (blocks, could_not_answer)
    """
    ctx = build_ctx(st, cfg, event, draft_text, container,
                    action_kind=action_kind)
    _holds, blocks, cant = atoms.pack_findings(ctx)
    return blocks, cant


def verdict_override(cfg, ctx, verdict):
    """Policy may outvote the agent's verdict (it must not do it silently).
    -> (verdict, policy_hit). A confirmed notable never gets an auto reply."""
    rule_name, then = rules.evaluate(cfg.rules, ctx)
    forced = str(then.get("verdict") or "")
    if forced and forced != verdict:
        return forced, f"rule:{rule_name}:verdict={forced}"
    if notables.is_confirmed(ctx.notable_status) and \
            verdict in ("ai_auto", "ai_notify"):
        return "manual", "policy:notable_author->manual"
    return verdict, ""
