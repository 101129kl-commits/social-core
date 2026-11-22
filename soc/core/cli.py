"""fb2 — one command, one database, no brain of its own.

The hot path of a day is FOUR commands, and this file is deliberately the
only one an agent in a round has to read:

    fb2 step                     # patrol + send due + hand you the jobs
    fb2 answer 12 --verdict ...  # or --text "..." on a gen order
    fb2 ok 7 | fb2 no 7          # approve / reject what the gate held back
    fb2 ack                      # "I delivered the notifications"

Setup and account hygiene (init/doctor/login/scope/persona/notable/goal/
x-probe) live in soc/core/verbs_setup.py — same database, same flags, but out of
the round's way.

Deliberately absent: --route (providers are bound per purpose in config),
--persona-per-send (a persona is a person, not a flag), a verb that
"auto-fixes" a human problem (checkpoint, 確認, unverified DOM), and any
verb that calls a model. The model lives outside, on purpose.
"""

import argparse
import json
import sys

from . import __version__, flow, notify, observe, packs, verbs_data, verbs_setup
from .lock import LockHeld
from .step import App
from .util import die, trunc


def _show(a, obj, *lines):
    """Every verb speaks both: --json for an agent, prose for a human."""
    if getattr(a, "json", False):
        print(json.dumps(obj, ensure_ascii=False, indent=1, default=str))
    else:
        for ln in lines:
            print(ln)


# ------------------------------------------------------------- the daily loop
def cmd_step(app, a):
    if not a.no_lock:
        app.acquire(role="step")          # a second round would double tempo
    try:
        out = app.round(scout=not a.no_scout, drain=not a.no_drain,
                        max_actions=a.max, json_out=a.json)
    finally:
        app.release()
    # exit 5 = read budget gone (the old fb-personal exit code): the caller
    # must stop patrolling today, not retry the round.
    return 5 if (out.get("scout") or {}).get("stop_kind") == "budget" else 0


def cmd_watch(app, a):
    app.watch(cycles=a.cycles, cycle_cap_s=a.cycle_cap, json_lines=a.json,
              scout=not a.no_scout)
    return 0


def cmd_tasks(app, a):
    rows = flow.tasks(app.st, app.cfg, kind=a.kind, limit=a.limit)
    _show(a, {"tasks": rows},
          *([flow.order_line(p) for p in rows]
            or ["(no open work orders — fb2 step will find some)"]))
    return 0


def cmd_answer(app, a):
    r = flow.answer(app.st, app.cfg, app.writers, a.order_id,
                    verdict=a.verdict, text=a.text, reason=a.reason,
                    notable_status=a.notable_status,
                    notable_category=a.notable_category,
                    notable_confidence=a.confidence, evidence=a.evidence)
    data = dict(r.data or {})
    extra = ""
    if data.get("draft_id"):
        extra = f" (draft #{data['draft_id']})"
    elif data.get("gen_order"):
        extra = f" (gen order #{data['gen_order']})"
    elif data.get("order_id"):
        extra = f" (order #{data['order_id']})"
    _show(a, {"ok": r.ok, "rc": r.rc, "msg": r.msg, "data": data},
          f"{'' if r.ok else '! '}{r.msg}{extra}")
    if not a.json:
        for b in data.get("blockers") or []:
            print(f"  blocker: {b}")
        for f in data.get("findings") or []:
            print(f"  finding: {f}")
        if data.get("queued"):
            print(f"  queued action #{data['action_id']}: it goes out on the "
                  f"pacer's schedule, not immediately")
    return r.rc


def cmd_pending(app, a):
    rows = observe.pending_payload(app.st)
    force_ok = bool(app.cfg.gate.get("allow_block_override", True))
    lines = []
    for p in rows:
        # One header line, then who stopped it, then what to do about it. The
        # `status` is printed because the set this verb lists is wider than "the
        # gate held it" now: a draft the text pipeline refused, or the send layer,
        # or the platform itself, is one identical job for whoever has to act (M0.2
        # ④), and a verb that lists only part of that set is how a system that never
        # loses an answer still gets blamed for losing one.
        lines += [f"#{p['draft_id']} ({p['waiting_s'] // 3600}h, "
                  f"{p['status']}) {p['text']}",
                  f"    author {p['author'] or '?'} · {p['url'] or ''}"]
        if p.get("blocked"):
            # the platform, not an operator's brake: no `[[rule]]` cancels this and
            # what satisfies it is different text, so the row says which check spoke
            # and what it asked for instead of making a human read a reason string
            # that was written for a different kind of no.
            lines += [f"    ! the platform refuses this text as written: "
                      f"{', '.join(p['block_atoms'])}",
                      f"      what it wants: {p['block_fix']}",
                      f"    -> fb2 ok {p['draft_id']} --edit \"...\" to rewrite "
                      f"it yourself (back through the pipeline and this check), "
                      f"or fb2 no {p['draft_id']} --reason \"...\" to send the "
                      f"job back to the writer with the measurement in hand"]
            if force_ok:
                lines.append(f"      ... or fb2 ok {p['draft_id']} --force if "
                             f"you know better than the site this time "
                             f"(recorded; [gate] allow_block_override = false "
                             f"turns that off)")
        else:
            lines += [f"    gate: {', '.join(p['reasons']) or '(none given)'}",
                      f"    -> fb2 ok {p['draft_id']} [--edit \"...\"] or "
                      f"fb2 no {p['draft_id']} --reason \"...\""]
        if p.get("note"):
            lines.append(f"    note: {p['note']}")
        lines.append(f"    -> fb2 trace d{p['draft_id']} for the whole story")
    _show(a, {"pending": rows},
          *(lines or ["(nothing waiting for approval)"]))
    return 0


def cmd_ok(app, a):
    r = flow.approve(app.st, app.cfg, app.writers, a.draft_id, edit=a.edit,
                     force=a.force)
    _show(a, {"ok": r.ok, "rc": r.rc, "msg": r.msg, "data": r.data}, r.msg)
    if not a.json:
        for b in (r.data or {}).get("blockers") or []:
            print(f"  blocker: {b}")
    return r.rc


def cmd_no(app, a):
    r = flow.reject(app.st, app.cfg, a.draft_id, reason=a.reason)
    _show(a, {"ok": r.ok, "rc": r.rc, "msg": r.msg, "data": r.data}, r.msg)
    return r.rc


def cmd_ack(app, a):
    n = notify.ack(app.st, ids=a.ids or None, all_=a.all)
    _show(a, {"acked": n},
          f"acked {n} notification(s)"
          + ("" if n else " (none were pending)"))
    return 0


# ------------------------------------------------------------------- looking
def cmd_status(app, a):
    d = observe.status(app.cfg, app.st, app.readers, app.writers, app.pacer)
    pr = "; ".join(d["persona"]["problems"])
    lines = [f"fb2 {d['version']} · identity {d['identity']} "
             f"({d['identity_kind']})",
             f"  config: {d['paths']['state'].rsplit('/', 1)[0]}/config "
             f"| db: {d['paths']['db']}",
             f"  persona: {d['persona']['id'] or '(none)'} "
             f"{d['persona']['brief']}" + (f"  PROBLEMS: {pr}" if pr else ""),
             f"  goal: {trunc(d['persona']['goal'] or '(unset)', 90)}",
             f"  read:  {d['read_bindings']}",
             f"  write: {d['write_bindings']}",
             f"  counts: {json.dumps(d['counts'], ensure_ascii=False)}",
             f"  read budget left today: {d['read_budget_left']} "
             f"{d['read_stop_reason'] or ''}",
             f"  pending drafts: {len(d['pending_drafts'])}, unacknowledged "
             f"notifications: {len(d['unacknowledged'])}",
             f"  notables: {d['notable_summary'] or '(empty)'}"]
    if d.get("pacer"):
        p = d["pacer"]
        lines.append(f"  pacing: paused={p['paused']} "
                     f"({p['pause_reason'] or 'no reason set'}), "
                     f"median gap {p['median_gap_s']}s, cap "
                     f"{p['daily_comment_cap']}/day ({p['budget_left_today']} "
                     f"left), send-gap CV {p['gap_audit_cv']}")
        lines.append(f"  queue: {p['queue'] or '(empty)'}")
    for c in d["scope"]:
        lines.append(f"  scope #{c['id']}: {c['key']} [{c['kind']}, "
                     f"{'on' if c['enabled'] else 'OFF'}, risk={c['risk']}] "
                     f"last rows={c['last_rows']} {c['last_error'] or ''}")
    for name, h in (d.get("read_providers") or {}).items():
        lines.append(f"  read/{name}: {'ok' if h.get('ok') else 'PROBLEMS: '}"
                     f"{'; '.join(h.get('problems') or [])}")
    for name, h in (d.get("write_providers") or {}).items():
        lines.append(f"  write/{name}: {'ok' if h.get('ok') else 'PROBLEMS: '}"
                     f"{'; '.join(h.get('problems') or [])}")
    for prob in d["config_problems"]:
        lines.append(f"  config problem: {prob}")
    _show(a, d, *lines)
    return 1 if d["config_problems"] or d["persona"]["problems"] else 0


def cmd_trace(app, a):
    d = observe.trace(app.st, a.target)
    if not d.get("found"):
        die(f"nothing found for {a.target} (an event id, or e42/d7/a7)", 1)
    lines = []
    ev = d.get("event") or {}
    if ev:
        lines += [f"event #{ev['id']} {ev.get('kind')} [{ev.get('status')}] "
                  f"{ev.get('author') or ''}",
                  f"  {trunc(ev.get('text') or '', 200)}",
                  f"  {ev.get('url') or ''}"
                  f"{' ext=' + str(ev.get('external_id')) if ev.get('external_id') else ''}",
                  f"  container {(d.get('container') or {}).get('key') or '(none)'}"]
    if d.get("notables"):
        n = d["notables"]
        lines.append(f"  notable: {n.get('status')} "
                     f"{n.get('category') or ''} "
                     f"{trunc(n.get('evidence') or '', 100)}")
    for o in d.get("orders") or []:
        lines.append(f"  order #{o['id']} {o['kind']} [{o['status']}] "
                     f"{trunc(json.dumps(o.get('payload') or {}, ensure_ascii=False), 150)}")
    for dr in d.get("drafts") or []:
        lines.append(f"  draft #{dr['id']} [{dr['status']}] gate={dr['gate']} "
                     f"action={dr.get('action_id') or '-'}: "
                     f"{trunc(dr.get('text') or '', 110)} "
                     f"[{dr.get('reasons') or ''}]")
    if d.get("action"):
        act = d["action"]
        lines.append(f"  action #{act.get('id')} [{act.get('status')}] "
                     f"{act.get('attempts')} attempt(s) "
                     f"{trunc(act.get('error') or act.get('result') or '', 150)}")
    for n in d.get("notifications") or []:
        lines.append(f"  notify #{n['id']} {n['kind']} [{n['status']}]")
    for ln in (d.get("work_log") or [])[-14:]:
        lines.append(f"  work: "
                     f"{trunc(json.dumps(ln, ensure_ascii=False, default=str), 170)}")
    _show(a, d, *lines)
    return 0


def cmd_risk(app, a):
    items = app.findings()
    oid = observe.open_risk_order(app.st, app.cfg, items)
    lines = (["no findings — the risk officer is satisfied"] if not items
             else [f"{len(items)} finding(s):"] + [f"  - {x}" for x in items]
                   + ([f"-> fb2 answer {oid} --reason \"what you did about "
                       f"it\"" if oid else ""]))
    _show(a, {"findings": items, "risk_order": oid}, *lines)
    return 0


def cmd_digest(app, a):
    nid = observe.digest_maybe(app.cfg, app.st, app.readers, app.pacer,
                               force=a.force)
    text = observe.digest_text(app.cfg, app.st, app.readers, app.pacer)
    _show(a, {"digest": text, "notification_id": nid, "forced": a.force}, text)
    return 0


def cmd_pause(app, a):
    app.pacer.pause(a.reason or "paused by operator")
    _show(a, {"paused": True, "reason": app.pacer.pause_reason()},
          f"paused: {app.pacer.pause_reason()}",
          "  reads, jobs and drafts keep working; nothing gets sent until "
          "`fb2 resume`")
    return 0


def cmd_resume(app, a):
    app.pacer.resume()
    _show(a, {"paused": False},
          "resumed: pause flag, cooldown and retry backoff cleared — the "
          "next round sends what is due")
    return 0


# ------------------------------------------------------------------ plumbing
def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    g = common.add_argument_group("deployment (no absolute paths: the repo "
                                  "locates itself)")
    # SUPPRESS, not None: these flags are legal before AND after the verb, and
    # an argparse subparser writes its own defaults over whatever the parent
    # parsed — with a plain default, `fb2 --config x step` silently fell back
    # to the repo config. main() fills the missing attributes.
    g.add_argument("--config", default=argparse.SUPPRESS,
                   help="config.toml to use (default: this repo's "
                        "config/config.toml, or $SOC_HOME)")
    g.add_argument("--state", default=argparse.SUPPRESS,
                   help="state dir (default: this repo's state/)")
    g.add_argument("--data", default=argparse.SUPPRESS,
                   help="data dir (default: this repo's data/)")
    g.add_argument("--no-send", dest="no_send", action="store_true",
                   default=argparse.SUPPRESS,
                   help="dry run: patrol, judge, gate, queue and pace, but "
                        "never click send")
    g.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="machine-readable output")
    ap = argparse.ArgumentParser(
        prog="fb2", parents=[common],
        description="Facebook engagement core: deterministic tooling; the "
                    "intelligence comes from outside. Daily loop: `fb2 step` "
                    "-> `fb2 answer` -> `fb2 ok|no` -> `fb2 ack`.")
    ap.add_argument("--version", action="version", version=f"fb2 {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="verb")

    def v(name, fn, help_txt, *flags):
        p = sub.add_parser(name, parents=[common], help=help_txt)
        for flag in flags:
            # normalise the three shapes used below: (name, spec),
            # ((name, spec),) and (positional_name,)
            if isinstance(flag, str):
                flag = (flag, {})
            elif len(flag) == 1:
                inner = flag[0]
                while isinstance(inner, tuple) and len(inner) == 1:
                    inner = inner[0]
                flag = (inner if isinstance(inner, tuple) else (inner, {}))
            p.add_argument(*flag[:-1], **flag[-1])
        p.set_defaults(func=fn)
        return p

    v("step", cmd_step, "one round: read the scope, send what is due, tell "
      "you what needs answering",
      (("--no-scout", {"action": "store_true", "help": "skip the read side "
                                                      "(jobs and sends only)"}),),
      (("--no-drain", {"action": "store_true", "help": "do not send anything "
                                                      "this round"}),),
      (("--max", {"type": int, "help": "at most N sends this round"}),),
      (("--no-lock", {"action": "store_true", "help": "run anyway while "
                                                     "another round holds "
                                                     "the lock (doubles "
                                                     "tempo)"}),))
    v("watch", cmd_watch, "round after round until Ctrl-C (holds the lock, so "
      "step refuses to overlap)",
      (("--cycles", {"type": int, "help": "stop after N rounds"}),),
      (("--cycle-cap", {"type": float, "default": 900.0, "help": "max seconds "
                                                                 "asleep "
                                                                 "between "
                                                                 "rounds"}),),
      (("--no-scout", {"action": "store_true"}),))
    v("tasks", cmd_tasks, "the open work orders (jobs for the outside brain)",
      (("--kind", {"choices": list(flow.ORDER_KINDS)}),),
      (("--limit", {"type": int, "default": 20}),))
    v("answer", cmd_answer, "answer one work order — this is how the outside "
      "model talks to the core",
      (("order_id", {"type": int}),),
      (("--verdict", {"choices": list(flow.VERDICTS), "help": "triage order: "
                                                              "what to do "
                                                              "with this "
                                                              "event"}),),
      (("--text", {"help": "gen order: the comment itself (raw output of the "
                           "model)"}),),
      (("--reason", {"help": "why — the operator sees this in the digest and "
                             "in trace"}),),
      (("--notable-status", {"choices": list(flow.NOTABLE_STATUSES)}),),
      (("--notable-category", {"help": "e.g. 政治人物, 演員"}),),
      (("--confidence", {"type": float, "default": 0.0}),),
      (("--evidence", {"help": "how you know — required to confirm a notable"}),)),
    v("pending", cmd_pending, "drafts the gate is holding for a human")
    v("ok", cmd_ok, "approve a held draft (it enters the paced queue)",
      (("draft_id", {"type": int}),),
      (("--edit", {"help": "approve with this text instead (it goes back "
                           "through the pipeline)"}),),
      (("--force", {"action": "store_true", "help": "approve even though a "
                                                    "risk finding says "
                                                    "don't — or even though the "
                                                    "platform itself refuses the "
                                                    "text as written (M0.2 ④); "
                                                    "the override is recorded on "
                                                    "the draft and in the "
                                                    "notification, and a "
                                                    "deployment can make the "
                                                    "site's rule absolute with "
                                                    "[gate] "
                                                    "allow_block_override = "
                                                    "false"}),))
    v("no", cmd_no, "reject a draft (reopens the gen order with your reason "
      "as the rewrite instruction)",
      (("draft_id", {"type": int}),), (("--reason", {}),))
    v("ack", cmd_ack, "confirm you (the agent) delivered the notifications",
      (("--all", {"action": "store_true"}),),
      (("--ids", {"nargs": "*", "type": int, "default": []}),))
    v("status", cmd_status, "one snapshot of everything (the surface a "
      "dashboard would render)")
    v("trace", cmd_trace, "the whole story of one event/draft/action — who "
      "decided what, and why",
      (("target", {"help": "42, e42, d7 or a7"}),))
    v("risk", cmd_risk, "ask the risk officer (data only: acting is your call)")
    v("digest", cmd_digest, "today's summary as text",
      (("--force", {"action": "store_true", "help": "send outside the digest "
                                                    "hour too"}),))
    v("pause", cmd_pause, "stop sending; reads and jobs keep running",
      (("--reason", {"default": "paused by operator"}),))
    v("resume", cmd_resume, "clear pause/cooldown/backoff and continue")

    verbs_setup.register(sub, common)
    verbs_data.register(sub, common)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    # the deployment flags are SUPPRESS-defaulted (see build_parser): fill in
    # what neither parser position was given, once, here.
    for key, value in (("config", None), ("state", None), ("data", None),
                       ("json", False), ("no_send", False)):
        if not hasattr(args, key):
            setattr(args, key, value)
    if getattr(args, "no_send", False):
        args.no_send = True
    try:
        app = App(args.config, args.state, args.data,
                  no_send=True if getattr(args, "no_send", False) else None)
    except (ValueError, OSError) as e:
        die(f"cannot start: {e}", 1)
    try:
        return int(args.func(app, args) or 0)
    except packs.PackError as e:
        # `[platform] id` selects the vocabulary the whole tool reads targets
        # with, so a typo or a pack that cannot load fails every verb at once.
        # One line naming the alternatives is what an operator needs; a Python
        # traceback is what a cron log looks like, and it hides the fix.
        die(str(e), 1)
    except LockHeld as e:
        die(str(e), 1)
    except KeyboardInterrupt:
        print("(interrupted)", file=sys.stderr)
        return 1
    finally:
        app.close()


if __name__ == "__main__":
    raise SystemExit(main())
