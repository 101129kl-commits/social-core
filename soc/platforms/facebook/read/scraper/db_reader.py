"""db_facebook read provider — patrol reads the scraper's DB, not a browser.

`db_writer` (this package) turns one engine run into `scraper.db`; this module
is the other half of contract v1: a read provider that hands the core the same
canonical rows a browser patrol would have produced, with no Chromium and no
second browser identity on the account. Registered as `db_facebook`
(`[read] feed = "db_facebook"`), and the whole point of `mode C`'s
`collect → patrol → drain` round: the collect loop writes, `DbReader` reads,
the core never opens a window to do it.

四個必須做對的事 / the four things this file exists to get right

1. **兩個 SQLite 檔，reader 只開唯讀。** The core's DB is
   `<state>/facebook.db` (WAL, owned by `soc/core/state.py`); the scraper's is
   `<state>/facebook/scraper.db` (`db_writer.default_db_path`). This reader
   never touches the first, and opens the second with
   `sqlite3.connect("file:…?mode=ro", uri=True)`: a patrol that writes would
   take a write lock and block the scraper's `BEGIN IMMEDIATE`, which is how a
   read side quietly becomes a writer that loses runs. `mode=ro` plus the
   writer's WAL/`busy_timeout` is what lets both processes run at once.
2. **Freshness has one owner per number, and this reader only borrows one.**
   `[gate] reply_window_h` belongs to the core (`soc/core/config.py`
   `DEFAULT_GATE`, editable in `[gate]`, read the same way `scout.py:82` and
   `gate.py:99` read it); `meta.cadence_s` belongs to the scraper. The rule
   applied here is the contract's: `now - ts > reply_window_h * 3600` is *not
   new work*, so the row is not returned — but it is **counted and surfaced**
   (`skipped_stale` in every read's bookkeeping and in `health()`, plus a
   `stale_rows_in_db` count measured from the DB itself so the number does not
   depend on how many patrols this process happened to run). 靜默丟棄是禁忌:
   a row that vanishes from a patrol is indistinguishable from a row the
   scraper never wrote, which is the exact reporting bug the 58-of-69 expiring
   events in `CONTRACT-v0.md` §2 measured. Two ways this could be faked, both
   closed here: a private threshold (a second source for one fact — so the
   number is *read*, from `[gate]` through the core's loader, and the fallback
   is `config.DEFAULT_GATE` imported, never a literal 48), or using
   `cadence_s` as an age filter (it is a crawl promise for the red light, not a
   statement about the conversation, and doubling it here would act on work the
   gate would refuse anyway).
3. **Provenance is checked before a row is handed over.** `meta` is compared
   with the resolved `AccountPlan` through `soc/core/account_mode.check_meta()`
   — the only allowed comparison, because that module is the single source of
   truth for who owns which browser. Problems mean **no rows**: every read
   method raises `ProviderError` naming the drift. 不 fallback 回 browser
   reader 是法律不是偏好 — the silent substitution ("can't read the DB, must be
   the browser's turn") is precisely how "read from the scraper" becomes a
   second Chromium on the PRIMARY account, and the law is `providers`' own:
   *a name that resolves to nothing is a loud error, never a fallback*.
4. **The row shape is the writer's promise, verified not trusted.** Rows come
   back `canonical()`-shaped and only that (12 keys, no DB columns leaking);
   `container` is back-filled from the `Target` the way
   `read/browser.py:91-97` does; comments carry `respond_to` and their parent
   (the `parent_external_id` column, mirrored into `raw` because `canonical()`
   has no parent field). A post row is supposed to be the deep one
   (`depth_done >= 1`) — the writer refuses shallow twins, and this reader
   *asserts and skips* rather than trusting: a shallow row that reached the DB
   would win the core's first-write-wins dedup and eat the body.

`capabilities()` declares all four purposes even though `scraper.db` as it
stands answers two of them: `Readers.health()` capability-checks every bound
purpose (`readers.py:110-117`), so a reader that declares two of four turns
`doctor` red on a row no operator can interpret — while the method that
genuinely cannot answer says so loudly, which is the other half of the same
rule (silence must not look like Facebook's answer).
"""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path

from soc.core import account_mode
from soc.core import config as core_config
from soc.core.providers.base import ProviderError, canonical

from . import db_writer

#: All four purposes, contract v1 §4. `scraper.db` today holds `post` and
#: `comment` rows only, and `read_replies` / `read_profile` say so per call —
#: the declaration is about what a `db_facebook` binding may be asked, not
#: about what this file happens to contain.
CAP_ALL = {"feed", "comments", "replies", "profile"}

#: Operator keys in `[providers.db_facebook]`. `db` is the seam every test in
#: `tests/test_scraper_db_reader.py` uses (a tmp DB), and the two overrides let
#: an operator pin the freshness window or the mode the DB must match without
#: editing the core's config. Keys starting with `_` are core plumbing (the
#: same exemption `PttFileReader` and `FileImportReader` give themselves), so a
#: future injection of `_gate` / `_account_plan` from `readers.ctx_for` will not
#: be called an unknown key here.
ALLOWED = ("db", "state_root", "reply_window_h", "account_mode", "identity",
           "tz")

#: `ts <= 0` cannot be judged for freshness, and contract §1 says the scraper
#: already refused such rows: seeing one is a defect, so it is counted and
#: named, never handed out as fresh and never dropped in silence.
KIND_NOTIFICATION = "notification"
KIND_PERSON = "person"


class DbReader:
    """Reads the scraper's `scraper.db` through the read protocol.

    Constructed `cls(ctx)` like every other provider; options are validated in
    the constructor so a typo in `[providers.db_facebook]` is a startup error
    rather than a patrol that reads the wrong file.
    """

    name = "db_facebook"

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = dict(ctx.opts or {})
        self.tz = str(self.opts.get("tz") or getattr(ctx, "tz", "")
                      or "Asia/Taipei")
        for key in list(self.opts):
            if key.startswith("_"):
                continue                 # core plumbing, not operator config
            if key not in ALLOWED:
                raise ProviderError(
                    f"[providers.db_facebook] unknown key {key!r} "
                    f"({'|'.join(ALLOWED)})")

        self.db_path = self._resolve_db_path()
        self._conn = None
        self._open_error = ""
        self._meta = None
        self._cfg = None                 # the core's Config, loaded lazily
        self._cfg_failed = False
        self._plan = None
        self._plan_problems = []
        self._prov = None
        self._window_h = None
        self.window_source = ""
        # An explicit window is validated here, not at first read: a bad number
        # in `[providers.db_facebook]` is a startup error like an unknown key,
        # not a patrol that reports "0 rows, 0 stale" with a window it cannot
        # name. Reading the *config's* window stays lazy (below), because a
        # provider must not pay for a config load just to be constructed.
        given = self.opts.get("reply_window_h")
        gate = self.opts.get("_gate")
        if given in (None, "") and isinstance(gate, dict):
            given = gate.get("reply_window_h")
        if given not in (None, ""):
            self._window_h = self._as_hours(given)
            self.window_source = "[providers.db_facebook] reply_window_h"

        # Bookkeeping. The contract's "counted and surfaced" lives here for the
        # lifetime of the instance (one provider per round, per `Readers`
        # cache), and `health()` also measures the DB-side counts so doctor's
        # numbers never depend on how many patrols this process ran.
        self.skipped_stale = 0
        self.skipped_no_ts = 0
        self.skipped_shallow = 0
        self.stale_kinds = {}
        self.problems = []               # rows that could not be handed out
        self.last_call = {}              # the last read's own accounting

    # ----------------------------------------------------------- the file
    def _resolve_db_path(self):
        """`[providers.db_facebook] db` if set, else the writer's own default.

        The default is *asked from the writer*, not spelled out again here: one
        filename, one owner. A per-test `db` override is the whole reason the
        suite can build a throwaway DB and read it back.
        """
        given = str(self.opts.get("db") or "")
        if given:
            p = Path(given)
            return p if p.is_absolute() else self.ctx.resolve(given)
        root = self.opts.get("state_root") or getattr(self.ctx.paths, "state",
                                                     None)
        return db_writer.default_db_path(root)

    def _db(self):
        """The read-only connection, opened once.

        `mode=ro` is the point: the reader never creates, never migrates, never
        writes, and therefore never holds a lock the writer needs. A missing or
        unreadable file is a *problem* (red in `health()`, a `ProviderError`
        from a read), not a zero — `CONTRACT-v0.md` §2: "an unreadable DB is a
        problem, not a zero".
        """
        if self._conn is None:
            path = Path(self.db_path)
            if not path.exists():
                self._open_error = (f"{path} does not exist — no scraper run "
                                    f"has written this DB yet")
                raise ProviderError(self._open_error)
            try:
                conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro",
                                       uri=True, timeout=30.0)
            except sqlite3.Error as e:
                self._open_error = (f"cannot open {path} read-only: "
                                    f"{type(e).__name__}: {e}")
                raise ProviderError(self._open_error) from e
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA busy_timeout = 5000")
            except sqlite3.Error:         # advisory only; keep reading
                pass
            self._conn = conn
        return self._conn

    def close(self):
        """Idempotent: `Readers.close()` calls it, and a caller that closes by
        hand and then lets the round end must not see an error."""
        if self._conn is not None:
            try:
                self._conn.close()
            except sqlite3.Error:
                pass
            self._conn = None

    # ------------------------------------------------------------- config
    def _core_cfg(self):
        """The core's loaded `Config`, once per instance, or None.

        A provider is not supposed to reach into app config (`Ctx` exists so it
        does not), but the freshness knob is the core's fact and the contract
        says this reader applies it — so the one thing borrowed here is the knob
        the core itself would have used, read through the core's own loader
        (`[gate]` deep-merged with `local.toml`, exactly as `scout.py:82`
        sees it). Every failure to load is swallowed and reported by the
        fallback in `reply_window_h()`, because a config problem must not turn
        into "the reader is broken".
        """
        if self._cfg is None and not self._cfg_failed:
            try:
                self._cfg = core_config.load()
            except Exception as e:
                self._cfg_failed = True
                self.window_source = (f"config.load() failed "
                                      f"({type(e).__name__})")
            else:
                self._cfg_failed = False
        return self._cfg

    def _as_hours(self, given):
        """An override in hours, or a loud refusal. `0` and negatives are
        refused too: a window that makes every row stale is a config mistake
        wearing a number, and the contract's number is not ours to reinterpret."""
        try:
            hours = float(given)
        except (TypeError, ValueError) as e:
            raise ProviderError(
                f"[providers.db_facebook] reply_window_h must be a number of "
                f"hours, got {given!r}") from e
        if hours <= 0:
            raise ProviderError(
                f"[providers.db_facebook] reply_window_h is {hours}: a "
                f"non-positive window would make every row stale, which is a "
                f"typo, not a policy")
        return hours

    def reply_window_h(self):
        """`[gate] reply_window_h`, in hours — read, not re-declared.

        Order: `[providers.db_facebook] reply_window_h` (an explicit operator
        override, and the deterministic seam tests use) → the live config's
        `[gate] reply_window_h` → `config.DEFAULT_GATE["reply_window_h"]`, the
        core's own default number imported from the module that owns it. The
        last one is why there is no `48` in this file.
        """
        if self._window_h is None:
            given = self.opts.get("reply_window_h")
            gate = self.opts.get("_gate")
            if given in (None, "") and isinstance(gate, dict):
                given = gate.get("reply_window_h")
            cfg = self._core_cfg()
            if given not in (None, ""):
                self._window_h = self._as_hours(given)
                self.window_source = "[providers.db_facebook] reply_window_h"
            elif cfg is not None:
                # The same table `scout.py:82` and `gate.py:99` read. No number
                # of its own here: the fallback is the core's own default,
                # imported from the module that owns it.
                self._window_h = float(cfg.gate.get("reply_window_h")
                                       or core_config.DEFAULT_GATE["reply_window_h"])
                self.window_source = "config [gate] reply_window_h"
            else:
                self._window_h = float(core_config.DEFAULT_GATE["reply_window_h"])
                self.window_source = "config.DEFAULT_GATE (core's default)"
        return self._window_h

    def _now(self):
        """The clock the core handed us (`Ctx.now_fn`), so a test can pin time."""
        fn = getattr(self.ctx, "now_fn", None)
        return float(fn() if callable(fn) else __import__("time").time())

    # --------------------------------------------------------- provenance
    def plan(self):
        """The core's side of the answer: a resolved `AccountPlan`.

        `readers.ctx_for` injects the plan for the `browser` provider only, so
        the reader resolves it from the same inputs the core does (mode from
        the config's `[platform] account_mode`, state root from `Ctx.paths`,
        identity from `Ctx.identity`) through `account_mode.resolve` — the one
        function that knows the path rules. Never a plan of its own making: a
        plan it invented could not detect drift.
        """
        if self._plan is None and not self._plan_problems:
            mode = str(self.opts.get("account_mode") or "")
            cfg = self._core_cfg()
            if not mode:
                mode = str(getattr(cfg, "account_mode", "")
                           or account_mode.DEFAULT_MODE)
            ident = str(self.opts.get("identity")
                        or getattr(self.ctx, "identity", "") or "")
            root = (self.opts.get("state_root")
                    or getattr(self.ctx.paths, "state", None)
                    or self.db_path.parent.parent)
            try:
                self._plan = account_mode.resolve(mode, state_root=str(root),
                                                  identity=ident)
            except account_mode.ModeError as e:
                self._plan_problems = [f"the core cannot resolve an account "
                                       f"plan to compare this DB with: {e}"]
        return self._plan

    def meta(self):
        """The DB's `meta` table as a dict (empty when absent or unreadable)."""
        if self._meta is None:
            out = {}
            try:
                cur = self._db().execute("SELECT key, value FROM meta")
                out = {str(k): str(v) for k, v in cur.fetchall()}
            except ProviderError:
                out = {}
            except sqlite3.Error as e:
                self._open_error = (f"cannot read meta from {self.db_path}: "
                                    f"{type(e).__name__}: {e}")
                out = {}
            self._meta = out
        return self._meta

    def schema_version(self):
        try:
            return int(float(self.meta().get("schema_version") or 0))
        except (TypeError, ValueError):
            return 0

    def provenance_problems(self):
        """`check_meta()`'s answer, plus anything that blocks a trustworthy read.

        The comparison itself is `account_mode.check_meta()` and nothing else —
        the scraper publishes, the core compares, and a reader that did its own
        string matching would be a second spelling of the mode contract. Mode
        drift, a missing `meta.account_mode`, a missing or different identity all
        land here, and every one of them means: refuse to hand out rows.
        """
        if self._prov is None:
            probs = list(self._plan_problems)
            if self._open_error:
                probs.append(self._open_error)
            plan = self.plan()
            if plan is not None:
                probs += account_mode.check_meta(plan, self.meta())
            got = self.schema_version()
            if got != db_writer.SCHEMA_VERSION:
                probs.append(
                    f"schema_version {got or '(missing)'} does not match this "
                    f"reader's {db_writer.SCHEMA_VERSION}: refusing to read "
                    f"rows whose columns it would have to guess")
            self._prov = probs
        return self._prov

    def _refuse(self, purpose):
        """The provenance gate in front of every read.

        Raises loudly. There is deliberately no `except: fall back to the
        browser reader` anywhere in this class: `readers.py` treats a
        `ProviderError` as an error string on that one binding, so the round
        reports the drift and reads nothing, and no second browser ever opens.
        """
        probs = self.provenance_problems()
        if not probs:
            return
        raise ProviderError(
            f"db_facebook refuses to answer read.{purpose}: "
            + "; ".join(probs)
            + " — no fallback to the browser reader (a silent substitution is "
              "how reading the scraper's DB becomes a second Chromium on the "
              "account)")

    # ------------------------------------------------------------ rows
    def _row(self, rec):
        """One `observations` row -> exactly one `canonical()` row.

        The body, author, stamps and ids come from the columns (the writer's
        resolved answer), the platform's own payload from `raw_json`. The
        columns win over `raw` where both carry a fact, because `raw` is what
        the engine saw and the columns are what the contract decided. DB-only
        bookkeeping rides inside `raw` (`collected_at` next to `ts` so a reader
        can tell "when this was posted" from "when we crawled it", and the
        parent id next to `marker`) — it must not become a canonical field.
        """
        try:
            raw = json.loads(rec["raw_json"] or "{}")
        except (ValueError, TypeError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        parent = str(rec["parent_external_id"] or "")
        if parent and not raw.get("parent_external_id"):
            raw["parent_external_id"] = parent
        for key in ("collected_at", "first_collected_at", "ts_source",
                    "text_completeness", "depth_done", "run_id"):
            raw[key] = rec[key]
        raw["url_verified"] = bool(rec["url_verified"])
        return canonical(
            kind=rec["kind"],
            author=rec["author"] or "",
            text=rec["text"] or "",
            url=rec["url"] or "",
            external_id=rec["external_id"] or "",
            container=rec["container"] or "",
            person_url=str(raw.get("person_url") or raw.get("link") or ""),
            ts=float(rec["ts"] or 0),
            time_label=rec["time_label"] or "",
            marker=parent or str(raw.get("marker") or ""),
            respond_to=rec["respond_to"] or "",
            raw=raw,
        )

    def _select(self, kind, *, after=0, limit=0, where="", params=()):
        """Rows of one kind, oldest-first (arrival order), id-cursor resume."""
        sql = ("SELECT * FROM observations WHERE kind=? AND id>?"
               + (f" AND ({where})" if where else "")
               + " ORDER BY id")
        args = [kind, int(after)] + list(params)
        if limit:
            sql += " LIMIT ?"
            args.append(int(limit))
        try:
            return self._db().execute(sql, args).fetchall()
        except ProviderError:
            raise
        except sqlite3.Error as e:
            raise ProviderError(f"db_facebook cannot read {self.db_path}: "
                                f"{type(e).__name__}: {e}") from e

    def _count(self, sql, args=()):
        try:
            row = self._db().execute(sql, args).fetchone()
            return int(row[0] or 0) if row else 0
        except (ProviderError, sqlite3.Error):
            return 0

    # ---------------------------------------------------------- freshness
    def _fresh(self, rec, now, *, purpose):
        """Contract §2, applied here by the reader that owns the applying.

        Returns True when the row is still new work. A rejected row is counted
        (per kind, per purpose, in `last_call`) and, for the defect cases,
        named in `self.problems` — never silently dropped. `cadence_s` is never
        consulted: it is the scraper's crawl promise and belongs to the red
        light in `health()`, not to the question "is this conversation still
        worth answering".
        """
        ts = float(rec["ts"] or 0)
        if ts <= 0:
            self.skipped_no_ts += 1
            self.problems.append(
                f"observation {rec['id']} ({rec['external_id'] or rec['url']}) "
                f"has ts={rec['ts']}: contract §1 refuses such rows, so it is "
                f"not handed out as fresh work")
            return False
        window_s = self.reply_window_h() * 3600.0
        if (now - ts) > window_s:
            self.skipped_stale += 1
            key = str(rec["kind"])
            self.stale_kinds[key] = self.stale_kinds.get(key, 0) + 1
            call = self.last_call.setdefault("skipped_kinds", {})
            call[key] = call.get(key, 0) + 1
            self.last_call["skipped_stale"] = \
                self.last_call.get("skipped_stale", 0) + 1
            return False
        return True

    @staticmethod
    def _cursor_id(cursor):
        """The cursor is a plain observation id (the tree's pattern is a plain
        integer string — `PttFileReader` pages by row index). Staleness is not
        encoded in it: `scout.py:160` stores whatever string comes back and
        hands it back next patrol, so the only safe payload is the one this
        reader can parse after a restart."""
        try:
            return max(0, int(float(str(cursor or "").strip() or 0)))
        except (TypeError, ValueError):
            return 0

    def _start(self, purpose, after=0):
        """Per-call bookkeeping, so a caller can see what one read did to the
        counters instead of diffing two `health()` snapshots."""
        self.last_call = {"purpose": purpose, "cursor_in": int(after),
                          "scanned": 0, "returned": 0, "skipped_stale": 0,
                          "skipped_kinds": {}}

    def _finish(self, purpose, *, rows, scanned, more, resume_from):
        """Cursor + bookkeeping. `more` means rows remain unread, in which case
        the cursor names the last row *scanned* (stale and shallow ones
        included), so a resume never re-skips work it already skipped. The
        staleness count rides out in `self.last_call` — the tree's cursor is a
        plain integer string (`scout.py:160` stores it verbatim), so it cannot
        carry a second field."""
        cursor = str(int(resume_from)) if more and int(resume_from) > 0 else ""
        self.last_call.update({"purpose": purpose, "returned": len(rows),
                               "scanned": int(scanned), "cursor_out": cursor})
        return rows, cursor

    # ------------------------------------------------------------- reads
    def capabilities(self):
        """All four purposes (contract §4) — `read_replies` and `read_profile`
        are the honest `ProviderError`s, the declaration is the binding's
        contract."""
        return set(CAP_ALL)

    def read_feed(self, target, limit=20, cursor=None):
        """Posts the scraper has, deep rows only, inside the reply window.

        `assert`-and-skip on the deep-row rule: `depth_done < 1` on a post row
        means the writer (or an older writer) emitted the shallow list twin, and
        handing it to `state.add_event` would let it win the first-write-wins
        dedup and eat the body. Such a row is counted and named, not returned.
        """
        self._refuse("feed")
        now = self._now()
        limit = max(1, int(limit))
        after = self._cursor_id(cursor)
        self._start("feed", after)
        scan = max(limit * 4, 50)         # bounded scan window: stale rows are
        container = str(getattr(target, "container", "") or "")
        if container:
            # Same leniency as `file_import`: a row with no container of its
            # own is the patrolled container's, and `scout` files it there
            # anyway.
            where, params = "container=? OR container=''", (container,)
        else:
            where, params = "", ()
        recs = self._select("post", after=after, limit=scan, where=where,
                            params=params)
        rows = []
        last = after
        for rec in recs:
            last = int(rec["id"])
            if int(rec["depth_done"] or 0) < 1:
                self.skipped_shallow += 1
                self.problems.append(
                    f"observation {rec['id']} ({rec['external_id']}) is a "
                    f"shallow post row (depth_done={rec['depth_done']}): the "
                    f"contract promises one deep row per post, so this one is "
                    f"skipped rather than risk eating the body in dedup")
                continue
            if not self._fresh(rec, now, purpose="feed"):
                continue
            row = self._row(rec)
            if container:
                row["container"] = row["container"] or container
            rows.append(row)
            if len(rows) >= limit:
                break
        return self._finish("feed", rows=rows, scanned=len(recs),
                            more=len(rows) >= limit or len(recs) >= scan,
                            resume_from=last)

    def read_comments(self, target, limit=40):
        """Comments under one post, with `respond_to` and the parent id.

        Match order mirrors `PttFileReader.read_comments`: the parent id is
        exact, a permalink is next, the container is the fallback a patrol asks
        for when it only knows the container. Comments are separate flat rows
        (contract §3), so a nested reply is its own row whose
        `parent_external_id` names the comment above it — reachable through
        both `marker` and `raw["parent_external_id"]`.
        """
        self._refuse("comments")
        now = self._now()
        limit = max(1, int(limit))
        ext = str(getattr(target, "external_id", "") or "")
        url = (str(getattr(target, "url", "") or "")).split("?")[0]
        container = str(getattr(target, "container", "") or "")
        self._start("comments")
        tries = []
        if ext:
            tries.append(("parent_external_id=?", (ext,)))
        if url:
            tries.append(("url=? OR url LIKE ?", (url, url + "%")))
        if container:
            tries.append(("container=? OR container=''", (container,)))
        tries.append(("", ()))            # nothing to match on: the whole feed
        for where, params in tries:
            recs = self._select("comment", where=where, params=params)
            rows = [self._row(r) for r in recs
                    if self._fresh(r, now, purpose="comments")][:limit]
            if rows:
                self.last_call["scanned"] = len(recs)
                self.last_call["matched_by"] = where or "(all)"
                for row in rows:
                    row["container"] = row["container"] or container
                return rows
        # Nothing matched under any key: report the widest scan, and hand back
        # nothing. An empty list here is honest — this container really has no
        # comments in this DB — unlike the `read_replies` case, where the *DB*
        # cannot ask the question at all.
        self.last_call["matched_by"] = "(none)"
        return []

    def read_replies(self, limit=25):
        """`kind='notification'` rows when the DB has them; a loud refusal when
        it does not.

        `db_writer` writes post and comment rows only, so a mode-A scraper.db
        cannot answer "who replied to me" — and the answer to a question this
        source cannot ask is an error, not an empty list: an empty list reads as
        "nobody replied", which is a claim about Facebook the DB never made.
        """
        self._refuse("replies")
        now = self._now()
        self._start("replies")
        total = self._count("SELECT count(*) FROM observations WHERE kind=?",
                            (KIND_NOTIFICATION,))
        if not total:
            raise ProviderError(
                "db_facebook cannot answer read.replies: scraper.db holds the "
                "posts and comments one crawl saw, not the account's "
                "notification list — that needs a read provider with a "
                "session. Bind [read] replies to one.")
        recs = self._select(KIND_NOTIFICATION, limit=max(1, int(limit)) * 4)
        self.last_call["scanned"] = len(recs)
        return [self._row(r) for r in recs
                if self._fresh(r, now, purpose="replies")][:max(1, int(limit))]

    def read_profile(self, target):
        """`kind='person'` rows for one person, or a loud refusal.

        The engine records posts and comments, so no `db_facebook` deployment
        can do a profile lookup yet — same rule as `PttFileReader`: the method
        says so, and `capabilities()` still declares the purpose.
        """
        self._refuse("profile")
        now = self._now()
        self._start("profile")
        total = self._count("SELECT count(*) FROM observations WHERE kind=?",
                            (KIND_PERSON,))
        if not total:
            raise ProviderError(
                "db_facebook cannot answer read.profile: the scraper records "
                "what a container showed, never a person page. Bind "
                "[read] profile to a provider that can (api/browser).")
        url = str(getattr(target, "url", "") or "") or \
            str(getattr(target, "person_url", "") or "")
        name = str(getattr(target, "name", "") or "")
        recs = self._select(KIND_PERSON)
        self.last_call["scanned"] = len(recs)
        hits = [r for r in recs if self._fresh(r, now, purpose="profile")]
        rows = [self._row(r) for r in hits
                if (url and ((r["url"] or "") == url or
                             (r["external_id"] or "") == url)) or
                (name and (r["author"] or "") == name)]
        return (rows or [self._row(r) for r in hits])[:1]

    # ------------------------------------------------------------ health
    def _profile_ok(self):
        """MERGE-PLAN §5: A — the read profile has a real logged-in Chromium
        identity; C — the shared (write) profile exists.

        The answer is `account_mode.read_profile_state()`, the one owner of that
        question — not a third reading of the path. This file used to ask
        `(read / "Default").exists()` itself, which agreed with the owner only
        by luck: it could not see a directory that exists but was never logged
        into, nor tell a copied state file from a persistent context (Task A1's
        distinction). A False here is a finding, reported as a warning rather
        than a red problem, exactly as `doctor.py` treats the same fact.
        """
        plan = self.plan()
        if plan is None:
            return False
        try:
            return bool(account_mode.read_profile_state(plan)["usable"])
        except account_mode.ModeError:
            # The plan could not be resolved at all: that is already a
            # provenance problem, and health() reports it. Pretending the
            # profile is fine would turn "we do not know" into "we are ready".
            return False

    def _lock_ok(self):
        """A — the read lock is free or held by this pid; C — the round lock is
        held by this pid (the core owns the browser, and this reader runs
        inside its round). `soc/core/lock.py:81` writes `<pid> <role>` into the
        lock file, so "held by whom" is answerable without a second protocol."""
        plan = self.plan()
        if plan is None:
            return False
        path = Path(plan.read_lock)
        holder = 0
        try:
            text = path.read_text(encoding="utf-8").strip()
            holder = int(text.split()[0]) if text else 0
        except (OSError, ValueError):
            holder = 0
        mine = holder and holder == os.getpid()
        if account_mode.is_split(plan.mode):
            return bool(holder == 0 or mine)   # free, or ours
        return bool(mine)

    def health(self, online=False):
        """The `read:db_facebook` row doctor prints (contract §2 + v1 §5).

        Yellow (`not_ready`) only for an empty `runs` table: the DB exists, its
        provenance checks out, nobody has scraped yet. Red for a DB that cannot
        prove its mode, drifts on mode or identity, is on a schema this reader
        does not understand, cannot be opened, or is staler than twice the
        cadence *it* published. `skipped_stale` is this process's bookkeeping;
        `stale_rows_in_db` is the same fact measured from the file, so doctor
        says the same thing on the first patrol and the fiftieth.
        """
        now = self._now()
        meta = self.meta()
        cadence = 0.0
        try:
            cadence = float(meta.get("cadence_s") or 0)
        except (TypeError, ValueError):
            cadence = 0.0
        h = {
            "ok": True, "problems": [], "warnings": [], "notes": [],
            "provider": self.name, "db_path": str(self.db_path),
            "rows_total": 0, "newest_collected_at": 0.0,
            "oldest_unseen_age_h": 0.0, "skipped_stale": self.skipped_stale,
            "skipped_no_ts": self.skipped_no_ts,
            "skipped_shallow": self.skipped_shallow,
            "stale_kinds": dict(self.stale_kinds), "stale_rows_in_db": 0,
            "schema_version": self.schema_version(),
            "scraper_version": str(meta.get("scraper_version") or ""),
            "identity": str(meta.get("identity") or ""),
            "account_mode": str(meta.get("account_mode") or ""),
            "collected_by": str(meta.get("collected_by") or ""),
            "last_wall": 0.0, "cadence_s": cadence, "not_ready": False,
            "reply_window_h": None, "freshness_source": "",
            "mode_ok": True, "profile_ok": False, "lock_ok": False,
        }
        try:
            h["reply_window_h"] = self.reply_window_h()
            h["freshness_source"] = self.window_source
        except ProviderError as e:
            h["problems"].append(str(e))
        h["problems"] += self.provenance_problems()
        h["mode_ok"] = not self.provenance_problems()
        try:
            conn = self._db()
        except ProviderError as e:
            h["ok"] = False
            if str(e) not in h["problems"]:
                h["problems"].append(str(e))
            h["profile_ok"], h["lock_ok"] = self._profile_ok(), self._lock_ok()
            return h

        h["rows_total"] = self._count("SELECT count(*) FROM observations")
        runs = self._count("SELECT count(*) FROM runs")
        newest = last_wall = 0.0
        try:
            row = conn.execute("SELECT MAX(collected_at) AS c, MIN(CASE WHEN "
                               "ts>0 THEN ts END) AS oldest FROM observations"
                               ).fetchone()
            newest = float((row["c"] if row is not None else 0) or 0)
            oldest = float((row["oldest"] if row is not None else 0) or 0)
            run = conn.execute("SELECT MAX(last_wall) AS w FROM runs").fetchone()
            last_wall = float((run["w"] if run is not None else 0) or 0)
        except sqlite3.Error as e:
            h["problems"].append(f"cannot read freshness counters: "
                                 f"{type(e).__name__}: {e}")
            newest = last_wall = 0.0
            oldest = 0.0
        try:
            meta_wall = float(meta.get("last_wall") or 0)
        except (TypeError, ValueError):
            meta_wall = 0.0
        h["last_wall"] = max(last_wall, meta_wall)
        h["newest_collected_at"] = newest
        # The oldest thing it would still hand out: work that has been sitting
        # here longest, which is what "oldest_unseen" means for a reader.
        h["oldest_unseen_age_h"] = (round((now - oldest) / 3600.0, 3)
                                    if oldest > 0 else 0.0)
        window_s = (h["reply_window_h"] or 0.0) * 3600.0
        if window_s:
            h["stale_rows_in_db"] = self._count(
                "SELECT count(*) FROM observations WHERE ts>0 AND ts<?",
                (now - window_s,))
        h["skipped_stale_max"] = max(self.skipped_stale,
                                     h["stale_rows_in_db"])

        if not runs:
            # Yellow, and only yellow when nothing else is wrong: an empty
            # `runs` table is the scraper's own answer to "has this ever
            # finished a run", which is the only thing `not_ready` may mean.
            if not h["problems"]:
                h["not_ready"] = True
                h["problems"].append(
                    "no scrape has completed yet: run the scraper once "
                    f"(python -m soc.platforms.facebook.read.scraper.db_writer "
                    f"<raw.jsonl> --db {self.db_path})")
        else:
            if newest <= 0:
                h["problems"].append(
                    f"runs table is not empty but no row has collected_at — "
                    f"{self.db_path} cannot say when it last crawled")
            elif cadence <= 0:
                h["problems"].append(
                    "meta.cadence_s is missing or not a number: the red light "
                    "needs the scraper's own crawl promise, and this reader "
                    "will not substitute one")
            else:
                age_s, limit_s = now - newest, cadence * 2.0
                h["stale_health_age_h"] = round(age_s / 3600.0, 3)
                if age_s > limit_s:
                    h["problems"].append(
                        f"the newest crawl is {age_s / 3600.0:.1f} h old and "
                        f"the scraper promised every {cadence / 3600.0:.1f} h "
                        f"(red after {limit_s / 3600.0:.1f} h): the DB is "
                        f"stale, its rows are not new work")
        if self.skipped_shallow:
            h["warnings"].append(
                f"{self.skipped_shallow} shallow post row(s) skipped "
                f"(contract §3 promises one deep row per post)")
        if self.skipped_no_ts:
            h["warnings"].append(
                f"{self.skipped_no_ts} row(s) with ts<=0 skipped (contract §1 "
                f"refuses them at write time)")
        if not self._profile_ok():
            h["warnings"].append(
                f"mode {self.plan().mode if self.plan() else '?'} read "
                f"profile is not set up yet: "
                f"{self.plan().read_profile if self.plan() else '?'}")
        h["profile_ok"], h["lock_ok"] = self._profile_ok(), self._lock_ok()
        if not h["lock_ok"]:
            h["warnings"].append(
                f"lock check: {self.plan().read_lock if self.plan() else '?'} "
                f"is not in the state mode "
                f"{self.plan().mode if self.plan() else '?'} expects")
        h["problems"] += list(self.problems)
        h["ok"] = not h["problems"]
        return h


__all__ = ["DbReader", "CAP_ALL", "ALLOWED"]
