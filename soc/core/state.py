"""One SQLite file for everything the tool remembers (state/facebook.db).

The old tree kept state in three directories and two queue.db files, and
`fbarmy trace`/`sync` had to open the route's DB read-only to learn what
actually happened. Here the queue (shared.queue.Store), the spend budget,
the dedup text memory and this module all point at the SAME file, so a
trace is one query away and a migration is "copy the folder".

WAL is enabled here so the extra connections (Store/Budget/TextMemory)
never block on the writer.
"""

import json
import sqlite3
import time
from pathlib import Path

from . import packs
from .util import day_str, jread, norm_name, parse_ts

SCHEMA = """
CREATE TABLE IF NOT EXISTS containers(
  id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, url TEXT, kind TEXT,
  membership TEXT, risk TEXT DEFAULT 'normal', enabled INTEGER DEFAULT 1,
  note TEXT DEFAULT '', added_at REAL, last_patrol_at REAL DEFAULT 0,
  next_patrol_at REAL DEFAULT 0, last_rows INTEGER DEFAULT 0,
  last_error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS container_notes(
  container_key TEXT PRIMARY KEY, topic TEXT NOT NULL DEFAULT '',
  tags TEXT NOT NULL DEFAULT '', confidence REAL NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY, kind TEXT, author TEXT, author_norm TEXT,
  author_url TEXT,
  text TEXT, url TEXT, external_id TEXT, container_id INTEGER,
  respond_to TEXT, dedup TEXT UNIQUE, ts REAL, created_at REAL,
  updated_at REAL, status TEXT DEFAULT 'open', raw_json TEXT,
  decision TEXT DEFAULT '', decision_reason TEXT DEFAULT '',
  policy_hit TEXT DEFAULT '', handled_at REAL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_ev_status ON events(status, ts);
CREATE INDEX IF NOT EXISTS idx_ev_author ON events(author_norm);
CREATE TABLE IF NOT EXISTS work_orders(
  id INTEGER PRIMARY KEY, kind TEXT, event_id INTEGER,
  status TEXT DEFAULT 'open', attempt INTEGER DEFAULT 1, payload_json TEXT,
  persona TEXT DEFAULT '', created_at REAL, updated_at REAL,
  answered_at REAL DEFAULT 0, result TEXT DEFAULT '',
  style_hint TEXT DEFAULT '', notes TEXT DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS idx_wo_open ON work_orders(kind, event_id)
  WHERE status='open' AND event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_wo_status ON work_orders(status, kind);
CREATE TABLE IF NOT EXISTS drafts(
  id INTEGER PRIMARY KEY, event_id INTEGER, text TEXT, gate TEXT,
  reasons TEXT DEFAULT '', notify INTEGER DEFAULT 0, status TEXT,
  action_id INTEGER, author TEXT DEFAULT '', url TEXT DEFAULT '',
  refusal_note TEXT DEFAULT '', created_at REAL, updated_at REAL,
  note TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS idx_dr_status ON drafts(status);
CREATE TABLE IF NOT EXISTS notables(
  id INTEGER PRIMARY KEY, name TEXT, name_norm TEXT, url TEXT DEFAULT '',
  status TEXT, category TEXT DEFAULT '', confidence REAL DEFAULT 0,
  evidence TEXT DEFAULT '', event_id INTEGER, updated_at REAL,
  reply_count INTEGER DEFAULT 0, replier_count INTEGER DEFAULT 0,
  UNIQUE(name_norm, url));
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY, kind TEXT, text TEXT, event_id INTEGER,
  status TEXT DEFAULT 'pending', created_at REAL, acked_at REAL DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_not_status ON notifications(status);
CREATE TABLE IF NOT EXISTS kv(key TEXT PRIMARY KEY, value TEXT,
  updated_at REAL);
CREATE TABLE IF NOT EXISTS briefing_items(
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, item_key TEXT NOT NULL,
  title TEXT, url TEXT, summary TEXT, published_at REAL DEFAULT 0,
  first_seen_at REAL, last_seen_at REAL, weight REAL DEFAULT 1.0,
  raw_json TEXT, UNIQUE(source, item_key));
CREATE INDEX IF NOT EXISTS idx_brief_seen ON briefing_items(last_seen_at);
CREATE TABLE IF NOT EXISTS briefing_sources(
  name TEXT PRIMARY KEY, kind TEXT, url TEXT, last_attempt REAL DEFAULT 0,
  last_ok REAL DEFAULT 0, last_error TEXT DEFAULT '', last_items INTEGER
  DEFAULT 0, last_new INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS knowledge(
  id INTEGER PRIMARY KEY, topic TEXT NOT NULL DEFAULT '',
  tag TEXT NOT NULL DEFAULT '', title TEXT NOT NULL DEFAULT '',
  summary TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '',
  source TEXT NOT NULL DEFAULT '', query TEXT NOT NULL DEFAULT '',
  confidence REAL NOT NULL DEFAULT 0, first_seen_at REAL NOT NULL DEFAULT 0,
  last_seen_at REAL NOT NULL DEFAULT 0, superseded_by INTEGER);
CREATE INDEX IF NOT EXISTS idx_knowledge_tag ON knowledge(tag);
CREATE INDEX IF NOT EXISTS idx_knowledge_topic ON knowledge(topic);
CREATE UNIQUE INDEX IF NOT EXISTS idx_knowledge_url ON knowledge(url)
  WHERE url != '';
CREATE TABLE IF NOT EXISTS sentiment_samples(
  id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL, container_id INTEGER
  DEFAULT 0, score REAL NOT NULL DEFAULT 0, intensity REAL NOT NULL DEFAULT 0,
  verdict TEXT DEFAULT '', ts REAL NOT NULL, UNIQUE(event_id));
CREATE INDEX IF NOT EXISTS idx_senti_container ON sentiment_samples(container_id, ts);
"""


def _schema_tables_only():
    """SCHEMA without its index statements, for the create-then-fill order
    in `State.__init__`: an index over a column a legacy table has not grown
    yet would fail before `_add_missing_columns` could add the column.
    Splits on the statement terminator (SCHEMA contains no other `;`)."""
    stmts = [s.strip() for s in SCHEMA.split(";") if s.strip()]
    keep = [s for s in stmts
            if not s.upper().startswith(
                ("CREATE INDEX", "CREATE UNIQUE INDEX"))]
    return ";\n".join(keep) + ";"


SCHEMA_TABLES = _schema_tables_only()

def _confirmed_statuses():
    """Deferred import: soc.core.notables takes a State as an argument, and the
    rule about what needs proof belongs to it, not to both of us."""
    from .notables import CONFIRMED
    return tuple(CONFIRMED)


def _notable_row_map(row):
    """One mapping from a spreadsheet/JSONL row to a notable row, used by
    both the seed loader and `facebook notable import`.

    Kept as one function because the bug this replaces was two loaders with
    two ideas about the column names: the shipped seed wrote `profile_url`
    and `evidence_urls`, the loader read `url` and `evidence`, and as a result
    all 25 seed rows landed with empty evidence and nobody noticed for weeks.
    """
    def text(*keys):
        for key in keys:
            value = row.get(key)
            if value is not None and str(value).strip():
                return str(value).strip()
        return ""

    name = text("name", "Name", "display_name")
    evidence = text("evidence", "evidence_urls", "why", "proof")
    notes = text("notes", "note", "comment")
    if notes:
        # the shipped seed puts the reason in `notes` and leaves
        # evidence_urls empty, so a bare note IS the evidence here; prefixing
        # it "note:" would make the table read like a TODO list
        evidence = f"{evidence} | note: {notes}" if evidence else notes
    status = (text("status") or "watch").lower()
    from .notables import CONFIRMED, RESEARCH_STATUSES
    allowed = RESEARCH_STATUSES + CONFIRMED + ("watch", "verified_normal")
    if status not in allowed:
        # a typo in a spreadsheet column used to land as a verdict: `notable`
        # typed as `noatble` silently stopped holding that author, and the
        # table read as if somebody had made a decision about them
        return {"name": name, "url": text("url", "profile_url", "person_url"),
                "status": status, "category": text("category", "kind"),
                "confidence": 0.0, "evidence": evidence,
                "bad": f"status {status!r} is not one of "
                       f"{', '.join(a for a in allowed if a)}"}
    conf_raw = text("confidence", "conf")
    try:
        confidence = float(conf_raw) if conf_raw else 0.0
    except ValueError:
        return {"name": name, "url": text("url", "profile_url", "person_url"),
                "status": status,
                "category": text("category", "kind"), "confidence": 0.0,
                "evidence": evidence,
                "bad": f"confidence {conf_raw!r} is not a number"}
    return {"name": name,
            "url": text("url", "profile_url", "person_url"),
            "status": status,
            "category": text("category", "kind"),
            "confidence": confidence,
            "evidence": evidence, "bad": ""}


def _like_escape(needle):
    """Quote the LIKE metacharacters, so searching for "100%" or "a_b" is a
    search for those characters and not for "100 of anything" plus "a?b".
    Every caller pairs this with ESCAPE '\\' in its own SQL."""
    return str(needle).replace("\\", "\\\\").replace("%", "\\%").replace(
        "_", "\\_")


KINDS_EVENT = ("post", "comment", "reply_to_self", "notification", "person")


class State:
    def __init__(self, db_path, tz="Asia/Taipei", platform=""):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(db_path)
        self.tz = tz
        # Which platform's container vocabulary this store's `containers` rows
        # are written in. A store belongs to one identity and an identity
        # belongs to one platform, so the answer comes from the config that
        # built the store, never from the shape of a URL (see `pack` below).
        self.platform = str(platform or "")
        # 30s, not 5: the queue, the budget and the CLI all open
        # this same file, and a busy db is normal, not an error
        # isolation_level=None (autocommit) is deliberate: legacy mode keeps
        # a read transaction open after every SELECT, and a queue, a budget
        # and the CLI all open this one file — the read-then-write upgrade
        # then deadlocks against another writer. Commits are explicit here
        # anyway (see _run), so nothing depends on the implicit transaction.
        self.db = sqlite3.connect(self.path, timeout=30.0,
                                  isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("PRAGMA foreign_keys=ON")
        # Tables first, then additive columns, then indexes: an index over a
        # column a legacy table has not grown yet fails before the fill runs.
        self.db.executescript(SCHEMA_TABLES)
        self._add_missing_columns()
        self.db.executescript(SCHEMA)
        self.db.commit()

    def _add_missing_columns(self):
        """Additive-only growth for databases an older build created.

        `CREATE TABLE IF NOT EXISTS` cannot add a column to a table that
        already exists, so a schema that only ever grows by new tables is a
        schema that eventually breaks a real deployment. The expected shape
        is derived from SCHEMA itself (built in memory), never a second
        hand-kept column list; a missing column is added with its declared
        type only — no NOT NULL/UNIQUE, so the ALTER cannot fail on rows
        that predate it. History stays append-only: nothing here renames,
        drops or rewrites a column.
        """
        mem = sqlite3.connect(":memory:")
        try:
            mem.executescript(SCHEMA)
            tables = [r[0] for r in mem.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%'")]
            for tbl in tables:
                expected = {row[1]: (row[2] or "TEXT") for row in
                            mem.execute(f'PRAGMA table_info("{tbl}")')}
                have = {row[1] for row in
                        self.db.execute(f'PRAGMA table_info("{tbl}")')}
                for col, typ in expected.items():
                    if col not in have:
                        self.db.execute(
                            f'ALTER TABLE "{tbl}" ADD COLUMN "{col}" {typ}')
        finally:
            mem.close()

    def close(self):
        try:
            self.db.close()
        except sqlite3.Error:
            pass

    # ------------------------------------------------------------- helpers
    def _c(self):
        return self.db

    def _one(self, sql, args=()):
        r = self._c().execute(sql, args).fetchone()
        return dict(r) if r else None

    def _all(self, sql, args=()):
        return [dict(r) for r in self._c().execute(sql, args).fetchall()]

    def _run(self, sql, args=()):
        cur = self._c().execute(sql, args)
        self._c().commit()
        return cur

    # ---------------------------------------------------------------- kv
    def kv_get(self, key, default=""):
        r = self._one("SELECT value FROM kv WHERE key=?", (key,))
        return r["value"] if r else default

    def kv_set(self, key, value):
        self._run("INSERT INTO kv(key,value,updated_at) VALUES(?,?,?) "
                  "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                  "updated_at=excluded.updated_at",
                  (key, "" if value is None else str(value), time.time()))

    def kv_del(self, key):
        self._run("DELETE FROM kv WHERE key=?", (key,))

    def kv_int(self, key, default=0):
        try:
            return int(float(self.kv_get(key, str(default))))
        except ValueError:
            return default

    def kv_float(self, key, default=0.0):
        try:
            return float(self.kv_get(key, str(default)))
        except ValueError:
            return default

    def today_str(self, now=None):
        """Day stamp in the configured zone (self.tz), not the host's, so the
        caps, the digest and `status` all roll on the calendar the operator
        and the active-hours window use."""
        return day_str(now, self.tz)

    # ------------------------------------------------------------------ pack
    @property
    def pack(self):
        """The platform pack whose container vocabulary this store speaks.

        Resolved from `self.platform` when the caller passed one (a normal
        deployment does: `step.py` hands it the config's `[platform] id`), and
        otherwise from the process binding. It is never guessed from a key's
        shape: the engine no longer owns a container vocabulary at all, so an
        empty answer here would be "the deployment said nothing", not
        "Facebook, probably" — which is what M0.2 ③ was fixing.
        """
        return packs.resolve(self.platform or packs.active_id())

    # --------------------------------------------------------- containers
    def add_container(self, url, kind="", membership="joined",
                      risk="normal", note=""):
        """Put one place on the allow-list, in the bound pack's vocabulary.

        "Is this a container at all?" and "what kind is it?" used to be
        hardcoded here as Facebook's key shapes (`other/`, `home`,
        `groups/` -> "group"). Both are the pack's to answer, and both have
        consequences a person has to be told about: storing a site *section*
        creates a scope row that can never match a real target, so the operator
        believes the place is allowed while nothing is ever in scope; and a
        container filed under the wrong kind offers the work order the wrong
        write path (hence: derived, never typed).
        """
        pk = self.pack
        key = str(pk.container_key(url) or "")
        cls = pk.classify_container(key)
        if not cls["addressable"]:
            raise ValueError(
                f"not a place this platform can scope: {url!r} -> "
                f"{key or '(no container)'} on platform {pk.id}. A scope entry "
                f"has to name somewhere posts live — on Facebook a group, "
                f"Page or profile URL; a site section like /feed, or the bare "
                f"root, is "
                f"not one, and storing it anyway would look like permission "
                f"while behaving like nothing")
        kind = kind or cls["kind"]
        now = time.time()
        try:
            cur = self._run(
                "INSERT INTO containers(key,url,kind,membership,risk,note,"
                "added_at) VALUES(?,?,?,?,?,?,?)",
                (key, str(url), kind, membership, risk, note, now))
            return cur.lastrowid, True
        except sqlite3.IntegrityError:
            self._run("UPDATE containers SET url=?,kind=?,membership=?,"
                      "risk=?,note=? WHERE key=?",
                      (str(url), kind, membership, risk, note, key))
            return self._one("SELECT id FROM containers WHERE key=?",
                             (key,))["id"], False

    def containers(self, enabled_only=True):
        sql = "SELECT * FROM containers"
        if enabled_only:
            sql += " WHERE enabled=1"
        rows = self._all(sql + " ORDER BY id")
        for row in rows:
            row.update(self.container_notes(row["key"]))
        return rows

    def container(self, cid):
        row = self._one("SELECT * FROM containers WHERE id=?", (cid,)) \
            if cid else None
        if row:
            row.update(self.container_notes(row["key"]))
        return row

    def delete_container(self, cid):
        """Remove one allow-list row and its classification notes.

        History stays: events, orders and drafts keep their rows (they are
        the audit trail trace reads). The scope remove verb refuses while
        live work still references the container; this method only deletes
        the two rows that define the container itself. Returns the removed
        row, or None when there was no such container.
        """
        row = self.container(cid)
        if not row:
            return None
        self._run("DELETE FROM container_notes WHERE container_key=?",
                  (row["key"],))
        self._run("DELETE FROM containers WHERE id=?", (cid,))
        return row

    def container_notes(self, key):
        """Classification of one container key: topic, tags, confidence.

        A separate table rather than columns on `containers`: a
        classification is a different fact from the allow-list row (it
        survives that row being re-added), and this tree adds tables instead
        of migrating databases.
        """
        r = self._one("SELECT topic, tags, confidence, source, updated_at"
                      " FROM container_notes WHERE container_key=?",
                      (str(key or ""),))
        if not r:
            return {"topic": "", "tags": [], "confidence": 0.0,
                    "source": "", "updated_at": 0.0}
        try:
            tags = [str(x) for x in json.loads(r["tags"] or "[]")]
        except ValueError:
            tags = [x for x in str(r["tags"] or "").split(",") if x]
        return {"topic": r["topic"] or "", "tags": tags,
                "confidence": float(r["confidence"] or 0),
                "source": r["source"] or "",
                "updated_at": float(r["updated_at"] or 0)}

    def set_container_notes(self, key, *, topic=None, tags=None,
                            confidence=None, source="scope classify"):
        """Write a classification; None leaves a field alone, [] clears tags."""
        key = str(key or "")
        if not key:
            raise ValueError("a classification needs a container key")
        cur = self.container_notes(key)
        topic = cur["topic"] if topic is None else str(topic)
        tags = cur["tags"] if tags is None else [str(x) for x in tags]
        conf = cur["confidence"] if confidence is None else float(confidence)
        self._run(
            "INSERT INTO container_notes(container_key, topic, tags,"
            " confidence, source, updated_at) VALUES(?,?,?,?,?,?)"
            " ON CONFLICT(container_key) DO UPDATE SET topic=excluded.topic,"
            " tags=excluded.tags, confidence=excluded.confidence,"
            " source=excluded.source, updated_at=excluded.updated_at",
            (key, topic, json.dumps(tags, ensure_ascii=False), conf,
             str(source or ""), time.time()))
        return self.container_notes(key)

    def set_container_enabled(self, cid, on):
        self._run("UPDATE containers SET enabled=? WHERE id=?",
                  (1 if on else 0, cid))

    def set_container_risk(self, cid, risk):
        self._run("UPDATE containers SET risk=? WHERE id=?", (risk, cid))

    def touch_patrol(self, cid, next_at, rows=0, error=""):
        self._run("UPDATE containers SET last_patrol_at=?, next_patrol_at=?,"
                  "last_rows=?, last_error=? WHERE id=?",
                  (time.time(), next_at, rows, error[:300], cid))

    # ------------------------------------------------------------ events
    def add_event(self, f, container_id=None):
        """Insert one observed row. Returns (event_id, created) — patrol
        repeats must not create duplicates (the dedup key is the guard)."""
        now = time.time()
        raw = f.get("raw") if isinstance(f.get("raw"), dict) else {}
        text = (f.get("text") or "").strip()
        ident = f.get("external_id") or f.get("url") or ""
        # Identity-first dedup (the scraper writer's dedup_key already works
        # this way): when the row carries a stable id/url, the text must NOT
        # join the key — a post's text changes whenever a comment lands
        # inside it and a notification's age wording changes every patrol,
        # both of which re-opened already-judged work as "new" events.
        # Text joins the key only for id-less rows, where content is the
        # only identity there is.
        dedup = "|".join((
            f.get("kind") or "", ident,
            norm_name(f.get("author") or ""),
            "" if ident else text[:120]))
        if not (text or f.get("url") or f.get("external_id")):
            return 0, False
        try:
            cur = self._run(
                "INSERT INTO events(kind,author,author_norm,author_url,"
                "text,url,external_id,container_id,respond_to,dedup,ts,"
                "created_at,updated_at,raw_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f.get("kind"), f.get("author"),
                 norm_name(f.get("author") or ""),
                 f.get("person_url") or f.get("author_url"), text,
                 f.get("url"),
                 f.get("external_id"), container_id, f.get("respond_to"),
                 dedup, float(f.get("ts") or 0), now, now,
                 json.dumps(raw, ensure_ascii=False)[:4000]))
            return cur.lastrowid, True
        except sqlite3.IntegrityError:
            return self._one("SELECT id FROM events WHERE dedup=?",
                             (dedup,))["id"], False

    def event(self, eid):
        return self._one("SELECT * FROM events WHERE id=?", (eid,))

    def events_without_orders(self, limit=200):
        """Open events that no work order is working — the rows a round must
        not forget. A patrol can die after inserting a row and before opening
        its job, and an imported row starts life that way; either way the
        event sits there as 'open' in the report with nobody assigned to it.
        An order in ANY state counts, so an event that was already triaged
        (even one an agent answered `no`) is never reopened."""
        return self._all(
            "SELECT * FROM events WHERE status='open' AND id NOT IN "
            "(SELECT event_id FROM work_orders WHERE event_id IS NOT NULL) "
            "ORDER BY id LIMIT ?", (int(limit),))

    def events(self, status=None, limit=50, container_id=None):
        sql, args = "SELECT * FROM events", []
        where = []
        if status:
            where.append("status=?")
            args.append(status)
        if container_id:
            where.append("container_id=?")
            args.append(container_id)
        if where:
            sql += " WHERE " + " AND ".join(where)
        return self._all(sql + " ORDER BY id DESC LIMIT ?",
                         (*args, int(limit)))

    def set_event(self, eid, status=None, decision=None, reason=None,
                  policy_hit=None):
        sets, args = ["updated_at=?", "handled_at=?"], [time.time(),
                                                        time.time()]
        for col, val in (("status", status), ("decision", decision),
                         ("decision_reason", reason),
                         ("policy_hit", policy_hit)):
            if val is not None:
                sets.append(f"{col}=?")
                args.append(val)
        args.append(eid)
        self._run(f"UPDATE events SET {', '.join(sets)} WHERE id=?",
                  tuple(args))

    def author_seen_before(self, author, before_id):
        r = self._one("SELECT COUNT(*) n FROM events WHERE author_norm=? "
                      "AND id<? ", (norm_name(author or ""), before_id))
        return bool(r and r["n"])

    def author_event_count(self, author):
        """How many events we have ever recorded from this display name
        (used to decide "we keep replying to a stranger we know nothing
        about — go research them")."""
        r = self._one("SELECT COUNT(*) n FROM events WHERE author_norm=?",
                      (norm_name(author or ""),))
        return int((r or {}).get("n") or 0)

    def recent_decisions(self, verdicts, limit=15):
        """The newest answered verdicts, newest first: [(decision, reason)].

        Ordered by `handled_at` (when set_event stamped the answer), not by
        event id — patrol order is not answer order, and the verdict-
        inflation finding (DEFERRED D4 C2) is a statement about the brain's
        recent answers, so it must read them in the order they were given.
        `verdicts` is the caller's vocabulary; the store does not invent one.
        """
        vs = tuple(verdicts or ())
        if not vs:
            return []
        marks = ",".join("?" * len(vs))
        rows = self._all(
            f"SELECT decision, decision_reason FROM events "
            f"WHERE decision IN ({marks}) "
            f"ORDER BY handled_at DESC, id DESC LIMIT ?",
            (*vs, int(limit)))
        return [(r["decision"], r["decision_reason"] or "") for r in rows]

    def expire_old_events(self, window_h=48):
        """Unhandled events past the reply window stop being interesting
        (research: replying 3 days late reads as a bot)."""
        cut = time.time() - window_h * 3600
        cur = self._c().execute(
            "UPDATE events SET status='expired', updated_at=? WHERE "
            "status='open' AND ts>0 AND ts<?", (time.time(), cut))
        self._c().commit()
        return cur.rowcount

    # --------------------------------------------------------- work orders
    def open_order(self, kind, event_id, payload, persona=""):
        """Idempotent: at most one open order per (kind, event_id)."""
        now = time.time()
        try:
            cur = self._run(
                "INSERT INTO work_orders(kind,event_id,payload_json,persona,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?)",
                (kind, event_id, json.dumps(payload or {},
                                            ensure_ascii=False), persona,
                 now, now))
            return cur.lastrowid, True
        except sqlite3.IntegrityError:
            return None, False

    def order(self, oid):
        r = self._one("SELECT * FROM work_orders WHERE id=?", (oid,))
        return _with_payload(r) if r else None

    def orders(self, kind=None, status="open", limit=20):
        sql = "SELECT * FROM work_orders WHERE status=?"
        args = [status]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        rows = self._all(sql + " ORDER BY id LIMIT ?",
                         (*args, int(limit)))
        return [_with_payload(r) for r in rows]

    def answer_order(self, oid, result="", status="done"):
        self._run("UPDATE work_orders SET status=?, result=?, answered_at=?,"
                  "updated_at=? WHERE id=?",
                  (status, result, time.time(), time.time(), oid))

    def reopen_order(self, oid, payload, attempt, style_hint=""):
        self._run("UPDATE work_orders SET status='open', payload_json=?,"
                  "attempt=?, style_hint=?, updated_at=? WHERE id=?",
                  (json.dumps(payload or {}, ensure_ascii=False), attempt,
                   style_hint, time.time(), oid))

    def close_orders_for_event(self, eid, kind=None, result="implicit"):
        sql = "UPDATE work_orders SET status='done', result=?, answered_at=?," \
              "updated_at=? WHERE status='open' AND event_id=?"
        args = [result, time.time(), time.time(), eid]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        cur = self._c().execute(sql, tuple(args))
        self._c().commit()
        return cur.rowcount

    def expire_stale(self, hours=4.0):
        """Sweep orders that no longer matter: their event expired (nobody
        answered in the reply window) or vanished. fb-tools had a manual
        `task expire-stale` for crashed agents; there is no claim step here,
        so an unanswered order simply follows its event."""
        cur = self._c().execute(
            "UPDATE work_orders SET status='expired', updated_at=?, "
            "result=COALESCE(NULLIF(result,''),'event expired') WHERE "
            "status='open' AND event_id IN "
            "(SELECT id FROM events WHERE status='expired')", (time.time(),))
        n = cur.rowcount
        cur = self._c().execute(
            "UPDATE work_orders SET status='expired', updated_at=? WHERE "
            "status='open' AND event_id IS NULL AND created_at < ?",
            (time.time(), time.time() - hours * 3600))
        self._c().commit()
        return n + cur.rowcount

    def latest_order(self, event_id, kind=None):
        """Most recent order for an event regardless of status (used when a
        rejected draft reopens the generation order)."""
        sql = "SELECT * FROM work_orders WHERE event_id=?"
        args = [event_id]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        r = self._one(sql + " ORDER BY id DESC LIMIT 1", tuple(args))
        return _with_payload(r) if r else None

    def counts(self, table, status_col="status"):
        return {r[status_col]: r["n"] for r in
                self._all(f"SELECT {status_col}, COUNT(*) n FROM {table} "
                          f"GROUP BY {status_col}")}

    # -------------------------------------------------------------- drafts
    def add_draft(self, event_id, text, gate, reasons, notify, status,
                  author="", url="", action_id=None):
        now = time.time()
        cur = self._run(
            "INSERT INTO drafts(event_id,text,gate,reasons,notify,status,"
            "action_id,author,url,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (event_id, text, gate, "; ".join(reasons or []),
             1 if notify else 0, status, action_id, author, url, now, now))
        return cur.lastrowid

    def draft(self, did):
        return self._one("SELECT * FROM drafts WHERE id=?", (did,))

    def drafts(self, status=None, limit=50):
        sql = "SELECT * FROM drafts"
        args = []
        if status:
            sql += " WHERE status=?"
            args.append(status)
        return self._all(sql + " ORDER BY id DESC LIMIT ?",
                         (*args, int(limit)))

    def set_draft(self, did, status, action_id=None, note="", text=None,
                  gate=None, reasons=None):
        sets, args = ["updated_at=?"], [time.time()]
        if status is not None:
            sets.append("status=?")
            args.append(status)
        if action_id is not None:
            sets.append("action_id=?")
            args.append(action_id)
        if note:
            sets.append("note=?")
            args.append(note)
        if text is not None:
            sets.append("text=?")
            args.append(text)
        if gate is not None:
            sets.append("gate=?")
            args.append(gate)
        if reasons is not None:
            sets.append("reasons=?")
            args.append("; ".join(reasons))
        args.append(did)
        self._run(f"UPDATE drafts SET {', '.join(sets)} WHERE id=?",
                  tuple(args))

    def pending_waiting_s(self, did):
        d = self.draft(did)
        return int(time.time() - (d or {}).get("created_at",
                                               time.time()))

    # ---------------------------------------------------- sentiment radar
    def record_sentiment(self, event_id, container_id=0, score=0.0,
                         intensity=0.0, verdict="", ts=None):
        """One sentiment sample per triaged event (M7.3 radar).

        Insert-or-ignore on the unique event id: answering the same triage
        twice does not create a second sample, and a late-declared campaign
        backfills nothing here because the sample belongs to the deployment's
        own DB, not the shared one. The score is the brain's {-1..1} read of
        the event, the intensity is how strongly it holds that read; both are
        numbers the outside brain produced, stored as given."""
        ts = float(ts) if ts is not None else time.time()
        self._run(
            "INSERT OR IGNORE INTO sentiment_samples(event_id, container_id,"
            " score, intensity, verdict, ts) VALUES(?,?,?,?,?,?)",
            (int(event_id), int(container_id or 0), float(score),
             float(intensity), str(verdict or ""), ts))

    def sentiment_samples(self, container_id=None, since=None, limit=5000):
        """Sentiment samples, oldest first. Filter by container or by a
        lower time bound; the caller (campaign status) aggregates them into
        per-container wind curves."""
        sql, args, where = "SELECT * FROM sentiment_samples", [], []
        if container_id is not None:
            where.append("container_id=?")
            args.append(int(container_id))
        if since is not None:
            where.append("ts>=?")
            args.append(float(since))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY ts, id LIMIT ?"
        args.append(int(limit))
        return self._all(sql, args)

    # ------------------------------------------------------------ notables
    def upsert_notable(self, name, status, url="", category="",
                       confidence=0.0, evidence="", event_id=None):
        now = time.time()
        nn = norm_name(name)
        cur = self._c().execute(
            "INSERT INTO notables(name,name_norm,url,status,category,"
            "confidence,evidence,event_id,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(name_norm,url) DO UPDATE "
            "SET status=excluded.status, category=excluded.category, "
            "confidence=excluded.confidence, evidence=excluded.evidence, "
            "event_id=COALESCE(excluded.event_id, notables.event_id), "
            "updated_at=excluded.updated_at",
            (name, nn, url or "", status, category, float(confidence or 0),
             evidence, event_id, now))
        self._c().commit()
        return cur.lastrowid

    def record_influence(self, name, url="", replies=0, repliers=0):
        """M7.3 notables influence: deterministic engagement evidence.

        Patrol observed replies and repliers; this adds them to a notable's
        two counters. Only a row that already exists is touched — being
        replied to does not promote a stranger into the notable list. The
        return is how many rows were updated (0 = no such notable), so the
        caller can tell whether the evidence landed. The two counters are
        the two influence layers the evidence names: `reply_count` is the
        hub's own reach (the command layer), and `replier_count` is the
        distinct amplifiers around it (the amplify layer); they are measured
        separately because the cascade needs both (ARMY-EVIDENCE C3)."""
        cur = self._run(
            "UPDATE notables SET reply_count=reply_count+?, "
            "replier_count=replier_count+?, updated_at=? "
            "WHERE name_norm=? AND url=?",
            (int(replies), int(repliers), time.time(), norm_name(name),
             url or ""))
        return cur.rowcount

    def notable(self, name, url=""):
        return (self._one("SELECT * FROM notables WHERE name_norm=? AND "
                          "url=?", (norm_name(name or ""), url or ""))
                or self._one("SELECT * FROM notables WHERE name_norm=? "
                             "LIMIT 1", (norm_name(name or ""),)))

    def notables(self, stale_d=None, limit=200):
        sql = "SELECT * FROM notables"
        args = []
        if stale_d:
            sql += " WHERE updated_at < ?"
            args.append(time.time() - stale_d * 86400)
        return self._all(sql + " ORDER BY status, updated_at DESC LIMIT ?",
                         (*args, int(limit)))

    def delete_notable(self, nid=None, name=None):
        """Returns how many rows were removed (0 = nothing matched).

        The caller promises "deleting a name nobody researched is an error",
        and until now it got that promise backwards: this function returned
        None, so `facebook notable delete` reported "no notable named X" *after*
        deleting X. An operator who believed the error either gave up (the
        safety net stays on a person who is not one) or ran the delete twice
        and got a different answer for the same question.
        """
        if nid:
            cur = self._run("DELETE FROM notables WHERE id=?", (nid,))
        elif name:
            cur = self._run("DELETE FROM notables WHERE name_norm=?",
                            (norm_name(name),))
        else:
            return 0
        return cur.rowcount

    def merge_notables(self, from_id, to_id, evidence=""):
        """Fold one display name into another; returns the surviving id, or 0
        when either id is unknown or they are the same row.

        Same class of bug as delete_notable: the verb tested the return value
        of a function that returned None, so `facebook notable merge` always said
        "both record ids must exist" and exited 1 — while the UPDATE and the
        DELETE had already run. FB gives a person several display names, so
        this is the verb that keeps the safety net from researching the same
        person twice a day; it has never reported success.
        """
        try:
            src, dst = int(from_id), int(to_id)
        except (TypeError, ValueError):
            return 0
        if not src or not dst or src == dst:
            return 0
        for i in (src, dst):
            if not self._one("SELECT id FROM notables WHERE id=?", (i,)):
                return 0
        self._run("UPDATE notables SET url=COALESCE(NULLIF(url,''),?),"
                  "evidence=CASE WHEN evidence='' THEN ? ELSE evidence||' '||?"
                  " END, updated_at=? WHERE id=?",
                  (evidence, evidence, evidence, time.time(), dst))
        self._run("DELETE FROM notables WHERE id=?", (src,))
        return dst

    def seed_notables(self, path):
        """Idempotent: rows already known keep their fresher verdict."""
        return self.import_notables(path)["total"]

    def import_notables(self, path):
        """Load a notable list from CSV or JSONL, and say what it did.

        Two column spellings are accepted on purpose. The shipped
        data/notables_seed.csv uses `profile_url`/`evidence_urls`/`notes`,
        while the canonical row shape (and `facebook notable export`) uses
        `url`/`evidence`. Before this function existed, seed_notables read
        only the canonical names — so every one of the 25 shipped rows
        landed with EMPTY evidence, which is the whole point of having the
        table: "how do we know this person is a public figure" has to be
        answerable from the row, not from somebody's memory of where the name
        came from.

        Returns {"total", "added", "updated", "unchanged", "bad": [...]},
        which is what makes `facebook notable import` auditable instead of a
        silent merge.
        """
        import csv
        added = updated = unchanged = 0
        bad = []
        total = 0
        path = Path(path)
        if path.suffix.lower() in (".jsonl", ".ndjson", ".json"):
            rows = []
            for n, line in enumerate(
                    path.read_text(encoding="utf-8",
                                   errors="replace").splitlines(), 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError as e:
                    bad.append(f"line {n}: {e}")
                    continue
                if isinstance(rec, dict):
                    rows.append(rec)
                else:
                    bad.append(f"line {n}: expected an object, got "
                               f"{type(rec).__name__}")
        else:
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.DictReader(f))
        for n, row in enumerate(rows, 1):
            fields = _notable_row_map(row)
            name = fields["name"]
            if not name:
                continue
            if fields["bad"]:
                bad.append(f"{name}: {fields['bad']}")
                continue
            prior = self.notable(name, url=fields["url"])
            if prior and prior["status"] == fields["status"] and \
                    (prior["evidence"] or "") == fields["evidence"]:
                unchanged += 1
                total += 1
                continue
            if not fields["evidence"] and not fields["confidence"] and \
                    fields["status"] in _confirmed_statuses():
                # a CONFIRMED entry with nothing behind it is the failure this
                # whole table exists to prevent, so refuse the row rather than
                # storing a guess as a verdict. `watch` is exempt on purpose:
                # "this author looks odd, be careful" needs no proof, and
                # demanding one would mean nobody ever adds one
                bad.append(f"{name}: needs evidence or confidence before it "
                           f"can stand as {fields['status']}")
                continue
            try:
                self.upsert_notable(name, fields["status"],
                                    url=fields["url"],
                                    category=fields["category"],
                                    confidence=fields["confidence"],
                                    evidence=fields["evidence"])
            except ValueError as e:
                bad.append(f"{name}: {e}")
                continue
            total += 1
            if prior:
                updated += 1
            else:
                added += 1
        return {"total": total, "added": added, "updated": updated,
                "unchanged": unchanged, "bad": bad, "path": str(path)}

    def export_notables(self, path, status=""):
        """Write the table out so it can be edited in a spreadsheet and sent
        back. The CSV header matches data/notables_seed.csv, which is what
        makes export -> edit -> import round-trip instead of losing evidence
        on the way out (that is how this feature started: the shipped seed
        used one spelling and the loader read another)."""
        import csv
        path = Path(path)
        rows = self._all(
            "SELECT id, name, url, status, category, confidence, evidence, "
            "updated_at FROM notables" + (" WHERE status=?" if status else "")
            + " ORDER BY status, name", ((status,) if status else ()))
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() in (".jsonl", ".ndjson"):
            with open(path, "w", encoding="utf-8", newline="\n") as f:
                for r in rows:
                    f.write(json.dumps({k: r[k] for k in r.keys()},
                                       ensure_ascii=False) + "\n")
        else:
            with open(path, "w", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                w.writerow(["name", "profile_url", "status", "category",
                            "confidence", "evidence_urls", "notes"])
                for r in rows:
                    w.writerow([r["name"], r["url"] or "", r["status"],
                                r["category"] or "", r["confidence"] or "",
                                r["evidence"] or "", ""])
        return {"path": str(path), "rows": len(rows),
                "format": "jsonl" if path.suffix.lower() in (".jsonl",
                                                              ".ndjson")
                else "csv"}

    # ------------------------------------------------------- notifications
    def add_notif(self, kind, text, event_id=None):
        """Same text still pending = no second row (notification spam is
        itself a behavioural tell)."""
        dup = self._one("SELECT id FROM notifications WHERE status='pending'"
                        " AND text=? AND kind=?", (text, kind))
        if dup:
            return dup["id"], False
        cur = self._run("INSERT INTO notifications(kind,text,event_id,"
                        "created_at) VALUES(?,?,?,?)",
                        (kind, text, event_id, time.time()))
        return cur.lastrowid, True

    def notifs(self, status="pending", limit=50):
        return self._all("SELECT * FROM notifications WHERE status=? "
                         "ORDER BY id LIMIT ?", (status, int(limit)))

    def ack_notifs(self, ids=None, all_=False):
        if all_:
            cur = self._c().execute(
                "UPDATE notifications SET status='acked', acked_at=? WHERE "
                "status='pending'", (time.time(),))
        else:
            ids = [int(i) for i in (ids or [])]
            if not ids:
                return 0
            q = ",".join("?" * len(ids))
            cur = self._c().execute(
                f"UPDATE notifications SET status='acked', acked_at=? WHERE "
                f"status='pending' AND id IN ({q})",
                (time.time(), *ids))
        self._c().commit()
        return cur.rowcount

    def oldest_pending_notif_age_s(self):
        r = self._one("SELECT MIN(created_at) t FROM notifications WHERE "
                      "status='pending'")
        return int(time.time() - r["t"]) if r and r["t"] else 0

    # ------------------------------------------------------------- helpers
    def oldest_pending_draft_age_s(self):
        r = self._one("SELECT MIN(created_at) t FROM drafts WHERE "
                      "status='pending'")
        return int(time.time() - r["t"]) if r and r["t"] else 0

    # --------------------------------------------------- queue (Store tables)
    # The action queue lives in shared.queue.Store, which opens the SAME db
    # file — that is what makes trace/sync one query instead of the old
    # cross-database peek at another project's queue.db.
    def action_status(self, action_id):
        if action_id is None:
            return None
        return self._one("SELECT id,kind,identity,status,scheduled_for,"
                         "attempts,payload,error,result FROM actions "
                         "WHERE id=?", (int(action_id),))

    def drafts_for_sync(self):
        return self._all("SELECT * FROM drafts WHERE action_id IS NOT NULL "
                         "AND status IN ('queued','pending') ORDER BY id")

    def drafts_with_events(self, status, limit=50):
        return self._all("SELECT d.*, e.author AS ev_author, e.url AS ev_url, "
                         "e.text AS ev_text, e.container_id AS ev_container "
                         "FROM drafts d LEFT JOIN events e ON e.id = "
                         "d.event_id WHERE d.status=? ORDER BY d.id DESC "
                         "LIMIT ?", (status, int(limit)))

    # ------------------------------------------------------- search & upkeep
    def search(self, needle="", kind="", container_key="", author="",
               since_s=0.0, limit=50, sources=("event", "draft", "send")):
        """Look for text wherever it was seen: scraped events, our own drafts,
        and what actually went out on the wire.

        LIKE, not FTS5: not every Python build ships the full-text module, and
        a deployment that silently loses search because an extension is
        missing is worse than one that scans a few tens of thousands of rows.

        A filter is applied only where the column exists, and a source that a
        filter cannot apply to is reported in `skipped` instead of being mixed
        in unfiltered. That is the whole point of this function: a result list
        that quietly ignores one of your conditions is more dangerous than no
        result at all, because you act on it.
        """
        like = f"%{_like_escape(str(needle or ''))}%"
        limit = max(1, int(limit))
        since = float(since_s or 0)
        author_like = f"%{_like_escape(str(author or '').lower())}%"
        out, skipped = [], []

        if "event" in sources:
            sql = ("SELECT e.id, e.kind, e.author, e.text, e.url, e.ts, "
                   "e.status, e.raw_json, e.decision, c.key AS container "
                   "FROM events e LEFT JOIN containers c ON c.id = "
                   r"e.container_id WHERE (e.text LIKE ? ESCAPE '\' OR "
                   r"e.author LIKE ? ESCAPE '\' OR e.url LIKE ? ESCAPE '\')")
            args = [like, like, like]
            if kind:
                sql += " AND e.kind = ?"
                args.append(kind)
            if author:
                sql += " AND e.author_norm LIKE ?"
                args.append(author_like)
            if container_key:
                sql += " AND c.key = ?"
                args.append(container_key)
            if since:
                sql += " AND e.ts >= ?"
                args.append(since)
            sql += " ORDER BY e.ts DESC LIMIT ?"
            args.append(limit)
            for r in self._all(sql, args):
                out.append({"source": "event", "id": r["id"],
                            "kind": r["kind"] or "", "author": r["author"] or "",
                            "container": r["container"] or "",
                            "text": r["text"] or "", "url": r["url"] or "",
                            "ts": r["ts"] or 0, "status": r["status"] or "",
                            "decision": r["decision"] or "",
                            "has_raw": bool(r["raw_json"]),
                            "follow": f"@PROG@ trace e{r['id']}"})

        if "draft" in sources:
            if container_key:
                skipped.append("draft rows carry no container column, so "
                               "--container cannot filter them; they were left "
                               "out rather than mixed in unfiltered")
            elif kind:
                skipped.append("draft rows carry no kind column, so --kind "
                               "filters events and sends only; drafts were "
                               "left out")
            else:
                sql = ("SELECT d.id, d.event_id, d.text, d.author, d.url, "
                       "d.status, d.gate, d.reasons, d.created_at, "
                       "a.status AS action_status FROM drafts d LEFT JOIN "
                       "actions a ON a.id = d.action_id WHERE (d.text LIKE ? "
                       r"ESCAPE '\' OR d.author LIKE ? ESCAPE '\')")
                args = [like, like]
                if author:
                    sql += " AND lower(d.author) LIKE ?"
                    args.append(author_like)
                if since:
                    sql += " AND d.created_at >= ?"
                    args.append(since)
                sql += " ORDER BY d.id DESC LIMIT ?"
                args.append(limit)
                for r in self._all(sql, args):
                    out.append({"source": "draft", "id": r["id"],
                                "kind": "draft", "author": r["author"] or "",
                                "container": "",
                                "event_id": r["event_id"],
                                "text": r["text"] or "", "url": r["url"] or "",
                                "ts": r["created_at"] or 0,
                                "status": r["status"] or "",
                                "gate": r["gate"] or "",
                                "reasons": r["reasons"] or "",
                                "action_status": r["action_status"] or "",
                                "follow": f"@PROG@ ok {r['id']}, or @PROG@ no "
                                          f"{r['id']} --reason \"why not\""}),

        if "send" in sources:
            if author:
                skipped.append("an action payload stores the target it replied "
                               "to, not the author's name, so --author cannot "
                               "filter sends; use @PROG@ trace <id> to follow a "
                               "send back to its author")
            else:
                sql = ("SELECT id, kind, payload, status, created_at, result, "
                       r"error FROM actions WHERE payload LIKE ? ESCAPE '\'")
                args = [like]
                if kind:
                    sql += " AND kind = ?"
                    args.append(kind)
                if since:
                    sql += " AND created_at >= ?"
                    args.append(since)
                sql += " ORDER BY id DESC LIMIT ?"
                args.append(limit)
                for r in self._all(sql, args):
                    body = jread(r["payload"], {})
                    got = str(body.get("container") or "")
                    if container_key and got != container_key:
                        continue
                    out.append({"source": "send", "id": r["id"],
                                "kind": r["kind"] or "", "author": "",
                                "container": got,
                                "text": str(body.get("text") or ""),
                                "url": str(body.get("url") or ""),
                                "ts": r["created_at"] or 0,
                                "status": r["status"] or "",
                                "result": r["result"] or "",
                                "error": r["error"] or "",
                                "follow": f"@PROG@ trace a{r['id']}"})

        out.sort(key=lambda x: -(x.get("ts") or 0))
        return {"hits": out[:limit], "skipped": skipped,
                "filters": {"needle": needle, "kind": kind,
                            "container": container_key, "author": author,
                            "since": since, "sources": list(sources)}}

    def author_stats(self, since_s=0.0, limit=40, hide_known=True):
        """Who shows up in what you scraped, ranked, with a quoted line.

        This is where `facebook notable suggest` gets its candidates, and it is only
        allowed to count. Frequencies and quoted text are facts; "this person
        is a public figure" is a judgement that belongs to you, which is why
        the tool ranks and quotes and `facebook notable upsert` stays the only thing
        that changes the safety net.
        """
        args, clause = [], "WHERE 1=1"
        if since_s:
            clause += " AND e.ts >= ?"
            args.append(float(since_s))
        hide = ("" if not hide_known else
                " AND NOT EXISTS (SELECT 1 FROM notables n WHERE "
                "n.name_norm = e.author_norm)")
        rows = self._all(
            "SELECT e.author_norm, e.author, COUNT(*) AS hits, "
            "COUNT(DISTINCT COALESCE(c.key, '')) AS containers, "
            "MIN(e.ts) AS first_seen, MAX(e.ts) AS last_seen, "
            "MAX(e.text) AS sample "
            "FROM events e LEFT JOIN containers c ON c.id = e.container_id "
            f"{clause} AND e.author_norm <> '' AND e.kind IN "
            "('comment','post','reply_to_self')"
            f"{hide} GROUP BY e.author_norm ORDER BY hits DESC, last_seen "
            "DESC LIMIT ?", args + [max(1, int(limit))])
        return [{"author_norm": r["author_norm"], "author": r["author"] or "",
                 "events": r["hits"], "containers": r["containers"],
                 "first_seen": r["first_seen"] or 0,
                 "last_seen": r["last_seen"] or 0,
                 "sample": (r["sample"] or "")[:200]}
                for r in rows]

    def clear_old_payload(self, days):
        """Drop the raw scraped payload of events older than N days.

        The skeleton row stays: id, author, url, time, container and the
        decision that was taken. Deleting the row instead would break
        `facebook trace`, and a deployment that cannot answer "what did we reply
        to last month" has thrown away the part operators actually ask about.
        """
        if not days or int(days) <= 0:
            return 0
        cutoff = time.time() - int(days) * 86400.0
        cur = self._run("UPDATE events SET raw_json='' WHERE ts < ? AND "
                        "raw_json IS NOT NULL AND raw_json <> ''", (cutoff,))
        self._c().commit()
        return cur.rowcount

    def delete_old_drafts(self, days):
        """Forget settled drafts; pending/queued ones are never touched, so a
        prune can never lose a reply that still owes somebody an answer."""
        if not days or int(days) <= 0:
            return 0
        cutoff = time.time() - int(days) * 86400.0
        cur = self._run(
            "DELETE FROM drafts WHERE updated_at < ? AND status NOT IN "
            "('pending','queued')", (cutoff,))
        n = cur.rowcount
        cur = self._run("DELETE FROM notifications WHERE status='acked' AND "
                        "created_at < ?", (cutoff,))
        self._c().commit()
        return n + cur.rowcount

    def prunable(self, retention):
        """What a prune WOULD do, so `facebook db prune --dry-run` can show you the
        bill before you accept it."""
        r = dict(retention or {})
        events_days = int(r.get("events_days", 0) or 0)
        drafts_days = int(r.get("drafts_days", 0) or 0)
        out = {"events_raw_rows": 0, "draft_rows": 0, "payload_bytes": 0}
        if events_days > 0:
            cutoff = time.time() - events_days * 86400.0
            row = self._one("SELECT COUNT(*) n, COALESCE(SUM(LENGTH(raw_json)),"
                            "0) b FROM events WHERE ts < ? AND raw_json IS "
                            "NOT NULL AND raw_json <> ''", (cutoff,))
            if row:
                out["events_raw_rows"], out["payload_bytes"] = row["n"], row["b"]
        if drafts_days > 0:
            cutoff = time.time() - drafts_days * 86400.0
            row = self._one("SELECT COUNT(*) n FROM drafts WHERE updated_at < "
                            "? AND status NOT IN ('pending','queued')", (cutoff,))
            out["draft_rows"] = row["n"] if row else 0
        return out

    def db_info(self, retention=None, exact=True):
        """Size, row counts and the oldest thing kept — the numbers a person
        needs before deciding whether to prune or to raise a retention knob.

        `exact=False` skips the two queries that read every stored payload (the
        raw-payload count and `prunable`'s `SUM(LENGTH(raw_json))`). An agent
        calling `facebook status` between every action should not pay for a census it
        is not looking at; measured, those two scans were a fifth of a round,
        which matters because a round's cost is what flattens the send gaps
        (tests/test_acceptance.py has the arithmetic). The exact numbers are
        still what `facebook db tables` and `facebook db prune --dry-run` report, and when
        they are omitted the payload says so rather than reporting zero.
        """
        out = {"path": self.path, "tables": {}, "retention": dict(retention or {}),
               "exact": bool(exact)}
        try:
            out["size_bytes"] = (Path(self.path).stat().st_size
                                 if Path(self.path).exists() else 0)
        except OSError:
            out["size_bytes"] = 0
        names = [r["name"] for r in self._all(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT "
            "LIKE 'sqlite_%' ORDER BY name")]
        total = 0
        for name in names:
            row = self._one(f"SELECT COUNT(*) n FROM {name}")
            n = row["n"] if row else 0
            total += n
            out["tables"][name] = n
        out["rows"] = total
        row = self._one("SELECT MIN(ts) old, MAX(ts) recent, COUNT(*) n FROM "
                        "events WHERE kind <> ''")
        out["events_oldest"] = (row["old"] or 0) if row else 0
        out["events_newest"] = (row["recent"] or 0) if row else 0
        out["events_rows"] = (row["n"] if row else 0)
        row = self._one("SELECT MAX(updated_at) t FROM notables")
        out["notables_updated"] = (row["t"] or 0) if row else 0
        if exact:
            row = self._one("SELECT COUNT(*) n FROM events WHERE raw_json IS "
                            "NOT NULL AND raw_json <> ''")
            out["events_with_raw"] = row["n"] if row else 0
            out["prunable"] = self.prunable(retention or {})
        else:
            out["events_with_raw"] = None     # not measured by this command
            out["prunable"] = None
        return out

    def vacuum(self):
        """Hand the freed pages back to the filesystem (after a prune that
        only cleared payloads, the file stays big on purpose until you say
        otherwise)."""
        self._c().execute("VACUUM")
        try:
            return Path(self.path).stat().st_size
        except OSError:
            return 0

    def stats(self):
        return {"events": self.counts("events"),
                "work_orders": self.counts("work_orders"),
                "drafts": self.counts("drafts"),
                "notables": self.counts("notables"),
                "notifications": self.counts("notifications"),
                "containers": len(self.containers(enabled_only=False))}


def _with_payload(r):
    d = dict(r)
    # jread, not json.loads: a work order whose payload was truncated by the
    # 4000-char cap used to raise, and one corrupt row stopped the whole round
    d["payload"] = jread(d.get("payload_json"), {})
    return d
