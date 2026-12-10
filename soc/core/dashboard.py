"""The dashboard: one page over every deployment, with the real verbs as buttons.

`docs/DEFERRED-NEXT-ROUND.md` D2 is the contract this fills in, and it set the
rule before the feature existed: the dashboard is a renderer of `status`, not a
second loop, a second scheduler or a second store. So the page reads exactly
what `status-all` reads (`ledger.cross_status`: each deployment's OWN database,
opened read-only), and every button runs the real CLI as a subprocess against
that deployment's own `--config`/`--state`. The lock, the consent gate, the
pacer and the exit codes are the ones a terminal would hit; the dashboard
caches nothing and writes nothing itself.

Two consequences worth stating rather than leaving to be discovered:

* A page that can run `ok` and `step` is as powerful as a shell on this
  machine. It listens on 127.0.0.1 by default; a non-loopback address needs
  `--allow-remote` said out loud, the Host header must be the address we bound,
  and every write carries a per-process token (a random page on the internet
  cannot post to localhost and approve a draft).
* The deployment is addressed by its shared-ledger key, never by a path in the
  request: a dashboard that could be told where to run would be a remote shell
  with buttons.
"""

import json
import os
import secrets
import subprocess
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import ledger

#: How much of a verb's output the page keeps. A round's JSON is far below it;
#: the cap exists so one runaway verb cannot fill the console.
MAX_OUTPUT = 200_000

#: The longest free-text field (a reason) the page may send.
MAX_FIELD = 500

#: The only verbs the page can run, and the fields each may carry. A verb not
#: in this table cannot be named by the client at all; a field not listed for
#: its verb is refused rather than passed through. That is the difference
#: between a dashboard and "run any command with any argument".
ACTIONS = {
    "status": {},
    "pending": {},
    "tasks": {},
    "digest": {},
    "pause": {"reason": str},
    "resume": {},
    "ack": {"all": bool},
    "ok": {"draft": int, "force": bool},
    "no": {"draft": int, "reason": str},
    "step": {},
    "risk": {},
    # A verb with a subcommand: the key is the literal command, split when run.
    "briefing show": {},
    "briefing refresh": {},
    "scope list": {},
    "knowledge list": {},
    "research list": {},
}


class BadRequest(ValueError):
    """The page asked for something the dashboard does not do."""


def action_argv(verb, fields):
    """`{verb, fields}` -> the CLI argv, or BadRequest.

    The whitelist is the whole API. Only `draft` is positional (it is the one
    int argument); everything else becomes a `--flag`, and a bool is a flag
    only when it is true.
    """
    if verb not in ACTIONS:
        raise BadRequest(f"unknown action {verb!r}")
    spec = ACTIONS[verb]
    fields = dict(fields or {})
    unknown = sorted(set(fields) - set(spec))
    if unknown:
        raise BadRequest(f"{verb} does not take {unknown}")
    argv = verb.split()
    for name, typ in spec.items():
        if name not in fields:
            continue
        value = fields[name]
        if typ is bool:
            if not isinstance(value, bool):
                raise BadRequest(f"{name} must be true or false")
            if value:
                argv.append(f"--{name}")
        elif typ is int:
            if isinstance(value, bool) or not isinstance(value, int) \
                    or value < 0:
                raise BadRequest(f"{name} must be a non-negative integer")
            argv.append(str(value))
        else:
            if not isinstance(value, str) or len(value) > MAX_FIELD:
                raise BadRequest(
                    f"{name} must be a string of at most {MAX_FIELD} chars")
            argv += [f"--{name}", value]
    if verb == "no" and "reason" not in fields:
        raise BadRequest("no needs a reason: it is the rewrite instruction")
    return argv


def deployments(cfg):
    """The rows `status-all` reads. The dashboard adds no store of its own."""
    return ledger.cross_status(cfg)


def find_deployment(cfg, key):
    """One ledger row by its key, or BadRequest. Never a path from the client."""
    table = deployments(cfg)
    for entry in table["deployments"]:
        if entry["deployment"] == key:
            return entry
    raise BadRequest(f"unknown deployment {key!r}: the page only acts on the "
                     f"deployments the shared ledger lists")


def deployment_paths(entry):
    """(config file, state dir) for one ledger row, or BadRequest.

    Both come from what the deployment wrote about itself at registration:
    the config path it ran with, and the database it counts spends in (the
    state directory is that database's parent). Nothing is guessed from a name.
    """
    config = Path(str(entry.get("config_path") or ""))
    state = Path(str(entry.get("db_path") or "")).parent
    if not config.is_file():
        raise BadRequest(f"{entry.get('deployment')}: its config file is not "
                         f"there ({config})")
    if not state.is_dir():
        raise BadRequest(f"{entry.get('deployment')}: its state directory is "
                         f"not there ({state})")
    return config, state


def run_action(entry, argv, timeout=1200):
    """Run the real CLI against one deployment and return what it said.

    `argv` comes from `action_argv`, never from the client, and the paths come
    from the ledger row, never from the request. `PYTHONUTF8=1` is the tree's
    Windows rule for Chinese output; the subprocess decodes as UTF-8 because
    that is what the child is told to write.
    """
    config, state = deployment_paths(entry)
    cmd = [sys.executable, "-m", "soc.core", "--config", str(config),
           "--state", str(state), *argv, "--json"]
    env = dict(os.environ, PYTHONUTF8="1")
    started = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", env=env)
    except subprocess.TimeoutExpired:
        return {"rc": None, "argv": argv,
                "elapsed_s": round(time.time() - started, 1),
                "stdout": "",
                "stderr": f"timed out after {timeout}s; the deployment's own "
                          f"lock decides what happens next"}
    return {"rc": p.returncode, "argv": argv,
            "elapsed_s": round(time.time() - started, 1),
            "stdout": p.stdout[-MAX_OUTPUT:], "stderr": p.stderr[-MAX_OUTPUT:]}


def unwrap_payload(obj):
    """The domain dict inside whatever voice a `--json` answer spoke.

    `status` under the facebook voice is the domain dict itself; under ptt /
    core it arrives in an envelope (`{ok, data: {...}}`, failure form carrying
    `data` too when the verb had facts worth keeping). The dashboard renders
    deployments of every pack, so it has to read all three shapes — reading
    only the top level made every non-facebook deployment look empty, which is
    worse than an error: it looks like "nothing configured". A dict is only
    unwrapped when it really is an envelope (an `ok`/`command`/`verb` marker
    beside a dict `data`), so a domain payload that happens to contain a
    `data` key of its own is never mistaken for one.
    """
    if not isinstance(obj, dict):
        return {}
    data = obj.get("data")
    if isinstance(data, dict) and \
            ("ok" in obj or "command" in obj or "verb" in obj):
        for cand in (data, obj):
            if any(k in cand for k in ("pacer", "briefing", "counts", "tasks",
                                       "pending", "scope", "findings",
                                       "digest", "rows", "orders")):
                return cand
        return data
    return obj


def _pipeline(d, pending, notifs):
    """The round as eight stages, each with a state a person can act on.

    Derived only from what `status --json` already reported (the dashboard
    computes no numbers of its own); the page translates the keys. A stage
    whose input is absent is `unknown`, never a cheerful `ok` — the same
    "unknown is shown as ?, not 0" rule the deployment table follows.
    States: ok / warn / bad / off / unknown.
    """
    b = d.get("briefing") or {}
    scope = d.get("scope") or []
    counts = d.get("counts") or {}
    wo = counts.get("work_orders") or {}
    p = d.get("pacer") or {}
    cs = d.get("consent") or {}
    queue = p.get("queue") or {}
    waiting = p.get("waiting_for") or {}
    prov_list = []
    for src in (d.get("read_providers") or {}, d.get("write_providers") or {}):
        if isinstance(src, dict):
            # read and write may bind the SAME provider name (browser/browser):
            # count entries, not names, or the two collapse into one.
            prov_list.extend(v for v in src.values() if isinstance(v, dict))
    providers = prov_list
    enabled = sum(1 for c in scope if c.get("enabled"))
    scope_errs = sum(1 for c in scope if c.get("last_error"))
    if "briefing" not in d:
        b_state = "unknown"
    elif not b.get("enabled"):
        b_state = "off"
    elif b.get("last_error") and not b.get("fresh_items"):
        b_state = "bad"
    elif b.get("last_error"):
        b_state = "warn"
    elif b.get("fresh_items"):
        b_state = "ok"
    else:
        b_state = "warn"
    if not isinstance(d.get("scope"), list):
        s_state = "unknown"
    elif not enabled:
        s_state = "warn"
    elif scope_errs:
        s_state = "warn"
    else:
        s_state = "ok"
    if "work_orders" not in counts:
        o_state = "unknown"
        o_n = None
    else:
        o_n = int(wo.get("open") or 0)
        o_state = "warn" if o_n else "ok"
    blocked = sum(1 for x in pending if x.get("blocked"))
    if not isinstance(d.get("pending_drafts"), list):
        d_state, d_n = "unknown", None
    else:
        d_n = len(pending)
        d_state = "bad" if blocked else ("warn" if d_n else "ok")
    w_state = str(waiting.get("state") or "")
    if "pacer" not in d:
        q_state = "unknown"
    elif w_state in ("stuck",):
        q_state = "bad"
    elif w_state in ("paused", "cooldown", "daily_cap_reached",
                     "soft_cap_reached", "outside_active_hours",
                     "outside_hours_needs_human"):
        q_state = "warn"
    elif w_state in ("idle", "gap", "scheduled", ""):
        q_state = "ok"
    else:
        q_state = "warn"
    q_n = sum(int(queue.get(k) or 0) for k in
              ("queued", "retrying", "scheduled", "running"))
    if "consent" not in d:
        c_state = "unknown"
    elif not cs.get("required"):
        c_state = "off"
    elif d.get("dry_run") or cs.get("dry_run"):
        c_state = "warn"
    elif cs.get("granted"):
        c_state = "ok"
    else:
        c_state = "warn"
    if not isinstance(d.get("unacknowledged"), list):
        n_state, n_n = "unknown", None
    else:
        n_n = len(notifs)
        n_state = "warn" if n_n else "ok"
    if not providers:
        p_state, p_bad = "unknown", 0
    else:
        p_bad = sum(1 for v in providers if not v.get("ok", True))
        p_state = "bad" if p_bad else "ok"
    changed = cs.get("changed")
    return [
        {"key": "briefing", "state": b_state,
         "n": (int(b.get("fresh_items") or 0) if b_state != "unknown"
               else None),
         "facts": {"enabled": bool(b.get("enabled")),
                   "sources": len(b.get("sources") or []),
                   "next_due_s": int(b.get("next_due_s") or 0),
                   "has_error": bool(b.get("last_error"))}},
        {"key": "scope", "state": s_state,
         "n": enabled if s_state != "unknown" else None,
         "facts": {"containers": len(scope), "enabled": enabled,
                   "errors": scope_errs}},
        {"key": "orders", "state": o_state, "n": o_n,
         "facts": {"open": o_n, "done": int(wo.get("done") or 0),
                   "failed": int(wo.get("failed") or 0)}},
        {"key": "drafts", "state": d_state, "n": d_n,
         "facts": {"pending": d_n, "blocked": blocked}},
        {"key": "queue", "state": q_state, "n": q_n if q_state != "unknown"
         else None,
         "facts": {"waiting": w_state,
                   "wait_s": int(waiting.get("wait_s") or 0),
                   "reason": str(waiting.get("reason") or "")[:200],
                   "dropped": int(queue.get("dropped") or 0),
                   "needs_human": int(queue.get("needs_human") or 0)}},
        {"key": "consent", "state": c_state,
         "n": (int(changed) if isinstance(changed, int) else None),
         "facts": {"required": bool(cs.get("required")),
                   "granted": bool(cs.get("granted")),
                   "pending": bool(cs.get("pending")),
                   "dry_run": bool(d.get("dry_run") or cs.get("dry_run"))}},
        {"key": "notify", "state": n_state, "n": n_n,
         "facts": {"unack": n_n}},
        {"key": "providers", "state": p_state,
         "n": (len(providers) - p_bad) if p_state != "unknown" else None,
         "facts": {"total": len(providers), "bad": p_bad}},
    ]


def _provider_rows(src):
    out = {}
    if not isinstance(src, dict):
        return out
    for name, h in src.items():
        if isinstance(h, dict):
            out[str(name)] = {
                "ok": bool(h.get("ok", True)),
                "problems": [str(x)[:200] for x in (h.get("problems") or [])],
                "purposes": [str(x) for x in (h.get("purposes") or [])]}
    return out


def deployment_detail(entry):
    """One deployment's live state, read through its own `status --json`.

    The dashboard renders what the verb says instead of reopening the DB
    itself: one surface, one answer. The payload is the verb's domain dict
    (unwrapped from whichever voice spoke it — see `unwrap_payload`), trimmed
    field by field to what the page shows: the raw lists the verb already
    computed (`pending_drafts`, `unacknowledged`, `scope`) travel with their
    counts, because a count with no list behind it is a number nobody can act
    on from this page. The eight-stage `pipeline` is derived here from those
    same fields (no new reading of the DB) so the page can draw the round —
    briefing -> patrol -> orders -> drafts -> queue -> consent -> notify,
    with providers beside it — instead of asking the reader to decode a
    queue dict. A field the status payload did not carry stays absent/`None`
    (shown as `?`), never a guessed zero.
    """
    try:
        answer = run_action(entry, ["status"])
    except BadRequest as e:
        # A registered deployment whose files have moved: the page still
        # renders (as an error), instead of a bare 400 it cannot place.
        return {"rc": None, "elapsed_s": 0.0, "error": str(e),
                "fetched_at": time.time()}
    out = {"rc": answer["rc"], "elapsed_s": answer["elapsed_s"], "error": "",
           "fetched_at": time.time()}
    try:
        raw = json.loads(answer["stdout"])
    except ValueError:
        out["error"] = ("status did not print one JSON document: "
                        + (answer["stderr"] or "")[-300:])
        return out
    d = unwrap_payload(raw)
    if not any(k in d for k in ("pacer", "briefing", "counts")):
        # A failure envelope with no domain facts (or a voice shape this
        # build does not know): say why, in the envelope's own words when it
        # has them, instead of rendering an empty-but-calm detail.
        msg = ""
        if isinstance(raw, dict):
            err = raw.get("error") or {}
            msg = str(raw.get("msg") or (err.get("message")
                                         if isinstance(err, dict) else "")
                      or "")
        out["error"] = msg or (answer["stderr"] or "")[-300:] \
            or "status returned no readable state"
        return out
    p = d.get("pacer") or {}
    b = d.get("briefing") or {}
    scope = d.get("scope") or []
    pending = d.get("pending_drafts") or []
    notifs = d.get("unacknowledged") or []
    cs = d.get("consent") or {}
    persona = d.get("persona") or {}
    plat = d.get("platform") if isinstance(d.get("platform"), dict) else {}
    gate = d.get("gate") or {}
    db = d.get("db") or {}
    changed = cs.get("changed")
    out.update({
        "identity": str(d.get("identity") or entry.get("identity") or ""),
        "platform": str(entry.get("platform") or plat.get("id") or ""),
        "platform_name": str(plat.get("display_name")
                             or entry.get("platform") or ""),
        "paused": bool(p.get("paused")),
        "pause_reason": str(p.get("pause_reason") or ""),
        "queue": p.get("queue") or {},
        "waiting": p.get("waiting_for") or {},
        "read_budget_left": d.get("read_budget_left"),
        "read_stop_reason": str(d.get("read_stop_reason") or ""),
        "dry_run": bool(d.get("dry_run")),
        "dry_run_reasons": [str(x)[:300]
                            for x in (d.get("dry_run_reasons") or [])],
        "pending_drafts": len(pending) if isinstance(
            d.get("pending_drafts"), list) else None,
        "unacknowledged": len(notifs) if isinstance(
            d.get("unacknowledged"), list) else None,
        "pending_detail": pending if isinstance(pending, list) else [],
        "notifications_detail": notifs if isinstance(notifs, list) else [],
        "scope_detail": scope if isinstance(scope, list) else [],
        # The inventory the first run builds: how many places are in scope, and
        # how many of them somebody has classified yet.
        "scope": {"containers": len(scope),
                  "classified": sum(1 for c in scope
                                    if c.get("topic") or c.get("tags"))},
        "briefing": {
            "enabled": bool(b.get("enabled")),
            "fresh_items": int(b.get("fresh_items") or 0),
            "sources": len(b.get("sources") or []),
            "next_due_s": int(b.get("next_due_s") or 0),
            "last_error": str(b.get("last_error") or ""),
        },
        "briefing_sources": b.get("sources") or [],
        "consent_detail": {
            "required": bool(cs.get("required")),
            "granted": bool(cs.get("granted")),
            "pending": bool(cs.get("pending")),
            "changed": int(changed) if isinstance(changed, int) else None,
            "dry_run": bool(cs.get("dry_run")),
            "why": str(cs.get("why") or "")[:300],
            "granted_at": float(cs.get("granted_at") or 0),
            "hash_prefix": str(cs.get("hash") or "")[:12],
        },
        "persona_detail": {
            "id": str(persona.get("id") or ""),
            "goal": str(persona.get("goal") or ""),
            "brief": str(persona.get("brief") or "")[:300],
            "source": str(persona.get("source") or ""),
            "problems": [str(x)[:200] for x in (persona.get("problems") or [])],
        },
        "counts": d.get("counts") or {},
        "config_problems": [str(x)[:300] for x in (d.get("config_problems") or [])],
        "gate_detail": {
            "problems": [str(x)[:200] for x in (gate.get("problems") or [])],
            "warnings": [str(x)[:200] for x in (gate.get("warnings") or [])],
            "atoms_off": [str(x) for x in (gate.get("atoms_off") or [])],
            "block_possible": bool(gate.get("block_possible")),
            "allow_block_override": bool(gate.get("allow_block_override", True)),
        },
        "caps": {
            "budget_left_today": p.get("budget_left_today"),
            "daily_comment_cap": p.get("daily_comment_cap"),
            "total_daily_cap": p.get("total_daily_cap"),
            "caps_left_today": p.get("caps_left_today") or {},
            "send_caps": p.get("send_caps") or {},
        },
        "active": {
            "described": str(p.get("active_hours_described") or ""),
            "in_hours": bool(p.get("in_active_hours")),
            "weekend_rest": bool(p.get("weekend_rest")),
        },
        "cooldown": {"until": float(p.get("cooldown_until") or 0),
                     "reason": str(p.get("cooldown_reason") or "")[:300]},
        "gap_audit_cv": p.get("gap_audit_cv"),
        "providers": {
            "read": _provider_rows(d.get("read_providers")),
            "write": _provider_rows(d.get("write_providers")),
        },
        "db_detail": {
            "size_bytes": int(db.get("size_bytes") or 0),
            "rows": int(db.get("rows") or 0),
            "events_rows": int(db.get("events_rows") or 0),
            "over_budget": bool(db.get("over_budget")),
        },
        "pipeline": _pipeline(d, pending if isinstance(pending, list) else [],
                              notifs if isinstance(notifs, list) else []),
    })
    return out


PAGE = r"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="dashboard-token" content="__TOKEN__">
<title>social-core dashboard</title>
<style>
  :root { --bg:#f4f6f9; --card:#ffffff; --ink:#1c2431; --dim:#667085; --faint:#98a2b3;
          --line:#dfe3ea; --line2:#eef1f5; --accent:#2f6fed; --accent-ink:#ffffff;
          --red:#c23b31; --green:#1e8e5a; --amber:#b26a00; --blue:#2f6fed;
          --hover:#f4f7ff; --sel:#eaf0fe; --btn:#fbfcfe; --shadow:0 1px 2px rgba(16,24,40,.06), 0 1px 3px rgba(16,24,40,.05);
          --radius:14px; }
  :root[data-theme=dark] { --bg:#12161d; --card:#1b212b; --ink:#e7ebf1;
          --dim:#9aa5b5; --faint:#6b7686; --line:#2c3542; --line2:#242c38;
          --accent:#5f8dff; --accent-ink:#0b1220; --red:#f0826f; --green:#5cc488;
          --amber:#e5ae5c; --blue:#7aa5ff; --hover:#222b38; --sel:#21304a;
          --btn:#232b37; --shadow:0 1px 2px rgba(0,0,0,.4); }
  * { box-sizing: border-box; }
  html { scroll-behavior:smooth; }
  body { margin:0; font:14px/1.55 system-ui, "Segoe UI", "Noto Sans TC", sans-serif;
         background:var(--bg); color:var(--ink); }
  :focus-visible { outline:2px solid var(--accent); outline-offset:2px; border-radius:6px; }
  @media (prefers-reduced-motion: reduce) { * { animation:none !important; transition:none !important; } html { scroll-behavior:auto; } }

  /* ---------- top bar ---------- */
  .topbar { position:sticky; top:0; z-index:40; display:flex; align-items:center; gap:14px;
            flex-wrap:wrap; padding:10px 20px; background:var(--card);
            border-bottom:1px solid var(--line); box-shadow:var(--shadow); }
  .brand { display:flex; align-items:center; gap:10px; min-width:0; }
  .logo { width:34px; height:34px; flex:none; border-radius:10px; color:var(--accent-ink);
          background:var(--accent); display:flex; align-items:center; justify-content:center;
          font-weight:700; font-size:13px; letter-spacing:.02em; }
  .brand-name { font-size:15px; font-weight:700; line-height:1.2; }
  .brand-sub { font-size:11px; color:var(--dim); max-width:46vw; overflow:hidden;
               text-overflow:ellipsis; white-space:nowrap; }
  .top-actions { margin-left:auto; display:flex; align-items:center; gap:10px; flex-wrap:wrap; }
  .auto-lbl { color:var(--dim); font-size:12px; display:flex; align-items:center; gap:5px; user-select:none; cursor:pointer; }
  .sel { border:1px solid var(--line); border-radius:8px; padding:4px 6px; font:inherit;
         font-size:12px; background:var(--card); color:var(--ink); }
  #freshness { font-size:12px; color:var(--faint); min-width:120px; text-align:right; }
  #progress { position:absolute; left:0; bottom:-1px; height:2px; width:0; background:var(--accent);
              transition:width .25s ease; }
  #progress.on { width:70%; }
  #progress.done { width:100%; opacity:0; }

  /* ---------- platform tabs ---------- */
  nav#tabs { display:flex; gap:8px; padding:14px 20px 2px; overflow-x:auto; }
  .ptab { border:1px solid var(--line); background:var(--card); color:var(--dim);
          padding:7px 14px; border-radius:999px; cursor:pointer; font:inherit;
          display:flex; align-items:center; gap:8px; flex:none; box-shadow:var(--shadow); }
  .ptab:hover { color:var(--ink); border-color:var(--accent); }
  .ptab.on { color:var(--accent); border-color:var(--accent); font-weight:650; background:var(--sel); }
  .pdot { width:8px; height:8px; border-radius:50%; background:var(--green); flex:none; }
  .pdot.bad { background:var(--red); }
  .pbadge { font-size:11px; background:var(--amber); color:#fff; border-radius:999px;
            padding:0 7px; font-weight:700; line-height:1.6; }
  :root[data-theme=dark] .pbadge { color:#14181f; }

  main.wrap { padding:14px 20px 44px; max-width:1280px; margin:0 auto; }
  .sec-head { display:flex; align-items:baseline; gap:10px; flex-wrap:wrap; margin:2px 0 10px; }
  .sec-head h2 { font-size:15px; margin:0; }
  .sec-note { color:var(--dim); font-size:12px; }

  /* ---------- deployment cards ---------- */
  .cards { display:grid; grid-template-columns:repeat(auto-fill, minmax(290px, 1fr)); gap:12px; margin-bottom:14px; }
  .dcard { background:var(--card); border:1px solid var(--line); border-radius:var(--radius);
           padding:14px 16px; cursor:pointer; box-shadow:var(--shadow); text-align:left; width:100%; font:inherit; color:inherit; }
  .dcard:hover { border-color:var(--accent); background:var(--hover); }
  .dcard.on { border-color:var(--accent); box-shadow:0 0 0 2px var(--sel), var(--shadow); }
  .dcard-top { display:flex; align-items:center; gap:8px; margin-bottom:4px; }
  .dcard-id { font-weight:700; font-size:15px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .me-badge { font-size:10px; border:1px solid var(--accent); color:var(--accent);
              border-radius:6px; padding:0 5px; flex:none; }
  .dcard-meta { color:var(--dim); font-size:12px; margin-bottom:10px; }
  .dcard-stats { display:flex; gap:18px; }
  .stat-n { font-size:19px; font-weight:700; line-height:1.15; }
  .stat-l { font-size:11px; color:var(--dim); }
  .dcard-foot { margin-top:10px; padding-top:9px; border-top:1px solid var(--line2);
                display:flex; gap:8px; align-items:center; flex-wrap:wrap; font-size:12px; color:var(--dim); }
  .pathcell { color:var(--faint); font-size:11px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; max-width:100%; }
  .dot { display:inline-block; width:9px; height:9px; border-radius:50%; background:var(--green); flex:none; }
  .dot.bad { background:var(--red); }

  /* ---------- pills & generic ---------- */
  .pill { font-size:12px; border:1px solid var(--line); border-radius:999px; padding:2px 10px;
          color:var(--dim); background:var(--btn); display:inline-flex; align-items:center; gap:5px; }
  .pill.good { color:var(--green); border-color:var(--green); }
  .pill.warn { color:var(--amber); border-color:var(--amber); }
  .pill.bad { color:var(--red); border-color:var(--red); }
  .pill.info { color:var(--accent); border-color:var(--accent); }
  .card { background:var(--card); border:1px solid var(--line); border-radius:var(--radius);
          padding:16px 18px; margin-bottom:12px; box-shadow:var(--shadow); }
  .card > h3, .mini-card h4 { font-size:13px; margin:0 0 10px; color:var(--dim); font-weight:650; }
  .good { color:var(--green); } .warn { color:var(--amber); } .bad { color:var(--red); }
  .muted { color:var(--dim); } .faint { color:var(--faint); }
  .rel { font-size:12px; color:var(--faint); white-space:nowrap; }
  .empty { border:1.5px dashed var(--line); border-radius:12px; padding:18px; text-align:center;
           color:var(--dim); font-size:13px; background:var(--btn); }
  .row { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
  .rowhead { margin-bottom:4px; word-break:break-all; }
  button.act { border:1px solid var(--line); background:var(--btn); border-radius:9px;
               padding:6px 13px; cursor:pointer; font:inherit; font-size:13px; color:var(--ink);
               display:inline-flex; align-items:center; gap:6px; }
  button.act:hover:enabled { border-color:var(--accent); color:var(--accent); }
  button.act.primary { background:var(--accent); border-color:var(--accent); color:var(--accent-ink); font-weight:650; }
  button.act.primary:hover:enabled { color:var(--accent-ink); filter:brightness(1.08); }
  button.act.danger { color:var(--red); }
  button.act.danger:hover:enabled { border-color:var(--red); color:var(--red); }
  button.act.small { padding:3px 10px; font-size:12px; border-radius:7px; }
  button.act:disabled { opacity:.38; cursor:not-allowed; }
  button.act.busy::after { content:""; width:11px; height:11px; border-radius:50%;
        border:2px solid currentColor; border-top-color:transparent; animation:spin .7s linear infinite; }
  @keyframes spin { to { transform:rotate(360deg); } }
  input[type=number], input[type=text] { border:1px solid var(--line); border-radius:9px;
        padding:6px 9px; font:inherit; background:var(--card); color:var(--ink); }
  input[type=text] { min-width:220px; }

  /* ---------- detail panel ---------- */
  .panel { padding:0; overflow:hidden; }
  .dep-head { display:flex; align-items:flex-start; gap:12px; flex-wrap:wrap;
              padding:16px 18px 4px; }
  .dep-name { font-size:19px; font-weight:750; line-height:1.25; }
  .dep-sub { color:var(--dim); font-size:12px; word-break:break-all; }
  .dep-pills { margin-left:auto; display:flex; gap:7px; flex-wrap:wrap; align-items:center; }
  .kpis { display:grid; grid-template-columns:repeat(auto-fit, minmax(145px, 1fr)); gap:10px; padding:12px 18px 2px; }
  .kpi { border:1px solid var(--line2); background:var(--btn); border-radius:12px; padding:10px 13px;
         text-align:left; font:inherit; color:inherit; }
  button.kpi:hover { border-color:var(--accent); }
  .kpi-n { font-size:23px; font-weight:750; line-height:1.15; }
  .kpi-l { font-size:12px; color:var(--dim); }
  .kpi-s { font-size:11px; color:var(--faint); }
  .kpi.alert .kpi-n { color:var(--amber); }
  .kpi.bad .kpi-n { color:var(--red); }
  .pipe-wrap { padding:14px 18px 4px; }
  .pipe-wrap h3 { font-size:13px; color:var(--dim); margin:0 0 10px; font-weight:650; }
  .pipe { display:flex; flex-wrap:wrap; gap:8px; align-items:stretch; }
  .stage { --c:var(--faint); flex:1 1 138px; min-width:128px; background:var(--btn);
           border:1px solid var(--line2); border-top:3px solid var(--c); border-radius:11px; padding:9px 11px; }
  .stage.st-ok { --c:var(--green); } .stage.st-warn { --c:var(--amber); }
  .stage.st-bad { --c:var(--red); } .stage.st-off { --c:var(--faint); }
  .stage.st-unknown { --c:var(--faint); }
  .stage-n { font-size:20px; font-weight:750; color:var(--c); line-height:1.1; }
  .stage-l { font-size:12px; font-weight:650; margin:1px 0 2px; }
  .stage-d { font-size:11.5px; color:var(--dim); overflow:hidden; text-overflow:ellipsis; }
  .pipe-arrow { align-self:center; color:var(--faint); font-size:14px; flex:none; }
  .alerts { padding:8px 18px 0; display:grid; gap:7px; }
  .alert { border-radius:10px; padding:9px 13px; font-size:13px; border:1px solid; }
  .alert.warn { background:transparent; border-color:var(--amber); color:var(--amber); }
  .alert.bad { background:transparent; border-color:var(--red); color:var(--red); }
  .alert.good { background:transparent; border-color:var(--green); color:var(--green); }

  .actionbar { display:flex; gap:16px; flex-wrap:wrap; padding:14px 18px 6px; }
  .agroup-l { font-size:11px; color:var(--faint); margin-bottom:5px; font-weight:650; letter-spacing:.04em; }
  .subtabs { display:flex; gap:2px; padding:6px 18px 0; border-bottom:1px solid var(--line);
             overflow-x:auto; margin-top:8px; }
  .subtabs button { border:none; background:none; font:inherit; font-size:13.5px; color:var(--dim);
                    padding:8px 13px; cursor:pointer; border-bottom:2.5px solid transparent; white-space:nowrap; }
  .subtabs button:hover { color:var(--ink); }
  .subtabs button.on { color:var(--accent); border-bottom-color:var(--accent); font-weight:700; }
  .subtabs .cnt { font-size:11px; background:var(--sel); color:var(--accent); border-radius:999px;
                  padding:0 7px; margin-left:5px; font-weight:700; }
  .tabpane { padding:16px 18px 18px; }
  .tabpane h3 { font-size:13px; color:var(--dim); margin:16px 0 9px; font-weight:650; }
  .tabpane h3:first-child { margin-top:0; }
  .grid2 { display:grid; grid-template-columns:repeat(auto-fit, minmax(300px, 1fr)); gap:12px; }
  .mini-card { border:1px solid var(--line2); border-radius:12px; padding:13px 15px; background:var(--btn); }
  dl.kv { margin:0; display:grid; grid-template-columns:max-content 1fr; gap:5px 16px; font-size:13px; }
  dl.kv dt { font-weight:650; white-space:nowrap; color:var(--dim); }
  dl.kv dd { margin:0; overflow-wrap:anywhere; }
  .goal { font-size:14px; font-weight:600; }
  .prov-row { display:flex; gap:8px; align-items:flex-start; padding:5px 0; border-bottom:1px solid var(--line2); font-size:13px; }
  .prov-row:last-child { border-bottom:none; }
  .prov-name { font-weight:650; }
  .prov-prob { color:var(--red); font-size:12px; }

  /* tables */
  .tblwrap { overflow-x:auto; border:1px solid var(--line2); border-radius:11px; }
  table.tbl { border-collapse:collapse; width:100%; }
  table.tbl th, table.tbl td { text-align:left; padding:8px 11px; border-bottom:1px solid var(--line2);
                               font-size:13px; vertical-align:top; }
  table.tbl th { color:var(--dim); font-weight:650; font-size:12px; background:var(--btn); white-space:nowrap; }
  table.tbl tbody tr:last-child td { border-bottom:none; }
  .tagchip { font-size:11px; border:1px solid var(--line); border-radius:999px; padding:0 8px; margin:0 4px 3px 0;
             display:inline-block; color:var(--dim); background:var(--card); }

  /* pending draft cards & tasks */
  .pcard, .taskcard { border:1px solid var(--line2); border-left:4px solid var(--amber);
                      border-radius:12px; padding:12px 15px; margin-bottom:10px; background:var(--btn); }
  .pcard.blocked { border-left-color:var(--red); }
  .taskcard { border-left-color:var(--accent); }
  .pcard-head, .tbadges { display:flex; gap:7px; align-items:center; flex-wrap:wrap; margin-bottom:6px; }
  .ptext { font-size:14px; overflow-wrap:anywhere; white-space:pre-wrap; }
  .excerpt { color:var(--dim); font-size:13px; overflow-wrap:anywhere; }
  .rchip { font-size:11.5px; border:1px solid var(--amber); color:var(--amber); border-radius:999px; padding:1px 9px; }
  .kindbadge { font-size:11px; font-weight:750; border-radius:6px; padding:1px 8px; color:#fff; background:var(--accent); letter-spacing:.03em; }
  .kindbadge.k-triage { background:var(--blue); } .kindbadge.k-gen { background:var(--green); }
  .kindbadge.k-notables { background:#8a5cf6; } .kindbadge.k-risk { background:var(--red); }
  .blocked-note { margin-top:8px; border:1px solid var(--red); color:var(--red); border-radius:9px; padding:8px 12px; font-size:12.5px; }
  .pcard-actions { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; align-items:center; }
  .reason-row { display:flex; gap:8px; flex-wrap:wrap; margin-top:9px; align-items:center; }
  .notifrow { display:flex; gap:10px; align-items:flex-start; padding:8px 2px; border-bottom:1px solid var(--line2); font-size:13px; }
  .notifrow:last-child { border-bottom:none; }
  .nkind { font-size:11px; font-weight:700; color:var(--accent); flex:none; padding-top:2px; }
  details.promptbox { margin-top:9px; }
  details.promptbox summary { cursor:pointer; color:var(--accent); font-size:12.5px; }
  details.promptbox pre, pre.raw { background:#10141b; color:#d9e1ea; padding:12px 14px; border-radius:10px;
        overflow:auto; font-size:12px; white-space:pre-wrap; overflow-wrap:anywhere; }
  details.promptbox pre { max-height:340px; margin:8px 0 0; }
  .findings { margin:6px 0 0; padding-left:18px; font-size:13px; }
  .findings li { margin-bottom:3px; }

  /* output */
  .output { margin:0 18px 18px; border:1px solid var(--line); border-radius:12px; overflow:hidden; }
  .out-head { display:flex; gap:9px; align-items:center; padding:10px 14px; background:var(--btn);
              border-bottom:1px solid var(--line2); flex-wrap:wrap; }
  .out-title { font-weight:700; font-size:13.5px; }
  .rc-chip { font-size:11.5px; font-weight:700; border-radius:999px; padding:1px 10px; border:1px solid var(--green); color:var(--green); }
  .rc-chip.rc2 { border-color:var(--amber); color:var(--amber); }
  .rc-chip.rcx { border-color:var(--red); color:var(--red); }
  .out-body { padding:13px 15px; }
  .out-msg { font-size:14px; font-weight:600; margin-bottom:9px; overflow-wrap:anywhere; }
  pre#console { margin:0; border-radius:0; max-height:440px; }

  details.card summary { cursor:pointer; color:var(--dim); font-weight:650; font-size:13px; }
  dl.gloss { margin:10px 0 0; display:grid; grid-template-columns:max-content 1fr; gap:6px 16px; font-size:13px; }
  dl.gloss dt { font-weight:650; white-space:nowrap; }
  dl.gloss dd { margin:0; color:var(--dim); }

  /* toasts */
  #toasts { position:fixed; right:16px; bottom:16px; z-index:60; display:grid; gap:8px; max-width:min(420px, 90vw); }
  .toast { background:var(--card); color:var(--ink); border:1px solid var(--line);
           border-left:4px solid var(--accent); border-radius:11px; padding:10px 14px;
           box-shadow:0 6px 20px rgba(16,24,40,.18); font-size:13px; cursor:pointer; overflow-wrap:anywhere; }
  .toast.good { border-left-color:var(--green); } .toast.bad { border-left-color:var(--red); }
  .toast.warn { border-left-color:var(--amber); }

  @media (max-width: 760px) {
    main.wrap { padding:12px 12px 36px; }
    nav#tabs, .topbar { padding-left:12px; padding-right:12px; }
    .brand-sub { display:none; }
    #freshness { display:none; }
    .pipe-arrow { display:none; }
    input[type=text] { min-width:0; flex:1; }
  }
</style>
</head>
<body>
<header class="topbar" style="position:relative">
  <div class="brand">
    <div class="logo">soc</div>
    <div>
      <div class="brand-name">social-core dashboard</div>
      <div class="brand-sub" id="ledger"></div>
    </div>
  </div>
  <div class="top-actions">
    <span id="freshness"></span>
    <label class="auto-lbl"><input type="checkbox" id="hidebad" checked> <span id="lbl-hide"></span></label>
    <label class="auto-lbl"><input type="checkbox" id="auto" checked> <span id="lbl-auto"></span>
      <select class="sel" id="interval" aria-label="refresh interval">
        <option value="10">10s</option><option value="15" selected>15s</option>
        <option value="30">30s</option><option value="60">60s</option>
      </select>
    </label>
    <button class="act small" id="refresh"></button>
    <button class="act small" id="theme"></button>
    <button class="act small" id="lang" title="language"></button>
  </div>
  <div id="progress"></div>
</header>
<nav id="tabs" aria-label="platforms"></nav>
<main class="wrap">
  <div class="sec-head">
    <h2 id="listtitle"></h2>
    <span class="sec-note" id="listnote"></span>
  </div>
  <div class="cards" id="list"></div>

  <section class="card panel" id="controls" hidden></section>

  <details class="card" id="glossary">
    <summary id="glossary-summary"></summary>
    <dl class="gloss" id="glossary-list"></dl>
  </details>
</main>
<div id="toasts"></div>
<script>
const token = document.querySelector('meta[name=dashboard-token]').content;
const $ = (id) => document.getElementById(id);
let table = null, platform = null, selected = null;
let timer = null, tickTimer = null;
let detailData = null, detailDep = null, detailSeq = 0, detailTimerAt = 0;
let tasksSeq = 0, tasksDep = null;
let activeTab = 'overview';
let lastLoadAt = 0, running = false;
const loadedOnce = {};

const I18N = {
  zh: {
    hide: '只顯示可讀的', auto: '自動更新', refresh: '重新整理',
    themeDark: '深色', themeLight: '淺色',
    title: (p, n) => p + '：' + n + ' 個部署',
    hidden: (n) => '另有 ' + n + ' 個讀不到的部署已隱藏',
    ledger: (p, day) => '共用帳本：' + p + '（第 ' + day + ' 天）',
    deadNote: '這個部署的資料讀不到，控制項已停用：先讓它回到可讀狀態。',
    identity: '身分', folder: '資料夾', consent: '同意', todaySent: '今日送出',
    draftsWaiting: '等你處理的草稿', lastSeen: '最後使用',
    agreed: '已同意 ', notAgreed: '未同意', rehearsal: '排練中（不送出）',
    unreadable: '?（讀不到）', me: '目前這個',
    updatedAgo: (a) => '已更新 ' + a + ' 前', nextIn: (d) => '，' + d + ' 後自動更新',
    agoS: (n) => n + ' 秒', agoM: (n) => n + ' 分鐘', agoH: (n) => n + ' 小時', agoD: (n) => n + ' 天',
    durS: (n) => n + 's', durM: (n) => n + 'm', durH: (n) => n + 'h',
    running: '執行中', pausedWord: '已暫停', queue: '佇列', budget: '讀取額度',
    scopeChip: (n, m) => '範圍 ' + n + ' 個（' + m + ' 已分類）',
    detailLoading: '讀取狀態中…',
    briefFresh: (n, s, next) => '背景 ' + n + ' 則 / ' + s + ' 個來源 / 下次 ' + next,
    briefOff: '背景簡報關閉',
    glossary: '名詞解釋（點開）',
    pipelineTitle: '流程狀態（即時）',
    stage: { briefing: '背景簡報', scope: '巡邏範圍', orders: '判斷工作單',
             drafts: '等你處理的草稿', queue: '佇列與節奏', consent: '同意與送出',
             notify: '通知', providers: '平台連接' },
    stUnknown: '讀不到', stOff: '未啟用',
    stBrief: (s, next) => s + ' 個來源 · 下次 ' + next + ' 後更新',
    stScope: (e, c, err) => '啟用 ' + e + ' / 共 ' + c + (err ? ' · ' + err + ' 個有錯誤' : ''),
    stOrders: (o, d, f) => '待判斷 ' + o + ' · 已完成 ' + d + ' · 失敗 ' + f,
    stDrafts: (p, b) => p + ' 份等你' + (b ? ' · 其中 ' + b + ' 份被平台拒絕原文' : ''),
    stNotify: (n) => n + ' 則未確認',
    stProviders: (t, b) => t + ' 個連接' + (b ? ' · ' + b + ' 個有問題' : ' 都正常'),
    wait_idle: '閒置，等待下一輪', wait_gap: '間隔等待中', wait_scheduled: '已排程',
    wait_paused: '已暫停', wait_cooldown: '冷卻中', wait_daily_cap_reached: '今日已達上限',
    wait_soft_cap_reached: '全機今日總量已達上限', wait_outside_active_hours: '非活躍時段',
    wait_outside_hours_needs_human: '非活躍時段，需人工決定', wait_stuck: '卡住了',
    stageRehearsal: '排練中：什麼都不送出', stageLive: '已同意，可送出',
    stageNoConsentReq: '未要求同意', stageChanged: (n) => '有 ' + n + ' 項設定改過，需重新同意',
    kpiSent: '今日送出', kpiDrafts: '等批草稿', kpiOrders: '工作單待處理',
    kpiNotif: '未確認通知', kpiScope: '巡邏範圍', kpiBudget: '讀取額度剩餘',
    capOf: (n) => '上限 ' + n, usedOf: (n) => '已用 ' + n,
    problemsTitle: '需要注意', noProblems: '目前沒有警示。',
    personaTitle: '語氣與目標', goalLabel: '目標', personaLabel: '語氣',
    noPersona: '還沒有設定語氣（persona）',
    providersTitle: '連接健康', noProviders: '沒有連接資訊',
    readProv: '讀取', writeProv: '送出',
    tabs: { overview: '總覽', attention: '待處理', scope: '巡邏範圍',
            briefing: '背景簡報', knowledge: '知識與研究', records: '記錄' },
    groupRead: '查看', groupWrite: '控制',
    pendingTitle: '等你決定的草稿', notifTitle: '未確認通知', tasksTitle: '工作單（自動載入）',
    manualTitle: '用編號手動放行／退回',
    noPending: '沒有等你決定的草稿。', noNotif: '沒有未確認通知。',
    noTasks: '沒有待處理的工作單。', tasksLoading: '載入工作單中…',
    noScope: '範圍是空的：還沒有加入任何地方，巡邏不會發生。',
    draft: '草稿編號', reasonPh: '原因（退回時必填，會變成改寫指示）',
    waitingFor: (d) => '等了 ' + d,
    blockedByPlatform: '平台拒絕這段原文，規則取消不了。',
    blockFix: (f) => '它要的是：' + f,
    gateReasons: '被壓住的原因',
    approve: '放行', approveForce: '仍要放行（強制）', reject: '退回改寫',
    forceConfirm: '平台認為這段原文不能送。強制放行會記下一筆，你確定嗎？',
    confirmReject: '退回原因',
    origPost: '看原文', ackAll: '全部確認',
    attempt: (n) => '第 ' + n + ' 次', agoHours: (n) => n + ' 小時前',
    promptShow: '看寫作指令（prompt）', findingsTitle: '發現',
    reloadTasks: '重新載入',
    scopeName: '地方', scopeTopic: '主題', scopeTags: '標籤', scopeRisk: '風險',
    scopeOn: '巡邏中', scopeOff: '已暫停巡邏', scopeLast: '上次巡邏', scopeNext: '下次巡邏',
    scopeRows: (n) => n + ' 筆',
    briefingSourcesTitle: '來源', briefingItemsTitle: '目前會給草稿看的背景',
    briefName: '名稱', briefKind: '類型', briefLastOk: '最後成功', briefItems: '筆數',
    briefNew: '新增', briefError: '錯誤', never: '還沒抓過',
    btnBriefingShow: '看背景內容', btnKnowledge: '載入知識', btnResearch: '載入研究排單',
    btnRisk: '風險檢查', btnDigest: '今日摘要',
    knowledgeTitle: '知識層（這個部署保存的筆記）', researchTitle: '研究排單（全機器共用）',
    noKnowledge: '沒有筆記。', noResearch: '研究排單是空的。',
    kId: '編號', kTag: '標籤', kTopic: '主題', kTitle: '標題', kSeen: '最後看到',
    rState: '狀態', rQuery: '查詢', rResults: '結果', rError: '錯誤',
    recordsDb: '資料庫', dbSize: '已用空間', dbRows: '列數', overBudget: '已超過保留上限，建議整理',
    recordsNote: '風險檢查與今日摘要的結果會出現在下方輸出區。',
    outputRaw: '看原始輸出', outputStructured: '看整理後',
    elapsed: (s) => s + 's', rcWord: (n) => 'rc ' + n,
    needsHuman: '需要你決定，看一下待處理。', okDone: '完成',
    actionFailed: '失敗', runningVerb: '執行中',
    unknownN: '?',
    roundPatrol: '新事件', roundOrders: '新工作單', roundIgnored: '略過',
    roundSent: '已送出', roundWaiting: '目前在等', roundDry: '排練模式：這輪什麼都沒有送出。',
    digestTitle: '今日摘要',
    verb: {
      status: ['狀態快照', '印出這個部署的完整狀態：額度、佇列、暫停、provider、設定問題。'],
      pending: ['待批草稿', '列出被閘門壓住、等人放行或退回的草稿。'],
      tasks: ['工作單', '列出還沒回答的工作單（判斷／寫草稿／查名人／風險）。'],
      digest: ['今日摘要', '印出今天的摘要。'],
      risk: ['風險檢查', '列出目前的風險發現，只看資料，不自動處理。'],
      pause: ['暫停送出', '停止送出（讀取與工作單照跑）；恢復前什麼都不送。'],
      resume: ['恢復送出', '清掉暫停與冷卻，下一輪照常送出。'],
      ack: ['確認通知', '把已轉達的通知關掉。'],
      step: ['跑一輪', '執行一輪：背景簡報 → 巡邏 → 對帳 → 送出到期 → 通知 → 工作單。'],
      ok: ['放行草稿', '核准被壓住的草稿，讓它進入節奏佇列。'],
      no: ['退回草稿', '拒絕草稿並重開寫稿單；原因會變成改寫指示。'],
      'briefing show': ['看背景簡報', '看來源、新鮮度與草稿實際會收到的背景。'],
      'briefing refresh': ['刷新背景簡報', '只抓到期（或全部）的來源，更新草稿用的背景。'],
      'scope list': ['查看巡邏範圍', '列出所有地方，含主題與標籤（分類就是寫稿時會讀的欄位）。'],
      'knowledge list': ['知識層', '列出這個部署保存的筆記：標籤、主題、來源與摘要。'],
      'research list': ['研究排單', '列出全機器的研究排單（排單共用，知識各自保存）。'],
    },
    pauseReason: '從儀表板暫停',
    terms: [
      ['流程管線 pipeline', '一輪的八站：背景簡報 → 巡邏範圍 → 判斷工作單 → 等你處理的草稿 → 佇列與節奏 → 同意與送出 → 通知，平台連接在旁邊看。亮黃表示卡在那站，紅表示出問題。'],
      ['部署 deployment', '一個資料夾＝一份 config.toml＋一個 state/；每個平台／帳號各一個。'],
      ['共用帳本 ledger', '這台機器的部署索引（預設 ~/.soc/ledger.db）：哪些資料夾跑過、最後同意的 hash、最後使用時間。'],
      ['同意 consent', '你讀過設定並按下同意。沒有紀錄時是排練：照跑但不送出。'],
      ['排練 dry run', '巡邏、閘門、草稿、佇列、節奏都跑，但沒有任何動作真的送出。'],
      ['等待草稿 drafts', '被閘門壓住、等人放行或退回的草稿數。'],
      ['今日送出 sent', '今天各動作的送出數，來自該部署自己的 DB。'],
      ['可讀 readable', '資料庫打不開時，所有數字都是 unknown（顯示 ?），不是 0。'],
      ['rc 退出碼', '0 成功、1 設定／前提或鎖、2 要人決定、3 短暫問題、4 問錯了、5 讀取額度用完。'],
      ['牆 wall', '平台要求登入、驗證（checkpoint）或限速；工具是硬停，不繞過。'],
      ['pack 平台', '一個平台一個 pack：facebook、ptt、threads；核心不知道任何一家的詞彙。'],
      ['pacer 節奏', '決定何時送出的那一層；送出前必經閘門 gate → 節奏 pacer → 同意 consent。'],
      ['閘門 gate', '草稿送出前的規則檢查：長度、敏感詞、名人、平台本身拒絕的文字。被壓住就等你決定。'],
    ],
  },
  en: {
    hide: 'readable only', auto: 'auto refresh', refresh: 'Refresh',
    themeDark: 'Dark', themeLight: 'Light',
    title: (p, n) => p + ': ' + n + ' deployment(s)',
    hidden: (n) => n + ' unreadable deployment(s) hidden',
    ledger: (p, day) => 'shared ledger: ' + p + ' (day ' + day + ')',
    deadNote: 'This deployment cannot be read, so its controls are disabled: make it readable first.',
    identity: 'identity', folder: 'folder', consent: 'consent', todaySent: 'sent today',
    draftsWaiting: 'drafts waiting for you', lastSeen: 'last seen',
    agreed: 'agreed ', notAgreed: 'not agreed', rehearsal: 'rehearsal (sends nothing)',
    unreadable: '? (unreadable)', me: 'this one',
    updatedAgo: (a) => 'updated ' + a + ' ago', nextIn: (d) => ', next in ' + d,
    agoS: (n) => n + 's', agoM: (n) => n + 'm', agoH: (n) => n + 'h', agoD: (n) => n + 'd',
    durS: (n) => n + 's', durM: (n) => n + 'm', durH: (n) => n + 'h',
    running: 'running', pausedWord: 'paused', queue: 'queue', budget: 'read budget',
    scopeChip: (n, m) => 'scope ' + n + ' (' + m + ' classified)',
    detailLoading: 'reading the state…',
    briefFresh: (n, s, next) => 'briefing ' + n + ' item(s) / ' + s + ' source(s) / next ' + next,
    briefOff: 'briefing off',
    glossary: 'Glossary (click to open)',
    pipelineTitle: 'Flow status (live)',
    stage: { briefing: 'Briefing', scope: 'Patrol scope', orders: 'Decision orders',
             drafts: 'Drafts waiting', queue: 'Queue & pacing', consent: 'Consent & sending',
             notify: 'Notifications', providers: 'Connections' },
    stUnknown: 'unreadable', stOff: 'off',
    stBrief: (s, next) => s + ' source(s) · next in ' + next,
    stScope: (e, c, err) => e + ' of ' + c + ' enabled' + (err ? ' · ' + err + ' with errors' : ''),
    stOrders: (o, d, f) => o + ' open · ' + d + ' done · ' + f + ' failed',
    stDrafts: (p, b) => p + ' waiting' + (b ? ' · ' + b + ' refused by the platform' : ''),
    stNotify: (n) => n + ' unacknowledged',
    stProviders: (t, b) => t + ' connection(s)' + (b ? ' · ' + b + ' with problems' : ' all healthy'),
    wait_idle: 'idle, waiting for the next round', wait_gap: 'in a gap',
    wait_scheduled: 'scheduled', wait_paused: 'paused', wait_cooldown: 'cooldown',
    wait_daily_cap_reached: 'daily cap reached', wait_soft_cap_reached: 'machine-wide day total reached',
    wait_outside_active_hours: 'outside active hours',
    wait_outside_hours_needs_human: 'outside active hours, needs a human',
    wait_stuck: 'stuck',
    stageRehearsal: 'rehearsal: nothing is sent', stageLive: 'agreed, may send',
    stageNoConsentReq: 'consent not required', stageChanged: (n) => n + ' setting(s) changed; re-agree needed',
    kpiSent: 'Sent today', kpiDrafts: 'Drafts to approve', kpiOrders: 'Open orders',
    kpiNotif: 'Unacknowledged', kpiScope: 'Patrol scope', kpiBudget: 'Read budget left',
    capOf: (n) => 'cap ' + n, usedOf: (n) => 'used ' + n,
    problemsTitle: 'Needs attention', noProblems: 'No warnings right now.',
    personaTitle: 'Voice & goal', goalLabel: 'Goal', personaLabel: 'Voice',
    noPersona: 'No voice (persona) set yet',
    providersTitle: 'Connection health', noProviders: 'No connection info',
    readProv: 'Read', writeProv: 'Send',
    tabs: { overview: 'Overview', attention: 'Needs you', scope: 'Scope',
            briefing: 'Briefing', knowledge: 'Knowledge & research', records: 'Records' },
    groupRead: 'View', groupWrite: 'Control',
    pendingTitle: 'Drafts waiting for your decision', notifTitle: 'Unacknowledged notifications',
    tasksTitle: 'Work orders (auto-loaded)',
    manualTitle: 'Approve / reject by draft id',
    noPending: 'No drafts waiting for you.', noNotif: 'No unacknowledged notifications.',
    noTasks: 'No open work orders.', tasksLoading: 'Loading work orders…',
    noScope: 'Scope is empty: no place added yet, so no patrol happens.',
    draft: 'draft id', reasonPh: 'reason (required to reject; becomes the rewrite hint)',
    waitingFor: (d) => 'waiting ' + d,
    blockedByPlatform: 'The platform refuses this exact text; no rule can cancel it.',
    blockFix: (f) => 'It wants: ' + f,
    gateReasons: 'Held by',
    approve: 'Approve', approveForce: 'Approve anyway (force)', reject: 'Reject & rewrite',
    forceConfirm: 'The platform refuses this exact text. Forcing it is recorded. Continue?',
    confirmReject: 'Reason to reject',
    origPost: 'Original', ackAll: 'Ack all',
    attempt: (n) => 'attempt ' + n, agoHours: (n) => n + 'h ago',
    promptShow: 'Show the writing prompt', findingsTitle: 'Findings',
    reloadTasks: 'Reload',
    scopeName: 'Place', scopeTopic: 'Topic', scopeTags: 'Tags', scopeRisk: 'Risk',
    scopeOn: 'patrolling', scopeOff: 'patrol paused', scopeLast: 'Last patrol', scopeNext: 'Next patrol',
    scopeRows: (n) => n + ' rows',
    briefingSourcesTitle: 'Sources', briefingItemsTitle: 'Background the drafts will see now',
    briefName: 'Name', briefKind: 'Kind', briefLastOk: 'Last ok', briefItems: 'Items',
    briefNew: 'New', briefError: 'Error', never: 'never fetched',
    btnBriefingShow: 'Show briefing items', btnKnowledge: 'Load knowledge', btnResearch: 'Load research queue',
    btnRisk: 'Run risk check', btnDigest: 'Today digest',
    knowledgeTitle: 'Knowledge (this deployment)', researchTitle: 'Research queue (machine-wide)',
    noKnowledge: 'No notes yet.', noResearch: 'Research queue is empty.',
    kId: 'id', kTag: 'tag', kTopic: 'topic', kTitle: 'title', kSeen: 'last seen',
    rState: 'state', rQuery: 'query', rResults: 'results', rError: 'error',
    recordsDb: 'Database', dbSize: 'Size', dbRows: 'Rows', overBudget: 'Over the retention budget; consider pruning',
    recordsNote: 'Risk check and digest results appear in the output panel below.',
    outputRaw: 'Show raw output', outputStructured: 'Show formatted',
    elapsed: (s) => s + 's', rcWord: (n) => 'rc ' + n,
    needsHuman: 'A human must decide: see Needs you.', okDone: 'Done',
    actionFailed: 'Failed', runningVerb: 'Running',
    unknownN: '?',
    roundPatrol: 'new events', roundOrders: 'new orders', roundIgnored: 'ignored',
    roundSent: 'sent', roundWaiting: 'now waiting', roundDry: 'Rehearsal: this round sent nothing.',
    digestTitle: 'Today digest',
    verb: {
      status: ['Status snapshot', 'Print the full status: budget, queue, pause, providers, config problems.'],
      pending: ['Drafts waiting', 'List drafts the gate holds until you approve or reject.'],
      tasks: ['Work orders', 'List open work orders (triage / gen / notables / risk).'],
      digest: ['Today digest', 'Print today summary.'],
      risk: ['Risk check', 'List current findings; data only, nothing auto-acts.'],
      pause: ['Pause sending', 'Stop sending (reads and orders keep running); nothing goes out until resumed.'],
      resume: ['Resume sending', 'Clear pause and cooldown; the next round sends what is due.'],
      ack: ['Ack notifications', 'Close the notifications already delivered.'],
      step: ['Run one round', 'Briefing -> patrol -> reconcile -> drain due sends -> notify -> orders.'],
      ok: ['Approve draft', 'Approve a held draft into the paced queue.'],
      no: ['Reject draft', 'Reject it and reopen the writing order; the reason becomes the rewrite hint.'],
      'briefing show': ['Show briefing', 'Sources, freshness, and the background drafts receive.'],
      'briefing refresh': ['Refresh briefing', 'Fetch the due sources now.'],
      'scope list': ['Show patrol scope', 'All places with topic and tags (the fields prompts read).'],
      'knowledge list': ['Knowledge', 'Notes this deployment keeps: tag, topic, source, summary.'],
      'research list': ['Research queue', 'The machine-wide queue (shared queue, per-deployment knowledge).'],
    },
    pauseReason: 'paused from the dashboard',
    terms: [
      ['flow pipeline', 'The eight stages of one round: briefing -> patrol scope -> decision orders -> drafts waiting -> queue & pacing -> consent & sending -> notifications, with connections beside it. Amber means stuck at that stage; red means broken.'],
      ['deployment', 'One folder = one config.toml + one state/; one per platform/account.'],
      ['shared ledger', 'This machine index of its deployments (default ~/.soc/ledger.db): which folders ran, the last agreed hash, when.'],
      ['consent', 'The operator read the settings and agreed. Without a record the deployment rehearses: it runs, but sends nothing.'],
      ['dry run', 'Patrol, gate, drafts, queue and pacing all run, but no action is really sent.'],
      ['drafts waiting', 'Drafts the gate is holding until a human approves or rejects.'],
      ['sent today', 'Sends per kind today, counted from the deployment DB itself.'],
      ['readable', 'When the DB cannot be opened every number is unknown (shown as ?), not 0.'],
      ['rc exit code', '0 ok, 1 settings/precondition or lock, 2 a human must decide, 3 transient, 4 asked wrong, 5 read budget spent.'],
      ['wall', 'The platform wants a login, a checkpoint or a slower rate; the tool stops, it never goes around.'],
      ['pack', 'One pack per platform: facebook, ptt, threads; the core knows no platform vocabulary.'],
      ['pacer', 'The layer that decides when to send; every send passes gate -> pacer -> consent.'],
      ['gate', 'Rules checked before a draft may send: length, sensitive words, notables, text the platform itself refuses. Held drafts wait for you.'],
    ],
  },
};
let lang = localStorage.getItem('dash-lang') || 'zh';
const t = (key, ...args) => {
  const v = I18N[lang][key];
  return typeof v === 'function' ? v(...args) : v;
};
const verbLabel = (verb) => (t('verb')[verb] || [verb, ''])[0];
const verbDesc = (verb) => (t('verb')[verb] || [verb, ''])[1];

/* --------------------------------------------------------------- helpers */
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
}
function pill(text, cls) { return el('span', 'pill' + (cls ? ' ' + cls : ''), text); }
function fmtAgo(ts) {
  if (!ts) return '?';
  const s = Math.max(0, Math.floor(Date.now() / 1000 - ts));
  if (s < 60) return t('agoS', s);
  if (s < 3600) return t('agoM', Math.floor(s / 60));
  if (s < 86400) return t('agoH', Math.floor(s / 3600));
  return t('agoD', Math.floor(s / 86400));
}
function fmtDur(sec) {
  const s = Math.max(0, Math.round(Number(sec) || 0));
  if (s < 60) return t('durS', s);
  if (s < 3600) return t('durM', Math.floor(s / 60));
  return t('durH', Math.floor(s / 3600));
}
function fmtClock(ts) {
  if (!ts) return '?';
  return new Date(ts * 1000).toLocaleString(lang === 'zh' ? 'zh-TW' : 'en-US');
}
function relSpan(ts) {
  const s = el('span', 'rel', fmtAgo(ts));
  s.dataset.ts = ts;
  s.title = fmtClock(ts);
  return s;
}
function linkEl(url, text) {
  const a = el('a', null, text);
  a.href = url; a.target = '_blank'; a.rel = 'noopener';
  return a;
}
function unwrap(obj) {
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return obj || {};
  if (obj.data && typeof obj.data === 'object' && !Array.isArray(obj.data) &&
      ('ok' in obj || 'command' in obj || 'verb' in obj)) return obj.data;
  return obj;
}
function toast(text, kind) {
  const box = $('toasts');
  const d = el('div', 'toast' + (kind ? ' ' + kind : ''), text);
  d.onclick = () => d.remove();
  box.appendChild(d);
  setTimeout(() => { if (d.parentNode) d.remove(); }, 6000);
}
function progress(on) {
  const p = $('progress');
  if (!p) return;
  p.className = on ? 'on' : 'done';
  if (!on) setTimeout(() => { p.className = ''; }, 350);
}
function entryOf(key) {
  return (table.deployments || []).find(d => d.deployment === key) || null;
}
function setRunning(on, btn) {
  running = on;
  document.querySelectorAll('#controls button.act').forEach(b => {
    b.disabled = on;
    b.classList.toggle('busy', on && b === btn);
  });
  progress(on);
}

/* ------------------------------------------------------------ operations */
function button(label, verb, fields, cls, title) {
  const b = el('button', 'act' + (cls ? ' ' + cls : ''), label);
  if (title) b.title = title;
  b.onclick = () => act(verb, fields || {}, {btn: b});
  return b;
}

async function act(verb, fields, opts) {
  opts = opts || {};
  if (running) return;
  const dep = opts.deployment || selected;
  setRunning(true, opts.btn);
  let answer;
  try {
    const r = await fetch('/api/action', {
      method: 'POST',
      headers: {'Content-Type': 'application/json', 'X-Dashboard-Token': token},
      body: JSON.stringify({deployment: dep, verb: verb, fields: fields || {}}),
    });
    answer = await r.json();
  } catch (e) {
    answer = {error: String(e), rc: null, elapsed_s: 0};
  }
  setRunning(false);
  if (answer.error) {
    toast(verbLabel(verb) + ': ' + answer.error, 'bad');
    if (!opts.silent) showOutput(verb, answer, null);
    return null;
  }
  let data = null;
  try { data = JSON.parse(answer.stdout || ''); } catch (e) { data = null; }
  const domain = unwrap(data || {});
  if (!opts.silent) showOutput(verb, answer, domain);
  else if (opts.onData) opts.onData(domain, answer);
  const rc = answer.rc;
  const label = verbLabel(verb);
  if (rc === 2) toast(label + ': ' + t('needsHuman'), 'warn');
  else if (rc === 0) toast(label + ': ' + t('okDone') + ' (' + t('elapsed', answer.elapsed_s) + ')', 'good');
  else if (rc != null) toast(label + ': ' + t('rcWord', rc) + ' (' + t('elapsed', answer.elapsed_s) + ')', rc === 5 ? 'warn' : 'bad');
  const writeVerbs = ['pause', 'resume', 'ack', 'ok', 'no', 'step', 'briefing refresh'];
  if (writeVerbs.includes(verb) && dep === selected) {
    detailData = null;   /* load() refetches the detail for a cleared cache */
    load();
  }
  return {answer: answer, data: domain};
}

/* -------------------------------------------------------- output panel */
function showOutput(verb, answer, domain) {
  const box = $('output');
  if (!box) return;
  box.hidden = false;
  $('output-title').textContent = verbLabel(verb);
  const rc = answer && answer.rc;
  const chip = $('output-rc');
  chip.textContent = t('rcWord', rc == null ? '?' : rc) + ' · ' + t('elapsed', answer ? answer.elapsed_s : '?');
  chip.className = 'rc-chip' + (rc === 0 ? '' : rc === 2 || rc === 5 ? ' rc2' : ' rcx');
  const body = $('output-body');
  body.textContent = '';
  const raw = $('console');
  raw.hidden = true;
  $('output-rawbtn').textContent = t('outputRaw');
  $('output-rawbtn').onclick = () => {
    raw.hidden = !raw.hidden;
    $('output-rawbtn').textContent = raw.hidden ? t('outputRaw') : t('outputStructured');
  };
  raw.textContent = '$ ' + verb + '   (rc ' + rc + ', ' + (answer ? answer.elapsed_s : '?') + 's)\n\n' +
    ((answer && answer.stdout) || '') +
    (answer && answer.stderr ? '\n--- stderr ---\n' + answer.stderr : '');
  const handled = domain ? renderStructured(verb, domain, body, answer) : false;
  if (!handled) {
    raw.hidden = false;
    if (answer && answer.error) body.appendChild(el('div', 'bad', answer.error));
  }
  box.scrollIntoView({behavior: 'smooth', block: 'nearest'});
}

function kvTable(box, pairs) {
  const dl = el('dl', 'kv');
  for (const [k, v] of pairs) {
    if (v == null || v === '') continue;
    dl.append(el('dt', null, k), el('dd', null, String(v)));
  }
  if (dl.childNodes.length) box.appendChild(dl);
  return dl.childNodes.length > 0;
}

function renderStructured(verb, data, box, answer) {
  const msg = answer && answer.stdout ? safeMsg(answer.stdout) : '';
  if (msg) box.appendChild(el('div', 'out-msg', msg));
  const d = data || {};
  if (verb === 'tasks') return renderTasks(box, d.tasks || []);
  if (verb === 'pending') return renderPendingList(box, d.pending || []);
  if (verb === 'scope list') { renderScopeInto(box, d.scope || []); return true; }
  if (verb === 'knowledge list') return renderKnowledgeInto(box, d.rows || []);
  if (verb === 'research list') return renderResearchInto(box, d.orders || [], d);
  if (verb === 'briefing show') return renderBriefingShow(box, d);
  if (verb === 'briefing refresh') {
    const lines = [];
    if (d.enabled === false) lines.push(el('div', 'warn', '[briefing] enabled = false'));
    for (const r of d.refreshed || []) lines.push(el('div', null, '✓ ' + r));
    for (const e of d.errors || []) lines.push(el('div', 'bad', e));
    lines.push(el('div', 'muted', (d.items || 0) + ' · next ' + fmtDur(d.next_due_s || 0)));
    lines.forEach(n => box.appendChild(n));
    return true;
  }
  if (verb === 'digest') {
    box.appendChild(el('h3', null, t('digestTitle')));
    const pre = el('pre', 'raw', d.digest || '');
    pre.style.margin = '0';
    box.appendChild(pre);
    return true;
  }
  if (verb === 'risk') {
    const items = d.findings || [];
    if (!items.length) { box.appendChild(el('div', 'empty', t('noProblems'))); return true; }
    box.appendChild(el('h3', null, t('findingsTitle') + ' (' + items.length + ')'));
    const ul = el('ul', 'findings');
    for (const f of items) ul.appendChild(el('li', null, f));
    box.appendChild(ul);
    return true;
  }
  if (verb === 'step') return renderRound(box, d);
  if (verb === 'status') {
    const c = d.counts || {};
    return kvTable(box, [
      [t('queue'), JSON.stringify(d.pacer ? d.pacer.queue : '?')],
      [t('budget'), d.read_budget_left == null ? '?' : d.read_budget_left],
      [t('consent'), d.consent ? (d.consent.granted ? t('agreed') + ' ' + String(d.consent.hash || '').slice(0, 12) : t('notAgreed')) : '?'],
      ['counts', JSON.stringify(c)],
      [t('problemsTitle'), (d.config_problems || []).join('; ')],
    ]);
  }
  /* generic result-shaped verbs: ok / no / pause / resume / ack */
  if (d && typeof d === 'object') {
    const pairs = Object.entries(d).filter(([, v]) =>
      v == null || ['string', 'number', 'boolean'].includes(typeof v))
      .map(([k, v]) => [k, v]);
    if (pairs.length) { kvTable(box, pairs); return true; }
  }
  return false;
}
function safeMsg(stdout) {
  try {
    const o = JSON.parse(stdout);
    if (o && typeof o === 'object') {
      if (o.msg) return o.msg;
      if (o.error && o.error.message) return o.error.message;
    }
  } catch (e) { /* plain text */ }
  return '';
}

function renderRound(box, d) {
  const s = d.scout || {};
  const dr = d.drain || {};
  if (d.dry_run) box.appendChild(el('div', 'alert warn', t('roundDry') + ' ' + (d.dry_run_reasons || []).join('; ')));
  const pairs = [
    [t('roundPatrol'), s.events_new == null ? '?' : s.events_new],
    [t('roundOrders'), s.orders_opened == null ? (d.orders || []).length : s.orders_opened],
    [t('roundIgnored'), s.ignored == null ? '?' : s.ignored],
    [t('roundSent'), dr.sent == null ? '?' : dr.sent],
    [t('roundWaiting'), (dr.waiting_for && dr.waiting_for.state) || (d.pacer && d.pacer.waiting_for && d.pacer.waiting_for.state) || '?'],
    [t('kpiNotif'), (d.notifications || []).length],
  ];
  kvTable(box, pairs);
  const sc = d.scout || {};
  if (sc.errors && sc.errors.length) {
    for (const e of sc.errors) box.appendChild(el('div', 'bad', e));
  }
  return true;
}

/* ------------------------------------------------------ pending & tasks */
function renderPendingList(box, rows) {
  box.textContent = '';
  if (!rows.length) { box.appendChild(el('div', 'empty', t('noPending'))); return true; }
  for (const r of rows) box.appendChild(pendingCard(r));
  return true;
}
function pendingCard(r) {
  const card = el('div', 'pcard' + (r.blocked ? ' blocked' : ''));
  const head = el('div', 'pcard-head');
  head.appendChild(pill('#' + r.draft_id, 'info'));
  head.appendChild(el('span', 'muted', r.author || '?'));
  head.appendChild(el('span', 'rel', t('waitingFor', fmtDur(r.waiting_s || 0))));
  if (r.gate) head.appendChild(pill(r.gate, ''));
  if (r.status) head.appendChild(pill(r.status, ''));
  if (r.url) head.appendChild(linkEl(r.url, t('origPost')));
  card.appendChild(head);
  card.appendChild(el('div', 'ptext', r.text || ''));
  const reasons = (r.reasons || []).filter(Boolean);
  if (reasons.length) {
    const lab = el('div', 'faint', t('gateReasons'));
    lab.style.fontSize = '12px'; lab.style.marginTop = '8px';
    card.appendChild(lab);
    const chips = el('div', null);
    chips.style.marginTop = '3px';
    for (const x of reasons) chips.appendChild(el('span', 'rchip', x));
    card.appendChild(chips);
  }
  if (r.blocked) {
    const note = el('div', 'blocked-note');
    note.appendChild(el('div', null, t('blockedByPlatform')));
    if (r.block_fix) note.appendChild(el('div', null, t('blockFix', r.block_fix)));
    if (r.block_atoms && r.block_atoms.length)
      note.appendChild(el('div', 'muted', r.block_atoms.join(', ')));
    card.appendChild(note);
  }
  if (r.note) {
    const n = el('div', 'muted', r.note);
    n.style.fontSize = '12px'; n.style.marginTop = '6px';
    card.appendChild(n);
  }
  const actions = el('div', 'pcard-actions');
  const allow = detailData && detailData.gate_detail
    ? detailData.gate_detail.allow_block_override !== false : true;
  if (r.blocked && allow) {
    const force = button(t('approveForce'), 'ok', {}, 'danger small');
    force.onclick = () => {
      if (confirm(t('forceConfirm'))) act('ok', {draft: r.draft_id, force: true}, {btn: force});
    };
    actions.appendChild(force);
  } else if (!r.blocked) {
    actions.appendChild(button(t('approve'), 'ok', {draft: r.draft_id, force: false}, 'primary small'));
  }
  const noBtn = el('button', 'act small danger', t('reject'));
  actions.appendChild(noBtn);
  card.appendChild(actions);
  const reasonRow = el('div', 'reason-row');
  reasonRow.hidden = true;
  const input = el('input');
  input.type = 'text'; input.placeholder = t('reasonPh'); input.maxLength = 500;
  const confirmNo = el('button', 'act small danger', t('reject'));
  confirmNo.disabled = true;
  input.oninput = () => { confirmNo.disabled = !input.value.trim(); };
  confirmNo.onclick = () => act('no', {draft: r.draft_id, reason: input.value.trim()}, {btn: confirmNo});
  reasonRow.append(input, confirmNo);
  card.appendChild(reasonRow);
  noBtn.onclick = () => {
    reasonRow.hidden = !reasonRow.hidden;
    if (!reasonRow.hidden) input.focus();
  };
  return card;
}

async function loadTasks(fromAuto) {
  const box = $('tasks-box');
  if (!box || running) return;
  const dep = selected;
  const seq = ++tasksSeq;
  if (!fromAuto) box.textContent = '';
  if (!fromAuto) box.appendChild(el('div', 'muted', t('tasksLoading')));
  const res = await act('tasks', {}, {silent: true, deployment: dep});
  if (seq !== tasksSeq || dep !== selected) return;
  box.textContent = '';
  if (!res) { box.appendChild(el('div', 'empty', t('noTasks'))); return; }
  renderTasks(box, (res.data || {}).tasks || []);
  tasksDep = dep;
}
function renderTasks(box, rows) {
  if (box.id !== 'tasks-box') { /* rendered into output panel: heading added there */ }
  if (!rows.length) { box.appendChild(el('div', 'empty', t('noTasks'))); return true; }
  for (const task of rows) box.appendChild(taskCard(task));
  return true;
}
function taskCard(task) {
  const card = el('div', 'taskcard');
  const kind = task.order_kind || task.kind || '?';
  const head = el('div', 'tbadges');
  head.appendChild(el('span', 'kindbadge k-' + kind, kind.toUpperCase()));
  head.appendChild(pill('#' + (task.order_id == null ? '?' : task.order_id), 'info'));
  if (task.attempt && task.attempt > 1) head.appendChild(pill(t('attempt', task.attempt), 'warn'));
  if (task.author) head.appendChild(el('b', null, task.author));
  if (task.container) {
    let where = task.container;
    const bits = [];
    if (task.container_topic) bits.push(t('scopeTopic') + ' ' + task.container_topic);
    if (task.container_tags && task.container_tags.length)
      bits.push(t('scopeTags') + ' ' + task.container_tags.join('/'));
    if (bits.length) where += '（' + bits.join('；') + '）';
    head.appendChild(el('span', 'muted', where));
  }
  if (task.url) head.appendChild(linkEl(task.url, t('origPost')));
  card.appendChild(head);
  if (kind === 'triage') {
    if (task.excerpt) card.appendChild(el('div', 'excerpt', task.excerpt));
    const meta = [];
    if (task.age_h != null) meta.push(t('agoHours', task.age_h));
    if (task.notable_status) meta.push('notable: ' + task.notable_status);
    if (task.reason) meta.push(task.reason);
    if (meta.length) {
      const m = el('div', 'faint', meta.join(' · '));
      m.style.fontSize = '12px'; m.style.marginTop = '5px';
      card.appendChild(m);
    }
    if (task.hint) {
      const h = el('div', 'warn', task.hint);
      h.style.fontSize = '12.5px'; h.style.marginTop = '5px';
      card.appendChild(h);
    }
  } else if (kind === 'gen') {
    const ev = task.event || {};
    if (ev.text) card.appendChild(el('div', 'ptext', ev.text));
    const meta = [];
    if (task.persona) meta.push(t('personaLabel') + ': ' + task.persona);
    if (task.verdict) meta.push(task.verdict);
    if (task.max_chars) meta.push(task.max_chars + ' chars');
    if (task.style_hint) meta.push(t('confirmReject') + ': ' + task.style_hint);
    if (meta.length) {
      const m = el('div', 'faint', meta.join(' · '));
      m.style.fontSize = '12px'; m.style.marginTop = '5px';
      card.appendChild(m);
    }
    if (task.prompt) {
      const det = el('details', 'promptbox');
      det.appendChild(el('summary', null, t('promptShow')));
      det.appendChild(el('pre', null, task.prompt));
      card.appendChild(det);
    }
  } else if (kind === 'notables') {
    if (task.person_url) card.appendChild(linkEl(task.person_url, task.person_url));
    if (task.read_profile_binding)
      card.appendChild(el('div', 'faint', task.read_profile_binding));
  } else if (kind === 'risk') {
    const items = task.findings || [];
    if (items.length) {
      const ul = el('ul', 'findings');
      for (const f of items) ul.appendChild(el('li', null, f));
      card.appendChild(ul);
    }
  } else {
    card.appendChild(el('pre', 'raw', JSON.stringify(task, null, 1)));
  }
  return card;
}

/* ------------------------------------------------------------ scope etc */
function scopeTable(rows) {
  const wrap = el('div', 'tblwrap');
  const tableEl = document.createElement('table');
  tableEl.className = 'tbl';
  const thead = document.createElement('thead');
  const hr = document.createElement('tr');
  for (const h of ['', t('scopeName'), t('scopeTopic'), t('scopeTags'),
                   t('scopeRisk'), t('scopeLast'), t('scopeNext')]) {
    hr.appendChild(el('th', null, h));
  }
  thead.appendChild(hr);
  tableEl.appendChild(thead);
  const tbody = document.createElement('tbody');
  for (const c of rows) {
    const tr = document.createElement('tr');
    const dotTd = document.createElement('td');
    const dot = el('span', 'dot' + (c.enabled ? '' : ' bad'));
    dot.title = c.enabled ? t('scopeOn') : t('scopeOff');
    dotTd.appendChild(dot);
    tr.appendChild(dotTd);
    const nameTd = document.createElement('td');
    if (c.url) nameTd.appendChild(linkEl(c.url, c.key || '?'));
    else nameTd.textContent = c.key || '?';
    if (c.kind) {
      const k = el('div', 'faint', c.kind);
      k.style.fontSize = '11px';
      nameTd.appendChild(k);
    }
    tr.appendChild(nameTd);
    tr.appendChild(el('td', null, c.topic || '—'));
    const tagTd = document.createElement('td');
    const tags = Array.isArray(c.tags) ? c.tags : String(c.tags || '').split(',').map(s => s.trim()).filter(Boolean);
    if (tags.length) for (const tg of tags) tagTd.appendChild(el('span', 'tagchip', tg));
    else tagTd.textContent = '—';
    tr.appendChild(tagTd);
    tr.appendChild(el('td', c.risk === 'high' ? 'bad' : null, c.risk || 'normal'));
    const lastTd = document.createElement('td');
    lastTd.appendChild(el('div', null, c.last_patrol_at ? fmtClock(c.last_patrol_at) : '?'));
    if (c.last_rows != null) lastTd.appendChild(el('div', 'faint', t('scopeRows', c.last_rows)));
    if (c.last_error) {
      const e = el('div', 'bad', c.last_error);
      e.style.fontSize = '12px';
      lastTd.appendChild(e);
    }
    tr.appendChild(lastTd);
    const nextTd = document.createElement('td');
    if (c.next_patrol_at) { nextTd.appendChild(el('div', null, fmtClock(c.next_patrol_at))); nextTd.appendChild(relSpan(c.next_patrol_at)); }
    else nextTd.textContent = '?';
    tr.appendChild(nextTd);
    tbody.appendChild(tr);
  }
  tableEl.appendChild(tbody);
  wrap.appendChild(tableEl);
  return wrap;
}
function renderScopeInto(box, rows) {
  box.textContent = '';
  if (!rows.length) { box.appendChild(el('div', 'empty', t('noScope'))); return; }
  box.appendChild(scopeTable(rows));
}
function renderKnowledgeInto(box, rows) {
  box.textContent = '';
  if (!rows.length) { box.appendChild(el('div', 'empty', t('noKnowledge'))); return true; }
  const wrap = el('div', 'tblwrap');
  const tableEl = document.createElement('table'); tableEl.className = 'tbl';
  const thead = document.createElement('thead');
  const hr = document.createElement('tr');
  for (const h of [t('kId'), t('kTag'), t('kTopic'), t('kTitle'), t('kSeen')]) hr.appendChild(el('th', null, h));
  thead.appendChild(hr); tableEl.appendChild(thead);
  const tbody = document.createElement('tbody');
  for (const r of rows) {
    const tr = document.createElement('tr');
    tr.appendChild(el('td', 'muted', '#' + r.id));
    tr.appendChild(el('td', null, r.tag || '—'));
    tr.appendChild(el('td', null, r.topic || '—'));
    const td = document.createElement('td');
    td.appendChild(el('div', null, r.title || ''));
    if (r.summary) {
      const s = el('div', 'faint', r.summary);
      s.style.fontSize = '12px';
      td.appendChild(s);
    }
    tr.appendChild(td);
    tr.appendChild(el('td', null, r.last_seen_at ? fmtClock(r.last_seen_at) : '?'));
    tbody.appendChild(tr);
  }
  tableEl.appendChild(tbody); wrap.appendChild(tableEl);
  box.appendChild(wrap);
  return true;
}
function renderResearchInto(box, rows, meta) {
  box.textContent = '';
  if (meta && meta.problem) box.appendChild(el('div', 'bad', meta.problem));
  if (!rows.length) { box.appendChild(el('div', 'empty', t('noResearch'))); return true; }
  const wrap = el('div', 'tblwrap');
  const tableEl = document.createElement('table'); tableEl.className = 'tbl';
  const thead = document.createElement('thead');
  const hr = document.createElement('tr');
  for (const h of [t('kId'), t('rState'), t('rQuery'), t('rResults'), t('rError')]) hr.appendChild(el('th', null, h));
  thead.appendChild(hr); tableEl.appendChild(thead);
  const tbody = document.createElement('tbody');
  for (const r of rows) {
    const tr = document.createElement('tr');
    tr.appendChild(el('td', 'muted', '#' + r.id));
    tr.appendChild(el('td', null, r.state || '?'));
    tr.appendChild(el('td', null, r.query || ''));
    tr.appendChild(el('td', null, r.results_n == null ? '?' : String(r.results_n)));
    tr.appendChild(el('td', 'bad', r.error || ''));
    tbody.appendChild(tr);
  }
  tableEl.appendChild(tbody); wrap.appendChild(tableEl);
  box.appendChild(wrap);
  return true;
}
function renderBriefingShow(box, d) {
  box.textContent = '';
  const items = d.items || [];
  if (!items.length) { box.appendChild(el('div', 'empty', t('noTasks'))); return true; }
  for (const i of items) {
    const row = el('div', 'notifrow');
    row.appendChild(el('span', 'nkind', i.source || ''));
    const mid = el('div');
    mid.appendChild(el('div', null, i.title || ''));
    if (i.summary) {
      const s = el('div', 'faint', i.summary);
      s.style.fontSize = '12px';
      mid.appendChild(s);
    }
    row.appendChild(mid);
    row.appendChild(el('span', 'rel', t('agoHours', i.age_h == null ? '?' : i.age_h)));
    box.appendChild(row);
  }
  if (d.prompt) {
    const det = el('details', 'promptbox');
    det.appendChild(el('summary', null, t('promptShow')));
    det.appendChild(el('pre', null, d.prompt));
    box.appendChild(det);
  }
  return true;
}

/* ------------------------------------------------------------- loadings */
async function load() {
  progress(true);
  let data;
  try {
    const r = await fetch('/api/deployments');
    data = await r.json();
  } catch (e) {
    progress(false);
    toast(String(e), 'bad');
    return;
  }
  progress(false);
  if (data.error) { toast(data.error, 'bad'); return; }
  table = data;
  lastLoadAt = Date.now() / 1000;
  const prev = selected;
  ensure();
  renderTabs(); renderList();
  $('ledger').textContent = t('ledger', table.ledger_path || '', table.day || '');
  updateFreshness();
  if (selected !== prev || !detailData) { renderControls(); fetchDetail(selected, true); }
  else if (detailData) fetchDetail(selected, false);   /* auto-refresh must re-read the detail, not replay the cache */
}

function byPlatform() {
  const out = {};
  for (const d of (table.deployments || [])) {
    const k = d.platform || '?';
    (out[k] = out[k] || []).push(d);
  }
  return out;
}
function sorted(rows) {
  return [...rows].sort((a, b) =>
    (b.me - a.me) || (b.readable - a.readable) ||
    ((b.last_seen_at || 0) - (a.last_seen_at || 0)));
}
function shown(rows) {
  const out = sorted(rows);
  return $('hidebad').checked ? out.filter(d => d.readable) : out;
}
function ensure() {
  const map = byPlatform();
  if (!platform || !map[platform]) {
    const mine = (table.deployments || []).find(d => d.me);
    platform = mine ? (mine.platform || '?') : (Object.keys(map).sort()[0] || null);
  }
  const rows = platform ? shown(map[platform] || []) : [];
  if (!rows.some(d => d.deployment === selected))
    selected = rows.length ? rows[0].deployment : null;
}
function attentionOf(d) {
  return (d.pending_drafts || 0);
}
function renderTabs() {
  const nav = $('tabs');
  nav.textContent = '';
  for (const [name, rows] of Object.entries(byPlatform()).sort()) {
    const b = document.createElement('button');
    b.className = 'ptab' + (name === platform ? ' on' : '');
    const dot = document.createElement('span');
    dot.className = 'pdot' + (rows.some(d => !d.readable) ? ' bad' : '');
    b.append(dot, document.createTextNode(name + ' · ' + rows.length));
    const att = rows.reduce((s, d) => s + attentionOf(d), 0);
    if (att > 0) b.appendChild(el('span', 'pbadge', String(att)));
    b.onclick = () => {
      platform = name; selected = null; detailData = null;
      ensure(); renderTabs(); renderList(); renderControls(); fetchDetail(selected, true);
    };
    nav.appendChild(b);
  }
}
function shortPath(p) {
  p = String(p || '');
  return p.length > 58 ? '…' + p.slice(-57) : p;
}
function agreeText(d) {
  if (!d.readable) return t('unreadable');
  const h = (d.consent_own || {}).hash || '';
  return h ? t('agreed') + h.slice(0, 12) : t('notAgreed');
}
function renderList() {
  const list = $('list');
  list.textContent = '';
  const all = byPlatform()[platform] || [];
  const rows = shown(all);
  $('listtitle').textContent = t('title', platform || '-', rows.length);
  $('listnote').textContent = $('hidebad').checked && rows.length !== all.length
    ? t('hidden', all.length - rows.length) : '';
  for (const d of rows) {
    const card = document.createElement('button');
    card.className = 'dcard' + (d.deployment === selected ? ' on' : '');
    const top = el('div', 'dcard-top');
    const dot = el('span', 'dot' + (d.readable ? '' : ' bad'));
    top.appendChild(dot);
    top.appendChild(el('span', 'dcard-id', d.identity || '?'));
    if (d.me) top.appendChild(el('span', 'me-badge', t('me')));
    card.appendChild(top);
    const meta = el('div', 'dcard-meta', (d.platform || '?') + ' · ' + shortPath(d.config_path));
    meta.title = d.config_path || '';
    card.appendChild(meta);
    const stats = el('div', 'dcard-stats');
    const mk = (n, l, cls) => {
      const s = el('div');
      s.appendChild(el('div', 'stat-n' + (cls ? ' ' + cls : ''), String(n)));
      s.appendChild(el('div', 'stat-l', l));
      return s;
    };
    stats.append(
      mk(d.readable ? d.spend : '?', t('todaySent')),
      mk(d.readable ? d.pending_drafts : '?', t('draftsWaiting'),
         d.readable && d.pending_drafts > 0 ? 'warn' : ''),
    );
    card.appendChild(stats);
    const foot = el('div', 'dcard-foot');
    foot.appendChild(pill(agreeText(d),
      !d.readable ? 'bad' : ((d.consent_own || {}).hash ? 'good' : 'warn')));
    foot.appendChild(el('span', null, t('lastSeen') + ' '));
    foot.appendChild(d.last_seen_at ? relSpan(d.last_seen_at) : el('span', 'rel', '?'));
    card.appendChild(foot);
    card.onclick = () => {
      if (selected !== d.deployment) {
        selected = d.deployment; detailData = null;
        activeTab = 'overview';
        Object.keys(loadedOnce).forEach(k => delete loadedOnce[k]);
        renderList(); renderControls(); fetchDetail(selected, true);
      }
    };
    list.appendChild(card);
  }
  if (!rows.length) list.appendChild(el('div', 'empty', t('noTasks')));
}

/* --------------------------------------------------------- detail panel */
function entry() {
  return (table.deployments || []).find(d => d.deployment === selected) || null;
}

function renderControls() {
  const box = $('controls');
  box.textContent = '';
  const d = entry();
  if (!d) { box.hidden = true; return; }
  box.hidden = false;
  const head = el('div', 'dep-head');
  const titleWrap = el('div');
  titleWrap.appendChild(el('div', 'dep-name', d.identity || '?'));
  const sub = el('div', 'dep-sub', (d.platform || '') + ' · ' + (d.config_path || ''));
  titleWrap.appendChild(sub);
  head.appendChild(titleWrap);
  const pills = el('div', 'dep-pills');
  pills.id = 'dep-pills';
  head.appendChild(pills);
  box.appendChild(head);

  const detail = el('div');
  detail.id = 'detail';
  const loading = el('div', 'muted', t('detailLoading'));
  loading.style.padding = '10px 18px';
  detail.appendChild(loading);
  box.appendChild(detail);

  if (!d.readable) {
    detail.textContent = '';
    const note = el('div', 'bad', t('deadNote'));
    note.style.padding = '0 18px 16px';
    box.appendChild(note);
    return;
  }

  /* action bar */
  const bar = el('div', 'actionbar');
  const vb = t('verb');
  const reads = el('div');
  reads.appendChild(el('div', 'agroup-l', t('groupRead')));
  const rr = el('div', 'row');
  rr.append(
    button(vb.status[0], 'status', null, null, vb.status[1]),
    button(vb.pending[0], 'pending', null, null, vb.pending[1]),
    button(vb.tasks[0], 'tasks', null, null, vb.tasks[1]),
    button(vb.digest[0], 'digest', null, null, vb.digest[1]),
    button(vb.risk[0], 'risk', null, null, vb.risk[1]),
    button(vb['scope list'][0], 'scope list', null, null, vb['scope list'][1]),
    button(vb['knowledge list'][0], 'knowledge list', null, null, vb['knowledge list'][1]),
    button(vb['research list'][0], 'research list', null, null, vb['research list'][1]),
  );
  reads.appendChild(rr);
  const writes = el('div');
  writes.appendChild(el('div', 'agroup-l', t('groupWrite')));
  const wr = el('div', 'row');
  const stepB = button(vb.step[0], 'step', {}, 'primary', vb.step[1]);
  const pauseB = button(vb.pause[0], 'pause', {reason: t('pauseReason')}, 'danger', vb.pause[1]);
  pauseB.id = 'btn-pause';
  const resumeB = button(vb.resume[0], 'resume', null, null, vb.resume[1]);
  resumeB.id = 'btn-resume';
  wr.append(stepB, pauseB, resumeB,
    button(vb.ack[0], 'ack', {all: true}, null, vb.ack[1]),
    button(vb['briefing refresh'][0], 'briefing refresh', null, null, vb['briefing refresh'][1]));
  writes.appendChild(wr);
  bar.append(reads, writes);
  box.appendChild(bar);

  /* subtabs */
  const tabs = el('nav', 'subtabs');
  tabs.id = 'subtabs';
  for (const key of ['overview', 'attention', 'scope', 'briefing', 'knowledge', 'records']) {
    const b = el('button', null, t('tabs')[key]);
    b.dataset.tab = key;
    b.onclick = () => switchTab(key);
    tabs.appendChild(b);
  }
  box.appendChild(tabs);

  /* overview pane */
  const ov = el('div', 'tabpane'); ov.id = 'tab-overview';
  const grid = el('div', 'grid2');
  const personaCard = el('div', 'mini-card');
  personaCard.appendChild(el('h4', null, t('personaTitle')));
  personaCard.id = 'persona-box';
  const provCard = el('div', 'mini-card');
  provCard.appendChild(el('h4', null, t('providersTitle')));
  provCard.id = 'providers-box';
  grid.append(personaCard, provCard);
  ov.appendChild(grid);
  const probCardHolder = el('div');
  probCardHolder.id = 'problems-holder';
  probCardHolder.style.marginTop = '12px';
  ov.appendChild(probCardHolder);
  box.appendChild(ov);

  /* attention pane */
  const att = el('div', 'tabpane'); att.id = 'tab-attention'; att.hidden = true;
  att.appendChild(el('h3', null, t('pendingTitle')));
  const pendBox = el('div'); pendBox.id = 'pending-box'; att.appendChild(pendBox);
  att.appendChild(el('h3', null, t('notifTitle')));
  const notifBox = el('div'); notifBox.id = 'notif-box'; att.appendChild(notifBox);
  const tasksHead = el('div', 'row');
  tasksHead.appendChild(el('h3', null, t('tasksTitle')));
  tasksHead.querySelector('h3').style.margin = '0';
  const reload = el('button', 'act small', t('reloadTasks'));
  reload.onclick = () => loadTasks(false);
  tasksHead.appendChild(reload);
  const thWrap = el('div'); thWrap.style.margin = '16px 0 9px';
  thWrap.appendChild(tasksHead);
  att.appendChild(thWrap);
  const tasksBox = el('div'); tasksBox.id = 'tasks-box'; att.appendChild(tasksBox);
  att.appendChild(el('h3', null, t('manualTitle')));
  const manual = el('div', 'row');
  const mid = document.createElement('input');
  mid.type = 'number'; mid.min = '1'; mid.placeholder = t('draft'); mid.id = 'manual-id';
  const mreason = el('input');
  mreason.type = 'text'; mreason.placeholder = t('reasonPh'); mreason.id = 'manual-reason';
  mreason.maxLength = 500;
  const mok = el('button', 'act', t('verb').ok[0]);
  const mno = el('button', 'act danger', t('verb').no[0]);
  mok.disabled = mno.disabled = true;
  const msync = () => {
    const n = Number(mid.value);
    const good = mid.value !== '' && Number.isInteger(n) && n > 0;
    mok.disabled = !good;
    mno.disabled = !good || !mreason.value.trim();
  };
  mid.oninput = msync; mreason.oninput = msync;
  mok.onclick = () => act('ok', {draft: Number(mid.value), force: false}, {btn: mok});
  mno.onclick = () => act('no', {draft: Number(mid.value), reason: mreason.value.trim()}, {btn: mno});
  manual.append(mid, mreason, mok, mno);
  att.appendChild(manual);
  box.appendChild(att);

  /* scope pane */
  const sc = el('div', 'tabpane'); sc.id = 'tab-scope'; sc.hidden = true;
  const scopeBox = el('div'); scopeBox.id = 'scope-box'; sc.appendChild(scopeBox);
  box.appendChild(sc);

  /* briefing pane */
  const br = el('div', 'tabpane'); br.id = 'tab-briefing'; br.hidden = true;
  const brBox = el('div'); brBox.id = 'briefing-box'; br.appendChild(brBox);
  const brActions = el('div', 'row');
  brActions.style.marginTop = '12px';
  const showB = button(t('btnBriefingShow'), 'briefing show', null, null, t('verb')['briefing show'][1]);
  showB.onclick = async () => {
    const target = $('briefing-items-box');
    const res = await act('briefing show', {}, {silent: true, btn: showB});
    if (res) { target.textContent = ''; renderBriefingShow(target, res.data || {}); }
  };
  brActions.appendChild(showB);
  br.appendChild(brActions);
  br.appendChild(el('h3', null, t('briefingItemsTitle')));
  const itemsBox = el('div'); itemsBox.id = 'briefing-items-box';
  itemsBox.appendChild(el('div', 'empty', '—'));
  br.appendChild(itemsBox);
  box.appendChild(br);

  /* knowledge pane */
  const kn = el('div', 'tabpane'); kn.id = 'tab-knowledge'; kn.hidden = true;
  kn.appendChild(el('h3', null, t('knowledgeTitle')));
  const kRow = el('div', 'row');
  const kBtn = button(t('btnKnowledge'), 'knowledge list', null, null, '');
  kBtn.onclick = () => loadKnowledgeBox(kBtn);
  kRow.appendChild(kBtn);
  kn.appendChild(kRow);
  const kBox = el('div'); kBox.id = 'knowledge-box'; kBox.style.marginTop = '10px';
  kBox.appendChild(el('div', 'empty', '—'));
  kn.appendChild(kBox);
  kn.appendChild(el('h3', null, t('researchTitle')));
  const rRow = el('div', 'row');
  const rBtn = button(t('btnResearch'), 'research list', null, null, '');
  rBtn.onclick = () => loadResearchBox(rBtn);
  rRow.appendChild(rBtn);
  kn.appendChild(rRow);
  const rBox = el('div'); rBox.id = 'research-box'; rBox.style.marginTop = '10px';
  rBox.appendChild(el('div', 'empty', '—'));
  kn.appendChild(rBox);
  box.appendChild(kn);

  /* records pane */
  const rec = el('div', 'tabpane'); rec.id = 'tab-records'; rec.hidden = true;
  rec.appendChild(el('h3', null, t('recordsDb')));
  const dbBox = el('div'); dbBox.id = 'db-box'; rec.appendChild(dbBox);
  const recRow = el('div', 'row');
  recRow.style.marginTop = '14px';
  recRow.append(
    button(t('btnRisk'), 'risk', null, null, t('verb').risk[1]),
    button(t('btnDigest'), 'digest', null, null, t('verb').digest[1]),
  );
  rec.appendChild(recRow);
  const recNote = el('div', 'muted', t('recordsNote'));
  recNote.style.marginTop = '8px'; recNote.style.fontSize = '12.5px';
  rec.appendChild(recNote);
  box.appendChild(rec);

  /* output panel */
  const out = el('section', 'output');
  out.id = 'output'; out.hidden = true;
  const outHead = el('div', 'out-head');
  outHead.appendChild(el('span', 'out-title'));
  outHead.lastChild.id = 'output-title';
  const rcChip = el('span', 'rc-chip', '');
  rcChip.id = 'output-rc';
  outHead.appendChild(rcChip);
  const rawBtn = el('button', 'act small', t('outputRaw'));
  rawBtn.id = 'output-rawbtn';
  const closeBtn = el('button', 'act small', '✕');
  closeBtn.onclick = () => { out.hidden = true; };
  outHead.append(rawBtn, closeBtn);
  out.appendChild(outHead);
  const outBody = el('div', 'out-body');
  outBody.id = 'output-body';
  out.appendChild(outBody);
  out.appendChild(el('pre', null));
  out.lastChild.id = 'console';
  out.lastChild.hidden = true;
  box.appendChild(out);

  switchTab(activeTab);
}

async function loadKnowledgeBox(btn) {
  const res = await act('knowledge list', {}, {silent: true, btn: btn});
  if (res) renderKnowledgeInto($('knowledge-box'), (res.data || {}).rows || []);
}
async function loadResearchBox(btn) {
  const res = await act('research list', {}, {silent: true, btn: btn});
  if (res) renderResearchInto($('research-box'), (res.data || {}).orders || [], res.data || {});
}

function switchTab(key) {
  activeTab = key;
  document.querySelectorAll('#subtabs button').forEach(b => {
    b.classList.toggle('on', b.dataset.tab === key);
  });
  for (const k of ['overview', 'attention', 'scope', 'briefing', 'knowledge', 'records']) {
    const p = $('tab-' + k);
    if (p) p.hidden = k !== key;
  }
  const d = entry();
  if (!d || !d.readable) return;
  if (key === 'attention') loadTasks(false);
  if (key === 'knowledge' && !loadedOnce.knowledge) {
    loadedOnce.knowledge = true;
    (async () => { await loadKnowledgeBox(null); await loadResearchBox(null); })();
  }
}

/* ------------------------------------------------------- detail render */
function stageDetail(stage) {
  const f = stage.facts || {};
  switch (stage.key) {
    case 'briefing':
      return f.enabled ? t('stBrief', f.sources, fmtDur(f.next_due_s))
                       : t('briefOff');
    case 'scope': return t('stScope', f.enabled, f.containers, f.errors);
    case 'orders': return t('stOrders', f.open, f.done, f.failed);
    case 'drafts': return t('stDrafts', f.pending == null ? '?' : f.pending, f.blocked);
    case 'queue': {
      const wk = 'wait_' + f.waiting;
      const w = I18N[lang][wk] ? I18N[lang][wk] : (f.waiting || '?');
      return w + (f.wait_s ? ' · ' + fmtDur(f.wait_s) : '');
    }
    case 'consent': {
      if (!f.required) return t('stageNoConsentReq');
      let s = f.dry_run ? t('stageRehearsal') : t('stageLive');
      if (f.pending && f.dry_run) s += ' · ' + t('rehearsal');
      return s;
    }
    case 'notify': return t('stNotify', f.unack == null ? '?' : f.unack);
    case 'providers': return t('stProviders', f.total, f.bad);
    default: return '';
  }
}

function renderDetailSections(j, opts) {
  opts = opts || {};
  const dep = entry();
  if (!dep) return;
  /* header pills */
  const pills = $('dep-pills');
  if (pills) {
    pills.textContent = '';
    if (j.error) {
      pills.appendChild(pill(j.error, 'bad'));
    } else {
      pills.appendChild(pill(
        (j.paused ? '⏸ ' + t('pausedWord') : '▶ ' + t('running')) +
        (j.paused && j.pause_reason ? ': ' + j.pause_reason : ''),
        j.paused ? 'warn' : 'good'));
      if (j.dry_run) pills.appendChild(pill(t('rehearsal'), 'warn'));
      const cs = j.consent_detail || {};
      pills.appendChild(pill(
        t('consent') + ': ' + (cs.granted ? t('agreed') + (cs.hash_prefix || '') : t('notAgreed')),
        cs.granted ? 'good' : 'warn'));
      pills.appendChild(pill(t('scopeChip', (j.scope || {}).containers || 0,
                               (j.scope || {}).classified || 0), 'info'));
      if (j.fetched_at) pills.appendChild(relSpan(j.fetched_at));
    }
  }
  const pauseB = $('btn-pause'), resumeB = $('btn-resume');
  if (pauseB) pauseB.disabled = !!j.paused;
  if (resumeB) resumeB.disabled = !j.paused;

  const detail = $('detail');
  if (!detail) return;
  detail.textContent = '';
  if (j.error) {
    detail.appendChild(el('div', 'bad', j.error));
    detail.style.padding = '10px 18px';
    for (const id of ['pending-box', 'notif-box', 'tasks-box', 'scope-box',
                      'briefing-box']) {
      const b = $(id);
      if (b) { b.textContent = ''; b.appendChild(el('div', 'empty', j.error)); }
    }
    return;
  }
  detail.style.padding = '';

  /* KPI cards */
  const kpis = el('div', 'kpis');
  const counts = j.counts || {};
  const wo = counts.work_orders || {};
  const pending = j.pending_detail || [];
  const blocked = pending.filter(x => x.blocked).length;
  const scopeList = j.scope_detail || [];
  const scopeEnabled = scopeList.filter(c => c.enabled).length;
  const mkKpi = (label, value, sub, cls, tab) => {
    const b = el('button', 'kpi' + (cls ? ' ' + cls : ''));
    b.appendChild(el('div', 'kpi-n', value == null ? '?' : String(value)));
    b.appendChild(el('div', 'kpi-l', label));
    if (sub) b.appendChild(el('div', 'kpi-s', sub));
    if (tab) b.onclick = () => switchTab(tab);
    else b.disabled = true;
    return b;
  };
  const cap = j.caps || {};
  kpis.append(
    mkKpi(t('kpiSent'), dep.readable ? dep.spend : '?',
          cap.total_daily_cap ? t('capOf', cap.total_daily_cap) : '', '', null),
    mkKpi(t('kpiDrafts'), j.pending_drafts == null ? '?' : j.pending_drafts,
          blocked ? t('stDrafts', pending.length, blocked) : '', blocked ? 'bad' : (pending.length ? 'alert' : ''), 'attention'),
    mkKpi(t('kpiOrders'), wo.open == null ? '?' : wo.open, '', wo.open ? 'alert' : '', 'attention'),
    mkKpi(t('kpiNotif'), j.unacknowledged == null ? '?' : j.unacknowledged, '', j.unacknowledged ? 'alert' : '', 'attention'),
    mkKpi(t('kpiScope'), scopeList.length ? scopeEnabled + '/' + scopeList.length : '?',
          t('scopeChip', (j.scope || {}).containers || 0, (j.scope || {}).classified || 0), '', 'scope'),
    mkKpi(t('kpiBudget'), j.read_budget_left == null ? '?' : j.read_budget_left,
          (j.active || {}).described || '', '', 'overview'),
  );
  detail.appendChild(kpis);

  /* pipeline */
  const pipeWrap = el('div', 'pipe-wrap');
  pipeWrap.appendChild(el('h3', null, t('pipelineTitle')));
  const pipe = el('div', 'pipe');
  (j.pipeline || []).forEach((stage, i) => {
    if (i > 0) pipe.appendChild(el('span', 'pipe-arrow', '→'));
    const st = el('div', 'stage st-' + stage.state);
    const n = stage.n == null ? '?' : stage.state === 'off' ? '—' : stage.n;
    st.appendChild(el('div', 'stage-n', String(n)));
    st.appendChild(el('div', 'stage-l', t('stage')[stage.key] || stage.key));
    const det = stageDetail(stage);
    const dEl = el('div', 'stage-d', det);
    if (stage.key === 'queue' && stage.facts && stage.facts.reason)
      dEl.title = stage.facts.reason;
    if (stage.state === 'unknown') dEl.textContent = t('stUnknown');
    st.appendChild(dEl);
    pipe.appendChild(st);
  });
  pipeWrap.appendChild(pipe);
  detail.appendChild(pipeWrap);

  /* alerts */
  const alerts = el('div', 'alerts');
  const probs = [];
  for (const x of j.config_problems || []) probs.push(['bad', x]);
  const cs2 = j.consent_detail || {};
  if (cs2.pending && cs2.changed != null && cs2.changed > 0)
    probs.push(['warn', t('stageChanged', cs2.changed)]);
  if (j.dry_run && (j.dry_run_reasons || []).length)
    probs.push(['warn', t('rehearsal') + ': ' + j.dry_run_reasons[0]]);
  for (const x of (j.persona_detail || {}).problems || []) probs.push(['warn', x]);
  if (j.briefing && j.briefing.last_error) probs.push(['warn', j.briefing.last_error]);
  if (j.read_stop_reason) probs.push(['warn', j.read_stop_reason]);
  for (const [cls, txt] of probs.slice(0, 5)) alerts.appendChild(el('div', 'alert ' + cls, txt));
  if (probs.length > 5)
    alerts.appendChild(el('div', 'alert warn', '+' + (probs.length - 5)));
  if (alerts.childNodes.length) detail.appendChild(alerts);

  /* persona */
  const pbox = $('persona-box');
  if (pbox) {
    const body = pbox.querySelector('dl, div.body');
    pbox.querySelectorAll('dl, .body').forEach(n => n.remove());
    const pd = j.persona_detail || {};
    const bodyDiv = el('div', 'body');
    if (!pd.id) bodyDiv.appendChild(el('div', 'warn', t('noPersona')));
    else {
      const dl = el('dl', 'kv');
      dl.append(el('dt', null, t('personaLabel')),
                el('dd', null, pd.id + (pd.source ? ' (' + pd.source + ')' : '')));
      if (pd.goal) {
        dl.append(el('dt', null, t('goalLabel')), el('dd', 'goal', pd.goal));
      }
      bodyDiv.appendChild(dl);
      if (pd.brief) {
        const br = el('div', 'muted', pd.brief);
        br.style.fontSize = '12.5px'; br.style.marginTop = '7px';
        bodyDiv.appendChild(br);
      }
    }
    pbox.appendChild(bodyDiv);
  }

  /* providers */
  const prbox = $('providers-box');
  if (prbox) {
    prbox.querySelectorAll('.prov-row, .empty').forEach(n => n.remove());
    const prov = j.providers || {};
    const all = [];
    for (const [grp, label] of [['read', t('readProv')], ['write', t('writeProv')]]) {
      for (const [name, h] of Object.entries(prov[grp] || {})) {
        all.push([label, name, h]);
      }
    }
    if (!all.length) prbox.appendChild(el('div', 'empty', t('noProviders')));
    for (const [label, name, h] of all) {
      const row = el('div', 'prov-row');
      row.appendChild(el('span', 'dot' + (h.ok ? '' : ' bad')));
      const mid = el('div');
      mid.appendChild(el('span', 'prov-name', name));
      mid.appendChild(el('span', 'faint', ' · ' + label));
      if (h.purposes && h.purposes.length)
        mid.appendChild(el('span', 'faint', ' · ' + h.purposes.join(', ')));
      if (!h.ok && h.problems && h.problems.length) {
        for (const p of h.problems) mid.appendChild(el('div', 'prov-prob', p));
      }
      row.appendChild(mid);
      prbox.appendChild(row);
    }
  }

  /* problems list (overview) */
  const ph = $('problems-holder');
  if (ph) {
    ph.textContent = '';
    const card = el('div', 'mini-card');
    card.appendChild(el('h4', null, t('problemsTitle')));
    if (!probs.length) card.appendChild(el('div', 'good', t('noProblems')));
    else {
      const ul = el('ul', 'findings');
      ul.style.marginTop = '0';
      for (const [, txt] of probs) ul.appendChild(el('li', null, txt));
      card.appendChild(ul);
    }
    ph.appendChild(card);
  }

  const typingInPending = (() => {
    const pb = $('pending-box');
    if (!pb) return false;
    if (pb.contains(document.activeElement)) return true;
    return [...pb.querySelectorAll('input')].some(i => i.value.trim());
  })();
  if (!opts.skipPending && !typingInPending) {
    const pb = $('pending-box');
    if (pb) renderPendingList(pb, pending);
  }
  const nb = $('notif-box');
  if (nb && !opts.skipPending) {
    nb.textContent = '';
    const notifs = j.notifications_detail || [];
    if (!notifs.length) nb.appendChild(el('div', 'empty', t('noNotif')));
    else {
      for (const n of notifs) {
        const row = el('div', 'notifrow');
        row.appendChild(el('span', 'nkind', n.kind || ''));
        row.appendChild(el('div', null, n.text || ''));
        if (n.age_s != null) row.appendChild(el('span', 'rel', fmtDur(n.age_s)));
        nb.appendChild(row);
      }
      const ackRow = el('div', 'row');
      ackRow.style.marginTop = '10px';
      ackRow.appendChild(button(t('ackAll'), 'ack', {all: true}, 'small'));
      nb.appendChild(ackRow);
    }
  }
  const sb = $('scope-box');
  if (sb) renderScopeInto(sb, scopeList);
  const bb = $('briefing-box');
  if (bb) {
    bb.textContent = '';
    const b = j.briefing || {};
    const card = el('div', 'mini-card');
    card.appendChild(el('h4', null, t('briefingSourcesTitle')));
    if (!b.enabled) card.appendChild(el('div', 'muted', t('briefOff')));
    else {
      card.appendChild(el('div', null,
        t('briefFresh', b.fresh_items, b.sources, fmtDur(b.next_due_s || 0))));
      if (b.last_error) card.appendChild(el('div', 'warn', b.last_error));
    }
    const sources = j.briefing_sources || [];
    if (sources.length) {
      const wrap = el('div', 'tblwrap');
      wrap.style.marginTop = '10px';
      const tableEl = document.createElement('table'); tableEl.className = 'tbl';
      const thead = document.createElement('thead');
      const hr = document.createElement('tr');
      for (const h of [t('briefName'), t('briefKind'), t('briefLastOk'),
                       t('briefItems'), t('briefNew'), t('briefError')])
        hr.appendChild(el('th', null, h));
      thead.appendChild(hr); tableEl.appendChild(thead);
      const tbody = document.createElement('tbody');
      for (const s of sources) {
        const tr = document.createElement('tr');
        tr.appendChild(el('td', null, s.name || '?'));
        tr.appendChild(el('td', 'muted', s.kind || ''));
        tr.appendChild(el('td', null, s.last_ok ? fmtAgo(s.last_ok) : t('never')));
        tr.appendChild(el('td', null, String(s.last_items == null ? '?' : s.last_items)));
        tr.appendChild(el('td', null, String(s.last_new == null ? '?' : s.last_new)));
        tr.appendChild(el('td', 'bad', s.last_error || ''));
        tbody.appendChild(tr);
      }
      tableEl.appendChild(tbody); wrap.appendChild(tableEl);
      card.appendChild(wrap);
    }
    bb.appendChild(card);
  }
  const dbx = $('db-box');
  if (dbx) {
    dbx.textContent = '';
    const db = j.db_detail || {};
    const dl = el('dl', 'kv');
    const mb = ((db.size_bytes || 0) / 1048576).toFixed(1);
    dl.append(el('dt', null, t('dbSize')), el('dd', null, mb + ' MiB'));
    dl.append(el('dt', null, t('dbRows')), el('dd', null, String(db.rows || 0)));
    dbx.appendChild(dl);
    if (db.over_budget) dbx.appendChild(el('div', 'warn', t('overBudget')));
  }
}

async function fetchDetail(dep, force) {
  if (!dep) return;
  const en = entryOf(dep);
  if (en && !en.readable) return;   /* the dead note already says why */
  const box = $('detail');
  const seq = ++detailSeq;
  const now = Date.now();
  const fromAuto = !force;
  if (!force && detailData && detailDep === dep && now - detailTimerAt < 3000) {
    renderDetailSections(detailData, {skipPending: fromAuto});
    return;
  }
  if (!detailData) {
    if (box) box.textContent = '';
    if (box) box.appendChild(el('div', 'muted', t('detailLoading')));
  }
  let j;
  try {
    const r = await fetch('/api/detail?deployment=' + encodeURIComponent(dep));
    j = await r.json();
  } catch (e) {
    j = {error: String(e)};
  }
  if (seq !== detailSeq || dep !== selected) return;
  detailTimerAt = Date.now();
  detailDep = dep;
  detailData = j;   /* an error is shown as an error, never masked by stale data */
  renderDetailSections(detailData, {skipPending: fromAuto});
}

/* ------------------------------------------------------------ freshness */
function updateFreshness() {
  const elx = $('freshness');
  if (!elx) return;
  if (!lastLoadAt) { elx.textContent = ''; return; }
  let text = t('updatedAgo', fmtAgo(lastLoadAt));
  if ($('auto') && $('auto').checked && !document.hidden) {
    const iv = Number(($('interval') || {}).value || 15);
    const remain = Math.max(0, iv - (Date.now() / 1000 - lastLoadAt));
    text += t('nextIn', fmtDur(remain));
  }
  elx.textContent = text;
  document.querySelectorAll('.rel[data-ts]').forEach(n => {
    n.textContent = fmtAgo(Number(n.dataset.ts));
  });
}

/* --------------------------------------------------------------- glossary */
function renderGlossary() {
  $('glossary-summary').textContent = t('glossary');
  const dl = $('glossary-list');
  dl.textContent = '';
  for (const [term, text] of t('terms')) {
    dl.append(el('dt', null, term), el('dd', null, text));
  }
  for (const [cmd, [label, desc]] of Object.entries(t('verb'))) {
    dl.append(el('dt', null, label + ' (' + cmd + ')'), el('dd', null, desc));
  }
}

/* ------------------------------------------------------------------ theme */
function setTheme(name, persist) {
  document.documentElement.dataset.theme = name;
  if (persist) localStorage.setItem('dash-theme', name);
  $('theme').textContent = name === 'dark' ? t('themeLight') : t('themeDark');
}

function applyLang() {
  document.documentElement.lang = lang === 'zh' ? 'zh-Hant' : 'en';
  $('lbl-hide').textContent = t('hide');
  $('lbl-auto').textContent = t('auto');
  $('refresh').textContent = t('refresh');
  $('lang').textContent = lang === 'zh' ? 'EN' : '中文';
  $('theme').textContent = document.documentElement.dataset.theme === 'dark'
    ? t('themeLight') : t('themeDark');
  renderGlossary();
  if (table) {
    $('ledger').textContent = t('ledger', table.ledger_path || '', table.day || '');
    renderTabs(); renderList(); renderControls();
    if (detailData) renderDetailSections(detailData, {});
    updateFreshness();
  }
}

function schedule() {
  if (timer) { clearInterval(timer); timer = null; }
  if ($('auto').checked) {
    timer = setInterval(() => {
      if (document.hidden) return;
      load();
      if (activeTab === 'attention') loadTasks(true);
    }, Number($('interval').value || 15) * 1000);
  }
}

$('lang').onclick = () => {
  lang = lang === 'zh' ? 'en' : 'zh';
  localStorage.setItem('dash-lang', lang);
  applyLang();
};
$('theme').onclick = () => setTheme(
  document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark', true);
$('refresh').onclick = () => { detailData = null; load(); };
$('hidebad').onchange = () => { ensure(); renderTabs(); renderList(); renderControls(); fetchDetail(selected, true); };
$('auto').onchange = schedule;
$('interval').onchange = schedule;
document.addEventListener('visibilitychange', () => {
  if (!document.hidden && $('auto').checked) load();
});
setTheme(localStorage.getItem('dash-theme') ||
         (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'),
         false);
tickTimer = setInterval(updateFreshness, 1000);
applyLang();
schedule();
load();
</script>
</body>
</html>
"""


def page_html(token):
    """The one page, with the per-process token the write calls must echo."""
    return PAGE.replace("__TOKEN__", str(token))


def _make_handler(cfg, token):
    """A handler class closed over one deployment table and one token."""

    class Handler(BaseHTTPRequestHandler):
        server_version = "social-core-dashboard"

        def log_message(self, fmt, *args):     # no request log on the console
            pass

        # ------------------------------------------------------------ plumbing
        def _send(self, status, ctype, body):
            raw = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _json(self, obj, status=200):
            self._send(status, "application/json; charset=utf-8",
                       json.dumps(obj, ensure_ascii=False))

        def _host_ok(self):
            """The Host header must be an address we bound.

            Without this, a DNS-rebinding page could read the token from `/`
            (the browser would think it is same-origin) and then use it.
            """
            got = str(self.headers.get("Host") or "")
            addr = self.server.server_address
            host, port = addr[0], addr[1]
            allowed = {f"{host}:{port}"}
            if host in ("127.0.0.1", "::1"):
                allowed |= {f"localhost:{port}", f"127.0.0.1:{port}"}
            return got in allowed

        def _origin_ok(self):
            origin = self.headers.get("Origin")
            if not origin:
                return True                  # curl / tests: the token still is
            return origin == f"http://{self.headers.get('Host')}"

        def _token_ok(self):
            return self.headers.get("X-Dashboard-Token") == token

        # --------------------------------------------------------------- GET
        def do_GET(self):
            if not self._host_ok():
                return self._json({"error": "unknown host"}, 403)
            path = self.path.split("?", 1)[0]
            if path == "/":
                return self._send(200, "text/html; charset=utf-8",
                                  page_html(token))
            if path == "/api/deployments":
                try:
                    return self._json(deployments(cfg))
                except Exception as e:       # the page must still say something
                    return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            if path == "/api/detail":
                try:
                    key = parse_qs(urlparse(self.path).query).get(
                        "deployment", [""])[0]
                    return self._json(deployment_detail(
                        find_deployment(cfg, key)))
                except BadRequest as e:
                    return self._json({"error": str(e)}, 400)
                except Exception as e:       # the page must keep working
                    return self._json({"error": f"{type(e).__name__}: {e}"}, 500)
            return self._json({"error": "not found"}, 404)

        # -------------------------------------------------------------- POST
        def do_POST(self):
            if not self._host_ok():
                return self._json({"error": "unknown host"}, 403)
            if self.path.split("?", 1)[0] != "/api/action":
                return self._json({"error": "not found"}, 404)
            if not (self._token_ok() and self._origin_ok()):
                return self._json({"error": "the dashboard token is missing "
                                            "or wrong"}, 403)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 64 * 1024:
                return self._json({"error": "empty or oversized body"}, 400)
            try:
                req = json.loads(self.rfile.read(length))
                entry = find_deployment(cfg, str(req.get("deployment") or ""))
                argv = action_argv(str(req.get("verb") or ""),
                                   req.get("fields") or {})
            except (ValueError, TypeError) as e:
                return self._json({"error": str(e)}, 400)
            try:
                return self._json(run_action(entry, argv))
            except BadRequest as e:
                return self._json({"error": str(e)}, 400)

    return Handler


def make_server(cfg, host="127.0.0.1", port=8765):
    """(httpd, token) - a server the verb can run and a test can stop."""
    token = secrets.token_urlsafe(18)
    httpd = ThreadingHTTPServer((host, port), _make_handler(cfg, token))
    return httpd, token


def serve(cfg, host="127.0.0.1", port=8765, open_browser=False,
          allow_remote=False):
    """Run the dashboard until Ctrl-C."""
    loopback = host in ("127.0.0.1", "localhost", "::1")
    if not loopback and not allow_remote:
        raise ValueError(
            f"refusing to listen on {host!r}: this page can run verbs, so a "
            f"non-local address needs --allow-remote said out loud")
    httpd, _ = make_server(cfg, host=host, port=port)
    url = f"http://{host}:{httpd.server_address[1]}/"
    print(f"dashboard: {url}   (Ctrl-C to stop)", flush=True)
    if not loopback:
        print("warning: reachable from the network; every verb on the page "
              "runs with this machine's permissions", flush=True)
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\ndashboard: stopped", flush=True)
    finally:
        httpd.server_close()
    return 0
