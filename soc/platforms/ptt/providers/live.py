"""ptt read provider — a PTT board through PyPtt (M1-b, live half).

Optional extra: PyPtt is imported inside the call, never at module import, so
a box without it still runs every other platform, and the absence arrives as a
deployment finding naming the install command rather than as an ImportError
halfway through a round.

    [read]
    feed = "ptt"; comments = "ptt"

    [providers.ptt]
    secret_env = {ptt_id = "SOC_PTT_ID", ptt_pw = "SOC_PTT_PW"}

Three rules this file exists to keep:

1. **Never sleeps inside a patrol.** A rate limit ends the read and is reported;
   `soc/core/readers.py` owns the pacing (`_pace`) and the daily read budget,
   and those are the places a wait belongs. A provider that sleeps here holds
   the round hostage and spends the read budget standing still.
2. **Never prompts.** `TwoFactorAuthRequired` is a human job — PyPtt's `login`
   has no way to answer 2FA at all (`docs/PTT-API.md` §1), and an interactive
   `input()` inside a scheduled round hangs the tool forever with nobody
   watching.
3. **A failure lands on words the core already has.** `Readers` sorts a failed
   read into four kinds (`budget` / `drift` / `unavailable` / `config`), and a
   provider cannot invent a fifth. So a transient class raises
   `ReadUnavailable` (retry later) and a human/config one raises
   `ProviderError` (doctor material) — and each message starts with the word
   from `soc/core/result.py::REASONS` that means the same thing
   (`rate_limited`, `network`, `needs_credentials`, `needs_human`,
   `out_of_scope`), so operator, agent and envelope all read one vocabulary
   instead of three dialects of the same failure.
"""

from soc.core import packs
from soc.core.providers.base import (ProviderError, ReadUnavailable)
from soc.core.providers.rowmap import to_canonical_many
from soc.platforms.ptt.providers import rows

# The exception tables and the shared credential/call plumbing are the
# package's, not this file's: one classification, two directions. Written
# this way on purpose (M1-b half 2 removed 66 duplicated lines and said so);
# copying them here again would contradict that commit.
from soc.platforms.ptt.providers import PttSession
ALLOWED = ("secret_env",)


class PttReader(PttSession):
    """Reads a board through PyPtt. Claims feed and comments only."""

    name = "ptt"

    @classmethod
    def allowed(cls):
        return ("secret_env",)

    def capabilities(self):
        """feed + comments, same as the offline reader: a "who pushed on my
        article" list and a user lookup are logged-in extras this reader has
        not earned the right to claim, and an unclaimed purpose is a loud
        ProviderError rather than a table of rows nobody fetched."""
        return {"feed", "comments"}


    # --------------------------------------------------------------- reads
    def read_feed(self, target, limit=20, cursor=None):
        """One page of a board, paged by offset (PyPtt's own paging).

        Like `ptt_file`, resumable when called again with the cursor it
        returned — and like it, that is the provider's promise, not the
        patrol's, which never passes a cursor at all.
        """
        board = self._board(target)
        api = self._api()
        offset = int(cursor or 0)
        got = self._call(
            "feed", lambda: api.get_post_list(board, limit=int(limit),
                                              offset=offset)) or []
        mapped = []
        for raw in got:
            row, why = rows.map_row(self.pack(), rows.article_row(raw))
            if row is None:
                self.problems.append(f"feed row on {board}: {why}")
                continue
            mapped.append(row)
        out = to_canonical_many(mapped, pack=self.pack(), tz=self.ctx.tz)
        nxt = (str(offset + len(got)) if len(got) >= int(limit) else "")
        return out, nxt

    def read_comments(self, target, limit=40):
        """The pushes under one article: PTT hangs them inside the article
        itself, so the board and aid are copied down onto each one before they
        are mapped (a push dict alone carries no article, and without one it
        could not be placed at all)."""
        board = self._board(target)
        aid = str(getattr(target, "external_id", "") or "").split("|")[0]
        api = self._api()
        post = self._call("comments", lambda: api.get_post(board=board,
                                                           aid=aid or None))
        mapped = []
        for raw in rows.comment_rows(post):
            row, why = rows.map_row(self.pack(), raw)
            if row is None:
                self.problems.append(f"push on {board}/{aid}: {why}")
                continue
            mapped.append(row)
        return to_canonical_many(mapped, pack=self.pack(),
                                 tz=self.ctx.tz)[:limit]

    def read_replies(self, limit=25):
        raise ProviderError(
            "precondition: the `ptt` reader does not claim read.replies yet "
            "(PTT's own list of who pushed on my article needs a logged-in "
            "session walk — M1-c). Bind it to a provider that can.")

    def read_profile(self, target):
        raise ProviderError(
            "precondition: the `ptt` reader does not claim read.profile yet "
            "(a user lookup needs a session — M1-c). Bind it to a provider "
            "that can.")

    # -------------------------------------------------------------- health
    def pack(self):
        """This reader's own pack, never the process-wide active one — the
        same rule and the same reason as `ptt_file`'s: a reader that borrows
        another platform's grammar files rows somewhere they cannot be found
        again, and reads back as a board with nothing in it."""
        if self._pack is None:
            try:
                self._pack = packs.resolve("ptt")
            except Exception as e:
                raise ProviderError(
                    "ptt needs the PTT pack to read a row, and it is not "
                    f"registered here: {e}") from e
        return self._pack

    def health(self, online=False):
        """Credentials and intent, not a live call — unless somebody asks."""
        problems = list(self.problems)
        declared = sorted((self.ctx.secrets or {}).keys())
        if not declared:
            problems.append(
                "needs_credentials: [providers.ptt] declares no secret_env, "
                "so this provider cannot log in and any read would stop at "
                "the first call")
        else:
            missing = sorted(k for k, v in (self.ctx.secrets or {}).items()
                             if not v)
            if missing:
                problems.append(
                    f"needs_credentials: {', '.join(missing)} not set in the "
                    "environment")
        if not online:
            return {"ok": not problems, "problems": problems,
                    "note": "not probed: a live PTT read needs network, and a "
                            "doctor run with online=True is what asks for one"}
        try:
            self._api()
        except (ProviderError, ReadUnavailable) as e:
            problems.append(str(e))
        return {"ok": not problems, "problems": problems}
