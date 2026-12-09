"""The PTT pack — a platform the core has never met, and never has to.

M1's first cut. Everything the engine had to know about PTT is *here*, and the
core stayed as it was: the only line it needed was one generic entry in
`packs.OPTIONAL_CALLABLES` so `pace_class()` is validated at load like every
other optional hook. That is the extensibility proof the milestone exists for
(`git diff --stat` in `docs/PLAN-v3.md`'s M1 entry shows it).

What the pack owns, by the law each piece was added under:

* **container grammar** (③): what a target becomes here. PTT's shapes:

      Gossiping                                  -> board/gossiping
      https://www.ptt.cc/bbs/Gossiping/M.1….html  -> board/gossiping
      /home/wacowoyo/A.M.1….html                 -> user/wacowoyo
      https://www.ptt.cc/bbs/allclass/M.1.html    -> other/allclass
      https://www.ptt.cc/                        -> other/host:ptt.cc
      M.1700000000.A12                           -> other/aid:m.1700000000.a12
      groups/1234567890                          -> other/groups/1234567890

  A PTT article is *on* a board, so the container is the board and the article
  id belongs in `external_id` (`permalink_ids`) — the opposite of Facebook,
  where a deep permalink collapses onto a Page and the id is a comment id.
  The two grammars cannot be confused: a Facebook target read here comes back
  `other/host:facebook.com`, which `classify_container` says is **not
  addressable**, so `scope add` refuses it instead of filing the whole of
  Facebook as one board (which is ③'s collapse, mirrored).
* **voice** (⑤): `ptt` — the PTT envelope and its rc 0/1/2/3/4.
* **text limits** (④): what the site refuses as written, in the unit PTT states
  them in — **Big5 bytes**, not characters.
* **gate atoms** (④): the rules that are not a size limit. A check that cannot
  be measured here becomes a `hold`, never a green light.
* **knobs** (⑥): `[ptt]`, every dial grounded in the frozen reference repo
  (`D:/ptt-skill/skills/ptt/scripts/lib/policy.py`,
  `assets/autonomy.example.json`, `SKILL.md`) and its `why` naming what goes
  wrong if it is wrong.
* **pace classes**: which of PTT's acts the pacer may put on the lognormal
  clock, which are bound by a *site* interval (`NoFastComment` is not a
  preference, it is the board's `min_interval_between_comments`), and which
  are irreversible enough that the gate should ask a human by default.
  **The pacer asks it now** (M1-d): `packs.pace_classes()` resolves the pack,
  `Pacer.pace_floor()` reads one answer per deployment rather than one per
  action, and `next_pace_time` turns it into a send time. What the pack still
  cannot get is per-board granularity: one identity is one login and one
  clock, so a floor raised for one class defers the others on that identity.

Deliberately not here: readers, writers, providers, PTT's verbs. Those are
M1-b/M1-c, and `docs/PTT-API.md` records what PyPtt 2.3.19 can actually do for
them (including that this box has no PTT account, so nothing that logs in has
ever been run against the live site from here).

Byte limits are constants rather than knobs on purpose: `text_limits()` is
called while the pack is **loading**, which happens during `config.load`, before
this process has a bound config to read a dial from (`packs.bind` runs after
`_validate`). A dial that could not be read when the limit was built would be a
dial whose effect nobody could predict from the file it is written in, so the
physics stays in the pack and the *intervals* — which are read at send time, by
atoms and by M1-c's writer — are the knobs.
"""

import re
from urllib.parse import urlsplit

id = "ptt"
display_name = "PTT (批踢踢, ptt.cc)"

# The three shapes this pack's own grammar produces. `container_prefixes()` is
# what the guard uses as a fast "already normalised?" test, and the load-time
# law probes the first of them (`board/probe` must come back unchanged).
_BOARD = "board/"
_USER = "user/"
_OTHER = "other/"
_PREFIXES = (_BOARD, _USER, _OTHER)

# PTT pages that name a place on the site but not a place where articles live.
# The list is short on purpose: a first path segment that is *not* listed here
# still becomes `other/<segment>` (unaddressable), so an incomplete list can
# only ever cost a false "that is not a board", never a wrong board — and every
# entry here has evidence: `allclass` is the category index the reference repo
# had to denylist as if it were a board
# (`assets/autonomy.example.json:12` `"board_denylist": ["^SYSOP$",
# "^Announce$", "^allclass.*"]`), `admin`/`ranklist`/`search` are PTT's own
# non-board destinations under /bbs. A real board named like one of these is a
# pack bug, and the fix is to delete the line, not to bend the law.
_RESERVED = frozenset({"allclass", "admin", "ranklist", "search", "top"})

# A PTT article id (`aid`): `M.1700000000.A12`, or the new-style `M.1565335521.
# A.880` (the shape `PyPtt.PTT.get_aid_from_url` documents, `PTT.py:1109`). On
# its own it says nothing about *which* board, so it is not a container: only
# `PyPtt` can turn it back into one (`get_post(board, aid=…)` always names both,
# `PTT.py:308`).
_AID_RE = re.compile(r"m\.\d{6,}(?:\.[0-9a-z]+)+", re.I)
# `www.ptt.cc/bbs/…` typed without a scheme: the host part is recognisable, so
# give it one before parsing rather than calling the whole thing a path. (The
# Facebook pack does the same trick for a bare handle.)
_HOSTISH_RE = re.compile(r"[\w.-]+\.[a-z]{2,}(?:/|$)", re.I)

CONTAINER_SAMPLES = (
    ("Gossiping", "board/gossiping"),
    ("gossiping", "board/gossiping"),
    ("board/gossiping", "board/gossiping"),
    ("https://www.ptt.cc/bbs/Gossiping/M.1700000000.A12.html",
     "board/gossiping"),
    ("https://m.ptt.cc/bbs/Gossiping/index4.html", "board/gossiping"),
    ("/bbs/Gossiping/M.1700000000.A12.html", "board/gossiping"),
    ("/home/wacowoyo/A.M.1700000000.A12.html", "user/wacowoyo"),
    ("https://www.ptt.cc/bbs/allclass/M.1700000000.A12.html",
     "other/allclass"),
    ("https://www.ptt.cc/", "other/host:ptt.cc"),
    ("ptt.cc", "other/host:ptt.cc"),
    ("M.1700000000.A12", "other/aid:m.1700000000.a12"),
    ("https://www.facebook.com/groups/1234567890/posts/1016/",
     "other/host:facebook.com"),
    ("groups/1234567890", "other/groups/1234567890"),
    ("SISAKER", "board/sisaker"),
    ("", ""),
)


def _site_path(host, segs):
    """PTT's path grammar -> a container key, for a ptt.cc-shaped target."""
    if not segs:
        return f"{_OTHER}host:{host}" if host else "other/site"
    first = segs[0].lower()
    if first == "bbs":
        if len(segs) < 2:
            return "other/bbs"
        name = segs[1].lower()
        if name in _RESERVED:
            return f"{_OTHER}{name}"
        # the article filename is not a place: a board is the place, and the
        # id travels in `external_id`, so every article on a board shares its
        # scope entry, its patrol timer and its read budget
        return f"{_BOARD}{name}"
    if first == "home" and len(segs) >= 2:
        return f"{_USER}{segs[1].lower()}"       # a user's own article shelf
    return f"{_OTHER}{first}"


def container_key(raw):
    """Any PTT target (board name, article URL, user path, existing key) ->
    the one key the guard, the queue and the writers agree on.

    Idempotent, and `""` stays `""` — ③'s two laws, run at load. A target this
    grammar cannot place still gets a key, and that key is `other/…`, which
    `scope add` refuses: refuse by being unaddressable rather than by raising,
    because the guard calls this on every pass and a raise there is a crash in
    the hot path.
    """
    s = str(raw or "").strip()
    if not s:
        return ""
    if s.startswith(_PREFIXES):
        return s                          # our own answer, its own fixed point
    if _AID_RE.fullmatch(s):
        return f"{_OTHER}aid:{s.lower()}"
    if "://" not in s and _HOSTISH_RE.match(s):
        s = "https://" + s                # `www.ptt.cc/bbs/…` with no scheme
    if "://" in s or s.startswith("/"):
        url = s if "://" in s else "https://" + s
        parts = urlsplit(url)
        host = (parts.netloc or "").lower()
        for pref in ("www.", "m."):
            # only the two web aliases: `term.ptt.cc` and `ws.ptt.cc` are how
            # you *reach* the site (`connect_core.py:182-195` of PyPtt), not
            # where an action happens, and folding them onto `ptt.cc` would be
            # the pack inventing a container rather than naming one
            if host.startswith(pref):
                host = host[len(pref):]
                break
        segs = [p for p in (parts.path or "").split("/") if p]
        if host in ("ptt.cc", ""):
            return _site_path(host, segs)
        # a foreign host is not a PTT container, and this is where the two
        # grammars part company: Facebook reads a PTT article as one bucket
        # (`other/host:ptt.cc`), PTT reads a Facebook group the same way and
        # refuses to file a whole foreign site as a board
        return f"{_OTHER}host:{host or '?'}"
    if "/" in s:
        # something else's key shape (`groups/…`, `page/…`): opaque, and
        # refused by `classify_container`, exactly like the fixture pack's
        # refusal to invent a container out of a host
        return f"{_OTHER}{s.lower()}"
    return f"{_BOARD}{s.lower()}"         # operators type board names


def classify_container(key):
    """`{"kind": board|user|other, "addressable": bool}` for a key this pack
    shaped. `kind` is what a PTT work order is told it is replying under;
    `addressable` is what `scope add` may name at all."""
    k = str(key or "")
    if k.startswith(_BOARD) and len(k) > len(_BOARD):
        return {"kind": "board", "addressable": True}
    if k.startswith(_USER) and len(k) > len(_USER):
        return {"kind": "user", "addressable": True}
    # includes `""`: a key this pack did not shape is refused, never guessed at
    return {"kind": "other", "addressable": False}


def permalink_ids(url):
    """`(aid, "")` — the article half of PTT's double reference.

    PTT has no comment id: a push has no address of its own, only an article
    it landed on (the frozen skill's read-back check counts pushes rather than
    matching an id, `SKILL.md` "the push count grew"). So this returns the
    article id and an empty second half on purpose, and `to_canonical` puts the
    first half in `external_id` — the same door ③ used for the fixture pack.
    """
    m = re.search(r"/bbs/[^/]+/([^/]+)\.html", str(url or ""))
    return (m.group(1) if m else ""), ""


# ------------------------------------------------------------- the site's rules
_BIG5 = "big5"          # `atoms._bytes_per_wide_char("big5")` answers 2 here


def _big5_bytes(text):
    try:
        return len(str(text or "").encode(_BIG5))
    except (LookupError, UnicodeEncodeError):
        return None


def _extra(ctx, key):
    extra = getattr(ctx, "extra", None)
    return extra.get(key) if isinstance(extra, dict) else None


def _kind(ctx):
    return str(getattr(ctx, "action_kind", "") or "").strip().lower()


def _is_post_like(ctx):
    # 發文 and 回文 carry a title field; 推/噓/→ and a mail body do not
    return _kind(ctx) in ("post", "reply", "group_post", "page_post")


def _title_of(ctx):
    """The 發文/回文 title field, from whichever place the caller put it.

    A bug lived here: `_extra(ctx, "title")` returns a *string*, and the loop
    below only accepts dicts, so a title supplied in `ctx.extra` was skipped
    every time — the two title-reading atoms then answered "no title" forever,
    which reads as `hold` and is green, while the real promise ("a 發文 whose
    title lacks the board's required category is refused before the send")
    never fired. Kept: an event row's own `title`, and a nested `raw` dict, for
    whichever caller holds the truth.
    """
    extra = getattr(ctx, "extra", None)
    extra = extra if isinstance(extra, dict) else {}
    event = getattr(ctx, "event", None)
    event = event if isinstance(event, dict) else {}
    raw = event.get("raw")
    raw = raw if isinstance(raw, dict) else {}
    for src in (extra, event, raw):
        t = str(src.get("title") or "").strip()
        if t:
            return t
    return ""


def _knob(key, default):
    """Read this pack's own dial, without the core knowing it exists.

    `packs.knob_values` is the same door `config explain` and the consent
    snapshot use, so an atom and a status line can never disagree about what a
    knob says: a written value that fails its type is reported there and falls
    back to the pack's default, and no config bound yet means the shipped
    default. If the pack cannot resolve at all, the shipped default is the
    honest answer — an atom that guessed "off" would switch a site rule off in
    silence, which is ④'s complaint about a check that cannot run.
    """
    try:
        from ...core import packs
        return packs.knob_values("ptt").get(key, default)
    except Exception:
        return default


def _board_kinds(ctx):
    """The categories a board declares (`post_kind_list`), or None if nobody
    read them.

    `get_board_info` needs a login (`_api_get_board_info.py:21`), so offline
    this is *always* None — and the caller turns that into a hold. Treating an
    unread rule list as "this board has no categories" is how a required
    prefix silently stops being required.
    """
    for src in (_extra(ctx, "board_rules"), _extra(ctx, "board_kind_list"),
                (getattr(ctx, "container", None) or {}).get("rules")):
        if isinstance(src, dict):
            kinds = src.get("post_kind_list")
            if kinds:
                return [str(k) for k in kinds]
        elif isinstance(src, (list, tuple)) and src:
            return [str(k) for k in src]
    return None


def _has_prefix(title, kinds):
    head = title.split("]")[0]
    for kind in kinds:
        bare = kind.strip("[]() ").strip()
        if not bare:
            continue
        if title.strip().startswith(kind.strip()) or bare in head:
            return True
    return False


def _a_board_prefix(ctx):
    """A 發文 whose title does not start with one of its board's own categories
    is refused by the board — the reference's `title_prefix_missing` reason is a
    `block` (`scripts/lib/policy.py`, "board requires one of its declared
    categories %s in the title")."""
    if not bool(_knob("require_board_prefix", True)):
        return False                  # the operator switched the rule off
    if not _is_post_like(ctx):
        return False                  # a push has no title to prefix
    title = _title_of(ctx)
    if not title:
        raise _unavailable(
            "this ctx carries no title, and PTT boards put the required "
            "category in the title field: nobody has measured the thing this "
            "rule looks at, so a human decides rather than being told the "
            "title is fine")
    kinds = _board_kinds(ctx)
    if kinds is None:
        raise _unavailable(
            "this board's declared categories (`post_kind_list`) were never "
            "read: PyPtt only gets them from `get_board_info`, which needs a "
            "login (`_api_get_board_info.py:21`), so the prefix rule cannot "
            "be checked here")
    return not _has_prefix(title, kinds)


def _fix_board_prefix(ctx):
    kinds = _board_kinds(ctx) or []
    return ("start the title with one of this board's own categories "
            f"({'、'.join(kinds[:8])}) — the board refuses a title without "
            "one, and a refused submit still costs an attempt against the "
            "account")


def _a_big5_unencodable(ctx):
    """A character Big5 cannot represent never reaches PTT intact: the title
    check PyPtt runs raises (`_api_post.py:156-160`) but a push line is
    encoded with `'replace'` (`_api_comment.py:183`), so an emoji in a push
    becomes junk on the site instead of an error. `big5` is the stricter of
    the two codecs PTT uses (`big5uao` accepts a few more code points), so
    this blocks what either path would damage."""
    text = str(getattr(ctx, "draft_text", "") or "")
    if not text:
        return False
    try:
        text.encode(_BIG5)
    except UnicodeEncodeError:
        return True
    except LookupError:
        raise _unavailable(
            f"this Python has no {_BIG5!r} codec, so the site's byte physics "
            "cannot be measured here; a human decides — install a build with "
            "the codec or state the limit in characters")
    return False


def _fix_big5(ctx):
    bad = []
    for c in str(getattr(ctx, "draft_text", "") or ""):
        try:
            c.encode(_BIG5)
        except (LookupError, UnicodeEncodeError):
            if c not in bad:
                bad.append(c)
    shown = " ".join(bad[:8]) or "(none listed)"
    return (f"these characters are not in Big5, so the site would store "
            f"garbage instead of them: {shown} — rewrite the draft using "
            f"characters Big5 can hold, then keep it inside "
            f"{int(_knob('max_push_bytes', 42) or 42)} Big5 bytes")


def _a_push_gap(ctx):
    """The gap between two pushes is a board rule, not a taste: PTT answers a
    push that came too fast with `NoFastComment`, and PyPtt's own retry is
    *one* attempt after `sleep(5.2)` (`_api_comment.py:207-214`) before the
    push is simply gone. So the writer, not the pacer's lognormal clock, has to
    honour `min_interval_between_comments` — and if nobody measured the last
    push, the answer is a human, not "the gap was fine"."""
    if _kind(ctx) not in ("push", "comment", "group_comment", "page_comment",
                          "reply_comment"):
        return False
    gap = _knob("min_push_gap_s", 30)
    try:
        gap = int(gap)
    except (TypeError, ValueError):
        gap = 30
    if gap <= 0:
        return False
    age = _extra(ctx, "push_gap_age_s")
    if age is None:
        raise _unavailable(
            "nothing in this ctx says when the last push left (only the "
            "writer and the state DB know that), so this board's push "
            "interval cannot be checked here — ask rather than promise it "
            f"was at least {gap} s")
    try:
        return float(age) < gap
    except (TypeError, ValueError):
        raise _unavailable(
            f"the last-push age in this ctx is {age!r}, which is not a "
            "number of seconds, so the push interval is unmeasurable")


def _a_title_limit(ctx):
    """44 Big5 bytes is not a style guide: PTT's editor purges the input queue
    one byte before the 46-cell title field, which eats the Enter PyPtt
    batches after it, and PyPtt therefore refuses a longer title outright with
    `ParameterError('title must not exceed 44 bytes')` (`_api_post.py:152-162`,
    quoted in `docs/PTT-API.md` §3)."""
    if not _is_post_like(ctx):
        return False
    title = _title_of(ctx)
    if not title:
        raise _unavailable(
            "this ctx carries no title, so the site's title limit cannot be "
            "measured — a missing measurement is never a green light")
    n = _big5_bytes(title)
    if n is None:
        raise _unavailable(
            f"this Python cannot encode the title in {_BIG5!r}, so its byte "
            "length is unknown")
    return n > int(_knob("max_title_bytes", 44) or 44)


def _fix_title(ctx):
    n = _big5_bytes(_title_of(ctx)) or 0
    limit = int(_knob("max_title_bytes", 44) or 44)
    # The measurement names its unit the way the limit is written: `big5`, the
    # codec string `text_limits()` ships and `atoms` prints in every other
    # over-limit fix line (`… is 50 big5 bytes and this platform stops at 42`).
    # Two spellings of one unit is how an operator compares two numbers that
    # were never the same measurement. "Big5" stays where it is prose.
    return (f"the title is {n} {_BIG5} bytes and PTT stops at {limit} (it is "
            "a 46-cell field whose queued Enter the purge eats): cut at "
            f"least {max(n - limit, 0)} bytes, including the category "
            "prefix")


def _unavailable(message):
    """A check that could not run is a hold, never a green light."""
    from ...core.atoms import AtomUnavailable
    return AtomUnavailable(message)


# The reference repo's autonomy contract gives **every** write kind a minimum
# interval (`assets/autonomy.example.json:26-32`) and sends every one of them to
# a human in its default preset (`policy.py`'s presets: conservative auto-allows
# 推/噓/→ only; assisted adds 回文; auto adds 發文; 刪除/信件/P 幣 are never
# automatic). The honest table therefore says `hold` for all of them, and says
# which number is *site physics* (a board's push interval, which the core's
# lognormal clock must not paper over) and which is operator policy.
PACE_CLASSES = {
    "push": {"mode": "min-gap", "irreversible": True, "decision": "hold",
             "gap_s": 30, "gap_knob": "min_push_gap_s",
             "evidence": "board min_interval_between_comments + NoFastComment"},
    "boo": {"mode": "min-gap", "irreversible": True, "decision": "hold",
            "gap_s": 30, "gap_knob": "min_push_gap_s",
            "evidence": "same act as push, only CommentType.BOO differs"},
    "arrow": {"mode": "min-gap", "irreversible": True, "decision": "hold",
              "gap_s": 30, "gap_knob": "min_push_gap_s",
              "evidence": "same act as push, CommentType.ARROW"},
    # the core's spelling of the same act (`group_comment`/`page_comment`
    # resolve to `comment` through `providers.base.WRITE_PURPOSE`), kept as its
    # own row so a caller that asks about `comment` is not told "unknown"
    "comment": {"mode": "min-gap", "irreversible": True, "decision": "hold",
                "gap_s": 30, "gap_knob": "min_push_gap_s",
                "evidence": "PTT's 推/噓/→: the core says comment"},
    "post": {"mode": "immediate", "irreversible": False, "decision": "hold",
             "gap_s": 600, "gap_knob": "min_post_gap_s",
             "evidence": "docs/PLAN-v3.md §測試 5: a 發文 does not ride the "
                         "lognormal clock; 600 s is autonomy.json's policy gap"},
    "reply": {"mode": "min-gap", "irreversible": False, "decision": "hold",
              "gap_s": 120, "gap_knob": "",
              "evidence": "autonomy.json min_interval_seconds.reply"},
    "delete": {"mode": "min-gap", "irreversible": True, "decision": "hold",
               "gap_s": 600, "gap_knob": "min_post_gap_s",
               "evidence": "a 刪除 takes the article away from everyone"},
    "mail": {"mode": "min-gap", "irreversible": False, "decision": "hold",
             "gap_s": 120, "gap_knob": "",
             "evidence": "autonomy.json min_interval_seconds.mail; never "
                         "automatic in any preset"},
    "money": {"mode": "min-gap", "irreversible": True, "decision": "hold",
              "gap_s": 120, "gap_knob": "",
              "evidence": "轉 P 幣 moves a balance nobody can hand back "
                          "(give_money, PTT.py:569)"},
}

# The reference's own daily ceilings (`autonomy.json:34-41`), as data a
# deployment can turn. The reference spells the push ceiling `comment`; this
# pack spells it `push`, because that is what a PTT operator calls it and the
# kinds in a cap table are the pack's business (PROTOCOL §7).
SEND_CAPS = {"push": 20, "post": 3, "reply": 10, "delete": 2, "mail": 5,
             "money": 5, "total": 30}

PUSH_BYTES = 42         # the reference's `max_push_bytes` (see `text_limits`)
TITLE_BYTES = 44        # PyPtt's own enforced `title must not exceed 44 bytes`
BODY_BYTES = 20000      # the reference's `max_body_bytes`, as the catch-all


def _knob_rows():
    from ...core.knobs import BOOL, INT, MAP, SECONDS, pack_knob
    src = "soc/platforms/ptt/__init__.py"
    rows = [
        pack_knob("ptt", "min_push_gap_s", SECONDS,
                  "the shortest gap this deployment allows itself between two "
                  "pushes on the same board. It is a site fact, not a tempo "
                  "preference: a board's own `min_interval_between_comments` "
                  "is what PTT checks, and its answer to a push that came too "
                  "fast is `NoFastComment`, which PyPtt retries once after 5.2 "
                  "s and then loses (_api_comment.py:207-214). If it is too "
                  "low, pushes start failing on the wire and the retry that "
                  "survives is a duplicate 推 nobody can take back; too high "
                  "and the box simply does less. The reference's own number "
                  "was 30 (autonomy.json min_interval_seconds.comment), and a "
                  "board's real interval may be stricter — `get_board_info` "
                  "reports it. Guarded, because raising it shortens the wait "
                  "before something irreversible leaves",
                  guarded=True, unit="seconds", default=30, source=src),
        pack_knob("ptt", "min_post_gap_s", SECONDS,
                  "the shortest gap between two 發文/刪除 on this account. Not "
                  "a site rule — the frozen reference's operator policy "
                  "(autonomy.json min_interval_seconds.post = 600, delete = "
                  "600), kept dialable because 發文 is the one act PLAN-v3 §"
                  "測試 5 lets run without the lognormal clock, so this number "
                  "is the only thing standing between a run of new articles "
                  "and a 150-login board deciding this account is a spammer. "
                  "Guarded: lowering it makes the box post sooner, and PTT "
                  "notices",
                  guarded=True, unit="seconds", default=600, source=src),
        pack_knob("ptt", "max_push_bytes", INT,
                  "the Big5-byte ceiling for one 推/噓/→ line. PTT counts "
                  "bytes, not characters, and the real budget is per board and "
                  "depends on our own id length: 32 / 43-len(id) / 46 / "
                  "58-len(id) (_api_comment.py:157-174). Above it PyPtt does "
                  "not refuse — it splits the text into **further pushes** "
                  "(_api_comment.py:176-201), so one intent becomes two or "
                  "three irreversible ones, which is the failure the "
                  "reference's 42 was chosen to prevent (autonomy.json "
                  "max_push_bytes, `_byte_notes`). Wrong-high means a 推 that "
                  "got silently split, or garbage where an unencodable "
                  "character stood; wrong-low means the draft is refused at "
                  "the gate when the board would have taken it. Guarded, "
                  "because it moves the line between 'ask a human' and 'send "
                  "something that cannot be undone'",
                  guarded=True, unit="Big5 bytes", default=PUSH_BYTES,
                  source=src),
        pack_knob("ptt", "max_title_bytes", INT,
                  "the Big5-byte ceiling for an article title. PTT's title "
                  "field is 46 display cells and its input purge eats one byte "
                  "earlier, which swallows the Enter PyPtt batches after the "
                  "title — so the safe number is 44, and PyPtt enforces it "
                  "with `title must not exceed 44 bytes` (_api_post.py:152-"
                  "162). Wrong-high means a `ParameterError` on the wire "
                  "instead of a trim before the send; wrong-low means titles "
                  "get shortened for a limit that is not that tight. Not "
                  "guarded: this never puts anything on the wire, it only "
                  "changes what the writer is told to fix",
                  guarded=False, unit="Big5 bytes", default=TITLE_BYTES,
                  source=src),
        pack_knob("ptt", "require_board_prefix", BOOL,
                  "whether the pack keeps insisting that a 發文 title starts "
                  "with one of its board's declared categories (the reference "
                  "blocked that reason, and `require_board_rule_check: true` "
                  "is why it was never allowed to skip the check). On, a "
                  "deployment that has not read the board's rules gets a "
                  "**hold**, not a pass — an unread rule is not a satisfied "
                  "one. Off, an operator who has read them says so out loud. "
                  "Not guarded: it only changes what the writer is asked to "
                  "fix, and never sends anything by itself",
                  guarded=False, default=True, source=src),
        pack_knob("ptt", "require_read_back", BOOL,
                  "after a committed write, re-read the article and compare "
                  "(push count grew, our text is present) before believing it. "
                  "PyPtt's write verbs return no receipt at all — they either "
                  "finish or raise — so the read tier is the only evidence "
                  "there is, and PTT pushes cannot be edited or deleted by the "
                  "sender, so a blind retry is a second 推. The reference made "
                  "this non-negotiable (`require_read_back_verification: "
                  "true`). Guarded, because turning it off removes the only "
                  "check that an irreversible act landed, and nobody should "
                  "lose that silently",
                  guarded=True, default=True, source=src),
        pack_knob("ptt", "send_caps", MAP,
                  "per-kind ceilings for a PTT day, as a table (push 20, post "
                  "3, reply 10, delete 2, mail 5, money 5, total 30 — the "
                  "reference's daily_limits, with the reference's `comment` "
                  "row renamed to what a PTT operator calls it). They are the "
                  "pack's numbers, so they live in the pack's own section and "
                  "not in `[limits.send_caps]`, which is where the *core's* "
                  "kinds live (PROTOCOL §7). Wrong-high means the account "
                  "looks like a bot on a 150-login board; wrong-low means a "
                  "queued draft waits until tomorrow. Not guarded here: the "
                  "cap that actually stops a send is still reported by name, "
                  "and M1-c wires the pacer to read it",
                  guarded=False, unit="sends per day", default=dict(SEND_CAPS),
                  source=src),
    ]
    out = {}
    for (sect, key), entry in rows:
        out.setdefault(sect, {})[key] = entry
    return out


class Pack:
    """What the engine may ask PTT. See `soc/core/packs.py` for the contract
    and the load-time laws; nothing in the core knows the words above."""

    id = id
    display_name = display_name
    # ⑤: PTT's own envelope and rc ladder (0/1/2/3/4, `docs/PROTOCOL.md` §3);
    # the fake pack has spoken it since M0.2 ⑤ so that the voice was under test
    # before an account existed.
    voice = "ptt"

    # ------------------------------------------------------------ containers ③
    @staticmethod
    def container_key(raw):
        return container_key(raw)

    @staticmethod
    def container_prefixes():
        return _PREFIXES

    @staticmethod
    def classify_container(key):
        return classify_container(key)

    @staticmethod
    def container_samples():
        return CONTAINER_SAMPLES

    @staticmethod
    def permalink_ids(url):
        return permalink_ids(url)

    # ------------------------------------------------------------- physics ④
    @staticmethod
    def bind_names():
        """Names a PTT deployment may bind in `[read]`/`[write]`.

        The core's purpose law used to know only Facebook's write vocabulary, so
        `[write] push = "ptt"` was refused while the config loaded — publishing on
        PTT was impossible by law rather than by omission, and the only sound of
        it was a ValueError at load, not a diagnostic anybody would have read
        (M1-c). Binding is a separate question from sending: `post`/`mail`/
        `delete`/`money`/`reply` may be bound, and the writer answers them
        `precondition:` naming the kind and saying it was NOT sent — a deployment
        honest about what it cannot do yet, rather than one that guesses.
        """
        return {"read": ("feed", "comments"),
                "write": ("push", "boo", "arrow", "comment", "reply", "post",
                          "mail", "delete", "money")}

    def text_limits():
        """What PTT refuses as written, in bytes, because bytes are what the
        site measures (`atoms._size` sizes a `max_bytes` limit in the named
        codec, and `_bytes_per_wide_char` makes the fix line speak in Chinese
        characters rather than in a number nobody can picture).

        * `push` / `comment` at **42 Big5 bytes** — the reference's
          `max_push_bytes`, and the number that survives the narrowest board
          (`_api_comment.py:157-174` computes 32..58 from the board's own flags
          and our id length, then *splits* rather than refuses, so a limit that
          only matches what PyPtt would survive is the useful one). The two
          spellings are one act seen from two sides: `push` is what PTT and
          `[ptt] send_caps` call it, `comment` is what
          `providers.base.WRITE_PURPOSE` hands the gate as the action kind for
          a write provider bound to `comment`. Declaring both is what keeps
          ④'s `_base_kind` resolution from leaving the limit dead until a
          writer exists.
        * `default` at **20000 Big5 bytes** — the reference's `max_body_bytes`,
          as the catch-all for a kind this table has no row for yet. It is a
          real ceiling (an article body above it would be truncated, and
          `mail`'s title is capped by PyPtt at 58 bytes, `_api_mail.py:46`),
          and it is far above `[gate] max_draft_len`, so unlike Facebook's
          would-be 65536 it is not a limit that can never fire and mislead an
          agent reading `status`.

        Titles are **not** in this table, and that is not an oversight:
        `text_limits` atoms measure `ctx.draft_text`, and a 發文's draft is its
        body — the title is a different field (which is why a board's required
        prefix is an atom too, ④'s "a platform whose rules are not expressible
        as a size limit declares its own atom beside this table"). The 44-byte
        title rule is `ptt.title_big5_over_limit` below.
        """
        return {
            "push": {"max_bytes": PUSH_BYTES, "encoding": _BIG5},
            "comment": {"max_bytes": PUSH_BYTES, "encoding": _BIG5},
            "default": {"max_bytes": BODY_BYTES, "encoding": _BIG5},
        }

    @staticmethod
    def gate_atoms():
        """PTT's own `block`s and `hold`, namespaced `ptt.<atom>` by the
        registry. Each one can answer right now, offline, and answers `hold`
        when the measurement it needs is not in this ctx."""
        return [
            {"id": "big5_unencodable", "tier": "block",
             "why": "the draft contains characters Big5 cannot represent, and "
                    "PTT stores text as Big5: a title with them raises, a push "
                    "with them is written with replacement characters "
                    "(_api_comment.py:183 encodes with 'replace'), so the "
                    "site would show garbage and the account would own it",
             "check": _a_big5_unencodable, "fix": _fix_big5},
            {"id": "title_big5_over_limit", "tier": "block",
             "kind": "post",
             "why": "a 發文/回文 title longer than 44 Big5 bytes is refused by "
                    "PyPtt before anything is sent (_api_post.py:161), and "
                    "PTT's queued-Enter purge makes 45-46 bytes land as a "
                    "half-eaten submit anyway",
             "check": _a_title_limit, "fix": _fix_title},
            {"id": "board_prefix_missing", "tier": "block", "kind": "post",
             "why": "PTT boards declare their own categories ([問卦], [爆料]…) "
                    "and refuse a 發文 whose title does not carry one — the "
                    "reference's `title_prefix_missing` was a block, and it "
                    "refused to guess when the rules had never been read",
             "check": _a_board_prefix, "fix": _fix_board_prefix},
            {"id": "push_gap_too_soon", "tier": "hold", "kind": "comment",
             "why": "the board's minimum interval between pushes has not "
                    "elapsed, so the site would answer NoFastComment and the "
                    "one retry PyPtt makes after 5.2 s is a duplicate-prone "
                    "attempt at something irreversible",
             "check": _a_push_gap},
        ]

    # ---------------------------------------------------------------- knobs ⑥
    @staticmethod
    def knobs():
        return _knob_rows()

    # ------------------------------------------------------------ pacing (M1-c)
    @staticmethod
    def pace_class():
        """For each PTT act: how the pacer should treat it, and whether the
        gate should ask a human by default.

        `mode` is `min-gap` when a *site* rule sets the floor (a board's push
        interval — the lognormal clock does not satisfy it and `NoFastComment`
        is not a hint), `immediate` when the act should not ride the lognormal
        clock at all (PLAN-v3 §測試 5's rule for a PTT 發文), and `paced` for
        an act that wants facebook's lognormal spacing. Nothing here is `paced`,
        and that is PTT's answer rather than an omission: every write kind in
        the reference's contract has an explicit `min_interval_seconds`, and
        reads are the core's `[read_budget]` business, not a send.
        `irreversible` marks the acts PTT will not let us take back (a 推
        cannot be edited or deleted by its sender; a 刪除 removes everyone's
        article; 轉 P 幣 moves a balance), and every kind — irreversible or
        not — opens at `hold`, because the reference's default preset sends
        none of them automatically. `gap_s`/`gap_knob` say where the floor's
        number comes from, so M1-c does not have to invent one; an empty
        `gap_knob` means the reference justified the number but this pack has
        no dial for it yet, and adding one is M1-c's call.

        The pacer asks this now (M1-d): `packs.pace_classes()` resolves the
        pack the way `knob_table` does, `Pacer.pace_floor()` reads the answer
        once per deployment, and `next_pace_time` turns it into a send time
        (a floor only ever raises the wait; `immediate` drops the lognormal
        sample and keeps the floor). A pack that names no pace classes — facebook,
        and facebook — still gets the ruler as the whole rule, and the pacing
        guardians are the evidence nothing was retuned.
        """
        return {k: dict(v) for k, v in PACE_CLASSES.items()}

    def nouns():
        """The words a sentence on PTT has to use, taken from what this repo
        already ships for PTT rather than invented here.

        `config/ptt.example.toml` calls the container a 看板 and its contents
        文章 ("身分辨(看板、文章類)..."), and the reference skill names a comment
        推 (its own description reads "reading 推/噓/→ comments"). Those three are
        the pack's answer, because the alternative is what the core used to do:
        measured, a PTT deployment with no container on the event was told its
        post came from a 粉絲團/社團 — Facebook's word for a Facebook thing, in a
        prompt whose whole job is to tell a writer where they are standing.

        The nouns are deliberately not a translation table for every kind: the
        three slots are the only ones the engine has to speak aloud. A board, an
        article and a push are already named by the pack's own classify output
        (`board`, `article`, `push`) for everything machine-readable.
        """
        return {"place": "看板", "comment": "推文", "post": "文章",
                "send_past": "pushed", "send_gerund": "pushing"}
