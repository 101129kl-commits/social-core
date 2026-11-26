"""PTT's write side (M1-c): one send, and the read-back that decides whether
it may be retried.

Three rules, in the order they cost to get wrong:

1. **A send that cannot be confirmed says `unverified`, not `ok`.**
   `SendResult.status` has exactly two values (`providers/base.py:106`), and
   `writers.py:211` turns "unverified" into needs_human with an explicit
   warning that a blind retry can double-post. That branch has existed in the
   core since the fb2 port and nothing in this distribution had ever taken it:
   fb2's writers always answered "ok". The accident this whole tool was rebuilt
   from (2026-07, the frozen `D:/ptt-skill` incident log) was a comment that
   had in fact landed, was reported as a failure, and was sent a second time.
   So the answer here is deliberately three-way — landed / cannot tell / not
   there — and "cannot tell" is its own answer, not a synonym for either of the
   other two. `ok` is only ever printed here after re-reading the board.
2. **A write is never retried by this file.** A rate limit becomes a
   `rate_limited:` answer through the shared translation
   (`providers/__init__.py`), so the queue — not a sleep here — decides when to
   come back, exactly as in the read direction (M1-b). No sleeping, no
   prompting: a scheduled round has nobody at a keyboard, and two-factor is a
   human's job (`docs/PTT-API.md`, verified offline: detection only).
3. **Only the push path is wired.** `push`/`boo`/`arrow`/`comment` are all
   PyPtt's single push primitive — `comment(board, CommentType, content, aid,
   index)` — with a different type, which is why one table covers them. The
   kinds the pack declares but this round does not send (`reply`, `post`,
   `mail`, `delete`, `money`) RAISE instead of guessing: `post` needs the
   board's `[類別]` `title_index`, which needs a logged-in `post_kind_list` this
   box cannot reach; `reply_post` takes a `ReplyTo` member nobody has chosen;
   `give_money(ptt_id, money, red_bag_*)` is about a *person*, not an article
   (`docs/PTT-API.md` §3, corrected against the installed source). A kind
   nobody agreed to is worse than a send that waits.

Read-back is on by default, and the switch is `ctx.opts`, not the config file:
`Ctx` is handed to providers precisely so they cannot reach into app config
(`providers/base.py:61`). The default equals the pack's own declared
`[ptt] require_read_back` default, and `tests/test_ptt_publish.py` asserts the
two agree, so the operator-facing knob and the provider's behavior cannot drift
apart while both still print the same number.

Board names: the pack's grammar lowercases container keys, and this writer
passes the stored suffix through exactly as stored. Whether PTT accepts a
lower-cased board is a live question (`docs/DEFERRED-NEXT-ROUND.md` D7); if the
site turns out to be case-sensitive, the failure surfaces here as
`out_of_scope` — which is the safer direction, because a wrong board would mean
pushing into the wrong crowd's thread.
"""

from soc.core.providers.base import ProviderError, SendResult
from soc.platforms.ptt.providers import PttSession

# Read the table, not the prose: `comment()` is PTT's single push primitive, so
# 推 / 嗆 / a single arrow are one call with a different CommentType.
KIND_TO_COMMENT_TYPE = {"push": "PUSH", "boo": "BOO", "arrow": "ARROW",
                        "comment": "PUSH"}

# Declared by the pack, not sent by this round. Listed explicitly so the answer
# names the kind and says what is missing — and says it was NOT sent.
NOT_YET = ("reply", "post", "mail", "delete", "money")

# Must equal `[ptt] require_read_back`'s declared default. A test guards it.
READ_BACK_DEFAULT = True


class PttWriter(PttSession):
    """Sends to PTT and then re-reads the board to prove it landed."""

    name = "ptt"
    _direction = "write"

    @classmethod
    def allowed(cls):
        return ("secret_env", "require_read_back")

    def capabilities(self):
        """Exactly `KIND_TO_COMMENT_TYPE`. The `NOT_YET` kinds are unclaimed,
        which is the no-silent-substitution rule working: binding `post` to
        this writer is a loud ProviderError from the core, not a send that
        quietly goes somewhere else."""
        return set(KIND_TO_COMMENT_TYPE)

    def _read_back(self):
        return bool(self.opts.get("require_read_back", READ_BACK_DEFAULT))

    def send(self, action):
        kind = str(action.kind)
        if kind in NOT_YET:
            raise ProviderError(
                f"precondition: the PTT writer does not send {kind!r} in this "
                "round — M1-c wired the push path only, and inventing the call "
                f"for {kind} would produce a write nobody agreed to "
                "(for `post` it is the `[類別]` title_index, which needs a "
                "logged-in post_kind_list). The action is still queued: it has "
                "NOT been sent, and this answer must not be read as a partial "
                "success")
        if kind not in KIND_TO_COMMENT_TYPE:
            raise ProviderError(
                f"out_of_scope: PTT has no kind {kind!r} at all; this writer "
                f"answers {', '.join(sorted(KIND_TO_COMMENT_TYPE))}")

        board = self._board(action.target)
        aid = str(getattr(action.target, "external_id", "") or "")
        if not aid:
            raise ProviderError(
                "precondition: a PTT push needs the article id (`aid`) and "
                f"action {action.id} reached the writer without one — the row "
                "it came from had no URL to parse it from. Fix the ingest or "
                "send it by hand; retrying this changes nothing")
        text = str(action.text or "")
        if not text.strip():
            raise ProviderError(
                f"precondition: refusing to push an empty line to {board}: it "
                "would still take a slot in the article's comment list and read "
                "there as a broken entry, and PyPtt answers an empty comment "
                "with its own error. Refused before the wire, not after")

        mod = self._pyptt()
        api = self._api()
        ctype = getattr(mod.CommentType, KIND_TO_COMMENT_TYPE[kind])
        self._call(kind, lambda: api.comment(board, ctype, text, aid=aid,
                                             index=0))
        # The call returned. That is not the same as the comment existing:
        # PyPtt's write methods return None and report success by not raising,
        # which is precisely the surface an unverified write hides behind.

        if not self._read_back():
            return SendResult(
                status="ok", ref=aid,
                note="read-back off: [providers.ptt] require_read_back = "
                     "false, so this send is unconfirmed by the operator's own "
                     "choice — the risk of a blind retry is theirs too")

        # Deliberately NOT self._call: a failed read-back is not a failed send.
        # The write already happened, so the only honest answer is "unverified",
        # and turning it into an exception would let the queue treat it like a
        # send that never happened and put it on the wire a second time.
        try:
            data = api.get_post(board, aid=aid)
        except Exception as e:
            return SendResult(
                status="unverified", ref=aid,
                note=f"sent, but the comment list could not be read back to "
                     f"confirm it ({type(e).__name__}: {e}) — check the article "
                     "before resending, because the comment may already be "
                     "there, and a second push of the same line is the exact "
                     "accident this writer exists to prevent")

        found, where = _find_text(data, text)
        if found:
            return SendResult(
                status="ok", ref=aid,
                note=f"read back in {board}'s comment list at position {where}")
        return SendResult(
            status="unverified", ref=aid,
            note=f"the comment list of {board} came back and this text is not "
                 "in it: either the write did not happen, or it landed in a "
                 "shape this box has never read (PTT's own comment field names "
                 "are unverified offline — get_post needs a login). That is "
                 "not a failure, and it is not a licence to resend")

    def health(self, online=False):
        """Offline, claims nothing: an `ok` here is never "PTT is reachable".

        Online, it is one login attempt through the same translation every
        other call uses — so a bad password says `needs_credentials` here too,
        rather than becoming a stack trace in a doctor report.
        """
        problems = list(self.problems)
        if online:
            try:
                self._api()
            except ProviderError as e:
                problems.append(f"write health: {e}")
        return {"provider": self.name, "ok": not problems,
                "problems": problems}


def _find_text(data, text):
    """Is `text` present in the article's comment list? -> (bool, position).

    Deliberately loose. `PostField.comments` rows' key names have never been
    read by this box (`get_post` needs a login, D7), and a scan that keyed on
    one guessed name would report "not there" every single time — which would
    make every send `unverified`, which would make every send a human's job.
    So: look for the sent text inside any string value of each comment row.
    When a live box reads the real field names, this function can narrow, and
    the test that pins the looseness should be narrowed with it.
    """
    rows = []
    if isinstance(data, dict):
        raw = data.get("comments")
        rows = raw if isinstance(raw, list) else []
    elif isinstance(data, list):
        rows = data
    for i, row in enumerate(rows):
        if isinstance(row, str):
            if text.strip() and text.strip() in row:
                return True, i
        elif isinstance(row, dict):
            for value in row.values():
                if isinstance(value, str) and text.strip() and text.strip() \
                        in value:
                    return True, i
    return False, -1
