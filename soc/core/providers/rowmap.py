"""Row mapping: whatever a source hands over -> the canonical row.

fb-tools mapped rows inside the scout (map_post_row / map_comment_row /
map_reply_row knew each route's JSONL quirks). Here the mapping is one
documented function the providers themselves use, so the core only ever
sees soc.core.providers.base.canonical() rows and a new provider can reuse it
instead of rewriting heuristics.

M0.2 ③ moved the vocabulary out of here too: which container a row belongs to,
and where a URL keeps its ids, are the bound platform pack's answers
(`soc/core/packs.py`), not constants this file can hardcode. A PTT row would
otherwise have been filed as `page/board` while the engine still owned the
grammar.

Tolerated legacy keys (they are what Playwright card extraction and most
scrapers produce): time / raw_text / container_url / post_url /
permalink_url / from / message / name / bio.
"""

from .. import packs
from ..util import parse_ts
from .base import canonical


def _pick(row, *keys, default=""):
    for k in keys:
        v = row.get(k)
        if isinstance(v, dict):
            continue
        if v not in (None, ""):
            return str(v)
    return default


def _person_url(row):
    frm = row.get("from")
    if isinstance(frm, dict):
        return _pick(frm, "link", "url") or _pick(row, "author_url")
    return _pick(row, "person_url", "author_url", "link")


def to_canonical(row, kind=None, purpose="", tz="Asia/Taipei", now=None,
                 pack=None):
    """One row in, one canonical row out (never None; the caller drops
    empties). kind defaults to the row's own kind, then to the purpose.

    `pack` is the platform whose container grammar this row is read with; it
    defaults to the pack this process is bound to. Providers that know their own
    platform pass it in, which is what keeps a fake-platform row from being
    interpreted with Facebook's prefixes by accident.
    """
    r = dict(row or {})
    pk = pack or packs.active()
    permalink_ids = getattr(pk, "permalink_ids", None)
    kind = kind or _pick(r, "kind") or {
        "comments": "comment", "replies": "notification",
        "profile": "person"}.get(purpose, "post")
    url = _pick(r, "url", "permalink_url", "href", "link", "post_url",
                "permalink")
    container_hint = _pick(r, "container", "container_url", "post_url",
                           "group_url", "page_url") or url
    ext = _pick(r, "external_id", "id", "comment_id", "object_id",
                "legacy_id")
    post_part, comment_part = permalink_ids(url) if permalink_ids \
        else ("", "")
    post_part, comment_part = str(post_part or ""), str(comment_part or "")
    if kind in ("comment", "reply_to_self") and not ext:
        ext = comment_part or post_part
    elif not ext:
        ext = post_part
    time_label = _pick(r, "time_label", "time", "created_time", "when",
                       "timestamp")
    # A row that already carries an epoch (a canonical row, an API row, a
    # vendor file) keeps it; only a *label* ("5 分鐘前") needs parsing. Without
    # this, re-reading an already-normalized row would silently date it to
    # 1970 and the reply window would expire every event.
    ts_given = 0.0
    for key in ("ts", "epoch", "time_epoch", "timestamp_epoch"):
        val = r.get(key)
        if isinstance(val, (int, float)) or str(val).strip().isdigit():
            ts_given = float(val)
            break
    raw = r.get("raw") if isinstance(r.get("raw"), dict) else r
    text = _pick(r, "text", "message", "body", "excerpt")
    if kind == "person":
        text = _pick(r, "bio", "about", "raw_head", "text")
    return canonical(
        kind=kind, author=_pick(r, "author", "name", "from_name", "actor"),
        text=text, url=url, external_id=ext,
        container=_pick(r, "container_key") or
        str(pk.container_key(container_hint) or ""),
        person_url=_person_url(r),
        ts=ts_given or parse_ts(time_label, tz=tz, now=now),
        time_label=time_label, marker=_pick(r, "marker"),
        respond_to=_pick(r, "respond_to") or (
            "comment" if kind in ("comment", "reply_to_self") else
            "post" if kind == "post" else ""),
        raw={k: v for k, v in raw.items() if isinstance(v, (str, int, float,
                                                            bool, list))}
        if raw else {})


def to_canonical_many(rows, **kw):
    out = []
    for row in rows or []:
        c = to_canonical(row, **kw)
        if c.get("text") or c.get("url") or c.get("external_id"):
            out.append(c)
    return out
