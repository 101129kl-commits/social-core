"""Shared Graph plumbing for the facebook read and write providers.

`read/api.py` and `write/api.py` both build on this: one token, one error
translation, one paging helper. Splitting the two providers must not split the
meaning of a Graph error — two ladders drift, and the half that forgets a
class raises a bare traceback in a round that was supposed to survive it.
"""

import os
import re

from soc.core.providers.base import (ProviderError, ReadBudgetExhausted,
                                     ReadUnavailable)
from soc.core.util import parse_ts, trunc
from .client import GraphAPI, GraphError
from .errors import classify
from .usage import cooldown_from_headers

FEED_FIELDS = "id,message,created_time,permalink_url,from{id,name,link}"
COMMENT_FIELDS = "id,message,created_time,from{id,name,link},permalink_url"
PROFILE_FIELDS = "id,name,link,bio,about,category,username,followers_count"
# codes that mean "your request volume is the problem": stop reading today
_RATE_CODES = (4, 17, 32, 613)


def _ref(target):
    """Graph object reference for a Target: prefer the id, else the last
    meaningful URL segment (a vanity username or numeric Page id). Graph
    wants ids; a URL is best effort, and a miss surfaces as needs_human
    rather than posting onto the wrong object."""
    if target.external_id:
        return target.external_id
    url = str(target.url or "").split("?")[0].rstrip("/")
    segs = [s for s in url.split("/") if s and "." not in s and ":" not in s]
    sections = {"posts", "photos", "videos", "stories", "pages", "groups",
                "share", "p", "feed", "notes", "events"}
    for seg in reversed(segs):
        if seg.lower() in sections:
            continue
        if re.fullmatch(r"[0-9]{6,}|[A-Za-z0-9.__-]{3,}", seg):
            return seg
    return ""


class _ApiBase:
    name = "api"

    def __init__(self, ctx):
        self.ctx = ctx
        opts = dict(ctx.opts or {})
        secrets = dict(ctx.secrets or {})
        self.token = secrets.get("token") or os.environ.get(
            "FB_GRAPH_TOKEN") or os.environ.get("FB_PAGE_TOKEN") or ""
        if not self.token:
            raise ProviderError(
                "api provider needs a token: set FB_GRAPH_TOKEN (or "
                "FB_PAGE_TOKEN), or point [read]/[write] at another "
                "provider — a missing token must never silently degrade")
        self.app_id = str(secrets.get("app_id") or opts.get("app_id") or "")
        self.app_secret = secrets.get("app_secret") or os.environ.get(
            "FB_GRAPH_APP_SECRET") or ""
        self.version = str(opts.get("version") or "v23.0")
        self.target = str(opts.get("target") or "")
        self.dry_run = bool(opts.get("dry_run"))
        self.api = GraphAPI(self.token, app_id=self.app_id or None,
                            app_secret=self.app_secret or None,
                            version=self.version, dry_run=self.dry_run)

    def close(self):
        pass

    def _fail(self, err, what):
        """Graph error -> core control-flow. Rate limits stop the round
        (they are volume signals, not transient); everything else is a
        per-fetch failure the scout records and moves on from."""
        dec = classify(err)
        code = getattr(err, "code", 0) or 0
        if code in _RATE_CODES or 80000 <= code <= 80999:
            wait = cooldown_from_headers(getattr(err, "headers", {}),
                                         dec.cooldown_s) or dec.cooldown_s
            raise ReadBudgetExhausted(
                f"{what}: rate limited ({code}); back off {wait}s and stop "
                f"reading today") from err
        raise ReadUnavailable(f"{what}: [{code}/{getattr(err, 'subcode', '')}] "
                              f"{trunc(dec.message, 160)}") from err

    def _paging(self, body):
        cursors = ((body or {}).get("paging") or {}).get("cursors") or {}
        data = [dict(r) for r in (body or {}).get("data") or []]
        return data, (cursors.get("after") or "")


def _iso(s):
    try:
        return parse_ts(s or "")
    except (TypeError, ValueError):
        return 0.0
