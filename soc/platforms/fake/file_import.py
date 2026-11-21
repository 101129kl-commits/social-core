"""file_import read provider — "someone else already fetched it".

Rows come from a JSONL or CSV file: a human export, a scraper, a data
vendor, or the output of some other tool. This is the pluggability proof
that the read side is genuinely an interface: nothing in the core can tell
a file import from a live browser patrol, and the same acceptance round
must pass for both.

    [providers.file_import]
    feed = "data/import/posts.jsonl"
    comments = "data/import/comments.csv"
    replies = "data/import/mentions.jsonl"
    profile = "data/import/people.jsonl"
    # or one file for every purpose:
    file = "data/import/all.jsonl"      # rows carry their own "kind"

Rows may be canonical (soc.core.providers.base.canonical keys) or plain
scraper shapes (author/message/url/time/...); soc.core.providers.rowmap handles
both. Paging is by row index, so a re-patrol resumes where it stopped and
event dedup (state) keeps duplicates from becoming duplicate work.
"""

import csv
import json

from soc.core.providers.base import ProviderError
from soc.core.providers.rowmap import to_canonical_many

PURPOSE_FILE_KEYS = {"feed": "feed", "comments": "comments",
                     "replies": "replies", "profile": "profile"}
KIND_BY_PURPOSE = {"comments": "comment", "replies": "notification",
                   "profile": "person", "feed": None}


class FileImportReader:
    name = "file_import"

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = dict(ctx.opts or {})
        self._cache = {}
        for key in list(self.opts):
            if key.startswith("_"):
                continue                 # core plumbing, not operator config
            if key not in ("file", "encoding", *PURPOSE_FILE_KEYS.values()):
                raise ProviderError(
                    f"[providers.file_import] unknown key {key!r} "
                    f"(file|feed|comments|replies|profile)")

    def capabilities(self):
        return {"feed", "comments", "replies", "profile"}

    def _source(self, purpose):
        return self.opts.get(PURPOSE_FILE_KEYS[purpose]) or \
            self.opts.get("file") or ""

    def _rows(self, purpose):
        path = self._source(purpose)
        if not path:
            raise ProviderError(
                f"file_import: no file configured for read.{purpose} "
                f"(set [providers.file_import] {purpose} = ...)")
        if purpose in self._cache:
            return self._cache[purpose]
        p = self.ctx.resolve(path)
        if not p.exists():
            raise ProviderError(f"file_import: {p} not found")
        enc = self.opts.get("encoding") or "utf-8"
        raw = []
        if p.suffix.lower() == ".csv":
            with open(p, encoding=enc, newline="") as f:
                raw = [{k: v for k, v in r.items() if v not in (None, "")}
                       for r in csv.DictReader(f)]
        else:
            for ln in p.read_text(encoding=enc,
                                  errors="replace").splitlines():
                ln = ln.strip()
                if not ln or ln.startswith("#"):
                    continue
                try:
                    raw.append(json.loads(ln))
                except ValueError as e:
                    raise ProviderError(f"file_import {p.name}: bad line: "
                                        f"{e}") from e
        rows = to_canonical_many(
            raw, kind=KIND_BY_PURPOSE.get(purpose) or None, tz=self.ctx.tz)
        self._cache[purpose] = rows
        return rows

    def read_feed(self, target, limit=20, cursor=None):
        rows = [r for r in self._rows("feed")
                if r["kind"] in ("post", "comment")]
        if target and target.container:
            rows = [r for r in rows
                    if not r["container"] or r["container"] ==
                    target.container]
        start = int(cursor or 0)
        chunk = rows[start:start + max(1, int(limit))]
        nxt = str(start + len(chunk)) if start + len(chunk) < len(rows) else ""
        return chunk, nxt

    def read_comments(self, target, limit=40):
        rows = self._rows("comments")
        if target.external_id or target.url:
            mine = [r for r in rows if target.external_id and
                    r.get("external_id") == target.external_id] or \
                   [r for r in rows if target.url and
                    r.get("url") and target.url.split("?")[0] in
                    (r.get("url") or "")] or \
                   [r for r in rows
                    if target.container and r.get("container")
                    == target.container]
            rows = mine or rows
        return rows[:limit]

    def read_replies(self, limit=25):
        return self._rows("replies")[:limit]

    def read_profile(self, target):
        rows = self._rows("profile")
        hit = [r for r in rows if target.url and (r.get("person_url")
                                                  == target.url or
                                                  r.get("url") == target.url)]
        return (hit or rows)[:1]
