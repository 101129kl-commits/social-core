"""The work-order protocol — everything the outside brain does, in one
`answer`, and what the tool then does with the answer.

Order kinds (state.work_orders; one open order per (kind, event)):
  triage    read the situation, choose verdict ai_auto | ai_notify | manual
            | skip, and optionally hand back a notables verdict in the same
            answer (that is how AI_3's research folded in: no separate
            six-flag `notable upsert --event-id` ritual)
  gen       write the comment (persona prompt is carried in the payload)
  notables  look a person up (research request; usually folded into triage)
  risk      react to a risk finding
  wind      read the stock-topic heat board (soc/core/wind.py): the tool's
            counts of discussion per declared symbol; the answer is the
            brain's judgement, recorded and nothing else — like risk, it is
            a global ticket (event_id NULL, one open, refreshed per scan)

Answers close implicitly: doing the right thing closes the order, a refused
gen answer reopens it with a softer frame (refusals.LADDER), and a rejected
draft reopens the gen order with a rewrite hint. There is no claim step:
the lock in soc.core.lock already guarantees one round at a time.
"""

import json
import time
from dataclasses import dataclass, field

from . import (briefing as briefing_mod, gate as gate_mod, humanize,
               notables, notify, persona,
               refusals)
from .providers.base import NeedsHuman, Target
from .util import norm_name, trunc

ORDER_KINDS = ("triage", "gen", "notables", "risk", "wind")
VERDICTS = ("ai_auto", "ai_notify", "manual", "skip")
NOTABLE_STATUSES = ("notable", "public_person", "watch", "verified_normal")


@dataclass
class R:
    """A verb result: rc follows the documented exit-code language
    (0 ok, 1 configuration/precondition, 2 needs_human)."""
    ok: bool = True
    rc: int = 0
    msg: str = ""
    data: dict = field(default_factory=dict)


# ------------------------------------------------------------------ mirror
def mirror(cfg, event, **fields):
    """Append one line to state/work.jsonl: the machine-readable work
    stream a supervising agent (or a dashboard) can tail. Append-only,
    unknown-field-tolerant, epoch seconds."""
    row = {"event": event, "ts": time.time()}
    row.update(fields)
    try:
        with open(cfg.paths.work_log, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass
    return row


# ----------------------------------------------------------------- payloads
def triage_payload(st, cfg, event, container=None, order=None):
    status, _row = notables.check(st, event.get("author") or "",
                                  event.get("author_url") or "")
    p = {
        "reason": event.get("kind") or "",
        "event_id": event.get("id"),
        "kind": event.get("kind") or "",
        "author": event.get("author") or "",
        "person_url": event.get("author_url") or "",
        "excerpt": (event.get("text") or "")[:160],
        "url": event.get("url") or "",
        "external_id": event.get("external_id") or "",
        "container_id": event.get("container_id"),
        "container": (container or {}).get("key") or "",
        "container_kind": (container or {}).get("kind") or "",
        "container_risk": (container or {}).get("risk") or "normal",
        "container_topic": (container or {}).get("topic") or "",
        "container_tags": (container or {}).get("tags") or [],
        "respond_to": event.get("respond_to") or "",
        "age_h": round((time.time() - float(event.get("ts") or
                                           time.time())) / 3600, 1),
        "notable_status": status,
        "notable_category": (_row or {}).get("category") or "",
        "proposal_note": "你只是提案，決定的人是使用者；猜錯不會"
                         "發送任何東西，請照你的判斷給 verdict。",
        "hint": "",
    }
    if p["notable_status"] == "unknown" and \
            gate_mod.rules.sensitive_hits(cfg.read_words(), event, ""):
        p["hint"] = ("sensitive topic and an unknown author: research the "
                     "person first (@PROG@ x-probe / read.profile + your own "
                     "web search), then answer with --notable-status")
    elif p["notable_status"] in notables.CONFIRMED:
        p["hint"] = ("author is a confirmed notable: verdict manual "
                     "(policy forces it)")
    if order:
        p["order_id"] = order.get("id")
        p["attempt"] = order.get("attempt") or 1
    return p


def gen_payload(st, cfg, event, container=None, order=None,
                notable_status=""):
    pid, pdata, problems = persona.active_persona(cfg, st)
    ev = dict(event or {})
    brief_text, brief_items = briefing_mod.for_prompt(cfg, st)
    p = {
        "order_id": (order or {}).get("id"),
        "event_id": ev.get("id"),
        "verdict": (order or {}).get("payload", {}).get("verdict")
        or ev.get("decision") or "",
        "attempt": (order or {}).get("attempt") or 1,
        "style_hint": (order or {}).get("style_hint") or "",
        "notable_status": notable_status or
        (order or {}).get("payload", {}).get("notable_status") or "",
        "persona": pid,
        "persona_problems": problems,
        "persona_brief": persona.brief(pdata) if pdata else "",
        "event": {"id": ev.get("id"), "kind": ev.get("kind"),
                  "author": ev.get("author"), "text": (ev.get("text")
                                                       or "")[:400],
                  "url": ev.get("url"), "external_id": ev.get("external_id"),
                  "respond_to": ev.get("respond_to")},
        "container": (container or {}).get("key") or "",
        "container_topic": (container or {}).get("topic") or "",
        "container_tags": (container or {}).get("tags") or [],
        "target": {"url": ev.get("url") or "",
                   "external_id": ev.get("external_id") or "",
                   "container": (container or {}).get("key") or "",
                   "marker": " ".join((ev.get("text") or "").split())[:40]},
        "output_contract": ("reply with ONLY the comment text: no quotes, "
                            "no explanation, no markdown, no preamble"),
        "max_chars": int(cfg.gate["max_draft_len"]),
        # Background is carried in the payload for the operator too, not only
        # inside the prompt: `tasks --json` is how an outside agent reads the
        # job, and a fact the prompt used but the payload hid is a fact nobody
        # can audit afterwards.
        "briefing": brief_text,
        "briefing_items": [{"source": i["source"],
                            "title": briefing_mod.no_urls(i["title"]),
                            "age_h": i["age_h"]} for i in brief_items],
        "prompt": "",
    }
    if pdata:
        p["prompt"] = persona.render_gen_prompt(
            pdata, ev, container, notable_status=p.get("notable_status") or
            "unknown",
            style_prompt=humanize.style_prompt(cfg, cfg.identity),
            attempt=int(p["attempt"] or 1), style_hint=p["style_hint"],
            briefing=brief_text)
    else:
        p["prompt"] = "no active persona — run `@PROG@ persona use <preset>`"
    return p


def order_payload(st, cfg, order):
    """Payload as the agent sees it right now (prompt regenerated live, so
    a persona/goal change is picked up without reopening the order)."""
    kind = order.get("kind")
    payload = dict(order.get("payload") or {})
    event = st.event(order.get("event_id") or 0) or {}
    container = st.container(event.get("container_id")) if event else None
    if kind == "triage":
        payload.update(triage_payload(st, cfg, event, container, order))
    elif kind == "gen":
        payload.update(gen_payload(st, cfg, event, container, order,
                                   payload.get("notable_status") or ""))
    elif kind == "notables":
        payload.setdefault("author", event.get("author") or "")
        payload.setdefault("person_url", event.get("author_url") or "")
        payload.setdefault("read_profile_binding", cfg.read_provider("profile"))
        payload.setdefault("answer_with", "--notable-status --evidence")
    elif kind == "risk":
        payload.setdefault("findings", [])
        payload.setdefault("answer_with", "--reason (what you did about it)")
    elif kind == "wind":
        # the payload IS the board: wind.py assembled the counts at scan
        # time and stored them here, so a re-read stays audit-stable (the
        # next scan refreshes it, nothing else does)
        payload.setdefault("symbols", [])
    payload["order_id"] = order.get("id")
    payload["attempt"] = order.get("attempt") or 1
    payload["status"] = order.get("status")
    # a triage payload's own "kind" is the EVENT's kind (post/comment/...), so
    # the job's kind travels under its own name — conflating them made every
    # task line print a raw dict.
    payload["order_kind"] = kind
    payload.setdefault("answer_with", _answer_with(kind))
    return payload


def _answer_with(kind):
    """What the agent is expected to do with this job, in one field."""
    return {"triage": "--verdict (required: a verdict without --reason is "
                      "rejected)",
            "gen": '--text "the comment"',   # noqa: Q000
            "notables": "--notable-status + --evidence",
            "risk": "--reason (what you did about it)",
            "wind": '--reason (your read of the counts; the core does '
                    "nothing either way)"}.get(kind, "")


def tasks(st, cfg, kind=None, limit=20):
    out = []
    for order in st.orders(kind=kind, status="open", limit=limit):
        out.append(order_payload(st, cfg, order))
    return out


def order_line(p, prompt=True):
    """Human-shaped rendering of one job. The gen order prints its prompt in
    full, because that text IS the generation interface — the outside brain
    needs no other explanation of who it is pretending to be."""
    kind = p.get("order_kind") or p.get("kind") or ""
    oid = p.get("order_id")
    if kind == "triage":
        where = p.get("container") or "(outside any container)"
        line = (f"[{oid}] TRIAGE ev#{p.get('event_id')} ({p.get('reason')}) "
                f"{p.get('author') or '?'} @ {where} · {p.get('age_h')}h old "
                f"· notable={p.get('notable_status')}")
        if p.get("attempt", 1) > 1:
            line += f" · attempt {p['attempt']}"
        line += f"\n      {trunc(p.get('excerpt') or '', 120)}"
        if p.get("url"):
            line += f"\n      {p['url']}"
        if p.get("hint"):
            line += f"\n      hint: {p['hint']}"
        statuses = "|".join(NOTABLE_STATUSES)
        research = (f' [--notable-status {statuses} --evidence "..."]'
                    if p.get("notable_status") == "unknown" else "")
        line += (f"\n      -> @PROG@ answer {oid} --verdict "
                 f"{'|'.join(VERDICTS)} --reason \"why\"{research}")
        return line
    if kind == "gen":
        line = (f"[{oid}] GEN ev#{p.get('event_id')} "
                f"({p.get('verdict') or '?'}, attempt {p.get('attempt')}, "
                f"persona {p.get('persona') or '?'}, "
                f"notable={p.get('notable_status') or '?'}) "
                f"max {p.get('max_chars')} chars")
        if p.get("style_hint"):
            line += f"\n      rewrite reason: {p['style_hint']}"
        if p.get("persona_problems"):
            line += f"\n      persona problem: {p['persona_problems'][0]}"
        if prompt and p.get("prompt"):
            body = str(p["prompt"]).replace("\n", "\n      ")
            line += f"\n      PROMPT: {body}"
        line += (f"\n      -> @PROG@ answer {oid} --text \"...\"  "
                 f"(only the comment; it then goes through the gate, which "
                 f"may still hold it for approval)")
        return line
    if kind == "notables":
        return (f"[{oid}] RESEARCH {p.get('author') or '?'} "
                f"{p.get('person_url') or ''} (profile provider: "
                f"{p.get('read_profile_binding') or '?'})\n      -> @PROG@ "
                f"answer {oid} --notable-status {'|'.join(NOTABLE_STATUSES)} "
                f"--evidence \"how you know\" (never guess: an unverified "
                f"answer reopens the order)")
    if kind == "risk":
        items = p.get("findings") or []
        line = f"[{oid}] RISK {len(items)} finding(s)"
        for f in items[:12]:
            line += f"\n      - {f}"
        line += (f"\n      -> @PROG@ answer {oid} --reason \"what you did "
                 f"about it\" (or @PROG@ pause --reason \"...\" / "
                 f"@PROG@ resume)")
        return line
    if kind == "wind":
        rows = p.get("symbols") or []
        rising = [r for r in rows if r.get("rising")]
        line = (f"[{oid}] WIND {p.get('day') or '?'} — {len(rising)} rising "
                f"of {len(rows)} watched symbol(s), "
                f"{p.get('scanned_rows', 0)} row(s) read")
        for r in rows[:12]:
            flag = " RISING" if r.get("rising") else ""
            base = ("no baseline" if r.get("no_baseline")
                    else f"baseline {r.get('baseline_mean')}x{r.get('ratio')}")
            line += (f"\n      {r.get('symbol')}: {r.get('events_n')} 討論 "
                     f"({r.get('comments_n')} 回應, {r.get('authors_n')} 作者)"
                     f" · {base}{flag}")
            if r.get("samples"):
                line += f"\n        samples: " + " ".join(
                    f"e{i}" for i in (r["samples"][:3]))
        if p.get("unknown_ts"):
            line += f"\n      {p['unknown_ts']} 列沒有時間戳記，未計入任何一日"
        line += (f"\n      -> @PROG@ answer {oid} --reason \"你的判讀\" "
                 f"(數字是工具算的；回答本身不發送任何東西)")
        return line
    return f"[{oid}] {kind.upper()} {p}"


# ------------------------------------------------------------------- openers
def open_triage(st, cfg, event, container=None):
    if notables.is_self(st, event.get("author") or "",
                        event.get("author_url") or ""):
        # Ourselves (the operator's logged-in account / a managed Page,
        # registered category=self): never opened as a job to answer.
        # The scout's ignore keeps new self rows out of the store; this
        # guard is for reconcile() and any other path that reaches an
        # already-stored self event. Returning created=False each round
        # is cheap and opens nothing.
        return None, False
    oid, created = st.open_order("triage", event["id"], {
        "reason": event.get("kind") or "",
        "author": event.get("author") or "",
        "excerpt": (event.get("text") or "")[:160],
        "container_id": event.get("container_id")})
    if created:
        mirror(cfg, "task_open", order_id=oid, kind="triage",
               event_id=event["id"], author=event.get("author") or "",
               excerpt=(event.get("text") or "")[:160])
    maybe_research(st, cfg, event)
    return oid, created


def reconcile(st, cfg, limit=200):
    """Self-healing pass at the top of every round: open a job for any open
    event that has none. Costs one indexed query and no thinking (no LLM),
    and it is the difference between "the patrol crashed, three comments are
    lost in the dark" and "the next round picked them up". Idempotent: any
    order, open or closed, means the event was already triaged.
    -> number of orders opened."""
    opened = 0
    for ev in st.events_without_orders(limit=limit):
        _oid, created = open_triage(st, cfg, ev)
        opened += 1 if created else 0
    if opened:
        mirror(cfg, "reconcile", opened=opened)
    return opened


def maybe_research(st, cfg, event):
    """How the notables table actually gets FILLED during normal operation.
    An author we keep meeting (>= [gate] research_after_seen events) but
    know nothing about is a standing risk, not a one-off: without a job for
    it, the table quietly rots and the safety net stops covering anyone.
    One open research order per author, not per event."""
    author = event.get("author") or ""
    if not author:
        return None, False
    status, _row = notables.check(st, author, event.get("author_url") or "")
    if status != "unknown":
        return None, False
    seen = st.author_event_count(author)
    need = int(cfg.gate.get("research_after_seen", 3) or 3)
    if seen < need:
        return None, False
    want = norm_name(author)
    for row in st.orders(kind="notables", status="open", limit=200):
        if norm_name((row.get("payload") or {}).get("author") or "") == want:
            return None, False
    oid, created = st.open_order("notables", event["id"], {
        "author": author, "person_url": event.get("author_url") or "",
        "seen_events": seen,
        "why": f"{seen} events from an author with no verified entry"})
    if created:
        mirror(cfg, "task_open", order_id=oid, kind="notables",
               event_id=event["id"], author=author, seen=seen)
    return oid, created


def open_gen(st, cfg, event, verdict="ai_auto", notable_status=""):
    oid, created = st.open_order("gen", event["id"], {
        "verdict": verdict, "notable_status": notable_status})
    if created:
        mirror(cfg, "task_open", order_id=oid, kind="gen",
               event_id=event["id"], verdict=verdict)
    return oid, created


def open_wind(st, cfg, payload):
    """The heat board's job ticket, shaped exactly like observe.open_risk_order
    (risk is the precedent for the non-event kind): at most one open at a
    time, refreshed in place instead of stacked, mirrored only when first
    opened. The refresh keeps it alive the same way risk's does — patrol's
    expire_stale sweeps event_id-NULL orders older than [work] stale_claim_h,
    and the per-scan reopen is what turns that sweep into a no-op for a
    feature that is deliberately standing work."""
    existing = [o for o in st.orders(kind="wind", status="open", limit=3)]
    if existing:
        st.reopen_order(existing[0]["id"], payload,
                        int(existing[0].get("attempt") or 1), "")
        return existing[0]["id"], False
    oid, created = st.open_order("wind", None, payload)
    if created:
        mirror(cfg, "task_open", order_id=oid, kind="wind",
               rising=[r.get("symbol") for r in
                       (payload or {}).get("symbols") or []
                       if r.get("rising")])
    return oid, created


# -------------------------------------------------------------------- answer
def answer(st, cfg, writers, order_id, *, verdict=None, text=None,
           reason="", notable_status="", notable_category="",
           notable_confidence=0.0, evidence=""):
    """One verb for every brain answer. Dispatch on the order's kind."""
    order = st.order(order_id)
    if not order:
        return R(False, 1, f"no such work order {order_id}")
    if order["status"] != "open":
        return R(True, 0, f"order {order_id} is already {order['status']} "
                          f"(answer is idempotent)",
                 {"order": order, "idempotent": True})
    kind = order["kind"]
    if kind == "triage":
        if not verdict:
            return R(False, 1, "a triage order needs --verdict "
                               f"{'|'.join(VERDICTS)}")
        return answer_triage(st, cfg, order, verdict, reason,
                             notable_status=notable_status,
                             notable_category=notable_category,
                             notable_confidence=notable_confidence,
                             evidence=evidence)
    if kind == "gen":
        ev = st.event(order["event_id"] or 0) or {}
        if notables.is_self(st, ev.get("author") or "",
                            ev.get("author_url") or ""):
            # A draft order that outlived the self registration (opened
            # before the operator's own account was marked category=self,
            # or reopened by rejecting its held draft): close it without
            # drafting a reply to ourselves. No --text needed.
            st.answer_order(order_id, result="self-authored: skipped")
            mirror(cfg, "task_done", order_id=order_id, kind="gen",
                   result="self")
            return R(True, 0, "event author is our own account (notable "
                              "category=self); gen order closed without "
                              "a draft",
                     {"order_id": order_id, "self": True})
        if text is None or not str(text).strip():
            return R(False, 1, "a gen order needs --text \"the comment\"")
        return answer_gen(st, cfg, writers, order, text, reason=reason)
    if kind == "notables":
        return answer_notables(st, cfg, order, notable_status,
                               notable_category, notable_confidence,
                               evidence, reason)
    if kind == "risk":
        result = reason or text or "acknowledged"
        st.answer_order(order_id, result=result)
        mirror(cfg, "task_done", order_id=order_id, kind="risk",
               result=result[:200])
        return R(True, 0, f"risk order {order_id} closed",
                 {"result": result})
    if kind == "wind":
        # the answer is judgement, kept for the record: unlike triage it
        # opens no gen order and enqueues nothing, because "this symbol is
        # heating up" is not a comment to write — it is context the brain
        # may act on through the normal triage/gate/pacer chain, later.
        if not reason:
            return R(False, 1, "a wind order needs --reason \"your read\" "
                               "(numbers without a judgement are not an "
                               "answer)")
        st.answer_order(order_id, result=reason)
        mirror(cfg, "task_done", order_id=order_id, kind="wind",
               result=reason[:200])
        return R(True, 0, f"wind order {order_id} closed (judgement "
                          f"recorded; nothing was sent)",
                 {"result": reason})
    return R(False, 1, f"unknown order kind {kind!r}")


def store_notable(st, cfg, name, url, status, category="", confidence=0.0,
                  evidence="", event_id=None):
    """Shared by answer --notable-status (triage fold-in) and the notables
    order. Validation lives in soc.core.notables: a typo there would make every
    draft wait for approval, which is worse than having no list."""
    if not status:
        return R(False, 1, "--notable-status is required "
                           f"({'|'.join(NOTABLE_STATUSES)})")
    try:
        notables.upsert(st, name, status, url=url, category=category,
                        confidence=confidence, evidence=evidence,
                        event_id=event_id)
    except ValueError as e:
        return R(False, 1, str(e))
    if notables.is_confirmed(status) and event_id:
        notify.queue(st, "notable",
                     f"Author {name!r} is {status} — event #{event_id} goes "
                     f"to a human, not an auto reply"
                     + (f". evidence: {evidence}" if evidence else ""),
                     event_id)
    return R(True, 0, f"notable verdict stored: {status}",
             {"notable_status": status, "event_id": event_id})


def answer_notables(st, cfg, order, status, category="", confidence=0.0,
                    evidence="", reason=""):
    event = st.event(order["event_id"] or 0) or {}
    rc = store_notable(st, cfg, event.get("author")
                       or order["payload"].get("author") or "",
                       event.get("author_url") or "", status, category,
                       confidence, evidence, event.get("id"))
    if not rc.ok:
        return rc
    st.answer_order(order["id"], result=f"{status} {category}".strip())
    mirror(cfg, "task_done", order_id=order["id"], kind="notables",
           event_id=event.get("id"), notable_status=status)
    rc.data["order_id"] = order["id"]
    return rc


def answer_triage(st, cfg, order, verdict, reason, *, notable_status="",
                  notable_category="", notable_confidence=0.0, evidence=""):
    if verdict not in VERDICTS:
        return R(False, 1, f"--verdict must be one of {'|'.join(VERDICTS)}")
    event = st.event(order["event_id"] or 0)
    if not event:
        return R(False, 1, "the event behind this order is gone")
    container = st.container(event.get("container_id"))
    if notable_status:
        rc = store_notable(st, cfg, event.get("author") or "",
                           event.get("author_url") or "", notable_status,
                           notable_category, notable_confidence, evidence,
                           event["id"])
        if not rc.ok:
            return rc
    ctx = gate_mod.build_ctx(st, cfg, event, "", container)
    verdict, policy_hit = gate_mod.verdict_override(cfg, ctx, verdict)
    if not reason:
        return R(False, 1, "--reason is required: a verdict without a "
                           "recorded reason cannot be audited later")
    status = {"ai_auto": "triaged", "ai_notify": "triaged",
              "manual": "manual", "skip": "skipped"}[verdict]
    st.set_event(event["id"], status=status, decision=verdict, reason=reason,
                 policy_hit=policy_hit)
    st.answer_order(order["id"], result=f"{verdict}: {reason}"
                     + (f" [{policy_hit}]" if policy_hit else ""))
    mirror(cfg, "task_done", order_id=order["id"], kind="triage",
           event_id=event["id"], verdict=verdict, policy_hit=policy_hit)
    out = {"event_id": event["id"], "verdict": verdict,
           "policy_hit": policy_hit, "notable_status": ctx.notable_status}
    if policy_hit:
        notify.queue(st, "policy",
                     f"Policy overrode the verdict on event #{event['id']}: "
                     f"{policy_hit}", event["id"])
    if verdict in ("ai_auto", "ai_notify"):
        oid, created = open_gen(st, cfg, event, verdict=verdict,
                                notable_status=ctx.notable_status)
        out["gen_order"] = oid
        out["gen_created"] = created
    elif verdict == "manual":
        notify.queue(st, "manual",
                     f"Event #{event['id']} from {event.get('author')!r} "
                     f"goes to a human: {reason}"
                     + (f" [{policy_hit}]" if policy_hit else ""),
                     event["id"])
    return R(True, 0,
             f"event #{event['id']} -> {verdict}"
             + (f" (policy: {policy_hit})" if policy_hit else "")
             + ("; generation order opened" if out.get("gen_created") else ""),
             out)


def answer_gen(st, cfg, writers, order, text, reason=""):
    event = st.event(order["event_id"] or 0)
    if not event:
        return R(False, 1, "the event behind this order is gone")
    attempt = int(order.get("attempt") or 1)
    hit = refusals.is_refusal(text)
    if hit:
        nxt = attempt + 1
        hint = refusals.ladder_hint(nxt,
                                   int(cfg.work.get("refusal_attempts", 3)))
        if hint is None or nxt > int(cfg.work.get("refusal_attempts", 3)):
            st.answer_order(order["id"],
                            result=f"refusal x{attempt}: {hit[1]!r}",
                            status="failed")
            st.set_event(event["id"], status="needs_human",
                         decision="needs_human",
                         reason=f"model refused {attempt}x: {hit[1]!r}")
            notify.queue(st, "refusal",
                         f"Event #{event['id']}: the writer refused "
                         f"{attempt} times ({hit[1]!r}) — three strikes, a "
                         f"human decides now", event["id"])
            mirror(cfg, "task_failed", order_id=order["id"], kind="gen",
                   event_id=event["id"], reason="refusal")
            return R(False, 2,
                     "refusal detected three times: event escalated to "
                     "needs_human (do not retry)",
                     {"refusal": hit, "attempts": attempt})
        st.reopen_order(order["id"], dict(order.get("payload") or {},
                                         attempt=nxt), nxt, hint)
        mirror(cfg, "task_reopen", order_id=order["id"], kind="gen",
               event_id=event["id"], attempt=nxt, style_hint=hint)
        return R(True, 0,
                 f"refusal detected ({hit[1]!r}); order reopened with "
                 f"attempt {nxt} and a softer frame — answer it again",
                 {"refusal": hit, "attempt": nxt, "style_hint": hint})

    prepared = humanize.prepare(
        text, db_path=st.path, identity=cfg.identity,
        max_chars=int(cfg.gate["max_draft_len"]))
    container = st.container(event.get("container_id"))
    if not prepared.ok:
        did = st.add_draft(event["id"], prepared.text, "hold",
                           prepared.reasons, notify=True,
                           status="needs_human", author=event.get("author")
                           or "", url=event.get("url") or "")
        st.set_event(event["id"], status="needs_human",
                     decision="pipeline_reject",
                     reason="; ".join(prepared.reasons)[:300])
        st.answer_order(order["id"], result="pipeline rejected: "
                        + "; ".join(prepared.reasons)[:200])
        notify.queue(st, "pipeline",
                     f"Draft for event #{event['id']} was blocked by the text "
                     f"pipeline: {'; '.join(prepared.reasons)} — rewrite it "
                     f"(@PROG@ answer again or fix and @PROG@ draft)", event["id"])
        mirror(cfg, "draft_rejected", draft_id=did, event_id=event["id"],
               reasons=prepared.reasons)
        return R(False, 2,
                 "pipeline refused the text (it would have been the bot "
                 "tell): " + "; ".join(prepared.reasons),
                 {"draft_id": did, "reasons": prepared.reasons,
                  "cleaned": prepared.text})

    # The write kind is resolved before the gate runs, and the same value is
    # reused for the enqueue below. That is not tidiness: a platform's text limit
    # is a property of the act (42 Big5 bytes belongs to a push, not to the
    # article it answers), so the act the gate judged has to be the act we
    # perform. Computing it twice would be two opinions about one send.
    kind = _kind_for(event, container)
    res = gate_mod.evaluate(st, cfg, event, prepared.text, container,
                            action_kind=kind)
    if res.gate == "block":
        # The site will refuse this text as written. facebook has always made its
        # refusals talkative and never discarded an event, and this path is the
        # same shape as the pipeline refusal just above it on purpose: rc 2, a
        # draft a human can rewrite or force, an event that stays visible, a
        # notification that says what to do about it, and the log mirroring the
        # decision. What changed is only who said no: the text pipeline judges
        # "would this read as a bot?", the platform judges "would this be
        # accepted at all?", and until M0.2 ④ the second question had nowhere to
        # be asked, which is how a byte limit ended up living in a sensitive-word
        # list and in an agent's prose.
        #
        # It is also, at this point, the write we get for free: one SQLite row
        # instead of a browser start, a file upload, a read-back, and a real
        # attempt against an account that has been pushing a board for three
        # weeks. The 2026-08-02 incident in ptt-skill's ledger — twelve pushes
        # accepted at preview and rejected on submit with `code 4`, one of them
        # already counted in that day's budget, one of them leaving the user with
        # neither the old text nor the new — is what that difference costs, and
        # it is the reason a refusal here is worth having even though it looks
        # like the system failing to do something.
        fix = " / ".join(gate_mod.blocked_fixes(res.reasons)) \
            or "; ".join(res.reasons)
        did = st.add_draft(event["id"], prepared.text, "block", res.reasons,
                           notify=True, status="needs_human",
                           author=event.get("author") or "",
                           url=event.get("url") or "")
        st.set_event(event["id"], status="needs_human",
                     decision="platform_block",
                     reason="; ".join(res.reasons)[:300])
        st.answer_order(order["id"], result="blocked by platform rule: "
                        + ", ".join(res.block_atoms)[:200])
        notify.queue(st, "platform_block",
                     f"Draft #{did} for event #{event['id']} is refused by "
                     f"{', '.join(res.block_atoms)}: {fix} — the text is what "
                     f"has to change, not the situation, and there are three "
                     f"ways to change it: `@PROG@ no {did} --reason \"too long "
                     f"for this platform\"` sends it back to the writer with "
                     f"the measurement; `@PROG@ ok {did} --edit \"...\"` rewrites "
                     f"it yourself (it goes back through the pipeline and the "
                     f"platform's own check); or `@PROG@ ok {did} --force` if you "
                     f"know better than the site this time — that one is "
                     f"allowed unless [gate] allow_block_override = false, and "
                     f"is recorded on the draft either way", event["id"])
        mirror(cfg, "draft_blocked", draft_id=did, event_id=event["id"],
               block_atoms=res.block_atoms, reasons=res.reasons,
               rule_hit=res.rule_hit)
        return R(False, 2,
                 "the platform will not take this text as written: " + fix +
                 f" — the text is the problem, not the situation. `@PROG@ no {did} "
                 f"--reason \"over the platform's limit\"` reopens this job so "
                 f"the writer can try again with the measurement in hand; "
                 f"`@PROG@ ok {did} --edit \"...\"` fixes it yourself; "
                 f"`@PROG@ ok {did} --force` sends it anyway if you know better "
                 f"than the site this time",
                 {"draft_id": did, "gate": "block",
                  "block_atoms": res.block_atoms, "reasons": res.reasons,
                  "rule_hit": res.rule_hit,
                  "fix": fix, "cleaned": prepared.text,
                  "retry": f"@PROG@ no {did} --reason \"...\""})
    status_map = {"ai_auto": "triaged", "ai_notify": "triaged"}
    st.set_event(event["id"], status=status_map.get(event.get("decision")
                                                    or "", "drafted"),
                 )
    did = st.add_draft(event["id"], prepared.text, res.gate, res.reasons,
                       notify=bool(res.notify_required or
                                   event.get("decision") == "ai_notify"),
                       status="pending" if res.gate == "hold" else "queued",
                       author=event.get("author") or "",
                       url=event.get("url") or "")
    out = {"draft_id": did, "gate": res.gate, "reasons": res.reasons,
           "rule_hit": res.rule_hit, "notable_status": res.notable_status,
           "pipeline_warnings": [f"{i['code']}: {i['detail']}"
                                 for i in prepared.issues
                                 if i["severity"] != "error"]}
    st.answer_order(order["id"], result=f"draft {did} gate={res.gate}"
                    + (f" ({'; '.join(res.reasons)})" if res.reasons else ""))
    mirror(cfg, "draft_new", draft_id=did, event_id=event["id"],
           gate=res.gate, reasons=res.reasons, rule_hit=res.rule_hit)
    if res.gate == "hold":
        notify.queue(st, "pending",
                     f"Draft #{did} for event #{event['id']} "
                     f"({event.get('author')!r}) waits for approval "
                     f"[{'; '.join(res.reasons)}]: {prepared.text[:120]} — "
                     f"@PROG@ ok {did} / @PROG@ no {did}", event["id"])
        return R(True, 0, f"draft {did} held for approval: "
                          + "; ".join(res.reasons), out)
    target = Target(url=event.get("url") or "",
                    external_id=event.get("external_id") or "",
                    container=(container or {}).get("key") or "",
                    marker=" ".join((event.get("text") or "").split())[:40])
    try:
        aid = writers.enqueue(kind=kind,
                              text=prepared.text, target=target,
                              event_id=event["id"], draft_id=did)
    except NeedsHuman as e:
        st.set_draft(did, "needs_human", note=str(e))
        st.set_event(event["id"], status="needs_human")
        notify.queue(st, "needs_human",
                     f"Draft #{did} refused by the send layer: {e}",
                     event["id"])
        return R(False, 2, f"send layer refused: {e}",
                 {"draft_id": did, "needs_human": str(e)})
    st.set_draft(did, "queued", action_id=aid)
    out["action_id"] = aid
    out["queued"] = True
    st.set_event(event["id"], status="drafted")
    notify.queue(st, "queued",
                 f"Draft #{did} auto-queued for sending "
                 f"(action {aid}, container {(container or {}).get('key') or target.container}): "
                 f"{prepared.text[:120]}", event["id"])
    mirror(cfg, "action_queued", draft_id=did, action_id=aid,
           event_id=event["id"])
    return R(True, 0, f"draft {did} -> tier -> queued as action {aid} "
                      f"(the pacer sends it on its own tempo)", out)


def _kind_for(event, container):
    """Which write kind this reply is."""
    if event.get("respond_to") == "comment":
        return "reply_comment"
    if (container or {}).get("kind") == "group":
        return "group_comment"
    return "page_comment"


# ------------------------------------------------------------- approve/reject
def approve(st, cfg, writers, draft_id, edit=None, force=False):
    d = st.draft(draft_id)
    if not d:
        return R(False, 1, f"no such draft {draft_id}")
    # "pending" (the gate held it) and "needs_human" (the send layer or the
    # text pipeline refused it) are both rescuable by an operator who has
    # looked; anything else is settled, and approval stays idempotent.
    if d["status"] not in ("pending", "needs_human"):
        return R(True, 0, f"draft {draft_id} is already {d['status']}",
                 {"draft": d, "idempotent": True})
    event = st.event(d["event_id"] or 0) or {}
    container = st.container(event.get("container_id"))
    text = edit if edit is not None else d["text"]
    prepared = humanize.prepare(text, db_path=st.path, identity=cfg.identity,
                                max_chars=int(cfg.gate["max_draft_len"]),
                                force=bool(force))
    if not prepared.ok:
        return R(False, 2, "the edit reintroduced a pipeline blocker: "
                           + "; ".join(prepared.reasons)
                           + " (@PROG@ ok --edit ... --force to override)",
                 {"reasons": prepared.reasons, "cleaned": prepared.text})

    # M0.2 ④: the platform gets asked again, of the text that is actually about
    # to leave. A human `--edit` can reintroduce a byte-count violation exactly as
    # easily as it can reintroduce a pipeline blocker — the old code re-ran the
    # pipeline for that reason and stopped there, which left the other half of
    # "the site will not take this" unasked at the one moment it mattered: after
    # this line the text goes into the queue, and the next thing that happens is a
    # real submit against a live account. That is where the 2026-08-02 incident
    # lives (twelve pushes accepted at preview, rejected on submit with `code 4`,
    # one of them already counted in that day's budget), and it is why a refusal
    # here costs an opinion rather than an attempt.
    kind = _kind_for(event, container)
    blocks, cant = gate_mod.platform_findings(st, cfg, event, prepared.text,
                                              container, kind)
    forced_past = [b["atom"] for b in blocks]
    if blocks:
        fix = " / ".join(str(b.get("fix") or b["atom"]) for b in blocks)
        if not force:
            return R(False, 2,
                     "the platform will not take this text as written: " + fix
                     + f" (@PROG@ ok {draft_id} --edit \"...\" to change the text, "
                     f"or --force if you know better than the site this time)",
                     {"block_atoms": forced_past, "fix": fix,
                      "cleaned": prepared.text})
        if not bool(cfg.gate.get("allow_block_override", True)):
            return R(False, 2,
                     "the platform will not take this text as written: " + fix
                     + " — and this deployment has [gate] "
                       "allow_block_override = false, so even a human has to "
                       f"change the text: @PROG@ ok {draft_id} --edit \"...\". What "
                       "that knob means: @PROG@ config explain "
                       "gate.allow_block_override",
                     {"block_atoms": forced_past, "fix": fix,
                      "cleaned": prepared.text,
                      "hint": "@PROG@ config explain gate.allow_block_override"})
    note = []
    if edit is not None:
        note.append("edited by human at approval")
    if forced_past:
        # `--force` is the operator's escape hatch, and the one thing that makes
        # it survivable is that it leaves a trace a `trace d<id>` can show a
        # fortnight later: which rule was overruled, and that it was overruled.
        # The platform still gets the last word about whether the send worked —
        # an accepted send and a successful send are different claims.
        note.append("forced past " + ",".join(forced_past) + " by operator")
    if note:
        st.set_draft(draft_id, None,
                     **({"text": prepared.text} if edit is not None else {}),
                     note="; ".join(note))
    if cant and not blocks:
        # an atom that could not run (this Python lacks the codec a limit is
        # written in) held the draft at draft time; a human approving it is the
        # right answer to that, but the note has to say that the platform's own
        # check did not get the last word, or the next reader will assume the text
        # was measured.
        st.set_draft(draft_id, None,
                     note="platform check could not run (" +
                          "; ".join(cant)[:180] + ") — a human decided in its "
                          "place")
    target = Target(url=event.get("url") or d.get("url") or "",
                    external_id=event.get("external_id") or "",
                    container=(container or {}).get("key") or "",
                    marker=" ".join((event.get("text")
                                     or "").split())[:40])
    try:
        aid = writers.enqueue(kind=kind,
                              text=prepared.text, target=target,
                              event_id=d["event_id"], draft_id=draft_id,
                              approved=True)     # a person decided; see Writers.enqueue
    except NeedsHuman as e:
        st.set_draft(draft_id, "needs_human", note=str(e))
        notify.queue(st, "needs_human",
                     f"Approved draft {draft_id} could not be queued: {e}",
                     d["event_id"])
        return R(False, 2, str(e), {"needs_human": str(e)})
    st.set_draft(draft_id, "queued", action_id=aid)
    st.set_event(d["event_id"], status="drafted") if d["event_id"] else None
    st.close_orders_for_event(d["event_id"] or 0, "gen",
                              result="approved by human")
    forced_tag = f" (forced past {', '.join(forced_past)})" if forced_past else ""
    notify.queue(st, "approved",
                 f"Draft {draft_id} approved{forced_tag} (action {aid}): "
                 f"{prepared.text[:120]}", d["event_id"])
    mirror(cfg, "draft_approved", draft_id=draft_id, action_id=aid,
           edited=edit is not None, forced_past=forced_past)
    return R(True, 0, f"draft {draft_id} approved -> action {aid}",
             {"action_id": aid, "text": prepared.text})


def reject(st, cfg, draft_id, reason=""):
    d = st.draft(draft_id)
    if not d:
        return R(False, 1, f"no such draft {draft_id}")
    # "pending" (the gate held it) and "needs_human" (the send layer or the
    # text pipeline refused it) are both rescuable by an operator who has
    # looked; anything else is settled, and approval stays idempotent.
    if d["status"] not in ("pending", "needs_human"):
        return R(True, 0, f"draft {draft_id} is already {d['status']}",
                 {"draft": d, "idempotent": True})
    st.set_draft(draft_id, "rejected", note=reason or "rejected")
    st.set_event(d["event_id"], status="rejected") if d["event_id"] else None
    reopened = None
    hint = refusals.REWRITE_HINT
    # The operator's reason has to reach the writer, not only the human who typed
    # it. Until now `facebook no <id> --reason "..."` produced a notification, an audit
    # line and a note on the draft, while the reopened job asked for "a completely
    # different sentence" without ever saying what was wrong — so the writer
    # guessed, which is precisely how a byte limit gets satisfied by luck. For a
    # platform refusal the measurement is already sitting in the draft's reasons,
    # so it is carried here rather than retyped: rule, number, and what to trim.
    # The general case (an operator's own reason) rides along for the same reason.
    carried = [c for c in (f"使用者的話:{reason}" if reason else "",
                           *[f"平台的規則:{f}" for f in
                             gate_mod.blocked_fixes(d["reasons"])]
                           ) if c]
    if carried:
        hint = refusals.REWRITE_HINT + " " + " ".join(carried)
    row = st.latest_order(d["event_id"] or 0, "gen")
    if row:
        st.reopen_order(row["id"],
                        dict(row.get("payload") or {},
                             rejected_from=draft_id,
                             **({"operator_reason": reason} if reason else {})),
                        int(row.get("attempt") or 1) + 1, hint)
        reopened = row["id"]
        mirror(cfg, "task_reopen", order_id=reopened, kind="gen",
               event_id=d["event_id"],
               attempt=int(row.get("attempt") or 1) + 1,
               style_hint=hint)
    if not reopened and d["event_id"]:
        reopened, _c = open_gen(st, cfg, st.event(d["event_id"]) or {},
                                verdict="ai_notify")
        st.reopen_order(reopened, {"rejected_from": draft_id}, 1, hint)
    notify.queue(st, "rejected",
                 f"Draft {draft_id} rejected"
                 + (f": {reason}" if reason else "")
                 + (f"; gen order {reopened} reopened for a rewrite"
                    if reopened else ""), d["event_id"])
    mirror(cfg, "draft_rejected", draft_id=draft_id,
           event_id=d["event_id"], reason=reason, reopened=reopened)
    return R(True, 0, f"draft {draft_id} rejected"
                      + (f": {reason}" if reason else "")
                      + (f"; order {reopened} reopened for a rewrite"
                         if reopened else ""),
             {"reopened_order": reopened})
