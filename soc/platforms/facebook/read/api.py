"""Facebook Graph API read side: feed, comments, replies, profile.

Read-only by construction. The token, error translation and paging live in
`facebook.api.base`; the write half is `facebook.write.api`.
"""

from soc.core.providers.base import ReadUnavailable, Target, canonical
from ..api.base import (COMMENT_FIELDS, FEED_FIELDS, PROFILE_FIELDS,
                        _ApiBase, _iso, _ref)
from ..api.client import GraphError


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
