"""Observation: status / trace / risk findings / daily digest.

These replace the three build_dashboard*.py generators and their 60-second
regen loop: the state is already a machine-readable JSON surface
(`facebook status --json`), and whoever deploys this renders it wherever they
like (Hermes card, pi chat, a terminal table). The acceptance metric for
"does my pacing actually look human" (`gap_audit_cv`) is right there in
the same payload, because a dashboard that cannot show the thing that
matters is decoration.
"""

import json
import re as _re
import time
from collections import Counter
from pathlib import Path

from . import (atoms, briefing, campaign, config as cfg_mod,
               consent as consent_mod, dialect, flow, gate as gate_mod)
from . import humanize, ledger, notables, notify, packs, persona, upkeep
from .util import human_ts, jread


# ------------------------------------------------------------------- status
def gate_snapshot(cfg):
    """The gate as a set of rules with owners, not as a verdict.

    `facebook pending` shows what happened to one draft; this shows the policy that
    produced it, and it is the only place several questions get answered together:
    what the three tiers mean here, which checks exist (core's and this platform's),
    which of them a knob has switched off, and what the site itself refuses. It is
    also where an agent reads the platform's numbers from — an agent told to write
    a push that fits 42 Big5 bytes should be able to look that up in a JSON
    payload rather than trust a paragraph of prose it was handed at the start of
    the day, because prose is how the 2026-08-02 incident got re-told as "大致符合".

    `atoms_off` is the list this file keeps having to learn about: a check a knob
    switched off reads, from `pending`, exactly like a check that did not match.
    It goes on every round for the same reason `rule_hit` travels on the draft — an
    override nobody can see is an override nobody chose.
    """
    at = atoms.described(cfg)
    bad, warns = atoms.problems(cfg)
    return {
        "tiers": ["tier", "hold", "block"],
        "tiers_mean": {
            "tier": "we send it and tell you afterwards; the queue and the pacer "
                    "decide when",
            "hold": "an operator's brake: a human decides, and a [[rule]] with "
                    'gate = "tier" may cancel it',
            "block": "the platform's own rule: the site would refuse this text as "
                     "written, so no rule can cancel it and only different text "
                     "(or one logged --force) can",
        },
        "allow_block_override": bool(cfg.gate.get("allow_block_override", True)),
        "atoms": at,
        "atoms_off": [a["id"] for a in at if not a["enabled"]],
        "pack_atoms": packs.atoms_note(),
        # can this deployment ever say `block`? only if its pack said so, and the
        # answer is worth having in front of whoever is wondering why every refusal
        # here reads as a mood instead of a measurement.
        "block_possible": any(a["tier"] == "block" for a in at),
        "text_limits": atoms.limits_report(),
        "problems": bad,
        "warnings": warns,
    }


def _round_at(st):
    try:
        return float(st.kv_get("last_round_at") or 0)
    except (TypeError, ValueError):
        return 0.0


def _round_stall(st):
    last = _round_at(st)
    return round(max(0.0, time.time() - last), 1) if last else None


def status(cfg, st, readers=None, writers=None, pacer=None):
    out = {
        "identity": cfg.identity,
        "identity_kind": (cfg.identity_cfg().get("kind") or ""),
        # Which platform this deployment is on, where that choice came from, and
        # what it could be instead. The pack owns the container vocabulary now
        # (M0.2 ③), so someone thinking about a switch has to be able to see the
        # alternatives and the cost from the same screen: `[platform] id` does
        # not translate the keys already in the scope table, and `status` is
        # where that is visible before `doctor` has to shout about it.
        "platform": packs.describe(cfg),
        # M0.2 ⑤: which output voice this run answered in, who chose it, and the
        # rc table behind it. It sits next to `platform` because the two answer
        # the same question an operator actually has — "why did the output change
        # shape?" — and the answer is always one of five layers picking a voice or
        # a pack changing which one it speaks. Printed, not documented: the last
        # thing this repo needs is a second description of a mapping that already
        # lives in `dialect.TABLE`.
        "output": dialect.describe(cfg),
        "paths": {"state": str(cfg.paths.state), "db": str(cfg.paths.db),
                  "audit": str(cfg.paths.audit_log),
                  "work_log": str(cfg.paths.work_log)},
        # Above this deployment, not part of it: what else this machine runs, and
        # what this deployment agreed to. `shared_view` never creates the file, so
        # observing stays observing. A missing ledger is reported as "nothing
        # registered yet", not as an empty list that could be read as "this machine
        # runs only me" — the same reason an unreadable spend is a note and never
        # a zero.
        "shared_ledger": ledger.shared_view(cfg),
        "persona": {},
        "counts": st.stats(),
        "read_bindings": {p: cfg.read_provider(p) for p in
                          ("feed", "comments", "replies", "profile")},
        "write_bindings": {k: cfg.write_provider(k) for k in
                           ("page_comment", "reply_comment", "group_post",
                            "page_post", "react")},
        "scope": [{"id": c["id"], "key": c["key"], "kind": c["kind"],
                   "url": c["url"],
                   "enabled": bool(c["enabled"]), "risk": c["risk"],
                   "topic": c.get("topic") or "",
                   "tags": c.get("tags") or [],
                   "last_patrol_at": c["last_patrol_at"] or 0,
                   "next_patrol_at": c["next_patrol_at"] or 0,
                   "last_rows": c["last_rows"], "last_error":
                       c["last_error"]}
                  for c in st.containers(enabled_only=False)],
        "pending_drafts": pending_payload(st),
        "gate": gate_snapshot(cfg),
        "unacknowledged": notify.pending_payload(st, limit=20),
        "db": {},
        "consent": {},
        "dry_run": False,
        "dry_run_reasons": [],
        "read_budget_left": readers.budget_left() if readers else None,
        "read_stop_reason": st.kv_get("read_stop_reason"),
        # D5 watchdog line: seconds since a round last completed (None until
        # the first one does). A cron that alerts on this needs no daemon.
        "last_round_at": _round_at(st),
        "round_stall_s": _round_stall(st),
        "digest": {"hour": cfg.digest["hour"], "enabled": cfg.digest[
            "enabled"], "last_sent_day": st.kv_get("digest_last_day")},
        # The scheduled background is reported in the same snapshot as the
        # digest: both answer "what will the next draft be told", and an agent
        # deciding whether to run a round needs the age of the background, not
        # just its existence.
        "briefing": briefing.snapshot(cfg, st),
        "config_problems": cfg.problems(),
        "version": __import__("soc.core").__version__,
    }
    pid, pdata, problems = persona.active_persona(cfg, st)
    row = persona.resolve_preset(cfg, pid) if pid else None
    out["persona"] = {"id": pid, "brief": persona.brief(pdata) if pdata
                      else "", "problems": problems,
                      "source": persona.source_of(row) if row else "(none)",
                      "goal": st.kv_get("goal") or (pdata or {}).get("goal",
                                                                     "")}
    if pacer:
        out["pacer"] = pacer.snapshot()
        out["pacer"]["waiting_for"] = pacer.waiting()
    if readers:
        out["read_providers"] = readers.health()
    if writers:
        out["write_providers"] = writers.health()
    out["notable_summary"] = notables.summary(st)
    # An agent calls `facebook status` between actions, and `facebook step` builds this
    # payload every cycle: neither should pay for two full-table scans of the
    # stored payloads just to print a size. The exact reclaimable numbers belong
    # to `facebook db tables`, which is where the prune decision actually gets made.
    dbi = st.db_info(cfg.retention, exact=False)
    dbi["last_prune_day"] = st.kv_get("prune_last_day")
    forced, _size = upkeep.over_budget(cfg)
    dbi["over_budget"] = forced
    out["db"] = dbi
    cs = consent_mod.state_of(cfg, st)
    # the changed list stays out of status on purpose: a diff belongs to
    # `facebook consent show`, and pushing it into every status call is how a
    # monitoring payload turns into noise nobody scrolls through
    out["consent"] = {k: v for k, v in cs.items() if k != "changed"}
    out["consent"]["changed"] = len(cs.get("changed") or [])
    reasons = []
    if getattr(cfg, "no_send", False):
        reasons.append("[write] no_send = true")
    if writers is not None and getattr(writers, "no_send", False):
        reasons.append("--no-send on this command")
    if cs["dry_run"]:
        reasons.append(cs["why"])
    out["dry_run"], out["dry_run_reasons"] = bool(reasons), reasons
    return out


def pending_payload(st, limit=30):
    """Drafts that are waiting for a human — whichever of the reasons put them
    there (M0.2 ④).

    `pending` used to mean only "the gate held it" (status = pending). It has
    always been true that a draft the text pipeline refused, or that the send
    layer refused, is also waiting for a human — `approve` has accepted both
    statuses for exactly that reason — and now the platform refusing the text as
    written is a third way in. Listing only one of them is how a system that never
    discards an answer still goes quiet: a person who opens `pending`, sees
    nothing, and concludes that nothing needs them is right about the verb and
    wrong about the world. So the verb now lists the set its name already
    described, and every row says who stopped it and what would satisfy them.
    """
    rows, seen = [], set()
    for status in ("pending", "needs_human"):
        for d in st.drafts_with_events(status, limit=limit):
            if d["id"] in seen:
                continue
            seen.add(d["id"])
            reasons = (d["reasons"] or "").split("; ")
            rows.append({"draft_id": d["id"], "event_id": d["event_id"],
                         "author": d["author"] or "", "url": d["url"] or "",
                         "text": d["text"], "reasons": reasons,
                         "waiting_s": st.pending_waiting_s(d["id"]),
                         "gate": d["gate"], "status": d["status"],
                         "note": d["note"] or "",
                         # a `block` reason is the platform talking, not an
                         # operator's brake: a rule cannot cancel it, and what
                         # would satisfy it is different text — so the row carries
                         # the fix instead of making a human dig it out of a reason
                         # string that was written for a different kind of no.
                         "blocked": gate_mod.is_blocked(reasons),
                         "block_atoms": gate_mod.blocked_atoms(reasons),
                         "block_fix": " / ".join(
                             gate_mod.blocked_fixes(reasons))})
    rows.sort(key=lambda r: -r["waiting_s"])
    return rows[:int(limit)]


# -------------------------------------------------------------------- trace
def trace(st, ident, work_log_lines=400):
    """The whole story of one thing: event -> orders -> verdicts -> research
    -> draft -> queued action -> outcome -> notifications. Answers "who
    decided that, and why" without opening a database shell."""
    kind, ident = _ident_kind(ident)
    event, draft, action = None, None, None
    if kind == "event":
        event = st.event(ident)
    elif kind == "draft":
        draft = st.draft(ident)
        event = st.event((draft or {}).get("event_id") or 0)
    elif kind == "action":
        action = st.action_status(ident)
        payload = _json((action or {}).get("payload"))
        event = st.event(payload.get("event_id") or 0)
        if payload.get("draft_id"):
            draft = st.draft(payload["draft_id"])
    if not (event or draft or action):
        return {"found": False, "kind": kind, "id": ident}
    eid = (event or {}).get("id")
    container = st.container((event or {}).get("container_id")) \
        if event else None
    author = (event or {}).get("author") or ""
    drafts = st._all("SELECT * FROM drafts WHERE event_id=? ORDER BY id",
                     (eid or 0,))
    if kind == "event" and not action:
        # "who sent this" is answered through the draft, because the action
        # is keyed by payload, not by a foreign key
        aid = next((d["action_id"] for d in reversed(drafts)
                    if d.get("action_id")), None)
        action = st.action_status(aid) if aid else None
    out = {
        "found": True, "kind": kind,
        "event": event, "container": container,
        "orders": [{**o, "payload": _json(o.pop("payload_json", ""))}
                   for o in st._all("SELECT * FROM work_orders WHERE "
                                    "event_id=? ORDER BY id", (eid or 0,))],
        "notables": st.notable(author) if author else None,
        "drafts": drafts,
        "action": action,
        "notifications": st._all("SELECT * FROM notifications WHERE "
                                 "event_id=? ORDER BY id", (eid or 0,)),
        "work_log": _tail_hits(st, str(eid or ""), lines=work_log_lines),
        "audit": _tail_hits(st, str((action or {}).get("id") or eid or ""),
                            lines=work_log_lines, audit=True),
    }
    if action is not None:
        out["action"]["payload"] = _json(out["action"].pop("payload", ""))
    return out


def _ident_kind(ident):
    s = str(ident).strip().lstrip("#").lower()
    if s.startswith("d") and s[1:].isdigit():
        return "draft", int(s[1:])
    if s.startswith("a") and s[1:].isdigit():
        return "action", int(s[1:])
    if s.startswith("e") and s[1:].isdigit():
        return "event", int(s[1:])
    return "event", int(s or 0)


def _json(x):
    if isinstance(x, dict):
        return x
    return jread(x, {})


def _tail_hits(st, needle, lines=400, audit=False):
    """The append-only streams live next to facebook.db (state/work.jsonl,
    state/audit.jsonl), so a trace can quote the exact log lines."""
    if not needle:
        return []
    path = str(st.path).rsplit("/", 1)[0].rsplit("\\", 1)[0]
    path = path + ("\\audit.jsonl" if audit and "\\" in path else
                   "/audit.jsonl" if audit else
                   "\\work.jsonl" if "\\" in path else "/work.jsonl")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            rows = f.read().splitlines()[-lines:]
    except OSError:
        return []
    out = []
    for ln in rows:
        if needle in ln:
            out.append(_json(ln))
    return out


# --------------------------------------------------------------------- risk
# ------------------------------------------------------------------- log view
STREAMS = {"audit": "audit_log", "work": "work_log", "consent": "consent_log"}
_ID_PREFIX = _re.compile(r"^[eadonw#]\d+$")
_ID_KEYS = ("id", "action_id", "event_id", "order_id", "draft_id",
            "container_id", "notable_id")


def log_view(cfg, event="", stream="audit", since_s=0.0, until_s=0.0,
             grep="", ident="", limit=200, fields=None):
    """Read the append-only streams as data, not as a text file you grep.

    audit.jsonl is what `gap_audit_cv` is computed from, work.jsonl is the
    story of every work order, and consent.jsonl is the paper trail of what a
    human agreed to. Until now the only way to ask them a question was to grep
    them by hand, which is why nobody asked.

    A line that will not parse is kept and reported as `(unreadable)` instead
    of dropped: in an audit trail a silent omission is worse than a mangled
    line, because the omission is what you would have caught.
    """
    names = (list(STREAMS) if stream in ("all", "*")
             else [stream] if stream in STREAMS else ["audit"])
    rows = []
    for name in names:
        path = getattr(cfg.paths, STREAMS[name])
        try:
            lines = Path(path).read_text(encoding="utf-8",
                                         errors="replace").splitlines()
        except FileNotFoundError:
            continue
        except OSError as e:
            rows.append({"_stream": name, "event": "(unreadable)",
                         "note": str(e), "ts": 0})
            continue
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
                if not isinstance(rec, dict):
                    rec = {"event": "(unexpected shape)",
                           "raw": str(rec)[:200]}
            except ValueError:
                rec = {"event": "(unreadable)", "raw": line[:200]}
            rec["_stream"] = name
            rec.setdefault("ts", 0)
            rows.append(rec)
    since_s, until_s = float(since_s or 0), float(until_s or 0)
    if event:
        rows = [r for r in rows if str(r.get("event") or "") == event]
    if grep:
        rows = [r for r in rows if str(grep).lower() in " ".join(
            str(v).lower() for v in r.values())]
    if ident:
        # `facebook log --id e41` is how a person carries an id over from
        # `facebook trace`/`find` output, where ids are written with a one-letter
        # prefix; the record itself stores the bare number, so peel the
        # prefix rather than requiring the operator to know that
        want = str(ident).strip()
        if _ID_PREFIX.match(want):
            want = want[1:]
        rows = [r for r in rows
                if any(str(r.get(k) or "") == want for k in _ID_KEYS)]
    if since_s:
        rows = [r for r in rows if float(r.get("ts") or 0) >= since_s]
    if until_s:
        rows = [r for r in rows if 0 < float(r.get("ts") or 0) <= until_s]
    vocab = {}
    for r in rows:
        key = f"{r.get('_stream')}/{r.get('event')}"
        vocab[key] = vocab.get(key, 0) + 1
    rows.sort(key=lambda r: float(r.get("ts") or 0))
    shown = rows[-max(1, int(limit)):] if limit else rows
    return {"count": len(rows), "shown": len(shown), "streams": names,
            "vocabulary": dict(sorted(vocab.items(), key=lambda kv: -kv[1])),
            "filters": {"event": event, "since": since_s, "until": until_s,
                        "grep": grep, "id": ident, "fields": list(fields or [])},
            "records": shown}


def log_lines(cfg, view):
    """The same records rendered for a terminal: oldest first, one line each.

    Scalar fields print in the order the writer put them in, because that
    order is what the author of the queue thought mattered. Lists and dicts
    collapse to a size, and `--json` hands you the whole record.
    """
    out = []
    keep = [str(f) for f in (view["filters"]["fields"] or [])]
    for rec in view["records"]:
        stamp = float(rec.get("ts") or 0)
        clock = human_ts(stamp, cfg.tz).split(" ")[-1][:8] if stamp else "   -"
        bits = [f"{rec.get('_stream', '?')}/{rec.get('event', '?')}"]
        keys = keep or [k for k in rec
                        if k not in ("ts", "event", "_stream")
                        and not isinstance(rec[k], (dict, list))]
        for key in keys:
            value = rec.get(key)
            if value in ("", None):
                continue
            bits.append(f"{key}={str(value)[:90]}")
        if not keep:
            for key in rec:
                if isinstance(rec[key], (dict, list)):
                    bits.append(f"{key}({len(rec[key])})")
        raw = str(rec.get("raw") or "")
        if raw:
            bits.append(f"raw={raw[:60]}")
        out.append((f"{clock}  {' '.join(bits)}")[:200])
    return out


# ------------------------------------------------------------------ findings
def findings(cfg, st, readers=None, writers=None, pacer=None, now=None):
    """Risk-officer data (AI_5). The tool lists findings and stops short of
    acting: lowering a cap or resuming is a judgement call, and research
    says a machine that halves its own limits looks strange too."""
    now = now or time.time()
    out = []
    for problem in cfg.problems():
        out.append(f"config: {problem}")
    scope = [c for c in st.containers(enabled_only=False)]
    if not scope:
        out.append("scope is empty — nothing will be patrolled; `%PROG% scope "
                   "add <url>` a container you own or joined")
    elif not [c for c in scope if c["enabled"]]:
        out.append("every container is paused (`%PROG% scope on <id>`)")
    pid, pdata, pproblems = persona.active_persona(cfg, st)
    for problem in pproblems:
        out.append(f"persona: {problem}")
    if pacer:
        snap = pacer.snapshot()
        wait = pacer.waiting()
        queued = int(snap["queue"].get("queued", 0) +
                     snap["queue"].get("retrying", 0))
        if snap["paused"]:
            out.append(f"identity paused: {snap['pause_reason']} "
                       f"({queued} action(s) waiting)")
        if wait.get("state") == "cooldown":
            # one finding, not two: the raw cooldown_until line used to be
            # printed as well, so a blocked identity looked like two separate
            # problems. The reason is stored with the cooldown, which is the
            # only way a block banner and a security checkpoint read as the
            # two different instructions they are.
            why = wait.get("reason") or "lower [limits] caps before resuming"
            # the epoch, not a wall time, is the last thing an operator wants
            # to read at 9pm while deciding whether to touch the account.
            # (M2) the line used to end in a parenthetical pointing at a
            # Facebook document, appended to *every* platform's cooldown, so a
            # PTT identity parked for a push failure was sent to read about a
            # Facebook checkpoint. The reason text is composed by whoever parked
            # the identity (the provider, `runner.py:182` passes `str(e)`), so
            # the pointer belongs in that sentence: the facebook browser already
            # gives it where it matters. The core stays silent about a doc it
            # cannot know is relevant.)
            out.append(f"cooldown until "
                       f"{human_ts(wait.get('until'), cfg.tz)} "
                       f"({cfg.tz}): {why}")
        if snap["budget_left_today"] == 0 and queued:
            out.append(f"daily cap ({snap['daily_comment_cap']}) reached with "
                       f"{queued} action(s) left — raise the cap or wait for "
                       f"the next window")
        cv = snap.get("gap_audit_cv")
        if cv is not None and cv < 0.5:
            out.append(f"send-gap CV is {cv:.2f} (< 0.5): your gaps are too "
                       f"even — raise gap_sigma or median_gap_s")
        dropped = int(snap["queue"].get("dropped", 0))
        if dropped:
            out.append(f"{dropped} action(s) were dropped (max attempts) — "
                       f"check the reason in `%PROG% trace a<id>`")
        needs_human_q = int(snap["queue"].get("needs_human", 0))
        if needs_human_q:
            out.append(f"{needs_human_q} action(s) sit at needs_human: a "
                       f"human/agent must look before retrying")
    oldest = st.oldest_pending_draft_age_s()
    if oldest > 86400:
        out.append(f"oldest draft awaiting approval is {oldest // 3600}h old "
                   f"— nudge the operator (`%PROG% pending`)")
    age = st.oldest_pending_notif_age_s()
    if age > 86400:
        out.append(f"oldest unacknowledged notification is {age // 3600}h old"
                   f" — deliver it and `%PROG% ack --all`")
    for source, label in ((readers, "read provider"),
                          (writers, "write provider")):
        if not source:
            continue
        for name, health in (source.health() or {}).items():
            for problem in health.get("problems") or []:
                out.append(f"{label} {name}: {problem}")
    if st.kv_get("read_stop_reason"):
        out.append(f"reads stopped for today: {st.kv_get('read_stop_reason')}")
    stale = notables.stale(st, days=notables.STALE_DEFAULT_D)
    if stale:
        out.append(f"{len(stale)} notables entries are older than "
                   f"{notables.STALE_DEFAULT_D}d (list: `%PROG% notable list "
                   f"--stale-d {notables.STALE_DEFAULT_D}`)")
    # D4 C2 verdict inflation: a brain that has stopped deciding answers
    # everything manual/skip, which looks exactly like a careful day — the
    # tool has to say so, with the evidence (the most common reason it was
    # given), or the operator cannot tell caution from collapse.
    recent = st.recent_decisions(flow.VERDICTS, limit=15)
    if len(recent) >= 15 and all(v in ("manual", "skip") for v, _ in recent):
        reasons = Counter(r for _, r in recent if r)
        if reasons:
            top, n = reasons.most_common(1)[0]
            tail = f"most common reason ({n}/15): {top!r}"
        else:
            tail = "no reason recorded on any of them"
        out.append("verdict inflation: the last 15 triage answers are all "
                   "manual/skip — the outside brain has stopped deciding "
                   f"({tail}); check the brain, not the scope")
    # ---- campaign feedback (M7.5): the three findings ride the same list,
    # so the risk work order carries them like every other finding, and the
    # outside brain decides whether to move the script. All three are quiet
    # without a declared [campaign] id (the pack rule: silence is not
    # somebody else's fact).
    cid = campaign.declared_id(cfg)
    if cid:
        for item in campaign.fatigue(cfg, cid):
            out.append(f"campaign fatigue: angle '{item['angle']}' is at "
                       f"{item['used']} posts, past its budget of "
                       f"{item['budget']} — the repetition curve is an "
                       f"inverted U, so move this deployment to a fresher "
                       f"angle or raise [budget] on purpose")
        poll = campaign.pollution(cfg, cid)
        for pair in poll["pairs"][:3]:
            out.append(f"template signature: {pair['a'][-12:]} and "
                       f"{pair['b'][-12:]} posted at similarity "
                       f"{pair['sim']:.2f} (over {poll['max_sim']:.2f}) — "
                       f"the matrix is sounding like one voice")
        if poll["share_over"]:
            out.append(f"bot share: this campaign's posts are "
                       f"{poll['share'] * 100:.0f}% of the baseline "
                       f"discussion, over the ceiling "
                       f"{poll['max_share'] * 100:.0f}% — too many voices "
                       f"dilute their own signal")
    # ---- consent: the switch that decides whether anything leaves ---------
    cs = consent_mod.state_of(cfg, st)
    if cs["dry_run"]:
        out.append(f"consent: {cs['why']}"
                   + (f" — {cs['command']}" if cs["command"] else ""))
    elif cs["pending"]:
        guarded = [c for c in cs["changed"] if c["guarded"]]
        out.append(f"consent: {len(guarded) or len(cs['changed'])} "
                   f"setting(s) changed since a person agreed; sends are held "
                   f"until you read the difference (`%PROG% consent show`)")
    if not cs["required"]:
        out.append("consent: [consent] require = false — the ledger is off, "
                   "so settings can change with nobody agreeing (`%PROG% consent "
                   "show` still prints what is in force)")
    if getattr(cfg, "no_send", False):
        out.append("dry run: [write] no_send = true — the whole pipeline "
                   "rehearses and nothing is "
                   f"{packs.nouns()['send_past']} (`%PROG% config unset "
                   "write.no_send` when you mean it)")
    # ---- retention: the part of a deployment that quietly grows ----------
    forced, size = upkeep.over_budget(cfg)
    mb, cap = 1048576.0, float(cfg.retention.get("max_db_mb", 0) or 0)
    if forced:
        out.append(f"state/facebook.db is over [retention] max_db_mb "
                   f"({size / mb:.0f} MiB of {cap:.0f}): `%PROG% db prune "
                   f"--dry-run` shows what would go")
    elif cap and size > 0.8 * cap * mb:
        out.append(f"state/facebook.db is at {size / mb:.0f} MiB of the "
                   f"{cap:.0f} MiB you allowed (`%PROG% db tables` says where it "
                   f"went, `%PROG% db prune --dry-run` says what would go)")
    if size > 8 * mb and all(int(cfg.retention.get(k, 0) or 0) == 0
                             for k in ("events_days", "drafts_days",
                                       "audit_days")):
        out.append("every [retention] knob is 0 (keep forever), so the "
                   "database can only grow: `%PROG% config set "
                   "retention.events_days 30` keeps the skeleton rows and "
                   "drops the raw payloads")
    return out


def open_risk_order(st, cfg, items):
    """A risk order is the brain's job ticket for findings; keep at most one
    open at a time and refresh its payload instead of stacking."""
    if not items:
        return None
    existing = [o for o in st.orders(kind="risk", status="open", limit=5)]
    payload = {"findings": items}
    if existing:
        st.reopen_order(existing[0]["id"], payload,
                        int(existing[0].get("attempt") or 1), "")
        return existing[0]["id"]
    oid, created = st.open_order("risk", None, payload)
    if created:
        flow.mirror(cfg, "task_open", order_id=oid, kind="risk",
                    findings=items[:6])
    return oid


# ------------------------------------------------------------------- digest
def digest_text(cfg, st, readers=None, pacer=None):
    c = st.stats()
    ev, drafts, orders = c.get("events", {}), c.get("drafts", {}), \
        c.get("work_orders", {})
    today = st.today_str()
    sent = drafts.get("sent", 0)
    snap = pacer.snapshot() if pacer else {}
    cap = snap.get("daily_comment_cap", cfg.limits.daily_comment_cap)
    used = int(cap) - int(snap.get("budget_left_today", 0))
    cv = snap.get("gap_audit_cv")
    cv_txt = f"{cv:.2f}" if cv else "n/a"
    lines = [
        f"%PROG% daily digest {today} (persona {st.kv_get('persona') or '?'}, "
        f"identity {cfg.identity})",
        f"  events: {sum(ev.values())} total "
        f"({ev.get('sent', 0)} sent, {ev.get('manual', 0)} waiting for a "
        f"human, {ev.get('needs_human', 0)} needs_human, "
        f"{ev.get('expired', 0)} expired unanswered)",
        f"  drafts: {drafts.get('pending', 0)} awaiting approval, "
        f"{drafts.get('queued', 0)} queued, {sent} sent, "
        f"{drafts.get('rejected', 0)} rejected, "
        f"{drafts.get('needs_human', 0)} pipeline-blocked",
        f"  work orders: {orders.get('open', 0)} open, "
        f"{orders.get('done', 0)} done, {orders.get('failed', 0)} failed",
        f"  today: {used} of {cap} actions used; send-gap CV {cv_txt}",
        f"  containers: {len([x for x in st.containers(enabled_only=False)])} "
        f"({len(st.containers())} patrolled), notables: "
        f"{notables.summary(st) or 'empty'}",
    ]
    pend = pending_payload(st, limit=3)
    for p in pend:
        lines.append(f"  awaiting approval #{p['draft_id']}: "
                     f"{p['text'][:70]} [{', '.join(p['reasons'])}]")
    unack = len(notify.pending(st))
    if unack:
        lines.append(f"  {unack} notification(s) not yet delivered/acked")
    return "\n".join(lines)


def digest_maybe(cfg, st, readers=None, pacer=None, force=False, now=None):
    """Queue the daily summary once, at [digest] hour (or --force)."""
    now = now or time.time()
    if not (cfg.digest.get("enabled", True) or force):
        return None
    stamp = st.today_str(now)
    if not force and stamp == st.kv_get("digest_last_day"):
        return None
    import datetime
    from zoneinfo import ZoneInfo
    try:
        # [digest] hour is a wall-clock hour in the CONFIGURED zone: a folder
        # copied onto a UTC box still owes its digest at 21:00 Taipei, not at
        # 21:00 UTC (five in the morning local, after the day has started)
        now_dt = datetime.datetime.fromtimestamp(
            now, ZoneInfo(cfg.tz) if cfg.tz else None)
    except Exception:
        return None
    if not force and now_dt.hour < int(cfg.digest.get("hour", 21)):
        return None
    text = digest_text(cfg, st, readers, pacer)
    nid, created = notify.queue(st, "digest", text)
    st.kv_set("digest_last_day", stamp)
    return nid
