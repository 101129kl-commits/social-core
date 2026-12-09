"""Facebook Graph API write side: comment, reply, page post, react.

Write-only by construction. It shares the token and the error vocabulary with
`facebook.read.api` through `facebook.api.base`, so the same Graph code means
the same thing on both sides.
"""

import time

from soc.core.providers.base import (Blocked, NeedsHuman, Permanent,
                                     RetryLater, SendResult, Target,
                                     WriteUnsupported)
from soc.core.util import trunc
from ..api.base import _ApiBase, _ref, _RATE_CODES
from ..api.client import GraphError
from ..api.errors import classify
from ..api.usage import cooldown_from_headers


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
