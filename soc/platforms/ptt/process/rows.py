"""One PTT row -> one canonical event row: the mapping both PTT readers share.

`ptt` (PyPtt, live) and `ptt_file` (fixture rows, offline) read the same
shapes, so the mapping lives here once. Two copies of a mapping is how one
reader gets fixed while the other keeps misfiling rows — the same drift the
pack-knob law refuses for settings (⑥: a platform's dial must have one home the
registry reads), applied to the place rows actually enter the store.

Why this file is not a trivial field rename — three things it has to get right,
each one a way ingest looks fine while being wrong:

1. **PTT's keys mean nothing to `soc/core/providers/rowmap.py`.** Left alone, a
   push row ends up with no id of its own: either `external_id=""` (a push that
   carries an aid but no url — then every such push on a board shares one empty
   key and they collapse into each other), or the **article's** id pulled out of
   the url by `permalink_ids`, which identifies the article, not the push.
   Either way `state.add_event`'s dedup key
   (`kind|external_id_or_url|author|text[:120]`) merges a second push made
   minutes later, same author, same message — which PTT itself displays as two
   pushes — and the merge is silent: the board reads as it did before. So the
   id mints in here: article id + author + push type + the push's own clock
   label. The label is what separates two pushes minutes apart, and it never
   stands alone, because "10:31" carries no date; the epoch inside
   `M.<unix>.<hex>.<rank>.html` is what dates the row, and it is the only
   reliable timestamp a push ever gets.
2. **The container is the board, by the pack's grammar.** A push's container is
   `board/<lower>`, produced by the PTT pack's `container_key` — never guessed,
   never Facebook's prefixes. An article id is `other/aid:…`, which is a place a
   scope can name but a patrol cannot live in, so it never becomes a container
   here either.
3. **A row with no board has no container, and that is an answer, not a
   detail.** `scout._patrol_container` files every row under the container being
   patrolled (`container_id=c["id"]`) and never consults the row's own
   container, so a board-less row kept in the feed would hang on whichever board
   happened to be next in line. It is returned as `(None, reason)` instead, and
   the caller reports the reason through its `health()` door.
"""

import re

# `M.<unix>.<hex>.<rank>.html` — the article id PTT puts in the URL, and the
# only date a push row ever carries. See point 1 in the docstring.
_AID_EPOCH = re.compile(r"M\.(\d{9,12})\.")

KIND_MAP = {"article": "post", "push": "comment", "reply": "notification",
            "person": "person"}
PTT_ARTICLE_URL = "https://www.ptt.cc/bbs/{board}/{aid}.html"


def map_row(pack, raw):
    """One PTT row -> (a canonical-shaped dict, "") or (None, reason).

    Returns a reason rather than inventing a container when the row cannot be
    placed, so the caller can name it instead of filing it somewhere wrong or
    dropping it quietly.
    """
    if not isinstance(raw, dict):
        return None, f"{type(raw).__name__} row, not an object"
    kind = KIND_MAP.get(str(raw.get("kind") or "article").lower())
    if kind is None:
        return None, f"unknown kind {raw.get('kind')!r}"
    board = str(raw.get("board") or "").strip()
    aid = str(raw.get("aid") or "").strip()
    author = str(raw.get("author") or "").strip()
    url = str(raw.get("url") or "").strip()
    push_type = str(raw.get("type") or "").strip()
    content = raw.get("content")
    if isinstance(content, (list, tuple)):
        content = " ".join(str(c) for c in content if str(c).strip())
    content = str(content or "").strip()
    if not board:
        return None, (f"{kind} row (aid={aid or '?'}) carries no board, so "
                      f"it has no container; patrol files rows under the "
                      f"container it is patrolling, so keeping it would hang "
                      f"it on the wrong board")
    container = str(pack.container_key(board) or "")
    if not container or container.startswith("other/"):
        return None, (f"{kind} row names board {board!r}, which the PTT "
                      f"container law cannot place (key={container or '?'})")
    if kind == "post":
        text = str(raw.get("title") or "").strip()
        if content:
            text = f"{text}\n{content}" if text else content
        external_id = aid.lower()
        if not url and aid:
            url = PTT_ARTICLE_URL.format(board=board, aid=aid)
        respond_to = "post"
        label = str(raw.get("date") or raw.get("time") or "").strip()
    else:
        text = content or (f"({push_type})" if push_type else "")
        label = str(raw.get("time") or raw.get("date") or "").strip()
        # The id has to identify THIS push, not its article: the article id
        # alone (which is what rowmap would pull out of the url) merges a
        # second push made minutes later, and an empty id merges every
        # url-less push on the board into one event. The clock label is what
        # separates them, and it is never used alone, because a label like
        # "10:31" carries no date.
        bits = [aid.lower(), author.lower(), push_type]
        if label:
            bits.append(label)
        external_id = "|".join(b for b in bits if b)
        if not url and aid:
            url = PTT_ARTICLE_URL.format(board=board, aid=aid)
        respond_to = "comment"
    if not (text or url or external_id):
        return None, f"{kind} row on board {board!r} has no text, url or " \
                     f"id — nothing to record"
    hit = _AID_EPOCH.search(aid)
    ts = float(hit.group(1)) if hit else 0.0
    return {
        "kind": kind, "author": author, "text": text, "url": url,
        "external_id": external_id, "container_key": container,
        "ts": ts, "time_label": label, "respond_to": respond_to,
        "marker": push_type if kind == "comment" else "",
        "raw": {k: v for k, v in raw.items() if isinstance(
            v, (str, int, float, bool, list))},
    }, ""


def article_row(post):
    """A PyPtt `PostField` dict -> an article row for `map_row`.

    `PostField` already carries `board`, `aid`, `author`, `date`, `title`,
    `content` and `url` — exactly the names `map_row` reads — so this is mostly
    a tag plus dropping `comments`, which is a nested list of push rows that
    would otherwise be flattened into the article's own text and lose every
    push in the process.
    """
    row = {k: v for k, v in (post or {}).items() if k != "comments"}
    row["kind"] = "article"
    return row


def comment_rows(post):
    """A post's `comments` -> push rows, carrying the article's identity.

    PTT hangs the pushes inside the article (`PostField.comments`), so the
    board and the article id have to be copied down onto each one: a push dict
    on its own carries only type/author/content/ip/time, and without the aid it
    cannot be placed under an article at all (it would come back here as a row
    with no container and be reported, not filed).
    """
    out = []
    post = post or {}
    for c in post.get("comments") or []:
        if not isinstance(c, dict):
            continue
        out.append({
            "kind": "push",
            "board": post.get("board") or "",
            "aid": post.get("aid") or "",
            "url": post.get("url") or "",
            "type": c.get("type") or "",
            "author": c.get("author") or "",
            "content": c.get("content") or "",
            "ip": c.get("ip") or "",
            "time": c.get("time") or "",
        })
    return out
