"""The offline provider: fixtures in, deterministic behaviour out.

This is what `pytest`, `facebook doctor --offline` and a fresh machine with no
Facebook access run against — and the acceptance harness for every other
provider, because the same core round must produce the same trace.

Scripting lives in config (config.toml [providers.fake]) so a test scenario
is a config file, not a monkeypatch:

    [providers.fake]
    events_file = "tests/fixtures/feed.jsonl"   # canonical or scraper-style
    replies = [{author = "阿香", text = "你在嗎", url = "..."}]
    fail_read = {feed = 1}          # first 1 feed read raises ReadUnavailable
    fail_read = {comments = "budget"}   # -> ReadBudgetExhausted (rc 5 like)
    fail = {comment = 1}            # first send of that purpose retries once
    fail = {reply = "needs_human"}  # ... or goes needs_human
    fail = {post = "blocked"}       # identity cooldown
    unverified = {page_comment = 1} # first send comes back "unverified"

The write scripts are keyed by write PURPOSE (comment / reply / post / react,
the same words the [write] bindings use), and an exact action kind
(page_comment, group_comment, reply_comment, group_post, page_post, react)
is also accepted, because that is what the queue rows are named. The purpose
wins if both are present. A key in neither vocabulary — a typo — raises, so
`fail = {coment = "blocked"}` is a doctor-red error instead of a scripted
failure that never fires and a test that quietly tests a successful send.
The read scripts are keyed by read purpose (feed / comments / replies /
profile), the same words as the [read] bindings.

Failure counters are kept in the state kv (providers are rebuilt every
round, so in-memory counters would reset and the script would replay).
"""

import csv
import json
from pathlib import Path

from soc.core.providers.base import (Blocked, NeedsHuman, Permanent, ProviderError,
                   ReadBudgetExhausted, ReadUnavailable, RetryLater,
                   SelectorDrift, SendResult, WRITE_PURPOSE, canonical)
from soc.core.providers.rowmap import to_canonical_many

KINDS_ALL = ("page_comment", "group_comment", "reply_comment", "group_post",
             "page_post", "react")
WRITE_PURPOSES = tuple(sorted(set(WRITE_PURPOSE.values())))
READ_PURPOSES = ("feed", "comments", "replies", "profile")
SCRIPTED = {"fail": WRITE_PURPOSES + KINDS_ALL,
            "unverified": WRITE_PURPOSES + KINDS_ALL,
            "fail_read": READ_PURPOSES}


def _rows_from_file(path, tz="Asia/Taipei"):
    p = Path(path)
    if not p.exists():
        raise ProviderError(f"fake events file not found: {p}")
    raw = []
    if p.suffix.lower() == ".csv":
        with open(p, encoding="utf-8", newline="") as f:
            raw = [dict(r) for r in csv.DictReader(f)]
    else:
        for ln in p.read_text(encoding="utf-8",
                              errors="replace").splitlines():
            ln = ln.strip()
            if ln.startswith("{"):
                raw.append(json.loads(ln))
    return to_canonical_many(raw, tz=tz)


class _Fake:
    name = "fake"

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = dict(ctx.opts or {})
        self.kv = getattr(ctx, "kv", None)
        self._check_scripts()
        self.sends = []                    # what this instance sent

    def _check_scripts(self):
        """A scripted-failure key that names neither a purpose nor a kind is
        a typo, and a typo here is invisible: the send simply succeeds, so
        the operator (or the suite) believes the blocked / needs_human path
        was exercised when nothing of the kind happened. Fail loudly at
        construction instead — `facebook doctor` turns it red and every use of
        that binding says why."""
        for script, legal in SCRIPTED.items():
            for key in self._script(script):
                if key not in legal:
                    raise ProviderError(
                        f"[providers.fake] {script} = {{{key!r}: ...}} names "
                        f"nothing; use one of {', '.join(legal)}")
    def capabilities(self):
        return set()

    def _script(self, key):
        """Read a {purpose_or_kind: count|token} script."""
        val = self.opts.get(key) or {}
        return {str(k): v for k, v in dict(val).items()} if isinstance(
            val, dict) else {str(val): 1}

    def _bump(self, script_name, item):
        """Consume one scripted failure for `item`; returns the token while
        the scripted quota lasts, '' afterwards."""
        script = self._script(script_name)
        if item not in script:
            return ""
        spec = script[item]
        token = spec if isinstance(spec, str) else "retry"
        want = int(spec) if isinstance(spec, int) else 1
        kv_key = f"fake.{script_name}.{item}"
        used = self.kv.kv_int(kv_key, 0) if self.kv else 0
        if used >= want:
            return ""
        if self.kv:
            self.kv.kv_set(kv_key, used + 1)
        return token

    def _page(self, rows, cursor, limit):
        start = int(cursor or 0)
        chunk = rows[start:start + max(1, int(limit))]
        nxt = str(start + len(chunk)) if start + len(chunk) < len(rows) \
            else ""
        return chunk, nxt


class FakeReader(_Fake):
    def capabilities(self):
        return {"feed", "comments", "replies", "profile"}

    def _fail_read(self, purpose):
        token = self._bump("fail_read", purpose)
        if not token:
            return
        if token in ("budget", "ReadBudgetExhausted"):
            raise ReadBudgetExhausted(f"scripted: {purpose} budget spent")
        if token == "drift":
            raise SelectorDrift(f"scripted: {purpose} selector drift")
        raise ReadUnavailable(f"scripted: {purpose} unavailable")

    def _feed_rows(self):
        if "events" in self.opts:
            return to_canonical_many(self.opts["events"], tz=self.ctx.tz)
        if self.opts.get("events_file"):
            return _rows_from_file(self.ctx.resolve(
                self.opts["events_file"]), tz=self.ctx.tz)
        return []

    def read_feed(self, target, limit=20, cursor=None):
        self._fail_read("feed")
        rows = [r for r in self._feed_rows()
                if r["kind"] in ("post", "comment")]
        if target and target.container:
            rows = [r for r in rows
                    if not r["container"] or r["container"] ==
                    target.container]
        return self._page(rows, cursor, limit)

    def read_comments(self, target, limit=40):
        self._fail_read("comments")
        table = self.opts.get("comments") or {}
        key = (target.external_id or target.url or target.container or "")
        rows = table.get(key) if isinstance(table, dict) else []
        if not rows and isinstance(table, dict):
            rows = [r for v in table.values() for r in (v or [])]
        return to_canonical_many(rows, kind="comment",
                                 tz=self.ctx.tz)[:limit]

    def read_replies(self, limit=25):
        self._fail_read("replies")
        rows = to_canonical_many(self.opts.get("replies") or [],
                                 kind="notification", tz=self.ctx.tz)
        return rows[:limit]

    def read_profile(self, target):
        self._fail_read("profile")
        table = self.opts.get("profiles") or []
        rows = [r for r in table if not target.url or
                r.get("url") in (target.url, "")] or list(table[:1])
        return to_canonical_many(rows, kind="person", tz=self.ctx.tz)


class FakeWriter(_Fake):
    def capabilities(self):
        return set(KINDS_ALL)

    def send(self, action):
        kind = str(action.kind)
        purpose = str(WRITE_PURPOSE.get(kind, kind))
        # the config speaks purposes, the queue speaks kinds: resolve to one
        # key before consuming the scripted quota, or `fail = {comment = ...}`
        # never matches a group_comment action and the failure never happens
        fail_item = (purpose if purpose in self._script("fail") else kind)
        token = self._bump("fail", fail_item)
        if token in ("retry", "RetryLater"):
            raise RetryLater(0.0, "scripted retry")
        if token == "needs_human":
            raise NeedsHuman("scripted needs_human")
        if token == "blocked":
            import time as _t
            raise Blocked(_t.time() + 60, "scripted block")
        if token == "permanent":
            raise Permanent("scripted permanent")
        unverify_item = (purpose if purpose in self._script("unverified")
                         else kind)
        unverified = self._bump("unverified", unverify_item)
        self.sends.append(action.payload())
        return SendResult(status="unverified" if unverified else "ok",
                          ref=f"fake-{action.id or len(self.sends)}",
                          note="scripted unverified" if unverified else "")


SUPPORT = "offline provider: fixtures + scripted failures"
