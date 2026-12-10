"""Container keys — the scope guard's vocabulary, and the vocabulary belongs to
this pack, not to the engine (M0.2 ③ moved it out of `soc/core/containers.py`).

Why it had to move: a container key says *where* an action happens, and "where"
is platform knowledge. While this logic lived in the core, every non-Facebook
target got bent into Facebook's five prefixes, and bent silently:

    board/gossiping                      -> page/board      (a PTT board hint
                                                            became a Page named
                                                            "board")
    https://www.ptt.cc/bbs/.../M.1.html  -> other/host:ptt.cc
                                            (the whole site collapsed into ONE
                                            container, so the scope guard could
                                            never say "this board only", and the
                                            per-container cooldown, the read
                                            budget's scope and `find --container`
                                            were all board-blind)

The engine now asks the bound pack (see `soc/core/packs.py`): `container_key`,
`container_prefixes`, `classify_container` and `permalink_ids` are the pack's
answers. What stays in the core is the *law* — one normalised key per place, so
the same event can be sent by either writer (a browser URL or a Graph id) and
the guard never has to care which provider is plugged in.

Facebook's key shapes:

    groups/<gid>            joined/owned group
    page/<handle>           Page / vanity URL
    profile/<numeric_id>    profile.php?id=... or a numeric first segment
    pages/<numeric_id>      /pages/<Name>/<id>/...
    other/<section>         site sections — never auto-allowed
    home                    facebook.com with no path
"""

import re
from urllib.parse import parse_qs, urlsplit

# Facebook's site sections. A URL whose first path segment is one of these is a
# place on the site, not a place where posts live — so it must never be turned
# into a container a broad scope entry could auto-allow. The list is Facebook
# knowledge: it means nothing at all to the core, and PTT has its own equivalent
# (/bbs/<board>/... is a board, and `/bbs/ALLBANKS/...` is a hot-list page).
RESERVED = frozenset({
    "feed", "watch", "reels", "reel", "marketplace", "mrkt", "messages",
    "notifications", "events", "friends", "profile", "pages", "photo",
    "photos", "videos", "story", "stories", "sharer", "p", "biz",
    "business", "pages_feed", "saved", "memories", "games", "search",
    "login", "logout", "policies", "about", "help", "ad_campaign",
    "onthisday", "shopping", "work", "join", "discover", "allgroups",
    "yourgroups", "create", "joins", "tr", "r.php", "groups_feed",
    "booking", "dl", "app", "ajax", "sharer.php",
    "v", "story.php", "photo.php", "photoset", "sets", "album",
    "albums", "note", "notes", "hashtag", "topic", "topics",
    "question_forms", "gaming", "town_gaming", "directory", "locale",
    # Measured live (2026-12-10): the scope-discover sweep collected the
    # site chrome (設定/隱私權/徵才/登入/忘記密碼) as Page candidates because
    # these first segments were missing from this list and fell through to
    # `page/<seg>`. None of them can be a real Page vanity — Facebook keeps
    # them itself — so they belong here with the other sections.
    "settings", "privacy", "careers", "recover", "login.php", "checkpoint",
    "dialog", "legal", "terms", "cookies", "accessibility", "developers",
    "media",
    # "home" belongs here, and did not: facebook.com/home redirects to the
    # feed, so it is a section of the site, not a Page. The old code let it
    # become `page/home`, and — worse — it let the key `home` (which this
    # function itself returns for the bare root) re-enter as a *bare word* and
    # come out as `page/home`, so a key the guard handed back was not the key it
    # had written. The pack's container law catches exactly that drift.
    "home",
})

KEY_PREFIXES = ("groups/", "page/", "profile/", "pages/", "other/")


def container_key(url):
    """Any FB URL (or bare handle/id, or an existing key) -> container key.

    Deep permalinks collapse onto their container: /maxfoodfun/posts/x ->
    page/maxfoodfun. Site sections (feed/watch/...) never become a
    container, so they can never be auto-allowed by a broad entry.

    Idempotent: `container_key(container_key(x)) == container_key(x)` — the
    guard and the work orders hand each other keys constantly, and a function
    that re-mangled its own output would drift the scope table on every pass.
    """
    if not url:
        return ""
    raw = str(url).strip()
    if not raw.startswith(KEY_PREFIXES) and raw != "home" and \
            "://" not in raw and not raw.startswith("/"):
        # a bare handle or numeric id: qualify it, then parse it like a URL.
        # `home` is excluded because it is already one of this function's own
        # answers (the bare root), and re-parsing one's own answer is how a key
        # quietly becomes a different place — see the container law the pack
        # declares in __init__.py
        return container_key("https://www.facebook.com/" + raw.lstrip("/"))
    if raw.startswith(KEY_PREFIXES) or raw == "home":
        return raw
    s = urlsplit(raw if "://" in raw else "https://" + raw)
    host = (s.netloc or "www.facebook.com").lower()
    for pref in ("m.", "web.", "touch.", "mbasic.", "www."):
        if host.startswith(pref):
            host = host[len(pref):]
            break
    if host not in ("facebook.com", "fb.com", ""):
        # a foreign host used to be the only sane answer here; under a
        # Facebook-shaped vocabulary there is nothing better, which is exactly
        # why a PTT deployment must not use this pack's keys
        return f"other/host:{host}"
    if (s.path or "").startswith("/profile.php"):
        pid = (parse_qs(s.query).get("id") or [""])[0]
        return f"profile/{pid}" if pid else "other/profile.php"
    segs = [p for p in (s.path or "").split("/") if p]
    if not segs:
        return "home"
    first = segs[0].lower()
    if first == "groups":
        return f"groups/{segs[1]}" if len(segs) >= 2 else "other/groups"
    if first == "pages" and len(segs) >= 3:
        tail = [x for x in segs[2:] if re.fullmatch(r"\d+", x)]
        return f"pages/{tail[0]}" if tail else f"page/{segs[1]}"
    if re.fullmatch(r"\d{6,}", segs[0]):
        return f"profile/{segs[0]}"
    if first in RESERVED:
        return f"other/{first}"
    return f"page/{segs[0]}"


def classify_container(key):
    """-> {"kind": ..., "addressable": ...} for a key this pack produced.

    Two questions the engine asks without knowing the answers, and both used to
    be hardcoded there:

    `addressable` — may a scope entry name this key at all? A site section
    (`other/feed`) or bare `home` is a place on the site, not a place where
    posts live, so `scope add` must refuse it there and then instead of storing
    a row that can never match anything (the old code raised `not a container
    url` from inside the state layer, which is the engine guessing at the
    platform's shapes).

    `kind` — what the send layer and the work order call this container. It is
    derived, never typed: an operator running `scope add <group url>` should not
    also have to pick "group", and a group filed as "page" offers the wrong
    write path. A foreign pack answers with its own words (PTT: "board"), and
    the core just carries the string into the work order it hands the agent.

    Anything this pack did not shape (an empty key, a key from an older table)
    comes back unaddressable — refuse rather than guess.
    """
    k = str(key or "")
    tail = k.split("/", 1)[-1] if "/" in k else ""
    if k.startswith("groups/"):
        return {"kind": "group", "addressable": bool(tail)}
    if k.startswith("profile/"):
        return {"kind": "profile", "addressable": bool(tail)}
    if k.startswith(("page/", "pages/")):
        return {"kind": "page", "addressable": bool(tail)}
    return {"kind": "other", "addressable": False}


def permalink_id(url):
    """Best-effort Graph-ish id from a permalink/notification URL.

    Carries both ids when a notification anchor has them
    (comment_id + reply_comment_id), so the api writer can reply without
    ever seeing a URL. Returns (post_or_object_id, comment_id).

    This is Facebook's URL grammar (`story_fbid`, `comment_id`,
    `/posts/<digits>`); the core asks the pack for it and accepts empty strings
    from a platform whose ids its ingest already extracted itself.
    """
    if not url or "://" not in str(url):
        return "", ""
    q = parse_qs(urlsplit(str(url)).query)
    posts = re.search(r"/(?:posts|photos|videos|stories)/(\d+)",
                      urlsplit(str(url)).path or "")
    obj = (q.get("story_fbid") or [""])[0] or \
        ((q.get("v") or [""])[0] if "/videos" in (urlsplit(url).path or "")
         else "")
    post = (posts.group(1) if posts else "") or obj
    return post, (q.get("comment_id") or [""])[0]
