"""facebook — one command, one database, no brain of its own.

The hot path of a day is FOUR commands, and this file is deliberately the
only one an agent in a round has to read:

    facebook step                     # patrol + send due + hand you the jobs
    facebook answer 12 --verdict ...  # or --text "..." on a gen order
    facebook ok 7 | facebook no 7          # approve / reject what the gate held back
    facebook ack                      # "I delivered the notifications"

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

from . import (__version__, dialect, flow, ledger, notify, observe, packs, result,
               util, verbs_data, verbs_setup)
from .config import ConfigError
from .lock import LockHeld
from .step import App, round_result
from .util import die, trunc


_show = dialect.show
# One printer for the whole CLI: `cli._show`, `verbs_setup._show` and
# `dialect.show` are the same object, and `tests/test_core_result.py` asserts it.
# The shape decision belongs to the voice in force (`dialect.payload_for`), not to
# the verb and not to this file — no verb may each learn another `if`, and the
# three copies that existed before ⑤ had already begun to answer "what does
# --json mean?" in two different ways.
#
# A verb that prints a domain payload of its own (`status`, `pending`, a finished
# round) passes `res=` — the result it is about to return — so that a wrapping
# voice's envelope agrees with the exit code the same run produces. That
# disagreement used to be real: `status --json` printed a healthy-looking body and
# then exited 1, because the print and the number were two separate decisions.


# ------------------------------------------------------------- the daily loop
def cmd_step(app, a):
    if not a.no_lock:
        app.acquire(role="step")          # a second round would double tempo
    try:
        out = app.round(scout=not a.no_scout, drain=not a.no_drain,
                        max_actions=a.max, json_out=a.json,
                        briefing_on=not a.no_briefing)
    finally:
        app.release()
    # ⑤: the number is no longer picked here. `step.round_result()` reads that
    # nested field once, for the printer and for the exit code together, and the
    # dialect table turns the core answer into 5 for facebook or into rc 1 plus a
    # `next_action` for PTT. Renaming a scout field used to be able to turn rc 5
    # into a silent rc 0 from here; now it has to pass through one function and
    # one table, both of which are tested.
    return round_result(out)


def cmd_watch(app, a):
    app.watch(cycles=a.cycles, cycle_cap_s=a.cycle_cap, json_lines=a.json,
              scout=not a.no_scout, briefing_on=not a.no_briefing)
    return 0


def cmd_tasks(app, a):
    rows = flow.tasks(app.st, app.cfg, kind=a.kind, limit=a.limit)
    _show(a, {"tasks": rows},
          *([flow.order_line(p) for p in rows]
            or ["(no open work orders — %PROG% step will find some)"]))
    return 0


def cmd_answer(app, a):
    r = flow.answer(app.st, app.cfg, app.writers, a.order_id,
                    verdict=a.verdict, text=a.text, reason=a.reason,
                    notable_status=a.notable_status,
                    notable_category=a.notable_category,
                    notable_confidence=a.confidence, evidence=a.evidence,
                    sentiment=a.sentiment, intensity=a.intensity)
    data = dict(r.data or {})
    extra = ""
    if data.get("draft_id"):
        extra = f" (draft #{data['draft_id']})"
    elif data.get("gen_order"):
        extra = f" (gen order #{data['gen_order']})"
    elif data.get("order_id"):
        extra = f" (order #{data['order_id']})"
    # ⑤: the payload is no longer assembled here. The verb hands back its result
    # and the voice in force decides the shape, which is what lets `answer`
    # speak three accents without three dialects of if-statements — and it is why
    # the facebook payload keeps `{ok, rc, msg, data}`: the voice adds keys, it does
    # not rename or re-nest what an existing reader already parses.
    _show(a, r, f"{'' if r.ok else '! '}{r.msg}{extra}")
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
                      f"    -> %PROG% ok {p['draft_id']} --edit \"...\" to rewrite "
                      f"it yourself (back through the pipeline and this check), "
                      f"or %PROG% no {p['draft_id']} --reason \"...\" to send the "
                      f"job back to the writer with the measurement in hand"]
            if force_ok:
                lines.append(f"      ... or %PROG% ok {p['draft_id']} --force if "
                             f"you know better than the site this time "
                             f"(recorded; [gate] allow_block_override = false "
                             f"turns that off)")
        else:
            lines += [f"    gate: {', '.join(p['reasons']) or '(none given)'}",
                      f"    -> %PROG% ok {p['draft_id']} [--edit \"...\"] or "
                      f"%PROG% no {p['draft_id']} --reason \"...\""]
        if p.get("note"):
            lines.append(f"    note: {p['note']}")
        lines.append(f"    -> %PROG% trace d{p['draft_id']} for the whole story")
    res = result.ok(verb="pending", data={"pending": rows},
                    reason="done_listed" if rows else "done")
    _show(a, {"pending": rows},
          *(lines or ["(nothing waiting for approval)"]), res=res)
    # ⑤: `pending` always exits fine, and that is not the same claim as "nothing
    # is waiting" — the verb exists because people owe something. facebook needs rc 0
    # for a listing (a listing is not a failure), so the waiting travels as
    # `human_job` in the neutral voice rather than as an exit code, and the
    # question "is anything waiting for a human?" now has one place to be
    # answered from instead of six different payload shapes.
    return res


def cmd_ok(app, a):
    r = flow.approve(app.st, app.cfg, app.writers, a.draft_id, edit=a.edit,
                     force=a.force)
    _show(a, r, r.msg)
    if not a.json:
        for b in (r.data or {}).get("blockers") or []:
            print(f"  blocker: {b}")
    return r


def cmd_no(app, a):
    r = flow.reject(app.st, app.cfg, a.draft_id, reason=a.reason)
    _show(a, r, r.msg)
    return r


def cmd_ack(app, a):
    n = notify.ack(app.st, ids=a.ids or None, all_=a.all)
    _show(a, {"acked": n},
          f"acked {n} notification(s)"
          + ("" if n else " (none were pending)"))
    return 0


# ------------------------------------------------------------------- looking
def _status_result(d, verb="status"):
    """What `status` is answering, decided once and used twice.

    Before ⑤, the print and the exit code were separate decisions: the body of
    the payload said nothing about the deployment being broken, and the rc said
    "1" for two different problems. One function means the printed envelope, the
    returned result, and any caller that pipes this into a dashboard cannot
    disagree with each other, and the reason code (`deployment_broken`) says what
    the number alone never could.
    """
    problems = list(d.get("config_problems") or []) + list(
        (d.get("persona") or {}).get("problems") or [])
    if problems:
        return result.soft("deployment_broken", "; ".join(problems), data=d,
                           verb=verb,
                           next_action=result.next_action(
                               dialect.prog(), "doctor",
                               why="the punch list, in the order that fixes "
                                   "things"))
    return result.ok(data=d, verb=verb)


def cmd_status(app, a):
    d = observe.status(app.cfg, app.st, app.readers, app.writers, app.pacer)
    # What this deployment saw when it tried to register in the shared ledger.
    # `shared_view` can only read the file, so on its own it reports "nothing
    # registered yet" — true, but incomplete: when the file could not be opened
    # at all, the reason lives in the registration, and hiding it would leave an
    # operator looking at a shared view that quietly under-reports how many
    # deployments this machine runs.
    reg = getattr(app, "ledger_registration", None)
    if reg is not None:
        d["shared_ledger"]["registration"] = reg
        if reg.get("note"):
            d["shared_ledger"]["note"] = reg["note"]
    pr = "; ".join(d["persona"]["problems"])
    lines = [f"%PROG% {d['version']} · identity {d['identity']} "
             f"({d['identity_kind']})",
             f"  config: {d['paths']['state'].rsplit('/', 1)[0]}/config "
             f"| db: {d['paths']['db']}",
             f"  persona: {d['persona']['id'] or '(none)'} "
             f"{d['persona']['brief']}" + (f"  PROBLEMS: {pr}" if pr else ""),
             f"  goal: {trunc(d['persona']['goal'] or '(unset)', 90)}",
             f"  read:  {d['read_bindings']}",
             f"  write: {d['write_bindings']}",
             f"  shared:  {len(d['shared_ledger']['deployments'])} deployment(s)"
             f" on this machine, at {d['shared_ledger']['path']}"
             + (f" — {d['shared_ledger']['note']}"
                if d["shared_ledger"]["note"] else ""),
             f"  counts: {json.dumps(d['counts'], ensure_ascii=False)}",
             f"  read budget left today: {d['read_budget_left']} "
             f"{d['read_stop_reason'] or ''}",
             f"  pending drafts: {len(d['pending_drafts'])}, unacknowledged "
             f"notifications: {len(d['unacknowledged'])}",
             f"  notables: {d['notable_summary'] or '(empty)'}"]
    b = d.get("briefing") or {}
    if b.get("enabled"):
        lines.append(f"  briefing: {b.get('fresh_items', 0)} fresh item(s) from "
                     f"{len(b.get('sources') or [])} source(s); next refresh "
                     f"in {int(b.get('next_due_s') or 0)}s"
                     + (f"; last error: {b['last_error']}"
                        if b.get("last_error") else ""))
    else:
        lines.append("  briefing: off (drafts get no live background)")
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
    res = _status_result(d)
    _show(a, d, *lines, res=res)
    # ⑤: the printed envelope and the exit code come from this one value. Before
    # ⑤ they were two separate decisions, and `status --json` could print a
    # healthy-looking body while the process exited 1 — the kind of disagreement
    # a caller can only find by being surprised once.
    return res

def cmd_status_all(app, a):
    """One line per deployment this machine has run, read from its own state.

    This is not a dashboard and not a queue. `docs/DEFERRED-NEXT-ROUND.md` (D3)
    defines the verb as 輪讀輪寫各平台再彙整 — read each platform in turn and
    aggregate — and it rejects a second store of todos on purpose, so there is no
    second state here that could disagree with the first. Whoever wants one
    deployment's own detail still runs `status` inside that deployment; what this
    verb answers is the question only the position above all of them can answer:
    which deployments are on this machine, what each of them agreed to, what they
    spent today, which ones are waiting on a person, and which ones this machine
    can no longer read.

    Two things the shape of the answer depends on, recorded here because neither is
    obvious from the payload. The shared file's absence is reported by the library
    as "not there", which is also what an uncreatable path (its parent is a file)
    looks like; what tells them apart is this deployment's own registration attempt,
    made when the App was built, so its note is merged into `notes` here — exactly
    as `cmd_status` merges it — rather than given a second key for the same fact.
    And the "nothing registered yet" line is only shown when no other note already
    explains an empty list, because telling someone to go re-run verbs in front of a
    corrupt shared file is a wrong instruction, not a harmless one.

    rc: 0 when every registered deployment could be read. When one could not, the
    reason is `deployment_broken` — the same reason `status` uses for a deployment
    that needs a person — because "the database is not where the shared row says it
    is" is not something a caller can retry their way out of, and
    `provider_unavailable` (core rc 3) would promise a backoff that cannot help. An
    empty shared file is rc 0 with a note: nothing registered yet is an answer and
    not a fault, and treating it as a failure would make a fresh machine look broken
    before it has done anything at all.
    """
    verb = getattr(a, "cmd", "status-all")
    d = ledger.cross_status(app.cfg)
    reg_note = (getattr(app, "ledger_registration", None) or {}).get("note") or ""
    if reg_note:
        d["notes"].insert(0, reg_note)
    lines = [f"shared ledger: {d['ledger_path']}  (day {d['day']})"]
    for note in d["notes"]:
        lines.append(f"  note: {note}")
    if not d["registered"] and not d["notes"]:
        # only say "nothing yet" when nothing else explains the empty list: on a
        # corrupt or unreachable shared file that sentence would send an operator
        # off to re-run verbs that cannot help, because the file being absent is
        # how the library reports "never registered", and a path that can never
        # exist (its parent is a file) is also absent. The App's own registration
        # attempt is what tells those two apart, which is why the note above
        # belongs here.
        lines.append("  nothing registered yet: any verb run inside a"
                     " deployment registers it here")
    for e in d["deployments"]:
        own = (e["consent_own"] or {}).get("hash") or ""
        agreed = ("unknown" if not e["readable"]
                  else ("agreed " + own[:12] if own else "not agreed"))
        kinds = ", ".join(f"{k}={v}"
                          for k, v in sorted(e["spend_kinds"].items()))
        lines.append(
            f"  {'*' if e['me'] else ' '} {e['platform'] or '?'} /"
            f" {e['identity'] or '?'}:  consent {agreed};"
            f"  today {e['spend']} sent"
            + (f" ({kinds})" if kinds else "")
            + f";  drafts waiting {e['pending_drafts']}"
            + ("" if e["readable"] else "  UNREADABLE")
            + (f";  its folder: {e['config_path']}"
               if not e["readable"] and e["config_path"] else ""))
    if d["deployments"]:
        lines.append("  (* = the deployment you are standing in)")
    if d["unreadable"]:
        first = next((e for e in d["deployments"] if not e["readable"]), None)
        where = (first or {}).get("config_path") or ""
        res = result.soft(
            "deployment_broken",
            f"{d['unreadable']} of {len(d['deployments'])} registered"
            " deployment(s) could not be read; their numbers are unknown and"
            " not zero",
            data=d, verb=verb,
            next_action=result.next_action(
                "status", "--config",
                f"{where}/config.toml" if where else "",
                why="run any verb inside that deployment once: its shared"
                    " registration then follows the folder it really lives in"))
    else:
        res = result.ok(data=d, verb=verb)
    _show(a, d, *lines, res=res)
    return res




def cmd_ledger(app, a):
    """The shared record itself: what this machine has seen, and what of it is stale.

    `status` answers about one deployment. `status-all` answers about all of them,
    read out of each one's own database. This answers about the record that sits
    above them — which folders this machine has run, when each was last used, what
    each last agreed to, and which of those rows point at something no longer on
    disk. It opens nobody else's database at all, and it reports neither spend nor
    drafts, because those belong to the deployment that counts them: the two verbs
    split the questions precisely so that neither one can become a second source for
    the other's facts.

    Staleness is why this verb exists. `register` never deletes a row and
    `consent_note` never deletes one either — a folder that has moved away stays
    visible instead of vanishing, which is what `docs/deploy.md` promises. The
    promise was true of the file and invisible to a person: the record was designed
    to keep the history, and no verb was willing to show it. So each row here says
    whether its folder and its database still exist, and a consent row that no
    identity row backs is reported as an orphan agreement.

    rc: 0 when the record could be read, even when some of it is stale, and 0 with a
    note when it does not exist yet — nothing registered is an answer, not a fault. A
    record that exists but cannot be read costs rc 1 with `deployment_broken` and
    `human_job`: the subject of this verb IS the record, so no partial answer is left
    to give, and only a person can move or rebuild the file. No `next_action` is
    offered, because no verb clears this and pointing at `doctor` would promise a
    ledger check that is booked for M3-c rather than shipped.

    One asymmetry with `status-all`, stated instead of left to be discovered: there,
    a deployment this machine cannot read is a failure (rc 1), because that verb's
    job is to answer about deployments. Here, a row whose folder is gone is the
    record behaving exactly as designed, so it is a note with rc 0. Two questions,
    two different thresholds for what counts as a failure, both written down where a
    reader can find them rather than in whoever read the output first.

    The timestamps in the payload stay epoch numbers and the prose renders them with
    `util.human_ts` — one source, one renderer. Which of the two the reader sees is
    decided by `--json`, not by the verb.
    """
    verb = getattr(a, "cmd", "ledger")
    if getattr(a, "forget", None):
        out = ledger.forget(app.cfg, a.forget, dry_run=not a.apply)
        lines = [f"shared record: {out['path']}"]
        if out["problem"]:
            lines.append(f"  PROBLEM: {out['problem']}")
            res = result.soft("deployment_broken", out["problem"],
                              data=out, verb=verb, human_job=True)
        else:
            what = "would forget" if out["dry_run"] else "forgot"
            lines.append(f"  {what} {out['deployment']} "
                         f"({out['consents_pruned']} consent row(s) with it)")
            if out["dry_run"]:
                lines.append("dry run: nothing deleted; add --apply to forget it")
            res = result.ok(data=out, verb=verb)
        _show(a, out, *lines, res=res)
        return res
    if getattr(a, "prune", False):
        out = ledger.prune(app.cfg, older_than_days=a.older_than_days,
                           dry_run=not a.apply)
        verb_word = "would prune" if out["dry_run"] else "pruned"
        lines = [f"shared record: {out['path']}"
                 f"{'  PROBLEM: ' + out['problem'] if out['problem'] else ''}"]
        for dep in out["candidates"]:
            lines.append(f"  {verb_word} {dep} (folder gone, idle past "
                         f"{out['older_than_days']}d)")
        for dep in out["orphan_candidates"]:
            lines.append(f"  {verb_word} orphan consent {dep}")
        if out["dry_run"]:
            lines.append("dry run: nothing deleted; "
                         "`ledger --prune --apply` removes the rows above")
        else:
            lines.append(f"removed {len(out['pruned'])} deployment row(s) "
                         f"and {out['consents_pruned']} consent row(s)")
        if out["problem"]:
            res = result.soft("deployment_broken", out["problem"],
                              data=out, verb=verb, human_job=True)
        else:
            res = result.ok(data=out, verb=verb)
        _show(a, out, *lines, res=res)
        return res
    d = ledger.describe(app.cfg)
    reg_note = (getattr(app, "ledger_registration", None) or {}).get("note") or ""
    if reg_note:
        d["notes"].insert(0, reg_note)
    # three states, read from the flags rather than from the prose: the file is
    # there, it is not, or it is there and will not open. An operator who knows
    # they registered needs the third answer said out loud, not buried in a note.
    mark = ("  (it is there, but it will not open)" if d["unreadable"]
            else "  (not there yet: nothing has registered on this machine)"
            if not d["present"] else "")
    lines = [f"shared record: {d['path']}{mark}"]
    for note in d["notes"]:
        lines.append(f"  note: {note}")
    for r in d["rows"]:
        tail = "  FOLDER GONE" if r["folder_gone"] else ""
        if r["db_gone"] and not r["folder_gone"]:
            tail += "  db gone"
        if r["folder_gone"] and r["config_path"]:
            tail += f";  its folder: {r['config_path']}"
        lines.append(f"  {'*' if r['me'] else ' '} {r['platform'] or '?'} /"
                     f" {r['identity'] or '?'}:  last used"
                     f" {util.human_ts(r['last_seen_at'])}{tail}")
    for c in d["consents"]:
        lines.append(
            f"  consent {c['hash'][:12] or 'no-agreement'}"
            f"  noted {util.human_ts(c['noted_at'])}"
            f"  ({c['deployment']})"
            + ("  ORPHAN: no identity row behind it"
               if c["orphan_agreement"] else ""))
    if not d["rows"] and not d["notes"]:
        # only say "nothing registered" when nothing else explains the empty list:
        # an unreadable record also leaves the list empty, and telling an operator
        # that nothing has ever registered here would be the same wrong instruction
        # this tree already refuses to give in `status-all`.
        lines.append("  no deployment has ever registered on this machine")
    else:
        lines.append("  (* = the deployment you are standing in; rows stay "
                     "visible as staleness until `ledger --prune --apply` "
                     "removes long-gone ones)")
    if d["unreadable"]:
        res = result.soft("deployment_broken",
                          "the shared record exists but cannot be read: it may not"
                          " be a database, and waiting will not repair a file",
                          data=d, verb=verb, human_job=True)
    else:
        res = result.ok(data=d, verb=verb)
    _show(a, d, *lines, res=res)
    return res


def cmd_trace(app, a):
    d = observe.trace(app.st, a.target)
    if not d.get("found"):
        die(f"nothing found for {a.target} (an event id, or e42/d7/a7)", 1,
            reason="not_found")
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
                   + ([f"-> %PROG% answer {oid} --reason \"what you did about "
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
          "`%PROG% resume`")
    return 0


def cmd_resume(app, a):
    app.pacer.resume()
    _show(a, {"paused": False},
          "resumed: pause flag, cooldown and retry backoff cleared — the "
          "next round sends what is due")


def cmd_serve(app, a):
    """The dashboard: one page over every deployment, with the real verbs as buttons.

    It is a renderer, not a second loop (`docs/DEFERRED-NEXT-ROUND.md` D2):
    the deployment table is `status-all`'s, and each button runs this same CLI
    in a subprocess against the deployment's own config and state. Ctrl-C
    stops it; nothing is written by the page itself.
    """
    from . import dashboard
    try:
        return dashboard.serve(app.cfg, host=a.host, port=a.port,
                               open_browser=a.open,
                               allow_remote=a.allow_remote)
    except ValueError as e:
        die(str(e), 1, reason="usage_flag")
    return 0


# ------------------------------------------------------------------ plumbing
def _expand_help(parser, prog):
    """Fill `@PROG@` in argparse's own text, recursively.

    `dialect.expand` runs when a verb prints, but `--help` is written by
    argparse before any verb runs. A help literal therefore cannot use
    `%PROG%`: argparse would try to format it as `%(...)s` and fail. It uses
    the `@`-token instead, and this walks the tree once, after construction,
    so every usage line and help paragraph names the command the person typed.
    """
    token = dialect.PROG_TOKEN_HELP

    def fill(value):
        return value.replace(token, prog) if isinstance(value, str) else value

    parser.description = fill(parser.description)
    parser.epilog = fill(parser.epilog)
    for action in parser._actions:
        action.help = fill(action.help)
        choices = getattr(action, "choices", None)
        if isinstance(choices, dict):
            for child in choices.values():
                if hasattr(child, "_actions"):
                    _expand_help(child, prog)
    for group in parser._action_groups:
        group.title = fill(group.title)
        group.description = fill(group.description)


def build_parser(prog="facebook"):
    """The argument tree, named after the command somebody typed.

    `prog` is not cosmetic: it is what every argparse usage line and error
    prefix says, so a person who typed `ptt awnser 7` and got back `facebook:
    error: argument verb…` would reasonably conclude they were in the wrong
    tool — while a healthy `ptt status` had just answered them in PTT's shape.
    Two halves of one command's contract disagreeing is the same silently-wrong-
    direction class this repo keeps meeting (③'s containers, ⑥'s knobs, ⑦'s
    audit clock), so the name in the error line follows the name on the keyboard.
    The module spelling passes nothing and keeps `facebook`, which is why the docs can
    keep writing a daily round as `facebook step` for both of those spellings.
    """
    common = argparse.ArgumentParser(add_help=False)
    g = common.add_argument_group("deployment (no absolute paths: the repo "
                                  "locates itself)")
    # SUPPRESS, not None: these flags are legal before AND after the verb, and
    # an argparse subparser writes its own defaults over whatever the parent
    # parsed — with a plain default, `facebook --config x step` silently fell back
    # to the repo config. main() fills the missing attributes.
    g.add_argument("--config", default=argparse.SUPPRESS,
                   help="config.toml to use (default: this repo's "
                        "config/config.toml, or $SOC_HOME)")
    g.add_argument("--state", default=argparse.SUPPRESS,
                   help="state dir (default: the state/ sibling of the "
                        "config's folder, or this repo's state/)")
    g.add_argument("--data", default=argparse.SUPPRESS,
                   help="data dir (default: this repo's data/)")
    g.add_argument("--no-send", dest="no_send", action="store_true",
                   default=argparse.SUPPRESS,
                   help="dry run: patrol, judge, gate, queue and pace, but "
                        "never click send")
    g.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="machine-readable output")
    # M0.2 ⑤: which accent the output speaks. SUPPRESS like the other
    # deployment flags, because it is legal on either side of the verb and a
    # subparser would otherwise overwrite whatever the parent parsed. The value
    # is not applied here: `main` hands it to `dialect.bind`, which also reads
    # $SOC_DIALECT, `[output] dialect`, and the active pack's own voice, and
    # `status` reports which of those won — because "the JSON changed shape" is
    # only puzzling when nobody can say who chose the shape.
    g.add_argument("--dialect", default=argparse.SUPPRESS, metavar="VOICE",
                   help="output voice: `facebook` (default, the shipped accent), ptt "
                        "(the PTT envelope), or core (neutral: the core's own "
                        "rc, unmapped, with reason_code). The rc mapping lives "
                        "in one table; `@PROG@ config explain output.dialect "
                        "--json` prints it")
    ap = argparse.ArgumentParser(
        prog=prog, parents=[common],
        description="Engagement core: deterministic tooling; the intelligence "
                    "comes from outside, and the platform a run talks to is "
                    "chosen by `[platform] id`. Daily loop: `%s step` -> "
                    "`%s answer` -> `%s ok|no` -> `%s ack`." % (prog, prog,
                                                                prog, prog))
    ap.add_argument("--version", action="version",
                    version=f"{prog} {__version__}")
    ap.error = _remembering_error(ap)    # its message is the best description of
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
      (("--no-briefing", {"action": "store_true", "help": "skip the scheduled "
                                                        "background refresh "
                                                        "(drafts still get the "
                                                        "last collected "
                                                        "items)"}),),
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
      (("--no-scout", {"action": "store_true"}),),
      (("--no-briefing", {"action": "store_true", "help": "skip the scheduled "
                                                        "background refresh "
                                                        "in every round"}),))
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
      (("--evidence", {"help": "how you know — required to confirm a "
                              "notable"}),),
      (("--sentiment", {"type": float, "help": "triage order (optional): your "
                                              "read of this event's sentiment, "
                                              "-1 to 1; stored as a radar "
                                              "sample"}),),
      (("--intensity", {"type": float, "default": 0.0, "help": "how strongly "
                                                               "you hold that "
                                                               "read, 0 to 1"}),)),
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
    v("status-all", cmd_status_all, "every deployment this machine has run,"
      " read from each one's own state — no second store, no second queue")
    v("ledger", cmd_ledger, "the shared record itself: what this machine has"
      " seen, and which of those rows are stale",
      (("--prune", {"action": "store_true",
                    "help": "list rows whose folder is gone and idle past "
                            "--older-than-days (dry run unless --apply)"}),),
      (("--apply", {"action": "store_true",
                    "help": "with --prune/--forget: actually delete"}),),
      (("--forget", {"metavar": "DEPLOYMENT",
                     "help": "unregister one deployment by its key or "
                             "config path (dry run unless --apply)"}),),
      (("--older-than-days", {"type": int, "default": 30}),))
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
    v("serve", cmd_serve, "the visual dashboard: every deployment on one page,"
      " with the same verbs as buttons (local only)",
      (("--host", {"default": "127.0.0.1",
                   "help": "address to listen on (non-loopback needs "
                           "--allow-remote)"}),),
      (("--port", {"type": int, "default": 8765}),),
      (("--open", {"action": "store_true",
                   "help": "open the page in the default browser"}),),
      (("--allow-remote", {"action": "store_true",
                           "help": "allow a non-loopback --host: the page can "
                                   "run verbs on this machine"}),))

    verbs_setup.register(sub, common)
    verbs_data.register(sub, common)
    _expand_help(ap, prog)
    return ap


def _prescan(argv):
    """(voice_or_empty, json_requested) from the layers readable with no config.

    Two situations need a voice before the deployment has one: a usage failure
    (argparse exits before anything is loaded) and a config file that will not
    load at all — in the second case the file that would normally name the voice
    *is* the failure, so the only layers left are the flag and the environment.
    Both callers would otherwise answer in whichever accent happens to be the
    built-in default, which is precisely the "empty document and a guess" problem
    ⑤ was built to remove: a caller that asked for PTT's envelope and typed
    `--json` should get an envelope, not a sentence on stderr.

    Returns an empty voice when nobody asked, so the caller decides: a usage error
    has to produce a number and falls back to facebook's, while `bind` keeps going down
    the normal ladder (config file, script, pack) once the file is readable.
    """
    argv = list(argv or [])
    voice = ""
    for i, tok in enumerate(argv):
        if tok == "--dialect" and i + 1 < len(argv):
            want = str(argv[i + 1]).strip().lower()
            if want in dialect.known():
                voice = want
            break
        if tok.startswith("--dialect="):
            want = tok.split("=", 1)[1].strip().lower()
            if want in dialect.known():
                voice = want
            break
    import os
    if not voice:
        want = (os.environ.get(dialect.ENV_VAR) or "").strip().lower()
        if want in dialect.known():
            voice = want
    return voice, ("--json" in argv or "-j" in argv)


def _prescan_dialect(argv, script_default=None):
    """The voice a usage error should answer in, found without a config load.

    argparse can fail before any of this process knows what its config says, and
    a usage error is exactly the case where the caller most needs the number its
    own contract defines — PTT's rc 4 for a bad argument is a different
    instruction from facebook's rc 1. So look for the only layers that are readable
    without loading anything: the flag itself, then the environment, then the
    console script that was typed (`script_default`, because a script's name is
    known before a single file is read, and leaving it out made `ptt
    no-such-verb` answer in facebook's accent with facebook's 1). Everything else (config
    file, pack) may not even be parseable at this point, and a caller that
    mistyped a verb is not being sent a stack trace about it.
    """
    for want in (_prescan(argv)[0], str(script_default or "").strip().lower()):
        if want in dialect.known():
            return str(want)
    return dialect.FACEBOOK


def _remembering_error(ap):
    """Wrap argparse's `error()` so the message it prints is also on the exception.

    `main` has to turn this failure into a number from the mapping table, and it
    would rather quote what argparse already worked out — the bad verb, and the
    verbs that exist — than invent a second sentence that can drift from the first.
    That is the voice layer's own argument applied one layer down: one thing
    computes the answer, everything else quotes it.

    Only the top-level parser is wrapped. A bad flag *inside* a verb errors on that
    verb's parser, whose `error` is argparse's own, so that case still gets
    argparse's line on stderr and the right number; only the quoted copy on stdout
    falls back to a generic sentence. Chasing every sub-parser would mean patching
    one attribute per verb per build, for a nicety no caller branches on.
    """
    real = ap.error

    def error(message):
        sys.stderr.soc_usage_message = message
        real(message)

    return error


def main(argv=None, *, script_voice=None):
    """One process, one result, one dialect decision.

    `script_voice` is how a console script (`main_facebook`, `main_ptt`, `main_soc` —
    the three names this distribution installs) says "this script speaks this
    accent unless the operator overrode it", without the core or the pack having
    to know which script was typed. `python -m soc.core` passes none, on
    purpose. It sits below the
    flag, the environment and the config file, and above the platform pack — run
    `soc status` on a Facebook deployment and you asked for the neutral shape on
    purpose; setting `[output] dialect` says so louder than the script name.
    """
    # The name on the keyboard is a layer that needs no file, same as the
    # `--dialect` flag and `$SOC_DIALECT` (see the SystemExit handler below, and
    # docs/PROTOCOL.md §3): the voice an answer arrives in, and the name printed
    # in a usage error, must come from the same layers or a `ptt` that answers in
    # PTT's shape while complaining in facebook's is one contract speaking two accents.
    prog = {dialect.FACEBOOK: "facebook", dialect.PTT: "ptt",
            dialect.CORE: "soc"}.get(script_voice, "facebook")
    parser = build_parser(prog)
    if argv is None:
        # `_prescan_dialect(argv)` below has to see the same command line argparse
        # sees. Passing None means argparse reads `sys.argv[1:]` itself, and a
        # prescan of an empty list then reported facebook's number for a PTT caller who
        # typed `--dialect ptt` and mistyped the verb — right shape, wrong
        # contract, and only a run through the real entry point would show it.
        argv = list(sys.argv[1:])
    try:
        args = parser.parse_args(argv)
    except SystemExit as e:
        # argparse's own usage failure exits 2, and 2 is not a core answer: it
        # means "a human has to decide", which is the wrong thing to conclude
        # from typing `facebook awnser 7`. The verb never got to print anything, so
        # this is the one place a number has to come from without a result — and
        # facebook's exit table has never listed a code for a bad verb or flag at all,
        # so 1 is what its own documentation promises.
        if e.code in (0, None):
            raise                        # -h and --version: not a failure
        # `_prescan` returns an empty voice when nobody asked, because its other
        # caller (`bind`) has to keep going down the ladder; a usage error has no
        # ladder to go down and must produce a number, so it takes the resolving
        # helper. Two calls, each with its own documented meaning, beats one tuple
        # whose first half means different things to its two callers — which is how
        # this got it wrong the first time: `rc_for("")` raised inside the handler
        # that exists to stop handlers raising, and facebook's expected 1 came out of a
        # traceback rather than out of the table. What the wiring of the three
        # console scripts then caught was the same bug one layer over: the script's
        # name is *also* a layer that needs no file, so `ptt no-such-verb` printed
        # and exited like facebook (1, one line on stderr) while a healthy `ptt status`
        # answered in PTT's shape — two halves of one script's contract disagreeing,
        # green, exactly the class ⑤/⑥ call a silently wrong direction.
        voice = _prescan_dialect(argv, script_default=script_voice)
        want_json = _prescan(argv)[1]
        # argparse has written its own line to stderr, and that line is the only
        # description of this failure worth reading: it names the bad verb and
        # lists the verbs that exist. What it owed the caller and did not pay is
        # the number, so the number is the only thing added here — plus, for a voice
        # whose failures are read from stdout, that failure in the shape the rest of
        # the run would have used. facebook keeps its old shape exactly: empty stdout, one
        # line on stderr, an exit number.
        # `parse_args` itself raised, so there is no parsed verb to name; argparse's
        # line already names the bad one, which is the part worth quoting.
        rc, line = dialect.usage_failure(
            voice, verb="",
            message=getattr(sys.stderr, "soc_usage_message", ""),
            json_out=want_json)
        # facebook's habit, unchanged: the failure goes to stderr and stdout stays empty,
        # because `facebook status --json | jq` must keep parsing nothing-but-the-answer.
        print(line, file=sys.stdout if dialect.VOICES[voice]["wraps"] else sys.stderr)
        raise SystemExit(rc) from None
    # the deployment flags are SUPPRESS-defaulted (see build_parser): fill in
    # what neither parser position was given, once, here.
    for key, value in (("config", None), ("state", None), ("data", None),
                       ("json", False), ("no_send", False), ("dialect", None)):
        if not hasattr(args, key):
            setattr(args, key, value)
    if getattr(args, "no_send", False):
        args.no_send = True
    dialect.mark()                       # so a voice that reports timing
    # A config that will not load has no voice of its own, because the file that
    # would have named one is the thing that failed. So bind the two layers that
    # need no file before touching the file: `--dialect ptt --json` against a
    # deployment whose `[limits]` value fails its declared choices should get
    # PTT's envelope naming the refusal, not an empty stdout and a sentence on
    # stderr that only a person at a terminal can act on. `bind` below overwrites
    # this with the real ladder (config file, console script, pack) the moment the
    # config is readable, so nothing about a healthy deployment changes.
    _pre_voice, _pre_json = _prescan(argv)
    dialect.bind(None, flag=_pre_voice or None, json_out=_pre_json,
                 script_default=script_voice)
                                        # measures the operation, not the
                                        # interpreter's start-up
    app = None
    try:
        try:
            app = App(args.config, args.state, args.data,
                      no_send=True if getattr(args, "no_send", False) else None)
        except ConfigError as e:
            # The file was read, and one written value cannot be used — a knob of
            # the wrong type, or one outside the choices its registry entry
            # declares. The message goes out verbatim: somebody who has seen this
            # line before has to recognise it instead of reading a wrapper sentence
            # somebody added at a different layer. The reason is `config_type`, which
            # is not a usage error — nobody is asking anything with a command line,
            # the deployment is misconfigured — so both contracts answer with their
            # soft number, and re-running the identical command changes nothing.
            # facebook still prints one line on stderr, exactly as it always did; a voice
            # whose contract is an envelope on stdout finally gets that envelope, with
            # the same words inside it.
            die(str(e), 1, reason="config_type")
        except ValueError as e:
            # The config was read and something in it is wrong — a knob of the
            # wrong type, a value outside its declared choices, a table in the
            # shape the loader cannot use. `config_type` says that plainly to a
            # machine reader, and the platform's own dialect then decides the
            # number: facebook has never had a code for "your file is wrong" beyond 1,
            # so its caller still gets 1, and PTT's contract, which does, gets it.
            # The one line still goes to stderr under facebook, because that is what a
            # person at a terminal reads, and the fix has to be in the line.
            die(f"cannot start: {e}", 1, reason="config_type")
        except OSError as e:
            # a file that cannot be read, a directory that cannot be written: the
            # deployment is not ready, which is `precondition`, not a bad value
            die(f"cannot start: {e}", 1, reason="precondition")
        try:
            dialect.bind(app.cfg, flag=args.dialect, json_out=bool(args.json),
                         script_default=script_voice)
        except dialect.DialectError as e:
            # The voice that was asked for is unusable, and guessing past it is
            # how a machine reader ends up parsing the wrong shape all day. The
            # message names the layers it tried and the voices that exist; the
            # exit code arrives in the accent the *other* layers settled on,
            # because the broken layer cannot be the one that defines a number.
            print(f"! {e}", file=sys.stderr)
            payload = dialect.fault_payload_for(
                result.usage(str(e), reason="usage_value"),
                json_out=bool(args.json))
            if payload is not None:
                print(json.dumps(payload, ensure_ascii=False, indent=1,
                                 default=str))
            return dialect.rc_for(dialect.active(), result.USAGE)
        if dialect.active_problem():
            # A voice written in config.toml or exported for a wrapper script:
            # the person who wrote it is not standing here, so the run carries on
            # in the next usable accent and says so on stderr. stderr is not the
            # payload stream, so a `--json` caller still gets one parseable
            # document, and `status` independently lists the bad value as a config
            # problem. Silence here would be the whole trap: the deployment would
            # answer in a shape nobody chose, all day, looking healthy.
            print(f"! {dialect.active_problem()}", file=sys.stderr)
        try:
            res = result.normalize(args.func(app, args),
                                   verb=getattr(args, "cmd", "") or "")
        except result.Fault as e:
            res = e.result
            res.verb = res.verb or getattr(args, "cmd", "") or ""
        except packs.PackError as e:
            # `[platform] id` selects the vocabulary the whole tool reads targets
            # with, so a typo or a pack that cannot load fails every verb at
            # once. One line naming the alternatives is what an operator needs;
            # a Python traceback is what a cron log looks like, and it hides the
            # fix — and now it also carries a reason code, so the neutral voice
            # can say "the platform itself is unusable" without parsing prose.
            res = result.build("pack_cannot_load", str(e),
                               verb=getattr(args, "cmd", "") or "",
                               next_action=result.next_action(
                                   prog, "status", why="which platform is in "
                                                       "force, and what it could "
                                                       "switch to"))
        except LockHeld as e:
            res = result.build("lock_held", str(e),
                               verb=getattr(args, "cmd", "") or "",
                               next_action=result.next_action(
                                   prog, "status",
                                   why="another round holds the lock; nothing "
                                       "here double-taps the same patrol"))
        except KeyboardInterrupt:
            print("(interrupted)", file=sys.stderr)
            return dialect.rc_for(dialect.active(), result.SOFT)
        if res.rc != result.OK and not dialect.printed():
            # Something stopped the verb before it said anything: a pack that
            # will not load, a lock another round holds, a raised Fault. facebook's
            # habit for those is one line on stderr and an empty stdout, which is
            # fine for a person at a terminal and useless to a caller that asked
            # for JSON and got nothing to parse; the wrapping voices — where a
            # failure envelope on stdout *is* the contract — get theirs here.
            # `dialect.printed()` is how we know a verb did not already answer
            # this in its own words: printing an envelope over a payload that
            # already went out would leave a reader with two documents, and the
            # first one they parse would be the wrong one.
            payload = dialect.fault_payload_for(res, json_out=bool(args.json))
            if payload is not None:
                print(json.dumps(payload, ensure_ascii=False, indent=1,
                                 default=str))
            else:
                print(f"! {res.msg or res.reason}", file=sys.stderr)
        return dialect.exit_code(res)
    finally:
        if app is not None:
            app.close()


# --------------------------------------------------------------- script voices
# The distribution installs three names, and a name is a voice claim made before
# any file is read: `facebook` speaks the shipped accent, `ptt` speaks PTT's frozen
# envelope, `soc` speaks the neutral one (docs/PROTOCOL.md §3). Each wrapper is
# three lines because the ladder itself lives in `dialect.bind`: one ladder for
# all six layers, where six scripts each deciding for themselves is how the two
# halves of one deployment start disagreeing about who wins. A script's voice
# sits under `--dialect`, under `$SOC_DIALECT`, and under a written
# `[output] dialect` — the person typing a flag is standing right there, and a
# line in config.toml is a standing decision about this deployment, so both
# outrank whichever name happened to be typed — and over the platform pack,
# because `soc status` against a Facebook deployment is a deliberate ask for the
# neutral shape. `python -m soc.core` passes no voice of its own, deliberately:
# running a module is not typing a name, so there the config and the pack decide
# the accent, which is exactly what leaves a pack's declared `voice` a job to do.
# Each wrapper takes argv so a test can drive an installed name in-process the
# same way it drives `main`; the installed scripts call it with nothing.


def main_facebook(argv=None):
    """`facebook` — the shipped accent: the verbs this core has, rc 0/1/2/5, and
    domain-shaped payloads — the count is not written here on purpose, because a
    number in prose rots the next time a verb lands and nothing tests it.

    This script's voice is `facebook`, which sits below `--dialect`, `$SOC_DIALECT`
    and `[output] dialect`, and above the platform pack's `voice`. The module
    spelling (`python -m soc.core`) claims no voice of its own on purpose, so
    there the pack is what answers. A usage failure exits this script 1, on
    stderr, with stdout left empty for whatever pipes it.
    """
    return main(argv, script_voice=dialect.FACEBOOK)


def main_ptt(argv=None):
    """`ptt` — PTT's frozen envelope: `{ok, command, meta, data, warning,
    next_action}`, rc as the exit code and never as a field, 4 for a usage error.

    This script's voice is `ptt`: below `--dialect`, `$SOC_DIALECT` and
    `[output] dialect`, above the pack's `voice`. The PTT pack has since landed
    (M1-a through M1-d) and the core has grown `status-all` (M3-b), so the verb
    set is no longer what it was at the port — which is exactly why no count is
    written here. What this name pins down is the shape and the numbers a PTT
    caller writes its reader against, and that has not changed. The module
    spelling `python -m soc.core` claims no voice, which is what leaves the pack's
    `voice` a job to do.
    """
    return main(argv, script_voice=dialect.PTT)


def main_soc(argv=None):
    """`soc` — the neutral voice: the core's own rc unmapped, `reason_code` and
    `mapping` in the body, 4 for a usage failure, one shape for every platform.

    This script's voice is `core`, below `--dialect`, `$SOC_DIALECT` and
    `[output] dialect`, above the pack's `voice` — whoever typed `soc` asked for
    a shape that does not translate, on purpose. `python -m soc.core` passes no
    voice at all, so that spelling is where the pack's own `voice` still has a
    job to do.
    """
    return main(argv, script_voice=dialect.CORE)


if __name__ == "__main__":
    raise SystemExit(main())
