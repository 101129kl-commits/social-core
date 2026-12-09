"""Threads read side: feed, comments, replies, profile.

Read-only by construction. The browser mechanics (profile, session registry,
selectors, typing) live one level up in `threads.browser`; the write half is
`threads.write`.

The selectors are shipped defaults and are **not measured on a live account**
(see the pack docstring). When one matches nothing the provider raises
`SelectorDrift` rather than returning an empty list, so "the site changed" can
never look like "there was nothing to read".
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from urllib.parse import quote

from soc.core.providers.base import (ReadUnavailable, SelectorDrift, Target,
                                     canonical)
from soc.core.providers.rowmap import to_canonical_many

from .. import container_key
from ..browser import BASE, SELECTORS, _Base, guard


def _first_text(locator):
    try:
        if locator.count():
            return locator.first.inner_text(timeout=1500).strip()
    except Exception:
        pass
    return ""


def _first_attr(locator, name):
    try:
        if locator.count():
            return locator.first.get_attribute(name, timeout=1500) or ""
    except Exception:
        pass
    return ""


def _row_id(url, author, text, *, comment=False, fallback=""):
    """A stable id for a row whose permalink is missing or shared.

    Threads gives every reply the *post's* URL, so using the URL as the id
    would collapse every reply under one 串文 into a single event. A post
    keeps its shortcode; a reply is shortcode + a hash of who said what.
    """
    short = ""
    if "/post/" in str(url or ""):
        short = str(url).rstrip("/").split("/")[-1]
    if short and not comment:
        return short
    digest = hashlib.sha1(
        f"{short}|{author}|{text}".encode("utf-8")).hexdigest()[:12]
    if short:
        return f"{short}:{digest}"
    return fallback or digest


class ThreadsReader(_Base):
    """Read-only Threads provider (feed / comments / replies / profile)."""

    name = "threads"
    role = "read"

    def capabilities(self):
        return {"feed", "comments", "replies", "profile"}

    # ------------------------------------------------------------- parsing
    def _posts(self, page, limit):
        loc = page.locator(SELECTORS["post"])
        n = loc.count()
        if not n:
            raise SelectorDrift(
                f"threads read: {SELECTORS['post']!r} matched nothing - the "
                f"DOM changed or the page is not a thread list; run the pack's "
                f"doctor row and re-measure before trusting an empty feed")
        out = []
        for i in range(min(n, limit)):
            el = loc.nth(i)
            author_link = el.locator(SELECTORS["author"]).first
            href = _first_attr(author_link, "href")
            handle = _first_text(author_link).lstrip("@")
            if not handle and href:
                handle = href.rstrip("/").split("/")[-1].lstrip("@")
            post_href = _first_attr(el.locator(SELECTORS["post_link"]).first,
                                    "href")
            url = (BASE + post_href) if post_href.startswith("/") else post_href
            text = "\n".join(
                t.strip() for t in el.locator(SELECTORS["text"]).all_inner_texts()
                if t.strip())
            when = _first_attr(el.locator(SELECTORS["time"]).first, "datetime")
            out.append({
                "id": _row_id(url, handle, text),
                "author": handle,
                "person_url": (BASE + href) if href.startswith("/") else href,
                "text": text,
                "url": url,
                "time": when,
                "replies": [],
            })
        return out

    def _url_for(self, target):
        url = str(getattr(target, "url", "") or "")
        if url:
            return url
        key = str(getattr(target, "container", "") or "")
        if key.startswith("profile/"):
            return f"{BASE}/@{key.split('/', 1)[1]}"
        if key.startswith("tag/"):
            return f"{BASE}/search?q={quote('#' + key.split('/', 1)[1])}"
        raise ReadUnavailable(
            "threads read needs a profile/tag URL or a container key "
            "(profile/<handle>, tag/<term>)")

    # ------------------------------------------------------------- purposes
    def read_feed(self, target):
        url = self._url_for(target)
        limit = int(self.opts.get("max_posts") or 20)
        scrolls = int(self.opts.get("scrolls") or 3)

        def go():
            page = self._page()
            page.goto(url, wait_until="domcontentloaded")
            guard(page)
            for _ in range(max(0, scrolls)):
                page.mouse.wheel(0, 1600)
                page.wait_for_timeout(900)
            return self._posts(page, limit)

        return to_canonical_many(self._call(go, "read.feed"),
                                 tz=self.ctx.tz,
                                 pack=_threads_pack())

    def read_comments(self, target):
        url = str(getattr(target, "url", "") or "")
        if not url:
            raise ReadUnavailable("threads read.comments needs the post URL")

        def go():
            page = self._page()
            page.goto(url, wait_until="domcontentloaded")
            guard(page)
            loc = page.locator(SELECTORS["post"])
            if not loc.count():
                raise SelectorDrift(
                    f"threads read.comments: {SELECTORS['post']!r} matched "
                    f"nothing on the post page")
            # The first article is the post; the rest are its replies.
            replies = []
            for i in range(1, loc.count()):
                el = loc.nth(i)
                author_link = el.locator(SELECTORS["author"]).first
                href = _first_attr(author_link, "href")
                handle = _first_text(author_link).lstrip("@")
                if not handle and href:
                    handle = href.rstrip("/").split("/")[-1].lstrip("@")
                text = "\n".join(
                    t.strip() for t in el.locator(SELECTORS["text"])
                    .all_inner_texts() if t.strip())
                replies.append({
                    "id": _row_id(url, handle, text, comment=True,
                                  fallback=f"reply-{i}"),
                    "author": handle,
                    "person_url": (BASE + href) if href.startswith("/") else href,
                    "text": text,
                    "url": url,
                    "time": _first_attr(el.locator(SELECTORS["time"]).first,
                                        "datetime"),
                })
            return replies

        return to_canonical_many(self._call(go, "read.comments"),
                                 tz=self.ctx.tz, kind="comment",
                                 pack=_threads_pack())

    def read_replies(self, target):
        """Replies to you: Threads' activity page.

        Same honesty rule as the rest of the pack: the selector is unmeasured,
        so a page that yields nothing is a `SelectorDrift`, not a quiet zero.
        """
        url = f"{BASE}/activity"

        def go():
            page = self._page()
            page.goto(url, wait_until="domcontentloaded")
            guard(page)
            loc = page.locator(SELECTORS["post"])
            if not loc.count():
                raise SelectorDrift(
                    f"threads read.replies: {SELECTORS['post']!r} matched "
                    f"nothing on {url}")
            return self._posts(page, int(self.opts.get("max_posts") or 20))

        return to_canonical_many(self._call(go, "read.replies"),
                                 tz=self.ctx.tz, kind="notification",
                                 pack=_threads_pack())

    def read_profile(self, target):
        url = str(getattr(target, "url", "") or "")
        if not url:
            key = str(getattr(target, "container", "") or "")
            if key.startswith("profile/"):
                url = f"{BASE}/@{key.split('/', 1)[1]}"
        if not url:
            raise ReadUnavailable("threads read.profile needs the profile URL")

        def go():
            page = self._page()
            page.goto(url, wait_until="domcontentloaded")
            guard(page)
            title = _first_text(page.locator("h1")) or url.rstrip("/").split(
                "/")[-1].lstrip("@")
            bio = _first_attr(page.locator('meta[name="description"]'),
                              "content")
            return [canonical(
                kind="person", author=title, text=bio, url=url,
                container=container_key(url),
                person_url=url, respond_to="post")]

        return self._call(go, "read.profile")


def _threads_pack():
    """Resolve the pack explicitly: the process-wide active pack may differ."""
    from soc.core import packs
    return packs.resolve("threads")


def probe(ctx, url, out_path=None):
    """Candidate dump for one URL (the pack's `x-probe` verb).

    Counts each selector and keeps a text sample, so drift is diagnosed by
    measurement rather than by guessing which locator broke.
    """
    reader = ThreadsReader(ctx)
    report = {"url": url, "selectors": {}}
    out_path = out_path or (Path(ctx.paths.state) / "threads_probe.json")
    try:
        page = reader._page()
        reader._call(lambda: page.goto(url, wait_until="domcontentloaded"),
                     "x-probe.goto")
        for key, sel in SELECTORS.items():
            def _count(sel=sel):
                loc = page.locator(sel)
                n = loc.count()
                sample = ""
                if n:
                    try:
                        sample = loc.first.inner_text(timeout=1000)[:200]
                    except Exception:
                        sample = ""
                return n, sample
            n, sample = reader._call(_count, f"x-probe.{key}")
            report["selectors"][key] = {"selector": sel, "count": n,
                                        "sample": sample}
    finally:
        reader.close()
    if out_path:
        import json
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
    return report, out_path
