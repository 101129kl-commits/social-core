"""Durable, tagged notes a deployment keeps between rounds.

`briefing` is background that expires; this is the other half - what the
operator or the agent decided is worth keeping. One row is one claim: a
`topic` (what it is about), a `tag` (what kind it is), a title, an optional
longer summary, where it came from, and when it was seen.

Nothing here touches the network or sends anything. Two rules keep the store
from growing without bound, and both are visible in `compact` instead of
happening silently:

* a non-empty URL is unique: the same page seen twice updates `last_seen_at`
  (and fills a summary if the first sighting had none) rather than adding a
  second row;
* a row can be `superseded_by` a newer one with the same tag and the same
  normalised title. Superseded rows are hidden from `list` by default and can
  be forgotten once the history is no longer useful.

The point of the tags is that a later reader (a prompt, a dashboard, a
person) can ask a narrow question - "what do we know about this group",
"which rows are about pricing" - without reading the whole store.
"""

import re
import time

_TITLE_NOISE = re.compile(r"[\W_]+", re.UNICODE)


def _now(value=None):
    return float(value) if value is not None else time.time()


def norm_title(title):
    """The comparison key for "the same claim": case and punctuation gone."""
    return _TITLE_NOISE.sub("", str(title or "").lower())


def _row(r):
    return dict(r) if r is not None else None


def add(st, *, title="", summary="", url="", tag="", topic="", source="",
        query="", confidence=0.0, now=None):
    """Add one note, or update the row that already owns this URL.

    Returns `{"id": ..., "updated": bool}`. A row needs a title or a URL; an
    empty note would be a row nobody can ever find again.
    """
    now = _now(now)
    title = str(title or "").strip()
    url = str(url or "").strip()
    if not title and not url:
        raise ValueError("a knowledge row needs a title or a url")
    if url:
        hit = st.db.execute("SELECT id, summary FROM knowledge WHERE url=?",
                            (url,)).fetchone()
        if hit:
            # The same page is one claim. A later sighting may know more
            # (the summary), never less: an empty new one keeps the old text.
            st.db.execute(
                "UPDATE knowledge SET last_seen_at=?,"
                " summary=CASE WHEN summary='' THEN ? ELSE summary END,"
                " confidence=MAX(confidence, ?) WHERE id=?",
                (now, str(summary or ""), float(confidence or 0), hit["id"]))
            st.db.commit()
            return {"id": int(hit["id"]), "updated": True}
    cur = st.db.execute(
        "INSERT INTO knowledge(topic, tag, title, summary, url, source,"
        " query, confidence, first_seen_at, last_seen_at)"
        " VALUES(?,?,?,?,?,?,?,?,?,?)",
        (str(topic or ""), str(tag or ""), title, str(summary or ""), url,
         str(source or ""), str(query or ""), float(confidence or 0), now, now))
    st.db.commit()
    return {"id": int(cur.lastrowid), "updated": False}


def rows(st, *, tag="", topic="", include_superseded=False, limit=100):
    """The notes, newest first, optionally narrowed by tag or topic."""
    sql = "SELECT * FROM knowledge WHERE 1=1"
    args = []
    if tag:
        sql += " AND tag=?"
        args.append(str(tag))
    if topic:
        sql += " AND topic=?"
        args.append(str(topic))
    if not include_superseded:
        sql += " AND superseded_by IS NULL"
    sql += " ORDER BY last_seen_at DESC, id DESC LIMIT ?"
    args.append(int(limit))
    return [dict(r) for r in st.db.execute(sql, args).fetchall()]


def get(st, kid):
    return _row(st.db.execute("SELECT * FROM knowledge WHERE id=?",
                              (int(kid),)).fetchone())


def set_tag(st, kid, tag):
    """Re-tag one row. Returns True when a row changed."""
    cur = st.db.execute("UPDATE knowledge SET tag=? WHERE id=?",
                        (str(tag or ""), int(kid)))
    st.db.commit()
    return bool(cur.rowcount)


def forget(st, *, kid=0, tag="", older_than_days=0, now=None):
    """Delete rows by id, by tag, or by age - never by accident.

    A call with no selector is refused: `forget` with every argument defaulted
    would empty the store, and that is a decision, not a default.
    """
    clauses, args = [], []
    if kid:
        clauses.append("id=?")
        args.append(int(kid))
    if tag:
        clauses.append("tag=?")
        args.append(str(tag))
    if older_than_days:
        clauses.append("last_seen_at < ?")
        args.append(_now(now) - float(older_than_days) * 86400)
    if not clauses:
        raise ValueError("forget needs an id, a --tag or --older-than-days")
    cur = st.db.execute("DELETE FROM knowledge WHERE " + " AND ".join(clauses),
                        args)
    st.db.commit()
    return int(cur.rowcount or 0)


def compact(st, *, dry_run=False, older_than_days=0, now=None):
    """Merge same-claim rows and (optionally) drop old superseded ones.

    Merging picks the newest row of each (tag, normalised title) group as the
    survivor and points the rest at it. Nothing is deleted unless
    `older_than_days` says how long the superseded history is worth keeping.
    """
    now = _now(now)
    out = {"merged": 0, "pruned": 0, "groups": 0}
    groups = {}
    for r in st.db.execute(
            "SELECT id, tag, title FROM knowledge WHERE superseded_by IS NULL"
            " ORDER BY last_seen_at DESC, id DESC").fetchall():
        key = (r["tag"], norm_title(r["title"]))
        if not key[1]:
            continue                    # no title: nothing to merge on
        groups.setdefault(key, []).append(int(r["id"]))
    for ids in groups.values():
        if len(ids) < 2:
            continue
        out["groups"] += 1
        keep = ids[0]
        for old in ids[1:]:
            if not dry_run:
                st.db.execute("UPDATE knowledge SET superseded_by=? WHERE id=?",
                              (keep, old))
            out["merged"] += 1
    if older_than_days:
        cutoff = now - float(older_than_days) * 86400
        n = int(st.db.execute(
            "SELECT COUNT(*) FROM knowledge WHERE superseded_by IS NOT NULL"
            " AND last_seen_at < ?", (cutoff,)).fetchone()[0])
        out["pruned"] = n
        if n and not dry_run:
            st.db.execute(
                "DELETE FROM knowledge WHERE superseded_by IS NOT NULL"
                " AND last_seen_at < ?", (cutoff,))
    if not dry_run:
        st.db.commit()
    return out
