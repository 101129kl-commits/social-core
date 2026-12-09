"""Facebook write side: comment, reply, group post.

Separated from the read side on purpose: this module can only send. It shares
the browser mechanics (`_Browser`, selectors, the persistent profile and the
session registry) with `facebook.read`, and owns the human-input actions.
"""

from soc.core.providers.base import (NeedsHuman, SendResult,
                                     WriteUnsupported)
from ..browser import _Browser
from .actions import group_post, page_comment, reply_to_comment

CAP_WRITE = {"page_comment", "group_comment", "reply_comment", "group_post"}
KIND_ACTION = {"page_comment": page_comment, "group_comment": page_comment,
               "reply_comment": reply_to_comment, "group_post": group_post}


class BrowserWriter(_Browser):
    """Write-only browser provider (comment / reply / group post)."""

    role = "write"

    def capabilities(self):
        return set(CAP_WRITE)

    def send(self, action):
        mod = KIND_ACTION.get(action.kind)
        if mod is None:
            raise WriteUnsupported(
                f"browser writer cannot send {action.kind!r} "
                f"(capabilities: {', '.join(sorted(CAP_WRITE))})")
        if not action.target or not action.target.url:
            raise NeedsHuman(f"{action.kind} needs a target URL")
        payload = {"url": action.target.url, "text": action.text,
                   "reply_marker": action.target.marker}

        def go():
            page = self._page()
            self._body_cache = ""
            result = mod.run(page, payload, self.sel, self._rng)
            self._guard_after_nav(page)
            self._body_cache = ""
            return result
        result = self._call(go, f"send.{action.kind}",
                            timeout_action="raise_human")
        if result == "unverified":
            # research: text sent but not visible = check by hand before
            # retrying, or a retry becomes a double post
            raise NeedsHuman(
                f"{action.kind}: typed but not visible in the DOM — open "
                f"the profile and check before retrying (a blind retry "
                f"duplicates the post)")
        return SendResult(status=result or "ok", ref=action.target.url,
                          note="verified in DOM")
