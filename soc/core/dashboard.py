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
  and every write carries the dashboard token stored beside the shared
  ledger (stable across restarts, so open tabs keep working; a random page
  on the internet still cannot post to localhost and approve a draft).
* The deployment is addressed by its shared-ledger key, never by a path in the
  request: a dashboard that could be told where to run would be a remote shell
  with buttons.
"""

import json
import os
import secrets
import sqlite3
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
    "wind show": {},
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
                   "reason": str(waiting.get("reason") or "")[:600],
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
                "problems": [str(x)[:600] for x in (h.get("problems") or [])],
                "warnings": [str(x)[:600] for x in (h.get("warnings") or [])],
                "purposes": [str(x) for x in (h.get("purposes") or [])]}
    return out


def _draft_history(db_path, limit=50):
    """Handled drafts, newest first — the permanent record the attention
    pane shows in place of the (transient) notification list.

    Read-only against the deployment's own database, the same posture as
    `ledger.cross_status`: the dashboard renders what the deployment
    recorded, drafts joined with their event author/container and their
    queue action's status. Pending drafts are excluded — they have their
    own live section above the history. Any failure (missing db, locked,
    older schema) yields an empty history, never a broken detail page.
    """
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    except Exception:
        return []
    try:
        rows = con.execute(
            "SELECT d.id, d.status, d.text, d.created_at, d.updated_at,"
            " e.author, c.key, a.status FROM drafts d"
            " LEFT JOIN events e ON e.id = d.event_id"
            " LEFT JOIN containers c ON c.id = e.container_id"
            " LEFT JOIN actions a ON a.id = d.action_id"
            " WHERE d.status <> 'pending'"
            " ORDER BY d.updated_at DESC, d.id DESC LIMIT ?",
            (int(limit),)).fetchall()
    except Exception:
        return []
    finally:
        con.close()
    return [{"id": r[0], "draft_status": r[1] or "",
             "text": str(r[2] or "")[:200],
             "created_at": float(r[3] or 0), "ts": float(r[4] or r[3] or 0),
             "author": r[5] or "", "container": r[6] or "",
             "action_status": r[7] or ""} for r in rows]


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
            "problems": [str(x)[:600] for x in (persona.get("problems") or [])],
        },
        "counts": d.get("counts") or {},
        "config_problems": [str(x)[:300] for x in (d.get("config_problems") or [])],
        "gate_detail": {
            "problems": [str(x)[:600] for x in (gate.get("problems") or [])],
            "warnings": [str(x)[:600] for x in (gate.get("warnings") or [])],
            "atoms_off": [str(x) for x in (gate.get("atoms_off") or [])],
            "block_possible": bool(gate.get("block_possible")),
            "allow_block_override": bool(gate.get("allow_block_override", True)),
        },
        "caps": {
            "budget_left_today": p.get("budget_left_today"),
            "daily_comment_cap": p.get("daily_comment_cap"),
            "total_daily_cap": p.get("total_daily_cap"),
            "hourly_soft_cap": p.get("hourly_soft_cap"),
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
    try:
        _cfg_file, _state_dir = deployment_paths(entry)
        _db = str(entry.get("db_path") or Path(_state_dir) / "facebook.db")
        out["draft_history"] = _draft_history(_db)
    except Exception:
        out["draft_history"] = []
    return out


# The page is package data shipped beside this module (see
# [tool.setuptools.package-data] in pyproject.toml): keeping the
# HTML/CSS/JS out of this file is what makes the backend readable,
# and tests pin that the file loads and its script parses.
PAGE = Path(__file__).with_name("dashboard_page.html").read_text(
    encoding="utf-8")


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


def _stable_token():
    """The write token, stable across serve restarts.

    A per-process random token orphaned every already-open tab at each
    restart: its POSTs (the tasks auto-load runs on every refresh) failed
    with "the dashboard token is missing or wrong" forever. The token
    lives beside the shared ledger; an unwritable location falls back to
    an ephemeral per-process token — the old behaviour, never a hard
    failure to start serving.
    """
    try:
        path = Path(ledger.shared_path()).parent / "dashboard-token"
    except Exception:
        path = None
    if path is not None:
        try:
            existing = path.read_text(encoding="utf-8").strip()
            if len(existing) >= 32:
                return existing
        except OSError:
            pass
    token = secrets.token_urlsafe(32)
    if path is not None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(token + "\n", encoding="utf-8")
        except OSError:
            pass
    return token


def make_server(cfg, host="127.0.0.1", port=8765):
    """(httpd, token) - a server the verb can run and a test can stop."""
    token = _stable_token()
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
