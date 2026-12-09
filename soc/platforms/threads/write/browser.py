"""Threads write side: 串文, reply to a 串文, reply under a reply.

Write-only by construction. It shares the browser mechanics (profile, session
registry, selector table, typing pace) with `threads.read` through
`threads.browser`; the human-input habits are one implementation, not two that
drift.

The contract every writer keeps: `send()` returns a `SendResult` and never
sleeps. Pacing belongs to the core pacer. A click that cannot be verified comes
back as `status="unverified"` - the core records it and does not silently retry
a send that may already have landed.
"""

from __future__ import annotations

import re
import time

from soc.core.providers.base import (NeedsHuman, SendResult, WriteUnsupported)

from ..browser import BASE, SELECTORS, _Base, guard, type_text


def _norm(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def _verify(page, text, timeout_s=20.0):
    probe = _norm(text)[:40]
    if not probe:
        return False
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            body = _norm(page.locator("body").inner_text(timeout=4000))
        except Exception:
            body = ""
        if probe in body:
            return True
        page.wait_for_timeout(800)
    return False


class ThreadsWriter(_Base):
    """Write-only Threads provider (post / comment / reply)."""

    name = "threads"
    role = "write"

    def capabilities(self):
        # Threads has no groups. The core's purpose law still routes a
        # `[write] comment` binding to both `page_comment` and `group_comment`,
        # so the pack accepts the group spellings as the same act: a comment
        # under a post URL. Refusing them would print a red doctor line about
        # a "group" that does not exist on this platform, and the fix an
        # operator would reach for (unbind `comment`) would also disable the
        # comment that does.
        return {"page_post", "group_post", "page_comment", "group_comment",
                "reply_comment"}

    # ------------------------------------------------------------- primitives
    def _open_composer(self, page):
        opener = page.locator(SELECTORS["composer_open"]).first
        if opener.count():
            opener.click()
            page.wait_for_timeout(700)
        box = page.locator(SELECTORS["reply_box"]).first
        if not box.count():
            raise NeedsHuman(
                "threads write: no composer appeared "
                f"({SELECTORS['reply_box']!r} matched nothing)")
        box.scroll_into_view_if_needed()
        return box

    def _submit(self, page):
        btn = page.locator(SELECTORS["submit"]).first
        if btn.count():
            btn.click()
        else:
            page.keyboard.press("Control+Enter")
        page.wait_for_timeout(1200)

    def _post_at(self, page, url, text):
        page.goto(url, wait_until="domcontentloaded")
        guard(page)
        box = self._open_composer(page)
        type_text(page, box, text, rng=self._rng)
        page.wait_for_timeout(500)
        self._submit(page)
        return _verify(page, text)

    # ---------------------------------------------------------------- send
    def send(self, action):
        kind = action.kind
        text = str(action.text or "")
        target = action.target
        if kind not in self.capabilities():
            raise WriteUnsupported(
                f"threads writer cannot send {kind!r} "
                f"(capabilities: {', '.join(sorted(self.capabilities()))})")
        if not text.strip():
            raise NeedsHuman(f"{kind} needs text")
        if not target or not (target.url or target.container):
            raise NeedsHuman(f"{kind} needs a target URL")

        def go():
            page = self._page()
            if kind in ("page_post", "group_post"):
                url = target.url or BASE
                ok = self._post_at(page, url, text)
                ref = page.url
            elif kind in ("page_comment", "group_comment"):
                ok = self._post_at(page, target.url, text)
                ref = target.url
            elif kind == "reply_comment":
                marker = _norm(target.marker)
                if not marker:
                    raise NeedsHuman(
                        "reply_comment needs the comment text (marker) to "
                        "find the right reply box")
                page.goto(target.url, wait_until="domcontentloaded")
                guard(page)
                holder = page.locator(SELECTORS["post"]).filter(
                    has_text=marker).first
                if not holder.count():
                    raise NeedsHuman(
                        "threads write: the comment to reply under is not on "
                        "this page (it may be collapsed; open the thread and "
                        "retry)")
                box = holder.locator(SELECTORS["reply_box"]).first
                if not box.count():
                    box = self._open_composer(page)
                type_text(page, box, text, rng=self._rng)
                page.wait_for_timeout(500)
                self._submit(page)
                ok = _verify(page, text)
                ref = target.url
            else:                       # capabilities() and this ladder disagree
                raise WriteUnsupported(
                    f"threads writer has no path for {kind!r}")
            return ok, ref

        ok, ref = self._call(go, f"write.{kind}", timeout_action="raise_human")
        if ok:
            return SendResult(status="ok", ref=ref)
        return SendResult(
            status="unverified", ref=ref,
            note="the composer closed but the text was not found in the page; "
                 "check the thread before retrying (a blind retry can double-"
                 "post)")
