"""Contract v1 writer: engine output -> `scraper.db`, the file `DbReader` reads.

Why this module exists
----------------------
The merged engine's only persistence is `raw.jsonl` (`sites/base.py:save`, one
appended `asdict(post)` line per depth stage, `compact()` folding it to the
latest line per post). That is the scraper's own ledger, not a read contract:
it has no `ts`, no crawl time, no completeness, no provenance, and the same
post appears several times with different depth. `CONTRACT-v0.md` §1-§3 and
`MERGE-PLAN.md` §5 say what a reader may be handed instead. This module is the
writer half of that contract; the reader half (`DbReader`, entry point
`db_facebook`) reads the file this produces and never the JSONL.

The three laws enforced here
----------------------------
1. **`ts` is an absolute platform stamp, or the row is refused.** §1 refuses
   rather than repairs: no resolvable stamp -> the row does NOT go into
   `observations`; it goes into `rejected` with `reason='no_absolute_ts'`, the
   source id and the label that could not be parsed, and it counts in
   `rows_in` but not `rows_kept`. Crawl time lives in `collected_at`, a
   different column with a different meaning, and is never copied into `ts`.
   Why it is worth the refusal: the core's `expire_old_events` requires
   `ts>0` while `clear_old_payload` does not, so a `ts=0` event is immortal
   *and* loses its payload on the first prune — a zombie that keeps being
   reported and can never be traced.
2. **One deep row per post; comments are separate flat rows.** A post is
   folded across its `raw.jsonl` lines (deepest wins) and emitted at most
   once; a post the engine never entered (`depth_done < 1`) is bookkeeping
   only and is refused with `reason='shallow_only'` rather than emitted as a
   title-only twin — the core's dedup is first-write-wins
   (`soc/core/state.py:306-333`), so a shallow twin that arrives first eats
   the body. Comments become their own rows with `parent_external_id` as a
   real column *and* inside `raw_json` (the canonical row has no parent
   field, so the hierarchy has to ride in `raw` for `fb2 trace`).
3. **Provenance is published, never invented.** `meta.account_mode`,
   `meta.identity`, `meta.collected_by`, `meta.cadence_s`, `schema_version`
   and `scraper_version` are written per run, and every run records its own
   `runs.mode`. The values come from `soc/core/account_mode.py` (a resolved
   `AccountPlan`), because that module is the single source of truth; the DB
   row is a report of what ran, which `check_meta()` later compares.

Where the absolute stamp actually comes from
--------------------------------------------
Measured on the recorded sample `snaps/run-1_raw.jsonl` (45 lines, 24 unique
posts, 150 comments): the engine never fills `Post.meta`
(`sites/facebook.py:192` builds `Post(...)` with no `meta`), no permalink in
the sample carries a time query parameter, and every comment `time` is a
relative label (`TIME_LINE`). So this writer resolves, in trust order,

    meta.ts / meta.created_time / meta.published_time / meta.time
    top-level created_time / published_time / timestamp
    a time query parameter on the permalink (story_ts, utime, timestamp, t)
    a comment's own `time` label

and stamps `ts_source` with how it got the number
(`platform_relative` < `platform_absolute` < `url_absolute`). A relative
label ("3 小時前") is the platform's own stamp anchored to the crawl clock —
`process/rows.py:_ts` and the core's browser reader resolve it the same way,
and `soc/core/util.py:parse_ts` is the only parser allowed. What is forbidden
is substituting the crawl clock for a missing stamp, which is exactly what
the refusal prevents.

The engine now captures the stamp itself: `sites/facebook.py:read_post_ts`
reads the post's own `<time datetime>` (or a `data-timestamp` epoch, or a
`story_ts` / `utime` / `timestamp` parameter already on the permalink, or the
card's countdown label) into `post.meta["ts"]` + `meta["ts_source"]` +
`meta["time_label"]`, and writes no `ts` at all when nothing parses — so the
refusal below stays the only honest answer for a stampless post. `meta["ts"]`
is a key this writer already read; `meta["ts_source"]` is the single extra key
it now accepts, because the engine knows whether it saw an absolute stamp or a
countdown and a countdown must stay rank 1 (replaceable by a later absolute
sighting) instead of being booked as an absolute stamp. Measured on the
recorded sample `snaps/run-1_raw.jsonl`, which *predates* that capture change
(its `meta` is `{}` on all 24 posts): all 24 post rows are still refused,
honestly — 24 of 174 candidates (13.8%, 100% of post rows) — and the refusal
rate is reported rather than papered over (see `tests/test_scraper_db_writer.py`).
A scrape taken after the capture change clears §1 with the post row instead;
the refusal code path is the same either way.

Two SQLite files, never one
---------------------------
The core's DB is `<state>/<platform>.db` (`state/facebook.db`, WAL, owned by
`soc/core/state.py`). This one is `<state>/<platform>/scraper.db`
(`default_db_path`) — a different file, so a scrape never blocks a patrol and
a reader (`mode=ro`) never blocks a writer. The writer opens read-write and
uses WAL + `busy_timeout`, and writes each run inside one `BEGIN IMMEDIATE`
transaction so a reader never sees half a run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from soc.core import account_mode
from soc.core import paths as core_paths
from soc.core.util import norm_name, parse_ts
from soc.platforms.facebook.process.rows import comment_rows, post_row

# ---------------------------------------------------------------- the versions
#: DDL version. Bump when a column is added, renamed or re-keyed: a reader
#: that does not understand this number must refuse the DB (red), not guess.
SCHEMA_VERSION = 1

#: Which scraper code wrote the rows. Separate from `SCHEMA_VERSION` on
#: purpose: the schema can stay while the engine's row quality changes (a new
#: ts source, a new completeness rule), and `doctor` must be able to tell the
#: two facts apart. Bump with the merged engine's row shape.
SCRAPER_VERSION = "merged-1"

PLATFORM = "facebook"
DB_NAME = "scraper.db"
TZ = "Asia/Taipei"

#: The scraper's own promise: how often it refreshes a container. §2 gives
#: this number to the scraper and nobody else, so it is published into `meta`
#: once and `DbReader` doubles it for the red light instead of inventing a
#: threshold. Default = one scrape a day, the tempo the spike actually ran
#: (cron / one-shot); a deployment that schedules differently passes
#: `cadence_s=` and the DB — not a config copy — stays the truth.
DEFAULT_CADENCE_S = 86400.0

#: Who ran the browser, per mode (MERGE-PLAN §5). Mode stays the single source
#: of truth; these strings are only the published spelling of it, and a
#: resolved plan wins over the table (`_provenance`).
COLLECTED_BY = {"A": "scraper-process", "C": "core-collect"}
COLLECTED_BY_OWNER = {"scraper": "scraper-process", "core": "core-collect"}

REASON_NO_TS = "no_absolute_ts"
REASON_SHALLOW = "shallow_only"
REASON_EMPTY = "empty_text"

#: Trust order for the same fact sighted twice. A stored `ts` is only replaced
#: by a sighting at least as trustworthy, so a later coarse card label can
#: never degrade an absolute stamp (or a fine-grained relative reading).
TS_RANK = {"": 0, "platform_relative": 1, "platform_absolute": 2,
           "url_absolute": 3}

#: Which meta/field names may carry a timestamp. Deliberately narrow: the
#: engine's own `id`/`object_id` are opaque sequence numbers, and a big one
#: (1503851898446646) divided by 1000 lands on a plausible 2017 date. Reading
#: only these keys is what keeps "the platform said so" true.
TS_FIELDS = ("ts", "created_time", "created", "published_time", "published",
             "timestamp", "time", "date")

#: Time query parameters Facebook puts on permalinks and share links.
URL_TS_KEYS = ("story_ts", "utime", "timestamp", "t")

_EPOCH_MIN = 1e8            # 1973: below this a number is a counter, not a date
_MS_MIN = 1e11              # above this the same number is milliseconds
_ABS_DATE_RE = re.compile(r"^\s*\d{4}\s*[-/.年]")


def _abs_label(label) -> bool:
    """True when a label is a calendar date or an epoch, not a countdown.

    Anything else (including a year-less "11月5日", which `parse_ts` has to
    anchor to this year) counts as relative precision: rank 1, replaceable by
    a real stamp later. The classification never changes the number, only how
    much trust it gets.
    """
    s = str(label or "").strip()
    if re.fullmatch(r"\d{9,11}(\.\d+)?", s):
        return True
    try:
        datetime.fromisoformat(s.replace("Z", "+00:00"))
        return True
    except (ValueError, TypeError):
        pass
    return bool(_ABS_DATE_RE.match(s))


def _num_ts(value):
    """A numeric platform stamp -> epoch seconds (0 when it is not one).

    Facebook gives seconds in `created_time` and milliseconds in `timestamp`;
    a value outside the plausible window (or a relative label, which is not a
    number at all) resolves to 0 and falls through to the next candidate.
    """
    if isinstance(value, bool) or value is None:
        return 0.0
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0.0
    if n >= _MS_MIN:
        n /= 1000.0
    if n < _EPOCH_MIN:
        return 0.0
    if n > time.time() + 86400.0:
        return 0.0                        # a sequence number wearing a date
    return float(n)


def _label_ts(label, *, tz=TZ, now=None):
    """A text stamp -> (epoch, source). `parse_ts` is the only parser used."""
    if label is None:
        return 0.0, ""
    text = str(label).strip()
    if not text:
        return 0.0, ""
    try:
        ts = float(parse_ts(text, tz=tz, now=now) or 0)
    except (TypeError, ValueError):
        return 0.0, ""
    if not ts or ts < _EPOCH_MIN or ts > time.time() + 86400.0:
        return 0.0, ""
    return ts, ("platform_absolute" if _abs_label(text) else "platform_relative")


def _declared_source(bag, meta):
    """The engine's own spelling of how a stored number was obtained.

    `sites/facebook.py:read_post_ts` publishes `meta.ts_source` next to
    `meta.ts`, and honouring it is what keeps the `ts_source` bookkeeping true:
    a countdown the engine anchored to the crawl clock stays `platform_relative`
    (rank 1, still replaced by a later absolute sighting) rather than looking
    like a platform stamp. Nothing is invented here — an absent or unknown
    spelling keeps the answer this function has always given for a numeric
    stamp, `platform_absolute`.
    """
    declared = str(bag.get("ts_source") or "") if bag is meta else ""
    return declared if declared in TS_RANK and declared else "platform_absolute"


def resolve_ts(item, url="", *, tz=TZ, now=None):
    """Best available absolute stamp for one engine item.

    Returns `(ts, source, label)`. Never falls back to crawl time: a row with
    no candidate is returned as `(0.0, "", "")` and the caller refuses it.
    `item` is the engine's post dict or one of its comment dicts.
    """
    d = item or {}
    meta = d.get("meta") or {}
    for bag in (meta, d):
        for key in TS_FIELDS:
            raw = bag.get(key)
            if raw is None or raw == "":
                continue
            ts = _num_ts(raw)
            if ts:
                return ts, _declared_source(bag, meta), str(raw)
            label_ts, kind = _label_ts(raw, tz=tz, now=now)
            if label_ts and kind == "platform_absolute":
                return label_ts, "platform_absolute", str(raw)
    for key in URL_TS_KEYS:
        for value in parse_qs(urlparse(url or "").query).get(key, ()):
            ts = _num_ts(value)
            if ts:
                return ts, "url_absolute", f"{key}={value}"
    for key in TS_FIELDS:                       # a bare label the strict pass missed
        ts, kind = _label_ts(d.get(key) or (d.get("meta") or {}).get(key),
                             tz=tz, now=now)
        if ts:
            return ts, kind, str(d.get(key) or (d.get("meta") or {}).get(key))
    return 0.0, "", ""


# ------------------------------------------------------------------- the schema
# Idempotent by design: `apply_schema` runs at the start of every write, and a
# fresh empty DB still gets `runs`, which is how `not_ready` stays distinguish-
# able from "never ran" (an empty runs table is yellow; a missing DB is a
# problem the reader reports as unreadable).
SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS meta (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runs (
        id            INTEGER PRIMARY KEY AUTOINCREMENT,
        started_at    REAL NOT NULL,
        finished_at   REAL NOT NULL DEFAULT 0,
        mode          TEXT NOT NULL DEFAULT '',
        rows_in       INTEGER NOT NULL DEFAULT 0,
        rows_kept     INTEGER NOT NULL DEFAULT 0,
        rows_rejected INTEGER NOT NULL DEFAULT 0,
        reason        TEXT NOT NULL DEFAULT '',
        reason_counts TEXT NOT NULL DEFAULT '{}',
        last_wall     REAL NOT NULL DEFAULT 0,
        identity      TEXT NOT NULL DEFAULT '',
        account_mode  TEXT NOT NULL DEFAULT '',
        collected_by  TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS observations (
        id                 INTEGER PRIMARY KEY AUTOINCREMENT,
        dedup              TEXT NOT NULL UNIQUE,
        kind               TEXT NOT NULL,
        external_id        TEXT NOT NULL DEFAULT '',
        parent_external_id TEXT NOT NULL DEFAULT '',
        url                TEXT NOT NULL DEFAULT '',
        author             TEXT NOT NULL DEFAULT '',
        text               TEXT NOT NULL DEFAULT '',
        text_completeness  TEXT NOT NULL DEFAULT 'excerpt',
        url_verified       INTEGER NOT NULL DEFAULT 0,
        ts                 REAL NOT NULL DEFAULT 0,
        ts_source          TEXT NOT NULL DEFAULT '',
        ts_rank            INTEGER NOT NULL DEFAULT 0,
        time_label         TEXT NOT NULL DEFAULT '',
        collected_at       REAL NOT NULL DEFAULT 0,
        first_collected_at REAL NOT NULL DEFAULT 0,
        container          TEXT NOT NULL DEFAULT '',
        respond_to         TEXT NOT NULL DEFAULT '',
        raw_json           TEXT NOT NULL DEFAULT '{}',
        depth_done         INTEGER NOT NULL DEFAULT 0,
        run_id             INTEGER NOT NULL REFERENCES runs(id),
        first_run_id       INTEGER NOT NULL DEFAULT 0
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS rejected (
        id         INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id     INTEGER NOT NULL REFERENCES runs(id),
        source_id  TEXT NOT NULL DEFAULT '',
        kind       TEXT NOT NULL DEFAULT '',
        reason     TEXT NOT NULL DEFAULT '',
        label      TEXT NOT NULL DEFAULT '',
        url        TEXT NOT NULL DEFAULT '',
        author     TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL DEFAULT 0
    )
    """,
    "CREATE INDEX IF NOT EXISTS observations_kind_ts ON observations(kind, ts)",
    "CREATE INDEX IF NOT EXISTS observations_container_ts ON observations(container, ts)",
    "CREATE INDEX IF NOT EXISTS observations_collected ON observations(collected_at)",
    "CREATE INDEX IF NOT EXISTS observations_parent ON observations(parent_external_id)",
    "CREATE INDEX IF NOT EXISTS observations_run ON observations(run_id)",
    "CREATE INDEX IF NOT EXISTS rejected_run ON rejected(run_id)",
)

#: Written by the upsert. A stored row keeps its own `id`, `first_run_id` and
#: `first_collected_at` (when this container was first seen), and its `ts` /
#: body only move in the direction that is more trustworthy: `ts_rank` and the
#: completeness rank gate the replacement, so a shallower or coarser sighting
#: can never shrink a body or blur a stamp.
_UPSERT = """
    INSERT INTO observations(
        dedup, kind, external_id, parent_external_id, url, author, text,
        text_completeness, url_verified, ts, ts_source, ts_rank, time_label,
        collected_at, first_collected_at, container, respond_to, raw_json,
        depth_done, run_id, first_run_id)
    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    ON CONFLICT(dedup) DO UPDATE SET
        kind               = excluded.kind,
        url                = excluded.url,
        author             = excluded.author,
        text               = CASE WHEN :new_body THEN excluded.text
                                  ELSE observations.text END,
        text_completeness  = CASE WHEN :new_body THEN excluded.text_completeness
                                  ELSE observations.text_completeness END,
        raw_json           = CASE WHEN :new_body THEN excluded.raw_json
                                  ELSE observations.raw_json END,
        url_verified       = MAX(observations.url_verified, excluded.url_verified),
        ts                 = CASE WHEN :new_ts THEN excluded.ts
                                  ELSE observations.ts END,
        ts_source          = CASE WHEN :new_ts THEN excluded.ts_source
                                  ELSE observations.ts_source END,
        ts_rank            = CASE WHEN :new_ts THEN excluded.ts_rank
                                  ELSE observations.ts_rank END,
        time_label         = CASE WHEN :new_ts THEN excluded.time_label
                                  ELSE observations.time_label END,
        collected_at       = excluded.collected_at,
        container          = CASE WHEN excluded.container <> ''
                                  THEN excluded.container
                                  ELSE observations.container END,
        respond_to         = excluded.respond_to,
        parent_external_id = CASE WHEN excluded.parent_external_id <> ''
                                  THEN excluded.parent_external_id
                                  ELSE observations.parent_external_id END,
        depth_done         = MAX(observations.depth_done, excluded.depth_done),
        run_id             = excluded.run_id
"""

_UPSERT_SQL = _UPSERT.replace(":new_body", """
        (CASE excluded.text_completeness WHEN 'full' THEN 2
           WHEN 'excerpt' THEN 1 ELSE 0 END)
      >= (CASE observations.text_completeness WHEN 'full' THEN 2
           WHEN 'excerpt' THEN 1 ELSE 0 END)""").replace(
    ":new_ts", "excluded.ts_rank >= observations.ts_rank")

_OBS_COLUMNS = ("dedup", "kind", "external_id", "parent_external_id", "url",
                "author", "text", "text_completeness", "url_verified", "ts",
                "ts_source", "ts_rank", "time_label", "collected_at",
                "first_collected_at", "container", "respond_to", "raw_json",
                "depth_done", "run_id", "first_run_id")

#: The part `build_rows` produces; the last two columns are the run's own id,
#: which only exists once the `runs` row has been inserted.
_OBS_ROW_FIELDS = _OBS_COLUMNS[:-2]


def apply_schema(conn):
    """Create the scraper's tables. Idempotent — safe on every write."""
    conn.execute("PRAGMA foreign_keys = ON")
    for ddl in SCHEMA:
        conn.execute(ddl)
    return conn


def connect(db_path):
    """Open (creating if needed) the scraper DB read-write.

    Not the core's DB: this file lives one directory deeper, so the two never
    contend for a lock (see the module docstring). WAL plus `busy_timeout`
    keeps a `mode=ro` reader and this writer out of each other's way.
    """
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA synchronous = NORMAL")
    apply_schema(conn)
    return conn


def default_db_path(state_root=None, platform=PLATFORM):
    """`<state>/<platform>/scraper.db` — the reader's file, not `state/<platform>.db`."""
    root = Path(state_root) if state_root else core_paths.discover().state
    return core_paths.platform_state(root, platform) / DB_NAME


def read_meta(db_path):
    """The `meta` table as a dict (read-only connection). Empty when unset."""
    path = Path(db_path)
    if not path.exists():
        return {}
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.Error:
        return {}
    finally:
        conn.close()
    return {str(k): str(v) for k, v in rows}


# ------------------------------------------------------------ engine -> rows
def dedup_key(kind, external_id="", url="", author="", text=""):
    """Uniqueness for one observation: identity first, content only as a fallback.

    Deliberately *not* the core's key (which folds in `text[:120]`): a scrape
    re-run after an edit or a "查看更多" expansion changes the text, and with a
    text-keyed unique index the same post would arrive a second time as new
    work. The engine's ids are stable (a permalink post id, or a hash of
    author+body, and a comment id hashed from its post), so `(kind,
    external_id)` makes re-running the same scrape idempotent. Rows with no
    id at all fall back to url + normalised author + a text hash, which is as
    close as the engine gets to identity when it has none.
    """
    if external_id:
        return f"{kind}|{external_id}"
    return "|".join((kind, url or "", norm_name(author or ""),
                     hashlib.sha1((text or "")[:120].encode("utf-8"))
                     .hexdigest()[:16]))


def fold_posts(source):
    """Engine output -> one post dict per id, deepest sighting wins.

    `source` is a list of `Post` objects (what `collect()` returns), a list of
    dicts, or a `raw.jsonl` path/text. The engine appends one line per depth
    stage, so the same post appears up to three times; `compact()` already
    folds that ledger by keeping the latest line, and this mirrors the rule
    with depth as the criterion (ties go to the later line, same as
    `SiteEngine.__init__` loading the file).
    """
    if isinstance(source, (str, Path)):
        text = Path(source).read_text(encoding="utf-8")
        source = [json.loads(line) for line in text.splitlines() if line.strip()]
    folded: dict[str, dict] = {}
    for index, item in enumerate(source):
        post = asdict(item) if hasattr(item, "__dataclass_fields__") else dict(item)
        key = str(post.get("id") or f"#{index}")
        cur = folded.get(key)
        if cur is None or int(post.get("depth_done") or 0) >= int(cur.get("depth_done") or 0):
            folded[key] = post
    return list(folded.values())


def build_rows(posts, *, collected_at, tz=TZ):
    """Folded posts -> `(rows, rejected)`, applying the contract's refusals.

    Pure and DB-free, so a check can pin the row shape without a SQLite file.
    `rows_in` is whatever this looked at: one candidate per post plus one per
    comment. Refusals: `no_absolute_ts` (§1, checked first, because a wrong
    timestamp costs more than a truncated body), then `shallow_only` (a post
    the engine never entered is depth bookkeeping, not a post row), then
    `empty_text` (nothing observed at all — the core's `add_event` drops such
    a row anyway, so it would be an invisible row).
    """
    rows, rejected = [], []
    for post in fold_posts(posts):
        pid = str(post.get("id") or "")
        comments = post.get("comments") or []
        candidates = [post] + list(comments)
        for item, row in zip(candidates,
                             [post_row(post, tz=tz)] + comment_rows(post, tz=tz)):
            kind = row["kind"]
            ts, source, label = resolve_ts(item, row["url"], tz=tz, now=collected_at)
            depth = int(post.get("depth_done") or 0)
            if not ts:
                rejected.append({"source_id": row["external_id"] or pid,
                                 "kind": kind, "reason": REASON_NO_TS,
                                 "label": str(row["time_label"] or label or ""),
                                 "url": row["url"], "author": row["author"]})
                continue
            if kind == "post" and depth < 1:
                rejected.append({"source_id": row["external_id"] or pid,
                                 "kind": kind, "reason": REASON_SHALLOW,
                                 "label": str(row["time_label"] or ""),
                                 "url": row["url"], "author": row["author"]})
                continue
            text = (row["text"] or "").strip()
            if not text:
                rejected.append({"source_id": row["external_id"] or pid,
                                 "kind": kind, "reason": REASON_EMPTY,
                                 "label": str(row["time_label"] or ""),
                                 "url": row["url"], "author": row["author"]})
                continue
            raw = dict(row["raw"] or {})
            raw["ts_missing"] = False
            raw["ts_source"] = source
            raw["depth_done"] = depth
            if kind == "comment":
                # `parent` is the engine's own field ("" for a top-level
                # comment); the contract wants the actual parent id, and it
                # wants it in `raw` too because `canonical()` has no parent.
                parent = str(item.get("parent") or "") or pid
                raw["parent_external_id"] = parent
                raw["post_external_id"] = pid
            else:
                raw["parent_external_id"] = ""
                raw["post_external_id"] = pid
                # The nested comment copies are separate rows now; keeping
                # them inside the post's raw_json doubles the file for
                # nothing, and a reader that wants them queries `kind`.
                raw["comments"] = []
                raw["comments_count"] = len(comments)
                raw["topics"] = list(post.get("topics") or [])
            # A post row only exists when the engine read the post page, so its
            # body is the full one; `excerpt` stays in the schema for a shape a
            # later engine may emit (a body known to be cut) and for readers
            # that must not treat it as full text.
            completeness = "excerpt" if (kind == "post" and depth < 1) else "full"
            verified = 1 if (row["url"] and depth >= (1 if kind == "post" else 2)) else 0
            rows.append({
                "dedup": dedup_key(kind, row["external_id"], row["url"],
                                   row["author"], text),
                "kind": kind,
                "external_id": row["external_id"],
                "parent_external_id": (raw.get("parent_external_id") or ""),
                "url": row["url"],
                "author": row["author"],
                "text": text,
                "text_completeness": completeness,
                "url_verified": verified,
                "ts": float(ts),
                "ts_source": source,
                "ts_rank": TS_RANK.get(source, 0),
                "time_label": str(row["time_label"] or ""),
                "collected_at": float(collected_at),
                "first_collected_at": float(collected_at),
                "container": row["container"],
                "respond_to": row["respond_to"],
                "raw_json": json.dumps(raw, ensure_ascii=False),
                "depth_done": depth,
            })
    return rows, rejected


def _provenance(plan, mode, identity, collected_by):
    """Resolve what this run was, from the plan when there is one.

    `account_mode.resolve_for` owns the answer; a DB row is only its report.
    With no plan the mode falls back to `account_mode.DEFAULT_MODE` (the same
    default the core and the `facebook mode` verb use — not a second one) and
    `collected_by` to the mode's spelling. `identity` is not guessed: an
    empty `meta.identity` is a `check_meta()` problem, and inventing one here
    would hide it.
    """
    if plan is not None:
        mode = mode or plan.mode
        identity = identity if identity is not None else plan.identity
        if not collected_by:
            collected_by = COLLECTED_BY_OWNER.get(plan.browser_owner)
    mode = (mode or account_mode.DEFAULT_MODE).strip().upper()
    if mode not in account_mode.MODES:
        raise account_mode.ModeError(
            f"db_writer mode must be one of {account_mode.MODES}, got {mode!r}")
    return (mode,
            str(identity or ""),
            collected_by or COLLECTED_BY[mode])


# ------------------------------------------------------------------ the write
def write_db(source, db_path=None, *, plan=None, mode=None, identity=None,
             collected_by=None, cadence_s=None, started_at=None, tz=TZ,
             conn=None):
    """Turn engine output into one run of `scraper.db`. Returns the bookkeeping.

    `source` — `collect()`'s `posts`, a list of post dicts, or a `raw.jsonl`
    path. `plan` — a resolved `AccountPlan` (`account_mode.resolve_for(cfg,
    ...)`); mode, identity and `collected_by` are read from it, so a caller
    that has a config has nothing else to pass. `started_at` — the wall time
    the crawl began (`collect()` knows; a standalone run does not, so it
    defaults to now, and `runs.started_at` is then the write time, which is
    honest because the engine keeps no separate start stamp).

    `collected_at` is the crawl time (`finished_at` of this run) and is never
    copied into `ts`. The whole run lands in one transaction: a reader either
    sees the finished run or does not see it.
    """
    started_at = float(started_at) if started_at else time.time()
    finished_at = time.time()
    collected_at = finished_at
    mode, ident, by = _provenance(plan, mode, identity, collected_by)
    cadence = float(cadence_s if cadence_s else DEFAULT_CADENCE_S)
    owns_conn = conn is None
    target = Path(db_path) if db_path else None
    conn = conn or connect(target or default_db_path())
    if target is None:            # a caller-supplied connection: ask it where it is
        target = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    rows, rejected = build_rows(source, collected_at=collected_at, tz=tz)
    reasons = Counter(r["reason"] for r in rejected)
    try:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "INSERT INTO runs(started_at, finished_at, mode, rows_in, rows_kept,"
            " rows_rejected, reason, reason_counts, last_wall, identity,"
            " account_mode, collected_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (started_at, finished_at, mode, len(rows) + len(rejected), len(rows),
             len(rejected), (reasons.most_common(1)[0][0] if reasons else ""),
             json.dumps(dict(reasons), ensure_ascii=False, sort_keys=True),
             finished_at, ident, mode, by))
        run_id = int(cur.lastrowid)
        for row in rows:
            conn.execute(_UPSERT_SQL,
                         tuple(row[c] for c in _OBS_ROW_FIELDS) + (run_id, run_id))
        for row in rejected:
            conn.execute(
                "INSERT INTO rejected(run_id, source_id, kind, reason, label,"
                " url, author, created_at) VALUES(?,?,?,?,?,?,?,?)",
                (run_id, row["source_id"], row["kind"], row["reason"],
                 row["label"], row["url"], row["author"], finished_at))
        for key, value in meta_values(mode=mode, identity=ident, collected_by=by,
                                      cadence_s=cadence, run_id=run_id,
                                      finished_at=finished_at).items():
            conn.execute("INSERT INTO meta(key, value) VALUES(?,?)"
                         " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, value))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    finally:
        if owns_conn:
            conn.close()
    total = len(rows) + len(rejected)
    return {
        "db_path": str(target),
        "run_id": run_id,
        "schema_version": SCHEMA_VERSION,
        "scraper_version": SCRAPER_VERSION,
        "mode": mode,
        "identity": ident,
        "collected_by": by,
        "cadence_s": cadence,
        "started_at": started_at,
        "finished_at": finished_at,
        "rows_in": total,
        "rows_kept": len(rows),
        "rows_rejected": len(rejected),
        "refusal_rate": (round(len(rejected) / total, 4) if total else 0.0),
        "reason": (reasons.most_common(1)[0][0] if reasons else ""),
        "reason_counts": dict(reasons),
        "kept_kinds": dict(Counter(r["kind"] for r in rows)),
    }


def meta_values(*, mode, identity, collected_by, cadence_s, run_id, finished_at):
    """The `meta` table this run publishes (contract v1, §2 and §5)."""
    return {
        "schema_version": str(SCHEMA_VERSION),
        "scraper_version": SCRAPER_VERSION,
        "platform": PLATFORM,
        "account_mode": mode,
        "identity": identity,
        "collected_by": collected_by,
        "cadence_s": f"{float(cadence_s):.6f}",
        "last_wall": f"{float(finished_at):.6f}",
        "last_run_id": str(int(run_id)),
    }


# ------------------------------------------------------- standalone (mode A)
def load_source(path):
    """`raw.jsonl` (or a JSON list file) -> post dicts."""
    path = Path(path)
    text = path.read_text(encoding="utf-8")
    stripped = text.lstrip()
    if stripped.startswith("["):
        return json.loads(text)
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def main(argv=None):
    """`python -m ...scraper.db_writer <raw.jsonl> --db <path>` — the mode A half.

    A standalone run has no core config to ask, so the mode defaults to
    `account_mode.DEFAULT_MODE` (A) and `--identity` is what makes
    `meta.identity` verifiable; leaving it out publishes an empty identity,
    which `check_meta()` reports as a missing-field problem rather than a
    match. `--state-root` computes the default DB path, so a cron job needs
    only one argument.
    """
    ap = argparse.ArgumentParser(
        prog="db_writer", description="Write the scraper's contract-v1 scraper.db "
                                      "from one engine raw.jsonl.")
    ap.add_argument("raw", help="the engine's raw.jsonl (or a JSON list of posts)")
    ap.add_argument("--db", default=None,
                    help=f"target file (default <state>/{PLATFORM}/{DB_NAME})")
    ap.add_argument("--state-root", default=None,
                    help="state root for the default --db path")
    ap.add_argument("--mode", choices=account_mode.MODES, default=None,
                    help="account mode that ran (default: account_mode.DEFAULT_MODE)")
    ap.add_argument("--identity", default="",
                    help="the account identity that ran (published verbatim)")
    ap.add_argument("--collected-by", default=None,
                    help="who ran the browser; default follows the mode")
    ap.add_argument("--cadence-s", type=float, default=None,
                    help=f"the scraper's own refresh promise (default {DEFAULT_CADENCE_S:g}s)")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    a = ap.parse_args(argv)
    summary = write_db(load_source(a.raw),
                       a.db or default_db_path(a.state_root),
                       mode=a.mode, identity=a.identity,
                       collected_by=a.collected_by, cadence_s=a.cadence_s)
    if a.json:
        print(json.dumps(summary, ensure_ascii=False, sort_keys=True))
    else:
        print(f"{summary['db_path']}: run {summary['run_id']} mode {summary['mode']} "
              f"({summary['collected_by']}) rows_in {summary['rows_in']} "
              f"kept {summary['rows_kept']} rejected {summary['rows_rejected']} "
              f"{summary['reason_counts']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
