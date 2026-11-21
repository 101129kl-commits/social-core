"""Graph API provider (official, sanctioned track) — read and write.

Read side: /{page}/posts, /{object}/comments, /me/feed. The honest
limitation, unchanged from fb-tools: Graph shows you *your own* activity,
not "who replied to me inside a stranger's thread" — that asymmetry is why
the browser is the default read provider and why [read] bindings are
per-purpose instead of one global switch.

Write side: comment / reply / page_post / react. Rate-limit and abuse
codes become identity cooldowns or needs_human through
soc.platforms.facebook.providers.api.errors.classify, i.e. the tool stops calling while
limited (Meta's own guidance) instead of pushing.

Secrets come from the environment only. Default env names are
FB_GRAPH_TOKEN / FB_GRAPH_APP_SECRET; override per identity with
    [providers.api]
    target = "1234567890"                 # default Page id
    secret_env = {token = "FB_PAGE_TOKEN", app_secret = "FB_APP_SECRET"}
"""

import os
import re
import time

from soc.core.providers.base import (Blocked, NeedsHuman, Permanent, ProviderError,
                    ReadBudgetExhausted, ReadUnavailable, RetryLater,
                    SendResult, Target, WriteUnsupported, canonical)
from .client import GraphAPI, GraphError
from .errors import classify
from .usage import cooldown_from_headers
from soc.core.util import parse_ts, trunc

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


class ApiReader(_ApiBase):
    def capabilities(self):
        return {"feed", "comments", "replies", "profile"}

    def read_feed(self, target, limit=20, cursor=None):
        node = (target.external_id if target and target.external_id else
                self.target or "me")
        try:
            body = self.api.posts(node, FEED_FIELDS, limit, cursor)
        except GraphError as e:
            self._fail(e, "read.feed")
            return [], ""
        data, after = self._paging(body)
        return [self._post_row(r, target) for r in data], after

    def _post_row(self, r, target):
        frm = r.get("from") or {}
        return canonical(
            kind="post", author=frm.get("name") or "",
            person_url=frm.get("link") or "", text=r.get("message") or "",
            url=r.get("permalink_url") or "",
            external_id=r.get("id") or "",
            container=(target.container if target else "") or
            _ref(target or Target()),
            ts=_iso(r.get("created_time")), time_label=r.get(
                "created_time") or "", respond_to="post", raw=r)

    def read_comments(self, target, limit=40):
        node = target.external_id or _ref(target)
        if not node:
            raise ReadUnavailable(
                "read.comments needs the Graph object id (an api row always "
                "carries external_id; browser rows may not)")
        try:
            body = self.api.comments(node, COMMENT_FIELDS, limit)
        except GraphError as e:
            self._fail(e, "read.comments")
            return []
        data, _after = self._paging(body)
        out = []
        for r in data:
            if not r.get("id"):
                continue
            frm = r.get("from") or {}
            out.append(canonical(
                kind="comment", author=frm.get("name") or "",
                person_url=frm.get("link") or "",
                text=r.get("message") or "",
                url=r.get("permalink_url") or target.url or "",
                external_id=r.get("id"),
                container=target.container or "",
                ts=_iso(r.get("created_time")),
                time_label=r.get("created_time") or "",
                respond_to="comment", raw=r))
        return out

    def read_replies(self, limit=25):
        """Own activity (me/feed): Graph has no 'replies to me' collection.
        A browser read of the notifications page is the faithful source, and
        the config says so per purpose."""
        try:
            body = self.api.my_feed(FEED_FIELDS, limit, after=None,
                                    filter="all")
        except GraphError as e:
            self._fail(e, "read.replies")
            return []
        data, after = self._paging(body)
        rows = []
        for r in data:
            frm = r.get("from") or {}
            rows.append(canonical(
                kind="notification", author=frm.get("name") or "",
                person_url=frm.get("link") or "",
                text=r.get("message") or "",
                url=r.get("permalink_url") or "",
                external_id=r.get("id") or "",
                ts=_iso(r.get("created_time")),
                time_label=r.get("created_time") or "",
                respond_to="self", raw=r))
        return rows

    def read_profile(self, target):
        node = target.external_id or _ref(target)
        if not node:
            raise ReadUnavailable("read.profile needs an id or vanity name")
        try:
            body, _h = self.api.get(node, {"fields": PROFILE_FIELDS})
        except GraphError as e:
            self._fail(e, "read.profile")
            return []
        body = body if isinstance(body, dict) else {}
        return [canonical(
            kind="person", author=body.get("name") or target.name or "",
            url=body.get("link") or target.url or "",
            person_url=body.get("link") or target.url or "",
            external_id=body.get("id") or node,
            text=body.get("bio") or body.get("about") or "",
            raw=body)]


class ApiWriter(_ApiBase):
    def capabilities(self):
        return {"page_comment", "reply_comment", "page_post", "react",
                "group_comment"}

    def send(self, action):
        kind = action.kind
        text = action.text
        t = action.target or Target()
        node = t.external_id or _ref(t)
        if kind == "group_post":
            raise WriteUnsupported(
                "api writer cannot open a group post composer (that is a "
                "browser-only action; bind write.post = browser)")
        if not node and kind != "page_post":
            raise NeedsHuman(
                f"api writer needs a Graph id for {kind}; this event carries "
                f"only a URL (read it with the api provider, or bind "
                f"write.{kind} = browser)")
        try:
            if kind == "page_comment" or kind == "group_comment":
                body = self.api.comment(node, text)
            elif kind == "reply_comment":
                body = self.api.reply_comment(node, text)
            elif kind == "page_post":
                body = self.api.post_feed(node or self.target or "me", text)
            elif kind == "react":
                body = self.api.react(node, action.reaction or "LIKE")
            else:
                raise WriteUnsupported(f"api writer cannot send {kind!r}")
        except GraphError as e:
            raise self._raise_write(e, kind) from e
        except (RetryLater, Blocked, NeedsHuman, Permanent):
            raise
        except Exception as e:                      # network/transport
            raise RetryLater(300, f"api transport error: "
                                  f"{type(e).__name__}: {trunc(str(e), 120)}"
                         ) from e
        ref = ""
        if isinstance(body, dict):
            ref = body.get("id") or ""
            if body.get("dry_run"):
                return SendResult(status="ok", ref="dry-run",
                                  note=str(body.get("url") or ""))
        return SendResult(status="ok", ref=ref)

    def _raise_write(self, err, kind):
        dec = classify(err)
        code = getattr(err, "code", 0) or 0
        msg = f"[{code}/{getattr(err, 'subcode', '')}] {trunc(dec.message, 160)}"
        if code in _RATE_CODES or 80000 <= code <= 80999:
            wait = cooldown_from_headers(getattr(err, "headers", {}),
                                         dec.cooldown_s) or dec.cooldown_s
            raise Blocked(time.time() + wait,
                          f"{msg} — stop calling, cool down "
                          f"{wait}s") from err
        if dec.action == "retry_backoff":
            raise RetryLater(dec.cooldown_s or 300, msg) from err
        if dec.action == "permanent":
            raise Permanent(msg) from err
        raise NeedsHuman(msg + (" (rewrite the text and retry)"
                                if dec.rewrite else "")) from err


def _iso(s):
    try:
        return parse_ts(s or "")
    except (TypeError, ValueError):
        return 0.0
