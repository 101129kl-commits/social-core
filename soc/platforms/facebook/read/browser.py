"""Facebook read side: feed, comments, replies, profile.

Separated from the write side on purpose: this module can only read. The
shared browser mechanics (`_Browser`, selectors, the persistent profile and
the session registry) live one level up in `facebook.browser`; the write
actions live in `facebook.write`.
"""

import json
from pathlib import Path

from soc.core.providers.base import ReadUnavailable
from soc.core.providers.rowmap import to_canonical_many
from soc.core.util import trunc
from ..browser import _Browser, merged_selectors
from ..browser import fetcher
from ..browser import selectors_default as SD
from ..browser.driver import session as sess

CAP_READ = {"feed", "comments", "replies", "profile"}
NOTIF_URL = "https://www.facebook.com/notifications"


class BrowserReader(_Browser):
    """Read-only browser provider (feed / comments / replies / profile)."""

    role = "read"

    def capabilities(self):
        return set(CAP_READ)

    def read_feed(self, target, limit=20, cursor=None):
        if not (target and target.url):
            raise ReadUnavailable("read.feed needs the container URL")
        scrolls = int(self.opts.get("scrolls", 3))

        def go():
            page = self._page()
            rows = fetcher.fetch_feed(page, self.sel, self._rng,
                                      target.url, limit=limit,
                                      scrolls=scrolls)
            self._guard_after_nav(page)
            self._body_cache = ""
            return rows
        rows = self._rows(self._call(go, "read.feed"), "post",
                          target.container)
        return rows, ""          # browser reads have no server cursor

    def read_comments(self, target, limit=40):
        if not (target and target.url):
            raise ReadUnavailable("read.comments needs the post URL")

        def go():
            page = self._page()
            rows = fetcher.fetch_comments(page, self.sel, self._rng,
                                          target.url, limit=limit,
                                          more_rounds=int(
                                              self.opts.get("more_rounds", 2)))
            self._guard_after_nav(page)
            return rows
        rows = self._rows(self._call(go, "read.comments"), "comment",
                          target.container)
        # the first card on a permalink page is the post itself, and the
        # sidebar can carry recommendations; the scout dedups, the core
        # drops rows with neither text nor url.
        return rows

    def read_replies(self, limit=25):
        url = self.opts.get("notifications_url") or NOTIF_URL

        def go():
            page = self._page()
            rows = fetcher.fetch_notifications(page, self.sel, self._rng,
                                               url, limit=limit)
            self._guard_after_nav(page)
            return rows
        return self._rows(self._call(go, "read.replies"), "notification")

    def read_profile(self, target):
        if not (target and (target.url or target.person_url)):
            raise ReadUnavailable("read.profile needs the person's URL")

        def go():
            page = self._page()
            rows = fetcher.fetch_profile(page, self.sel, self._rng,
                                         target.url or target.person_url)
            self._guard_after_nav(page)
            return rows
        return self._rows(self._call(go, "read.profile"), "person")


    def _rows(self, raw_rows, kind, container=""):
        out = to_canonical_many(raw_rows, kind=kind, tz=self.ctx.tz)
        if container:
            for r in out:
                r["container"] = r.get("container") or container
        return out


def probe(cfg, ctx, url, out_path=None):
    """Candidate dump for one URL (facebook x-probe): counts each required
    selector plus a text sample, written to state/probe_report.json.
    Drift is diagnosed by measurement, not by guessing."""
    reader = BrowserReader(ctx)
    report = {"url": url, "selectors": {}}
    try:
        page = reader._page()
        reader._call(lambda: page.goto(url, wait_until="domcontentloaded")
                     and page.wait_for_timeout(12000), "x-probe.goto")
        keys = list(SD.REQUIRED_KEYS) + list(SD.OPTIONAL_KEYS) \
            + [k for k, v in SD.DEFAULT_SELECTORS.items()
               if k.startswith("fetch_") and k not in SD.REQUIRED_KEYS
               and k not in SD.OPTIONAL_KEYS]
        for key in keys:
            sel = reader.sel.get(key) or ""
            if not sel:
                report["selectors"][key] = {"configured": False}
                continue
            def _count(sel=sel, key=key):
                loc = page.locator(sel)
                first = loc.first
                return {"configured": True, "locator": sel,
                        "count": int(loc.count()),
                        "sample": trunc(first.inner_text(timeout=3000)
                                        if loc.count() else "", 160),
                        "href": trunc(first.get_attribute("href")
                                      if loc.count() else "", 160)}
            try:
                report["selectors"][key] = reader._call(_count,
                                                        f"x-probe.{key}")
            except Exception as e:
                report["selectors"][key] = {"configured": True, "locator":
                                            sel, "error": str(e)[:160]}
        report["page_url_after"] = page.url
        report["logged_in"] = bool(sess.looks_logged_in(page))
    finally:
        reader.close()
    path = Path(out_path or (cfg.paths.state / "probe_report.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=1),
                    encoding="utf-8")
    return report, str(path)
