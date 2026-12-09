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
    argv = [verb]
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


PAGE = r"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="dashboard-token" content="__TOKEN__">
<title>social-core dashboard</title>
<style>
  :root { --bg:#f6f7f9; --card:#fff; --ink:#1d2433; --dim:#697386;
          --line:#dde1e8; --accent:#2f6fed; --red:#c4453a; --green:#2e8b57;
          --amber:#a05a00; }
  * { box-sizing: border-box; }
  body { margin:0; font:14px/1.5 system-ui, "Segoe UI", sans-serif;
         background:var(--bg); color:var(--ink); }
  header { padding:14px 20px; background:var(--card); border-bottom:1px solid
           var(--line); display:flex; gap:14px; align-items:baseline;
           flex-wrap:wrap; }
  header h1 { font-size:16px; margin:0 10px 0 0; }
  header .path { color:var(--dim); font-size:12px; word-break:break-all; }
  header .right { margin-left:auto; display:flex; gap:14px; align-items:center; }
  label.auto { color:var(--dim); font-size:12px; user-select:none; }
  nav { display:flex; gap:6px; padding:10px 20px 0; overflow-x:auto;
        white-space:nowrap; }
  nav button { border:1px solid var(--line); background:var(--card); padding:6px
               12px; border-radius:8px 8px 0 0; cursor:pointer; font:inherit;
               color:var(--dim); flex:none; }
  nav button.on { border-bottom-color:var(--card); background:var(--card);
                  color:var(--ink); font-weight:600; }
  .dot { display:inline-block; width:8px; height:8px; border-radius:50%;
         margin-right:6px; background:var(--green); }
  .dot.bad { background:var(--red); }
  main { padding:14px 20px 40px; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:
          10px; padding:14px 16px; margin-bottom:12px; }
  .card h2 { font-size:13px; margin:0 0 10px; color:var(--dim); font-weight:600; }
  table { border-collapse:collapse; width:100%; }
  th, td { text-align:left; padding:6px 10px; border-bottom:1px solid var(--line);
           font-size:13px; }
  th { color:var(--dim); font-weight:600; font-size:12px; }
  tbody tr { cursor:pointer; }
  tbody tr:hover { background:#f5f8ff; }
  tbody tr.on { background:#eef3fe; }
  .badge { font-size:10px; border:1px solid var(--accent); color:var(--accent);
           border-radius:6px; padding:0 4px; margin-left:6px; }
  .pathcell { color:var(--dim); max-width:420px; overflow:hidden;
              text-overflow:ellipsis; white-space:nowrap; }
  .bad { color:var(--red); } .good { color:var(--green); }
  .warn { color:var(--amber); } .muted { color:var(--dim); }
  .row { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; align-items:center; }
  .rowhead { margin-bottom:4px; word-break:break-all; }
  button.act { border:1px solid var(--line); background:#fbfcfe; border-radius:
               8px; padding:5px 12px; cursor:pointer; font:inherit; }
  button.act:hover:enabled { border-color:var(--accent); color:var(--accent); }
  button.act.danger:hover:enabled { border-color:var(--red); color:var(--red); }
  button.act:disabled { opacity:.4; cursor:not-allowed; }
  input[type=number], input[type=text] { border:1px solid var(--line);
         border-radius:8px; padding:5px 8px; font:inherit; }
  input[type=text] { min-width:260px; }
  pre { background:#11151c; color:#d9e1ea; padding:12px 14px; border-radius:10px;
        overflow:auto; max-height:420px; font-size:12px; }
</style>
</head>
<body>
<header>
  <h1>social-core dashboard</h1>
  <span class="path" id="ledger"></span>
  <div class="right">
    <label class="auto"><input type="checkbox" id="hidebad" checked> <span id="lbl-hide"></span></label>
    <label class="auto"><input type="checkbox" id="auto" checked> auto</label>
    <button class="act" id="refresh"></button>
    <button class="act" id="lang" title="language"></button>
  </div>
</header>
<nav id="tabs"></nav>
<main>
  <div class="card">
    <h2 id="listtitle">部署</h2>
    <table><thead id="head"></thead><tbody id="list"></tbody></table>
  </div>
  <div class="card" id="controls" hidden></div>
  <pre id="console" hidden></pre>
</main>
<script>
const token = document.querySelector('meta[name=dashboard-token]').content;
const $ = (id) => document.getElementById(id);
let table = null, platform = null, selected = null, timer = null;

const I18N = {
  zh: {
    hide: '只顯示可讀的', refresh: '重新整理',
    identity: 'identity', folder: '資料夾', consent: '同意',
    today: '今日送出', drafts: '等待草稿', lastSeen: '最後使用',
    agreed: '已同意 ', notAgreed: '未同意', unreadable: '?（讀不到）',
    title: (p, n) => p + '：' + n + ' 個部署',
    hidden: (n) => '（另有 ' + n + ' 個不可讀，已隱藏）',
    deadNote: '這個部署的資料庫讀不到，控制項已停用：先讓它回到可讀狀態。',
    draft: 'draft id', reason: 'reason（no 必填）',
    pauseReason: 'paused from the dashboard', step: '跑一輪 step',
    pause: '暫停送出', resume: '恢復',
  },
  en: {
    hide: 'readable only', refresh: 'Refresh',
    identity: 'identity', folder: 'folder', consent: 'consent',
    today: 'sent today', drafts: 'drafts waiting', lastSeen: 'last seen',
    agreed: 'agreed ', notAgreed: 'not agreed', unreadable: '? (unreadable)',
    title: (p, n) => p + ': ' + n + ' deployment(s)',
    hidden: (n) => ' (' + n + ' unreadable hidden)',
    deadNote: 'This deployment cannot be read, so its controls are disabled:'
      + ' make it readable first.',
    draft: 'draft id', reason: 'reason (required for no)',
    pauseReason: 'paused from the dashboard', step: 'run one step',
    pause: 'Pause sending', resume: 'Resume',
  },
};
let lang = localStorage.getItem('dash-lang') || 'zh';
const t = (key, ...args) => {
  const v = I18N[lang][key];
  return typeof v === 'function' ? v(...args) : v;
};

const hideBad = () => $('hidebad').checked;

async function load() {
  const r = await fetch('/api/deployments');
  table = await r.json();
  $('ledger').textContent = 'shared ledger: ' + (table.ledger_path || '') +
    '  (day ' + (table.day || '') + ')';
  ensure();
  renderTabs(); renderList(); renderControls();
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
  return hideBad() ? out.filter(d => d.readable) : out;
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

function renderTabs() {
  const nav = $('tabs');
  nav.textContent = '';
  for (const [name, rows] of Object.entries(byPlatform()).sort()) {
    const b = document.createElement('button');
    if (name === platform) b.className = 'on';
    const dot = document.createElement('span');
    dot.className = 'dot' + (rows.some(d => !d.readable) ? ' bad' : '');
    b.append(dot, document.createTextNode(name + ' · ' + rows.length));
    b.onclick = () => { platform = name; selected = null; ensure();
                        renderTabs(); renderList(); renderControls(); };
    nav.appendChild(b);
  }
}

function shortPath(p) {
  p = String(p || '');
  return p.length > 58 ? '…' + p.slice(-57) : p;
}

function agree(d) {
  if (!d.readable) return t('unreadable');
  const h = (d.consent_own || {}).hash || '';
  return h ? t('agreed') + h.slice(0, 12) : t('notAgreed');
}

function renderList() {
  const head = $('head'), list = $('list');
  head.textContent = ''; list.textContent = '';
  const all = byPlatform()[platform] || [];
  const rows = shown(all);
  $('listtitle').textContent = t('title', platform, rows.length) +
    (hideBad() && rows.length !== all.length
      ? t('hidden', all.length - rows.length) : '');
  const hr = document.createElement('tr');
  for (const h of ['', t('identity'), t('folder'), t('consent'), t('today'),
                   t('drafts'), t('lastSeen')]) {
    const th = document.createElement('th');
    th.textContent = h;
    hr.appendChild(th);
  }
  head.appendChild(hr);
  for (const d of rows) {
    const tr = document.createElement('tr');
    if (d.deployment === selected) tr.className = 'on';
    const first = document.createElement('td');
    const dot = document.createElement('span');
    dot.className = 'dot' + (d.readable ? '' : ' bad');
    first.appendChild(dot);
    if (d.me) {
      const m = document.createElement('span');
      m.className = 'badge'; m.textContent = 'me';
      first.appendChild(m);
    }
    tr.appendChild(first);
    const add = (text, cls) => {
      const td = document.createElement('td');
      if (cls) td.className = cls;
      td.textContent = text;
      tr.appendChild(td);
      return td;
    };
    add(d.identity || '?');
    add(shortPath(d.config_path), 'pathcell').title = d.config_path || '';
    add(agree(d), !d.readable ? 'bad'
        : ((d.consent_own || {}).hash ? 'good' : 'warn'));
    add(d.readable ? String(d.spend) : '?', d.readable ? '' : 'bad');
    add(d.readable ? String(d.pending_drafts) : '?', d.readable ? '' : 'bad');
    add(d.last_seen_at
        ? new Date(d.last_seen_at * 1000)
            .toLocaleString(lang === 'zh' ? 'zh-TW' : 'en-US') : '?');
    tr.onclick = () => { selected = d.deployment; renderList(); renderControls(); };
    list.appendChild(tr);
  }
}

function entry() {
  return (table.deployments || []).find(d => d.deployment === selected) || null;
}

function button(label, verb, fields, cls) {
  const b = document.createElement('button');
  b.className = 'act' + (cls ? ' ' + cls : '');
  b.textContent = label;
  b.onclick = () => act(verb, fields || {});
  return b;
}

function renderControls() {
  const box = $('controls');
  box.textContent = '';
  const d = entry();
  if (!d) { box.hidden = true; return; }
  box.hidden = false;
  const head = document.createElement('div');
  head.className = 'rowhead';
  const name = document.createElement('b');
  name.textContent = d.identity || '?';
  const where = document.createElement('span');
  where.className = 'muted';
  where.textContent = '  ' + (d.config_path || '');
  head.append(name, where);
  box.appendChild(head);
  if (!d.readable) {
    const note = document.createElement('div');
    note.className = 'bad';
    note.textContent = t('deadNote');
    box.appendChild(note);
    return;
  }
  const reads = document.createElement('div');
  reads.className = 'row';
  reads.append(button('status', 'status'), button('pending', 'pending'),
               button('tasks', 'tasks'), button('digest', 'digest'));
  box.appendChild(reads);
  const writes = document.createElement('div');
  writes.className = 'row';
  writes.append(
    button(t('pause'), 'pause', {reason: t('pauseReason')}),
    button(t('resume'), 'resume'), button('ack --all', 'ack', {all: true}),
    button(t('step'), 'step', {}, 'danger'));
  box.appendChild(writes);
  const decide = document.createElement('div');
  decide.className = 'row';
  const id = document.createElement('input');
  id.type = 'number'; id.min = '1'; id.placeholder = t('draft');
  const reason = document.createElement('input');
  reason.type = 'text'; reason.placeholder = t('reason');
  const okb = button('ok', 'ok', null);
  const nob = button('no', 'no', null, 'danger');
  okb.disabled = nob.disabled = true;
  const sync = () => {
    const n = Number(id.value);
    const good = id.value !== '' && Number.isInteger(n) && n > 0;
    okb.disabled = !good;
    nob.disabled = !good || !reason.value.trim();
  };
  id.oninput = sync; reason.oninput = sync;
  okb.onclick = () => act('ok', {draft: Number(id.value), force: false});
  nob.onclick = () => act('no', {draft: Number(id.value), reason: reason.value});
  decide.append(id, reason, okb, nob);
  box.appendChild(decide);
}

async function act(verb, fields) {
  const out = $('console');
  out.hidden = false;
  out.textContent = '$ ' + verb + '\n…';
  const r = await fetch('/api/action', {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Dashboard-Token': token},
    body: JSON.stringify({deployment: selected, verb: verb, fields: fields}),
  });
  const answer = await r.json();
  out.textContent = answer.error
    ? '$ ' + verb + '  ->  ' + answer.error
    : '$ ' + verb + '   (rc ' + answer.rc + ', ' + answer.elapsed_s + 's)\n\n' +
      (answer.stdout || '') +
      (answer.stderr ? '\n--- stderr ---\n' + answer.stderr : '');
  load();
}

function applyLang() {
  document.documentElement.lang = lang === 'zh' ? 'zh-Hant' : 'en';
  $('lbl-hide').textContent = t('hide');
  $('refresh').textContent = t('refresh');
  $('lang').textContent = lang === 'zh' ? 'EN' : '中文';
  if (table) { renderTabs(); renderList(); renderControls(); }
}

$('lang').onclick = () => {
  lang = lang === 'zh' ? 'en' : 'zh';
  localStorage.setItem('dash-lang', lang);
  applyLang();
};
$('refresh').onclick = load;
$('hidebad').onchange = () => { ensure(); renderTabs(); renderList(); renderControls(); };
$('auto').onchange = (e) => {
  if (timer) { clearInterval(timer); timer = null; }
  if (e.target.checked) timer = setInterval(load, 15000);
};
timer = setInterval(load, 15000);
applyLang();
load();
</script>
</body>
</html>"""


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
