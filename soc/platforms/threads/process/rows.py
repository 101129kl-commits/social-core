"""Threads processing: DOM rows -> the core's canonical read rows.

The reader hands back plain dicts (one per 串文, with its replies under
``replies``). The core speaks one flat row per thing observed
(``canonical()``), with an absolute ``ts`` and a container key from *this*
pack's grammar. This module is the only place the two shapes meet.

The rule inherited from the Facebook side applies here too: a missing time is
not invented. A row whose label cannot be resolved keeps ``ts = 0`` and carries
``raw["ts_missing"] = True``; the DB contract refuses it later instead of
letting it look fresh forever.
"""

from __future__ import annotations

from soc.core.providers.base import canonical
from soc.core.providers.rowmap import to_canonical_many
from soc.core.util import parse_ts

from .. import container_key


def _ts(*labels):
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


def _container(raw):
    url = str(raw.get("url") or "")
    if url:
        return container_key(url)
    handle = str(raw.get("author") or "").lstrip("@")
    return container_key(f"@{handle}") if handle else ""


def post_row(raw, *, tz="Asia/Taipei"):
    """One canonical ``post`` row for a Threads 串文."""
    raw = dict(raw or {})
    ts = float(raw.get("ts") or 0) or _ts(raw.get("time"),
                                          raw.get("created_at"))
    out = dict(raw)
    if not ts:
        out["ts_missing"] = True
    return canonical(
        kind="post",
        author=str(raw.get("author") or ""),
        text=str(raw.get("text") or ""),
        url=str(raw.get("url") or ""),
        external_id=str(raw.get("id") or ""),
        container=_container(raw),
        person_url=str(raw.get("person_url") or ""),
        ts=ts,
        time_label=str(raw.get("time") or ""),
        respond_to="post",
        raw=out,
    )


def comment_rows(post, *, tz="Asia/Taipei"):
    """Flat ``comment`` rows, one per reply, parent kept in ``marker``."""
    post = dict(post or {})
    parent_url = str(post.get("url") or "")
    out = []
    for reply in post.get("replies") or []:
        reply = dict(reply or {})
        ts = float(reply.get("ts") or 0) or _ts(reply.get("time"),
                                                reply.get("created_at"))
        raw = dict(reply)
        if not ts:
            raw["ts_missing"] = True
        out.append(canonical(
            kind="comment",
            author=str(reply.get("author") or ""),
            text=str(reply.get("text") or ""),
            url=str(reply.get("url") or parent_url),
            external_id=str(reply.get("id") or ""),
            container=_container(post),
            person_url=str(reply.get("person_url") or ""),
            ts=ts,
            time_label=str(reply.get("time") or ""),
            marker=str(reply.get("parent") or post.get("id") or ""),
            respond_to="comment",
            raw=raw,
        ))
    return out


def rows_for(posts, *, tz="Asia/Taipei"):
    out = []
    for post in posts:
        out.append(post_row(post, tz=tz))
        out.extend(comment_rows(post, tz=tz))
    return out


def normalize(row, *, kind=None, tz="Asia/Taipei"):
    """A provider row in canonical shape, through the generic mapper.

    ``pack`` is passed explicitly: the process-wide active pack may be another
    platform in a test process, and a Threads row must be read with Threads'
    grammar whatever else happens to be bound.
    """
    from soc.core import packs
    return to_canonical_many([row], kind=kind, tz=tz,
                             pack=packs.resolve("threads"))[0]
