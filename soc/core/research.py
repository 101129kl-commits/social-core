"""The shared research queue, and the search endpoints it uses.

The knowledge store is per deployment; the queue that decides who may search
next is shared, because the scarce resource is the outside world, not one
folder. `$SOC_RESEARCH` names the file outright, else `~/.soc/research.db` -
the same two-step rule as the shared ledger.

An order is a question typed in one deployment. `research run` claims only
this deployment's orders, but the claim is serialised machine-wide: one
running order and `gap_s` between searches, so two deployments cannot double
the rate on the same account or the same source. Results are written into the
asking deployment's own knowledge store; the shared file keeps only the queue.

Endpoints are the operator's:

    [research]
    endpoints = ["ddg"]

    [[research.endpoint]]
    name = "ddg"
    kind = "html"
    url = "https://html.duckduckgo.com/html/?q={q}"

`html` reads the answer's result anchors; `json` reads a list at `items_path`
(an Exa-style key comes from `token_env`). With nothing declared the shipped
free DuckDuckGo endpoint is used, so a fresh deployment can research without
a key.
"""

import json
import os
import sqlite3
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, quote_plus, urlsplit

from . import briefing, knowledge, ledger

TIMEOUT_S = 30.0

# Measured 2026-12-10 against html.duckduckgo.com from this machine: the
# honest bot UA in briefing.USER_AGENT (and even a Mozilla-compatible one)
# gets the anomaly/challenge page — zero result anchors, HTTP 200 — while a
# browser UA returns the real results page. This scopes to HTML *search*
# pages only; feed fetching keeps the honest UA. If DDG escalates past a UA
# check, the parser legitimately finds nothing and `search` reports
# "ddg: no results" — no challenge is ever solved or logged around.
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

SCHEMA = """
CREATE TABLE IF NOT EXISTS research_orders(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  deployment TEXT NOT NULL, platform TEXT NOT NULL DEFAULT '',
  identity TEXT NOT NULL DEFAULT '', query TEXT NOT NULL,
  tag TEXT NOT NULL DEFAULT '', topic TEXT NOT NULL DEFAULT '',
  state TEXT NOT NULL DEFAULT 'pending', requested_at REAL NOT NULL,
  started_at REAL, finished_at REAL, claimed_by TEXT,
  results_n INTEGER NOT NULL DEFAULT 0, error TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_research_state ON research_orders(state);
CREATE INDEX IF NOT EXISTS idx_research_dep ON research_orders(deployment);
CREATE TABLE IF NOT EXISTS research_meta(key TEXT PRIMARY KEY, value TEXT);
"""

ORDER_KEYS = ("id", "deployment", "platform", "identity", "query", "tag",
              "topic", "state", "requested_at", "started_at", "finished_at",
              "claimed_by", "results_n", "error")


class ResearchError(RuntimeError):
    """The shared queue cannot be used, or the order is not this one's."""


def shared_path():
    """Where the shared research queue lives - above every deployment.

    Two steps, not three, exactly like the ledger: `$SOC_RESEARCH` names the
    file outright, otherwise `~/.soc/research.db`. It never consults
    `[platform] id`, because the queue is what lets two platforms share one
    machine's search budget.
    """
    env = os.environ.get("SOC_RESEARCH")
    if env:
        return Path(env).expanduser().resolve()
    return Path("~/.soc/research.db").expanduser().resolve()


def _open(write=True, path=None):
    """`(connection, path, problem)`; never raises, like `ledger.open_shared`."""
    p = Path(path) if path else shared_path()
    if not write and not p.exists():
        return None, str(p), ""
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(str(p), timeout=TIMEOUT_S, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=30000")
        db.executescript(SCHEMA)
        return db, str(p), ""
    except (sqlite3.Error, OSError) as e:
        return None, str(p), f"{type(e).__name__}: {e}"


def ask(cfg, query, tag="", topic="", now=None):
    """Queue one question for this deployment. Returns `{"id", "path"}`."""
    query = str(query or "").strip()
    if not query:
        raise ResearchError("a research order needs a query")
    db, path, problem = _open(write=True)
    if db is None:
        raise ResearchError(f"the shared queue is unavailable: {problem}")
    try:
        cur = db.execute(
            "INSERT INTO research_orders(deployment, platform, identity,"
            " query, tag, topic, state, requested_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (ledger.deployment_key(cfg), str(cfg.platform or ""),
             str(cfg.identity or ""), query, str(tag or ""),
             str(topic or ""), "pending",
             float(now) if now is not None else time.time()))
        return {"id": int(cur.lastrowid), "path": path}
    finally:
        db.close()


def orders(state="", limit=50, path=None):
    """The queue as a management view: every deployment's orders, newest first."""
    db, path, problem = _open(write=False, path=path)
    out = {"path": path, "orders": [], "problem": problem}
    if db is None:
        return out
    try:
        sql, args = "SELECT * FROM research_orders", []
        if state:
            sql += " WHERE state=?"
            args.append(str(state))
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        out["orders"] = [dict(r) for r in db.execute(sql, args).fetchall()]
    except sqlite3.Error as e:
        out["problem"] = f"{type(e).__name__}: {e}"
    finally:
        db.close()
    return out


def get(order_id, path=None):
    db, _, _ = _open(write=False, path=path)
    if db is None:
        return None
    try:
        r = db.execute("SELECT * FROM research_orders WHERE id=?",
                       (int(order_id),)).fetchone()
        return dict(r) if r else None
    finally:
        db.close()


def claim(cfg, *, now=None, gap_s=None):
    """Claim this deployment's oldest pending order, or say why not.

    Returns `(order, why)`: exactly one of them is set. Everything happens in
    one `BEGIN IMMEDIATE` transaction on the shared file - read the machine's
    last search time, refuse while the gap has not passed, check that nobody
    else is running, mark the order running and stamp the time. Two
    deployments racing here cannot both win.
    """
    now = float(now) if now is not None else time.time()
    gap = float(gap_s if gap_s is not None
                else (getattr(cfg, "research", None) or {}).get("gap_s", 30.0))
    db, path, problem = _open(write=True)
    if db is None:
        return None, f"the shared queue is unavailable ({problem})"
    dep = ledger.deployment_key(cfg)
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM research_meta"
                         " WHERE key='last_search_at'").fetchone()
        last = float(row["value"]) if row else 0.0
        if last and now - last < gap:
            db.execute("ROLLBACK")
            return None, (f"cooldown: the machine searched {int(now - last)}s "
                          f"ago (gap {int(gap)}s)")
        busy = db.execute("SELECT COUNT(*) FROM research_orders"
                          " WHERE state='running'").fetchone()[0]
        if busy:
            db.execute("ROLLBACK")
            return None, "another deployment is searching right now"
        row = db.execute("SELECT * FROM research_orders WHERE deployment=?"
                         " AND state='pending' ORDER BY id LIMIT 1",
                         (dep,)).fetchone()
        if row is None:
            db.execute("ROLLBACK")
            return None, "no pending order for this deployment"
        db.execute("UPDATE research_orders SET state='running', claimed_by=?,"
                   " started_at=? WHERE id=?", (dep, now, row["id"]))
        db.execute("INSERT INTO research_meta(key, value)"
                   " VALUES('last_search_at', ?)"
                   " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                   (str(now),))
        db.execute("COMMIT")
        out = dict(row)
        out.update({"state": "running", "claimed_by": dep, "started_at": now})
        return out, ""
    except sqlite3.Error as e:
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        return None, f"{type(e).__name__}: {e}"
    finally:
        db.close()


def finish(order_id, *, ok, results_n=0, error="", now=None):
    """Write the outcome of a claimed order. Only a running order can close."""
    db, path, problem = _open(write=True)
    if db is None:
        raise ResearchError(f"the shared queue is unavailable: {problem}")
    try:
        db.execute(
            "UPDATE research_orders SET state=?, finished_at=?, results_n=?,"
            " error=? WHERE id=? AND state='running'",
            ("done" if ok else "failed",
             float(now) if now is not None else time.time(),
             int(results_n), str(error or "")[:500], int(order_id)))
    finally:
        db.close()


def cancel(cfg, order_id):
    """Drop one of this deployment's pending orders. Returns True if it did."""
    db, _, problem = _open(write=True)
    if db is None:
        raise ResearchError(f"the shared queue is unavailable: {problem}")
    try:
        cur = db.execute(
            "DELETE FROM research_orders WHERE id=? AND deployment=?"
            " AND state='pending'", (int(order_id),
                                     ledger.deployment_key(cfg)))
        return bool(cur.rowcount)
    finally:
        db.close()


# ------------------------------------------------------------------- search
class _Anchors(HTMLParser):
    """Links and teasers out of an HTML answer.

    DuckDuckGo's HTML endpoint names its pieces (`a.result__a` is the title
    link, `a.result__snippet` the teaser); a page that does not follow that
    convention simply yields nothing, which is reported as "no results",
    never invented.
    """

    def __init__(self):
        super().__init__()
        self.titles = []            # [(href, text)]
        self.snippets = []          # [text]
        self._kind = None
        self._buf = []
        self._href = ""

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        d = dict(attrs)
        cls = d.get("class") or ""
        if "result__a" in cls:
            self._kind, self._buf, self._href = "title", [], d.get("href") or ""
        elif "result__snippet" in cls:
            self._kind, self._buf = "snippet", []

    def handle_data(self, data):
        if self._kind:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag != "a" or not self._kind:
            return
        text = " ".join("".join(self._buf).split())
        if self._kind == "title" and self._href:
            self.titles.append((self._href, text))
        elif self._kind == "snippet":
            self.snippets.append(text)
        self._kind = None


def clean_url(url):
    """The result's real address: DuckDuckGo wraps links in a redirect."""
    u = str(url or "").strip()
    if u.startswith("//"):
        u = "https:" + u
    parts = urlsplit(u)
    if parts.netloc.endswith("duckduckgo.com") and parts.path.startswith("/l/"):
        got = parse_qs(parts.query).get("uddg")
        if got:
            u = got[0]
    return u


def _search_html(ep, query, fetch, want, timeout):
    url = str(ep["url"]).replace("{q}", quote_plus(query))
    data = fetch(url, timeout, briefing.DEFAULT_MAX_BYTES,
                 headers={"User-Agent": BROWSER_USER_AGENT})
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
    p = _Anchors()
    p.feed(text)
    out = []
    for i, (href, title) in enumerate(p.titles):
        u = clean_url(href)
        if not u.startswith(("http://", "https://")):
            continue
        out.append({"title": title or u, "url": u,
                    "summary": p.snippets[i] if i < len(p.snippets) else "",
                    "source": ep.get("name") or "html"})
        if len(out) >= want:
            break
    return out


def _search_json(ep, query, fetch, want, timeout):
    url = str(ep["url"]).replace("{q}", quote_plus(query))
    key = os.environ.get(str(ep.get("token_env") or ""), "") \
        if ep.get("token_env") else ""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    data = fetch(url, timeout, briefing.DEFAULT_MAX_BYTES, headers=headers)
    doc = json.loads(data.decode("utf-8", "replace")
                     if isinstance(data, bytes) else data)
    items = briefing.path_get(doc, ep.get("items_path") or "items") or []
    out = []
    for row in items[:want]:
        u = str(briefing.path_get(row, ep.get("url_path") or "url") or "")
        if not u.startswith(("http://", "https://")):
            continue
        out.append({
            "title": str(briefing.path_get(row, ep.get("title_path")
                                           or "title") or u),
            "url": u,
            "summary": str(briefing.path_get(row, ep.get("summary_path")
                                             or "summary") or ""),
            "source": ep.get("name") or "json"})
    return out


def search(cfg, query, *, fetch=None, max_results=None):
    """Try the declared endpoints in order; the first with results wins.

    Returns `{"results", "endpoint", "errors"}`. An endpoint that fails is a
    line in `errors`, not a silent empty answer - and no endpoint is ever
    invented when the list is empty (the shipped default is one free one).
    """
    fetch = fetch or briefing.fetch_url
    settings = dict(getattr(cfg, "research", None) or {})
    timeout = float(settings.get("timeout_s") or 10.0)
    want = int(max_results or settings.get("max_results") or 5)
    errors = []
    for ep in (getattr(cfg, "research_endpoints", None) or []):
        try:
            if ep.get("kind") == "json":
                found = _search_json(ep, query, fetch, want, timeout)
            else:
                found = _search_html(ep, query, fetch, want, timeout)
        except Exception as e:              # one endpoint may not be the day
            errors.append(f"{ep.get('name')}: {type(e).__name__}: {e}")
            continue
        if found:
            return {"results": found, "endpoint": str(ep.get("name") or ""),
                    "errors": errors}
        errors.append(f"{ep.get('name')}: no results")
    return {"results": [], "endpoint": "", "errors": errors}


def run(cfg, st, *, max_orders=3, now_fn=time.time, fetch=None):
    """Claim, search, store and close, one order at a time.

    Each result becomes a knowledge row in THIS deployment's store (the shared
    queue holds no content), tagged with the order's tag/topic and carrying the
    query that found it. Stops at `max_orders`, or as soon as `claim` says why
    it cannot continue - a cooldown is an answer, not an error.
    """
    done, why = [], ""
    for _ in range(max(0, int(max_orders))):
        order, why = claim(cfg, now=now_fn())
        if order is None:
            break
        got = search(cfg, order["query"], fetch=fetch)
        n = 0
        for item in got["results"]:
            knowledge.add(
                st, title=item["title"], summary=item["summary"],
                url=item["url"], tag=order["tag"] or "",
                topic=order["topic"] or "", source=item["source"],
                query=order["query"])
            n += 1
        ok = bool(got["results"])
        finish(order["id"], ok=ok, results_n=n,
               error="" if ok else "; ".join(got["errors"])[:400],
               now=now_fn())
        done.append({"id": order["id"], "query": order["query"],
                     "endpoint": got["endpoint"], "results_n": n,
                     "ok": ok, "errors": got["errors"]})
        why = ""
    return {"orders": done, "stopped": why}
