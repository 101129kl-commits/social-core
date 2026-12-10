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


def deployment_detail(entry):
    """One deployment's live state, read through its own `status --json`.

    The dashboard renders what the verb says instead of reopening the DB
    itself: one surface, one answer. Only the fields the page shows are kept,
    so a change in status's payload shows up as a gap here, not a silent
    second interpretation.
    """
    answer = run_action(entry, ["status"])
    out = {"rc": answer["rc"], "elapsed_s": answer["elapsed_s"], "error": ""}
    try:
        d = json.loads(answer["stdout"])
    except ValueError:
        out["error"] = ("status did not print one JSON document: "
                        + (answer["stderr"] or "")[-300:])
        return out
    p = d.get("pacer") or {}
    b = d.get("briefing") or {}
    scope = d.get("scope") or []
    out.update({
        "paused": bool(p.get("paused")),
        "pause_reason": str(p.get("pause_reason") or ""),
        "queue": p.get("queue") or {},
        "read_budget_left": d.get("read_budget_left"),
        "pending_drafts": len(d.get("pending_drafts") or []),
        "unacknowledged": len(d.get("unacknowledged") or []),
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
  :root { --bg:#f6f7f9; --card:#fff; --ink:#1d2433; --dim:#697386;
          --line:#dde1e8; --accent:#2f6fed; --red:#c4453a; --green:#2e8b57;
          --amber:#a05a00; --hover:#f5f8ff; --sel:#eef3fe; --btn:#fbfcfe; }
  :root[data-theme=dark] { --bg:#14181f; --card:#1c222b; --ink:#e6eaf0;
          --dim:#9aa4b2; --line:#2c3440; --accent:#6ea0ff; --red:#ef7b70;
          --green:#68c08a; --amber:#e0a95a; --hover:#232b36; --sel:#1f2c44;
          --btn:#222a35; }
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
  tbody tr:hover { background:var(--hover); }
  tbody tr.on { background:var(--sel); }
  .badge { font-size:10px; border:1px solid var(--accent); color:var(--accent);
           border-radius:6px; padding:0 4px; margin-left:6px; }
  .pathcell { color:var(--dim); max-width:420px; overflow:hidden;
              text-overflow:ellipsis; white-space:nowrap; }
  .bad { color:var(--red); } .good { color:var(--green); }
  .warn { color:var(--amber); } .muted { color:var(--dim); }
  .row { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; align-items:center; }
  .rowhead { margin-bottom:4px; word-break:break-all; }
  button.act { border:1px solid var(--line); background:var(--btn); border-radius:
               8px; padding:5px 12px; cursor:pointer; font:inherit; color:var(--ink); }
  button.act:hover:enabled { border-color:var(--accent); color:var(--accent); }
  button.act.danger:hover:enabled { border-color:var(--red); color:var(--red); }
  button.act:disabled { opacity:.4; cursor:not-allowed; }
  input[type=number], input[type=text] { border:1px solid var(--line);
         border-radius:8px; padding:5px 8px; font:inherit; background:var(--card);
         color:var(--ink); }
  input[type=text] { min-width:260px; }
  pre { background:#11151c; color:#d9e1ea; padding:12px 14px; border-radius:10px;
        overflow:auto; max-height:420px; font-size:12px; }
  details.card summary { cursor:pointer; color:var(--dim); font-weight:600;
                         font-size:13px; }
  dl { margin:10px 0 0; display:grid; grid-template-columns:max-content 1fr;
       gap:6px 16px; }
  dt { font-weight:600; white-space:nowrap; }
  dd { margin:0; color:var(--dim); }
  .chip { font-size:12px; border:1px solid var(--line); border-radius:999px;
          padding:2px 10px; color:var(--dim); }
  .chip.good { color:var(--green); border-color:var(--green); }
  .chip.warn { color:var(--amber); border-color:var(--amber); }
  .chip.bad { color:var(--red); border-color:var(--red); }
</style>
</head>
<body>
<header>
  <h1>social-core dashboard</h1>
  <span class="path" id="ledger"></span>
  <div class="right">
    <label class="auto"><input type="checkbox" id="hidebad" checked> <span id="lbl-hide"></span></label>
    <label class="auto"><input type="checkbox" id="auto" checked> <span id="lbl-auto"></span></label>
    <button class="act" id="theme"></button>
    <button class="act" id="lang" title="language"></button>
    <button class="act" id="refresh"></button>
  </div>
</header>
<nav id="tabs"></nav>
<main>
  <div class="card">
    <h2 id="listtitle"></h2>
    <table><thead id="head"></thead><tbody id="list"></tbody></table>
  </div>
  <div class="card" id="controls" hidden></div>
  <details class="card" id="glossary">
    <summary id="glossary-summary"></summary>
    <dl id="glossary-list"></dl>
  </details>
  <pre id="console" hidden></pre>
</main>
<script>
const token = document.querySelector('meta[name=dashboard-token]').content;
const $ = (id) => document.getElementById(id);
let table = null, platform = null, selected = null, timer = null;

const I18N = {
  zh: {
    hide: '只顯示可讀的', auto: '自動', refresh: '重新整理',
    identity: 'identity', folder: '資料夾', consent: '同意',
    today: '今日送出', drafts: '等待草稿', lastSeen: '最後使用',
    agreed: '已同意 ', notAgreed: '未同意', unreadable: '?（讀不到）',
    me: '我',
    title: (p, n) => p + '：' + n + ' 個部署',
    hidden: (n) => '（另有 ' + n + ' 個不可讀，已隱藏）',
    ledger: (p, day) => '共用帳本：' + p + '（第 ' + day + ' 天）',
    deadNote: '這個部署的資料庫讀不到，控制項已停用：先讓它回到可讀狀態。',
    draft: '草稿編號', reason: '原因（no 必填）',
    pauseReason: '從儀表板暫停',
    verb: {
      status: ['狀態快照', '印出這個部署的完整狀態：額度、佇列、暫停、provider、設定問題。'],
      pending: ['待批草稿', '列出被閘門壓住、等人 ok／no 的草稿。'],
      tasks: ['工作單', '列出還沒回答的工作單（triage／gen／notables／risk）。'],
      digest: ['今日摘要', '印出今天的摘要；它就是 step 回傳的 digest。'],
      pause: ['暫停送出', '停止送出（讀取與工作單照跑）；恢復前什麼都不送。'],
      resume: ['恢復', '清掉暫停、cooldown 與重試退避，下一輪照常送出。'],
      ack: ['確認通知', '把已轉達的通知關掉（ack --all）。'],
      step: ['跑一輪', '執行一輪：背景簡報 → 巡邏 → 對帳 → 排水 → 通知 → 工作單。'],
      ok: ['放行草稿', '核准被壓住的草稿，讓它進入節奏佇列。'],
      no: ['退回草稿', '拒絕草稿並重開 gen 工作單；原因會變成改寫指示。'],
      'briefing show': ['看背景簡報',
        '印出來源、新鮮度、項目與模型會收到的完整 prompt 區塊。'],
      'briefing refresh': ['刷新背景簡報',
        '只抓到期（或全部）的來源，更新 prompt 用的背景。'],
      'scope list': ['查看 scope',
        '列出容器，含主題與標籤（分類就是 prompt 會讀的欄位）。'],
      'knowledge list': ['知識層',
        '列出這部署保存的筆記：標籤、主題、來源與摘要。'],
      'research list': ['研究排單',
        '列出全機器的研究排單與狀態（排單共用，知識各自保存）。'],
    },
    themeDark: '深色', themeLight: '淺色',
    running: '執行中', queue: '佇列', budget: '讀取額度',
    scopeChip: (n, m) => 'scope ' + n + ' 個（' + m + ' 已分類）',
    detailLoading: '讀取狀態中…',
    briefFresh: (n, s, next) => 'briefing ' + n + ' 則 / ' + s +
      ' 來源 / 下次 ' + next + 's',
    briefOff: 'briefing 關閉',
    glossary: '名詞解釋（點開）',
    terms: [
      ['部署 deployment', '一個資料夾＝一份 config.toml＋一個 state/；每個平台／帳號各一個。'],
      ['共用帳本 ledger', '這台機器的部署索引（預設 ~/.soc/ledger.db）：哪些資料夾跑過、最後同意的 hash、最後使用時間。'],
      ['同意 consent', '操作者讀過設定並按下同意。沒有紀錄時是排練：照跑但不送出。'],
      ['排練 dry run', '巡邏、閘門、草稿、佇列、節奏都跑，但沒有任何動作真的送出。'],
      ['等待草稿 drafts', '被閘門壓住、等人 ok／no 的草稿數。'],
      ['今日送出 sent', '今天各 kind 的送出數，來自該部署自己的 DB。'],
      ['可讀 readable', '資料庫打不開時，所有數字都是 unknown（顯示 ?），不是 0。'],
      ['rc 退出碼', '0 成功、1 設定／前提或鎖、2 要人決定、3 短暫問題、4 問錯了、5 讀取額度用完。'],
      ['牆 wall', '平台要求登入、驗證（checkpoint）或限速；工具是硬停，不繞過。'],
      ['pack 平台', '一個平台一個 pack：facebook、ptt、threads；核心不知道任何一家的詞彙。'],
      ['pacer 節奏', '決定何時送出的那一層；送出前必經閘門 gate → 節奏 pacer → 同意 consent。'],
    ],
  },
  en: {
    hide: 'readable only', auto: 'auto', refresh: 'Refresh',
    identity: 'identity', folder: 'folder', consent: 'consent',
    today: 'sent today', drafts: 'drafts waiting', lastSeen: 'last seen',
    agreed: 'agreed ', notAgreed: 'not agreed', unreadable: '? (unreadable)',
    me: 'me',
    title: (p, n) => p + ': ' + n + ' deployment(s)',
    hidden: (n) => ' (' + n + ' unreadable hidden)',
    ledger: (p, day) => 'shared ledger: ' + p + ' (day ' + day + ')',
    deadNote: 'This deployment cannot be read, so its controls are disabled:'
      + ' make it readable first.',
    draft: 'draft id', reason: 'reason (required for no)',
    pauseReason: 'paused from the dashboard',
    verb: {
      status: ['Status snapshot', 'Print the full status of this deployment: budget, queue, pause, providers, config problems.'],
      pending: ['Drafts waiting', 'List the drafts the gate is holding until a human says ok/no.'],
      tasks: ['Work orders', 'List the open work orders (triage / gen / notables / risk).'],
      digest: ['Today digest', 'Print today summary; it is the digest a step returns.'],
      pause: ['Pause sending', 'Stop sending (reads and work orders keep running); nothing goes out until resumed.'],
      resume: ['Resume', 'Clear pause, cooldown and retry backoff; the next round sends what is due.'],
      ack: ['Ack notifications', 'Close the notifications already delivered (ack --all).'],
      step: ['Run one step', 'Run one round: briefing -> patrol -> reconcile -> drain -> notify -> orders.'],
      ok: ['Approve draft', 'Approve a held draft so it enters the paced queue.'],
      no: ['Reject draft', 'Reject it and reopen the gen order; the reason becomes the rewrite hint.'],
      'briefing show': ['Show briefing',
        'Print sources, freshness, items and the full prompt block the model receives.'],
      'briefing refresh': ['Refresh briefing',
        'Fetch the due sources now, updating the background the prompt uses.'],
      'scope list': ['Show scope',
        'List the containers with their topic and tags (the classification prompts read).'],
      'knowledge list': ['Knowledge',
        'List the notes this deployment keeps: tag, topic, source, summary.'],
      'research list': ['Research queue',
        'The whole machine queue and its state (queue shared, knowledge kept per deployment).'],
    },
    themeDark: 'Dark', themeLight: 'Light',
    running: 'running', queue: 'queue', budget: 'read budget',
    scopeChip: (n, m) => 'scope ' + n + ' (' + m + ' classified)',
    detailLoading: 'reading the state…',
    briefFresh: (n, s, next) => 'briefing ' + n + ' item(s) / ' + s +
      ' source(s) / next ' + next + 's',
    briefOff: 'briefing off',
    glossary: 'Glossary (click to open)',
    terms: [
      ['deployment', 'One folder = one config.toml + one state/; one per platform/account.'],
      ['shared ledger', 'This machine keeps an index of its deployments (default ~/.soc/ledger.db): which folders ran, the last agreed hash, when.'],
      ['consent', 'The operator read the settings and agreed. Without a record the deployment rehearses: it runs, but sends nothing.'],
      ['dry run', 'Patrol, gate, drafts, queue and pacing all run, but no action is really sent.'],
      ['drafts waiting', 'Drafts the gate is holding until a human says ok/no.'],
      ['sent today', 'Sends per kind today, counted from the deployment DB itself.'],
      ['readable', 'When the DB cannot be opened every number is unknown (shown as ?), not 0.'],
      ['rc exit code', '0 ok, 1 settings/precondition or lock, 2 a human must decide, 3 transient, 4 asked wrong, 5 read budget spent.'],
      ['wall', 'The platform wants a login, a checkpoint or a slower rate; the tool stops, it never goes around.'],
      ['pack', 'One pack per platform: facebook, ptt, threads; the core knows no platform vocabulary.'],
      ['pacer', 'The layer that decides when to send; every send passes gate -> pacer -> consent.'],
    ],
  },
};
let lang = localStorage.getItem('dash-lang') || 'zh';
const t = (key, ...args) => {
  const v = I18N[lang][key];
  return typeof v === 'function' ? v(...args) : v;
};

function setTheme(name, persist) {
  document.documentElement.dataset.theme = name;
  if (persist) localStorage.setItem('dash-theme', name);
  $('theme').textContent = name === 'dark' ? t('themeLight') : t('themeDark');
}

async function load() {
  const r = await fetch('/api/deployments');
  table = await r.json();
  $('ledger').textContent = t('ledger', table.ledger_path || '', table.day || '');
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
    ($('hidebad').checked && rows.length !== all.length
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
      m.className = 'badge'; m.textContent = t('me');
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

function button(label, verb, fields, cls, title) {
  const b = document.createElement('button');
  b.className = 'act' + (cls ? ' ' + cls : '');
  b.textContent = label;
  if (title) b.title = title;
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
  const detail = document.createElement('div');
  detail.className = 'row';
  detail.id = 'detail';
  box.appendChild(detail);
  fetchDetail(d.deployment);
  const vb = t('verb');
  const reads = document.createElement('div');
  reads.className = 'row';
  reads.append(button(vb.status[0], 'status', null, null, vb.status[1]),
               button(vb.pending[0], 'pending', null, null, vb.pending[1]),
               button(vb.tasks[0], 'tasks', null, null, vb.tasks[1]),
               button(vb.digest[0], 'digest', null, null, vb.digest[1]),
               button(vb['scope list'][0], 'scope list', null, null,
                      vb['scope list'][1]),
               button(vb['knowledge list'][0], 'knowledge list', null, null,
                      vb['knowledge list'][1]),
               button(vb['research list'][0], 'research list', null, null,
                      vb['research list'][1]));
  box.appendChild(reads);
  const writes = document.createElement('div');
  writes.className = 'row';
  writes.append(
    button(vb.pause[0], 'pause', {reason: t('pauseReason')}, null, vb.pause[1]),
    button(vb.resume[0], 'resume', null, null, vb.resume[1]),
    button(vb.ack[0], 'ack', {all: true}, null, vb.ack[1]),
    button(vb.step[0], 'step', {}, 'danger', vb.step[1]),
    button(vb['briefing show'][0], 'briefing show', null, null,
           vb['briefing show'][1]),
    button(vb['briefing refresh'][0], 'briefing refresh', null, null,
           vb['briefing refresh'][1]));
  box.appendChild(writes);
  const decide = document.createElement('div');
  decide.className = 'row';
  const id = document.createElement('input');
  id.type = 'number'; id.min = '1'; id.placeholder = t('draft');
  const reason = document.createElement('input');
  reason.type = 'text'; reason.placeholder = t('reason');
  const okb = button(vb.ok[0], 'ok', null, null, vb.ok[1]);
  const nob = button(vb.no[0], 'no', null, 'danger', vb.no[1]);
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

const detailCache = {};

function renderDetail(box, j) {
  box.textContent = '';
  const chip = (text, cls) => {
    const s = document.createElement('span');
    s.className = 'chip' + (cls ? ' ' + cls : '');
    s.textContent = text;
    box.appendChild(s);
  };
  if (!j || j.error) { chip((j && j.error) || 'no answer', 'bad'); return; }
  chip((j.paused ? '⏸ ' : '▶ ') +
       (j.paused ? (j.pause_reason || 'paused') : t('running')),
       j.paused ? 'warn' : 'good');
  chip(t('queue') + ': ' + JSON.stringify(j.queue || {}));
  chip(t('budget') + ': ' + (j.read_budget_left ?? '?'));
  const sc = j.scope || {};
  chip(t('scopeChip', sc.containers || 0, sc.classified || 0));
  const b = j.briefing || {};
  if (b.enabled) {
    chip(t('briefFresh', b.fresh_items, b.sources, b.next_due_s),
         b.last_error ? 'warn' : '');
    if (b.last_error) chip(b.last_error, 'warn');
  } else {
    chip(t('briefOff'));
  }
}

async function fetchDetail(dep) {
  const box = $('detail');
  if (!box) return;
  const hit = detailCache[dep];
  if (hit && Date.now() - hit.at < 30000) { renderDetail(box, hit.data); return; }
  box.textContent = t('detailLoading');
  let j;
  try {
    const r = await fetch('/api/detail?deployment=' + encodeURIComponent(dep));
    j = await r.json();
  } catch (e) { j = {error: String(e)}; }
  detailCache[dep] = {at: Date.now(), data: j};
  const now = $('detail');
  if (selected === dep && now) renderDetail(now, j);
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
  delete detailCache[selected];
  load();
}

function renderGlossary() {
  $('glossary-summary').textContent = t('glossary');
  const dl = $('glossary-list');
  dl.textContent = '';
  for (const [term, text] of t('terms')) {
    const dt = document.createElement('dt');
    dt.textContent = term;
    const dd = document.createElement('dd');
    dd.textContent = text;
    dl.append(dt, dd);
  }
  for (const [cmd, [label, desc]] of Object.entries(t('verb'))) {
    const dt = document.createElement('dt');
    dt.textContent = label + ' (' + cmd + ')';
    const dd = document.createElement('dd');
    dd.textContent = desc;
    dl.append(dt, dd);
  }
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
  if (table) { renderTabs(); renderList(); renderControls(); }
}

$('lang').onclick = () => {
  lang = lang === 'zh' ? 'en' : 'zh';
  localStorage.setItem('dash-lang', lang);
  applyLang();
  if (table) $('ledger').textContent = t('ledger', table.ledger_path || '',
                                        table.day || '');
};
$('theme').onclick = () => setTheme(
  document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark', true);
$('refresh').onclick = load;
$('hidebad').onchange = () => { ensure(); renderTabs(); renderList();
                                renderControls(); };
$('auto').onchange = (e) => {
  if (timer) { clearInterval(timer); timer = null; }
  if (e.target.checked) timer = setInterval(load, 15000);
};
setTheme(localStorage.getItem('dash-theme') ||
         (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light'),
         false);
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
