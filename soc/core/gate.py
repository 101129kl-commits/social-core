"""The staged send gate: 分級自動 (tier) vs 待批 (hold).

Every draft is graded once, at draft time:
  tier -> straight into the single queue + an after-the-fact notice
  hold -> stays pending until a human approves through the agent
Built-in hold reasons (each overridable by a [[rule]] with gate="tier"):
  draft longer than max_auto_len (long AI essays are the bot tell),
  sensitive word hit, author is a confirmed notable/public person,
  author on watch, first-seen author (do not auto-talk to a stranger on
  first contact), container flagged risk=high.
A matching [[rule]] short-circuits the defaults, and the hit is recorded
(rule_hit travels on the draft) — never a silent override.
"""

from dataclasses import dataclass, field
from time import time

from . import notables, rules
from .util import parse_ts


@dataclass
class GateResult:
    gate: str = "tier"                # tier | hold
    reasons: list = field(default_factory=list)
    rule_hit: str = ""
    notify_required: bool = False
    sensitive_hits: list = field(default_factory=list)
    notable_status: str = ""


def build_ctx(st, cfg, event, draft_text, container, notable_status=None,
              read_budget_left=None, now=None):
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
    return rules.Ctx(
        event=event, draft_text=draft_text or "", container=container,
        notable_status=notable_status, sensitive_hits=hits,
        first_seen_author=first_seen, words=words,
        read_budget_left=int(read_budget_left),
        reply_window_h=float(cfg.gate.get("reply_window_h", 48.0) or 48.0),
        max_auto_len=int(cfg.gate["max_auto_len"]))


def evaluate(st, cfg, event, draft_text, container, notable_status=None,
             read_budget_left=None):
    ctx = build_ctx(st, cfg, event, draft_text, container, notable_status,
                    read_budget_left)
    rule_name, then = rules.evaluate(cfg.rules, ctx)
    g = cfg.gate
    reasons, notify = [], bool(then.get("notify"))
    if ctx.sensitive_hits:
        notify = True
    if rule_name and "gate" in then:
        if then["gate"] == "hold":
            reasons.append(f"rule:{rule_name}")
        return GateResult(
            gate="hold" if then["gate"] == "hold" else "tier",
            reasons=reasons, rule_hit=rule_name,
            notify_required=notify or bool(ctx.sensitive_hits),
            sensitive_hits=ctx.sensitive_hits,
            notable_status=ctx.notable_status)
    if len(draft_text or "") > int(g["max_auto_len"]):
        reasons.append(f"draft_len {len(draft_text or '')} > "
                       f"max_auto_len {g['max_auto_len']}")
    if ctx.sensitive_hits:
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
    return GateResult(gate="hold" if reasons else "tier", reasons=reasons,
                      rule_hit=rule_name, notify_required=notify,
                      sensitive_hits=ctx.sensitive_hits,
                      notable_status=ctx.notable_status)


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
