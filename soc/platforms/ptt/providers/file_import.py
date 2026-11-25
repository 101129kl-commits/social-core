"""ptt_file read provider — PTT rows somebody already fetched (M1-b).

The suite's offline reader, and the place where "ingest a PTT board" stops
being a claim: rows come from a JSONL file in exactly the shapes PyPtt hands
back (`get_post_list` articles, `get_post_comments` pushes), and a patrol turns
them into events with no PTT account and no network.

    [providers.ptt_file]
    file = "tests/fixtures/ptt_rows.jsonl"

Rows carry their own `kind`: ``article`` is a post on a board, ``push`` is a
comment under that article's board. Paging is by row index, so calling the
provider again with the cursor it returned resumes where it stopped.

Three things this file exists to get right — each is a way ingest can look
fine while being wrong:

1. **PTT's keys are not rowmap's keys.** ``board`` / ``aid`` / ``date`` /
   ``content`` / ``type`` / ``ip`` mean nothing to
   ``soc/core/providers/rowmap.py``. Left alone, a push row ends up with no id
   of its own: either ``external_id=""`` (a push row that carries only an
   ``aid``, no url — then every such push on a board shares one empty key and
   they collapse into each other), or the **article's** id pulled out of the
   url by ``permalink_ids``, which identifies the article, not the push. Then
   a second push by the same author with the same text minutes later — which
   PTT itself displays as two separate pushes — is merged into the first by
   ``state.add_event``'s dedup key
   ``kind|external_id_or_url|author|text[:120]``, and the merge is silent:
   the board reads as it did before. Fixture rows 5 and 10 are exactly that
   pair, twelve minutes apart by the same hand. So the pack mints an id that
   does identify the push: article id + author + push type + the push's own
   clock label. The label, not the article epoch, is what separates two
   pushes minutes apart; the epoch dates them (a clock label alone has no
   date, which is why it never becomes the id on its own).
2. **The container is the board, by the pack's grammar.** A push's container is
   ``board/<lower>``, produced by the PTT pack's ``container_key``, never by
   guessing and never Facebook's prefixes. An article id is ``other/aid:…``,
   which is a place a scope can name but a patrol can't live in — so it never
   becomes a container here either.
3. **A row with no board is reported, not filed.** ``scout._patrol_container``
   files every row it is handed under the container being patrolled
   (``container_id=c["id"]``) and never consults the row's own container, so a
   board-less push kept in the feed would be attached to whichever board
   happened to be next in line — a push on the wrong board, invisible in the
   logs. It is left out of the rows and named through ``health()``, which
   ``doctor`` and ``status`` print, so the operator hears "a row was
   unreadable" instead of finding it somewhere wrong.
"""

import json

from soc.core import packs
from soc.core.providers.base import ProviderError
from soc.core.providers.rowmap import to_canonical_many
from soc.platforms.ptt.providers import rows

ALLOWED = ("file", "feed", "comments", "encoding")


class PttFileReader:
    """Reads PTT rows from a file. Claims only what it can answer."""

    name = "ptt_file"

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = dict(ctx.opts or {})
        self._cache = None
        self._rows = None
        self.problems = []
        self._pack = None
        for key in list(self.opts):
            if key.startswith("_"):
                continue                 # core plumbing, not operator config
            if key not in ALLOWED:
                raise ProviderError(
                    f"[providers.ptt_file] unknown key {key!r} "
                    f"(file|feed|comments|encoding)")

    def capabilities(self):
        """feed + comments only: PTT pushes are comments, and a PTT "who
        replied to me" lookup is a logged-in thing this offline reader never
        pretends to be. Binding ``replies`` here is a loud ProviderError from
        the core, which is the no-silent-substitution rule working."""
        return {"feed", "comments"}

    # ------------------------------------------------------------- loading
    def _source(self, purpose):
        return self.opts.get(purpose) or self.opts.get("file") or ""

    def pack(self):
        """The pack whose grammar reads these rows: this reader's own.

        Resolving the process-wide *active* pack here was a bug, and the suite
        found it: with facebook bound (the deployment the other tests use), a
        PTT row's container came out as ``page/gossiping``, which then matched
        no target and read back as zero rows and an empty cursor — not an
        error, just a patrol that quietly found nothing. A reader named for one
        platform must read with that platform's grammar whatever else the
        process happens to have bound, and if that pack is not registered, the
        honest answer is a ProviderError that says so — not someone else's
        prefixes.
        """
        if self._pack is None:
            try:
                self._pack = packs.resolve("ptt")
            except Exception as e:
                raise ProviderError(
                    "ptt_file needs the PTT pack to read a row, and it is not "
                    f"registered here: {e}") from e
        return self._pack

    def _load(self):
        """One read of the file: mapped rows plus the rows that could not be
        placed, both cached. Called by every read purpose and by health()."""
        if self._rows is not None:
            return self._rows
        path = self._source("feed")
        if not path:
            raise ProviderError(
                "ptt_file: no file configured (set [providers.ptt_file] "
                "file = …)")
        p = self.ctx.resolve(path)
        if not p.exists():
            raise ProviderError(f"ptt_file: {p} not found")
        enc = self.opts.get("encoding") or "utf-8"
        raw_rows, mapped = [], []
        for n, ln in enumerate(p.read_text(encoding=enc,
                                           errors="replace").splitlines(), 1):
            ln = ln.strip()
            if not ln or ln.startswith("#"):
                continue
            try:
                raw_rows.append(json.loads(ln))
            except ValueError as e:
                raise ProviderError(f"ptt_file {p.name}: line {n}: {e}") \
                    from e
        self._cache = raw_rows
        for n, raw in enumerate(raw_rows, 1):
            row, why = self._map(raw)
            if row is None:
                self.problems.append(f"row {n}: {why}")
                continue
            mapped.append(row)
        self._rows = to_canonical_many(mapped, pack=self.pack(),
                                       tz=self.ctx.tz)
        return self._rows

    def _map(self, raw):
        """PTT's own field names -> a canonical row, via the one mapper
        both PTT readers share.

        Not a private copy on purpose: `ptt` (PyPtt) and `ptt_file` read
        the same shapes, and a second copy of a mapping is how one reader
        gets fixed while the other goes on misfiling rows. The reasons a row
        cannot be placed, and why a push id carries the push's own clock
        label, live in `soc/platforms/ptt/providers/rows.py`.
        """
        return rows.map_row(self.pack(), raw)

    # --------------------------------------------------------------- reads
    def read_feed(self, target, limit=20, cursor=None):
        """Articles of one board, in file order, paged by row index."""
        rows = [r for r in self._load() if r["kind"] == "post"]
        if getattr(target, "container", ""):
            rows = [r for r in rows
                    if r.get("container") == target.container]
        start = int(cursor or 0)
        chunk = rows[start:start + max(1, int(limit))]
        nxt = str(start + len(chunk)) if start + len(chunk) < len(rows) else ""
        return chunk, nxt

    def read_comments(self, target, limit=40):
        """Pushes under one article. Matching is by article id first, then
        url, then board — the order matters: an article id is exact, while a
        board match is what a patrol asks for when it only knows the board."""
        rows = [r for r in self._load() if r["kind"] == "comment"]
        aid = ""
        ext = getattr(target, "external_id", "") or ""
        if ext:
            aid = ext.split("|")[0].lower()
        url = (getattr(target, "url", "") or "").split("?")[0]
        mine = [r for r in rows if aid and
                (r.get("external_id") or "").split("|")[0] == aid]
        if not mine and url:
            mine = [r for r in rows if url and url in (r.get("url") or "")]
        if not mine and getattr(target, "container", ""):
            mine = [r for r in rows
                    if r.get("container") == target.container]
        return (mine or rows)[:limit]

    def read_replies(self, limit=25):
        raise ProviderError(
            "ptt_file cannot answer read.replies: PTT's "
            "\"who pushed on my article\" list needs a logged-in session "
            "(M1-c). Bind it to a provider that can.")

    def read_profile(self, target):
        raise ProviderError(
            "ptt_file cannot answer read.profile: PTT has no user lookup "
            "without a session (M1-c). Bind it to a provider that can.")

    # -------------------------------------------------------------- health
    def health(self, online=False):
        """Rows this file could not place, named. The core adds these to
        doctor's read-providers line, so a dropped row is a finding rather
        than a silent absence — and it is a *problem*, which a green row in
        the log would not be.

        The load has to happen BEFORE the problems are read: doctor builds a
        fresh provider instance, and on a fresh instance `self.problems` is
        still empty until the file has been parsed — so snapshotting first
        answers "ok: true, problems: []" and the row that could not be placed
        turns invisible again, which is a reporting bug dressed up as a clean
        board.
        """
        try:
            self._load()
        except ProviderError as e:
            return {"ok": False, "problems": [str(e)]}
        return {"ok": not self.problems, "problems": list(self.problems)}
