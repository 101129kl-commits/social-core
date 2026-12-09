"""Facebook processing: scraper rows -> the core's canonical read rows.

The scraper (`facebook.read.scraper`) emits its own `Post` shape, which grew up
as a tree printer: `group_id`, `content`, `comments[]`, `meta`. The core speaks
one flat row per thing observed (`canonical()`), with an absolute `ts` in
platform time. This module is the single place the two meet, so a change to
either shape cannot quietly reach the other.

What this layer will *not* do is invent a timestamp. The scraper reads relative
labels ("2 小時前") and often no label at all; a row whose time cannot be
resolved keeps `ts = 0` and carries `raw["ts_missing"] = True`, and the DB
contract refuses it later rather than letting it look fresh. That is the same
rule the Phase 0 spike arrived at: `ts = 0` never expires, so a missing time is
a data defect to report, not a zero to store. When the engine *did* resolve a
stamp it publishes it in `post.meta` (`ts`, `ts_source`, `time_label`, from
`sites/facebook.py:read_post_ts`); this layer passes that through and never
re-derives it, so the crawl clock cannot sneak in as a second answer.
"""

from __future__ import annotations

from dataclasses import asdict

from soc.core.providers.base import canonical
from soc.core.providers.rowmap import to_canonical_many
from soc.core.util import parse_ts

from ..containers import container_key


def _dict(post):
    return post if isinstance(post, dict) else asdict(post)


def _ts(*labels):
    """First label that parses to an absolute epoch; 0.0 when none does."""
    for label in labels:
        if not label:
            continue
        try:
            value = parse_ts(str(label))
        except (TypeError, ValueError):
            continue
        if value:
            return float(value)
    return 0.0


def _container(post):
    gid = str(post.get("group_id") or "")
    if gid:
        return container_key(f"https://www.facebook.com/groups/{gid}/")
    if post.get("group_name"):
        return container_key(str(post["group_name"]))
    return ""


def post_row(post, *, tz="Asia/Taipei", topic=""):
    """One canonical `post` row (the deep body when the scraper entered it)."""
    d = _dict(post)
    meta = d.get("meta") or {}
    ts = float(meta.get("ts") or 0) or _ts(meta.get("time"), meta.get("created_time"))
    raw = dict(d)
    if not ts:
        raw["ts_missing"] = True
    if meta.get("ts_source"):
        # Additive: the engine says where the number came from (an absolute
        # stamp it read, or a countdown anchored to the crawl clock). Carrying
        # the declaration means a reader can tell the two apart; `db_writer`
        # books the same fact in its own `ts_source` column.
        raw["ts_source"] = str(meta.get("ts_source") or "")
    return canonical(
        kind="post",
        author=d.get("author") or "",
        text=d.get("content") or d.get("text") or "",
        url=d.get("url") or "",
        external_id=d.get("id") or "",
        container=_container(d),
        ts=ts,
        time_label=str(meta.get("time_label") or meta.get("time") or ""),
        respond_to="post",
        raw=raw,
    )


def comment_rows(post, *, tz="Asia/Taipei"):
    """Flat `comment` rows, one per comment, parent kept in `marker`."""
    d = _dict(post)
    out = []
    for c in d.get("comments") or []:
        ts = _ts(c.get("ts"), c.get("time"))
        raw = dict(c)
        if not ts:
            raw["ts_missing"] = True
        out.append(canonical(
            kind="comment",
            author=c.get("author") or "",
            text=c.get("text") or "",
            url=c.get("url") or d.get("url") or "",
            external_id=c.get("id") or "",
            container=_container(d),
            ts=ts,
            time_label=str(c.get("time") or ""),
            marker=c.get("parent") or "",
            respond_to="comment",
            raw=raw,
        ))
    return out


def rows_for(posts, *, tz="Asia/Taipei"):
    """Post rows and their comment rows, in a stable order."""
    out = []
    for post in posts:
        out.append(post_row(post, tz=tz))
        out.extend(comment_rows(post, tz=tz))
    return out


def normalize(row, *, kind=None, tz="Asia/Taipei"):
    """A provider row (dict) in the canonical shape.

    Browser/API rows already carry `time`/`time_label` spellings the generic
    mapper understands; this is the door `process` exposes to the rest of the
    system, so callers never import `rowmap` directly for this platform.
    """
    return to_canonical_many([row], kind=kind, tz=tz)[0]
