"""The consent ledger — the reason a fresh copy of this folder cannot send.

Everything else in facebook answers "what should I do about this?"; this module
answers "did a person agree to the settings that are about to do it?".

The rule is narrow on purpose and total in effect:

  * No consent row yet  -> the deployment rehearses. It patrols, drafts,
    gates, queues and paces exactly as configured; nothing is sent. The
    first accidental reply to a stranger costs more good will than a week of
    dry runs costs anybody.
  * You change something that decides what gets sent, when it may be sent, or
    who may be touched (caps, window, [tz], bindings, gate thresholds, scope,
    persona, goal, the dry-run switch) -> the agreement refers to the OLD
    settings, so sends stop again until you are shown the diff and say yes.
  * Things that only move a report or a rate limit (digest hour, notification
    merging, housekeeping) deliberately do not ask again. A tool that nags for
    every knob trains a person to grant without reading, which is worse than
    no gate at all.

The ledger stores the hash of the settings that were agreed to plus the
settings themselves, so "what did I agree to on the 3rd?" is a question that
can still be answered after the config has moved on. It lives in the
disposable state directory: copying the folder to a new machine therefore
also asks for consent again there, which is the point — a deployment that
nobody said yes to should not be sending anything.
"""

import hashlib
import json
import time
from pathlib import Path

from . import knobs, ledger, packs

RECORD_KEY = "consent"
LEDGER_LIMIT = 40


def _norm_path(value, paths):
    """Make a machine-local path safe to put inside an agreement.

    The same deployment copied onto a VM, or run with --state pointed at another
    disk, is still the same deployment with the same settings — the acceptance
    suite has a scenario for exactly that portability promise. An agreement that
    stored an absolute profile path would report a folder move as a guarded
    settings change, hold every send, and train the operator to wave
    `facebook consent grant` through without reading — which defeats the point of the
    ledger. So a path inside the deployment's own folders is recorded relative to
    those folders; a directory the operator picked *outside* them stays verbatim,
    because pointing the browser profile somewhere else genuinely is a different
    decision somebody should have to re-accept.
    """
    if not isinstance(value, str) or not value:
        return value
    for label, root in (("state", paths.state),
                        ("config", Path(paths.config).parent),
                        ("data", paths.data)):
        try:
            rel = Path(value).resolve().relative_to(Path(root).resolve())
        except (ValueError, OSError, TypeError):
            continue
        if str(rel) == ".":
            return f"{label}/"
        return f"{label}/" + "/".join(rel.parts)
    return value


def snapshot(cfg, st):
    """Everything a person is agreeing to: the guarded knobs, the bindings,
    and the state that says what may be touched and who writes as whom."""
    from . import persona
    out = dict(knobs.snapshot(cfg))
    scope = []
    for c in st.containers(enabled_only=False):
        scope.append({"id": c["id"], "key": c["key"], "kind": c["kind"],
                      "risk": c["risk"], "enabled": bool(c["enabled"]),
                      "url": c["url"] or ""})
    out["state.scope"] = sorted(scope, key=lambda r: r["key"])
    pid, pdata, _problems = persona.active_persona(cfg, st)
    out["state.persona"] = pid or ""
    out["state.persona_name"] = persona.brief(pdata) if pdata else ""
    out["state.goal"] = st.kv_get("goal") or (pdata or {}).get("goal", "")
    # The campaign this deployment speaks under, and the phase it is in
    # (M7.1). Only present when declared, so an undeclared deployment's
    # fingerprint does not move; a declared one re-arms its dry run when a
    # human types `soc campaign phase ...`, because `state.*` keys are
    # guarded by default — the same path a persona or goal change takes
    # (docs/PLAN-army.md §3). The phase is read best-effort: a campaign db
    # that cannot be opened reads as "" and the next round reads it again.
    cid = str((getattr(cfg, "campaign", None) or {}).get("id") or "").strip()
    if cid:
        from . import campaign
        out["state.campaign"] = cid
        out["state.campaign_phase"] = campaign.current_phase(cid)
    out["state.identity_kind"] = (cfg.identity_cfg().get("kind") or "")
    # headless and the profile path are part of what a fingerprint looks like,
    # and login state lives under the state dir: both belong in what somebody
    # agreed to, not in a footnote of the config file
    ident = cfg.identity_cfg()
    out["state.identity_headless"] = bool(ident.get("headless", True))
    # recorded relative to the state dir when it is inside it: see _norm_path.
    # An empty value means "the default under whatever state dir this deployment
    # is using", which is exactly the portability semantics we want.
    out["state.identity_profile"] = _norm_path(
        str(ident.get("user_data_dir") or ""), cfg.paths)
    # knobs.snapshot() copies the guarded config verbatim, and two guarded
    # values are machine-local paths: the identity's profile directory, and any
    # *_path / *_dir an operator may have pointed somewhere. Normalise them so
    # the hash means "the settings", not "this machine's drive letter".
    acct = out.get("account.identity")
    if isinstance(acct, dict) and acct.get("user_data_dir"):
        acct = dict(acct)
        acct["user_data_dir"] = _norm_path(acct["user_data_dir"], cfg.paths)
        out["account.identity"] = acct
    for key, value in list(out.items()):
        if isinstance(value, str) and key.endswith(("_path", "_dir")):
            out[key] = _norm_path(value, cfg.paths)
    return out


def fingerprint(snap):
    """A short, stable hash of the agreed-to settings. Dict order does not
    matter, and floats/ints print the same way across runs."""
    blob = json.dumps(snap, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def record(st):
    from .util import jread
    return jread(st.kv_get(RECORD_KEY), None)


def grant(cfg, st, note="", how="cli"):
    """Record agreement to the settings as they are right now."""
    snap = snapshot(cfg, st)
    before = record(st)
    diff = compare(st, snap, before)
    fp = fingerprint(snap)
    # one clock read, used for the record, the ledger line and the instant a
    # later revoke quotes as the agreement it is undoing. Two reads made the
    # ledger's own timestamps disagree by milliseconds, which is invisible to a
    # person and looks like tampering to a test or an auditor.
    stamp = time.time()
    row = {"granted_at": stamp, "granted_day": st.today_str(),
           "how": how, "note": str(note or ""), "hash": fp,
           "snapshot": snap,
           "policy": {"require": bool(cfg.consent.get("require", True)),
                      "recheck_guarded": bool(
                          cfg.consent.get("recheck_guarded", True))}}
    st.kv_set(RECORD_KEY, json.dumps(row, ensure_ascii=False))
    _append_ledger(cfg, {"event": "consent_granted", "ts": stamp,
                         "granted_at": stamp,
                         "hash": fp, "how": how, "note": row["note"],
                         "changed": _plain(diff),
                         "was": (before or {}).get("hash", "")})
    # `stamp` is the same clock read that went into the record and the ledger
    # line above; the index must quote that instant, not a second one, or the
    # three copies of the same agreement differ by milliseconds and a person
    # comparing them later reads that as tampering.
    idx = ledger.note_consent(cfg, fp, stamp)
    out = {"hash": fp, "granted_at": row["granted_at"],
           "granted_day": row["granted_day"], "note": row["note"],
           "changed": diff, "items": len(snap)}
    if idx:
        # only on a problem: a successful grant must not grow a payload key the
        # operator never has to look at, and a failed shared write must not turn
        # an agreed consent into an error. The kv row above is what gates a send,
        # and it has already been written by the time this runs.
        out["ledger_note"] = idx
    return out


def revoke(cfg, st, note=""):
    """Withdraw agreement: the deployment goes back to rehearsing.

    The withdrawal is written to the same ledger as the grants. "who told it
    to stop, and when" is the question that gets asked after something
    already went out, and a kv row that gets overwritten cannot answer it.
    """
    prior = record(st)
    st.kv_del(RECORD_KEY)
    if prior:
        _append_ledger(cfg, {"event": "consent_revoked", "ts": time.time(),
                             "hash": prior.get("hash", ""),
                             "was_granted_at": prior.get("granted_at", 0),
                             "note": str(note or "")})
        # the shared index has to be cleared too: an index that still says "agreed
        # to hash X" after a revocation would tell another view that this
        # deployment may send, which is exactly the thing a revoke exists to stop.
        # An empty hash on the shared record means "no agreement", and it is a
        # different answer from "never noted", which means the deployment has not
        # run a grant since this file existed.
        ledger.note_consent(cfg, "", 0.0)
    return prior


def compare(st, snap, before=None):
    """Per-key differences between an agreed-to snapshot and the present.

    The point of spelling out every changed key is that the operator reads
    the sentence `limits.daily_comment_cap: 40 -> 400` instead of being told
    "the settings changed, do you consent" and clicking through.
    """
    before = before if before is not None else record(st)
    if not before:
        return []
    old = dict((before.get("snapshot") or {}))
    out = []
    for key in sorted(set(old) | set(snap)):
        was, now = old.get(key), snap.get(key)
        if _same(was, now):
            continue
        guarded = True
        why = "the scope/persona/goal this deployment may act on"
        if "." in str(key) and not str(key).startswith(("state.", "kind.",
                                                        "account.")):
            section, _, name = str(key).partition(".")
            entry = knobs.describe(section, name)
            guarded = bool(entry and entry["guarded"])
            why = (entry or {}).get("why", "")
        out.append({"key": key, "before": was, "after": now,
                    "guarded": guarded, "why": why})
        if key == "state.scope":
            # A scope change is the one a person has to read most carefully -
            # it says which group or page the tool may now touch - and a
            # snapshot row is a list of dicts, which would print as
            # `2 item(s) -> 3 item(s)`: true, and useless at the moment of
            # deciding. Name the containers that arrived, left or went quiet.
            before_words, after_words, added, delta = _scope_words(was, now)
            row = out[-1]
            row["before"], row["after"] = before_words, after_words
            row["look"] = "%PROG% scope list"   # risk flags and enabled state
            row["delta"] = delta             # its own line: the before/after
            if added:                        # strings get truncated, and this
                row["added"] = added         # is the part that must survive
        elif key == "state.persona_name":
            out[-1]["look"] = "%PROG% persona show"  # the whole voice, not the name
    out.sort(key=lambda r: (not r["guarded"], r["key"]))
    return out


def _same(a, b):
    return json.dumps(a, sort_keys=True, default=str) == json.dumps(
        b, sort_keys=True, default=str)


def _plain(diff):
    """The ledger keeps a compact, comparable form: `key: before -> after`."""
    out = []
    for row in diff[:60]:
        out.append(f"{row['key']}: {_brief(row['before'])} -> "
                   f"{_brief(row['after'])}")
    return out


def _scope_words(was, now):
    """Before/after sentences for a scope change, plus the delta in words.

    Returns (before, after, added_keys, delta_sentence). The full rows - risk
    flag, enabled, url - are one command away (`facebook scope list`); this is the
    sentence that makes a person want to run it. The delta is kept separate
    because the before/after strings get truncated for display, and "added
    pages/555666" is exactly the part that has to survive.
    """
    def keys(value):
        out = {}
        for row in value or []:
            if isinstance(row, dict):
                key = row.get("key") or f"id{row.get('id')}"
                out[key] = bool(row.get("enabled", True))
        return out

    a, b = keys(was), keys(now)
    added = [k for k in sorted(b) if k not in a]
    gone = [k for k in sorted(a) if k not in b]
    quiet = [k for k in sorted(b) if k in a and not b[k] and a[k]]
    active = [k for k in sorted(b) if k in a and b[k] and not a[k]]

    def words(d):
        named = ", ".join(k + ("" if d[k] else " (off)") for k in sorted(d))
        if len(d) > 6:
            named = ", ".join(sorted(d)[:6]) + f", ... (+{len(d) - 6} more)"
        return f"{len(d)} container(s)" + (f": {named}" if d else "")

    marks = []
    if added:
        marks.append("added " + ", ".join(added))
    if gone:
        marks.append("removed " + ", ".join(gone))
    if quiet:
        marks.append("turned off " + ", ".join(quiet))
    if active:
        marks.append("turned back on " + ", ".join(active))
    after = words(b)
    return words(a), after, added, ("; ".join(marks) or "no difference in the "
                                       "set of containers, only in their data")


def track_record(cfg, st):
    """What this deployment has already done, in numbers.

    Granting consent is really answering "may these settings click?", and the
    answer is obvious when the screen says what has already happened under them.
    A deployment that has never sent is a different decision from one that has
    been sending for a month on the same settings, and `facebook consent show` used
    to read the same in both cases — which is how an operator ends up granting a
    deployment they cannot say anything about.

    `rehearsed` counts the actions that ran the whole pipeline and recorded
    `no-send(dry run)`, i.e. the ones consent held back: it is what a rehearsal
    week leaves behind, and the number that tells an operator that granting this
    will change something.
    """
    from . import util, notables
    actions = st.counts("actions")
    # A rehearsal also ends as a `done` row — that is how a dry run drains its
    # queue instead of filling it forever — so "how many sends" cannot be the
    # row count. The discriminator is the marker the pipeline itself writes:
    # `no-send(dry run):<provider>:<kind>` in the result means nothing touched
    # the wire, and the spool agrees. Same rule as the docs, same rule here.
    # LIKE 'no-send%' is anchored at the start, which is where the marker is;
    # there is no wildcard in it to escape.
    row = st._one(
        "SELECT SUM(CASE WHEN result LIKE 'no-send%' THEN 0 ELSE 1 END) sent, "
        "SUM(CASE WHEN result LIKE 'no-send%' THEN 1 ELSE 0 END) rehearsed, "
        "MIN(CASE WHEN result LIKE 'no-send%' THEN NULL ELSE updated_at END) "
        "first, "
        "MAX(CASE WHEN result LIKE 'no-send%' THEN NULL ELSE updated_at END) "
        "last FROM actions WHERE status = 'done'") or {}
    drafts = st.counts("drafts")
    vetted = notables.summary(st)
    return {
        "sends_done": int(row.get("sent") or 0),
        "rehearsed": int(row.get("rehearsed") or 0),
        "in_queue": int(actions.get("queued", 0) or 0) + int(
            actions.get("retrying", 0) or 0),
        "first_send_day": util.day_str(row["first"], cfg.tz) if row.get(
            "first") else "",
        "last_send_day": util.day_str(row["last"], cfg.tz) if row.get(
            "last") else "",
        "drafts_held": int(drafts.get("held", 0) or 0),
        "notables_vetted": int(vetted.get("notable", 0) or 0) + int(
            vetted.get("public_person", 0) or 0),
        "scope_containers": len(st.containers(enabled_only=True)),
    }


def track_sentence(cfg, st, tr=None):
    """`track_record` as one sentence, worded so a rehearsal and a deployment
    that has already been sending cannot be confused with each other."""
    tr = tr if tr is not None else track_record(cfg, st)
    if not tr["sends_done"] and not tr["rehearsed"]:
        return ("nothing has gone out and nothing has been rehearsed yet: no "
                "action has finished under these settings (rounds may have run "
                "and found nothing to send)")
    if not tr["sends_done"]:
        return (f"{tr['rehearsed']} action(s) have run the whole pipeline and "
                f"recorded no-send; nothing has gone out yet — granting this is "
                f"what starts it")
    span = (f"{tr['first_send_day']} to {tr['last_send_day']}"
            if tr["first_send_day"] and tr["first_send_day"] !=
            tr["last_send_day"] else tr["last_send_day"])
    return (f"{tr['sends_done']} send(s) gone out, {span}; "
            f"{tr['rehearsed']} rehearsed without "
            f"{packs.nouns()['send_gerund']}; "
            f"{tr['drafts_held']} draft(s) held")


def _brief(value, cap=48):
    if isinstance(value, list):
        return f"{len(value)} item(s)"
    if isinstance(value, dict):
        return "{" + ",".join(sorted(str(k) for k in value)) + "}"
    text = str(value)
    return text if len(text) <= cap else text[:cap - 3] + "..."


def state_of(cfg, st, snap=None):
    """The verdict facebook acts on, phrased so a human and an agent both read it
    the same way.

    Returns dry_run = True when the deployment must not click, plus the reason
    and the one command that clears it.
    """
    require = bool(cfg.consent.get("require", True))
    rec = record(st)
    snap = snapshot(cfg, st) if snap is None else snap
    out = {"required": require, "granted": bool(rec), "hash": "",
           "agreed_hash": "", "granted_at": 0.0, "granted_day": "",
           "note": "", "how": "", "dry_run": False, "pending": False,
           "changed": [], "items": len(snap), "why": "", "command": "",
           "policy": dict(cfg.consent)}
    if not require:
        out["dry_run"] = False
        out["why"] = ("[consent] require = false: this deployment opted out, "
                      "so settings may change without asking again")
        if rec:
            out["hash"] = out["agreed_hash"] = rec.get("hash", "")
            out["granted_at"] = float(rec.get("granted_at") or 0)
            out["granted_day"] = rec.get("granted_day", "")
            out["note"] = rec.get("note", "")
        return out
    if not rec:
        out["dry_run"] = True
        out["why"] = ("no consent on record: %PROG% is patrolling, drafting, "
                      "gating, queueing and pacing, but nothing is "
                      f"{packs.nouns()['send_past']}. "
                      "Read what it would do, then agree to it")
        out["command"] = "%PROG% consent grant"
        return out
    out["hash"] = out["agreed_hash"] = rec.get("hash", "")
    out["granted_at"] = float(rec.get("granted_at") or 0)
    out["granted_day"] = rec.get("granted_day", "")
    out["note"] = rec.get("note", "")
    out["how"] = rec.get("how", "")
    if fingerprint(snap) == rec.get("hash"):
        out["why"] = "settings match what was agreed"
        return out
    changed = compare(st, snap, rec)
    out["changed"] = changed
    out["pending"] = True
    # whether a change blocks sends is decided by the policy that was agreed
    # to, not by the value being argued about: otherwise turning
    # recheck_guarded off would clear its own pending state before anybody
    # read the diff
    policy = dict(rec.get("policy") or {})
    recheck = bool(policy.get("recheck_guarded",
                              cfg.consent.get("recheck_guarded", True)))
    guarded_changes = [c for c in changed if c["guarded"]]
    if recheck and guarded_changes:
        out["dry_run"] = True
        out["why"] = (f"{len(guarded_changes)} guarded setting(s) changed "
                      f"after you agreed; sends are on hold until you are "
                      f"shown the difference and agree again")
        out["command"] = ("%PROG% consent show   # read the diff, then "
                          "%PROG% consent grant")
    elif changed:
        out["why"] = (f"{len(changed)} non-guarded setting(s) changed since "
                      f"you agreed; sends continue because none of them "
                      f"decide what gets sent")
    else:
        out["why"] = ("the stored settings differ in a way that does not "
                      "change behaviour (a value written down twice)")
    return out


def blocks_sends(cfg, st, snap=None):
    """(blocked, reason) — the one question soc.core.step asks before draining."""
    s = state_of(cfg, st, snap=snap)
    return (True, s["why"]) if s["dry_run"] else (False, "")


def history(cfg, st, limit=LEDGER_LIMIT):
    """Every agreement this deployment has been given, oldest last.

    Read from the append-only ledger, not from the current kv row: the
    question "what did we decide in March" has to survive the config moving
    on, which is exactly when it gets asked.
    """
    path = cfg.paths.consent_log
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    out.append(json.loads(line))
                except ValueError:
                    out.append({"event": "(unreadable line)", "raw": line[:120]})
    except FileNotFoundError:
        pass
    return out[-max(1, int(limit)):]


def _append_ledger(cfg, row):
    """Append one line; the ledger is a record, not a queue, so a write
    failure is worth knowing about but never stops a deployment from sending
    (the kv row is what gates the sends; this is the paper trail)."""
    try:
        cfg.paths.consent_log.parent.mkdir(parents=True, exist_ok=True)
        with open(cfg.paths.consent_log, "a", encoding="utf-8",
                  newline="\n") as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass


def format_changes(rows, limit=14):
    """Human rendering of a diff: what changed, in the words the registry
    has for it, and flagged when it is a guarded change."""
    lines = []
    for row in rows[:limit]:
        # 96, not 48: a goal is one sentence, and a consent diff that shows
        # `want the thread warmer...` is a diff the person cannot actually read
        # before agreeing. The ledger keeps the compact form (`_plain`).
        lines.append(f"  {'GUARDED ' if row['guarded'] else '          '}"
                     f"{row['key']}: {_brief(row['before'], 96)} -> "
                     f"{_brief(row['after'], 96)}")
        if row.get("why"):
            lines.append(f"            what it does: {row['why'][:110]}")
        if row.get("delta"):
            lines.append(f"            what changed: {row['delta'][:200]}")
        if row.get("look"):
            lines.append(f"            to see the whole thing: {row['look']}")
    if len(rows) > limit:
        lines.append(f"  ... {len(rows) - limit} more "
                     f"(`%PROG% consent show --json` lists all)")
    return lines
